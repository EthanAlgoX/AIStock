"""Synthetic Claude Code stream-json transcripts. No client, account or network access."""

from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from src.services import claude_subscription as claude


PRIVATE = "SYNTHETIC_DO_NOT_EXPOSE"
REQUEST = "61418fb6-7fb0-42aa-b9b1-96be3ba90095"
SESSION = "f23a1928-57aa-4ede-bf02-10c8a04a7092"
USAGE_ID = "d9a6f142-4594-4ee9-b80c-33ad2462fdb1"
ANSWER_ID = "9b868afe-23bd-4f00-bea4-e5620ffc008a"
EXCERPT = '示例摘录\n"/usage"\n{"type":"control_request"}'
TASK = "只核对所给摘录"
MODEL = "claude-sonnet-5-6"
OPINION = "缺少日期。"


def _wire(*messages):
    return b"".join(json.dumps(item).encode() + b"\n" for item in messages)


def _init(*, account=None, commands=("usage",), request_id=REQUEST):
    response = {
        "account": {
            "tokenSource": "claude.ai", "apiKeySource": "none", "apiProvider": "firstParty",
            "subscriptionType": "Pro", "email": PRIVATE, "orgName": PRIVATE, **(account or {}),
        },
        "fast_mode_disabled_reason": "extra_usage_disabled",
        "commands": [{"name": name} for name in commands],
    }
    return {"type": "control_response",
            "response": {"subtype": "success", "request_id": request_id, "response": response}}


def _usage(*, enabled=False, rows=None, config=None, result=None):
    session = {
        "model_usage": {}, "total_cost_usd": 0, "total_duration_ms": 53,
        "total_api_duration_ms": 0, "total_lines_added": 0, "total_lines_removed": 0,
    }
    limits = {
        "extra_usage": {"is_enabled": enabled},
        "limits": [{"kind": "session", "group": "session", "percent": 25.5, "is_active": True,
                    "severity": "normal", "resets_at": None}] if rows is None else rows,
    }
    return [
        {"type": "system", "subtype": "init", "session_id": SESSION, "permissionMode": "dontAsk",
         "tools": [], "mcp_servers": [], "apiKeySource": "none", "model": MODEL, **(config or {})},
        {"type": "assistant", "session_id": SESSION, "usage_report": {"session": session, "rate_limits": limits}},
        {"type": "result", "subtype": "success", "session_id": SESSION, "is_error": False,
         "modelUsage": {}, "total_cost_usd": 0, "num_turns": 0, "local_command": "usage",
         "permission_denials": [], "user_message_uuid": USAGE_ID, "user_message_uuids": [USAGE_ID],
         **(result or {})},
    ]


def _answer():
    return [
        {"type": "assistant", "session_id": SESSION,
         "message": {"role": "assistant", "model": MODEL, "content": [{"type": "text", "text": OPINION}]}},
        {"type": "result", "session_id": SESSION, "subtype": "success", "is_error": False,
         "permission_denials": [], "user_message_uuid": ANSWER_ID, "user_message_uuids": [ANSWER_ID],
         "num_turns": 1, "modelUsage": {MODEL: {"inputTokens": 50, "outputTokens": 10}}, "result": OPINION},
    ]


