"""Gate G4: time, memory and CPU of the nightly retrain, plus its energy estimate.

    python -m tidewell retrain-time -- make train

Runs the command, watches the whole process tree, and reports wall minutes, peak memory,
CPU core-hours and estimated energy. GPUs are hidden from the command (CUDA_VISIBLE_DEVICES="")
because the production retrain box has none.

The official number comes from the reference container: 4 CPU cores, 6 GB RAM:
    docker run --cpus=4 --memory=6g ... python -m tidewell retrain-time -- make train
"""
from __future__ import annotations

import os
import resource
import subprocess
import time

import psutil


def measure_command(cmd: list[str], limit_minutes: float, watts_per_core: float,
                    core_hour_usdt: float, cwd: str | None = None) -> dict:
    env = dict(os.environ, CUDA_VISIBLE_DEVICES="")
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.time()
    proc = subprocess.Popen(cmd, cwd=cwd, env=env)
    ps = psutil.Process(proc.pid)
    peak = 0
    while proc.poll() is None:
        try:
            tree = [ps] + ps.children(recursive=True)
            rss = 0
            for p in tree:
                try:
                    rss += p.memory_info().rss
                except psutil.Error:
                    pass
            peak = max(peak, rss)
        except psutil.Error:
            pass
        time.sleep(0.5)
    wall = time.time() - t0
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu_s = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    core_hours = cpu_s / 3600
    return {
        "command": " ".join(cmd),
        "exit_code": proc.returncode,
        "wall_minutes": round(wall / 60, 2),
        "peak_rss_gb": round(peak / 2**30, 2),
        "cpu_core_hours": round(core_hours, 3),
        "energy_kwh": round(cpu_s * watts_per_core / 3.6e6, 4),
        "compute_cost_usdt": round(core_hours * core_hour_usdt, 4),
        "visible_cpus": os.cpu_count(),
        "limit_minutes": limit_minutes,
        "pass": proc.returncode == 0 and wall / 60 <= limit_minutes,
        "note": "Official only inside the reference container (4 CPUs, 6 GB). "
                "Put cpu_core_hours into --retrain-core-hours when you evaluate.",
    }
