# funding-arb

Estrategias de trading cripto sobre **varias monedas (BTC, ETH, SOL)**, con simulación sobre
historia real, paper trading en vivo y un dashboard web. Tres estrategias (`ARB_STRATEGY`):

| Estrategia | Qué hace | Riesgo de precio |
|---|---|---|
| `carry` | Compra spot + short del perpetuo por el mismo nocional y cobra el **funding**. Un modelo (LightGBM walk-forward, o naive) predice el funding de la próxima semana por moneda y el motor **elige en cuáles entrar, cuándo salir y cuándo rotar**. | casi nulo |
| `trend` | **Seguimiento de tendencia**: compra spot mientras el precio está sobre su media de 50 días, si no queda en USDT. Tamaño por volatilidad (objetivo 40 % anual por moneda, máx. 1/3 del capital cada una). | alto |
| `combined` | La tendencia tiene prioridad sobre el capital; lo que no usa corre el carry. Si la tendencia necesita caja, cierra los carry más flojos. | alto |

### Backtest 2 años (dic-2024 → dic-2026, datos reales, 10.000 USD, costos incluidos)

| | carry | trend | combined | comprar y mantener 1/3 c/u |
|---|---|---|---|---|
| Retorno total | +1,75 % | +21,1 % | +21,4 % | −53,7 % |
| Max drawdown | −0,15 % | −25,8 % | −25,8 % | −65 % |
| Sharpe | 2,95 | 0,56 | 0,57 | −0,39 |
| Operaciones cerradas | 7 | 92 | 102 | — |

Cautelas: la tendencia ganó sobre todo **saliéndose durante un mercado bajista**, y casi toda la
ganancia vino de **ETH** (BTC y SOL ≈ 0). Gana pocas veces (≈ 20 % de las operaciones) y mucho en
las que acierta; en mercados laterales suele perder de a poco. Dos años son una sola muestra.

Es un **proyecto web**: un servidor (FastAPI) sirve un dashboard donde se ve al modelo operar
sobre 2 años de historia real, bucket a bucket (8h), hasta el último dato, más el mercado en vivo.
El servidor no guarda estado (sirve resultados precalculados), así que corre igual en local y en
**Vercel** ([docs/DEPLOY.md](docs/DEPLOY.md)).

> Estado: **solo paper trading**. No se envían órdenes reales.

**📖 Configuración, verificación y operación paso a paso: [docs/INDEX.md](docs/INDEX.md)**

## Arranque rápido

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env

arb collect                 # baja ~2 años de funding + precios (unos 3-4 min)
arb doctor                  # verifica config, motor, web, datos y exchanges
arb update                  # corre las 3 estrategias -> data/results.json (1-3 min)
arb web                     # servidor en http://127.0.0.1:8000 (se actualiza solo cada hora)
```

Sin conexión a exchanges: `arb web --synthetic` usa mercados sintéticos.

## Dashboard

- **Controles:** estrategia, modelo (ML / naive), reproducir/pausa, velocidad, avanzar/retroceder,
  "Hoy" y una barra para ir a cualquier fecha. Cambiar de estrategia es instantáneo (ya están
  todas calculadas).
- **API:** `/api/health`, `/api/results`, `/api/live`, `POST /api/update` (ver docs/INDEX.md §6).
- **Tendencia:** distancia de cada moneda a su media móvil; posiciones con P&L de precio.
- **Equity a precios de ahora:** en vivo, las posiciones se marcan con precios actuales y el
  funding horario ya cobrado, sin esperar al cierre del bucket de 8h.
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
4. Riesgo: kill switch (`touch KILL`), drawdown máximo (5 % en `carry`, 45 % con tendencia)
   y distancia a liquidación del short.
5. Con poco capital: `ARB_MIN_NOTIONAL_USD` (10 USD, mínimo de Hyperliquid) es la operación más
   chica que abre; el tamaño ya reserva el costo de la propia operación.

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
arb backtest [--strategy carry|trend|combined] [--model ml|naive] [--start 2025-06-01] [--trades]
arb update [--synthetic] [--no-collect]   # datos nuevos + recalcula lo que muestra la web
arb web [--synthetic] [--host 0.0.0.0] [--port 8000] [--no-auto-update]
arb paper [--strategy …] [--capital 100] [--from-now] [--minutes 60] [--out data/run.jsonl]
                                          # sin web: aprende de la historia, opera en vivo, loguea
arb doctor [--offline]                    # chequeo de punta a punta (ver docs/INDEX.md §3)
pytest
```

`arb web` llama a `arb update` solo (cada `ARB_AUTO_UPDATE_MINUTES`); no corras `arb collect` a
mano mientras se está actualizando (DuckDB bloquea el archivo).

## Módulos

| Módulo | Qué hace |
|---|---|
| `exchange.py` | ccxt para spot y perp (pueden ser venues distintas), reintentos y proxy. |
| `collector.py` / `storage.py` | Descarga incremental a DuckDB; agrega funding en buckets. |
| `features.py` / `model.py` | Features sin look-ahead, LightGBM y baseline naive, walk-forward. |
| `predictor.py` | Predictor online (mismo esquema walk-forward, sirve para replay y vivo). |
| `strategy.py` | Reglas de entrada/salida con histéresis y chequeo de costos. |
| `trend.py` | Señales de tendencia (media móvil + tamaño por volatilidad), sin look-ahead. |
| `portfolio.py` | Carry + tendencia sobre un mismo capital: selección, rotación, riesgo, P&L. |
| `sim.py` | Simulación paso a paso (replay y vivo). |
| `results.py` | `arb update`: corre todas las estrategias y arma el JSON que sirve la web. |
| `web/` | API FastAPI sin estado + dashboard estático (Chart.js incluido localmente). |
| `doctor.py` | `arb doctor`: verificación de punta a punta. |
| `backtest.py` / `risk.py` / `alerts.py` | Backtest de una moneda, chequeos de riesgo, Telegram. |

## Riesgos que el código no elimina

- **Contraparte:** con dos venues, el riesgo es doble (una quiebra = perdés esa pata).
- **Liquidación del short** en un pump fuerte; el dashboard avisa al 50 % de la distancia.
- **Funding negativo:** el short pasa a pagar; `EXIT_APR` lo mitiga, no lo evita.
- **Precios de 8h:** el replay marca a cierre de bucket; los movimientos intrabucket no se ven.
- **Impuestos:** guardá las transacciones para la declaración.

## Donaciones

Este proyecto es **gratuito**: sin planes de pago, sin suscripciones y sin funciones bloqueadas. La única forma de apoyarlo es con una donación voluntaria. Si te resulta útil, puedes donar en cripto:

| Red | Dirección |
|---|---|
| Bitcoin (BTC) | `bc1qxgn962xn2lmpuj7fva3p2xch076xceg3zkeaqg` |
| Ethereum (ETH) | `0xb3992DC41E971311C504800c648b6ECF20C2aD8A` |
| Solana (SOL) | `4xwvG5AGm1EESzfjMLPbgA5cdPrvi6KgWZX7p2Rp65Nu` |

Envía cada moneda solo por su propia red y revisa bien la dirección antes de enviar. Las donaciones son voluntarias y no desbloquean nada; ayudan a mantener el software.
