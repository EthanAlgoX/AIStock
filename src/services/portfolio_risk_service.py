# -*- coding: utf-8 -*-
"""Portfolio risk service for concentration, drawdown and stop-loss proximity."""

from __future__ import annotations

import json
import logging
import math
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from src.config import Config, get_config
from src.repositories.portfolio_repo import PortfolioRepository
from src.services.decision_signal_service import DecisionSignalService
from src.services.decision_signal_summary import summarize_decision_signal
from src.services.portfolio_service import PortfolioService, fx_unverified as _unverified_fx, quote_currency_mismatch

logger = logging.getLogger(__name__)

DEFENSIVE_DECISION_SIGNAL_ACTIONS = ("sell", "reduce", "alert")
_PRICE_LIMITS = {"price_missing", "price_stale"}


def position_price_issue(position: Dict[str, Any]) -> Optional[str]:
    """Check the evidence itself, including snapshots saved before quality flags propagated."""
    price = position.get("last_price")
    if (position.get("price_available") is not True or position.get("price_source") == "missing"
            or type(price) not in (int, float) or not math.isfinite(price) or price <= 0
            or "price_missing" in (position.get("limitations") or [])
            or quote_currency_mismatch(position.get("symbol"), position.get("market"), position.get("currency"),
                                       position.get("quote_currency"))):
        return "price_missing"
    if position.get("price_stale") is not False or "price_stale" in (position.get("limitations") or []):
        return "price_stale"
    return None


def _history_issue(row: Any) -> Optional[str]:
    """A stored numeric equity alone cannot establish that every holding was priced."""
    try:
        account = json.loads(row.payload or "")
        positions = account.get("positions")
        if (not isinstance(positions, list) or _PRICE_LIMITS.intersection(account.get("limitations") or [])
                or any(position_price_issue(position) for position in positions)):
            return "price_unverified"
        return "fx_unverified" if row.fx_stale or _unverified_fx(account) else None
    except (TypeError, ValueError, AttributeError, OverflowError):
        return "price_unverified"


