"""End-to-end rule API -> durable sampler -> dispatch -> history, with a fixed quote feed."""
from datetime import date, datetime, timedelta
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from src.config import Config
from src.notification import ChannelAttemptResult, NotificationDispatchResult
from src.services.alert_worker import AlertWorker
from src.services.portfolio_service import PortfolioService
from src.storage import AlertMessageRecord, AlertObservationRecord, DatabaseManager
from tests.alert_clock import market_clock


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    env = tmp_path / "test.env"
    env.write_text("ADMIN_AUTH_ENABLED=false\nSTOCK_LIST=600519\n", encoding="utf8")
    monkeypatch.setenv("ENV_FILE", str(env))
    monkeypatch.setenv("ADMIN_ACCESS_MODE", "legacy")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "monitor.db"))
    Config.reset_instance()
    DatabaseManager.reset_instance()
    client = TestClient(create_app(static_dir=tmp_path / "static"))
    notifier = Mock()
    notifier.send_with_results.return_value = NotificationDispatchResult(
        True, True, "sent", [ChannelAttemptResult(channel="email", success=True)])
    config = SimpleNamespace(agent_event_monitor_enabled=True, agent_event_alert_rules_json="")
    quote = AsyncMock()

    def sample(price, second, *, active=notifier):
        quote.return_value = SimpleNamespace(
            price=price, provider_timestamp=f"2026-05-18T09:59:{second:02}+08:00" if second is not None else None)
        # Deliberately use a new worker every time to prove persistence.
        return AlertWorker(notifier=active, config_provider=lambda: config).run_once()

    try:
        with market_clock(), patch("src.agent.events.EventMonitor._get_realtime_quote", quote):
            yield client, sample, notifier, quote
    finally:
        DatabaseManager.reset_instance()
        Config.reset_instance()


def rule(client, mode="cross", account=None):
    result = client.post("/api/v1/alerts/rules", json={
        "target": "600519", "alert_type": "price_cross", "enabled": True,
        "parameters": {"direction": "above", "price": 90, "trigger_mode": mode},
        "notification_policy": {"channels": ["email"], **({"holding_account_id": account} if account else {})},
        "cooldown_policy": {"cooldown_seconds": 0},
    })
    assert result.status_code == 200, result.text
    return result.json()["id"]


@pytest.fixture
def holding(monitor):
    portfolio = PortfolioService()
    account = portfolio.create_account(name="Test", broker=None, market="cn", base_currency="CNY")["id"]

    def trade(side):
        portfolio.record_trade(account_id=account, symbol="600519", market="cn", currency="CNY",
                               trade_date=date.today(), side=side, quantity=10, price=85)

    trade("buy")
    return account, trade


