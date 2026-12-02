"""Command line entry point: `arb --help`."""

from __future__ import annotations

import logging
import time

import typer

from arb.config import get_settings

app = typer.Typer(add_completion=False, help="Funding-rate arbitrage toolkit (paper only)")


@app.callback()
def _setup(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@app.command()
def collect(days: int = typer.Option(None, help="History to fetch on first run "
                                                 "(default ARB_HISTORY_DAYS=730)")) -> None:
    """Download funding rates and spot/perp prices for every coin into DuckDB (incremental)."""
    from arb.collector import collect as run
    from arb.storage import Store

    s = get_settings()
    n = run(s, Store(s.db_path), days=days)
    typer.echo(f"{n} rows written to {s.db_path}")


@app.command()
def backtest(
    model: str = typer.Option(None, help="'ml' (walk-forward LightGBM) or 'naive'"),
    synthetic: bool = typer.Option(False, help="Use synthetic data (no exchange needed)"),
    start: str = typer.Option(None, help="Only trade from this date (YYYY-MM-DD)"),
    trades: bool = typer.Option(False, "--trades", help="Print every trade"),
    strategy: str = typer.Option(None, help="'carry', 'trend' or 'combined' "
                                            "(default ARB_STRATEGY)"),
) -> None:
    """Simulate the multi-coin portfolio over the whole history (out-of-sample predictions)."""
    import pandas as pd

    from arb.sim import Simulation

    s = get_settings()
    data = _datasets(s, synthetic)
    sim = Simulation(s, data, model=model or s.model,
                     start=pd.Timestamp(start) if start else None, strategy=strategy)
    sim.run_all()
    st = sim.stats()
    by_coin = st.pop("by_coin")
    typer.echo(f"\n{', '.join(data)} — {sim.strategy} / {sim.model} — "
               f"{sim.timeline[0]:%Y-%m-%d} → "
               f"{sim.timeline[-1]:%Y-%m-%d}")
    pct = {"total_return", "apr_on_capital", "max_drawdown", "time_in_market", "win_rate",
           "buy_hold_return"}
    for k, v in st.items():
        if v is None:
            typer.echo(f"{k:>16}: —")
        elif k in pct:
            typer.echo(f"{k:>16}: {v:8.2%}")
        else:
            typer.echo(f"{k:>16}: {v:10,.2f}")
    typer.echo("\nper coin:")
    for c, b in by_coin.items():
        typer.echo(f"  {c:>5}: {b['trades']:3d} trades, P&L {b['pnl']:9,.2f} USD "
                   f"(carry {b['carry_pnl']:,.2f}, trend {b['trend_pnl']:,.2f}), "
                   f"held {b['time_held']:.0%} of the time")
    if trades:
        typer.echo("")
        for t in sim.trades:
            pnl = f"  P&L {t['pnl']:8,.2f}" if t["pnl"] is not None else ""
            typer.echo(f"{t['ts'][:16]} {t.get('strategy', 'carry'):>5} {t['action']:>6} "
                       f"{t['coin']:>4} {t['notional']:8,.0f} USD{pnl}  {t['reason']}")


@app.command()
def update(
    synthetic: bool = typer.Option(False, help="Demo results from synthetic markets"),
    collect: bool = typer.Option(True, help="Download new data before simulating"),
) -> None:
    """Refresh what the web app shows: new data, every strategy rerun, live snapshot."""
    from arb.results import update as run

    s = get_settings()
    if synthetic:
        s = s.model_copy(update={"results_path": s.results_path.with_name(
            "results_synthetic.json")})
    res = run(s, collect_data=collect, source="synthetic" if synthetic else "exchange")
    typer.echo(f"{s.results_path}: {len(res['runs'])} runs, data until {res['data_until']}")
    for key, r in res["runs"].items():
        st = r["stats"]
        typer.echo(f"  {key:<16} return {st['total_return']:+8.2%}  max DD "
                   f"{st['max_drawdown']:7.2%}  trades {len(r['trades']):4d}")


@app.command()
def web(
    synthetic: bool = typer.Option(False, help="Demo with synthetic markets (no exchanges)"),
    host: str = typer.Option(None), port: int = typer.Option(None),
    auto_update: bool = typer.Option(True, help="Refresh results every "
                                                "ARB_AUTO_UPDATE_MINUTES"),
) -> None:
    """Start the web server: dashboard + API (http://127.0.0.1:8000)."""
    import uvicorn

    from arb.web.app import create_app

    s = get_settings()
    app_ = create_app(s, auto_update=auto_update and (s.auto_update_minutes > 0),
                      source="synthetic" if synthetic else "exchange")
    h, p = host or s.web_host, port or s.web_port
    typer.echo(f"Dashboard: http://{h}:{p}   (API: /api/health, /api/results, /api/live)")
    uvicorn.run(app_, host=h, port=p, log_level="warning")


@app.command()
def paper(
    model: str = typer.Option(None, help="'ml' or 'naive'"),
    capital: float = typer.Option(None, help="Starting capital in USD (default ARB_CAPITAL_USD)"),
    from_now: bool = typer.Option(False, "--from-now",
                                  help="Learn from history but only trade from now on"),
    start: str = typer.Option(None, help="Only trade from this UTC time (e.g. to resume a "
                                         "session); overrides --from-now"),
    minutes: float = typer.Option(None, help="Stop after this many minutes (default: forever)"),
    poll: float = typer.Option(None, help="Minutes between live data polls"),
    out: str = typer.Option(None, help="Append a JSON line with the state every minute"),
    strategy: str = typer.Option(None, help="'carry', 'trend' or 'combined' "
                                            "(default ARB_STRATEGY)"),
) -> None:
    """Headless paper trading on live data; logs every trade and the marked-to-market P&L."""
    import json
    from pathlib import Path

    import pandas as pd

    from arb.results import clean as _clean
    from arb.sim import SimRunner

    s = get_settings()
    if not s.paper:
        raise typer.BadParameter("Live trading is not implemented. Keep ARB_PAPER=true.")
    upd = {k: v for k, v in {"capital_usd": capital, "live_poll_minutes": poll}.items()
           if v is not None}
    s = s.model_copy(update=upd)
    started = pd.Timestamp.now("UTC").tz_localize(None)
    if start:
        started, from_now = pd.Timestamp(start).tz_localize(None), True
    r = SimRunner(s, source="exchange", model=model, speed=0, strategy=strategy,
                  start=started.isoformat() if from_now else None)
    r.start()
    since = f", trading from {started:%Y-%m-%d %H:%M} UTC" if from_now else ""
    typer.echo(f"paper trading {s.coins} with {s.capital_usd:,.2f} USD, "
               f"strategy {r.sim.strategy}, model {r.sim.model}{since}")
    seen, deadline = 0, time.time() + minutes * 60 if minutes else None
    while deadline is None or time.time() < deadline:
        with r.lock:
            new, seen = r.sim.trades[seen:], len(r.sim.trades)
            done = r.sim.done
        for t in new:
            typer.echo(f"{t['ts'][:16]} {t.get('strategy', 'carry')} {t['action'].upper()} "
                       f"{t['coin']} "
                       f"{t['notional']:,.2f} USD — {t['reason']}")
        if done:
            snap = r.snapshot(since=10**9)
            pos = {p["coin"]: round(p.get("live_pnl", p["pnl"]), 4) for p in snap["positions"]}
            last = snap["decisions"][-1] if snap["decisions"] else {}
            logging.info("equity %.4f | marked %.4f | if closed now %.4f | positions %s",
                         snap["stats"]["equity"], snap["live_equity"],
                         snap["liquidation_equity"], pos or "none")
            if out:
                out_path = Path(out)
                line = {"at": pd.Timestamp.now("UTC").isoformat(), "status": snap["status"],
                        "equity": snap["stats"]["equity"], "live_equity": snap["live_equity"],
                        "liquidation_equity": snap["liquidation_equity"],
                        "positions": snap["positions"], "trades": snap["trades"],
                        "last_decision": last, "live": snap["live"]}
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with out_path.open("a") as fh:
                    fh.write(json.dumps(_clean(line)) + "\n")
        time.sleep(60 if done else 2)
    r.stop()


@app.command()
def strategies() -> None:
    """List registered strategies and the parameters you can tune for each."""
    from arb.strategies import all_strategies

    for key, d in all_strategies().items():
        typer.echo(f"\n{key} — {d.label}")
        typer.echo(f"  {d.description}")
        for p in d.params:
            typer.echo(f"    {p.settings_field:<20} {p.label} (default {p.default!r})")


@app.command()
def doctor(offline: bool = typer.Option(False, help="Skip the checks that need internet")) -> None:
    """Check that everything works: config, engine, web, local data and live exchanges."""
    from arb.doctor import run

    rep = run(get_settings(), offline=offline, echo=typer.echo)
    raise typer.Exit(1 if rep.failed else 0)


def _datasets(s, synthetic: bool):
    from arb.sim import load_datasets

    data = load_datasets(s, "synthetic" if synthetic else "exchange")
    empty = [c for c, df in data.items() if df.empty]
    if empty:
        raise typer.BadParameter(f"No data for {empty}. Run `arb collect` first, or use "
                                 "--synthetic.")
    return data


if __name__ == "__main__":
    app()
