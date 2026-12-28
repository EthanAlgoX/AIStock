"""Exercise the durable worker and the daily dispatcher with synthetic HTTP responses."""
from copy import copy
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests

from src.config import get_config
from src.notification import NotificationChannel, NotificationService
from src.notification_noise import reset_notification_noise_state
from src.notification_targets import channel_binding, custom_bindings
from src.services.portfolio_daily_service import PortfolioDailyService
from src.storage import AlertMessageRecord, DatabaseManager
from tests.test_personal_alert_flow import monitor, rule  # noqa: F401
from tests.test_portfolio_daily import ledger, workspace  # noqa: F401


FIRST = "https://receiver.invalid/first?secret=example"
SECOND = "https://receiver.invalid/second?secret=example"
TOKEN = "synthetic-bearer"


def _response(status):
    return SimpleNamespace(status_code=status, text=FIRST + TOKEN)


@pytest.fixture
def hooks(monkeypatch):
    config = copy(get_config())
    config.custom_webhook_urls = [FIRST, SECOND, FIRST]
    config.custom_webhook_bearer_token = TOKEN
    config.custom_webhook_body_template = '{"summary":$content_json}'
    config.notification_report_channels = config.notification_alert_channels = ["custom"]
    config.notification_cooldown_seconds = config.notification_dedup_ttl_seconds = 300
    reset_notification_noise_state()
    post = Mock()
    monkeypatch.setattr("src.notification.get_config", lambda: config)
    monkeypatch.setattr("src.notification_sender.custom_webhook_sender.requests.post", post)
    try:
        yield config, post
    finally:
        reset_notification_noise_state()


def _inbox(client):
    return client.get("/api/v1/alerts/inbox").json()["items"][0]["deliveries"]


def _trigger(monitor, config):  # noqa: F811
    client, sample, _, _ = monitor
    rid = rule(client)
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "notification_policy": {"channels": ["custom"]},
        "cooldown_policy": {"cooldown_seconds": 600},
    }).is_success
    notifier = NotificationService()
    sample(85, 10, active=notifier)
    sample(91, 11, active=notifier)
    assert notifier._custom_webhook_urls is config.custom_webhook_urls
    return _inbox(client)


def test_per_target_retry_and_privacy(monitor, hooks, caplog):  # noqa: F811
    caplog.set_level("DEBUG", logger="src.notification_sender.custom_webhook_sender")
    config, post = hooks
    client, sample, _, _ = monitor
    post.side_effect = [_response(200), _response(503), _response(200)]
    accepted, failed = _trigger(monitor, config)
    assert [(item["channel"], item["state"]) for item in (accepted, failed)] == [
        ("custom:1", "accepted"), ("custom:2", "failed"),
    ]
    assert failed["error"] == "http_error"
    retry = "/api/v1/alerts/deliveries/{}/retry?attempt=1"
    assert client.post(retry.format(accepted["id"])).status_code == 409
    assert client.post(retry.format(failed["id"])).status_code == 202
    assert client.post(retry.format(failed["id"])).status_code == 409
    sample(92, 12, active=NotificationService())
    assert [call.args[0] for call in post.call_args_list] == [FIRST, SECOND, SECOND]
    for call in post.call_args_list:
        assert call.kwargs["headers"]["Authorization"] == "Bearer " + TOKEN
        assert "600519" in json.loads(call.kwargs["data"])["summary"]
    assert [(row["attempts"], row["state"]) for row in _inbox(client)] == [(1, "accepted"), (2, "accepted")]
    for value in ("receiver.invalid", TOKEN):
        assert value not in caplog.text + str(_inbox(client)) + str(failed)


@pytest.mark.parametrize("change", ["url", "reorder", "token", "template"])
def test_unknown_needs_confirmation_and_changed_target_is_not_retried(monitor, hooks, caplog, change):  # noqa: F811
    config, post = hooks
    client, sample, _, _ = monitor
    post.side_effect = [_response(200), TimeoutError(SECOND + TOKEN)]
    accepted, uncertain = _trigger(monitor, config)
    assert accepted["state"] == "accepted" and uncertain["state"] == "unknown"
    retry = f"/api/v1/alerts/deliveries/{uncertain['id']}/retry?attempt=1"
    assert client.post(retry).status_code == 409
    assert client.post(retry + "&confirm_unknown=true").status_code == 202
    if change == "url":
        config.custom_webhook_urls[1] = SECOND + "-replacement"
    elif change == "reorder":
        config.custom_webhook_urls = [SECOND, FIRST]
    elif change == "token":
        config.custom_webhook_bearer_token = "replacement"
    else:
        config.custom_webhook_body_template = None
    sample(92, 12, active=NotificationService())
    assert post.call_count == 2
    skipped = _inbox(client)[1]
    assert skipped["state"] == "skipped" and skipped["error"] == "channel_changed"
    assert "receiver.invalid" not in caplog.text and TOKEN not in caplog.text


