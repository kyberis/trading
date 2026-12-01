"""Portfolio simulation: replays history bucket by bucket, then keeps running live.

`Simulation` is a pure, synchronous stepper (used by the CLI backtest and tests).
`SimRunner` wraps it in a background thread with play/pause/speed controls, tops up data
from the exchanges once the replay catches up with the present, and exposes a JSON
snapshot for the web dashboard.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from arb.alerts import notify
from arb.config import Settings
from arb.portfolio import PortfolioEngine
from arb.predictor import OnlinePredictor
from arb.trend import trend_signals

log = logging.getLogger(__name__)

MAX_DECISION_LOG = 400


@dataclass
class Simulation:
    settings: Settings
    datasets: dict[str, pd.DataFrame]
    model: str = "ml"
    start: pd.Timestamp | None = None  # only trade from this date (model still learns before)
    strategy: str | None = None  # overrides settings.strategy
    engine: PortfolioEngine = field(init=False)
    cursor: int = 0

    def __post_init__(self) -> None:
        if self.strategy:
            self.settings = self.settings.model_copy(update={"strategy": self.strategy})
        s = self.settings
        self.strategy = s.strategy
        self.engine = PortfolioEngine(s)
        self.predictors = {
            c: OnlinePredictor(self.model, s.min_hold_periods, s.min_train, s.retrain_every)
            for c in self.datasets
        }
        self.equity_rows: list[dict] = []
        self.trades: list[dict] = []
        self.decision_log: list[dict] = []
        self.warnings: list[dict] = []
        self.apr_rows: list[dict] = []
        self._rebuild_index()

    # ----------------------------------------------------------------------------------
    def _rebuild_index(self) -> None:
        n = max(len(self.datasets), 1)
        self._trend = {c: trend_signals(df, self.settings, n) for c, df in self.datasets.items()}
        self._pos = {c: dict(zip(df["ts"], range(len(df)), strict=True))
                     for c, df in self.datasets.items()}
        ts = sorted(set().union(*[set(df["ts"]) for df in self.datasets.values()])) \
            if self.datasets else []
        # Only keep buckets where every coin has data, so the model compares like with like.
        self.timeline = [t for t in ts if all(t in self._pos[c] for c in self.datasets)]

    def extend(self, datasets: dict[str, pd.DataFrame]) -> int:
        """Swap in grown datasets (live top-up). Returns number of new buckets."""
        before = len(self.timeline)
        self.datasets = datasets
        self._rebuild_index()
        return len(self.timeline) - before

    @property
    def done(self) -> bool:
        return self.cursor >= len(self.timeline)

    def step(self, kill_file: bool = False) -> None:
        ts = self.timeline[self.cursor]
        rows, preds, trend = {}, {}, {}
        for c, df in self.datasets.items():
            i = self._pos[c][ts]
            r = df.iloc[i]
            rows[c] = {"funding": float(r["funding"]), "spot": float(r["spot"]),
                       "perp": float(r["perp"])}
            if self.engine.uses_carry:
                preds[c] = self.predictors[c].predict_at(df, i)
            else:
                preds[c] = None
            sig = self._trend[c].iloc[i]
            trend[c] = {"ready": bool(sig["ready"]), "long": bool(sig["long"]),
                        "weight": float(sig["weight"]),
                        "dist": float(sig["dist"]) if sig["ready"] else None}
        if self.start is not None and ts < self.start:
            preds = dict.fromkeys(preds)  # observe only, no trading yet
            trend = dict.fromkeys(trend)

        res = self.engine.step(ts, rows, preds, kill_file=kill_file, trend=trend)
        self.cursor += 1

        ppy = self.settings.periods_per_year
        self.equity_rows.append({
            "ts": ts.isoformat(), "equity": res.equity,
            "funding_pnl": self.engine.totals["funding_pnl"],
            "basis_pnl": self.engine.totals["basis_pnl"],
            "trend_pnl": self.engine.totals["trend_pnl"],
            "costs": self.engine.totals["costs"],
            "positions": sorted(self.engine.positions),
            "trend_positions": sorted(self.engine.trend_positions),
            "exposure": self.engine.trend_value / res.equity if res.equity > 0 else 0.0,
        })
        self.apr_rows.append({
            "ts": ts.isoformat(),
            "pred": {c: res.decisions[c]["apr"] for c in rows},
            "real": {c: rows[c]["funding"] * ppy for c in rows},
            "price": {c: rows[c]["spot"] for c in rows},
            "sma": {c: (float(self._trend[c]["sma"].iloc[self._pos[c][ts]])
                        if self._trend[c]["ready"].iloc[self._pos[c][ts]] else None)
                    for c in rows},
        })
        self.trades += res.trades
        self.decision_log.append({"ts": ts.isoformat(), "decisions": res.decisions,
                                  "trades": len(res.trades)})
        del self.decision_log[:-MAX_DECISION_LOG]
        self.warnings += [{"ts": ts.isoformat(), "text": w} for w in res.warnings]
        return res

    def run_all(self) -> None:
        while not self.done:
            self.step()

    # ----------------------------------------------------------------------------------
    def stats(self) -> dict:
        s = self.settings
        eq = pd.Series([r["equity"] for r in self.equity_rows], dtype=float)
        if eq.empty:
            return {}
        years = max(len(eq) / s.periods_per_year, 1e-9)
        total = eq.iloc[-1] / s.capital_usd - 1
        rets = eq.pct_change().dropna()
        sharpe = float(rets.mean() / rets.std() * np.sqrt(s.periods_per_year)) \
            if len(rets) > 1 and rets.std() > 0 else 0.0
        closed = [t for t in self.trades if t["action"] == "close"]
        wins = [t for t in closed if t["pnl"] > 0]
        in_mkt = np.mean([len(r["positions"]) + len(r["trend_positions"]) > 0
                          for r in self.equity_rows])
        by_coin = {}
        for c in self.datasets:
            ct = [t for t in closed if t["coin"] == c]
            held = sum(c in r["positions"] or c in r["trend_positions"]
                       for r in self.equity_rows)
            by_coin[c] = {"trades": len(ct), "pnl": sum(t["pnl"] for t in ct),
                          "carry_pnl": sum(t["pnl"] for t in ct
                                           if t.get("strategy", "carry") == "carry"),
                          "trend_pnl": sum(t["pnl"] for t in ct if t.get("strategy") == "trend"),
                          "time_held": held / len(self.equity_rows)}
        for c, p in self.engine.positions.items():
            by_coin[c]["pnl"] += p.pnl
            by_coin[c]["carry_pnl"] += p.pnl
        for c, p in self.engine.trend_positions.items():
            by_coin[c]["pnl"] += p.pnl
            by_coin[c]["trend_pnl"] += p.pnl
        bh = self._buy_and_hold()
        return {
            "equity": float(eq.iloc[-1]),
            "total_return": float(total),
            "apr_on_capital": float((1 + total) ** (1 / years) - 1) if total > -1 else -1.0,
            "funding_pnl": self.engine.totals["funding_pnl"],
            "basis_pnl": self.engine.totals["basis_pnl"],
            "trend_pnl": self.engine.totals["trend_pnl"],
            "costs": self.engine.totals["costs"],
            "buy_hold_return": bh,
            "max_drawdown": float((eq / eq.cummax() - 1).min()),
            "sharpe": sharpe,
            "time_in_market": float(in_mkt),
            "trades_closed": len(closed),
            "win_rate": len(wins) / len(closed) if closed else None,
            "open_positions": len(self.engine.positions) + len(self.engine.trend_positions),
            "years": years,
            "by_coin": by_coin,
        }


    def _buy_and_hold(self) -> float | None:
        """Return of holding 1/N of each coin's spot over the simulated span (benchmark)."""
        if not self.cursor:
            return None
        t0, t1 = self.timeline[0], self.timeline[self.cursor - 1]
        if self.start is not None:
            t0 = next((t for t in self.timeline[: self.cursor] if t >= self.start), t1)
        rets = [df["spot"].iloc[self._pos[c][t1]] / df["spot"].iloc[self._pos[c][t0]] - 1
                for c, df in self.datasets.items()]
        return float(np.mean(rets))


