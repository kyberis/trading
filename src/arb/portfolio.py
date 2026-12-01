"""Multi-coin portfolio engine: the model chooses which coins to carry.

At every funding bucket the engine:
  1. books funding + basis P&L of held positions (both legs, marked at bucket prices);
  2. applies risk (kill switch, drawdown, distance to liquidation of the perp short);
  3. asks the shared `FundingCarryStrategy` what to do for every coin;
  4. closes what should be closed, then fills free slots with the best candidates by
     predicted APR, and rotates out of the weakest holding when a candidate is clearly
     better *after* round-trip costs.

The same engine drives the CLI backtest, the historical replay and the live paper loop.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from arb.config import Settings
from arb.risk import liquidation_usage
from arb.strategy import Action, FundingCarryStrategy

MIN_NOTIONAL_USD = 50.0


@dataclass
class Position:
    coin: str
    notional: float
    q_spot: float
    q_perp: float
    entry_spot: float
    entry_perp: float
    last_spot: float
    last_perp: float
    opened_at: pd.Timestamp
    entry_apr: float
    periods: int = 0
    funding_pnl: float = 0.0
    basis_pnl: float = 0.0
    costs: float = 0.0
    last_apr: float | None = None

    @property
    def pnl(self) -> float:
        return self.funding_pnl + self.basis_pnl - self.costs

    def to_dict(self, leverage: float = 2.0) -> dict:
        return {
            "coin": self.coin, "notional": self.notional, "q_spot": self.q_spot,
            "q_perp": self.q_perp, "entry_spot": self.entry_spot, "entry_perp": self.entry_perp,
            "last_spot": self.last_spot, "last_perp": self.last_perp,
            "opened_at": self.opened_at.isoformat(), "entry_apr": self.entry_apr,
            "periods": self.periods, "funding_pnl": self.funding_pnl,
            "basis_pnl": self.basis_pnl, "costs": self.costs, "pnl": self.pnl,
            "last_apr": self.last_apr,
            "liq_usage": liquidation_usage(self.entry_perp, self.last_perp, leverage),
        }


@dataclass
class StepResult:
    ts: pd.Timestamp
    equity: float
    funding_pnl: float
    basis_pnl: float
    costs: float
    trades: list[dict]
    decisions: dict[str, dict]
    warnings: list[str]


@dataclass
class PortfolioEngine:
    settings: Settings
    equity: float = 0.0
    peak_equity: float = 0.0
    positions: dict[str, Position] = field(default_factory=dict)
    halted: bool = False
    totals: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.strategy = FundingCarryStrategy(self.settings)
        self.equity = self.equity or self.settings.capital_usd
        self.peak_equity = max(self.peak_equity, self.equity)
        self.totals = {"funding_pnl": 0.0, "basis_pnl": 0.0, "costs": 0.0}

    # ----------------------------------------------------------------------------------
    @property
    def used_capital(self) -> float:
        return sum(p.notional for p in self.positions.values()) * self.settings.capital_per_notional

    @property
    def free_capital(self) -> float:
        return max(self.equity - self.used_capital, 0.0)

    def step(
        self,
        ts: pd.Timestamp,
        rows: dict[str, dict],
        preds: dict[str, float | None],
        kill_file: bool = False,
    ) -> StepResult:
        """rows[coin] = {'funding', 'spot', 'perp'} for coins with data at ts."""
        s = self.settings
        f_pnl = b_pnl = costs = 0.0
        trades: list[dict] = []
        warnings: list[str] = []

        # 1. Book P&L of held positions --------------------------------------------------
        for coin, pos in self.positions.items():
            r = rows.get(coin)
            if r is None:
                continue
            fp = pos.q_perp * r["perp"] * r["funding"]  # short receives positive funding
            bp = pos.q_spot * (r["spot"] - pos.last_spot) - pos.q_perp * (r["perp"] - pos.last_perp)
            pos.funding_pnl += fp
            pos.basis_pnl += bp
            pos.last_spot, pos.last_perp = r["spot"], r["perp"]
            pos.periods += 1
            f_pnl += fp
            b_pnl += bp
        self.equity += f_pnl + b_pnl
        self.peak_equity = max(self.peak_equity, self.equity)

        # 2. Decisions per coin ------------------------------------------------------------
        decisions: dict[str, dict] = {}
        for coin, pred in preds.items():
            held = coin in self.positions
            if pred is None or coin not in rows:
                decisions[coin] = {"apr": None, "action": "wait",
                                   "reason": "modelo en warm-up" if coin in rows else "sin datos",
                                   "held": held}
                continue
            d = self.strategy.decide(held, pred)
            decisions[coin] = {"apr": d.predicted_apr, "action": d.action.value,
                               "reason": d.reason, "held": held}
            if held:
                self.positions[coin].last_apr = d.predicted_apr

        # 3. Risk ---------------------------------------------------------------------------
        dd = self.equity / self.peak_equity - 1 if self.peak_equity > 0 else 0.0
        kill_reason = None
        if kill_file:
            kill_reason = "kill switch"
        elif dd <= -s.max_drawdown:
            kill_reason = f"drawdown {dd:.2%} superó el límite {-s.max_drawdown:.2%}"
        if kill_reason and not self.halted:
            self.halted = True
            warnings.append(f"TRADING DETENIDO: {kill_reason}")
        if self.halted:
            for coin in list(self.positions):
                if coin in rows:
                    costs += self._close(ts, coin, rows[coin], "riesgo: " + (kill_reason or
                                                                              "detenido"), trades)
        for coin, pos in list(self.positions.items()):
            usage = liquidation_usage(pos.entry_perp, pos.last_perp, s.perp_leverage)
            if usage >= 0.85 and coin in rows:
                warnings.append(f"{coin}: cerca de liquidación ({usage:.0%}), cerrando")
                costs += self._close(ts, coin, rows[coin], "riesgo: cerca de liquidación", trades)
            elif usage >= s.liq_buffer:
                warnings.append(f"{coin}: {usage:.0%} de la distancia a liquidación consumida")

        # 4. Closes the strategy asked for ------------------------------------------------
        for coin, d in decisions.items():
            if coin in self.positions and d["action"] == Action.CLOSE.value:
                costs += self._close(ts, coin, rows[coin], d["reason"], trades)

        # 5. Opens and rotations, best predicted APR first --------------------------------
        if not self.halted:
            cands = sorted(
                (c for c, d in decisions.items()
                 if d["action"] == Action.OPEN.value and c not in self.positions),
                key=lambda c: decisions[c]["apr"], reverse=True,
            )
            for coin in cands:
                apr = decisions[coin]["apr"]
                if len(self.positions) >= s.max_positions:
                    worst = self._weakest_holding(rows)
                    if worst is None or not self._worth_rotating(apr, self.positions[worst]):
                        decisions[coin]["reason"] += " — sin cupo"
                        continue
                    costs += self._close(ts, worst, rows[worst], f"rotación a {coin}", trades)
                    decisions[worst]["action"] = "rotate_out"
                cost = self._open(ts, coin, rows[coin], apr, trades)
                if cost is None:
                    decisions[coin]["reason"] += " — sin capital libre"
                else:
                    costs += cost
                    decisions[coin]["held"] = True

        self.equity -= costs
        self.totals["funding_pnl"] += f_pnl
        self.totals["basis_pnl"] += b_pnl
        self.totals["costs"] += costs
        self.peak_equity = max(self.peak_equity, self.equity)
        return StepResult(ts, self.equity, f_pnl, b_pnl, costs, trades, decisions, warnings)

    # ----------------------------------------------------------------------------------
    def _weakest_holding(self, rows: dict) -> str | None:
        held = [p for c, p in self.positions.items() if c in rows and p.last_apr is not None]
        return min(held, key=lambda p: p.last_apr).coin if held else None

    def _worth_rotating(self, cand_apr: float, worst: Position) -> bool:
        s = self.settings
        gap = cand_apr - (worst.last_apr or 0.0)
        extra_carry = gap / s.periods_per_year * s.min_hold_periods
        return gap >= s.switch_margin_apr and extra_carry > s.round_trip_cost

    def _notional_for_new(self) -> float:
        s = self.settings
        per_slot = self.equity / (s.max_positions * s.capital_per_notional)
        return min(self.equity * s.max_notional_per_symbol, per_slot,
                   self.free_capital / s.capital_per_notional)

    def _open(self, ts, coin: str, r: dict, apr: float, trades: list) -> float | None:
        s = self.settings
        notional = self._notional_for_new()
        if notional < MIN_NOTIONAL_USD:
            return None
        cost = notional * (s.fee_spot + s.fee_perp + 2 * s.slippage)
        self.positions[coin] = Position(
            coin=coin, notional=notional, q_spot=notional / r["spot"],
            q_perp=notional / r["perp"], entry_spot=r["spot"], entry_perp=r["perp"],
            last_spot=r["spot"], last_perp=r["perp"], opened_at=ts, entry_apr=apr,
            costs=cost, last_apr=apr,
        )
        trades.append({
            "ts": ts.isoformat(), "coin": coin, "action": "open", "notional": notional,
            "spot_px": r["spot"], "perp_px": r["perp"], "cost": cost, "apr": apr,
            "reason": f"APR predicho {apr:.1%}", "pnl": None, "periods": 0,
        })
        return cost

    def _close(self, ts, coin: str, r: dict, reason: str, trades: list) -> float:
        s = self.settings
        pos = self.positions.pop(coin)
        cost = (pos.q_spot * r["spot"] * (s.fee_spot + s.slippage)
                + pos.q_perp * r["perp"] * (s.fee_perp + s.slippage))
        pos.costs += cost
        trades.append({
            "ts": ts.isoformat(), "coin": coin, "action": "close",
            "notional": pos.q_spot * r["spot"], "spot_px": r["spot"], "perp_px": r["perp"],
            "cost": cost, "apr": pos.last_apr, "reason": reason, "pnl": pos.pnl,
            "funding_pnl": pos.funding_pnl, "basis_pnl": pos.basis_pnl,
            "total_costs": pos.costs, "periods": pos.periods,
            "opened_at": pos.opened_at.isoformat(),
        })
        return cost
