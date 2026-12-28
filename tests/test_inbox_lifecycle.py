"""A revoked read-only grant must disappear from the administrator's device list."""
import asyncio

import pytest
from sqlalchemy import select

from api.v1.endpoints import auth as auth_api
from src import auth
from src.config import Config
from src.storage import InboxDeviceRecord
from tests.test_inbox_devices import BASE, _client, devices_app  # noqa: F401


@pytest.fixture(autouse=True)
def isolated_device_config(monkeypatch, tmp_path):
    # Reset config as well as the database manager between account changes.
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "device.sqlite"))
    monkeypatch.setattr(Config, "_instance", None)


@pytest.mark.parametrize("event", ["logout", "password", "email"])
def test_account_changes_retire_pending_and_paired_devices(devices_app, event):
    db, app = devices_app
    app.include_router(auth_api.router, prefix="/api/v1/auth")

    async def flow():
        async with _client(app) as owner, _client(app) as phone, _client(app) as fresh:
            owner.cookies.set(auth.COOKIE_NAME, auth.create_session())
            grant = (await owner.post(BASE, json={"name": "Phone"})).json()
            pending = (await owner.post(BASE, json={"name": "Tablet"})).json()
            redeem = BASE + "/redeem"
            result = await phone.post(redeem, headers={"Authorization": "Pair " + grant["code"]})
            assert result.status_code == 200
            assert len((await owner.get(BASE)).json()) == 2
            assert auth.replace_account_password("new-test-1234", "incorrect") is not None
            assert (await phone.get(BASE + "/inbox")).status_code == 200

            if event == "logout":
                assert (await owner.post("/api/v1/auth/logout")).status_code == 204
            elif event == "password":
                assert auth.replace_account_password("new-test-1234", "temp-1234") is None
            else:
                auth.update_account_email("changed@example.org", "temp-1234")

            assert (await phone.get(BASE + "/inbox")).status_code == 401
            assert (await phone.post(redeem, headers={"Authorization": "Pair " + pending["code"]})).status_code == 401
            fresh.cookies.set(auth.COOKIE_NAME, auth.create_session())
            assert (await fresh.get(BASE)).json() == []
            with db.get_session() as session:
                rows = session.scalars(select(InboxDeviceRecord)).all()
                assert len(rows) == 2
                assert all(row.revoked_at and not row.invite_digest and not row.token_digest for row in rows)
            replacement = (await fresh.post(BASE, json={"name": "Phone"})).json()
            assert (await phone.post(redeem, headers={"Authorization": "Pair " + replacement["code"]})).status_code == 200
            assert (await phone.get(BASE + "/inbox")).status_code == 200

    asyncio.run(flow())
