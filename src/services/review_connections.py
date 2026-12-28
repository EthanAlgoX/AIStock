"""Local, read-only evidence for review clients. Never start a review or log raw status."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


# Deliberately do not search PATH, a project checkout, or user-supplied commands.
_CLAUDE = Path("/opt/homebrew/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe")
_WORKBUDDY = Path("/Applications/WorkBuddy.app")
_WORKBUDDY_AI = Path("/Applications/WorkBuddy AI.app")
_SIGNERS = {
    "claude_code": ("com.anthropic.claude-code", "Q6L2SF6YDW"),
    "workbuddy": ("com.tencent.workbuddy.mac", "FN2V63AD2J"),
    "workbuddy_global": ("com.workbuddy.workbuddy-ai", "FN2V63AD2J"),
}
_VERSION = r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6}"
# overageEnabled on rate-limit warnings requires this CLI version.
_MIN_CLAUDE = (2, 1, 295)
# The CLI reports "enterprise" for both metered and seat-based billing.
# No seat evidence is available here to distinguish the two.
INCLUDED_CLAUDE_PLANS = frozenset({"pro", "max", "ultra", "team"})
_TIMEOUT = 10.0


def _environment():
    return {
        "HOME": str(Path.home()),
        "PATH": "/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "CI": "1",
        "TERM": "dumb",
        "NO_COLOR": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
    }


def _mac_login(home: Path) -> str | None:
    """Never use an inherited user name or another account's home for native auth."""
    if sys.platform != "darwin" or os.getuid() == 0 or os.getuid() != os.geteuid():
        return None
    import pwd
    account = pwd.getpwuid(os.getuid())
    if home != Path(account.pw_dir) or home.resolve(strict=True) != home or home.stat().st_uid != os.getuid():
        return None
    return account.pw_name or None


def _run(command: list[str], deadline: float, *, profile_dir: str | None = None,
         local_user: str | None = None) -> subprocess.CompletedProcess:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    env = _environment()
    if local_user:
        env.update(USER=local_user, LOGNAME=local_user)
    if profile_dir is not None:
        env["ANTHROPIC_CONFIG_DIR"] = profile_dir
    result = subprocess.run(
        command,
        cwd="/",
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=remaining,
        start_new_session=True,
        check=False,
    )
    if len(result.stdout) > 65536:
        raise ValueError
    return result


def _trusted(target: str, path: Path, deadline: float) -> bool:
    if path.resolve(strict=True) != path or not (path.is_file() if target == "claude_code" else path.is_dir()):
        return False
    bundle, team = _SIGNERS[target]
    requirement = f'=anchor apple generic and identifier "{bundle}" and certificate leaf[subject.OU] = "{team}"'
    return _run(
        ["/usr/bin/codesign", "--verify", "--strict", "--test-requirement=" + requirement, str(path)], deadline
    ).returncode == 0


def _version(result: subprocess.CompletedProcess, suffix: str = "") -> str:
    match = re.fullmatch(f"({_VERSION})" + re.escape(suffix), result.stdout.decode("ascii").strip())
    if result.returncode != 0 or not match:
        raise ValueError
    return match.group(1)


class _InstallRejected(Exception):
    def __init__(self, code="untrusted_installation", version=None):
        super().__init__(code)
        self.code = code
        self.version = version


def _native_claude(home: Path) -> Path | None:
    """Accept only the native installer's managed link, not a wrapper or a PATH entry."""
    launcher = home / ".local/bin/claude"
    try:
        launcher.lstat()
    except FileNotFoundError:
        return None
    try:
        if not launcher.is_symlink() or launcher.parent.resolve(strict=True) != launcher.parent:
            raise _InstallRejected()
        dest = Path(os.path.normpath(launcher.parent / launcher.readlink()))
        if (dest.parent != home / ".local/share/claude/versions" or not re.fullmatch(_VERSION, dest.name)
                or not re.fullmatch(r"/[a-zA-Z0-9/._-]+", str(dest))
                or dest.resolve(strict=True) != dest or launcher.resolve(strict=True) != dest
                or not dest.is_file() or not os.access(dest, os.X_OK)):
            raise _InstallRejected()
        return dest
    except (OSError, RuntimeError):
        raise _InstallRejected() from None


def _identity(path: Path) -> tuple[int, ...]:
    try:
        if path.resolve(strict=True) != path or not path.is_file():
            raise _InstallRejected()
        info = path.stat()
    except (OSError, RuntimeError):
        raise _InstallRejected() from None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class _ClaudeInstall:
    path: Path
    version: str
    identity: tuple[int, ...]

    def check(self):
        if _identity(self.path) != self.identity:
            raise _InstallRejected()


