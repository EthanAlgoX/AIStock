"""Order price samples independently per rule revision and observation target."""

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from src.storage import AlertObservationRecord, AlertRuleRecord


def _skip(result, message):
    return dict(result, triggered=False, status="not_triggered", record_status="skipped",
                reason=message, message=message)


def current_rule(session, rule_id, revision):
    row = session.get(AlertRuleRecord, rule_id, with_for_update=True)
    return bool(row and row.enabled and row.updated_at == revision)


def holding_context(db, target, account):
    """Missing or deactivated accounts have no eligible holding."""
    from src.repositories.portfolio_repo import PortfolioRepository
    from src.services.portfolio_research_service import matching_context
    from src.services.portfolio_service import PortfolioService

    ledger = PortfolioRepository(db)
    try:
        return matching_context(PortfolioService(ledger), target, account, include_revision=True)
    except ValueError:
        if ledger.get_account(account) is not None:
            raise  # An active account with invalid ledger data is an evaluation error.
        return None


def current_position(session, policy, target, revision):
    """Recheck the same FIFO lots under the ledger writer lock, without fetching quotes."""
    account = (policy or {}).get("holding_account_id")
    if not account:
        return revision is None
    if not revision:
        return False
    # Borrow the signal/claim session for every ledger read. Opening a separate
    # connection here would lose the snapshot and can exhaust the connection pool.
    context = holding_context(SimpleNamespace(get_session=lambda: nullcontext(session)), target, account)
    return bool(context and context["_position_revision"] == revision)


def commit_observation(session, sample):
    """Compare the baseline inside the same write as a resulting signal."""
    key, revision, position, expected, at, price = sample
    row = session.get(AlertObservationRecord, key)
    if row is None:
        if expected is not None:
            return False
        row = AlertObservationRecord(rule_id=key[0], target=key[1])
        session.add(row)
    elif (row.revision, row.position_revision, row.observed_at, row.price) != expected:
        return False
    row.revision, row.position_revision, row.observed_at, row.price = revision, position, at, price
    return True


def prepare_observation(service, runtime, result, target, config):
    """Invalid samples break continuity. A stale/repeated sample never moves the cursor."""
    rid = service._runtime_rule_id(runtime.rule)
    with service.db.get_session() as session:
        rule = session.get(AlertRuleRecord, rid)
        if not rule or not rule.enabled or rule.updated_at != runtime.revision:
            return _skip(result, "Rule changed while collecting data")
        if (getattr(runtime.rule, "metadata", None) or {}).get("trigger_mode") != "cross":
            return result
        key = (rid, target)
        row = session.get(AlertObservationRecord, key)
        position = (result.get("holding_context") or {}).get("_position_revision")
        expected = (row.revision, row.position_revision, row.observed_at, row.price) if row else None
        same_rule = row is not None and row.revision == runtime.revision
        at = result.get("data_timestamp")
        value = result.get("observed_value")
        if result.get("record_status") in ("skipped", "failed", "degraded") or not isinstance(at, datetime) or value is None:
            if not same_rule:
                return result
            at, value = row.observed_at, None
        else:
            if at.tzinfo:
                at = at.astimezone(timezone.utc).replace(tzinfo=None)
            if same_rule and at <= row.observed_at:
                return _skip(result, "Duplicate or out-of-order sample")
            from src.services.runtime_scheduler import _agent_event_monitor_interval_seconds
            interval = _agent_event_monitor_interval_seconds(config)
            continuous = (same_rule and row.position_revision == position
                          and at - row.observed_at <= timedelta(seconds=2 * interval))
            result = service.evaluate_price_transition(result, runtime.rule, row.price if continuous else None)

    sample = key, runtime.revision, position, expected, at, value
    if result.get("record_status") == "triggered":
        return dict(result, _observation=sample)

    def save(session):
        return (current_rule(session, rid, runtime.revision)
                and (value is None or current_position(session, runtime.notification_policy, target, position))
                and commit_observation(session, sample))

    if not service.db._run_write_transaction("alert_baseline", save):
        return _skip(result, "Observation superseded")
    return result
