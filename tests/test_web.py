"""API of the stateless web server (synthetic results, no network)."""

import warnings

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from arb.config import Settings
from arb.results import update
from arb.web.app import create_app


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("web")
    s = Settings(_env_file=None, results_path=tmp / "results.json", db_path=tmp / "x.duckdb")
    res = update(s, source="synthetic")
    return s, res


def test_results_shape(built):
    _, res = built
    n = len(res["ts"])
    assert n > 100 and set(res["coins"]) == {"BTC", "ETH", "SOL"}
    assert {"carry/ml", "carry/naive", "trend/ml", "combined/ml", "combined/naive"} <= set(
        res["runs"])
    for run in res["runs"].values():
        assert all(len(v) == n for v in run["series"].values())
        for c in res["coins"]:
            assert all(len(v) == n for v in run["coins"][c].values())
        assert all(0 <= t["i"] < n for t in run["trades"])
        assert run["series"]["equity"][-1] == pytest.approx(run["stats"]["equity"], abs=0.01)


def test_endpoints(built):
    s, _ = built
    with TestClient(create_app(s, auto_update=False)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        h = client.get("/api/health").json()
        assert h["ok"] and h["results"] and not h["updating"]
        r = client.get("/api/results")
        assert r.status_code == 200 and r.json()["synthetic"] is True


def test_missing_results(tmp_path):
    s = Settings(_env_file=None, results_path=tmp_path / "none.json")
    with TestClient(create_app(s, auto_update=False)) as client:
        r = client.get("/api/results")
        assert r.status_code == 503 and "arb update" in r.json()["error"]


def test_update_needs_token(tmp_path):
    s = Settings(_env_file=None, results_path=tmp_path / "r.json", admin_token="secret")
    with TestClient(create_app(s, auto_update=False)) as client:
        assert client.post("/api/update").status_code == 401
        assert client.get("/api/cron/update",
                          headers={"Authorization": "Bearer nope"}).status_code == 401


# --- setup wizard / custom runs / comparison page --------------------------------------
def test_pages_and_strategy_catalog(built):
    s, _ = built
    with TestClient(create_app(s, auto_update=False)) as client:
        assert client.get("/").status_code == 200  # setup wizard
        assert client.get("/resultados").status_code == 200
        assert client.get("/run/whatever-id").status_code == 200  # shell page; data loads via JS
        cat = client.get("/api/strategies").json()["strategies"]
        assert {d["key"] for d in cat} == {"carry", "trend", "combined"}
        carry = next(d for d in cat if d["key"] == "carry")
        assert any(p["field"] == "entry_apr" for p in carry["params"])


def test_create_and_poll_a_custom_run(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "x.duckdb", coins=["BTC", "ETH", "SOL"])
    with TestClient(create_app(s, auto_update=False, source="synthetic")) as client:
        r = client.post("/api/runs", json={"strategy": "trend", "mode": "demo", "model": "ml",
                                           "params": {"capital_usd": 2_000}})
        assert r.status_code == 200
        run_id = r.json()["run_id"]
        for _ in range(300):
            r = client.get(f"/api/runs/{run_id}")
            if r.status_code != 202:
                break
            import time

            time.sleep(0.2)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["strategy"] == "trend" and body["settings"]["capital"] == 2_000
        assert len(body["ts"]) == len(body["run"]["series"]["equity"])


def test_create_run_rejects_real_mode(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "x.duckdb")
    with TestClient(create_app(s, auto_update=False, source="synthetic")) as client:
        r = client.post("/api/runs", json={"strategy": "carry", "mode": "real"})
        assert r.status_code == 501


def test_missing_run_is_404(tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "x.duckdb")
    with TestClient(create_app(s, auto_update=False, source="synthetic")) as client:
        assert client.get("/api/runs/does-not-exist").status_code == 404


def test_runs_are_disabled_on_vercel(tmp_path, monkeypatch):
    import arb.web.app as appmod

    monkeypatch.setattr(appmod, "ON_VERCEL", True)
    s = Settings(_env_file=None, db_path=tmp_path / "x.duckdb")
    with TestClient(appmod.create_app(s, auto_update=False, source="synthetic")) as client:
        r = client.post("/api/runs", json={"strategy": "carry", "mode": "demo"})
        assert r.status_code == 501
