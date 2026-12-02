# Deploy: local y Vercel

El servidor web no guarda estado: sirve un archivo de resultados (`results.json`) que produce
`arb update`. Lo que cambia entre local y Vercel es **quién corre `arb update`** y **dónde queda el
archivo**.

| | Local (`arb web`) | Vercel |
|---|---|---|
| Sirve la web | uvicorn en tu máquina | función Python (`api/index.py`) |
| Calcula resultados | el mismo servidor, cada `ARB_AUTO_UPDATE_MINUTES` | GitHub Action cada hora |
| Dónde quedan | `data/results.json` | Vercel Blob (`ARB_RESULTS_URL`) |
| Datos de mercado | `data/arb.duckdb` | cache de GitHub Actions |
| `/api/live` | consulta los exchanges (cache 60 s) | snapshot de la última actualización |

¿Por qué no calcular dentro de Vercel? La simulación necesita pandas, LightGBM, DuckDB y ccxt
(cientos de MB, por encima del límite de tamaño de una función) y tarda 1-3 minutos; además el
disco de una función es efímero. La función de Vercel instala sólo `requirements.txt`
(FastAPI + httpx).

## Local

```bash
git pull
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # opcional
arb collect                 # la primera vez: 2 años de historia (3-4 min)
arb update                  # calcula las estrategias -> data/results.json
arb web                     # http://127.0.0.1:8000
```

`arb web` recalcula solo cuando los resultados tienen más de `ARB_AUTO_UPDATE_MINUTES` (60).
Para verlo desde otra máquina: `arb web --host 0.0.0.0` y definí `ARB_ADMIN_TOKEN` si querés
usar el botón **Actualizar datos** desde ahí.

## Vercel (paso a paso)

1. **Importar el repo** en vercel.com → *Add New… → Project*. Framework: *Other*. No hace falta
   build command: `vercel.json` ya apunta todo a `api/index.py`.
2. **Crear un Blob store**: en el proyecto, *Storage → Create → Blob*, y conectarlo al proyecto.
   Copiá el `BLOB_READ_WRITE_TOKEN`.
3. **Secret en GitHub**: en el repo, *Settings → Secrets and variables → Actions → New
   repository secret*: `BLOB_READ_WRITE_TOKEN` = el token del paso 2.
4. **Primera corrida**: *Actions → update-results → Run workflow*. Tarda ~5 min la primera vez
   (baja 2 años de historia). Al final imprime `uploaded https://<store>.public.blob.vercel-storage.com/results.json`.
5. **Variable en Vercel**: *Settings → Environment Variables*:
   `ARB_RESULTS_URL` = esa URL. Redeploy.
6. Listo: la Action corre cada hora (minuto 17) y la web toma el archivo nuevo en ≤ 1 minuto.

Verificación: `https://<tu-proyecto>.vercel.app/api/health` debe responder
`{"ok": true, "remote_results": true, ...}` y `/api/results` el JSON.

### Notas

- Los exchanges (OKX, Hyperliquid) responden desde los runners de GitHub; si alguno bloquea la
  región, la Action falla en el paso *Collect* y la web sigue mostrando la última versión.
- `GET /api/cron/update` y `POST /api/update` sólo sirven donde está instalado el paquete
  completo (local o un servidor propio). En Vercel devuelven error; usá la Action.
- Configuración de estrategias (`ARB_ENTRY_APR`, `ARB_CAPITAL_USD`, etc.): agregalas como
  variables del workflow (`env:` en el paso *Collect*) para que se apliquen al cálculo.
- Las simulaciones a medida (`/` y `/run/<id>`) necesitan un proceso que viva entre pedidos para
  guardar el resultado en memoria; una función de Vercel no lo tiene. Ahí el asistente de `/`
  muestra el aviso y manda directo a `/resultados` (que sí funciona, siempre).
