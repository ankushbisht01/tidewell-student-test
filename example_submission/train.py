"""Example nightly retrain: picks the imbalance threshold that did best on the training days.

    python example_submission/train.py --data data/parquet --start 2023-09-04 --end 2023-09-08 --model-dir example_submission/model

A deliberately simple "model": one number. It shows the contract (read raw days, write a
model directory the strategy loads), not a good approach.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from features import build_day  # noqa: E402

from tidewell.config import load_config  # noqa: E402
from tidewell.data.loader import iter_days  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--data", required=True)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--model-dir", required=True)
    a = p.parse_args()
    fee_bp = load_config()["costs"]["taker_fee_bp"]
    df = pd.concat([build_day(d) for d in iter_days(a.data, a.start, a.end)]).dropna()
    best = None
    for thr in [0.9, 0.95, 0.99, 0.995, 0.999]:
        sel = df[df.imb.abs() > thr]
        if len(sel) < 100:
            continue
        edge = float((np.sign(sel.imb) * sel.label_ret_5s).mean() - 2 * fee_bp)   # bp per round trip
        if best is None or edge > best[1]:
            best = (thr, edge)
    out = Path(a.model_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "params.json").write_text(json.dumps(
        {"threshold": best[0], "offline_edge_bp": round(best[1], 3), "rows": len(df),
         "start": a.start, "end": a.end}, indent=2))
    print(f"threshold {best[0]} (offline edge {best[1]:.2f} bp per round trip) -> {out}")


if __name__ == "__main__":
    main()
