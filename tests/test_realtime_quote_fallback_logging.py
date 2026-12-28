# -*- coding: utf-8 -*-
"""Regression tests for realtime quote fallback logging semantics."""

import asyncio
from datetime import datetime, timedelta
import importlib.util
import logging
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from tests.litellm_stub import ensure_litellm_stub

ensure_litellm_stub()

try:
    json_repair_available = importlib.util.find_spec("json_repair") is not None
except ValueError:
    json_repair_available = "json_repair" in sys.modules

if not json_repair_available and "json_repair" not in sys.modules:
    sys.modules["json_repair"] = MagicMock()

from data_provider.base import DataFetcherManager
from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote
from src.core.pipeline import StockAnalysisPipeline
from src.enums import ReportType


class _DummyFetcher:
    def __init__(self, name: str, priority: int, result=None, error: Exception | None = None):
        self.name = name
        self.priority = priority
        self._result = result
        self._error = error

    def get_realtime_quote(self, *args, **kwargs):
        if self._error is not None:
            raise self._error
        return self._result


def _make_quote(
    code: str = "600519",
    name: str = "贵州茅台",
    source: RealtimeSource = RealtimeSource.AKSHARE_EM,
    **overrides,
) -> UnifiedRealtimeQuote:
    return UnifiedRealtimeQuote(
        code=code,
        name=name,
        source=source,
        price=1688.0,
        change_pct=1.2,
        **overrides,
    )


def _make_pipeline(enable_realtime_quote: bool, realtime_quote=None) -> StockAnalysisPipeline:
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace(
        enable_realtime_quote=enable_realtime_quote,
        enable_chip_distribution=True,
        agent_mode=False,
        agent_skills=[],
        fundamental_stage_timeout_seconds=1.5,
        report_language="zh",
    )
    pipeline.fetcher_manager = MagicMock()
    pipeline.fetcher_manager.get_stock_name.return_value = "贵州茅台"
    pipeline.fetcher_manager.get_realtime_quote.return_value = realtime_quote
    pipeline.fetcher_manager.get_chip_distribution.return_value = None
    pipeline.fetcher_manager.get_fundamental_context.return_value = {
        "source_chain": [],
        "coverage": {},
    }
    pipeline.fetcher_manager.build_failed_fundamental_context.return_value = {
        "source_chain": [],
        "coverage": {},
    }
    pipeline.db = MagicMock()
    pipeline.db.save_fundamental_snapshot.return_value = None
    pipeline.db.get_data_range.return_value = []
    pipeline.db.get_analysis_context.return_value = {}
    pipeline.search_service = SimpleNamespace(is_available=False)
    pipeline.social_sentiment_service = SimpleNamespace(is_available=False)
    pipeline.query_source = "system"
    pipeline.trend_analyzer = MagicMock()
    pipeline.analyzer = MagicMock()
    pipeline.analyzer.analyze.return_value = None
    pipeline._attach_belong_boards_to_fundamental_context = MagicMock(side_effect=lambda code, ctx: ctx)
    pipeline._enhance_context = MagicMock(return_value={"realtime": {}})
    pipeline.save_context_snapshot = False
    return pipeline


@patch("src.config.get_config")
def test_manager_does_not_warn_when_fallback_source_succeeds(mock_get_config, caplog):
    mock_get_config.return_value = SimpleNamespace(
        enable_realtime_quote=True,
        realtime_source_priority="efinance,akshare_em",
    )
    manager = DataFetcherManager(
        fetchers=[
            _DummyFetcher("EfinanceFetcher", 0, error=RuntimeError("efinance timeout")),
            _DummyFetcher("AkshareFetcher", 1, result=_make_quote()),
        ]
    )

    with caplog.at_level(logging.INFO):
        quote = manager.get_realtime_quote("600519")

    assert quote is not None
    assert quote.name == "贵州茅台"
    assert quote.fetched_at is not None
    assert quote.fallback_from == "efinance"
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert "所有数据源均不可用" not in caplog.text


