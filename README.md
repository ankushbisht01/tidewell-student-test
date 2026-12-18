# Tidewell Markets kit

Start with `docs/TASK.md` (also `docs/TASK.pdf`): what to build, the limits, and how it is graded. `docs/MEASURING.md` explains how every number is measured.

## What is where

```
README.md               start here
docs/                   read
  TASK.md, TASK.pdf             the assignment
  MEASURING.md, MEASURING.pdf   how each number is measured
  SUBMISSION_CHECKLIST.md       what to hand in, and how to check it first
my_solution/            your code and model (empty to begin with)
ledger/                 your records: ledger.csv, CP3_reproduce.md, compute_log.csv
ai_logs/                your AI session transcripts
submission.toml         tells the tools where your submission is
requirements-solution.txt   extra Python packages your solution needs
example_submission/     a complete, tiny example of the required shape
strategies/             the two baselines you must beat
--- the kit itself: do not edit ---
tidewell/               simulator, measuring tools, recorder, paper trader, policy tracker
config/harness.toml     costs, delays, risk limits and gate limits
tests/                  tests of the kit
Makefile, Dockerfile, pyproject.toml
CLAUDE.md, AGENTS.md, GEMINI.md, .github/, .cursor/   the course AI policy
```

| Path | Yours to change? | What it is |
| --- | --- | --- |
| `my_solution/` | Yes | Your strategy, features, training code and model (`my_solution/README.md`) |
| `ledger/` | Yes | `ledger.csv`: one row per experiment. `CP3_reproduce.md`: fill in before you submit. `compute_log.csv`: written by `python -m tidewell track` |
| `ai_logs/` | Yes, add files | Your AI transcripts (`ai_logs/README.md`). The tracker also writes `policy_checks.jsonl` here: do not edit it |
| `submission.toml` | Yes | Points at `example_submission/` until you change it to `my_solution/` |
| `requirements-solution.txt` | Yes | Extra packages, each with its exact version |
| `example_submission/` | Read it | Features, training and strategy for the company's simple rule, packaged the required way |
| `strategies/` | No | `flat.py` (never trades) and `imbalance.py` (the company's current rule) |
| `tidewell/`, `config/`, `tests/`, `Makefile`, `Dockerfile` | No | The kit. Grading always uses the original copy |
| `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `.github/`, `.cursor/` | No | The course AI policy, read automatically by coding assistants (`docs/TASK.md` section 11) |

## Day 1: get started (about 1 hour)

You need a Mac, Python 3.12, [uv](https://docs.astral.sh/uv/), `make`, `git`, a GitHub account, and Docker Desktop for the official measurements.

**1. Put the kit in your own public GitHub repository.** On github.com, create a new **public**, empty repository (no README), for example `tidewell`. Then, in the unzipped kit folder:

```bash
git init -b main
git add -A
git commit -m "Start from the course kit"
git remote add origin https://github.com/<your-username>/tidewell.git
git push -u origin main
```

If `git push` asks for a username and password, GitHub wants a sign-in, not your password: install the GitHub CLI (`brew install gh`), run `gh auth login` (choose GitHub.com, HTTPS, and "Login with a web browser"), then push again. The policy tracker pushes in the background with the same sign-in.

**2. Install and test the kit.**

```bash
make setup              # create .venv and install the kit
make test               # the kit's own tests: should end in "22 passed"
```

**3. Turn on the policy tracker (required).**

```bash
make policy-schedule          # once; it keeps running in the background
make policy-schedule-status   # should say it is active and registered
```

**4. Fetch some data and run the two baselines.** You fetch all data yourself (`docs/TASK.md` section 4): archive days with `make download`, recent days by recording the live feed with `make record`. Start with a few archive days:

```bash
make download START=2023-09-04 END=2023-09-10    # archive days, 0.2 to 0.3 GB of download each
ls data/parquet/quotes                           # the days you have
make first-run START=2023-09-04 END=2023-09-05   # tests, speed factor, both baselines, lookahead check
```

The results are in `results/first_run/`. Look at the profit of the two baselines: that is what you have to beat.

If you want recent days too, start recording now in a second terminal: a day you did not record cannot be fetched later (`docs/MEASURING.md` section 11).

```bash
caffeinate -i make record     # keeps the Mac awake; Ctrl-C stops it; then: make finalize
```

**5. Start recording your work.** Delete the example row in `ledger/ledger.csv`, run every long experiment through `python -m tidewell track` (`docs/MEASURING.md` section 9), and commit and push every day.

## Make targets

Run `make help` for the full list. Variables: `START`, `END`, `DAY`, `HOURS`, `DATA`, `OUT`.

| Target | What it does |
| --- | --- |
| `policy-schedule`, `policy-schedule-status` | Turn on and check the policy tracker |
| `download` | Archive days, checked and converted to Parquet |
| `record`, `finalize` | Record the live feed yourself (optional); merge into daily files |
| `first-run` | Tests, speed factor, both baselines and the lookahead check on `START..END` |
| `benchmark` | Speed factor of this machine |
| `baseline`, `flat` | The two baselines on `START..END` |
| `evaluate` | Your submission on `START..END`: profit and gates G1, G2, G5 |
| `faults` | The same with bad data added (G6) |
| `latency-curve` | Profit against added delay |
| `memory` | Peak memory on day `DAY` (G3) |
| `train`, `features` | Run your `train_cmd` / `features_cmd` |
| `retrain-time` | Time your retrain (G4) |
| `leakage` | Lookahead check on your features (G7) |
| `paper` | Run live on the real feed, without money |
| `docker-*` | The official measurements inside the container |

## Getting help

If you think the kit has a bug, or a rule is unclear, report it through the course's help channel. Do not work around it in your code.
