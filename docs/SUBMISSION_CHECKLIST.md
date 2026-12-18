# Submission checklist (CP3, end of day 14)

**Goal.** A frozen strategy that anyone can rebuild. After this nothing changes: your strategy runs on 3 days of live data that do not exist yet.

Submit by pushing a commit tagged `cp3` to your GitHub repository:

```bash
git tag cp3
git push origin main --tags
```

Only commits **pushed** before the deadline, while your policy tracker was running, count (TASK.md section 11). To move the tag to a newer commit: `git tag -f cp3 && git push -f origin cp3`.

## Files to submit

| File | Contents |
| --- | --- |
| `submission.toml` | Points at your final strategy, model and pipeline |
| `my_solution/` | Your strategy, features and training code |
| `my_solution/model/` | The trained model your strategy loads (≤ 100 MB) |
| `requirements-solution.txt` | Every extra package with its exact version (`package==version`) |
| `ledger/CP3_reproduce.md` | The numbers used to check G8 (below) |
| `ledger/ledger.csv` | Your experiment ledger, one row per run, including failed runs (required, not graded) |
| `ledger/compute_log.csv` | Written by `python -m tidewell track`. **Missing = G9 fails** |
| `ai_logs/` | Every AI session transcript, unedited (`ai_logs/README.md`), and the tracker's `policy_checks.jsonl` |

**`ledger/CP3_reproduce.md`** ships as a template. Replace its placeholders so it contains these five lines, exactly in this form (the values here are only an example):

```
TRAIN_START=2024-03-01
TRAIN_END=2024-03-21
VALID_START=2024-03-22
VALID_END=2024-03-28
VALID_PNL=3.27
```

**All four dates must be public archive days (16 May 2023 to 30 March 2024)**, because those are identical for everyone. Days from your own recording cannot be rebuilt elsewhere, so they fail G4 and G8. Use a training period as long as the one your nightly retrain uses: G4 is timed on it. `VALID_PNL` is the net profit per day that `make train` (on the training days) followed by `make evaluate` (on the validation days) gives. The same two commands are run on a fresh copy of your repository. If the result is within 2% (or 0.25 USDT/day, whichever is larger), G8 passes. Your submitted model may still be trained on your own recent recordings; G8 checks that your pipeline rebuilds the same result on the archive days you name.

## Check before you tag

Run each of these, in Docker where shown, on the most recent days you have (your own recording if you made one, otherwise archive days). Fix anything that fails.

```bash
make docker-build
make docker-benchmark
make docker-evaluate START=... END=...           # profit, G1, G2, G5
make faults START=... END=...                    # G6
make docker-memory DAY=<your busiest day>        # G3
make docker-retrain-time START=... END=...       # G4, on your nightly training period
make leakage START=... END=...                   # G7
make paper HOURS=1                               # starts, trades and does not crash on the live feed
make policy-schedule-status                      # tracker active, checks arriving
```

Then clone your repository into a new folder and run `make docker-build`, `make train` and `make evaluate` there with the dates in `CP3_reproduce.md`. If you get your `VALID_PNL` back, G8 will pass. Saving the outputs in `ledger/CP3_selfcheck.md` is recommended.

## What happens next

| When | What |
| --- | --- |
| Day 14 | The tools build your image with the original kit, retrain on your archive days (G4, G8) and read your compute log (G9) |
| Days 15 to 17 | 3 full days of the live market are recorded: one recording, the same for every student |
| Days 18 to 20 | Your **submitted** model (not retrained) is replayed on that recording in the official container, with no internet: profit and G1, G2, G3, G5, G6, G7 |
| After that | Grades, the recording and your full results are released |
