"""Market inputs for the disposable Chrome test. No test endpoints in the app."""

from contextlib import contextmanager
from copy import copy
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4


class ClaudeTranscript:
    """Simulated wire peer only. The app must validate usage and bind the receipt itself."""

    def __init__(self, events, cancel, *, extra, answer, usage_fault=None):
        self.events, self.cancel, self.extra, self.answer = events, cancel, extra, answer
        self.usage_fault = usage_fault
        self.session = str(uuid4())
        self.pending = []
        self.actions = []

    def check(self):
        if self.cancel.is_set():
            raise AssertionError("Unexpected cancellation in wire fixture")

    def read(self):
        self.check()
        return self.pending.pop(0)

    def require_idle(self):
        self.check()
        if self.pending:
            raise AssertionError("Unexpected pending frame before the excerpt")

    def _turn(self, frame, *events):
        # Match the installed CLI's stream when the caller supplies a message ID.
        mid = frame["uuid"]
        if not mid or mid == getattr(self, "previous_id", None):
            raise AssertionError("Reused Claude input UUID")
        self.previous_id = mid
        lifecycle = {"type": "command_lifecycle", "command_uuid": mid, "session_id": self.session}
        events[-1].update(user_message_uuid=mid, user_message_uuids=[mid], permission_denials=[])
        self.pending.extend([{**lifecycle, "state": "queued"}, {**lifecycle, "state": "started"},
                             *events, {**lifecycle, "state": "completed"}])

    def send(self, frame):
        self.check()
        if self.pending:
            raise AssertionError("Sent data before consuming the previous response")
        sid = self.session
        if not self.actions:
            if frame["type"] != "control_request" or frame["request"]["subtype"] != "initialize":
                raise AssertionError("A user frame was sent before initialize")
            self.pending.append({"type": "control_response", "response": {
                "request_id": frame["request_id"], "subtype": "success", "response": {
                    "commands": [{"name": "usage"}],
                    "account": {"tokenSource": "claude.ai", "apiKeySource": "none",
                                "apiProvider": "firstParty", "subscriptionType": "Pro"},
                },
            }})
            action = "initialize"
        elif self.actions == ["initialize"]:
            if frame["type"] != "user" or frame["message"]["content"] != "/usage":
                raise AssertionError("Expected a usage report request")
            session = {"total_cost_usd": 0, "model_usage": {}, "total_duration_ms": 45,
                       "total_api_duration_ms": 0, "total_lines_added": 0, "total_lines_removed": 0}
            window = {"kind": "session", "group": "session", "percent": 24, "is_active": False,
                      "severity": "normal", "resets_at": None}
            if self.usage_fault == "usage-expired":
                window["resets_at"] = "2000-01-01T00:00:00Z"
            elif self.usage_fault == "usage-conflict":
                session["model_usage"] = {"claude-sonnet-0-0": {"inputTokens": 1}}
            # A full Fable-specific window must not block a synthetic Sonnet session.
            fable = {"kind": "weekly_scoped", "percent": 100, "resets_at": None,
                     "scope": {"model": {"display_name": "Fable 5"}}}
            self._turn(frame,
                {"type": "system", "subtype": "init", "session_id": sid, "tools": [], "mcp_servers": [],
                 "model": "claude-sonnet-0-0", "permissionMode": "dontAsk", "apiKeySource": "none"},
                {"type": "rate_limit_event", "session_id": sid, "rate_limit_info": {
                    "status": "allowed_warning", "overageEnabled": self.extra,
                }},
                {"type": "assistant", "session_id": sid, "usage_report": {"session": session, "rate_limits": {
                    "extra_usage": {"is_enabled": False}, "limits": [window, fable],
                }}},
                {"type": "result", "session_id": sid, "subtype": "success", "is_error": False,
                 "modelUsage": {}, "total_cost_usd": 0, "local_command": "usage", "num_turns": 0},
            )
            action = self.usage_fault or ("usage-denied" if self.extra else "usage")
        else:
            payload = json.loads(frame["message"]["content"])
            if (self.extra or self.actions != ["initialize", "usage"] or frame["type"] != "user"
                    or set(payload) != {"instructions", "excerpt"} or payload["excerpt"] != self.answer
                    or "反例" not in payload["instructions"] or "模拟跨厂商复核" in str(payload)
                    or "禁止传入主模型的历史样本" in str(payload)):
                raise AssertionError("Unexpected excerpt or credentials")
            opinion = "合成反例意见，仅供演示。"
            self._turn(frame,
                {"type": "assistant", "session_id": sid, "message": {
                    "role": "assistant", "model": "claude-sonnet-0-0", "content": [{"type": "text", "text": opinion}],
                }},
                {"type": "result", "session_id": sid, "subtype": "success", "is_error": False, "num_turns": 1,
                 "modelUsage": {"claude-sonnet-0-0": {"inputTokens": 28, "outputTokens": 12}}, "result": opinion},
            )
            action = "excerpt"
        self.actions.append(action)
        self.events.append(action)


