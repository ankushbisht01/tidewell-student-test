# Measuring your system

This guide explains how each number in the assignment is measured, how to measure it yourself, and what usually goes wrong. Grading uses exactly these tools, inside the official Docker container (section 10). If your own number and the official one disagree, the official one counts, so check in Docker before you submit.

Every `make` target prints the full `python -m tidewell ...` command it runs. That command has more options: `python -m tidewell <command> --help`.

| Section | What |
| --- | --- |
| 1 | Speed factor: why 0.5 ms means the same on every machine |
| 2 | Decision speed (G1) and how to find what is slow |
| 3 | CPU share (G2) |
| 4 | Memory (G3) |
| 5 | Retrain time (G4) |
| 6 | Risk limits (G5) and bad data (G6) |
| 7 | Lookahead (G7) |
| 8 | Profit, the confidence interval, and stress tests |
| 9 | Research compute (G9) |
| 10 | The official Docker container |
| 11 | Recording live data and paper trading |
| 12 | Common problems |

## 1. Speed factor

Your laptop and the official machine run at different speeds. To make a time limit mean the same everywhere, the kit times one fixed piece of work (some plain Python loops, many small numpy operations, one matrix product: the kind of work a strategy does) on your machine and compares it with the official machine.

```
speed factor = (time on the official machine) / (time on your machine)
reference ms = your measured ms × speed factor
```

**Example.** The fixed work takes 1.0 s on the official machine and 0.66 s on your laptop. Your laptop is faster, so the factor is 1.0 / 0.66 = 1.52. A decision that takes 0.2 ms on your laptop counts as 0.2 × 1.52 = **0.30 reference ms**.

```bash
make benchmark            # {"local_seconds": 0.66, "reference_seconds": ..., "speed_factor": ...}
make docker-benchmark     # the same inside the official container: should be close to 1.0
```

`make evaluate` runs the benchmark when it starts and applies the factor for you.

The factor is an estimate. Code that does very different work from the fixed test (large matrix products, batched neural-network code, compiled extensions) can speed up or slow down differently. Section 10 shows how to check.

## 2. Decision speed (G1)

**What is measured.** For every decision: the time of the `on_event` call that returned True, plus the time of the `decide()` call right after it, in reference ms.

**What the limit means.** The *99th percentile* (p99) must be at most 0.5 ms. Sort all your decision times from fast to slow; the p99 is the time 99% of the way along. With 10,000 decisions, it is the 9,900th. So 1% of your decisions may be slower than 0.5 ms, but no more.

**How it is timed.** The simulator reads a precise clock just before and just after each call into your code. Everything inside your call counts: Python itself, feature updates, the model, logging, and memory clean-up pauses that happen to land there.

**How to see it.** `make evaluate START=... END=...` prints:

```
  G1 decision latency  p99 0.043 ms (limit 0.5)  PASS
```

`results/latest/summary.json` also has the median and the maximum.

**How to find what is slow.** The p99 tells you whether you pass. To know *why*, measure the parts:

1. **Time the parts yourself.** Create your strategy object, feed it a few thousand real events from a Parquet file, and time `on_event` and `decide` separately with `time.perf_counter_ns()`. Then time the pieces inside `decide`: building the feature vector, calling the model, applying the trading rule.
2. **Profile a whole run** on a short period:

   ```bash
   python -m cProfile -o prof.out -m tidewell evaluate --submission submission.toml \
       --start 2026-12-01 --end 2026-12-01 --out results/prof
   python -c "import pstats; pstats.Stats('prof.out').sort_stats('cumtime').print_stats(25)"
   ```

   Look for your functions under `on_event` and `decide`. The profiler slows everything down, so read it for proportions ("the model takes 70% of the time"), not exact times.

**Things that surprise people.**

- Asking a library model to predict **one row** is slow mostly because of fixed overhead (checking and converting the input), not the maths. Compare it with the same calculation written directly in numpy, or in plain Python for small models.
- The p99 is decided by rare slow calls: the first call after loading, a calculation you repeat every few minutes, a memory clean-up pause, a line written to a log file.
- Work in `on_event` for events that do **not** ask for a decision does not count toward G1. It all counts toward G2.

## 3. CPU share (G2)

