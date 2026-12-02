/* Crypto Strategy Lab — replays precomputed results (/api/results) in the browser.
   The server is stateless, so this page works the same locally and on Vercel. */
"use strict";

const $ = (id) => document.getElementById(id);
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const COIN_VAR = { BTC: "--btc", ETH: "--eth", SOL: "--sol" };
const coinColor = (c, i) => css(COIN_VAR[c] || ["--btc", "--eth", "--sol"][i % 3]);
const STRAT_LABEL = { carry: "Carry", trend: "Tendencia", combined: "Combinada" };

const S = { data: null, runKey: null, cur: 0, playing: false, speed: 12, timer: null,
            charts: {}, pending: false, live: null };

// ---------- formatting ----------
const usd = (v, d = 2) => v == null ? "—" : (v < 0 ? "−" : "") + "$" + Math.abs(v).toLocaleString("es-AR", { minimumFractionDigits: d, maximumFractionDigits: d });
const sgnUsd = (v) => v == null ? "—" : (v > 0 ? "+" : "") + usd(v);
const pct = (v, d = 1) => v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(d) + "%";
const pctU = (v, d = 1) => v == null ? "—" : (v * 100).toFixed(d) + "%";
const px = (v) => v == null ? "—" : v >= 1000 ? v.toLocaleString("es-AR", { maximumFractionDigits: 0 }) : v.toLocaleString("es-AR", { maximumFractionDigits: 2 });
const cls = (v) => v == null || Math.abs(v) < 1e-9 ? "" : v > 0 ? "pos" : "neg";
const when = (s) => s ? s.replace("T", " ").slice(0, 16) : "—";
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));

// ---------- loading ----------
async function getJSON(url, opts) {
  const r = await fetch(url, opts);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(body.error || body.detail || r.statusText), { status: r.status, body });
  return body;
}

function notice(html) {
  const n = $("notice");
  n.hidden = !html;
  n.innerHTML = html || "";
}

async function loadResults(keepCursor = false) {
  try {
    const d = await getJSON("/api/results");
    const prevLen = S.data ? S.data.ts.length : 0;
    S.data = d;
    notice(d.synthetic ? "<b>Modo demo:</b> mercados sintéticos generados al azar, no son precios reales." : "");
    setupRuns();
    $("cursor").max = d.ts.length - 1;
    if (!keepCursor || S.cur >= prevLen - 1) S.cur = keepCursor ? d.ts.length - 1 : 0;
    buildCharts();
    render();
    renderLive(d.live);
    $("sub").textContent = `${d.coins.join(" · ")} · datos hasta ${when(d.data_until)} UTC · calculado ${when(d.generated_at)}`;
    return true;
  } catch (e) {
    $("sub").textContent = "Sin resultados todavía";
    notice(esc(e.message) + (e.body && e.body.updating ? " Se recarga sola cuando termine." : ""));
    return false;
  }
}

function setupRuns() {
  const runs = Object.keys(S.data.runs);
  const strategies = [...new Set(runs.map((k) => k.split("/")[0]))];
  document.querySelectorAll("#strategy button").forEach((b) => { b.hidden = !strategies.includes(b.dataset.v); });
  if (!S.runKey || !S.data.runs[S.runKey]) {
    const pref = ["combined/ml", "combined/naive", "trend/ml", runs[0]].find((k) => S.data.runs[k]);
    S.runKey = pref;
  }
  syncControls();
}

