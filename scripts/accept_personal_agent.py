"""Isolated AIStock acceptance runner for macOS.

Run with the project's Python: python3 scripts/accept_personal_agent.py --codex
--preflight checks the build, device fixture and test discovery without listening.
--codex permits one synthetic subscription request. Chrome never sees the real HOME.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener
from xml.etree import ElementTree


SOURCE = Path(__file__).resolve().parents[1]
WEB = SOURCE / "apps" / "dsa-web"
PORT = 18082
ORIGIN = f"http://127.0.0.1:{PORT}"
SPECS = ["e2e/personal-agent.spec.ts", "e2e/personal-device.spec.ts", "e2e/personal-market.spec.ts"]
BROWSER_CASES = {
    "个人助手 · 持仓、确认重试、对账、日报、穿越告警、收件箱和 Codex 预览",
    "行情与账本 · 可信报价、日线顺序和换仓后的告警",
    "只读收件箱 · 窄屏本地模式不会接受配对码",
    "HTTPS 设备配对 · 只读提醒、重复兑换、撤销和退出",
}
CLOUD_FLAG = 1 << 30 if sys.platform == "darwin" else 0
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def files():
    # Only production code, public assets and the selected browser specs. No local
    # data, reports, .env, Git metadata, private configuration or old build.
    for folder in ("src", "api", "bot", "data_provider", "strategies", "templates"):
        for path in (SOURCE / folder).rglob("*"):
            if path.is_file() and path.suffix in {
                ".py", ".json", ".yaml", ".yml", ".md", ".txt", ".html", ".j2", ".css",
            }:
                yield path, Path("project") / path.relative_to(SOURCE)
    for name in ("server.py", "main.py", "webui.py", "scripts/personal_device_fixture.py",
                 "scripts/verify_codex_subscription.py", "scripts/personal_market_fixture.py",
                 "scripts/requirements-personal-calendar.txt"):
        yield SOURCE / name, Path("project") / name
    for folder in ("src", "public"):
        for path in (WEB / folder).rglob("*"):
            if path.is_file() and "__tests__" not in path.parts and ".test." not in path.name:
                yield path, Path("web") / path.relative_to(WEB)
    for name in ("index.html", "package.json", "package-lock.json", "vite.config.ts",
                 "tsconfig.json", "tsconfig.app.json", "tsconfig.node.json", "playwright.config.ts",
                 "tailwind.config.js", *SPECS):
        yield WEB / name, Path("web") / name


def snapshot(root: Path, wait: int):
    plan = [(p, q) for p, q in files() if not any(
        part.startswith(".") or part == "__pycache__" for part in q.parts)]
    limit = time.monotonic() + wait
    last_print = 0.0
    while True:
        pending = [p for p, _ in plan if getattr(p.stat(), "st_flags", 0) & CLOUD_FLAG]
        if not pending:
            break
        if time.monotonic() >= limit:
            (root / "missing.txt").write_text("\n".join(str(p.relative_to(SOURCE)) for p in pending))
            raise RuntimeError(f"{len(pending)} 个 iCloud 文件未下载，例如 {pending[0].relative_to(SOURCE)}。"
                               "请在访达中下载项目，确认同步正常后再运行。")
        if time.monotonic() - last_print >= 30:
            print(f"等待 iCloud 下载 {len(pending)} 个源码文件，下载后自动继续。", flush=True)
            last_print = time.monotonic()
        time.sleep(5)
    for path, rel in plan:
        if path.is_symlink() or not path.resolve().is_relative_to(SOURCE):
            raise RuntimeError(f"拒绝复制链接 {rel}")
        stat = path.stat()
        content = path.read_bytes()
        if (len(content) != stat.st_size or path.stat().st_mtime_ns != stat.st_mtime_ns
                or (path.suffix not in {".png", ".jpg", ".webp", ".ico", ".woff2"} and b"\x00" in content)):
            raise RuntimeError(f"源文件不可用或正在变化，停止验收 {rel}")
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
    if not (root / "project/api/app.py").stat().st_size or not (root / "web/src/App.tsx").stat().st_size:
        raise RuntimeError("缺少应用入口")
    (root / "project/data").mkdir(exist_ok=True)
    print(f"已复制 {len(plan)} 个当前源文件，未复制个人设置、账户和数据库。", flush=True)


def environment(root: Path) -> dict[str, str]:
    return dict(
        HOME=str(root / "home"), TMPDIR=str(root / "tmp"), LANG="en_US.UTF-8",
        PATH=os.environ.get("PATH", os.defpath), PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(root / "deps"),
        LITELLM_LOCAL_MODEL_COST_MAP="True", STOCK_INDEX_REMOTE_UPDATE_ENABLED="false",
        DATABASE_PATH=str(root / "project/data/e2e.sqlite"), LOG_DIR=str(root / "project/logs"),
        ADMIN_ACCESS_MODE="local", AGENT_MODE="true", AGENT_BACKEND="auto", AGENT_ARCH="single",
        AGENT_EVENT_MONITOR_ENABLED="false", SCHEDULE_ENABLED="false",
        DSA_RUNTIME_SCHEDULER_SUPPRESS_START="true", WEBUI_AUTO_BUILD="false", STOCK_LIST="600519",
        WEBUI_HOST="127.0.0.1", WEBUI_PORT=str(PORT), DSA_PERSONAL_E2E_ROOT=str(root),
        DSA_E2E_PYTHON=sys.executable, DSA_E2E_DEPS=str(root / "deps"),
        DSA_PLAYWRIGHT_CHANNEL="chrome", PLAYWRIGHT_JUNIT_OUTPUT_FILE=str(root / "browser.xml"),
    )


def run(cmd, cwd, env, log, timeout):
    with log.open("w") as output:
        result = subprocess.run(cmd, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"步骤失败，请查看 {log}")


def codex(root):
    # Only the read-only provider check is allowed to inherit the signed-in home.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "CODEX_HOME", "LANG") if k in os.environ}
    env.update(TMPDIR=str(root / "tmp"), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               LITELLM_LOCAL_MODEL_COST_MAP="True", STOCK_INDEX_REMOTE_UPDATE_ENABLED="false")
    print("检查 Codex 订阅和工具隔离。通过后只发送一次随机测试码。", flush=True)
    log = root / "subscription.log"
    result = subprocess.run([sys.executable, "-I", "-B", str(root / "project/scripts/verify_codex_subscription.py"),
                             "--exercise"], env=env, cwd=root, text=True, capture_output=True, timeout=110)
    # Do not persist raw provider output, prompts, accounts or config.
    try:
        receipt = json.loads(result.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        raise RuntimeError("未收到 Codex 回执，请检查源码和 Python 环境。") from None
    if not isinstance(receipt, dict):
        raise RuntimeError("Codex 回执格式不正确。")
    receipt = {key: receipt[key] for key in (
        "available", "account_type", "route", "isolation_verified", "model_count", "requested_model",
        "actual_model", "model_source", "backend", "tool_count", "turn_verified", "error_code", "category",
    ) if key in receipt}
    log.write_text(json.dumps(receipt) + "\n")
    print(log.read_text().strip(), flush=True)
    model = receipt.get("requested_model")
    if (result.returncode or receipt.get("available") is not True or receipt.get("error_code") is not None
            or type(receipt.get("model_count")) is not int or receipt["model_count"] < 1
            or receipt.get("route") != "chatgpt_subscription"
            or receipt.get("account_type") != "chatgpt" or receipt.get("isolation_verified") is not True
            or receipt.get("backend") != "codex_app_server" or receipt.get("model_source") not in ("thread", "turn")
            or type(receipt.get("tool_count")) is not int or receipt["tool_count"] != 0
            or receipt.get("turn_verified") is not True or not isinstance(model, str)
            or not model.strip() or model != receipt.get("actual_model")):
        raise RuntimeError("Codex 本次未验证通过，未改用其他后端。")


def setup(root, env):
    web, project = root / "web", root / "project"
    if not CHROME.is_file() or not shutil.which("npm"):
        raise RuntimeError("需要本机 Google Chrome 和 npm。")
    # Alert evaluation refuses to infer an equity session without an exchange
    # calendar. Install pinned wheels in the disposable directory only.
    wheels = SOURCE / ".artifacts" / "personal-acceptance" / "wheels"
    offline = ["--no-index", "--find-links", str(wheels)] if wheels.is_dir() else []
    run([sys.executable, "-I", "-B", "-m", "pip", "install", "--no-input", "--no-deps",
         "--disable-pip-version-check", "--no-compile", "--require-hashes", "--only-binary=:all:",
         "--target", str(root / "deps"), *offline, "-r", "scripts/requirements-personal-calendar.txt"],
        project, env, root / "calendar.log", 120)
    modules = WEB / "node_modules"
    usable = all((modules / pkg).is_file() for pkg in ("vite/bin/vite.js", "@playwright/test/cli.js"))
    if usable and not any(getattr(p.lstat(), "st_flags", 0) & CLOUD_FLAG for p in modules.rglob("*")):
        (web / "node_modules").symlink_to(modules, target_is_directory=True)
    else:
        print("在临时副本按锁文件安装前端依赖…", flush=True)
        run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
            web, env, root / "npm.log", 420)
    print("构建网站并检查 HTTPS 测试环境…", flush=True)
    run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(project / "static")],
        web, env, root / "build.log", 180)
    run([sys.executable, "-I", "-B", "scripts/personal_device_fixture.py", "--check"],
        project, env, root / "device-check.log", 90)
    cmd = ["node", "node_modules/@playwright/test/cli.js", "test", *SPECS]
    run([*cmd, "--list"], web, env, root / "discovery.log", 45)
    discovery = (root / "discovery.log").read_text()
    discovered = [line.rsplit(" › ", 1)[-1] for line in discovery.splitlines() if "[chromium]" in line]
    if len(discovered) != len(BROWSER_CASES) or set(discovered) != BROWSER_CASES:
        raise RuntimeError(f"验收用例未完整加载，请查看 {root / 'discovery.log'}")
    print(discovery, flush=True)
    return cmd


@contextlib.contextmanager
def server(root, env):
    # Never borrow an existing process on the test port.
    with socket.socket() as s:
        s.bind(("127.0.0.1", PORT))
    project = root / "project"
    with (root / "service.log").open("w") as output:
        service = subprocess.Popen(
            [sys.executable, "-B", "-m", "uvicorn", "server:app", "--host", "127.0.0.1",
             "--port", str(PORT), "--no-access-log", "--loop", "asyncio"],
            cwd=project, env=env, stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        try:
            http = build_opener(ProxyHandler({}))
            for _ in range(90):
                if service.poll() is not None:
                    break
                try:
                    with http.open(ORIGIN + "/health", timeout=1) as response:
                        ready = (response.status == 200 and response.url == ORIGIN + "/health"
                                 and (project / "data/e2e.sqlite").is_file())
                except OSError:
                    ready = False
                if ready and service.poll() is None:
                    yield service
                    return
                time.sleep(1)
            raise RuntimeError(f"服务未就绪，请查看 {root / 'service.log'}")
        finally:
            if service.poll() is None:
                service.terminate()
                try:
                    service.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    service.kill()
                    service.wait()


def check_results(report: Path):
    root = ElementTree.parse(report).getroot()
    cases = list(root.iter("testcase"))
    if (len(cases) != len(BROWSER_CASES) or {c.get("name") for c in cases} != BROWSER_CASES
            or any(item.tag in {"skipped", "failure", "error"} for item in root.iter())
            or any(s.get(key, "0") != "0" for s in root.iter() if s.tag in {"testsuites", "testsuite"}
                   for key in ("skipped", "failures", "errors"))):
        raise RuntimeError("浏览器验收不完整，请核对 browser.xml 和 chrome.log。")


def check_device_receipt(report: Path, *, headless: bool, visible_blur: bool) -> None:
    """Keep the two headed cases and the supplementary headless run distinct."""
    cases = [c for c in ElementTree.parse(report).iter("testcase")
             if c.get("name", "").startswith("HTTPS 设备配对 · ")]
    lines = (cases[0].findtext("system-out") or "").splitlines() if len(cases) == 1 else []
    mode = "headless" if headless else "headed"
    state = "Visible unfocused" if visible_blur else "Hidden"
    revoked = "unfocused" if visible_blur else "hidden"
    banners = [s for s in lines if s.startswith("Device browser:")]
    prompts = [s for s in lines if s.startswith("Native notification request blurred the visible inbox.")]
    touch = [s for s in lines if s.startswith("Mobile touch emulation:")]
    ownership = "Notice ownership: second tab blocked, opt-out and tab close released ownership, no replay."
    if (len(banners) != 1 or not re.fullmatch(r"Device browser: chrome [0-9]+(?:\.[0-9]+){3} " + mode, banners[0])
            or lines.count(ownership) != 1
            or touch != ["Mobile touch emulation: host paired, single redemption 200, zero reads while away, resume 200.",
                         "Mobile touch emulation: replay refused, tapped sign-out, browser refresh 401."]
            or len(prompts) != (0 if headless else 1)
            or [s.split(" Chrome tab verified:")[0] for s in lines if " Chrome tab verified:" in s] != [state]
            or [s.split(" device:")[0] for s in lines if s.startswith("Revoked ")] != ["Revoked " + revoked]
            or not any(s.startswith("Foreground resume:") for s in lines)):
        raise RuntimeError("Chrome 运行模式、标签页状态或设备撤销回执不匹配。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", action="store_true", help="Allow one synthetic subscription test")
    parser.add_argument("--preflight", action="store_true", help="Build and check only, no actual turns")
    device = parser.add_mutually_exclusive_group()
    device.add_argument("--device-focus", action="store_true",
                        help="Exercise real tab focus loss while both pages still report visible")
    device.add_argument("--device-hidden-headless", action="store_true",
                        help="Supplementary headless Chrome suite requiring actual hidden tabs")
    parser.add_argument("--keep-open", action="store_true", help="Keep test site open until Ctrl+C")
    args = parser.parse_args()
    if args.preflight and args.codex:
        parser.error("预检不发起模型调用，请移除 --codex")
    if args.device_focus and args.codex:
        parser.error("失焦专项不发起模型调用，请移除 --codex")
    if args.device_hidden_headless and (args.codex or args.keep_open or args.preflight):
        parser.error("无头后台标签页验收须单独运行，禁止模型调用。")
    os.umask(0o077)
    root = Path(tempfile.mkdtemp(prefix="aistock-agent-e2e.", dir="/tmp")).resolve()
    print(f"本次验收目录 {root}", flush=True)
    for folder in ("home", "tmp", "deps"):
        (root / folder).mkdir()
    env = environment(root)
    state = {"browser": "not_run", "codex": "not_requested"}
    if args.device_hidden_headless:
        state["device_check"] = "hidden_headless"
    elif args.device_focus:
        env["DSA_DEVICE_VISIBLE_BLUR"] = "1"
        state["device_check"] = "visible_blur"
    def record():
        (root / "status.json").write_text(json.dumps(state, ensure_ascii=False) + "\n")
    record()
    if args.codex:
        state["codex"] = "not_run"
        record()
    try:
        if not args.preflight:
            with socket.socket() as s:
                try:
                    s.bind(("127.0.0.1", PORT))
                except PermissionError as error:
                    state["preflight_error"] = "listen_permission_denied"
                    raise RuntimeError(f"系统权限禁止验收服务监听 {ORIGIN}，Chrome 尚未运行。") from error
        snapshot(root, 0 if args.preflight else 1800)
        cmd = setup(root, env)
        state["preflight"] = "passed"
        record()
        if args.preflight:
            print("预检完成，尚未执行真实 Chrome 验收。")
            return 0
        with server(root, env) as service:
            print(f"18082 验证服务已就绪 {ORIGIN}", flush=True)
            state["browser"] = "running"
            headless = args.device_hidden_headless
            state["browser_mode"] = "headless" if headless else "headed"
            record()
            print("正在使用无头 Chrome。" if headless else "正在使用独立 Chrome 窗口。", flush=True)
            try:
                flags = [] if headless else ["--headed"]
                run([*cmd, *flags, "--workers=1", "--retries=0", "--reporter=list,junit"],
                    root / "web", env, root / "chrome.log", 410)
                check_results(root / "browser.xml")
                check_device_receipt(root / "browser.xml", headless=headless, visible_blur=args.device_focus)
                state["browser"] = "passed"
            except (OSError, ValueError, RuntimeError, ElementTree.ParseError, subprocess.SubprocessError) as error:
                state["browser"] = "failed"
                print(error)
            record()
            # A failed browser run must never spend a subscription turn on retry.
            if args.codex and state["browser"] == "passed":
                state["codex"] = "running"
                record()
                try:
                    codex(root)
                    state["codex"] = "passed"
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    state["codex"] = "unverified"
                    print(error, flush=True)
                record()
            print("验收结果", state, flush=True)
            if args.keep_open and service.poll() is None:
                print("服务继续运行，可按 Ctrl+C 结束。", flush=True)
                service.wait()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"验收准备失败 {error}", flush=True)
        state["preflight"] = "failed"
    except KeyboardInterrupt:
        if state["codex"] == "running":
            state["codex"] = "unverified"
        if state["browser"] == "running":
            state["browser"] = "interrupted"
        print("测试服务已关闭。")
    finally:
        record()
    return int(state["browser"] != "passed" or (args.codex and state["codex"] != "passed"))


if __name__ == "__main__":
    raise SystemExit(main())
