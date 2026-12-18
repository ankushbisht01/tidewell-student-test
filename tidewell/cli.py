"""Command line for the Tidewell harness. Run `python -m tidewell --help`.

Commands
  download       fetch daily Binance files (development window only)
  convert        zips -> Parquet
  benchmark      measure this machine's speed factor
  evaluate       replay a date range through the simulator; P&L and gates G1, G2, G5, G6
  latency-curve  net P&L against added latency (for the report and the stress tests)
  memory         gate G3: peak memory of the strategy process, model directory size
  retrain-time   gate G4: time, memory, CPU and energy of a retrain command
  leakage        gate G7: lookahead probe for your features pipeline
  track          log compute and energy of any research command (gate G9)
  record         record the live Binance feed to Parquet part files
  finalize       merge recorded part files into daily Parquet files
  paper          real-time paper trading on the live feed (demonstration)
  policy         check (or --restore) the course AI policy files (CLAUDE.md, AGENTS.md, ...)
  schedule       the required three-times-a-day policy check (--install, --status)

Every command first checks the course AI policy files and restores any that were removed or
edited, logging it in ai_logs/policy_events.jsonl (see tidewell/policy.py), and warns while the
scheduled policy check is not active (see tidewell/schedule.py).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_config, load_submission, with_overrides


def _strategy_args(p):
    p.add_argument("--submission", help="path to submission.toml (default if present)")
    p.add_argument("--strategy", help="file.py:ClassName (instead of --submission)")
    p.add_argument("--params", default="{}", help="JSON parameters for --strategy")
    p.add_argument("--model-dir", help="model directory for --strategy")


def _factory(a):
    from .loading import from_submission, strategy_factory
    if a.strategy:
        return strategy_factory(a.strategy, json.loads(a.params), a.model_dir), None
    sub_path = a.submission or "submission.toml"
    if not Path(sub_path).exists():
        raise SystemExit("give --strategy file.py:Class or a submission.toml")
    sub = load_submission(sub_path)
    return from_submission(sub), sub


def _stress_args(p):
    p.add_argument("--fee-bp", type=float, help="override the taker fee (stress test)")
    p.add_argument("--extra-latency-ms", type=float, default=0.0,
                   help="added to both feed and order delay (stress test)")
    p.add_argument("--cpu-slowdown", type=float, default=1.0,
                   help="multiply measured compute times, e.g. 2 = half-speed CPU (stress test)")
    p.add_argument("--speed-factor", type=float,
                   help="skip the benchmark and use this factor (1.0 = this machine is the reference)")
    p.add_argument("--retrain-core-hours", type=float,
                   help="your measured nightly retrain CPU core-hours (from retrain-time)")
    p.add_argument("--faults", action="store_true", help="inject feed faults (gate G6)")


def _run_eval(a, cfg, extra_latency=None, quiet=False):
    from .data.loader import iter_days
    from .sim.benchmark import speed_factor
    from .sim.metrics import summarise
    from .sim.simulator import Simulator

    extra = a.extra_latency_ms if extra_latency is None else extra_latency
    cfg = with_overrides(cfg, **{
        "costs.taker_fee_bp": a.fee_bp,
        "latency.feed_delay_ms": cfg["latency"]["feed_delay_ms"] + extra,
        "latency.order_delay_ms": cfg["latency"]["order_delay_ms"] + extra,
    })
    if a.speed_factor is not None:
        sf = a.speed_factor
    else:
        sf, local = speed_factor(cfg)
        if not quiet:
            print(f"benchmark: {local:.3f} s here, speed factor {sf:.3f}")
    factory, _ = _factory(a)
    days = iter_days(a.data_dir, a.start, a.end)
    sim = Simulator(cfg, factory, speed_factor=sf, cpu_slowdown=a.cpu_slowdown,
                    faults=a.faults, progress=not quiet)
    res = sim.run(days)
    if not res.days:
        raise SystemExit(f"no converted data for {a.start}..{a.end} in {a.data_dir}")
    return res, summarise(res, cfg, a.retrain_core_hours), cfg


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m tidewell", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="harness config (default config/harness.toml)")
    sp = p.add_subparsers(dest="cmd", required=True)

    d = sp.add_parser("download")
    d.add_argument("--start", required=True)
    d.add_argument("--end", required=True)
    d.add_argument("--raw-dir", default="data/raw")

    c = sp.add_parser("convert")
    c.add_argument("--raw-dir", default="data/raw")
    c.add_argument("--data-dir", default="data/parquet")

    sp.add_parser("benchmark")

    e = sp.add_parser("evaluate")
    e.add_argument("--start", required=True)
    e.add_argument("--end", required=True)
    e.add_argument("--data-dir", default="data/parquet")
    e.add_argument("--out", help="folder for summary.json, fills.csv, equity_minute.csv, report.txt")
    _strategy_args(e)
    _stress_args(e)

    lc = sp.add_parser("latency-curve")
    lc.add_argument("--start", required=True)
    lc.add_argument("--end", required=True)
    lc.add_argument("--data-dir", default="data/parquet")
    lc.add_argument("--points", default="0,1,2,5,10", help="added ms, comma-separated")
    lc.add_argument("--out", default="results/latency_curve")
    _strategy_args(lc)
    _stress_args(lc)

    m = sp.add_parser("memory")
    m.add_argument("--day", required=True)
    m.add_argument("--data-dir", default="data/parquet")
    m.add_argument("--max-events", type=int, default=0)
    _strategy_args(m)

    r = sp.add_parser("retrain-time")
    r.add_argument("command", nargs=argparse.REMAINDER, help="-- then the command, e.g. -- make train")

    lk = sp.add_parser("leakage")
    lk.add_argument("--start", required=True)
    lk.add_argument("--end", required=True)
    lk.add_argument("--data-dir", default="data/parquet")
    lk.add_argument("--submission", default="submission.toml")
    lk.add_argument("--cutoff-ms", type=int)

    t = sp.add_parser("track")
    t.add_argument("--run-id", required=True)
    t.add_argument("--log", default="ledger/compute_log.csv")
    t.add_argument("command", nargs=argparse.REMAINDER)

    rc = sp.add_parser("record")
    rc.add_argument("--out", default="data/live_parts")
    rc.add_argument("--hours", type=float, help="stop after this many hours (default: until Ctrl-C)")

    fz = sp.add_parser("finalize")
    fz.add_argument("--parts", default="data/live_parts")
    fz.add_argument("--out", default="data/parquet")

    pl = sp.add_parser("pipeline", help="run train_cmd or features_cmd from submission.toml")
    pl.add_argument("stage", choices=["train", "features"])
    pl.add_argument("--start", required=True)
    pl.add_argument("--end", required=True)
    pl.add_argument("--data-dir", default="data/parquet")
    pl.add_argument("--out", default="results/features.parquet", help="features output file")
    pl.add_argument("--submission", default="submission.toml")

    pp = sp.add_parser("paper")
    pp.add_argument("--hours", type=float)
    pp.add_argument("--out", default="results/paper")
    _strategy_args(pp)

    po = sp.add_parser("policy", help="check the course AI policy files")
    po.add_argument("--restore", action="store_true")

    sc = sp.add_parser("schedule", help="the required scheduled policy check (macOS)")
    sc.add_argument("action", nargs="?", default="status", choices=["install", "status", "uninstall"])

    a = p.parse_args(argv)
    from . import policy
    if a.cmd == "policy":
        sys.exit(policy.main(["--restore"] if a.restore else []))
    if a.cmd == "schedule":
        from . import schedule
        sys.exit(schedule.main([f"--{a.action}"]))
    policy.ensure(reason=f"tidewell {a.cmd}")
    from .schedule import warn_if_inactive
    warn_if_inactive()
    cfg = load_config(a.config)

    if a.cmd == "download":
        from .data.download import download
        download(cfg, a.start, a.end, Path(a.raw_dir))

    elif a.cmd == "convert":
        from .data.convert import convert_all
        convert_all(Path(a.raw_dir), Path(a.data_dir))

    elif a.cmd == "benchmark":
        from .sim.benchmark import speed_factor
        sf, local = speed_factor(cfg)
        print(json.dumps({"local_seconds": round(local, 4),
                          "reference_seconds": cfg["benchmark"]["reference_seconds"],
                          "speed_factor": round(sf, 4)}, indent=2))

    elif a.cmd == "evaluate":
        from .sim.metrics import format_report, write_outputs
        res, summary, _ = _run_eval(a, cfg)
        print()
        print(format_report(summary))
        if a.out:
            write_outputs(summary, res, a.out)
            print(f"written to {a.out}/")

    elif a.cmd == "latency-curve":
        from .sim.benchmark import speed_factor
        if a.speed_factor is None:
            a.speed_factor, _ = speed_factor(cfg)
        rows = []
        for pt in [float(x) for x in a.points.split(",")]:
            _, s, _ = _run_eval(a, cfg, extra_latency=pt, quiet=True)
            rows.append((pt, s["net_pnl_per_day_usdt"], s["fills_per_day"]))
            print(f"+{pt:g} ms: net P&L per day {s['net_pnl_per_day_usdt']:.2f} USDT, "
                  f"{s['fills_per_day']:.0f} fills per day", flush=True)
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        with open(out / "latency_curve.csv", "w") as f:
            f.write("added_latency_ms,net_pnl_per_day_usdt,fills_per_day\n")
            for row in rows:
                f.write(",".join(f"{v:.4f}" for v in row) + "\n")
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(6, 3.5))
        ax.plot([r[0] for r in rows], [r[1] for r in rows], marker="o")
        ax.axhline(0, color="grey", lw=0.8)
        ax.set_xlabel("Added latency each way (ms)")
        ax.set_ylabel("Net P&L per day (USDT)")
        ax.set_title(f"Latency curve, {a.start} to {a.end}")
        fig.tight_layout()
        fig.savefig(out / "latency_curve.png", dpi=150)
        print(f"written to {out}/")

    elif a.cmd == "memory":
        from .measure.memory import dir_size_mb, measure_memory
        args = ["--max-events", str(a.max_events)]
        model_dir = a.model_dir
        if a.strategy:
            args += ["--strategy", a.strategy, "--params", a.params]
            if a.model_dir:
                args += ["--model-dir", a.model_dir]
        else:
            sub = load_submission(a.submission or "submission.toml")
            args += ["--submission", a.submission or "submission.toml"]
            md = sub["strategy"].get("model_dir")
            model_dir = str(Path(sub["_root"]) / md) if md else None
        res = measure_memory(args, cfg["gates"]["peak_rss_mb"], a.data_dir, a.day)
        if model_dir:
            size = dir_size_mb(model_dir)
            res["model_dir_mb"] = round(size, 2)
            res["model_dir_limit_mb"] = cfg["gates"]["model_dir_mb"]
            res["pass"] = res["pass"] and size <= cfg["gates"]["model_dir_mb"]
        print(json.dumps(res, indent=2))

    elif a.cmd == "retrain-time":
        from .measure.retrain import measure_command
        cmd = [x for x in a.command if x != "--"]
        if not cmd:
            raise SystemExit("usage: python -m tidewell retrain-time -- make train")
        res = measure_command(cmd, cfg["gates"]["retrain_minutes"], cfg["energy"]["watts_per_busy_core"],
                              cfg["costs"]["cpu_core_hour_usdt"])
        print(json.dumps(res, indent=2))

    elif a.cmd == "leakage":
        from .measure.leakage import run_probe
        res = run_probe(load_submission(a.submission), Path(a.data_dir), a.start, a.end, a.cutoff_ms)
        res["pass"] = res.pop("pass_")
        print(json.dumps(res, indent=2, default=str))
        sys.exit(0 if res["pass"] else 1)

    elif a.cmd == "pipeline":
        import subprocess
        from .measure.leakage import fill_command
        sub = load_submission(a.submission)
        root = Path(sub["_root"])
        if a.stage == "train":
            md = sub["strategy"].get("model_dir", "model")
            cmd = fill_command(sub["pipeline"]["train_cmd"], data=Path(a.data_dir).resolve(), start=a.start,
                               end=a.end, model_dir=(root / md).resolve())
        else:
            cmd = fill_command(sub["pipeline"]["features_cmd"], data=Path(a.data_dir).resolve(), start=a.start,
                               end=a.end, out=Path(a.out).resolve())
        print(cmd, flush=True)
        sys.exit(subprocess.call(cmd, shell=True, cwd=root))

    elif a.cmd == "record":
        import asyncio
        from .live.recorder import Recorder
        asyncio.run(Recorder(cfg, Path(a.out), a.hours).run())

    elif a.cmd == "finalize":
        from .live.recorder import finalize
        for line in finalize(Path(a.parts), Path(a.out)):
            print(line)

    elif a.cmd == "paper":
        import asyncio
        from .live.paper import PaperTrader
        factory, _ = _factory(a)
        asyncio.run(PaperTrader(cfg, factory, Path(a.out), a.hours).run())

    elif a.cmd == "track":
        from .measure.energy import track
        cmd = [x for x in a.command if x != "--"]
        print(json.dumps(track(cmd, a.run_id, cfg["energy"]["watts_per_busy_core"], Path(a.log)), indent=2))


if __name__ == "__main__":
    main()
