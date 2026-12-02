"""Multi-coin portfolio engine running up to two strategies on one pot of capital.

Carry (price-neutral): spot long + perp short, earns funding. The model's predicted
funding APR decides which coins to carry, when to exit and when to rotate.

Trend (directional): spot long while the price is above its moving average, sized by
volatility. Out of trend = sitting in USDT.

Combined: trend has priority on capital; whatever it doesn't use runs the carry. When
the trend needs cash that the carry is using, the weakest carry positions are closed.

At every 8h bucket the engine:
  1. books funding/basis P&L of carry positions and price P&L of trend positions;
  2. applies risk (kill switch, drawdown, distance to liquidation of the perp short);
  3. trades the trend sleeve towards its target weights;
  4. closes carry positions the strategy wants out of, then fills free slots with the
     best candidates by predicted APR, rotating out of the weakest when clearly better.

The same engine drives the CLI backtest, the historical replay and the live paper loop.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from arb.config import Settings
from arb.risk import liquidation_usage
from arb.strategies import all_strategies
from arb.strategy import Action, FundingCarryStrategy

# Sourced from the strategy registry (arb.strategies) so adding a new strategy there is
# enough to make the engine, the CLI and the web app accept it.
STRATEGIES = tuple(all_strategies())


@dataclass
class Position:
    """Carry position: spot long + perp short of the same notional."""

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

    @property
    def capital(self) -> float:
        return self.notional  # multiplied by capital_per_notional by the engine

    def to_dict(self, leverage: float = 2.0) -> dict:
        return {
            "strategy": "carry",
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
class TrendPosition:
    """Trend position: unhedged spot long."""

    coin: str
    qty: float
    entry_px: float
    last_px: float
    opened_at: pd.Timestamp
    periods: int = 0
    price_pnl: float = 0.0
    costs: float = 0.0
    last_dist: float | None = None

    @property
    def value(self) -> float:
        return self.qty * self.last_px

    @property
    def pnl(self) -> float:
        return self.price_pnl - self.costs

    def to_dict(self) -> dict:
        return {
            "strategy": "trend", "coin": self.coin, "qty": self.qty, "value": self.value,
            "notional": self.value, "entry_px": self.entry_px, "last_px": self.last_px,
            "opened_at": self.opened_at.isoformat(), "periods": self.periods,
            "price_pnl": self.price_pnl, "costs": self.costs, "pnl": self.pnl,
            "last_dist": self.last_dist,
        }


@dataclass
class StepResult:
    ts: pd.Timestamp
    equity: float
    funding_pnl: float
    basis_pnl: float
    trend_pnl: float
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
    trend_positions: dict[str, TrendPosition] = field(default_factory=dict)
    halted: bool = False
    totals: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.settings.strategy not in STRATEGIES:
            raise ValueError(f"strategy must be one of {STRATEGIES}")
        self.strategy = FundingCarryStrategy(self.settings)
        self.equity = self.equity or self.settings.capital_usd
        self.peak_equity = max(self.peak_equity, self.equity)
        self.totals = {"funding_pnl": 0.0, "basis_pnl": 0.0, "trend_pnl": 0.0, "costs": 0.0}

    # ----------------------------------------------------------------------------------
    @property
    def uses_carry(self) -> bool:
        return self.settings.strategy in ("carry", "combined")

    @property
    def uses_trend(self) -> bool:
        return self.settings.strategy in ("trend", "combined")

    @property
    def carry_capital(self) -> float:
        return sum(p.notional for p in self.positions.values()) * self.settings.capital_per_notional

    @property
    def trend_value(self) -> float:
        return sum(p.value for p in self.trend_positions.values())

    @property
    def used_capital(self) -> float:
        return self.carry_capital + self.trend_value

    @property
    def free_capital(self) -> float:
        return max(self.equity - self.used_capital, 0.0)

    @property
    def max_drawdown_limit(self) -> float:
        s = self.settings
        return s.max_drawdown if s.strategy == "carry" else s.trend_max_drawdown

    def step(
        self,
        ts: pd.Timestamp,
        rows: dict[str, dict],
        preds: dict[str, float | None],
        kill_file: bool = False,
        trend: dict[str, dict] | None = None,
    ) -> StepResult:
        """rows[coin] = {'funding', 'spot', 'perp'}; preds[coin] = predicted funding per
        bucket (None = no prediction / not allowed to trade); trend[coin] = trend signal
        {'long', 'weight', 'dist', 'ready'} (None = not allowed to trade)."""
        s = self.settings
        f_pnl = b_pnl = t_pnl = costs = 0.0
        trades: list[dict] = []
        self._closed_now: set[str] = set()
        warnings: list[str] = []
        trend = trend or {}

        # 1. Book P&L ----------------------------------------------------------------------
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
        for coin, tp in self.trend_positions.items():
            r = rows.get(coin)
            if r is None:
                continue
            pp = tp.qty * (r["spot"] - tp.last_px)
            tp.price_pnl += pp
            tp.last_px = r["spot"]
            tp.periods += 1
            t_pnl += pp
        self.equity += f_pnl + b_pnl + t_pnl
        self.peak_equity = max(self.peak_equity, self.equity)

        # 2. Carry decisions per coin ------------------------------------------------------
        decisions: dict[str, dict] = {}
        for coin in rows.keys() | preds.keys():
            held = coin in self.positions
            pred = preds.get(coin)
            d_out: dict = {"held": held}
            if not self.uses_carry:
                d_out |= {"apr": None, "action": "off", "reason": "carry desactivado"}
            elif pred is None or coin not in rows:
                d_out |= {"apr": None, "action": "wait",
                          "reason": "modelo en warm-up" if coin in rows else "sin datos"}
            else:
                d = self.strategy.decide(held, pred)
                d_out |= {"apr": d.predicted_apr, "action": d.action.value, "reason": d.reason}
                if held:
                    self.positions[coin].last_apr = d.predicted_apr
            sig = trend.get(coin)
            if self.uses_trend:
                d_out["trend"] = self._trend_view(coin, sig)
            decisions[coin] = d_out

        # 3. Risk ---------------------------------------------------------------------------
        dd = self.equity / self.peak_equity - 1 if self.peak_equity > 0 else 0.0
        kill_reason = None
        if kill_file:
            kill_reason = "kill switch"
        elif dd <= -self.max_drawdown_limit:
            kill_reason = (f"drawdown {dd:.2%} superó el límite "
                           f"{-self.max_drawdown_limit:.2%}")
        if kill_reason and not self.halted:
            self.halted = True
            warnings.append(f"TRADING DETENIDO: {kill_reason}")
        if self.halted:
            why = "riesgo: " + (kill_reason or "detenido")
            for coin in [c for c in self.positions if c in rows]:
                costs += self._close(ts, coin, rows[coin], why, trades)
            for coin in [c for c in self.trend_positions if c in rows]:
                costs += self._trend_close(ts, coin, rows[coin]["spot"], why, trades)
        for coin, pos in list(self.positions.items()):
            usage = liquidation_usage(pos.entry_perp, pos.last_perp, s.perp_leverage)
            if usage >= 0.85 and coin in rows:
                warnings.append(f"{coin}: cerca de liquidación ({usage:.0%}), cerrando")
                costs += self._close(ts, coin, rows[coin], "riesgo: cerca de liquidación", trades)
            elif usage >= s.liq_buffer:
                warnings.append(f"{coin}: {usage:.0%} de la distancia a liquidación consumida")

        # 4. Trend sleeve (priority on capital) -------------------------------------------
        if self.uses_trend and not self.halted:
            costs += self._trend_rebalance(ts, rows, trend, decisions, trades)

        # 5. Carry: closes, then opens / rotations, best predicted APR first --------------
        if self.uses_carry:
            for coin, d in decisions.items():
                if coin in self.positions and d["action"] == Action.CLOSE.value:
                    costs += self._close(ts, coin, rows[coin], d["reason"], trades)

        if self.uses_carry and not self.halted:
            cands = sorted(
                (c for c, d in decisions.items()
                 if d["action"] == Action.OPEN.value and c not in self.positions),
                key=lambda c: decisions[c]["apr"], reverse=True,
            )
            for coin in cands:
                apr = decisions[coin]["apr"]
                if coin in self._closed_now:  # no same-bucket round trips
                    decisions[coin]["reason"] += " — recién cerrada"
                    continue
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

        # Costs were already charged to equity by each trade (see _charge).
        self.totals["funding_pnl"] += f_pnl
        self.totals["basis_pnl"] += b_pnl
        self.totals["trend_pnl"] += t_pnl
        self.peak_equity = max(self.peak_equity, self.equity)
        return StepResult(ts, self.equity, f_pnl, b_pnl, t_pnl, costs, trades, decisions,
                          warnings)

    # --- trend ------------------------------------------------------------------------
    def _trend_view(self, coin: str, sig: dict | None) -> dict:
        held = coin in self.trend_positions
        if sig is None:
            return {"state": "wait", "held": held, "weight": 0.0, "dist": None,
                    "reason": "sin señal (warm-up o fuera de horario de trading)"}
        if not sig.get("ready", True):
            return {"state": "wait", "held": held, "weight": 0.0, "dist": None,
                    "reason": f"warm-up: faltan datos para la media de "
                              f"{self.settings.trend_sma_days}d"}
        dist = sig.get("dist")
        if sig["long"]:
            reason = (f"precio {dist:+.1%} sobre la media {self.settings.trend_sma_days}d → "
                      f"comprado, peso objetivo {sig['weight']:.0%}")
        else:
            reason = (f"precio {dist:+.1%} vs media {self.settings.trend_sma_days}d → "
                      "fuera (en USDT)")
        if held:
            self.trend_positions[coin].last_dist = dist
        return {"state": "long" if sig["long"] else "flat", "held": held,
                "weight": sig["weight"], "dist": dist, "reason": reason}

    def _trend_rebalance(self, ts, rows, trend, decisions, trades) -> float:
        s = self.settings
        costs = 0.0
        # Sells first, so their cash can fund the buys.
        for coin in list(self.trend_positions):
            sig = trend.get(coin)
            if coin in rows and sig is not None and not sig["long"]:
                costs += self._trend_close(ts, coin, rows[coin]["spot"],
                                           decisions[coin]["trend"]["reason"], trades)
        for coin, sig in sorted(trend.items(), key=lambda kv: -(kv[1] or {}).get("weight", 0)):
            if sig is None or not sig["long"] or coin not in rows:
                continue
            px = rows[coin]["spot"]
            target = self.equity * sig["weight"]
            tp = self.trend_positions.get(coin)
            current = tp.qty * px if tp else 0.0
            gap = target - current
            if tp and abs(gap) <= s.trend_rebalance_band * target:
                continue
            if gap > 0:
                need = gap - self.free_capital
                if need > 0:
                    costs += self._free_carry_capital(ts, rows, need, coin, trades)
                gap = min(gap, self.free_capital / (1 + s.fee_spot + s.slippage))
            if abs(gap) < s.min_notional_usd:
                continue
            costs += self._trend_trade(ts, coin, px, gap, decisions[coin]["trend"]["reason"],
                                       trades)
        return costs

    def _free_carry_capital(self, ts, rows, need: float, for_coin: str, trades) -> float:
        costs = 0.0
        for pos in sorted(self.positions.values(), key=lambda p: p.last_apr or 0.0):
            if need <= 0:
                break
            if pos.coin not in rows:
                continue
            freed = pos.notional * self.settings.capital_per_notional
            costs += self._close(ts, pos.coin, rows[pos.coin],
                                 f"liberar capital para tendencia en {for_coin}", trades)
            need -= freed
        return costs

    def _trend_trade(self, ts, coin: str, px: float, usd: float, reason: str, trades) -> float:
        s = self.settings
        cost = abs(usd) * (s.fee_spot + s.slippage)
        tp = self.trend_positions.get(coin)
        if tp is None:
            tp = self.trend_positions[coin] = TrendPosition(
                coin=coin, qty=usd / px, entry_px=px, last_px=px, opened_at=ts)
            action = "open"
        else:
            new_qty = tp.qty + usd / px
            if usd > 0:  # weighted average entry price on adds
                tp.entry_px = (tp.qty * tp.entry_px + usd) / new_qty
            tp.qty = new_qty
            action = "resize"
        tp.costs += cost
        self._charge(cost)
        trades.append({
            "ts": ts.isoformat(), "strategy": "trend", "coin": coin, "action": action,
            "side": "buy" if usd > 0 else "sell", "notional": abs(usd), "spot_px": px,
            "perp_px": None, "cost": cost, "apr": None, "reason": reason, "pnl": None,
            "periods": tp.periods,
        })
        return cost

    def _trend_close(self, ts, coin: str, px: float, reason: str, trades) -> float:
        s = self.settings
        tp = self.trend_positions.pop(coin)
        cost = tp.qty * px * (s.fee_spot + s.slippage)
        tp.costs += cost
        self._charge(cost)
        trades.append({
            "ts": ts.isoformat(), "strategy": "trend", "coin": coin, "action": "close",
            "side": "sell", "notional": tp.qty * px, "spot_px": px, "perp_px": None,
            "cost": cost, "apr": None, "reason": reason, "pnl": tp.pnl,
            "price_pnl": tp.price_pnl, "funding_pnl": None, "basis_pnl": None,
            "total_costs": tp.costs, "periods": tp.periods,
            "opened_at": tp.opened_at.isoformat(), "entry_px": tp.entry_px,
        })
        return cost

    def _charge(self, cost: float) -> float:
        """Pay a trading cost now, so free capital is exact for the next decision."""
        self.equity -= cost
        self.totals["costs"] += cost
        return cost

    # --- carry ------------------------------------------------------------------------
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
        # Cash per 1 USD of notional: spot purchase + perp margin + the opening cost itself.
        per_usd = s.capital_per_notional + s.fee_spot + s.fee_perp + 2 * s.slippage
        budget = self.equity - self.trend_value  # in 'combined', trend has priority
        per_slot = budget / (s.max_positions * per_usd)
        return min(self.equity * s.max_notional_per_symbol, per_slot,
                   self.free_capital / per_usd)

    def _open(self, ts, coin: str, r: dict, apr: float, trades: list) -> float | None:
        s = self.settings
        notional = self._notional_for_new()
        if notional < s.min_notional_usd:
            return None
        cost = notional * (s.fee_spot + s.fee_perp + 2 * s.slippage)
        self.positions[coin] = Position(
            coin=coin, notional=notional, q_spot=notional / r["spot"],
            q_perp=notional / r["perp"], entry_spot=r["spot"], entry_perp=r["perp"],
            last_spot=r["spot"], last_perp=r["perp"], opened_at=ts, entry_apr=apr,
            costs=cost, last_apr=apr,
        )
        self._charge(cost)
        trades.append({
            "ts": ts.isoformat(), "strategy": "carry", "coin": coin, "action": "open",
            "notional": notional, "spot_px": r["spot"], "perp_px": r["perp"], "cost": cost,
            "apr": apr, "reason": f"APR predicho {apr:.1%}", "pnl": None, "periods": 0,
        })
        return cost

    def _close(self, ts, coin: str, r: dict, reason: str, trades: list) -> float:
        s = self.settings
        pos = self.positions.pop(coin)
        cost = (pos.q_spot * r["spot"] * (s.fee_spot + s.slippage)
                + pos.q_perp * r["perp"] * (s.fee_perp + s.slippage))
        pos.costs += cost
        self._charge(cost)
        self._closed_now.add(coin)
        trades.append({
            "ts": ts.isoformat(), "strategy": "carry", "coin": coin, "action": "close",
            "notional": pos.q_spot * r["spot"], "spot_px": r["spot"], "perp_px": r["perp"],
            "cost": cost, "apr": pos.last_apr, "reason": reason, "pnl": pos.pnl,
            "funding_pnl": pos.funding_pnl, "basis_pnl": pos.basis_pnl,
            "total_costs": pos.costs, "periods": pos.periods,
            "opened_at": pos.opened_at.isoformat(),
        })
        return cost
