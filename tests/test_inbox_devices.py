"""Separate, authenticated HTTPS clients exercise scoped inbox pairing."""
import asyncio
import hashlib
import json
import time
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from api.middlewares.auth import AuthMiddleware
from api.v1.endpoints import devices
from src import auth
from src.config import Config
from src.storage import AlertMessageRecord, DatabaseManager, InboxDeviceRecord


@pytest.fixture
def devices_app(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "_instance", None)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "device.sqlite"))
    monkeypatch.setenv("ADMIN_ACCESS_MODE", "server")
    monkeypatch.setenv("TRUST_X_FORWARDED_FOR", "false")
    monkeypatch.setattr(auth, "_rate_limit", {})
    monkeypatch.setattr(auth, "_session_secret", None)
    monkeypatch.setattr(auth, "_password_hash_salt", None)
    monkeypatch.setattr(auth, "_password_hash_stored", None)
    monkeypatch.setattr(auth, "_auth_enabled", None)
    DatabaseManager.reset_instance()
    (tmp_path / ".admin_setup_token").write_text(json.dumps({
        "expires": time.time() + 60, "digest": hashlib.sha256(b"setup").hexdigest(),
    }))
    auth.register_account("owner@example.org", "temp-1234", "temp-1234", "", "setup")
    db = DatabaseManager.get_instance()
    app = FastAPI()
    app.include_router(devices.router, prefix="/api/v1/devices")
    app.add_middleware(AuthMiddleware)

    @app.get("/api/v1/test-protected")
    def protected():
        return {"protected": True}

    try:
        yield db, app
    finally:
        DatabaseManager.reset_instance()


def _client(app, scheme="https"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=scheme + "://example.org")


def _insert(db, symbol):
    now = datetime.now()
    with db.session_scope() as session:
        session.add(AlertMessageRecord(
            trigger_id=1, rule_id=1, revision=now, target=symbol, content="PRIVATE COST 123.45",
            created_at=now, expires_at=now + timedelta(hours=1),
        ))


BASE = "/api/v1/devices"


def test_device_single_redemption_grant_and_revocation(devices_app):
    db, app = devices_app
    _insert(db, "OLD")

    async def flow():
        async with _client(app) as owner, _client(app) as a, _client(app) as b, _client(app, "http") as http:
            owner.cookies.set(auth.COOKIE_NAME, auth.create_session())
            assert (await a.get(BASE)).status_code == 401
            assert (await a.get(BASE + "/inbox")).status_code == 401
            first = await owner.post(BASE, json={"name": "Phone", "include_symbol": True})
            assert first.status_code == 200 and "no-store" in first.headers["cache-control"]
            invite = first.json()
            assert invite["code"] not in (await owner.get(BASE)).text
            headers = {"Authorization": "Pair " + invite["code"]}
            url = BASE + "/redeem"
            assert (await http.post(url, headers=headers)).status_code == 403
            assert (await owner.post(url, headers=headers)).status_code == 403
            assert (await a.post(url, headers={**headers, "Sec-Fetch-Site": "cross-site"})).status_code == 403
            answers = await asyncio.gather(a.post(url, headers=headers), b.post(url, headers=headers))
            assert sorted(r.status_code for r in answers) == [200, 401]
            winner = next(i for i, r in enumerate(answers) if r.status_code == 200)
            mobile = (a, b)[winner]
            cookie = answers[winner].headers["set-cookie"].lower()
            for attr in ("httponly", "secure", "samesite=strict", "path=/api/v1/devices/inbox"):
                assert attr in cookie
            assert (await mobile.get(BASE + "/inbox")).json()["items"] == []
            _insert(db, "TEST")
            inbox = await mobile.get(BASE + "/inbox")
            assert inbox.status_code == 200 and inbox.json()["items"][0]["symbol"] == "TEST"
            assert "PRIVATE" not in inbox.text and "OLD" not in inbox.text
            assert (await mobile.post(BASE, json={"name": "nested"})).status_code == 401
            assert (await mobile.get("/api/v1/test-protected")).status_code == 401
            assert (await mobile.delete(BASE + "/" + invite["id"])).status_code == 401
            assert (await owner.delete(BASE + "/" + invite["id"])).status_code == 200
            assert (await mobile.get(BASE + "/inbox")).status_code == 401
            assert (await b.post(url, headers=headers)).status_code == 401
    asyncio.run(flow())