@patch("src.config.get_config")
def test_manager_supplement_does_not_mark_fallback_from(mock_get_config):
    mock_get_config.return_value = SimpleNamespace(
        enable_realtime_quote=True,
        realtime_source_priority="efinance,akshare_em",
    )
    primary = _make_quote(source=RealtimeSource.EFINANCE)
    supplement = _make_quote(source=RealtimeSource.AKSHARE_EM, volume_ratio=1.7)
    manager = DataFetcherManager(
        fetchers=[
            _DummyFetcher("EfinanceFetcher", 0, result=primary),
            _DummyFetcher("AkshareFetcher", 1, result=supplement),
        ]
    )

    quote = manager.get_realtime_quote("600519")

    assert quote is primary
    assert quote.fetched_at is not None
    assert quote.fallback_from is None
    assert quote.source == RealtimeSource.EFINANCE
    assert quote.volume_ratio == 1.7


@patch("src.config.get_config")
def test_manager_fallback_from_records_highest_priority_failed_source(mock_get_config):
    mock_get_config.return_value = SimpleNamespace(
        enable_realtime_quote=True,
        realtime_source_priority="efinance,tushare,akshare_em",
    )
    manager = DataFetcherManager(
        fetchers=[
            _DummyFetcher("EfinanceFetcher", 0, error=RuntimeError("efinance timeout")),
            _DummyFetcher("TushareFetcher", 1, error=RuntimeError("tushare timeout")),
            _DummyFetcher("AkshareFetcher", 2, result=_make_quote()),
        ]
    )

    quote = manager.get_realtime_quote("600519")

    assert quote is not None
    assert quote.source == RealtimeSource.AKSHARE_EM
    assert quote.fallback_from == "efinance"
    assert quote.fetched_at is not None


@patch("src.config.get_config")
def test_manager_drops_invalid_provider_timestamp_before_return(mock_get_config):
    mock_get_config.return_value = SimpleNamespace(
        enable_realtime_quote=True,
        realtime_source_priority="efinance",
        realtime_cache_ttl=600,
    )
    raw_quote = _make_quote(
        source=RealtimeSource.EFINANCE,
        provider_timestamp="not-a-date",
    )
    manager = DataFetcherManager(
        fetchers=[
            _DummyFetcher("EfinanceFetcher", 0, result=raw_quote),
        ]
    )

    quote = manager.get_realtime_quote("600519")

    assert quote is raw_quote
    assert quote.fetched_at is not None
    assert quote.provider_timestamp is None
    assert quote.stale_seconds is None
    assert quote.is_stale is None


def test_pipeline_warns_once_when_all_realtime_sources_fail(caplog):
    pipeline = _make_pipeline(enable_realtime_quote=True, realtime_quote=None)

    with caplog.at_level(logging.INFO):
        result = pipeline.analyze_stock("600519", ReportType.SIMPLE, "q1")

    assert result is None
    pipeline.fetcher_manager.get_stock_name.assert_called_once_with("600519", allow_realtime=False)
    pipeline.fetcher_manager.get_realtime_quote.assert_called_once_with("600519", log_final_failure=False)
    downgrade_logs = [
        record.message
        for record in caplog.records
        if "历史收盘价继续分析" in record.message
    ]
    assert downgrade_logs == ["贵州茅台(600519) 所有实时行情数据源均不可用，已降级为历史收盘价继续分析"]


@patch("src.config.get_config")
def test_event_monitor_keeps_manager_failure_summary_for_direct_quote_call(mock_get_config, caplog):
    from src.agent.events import EventMonitor, PriceAlert

    mock_get_config.return_value = SimpleNamespace(
        enable_realtime_quote=True,
        realtime_source_priority="efinance",
    )
    manager = DataFetcherManager(
        fetchers=[
            _DummyFetcher("EfinanceFetcher", 0, error=RuntimeError("efinance timeout")),
        ]
    )
    monitor = EventMonitor()
    rule = PriceAlert(stock_code="600519", direction="above", price=1800.0)

    async def _run_inline(func, *args, **kwargs):
        return func(*args, **kwargs)

    with patch("data_provider.DataFetcherManager", return_value=manager), patch(
        "src.agent.events.asyncio.to_thread", new=_run_inline
    ), caplog.at_level(logging.INFO):
        result = asyncio.run(monitor._check_price(rule))

    assert result is None
    assert "[实时行情] 600519 所有数据源均失败: [efinance] 失败: efinance timeout" in caplog.text


