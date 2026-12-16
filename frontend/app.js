/* Contractor Ops web UI - vanilla JS, calls the same REST API as the MCP server. */
"use strict";
const S = { companyId: localStorage.getItem("co.company") || "", key: localStorage.getItem("co.key") || "",
  name: localStorage.getItem("co.name") || "", jobs: [], codes: [], emps: [], jobId: localStorage.getItem("co.job") || "", me: null };
const $ = (q, el = document) => el.querySelector(q);
const $$ = (q, el = document) => Array.from(el.querySelectorAll(q));
const usd = n => (n == null ? "-" : (n < 0 ? "-$" : "$") + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const can = (...p) => !S.me || p.some(x => S.me.permissions.includes(x));
const today = () => { const d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 10); };

function headers(extra = {}) {
  const h = { "X-Channel": "web", ...extra };
  if (S.companyId) h["X-Company-Id"] = S.companyId;
  if (S.key) h["X-API-Key"] = S.key;
  if (S.name) h["X-Actor"] = S.name;
  return h;
}
async function api(path, opts = {}) {
  let res;
  try { res = await fetch(path, { credentials: "same-origin", ...opts, headers: headers(opts.headers || {}) }); }
  catch (_) { const err = new Error("You're offline"); err.offline = true; throw err; }
  if (res.status === 401) { showLogin(path === "/v1/auth/me" ? "" : i18n.t("auth.sessionEnded")); throw new Error("401"); }
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
      if (res.status === 403 && window.FirstLogin) window.FirstLogin.onForbidden(j); } catch (_) {}
    throw new Error(msg);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("json") ? res.json() : res;
}
let toastT;
function toast(msg, err = false) {
  const t = $("#toast"); t.textContent = msg; t.className = "show" + (err ? " err" : "");
  clearTimeout(toastT); toastT = setTimeout(() => (t.className = ""), 3200);
}
const fail = e => { if (e.message !== "401") toast(e.message, true); };

/* ---------- sign-in & roles ---------- */
const ROLE_LABEL = { owner: "Owner", pm: "Project Manager", bookkeeper: "Bookkeeper", superintendent: "Superintendent", field: "Field", subcontractor: "Subcontractor" };
function showLogin(msg) {
  $("#loginView").hidden = false; document.body.classList.add("locked");
  $("#loginMsg").textContent = msg || ""; loadDemo();
  /* v8.45.0: back to the neutral "Contractor Ops" sign-in screen after a tester signs out */
  if (document.body.classList.contains("tester-brand")) {
    document.body.classList.remove("tester-brand");
    const bt = $(".topbar .brand strong"); if (bt) { bt.textContent = "Contractor Ops"; bt.classList.remove("p2pmark"); }
    document.title = "Contractor Ops";
  }
  window.dispatchEvent(new Event("co:signed-out"));
  setTimeout(() => $("#loginForm").elements.username.focus(), 50);
}
function hideLogin() { $("#loginView").hidden = true; document.body.classList.remove("locked"); }
async function loadDemo() {
  try {
    const c = await (await fetch("/v1/auth/config")).json();
    $("#demoList").innerHTML = c.demo_accounts.length ? "<p class='fine'>Demo logins (SAMPLE data only) &mdash; tap to fill:</p>" +
      c.demo_accounts.map(d => `<button type="button" class="demo" data-u="${esc(d.username)}" data-p="${esc(d.password)}">
        <b>${ROLE_LABEL[d.role] || d.role}</b><span>${esc(d.username)}</span><small>${esc(d.password)}</small></button>`).join("") : "";
  } catch (_) { $("#demoList").innerHTML = ""; }
}
$("#loginForm").addEventListener("submit", async e => {
  e.preventDefault();
  const el = e.target.elements, btn = $("button[type=submit]", e.target);
  btn.disabled = true; $("#loginMsg").textContent = "";
  try {
    const res = await fetch("/v1/auth/login", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: el.username.value.trim(), password: el.password.value }) });
    const j = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(j.detail || res.statusText);
    el.password.value = ""; S.jobId = localStorage.getItem("co.job") || ""; await refreshAll();
    /* v8.52.0: outside logins (testers) reload once, so the server sends the page without company screens or branding */
    if (j.user && ["tester", "subcontractor", "customer"].indexOf(j.user.role) >= 0) { location.reload(); return; }
    toast(i18n.t("auth.signedIn", { name: j.user.display_name }));
  } catch (err) { $("#loginMsg").textContent = err.message === "Failed to fetch" ? i18n.t("auth.offline") : err.message; }
  finally { btn.disabled = false; }
});
document.addEventListener("click", e => {
  const d = e.target.closest("button.demo");
  if (d) { const f = $("#loginForm"); f.elements.username.value = d.dataset.u; f.elements.password.value = d.dataset.p; }
});
$("#logoutBtn").addEventListener("click", async () => {
  try { await fetch("/v1/auth/logout", { method: "POST", credentials: "same-origin" }); } catch (_) {}
  if (navigator.serviceWorker && navigator.serviceWorker.controller) navigator.serviceWorker.controller.postMessage("clear-api-cache");
  S.me = null; showLogin("Signed out.");
});
$("#useKeyLink").addEventListener("click", e => { e.preventDefault(); openSettings(); });
async function ensureMe() {
  try { S.me = await api("/v1/auth/me"); } catch (e) { if (e.message === "401") return false; throw e; }
  if (S.me.field_app_only) { location.replace("/field"); return false; }       /* v8.12.0: Field App Only logins (Field Crew by default) only ever use the Calhoun Field app */
  hideLogin();
  if (window.FirstLogin && window.FirstLogin.check(S.me)) return false;   /* v8.23.0: temporary login - set own password + PIN first */
  applyRole(); return true;
}
function applyRole() {
  const me = S.me;
  $$("#tabs button[data-tab]").forEach(b => (b.hidden = (!!b.dataset.perm && !can(...b.dataset.perm.split("|"))) ||
    (b.dataset.tab === "chat" && me.kind !== "user")));      // chat needs a personal login (messages carry the sender)
  const vis = $$("#tabs button[data-tab]").filter(b => !b.hidden);
  $("#tabs").style.gridTemplateColumns = `repeat(${Math.max(vis.length, 1)},minmax(${vis.length > 6 ? 64 : 0}px,1fr))`;   // many tabs: phones scroll the bar sideways
  $$("[data-perm]").forEach(el => { if (!el.closest("#tabs")) el.hidden = !can(...el.dataset.perm.split("|")); });
  const act = $$("#tabs button[data-tab]").find(b => b.classList.contains("active"));
  if (!act || act.hidden) showTab(location.hash ? location.hash.slice(1) : "");
  $("#companySelect").hidden = me.kind === "user";
  $("#logoutBtn").hidden = me.kind !== "user";
  $("#userChip").innerHTML = me.kind === "user"
    ? `<b>${esc(me.display_name)}</b><small>${ROLE_LABEL[me.role] || me.role}</small>`
    : `<b>${me.kind === "dev" ? "Local dev" : "API key"}</b><small>no login</small>`;
  document.body.dataset.role = me.role;
  if (me.role === "tester") {                            /* v8.30.0: testers see no company branding or company controls */
    const logo = $(".brand img.plaque"); if (logo) logo.hidden = true;
    $("#companyName").textContent = "Rendering";
    $("#settingsBtn").hidden = true; $("#companySelect").hidden = true;
    /* v8.45.0: tester-only branding - "Plan2Photo™" wordmark instead of "Contractor Ops" (owner/company logins unchanged) */
    const bt = $(".topbar .brand strong"); if (bt) { bt.textContent = "Plan2Photo™"; bt.classList.add("p2pmark"); }
    document.body.classList.add("tester-brand");
    document.title = "Plan2Photo™";
  }
  window.dispatchEvent(new Event("co:signed-in"));
  if (me.kind === "user") {
    S.name = me.display_name;
    $$(".myName").forEach(i => { i.value = me.display_name; i.readOnly = !can("receipts.view_all"); });
  }
}

