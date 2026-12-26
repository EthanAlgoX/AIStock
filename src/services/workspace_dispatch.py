"""Track each workspace schedule launch separately from execution of its Run."""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import uuid

from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.sqlite import insert

from src.storage import (
    WorkspaceScheduleDispatchRecord as Dispatch,
    WorkspaceScheduleRecord as Schedule,
    WorkspaceTaskRecord as Task,
)


logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
RETRY_DELAY = timedelta(minutes=1)
LEASE = timedelta(minutes=10)


def has_current_task():
    """A schedule must belong to a live task, even on databases predating archival checks."""
    return select(Task.id).where(
        Task.id == Schedule.task_id, Task.archived_at.is_(None),
    ).exists()


@dataclass(frozen=True)
class Claim:
    schedule_id: str
    task_id: str
    token: str
    attempted_at: datetime
    attempts: int = 1


# Keep create_run's public trigger contract. Only the synchronous caller consumes
# the claim. A nested run or a worker inheriting this context cannot take it.
_current: ContextVar[Claim | None] = ContextVar("schedule_dispatch", default=None)


def take_claim():
    claim = _current.get()
    _current.set(None)
    return claim


def register(session, schedule, token, now):
    """Called in the same transaction as the compare-and-set of next_run_at."""
    result = session.execute(insert(Dispatch).values(
        schedule_id=schedule.id, due_at=schedule.next_run_at, token=token,
        attempted_at=now, attempts=1, status="claimed",
    ).on_conflict_do_nothing(index_elements=["schedule_id", "due_at"]))
    if not result.rowcount:
        # An edit can move next_run_at back to a previously accepted slot.
        _release(session, schedule.id, token)
        return None
    return Claim(schedule.id, schedule.task_id, token, now)


def _release(session, schedule_id, token, **values):
    session.execute(update(Schedule).where(
        Schedule.id == schedule_id, Schedule.claim_token == token,
    ).values(claim_token=None, claimed_at=None, **values).execution_options(synchronize_session=False))


def _finish(session, claim, status, *, run_id=None, code=None, message=None, retry_at=None):
    statement = update(Dispatch).where(
        Dispatch.token == claim.token, Dispatch.status == "claimed", Dispatch.run_id.is_(None),
    )
    if run_id:
        # Preflight may outlive a pause, an archive or a deletion. Make the
        # last eligibility check part of the same write that commits the Run.
        # A lease expiring by itself must not revoke a live occurrence.
        statement = statement.where(select(Schedule.id).join(Task, Task.id == Schedule.task_id).where(
            Schedule.id == claim.schedule_id, Schedule.task_id == claim.task_id,
            Schedule.enabled.is_(True), Task.enabled.is_(True), Task.archived_at.is_(None),
        ).exists())
    changed = session.execute(statement.values(
        status=status, run_id=run_id, error_code=code, message=message, retry_at=retry_at)
        .execution_options(synchronize_session=False)).rowcount
    if changed:
        values = dict(last_run_at=claim.attempted_at, last_run_id=run_id) if run_id else {}
        _release(session, claim.schedule_id, claim.token, **values)
    return changed


def attach_run(session, claim, run_id, *, reused=False):
    """Commit the association with the Run before its worker is submitted."""
    if not _finish(session, claim, "skipped" if reused else "launched", run_id=run_id,
                   message="已有本期研究，已复用原运行。" if reused else None):
        from src.services.workspace_service import WorkspaceError
        raise WorkspaceError("task_disabled", "计划或任务已失效，已跳过本次运行。", 409)


def claim_retries(session, now):
    rows = session.scalars(select(Dispatch).where(
        Dispatch.status == "retrying", Dispatch.retry_at <= now,
    ).order_by(Dispatch.retry_at).limit(20)).all()
    for row in rows:
        # Take only unlaunched work. A second poller, even with a stale read,
        # must fail this update before it can acquire the schedule.
        token = uuid.uuid4().hex
        changed = session.execute(update(Dispatch).where(
            Dispatch.token == row.token, Dispatch.status == "retrying", Dispatch.run_id.is_(None),
        ).values(token=token, status="claimed", attempted_at=now, retry_at=None, error_code=None, message=None)
            .execution_options(synchronize_session=False)).rowcount
        if not changed:
            continue
        schedule = session.scalar(select(Schedule).where(
            Schedule.id == row.schedule_id, has_current_task(),
        ).execution_options(populate_existing=True))
        if (not schedule or not schedule.enabled or schedule.claim_token or schedule.next_run_at <= now):
            session.execute(update(Dispatch).where(Dispatch.token == token).values(
                status="skipped", message="计划已停用、移除或已到下一期，跳过本次重试。",
            ).execution_options(synchronize_session=False))
            continue
        schedule.claim_token, schedule.claimed_at = token, now
        row.attempts += 1
        yield Claim(schedule.id, schedule.task_id, token, now, row.attempts)


