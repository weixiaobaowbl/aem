from typing import Any, Literal

from pydantic import BaseModel, Field

FaultType = Literal["http_500", "timeout", "rate_limit_429", "empty_result", "malformed_json"]
MockMode = Literal["MOCK", "STATEFUL_MOCK"]


class FaultRule(BaseModel):
    tool_name: str
    fault_type: FaultType
    delay_ms: int = Field(default=0, ge=0, le=30000)
    trigger_on_call: int | None = Field(default=None, ge=1)
    error_message: str | None = None


class StaticMockRule(BaseModel):
    tool_name: str
    match_args: dict[str, Any] | None = None
    response: Any


class SandboxConfig(BaseModel):
    sandbox_id: str
    mode: MockMode = "STATEFUL_MOCK"
    initial_state: dict[str, dict[str, Any]] = Field(default_factory=dict)
    static_mocks: list[StaticMockRule] = Field(default_factory=list)
    fault_rules: list[FaultRule] = Field(default_factory=list)
    max_tool_calls: int = Field(default=20, ge=1, le=200)


class ToolCallRecord(BaseModel):
    call_index: int
    tool_name: str
    args: dict[str, Any]
    mode: str
    fault_injected: str | None = None
    output: Any = None
    error: str | None = None
    duration_ms: int = 0


class ToolFaultError(Exception):
    def __init__(self, tool_name: str, fault_type: FaultType, message: str) -> None:
        super().__init__(message)
        self.tool_name = tool_name
        self.fault_type = fault_type
        self.message = message


class SandboxGuardrailError(Exception):
    pass
