import numpy as np
import pandas as pd
import pytest

from arb.backtest import run_backtest
from arb.config import Settings
from arb.features import build_features, build_target
from arb.model import walk_forward
from arb.risk import assess, liquidation_usage
from arb.strategy import Action, FundingCarryStrategy
from arb.synthetic import make_market


@pytest.fixture
def settings(tmp_path):
    return Settings(kill_switch_file=tmp_path / "KILL", db_path=tmp_path / "x.duckdb")


def flat_market(n=100, funding=0.0003, px=100.0):
    return pd.DataFrame({
        "ts": pd.date_range("2024-01-01", periods=n, freq="8h"),
        "funding": funding, "spot": px, "perp": px,
    })


# --- strategy ---------------------------------------------------------------------
def test_strategy_hysteresis(settings):
    s = FundingCarryStrategy(settings)
    per_year = settings.periods_per_year
    assert s.decide(False, 0.30 / per_year).action is Action.OPEN
    assert s.decide(False, 0.10 / per_year).action is Action.HOLD  # below entry
    assert s.decide(True, 0.10 / per_year).action is Action.HOLD  # above exit: keep
    assert s.decide(True, 0.01 / per_year).action is Action.CLOSE


def test_strategy_refuses_when_costs_exceed_carry():
    s = Settings(fee_spot=0.01, fee_perp=0.01)
    assert FundingCarryStrategy(s).decide(False, 0.0005).action is Action.HOLD


# --- backtest ---------------------------------------------------------------------
def test_backtest_flat_prices_earns_exact_funding(settings):
    df = flat_market(n=10, funding=0.0003)
    preds = pd.Series(0.0003, index=df.index)
    res = run_backtest(df, preds, settings)
    notional = settings.capital_usd * settings.max_notional_per_symbol
    # Opens at t=0, collects funding on t=1..9.
    assert res.stats["funding_pnl"] == pytest.approx(notional * 0.0003 * 9)
    assert res.stats["basis_pnl"] == pytest.approx(0.0)
    entry_cost = notional * (settings.fee_spot + settings.fee_perp + 2 * settings.slippage)
    assert res.stats["costs"] == pytest.approx(entry_cost)


def test_backtest_is_delta_neutral(settings):
    df = flat_market(n=5, funding=0.0)
    df["spot"] = df["perp"] = [100, 150, 80, 120, 100]  # big moves, zero basis
    preds = pd.Series(0.001, index=df.index)
    res = run_backtest(df, preds, settings)
    assert res.stats["basis_pnl"] == pytest.approx(0.0, abs=1e-9)


# --- features / leakage -------------------------------------------------------------
def test_target_is_strictly_future():
    df = flat_market(n=20)
    df["funding"] = np.arange(20, dtype=float)
    y = build_target(df, horizon=3)
    assert y.iloc[0] == pytest.approx((1 + 2 + 3) / 3)  # rows 1..3, not row 0


def test_features_do_not_peek():
    df = make_market(n=200)
    full = build_features(df)
    truncated = build_features(df.iloc[:150])
    pd.testing.assert_frame_equal(full.iloc[:150], truncated)


def test_walk_forward_produces_oos_predictions():
    df = make_market(n=1500)
    wf = walk_forward(df, horizon=6, min_train=500, retrain_every=90)
    assert wf.predictions.iloc[:500].isna().all()
    assert wf.predictions.iloc[600:].notna().mean() > 0.9


# --- risk -----------------------------------------------------------------------------
def test_liquidation_usage():
    assert liquidation_usage(100, 90, 2) == 0  # price down is good for a short
    assert liquidation_usage(100, 149.5, 2) == pytest.approx(1.0)


def test_kill_switch_and_drawdown(settings):
    assert assess(settings, 9000, 10000, {}).kill  # -10% dd > 5% limit
    settings.kill_switch_file.touch()
    assert assess(settings, 10000, 10000, {}).kill