def test_device_expiry_password_change_and_local_mode(devices_app, monkeypatch):
    db, app = devices_app

    async def flow():
        async with _client(app) as owner, _client(app) as mobile:
            owner.cookies.set(auth.COOKIE_NAME, auth.create_session())

            async def issue():
                invite = (await owner.post(BASE, json={"name": "Phone"})).json()
                return {"Authorization": "Pair " + invite["code"]}

            expired = await issue()
            with db.session_scope() as session:
                session.execute(update(InboxDeviceRecord).values(expires_at=datetime(2000, 1, 1)))
            assert (await mobile.post(BASE + "/redeem", headers=expired)).status_code == 401
            assert (await mobile.post(BASE + "/redeem", headers=await issue())).status_code == 200
            _insert(db, "SECRET")
            inbox = await mobile.get(BASE + "/inbox")
            assert inbox.status_code == 200 and "SECRET" not in inbox.text and "PRIVATE" not in inbox.text
            pending = await issue()
            assert auth.replace_account_password("new-test-1234", "temp-1234") is None
            assert (await mobile.get(BASE + "/inbox")).status_code == 401
            assert (await mobile.post(BASE + "/redeem", headers=pending)).status_code == 401
            monkeypatch.setenv("ADMIN_ACCESS_MODE", "local")
            mobile.base_url = "https://127.0.0.1"
            assert (await mobile.get(BASE + "/inbox")).status_code == 403
            assert (await mobile.post(BASE, json={"name": "test"})).status_code == 403
    asyncio.run(flow())


def test_device_cursor_cannot_read_pre_pairing_and_pages_without_gaps(devices_app):
    db, app = devices_app
    _insert(db, "PREVIOUS")

    async def flow():
        async with _client(app) as owner, _client(app) as phone:
            owner.cookies.set(auth.COOKIE_NAME, auth.create_session())
            invite = (await owner.post(BASE, json={"name": "Phone", "include_symbol": True})).json()
            assert (await phone.post(BASE + "/redeem", headers={"Authorization": "Pair " + invite["code"]})).status_code == 200
            for i in range(34):
                _insert(db, f"TEST{i}")
            url = BASE + "/inbox"
            newest = (await phone.get(url)).json()
            assert newest["has_more"] and len(newest["items"]) == 30
            _insert(db, "LATE")
            previous = (await phone.get(url, params={"before": newest["items"][-1]["cursor"]})).json()
            assert not previous["has_more"]
            assert [item["cursor"] for item in newest["items"] + previous["items"]] == list(range(34, 0, -1))
            assert not (await phone.get(url, params={"before": 1})).json()["items"]
            since = (await phone.get(url, params={"after": 34})).json()["items"]
            assert [item["symbol"] for item in since] == ["LATE"]
            assert (await phone.get(url, params={"after": 0, "before": 2})).status_code == 422
            assert (await phone.get(url, params={"after": -99})).status_code == 422
    asyncio.run(flow())


def test_background_notice_only_returns_a_current_cursor_for_an_active_device(devices_app):
    db, app = devices_app
    _insert(db, "BEFORE")
    url = BASE + "/inbox?notice=true"

    async def flow():
        async with _client(app) as owner, _client(app) as phone:
            owner.cookies.set(auth.COOKIE_NAME, auth.create_session())
            assert (await owner.get(url)).status_code == 403
            assert (await phone.get(url)).status_code == 401
            invite = (await owner.post(BASE, json={"name": "A", "include_symbol": True})).json()
            headers = {"Authorization": "Pair " + invite["code"]}
            assert (await phone.post(BASE + "/redeem", headers=headers)).status_code == 200
            assert (await phone.get(url + "&after=0")).status_code == 422
            assert (await phone.get(url + "&before=1")).status_code == 422
            expiry = (await phone.get(BASE + "/inbox")).json()["expires_at"]
            empty = {"expires_at": expiry, "cursor": 0, "valid_until": None}
            assert (await phone.get(url)).json() == empty
            _insert(db, "SYMBOL")
            _insert(db, "EXPIRED")
            with db.session_scope() as session:
                session.execute(update(AlertMessageRecord).where(
                    AlertMessageRecord.target == "EXPIRED").values(expires_at=datetime(2000, 1, 1)))
            page = (await phone.get(BASE + "/inbox")).json()
            assert page["items"][1]["symbol"] == "SYMBOL"
            response = await phone.get(url)
            assert "no-store" in response.headers["cache-control"]
            assert response.json() == {"expires_at": expiry, "cursor": 1,
                                       "valid_until": page["items"][1]["expires_at"]}
            with db.session_scope() as session:
                session.execute(update(AlertMessageRecord).values(expires_at=datetime(2000, 1, 1)))
            assert (await phone.get(url)).json() == empty
            with db.session_scope() as session:
                session.execute(update(InboxDeviceRecord).values(expires_at=datetime(2000, 1, 1)))
            assert (await phone.get(url)).status_code == 401
    asyncio.run(flow())