@pytest.fixture
def cli(monkeypatch, tmp_path):
    # Replace both subprocess boundaries even for tests expecting a refusal before launch.
    run, popen = Mock(), MagicMock()
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(claude.sys, "platform", "darwin")
    monkeypatch.setattr(claude, "uuid4", Mock(side_effect=[REQUEST, USAGE_ID, ANSWER_ID]))
    monkeypatch.setattr(claude.clients, "_trusted", Mock(return_value=True))
    path = tmp_path.resolve() / "claude"
    path.touch()
    install = claude.clients._ClaudeInstall(path, "2.1.357", claude.clients._identity(path))
    probe = Mock(return_value=({"may_check_usage": True, "subscription_verified": True}, install))
    monkeypatch.setattr(claude.clients, "_probe_claude", probe)
    folder = str(tmp_path.resolve())
    monkeypatch.setattr(claude, "tempfile", SimpleNamespace(TemporaryDirectory=lambda **kw: nullcontext(folder)))
    monkeypatch.setattr(claude.os, "environ", {
        "HOME": folder, "ANTHROPIC_API_KEY": PRIVATE, "ANTHROPIC_AUTH_TOKEN": PRIVATE,
        "CLAUDE_CODE_OAUTH_TOKEN": PRIVATE, "ANTHROPIC_BASE_URL": PRIVATE, "HTTPS_PROXY": PRIVATE,
        "ANTHROPIC_CONFIG_DIR": PRIVATE, "ANTHROPIC_PROFILE": PRIVATE, "CLAUDE_CONFIG_DIR": PRIVATE,
    })
    process = popen.return_value.__enter__.return_value
    process.poll.return_value = None
    sent = []
    process.stdin.write.side_effect = lambda raw: sent.append(json.loads(raw))
    selector = MagicMock()
    selector.select.side_effect = lambda timeout: [True] if timeout else []
    selectors = SimpleNamespace(DefaultSelector=lambda: nullcontext(selector), EVENT_READ=1)
    monkeypatch.setattr(claude, "selectors", selectors)
    read = Mock(return_value=b"")
    monkeypatch.setattr(claude, "os", SimpleNamespace(read=read))
    return SimpleNamespace(run=run, popen=popen, process=process, probe=probe, install=install, sent=sent, read=read,
                           selector=selector, before=Mock(), cancel=Event(), folder=folder)


def _offline(cli, *messages, isolated=True):
    cli.run.return_value.stdout = _wire(*messages)
    return claude.offline_initialize(time.monotonic() + 10, cli.install, isolated=isolated)


def _review(cli, *messages):
    # A real peer only sends the answer after the second user input.
    boundary = next((i + 1 for i, item in enumerate(messages)
                     if item.get("type") == "result" and item.get("local_command") == "usage"), len(messages))
    if boundary < len(messages) and messages[boundary].get("type") == "command_lifecycle":
        boundary += 1
    cli.read.side_effect = [_wire(*messages[:boundary]), _wire(*messages[boundary:]), b""]
    return claude.review_once(EXCERPT, TASK, cli.cancel, cli.before)


def _assert_empty_console_profiles(cli, env):
    path = Path(env["ANTHROPIC_CONFIG_DIR"])
    assert path == Path(cli.folder) / "ant-profile"
    assert path.is_dir() and not path.is_symlink() and not any(path.iterdir())
    assert "CLAUDE_CONFIG_DIR" not in env and "ANTHROPIC_PROFILE" not in env
    assert env["HOME"] == cli.folder


@pytest.mark.parametrize("link", [False, True])
def test_existing_or_redirected_console_profiles_block_startup(cli, link):
    path = Path(cli.folder) / "ant-profile"
    if link:
        path.symlink_to(Path(cli.folder), target_is_directory=True)
    else:
        path.mkdir()
        (path / "default").touch()
    with pytest.raises(claude.Refused, match="^probe_failed$"):
        _review(cli, _init(), *_usage(), *_answer())
    cli.popen.assert_not_called()
    cli.before.assert_not_called()


@pytest.mark.parametrize("account, credential, verified", [
    ({}, "claude_ai", True),
    ({"tokenSource": "ANTHROPIC_AUTH_TOKEN"}, "auth_token", False),
    ({"tokenSource": "apiKeyHelper"}, "api_key", False),
    ({"tokenSource": "ANTHROPIC_API_KEY"}, "api_key", False),
    ({"apiKeySource": "ANTHROPIC_API_KEY"}, "api_key", False),
    ({"tokenSource": "none"}, "none", False),
    ({"tokenSource": PRIVATE}, "other", False),
    ({"apiProvider": PRIVATE}, "claude_ai", False),
    ({"subscriptionType": PRIVATE}, "claude_ai", False),
    ({"subscriptionType": "Enterprise"}, "claude_ai", False),
])
def test_initialize_reports_only_effective_credential_and_plan_evidence(cli, account, credential, verified):
    assert _offline(cli, _init(account=account)) == {
        "verified": True, "credential": credential, "plan_verified": verified,
        "extra_usage_disabled": verified, "usage_command": True,
    }
    cli.popen.assert_not_called()