def _status_command(path: Path, *, local_auth: bool = False) -> list[str]:
    # The pinned npm path contains the @anthropic-ai package scope.
    if not re.fullmatch(r"/[a-zA-Z0-9/._@-]+", str(path)):
        raise _InstallRejected()
    policy = "(version 1) (allow default) (deny network*) (deny file-write*) "
    if local_auth:
        # Only the signed, restricted offline auth command can consult macOS.
        # Never add this helper to normal settings, SDK or inference processes.
        policy += f'(deny process-exec) (allow process-exec (literal "{path}") (literal "/usr/bin/security"))'
    else:
        policy += f'(deny process-fork) (deny process-exec) (allow process-exec (literal "{path}"))'
    return ["/usr/bin/sandbox-exec", "-p", policy, str(path), "--safe-mode"]


def _inspect_claude(path: Path, deadline: float, *, native: bool) -> _ClaudeInstall:
    identity = _identity(path)
    if not _trusted("claude_code", path, deadline) or _identity(path) != identity:
        raise _InstallRejected()
    # A known-old native executable need not run, even for --version.
    if native and tuple(map(int, path.name.split("."))) < _MIN_CLAUDE:
        raise _InstallRejected("unsupported_version", path.name)
    with tempfile.TemporaryDirectory(prefix="aistock-ant-profile-") as folder:
        result = _run([*_status_command(path), "--version"], deadline, profile_dir=str(Path(folder).resolve()))
    version = _version(result, " (Claude Code)")
    install = _ClaudeInstall(path, version, identity)
    install.check()
    if native and version != path.name:
        raise _InstallRejected()
    if tuple(map(int, version.split("."))) < _MIN_CLAUDE:
        raise _InstallRejected("unsupported_version", version)
    return install


def _select_claude(deadline: float, *, native_only: bool = False) -> _ClaudeInstall:
    """Resolve once per operation. An auth failure must never select another client."""
    unsupported = None
    if not native_only and (_CLAUDE.exists() or _CLAUDE.is_symlink()):
        try:
            return _inspect_claude(_CLAUDE, deadline, native=False)
        except _InstallRejected as exc:
            if exc.code != "unsupported_version":
                raise
            unsupported = exc
    native = _native_claude(Path.home())
    if native is None:
        raise unsupported or _InstallRejected("not_installed")
    return _inspect_claude(native, deadline, native=True)


def _login_expiry_ok(value: object) -> bool:
    """A known end time can veto a login, never prove it or extend its validity."""
    # CLI 2.1.318+ reports the latest expected end, which can be null.
    # Older versions omit the field. Both still require live usage evidence.
    if value is None:
        return True
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?"
        r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value,
    ):
        return False
    try:
        end = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return end > datetime.now(timezone.utc)
    except (ValueError, OverflowError):
        return False


def _status(result: subprocess.CompletedProcess) -> dict:
    data = json.loads(result.stdout)
    if not isinstance(data, dict) or type(data.get("loggedIn")) is not bool:
        raise ValueError
    if result.returncode != (0 if data["loggedIn"] else 1):
        raise ValueError
    return {field: data.get(field) for field in (
        "loggedIn", "authMethod", "apiProvider", "subscriptionType", "apiKeySource", "loginExpiresAt",
    )}


def _login(data: dict) -> tuple[str, str | None, bool]:
    has_key = data.get("apiKeySource") not in (None, "none") or data.get("authMethod") in ("api_key", "api_key_helper")
    if not data["loggedIn"]:
        return "none", None, has_key
    method = data.get("authMethod")
    if method in ("api_key", "api_key_helper"):
        return "api_key", None, True
    # An OAuth login and a configured API key can coexist. Preserve the
    # reported login method, but never treat that combination as verified.
    if method not in ("oauth_token", "claude.ai"):
        return "other", None, has_key
    plan = data.get("subscriptionType")
    plan = plan.lower() if isinstance(plan, str) else None
    if data.get("apiProvider") != "firstParty" or plan not in INCLUDED_CLAUDE_PLANS:
        plan = None
    return "oauth", plan, has_key


def _local_credential(install: _ClaudeInstall, user: str) -> str:
    """A second, offline status check can veto a request. It can never authorize one."""
    with tempfile.TemporaryDirectory(prefix="aistock-ant-profile-") as folder:
        command = [*_status_command(install.path, local_auth=True), "--restricted", "--setting-sources", "",
                   "auth", "status", "--json"]
        install.check()
        data = _status(_run(command, time.monotonic() + _TIMEOUT, profile_dir=str(Path(folder).resolve(strict=True)),
                            local_user=user))
        install.check()
    login, plan, has_key = _login(data)
    if has_key:
        return "api_key"
    if login == "none":
        return "none"
    if plan and data["authMethod"] == "claude.ai" and _login_expiry_ok(data["loginExpiresAt"]):
        return "claude_ai"
    return "other"


