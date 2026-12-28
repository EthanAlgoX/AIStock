"""Race two disposable Chrome processes against one loopback HTTPS device server.

Run with the project Python on macOS:
  python3 -I -B scripts/accept_personal_device_race.py

Uses installed dependencies. No user profile, external service or subscription.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from xml.etree import ElementTree


SPEC = "e2e/personal-device-race.spec.ts"
CASE = "双进程设备配对 · 同码竞争、独立权限、重启与单向撤销"


def verify(report: Path, sanitized: Path):
    tree = ElementTree.parse(report)
    cases = list(tree.iter("testcase"))
    if (len(cases) != 1 or cases[0].get("name") != CASE
            or any(node.tag in {"skipped", "failure", "error"} for node in tree.iter())):
        raise ValueError("Chrome case incomplete")
    lines = (cases[0].findtext("system-out") or "").splitlines()
    receipt, = (json.loads(line.removeprefix("Race receipt ")) for line in lines if line.startswith("Race receipt "))
    version = receipt.get("chrome") if isinstance(receipt, dict) else None
    if (not isinstance(version, str) or not re.fullmatch(r"\d+(?:\.\d+){3}", version)
            or receipt != {"chrome": version, "headless": True, "processes": 4, "concurrent": 2,
                           "redemption": [200, 401], "afterRestart": [2, 1], "afterRevocation": [401, 200],
                           "remaining": 2, "symbolsHidden": True,
                           "sharedTabs": {"concurrentPosts": 1, "deferred": 200, "orphanGrants": 0}}):
        raise ValueError("Missing or unexpected device receipt")
    # Do not archive machine names or unfiltered subprocess/browser diagnostics.
    for node in tree.iter():
        node.attrib.pop("hostname", None)
        if node.tag == "system-err":
            node.text = ""
        elif node.tag == "system-out":
            node.text = "Race receipt " + json.dumps(receipt)
    tree.write(sanitized, encoding="utf-8", xml_declaration=True)
    return receipt


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import accept_personal_agent as launch

    archive = Path(tempfile.mkdtemp(prefix="aistock-device-race.", dir="/tmp")).resolve()
    print(f"双进程设备验收记录 {archive}", flush=True)
    state = {"verified": False, "stage": "preflight"}
    launch.SPECS = [SPEC]
    try:
        with tempfile.TemporaryDirectory(prefix="aistock-agent-e2e.", dir="/tmp") as directory:
            root = Path(directory).resolve()
            project, web = root / "project", root / "web"
            modules = launch.WEB / "node_modules"
            if (not launch.CHROME.is_file() or not shutil.which("node")
                    or not all((modules / p).is_file() for p in ("vite/bin/vite.js", "@playwright/test/cli.js"))):
                raise RuntimeError("Chrome, Node and existing web dependencies required")
            for name in ("home", "tmp", "deps"):
                (root / name).mkdir()
            launch.snapshot(root, 0)
            (web / "node_modules").symlink_to(modules, target_is_directory=True)
            env = launch.environment(root)
            env.update(DSA_DEVICE_RACE="1", NO_PROXY="*")
            state["stage"] = "build"
            launch.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(project / "static")],
                       web, env, root / "build.log", 180)
            state["stage"] = "chrome"
            log = root / "chrome.log"
            try:
                launch.run(["node", "node_modules/@playwright/test/cli.js", "test", SPEC, "--workers=1",
                            "--retries=0", "--reporter=list,junit"], web, env, log, 210)
            finally:
                # Never archive a failed browser assertion (it can contain a code).
                if log.exists():
                    text = log.read_text(errors="replace")
                    state["steps"] = re.findall(r"^Race step ([a-z-]+)$", text, re.MULTILINE)
                    state["locations"] = sorted(set(re.findall(r"personal-device-race\.spec\.ts:(\d+):", text)))
            state["receipt"] = verify(root / "browser.xml", archive / "browser.xml")
            state.pop("locations", None)
            state["stage"] = "complete"
        state["verified"] = True
    except (OSError, RuntimeError, ValueError, ElementTree.ParseError, subprocess.SubprocessError) as exc:
        state["error"] = type(exc).__name__
    finally:
        summary = json.dumps(state, ensure_ascii=False, indent=2)
        (archive / "status.json").write_text(summary + "\n")
        print(summary)
    return 0 if state["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