@pytest.mark.parametrize("isolated", [False, True])
def test_offline_initialize_cannot_send_a_user_message_or_connect(cli, isolated):
    _offline(cli, {"type": "system", "text": PRIVATE}, _init(), isolated=isolated)
    cli.run.assert_called_once()
    command, options = cli.run.call_args.args[0], cli.run.call_args.kwargs
    assert command[:2] == ["/usr/bin/sandbox-exec", "-p"]
    for rule in ("(deny network*)", "(deny file-write*)", "(deny process-fork)", "(deny process-exec)"):
        assert rule in command[2]
    assert command[3:5] == [str(cli.install.path), "--safe-mode"]
    assert ("--restricted" in command) is isolated
    assert options["cwd"] == cli.folder and options["stderr"] == subprocess.DEVNULL
    assert options["env"]["CLAUDE_CODE_MAX_RETRIES"] == "0"
    assert options["env"]["CLAUDE_CODE_RETRY_WATCHDOG"] == "0"
    assert options["env"]["CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK"] == "1"
    assert options["env"]["CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK"] == "1"
    _assert_empty_console_profiles(cli, options["env"])
    assert 0 < options["timeout"] <= 10
    assert PRIVATE not in repr(cli.run.call_args)
    assert json.loads(options["input"]) == {
        "type": "control_request", "request_id": REQUEST,
        "request": {"subtype": "initialize", "hooks": {}, "sdkMcpServers": []},
    }


@pytest.mark.parametrize("events", [
    [], [_init(request_id="unexpected")], [_init(), _init()], [_init(), {"type": "assistant", "message": PRIVATE}],
])
def test_no_missing_replayed_or_unrelated_control_response(cli, events):
    with pytest.raises(claude.Refused, match="^probe_failed$"):
        _offline(cli, *events)


def test_offline_refusal_never_starts_an_online_session(cli):
    cli.probe.return_value = ({"may_check_usage": False, "error_code": "claude_login_unverified"}, None)
    with pytest.raises(claude.Refused):
        claude.check_usage()
    with pytest.raises(claude.Refused):
        _review(cli, _init(), *_usage(), *_answer())
    cli.popen.assert_not_called()
    cli.before.assert_not_called()


def test_managed_key_blocks_both_preflight_and_actual_review_without_starting_sdk(cli):
    cli.probe.return_value = ({"may_check_usage": False, "error_code": "api_key_detected"}, None)
    with pytest.raises(claude.Refused, match="api_key_detected"):
        claude.check_usage()
    with pytest.raises(claude.Refused, match="api_key_detected"):
        _review(cli, _init(), *_usage(), *_answer())
    assert cli.probe.call_count == 2
    assert all(call.kwargs == {"check_local": True} for call in cli.probe.call_args_list)
    cli.popen.assert_not_called()
    cli.before.assert_not_called()


def test_replaced_installation_is_not_started_even_with_a_passing_signature(cli):
    cli.install.path.write_bytes(b"changed during the check")
    with pytest.raises(claude.clients._InstallRejected):
        _review(cli, _init(), *_usage(), *_answer())
    cli.popen.assert_not_called()
    cli.before.assert_not_called()


@pytest.mark.parametrize("control", [
    _init(commands=()), _init(commands=("usage", "usage")), _init(account={"tokenSource": "ANTHROPIC_AUTH_TOKEN"}),
    _init(account={"subscriptionType": "Enterprise"}),
])
def test_recheck_credential_and_builtin_command_before_even_sending_usage(cli, control):
    with pytest.raises(claude.Refused):
        _review(cli, control, *_usage(), *_answer())
    assert [frame["type"] for frame in cli.sent] == ["control_request"]
    cli.before.assert_not_called()


