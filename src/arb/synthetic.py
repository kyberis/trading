"""Synthetic market data with realistic funding dynamics, for tests and offline demos.

Funding follows a regime-switching AR(1): long calm periods near the 0.01% baseline,
bullish regimes with elevated funding, and occasional negative stretches.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def make_market(n: int = 3000, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    regimes = np.array([0.0001, 0.0004, -0.0002])  # calm, euphoric, bearish (per 8h)
    trans = np.array([[0.985, 0.010, 0.005], [0.030, 0.965, 0.005], [0.040, 0.005, 0.955]])

    state, f = 0, 0.0001
    funding, ret = np.empty(n), np.empty(n)
    for t in range(n):
        state = rng.choice(3, p=trans[state])
        f = regimes[state] + 0.7 * (f - regimes[state]) + rng.normal(0, 0.00008)
        funding[t] = f
        drift = {0: 0.0, 1: 0.002, 2: -0.002}[state]
        ret[t] = drift + rng.normal(0, 0.015)

    spot = 30_000 * np.exp(np.cumsum(ret))
    # Perp premium loosely tracks funding (it's what drives funding in the first place).
    basis = 0.3 * funding * 3 + rng.normal(0, 0.0003, n)
    perp = spot * (1 + basis)
    ts = pd.date_range("2023-01-01", periods=n, freq="8h")
    return pd.DataFrame({"ts": ts, "funding": funding, "spot": spot, "perp": perp})


# Per-coin flavour for the multi-coin demo: (seed, volatility multiplier, funding scale).
_COIN_PROFILES = {"BTC": (7, 1.0, 1.0), "ETH": (11, 1.3, 1.2), "SOL": (23, 1.9, 1.6)}


def make_markets(coins: list[str], n: int = 2190) -> dict[str, pd.DataFrame]:
    """Independent synthetic markets on a shared 8h clock (offline demo / tests)."""
    out = {}
    for k, coin in enumerate(coins):
        seed, vol, fscale = _COIN_PROFILES.get(coin, (100 + k, 1.0 + 0.3 * k, 1.0 + 0.2 * k))
        df = make_market(n=n, seed=seed)
        rets = np.log(df["spot"]).diff().fillna(0) * vol
        base = {"BTC": 60_000, "ETH": 3_000, "SOL": 150}.get(coin, 100)
        spot = base * np.exp(rets.cumsum())
        df["funding"] = df["funding"] * fscale
        df["perp"] = spot * (df["perp"] / df["spot"])
        df["spot"] = spot
        df["ts"] = pd.date_range(end=pd.Timestamp.now("UTC").tz_localize(None).floor("8h"),
                                 periods=n, freq="8h")
        out[coin] = df
    return out
