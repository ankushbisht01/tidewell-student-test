"""Baseline: never trade. Net P&L per day = minus the compute cost."""
from tidewell.strategy import Strategy


class Flat(Strategy):
    def on_event(self, ev) -> bool:
        return False
