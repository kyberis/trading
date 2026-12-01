"""Thin ccxt wrapper. Keeps exchange specifics out of strategy code.

The spot leg and the perp leg may live on different exchanges (see Settings).
Coins are plain base assets ('BTC'); this module maps them to ccxt symbols.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

import ccxt
import pandas as pd

from arb.config import Settings


@dataclass
class Quote:
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2


def _client(exchange_id: str, settings: Settings, swap: bool) -> ccxt.Exchange:
    cfg: dict = {"enableRateLimit": True}
    if settings.api_key:
        cfg |= {"apiKey": settings.api_key, "secret": settings.api_secret}
    if swap:
        cfg["options"] = {"defaultType": "swap"}
    # ccxt ignores HTTPS_PROXY by default; honour it when present.
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy:
        cfg["httpsProxy"] = proxy
    return getattr(ccxt, exchange_id)(cfg)


def timeframe_ms(tf: str) -> int:
    return int(pd.Timedelta(tf.replace("m", "min") if tf.endswith("m") else tf).total_seconds()
               * 1000)


def _retry(fn, *args, attempts: int = 6):
    """Call a ccxt method, backing off on rate limits and transient network errors."""
    delay = 2.0
    for k in range(attempts):
        try:
            return fn(*args)
        except (ccxt.RateLimitExceeded, ccxt.NetworkError):
            if k == attempts - 1:
                raise
            time.sleep(delay)
            delay *= 2


def venue_key(settings: Settings) -> str:
    """Identifier used to key stored data (both venues, so switching venues is safe)."""
    return f"{settings.spot_exchange}+{settings.perp_exchange}"


class Exchange:
    def __init__(self, settings: Settings):
        self.s = settings
        self.spot = _client(settings.spot_exchange, settings, swap=False)
        self.perp = _client(settings.perp_exchange, settings, swap=True)

    @property
    def name(self) -> str:
        return venue_key(self.s)

    def spot_symbol(self, coin: str) -> str:
        return f"{coin}/{self.s.spot_quote}"

    def perp_symbol(self, coin: str) -> str:
        q = self.s.perp_quote
        return f"{coin}/{q}:{q}"

    # --- History ------------------------------------------------------------------
    def funding_history(self, coin: str, since_ms: int) -> pd.DataFrame:
        rows: list[dict] = []
        cursor = since_ms
        now = int(time.time() * 1000)
        while cursor < now:
            batch = _retry(self.perp.fetch_funding_rate_history, self.perp_symbol(coin), cursor)
            if not batch:
                break
            rows += [{"ts": r["timestamp"], "rate": r["fundingRate"]} for r in batch]
            nxt = batch[-1]["timestamp"] + 1
            if nxt <= cursor:
                break
            cursor = nxt
        return _to_frame(rows)

    def ohlcv_history(self, coin: str, market: str, since_ms: int) -> pd.DataFrame:
        """Close prices stamped at the candle's CLOSE time (= price at that instant)."""
        if market == "spot":
            client, sym, tf = self.spot, self.spot_symbol(coin), self.s.spot_timeframe
        else:
            client, sym, tf = self.perp, self.perp_symbol(coin), self.s.perp_timeframe
        step = timeframe_ms(tf)
        rows: list[dict] = []
        cursor = since_ms - step  # candle opening at t-step closes at t
        now = int(time.time() * 1000)
        while cursor < now:
            batch = _retry(client.fetch_ohlcv, sym, tf, cursor, 1000)
            if not batch:
                break
            # Skip the candle still forming: its close is not a final price.
            rows += [{"ts": b[0] + step, "close": b[4]} for b in batch if b[0] + step <= now]
            nxt = batch[-1][0] + 1
            if nxt <= cursor:
                break
            cursor = nxt
        return _to_frame(rows)

    # --- Live ---------------------------------------------------------------------
    def quotes(self, coin: str) -> tuple[Quote, Quote]:
        s = _retry(self.spot.fetch_ticker, self.spot_symbol(coin))
        p = _retry(self.perp.fetch_ticker, self.perp_symbol(coin))
        return _quote(s), _quote(p)

    def current_funding(self, coin: str) -> dict:
        """Venue's running estimate for the next funding payment (per its own interval)."""
        r = _retry(self.perp.fetch_funding_rate, self.perp_symbol(coin))
        interval = r.get("interval") or ("1h" if self.s.perp_exchange == "hyperliquid" else "8h")
        hours = pd.Timedelta(interval).total_seconds() / 3600
        rate = float(r["fundingRate"])
        return {"rate": rate, "interval_hours": hours, "apr": rate * 24 * 365 / hours}


def _quote(t: dict) -> Quote:
    last = t.get("last") or t.get("close")
    bid, ask = t.get("bid") or last, t.get("ask") or last
    return Quote(float(bid), float(ask))


def _to_frame(rows: list[dict]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=["ts"])
    df = pd.DataFrame(rows).drop_duplicates("ts")
    df["ts"] = pd.to_datetime(df["ts"], unit="ms")
    return df.sort_values("ts").reset_index(drop=True)