class PortfolioRiskService:
    """Compute portfolio risk blocks on top of replayed snapshot data."""

    def __init__(
        self,
        *,
        repo: Optional[PortfolioRepository] = None,
        portfolio_service: Optional[PortfolioService] = None,
        decision_signal_service: Optional[DecisionSignalService] = None,
        config: Optional[Config] = None,
    ):
        self.repo = repo or PortfolioRepository()
        self.portfolio_service = portfolio_service or PortfolioService(repo=self.repo)
        self.decision_signal_service = decision_signal_service or DecisionSignalService(portfolio_repo=self.repo)
        self.config = config or get_config()
        self._data_manager = None
        self._data_manager_init_error = ""

    def get_risk_report(
        self,
        *,
        account_id: Optional[int] = None,
        as_of: Optional[date] = None,
        cost_method: str = "fifo",
        include_realtime: bool = True,
    ) -> Dict[str, Any]:
        as_of_date = as_of or date.today()
        snapshot = self.portfolio_service.get_portfolio_snapshot(
            account_id=account_id,
            as_of=as_of_date,
            cost_method=cost_method,
            include_realtime=include_realtime,
        )
        return self.risk_from_snapshot(snapshot, account_id=account_id, as_of=as_of_date, cost_method=cost_method)

    def risk_from_snapshot(
        self, snapshot: Dict[str, Any], *, account_id: Optional[int] = None,
        as_of: Optional[date] = None, cost_method: str = "fifo",
    ) -> Dict[str, Any]:
        """Evaluate one captured portfolio without fetching or replacing its prices."""
        as_of_date = as_of or date.fromisoformat(snapshot["as_of"])
        limitations = list(snapshot.get("limitations") or [])
        fx_unverified = _unverified_fx(snapshot)
        for account in snapshot["accounts"]:
            fx_unverified = fx_unverified or _unverified_fx(account)
            for pos in account["positions"]:
                issue = position_price_issue(pos)
                if issue and issue not in limitations:
                    limitations.append(issue)

        thresholds = {
            "concentration_alert_pct": float(getattr(self.config, "portfolio_risk_concentration_alert_pct", 35.0)),
            "drawdown_alert_pct": float(getattr(self.config, "portfolio_risk_drawdown_alert_pct", 15.0)),
            "stop_loss_alert_pct": float(getattr(self.config, "portfolio_risk_stop_loss_alert_pct", 10.0)),
            "stop_loss_near_ratio": float(getattr(self.config, "portfolio_risk_stop_loss_near_ratio", 0.8)),
            "lookback_days": int(getattr(self.config, "portfolio_risk_lookback_days", 180)),
        }

        price_unverified = bool(_PRICE_LIMITS.intersection(limitations))
        exposures = None if price_unverified or fx_unverified else self._converted_exposures(snapshot, as_of_date)
        fx_unverified = fx_unverified or (not price_unverified and exposures is None)
        if fx_unverified and "fx_unverified" not in limitations:
            limitations.append("fx_unverified")
        if exposures is None:
            # Preserve the existing numeric schema, but never rank a partial
            # denominator or use a placeholder equity to calculate a drawdown.
            reason = "price_unverified" if price_unverified else "fx_unverified"
            unavailable = {"available": False, "reason": reason, "alert": False}
            weights = {**unavailable, "total_market_value": 0.0, "top_weight_pct": 0.0}
            concentration = {**weights, "top_positions": []}
            sector_concentration = {
                **weights, "top_sectors": [], "errors": [],
                "coverage": {"classified_count": 0, "unclassified_count": 0, "failed_count": 0},
            }
            drawdown = {**unavailable, "series_points": 0, "excluded_days": 1,
                        "max_drawdown_pct": 0.0, "current_drawdown_pct": 0.0,
                        "fx_stale": fx_unverified}
        else:
            concentration = self._build_concentration(
                snapshot, thresholds["concentration_alert_pct"], exposures,
            )
            sector_concentration = self._build_sector_concentration(
                snapshot, thresholds["concentration_alert_pct"], exposures,
            )
            self._ensure_drawdown_snapshot_window(
                account_id=account_id, as_of_date=as_of_date,
                captured_ids={account["account_id"] for account in snapshot["accounts"]},
                cost_method=cost_method, lookback_days=thresholds["lookback_days"],
            )
            drawdown = self._build_drawdown(
                snapshot=snapshot, account_id=account_id, as_of_date=as_of_date,
                cost_method=cost_method, threshold_pct=thresholds["drawdown_alert_pct"],
                lookback_days=thresholds["lookback_days"],
            )
        stop_loss = self._build_stop_loss(snapshot, thresholds)
        decision_signal_risk = self._build_decision_signal_risk(snapshot)

        return {
            "as_of": as_of_date.isoformat(),
            "account_id": account_id,
            "cost_method": cost_method,
            "currency": snapshot["currency"],
            "data_quality": "partial" if limitations else "ok",
            "limitations": limitations,
            "thresholds": thresholds,
            "concentration": concentration,
            "sector_concentration": sector_concentration,
            "drawdown": drawdown,
            "stop_loss": stop_loss,
            "decision_signal_risk": decision_signal_risk,
        }

    def _build_decision_signal_risk(
        self,
        snapshot: Dict[str, Any],
    ) -> Dict[str, Any]:
        try:
            held_positions = self._held_position_identities(snapshot)
            if not held_positions:
                return self._empty_decision_signal_risk(available=True)
            stock_identities = sorted({
                (position["market"], position["signal_stock_code"])
                for position in held_positions
            })

            defensive_actions = set(DEFENSIVE_DECISION_SIGNAL_ACTIONS)
            latest_by_identity: Dict[Tuple[str, str], Dict[str, Any]] = {}
            page = 1
            while True:
                response = self.decision_signal_service.list_signals(
                    stock_identities=stock_identities,
                    status="active",
                    page=page,
                    page_size=100,
                )
                items = response.get("items", []) if isinstance(response, dict) else []
                for item in items:
                    if str(item.get("action") or "") not in defensive_actions:
                        continue
                    key = (
                        str(item.get("market") or "").strip().lower(),
                        str(item.get("stock_code") or "").strip().upper(),
                    )
                    if key[0] and key[1] and key not in latest_by_identity:
                        latest_by_identity[key] = item
                total = int(response.get("total", 0) or 0) if isinstance(response, dict) else 0
                if page * 100 >= total or not items:
                    break
                page += 1

            risk_items: List[Dict[str, Any]] = []
            action_counts = {action: 0 for action in DEFENSIVE_DECISION_SIGNAL_ACTIONS}
            seen: set[Tuple[Optional[int], str, str, int]] = set()
            for position in held_positions:
                signal = latest_by_identity.get((position["market"], position["signal_stock_code"]))
                summary = summarize_decision_signal(signal)
                if not summary:
                    continue
                action = str(summary.get("action") or "")
                if action not in action_counts:
                    continue
                signal_id = int(summary.get("id") or 0)
                dedupe_key = (position["account_id"], position["market"], position["signal_stock_code"], signal_id)
                if dedupe_key in seen:
                    continue
                seen.add(dedupe_key)
                action_counts[action] += 1
                risk_items.append({
                    "account_id": position["account_id"],
                    "symbol": position["symbol"],
                    "market": position["market"],
                    "signal": summary,
                })

            return {
                "available": True,
                "total": len(risk_items),
                "actions": action_counts,
                "items": risk_items,
            }
        except Exception:
            logger.exception("[PortfolioRiskService] Decision signal risk unavailable")
            return self._empty_decision_signal_risk(available=False)

    @staticmethod
    def _empty_decision_signal_risk(*, available: bool) -> Dict[str, Any]:
        return {
            "available": available,
            "total": 0,
            "actions": {action: 0 for action in DEFENSIVE_DECISION_SIGNAL_ACTIONS},
            "items": [],
        }

    @staticmethod
    def _held_position_identities(snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
        positions: List[Dict[str, Any]] = []
        for account in snapshot.get("accounts", []) or []:
            account_id = account.get("account_id")
            for pos in account.get("positions", []) or []:
                symbol = str(pos.get("symbol") or "").strip().upper()
                market = str(pos.get("market") or "").strip().lower()
                if not symbol or market not in {"cn", "hk", "us"}:
                    continue
                signal_stock_code = DecisionSignalService.normalize_stock_code_for_signal(symbol, market=market)
                positions.append({
                    "account_id": account_id,
                    "symbol": symbol,
                    "market": market,
                    "signal_stock_code": signal_stock_code,
                })
        return positions

    def _ensure_drawdown_snapshot_window(
        self,
        *,
        account_id: Optional[int],
        captured_ids: set[int],
        as_of_date: date,
        cost_method: str,
        lookback_days: int,
    ) -> None:
        if lookback_days <= 0 or not captured_ids:
            return

        accounts = [account for account in self.repo.list_accounts(include_inactive=False)
                    if account.id in captured_ids]
        first_dates = [self.repo.get_first_activity_date(account_id=account.id, as_of=as_of_date)
                       for account in accounts]
        first = min((day for day in first_dates if day is not None), default=as_of_date)
        start_date = max(as_of_date - timedelta(days=lookback_days), first)
        if start_date >= as_of_date:
            return

        existing_rows = self.repo.list_daily_snapshots_for_risk(
            as_of=as_of_date,
            cost_method=cost_method,
            account_id=account_id,
            lookback_days=lookback_days,
        )
        existing_pairs = {(int(row.account_id), row.snapshot_date) for row in existing_rows}
        current_date = start_date
        while current_date < as_of_date:
            for account in accounts:
                if (account.id, current_date) not in existing_pairs:
                    self.portfolio_service.cache_historical_valuation(
                        account=account, as_of=current_date, cost_method=cost_method,
                    )
            current_date += timedelta(days=1)

    def _converted_exposures(
        self, snapshot: Dict[str, Any], as_of_date: date,
    ) -> Optional[List[Tuple[str, str, float]]]:
        """Use the same FX evidence for both rankings, even if the cache changes after capture."""
        exposures = []
        for account in snapshot.get("accounts", []):
            for pos in account.get("positions", []):
                symbol = str(pos.get("symbol") or "").strip().upper()
                if not symbol:
                    continue
                market_value = float(pos.get("market_value_base") or 0.0)
                valuation_currency = str(pos.get("valuation_currency") or account.get("base_currency") or "CNY")
                converted, stale, _ = self.portfolio_service.convert_amount(
                    amount=market_value,
                    from_currency=valuation_currency,
                    to_currency="CNY",
                    as_of_date=as_of_date,
                )
                if stale or not math.isfinite(converted):
                    return None
                market = str(pos.get("market") or account.get("market") or "").strip().lower()
                exposures.append((symbol, market, converted))
        # A concurrent FX refresh can replace a valid rate with a different
        # valid rate. Never mix new numerators with the old portfolio total.
        # Positions are rounded to 8 decimal places and totals to 6.
        if not math.isclose(math.fsum(value for _, _, value in exposures), snapshot["total_market_value"],
                            rel_tol=1e-8, abs_tol=1e-6 * max(1, len(exposures))):
            return None
        return exposures

    @staticmethod
    def _build_concentration(
        snapshot: Dict[str, Any], threshold_pct: float, exposures: List[Tuple[str, str, float]],
    ) -> Dict[str, Any]:
        total_mv = float(snapshot.get("total_market_value", 0.0) or 0.0)
        exposure_by_symbol: Dict[str, float] = {}
        for symbol, _, converted in exposures:
            exposure_by_symbol[symbol] = exposure_by_symbol.get(symbol, 0.0) + converted

        rows = []
        for symbol, exposure in exposure_by_symbol.items():
            weight = (exposure / total_mv * 100.0) if total_mv > 0 else 0.0
            rows.append(
                {
                    "symbol": symbol,
                    "market_value_base": round(exposure, 6),
                    "weight_pct": round(weight, 4),
                    "is_alert": bool(weight >= threshold_pct),
                }
            )
        rows.sort(key=lambda item: item["market_value_base"], reverse=True)

        top_weight = rows[0]["weight_pct"] if rows else 0.0
        return {
            "available": True,
            "total_market_value": round(total_mv, 6),
            "top_weight_pct": round(float(top_weight), 4),
            "alert": bool(top_weight >= threshold_pct),
            "top_positions": rows[:10],
        }

    def _build_sector_concentration(
        self,
        snapshot: Dict[str, Any],
        threshold_pct: float,
        exposures: List[Tuple[str, str, float]],
    ) -> Dict[str, Any]:
        total_mv = float(snapshot.get("total_market_value", 0.0) or 0.0)
        sector_exposure: Dict[str, float] = {}
        sector_symbols: Dict[str, set] = {}
        coverage = {
            "classified_count": 0,
            "unclassified_count": 0,
            "failed_count": 0,
        }
        errors: List[str] = []
        board_cache: Dict[Tuple[str, str], str] = {}

        for symbol, market, converted in exposures:
            sector = self._resolve_primary_sector(
                symbol=symbol,
                market=market,
                board_cache=board_cache,
                coverage=coverage,
                errors=errors,
            )
            sector_exposure[sector] = sector_exposure.get(sector, 0.0) + converted
            sector_symbols.setdefault(sector, set()).add(symbol)

        rows = []
        for sector, exposure in sector_exposure.items():
            weight = (exposure / total_mv * 100.0) if total_mv > 0 else 0.0
            rows.append(
                {
                    "sector": sector,
                    "market_value_base": round(exposure, 6),
                    "weight_pct": round(weight, 4),
                    "symbol_count": len(sector_symbols.get(sector, set())),
                    "is_alert": bool(weight >= threshold_pct),
                }
            )
        rows.sort(key=lambda item: item["market_value_base"], reverse=True)
        top_weight = rows[0]["weight_pct"] if rows else 0.0

        return {
            "available": True,
            "total_market_value": round(total_mv, 6),
            "top_weight_pct": round(float(top_weight), 4),
            "alert": bool(top_weight >= threshold_pct),
            "top_sectors": rows[:10],
            "coverage": coverage,
            "errors": errors[:20],
        }

    def _resolve_primary_sector(
        self,
        *,
        symbol: str,
        market: str,
        board_cache: Dict[Tuple[str, str], str],
        coverage: Dict[str, int],
        errors: List[str],
    ) -> str:
        cache_key = (symbol, market)
        if cache_key in board_cache:
            return board_cache[cache_key]

        if market != "cn":
            coverage["unclassified_count"] += 1
            board_cache[cache_key] = "UNCLASSIFIED"
            return board_cache[cache_key]

        try:
            boards = self._fetch_belong_boards(symbol)
            sector_name = self._pick_primary_board_name(boards)
            if sector_name:
                coverage["classified_count"] += 1
                board_cache[cache_key] = sector_name
                return board_cache[cache_key]
        except Exception as exc:
            coverage["failed_count"] += 1
            errors.append(f"{symbol}: {exc}")

        coverage["unclassified_count"] += 1
        board_cache[cache_key] = "UNCLASSIFIED"
        return board_cache[cache_key]

    def _fetch_belong_boards(self, symbol: str) -> List[Dict[str, Any]]:
        manager = self._get_data_manager()
        if manager is None:
            return []
        result = manager.get_belong_boards(symbol)
        if isinstance(result, list):
            return result
        return []

    @staticmethod
    def _pick_primary_board_name(boards: List[Dict[str, Any]]) -> Optional[str]:
        if not boards:
            return None

        preferred: Optional[str] = None
        fallback: Optional[str] = None
        for item in boards:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            if fallback is None:
                fallback = name
            type_text = str(item.get("type") or "").strip().lower()
            if "行业" in type_text or "industry" in type_text:
                preferred = name
                break
        return preferred or fallback

    def _get_data_manager(self):
        if self._data_manager is not None:
            return self._data_manager
        if self._data_manager_init_error:
            return None
        try:
            from data_provider import DataFetcherManager

            self._data_manager = DataFetcherManager()
            return self._data_manager
        except Exception as exc:  # pragma: no cover - fail-open initialization
            self._data_manager_init_error = str(exc)
            return None

    def _build_drawdown(
        self,
        *,
        snapshot: Dict[str, Any],
        account_id: Optional[int],
        as_of_date: date,
        cost_method: str,
        threshold_pct: float,
        lookback_days: int,
    ) -> Dict[str, Any]:
        rows = self.repo.list_daily_snapshots_for_risk(
            as_of=as_of_date,
            cost_method=cost_method,
            account_id=account_id,
            lookback_days=lookback_days,
        )
        # Use one coherent set of accounts per date. Dropping just the account
        # with a missing price can look like a very large portfolio loss.
        accounts = {account["account_id"] for account in snapshot["accounts"]}
        by_day: Dict[date, Dict[int, Any]] = {}
        for row in rows:
            if row.snapshot_date < as_of_date and row.account_id in accounts:
                by_day.setdefault(row.snapshot_date, {})[row.account_id] = row

        series: List[float] = []
        history_issues = set()
        excluded = 0
        for day, members in sorted(by_day.items()):
            issues = {_history_issue(row) for row in members.values()} - {None}
            if members.keys() != accounts:
                issues.add("price_unverified")
            if issues:
                history_issues.update(issues)
                excluded += 1
                continue
            equity = 0.0
            for row in members.values():
                converted, stale, _ = self.portfolio_service.convert_amount(
                    amount=float(row.total_equity), from_currency=str(row.base_currency or "CNY"),
                    to_currency="CNY", as_of_date=day,
                )
                if stale or not math.isfinite(converted):
                    history_issues.add("fx_unverified")
                    excluded += 1
                    break
                equity += converted
            else:
                series.append(equity)

        if accounts:
            # A second reader can replace the same day's cache. Always use
            # the exact equity that supplied this report's current weights.
            series.append(float(snapshot["total_equity"]))
        available = not excluded or len(series) >= 2
        reason = "price_unverified" if "price_unverified" in history_issues else "fx_unverified"
        peak = 0.0
        max_drawdown = 0.0
        current_drawdown = 0.0
        for equity in series:
            peak = max(peak, equity)
            if peak <= 0:
                drawdown = 0.0
            else:
                drawdown = (peak - equity) / peak * 100.0
            max_drawdown = max(max_drawdown, drawdown)
            current_drawdown = drawdown

        return {
            "available": available,
            **({} if available else {"reason": reason}),
            "excluded_days": excluded,
            "series_points": len(series),
            "max_drawdown_pct": round(max_drawdown, 4),
            "current_drawdown_pct": round(current_drawdown, 4),
            "alert": available and max_drawdown >= threshold_pct,
            "fx_stale": "fx_unverified" in history_issues,
        }

    @staticmethod
    def _build_stop_loss(snapshot: Dict[str, Any], thresholds: Dict[str, Any]) -> Dict[str, Any]:
        stop_loss_pct = float(thresholds["stop_loss_alert_pct"])
        near_ratio = float(thresholds["stop_loss_near_ratio"])
        near_threshold = stop_loss_pct * near_ratio

        warnings: List[Dict[str, Any]] = []
        unverified = 0
        verified = 0
        for account in snapshot.get("accounts", []):
            for pos in account.get("positions", []):
                if position_price_issue(pos):
                    unverified += 1
                    continue
                verified += 1
                avg_cost = float(pos.get("avg_cost", 0.0) or 0.0)
                last_price = float(pos.get("last_price", 0.0) or 0.0)
                if avg_cost <= 0:
                    continue
                loss_pct = max(0.0, (avg_cost - last_price) / avg_cost * 100.0)
                if loss_pct < near_threshold:
                    continue
                warnings.append(
                    {
                        "account_id": account.get("account_id"),
                        "symbol": pos.get("symbol"),
                        "avg_cost": round(avg_cost, 8),
                        "last_price": round(last_price, 8),
                        "loss_pct": round(loss_pct, 4),
                        "near_threshold_pct": round(near_threshold, 4),
                        "is_triggered": bool(loss_pct >= stop_loss_pct),
                    }
                )

        warnings.sort(key=lambda item: item["loss_pct"], reverse=True)
        available = not unverified or verified > 0
        return {
            "available": available,
            **({} if available else {"reason": "price_unverified"}),
            "unverified_count": unverified,
            "near_alert": len(warnings) > 0,
            "triggered_count": sum(1 for item in warnings if item["is_triggered"]),
            "near_count": len(warnings),
            "items": warnings[:20],
        }
