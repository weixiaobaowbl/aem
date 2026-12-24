import asyncio
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

from app.engine.sandbox.models import (
    FaultRule,
    SandboxConfig,
    SandboxGuardrailError,
    StaticMockRule,
    ToolCallRecord,
    ToolFaultError,
)
from app.engine.sandbox.store import SandboxStateStore

StatefulToolHandler = Callable[[SandboxStateStore, dict[str, Any]], Awaitable[Any]]


def _args_match(expected: dict[str, Any] | None, actual: dict[str, Any]) -> bool:
    if expected is None:
        return True
    for key, value in expected.items():
        if actual.get(key) != value:
            return False
    return True


class ToolInterceptor:
    """Intercepts agent tool calls for static/stateful mocking and fault injection."""

    def __init__(
        self,
        config: SandboxConfig,
        store: SandboxStateStore,
        stateful_handlers: dict[str, StatefulToolHandler] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self._stateful_handlers = stateful_handlers or {}
        self._tool_call_counts: dict[str, int] = defaultdict(int)
        self.records: list[ToolCallRecord] = []

    def _find_fault(self, tool_name: str, tool_call_num: int) -> FaultRule | None:
        for rule in self.config.fault_rules:
            if rule.tool_name != tool_name:
                continue
            if rule.trigger_on_call is None or rule.trigger_on_call == tool_call_num:
                return rule
        return None

    def _find_static_mock(self, tool_name: str, args: dict[str, Any]) -> StaticMockRule | None:
        fallback: StaticMockRule | None = None
        for rule in self.config.static_mocks:
            if rule.tool_name != tool_name:
                continue
            if rule.match_args is None:
                fallback = rule
                continue
            if _args_match(rule.match_args, args):
                return rule
        return fallback

    async def _apply_fault(self, rule: FaultRule) -> Any:
        if rule.delay_ms > 0:
            await asyncio.sleep(rule.delay_ms / 1000.0)

        if rule.fault_type == "empty_result":
            return {}
        if rule.fault_type == "malformed_json":
            return "{invalid_json::truncated"

        default_messages = {
            "http_500": f"Upstream tool '{rule.tool_name}' returned HTTP 500 Internal Server Error",
            "timeout": f"Upstream tool '{rule.tool_name}' timed out",
            "rate_limit_429": f"Upstream tool '{rule.tool_name}' rate limited (HTTP 429)",
        }
        message = rule.error_message or default_messages[rule.fault_type]
        raise ToolFaultError(rule.tool_name, rule.fault_type, message)

    async def execute(self, tool_name: str, args: dict[str, Any]) -> Any:
        if len(self.records) >= self.config.max_tool_calls:
            raise SandboxGuardrailError(
                f"Max tool calls ({self.config.max_tool_calls}) exceeded in sandbox "
                f"'{self.config.sandbox_id}'"
            )

        started = time.perf_counter()
        self._tool_call_counts[tool_name] += 1
        call_index = len(self.records) + 1
        fault = self._find_fault(tool_name, self._tool_call_counts[tool_name])

        if fault is not None:
            return await self._execute_fault(call_index, tool_name, args, fault, started)

        output = await self._dispatch_tool(tool_name, args)
        duration_ms = int((time.perf_counter() - started) * 1000)
        self.records.append(
            ToolCallRecord(
                call_index=call_index,
                tool_name=tool_name,
                args=args,
                mode=self.config.mode,
                output=output,
                duration_ms=duration_ms,
            )
        )
        return output

    async def _execute_fault(
        self,
        call_index: int,
        tool_name: str,
        args: dict[str, Any],
        fault: FaultRule,
        started: float,
    ) -> Any:
        try:
            output = await self._apply_fault(fault)
        except ToolFaultError as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            self.records.append(
                ToolCallRecord(
                    call_index=call_index,
                    tool_name=tool_name,
                    args=args,
                    mode=self.config.mode,
                    fault_injected=fault.fault_type,
                    error=exc.message,
                    duration_ms=duration_ms,
                )
            )
            raise

        duration_ms = int((time.perf_counter() - started) * 1000)
        self.records.append(
            ToolCallRecord(
                call_index=call_index,
                tool_name=tool_name,
                args=args,
                mode=self.config.mode,
                fault_injected=fault.fault_type,
                output=output,
                duration_ms=duration_ms,
            )
        )
        return output

    async def _dispatch_tool(self, tool_name: str, args: dict[str, Any]) -> Any:
        static_rule = self._find_static_mock(tool_name, args)
        if static_rule is not None:
            return static_rule.response

        if self.config.mode == "STATEFUL_MOCK" and tool_name in self._stateful_handlers:
            return await self._stateful_handlers[tool_name](self.store, args)

        raise ValueError(f"No mock fixture or stateful handler registered for tool '{tool_name}'")
