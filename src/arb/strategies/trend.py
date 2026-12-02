"""Metadata for the trend-following strategy. Math lives in `arb.trend`."""

from __future__ import annotations

from arb.strategies.base import ParamSpec, StrategyDef, register

TREND = register(StrategyDef(
    key="trend",
    label="Tendencia",
    description="Spot largo mientras el precio está sobre su media móvil; si no, en USDT. "
                 "Riesgo de precio alto.",
    params=[
        ParamSpec("capital_usd", "Capital inicial (USD)", "number", 10_000, 100, 1_000_000, 100),
        ParamSpec("trend_sma_days", "Media móvil (días)", "number", 50, 5, 200, 5),
        ParamSpec("trend_target_vol", "Volatilidad objetivo anual", "percent", 0.40, 0.05, 1.5,
                   0.05, help="Cada moneda se dimensiona para apuntar a esta volatilidad."),
        ParamSpec("trend_max_drawdown", "Corte por drawdown", "percent", 0.45, 0.05, 0.9, 0.05,
                   help="Detiene todo si la caída desde el máximo supera esto."),
    ],
))
