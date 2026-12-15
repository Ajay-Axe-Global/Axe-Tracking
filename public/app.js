// Axe-Tracking: navigation, Dashboard, Results, Run history.
// All values are inserted as text (never as HTML).
const $ = (id) => document.getElementById(id);
const dash = { results: [], outcome: null, states: [], busy: false, clients: [], client: "", running: false, sel: new Set() };

// terminals ticked for the next run (kept in the browser between visits)
const SOURCES = ["ECT", "RWG", "APM"];
let picked = (() => {
  try { const v = JSON.parse(localStorage.getItem("axe.sources")); if (Array.isArray(v) && v.length) return v; } catch (e) {}
  return [...SOURCES];
})();

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const c of children) {
    if (c == null) continue;
    e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return e;
}

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.message || data.error || r.statusText), { code: data.error });
  return data;
}

const fmt = (s) => (s ? s.replace("T", " ").slice(0, 16) : "");
const day = (s) => (s ? s.slice(0, 10).split("-").reverse().join("-") : "");
const clientName = (key) => (dash.clients.find((c) => c.key === key) || {}).name || key || "";

// ─── navigation ──────────────────────────────────────────────────────────────
const TABS = ["dashboard", "results", "email", "runs"];

function showTab(name) {
  if (!TABS.includes(name)) name = "dashboard";
  document.querySelectorAll(".nav").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  for (const t of TABS) $("tab-" + t).hidden = t !== name;
  const params = new URLSearchParams(location.search);
  params.set("tab", name);
  history.replaceState(null, "", "?" + params);
  if (name === "email" && window.Email) window.Email.open();
  if (name === "results") loadResults();
}
document.querySelectorAll(".nav").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ─── dashboard ───────────────────────────────────────────────────────────────
// each block redraws only when its own data changed, so nothing flickers during a run
const drawn = {};
function changed(key, value) {
  const sig = JSON.stringify(value);
  if (drawn[key] === sig) return false;
  drawn[key] = sig;
  return true;
}

async function loadSummary() {
  const s = await api("/api/summary");
  dash.states = s.workflow_states;
  dash.clients = s.clients;

  if (changed("master", [s.master_date, s.master])) {
    $("master").textContent = s.master_date
      ? `Latest master data: ${day(s.master_date)}`
      : "No master data yet. Run the terminals first.";
    $("master-sources").replaceChildren(...SOURCES.map((src) => {
      const m = s.master.find((x) => x.source === src);
      const box = el("input", { type: "checkbox", "data-job": "1",
        onchange: (e) => togglePick(src, e.target.checked) });
      box.checked = picked.includes(src);
      box.disabled = dash.running;
      return el("label", { class: "source pick", title: "Tick to include in the next run" },
        el("div", { class: "s-name" }, box, " ", src),
        m ? el("div", { class: "s-val" }, `${m.n} calls`) : el("div", { class: "s-val none" }, "no data"),
        m ? el("div", { class: "s-date" + (m.run_date === s.master_date ? "" : " old") }, `fetched ${day(m.run_date)}`) : null);
    }));
    updateTerminalButton();
  }

  if (changed("profile", s.profile)) showProfile(s.profile);

  if (changed("clients", [s.clients, s.client_stats, !!s.master_date])) {
    $("clients").replaceChildren(...s.clients.map((c) => clientCard(c, s.client_stats[c.key] || {}, !!s.master_date)));
  }

  const sel = $("client-filter");
  if (!sel.childElementCount) {
    sel.append(el("option", { value: "" }, "All clients"));
    for (const c of s.clients) sel.append(el("option", { value: c.key }, c.name));
  }
  sel.value = dash.client;

  if (!changed("runs", s.runs)) return;
  $("runs").replaceChildren(...(s.runs.length ? s.runs.map((r) => el("tr", {},
    el("td", {}, String(r.id)), el("td", {}, r.run_type), el("td", {}, clientName(r.client)),
    el("td", {}, day(r.run_date)), el("td", { class: "st-" + r.status }, r.status),
    el("td", { class: "note" }, r.message || ""), el("td", {}, fmt(r.started_at)), el("td", {}, fmt(r.finished_at))))
    : [el("tr", {}, el("td", { colspan: "8", class: "empty-row" }, "No runs yet."))]));
}

