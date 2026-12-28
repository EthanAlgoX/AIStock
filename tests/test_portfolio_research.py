from datetime import date
import json
from unittest.mock import Mock, patch

import pytest
from pydantic import ValidationError

from api.v1.schemas.workspace import PortfolioResearchRequest, PortfolioWatchCreateRequest
from src.services.portfolio_research_service import PortfolioResearchService, matching_context, portfolio_alerts, DEFAULT_RULES
from src.services.workspace_service import WorkspaceError
from src.storage import WorkspaceRunRecord
from tests.test_workspace_service import workspace, _empty_bindings  # noqa: F401


def holding(service, symbol="600519", market="cn", cost=100):
    account = service.portfolio.create_account(name="Test", broker=None, market=market, base_currency="CNY")
    service.portfolio.record_trade(account_id=account["id"], symbol=symbol, market=market,
                                   trade_date=date.today(), side="buy", quantity=10, price=cost, currency="CNY")
    return account["id"]


def test_account_context_preserves_separate_costs_and_normalizes_hk(workspace):
    service = PortfolioResearchService(workspace)
    a = holding(service, "HK00700", "hk", 100)
    b = holding(service, "hk00700", "hk", 200)
    context = matching_context(service.portfolio, "00700", market="HK")
    assert {p["account_id"] for p in context["positions"]} == {a, b}
    assert {p["avg_cost"] for p in context["positions"]} == {100, 200}
    assert "avg_cost" not in context
    assert matching_context(service.portfolio, "HK00700", a)["avg_cost"] == 100
    assert matching_context(service.portfolio, "600519") is None


@pytest.mark.parametrize("pnl,change,expected", [(-10, -6, ["loss_review", "sharp_fall"]),
                                               (20, 6, ["profit_review", "sharp_rise"]), (2, 1, [])])
def test_rules_are_review_labels_not_orders(pnl, change, expected):
    assert portfolio_alerts({"price_available": True, "price_stale": False, "unrealized_pnl_pct": pnl}, DEFAULT_RULES, change) == expected


def test_stale_or_missing_price_never_triggers_trade_review():
    assert portfolio_alerts({"price_available": True, "price_stale": True, "unrealized_pnl_pct": -99}, DEFAULT_RULES, -20) == ["price_unverified"]
    assert portfolio_alerts({"price_available": False}, DEFAULT_RULES) == ["price_unverified"]


def test_brief_text_never_serializes_raw_json():
    from src.services.portfolio_research_service import _brief_text
    assert _brief_text({"action": "sell"}) == ""
    assert _brief_text('{"action":"sell"}') == ""
    assert _brief_text('```json\n{}\n```') == ""
    assert _brief_text("a" * 500) == "a" * 400 + "…"


@pytest.mark.parametrize("payload", [{"rules": {"lossPct": float("nan")}}, {"runAt": "25:00"}, {"strategyVersionId": -1}])
def test_request_validation(payload):
    with pytest.raises(ValidationError):
        PortfolioResearchRequest(**payload)


def make_task(workspace, account_id, symbol="600519"):
    return workspace.create_task({"kind": "research", "name": "holding", "market": "CN", "objective": "review",
                                  "subject": {"stock": symbol}, "capabilities": _empty_bindings(),
                                  "config": {"portfolioHolding": {"accountId": account_id, "symbol": symbol}, "portfolioRules": DEFAULT_RULES}})


def test_run_dedup_freezes_context_and_closed_position_disables_schedule(workspace):
    service = PortfolioResearchService(workspace)
    account_id = holding(service)
    task = make_task(workspace, account_id)
    schedule = workspace.create_schedule({"taskId": task["id"], "scheduleMode": "daily", "runAt": "16:30", "timezone": "Asia/Shanghai"})
    with patch("src.services.workspace_service._WORKERS", Mock()):
        first = service.run(account_id, "600519")
        second = service.run(account_id, "600519")
    assert first["id"] == second["id"]
    assert first["taskSnapshot"]["portfolioContext"]["avg_cost"] == 100
    assert first["taskSnapshot"]["portfolioSession"]
    workspace._finish_run(first["id"], "completed", summary={})
    with patch("src.services.workspace_service._WORKERS", Mock()):
        assert workspace.create_run(task["id"], "schedule")["id"] == first["id"]
    service.portfolio.record_trade(account_id=account_id, symbol="600519", trade_date=date.today(), side="sell", quantity=10, price=110)
    with pytest.raises(WorkspaceError, match="清仓"):
        workspace.create_run(task["id"], "schedule")
    assert next(s for s in workspace.list_schedules() if s["id"] == schedule["id"])["enabled"] is False


