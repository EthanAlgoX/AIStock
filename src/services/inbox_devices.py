"""Single-use pairing and revocable, read-only alert summaries. No admin session."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import secrets
from uuid import uuid4

from sqlalchemy import func, select, update

from src import auth
from src.storage import AlertMessageRecord as Message, DatabaseManager, InboxDeviceRecord as Device

COOKIE = "__Secure-aistock-inbox"
COOKIE_PATH = "/api/v1/devices/inbox"
LIFETIME = timedelta(days=7)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _view(row, now):
    return {
        "id": row.id, "name": row.name, "include_symbol": row.include_symbol,
        "paired": row.paired_at is not None,
        "expires_at": row.expires_at.isoformat() + "Z",
        "active": row.revoked_at is None and row.expires_at > now,
    }


def issue(name, include_symbol):
    now = _now()
    invite = secrets.token_urlsafe(12)
    digest = auth.inbox_device_digest("invite", invite)
    if digest is None:
        raise RuntimeError("Device signing unavailable")
    with DatabaseManager.get_instance().session_scope() as session:
        row = Device(id=str(uuid4()), name=name, invite_digest=digest, created_at=now,
                     expires_at=now + timedelta(minutes=5), include_symbol=include_symbol)
        session.add(row)
        return {**_view(row, now), "code": invite}


def list_devices():
    now = _now()
    with DatabaseManager.get_instance().get_session() as session:
        query = select(Device).where(Device.revoked_at.is_(None), Device.expires_at > now)
        return [_view(row, now) for row in session.scalars(query.order_by(Device.created_at.desc()))]


def revoke(device_id):
    with DatabaseManager.get_instance().session_scope() as session:
        session.execute(update(Device).where(Device.id == device_id).values(
            revoked_at=_now(), invite_digest=None, token_digest=None,
        ))


def retire_before(changed_at):
    """Drop stale grants without revoking a new pairing made after rotation."""
    with DatabaseManager.get_instance().session_scope() as session:
        session.execute(update(Device).where(
            Device.created_at <= changed_at, Device.revoked_at.is_(None),
        ).values(revoked_at=changed_at, invite_digest=None, token_digest=None))


def _exchange(code):
    if not re.fullmatch(r"[A-Za-z0-9_-]{16}", code):
        return None
    invite = auth.inbox_device_digest("invite", code)
    token = secrets.token_urlsafe(32)
    digest = auth.inbox_device_digest("session", token)
    if not invite or not digest:
        return None
    now = _now()
    # One conditional UPDATE decides the winner even across server workers.
    watermark = select(func.coalesce(func.max(Message.id), 0)).scalar_subquery()
    with DatabaseManager.get_instance().session_scope() as session:
        applied = session.execute(update(Device).where(
            Device.invite_digest == invite, Device.paired_at.is_(None),
            Device.revoked_at.is_(None), Device.expires_at > now,
        ).values(invite_digest=None, token_digest=digest, paired_at=now,
                 first_message_id=watermark, expires_at=now + LIFETIME))
        return token if applied.rowcount == 1 else None


def authenticate_device(request):
    if auth.access_mode() != "server":
        return False
    if request.method == "POST":
        bucket = "device:" + auth.get_client_ip(request)
        if not auth.check_rate_limit(bucket):
            return False
        header = request.headers.get("authorization", "")
        token = _exchange(header[5:]) if header.startswith("Pair ") else None
        if not token:
            auth.record_login_failure(bucket)
            return False
        auth.clear_rate_limit(bucket)
        request.state.new_device_token = token
        return True
    token = request.cookies.get(COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return False
    digest = auth.inbox_device_digest("session", token)
    if not digest:
        return False
    with DatabaseManager.get_instance().get_session() as session:
        key = session.scalar(select(Device.id).where(
            Device.token_digest == digest, Device.revoked_at.is_(None), Device.expires_at > _now(),
        ))
    if not key:
        return False
    request.state.inbox_device = key
    return True


def summaries(key, before=None, after=None, *, notice=False):
    """Project only timestamps and opt-in instrument codes. Never load message content."""
    with DatabaseManager.get_instance().get_session() as session:
        device = session.scalar(select(Device).where(
            Device.id == key, Device.revoked_at.is_(None), Device.expires_at > _now(),
            Device.paired_at.is_not(None),
        ))
        if not device:
            return None
        # Background tabs receive only a relative cursor and deadlines. Never
        # select a symbol, creation time or message body, even for a symbol grant.
        columns = [Message.id, Message.expires_at]
        if not notice:
            columns.append(Message.created_at)
        if not notice and device.include_symbol:
            columns.append(Message.target)
        # Cursors are relative to this grant. Guessing another device's cursor
        # can never expose messages from before the current pairing.
        floor = device.first_message_id
        query = select(*columns).where(Message.id > floor)
        if before is not None:
            query = query.where(Message.id < floor + before)
        if after is not None:
            query = query.where(Message.id > floor + after).order_by(Message.id.asc())
        else:
            query = query.order_by(Message.id.desc())
        if notice:
            query = query.where(Message.expires_at > datetime.now())
        rows = session.execute(query.limit(1 if notice else 31)).all()
        # A revoke can commit while the page is being read. Check again before
        # returning data, without reusing the session's cached Device instance.
        if session.scalar(select(Device.id).where(
            Device.id == key, Device.revoked_at.is_(None), Device.expires_at > _now(),
        )) is None:
            return None
        if notice:
            return {
                "expires_at": device.expires_at.isoformat() + "Z",
                "cursor": rows[0].id - floor if rows else 0,
                "valid_until": rows[0].expires_at.astimezone().isoformat() if rows else None,
            }
        return {
            "expires_at": device.expires_at.isoformat() + "Z",
            "has_more": len(rows) > 30,
            "items": [{
                "cursor": row.id - floor,
                "created_at": row.created_at.astimezone().isoformat(),
                "expires_at": row.expires_at.astimezone().isoformat(),
                "symbol": row.target if device.include_symbol and re.fullmatch(
                    r"[A-Z0-9][A-Z0-9.-]{0,14}", row.target
                ) else None,
            } for row in rows[:30]],
        }
