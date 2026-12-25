"""A late queue callback must never revive a recovered or already active Run."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from sqlalchemy import select

from src.services import workspace_external_runs as external
from src.services.workspace_service import WorkspaceError
from src.storage import WorkspaceRunRecord
from tests import test_workspace_service as fixtures

workspace = fixtures.workspace


def test_external_callback_preserves_return_and_cannot_repeat(workspace):
    run_id = external.begin(workspace, "research", "example", "CN", {}, {})
    result = {"status": "success", "result": "saved"}
    callback = Mock(return_value=result)
    assert external.execute(workspace, run_id, callback, "ResearchReport") is result
    with pytest.raises(WorkspaceError, match="未重复执行"):
        external.execute(workspace, run_id, callback, "ResearchReport")
    callback.assert_called_once()
    assert len(workspace.get_run(run_id)["artifacts"]) == 1


def test_competing_callback_cannot_take_over_running_task(workspace):
    run_id = external.begin(workspace, "research", "example", "CN", {}, {})
    with workspace.db.session_scope() as session:
        session.get(WorkspaceRunRecord, run_id).status = "running"
    callback = Mock(return_value={"status": "success"})
    with pytest.raises(WorkspaceError, match="未重复执行"):
        external.execute(workspace, run_id, callback, "ResearchReport")
    callback.assert_not_called()
    assert workspace.get_run(run_id)["status"] == "running"


def test_recovered_review_releases_lock_without_redispatch(workspace):
    from api.v1.endpoints import analysis

    queue = Mock()
    queue.submit_background_task.return_value = SimpleNamespace(task_id="test")
    config = SimpleNamespace(report_language="zh", market_review_region="cn")
    token = object()
    with patch.object(analysis, "_try_acquire_market_review_lock", return_value=token), \
         patch.object(analysis, "_release_market_review_lock") as release, \
         patch.object(analysis, "get_task_queue", return_value=queue), \
         patch.object(analysis, "_run_market_review_background", return_value={"result": "unwanted"}) as review:
        analysis.trigger_market_review(analysis.MarketReviewRequest(send_notification=False), config)
        assert workspace.reconcile_interrupted_runs() == 1
        late_callback = queue.submit_background_task.call_args.args[0]
        with pytest.raises(WorkspaceError, match="未重复执行"):
            late_callback()
        review.assert_not_called()
        release.assert_called_once_with(token)
    with workspace.db.get_session() as session:
        run = session.scalars(select(WorkspaceRunRecord)).one()
        assert run.status == "failed" and run.error_code == "runtime_restarted"


def test_recovered_simulation_audit_cannot_restart_engine(workspace):
    from src.services.simulation_portfolio_service import SimulationPortfolioService
    from tests.test_simulation_portfolios import config, run_sync

    service = SimulationPortfolioService(workspace.db, Mock())
    portfolio = service.create(config())
    begin = external.begin

    def interrupted(*args, **kwargs):
        run_id = begin(*args, **kwargs)
        assert workspace.reconcile_interrupted_runs() == 1
        return run_id

    with patch.object(external, "begin", side_effect=interrupted), \
         patch.object(service, "_load", return_value=({}, {}, None)) as load:
        run_sync(service, portfolio["id"])
        load.assert_not_called()
    assert not service.detail(portfolio["id"])["busy"]
    with workspace.db.get_session() as session:
        run = session.scalars(select(WorkspaceRunRecord)).one()
        assert run.status == "failed" and run.error_code == "runtime_restarted"
        assert not workspace.get_run(run.id)["artifacts"]


def test_review_submission_error_releases_lock_even_if_ledger_write_fails(workspace):
    from api.v1.endpoints import analysis

    queue = Mock()
    queue.submit_background_task.side_effect = RuntimeError("queue closed")
    token = object()
    config = SimpleNamespace(report_language="zh", market_review_region="cn")
    with patch.object(analysis, "_try_acquire_market_review_lock", return_value=token), \
         patch.object(analysis, "_release_market_review_lock") as release, \
         patch.object(analysis, "get_task_queue", return_value=queue), \
         patch.object(type(workspace), "_finish_run", side_effect=RuntimeError("ledger unavailable")):
        with pytest.raises(RuntimeError):
            analysis.trigger_market_review(analysis.MarketReviewRequest(send_notification=False), config)
        release.assert_called_once_with(token)
