"""Tests of the simulator's clock, fill, fee and risk rules on small synthetic days."""
import time

import numpy as np
import pytest

from tidewell.config import load_config, with_overrides
from tidewell.data.loader import DAY_MS, DayData, day_start_ms
from tidewell.sim.metrics import summarise
from tidewell.sim.simulator import Simulator
from tidewell.strategy import HEARTBEAT, QUOTE, Strategy

DAY = "2023-09-15"
D0 = day_start_ms(DAY)


def make_day(jump_at_ms=None, jump=1.0, step_ms=10, hours=1.0):
    """Quotes every step_ms for `hours` from day start: bid 100.00 / ask 100.01 (qty 3),
    both shifted by `jump` from D0 + jump_at_ms onwards. One trade per second."""
    n = int(hours * 3_600_000 / step_ms)
    ts = D0 + np.arange(n, dtype=np.int64) * step_ms
    bid = np.full(n, 100.0)
    if jump_at_ms is not None:
        bid[ts >= D0 + jump_at_ms] += jump
    ask = bid + 0.01
    qty = np.full(n, 3.0)
    t_ts = D0 + np.arange(0, int(hours * 3600), dtype=np.int64) * 1000 + 3
    return DayData(day=DAY, day_start_ms=D0, q_ts=ts, bid=bid, bid_qty=qty, ask=ask, ask_qty=qty.copy(),
                   t_ts=t_ts, t_price=np.full(len(t_ts), 100.0), t_qty=np.full(len(t_ts), 0.5),
                   t_buyer_maker=np.zeros(len(t_ts), bool))


def cfg_(**over):
    return with_overrides(load_config(), **over)


class BuyOnceAt(Strategy):
    """Buys `size` at the first quote with ts >= at_ms, optionally burning `burn_ms` in decide()."""

    def __init__(self, ctx, params=None, model_dir=None):
        super().__init__(ctx, params, model_dir)
        self.done = False
        self.fills = []
        self.max_seen_ts = -1

    def on_event(self, ev):
        assert ev.arrival <= self.ctx.now + 1e-9, "an event arrived from the strategy's future"
        if ev.kind == QUOTE and not self.done and ev.ts >= D0 + self.params["at_ms"]:
            self.done = True
            return True
        return False

    def decide(self):
        end = time.perf_counter() + self.params.get("burn_ms", 0) / 1000
        while time.perf_counter() < end:
            pass
        return self.params.get("size", 1)

    def on_fill(self, fill):
        self.fills.append(fill)


def run(cfg, params, day, faults=False):
    holder = {}

    def factory(ctx):
        s = BuyOnceAt(ctx, params)
        holder["s"] = s
        return s

    res = Simulator(cfg, factory, speed_factor=1.0, faults=faults, progress=False).run([day])
    return res, holder["s"]


def test_fast_decision_fills_before_the_jump():
    cfg = cfg_()
    res, s = run(cfg, {"at_ms": 100_000}, make_day(jump_at_ms=100_010, jump=1.0))
    x, qty, price, fee = res.fills[0]
    assert qty == 1
    assert price == pytest.approx(100.01)           # ask before the jump
    assert x < D0 + 100_010
    assert fee == pytest.approx(100.01 * cfg["costs"]["taker_fee_bp"] * 1e-4)


def test_slow_decision_fills_after_the_jump():
    cfg = cfg_()
    res, s = run(cfg, {"at_ms": 100_000, "burn_ms": 20}, make_day(jump_at_ms=100_010, jump=1.0))
    x, qty, price, fee = res.fills[0]
    assert x >= D0 + 100_000 + 1 + 20 + 1 - 0.5     # arrival + compute + order delay
    assert price == pytest.approx(101.01)           # the price had moved: latency cost 1.00
    assert res.decision_ms[0] >= 19.0


def test_size_beyond_displayed_quantity_fills_a_tick_worse():
    cfg = cfg_()
    res, _ = run(cfg, {"at_ms": 100_000, "size": 5}, make_day())
    _, qty, price, _ = res.fills[0]
    assert qty == 5
    assert price == pytest.approx((3 * 100.01 + 2 * 100.02) / 5)


def test_position_limit_rejects():
    cfg = cfg_()
    res, _ = run(cfg, {"at_ms": 100_000, "size": 6}, make_day())
    assert not res.fills
    assert res.rejects == {"position_limit": 1}


