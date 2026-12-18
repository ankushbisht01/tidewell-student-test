"""Record the live Binance ETHUSDT futures feed to Parquet, in the same format as the archive.

    python -m tidewell record --out data/live_parts --hours 24      # Ctrl-C to stop early
    python -m tidewell finalize --parts data/live_parts --out data/parquet

The recorder keeps two WebSocket connections (best bid/ask and aggregated trades), reconnects
with back-off when a connection drops, and writes a small Parquet part file every
`flush_seconds`, so a crash loses at most that much. `finalize` merges the parts into one
file per UTC day (data/parquet/quotes/<day>.parquet, data/parquet/trades/<day>.parquet),
sorted and de-duplicated, which the simulator reads exactly like archive days.

Extra column recv_ts = when this machine received the message (ms, local clock). Silent
periods longer than gap_warn_seconds are written to gaps.csv: your data has holes, and
your model has to live with them.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import signal
import time
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

QUOTE_SCHEMA = pa.schema([("ts", pa.int64()), ("event_ts", pa.int64()), ("bid", pa.float64()),
                          ("bid_qty", pa.float64()), ("ask", pa.float64()), ("ask_qty", pa.float64()),
                          ("update_id", pa.int64()), ("recv_ts", pa.int64())])
TRADE_SCHEMA = pa.schema([("ts", pa.int64()), ("price", pa.float64()), ("qty", pa.float64()),
                          ("buyer_maker", pa.bool_()), ("agg_id", pa.int64()), ("recv_ts", pa.int64())])


def parse_quote(d: dict, recv: int):
    return (int(d["T"]), int(d["E"]), float(d["b"]), float(d["B"]), float(d["a"]), float(d["A"]),
            int(d["u"]), recv)


def parse_trade(d: dict, recv: int):
    return (int(d["T"]), float(d["p"]), float(d["q"]), bool(d["m"]), int(d["a"]), recv)


def _utc_day(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).date().isoformat()


class Recorder:
    def __init__(self, cfg: dict, out: Path, hours: float | None = None, verbose: bool = True):
        self.cfg = cfg
        self.out = Path(out)
        self.deadline = time.time() + hours * 3600 if hours else None
        self.buf = {"quotes": [], "trades": []}
        self.last_msg = {"quotes": time.time(), "trades": time.time()}
        self.counts = {"quotes": 0, "trades": 0}
        self.lag_ms = []
        self.stop = asyncio.Event()
        self.verbose = verbose
        self.seq = 0

    def _log(self, msg: str):
        line = f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')} {msg}"
        if self.verbose:
            print(line, flush=True)
        with open(self.out / "recorder.log", "a") as f:
            f.write(line + "\n")

    def _gap(self, stream: str, start: float, end: float, reason: str):
        path = self.out / "gaps.csv"
        new = not path.exists()
        with open(path, "a") as f:
            if new:
                f.write("stream,start_utc,end_utc,seconds,reason\n")
            f.write(f"{stream},{dt.datetime.fromtimestamp(start, dt.timezone.utc).isoformat()},"
                    f"{dt.datetime.fromtimestamp(end, dt.timezone.utc).isoformat()},{end - start:.1f},{reason}\n")

    async def _stream(self, name: str, url: str, parse):
        import websockets
        backoff = 1
        while not self.stop.is_set():
            try:
                async with websockets.connect(url, open_timeout=15, ping_interval=20, max_queue=None) as ws:
                    self._log(f"{name}: connected")
                    backoff = 1
                    async for raw in ws:
                        recv = int(time.time() * 1000)
                        d = json.loads(raw)
                        d = d.get("data", d)
                        self.buf[name].append(parse(d, recv))
                        now = time.time()
                        if now - self.last_msg[name] > self.cfg["live"]["gap_warn_seconds"]:
                            self._gap(name, self.last_msg[name], now, "silent stream")
                        self.last_msg[name] = now
                        self.counts[name] += 1
                        if name == "quotes" and self.counts[name] % 1000 == 0:
                            self.lag_ms.append(recv - int(d["E"]))
                        if self.stop.is_set():
                            break
            except Exception as e:  # network errors, server disconnects (Binance closes every 24 h)
                if self.stop.is_set():
                    break
                t0 = time.time()
                self._log(f"{name}: connection lost ({type(e).__name__}: {e}); retry in {backoff}s")
                await asyncio.sleep(backoff)
                self._gap(name, self.last_msg[name], time.time(), f"reconnect after {type(e).__name__}")
                backoff = min(backoff * 2, 60)
                _ = t0

    def flush(self):
        for name, schema in (("quotes", QUOTE_SCHEMA), ("trades", TRADE_SCHEMA)):
            rows, self.buf[name] = self.buf[name], []
            if not rows:
                continue
            cols = list(zip(*rows))
            t = pa.table([pa.array(c, type=f.type) for c, f in zip(cols, schema)], schema=schema)
            day = _utc_day(rows[0][0])
            d = self.out / name / day
            d.mkdir(parents=True, exist_ok=True)
            self.seq += 1
            pq.write_table(t, d / f"{int(time.time() * 1000)}-{self.seq:06d}.parquet", compression="zstd")

    async def _flusher(self):
        every = self.cfg["live"]["flush_seconds"]
        last_report = time.time()
        prev = dict(self.counts)
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=every)
            except asyncio.TimeoutError:
                pass
            self.flush()
            now = time.time()
            if now - last_report >= 60:
                rate = {k: (self.counts[k] - prev[k]) / (now - last_report) for k in self.counts}
                lag = sorted(self.lag_ms[-200:])
                med = lag[len(lag) // 2] if lag else float("nan")
                self._log(f"quotes {rate['quotes']:.0f}/s, trades {rate['trades']:.1f}/s, "
                          f"feed lag median {med:.0f} ms, total {self.counts}")
                prev, last_report = dict(self.counts), now
            if self.deadline and now >= self.deadline:
                self.stop.set()

    async def run(self):
        self.out.mkdir(parents=True, exist_ok=True)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.stop.set)
            except NotImplementedError:
                pass
        self._log(f"recording to {self.out} "
                  f"({'until stopped' if not self.deadline else f'for {(self.deadline - time.time()) / 3600:.1f} h'})")
        live = self.cfg["live"]
        tasks = [asyncio.create_task(self._stream("quotes", live["quotes_url"], parse_quote)),
                 asyncio.create_task(self._stream("trades", live["trades_url"], parse_trade)),
                 asyncio.create_task(self._flusher())]
        await self.stop.wait()
        for t in tasks[:2]:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.flush()
        self._log(f"stopped; total {self.counts}")


def finalize(parts: Path, out: Path) -> list[str]:
    """Merge part files into one sorted, de-duplicated Parquet file per UTC day and stream."""
    done = []
    for name, key in (("quotes", "update_id"), ("trades", "agg_id")):
        for day_dir in sorted((parts / name).glob("*")):
            files = sorted(day_dir.glob("*.parquet"))
            if not files:
                continue
            t = pa.concat_tables([pq.read_table(f) for f in files])
            # parts are written by arrival; keep one row per exchange id, then sort by exchange time
            idx = pc.sort_indices(t, sort_keys=[(key, "ascending")])
            t = t.take(idx)
            ids = t[key].to_numpy()
            keep = pa.array(np.concatenate([[True], ids[1:] != ids[:-1]]) if len(ids) else np.zeros(0, bool))
            t = t.filter(keep)
            t = t.take(pc.sort_indices(t, sort_keys=[("ts", "ascending")]))
            dest = out / name / f"{day_dir.name}.parquet"
            dest.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(t, dest, compression="zstd")
            done.append(f"{name}/{day_dir.name}: {t.num_rows:,} rows")
    return done
