"""Alpaca and Gemini clients. Hard rule 1: paper only, and the check is made at startup."""
from __future__ import annotations

from typing import Mapping

import requests
from alpaca.trading.client import TradingClient
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import ConfigError
from .llm import GeminiClient

PAPER_URL = "https://paper-api.alpaca.markets"
PAPER_ACCOUNT_PREFIX = "PA"
# Env vars that could point the broker client at another host. Any of them being set is a hard stop.
FORBIDDEN_BROKER_ENV = ("APCA_API_BASE_URL",)


READ_RETRIES = 3
READ_BACKOFF_S = 0.5


def harden_session(session: requests.Session) -> requests.Session:
    """No pooled connections (a connection idle during a long model wait is closed by the server, and the next request on it
    dies with RemoteDisconnected), and reads are retried when the server drops one. Orders (POST) are never retried here."""
    session.headers["Connection"] = "close"
    retry = Retry(total=READ_RETRIES, connect=READ_RETRIES, read=READ_RETRIES, backoff_factor=READ_BACKOFF_S,
                  allowed_methods=frozenset({"GET", "HEAD"}), status_forcelist=(), raise_on_status=False)
    for scheme in ("https://", "http://"):
        session.mount(scheme, HTTPAdapter(max_retries=retry))
    return session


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
    client = TradingClient(key, secret, paper=True)
    harden_session(client._session)
    return client


def make_llm_client(env: Mapping[str, str]) -> GeminiClient:
    return GeminiClient.create(_require(env, "GEMINI_API_KEY"))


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
