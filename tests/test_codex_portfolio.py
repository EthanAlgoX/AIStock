"""Subscription tool contract. All data is generated in a temporary ledger."""

from datetime import date, datetime
import json
import threading
import time
from unittest.mock import patch

import pytest

from src.agent.codex_tool_process import CodexToolProcessRunner, _execute_registered_tool
from src.agent.factory import _filtered_tool_registry, get_tool_registry
from src.agent.tools.codex_portfolio import NAME, selected_account, selected_day
from src.agent.tools.execution import ToolAccessContext


def test_only_the_explicit_codex_registry_can_use_the_bound_reader():
    assert not get_tool_registry().get(NAME).policy.cancellation_safe
    assert not _filtered_tool_registry(None, codex=True).get(NAME).policy.cancellation_safe
    assert not _filtered_tool_registry([NAME]).get(NAME).policy.cancellation_safe
    assert _filtered_tool_registry([], codex=True).get(NAME) is None
    tool = _filtered_tool_registry([NAME], codex=True).get(NAME)
    assert tool.policy.cancellation_safe and tool.policy.side_effects == ["db_read"]
    assert [p.name for p in tool.parameters] == ["as_of"]
    assert not get_tool_registry().get(NAME).policy.cancellation_safe


def test_explicit_account_is_required_on_each_turn():
    grant = {"toolIds": [NAME]}
    for text in ("我的账户", "账户 1", "账户 #0", "账户 #1.2", "账户 #2 和账户 #3", "Account #10abc",
                 "Account #12345678912345678912", "账户 #1，账户 #1", "账户 #1 和 #2", "Account #1 or Account #2."):
        assert selected_account(text, grant) is None
    assert selected_account("账户 #12", None) is None
    assert selected_account("账户 #12", {"toolIds": []}) is None
    assert selected_account("请查看账户 #12，读取成本", grant) == 12
    assert selected_account("Account #3.", grant) == 3
    assert selected_day("Account #3") == date.today().isoformat()
    assert selected_day("账户 #3 截至 2026-05-18") == "2026-05-18"
    assert selected_day("账户 #3 2026-01-01 与 2026-05-18") is None
    assert selected_day("账户 #3 2026-02-30") is None
    assert selected_day("账户 #3 9999-01-01") is None


def test_mixed_width_account_cannot_be_truncated():
    grant = {"toolIds": [NAME]}
    for text in ("账户 #1２的持仓", "帳戶 ＃１２", "Account #１2."):
        assert selected_account(text, grant) == 12
    for text in ("账户 #1２ 和 #３", "账户 #１．２", "账户 #1２Ａ", "账户 #1٢", "账户 #１/２",
                 "Account #1,234", "账户 #1，２３４", "账户 #1,2",
                 "账户 #1²", "账户 #０１", "账户 #９223372036854775808"):
        assert selected_account(text, grant) is None, text
    assert selected_account("账户 #12，2026年5月18日的持仓", grant) == 12


def test_historical_date_cannot_silently_fall_back_to_today():
    for day in ("2026年5月18日", "２０２６年０５月１８号", "2026/5/18", "２０２６－５－１８", "2026.05.18"):
        assert selected_day(f"账户 #1２ 截至 {day}的持仓") == "2026-05-18", day
    for day in ("2026年2月30日", "9999年1月1日", "2026/02/29", "2026-05", "20260518", "5月18日",
                "2026年5月18日和2026-05-19", "2026/05-18", "2026-05-185", "2026-05-18 和昨天",
                "昨天", "上周", "yesterday", "05/18/2026", "上一个交易日", "2026-05-18 到 19"):
        assert selected_day(f"账户 #12 截至 {day}") is None, day
    assert selected_day("Account #12 as of May 18, 2026") is None
    assert selected_day("Account #12 as of today") == date.today().isoformat()
    assert selected_day("账户 #12345678 截至今日") == date.today().isoformat()
    assert selected_day("账户 #１２ 今天的持仓") == date.today().isoformat()


def test_no_arguments_can_switch_accounts_or_select_future_days():
    ctx = ToolAccessContext(backend="codex_app_server", portfolio_account_id=4, time_range={"as_of": "2026-05-18"})
    with patch("src.agent.tools.codex_portfolio._read") as read:
        for args in ({"account_id": 9}, {"include_realtime": True}, {"as_of": "2026-05-17"}, {"as_of": "oops"}):
            assert not _execute_registered_tool(NAME, args, ctx)["ok"]
        ctx.portfolio_account_id = None
        assert not _execute_registered_tool(NAME, {}, ctx)["ok"]
        read.assert_not_called()


@pytest.mark.parametrize("fractional", [False, True])
def test_spawned_portfolio_worker_returns_only_saved_values_without_persisting_snapshots(tmp_path, monkeypatch, fractional):
    from src.config import Config
    from src.services.portfolio_service import PortfolioService
    from src.storage import DatabaseManager, PortfolioDailySnapshot, PortfolioPosition, StockDaily

    db = tmp_path / "isolated.sqlite"
    monkeypatch.setenv("DATABASE_PATH", str(db))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    runner = CodexToolProcessRunner()
    try:
        day = date(2026, 5, 18)
        ledger = PortfolioService()
        for i in range(2):
            account = ledger.create_account(name=f"private_{i}", broker="private_broker", market="cn", base_currency="USD")
            ledger.record_trade(account_id=account["id"], trade_date=day, symbol="600519", market="cn",
                                currency="CNY", price=100, quantity=3e-8 if i and fractional else 10+i, side="buy")
        if fractional:
            ledger.record_trade(account_id=account["id"], trade_date=day, symbol="600519", market="cn",
                                currency="CNY", price=110, quantity=2e-8, side="sell")
        storage = DatabaseManager.get_instance()
        with storage.session_scope() as session:
            session.add(StockDaily(code="600519", date=day, close=141, updated_at=datetime(2026, 5, 19, 10)))
        ctx = ToolAccessContext(backend="codex_app_server", portfolio_account_id=account["id"], time_range={"as_of": day.isoformat()},
                                deadline=time.monotonic()+45, redact_result=True)
        result = runner.execute(NAME, {"as_of": day.isoformat()}, ctx)
        assert result["ok"], result.get("error")
        raw = result["result_text"]
        assert not any(word in raw for word in ("private_", "account_name", "_lot_revision", "owner_id"))
        data = json.loads(raw)
        row, = data["positions"]
        assert row["quantity"] == (1e-8 if fractional else 11) and row["last_price"] == 141
        assert data["total_market_value"] is None and row["market_value_base"] is None
        assert row["unrealized_pnl_pct"] == 41 and "fx_unverified" in data["limitations"]
        with storage.session_scope() as session:
            assert not session.query(PortfolioDailySnapshot).count()
            assert not session.query(PortfolioPosition).count()
        ctx.cancel_event = threading.Event()
        ctx.cancel_event.set()
        assert runner.execute(NAME, {}, ctx)["error"]["code"] == "cancelled"
    finally:
        runner.close()
        DatabaseManager.reset_instance()
        Config.reset_instance()
