"""Decision logic shared by the backtester and the paper/live loop.

Keeping a single implementation is what makes backtest results meaningful: the code that
gets tested is the code that trades.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from arb.config import Settings


class Action(StrEnum):
    HOLD = "hold"
    OPEN = "open"
    CLOSE = "close"


@dataclass(frozen=True)
class Decision:
    action: Action
    predicted_apr: float
    reason: str


class FundingCarryStrategy:
    def __init__(self, settings: Settings):
        self.s = settings

    def decide(self, in_position: bool, predicted_rate: float) -> Decision:
        """predicted_rate: expected mean funding per period over the holding horizon."""
        apr = predicted_rate * self.s.periods_per_year
        expected_carry = predicted_rate * self.s.min_hold_periods

        if not in_position:
            if apr < self.s.entry_apr:
                return Decision(Action.HOLD, apr, f"APR {apr:.1%} < entrada {self.s.entry_apr:.0%}")
            if expected_carry <= self.s.round_trip_cost:
                return Decision(
                    Action.HOLD, apr,
                    f"carry semanal {expected_carry:.3%} "
                    f"no cubre costos {self.s.round_trip_cost:.3%}",
                )
            return Decision(Action.OPEN, apr, f"APR {apr:.1%} ≥ entrada {self.s.entry_apr:.0%}")

        if apr < self.s.exit_apr:
            return Decision(Action.CLOSE, apr, f"APR {apr:.1%} < salida {self.s.exit_apr:.0%}")
        return Decision(Action.HOLD, apr,
                        f"APR {apr:.1%} ≥ salida {self.s.exit_apr:.0%}: sigue rindiendo")
