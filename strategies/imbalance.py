"""Baseline: the desk's current hand-written rule (order-book imbalance).

imbalance = (bid_qty - ask_qty) / (bid_qty + ask_qty), from the best bid/ask only.
If imbalance > threshold, go long `size` ETH; if < -threshold, go short; hold at least
`hold_ms`, then return to flat unless the signal is still there. It throttles itself to stay
inside the 60-orders-per-minute risk limit: no new entries after 50 orders in the last 60 s,
no orders at all after 58.

Parameters (submission.toml [strategy.params] or --params):
    threshold  default 0.999
    hold_ms    default 5000
    size       default 1
"""
from collections import deque

from tidewell.strategy import HEARTBEAT, QUOTE, Strategy


class Imbalance(Strategy):
    def __init__(self, ctx, params=None, model_dir=None):
        super().__init__(ctx, params, model_dir)
        self.threshold = float(self.params.get("threshold", 0.999))
        self.hold_ms = float(self.params.get("hold_ms", 5_000))
        self.size = int(self.params.get("size", 1))
        self.signal = 0
        self.entered_at = -1e18
        self.last_quote_arrival = -1e18
        self.want = 0
        self.orders = deque()          # times of decisions that changed the target

    def _room(self, entry: bool) -> bool:
        now = self.ctx.now
        while self.orders and self.orders[0] <= now - 60_000:
            self.orders.popleft()
        return len(self.orders) < (50 if entry else 58)

    def on_event(self, ev) -> bool:
        if ev.kind == QUOTE:
            b, a = ev.bid_qty, ev.ask_qty
            if not (b > 0 and a > 0) or ev.bid != ev.bid:   # skip malformed quotes
                return False
            self.last_quote_arrival = ev.arrival
            imb = (b - a) / (b + a)
            sig = 1 if imb > self.threshold else (-1 if imb < -self.threshold else 0)
            now = self.ctx.now
            if sig != 0 and sig * self.size != self.ctx.committed and self._room(True):
                self.want = sig * self.size
                self.entered_at = now
                return True
            if sig == 0 and self.ctx.committed != 0 and now - self.entered_at >= self.hold_ms \
                    and self._room(False):
                self.want = 0
                return True
            return False
        if ev.kind == HEARTBEAT:
            stale = self.ctx.now - self.last_quote_arrival > 500
            if stale and self.ctx.committed != 0:      # feed problem: get flat
                self.want = 0
                return True
        return False

    def decide(self) -> int:
        if self.want != self.ctx.committed:
            self.orders.append(self.ctx.now)
        return self.want