def test_duplicate_only_uses_legacy_single_receipt(monitor, hooks):  # noqa: F811
    config, post = hooks
    config.custom_webhook_urls = [FIRST, FIRST]
    post.return_value = _response(503)
    item, = _trigger(monitor, config)
    assert item["channel"] == "custom" and item["state"] == "unknown"
    post.assert_called_once()


@pytest.mark.parametrize("channel", ["wechat", "dingtalk"])
@pytest.mark.parametrize("status,code,outcome", [
    (200, 0, "accepted"), (200, 310000, "failed"), (200, False, "unknown"),
    (200, 0.0, "unknown"), (200, None, "unknown"), (307, 0, "unknown"), (308, 0, "unknown"),
])
def test_robot_alert_requires_a_direct_integer_ack(monitor, hooks, caplog, channel, status, code, outcome):  # noqa: F811
    config, post = hooks
    setattr(config, channel + "_webhook_url", FIRST)
    config.notification_alert_channels = [channel]
    post.return_value = SimpleNamespace(status_code=status, json=lambda: {"errcode": code, "errmsg": FIRST + TOKEN})
    client, sample, _, _ = monitor
    rid = rule(client)
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={"notification_policy": {"channels": [channel]}}).is_success
    sender = NotificationService()
    sample(85, 10, active=sender)
    sample(91, 11, active=sender)
    row, = _inbox(client)
    assert (row["channel"], row["state"], row["attempts"]) == (channel, outcome, 1)
    if outcome == "failed":
        assert row["error"] == "channel_rejected"
    if outcome == "unknown":
        assert client.post(f"/api/v1/alerts/deliveries/{row['id']}/retry?attempt=1").status_code == 409
    post.assert_called_once()
    assert post.call_args.kwargs["allow_redirects"] is False
    assert all(value not in caplog.text + str(row) for value in (FIRST, TOKEN))


def test_wechat_image_redirect_cannot_count_as_delivery(hooks):
    config, post = hooks
    config.wechat_webhook_url = FIRST
    post.return_value = SimpleNamespace(status_code=307, json=lambda: {"errcode": 0})
    assert NotificationService()._send_wechat_image(b"synthetic") is False
    post.assert_called_once()
    assert post.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("channel,status", [("ntfy", 302), ("gotify", 307)])
def test_push_redirect_is_not_delivery_and_does_not_expose_response(hooks, caplog, channel, status):
    config, post = hooks
    config.notification_report_channels = [channel]
    config.ntfy_url = "https://receiver.invalid/publish/topic"
    config.gotify_url = "https://receiver.invalid/push"
    config.ntfy_token = config.gotify_token = TOKEN
    caplog.set_level("DEBUG", logger=f"src.notification_sender.{channel}_sender")
    post.return_value = _response(status)
    result = NotificationService().send_with_results("report", route_type="report", durable_delivery=True)
    post.assert_called_once()
    assert post.call_args.kwargs["allow_redirects"] is False
    receipt, = result.channel_results
    assert not result.success and receipt.channel == channel and receipt.receipt_unknown
    assert all(value not in caplog.text + str(result) for value in (FIRST, TOKEN))


@pytest.mark.parametrize("channel", ["wechat", "dingtalk"])
def test_one_accepted_chunk_does_not_permit_unconfirmed_retry(hooks, channel):
    config, post = hooks
    config.notification_alert_channels = [channel]
    config.wechat_max_bytes = 3  # Enter the chunking path before substituting its two fragments.
    setattr(config, channel + "_webhook_url", FIRST)
    post.side_effect = [SimpleNamespace(status_code=200, json=lambda code=code: {"errcode": code})
                        for code in (0, 310000)]
    with patch("src.notification_sender." + channel + "_sender.chunk_content_by_max_bytes",
               return_value=["one", "two"]), patch("time.sleep"):
        result = NotificationService().send_with_results("sample", route_type="alert", durable_delivery=True)
    assert post.call_count == 2 and all(c.kwargs["allow_redirects"] is False for c in post.call_args_list)
    assert not result.success and result.channel_results[0].receipt_unknown


