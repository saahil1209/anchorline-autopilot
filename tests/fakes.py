"""Test doubles. FakeTradingClient records every call so tests can prove nothing was sent."""
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"

# Mon 14 Dec 2026, in UTC (EST: ET = UTC-5)
MON = date(2026, 12, 14)
MON_OPEN = datetime(2026, 12, 14, 14, 50, tzinfo=timezone.utc)      # 09:50 ET
MON_MIDDAY = datetime(2026, 12, 14, 17, 30, tzinfo=timezone.utc)    # 12:30 ET
MON_CLOSE = datetime(2026, 12, 14, 20, 25, tzinfo=timezone.utc)     # 15:25 ET
MON_NIGHT = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)       # 22:00 ET Mon

SECRET_KEY = "PKTESTKEYAAAA1111"
SECRET_SECRET = "SECRETSECRETBBBB2222"
SECRET_GEMINI = "AIzaSyTESTONLYSECRETVALUE0123456789"


class FakeTradingClient:
    def __init__(self, *, base_url=PAPER_URL, account_number="PA3EXAMPLE", trading_days=(), is_open=True, account_error=None):
        self._base_url = base_url
        self._account_number = account_number
        self.trading_days = set(trading_days)
        self.is_open = is_open
        self.account_error = account_error
        self.calls = []

    def get_account(self):
        self.calls.append("get_account")
        if self.account_error:
            raise self.account_error
        return SimpleNamespace(
            account_number=self._account_number, status="ACTIVE", equity="100000", cash="100000",
            buying_power="200000", last_equity="100000", trading_blocked=False, account_blocked=False,
        )

    def get_all_positions(self):
        self.calls.append("get_all_positions")
        return []

    def get_orders(self, request):
        self.calls.append("get_orders")
        return []

    def get_clock(self):
        self.calls.append("get_clock")
        return SimpleNamespace(is_open=self.is_open, timestamp=MON_OPEN, next_open=MON_OPEN, next_close=MON_CLOSE)

    def get_calendar(self, request):
        self.calls.append("get_calendar")
        return [SimpleNamespace(date=d) for d in sorted(self.trading_days) if request.start <= d <= request.end]

    def submit_order(self, *args, **kwargs):
        self.calls.append("submit_order")
        raise AssertionError("S1 must never submit an order")


def env_with_secrets():
    return {"ALPACA_API_KEY": SECRET_KEY, "ALPACA_SECRET_KEY": SECRET_SECRET, "GEMINI_API_KEY": SECRET_GEMINI, "ALPACA_ACCOUNT_NUMBER": "PA3EXAMPLE"}
