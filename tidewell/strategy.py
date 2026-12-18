"""The interface every strategy implements. Subclass Strategy and override the three methods.

The harness calls, in market-time order:

    on_event(ev)  for every quote, trade and heartbeat. Return True to ask for a decision now.
    decide()      only after on_event returned True. Return the target position in whole ETH.
    on_fill(fill) when a confirmation of one of your orders reaches you.

Timing: the harness times every call. The time is converted to reference-machine
milliseconds and moves your clock forward: while you compute, later events wait in a queue.
G1 = p99 of (time in the on_event call that asked for the decision + time in decide()).

IMPORTANT: the Event object is reused by the harness for speed. Copy the fields you need;
do not keep a reference to `ev` itself.
"""
from __future__ import annotations

QUOTE, TRADE, HEARTBEAT = 0, 1, 2


class Event:
    """One market event as the strategy sees it.

    kind        QUOTE, TRADE or HEARTBEAT
    ts          exchange timestamp in ms (for a heartbeat: the harness clock time)
    arrival     when the event reached you, ms (ts + feed delay)
    lag         how long the event waited in your queue, ms (0 if you were idle)
    bid, bid_qty, ask, ask_qty   latest best bid/ask you have received (updated on QUOTE)
    price, qty, buyer_maker      last trade you have received (updated on TRADE);
                                 buyer_maker True means the aggressive side was a seller
    """
    __slots__ = ("kind", "ts", "arrival", "lag", "bid", "bid_qty", "ask", "ask_qty",
                 "price", "qty", "buyer_maker")

    def __init__(self):
        self.kind = HEARTBEAT
        self.ts = 0
        self.arrival = 0.0
        self.lag = 0.0
        self.bid = self.bid_qty = self.ask = self.ask_qty = float("nan")
        self.price = self.qty = float("nan")
        self.buyer_maker = False


class Fill:
    """Confirmation of one executed order. qty > 0 bought, qty < 0 sold."""
    __slots__ = ("time", "qty", "price", "fee")

    def __init__(self, time: float, qty: int, price: float, fee: float):
        self.time, self.qty, self.price, self.fee = time, qty, price, fee

    def __repr__(self):
        return f"Fill(time={self.time:.1f}, qty={self.qty}, price={self.price:.2f}, fee={self.fee:.4f})"


class Context:
    """Read-only facts the harness keeps up to date for the strategy.

    now        your current clock, ms (market time plus any time you spent computing)
    position   filled position you have been told about (sum of on_fill quantities)
    committed  position once all orders already sent are filled (what decide() targets against)
    halted     True after the daily loss limit was hit; decide() is not called until the next UTC day
    max_position, tick   limits and price step from the harness configuration
    """
    __slots__ = ("now", "position", "committed", "halted", "max_position", "tick")

    def __init__(self, max_position: int, tick: float):
        self.now = 0.0
        self.position = 0
        self.committed = 0
        self.halted = False
        self.max_position = max_position
        self.tick = tick


class Strategy:
    """Base class. `ctx` is a Context; `params` comes from submission.toml [strategy.params]."""

    def __init__(self, ctx: Context, params: dict | None = None, model_dir: str | None = None):
        self.ctx = ctx
        self.params = params or {}
        self.model_dir = model_dir

    def on_event(self, ev: Event) -> bool:
        return False

    def decide(self) -> int:
        return self.ctx.committed

    def on_fill(self, fill: Fill) -> None:
        pass
