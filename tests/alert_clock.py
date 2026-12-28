"""Keep alert tests deterministic without replacing exchange session logic."""
from datetime import datetime
from unittest.mock import patch

from src.core.trading_calendar import get_market_now


def market_clock(at="2026-05-18T10:00:00+08:00"):
    frozen = datetime.fromisoformat(at)
    return patch(
        "src.core.trading_calendar.get_market_now",
        side_effect=lambda market, current_time=None: get_market_now(market, current_time or frozen),
    )
