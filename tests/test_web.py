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
