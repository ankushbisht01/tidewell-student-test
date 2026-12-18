"""Download daily Binance USD-M futures files (bookTicker and aggTrades) with SHA-256 checks.

Files come from https://data.binance.vision (Binance public data; no account needed).

    python -m tidewell download --start 2023-09-01 --end 2023-09-07

The bookTicker archive runs from 2023-05-16 to 2024-03-30 (config market.dev_start/dev_end).
For recent data, record the live feed yourself: python -m tidewell record.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://data.binance.vision/data/futures/um/daily"
STREAMS = ("bookTicker", "aggTrades")


def daterange(start: str, end: str):
    d0, d1 = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    while d0 <= d1:
        yield d0.isoformat()
        d0 += dt.timedelta(days=1)


def _fetch(url: str, retries: int = 4) -> bytes:
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == retries - 1:
                raise
            wait = 2 ** attempt
            print(f"  retry in {wait}s ({e})", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError("unreachable")


def download_day(symbol: str, stream: str, day: str, raw_dir: Path) -> Path:
    name = f"{symbol}-{stream}-{day}.zip"
    out = raw_dir / stream / name
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    url = f"{BASE}/{stream}/{symbol}/{name}"
    expected = _fetch(url + ".CHECKSUM").decode().split()[0]
    blob = _fetch(url)
    got = hashlib.sha256(blob).hexdigest()
    if got != expected:
        raise ValueError(f"checksum mismatch for {name}: {got} != {expected}")
    tmp = out.with_suffix(".part")
    tmp.write_bytes(blob)
    tmp.rename(out)
    return out


def download(cfg: dict, start: str, end: str, raw_dir: Path, streams=STREAMS,
             allow_after_dev: bool = False) -> list[Path]:
    symbol = cfg["market"]["symbol"]
    dev_end = cfg["market"]["dev_end"]
    if not allow_after_dev and end > dev_end:
        raise SystemExit(f"The bookTicker archive ends on {dev_end}; for recent data use the live "
                         "recorder (python -m tidewell record).")
    paths = []
    for day in daterange(start, end):
        for stream in streams:
            t0 = time.time()
            try:
                p = download_day(symbol, stream, day, raw_dir)
            except urllib.error.HTTPError as e:
                print(f"{day} {stream}: not available ({e.code})", file=sys.stderr)
                continue
            mb = p.stat().st_size / 1e6
            print(f"{day} {stream}: {mb:.0f} MB ({time.time() - t0:.0f}s)")
            paths.append(p)
    return paths