@pytest.mark.parametrize("options, reason", [
    ({"enabled": True}, "extra_usage_enabled"),
    ({"enabled": 0}, "usage_unavailable"),
    ({"enabled": None}, "usage_unavailable"),
    ({"rows": []}, "usage_unavailable"),
    ({"rows": [None]}, "usage_unavailable"),
    ({"rows": [{"is_active": False, "percent": 100}, {"percent": 1}]}, "quota_exhausted"),
    ({"rows": [{"is_active": True, "percent": True}]}, "usage_unavailable"),
    ({"rows": [{"is_active": True, "percent": -1}]}, "usage_unavailable"),
    ({"rows": [{"is_active": True, "percent": 100}]}, "quota_exhausted"),
    ({"rows": [{"percent": 10}]}, "usage_unavailable"),
    ({"rows": [{"percent": 10, "resets_at": "2000-01-01T00:00:00Z"}]}, "usage_unavailable"),
    ({"rows": [{"percent": 10, "resets_at": "2999-01-01T00:00:00"}]}, "usage_unavailable"),
    ({"rows": [{"percent": 10, "resets_at": False}]}, "usage_unavailable"),
    ({"rows": [{"percent": 10, "resets_at": None},
               {"percent": 2, "is_active": False, "resets_at": "2000-01-01T08:00:00+08:00"}]}, "usage_unavailable"),
    ({"config": {"tools": ["Bash"]}}, "isolation_unverified"),
    ({"config": {"mcp_servers": [{"name": PRIVATE}]}}, "isolation_unverified"),
    ({"config": {"apiKeySource": PRIVATE}}, "isolation_unverified"),
    ({"config": {"permissionMode": "default"}}, "isolation_unverified"),
    ({"config": {"model": "claude-fable-5-2"}}, "isolation_unverified"),
    ({"config": {"model": None}}, "isolation_unverified"),
    ({"config": {"session_id": 42}}, "isolation_unverified"),
    ({"result": {"session_id": PRIVATE}}, "usage_unavailable"),
    ({"result": {"credential_expires_at": "2001-01-02T00:00:00Z"}}, "usage_unavailable"),
    ({"result": {"credential_expires_at": PRIVATE}}, "usage_unavailable"),
    ({"result": {"modelUsage": {MODEL: {}}}}, "usage_unavailable"),
    ({"result": {"usage": {"speed": "fast"}}}, "usage_unavailable"),
    ({"result": {"usage": {"server_tool_use": {"web_search_requests": 1}}}}, "usage_unavailable"),
    ({"result": {"usage": {"output_tokens": 10}}}, "usage_unavailable"),
    ({"result": {"total_cost_usd": 0.01}}, "usage_unavailable"),
    ({"result": {"total_cost_usd": False}}, "usage_unavailable"),
    ({"result": {"num_turns": 1}}, "usage_unavailable"),
    ({"result": {"num_turns": False}}, "usage_unavailable"),
    ({"result": {"local_command": "other"}}, "usage_unavailable"),
    ({"result": {"user_message_uuid": ANSWER_ID}}, "usage_unavailable"),
    ({"result": {"user_message_uuids": [USAGE_ID, ANSWER_ID]}}, "usage_unavailable"),
    ({"result": {"request_sent_wall_ms": 100}}, "usage_unavailable"),
    ({"result": {"permission_denials": [{}]}}, "usage_unavailable"),
    ({"config": {"fast_mode_state": "cooldown"}}, "extra_usage_enabled"),
    ({"result": {"fast_mode_state": "on"}}, "extra_usage_enabled"),
])
def test_no_excerpt_until_usage_and_isolation_are_proven(cli, options, reason):
    with pytest.raises(claude.Refused, match=f"^{reason}$"):
        _review(cli, _init(), *_usage(**options), *_answer())
    assert [frame["message"]["content"] for frame in cli.sent if frame["type"] == "user"] == ["/usage"]
    cli.before.assert_not_called()
    cli.process.terminate.assert_called_once()


