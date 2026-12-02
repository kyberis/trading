"""Strategy registry: the extension point other tests/web code rely on."""

import pytest

from arb.strategies import all_strategies, get
from arb.strategies.base import ParamSpec, StrategyDef, register


def test_builtin_strategies_are_registered():
    reg = all_strategies()
    assert set(reg) == {"carry", "trend", "combined"}
    for key, d in reg.items():
        assert d.key == key
        assert d.label and d.description
        assert all(isinstance(p, ParamSpec) for p in d.params)


def test_get_unknown_strategy_raises():
    with pytest.raises(ValueError, match="unknown strategy"):
        get("not-a-strategy")


def test_param_to_dict_matches_settings_field():
    carry = get("carry")
    fields = {p["field"] for p in carry.to_dict()["params"]}
    assert "entry_apr" in fields and "capital_usd" in fields


def test_new_strategy_can_be_registered_without_touching_existing_ones():
    before = set(all_strategies())
    register(StrategyDef(key="_test_extra", label="Extra", description="d", params=[]))
    try:
        assert all_strategies().keys() >= before | {"_test_extra"}
    finally:
        from arb.strategies import base

        del base._REGISTRY["_test_extra"]
