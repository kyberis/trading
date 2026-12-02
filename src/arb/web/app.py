"""Web server: setup wizard + custom runs + a comparison dashboard.

Runs the same way locally (`arb web`) and on Vercel (`api/index.py`), with one exception
noted below:

  GET  /                   setup wizard: strategy, demo/real mode, parameters
  GET  /run/{id}            one custom run's replay (local only, see below)
  GET  /resultados          every registered strategy, default params, side by side
  GET  /api/strategies      registry catalog the wizard renders forms from
  POST /api/runs             create a custom run (501 if mode='real' or on Vercel)
  GET  /api/runs/{id}        poll/fetch a custom run (202 while computing)
  GET  /api/health          is it up, how fresh are the /resultados results
  GET  /api/results         every strategy/model replayed over the full history (`arb update`)
  GET  /api/live            current prices and funding (cached for a minute)
  POST /api/update          rerun `arb update` (needs the admin token, or localhost)
  GET  /api/cron/update     same, for Vercel Cron (Authorization: Bearer <CRON_SECRET>)

Custom runs (`/`, `/run/{id}`) live in this process's memory (`arb.runs.RunStore`): they
need a server that stays up between requests, so on Vercel (no persistent memory across
invocations) they are refused and the wizard points at `/resultados` instead, which stays
fully stateless like before.
"""

from __future__ import annotations

import hmac
import logging
import os
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from arb.broker import UnsupportedModeError
from arb.config import Settings, get_settings
from arb.runs import RunStore
from arb.strategies import all_strategies

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
LIVE_TTL_S = 60
ON_VERCEL = bool(os.environ.get("VERCEL"))


class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.results_bytes: bytes | None = None
        self.results_mtime: float | None = None
        self.live: dict | None = None
        self.live_at = 0.0
        self.updating = False
        self.last_update: dict | None = None


class RunRequest(BaseModel):
    strategy: str
    mode: str = "demo"
    model: str = "ml"
    params: dict = {}


