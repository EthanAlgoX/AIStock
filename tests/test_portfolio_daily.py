"""Exercise the account features through the application router with an isolated database."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from src.notification import ChannelAttemptResult, NotificationChannel, NotificationDispatchResult
from src.services.portfolio_daily_service import PortfolioDailyService
from src.storage import PortfolioTradeDraft, StockDaily
from tests.portfolio_clock import SHANGHAI_CLOSED, valuation_clock
from tests.test_workspace_service import workspace  # noqa: F401


@pytest.fixture
def ledger(workspace, tmp_path):  # noqa: F811
    client = TestClient(create_app(static_dir=tmp_path / "static"),
                        base_url="http://127.0.0.1", client=("127.0.0.1", 43210))
    path = "/api/v1/portfolio/accounts"
    response = client.post(path, json={"name": "paper", "market": "cn", "base_currency": "CNY"})
    assert response.is_success, response.text
    return client, path + "/" + str(response.json()["id"])


def test_draft_cannot_sell_one_minimum_unit_from_an_empty_position(ledger):
    client, path = ledger
    draft = client.post(path + "/trade-drafts", json={
        "text": "2026-01-05 SELL AAPL 0.00000001 shares at 100.25 USD",
    }).json()
    response = client.post(path + f"/trade-drafts/{draft['id']}/confirm", json={"confirmed": True})
    assert response.status_code == 409, response.text
    assert client.get("/api/v1/portfolio/trades").json()["total"] == 0


@pytest.mark.parametrize("units", [1, 3])
def test_fractional_fills_match_the_ledger_through_the_last_unit(ledger, units):
    client, path = ledger
    aid = int(path.rsplit("/", 1)[1])
    quantity = units / 100_000_000

    def draft(text):
        result = client.post(path + "/trade-drafts", json={"text": text})
        assert result.status_code == 201, result.text
        return result.json()

    def book(text):
        item = draft(text)
        response = client.post(path + f"/trade-drafts/{item['id']}/confirm", json={"confirmed": True})
        assert response.is_success, response.text

    def positions(method):
        result = client.get("/api/v1/portfolio/snapshot", params={
            "account_id": aid, "cost_method": method, "as_of": "2026-01-08", "include_realtime": False,
        })
        assert result.is_success, result.text
        return result.json()["accounts"][0]["positions"]

    book(f"2026-01-05 BUY AAPL {quantity:.8f} shares at 100.25 USD")
    check = draft(f"2026-01-05 HOLD AAPL {quantity:.8f} shares COST 100.25 USD")["comparison"]
    assert check["matches"] and check["ledger_avg_cost"] == 100.25
    if units > 1:
        book("2026-01-06 SELL AAPL 0.00000002 shares at 110 USD")
    for method in ("fifo", "avg"):
        position, = positions(method)
        assert position["quantity"] == 1e-8 and position["avg_cost"] == 100.25
    brief = client.get(path + "/daily-brief").json()["current"]
    assert brief["positions"][0]["quantity"] == 1e-8
    book("2026-01-07 SELL AAPL 0.00000001 shares at 110 USD")
    assert positions("fifo") == positions("avg") == []
    assert client.get(path + "/daily-brief").json()["current"]["positions"] == []


def test_drafts_require_explicit_confirmation_and_allow_only_one_booking(ledger):
    client, path = ledger
    draft = client.post(path + "/trade-drafts", json={"text": "2026年1月5日 买入 600519 10 股 成交价 100 元"})
    assert draft.status_code == 201, draft.text
    draft = draft.json()
    assert draft["can_confirm"] and draft["currency"] == "CNY"
    assert client.get(path + "/daily-brief").json()["current"]["positions"] == []
    confirm = "/trade-drafts/" + draft["id"] + "/confirm"
    for payload in ({"confirmed": False}, {"confirmed": 1}, {"confirmed": True, "quantity": 20}):
        assert client.post(path + confirm, json=payload).status_code == 422
    other = client.post("/api/v1/portfolio/accounts", json={"name": "other", "market": "cn",
                                                            "base_currency": "CNY"}).json()
    assert client.post(f"/api/v1/portfolio/accounts/{other['id']}" + confirm, json={"confirmed": True}).status_code == 422
    first = client.post(path + confirm, json={"confirmed": True})
    assert first.is_success, first.text
    again = client.post(path + confirm, json={"confirmed": True}).json()
    assert again == {"id": first.json()["id"], "replayed": True}
    duplicate = client.post(path + "/trade-drafts", json={"text": "2026-01-05 BUY 600519 10 @100"}).json()
    assert client.post(path + f"/trade-drafts/{duplicate['id']}/confirm", json={"confirmed": True}).status_code == 409
    positions = client.get(path + "/daily-brief").json()["current"]["positions"]
    assert len(positions) == 1 and positions[0]["quantity"] == 10


@pytest.mark.parametrize("text", ["我持有 600519 10股 成本100元", "买入 600519 10 股 每股100元",
                                  "2026-01-05 持有 600519 10 股 成本价100元", "2026-01-05 买入 600519 10股 成本价100"])
def test_holding_or_incomplete_fill_never_becomes_an_execution(ledger, text):
    client, path = ledger
    response = client.post(path + "/trade-drafts", json={"text": text})
    assert response.status_code == 201, response.text
    draft = response.json()
    assert not draft["can_confirm"]
    assert client.post(path + f"/trade-drafts/{draft['id']}/confirm", json={"confirmed": True}).status_code == 422
    assert not client.get(path + "/daily-brief").json()["current"]["positions"]


def test_rejects_ambiguous_expired_and_oversold_drafts(ledger, workspace):  # noqa: F811
    client, path = ledger
    for text in ("如果涨到100元则买入 600519 10股", "2026-01-05 买入 600519 10股 每股100美元",
                 "2100-01-05 买入 600519 10股 每股100元", "买入 600519 10股 每股100元 卖出 600519 5股 每股98元"):
        assert client.post(path + "/trade-drafts", json={"text": text}).status_code == 422
    draft = client.post(path + "/trade-drafts", json={"text": "2026-01-05 卖出 600519 10 股 @ 100"}).json()
    url = path + f"/trade-drafts/{draft['id']}/confirm"
    assert client.post(url, json={"confirmed": True}).status_code == 409
    with workspace.db.session_scope() as session:
        session.get(PortfolioTradeDraft, draft["id"]).expires_at = datetime(2020, 1, 1)
    assert client.post(url, json={"confirmed": True}).status_code == 422
    assert not client.get(path + "/daily-brief").json()["current"]["positions"]


@valuation_clock(SHANGHAI_CLOSED)
def test_daily_brief_cache_coverage_saved_once_and_never_calls_model(ledger, workspace):  # noqa: F811
    client, path = ledger
    now = SHANGHAI_CLOSED
    day = now.date()
    for symbol in ("600519", "600000", "000001"):
        recorded = client.post("/api/v1/portfolio/trades", json={
            "account_id": int(path.split("/")[-1]), "trade_date": "2026-01-05", "symbol": symbol,
            "quantity": 10, "price": 100, "side": "buy",
        })
        assert recorded.is_success, recorded.text
    with workspace.db.session_scope() as session:
        session.add_all([StockDaily(code="600519", date=day, close=120),
                         StockDaily(code="600519", date=day - timedelta(days=1), close=1,
                                    updated_at=(now - timedelta(days=1, hours=4)).astimezone().replace(tzinfo=None)),
                         StockDaily(code="600519", date=day - timedelta(days=2), close=100),
                         StockDaily(code="600000", date=day - timedelta(days=1), close=80)])
    with patch("src.services.portfolio_service.PortfolioService._fetch_realtime_position_price",
               side_effect=AssertionError("network prohibited")) as quote, \
            patch("src.services.workspace_service._WORKERS") as workers, \
            patch("src.services.portfolio_daily_service._DELIVERY") as sends:
        view = client.get(path + "/daily-brief").json()
        report = view["current"]
        assert report["coverage"] == {"current": 1, "stale": 1, "missing": 1}
        assert report["totals"]["CNY"] == {"cost": 3000, "market_value": None, "unrealized": None}
        positions = {p["symbol"]: p for p in report["positions"]}
        assert positions["600519"]["change_pct"] == 20
        assert positions["600519"]["previous_date"] == (day - timedelta(days=2)).isoformat()
        assert positions["000001"]["price"] is None
        assert not view["plan"]["enabled"] and view["latest"] is None
        plan = {"enabled": True, "notify": False, "run_at": "17:30", "revision": 0}
        assert client.put(path + "/daily-plan", json={**plan, "run_at": "25:59"}).status_code == 422
        assert client.put(path + "/daily-plan", json=plan).is_success
        assert client.put(path + "/daily-plan", json=plan).status_code == 409
        service = PortfolioDailyService()
        service.tick(now - timedelta(minutes=1))
        assert client.get(path + "/daily-brief").json()["latest"] is None
        service.tick(now)
        first = client.get(path + "/daily-brief").json()["latest"]
        assert first["report"] == report and first["delivery"] == "saved"
        PortfolioDailyService().tick(now + timedelta(minutes=1))
        assert client.get(path + "/daily-brief").json()["latest"] == first
        workers.submit.assert_not_called()
        quote.assert_not_called()
        sends.submit.assert_not_called()


def test_scheduled_brief_uses_its_own_cutoff_and_never_rewrites_an_early_report(ledger, workspace):  # noqa: F811
    client, path = ledger
    day = SHANGHAI_CLOSED.date()
    account_id = int(path.split("/")[-1])
    for symbol in ("600519", "600000"):
        trade = client.post("/api/v1/portfolio/trades", json={
            "account_id": account_id, "symbol": symbol, "trade_date": "2026-01-05",
            "quantity": 10, "price": 100, "side": "buy",
        })
        assert trade.is_success, trade.text
    with workspace.db.session_scope() as session:
        session.add_all([
            StockDaily(code="600519", date=day - timedelta(days=1), close=90),
            StockDaily(code="600519", date=day, close=135),
            StockDaily(code="600000", date=day, close=120),
        ])
    plan = client.put(path + "/daily-plan", json={"enabled": True, "notify": False,
                                                 "run_at": "11:45", "revision": 0})
    assert plan.is_success
    with valuation_clock(SHANGHAI_CLOSED):
        # The normal reading clock is past the close, but the scheduler is
        # evaluating the earlier lunch-break tick on the same trading day.
        PortfolioDailyService().tick(SHANGHAI_CLOSED.replace(hour=11, minute=45))
        view = client.get(path + "/daily-brief").json()
        saved = view["latest"]["report"]
        assert saved["coverage"] == {"current": 0, "stale": 1, "missing": 1}
        assert {p["symbol"]: p["price"] for p in saved["positions"]} == {"600519": 90, "600000": None}
        assert saved["totals"]["CNY"]["market_value"] is None
        assert view["current"]["coverage"] == {"current": 2, "stale": 0, "missing": 0}
        assert view["current"]["totals"]["CNY"]["market_value"] == 2550
        PortfolioDailyService().tick(SHANGHAI_CLOSED)
        assert client.get(path + "/daily-brief").json()["latest"]["report"] == saved


def test_daily_activity_uses_account_day_and_original_currency_even_after_liquidation(ledger):
    client, other_path = ledger
    account_id = client.post("/api/v1/portfolio/accounts", json={
        "name": "US ledger", "market": "us", "base_currency": "USD",
    }).json()["id"]
    path = f"/api/v1/portfolio/accounts/{account_id}"

    def record(endpoint, **event):
        result = client.post("/api/v1/portfolio/" + endpoint, json={"account_id": account_id, **event})
        assert result.is_success, result.text

    day = "2026-01-06"
    for direction, amount in (("in", 0.1), ("in", 0.2), ("out", 0.05)):
        record("cash-ledger", event_date=day, direction=direction, currency="CNY", amount=amount)
    record("cash-ledger", event_date=day, direction="out", currency="HKD", amount=40.5)
    record("cash-ledger", event_date=day, direction="in", amount=999, account_id=int(other_path.split("/")[-1]))
    for excluded in ("2026-01-05", "2026-01-07"):
        record("cash-ledger", event_date=excluded, direction="in", currency="CNY", amount=500)
    record("trades", trade_date="2026-01-05", symbol="AAPL", side="buy", quantity=2, price=10, fee=5)
    record("corporate-actions", effective_date=day, symbol="AAPL", action_type="cash_dividend",
           cash_dividend_per_share=2)
    record("trades", trade_date=day, symbol="AAPL", side="sell", quantity=2, price=11, fee=0.1, tax=0.2)
    for side, qty, price, fee, tax in (("buy", 10, 10, 2, 1), ("sell", 4, 12, 0.5, 0.7)):
        record("trades", trade_date=day, symbol="600519", market="cn", currency="CNY",
               side=side, quantity=qty, price=price, fee=fee, tax=tax)
    assert client.put(path + "/daily-plan", json={
        "enabled": True, "notify": False, "run_at": "20:00", "revision": 0,
    }).is_success
    # Already the next day in UTC and China, still Jan 6 in the account's market.
    with patch("src.services.portfolio_service.PortfolioService._fetch_fx_rate_from_yfinance") as fx:
        PortfolioDailyService().tick(datetime(2026, 1, 7, 1, 0, tzinfo=timezone.utc))
        report = client.get(path + "/daily-brief").json()["latest"]["report"]
        fx.assert_not_called()
    assert report["as_of"] == day and report["timezone"] == "America/New_York"
    assert report["activity"] == {
        "CNY": {"deposits": 0.3, "withdrawals": 0.05, "net_deposits": 0.25,
                "buy_amount": 100, "sell_amount": 48, "fees": 2.5, "taxes": 1.7},
        "HKD": {"deposits": 0, "withdrawals": 40.5, "net_deposits": -40.5,
                "buy_amount": 0, "sell_amount": 0, "fees": 0, "taxes": 0},
        "USD": {"deposits": 0, "withdrawals": 0, "net_deposits": 0,
                "buy_amount": 0, "sell_amount": 22, "fees": 0.1, "taxes": 0.2},
    }
    assert report["totals"] == {"CNY": {"cost": 61.8, "market_value": None, "unrealized": None}}


def test_legacy_brief_is_not_backfilled_from_todays_ledger(ledger, workspace):  # noqa: F811
    import json
    from src.storage import PortfolioDailyBrief

    client, path = ledger
    report = client.get(path + "/daily-brief").json()["current"]
    assert report.pop("activity") == {}
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    with workspace.db.session_scope() as session:
        session.add(PortfolioDailyBrief(
            account_id=report["account_id"], report_date=now.date(), plan_revision=1,
            content_json=json.dumps(report), delivery="saved", created_at=now.astimezone(timezone.utc).replace(tzinfo=None),
        ))
    assert client.post("/api/v1/portfolio/cash-ledger", json={
        "account_id": report["account_id"], "event_date": now.date().isoformat(), "direction": "in", "amount": 50,
    }).is_success
    result = client.get(path + "/daily-brief").json()
    assert result["latest"]["report"] == report
    assert result["current"]["activity"]["CNY"]["deposits"] == 50


@pytest.mark.parametrize("mode", ["accepted", "revoked", "no_channel", "unknown", "missing_receipt"])
def test_scheduled_report_does_not_repeat_or_send_after_revocation(ledger, mode):
    client, path = ledger
    plan = {"enabled": True, "notify": True, "run_at": "00:00", "revision": 0}
    assert client.put(path + "/daily-plan", json=plan).is_success
    now = datetime.now(timezone.utc)
    assert client.post("/api/v1/portfolio/cash-ledger", json={
        "account_id": int(path.split("/")[-1]), "event_date": now.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat(),
        "currency": "CNY", "direction": "in", "amount": 9876.54,
    }).is_success
    with patch("src.services.portfolio_daily_service._DELIVERY") as pool, \
            patch("src.notification.NotificationService") as notifications:
        service = PortfolioDailyService()
        service.tick(now)
        service.tick(now)
        pool.submit.assert_called_once()
        if mode == "revoked":
            assert client.put(path + "/daily-plan", json={**plan, "revision": 1, "enabled": False}).is_success
        sender = notifications.return_value
        sender.get_channels_for_route.return_value = [] if mode == "no_channel" else [NotificationChannel.EMAIL]
        if mode == "unknown":
            sender.send_with_results.side_effect = TimeoutError()
        else:
            receipts = [] if mode == "missing_receipt" else [ChannelAttemptResult("email", True)]
            sender.send_with_results.return_value = NotificationDispatchResult(True, True, "sent", receipts)
        dispatch, key = pool.submit.call_args.args
        dispatch(key)
        service.tick(now)
        pool.submit.assert_called_once()
        assert sender.send_with_results.call_count == int(mode in {"accepted", "unknown", "missing_receipt"})
        if sender.send_with_results.called:
            text = sender.send_with_results.call_args.args[0]
            assert "当日收盘价" in text
            assert all(detail not in text for detail in ("9876", "CNY", "入金", "paper"))
        status = client.get(path + "/daily-brief").json()["latest"]["delivery"]
        assert status == {"revoked": "superseded", "missing_receipt": "unknown"}.get(mode, mode)


def test_late_dispatch_rechecks_ledger_and_drops_previous_facts(ledger):
    client, path = ledger
    plan = {"enabled": True, "notify": True, "run_at": "00:00", "revision": 0}
    assert client.put(path + "/daily-plan", json=plan).is_success
    with patch("src.services.portfolio_daily_service._DELIVERY") as pool, \
            patch("src.notification.NotificationService") as notifications:
        PortfolioDailyService().tick()
        response = client.post("/api/v1/portfolio/trades", json={
            "account_id": int(path.split("/")[-1]), "trade_date": "2026-01-05", "symbol": "600519",
            "quantity": 10, "price": 100, "side": "buy",
        })
        assert response.is_success, response.text
        dispatch, key = pool.submit.call_args.args
        dispatch(key)
        notifications.assert_not_called()
        view = client.get(path + "/daily-brief").json()
        assert view["current"]["positions"][0]["quantity"] == 10
        assert view["latest"]["delivery"] == "superseded"
        assert not view["latest"]["report"]["positions"]


@pytest.mark.parametrize("change", ["notify", "plan_revision", "account", "ledger", "route", "none"])
def test_daily_delivery_rechecks_each_destination_after_the_previous_receipt(ledger, change):
    from copy import copy
    from src.config import get_config
    from src.notification import NotificationService

    client, path = ledger
    plan = {"enabled": True, "notify": True, "run_at": "00:00", "revision": 0}
    assert client.put(path + "/daily-plan", json=plan).is_success
    config = copy(get_config())
    config.notification_report_channels = ["wechat", "dingtalk"]
    config.wechat_webhook_url = "http://127.0.0.1:1/one"
    config.dingtalk_webhook_url = "http://127.0.0.1:1/two"
    attempts = []

    def send(channel, *_args, **_kwargs):
        attempts.append(channel)
        if len(attempts) == 1:
            if change in {"notify", "plan_revision"}:
                new_plan = {**plan, "notify": change != "notify", "revision": 1}
                assert client.put(path + "/daily-plan", json=new_plan).is_success
            elif change == "account":
                assert client.delete(path).is_success
            elif change == "ledger":
                assert client.post("/api/v1/portfolio/trades", json={
                    "account_id": int(path.split("/")[-1]), "trade_date": "2026-01-05", "symbol": "600519",
                    "quantity": 10, "price": 100, "side": "buy",
                }).is_success
            elif change == "route":
                config.notification_report_channels = [channel.value]
        return True

    with patch("src.services.portfolio_daily_service._DELIVERY") as pool, \
            patch("src.notification.get_config", return_value=config), \
            patch.object(NotificationService, "_send_to_static_channel", side_effect=send):
        service = PortfolioDailyService()
        service.tick()
        dispatch, key = pool.submit.call_args.args
        dispatch(key)
        dispatch(key)
        service.tick()
        pool.submit.assert_called_once()
    assert len(attempts) == (2 if change == "none" else 1)
    with service.db.get_session() as session:
        from src.storage import PortfolioDailyBrief
        assert session.get(PortfolioDailyBrief, key).delivery == ("accepted" if change == "none" else "partial")


def test_two_concurrent_confirmations_and_lost_ack_yield_one_trade(ledger, workspace):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import select
    from src.storage import PortfolioTrade
    client, path = ledger
    draft = client.post(path + "/trade-drafts", json={"text": "2026-01-05 BUY AAPL 10 @ 100 USD"}).json()
    barrier = Barrier(2)
    url = path + f"/trade-drafts/{draft['id']}/confirm"

    def submit(_):
        other = TestClient(client.app, base_url="http://127.0.0.1")
        barrier.wait(timeout=5)
        response = other.post(url, json={"confirmed": True})
        assert response.is_success, response.text
        return response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, (1, 2)))
    assert responses[0]["id"] == responses[1]["id"]
    assert sorted(r["replayed"] for r in responses) == [False, True]
    with workspace.db.session_scope() as session:
        assert session.scalars(select(PortfolioTrade.id)).all() == [responses[0]["id"]]
        session.get(PortfolioTradeDraft, draft["id"]).expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
    # A late retry after losing the response can still recover the original receipt.
    assert client.post(url, json={"confirmed": True}).json() == {"id": responses[0]["id"], "replayed": True}
    assert client.get(path + "/daily-brief").json()["current"]["positions"][0]["quantity"] == 10


def test_holding_reconciliation_is_account_local_read_only(ledger):
    client, path = ledger
    trade = client.post("/api/v1/portfolio/trades", json={
        "account_id": int(path.split("/")[-1]), "trade_date": "2026-01-05", "symbol": "600519",
        "quantity": 10, "price": 100, "side": "buy", "fee": 10,
    })
    assert trade.is_success, trade.text
    first = client.post(path + "/trade-drafts", json={"text": "我持有 600519 10 股 成本 101 元"}).json()
    assert first["comparison"]["matches"] and not first["can_confirm"]
    second = client.post(path + "/trade-drafts", json={"text": "我持有 600519 20 股 成本 120 元"}).json()
    assert not second["comparison"]["matches"] and not second["can_confirm"]
    assert second["comparison"]["quantity_delta"] == 10 and second["comparison"]["cost_delta"] == 19
    assert client.post(path + f"/trade-drafts/{second['id']}/confirm", json={"confirmed": True}).status_code == 422
    assert client.get(path + "/daily-brief").json()["current"]["positions"][0]["quantity"] == 10
    other = client.post("/api/v1/portfolio/accounts", json={"name": "other", "market": "cn", "base_currency": "CNY"}).json()
    other_draft = client.post(f"/api/v1/portfolio/accounts/{other['id']}/trade-drafts",
                              json={"text": "持有 600519 10 股 成本 101 元"}).json()
    assert other_draft["comparison"]["ledger_quantity"] == 0
    assert other_draft["comparison"]["ledger_avg_cost"] is None


def test_dated_reconciliation_replays_only_the_requested_day_and_leaves_the_current_ledger_intact(ledger):
    client, path = ledger
    for day, price, fee in (("2026-01-05", 100, 10), ("2026-01-06", 140, 0)):
        response = client.post("/api/v1/portfolio/trades", json={
            "account_id": int(path.split("/")[-1]), "trade_date": day, "symbol": "600519",
            "quantity": 10, "price": price, "side": "buy", "fee": fee,
        })
        assert response.is_success, response.text

    def reconcile(text):
        response = client.post(path + "/trade-drafts", json={"text": text})
        assert response.status_code == 201, response.text
        draft = response.json()
        assert not draft["can_confirm"]
        return draft["comparison"]

    with patch("src.repositories.portfolio_repo.PortfolioRepository.replace_positions_lots_and_snapshot") as write, \
            patch("src.services.portfolio_service.PortfolioService._fetch_realtime_position_price") as realtime:
        historical = reconcile("2026-01-05 持有 600519 10 股 成本 101 元")
        assert historical == {"as_of": "2026-01-05", "ledger_quantity": 10, "ledger_avg_cost": 101,
                              "quantity_delta": 0, "cost_delta": 0, "matches": True}
        before_buy = reconcile("2026-01-04 持有 600519 10 股 成本 101 元")
        assert before_buy["as_of"] == "2026-01-04" and not before_buy["matches"]
        assert before_buy["ledger_quantity"] == 0 and before_buy["ledger_avg_cost"] is None
        with patch("src.services.portfolio_trade_draft_service.get_market_now",
                   return_value=datetime(2026, 1, 6, 10, tzinfo=ZoneInfo("Asia/Shanghai"))):
            assert reconcile("昨天持有 600519 10 股 成本 101 元") == historical
        current = reconcile("我持有 600519 20 股 成本 120.5 元")
        assert current["matches"] and current["ledger_quantity"] == 20
        write.assert_not_called()
        realtime.assert_not_called()


def test_same_account_id_in_other_workspace_cannot_claim_the_original_draft(workspace, tmp_path):  # noqa: F811
    from uuid import uuid4
    from src.services.portfolio_service import PortfolioService
    from src.services.portfolio_trade_draft_service import PortfolioTradeDraftService
    from src.storage import DatabaseManager
    from src.workspace_scope import workspace_scope
    other = DatabaseManager.open_workspace(f'sqlite:///{tmp_path / "other.db"}', uuid4().hex)
    account = {"name": "primary", "broker": None, "market": "cn", "base_currency": "CNY"}
    first = PortfolioService().create_account(**account)["id"]
    receipt = PortfolioTradeDraftService().create(first, "2026-01-05 买入 600519 10 股 成交价 100 元")
    try:
        with workspace_scope(other):
            second = PortfolioService().create_account(**account)["id"]
            assert second == first
            with pytest.raises(ValueError):
                PortfolioTradeDraftService().confirm(second, receipt["id"])
            assert PortfolioDailyService().view(second)["current"]["positions"] == []
        assert not PortfolioTradeDraftService().confirm(first, receipt["id"])["replayed"]
    finally:
        other._engine.dispose()


def test_explicit_fees_and_market_date_are_frozen_in_the_draft(ledger):
    client, path = ledger
    with patch("src.services.portfolio_trade_draft_service.get_market_now",
               return_value=datetime(2026, 1, 8, 0, 15, tzinfo=ZoneInfo("Asia/Shanghai"))):
        response = client.post(path + "/trade-drafts", json={
            "text": "我昨天以每股 120 元买入了 600519 10 股，手续费 2 元，税费 1 元。"})
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["can_confirm"] and draft["trade_date"] == "2026-01-07"
    assert draft["fee"] == 2 and draft["tax"] == 1
    assert client.get(path + "/daily-brief").json()["current"]["positions"] == []
    url = path + "/trade-drafts/" + draft["id"] + "/confirm"
    assert client.post(url, json={"confirmed": True}).is_success
    assert client.post(url, json={"confirmed": True}).json()["replayed"]
    report = client.get(path + "/daily-brief").json()["current"]
    assert report["totals"]["CNY"]["cost"] == 1203
    assert report["positions"][0]["avg_cost"] == 120.3


@pytest.mark.parametrize("text", [
    "我今天打算以每股 100 元买入 600519 10 股",
    "今天以每股 100 元买入 600519 10 股，手续费 2 美元",
    "2026年1月5日 买入 600519 10 股 成交价 120 元 手续费 -1",
    "我持有 600519 10 股 成本 100 元 手续费 2 元",
    "今天买入 600519 10 股 每股 100 元，税费 1 元，税费 2 元",
])
def test_reject_ambiguous_charges_or_intentions(ledger, text):
    client, path = ledger
    assert client.post(path + "/trade-drafts", json={"text": text}).status_code == 422
    assert client.get(path + "/daily-brief").json()["current"]["positions"] == []


@pytest.mark.parametrize("verb", ["buying", "selling", "holding", "buyback"])
def test_draft_must_not_invent_symbol_from_english_verb(ledger, verb):
    client, path = ledger
    response = client.post(path + "/trade-drafts", json={"text": f"2026-01-06 {verb} 10 shares at 140 USD"})
    assert response.status_code == 422, response.text
    assert client.get(path + "/daily-brief").json()["current"]["positions"] == []


def test_draft_with_explicit_english_symbol_can_be_confirmed(ledger):
    client, path = ledger
    response = client.post(path + "/trade-drafts", json={"text": "2026-01-06 buy ING 10 shares at 140 USD"})
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["symbol"] == "ING" and draft["side"] == "buy" and draft["can_confirm"]
    confirmation = client.post(path + "/trade-drafts/" + draft["id"] + "/confirm", json={"confirmed": True})
    assert confirmation.is_success, confirmation.text
    positions = client.get(path + "/daily-brief").json()["current"]["positions"]
    assert [(p["symbol"], p["quantity"]) for p in positions] == [("ING", 10)]