**The limit.** In every UTC clock hour of the run, the total time inside your calls (`on_event`, `decide`, `on_fill`) must be at most **360,000 reference ms**, which is 10% of 3,600,000 ms.

**How it is counted.**

- Each call's time is converted to reference ms (section 1) and added to the clock hour (UTC) in which the call starts.
- Each hour's total is divided by 3,600,000 ms, the full hour, even when data is missing for part of it.
- The report shows the highest hour. If any single hour is above 10%, G2 fails.

```
  G2 CPU budget        worst hour 4.1% at 2026-12-03 14:00 (limit 10%)  PASS
```

`results/latest/busy_by_hour.csv` lists every hour. The busiest hours are when the market is busiest, with several times the usual number of events. On the archive, the busiest hour of a day ran from 57 to 982 quote changes per second. Test on your busiest days, not average ones.

**No extra threads or processes.** The kit limits numpy and similar libraries to one thread when it starts. Every 60 simulated seconds it checks for new threads or processes; if it finds any, G2 fails with a message. Some libraries start threads by default and must be told to use one: for example `num_threads=1` (LightGBM), `torch.set_num_threads(1)` (PyTorch), or `intra_op_num_threads=1` (ONNX Runtime).

**Queue wait.** When your code takes longer than the gap between events, events wait in a queue. `Queue wait p99` in the report shows how old your information was. A strategy can pass G2 and still trade on old prices during a burst.

## 4. Memory (G3)

**What is measured.** The peak memory your strategy's process actually uses (called *RSS*), including Python, every library you import, your model and your data, while it processes one full day. The limit is 1 GB. Your model folder must be at most 100 MB.

```bash
make memory DAY=2026-12-03
#  {"events": 39218454, "rss_after_strategy_init_mb": 183.1, "peak_rss_mb": 192.0, "model_dir_mb": 0.85, "pass": true, ...}
```

`rss_after_strategy_init_mb` is the memory right after your strategy loads; `peak_rss_mb` is the highest during the day. In this example, loading took 183 MB (mostly the library and the model) and a whole day of events added only 9 MB. The kit's own share is about 40 MB. Use your busiest day: memory that grows with the number of events shows up there.

**What to watch:** lists you keep appending to and never trim, caches that grow with time, and libraries that are expensive just to import (`import torch` alone takes a few hundred MB). The official measurement is `make docker-memory`: a container with a hard 1 GB limit, where a process over the limit is killed.

## 5. Retrain time (G4)

**What is measured.** The time your `train_cmd` takes, from the raw daily Parquet files to a finished model folder, on **4 CPU cores and 6 GB of memory, with no GPU**. The limit is 45 minutes. Officially it is timed on the training days in `ledger/CP3_reproduce.md`, which must be public archive days. Choose a period as long as the one you would use every night.

```bash
make retrain-time START=2024-03-01 END=2024-03-21            # on your laptop: a rough guide only
make docker-retrain-time START=2024-03-01 END=2024-03-21     # the official setup
#  {"wall_minutes": 0.33, "peak_rss_gb": 2.63, "cpu_core_hours": 0.02, "pass": true, ...}
```

The tool reports the time, the CPU core-hours used (time × cores busy), and the peak memory. It hides any GPU, so a pipeline that quietly needs one shows up here. Going over 6 GB of memory kills the run, which fails the gate.

**Building features counts.** If your training reads raw events and computes features, that time is part of the 45 minutes. You may cache features between nights only if your `train_cmd` builds the cache itself from the raw files.

## 6. Risk limits (G5) and bad data (G6)

**G5** is enforced inside the simulator; you do not measure it separately. An order that would take your position beyond ±5 ETH, or go over 60 orders in any minute, is rejected. More than 10 rejected orders fails the gate. If your loss for the day (after fees, counting what you hold at the mid price) reaches 1,500 USDT, the simulator closes your position and ignores your decisions until the next day (UTC).

**G6** replays your data with problems added:

```bash
make faults START=... END=...
#  G6 fault tolerance   faults on, stale violations 0, crash no  PASS
```

Each day gets about 0.1% of events repeated, about 0.1% of neighbouring events swapped (within 50 ms), one broken quote (a missing or negative price), and one 30-second outage with no market events at all. Heartbeats keep arriving during the outage. A **stale violation** is a decision that makes your position bigger while your latest quote is more than 1 second old. Any crash in your code fails the gate. Real recordings have real gaps too, which is a free test.

