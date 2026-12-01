"""Incremental historical data collection into DuckDB."""

from __future__ import annotations

import logging

import pandas as pd

from arb.config import Settings
from arb.exchange import Exchange
from arb.storage import Store

log = logging.getLogger(__name__)


def collect(settings: Settings, store: Store, days: int | None = None,
            ex: Exchange | None = None) -> int:
    """Top up funding + spot/perp prices for every coin. Returns rows written."""
    ex = ex or Exchange(settings)
    days = days or settings.history_days
    default_since = pd.Timestamp.now("UTC").tz_localize(None) - pd.Timedelta(days=days)
    total = 0

    for coin in settings.coins:
        since = store.last_ts(ex.name, coin) or default_since
        f = ex.funding_history(coin, _ms(since))
        if not f.empty:
            # Venues stamp funding a few ms after the hour; snap to the hour.
            f["ts"] = f["ts"].dt.round("h")
            f = f.drop_duplicates("ts", keep="last")
            f.insert(0, "symbol", coin)
            f.insert(0, "exchange", ex.name)
            n = store.upsert("funding", f[["exchange", "symbol", "ts", "rate"]])
            total += n
            log.info("%s funding: %d rows", coin, n)

        for market in ("spot", "perp"):
            since_p = store.last_ts(ex.name, coin, market) or default_since
            p = ex.ohlcv_history(coin, market, _ms(since_p))
            if p.empty:
                continue
            p.insert(0, "market", market)
            p.insert(0, "symbol", coin)
            p.insert(0, "exchange", ex.name)
            n = store.upsert("prices", p[["exchange", "symbol", "market", "ts", "close"]])
            total += n
            log.info("%s %s prices: %d rows", coin, market, n)
    return total


def _ms(ts: pd.Timestamp) -> int:
    return int(pd.Timestamp(ts).timestamp() * 1000)
