"""Real-time paper trading: run a strategy on the live Binance feed with simulated fills.

    python -m tidewell paper --submission submission.toml --hours 72 --out results/paper

No real orders are sent. Each order is filled against the first live quote stamped at or
after (send time + one-way network latency), where the latency is the running median of
(receive time - exchange event time). The same risk rules apply as in the simulator.

This mode is a live demonstration. Timings depend on the machine and its network (often
tens of ms to the exchange), so the official score comes from replaying the recorded feed
through the simulator, where every strategy is timed on equal terms.

Outputs in --out: status.json (refreshed every 10 s), fills.csv, paper.log, summary.json.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import signal
import time
from collections import deque
from pathlib import Path

import numpy as np

from ..strategy import HEARTBEAT, QUOTE, TRADE, Context, Event, Fill

HOUR_MS = 3_600_000


class PaperTrader:
    def __init__(self, cfg: dict, factory, out: Path, hours: float | None = None):
        self.cfg = cfg
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.deadline = time.time() + hours * 3600 if hours else None
        r = cfg["risk"]
        self.max_pos, self.max_opm = int(r["max_position"]), int(r["max_orders_per_minute"])
        self.loss_limit, self.stale_ms = float(r["daily_loss_limit_usdt"]), float(r["stale_data_ms"])
        self.fee_rate = cfg["costs"]["taker_fee_bp"] / 1e4
        self.tick = cfg["market"]["tick"]
        self.ctx = Context(self.max_pos, self.tick)
        self.strat = factory(self.ctx)
        self.ev = Event()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.stop = asyncio.Event()
        self.cash = 0.0
        self.pos = 0
        self.mid = float("nan")
        self.book = None
        self.pending = []                 # [exchange_time_due, qty, t_send]
        self.order_times = deque()
        self.lags = deque(maxlen=2000)
        self.dec_ms = []
        self.busy = {}
        self.rejects = {}
        self.halted_day = None
        self.day = None
        self.day_eq0 = 0.0
        self.last_mkt = -1e18
        self.n = {"quotes": 0, "trades": 0, "decisions": 0, "fills": 0}
        self.crash = None
        self.started = time.time()
        self.fills_f = open(self.out / "fills.csv", "a")
        if self.fills_f.tell() == 0:
            self.fills_f.write("exchange_time_ms,qty,price,fee,sent_local_ms\n")

    # ---------- helpers ----------
    def _log(self, msg):
        line = f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')} {msg}"
        print(line, flush=True)
        with open(self.out / "paper.log", "a") as f:
            f.write(line + "\n")

    def equity(self):
        return self.cash + self.pos * (self.mid if self.mid == self.mid else 0.0)

    def latency_ms(self):
        if not self.lags:
            return 50.0
        return max(1.0, float(np.median(self.lags)))

    def _reject(self, why):
        self.rejects[why] = self.rejects.get(why, 0) + 1

    def _target(self, target, now):
        if isinstance(target, (float, np.floating)) and float(target).is_integer():
            target = int(target)
        if isinstance(target, bool) or not isinstance(target, (int, np.integer)):
            return self._reject("invalid_target")
        target = int(target)
        if abs(target) > self.max_pos:
            return self._reject("position_limit")
        qty = target - self.ctx.committed
        if qty == 0:
            return
        if abs(target) > abs(self.ctx.committed) and now - self.last_mkt > self.stale_ms:
            return self._reject("stale_data")
        while self.order_times and self.order_times[0] <= now - 60_000:
            self.order_times.popleft()
        if len(self.order_times) >= self.max_opm:
            return self._reject("order_rate")
        self._send(qty, now)

    def _send(self, qty, now):
        self.pending.append([now + self.latency_ms(), qty, now])
        self.order_times.append(now)
        self.ctx.committed += qty

    def _try_fills(self, ts):
        """Fill pending orders whose exchange arrival time has been reached by quote ts."""
        if not self.pending or self.book is None:
            return
        keep = []
        bid, bq, ask, aq = self.book
        for due, qty, sent in self.pending:
            if ts < due:
                keep.append([due, qty, sent])
                continue
            n = abs(qty)
            px, avail, worse = (ask, aq, ask + self.tick) if qty > 0 else (bid, bq, bid - self.tick)
            at_best = min(n, avail)
            price = (at_best * px + (n - at_best) * worse) / n
            fee = n * price * self.fee_rate
            self.cash -= qty * price + fee
            self.pos += qty
            self.ctx.position += qty
            self.n["fills"] += 1
            self.fills_f.write(f"{ts},{qty},{price:.4f},{fee:.6f},{sent:.0f}\n")
            self.fills_f.flush()
            t0 = time.perf_counter_ns()
            self.strat.on_fill(Fill(ts, qty, price, fee))
            self._busy(time.time() * 1000, (time.perf_counter_ns() - t0) / 1e6)
        self.pending = keep

    def _busy(self, now, ms):
        h = int(now // HOUR_MS)
        self.busy[h] = self.busy.get(h, 0.0) + ms

    # ---------- event handling ----------
    def handle(self, kind, d, recv):
        ev, ctx = self.ev, self.ctx
        now = time.time() * 1000
        if kind == QUOTE:
            b, a = float(d["b"]), float(d["a"])
            self.book = (b, float(d["B"]), a, float(d["A"]))
            self.mid = 0.5 * (b + a)
            ev.kind, ev.ts, ev.arrival = QUOTE, int(d["T"]), recv
            ev.bid, ev.bid_qty, ev.ask, ev.ask_qty = self.book
            self.lags.append(recv - int(d["E"]))
            self.last_mkt = recv
            self.n["quotes"] += 1
            self._try_fills(int(d["T"]))
        elif kind == TRADE:
            ev.kind, ev.ts, ev.arrival = TRADE, int(d["T"]), recv
            ev.price, ev.qty, ev.buyer_maker = float(d["p"]), float(d["q"]), bool(d["m"])
            self.last_mkt = recv
            self.n["trades"] += 1
        else:
            ev.kind, ev.ts, ev.arrival = HEARTBEAT, int(now), now
            self._daily(now)
        ev.lag = now - ev.arrival
        ctx.now = now
        t0 = time.perf_counter_ns()
        want = self.strat.on_event(ev)
        d1 = (time.perf_counter_ns() - t0) / 1e6
        total = d1
        if want and not ctx.halted:
            c0, w0 = time.process_time_ns(), time.perf_counter_ns()
            target = self.strat.decide()
            w, c = (time.perf_counter_ns() - w0) / 1e6, (time.process_time_ns() - c0) / 1e6
            total += max(w, c)
            self.dec_ms.append(d1 + max(w, c))
            self.n["decisions"] += 1
            self._target(target, time.time() * 1000)
        self._busy(now, total)

    def _daily(self, now):
        day = int(now // 86_400_000)
        if day != self.day:
            self.day, self.day_eq0 = day, self.equity()
            self.ctx.halted = False
        if not self.ctx.halted and self.equity() - self.day_eq0 <= -self.loss_limit:
            self.ctx.halted = True
            self._log("daily loss limit hit: flattening and halting until the next UTC day")
            if self.ctx.committed:
                self._send(-self.ctx.committed, now)

    # ---------- tasks ----------
    async def _reader(self, kind, url):
        import websockets
        backoff = 1
        while not self.stop.is_set():
            try:
                async with websockets.connect(url, open_timeout=15, ping_interval=20, max_queue=None) as ws:
                    self._log(f"{'quotes' if kind == QUOTE else 'trades'} connected")
                    backoff = 1
                    async for raw in ws:
                        d = json.loads(raw)
                        await self.queue.put((kind, d.get("data", d), time.time() * 1000))
            except Exception as e:
                if self.stop.is_set():
                    break
                self._log(f"connection lost ({type(e).__name__}); retry in {backoff}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _heartbeat(self):
        hb = self.cfg["latency"]["heartbeat_ms"] / 1000
        while not self.stop.is_set():
            await asyncio.sleep(hb)
            await self.queue.put((HEARTBEAT, None, time.time() * 1000))

    async def _consumer(self):
        while not self.stop.is_set():
            kind, d, recv = await self.queue.get()
            try:
                self.handle(kind, d, recv)
            except Exception:
                import traceback
                self.crash = traceback.format_exc(limit=6)
                self._log("STRATEGY CRASHED:\n" + self.crash)
                self.stop.set()

    async def _reporter(self):
        last_print = 0
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=10)
            except asyncio.TimeoutError:
                pass
            s = self.summary()
            (self.out / "status.json").write_text(json.dumps(s, indent=2))
            if time.time() - last_print >= 60:
                self._log(f"equity {s['equity_usdt']:+.2f} USDT, position {s['position']}, "
                          f"fills {s['fills']}, decision p99 {s['decision_ms_p99']:.3f} ms, "
                          f"feed latency {s['feed_latency_ms']:.0f} ms, queue {self.queue.qsize()}")
                last_print = time.time()
            if self.deadline and time.time() >= self.deadline:
                self.stop.set()

    def summary(self):
        dec = np.array(self.dec_ms[-200_000:]) if self.dec_ms else np.zeros(1)
        worst = max(self.busy.values()) / HOUR_MS if self.busy else 0.0
        return {
            "updated_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "running_hours": round((time.time() - self.started) / 3600, 3),
            "equity_usdt": round(self.equity(), 4), "position": self.pos,
            "fills": self.n["fills"], "decisions": self.n["decisions"],
            "quotes": self.n["quotes"], "trades": self.n["trades"],
            "decision_ms_p50": float(np.percentile(dec, 50)), "decision_ms_p99": float(np.percentile(dec, 99)),
            "worst_hour_busy_share": worst, "feed_latency_ms": self.latency_ms(),
            "rejects": self.rejects, "halted": self.ctx.halted, "crash": self.crash,
            "note": "live demonstration; the official score is the replay of the recorded feed",
        }

    async def run(self):
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.stop.set)
            except NotImplementedError:
                pass
        live = self.cfg["live"]
        self._log("paper trading started (no real orders are sent)")
        tasks = [asyncio.create_task(self._reader(QUOTE, live["quotes_url"])),
                 asyncio.create_task(self._reader(TRADE, live["trades_url"])),
                 asyncio.create_task(self._heartbeat()),
                 asyncio.create_task(self._consumer()),
                 asyncio.create_task(self._reporter())]
        await self.stop.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        s = self.summary()
        (self.out / "summary.json").write_text(json.dumps(s, indent=2))
        self.fills_f.close()
        self._log(f"stopped: {json.dumps(s)}")
        return s
