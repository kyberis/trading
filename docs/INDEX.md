# Índice: cómo configurar, verificar y operar

Todo lo necesario para poner el sistema en marcha, comprobar que anda bien y ajustar cada
parámetro. Es **solo paper trading**: nunca se envían órdenes reales.

1. [Instalación](#1-instalación)
2. [Primer arranque en 5 pasos](#2-primer-arranque-en-5-pasos)
3. [Verificar que todo anda (testing)](#3-verificar-que-todo-anda-testing)
4. [Configuración: todas las variables](#4-configuración-todas-las-variables)
5. [Elegir estrategia](#5-elegir-estrategia)
6. [Dashboard web](#6-dashboard-web)
7. [Paper trading en vivo](#7-paper-trading-en-vivo)
8. [Datos y exchanges](#8-datos-y-exchanges)
9. [Alertas por Telegram](#9-alertas-por-telegram)
10. [Solución de problemas](#10-solución-de-problemas)
11. [Mapa del código](#11-mapa-del-código)

---

## 1. Instalación

Requisitos: **Python 3.11+** y conexión a internet (APIs públicas de OKX y Hyperliquid; no hacen
falta API keys).

```bash
git clone https://github.com/kyberis/trading && cd trading
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env
```

Todos los comandos se corren **desde la carpeta del repo** (ahí se leen `.env`, `data/` y `KILL`).

## 2. Primer arranque en 6 pasos

| Paso | Comando | Qué esperar |
|---|---|---|
| 1. Verificar instalación | `arb doctor --offline` | Todo en `OK` salvo "base de datos" (todavía no hay datos). |
| 2. Bajar historia | `arb collect` | ~3-4 min. Escribe ~48.000 filas en `data/arb.duckdb`. |
| 3. Verificación completa | `arb doctor` | `Resultado: TODO EN ORDEN`. |
| 4. Backtest | `arb backtest --strategy combined` | Métricas de 2 años (ver [README](../README.md)). |
| 5. Calcular resultados | `arb update` | ~1-3 min. Corre las 3 estrategias y escribe `data/results.json`. |
| 6. Servidor web | `arb web` → http://127.0.0.1:8000 | Dashboard con el replay; se actualiza solo cada hora. |

Sin internet: `arb backtest --synthetic` y `arb web --synthetic` usan mercados sintéticos.

## 3. Verificar que todo anda (testing)

Hay tres niveles. Corré el que corresponda según lo que cambiaste.

### 3.1 `arb doctor`: chequeo de punta a punta (recomendado siempre)

```bash
arb doctor            # completo (necesita internet)
arb doctor --offline  # sin los chequeos de red
```

| Bloque | Qué comprueba | Si falla |
|---|---|---|
| 1. Entorno | Versión de Python y que estén todas las dependencias. | `pip install -e ".[dev]"` |
| 2. Configuración | `.env` válido: estrategia, modelo, monedas, umbrales, que el capital alcance para el mínimo por operación, APR mínimo efectivo del carry según las comisiones, kill switch. | El mensaje `→` dice qué variable cambiar. |
| 3. Motor | Corre `carry`, `trend` y `combined` sobre datos sintéticos y verifica que **equity = capital + funding + basis + tendencia − costos**. | Bug en el motor: no operes hasta resolverlo. |
| 4. Dashboard | Levanta la web en memoria y pide `/`, el JS de gráficos y `/api/state`. | Reinstalar el paquete. |
| 5. Datos locales | Por moneda: cantidad de buckets, días cubiertos, antigüedad del último dato y huecos. | `arb collect` |
| 6. Exchanges en vivo | Precio spot y perp de cada moneda, basis (debe ser < 2 %) y funding actual. | Región bloqueada, límite de requests o red. |
| 7. Alertas | Que el bot de Telegram sea válido (si está configurado). | Revisar `ARB_TELEGRAM_TOKEN`. |

Termina con `Resultado: TODO EN ORDEN` (código de salida 0) o `HAY PROBLEMAS` (código 1), así que
sirve para scripts:

```bash
arb doctor && arb paper --capital 100 --from-now
```

Salida esperada (resumida):

```
1. Entorno
  ✔ [OK] Python: 3.13.x
  ...
3. Motor (simulación offline)
  ✔ [OK] simulación sintética 'carry': 25 operaciones, equity 10,323.31, 0.2s
...
6. Exchanges en vivo
  ✔ [OK] precios BTC: spot 60,897.65 (okx) / perp 60,872.50 (hyperliquid), basis -0.041%
  ✔ [OK] funding BTC: -0.00039% cada 1h (≈ -3.4% anual)
...
Resultado: TODO EN ORDEN — 34 ok, 0 avisos, 0 fallas, 1 salteados
```

### 3.2 `pytest`: tests unitarios (después de tocar código)

```bash
pytest -q
ruff check src tests
```

Cubren, entre otros:
- **Sin mirar el futuro:** features, señales de tendencia y predictor dan lo mismo con o sin datos posteriores.
- **Neutralidad del carry:** con movimientos grandes de precio y basis cero, el P&L de basis es 0.
- **Contabilidad:** el equity cuadra con la suma de los componentes en cada estrategia.
- **Selección entre monedas:** prioridad por APR, máximo de posiciones, rotación solo si conviene, sin abrir y cerrar en el mismo bucket.
- **Capital:** nunca se usa más del disponible, incluidas comisiones y capital chico (100 USD).
- **Riesgo:** kill switch y drawdown (límite propio para la tendencia).
- **Datos:** agregado de funding horario a buckets de 8h.
- **Documentación:** cada variable de configuración figura en este índice.

### 3.3 Prueba en vivo corta (antes de dejarlo corriendo)

```bash
arb paper --strategy combined --capital 100 --from-now --minutes 30 --poll 2 --out data/prueba.jsonl
```

Verificá en el log:
- Aparece `equity ... | marked ... | if closed now ...` cada minuto.
- Cuando cierra un bucket de 8h (00:00, 08:00 o 16:00 UTC), las decisiones se actualizan.
- `data/prueba.jsonl` tiene una línea por minuto con posiciones, operaciones y la última decisión.

## 4. Configuración: todas las variables

Se configuran en `.env` (o como variables de entorno) con prefijo `ARB_`. Las listas van en JSON:
`ARB_COINS=["BTC","ETH","SOL"]`. Después de cambiar algo, corré `arb doctor`.

### Exchanges y monedas

| Variable | Default | Qué hace |
|---|---|---|
| `ARB_SPOT_EXCHANGE` | `okx` | Exchange de la pata spot (id de ccxt). |
| `ARB_PERP_EXCHANGE` | `hyperliquid` | Exchange del perpetuo y del funding. |
| `ARB_SPOT_QUOTE` | `USDT` | Moneda de cotización del spot (`BTC/USDT`). |
| `ARB_PERP_QUOTE` | `USDC` | Moneda de cotización del perp (`BTC/USDC:USDC`). |
| `ARB_SPOT_TIMEFRAME` | `4h` | Velas usadas para leer el precio spot en cada bucket. |
| `ARB_PERP_TIMEFRAME` | `8h` | Velas usadas para el precio del perp. |
| `ARB_COINS` | `["BTC","ETH","SOL"]` | Monedas entre las que elige el sistema. |
| `ARB_API_KEY` / `ARB_API_SECRET` | vacío | No hacen falta (solo datos públicos). Si las ponés, que sean de **solo lectura**. |
| `ARB_PAPER` | `true` | Tiene que quedar en `true`: no existe ejecución real. |

### Costos

| Variable | Default | Qué hace |
|---|---|---|
| `ARB_FEE_SPOT` | `0.001` | Comisión taker del spot (0,10 %). Poné la de tu nivel de cuenta. |
| `ARB_FEE_PERP` | `0.00045` | Comisión taker del perp (0,045 %). |
| `ARB_SLIPPAGE` | `0.0003` | Deslizamiento estimado por pata y por operación. |

### Estrategia

| Variable | Default | Qué hace |
|---|---|---|
| `ARB_STRATEGY` | `carry` | `carry`, `trend` o `combined` (ver [sección 5](#5-elegir-estrategia)). |
| `ARB_MODEL` | `ml` | Predictor del funding: `ml` (LightGBM) o `naive` (promedio reciente). |
| `ARB_FUNDING_INTERVAL_HOURS` | `8` | Cada cuántas horas decide (tamaño del bucket). |
| `ARB_ENTRY_APR` | `0.15` | Carry: APR predicho mínimo para entrar. |
| `ARB_EXIT_APR` | `0.05` | Carry: debajo de este APR sale. |
| `ARB_MIN_HOLD_PERIODS` | `21` | Horizonte de predicción y permanencia esperada (21 × 8h = 1 semana). |
| `ARB_MAX_POSITIONS` | `2` | Carry: máximo de monedas a la vez. |
| `ARB_SWITCH_MARGIN_APR` | `0.15` | Carry: cuánto mejor tiene que ser una moneda para rotar. |
| `ARB_TREND_SMA_DAYS` | `50` | Tendencia: días de la media móvil. |
| `ARB_TREND_VOL_DAYS` | `30` | Tendencia: ventana para medir volatilidad. |
| `ARB_TREND_TARGET_VOL` | `0.40` | Tendencia: volatilidad anual objetivo por moneda (define el tamaño). |
| `ARB_TREND_REBALANCE_BAND` | `0.25` | Tendencia: desvío relativo tolerado antes de ajustar el tamaño. |
| `ARB_MIN_TRAIN` | `500` | Buckets mínimos antes de que el modelo ML empiece a predecir. |
| `ARB_RETRAIN_EVERY` | `90` | Cada cuántos buckets se reentrena el modelo (~1 mes). |

### Riesgo y capital

| Variable | Default | Qué hace |
|---|---|---|
| `ARB_CAPITAL_USD` | `10000` | Capital inicial simulado. |
| `ARB_MAX_NOTIONAL_PER_SYMBOL` | `0.4` | Carry: tope por moneda como fracción del equity. |
| `ARB_PERP_LEVERAGE` | `2` | Apalancamiento del short (define margen y distancia a liquidación). |
| `ARB_MIN_NOTIONAL_USD` | `10` | Operación más chica que abre (mínimo de Hyperliquid). |
| `ARB_LIQ_BUFFER` | `0.5` | Avisa al consumir este % de la distancia a liquidación (cierra al 85 %). |
| `ARB_MAX_DRAWDOWN` | `0.05` | Corte por caída del equity en `carry`. |
| `ARB_TREND_MAX_DRAWDOWN` | `0.45` | Corte por caída cuando hay tendencia (`trend`/`combined`). |
| `ARB_KILL_SWITCH_FILE` | `KILL` | Si este archivo existe, cierra todo y deja de operar (`touch KILL`). |

### Datos, web y alertas

| Variable | Default | Qué hace |
|---|---|---|
| `ARB_DB_PATH` | `data/arb.duckdb` | Base de datos local. |
| `ARB_HISTORY_DAYS` | `730` | Días de historia que baja `arb collect` la primera vez. |
| `ARB_LIVE_POLL_MINUTES` | `5` | En vivo: cada cuánto consulta precios y datos nuevos. |
| `ARB_WEB_HOST` | `127.0.0.1` | Host del dashboard (`0.0.0.0` para verlo desde otra máquina). |
| `ARB_WEB_PORT` | `8000` | Puerto del dashboard. |
| `ARB_RESULTS_PATH` | `data/results.json` | Archivo que sirve la web (lo escribe `arb update`). |
| `ARB_AUTO_UPDATE_MINUTES` | `60` | `arb web` recalcula solo cuando los resultados tienen más de N minutos (`0` = nunca). |
| `ARB_RESULTS_URL` | vacío | Si está definida, la web lee los resultados de esta URL (Vercel Blob) en vez del archivo. Ver [DEPLOY.md](DEPLOY.md). |
| `ARB_ADMIN_TOKEN` | vacío | Token para `POST /api/update` desde otra máquina. Sin token, sólo se acepta desde localhost. En Vercel también sirve `CRON_SECRET`. |
| `ARB_TELEGRAM_TOKEN` | vacío | Token del bot (opcional). |
| `ARB_TELEGRAM_CHAT_ID` | vacío | Chat donde avisa. |

### Configuraciones típicas

**Cuenta chica (100 USD) con la estrategia combinada:**
```ini
ARB_STRATEGY=combined
ARB_CAPITAL_USD=100
ARB_MIN_NOTIONAL_USD=10
```

**Comisiones de nivel VIP / órdenes límite** (el carry entra mucho más seguido):
```ini
ARB_FEE_SPOT=0.0005
ARB_FEE_PERP=0.0002
ARB_SLIPPAGE=0.0001
```

**Solo tendencia, más conservadora:**
```ini
ARB_STRATEGY=trend
ARB_TREND_TARGET_VOL=0.25
ARB_TREND_MAX_DRAWDOWN=0.25
```

## 5. Elegir estrategia

| | `carry` | `trend` | `combined` |
|---|---|---|---|
| De dónde sale la ganancia | Funding que pagan los longs | Subidas de precio | Ambas |
| Riesgo de precio | Casi nulo | Alto | Alto |
| Backtest 2 años | +1,75 %, caída máx. −0,15 % | +21,1 %, −25,8 % | +21,4 %, −25,8 % |
| Cuándo opera | Funding alto (> ~21 % anual con fees base) | Precio sobre su media de 50 días | Cualquiera de los dos |

Las reglas de cada una están en el [README](../README.md#cómo-decide). Probá cambios primero con
`arb backtest --strategy …` y después en el dashboard.

## 6. Servidor web

La web tiene tres páginas:

| Página | Qué es |
|---|---|
| `/` | **Asistente de arranque**: elegís estrategia (de la [tabla de registro](#5-elegir-estrategia)), modo (`demo`, el único implementado — ver abajo) y parámetros, y arranca una simulación nueva. |
| `/run/<id>` | **Una simulación**: el replay de esa corrida puntual (equity, qué decide el modelo, posiciones, transacciones), con reproducir/pausa/velocidad igual que antes. |
| `/resultados` | **Comparación**: las 3 estrategias con sus parámetros por defecto, backtesteadas sobre la misma historia (la que ya bajó `arb collect`), para ver de un vistazo cuál anduvo mejor. |

```bash
arb web                    # http://127.0.0.1:8000
arb web --synthetic        # demo sin internet (mercados sintéticos)
arb web --host 0.0.0.0     # visible desde otras máquinas de la red
arb update                 # recalcula /resultados (baja datos nuevos + corre las 3 estrategias)
```

Las simulaciones de `/run/<id>` se calculan una vez (en memoria, hasta 2h o 20 corridas) y
**solo funcionan corriendo `arb web` localmente** — en Vercel no hay memoria persistente entre
invocaciones, así que ahí el asistente te manda directo a `/resultados`.

**Modo demo vs. real:** demo simula cada operación localmente (comisiones + slippage de tu
`.env`, sin mandar ninguna orden). El modo real (ejecutar órdenes de verdad) todavía no está
implementado — `arb.broker.assert_supported` lo rechaza explícitamente porque arriesga capital
real y necesita su propio desarrollo (manejo de API keys, reintentos, reconciliación). Elegirlo
devuelve `501` tanto desde la web como desde la API.

| Endpoint | Qué devuelve |
|---|---|
| `GET /api/strategies` | Catálogo de estrategias registradas y sus parámetros (lo consume `/`). |
| `POST /api/runs` | Crea una simulación con esos parámetros (`501` si `mode=real` o en Vercel). |
| `GET /api/runs/<id>` | Estado de esa simulación: `202` mientras calcula, el JSON completo cuando termina, `404` si expiró. |
| `GET /api/health` | Si está vivo, edad de los resultados de `/resultados`, si hay una actualización en curso. |
| `GET /api/results` | `/resultados`: todas las corridas por defecto (`estrategia/modelo`), paso a paso. |
| `GET /api/live` | Precios, basis y funding actuales (cache de 60 s). |
| `POST /api/update` | Recalcula `/resultados`. Pide `Authorization: Bearer <ARB_ADMIN_TOKEN>` (o localhost si no hay token). |
| `GET /api/cron/update` | Lo mismo, pensado para Vercel Cron (`CRON_SECRET`). |

- **Controles de `/run/<id>`:** reproducir/pausa, velocidad, avanzar/retroceder, **Hoy** (salta al
  último dato) y la barra de fechas. Teclado: espacio y flechas.
- **Lectura:** equity contra comprar y mantener, qué decide el modelo por moneda, distancia a la
  media (tendencia), APR predicho (carry), posiciones, resultado por moneda, mercado ahora y
  todas las transacciones con su motivo.
- **Actualizar datos** (botón en `/resultados`) llama a `POST /api/update` y recarga cuando termina.
- Deploy en Vercel: ver [DEPLOY.md](DEPLOY.md).

### Agregar una estrategia nueva

Las estrategias se registran en `src/arb/strategies/` (ver `base.py`): un módulo define un
`StrategyDef` con label, descripción y los parámetros tuneables, y lo registra con
`register()`. Importalo desde `src/arb/strategies/__init__.py` y aparece solo en el asistente,
en `/resultados` y en `arb strategies` — no hay que tocar la web ni el CLI. Los datos de precio y
funding (`arb.storage.Store`) son compartidos: todas las estrategias leen el mismo historial por
moneda, así que agregar una no duplica la descarga de datos.

## 7. Paper trading en vivo

```bash
arb paper --strategy combined --capital 100 --from-now
```

| Opción | Qué hace |
|---|---|
| `--from-now` | Aprende de toda la historia pero solo opera desde ahora. |
| `--start "2026-12-01 15:30"` | Opera desde esa hora UTC (para retomar una sesión cortada). |
| `--minutes 60` | Se detiene solo después de N minutos. |
| `--poll 2` | Minutos entre consultas de datos. |
| `--out data/run.jsonl` | Guarda el estado completo cada minuto. |

Las decisiones se toman al cierre de cada bucket (00:00, 08:00 y 16:00 UTC). Entre buckets, las
posiciones se marcan con precios en vivo y el funding horario ya cobrado.

Para dejarlo corriendo en un servidor (systemd):

```ini
# /etc/systemd/system/arb.service
[Service]
WorkingDirectory=/opt/trading
ExecStart=/opt/trading/.venv/bin/arb web --strategy combined
Restart=always
```

Para frenar todo y cerrar posiciones: `touch KILL`. Para retomar: `rm KILL`.

## 8. Datos y exchanges

- `arb collect` baja funding (horario en Hyperliquid, se suma en buckets de 8h) y precios spot y
  perp. Es incremental: correrlo de nuevo solo baja lo que falta.
- **Por qué dos exchanges:** OKX solo publica ~3 meses de funding; Hyperliquid tiene 2+ años.
- **Regiones bloqueadas:** Binance y Bybit rechazan algunas regiones (p. ej. EE. UU.). Si tu
  región lo permite, podés usar `ARB_SPOT_EXCHANGE=binance` y `ARB_PERP_EXCHANGE=binance`
  (`ARB_PERP_QUOTE=USDT`). Los datos se guardan separados por par de exchanges.
- Detrás de un proxy corporativo: definí `HTTPS_PROXY`; ccxt lo usa automáticamente.

## 9. Alertas por Telegram

1. Creá un bot con @BotFather y copiá el token en `ARB_TELEGRAM_TOKEN`.
2. Mandale un mensaje al bot y obtené tu chat id en `https://api.telegram.org/bot<token>/getUpdates`.
3. Poné el id en `ARB_TELEGRAM_CHAT_ID` y verificá con `arb doctor`.

Avisa cada operación en vivo (no las del replay histórico), riesgos y errores.

## 10. Solución de problemas

| Síntoma | Causa | Solución |
|---|---|---|
| `Could not set lock on file ... arb.duckdb` | `arb web` o `arb paper` ya está usando la base. | No corras `arb collect` en paralelo: la web actualiza sola. |
| `Service unavailable from a restricted location` | Binance bloquea tu región. | Usar OKX + Hyperliquid (default). |
| `RateLimitExceeded ... 429` | Demasiados requests a Hyperliquid. | Reintenta solo; si persiste, esperá un minuto. |
| `No data for [...]. Run arb collect` | Base vacía o monedas nuevas en `ARB_COINS`. | `arb collect` |
| El carry nunca entra | APR mínimo efectivo ~21 % con fees base. | Ver "Comisiones VIP" en la sección 4, o usar `combined`. |
| Gráficos vacíos en la web | El navegador cacheó una versión vieja. | Recargar con Ctrl+Shift+R. |
| `arb: command not found` | El venv no está activo. | `source .venv/bin/activate` |

## 11. Mapa del código

| Archivo | Rol |
|---|---|
| `src/arb/config.py` | Todas las variables de esta página. |
| `src/arb/exchange.py`, `collector.py`, `storage.py` | Datos: exchanges, descarga y DuckDB. |
| `src/arb/features.py`, `model.py`, `predictor.py` | Predicción del funding (ML y naive). |
| `src/arb/strategy.py`, `trend.py` | Reglas de carry y señales de tendencia. |
| `src/arb/strategies/` | Registro de estrategias (metadata + parámetros para la web). |
| `src/arb/broker.py` | Modo demo/real: hoy solo demo está implementado. |
| `src/arb/runs.py` | Simulaciones a medida que arranca el asistente (`/run/<id>`). |
| `src/arb/portfolio.py` | Motor: capital, posiciones, riesgo y P&L. |
| `src/arb/sim.py` | Replay histórico + vivo. |
| `src/arb/results.py` | `arb update`: precalcula lo que sirve `/resultados`. |
| `src/arb/web/` | Servidor (API) y dashboard estático. |
| `api/index.py`, `vercel.json` | Entrada para Vercel. |
| `src/arb/doctor.py` | `arb doctor`. |
| `tests/` | Tests unitarios. |