def test_fill_confirmation_arrives_after_feed_delay():
    cfg = cfg_()
    res, s = run(cfg, {"at_ms": 100_000}, make_day())
    assert len(s.fills) == 1
    assert s.ctx.position == 1 and s.ctx.committed == 1


class Churn(Strategy):
    """Flips between +1 and -1 on every quote: exceeds the order-rate limit."""

    def on_event(self, ev):
        return ev.kind == QUOTE

    def decide(self):
        return -1 if self.ctx.committed > 0 else 1


def test_order_rate_limit():
    cfg = cfg_()
    res = Simulator(cfg, lambda ctx: Churn(ctx), speed_factor=1.0, progress=False).run([make_day(hours=0.05)])
    per_min = len(res.fills) / (0.05 * 60)
    assert per_min <= cfg["risk"]["max_orders_per_minute"] + 1e-9
    assert res.rejects.get("order_rate", 0) > 0


class HoldLong(Strategy):
    def on_event(self, ev):
        return ev.kind == QUOTE and self.ctx.committed == 0 and not self.ctx.halted

    def decide(self):
        return 5


def test_daily_loss_limit_flattens_and_halts():
    cfg = cfg_(**{"risk.daily_loss_limit_usdt": 3.0})
    day = make_day(jump_at_ms=600_000, jump=-1.0)      # price falls 1.00 with 5 ETH long = -5 USDT
    res = Simulator(cfg, lambda ctx: HoldLong(ctx), speed_factor=1.0, progress=False).run([day])
    assert len(res.halts) == 1
    assert res.fills[-1][1] == -5                      # flattened
    assert len(res.fills) == 2                         # and no new trades after the halt


class StaleBuyer(Strategy):
    """Ignores staleness: tries to buy on a heartbeat long after the last quote."""

    def on_event(self, ev):
        return ev.kind == HEARTBEAT and ev.ts > D0 + 60_000 and self.ctx.committed == 0

    def decide(self):
        return 1


def test_stale_data_is_rejected():
    cfg = cfg_()
    day = make_day(hours=0.01)                         # quotes stop after 36 s; heartbeats go on
    res = Simulator(cfg, lambda ctx: StaleBuyer(ctx), speed_factor=1.0, progress=False).run([day])
    assert res.stale_violations > 0


class Crasher(Strategy):
    def on_event(self, ev):
        if ev.kind == QUOTE and ev.ts >= D0 + 5_000:
            raise ValueError("boom")
        return False


def test_crash_is_reported_not_raised():
    cfg = cfg_()
    res = Simulator(cfg, lambda ctx: Crasher(ctx), speed_factor=1.0, progress=False).run([make_day(hours=0.01)])
    assert res.crash and "boom" in res.crash
    s = summarise(res, cfg)
    assert not s["gates"]["G6_fault_tolerance"]["pass"]


def test_busy_time_is_charged_and_events_queue():
    cfg = cfg_()

    class Slow(Strategy):
        def on_event(self, ev):
            if ev.kind != QUOTE:
                return False
            end = time.perf_counter() + 0.0002     # 0.2 ms per event, events every 10 ms
            while time.perf_counter() < end:
                pass
            return False

    res = Simulator(cfg, lambda ctx: Slow(ctx), speed_factor=60.0, progress=False).run([make_day(hours=0.01)])
    s = summarise(res, cfg)
    # 0.2 ms x 60 = 12 ms of reference time per 10 ms event: the strategy cannot keep up
    assert s["gates"]["G2_cpu_budget"]["worst_hour_busy_share"] > 0.3 * 0.01  # share of a full hour
    assert s["queue_wait_ms"]["max"] > 100


def test_faults_are_injected_and_survivable():
    cfg = cfg_()
    from strategies.imbalance import Imbalance
    day = make_day(hours=24, step_ms=500)
    res = Simulator(cfg, lambda ctx: Imbalance(ctx), speed_factor=1.0, faults=True, progress=False).run([day])
    assert res.crash is None
    info = res.fault_info[0]
    assert info["outage_ms"] == 30_000 and info["malformed"] == 1 and info["duplicated"] > 0


def test_flat_strategy_pnl_is_only_compute_cost():
    cfg = cfg_()
    from strategies.flat import Flat
    res = Simulator(cfg, lambda ctx: Flat(ctx), speed_factor=1.0, progress=False).run([make_day(hours=24, step_ms=500)])
    s = summarise(res, cfg)
    assert s["trading_pnl_usdt"] == 0
    assert s["net_pnl_per_day_usdt"] == pytest.approx(-0.05 * (24 + 3.0))