def _claude_status(state: dict, deadline: float, install: _ClaudeInstall) -> str:
    # Even a managed customization must not start a helper, make network
    # requests or write configuration. No fallback to an unsandboxed CLI.
    command = _status_command(install.path)
    status = ["auth", "status", "--json"]
    # Exclude ant's default Console profile even if the claude.ai login expires.
    # CLAUDE_CONFIG_DIR is separate and changing it would change the Keychain entry.
    with tempfile.TemporaryDirectory(prefix="aistock-ant-profile-") as folder:
        profiles = str(Path(folder).resolve(strict=True))
        install.check()
        normal_status = _status(_run([*command, *status], deadline, profile_dir=profiles))
        install.check()
        isolated_status = _status(_run(
            [*command, "--restricted", "--setting-sources", "", *status], deadline, profile_dir=profiles,
        ))
    state["login"], plan, has_key = _login(normal_status)
    state["isolated_login"], isolated_plan, isolated_key = _login(isolated_status)
    from src.services.claude_subscription import offline_initialize
    # auth status may describe a configured bearer token as oauth_token.
    # SDK initialization identifies its actual origin without prompting.
    handshake_deadline = time.monotonic() + 12
    ordinary = offline_initialize(handshake_deadline, install, isolated=False) if state["login"] != "none" else None
    strict = offline_initialize(handshake_deadline, install, isolated=True)
    install.check()
    state["handshake"] = ordinary or strict
    state["isolated_handshake"] = strict
    if ordinary and ordinary["credential"] == "auth_token":
        state["login"] = "auth_token"
    if strict["credential"] == "auth_token":
        state["isolated_login"] = "auth_token"
    sources = {strict["credential"], state["handshake"]["credential"]}
    if has_key or isolated_key or "api_key" in sources:
        return "api_key_detected"
    if not all(_login_expiry_ok(status["loginExpiresAt"]) for status in (normal_status, isolated_status)):
        return "claude_login_unverified"
    # A developer's regular CLI can prefer a gateway token over an existing
    # claude.ai login. Only the clean --restricted process ever goes online.
    # The override itself grants nothing: require an explicit native
    # claude.ai login and a matching first-party initialization in isolation.
    isolated_verified = (strict["verified"] is True and strict["credential"] == "claude_ai"
                         and strict["plan_verified"] is True)
    ignored_override = (
        state["login"] == "auth_token" and isolated_status["authMethod"] == "claude.ai"
        and state["isolated_login"] == "oauth" and isolated_plan is not None
        and (plan is None or plan == isolated_plan) and isolated_verified
    )
    if "auth_token" in sources and not ignored_override:
        return "auth_token_detected"
    if state["login"] == "api_key" or state["isolated_login"] == "api_key":
        return "api_key_detected"
    if state["login"] == "none":
        return "not_logged_in"
    if state["isolated_login"] == "none":
        return "isolated_login_unavailable"
    if not ignored_override and (not plan or plan != isolated_plan):
        return "subscription_unverified"
    ordinary_verified = (ordinary and ordinary["verified"] is True and ordinary["credential"] == "claude_ai"
                         and ordinary["plan_verified"] is True)
    if not isolated_verified or not (ordinary_verified or ignored_override):
        return "claude_login_unverified"
    state["subscription_verified"] = True
    if not strict["usage_command"]:
        return "usage_unavailable"
    state["may_check_usage"] = True
    return "metering_unverified"


def _initial_state(target: str) -> dict:
    return {
        "target": target,
        "detected": False,
        "version": None,
        "login": "unknown",
        "isolated_login": "unknown",
        "subscription_verified": False,
        "metering_locked": False,
        "isolation_verified": False,
        "available": False,
        "error_code": "probe_failed",
    }


def _probe_claude(*, check_local: bool = False) -> tuple[dict, _ClaudeInstall | None]:
    from src.services.claude_subscription import Refused
    state = _initial_state("claude_code")
    state["may_check_usage"] = False
    if sys.platform != "darwin":
        return {**state, "error_code": "unsupported_platform"}, None
    deadline = time.monotonic() + _TIMEOUT
    try:
        install = _select_claude(deadline)
        state.update(detected=True, version=install.version)
        state["error_code"] = _claude_status(state, deadline, install)
        if check_local and (user := _mac_login(Path.home())):
            credential = _local_credential(install, user)
            state["native_credential"] = credential
            if credential == "api_key":
                state.update(may_check_usage=False, subscription_verified=False, error_code="api_key_detected")
        return state, install if state["may_check_usage"] else None
    except _InstallRejected as exc:
        state.update(detected=exc.version is not None, version=exc.version, error_code=exc.code)
    except (TimeoutError, subprocess.TimeoutExpired):
        state["error_code"] = "probe_timeout"
    except (Refused, OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        state["error_code"] = "probe_failed"
    state.update(may_check_usage=False, subscription_verified=False)
    return state, None


def probe_review_connection(target: str, *, check_local: bool = False) -> dict:
    """Report only allowlisted fields, including on process and parsing errors."""
    if type(target) is not str or target not in ("claude_code", "workbuddy"):
        raise ValueError("unsupported review target")
    if target == "claude_code":
        return _probe_claude(check_local=check_local)[0]
    state = _initial_state(target)
    if sys.platform != "darwin":
        return {**state, "error_code": "unsupported_platform"}
    from src.services.workbuddy_clients import inspect_workbuddy_clients
    editions = inspect_workbuddy_clients()
    primary = next((row for row in editions if row["detected"]), editions[0])
    state.update(clients=editions, detected=primary["detected"], version=primary["version"],
                 error_code=primary["error_code"])
    return state
