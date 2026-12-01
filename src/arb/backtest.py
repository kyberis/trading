"""Event-driven backtest of the spot-long / perp-short carry trade.

Timeline at each funding timestamp t:
  1. If a position was open since t-1: collect funding[t] on the perp short and mark the
     basis P&L of both legs from t-1 to t.
  2. Ask the strategy what to do using the prediction made with data up to t.
  3. Execute at prices of t, paying fees + slippage on both legs.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from arb.config import Settings
from arb.strategy import Action, FundingCarryStrategy


@dataclass
class BacktestResult:
    equity: pd.Series
    ledger: pd.DataFrame
    trades: pd.DataFrame
    stats: dict


def run_backtest(df: pd.DataFrame, predictions: pd.Series, settings: Settings) -> BacktestResult:
    strat = FundingCarryStrategy(settings)
    notional_target = settings.capital_usd * settings.max_notional_per_symbol
    per_leg_cost = lambda fee: fee + settings.slippage  # noqa: E731

    equity = settings.capital_usd
    q_spot = q_perp = 0.0
    prev_spot = prev_perp = np.nan
    rows, trades = [], []

    for i, r in enumerate(df.itertuples(index=False)):
        funding_pnl = basis_pnl = cost = 0.0
        in_pos = q_spot > 0

        if in_pos:
            funding_pnl = q_perp * r.perp * r.funding  # short receives positive funding
            basis_pnl = q_spot * (r.spot - prev_spot) - q_perp * (r.perp - prev_perp)

        pred = predictions.iloc[i]
        action = Action.HOLD
        if not np.isnan(pred):
            d = strat.decide(in_pos, float(pred))
            action = d.action
            if action is Action.OPEN:
                q_spot = notional_target / r.spot
                q_perp = notional_target / r.perp
                cost = notional_target * (per_leg_cost(settings.fee_spot)
                                          + per_leg_cost(settings.fee_perp))
                trades.append({"ts": r.ts, "action": "open", "apr": d.predicted_apr})
            elif action is Action.CLOSE:
                cost = (q_spot * r.spot * per_leg_cost(settings.fee_spot)
                        + q_perp * r.perp * per_leg_cost(settings.fee_perp))
                q_spot = q_perp = 0.0
                trades.append({"ts": r.ts, "action": "close", "apr": d.predicted_apr})

        equity += funding_pnl + basis_pnl - cost
        prev_spot, prev_perp = r.spot, r.perp
        rows.append({
            "ts": r.ts, "equity": equity, "funding_pnl": funding_pnl,
            "basis_pnl": basis_pnl, "cost": cost, "in_position": q_spot > 0,
        })

    ledger = pd.DataFrame(rows).set_index("ts")
    eq = ledger["equity"]
    return BacktestResult(eq, ledger, pd.DataFrame(trades), _stats(ledger, settings))


def _stats(ledger: pd.DataFrame, s: Settings) -> dict:
    eq = ledger["equity"]
    rets = eq.pct_change().dropna()
    years = max(len(ledger) / s.periods_per_year, 1e-9)
    total = eq.iloc[-1] / s.capital_usd - 1
    dd = (eq / eq.cummax() - 1).min()
    sharpe = (rets.mean() / rets.std() * np.sqrt(s.periods_per_year)) if rets.std() > 0 else 0.0
    return {
        "total_return": total,
        "apr_on_capital": (1 + total) ** (1 / years) - 1,
        "funding_pnl": ledger["funding_pnl"].sum(),
        "basis_pnl": ledger["basis_pnl"].sum(),
        "costs": ledger["cost"].sum(),
        "max_drawdown": dd,
        "sharpe": sharpe,
        "time_in_market": ledger["in_position"].mean(),
        "round_trips": int((ledger["cost"] > 0).sum() // 2),
        "years": years,
    }


def format_stats(stats: dict) -> str:
    pct = {"total_return", "apr_on_capital", "max_drawdown", "time_in_market"}
    usd = {"funding_pnl", "basis_pnl", "costs"}
    lines = []
    for k, v in stats.items():
        if k in pct:
            lines.append(f"{k:>16}: {v:8.2%}")
        elif k in usd:
            lines.append(f"{k:>16}: {v:10,.2f} USD")
        else:
            lines.append(f"{k:>16}: {v:8.2f}")
    return "\n".join(lines)
