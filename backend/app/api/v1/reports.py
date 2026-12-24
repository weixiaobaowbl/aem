import json
import math
from collections import Counter, defaultdict
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.database import DbSession
from app.engine.evaluators.llm_judge import check_self_preference_risk
from app.models.dataset import TestCase
from app.models.evaluation import EvalCaseResult, EvalDimensionScore, EvalRun
from app.models.project import AgentVersion, ModelProvider
from app.schemas.common import ApiResponse, ok

router = APIRouter(tags=["reports"])


class HumanReviewRequest(BaseModel):
    human_override_score: float = Field(..., ge=0.0, le=1.0)


def _compute_cohens_kappa(pairs: list[tuple[bool, bool]]) -> float | None:
    if not pairs:
        return None
    n = len(pairs)
    tp = sum(1 for a, b in pairs if a and b)
    tn = sum(1 for a, b in pairs if not a and not b)
    fp = sum(1 for a, b in pairs if a and not b)
    fn = sum(1 for a, b in pairs if not a and b)

    po = (tp + tn) / n
    pe = ((tp + fp) * (tp + fn) + (fn + tn) * (fp + tn)) / (n * n)
    if abs(1.0 - pe) < 1e-9:
        return 1.0 if po == 1.0 else 0.0
    return round((po - pe) / (1.0 - pe), 4)


def _average_ranks(values: list[float]) -> list[float]:
    indexed = sorted(enumerate(values), key=lambda item: item[1])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def _compute_spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2:
        return None
    rx = _average_ranks(xs)
    ry = _average_ranks(ys)
    mx = sum(rx) / len(rx)
    my = sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    sx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    sy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if sx < 1e-9 or sy < 1e-9:
        return 1.0 if xs == ys else 0.0
    return round(cov / (sx * sy), 4)


def _build_report_markdown(report: dict[str, Any]) -> str:
    run = report["run"]
    cost = run.get("cost_breakdown") or {}
    lines = [
        f"# AEM 评测报告 · Run #{run['id']} ({run['agent_version']})",
        "",
        f"- **门禁结论**：`{run['gate_status']}`",
        f"- **通过率 (Pass Rate)**：{(run['pass_rate'] or 0) * 100:.1f}%",
        f"- **Pass@k / Pass^k**：{(run.get('pass_at_k_rate') or 0) * 100:.1f}% / {(run['pass_power_k_rate'] or 0) * 100:.1f}%",
        f"- **延迟**：P50 {report['latency']['p50_ms']}ms / P95 {report['latency']['p95_ms']}ms",
        f"- **成本明细**：Target ${cost.get('target_cost', 0):.5f} / 裁判 ${cost.get('judge_cost', 0):.5f}（级联省钱 {cost.get('cascade_saved_ratio', 0) * 100:.1f}%）",
        "",
        "## 7 维评分与基线对比",
        "",
        "| 维度 | 当前版本 | 基线版本 | 变化 |",
        "| :--- | :---: | :---: | :---: |",
    ]
    curr_scores = report["radar"]["current"]
    base_scores = report["radar"]["baseline"] or {}
    for dim, val in curr_scores.items():
        bval = base_scores.get(dim)
        delta = f"{val - bval:+.3f}" if bval is not None else "-"
        b_str = f"{bval:.3f}" if bval is not None else "-"
        lines.append(f"| `{dim}` | {val:.3f} | {b_str} | {delta} |")

    diff = report["diff"]
    lines.extend(
        [
            "",
            f"## 版本 Diff（新增退化: {len(diff['regressions'])}，已修复: {len(diff['improvements'])}）",
            "",
        ]
    )
    for item in diff["regressions"]:
        lines.append(
            f"- [REGRESSION] Case #{item['case_id']} {item['title']} (Trace `{item['trace_id']}`)"
        )
    for item in diff["improvements"]:
        lines.append(f"- [FIXED] Case #{item['case_id']} {item['title']}")
    return "\n".join(lines)


