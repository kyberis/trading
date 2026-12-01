import numpy as np
import pandas as pd
import pytest

from arb.config import Settings
from arb.model import walk_forward
from arb.portfolio import PortfolioEngine
from arb.predictor import OnlinePredictor
from arb.sim import Simulation
from arb.storage import bucket_funding
from arb.synthetic import make_market, make_markets

TS = pd.Timestamp("2025-01-01")


@pytest.fixture
def s(tmp_path):
    return Settings(kill_switch_file=tmp_path / "KILL", db_path=tmp_path / "x.duckdb",
                    coins=["BTC", "ETH", "SOL"], max_positions=2)


def rows(funding=0.0003, px=100.0, coins=("BTC", "ETH", "SOL")):
    return {c: {"funding": funding, "spot": px, "perp": px} for c in coins}


def rate(s, apr):
    return apr / s.periods_per_year


# --- selection ------------------------------------------------------------------------
def test_picks_highest_predicted_apr_up_to_max_positions(s):
    eng = PortfolioEngine(s)
    preds = {"BTC": rate(s, 0.28), "ETH": rate(s, 0.40), "SOL": rate(s, 0.30)}
    res = eng.step(TS, rows(), preds)
    assert sorted(eng.positions) == ["ETH", "SOL"]
    assert [t["coin"] for t in res.trades] == ["ETH", "SOL"]  # best first
    assert "sin cupo" in res.decisions["BTC"]["reason"]


def test_respects_capital_spot_plus_perp_margin(s):
    eng = PortfolioEngine(s)
    preds = {c: rate(s, 0.5) for c in s.coins}
    eng.step(TS, rows(), preds)
    assert eng.used_capital <= s.capital_usd + 1e-6


def test_rotates_only_when_clearly_better(s):
    eng = PortfolioEngine(s)
    eng.step(TS, rows(), {"BTC": rate(s, 0.30), "ETH": rate(s, 0.25), "SOL": None})
    assert sorted(eng.positions) == ["BTC", "ETH"]
    # SOL slightly better than ETH: not worth the round trip.
    eng.step(TS + pd.Timedelta("8h"), rows(),
             {"BTC": rate(s, 0.30), "ETH": rate(s, 0.25), "SOL": rate(s, 0.30)})
    assert "SOL" not in eng.positions
    # SOL far better: rotate out of the weakest (ETH).
    res = eng.step(TS + pd.Timedelta("16h"), rows(),
                   {"BTC": rate(s, 0.30), "ETH": rate(s, 0.25), "SOL": rate(s, 0.80)})
    assert sorted(eng.positions) == ["BTC", "SOL"]
    assert [(t["action"], t["coin"]) for t in res.trades] == [("close", "ETH"), ("open", "SOL")]


def test_funding_accrues_and_closed_trade_pnl_adds_up(s):
    eng = PortfolioEngine(s)
    eng.step(TS, rows(), {"BTC": rate(s, 0.30), "ETH": None, "SOL": None})
    notional = eng.positions["BTC"].notional
    for k in range(1, 4):
        eng.step(TS + k * pd.Timedelta("8h"), rows(), {"BTC": rate(s, 0.30), "ETH": None,
                                                       "SOL": None})
    assert eng.totals["funding_pnl"] == pytest.approx(notional * 0.0003 * 3)
    res = eng.step(TS + 4 * pd.Timedelta("8h"), rows(), {"BTC": rate(s, 0.0), "ETH": None,
                                                          "SOL": None})
    close = res.trades[0]
    assert close["action"] == "close"
    assert eng.equity == pytest.approx(s.capital_usd + close["pnl"])


def test_drawdown_kill_closes_everything(s):
    eng = PortfolioEngine(s)
    eng.step(TS, rows(), {c: rate(s, 0.5) for c in s.coins})
    crash = {c: {"funding": 0.0, "spot": 50.0, "perp": 100.0} for c in s.coins}  # basis blowout
    eng.step(TS + pd.Timedelta("8h"), crash, {c: rate(s, 0.5) for c in s.coins})
    assert eng.halted and not eng.positions


