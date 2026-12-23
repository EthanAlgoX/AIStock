"""Cross-year regression for the shared XSHG calendar and daily paper path."""
from datetime import date, datetime
from unittest.mock import patch

import pandas as pd
import pytest
from exchange_calendars.errors import DateOutOfBounds
from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar

from src.core import trading_calendar as tc


class LegacyXSHG(XSHGExchangeCalendar):
    @classmethod
    def precomputed_holidays(cls):
        holidays = pd.DatetimeIndex(super().precomputed_holidays())
        return holidays[holidays.year <= 2026]


@pytest.fixture
def legacy():
    calendar = LegacyXSHG(start="2026-01-01", end="2026-12-31")
    with patch.object(tc.xcals, "get_calendar", return_value=calendar):
        yield calendar


def test_extension_preserves_2026_and_uses_2027_holiday_ranges(legacy):
    cal = tc.get_exchange_calendar("XSHG")
    assert cal.last_session == pd.Timestamp("2027-12-31")
    assert legacy.last_session == pd.Timestamp("2026-12-31")
    assert cal.sessions_in_range(legacy.first_session, legacy.last_session).equals(legacy.sessions)
    assert cal.date_to_session("2027-01-01", direction="previous") == pd.Timestamp("2026-12-31")
    for holiday in (
        "2027-01-01", "2027-01-31", "2027-02-05", "2027-02-12",
        "2027-02-14", "2027-04-05", "2027-05-03", "2027-05-04",
        "2027-05-05", "2027-05-08", "2027-06-09", "2027-09-15",
        "2027-09-26", "2027-10-01", "2027-10-07", "2027-10-09",
    ):
        assert not cal.is_session(holiday), holiday
    for session in (
        "2027-01-04", "2027-02-04", "2027-02-15", "2027-04-06",
        "2027-05-06", "2027-06-10", "2027-09-16", "2027-10-08",
        "2027-12-31",
    ):
        assert cal.is_session(session), session
    with pytest.raises(DateOutOfBounds):
        cal.date_to_session("2028-01-03", direction="previous")


def test_analysis_date_and_phase_use_same_calendar(legacy):
    assert not tc.is_market_open("cn", date(2027, 1, 1))
    assert tc.is_market_open("cn", date(2027, 1, 4))
    assert tc.get_effective_trading_date("cn", datetime(2027, 1, 4, 14, 59)) == date(2026, 12, 31)
    assert tc.get_effective_trading_date("cn", datetime(2027, 1, 4, 15, 0)) == date(2027, 1, 4)
    assert tc.infer_market_phase("cn", datetime(2027, 1, 1, 12)) == tc.MarketPhase.NON_TRADING
    assert tc.infer_market_phase("cn", datetime(2027, 1, 4, 12)) == tc.MarketPhase.LUNCH_BREAK


def test_real_upstream_2027_data_and_other_markets_are_not_replaced(legacy):
    # Simulate a newer upstream with an extra holiday not in the provisional
    # notice. It must remain authoritative and the fallback must not mutate it.
    class FutureXSHG(LegacyXSHG):
        @classmethod
        def precomputed_holidays(cls):
            return super().precomputed_holidays().union(pd.DatetimeIndex(["2027-01-01", "2027-01-04"]))

    future = FutureXSHG(start="2026-01-01", end="2027-12-31")
    with patch.object(tc.xcals, "get_calendar", return_value=future):
        assert tc.get_exchange_calendar("XSHG") is future
        assert not future.is_session("2027-01-04")
    assert tc.get_exchange_calendar("XNYS") is legacy
    assert tc.get_exchange_calendar("XSHG") is tc.get_exchange_calendar("XSHG")


@pytest.mark.parametrize(("now", "expected"), [
    ("2027-01-01 00:20:00", date(2026, 12, 31)),
    ("2027-01-04 07:19:59", date(2026, 12, 31)),
    ("2027-01-04 07:20:00", date(2027, 1, 4)),
])
def test_paper_portfolio_close_and_range(legacy, now, expected):
    from src.services.simulation_portfolio_service import SimulationPortfolioService

    with patch.object(pd.Timestamp, "now", return_value=pd.Timestamp(now, tz="UTC")):
        assert SimulationPortfolioService._last_closed("CN") == expected
    assert SimulationPortfolioService._sessions("CN", date(2026, 12, 30), date(2027, 1, 5)) == [
        "2026-12-30", "2026-12-31", "2027-01-04", "2027-01-05",
    ]


def test_cn_history_provider_start_bound_uses_same_calendar(legacy):
    from data_provider.tencent_fetcher import _first_trading_date_on_or_after
    from data_provider.tickflow_fetcher import TickFlowFetcher

    assert _first_trading_date_on_or_after(datetime(2027, 1, 1)) == datetime(2027, 1, 4)
    assert TickFlowFetcher._first_trading_date_on_or_after(datetime(2027, 1, 1)) == datetime(2027, 1, 4)