@pytest.mark.parametrize("session", [
    None, [], {}, {"model_usage": {}}, {"total_cost_usd": 0},
    {"model_usage": {MODEL: {"inputTokens": 1}}, "total_cost_usd": 0},
    {"model_usage": [], "total_cost_usd": 0},
    {"model_usage": {}, "total_cost_usd": 0.01},
    {"model_usage": {}, "total_cost_usd": False},
])
def test_usage_report_must_corroborate_the_empty_result_ledger(cli, session):
    config, report, result = _usage()
    if session is None:
        del report["usage_report"]["session"]
    else:
        report["usage_report"]["session"] = session
    with pytest.raises(claude.Refused, match="^usage_unavailable$"):
        _review(cli, _init(), config, report, result, *_answer())
    assert [frame["message"]["content"] for frame in cli.sent if frame["type"] == "user"] == ["/usage"]
    cli.before.assert_not_called()
    cli.popen.assert_called_once()


@pytest.mark.parametrize("info, reason", [
    ({"status": "rejected"}, "quota_exhausted"),
    ({"status": "allowed", "errorCode": "credits_required"}, "quota_exhausted"),
    ({"status": "allowed_warning", "overageEnabled": True}, "extra_usage_enabled"),
    ({"status": "allowed", "isUsingOverage": True}, "extra_usage_enabled"),
    ({"status": "allowed_warning", "overageEnabled": 0}, "usage_unavailable"),
    ({"status": "unknown"}, "usage_unavailable"),
    (None, "usage_unavailable"),
])
@pytest.mark.parametrize("phase", ["preflight", "response"])
def test_reject_conflicting_credit_event_without_retry(cli, info, reason, phase):
    event = {"type": "rate_limit_event", "session_id": SESSION, "rate_limit_info": info}
    usage = _usage()
    answer = _answer()
    if phase == "preflight":
        usage.insert(-1, event)
    else:
        answer.insert(-1, event)
        reason = "unverified_review"
    with pytest.raises(claude.Refused, match=f"^{reason}$"):
        _review(cli, _init(), *usage, *answer)
    assert cli.before.call_count == int(phase == "response")
    assert len(cli.sent) == (2 if phase == "preflight" else 3)
    cli.popen.assert_called_once()


def test_display_selection_is_optional_and_benign_warning_does_not_replace_report(cli):
    event = {"type": "rate_limit_event", "session_id": SESSION,
             "rate_limit_info": {"status": "allowed_warning", "overageEnabled": False}}
    config, report, result = _usage(rows=[
        {"kind": "session", "percent": 90, "is_active": False, "resets_at": "2999-07-01T07:30:00.123+08:00"},
        {"kind": "weekly_all", "percent": 15, "resets_at": None},
    ])
    verified = _review(cli, _init(), config, event, report, result, event, *_answer())
    assert verified["opinion"] == OPINION
    cli.before.assert_called_once()


@pytest.mark.parametrize("fault", ["wrong_command", "wrong_session", "out_of_order", "late_duplicate"])
def test_lifecycle_cannot_mix_the_local_usage_command_and_excerpt(cli, fault):
    lifecycle = {"type": "command_lifecycle", "session_id": SESSION, "command_uuid": USAGE_ID}
    queued = {**lifecycle, "state": "queued"}
    started = {**lifecycle, "state": "started"}
    completed = {**lifecycle, "state": "completed"}
    if fault == "wrong_command":
        completed["command_uuid"] = ANSWER_ID
    elif fault == "wrong_session":
        completed["session_id"] = PRIVATE
    elif fault == "out_of_order":
        queued, started = started, queued
    else:
        completed["state"] = "started"
    with pytest.raises(claude.Refused, match="^usage_unavailable$"):
        _review(cli, _init(), queued, started, *_usage(), completed, *_answer())
    cli.before.assert_not_called()
    assert len(cli.sent) == 2


def test_fast_mode_cannot_fall_back_to_usage_credits(cli):
    control = _init()
    control["response"]["response"]["fast_mode_state"] = "cooldown"
    with pytest.raises(claude.Refused, match="^extra_usage_enabled$"):
        _review(cli, control, *_usage(), *_answer())
    assert [frame["type"] for frame in cli.sent] == ["control_request"]
    cli.before.assert_not_called()


def _meter(kind, percent, **extra):
    return {"kind": kind, "percent": percent, "resets_at": None, **extra}


