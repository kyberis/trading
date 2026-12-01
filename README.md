# funding-arb

Arbitraje de **funding rate** en cripto sobre **varias monedas (BTC, ETH, SOL)**: compra spot +
short del perpetuo por el mismo nocional. La posición queda neutral al precio y cobra el funding
que pagan los longs. Un modelo (LightGBM walk-forward, o un baseline naive) predice el funding
medio de la próxima semana para cada moneda y el motor de portafolio **elige en cuáles entrar,
cuándo salir y cuándo rotar** de una a otra.

Incluye un **dashboard web** para ver al modelo operar: primero reproduce 2 años de historia
real bucket a bucket (8h) y, al llegar al presente, sigue en **vivo** con datos actuales.

> Estado: **solo paper trading**. No se envían órdenes reales.

## Arranque rápido

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env

arb collect                 # baja ~2 años de funding + precios (unos 3-4 min)
arb web                     # http://127.0.0.1:8000
```

Sin conexión a exchanges: `arb web --synthetic` usa mercados sintéticos.

## Dashboard

- **Controles:** reproducir/pausa, avanzar 8h, velocidad, "Hasta hoy" (simula el resto de golpe
  y pasa a vivo), elegir modelo (ML / naive) y fecha desde la que se permite operar.
- **KPIs:** equity, retorno, APR sobre capital, funding cobrado, P&L de basis, costos, max
  drawdown, Sharpe, trades y % ganados, tiempo en mercado.
- **Equity** con marcas de apertura/cierre, **APR predicho por moneda** contra los umbrales de
  entrada/salida, y **"qué está pensando el modelo"**: la decisión y el motivo para cada moneda.
- **Posiciones abiertas**, **P&L por moneda**, **transacciones** con P&L realizado desglosado
  (funding / basis / costos) y el motivo de cada operación.
- **Mercado en vivo:** spot, perp, basis y funding estimado. Cada `ARB_LIVE_POLL_MINUTES` baja los
  datos nuevos; cuando cierra un bucket de 8h el modelo decide con él.

## Cómo decide

Cada 8h, para cada moneda:

1. Predice el funding medio de las próximas 21 ventanas (1 semana) → APR.
2. `FundingCarryStrategy`: entra si APR ≥ `ENTRY_APR` **y** el carry esperado cubre el costo
   ida y vuelta; sale si APR < `EXIT_APR` (histéresis).
3. `PortfolioEngine`: hasta `MAX_POSITIONS` monedas a la vez, priorizando el mayor APR. Si no hay
   cupo, **rota** desde la peor posición solo si el candidato rinde `SWITCH_MARGIN_APR` más y la
   diferencia paga los costos. El capital considera spot + margen del perp (`1 + 1/leverage`).
4. Riesgo: kill switch (`touch KILL`), drawdown máximo y distancia a liquidación del short.

El modelo se reentrena cada 90 buckets **solo con datos cuyo target ya era conocido**: no hay
look-ahead (está testeado), y el mismo código corre en el replay y en vivo.

## Datos

| Pata | Venue por defecto | Por qué |
|---|---|---|
| Spot (long) | OKX `BTC/USDT`… | historia profunda y líquida |
| Perp (short) + funding | Hyperliquid `BTC/USDC:USDC`… | 2+ años de funding público (OKX solo expone ~3 meses) |

El funding horario de Hyperliquid se suma en buckets de 8h. Las venues son configurables
(`ARB_SPOT_EXCHANGE`, `ARB_PERP_EXCHANGE`, cualquier id de ccxt). Binance y Bybit bloquean
algunas regiones (p. ej. EE. UU.).

## Comandos

```bash
arb collect [--days 730]                  # descarga incremental a data/arb.duckdb
arb backtest [--model ml|naive] [--start 2025-06-01] [--trades] [--synthetic]
arb web [--speed 20] [--model ml] [--start …] [--synthetic] [--port 8000]
arb paper                                 # sin web: pone al día y sigue en vivo, loguea trades
pytest
```

No corras `arb collect` mientras `arb web` está abierto (DuckDB bloquea el archivo); el dashboard
ya actualiza los datos solo.

## Módulos

| Módulo | Qué hace |
|---|---|
| `exchange.py` | ccxt para spot y perp (pueden ser venues distintas), reintentos y proxy. |
| `collector.py` / `storage.py` | Descarga incremental a DuckDB; agrega funding en buckets. |
| `features.py` / `model.py` | Features sin look-ahead, LightGBM y baseline naive, walk-forward. |
| `predictor.py` | Predictor online (mismo esquema walk-forward, sirve para replay y vivo). |
| `strategy.py` | Reglas de entrada/salida con histéresis y chequeo de costos. |
| `portfolio.py` | Selección entre monedas, rotación, capital, riesgo, P&L por posición. |
| `sim.py` | Replay + vivo, en un hilo con controles; snapshot JSON para la web. |
| `web/` | FastAPI + dashboard (Chart.js incluido localmente). |
| `backtest.py` / `risk.py` / `alerts.py` | Backtest de una moneda, chequeos de riesgo, Telegram. |

## Riesgos que el código no elimina

- **Contraparte:** con dos venues, el riesgo es doble (una quiebra = perdés esa pata).
- **Liquidación del short** en un pump fuerte; el dashboard avisa al 50 % de la distancia.
- **Funding negativo:** el short pasa a pagar; `EXIT_APR` lo mitiga, no lo evita.
- **Precios de 8h:** el replay marca a cierre de bucket; los movimientos intrabucket no se ven.
- **Impuestos:** guardá las transacciones para la declaración.
