/* Setup wizard: pick a strategy, demo/real mode and parameters, then start a run. */
"use strict";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));

const S = { strategies: [], chosen: null, mode: "demo" };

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

function renderCards() {
  $("strategyCards").innerHTML = S.strategies.map((st) => `
    <label class="card${st.key === S.chosen ? " chosen" : ""}">
      <input type="radio" name="strategy" value="${st.key}" ${st.key === S.chosen ? "checked" : ""}>
      <div class="ct"><b>${esc(st.label)}</b><p class="muted small">${esc(st.description)}</p></div>
    </label>`).join("");
  document.querySelectorAll('input[name="strategy"]').forEach((r) => {
    r.onchange = () => { S.chosen = r.value; renderCards(); renderParams(); };
  });
}

function field(p) {
  const v = p.default;
  if (p.kind === "select") {
    return `<label class="pf">${esc(p.label)}
      <select data-field="${p.field}" data-kind="select">${p.options.map((o) => `<option value="${o}" ${o === v ? "selected" : ""}>${o}</option>`).join("")}</select>
      ${p.help ? `<span class="small">${esc(p.help)}</span>` : ""}</label>`;
  }
  const isPct = p.kind === "percent";
  const step = isPct ? Math.round((p.step ?? 0.01) * 100) : (p.step ?? 1);
  const shown = isPct ? Math.round(v * 100) : v;
  const min = p.min == null ? "" : (isPct ? Math.round(p.min * 100) : p.min);
  const max = p.max == null ? "" : (isPct ? Math.round(p.max * 100) : p.max);
  return `<label class="pf">${esc(p.label)}${isPct ? " (%)" : ""}
    <input type="number" data-field="${p.field}" data-kind="${p.kind}" value="${shown}"
           min="${min}" max="${max}" step="${step}">
    ${p.help ? `<span class="small">${esc(p.help)}</span>` : ""}</label>`;
}

function renderParams() {
  const st = S.strategies.find((s) => s.key === S.chosen);
  $("params").innerHTML = st ? st.params.map(field).join("") : "";
}

function readParams() {
  const out = {};
  document.querySelectorAll("#params [data-field]").forEach((el) => {
    let v = el.dataset.kind === "select" ? el.value : Number(el.value);
    if (el.dataset.kind === "percent") v = v / 100;
    out[el.dataset.field] = v;
  });
  return out;
}

async function start() {
  if (!S.chosen) { notice("Elegí una estrategia."); return; }
  const btn = $("start");
  btn.disabled = true;
  $("startStatus").textContent = "Calculando el historial completo (puede tardar hasta un minuto)…";
  try {
    const params = readParams();
    const { run_id } = await getJSON("/api/runs", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ strategy: S.chosen, mode: S.mode, model: params.model || "ml", params }),
    });
    await waitReady(run_id);
    location.href = `/run/${run_id}`;
  } catch (e) {
    notice(esc(e.message));
    btn.disabled = false;
    $("startStatus").textContent = "";
  }
}

async function waitReady(runId) {
  for (;;) {
    const r = await fetch(`/api/runs/${runId}`);
    if (r.status === 202) { await new Promise((res) => setTimeout(res, 1500)); continue; }
    if (!r.ok) {
      const b = await r.json().catch(() => ({}));
      throw new Error(b.detail || b.error || "No se pudo calcular la simulación.");
    }
    return;
  }
}

document.querySelectorAll("#mode button").forEach((b) => {
  b.onclick = () => {
    if (b.disabled) return;
    S.mode = b.dataset.v;
    document.querySelectorAll("#mode button").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
  };
});
$("start").onclick = start;

(async function boot() {
  try {
    const [{ strategies }, health] = await Promise.all([getJSON("/api/strategies"), getJSON("/api/health")]);
    S.strategies = strategies;
    const wanted = new URLSearchParams(location.search).get("strategy");
    S.chosen = (wanted && strategies.some((x) => x.key === wanted)) ? wanted : (strategies[0]?.key || null);
    renderCards();
    renderParams();
    if (health.vercel) {
      $("start").disabled = true;
      notice("Esta instancia corre en Vercel: las simulaciones interactivas necesitan un " +
             "servidor persistente. Usá <code>arb web</code> en tu máquina, o mirá la " +
             '<a href="/resultados">comparación por estrategia</a>.');
    }
  } catch (e) {
    notice(esc(e.message));
  }
})();
