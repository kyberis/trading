"""Precomputed results: what the web app serves.

`build_results` runs every strategy (and model) over the full history and packs the replay
step by step into one compact JSON document. The browser replays it, so the server stays
stateless: locally it is a file under data/, on Vercel it is produced by a cron call.

Shape (arrays are aligned with `ts`):
{
  "version": 1, "generated_at", "data_until", "coins": [...], "settings": {...},
  "ts": [...], "price": {coin: [...]}, "realApr": {coin: [...]},
  "runs": {"<strategy>/<model>": {
      "series": {"equity","funding","basis","trend","costs": [...]},
      "coins": {coin: {"apr","act","cPnl","cNot","tPnl","tVal","tState","dist","w": [...]}},
      "trades": [{"i": step, "st", "c", "a", "side", "n", "px", "cost", "pnl", ...}],
      "stats": {...}}},
  "live": {"at", "coins": {coin: {"spot","perp","fundingApr"}}} | null
}
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
from pathlib import Path

import pandas as pd

from arb.config import Settings
from arb.strategies import all_strategies

log = logging.getLogger(__name__)

VERSION = 1
MODELS = ("ml", "naive")


def _r(v, d: int = 2):
    if v is None:
        return None
    v = float(v)
    return round(v, d) if math.isfinite(v) else None


def run_key(strategy: str, model: str) -> str:
    return f"{strategy}/{model}"


def build_results(settings: Settings, datasets: dict[str, pd.DataFrame] | None = None,
                  strategies=None, models=MODELS, live: dict | None = None) -> dict:
    from arb.sim import Simulation, load_datasets

    strategies = tuple(strategies) if strategies is not None else tuple(all_strategies())
    data = datasets if datasets is not None else load_datasets(settings, "exchange")
    empty = [c for c, df in data.items() if df.empty]
    if empty:
        raise RuntimeError(f"No data for {empty}: run `arb collect` first.")
    coins = list(data)
    s = settings
    out: dict = {
        "version": VERSION,
        "generated_at": pd.Timestamp.now("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
        "coins": coins,
        "settings": {
            "capital": s.capital_usd, "entry_apr": s.entry_apr, "exit_apr": s.exit_apr,
            "sma_days": s.trend_sma_days, "target_vol": s.trend_target_vol,
            "max_positions": s.max_positions, "leverage": s.perp_leverage,
            "fee_spot": s.fee_spot, "fee_perp": s.fee_perp, "slippage": s.slippage,
            "spot_exchange": s.spot_exchange, "perp_exchange": s.perp_exchange,
            "bucket_hours": s.funding_interval_hours,
            "max_drawdown": {"carry": s.max_drawdown, "trend": s.trend_max_drawdown,
                             "combined": s.trend_max_drawdown},
        },
        "runs": {},
        "live": live,
    }
    sim = None
    for strategy in strategies:
        for model in models:
            if strategy == "trend" and model != models[0]:
                continue  # trend ignores the funding model: one run is enough
            sim = Simulation(s, data, model=model, strategy=strategy)
            out["runs"][run_key(strategy, model)] = _pack_run(sim, coins)
            st = out["runs"][run_key(strategy, model)]["stats"]
            log.info("%s/%s: return %.2f%%, %d trades", strategy, model,
                     st["total_return"] * 100, len(sim.trades))
    tl = sim.timeline
    out["ts"] = [t.strftime("%Y-%m-%dT%H:%M") for t in tl]
    out["data_until"] = out["ts"][-1] if tl else None
    out["price"] = {c: [_r(data[c]["spot"].iloc[sim._pos[c][t]], 4) for t in tl] for c in coins}
    ppy = s.periods_per_year
    out["realApr"] = {c: [_r(data[c]["funding"].iloc[sim._pos[c][t]] * ppy, 4) for t in tl]
                      for c in coins}
    return out


def _pack_run(sim, coins: list[str]) -> dict:
    series = {k: [] for k in ("equity", "funding", "basis", "trend", "costs")}
    per = {c: {k: [] for k in ("apr", "act", "cPnl", "cNot", "tPnl", "tVal", "tState", "dist",
                               "w")} for c in coins}
    step_of = {}
    while not sim.done:
        res = sim.step()
        step_of[res.ts.isoformat()] = sim.cursor - 1
        e = sim.engine
        series["equity"].append(_r(res.equity))
        series["funding"].append(_r(e.totals["funding_pnl"]))
        series["basis"].append(_r(e.totals["basis_pnl"]))
        series["trend"].append(_r(e.totals["trend_pnl"]))
        series["costs"].append(_r(e.totals["costs"]))
        for c in coins:
            d, p = res.decisions[c], per[c]
            cp, tp = e.positions.get(c), e.trend_positions.get(c)
            tr = d.get("trend") or {}
            p["apr"].append(_r(d.get("apr"), 4))
            p["act"].append(d.get("action"))
            p["cPnl"].append(_r(cp.pnl) if cp else None)
            p["cNot"].append(_r(cp.notional) if cp else None)
            p["tPnl"].append(_r(tp.pnl) if tp else None)
            p["tVal"].append(_r(tp.value) if tp else None)
            p["tState"].append(tr.get("state"))
            p["dist"].append(_r(tr.get("dist"), 4))
            p["w"].append(_r(tr.get("weight"), 3))
    trades = [{
        "i": step_of[t["ts"]], "st": t.get("strategy", "carry"), "c": t["coin"],
        "a": t["action"], "side": t.get("side"), "n": _r(t["notional"]), "px": _r(t["spot_px"]),
        "cost": _r(t["cost"]), "pnl": _r(t.get("pnl")), "f": _r(t.get("funding_pnl")),
        "b": _r(t.get("basis_pnl")), "pp": _r(t.get("price_pnl")), "tc": _r(t.get("total_costs")),
        "per": t.get("periods"), "why": t["reason"],
    } for t in sim.trades]
    stats = {k: (_r(v, 6) if isinstance(v, float) else v)
             for k, v in sim.stats().items() if k != "by_coin"}
    return {"series": series, "coins": per, "trades": trades, "stats": stats}


def live_snapshot(settings: Settings) -> dict:
    """Current prices and funding from the exchanges (errors are reported per coin)."""
    from arb.exchange import Exchange

    ex = Exchange(settings)
    for client in (ex.spot, ex.perp):
        client.timeout = 15_000
    coins = {}
    for c in settings.coins:
        try:
            sq, pq = ex.quotes(c)
            fr = ex.current_funding(c)
            coins[c] = {"spot": _r(sq.mid, 4), "perp": _r(pq.mid, 4),
                        "basis": _r(pq.mid / sq.mid - 1, 6), "fundingApr": _r(fr["apr"], 4),
                        "fundingRate": _r(fr["rate"], 8), "intervalHours": fr["interval_hours"]}
        except Exception as e:  # one coin failing must not hide the others
            coins[c] = {"error": f"{type(e).__name__}: {e}"[:200]}
    return {"at": pd.Timestamp.now("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"), "coins": coins}


# --- persistence ----------------------------------------------------------------------
def save_results(path: Path, results: dict) -> None:
    """Atomic write, so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(results, fh, separators=(",", ":"))
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def load_results(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text())


def clean(o):
    """Make a structure JSON-safe (NaN/inf → None)."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [clean(v) for v in o]
    return o


def update(settings: Settings, collect_data: bool = True, source: str = "exchange") -> dict:
    """The full refresh: top up data, rerun every strategy, snapshot the live market.

    source='synthetic' builds demo results from generated markets (no internet needed).
    """
    if source == "synthetic":
        from arb.synthetic import make_markets

        res = build_results(settings, datasets=make_markets(settings.coins), live=None)
        res["synthetic"] = True
        save_results(settings.results_path, res)
        return res

    from arb.collector import collect
    from arb.storage import Store

    if collect_data:
        store = Store(settings.db_path)
        try:
            collect(settings, store, days=settings.history_days)
        finally:
            store.con.close()
    try:
        live = live_snapshot(settings)
    except Exception as e:
        live = {"at": None, "error": repr(e)[:200], "coins": {}}
    res = build_results(settings, live=live)
    save_results(settings.results_path, res)
    return res