def test_delta_neutral_across_coins(s):
    eng = PortfolioEngine(s)
    eng.step(TS, rows(funding=0.0), {c: rate(s, 0.5) for c in s.coins})
    for k, px in enumerate([150, 80, 120], start=1):
        eng.step(TS + k * pd.Timedelta("8h"), rows(funding=0.0, px=px),
                 {c: rate(s, 0.5) for c in s.coins})
    assert eng.totals["basis_pnl"] == pytest.approx(0.0, abs=1e-9)


# --- data -----------------------------------------------------------------------------
def test_bucket_funding_sums_hourly_into_8h_and_drops_partial():
    ts = pd.date_range("2025-01-01 01:00", periods=20, freq="h")  # 01:00 .. 20:00
    df = pd.DataFrame({"ts": ts, "rate": 0.00001})
    b = bucket_funding(df, 8)
    assert list(b["ts"]) == [pd.Timestamp("2025-01-01 08:00"), pd.Timestamp("2025-01-01 16:00")]
    assert b["funding"].tolist() == pytest.approx([0.00008, 0.00008])


def test_bucket_funding_keeps_native_8h_payments():
    ts = pd.date_range("2025-01-01 00:00", periods=4, freq="8h")
    b = bucket_funding(pd.DataFrame({"ts": ts, "rate": [1.0, 2.0, 3.0, 4.0]}), 8)
    assert list(b["ts"]) == list(ts) and b["funding"].tolist() == [1.0, 2.0, 3.0, 4.0]


# --- predictor ------------------------------------------------------------------------
def test_online_predictor_matches_walk_forward():
    df = make_market(n=900)
    wf = walk_forward(df, horizon=6, min_train=500, retrain_every=90)
    op = OnlinePredictor("ml", horizon=6, min_train=500, retrain_every=90)
    for i in (520, 650, 899):
        assert op.predict_at(df, i) == pytest.approx(wf.predictions.iloc[i])


def test_online_predictor_ignores_future_rows():
    df = make_market(n=800)
    a = OnlinePredictor("ml", horizon=6, min_train=500, retrain_every=90).predict_at(df, 700)
    b = OnlinePredictor("ml", horizon=6, min_train=500, retrain_every=90).predict_at(
        df.iloc[:701], 700)
    assert a == pytest.approx(b)


def test_simulation_end_to_end_synthetic(s):
    data = make_markets(s.coins, n=400)
    sim = Simulation(s, data, model="naive")
    sim.run_all()
    st = sim.stats()
    assert len(sim.equity_rows) == 400
    assert st["trades_closed"] > 0
    assert np.isfinite(st["equity"])
    # Equity reconciles with the P&L components.
    assert st["equity"] == pytest.approx(
        s.capital_usd + st["funding_pnl"] + st["basis_pnl"] - st["costs"])


def test_simulation_start_date_blocks_trading_before(s):
    data = make_markets(s.coins, n=300)
    start = data["BTC"]["ts"].iloc[200]
    sim = Simulation(s, data, model="naive", start=start)
    sim.run_all()
    assert all(pd.Timestamp(t["ts"]) >= start for t in sim.trades)


def test_small_capital_still_trades(tmp_path):
    s = Settings(kill_switch_file=tmp_path / "KILL", coins=["BTC", "ETH", "SOL"],
                 capital_usd=100.0, max_positions=2)
    eng = PortfolioEngine(s)
    eng.step(TS, rows(), {c: rate(s, 0.5) for c in s.coins})
    assert len(eng.positions) == 2
    assert all(p.notional == pytest.approx(100 / 3, rel=0.01) for p in eng.positions.values())
    assert eng.used_capital <= eng.equity
    assert eng.free_capital < 1.0  # fully deployed


# --- trend / combined -----------------------------------------------------------------
def tsig(long=True, weight=1 / 3, dist=0.05):
    return {"ready": True, "long": long, "weight": weight if long else 0.0, "dist": dist}


def test_trend_signals_are_causal(s):
    from arb.trend import trend_signals

    df = make_markets(["BTC"], n=600)["BTC"]
    full = trend_signals(df, s, 3)
    cut = trend_signals(df.iloc[:400], s, 3)
    pd.testing.assert_frame_equal(full.iloc[:400], cut)
    assert not full["ready"].iloc[: s.trend_sma_days * 3 - 1].any()