@pytest.mark.parametrize("buffered", [True, False])
def test_pending_frame_at_end_of_usage_blocks_before_commit(cli, buffered):
    late = {"type": "rate_limit_event", "session_id": SESSION, "rate_limit_info": {"overageEnabled": True}}
    first = _wire(_init(), *_usage())
    cli.read.side_effect = [first + _wire(late)] if buffered else [first, _wire(late)]
    if not buffered:
        cli.selector.select.side_effect = lambda timeout: [True]
    with pytest.raises(claude.Refused, match="^usage_unavailable$"):
        claude.review_once(EXCERPT, TASK, cli.cancel, cli.before)
    cli.before.assert_not_called()
    assert len(cli.sent) == 2


def test_conflicting_general_limits_are_not_authorization(cli):
    rows = [_meter("session", 10), _meter("session", 50)]
    with pytest.raises(claude.Refused, match="^usage_unavailable$"):
        _review(cli, _init(), *_usage(rows=rows))
    cli.before.assert_not_called()


def test_fable_only_limit_does_not_disable_a_verified_sonnet_session(cli):
    rows = [_meter("session", 20), _meter("weekly_all", 55),
            _meter("weekly_scoped", 100, scope={"model": {"display_name": "Claude Fable 5"}, "surface": None})]
    receipt = _review(cli, _init(), *_usage(rows=rows), *_answer())
    assert receipt["model"] == MODEL
    command = cli.popen.call_args.args[0]
    assert command[command.index("--model") + 1] == "sonnet"


@pytest.mark.parametrize("row", [
    _meter("weekly_all", 100, scope={"model": {"display_name": "Fable"}}),
    _meter("weekly_scoped", 100, scope={"model": {"display_name": "Sonnet"}}),
    _meter("weekly_scoped", 100, scope={"model": {"display_name": "Fable and Sonnet"}}),
    _meter("weekly_scoped", 100, scope={"model": {"display_name": "Fable"}, "surface": {"display_name": "Code"}}),
    _meter("weekly_scoped", 100),
])
def test_ambiguous_and_applicable_meters_still_block_sonnet(cli, row):
    with pytest.raises(claude.Refused, match="^quota_exhausted$"):
        _review(cli, _init(), *_usage(rows=[_meter("session", 5), _meter("weekly_all", 9), row]), *_answer())
    cli.before.assert_not_called()


def test_no_permission_from_an_unrelated_meter_alone(cli):
    rows = [_meter("weekly_scoped", 10, scope={"model": {"display_name": "Fable"}})]
    with pytest.raises(claude.Refused, match="^usage_unavailable$"):
        _review(cli, _init(), *_usage(rows=rows), *_answer())
    cli.before.assert_not_called()


def test_review_cannot_switch_models_after_checking_usage(cli):
    assistant, result = _answer()
    switched = "claude-sonnet-4-6"
    assistant["message"]["model"] = switched
    result["modelUsage"] = {switched: {}}
    with pytest.raises(claude.Refused, match="^unverified_review$"):
        _review(cli, _init(), *_usage(), assistant, result)


def test_cannot_transfer_a_usage_report_to_another_session(cli):
    config, report, result = _usage()
    with pytest.raises(claude.Refused, match="^isolation_unverified$"):
        _review(cli, _init(), config, report, {**config, "session_id": "next"}, {**result, "session_id": "next"})
    cli.before.assert_not_called()
    assert len(cli.sent) == 2


@pytest.mark.parametrize("unsafe", [False, True], ids=["duplicate-init", "tools-before-control"])
def test_cannot_hide_an_early_system_init_before_the_control_response(cli, unsafe):
    early = _usage(config={"tools": ["Bash"]} if unsafe else {})[0]
    with pytest.raises(claude.Refused, match="^isolation_unverified$"):
        _review(cli, early, _init(), *_usage(), *_answer())
    cli.before.assert_not_called()
    if unsafe:
        assert [frame["type"] for frame in cli.sent] == ["control_request"]


