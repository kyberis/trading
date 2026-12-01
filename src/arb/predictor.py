"""Online funding predictor used by the simulation, historical replay and live alike.

It reproduces the `walk_forward` schedule incrementally: rows are split into blocks of
`retrain_every`; the model for the block starting at t0 is trained only on rows whose
targets were fully observed before t0 (rows < t0 - horizon). Predicting row i therefore
never uses information after i, whether the dataframe holds the full history (replay) or
grows one bucket at a time (live).
"""

from __future__ import annotations

import lightgbm as lgb
import numpy as np
import pandas as pd

from arb.features import FEATURES, build_features, build_target
from arb.model import LGB_PARAMS, NaivePredictor


class OnlinePredictor:
    def __init__(self, kind: str, horizon: int, min_train: int = 500, retrain_every: int = 90):
        if kind not in ("ml", "naive"):
            raise ValueError(f"unknown model kind {kind!r}")
        self.kind = kind
        self.horizon = horizon
        self.min_train = min_train
        self.retrain_every = retrain_every
        self.start = max(min_train, 30)
        self._models: dict[int, lgb.LGBMRegressor | None] = {}
        self._feat_key: tuple | None = None
        self._X: pd.DataFrame | None = None
        self._y: pd.Series | None = None

    def warmup_rows(self) -> int:
        return 9 if self.kind == "naive" else self.start

    def predict_at(self, df: pd.DataFrame, i: int) -> float | None:
        """Prediction of mean funding per bucket over i+1..i+horizon, using rows <= i."""
        if self.kind == "naive":
            if i + 1 < NaivePredictor().window:
                return None
            v = df["funding"].iloc[i + 1 - NaivePredictor().window : i + 1].mean()
            return float(v)

        if i < self.start:
            return None
        self._ensure_features(df)
        t0 = self.start + (i - self.start) // self.retrain_every * self.retrain_every
        model = self._model_for(t0)
        if model is None:
            return None
        x = self._X.iloc[[i]]
        if x.isna().any(axis=None):
            return None
        return float(model.predict(x[FEATURES])[0])

    # ----------------------------------------------------------------------------------
    def _ensure_features(self, df: pd.DataFrame) -> None:
        key = (len(df), df["ts"].iloc[-1])
        if key != self._feat_key:
            self._X = build_features(df)
            self._y = build_target(df, self.horizon)
            self._feat_key = key

    def _model_for(self, t0: int) -> lgb.LGBMRegressor | None:
        if t0 not in self._models:
            train_end = t0 - self.horizon
            tr = self._X.iloc[:train_end].join(self._y.iloc[:train_end].rename("y")).dropna()
            if len(tr) < self.min_train // 2:
                self._models[t0] = None
            else:
                m = lgb.LGBMRegressor(**LGB_PARAMS)
                m.fit(tr[FEATURES], tr["y"])
                self._models[t0] = m
        return self._models[t0]


def predictions_series(df: pd.DataFrame, pred: OnlinePredictor) -> pd.Series:
    out = pd.Series(np.nan, index=df.index)
    for i in range(len(df)):
        v = pred.predict_at(df, i)
        if v is not None:
            out.iloc[i] = v
    return out