@pytest.mark.parametrize("channel", ["discord", "telegram"])
@pytest.mark.parametrize("failure", ["timeout", "connection", "server", "redirect"])
def test_durable_bot_receipts_do_not_replay_or_change_ordinary_retry_policy(hooks, channel, failure, caplog):
    config, post = hooks
    config.notification_report_channels = [channel]
    config.discord_webhook_url = FIRST
    config.telegram_bot_token = config.telegram_chat_id = TOKEN
    sender = NotificationService()
    success = SimpleNamespace(status_code=200, json=lambda: {"ok": True})
    failed = {
        "timeout": requests.Timeout(FIRST), "connection": requests.ConnectionError(TOKEN),
        "server": SimpleNamespace(status_code=503, text="Markdown " + FIRST),
        "redirect": SimpleNamespace(status_code=307, text="Markdown " + TOKEN),
    }[failure]
    with patch("time.sleep") as delay:
        post.side_effect = [failed, success]
        result = sender.send_with_results("report", route_type="report", durable_delivery=True)
        post.assert_called_once()
        delay.assert_not_called()
        assert post.call_args.kwargs["allow_redirects"] is False
        assert not result.success and result.channel_results[0].receipt_unknown
        assert all(value not in caplog.text + str(result) for value in (FIRST, TOKEN))
        post.reset_mock()
        post.side_effect = [requests.Timeout(), success]
        assert sender.send_with_results("ordinary report", route_type="report").success
        assert post.call_count == 2


@pytest.mark.parametrize("transition", ["legacy", "single_to_multiple", "multiple_to_single"])
def test_unknown_receipt_keeps_cooldown_across_webhook_slot_changes(monitor, hooks, transition):  # noqa: F811
    config, post = hooks
    client, sample, _, _ = monitor
    rid = rule(client, "level")
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "notification_policy": {"channels": ["custom"]},
        "cooldown_policy": {"cooldown_seconds": 600},
    }).is_success
    if transition == "legacy":
        # Before the upgrade a single ambiguous receipt covered the whole list.
        aggregate = {"custom": channel_binding(config, "custom")}
        with patch("src.services.alert_delivery.destinations", return_value=aggregate), \
                patch("src.services.alert_delivery._send", side_effect=TimeoutError()):
            sample(91, 11, active=NotificationService())
    else:
        if transition == "single_to_multiple":
            config.custom_webhook_urls = [FIRST]
        post.side_effect = TimeoutError()
        sample(91, 11, active=NotificationService())
        config.custom_webhook_urls = [FIRST] if transition == "multiple_to_single" else [FIRST, SECOND]
    previous = _inbox(client)
    assert previous and all(item["state"] == "unknown" for item in previous)
    post.reset_mock(side_effect=True)
    post.return_value = _response(200)
    assert sample(92, 12, active=NotificationService())["triggered"] == 1
    post.assert_not_called()
    assert _inbox(client) == previous
    with DatabaseManager.get_instance().session_scope() as session:
        session.query(AlertMessageRecord).one().created_at -= timedelta(seconds=601)
    assert sample(93, 13, active=NotificationService())["notified"] == 1
    assert post.call_count == len(set(config.custom_webhook_urls))


def test_reloaded_config_cannot_redirect_or_retain_an_old_alert_destination(monitor, hooks):  # noqa: F811
    config, post = hooks
    replacement = copy(config)
    replacement.custom_webhook_urls = [FIRST, SECOND + "-new"]
    with patch("src.notification.get_config", return_value=config) as provider:
        def reload_during_post(*args, **kwargs):
            provider.return_value = replacement
            return _response(200)

        post.side_effect = reload_during_post
        first, next_target = _trigger(monitor, config)
    assert first["state"] == "accepted"
    assert next_target["state"] == "skipped" and next_target["error"] == "channel_changed"
    assert [call.args[0] for call in post.call_args_list] == [FIRST]