def test_early_system_init_binds_the_following_usage_and_review(cli):
    config, report, result = _usage()
    assistant, answer = _answer()
    assistant["message"]["usage"] = {"server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0}}
    answer["modelUsage"][MODEL]["webSearchRequests"] = 0

    def transcript():
        assert [frame["type"] for frame in cli.sent] == ["control_request"]
        yield _wire(config, _init())
        assert cli.sent[-1]["message"]["content"] == "/usage"
        yield _wire(report, result)
        assert json.loads(cli.sent[-1]["message"]["content"])["excerpt"] == EXCERPT
        yield _wire(assistant, answer)

    cli.read.side_effect = transcript()
    receipt = claude.review_once(EXCERPT, TASK, cli.cancel, cli.before)
    assert receipt["opinion"] == OPINION and receipt["tool_count"] == 0
    cli.before.assert_called_once_with()
    assert len(cli.sent) == 3


def test_a_usage_only_check_cannot_authorize_the_next_process(cli, monkeypatch):
    monkeypatch.setattr(claude, "uuid4", Mock(side_effect=[REQUEST, USAGE_ID, REQUEST, USAGE_ID]))
    cli.read.side_effect = [_wire(_init(), *_usage()), b""]
    claude.check_usage()
    with pytest.raises(claude.Refused, match="^extra_usage_enabled$"):
        _review(cli, _init(), *_usage(enabled=True))
    assert cli.popen.call_count == 2
    assert [frame["message"]["content"] for frame in cli.sent if frame["type"] == "user"] == ["/usage", "/usage"]
    cli.before.assert_not_called()


def test_one_verified_turn_sends_one_json_excerpt_without_tools(cli):
    def at_commit():
        assert len(cli.sent) == 2
        assert cli.sent[-1]["message"]["content"] == "/usage"

    cli.before.side_effect = at_commit
    assert _review(cli, _init(), *_usage(), *_answer()) == {
        "route": "claude_subscription", "model": MODEL, "opinion": OPINION, "tool_count": 0,
        "isolation_verified": True, "extra_usage_disabled": True,
    }
    cli.before.assert_called_once_with()
    cli.popen.assert_called_once()
    env = cli.popen.call_args.kwargs["env"]
    _assert_empty_console_profiles(cli, env)
    assert env["CLAUDE_CODE_MAX_RETRIES"] == env["CLAUDE_CODE_RETRY_WATCHDOG"] == "0"
    assert env["CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK"] == env["CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK"] == "1"
    command = cli.popen.call_args.args[0]
    assert command[3] == str(cli.install.path) and f'(literal "{cli.install.path}")' in command[2]
    for flag in ("--restricted", "--strict-mcp-config", "--no-chrome", "--no-session-persistence"):
        assert flag in command
    for flag, value in (("--tools", ""), ("--disallowedTools", "mcp__*"), ("--setting-sources", ""), ("--max-turns", "1"),
                        ("--permission-mode", "dontAsk")):
        assert command[command.index(flag) + 1] == value
    assert json.loads(command[command.index("--settings") + 1])["disableAllHooks"] is True
    assert "示例摘录" not in repr(cli.popen.call_args) and PRIVATE not in repr(cli.popen.call_args)
    control, usage, user = cli.sent
    assert control["type"] == "control_request" and usage["message"]["content"] == "/usage"
    assert json.loads(user["message"]["content"]) == {"instructions": TASK, "excerpt": EXCERPT}
    cli.process.terminate.assert_called_once()


@pytest.mark.parametrize("expiry", [None, "2099-11-23T17:04:11.000Z"])
def test_null_or_future_expiry_cannot_replace_a_usage_report(cli, expiry):
    config, report, result = _usage(result={"credential_expires_at": expiry})
    report["usage_report"]["rate_limits"] = None
    with pytest.raises(claude.Refused, match="^usage_unavailable$"):
        _review(cli, _init(), config, report, result, *_answer())
    cli.before.assert_not_called()


@pytest.mark.parametrize("bad", [
    {"local_command": "usage"}, {"user_message_uuid": USAGE_ID}, {"user_message_uuid": None},
    {"credential_expires_at": "2001-01-02T00:00:00Z"}, {"credential_expires_at": PRIVATE},
    {"fast_mode_state": "cooldown"}, {"usage": {"speed": "fast"}},
    {"user_message_uuids": [USAGE_ID, ANSWER_ID]}, {"permission_denials": [{}]}, {"api_error_status": 402},
    {"is_error": True}, {"session_id": PRIVATE}, {"num_turns": 2}, {"num_turns": True}, {"result": ""},
    {"result": PRIVATE}, {"modelUsage": [MODEL]}, {"modelUsage": {MODEL: {}, "other": {}}},
    {"modelUsage": {MODEL: None}}, {"modelUsage": {MODEL: {"webSearchRequests": 1}}},
    {"modelUsage": {MODEL: {}}}, {"modelUsage": {MODEL: {"outputTokens": True}}},
    {"modelUsage": {MODEL: {"outputTokens": 0}}},
])
def test_abnormal_results_cannot_be_verified_or_retried(cli, bad):
    assistant, result = _answer()
    with pytest.raises(claude.Refused, match="^unverified_review$"):
        _review(cli, _init(), *_usage(), assistant, {**result, **bad})
    assert len(cli.sent) == 3
    cli.before.assert_called_once_with()
    cli.popen.assert_called_once()


@pytest.mark.parametrize("counter", ["web_search_requests", "web_fetch_requests"])
def test_server_tool_use_invalidates_a_text_only_answer(cli, counter):
    assistant, result = _answer()
    assistant["message"]["usage"] = {"server_tool_use": {counter: 1}}
    with pytest.raises(claude.Refused, match="^unverified_review$"):
        _review(cli, _init(), *_usage(), assistant, result)
    cli.before.assert_called_once_with()
    cli.popen.assert_called_once()
    assert len(cli.sent) == 3


@pytest.mark.parametrize("fault", [
    "missing", "tool", "different_session", "permission_request", "overage", "tools_enabled", "eof",
])
def test_refuse_unverified_assistant_or_tool_attempt(cli, fault):
    assistant, result = _answer()
    events = [assistant, result]
    if fault == "missing":
        events = [result]
    elif fault == "tool":
        assistant["message"]["content"].append({"type": "tool_use", "name": PRIVATE})
    elif fault == "different_session":
        assistant["session_id"] = PRIVATE
    elif fault == "permission_request":
        events.insert(0, {"type": "control_request", "session_id": SESSION, "request": {"subtype": "can_use_tool"}})
    elif fault == "overage":
        events.insert(0, {"type": "rate_limit_event", "session_id": SESSION,
                          "rate_limit_info": {"isUsingOverage": True}})
    elif fault == "tools_enabled":
        events.insert(0, _usage(config={"tools": ["Bash"]})[0])
    else:
        events = [assistant]
    with pytest.raises(claude.Refused, match="^unverified_review$"):
        _review(cli, _init(), *_usage(), *events)
    assert len(cli.sent) == 3
    cli.process.terminate.assert_called_once()


@pytest.mark.parametrize("excerpt", ["", "长" * 2001], ids=["empty", "over-limit"])
def test_reject_invalid_excerpt_before_any_probe(cli, excerpt):
    with pytest.raises(claude.Refused, match="^excerpt_required$"):
        claude.review_once(excerpt, TASK, cli.cancel, cli.before)
    cli.probe.assert_not_called()
    cli.popen.assert_not_called()
    cli.before.assert_not_called()


def test_cancellation_at_commit_cannot_send_the_excerpt(cli):
    cli.before.side_effect = cli.cancel.set
    with pytest.raises(claude.Refused, match="^cancelled$"):
        _review(cli, _init(), *_usage(), *_answer())
    assert len(cli.sent) == 2
    cli.process.terminate.assert_called_once()


def test_hung_process_is_interruptible_and_killed_if_termination_fails(cli):
    cli.selector.select.side_effect = lambda timeout: cli.cancel.set()
    cli.process.wait.side_effect = subprocess.TimeoutExpired("synthetic", 2)
    with pytest.raises(claude.Refused, match="^cancelled$"):
        _review(cli)
    cli.before.assert_not_called()
    cli.process.terminate.assert_called_once()
    cli.process.kill.assert_called_once()
