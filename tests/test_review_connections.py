"""Review client diagnostics never launch an interactive or inference session."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from src.services import review_connections as review


_FIELDS = {
    "target", "detected", "version", "login", "isolated_login", "subscription_verified",
    "metering_locked", "isolation_verified", "available", "error_code",
}
_SECRET = "PRIVATE_DO_NOT_RETURN"


def _result(output=b"", code=0):
    return subprocess.CompletedProcess([], code, stdout=output)


def _auth(method, plan=None, provider="firstParty", key=None, **fields):
    return _result(json.dumps({
        "loggedIn": method != "none",
        "authMethod": method,
        "apiProvider": provider,
        "subscriptionType": plan,
        "apiKeySource": key,
        "email": _SECRET,
        "configDirectory": _SECRET,
        "token": _SECRET,
        "available": True,
        "metering_locked": True,
        "isolation_verified": True,
        **fields,
    }).encode(), int(method == "none"))


def _probe(target="claude_code"):
    data = review.probe_review_connection(target)
    assert _FIELDS <= set(data) <= _FIELDS | {"clients", "may_check_usage", "handshake", "isolated_handshake"}
    assert data["target"] == target
    assert data["available"] is data["isolation_verified"] is data["metering_locked"] is False
    assert _SECRET not in json.dumps(data)
    return data


@pytest.fixture
def run(monkeypatch, tmp_path):
    base = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(base))
    binary = base / "@anthropic-ai/claude-code/bin/claude.exe"
    binary.parent.mkdir(parents=True)
    binary.touch()
    bundle = base / "WorkBuddy.app"
    (bundle / "Contents").mkdir(parents=True)
    (bundle / "Contents" / "Info.plist").touch()
    monkeypatch.setattr(review.sys, "platform", "darwin")
    monkeypatch.setattr(review, "_CLAUDE", binary)
    monkeypatch.setattr(review, "_WORKBUDDY", bundle)
    monkeypatch.setattr(review, "_WORKBUDDY_AI", base / "missing")
    monkeypatch.setattr("src.services.claude_subscription.offline_initialize", lambda *a, **kw: {
        "verified": True, "credential": "claude_ai", "plan_verified": True, "usage_command": True,
        "extra_usage_disabled": False,
    })
    runner = Mock()
    monkeypatch.setattr(review.subprocess, "run", runner)
    return runner


def test_claude_status_has_only_two_offline_read_modes(run, monkeypatch):
    for name in ["PATH", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR",
                 "ANTHROPIC_CONFIG_DIR", "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID",
                 "ANTHROPIC_BASE_URL", "DYLD_INSERT_LIBRARIES", "HTTPS_PROXY", "REVIEW_ALLOW_BILLING"]:
        monkeypatch.setenv(name, _SECRET)
    run.side_effect = [_result(), _result(b"2.1.357 (Claude Code)\n"), _auth("oauth_token"), _auth("none")]
    data = _probe()
    assert data["detected"] is True and data["version"] == "2.1.357"
    assert (data["login"], data["isolated_login"]) == ("oauth", "none")
    assert data["error_code"] == "isolated_login_unavailable" and not data["subscription_verified"]
    signature, version, ordinary, isolated = [call.args[0] for call in run.call_args_list]
    assert signature[:3] == ["/usr/bin/codesign", "--verify", "--strict"]
    assert "com.anthropic.claude-code" in signature[3] and "Q6L2SF6YDW" in signature[3]
    assert signature[-1] == str(review._CLAUDE)
    for command in (version, ordinary, isolated):
        assert command[:2] == ["/usr/bin/sandbox-exec", "-p"]
        for rule in ["(deny network*)", "(deny file-write*)", "(deny process-fork)", "(deny process-exec)"]:
            assert rule in command[2]
        assert command[3:5] == [str(review._CLAUDE), "--safe-mode"]
    assert version[5:] == ["--version"]
    assert ordinary[5:] == ["auth", "status", "--json"]
    assert isolated[5:] == ["--restricted", "--setting-sources", "", "auth", "status", "--json"]
    previous = 10.0
    for call in run.call_args_list:
        options = call.kwargs
        assert 0 < options["timeout"] <= previous
        previous = options["timeout"]
        assert _SECRET not in repr(call)
        assert options["env"]["PATH"] == "/usr/bin:/bin"
        assert options["env"]["HOME"] == str(Path.home())
        assert options["env"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
        assert options["cwd"] == "/" and options["start_new_session"]
        assert options["stdin"] == options["stderr"] == subprocess.DEVNULL
        assert options["stdout"] == subprocess.PIPE and not options.get("shell")


def test_claude_version_and_status_use_separate_empty_disposable_console_profile_directories(run):
    paths = []
    results = iter([_result(), _result(b"2.1.357 (Claude Code)"), _auth("claude.ai", "Pro"), _auth("claude.ai", "Pro")])

    def execute(argv, *, env, **kwargs):
        if argv[0] == "/usr/bin/sandbox-exec":
            path = Path(env["ANTHROPIC_CONFIG_DIR"])
            assert path.is_absolute() and path.resolve(strict=True) == path
            assert path.name.startswith("aistock-ant-profile-") and not any(path.iterdir())
            assert "ANTHROPIC_PROFILE" not in env and "CLAUDE_CONFIG_DIR" not in env
            paths.append(path)
        return next(results)

    run.side_effect = execute
    row = _probe()
    assert row["may_check_usage"] is True
    assert len(paths) == 3 and paths[0] != paths[1] == paths[2]
    for path in paths:
        assert not path.exists() and str(path) not in json.dumps(row)


@pytest.mark.parametrize("version, fields, eligible", [
    ("2.1.317", {}, True),
    ("2.1.357", {"loginExpiresAt": None}, True),
    ("2.1.357", {"loginExpiresAt": "2099-11-23T17:04:11.000Z"}, True),
    ("2.1.357", {"loginExpiresAt": "2001-01-02T00:00:00Z"}, False),
    ("2.1.357", {"loginExpiresAt": "2099-02-30T01:02:03Z"}, False),
    ("2.1.357", {"loginExpiresAt": "2099-11-23T17:04:11"}, False),
    ("2.1.357", {"loginExpiresAt": "2099-11-23T17:04:11+00:60"}, False),
    ("2.1.357", {"loginExpiresAt": _SECRET}, False),
    ("2.1.357", {"loginExpiresAt": False}, False),
    ("2.1.357", {"loginExpiresAt": 9999999999999}, False),
])
@pytest.mark.parametrize("isolated", [False, True])
def test_a_reported_expiry_can_only_veto_a_verified_login(run, version, fields, eligible, isolated):
    normal = _auth("claude.ai", "Pro")
    dated = _auth("claude.ai", "Pro", **fields)
    run.side_effect = [_result(), _result(f"{version} (Claude Code)".encode()),
                       normal if isolated else dated, dated if isolated else normal]
    row = _probe()
    assert row["subscription_verified"] is row["may_check_usage"] is eligible
    assert row["error_code"] == ("metering_unverified" if eligible else "claude_login_unverified")
    assert "loginExpiresAt" not in json.dumps(row)
    if fields.get("loginExpiresAt"):
        assert str(fields["loginExpiresAt"]) not in json.dumps(row)


def test_expiry_boundary_compares_utc_instants_without_guessing_an_early_expiry(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 23, 17, 4, 11, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(review, "datetime", Clock)
    assert not review._login_expiry_ok("2026-11-24T01:04:11+08:00")
    assert not review._login_expiry_ok("2026-11-23T17:04:10.999Z")
    assert review._login_expiry_ok("2026-11-23T12:04:11.001-05:00")


@pytest.mark.parametrize("normal, isolated, login, isolated_login, reason", [
    (_auth("none"), _auth("none"), "none", "none", "not_logged_in"),
    (_auth("oauth_token"), _auth("api_key"), "oauth", "api_key", "api_key_detected"),
    (_auth("api_key_helper"), _auth("none"), "api_key", "none", "api_key_detected"),
    (_auth("oauth_token", "pro", key=_SECRET), _auth("oauth_token", "pro"), "oauth", "oauth", "api_key_detected"),
    (_auth("third_party"), _auth("third_party"), "other", "other", "subscription_unverified"),
    (_auth("oauth_token"), _auth("oauth_token"), "oauth", "oauth", "subscription_unverified"),
    (_auth("claude.ai", "pro"), _auth("claude.ai", "max"), "oauth", "oauth", "subscription_unverified"),
    (_auth("claude.ai", "enterprise"), _auth("claude.ai", "enterprise"), "oauth", "oauth", "subscription_unverified"),
    (_auth("claude.ai", "pro"), _auth("oauth_token", "pro", "other"), "oauth", "oauth", "subscription_unverified"),
    (_auth("claude.ai", _SECRET), _auth("claude.ai", _SECRET), "oauth", "oauth", "subscription_unverified"),
    (_auth("claude.ai", "max"), _auth("claude.ai", "max"), "oauth", "oauth", "metering_unverified"),
    (_auth("claude.ai", "Pro", key="none"), _auth("oauth_token", "pro"), "oauth", "oauth", "metering_unverified"),
    (_auth("claude.ai", "Pro", key=False), _auth("oauth_token", "pro"), "oauth", "oauth", "api_key_detected"),
])
def test_login_and_plan_are_not_metering_or_isolation_guarantees(run, normal, isolated, login, isolated_login, reason):
    run.side_effect = [_result(), _result(b"2.1.357 (Claude Code)"), normal, isolated]
    data = _probe()
    assert (data["login"], data["isolated_login"], data["error_code"]) == (login, isolated_login, reason)
    assert data["subscription_verified"] is (reason == "metering_unverified")
    assert data["may_check_usage"] is (reason == "metering_unverified")


def test_cli_oauth_label_cannot_hide_configured_bearer_token(run, monkeypatch):
    run.side_effect = [_result(), _result(b"2.1.357 (Claude Code)"), _auth("oauth_token"), _auth("none")]
    def initialize(deadline, install, *, isolated):
        return {"verified": True, "credential": "none" if isolated else "auth_token",
                "plan_verified": False, "usage_command": True, "extra_usage_disabled": False}
    monkeypatch.setattr("src.services.claude_subscription.offline_initialize", initialize)
    row = _probe()
    assert row["error_code"] == "auth_token_detected" and row["may_check_usage"] is False
    assert row["login"] == "auth_token"
    assert row["isolated_handshake"]["credential"] == "none"


def test_local_account_can_veto_a_token_without_exposing_keychain_to_inference(run, monkeypatch):
    monkeypatch.setenv("USER", _SECRET)
    monkeypatch.setenv("LOGNAME", _SECRET)
    monkeypatch.setattr(review, "_mac_login", lambda home: "local-user")
    run.side_effect = [_result(), _result(b"2.1.357 (Claude Code)"), _auth("oauth_token"), _auth("none"),
                       _auth("api_key", key="/login managed key")]
    observed = []

    def initialize(deadline, install, *, isolated):
        observed.append(isolated)
        return {"verified": True, "credential": "none" if isolated else "auth_token",
                "plan_verified": False, "usage_command": True, "extra_usage_disabled": False}

    monkeypatch.setattr("src.services.claude_subscription.offline_initialize", initialize)
    row, handle = review._probe_claude(check_local=True)
    assert handle is None and row["error_code"] == "api_key_detected" and row["native_credential"] == "api_key"
    assert row["isolated_login"] == "none"
    assert row["login"] == "auth_token" and row["may_check_usage"] is False
    assert observed == [False, True]
    assert "local-user" not in json.dumps(row) and "/login" not in json.dumps(row)
    for call in run.call_args_list[:-1]:
        assert "USER" not in call.kwargs["env"] and "LOGNAME" not in call.kwargs["env"]
        assert "/usr/bin/security" not in str(call.args[0])
    isolated = run.call_args_list[-1]
    argv, env = isolated.args[0], isolated.kwargs["env"]
    assert argv[4:] == ["--safe-mode", "--restricted", "--setting-sources", "", "auth", "status", "--json"]
    assert env["USER"] == env["LOGNAME"] == "local-user" and _SECRET not in str(env)
    assert "(deny network*)" in argv[2] and "(deny file-write*)" in argv[2]
    assert argv[2].endswith(f'(deny process-exec) (allow process-exec (literal "{review._CLAUDE}") (literal "/usr/bin/security"))')


@pytest.mark.parametrize("status, code", [
    (_auth("none", key=_SECRET), "api_key_detected"),
    (_auth("claude.ai", "Pro", key=_SECRET), "api_key_detected"),
    (_result(b"invalid"), "probe_failed"),
    (TimeoutError(), "probe_timeout"),
])
def test_failed_local_check_cannot_leave_a_previous_grant(run, monkeypatch, status, code):
    monkeypatch.setattr(review, "_mac_login", lambda home: "local-user")
    run.side_effect = [_result(), _result(b"2.1.357 (Claude Code)"), _auth("claude.ai", "Pro"),
                       _auth("claude.ai", "Pro"), status]
    row, handle = review._probe_claude(check_local=True)
    assert row["error_code"] == code and not row["may_check_usage"] and not row["subscription_verified"]
    assert handle is None and _SECRET not in json.dumps(row)


def test_native_status_cannot_authorize_unverified_sdk_or_access_other_home(run, monkeypatch):
    assert review._mac_login(Path.home()) is None
    monkeypatch.setattr(review, "_mac_login", lambda home: "local-user")
    probe = [_result(), _result(b"2.1.357 (Claude Code)"), _auth("none"), _auth("none")]
    run.side_effect = [*probe, *probe, _auth("claude.ai", "Pro")]
    assert _probe()["error_code"] == "not_logged_in"
    assert run.call_count == 4
    row, handle = review._probe_claude(check_local=True)
    assert row["native_credential"] == "claude_ai" and not row["may_check_usage"]
    assert row["error_code"] == "not_logged_in" and handle is None


@pytest.mark.parametrize("isolated, overrides, reason", [
    (_auth("claude.ai", "Max"), {}, "metering_unverified"),
    (_auth("oauth_token", "Max"), {}, "auth_token_detected"),
    (_auth("claude.ai", "Max", "other"), {}, "auth_token_detected"),
    (_auth("claude.ai", "Max", key=_SECRET), {}, "api_key_detected"),
    (_auth("claude.ai", "free"), {}, "auth_token_detected"),
    (_auth("claude.ai", "Max"), {"credential": "auth_token"}, "auth_token_detected"),
    (_auth("claude.ai", "Max"), {"verified": False}, "auth_token_detected"),
    (_auth("claude.ai", "Max"), {"plan_verified": False}, "auth_token_detected"),
    (_auth("claude.ai", "Max"), {"usage_command": False}, "usage_unavailable"),
])
def test_only_an_independent_native_login_can_ignore_a_configured_token(run, monkeypatch, isolated, overrides, reason):
    run.side_effect = [_result(), _result(b"2.1.357 (Claude Code)"), _auth("oauth_token"), isolated]

    def handshake(deadline, install, *, isolated):
        return {"verified": True, "credential": "claude_ai" if isolated else "auth_token",
                "plan_verified": isolated, "usage_command": True, "extra_usage_disabled": False,
                **(overrides if isolated else {})}

    monkeypatch.setattr("src.services.claude_subscription.offline_initialize", handshake)
    row = _probe()
    assert row["login"] == "auth_token"
    assert row["error_code"] == reason
    assert row["may_check_usage"] is (reason == "metering_unverified")


def test_workbuddy_reads_only_signed_version_and_never_starts_the_app(run):
    run.side_effect = [_result(), _result(b"5.14.1\n")]
    data = _probe("workbuddy")
    assert data["detected"] and data["version"] == "5.14.1"
    assert data["login"] == data["isolated_login"] == "unknown"
    assert data["subscription_verified"] is False and data["error_code"] == "billing_status_unavailable"
    verify, read = [call.args[0] for call in run.call_args_list]
    assert verify[:3] == ["/usr/bin/codesign", "--verify", "--strict"]
    assert "com.tencent.workbuddy.mac" in verify[3] and "FN2V63AD2J" in verify[3]
    assert verify[-1] == str(review._WORKBUDDY)
    assert read == ["/usr/bin/plutil", "-extract", "CFBundleShortVersionString", "raw",
                    str(review._WORKBUDDY / "Contents" / "Info.plist")]


@pytest.mark.parametrize("target", ["claude_code", "workbuddy"])
def test_signature_rejection_blocks_all_client_access(run, target):
    run.return_value = _result(_SECRET.encode(), 1)
    data = _probe(target)
    assert data["error_code"] == "untrusted_installation" and not data["detected"]
    run.assert_called_once()


def test_rejects_missing_clients_symlinks_and_arbitrary_targets(run, tmp_path):
    with pytest.raises(ValueError, match="^unsupported review target$"):
        review.probe_review_connection("/tmp/" + _SECRET)
    review._CLAUDE.unlink()
    assert _probe()["error_code"] == "not_installed"
    other = tmp_path / "other"
    other.touch()
    review._CLAUDE.symlink_to(other)
    assert _probe()["error_code"] == "untrusted_installation"
    run.assert_not_called()
    plist = review._WORKBUDDY / "Contents" / "Info.plist"
    plist.unlink()
    plist.symlink_to(other)
    run.return_value = _result()
    assert _probe("workbuddy")["error_code"] == "untrusted_installation"
    run.assert_not_called()


def _native_fixture(version="2.1.357", *, relative=False):
    launcher = Path.home() / ".local/bin/claude"
    binary = Path.home() / ".local/share/claude/versions" / version
    launcher.parent.mkdir(parents=True, exist_ok=True)
    binary.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(binary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o700))
    launcher.unlink(missing_ok=True)
    launcher.symlink_to(os.path.relpath(binary, launcher.parent) if relative else binary)
    return launcher, binary


@pytest.mark.parametrize("older_npm", [False, True])
def test_native_selection_only_for_missing_or_verified_old_npm(run, monkeypatch, older_npm):
    launcher, binary = _native_fixture("2.1.295", relative=older_npm)
    if not older_npm:
        review._CLAUDE.unlink()
    start = [_result(), _result(b"2.1.294 (Claude Code)")] if older_npm else []
    run.side_effect = [*start, _result(), _result(b"2.1.295 (Claude Code)"),
                       _auth("claude.ai", "Pro"), _auth("claude.ai", "Pro")]
    handles = []

    def initialize(deadline, install, *, isolated):
        handles.append(install)
        if not isolated:
            _native_fixture("2.1.360")  # The installer moved the link between handshakes.
        return {"verified": True, "credential": "claude_ai", "plan_verified": True,
                "usage_command": True, "extra_usage_disabled": False}

    monkeypatch.setattr("src.services.claude_subscription.offline_initialize", initialize)
    state, install = review._probe_claude()
    assert state["version"] == "2.1.295" and state["may_check_usage"] is True
    assert str(Path.home()) not in json.dumps(state)
    assert handles[0] is handles[1] is install and install.path == binary != launcher.resolve()
    signature, version, ordinary, isolated = [call.args[0] for call in run.call_args_list[len(start):]]
    assert signature[0] == "/usr/bin/codesign" and signature[-1] == str(binary)
    for command in (version, ordinary, isolated):
        assert command[3] == str(binary) and f'(literal "{binary}")' in command[2]
    assert review._native_claude(Path.home()) == launcher.resolve()


@pytest.mark.parametrize("mode", ["wrapper", "dangling", "outside", "nested", "chain", "bad_name", "not_executable"])
def test_native_unmanaged_launchers_are_never_run(run, mode):
    review._CLAUDE.unlink()
    launcher, binary = _native_fixture("latest" if mode == "bad_name" else "2.1.357")
    if mode == "wrapper":
        launcher.unlink()
        launcher.touch()
    elif mode == "dangling":
        binary.unlink()
    elif mode in ("outside", "nested"):
        moved = (Path.home() if mode == "outside" else binary.parent / "other") / binary.name
        moved.parent.mkdir(exist_ok=True)
        binary.rename(moved)
        launcher.unlink()
        launcher.symlink_to(moved)
    elif mode == "chain":
        actual = binary.rename(binary.with_name("2.1.358"))
        binary.symlink_to(actual)
    elif mode == "not_executable":
        binary.unlink()
        binary.touch()
    assert _probe()["error_code"] == "untrusted_installation"
    run.assert_not_called()


def test_native_requires_signature_matching_version_and_current_feature_floor(run):
    review._CLAUDE.unlink()
    _native_fixture("2.0.69")
    run.side_effect = [_result(b"", 1), _result(), _result(), _result(b"2.1.355 (Claude Code)")]
    assert _probe()["error_code"] == "untrusted_installation"
    row = _probe()
    assert row["version"] == "2.0.69" and row["error_code"] == "unsupported_version"
    assert row["detected"] and not row["may_check_usage"]
    assert run.call_count == 2
    _native_fixture("2.1.357")
    assert _probe()["error_code"] == "untrusted_installation"
    assert run.call_count == 4 and run.call_args.args[0][-1] == "--version"


def test_npm_below_floor_without_managed_native_install_never_checks_auth(run):
    run.side_effect = [_result(), _result(b"2.1.294 (Claude Code)")]
    row = _probe()
    assert row["version"] == "2.1.294" and row["error_code"] == "unsupported_version"
    assert row["detected"] and not row["may_check_usage"] and run.call_count == 2


@pytest.mark.parametrize("failure", ["identity", "signature", "version", "auth", "handshake"])
def test_npm_failure_is_not_permission_to_switch_clients(run, monkeypatch, failure):
    _native_fixture()
    native = Mock(side_effect=AssertionError("unexpected fallback"))
    monkeypatch.setattr(review, "_native_claude", native)
    responses = iter([_result(), _result(b"2.1.357 (Claude Code)"), _auth("claude.ai", "Pro"), _auth("claude.ai", "Pro")])

    def execute(argv, **kwargs):
        if failure == "identity" and argv[-1] == "--version":
            review._CLAUDE.write_bytes(b"replaced")
        elif failure == "signature" and argv[0] == "/usr/bin/codesign":
            return _result(b"", 1)
        elif failure == "version" and argv[-1] == "--version":
            return _result(b"bad version")
        elif failure == "auth" and argv[-1] == "--json":
            return _auth("none")
        return next(responses)

    if failure == "handshake":
        monkeypatch.setattr("src.services.claude_subscription.offline_initialize", Mock(side_effect=ValueError))
    run.side_effect = execute
    assert not _probe()["may_check_usage"]
    native.assert_not_called()


def test_unsupported_system_does_not_try_commands(run, monkeypatch):
    monkeypatch.setattr(review.sys, "platform", "linux")
    assert _probe()["error_code"] == "unsupported_platform"
    run.assert_not_called()


@pytest.mark.parametrize("result, reason", [
    (subprocess.TimeoutExpired(_SECRET, 1, output=_SECRET), "probe_timeout"),
    (FileNotFoundError(_SECRET), "probe_failed"),
    (_result(b"[]"), "probe_failed"),
    (_result(_SECRET.encode()), "probe_failed"),
    (_result(b'{"loggedIn": "true"}'), "probe_failed"),
    (_result(b'{"loggedIn": true}', 1), "probe_failed"),
    (_result(b" " * 65536 + b'{"loggedIn": true}'), "probe_failed"),
])
def test_probe_failures_are_redacted_and_do_not_retry(run, result, reason):
    run.side_effect = [_result(), _result(b"2.1.357 (Claude Code)"), result]
    data = _probe()
    assert data["error_code"] == reason and data["login"] == data["isolated_login"] == "unknown"
    assert run.call_count == 3


@pytest.mark.parametrize("target", ["claude_code", "workbuddy"])
def test_never_exposes_unexpected_version_text(run, target):
    run.side_effect = [_result(), _result(("1.2.3 " + _SECRET).encode())]
    data = _probe(target)
    assert data["version"] is None and data["error_code"] == "probe_failed"
    assert run.call_count == 2