def test_observation_upgrade_retains_quotes_without_inventing_position_revisions(tmp_path):
    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE alert_observations (
            rule_id INTEGER, target TEXT, revision DATETIME, observed_at DATETIME, price FLOAT,
            PRIMARY KEY (rule_id, target))""")
        conn.execute("INSERT INTO alert_observations VALUES (1, '600519', ?, ?, 89)",
                     ("2026-05-17 10:00:00", "2026-05-18 09:59:00"))
    DatabaseManager.reset_instance()
    try:
        for _ in range(2):
            db = DatabaseManager(f"sqlite:///{path}")
            with db.get_session() as session:
                row = session.get(AlertObservationRecord, (1, "600519"))
                assert row.price == 89 and row.position_revision is None
            DatabaseManager.reset_instance()
    finally:
        DatabaseManager.reset_instance()


@pytest.mark.parametrize("change", ["increase", "reopen", "legacy"])
def test_crossing_needs_two_observations_for_the_same_holding(monitor, holding, change):
    client, sample, notifier, _ = monitor
    account, trade = holding
    rid = rule(client, account=account)
    assert sample(89, 10)["triggered"] == 0
    if change == "legacy":
        with DatabaseManager.get_instance().session_scope() as session:
            session.get(AlertObservationRecord, (rid, "600519")).position_revision = None
    else:
        if change == "reopen":
            trade("sell")
        trade("buy")  # Even identical quantity and cost after reopening are new lots.
    assert sample(92, 11)["triggered"] == 0
    assert client.get("/api/v1/alerts/inbox").json()["items"] == []
    assert sample(89, 12)["triggered"] == 0
    assert sample(91, 13)["notified"] == 1
    notifier.send_with_results.assert_called_once()


@pytest.mark.parametrize("mode", ["cross", "level"])
@pytest.mark.parametrize("reopen", [False, True])
def test_holding_change_during_quote_cannot_publish_a_signal(monitor, holding, mode, reopen):
    client, sample, notifier, quote = monitor
    account, trade = holding
    rule(client, mode, account)
    sample(89, 10)

    async def replace(_code):
        trade("sell")
        if reopen:
            trade("buy")
        return SimpleNamespace(price=91, provider_timestamp="2026-05-18T09:59:11+08:00")

    quote.side_effect = replace
    stats = sample(91, 11)
    assert stats["skipped"] == 1 and not stats["triggered"] and not stats["failed"]
    assert client.get("/api/v1/alerts/inbox").json()["items"] == []
    assert client.get("/api/v1/alerts/triggers?status=triggered").json()["total"] == 0
    notifier.send_with_results.assert_not_called()


def test_inactive_account_skips_before_fetch_and_breaks_crossing_continuity(monitor, holding):
    client, sample, notifier, quote = monitor
    account, _ = holding
    rule(client, account=account)
    sample(89, 10)
    quote.reset_mock()
    assert PortfolioService().deactivate_account(account)
    stats = sample(92, 11)
    assert stats["skipped"] == 1 and not stats["failed"]
    quote.assert_not_awaited()
    assert PortfolioService().update_account(account, is_active=True)
    assert sample(92, 12)["triggered"] == 0
    notifier.send_with_results.assert_not_called()


def test_invalid_ledger_for_active_account_is_still_an_error(monitor, holding):
    client, sample, notifier, quote = monitor
    rule(client, account=holding[0])
    with patch("src.services.portfolio_research_service.matching_context", side_effect=ValueError("bad quantity")):
        stats = sample(92, 11)
    assert stats["failed"] == 1 and not stats["skipped"]
    quote.assert_not_awaited()
    notifier.send_with_results.assert_not_called()


def test_crossing_history_restart_duplicate_and_pause(monitor):
    client, sample, notifier, _ = monitor
    rid = rule(client)
    for second, price, count in [(11, 91, 0), (12, 89, 0), (11, 92, 0), (13, 90, 1),
                                 (13, 90, 0), (14, 91, 0), (15, 89, 0), (16, 92, 1)]:
        assert sample(price, second)["notified"] == count
    assert client.get("/api/v1/alerts/triggers?status=triggered").json()["total"] == 2
    assert client.get("/api/v1/alerts/notifications").json()["total"] == 2
    sample(89, 17)
    for op in ("disable", "enable"):
        assert client.post(f"/api/v1/alerts/rules/{rid}/{op}").status_code == 200
    assert sample(91, 18)["notified"] == 0
    assert notifier.send_with_results.call_count == 2


def test_missing_data_resets_and_dry_run_never_mutates(monitor):
    client, sample, notifier, quote = monitor
    rid = rule(client)
    assert sample(89, 20)["triggered"] == 0
    quote.return_value = SimpleNamespace(price=91, provider_timestamp="2026-05-18T09:59:21+08:00")
    assert client.post(f"/api/v1/alerts/rules/{rid}/test").status_code == 200
    assert sample(92, 22)["notified"] == 1
    sample(89, 23)
    assert sample(92, None)["skipped"] == 1
    assert sample(92, 24)["notified"] == 0
    assert notifier.send_with_results.call_count == 1


def test_revocation_in_quote_fetch_prevents_delivery(monitor):
    client, sample, notifier, quote = monitor
    rid = rule(client, "level")

    async def revoke(_code):
        from src.services.alert_service import AlertService
        AlertService().enable_rule(rid, False)
        return SimpleNamespace(price=100, provider_timestamp="2026-05-18T09:59:31+08:00")

    quote.side_effect = revoke
    assert sample(100, 31)["skipped"] == 1
    assert client.get("/api/v1/alerts/triggers?status=triggered").json()["total"] == 0
    notifier.send_with_results.assert_not_called()


def test_failed_write_rolls_back_sample(monitor):
    client, sample, notifier, _ = monitor
    rule(client)
    sample(89, 42)
    with patch("src.repositories.alert_repo.AlertRepository.add_trigger", side_effect=RuntimeError("offline")):
        assert sample(90, 43)["failed"] == 1
    notifier.send_with_results.assert_not_called()
    assert sample(90, 43)["notified"] == 1


class Router:
    def __init__(self):
        self.calls = []
        self._config = SimpleNamespace(email_receivers=["test@example.invalid"])
        self.reject = True

    def get_channels_for_route(self, route):
        from src.notification import NotificationChannel
        return [NotificationChannel.EMAIL, NotificationChannel.FEISHU]

    def send_with_results(self, content, *, channels, route_type, dedup_key):
        assert route_type == "alert" and len(channels) == 1
        channel = channels[0].value
        self.calls.append((channel, dedup_key))
        if self.reject == "lost":
            raise TimeoutError()
        sent = not self.reject or channel != "email"
        return NotificationDispatchResult(True, sent, "sent" if sent else "all_failed",
                                          [ChannelAttemptResult(channel, sent)])


def test_channel_retry_and_read_receipts(monitor):
    client, sample, _, _ = monitor
    rid = rule(client)
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "notification_policy": {"channels": ["email", "feishu"]}}).status_code == 200
    router = Router()
    sample(85, 10, active=router)
    assert sample(91, 20, active=router)["notified"] == 1
    def get():
        return client.get("/api/v1/alerts/inbox").json()["items"][0]
    item = get()
    failed, sent = item["deliveries"]
    assert failed["state"] == "failed" and sent["state"] == "accepted"
    assert not item["read"] and "test@example" not in str(item)
    assert client.post(f"/api/v1/alerts/inbox/{item['id']}/read").json()["read"]
    assert get()["read"]
    url = f"/api/v1/alerts/deliveries/{failed['id']}/retry?attempt=1"
    assert client.post(url).status_code == 202
    assert client.post(url).status_code == 409
    router.reject = False
    sample(91, 21, active=router)
    assert client.post(url).status_code == 409
    assert [pair[0] for pair in router.calls] == ["email", "feishu", "email"]
    assert [item["state"] for item in get()["deliveries"]] == ["accepted", "accepted"]


def test_paused_retry_expires_in_inbox_without_starting_monitor_or_replaying(monitor):
    from src.config import get_config
    from src.storage import AlertDeliveryRecord

    client, sample, _, _ = monitor
    rid = rule(client)
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "notification_policy": {"channels": ["email", "feishu"]}}).status_code == 200
    router = Router()
    sample(85, 10, active=router)
    sample(91, 20, active=router)
    config = get_config()
    worker = AlertWorker(notifier=router, config_provider=lambda: config)
    client.app.state.alert_poller = SimpleNamespace(status=lambda: {"running": True})
    config.agent_event_monitor_enabled = False

    def inbox():
        return client.get("/api/v1/alerts/inbox").json()

    data = inbox()
    assert data["monitorEnabled"] is False
    message, = data["items"]
    failed, accepted = message["deliveries"]
    retry = f"/api/v1/alerts/deliveries/{failed['id']}/retry?attempt=1"
    response = client.post(retry)
    assert response.status_code == 202
    assert response.json()["state"] == "queued" and response.json()["monitorEnabled"] is False
    assert config.agent_event_monitor_enabled is False
    worker.run_once()
    assert inbox()["items"][0]["deliveries"][0]["state"] == "queued"
    assert len(router.calls) == 2

    db = DatabaseManager.get_instance()
    with db.session_scope() as session:
        session.get(AlertMessageRecord, message["id"]).expires_at = datetime.now() - timedelta(seconds=1)
    expired = inbox()["items"][0]
    skipped, previous = expired["deliveries"]
    assert expired["expired"] and previous == accepted
    assert skipped["state"] == "skipped" and skipped["error"] == "expired" and skipped["attempts"] == 1
    assert client.post(retry).status_code == 409
    with db.get_session() as session:
        assert session.get(AlertDeliveryRecord, failed["id"]).state == "queued"  # GET is read-only.
    config.agent_event_monitor_enabled = True
    assert inbox()["monitorEnabled"] and inbox()["webWorkerRunning"]
    worker.run_once()
    assert inbox()["items"][0]["deliveries"] == expired["deliveries"]
    assert len(router.calls) == 2


@pytest.mark.parametrize("lost", ["exception", "missing_channel_receipt"])
def test_confirm_unknown_and_revalidate_recipient(monitor, lost):
    client, sample, _, _ = monitor
    rule(client)
    router = Router()
    router.reject = "lost"
    if lost == "missing_channel_receipt":
        def aggregate(*args, **kwargs):
            router.calls.append(kwargs["dedup_key"])
            return NotificationDispatchResult(True, True, "sent", [])
        router.send_with_results = aggregate
    sample(85, 11, active=router)
    sample(91, 12, active=router)
    sample(92, 13, active=router)
    assert len(router.calls) == 1
    def get():
        return client.get("/api/v1/alerts/inbox").json()["items"][0]["deliveries"][0]
    row = get()
    assert row["state"] == "unknown"
    if lost == "missing_channel_receipt":
        assert row["error"] == "receipt_missing"
        attempt, = client.get("/api/v1/alerts/notifications").json()["items"]
        assert attempt["channel"] == row["channel"] and attempt["error_code"] == "receipt_missing"
        assert not attempt["success"] and not attempt["retryable"]
    url = f"/api/v1/alerts/deliveries/{row['id']}/retry?attempt=1"
    assert client.post(url).status_code == 409
    assert client.post(url + "&confirm_unknown=true").status_code == 202
    router._config.email_receivers = ["changed@example.invalid"]
    sample(93, 14, active=router)
    assert len(router.calls) == 1 and get()["error"] == "channel_changed"


def test_crash_before_io_recovers_but_after_claim_does_not_replay(monitor):
    from src.storage import AlertDeliveryRecord

    client, sample, _, _ = monitor
    rule(client)
    router = Router()
    sample(85, 20, active=router)
    with patch("src.services.alert_delivery.deliver", side_effect=RuntimeError("restart")):
        sample(91, 21, active=router)
    assert router.calls == []
    router.reject = False
    sample(92, 22, active=router)
    assert len(router.calls) == 1
    sample(85, 23, active=router)
    with patch("src.services.alert_delivery._send", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            sample(93, 24, active=router)
    with DatabaseManager.get_instance().session_scope() as session:
        item = session.query(AlertDeliveryRecord).filter_by(state="sending").one()
        item.updated_at = datetime.now() - timedelta(hours=1)
    sample(94, 25, active=router)
    assert len(router.calls) == 1
    assert client.get("/api/v1/alerts/inbox").json()["items"][0]["deliveries"][0]["state"] == "unknown"



def test_recovered_delivery_starts_cooldown_before_next_level_sample(monitor):
    client, sample, _, _ = monitor
    rid = rule(client, "level")
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "cooldown_policy": {"cooldown_seconds": 600}}).status_code == 200
    router = Router()
    router.reject = False
    with patch("src.services.alert_delivery.deliver", side_effect=RuntimeError("power lost")):
        sample(91, 21, active=router)
    assert not router.calls
    result = sample(93, 22, active=router)
    assert result["cooldown_suppressed"] == 1
    assert len(router.calls) == 1
    items = client.get("/api/v1/alerts/inbox").json()["items"]
    assert len(items) == 1 and items[0]["deliveries"][0]["state"] == "accepted"



def test_inbox_only_honors_cooldown_without_external_acceptance(monitor):
    client, sample, _, _ = monitor
    rid = rule(client, "level")
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "cooldown_policy": {"cooldown_seconds": 600}}).status_code == 200
    router = Router()
    router.get_channels_for_route = Mock(return_value=[])
    for second in (21, 22, 23):
        assert sample(93, second, active=router)["notified"] == 0
    assert not router.calls
    items = client.get("/api/v1/alerts/inbox").json()["items"]
    assert len(items) == 1 and not items[0]["deliveries"]


@pytest.fixture
def production_router(monitor, monkeypatch):
    """Exercise routing and noise policies with no network senders."""
    from src.notification import NotificationChannel, NotificationService
    from src.notification_noise import reset_notification_noise_state
    reset_notification_noise_state()
    service = NotificationService()
    service._available_channels = [NotificationChannel.EMAIL, NotificationChannel.FEISHU]
    monkeypatch.setattr(service, "_send_to_static_channel", Mock(return_value=True))
    try:
        yield service
    finally:
        reset_notification_noise_state()


def test_delivery_noise_policy_does_not_suppress_sibling_channel(monitor, production_router, monkeypatch):
    client, sample, _, _ = monitor
    rid = rule(client, "level")
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "notification_policy": {"channels": ["email", "feishu"]}}).status_code == 200
    monkeypatch.setattr(production_router._config, "notification_cooldown_seconds", 60)
    sample(93, 21, active=production_router)
    item = client.get("/api/v1/alerts/inbox").json()["items"][0]
    assert [delivery["state"] for delivery in item["deliveries"]] == ["accepted", "accepted"]
    assert production_router._send_to_static_channel.call_count == 2
    sample(94, 22, active=production_router)
    assert production_router._send_to_static_channel.call_count == 2


@pytest.mark.parametrize("response", [TimeoutError(), False])
def test_delivery_real_channel_missing_receipt_requires_confirmation(monitor, production_router, response):
    client, sample, _, _ = monitor
    rid = rule(client, "level")
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "cooldown_policy": {"cooldown_seconds": 600}}).status_code == 200
    production_router._send_to_static_channel.side_effect = [response, True]
    sample(93, 21, active=production_router)
    item = client.get("/api/v1/alerts/inbox").json()["items"][0]["deliveries"][0]
    assert item["state"] == "unknown"
    sample(94, 22, active=production_router)
    assert production_router._send_to_static_channel.call_count == 1
    url = f"/api/v1/alerts/deliveries/{item['id']}/retry?attempt=1"
    assert client.post(url).status_code == 409
    assert client.post(url + "&confirm_unknown=true").status_code == 202
    sample(95, 23, active=production_router)
    assert production_router._send_to_static_channel.call_count == 2


def test_delivery_revised_rule_uses_fresh_cooldown_and_evidence(monitor):
    client, sample, notifier, _ = monitor
    rid = rule(client, "level")
    url = f"/api/v1/alerts/rules/{rid}"
    assert client.patch(url, json={"cooldown_policy": {"cooldown_seconds": 600}}).status_code == 200
    sample(93, 21)
    assert client.get(url).json()["cooldown_active"]
    updated = client.patch(url, json={
        "parameters": {"direction": "above", "price": 92, "trigger_mode": "level"}})
    assert updated.status_code == 200 and not updated.json()["cooldown_active"]
    sample(93, 21)
    assert notifier.send_with_results.call_count == 2
    items = client.get("/api/v1/alerts/inbox").json()["items"]
    assert items[0]["triggerId"] != items[1]["triggerId"]


def test_delivery_partial_retry_does_not_move_initial_cooldown(monitor):
    client, sample, _, _ = monitor
    rid = rule(client, "level")
    url = f"/api/v1/alerts/rules/{rid}"
    assert client.patch(url, json={
        "cooldown_policy": {"cooldown_seconds": 600},
        "notification_policy": {"channels": ["email", "feishu"]}}).status_code == 200
    router = Router()
    sample(93, 21, active=router)
    expires = client.get(url).json()["cooldown_until"]
    item = client.get("/api/v1/alerts/inbox").json()["items"][0]["deliveries"][0]
    assert client.post(f"/api/v1/alerts/deliveries/{item['id']}/retry?attempt=1").status_code == 202
    router.reject = False
    sample(94, 22, active=router)
    assert [pair[0] for pair in router.calls] == ["email", "feishu", "email"]
    assert client.get(url).json()["cooldown_until"] == expires


def test_delivery_deleted_and_recreated_rule_does_not_inherit_old_state(monitor):
    client, sample, notifier, _ = monitor
    rid = rule(client, "level")
    url = f"/api/v1/alerts/rules/{rid}"
    settings = {"cooldown_policy": {"cooldown_seconds": 600}}
    assert client.patch(url, json=settings).status_code == 200
    sample(93, 21)
    assert client.patch(url, json={"name": "Rename"}).json()["cooldown_active"]
    assert client.delete(url).status_code == 200
    replacement = client.post("/api/v1/alerts/rules", json={
        "target": "600519", "alert_type": "price_cross", "enabled": True,
        "parameters": {"direction": "above", "price": 90, "trigger_mode": "level"},
        "notification_policy": {"channels": ["email"]}, **settings,
    })
    assert replacement.status_code == 200 and not replacement.json()["cooldown_active"]
    sample(93, 21)
    assert notifier.send_with_results.call_count == 2
    items = client.get("/api/v1/alerts/inbox").json()["items"]
    assert items[0]["triggerId"] != items[1]["triggerId"]


def test_delivery_queued_retry_stops_after_rule_revocation(monitor):
    client, sample, _, _ = monitor
    rid = rule(client, "level")
    router = Router()
    sample(93, 21, active=router)
    item = client.get("/api/v1/alerts/inbox").json()["items"][0]["deliveries"][0]
    retry = f"/api/v1/alerts/deliveries/{item['id']}/retry?attempt=1"
    assert client.post(retry).status_code == 202
    assert client.post(f"/api/v1/alerts/rules/{rid}/disable").status_code == 200
    router.reject = False
    sample(94, 22, active=router)
    assert len(router.calls) == 1
    row = client.get("/api/v1/alerts/inbox").json()["items"][0]["deliveries"][0]
    assert row["state"] == "skipped" and row["error"] == "rule_or_holding_changed"


@pytest.mark.parametrize("change", ["reopen", "deactivate", "expire"])
@pytest.mark.parametrize("queued", [False, True])
def test_delivery_rechecks_holding_and_expiry_on_retry_and_claim(monitor, holding, change, queued):
    from src.services.alert_delivery import recover

    client, sample, _, _ = monitor
    account, trade = holding
    rule(client, "level", account)
    router = Router()
    sample(93, 21, active=router)
    message = client.get("/api/v1/alerts/inbox").json()["items"][0]
    delivery = message["deliveries"][0]
    assert delivery["state"] == "failed"
    retry = f"/api/v1/alerts/deliveries/{delivery['id']}/retry?attempt=1"
    if queued:
        assert client.post(retry).status_code == 202
    if change == "reopen":
        trade("sell")
        trade("buy")
    else:
        assert PortfolioService().deactivate_account(account)
        if change == "expire":
            with DatabaseManager.get_instance().session_scope() as session:
                session.get(AlertMessageRecord, message["id"]).expires_at = datetime.now() - timedelta(seconds=1)
    if not queued:
        assert client.post(retry).status_code == 409
    router.reject = False
    recover(AlertWorker(notifier=router))
    assert len(router.calls) == 1
    row = client.get("/api/v1/alerts/inbox").json()["items"][0]["deliveries"][0]
    assert row["attempts"] == 1
    if queued:
        assert row["state"] == "skipped"
        assert row["error"] == ("expired" if change == "expire" else "rule_or_holding_changed")
    else:
        assert row["state"] == "failed"
