"""`arb doctor`: end-to-end health check. Run it after installing or changing the config.

Each check prints OK / AVISO / FALLA with a hint on how to fix it. Exit code is 1 when any
check fails, so it can gate a deploy or a cron job.
"""

from __future__ import annotations

import importlib
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from arb.config import Settings

OK, WARN, FAIL, SKIP = "OK", "AVISO", "FALLA", "SALTEADO"


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""
    hint: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, status: str, detail: str = "", hint: str = "") -> Check:
        c = Check(name, status, detail, hint)
        self.checks.append(c)
        return c

    @property
    def failed(self) -> bool:
        return any(c.status == FAIL for c in self.checks)


def run(settings: Settings, offline: bool = False,
        echo: Callable[[str], None] = print) -> Report:
    rep = Report()
    steps: list[tuple[str, Callable[[Settings, Report], None]]] = [
        ("1. Entorno", _python_and_deps),
        ("2. Configuración", _config),
        ("3. Motor (simulación offline)", _engine_smoke),
        ("4. Dashboard web", _web_smoke),
        ("5. Datos locales", _data),
    ]
    if not offline:
        steps += [("6. Exchanges en vivo", _exchanges), ("7. Alertas", _alerts)]
    for title, fn in steps:
        echo(f"\n{title}")
        start = len(rep.checks)
        try:
            fn(settings, rep)
        except Exception as e:  # a crashing check is itself a failure
            rep.add(title, FAIL, repr(e), "Corré con -v para ver el detalle.")
        for c in rep.checks[start:]:
            mark = {"OK": "✔", "AVISO": "!", "FALLA": "✖", "SALTEADO": "-"}[c.status]
            echo(f"  {mark} [{c.status}] {c.name}" + (f": {c.detail}" if c.detail else ""))
            if c.hint and c.status in (WARN, FAIL):
                echo(f"      → {c.hint}")
    n = {s: sum(c.status == s for c in rep.checks) for s in (OK, WARN, FAIL, SKIP)}
    verdict = "TODO EN ORDEN" if not rep.failed else "HAY PROBLEMAS"
    echo(f"\nResultado: {verdict} — {n[OK]} ok, {n[WARN]} avisos, {n[FAIL]} fallas"
         + (f", {n[SKIP]} salteados" if n[SKIP] else ""))
    return rep


# --- checks -------------------------------------------------------------------------------
def _python_and_deps(s: Settings, rep: Report) -> None:
    v = sys.version_info
    rep.add("Python", OK if v >= (3, 11) else FAIL, f"{v.major}.{v.minor}.{v.micro}",
            "Instalá Python 3.11 o más nuevo.")
    for mod in ("ccxt", "pandas", "numpy", "duckdb", "lightgbm", "fastapi", "uvicorn",
                "pydantic_settings", "httpx"):
        try:
            m = importlib.import_module(mod)
            rep.add(f"paquete {mod}", OK, getattr(m, "__version__", ""))
        except Exception as e:
            rep.add(f"paquete {mod}", FAIL, repr(e), 'Corré: pip install -e ".[dev]"')