function clientCard(c, st, hasMaster) {
  const total = st.total || 0, review = st.review || 0;
  const last = st.last_run;
  let lastText = "Not run yet";
  if (last) {
    lastText = `Last run ${fmt(last.started_at)}: ${last.status}`;
    if (last.status === "running" && last.message) lastText += ` (${last.message})`;
    if (last.status === "failed" && last.message) lastText += `: ${last.message}`;
  }
  return el("div", { class: "client" },
    el("div", {}, el("div", { class: "name" }, c.name), el("div", { class: "portal" }, c.portal)),
    el("div", { class: "stats" },
      el("div", { class: "stat" }, el("b", {}, String(total)), el("span", {}, "shipments")),
      el("div", { class: "stat closed" }, el("b", {}, String(total - review)), el("span", {}, "closed")),
      el("div", { class: "stat review" }, el("b", {}, String(review)), el("span", {}, "to review"))),
    el("div", { class: "last" }, lastText),
    el("div", { class: "actions" },
      (() => {
        const b = el("button", { class: "primary", "data-job": "1", title: hasMaster ? "" : "Run the terminals first",
                                 onclick: () => runClient(c.key) }, "Run");
        b.disabled = dash.running;                      // one job at a time
        return b;
      })(),
      el("button", { onclick: () => { dash.client = c.key; dash.outcome = null; showTab("results"); } }, "View results")));
}

function togglePick(src, on) {
  picked = SOURCES.filter((x) => (x === src ? on : picked.includes(x)));
  localStorage.setItem("axe.sources", JSON.stringify(picked));
  updateTerminalButton();
}

function updateTerminalButton() {
  const b = $("btn-terminals");
  b.textContent = picked.length === SOURCES.length ? "Run terminals"
    : picked.length ? `Run ${picked.join(", ")}` : "Tick a terminal";
  b.disabled = dash.running || !picked.length;
}

// shared Google profile for the client portals
function showProfile(p) {
  const box = $("profile-banner");
  const texts = {
    missing: ["Google profile not set up", "No Google profile on this machine yet. Click 'Set up profile' before running a client: it signs in to Google once, the portals reuse it."],
    needs_setup: ["Google profile needs a new sign-in", p.note ? ` ${p.note}. Click 'Set up profile' and complete Google's 2-step check in the browser window.` : ""],
    unknown: ["Google profile not checked yet", "A profile is present. Run a client, or click 'Set up profile' to check the Google sign-in."],
  };
  const t = texts[p.state];
  box.hidden = !t;
  if (!t) return;
  box.className = "notice " + (p.state === "unknown" ? "info" : "warn");
  $("profile-title").textContent = t[0];
  $("profile-note").textContent = " " + t[1].trim();
}

async function setupProfile() {
  if (!confirm("Open a browser and sign the shared Google profile in? Complete Google's 2-step check in that window if asked.")) return;
  try { await api("/api/setup/profile", { method: "POST" }); dash.busy = true; pollJob(); }
  catch (e) { alert(e.message); }
}
$("btn-profile").addEventListener("click", setupProfile);

async function runTerminals() {
  if (!picked.length) return;
  try { await api("/api/run/terminals", { method: "POST", body: JSON.stringify({ sources: picked }) }); pollJob(); }
  catch (e) { alert(e.message); }
}

async function runClient(key) {
  const mode = $("mail-only").checked ? "mail" : "full";
  try { await api(`/api/run/client/${key}`, { method: "POST", body: JSON.stringify({ mode }) }); pollJob(); }
  catch (e) { alert(e.message); }
}

async function pollJob() {
  const j = await api("/api/job");
  const badge = $("job");
  const cls = j.running ? "job busy" : "job idle";
  const txt = j.running ? `Running: ${j.name}`
    : j.name ? `Last job: ${j.name} (${j.exit_code === 0 ? "finished" : "exit " + j.exit_code})` : "No job running";
  $("btn-stop").hidden = !j.running;
  if (badge.className !== cls) badge.className = cls;
  if (badge.textContent !== txt) badge.textContent = txt;
  const logText = j.log.join("\n");
  if (j.log.length && $("log").textContent !== logText) { const log = $("log"); log.textContent = logText; log.scrollTop = log.scrollHeight; }
  showCodeRequest(j.code_request);
  if (dash.running !== j.running) {                     // flip buttons only when the state changes
    dash.running = j.running;
    document.querySelectorAll("[data-job]").forEach((b) => (b.disabled = j.running));
    updateTerminalButton();
    updateNotifyButton();
  }
  if (j.running || dash.busy) await loadSummary();
  if (dash.busy && !j.running && !$("tab-results").hidden) await loadResults();
  dash.busy = j.running;
  if (j.running) setTimeout(pollJob, j.code_request ? 1500 : 2500);
}

