# -*- coding: utf-8 -*-
"""Contract tests for get_portfolio_snapshot agent tool."""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agent.tools.data_tools import _compact_portfolio_risk, _compact_portfolio_snapshot, _handle_get_portfolio_snapshot


class _FakePortfolioService:
    def get_portfolio_snapshot(self, **_kwargs):
        return {
            "as_of": "2026-03-15",
            "cost_method": "fifo",
            "currency": "CNY",
            "account_count": 1,
            "total_cash": 10000.0,
            "total_market_value": 50000.0,
            "total_equity": 60000.0,
            "realized_pnl": 1200.0,
            "unrealized_pnl": 800.0,
            "fx_stale": False,
            "accounts": [
                {
                    "account_id": 1,
                    "account_name": "Main",
                    "market": "cn",
                    "base_currency": "CNY",
                    "total_equity": 60000.0,
                    "total_market_value": 50000.0,
                    "total_cash": 10000.0,
                    "realized_pnl": 1200.0,
                    "unrealized_pnl": 800.0,
                    "fx_stale": False,
                    "positions": [
                        {
                            "symbol": "600519",
                            "market": "cn",
                            "currency": "CNY",
                            "quantity": 10.0,
                            "avg_cost": 1500.0,
                            "last_price": 1600.0,
                            "price_available": True, "price_stale": False,
                            "market_value_base": 16000.0,
                        },
                        {
                            "symbol": "000001",
                            "market": "cn",
                            "currency": "CNY",
                            "quantity": 100.0,
                            "avg_cost": 10.0,
                            "last_price": 11.0,
                            "price_available": True, "price_stale": False,
                            "market_value_base": 1100.0,
                        },
                    ],
                }
            ],
        }


class _FakeRiskService:
    def __init__(self, **_kwargs):
        pass

    def risk_from_snapshot(self, snapshot, **_kwargs):
        assert snapshot["accounts"][0]["positions"]
        return {
            "as_of": "2026-03-15",
            "currency": "CNY",
            "cost_method": "fifo",
            "thresholds": {"concentration_alert_pct": 35.0},
            "concentration": {
                "alert": True,
                "top_weight_pct": 40.12,
                "top_positions": [
                    {"symbol": "600519", "weight_pct": 40.12},
                    {"symbol": "000001", "weight_pct": 12.3},
                ],
            },
            "drawdown": {
                "alert": False,
                "max_drawdown_pct": 8.7,
                "current_drawdown_pct": 3.2,
                "fx_stale": False,
            },
            "stop_loss": {
                "near_alert": True,
                "triggered_count": 1,
                "near_count": 2,
                "items": [{"symbol": "600519", "loss_pct": 9.8}],
            },
        }