def _config(s: Settings, rep: Report) -> None:
    from arb.portfolio import STRATEGIES

    rep.add("ARB_PAPER", OK if s.paper else FAIL, str(s.paper),
            "La ejecución real no existe: dejá ARB_PAPER=true.")
    rep.add("ARB_STRATEGY", OK if s.strategy in STRATEGIES else FAIL, s.strategy,
            f"Usá uno de {', '.join(STRATEGIES)}.")
    rep.add("ARB_MODEL", OK if s.model in ("ml", "naive") else FAIL, s.model,
            "Usá 'ml' o 'naive'.")
    rep.add("ARB_COINS", OK if s.coins else FAIL, ", ".join(s.coins),
            'Ejemplo: ARB_COINS=["BTC","ETH","SOL"]')
    rep.add("Umbrales carry", OK if s.entry_apr > s.exit_apr else FAIL,
            f"entrada {s.entry_apr:.0%} / salida {s.exit_apr:.0%}",
            "ARB_ENTRY_APR tiene que ser mayor que ARB_EXIT_APR (histéresis).")
    rep.add("Capital", OK if s.capital_usd > 0 else FAIL, f"{s.capital_usd:,.2f} USD",
            "ARB_CAPITAL_USD tiene que ser > 0.")
    per_usd = s.capital_per_notional + s.fee_spot + s.fee_perp + 2 * s.slippage
    slot = s.capital_usd / (s.max_positions * per_usd)
    if s.strategy in ("carry", "combined"):
        rep.add("Tamaño por posición de carry",
                OK if slot >= s.min_notional_usd else FAIL,
                f"~{slot:,.2f} USD (mínimo {s.min_notional_usd:,.2f})",
                "Subí ARB_CAPITAL_USD, bajá ARB_MAX_POSITIONS o ARB_MIN_NOTIONAL_USD.")
        need = s.round_trip_cost / s.min_hold_periods * s.periods_per_year
        eff = max(need, s.entry_apr)
        rep.add("APR mínimo efectivo para entrar en carry", OK if eff < 0.30 else WARN,
                f"{eff:.1%} (costos ida y vuelta {s.round_trip_cost:.2%})",
                "Con estas comisiones el carry casi nunca entra: revisá ARB_FEE_*.")
    if s.strategy in ("trend", "combined"):
        rep.add("Corte por drawdown (tendencia)",
                OK if 0.15 <= s.trend_max_drawdown <= 0.6 else WARN,
                f"{s.trend_max_drawdown:.0%}",
                "En 2 años la tendencia tuvo caídas de ~26%: un corte menor la detiene.")
    if s.kill_switch_file.exists():
        rep.add("Kill switch", WARN, f"existe '{s.kill_switch_file}'",
                "Borralo para volver a operar: rm KILL")
    else:
        rep.add("Kill switch", OK, "inactivo")


def _engine_smoke(s: Settings, rep: Report) -> None:
    from arb.sim import Simulation
    from arb.synthetic import make_markets

    for strat in ("carry", "trend", "combined"):
        t0 = time.time()
        sim = Simulation(s, make_markets(s.coins, n=400), model="naive", strategy=strat)
        sim.run_all()
        st = sim.stats()
        recon = (s.capital_usd + st["funding_pnl"] + st["basis_pnl"] + st["trend_pnl"]
                 - st["costs"])
        good = abs(st["equity"] - recon) < 1e-6 * max(1.0, s.capital_usd)
        rep.add(f"simulación sintética '{strat}'", OK if good else FAIL,
                f"{len(sim.trades)} operaciones, equity {st['equity']:,.2f}, "
                f"{time.time() - t0:.1f}s",
                "El equity no cuadra con funding + basis + tendencia − costos: bug en el motor.")


def _web_smoke(s: Settings, rep: Report) -> None:
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from fastapi.testclient import TestClient

    import tempfile

    from arb.results import update
    from arb.web.app import create_app

    with tempfile.TemporaryDirectory() as tmp:
        demo = s.model_copy(update={"results_path": Path(tmp) / "results.json"})
        update(demo, source="synthetic")
        app = create_app(demo, auto_update=False)
        with TestClient(app) as client:
            for path in ("/", "/static/vendor/chart.umd.js", "/static/app.js", "/api/health",
                         "/api/results"):
                r = client.get(path)
                rep.add(f"GET {path}", OK if r.status_code == 200 else FAIL,
                        str(r.status_code), "Reinstalá el paquete (faltan archivos estáticos).")
            runs = client.get("/api/results").json().get("runs", {})
            rep.add("resultados de las 3 estrategias", OK if len(runs) >= 3 else FAIL,
                    ", ".join(runs), "El cálculo de resultados no generó todas las corridas.")


