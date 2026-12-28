"""Exercise disposable alert and HTTPS device flows.

The Playwright parent supplies a fresh test password and fixture events via
stdin. No control endpoint or pairing credential is written to the logs.
Run the copy with --check for an in-process preflight without opening a port.
--crossing feeds only the rule created by the browser in its local database.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

EMAIL = "device-owner@example.org"
ADDRESS = "127.0.0.1"


def sandbox() -> Path:
    target = Path(os.environ.get("DSA_PERSONAL_E2E_ROOT", ""))
    root = target.resolve()
    if (not target.is_absolute() or root.parent != Path("/tmp").resolve()
            or not re.fullmatch(r"aistock-agent-e2e\.[\w-]+", root.name)):
        raise RuntimeError("Expected a disposable AIStock verification directory")
    project = root / "project"
    if (Path(__file__).resolve() != project / "scripts" / "personal_device_fixture.py"
            or (project / ".env").exists() or (project / ".env").is_symlink()):
        raise RuntimeError("Refusing to run outside an isolated project copy")
    index = project / "static" / "index.html"
    if index.resolve(strict=True) != index:
        raise RuntimeError("Expected an isolated production web build")
    deps = os.environ.get("DSA_E2E_DEPS")
    if deps:
        if not Path(deps).is_absolute() or Path(deps).resolve(strict=True) != root / "deps":
            raise RuntimeError("Unexpected Python dependency directory")
        sys.path.insert(0, str(root / "deps"))
    sys.path.insert(0, str(project))
    return root


def configure(state: Path) -> None:
    env = state / "empty.env"
    env.touch(mode=0o600)
    os.chdir(state)
    os.environ.clear()
    os.environ.update(
        HOME=str(state), PATH="/usr/bin:/bin:/usr/sbin:/sbin", TMPDIR=str(state),
        ENV_FILE=str(env), DATABASE_PATH=str(state / "device.sqlite"),
        LOG_DIR=str(state / "logs"), ADMIN_ACCESS_MODE="server", TRUST_X_FORWARDED_FOR="false",
        LITELLM_LOCAL_MODEL_COST_MAP="True", STOCK_INDEX_REMOTE_UPDATE_ENABLED="false",
        SCHEDULE_ENABLED="false", WEBUI_AUTO_BUILD="false", DSA_RUNTIME_SCHEDULER_SUPPRESS_START="true",
        AGENT_EVENT_MONITOR_ENABLED="false", STOCK_LIST="600519",
    )


def certificate(state: Path) -> tuple[str, str]:
    config = state / "openssl.cnf"
    config.write_text(
        "[req]\ndistinguished_name=subject\nprompt=no\nx509_extensions=ext\n"
        f"[subject]\nCN={ADDRESS}\n[ext]\nsubjectAltName=IP:{ADDRESS}\n"
    )
    cert, key = str(state / "cert.pem"), str(state / "key.pem")
    subprocess.run(
        ["openssl", "req", "-newkey", "rsa:2048", "-x509", "-nodes", "-days", "1",
         "-config", str(config), "-out", cert, "-keyout", key],
        check=True, timeout=20, stdin=subprocess.DEVNULL, capture_output=True,
    )
    # The private fixture's 077 umask already applies to new key files.
    if Path(key).stat().st_mode & 0o077:
        raise RuntimeError("Disposable key is not private")
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
    return cert, key


def emit(symbol: str) -> None:
    from src.storage import AlertMessageRecord, DatabaseManager

    now = datetime.now()
    with DatabaseManager.get_instance().session_scope() as session:
        session.add(AlertMessageRecord(
            trigger_id=1, rule_id=1, revision=now, target=symbol, content="PRIVATE COST 987.65",
            created_at=now, expires_at=now + timedelta(hours=1),
        ))


def create_fixture(root: Path, state: Path, password: str):
    from api.app import create_app
    from src import auth

    token = secrets.token_hex(24)
    (state / ".admin_setup_token").write_text(json.dumps({
        "expires": time.time() + 60, "digest": hashlib.sha256(token.encode()).hexdigest(),
    }))
    auth.register_account(EMAIL, password, password, "", token)
    app = create_app(static_dir=root / "project" / "static")
    emit("BEFORE")
    return app


class _VitePage(HTMLParser):
    """Collect the production entry point, preloaded chunks and styles."""

    def __init__(self):
        super().__init__()
        self.base: str | None = None
        self.assets: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        attributes = {name: value or "" for name, value in attrs}
        if tag == "base" and self.base is None:
            self.base = attributes.get("href")
        elif tag == "script" and attributes.get("type", "").lower() == "module" and "src" in attributes:
            self.assets.append(("module", attributes["src"]))
        elif tag == "link":
            for rel in attributes.get("rel", "").lower().split():
                if rel in {"modulepreload", "stylesheet"}:
                    self.assets.append((rel, attributes.get("href", "")))


def check_web_assets(client) -> None:
    """Check the actual HTTP responses, including fallback pages served as 200."""
    checked = set()
    for path in ("/device", "/settings?tab=system", "/portfolio", "/alerts"):
        page = client.get(path, follow_redirects=False)
        mime = page.headers.get("content-type", "").partition(";")[0].strip().lower()
        if page.status_code != 200 or mime != "text/html":
            raise RuntimeError(f"Invalid page {path}: HTTP {page.status_code}, {mime}")
        parser = _VitePage()
        parser.feed(page.text)
        parser.close()
        missing = {"module", "modulepreload", "stylesheet"} - {kind for kind, _ in parser.assets}
        if missing:
            raise RuntimeError(f"Missing Vite references on {path}: {', '.join(sorted(missing))}")

        base = page.url.join(parser.base or "")
        for kind, ref in parser.assets:
            url = base.join(ref)
            if (not ref.strip() or url.scheme != page.url.scheme or url.netloc != page.url.netloc
                    or url.userinfo or not url.path.startswith("/assets/")
                    or ".." in url.path.split("/") or "\\" in url.path):
                raise RuntimeError(f"Expected a same-origin /assets/ URL for {kind} on {path}")
            if (url, kind) in checked:
                continue
            asset = client.get(url, follow_redirects=False)
            mime = asset.headers.get("content-type", "").partition(";")[0].strip().lower()
            allowed = {"text/css"} if kind == "stylesheet" else {"text/javascript", "application/javascript"}
            body = asset.content.removeprefix(b"\xef\xbb\xbf").lstrip()
            if asset.status_code != 200 or mime not in allowed or not body or body.startswith(b"<"):
                raise RuntimeError(
                    f"Invalid {kind} {url.path} on {path}: HTTP {asset.status_code}, {mime}, "
                    f"{len(body)} bytes, HTML fallback={body.startswith(b'<')}"
                )
            checked.add((url, kind))


def check(app, password: str) -> None:
    from fastapi.testclient import TestClient
    from src.core.trading_calendar import MarketPhase, infer_market_phase

    if infer_market_phase("cn", datetime.fromisoformat(SAMPLE_TIME)) != MarketPhase.INTRADAY:
        raise RuntimeError("Cannot verify the exchange session used by the alert fixture")

    with TestClient(app, base_url="https://" + ADDRESS, client=(ADDRESS, 50000)) as client:
        response = client.post("/api/v1/auth/login", json={"email": EMAIL, "password": password})
        if response.status_code != 200 or client.get("/api/v1/auth/status").json().get("role") != "admin":
            raise RuntimeError("Temporary account setup failed")
        if client.get("/api/v1/devices").json() != []:
            raise RuntimeError("The test must start with no paired devices")
        check_web_assets(client)


SAMPLE_TIME = "2026-05-18T10:00:00+08:00"


def crossing(root: Path, rule_id: int) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    state = json.loads((root / "status.json").read_text())
    db = root / "project/data/e2e.sqlite"
    if (state.get("preflight") != "passed" or state.get("browser") != "running"
            or db.resolve(strict=True) != db or not db.is_file() or db.stat().st_nlink != 1):
        raise RuntimeError("Missing isolated browser database")
    os.chdir(root / "project")
    os.environ.clear()
    os.environ.update(
        HOME=str(root / "home"), TMPDIR=str(root / "tmp"), PATH="/usr/bin:/bin",
        ENV_FILE=str(root / "home/empty.env"), DATABASE_PATH=str(db), ADMIN_ACCESS_MODE="local",
        LITELLM_LOCAL_MODEL_COST_MAP="True", STOCK_INDEX_REMOTE_UPDATE_ENABLED="false",
    )
    from src.core import trading_calendar
    from src.services.alert_service import AlertService
    from src.services.alert_worker import AlertWorker

    service = AlertService()
    rules = service.list_rules(enabled=True)
    if rules["total"] != 1:
        raise RuntimeError("Expected exactly one enabled browser rule")
    rule = rules["items"][0]
    if (rule["id"] != rule_id or rule["target"] != "600519" or rule["alert_type"] != "price_cross"
            or not rule["notification_policy"].get("holding_account_id")):
        raise RuntimeError("Unexpected test rule")

    # Keep session inference, persistence and delivery decisions real. Only the
    # market clock and quote feed are controlled. This notifier has no send method.
    class InboxOnly:
        def get_channels_for_route(self, route):
            return []

    notifier = InboxOnly()
    config = SimpleNamespace(agent_event_monitor_enabled=True, agent_event_alert_rules_json="")
    quote = AsyncMock()
    now = trading_calendar.get_market_now
    frozen = datetime.fromisoformat(SAMPLE_TIME)
    with patch.object(trading_calendar, "get_market_now",
                      side_effect=lambda market, current_time=None: now(market, current_time or frozen)), \
            patch("src.agent.events.EventMonitor._get_realtime_quote", quote):
        for price, second, expected in ((134, 10, 0), (135, 11, 1), (135, 11, 0), (137, 12, 0)):
            quote.return_value = SimpleNamespace(
                price=price, provider_timestamp=f"2026-05-18T09:59:{second:02d}+08:00")
            stats = AlertWorker(service=service, notifier=notifier, config_provider=lambda: config).run_once()
            if (stats["failed"] or stats["evaluated"] != 1 or stats["triggered"] != expected
                    or stats["notification_attempts"]):
                raise RuntimeError(f"Unexpected crossing result at {second}: {stats}")


def serve(app, cert: str | None, key: str | None, output, market=None) -> None:
    import asyncio
    import uvicorn

    hold = threading.Event()
    release = threading.Event()
    targets = {
        "hold-notice": ("GET", "/api/v1/devices/inbox", b"notice=true"),
        "hold-inbox": ("GET", "/api/v1/devices/inbox", b""),
        "hold-redeem": ("POST", "/api/v1/devices/redeem", b""),
        "hold-signout": ("DELETE", "/api/v1/devices/inbox/session", b""),
    }
    target = None

    async def delayed_inbox(scope, receive, send):
        # Pause one real response *after* authorization. Do not replay a
        # credential in another HTTP client or substitute a fake response.
        if not (hold.is_set() and scope["type"] == "http"
                and (scope["method"], scope["path"], scope["query_string"]) == target
                and (b"x-aistock-fixture", b"hold") in scope["headers"]):
            return await app(scope, receive, send)
        # Claim once before yielding: another device may poll the same endpoint.
        hold.clear()

        async def delayed_send(message):
            if message["type"] == "http.response.start":
                print(f"held {message['status']}", file=output, flush=True)
                await asyncio.to_thread(release.wait, 10)
            await send(message)

        await app(scope, receive, delayed_send)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((ADDRESS, 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app if market is not None else delayed_inbox,
            host=ADDRESS, port=port, ssl_keyfile=key, ssl_certfile=cert, loop="asyncio",
            proxy_headers=False, access_log=False, log_level="error",
        ))

        def control() -> None:
            nonlocal target
            try:
                while not server.started and not server.should_exit:
                    time.sleep(0.05)
                if server.should_exit:
                    return
                print(port, file=output, flush=True)
                for line in sys.stdin:
                    if market is not None:
                        print(json.dumps(market(line.strip())), file=output, flush=True)
                        continue
                    if line.strip() in targets:
                        target = targets[line.strip()]
                        release.clear()
                        hold.set()
                        print("armed", file=output, flush=True)
                        continue
                    if line.strip() in {"release-notice", "release-inbox", "release-redeem", "release-signout"}:
                        release.set()
                        continue
                    if line.strip() != "emit":
                        break
                    emit("DEMO")
                    print("added", file=output, flush=True)
            finally:
                release.set()
                server.should_exit = True

        threading.Thread(target=control, daemon=True).start()
        server.run(sockets=[sock])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--serve", action="store_true")
    group.add_argument("--market", action="store_true")
    group.add_argument("--check", action="store_true")
    group.add_argument("--crossing", type=int, metavar="RULE_ID")
    args = parser.parse_args()
    root = sandbox()
    output = sys.stdout
    sys.stdout = sys.stderr
    os.umask(0o077)
    if args.crossing is not None:
        crossing(root, args.crossing)
        print("PRICE_CROSSING_OK", file=output)
        return
    if args.market:
        with tempfile.TemporaryDirectory(prefix="market-", dir=root) as work:
            try:
                configure(Path(work))
                os.environ["ADMIN_ACCESS_MODE"] = "local"
                from scripts.personal_market_fixture import market_fixture
                with market_fixture(root) as (app, controller):
                    serve(app, None, None, output, controller)
            finally:
                os.chdir(root)
        return
    password = secrets.token_hex(24) if args.check else sys.stdin.readline(64).strip()
    if not re.fullmatch("[a-f0-9]{48}", password):
        raise RuntimeError("Invalid disposable login")
    with tempfile.TemporaryDirectory(prefix="device-", dir=root) as work:
        try:
            state = Path(work)
            configure(state)
            cert, key = certificate(state)
            app = create_fixture(root, state, password)
            if args.check:
                check(app, password)
                print("DEVICE_TLS_FIXTURE_OK", file=output)
            else:
                serve(app, cert, key, output)
        finally:
            os.chdir(root)


if __name__ == "__main__":
    main()
