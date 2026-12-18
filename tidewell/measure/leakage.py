"""Gate G7: lookahead probe for the offline feature/label pipeline.

Idea: if a feature at time t uses only data from before t, then scrambling everything after
a cutoff T cannot change any feature row with ts <= T, nor any label whose horizon ends
before T. The probe runs your features command twice, on the real data and on a copy whose
future (ts > T) is scrambled, and compares the outputs.

Your submission.toml declares:
    [pipeline]
    features_cmd = "python features.py --data {data} --start {start} --end {end} --out {out}"
    label_horizon_ms = 60000        # the longest look-ahead any label_ column uses

The features output is a Parquet file with an int64 `ts` column (ms), feature columns, and
label columns whose names start with `label_`.

    python -m tidewell leakage --submission submission.toml --start 2023-09-14 --end 2023-09-15
"""
from __future__ import annotations

import shlex
import sys
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ..data.loader import day_start_ms


def _copy_days(src: Path, dst: Path, days: list[str]) -> None:
    for kind in ("quotes", "trades"):
        (dst / kind).mkdir(parents=True, exist_ok=True)
        for d in days:
            shutil.copy(src / kind / f"{d}.parquet", dst / kind / f"{d}.parquet")


def _scramble_after(dst: Path, days: list[str], cutoff: int, seed: int = 0) -> int:
    rng = np.random.default_rng(seed)
    changed = 0
    for d in days:
        for kind in ("quotes", "trades"):
            path = dst / kind / f"{d}.parquet"
            t = pq.read_table(path).to_pandas()
            m = t["ts"].to_numpy() > cutoff
            k = int(m.sum())
            if not k:
                continue
            changed += k
            if kind == "quotes":
                shock = np.exp(np.cumsum(rng.normal(0, 3e-4, k)))   # a different random future path
                mid = (t.loc[m, "bid"] + t.loc[m, "ask"]) / 2 * shock
                half = (t.loc[m, "ask"] - t.loc[m, "bid"]).abs() / 2
                t.loc[m, "bid"] = (mid - half).round(2)
                t.loc[m, "ask"] = (mid + half).round(2)
                t.loc[m, "bid_qty"] = rng.permutation(t.loc[m, "bid_qty"].to_numpy())
                t.loc[m, "ask_qty"] = rng.permutation(t.loc[m, "ask_qty"].to_numpy())
            else:
                t.loc[m, "price"] = (t.loc[m, "price"] * np.exp(rng.normal(0, 1e-3, k))).round(2)
                t.loc[m, "qty"] = rng.permutation(t.loc[m, "qty"].to_numpy())
                t.loc[m, "buyer_maker"] = rng.random(k) < 0.5
            pq.write_table(pa.Table.from_pandas(t, preserve_index=False), path)
    return changed


def fill_command(cmd_t: str, **values) -> str:
    """Fill {placeholders}; a leading `python` means the interpreter running the harness."""
    cmd = cmd_t.format(**{k: shlex.quote(str(v)) for k, v in values.items()})
    if cmd.startswith("python ") or cmd.startswith("python3 "):
        cmd = shlex.quote(sys.executable) + cmd[cmd.index(" "):]
    return cmd


def _run(cmd_t: str, data: Path, start: str, end: str, out: Path, cwd: Path) -> None:
    cmd = fill_command(cmd_t, data=data, start=start, end=end, out=out)
    r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"features command failed:\n{cmd}\n{r.stderr[-3000:]}")


def _compare(a: pd.DataFrame, b: pd.DataFrame, cols: list[str]) -> dict:
    bad = {}
    for c in cols:
        x, y = a[c].to_numpy(), b[c].to_numpy()
        if x.dtype.kind in "fc" or y.dtype.kind in "fc":
            x, y = x.astype(float), y.astype(float)
            diff = ~((x == y) | (np.isnan(x) & np.isnan(y)))
        else:
            diff = x != y
        if diff.any():
            bad[c] = int(diff.sum())
    return bad


def run_probe(sub: dict, parquet_dir: Path, start: str, end: str, cutoff_ms: int | None = None) -> dict:
    pipe = sub["pipeline"]
    horizon = int(pipe["label_horizon_ms"])
    root = Path(sub["_root"])
    from .. data.loader import available_days
    days = [d for d in available_days(parquet_dir) if start <= d <= end]
    if not days:
        raise SystemExit(f"no converted data for {start}..{end} in {parquet_dir}")
    if cutoff_ms is None:
        cutoff_ms = day_start_ms(days[-1]) + 12 * 3_600_000   # noon of the last day
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        real, scr = tmp / "real", tmp / "scrambled"
        _copy_days(parquet_dir, real, days)
        _copy_days(parquet_dir, scr, days)
        n_changed = _scramble_after(scr, days, cutoff_ms)
        _run(pipe["features_cmd"], real, start, end, tmp / "f_real.parquet", root)
        _run(pipe["features_cmd"], scr, start, end, tmp / "f_scr.parquet", root)
        a = pd.read_parquet(tmp / "f_real.parquet")
        b = pd.read_parquet(tmp / "f_scr.parquet")
    for df in (a, b):
        if "ts" not in df.columns:
            raise SystemExit("features output needs an int64 `ts` column (ms)")
    feat_cols = [c for c in a.columns if c != "ts" and not c.startswith("label_")]
    label_cols = [c for c in a.columns if c.startswith("label_")]
    a_f, b_f = a[a.ts <= cutoff_ms].reset_index(drop=True), b[b.ts <= cutoff_ms].reset_index(drop=True)
    result = {"days": days, "cutoff_ms": cutoff_ms, "scrambled_rows": n_changed,
              "label_horizon_ms": horizon, "feature_columns": len(feat_cols),
              "label_columns": label_cols}
    if len(a_f) != len(b_f) or not np.array_equal(a_f.ts.to_numpy(), b_f.ts.to_numpy()):
        result.update(pass_=False, problem="the set of rows before the cutoff depends on future data")
        return result
    bad_f = _compare(a_f, b_f, feat_cols)
    lab_mask = a_f.ts.to_numpy() <= cutoff_ms - horizon
    bad_l = _compare(a_f[lab_mask], b_f[lab_mask], label_cols)
    result.update(rows_checked=len(a_f), feature_columns_changed=bad_f, label_columns_changed=bad_l,
                  pass_=not bad_f and not bad_l)
    return result