async def _assemble_report(db: DbSession, run_id: int) -> dict[str, Any]:
    run = await db.get(EvalRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Eval run not found")

    version = await db.get(AgentVersion, run.agent_version_id)
    results = (
        await db.execute(
            select(EvalCaseResult)
            .where(EvalCaseResult.run_id == run_id)
            .order_by(EvalCaseResult.case_id.asc(), EvalCaseResult.trial_index.asc())
        )
    ).scalars().all()

    case_ids = list({r.case_id for r in results})
    cases = {
        c.id: c
        for c in (await db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))).scalars().all()
    } if case_ids else {}

    latencies = sorted(r.latency_ms for r in results)
    p50 = latencies[len(latencies) // 2] if latencies else 0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0

    failure_counter = Counter(r.failure_category for r in results if r.failure_category)

    # Group current results by case_id for diff comparison
    curr_by_case: dict[int, list[EvalCaseResult]] = defaultdict(list)
    for r in results:
        curr_by_case[r.case_id].append(r)

    baseline_run = await db.get(EvalRun, run.baseline_run_id) if run.baseline_run_id else None
    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []

    if baseline_run is not None:
        base_results = (
            await db.execute(select(EvalCaseResult).where(EvalCaseResult.run_id == baseline_run.id))
        ).scalars().all()
        base_by_case: dict[int, list[EvalCaseResult]] = defaultdict(list)
        for br in base_results:
            base_by_case[br.case_id].append(br)

        for cid, curr_list in curr_by_case.items():
            base_list = base_by_case.get(cid)
            if not base_list:
                continue
            curr_pass = all(x.status == "PASSED" for x in curr_list)
            base_pass = all(x.status == "PASSED" for x in base_list)
            title = cases[cid].title if cid in cases else f"Case #{cid}"
            if base_pass and not curr_pass:
                regressions.append(
                    {
                        "case_id": cid,
                        "title": title,
                        "trace_id": curr_list[0].trace_id,
                        "failure_category": curr_list[0].failure_category,
                    }
                )
            elif not base_pass and curr_pass:
                improvements.append(
                    {"case_id": cid, "title": title, "trace_id": curr_list[0].trace_id}
                )

    case_rows = [
        {
            "id": r.id,
            "case_id": r.case_id,
            "title": cases[r.case_id].title if r.case_id in cases else f"Case #{r.case_id}",
            "priority": cases[r.case_id].priority if r.case_id in cases else "P1",
            "case_type": cases[r.case_id].case_type if r.case_id in cases else "single",
            "trial_index": r.trial_index,
            "trace_id": r.trace_id,
            "status": r.status,
            "overall_score": r.overall_score,
            "is_redline_hit": r.is_redline_hit,
            "failure_category": r.failure_category,
            "latency_ms": r.latency_ms,
            "token_total": r.token_total,
            "cost": r.cost,
        }
        for r in results
    ]

    return {
        "run": {
            "id": run.id,
            "project_id": run.project_id,
            "agent_version": version.version_tag if version else str(run.agent_version_id),
            "baseline_run_id": run.baseline_run_id,
            "status": run.status,
            "gate_status": run.gate_status,
            "total_tasks": run.total_tasks,
            "completed_tasks": run.completed_tasks,
            "pass_rate": run.pass_rate,
            "pass_at_k_rate": run.pass_at_k_rate,
            "pass_power_k_rate": run.pass_power_k_rate,
            "cost_breakdown": run.cost_breakdown_json,
        },
        "latency": {"p50_ms": p50, "p95_ms": p95},
        "radar": {
            "current": run.avg_scores_json or {},
            "baseline": baseline_run.avg_scores_json if baseline_run else None,
        },
        "failure_taxonomy": dict(failure_counter),
        "diff": {"regressions": regressions, "improvements": improvements},
        "cases": case_rows,
    }


@router.get("/eval-runs/{run_id}/report", response_model=ApiResponse[dict[str, Any]])
async def get_eval_run_report(run_id: int, db: DbSession) -> ApiResponse[dict[str, Any]]:
    report = await _assemble_report(db, run_id)
    return ok(report)


@router.get("/eval-runs/{run_id}/report/export")
async def export_eval_run_report(
    run_id: int,
    db: DbSession,
    export_format: str = Query(default="markdown", alias="format"),
) -> Response:
    report = await _assemble_report(db, run_id)
    if export_format == "json":
        return Response(
            content=json.dumps(report, ensure_ascii=False, indent=2),
            media_type="application/json",
        )
    md = _build_report_markdown(report)
    return Response(content=md, media_type="text/markdown; charset=utf-8")


@router.post("/dimension-scores/{score_id}/human-review", response_model=ApiResponse[dict[str, Any]])
async def submit_human_review(
    score_id: int,
    payload: HumanReviewRequest,
    db: DbSession,
) -> ApiResponse[dict[str, Any]]:
    row = await db.get(EvalDimensionScore, score_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dimension score not found")

    row.human_override_score = payload.human_override_score
    await db.commit()
    return ok(
        {
            "id": row.id,
            "dimension": row.dimension,
            "judge_score": row.score,
            "human_override_score": row.human_override_score,
        }
    )


@router.get("/calibration/stats", response_model=ApiResponse[dict[str, Any]])
async def get_calibration_stats(db: DbSession) -> ApiResponse[dict[str, Any]]:
    all_rows = (await db.execute(select(EvalDimensionScore))).scalars().all()
    reviewed = [r for r in all_rows if r.human_override_score is not None]

    pairs = [(r.score >= 0.7, (r.human_override_score or 0.0) >= 0.7) for r in reviewed]
    kappa = _compute_cohens_kappa(pairs)
    spearman = _compute_spearman(
        [r.score for r in reviewed],
        [r.human_override_score or 0.0 for r in reviewed],
    )
    mae = (
        round(
            sum(abs(r.score - (r.human_override_score or 0.0)) for r in reviewed) / len(reviewed),
            4,
        )
        if reviewed
        else None
    )
    tier_counts = Counter(r.judge_tier for r in all_rows)
    audited_rows = [r for r in all_rows if r.is_audit_sampled]
    comparable_audits = [r for r in audited_rows if r.l1_score is not None]
    l1_l2_agreement = (
        round(
            sum(1 for r in comparable_audits if (r.score >= 0.7) == ((r.l1_score or 0.0) >= 0.7))
            / len(comparable_audits),
            4,
        )
        if comparable_audits
        else None
    )

    # Self-preference bias check between active target & strong judge providers
    providers = (
        await db.execute(select(ModelProvider).where(ModelProvider.is_active.is_(True)))
    ).scalars().all()
    target_p = next((p for p in providers if p.role == "target"), None)
    strong_p = next((p for p in providers if p.role == "strong_judge"), None)
    self_pref_warn = False
    self_pref_detail = None
    if target_p and strong_p and check_self_preference_risk(target_p.model_id, strong_p.model_id):
        self_pref_warn = True
        self_pref_detail = (
            f"被测模型 ({target_p.model_id}) 与 L2 强仲裁 ({strong_p.model_id}) 同源，"
            "建议切换异构强裁判以降低自偏好偏置"
        )

    return ok(
        {
            "total_scores": len(all_rows),
            "human_reviewed_count": len(reviewed),
            "cohens_kappa": kappa,
            "spearman_rho": spearman,
            "mae": mae,
            "healthy": kappa is None or kappa >= 0.75,
            "tier_distribution": dict(tier_counts),
            "l1_audit_sampled_count": len(audited_rows),
            "l1_l2_agreement_rate": l1_l2_agreement,
            "self_preference_warning": self_pref_warn,
            "self_preference_detail": self_pref_detail,
        }
    )