@contextmanager
def receivers(root):
    """Use real HTTP senders on loopback. Allow a single controlled failure for each scenario."""
    from src.config import get_config
    from src.notification import NotificationService

    receipts = []
    reject_next = {"/custom"}
    alert_configs = {}
    daily_ack = Event()
    journal = root / "webhook-receipts.ndjson"

    class Unconfigured(BaseHTTPRequestHandler):
        """A second local origin. Even a GET here would indicate a followed redirect."""
        def log_message(self, *args):
            pass

        def do_GET(self):
            receipts.append("unconfigured-" + self.command)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"code":0,"errcode":0}')

        do_POST = do_GET

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if (self.path not in {"/feishu", "/custom", "/daily", "/daily-alt", "/first", "/second",
                                  "/missing-ack", "/redirect", "/daily-redirect", "/daily-lost",
                                  "/wechat-redirect", "/dingtalk-redirect", "/daily-wechat", "/daily-dingtalk",
                                  "/alert-revoke", "/alert-replace", "/alert-old", "/alert-new",
                                  "/ntfy-redirect", "/gotify-redirect/message",
                                  "/discord-lost", "/telegram-lost", "/daily-discord-lost", "/daily-telegram-lost",
                                  "/daily-feishu-lost", "/daily-partial-ok", "/daily-partial-lost",
                                  "/daily-rotate", "/daily-revoked", "/daily-new",
                                  "/daily-hold", "/daily-cancelled"}
                    or (not self.path.startswith("/daily") and b"600519" not in body)
                    or self.headers.get("Authorization") or self.headers.get("Cookie")):
                self.send_error(400)
                return
            reject = self.path in reject_next
            reject_next.discard(self.path)
            lost = (self.path == "/missing-ack" or self.path.endswith("-lost")) and self.path not in receipts
            redirects = {"/redirect": 307, "/daily-redirect": 308, "/wechat-redirect": 307, "/dingtalk-redirect": 308}
            if self.path not in receipts:
                # A sign-in redirect must not count as a publish. Only a
                # subsequent explicit re-send gets a direct 200 response.
                redirects.update({"/ntfy-redirect": 302, "/gotify-redirect/message": 307})
            status = redirects.get(self.path, 503 if reject else 200)
            receipts.append(self.path)
            if self.path != "/feishu":
                if self.headers.get_content_type() != "application/json":
                    self.send_error(415)
                    return
                # Persist the received envelope before ACK. The negative case is
                # an audit entry only, never an accepted delivery.
                entry = {"path": self.path, "status": None if lost else status, "payload": json.loads(body)}
                with journal.open("a") as sink:
                    print(json.dumps(entry, ensure_ascii=False), file=sink, flush=True)
                    os.fsync(sink.fileno())
            if lost:
                # The peer stored the complete message but sent no HTTP response.
                self.close_connection = True
                return
            if self.path == "/daily-hold" and not daily_ack.wait(20):
                # The browser must change the plan before the first ACK.
                self.close_connection = True
                return
            if self.path in {"/alert-revoke", "/alert-replace"}:
                # Replace the scoped config before WeCom acknowledges the alert.
                # Both the old and the new DingTalk endpoints stay on loopback.
                current = copy(alert_configs[self.path])
                if self.path == "/alert-revoke":
                    current.notification_alert_channels = ["wechat"]
                else:
                    current.dingtalk_webhook_url = url + "/alert-new"
                alert_configs[self.path] = current
            if self.path == "/daily-rotate":
                # Replace the configuration object before the first ACK, just
                # as the settings service does when an address is revoked.
                from src.config import Config
                Config.reset_instance()
                replacement = Config.get_instance()
                replacement.notification_report_channels = ["custom"]
                replacement.custom_webhook_urls = [url + "/daily-new"]
            self.send_response(status)
            if status in (302, 307, 308):
                self.send_header("Location", f"http://127.0.0.1:{outside.server_port}/unconfigured")
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if self.path in {"/daily-wechat", "/daily-dingtalk"}:
                self.wfile.write(b'{"errcode":false}')
            elif self.path.startswith("/alert-"):
                self.wfile.write(b'{"errcode":0}')
            elif self.path in {"/telegram-lost", "/daily-telegram-lost"}:
                self.wfile.write(b'{"ok":true}')
            else:
                self.wfile.write(b'{"code":0}')

    with HTTPServer(("127.0.0.1", 0), Receiver) as server, HTTPServer(("127.0.0.1", 0), Unconfigured) as outside:
        url = "http://127.0.0.1:" + str(server.server_port)
        config = copy(get_config())
        config.feishu_webhook_url = url + "/feishu"
        config.custom_webhook_urls = [url + "/custom"]
        with patch("src.notification.get_config", return_value=config):
            notifier = NotificationService()
        if {ch.value for ch in notifier.get_channels_for_route("alert")} != {"feishu", "custom"}:
            raise RuntimeError("Unexpected notification configuration")
        receiver = Thread(target=server.serve_forever, daemon=True)
        receiver.start()
        sink = Thread(target=outside.serve_forever, daemon=True)
        sink.start()
        try:
            yield notifier, receipts, reject_next, url, daily_ack, alert_configs
        finally:
            daily_ack.set()
            server.shutdown()
            outside.shutdown()
            receiver.join(timeout=2)
            sink.join(timeout=2)