/* ---------- boot ---------- */
async function loadCompanies() {
  const cos = await api("/v1/companies");
  if (!cos.find(c => String(c.id) === S.companyId)) S.companyId = cos.length ? String(cos[0].id) : "";
  $("#companySelect").innerHTML = cos.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  $("#companySelect").value = S.companyId;
  $("#companyName").textContent = (cos.find(c => String(c.id) === S.companyId) || {}).name || "";
}
async function loadRefs() {
  const empUrl = can("employees.rates") ? "/v1/employees?active_only=true" : can("crew.view") ? "/v1/crew" : null;
  [S.jobs, S.codes, S.emps] = await Promise.all([api("/v1/jobs"), api("/v1/cost-codes"),
    empUrl ? api(empUrl) : Promise.resolve(S.me && S.me.employee ? [S.me.employee] : [])]);
  const roleOrder = { field: 0, superintendent: 1, pm: 2, owner: 3, bookkeeper: 4 };
  S.emps.sort((a, b) => (roleOrder[a.role] - roleOrder[b.role]) || a.name.localeCompare(b.name));
  if (!S.jobs.find(j => String(j.id) === S.jobId)) S.jobId = S.jobs.length ? String(S.jobs[0].id) : "";
  const jobOpts = S.jobs.map(j => `<option value="${j.id}">${esc(j.job_number)} - ${esc(j.name)}</option>`).join("");
  $("#jobSelect").innerHTML = jobOpts || "<option value=''>No jobs yet</option>";
  $("#jobSelect").value = S.jobId;
  $$(".jobPick").forEach(s => { s.innerHTML = jobOpts; s.value = S.jobId; });
  const csi = S.codes.filter(c => c.active).map(c => `<option value="${c.code}">${esc(c.label)}</option>`).join("");
  $$(".csiPick").forEach(s => (s.innerHTML = csi));
  $$(".csiPickAuto").forEach(s => { const k = s.value; s.innerHTML = '<option value="">Auto-detect from description</option>' + csi; s.value = k; });
  $("#empPick").innerHTML = S.emps.map(e => `<option value="${e.id}">${esc(e.name)} (${e.role}${e.burdened_hourly_rate != null ? ", " + usd(e.burdened_hourly_rate) + "/hr" : ""})</option>`).join("")
    || "<option value=''>Your login isn't linked to a crew member - ask the office</option>";
  if (S.me && S.me.employee && !can("timesheets.submit_any")) $("#empPick").value = S.me.employee.id;
  $$(".myName").forEach(i => { if (!i.value) i.value = S.name; });
  $$("input[type=date]").forEach(i => { if (!i.value) i.value = today(); });
  calcTs();
  if (typeof initClockCrew === "function") initClockCrew();
}
async function refreshAll() {
  try {
    if (!(await ensureMe())) return;
    if (S.me.role === "tester") {                        // v8.30.0: testers only ever load their own private projects + rendering
      S.jobs = []; S.codes = []; S.emps = [];
      try { S.jobs = await api("/v1/tester/projects"); } catch (e) { fail(e); }
      if (!S.jobs.find(j => String(j.id) === String(S.jobId))) S.jobId = S.jobs.length ? String(S.jobs[0].id) : "";
      window.dispatchEvent(new Event("co:refs"));
      showTab("rendering");
      return;
    }
    if (S.me.role === "subcontractor") {                 // outside portal: no internal data is ever requested
      $("#companyName").textContent = (S.me.company || {}).name || "";
      if (typeof renderSubPortal === "function") await renderSubPortal();
      return;
    }
    await loadCompanies(); await loadRefs();
    window.dispatchEvent(new Event("co:refs"));            // jobs / cost codes loaded (S.jobId is set)
    await Promise.all([renderCosting(), renderQueues(), typeof renderCos === "function" ? renderCos() : null, typeof renderClock === "function" ? renderClock() : null]);
    if (typeof renderSetup === "function" && can("jobs.manage", "employees.manage", "users.manage")) await renderSetup();
  } catch (e) { fail(e); }
}

/* ---------- drill-down cues (v8.10.0): a number that opens the records behind it ---------- */
const DD_NEED = {
  budget: [["costing.full", "costing.budget"]], materials: [["receipts.view_all"]], labor: [["labor_cost.view"]],
  subs: [["subs.view"]], committed: [["subs.view"]],
  actual: [["receipts.view_all"], ["labor_cost.view"], ["subs.view"]],
  variance: [["costing.full", "costing.budget"], ["receipts.view_all"], ["labor_cost.view"], ["subs.view"]],
  projected: [["receipts.view_all"], ["labor_cost.view"], ["subs.view"]],
  pending: [["receipts.view_all"], ["labor_cost.view"], ["subs.view"]],
  contract: [["costing.full"]], contract_pretax: [["costing.full"]], contract_original: [["costing.full"]], contract_cos: [["costing.full"]],
  l_budget: [["accounting.manage"]], l_committed: [["accounting.manage"]], l_actual: [["accounting.manage"]], l_pending: [["accounting.manage"]],
  l_remaining: [["accounting.manage"]], billed: [["accounting.manage"]], retainage_receivable: [["accounting.manage"]], collected: [["accounting.manage"]]
};
/* attributes for a clickable number (empty when the signed-in role can't see the records behind it) */
function ddAttrs(metric, code, jobId) {
  const need = DD_NEED[metric], job = jobId || S.jobId;
  if (!need || !job || !need.every(g => can(...g))) return "";
  return ' data-dd="' + metric + '"' + (code ? ' data-dd-code="' + esc(code) + '"' : "") + ' data-dd-job="' + job + '" tabindex="0" role="button" title="Show the records behind this number"';
}

