"""An explicitly selected Codex tool for a single, read-only FIFO ledger replay."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import re
import sqlite3

from src.agent.tools.execution import check_tool_execution
from src.agent.tools.registry import ToolDefinition, ToolParameter, ToolPolicy

NAME = "get_portfolio_snapshot"
_WIDTH = str.maketrans("０１２３４５６７８９＃－／．", "0123456789#-/.")
_ACCOUNT = re.compile(
    r"(?:账户|账号|帳戶|帳號|\baccount)\s*#\s*(\d+)"
    r"(?![\dA-Za-zＡ-Ｚａ-ｚ_-]|[./]\d|[,，]\d{1,3}(?!\d))", re.I,
)
_CHINESE_DAY = re.compile(r"(?<!\d)([0-9]{4})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*[日号號](?!\d)")
_DAY = re.compile(r"(?<!\d)([0-9]{4})([-/.])([0-9]{1,2})\2([0-9]{1,2})(?!\d|[./-]\d)")
_TODAY = re.compile(r"今天|今日|\btoday\b", re.I)
_AS_OF = re.compile(r"截至|截止(?:到)?|\bas\s+of\b", re.I)
_RANGE_END = re.compile(r"\s*(?:到|至|和|与|[-–—~～]|to\b|and\b)\s*\d", re.I)
# A second, partial or relative date must not silently authorize today's ledger.
_OTHER_DATE = re.compile(
    r"\d\s*[年月日号號]|\d\s*[-/.]\s*\d|\d{8}|[昨明前后]天|[昨明]日|[本上昨下今去明这][年月周季]|"
    r"(?:上|下|这)(?:个)?星期|[上下前后]一?个?交易日|(?:最近|过去|近)\s*[一二三四五六七八九十0-9]|"
    r"\b(?:yesterday|tomorrow|(?:last|next|this)\s+(?:week|month|year))\b", re.I,
)
_FIELDS = (
    "symbol", "market", "currency", "quantity", "avg_cost", "last_price", "price_date",
    "price_available", "price_stale", "market_value_base", "unrealized_pnl_pct",
    "unrealized_pnl_base", "valuation_currency", "limitations",
)


def selected_account(message: str, manifest: dict | None) -> int | None:
    """The model cannot choose an account or inherit one from chat history."""
    ids = (manifest or {}).get("toolIds")
    text = message.translate(_WIDTH)
    if not isinstance(ids, list) or NAME not in ids or len(re.findall(r"#\s*\d", text)) != 1:
        return None
    match = _ACCOUNT.search(text)
    if not match or not re.fullmatch(r"[1-9][0-9]{0,18}", match[1]):
        return None
    if text[match.end():match.end() + 1].isnumeric():
        return None
    value = int(match[1])
    return value if value < 2**63 else None


def selected_day(message: str) -> str | None:
    """Bind access to a single date supplied by the user, defaulting to today."""
    text = _ACCOUNT.sub(" ", message.translate(_WIDTH))
    text = _CHINESE_DAY.sub(r"\1-\2-\3", text)
    match = _DAY.search(text)
    if not match:
        if _OTHER_DATE.search(text) or (_AS_OF.search(text) and not _TODAY.search(text)):
            return None
        return date.today().isoformat()
    rest = text[:match.start()] + " " + text[match.end():]
    if _OTHER_DATE.search(rest) or _TODAY.search(rest) or _RANGE_END.match(text, match.end()):
        return None
    try:
        day = date(int(match[1]), int(match[3]), int(match[4]))
        return day.isoformat() if day <= date.today() else None
    except ValueError:
        return None


def _read(account_id: int, day: date) -> dict:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from src.config import get_config
    from src.repositories.portfolio_repo import PortfolioRepository
    from src.services.portfolio_service import PortfolioService

    # Avoid DatabaseManager's writable initialization, migrations and daily cache.
    uri = Path(get_config().database_path).resolve(strict=True).as_uri() + "?mode=ro"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True, timeout=2))
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA query_only=ON")
            conn.exec_driver_sql("BEGIN")

            class Reader:
                get_session = sessionmaker(bind=conn, expire_on_commit=False)

            service = PortfolioService(PortfolioRepository(Reader()))
            return service.get_research_snapshot(account_id=account_id, include_realtime=False, as_of=day)
    finally:
        engine.dispose()


def _snapshot(account_id: int | None, as_of: str | None) -> dict:
    from src.agent.tools.data_tools import _compact_portfolio_snapshot

    if type(account_id) is not int or not 0 < account_id < 2**63:
        raise ValueError("One explicit account is required")
    day = date.today() if as_of is None else date.fromisoformat(as_of)
    if day > date.today() or (as_of is not None and day.isoformat() != as_of):
        raise ValueError("Expected a non-future ISO date")
    check_tool_execution()
    raw = _read(account_id, day)
    check_tool_execution()
    account, = _compact_portfolio_snapshot(raw, include_positions=True)["accounts"]
    if account["account_id"] != account_id or raw["as_of"] != day.isoformat():
        raise ValueError("Snapshot scope changed")
    # Never return names, brokers, notes, owners, order identifiers or lot hashes.
    return {
        "as_of": raw["as_of"], "cost_method": "fifo", "source": "saved_closes",
        "base_currency": account["base_currency"], "limitations": account["limitations"],
        "total_market_value": account["total_market_value"], "unrealized_pnl": account["unrealized_pnl"],
        "positions": [{k: row.get(k) for k in _FIELDS} for row in account["positions"]],
    }


def definition(account_id: int | None = None, selected_date: str | None = None) -> ToolDefinition:
    def handler(as_of: str | None = None) -> dict:
        if not selected_date or (as_of is not None and as_of != selected_date):
            raise ValueError("Date outside the user's request")
        return _snapshot(account_id, selected_date)

    return ToolDefinition(
        name=NAME, category="data", handler=handler,
        description="Read only the account selected in this message. Returns FIFO holdings and cached closing prices. "
                    "There are no live quotes. Null prices or converted values are unknown, not zero.",
        parameters=[ToolParameter(name="as_of", type="string", required=False,
                                  description="Requested historical close date as YYYY-MM-DD. Omit for today.")],
        policy=ToolPolicy.declared(read_only=True, side_effects=["db_read"], permissions=["portfolio:read"],
                                   cancellation_safe=True),
    )
