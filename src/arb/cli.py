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
) -> None:
    """Simulate the multi-coin portfolio over the whole history (out-of-sample predictions)."""
    import pandas as pd

    from arb.sim import Simulation

    s = get_settings()
    data = _datasets(s, synthetic)
    sim = Simulation(s, data, model=model or s.model,
                     start=pd.Timestamp(start) if start else None)
    sim.run_all()
    st = sim.stats()
    by_coin = st.pop("by_coin")
    typer.echo(f"\n{', '.join(data)} — {sim.model} — {sim.timeline[0]:%Y-%m-%d} → "
               f"{sim.timeline[-1]:%Y-%m-%d}")
    pct = {"total_return", "apr_on_capital", "max_drawdown", "time_in_market", "win_rate"}
    for k, v in st.items():
        if v is None:
            typer.echo(f"{k:>16}: —")
        elif k in pct:
            typer.echo(f"{k:>16}: {v:8.2%}")
        else:
            typer.echo(f"{k:>16}: {v:10,.2f}")
    typer.echo("\nper coin:")
    for c, b in by_coin.items():
        typer.echo(f"  {c:>5}: {b['trades']:3d} trades, P&L {b['pnl']:9,.2f} USD, "
                   f"held {b['time_held']:.0%} of the time")
    if trades:
        typer.echo("")
        for t in sim.trades:
            pnl = f"  P&L {t['pnl']:8,.2f}" if t["pnl"] is not None else ""
            typer.echo(f"{t['ts'][:16]} {t['action']:>5} {t['coin']:>4} "
                       f"{t['notional']:8,.0f} USD{pnl}  {t['reason']}")


@app.command()
def web(
    synthetic: bool = typer.Option(False, help="Use synthetic data (no exchange needed)"),
    model: str = typer.Option(None, help="'ml' or 'naive'"),
    speed: float = typer.Option(20.0, help="Replay speed in 8h buckets per second (0 = max)"),
    start: str = typer.Option(None, help="Only trade from this date (YYYY-MM-DD)"),
    host: str = typer.Option(None), port: int = typer.Option(None),
) -> None:
    """Web dashboard: replay the history, then keep paper trading live."""
    import uvicorn

    from arb.web.app import create_app

    s = get_settings()
    _datasets(s, synthetic)  # fail early with a clear message when there is no data
    app_ = create_app(s, source="synthetic" if synthetic else "exchange", model=model,
                      start=start, speed=speed)
    h, p = host or s.web_host, port or s.web_port
    typer.echo(f"Dashboard: http://{h}:{p}")
    uvicorn.run(app_, host=h, port=p, log_level="warning")


@app.command()
def paper(model: str = typer.Option(None, help="'ml' or 'naive'")) -> None:
    """Headless: catch up on history, then paper trade live and log every decision."""
    from arb.sim import SimRunner

    s = get_settings()
    if not s.paper:
        raise typer.BadParameter("Live trading is not implemented. Keep ARB_PAPER=true.")
    r = SimRunner(s, source="exchange", model=model, speed=0)
    r.start()
    seen = 0
    while True:
        with r.lock:
            new, seen = r.sim.trades[seen:], len(r.sim.trades)
            done = r.sim.done
        for t in new:
            typer.echo(f"{t['ts'][:16]} {t['action'].upper():>5} {t['coin']} "
                       f"{t['notional']:,.0f} USD — {t['reason']}")
        if done:
            snap = r.snapshot(since=10**9)
            st = snap["stats"]
            logging.info("equity %.2f | return %.2f%% | open %s", st["equity"],
                         st["total_return"] * 100, [p["coin"] for p in snap["positions"]])
        time.sleep(60 if done else 2)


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