/* ---------- dashboard ---------- */
async function renderCosting() {
  if (!can("costing.full", "costing.budget")) return;
  if (!S.jobId) { $("#jobHead").innerHTML = "<p class='empty'>No jobs yet. Create one under Setup, then import an estimate.</p>"; $("#cards").innerHTML = ""; $("#costTable").innerHTML = ""; return; }
  const c = await api(`/v1/jobs/${S.jobId}/costing`), j = c.job, s = c.summary, full = !!s.contract;
  let taxBadge = "";
  if (full) {
    const k = s.contract;
    taxBadge = k.revised_ms_tax_applies
      ? `<span class="badge tax">MS Contractor's Tax: ${usd(k.revised_ms_tax)} &middot; ${usd(k.revised_pre_tax)} &times; 1.0362694</span>`
      : `<span class="badge notax">MS Contractor's Tax: $0.00 &middot; ${j.project_type === "residential" ? "residential" : "commercial &le; $10k"}</span>`;
  }
  $("#jobHead").innerHTML = `<h1>${esc(j.name)}</h1><span class="meta">${esc(j.job_number)} &middot; ${esc(j.client_name)} &middot; ${esc(j.city_state)}</span>
    <span class="badge">${j.project_type}</span><span class="badge">${j.status}</span>${taxBadge}`;
  const pend = s.pending_approvals, subs = s.actual_subs;
  const cards = [];
  if (full) {
    const k = s.contract;
    cards.push(["Revised Contract", usd(k.revised_total),
      `Original ${usd(k.original_total)} + ${k.approved_co_count} approved CO${k.approved_co_count === 1 ? "" : "s"} ${usd(k.approved_co_total)}${k.pending_co_count ? ` &middot; ${k.pending_co_count} pending (${usd(k.pending_co_pre_tax)})` : ""}`, false, "contract"]);
  }
  cards.push(["Actual Cost to Date", usd(s.total_actual), `Mat. ${usd(s.actual_materials.total)} &middot; Labor ${usd(s.actual_labor.total)} &middot; Subs ${usd(subs.total)}`, false, "actual"]);
  cards.push(["Remaining Budget", usd(s.remaining_budget), `${s.percent_used ?? 0}% of ${usd(s.budget)} used${s.budget_change_orders ? ` (incl. CO ${usd(s.budget_change_orders)})` : ""}`, false, "variance"]);
  if (full) cards.push(["Projected Cost", usd(s.projected_cost), `incl. ${usd(s.sub_unbilled)} unbilled sub commitments &middot; GP ${usd(s.projected_gross_profit_at_cost)}`, s.projected_alert === "over_budget", "projected"]);
  else cards.push(["Crew Hours", String(s.actual_labor.hours), "approved + pending"]);
  cards.push(["Pending Approvals", String(pend.total), `${pend.receipts} receipts &middot; ${pend.timesheets} time &middot; ${pend.draws} draws`, pend.total > 0, "pending"]);
  $("#cards").innerHTML = cards.map(([l, v, sub, al, dd]) => `<div class="card${al ? " alert" : ""}"${dd ? ddAttrs(dd) : ""}><small>${l}</small><b class="${String(v).startsWith("-") ? "neg" : ""}">${v}</b><div class="sub">${sub}</div></div>`).join("");
  const labels = { ok: "OK", warning: "Warning", over_budget: "Over Budget" };
  const pendNote = v => v ? `<br><small class="fine">${usd(v)} pend.</small>` : "";
  const rows = c.divisions.map(d => {
    const w = Math.min(100, d.percent_used ?? (d.total_actual > 0 ? 100 : 0));
    return `<tr><td class="div">${d.csi_code} ${esc(d.csi_title)}<small>${d.actual_labor.hours_approved + d.actual_labor.hours_pending} hrs${d.flagged_amount ? " &middot; flagged " + usd(d.flagged_amount) : ""}${d.budget_change_orders ? " &middot; CO budget " + usd(d.budget_change_orders) : ""}</small></td>
      <td${ddAttrs("budget", d.csi_code)}>${usd(d.budget)}</td><td${ddAttrs("materials", d.csi_code)}>${usd(d.actual_materials.total)}${pendNote(d.actual_materials.pending)}</td>
      <td${ddAttrs("labor", d.csi_code)}>${usd(d.actual_labor.total)}${pendNote(d.actual_labor.pending)}</td>
      <td${ddAttrs("subs", d.csi_code)}>${d.actual_subs.total || d.sub_committed ? usd(d.actual_subs.total) : "-"}${pendNote(d.actual_subs.pending)}${d.sub_committed ? `<br><small class="fine"${ddAttrs("committed", d.csi_code)}>of ${usd(d.sub_committed)} PO</small>` : ""}</td>
      <td${ddAttrs("actual", d.csi_code)}><b>${usd(d.total_actual)}</b></td><td class="${d.variance < 0 ? "neg" : ""}"${ddAttrs("variance", d.csi_code)}>${usd(d.variance)}</td>
      <td><span class="bar"><i class="${d.alert}" style="width:${w}%"></i></span> ${d.percent_used == null ? "-" : d.percent_used + "%"}${d.projected_alert !== d.alert && d.sub_unbilled ? `<br><small class="fine">proj. ${d.projected_percent}%</small>` : ""}</td>
      <td><span class="tag ${d.alert}">${labels[d.alert]}</span></td></tr>`;
  }).join("");
  $("#costTable").innerHTML = `<thead><tr><th>CSI Division</th><th>Budget</th><th>Materials</th><th>Labor</th><th>Subs</th><th>Actual</th><th>Variance</th><th>Used</th><th>Status</th></tr></thead>
    <tbody>${rows || "<tr><td colspan=9 class='empty'>No budget yet - import an estimate under Exports &amp; Tools.</td></tr>"}
    <tr class="total"><td>Job Total</td><td${ddAttrs("budget")}>${usd(s.budget)}</td><td${ddAttrs("materials")}>${usd(s.actual_materials.total)}</td><td${ddAttrs("labor")}>${usd(s.actual_labor.total)}</td><td${ddAttrs("subs")}>${usd(subs.total)}</td><td${ddAttrs("actual")}>${usd(s.total_actual)}</td>
    <td class="${s.variance < 0 ? "neg" : ""}"${ddAttrs("variance")}>${usd(s.variance)}</td><td>${s.percent_used == null ? "-" : s.percent_used + "%"}</td><td><span class="tag ${s.alert}">${labels[s.alert]}</span></td></tr></tbody>`;
  const ddh = $("#ddHint"); if (ddh) ddh.hidden = !$("#costTable [data-dd]") && !$("#cards [data-dd]");
  $("#costNote").innerHTML = full ? "Actual = approved + pending (field-submitted). Subs = sub draws (gross, before retainage). Flagged items are excluded until resolved. Budget includes approved change-order adjustments."
    : "Actual = approved + pending. Contract values, change orders and margins are hidden for your role.";
}

/* ---------- geofence badges (Phase 7) ---------- */
function fmtDist(ft) { return ft >= 2000 ? (ft / 5280).toFixed(1) + " mi" : Math.round(ft).toLocaleString("en-US") + " ft"; }
function geofenceBadge(status, ft) {
  if (status === "inside") return '<span class="geo in">&#10003; Inside geofence</span>';
  if (status === "outside") return '<span class="geo out">&#9888; Outside geofence' + (ft != null ? " &middot; " + fmtDist(ft) : "") + "</span>";
  if (status === "no_gps") return '<span class="geo nogps">&#128205; No GPS</span>';
  return "";
}
/* v8.15.0: a field-app punch outside the job's geofence waits for the office, with the worker's excuse note */
function reviewLine(pu) {
  if (!pu || !(pu.needs_review || pu.reviewed_at)) return "";
  const why = [pu.clock_in_excuse ? "In: " + pu.clock_in_excuse : "", pu.clock_out_excuse ? "Out: " + pu.clock_out_excuse : ""].filter(Boolean).join(" | ");
  if (pu.needs_review) return '<div class="geoline reviewline"><span class="geo out">&#9873; Location review</span> <span class="excuse">' + esc(why || pu.review_reason || "") + "</span>" +
    (can("timesheets.approve") ? ' <button type="button" class="ghost sm" data-punch-review="' + pu.id + '">Mark reviewed</button>' : "") + "</div>";
  return '<div class="geoline"><span class="geo in">&#10003; Location reviewed</span> <small>' + esc(pu.reviewed_by || "") + (why ? " - " + esc(why) : "") + "</small></div>";
}
function geoBadges(pu) {
  if (!pu) return "";
  const a = geofenceBadge(pu.clock_in_geofence_status, pu.clock_in_distance_ft), b = geofenceBadge(pu.clock_out_geofence_status, pu.clock_out_distance_ft);
  return (a || b ? '<div class="geoline">' + (a ? "<small>In</small> " + a : "") + (b ? " <small>Out</small> " + b : "") + "</div>" : "") + reviewLine(pu);
}

