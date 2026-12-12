"""Alpaca clock and calendar checks, read-only."""
from datetime import date

from alpaca.trading.requests import GetCalendarRequest


def is_trading_day(client, day: date) -> bool:
    calendar = client.get_calendar(GetCalendarRequest(start=day, end=day))
    return any(entry.date == day for entry in calendar)


def market_is_open(client) -> bool:
    return bool(client.get_clock().is_open)
