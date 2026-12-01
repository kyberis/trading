"""Web dashboard: watch the model replay history and then trade live (paper only)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from arb.config import Settings
from arb.portfolio import STRATEGIES
from arb.sim import SimRunner

STATIC = Path(__file__).parent / "static"


class Control(BaseModel):
    action: str  # play | pause | step | reset | skip
    speed: float | None = None
    model: str | None = None
    start: str | None = None
    strategy: str | None = None


def create_app(settings: Settings, source: str = "exchange", model: str | None = None,
               start: str | None = None, speed: float = 20.0,
               strategy: str | None = None) -> FastAPI:
    runner = SimRunner(settings, source=source, model=model, start=start, speed=speed,
                       strategy=strategy)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        runner.start()
        yield
        runner.stop()

    app = FastAPI(title="funding-arb", lifespan=lifespan)
    app.state.runner = runner
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    def state(since: int = 0) -> JSONResponse:
        return JSONResponse(_clean(runner.snapshot(since)))

    @app.post("/api/control")
    def control(c: Control) -> dict:
        if c.model and c.model not in ("ml", "naive"):
            return {"ok": False, "error": "model debe ser 'ml' o 'naive'"}
        if c.strategy and c.strategy not in STRATEGIES:
            return {"ok": False, "error": f"strategy debe ser una de {STRATEGIES}"}
        # start: None keeps the previous value, "" clears it.
        runner.control(c.action, speed=c.speed, model=c.model, start=c.start,
                       strategy=c.strategy)
        return {"ok": True}

    return app


def _clean(o):
    """JSON can't carry NaN/inf."""
    if isinstance(o, float):
        return o if o == o and abs(o) != float("inf") else None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [_clean(v) for v in o]
    return o