def test_dashboard_no_llm_and_run_failure_remains_visible(workspace):
    service = PortfolioResearchService(workspace)
    account_id = holding(service)
    task = make_task(workspace, account_id)
    with patch("src.services.workspace_service._WORKERS", Mock()):
        run = service.run(account_id, "600519")
    workspace._finish_run(run["id"], "failed", error_code="data_missing", error_message="No prices")
    dashboard = service.dashboard()
    item = dashboard["items"][0]
    assert item["accountId"] == account_id
    assert item["stockName"] == "贵州茅台"
    assert item["run"]["error"] == "No prices"
    assert item["run"]["status"] == "failed"
    assert item["brief"] is None
    assert item["alerts"] == ["price_unverified"]


def test_normal_research_gets_holdings_automatically(workspace):
    service = PortfolioResearchService(workspace)
    account_id = holding(service)
    task = workspace.create_task({"kind": "research", "name": "research", "market": "CN", "objective": "review", "subject": {"stock": "600519"}, "capabilities": _empty_bindings()})
    with patch("src.services.workspace_service._WORKERS", Mock()):
        run = workspace.create_run(task["id"])
    assert run["taskSnapshot"]["portfolioContext"]["account_id"] == account_id


def test_generic_task_updates_cannot_break_holding_contract(workspace):
    service = PortfolioResearchService(workspace)
    task = make_task(workspace, holding(service))
    with pytest.raises(WorkspaceError, match="同一只股票"):
        workspace.update_task(task["id"], {"subject": {"stock": "000001"}})
    with pytest.raises(WorkspaceError, match="阈值"):
        workspace.update_task(task["id"], {"config": {**task["config"], "portfolioRules": {"lossPct": "10", "profitPct": 20, "dailyMovePct": 5}}})
    assert workspace.get_task(task["id"])["subject"]["stock"] == "600519"


def test_daily_plan_default_has_no_experts_and_persists_schedule(workspace):
    service = PortfolioResearchService(workspace)
    account_id = holding(service)
    plan = service.plan(account_id, "600519")
    assert plan["task"]["capabilities"]["expertIds"] == []
    saved = service.configure(account_id, "600519", {"dailyEnabled": True})
    assert saved["schedule"]["enabled"] is True
    assert saved["schedule"]["timezone"] == "Asia/Shanghai"
    assert saved["task"]["config"]["portfolioRules"] == DEFAULT_RULES
    again = service.configure(account_id, "600519", {"dailyEnabled": False})
    assert again["task"]["id"] == saved["task"]["id"]
    assert again["schedule"]["id"] == saved["schedule"]["id"]
    assert again["schedule"]["enabled"] is False


@pytest.mark.parametrize("symbol,market,tz", [("HK00700", "hk", "Asia/Hong_Kong"), ("AAPL", "us", "America/New_York")])
def test_non_cn_holdings_get_same_kernel_with_matching_market(workspace, symbol, market, tz):
    service = PortfolioResearchService(workspace)
    account_id = holding(service, symbol, market)
    saved = service.configure(account_id, symbol, {})
    assert saved["task"]["market"] == market.upper()
    assert saved["schedule"]["timezone"] == tz
    assert saved["schedule"]["enabled"] is False


def test_analysis_pipeline_receives_scoped_holdings(workspace):
    from src.services.analysis_service import AnalysisService
    from src.services.portfolio_research_service import ACTIVE_HOLDING_CONTEXT
    service = PortfolioResearchService(workspace)
    a = holding(service, cost=100)
    holding(service, cost=200)
    context = matching_context(service.portfolio, "600519", a)
    token = ACTIVE_HOLDING_CONTEXT.set(context)
    try:
        with patch("src.core.pipeline.StockAnalysisPipeline") as pipeline:
            pipeline.return_value.process_single_stock.return_value = None
            AnalysisService().analyze_stock("600519")
        assert pipeline.call_args.kwargs["portfolio_context"]["avg_cost"] == 100
        assert len(pipeline.call_args.kwargs["portfolio_context"]["positions"]) == 1
    finally:
        ACTIVE_HOLDING_CONTEXT.reset(token)