## 7. Lookahead (G7)

**The idea.** If your feature at time *t* only uses data from before *t*, then changing the data **after** *t* cannot change it. The check does exactly that experiment.

```bash
make leakage START=2026-12-05 END=2026-12-06
```

1. Copies your raw data twice.
2. In the second copy, scrambles every price and quantity after a cut-off time *T* (noon on the last day).
3. Runs your `features_cmd` on both copies.
4. Checks that every row and feature value with a timestamp up to *T* is identical in both. Labels may look ahead by `label_horizon_ms`, so labels are compared only up to *T* minus that horizon.

```
{"pass": false, "rows_checked": 86400, "feature_columns_changed": {"imb_z": 43200},
 "label_columns_changed": {}, ...}
```

Each changed column is listed with how many rows before the cut-off changed.

**Example of a leak.** A "smoothed price" computed as the average of the 5 rows *around* each row (2 before, the row itself, 2 after) uses 2 future rows. After scrambling the future, the rows just before *T* change, and the check fails. The same feature using the 5 rows *up to and including* each row passes.

Other common leaks: `resample(...)` that labels a time bucket by its start, `fillna(method="bfill")` (fills a gap with a *later* value), z-scores using the mean of the whole day, and `merge_asof(..., direction="nearest")`.

**What the check cannot see.** It only checks what `features_cmd` produces, so make sure training and your live strategy use the same feature code. It cannot catch leaks inside `train_cmd`, such as scaling with statistics from a period that includes your test days, or tuning on your test days. Walk-forward testing (train on earlier days, test on later days) protects you there.

**Timing.** Your strategy receives each event 1 ms after its timestamp. A feature computed offline at `ts` is only available live at `ts + 1 ms +` your compute time. The example `features.py` shows how to handle this.

**Remember:** a lookahead failure on the evaluation days gives 0 for the whole assignment.

## 8. Profit, the confidence interval, and stress tests

`make evaluate` prints a report and writes these files into its `--out` folder:

| File | Contents |
| --- | --- |
| summary.json | Every number in the report, with the gate details |
| report.txt | The report as printed |
| fills.csv | Every executed order: time (ms), quantity (+ bought, − sold), price, fee |
| equity_minute.csv | Your net profit so far, every minute |
| busy_by_hour.csv | G2: share of each hour spent in your code |

**Net profit per day** = (trading profit − fees) / days covered − computing cost per day. If the data has gaps, "days covered" is the time actually covered by data, so a half-recorded day is not counted as a full day.

**The confidence interval, step by step.** Profit jumps around, and neighbouring hours are related to each other, so the kit estimates the uncertainty like this (a *block bootstrap*):

1. Cut the run into 4-hour blocks.
2. Build a fake run of the same length by picking blocks at random, with repetition allowed.
3. Compute its average profit per day.
4. Repeat 2,000 times. The middle 95% of those 2,000 averages is the 95% interval.

With only a few days the interval is wide. If it includes zero, you have not shown that you make money: it could be luck.

**Stress tests.** These show how fragile your strategy is. Try them; they are not graded.

```bash
python -m tidewell evaluate --submission submission.toml --start ... --end ... --fee-bp 0.75   # 50% higher fees
python -m tidewell evaluate ... --extra-latency-ms 5        # 5 ms more delay each way
python -m tidewell evaluate ... --cpu-slowdown 2            # your code counts as twice as slow
python -m tidewell evaluate ... --faults                    # the G6 faults
make latency-curve START=... END=...                        # profit with +0, 1, 2, 5, 10 ms of delay
```

## 9. Research compute (G9)

Run every training run or experiment that takes more than a minute through the tracking command:

```bash
python -m tidewell track --run-id R017 -- python my_solution/train.py --data data/parquet ...
```

It adds a row to `ledger/compute_log.csv` with the time taken, the CPU core-hours (measured by the operating system), the GPU-hours (NVIDIA GPUs only; a Mac shows 0) and the estimated energy. Copy the numbers into your ledger row.

**The gate.** Your totals in `ledger/compute_log.csv` must stay within **300 CPU-core-hours and 40 GPU-hours**. The file must be in your `cp3` commit: **no file means G9 fails**. Start using `track` on day 1.

