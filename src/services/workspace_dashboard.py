"""Project workspace artifacts onto compact market dashboard cards."""
from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import load_only

from src.storage import (
    WorkspaceArtifactRecord as Artifact, WorkspaceMarketSubscriptionRecord as Subscription,
    WorkspaceRunRecord as Run, WorkspaceScheduleRecord as Schedule, WorkspaceTaskRecord as Task,
)


def _object(value):
    return value if isinstance(value, dict) else {}


def _summary_text(data):
    for key in ("analysis_summary", "summary", "conclusion", "analysisSummary",
                "investmentConclusion", "recommendation", "stance", "overview", "content"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            nested = _summary_text(value)
            if nested:
                return nested
    return ""


def artifact_summary(content: Any, text: str | None = None, kind: str | None = None) -> dict[str, Any]:
    """Preserve legacy flat summaries and retain zero as an explicit screening result."""
    data = _object(content)
    kind = kind or data.get("contract")
    result = _object(data.get("result")) or data
    report = _object(result.get("report")) if kind == "ResearchReport" else {}
    details = _object(report.get("details"))
    summary = _summary_text(report) or _summary_text(result) or _summary_text(data)
    if not summary and text:
        summary = re.sub(r"\s+", " ", re.sub(r"[#*`>|]", " ", text)).strip()
    risks = (details.get("risk_warning") or result.get("llm_portfolio_risk")
             or data.get("risks") or data.get("risk") or data.get("keyRisks") or [])
    if isinstance(risks, str):
        risks = [risks]
    confidence = _object(report.get("summary")).get("confidence", data.get("confidence"))
    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
        confidence = float(confidence)
        if 1 < confidence <= 100:
            confidence /= 100
        if not 0 <= confidence <= 1:
            confidence = None
    else:
        confidence = None
    card = {
        "text": summary[:320],
        "risks": [str(item)[:160] for item in risks[:3]] if isinstance(risks, list) else [],
        "confidence": confidence,
    }
    if kind == "CandidateList" and isinstance(result.get("candidates"), list):
        card["candidateCount"] = len(result["candidates"])
        if isinstance(data.get("asOf"), str):
            card["asOf"] = data["asOf"][:64]
        for source, target in (("snapshot_count", "scannedCount"), ("universe_size", "universeSize")):
            value = result.get(source)
            if type(value) is int and value >= 0:
                card[target] = value
    return card


def _valid_json(column):
    # Some old records contain raw text. Guard extraction even when SQL
    # optimizers reorder the predicates.
    return case((func.json_valid(column), column), else_="{}")


def _latest_reports(session, task_ids):
    """Rank IDs first, so large historical report bodies stay in the database."""
    primary = Artifact.artifact_type.in_(("CandidateList", "ResearchReport", "ExpertReview", "TradeProposal"))
    formal = or_(
        Run.trigger_type == "agent_tool",
        func.json_extract(_valid_json(Run.task_snapshot_json), "$.config.strategyVersionId").is_not(None),
        func.json_extract(_valid_json(Run.result_summary_json), "$.workflowProduced") == 1,
    )
    # A strategy can persist its result before a later interpretation fails.
    # Ordinary model output from failed runs cannot replace the last success.
    partial = and_(
        Run.status.in_(("failed", "cancelled")), formal,
        Artifact.artifact_type.in_(("CandidateList", "ResearchReport")),
        func.json_extract(_valid_json(Artifact.content_json), "$.status") == "success",
        func.json_type(_valid_json(Artifact.content_json), "$.result") == "object",
    )
    rank = func.row_number().over(partition_by=Run.task_id, order_by=(
        Run.completed_at.desc(), Run.created_at.desc(), Run.id.desc(),
        case((primary, 0), else_=1), Artifact.created_at, Artifact.id,
    ))
    ranked = select(Run.task_id, Run.data_snapshot_id, Artifact.id, rank.label("rank")).join(
        Artifact, Artifact.run_id == Run.id,
    ).where(
        Run.task_id.in_(task_ids), Artifact.artifact_type != "ExpertOpinion",
        or_(Run.status == "completed", partial),
    ).subquery()
    rows = session.execute(select(ranked.c.task_id, ranked.c.data_snapshot_id, Artifact)
                           .join(Artifact, Artifact.id == ranked.c.id).where(ranked.c.rank == 1))
    return {task_id: (artifact, snapshot_id) for task_id, snapshot_id, artifact in rows}


def subscriptions(session, market):
    """Fetch cards, latest executions, published results and schedules in four queries."""
    query = select(Subscription, Task).join(Task, Task.id == Subscription.task_id).where(Task.archived_at.is_(None))
    task_ids = query.with_only_columns(Subscription.task_id)
    if market:
        query = query.where(Subscription.market == market)
        task_ids = task_ids.where(Subscription.market == market)
    rows = session.execute(query.order_by(
        Subscription.market, Subscription.position, Subscription.created_at, Subscription.id,
    )).all()
    if not rows:
        return
    rank = func.row_number().over(partition_by=Run.task_id, order_by=(Run.created_at.desc(), Run.id.desc()))
    ranked = select(Run.id, rank.label("rank")).where(Run.task_id.in_(task_ids)).subquery()
    runs = session.scalars(select(Run).join(ranked, ranked.c.id == Run.id).where(ranked.c.rank == 1)
                           .options(load_only(Run.task_id, Run.status, Run.error_code, Run.error_message,
                                              Run.started_at, Run.completed_at, Run.created_at)))
    latest = {run.task_id: run for run in runs}
    reports = _latest_reports(session, task_ids)
    schedules = defaultdict(list)
    for schedule in session.scalars(select(Schedule).where(Schedule.task_id.in_(task_ids))
                                    .order_by(Schedule.updated_at.desc(), Schedule.id)):
        schedules[schedule.task_id].append(schedule)
    for row, task in rows:
        artifact, snapshot_id = reports.get(row.task_id, (None, None))
        yield row, task, latest.get(row.task_id), artifact, snapshot_id, schedules[row.task_id]
