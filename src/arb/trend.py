"""Trend-following signals (long-only, spot): hold a coin while its price is above its
moving average, sized so each coin targets the same annualized volatility.

Every value at row t uses only closes up to t. The engine trades on the NEXT step's
prices relative to the signal, exactly like the carry side.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from arb.config import Settings


def trend_signals(df: pd.DataFrame, settings: Settings, n_coins: int) -> pd.DataFrame:
    """Columns: long (bool), weight (fraction of equity), sma, dist (price/sma - 1), vol."""
    per_day = 24 / settings.funding_interval_hours
    sma_n = int(settings.trend_sma_days * per_day)
    vol_n = int(settings.trend_vol_days * per_day)
    px = df["spot"].astype(float)
    sma = px.rolling(sma_n).mean()
    vol = np.log(px).diff().rolling(vol_n).std() * np.sqrt(settings.periods_per_year)
    ready = sma.notna() & vol.notna() & (vol > 0)
    long = ready & (px > sma)
    size = (settings.trend_target_vol / vol).clip(upper=1.0) / n_coins
    return pd.DataFrame({
        "ready": ready,
        "long": long,
        "weight": size.where(long, 0.0).fillna(0.0),
        "sma": sma,
        "dist": px / sma - 1,
        "vol": vol,
    }, index=df.index)
