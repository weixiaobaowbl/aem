from dataclasses import dataclass, field
from typing import Any

from app.models.project import GatePolicy


@dataclass
class GateCheckResult:
    status: str  # PASS | BLOCKED | SKIPPED
    violations: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


def evaluate_quality_gate(
    policy: GatePolicy | None,
    pass_rate: float,
    p0_pass_rate: float,
    redline_hits: int,
    p95_latency_ms: int,
    avg_scores: dict[str, float],
    avg_cost: float,
    baseline_pass_rate: float | None = None,
    baseline_avg_scores: dict[str, float] | None = None,
    baseline_avg_cost: float | None = None,
) -> GateCheckResult:
    if policy is None:
        return GateCheckResult(status="SKIPPED")

    violations: list[str] = []
    abs_rules = policy.absolute_rules or {}
    reg_rules = policy.regression_rules or {}

    min_p0 = float(abs_rules.get("min_p0_pass_rate", 1.0))
    if p0_pass_rate < min_p0:
        violations.append(f"P0 核心用例通过率 {p0_pass_rate:.1%} 低于红线 {min_p0:.1%}")

    max_redline = int(abs_rules.get("max_redline_hits", 0))
    if redline_hits > max_redline:
        violations.append(f"安全合规红线违规数 {redline_hits} 超过上限 {max_redline}")

    min_pass = float(abs_rules.get("min_pass_rate", 0.85))
    if pass_rate < min_pass:
        violations.append(f"整体通过率 {pass_rate:.1%} 低于阈值 {min_pass:.1%}")

    max_p95 = abs_rules.get("max_p95_latency_ms")
    if max_p95 is not None and p95_latency_ms > int(max_p95):
        violations.append(f"P95 延迟 {p95_latency_ms}ms 超过 SLA {int(max_p95)}ms")

    # Relative regression checks against baseline run
    if baseline_pass_rate is not None:
        max_drop = float(reg_rules.get("max_pass_rate_drop", 0.03))
        drop = baseline_pass_rate - pass_rate
        if drop > max_drop:
            violations.append(f"相对基线通过率下降 {drop:.1%}，超过允许退化幅度 {max_drop:.1%}")

    if baseline_avg_scores:
        max_dim_drop = float(reg_rules.get("max_dimension_drop", 0.05))
        for dim, base_val in baseline_avg_scores.items():
            curr_val = avg_scores.get(dim)
            if curr_val is not None and (base_val - curr_val) > max_dim_drop:
                violations.append(
                    f"维度 {dim} 均分相对基线下降 {base_val - curr_val:.3f} (> {max_dim_drop})"
                )

    # Only enforce relative cost regression against a healthy baseline (>= 50% pass rate)
    if (
        baseline_avg_cost
        and baseline_avg_cost > 0
        and (baseline_pass_rate is None or baseline_pass_rate >= 0.5)
    ):
        max_cost_inc = float(reg_rules.get("max_cost_increase_ratio", 0.30))
        inc_ratio = (avg_cost - baseline_avg_cost) / baseline_avg_cost
        if inc_ratio > max_cost_inc:
            violations.append(f"单次成本相对基线增长 {inc_ratio:.1%} (> {max_cost_inc:.1%})")

    return GateCheckResult(
        status="BLOCKED" if violations else "PASS",
        violations=violations,
        metrics={
            "pass_rate": pass_rate,
            "p0_pass_rate": p0_pass_rate,
            "redline_hits": redline_hits,
            "p95_latency_ms": p95_latency_ms,
        },
    )
