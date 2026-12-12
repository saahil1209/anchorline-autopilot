"""A broker double. Each symbol can fill, partly fill, never fill, be rejected, or raise."""
from dataclasses import replace

from autopilot.broker import BrokerOrder

TERMINAL = {"filled", "canceled", "rejected", "expired"}


class FakeBroker:
    def __init__(self, prices, behaviour=None, market_open=True, existing=()):
        self.prices = prices
        self.behaviour = behaviour or {}
        self.market_open = market_open
        self.orders = {}
        self.submitted = []
        self.cancelled = []
        self.existing = list(existing)

    def market_is_open(self):
        return self.market_open

    def orders_for_run(self, run_id):
        prefix = f"ap-{run_id}-"
        return [o for o in [*self.existing, *self.orders.values()] if o.client_order_id.startswith(prefix)]

    def submit(self, *, symbol, side, client_order_id, qty=None, notional=None):
        mode = self.behaviour.get(symbol, "fill")
        if mode == "error":
            raise RuntimeError("broker unavailable")
        if mode == "submit_timeout":   # Alpaca took the order but the reply was lost
            self.behaviour[symbol] = "fill"
            self.submit(symbol=symbol, side=side, client_order_id=client_order_id, qty=qty, notional=notional)
            self.submitted.pop()
            raise TimeoutError("read timed out")
        price = self.prices[symbol]
        wanted = qty if qty is not None else round(notional / price, 6)
        status, filled = {"fill": ("filled", wanted), "partial": ("partially_filled", wanted / 2),
                          "never": ("new", 0.0), "reject": ("rejected", 0.0), "late_fill": ("new", 0.0),
                          "cancel_error": ("partially_filled", wanted / 2), "poll_error": ("new", 0.0)}[mode]
        order = BrokerOrder(id=f"o{len(self.orders) + 1}", client_order_id=client_order_id, symbol=symbol, side=side,
                            status=status, filled_qty=filled, filled_avg_price=price if filled else None)
        self.orders[order.id] = order
        self.submitted.append((side, symbol, client_order_id, qty, notional))
        return order

    def get_order(self, order_id):
        order = self.orders[order_id]
        mode = self.behaviour.get(order.symbol)
        if mode == "poll_error":
            raise ConnectionError("network down")
        if mode == "late_fill" and order.status == "pending_cancel":   # filled while the cancel was in flight
            wanted = round(7000.0 / self.prices[order.symbol], 6) if order.side == "buy" else 50.0
            self.orders[order_id] = replace(order, status="filled", filled_qty=wanted, filled_avg_price=self.prices[order.symbol])
        return self.orders[order_id]

    def get_order_by_client_id(self, client_order_id):
        matches = [o for o in self.orders.values() if o.client_order_id == client_order_id]
        if not matches:
            raise LookupError("order not found")
        return matches[0]

    def cancel(self, order_id):
        order = self.orders[order_id]
        mode = self.behaviour.get(order.symbol)
        if mode in ("cancel_error", "poll_error"):
            raise RuntimeError("422 order is not cancelable")
        if mode == "late_fill":
            self.orders[order_id] = replace(order, status="pending_cancel")
            self.cancelled.append(order.symbol)
            return
        if order.status not in TERMINAL:
            self.orders[order_id] = replace(order, status="canceled")
            self.cancelled.append(order.symbol)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def sleep(self, seconds):
        self.t += seconds

    def monotonic(self):
        return self.t