@pytest.mark.parametrize("change", ["revoked", "replaced", "unreadable", "unchanged"])
def test_reload_before_first_ack_rechecks_next_static_destination(monitor, hooks, change, caplog):  # noqa: F811
    config, post = hooks
    config.wechat_webhook_url, config.dingtalk_webhook_url = FIRST, SECOND
    config.notification_alert_channels = ["wechat", "dingtalk"]
    client, sample, _, _ = monitor
    rid = rule(client)
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "notification_policy": {"channels": ["wechat", "dingtalk"]},
    }).is_success
    with patch("src.notification.get_config", return_value=config) as provider:
        def first_ack(url, **kwargs):
            if url == FIRST:
                replacement = copy(config)
                if change == "revoked":
                    replacement.notification_alert_channels = ["wechat"]
                elif change == "replaced":
                    replacement.dingtalk_webhook_url = SECOND + "-new"
                elif change == "unreadable":
                    provider.side_effect = RuntimeError(TOKEN)
                provider.return_value = replacement
            return SimpleNamespace(status_code=200, json=lambda: {"errcode": 0})

        post.side_effect = first_ack
        sender = NotificationService()
        sample(85, 10, active=sender)
        sample(91, 11, active=sender)
    first, second = _inbox(client)
    assert (first["channel"], first["state"]) == ("wechat", "accepted")
    assert second["channel"] == "dingtalk"
    if change == "unchanged":
        assert second["state"] == "accepted"
        assert [call.args[0] for call in post.call_args_list] == [FIRST, SECOND]
    else:
        assert [call.args[0] for call in post.call_args_list] == [FIRST]
        assert second["state"] == "skipped" and second["error"] == "channel_changed"
        assert second["attempts"] == 0
        retry = f"/api/v1/alerts/deliveries/{second['id']}/retry?attempt=1"
        assert client.post(retry + "&confirm_unknown=true").status_code == 409
    assert all(value not in caplog.text + str(_inbox(client)) for value in (FIRST, SECOND, TOKEN))


def test_static_target_rechecked_after_the_queue_claim(monitor, hooks):  # noqa: F811
    config, post = hooks
    config.wechat_webhook_url = FIRST
    config.notification_alert_channels = ["wechat"]
    client, sample, _, _ = monitor
    rid = rule(client, "level")
    assert client.patch(f"/api/v1/alerts/rules/{rid}", json={
        "notification_policy": {"channels": ["wechat"]},
    }).is_success
    with patch("src.notification.get_config", return_value=config) as provider:
        sender = NotificationService()
        send = sender.send_with_results

        def reload_during_render(*args, **kwargs):
            replacement = copy(config)
            replacement.wechat_webhook_url = SECOND
            provider.return_value = replacement
            return send(*args, **kwargs)

        with patch.object(sender, "send_with_results", side_effect=reload_during_render):
            sample(91, 11, active=sender)
    post.assert_not_called()
    item, = _inbox(client)
    assert (item["state"], item["error"], item["attempts"]) == ("skipped", "channel_changed", 1)


def test_mixed_route_keeps_one_noise_reservation_and_individual_results(hooks):
    config, post = hooks
    config.notification_report_channels = ["email", "custom"]
    post.side_effect = [_response(200), _response(503)]
    service = NotificationService()
    service._available_channels = [NotificationChannel.EMAIL, NotificationChannel.CUSTOM]
    options = dict(route_type="report", dedup_key="synthetic-report", custom_targets=custom_bindings(config))
    with patch.object(service, "send_to_email", return_value=True) as email:
        first = service.send_with_results("test content", **options)
        second = service.send_with_results("test content", **options)
    assert first.status == "partial_failed" and second.status == "noise_suppressed"
    assert [(item.channel, item.success) for item in first.channel_results] == [
        ("email", True), ("custom:1", True), ("custom:2", False),
    ]
    email.assert_called_once()
    assert post.call_count == 2


@pytest.mark.parametrize("statuses, expected", [
    ((200, 503), "partial"), ((200, None), "partial_unknown"), ((200, 200), "accepted"),
    ((503, 503), "failed"), ((503, None), "unknown"),
])
def test_daily_webhook_outcome_is_per_target_and_not_replayed(ledger, hooks, statuses, expected):  # noqa: F811
    client, path = ledger
    config, post = hooks
    assert client.put(path + "/daily-plan", json={
        "enabled": True, "notify": True, "run_at": "00:00", "revision": 0,
    }).is_success
    post.side_effect = [_response(status) if status else TimeoutError(SECOND) for status in statuses]
    with patch("src.services.portfolio_daily_service._DELIVERY") as pool:
        service = PortfolioDailyService()
        service.tick()
        function, key = pool.submit.call_args.args
        function(key)
        function(key)
        service.tick()
        pool.submit.assert_called_once()
    assert [call.args[0] for call in post.call_args_list] == [FIRST, SECOND]
    assert config.custom_webhook_urls == [FIRST, SECOND, FIRST]
    for call in post.call_args_list:
        assert "paper" not in json.loads(call.kwargs["data"])["summary"]
    latest = client.get(path + "/daily-brief").json()["latest"]
    assert latest["delivery"] == expected and "receiver.invalid" not in str(latest)