def test_pipeline_logs_disabled_realtime_once_without_fetching_quote(caplog):
    pipeline = _make_pipeline(enable_realtime_quote=False, realtime_quote=_make_quote())

    with caplog.at_level(logging.INFO):
        result = pipeline.analyze_stock("600519", ReportType.SIMPLE, "q1")

    assert result is None
    pipeline.fetcher_manager.get_stock_name.assert_called_once_with("600519", allow_realtime=False)
    pipeline.fetcher_manager.get_realtime_quote.assert_not_called()
    downgrade_logs = [
        record.message
        for record in caplog.records
        if "历史收盘价继续分析" in record.message
    ]
    assert downgrade_logs == ["贵州茅台(600519) 实时行情已禁用，使用历史收盘价继续分析"]


@patch("src.config.get_config")
def test_alert_priority_uses_only_verified_whole_quote(mock_get_config):
    mock_get_config.return_value = SimpleNamespace(
        enable_realtime_quote=True, realtime_source_priority="efinance,akshare_em",
    )
    for invalid_time in [None, "2026-05-18T01:00:00Z", "2026-05-18T02:00:01Z"]:
        primary = _make_quote(source=RealtimeSource.EFINANCE, provider_timestamp=invalid_time)
        secondary = _make_quote(provider_timestamp="2026-05-18T01:59:59Z")
        secondary.price = 1234
        manager = DataFetcherManager(fetchers=[
            _DummyFetcher("EfinanceFetcher", 0, result=primary),
            _DummyFetcher("AkshareFetcher", 1, result=secondary),
        ])
        with patch.object(manager, "_utc_now_iso", return_value="2026-05-18T02:00:00Z"):
            selected = manager.get_realtime_quote("600519", prefer_verified=True)
        assert selected is secondary and selected.price == 1234
        assert selected.fallback_from == "efinance"
        assert primary.is_stale is (None if invalid_time is None else True)


@pytest.mark.parametrize("code,stamp,expected,calls", [
    ("600519", "2026-05-20T09:31:00+08:00", 1234, 1),
    ("600519", "2026-05-20T13:01:00+08:00", 1234, 1),
    ("HK00700", "2026-05-20T13:01:00+08:00", 1234, 1),
    ("AAPL", "2026-05-20T09:31:00-04:00", 1234, 1),
    ("600519", "2026-05-20T10:00:00+08:00", 1688, 0),
    ("600519", "2026-05-20T11:31:00+08:00", None, 0),
])
def test_portfolio_can_bypass_recent_off_session_quote(code, stamp, expected, calls):
    from src.services.portfolio_service import PortfolioService
    from tests.portfolio_clock import valuation_clock

    now = datetime.fromisoformat(stamp)
    primary = _make_quote(code=code, source=RealtimeSource.TENCENT,
                          provider_timestamp=(now - timedelta(seconds=62)).isoformat())
    secondary = _make_quote(code=code, source=RealtimeSource.SINA,
                            provider_timestamp=(now - timedelta(seconds=1)).isoformat())
    secondary.price = 1234
    first, second = {
        "600519": ("EfinanceFetcher", "AkshareFetcher"),
        "HK00700": ("LongbridgeFetcher", "AkshareFetcher"),
        "AAPL": ("LongbridgeFetcher", "YfinanceFetcher"),
    }[code]
    backup = _DummyFetcher(second, 1, result=secondary)
    manager = DataFetcherManager(fetchers=[_DummyFetcher(first, 0, result=primary), backup])
    config = SimpleNamespace(enable_realtime_quote=True, realtime_source_priority="efinance,akshare_em")
    with valuation_clock(now), patch("src.config.get_config", return_value=config), \
            patch.object(manager, "_utc_now_iso", return_value=stamp), \
            patch.object(backup, "get_realtime_quote", wraps=backup.get_realtime_quote) as fetch, \
            patch("data_provider.base.DataFetcherManager", return_value=manager):
        # Other verified consumers retain their existing freshness policy.
        assert manager.get_realtime_quote(code, prefer_verified=True) is primary
        fetch.assert_not_called()
        price = PortfolioService._fetch_realtime_position_price(code)
        assert fetch.call_count == calls
        if expected is None:
            assert price is None
        else:
            chosen = secondary if calls else primary
            assert price.price == expected
            assert price.provider == chosen.source.value
            assert price.observed_at == datetime.fromisoformat(chosen.provider_timestamp)