def _data(s: Settings, rep: Report) -> None:
    from arb.exchange import venue_key
    from arb.storage import Store

    if not s.db_path.exists():
        rep.add("base de datos", FAIL, f"no existe {s.db_path}",
                "Corré: arb collect   (baja ~2 años, 3-4 minutos)")
        return
    try:
        store = Store(s.db_path)
    except Exception as e:
        msg = str(e)
        if "lock" in msg.lower():
            rep.add("base de datos", WARN, "en uso por otro proceso",
                    "Hay un `arb web` o `arb paper` corriendo; frenalo para revisar los datos.")
        else:
            rep.add("base de datos", FAIL, msg[:120], "Borrá data/arb.duckdb y corré arb collect.")
        return
    try:
        now = pd.Timestamp.now("UTC").tz_localize(None)
        for c in s.coins:
            df = store.load_dataset(venue_key(s), c, s.funding_interval_hours)
            if df.empty:
                rep.add(f"datos {c}", FAIL, "vacío", "Corré: arb collect")
                continue
            age_h = (now - df["ts"].max()).total_seconds() / 3600
            days = (df["ts"].max() - df["ts"].min()).days
            gaps = int((df["ts"].diff().dropna() > pd.Timedelta(hours=s.funding_interval_hours))
                       .sum())
            status = OK
            if age_h > 3 * s.funding_interval_hours:
                status = WARN
            if len(df) < s.min_train:
                status = FAIL
            rep.add(f"datos {c}", status,
                    f"{len(df)} buckets, {days} días, último hace {age_h:.0f}h, {gaps} huecos",
                    "Pocos datos para el modelo ML (mín. ARB_MIN_TRAIN) o desactualizados: "
                    "corré arb collect.")
    finally:
        store.con.close()


def _exchanges(s: Settings, rep: Report) -> None:
    from arb.exchange import Exchange

    ex = Exchange(s)
    for client in (ex.spot, ex.perp):
        client.timeout = 15_000
    for c in s.coins:
        try:
            sq, pq = ex.quotes(c)
            basis = pq.mid / sq.mid - 1
            rep.add(f"precios {c}", OK if abs(basis) < 0.02 else WARN,
                    f"spot {sq.mid:,.2f} ({s.spot_exchange}) / perp {pq.mid:,.2f} "
                    f"({s.perp_exchange}), basis {basis:+.3%}",
                    "Basis > 2%: revisá que ARB_SPOT_QUOTE / ARB_PERP_QUOTE sean correctos.")
        except Exception as e:
            rep.add(f"precios {c}", FAIL, _short(e), _net_hint(e))
            continue
        try:
            fr = ex.current_funding(c)
            rep.add(f"funding {c}", OK, f"{fr['rate']:.5%} cada {fr['interval_hours']:.0f}h "
                    f"(≈ {fr['apr']:.1%} anual)")
        except Exception as e:
            rep.add(f"funding {c}", FAIL, _short(e), _net_hint(e))


def _alerts(s: Settings, rep: Report) -> None:
    if not (s.telegram_token and s.telegram_chat_id):
        rep.add("Telegram", SKIP, "no configurado (opcional)")
        return
    import httpx

    try:
        r = httpx.get(f"https://api.telegram.org/bot{s.telegram_token}/getMe", timeout=10)
        ok = r.status_code == 200 and r.json().get("ok")
        rep.add("Telegram", OK if ok else FAIL, "bot válido" if ok else f"HTTP {r.status_code}",
                "Revisá ARB_TELEGRAM_TOKEN.")
    except Exception as e:
        rep.add("Telegram", FAIL, _short(e), "Sin conexión a api.telegram.org.")


def _short(e: Exception) -> str:
    return (type(e).__name__ + ": " + str(e))[:160]


def _net_hint(e: Exception) -> str:
    m = str(e)
    if "restricted location" in m or "451" in m or "country" in m:
        return "El exchange bloquea tu región: cambiá ARB_SPOT_EXCHANGE / ARB_PERP_EXCHANGE."
    if "429" in m:
        return "Límite de requests: esperá un minuto y reintentá."
    return "Revisá la conexión a internet / firewall hacia el exchange."
