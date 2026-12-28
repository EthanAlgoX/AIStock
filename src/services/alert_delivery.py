"""Durable inbox and channel-specific dispatch for monitored rules.

The quote transaction inserts the message and its delivery intents. A worker
commits "sending" before network I/O. Lost acknowledgments are never retried
without explicit confirmation. Legacy environment-only rules remain stateless.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select, update

from src.notification import ChannelAttemptResult, NotificationChannel, NotificationDispatchResult, NotificationService
from src.notification_targets import channel_binding, custom_bindings
from src.services.alert_observation import current_position, current_rule
from src.storage import (
    AlertCooldownRecord as Cooldown,
    AlertDeliveryRecord as Delivery,
    AlertMessageRecord as Message,
    AlertRuleRecord as Rule,
    AlertTriggerRecord as Trigger,
)

log = logging.getLogger(__name__)
SEND_TIMEOUT = timedelta(minutes=10)


def destinations(notifier, requested):
    if not callable(getattr(type(notifier), "get_channels_for_route", None)):
        # A single, externally managed adapter with its own routing.
        return {"__adapter__": ""}
    routes = {}
    config = getattr(notifier, "_config", None)
    for ch in notifier.get_channels_for_route("alert"):
        if requested is not None and ch.value not in requested:
            continue
        if ch == NotificationChannel.CUSTOM and isinstance(notifier, NotificationService):
            routes.update(custom_bindings(config))
        else:
            routes[ch.value] = channel_binding(config, ch.value)
    return routes


def enqueue(session, runtime, trigger, content, routes, position_revision, now, cooldown):
    """Inside the serialised signal transaction. No network access here."""
    rid, target = trigger.rule_id, trigger.target
    if cooldown > 0 and session.scalar(select(Cooldown.id).where(
        Cooldown.rule_id == rid, Cooldown.target == target, Cooldown.severity == runtime.severity,
        Cooldown.state == "active", Cooldown.cooldown_until > now,
    ).limit(1)):
        return None
    # With no external destinations the inbox itself is the only delivery.
    # Apply its own cooldown without claiming that a network send succeeded.
    if not routes and cooldown > 0 and session.scalar(select(Message.id).where(
        Message.rule_id == rid, Message.target == target, Message.revision == runtime.revision,
        Message.position_revision == position_revision,
        Message.created_at > now - timedelta(seconds=cooldown),
        ~select(Delivery.id).where(Delivery.message_id == Message.id).exists(),
    ).limit(1)):
        return None
    # A legacy aggregate "custom" receipt could cover any of today's
    # individual webhooks. Slot numbers are not stable across route edits.
    channels = [name for name in routes if name != "__adapter__"]
    overlaps = Delivery.channel.in_(channels)
    if any(name.partition(":")[0] == "custom" for name in channels):
        overlaps = or_(overlaps, Delivery.channel == "custom", Delivery.channel.like("custom:%"))
    # A previous attempt may still be in flight, including after a process crash.
    if session.scalar(select(Delivery.id).join(Message).where(
        Message.rule_id == rid, Message.target == target, Message.revision == runtime.revision,
        or_(and_(Delivery.state.in_(("queued", "sending")), Message.expires_at > now),
            and_(Delivery.state == "unknown", or_(
                Message.trigger_id == trigger.id,
                # During the configured interval a fresh quote on the same
                # side of the threshold must not blindly retry an uncertain send.
                and_(overlaps,
                     Message.position_revision == position_revision,
                     Message.created_at > now - timedelta(seconds=cooldown)),
            ))),
    ).limit(1)):
        return None
    message = Message(trigger_id=trigger.id, rule_id=rid, target=target, revision=runtime.revision,
                      created_at=now, content=content, position_revision=position_revision,
                      expires_at=now + timedelta(minutes=15))
    session.add(message)
    session.flush()
    for channel, binding in routes.items():
        session.add(Delivery(message_id=message.id, channel=channel, binding=binding,
                             state="queued", updated_at=now))
    return message.id


def _current_policy(session, message):
    if not current_rule(session, message.rule_id, message.revision):
        return None
    rule = session.get(Rule, message.rule_id)
    try:
        policy = json.loads(rule.notification_policy or "{}")
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(policy, dict) or not current_position(session, policy, message.target, message.position_revision):
        return None
    return policy


def _live_binding_matches(notifier, channel, binding):
    """A settings reload can replace the config while the previous recipient replies."""
    try:
        config = notifier._config_provider()
        return config is not None and channel_binding(config, channel.partition(":")[0]) == binding
    except Exception:
        log.warning("Unable to recheck alert destination")
        return False


def _claim(worker, message_id, delivery_id, notifier):
    def claim(session):
        item = session.get(Delivery, delivery_id, with_for_update=True)
        if not item or item.message_id != message_id or item.state != "queued":
            return None
        message = session.get(Message, message_id)
        now = worker._now_datetime()
        item.updated_at = now
        if now >= message.expires_at:
            item.state, item.error = "skipped", "expired"
            return None
        policy = _current_policy(session, message)
        if policy is None:
            item.state, item.error = "skipped", "rule_or_holding_changed"
            return None
        channels = policy.get("channels")
        if (destinations(notifier, channels).get(item.channel) != item.binding
                or (isinstance(notifier, NotificationService)
                    and not _live_binding_matches(notifier, item.channel, item.binding))):
            item.state, item.error = "skipped", "channel_changed"
            return None
        item.state, item.error = "sending", None
        item.attempts += 1
        return item.channel, item.attempts, message.content, message.trigger_id, channels, item.binding

    return worker.service.db._run_write_transaction("claim_alert_delivery", claim)


def _send(notifier, channel, content, selected, delivery_id, attempt, binding):
    kwargs = {}
    if channel == "__adapter__":
        if selected is not None:
            kwargs["channels"] = [NotificationChannel(c) for c in selected]
    else:
        route = NotificationChannel(channel.partition(":")[0])
        kwargs.update(channels=[route], dedup_key=f"alert:{delivery_id}:{attempt}")
        if isinstance(notifier, NotificationService):
            kwargs["durable_delivery"] = True
            if route == NotificationChannel.CUSTOM:
                kwargs["custom_targets"] = {channel: binding}
            else:
                # Match the custom webhook guard at transport time as well.
                # Rendering and noise checks can outlast a settings change.
                kwargs["authorize_target"] = lambda: _live_binding_matches(notifier, channel, binding)
            # Each destination is dispatched separately. With the default
            # route-wide key the first success would mute every sibling.
            kwargs["cooldown_key"] = f"alert:{channel}"
    return notifier.send_with_results(content, route_type="alert", **kwargs)


def _accept_cooldown(session, worker, message_id, delivery_id, now):
    """Receipt and cooldown share a commit, including after recovery or manual retry."""
    from types import SimpleNamespace
    message = session.get(Message, message_id)
    if not current_rule(session, message.rule_id, message.revision):
        return
    # Only the first acceptance starts the clock. Recovering a sibling
    # channel many minutes later must not postpone the next rule alert.
    if session.scalar(select(Delivery.id).where(
        Delivery.message_id == message_id, Delivery.id != delivery_id, Delivery.state == "accepted",
    ).limit(1)) is not None:
        return
    rule = session.get(Rule, message.rule_id)
    policy = worker.service._load_json(rule.cooldown_policy, default=None)
    seconds = worker._cooldown_seconds(SimpleNamespace(cooldown_policy=policy))
    if seconds <= 0:
        return
    row = session.scalar(select(Cooldown).where(
        Cooldown.rule_id == rule.id, Cooldown.target == message.target, Cooldown.severity == rule.severity,
    ).with_for_update())
    if row is None:
        row = Cooldown(rule_id=rule.id, target=message.target, severity=rule.severity)
        session.add(row)
    elif row.last_triggered_at and row.last_triggered_at > now:
        return
    trigger = session.get(Trigger, message.trigger_id)
    row.rule_key = f"db:{rule.id}:{message.target}"
    row.reason = worker.service._sanitize_text(trigger.reason if trigger else "")
    row.last_triggered_at = row.updated_at = now
    row.cooldown_until, row.state = now + timedelta(seconds=seconds), "active"


def deliver(worker, message_id, notifier):
    db = worker.service.db
    sent = False
    count = 0
    with db.get_session() as session:
        ids = session.scalars(select(Delivery.id).where(Delivery.message_id == message_id,
                                                        Delivery.state == "queued").order_by(Delivery.id)).all()
    for did in ids:
        claimed = _claim(worker, message_id, did, notifier)
        if not claimed:
            continue
        channel, attempt, content, tid, selected, binding = claimed
        try:
            dispatch = _send(notifier, channel, content, selected, did, attempt, binding)
            accepted = worker._dispatch_has_real_channel_success(dispatch)
            actual = next((it for it in dispatch.channel_results if it.channel == channel), None)
            if channel != "__adapter__":
                accepted = bool(dispatch.dispatched and actual and actual.success)
            error = None if accepted else (getattr(actual, "error_code", None) or dispatch.status)
            if dispatch.dispatched and channel != "__adapter__" and actual is None:
                error = "receipt_missing"
                # The attempt history otherwise synthesizes success from an
                # aggregate result that never acknowledged this destination.
                dispatch = NotificationDispatchResult(
                    True, False, error, [ChannelAttemptResult(channel, False, error)],
                )
            state = "accepted" if accepted else "failed"
            if error in {"channel_changed", "authorization_changed"}:
                state, error = "skipped", "channel_changed"
            # Static senders can swallow a timeout and return False. Neither
            # that nor an escaped exception is a definite refusal by the peer.
            if not accepted and (
                dispatch.status in {"exception", "timeout"}
                or str(error).lower() in {"exception", "timeout", "read_timeout", "connection_lost", "receipt_missing"}
                or (isinstance(notifier, NotificationService) and actual and actual.receipt_unknown)
            ):
                state = "unknown"
        except Exception:
            log.warning("No receipt for delivery %s", did)
            accepted, state, error = False, "unknown", "receipt_missing"
            dispatch = NotificationDispatchResult(False, False, "exception", message="Missing delivery receipt")
        with db.session_scope() as session:
            changed = session.execute(update(Delivery).where(
                Delivery.id == did, Delivery.state.in_(("sending", "unknown")), Delivery.attempts == attempt,
            ).values(state=state, updated_at=worker._now_datetime(), error=(str(error)[:64] if error else None)))
            if not changed.rowcount:
                continue
            if accepted:
                _accept_cooldown(session, worker, message_id, did, worker._now_datetime())
        count += worker._record_notification_attempts_safely(tid, dispatch)
        sent |= accepted
    return sent, count


def recover(worker):
    """Resume only work known to be unsent. Interrupted sending requires review."""
    db, now = worker.service.db, worker._now_datetime()
    with db.session_scope() as session:
        session.execute(update(Delivery).where(
            Delivery.state == "sending", Delivery.updated_at <= now - SEND_TIMEOUT,
        ).values(state="unknown", error="receipt_missing", updated_at=now))
        ids = session.scalars(select(Delivery.message_id).where(Delivery.state == "queued")
                              .distinct().order_by(Delivery.message_id).limit(50)).all()
    for mid in ids:
        try:
            deliver(worker, mid, worker.notifier or NotificationService())
        except Exception:
            log.exception("Cannot resume inbox message %s", mid)


def inbox(db, before=None, limit=30):
    with db.get_session() as session:
        query = select(Message).order_by(Message.id.desc()).limit(limit)
        if before:
            query = query.where(Message.id < before)
        rows = session.scalars(query).all()
        # Expiry is evaluated on the same host as the retry transaction.
        # A phone can be in a different time zone or have a skewed clock.
        now = datetime.now()
        by_message = {row.id: [] for row in rows}
        expired = {row.id for row in rows if row.expires_at <= now}
        if rows:
            items = session.scalars(select(Delivery).where(Delivery.message_id.in_(list(by_message)))
                                    .order_by(Delivery.id))
            for item in items:
                # A paused worker may not run _claim for hours. Show its expiry
                # decision now without mutating the queue or any in-flight receipt.
                timed_out = item.state == "queued" and item.message_id in expired
                by_message[item.message_id].append(dict(
                    id=item.id, channel=item.channel, state="skipped" if timed_out else item.state,
                    attempts=item.attempts, error="expired" if timed_out else item.error,
                ))
        return {"items": [dict(id=row.id, target=row.target, triggerId=row.trigger_id,
                               createdAt=row.created_at.isoformat(), expiresAt=row.expires_at.isoformat(),
                               expired=row.id in expired, read=row.read_at is not None,
                               content=row.content, deliveries=by_message[row.id])
                          for row in rows]}


def mark_read(db, message_id):
    with db.session_scope() as session:
        row = session.get(Message, message_id)
        if row is None:
            return False
        if not row.read_at:
            row.read_at = datetime.now()
        return True


def requeue(db, delivery_id, expected_attempt, confirm_unknown):
    """A second click on an old receipt must never start a fresh send."""
    def schedule(session):
        row = session.get(Delivery, delivery_id, with_for_update=True)
        allowed = {"failed", "unknown"} if confirm_unknown else {"failed"}
        if not row or row.state not in allowed or row.attempts != expected_attempt:
            return False
        message = session.get(Message, row.message_id)
        now = datetime.now()
        if message.expires_at <= now or _current_policy(session, message) is None:
            return False
        row.state, row.updated_at, row.error = "queued", now, None
        return True

    return db._run_write_transaction("retry_alert_delivery", schedule)
