"""Load a strategy class from a file path, e.g. strategies/imbalance.py:Imbalance."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def load_class(spec: str, base_dir: str | Path | None = None):
    path_s, _, cls_name = spec.partition(":")
    path = Path(path_s)
    if base_dir is not None and not path.is_absolute():
        path = Path(base_dir) / path
    path = path.resolve()
    if not cls_name:
        raise ValueError(f"strategy spec needs a class name: {spec!r} (use file.py:ClassName)")
    sys.path.insert(0, str(path.parent))
    mod_name = f"_strategy_{path.stem}"
    spec_obj = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec_obj)
    sys.modules[mod_name] = mod
    spec_obj.loader.exec_module(mod)
    return getattr(mod, cls_name)


def strategy_factory(spec: str, params: dict | None = None, model_dir: str | None = None,
                     base_dir: str | Path | None = None):
    cls = load_class(spec, base_dir)
    if model_dir and base_dir and not Path(model_dir).is_absolute():
        model_dir = str((Path(base_dir) / model_dir).resolve())

    def factory(ctx):
        return cls(ctx, params or {}, model_dir)

    return factory


def from_submission(sub: dict):
    s = sub["strategy"]
    spec = f"{s['path']}:{s['class']}"
    return strategy_factory(spec, s.get("params", {}), s.get("model_dir"), sub["_root"])
