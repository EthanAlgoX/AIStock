"""List and detail views agree without decoding every report on every refresh."""
import json
from unittest.mock import patch

import pytest

from src.services.workspace_external_runs import begin
from src.services.workspace_inputs import history
from src.storage import WorkspaceRunRecord
from tests.test_workspace_dashboard import count_selects
from tests.test_workspace_service import workspace  # noqa: F401


def test_stock_filter_includes_failed_portfolio_runs_without_matching_substrings(workspace):
    run = begin(workspace, "trading", "示例 000002", "CN",
                {"symbols": ["000001", "600519", "600519"]}, {}, trigger="manual")
    workspace._finish_run(run, "failed", error_message="missing data")
    for code in ("600519", "sh600519", "600519.SH", "000001"):
        page = history(workspace, stock=code, status="failed")
        assert page["total"] == 1
        assert page["items"][0]["id"] == run
    for code in ("60051", "000002"):
        assert history(workspace, stock=code)["total"] == 0
    resolved = begin(workspace, "trading", "动态持仓", "CN",
                     {"universeMode": "portfolio", "resolvedUniverse": {"symbols": ["600519"]}},
                     {}, trigger="manual")
    workspace._finish_run(resolved, "failed", error_message="missing data")
    page = history(workspace, stock="sh600519", status="failed")
    assert page["total"] == 2
    assert {item["id"] for item in page["items"]} == {run, resolved}
    assert history(workspace, stock="60051")["total"] == 0


def make_pair(workspace):
    subject = {"stock": "600519"}
    source = begin(workspace, "research", "caller", "CN", subject, {}, trigger="manual")
    target = begin(workspace, "research", "report", "CN", subject, {})
    result = {"status": "success", "result": {"report": {"summary": {"analysis_summary": "x" * 200000}}}}
    workspace._store_artifact(target, "ResearchReport", "report", result)
    workspace._finish_run(target, "completed")
    workspace._store_artifact(source, "AgentResponse", "reference", {}, text=f"see /runs/{target}")
    workspace._finish_run(source, "completed")
    return source, target


@pytest.mark.parametrize("legacy", [False, True])
def test_list_and_history_keep_links_and_only_fetch_legacy_artifacts(workspace, legacy):
    source, target = make_pair(workspace)
    if legacy:
        with workspace.db.session_scope() as session:
            session.get(WorkspaceRunRecord, source).result_summary_json = "{}"
    with count_selects(workspace) as queries:
        runs = workspace.list_runs()
        page = history(workspace)
    assert page["items"] == runs
    assert page["statusCounts"] == {"completed": 2} and page["total"] == 2
    by_id = {r["id"]: r for r in runs}
    assert by_id[source]["primaryReportRunId"] == target
    assert by_id[target]["relatedRunIds"] == [source]
    for run in runs:
        detail = workspace.get_run(run["id"])
        assert not run["artifacts"] and detail["artifacts"]
        assert detail["outcome"] == run["outcome"]
        assert detail["resultSummary"] == run["resultSummary"]
        assert "_listing" not in run["resultSummary"]
        assert "x" * 1000 not in json.dumps(run)
    assert sum("FROM workspace_artifacts" in sql for sql in queries) == (1 if legacy else 0)
    if not legacy:
        assert len(queries) == 3


def test_standalone_tool_and_pending_runs_skip_artifacts(workspace):
    result = {"contract": "CandidateList", "workflowVersionId": 123,
              "status": "success", "result": {"candidates": []}}
    with patch("src.services.strategy_definition_service.StrategyDefinitionService.get_version",
               return_value={"screeningPolicy": {"market": "cn"}}):
        target = workspace.record_workflow_result(result, {})
    active = begin(workspace, "research", "pending", "CN", {}, {})
    workspace._store_artifact(active, "AgentResponse", "in progress", {})
    with count_selects(workspace) as queries:
        items = {r["id"]: r for r in history(workspace)["items"]}
    assert items[target]["outcome"]["status"] == "empty"
    assert items[active]["outcome"]["status"] == "pending"
    assert not any("FROM workspace_artifacts" in sql for sql in queries)


def test_broken_derived_metadata_falls_back_to_ledger(workspace):
    _, target = make_pair(workspace)
    with workspace.db.session_scope() as session:
        run = session.get(WorkspaceRunRecord, target)
        run.result_summary_json = '{"_listing":{"version":-1,"outcome":{"status":"bad"}}}'
    item = next(i for i in workspace.list_runs() if i["id"] == target)
    assert item["outcome"]["status"] == "produced"
    assert "_listing" not in item["resultSummary"]


def test_result_received_after_finish_does_not_leave_stale_outcome(workspace):
    run_id = begin(workspace, "screening", "result", "CN", {}, {})
    workspace._finish_run(run_id, "completed")
    assert workspace.list_runs()[0]["outcome"]["status"] == "unverified"
    workspace._store_artifact(run_id, "CandidateList", "result",
                              {"status": "success", "result": {"candidates": []}})
    detail = workspace.get_run(run_id)
    assert detail["outcome"]["status"] == "empty"
    assert history(workspace)["items"][0]["outcome"] == detail["outcome"]


def test_legacy_listing_reuses_summary_until_new_evidence_arrives(workspace):
    from src.services.workspace_service import WorkspaceService
    run_id = begin(workspace, "screening", "old result", "CN", {}, {})
    workspace._finish_run(run_id, "completed")
    with workspace.db.session_scope() as session:
        session.get(WorkspaceRunRecord, run_id).result_summary_json = "{}"
    with count_selects(workspace) as queries:
        old = history(workspace)["items"][0]
        assert old["outcome"]["status"] == "unverified"
        old["outcome"]["status"] = "tampered"
        assert WorkspaceService(workspace.db).list_runs()[0]["outcome"]["status"] == "unverified"
    assert sum("FROM workspace_artifacts" in sql for sql in queries) == 1
    with workspace.db.get_session() as session:
        assert session.get(WorkspaceRunRecord, run_id).result_summary_json == "{}"
    workspace._store_artifact(run_id, "CandidateList", "result",
                              {"status": "success", "result": {"candidates": []}})
    assert history(workspace)["items"][0]["outcome"]["status"] == "empty"
