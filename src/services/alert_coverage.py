"""Show gaps in live price monitoring without inferring or replaying trades."""

import json
import logging
from datetime import timedelta, timezone
from functools import lru_cache

from src.core import trading_calendar as calendar
from src.storage import AlertCoverageRecord, AlertRuleRecord

logger = logging.getLogger(__name__)
HISTORY_LIMIT = 20


def _utc(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _stamp(value):
    return value.replace(tzinfo=timezone.utc).isoformat(timespec="seconds")


@lru_cache(maxsize=128)
def _sessions(market, first, last):
    exchange = calendar.get_exchange_calendar(calendar.MARKET_EXCHANGE[market])
    sessions = exchange.sessions_in_range(first, last)[-HISTORY_LIMIT:]
    spans = []
    for session in sessions:
        start = _utc(exchange.session_open(session))
        end = _utc(exchange.session_close(session))
        if exchange.session_has_break(session):
            spans.append((start, _utc(exchange.session_break_start(session))))
            start = _utc(exchange.session_break_end(session))
        spans.append((start, end))
    return spans


def _windows(market, start, end, cause, interval):
    """Intersect the missing time with actual sessions, including breaks and half days."""
    verified = True
    spans = [(start, end)]
    if market != "crypto":
        try:
            first = calendar.get_market_now(market, start.replace(tzinfo=timezone.utc)).date()
            last = calendar.get_market_now(market, end.replace(tzinfo=timezone.utc)).date()
            spans = _sessions(market, first, last)
        except Exception:
            # A missing calendar is not evidence that an exchange was open.
            verified = False
    for opening, closing in spans:
        left, right = max(start, opening), min(end, closing)
        if left >= right:
            continue
        # A restart just after the open may precede the first scheduled poll.
        if cause == "missed_check" and left == opening and right - left < interval:
            continue
        yield {"start": _stamp(left), "end": _stamp(right), "cause": cause, "verified_hours": verified}


class CoverageBatch:
    """Commit one batch per cycle, independently of notification routing or cooldown."""

    def __init__(self, config):
        from src.services.runtime_scheduler import _agent_event_monitor_interval_seconds

        self.interval = timedelta(seconds=_agent_event_monitor_interval_seconds(config))
        self.receipts = {}

    def observe(self, rule_id, target, revision, status):
        now = _utc(calendar.get_market_now("crypto"))
        unavailable = status in {"skipped", "failed", "degraded"}
        self.receipts[(rule_id, target)] = (revision, now, unavailable)

    def save(self, db):
        if not self.receipts:
            return
        try:
            db._run_write_transaction("alert_coverage", self._write)
        except Exception:
            logger.exception("Could not persist alert coverage receipts")

    def _write(self, session):
        ids = {key[0] for key in self.receipts}
        revisions = dict(session.query(AlertRuleRecord.id, AlertRuleRecord.updated_at).filter(
            AlertRuleRecord.id.in_(ids), AlertRuleRecord.enabled.is_(True),
        ).all())
        existing = {(row.rule_id, row.target): row for row in session.query(AlertCoverageRecord).filter(
            AlertCoverageRecord.rule_id.in_(ids),
        )}
        for (rule_id, target), (revision, now, unavailable) in self.receipts.items():
            if not revision or revisions.get(rule_id) != revision:
                continue
            row = existing.get((rule_id, target))
            if not row:
                row = AlertCoverageRecord(rule_id=rule_id, target=target)
                session.add(row)
            if row.revision != revision:
                row.revision, row.checked_at, row.windows = revision, now, "[]"
                row.interrupted_at = row.interruption = None
            elif now <= row.checked_at:
                continue

            market = calendar.get_market_for_stock(target)
            if not row.interrupted_at and now - row.checked_at >= self.interval * 2:
                row.interrupted_at = row.checked_at + self.interval
                row.interruption = "missed_check"
            row.checked_at = now
            if unavailable:
                instant = now.replace(tzinfo=timezone.utc)
                phase = calendar.infer_market_phase(market, instant)
                if phase in (calendar.MarketPhase.INTRADAY, calendar.MarketPhase.CLOSING_AUCTION,
                             calendar.MarketPhase.UNKNOWN):
                    if not row.interrupted_at:
                        row.interrupted_at, row.interruption = now, "no_sample"
                    continue
            if row.interrupted_at:
                history = json.loads(row.windows)
                history.extend(_windows(market, row.interrupted_at, now, row.interruption, self.interval))
                row.windows = json.dumps(history[-HISTORY_LIMIT:])
                row.interrupted_at = row.interruption = None


def recent_gaps(db, *, target=None):
    """Return only this workspace's active rule revisions, newest first."""
    with db.get_session() as session:
        rows = session.query(AlertCoverageRecord).join(
            AlertRuleRecord, AlertRuleRecord.id == AlertCoverageRecord.rule_id,
        ).filter(
            AlertRuleRecord.enabled.is_(True),
            AlertRuleRecord.updated_at == AlertCoverageRecord.revision,
            AlertCoverageRecord.windows != "[]",
        )
        if target:
            rows = rows.filter(AlertCoverageRecord.target == target)
        gaps = [
            dict(window, target=row.target, rule_id=row.rule_id)
            for row in rows for window in json.loads(row.windows)
        ]
    return sorted(gaps, key=lambda item: item["end"], reverse=True)[:HISTORY_LIMIT]
