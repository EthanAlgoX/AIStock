"""Production Chrome, a disposable portfolio and public quote endpoints only.

Run with the project Python on macOS:
  python3 -I -B scripts/accept_personal_quotes.py             # expired 600519 + live BTCUSDT
  python3 -I -B scripts/accept_personal_quotes.py --cn-live   # in-session 600519 only
  python3 -I -B scripts/accept_personal_quotes.py --cn-preopen  # recent pre-open quote excluded + active BTC
  python3 -I -B scripts/accept_personal_quotes.py --cn-lunch    # same-day quote excluded on the lunch break + active BTC

Requires installed frontend dependencies and the pinned local calendar wheels.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from zoneinfo import ZoneInfo


SPEC = "e2e/personal-quotes.spec.ts"
CN_LIVE_PHASES = {"intraday", "closing_auction"}
REFRESH = "/api/v1/workspace/portfolio-research/refresh"
ENDPOINTS = {
    "qt.gtimg.cn": "/q=sh600519",
    "hq.sinajs.cn": "/list=sh600519",
    "data-api.binance.vision": "/api/v3/ticker/24hr?symbol=BTCUSDT",
}


def observe(root: Path, cn_live: bool) -> None:
    """Restrict provider traffic and capture raw time fields without replacing fetchers."""
    endpoints = dict(ENDPOINTS)
    if cn_live:
        del endpoints["data-api.binance.vision"]
    journal = root / "providers.ndjson"

    def audit(event, args):
        if event == "socket.getaddrinfo" and args[0] not in (*endpoints, "localhost", "127.0.0.1", "::1", None):
            raise PermissionError("Outbound hostname outside public quote scope")
        if event == "http.client.send":
            connection, data = args
            target = endpoints.get(connection.host)
            if (not target or not isinstance(data, bytes)
                    or not data.startswith(f"GET {target} HTTP/1.1\r\n".encode())
                    or any(key in data.lower() for key in (b"authorization:", b"cookie:", b"api-key:"))):
                raise PermissionError("Only anonymous GET for the two public examples is allowed")
        if event == "subprocess.Popen" and Path(args[0]).name not in {"uname", "sysctl", "sw_vers"}:
            raise PermissionError("Child processes disabled for quote acceptance")

    def profile(frame, event, result):
        if event != "return" or result is None:
            return
        name = frame.f_code.co_name
        if name not in ("realtime_quote", "_get_stock_realtime_quote_tencent", "_get_stock_realtime_quote_sina"):
            return
        if "/data_provider/" not in frame.f_code.co_filename:
            return
        values = frame.f_locals
        now = datetime.now(timezone.utc)
        if name == "realtime_quote":
            raw = values["raw"]
            if raw["symbol"] != "BTCUSDT":
                raise ValueError("Unexpected spot symbol")
            stamp = int(raw["closeTime"])
            observed = datetime.fromtimestamp(stamp / 1000, timezone.utc)
            price, host, source, symbol = raw["lastPrice"], "data-api.binance.vision", "binance_spot", "BTCUSDT"
        else:
            fields = values["fields"]
            if name.endswith("tencent"):
                host, source, stamp, fmt = "qt.gtimg.cn", "tencent", fields[30], "%Y%m%d%H%M%S"
            else:
                host, source = "hq.sinajs.cn", "akshare_sina"
                stamp, fmt = f"{fields[30]} {fields[31]}", "%Y-%m-%d %H:%M:%S"
            if values["response"].status_code != 200 or "sh600519" not in values["content"]:
                raise ValueError("Unexpected A-share response")
            observed = datetime.strptime(stamp, fmt).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            price, symbol = fields[3], "600519"
        record = dict(symbol=symbol, host=host, source=source, raw_time=stamp, observed=observed.isoformat(),
                      received=now.isoformat(), age_seconds=(now - observed).total_seconds(), price=float(price),
                      parsed_source=result.source.value, parsed_time=result.provider_timestamp, parsed_price=result.price)
        if symbol == "600519":
            # Check the provider's timestamp in the same pinned exchange calendar
            # as the refresh request. A pre-open or lunch quote can still be recent.
            from src.core.trading_calendar import infer_market_phase
            record["source_phase"] = infer_market_phase("cn", observed).value
            record["received_phase"] = infer_market_phase("cn", now).value
        with journal.open("a") as out:
            print(json.dumps(record, allow_nan=False), file=out)

    sys.addaudithook(audit)
    threading.setprofile(profile)
    sys.setprofile(profile)


def serve() -> None:
    root = Path(os.environ["DSA_PERSONAL_E2E_ROOT"]).resolve()
    project = root / "project"
    if (root.parent != Path("/tmp").resolve() or not root.name.startswith("aistock-quotes.")
            or Path(__file__).resolve() != project / "quote_server.py" or Path.cwd() != project
            or (project / ".env").exists() or Path(os.environ["HOME"]) != root / "home"
            or Path(os.environ["DATABASE_PATH"]) != project / "data/e2e.sqlite"):
        raise RuntimeError("Expected a disposable project")
    sock = socket.socket(fileno=int(os.environ.pop("DSA_QUOTES_FD")))
    token = os.environ.pop("DSA_QUOTES_TOKEN").encode()
    sys.path[:0] = [str(project), str(root / "deps")]
    cn_live = os.environ["DSA_QUOTES_MODE"] == "cn-live"
    observe(root, cn_live)
    import uvicorn
    from server import app
    from src.core.trading_calendar import infer_market_phase
    from starlette.responses import Response

    async def gate(scope, receive, send):
        if scope["type"] == "lifespan":
            return await app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close"})
        if secrets.compare_digest(dict(scope["headers"]).get(b"x-dsa-test", b""), token):
            if scope["method"] == "POST" and scope["path"] == REFRESH:
                now = datetime.now(timezone.utc)
                phases = {key: infer_market_phase(key, now).value for key in ("cn", "us", "hk")}
                with (root / "markets.json").open("x") as out:
                    json.dump(dict(phases, utc=now.isoformat()), out)
            return await app(scope, receive, send)
        return await Response(status_code=403)(scope, receive, send)

    config = uvicorn.Config(gate, host="127.0.0.1", port=sock.getsockname()[1], access_log=False, loop="asyncio")
    uvicorn.Server(config).run(sockets=[sock])


def _check_cn_selection(entries: list, position: dict) -> None:
    """Only the last source can supply the position. Require proof for every skipped quote."""
    sources = [row["source"] for row in entries]
    if sources not in (["tencent"], ["akshare_sina"], ["tencent", "akshare_sina"]):
        raise ValueError("A 股行情源顺序或数量异常")
    if (position.get("price_provider") != sources[-1] or position.get("price_available") is not True
            or position.get("price_stale") is not False or position.get("price_source") != "realtime_quote"):
        raise ValueError("持仓未使用最终的实时行情源")
    local = ZoneInfo("Asia/Shanghai")
    last_received = None
    for row in entries:
        tencent = row["source"] == "tencent"
        fmt = "%Y%m%d%H%M%S" if tencent else "%Y-%m-%d %H:%M:%S"
        observed = datetime.strptime(row["raw_time"], fmt).replace(tzinfo=local)
        received = datetime.fromisoformat(row["received"]).astimezone(local)
        if (row["host"] != ("qt.gtimg.cn" if tencent else "hq.sinajs.cn")
                or observed != datetime.fromisoformat(row["observed"])
                or row.get("received_phase") not in CN_LIVE_PHASES
                or (last_received is not None and received < last_received)):
            raise ValueError("A 股原始回执的来源、时间或采集顺序不符")
        last_received = received
        if row is entries[-1]:
            if row.get("source_phase") not in CN_LIVE_PHASES or observed.date() != received.date():
                raise ValueError("选中的 A 股报价不在当天开市期间")
        elif row["age_seconds"] <= 600 and row.get("source_phase") not in {"premarket", "lunch_break"}:
            raise ValueError("首选行情源的回执无法证明报价已过期或来自休市时段")


def check_providers(root: Path, cn_live: bool, receipt: dict, *, preopen=False, lunch=False) -> list:
    if sum([cn_live, preopen, lunch]) > 1:
        raise ValueError("交易时段冲突")
    entries = [json.loads(line) for line in (root / "providers.ndjson").read_text().splitlines()]
    expected = {"600519"} if cn_live else {"600519", "BTCUSDT"}
    if {entry["symbol"] for entry in entries} != expected or set(receipt["positions"]) != expected:
        raise ValueError("没有收到完整的真实来源回执")
    if cn_live:
        _check_cn_selection(entries, receipt["positions"]["600519"])
    for entry in entries:
        observed = datetime.fromisoformat(entry["observed"])
        received = datetime.fromisoformat(entry["received"])
        age = entry["age_seconds"]
        price = entry["price"]
        position = receipt["positions"][entry["symbol"]]
        if (not math.isfinite(age) or age < 0 or age != (received - observed).total_seconds()
                or datetime.fromisoformat(entry["parsed_time"]) != observed or entry["source"] != entry["parsed_source"]
                or not math.isfinite(price) or price <= 0 or entry["parsed_price"] != price
                or not receipt["start"] <= received.timestamp() * 1000 <= receipt["end"] + 1):
            raise ValueError("原始行情与解析结果或请求时间不一致")
        if cn_live and entry is not entries[-1]:
            continue  # Rejected by the session or age checks above. Never attribute its price to the position.
        if entry["symbol"] == "600519" and not cn_live:
            if (position["price_available"] is not False or position["price_stale"] is not True
                    or position["price_source"] != "missing" or position["alerts"] != ["price_unverified"]):
                raise ValueError("非交易时段的 A 股报价参与了估值或预警")
            if lunch:
                local = ZoneInfo("Asia/Shanghai")
                if (entry.get("received_phase") != "lunch_break"
                        or entry.get("source_phase") not in {"intraday", "lunch_break"}
                        or observed.astimezone(local).date() != received.astimezone(local).date()):
                    raise ValueError("未在午休时采集到当天的上午或午间 A 股报价")
            elif preopen:
                if entry.get("source_phase") != "premarket" or age > 600:
                    raise ValueError("未收到 600 秒内的真实 A 股盘前报价")
            elif age <= 600:
                raise ValueError("没有验证到超过 600 秒的 A 股旧价降级")
        elif (not 0 <= age <= 600 or position["price_date"] != observed.date().isoformat()
              or position["price_provider"] != entry["source"] or position["last_price"] != round(price, 8)):
            raise ValueError("持仓参考价与真实来源、日期或有效期不一致")
    return entries


def wait_ready(process, port, token):
    deadline = time.monotonic() + 150
    while process.poll() is None and time.monotonic() < deadline:
        connection = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            connection.request("GET", "/health", headers={"x-dsa-test": token})
            if connection.getresponse().status == 200:
                return
        except (HTTPException, OSError):
            pass
        finally:
            connection.close()
        time.sleep(0.5)
    raise RuntimeError("临时服务未就绪，请查看 service.log")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--cn-live", action="store_true", help="Require a fresh in-session 600519 quote only")
    modes.add_argument("--cn-preopen", action="store_true", help="Require a recent pre-open 600519 quote to be rejected")
    modes.add_argument("--cn-lunch", action="store_true", help="Require same-day 600519 exclusion during lunch")
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import accept_personal_agent as launch

    os.umask(0o077)
    root = Path(tempfile.mkdtemp(prefix="aistock-quotes.", dir="/tmp")).resolve()
    print(f"公开行情验收目录 {root}", flush=True)
    mode = "cn-live" if args.cn_live else "cn-preopen" if args.cn_preopen else "cn-lunch" if args.cn_lunch else "off-hours"
    state = {"mode": mode, "browser": "not_run", "verified": False}
    status = root / "status.json"
    project, web = root / "project", root / "web"
    launch.SPECS = [SPEC]
    launch.BROWSER_CASES = {"公开行情 · " + mode}
    try:
        modules = launch.WEB / "node_modules"
        wheels = launch.SOURCE / ".artifacts/personal-acceptance/wheels"
        if (not launch.CHROME.is_file() or not shutil.which("node") or not wheels.is_dir()
                or not all((modules / p).is_file() for p in ("vite/bin/vite.js", "@playwright/test/cli.js"))):
            raise RuntimeError("需要本机 Chrome、Node、已安装的前端依赖和本地交易日历 wheels")
        for folder in ("home", "tmp", "deps"):
            (root / folder).mkdir()
        launch.snapshot(root, 0)
        shutil.copyfile(__file__, project / "quote_server.py")
        (web / "node_modules").symlink_to(modules, target_is_directory=True)
        env = launch.environment(root)
        env.update(AGENT_MODE="false", REALTIME_SOURCE_PRIORITY="tencent,akshare_sina", NO_PROXY="*",
                   DSA_QUOTES_MODE=mode, DSA_QUOTES_TOKEN=secrets.token_hex(32))
        launch.run([sys.executable, "-I", "-B", "-m", "pip", "install", "--disable-pip-version-check",
                    "--no-index", "--find-links", str(wheels), "--no-deps", "--require-hashes", "--no-compile",
                    "--only-binary=:all:", "--target", str(root / "deps"), "-r", "scripts/requirements-personal-calendar.txt"],
                   project, env, root / "calendar.log", 90)
        launch.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(project / "static")],
                   web, env, root / "build.log", 180)
        with socket.socket() as sock, (root / "service.log").open("w") as log:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            if port in (18082, 18084):
                raise RuntimeError("保留端口不可用")
            env["WEBUI_PORT"] = str(port)
            service = subprocess.Popen(
                [sys.executable, "-I", "-B", "quote_server.py"], cwd=project,
                env=dict(env, DSA_QUOTES_FD=str(sock.fileno())), pass_fds=(sock.fileno(),),
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            try:
                wait_ready(service, port, env["DSA_QUOTES_TOKEN"])
                state.update(browser="running", port=port)
                status.write_text(json.dumps(state))
                print("已启动独立服务，正在运行真实 Chrome。", flush=True)
                launch.run(["node", "node_modules/@playwright/test/cli.js", "test", SPEC, "--headed",
                            "--workers=1", "--retries=0", "--reporter=list,junit"],
                           web, env, root / "chrome.log", 145)
                launch.check_results(root / "browser.xml")
                state["browser"] = "passed"
            finally:
                if service.poll() is None:
                    service.terminate()
                    try:
                        service.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        service.kill()
                        service.wait()
        markets = json.loads((root / "markets.json").read_text())
        if (markets["cn"] == "unknown" or (markets["cn"] in CN_LIVE_PHASES) != args.cn_live
                or (args.cn_preopen and markets["cn"] != "premarket")
                or (args.cn_lunch and markets["cn"] != "lunch_break")):
            raise ValueError("A 股交易时段与所选验收模式不符")
        receipt = json.loads((root / "quote.json").read_text())
        entries = check_providers(root, args.cn_live, receipt, preopen=args.cn_preopen, lunch=args.cn_lunch)
        state.update(verified=True, chrome=receipt["chrome"], markets=markets, providers=entries)
        return 0
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        if state["browser"] == "running":
            state["browser"] = "failed"
        print(f"公开行情验收未通过 {error}", flush=True)
        return 1
    finally:
        status.write_text(json.dumps(state) + "\n")
        print(status.read_text().strip(), flush=True)


if __name__ == "__main__":
    if Path(__file__).name == "quote_server.py":
        serve()
    else:
        raise SystemExit(main())
