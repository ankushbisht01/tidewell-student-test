# Your solution goes here

Put your own code and model in this folder:

| File or folder | What it does |
| --- | --- |
| `strategy.py` | Your `Strategy` class: `on_event`, `decide`, `on_fill` (docs/TASK.md section 5) |
| `features.py` | Builds features and labels from raw daily files: what `features_cmd` runs |
| `train.py` | Trains the model from raw daily files: what `train_cmd` runs |
| `model/` | Everything your strategy loads (at most 100 MB) |

`example_submission/` shows the required shape with the company's simple rule. Read it, then write
your own here. When your files exist, point `submission.toml` at this folder:

```toml
[strategy]
path = "my_solution/strategy.py"
class = "MyStrategy"
model_dir = "my_solution/model"

[pipeline]
features_cmd = "python my_solution/features.py --data {data} --start {start} --end {end} --out {out}"
train_cmd = "python my_solution/train.py --data {data} --start {start} --end {end} --model-dir {model_dir}"
label_horizon_ms = 60000
```

Extra Python packages go in `requirements-solution.txt` at the top of the repository, each with
its exact version (`lightgbm==4.5.0`).
