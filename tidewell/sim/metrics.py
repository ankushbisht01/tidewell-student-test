"""Turn a SimResult into the numbers the assignment scores: P&L, risk, uncertainty, gates."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

HOUR_MS = 3_600_000


def equity_curve(res, grid_t: np.ndarray) -> np.ndarray:
    """Mark-to-mid equity (cash + position x mid) at each time in grid_t (must be on res.grid_t)."""
    if not res.fills:
        return np.zeros(len(grid_t))
    f = np.array(res.fills, dtype=float)
    order = np.argsort(f[:, 0], kind="stable")
    f = f[order]
    x, qty, price, fee = f[:, 0], f[:, 1], f[:, 2], f[:, 3]
    pos_c = np.cumsum(qty)
    cash_c = np.cumsum(-(qty * price) - fee)
    idx = np.searchsorted(x, grid_t, side="right") - 1
    pos = np.where(idx >= 0, pos_c[np.clip(idx, 0, None)], 0.0)
    cash = np.where(idx >= 0, cash_c[np.clip(idx, 0, None)], 0.0)
    mid = np.interp(grid_t, res.grid_t, res.grid_mid)
    return cash + pos * mid


def block_bootstrap_ci(hourly: np.ndarray, block: int = 4, n_boot: int = 2000, seed: int = 0):
    """95% CI of mean daily P&L (= 24 x mean hourly) by a moving-block bootstrap over hours."""
    n = len(hourly)
    if n < 2 * block:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    n_blocks = math.ceil(n / block)
    starts = rng.integers(0, n - block + 1, size=(n_boot, n_blocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(n_boot, -1)[:, :n]
    means = hourly[idx].mean(axis=1) * 24
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def summarise(res, cfg: dict, retrain_core_hours: float | None = None) -> dict:
    g = cfg["gates"]
    costs = cfg["costs"]
    grid_t = res.grid_t
    eq = equity_curve(res, grid_t)
    # days of market data actually covered (live recordings start and end part-way through a day)
    n_days = res.covered_ms / 86_400_000 if res.covered_ms > 0 else max(len(res.days), 1)

    hour_mask = (grid_t % HOUR_MS) == 0
    eq_h = eq[hour_mask]
    hourly = np.diff(eq_h)
    day_mask = (grid_t % 86_400_000) == 0
    daily = np.diff(eq[day_mask])

    fills = np.array(res.fills, dtype=float) if res.fills else np.zeros((0, 4))
    notional = float(np.sum(np.abs(fills[:, 1]) * fills[:, 2])) if len(fills) else 0.0
    fees = float(fills[:, 3].sum()) if len(fills) else 0.0
    trading_pnl = float(eq[-1] - eq[0])

    rch = costs["retrain_core_hours"] if retrain_core_hours is None else retrain_core_hours
    compute_cost_day = costs["cpu_core_hour_usdt"] * (24 * costs["live_cores"] + rch)
    net_per_day = trading_pnl / n_days - compute_cost_day

    peak = np.maximum.accumulate(eq)
    max_dd = float(np.max(peak - eq)) if len(eq) else 0.0
    sharpe = float(hourly.mean() / hourly.std() * math.sqrt(24 * 365)) if hourly.std() > 0 else 0.0
    ci_lo, ci_hi = block_bootstrap_ci(hourly)

    dec = np.frombuffer(res.decision_ms, dtype=float) if len(res.decision_ms) else np.zeros(0)
    lag = np.frombuffer(res.lag_ms, dtype=float) if len(res.lag_ms) else np.zeros(0)
    busy_share = {int(h): v / HOUR_MS for h, v in res.busy_ms_by_hour.items()}
    worst_hour, worst_share = (max(busy_share.items(), key=lambda kv: kv[1])
                               if busy_share else (None, 0.0))
    busy_total_ms = float(sum(res.busy_ms_by_hour.values()))

    p99 = float(np.percentile(dec, 99)) if len(dec) else 0.0
    n_rej = int(sum(res.rejects.values()))
    gates = {
        "G1_decision_latency": {
            "p50_ms": float(np.percentile(dec, 50)) if len(dec) else 0.0,
            "p99_ms": p99, "max_ms": float(dec.max()) if len(dec) else 0.0,
            "limit_ms": g["decision_p99_ms"], "pass": p99 <= g["decision_p99_ms"]},
        "G2_cpu_budget": {
            "worst_hour_busy_share": worst_share,
            "worst_hour_utc": (None if worst_hour is None else
                               np.datetime_as_string(np.datetime64(worst_hour * HOUR_MS, "ms"), unit="h")),
            "mean_busy_share": busy_total_ms / (n_days * 86_400_000),
            "limit": g["cpu_busy_share_max"],
            "thread_violation": res.thread_violation,
            "pass": worst_share <= g["cpu_busy_share_max"] and res.thread_violation is None},
        "G5_risk_limits": {"rejected_orders": res.rejects, "limit": cfg["risk"]["max_rejected_orders"],
                           "loss_limit_halts": len(res.halts),
                           "pass": n_rej - res.rejects.get("stale_data", 0) <= cfg["risk"]["max_rejected_orders"]},
        "G6_fault_tolerance": {"crash": res.crash, "stale_data_violations": res.stale_violations,
                               "faults_injected": bool(res.fault_info),
                               "pass": res.crash is None and res.stale_violations == 0},
        "G3_G4_G7_G8": "measured by separate tools: `memory`, `retrain-time`, `leakage`, re-run",
    }

    return {
        "days": res.days,
        "days_covered": round(n_days, 3),
        "net_pnl_per_day_usdt": net_per_day,
        "trading_pnl_usdt": trading_pnl,
        "trading_pnl_per_day_usdt": trading_pnl / n_days,
        "compute_cost_per_day_usdt": compute_cost_day,
        "fees_usdt": fees,
        "daily_trading_pnl_usdt": [float(v) for v in daily],
        "ci95_net_pnl_per_day_usdt": [ci_lo - compute_cost_day, ci_hi - compute_cost_day],
        "sharpe_hourly_annualised": sharpe,
        "max_drawdown_usdt": max_dd,
        "fills": len(res.fills),
        "fills_per_day": len(res.fills) / n_days,
        "traded_eth": float(np.abs(fills[:, 1]).sum()) if len(fills) else 0.0,
        "traded_notional_usdt": notional,
        "net_edge_bp_per_traded_notional": (trading_pnl / notional * 1e4) if notional else 0.0,
        "decisions": res.n_decisions,
        "events": res.n_events,
        "queue_wait_ms": {"p50": float(np.percentile(lag, 50)) if len(lag) else 0.0,
                          "p99": float(np.percentile(lag, 99)) if len(lag) else 0.0,
                          "max": float(lag.max()) if len(lag) else 0.0},
        "energy_live_kwh_per_day": busy_total_ms / 1000 / n_days * cfg["energy"]["watts_per_busy_core"] / 3.6e6,
        "speed_factor": res.speed_factor,
        "cpu_slowdown": res.cpu_slowdown,
        "simulation_wall_seconds": res.wall_seconds,
        "fault_info": res.fault_info,
        "gates": gates,
        "all_measured_gates_pass": all(v["pass"] for k, v in gates.items() if isinstance(v, dict)),
    }


def write_outputs(summary: dict, res, out_dir: str | Path) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    with open(out / "fills.csv", "w") as f:
        f.write("exchange_time_ms,qty,price,fee\n")
        for x, q, p, fe in res.fills:
            f.write(f"{x:.3f},{q},{p:.4f},{fe:.6f}\n")
    eq = equity_curve(res, res.grid_t)
    with open(out / "equity_minute.csv", "w") as f:
        f.write("time_ms,mid,equity_usdt\n")
        for t, m, e in zip(res.grid_t, res.grid_mid, eq):
            f.write(f"{int(t)},{m:.4f},{e:.4f}\n")
    with open(out / "busy_by_hour.csv", "w") as f:
        f.write("hour_start_ms,busy_share\n")
        for h in sorted(res.busy_ms_by_hour):
            f.write(f"{h * HOUR_MS},{res.busy_ms_by_hour[h] / HOUR_MS:.6f}\n")
    (out / "report.txt").write_text(format_report(summary))


def _rejects(r: dict) -> str:
    n = sum(v for k, v in r.items() if k != "stale_data")
    return f"{n}" + (f" ({', '.join(f'{k} {v}' for k, v in sorted(r.items()))})" if r else "")


def format_report(s: dict) -> str:
    g = s["gates"]
    lines = [
        f"Days: {', '.join(s['days'])}",
        "",
        f"Net P&L per day        {s['net_pnl_per_day_usdt']:>12.2f} USDT   "
        f"(95% CI {s['ci95_net_pnl_per_day_usdt'][0]:.2f} to {s['ci95_net_pnl_per_day_usdt'][1]:.2f})",
        f"Trading P&L per day    {s['trading_pnl_per_day_usdt']:>12.2f} USDT",
        f"Fees (total)           {s['fees_usdt']:>12.2f} USDT",
        f"Compute cost per day   {s['compute_cost_per_day_usdt']:>12.2f} USDT",
        f"Sharpe (hourly, ann.)  {s['sharpe_hourly_annualised']:>12.2f}",
        f"Max drawdown           {s['max_drawdown_usdt']:>12.2f} USDT",
        f"Fills per day          {s['fills_per_day']:>12.1f}",
        f"Net edge               {s['net_edge_bp_per_traded_notional']:>12.2f} bp of traded notional",
        f"Decisions              {s['decisions']:>12,}",
        f"Queue wait p99         {s['queue_wait_ms']['p99']:>12.3f} ms",
        f"Energy (live)          {s['energy_live_kwh_per_day']:>12.5f} kWh per day",
        "",
        "Gates measured in this run:",
        f"  G1 decision latency  p99 {g['G1_decision_latency']['p99_ms']:.3f} ms "
        f"(limit {g['G1_decision_latency']['limit_ms']})  {'PASS' if g['G1_decision_latency']['pass'] else 'FAIL'}",
        f"  G2 CPU budget        worst hour {g['G2_cpu_budget']['worst_hour_busy_share']:.1%} "
        f"at {g['G2_cpu_budget']['worst_hour_utc']} (limit {g['G2_cpu_budget']['limit']:.0%})"
        f"{'; ' + g['G2_cpu_budget']['thread_violation'] if g['G2_cpu_budget']['thread_violation'] else ''}  "
        f"{'PASS' if g['G2_cpu_budget']['pass'] else 'FAIL'}",
        f"  G5 risk limits       rejected {_rejects(g['G5_risk_limits']['rejected_orders'])}, "
        f"halts {g['G5_risk_limits']['loss_limit_halts']}  {'PASS' if g['G5_risk_limits']['pass'] else 'FAIL'}",
        f"  G6 fault tolerance   faults {'on' if g['G6_fault_tolerance']['faults_injected'] else 'OFF'}, "
        f"stale violations {g['G6_fault_tolerance']['stale_data_violations']}, "
        f"crash {'yes' if g['G6_fault_tolerance']['crash'] else 'no'}  "
        f"{'PASS' if g['G6_fault_tolerance']['pass'] else 'FAIL'}",
        "  G3, G4, G7, G8: run the `memory`, `retrain-time` and `leakage` tools; G8 is a re-run.",
        "",
        f"(speed factor {s['speed_factor']:.3f}, CPU slowdown x{s['cpu_slowdown']}, "
        f"simulated in {s['simulation_wall_seconds']:.0f} s)",
    ]
    if g["G6_fault_tolerance"]["crash"]:
        lines += ["", "CRASH:", g["G6_fault_tolerance"]["crash"]]
    return "\n".join(lines) + "\n"