# ======================================================================================
def load_datasets(settings: Settings, source: str, store=None) -> dict[str, pd.DataFrame]:
    if source == "synthetic":
        from arb.synthetic import make_markets

        return make_markets(settings.coins)
    from arb.exchange import venue_key
    from arb.storage import Store

    own = store is None
    store = store or Store(settings.db_path)
    out = {c: store.load_dataset(venue_key(settings), c, settings.funding_interval_hours)
           for c in settings.coins}
    if own:
        store.con.close()
    return out


class SimRunner:
    """Background thread driving a Simulation for the web dashboard."""

    def __init__(self, settings: Settings, source: str = "exchange", model: str | None = None,
                 start: str | None = None, speed: float = 20.0, autoplay: bool = True,
                 strategy: str | None = None):
        self.s = settings
        self.source = source
        self.lock = threading.RLock()
        self.speed = speed  # buckets per second during replay (0 = as fast as possible)
        self.playing = autoplay
        self.status_msg = ""
        self.live: dict = {"enabled": source == "exchange", "last_poll": None, "coins": {},
                           "accrued_funding": {}, "error": None, "next_bucket": None}
        self._stop = threading.Event()
        self._reset_args = {"model": model or settings.model, "start": start,
                            "strategy": strategy or settings.strategy}
        self._build(**self._reset_args)
        self._thread = threading.Thread(target=self._loop, daemon=True, name="sim")

    # --- control ----------------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def control(self, action: str, speed: float | None = None, model: str | None = None,
                start: str | None = None, strategy: str | None = None) -> None:
        with self.lock:
            if speed is not None:
                self.speed = max(float(speed), 0.0)
            if action == "play":
                self.playing = True
            elif action == "pause":
                self.playing = False
            elif action == "step":
                self.playing = False
                if not self.sim.done:
                    self.sim.step(kill_file=self.s.kill_switch_file.exists())
            elif action == "reset":
                self._reset_args = {"model": model or self._reset_args["model"],
                                    "start": start if start is not None
                                    else self._reset_args["start"],
                                    "strategy": strategy or self._reset_args["strategy"]}
                self._build(**self._reset_args)
            elif action == "skip":  # fast-forward to the present (in the loop thread)
                self.speed, self.playing = 0.0, True

    def _build(self, model: str, start: str | None, strategy: str) -> None:
        self.status_msg = "cargando datos…"
        data = load_datasets(self.s, self.source)
        empty = [c for c, df in data.items() if df.empty]
        if empty:
            raise RuntimeError(f"Sin datos para {empty}. Corré `arb collect` o usá --synthetic.")
        st = pd.Timestamp(start) if start else None
        with self.lock:
            self.sim = Simulation(self.s, data, model=model, start=st, strategy=strategy)
            self._notified_trades = 0
        self.status_msg = ""

    # --- loop -------------------------------------------------------------------------
    def _loop(self) -> None:
        last_poll = 0.0
        while not self._stop.is_set():
            try:
                with self.lock:
                    replaying = self.playing and not self.sim.done
                    if replaying:
                        n = 25 if self.speed == 0 else 1
                        for _ in range(n):
                            if self.sim.done:
                                break
                            self.sim.step(kill_file=self.s.kill_switch_file.exists())
                    self._notify_new_trades()
                if replaying:
                    time.sleep(0 if self.speed == 0 else 1 / self.speed)
                    continue
                # Caught up (or paused): poll the exchanges for fresh data.
                if self.live["enabled"] and time.time() - last_poll > self.s.live_poll_minutes * 60:
                    last_poll = time.time()
                    self._poll_live()
                time.sleep(0.5)
            except Exception as e:  # keep the dashboard alive; show the error
                log.exception("sim loop error")
                self.live["error"] = repr(e)
                time.sleep(5)

    def _notify_new_trades(self) -> None:
        # Only alert for trades that happen live, not during the historical replay.
        if not self.sim.done:
            self._notified_trades = len(self.sim.trades)
            return
        for t in self.sim.trades[self._notified_trades:]:
            notify(self.s, f"{t['action'].upper()} {t['coin']} {t['notional']:,.0f} USD — "
                           f"{t['reason']}")
        self._notified_trades = len(self.sim.trades)

    def _poll_live(self) -> None:
        from arb.collector import collect
        from arb.exchange import Exchange
        from arb.storage import Store

        ex = Exchange(self.s)
        store = Store(self.s.db_path)
        try:
            collect(self.s, store, days=30, ex=ex)
            new = load_datasets(self.s, "exchange", store=store)
            # Funding already paid (hourly venues) after the last bucket the model saw: it is
            # booked when that bucket closes, but it is already money in the account.
            last = new[self.s.coins[0]]["ts"].max() if self.s.coins else None
            accrued = {c: store.funding_since(ex.name, c, last) for c in self.s.coins} \
                if last is not None else {}
        finally:
            store.con.close()
        coins = {}
        for c in self.s.coins:
            try:
                sq, pq = ex.quotes(c)
                fr = ex.current_funding(c)
                coins[c] = {"spot": sq.mid, "perp": pq.mid, "basis": pq.mid / sq.mid - 1,
                            "funding_rate": fr["rate"], "funding_apr": fr["apr"],
                            "funding_interval_h": fr["interval_hours"]}
            except Exception as e:
                coins[c] = {"error": repr(e)}
        with self.lock:
            added = self.sim.extend(new)
            self.live.update(coins=coins, last_poll=pd.Timestamp.now("UTC").isoformat(),
                             accrued_funding=accrued, error=None)
            hours = self.s.funding_interval_hours
            self.live["next_bucket"] = (pd.Timestamp.now("UTC").tz_localize(None)
                                        .floor(f"{hours}h") + pd.Timedelta(hours=hours)).isoformat()
        if added:
            log.info("live: %d new bucket(s)", added)

    # --- snapshot ---------------------------------------------------------------------
    def snapshot(self, since: int = 0) -> dict:
        with self.lock:
            sim = self.sim
            positions = []
            mtm = close_cost = 0.0
            s = self.s
            for p in sim.engine.positions.values():
                d = p.to_dict(s.perp_leverage)
                lc = self.live["coins"].get(p.coin, {})
                if sim.done and "spot" in lc:  # live mark-to-market between buckets
                    d["live_unrealized"] = (p.q_spot * (lc["spot"] - p.last_spot)
                                            - p.q_perp * (lc["perp"] - p.last_perp))
                    d["live_funding"] = (p.q_perp * lc["perp"]
                                         * self.live["accrued_funding"].get(p.coin, 0.0))
                    d["live_pnl"] = d["pnl"] + d["live_unrealized"] + d["live_funding"]
                    mtm += d["live_unrealized"] + d["live_funding"]
                    close_cost += (p.q_spot * lc["spot"] * (s.fee_spot + s.slippage)
                                   + p.q_perp * lc["perp"] * (s.fee_perp + s.slippage))
                positions.append(d)
            for p in sim.engine.trend_positions.values():
                d = p.to_dict()
                lc = self.live["coins"].get(p.coin, {})
                if sim.done and "spot" in lc:
                    d["live_unrealized"] = p.qty * (lc["spot"] - p.last_px)
                    d["live_pnl"] = d["pnl"] + d["live_unrealized"]
                    mtm += d["live_unrealized"]
                    close_cost += p.qty * lc["spot"] * (s.fee_spot + s.slippage)
                positions.append(d)
            live_equity = sim.engine.equity + mtm
            total = len(sim.timeline)
            return {
                "status": {
                    "cursor": sim.cursor, "total": total, "done": sim.done,
                    "playing": self.playing, "speed": self.speed, "source": self.source,
                    "model": sim.model, "start": self._reset_args["start"],
                    "strategy": sim.strategy,
                    "current_ts": sim.timeline[sim.cursor - 1].isoformat() if sim.cursor else None,
                    "first_ts": sim.timeline[0].isoformat() if total else None,
                    "last_ts": sim.timeline[-1].isoformat() if total else None,
                    "halted": sim.engine.halted, "message": self.status_msg,
                    "mode": ("live" if sim.done and self.live["enabled"] else
                             "fin" if sim.done else "replay" if self.playing else "pausa"),
                },
                "settings": {
                    "coins": self.s.coins, "capital": self.s.capital_usd,
                    "entry_apr": self.s.entry_apr, "exit_apr": self.s.exit_apr,
                    "max_positions": self.s.max_positions, "leverage": self.s.perp_leverage,
                    "fee_spot": self.s.fee_spot, "fee_perp": self.s.fee_perp,
                    "slippage": self.s.slippage, "spot_exchange": self.s.spot_exchange,
                    "perp_exchange": self.s.perp_exchange, "horizon": self.s.min_hold_periods,
                    "switch_margin_apr": self.s.switch_margin_apr,
                    "trend_sma_days": self.s.trend_sma_days,
                    "trend_target_vol": self.s.trend_target_vol,
                    "max_drawdown": sim.engine.max_drawdown_limit,
                },
                "stats": sim.stats(),
                "positions": positions,
                "free_capital": sim.engine.free_capital,
                # Equity marked to live prices + accrued funding, and if everything were
                # closed right now (paying exit fees + slippage).
                "live_equity": live_equity,
                "liquidation_equity": live_equity - close_cost,
                "equity_from": since,
                "equity": sim.equity_rows[since:],
                "apr": sim.apr_rows[since:],
                "trades": sim.trades[-300:],
                "decisions": sim.decision_log[-60:],
                "warnings": sim.warnings[-30:],
                "live": self.live,
            }
