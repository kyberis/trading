"""Metadata for the funding-carry strategy. Math lives in `arb.strategy`."""

from __future__ import annotations

from arb.strategies.base import ParamSpec, StrategyDef, register

CARRY = register(StrategyDef(
    key="carry",
    label="Carry (funding)",
    description="Spot largo + corto del perpetuo por el mismo nocional: cobra funding. "
                 "Riesgo de precio casi nulo.",
    params=[
        ParamSpec("capital_usd", "Capital inicial (USD)", "number", 10_000, 100, 1_000_000, 100),
        ParamSpec("entry_apr", "APR de entrada", "percent", 0.15, 0.0, 2.0, 0.01,
                   help="Entra a una moneda si el funding anualizado predicho supera esto."),
        ParamSpec("exit_apr", "APR de salida", "percent", 0.05, 0.0, 2.0, 0.01,
                   help="Sale si el APR predicho cae debajo de esto (histéresis)."),
        ParamSpec("max_positions", "Monedas simultáneas", "number", 2, 1, 3, 1),
        ParamSpec("switch_margin_apr", "Margen para rotar", "percent", 0.15, 0.0, 1.0, 0.01,
                   help="Cuánto mejor (en APR) tiene que ser una candidata para desplazar a "
                        "la posición más floja."),
        ParamSpec("perp_leverage", "Apalancamiento del perp", "number", 2.0, 1.0, 5.0, 0.5),
        ParamSpec("model", "Modelo de predicción", "select", "ml", options=("ml", "naive")),
    ],
))
