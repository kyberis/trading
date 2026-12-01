"""Feature engineering. Every feature at row t uses only information available at t."""

from __future__ import annotations

import numpy as np
import pandas as pd

FEATURES = [
    "f_lag0", "f_lag1", "f_lag2", "f_lag3", "f_lag4", "f_lag5",
    "f_mean3", "f_mean9", "f_mean21", "f_std9", "f_pos_share21",
    "basis", "basis_chg3", "ret3", "ret9", "vol21",
]


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    """df columns: ts, funding, spot, perp (one row per funding period)."""
    out = pd.DataFrame(index=df.index)
    f = df["funding"]
    for k in range(6):
        out[f"f_lag{k}"] = f.shift(k)
    out["f_mean3"] = f.rolling(3).mean()
    out["f_mean9"] = f.rolling(9).mean()
    out["f_mean21"] = f.rolling(21).mean()
    out["f_std9"] = f.rolling(9).std()
    out["f_pos_share21"] = (f > 0).rolling(21).mean()
    out["basis"] = df["perp"] / df["spot"] - 1
    out["basis_chg3"] = out["basis"] - out["basis"].shift(3)
    logret = np.log(df["spot"]).diff()
    out["ret3"] = logret.rolling(3).sum()
    out["ret9"] = logret.rolling(9).sum()
    out["vol21"] = logret.rolling(21).std()
    return out[FEATURES]


def build_target(df: pd.DataFrame, horizon: int) -> pd.Series:
    """Mean funding over the NEXT `horizon` periods (t+1 .. t+horizon)."""
    f = df["funding"]
    return f[::-1].rolling(horizon).mean()[::-1].shift(-1)
