"""Convert downloaded daily zips to typed Parquet files, streaming so memory stays small.

    data/raw/bookTicker/ETHUSDT-bookTicker-2023-09-15.zip -> data/parquet/quotes/2023-09-15.parquet
    data/raw/aggTrades/ETHUSDT-aggTrades-2023-09-15.zip   -> data/parquet/trades/2023-09-15.parquet

Quotes columns:  ts (int64, exchange transaction_time, ms), event_ts (int64, ms),
                 bid, bid_qty, ask, ask_qty (float64)
Trades columns:  ts (int64, transact_time, ms), price, qty (float64),
                 buyer_maker (bool: True = the aggressive side was a seller)

Rows are sorted by ts (stable). Nothing else is cleaned: gaps, duplicates and odd
values in the raw data are left for the student to handle.
"""
from __future__ import annotations


import zipfile
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

QUOTE_COLS = ["update_id", "best_bid_price", "best_bid_qty", "best_ask_price",
              "best_ask_qty", "transaction_time", "event_time"]
TRADE_COLS = ["agg_trade_id", "price", "quantity", "first_trade_id", "last_trade_id",
              "transact_time", "is_buyer_maker"]


def _has_header(first_line: bytes) -> bool:
    return not first_line[:1].isdigit()


def _read_csv_from_zip(zip_path: Path, names: list[str], types: dict) -> pa.Table:
    with zipfile.ZipFile(zip_path) as zf:
        inner = zf.namelist()[0]
        with zf.open(inner) as f:
            first = f.readline()
        read_opts = pacsv.ReadOptions(column_names=names,
                                      skip_rows=1 if _has_header(first) else 0,
                                      block_size=64 << 20)
        conv = pacsv.ConvertOptions(column_types=types, true_values=["true", "True"],
                                    false_values=["false", "False"])
        with zf.open(inner) as f:
            return pacsv.read_csv(f, read_options=read_opts, convert_options=conv)


def convert_quotes(zip_path: Path, out: Path) -> int:
    t = _read_csv_from_zip(zip_path, QUOTE_COLS, {
        "update_id": pa.int64(), "best_bid_price": pa.float64(), "best_bid_qty": pa.float64(),
        "best_ask_price": pa.float64(), "best_ask_qty": pa.float64(),
        "transaction_time": pa.int64(), "event_time": pa.int64()})
    t = pa.table({
        "ts": t["transaction_time"], "event_ts": t["event_time"],
        "bid": t["best_bid_price"], "bid_qty": t["best_bid_qty"],
        "ask": t["best_ask_price"], "ask_qty": t["best_ask_qty"]})
    t = t.take(pc.sort_indices(t, sort_keys=[("ts", "ascending")]))
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(t, out, compression="zstd")
    return t.num_rows


def convert_trades(zip_path: Path, out: Path) -> int:
    t = _read_csv_from_zip(zip_path, TRADE_COLS, {
        "agg_trade_id": pa.int64(), "price": pa.float64(), "quantity": pa.float64(),
        "first_trade_id": pa.int64(), "last_trade_id": pa.int64(),
        "transact_time": pa.int64(), "is_buyer_maker": pa.bool_()})
    t = pa.table({"ts": t["transact_time"], "price": t["price"], "qty": t["quantity"],
                  "buyer_maker": t["is_buyer_maker"]})
    t = t.take(pc.sort_indices(t, sort_keys=[("ts", "ascending")]))
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(t, out, compression="zstd")
    return t.num_rows


def convert_all(raw_dir: Path, parquet_dir: Path, overwrite: bool = False) -> None:
    jobs = [("bookTicker", "quotes", convert_quotes), ("aggTrades", "trades", convert_trades)]
    for stream, kind, fn in jobs:
        for z in sorted((raw_dir / stream).glob("*.zip")):
            day = z.stem.rsplit("-", 3)[-3:]
            out = parquet_dir / kind / f"{'-'.join(day)}.parquet"
            if out.exists() and not overwrite:
                continue
            n = fn(z, out)
            print(f"{out.relative_to(parquet_dir)}: {n:,} rows")