// ─── authenticator code popup (ECT / RWG MFA) ────────────────────────────────
let codeRequestId = null;

function showCodeRequest(req) {
  const box = $("mfa");
  if (!req) { box.hidden = true; codeRequestId = null; return; }
  if (req.id === codeRequestId) return;                 // already showing this request
  codeRequestId = req.id;
  $("mfa-source").textContent = `${req.source} login`;
  $("mfa-title").textContent = `Enter the ${req.source} authenticator code`;
  $("mfa-prompt").textContent = req.prompt || "";
  $("mfa-code").value = "";
  $("mfa-error").textContent = "";
  box.hidden = false;
  $("mfa-code").focus();
}

async function sendCode(code) {
  if (!codeRequestId) return;
  try {
    await api("/api/mfa", { method: "POST", body: JSON.stringify({ id: codeRequestId, code }) });
    $("mfa").hidden = true;
  } catch (e) {
    $("mfa-error").textContent = e.message;
  }
}

$("mfa-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const code = $("mfa-code").value.trim();
  if (!/^\d{4,10}$/.test(code)) { $("mfa-error").textContent = "Enter the digits from the authenticator app."; return; }
  sendCode(code);
});
$("mfa-browser").addEventListener("click", () => sendCode(""));

// ─── results ─────────────────────────────────────────────────────────────────
async function loadResults() {
  $("client-filter").value = dash.client;
  $("results-title").textContent = dash.client ? `Results: ${clientName(dash.client)}` : "Results";
  dash.results = await api("/api/results?client=" + encodeURIComponent(dash.client));
  render();
}

function render() {
  const q = $("search").value.trim().toLowerCase();
  const reviewOnly = $("review-only").checked;
  let rows = dash.results.filter((r) => {
    if (reviewOnly && !r.needs_review) return false;
    if (!q) return true;
    const ctx = JSON.parse(r.context_json || "{}");
    return [r.shipment_id, r.vessel, r.terminal, r.visit_no, r.container_no, ctx.customer]
      .some((v) => (v || "").toLowerCase().includes(q));
  });

  const counts = {};
  rows.forEach((r) => (counts[r.outcome] = (counts[r.outcome] || 0) + 1));
  const closed = counts.NO_DEVIATION || 0;
  const chips = [el("span", { class: "chip" + (dash.outcome ? "" : " active"), onclick: () => { dash.outcome = null; render(); } },
    `All ${rows.length}  ·  ${closed} closed  ·  ${rows.length - closed} to review`)];
  for (const [k, n] of Object.entries(counts).sort((a, b) => b[1] - a[1])) {
    chips.push(el("span", { class: "chip" + (dash.outcome === k ? " active" : ""), onclick: () => { dash.outcome = k; render(); } }, `${k}  ${n}`));
  }
  $("counts").replaceChildren(...(dash.results.length ? chips : []));
  if (dash.outcome) rows = rows.filter((r) => r.outcome === dash.outcome);

  if (!rows.length) {
    $("rows").replaceChildren(el("tr", {}, el("td", { colspan: "15", class: "empty-row" },
      dash.results.length ? "No rows match the filter." : "No results yet. Run the terminals, then run a client from the Dashboard.")));
    return;
  }
  $("rows").replaceChildren(...rows.map((r) => {
    const dev = r.deviation_days;
    const sel = el("select", { onchange: (e) => setState(r.id, e.target.value) },
      ...dash.states.map((s) => { const o = el("option", { value: s }, s.replace("_", " ")); if (s === r.workflow_state) o.selected = true; return o; }));
    const box = el("input", { type: "checkbox", onchange: (e) => pick(r.id, e.target.checked) });
    box.disabled = !canPost(r);
    box.checked = dash.sel.has(r.id);
    box.title = canPost(r) ? "Select to post the ETA change in the portal" : "Nothing to post for this row";
    return el("tr", {},
      el("td", { class: "pick" }, box),
      el("td", {}, clientName(r.client)), el("td", {}, r.shipment_id), el("td", {}, r.container_no || ""),
      el("td", {}, r.vessel || ""), el("td", {}, r.terminal || ""),
      el("td", {}, day(r.client_eta)),
      el("td", {}, r.terminal_eta ? `${day(r.terminal_eta)} ${r.eta_kind || ""}` : ""),
      el("td", {}, day(r.terminal_etd)),
      el("td", { class: "num " + (dev > 0 ? "dev-pos" : dev < 0 ? "dev-neg" : "") }, dev == null ? "" : (dev > 0 ? "+" : "") + dev),
      el("td", {}, el("span", { class: "badge o-" + r.outcome }, r.outcome)),
      el("td", {}, r.match_tier || ""), el("td", { class: "note" }, r.note || ""),
      el("td", { class: "note " + portalClass(r.portal_status) }, r.portal_status ? `${r.portal_status} (${fmt(r.portal_at)})` : ""),
      el("td", {}, sel));
  }));
  updateNotifyButton(rows);
}

