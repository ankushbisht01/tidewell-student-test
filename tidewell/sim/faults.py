"""Fault injection for gate G6. Faults change only what the strategy receives, never the
exchange's own book that fills are priced against.

Per day: duplicated events, swapped neighbouring events, one malformed quote (missing bid),
and one feed outage (all market events dropped; heartbeats continue).
"""
from __future__ import annotations

import numpy as np

from ..data.loader import QUOTE


def apply_faults(stream, day_start_ms: int, cfg: dict, day_index: int):
    kind, ts, f1, f2, f3, f4 = (a.copy() for a in stream)
    fc = cfg["faults"]
    rng = np.random.default_rng(fc["seed"] * 1000 + day_index)
    info = {}

    # 1. one outage: drop market events in [s, s + outage)
    out_ms = int(fc["outage_seconds"] * 1000)
    s = int(rng.integers(day_start_ms + 3_600_000, day_start_ms + 82_800_000 - out_ms))
    keep = (ts < s) | (ts >= s + out_ms)
    kind, ts, f1, f2, f3, f4 = (a[keep] for a in (kind, ts, f1, f2, f3, f4))
    info["outage_start_ms"] = s
    info["outage_ms"] = out_ms

    # 2. one malformed quote: missing bid price
    q_idx = np.flatnonzero(kind == QUOTE)
    n_bad = min(int(fc["malformed_per_day"]), len(q_idx))
    bad = rng.choice(q_idx, size=n_bad, replace=False) if n_bad else np.array([], int)
    f1[bad] = np.nan
    info["malformed"] = int(n_bad)

    # 3. swap neighbouring events that are within the reorder window
    n = len(ts)
    cand = np.flatnonzero(np.diff(ts) <= fc["reorder_window_ms"])
    n_swap = int(len(cand) * fc["reorder_rate"])
    if n_swap:
        sw = np.unique(rng.choice(cand, size=n_swap, replace=False))
        sw = sw[np.concatenate([[True], np.diff(sw) > 1])]   # no overlapping swaps
        for a in (kind, ts, f1, f2, f3, f4):
            tmp = a[sw].copy()
            a[sw] = a[sw + 1]
            a[sw + 1] = tmp
    info["swapped"] = n_swap

    # 4. duplicate a share of events (delivered twice in a row)
    reps = np.ones(n, dtype=np.int64)
    n_dup = int(n * fc["duplicate_rate"])
    if n_dup:
        reps[rng.choice(n, size=n_dup, replace=False)] = 2
    kind, ts, f1, f2, f3, f4 = (np.repeat(a, reps) for a in (kind, ts, f1, f2, f3, f4))
    info["duplicated"] = n_dup
    return (kind, ts, f1, f2, f3, f4), info
