"""Execution mode: how a run's fills are produced.

Two modes, chosen by the user when they start a run:

  demo  -> the existing `PortfolioEngine` simulates every fill locally, charging the
           configured taker fees + slippage (`Settings.fee_spot`/`fee_perp`/`slippage`).
           No network order is ever sent. This is what has always run here.
  real  -> would place real orders on the configured exchanges. Not built: sending real
           orders needs API-key handling, retries/idempotency, partial-fill and crash
           reconciliation, and hard capital caps — a separate, carefully reviewed effort
           given it risks real money. Selecting it is refused everywhere (API and UI).
"""

from __future__ import annotations

from enum import StrEnum


class BrokerMode(StrEnum):
    DEMO = "demo"
    REAL = "real"


SUPPORTED_MODES = (BrokerMode.DEMO,)


class UnsupportedModeError(ValueError):
    pass


def assert_supported(mode: BrokerMode | str) -> BrokerMode:
    """Raise unless the mode can actually run. Call this before starting any run."""
    try:
        m = BrokerMode(mode)
    except ValueError:
        raise UnsupportedModeError(f"modo desconocido {mode!r}") from None
    if m not in SUPPORTED_MODES:
        raise UnsupportedModeError(
            f"El modo {m.value!r} todavía no está implementado: ejecutar órdenes reales "
            "requiere su propio desarrollo y revisión (hay capital real en juego). Usá "
            "'demo'."
        )
    return m