@pytest.mark.parametrize(("score", "category"), [
    (80, "increase"), (60, "hold_positive"), (40, "hold_watch"),
    (20, "reduce"), (0, "exit"),
])
def test_holding_recommendation_derives_category_from_current_report_score(score, category):
    from src.services.portfolio_research_service import holding_recommendation

    recommendation = holding_recommendation({"report": {"summary": {
        "sentiment_score": score, "operation_advice": "当次操作建议",
    }}})

    assert recommendation["category"] == category
    assert recommendation["score"] == score
    assert recommendation["source"] == "current_report_sentiment_score"


def test_holding_recommendation_skips_reports_without_a_valid_score():
    from src.services.portfolio_research_service import holding_recommendation

    assert holding_recommendation({"report": {"summary": {"sentiment_score": "unknown"}}}) is None


def test_dashboard_exposes_recommendation_history_without_using_it_as_input(workspace):
    service = PortfolioResearchService(workspace)
    account_id = holding(service)
    task = make_task(workspace, account_id)
    with patch("src.services.workspace_service._WORKERS", Mock()):
        run = service.run(account_id, "600519")
    workspace._finish_run(run["id"], "completed", summary={})
    workflow = {
        "status": "success", "contract": "ResearchReport",
        "result": {"report": {"meta": {"stock_name": "贵州茅台"}, "summary": {
            "analysis_summary": "趋势转弱，优先控制仓位。", "operation_advice": "考虑减仓", "sentiment_score": 30,
        }}},
        "holdingRecommendation": {"category": "review", "label": "证据不足待复核", "score": 50,
                                  "basis": "旧版固定分值", "source": "current_independent_report"},
    }
    workspace._store_artifact(run["id"], "ResearchReport", "holding report", workflow)

    brief = service.dashboard()["items"][0]["brief"]

    assert brief["holdingRecommendation"]["category"] == "reduce"
    assert brief["summary"] == "趋势转弱，优先控制仓位。"
    assert brief["advice"] == "考虑减仓"
    assert brief["recommendationHistory"] == [{
        "session": run["taskSnapshot"]["portfolioSession"], "createdAt": run["createdAt"],
        "category": "reduce", "label": "考虑减仓", "score": 30,
    }]
    assert brief["recommendationTrend"] == {"direction": "insufficient", "change": None, "sessions": 1}


def test_recommendation_history_accumulates_days_and_manual_replaces_schedule(workspace):
    service = PortfolioResearchService(workspace)
    task = make_task(workspace, holding(service))
    reports = []
    for trigger, score in (("schedule", 30), ("manual", 70), ("manual", 55)):
        with patch("src.services.workspace_service._WORKERS", Mock()):
            run = workspace.create_run(task["id"], trigger)
        workspace._finish_run(run["id"], "completed", summary={})
        reports.append((run, score))
    # Give the third run its own effective date; the first two are the same day.
    first, second, third = reports
    with workspace.db.session_scope() as session:
        for run, session_date in ((first[0], "2026-09-14"), (second[0], "2026-09-14"), (third[0], "2026-09-15")):
            row = session.get(WorkspaceRunRecord, run["id"])
            snapshot = json.loads(row.task_snapshot_json)
            snapshot["portfolioSession"] = session_date
            row.task_snapshot_json = json.dumps(snapshot)
    for run, score in reports:
        workspace._store_artifact(run["id"], "ResearchReport", "report", {"result": {"report": {"summary": {"sentiment_score": score}}}})
    assert service._recommendation_history(task["id"]) == [
        {"session": "2026-09-14", "createdAt": second[0]["createdAt"], "category": "hold_positive", "label": "持有偏多", "score": 70},
        {"session": "2026-09-15", "createdAt": third[0]["createdAt"], "category": "hold_watch", "label": "持有观察", "score": 55},
    ]


