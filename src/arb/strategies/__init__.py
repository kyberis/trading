"""Strategy registry. Importing this package registers every built-in strategy.

To add a new one: create a module here with a `StrategyDef` (see `base.py`) and
`register()` it, then import that module below.
"""

from __future__ import annotations

from arb.strategies import carry, combined, trend  # noqa: F401  (populate the registry)
from arb.strategies.base import ParamSpec, StrategyDef, all_strategies, get, register

__all__ = ["ParamSpec", "StrategyDef", "all_strategies", "get", "register"]