/* ---------- queues ---------- */
function tsItem(t, actions) {
  const rate = t.hourly_rate_snapshot != null ? " @ " + usd(t.hourly_rate_snapshot) : "";
  const pu = t.punch;
  let clock = "";
  if (pu) {
    clock = " &middot; &#9201; time clock";
    if (pu.gps_in) clock += ' &middot; <a class="pin" href="' + esc(pu.gps_in.map_url) + '" target="_blank" rel="noopener">&#128205; GPS in</a>';
    if (pu.gps_out) clock += ' &middot; <a class="pin" href="' + esc(pu.gps_out.map_url) + '" target="_blank" rel="noopener">&#128205; GPS out</a>';
    if (!pu.gps_in && !pu.gps_out) clock += " (no GPS)";
    clock += punchPhotos(pu);
  }
  return '<div class="item"><div><div class="t">' + esc(t.employee_name) + " &middot; " + t.work_date + " " + (actions ? "" : '<span class="tag ' + t.status + '">' + t.status + "</span>") + "</div>" +
    '<div class="m">' + esc(t.job_number) + " &middot; " + t.csi_code + " " + esc(t.csi_title) + autoTag(t.csi_auto_confidence) + " &middot; " + t.regular_hours + " reg + " + t.overtime_hours + " OT" + rate +
    (t.notes ? " &middot; " + esc(t.notes) : "") + clock + "</div>" + geoBadges(pu) + "</div>" +
    '<div class="amt">' + (t.labor_cost != null ? usd(t.labor_cost) : (t.regular_hours + t.overtime_hours) + " hrs") + "</div>" +
    (actions ? '<div class="acts">' + csiOverrideSel(t.csi_code) + '<button class="ok" data-act="ts" data-id="' + t.id + '" data-st="approved">Approve</button><button class="flag" data-act="ts" data-id="' + t.id + '" data-st="flagged">Flag</button></div>' : "") + "</div>";
}
async function renderQueues() {
  const rcQ = $("#rcAllJobs").checked || !S.jobId ? "" : `&job_id=${S.jobId}`;
  const tsQ = $("#tsAllJobs").checked || !S.jobId ? "" : `&job_id=${S.jobId}`;
  const canR = can("receipts.approve"), canT = can("timesheets.approve");
  const mineR = !can("receipts.view_all"), mineT = !can("timesheets.view_all");
  const none = Promise.resolve([]);
  const [rp, tp, recent, allP, recentTs] = await Promise.all([
    canR ? api(`/v1/receipts?status=pending${rcQ}`) : none, canT ? api(`/v1/timesheets?status=pending${tsQ}`) : none,
    api(`/v1/receipts?limit=15${mineR ? "" : rcQ}`), can("approvals.view") ? api("/v1/approvals/pending") : Promise.resolve(null),
    api(`/v1/timesheets?limit=15${mineT ? "" : tsQ}`)]);
  $("#rcBadge").textContent = allP ? allP.counts.receipts || "" : ""; $("#tsBadge").textContent = allP ? allP.counts.timesheets || "" : "";
  $("#rcQueuePanel").hidden = !canR; $("#tsQueuePanel").hidden = !canT;
  $("#rcRecentTitle").textContent = mineR ? "My Receipts" : "Recent Receipts";
  $("#tsRecentTitle").textContent = mineT ? "My Hours" : "Recent Hours";
  $("#rcQueue").innerHTML = rp.length ? rp.map(r => receiptItem(r, true)).join("") : "<div class='empty'>Nothing waiting. &#10003;</div>";
  $("#rcRecent").innerHTML = recent.length ? recent.map(r => receiptItem(r, false)).join("") : "<div class='empty'>No receipts yet.</div>";
  $("#tsQueue").innerHTML = tp.length ? tp.map(t => tsItem(t, true)).join("") : "<div class='empty'>Nothing waiting. &#10003;</div>";
  $("#tsRecent").innerHTML = recentTs.length ? recentTs.map(t => tsItem(t, false)).join("") : "<div class='empty'>No hours logged yet.</div>";
}
function receiptItem(r, actions) {
  return '<div class="item"><div><div class="t">' + esc(r.vendor) + " " + (actions ? "" : '<span class="tag ' + r.status + '">' + r.status + "</span>") + "</div>" +
    '<div class="m">' + r.receipt_date + " &middot; " + esc(r.job_number) + " &middot; " + r.csi_code + " " + esc(r.csi_title) + autoTag(r.csi_auto_confidence) + " &middot; by " + esc(r.submitted_by) +
    (r.description ? " &middot; " + esc(r.description) : "") +
    (r.file_url ? ' &middot; <a href="#" data-file="' + r.file_url + '">view photo</a>' : "") + (r.review_note ? " &middot; note: " + esc(r.review_note) : "") + "</div></div>" +
    '<div class="amt">' + usd(r.amount) + "</div>" +
    (actions ? '<div class="acts">' + csiOverrideSel(r.csi_code) + '<button class="ok" data-act="rc" data-id="' + r.id + '" data-st="approved">Approve</button><button class="flag" data-act="rc" data-id="' + r.id + '" data-st="flagged">Flag</button></div>' : "") + "</div>";
}
document.addEventListener("click", async ev => {
  const rv = ev.target.closest("button[data-punch-review]");
  if (rv) {
    const note = prompt("Reviewed. Add a note? (optional)"); if (note === null) return;
    rv.disabled = true;
    try { await api("/v1/timeclock/punches/" + rv.dataset.punchReview + "/review", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ note: note || null }) });
      toast("Marked reviewed"); await renderQueues(); } catch (e) { fail(e); rv.disabled = false; }
    return;
  }
  const b = ev.target.closest('button[data-act="ts"], button[data-act="rc"]');
  if (b) {
    let note = null;
    if (b.dataset.st === "flagged") { note = prompt("Why is this flagged? (optional)"); if (note === null) return; }
    const kind = b.dataset.act === "rc" ? "receipts" : "timesheets";
    b.disabled = true;
    try {
      await api(`/v1/${kind}/${b.dataset.id}/status`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(approvePayload(b, note)) });
      toast(b.dataset.st === "approved" ? "Approved" : "Flagged"); await Promise.all([renderQueues(), renderCosting()]);
    } catch (e) { fail(e); b.disabled = false; }
    return;
  }
  const a = ev.target.closest("a[data-file]");
  if (a) {
    ev.preventDefault();
    try { const res = await api(a.dataset.file); window.open(URL.createObjectURL(await res.blob()), "_blank"); } catch (e) { fail(e); }
  }
});

