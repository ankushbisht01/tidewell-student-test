"""Gate G3: peak memory of the strategy process.

A helper process first merges the day's quotes and trades into a flat binary file. Then the
strategy runs in a fresh child process that reads that file in fixed-size chunks with numpy
(no Parquet reader, whose buffers grow over a day), and the child's resident memory is
sampled. Almost everything measured is therefore your strategy's.
The limit (1 GB) applies to the whole process: Python, libraries, your model and state.
The official measurement also runs it inside Docker with --memory=1g.

    python -m tidewell memory --submission submission.toml --day 2023-09-15
"""
from __future__ import annotations

import json
import resource
import subprocess
import sys
import time
from pathlib import Path

import psutil


def _rss_mb() -> float:
    return psutil.Process().memory_info().rss / 2**20


def _peak_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 2**20 if sys.platform == "darwin" else peak / 2**10


EVENT_DTYPE = [("kind", "i1"), ("ts", "f8"), ("f1", "f8"), ("f2", "f8"), ("f3", "f8"), ("f4", "f8")]


def prepare_events(parquet_dir: Path, day: str, out_file: Path, batch: int = 1_000_000) -> int:
    """Merge one day's quotes and trades into a flat binary file of EVENT_DTYPE rows, in time
    order (quotes before trades at equal ts). Runs in its own short-lived process, so the
    Parquet reader's memory is not charged to the strategy."""
    import numpy as np
    import pyarrow.parquet as pq

    dt = np.dtype(EVENT_DTYPE)
    tr = pq.read_table(parquet_dir / "trades" / f"{day}.parquet", columns=["ts", "price", "qty", "buyer_maker"])
    t_ts = tr.column("ts").to_numpy().astype(np.float64)
    t_rows = np.empty(len(t_ts), dt)
    t_rows["kind"], t_rows["ts"] = 1, t_ts
    t_rows["f1"], t_rows["f2"] = tr.column("price").to_numpy(), tr.column("qty").to_numpy()
    t_rows["f3"] = tr.column("buyer_maker").to_numpy(zero_copy_only=False).astype(np.float64)
    t_rows["f4"] = np.nan
    del tr
    ti, n = 0, 0
    held = np.empty(0, dt)
    qf = pq.ParquetFile(parquet_dir / "quotes" / f"{day}.parquet")
    with open(out_file, "wb") as out:
        def emit(q, cut):
            nonlocal ti, n
            tj = ti + int(np.searchsorted(t_ts[ti:], cut, side="left")) if cut is not None else len(t_ts)
            rows = np.concatenate([q, t_rows[ti:tj]])
            rows = rows[np.lexsort((rows["kind"], rows["ts"]))]   # stable: keeps quote order
            rows.tofile(out)
            n += len(rows)
            ti = tj
        for b in qf.iter_batches(batch_size=batch, columns=["ts", "bid", "bid_qty", "ask", "ask_qty"]):
            q = np.empty(b.num_rows, dt)
            q["kind"], q["ts"] = 0, b.column(0).to_numpy().astype(np.float64)
            for i, name in enumerate(("f1", "f2", "f3", "f4"), start=1):
                q[name] = b.column(i).to_numpy()
            q = np.concatenate([held, q])
            if not len(q):
                continue
            cut = q["ts"][-1]
            keep = q["ts"] < cut                    # quotes at the last ts wait for the next batch
            held = q[~keep]
            emit(q[keep], cut)
        emit(held, None)
    return n


def _event_chunks(path: Path, chunk: int = 20_000):
    """Yield (kind, ts, f1, f2, f3, f4) tuples from the flat file, a fixed-size chunk at a time."""
    import numpy as np

    dt = np.dtype(EVENT_DTYPE)
    with open(path, "rb") as f:
        while True:
            a = np.fromfile(f, dtype=dt, count=chunk)
            if not len(a):
                return
            yield from zip(a["kind"].tolist(), a["ts"].tolist(), a["f1"].tolist(), a["f2"].tolist(),
                           a["f3"].tolist(), a["f4"].tolist())