def test_holding_kernel_requires_and_forwards_frozen_portfolio_context():
    from src.strategy_kernels.single_stock_research import run

    missing = run({"inputs": {"symbol": "600519", "holdingResearch": True}})
    assert missing["reasonCode"] == "HOLDING_CONTEXT_REQUIRED"

    context = {"symbol": "600519", "account_id": 7, "avg_cost": 100, "positions": [{"quantity": 10}]}
    with patch("src.services.analysis_service.AnalysisService.analyze_stock", return_value={"query_id": "query-1"}) as analyze:
        result = run({"inputs": {"symbol": "600519", "holdingResearch": True, "portfolioContext": context}})

    assert result["status"] == "success"
    assert analyze.call_args.kwargs["portfolio_context"] == context


def test_watch_research_never_freezes_or_reads_holding_context(workspace):
    service = PortfolioResearchService(workspace)
    holding(service)
    plan = service.create_watch("600519", "cn")
    assert plan["task"]["config"]["portfolioWatch"] == {"symbol": "600519"}
    assert "portfolioHolding" not in plan["task"]["config"]
    with patch("src.services.workspace_service._WORKERS", Mock()), patch.object(service.portfolio, "get_portfolio_snapshot", side_effect=AssertionError("watch must not read holdings")):
        run = service.run_watch("600519")
    assert "portfolioContext" not in run["taskSnapshot"]
    assert run["taskSnapshot"]["portfolioSession"]


def test_watch_kernel_uses_empty_context_and_removes_operation_advice():
    from src.strategy_kernels.single_stock_research import run

    response = {"query_id": "query-1", "report": {"summary": {
        "sentiment_score": 72, "operation_advice": "考虑买入", "action": "buy",
    }, "strategy": {"ideal_buy": 10, "stop_loss": 9},
        "details": {"technical_analysis": "趋势转强", "raw_result": {"operation_advice": "买入"}}}}
    with patch("src.services.analysis_service.AnalysisService.analyze_stock", return_value=response) as analyze:
        result = run({"inputs": {"symbol": "600519", "watchResearch": True}})
    assert result["status"] == "success"
    assert analyze.call_args.kwargs["portfolio_context"] == {}
    assert result["result"]["report"]["summary"] == {"sentiment_score": 72}
    assert "strategy" not in result["result"]["report"]
    assert result["result"]["report"]["details"] == {"technical_analysis": "趋势转强"}
    assert "raw_result" in response["report"]["details"]


def test_holding_kernel_rejects_empty_frozen_holdings():
    from src.strategy_kernels.single_stock_research import run
    with patch("src.services.analysis_service.AnalysisService.analyze_stock") as analyze:
        result = run({"inputs": {"symbol": "600519", "holdingResearch": True, "portfolioContext": {}}})
    assert result["status"] == "failed"
    analyze.assert_not_called()


def test_watch_curve_preserves_manual_result_when_schedule_finishes_later(workspace):
    service = PortfolioResearchService(workspace)
    service.create_watch("600519", "cn")
    with patch("src.services.workspace_service._WORKERS", Mock()):
        first = service.run_watch("600519")
    workspace._finish_run(first["id"], "completed", summary={})
    with patch("src.services.workspace_service._WORKERS", Mock()):
        second = service.run_watch("600519")
    workspace._finish_run(second["id"], "completed", summary={})
    with workspace.db.session_scope() as session:
        session.get(WorkspaceRunRecord, second["id"]).trigger_type = "schedule"
    for run, score in ((first, 72), (second, 30)):
        workspace._store_artifact(run["id"], "ResearchReport", "report",
                                  {"result": {"report": {"summary": {"sentiment_score": score}}}})
    points = service._watch_history(first["taskId"])
    assert len(points) == 1
    assert points[0]["score"] == 72
    assert "_priority" not in points[0]


def test_watch_dashboard_has_scores_but_no_holding_recommendation(workspace):
    service = PortfolioResearchService(workspace)
    service.create_watch("600519", "cn")
    with patch("src.services.workspace_service._WORKERS", Mock()):
        run = service.run_watch("600519")
    workspace._finish_run(run["id"], "completed", summary={})
    workspace._store_artifact(run["id"], "ResearchReport", "watch report", {"result": {"report": {
        "meta": {"stock_name": "贵州茅台"}, "summary": {"analysis_summary": "基本面稳健", "sentiment_score": 72,
        "operation_advice": "考虑买入"}}}})
    item = service.dashboard()["watches"][0]
    assert item["stockName"] == "贵州茅台"
    assert item["brief"]["score"] == 72
    assert item["brief"]["scoreHistory"][0]["score"] == 72
    assert "holdingRecommendation" not in item["brief"]


