# How to reproduce my submitted model (gate G8)

Fill in the five lines below before you tag `cp3`. Keep each on its own line, exactly in this form:
dates as YYYY-MM-DD, profit as a plain number (net USDT per day, for example `3.27` or `-1.40`).
Placeholders are ignored, so an unfilled file counts as missing and G8 fails.

TRAIN_START=YYYY-MM-DD
TRAIN_END=YYYY-MM-DD
VALID_START=YYYY-MM-DD
VALID_END=YYYY-MM-DD
VALID_PNL=fill-in

- TRAIN_START, TRAIN_END: the training period, as long as your nightly retrain uses (G4 is timed on it).
- VALID_START, VALID_END: later days, used only to check it.
- All four dates must be **public archive days, 2023-05-16 to 2024-03-30** (`make download`).
  Days you recorded yourself cannot be rebuilt elsewhere, so they fail G4 and G8.
- VALID_PNL: what `make evaluate START=<VALID_START> END=<VALID_END>` prints as net P&L per day,
  after `make train START=<TRAIN_START> END=<TRAIN_END>`.

Your submitted model may still be trained on your own recent recordings: this file only checks that
your pipeline rebuilds the same result on archive days (docs/SUBMISSION_CHECKLIST.md).
