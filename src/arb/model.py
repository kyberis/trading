"""Funding-rate predictors.

The model answers one question: "what is the average funding I will collect over the next
H periods if I open now?". The strategy compares that to costs and thresholds.

`walk_forward` produces strictly out-of-sample predictions: at each retrain point the model
only sees rows whose *targets* were fully observed before that point (no leakage).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from arb.features import FEATURES, build_features, build_target


class NaivePredictor:
    """Baseline: recent average funding persists. The ML model must beat this."""

    def __init__(self, window: int = 9):
        self.window = window

    def predict_series(self, df: pd.DataFrame, horizon: int) -> pd.Series:
        return df["funding"].rolling(self.window).mean()


LGB_PARAMS = dict(
    objective="huber",  # robust to funding spikes
    learning_rate=0.03,
    num_leaves=15,
    min_child_samples=40,
    subsample=0.8,
    subsample_freq=1,
    colsample_bytree=0.8,
    reg_lambda=1.0,
    n_estimators=300,
    verbose=-1,
)


@dataclass
class WalkForwardResult:
    predictions: pd.Series
    mae_model: float
    mae_naive: float
    hit_rate_model: float  # sign accuracy vs realized target
    hit_rate_naive: float


def walk_forward(
    df: pd.DataFrame,
    horizon: int,
    min_train: int = 500,
    retrain_every: int = 90,
) -> WalkForwardResult:
    X = build_features(df)
    y = build_target(df, horizon)
    preds = pd.Series(np.nan, index=df.index)

    start = max(min_train, 30)
    for t0 in range(start, len(df), retrain_every):
        # Targets of row i need rows up to i+horizon, so the last usable training row is
        # t0 - horizon - 1 if we are standing at t0.
        train_end = t0 - horizon
        tr = X.iloc[:train_end].join(y.iloc[:train_end].rename("y")).dropna()
        if len(tr) < min_train // 2:
            continue
        model = lgb.LGBMRegressor(**LGB_PARAMS)
        model.fit(tr[FEATURES], tr["y"])
        te = X.iloc[t0 : t0 + retrain_every].dropna()
        if not te.empty:
            preds.loc[te.index] = model.predict(te[FEATURES])

    naive = NaivePredictor().predict_series(df, horizon)
    mask = preds.notna() & y.notna() & naive.notna()
    yt, pm, pn = y[mask], preds[mask], naive[mask]
    return WalkForwardResult(
        predictions=preds,
        mae_model=float((yt - pm).abs().mean()),
        mae_naive=float((yt - pn).abs().mean()),
        hit_rate_model=float((np.sign(yt) == np.sign(pm)).mean()),
        hit_rate_naive=float((np.sign(yt) == np.sign(pn)).mean()),
    )


class FundingModel:
    """Production model: trained on all history, used by the paper/live loop."""

    def __init__(self, booster: lgb.Booster):
        self.booster = booster

    @classmethod
    def train(cls, df: pd.DataFrame, horizon: int) -> FundingModel:
        X = build_features(df)
        y = build_target(df, horizon)
        tr = X.join(y.rename("y")).dropna()
        model = lgb.LGBMRegressor(**LGB_PARAMS)
        model.fit(tr[FEATURES], tr["y"])
        return cls(model.booster_)

    def predict_latest(self, df: pd.DataFrame) -> float:
        X = build_features(df).dropna()
        return float(self.booster.predict(X[FEATURES].iloc[[-1]])[0])

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.booster.save_model(str(path))

    @classmethod
    def load(cls, path: Path) -> FundingModel:
        return cls(lgb.Booster(model_file=str(path)))