def test_watch_request_requires_supported_market():
    assert PortfolioWatchCreateRequest(symbol="600519", market="cn").symbol == "600519"
    with pytest.raises(ValidationError):
        PortfolioWatchCreateRequest(symbol="600519", market="global")


def test_scheduled_holding_notification_uses_report_channel_only(workspace):
    service = PortfolioResearchService(workspace)
    account_id = holding(service)
    task = make_task(workspace, account_id)
    task = workspace.update_task(task["id"], {"config": {**task["config"], "portfolioDailyNotify": True}})
    with patch("src.services.workspace_service._WORKERS", Mock()):
        run = workspace.create_run(task["id"], "schedule")
    workspace._finish_run(run["id"], "completed", summary={})
    workspace._store_artifact(run["id"], "ResearchReport", "report", {"result": {"report": {"meta": {"stock_name": "贵州茅台"}, "summary": {"sentiment_score": 70, "analysis_summary": "趋势改善"}}}})
    dispatch = Mock(success=True)
    with patch("src.notification.NotificationService.send_with_results", return_value=dispatch) as send:
        assert service.notify_scheduled_brief(run["id"], task) is True
    assert send.call_args.kwargs["route_type"] == "report"
    assert "持仓建议：**持有偏多**" in send.call_args.args[0]


def test_manual_or_disabled_portfolio_runs_do_not_notify(workspace):
    service = PortfolioResearchService(workspace)
    task = make_task(workspace, holding(service))
    with patch("src.services.workspace_service._WORKERS", Mock()):
        run = workspace.create_run(task["id"], "manual")
    assert service.notify_scheduled_brief(run["id"], task) is False


def test_api_plan_contract_and_unsupported_request_do_not_start_models(workspace):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints import workspace as endpoint
    service = PortfolioResearchService(workspace)
    account_id = holding(service)
    app = FastAPI()
    app.include_router(endpoint.router)
    with patch.object(endpoint, "_holding_service", return_value=service), TestClient(app) as client:
        assert client.get("/portfolio-research").status_code == 200
        assert client.get(f"/portfolio-research/{account_id}/600519/plan").status_code == 200
        assert client.put(f"/portfolio-research/{account_id}/600519/plan", json={"runAt": "25:00"}).status_code == 422
        assert client.put(f"/portfolio-research/{account_id}/600519/plan", json={"strategyVersionId": 999999}).status_code == 422
        assert client.get("/portfolio-research/9999/600519/plan").status_code == 404


def _complete_report(workspace, run_id, score=70):
    workspace._store_artifact(run_id, "ResearchReport", "stock research", {"result": {"report": {
        "summary": {"analysis_summary": "frozen report", "sentiment_score": score}}}})
    workspace._finish_run(run_id, "completed", summary={})


