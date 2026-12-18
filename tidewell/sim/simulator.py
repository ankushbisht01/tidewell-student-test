"""Event-driven replay simulator that charges the strategy for its own compute time.

Clock rules (all times in ms since the Unix epoch, market time):
  * an event stamped ts at the exchange reaches the strategy at arrival = ts + feed_delay
  * the strategy handles it at start = max(arrival, free_at); free_at moves forward by the
    measured time of each call (converted to reference-machine ms), so a slow strategy
    falls behind and later events queue up
  * when decide() returns a new target at time t, a market order for the difference reaches
    the exchange at x = t + order_delay and fills against the recorded best bid/ask at x
    (up to the displayed quantity; any remainder one tick worse), paying the taker fee
  * the fill confirmation reaches the strategy at x + feed_delay (on_fill)

Faults (gate G6) only change what the strategy receives; fills always use the true book.
"""
from __future__ import annotations

import math
import threading
import time
import traceback
from array import array
from collections import deque
from dataclasses import dataclass, field

import numpy as np
import psutil

from ..data.loader import DAY_MS, merge_stream
from ..strategy import QUOTE, TRADE, HEARTBEAT, Context, Event, Fill
from .faults import apply_faults

HOUR_MS = 3_600_000
MINUTE_MS = 60_000
CHUNK = 1_000_000


@dataclass
class SimResult:
    days: list = field(default_factory=list)
    fills: list = field(default_factory=list)            # (exchange_time_ms, qty, price, fee)
    grid_t: np.ndarray | None = None                     # minute grid, ms
    grid_mid: np.ndarray | None = None                   # true mid at each grid time
    decision_ms: array = field(default_factory=lambda: array("d"))
    lag_ms: array = field(default_factory=lambda: array("d"))   # sampled queue waits
    busy_ms_by_hour: dict = field(default_factory=dict)
    n_events: int = 0
    covered_ms: float = 0.0                              # market time with data (first to last quote per day)
    n_heartbeats: int = 0
    n_decisions: int = 0
    n_fills_received: int = 0
    rejects: dict = field(default_factory=dict)
    stale_violations: int = 0
    halts: list = field(default_factory=list)
    thread_violation: str | None = None
    crash: str | None = None
    fault_info: list = field(default_factory=list)
    speed_factor: float = 1.0
    cpu_slowdown: float = 1.0
    wall_seconds: float = 0.0