def launch(workspace, claims):
    from src.services.workspace_service import WorkspaceError

    run_ids = []
    for claim in claims:
        context = _current.set(claim)
        try:
            run = workspace.create_run(claim.task_id, trigger_type="schedule")
            if _current.get() is not None:
                # An alternative launcher returning an existing Run may not
                # have used WorkspaceService._create_run's transaction.
                with workspace.db.session_scope() as session:
                    attach_run(session, claim, run["id"])
            run_ids.append(run["id"])
        except Exception as exc:
            known = isinstance(exc, WorkspaceError)
            code = exc.code if known else "schedule_launch_failed"
            message = exc.message if known else "定时任务启动失败，请检查服务日志。"
            status, retry_at = "failed", None
            if code == "workspace_busy" and claim.attempts < MAX_ATTEMPTS:
                # Capacity is checked before creating a Run. Never retry queue
                # errors or any ambiguous failure after the commit.
                status, retry_at = "retrying", claim.attempted_at + RETRY_DELAY
            elif code in {"holding_closed", "task_disabled", "task_not_found"}:
                status = "skipped"
            if status == "failed":
                logger.exception("Failed to launch workspace schedule %s", claim.schedule_id)
            with workspace.db.session_scope() as session:
                _finish(session, claim, status, code=code, message=message, retry_at=retry_at)
        finally:
            _current.reset(context)
    return run_ids


def interrupt(session):
    """At process startup, mark abandoned claims without replaying them.

    An expired lease alone does not invalidate a slow but still live preflight.
    """
    # Older clients could switch archived watch plans back on. Retain the
    # schedule and its dispatch history, but reconcile that stale flag once.
    session.execute(update(Schedule).where(
        Schedule.enabled.is_(True), ~has_current_task(),
    ).values(enabled=False).execution_options(synchronize_session=False))
    pending = select(Dispatch).where(Dispatch.status == "claimed")
    for row in session.scalars(pending):
        changed = session.execute(update(Dispatch).where(
            Dispatch.token == row.token, Dispatch.status == "claimed",
        ).values(status="interrupted", error_code="schedule_interrupted",
                 message="定时任务启动中断，未创建运行。请检查后手动运行。")
            .execution_options(synchronize_session=False)).rowcount
        if changed:
            _release(session, row.schedule_id, row.token)


def fail_run(session, run_id, error_code, message):
    session.execute(update(Dispatch).where(
        Dispatch.run_id == run_id, Dispatch.status == "launched",
    ).values(status="interrupted" if error_code == "runtime_restarted" else "failed",
             error_code=error_code, message=message))


def list_schedules(workspace):
    from src.services.workspace_service import _iso

    # The composite primary key bounds the latest-slot lookup for each schedule.
    latest = select(func.max(Dispatch.due_at)).where(
        Dispatch.schedule_id == Schedule.id,
    ).correlate(Schedule).scalar_subquery()
    query = select(Schedule, Dispatch).outerjoin(Dispatch, and_(
        Dispatch.schedule_id == Schedule.id, Dispatch.due_at == latest,
    )).where(has_current_task()).order_by(Schedule.updated_at.desc(), Schedule.id)
    items = []
    with workspace.db.get_session() as session:
        for schedule, dispatch in session.execute(query):
            item = workspace._schedule_item(schedule)
            if dispatch:
                item["lastDispatch"] = dict(
                    status=dispatch.status, dueAt=_iso(dispatch.due_at), attempts=dispatch.attempts,
                    runId=dispatch.run_id, retryAt=_iso(dispatch.retry_at),
                    errorCode=dispatch.error_code, message=dispatch.message,
                )
            items.append(item)
    return items
