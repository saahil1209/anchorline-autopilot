"""The broker adapter. The one place that calls Alpaca's submit_order; only orders.submit() calls it."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from typing import Protocol

from alpaca.trading.enums import OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetOrdersRequest, MarketOrderRequest

from .schedule import ET
from .state import AssetInfo

MAX_ORDERS_PER_QUERY = 500


@dataclass(frozen=True)
class BrokerOrder:
    id: str
    client_order_id: str
    symbol: str
    side: str
    status: str
    filled_qty: float
    filled_avg_price: float | None


class Broker(Protocol):
    def market_is_open(self) -> bool: ...
    def orders_for_run(self, run_id: str) -> list[BrokerOrder]: ...
    def submit(self, *, symbol: str, side: str, client_order_id: str, qty: float | None = None, notional: float | None = None) -> BrokerOrder: ...
    def get_order(self, order_id: str) -> BrokerOrder: ...
    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrder | None: ...
    def cancel(self, order_id: str) -> None: ...


def _text(value) -> str:
    return str(getattr(value, "value", value))


def _number(value) -> float | None:
    return None if value is None else float(value)


def to_broker_order(o) -> BrokerOrder:
    return BrokerOrder(id=str(o.id), client_order_id=o.client_order_id or "", symbol=o.symbol, side=_text(o.side),
                       status=_text(o.status), filled_qty=_number(o.filled_qty) or 0.0, filled_avg_price=_number(o.filled_avg_price))


class AlpacaBroker:
    """Wraps a paper TradingClient (built and checked by clients.py)."""

    def __init__(self, client):
        self._client = client

    def market_is_open(self) -> bool:
        return bool(self._client.get_clock().is_open)

    def orders_for_run(self, run_id: str) -> list[BrokerOrder]:
        prefix = f"ap-{run_id}-"
        run_day = datetime.combine(datetime.strptime(run_id[:10], "%Y-%m-%d").date(), time.min, tzinfo=ET)
        request = GetOrdersRequest(status=QueryOrderStatus.ALL, limit=MAX_ORDERS_PER_QUERY, after=run_day)
        return [to_broker_order(o) for o in self._client.get_orders(request) if (o.client_order_id or "").startswith(prefix)]

    def submit(self, *, symbol: str, side: str, client_order_id: str, qty: float | None = None, notional: float | None = None) -> BrokerOrder:
        size = {"qty": qty} if qty is not None else {"notional": notional}
        request = MarketOrderRequest(symbol=symbol, side=OrderSide(side), time_in_force=TimeInForce.DAY,
                                     client_order_id=client_order_id, **size)
        return to_broker_order(self._client.submit_order(request))

    def get_order(self, order_id: str) -> BrokerOrder:
        return to_broker_order(self._client.get_order_by_id(order_id))

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrder | None:
        return to_broker_order(self._client.get_order_by_client_id(client_order_id))

    def cancel(self, order_id: str) -> None:
        self._client.cancel_order_by_id(order_id)

    def positions(self) -> dict[str, float]:
        return {p.symbol: float(p.qty) for p in self._client.get_all_positions()}

    def asset_info(self, symbol: str) -> AssetInfo:
        asset = self._client.get_asset(symbol)
        active = _text(asset.status) == "active"
        return AssetInfo(tradable=bool(asset.tradable) and active, fractionable=bool(asset.fractionable))
