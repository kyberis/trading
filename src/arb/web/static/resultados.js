/* Comparison page: every registered strategy, backtested with its default parameters over
   the same shared price/funding history (/api/results, built by `arb update`). */
"use strict";

const $ = (id) => document.getElementById(id);
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const STRAT_LABEL = { carry: "Carry", trend: "Tendencia", combined: "Combinada" };
const PALETTE = ["--accent", "--btc", "--eth", "--sol", "--bh"];

const usd = (v, d = 0) => v == null ? "—" : (v < 0 ? "−" : "") + "$" + Math.abs(v).toLocaleString("es-AR", { maximumFractionDigits: d });
const pct = (v, d = 1) => v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(d) + "%";
const pctU = (v, d = 1) => v == null ? "—" : (v * 100).toFixed(d) + "%";
const px = (v) => v == null ? "—" : v >= 1000 ? v.toLocaleString("es-AR", { maximumFractionDigits: 0 }) : v.toLocaleString("es-AR", { maximumFractionDigits: 2 });
const cls = (v) => v == null || Math.abs(v) < 1e-9 ? "" : v > 0 ? "pos" : "neg";
const when = (s) => s ? s.replace("T", " ").slice(0, 16) : "—";
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));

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

function renderCompare(d) {
  const rows = Object.entries(d.runs).map(([key, run]) => {
    const st = run.stats, [strategy, model] = key.split("/");
    return `<tr>
      <td class="l">${STRAT_LABEL[strategy] || strategy}<span class="sub2">${model}</span></td>
      <td class="${cls(st.total_return)}">${pct(st.total_return, 1)}</td>
      <td class="${cls(st.apr_on_capital)}">${pct(st.apr_on_capital, 1)}</td>
      <td class="neg">${pct(st.max_drawdown, 1)}</td>
      <td>${st.sharpe.toFixed(2)}</td>
      <td>${st.trades_closed}</td>
      <td>${st.win_rate == null ? "—" : pctU(st.win_rate, 0)}</td>
      <td>${usd(st.costs)}</td>
      <td class="l"><a href="/?strategy=${strategy}">Probar en vivo →</a></td>
    </tr>`;
  });
  $("compare").innerHTML = `<thead><tr><th class="l">Estrategia</th><th>Retorno</th><th>APR</th>
    <th>Peor caída</th><th>Sharpe</th><th>Operaciones</th><th>% ganadas</th><th>Costos</th><th></th></tr></thead>
    <tbody>${rows.join("")}</tbody>`;
}

function buildChart(d) {
  const keys = Object.keys(d.runs);
  const datasets = keys.map((key, i) => ({
    label: `${STRAT_LABEL[key.split("/")[0]] || key} (${key.split("/")[1]})`,
    borderColor: css(PALETTE[i % PALETTE.length]), borderWidth: 1.8,
    data: d.runs[key].series.equity.map((y, x) => ({ x, y })),
  }));
  new Chart($("eqChart"), {
    type: "line",
    data: { datasets },
    options: {
      animation: false, responsive: true, maintainAspectRatio: false, parsing: false, normalized: true,
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { display: false },
        tooltip: { callbacks: { title: (it) => when(d.ts[it[0].parsed.x]), label: (it) => ` ${it.dataset.label}: ${usd(it.parsed.y)}` } } },
      scales: {
        x: { type: "linear", min: 0, max: d.ts.length - 1, grid: { display: false },
             ticks: { color: css("--muted"), maxTicksLimit: 8, callback: (v) => (d.ts[Math.round(v)] || "").slice(0, 7) } },
        y: { grid: { color: css("--line") }, ticks: { color: css("--muted"), callback: (v) => usd(v) } },
      },
      elements: { point: { radius: 0 }, line: { tension: 0 } },
    },
  });
  $("eqLegend").innerHTML = datasets.map((ds) => `<span><i style="background:${ds.borderColor}"></i>${esc(ds.label)}</span>`).join("");
}

function renderLive(live) {
  if (!live || !live.coins || !Object.keys(live.coins).length) {
    $("live").innerHTML = `<tbody><tr><td class="empty">Sin datos en vivo.</td></tr></tbody>`;
    return;
  }
  const rows = Object.entries(live.coins).map(([c, v]) => v.error
    ? `<tr><td class="l">${c}</td><td colspan="4" class="why">${esc(v.error)}</td></tr>`
    : `<tr><td class="l">${c}</td><td>$${px(v.spot)}</td><td>$${px(v.perp)}</td><td class="${cls(v.basis)}">${pct(v.basis, 3)}</td><td class="${cls(v.fundingApr)}">${pctU(v.fundingApr)}</td></tr>`);
  $("live").innerHTML = `<thead><tr><th class="l">Moneda</th><th>Spot</th><th>Perp</th><th>Basis</th><th>Funding anual</th></tr></thead><tbody>${rows.join("")}</tbody>`;
  $("liveAt").textContent = live.at ? `al ${when(live.at)} UTC` : "";
}

async function load() {
  try {
    const d = await getJSON("/api/results");
    $("sub").textContent = `${d.coins.join(" · ")} · datos hasta ${when(d.data_until)} UTC · calculado ${when(d.generated_at)}`;
    renderCompare(d);
    buildChart(d);
    renderLive(d.live);
  } catch (e) {
    $("sub").textContent = "Sin resultados todavía";
    notice(esc(e.message) + (e.body && e.body.updating ? " Se recarga sola cuando termine." : ""));
  }
}

async function triggerUpdate() {
  const btn = $("refresh");
  btn.disabled = true;
  btn.textContent = "Actualizando…";
  try {
    const r = await getJSON("/api/update", { method: "POST" });
    if (r.started) {
      for (;;) {
        await new Promise((res) => setTimeout(res, 3000));
        const h = await getJSON("/api/health").catch(() => null);
        if (h && !h.updating) {
          if (h.last_update && !h.last_update.ok) throw new Error(h.last_update.error);
          break;
        }
      }
    }
    await load();
  } catch (e) {
    notice(`No se pudo actualizar: ${esc(e.message)}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Actualizar datos";
  }
}

$("refresh").onclick = triggerUpdate;
load();
