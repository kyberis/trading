"""Strategy registry: the extension point for adding new strategies.

A `StrategyDef` is pure metadata — label, description and the parameters a user can tune
from the web setup wizard. The decision math itself still lives in `arb.strategy`
(`FundingCarryStrategy`) and `arb.trend` (`trend_signals`), driven through
`PortfolioEngine` by `Settings.strategy`. To add a new strategy that fits that model
(price-neutral carry, directional trend, or a mix of both), create a module next to
`carry.py` defining a `StrategyDef` and call `register()` on it, then import that module
from `__init__.py`. It will automatically show up in the setup wizard, the `/resultados`
comparison page and `arb strategies` — nothing else needs to change.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ParamSpec:
    """One tunable knob, rendered as a form field by the setup wizard.

    `settings_field` is the `arb.config.Settings` field this overrides
    (`settings.model_copy(update={settings_field: value})`).
    """

    settings_field: str
    label: str
    kind: str  # 'number' | 'percent' | 'select'
    default: float | str
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: tuple[str, ...] = ()
    help: str = ""

    def to_dict(self) -> dict:
        return {
            "field": self.settings_field, "label": self.label, "kind": self.kind,
            "default": self.default, "min": self.min, "max": self.max, "step": self.step,
            "options": list(self.options), "help": self.help,
        }


@dataclass(frozen=True)
class StrategyDef:
    key: str
    label: str
    description: str
    params: list[ParamSpec]

    def to_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "description": self.description,
                "params": [p.to_dict() for p in self.params]}


_REGISTRY: dict[str, StrategyDef] = {}


def register(strategy: StrategyDef) -> StrategyDef:
    _REGISTRY[strategy.key] = strategy
    return strategy


def all_strategies() -> dict[str, StrategyDef]:
    return dict(_REGISTRY)


def get(key: str) -> StrategyDef:
    try:
        return _REGISTRY[key]
    except KeyError:
        raise ValueError(f"unknown strategy {key!r}; choices: {', '.join(_REGISTRY)}") from None
