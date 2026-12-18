"""Load the harness configuration (config/harness.toml) and the student's submission.toml."""
from __future__ import annotations

import copy
import tomllib
from pathlib import Path

KIT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = KIT_ROOT / "config" / "harness.toml"


def load_config(path: str | Path | None = None) -> dict:
    with open(path or DEFAULT_CONFIG, "rb") as f:
        return tomllib.load(f)


def with_overrides(cfg: dict, **overrides) -> dict:
    """Return a copy of cfg with dotted-key overrides, e.g. {"costs.taker_fee_bp": 2.55}."""
    out = copy.deepcopy(cfg)
    for dotted, value in overrides.items():
        if value is None:
            continue
        section, key = dotted.split(".", 1)
        out.setdefault(section, {})[key] = value
    return out


def load_submission(path: str | Path = "submission.toml") -> dict:
    path = Path(path)
    with open(path, "rb") as f:
        sub = tomllib.load(f)
    sub["_root"] = path.resolve().parent
    return sub
