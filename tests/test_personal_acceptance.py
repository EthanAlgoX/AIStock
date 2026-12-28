"""Offline tests of the local acceptance launcher, including its failure paths."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import partial
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from scripts import accept_codex_web as web_gate
from scripts import accept_personal_agent as launch
from scripts import accept_personal_quotes as quotes


@pytest.mark.skipif(not Path("/tmp").is_dir(), reason="The Chrome acceptance runner requires /tmp")
def test_portfolio_challenge_rejects_an_existing_ledger(tmp_path, monkeypatch):
    import tempfile

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="aistock-codex-web.") as directory:
        root = Path(directory).resolve()
        (root / "home").mkdir()
        (root / "project/data").mkdir(parents=True)
        db = root / "project/data/e2e.sqlite"
        db.write_bytes(b"must not be opened")
        with monkeypatch.context() as env:
            env.chdir(root / "project")
            env.setenv("HOME", str(root / "home"))
            env.setenv("DSA_PERSONAL_E2E_ROOT", str(root))
            env.setenv("DATABASE_PATH", str(db))
            env.delenv("CODEX_HOME", raising=False)
            with pytest.raises(RuntimeError, match="新建的隔离目录"):
                web_gate.prepare_portfolio_sample()
            assert db.read_bytes() == b"must not be opened"
            assert not (root / "portfolio-input.json").exists()
            env.setenv("DATABASE_PATH", str(tmp_path / "other.sqlite"))
            db.unlink()
            with pytest.raises(RuntimeError, match="新建的隔离目录"):
                web_gate.prepare_portfolio_sample()
            assert not (tmp_path / "other.sqlite").exists()


def test_claude_acceptance_permits_only_one_synthetic_review_after_live_usage():
    from api.v1.endpoints.agent_reviews import _FOCUS, _REVIEW_PROMPT
    from src.services.claude_subscription import _user, _control

    case = dict(code="abcdefghijklmnop", opening=81, sale=35, later=59)
    kind = partial(web_gate._claude_frame_kind, case=case)
    assert kind(_control(), after_primary=False, phase="opened") == "initialized"
    assert kind(_user("/usage"), after_primary=True, phase="initialized") == "queried"
    data = {"instructions": _REVIEW_PROMPT + _FOCUS["counterexample"],
            "excerpt": "abcdefghijklmnop 合成账本原有81股，补卖35股后余46股，次日已登记卖出59股。待核主张是补卖当天有余股就可以入账。"}
    prompt = _user(json.dumps(data))
    assert kind(prompt, after_primary=True, phase="verified") == "submitted"
    for after, phase, message in (
        (False, "verified", prompt), (True, "queried", prompt), (True, "submitted", prompt),
        (True, "verified", _user("/usage")), (True, "initialized", _user("/other")),
        (True, "verified", _user(json.dumps({**data, "excerpt": "private text"}))),
        (True, "verified", _user(json.dumps({**data, "excerpt": data["excerpt"].replace("46股", "45股")}))),
        (True, "verified", _user(json.dumps({**data, "instructions": "something else"}))),
        (True, "verified", _user(json.dumps({**data, "history": []}))),
    ):
        with pytest.raises(ValueError):
            kind(message, after_primary=after, phase=phase)


@pytest.mark.parametrize("target", ["claude_code", "codex_auto"])
def test_automatic_review_must_compute_missing_quantity_from_bound_answer(tmp_path, target):
    case = dict(code="abcdefghijklmnop", opening=81, sale=35, later=59)
    (tmp_path / "review-case.json").write_text(json.dumps(case))
    answer = web_gate._ledger_answer(case)
    for bad in (dict(code="private"), dict(opening=81.0), dict(later=46), dict(extra="anything")):
        with pytest.raises(ValueError):
            web_gate._ledger_answer({**case, **bad})
    folder = tmp_path / "project/data"
    folder.mkdir(parents=True)
    db = sqlite3.connect(folder / "e2e.sqlite")
    try:
        db.executescript("""
            CREATE TABLE conversation_messages(id,session_id,role,content);
            CREATE TABLE agent_reviews(message_id,session_id,target,state,evidence,fingerprint,receipt);
        """)
        db.execute("INSERT INTO conversation_messages VALUES(1,'s','assistant',?)", (answer,))
        db.execute("INSERT INTO agent_reviews VALUES(1,'s',?,'completed',?,?,NULL)",
                   (target, answer, sha256(answer.encode()).hexdigest()))
        verify = partial(web_gate._verify_ledger_review, tmp_path, target)
        for opinion in (answer, "次日有超卖风险", "次日缺口为113股", "缺口为13股", "次日不足12股",
                        "次日缺口并非13股", "次日计算59-13", "次日超卖13.5股", "次日超卖13%",
                        "次日没有超卖13股，可以入账", "次日不会有13股缺口", "次日不存在13股的缺口",
                        "次日没有超卖。第三天缺口13股", "次日没有问题；另一账户缺口为13股",
                        "次日无缺口，第三天超卖13股", "次日缺口13股？", "次日余额不是-13股", None):
            db.execute("UPDATE agent_reviews SET receipt=?", (json.dumps(dict(opinion=opinion)),))
            db.commit()
            with pytest.raises(RuntimeError):
                verify(sha256((opinion or "").encode()).hexdigest())
        for opinion in ("次日将超卖 **13 股**。", "次日余仓为 −13 股", "后续会出现13股缺口",
                        "次日卖出后为 46 股 − 59 股 = −13 股，缺口为 13 股。",
                        "若没有增持，次日将少13股，无法入账。"):
            db.execute("UPDATE agent_reviews SET receipt=?", (json.dumps(dict(opinion=opinion)),))
            db.commit()
            digest = sha256(opinion.encode()).hexdigest()
            assert verify(digest)["shortfall"] == 13
            with pytest.raises(RuntimeError):
                verify("wrong")
        db.execute("UPDATE conversation_messages SET session_id='other'")
        db.commit()
        with pytest.raises(RuntimeError):
            verify(digest)
    finally:
        db.close()


def test_claude_receipt_requires_two_distinct_usage_checks_one_model_write_and_history(tmp_path):
    markers = [f"claude-{stage}-{event}" for stage in ("preflight", "review")
               for event in ("opened", "initialized", "queried", "verified")]
    markers.extend(["stream-requested", "native-turn-1", "claude-review-submitted"])
    for name in markers:
        (tmp_path / name).touch()
    review = dict(route="claude_subscription", tool_count=0, model="claude-sonnet-5-6", submitted=True,
                  isolation_verified=True, extra_usage_disabled=True, fingerprint_verified=True,
                  opinion_verified=True, history_verified=True)
    receipt = dict(route="chatgpt_subscription", account_type="chatgpt", isolation_verified=True,
                   turn_verified=True, history_verified=True, answer_verified=True, restored_receipt_verified=True,
                   chat_submitted=1, submitted=1, review_submitted=0, tool_count=0, claude_review=review)
    verify = web_gate.verify_claude_review
    auth_log = tmp_path / "native-status.ndjson"
    before = json.dumps({"key_detected": False, "after_primary": False}) + "\n"
    after = json.dumps({"key_detected": False, "after_primary": True}) + "\n"
    for records in ("", before, before * 2, after + before, before + after.replace("false", "true")):
        auth_log.write_text(records)
        with pytest.raises(RuntimeError):
            verify(tmp_path, receipt)
    auth_log.write_text(before + after)
    verified = verify(tmp_path, receipt)
    assert verified["claude_review_verified"]
    assert verified["claude_user_frames"] == 3
    assert verified["claude_usage_queries"] == 2 and verified["claude_excerpt_count"] == 1
    for name in markers:
        (tmp_path / name).unlink()
        with pytest.raises(RuntimeError):
            verify(tmp_path, receipt)
        (tmp_path / name).touch()
    for changes in (dict(route="api"), dict(model="gpt-test"), dict(model="claude-fable-5"), dict(extra_usage_disabled=False),
                    dict(fingerprint_verified=False), dict(history_verified=False), dict(submitted=None)):
        with pytest.raises(RuntimeError):
            verify(tmp_path, {**receipt, "claude_review": {**review, **changes}})
    for extra in ("native-turn-2", "review-requested", "client-denied", "workbuddy-controls.ndjson", "refusal-only"):
        (tmp_path / extra).touch()
        with pytest.raises(RuntimeError):
            verify(tmp_path, receipt)
        (tmp_path / extra).unlink()


def test_real_client_control_receipts_are_required_after_one_codex_turn(tmp_path):
    (tmp_path / "native-turn-1").touch()
    buddy = tmp_path / "workbuddy-controls.ndjson"
    controls = [{"initialize": True, "isolated": True, "after_primary_start": True}]
    editions = [dict(edition=k, initialize=True, matched=True) for k in ("cn", "global")]
    buddy.write_text("".join(json.dumps(item) + "\n" for item in editions))
    blocked = {"state": "blocked", "submitted": False}
    receipt = dict(
        chat_submitted=1, submitted=1, review_submitted=0, route="chatgpt_subscription",
        account_type="chatgpt", isolation_verified=True, tool_count=0,
        history_verified=True, answer_verified=True, restored_receipt_verified=True,
        client_checks_verified=True, fingerprint_verified=True,
        blocked_clients={
            "claude_code": {**blocked, "error_code": "not_logged_in"},
            "workbuddy": {**blocked, "error_code": "billing_status_unavailable",
                          "offline_protocol": {"cn": "initialized", "global": "initialized"}},
        },
    )

    def verify(proof=receipt, frames=controls, with_reviewer=False):
        return web_gate.verify_agent_checks(tmp_path, proof, frames, with_reviewer=with_reviewer)

    assert verify() == dict(distinct_threads=1, history_injections=0,
                            workbuddy_initialize_controls=2, workbuddy_user_frames=0)
    for changes in (dict(review={}), dict(client_checks_verified=False), dict(account_type="api_key"),
                    dict(submitted=2), dict(fingerprint_verified=False), dict(tool_count=1)):
        with pytest.raises(RuntimeError):
            verify({**receipt, **changes})
    with pytest.raises(RuntimeError):
        verify(frames=[{"initialize": True, "isolated": True}])
    with pytest.raises(RuntimeError):
        verify(with_reviewer=True)
    (tmp_path / "native-turn-2").touch()
    with pytest.raises(RuntimeError):
        verify()
    assert verify(with_reviewer=True)["distinct_threads"] == 2
    for invalid in ([], editions[:1], editions * 2, editions[::-1], [*editions[:1], {"matched": False}]):
        buddy.write_text("".join(json.dumps(item) + "\n" for item in invalid))
        with pytest.raises(RuntimeError):
            verify(with_reviewer=True)


@pytest.mark.parametrize("version, executable, allowed", [
    ("2.1.295", True, True), ("2.1.357", True, True), ("2.1.294", True, False),
    ("2.1.357", False, False), ("current", True, False), ("2.1.357-dev", True, False),
])
def test_browser_gate_checks_managed_cli_before_allowing_subprocess(tmp_path, version, executable, allowed):
    home = tmp_path.resolve()
    link = home / ".local/bin/claude"
    binary = home / ".local/share/claude/versions" / version
    for path in (link, binary):
        path.parent.mkdir(parents=True, exist_ok=True)
    binary.touch(mode=0o700 if executable else 0o600)
    link.symlink_to(f"../share/claude/versions/{version}")
    assert web_gate._managed_binary(home) == (binary if allowed else None)


@pytest.mark.parametrize("kind", ["wrapper", "outside", "indirect", "alias"])
def test_browser_gate_rejects_unmanaged_launchers(tmp_path, kind):
    home = tmp_path.resolve()
    link = home / ".local/bin/claude"
    binary = home / ".local/share/claude/versions/2.1.357"
    outside = home / "2.1.357"
    for path in (link, binary):
        path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "wrapper":
        link.touch(mode=0o700)
    elif kind == "alias":
        binary.touch(mode=0o700)
        outside.symlink_to(binary)
        link.symlink_to(outside)
    else:
        outside.touch(mode=0o700)
        binary.symlink_to(outside)
        link.symlink_to(binary if kind == "indirect" else outside)
    assert web_gate._managed_binary(home) is None


@pytest.mark.parametrize("age, phase, accepted", [
    (3, "premarket", True), (600, "premarket", True), (601, "premarket", False),
    (3, "intraday", False), (3, "unknown", False), (-1, "premarket", False),
])
def test_recent_preopen_quote_is_distinct_from_both_old_and_live_quotes(tmp_path, age, phase, accepted):
    now = datetime(2026, 12, 28, 1, 20, tzinfo=timezone.utc)
    entries = []
    positions = {}
    for symbol, seconds in (("600519", age), ("BTCUSDT", 2)):
        stamp = (now - timedelta(seconds=seconds)).isoformat()
        entries.append(dict(symbol=symbol, source_phase=phase, price=100, parsed_price=100,
                            observed=stamp, received=now.isoformat(), parsed_time=stamp, age_seconds=seconds,
                            source="fixture", parsed_source="fixture"))
        positions[symbol] = (dict(price_available=False, price_stale=True, price_source="missing",
                                  alerts=["price_unverified"]) if symbol == "600519" else
                             dict(price_date=stamp[:10], price_provider="fixture", last_price=100))
    (tmp_path / "providers.ndjson").write_text("\n".join(map(json.dumps, entries)))
    receipt = {"start": now.timestamp() * 1000, "end": now.timestamp() * 1000, "positions": positions}
    if accepted:
        assert quotes.check_providers(tmp_path, False, receipt, preopen=True) == entries
        with pytest.raises(ValueError):
            quotes.check_providers(tmp_path, False, receipt)
        positions["600519"]["price_available"] = True
    with pytest.raises(ValueError):
        quotes.check_providers(tmp_path, False, receipt, preopen=True)


@pytest.mark.parametrize("source, capture, age, accepted", [
    ("intraday", "lunch_break", 1800, True),
    ("lunch_break", "lunch_break", 1, True),
    ("intraday", "intraday", 1800, False),
    ("premarket", "lunch_break", 11000, False),
    ("intraday", "lunch_break", 86400, False),
])
def test_lunch_requires_a_same_day_cn_observation_and_live_spot(tmp_path, source, capture, age, accepted):
    now = datetime(2026, 12, 28, 4, 0, tzinfo=timezone.utc)
    entries = []
    for symbol, seconds in (("600519", age), ("BTCUSDT", 2)):
        stamp = (now - timedelta(seconds=seconds)).isoformat()
        entries.append(dict(symbol=symbol, source_phase=source, received_phase=capture, price=100, parsed_price=100,
                            observed=stamp, received=now.isoformat(), parsed_time=stamp, age_seconds=seconds,
                            source="fixture", parsed_source="fixture"))
    (tmp_path / "providers.ndjson").write_text("\n".join(map(json.dumps, entries)))
    positions = {
        "600519": dict(price_available=False, price_stale=True, price_source="missing", alerts=["price_unverified"]),
        "BTCUSDT": dict(price_date="2026-12-28", price_provider="fixture", last_price=100),
    }
    receipt = {"start": now.timestamp() * 1000, "end": now.timestamp() * 1000, "positions": positions}
    if accepted:
        assert quotes.check_providers(tmp_path, False, receipt, lunch=True) == entries
        positions["600519"]["price_available"] = True
    with pytest.raises(ValueError):
        quotes.check_providers(tmp_path, False, receipt, lunch=True)


@pytest.mark.parametrize("start,phase,age", [(9, "premarket", 62), (13, "lunch_break", 61),
                                             (10, "intraday", 601)])
def test_live_receipt_proves_why_primary_was_skipped(tmp_path, start, phase, age):
    local = timezone(timedelta(hours=8))
    now = datetime(2026, 12, 28, start, 31 if start == 9 else 1, tzinfo=local)

    def tick(primary):
        seconds = age if primary else 2
        observed = now - timedelta(seconds=seconds)
        source = "tencent" if primary else "akshare_sina"
        price = 99 if primary else 101
        return dict(symbol="600519", source=source, parsed_source=source, price=price, parsed_price=price,
                    host="qt.gtimg.cn" if primary else "hq.sinajs.cn", age_seconds=seconds,
                    raw_time=observed.strftime("%Y%m%d%H%M%S" if primary else "%Y-%m-%d %H:%M:%S"),
                    observed=observed.isoformat(), parsed_time=observed.isoformat(), received=now.isoformat(),
                    source_phase=phase if primary else "intraday", received_phase="intraday")

    def check(rows, **changes):
        (tmp_path / "providers.ndjson").write_text("\n".join(map(json.dumps, rows)))
        position = dict(price_provider="akshare_sina", price_available=True, price_stale=False,
                        price_source="realtime_quote", price_date="2026-12-28", last_price=101)
        position.update(changes)
        receipt = dict(start=now.timestamp() * 1000, end=now.timestamp() * 1000, positions={"600519": position})
        return quotes.check_providers(tmp_path, True, receipt)

    first, second = tick(True), tick(False)
    assert check([first, second]) == [first, second]
    assert check([second]) == [second]
    for rows in ([second, first], [first, first, second], [dict(first, parsed_price=101), second],
                 [dict(first, host="invalid"), second], [dict(first, received_phase="lunch_break"), second],
                 [first, dict(second, source_phase="premarket")], [first, dict(second, raw_time=first["raw_time"])]):
        with pytest.raises(ValueError):
            check(rows)
    if age <= 600:
        with pytest.raises(ValueError):
            check([dict(first, source_phase="intraday"), second])
    for changes in (dict(price_provider="tencent"), dict(last_price=99), dict(price_stale=True)):
        with pytest.raises(ValueError):
            check([first, second], **changes)


def _report(report, names, tag=None):
    suite = ElementTree.Element("testsuite", tests=str(len(names)))
    for name in names:
        case = ElementTree.SubElement(suite, "testcase", name=name)
        if tag:
            ElementTree.SubElement(case, tag)
    ElementTree.ElementTree(suite).write(report)


def test_rejects_missing_or_failed_browser_cases(tmp_path):
    report = tmp_path / "browser.xml"
    names = ("个人助手 · 持仓、确认重试、对账、日报、穿越告警、收件箱和 Codex 预览",
             "行情与账本 · 可信报价、日线顺序和换仓后的告警",
             "只读收件箱 · 窄屏本地模式不会接受配对码", "HTTPS 设备配对 · 只读提醒、重复兑换、撤销和退出")
    for invalid in [(), names[:2], names + names[:1], names[:2] + names[:1], ("", "", ""), ("a", "b", "c")]:
        _report(report, invalid)
        with pytest.raises(RuntimeError):
            launch.check_results(report)
    _report(report, names[::-1])
    launch.check_results(report)
    for tag in ("error", "failure", "skipped"):
        _report(report, names, tag)
        with pytest.raises(RuntimeError):
            launch.check_results(report)


def test_production_assets_only(tmp_path, monkeypatch):
    source, root = tmp_path / "src", tmp_path / "copy"
    web = source / "apps/dsa-web"
    monkeypatch.setattr(launch, "SOURCE", source)
    monkeypatch.setattr(launch, "WEB", web)
    for path in (source / "src/example.py", source / "api/app.py", web / "src/App.tsx",
                 source / ".env", source / "data/ledger.sqlite", source / "reports/report.html",
                 web / ".env.local", web / "public/.env", web / "node_modules/test.js"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("example")
    for path, _ in launch.files():
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture")
    launch.snapshot(root, 0)
    assert (root / "project/api/app.py").read_text() == "example"
    assert (root / "web/src/App.tsx").read_text() == "example"
    assert not list(root.rglob(".env*"))
    assert not list(root.rglob("ledger.sqlite"))
    assert not list(root.rglob("node_modules"))
    assert not list(root.rglob("reports"))


def test_isolates_user_configuration(monkeypatch, tmp_path):
    for key in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "CODEX_HOME", "ENV_FILE", "DATABASE_PATH",
                "FEISHU_WEBHOOK_URL", "DSA_WEB_SMOKE_PASSWORD", "VITE_API_URL", "PYTHONPATH"):
        monkeypatch.setenv(key, "private-value")
    env = launch.environment(tmp_path)
    assert all("private-value" not in val for val in env.values())
    assert env["ADMIN_ACCESS_MODE"] == "local"
    assert env["AGENT_EVENT_MONITOR_ENABLED"] == "false"
    assert Path(env["DATABASE_PATH"]).is_relative_to(tmp_path)
    assert Path(env["HOME"]).is_relative_to(tmp_path)


def test_receipt_must_match_verified_model(tmp_path, monkeypatch):
    receipt = dict(available=True, model_count=1, error_code=None,
                   model_source="thread", backend="codex_app_server", tool_count=0,
                   account_type="chatgpt", route="chatgpt_subscription", requested_model="gpt-test",
                   actual_model="gpt-test", turn_verified=True, isolation_verified=True,
                   raw="private test value")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs["env"]))
        return SimpleNamespace(stdout=json.dumps(receipt), returncode=0)

    monkeypatch.setattr(launch.subprocess, "run", fake_run)
    monkeypatch.setenv("OPENAI_API_KEY", "never-inherit")
    launch.codex(tmp_path)
    assert "private test value" not in (tmp_path / "subscription.log").read_text()
    assert str(tmp_path / "project/scripts/verify_codex_subscription.py") in calls[0][0]
    invalid_fields = dict(account_type="apiKey", route="unknown", isolation_verified=False,
                          model_source="unknown", backend="litellm", tool_count=1,
                          actual_model="gpt-other", turn_verified=False, error_code="timeout",
                          available=False, model_count=0)
    for key, invalid in invalid_fields.items():
        original = receipt[key]
        receipt[key] = invalid
        with pytest.raises(RuntimeError):
            launch.codex(tmp_path)
        receipt[key] = original
    assert len(calls) == len(invalid_fields) + 1
    assert all(cmd.count("--exercise") == 1 and "OPENAI_API_KEY" not in env for cmd, env in calls)


@pytest.mark.parametrize("success", [True, False])
def test_combined_acceptance_verifies_browser_before_spending_one_turn(tmp_path, monkeypatch, success):
    from contextlib import nullcontext

    order = []
    monkeypatch.setattr(launch.sys, "argv", ["accept_personal_agent.py", "--codex"])
    monkeypatch.setattr(launch.os, "umask", lambda _: 0)
    monkeypatch.setattr(launch.tempfile, "mkdtemp", lambda **_: str(tmp_path))
    monkeypatch.setattr(launch.socket, "socket", lambda: nullcontext(SimpleNamespace(bind=lambda _: None)))
    monkeypatch.setattr(launch, "snapshot", lambda *args: None)
    monkeypatch.setattr(launch, "setup", lambda *args: ["test"])
    monkeypatch.setattr(launch, "server", lambda *args: nullcontext(None))
    monkeypatch.setattr(launch, "run", lambda *args: order.append("browser"))
    monkeypatch.setattr(launch, "codex", lambda _: order.append("codex"))

    def verify(_):
        order.append("verify")
        if not success:
            raise RuntimeError("incomplete report")

    monkeypatch.setattr(launch, "check_results", verify)
    monkeypatch.setattr(launch, "check_device_receipt", lambda _, **kw: order.append(kw))
    assert launch.main() == (0 if success else 1)
    assert order == ["browser", "verify"] + ([{"headless": False, "visible_blur": False}, "codex"] if success else [])
    state = json.loads((tmp_path / "status.json").read_text())
    assert state["codex"] == ("passed" if success else "not_run")


def test_focus_case_cannot_enable_codex_or_override_default_visibility(tmp_path, monkeypatch):
    monkeypatch.setenv("DSA_DEVICE_VISIBLE_BLUR", "1")
    assert "DSA_DEVICE_VISIBLE_BLUR" not in launch.environment(tmp_path)
    monkeypatch.setattr(launch.sys, "argv", ["accept_personal_agent.py", "--device-focus", "--codex"])
    with pytest.raises(SystemExit) as rejected:
        launch.main()
    assert rejected.value.code == 2


@pytest.mark.parametrize("flag", ["--device-focus", "--codex", "--preflight", "--keep-open"])
def test_headless_supplement_runs_separately(monkeypatch, flag):
    monkeypatch.setattr(launch.sys, "argv", ["accept_personal_agent.py", "--device-hidden-headless", flag])
    with pytest.raises(SystemExit) as rejected:
        launch.main()
    assert rejected.value.code == 2


@pytest.mark.parametrize("mode, visible", [("headed", True), ("headed", False), ("headless", False)])
def test_tab_receipts_cannot_substitute_for_each_other(tmp_path, mode, visible):
    report = tmp_path / "browser.xml"
    case = ElementTree.Element("testcase", name="HTTPS 设备配对 · 测试")
    output = ElementTree.SubElement(case, "system-out")
    lines = [f"Device browser: chrome 159.0.8154.113 {mode}",
             ("Visible unfocused" if visible else "Hidden") + " Chrome tab verified: success",
             "Revoked " + ("unfocused" if visible else "hidden") + " device: success",
             "Foreground resume: success",
             "Notice ownership: second tab blocked, opt-out and tab close released ownership, no replay.",
             "Mobile touch emulation: host paired, single redemption 200, zero reads while away, resume 200.",
             "Mobile touch emulation: replay refused, tapped sign-out, browser refresh 401."]
    prompt = "Native notification request blurred the visible inbox."
    if mode == "headed":
        lines.append(prompt)

    def verify(contents, headless=mode == "headless", blur=visible):
        output.text = "\n".join(contents)
        ElementTree.ElementTree(case).write(report)
        launch.check_device_receipt(report, headless=headless, visible_blur=blur)

    verify(lines)
    with pytest.raises(RuntimeError):
        verify(lines, headless=mode != "headless")
    with pytest.raises(RuntimeError):
        verify(lines, blur=not visible)
    for i in range(len(lines)):
        with pytest.raises(RuntimeError):
            verify(lines[:i] + lines[i + 1:])
    with pytest.raises(RuntimeError):
        verify(lines + [lines[1]])
    with pytest.raises(RuntimeError):
        verify([s.replace("redemption 200", "redemption aborted") for s in lines])
    with pytest.raises(RuntimeError):
        verify(lines + [prompt])


def test_refuse_incomplete_cloud_file(tmp_path, monkeypatch):
    file = tmp_path / "sample.py"
    file.write_bytes(b"\x00" * 500)
    monkeypatch.setattr(launch, "SOURCE", tmp_path)
    monkeypatch.setattr(launch, "files", lambda: [(file, Path("project/sample.py"))])
    with pytest.raises(RuntimeError, match="源文件不可用"):
        launch.snapshot(tmp_path / "copy", 0)
    assert not (tmp_path / "copy/project/sample.py").exists()


def test_existing_service_is_never_adopted(tmp_path, monkeypatch):
    class InUse:
        def bind(self, addr):
            raise OSError("port in use")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(launch.socket, "socket", InUse)
    monkeypatch.setattr(launch.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected launch"))
    with pytest.raises(OSError, match="port in use"):
        with launch.server(tmp_path, {}):
            pytest.fail("unexpected connection")


def test_occupied_port_never_spends_subscription_turn(tmp_path, monkeypatch):
    from contextlib import nullcontext

    def occupied(_address):
        raise OSError("address already in use")

    monkeypatch.setattr(launch.sys, "argv", ["accept_personal_agent.py", "--codex"])
    monkeypatch.setattr(launch.os, "umask", lambda _: 0)
    monkeypatch.setattr(launch.tempfile, "mkdtemp", lambda **_: str(tmp_path))
    monkeypatch.setattr(launch.socket, "socket", lambda: nullcontext(SimpleNamespace(bind=occupied)))
    monkeypatch.setattr(launch, "codex", lambda _: pytest.fail("unexpected subscription request"))
    assert launch.main() == 1
    assert json.loads((tmp_path / "status.json").read_text()) == {
        "browser": "not_run", "codex": "not_run", "preflight": "failed",
    }