def test_trend_buys_on_signal_and_sells_when_it_flips(tmp_path):
    s = Settings(kill_switch_file=tmp_path / "K", coins=["BTC"], strategy="trend")
    eng = PortfolioEngine(s)
    r0 = rows(px=100.0, coins=("BTC",))
    res = eng.step(TS, r0, {"BTC": None}, trend={"BTC": tsig(weight=0.5)})
    assert eng.trend_positions["BTC"].value == pytest.approx(5000)
    assert res.trades[0]["strategy"] == "trend" and res.trades[0]["action"] == "open"
    # Price +10%: P&L is directional (no hedge).
    eng.step(TS + pd.Timedelta("8h"), rows(px=110.0, coins=("BTC",)), {"BTC": None},
             trend={"BTC": tsig(weight=0.5)})
    assert eng.totals["trend_pnl"] == pytest.approx(500)
    res = eng.step(TS + pd.Timedelta("16h"), rows(px=110.0, coins=("BTC",)), {"BTC": None},
                   trend={"BTC": tsig(long=False)})
    assert not eng.trend_positions
    close = res.trades[0]
    assert close["action"] == "close"
    assert eng.equity == pytest.approx(s.capital_usd + close["pnl"])


def test_trend_rebalances_only_outside_band(tmp_path):
    s = Settings(kill_switch_file=tmp_path / "K", coins=["BTC"], strategy="trend")
    eng = PortfolioEngine(s)
    eng.step(TS, rows(coins=("BTC",)), {"BTC": None}, trend={"BTC": tsig(weight=0.5)})
    res = eng.step(TS + pd.Timedelta("8h"), rows(coins=("BTC",)), {"BTC": None},
                   trend={"BTC": tsig(weight=0.55)})  # 10% drift: inside the 25% band
    assert res.trades == []
    res = eng.step(TS + pd.Timedelta("16h"), rows(coins=("BTC",)), {"BTC": None},
                   trend={"BTC": tsig(weight=0.8)})
    assert res.trades[0]["action"] == "resize" and res.trades[0]["side"] == "buy"


def test_combined_trend_takes_capital_from_carry(s):
    s = s.model_copy(update={"strategy": "combined"})
    eng = PortfolioEngine(s)
    flat = {c: tsig(long=False) for c in s.coins}
    eng.step(TS, rows(), {c: rate(s, 0.5) for c in s.coins}, trend=flat)
    assert len(eng.positions) == 2 and eng.free_capital < 10  # carry uses ~everything
    res = eng.step(TS + pd.Timedelta("8h"), rows(), {c: rate(s, 0.5) for c in s.coins},
                   trend={**flat, "BTC": tsig(weight=1 / 3)})
    assert "BTC" in eng.trend_positions
    closes = [t for t in res.trades if t["strategy"] == "carry" and t["action"] == "close"]
    assert closes and "liberar capital" in closes[0]["reason"]
    reopened = {t["coin"] for t in res.trades if t["strategy"] == "carry" and t["action"] == "open"}
    assert closes[0]["coin"] not in reopened  # no same-bucket round trip
    assert eng.used_capital <= eng.equity + 1e-6


def test_trend_uses_its_own_drawdown_limit(tmp_path):
    s = Settings(kill_switch_file=tmp_path / "K", coins=["BTC"], strategy="trend")
    eng = PortfolioEngine(s)
    eng.step(TS, rows(coins=("BTC",)), {"BTC": None}, trend={"BTC": tsig(weight=1.0)})
    eng.step(TS + pd.Timedelta("8h"), rows(px=90.0, coins=("BTC",)), {"BTC": None},
             trend={"BTC": tsig(weight=1.0)})
    assert not eng.halted  # -10% is fine for a directional strategy (limit 45%)
    eng.step(TS + pd.Timedelta("16h"), rows(px=50.0, coins=("BTC",)), {"BTC": None},
             trend={"BTC": tsig(weight=1.0)})
    assert eng.halted and not eng.trend_positions


def test_simulation_trend_and_combined_reconcile(s):
    data = make_markets(s.coins, n=500)
    for strat in ("trend", "combined"):
        sim = Simulation(s, data, model="naive", strategy=strat)
        sim.run_all()
        st = sim.stats()
        assert st["equity"] == pytest.approx(
            s.capital_usd + st["funding_pnl"] + st["basis_pnl"] + st["trend_pnl"] - st["costs"])
