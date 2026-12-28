"""Check WorkBuddy installs and, on request, the bundled CLI's offline handshake."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from uuid import uuid4


# A cold verification hashes the entire app. Keep each edition's budget independent.
_EDITION_TIMEOUT = 7.0
_NODE = Path("/opt/homebrew/bin/node")


def _inspect(edition: str, signer: str, bundle: Path) -> dict:
    from src.services.review_connections import _run, _trusted, _version

    state = {"edition": edition, "detected": False, "version": None}
    if sys.platform != "darwin":
        return {**state, "error_code": "unsupported_platform"}

    deadline = time.monotonic() + _EDITION_TIMEOUT
    try:
        if not bundle.is_absolute() or bundle.is_symlink():
            return {**state, "error_code": "untrusted_installation"}
        if not bundle.exists():
            return {**state, "error_code": "not_installed"}
        plist = bundle / "Contents" / "Info.plist"
        if plist.parent.is_symlink() or plist.is_symlink() or not plist.is_file():
            return {**state, "error_code": "untrusted_installation"}
        if plist.resolve(strict=True) != plist or not _trusted(signer, bundle, deadline):
            return {**state, "error_code": "untrusted_installation"}
        version = _version(_run([
            "/usr/bin/plutil", "-extract", "CFBundleShortVersionString", "raw", str(plist)
        ], deadline))
    except (TimeoutError, subprocess.TimeoutExpired):
        return {**state, "error_code": "probe_timeout"}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return {**state, "error_code": "probe_failed"}

    return {**state, "detected": True, "version": version, "error_code": "billing_status_unavailable"}


def inspect_workbuddy_clients() -> list[dict]:
    """Report the mainland and global installations separately, in that order."""
    from src.services.review_connections import _WORKBUDDY, _WORKBUDDY_AI

    return [
        _inspect("cn", "workbuddy", _WORKBUDDY),
        _inspect("global", "workbuddy_global", _WORKBUDDY_AI),
    ]


def _validate_hello(output: bytes, request_id: str) -> None:
    # No assistant, tool, authentication or result events belong in a handshake.
    if len(output) > 512 * 1024 or len(output.splitlines()) != 1:
        raise ValueError
    packet = json.loads(output)
    if not isinstance(packet, dict) or packet.get("type") != "control_response":
        raise ValueError
    reply = packet.get("response")
    if (not isinstance(reply, dict) or reply.get("subtype") != "success"
            or reply.get("request_id") != request_id or "error" in reply):
        raise ValueError
    data = reply.get("response")
    if (not isinstance(data, dict) or "account" not in data or data["account"] is not None
            or not isinstance(data.get("commands"), list) or not isinstance(data.get("models"), list)):
        raise ValueError


def _offline_hello(bundle: Path, node: Path, entry: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="aistock-buddy-") as tmp:
        home = str(Path(tmp).resolve(strict=True))
        if not re.fullmatch(r"/[a-zA-Z0-9/._-]+", home) or not entry.is_relative_to(bundle):
            raise ValueError
        # Block all networking, helpers, user files and writes outside this
        # empty HOME. Only the signed application's bundled CLI is selected.
        policy = (
            '(version 1) (allow default) (deny network*) (deny process-fork) '
            f'(deny process-exec) (allow process-exec (literal "{node}")) '
            f'(deny file-write*) (allow file-write* (subpath "{home}") (literal "/dev/null")) '
            '(deny file-read* (subpath "/Users") (subpath "/Volumes") (subpath "/private/tmp") '
            '(subpath "/private/var/folders") (subpath "/private/var/root")) '
            f'(allow file-read* (subpath "{home}"))'
        )
        cmd = ["/usr/bin/sandbox-exec", "-p", policy, str(node), str(entry),
               "--print", "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--permission-mode", "dontAsk", "--max-turns", "1",
               "--no-session-persistence", "--tools", "", "--strict-mcp-config",
               "--setting-sources", "", "--settings", '{"disableAllHooks":true}']
        env = dict(HOME=home, TMPDIR=home + "/", PATH="/usr/bin:/bin", LANG="en_US.UTF-8", CI="1",
                   NO_COLOR="1", DISABLE_TELEMETRY="1", CODEBUDDY_FORCE_LITE_WB_BUNDLE="1")
        nonce = str(uuid4())
        frame = {"type": "control_request", "request_id": nonce,
                 "request": {"subtype": "initialize", "hooks": {}, "sdkMcpServers": []}}
        result = subprocess.run(cmd, input=(json.dumps(frame, separators=(",", ":")) + "\n").encode(),
                                cwd=home, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                start_new_session=True, timeout=8, check=True)
        _validate_hello(result.stdout, nonce)


def check_embedded_client(edition: str) -> str:
    """Never load a logged-in profile. Success is transport evidence only."""
    from src.services.review_connections import _WORKBUDDY, _WORKBUDDY_AI, _run, _trusted

    if sys.platform != "darwin" or edition not in ("cn", "global"):
        return "unsupported"
    signer, bundle = (("workbuddy", _WORKBUDDY) if edition == "cn"
                      else ("workbuddy_global", _WORKBUDDY_AI))
    try:
        deadline = time.monotonic() + _EDITION_TIMEOUT
        if not _trusted(signer, bundle, deadline):
            return "untrusted"
        cli = bundle / "Contents/Resources/app.asar.unpacked/cli"
        entry = cli / "bin/codebuddy"
        payload = cli / "dist/codebuddy-lite-wb.mjs"
        if any(not p.is_file() or p.resolve(strict=True) != p for p in (entry, payload)):
            return "unsupported"
        node = _NODE.resolve(strict=True)
        if (not re.fullmatch(r"/opt/homebrew/Cellar/node/[0-9]+\.[0-9]+\.[0-9]+(?:_\d+)?/bin/node", str(node))
                or not node.is_file() or _run(["/usr/bin/codesign", "--verify", "--strict", str(node)],
                                             deadline).returncode != 0):
            return "untrusted"
        _offline_hello(bundle, node, entry)
        return "initialized"
    except (TimeoutError, subprocess.TimeoutExpired):
        return "timeout"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return "failed"
