"""Offline coverage for WorkBuddy desktop installation checks."""

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from src.services import review_connections as review
from src.services import workbuddy_clients as buddy
from src.services.workbuddy_clients import inspect_workbuddy_clients


def _result(output=b"", code=0):
    return subprocess.CompletedProcess([], code, stdout=output)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    for key, name in (("_WORKBUDDY", "WorkBuddy.app"), ("_WORKBUDDY_AI", "WorkBuddy AI.app")):
        bundle = tmp_path.resolve() / name
        (bundle / "Contents").mkdir(parents=True)
        (bundle / "Contents" / "Info.plist").touch()
        monkeypatch.setattr(review, key, bundle)
    mock = Mock()
    monkeypatch.setattr(subprocess, "run", mock)
    return mock


def test_only_verify_known_signers_and_read_version(runner, monkeypatch):
    monkeypatch.setenv("PATH", "PRIVATE")
    monkeypatch.setenv("CODEBUDDY_API_KEY", "PRIVATE")
    runner.side_effect = [_result(), _result(b"5.14.1\n"), _result(), _result(b"5.12.5")]
    assert inspect_workbuddy_clients() == [
        {"edition": "cn", "version": "5.14.1", "detected": True, "error_code": "billing_status_unavailable"},
        {"edition": "global", "version": "5.12.5", "detected": True, "error_code": "billing_status_unavailable"},
    ]
    calls = runner.call_args_list
    assert len(calls) == 4
    for bundle, identifier, verify, read in (
        (review._WORKBUDDY, "com.tencent.workbuddy.mac", calls[0], calls[1]),
        (review._WORKBUDDY_AI, "com.workbuddy.workbuddy-ai", calls[2], calls[3]),
    ):
        requirement = (
            f'=anchor apple generic and identifier "{identifier}" and certificate leaf[subject.OU] = "FN2V63AD2J"'
        )
        assert verify.args[0] == [
            "/usr/bin/codesign", "--verify", "--strict", "--test-requirement=" + requirement, str(bundle)
        ]
        assert read.args[0] == [
            "/usr/bin/plutil", "-extract", "CFBundleShortVersionString", "raw", str(bundle / "Contents" / "Info.plist")
        ]
        assert 0 < read.kwargs["timeout"] <= verify.kwargs["timeout"] <= 7
        assert "PRIVATE" not in repr((verify, read))


@pytest.mark.parametrize("first, reason", [
    ([_result(b"PRIVATE", 1)], "untrusted_installation"),
    ([subprocess.TimeoutExpired("PRIVATE", 7)], "probe_timeout"),
    ([_result(), TimeoutError("PRIVATE")], "probe_timeout"),
    ([OSError("PRIVATE")], "probe_failed"),
    ([_result(), _result(b"1.2.3 PRIVATE")], "probe_failed"),
    ([_result(), _result(b"1.2.3", 1)], "probe_failed"),
])
def test_redact_failures_and_continue_with_other_edition(runner, first, reason):
    runner.side_effect = [*first, _result(), _result(b"5.12.5")]
    cn, other = inspect_workbuddy_clients()
    assert cn == {"edition": "cn", "detected": False, "version": None, "error_code": reason}
    assert other == {
        "edition": "global", "version": "5.12.5", "detected": True, "error_code": "billing_status_unavailable"
    }
    assert runner.call_count == len(first) + 2


def test_global_signature_failure_does_not_clear_verified_mainland_version(runner):
    runner.side_effect = [_result(), _result(b"5.14.1"), _result(code=1)]
    assert inspect_workbuddy_clients() == [
        {"edition": "cn", "version": "5.14.1", "detected": True, "error_code": "billing_status_unavailable"},
        {"edition": "global", "version": None, "detected": False, "error_code": "untrusted_installation"},
    ]
    assert runner.call_count == 3


