"""A deterministic ledger date and exchange clock for portfolio valuation tests."""
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from src.core.trading_calendar import get_market_now


SHANGHAI_OPEN = datetime(2026, 5, 20, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
SHANGHAI_CLOSED = SHANGHAI_OPEN.replace(hour=17, minute=30)


@contextmanager
def valuation_clock(instant, *, ledger_day=None):
    def market_clock(market, current_time=None):
        return get_market_now(market, current_time or instant)

    with patch("src.core.trading_calendar.get_market_now", side_effect=market_clock), \
            patch("src.services.portfolio_service.date") as ledger_date, \
            patch("src.services.portfolio_daily_service.datetime", wraps=datetime) as daily_clock:
        ledger_date.today.return_value = ledger_day or instant.date()
        daily_clock.now.side_effect = lambda tz=None: instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
        yield
