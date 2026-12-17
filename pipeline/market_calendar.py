"""
US equity market calendar (NYSE/Nasdaq): full holidays and 13:00 ET early closes.

Hard-coded from the published NYSE schedule so the pipeline needs no new
dependency. Extend the tables before the last listed year runs out; a
warning is logged for any date past COVERED_THROUGH_YEAR.
"""

import logging
from datetime import date, datetime

logger = logging.getLogger(__name__)

COVERED_THROUGH_YEAR = 2027

MARKET_HOLIDAYS = {
    # 2026
    date(2026, 1, 1),    # New Year's Day
    date(2026, 1, 19),   # Martin Luther King Jr. Day
    date(2026, 2, 16),   # Washington's Birthday
    date(2026, 4, 3),    # Good Friday
    date(2026, 5, 25),   # Memorial Day
    date(2026, 6, 19),   # Juneteenth
    date(2026, 7, 3),    # Independence Day (observed)
    date(2026, 9, 7),    # Labor Day
    date(2026, 11, 26),  # Thanksgiving
    date(2026, 12, 25),  # Christmas
    # 2027
    date(2027, 1, 1),    # New Year's Day
    date(2027, 1, 18),   # Martin Luther King Jr. Day
    date(2027, 2, 15),   # Washington's Birthday
    date(2027, 3, 26),   # Good Friday
    date(2027, 5, 31),   # Memorial Day
    date(2027, 6, 18),   # Juneteenth (observed)
    date(2027, 7, 5),    # Independence Day (observed)
    date(2027, 9, 6),    # Labor Day
    date(2027, 11, 25),  # Thanksgiving
    date(2027, 12, 24),  # Christmas (observed)
}

# Days the market closes at 13:00 ET.
EARLY_CLOSES = {
    date(2026, 11, 27),  # Day after Thanksgiving
    date(2026, 12, 24),  # Christmas Eve
    date(2027, 11, 26),  # Day after Thanksgiving
}

EARLY_CLOSE_H, EARLY_CLOSE_M = 13, 0

_warned_years = set()


def _as_date(d) -> date:
    return d.date() if isinstance(d, datetime) else d


def _check_coverage(d: date) -> None:
    if d.year > COVERED_THROUGH_YEAR and d.year not in _warned_years:
        _warned_years.add(d.year)
        logger.warning(
            "market_calendar has no holiday data for %d; treating every weekday "
            "as a trading day. Update pipeline/market_calendar.py.", d.year
        )


def is_trading_day(d) -> bool:
    """True if the US equity market is open at all on this date."""
    d = _as_date(d)
    _check_coverage(d)
    return d.weekday() < 5 and d not in MARKET_HOLIDAYS


def close_time(d):
    """(hour, minute) ET of the close on a trading day."""
    d = _as_date(d)
    if d in EARLY_CLOSES:
        return EARLY_CLOSE_H, EARLY_CLOSE_M
    return 16, 0
