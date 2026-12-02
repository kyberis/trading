"""Metadata for the combined strategy. Math lives in `arb.portfolio.PortfolioEngine`."""

from __future__ import annotations

from arb.strategies.base import ParamSpec, StrategyDef, register

COMBINED = register(StrategyDef(
    key="combined",
    label="Combinada",
    description="La tendencia tiene prioridad sobre el capital; lo que no usa corre el carry. "
                 "Si la tendencia necesita caja, cierra los carry más flojos.",
    params=[
        ParamSpec("capital_usd", "Capital inicial (USD)", "number", 10_000, 100, 1_000_000, 100),
        ParamSpec("entry_apr", "APR de entrada (carry)", "percent", 0.15, 0.0, 2.0, 0.01),
        ParamSpec("exit_apr", "APR de salida (carry)", "percent", 0.05, 0.0, 2.0, 0.01),
        ParamSpec("max_positions", "Monedas simultáneas (carry)", "number", 2, 1, 3, 1),
        ParamSpec("trend_sma_days", "Media móvil (días)", "number", 50, 5, 200, 5),
        ParamSpec("trend_target_vol", "Volatilidad objetivo anual", "percent", 0.40, 0.05, 1.5,
                   0.05),
        ParamSpec("trend_max_drawdown", "Corte por drawdown", "percent", 0.45, 0.05, 0.9, 0.05),
        ParamSpec("model", "Modelo de predicción (carry)", "select", "ml",
                   options=("ml", "naive")),
    ],
))