@pytest.mark.parametrize("component", ["", "Contents", "Contents/Info.plist"])
def test_reject_redirected_bundle_and_missing_second_edition(runner, component, monkeypatch):
    original = review._WORKBUDDY / component
    moved = original.rename(original.with_name("redirect"))
    original.symlink_to(moved)
    monkeypatch.setattr(review, "_WORKBUDDY_AI", review._WORKBUDDY_AI.with_name("missing.app"))
    assert inspect_workbuddy_clients() == [
        {"edition": "cn", "detected": False, "version": None, "error_code": "untrusted_installation"},
        {"edition": "global", "detected": False, "version": None, "error_code": "not_installed"},
    ]
    runner.assert_not_called()


def test_unsupported_platform_never_starts_a_process(runner, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert inspect_workbuddy_clients() == [
        {"edition": edition, "detected": False, "version": None, "error_code": "unsupported_platform"}
        for edition in ("cn", "global")
    ]
    runner.assert_not_called()


def _reply(nonce="test", **extra):
    return json.dumps({"type": "control_response", "response": {
        "request_id": nonce, "subtype": "success",
        "response": {"account": None, "commands": [], "models": [], **extra}
    }}).encode() + b"\n"


@pytest.mark.parametrize("output", [
    b"", b"bad json", b"{}", _reply("other"), _reply() * 2,
    _reply() + b'{"type":"assistant"}\n', _reply(account={"token": "PRIVATE"}),
    _reply(commands=None), _reply(models="PRIVATE"), _reply(extra="a" * 524288),
    _reply().replace(b"success", b"error"),
])
def test_hello_rejects_unrelated_account_and_non_control_output(output):
    with pytest.raises(ValueError):
        buddy._validate_hello(output, "test")


def test_only_one_initialize_frame_and_no_home_or_credentials(runner, monkeypatch):
    monkeypatch.setenv("CODEBUDDY_API_KEY", "PRIVATE")
    monkeypatch.setenv("NODE_OPTIONS", "PRIVATE")
    node = Path("/opt/homebrew/Cellar/node/25.2.1/bin/node")
    entry = review._WORKBUDDY / "Contents/Resources/app.asar.unpacked/cli/bin/codebuddy"

    def send(args, **kwargs):
        folder = Path(kwargs["cwd"])
        assert not list(folder.iterdir()) and folder != Path.home()
        assert kwargs["env"]["HOME"] == str(folder)
        assert "PRIVATE" not in repr((args, kwargs))
        assert args[:2] == ["/usr/bin/sandbox-exec", "-p"]
        for rule in ("(deny network*)", "(deny process-fork)", "(deny file-write*)", '(subpath "/Users")'):
            assert rule in args[2]
        assert args[3:5] == [str(node), str(entry)] and args[args.index("--tools") + 1] == ""
        assert "--strict-mcp-config" in args and "--no-session-persistence" in args
        assert kwargs["check"] and kwargs["stderr"] == subprocess.DEVNULL
        frame = json.loads(kwargs["input"])
        assert frame == {"type": "control_request", "request_id": frame["request_id"],
                         "request": {"subtype": "initialize", "hooks": {}, "sdkMcpServers": []}}
        return _result(_reply(frame["request_id"]))

    runner.side_effect = send
    buddy._offline_hello(review._WORKBUDDY, node, entry)
    assert runner.call_count == 1 and not Path(runner.call_args.kwargs["cwd"]).exists()


def test_untrusted_or_redirected_bundle_never_starts_cli(runner):
    runner.return_value = _result(code=1)
    assert buddy.check_embedded_client("cn") == "untrusted"
    assert buddy.check_embedded_client("OTHER") == "unsupported"
    runner.return_value = _result()
    entry = review._WORKBUDDY / "Contents/Resources/app.asar.unpacked/cli/bin/codebuddy"
    entry.parent.mkdir(parents=True)
    entry.symlink_to(review._WORKBUDDY / "Contents/Info.plist")
    assert buddy.check_embedded_client("cn") == "unsupported"
    assert all(call.args[0][0] == "/usr/bin/codesign" for call in runner.call_args_list)