/* ---------- receipt photo: preview + automatic OCR scan ---------- */
const AUTO_FIELDS = ["vendor", "amount", "receipt_date", "description", "csi_code"];
function clearAutofill() {
  const f = $("#receiptForm");
  AUTO_FIELDS.forEach(n => f.elements[n].classList.remove("autofilled"));
  $("#scanStatus").className = "scan"; $("#scanStatus").innerHTML = "";
}
async function scanReceipt(file) {
  const st = $("#scanStatus"), f = $("#receiptForm");
  st.className = "scan busy"; st.innerHTML = '<span class="spin"></span> Scanning receipt&hellip;';
  const fd = new FormData(); fd.append("file", file);
  try {
    const r = await api("/v1/receipts/scan", { method: "POST", body: fd });
    const set = (n, v) => { if (v !== null && v !== undefined && v !== "") { f.elements[n].value = v; f.elements[n].classList.add("autofilled"); } };
    set("vendor", r.vendor); set("amount", r.amount != null ? r.amount.toFixed(2) : null); set("receipt_date", r.receipt_date);
    set("description", r.description);
    if (r.suggested_csi_code && [...f.elements.csi_code.options].some(o => o.value === r.suggested_csi_code)) { set("csi_code", r.suggested_csi_code); f.elements.csi_code.dataset.manual = "1"; }
    const warn = (r.warnings || []).length ? `<br><small>&#9888; ${r.warnings.map(esc).join(" &middot; ")}</small>` : "";
    st.className = "scan done " + r.confidence;
    st.innerHTML = `<b>&#10024; Auto-filled from photo &mdash; verify before submitting</b><br><small>Confidence: ${r.confidence} &middot; CSI ${r.suggested_csi_code} ${esc(r.suggested_csi_name)} (${r.csi_confidence}) &middot; ${esc(r.engine)}</small>${warn}`;
  } catch (e) {
    st.className = "scan err";
    st.innerHTML = e.offline ? "Offline &mdash; the photo will be attached and sent when you have signal. Enter the fields by hand."
      : `Couldn't read this photo (${esc(e.message)}). Enter the fields by hand.`;
  }
}
$("#rcFile")?.addEventListener("change", e => {
  const f = e.target.files[0], img = $("#rcPreview");
  clearAutofill();
  $("#rcFileLabel").innerHTML = f ? "&#128206; " + esc(f.name) + " &middot; tap to retake" : "&#128247; Snap or upload receipt photo";
  if (f && f.type.startsWith("image/")) { img.src = URL.createObjectURL(f); img.className = "show"; scanReceipt(f); } else { img.className = ""; }
});
$("#receiptForm")?.addEventListener("input", e => e.target.classList && e.target.classList.remove("autofilled"));

/* ---------- receipt form ---------- */
$("#receiptForm")?.addEventListener("submit", async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  if (!fd.get("file") || !fd.get("file").size) fd.delete("file");
  fd.set("amount", String(fd.get("amount")).replace(/[$,]/g, ""));
  { const cs = e.target.elements.csi_code; if (!cs.dataset.manual || !cs.value) fd.delete("csi_code"); }   /* no manual pick = the server classifies it */
  const btn = $("button[type=submit]", e.target); btn.disabled = true;
  const reset = () => {
    ["vendor", "amount", "description"].forEach(n => (e.target.elements[n].value = "")); resetCsi(e.target.elements.csi_code, $("#rcCsi"));
    e.target.elements.file.value = ""; $("#rcPreview").className = ""; clearAutofill(); $("#rcFileLabel").innerHTML = "&#128247; Snap or upload receipt photo";
  };
  try {
    if (!navigator.onLine) { const err = new Error("offline"); err.offline = true; throw err; }
    const r = await api("/v1/receipts", { method: "POST", body: fd });
    toast(i18n.t("receipt.submitted", { id: r.id, amount: usd(r.amount) })); reset();
    await Promise.all([renderQueues(), renderCosting()]);
  } catch (err) {
    if (err.offline) { await queueAdd(receiptToQueue(fd)); reset(); toast(i18n.t("receipt.offline")); }
    else fail(err);
  } finally { btn.disabled = false; }
});

/* ---------- timesheet form ---------- */
function calcTs() {
  const f = $("#tsForm"), emp = S.emps.find(x => String(x.id) === f.elements.employee_id.value);
  if (!emp) { $("#tsCalc").innerHTML = can("employees.manage") ? "Add crew members under Setup." : "Your login isn't linked to a crew member - ask the office."; return; }
  if (emp.burdened_hourly_rate == null) { $("#tsCalc").innerHTML = "<small class='fine'>Labor cost is figured by the office from the crew rate on file.</small>"; return; }
  const reg = parseFloat(f.elements.regular_hours.value) || 0, ot = parseFloat(f.elements.overtime_hours.value) || 0;
  const cost = Math.round((reg * emp.burdened_hourly_rate + ot * emp.burdened_hourly_rate * emp.overtime_multiplier) * 100) / 100;
  $("#tsCalc").innerHTML = `Burdened labor cost: <b>${usd(cost)}</b><br><small class="fine">${reg} reg &times; ${usd(emp.burdened_hourly_rate)} + ${ot} OT &times; ${usd(emp.burdened_hourly_rate)} &times; ${emp.overtime_multiplier}</small>`;
}
["input", "change"].forEach(ev => $("#tsForm")?.addEventListener(ev, calcTs));
$("#tsForm")?.addEventListener("submit", async e => {
  e.preventDefault();
  const el = e.target.elements;
  const body = { job_id: +el.job_id.value, employee_id: +el.employee_id.value, work_date: el.work_date.value,
    regular_hours: el.regular_hours.value || "0", overtime_hours: el.overtime_hours.value || "0", notes: el.notes.value };
  if (el.csi_code.dataset.manual && el.csi_code.value) body.csi_code = el.csi_code.value;
  try {
    if (!navigator.onLine) { const err = new Error("offline"); err.offline = true; throw err; }
    const t = await api("/v1/timesheets", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    toast(`Logged ${t.regular_hours + t.overtime_hours} hrs for ${t.employee_name}${t.labor_cost != null ? " - " + usd(t.labor_cost) : ""}`); el.notes.value = ""; resetCsi(el.csi_code, $("#tsCsi"));
    await Promise.all([renderQueues(), renderCosting()]);
  } catch (err) {
    if (err.offline) { await queueAdd({ kind: "timesheet", body }); el.notes.value = ""; resetCsi(el.csi_code, $("#tsCsi")); toast(i18n.t("hours.offline")); }
    else fail(err);
  }
});

/* ---------- exports ---------- */
async function download(path, fallbackName) {
  const res = await api(path);
  const blob = res instanceof Response ? await res.blob() : new Blob([JSON.stringify(res, null, 2)], { type: "application/json" });
  const cd = res instanceof Response ? res.headers.get("content-disposition") || "" : "";
  const name = (cd.match(/filename="([^"]+)"/) || [])[1] || fallbackName;
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.click(); a.remove();
}
$$("[data-export]").forEach(b => b.addEventListener("click", async () => {
  if (!S.jobId) return toast(i18n.t("toast.pickJob"), true);
  const p = $("#exPending").checked ? "&include_pending=true" : "";
  const map = { "jt-csv": [`/v1/exports/jobtread/${S.jobId}?format=csv${p}`, "jobtread.csv"],
    "jt-json": [`/v1/exports/jobtread/${S.jobId}?format=json${p}`, "jobtread.json"],
    "qb-exp": [`/v1/exports/quickbooks/${S.jobId}?kind=expenses${p}`, "quickbooks-expenses.csv"],
    "qb-time": [`/v1/exports/quickbooks/${S.jobId}?kind=timesheets${p}`, "quickbooks-timesheets.csv"],
    "qb-subs": [`/v1/exports/quickbooks/${S.jobId}?kind=sub_draws${p}`, "quickbooks-sub-draws.csv"] };
  try { await download(...map[b.dataset.export]); toast("Downloaded"); } catch (e) { fail(e); }
}));

/* ---------- estimate import ---------- */
$("#estForm")?.addEventListener("submit", async e => {
  e.preventDefault();
  if (!S.jobId) return toast(i18n.t("toast.pickJob"), true);
  const el = e.target.elements, file = el.file.files[0], text = el.text.value.trim();
  const qs = `?mode=${el.mode.value}&set_contract_from_total=${el.set_contract_from_total.checked}`;
  let opts;
  if (file) { const fd = new FormData(); fd.append("file", file); opts = { method: "POST", body: fd }; }
  else if (text) {
    const isJson = text.startsWith("[") || text.startsWith("{");
    opts = { method: "POST", headers: { "Content-Type": isJson ? "application/json" : "text/csv" }, body: text };
  } else return toast("Paste an estimate or choose a file", true);
  if (el.mode.value === "replace" && !confirm("Replace the current budget for this job with the imported estimate?")) return;
  try {
    const r = await api(`/v1/jobs/${S.jobId}/import-estimate${qs}`, opts);
    $("#estResult").textContent = `Imported ${r.lines_imported} lines (${usd(r.imported_total)}). Job budget now ${usd(r.job_budget_total)}.\n` +
      r.by_division.map(d => `  ${d.csi_code} ${d.csi_title}: ${usd(d.amount)}`).join("\n") +
      `\nContract: ${usd(r.job.pre_tax_contract_amount)} + MS tax ${usd(r.job.ms_contractors_tax)} = ${usd(r.job.total_contract_amount)}`;
    toast("Estimate imported"); el.file.value = ""; await refreshAll();
  } catch (err) { fail(err); }
});

/* ---------- tax calculator ---------- */
$("#taxForm")?.addEventListener("submit", async e => {
  e.preventDefault();
  const el = e.target.elements;
  try {
    const r = await api("/v1/tax/ms-contractors", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pre_tax_amount: String(el.pre_tax_amount.value).replace(/[$,]/g, ""), project_type: el.project_type.value }) });
    $("#taxResult").innerHTML = `MS contractor's tax: <b>${usd(r.ms_contractors_tax)}</b><br>Total with tax: <b>${usd(r.total_with_tax)}</b><p class="fine">${esc(r.reason)}</p>`;
  } catch (err) { fail(err); }
});

