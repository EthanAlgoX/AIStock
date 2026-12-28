"""Turn one explicit fill into a reviewable ledger draft. No inference or broker calls."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import re
import unicodedata
import uuid

from sqlalchemy import delete, select

from src.core.trading_calendar import get_market_for_stock, get_market_now
from src.services.portfolio_service import PortfolioConflictError, PortfolioService
from src.storage import PortfolioTrade, PortfolioTradeDraft

# Full match only. For example, never extract a trade from a conditional sentence.
_DAY = r"(?:我)?(?:在|于)?\s*(?:(?P<day>今天|昨天|\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)\s*)?"
# Do not split "BUYING" into a buy order for ticker ING. Chinese verbs and
# numeric codes remain unambiguous without whitespace (e.g. 买入AAPL, BUY600519).
_SIDE = r"(?P<side>买入|卖出|持有|持仓|(?:BUY|SELL|HOLD)(?![A-Z]))(?:了)?\s*"
_POSITION = (r"(?P<symbol>\d{6}|HK\d{5}|[A-Z]{1,5}(?:\.[A-Z])?)\s+"
             r"(?P<qty>\d{1,10}(?:\.\d{1,8})?)\s*(?:股|SHARES?)?\s*")
_AMOUNT = r"\d{1,10}(?:\.\d{1,8})?"
_CURRENCY = r"人民币|港元|美元|元|CNY|HKD|USD"
_PRICE = rf"(?P<price>{_AMOUNT})\s*(?P<unit>{_CURRENCY})?"
_CHARGES = (rf"(?:\s*(?:手续费|佣金|FEE)\s*[:=]?\s*(?P<fee>{_AMOUNT})\s*(?P<fee_unit>{_CURRENCY})?)?"
            rf"(?:\s*(?:税费|印花税|TAX)\s*[:=]?\s*(?P<tax>{_AMOUNT})\s*(?P<tax_unit>{_CURRENCY})?)?[。.]?")
_FILL = re.compile(_DAY + _SIDE + _POSITION +
                   r"(?P<label>成交价|单价|价格|成本价?|每股|@|AT|COST)\s*[:=]?\s*" + _PRICE + _CHARGES)
_PRICE_FIRST = re.compile(_DAY + r"(?:以|按)\s*(?P<label>每股)\s*" + _PRICE + r"\s*" +
                          _SIDE + _POSITION + _CHARGES)
_UNITS = {"人民币": "CNY", "元": "CNY", "港元": "HKD", "美元": "USD"}


class PortfolioTradeDraftService:
    def __init__(self):
        self.portfolio = PortfolioService()
        self.repo = self.portfolio.repo

    def _reconcile(self, account_id, symbol, market, currency, quantity, price, *, as_of: date | None):
        """Compare with the ledger through the statement date, or the current ledger if omitted."""
        from src.services.portfolio_research_service import research_symbol
        snapshot = self.portfolio.get_research_snapshot(account_id=account_id, as_of=as_of)
        matches = [p for p in snapshot["accounts"][0]["positions"]
                   if p["market"] == market and p["currency"] == currency
                   and research_symbol(p["symbol"]) == research_symbol(symbol)]
        held = sum(p["quantity"] for p in matches)
        # Dividing an already rounded total by a fractional share magnifies
        # rounding errors. Use the ledger's unit costs for the comparison.
        cost = round(sum(p["avg_cost"] * p["quantity"] for p in matches) / held, 8) if held else None
        quantity_delta = round(quantity - held, 8)
        cost_delta = round(price - cost, 8) if cost is not None else None
        return {"as_of": snapshot["as_of"], "ledger_quantity": held, "ledger_avg_cost": cost,
                "quantity_delta": quantity_delta, "cost_delta": cost_delta,
                "matches": quantity_delta == 0 and cost_delta == 0}

    def create(self, account_id: int, text: str):
        normalized = unicodedata.normalize("NFKC", text).strip().upper().replace(",", " ")
        match = _FILL.fullmatch(normalized) or _PRICE_FIRST.fullmatch(normalized)
        if not match:
            raise ValueError("请一次输入一笔实际成交，例如 2026-01-05 买入 600519 100 股 成交价 120 元。")
        fields = match.groupdict()
        symbol = fields["symbol"]
        market = get_market_for_stock(symbol)
        if market not in {"cn", "hk", "us"}:
            raise ValueError("仅支持六位 A 股代码、HK 加五位代码或美股代码。")
        currency = self.portfolio._default_currency_for_market(market)
        units = [fields[key] for key in ("unit", "fee_unit", "tax_unit")]
        if any(unit and _UNITS.get(unit, unit) != currency for unit in units):
            raise ValueError("币种与证券市场不符，请核实。")
        day = None
        if fields["day"]:
            today = get_market_now(market).date()
            if fields["day"] in {"今天", "昨天"}:
                day = today - timedelta(days=int(fields["day"] == "昨天"))
            else:
                day = date(*map(int, re.split(r"[-/年月]", fields["day"].removesuffix("日"))))
            if day > today:
                raise ValueError("不允许记录未来成交。")
        side = {"买入": "buy", "BUY": "buy", "卖出": "sell", "SELL": "sell"}.get(fields["side"], "holding")
        quantity, price = float(fields["qty"]), float(fields["price"])
        if quantity <= 0 or price <= 0:
            raise ValueError("数量和价格必须为正数。")
        is_cost = fields["label"].startswith("成本") or fields["label"] == "COST"
        if (side == "holding" or is_cost) and (fields["fee"] or fields["tax"]):
            raise ValueError("持仓对账使用单位成本。请仅在实际成交中填写手续费与税费。")
        eligible = bool(day and side != "holding" and not is_cost)
        payload = {"symbol": symbol, "side": side, "quantity": quantity, "price": price, "market": market,
                   "fee": float(fields["fee"] or 0), "tax": float(fields["tax"] or 0),
                   "currency": currency, "trade_date": day.isoformat() if day else None, "can_confirm": eligible}
        comparison = None
        if side == "holding" and is_cost:
            comparison = self._reconcile(account_id, symbol, market, currency, quantity, price, as_of=day)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with self.repo.portfolio_write_session() as session:
            self.portfolio._require_active_account_in_session(session=session, account_id=account_id)
            # A successful confirmation remains queryable after its review window.
            session.execute(delete(PortfolioTradeDraft).where(
                PortfolioTradeDraft.expires_at <= now,
                (PortfolioTradeDraft.trade_id.is_(None)) | (PortfolioTradeDraft.expires_at < now - timedelta(days=30)),
            ))
            draft = PortfolioTradeDraft(id=uuid.uuid4().hex, account_id=account_id,
                                        payload_json=json.dumps(payload), expires_at=now + timedelta(minutes=15))
            session.add(draft)
            return {"id": draft.id, "account_id": account_id, "comparison": comparison, **payload,
                    "expires_at": draft.expires_at.isoformat() + "Z"}

    def confirm(self, account_id: int, draft_id: str):
        # Serialize with manual ledger edits. Confirmation and the trade commit together.
        with self.repo.portfolio_write_session() as session:
            self.portfolio._require_active_account_in_session(session=session, account_id=account_id)
            draft = session.get(PortfolioTradeDraft, draft_id)
            if not draft or draft.account_id != account_id:
                raise ValueError("草稿不存在或已过期，请重新生成。")
            uid = f"draft:{draft_id}"
            if draft.trade_id is not None:
                existing = session.get(PortfolioTrade, draft.trade_id)
                if existing and existing.account_id == account_id and existing.trade_uid == uid:
                    return {"id": draft.trade_id, "replayed": True}
                raise PortfolioConflictError("原记账已删除或调整。")
            if draft.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None):
                raise ValueError("草稿不存在或已过期，请重新生成。")
            item = json.loads(draft.payload_json)
            if not item.pop("can_confirm"):
                raise ValueError("仅有持仓、成本或缺少日期不能记为成交，请补充真实成交信息。")
            item["trade_date"] = date.fromisoformat(item["trade_date"])
            duplicate = session.scalar(select(PortfolioTrade.id).where(
                PortfolioTrade.account_id == account_id,
                PortfolioTrade.symbol.in_(self.portfolio._build_symbol_filter_values(item["symbol"])),
                PortfolioTrade.market == item["market"], PortfolioTrade.side == item["side"],
                PortfolioTrade.trade_date == item["trade_date"], PortfolioTrade.quantity == item["quantity"],
                PortfolioTrade.price == item["price"], PortfolioTrade.currency == item["currency"],
            ))
            if duplicate is not None:
                raise PortfolioConflictError("已有相同成交流水，请核对后使用手工录入。")
            trade = self.portfolio.record_trade(account_id=account_id, session=session, trade_uid=uid, **item)
            draft.trade_id = trade["id"]
            return {**trade, "replayed": False}
