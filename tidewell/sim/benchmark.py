"""Calibration benchmark: makes timings comparable across machines.

A fixed workload (pure-Python loops and small numpy operations, like a strategy's hot path)
is timed. speed_factor = reference_seconds / local_seconds, where reference_seconds is the
same workload on the reference machine (config [benchmark]). A time measured here,
multiplied by speed_factor, is the time the reference machine would have taken.
"""
from __future__ import annotations

import math
import statistics
import time

import numpy as np


def _workload() -> float:
    # Pure-Python part: incremental features over a stream of ticks.
    acc, ema_fast, ema_slow, last = 0.0, 0.0, 0.0, 100.0
    d = dict.fromkeys(range(1024), 0.0)
    for i in range(3_000_000):
        px = 100.0 + math.sin(i * 0.001) + (i % 7) * 0.01
        r = px - last
        last = px
        ema_fast += 0.1 * (r - ema_fast)
        ema_slow += 0.01 * (r - ema_slow)
        d[i & 1023] = ema_fast - ema_slow
        acc += abs(d[(i * 31) & 1023])
    # numpy part: many tiny operations (per-decision inference shape).
    rng = np.random.default_rng(0)
    w = rng.standard_normal((32, 64))
    x = rng.standard_normal(32)
    for _ in range(150_000):
        h = np.tanh(x @ w)
        acc += float(h.sum())
    # one medium matrix product (batch work)
    a = rng.standard_normal((300, 300))
    acc += float((a @ a).trace())
    return acc


def run_benchmark(repeats: int = 5) -> float:
    """Median wall seconds of the workload."""
    _workload()  # warm up
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        _workload()
        times.append(time.perf_counter() - t0)
    return statistics.median(times)


def speed_factor(cfg: dict, repeats: int = 5) -> tuple[float, float]:
    local = run_benchmark(repeats)
    return cfg["benchmark"]["reference_seconds"] / local, local