// ─── post ETA changes in the client portals ─────────────────────────────────
const portalClass = (s) => (!s ? "" : s.startsWith("done") ? "st-ok" : s.startsWith("failed") ? "st-failed" : "");

function canPost(r) {
  const c = dash.clients.find((x) => x.key === r.client);
  return !!(c && r.client_eta && r.terminal_eta && r.deviation_days);
}

function pick(id, on) {
  on ? dash.sel.add(id) : dash.sel.delete(id);
  updateNotifyButton();
}

function updateNotifyButton(visibleRows) {
  const ids = new Set(dash.results.map((r) => r.id));
  for (const id of [...dash.sel]) if (!ids.has(id)) dash.sel.delete(id);   // drop rows no longer listed
  const n = dash.sel.size;
  const b = $("btn-notify");
  b.textContent = n ? `Update portal (${n})` : "Update portal";
  b.disabled = dash.running || !n;
  if (visibleRows) {
    const postable = visibleRows.filter(canPost);
    $("pick-all").checked = postable.length > 0 && postable.every((r) => dash.sel.has(r.id));
  }
}

$("pick-all").addEventListener("change", (e) => {
  const visible = [...document.querySelectorAll("#rows td.pick input")];
  dash.results.filter(canPost).forEach((r) => (e.target.checked ? dash.sel.add(r.id) : dash.sel.delete(r.id)));
  visible.forEach((b) => { if (!b.disabled) b.checked = e.target.checked; });
  render();
});

$("btn-notify").addEventListener("click", async () => {
  const ids = [...dash.sel];
  if (!ids.length) return;
  const dry = $("notify-dry").checked;
  const ships = new Set(dash.results.filter((r) => dash.sel.has(r.id)).map((r) => r.client + r.shipment_id)).size;
  const msg = dry
    ? `Test ${ships} shipment(s) in the portals? The arrival date is filled but not saved, the message is typed but not sent.`
    : `Update ${ships} shipment(s) in the portals? The arrival date is saved (Manual), the assignees are added as watchers and the message is sent (no message for Asia Express Food).`;
  if (!confirm(msg)) return;
  try {
    await api("/api/notify", { method: "POST", body: JSON.stringify({ ids, dry_run: dry }) });
    dash.sel.clear();
    dash.busy = true;
    pollJob();
  } catch (e) { alert(e.message); }
});

async function setState(id, value) {
  try { await api(`/api/results/${id}/state`, { method: "POST", body: JSON.stringify({ state: value }) }); }
  catch (e) { alert(e.message); }
}

$("btn-terminals").addEventListener("click", runTerminals);
$("btn-stop").addEventListener("click", async () => {
  if (!confirm("Stop the running job? Its browser windows are closed.")) return;
  try { await api("/api/job/stop", { method: "POST" }); lastSummary = ""; pollJob(); }
  catch (e) { alert(e.message); }
});
$("client-filter").addEventListener("change", () => { dash.client = $("client-filter").value; dash.outcome = null; loadResults(); });
$("search").addEventListener("input", render);
$("review-only").addEventListener("change", render);

// email.js loads after this file: open the start tab once both are ready
window.addEventListener("DOMContentLoaded", async () => {
  await loadSummary();
  showTab(new URLSearchParams(location.search).get("tab") || "dashboard");
  pollJob();
});