class Simulator:
    def __init__(self, cfg: dict, strategy_factory, speed_factor: float = 1.0,
                 cpu_slowdown: float = 1.0, faults: bool = False, lag_sample_every: int = 97,
                 progress: bool = True):
        self.cfg = cfg
        self.factory = strategy_factory
        self.speed_factor = speed_factor
        self.cpu_slowdown = cpu_slowdown
        self.faults = faults
        self.lag_every = lag_sample_every
        self.progress = progress

    def run(self, days) -> SimResult:
        cfg = self.cfg
        feed = float(cfg["latency"]["feed_delay_ms"])
        odelay = float(cfg["latency"]["order_delay_ms"])
        hb_ms = float(cfg["latency"]["heartbeat_ms"])
        fee_rate = cfg["costs"]["taker_fee_bp"] / 1e4
        tick = cfg["market"]["tick"]
        max_pos = int(cfg["risk"]["max_position"])
        max_opm = int(cfg["risk"]["max_orders_per_minute"])
        loss_limit = float(cfg["risk"]["daily_loss_limit_usdt"])
        stale_ms = float(cfg["risk"]["stale_data_ms"])
        scale = self.speed_factor * self.cpu_slowdown / 1e6   # ns -> reference ms

        res = SimResult(speed_factor=self.speed_factor, cpu_slowdown=self.cpu_slowdown)
        perf, cpu = time.perf_counter_ns, time.process_time_ns
        wall0 = time.time()

        ctx = Context(max_pos, tick)
        thread_base = threading.active_count()
        proc = (psutil.Process(), {c.pid for c in psutil.Process().children()})
        strat = self.factory(ctx)
        if threading.active_count() > thread_base:
            res.thread_violation = "strategy started Python threads in __init__"
        on_event, decide, on_fill = strat.on_event, strat.decide, strat.on_fill
        ev = Event()

        # state shared with the helpers below
        st = dict(free_at=-math.inf, cash=0.0, pos_x=0, committed=0, halted=False,
                  last_mkt=-math.inf, day_eq0=0.0)
        pending: deque = deque()
        order_times: deque = deque()
        fills = res.fills
        busy = res.busy_ms_by_hour
        rejects = res.rejects
        dec_ms = res.decision_ms
        grid_t_parts, grid_mid_parts = [], []
        book = {}

        def mid_at(t):
            k = int(book["ts"].searchsorted(float(t), side="right")) - 1
            if k < 0:
                k = 0
            return 0.5 * (book["bid"][k] + book["ask"][k])

        def send(qty, t_send):
            x = t_send + odelay
            k = int(book["ts"].searchsorted(float(x), side="right")) - 1
            if k < 0:
                k = 0
            n = abs(qty)
            if qty > 0:
                px, avail, worse = book["ask"][k], book["ask_qty"][k], book["ask"][k] + tick
            else:
                px, avail, worse = book["bid"][k], book["bid_qty"][k], book["bid"][k] - tick
            at_best = min(n, avail) if avail == avail else n
            price = (at_best * px + (n - at_best) * worse) / n
            fee = n * price * fee_rate
            st["cash"] -= qty * price + fee
            st["pos_x"] += qty
            st["committed"] += qty
            ctx.committed = st["committed"]
            fills.append((x, qty, price, fee))
            pending.append((x + feed, Fill(x, qty, price, fee)))
            order_times.append(t_send)

        def reject(reason):
            rejects[reason] = rejects.get(reason, 0) + 1

        def handle_target(target, t_send):
            if isinstance(target, bool) or not isinstance(target, (int, np.integer)):
                if isinstance(target, (float, np.floating)) and float(target).is_integer():
                    target = int(target)
                else:
                    reject("invalid_target")
                    return
            target = int(target)
            if abs(target) > max_pos:
                reject("position_limit")
                return
            committed = st["committed"]
            qty = target - committed
            if qty == 0:
                return
            if abs(target) > abs(committed) and t_send - st["last_mkt"] > stale_ms:
                reject("stale_data")
                res.stale_violations += 1
                return
            while order_times and order_times[0] <= t_send - MINUTE_MS:
                order_times.popleft()
            if len(order_times) >= max_opm:
                reject("order_rate")
                return
            send(qty, t_send)

        def step(a):
            """Deliver the current contents of `ev` (arrival time a) to the strategy."""
            start = a if a > st["free_at"] else st["free_at"]
            while pending and pending[0][0] <= start:
                _, fl = pending.popleft()
                ctx.position += fl.qty
                ctx.now = start
                t0 = perf()
                on_fill(fl)
                d = (perf() - t0) * scale
                h = int(start // HOUR_MS)
                busy[h] = busy.get(h, 0.0) + d
                start += d
                res.n_fills_received += 1
            ev.lag = start - a
            ctx.now = start
            t0 = perf()
            want = on_event(ev)
            d = (perf() - t0) * scale
            end = start + d
            if want and not st["halted"]:
                ctx.now = end
                c0 = cpu()
                w0 = perf()
                target = decide()
                w = perf() - w0
                c = cpu() - c0
                dd = (w if w > c else c) * scale
                end += dd
                dec_ms.append(d + dd)
                res.n_decisions += 1
                ctx.now = end
                handle_target(target, end)
            h = int(start // HOUR_MS)
            busy[h] = busy.get(h, 0.0) + (end - start)
            st["free_at"] = end

        crashed = False
        for day_i, d in enumerate(days):
            day0 = d.day_start_ms
            day_end = day0 + DAY_MS
            # float copy of the timestamps: searchsorted with a float on an int64 array would
            # convert the whole array on every call
            book.update(ts=d.q_ts.astype(np.float64), bid=d.bid, ask=d.ask, bid_qty=d.bid_qty,
                        ask_qty=d.ask_qty)
            res.days.append(d.day)
            if d.n_quotes:
                res.covered_ms += float(d.q_ts[-1] - d.q_ts[0])
            gt = day0 + np.arange(0, DAY_MS + 1, MINUTE_MS, dtype=np.int64)
            k = np.clip(np.searchsorted(d.q_ts, gt, side="right") - 1, 0, None)
            grid_t_parts.append(gt[:-1])
            grid_mid_parts.append((0.5 * (d.bid[k] + d.ask[k]))[:-1])
            last_day_end_mid = 0.5 * (d.bid[k[-1]] + d.ask[k[-1]])
            if crashed:
                continue

            st["halted"] = False
            ctx.halted = False
            st["day_eq0"] = st["cash"] + st["pos_x"] * mid_at(day0)

            stream = merge_stream(d)
            if self.faults:
                stream, info = apply_faults(stream, day0, cfg, day_i)
                info["day"] = d.day
                res.fault_info.append(info)
            kind, ts, f1, f2, f3, f4 = stream
            n = len(ts)
            res.n_events += n
            hb = day0 + hb_ms
            hb_count = 0
            t_day = time.time()
            try:
                for c0 in range(0, n, CHUNK):
                    c1 = min(n, c0 + CHUNK)
                    K, T = kind[c0:c1].tolist(), ts[c0:c1].tolist()
                    F1, F2, F3, F4 = (f[c0:c1].tolist() for f in (f1, f2, f3, f4))
                    lag_every = self.lag_every
                    for j in range(c1 - c0):
                        t = T[j]
                        a = t + feed
                        while hb <= a:
                            self._heartbeat(ev, hb, step, st, ctx, mid_at, send, loss_limit, res, hb_count,
                                            thread_base, proc)
                            hb_count += 1
                            hb += hb_ms
                        kj = K[j]
                        ev.kind = kj
                        ev.ts = t
                        ev.arrival = a
                        if kj == QUOTE:
                            ev.bid = F1[j]
                            ev.bid_qty = F2[j]
                            ev.ask = F3[j]
                            ev.ask_qty = F4[j]
                        else:
                            ev.price = F1[j]
                            ev.qty = F2[j]
                            ev.buyer_maker = F3[j] == 1.0
                        st["last_mkt"] = a
                        step(a)
                        if j % lag_every == 0:
                            res.lag_ms.append(ev.lag)
                while hb < day_end:
                    self._heartbeat(ev, hb, step, st, ctx, mid_at, send, loss_limit, res, hb_count,
                                    thread_base, proc)
                    hb_count += 1
                    hb += hb_ms
            except Exception:
                res.crash = f"{d.day}: " + traceback.format_exc(limit=8)
                crashed = True
            res.n_heartbeats += hb_count
            if self.progress:
                print(f"  {d.day}: {n:,} events, {res.n_decisions:,} decisions so far, "
                      f"{len(fills):,} fills, {time.time() - t_day:.0f}s", flush=True)

        if grid_t_parts:
            res.grid_t = np.concatenate(grid_t_parts + [np.array([grid_t_parts[-1][-1] + MINUTE_MS])])
            res.grid_mid = np.concatenate(grid_mid_parts + [np.array([last_day_end_mid])])
        res.wall_seconds = time.time() - wall0
        return res

    @staticmethod
    def _heartbeat(ev, hb, step, st, ctx, mid_at, send, loss_limit, res, hb_count, thread_base, proc):
        ev.kind = HEARTBEAT
        ev.ts = hb
        ev.arrival = hb
        step(hb)
        # daily loss limit, checked on the true book every heartbeat
        if not st["halted"]:
            eq = st["cash"] + st["pos_x"] * mid_at(hb)
            if eq - st["day_eq0"] <= -loss_limit:
                st["halted"] = True
                ctx.halted = True
                res.halts.append(hb)
                if st["committed"] != 0:
                    send(-st["committed"], st["free_at"] if st["free_at"] > hb else hb)
        # extra threads / child processes are not allowed (gate G2)
        if hb_count % 600 == 0 and res.thread_violation is None:
            if threading.active_count() > thread_base:
                res.thread_violation = "strategy runs extra Python threads"
            elif hb_count % 6000 == 0:
                p, base_pids = proc
                new = []
                for c in p.children():
                    try:
                        if c.pid not in base_pids and c.status() != psutil.STATUS_ZOMBIE:
                            new.append(f"{c.name()} (pid {c.pid})")
                    except psutil.Error:
                        pass
                if new:
                    res.thread_violation = "strategy runs child processes: " + ", ".join(new)