/* ---------- nav & settings ---------- */
function showTab(name) {
  const vis = $$("#tabs button[data-tab]").filter(x => !x.hidden);
  const b = vis.find(x => x.dataset.tab === name) || vis[0];
  if (!b) return;
  $$("#tabs button[data-tab]").forEach(x => x.classList.toggle("active", x === b));
  $$(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
  document.body.dataset.tab = b.dataset.tab;
  if (b.scrollIntoView && $("#tabs").scrollWidth > $("#tabs").clientWidth) b.scrollIntoView({ block: "nearest", inline: "nearest" });
  window.dispatchEvent(new CustomEvent("co:tab", { detail: b.dataset.tab }));
}
$$("#tabs button[data-tab]").forEach(b => b.addEventListener("click", () => {
  showTab(b.dataset.tab); history.replaceState(null, "", "#" + b.dataset.tab); window.scrollTo(0, 0);
}));
if (location.hash) showTab(location.hash.slice(1));
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));
$("#jobSelect").addEventListener("change", e => {
  S.jobId = e.target.value; localStorage.setItem("co.job", S.jobId);
  $$(".jobPick").forEach(s => (s.value = S.jobId));
  renderCosting().catch(fail); renderQueues().catch(fail);
  if (typeof renderCos === "function") renderCos().catch(fail);
  if (typeof renderSetup === "function" && can("jobs.manage", "employees.manage", "users.manage")) renderSetup().catch(fail);
});
$("#companySelect").addEventListener("change", e => { S.companyId = e.target.value; localStorage.setItem("co.company", S.companyId); S.jobId = ""; refreshAll(); });
$("#refreshBtn").addEventListener("click", refreshAll);
["#rcAllJobs", "#tsAllJobs"].forEach(q => $(q)?.addEventListener("change", () => renderQueues().catch(fail)));
function openSettings() { $("#setName").value = S.name; $("#setKey").value = S.key; $("#settingsDlg").showModal(); }
$("#settingsBtn").addEventListener("click", openSettings);
$("#saveSettings").addEventListener("click", () => {
  S.name = $("#setName").value.trim(); S.key = $("#setKey").value.trim();
  localStorage.setItem("co.name", S.name); localStorage.setItem("co.key", S.key);
  $$(".myName").forEach(i => (i.value = S.name)); setTimeout(refreshAll, 50);
});
window.addEventListener("DOMContentLoaded", refreshAll);


/* ======================================================================================================
   Phase 5: plain-English Auto-CSI (English / Spanish) + field Time Clock with optional GPS
   ====================================================================================================== */
function csiOptions(cur) {
  return S.codes.filter(c => c.active || c.code === cur).map(c => '<option value="' + c.code + '"' + (c.code === cur ? " selected" : "") + ">" + esc(c.label) + "</option>").join("");
}
function csiOverrideSel(cur) {
  return '<select class="csiOverride" data-cur="' + esc(cur) + '" aria-label="CSI division - change it here if the auto pick is wrong">' + csiOptions(cur) + "</select>";
}
function autoTag(conf) {
  return conf ? ' <span class="tag autocsi ' + esc(conf) + '" title="The CSI division was assigned automatically from the description - please check it">auto-CSI ' + esc(conf) + "</span>" : "";
}
function approvePayload(btn, note) {
  const body = { status: btn.dataset.st, reviewed_by: S.name || "Office", note };
  const item = btn.closest(".item"), sel = item && item.querySelector(".csiOverride");
  if (sel && sel.value && sel.value !== sel.dataset.cur) body.csi_code = sel.value;      /* office changed the CSI division */
  return body;
}
function resetCsi(sel, badge) {
  if (sel) { sel.value = ""; delete sel.dataset.manual; sel.classList.remove("autofilled"); }
  if (badge) badge.innerHTML = "";
}
/* Live "Auto-CSI: 06 Wood..." pill. Uses the instant rules endpoint (no AI) while typing; the server runs the optional AI fallback on submit. */
function bindAutoCsi(inputs, sel, badge) {
  let timer = null, seq = 0;
  const run = async () => {
    const text = inputs.map(i => i.value.trim()).join(" ").trim();
    if (!text) { badge.innerHTML = ""; return; }
    const mine = ++seq;
    try {
      const r = await api("/v1/csi/classify", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: text, use_ai: false }) });
      if (mine !== seq) return;
      badge.innerHTML = "Auto-CSI: <b>" + esc(r.csi_division) + " " + esc(r.division_name) + "</b>" +
        (r.confidence === "low" ? " <small>(best guess &mdash; the office will check)</small>" : "");
      badge.classList.remove("conf-high", "conf-medium", "conf-low"); badge.classList.add("conf-" + r.confidence);
      if (sel && !sel.dataset.manual) { sel.value = r.csi_division; sel.classList.add("autofilled"); }
    } catch (e) { if (mine === seq) badge.innerHTML = e.offline ? "Auto-CSI will be assigned when this syncs" : ""; }
  };
  inputs.forEach(i => i.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(run, 350); }));
  if (sel) sel.addEventListener("change", () => { sel.dataset.manual = sel.value ? "1" : ""; sel.classList.remove("autofilled"); if (!sel.value) run(); });
  return run;
}
if ($("#receiptForm")) bindAutoCsi([$("#receiptForm").elements.description], $("#receiptForm").elements.csi_code, $("#rcCsi"));
if ($("#tsForm")) bindAutoCsi([$("#tsForm").elements.notes], $("#tsForm").elements.csi_code, $("#tsCsi"));
if ($("#clockWhat")) bindAutoCsi([$("#clockWhat")], null, $("#clockCsi"));

