"""Example strategy: the imbalance baseline with the threshold chosen by train.py."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from strategies.imbalance import Imbalance  # noqa: E402


class ExampleStrategy(Imbalance):
    def __init__(self, ctx, params=None, model_dir=None):
        params = dict(params or {})
        if model_dir and (Path(model_dir) / "params.json").exists():
            params["threshold"] = json.loads((Path(model_dir) / "params.json").read_text())["threshold"]
        super().__init__(ctx, params, model_dir)