function syncControls() {
  const [st, model] = S.runKey.split("/");
  document.querySelectorAll("#strategy button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.v === st)));
  const sel = $("model");
  [...sel.options].forEach((o) => { o.disabled = !S.data.runs[`${st}/${o.value}`]; });
  sel.value = S.data.runs[`${st}/${model}`] ? model : [...sel.options].find((o) => !o.disabled).value;
  sel.disabled = st === "trend";
  $("trendPanel").hidden = st === "carry";
  $("aprPanel").hidden = st === "trend";
}

function chooseRun(strategy, model) {
  const runs = S.data.runs;
  S.runKey = runs[`${strategy}/${model}`] ? `${strategy}/${model}` : Object.keys(runs).find((k) => k.startsWith(strategy + "/"));
  syncControls();
  buildCharts();
  render();
}

// ---------- derived series ----------
function buyHold() {
  const d = S.data, cap = d.settings.capital, n = d.coins.length;
  const p0 = d.coins.map((c) => d.price[c].find((v) => v != null));
  return d.ts.map((_, i) => d.coins.reduce((a, c, j) => a + (cap / n) * ((d.price[c][i] ?? p0[j]) / p0[j]), 0));
}

// ---------- charts ----------
function baseOpts(yFmt) {
  return {
    animation: false, responsive: true, maintainAspectRatio: false, parsing: false, normalized: true,
    interaction: { mode: "index", intersect: false },
    plugins: { legend: { display: false },
      tooltip: { callbacks: { title: (it) => when(S.data.ts[it[0].parsed.x]), label: (it) => ` ${it.dataset.label}: ${yFmt(it.parsed.y)}` } } },
    scales: {
      x: { type: "linear", min: 0, max: S.data.ts.length - 1, grid: { display: false },
           ticks: { color: css("--muted"), maxTicksLimit: 7, callback: (v) => (S.data.ts[Math.round(v)] || "").slice(0, 7) } },
      y: { grid: { color: css("--line") }, ticks: { color: css("--muted"), callback: yFmt } },
    },
    elements: { point: { radius: 0 }, line: { borderWidth: 1.6, tension: 0 } },
  };
}
const xy = (arr) => arr.map((y, x) => ({ x, y }));

function buildCharts() {
  Object.values(S.charts).forEach((c) => c.destroy());
  S.charts = {};
  const d = S.data, run = d.runs[S.runKey];
  const eqOpts = baseOpts((v) => usd(v, 0));
  S.charts.eq = new Chart($("eqChart"), { type: "line", options: eqOpts, data: { datasets: [
    { label: "Estrategia", full: xy(run.series.equity), borderColor: css("--accent"), borderWidth: 2.2, data: [] },
    { label: "Buy & hold (1/3 cada una)", full: xy(buyHold()), borderColor: css("--bh"), borderDash: [5, 4], data: [] },
  ] } });
  $("eqLegend").innerHTML = `<span><i style="background:${css("--accent")}"></i>${STRAT_LABEL[S.runKey.split("/")[0]]}</span><span><i style="background:${css("--bh")}"></i>Buy &amp; hold</span>`;

  const coinsDs = (key, scale = 1) => d.coins.map((c, i) => ({ label: c, borderColor: coinColor(c, i), data: [],
    full: run.coins[c][key].map((v, x) => ({ x, y: v == null ? null : v * scale })) }));
  const tOpts = baseOpts((v) => v.toFixed(0) + "%");
  S.charts.trend = new Chart($("trendChart"), { type: "line", options: tOpts, data: { datasets: coinsDs("dist", 100) }, plugins: [zeroLine(0)] });
  const aOpts = baseOpts((v) => v.toFixed(0) + "%");
  S.charts.apr = new Chart($("aprChart"), { type: "line", options: aOpts, data: { datasets: coinsDs("apr", 100) }, plugins: [zeroLine(d.settings.entry_apr * 100, d.settings.exit_apr * 100)] });
  $("aprNote").textContent = `entra si > ${pctU(d.settings.entry_apr, 0)}, sale si < ${pctU(d.settings.exit_apr, 0)}`;
}

function zeroLine(...ys) {
  return { id: "guides", afterDatasetsDraw(chart) {
    const { ctx, chartArea: a, scales: { y } } = chart;
    ctx.save(); ctx.strokeStyle = css("--muted"); ctx.setLineDash([3, 3]); ctx.lineWidth = 1;
    ys.forEach((v) => { const py = y.getPixelForValue(v); if (py >= a.top && py <= a.bottom) { ctx.beginPath(); ctx.moveTo(a.left, py); ctx.lineTo(a.right, py); ctx.stroke(); } });
    ctx.restore();
  } };
}

function updateCharts() {
  const n = S.cur + 1;
  for (const ch of Object.values(S.charts)) {
    if (ch.canvas.closest("[hidden]")) continue;
    ch.data.datasets.forEach((ds) => { ds.data = ds.full.slice(0, n); });
    ch.update("none");
  }
}

// ---------- panels ----------
function kpi(label, value, sub, klass = "", hero = false) {
  return `<div class="kpi${hero ? " hero" : ""}"><div class="l">${label}</div><div class="v ${klass}">${value}</div><div class="d">${sub || "&nbsp;"}</div></div>`;
}

function renderKpis(run, i) {
  const d = S.data, cap = d.settings.capital, se = run.series;
  const eq = se.equity[i], ret = eq / cap - 1;
  let peak = -Infinity, dd = 0;
  for (let k = 0; k <= i; k++) { peak = Math.max(peak, se.equity[k]); dd = Math.min(dd, se.equity[k] / peak - 1); }
  const bh = buyHold()[i] / cap - 1;
  const closed = run.trades.filter((t) => t.i <= i && t.a === "close");
  const wins = closed.filter((t) => t.pnl > 0).length;
  const st = S.runKey.split("/")[0];
  $("kpis").innerHTML = [
    kpi("Equity", usd(eq), `capital inicial ${usd(cap, 0)}`, "", true),
    kpi("Resultado", pct(ret, 2), sgnUsd(eq - cap), cls(ret)),
    kpi("Buy & hold", pct(bh, 1), "mismas 3 monedas", cls(bh)),
    kpi("Peor caída", pct(dd, 1), `corte en ${pctU(d.settings.max_drawdown[st], 0)}`, dd < 0 ? "neg" : ""),
    st !== "trend" ? kpi("Funding cobrado", sgnUsd(se.funding[i]), `basis ${sgnUsd(se.basis[i])}`, cls(se.funding[i])) : "",
    st !== "carry" ? kpi("P&L tendencia", sgnUsd(se.trend[i]), "abiertas + cerradas", cls(se.trend[i])) : "",
    kpi("Costos", usd(se.costs[i]), "comisiones + slippage"),
    kpi("Operaciones", String(run.trades.filter((t) => t.i <= i).length), closed.length ? `${wins}/${closed.length} cierres ganadores` : "sin cierres"),
  ].join("");
}

function trendWhy(c, k) {
  const dist = c.dist[k], w = c.w[k], st = c.tState[k];
  if (st == null) return ["—", "", "tendencia no activa"];
  if (st === "wait") return ["espera", "", "juntando historia para la media móvil"];
  const sma = S.data.settings.sma_days;
  if (st === "long") return ["comprado", "on", `precio ${pct(dist)} sobre la media de ${sma}d · peso ${pctU(w, 0)}`];
  return ["afuera", "off", `precio ${pct(dist)} vs. media de ${sma}d: no compra`];
}

function carryWhy(c, k) {
  const a = c.act[k], apr = c.apr[k], s = S.data.settings;
  const held = c.cNot[k] != null;
  if (a == null || a === "off") return ["—", "", "carry no activo"];
  if (a === "wait") return ["espera", "", "entrenando el modelo con historia"];
  const ap = `APR predicho ${pctU(apr)}`;
  if (a === "open") return held ? ["abre", "on", `${ap} > ${pctU(s.entry_apr, 0)}`] : ["candidata", "", `${ap}, sin cupo o capital`];
  if (a === "close") return ["cierra", "off", `${ap} < ${pctU(s.exit_apr, 0)}`];
  if (a === "rotate_out") return ["rota", "off", "sale para dejar lugar a una mejor"];
  return held ? ["mantiene", "on", `${ap} · cobrando funding`] : ["afuera", "", `${ap}: no alcanza ${pctU(s.entry_apr, 0)}`];
}

function renderThinking(run, i) {
  const d = S.data, st = S.runKey.split("/")[0];
  $("thinkingAt").textContent = when(d.ts[i]);
  $("thinking").innerHTML = d.coins.map((coin, j) => {
    const c = run.coins[coin];
    const lines = [];
    if (st !== "carry") { const [p, k, why] = trendWhy(c, i); lines.push(`<div class="line"><span class="k">Tendencia</span><span class="pill ${k}">${p}</span><span class="why">${why}</span></div>`); }
    if (st !== "trend") { const [p, k, why] = carryWhy(c, i); lines.push(`<div class="line"><span class="k">Carry</span><span class="pill ${k}">${p}</span><span class="why">${why}</span></div>`); }
    return `<div class="coin" style="--c:${coinColor(coin, j)}"><div class="head"><span>${coin}</span><span class="mono muted">$${px(d.price[coin][i])}</span></div>${lines.join("")}</div>`;
  }).join("");
}

function renderPositions(run, i) {
  const d = S.data, rows = [];
  d.coins.forEach((coin, j) => {
    const c = run.coins[coin];
    if (c.tVal[i] != null) rows.push(`<tr><td class="l"><span class="dot" style="--c:${coinColor(coin, j)}"></span>${coin}</td><td class="l">Tendencia (spot)</td><td>${usd(c.tVal[i])}</td><td class="${cls(c.tPnl[i])}">${sgnUsd(c.tPnl[i])}</td></tr>`);
    if (c.cNot[i] != null) rows.push(`<tr><td class="l"><span class="dot" style="--c:${coinColor(coin, j)}"></span>${coin}</td><td class="l">Carry (spot + short perp)</td><td>${usd(c.cNot[i])}</td><td class="${cls(c.cPnl[i])}">${sgnUsd(c.cPnl[i])}</td></tr>`);
  });
  $("positions").innerHTML = `<thead><tr><th class="l">Moneda</th><th class="l">Tipo</th><th>Tamaño</th><th>P&amp;L</th></tr></thead><tbody>${rows.join("") || `<tr><td colspan="4" class="empty">Sin posiciones: todo en efectivo.</td></tr>`}</tbody>`;
  $("posNote").textContent = rows.length ? `${rows.length} abierta${rows.length > 1 ? "s" : ""}` : "";
}

function renderByCoin(run, i) {
  const d = S.data;
  const rows = d.coins.map((coin, j) => {
    const c = run.coins[coin];
    const tr = run.trades.filter((t) => t.c === coin && t.i <= i);
    const real = tr.filter((t) => t.a === "close").reduce((a, t) => a + (t.pnl || 0), 0);
    const open = (c.cPnl[i] || 0) + (c.tPnl[i] || 0);
    const p0 = d.price[coin].find((v) => v != null);
    const mv = d.price[coin][i] / p0 - 1;
    return `<tr><td class="l"><span class="dot" style="--c:${coinColor(coin, j)}"></span>${coin}</td><td>${tr.length}</td><td class="${cls(real)}">${sgnUsd(real)}</td><td class="${cls(open)}">${sgnUsd(open)}</td><td class="${cls(mv)}">${pct(mv)}</td></tr>`;
  });
  $("bycoin").innerHTML = `<thead><tr><th class="l">Moneda</th><th>Ops.</th><th>Realizado</th><th>Abierto</th><th>Precio desde inicio</th></tr></thead><tbody>${rows.join("")}</tbody>`;
}

const ACTION = { open: "Abre", close: "Cierra", resize: "Ajusta" };
function renderTrades(run, i) {
  const list = run.trades.filter((t) => t.i <= i);
  $("tradeCount").textContent = `${list.length} de ${run.trades.length}`;
  const shown = list.slice(-300).reverse();
  const d = S.data;
  const rows = shown.map((t) => {
    const j = d.coins.indexOf(t.c);
    const kind = t.st === "trend" ? `Tendencia · ${t.side === "buy" ? "compra" : "vende"}` : "Carry";
    const detail = t.a === "close" && t.st !== "trend"
      ? `<span class="sub2">funding ${sgnUsd(t.f)} · basis ${sgnUsd(t.b)} · ${t.per ?? 0} períodos</span>` : "";
    return `<tr><td class="l mono">${when(d.ts[t.i])}</td><td class="l"><span class="dot" style="--c:${coinColor(t.c, j)}"></span>${t.c}</td><td class="l">${ACTION[t.a] || t.a}<span class="sub2">${kind}</span></td><td>${usd(t.n)}</td><td>$${px(t.px)}</td><td>${usd(t.cost)}</td><td class="${cls(t.pnl)}">${t.pnl == null ? "—" : sgnUsd(t.pnl)}${detail}</td><td class="why">${esc(t.why)}</td></tr>`;
  });
  $("trades").innerHTML = `<thead><tr><th class="l">Fecha (UTC)</th><th class="l">Moneda</th><th class="l">Acción</th><th>Monto</th><th>Precio</th><th>Costo</th><th>P&amp;L</th><th class="l">Por qué</th></tr></thead><tbody>${rows.join("") || `<tr><td colspan="8" class="empty">Todavía no operó.</td></tr>`}</tbody>`;
}

function renderLive(live) {
  const d = S.data;
  if (!live || !live.coins || !Object.keys(live.coins).length) {
    $("live").innerHTML = `<tbody><tr><td class="empty">${d && d.synthetic ? "Modo demo: sin mercado en vivo." : "Sin datos en vivo."}</td></tr></tbody>`;
    $("liveAt").textContent = "";
  } else {
    const rows = Object.entries(live.coins).map(([c, v], j) => v.error
      ? `<tr><td class="l"><span class="dot" style="--c:${coinColor(c, j)}"></span>${c}</td><td colspan="4" class="why">${esc(v.error)}</td></tr>`
      : `<tr><td class="l"><span class="dot" style="--c:${coinColor(c, j)}"></span>${c}</td><td>$${px(v.spot)}</td><td>$${px(v.perp)}</td><td class="${cls(v.basis)}">${pct(v.basis, 3)}</td><td class="${cls(v.fundingApr)}">${pctU(v.fundingApr)}</td></tr>`);
    $("live").innerHTML = `<thead><tr><th class="l">Moneda</th><th>Spot</th><th>Perp</th><th>Basis</th><th>Funding anual</th></tr></thead><tbody>${rows.join("")}</tbody>`;
    $("liveAt").textContent = live.at ? `al ${when(live.at)} UTC` : "";
  }
  if (d) $("dataInfo").textContent = `Spot: ${d.settings.spot_exchange} · Perp: ${d.settings.perp_exchange} · ${d.ts.length} pasos de ${d.settings.bucket_hours}h · comisiones ${pctU(d.settings.fee_spot, 2)} / ${pctU(d.settings.fee_perp, 3)} + slippage ${pctU(d.settings.slippage, 2)}`;
}

async function refreshLive() {
  if (!S.data || S.data.synthetic) return;
  try { S.live = await getJSON("/api/live"); renderLive(S.live); } catch { /* keep the snapshot from results */ }
}

// ---------- render loop ----------
function render() {
  if (!S.data || S.pending) return;
  S.pending = true;
  requestAnimationFrame(() => {
    S.pending = false;
    const run = S.data.runs[S.runKey], i = S.cur;
    $("cursor").value = i;
    $("clock").textContent = `${when(S.data.ts[i])} UTC · ${i + 1}/${S.data.ts.length}`;
    renderKpis(run, i);
    renderThinking(run, i);
    renderPositions(run, i);
    renderByCoin(run, i);
    renderTrades(run, i);
    updateCharts();
  });
}

function setCursor(i) {
  S.cur = Math.max(0, Math.min(S.data.ts.length - 1, i));
  if (S.cur >= S.data.ts.length - 1) pause();
  render();
}

function play() {
  if (!S.data) return;
  if (S.cur >= S.data.ts.length - 1) S.cur = 0;
  S.playing = true;
  $("play").textContent = "❚❚ Pausa";
  $("play").setAttribute("aria-label", "Pausar");
  let last = performance.now(), acc = 0;
  const tick = (now) => {
    if (!S.playing) return;
    acc += ((now - last) / 1000) * S.speed;
    last = now;
    if (acc >= 1) { const n = Math.floor(acc); acc -= n; setCursor(S.cur + n); }
    S.timer = requestAnimationFrame(tick);
  };
  S.timer = requestAnimationFrame(tick);
}

function pause() {
  S.playing = false;
  cancelAnimationFrame(S.timer);
  $("play").textContent = "▶ Reproducir";
  $("play").setAttribute("aria-label", "Reproducir");
}

// ---------- updating ----------
async function triggerUpdate() {
  const btn = $("refresh");
  btn.disabled = true;
  btn.textContent = "Actualizando…";
  try {
    const r = await getJSON("/api/update", { method: "POST" });
    if (r.started) await waitForUpdate();
    await loadResults(true);
  } catch (e) {
    notice(`No se pudo actualizar: ${esc(e.message)}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Actualizar datos";
  }
}

async function waitForUpdate() {
  for (;;) {
    await new Promise((r) => setTimeout(r, 3000));
    const h = await getJSON("/api/health").catch(() => null);
    if (h && !h.updating) {
      if (h.last_update && !h.last_update.ok) throw new Error(h.last_update.error);
      return;
    }
  }
}

// ---------- wiring ----------
$("play").onclick = () => (S.playing ? pause() : play());
$("back").onclick = () => { pause(); setCursor(S.cur - Math.max(1, Math.round(S.speed / 2))); };
$("fwd").onclick = () => { pause(); setCursor(S.cur + Math.max(1, Math.round(S.speed / 2))); };
$("end").onclick = () => { pause(); setCursor(S.data.ts.length - 1); };
$("speed").onchange = (e) => { S.speed = Number(e.target.value); };
$("cursor").oninput = (e) => { pause(); setCursor(Number(e.target.value)); };
$("model").onchange = (e) => chooseRun(S.runKey.split("/")[0], e.target.value);
document.querySelectorAll("#strategy button").forEach((b) => { b.onclick = () => chooseRun(b.dataset.v, $("model").value); });
$("refresh").onclick = triggerUpdate;
document.addEventListener("keydown", (e) => {
  if (e.target.closest("input, select, textarea") || !S.data) return;
  if (e.key === " ") { e.preventDefault(); S.playing ? pause() : play(); }
  else if (e.key === "ArrowRight") setCursor(S.cur + 1);
  else if (e.key === "ArrowLeft") setCursor(S.cur - 1);
});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { if (S.data) { buildCharts(); render(); } });

(async function boot() {
  let ok = await loadResults();
  if (ok) { S.cur = S.data.ts.length - 1; render(); }
  while (!ok) {  // the first update may still be running on the server
    await new Promise((r) => setTimeout(r, 5000));
    ok = await loadResults();
  }
  refreshLive();
  setInterval(refreshLive, 60_000);
  setInterval(async () => {  // pick up scheduled updates without reloading the page
    const h = await getJSON("/api/health").catch(() => null);
    if (h && h.results_age_minutes != null && S.data && h.results_age_minutes < 2 && !S.playing) loadResults(true);
  }, 120_000);
})();
