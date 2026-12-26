"""Persist schedule occurrences without replaying work that may have started."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import select

from src.services.portfolio_research_service import PortfolioResearchService
from src.services.workspace_service import WorkspaceError
from src.storage import WorkspaceRunRecord, WorkspaceScheduleDispatchRecord, WorkspaceScheduleRecord
from tests import test_workspace_service as fixtures

workspace = fixtures.workspace
NOW = datetime(2026, 9, 1, 8, 30)


@pytest.fixture(autouse=True)
def isolated_signals(monkeypatch):
    # The interrupted and mocked queue tests intentionally leave workers unstarted.
    monkeypatch.setattr("src.services.workspace_service._CANCEL_EVENTS", {})


@pytest.fixture
def daily(workspace):
    task = workspace.create_task(fixtures._task_payload())
    saved = workspace.create_schedule({
        "taskId": task["id"], "name": "daily", "scheduleMode": "daily",
        "runAt": "16:30", "timezone": "Asia/Shanghai",
    })
    with workspace.db.session_scope() as session:
        session.get(WorkspaceScheduleRecord, saved["id"]).next_run_at = NOW
    return saved


def test_interrupted_before_launch_is_visible_and_never_replayed(workspace, daily):
    with patch.object(workspace, "create_run", side_effect=SystemExit):
        with pytest.raises(SystemExit):
            workspace.run_due_schedules(NOW)
    saved = workspace.list_schedules()[0]
    assert saved["nextRunAt"] == "2026-09-02T08:30:00Z"
    assert saved["lastDispatch"]["dueAt"] == "2026-09-01T08:30:00Z"
    workspace.reconcile_interrupted_runs()
    dispatch = workspace.list_schedules()[0]["lastDispatch"]
    assert dispatch["status"] == "interrupted" and dispatch["message"]
    assert dispatch["runId"] is None
    with patch.object(workspace, "create_run") as create:
        assert workspace.run_due_schedules(NOW + timedelta(minutes=11)) == []
        create.assert_not_called()


@pytest.mark.parametrize("eventual_success", [False, True])
def test_busy_preflight_has_bounded_retries(workspace, daily, eventual_success):
    busy = WorkspaceError("workspace_busy", "正在执行其他任务", 429)
    effects = [busy, busy, {"id": "scheduled"} if eventual_success else busy]
    with patch.object(workspace, "create_run", side_effect=effects) as create:
        assert workspace.run_due_schedules(NOW) == []
        dispatch = workspace.list_schedules()[0]["lastDispatch"]
        assert dispatch["status"] == "retrying" and dispatch["attempts"] == 1
        assert dispatch["retryAt"] == "2026-09-01T08:31:00Z"
        assert workspace.run_due_schedules(NOW + timedelta(seconds=59)) == []
        assert create.call_count == 1
        assert workspace.run_due_schedules(NOW + timedelta(minutes=1)) == []
        launched = workspace.run_due_schedules(NOW + timedelta(minutes=2))
        assert launched == (["scheduled"] if eventual_success else [])
        assert workspace.run_due_schedules(NOW + timedelta(minutes=3)) == []
        assert create.call_count == 3
    saved = workspace.list_schedules()[0]
    dispatch = saved["lastDispatch"]
    assert dispatch["attempts"] == 3 and dispatch["retryAt"] is None
    assert dispatch["status"] == ("launched" if eventual_success else "failed")
    assert saved["lastRunId"] == dispatch["runId"] == ("scheduled" if eventual_success else None)
    assert saved["nextRunAt"] == "2026-09-02T08:30:00Z"


def test_pause_before_busy_retry_skips_without_launch(workspace, daily):
    busy = WorkspaceError("workspace_busy", "正在执行其他任务", 429)
    with patch.object(workspace, "create_run", side_effect=busy) as create:
        workspace.run_due_schedules(NOW)
        workspace.update_schedule(daily["id"], {"enabled": False})
        workspace.run_due_schedules(NOW + timedelta(minutes=1))
        assert create.call_count == 1
    assert workspace.list_schedules()[0]["lastDispatch"]["status"] == "skipped"


def test_refollowing_one_symbol_only_exposes_the_replacement_plan(workspace):
    research = PortfolioResearchService(workspace)
    research.create_watch("600519", "cn")
    previous = research.configure_watch("600519", {"dailyEnabled": True})
    research.remove_watch("600519")
    assert workspace.list_schedules() == []
    with workspace.db.session_scope() as session:
        # Some legacy clients could enable a schedule after removing the watch.
        session.get(WorkspaceScheduleRecord, previous["schedule"]["id"]).enabled = True
    research.create_watch("600519", "cn")
    current = research.configure_watch("600519", {"dailyEnabled": True, "intervalDays": 3})
    assert previous["task"]["id"] != current["task"]["id"]
    assert current["schedule"]["intervalDays"] == 3
    assert [item["id"] for item in workspace.list_schedules()] == [current["schedule"]["id"]]


def test_archived_plan_cannot_reappear_or_dispatch(workspace, daily):
    workspace.create_market_subscription({"taskId": daily["taskId"]})
    workspace.archive_task(daily["taskId"])
    assert workspace.list_schedules() == []
    assert workspace.list_market_subscriptions() == []
    with pytest.raises(WorkspaceError) as missing:
        workspace.update_schedule(daily["id"], {"enabled": True})
    assert missing.value.status_code == 404

    # Simulate a watch removed and then re-enabled by an older client.
    with workspace.db.session_scope() as session:
        session.get(WorkspaceScheduleRecord, daily["id"]).enabled = True
    with patch.object(workspace, "create_run") as launch:
        assert workspace.run_due_schedules(NOW) == []
        launch.assert_not_called()
    workspace.reconcile_interrupted_runs()
    with workspace.db.get_session() as session:
        assert not session.get(WorkspaceScheduleRecord, daily["id"]).enabled
        assert session.scalar(select(WorkspaceScheduleDispatchRecord)) is None

    replacement = workspace.create_task(fixtures._task_payload())
    saved = workspace.create_schedule({**daily, "taskId": replacement["id"]})
    assert workspace.list_schedules() == [saved]


def test_archived_schedule_cannot_retry_even_if_legacy_flag_is_on(workspace, daily):
    with patch.object(workspace, "create_run", side_effect=WorkspaceError("workspace_busy", "busy", 429)) as launch:
        workspace.run_due_schedules(NOW)
        workspace.archive_task(daily["taskId"])
        with workspace.db.session_scope() as session:
            session.get(WorkspaceScheduleRecord, daily["id"]).enabled = True
        workspace.run_due_schedules(NOW + timedelta(minutes=1))
        assert launch.call_count == 1
    with workspace.db.get_session() as session:
        assert session.scalar(select(WorkspaceScheduleDispatchRecord)).status == "skipped"


@pytest.mark.parametrize("change", ["pause", "archive", "delete"])
def test_schedule_revoked_during_preflight_does_not_commit_a_run(workspace, daily, change):
    original = workspace._capability_snapshot

    def revoke(capabilities):
        if change == "pause":
            workspace.update_schedule(daily["id"], {"enabled": False})
        elif change == "archive":
            workspace.archive_task(daily["taskId"])
        else:
            workspace.delete_schedule(daily["id"])
        return original(capabilities)

    with patch.object(workspace, "_capability_snapshot", side_effect=revoke), \
            patch("src.services.workspace_service._WORKERS") as workers:
        assert workspace.run_due_schedules(NOW) == []
        workers.submit.assert_not_called()
    with workspace.db.get_session() as session:
        assert session.scalar(select(WorkspaceRunRecord)) is None
        dispatch = session.scalar(select(WorkspaceScheduleDispatchRecord))
        assert dispatch.status == "skipped" and dispatch.run_id is None


def test_non_busy_failure_is_visible_without_retry(workspace, daily):
    with patch.object(workspace, "create_run", side_effect=RuntimeError("private detail")) as create:
        workspace.run_due_schedules(NOW)
        workspace.run_due_schedules(NOW + timedelta(minutes=2))
        assert create.call_count == 1
    dispatch = workspace.list_schedules()[0]["lastDispatch"]
    assert dispatch["status"] == "failed" and dispatch["message"]
    assert "private detail" not in dispatch["message"]


def test_run_link_committed_before_queue_and_not_replayed_on_restart(workspace, daily):
    def crash_after_commit(_, run_id, cancel_event):
        schedule = workspace.list_schedules()[0]
        assert schedule["lastRunId"] == schedule["lastDispatch"]["runId"] == run_id
        raise SystemExit

    with patch("src.services.workspace_service._WORKERS") as workers:
        workers.submit.side_effect = crash_after_commit
        with pytest.raises(SystemExit):
            workspace.run_due_schedules(NOW)
        assert workspace.reconcile_interrupted_runs() == 1
        assert workspace.run_due_schedules(NOW + timedelta(minutes=2)) == []
        workers.submit.assert_called_once()
    with workspace.db.get_session() as session:
        run = session.scalars(select(WorkspaceRunRecord)).one()
        assert run.status == "failed" and run.error_code == "runtime_restarted"
        saved = workspace.list_schedules()[0]
        assert saved["lastRunId"] == saved["lastDispatch"]["runId"] == run.id
        assert saved["lastDispatch"]["status"] == "interrupted"


def test_same_due_time_cannot_launch_twice_even_after_schedule_edit(workspace, daily):
    with patch.object(workspace, "create_run", return_value={"id": "first"}) as create:
        assert workspace.run_due_schedules(NOW) == ["first"]
        with workspace.db.session_scope() as session:
            session.get(WorkspaceScheduleRecord, daily["id"]).next_run_at = NOW
        assert workspace.run_due_schedules(NOW) == []
        create.assert_called_once()
    assert workspace.list_schedules()[0]["nextRunAt"] == "2026-09-02T08:30:00Z"


def test_register_failure_rolls_back_schedule_advance(workspace, daily):
    with patch("src.services.workspace_dispatch.register", side_effect=RuntimeError("write failure")):
        with pytest.raises(RuntimeError, match="write failure"):
            workspace.run_due_schedules(NOW)
    saved = workspace.list_schedules()[0]
    assert saved["nextRunAt"] == "2026-09-01T08:30:00Z"
    assert not saved.get("lastDispatch")
    with patch.object(workspace, "create_run", return_value={"id": "recovered"}):
        assert workspace.run_due_schedules(NOW) == ["recovered"]


def test_queue_failure_keeps_run_link_without_retry(workspace, daily):
    with patch("src.services.workspace_service._WORKERS") as workers:
        workers.submit.side_effect = RuntimeError("pool shutdown")
        assert workspace.run_due_schedules(NOW) == []
        assert workspace.run_due_schedules(NOW + timedelta(minutes=2)) == []
        workers.submit.assert_called_once()
    saved = workspace.list_schedules()[0]
    dispatch = saved["lastDispatch"]
    assert saved["lastRunId"] == dispatch["runId"]
    assert dispatch["status"] == "failed" and dispatch["errorCode"] == "queue_unavailable"
    assert workspace.get_run(dispatch["runId"])["status"] == "failed"


def test_reused_watch_run_is_explicitly_skipped(workspace):
    task = workspace.create_task(fixtures._task_payload(
        "research", subject={"stock": "600519"}, config={"portfolioWatch": {"symbol": "600519"}},
    ))
    daily = workspace.create_schedule({"taskId": task["id"], "scheduleMode": "daily", "runAt": "16:30"})
    with workspace.db.session_scope() as session:
        session.get(WorkspaceScheduleRecord, daily["id"]).next_run_at = NOW
    with patch("src.services.workspace_service._WORKERS") as workers:
        first = workspace.create_run(task["id"])
        assert workspace.run_due_schedules(NOW) == [first["id"]]
        workers.submit.assert_called_once()
    saved = workspace.list_schedules()[0]
    assert saved["lastDispatch"]["status"] == "skipped"
    assert saved["lastDispatch"]["runId"] == first["id"]


def test_two_pollers_cannot_both_take_one_retry(workspace, daily):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from src.services.workspace_service import WorkspaceService

    busy = WorkspaceError("workspace_busy", "正在执行其他任务", 429)
    with patch.object(workspace, "create_run", side_effect=busy):
        assert workspace.run_due_schedules(NOW) == []
    other = WorkspaceService(workspace.db)
    ready = Barrier(2)

    def poll(service):
        ready.wait(timeout=5)
        return service.run_due_schedules(NOW + timedelta(minutes=1))

    with patch.object(WorkspaceService, "create_run", return_value={"id": "retry"}) as launch:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(poll, [workspace, other]))
        assert sorted(results) == [[], ["retry"]]
        launch.assert_called_once()
    assert workspace.list_schedules()[0]["lastDispatch"]["attempts"] == 2


def test_slow_accepted_occurrence_is_not_revoked_by_another_poll(workspace, daily):
    """Lease expiry allows later slots, without cancelling a preflight in progress."""
    def slow_preflight(*args, **kwargs):
        assert workspace.run_due_schedules(NOW + timedelta(minutes=11)) == []
        return {"id": "slow-run"}

    with patch.object(workspace, "create_run", side_effect=slow_preflight) as create:
        assert workspace.run_due_schedules(NOW) == ["slow-run"]
        create.assert_called_once()
    assert workspace.list_schedules()[0]["lastDispatch"]["runId"] == "slow-run"


def test_previous_database_provisions_dispatches_without_losing_plans(tmp_path):
    from sqlalchemy import create_engine, inspect
    from src.services.workspace_service import WorkspaceService
    from src.storage import Base, DatabaseManager, WorkspaceScheduleDispatchRecord, WorkspaceTaskRecord

    url = f"sqlite:///{tmp_path / 'previous.sqlite'}"
    previous = create_engine(url)
    name = WorkspaceScheduleDispatchRecord.__tablename__
    try:
        Base.metadata.create_all(previous, tables=[
            table for table in Base.metadata.tables.values() if table.name != name
        ])
        with previous.begin() as conn:
            conn.execute(WorkspaceTaskRecord.__table__.insert().values(
                id="existing-task", name="saved", market="CN", task_kind="screening", objective="review",
            ))
            conn.execute(WorkspaceScheduleRecord.__table__.insert().values(
                id="existing", task_id="existing-task", name="saved", schedule_mode="daily",
                run_at="16:30", timezone="Asia/Shanghai", next_run_at=NOW, last_run_id="prior-run",
            ))
        assert not inspect(previous).has_table(name)
    finally:
        previous.dispose()

    DatabaseManager.reset_instance()
    try:
        service = WorkspaceService(DatabaseManager(url))
        assert inspect(service.db._engine).has_table(name)
        saved, = service.list_schedules()
        assert saved["id"] == "existing" and saved["lastRunId"] == "prior-run"
        assert not saved.get("lastDispatch")
        with patch.object(service, "create_run", return_value={"id": "first-after-upgrade"}):
            assert service.run_due_schedules(NOW) == ["first-after-upgrade"]
        DatabaseManager.reset_instance()
        restored = WorkspaceService(DatabaseManager(url))
        assert restored.list_schedules()[0]["lastDispatch"]["runId"] == "first-after-upgrade"
    finally:
        DatabaseManager.reset_instance()