def create_app(settings: Settings | None = None, auto_update: bool | None = None,
               source: str = "exchange") -> FastAPI:
    """source='synthetic' serves demo results from generated markets (no exchange data)."""
    s = settings or get_settings()
    if source == "synthetic":
        s = s.model_copy(update={"results_path": s.results_path.with_name(
            "results_synthetic.json")})
    st = _State()
    if auto_update is None:
        auto_update = s.auto_update_minutes > 0 and not ON_VERCEL
    if s.results_url:
        auto_update = False  # results are produced elsewhere (GitHub Action)

    def run_update(trigger: str) -> dict:
        import pandas as pd

        from arb.results import update

        with st.lock:
            if st.updating:
                raise HTTPException(409, "Ya hay una actualización en curso.")
            st.updating = True
        t0 = time.time()
        try:
            res = update(s, source=source)
            st.last_update = {"ok": True, "at": res["generated_at"], "trigger": trigger,
                              "seconds": round(time.time() - t0, 1),
                              "data_until": res["data_until"]}
        except Exception as e:
            log.exception("update failed")
            st.last_update = {"ok": False, "error": repr(e)[:300], "trigger": trigger,
                              "at": pd.Timestamp.now("UTC").isoformat()}
        finally:
            st.updating = False
        return st.last_update

    def scheduler() -> None:
        # First run right away if there are no results yet (or they are old).
        while True:
            age = _results_age_minutes(s.results_path)
            if age is None or age >= s.auto_update_minutes:
                with suppress(HTTPException):
                    run_update("scheduler")
            time.sleep(60)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if auto_update:
            threading.Thread(target=scheduler, daemon=True, name="updater").start()
        yield

    run_store = RunStore()

    app = FastAPI(title="Crypto Strategy Lab", lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        """Setup wizard: pick a strategy, demo/real mode and parameters, then start a run."""
        return FileResponse(STATIC / "setup.html", headers={"Cache-Control": "no-cache"})

    @app.get("/run/{run_id}", include_in_schema=False)
    def run_page(run_id: str) -> FileResponse:
        return FileResponse(STATIC / "run.html", headers={"Cache-Control": "no-cache"})

    @app.get("/resultados", include_in_schema=False)
    def resultados_page() -> FileResponse:
        return FileResponse(STATIC / "resultados.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/strategies")
    def strategies() -> dict:
        return {"strategies": [d.to_dict() for d in all_strategies().values()]}

    @app.post("/api/runs")
    def create_run(body: RunRequest) -> dict:
        if ON_VERCEL:
            raise HTTPException(501, "Las simulaciones interactivas necesitan un servidor "
                                     "persistente: correlo localmente con `arb web`.")
        try:
            run = run_store.create(s, body.strategy, body.mode, body.model, body.params,
                                   source=source)
        except UnsupportedModeError as e:
            raise HTTPException(501, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"run_id": run.id}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> JSONResponse:
        run = run_store.get(run_id)
        if run is None:
            raise HTTPException(404, "Esta simulación no existe o expiró. Iniciá una nueva.")
        if run.status == "error":
            raise HTTPException(502, run.error or "La simulación falló.")
        if run.status == "pending":
            return JSONResponse({"status": "pending"}, status_code=202)
        return JSONResponse(run.result, headers={"Cache-Control": "no-cache"})

    @app.get("/api/health")
    def health() -> dict:
        age = None if s.results_url else _results_age_minutes(s.results_path)
        return {"ok": True, "results": bool(s.results_url) or age is not None,
                "results_age_minutes": None if age is None else round(age, 1),
                "updating": st.updating, "last_update": st.last_update,
                "auto_update_minutes": s.auto_update_minutes if auto_update else 0,
                "vercel": ON_VERCEL, "remote_results": bool(s.results_url)}

    def results_bytes() -> bytes | None:
        """The results document, from ARB_RESULTS_URL (cached a minute) or the local file."""
        if s.results_url:
            if st.results_bytes is None or time.time() - (st.results_mtime or 0) > LIVE_TTL_S:
                import httpx

                r = httpx.get(s.results_url, timeout=20, follow_redirects=True)
                r.raise_for_status()
                st.results_bytes, st.results_mtime = r.content, time.time()
            return st.results_bytes
        p = s.results_path
        if not p.exists():
            return None
        mtime = p.stat().st_mtime
        if st.results_mtime != mtime:
            st.results_bytes, st.results_mtime = p.read_bytes(), mtime
        return st.results_bytes

    @app.get("/api/results")
    def results() -> Response:
        try:
            body = results_bytes()
        except Exception as e:
            return JSONResponse({"error": f"No se pudieron leer los resultados: {e!r}"[:300]},
                                status_code=502)
        if body is None:
            msg = ("Todavía no hay resultados. Se están calculando (1-3 minutos)…"
                   if st.updating else "No hay resultados: corré `arb update`.")
            return JSONResponse({"error": msg, "updating": st.updating}, status_code=503)
        return Response(body, media_type="application/json",
                        headers={"Cache-Control": "no-cache"})

    @app.get("/api/live")
    def live() -> JSONResponse:
        from arb.results import live_snapshot

        if source == "synthetic":
            return JSONResponse({"error": "Modo demo: sin datos en vivo."}, status_code=404)
        if st.live is None or time.time() - st.live_at > LIVE_TTL_S:
            try:
                st.live, st.live_at = live_snapshot(s), time.time()
            except ImportError:
                # Slim deploy (Vercel) without ccxt: the snapshot taken by the last update.
                import json

                body = results_bytes()
                snap = json.loads(body).get("live") if body else None
                if not snap:
                    return JSONResponse({"error": "Sin datos en vivo."}, status_code=404)
                return JSONResponse(snap)
            except Exception as e:
                return JSONResponse({"error": repr(e)[:200]}, status_code=502)
        return JSONResponse(st.live, headers={"Cache-Control": f"max-age={LIVE_TTL_S}"})

    def authorize(request: Request, authorization: str | None) -> None:
        token = s.admin_token or os.environ.get("CRON_SECRET", "")
        if token:
            given = (authorization or "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(given, token):
                raise HTTPException(401, "Token inválido.")
        elif request.client is None or request.client.host not in ("127.0.0.1", "::1",
                                                                    "localhost", "testclient"):
            raise HTTPException(403, "Definí ARB_ADMIN_TOKEN para actualizar desde fuera de "
                                     "esta máquina.")

    @app.post("/api/update")
    def update_post(request: Request, authorization: str | None = Header(None)) -> dict:
        authorize(request, authorization)
        if ON_VERCEL:
            return run_update("api")
        # Locally: run in the background and let the page poll /api/health.
        with st.lock:
            if st.updating:
                raise HTTPException(409, "Ya hay una actualización en curso.")
        threading.Thread(target=lambda: _swallow(run_update, "api"), daemon=True).start()
        return {"started": True}

    @app.get("/api/cron/update", include_in_schema=False)
    def update_cron(request: Request, authorization: str | None = Header(None)) -> dict:
        authorize(request, authorization)
        return run_update("cron")

    return app


def _swallow(fn, *a) -> None:
    with suppress(HTTPException):
        fn(*a)


def _results_age_minutes(path: Path) -> float | None:
    if not path.exists():
        return None
    return (time.time() - path.stat().st_mtime) / 60
