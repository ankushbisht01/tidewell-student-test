"""Load converted Parquet days into numpy arrays and merge quotes and trades into one stream.

Event kinds in the merged stream:
    QUOTE = 0   f1..f4 = bid, bid_qty, ask, ask_qty
    TRADE = 1   f1..f3 = price, qty, buyer_maker (1.0 = aggressive seller); f4 = nan
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

QUOTE, TRADE, HEARTBEAT = 0, 1, 2
DAY_MS = 86_400_000


@dataclass
class DayData:
    day: str
    day_start_ms: int
    q_ts: np.ndarray      # int64 ms, sorted
    bid: np.ndarray
    bid_qty: np.ndarray
    ask: np.ndarray
    ask_qty: np.ndarray
    t_ts: np.ndarray      # int64 ms, sorted
    t_price: np.ndarray
    t_qty: np.ndarray
    t_buyer_maker: np.ndarray  # bool

    @property
    def n_quotes(self) -> int:
        return len(self.q_ts)

    @property
    def n_trades(self) -> int:
        return len(self.t_ts)


def day_start_ms(day: str) -> int:
    d = dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp() * 1000)


def available_days(parquet_dir: str | Path) -> list[str]:
    parquet_dir = Path(parquet_dir)
    q = {p.stem for p in (parquet_dir / "quotes").glob("*.parquet")}
    t = {p.stem for p in (parquet_dir / "trades").glob("*.parquet")}
    return sorted(q & t)


def load_day(parquet_dir: str | Path, day: str) -> DayData:
    parquet_dir = Path(parquet_dir)
    q = pq.read_table(parquet_dir / "quotes" / f"{day}.parquet",
                      columns=["ts", "bid", "bid_qty", "ask", "ask_qty"])
    t = pq.read_table(parquet_dir / "trades" / f"{day}.parquet",
                      columns=["ts", "price", "qty", "buyer_maker"])
    return DayData(
        day=day, day_start_ms=day_start_ms(day),
        q_ts=q["ts"].to_numpy(), bid=q["bid"].to_numpy(), bid_qty=q["bid_qty"].to_numpy(),
        ask=q["ask"].to_numpy(), ask_qty=q["ask_qty"].to_numpy(),
        t_ts=t["ts"].to_numpy(), t_price=t["price"].to_numpy(), t_qty=t["qty"].to_numpy(),
        t_buyer_maker=t["buyer_maker"].to_numpy(zero_copy_only=False),
    )


def merge_stream(d: DayData):
    """Return (kind int8, ts int64, f1, f2, f3, f4 float64) sorted by ts; quotes before trades at equal ts."""
    nq, nt = d.n_quotes, d.n_trades
    kind = np.concatenate([np.zeros(nq, np.int8), np.ones(nt, np.int8)])
    ts = np.concatenate([d.q_ts, d.t_ts])
    f1 = np.concatenate([d.bid, d.t_price])
    f2 = np.concatenate([d.bid_qty, d.t_qty])
    f3 = np.concatenate([d.ask, d.t_buyer_maker.astype(np.float64)])
    f4 = np.concatenate([d.ask_qty, np.full(nt, np.nan)])
    order = np.lexsort((kind, ts))
    return kind[order], ts[order], f1[order], f2[order], f3[order], f4[order]


def iter_days(parquet_dir: str | Path, start: str, end: str):
    """Yield DayData for every available day in [start, end]."""
    for day in available_days(parquet_dir):
        if start <= day <= end:
            yield load_day(parquet_dir, day)
