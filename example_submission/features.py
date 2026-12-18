"""Example features pipeline: shows the submission contract, not a good model.

    python example_submission/features.py --data data/parquet --start 2023-09-04 --end 2023-09-05 --out f.parquet

Output: one row per second of market time with
    ts            int64, ms: the time the row describes (only data that arrived by ts is used)
    imb           order-book imbalance at ts (a feature)
    label_ret_5s  mid return in bp from ts to ts + 5 s (a label: names start with label_)
The leakage probe (python -m tidewell leakage) checks exactly this contract.
"""
import argparse

import numpy as np
import pandas as pd

from tidewell.data.loader import DAY_MS, iter_days, merge_stream

FEED_MS = 1.0          # same feed delay as the simulator
HORIZON_MS = 5_000


def build_day(d, sample_ms=1000):
    kind, ts, f1, f2, f3, f4 = merge_stream(d)
    is_q = kind == 0
    q_arrival = ts[is_q] + FEED_MS
    bq, aq = f2[is_q], f4[is_q]
    imb_all = (bq - aq) / (bq + aq)
    sample_t = np.arange(d.day_start_ms + sample_ms, d.day_start_ms + DAY_MS, sample_ms, dtype=np.int64)
    # last quote that had ARRIVED by each sample time (side="right" on arrival, never on future data)
    k = np.searchsorted(q_arrival, sample_t, side="right") - 1
    ok = k >= 0
    sample_t, k = sample_t[ok], k[ok]
    out = pd.DataFrame({"ts": sample_t, "imb": imb_all[k]})
    # label from the exchange book: mid at ts + horizon versus mid at ts
    q_ts = d.q_ts.astype(np.float64)
    mid = 0.5 * (d.bid + d.ask)
    k0 = np.clip(np.searchsorted(q_ts, sample_t, side="right") - 1, 0, None)
    k1 = np.clip(np.searchsorted(q_ts, sample_t + HORIZON_MS, side="right") - 1, 0, None)
    lab = (mid[k1] / mid[k0] - 1) * 1e4
    lab[sample_t + HORIZON_MS >= d.day_start_ms + DAY_MS] = np.nan
    out["label_ret_5s"] = lab
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--data", required=True)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()
    parts = [build_day(d) for d in iter_days(a.data, a.start, a.end)]
    pd.concat(parts, ignore_index=True).to_parquet(a.out)


if __name__ == "__main__":
    main()