**Example.** Training for 20 minutes using all 8 cores of your laptop is 8 × 20 / 60 = 2.7 core-hours. 300 core-hours is about 110 runs like that, so plan which experiments are worth running.

**Energy** in the evaluation report is an estimate: busy CPU time × 15 W per core.

## 10. The official Docker container

The official measurements run in Docker, built from the kit's `Dockerfile`, which installs the packages in your `requirements-solution.txt`:

| Target | Container | What it checks |
| --- | --- | --- |
| `docker-benchmark`, `docker-evaluate` | 1 CPU, 6 GB | Profit, G1, G2, G5. The replay itself holds a whole day of events in memory (about 3.5 GB on a busy day), so it needs more than your strategy's 1 GB |
| `docker-memory` | 1 CPU, 1 GB | G3: your strategy alone, with events streamed to it. Over 1 GB, it is killed |
| `docker-retrain-time` | 4 CPUs, 6 GB, no GPU | G4 |

```bash
make docker-build
make docker-benchmark
make docker-evaluate START=... END=...
make docker-memory DAY=...
make docker-retrain-time START=... END=...
```

**On an 8 GB Mac.** Docker Desktop gets a fixed share of memory (Settings → Resources). Set it to at least 6 GB and close other apps while the official targets run. If a run ends with exit code 137, the container ran out of memory.

Run these at least a few times before you submit. They catch missing packages, imports that only work on your laptop, hard-coded file paths, and code that does not speed up or slow down like the benchmark. Compare the G1 p99 from `make evaluate` with `make docker-evaluate` on the same days. If Docker is more than 30% slower than predicted, leave more room below 0.5 ms.

A Mac with Apple Silicon runs Docker as Linux on ARM; the official machine may be x86-64 (Intel/AMD). Pin package versions that publish files for both.

## 11. Recording live data and paper trading

**Recording live data.** The public archive ends on 30 March 2024. Recent days, the most like the evaluation days, exist only if you record them yourself: a day you did not record cannot be fetched later. Whether you need them is your decision; the archive alone is allowed.

```bash
make record HOURS=24          # or leave HOURS out to run until Ctrl-C
make finalize                 # merge the recorded parts into daily files in data/parquet
```

The recorder writes a part file every 60 seconds, reconnects when the connection drops, and logs every gap longer than 5 seconds in `gaps.csv`. `finalize` removes duplicates, sorts by time, and writes one Parquet file per day (UTC). Expect about 0.4 GB per day. The machine must stay awake: on a Mac, `caffeinate -i make record`, inside `tmux` or `screen` so it survives a closed terminal.

**Paper trading.** `make paper HOURS=1` runs your strategy on the live market in real time, without real money, and writes `results/paper/`:

| File | Contents |
| --- | --- |
| status.json | Current position, profit and decision speed, updated every 10 s |
| fills.csv | Every simulated order |
| paper.log | Events, decisions and connection messages |
| summary.json | Written when the run stops |

Your real network delay is probably 20 to 80 ms instead of the simulator's 1 ms, so paper-trading profit is a pessimistic preview for fast strategies. Use it to find crashes, slow start-up and behaviour on real gaps. Your grade comes from the replay, not from paper trading.

## 12. Common problems

| What you see | Likely cause |
| --- | --- |
| `features_cmd` runs the wrong Python | The kit replaces a leading `python` with its own. Write `python ...`, not `python3` or a full path |
| G2 fails with "extra Python threads" | A library started threads; set it to one thread when you create it (section 3) |
| G1 passes on the laptop, fails in Docker | Your code does not scale like the benchmark; measure in Docker |
| The lookahead check fails on a label column | `label_horizon_ms` in `submission.toml` is shorter than your longest label |
| Much more profit offline than in the simulator | Fees, the spread, delay or lookahead. Compare the profit per trade you expected offline with the simulator's |
| `evaluate` is slow | Your `on_event` is slow, not the kit: it replays about a million events per second with the do-nothing strategy |
| Exit code 137 in Docker | Out of memory: raise Docker Desktop's memory or reduce what you load |
| G9 fails with "no ledger/compute_log.csv" | You never used `track`, or did not commit `ledger/` |
