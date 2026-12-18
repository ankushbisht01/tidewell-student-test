"""Energy and compute logging for research runs (ledger columns, gate G9).

Wrap any training or experiment command:

    python -m tidewell track --run-id R017 -- python train.py --epochs 5

It records wall time, CPU core-hours (from the operating system), GPU-hours and GPU energy
(sampled from nvidia-smi once a second, if a GPU is visible), and appends a row to
ledger/compute_log.csv. Copy the numbers into your experiment ledger row.

CPU energy is an estimate: busy core-seconds x watts_per_busy_core (config [energy]).
GPU energy is measured: the sum of sampled power draw x sampling interval.
"""
from __future__ import annotations

import csv
import datetime as dt
import resource
import shutil
import subprocess
import threading
import time
from pathlib import Path


class GpuSampler:
    def __init__(self, interval: float = 1.0):
        self.interval = interval
        self.available = shutil.which("nvidia-smi") is not None
        self.joules = 0.0
        self.busy_gpu_seconds = 0.0
        self._stop = threading.Event()
        self._thread = None

    def _loop(self):
        while not self._stop.is_set():
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=power.draw,utilization.gpu",
                     "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5).stdout
                for line in out.strip().splitlines():
                    watts, util = (float(v) for v in line.split(","))
                    self.joules += watts * self.interval
                    if util > 5:
                        self.busy_gpu_seconds += self.interval
            except Exception:
                pass
            self._stop.wait(self.interval)

    def __enter__(self):
        if self.available:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        if self._thread:
            self._thread.join()


def track(cmd: list[str], run_id: str, watts_per_core: float, log_path: Path) -> dict:
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.time()
    with GpuSampler() as gpu:
        code = subprocess.call(cmd)
    wall = time.time() - t0
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu_s = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    row = {
        "run_id": run_id,
        "finished_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "command": " ".join(cmd),
        "exit_code": code,
        "wall_hours": round(wall / 3600, 4),
        "cpu_core_hours": round(cpu_s / 3600, 4),
        "gpu_hours": round(gpu.busy_gpu_seconds / 3600, 4),
        "energy_kwh": round((cpu_s * watts_per_core + gpu.joules) / 3.6e6, 5),
        "gpu_measured": gpu.available,
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    new = not log_path.exists()
    with open(log_path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)
    return row