def child_main(argv: list[str]) -> None:
    """Entry point inside the child process."""
    import argparse

    from ..config import load_config, load_submission
    from ..loading import from_submission, strategy_factory
    from ..strategy import HEARTBEAT, QUOTE, Context, Event

    p = argparse.ArgumentParser()
    p.add_argument("--submission")
    p.add_argument("--strategy")
    p.add_argument("--params", default="{}")
    p.add_argument("--model-dir")
    p.add_argument("--events-file", required=True)
    p.add_argument("--max-events", type=int, default=0)
    a = p.parse_args(argv)

    cfg = load_config()
    base = _rss_mb()
    if a.submission:
        factory = from_submission(load_submission(a.submission))
    else:
        factory = strategy_factory(a.strategy, json.loads(a.params), a.model_dir)
    ctx = Context(cfg["risk"]["max_position"], cfg["market"]["tick"])
    strat = factory(ctx)
    after_init = _rss_mb()
    ev = Event()
    hb_ms = cfg["latency"]["heartbeat_ms"]
    max_pos = cfg["risk"]["max_position"]
    samples, peak_sampled, n = [], after_init, 0
    hb = None
    t0 = time.time()
    for kind, ts, f1, f2, f3, f4 in _event_chunks(Path(a.events_file)):
        if hb is None:
            hb = ts - ts % hb_ms + hb_ms
        while hb <= ts:
            ev.kind, ev.ts, ev.arrival = HEARTBEAT, hb, hb
            ctx.now = hb
            if strat.on_event(ev):
                t = strat.decide()
                if isinstance(t, (int, float)) and abs(t) <= max_pos:
                    ctx.committed = ctx.position = int(t)
            hb += hb_ms
        ev.kind, ev.ts, ev.arrival = kind, ts, ts + 1.0
        if kind == QUOTE:
            ev.bid, ev.bid_qty, ev.ask, ev.ask_qty = f1, f2, f3, f4
        else:
            ev.price, ev.qty, ev.buyer_maker = f1, f2, f3 == 1.0
        ctx.now = ts + 1.0
        if strat.on_event(ev):
            t = strat.decide()
            if isinstance(t, (int, float)) and abs(t) <= max_pos:
                ctx.committed = ctx.position = int(t)
        n += 1
        if n % 20_000 == 0:
            r = _rss_mb()
            peak_sampled = max(peak_sampled, r)
            if n % 1_000_000 == 0:
                samples.append((n, round(r, 1)))
        if a.max_events and n >= a.max_events:
            break
    print(json.dumps({
        "events": n, "seconds": round(time.time() - t0, 1),
        "rss_after_imports_mb": round(base, 1),
        "rss_after_strategy_init_mb": round(after_init, 1),
        "peak_rss_mb": round(max(_peak_mb(), peak_sampled), 1),
        "rss_every_million_events": samples,
    }))


def measure_memory(args: list[str], limit_mb: float, data_dir: str, day: str) -> dict:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        ev_file = Path(tmp) / "events.bin"
        prep = subprocess.run(
            [sys.executable, "-c", "import sys; from pathlib import Path; "
             "from tidewell.measure.memory import prepare_events; "
             "print(prepare_events(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])))",
             data_dir, day, str(ev_file)], capture_output=True, text=True)
        if prep.returncode != 0:
            return {"error": "could not read the day's data: " + prep.stderr[-2000:], "pass": False}
        cmd = [sys.executable, "-c", "import sys; from tidewell.measure.memory import child_main; "
               "child_main(sys.argv[1:])", *args, "--events-file", str(ev_file)]
        out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        return {"error": out.stderr[-4000:], "pass": False,
                "note": "the strategy process failed (a kill by the memory cap also lands here)"}
    res = json.loads(out.stdout.strip().splitlines()[-1])
    res["day"] = day
    res["limit_mb"] = limit_mb
    res["pass"] = res["peak_rss_mb"] <= limit_mb
    return res


def dir_size_mb(path: str | Path) -> float:
    p = Path(path)
    if not p.exists():
        return 0.0
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 2**20
