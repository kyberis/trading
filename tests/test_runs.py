"""Custom, user-parametrized runs (the setup wizard's backend)."""

import time

import pytest

from arb.broker import UnsupportedModeError
from arb.config import Settings
from arb.runs import RunStore


@pytest.fixture
def s(tmp_path):
    return Settings(_env_file=None, db_path=tmp_path / "x.duckdb", coins=["BTC", "ETH", "SOL"])


def _wait_ready(store, run_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = store.get(run_id)
        if run.status != "pending":
            return run
        time.sleep(0.2)
    raise TimeoutError("run never finished")


def test_demo_run_computes_a_full_backtest(s):
    store = RunStore()
    run = store.create(s, "carry", "demo", "naive",
                       {"capital_usd": 5_000, "entry_apr": 0.10}, source="synthetic")
    done = _wait_ready(store, run.id)
    assert done.status == "ready", done.error
    res = done.result
    assert res["strategy"] == "carry" and res["mode"] == "demo"
    assert len(res["ts"]) == len(res["run"]["series"]["equity"])
    assert res["settings"]["capital"] == 5_000


def test_real_mode_is_refused_before_any_work_starts(s):
    store = RunStore()
    with pytest.raises(UnsupportedModeError):
        store.create(s, "carry", "real", "naive", {}, source="synthetic")
    assert store._runs == {}  # nothing was registered


def test_unknown_strategy_is_rejected(s):
    store = RunStore()
    with pytest.raises(ValueError, match="unknown strategy"):
        store.create(s, "nope", "demo", "naive", {}, source="synthetic")


def test_params_are_clamped_to_their_bounds(s):
    store = RunStore()
    run = store.create(s, "carry", "demo", "naive", {"max_positions": 99}, source="synthetic")
    assert run.params["max_positions"] == 3  # carry's ParamSpec caps it at 3
    _wait_ready(store, run.id)


def test_get_missing_run_returns_none():
    assert RunStore().get("missing") is None
