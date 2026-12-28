# -*- coding: utf-8 -*-
"""PR2 tests for portfolio CSV import, risk thresholds and FX stale fallback."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import pytest


@pytest.fixture(autouse=True)
def legacy_auth_mode(monkeypatch):
    """Keep existing business tests in their explicit legacy/no-auth mode."""
    monkeypatch.setenv('ADMIN_ACCESS_MODE', 'legacy')
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
from fastapi.testclient import TestClient

try:
    import litellm  # noqa: F401
except ModuleNotFoundError:
    sys.modules["litellm"] = MagicMock()

import src.auth as auth
from api.app import create_app
from src.config import Config
from src.services.decision_signal_service import DecisionSignalService
from src.services.portfolio_alerts import PortfolioRiskAlert, evaluate_portfolio_risk_alert
from src.services.portfolio_import_service import PortfolioImportService
from src.services.portfolio_risk_service import PortfolioRiskService
from src.services.portfolio_service import PortfolioBusyError, PortfolioService
from src.storage import DatabaseManager, PortfolioDailySnapshot, PortfolioPosition, PortfolioPositionLot


def _reset_auth_globals() -> None:
    auth._auth_enabled = None
    auth._session_secret = None
    auth._password_hash_salt = None
    auth._password_hash_stored = None
    auth._rate_limit = {}


class PortfolioPr2TestCase(unittest.TestCase):
    """End-to-end style tests for PR2 import, dedup, risk and fx behavior."""

    def setUp(self) -> None:
        _reset_auth_globals()
        self.temp_dir = tempfile.TemporaryDirectory()
        data_dir = Path(self.temp_dir.name)
        self.env_path = data_dir / ".env"
        self.db_path = data_dir / "portfolio_pr2_test.db"
        self.env_path.write_text(
            "\n".join(
                [
                    "STOCK_LIST=600519",
                    "GEMINI_API_KEY=test",
                    "ADMIN_AUTH_ENABLED=false",
                    "PORTFOLIO_RISK_CONCENTRATION_ALERT_PCT=70.0",
                    "PORTFOLIO_RISK_DRAWDOWN_ALERT_PCT=10.0",
                    "PORTFOLIO_RISK_STOP_LOSS_ALERT_PCT=25.0",
                    "PORTFOLIO_RISK_STOP_LOSS_NEAR_RATIO=0.8",
                    "PORTFOLIO_RISK_LOOKBACK_DAYS=365",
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
        self.import_service = PortfolioImportService(portfolio_service=self.service)
        self.risk_service = PortfolioRiskService(portfolio_service=self.service)
        self._board_fetch_patcher = patch.object(PortfolioRiskService, "_fetch_belong_boards", return_value=[])
        self._board_fetch_patcher.start()
        self.client = TestClient(create_app(static_dir=data_dir / "empty-static"))

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self._board_fetch_patcher.stop()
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
        self.db.save_daily_data(df, code=symbol, data_source="portfolio-pr2-test")

    def _create_position(self, account_id: int, symbol: str, price: float = 100.0, *, market: str = "cn") -> None:
        self.service.record_trade(
            account_id=account_id,
            symbol=symbol,
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=price,
            market=market,
            currency="CNY" if market == "cn" else "USD",
        )
        self._save_close(symbol, date(2026, 1, 1), price)

    def _create_signal(self, symbol: str, action: str, **overrides) -> dict:
        payload = {
            "stock_code": symbol,
            "stock_name": symbol,
            "market": "cn",
            "source_type": "manual",
            "trace_id": f"signal-{symbol}-{action}-{len(overrides)}",
            "trigger_source": "api",
            "action": action,
            "reason": f"{symbol} {action} reason",
            "status": "active",
        }
        payload.update(overrides)
        return DecisionSignalService().create_signal(payload)["item"]

    @staticmethod
    def _csv_bytes(with_trade_uid: bool = True) -> bytes:
        if with_trade_uid:
            csv_text = (
                "成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号,手续费,印花税\n"
                "2026-01-02,600519,买入,10,100,HT-001,1,0\n"
            )
        else:
            csv_text = (
                "成交日期,证券代码,买卖标志,成交数量,成交均价,手续费,印花税\n"
                "2026-01-02,600519,买入,10,100,1,0\n"
            )
        return csv_text.encode("utf-8")

    def test_import_dedup_trade_uid_and_hash(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        parsed_uid = self.import_service.parse_trade_csv(broker="huatai", content=self._csv_bytes(with_trade_uid=True))
        first_uid = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed_uid["records"],
        )
        second_uid = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed_uid["records"],
        )
        self.assertEqual(first_uid["inserted_count"], 1)
        self.assertEqual(second_uid["duplicate_count"], 1)

        parsed_hash = self.import_service.parse_trade_csv(
            broker="huatai",
            content=self._csv_bytes(with_trade_uid=False),
        )
        first_hash = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed_hash["records"],
        )
        second_hash = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed_hash["records"],
        )
        self.assertEqual(first_hash["inserted_count"], 0)
        self.assertEqual(first_hash["duplicate_count"], 1)
        self.assertEqual(second_hash["inserted_count"], 0)

    def test_import_side_parser_avoids_false_sell_match(self) -> None:
        csv_text = (
            "成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号\n"
            "2026-01-02,600519,Asset Transfer,10,100,HT-002\n"
        )
        parsed = self.import_service.parse_trade_csv(
            broker="huatai",
            content=csv_text.encode("utf-8"),
        )
        self.assertEqual(parsed["record_count"], 0)

    def test_import_supported_broker_registry(self) -> None:
        items = self.import_service.list_supported_brokers()
        broker_map = {item["broker"]: item for item in items}
        self.assertIn("huatai", broker_map)
        self.assertIn("citic", broker_map)
        self.assertIn("cmb", broker_map)
        self.assertIn("zhongxin", broker_map["citic"]["aliases"])
        self.assertIn("zhaoshang", broker_map["cmb"]["aliases"])

    def test_import_preserves_leading_zero_symbol(self) -> None:
        csv_text = (
            "成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号\n"
            "2026-01-02,000001,买入,10,100,HT-003\n"
        )
        parsed = self.import_service.parse_trade_csv(
            broker="huatai",
            content=csv_text.encode("utf-8"),
        )
        self.assertEqual(parsed["record_count"], 1)
        self.assertEqual(parsed["records"][0]["symbol"], "000001")

    def test_import_dry_run_counts_in_file_duplicates(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        csv_text = (
            "成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号,手续费,印花税\n"
            "2026-01-02,600519,买入,10,100,HT-004,1,0\n"
            "2026-01-02,600519,买入,10,100,HT-004,1,0\n"
        )
        parsed = self.import_service.parse_trade_csv(
            broker="huatai",
            content=csv_text.encode("utf-8"),
        )
        result = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed["records"],
            dry_run=True,
        )
        self.assertEqual(result["record_count"], 2)
        self.assertEqual(result["inserted_count"], 1)
        self.assertEqual(result["duplicate_count"], 1)

    def test_preview_checks_prior_fills_and_later_sales_without_any_writes(self) -> None:
        aid = self.service.create_account(name="Preview", broker=None, market="cn", base_currency="CNY")["id"]
        base = dict(account_id=aid, symbol="600519", price=100, market="cn", currency="CNY")
        self.service.record_trade(**base, trade_date=date(2026, 1, 5), quantity=10, side="buy")
        self.service.record_trade(**base, trade_date=date(2026, 1, 8), quantity=8, side="sell")
        rows = [
            ("sell", 3, "failed-then-reused"), ("buy", 2, "new-buy"), ("buy", 2, "new-buy"),
            ("sell", 3, "failed-then-reused"), ("sell", 2, "over"), ("sell", 1, "last"),
        ]
        records = [dict(trade_date="2026-01-07", symbol="600519", price=100, side=side,
                        quantity=qty, trade_uid=uid, market="cn", currency="CNY") for side, qty, uid in rows]
        records.append(dict(records[1], symbol="000001", side="sell", trade_uid="other-symbol"))
        args = dict(account_id=aid, broker="huatai", records=records)
        with patch.object(self.service.repo, "portfolio_write_session", side_effect=AssertionError("no writes")) as writer:
            preview = self.import_service.commit_trade_records(**args, dry_run=True)
            writer.assert_not_called()
        assert len(self.service.repo.list_trades(aid, date.max)) == 2
        assert (preview["inserted_count"], preview["failed_count"], preview["duplicate_count"]) == (3, 3, 1)
        assert "2026-01-08" in preview["errors"][0] and "000001" in preview["errors"][-1]
        assert self.import_service.commit_trade_records(**args) == {**preview, "dry_run": False}

    def test_too_small_buy_is_rejected_by_preview_and_commit(self) -> None:
        aid = self.service.create_account(name="Preview", broker=None, market="cn", base_currency="CNY")["id"]
        row = dict(trade_date="2026-01-07", symbol="600519", side="buy", price=100, quantity=1e-9)
        for dry in (True, False):
            result = self.import_service.commit_trade_records(account_id=aid, broker="huatai", records=[row], dry_run=dry)
            assert result["failed_count"] == 1 and result["inserted_count"] == 0
            assert "0.00000001" in result["errors"][0]
        assert not self.service.repo.list_trades(aid, date.max)

    def test_import_allows_identical_split_fills_without_trade_uid(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        csv_text = (
            "成交日期,证券代码,买卖标志,成交数量,成交均价,手续费,印花税\n"
            "2026-01-02,600519,买入,10,100,1,0\n"
            "2026-01-02,600519,买入,10,100,1,0\n"
        )
        parsed = self.import_service.parse_trade_csv(
            broker="huatai",
            content=csv_text.encode("utf-8"),
        )
        self.assertEqual(parsed["record_count"], 2)
        self.assertEqual(len({item["dedup_hash"] for item in parsed["records"]}), 2)

        first_commit = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed["records"],
        )
        second_commit = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed["records"],
        )

        self.assertEqual(first_commit["inserted_count"], 2)
        self.assertEqual(first_commit["duplicate_count"], 0)
        self.assertEqual(second_commit["inserted_count"], 0)
        self.assertEqual(second_commit["duplicate_count"], 2)

    def test_import_oversell_counts_failed_not_duplicate(self) -> None:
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

        result = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=[
                {
                    "trade_date": "2026-01-02",
                    "symbol": "600519",
                    "side": "sell",
                    "quantity": 20,
                    "price": 90,
                    "fee": 0.0,
                    "tax": 0.0,
                    "trade_uid": "HT-SELL-001",
                    "dedup_hash": "oversell-hash-001",
                    "market": "cn",
                    "currency": "CNY",
                }
            ],
        )

        self.assertEqual(result["inserted_count"], 0)
        self.assertEqual(result["duplicate_count"], 0)
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(len(result["errors"]), 1)

    def test_import_busy_counts_failed_not_duplicate(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        with patch.object(
            self.import_service.portfolio_service,
            "record_trade",
            side_effect=PortfolioBusyError("Portfolio ledger is busy; please retry shortly."),
        ):
            result = self.import_service.commit_trade_records(
                account_id=aid,
                broker="huatai",
                records=[
                    {
                        "trade_date": "2026-01-02",
                        "symbol": "600519",
                        "side": "buy",
                        "quantity": 10,
                        "price": 90,
                        "fee": 0.0,
                        "tax": 0.0,
                        "trade_uid": "HT-BUSY-001",
                        "dedup_hash": "busy-hash-001",
                        "market": "cn",
                        "currency": "CNY",
                    }
                ],
            )

        self.assertEqual(result["inserted_count"], 0)
        self.assertEqual(result["duplicate_count"], 0)
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("portfolio_busy", result["errors"][0])

    def test_risk_threshold_boundary(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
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
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=100,
            price=100,
            market="cn",
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="000001",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=100,
            price=20,
            market="cn",
            currency="CNY",
        )

        self._save_close("600519", date(2026, 1, 1), 100.0)
        self._save_close("000001", date(2026, 1, 1), 20.0)
        self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")

        self._save_close("600519", date(2026, 1, 2), 70.0)
        self._save_close("000001", date(2026, 1, 2), 20.0)
        report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 2), cost_method="fifo")

        self.assertTrue(report["concentration"]["alert"])
        self.assertTrue(report["drawdown"]["alert"])
        self.assertTrue(report["stop_loss"]["near_alert"])
        self.assertGreaterEqual(report["stop_loss"]["triggered_count"], 1)
        self.assertAlmostEqual(report["thresholds"]["drawdown_alert_pct"], 10.0, places=6)

    def test_missing_and_stale_quotes_do_not_produce_cash_only_risk_or_stop_losses(self) -> None:
        aid = self.service.create_account(name="Main", broker=None, market="cn", base_currency="CNY")["id"]
        for symbol in ("600519", "000001"):
            self.service.record_trade(account_id=aid, symbol=symbol, trade_date=date(2026, 1, 1),
                                      side="buy", quantity=10, price=100)
        self._save_close("000001", date(2026, 1, 1), 45)
        query = {"account_id": aid, "as_of": "2026-01-02", "include_realtime": "false"}
        with patch.object(PortfolioRiskService, "_fetch_belong_boards") as sectors:
            for endpoint in ("snapshot", "risk"):
                response = self.client.get("/api/v1/portfolio/" + endpoint, params=query)
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["data_quality"], "partial")
                self.assertCountEqual(result["limitations"], ["price_missing", "price_stale"])
            sectors.assert_not_called()
        for key in ("concentration", "sector_concentration", "drawdown", "stop_loss"):
            self.assertFalse(result[key]["available"])
            self.assertEqual(result[key]["reason"], "price_unverified")
        self.assertEqual(result["stop_loss"]["unverified_count"], 2)
        self.assertEqual(result["stop_loss"]["items"], [])
        self.assertFalse(result["stop_loss"]["near_alert"])
        self.assertFalse(result["drawdown"]["alert"])
        self.assertEqual(result["concentration"]["top_positions"], [])
        self.assertEqual(result["sector_concentration"]["top_sectors"], [])

        self._save_close("000001", date(2026, 1, 2), 70)
        mixed = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 2))
        self.assertFalse(mixed["concentration"]["available"])
        self.assertFalse(mixed["concentration"]["alert"])
        self.assertFalse(mixed["sector_concentration"]["alert"])
        self.assertFalse(mixed["drawdown"]["available"])
        self.assertTrue(mixed["stop_loss"]["available"])
        self.assertEqual(mixed["stop_loss"]["unverified_count"], 1)
        self.assertEqual(mixed["stop_loss"]["triggered_count"], 1)
        self.assertEqual([(p["symbol"], p["loss_pct"]) for p in mixed["stop_loss"]["items"]], [("000001", 30.0)])

    def test_portfolio_alerts_use_verified_observations_only_and_preserve_price_status(self) -> None:
        from tests.portfolio_clock import SHANGHAI_CLOSED, valuation_clock

        aid = self.service.create_account(name="Main", broker=None, market="cn", base_currency="CNY")["id"]
        for symbol in ("600519", "000001"):
            self.service.record_trade(account_id=aid, symbol=symbol, trade_date=date(2026, 5, 19),
                                      side="buy", quantity=10, price=100)
        self._save_close("000001", date(2026, 5, 19), 40)

        def evaluate(kind):
            rule = PortfolioRiskAlert(target_scope="portfolio_account", target=str(aid),
                                      alert_type="portfolio_" + kind, parameters={})
            return evaluate_portfolio_risk_alert(rule, portfolio_service=self.service, risk_service=self.risk_service)

        with valuation_clock(SHANGHAI_CLOSED), patch("src.services.portfolio_risk_service.date", wraps=date) as clock, \
                patch("data_provider.base.DataFetcherManager.get_realtime_quote", return_value=None):
            clock.today.return_value = SHANGHAI_CLOSED.date()
            for kind in ("stop_loss", "concentration", "drawdown"):
                outcome = evaluate(kind)
                self.assertFalse(outcome["triggered"])
                self.assertEqual(outcome["record_status"], "skipped")
                self.assertIsNone(outcome["observed_value"])
            stale = evaluate("price_stale")
            self.assertTrue(stale["triggered"])
            self.assertEqual(stale["observed_value"], 2)
            self._save_close("000001", SHANGHAI_CLOSED.date(), 70)
            actual = evaluate("stop_loss")
            self.assertTrue(actual["triggered"])
            self.assertEqual(actual["observed_value"], 30)
            self.assertEqual(json.loads(actual["diagnostics"])["top_affected_symbols"], ["000001"])
            self.assertEqual(evaluate("concentration")["record_status"], "skipped")

    def test_incomplete_historical_account_excludes_entire_day_and_current_point_uses_same_snapshot(self) -> None:
        for name, symbol in (("Main", "600519"), ("Other", "000001")):
            aid = self.service.create_account(name=name, broker=None, market="cn", base_currency="CNY")["id"]
            self.service.record_cash_ledger(account_id=aid, event_date=date(2026, 1, 1),
                                            direction="in", amount=1000, currency="CNY")
            self._create_position(aid, symbol)
            for day in (2, 3):
                self._save_close(symbol, date(2026, 1, day), 100)
        for day in (1, 2, 3):
            captured = self.service.get_portfolio_snapshot(as_of=date(2026, 1, day))
        for payload in (
            # Prior versions persisted "ok" even with missing or old prices.
            json.dumps({"positions": [{"last_price": 0, "price_available": False, "price_stale": True}],
                        "data_quality": "ok", "limitations": []}),
            json.dumps({"positions": [{"last_price": 20, "price_available": True, "price_stale": True}]}),
            json.dumps({"positions": [{"last_price": 0, "price_available": True, "price_stale": False}]}),
            json.dumps({"positions": [{"last_price": 50}]}), "bad-json", None,
        ):
            with self.subTest(payload=payload), self.db.session_scope() as session:
                for row in session.query(PortfolioDailySnapshot).filter_by(account_id=aid):
                    if row.snapshot_date.day == 2:
                        row.payload = payload
                        row.total_equity = 0
                    if row.snapshot_date.day == 3:
                        # Simulate a concurrent cache replacement after capture.
                        row.total_equity = 1
            with patch.object(self.service, "get_portfolio_snapshot", side_effect=AssertionError("unexpected re-fetch")):
                risk = self.risk_service.risk_from_snapshot(captured)
            drawdown = risk["drawdown"]
            self.assertEqual(drawdown["excluded_days"], 1)
            self.assertEqual(drawdown["series_points"], 2)
            self.assertTrue(drawdown["available"])
            self.assertEqual(drawdown["max_drawdown_pct"], 0.0)
            self.assertFalse(drawdown["alert"])

    def test_quote_unit_conflict_blocks_stop_loss_and_legacy_equity_history(self):
        from src.services.portfolio_risk_service import _history_issue

        day = date(2026, 1, 6)
        aid = self.service.create_account(name="Mixed", broker=None, market="cn", base_currency="USD")["id"]
        self.service.record_trade(account_id=aid, symbol="600519", trade_date=day, side="buy",
                                  quantity=10, price=200, market="cn", currency="USD")
        self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=day, rate=7)
        self._save_close("600519", day, 150)
        snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=day)
        self.assertFalse(snapshot["fx_stale"])
        self.assertIn("quote_currency_mismatch", snapshot["limitations"])
        risk = self.risk_service.risk_from_snapshot(snapshot, account_id=aid)
        self.assertFalse(risk["stop_loss"]["available"])
        self.assertEqual(risk["stop_loss"]["items"], [])
        for block in ("concentration", "sector_concentration", "drawdown"):
            self.assertEqual(risk[block]["reason"], "price_unverified")
        # An older snapshot can wrongly claim that the CNY close was a USD price.
        old = {"symbol": "600519", "market": "cn", "currency": "USD", "last_price": 150,
               "price_source": "history_close", "price_available": True, "price_stale": False}
        row = SimpleNamespace(fx_stale=False, payload=json.dumps({"positions": [old]}))
        self.assertEqual(_history_issue(row), "price_unverified")

    def test_missing_or_stale_fx_disables_converted_risk_but_keeps_native_stop_loss(self) -> None:
        day = date(2026, 1, 5)
        aid = self.service.create_account(name="Mixed", broker=None, market="cn", base_currency="CNY")["id"]
        self.service.record_trade(account_id=aid, symbol="AAPL", trade_date=day, side="buy",
                                  quantity=10, price=100, market="us", currency="USD")
        missing = self.risk_service.get_risk_report(account_id=aid, as_of=day)
        self.assertIn("fx_unverified", missing["limitations"])
        self.assertEqual(missing["concentration"]["reason"], "price_unverified")
        self._save_close("AAPL", day, 70)
        for rate in (None, 7):
            if rate:
                self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=day,
                                               rate=rate, is_stale=True)
            with self.subTest(rate=rate):
                snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=day)
                for level in (snapshot, snapshot["accounts"][0]):
                    self.assertEqual(level["total_market_value"], 700 * (rate or 1))
                    self.assertEqual(level["data_quality"], "partial")
                    self.assertEqual(level["limitations"], ["fx_unverified"])
                    self.assertTrue(level["fx_stale"])
                # Old aggregate snapshots did not propagate account FX status.
                snapshot.update(fx_stale=False, limitations=[], data_quality="ok")
                risk = self.risk_service.risk_from_snapshot(snapshot, account_id=aid)
                self.assertEqual(risk["limitations"], ["fx_unverified"])
                for name in ("concentration", "sector_concentration", "drawdown"):
                    self.assertFalse(risk[name]["available"])
                    self.assertFalse(risk[name]["alert"])
                    self.assertEqual(risk[name]["reason"], "fx_unverified")
                self.assertEqual(risk["concentration"]["top_positions"], [])
                self.assertEqual(risk["sector_concentration"]["top_sectors"], [])
                self.assertTrue(risk["drawdown"]["fx_stale"])
                self.assertTrue(risk["stop_loss"]["available"])
                self.assertEqual(risk["stop_loss"]["triggered_count"], 1)
                self.assertEqual(risk["stop_loss"]["items"][0]["loss_pct"], 30)

    def test_cny_aggregation_and_late_fx_fallback_do_not_taint_native_account(self) -> None:
        day = date(2026, 1, 1)
        aid = self.service.create_account(name="US", broker=None, market="us", base_currency="USD")["id"]
        self._create_position(aid, "AAPL", market="us")
        snapshot = self.service.get_portfolio_snapshot(account_id=aid, as_of=day)
        self.assertEqual(snapshot["limitations"], ["fx_unverified"])
        self.assertEqual(snapshot["data_quality"], "partial")
        self.assertEqual(snapshot["accounts"][0]["data_quality"], "ok")
        self.assertFalse(snapshot["accounts"][0]["fx_stale"])
        self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=day, rate=7)
        captured = self.service.get_portfolio_snapshot(account_id=aid, as_of=day)
        self.assertEqual(captured["data_quality"], "ok")
        for rate, stale in ((7, True), (8, False)):
            with self.subTest(rate=rate, stale=stale):
                self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=day,
                                               rate=rate, is_stale=stale)
                risk = self.risk_service.risk_from_snapshot(captured, account_id=aid)
                self.assertEqual(risk["limitations"], ["fx_unverified"])
                self.assertFalse(risk["concentration"]["available"])
                self.assertFalse(risk["sector_concentration"]["available"])
                self.assertFalse(risk["drawdown"]["available"])

    def test_history_excludes_whole_days_with_bad_saved_or_converted_fx(self) -> None:
        for currency, amount in (("CNY", 1000), ("USD", 100)):
            aid = self.service.create_account(name=currency, broker=None, market="cn", base_currency=currency)["id"]
            self.service.record_cash_ledger(account_id=aid, event_date=date(2026, 1, 1),
                                            direction="in", amount=amount, currency=currency)
        for day in range(1, 7):
            stamp = date(2026, 1, day)
            self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=stamp,
                                           rate=7, is_stale=day == 2)
            self.service.get_portfolio_snapshot(as_of=stamp)
        with self.db.session_scope() as session:
            for row in session.query(PortfolioDailySnapshot).filter_by(account_id=aid):
                if row.snapshot_date.day == 3:
                    row.fx_stale = True
                elif row.snapshot_date.day == 4:
                    row.payload = json.dumps({**json.loads(row.payload), "fx_stale": True})
                elif row.snapshot_date.day == 5:
                    row.payload = json.dumps({**json.loads(row.payload), "limitations": ["fx_unverified"]})
        report = self.risk_service.get_risk_report(as_of=date(2026, 1, 6))
        drawdown = report["drawdown"]
        self.assertTrue(drawdown["available"])
        self.assertTrue(drawdown["fx_stale"])
        self.assertEqual(drawdown["excluded_days"], 4)
        self.assertEqual(drawdown["series_points"], 2)
        self.assertEqual(drawdown["max_drawdown_pct"], 0)
        self.assertFalse(drawdown["alert"])
        self.assertTrue(report["concentration"]["available"])

    def test_missing_historical_fx_cannot_prove_a_zero_drawdown(self) -> None:
        aid = self.service.create_account(name="US", broker=None, market="us", base_currency="USD")["id"]
        self.service.record_cash_ledger(account_id=aid, event_date=date(2026, 1, 1),
                                        direction="in", amount=100, currency="USD")
        self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=date(2026, 1, 2), rate=7)
        report = self.risk_service.get_risk_report(as_of=date(2026, 1, 2))
        self.assertTrue(report["concentration"]["available"])
        self.assertEqual(report["drawdown"]["series_points"], 1)
        self.assertEqual(report["drawdown"]["excluded_days"], 1)
        self.assertFalse(report["drawdown"]["available"])
        self.assertEqual(report["drawdown"]["reason"], "fx_unverified")
        self.assertFalse(report["drawdown"]["alert"])

    def test_non_price_market_limitations_do_not_disable_verified_prices(self) -> None:
        aid = self.service.create_account(name="JP", broker=None, market="jp", base_currency="JPY")["id"]
        self.service.record_trade(account_id=aid, symbol="7203.T", trade_date=date(2026, 1, 1),
                                  side="buy", quantity=10, price=100, market="jp", currency="JPY")
        self._save_close("7203.T", date(2026, 1, 1), 100)
        self._save_close("7203.T", date(2026, 1, 2), 60)
        self.service.repo.save_fx_rate(from_currency="JPY", to_currency="CNY", rate_date=date(2026, 1, 1), rate=0.05)
        report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 2))
        self.assertEqual(report["data_quality"], "partial")
        self.assertIn("fx_and_cost_basis_partial", report["limitations"])
        self.assertTrue(report["concentration"]["available"])
        self.assertTrue(report["concentration"]["alert"])
        self.assertTrue(report["sector_concentration"]["available"])
        self.assertEqual(report["drawdown"]["excluded_days"], 0)
        self.assertTrue(report["drawdown"]["available"])
        self.assertEqual(report["stop_loss"]["triggered_count"], 1)
        self.assertEqual(report["stop_loss"]["unverified_count"], 0)

    def test_backfill_preserves_present_lots_and_skips_unpriced_history(self) -> None:
        aid = self.service.create_account(name="Main", broker=None, market="cn", base_currency="CNY")["id"]
        for day, symbol in ((1, "600519"), (2, "000001")):
            self.service.record_trade(account_id=aid, symbol=symbol, trade_date=date(2026, 1, day),
                                      side="buy", quantity=10, price=100)
            self._save_close(symbol, date(2026, 1, 2), 100)
        with patch.object(self.service, "get_portfolio_snapshot", wraps=self.service.get_portfolio_snapshot) as fetch:
            report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 2))
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(report["drawdown"]["series_points"], 1)
        self.assertEqual(report["drawdown"]["excluded_days"], 1)
        self.assertFalse(report["drawdown"]["available"])
        self.assertEqual(report["drawdown"]["reason"], "price_unverified")
        self.assertTrue(report["concentration"]["available"])
        with self.db.get_session() as session:
            for model in (PortfolioPosition, PortfolioPositionLot):
                self.assertEqual({row.symbol for row in session.query(model).filter_by(account_id=aid)},
                                 {"600519", "000001"})
            self.assertEqual(session.query(PortfolioDailySnapshot).filter_by(account_id=aid).count(), 2)

    def test_risk_drawdown_backfills_snapshot_window_on_first_call(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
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
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=100,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 1), 100.0)
        self._save_close("600519", date(2026, 1, 2), 70.0)

        report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 2), cost_method="fifo")
        self.assertGreaterEqual(report["drawdown"]["series_points"], 2)
        self.assertGreater(report["drawdown"]["max_drawdown_pct"], 10.0)
        self.assertTrue(report["drawdown"]["alert"])

    def test_concentration_uses_cny_normalized_exposure(self) -> None:
        cn_account = self.service.create_account(name="CN", broker="Demo", market="cn", base_currency="CNY")
        us_account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="USD")
        cn_id = cn_account["id"]
        us_id = us_account["id"]

        self.service.record_cash_ledger(
            account_id=cn_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=cn_id,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )

        self.service.record_cash_ledger(
            account_id=us_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100.0,
            currency="USD",
        )
        self.service.record_trade(
            account_id=us_id,
            symbol="AAPL",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=1,
            price=100,
            market="us",
            currency="USD",
        )
        self._save_close("600519", date(2026, 1, 1), 100.0)
        self._save_close("AAPL", date(2026, 1, 1), 100.0)
        self.service.repo.save_fx_rate(
            from_currency="USD",
            to_currency="CNY",
            rate_date=date(2026, 1, 1),
            rate=7.0,
            source="manual",
            is_stale=False,
        )
        self.service.get_portfolio_snapshot(as_of=date(2026, 1, 1), cost_method="fifo")

        report = self.risk_service.get_risk_report(as_of=date(2026, 1, 1), cost_method="fifo")
        positions = {item["symbol"]: item for item in report["concentration"]["top_positions"]}
        self.assertIn("AAPL", positions)
        self.assertAlmostEqual(positions["AAPL"]["market_value_base"], 700.0, places=6)

    def test_sector_concentration_uses_unclassified_for_non_cn(self) -> None:
        us_account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="USD")
        us_id = us_account["id"]
        self.service.record_cash_ledger(
            account_id=us_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100.0,
            currency="USD",
        )
        self.service.record_trade(
            account_id=us_id,
            symbol="AAPL",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=1,
            price=100,
            market="us",
            currency="USD",
        )
        self._save_close("AAPL", date(2026, 1, 1), 100.0)
        self.service.repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=date(2026, 1, 1), rate=7)
        report = self.risk_service.get_risk_report(account_id=us_id, as_of=date(2026, 1, 1), cost_method="fifo")
        self.assertIn("sector_concentration", report)
        sectors = report["sector_concentration"]["top_sectors"]
        self.assertTrue(len(sectors) >= 1)
        self.assertEqual(sectors[0]["sector"], "UNCLASSIFIED")

    @patch.object(PortfolioRiskService, "_fetch_belong_boards", return_value=[{"name": "白酒", "type": "行业"}])
    def test_sector_concentration_cn_board_mapping(self, _mock_fetch) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000.0,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=100,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 1), 100.0)
        report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")
        sectors = report["sector_concentration"]["top_sectors"]
        self.assertTrue(len(sectors) >= 1)
        self.assertEqual(sectors[0]["sector"], "白酒")

    def test_risk_report_aggregates_active_defensive_decision_signals_for_holdings(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100000.0,
            currency="CNY",
        )
        for symbol in ("SH600519", "300750", "000001", "000002", "000003"):
            self._create_position(aid, symbol)

        self._create_signal("600519.SH", "sell")
        self._create_signal("300750", "reduce")
        self._create_signal("000001", "alert")
        self._create_signal("000002", "buy")
        self._create_signal("000003", "watch")
        self._create_signal("002000", "sell")
        self._create_signal("600519", "alert", status="expired", trace_id="expired-alert-600519")

        report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")

        block = report["decision_signal_risk"]
        self.assertTrue(block["available"])
        self.assertEqual(block["total"], 3)
        self.assertEqual(block["actions"], {"sell": 1, "reduce": 1, "alert": 1})
        symbols = {item["symbol"] for item in block["items"]}
        self.assertEqual(symbols, {"SH600519", "300750", "000001"})
        signal_actions = {item["symbol"]: item["signal"]["action"] for item in block["items"]}
        self.assertNotIn("000002", signal_actions)
        self.assertNotIn("000003", signal_actions)
        self.assertNotIn("002000", signal_actions)
        self.assertEqual(signal_actions["SH600519"], "sell")
        self.assertEqual(signal_actions["300750"], "reduce")
        self.assertEqual(signal_actions["000001"], "alert")

    def test_risk_report_uses_requested_snapshot_for_decision_signal_filters(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100000.0,
            currency="CNY",
        )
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
        self._save_close("600519", date(2026, 1, 1), 100.0)
        self._save_close("600519", date(2026, 1, 2), 100.0)
        self.service.record_trade(
            account_id=aid,
            symbol="000001",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=20,
            market="cn",
            currency="CNY",
        )
        self._save_close("000001", date(2026, 1, 2), 20.0)
        self._create_signal("000001", "sell")

        original = self.risk_service.decision_signal_service.list_signals
        with patch.object(
            self.risk_service.decision_signal_service,
            "list_signals",
            wraps=original,
        ) as spy:
            report = self.risk_service.get_risk_report(
                account_id=aid,
                as_of=date(2026, 1, 2),
                cost_method="fifo",
            )

        block = report["decision_signal_risk"]
        self.assertTrue(block["available"])
        self.assertEqual(block["total"], 1)
        self.assertEqual(block["items"][0]["symbol"], "000001")
        self.assertEqual(block["items"][0]["signal"]["action"], "sell")
        for call in spy.mock_calls:
            self.assertIsNot(call.kwargs.get("holding_only"), True)
        identity_calls = [
            call.kwargs.get("stock_identities")
            for call in spy.mock_calls
            if call.kwargs.get("stock_identities") is not None
        ]
        observed_identities = {
            identity
            for ids in identity_calls
            for identity in ids
        }
        self.assertIn(("cn", "000001"), observed_identities)
        self.assertIn(("cn", "600519"), observed_identities)

    def test_risk_report_decision_signal_fail_open(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000.0,
            currency="CNY",
        )
        self._create_position(aid, "600519")

        class BrokenSignalService:
            def list_signals(self, **_kwargs):
                raise RuntimeError("decision signal unavailable")

        risk_service = PortfolioRiskService(
            portfolio_service=self.service,
            decision_signal_service=BrokenSignalService(),
        )
        report = risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")

        self.assertFalse(report["decision_signal_risk"]["available"])
        self.assertEqual(report["decision_signal_risk"]["total"], 0)
        self.assertEqual(report["decision_signal_risk"]["items"], [])

    def test_portfolio_risk_endpoint_returns_defensive_decision_signals(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000.0,
            currency="CNY",
        )
        self._create_position(aid, "600519")
        self._create_signal("600519", "sell")

        response = self.client.get(
            "/api/v1/portfolio/risk",
            params={"account_id": aid, "as_of": "2026-01-01", "cost_method": "fifo"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("decision_signal_risk", payload)
        self.assertEqual(payload["decision_signal_risk"]["total"], 1)
        self.assertEqual(payload["decision_signal_risk"]["items"][0]["signal"]["action"], "sell")

    def test_snapshot_does_not_trigger_online_fx_refresh(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="AAPL",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=1,
            price=100,
            market="us",
            currency="USD",
        )
        self._save_close("AAPL", date(2026, 1, 1), 100.0)
        self.service.repo.save_fx_rate(
            from_currency="USD",
            to_currency="CNY",
            rate_date=date(2026, 1, 1),
            rate=7.0,
            source="manual",
            is_stale=False,
        )

        with patch.object(PortfolioService, "_fetch_fx_rate_from_yfinance", side_effect=AssertionError("should not call")):
            self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")

    def test_fx_refresh_fallback_marks_stale(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )
        self.service.repo.save_fx_rate(
            from_currency="USD",
            to_currency="CNY",
            rate_date=date(2026, 1, 1),
            rate=7.0,
            source="manual",
            is_stale=False,
        )

        with patch.object(PortfolioService, "_fetch_fx_rate_from_yfinance", return_value=None):
            summary = self.service.refresh_fx_rates(account_id=aid, as_of=date(2026, 1, 2))

        self.assertEqual(summary["pair_count"], 1)
        self.assertEqual(summary["updated_count"], 0)
        self.assertEqual(summary["stale_count"], 1)
        latest = self.service.repo.get_latest_fx_rate(
            from_currency="USD",
            to_currency="CNY",
            as_of=date(2026, 1, 2),
        )
        self.assertIsNotNone(latest)
        self.assertTrue(bool(latest.is_stale))
        self.assertAlmostEqual(float(latest.rate), 7.0, places=6)

    def test_fx_refresh_disabled_returns_real_pair_count_without_fetching(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )

        disabled_config = SimpleNamespace(portfolio_fx_update_enabled=False)
        with patch("src.services.portfolio_service.get_config", return_value=disabled_config) as get_config_mock, patch.object(
            PortfolioService,
            "_fetch_fx_rate_from_yfinance",
            side_effect=AssertionError("should not call"),
        ), patch.object(self.service.repo, "save_fx_rate", wraps=self.service.repo.save_fx_rate) as save_fx_rate_mock:
            summary = self.service.refresh_fx_rates(account_id=aid, as_of=date(2026, 1, 2))

        self.assertFalse(summary["refresh_enabled"])
        self.assertEqual(summary["disabled_reason"], "portfolio_fx_update_disabled")
        self.assertEqual(summary["pair_count"], 1)
        self.assertEqual(summary["updated_count"], 0)
        self.assertEqual(summary["stale_count"], 0)
        self.assertEqual(summary["error_count"], 0)
        get_config_mock.assert_called_once()
        save_fx_rate_mock.assert_not_called()

    def test_fx_refresh_disabled_skips_invalid_currency_rows(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        aid = account["id"]

        disabled_config = SimpleNamespace(portfolio_fx_update_enabled=False)
        invalid_row = SimpleNamespace(currency="")
        valid_row = SimpleNamespace(currency="USD")
        with patch("src.services.portfolio_service.get_config", return_value=disabled_config), patch.object(
            self.service.repo,
            "list_trades",
            return_value=[invalid_row, valid_row],
        ), patch.object(
            self.service.repo,
            "list_cash_ledger",
            return_value=[],
        ), patch.object(
            PortfolioService,
            "_fetch_fx_rate_from_yfinance",
            side_effect=AssertionError("should not call"),
        ):
            summary = self.service.refresh_fx_rates(account_id=aid, as_of=date(2026, 1, 2))

        self.assertFalse(summary["refresh_enabled"])
        self.assertEqual(summary["pair_count"], 1)
        self.assertEqual(summary["updated_count"], 0)
        self.assertEqual(summary["stale_count"], 0)
        self.assertEqual(summary["error_count"], 0)

    def test_fx_refresh_endpoint_returns_disabled_status_fields(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        account_id = account["id"]
        self.service.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )

        disabled_config = SimpleNamespace(portfolio_fx_update_enabled=False)
        with patch("src.services.portfolio_service.get_config", return_value=disabled_config), patch.object(
            PortfolioService,
            "_fetch_fx_rate_from_yfinance",
            side_effect=AssertionError("should not call"),
        ):
            response = self.client.post(
                "/api/v1/portfolio/fx/refresh",
                params={"account_id": account_id, "as_of": "2026-01-02"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["refresh_enabled"])
        self.assertEqual(payload["disabled_reason"], "portfolio_fx_update_disabled")
        self.assertEqual(payload["pair_count"], 1)
        self.assertEqual(payload["updated_count"], 0)
        self.assertEqual(payload["stale_count"], 0)
        self.assertEqual(payload["error_count"], 0)

    def test_fx_refresh_endpoint_returns_enabled_status_fields(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        account_id = account["id"]
        self.service.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )

        with patch.object(PortfolioService, "_fetch_fx_rate_from_yfinance", return_value=None):
            response = self.client.post(
                "/api/v1/portfolio/fx/refresh",
                params={"account_id": account_id, "as_of": "2026-01-02"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["refresh_enabled"])
        self.assertIsNone(payload["disabled_reason"])
        self.assertEqual(payload["pair_count"], 1)
        self.assertEqual(payload["updated_count"], 0)
        self.assertEqual(payload["stale_count"], 0)
        self.assertEqual(payload["error_count"], 1)

    def test_import_and_risk_endpoints(self) -> None:
        create_resp = self.client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "Main", "broker": "Demo", "market": "cn", "base_currency": "CNY"},
        )
        self.assertEqual(create_resp.status_code, 200)
        account_id = create_resp.json()["id"]

        import_resp = self.client.post(
            "/api/v1/portfolio/imports/csv/commit",
            data={"account_id": str(account_id), "broker": "huatai", "dry_run": "false"},
            files={"file": ("huatai.csv", self._csv_bytes(with_trade_uid=True), "text/csv")},
        )
        self.assertEqual(import_resp.status_code, 200)
        self.assertEqual(import_resp.json()["inserted_count"], 1)

        self._save_close("600519", date(2026, 1, 2), 95.0)
        self.service.get_portfolio_snapshot(account_id=account_id, as_of=date(2026, 1, 2), cost_method="fifo")
        risk_resp = self.client.get(
            "/api/v1/portfolio/risk",
            params={"account_id": account_id, "as_of": "2026-01-02", "cost_method": "fifo"},
        )
        self.assertEqual(risk_resp.status_code, 200)
        payload = risk_resp.json()
        self.assertEqual(payload["cost_method"], "fifo")
        self.assertIn("concentration", payload)
        self.assertIn("sector_concentration", payload)
        self.assertIn("drawdown", payload)
        self.assertIn("stop_loss", payload)


if __name__ == "__main__":
    unittest.main()
