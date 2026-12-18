"""Tidewell Markets evaluation harness.

The live strategy gets one CPU core, so numeric libraries are pinned to a single thread
before numpy or any model library is imported.
"""
import os

for _var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
             "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

__version__ = "1.0.0"
