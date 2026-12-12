"""Alpaca and Anthropic clients. Hard rule 1: paper only, and the check is made at startup."""
from __future__ import annotations

from typing import Mapping

from alpaca.trading.client import TradingClient
from anthropic import Anthropic

from .config import ConfigError

PAPER_URL = "https://paper-api.alpaca.markets"
PAPER_ACCOUNT_PREFIX = "PA"
# Env vars that could point the broker client at another host. Any of them being set is a hard stop.
FORBIDDEN_BROKER_ENV = ("APCA_API_BASE_URL",)


class NotPaperAccount(SystemExit):
    """Raised (and exits the process) when the broker is not the Alpaca paper account."""

    def __init__(self, reason: str):
        super().__init__(f"REFUSING TO RUN: {reason}")
        self.reason = reason


def _require(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "")
    if not value:
        raise ConfigError(f"{name} is not set (put it in .env or the environment)")
    return value


def make_trading_client(env: Mapping[str, str]) -> TradingClient:
    for name in FORBIDDEN_BROKER_ENV:
        if env.get(name):
            raise NotPaperAccount(f"{name} is set; the broker host cannot be overridden")
    key = _require(env, "ALPACA_API_KEY")
    secret = _require(env, "ALPACA_SECRET_KEY")
    return TradingClient(key, secret, paper=True)


def make_anthropic_client(env: Mapping[str, str]) -> Anthropic:
    return Anthropic(api_key=_require(env, "ANTHROPIC_API_KEY"))


def assert_paper(client, account) -> None:
    """Exit unless the client points at the paper host and the account number looks like a paper account."""
    base = getattr(client, "_base_url", None)
    if base is None:
        raise NotPaperAccount("cannot read the broker host from the client")
    host = str(getattr(base, "value", base)).rstrip("/")
    if host != PAPER_URL:
        raise NotPaperAccount(f"broker host is {host}, not the paper host")
    number = str(getattr(account, "account_number", ""))
    if not number.startswith(PAPER_ACCOUNT_PREFIX):
        raise NotPaperAccount("account number does not look like a paper account")
