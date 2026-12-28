"""DB-backed price monitor restart, missed sampling and alert status API."""
from datetime import datetime, timedelta
from types import SimpleNamespace

from src.services.alert_coverage import _windows
from tests.alert_clock import market_clock
from tests.test_personal_alert_flow import monitor, rule  # noqa: F401


def _receipt(monitor, at, healthy=True, price=88):
    _client, sample, _notifier, quote = monitor
    value = f"2026-05-18T{at}:00+08:00"

    async def fetch(_code):
        return SimpleNamespace(price=price, provider_timestamp=value if healthy else None)

    with market_clock(value):
        quote.side_effect = fetch
        return sample(price, 5)


def gaps(client):
    status = client.get("/api/v1/alerts/status?include_coverage=true")
    assert status.status_code == 200, status.text
    return status.json()["coverage_gaps"]


def test_restarted_worker_exposes_interrupted_windows_without_replaying_threshold(monitor):
    client, _sample, notifier, _quote = monitor
    rid = rule(client)
    _receipt(monitor, "09:40")
    assert gaps(client) == []
    _receipt(monitor, "10:00", price=94)
    assert gaps(client) == [{
        "rule_id": rid, "target": "600519", "start": "2026-05-18T01:45:00+00:00",
        "end": "2026-05-18T02:00:00+00:00", "cause": "missed_check", "verified_hours": True,
    }]
    _receipt(monitor, "10:05")
    _receipt(monitor, "10:10", healthy=False)
    _receipt(monitor, "10:15", healthy=False)
    _receipt(monitor, "10:20", price=94)
    assert gaps(client)[0] == {
        "rule_id": rid, "target": "600519", "start": "2026-05-18T02:10:00+00:00",
        "end": "2026-05-18T02:20:00+00:00", "cause": "no_sample", "verified_hours": True,
    }
    assert len(gaps(client)) == 2
    assert "coverage_gaps" not in client.get("/api/v1/alerts/status").json()
    assert client.get("/api/v1/alerts/status?include_coverage=true&target=NVDA").json()["coverage_gaps"] == []
    assert client.get("/api/v1/alerts/triggers?status=triggered").json()["total"] == 0
    notifier.send_with_results.assert_not_called()
    for op in ("disable", "enable"):
        assert client.post(f"/api/v1/alerts/rules/{rid}/{op}").status_code == 200
        assert gaps(client) == []
    _receipt(monitor, "11:05")
    assert gaps(client) == []


def test_breaks_and_weekends_are_excluded_and_unsupported_market_is_explicit():
    def windows(start, end, market="cn"):
        return list(_windows(market, datetime.fromisoformat(start), datetime.fromisoformat(end),
                             "missed_check", timedelta(minutes=5)))

    assert windows("2026-05-15T07:00", "2026-05-18T01:31") == []
    split = windows("2026-05-18T03:20", "2026-05-18T05:10")
    assert len(split) == 2
    assert split[0]["end"] == "2026-05-18T03:30:00+00:00"
    assert split[1]["start"] == "2026-05-18T05:00:00+00:00"
    assert not windows("2026-05-18T03:20", "2026-05-18T05:00", "unknown")[0]["verified_hours"]
    assert windows("2026-11-27T18:00", "2026-11-27T21:00", "us") == []