@pytest.mark.parametrize("change", ["increase", "reopen", "new_method", "next_session", "legacy"])
def test_research_revision_through_portfolio_and_workspace_http(workspace, tmp_path, change):
    """Exercise public routes on one disposable database. Only model execution and delivery are stubbed."""
    from fastapi.testclient import TestClient
    from api.app import create_app

    client = TestClient(create_app(static_dir=tmp_path / "empty-static"),
                        base_url="http://127.0.0.1", client=("127.0.0.1", 43210))
    portfolio = "/api/v1/portfolio"
    research = "/api/v1/workspace/portfolio-research"
    account = client.post(f"{portfolio}/accounts", json={
        "name": "Isolated", "market": "cn", "base_currency": "CNY",
    })
    assert account.is_success, account.text
    account_id = account.json()["id"]

    def trade(side, price):
        result = client.post(f"{portfolio}/trades", json={
            "account_id": account_id, "symbol": "600519", "market": "cn", "currency": "CNY",
            "trade_date": date.today().isoformat(), "side": side, "quantity": 10, "price": price,
        })
        assert result.is_success, result.text

    def submit():
        result = client.post(f"/api/v1/workspace/tasks/{task['id']}/runs", json={"triggerType": "schedule"})
        assert result.status_code == 202, result.text
        return result.json()

    trade("buy", 100)
    plan = client.put(f"{research}/{account_id}/600519/plan", json={"dailyEnabled": True, "dailyNotify": True})
    assert plan.is_success, plan.text
    task = plan.json()["task"]
    with patch("src.services.workspace_service._WORKERS") as workers, \
            patch("src.notification.NotificationService.send_with_results") as send, \
            patch.object(PortfolioResearchService, "_research_session", return_value="2026-09-21") as effective:
        first = submit()
        assert submit()["id"] == first["id"]
        _complete_report(workspace, first["id"], 30)
        assert submit()["id"] == first["id"]
        assert client.get(research).json()["items"][0]["brief"]["holdingRecommendation"]["score"] == 30
        if change == "increase":
            trade("buy", 140)
            reason = "position_changed"
        elif change == "reopen":
            trade("sell", 110)
            assert not client.get(research).json()["items"]
            assert not PortfolioResearchService(workspace).notify_scheduled_brief(first["id"], task)
            trade("buy", 100)
            reason = "position_changed"
        elif change == "new_method":
            response = client.patch(f"/api/v1/workspace/tasks/{task['id']}", json={"objective": "new method"})
            assert response.is_success, response.text
            reason = "method_changed"
        elif change == "next_session":
            effective.return_value = "2026-09-22"
            reason = "session_changed"
        else:
            with workspace.db.session_scope() as session:
                row = session.get(WorkspaceRunRecord, first["id"])
                snapshot = json.loads(row.task_snapshot_json)
                snapshot.pop("portfolioRevision")
                row.task_snapshot_json = json.dumps(snapshot)
            reason = "unverified_snapshot"
        item = client.get(research).json()["items"][0]
        assert not item["run"]["currentSession"] and item["run"]["staleReason"] == reason
        assert item["brief"] is None and item["decision"] is None
        assert not PortfolioResearchService(workspace).notify_scheduled_brief(first["id"], task)
        send.assert_not_called()
        second = submit()
        assert second["id"] != first["id"] and workers.submit.call_count == 2
        context = second["taskSnapshot"]["portfolioContext"]
        assert (context["quantity"], context["avg_cost"]) == ((20, 120) if change == "increase" else (10, 100))
        assert "_lot_revision" not in json.dumps(context)
        _complete_report(workspace, second["id"])
        current = client.get(research).json()["items"][0]
        assert current["run"]["currentSession"] and not current["run"]["staleReason"]
        scores = [p["score"] for p in current["brief"]["recommendationHistory"]]
        assert scores == ([30, 70] if change == "next_session" else [70])
        old = client.get(f"/api/v1/workspace/runs/{first['id']}").json()
        assert old["taskSnapshot"]["portfolioContext"]["avg_cost"] == 100
        assert old["status"] == "completed"


def test_pending_revision_and_late_completion_do_not_replace_current_holding(workspace):
    service = PortfolioResearchService(workspace)
    account_id = holding(service)
    task = make_task(workspace, account_id)
    task = workspace.update_task(task["id"], {"config": {**task["config"], "portfolioDailyNotify": True}})
    with patch("src.services.workspace_service._WORKERS"):
        old = workspace.create_run(task["id"], "schedule")
        holding(service, cost=200)  # Same ticker, different account.
        service.portfolio.record_trade(account_id=account_id, symbol="000001", trade_date=date.today(),
                                       side="buy", quantity=10, price=140)
        assert service.run(account_id, "600519")["id"] == old["id"]
        service.portfolio.record_trade(account_id=account_id, symbol="600519", trade_date=date.today(),
                                       side="buy", quantity=10, price=140)
        new = service.run(account_id, "600519")
    assert new["id"] != old["id"]
    _complete_report(workspace, new["id"], 85)
    _complete_report(workspace, old["id"], 10)
    with patch("src.notification.NotificationService.send_with_results") as send:
        assert not service.notify_scheduled_brief(old["id"], task)
        send.assert_not_called()
    item = next(i for i in service.dashboard()["items"] if i["taskId"] == task["id"])
    assert item["run"]["id"] == new["id"]
    assert [p["score"] for p in item["brief"]["recommendationHistory"]] == [85]