def test_device_can_revoke_only_its_own_grant_and_clears_scoped_cookie(devices_app):
    db, app = devices_app
    url = BASE + "/inbox/session"

    async def flow():
        async with _client(app) as owner, _client(app) as a, _client(app) as b, _client(app, "http") as http:
            owner.cookies.set(auth.COOKIE_NAME, auth.create_session())
            assert (await http.delete(url)).status_code == 403
            assert (await owner.delete(url)).status_code == 403
            assert (await a.delete(url)).status_code == 401
            for phone, name in ((a, "A"), (b, "B")):
                invite = (await owner.post(BASE, json={"name": name})).json()
                headers = {"Authorization": "Pair " + invite["code"]}
                assert (await phone.post(BASE + "/redeem", headers=headers)).status_code == 200

            assert (await a.delete(url, headers={"Origin": "https://elsewhere.invalid"})).status_code == 403
            assert (await a.get(BASE + "/inbox")).status_code == 200
            assert (await a.delete(BASE + "/" + invite["id"])).status_code == 401
            previous = httpx.Cookies(a.cookies)
            result = await a.delete(url, params={"device_id": invite["id"]})
            assert result.status_code == 200 and result.json() == {"revoked": True}
            assert "no-store" in result.headers["cache-control"]
            cookie = result.headers["set-cookie"].lower()
            assert all(flag in cookie for flag in ("max-age=0", "path=/api/v1/devices/inbox",
                                                    "secure", "httponly", "samesite=strict"))
            assert not list(a.cookies)
            a.cookies = previous
            assert (await a.get(BASE + "/inbox")).status_code == 401
            assert (await a.delete(url)).status_code == 401
            assert (await b.get(BASE + "/inbox")).status_code == 200
            assert [row["name"] for row in (await owner.get(BASE)).json()] == ["B"]
            with db.get_session() as session:
                row = session.query(InboxDeviceRecord).filter_by(name="A").one()
                assert row.revoked_at and not row.token_digest and not row.invite_digest
    asyncio.run(flow())


@pytest.mark.parametrize("suffix", ["", "?notice=true"])
def test_revocation_between_authentication_and_read_is_not_an_admin_error(devices_app, monkeypatch, suffix):
    from src.services import inbox_devices
    db, app = devices_app
    original = inbox_devices.summaries

    def revoke_before_read(key, **kwargs):
        inbox_devices.revoke(key)
        return original(key, **kwargs)

    monkeypatch.setattr(inbox_devices, "summaries", revoke_before_read)

    async def flow():
        async with _client(app) as owner, _client(app) as phone:
            owner.cookies.set(auth.COOKIE_NAME, auth.create_session())
            invite = (await owner.post(BASE, json={"name": "A", "include_symbol": True})).json()
            headers = {"Authorization": "Pair " + invite["code"]}
            assert (await phone.post(BASE + "/redeem", headers=headers)).status_code == 200
            _insert(db, "PRIVATE")
            response = await phone.get(BASE + "/inbox" + suffix)
            assert response.status_code == 401 and "PRIVATE" not in response.text
            assert "no-store" in response.headers["cache-control"]
    asyncio.run(flow())
