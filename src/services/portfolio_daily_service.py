"""Account briefs from the ledger and locally available closing prices only."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
import json
import logging
import math
from zoneinfo import ZoneInfo

from sqlalchemy import select

from src.notification_targets import custom_bindings, report_binding
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.portfolio_service import PortfolioService
from src.storage import PortfolioAccount, PortfolioDailyBrief, PortfolioDailyPlan
from src.workspace_scope import ContextThreadPoolExecutor

logger = logging.getLogger(__name__)
_ZONES = {"cn": "Asia/Shanghai", "hk": "Asia/Hong_Kong", "us": "America/New_York",
          "kr": "Asia/Seoul", "jp": "Asia/Tokyo", "tw": "Asia/Taipei", "crypto": "UTC"}
_DELIVERY = ContextThreadPoolExecutor(max_workers=2, thread_name_prefix="account-brief")


class _BriefLedger(PortfolioRepository):
    """Collect activity from the very rows replayed for this one account brief."""

    def list_trades(self, account_id: int, as_of: date):
        rows = super().list_trades(account_id, as_of)
        self.fills = [row for row in rows if row.trade_date == as_of]
        return rows

    def list_cash_ledger(self, account_id: int, as_of: date):
        rows = super().list_cash_ledger(account_id, as_of)
        self.transfers = [row for row in rows if row.event_date == as_of]
        return rows

    def activity(self):
        fields = ("deposits", "withdrawals", "buy_amount", "sell_amount", "fees", "taxes")
        amounts = defaultdict(lambda: dict.fromkeys(fields, Decimal(0)))
        for row in self.transfers:
            item = amounts[PortfolioService._normalize_currency(row.currency)]
            item["deposits" if row.direction == "in" else "withdrawals"] += Decimal(str(row.amount))
        for row in self.fills:
            item = amounts[PortfolioService._normalize_currency(row.currency)]
            # Gross turnover is separate from funding. FIFO already applies
            # these charges to purchase cost or sale proceeds during replay.
            side = "buy_amount" if row.side.strip().lower() == "buy" else "sell_amount"
            item[side] += Decimal(str(row.quantity)) * Decimal(str(row.price))
            item["fees"] += Decimal(str(row.fee or 0))
            item["taxes"] += Decimal(str(row.tax or 0))
        for item in amounts.values():
            item["net_deposits"] = item["deposits"] - item["withdrawals"]
        return {currency: {key: float(value) for key, value in item.items()}
                for currency, item in sorted(amounts.items())}


class PortfolioDailyService:
    def __init__(self):
        self.portfolio = PortfolioService()
        self.repo = self.portfolio.repo
        self.db = self.repo.db

    @staticmethod
    def _plan(row, market):
        return {"enabled": bool(row and row.enabled), "notify": bool(row and row.notify),
                "run_at": row.run_at if row else "17:30", "timezone": _ZONES[market],
                "revision": row.revision if row else 0}

    def configure(self, account_id, *, run_at, enabled, notify, revision):
        from src.services.portfolio_service import PortfolioConflictError
        with self.repo.portfolio_write_session() as session:
            account = self.portfolio._require_active_account_in_session(session=session, account_id=account_id)
            row = session.get(PortfolioDailyPlan, account_id)
            if revision != (row.revision if row else 0):
                raise PortfolioConflictError("日报计划已更新，请刷新后重试。")
            if not row:
                row = PortfolioDailyPlan(account_id=account_id)
                session.add(row)
            row.enabled, row.notify, row.run_at = enabled, enabled and notify, run_at
            row.revision = revision + 1
            return self._plan(row, account.market)

    def _summary(self, account, day, *, now=None):
        ledger = _BriefLedger(self.db)
        state = PortfolioService(ledger)._replay_account(
            account=account, as_of_date=day, cost_method="fifo", include_realtime=False, valuation_time=now,
        )["public"]
        positions = []
        totals = {}
        for p in state["positions"]:
            symbol, currency = p["symbol"], p["currency"]
            priced = p["price_available"] and math.isfinite(p["last_price"]) and p["last_price"] > 0
            price = p["last_price"] if priced else None
            previous = None
            if priced:
                previous = self.repo.get_latest_close_with_date(
                    symbol, date.fromisoformat(p["price_date"]) - timedelta(days=1), market=p["market"])
            change = None
            if previous and math.isfinite(previous[0]) and previous[0] > 0:
                change = round((price / previous[0] - 1) * 100, 2)
            total = totals.setdefault(currency, {"cost": 0, "market_value": 0, "unrealized": 0})
            total["cost"] += p["total_cost"]
            if not priced:
                total["market_value"] = None
            elif total["market_value"] is not None:
                total["market_value"] += price * p["quantity"]
            positions.append({
                "symbol": symbol, "market": p["market"], "currency": currency,
                "quantity": p["quantity"], "avg_cost": p["avg_cost"], "price": price,
                "price_date": p["price_date"] if priced else None,
                "previous_date": previous[1].isoformat() if change is not None else None,
                "change_pct": change, "state": "missing" if not priced else "stale" if p["price_stale"] else "current",
            })
        for total in totals.values():
            value = total["market_value"]
            total["market_value"] = round(value, 2) if value is not None else None
            total["unrealized"] = round(value - total["cost"], 2) if value is not None else None
            total["cost"] = round(total["cost"], 2)
        coverage = {state: sum(p["state"] == state for p in positions) for state in ("current", "stale", "missing")}
        return {"account_id": account.id, "as_of": day.isoformat(), "timezone": _ZONES[account.market],
                "coverage": coverage, "positions": positions, "totals": totals, "activity": ledger.activity()}

    def view(self, account_id):
        account = self.portfolio._require_active_account(account_id)
        now = datetime.now(ZoneInfo(_ZONES[account.market]))
        with self.db.get_session() as session:
            plan = self._plan(session.get(PortfolioDailyPlan, account_id), account.market)
            row = session.scalar(select(PortfolioDailyBrief).where(
                PortfolioDailyBrief.account_id == account_id
            ).order_by(PortfolioDailyBrief.report_date.desc()).limit(1))
            latest = None
            if row:
                status = "sending" if row.delivery == "dispatching" else row.delivery
                if status == "sending" and datetime.now(timezone.utc).replace(tzinfo=None) - row.created_at > timedelta(minutes=15):
                    status = "unknown"
                latest = {"report": json.loads(row.content_json), "delivery": status,
                          "created_at": row.created_at.isoformat() + "Z"}
        return {"current": self._summary(account, now.date(), now=now), "plan": plan, "latest": latest}

    def tick(self, now=None):
        """Catch up at most today's brief. A previous day never generates a late push."""
        now = now or datetime.now(timezone.utc)
        with self.db.get_session() as session:
            rows = session.execute(select(PortfolioDailyPlan, PortfolioAccount).join(
                PortfolioAccount, PortfolioDailyPlan.account_id == PortfolioAccount.id
            ).where(PortfolioDailyPlan.enabled.is_(True), PortfolioAccount.is_active.is_(True))).all()
        for plan, account in rows:
            try:
                local = now.astimezone(ZoneInfo(_ZONES[account.market]))
                if local.strftime("%H:%M") >= plan.run_at:
                    self._generate(account, plan, local.date(), now)
            except Exception:
                logger.exception("Account brief generation failed for account %s", account.id)

    def _generate(self, account, plan, day, now):
        key = (account.id, day)
        with self.db.get_session() as session:
            if session.get(PortfolioDailyBrief, key):
                return
        if plan.notify:
            from src.notification import get_config
            config = get_config()
            # Keep only opaque receipts in the queue. A delayed report may
            # not adopt a different recipient just because the plan is unchanged.
            dispatch = partial(self._dispatch, binding=report_binding(config), targets=custom_bindings(config))
        report = self._summary(account, day, now=now)
        with self.repo.portfolio_write_session() as session:
            live = session.get(PortfolioDailyPlan, account.id)
            active = self.repo.get_account_in_session(session=session, account_id=account.id)
            if (not live or not active or active.market != account.market or live.revision != plan.revision
                    or not live.enabled or session.get(PortfolioDailyBrief, key)):
                return
            session.add(PortfolioDailyBrief(
                account_id=account.id, report_date=day, plan_revision=plan.revision,
                content_json=json.dumps(report), delivery="sending" if live.notify else "saved",
                created_at=now.astimezone(timezone.utc).replace(tzinfo=None),
            ))
        if plan.notify:
            # Do not block other scheduler steps, and never replay a possibly sent push.
            _DELIVERY.submit(dispatch, key)

    def _dispatch(self, key, *, binding, targets):
        from sqlalchemy import update
        from src.services.member_service import recheck_member
        from src.notification import NotificationService, get_config
        status = "unknown"
        claimed = False
        try:
            recheck_member()
            # Commit the delivery claim before any I/O. A second worker, or a
            # crash after some receivers accepted, must not replay the report.
            with self.db.session_scope() as session:
                claim = session.execute(update(PortfolioDailyBrief).where(
                    PortfolioDailyBrief.account_id == key[0], PortfolioDailyBrief.report_date == key[1],
                    PortfolioDailyBrief.delivery == "sending",
                ).values(delivery="dispatching"))
                if claim.rowcount != 1:
                    return
            claimed = True
            with self.db.get_session() as session:
                row = session.get(PortfolioDailyBrief, key)
                if not row or row.delivery != "dispatching":
                    return
                report = json.loads(row.content_json)
                revision = row.plan_revision

            def authorized():
                # A previous recipient can block while the user edits the plan.
                # Never hold a ledger transaction open during transport I/O.
                recheck_member()
                with self.db.get_session() as session:
                    account = self.repo.get_account_in_session(session=session, account_id=key[0])
                    now = datetime.now(timezone.utc)
                    if (not account or now.astimezone(ZoneInfo(_ZONES[account.market])).date() != key[1]
                            or report != self._summary(account, key[1], now=now)):
                        return False
                    plan = session.get(PortfolioDailyPlan, key[0])
                    return bool(plan and plan.enabled and plan.notify and plan.revision == revision
                                and report_binding(get_config()) == binding)

            if not authorized():
                status = "superseded"
                return
            notifier = NotificationService()
            channels = notifier.get_channels_for_route("report")
            if not channels:
                status = "no_channel"
                return
            coverage = report["coverage"]
            # No holdings, costs or account names on the lock screen.
            text = (f"持仓日报 · {report['as_of']}\n已生成 {len(report['positions'])} 项持仓摘要。"
                    f"当日收盘价 {coverage['current']}，历史价 {coverage['stale']}，缺少行情 {coverage['missing']}。"
                    "请在持仓管理查看完整账本与变动。")
            result = notifier.send_with_results(
                text, route_type="report", severity="info", dedup_key=f"account-brief:{key[0]}:{key[1]}",
                custom_targets=targets, durable_delivery=True, authorize_target=authorized,
            )
            # Match each configured destination. An aggregate success cannot
            # confirm a missing receipt, even for a single-address webhook.
            expected = set()
            for channel in channels:
                name = channel.value
                expected.update(targets if name == "custom" and targets else [name])
            receipts = {item.channel: item for item in result.channel_results or []}
            accepted = result.dispatched and any(name in receipts and receipts[name].success for name in expected)
            uncertain = result.status in {"timeout", "exception"} or (result.dispatched and any(
                name not in receipts or receipts[name].receipt_unknown for name in expected
            ))
            if uncertain:
                status = "partial_unknown" if accepted else "unknown"
            elif accepted:
                status = "accepted" if all(receipts[name].success for name in expected) else "partial"
            elif expected and all(name in receipts and receipts[name].error_code == "authorization_changed"
                                  for name in expected):
                status = "superseded"
            else:
                status = "failed"
        except Exception:
            logger.warning("Account brief delivery could not be verified")
        finally:
            if claimed:
                with self.db.session_scope() as session:
                    row = session.get(PortfolioDailyBrief, key)
                    if row and row.delivery == "dispatching":
                        row.delivery = status