class TestGetPortfolioSnapshotTool(unittest.TestCase):
    def test_unverified_fx_never_reaches_model_as_base_currency_or_a_ranking(self):
        raw = _FakePortfolioService().get_portfolio_snapshot()
        account = raw["accounts"][0]
        account["fx_stale"] = True
        foreign = account["positions"][0]
        # A valid JPY quote with no CNY conversion must keep the original price.
        foreign.update(symbol="7203.T", market="jp", currency="JPY", unrealized_pnl_base=300, unrealized_pnl_pct=1.9)
        result = _compact_portfolio_snapshot(raw, include_positions=True)
        for row in (result, result["accounts"][0]):
            self.assertTrue(row["fx_stale"])
            self.assertEqual(row["data_quality"], "partial")
            self.assertIn("fx_unverified", row["limitations"])
            self.assertEqual(row["unverified_count"], 0)
            for key in ("total_cash", "realized_pnl", "total_equity", "total_market_value", "unrealized_pnl"):
                self.assertIsNone(row[key])
        positions = result["accounts"][0]["positions"]
        self.assertEqual(positions[0]["last_price"], 1600)
        self.assertTrue(positions[0]["price_available"])
        self.assertEqual(positions[0]["unrealized_pnl_pct"], 1.9)
        self.assertIsNone(positions[0]["market_value_base"])
        self.assertIsNone(positions[0]["unrealized_pnl_base"])
        self.assertIn("fx_unverified", positions[0]["limitations"])
        self.assertEqual(positions[1]["market_value_base"], 1100)
        self.assertEqual(foreign["market_value_base"], 16000)
        self.assertEqual(_compact_portfolio_snapshot(raw)["accounts"][0]["top_positions"], [])

    def test_incompatible_quote_with_missing_fx_hides_native_price_and_return(self):
        raw = _FakePortfolioService().get_portfolio_snapshot()
        account = raw["accounts"][0]
        account["fx_stale"] = True
        # Legacy rows could label a mainland A-share price as yen.
        account["positions"][0].update(currency="JPY", unrealized_pnl_base=300, unrealized_pnl_pct=1.9)
        result = _compact_portfolio_snapshot(raw, include_positions=True)
        self.assertEqual(result["unverified_count"], 1)
        positions = result["accounts"][0]["positions"]
        self.assertFalse(positions[0]["price_available"])
        self.assertIn("price_missing", positions[0]["limitations"])
        self.assertIn("fx_unverified", positions[0]["limitations"])
        for key in ("last_price", "unrealized_pnl_pct", "market_value_base", "unrealized_pnl_base"):
            self.assertIsNone(positions[0][key])
        self.assertEqual(positions[1]["last_price"], 11)
        self.assertEqual(_compact_portfolio_snapshot(raw)["accounts"][0]["top_positions"], [])

    def test_only_aggregate_conversion_missing_keeps_verified_account_totals(self):
        raw = _FakePortfolioService().get_portfolio_snapshot()
        raw.update(fx_stale=True, limitations=["fx_unverified"])
        result = _compact_portfolio_snapshot(raw)
        self.assertIsNone(result["total_equity"])
        self.assertEqual(result["accounts"][0]["total_equity"], 60000)
        self.assertEqual(len(result["accounts"][0]["top_positions"]), 2)

    def test_missing_or_stale_prices_hide_totals_even_outside_the_top_positions(self):
        for flags in ({"price_available": False}, {"price_stale": True}, {"last_price": 0},
                      {"price_source": "missing"}, {"limitations": ["price_stale"]},
                      {"price_stale": None}, {"last_price": float("inf")}):
            raw = _FakePortfolioService().get_portfolio_snapshot()
            missing = {"symbol": "TEST", "market_value_base": 0, "last_price": 10,
                       "price_available": True, "price_stale": False, **flags}
            raw["accounts"][0]["positions"].append(missing)
            compact = _compact_portfolio_snapshot(raw, top_n=1)
            self.assertEqual(len(compact["accounts"][0]["top_positions"]), 1)
            for row in [compact, compact["accounts"][0]]:
                self.assertEqual(row["unverified_count"], 1)
                self.assertEqual(row["data_quality"], "partial")
                for key in ("total_equity", "total_market_value", "unrealized_pnl"):
                    self.assertIsNone(row[key])
            details = _compact_portfolio_snapshot(raw, include_positions=True)["accounts"][0]["positions"]
            self.assertIsNone(next(p for p in details if p["symbol"] == "TEST")["last_price"])
            self.assertEqual(missing["last_price"], flags.get("last_price", 10))

    def test_unavailable_risk_is_not_reported_as_zero_loss_or_no_alert(self):
        unknown = {"available": False, "reason": "price_unverified"}
        risk = _compact_portfolio_risk({"concentration": unknown, "drawdown": {**unknown, "excluded_days": 2},
                                        "stop_loss": {**unknown, "unverified_count": 3}})
        self.assertIsNone(risk["concentration"]["alert"])
        self.assertIsNone(risk["drawdown"]["current_drawdown_pct"])
        self.assertEqual(risk["drawdown"]["excluded_days"], 2)
        self.assertIsNone(risk["stop_loss"]["triggered_count"])
        self.assertEqual(risk["stop_loss"]["unverified_count"], 3)

    @patch("src.services.portfolio_service.PortfolioService", _FakePortfolioService)
    @patch("src.services.portfolio_risk_service.PortfolioRiskService", _FakeRiskService)
    def test_default_returns_compact_snapshot_and_risk(self) -> None:
        result = _handle_get_portfolio_snapshot(account_id=1)
        self.assertEqual(result["status"], "ok")
        self.assertIn("snapshot", result)
        self.assertIn("risk", result)
        self.assertEqual(result["risk"]["status"], "ok")

        account = result["snapshot"]["accounts"][0]
        self.assertIn("top_positions", account)
        self.assertNotIn("positions", account)
        self.assertEqual(account["position_count"], 2)
        self.assertEqual(account["top_positions"][0]["symbol"], "600519")

    @patch("src.services.portfolio_service.PortfolioService", _FakePortfolioService)
    @patch("src.services.portfolio_risk_service.PortfolioRiskService", _FakeRiskService)
    def test_include_positions_and_disable_risk(self) -> None:
        result = _handle_get_portfolio_snapshot(
            account_id=1,
            include_positions=True,
            include_risk=False,
            as_of="2026-03-15",
        )
        self.assertEqual(result["status"], "ok")
        account = result["snapshot"]["accounts"][0]
        self.assertIn("positions", account)
        self.assertNotIn("risk", result)

        invalid = _handle_get_portfolio_snapshot(as_of="2026/03/15")
        self.assertIn("error", invalid)
        self.assertIn("YYYY-MM-DD", invalid["error"])


if __name__ == "__main__":
    unittest.main()