def test_daily_notifications_enabled_then_revoked_cannot_resume_old_dispatch(workspace):
    service = PortfolioResearchService(workspace)
    task = make_task(workspace, holding(service))
    task = workspace.update_task(task["id"], {"config": {**task["config"], "portfolioDailyNotify": True}})
    with patch("src.services.workspace_service._WORKERS"):
        run = workspace.create_run(task["id"], "schedule")
    _complete_report(workspace, run["id"])
    with patch("src.notification.NotificationService.send_with_results") as send:
        workspace.update_task(task["id"], {"config": {**task["config"], "portfolioDailyNotify": False}})
        assert not service.notify_scheduled_brief(run["id"], task)
        workspace.update_task(task["id"], {"config": task["config"]})
        assert not service.notify_scheduled_brief(run["id"], task)
        send.assert_not_called()


def test_position_change_while_waiting_in_queue_prevents_model_call(workspace):
    from threading import Event
    service = PortfolioResearchService(workspace)
    account = holding(service)
    task = make_task(workspace, account)
    with patch("src.services.workspace_service._WORKERS"):
        run = workspace.create_run(task["id"])
    service.portfolio.record_trade(account_id=account, symbol="600519", trade_date=date.today(),
                                   side="sell", quantity=10, price=120)
    with patch.object(workspace, "_execute_agent_task") as model, patch("src.notification.NotificationService") as notify:
        workspace._execute_run(run["id"], Event())
        assert workspace.get_run(run["id"])["status"] == "cancelled"
        model.assert_not_called()
        notify.assert_not_called()


def test_dashboard_and_research_context_ignore_partial_closes_and_lunch_quotes(workspace):  # noqa: F811
    from types import SimpleNamespace
    from src.storage import StockDaily
    from tests.portfolio_clock import SHANGHAI_CLOSED, valuation_clock

    service = PortfolioResearchService(workspace)
    account = service.portfolio.create_account(name="Test", broker=None, market="cn", base_currency="CNY")
    service.portfolio.record_trade(account_id=account["id"], symbol="600519", market="cn",
                                   trade_date=date(2026, 1, 5), side="buy", quantity=10, price=100)
    with workspace.db.session_scope() as session:
        session.add(StockDaily(code="600519", date=SHANGHAI_CLOSED.date(), close=125))
    sample = SimpleNamespace(price=160, provider_timestamp=SHANGHAI_CLOSED.replace(hour=12, minute=59))
    with valuation_clock(SHANGHAI_CLOSED.replace(hour=13, minute=1)), patch(
        "data_provider.base.DataFetcherManager.get_realtime_quote", return_value=sample,
    ) as quote:
        context = matching_context(service.portfolio, "600519", account["id"])
        assert not context["price_available"] and context["price_stale"]
        quote.assert_not_called()
        item = service.dashboard(refresh=True)["items"][0]
        assert item["alerts"] == ["price_unverified"]
        assert item["position"]["unrealized_pnl_pct"] is None
        quote.assert_called_once()
    with valuation_clock(SHANGHAI_CLOSED):
        current = service.dashboard()["items"][0]
        assert current["alerts"] == ["profit_review"]
        assert current["position"]["unrealized_pnl_pct"] == 25


def test_quote_refresh_does_not_invalidate_lots_but_live_method_edit_does(workspace):  # noqa: F811
    from src.storage import StockDaily
    service = PortfolioResearchService(workspace)
    task = make_task(workspace, holding(service))
    skill = workspace.create_skill({"id": "holding-review", "name": "持仓复核", "instructions": "检查价格变化"})
    task = workspace.update_task(task["id"], {"capabilities": _empty_bindings(skillIds=[skill["id"]])})
    with patch("src.services.workspace_service._WORKERS"):
        old = workspace.create_run(task["id"], "schedule")
        _complete_report(workspace, old["id"])
        with workspace.db.session_scope() as session:
            session.add(StockDaily(code="600519", date=date.today(), close=128))
        assert workspace.create_run(task["id"], "schedule")["id"] == old["id"]
        assert service.dashboard()["items"][0]["run"]["currentSession"]
        workspace.update_skill(skill["id"], {"instructions": "核实财报日期"})
        assert service.dashboard()["items"][0]["run"]["staleReason"] == "method_changed"
        assert workspace.create_run(task["id"], "schedule")["id"] != old["id"]
