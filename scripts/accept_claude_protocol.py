"""Test the installed macOS CLI protocol offline with no login or model turn.

Run python3 -I -B scripts/accept_claude_protocol.py. Add --native-only to test
the managed launcher alone. Old versions stop before any user frame.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time


def check(*, native_only=False):
    if sys.platform != "darwin":
        raise RuntimeError("macOS required")
    import pwd
    from unittest.mock import patch
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from src.services import claude_subscription as cli

    # Resolve only the OS user's managed binary. All CLI processes, including
    # --version, must see an empty HOME and cannot read that user's settings.
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    native = cli.clients._native_claude
    with tempfile.TemporaryDirectory(prefix="aistock-claude-protocol-") as home:
        with patch.object(cli.clients, "_native_claude", lambda _: native(real_home)), \
                patch.object(Path, "home", return_value=Path(home)):
            try:
                install = cli.clients._select_claude(time.monotonic() + 10, native_only=native_only)
            except cli.clients._InstallRejected as exc:
                if not native_only or exc.code != "unsupported_version":
                    raise
                return {"verified": False, "signed": True, "source": "native", "version": exc.version,
                        "error_code": exc.code, "network": False, "temporary_home": True,
                        "unique_verified_inputs": 0, "model_turns": 0, "subscription_verified": False}
            cmd, options = cli._launch(home, install, isolated=True, offline=True)
        if (cmd[0] != "/usr/bin/sandbox-exec" or "(deny network*)" not in cmd[2]
                or "(deny process-fork)" not in cmd[2] or "--restricted" not in cmd
                or options["env"]["HOME"] != home or cmd[3] != str(install.path)
                or cmd.count("--model") != 1 or cmd[cmd.index("--model") + 1] != "sonnet"):
            raise RuntimeError("Offline isolation is required")
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, **options) as process:
            try:
                stream = cli._Stream(process, threading.Event(), time.monotonic() + 20)
                account, session_id = cli._initialize_stream(stream)
                if account["credential"] != "none" or not account["usage_command"]:
                    raise RuntimeError("Expected an unauthenticated CLI with built-in /usage")
                ids = set()
                model = stream.review_model
                for _ in range(2):
                    frame = cli._user("/usage")
                    if frame["uuid"] in ids:
                        raise RuntimeError("Repeated input ID")
                    ids.add(frame["uuid"])
                    initialized = session_id is not None
                    for event in cli._turn_events(stream, frame, session_id, usage=True):
                        if event.get("type") == "system" and event.get("subtype") == "init":
                            session_id = cli._session_id(event)
                            if model and model != event["model"]:
                                raise RuntimeError("Model changed in the local session")
                            model = event["model"]
                            initialized = True
                        elif event.get("type") == "result":
                            if (not initialized or event.get("subtype") != "success"
                                    or event.get("is_error") is not False or event.get("num_turns") != 0
                                    or event.get("total_cost_usd") != 0 or event.get("modelUsage") != {}):
                                raise RuntimeError("Expected zero inference for the local command")
                        elif event.get("usage_report") is not None:
                            raise RuntimeError("Unexpected account data")
                    stream.require_idle()
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
    return {"verified": True, "network": False, "temporary_home": True, "login": "none",
            "signed": True, "source": "npm" if install.path == cli.clients._CLAUDE else "native",
            "version": install.version, "requested_model": "sonnet", "session_model": model,
            "local_command": "usage", "unique_verified_inputs": len(ids), "model_turns": 0,
            "idle_after_each_command": True, "subscription_verified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--native-only", action="store_true")
    args = parser.parse_args()
    try:
        result = check(native_only=args.native_only)
        print(json.dumps(result))
        sys.exit(0 if result["verified"] else 1)
    except Exception as error:
        print(json.dumps({"verified": False, "failure": type(error).__name__}))
        sys.exit(1)