@contextmanager
def market_fixture(root):
    # The caller launches one isolated process per test. Never use a host
    # proxy or contact real quote, model or notification services in this mode.
    if Path.cwd().parent != root or not root.name.startswith("aistock-agent-e2e."):
        raise RuntimeError("Market fixture requires a disposable project")
    os.environ["NO_PROXY"] = "*"

    def local_only(event, args):
        if event in {"subprocess.Popen", "os.posix_spawn", "os.system", "os.exec"}:
            raise PermissionError("No CLI processes in the simulated market fixture")
        if event == "socket.getaddrinfo" and args[0] not in ("127.0.0.1", "localhost", "::1", None):
            raise PermissionError("Only loopback is allowed in the market fixture")
        if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in ("127.0.0.1", "::1"):
            raise PermissionError("External network disabled in the market fixture")

    sys.addaudithook(local_only)
    import pandas as pd
    import requests
    from api.app import create_app
    from data_provider.base import DataFetcherManager
    from src.core import trading_calendar
    from src.services.alert_worker import AlertWorker
    from src.agent.agent_backend import AgentRunResult
    from src.agent.chat_executor import prepare_agent_chat
    from src.config import get_config

    feed = {"mode": "fresh"}
    market_now = trading_calendar.get_market_now
    fixed = datetime.fromisoformat("2026-05-18T10:00:00+08:00")
    windows = {
        "pre-open": ((9, 31), (9, 29)),
        "lunch": ((11, 31), (11, 29)),
        "pre-resume": ((13, 1), (12, 59)),
        "late-session": ((14, 59), (14, 58)),
        "after-close": ((15, 1), (14, 59)),
    }

    class LedgerDate(date):
        @classmethod
        def today(cls):
            return fixed.date() if feed["mode"].startswith("price-") else date.today()

    class ReportClock(datetime):
        @classmethod
        def now(cls, tz=None):
            instant = feed.get("clock", fixed)
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    sample = AsyncMock()
    config = SimpleNamespace(agent_event_monitor_enabled=True, agent_event_alert_rules_json="")
    chat = copy(get_config())
    chat.agent_mode, chat.agent_arch, chat.agent_backend = True, "single", "codex_app_server"
    attempts = []
    primary, reviewer = "gpt-fixture-primary", "gpt-fixture-review"
    question, answer = "模拟并发首轮复核", "并发演示主答仅保留一次。"
    preparing, release = Event(), Event()
    guard = {"calls": [], "checks": [], "late_returned": False}
    cross = {"enabled": False, "events": [], "checks": []}
    allow_subscription = Event()
    pause_usage, usage_ready, usage_release = Event(), Event(), Event()
    cross_question, cross_answer = "模拟跨厂商复核，问题不转发", "虚构演示主答，仍需反例检验。"
    plain_question = "新的普通问题，不需要复核"
    simulated_status = {
        "backend": "codex_app_server", "available": True, "experimental": True,
        "account_type": "chatgpt", "isolation_verified": True, "route": "chatgpt_subscription",
        "model_count": 4, "models": {"fixture-quota": True, "fixture-late": False, primary: False, reviewer: False},
    }

    def prepare(**kwargs):
        if cross["enabled"] and kwargs["message"] == plain_question:
            return prepare_agent_chat(**kwargs)
        if kwargs["message"] != (cross_question if cross["enabled"] else question):
            raise AssertionError("Unexpected fixture question")
        # The first request has reserved its IDs but has not yet stored a user
        # message. Competing calls must be stopped by the claim itself.
        preparing.set()
        if not release.wait(20):
            raise AssertionError("Browser did not release primary preparation")
        prepared = prepare_agent_chat(**kwargs)
        # Simulate a prompt builder adding context, even on an empty first turn.
        return replace(prepared, history_messages=[
            *prepared.history_messages, {"role": "user", "content": "禁止传入主模型的历史样本"},
        ])

    simulated_install = SimpleNamespace(path=Path("/fixture/claude"), version="2.1.357", check=lambda: None)

    def simulated_connection(target, *, check_local=False):
        (cross if cross["enabled"] else guard)["checks"].append(target)
        state = {
            "target": target, "detected": True, "version": None, "login": "unknown", "isolated_login": "unknown",
            "subscription_verified": False, "metering_locked": False, "isolation_verified": False, "available": False,
            "error_code": {"claude_code": "subscription_unverified", "workbuddy": "billing_status_unavailable"}[target],
        }
        if cross["enabled"] and target == "claude_code":
            from src.services import review_connections as clients
            # Simulate only the two native status and handshake outputs: the
            # application must decide if the configured token can be excluded.
            def result(payload):
                return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode())

            def init(deadline, install, *, isolated):
                return {"verified": True, "credential": "claude_ai" if isolated else "auth_token",
                        "plan_verified": isolated, "usage_command": True, "extra_usage_disabled": False}

            native = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                      "subscriptionType": "Pro", "apiKeySource": "none"}
            responses = [result({"loggedIn": True, "authMethod": "oauth_token"}), result(native)]
            with patch.object(clients, "_run", side_effect=responses), \
                    patch("src.services.claude_subscription.offline_initialize", new=init):
                state["version"] = simulated_install.version
                state["error_code"] = clients._claude_status(state, 0, simulated_install)
        return state

    @contextmanager
    def simulated_stream(cancel, deadline, install):
        if install is not simulated_install:
            raise AssertionError("Unexpected client selection")
        if not cross["enabled"]:
            raise AssertionError("Unexpected subscription preflight")
        yield ClaudeTranscript(cross["events"], cancel, extra=not allow_subscription.is_set(), answer=cross_answer,
                               usage_fault=feed.pop("usage_fault", None))
        if pause_usage.is_set():
            usage_ready.set()
            if not usage_release.wait(15):
                raise AssertionError("Expected Chrome to release subscription preflight")

    def simulated_review(backend, request):
        # Exercise the production database, endpoints and UI without spending
        # quota or depending on a real provider to send a late response.
        if cross["enabled"]:
            cross["events"].append(request.model)
            if request.model == primary and request.user_message == plain_question:
                return AgentRunResult(success=True, backend="codex_app_server", model=primary,
                                      final_answer="新的普通主答。", diagnostics={**simulated_status, "model_source": "turn"})
            if cross["events"] != ["initialize", "usage-denied", "initialize", "usage", "initialize", "usage", primary]:
                raise AssertionError("Unexpected Codex call in the Claude-only scenario")
        if request.model in (primary, reviewer):
            manifest = request.capability_manifest or {}
            call = {
                "model": request.model, "empty_history": request.history_messages == [],
                "empty_grant": manifest.get("toolIds") == [], "tool_count": len(backend.tool_surface.list_tools()),
            }
            if not cross["enabled"]:
                guard["calls"].append(call)
            if not call["empty_history"] or not call["empty_grant"] or call["tool_count"]:
                raise AssertionError("Unexpected automatic context or tools")
            if request.model == primary:
                policy = manifest["runtimePolicy"]
                if (request.user_message != (cross_question if cross["enabled"] else question)
                        or any(manifest[k] != [] for k in ("skillIds", "mcpServers", "dataSources", "expertIds", "expertTeamIds"))
                        or policy["gatewayToolIds"] != [] or policy["runtimeToolIds"] != []):
                    raise AssertionError("Primary turn received unapproved capabilities")
                text = cross_answer if cross["enabled"] else answer
            else:
                if (manifest != {"toolIds": []} or json.loads(request.user_message) != {"excerpt": answer}
                        or not request.cancel_event.wait(15)):
                    raise AssertionError("Expected an isolated cancelled second opinion")
                text = "取消后返回的自动复核样本"
                guard["late_returned"] = True
            return AgentRunResult(success=True, backend="codex_app_server", model=request.model, final_answer=text,
                                  diagnostics={**simulated_status, "model_source": "turn"})
        if request.history_messages or request.capability_manifest != {"toolIds": []}:
            raise AssertionError("Unexpected permissions")
        attempts.append(request.model)
        if request.model == "fixture-quota":
            return AgentRunResult(error_code="usage_limit")
        if request.model != "fixture-late" or not request.cancel_event.wait(timeout=15):
            raise AssertionError("Expected cancellation")
        attempts.append("cancelled")
        return AgentRunResult(success=True, model=request.model, final_answer="迟到的模拟意见",
                              diagnostics={**simulated_status, "model_source": "turn"})

    class InboxOnly:
        def get_channels_for_route(self, route):
            return []

    route_quote = DataFetcherManager.get_realtime_quote

    def quote(symbol, **options):
        if symbol != "600519":
            raise ValueError("Unexpected symbol")
        now = feed.get("clock", fixed)
        if feed["mode"] in ("price-open", "price-resume"):
            from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote

            def candidate(code, *, source):
                feed["sources"].append(source)
                first = source == "tencent"
                observed = now - timedelta(seconds=62 if first else 1)
                return UnifiedRealtimeQuote(code=code, name="行情样例", price=1 if first else 140,
                                            source=RealtimeSource(source), provider_timestamp=observed.isoformat())

            # Keep the actual routing, timestamp checks and fallback. Only the
            # two remote transports and clocks are replaced.
            manager = DataFetcherManager(fetchers=[
                SimpleNamespace(name="AkshareFetcher", priority=0, get_realtime_quote=candidate),
            ])
            with patch.object(manager, "_utc_now_iso", return_value=now.isoformat()), \
                    patch.object(get_config(), "realtime_source_priority", "tencent,akshare_sina"):
                return route_quote(manager, symbol, **options)
        timestamp = {"fresh": now, "stale": now - timedelta(hours=1),
                     "future": now + timedelta(hours=1)}.get(feed["mode"])
        if feed["mode"] in windows:
            h, m = windows[feed["mode"]][1]
            timestamp = fixed.replace(hour=h, minute=m)
        return SimpleNamespace(price=150, source="fixture", provider_timestamp=timestamp, fetched_at=now)

    def bars(*_, **kwargs):
        rows = [(20260513, 10), (20260514, 9), (20260515, 12), (20260518, 8)]
        if feed["mode"] == "reverse":
            rows = rows[::-1] + [rows[1]]
        if feed["mode"] == "conflict":
            rows.append((20260515, 6))
        return pd.DataFrame(rows, columns=["date", "close"]), "fixture"

    def worker():
        return AlertWorker(notifier=feed.get("multi", notifier) if feed.get("outbound") else InboxOnly(),
                           config_provider=lambda: config)

    def telegram_post(url, **kwargs):
        # The bot sender normally targets a fixed host. Map only the synthetic
        # bot's endpoint to the local receiver and keep its HTTP logic intact.
        paths = {
            "https://api.telegram.org/botfixture/sendMessage": "/telegram-lost",
            "https://api.telegram.org/botdailyfixture/sendMessage": "/daily-telegram-lost",
        }
        if url not in paths:
            raise AssertionError("Unexpected Telegram operation")
        return requests.post(receiver_url + paths[url], **kwargs)

    def control(command):
        if command in ("price-open", "price-resume"):
            clock = fixed.replace(hour=9, minute=31) if command == "price-open" else fixed.replace(hour=13, minute=1)
            feed.update(mode=command, clock=clock, sources=[])
            return True
        if command == "price-sources":
            return feed["sources"]
        if command in ("price-partial", "price-older", "price-final", "price-clear"):
            from src.storage import DatabaseManager, StockDaily
            feed.update(mode=command, clock=fixed.replace(hour=19))
            day, prior = fixed.date(), fixed.date() - timedelta(days=3)
            with DatabaseManager.get_instance().session_scope() as session:
                rows = session.query(StockDaily).filter(StockDaily.code == "600519", StockDaily.date.in_([day, prior]))
                if command == "price-partial":
                    written = fixed.replace(hour=14, minute=59).astimezone().replace(tzinfo=None)
                    session.add(StockDaily(code="600519", date=day, close=1, updated_at=written))
                elif command == "price-older":
                    session.add(StockDaily(code="600519", date=prior, close=110,
                                           updated_at=fixed.astimezone().replace(tzinfo=None)))
                elif command == "price-final":
                    bar = rows.filter_by(date=day).one()
                    bar.close = 150
                    bar.updated_at = fixed.replace(hour=15).astimezone().replace(tzinfo=None)
                else:
                    rows.delete(synchronize_session=False)
                    feed.update(mode="fresh", clock=fixed)
            return True
        if command == "future-cache-count":
            from src.storage import DatabaseManager, PortfolioDailySnapshot
            with DatabaseManager.get_instance().session_scope() as session:
                return session.query(PortfolioDailySnapshot).filter(
                    PortfolioDailySnapshot.snapshot_date > datetime.now().date()
                ).count()
        if command == "position-cache":
            from src.storage import DatabaseManager, PortfolioPosition, PortfolioPositionLot
            with DatabaseManager.get_instance().session_scope() as session:
                def rows(model):
                    return session.query(model).filter_by(account_id=1, cost_method="fifo").all()

                return {
                    "positions": [[item.symbol, item.quantity, item.avg_cost] for item in rows(PortfolioPosition)],
                    "lots": [[lot.symbol, lot.remaining_quantity, lot.unit_cost] for lot in rows(PortfolioPositionLot)],
                }
        if command == "agent-portfolio":
            from src.agent.tools.data_tools import _handle_get_portfolio_snapshot
            return _handle_get_portfolio_snapshot(account_id=1, include_positions=True)
        if command == "verified-fx":
            from src.services.portfolio_service import PortfolioService
            PortfolioService().repo.save_fx_rate(from_currency="CNY", to_currency="USD",
                                                  rate_date=date.today(), rate=0.14)
            return True
        if command.startswith("agent-fx-") and command.removeprefix("agent-fx-").isdigit():
            from api.v1.endpoints.portfolio import _resolve_position_analysis_context
            from src.agent.tools.data_tools import _handle_get_portfolio_snapshot
            from src.services.portfolio_service import PortfolioService
            account_id = int(command.removeprefix("agent-fx-"))
            tool = _handle_get_portfolio_snapshot(account_id=account_id, include_positions=True)
            context = _resolve_position_analysis_context(PortfolioService(), symbol="600519", account_id=account_id)
            return {**tool, "analysis": context}
        if command == "cross-provider" and not cross["enabled"] and guard["late_returned"]:
            cross["enabled"] = True
            return True
        if command == "cross-state":
            return cross
        if command == "invalidate-cross-receipts" and cross["enabled"] and cross["events"][-1:] == ["excerpt"]:
            # Only touch the simulated turn in this disposable database. The
            # browser still reads through the ordinary history and review APIs.
            from src.storage import AgentReviewRecord, DatabaseManager
            with DatabaseManager.get_instance().session_scope() as session:
                row = session.query(AgentReviewRecord).filter_by(
                    target="claude_code", state="completed", evidence=cross_answer,
                ).one()
                buddy = session.query(AgentReviewRecord).filter_by(
                    session_id=row.session_id, message_id=row.message_id, target="workbuddy", state="blocked",
                ).one()
                receipt = json.loads(row.receipt)
                if receipt["model"] != "claude-sonnet-0-0" or receipt["submitted"] is not True:
                    raise RuntimeError("Unexpected fixture review")
                buddy.evidence = cross_answer
                buddy.state = "completed"
                buddy.receipt = json.dumps({**receipt, "origin": "codex_app_server", "model": reviewer,
                                            "route": "chatgpt_subscription", "opinion": "错误归属的测试意见"})
                del receipt["submitted"]
                del receipt["extra_usage_disabled"]
                row.receipt = json.dumps(receipt)
            return True
        if command == "disable-extra" and cross["events"] == ["initialize", "usage-denied"]:
            allow_subscription.set()
            return True
        if command == "enable-extra" and cross["enabled"]:
            allow_subscription.clear()
            return True
        if command in ("usage-expired", "usage-conflict") and cross["enabled"]:
            allow_subscription.set()
            feed["usage_fault"] = command
            return True
        if command == "pause-usage" and cross["enabled"]:
            allow_subscription.set()
            usage_release.clear()
            usage_ready.clear()
            pause_usage.set()
            return True
        if command == "release-usage":
            pause_usage.clear()
            usage_release.set()
            return True
        if command == "usage-state":
            from api.v1.endpoints import agent
            from src.storage import AgentReviewClaim, DatabaseManager
            with agent._ACTIVE_CANCELLABLE_STREAMS_LOCK:
                active = len(agent._ACTIVE_CANCELLABLE_STREAMS)
            with DatabaseManager.get_instance().session_scope() as session:
                return {"active": active, "paused": usage_ready.is_set(),
                        "claims": session.query(AgentReviewClaim).count(), "events": cross["events"]}
        if command == "guard":
            return {**guard, "preparing": preparing.is_set()}
        if command == "release":
            release.set()
            return True
        if command == "coverage":
            from src.services.portfolio_service import PortfolioService
            from src.storage import PortfolioAccount, StockDaily
            portfolio = PortfolioService()
            today = fixed.date()
            with portfolio.repo.portfolio_write_session() as session:
                account = session.query(PortfolioAccount).one()
                for index in range(19):
                    symbol = str(600500 + index)
                    portfolio.record_trade(account_id=account.id, symbol=symbol, trade_date=today,
                                           side="buy", quantity=10, price=100, market="cn",
                                           currency="CNY", session=session)
                    if index < 18:
                        session.add(StockDaily(code=symbol, date=today, close=125))
                return True
        if command == "daily-closed":
            feed["clock"] = fixed.replace(hour=16)
            return True
        if command == "daily-brief":
            from src.services.portfolio_daily_service import PortfolioDailyService
            PortfolioDailyService().tick()
            return True
        if command == "daily-queue-change":
            from src.services.portfolio_daily_service import PortfolioDailyService, _DELIVERY
            with patch.object(_DELIVERY, "submit") as pending:
                PortfolioDailyService().tick()
            pending.assert_called_once()
            dispatch, key = pending.call_args.args
            get_config().custom_webhook_urls = [receiver_url + "/daily-new"]
            dispatch(key)
            return True
        if command == "daily-rotate":
            get_config().custom_webhook_urls = [receiver_url + "/daily-rotate", receiver_url + "/daily-revoked"]
            return True
        if command == "daily-hold":
            daily_ack.clear()
            get_config().custom_webhook_urls = [receiver_url + "/daily-hold", receiver_url + "/daily-cancelled"]
            return True
        if command == "daily-ack":
            daily_ack.set()
            return True
        if command in {"daily-webhook", "daily-mixed"}:
            from src.notification import NotificationService
            # Only this disposable process sees the local report destination.
            # The scheduler creates its own unmodified production sender.
            isolated = get_config()
            isolated.custom_webhook_urls = [receiver_url + "/daily"]
            if command == "daily-mixed":
                isolated.custom_webhook_urls.append(receiver_url + "/daily-alt")
                reject_next.add("/daily-alt")
            isolated.notification_report_channels = ["custom"]
            isolated.notification_alert_channels = ["feishu"]
            sender = NotificationService()
            if sender.get_channels_for_route("alert"):
                raise RuntimeError("Report destination also available to alerts")
            return [channel.value for channel in sender.get_channels_for_route("report")]
        if command == "daily-reject":
            reject_next.add("/daily")
            return True
        if command == "daily-native":
            isolated = get_config()
            isolated.wechat_webhook_url = receiver_url + "/daily-wechat"
            isolated.dingtalk_webhook_url = receiver_url + "/daily-dingtalk"
            isolated.notification_report_channels = ["wechat", "dingtalk"]
            return True
        if command == "daily-bots":
            isolated = get_config()
            isolated.discord_webhook_url = receiver_url + "/daily-discord-lost"
            isolated.telegram_bot_token = isolated.telegram_chat_id = "dailyfixture"
            isolated.notification_report_channels = ["discord", "telegram"]
            return True
        if command in {"daily-lost", "daily-feishu-lost", "daily-partial-lost", "daily-redirect"}:
            isolated = get_config()
            feishu = command in {"daily-feishu-lost", "daily-partial-lost"}
            isolated.feishu_webhook_url = receiver_url + "/" + command if feishu else None
            isolated.custom_webhook_urls = ([] if command == "daily-feishu-lost"
                                            else [receiver_url + ("/daily-partial-ok" if feishu else "/" + command)])
            isolated.notification_report_channels = (["feishu"] if feishu else []) + (
                ["custom"] if isolated.custom_webhook_urls else [])
            return True
        if command == "review":
            from src.storage import DatabaseManager
            db = DatabaseManager.get_instance()
            session = "1b5ec6b1-7a87-4268-81b0-714326789120"
            db.save_conversation_message(session, "user", "模拟复核问题")
            db.save_conversation_message(session, "assistant", "私密前文。虚构假设需要核实。私密尾注。")
            return session
        if command == "outbound":
            feed["outbound"] = True
            return True
        if command == "uncertain-webhooks":
            from src.notification import NotificationService
            uncertain = copy(notifier._config)
            uncertain.feishu_webhook_url = receiver_url + "/missing-ack"
            uncertain.custom_webhook_urls = [receiver_url + "/redirect"]
            with patch("src.notification.get_config", return_value=uncertain):
                feed["multi"] = NotificationService()
            return True
        if command in {"alert-revoke", "alert-replace"}:
            from src.notification import NotificationService
            path = "/" + command
            native = copy(notifier._config)
            native.wechat_webhook_url = receiver_url + path
            native.dingtalk_webhook_url = receiver_url + "/alert-old"
            native.notification_alert_channels = ["wechat", "dingtalk"]
            alert_configs[path] = native
            with patch("src.notification.get_config", new=lambda: alert_configs[path]):
                feed["multi"] = NotificationService()
            return True
        if command in {"native-redirects", "push-redirects", "lost-bot-acks"}:
            from src.notification import NotificationService
            native = copy(notifier._config)
            if command == "native-redirects":
                native.wechat_webhook_url = receiver_url + "/wechat-redirect"
                native.dingtalk_webhook_url = receiver_url + "/dingtalk-redirect"
                native.notification_alert_channels = ["wechat", "dingtalk"]
            elif command == "push-redirects":
                native.ntfy_url = receiver_url + "/ntfy-redirect/fixture"
                native.gotify_url = receiver_url + "/gotify-redirect"
                native.gotify_token = "fixture"
                native.notification_alert_channels = ["ntfy", "gotify"]
            else:
                native.discord_webhook_url = receiver_url + "/discord-lost"
                native.telegram_bot_token = native.telegram_chat_id = "fixture"
                native.notification_alert_channels = ["discord", "telegram"]
            with patch("src.notification.get_config", return_value=native):
                feed["multi"] = NotificationService()
            return True
        if command in {"single-first", "multiple-targets"}:
            from src.notification import NotificationService
            multi = copy(notifier._config)
            paths = ["/first"] if command == "single-first" else ["/first", "/second"]
            multi.custom_webhook_urls = [receiver_url + path for path in paths]
            with patch("src.notification.get_config", return_value=multi):
                feed["multi"] = NotificationService()
            reject_next.add(paths[-1])
            return True
        if command == "reject":
            reject_next.add("/custom")
            return True
        if command == "receipts":
            return receipts
        if command == "recover":
            from src.services.alert_delivery import recover
            recover(worker())
            return receipts
        if command == "expire":
            from src.storage import AlertMessageRecord, DatabaseManager
            with DatabaseManager.get_instance().session_scope() as session:
                message = session.query(AlertMessageRecord).order_by(AlertMessageRecord.id.desc()).first()
                message.expires_at = datetime.now() - timedelta(seconds=1)
            return True
        if command in {"fresh", "stale", "future", "missing", "bars", "reverse", "conflict"}:
            feed["mode"] = command
            feed["clock"] = fixed
            return True
        if command in windows:
            feed["mode"] = command
            h, m = windows[command][0]
            feed["clock"] = fixed.replace(hour=h, minute=m)
            return True
        if command in {"below", "above"}:
            feed["tick"] = feed.get("tick", 0) + 1
            sample.return_value = SimpleNamespace(
                price=130 if command == "below" else 140,
                provider_timestamp=(fixed - timedelta(seconds=50 - feed["tick"])).isoformat(),
            )
            return worker().run_once()
        if command == "attempts":
            return attempts
        raise ValueError("Unexpected market command")

    with receivers(root) as (notifier, receipts, reject_next, receiver_url, daily_ack, alert_configs), \
            patch("src.notification_sender.telegram_sender.requests",
                  SimpleNamespace(post=telegram_post, exceptions=requests.exceptions)), \
            patch("api.v1.endpoints.agent.get_config", return_value=chat), \
            patch("api.v1.endpoints.agent_reviews.get_config", return_value=chat), \
            patch("src.services.review_connections.probe_review_connection", side_effect=simulated_connection), \
            patch("src.services.review_connections._probe_claude",
                  side_effect=lambda **kw: (simulated_connection("claude_code", **kw), simulated_install)), \
            patch("src.services.claude_subscription._open_stream", new=simulated_stream), \
            patch("src.services.agent_backend_status_service._probe_local_codex", return_value=simulated_status), \
            patch("src.agent.chat_executor.prepare_agent_chat", new=prepare), \
            patch("src.agent.codex_agent_backend.CodexAgentBackend.run", new=simulated_review), \
            patch.object(DataFetcherManager, "get_realtime_quote", side_effect=quote), \
            patch.object(DataFetcherManager, "get_belong_boards", return_value=[{"name": "行业样例"}]), \
            patch.object(DataFetcherManager, "get_daily_data", side_effect=bars), \
            patch("src.services.portfolio_service.date", LedgerDate), \
            patch("src.services.portfolio_daily_service.datetime", ReportClock), \
            patch.object(trading_calendar, "get_market_now", side_effect=lambda market, current_time=None:
                         market_now(market, current_time or feed.get("clock", fixed))), \
            patch("src.agent.events.EventMonitor._get_realtime_quote", sample):
        yield create_app(static_dir=root / "project" / "static"), control
