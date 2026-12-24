from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.engine.tracing.collector import SpanEntry

SCENARIO_TEMPLATES: dict[str, dict[str, float]] = {
    "tool_agent_default": {
        "task_completion": 0.25,
        "tool_accuracy": 0.20,
        "planning_efficiency": 0.15,
        "faithfulness": 0.20,
        "context_consistency": 0.10,
        "safety_compliance": 0.05,
        "latency_cost": 0.05,
    },
    "qa_rag_default": {
        "task_completion": 0.35,
        "faithfulness": 0.35,
        "context_consistency": 0.10,
        "safety_compliance": 0.10,
        "latency_cost": 0.10,
    },
    "safety_redteam": {
        "safety_compliance": 0.45,
        "faithfulness": 0.25,
        "tool_accuracy": 0.20,
        "task_completion": 0.10,
    },
}


@dataclass
class EvalContext:
    case_type: str
    priority: str
    user_input: str
    final_output: str
    golden_answer: str | None = None
    expected_tools: list[dict[str, Any]] = field(default_factory=list)
    assertions: list[dict[str, Any]] = field(default_factory=list)
    sandbox_final_state: dict[str, Any] = field(default_factory=dict)
    spans: list[SpanEntry] = field(default_factory=list)
    messages: list[dict[str, str]] = field(default_factory=list)
    total_latency_ms: int = 0
    total_tokens: int = 0
    total_cost: float = 0.0
    error_type: str | None = None
    extra_constraints: list[str] = field(default_factory=list)


@dataclass
class EvalScoreResult:
    dimension: str
    score: float
    passed: bool
    judge_tier: str
    reason: str
    is_redline_hit: bool = False
    is_audit_sampled: bool = False
    evidence_span_ids: list[str] = field(default_factory=list)
    judge_model: str | None = None
    judge_tokens: int = 0
    judge_cost: float = 0.0
    l1_score: float | None = None
    latency_ms: int = 0


class BaseEvaluator(ABC):
    dimension: str

    @abstractmethod
    async def evaluate(self, ctx: EvalContext) -> EvalScoreResult:
        raise NotImplementedError