@pytest.mark.parametrize("channel,reply,expected", [
    ("custom", "lost", "unknown"), ("custom", 307, "unknown"), ("custom", 503, "failed"),
    ("feishu", "lost", "unknown"), ("feishu", "rejected", "failed"), ("feishu", "ok", "accepted"),
])
def test_single_target_brief_uses_the_receipt_and_never_replays(ledger, hooks, channel, reply, expected):  # noqa: F811
    client, path = ledger
    config, post = hooks
    config.notification_report_channels = [channel]
    config.feishu_webhook_url = FIRST if channel == "feishu" else None
    config.custom_webhook_urls = [] if channel == "feishu" else [FIRST]
    if reply == "lost":
        post.side_effect = requests.ConnectionError(FIRST)
    elif channel == "feishu":
        post.return_value = SimpleNamespace(status_code=200, json=lambda: {"code": 0 if reply == "ok" else 19024})
    else:
        post.return_value = _response(reply)
    assert client.put(path + "/daily-plan", json={
        "enabled": True, "notify": True, "run_at": "00:00", "revision": 0,
    }).is_success
    with patch("src.services.portfolio_daily_service._DELIVERY") as pool:
        service = PortfolioDailyService()
        service.tick()
        dispatch, key = pool.submit.call_args.args
        dispatch(key)
        dispatch(key)
        service.tick()
        pool.submit.assert_called_once()
    assert post.call_count == (2 if reply == "rejected" else 1)
    assert all(call.kwargs["allow_redirects"] is False for call in post.call_args_list)
    assert service.view(key[0])["latest"]["delivery"] == expected


@pytest.mark.parametrize("change", ["address", "token", "from_empty"])
def test_queued_report_cannot_adopt_another_configuration(ledger, hooks, change):  # noqa: F811
    client, path = ledger
    config, post = hooks
    assert client.put(path + "/daily-plan", json={
        "enabled": True, "notify": True, "run_at": "00:00", "revision": 0,
    }).is_success
    if change == "from_empty":
        config.custom_webhook_urls = []
    service = PortfolioDailyService()
    with patch("src.services.portfolio_daily_service._DELIVERY") as pool:
        service.tick()
    dispatch, key = pool.submit.call_args.args
    assert "receiver.invalid" not in repr(dispatch) and TOKEN not in repr(dispatch)
    replacement = copy(config)
    if change == "token":
        replacement.custom_webhook_bearer_token = "another-token"
    else:
        replacement.custom_webhook_urls = [FIRST, SECOND + "-new"]
    with patch("src.notification.get_config", return_value=replacement):
        dispatch(key)
    dispatch(key)
    post.assert_not_called()
    assert service.view(key[0])["latest"]["delivery"] == "superseded"


@pytest.mark.parametrize("reload_config", [False, True])
def test_dispatch_claim_and_target_binding_survive_concurrent_change(ledger, hooks, reload_config):  # noqa: F811
    client, path = ledger
    config, post = hooks
    assert client.put(path + "/daily-plan", json={
        "enabled": True, "notify": True, "run_at": "00:00", "revision": 0,
    }).is_success
    service = PortfolioDailyService()
    with patch("src.services.portfolio_daily_service._DELIVERY") as pool:
        service.tick()
    dispatch, key = pool.submit.call_args.args
    observed = []

    def first_response(*args, **kwargs):
        observed.append(service.view(key[0])["latest"]["delivery"])
        if len(observed) == 1:
            dispatch(key)
        if reload_config:
            replacement = copy(config)
            replacement.custom_webhook_urls = [FIRST, SECOND + "-replacement"]
            provider.return_value = replacement
        else:
            config.custom_webhook_urls[1] = SECOND + "-replacement"
        return _response(200)

    post.side_effect = first_response
    with patch("src.notification.get_config", return_value=config) as provider:
        dispatch(key)
    assert observed == ["sending"]
    assert [call.args[0] for call in post.call_args_list] == [FIRST]
    assert service.view(key[0])["latest"]["delivery"] == "partial"