/* ---------- Time clock ---------- */
const TC = { cur: null, timer: null, busy: false };
function clockCrewId() {
  const sel = $("#clockCrew");
  if (can("timesheets.submit_any") && sel && sel.value) return String(sel.value);
  return S.me && S.me.employee ? String(S.me.employee.id) : "";
}
function initClockCrew() {
  const sel = $("#clockCrew");
  if (!sel || !can("timesheets.submit_any")) return;
  const keep = sel.value || (S.me && S.me.employee ? String(S.me.employee.id) : "");
  sel.innerHTML = S.emps.map(e => '<option value="' + e.id + '">' + esc(e.name) + " (" + e.role + ")</option>").join("");
  if (keep && S.emps.some(e => String(e.id) === keep)) sel.value = keep;
}
$("#clockCrew")?.addEventListener("change", () => renderClock());
const GPS_KEY = "co.clock.gps";
if ($("#clockGps")) $("#clockGps").checked = localStorage.getItem(GPS_KEY) !== "0";
$("#clockGps")?.addEventListener("change", e => localStorage.setItem(GPS_KEY, e.target.checked ? "1" : "0"));
if (!navigator.geolocation && $("#clockGps")) { $("#clockGps").checked = false; $("#clockGps").disabled = true; $("#clockGpsNote").textContent = "GPS is not available on this device."; }

/* One-shot position, 6 s timeout. Resolves null (never rejects) so clocking in/out always works without GPS. */
function getGps() {
  return new Promise(resolve => {
    if (!navigator.geolocation) return resolve(null);
    let done = false;
    const finish = v => { if (!done) { done = true; clearTimeout(guard); resolve(v); } };
    const guard = setTimeout(() => finish(null), 7000);
    try {
      navigator.geolocation.getCurrentPosition(
        pos => finish({ lat: +pos.coords.latitude.toFixed(6), lng: +pos.coords.longitude.toFixed(6), accuracy_m: Math.round(pos.coords.accuracy || 0) }),
        () => finish(null), { enableHighAccuracy: true, timeout: 6000, maximumAge: 60000 });
    } catch (_) { finish(null); }
  });
}
const pad2 = n => String(n).padStart(2, "0");
function hms(ms) { const s = Math.max(0, Math.floor(ms / 1000)); return pad2(Math.floor(s / 3600)) + ":" + pad2(Math.floor(s / 60) % 60) + ":" + pad2(s % 60); }
function tickClock() { if (TC.cur) $("#clockTimer").textContent = hms(Date.now() - Date.parse(TC.cur.p.clock_in_at)); }

/* Which punch is open for this crew member? Server punch first, then replay anything saved offline (in id order). */
async function currentPunch() {
  const crew = clockCrewId();
  let server = null;
  try {
    const r = await api("/v1/timeclock/active" + (can("timesheets.submit_any") && crew ? "?crew_member_id=" + crew : ""));
    server = r.active_punch;
  } catch (e) { if (!e.offline && e.message !== "401") throw e; }
  let cur = server ? { src: "server", p: server } : null, pending = 0;
  let q = [];
  try { q = await queueAll(); } catch (_) {}
  for (const it of q) {
    if (!String(it.kind).startsWith("punch_") || String(it.crew || "") !== crew) continue;
    pending++;
    if (it.kind === "punch_in") cur = { src: "local", p: { id: null, job_id: it.body.job_id, work_description: it.body.work_description, clock_in_at: it.body.clock_in_at,
      csi_division: null, gps_in: it.body.lat != null ? { accuracy_m: it.body.accuracy_m } : null } };
    else cur = null;
  }
  return { cur, pending };
}
async function renderClock() {
  if (!S.me || !can("timeclock.use")) return;
  let st;
  try { st = await currentPunch(); } catch (e) { return fail(e); }
  TC.cur = st.cur;
  clearInterval(TC.timer); TC.timer = null;
  const on = !!st.cur;
  $("#clockOut").hidden = on; $("#clockIn").hidden = !on;
  const tag = $("#clockState");
  tag.className = "tag " + (on ? "ok" : "pending"); tag.textContent = on ? "ON THE CLOCK" : "Off the clock";
  $("#clockQueued").hidden = !st.pending;
  $("#clockQueued").textContent = st.pending ? "Saved on this device (" + st.pending + ") - will sync automatically when you have signal." : "";
  if (!on) return;
  const p = st.cur.p, job = S.jobs.find(j => j.id === p.job_id);
  const csi = p.csi_division ? p.csi_division + " " + (S.codes.find(c => c.code === p.csi_division) || {}).title : "assigned when synced";
  const gps = p.gps_in ? '<span class="gpsbadge on">&#128205; GPS captured' + (p.gps_in.accuracy_m != null ? " (&plusmn;" + p.gps_in.accuracy_m + " m)" : "") + "</span>" : '<span class="gpsbadge">No GPS</span>';
  $("#clockMeta").innerHTML = "<div><b>" + esc(job ? job.job_number + " - " + job.name : "Job #" + p.job_id) + "</b></div><div>" + esc(p.work_description || "") + "</div>" +
    '<div class="csipill">Auto-CSI: <b>' + esc(csi) + "</b></div><div>" + gps + (st.cur.src === "local" ? ' <span class="gpsbadge">saved offline</span>' : "") + "</div>" +
    (p.clock_in_geofence_status ? "<div>" + geofenceBadge(p.clock_in_geofence_status, p.clock_in_distance_ft) + "</div>" : "");
  tickClock(); TC.timer = setInterval(tickClock, 1000);
}
window.addEventListener("co:queue-changed", () => renderClock());

