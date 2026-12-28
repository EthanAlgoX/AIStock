# -*- coding: utf-8 -*-
"""Unit tests for portfolio replay service (P0 PR1 scope)."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from unittest.mock import patch

import pandas as pd
from sqlalchemy.exc import OperationalError
from sqlalchemy import select

from src.config import Config
from src.repositories.portfolio_repo import PortfolioBusyError, PortfolioRepository
from src.services.portfolio_service import _AvgState, PortfolioConflictError, PortfolioOversellError, PortfolioService
from src.storage import DatabaseManager, PortfolioDailySnapshot, PortfolioPosition, PortfolioPositionLot, PortfolioTrade, StockDaily
from tests.portfolio_clock import SHANGHAI_CLOSED, SHANGHAI_OPEN, valuation_clock


class PortfolioServiceTestCase(unittest.TestCase):
    """Portfolio service replay tests for FIFO/AVG and corporate actions."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_path = Path(self.temp_dir.name) / ".env"
        self.db_path = Path(self.temp_dir.name) / "portfolio_test.db"
        self.env_path.write_text(
            "\n".join(
                [
                    "STOCK_LIST=600519",
                    "GEMINI_API_KEY=test",
                    "ADMIN_AUTH_ENABLED=false",
                    f"DATABASE_PATH={self.db_path}",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        os.environ["ENV_FILE"] = str(self.env_path)
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()

        self.db = DatabaseManager.get_instance()
        self.service = PortfolioService()

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self.temp_dir.cleanup()

    def _save_close(self, symbol: str, on_date: date, close: float) -> None:
        df = pd.DataFrame(
            [
                {
                    "date": on_date,
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1.0,
                    "amount": close,
                    "pct_chg": 0.0,
                }
            ]
        )
        self.db.save_daily_data(df, code=symbol, data_source="unit-test")

    def _create_account_with_position(
        self,
        *,
        market: str,
        currency: str,
        symbol: str,
        quantity: float = 10.0,
        price: float = 100.0,
        close: Optional[float] = None,
        close_date: Optional[date] = None,
    ) -> int:
        account = self.service.create_account(name=f"{market}-account", broker="Demo", market=market, base_currency=currency)
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100000,
            currency=currency,
        )
        self.service.record_trade(
            account_id=aid,
            symbol=symbol,
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=quantity,
            price=price,
            market=market,
            currency=currency,
        )
        if close is not None:
            self._save_close(self.service._normalize_symbol(symbol), close_date or date(2026, 1, 3), close)
        return aid

    @valuation_clock(SHANGHAI_OPEN)
    def test_explicit_quote_currency_is_checked_per_lot_and_hk_counter(self):
        aid = self._create_account_with_position(market="hk", currency="CNY", symbol="HK80700")
        self.service.record_trade(account_id=aid, symbol="HK80700", trade_date=date(2026, 1, 2),
                                  side="buy", quantity=10, price=100, market="hk", currency="HKD")
        quote = SimpleNamespace(price=70, currency=" cny ", provider_timestamp=SHANGHAI_OPEN)
        with patch("data_provider.base.DataFetcherManager.get_realtime_quote", return_value=quote) as fetch:
            data = self.service.get_portfolio_snapshot(account_id=aid)
        fetch.assert_called_once()
        positions = {p["currency"]: p for p in data["accounts"][0]["positions"]}
        self.assertEqual(positions["CNY"]["unrealized_pnl_pct"], -30)
        self.assertTrue(positions["CNY"]["price_available"])
        self.assertEqual(positions["HKD"]["total_cost"], 1000)
        self.assertIn("quote_currency_mismatch", positions["HKD"]["limitations"])
        self.assertFalse(positions["HKD"]["price_available"])
        self.assertIsNone(positions["HKD"]["unrealized_pnl_pct"])

    def test_daily_quote_units_are_never_guessed_from_the_account_base_alone(self):
        day = date(2026, 1, 6)
        for market, symbol, currency, usable in [
            ("cn", "SH600519", "USD", False), ("cn", "BJ920748", "USD", False),
            ("us", "AAPL", "CNY", False),
            ("jp", "7203.T", "USD", False), ("kr", "005930.KS", "USD", False),
            ("tw", "2330.TW", "USD", False), ("crypto", "BTCUSDT", "USD", False),
            ("crypto", "ETHUSDT", "USDT", True), ("hk", "HK80700", "CNY", True),
            ("cn", "900901", "USD", True), ("cn", "200012", "HKD", True),
        ]:
            with self.subTest(symbol=symbol):
                aid = self._create_account_with_position(market=market, currency=currency, symbol=symbol,
                                                         close=75, close_date=day)
                snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=day, include_realtime=False)
                position = snapshot["accounts"][0]["positions"][0]
                self.assertEqual(position["currency"], currency)
                self.assertEqual(position["avg_cost"], 100)
                self.assertEqual(position["price_available"], usable)
                self.assertEqual(position["unrealized_pnl_pct"], -25 if usable else None)
                self.assertEqual("quote_currency_mismatch" in snapshot["limitations"], not usable)

    @valuation_clock(SHANGHAI_OPEN)
    def test_unverified_quotes_never_drive_holding_returns(self):
        yesterday = SHANGHAI_OPEN.date() - timedelta(days=1)
        account_id = self._create_account_with_position(
            market="cn", currency="CNY", symbol="600519", close=110.0, close_date=yesterday,
        )
        now = SHANGHAI_OPEN.astimezone(timezone.utc)
        for invalid in [
            {"provider_timestamp": None}, {"provider_timestamp": "2026-01-01"},
            {"provider_timestamp": now.replace(tzinfo=None)}, {"provider_timestamp": now + timedelta(hours=1)},
            {"provider_timestamp": now - timedelta(seconds=601)}, {"is_stale": True},
            {"data_quality": "partial"}, {"price": float("inf")}, {"price": float("nan")}, {"price": True},
        ]:
            quote = SimpleNamespace(**{"price": 500, "provider_timestamp": now, **invalid})
            with self.subTest(invalid=invalid), patch(
                "data_provider.base.DataFetcherManager.get_realtime_quote", return_value=quote,
            ) as fetch:
                snapshot = self.service.get_research_snapshot(account_id=account_id, include_realtime=True)
                position = snapshot["accounts"][0]["positions"][0]
                accept = fetch.call_args.kwargs["accept_quote"]
                fetch.assert_called_once_with("600519", log_final_failure=False, prefer_verified=True, accept_quote=accept)
                self.assertFalse(accept(quote))
                self.assertEqual(position["price_source"], "history_close")
                self.assertTrue(position["price_stale"])
                self.assertEqual(position["last_price"], 110.0)
                for level in (position, snapshot["accounts"][0], snapshot):
                    self.assertEqual(level["data_quality"], "partial")
                    self.assertEqual(level["limitations"], ["price_stale"])

    def test_quotes_require_both_market_instants_and_use_exchange_local_dates(self):
        for symbol, clock, age, expected_date in [
            ("600519", "2026-05-20T09:31:00+08:00", 120, None),  # premarket source
            ("600519", "2026-05-20T09:31:00+08:00", 60, "2026-05-20"),
            ("600519", "2026-05-20T10:00:00+08:00", 600, "2026-05-20"),
            ("600519", "2026-05-20T11:31:00+08:00", 120, None),  # lunch after a valid tick
            ("600519", "2026-05-20T13:01:00+08:00", 120, None),  # lunch source
            ("600519", "2026-05-20T14:59:00+08:00", 60, "2026-05-20"),
            ("600519", "2026-05-20T15:00:00+08:00", 60, None),
            ("600519", "2026-05-23T10:00:00+08:00", 0, None),
            ("HK00700", "2026-05-20T13:01:00+08:00", 120, None),
            ("HK00700", "2026-05-20T13:01:00+08:00", 60, "2026-05-20"),
            ("AAPL", "2026-05-21T01:00:00+08:00", 60, "2026-05-20"),
            ("AAPL", "2026-11-27T12:59:00-05:00", 0, "2026-11-27"),
            ("AAPL", "2026-11-27T13:00:00-05:00", 60, None),  # shortened session
            ("BTCUSDT", "2026-05-24T00:01:00+00:00", 120, "2026-05-23"),
        ]:
            instant = datetime.fromisoformat(clock)
            observed = (instant - timedelta(seconds=age)).astimezone(timezone.utc)
            sample = SimpleNamespace(price=90, provider_timestamp=observed.isoformat())
            with self.subTest(symbol=symbol, clock=clock, age=age), valuation_clock(instant), patch(
                "data_provider.base.DataFetcherManager.get_realtime_quote", return_value=sample,
            ):
                result = self.service._fetch_realtime_position_price(symbol)
                if expected_date is None:
                    self.assertIsNone(result)
                else:
                    self.assertEqual(result.price_date.isoformat(), expected_date)
                    self.assertFalse(result.is_stale)

    def test_early_prefetch_cannot_cross_lunch_while_other_symbols_are_pending(self):
        observed = SHANGHAI_OPEN.replace(hour=11, minute=29)
        with valuation_clock(observed), patch("data_provider.base.DataFetcherManager.get_realtime_quote",
                                              return_value=SimpleNamespace(price=150, provider_timestamp=observed)):
            batch = self.service._prefetch_realtime_position_prices(["600519"])
        self.assertEqual(batch["600519"].price, 150)
        with valuation_clock(observed + timedelta(minutes=2)):
            price = self.service._resolve_position_price(
                symbol="600519", as_of_date=observed.date(), realtime_prices=batch,
            )
            self.assertFalse(price.is_available)
            self.assertTrue(price.is_stale)

    def test_cache_only_and_realtime_fallback_never_mark_an_open_bar_as_final(self):
        today = SHANGHAI_OPEN.date()
        previous = today - timedelta(days=1)
        aid = self._create_account_with_position(
            market="cn", currency="CNY", symbol="600519", close=80, close_date=previous,
        )
        self._save_close("600519", today, 500)
        self._save_close("600519", today + timedelta(days=1), 600)
        with patch("data_provider.base.DataFetcherManager.get_realtime_quote", return_value=None):
            for minute, expected, stale in [(0, 80, True), (899, 80, True), (900, 500, False)]:
                at = SHANGHAI_OPEN.replace(hour=minute // 60, minute=minute % 60)
                for include_realtime in (True, False):
                    with self.subTest(at=at, live=include_realtime), valuation_clock(at):
                        snapshot = self.service.get_research_snapshot(account_id=aid, include_realtime=include_realtime)
                        position = snapshot["accounts"][0]["positions"][0]
                        self.assertEqual(position["last_price"], expected)
                        self.assertEqual(position["price_source"], "history_close")
                        self.assertEqual(position["price_date"], str(previous if stale else today))
                        self.assertEqual(position["price_stale"], stale)
        with valuation_clock(SHANGHAI_CLOSED), patch(
            "data_provider.base.DataFetcherManager.get_realtime_quote", side_effect=AssertionError("historical fetch"),
        ) as live:
            snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=previous)
            position = snapshot["accounts"][0]["positions"][0]
            self.assertEqual(position["last_price"], 80)
            self.assertFalse(position["price_stale"])
            live.assert_not_called()

    def test_close_requires_a_completed_bar_at_write_and_at_read(self):
        for symbol, market, end, day in [
            ("600519", "cn", "2026-05-20T15:00:00+08:00", date(2026, 5, 20)),
            ("HK00700", "hk", "2026-05-20T16:00:00+08:00", date(2026, 5, 20)),
            # US half day closes on Saturday in Shanghai.
            ("AAPL", "us", "2026-11-28T02:00:00+08:00", date(2026, 11, 27)),
            ("BTCUSDT", "crypto", "2026-05-24T08:00:00+08:00", date(2026, 5, 23)),
        ]:
            end = datetime.fromisoformat(end)
            with self.subTest(symbol=symbol), valuation_clock(end + timedelta(hours=4)):
                def cached():
                    return self.service._resolve_position_price(
                        symbol=symbol, market=market, as_of_date=day, include_realtime=False,
                    )

                def save(price, when):
                    self._save_close(symbol, day, price)
                    with self.db.session_scope() as session:
                        bar = session.execute(select(StockDaily).where(
                            StockDaily.code == symbol, StockDaily.date == day,
                        )).scalar_one()
                        bar.updated_at = when.astimezone().replace(tzinfo=None)

                save(1, end - timedelta(seconds=1))
                self.assertFalse(cached().is_available)
                older = day - timedelta(days=3)
                self._save_close(symbol, older, 90)
                self.assertEqual((cached().price, cached().price_date), (90, older))
                self.assertTrue(cached().is_stale)
                with valuation_clock(end + timedelta(days=3)):
                    # Replaying historical dates cannot promote an unfinished bar.
                    self.assertEqual(cached().price, 90)
                save(120, end)
                self.assertEqual((cached().price, cached().price_date), (120, day))
                self.assertFalse(cached().is_stale)

    def test_mixed_market_cache_respects_foreign_half_day_and_holiday(self):
        # Saturday in China is still Friday's half-day in New York. The
        # previous US close was Wednesday because of the Thursday holiday.
        today = date(2026, 11, 28)
        account = self.service.create_account(name="Mixed", broker=None, market="cn", base_currency="USD")
        self.service.record_trade(account_id=account["id"], market="us", currency="USD", symbol="AAPL",
                                  trade_date=date(2026, 11, 20), side="buy", quantity=10, price=100)
        for day, price in [(25, 105), (27, 110), (28, 120)]:
            self._save_close("AAPL", date(2026, 11, day), price)
        for hour, minute, expected in [(1, 59, 105), (2, 0, 110)]:
            at = SHANGHAI_OPEN.replace(month=11, day=28, hour=hour, minute=minute)
            with self.subTest(at=at), valuation_clock(at):
                snapshot = self.service.get_portfolio_snapshot(account_id=account["id"], as_of=today, include_realtime=False)
                position = snapshot["accounts"][0]["positions"][0]
                self.assertEqual(position["last_price"], expected)
                self.assertTrue(position["price_stale"])

    def test_no_calendar_blocks_unverified_equity_samples_but_not_crypto(self):
        today = SHANGHAI_OPEN.date()
        self._save_close("600519", today, 500)
        self._save_close("BTCUSDT", today, 600)
        self._save_close("BTCUSDT", today - timedelta(days=1), 90)
        with valuation_clock(SHANGHAI_OPEN), patch("src.core.trading_calendar._XCALS_AVAILABLE", False), patch(
            "data_provider.base.DataFetcherManager.get_realtime_quote",
            return_value=SimpleNamespace(price=120, provider_timestamp=SHANGHAI_OPEN),
        ):
            missing = self.service._resolve_position_price(symbol="600519", as_of_date=today)
            self.assertFalse(missing.is_available)
            self.assertTrue(missing.is_stale)
            self._save_close("600519", today - timedelta(days=1), 110)
            stale = self.service._resolve_position_price(symbol="600519", as_of_date=today)
            self.assertEqual(stale.price, 110)
            self.assertTrue(stale.is_stale)
            crypto = self.service._resolve_position_price(symbol="BTCUSDT", as_of_date=today)
            self.assertEqual(crypto.price, 120)
            self.assertFalse(crypto.is_stale)
            close = self.service._resolve_position_price(symbol="BTCUSDT", as_of_date=today, include_realtime=False)
            self.assertEqual(close.price, 90)
            self.assertTrue(close.is_stale)

    @valuation_clock(SHANGHAI_OPEN)
    def test_current_snapshot_uses_realtime_price_when_close_missing(self) -> None:
        today = SHANGHAI_OPEN.date()
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=today,
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )

        with patch("data_provider.base.DataFetcherManager.get_realtime_quote", return_value=SimpleNamespace(
                price=125.0, source="unit-test", provider_timestamp=SHANGHAI_OPEN.astimezone(timezone.utc))):
            snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=today, cost_method="fifo")

        pos = snapshot["accounts"][0]["positions"][0]
        self.assertAlmostEqual(pos["last_price"], 125.0, places=6)
        self.assertAlmostEqual(pos["market_value_base"], 1250.0, places=6)
        self.assertAlmostEqual(pos["unrealized_pnl_base"], 250.0, places=6)
        self.assertEqual(pos["price_source"], "realtime_quote")
        self.assertEqual(pos["price_provider"], "unit-test")
        self.assertTrue(pos["price_available"])

    @valuation_clock(SHANGHAI_OPEN)
    def test_current_snapshot_prefers_realtime_price_over_stale_close(self) -> None:
        today = SHANGHAI_OPEN.date()
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=today,
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", today - timedelta(days=1), 110.0)

        observed = SHANGHAI_OPEN.astimezone(timezone.utc)
        with patch("data_provider.base.DataFetcherManager.get_realtime_quote", return_value=SimpleNamespace(
                price=125.0, source="unit-test", provider_timestamp=observed)):
            snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=today, cost_method="fifo")

        pos = snapshot["accounts"][0]["positions"][0]
        self.assertAlmostEqual(pos["last_price"], 125.0, places=6)
        self.assertAlmostEqual(pos["market_value_base"], 1250.0, places=6)
        self.assertAlmostEqual(pos["unrealized_pnl_base"], 250.0, places=6)
        self.assertEqual(pos["price_source"], "realtime_quote")
        self.assertEqual(pos["price_provider"], "unit-test")
        self.assertEqual(pos["price_date"], observed.astimezone(timezone(timedelta(hours=8))).date().isoformat())
        self.assertFalse(pos["price_stale"])
        self.assertTrue(pos["price_available"])

    @valuation_clock(SHANGHAI_OPEN)
    def test_current_snapshot_prefers_realtime_price_over_same_day_close(self) -> None:
        today = SHANGHAI_OPEN.date()
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=today,
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", today, 118.0)

        observed = SHANGHAI_OPEN.astimezone(timezone.utc)
        with patch("data_provider.base.DataFetcherManager.get_realtime_quote", return_value=SimpleNamespace(
                price=125.0, source="unit-test", provider_timestamp=observed)):
            snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=today, cost_method="fifo")

        pos = snapshot["accounts"][0]["positions"][0]
        self.assertAlmostEqual(pos["last_price"], 125.0, places=6)
        self.assertAlmostEqual(pos["market_value_base"], 1250.0, places=6)
        self.assertAlmostEqual(pos["unrealized_pnl_base"], 250.0, places=6)
        self.assertEqual(pos["price_source"], "realtime_quote")
        self.assertEqual(pos["price_provider"], "unit-test")
        self.assertEqual(pos["price_date"], observed.astimezone(timezone(timedelta(hours=8))).date().isoformat())
        self.assertFalse(pos["price_stale"])
        self.assertTrue(pos["price_available"])

    @valuation_clock(SHANGHAI_CLOSED)
    def test_current_snapshot_falls_back_to_close_when_realtime_unavailable(self) -> None:
        today = SHANGHAI_CLOSED.date()
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=today,
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", today, 118.0)

        with patch.object(
            PortfolioService,
            "_fetch_realtime_position_price",
            return_value=None,
        ):
            snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=today, cost_method="fifo")

        pos = snapshot["accounts"][0]["positions"][0]
        self.assertAlmostEqual(pos["last_price"], 118.0, places=6)
        self.assertAlmostEqual(pos["market_value_base"], 1180.0, places=6)
        self.assertAlmostEqual(pos["unrealized_pnl_base"], 180.0, places=6)
        self.assertEqual(pos["price_source"], "history_close")
        self.assertTrue(pos["price_available"])

    @valuation_clock(SHANGHAI_OPEN)
    def test_current_snapshot_can_skip_realtime_quote_for_fast_load(self) -> None:
        today = SHANGHAI_OPEN.date()
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=today,
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", today - timedelta(days=1), 118.0)

        with patch.object(
            PortfolioService,
            "_fetch_realtime_position_price",
            side_effect=AssertionError("fast portfolio snapshot should not fetch realtime quote"),
        ):
            snapshot = self.service.get_portfolio_snapshot(
                account_id=aid,
                as_of=today,
                cost_method="fifo",
                include_realtime=False,
            )

        pos = snapshot["accounts"][0]["positions"][0]
        self.assertAlmostEqual(pos["last_price"], 118.0, places=6)
        self.assertEqual(pos["price_source"], "history_close")
        self.assertEqual(pos["price_date"], (today - timedelta(days=1)).isoformat())
        self.assertTrue(pos["price_stale"])
        self.assertTrue(pos["price_available"])

    @valuation_clock(SHANGHAI_OPEN)
    def test_current_snapshot_does_not_serialize_non_bulk_realtime_prefetch(self) -> None:
        today = SHANGHAI_OPEN.date()
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        for symbol in ["600519", "000001", "300750"]:
            self.service.record_trade(
                account_id=aid,
                symbol=symbol,
                trade_date=today,
                side="buy",
                quantity=10,
                price=100,
                market="cn",
                currency="CNY",
            )

        fetch_state = {"active": 0, "max_active": 0}
        lock = threading.Lock()
        release = threading.Event()
        called_symbols: list[str] = []
        manager_instances: list[object] = []

        class FakeDataFetcherManager:
            def __init__(self) -> None:
                self._fetcher_call_lock = threading.Lock()
                manager_instances.append(self)

            def get_realtime_quote(self, symbol, log_final_failure=True, *, prefer_verified=False, accept_quote=None):
                del log_final_failure
                with self._fetcher_call_lock:
                    with lock:
                        called_symbols.append(symbol)
                        fetch_state["active"] += 1
                        fetch_state["max_active"] = max(fetch_state["max_active"], fetch_state["active"])
                        if fetch_state["active"] >= 2:
                            release.set()
                    release.wait(timeout=1.0)
                    with lock:
                        fetch_state["active"] -= 1
                    return SimpleNamespace(price=125.0, source="unit-test", provider_timestamp=SHANGHAI_OPEN)

        with patch("data_provider.base.DataFetcherManager", new=FakeDataFetcherManager):
            snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=today, cost_method="fifo")

        positions = snapshot["accounts"][0]["positions"]
        self.assertEqual(len(positions), 3)
        self.assertEqual(set(called_symbols), {position["symbol"] for position in positions})
        self.assertGreaterEqual(len(manager_instances), 2)
        self.assertGreaterEqual(fetch_state["max_active"], 2)
        self.assertTrue(all(position["price_source"] == "realtime_quote" for position in positions))
        self.assertTrue(all(position["price_provider"] == "unit-test" for position in positions))

    @valuation_clock(SHANGHAI_OPEN)
    def test_current_snapshot_does_not_serialize_when_bulk_prefetch_cache_misses(self) -> None:
        """Bulk-prefetch path must not share a fetcher manager across workers.

        Reproduces the #1803 regression where ``prefetch_realtime_quotes`` reports a
        full-count result but per-symbol ``get_realtime_quote`` still issues a live
        fetch (mixed markets / cache miss). Each worker must create its own manager
        so manager-owned per-fetcher locks do not re-serialize the requests.
        """

        today = SHANGHAI_OPEN.date()
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        symbols = ["600519", "000001", "300750", "601318", "002594", "600036"]
        for symbol in symbols:
            self.service.record_trade(
                account_id=aid,
                symbol=symbol,
                trade_date=today,
                side="buy",
                quantity=10,
                price=100,
                market="cn",
                currency="CNY",
            )

        fetch_state = {"active": 0, "max_active": 0}
        lock = threading.Lock()
        release = threading.Event()
        manager_instances: list[object] = []
        prefetch_calls: list[list[str]] = []

        class FakeDataFetcherManager:
            def __init__(self) -> None:
                # Per-instance lock mirrors DataFetcherManager._call_fetcher_method,
                # which serializes per-fetcher access through manager-owned locks.
                self._fetcher_call_lock = threading.Lock()
                manager_instances.append(self)

            def prefetch_realtime_quotes(self, stock_codes: list) -> int:
                prefetch_calls.append(list(stock_codes))
                # Report a full-count bulk prefetch, simulating the optimistic
                # "cache fully filled" signal the previous implementation trusted.
                return len(stock_codes)

            def get_realtime_quote(self, symbol, log_final_failure=True, *, prefer_verified=False, accept_quote=None):
                del log_final_failure
                with self._fetcher_call_lock:
                    with lock:
                        fetch_state["active"] += 1
                        fetch_state["max_active"] = max(fetch_state["max_active"], fetch_state["active"])
                        if fetch_state["active"] >= 2:
                            release.set()
                    release.wait(timeout=2.0)
                    with lock:
                        fetch_state["active"] -= 1
                    return SimpleNamespace(price=125.0, source="unit-test", provider_timestamp=SHANGHAI_OPEN)

        with patch("data_provider.base.DataFetcherManager", new=FakeDataFetcherManager):
            snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=today, cost_method="fifo")

        positions = snapshot["accounts"][0]["positions"]
        self.assertEqual(len(positions), len(symbols))
        # Bulk prefetch path must still be exercised for large batches.
        self.assertEqual(len(prefetch_calls), 1)
        self.assertEqual(len(prefetch_calls[0]), len(symbols))
        # One manager warmed the cache; each per-symbol worker created its own.
        self.assertGreaterEqual(len(manager_instances), len(symbols) + 1)
        # Per-worker independent managers must allow real concurrency even when
        # the bulk prefetch claims a full cache fill.
        self.assertGreaterEqual(fetch_state["max_active"], 2)
        self.assertTrue(all(position["price_source"] == "realtime_quote" for position in positions))
        self.assertTrue(all(position["price_provider"] == "unit-test" for position in positions))

    def test_historical_snapshot_marks_missing_price_without_cost_fallback(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )

        with patch.object(
            PortfolioService,
            "_fetch_realtime_position_price",
            side_effect=AssertionError("historical snapshot should not fetch realtime quote"),
        ):
            snapshot = self.service.get_portfolio_snapshot(
                account_id=aid,
                as_of=date(2026, 1, 2),
                cost_method="fifo",
            )

        pos = snapshot["accounts"][0]["positions"][0]
        self.assertEqual(pos["last_price"], 0.0)
        self.assertEqual(pos["market_value_base"], 0.0)
        self.assertEqual(pos["unrealized_pnl_base"], 0.0)
        self.assertEqual(pos["price_source"], "missing")
        self.assertFalse(pos["price_available"])
        self.assertTrue(pos["price_stale"])
        self.assertEqual(snapshot["accounts"][0]["total_market_value"], 0.0)
        self.assertEqual(snapshot["accounts"][0]["unrealized_pnl"], 0.0)

    def test_snapshot_fifo_vs_avg_on_partial_sell(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=100,
            price=10,
            fee=10,
            tax=0,
            market="cn",
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 3),
            side="buy",
            quantity=100,
            price=20,
            fee=10,
            tax=0,
            market="cn",
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 4),
            side="sell",
            quantity=150,
            price=30,
            fee=10,
            tax=5,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 5), 25)

        fifo = self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 5), cost_method="fifo")
        avg = self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 5), cost_method="avg")

        fifo_acc = fifo["accounts"][0]
        avg_acc = avg["accounts"][0]
        self.assertAlmostEqual(fifo_acc["total_equity"], avg_acc["total_equity"], places=6)

        self.assertAlmostEqual(fifo_acc["realized_pnl"], 2470.0, places=6)
        self.assertAlmostEqual(avg_acc["realized_pnl"], 2220.0, places=6)
        self.assertAlmostEqual(fifo_acc["unrealized_pnl"], 245.0, places=6)
        self.assertAlmostEqual(avg_acc["unrealized_pnl"], 495.0, places=6)

        self.assertEqual(len(fifo_acc["positions"]), 1)
        self.assertEqual(len(avg_acc["positions"]), 1)
        self.assertAlmostEqual(fifo_acc["positions"][0]["quantity"], 50.0, places=6)
        self.assertAlmostEqual(avg_acc["positions"][0]["quantity"], 50.0, places=6)

    def test_snapshot_position_price_metadata_uses_backend_values_for_cn_hk_us(self) -> None:
        for market, currency, symbol, close, expected_symbol in [
            ("cn", "CNY", "600519", 12.5, "600519"),
            ("hk", "HKD", "hk700", 420.0, "HK00700"),
            ("us", "USD", "aapl", 210.0, "AAPL"),
        ]:
            with self.subTest(market=market):
                aid = self._create_account_with_position(market=market, currency=currency, symbol=symbol, close=close)
                position = self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 3), cost_method="fifo")["accounts"][0]["positions"][0]

                self.assertEqual(position["symbol"], expected_symbol)
                self.assertEqual(position["price_source"], "history_close")
                self.assertEqual(position["price_date"], "2026-01-03")
                self.assertFalse(position["price_stale"])
                self.assertTrue(position["price_available"])
                self.assertAlmostEqual(position["last_price"], close, places=6)
                self.assertAlmostEqual(position["market_value_base"], close * 10, places=6)
                self.assertAlmostEqual(position["unrealized_pnl_base"], close * 10 - 1000, places=6)
                self.assertAlmostEqual(position["unrealized_pnl_pct"], (close * 10 - 1000) / 1000 * 100, places=6)
                self.assertEqual(position["data_quality"], "ok")
                self.assertEqual(position["limitations"], [])

    def test_default_currency_matches_foreign_trades_actions_and_sales(self):
        for market, symbol, currency in [
            ("jp", "7203.T", "JPY"), ("kr", "005930.KS", "KRW"), ("tw", "2330.TW", "TWD"),
        ]:
            with self.subTest(market=market):
                account = self.service.create_account(name=market, broker=None, market=market, base_currency=currency)
                key = {"account_id": account["id"], "symbol": symbol}
                self.service.record_trade(**key, trade_date=date(2026, 1, 5), side="buy", quantity=2, price=100)
                self.service.record_corporate_action(**key, effective_date=date(2026, 1, 6),
                                                     action_type="cash_dividend", cash_dividend_per_share=2)
                self._save_close(symbol, date(2026, 1, 6), 110)
                snapshot = self.service.get_portfolio_snapshot(account_id=account["id"], as_of=date(2026, 1, 6))
                state = snapshot["accounts"][0]
                self.assertEqual(state["positions"][0]["currency"], currency)
                self.assertEqual(state["total_cash"], -196)
                self.assertEqual(state["total_market_value"], 220)
                self.assertEqual(state["total_equity"], 24)
                self.assertFalse(state["fx_stale"])
                self.service.record_trade(**key, trade_date=date(2026, 1, 7), side="sell",
                                          quantity=1, price=110, currency=currency)

    @valuation_clock(SHANGHAI_CLOSED)
    def test_research_and_position_analysis_do_not_use_placeholder_fx(self):
        from api.v1.endpoints.portfolio import _resolve_position_analysis_context
        from src.services.portfolio_research_service import matching_context

        day = SHANGHAI_CLOSED.date()
        account = self.service.create_account(name="FX", broker=None, market="cn", base_currency="USD")
        key = dict(account_id=account["id"], symbol="600519")
        self.service.record_trade(**key, trade_date=day, side="buy", quantity=10, price=100, currency="CNY")
        self._save_close("600519", day, 150)
        for verified, profit in [(False, None), (True, 70)]:
            if verified:
                self.service.repo.save_fx_rate(from_currency="CNY", to_currency="USD", rate_date=day, rate=0.14)
            research = matching_context(self.service, **key)
            with patch.object(self.service, "_fetch_realtime_position_price", return_value=None):
                direct = _resolve_position_analysis_context(self.service, **key)
            for context in (research, research["positions"][0], direct):
                with self.subTest(verified=verified, fields=len(context)):
                    self.assertEqual((context["currency"], context["valuation_currency"]), ("CNY", "USD"))
                    self.assertEqual("fx_unverified" in context["limitations"], not verified)
                    self.assertEqual(context["unrealized_pnl_base"], profit)
                    self.assertEqual(context["unrealized_pnl_pct"], 50)
            self.assertEqual(research["market_value_base"], 210 if verified else None)

    def test_aggregate_inherits_missing_fx_of_cny_account(self):
        account = self.service.create_account(name="Mixed", broker=None, market="cn", base_currency="CNY")
        self.service.record_cash_ledger(account_id=account["id"], event_date=date(2026, 1, 5),
                                        direction="in", amount=100.0, currency="USD")
        snapshot = self.service.get_portfolio_snapshot(account_id=account["id"], as_of=date(2026, 1, 5))
        self.assertTrue(snapshot["accounts"][0]["fx_stale"])
        self.assertTrue(snapshot["fx_stale"])
        for level in (snapshot, snapshot["accounts"][0]):
            self.assertEqual(level["data_quality"], "partial")
            self.assertEqual(level["limitations"], ["fx_unverified"])
            self.assertEqual(level["total_cash"], 100)

    def test_snapshot_converts_using_newer_inverse_rate_without_looking_ahead(self):
        day = date(2026, 1, 6)
        account = self.service.create_account(name="Mixed", broker=None, market="cn", base_currency="CNY")
        self.service.record_trade(account_id=account["id"], market="us", currency="USD", symbol="AAPL",
                                  trade_date=date(2026, 1, 5), side="buy", quantity=2, price=100)
        self._save_close("AAPL", day, 110)
        self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=date(2026, 1, 5), rate=6)
        self.service.repo.save_fx_rate(from_currency="CNY", to_currency="USD", rate_date=day, rate=1 / 7)
        self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=date(2026, 1, 7), rate=8)
        snapshot = self.service.get_portfolio_snapshot(account_id=account["id"], as_of=day)
        self.assertFalse(snapshot["fx_stale"])
        self.assertEqual(snapshot["total_market_value"], 1540)
        self.assertEqual(snapshot["total_equity"], 140)
        for stale, expected, direction in [(True, 70.0, "inverse_rate"), (False, 65.0, "direct_rate")]:
            self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=day,
                                           rate=6.5, is_stale=stale)
            amount, fx_stale, source = self.service.convert_amount(
                from_currency="USD", to_currency="CNY", as_of_date=day, amount=10,
            )
            self.assertEqual((amount, fx_stale, source), (expected, False, direction))

    def test_jp_kr_portfolio_snapshot_marks_partial_valuation_boundaries(self) -> None:
        for market, currency, symbol, close in [
            ("jp", "JPY", "7203.T", 3000.0),
            ("kr", "KRW", "005930.KS", 70000.0),
        ]:
            with self.subTest(market=market):
                aid = self._create_account_with_position(
                    market=market,
                    currency=currency,
                    symbol=symbol,
                    close=close,
                )

                snapshot = self.service.get_portfolio_snapshot(
                    account_id=aid,
                    as_of=date(2026, 1, 3),
                    cost_method="fifo",
                )
                account = snapshot["accounts"][0]
                position = account["positions"][0]

                self.assertEqual(account["market"], market)
                self.assertEqual(account["base_currency"], currency)
                self.assertEqual(account["data_quality"], "partial")
                self.assertEqual(
                    account["limitations"],
                    [
                        "realtime_quote_best_effort",
                        "fx_and_cost_basis_partial",
                        "sector_and_risk_metrics_limited",
                    ],
                )
                self.assertEqual(position["symbol"], symbol)
                self.assertEqual(position["data_quality"], "partial")
                self.assertIn("fx_and_cost_basis_partial", position["limitations"])

    def test_aggregate_snapshot_marks_partial_when_any_account_has_limitations(self) -> None:
        self._create_account_with_position(
            market="cn",
            currency="CNY",
            symbol="600519",
            close=120.0,
        )
        self._create_account_with_position(
            market="jp",
            currency="JPY",
            symbol="7203.T",
            close=3000.0,
        )
        self.service.repo.save_fx_rate(from_currency="JPY", to_currency="CNY", rate_date=date(2026, 1, 3), rate=0.05)

        snapshot = self.service.get_portfolio_snapshot(
            as_of=date(2026, 1, 3),
            cost_method="fifo",
        )

        self.assertEqual(snapshot["account_count"], 2)
        self.assertEqual(snapshot["data_quality"], "partial")
        self.assertEqual(
            snapshot["limitations"],
            [
                "realtime_quote_best_effort",
                "fx_and_cost_basis_partial",
                "sector_and_risk_metrics_limited",
            ],
        )

    def test_snapshot_marks_stale_close_and_missing_price(self) -> None:
        aid = self._create_account_with_position(
            market="cn",
            currency="CNY",
            symbol="600519",
            close=110,
            close_date=date(2026, 1, 2),
        )
        self.service.record_trade(
            account_id=aid,
            symbol="000001",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=5,
            price=20,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 2), 110)

        snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 3), cost_method="fifo")
        positions = {item["symbol"]: item for item in snapshot["accounts"][0]["positions"]}

        stale_close = positions["600519"]
        self.assertEqual(stale_close["data_quality"], "partial")
        self.assertEqual(stale_close["limitations"], ["price_stale"])
        self.assertEqual(stale_close["price_source"], "history_close")
        self.assertEqual(stale_close["price_date"], "2026-01-02")
        self.assertTrue(stale_close["price_stale"])
        self.assertTrue(stale_close["price_available"])
        self.assertAlmostEqual(stale_close["last_price"], 110.0, places=6)
        self.assertAlmostEqual(stale_close["unrealized_pnl_pct"], 10.0, places=6)

        missing = positions["000001"]
        self.assertEqual(missing["data_quality"], "partial")
        self.assertEqual(missing["limitations"], ["price_missing"])
        for level in (snapshot, snapshot["accounts"][0]):
            self.assertEqual(level["data_quality"], "partial")
            self.assertCountEqual(level["limitations"], ["price_missing", "price_stale"])
        self.assertEqual(missing["price_source"], "missing")
        self.assertIsNone(missing["price_date"])
        self.assertTrue(missing["price_stale"])
        self.assertFalse(missing["price_available"])
        self.assertAlmostEqual(missing["last_price"], 0.0, places=6)
        self.assertAlmostEqual(missing["market_value_base"], 0.0, places=6)
        self.assertAlmostEqual(missing["unrealized_pnl_base"], 0.0, places=6)
        self.assertIsNone(missing["unrealized_pnl_pct"])

    def test_build_positions_handles_zero_cost_without_division(self) -> None:
        account = SimpleNamespace(base_currency="CNY")

        positions, _, _, _, _ = self.service._build_positions(
            account=account,
            as_of_date=date(2026, 1, 3),
            cost_method="avg",
            fifo_lots={},
            avg_state={("AAPL", "us", "USD"): _AvgState(quantity=10.0, total_cost=0.0)},
        )

        self.assertEqual(len(positions), 1)
        self.assertEqual(positions[0]["price_source"], "missing")
        self.assertIsNone(positions[0]["unrealized_pnl_pct"])
        self.assertAlmostEqual(positions[0]["last_price"], 0.0, places=6)

    def test_symbol_filter_matches_legacy_prefix_suffix_variants(self) -> None:
        account = self.service.create_account(name="Legacy", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        for symbol in ["600519", "SH600519", "600519.SH", "600519.SS"]:
            self.service.repo.add_trade(
                account_id=aid,
                trade_uid=None,
                symbol=symbol,
                market="cn",
                currency="CNY",
                trade_date=date(2026, 1, 2),
                side="buy",
                quantity=1,
                price=10,
                fee=0,
                tax=0,
            )

        rows = self.service.list_trade_events(account_id=aid, symbol="600519", page=1, page_size=20)["items"]
        self.assertEqual({row["symbol"] for row in rows}, {"600519", "SH600519", "600519.SH", "600519.SS"})

    def test_symbol_filter_matches_legacy_hk_variants(self) -> None:
        account = self.service.create_account(name="Legacy HK", broker="Demo", market="hk", base_currency="HKD")
        aid = account["id"]
        for symbol in ["HK00700", "HK700", "00700.HK", "700.HK"]:
            self.service.repo.add_trade(
                account_id=aid,
                trade_uid=None,
                symbol=symbol,
                market="hk",
                currency="HKD",
                trade_date=date(2026, 1, 2),
                side="buy",
                quantity=1,
                price=10,
                fee=0,
                tax=0,
            )

        rows = self.service.list_trade_events(account_id=aid, symbol="HK00700", page=1, page_size=20)["items"]
        self.assertEqual({row["symbol"] for row in rows}, {"HK00700", "HK700", "00700.HK", "700.HK"})

    def test_explicit_exchange_symbol_filter_does_not_match_other_exchanges(self) -> None:
        account = self.service.create_account(name="Mixed", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        for symbol in ["SH000001", "SZ000001", "000001.SH", "000001.SZ"]:
            self.service.repo.add_trade(
                account_id=aid,
                trade_uid=None,
                symbol=symbol,
                market="cn",
                currency="CNY",
                trade_date=date(2026, 1, 2),
                side="buy",
                quantity=1,
                price=10,
                fee=0,
                tax=0,
            )

        rows = self.service.list_trade_events(account_id=aid, symbol="SH000001", page=1, page_size=20)["items"]
        self.assertEqual({row["symbol"] for row in rows}, {"SH000001", "000001.SH"})

    def test_explicit_exchange_symbols_are_preserved_in_position_snapshot_and_validation(self) -> None:
        account = self.service.create_account(name="Explicit", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="SH000001",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=1,
            price=10,
            currency="CNY",
            market="cn",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="000001.SZ",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=1,
            price=10,
            currency="CNY",
            market="cn",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="BJ920748",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=1,
            price=10,
            currency="CNY",
            market="cn",
        )

        sh_trades = self.service.list_trade_events(account_id=aid, symbol="SH000001", page=1, page_size=20)["items"]
        sz_trades = self.service.list_trade_events(account_id=aid, symbol="000001.SZ", page=1, page_size=20)["items"]
        bj_trades = self.service.list_trade_events(account_id=aid, symbol="BJ920748", page=1, page_size=20)["items"]
        self.assertEqual(sh_trades[0]["symbol"], "SH000001")
        self.assertEqual(sz_trades[0]["symbol"], "000001.SZ")
        self.assertEqual(bj_trades[0]["symbol"], "BJ920748")

        snapshot = self.service.get_portfolio_snapshot(
            account_id=aid,
            as_of=date(2026, 1, 4),
            cost_method="fifo",
        )
        symbols = {item["symbol"] for item in snapshot["accounts"][0]["positions"]}
        self.assertEqual(symbols, {"SH000001", "SZ000001", "BJ920748"})

        with self.assertRaises(PortfolioOversellError):
            self.service.record_trade(
                account_id=aid,
                symbol="SZ000001",
                trade_date=date(2026, 1, 5),
                side="sell",
                quantity=2,
                price=10,
                market="cn",
                currency="CNY",
            )

    def test_corporate_actions_dividend_and_split(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=100,
            price=10,
            fee=0,
            tax=0,
            market="cn",
            currency="CNY",
        )
        self.service.record_corporate_action(
            account_id=aid,
            symbol="600519",
            effective_date=date(2026, 1, 3),
            action_type="cash_dividend",
            market="cn",
            currency="CNY",
            cash_dividend_per_share=1.0,
        )
        self.service.record_corporate_action(
            account_id=aid,
            symbol="600519",
            effective_date=date(2026, 1, 4),
            action_type="split_adjustment",
            market="cn",
            currency="CNY",
            split_ratio=2.0,
        )
        self._save_close("600519", date(2026, 1, 5), 6.0)

        snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 5), cost_method="fifo")
        acc = snapshot["accounts"][0]
        pos = acc["positions"][0]

        self.assertAlmostEqual(acc["total_cash"], 9100.0, places=6)
        self.assertAlmostEqual(acc["total_market_value"], 1200.0, places=6)
        self.assertAlmostEqual(acc["total_equity"], 10300.0, places=6)
        self.assertAlmostEqual(pos["quantity"], 200.0, places=6)
        self.assertAlmostEqual(pos["avg_cost"], 5.0, places=6)

    def test_normalize_symbol_preserves_cn_exchange_prefix_and_suffix(self) -> None:
        self.assertEqual(self.service._normalize_symbol("sh600519"), "SH600519")
        self.assertEqual(self.service._normalize_symbol("600519.SH"), "SH600519")
        self.assertEqual(self.service._normalize_symbol("SZ000001"), "SZ000001")
        self.assertEqual(self.service._normalize_symbol("000001.SZ"), "SZ000001")

    def test_explicit_exchange_position_valuation_uses_exchange_qualified_symbol(self) -> None:
        account = self.service.create_account(name="Explicit Valuation", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=20000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="SH600519",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=1,
            price=10,
            currency="CNY",
            market="cn",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="000001.SZ",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=2,
            price=8,
            currency="CNY",
            market="cn",
        )
        self._save_close(self.service._normalize_symbol("SH600519"), date(2026, 1, 3), 12.0)
        self._save_close(self.service._normalize_symbol("000001.SZ"), date(2026, 1, 3), 9.0)

        snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 3), cost_method="fifo")
        positions = {item["symbol"]: item for item in snapshot["accounts"][0]["positions"]}
        self.assertEqual(set(positions), {"SH600519", "SZ000001"})
        self.assertEqual(positions["SH600519"]["price_source"], "history_close")
        self.assertAlmostEqual(positions["SH600519"]["last_price"], 12.0, places=6)
        self.assertEqual(positions["SZ000001"]["price_source"], "history_close")
        self.assertAlmostEqual(positions["SZ000001"]["last_price"], 9.0, places=6)

    def test_same_day_dividend_processed_before_trade(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=2000,
            currency="CNY",
        )
        self.service.record_corporate_action(
            account_id=aid,
            symbol="600519",
            effective_date=date(2026, 1, 2),
            action_type="cash_dividend",
            market="cn",
            currency="CNY",
            cash_dividend_per_share=1.0,
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=100,
            price=10,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 2), 10.0)

        snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 2), cost_method="fifo")
        acc = snapshot["accounts"][0]

        self.assertAlmostEqual(acc["total_cash"], 1000.0, places=6)
        self.assertAlmostEqual(acc["total_market_value"], 1000.0, places=6)
        self.assertAlmostEqual(acc["total_equity"], 2000.0, places=6)

    def test_same_day_split_processed_before_trade(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=2000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=100,
            price=10,
            market="cn",
            currency="CNY",
        )
        self.service.record_corporate_action(
            account_id=aid,
            symbol="600519",
            effective_date=date(2026, 1, 2),
            action_type="split_adjustment",
            market="cn",
            currency="CNY",
            split_ratio=2.0,
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="sell",
            quantity=100,
            price=6,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 2), 6.0)

        snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 2), cost_method="fifo")
        acc = snapshot["accounts"][0]
        pos = acc["positions"][0]

        self.assertAlmostEqual(acc["realized_pnl"], 100.0, places=6)
        self.assertAlmostEqual(acc["total_cash"], 1600.0, places=6)
        self.assertAlmostEqual(pos["quantity"], 100.0, places=6)
        self.assertAlmostEqual(pos["avg_cost"], 5.0, places=6)

    def test_sell_oversell_rejected_before_write(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=10,
            market="cn",
            currency="CNY",
        )

        with self.assertRaises(PortfolioOversellError):
            self.service.record_trade(
                account_id=aid,
                symbol="600519",
                trade_date=date(2026, 1, 3),
                side="sell",
                quantity=20,
                price=11,
                market="cn",
                currency="CNY",
            )

        trades = self.service.list_trade_events(account_id=aid, page=1, page_size=20)
        self.assertEqual(len(trades["items"]), 1)
        self.assertEqual(trades["items"][0]["side"], "buy")

    def test_backdated_sale_cannot_break_a_later_sale_via_manual_csv_or_draft(self) -> None:
        from src.services.portfolio_import_service import PortfolioImportService
        from src.services.portfolio_trade_draft_service import PortfolioTradeDraftService

        for source in ("manual", "csv", "draft"):
            with self.subTest(source=source):
                aid = self._create_account_with_position(market="cn", currency="CNY", symbol="600519")
                trade = dict(account_id=aid, symbol="600519", price=110)
                self.service.record_trade(**trade, trade_date=date(2026, 1, 7), side="sell", quantity=8)
                # Even though the final balance would be positive, the January 7 sale would be short.
                self.service.record_trade(**trade, trade_date=date(2026, 1, 8), side="buy", quantity=10)
                self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 8), include_realtime=False)
                before = self.service.list_trade_events(account_id=aid)
                cache = self._cached_costs(aid)
                self.assertTrue(cache[0] and cache[1])
                if source == "csv":
                    importer = PortfolioImportService(portfolio_service=self.service)
                    content = ("成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号\n"
                               "2026-01-06,600519,卖出,3,110,HT-SELL-001\n")
                    parsed = importer.parse_trade_csv(broker="huatai", content=content.encode())
                    self.assertEqual(parsed["record_count"], 1)
                    result = importer.commit_trade_records(account_id=aid, broker="huatai", records=parsed["records"])
                    self.assertEqual((result["inserted_count"], result["duplicate_count"], result["failed_count"]),
                                     (0, 0, 1))
                    self.assertIn("Oversell detected for 600519 on 2026-01-07", result["errors"][0])
                else:
                    if source == "draft":
                        drafts = PortfolioTradeDraftService()
                        draft = drafts.create(aid, "2026-01-06 卖出 600519 3 股 成交价 110 元")
                    with self.assertRaises(PortfolioOversellError) as ctx:
                        if source == "draft":
                            drafts.confirm(aid, draft["id"])
                        else:
                            self.service.record_trade(**trade, trade_date=date(2026, 1, 6), side="sell", quantity=3)
                    self.assertEqual(ctx.exception.trade_date, date(2026, 1, 7))
                    self.assertEqual(ctx.exception.available_quantity, 7)
                self.assertEqual(self.service.list_trade_events(account_id=aid), before)
                self.assertEqual(self._cached_costs(aid), cache)

    def test_backdated_sale_respects_same_day_trade_order_and_later_split(self) -> None:
        aid = self._create_account_with_position(market="cn", currency="CNY", symbol="600519")
        trade = dict(account_id=aid, symbol="600519", price=100)
        self.service.record_corporate_action(account_id=aid, symbol="600519", effective_date=date(2026, 1, 5),
                                             action_type="split_adjustment", split_ratio=2)
        self.service.record_trade(**trade, trade_date=date(2026, 1, 6), side="sell", quantity=16)
        # Same day as the initial buy. Selling 3 before a 2:1 split would leave only 14, selling 2 works.
        sale = dict(**trade, trade_date=date(2026, 1, 2), side="sell", trade_uid="earlier-sale")
        # A caller that catches the validation error and commits must not persist the invalid fill.
        with self.service.repo.portfolio_write_session() as session:
            with self.assertRaises(PortfolioOversellError) as ctx:
                self.service.record_trade(**sale, quantity=3, session=session)
        self.assertEqual(ctx.exception.available_quantity, 14)
        self.service.record_trade(**sale, quantity=2)
        for method in ("fifo", "avg"):
            snapshot = self.service.get_portfolio_snapshot(
                account_id=aid, cost_method=method, as_of=date(2026, 1, 6), include_realtime=False,
            )
            self.assertEqual(snapshot["accounts"][0]["positions"], [])

    def test_rejected_position_reductions_restore_fifo_avg_and_daily_caches(self) -> None:
        aid = self._create_account_with_position(market="cn", currency="CNY", symbol="600519")
        buy_id = self.service.list_trade_events(account_id=aid)["items"][0]["id"]
        key = dict(account_id=aid, symbol="600519")
        split = self.service.record_corporate_action(**key, effective_date=date(2026, 1, 5),
                                                     action_type="split_adjustment", split_ratio=2)
        day = date(2026, 1, 6)
        self.service.record_trade(**key, trade_date=day, side="sell", quantity=16, price=60)
        for method in ("fifo", "avg"):
            self.service.get_portfolio_snapshot(account_id=aid, as_of=day, cost_method=method, include_realtime=False)

        def caches():
            with self.db.get_session() as session:
                daily = session.execute(select(PortfolioDailySnapshot.id, PortfolioDailySnapshot.payload)
                                        .where(PortfolioDailySnapshot.account_id == aid)
                                        .order_by(PortfolioDailySnapshot.id)).all()
            return self._cached_costs(aid), self._cached_costs(aid, "avg"), daily

        before = caches()
        self.assertEqual(len(before[2]), 2)
        for change in (
            lambda: self.service.delete_trade_event(buy_id),
            lambda: self.service.delete_corporate_action_event(split["id"]),
            lambda: self.service.record_corporate_action(**key, effective_date=day,
                                                         action_type="split_adjustment", split_ratio=0.5),
        ):
            with self.assertRaises(PortfolioOversellError):
                change()
            self.assertEqual(caches(), before)
        self.assertEqual(self.service.list_corporate_action_events(account_id=aid)["total"], 1)
        self.assertEqual(self.service.list_trade_events(account_id=aid)["total"], 2)

    def test_concurrent_backdated_sales_cannot_both_use_the_same_remaining_shares(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        aid = self._create_account_with_position(market="cn", currency="CNY", symbol="600519")
        sale = dict(account_id=aid, symbol="600519", side="sell", price=110)
        self.service.record_trade(**sale, trade_date=date(2026, 1, 8), quantity=8)
        barrier = threading.Barrier(2, timeout=5)

        def sell(day):
            barrier.wait()
            try:
                PortfolioService().record_trade(**sale, trade_date=date(2026, 1, day), quantity=2)
            except PortfolioOversellError as exc:
                return exc.trade_date
            return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(sell, (6, 7))), [None, date(2026, 1, 8)])
        self.assertEqual(self.service.list_trade_events(account_id=aid, side="sell")["total"], 2)

    def test_duplicate_full_close_sell_keeps_conflict_semantics(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=10,
            market="cn",
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="sell",
            quantity=10,
            price=11,
            market="cn",
            currency="CNY",
            trade_uid="sell-full-close-1",
        )

        with self.assertRaises(PortfolioConflictError) as ctx:
            self.service.record_trade(
                account_id=aid,
                symbol="600519",
                trade_date=date(2026, 1, 2),
                side="sell",
                quantity=10,
                price=11,
                market="cn",
                currency="CNY",
                trade_uid="sell-full-close-1",
            )

        self.assertIn("Duplicate trade_uid", str(ctx.exception))

    def _cached_costs(self, account_id: int, method: str = "fifo"):
        with self.db.get_session() as session:
            positions = session.execute(
                select(PortfolioPosition.quantity, PortfolioPosition.avg_cost).where(
                    PortfolioPosition.account_id == account_id, PortfolioPosition.cost_method == method,
                )
            ).all()
            lots = session.execute(
                select(PortfolioPositionLot.remaining_quantity, PortfolioPositionLot.unit_cost).where(
                    PortfolioPositionLot.account_id == account_id, PortfolioPositionLot.cost_method == method,
                ).order_by(PortfolioPositionLot.open_date)
            ).all()
        return positions, lots

    @valuation_clock(SHANGHAI_CLOSED)
    def test_historical_snapshot_keeps_latest_positions_and_lots_per_account_and_method(self) -> None:
        aid = self._create_account_with_position(market="cn", currency="CNY", symbol="600519")
        old = date(2026, 1, 2)
        for day, side, qty, price in [(3, "sell", 10, 110), (4, "buy", 5, 120)]:
            self.service.record_trade(
                account_id=aid, symbol="600519", market="cn", currency="CNY",
                trade_date=date(2026, 1, day), side=side, quantity=qty, price=price,
            )

        def view(day=None, method="fifo"):
            return self.service.get_portfolio_snapshot(
                account_id=aid, as_of=day, cost_method=method, include_realtime=False,
            )["accounts"][0]["positions"]

        self.assertEqual(view()[0]["avg_cost"], 120)
        self.assertEqual(view(old)[0]["avg_cost"], 100)
        self.assertEqual(view(date(2026, 1, 3)), [])
        self.assertEqual(self._cached_costs(aid), ([(5, 120)], [(5, 120)]))
        with self.db.get_session() as session:
            days = session.execute(select(PortfolioDailySnapshot.snapshot_date)).scalars().all()
        self.assertCountEqual(days, [old, date(2026, 1, 3), SHANGHAI_CLOSED.date()])

        # A newer FIFO snapshot must not block the first historical AVG replay
        # or the first FIFO replay in another account.
        view(old, "avg")
        self.assertEqual(self._cached_costs(aid, "avg"), ([(10, 100)], [(10, 100)]))
        self.assertEqual(self._cached_costs(aid), ([(5, 120)], [(5, 120)]))
        other = self._create_account_with_position(market="cn", currency="CNY", symbol="000001")
        self.service.get_portfolio_snapshot(account_id=other, as_of=old, include_realtime=False)
        self.assertEqual(self._cached_costs(other), ([(10, 100)], [(10, 100)]))

        # An empty newer snapshot is authoritative even with no cached rows.
        self.assertEqual(view(date(2026, 1, 3), "avg"), [])
        self.assertEqual(view(old, "avg")[0]["avg_cost"], 100)
        self.assertEqual(self._cached_costs(aid, "avg"), ([], []))
        self.assertEqual(self._cached_costs(aid), ([(5, 120)], [(5, 120)]))

    @valuation_clock(SHANGHAI_CLOSED)
    def test_future_snapshot_neither_replaces_nor_blocks_present_cache(self) -> None:
        aid = self._create_account_with_position(market="cn", currency="CNY", symbol="600519")
        today = SHANGHAI_CLOSED.date()
        tomorrow = today + timedelta(days=1)
        self.service.record_trade(
            account_id=aid, symbol="600519", market="cn", currency="CNY",
            trade_date=tomorrow, side="sell", quantity=10, price=120,
        )
        future = self.service.get_portfolio_snapshot(account_id=aid, as_of=tomorrow, include_realtime=False)
        self.assertEqual(future["accounts"][0]["positions"], [])
        for day in (today, tomorrow):
            self.service.cache_historical_valuation(
                account=self.service.repo.get_account(aid), as_of=day, cost_method="fifo",
            )
        with self.db.get_session() as session:
            self.assertEqual(session.execute(select(PortfolioDailySnapshot)).all(), [])
        self.service.get_portfolio_snapshot(account_id=aid, include_realtime=False)
        self.assertEqual(self._cached_costs(aid), ([(10, 100)], [(10, 100)]))
        self.service.get_portfolio_snapshot(account_id=aid, as_of=tomorrow, include_realtime=False)
        self.assertEqual(self._cached_costs(aid), ([(10, 100)], [(10, 100)]))

        # The same day can still refresh after a verified close is recorded.
        self._save_close("600519", today, 115)
        self.service.get_portfolio_snapshot(account_id=aid, as_of=today, include_realtime=False)
        with self.db.get_session() as session:
            self.assertEqual(session.execute(select(PortfolioPosition.last_price)).scalar_one(), 115)

    def test_backdated_trade_write_invalidates_future_cache(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 3),
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 3), 100.0)
        self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 3), cost_method="fifo")

        with self.db.get_session() as session:
            snapshot_count = session.execute(
                select(PortfolioDailySnapshot).where(PortfolioDailySnapshot.account_id == aid)
            ).scalars().all()
            position_count = session.execute(
                select(PortfolioPosition).where(PortfolioPosition.account_id == aid)
            ).scalars().all()
            lot_count = session.execute(
                select(PortfolioPositionLot).where(PortfolioPositionLot.account_id == aid)
            ).scalars().all()
        self.assertEqual(len(snapshot_count), 1)
        self.assertEqual(len(position_count), 1)
        self.assertEqual(len(lot_count), 1)

        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=5,
            price=80,
            market="cn",
            currency="CNY",
        )

        with self.db.get_session() as session:
            snapshot_rows = session.execute(
                select(PortfolioDailySnapshot).where(PortfolioDailySnapshot.account_id == aid)
            ).scalars().all()
            position_rows = session.execute(
                select(PortfolioPosition).where(PortfolioPosition.account_id == aid)
            ).scalars().all()
            lot_rows = session.execute(
                select(PortfolioPositionLot).where(PortfolioPositionLot.account_id == aid)
            ).scalars().all()
        self.assertEqual(len(snapshot_rows), 0)
        self.assertEqual(len(position_rows), 0)
        self.assertEqual(len(lot_rows), 0)

    def test_delete_trade_invalidates_cache_and_removes_source_event(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000,
            currency="CNY",
        )
        trade = self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 2), 100.0)
        self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 2), cost_method="fifo")

        self.assertTrue(self.service.delete_trade_event(trade["id"]))

        with self.db.get_session() as session:
            trade_rows = session.execute(
                select(PortfolioTrade).where(PortfolioTrade.account_id == aid)
            ).scalars().all()
            snapshot_rows = session.execute(
                select(PortfolioDailySnapshot).where(PortfolioDailySnapshot.account_id == aid)
            ).scalars().all()
            lot_rows = session.execute(
                select(PortfolioPositionLot).where(PortfolioPositionLot.account_id == aid)
            ).scalars().all()
        self.assertEqual(len(trade_rows), 0)
        self.assertEqual(len(snapshot_rows), 0)
        self.assertEqual(len(lot_rows), 0)

    def test_concurrent_sell_race_allows_only_one_write(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=10,
            market="cn",
            currency="CNY",
        )

        barrier = threading.Barrier(3)
        results: list[str] = []
        errors: list[Exception] = []

        def _worker(uid: str) -> None:
            svc = PortfolioService()
            barrier.wait()
            try:
                svc.record_trade(
                    account_id=aid,
                    symbol="600519",
                    trade_date=date(2026, 1, 2),
                    side="sell",
                    quantity=10,
                    price=11,
                    market="cn",
                    currency="CNY",
                    trade_uid=uid,
                )
                results.append(uid)
            except Exception as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        threads = [
            threading.Thread(target=_worker, args=(f"sell-race-{idx}",), daemon=True)
            for idx in range(2)
        ]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()

        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], PortfolioOversellError)

        trades = self.service.list_trade_events(account_id=aid, page=1, page_size=20)
        sell_count = sum(1 for item in trades["items"] if item["side"] == "sell")
        self.assertEqual(sell_count, 1)

    def test_concurrent_duplicate_full_close_sell_keeps_conflict_semantics(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=10,
            market="cn",
            currency="CNY",
        )

        barrier = threading.Barrier(3)
        results: list[str] = []
        errors: list[Exception] = []

        def _worker() -> None:
            svc = PortfolioService()
            barrier.wait()
            try:
                svc.record_trade(
                    account_id=aid,
                    symbol="600519",
                    trade_date=date(2026, 1, 2),
                    side="sell",
                    quantity=10,
                    price=11,
                    market="cn",
                    currency="CNY",
                    trade_uid="dup-race-sell-1",
                )
                results.append("ok")
            except Exception as exc:  # pragma: no cover - asserted below
                errors.append(exc)

        threads = [threading.Thread(target=_worker, daemon=True) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()

        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], PortfolioConflictError)
        self.assertIn("Duplicate trade_uid", str(errors[0]))

    def test_event_symbol_filters_match_legacy_prefixed_symbols(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        self.service.repo.add_trade(
            account_id=aid,
            trade_uid="legacy-prefixed-trade",
            symbol="SH600519",
            market="cn",
            currency="CNY",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=100,
            fee=0,
            tax=0,
        )
        self.service.repo.add_corporate_action(
            account_id=aid,
            symbol="SH600519",
            market="cn",
            currency="CNY",
            effective_date=date(2026, 1, 3),
            action_type="cash_dividend",
            cash_dividend_per_share=1.0,
        )

        trades = self.service.list_trade_events(account_id=aid, symbol="600519", page=1, page_size=20)
        actions = self.service.list_corporate_action_events(account_id=aid, symbol="600519", page=1, page_size=20)

        self.assertEqual(trades["total"], 1)
        self.assertEqual(actions["total"], 1)
        self.assertEqual(trades["items"][0]["symbol"], "SH600519")
        self.assertEqual(actions["items"][0]["symbol"], "SH600519")

    def test_event_symbol_filters_match_legacy_suffix_symbols(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        self.service.repo.add_trade(
            account_id=aid,
            trade_uid="legacy-suffix-trade",
            symbol="600519.SH",
            market="cn",
            currency="CNY",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=100,
            fee=0,
            tax=0,
        )
        self.service.repo.add_corporate_action(
            account_id=aid,
            symbol="600519.SH",
            market="cn",
            currency="CNY",
            effective_date=date(2026, 1, 3),
            action_type="cash_dividend",
            cash_dividend_per_share=1.0,
        )

        trades = self.service.list_trade_events(account_id=aid, symbol="600519", page=1, page_size=20)
        actions = self.service.list_corporate_action_events(account_id=aid, symbol="600519", page=1, page_size=20)

        self.assertEqual(trades["total"], 1)
        self.assertEqual(actions["total"], 1)
        self.assertEqual(trades["items"][0]["symbol"], "600519.SH")
        self.assertEqual(actions["items"][0]["symbol"], "600519.SH")

    def test_event_symbol_filters_match_legacy_hk_variants(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="hk", base_currency="HKD")
        aid = account["id"]

        self.service.repo.add_trade(
            account_id=aid,
            trade_uid="legacy-hk-prefixed-trade",
            symbol="HK700",
            market="hk",
            currency="HKD",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=400,
            fee=0,
            tax=0,
        )
        self.service.repo.add_trade(
            account_id=aid,
            trade_uid="legacy-hk-suffix-trade",
            symbol="00700.HK",
            market="hk",
            currency="HKD",
            trade_date=date(2026, 1, 3),
            side="buy",
            quantity=5,
            price=410,
            fee=0,
            tax=0,
        )
        self.service.repo.add_trade(
            account_id=aid,
            trade_uid="legacy-hk-short-suffix-trade",
            symbol="700.HK",
            market="hk",
            currency="HKD",
            trade_date=date(2026, 1, 4),
            side="buy",
            quantity=3,
            price=415,
            fee=0,
            tax=0,
        )
        self.service.repo.add_corporate_action(
            account_id=aid,
            symbol="HK700",
            market="hk",
            currency="HKD",
            effective_date=date(2026, 1, 4),
            action_type="cash_dividend",
            cash_dividend_per_share=1.0,
        )
        self.service.repo.add_corporate_action(
            account_id=aid,
            symbol="00700.HK",
            market="hk",
            currency="HKD",
            effective_date=date(2026, 1, 5),
            action_type="cash_dividend",
            cash_dividend_per_share=1.5,
        )
        self.service.repo.add_corporate_action(
            account_id=aid,
            symbol="700.HK",
            market="hk",
            currency="HKD",
            effective_date=date(2026, 1, 6),
            action_type="cash_dividend",
            cash_dividend_per_share=2.0,
        )

        trades = self.service.list_trade_events(account_id=aid, symbol="HK00700", page=1, page_size=20)
        actions = self.service.list_corporate_action_events(account_id=aid, symbol="HK00700", page=1, page_size=20)

        self.assertEqual(trades["total"], 3)
        self.assertEqual(actions["total"], 3)
        self.assertEqual({item["symbol"] for item in trades["items"]}, {"HK700", "00700.HK", "700.HK"})
        self.assertEqual({item["symbol"] for item in actions["items"]}, {"HK700", "00700.HK", "700.HK"})

    def test_portfolio_write_session_maps_sqlite_locked_error(self) -> None:
        repo = PortfolioRepository(db_manager=self.db)
        session = self.db.get_session()
        stmt_exc = OperationalError(
            "BEGIN IMMEDIATE",
            None,
            sqlite3.OperationalError("database is locked"),
        )

        with patch.object(self.db, "get_session", return_value=session):
            with patch.object(
                session.connection(),
                "exec_driver_sql",
                side_effect=stmt_exc,
            ):
                with self.assertRaises(PortfolioBusyError):
                    with repo.portfolio_write_session():
                        pass


if __name__ == "__main__":
    unittest.main()
