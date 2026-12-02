"""Custom, user-parametrized runs: one strategy backtested with the knobs chosen in the
setup wizard, computed on demand and kept in memory for the session.

Only meaningful on a long-lived local server (`arb web`): a Vercel function has no memory
across invocations, so custom runs are a local-only feature; the deployed app keeps
serving the comparison page (`/resultados`, built by `arb update`) instead.
"""

from __future__ import annotations

import logging
import math
import secrets
import threading
import time
from dataclasses import dataclass, field

from arb.broker import assert_supported
from arb.config import Settings
from arb.strategies import get as get_strategy

log = logging.getLogger(__name__)

RUN_TTL_SECONDS = 2 * 3600  # evict runs nobody has looked at for 2h
MAX_RUNS = 20  # bound memory on a long-lived local server


@dataclass
class Run:
    id: str
    strategy: str
    mode: str
    params: dict
    created_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    status: str = "pending"  # pending | ready | error
    error: str | None = None
    result: dict | None = None


class RunStore:
    def __init__(self) -> None:
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()

    def create(self, settings: Settings, strategy: str, mode: str, model: str,
              params: dict, source: str = "exchange") -> Run:
        assert_supported(mode)  # raises UnsupportedModeError for anything but 'demo'
        strat_def = get_strategy(strategy)  # raises ValueError for unknown keys
        overrides = _validate_params(strat_def, params)
        overrides["strategy"] = strategy
        run_settings = settings.model_copy(update=overrides)
        run = Run(id=secrets.token_urlsafe(8), strategy=strategy, mode=mode, params=overrides)
        with self._lock:
            self._evict_old()
            self._runs[run.id] = run
        threading.Thread(target=self._compute, args=(run, run_settings, model, source),
                         daemon=True).start()
        return run

    def get(self, run_id: str) -> Run | None:
        with self._lock:
            run = self._runs.get(run_id)
            if run:
                run.last_seen = time.time()
            return run

    def _evict_old(self) -> None:
        now = time.time()
        stale = [rid for rid, r in self._runs.items() if now - r.last_seen > RUN_TTL_SECONDS]
        for rid in stale:
            del self._runs[rid]
        if len(self._runs) >= MAX_RUNS:
            oldest = min(self._runs.values(), key=lambda r: r.last_seen)
            del self._runs[oldest.id]

    def _compute(self, run: Run, settings: Settings, model: str, source: str) -> None:
        import pandas as pd

        from arb.results import _pack_run
        from arb.sim import Simulation, load_datasets

        try:
            data = load_datasets(settings, source)
            empty = [c for c, df in data.items() if df.empty]
            if empty:
                raise RuntimeError(f"Sin datos para {empty}. Corré `arb collect` primero.")
            sim = Simulation(settings, data, model=model, strategy=run.strategy)
            packed = _pack_run(sim, list(data))
            run.result = {
                "run_id": run.id, "strategy": run.strategy, "mode": run.mode,
                "model": sim.model, "coins": list(data),
                "generated_at": pd.Timestamp.now("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
                "ts": [t.strftime("%Y-%m-%dT%H:%M") for t in sim.timeline],
                "price": {c: [_round(data[c]["spot"].iloc[sim._pos[c][t]])
                              for t in sim.timeline] for c in data},
                "settings": _settings_view(settings),
                "run": packed,
            }
            run.status = "ready"
        except Exception as e:  # surfaced to the user via /api/runs/{id}, not swallowed
            log.exception("run %s failed", run.id)
            run.status, run.error = "error", str(e)[:300]


def _round(v) -> float | None:
    v = float(v)
    return round(v, 4) if math.isfinite(v) else None


def _settings_view(s: Settings) -> dict:
    return {
        "capital": s.capital_usd, "entry_apr": s.entry_apr, "exit_apr": s.exit_apr,
        "sma_days": s.trend_sma_days, "target_vol": s.trend_target_vol,
        "max_positions": s.max_positions, "leverage": s.perp_leverage,
        "fee_spot": s.fee_spot, "fee_perp": s.fee_perp, "slippage": s.slippage,
        "bucket_hours": s.funding_interval_hours,
        "max_drawdown": s.max_drawdown if s.strategy == "carry" else s.trend_max_drawdown,
    }


def _validate_params(strat_def, params: dict) -> dict:
    """Map {settings_field: value} to Settings overrides, clamped to each ParamSpec's
    bounds. Unknown fields are ignored rather than failing the whole run."""
    out: dict = {}
    by_field = {p.settings_field: p for p in strat_def.params}
    for key, value in params.items():
        spec = by_field.get(key)
        if spec is None:
            continue
        if spec.kind in ("number", "percent"):
            v = float(value)
            if spec.min is not None:
                v = max(v, spec.min)
            if spec.max is not None:
                v = min(v, spec.max)
            out[key] = v
        elif spec.kind == "select":
            out[key] = value if value in spec.options else spec.default
    return out