async function doClockIn() {
  if (TC.busy) return;
  const job = $("#clockJob").value, what = $("#clockWhat").value.trim(), crew = clockCrewId();
  if (!job) return toast(i18n.t("toast.pickJob"), true);
  if (!what) { $("#clockWhat").focus(); return toast(i18n.t("clock.needWhat"), true); }
  if (!clockReady("In")) return toast(pinRequired() && !PIN_OK($("#clockPinIn").value) ? i18n.t("clock.needPin") : i18n.t("clock.needPhotoIn"), true);
  const tapped = new Date().toISOString(), btn = $("#clockInBtn");
  TC.busy = true; btn.disabled = true;
  try {
    let gps = null;
    if ($("#clockGps").checked) {
      $("#clockGpsNote").textContent = "Getting your location\u2026";
      gps = await getGps();
      $("#clockGpsNote").textContent = gps ? "" : "No GPS fix - clocking in without location.";
    }
    const body = addClockProof("In", Object.assign({ job_id: +job, work_description: what }, gps || {}, can("timesheets.submit_any") && crew ? { crew_member_id: +crew } : {}));
    try {
      if (!navigator.onLine) { const err = new Error("offline"); err.offline = true; throw err; }
      const ci = await api("/v1/timeclock/clock-in", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const gs = ci.punch && ci.punch.clock_in_geofence_status;
      if (gs === "outside") toast("Clocked in - you are outside the jobsite geofence (" + fmtDist(ci.punch.clock_in_distance_ft) + "). The office will see this.", true);
      else toast("Clocked in" + (gps ? " with GPS" : "") + (gs === "inside" ? " \u2713 at the jobsite" : ""));
    } catch (err) {
      if (!err.offline) throw err;
      body.clock_in_at = tapped;                      /* exact time the button was tapped */
      await queueAdd({ kind: "punch_in", body: body, crew: crew });
      toast(i18n.t("clock.offlineIn"));
    }
    $("#clockWhat").value = ""; $("#clockCsi").innerHTML = ""; resetClockVerify("In");
  } catch (e) { fail(e); }
  finally { TC.busy = false; await renderClock(); clockReady("In"); }
}
async function doClockOut() {
  if (TC.busy || !TC.cur) return;
  if (!clockReady("Out")) return toast(pinRequired() && !PIN_OK($("#clockPinOut").value) ? i18n.t("clock.needPin") : i18n.t("clock.needPhotoOut"), true);
  const tapped = new Date().toISOString(), btn = $("#clockOutBtn"), crew = clockCrewId();
  TC.busy = true; btn.disabled = true;
  try {
    let gps = null;
    if ($("#clockGps").checked) gps = await getGps();
    const body = addClockProof("Out", Object.assign({ break_minutes: Math.max(0, parseInt($("#clockBreak").value, 10) || 0) }, gps || {},
      can("timesheets.submit_any") && crew ? { crew_member_id: +crew } : {}));
    const serverId = TC.cur.src === "server" ? TC.cur.p.id : null;
    try {
      if (!navigator.onLine) { const err = new Error("offline"); err.offline = true; throw err; }
      if (serverId) body.punch_id = serverId;
      const r = await api("/v1/timeclock/clock-out", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const t = r.timesheet, off = r.punch && r.punch.clock_out_geofence_status === "outside";
      toast("Clocked out - " + (t.regular_hours + t.overtime_hours) + " hrs sent for approval" + (off ? " (you were outside the jobsite geofence - " + fmtDist(r.punch.clock_out_distance_ft) + ")" : ""), off);
    } catch (err) {
      if (!err.offline) throw err;
      delete body.punch_id;
      body.clock_out_at = tapped;
      await queueAdd({ kind: "punch_out", body: body, crew: crew });
      toast(i18n.t("clock.offlineOut"));
    }
    $("#clockBreak").value = "0"; resetClockVerify("Out");
    await Promise.all([renderQueues(), renderCosting()]);
  } catch (e) { fail(e); }
  finally { TC.busy = false; await renderClock(); clockReady("Out"); }
}

/* ---------- Phase 10: 4-digit PIN + required photo on clock in AND clock out ---------- */
TC.photo = { In: null, Out: null };
const PIN_OK = v => /^\d{4}$/.test(v || "");
function clockSelf() {                       /* mirrors the server: no crew link = always yourself */
  if (!S.me || !S.me.employee) return true;
  return clockCrewId() === String(S.me.employee.id);
}
function pinRequired() { return clockSelf() || !can("timesheets.submit_any"); }
/* Phone photos are huge: draw onto a canvas (max 1024 px) and send a ~100-300 KB JPEG so it uploads on weak signal. */
function shrinkPhoto(file) {
  return new Promise((resolve, reject) => {
    if (!file || !/^image\//.test(file.type || "image/")) return reject(new Error("Please take a photo"));
    const url = URL.createObjectURL(file), img = new Image();
    img.onload = () => {
      try {
        const max = 1024, k = Math.min(1, max / Math.max(img.naturalWidth || 1, img.naturalHeight || 1));
        const c = document.createElement("canvas");
        c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        const data = c.toDataURL("image/jpeg", 0.8);
        URL.revokeObjectURL(url);
        resolve({ b64: data.split(",")[1], mime: "image/jpeg", url: data });
      } catch (e) { URL.revokeObjectURL(url); reject(e); }
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("Couldn't read that photo - try again")); };
    img.src = url;
  });
}
function clockReady(side) {
  if (!$("#clockPin" + side)) return;
  const pin = $("#clockPin" + side).value.trim(), need = pinRequired();
  const okPin = need ? PIN_OK(pin) : (!pin || PIN_OK(pin)), okPhoto = !!TC.photo[side];
  const msg = [];
  if (!okPin) msg.push(need ? "enter your 4-digit PIN" : "PIN must be 4 digits (or leave it blank - manager override)");
  if (!okPhoto) msg.push("take a photo");
  const el = $("#clockNeed" + side);
  el.textContent = msg.length ? "To clock " + (side === "In" ? "in" : "out") + ": " + msg.join(" and ") + "." : "\u2713 Ready";
  el.className = "fine clockneed" + (msg.length ? "" : " ready");
  $("#clockPinLbl" + side).textContent = need ? "4-digit PIN" : "Crew PIN (optional - manager override)";
  const btn = $(side === "In" ? "#clockInBtn" : "#clockOutBtn");
  if (!TC.busy) btn.disabled = !(okPin && okPhoto);
  return okPin && okPhoto;
}
function resetClockVerify(side) {
  TC.photo[side] = null; $("#clockPin" + side).value = ""; $("#clockPhoto" + side).value = "";
  const pv = $("#clockPhotoPrev" + side); pv.hidden = true; pv.removeAttribute("src");
  $("#clockPhotoLbl" + side).innerHTML = "&#128247; Take Photo (Required)";
  $("#clockPhoto" + side).closest(".photobtn").classList.remove("ok");
  clockReady(side);
}
function addClockProof(side, body) {
  const pin = $("#clockPin" + side).value.trim();
  if (pin) body.pin = pin;
  body.photo_base64 = TC.photo[side].b64; body.photo_mime = TC.photo[side].mime;
  return body;
}
["In", "Out"].forEach(side => {
  if (!$("#clockPin" + side)) return;
  $("#clockPin" + side).addEventListener("input", e => { e.target.value = e.target.value.replace(/\D/g, "").slice(0, 4); clockReady(side); });
  $("#clockPhoto" + side).addEventListener("change", async e => {
    const f = e.target.files && e.target.files[0];
    if (!f) return;
    $("#clockPhotoLbl" + side).textContent = "Processing photo\u2026";
    try {
      TC.photo[side] = await shrinkPhoto(f);
      const pv = $("#clockPhotoPrev" + side); pv.src = TC.photo[side].url; pv.hidden = false;
      $("#clockPhotoLbl" + side).innerHTML = "&#10003; Photo ready - tap to retake";
      e.target.closest(".photobtn").classList.add("ok");
    } catch (err) { TC.photo[side] = null; $("#clockPhotoLbl" + side).innerHTML = "&#128247; Take Photo (Required)"; toast(err.message, true); }
    clockReady(side);
  });
});
$("#clockCrew")?.addEventListener("change", () => { clockReady("In"); clockReady("Out"); });
function punchPhotos(pu) {
  if (!pu || (!pu.clock_in_photo_url && !pu.clock_out_photo_url)) return "";
  const one = (u, l) => u ? '<a class="punchphoto" href="' + esc(u) + '" target="_blank" rel="noopener" title="' + l + ' photo"><img src="' + esc(u) + '" alt="' + l + ' photo" loading="lazy">' + l + "</a>" : "";
  return '<span class="punchphotos">' + one(pu.clock_in_photo_url, "In") + one(pu.clock_out_photo_url, "Out") + "</span>";
}
document.addEventListener("click", e => {
  const a = e.target.closest && e.target.closest("a.punchphoto");
  if (!a || e.ctrlKey || e.metaKey) return;
  e.preventDefault();
  const m = document.createElement("div");
  m.className = "photomodal"; m.setAttribute("role", "dialog"); m.innerHTML = '<img alt="Clock photo" src="' + esc(a.getAttribute("href")) + '">';
  const close = () => { m.remove(); document.removeEventListener("keydown", esc_); };
  const esc_ = ev => { if (ev.key === "Escape") close(); };
  m.addEventListener("click", close); document.addEventListener("keydown", esc_);
  document.body.appendChild(m);
});
$("#clockInBtn")?.addEventListener("click", doClockIn);
clockReady("In"); clockReady("Out");
$("#clockOutBtn")?.addEventListener("click", doClockOut);
$("#clockWhat")?.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); doClockIn(); } });
