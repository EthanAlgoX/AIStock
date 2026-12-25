"""A workspace Run has one durable terminal transition, including snapshot quality."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import Mock, patch

import pytest

from src.services import workspace_service
from tests import test_workspace_service as fixtures

workspace = fixtures.workspace


@pytest.fixture
def queued(workspace, monkeypatch):
    monkeypatch.setattr(workspace_service, "_WORKERS", Mock())
    task = workspace.create_task(fixtures._task_payload())
    run = workspace.create_run(task["id"])
    yield run["id"]
    workspace_service._CANCEL_EVENTS.pop(run["id"], None)


def test_quality_failure_cannot_rewrite_success(workspace, queued):
    seen = []

    def fail_quality(*args, **kwargs):
        # Other sessions must never see completed with pending quality.
        seen.append(workspace.get_run(queued)["status"])
        raise RuntimeError("invalid warning payload")

    with patch.object(workspace, "_mark_snapshot_quality", side_effect=fail_quality), patch.object(
        workspace, "_execute_agent_task", return_value={"success": True, "summary": {"model": "demo"}}
    ) as call:
        workspace._execute_run(queued, Event())
    call.assert_called_once()
    assert seen == ["running"]
    run = workspace.get_run(queued)
    assert run["status"] == "completed" and run["errorCode"] is None
    assert run["resultSummary"]["model"] == "demo"
    assert run["dataSnapshot"]["quality"]["status"] == "degraded"
    assert run["dataSnapshot"]["quality"]["warnings"]


def test_concurrent_completion_writes_only_one_result(workspace, queued):
    ready = Barrier(2)

    def complete(status):
        ready.wait(timeout=5)
        workspace._finish_run(queued, status, summary={"winner": status})

    with patch("src.services.user_activity_service.record_activity") as recorded:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(complete, ("completed", "failed")))
        recorded.assert_called_once()
    run = workspace.get_run(queued)
    assert run["status"] == run["resultSummary"]["winner"]
    workspace._finish_run(queued, "cancelled")
    assert workspace.get_run(queued) == run


def test_late_worker_cannot_execute_interrupted_run(workspace, queued):
    assert workspace.reconcile_interrupted_runs() == 1
    with patch.object(workspace, "_execute_agent_task") as call:
        workspace._execute_run(queued, Event())
    call.assert_not_called()
    result = workspace.get_run(queued)
    assert result["status"] == "failed" and result["errorCode"] == "runtime_restarted"
    assert result["dataSnapshot"]["quality"]["status"] == "degraded"


def test_failed_run_keeps_reason_and_marks_snapshot(workspace, queued):
    with patch.object(workspace, "_execute_agent_task", side_effect=ValueError("test error")):
        workspace._execute_run(queued, Event())
    result = workspace.get_run(queued)
    assert result["status"] == "failed" and result["errorMessage"] == "test error"
    assert result["dataSnapshot"]["quality"]["status"] == "degraded"


def test_cancelled_before_execution_has_no_pending_quality(workspace, queued):
    workspace.cancel_run(queued)
    with patch.object(workspace, "_execute_agent_task") as call:
        workspace._execute_run(queued, Event())
    call.assert_not_called()
    result = workspace.get_run(queued)
    assert result["status"] == "cancelled"
    assert result["dataSnapshot"]["quality"]["status"] == "degraded"


def test_duplicate_worker_leaves_active_cancel_signal_in_place(workspace, queued):
    from src.storage import WorkspaceRunRecord

    with workspace.db.session_scope() as session:
        session.get(WorkspaceRunRecord, queued).status = "running"
    signal = workspace_service._CANCEL_EVENTS[queued]
    with patch.object(workspace, "_execute_agent_task") as call:
        workspace._execute_run(queued, Event())
    call.assert_not_called()
    workspace.cancel_run(queued)
    assert signal.is_set()


def test_optional_chat_failure_does_not_undo_completed_report(workspace, queued):
    with patch("src.services.workspace_discussion.publish_chat_reply", side_effect=RuntimeError("offline")):
        assert workspace._finish_run(queued, "completed")
    saved = workspace.get_run(queued)
    assert saved["status"] == "completed"
    assert saved["resultSummary"]["chatReplyStatus"] == "failed"
    assert saved["dataSnapshot"]["quality"]["status"] == "unverified"
