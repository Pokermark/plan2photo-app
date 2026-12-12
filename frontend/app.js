/* Contractor Ops web UI - vanilla JS, calls the same REST API as the MCP server. */
"use strict";
const S = { companyId: localStorage.getItem("co.company") || "", key: localStorage.getItem("co.key") || "",
  name: localStorage.getItem("co.name") || "", jobs: [], codes: [], emps: [], jobId: localStorage.getItem("co.job") || "" };
const $ = (q, el = document) => el.querySelector(q);
const $$ = (q, el = document) => Array.from(el.querySelectorAll(q));
const usd = n => (n == null ? "-" : (n < 0 ? "-$" : "$") + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const today = () => { const d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 10); };

function headers(extra = {}) {
  const h = { "X-Channel": "web", ...extra };
  if (S.companyId) h["X-Company-Id"] = S.companyId;
  if (S.key) h["X-API-Key"] = S.key;
  if (S.name) h["X-Actor"] = S.name;
  return h;
}
async function api(path, opts = {}) {
  const res = await fetch(path, { ...opts, headers: headers(opts.headers || {}) });
  if (res.status === 401) { toast("API key required - open Settings", true); openSettings(); throw new Error("401"); }
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch (_) {}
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

/* ---------- boot ---------- */
async function loadCompanies() {
  const cos = await api("/v1/companies");
  if (!cos.find(c => String(c.id) === S.companyId)) S.companyId = cos.length ? String(cos[0].id) : "";
  $("#companySelect").innerHTML = cos.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  $("#companySelect").value = S.companyId;
  $("#companyName").textContent = (cos.find(c => String(c.id) === S.companyId) || {}).name || "";
}
async function loadRefs() {
  [S.jobs, S.codes, S.emps] = await Promise.all([api("/v1/jobs"), api("/v1/cost-codes"), api("/v1/employees?active_only=true")]);
  const roleOrder = { field: 0, superintendent: 1, pm: 2, owner: 3, bookkeeper: 4 };
  S.emps.sort((a, b) => (roleOrder[a.role] - roleOrder[b.role]) || a.name.localeCompare(b.name));
  if (!S.jobs.find(j => String(j.id) === S.jobId)) S.jobId = S.jobs.length ? String(S.jobs[0].id) : "";
  const jobOpts = S.jobs.map(j => `<option value="${j.id}">${esc(j.job_number)} - ${esc(j.name)}</option>`).join("");
  $("#jobSelect").innerHTML = jobOpts || "<option value=''>No jobs yet</option>";
  $("#jobSelect").value = S.jobId;
  $$(".jobPick").forEach(s => { s.innerHTML = jobOpts; s.value = S.jobId; });
  const csi = S.codes.filter(c => c.active).map(c => `<option value="${c.code}">${esc(c.label)}</option>`).join("");
  $$(".csiPick").forEach(s => (s.innerHTML = csi));
  $("#empPick").innerHTML = S.emps.map(e => `<option value="${e.id}">${esc(e.name)} (${e.role}, ${usd(e.burdened_hourly_rate)}/hr)</option>`).join("");
  $$(".myName").forEach(i => { if (!i.value) i.value = S.name; });
  $$("input[type=date]").forEach(i => { if (!i.value) i.value = today(); });
  calcTs();
}
async function refreshAll() {
  try {
    await loadCompanies(); await loadRefs(); await Promise.all([renderCosting(), renderQueues()]);
    if (typeof renderSetup === "function") await renderSetup();
  } catch (e) { fail(e); }
}

/* ---------- dashboard ---------- */
async function renderCosting() {
  if (!S.jobId) { $("#jobHead").innerHTML = "<p class='empty'>No jobs yet. Create one through the API (POST /v1/jobs) or your AI assistant, then import an estimate.</p>"; $("#cards").innerHTML = ""; $("#costTable").innerHTML = ""; return; }
  const c = await api(`/v1/jobs/${S.jobId}/costing`), j = c.job, s = c.summary;
  const taxBadge = j.ms_tax_applies
    ? `<span class="badge tax">MS Contractor's Tax: ${usd(j.ms_contractors_tax)} &middot; ${usd(j.pre_tax_contract_amount)} &times; 1.0362694</span>`
    : `<span class="badge notax">MS Contractor's Tax: $0.00 &middot; ${j.project_type === "residential" ? "residential" : "commercial &le; $10k"}</span>`;
  $("#jobHead").innerHTML = `<h1>${esc(j.name)}</h1><span class="meta">${esc(j.job_number)} &middot; ${esc(j.client_name)} &middot; ${esc(j.city_state)}</span>
    <span class="badge">${j.project_type}</span><span class="badge">${j.status}</span>${taxBadge}`;
  const pend = s.pending_approvals;
  $("#cards").innerHTML = [
    ["Total Contract Value", usd(s.total_contract_amount), `Pre-tax ${usd(s.pre_tax_contract_amount)} + tax ${usd(s.ms_contractors_tax)}`],
    ["Actual Cost to Date", usd(s.total_actual), `Materials ${usd(s.actual_materials.total)} &middot; Labor ${usd(s.actual_labor.total)}`],
    ["Remaining Budget", usd(s.remaining_budget), `${s.percent_used ?? 0}% of ${usd(s.budget)} used`],
    ["Pending Approvals", String(pend.total), `${pend.receipts} receipts &middot; ${pend.timesheets} timesheets`, pend.total > 0],
  ].map(([l, v, sub, al]) => `<div class="card${al ? " alert" : ""}"><small>${l}</small><b class="${String(v).startsWith("-") ? "neg" : ""}">${v}</b><div class="sub">${sub}</div></div>`).join("");
  const labels = { ok: "OK", warning: "Warning", over_budget: "Over Budget" };
  const rows = c.divisions.map(d => {
    const w = Math.min(100, d.percent_used ?? (d.total_actual > 0 ? 100 : 0));
    return `<tr><td class="div">${d.csi_code} ${esc(d.csi_title)}<small>${d.actual_labor.hours_approved + d.actual_labor.hours_pending} hrs${d.flagged_amount ? " &middot; flagged " + usd(d.flagged_amount) : ""}</small></td>
      <td>${usd(d.budget)}</td><td>${usd(d.actual_materials.total)}${d.actual_materials.pending ? `<br><small class="fine">${usd(d.actual_materials.pending)} pend.</small>` : ""}</td>
      <td>${usd(d.actual_labor.total)}${d.actual_labor.pending ? `<br><small class="fine">${usd(d.actual_labor.pending)} pend.</small>` : ""}</td>
      <td><b>${usd(d.total_actual)}</b></td><td class="${d.variance < 0 ? "neg" : ""}">${usd(d.variance)}</td>
      <td><span class="bar"><i class="${d.alert}" style="width:${w}%"></i></span> ${d.percent_used == null ? "-" : d.percent_used + "%"}</td>
      <td><span class="tag ${d.alert}">${labels[d.alert]}</span></td></tr>`;
  }).join("");
  $("#costTable").innerHTML = `<thead><tr><th>CSI Division</th><th>Budget</th><th>Materials</th><th>Labor</th><th>Actual</th><th>Variance</th><th>Used</th><th>Status</th></tr></thead>
    <tbody>${rows || "<tr><td colspan=8 class='empty'>No budget yet - import an estimate under Exports &amp; Tools.</td></tr>"}
    <tr class="total"><td>Job Total</td><td>${usd(s.budget)}</td><td>${usd(s.actual_materials.total)}</td><td>${usd(s.actual_labor.total)}</td><td>${usd(s.total_actual)}</td>
    <td class="${s.variance < 0 ? "neg" : ""}">${usd(s.variance)}</td><td>${s.percent_used == null ? "-" : s.percent_used + "%"}</td><td><span class="tag ${s.alert}">${labels[s.alert]}</span></td></tr></tbody>`;
}

/* ---------- queues ---------- */
async function renderQueues() {
  const rcQ = $("#rcAllJobs").checked || !S.jobId ? "" : `&job_id=${S.jobId}`;
  const tsQ = $("#tsAllJobs").checked || !S.jobId ? "" : `&job_id=${S.jobId}`;
  const [rp, tp, recent, allP] = await Promise.all([
    api(`/v1/receipts?status=pending${rcQ}`), api(`/v1/timesheets?status=pending${tsQ}`),
    api(`/v1/receipts?limit=15${rcQ}`), api("/v1/approvals/pending")]);
  $("#rcBadge").textContent = allP.counts.receipts || ""; $("#tsBadge").textContent = allP.counts.timesheets || "";
  $("#rcQueue").innerHTML = rp.length ? rp.map(r => receiptItem(r, true)).join("") : "<div class='empty'>Nothing waiting. &#10003;</div>";
  $("#rcRecent").innerHTML = recent.length ? recent.map(r => receiptItem(r, false)).join("") : "<div class='empty'>No receipts yet.</div>";
  $("#tsQueue").innerHTML = tp.length ? tp.map(t => `<div class="item"><div><div class="t">${esc(t.employee_name)} &middot; ${t.work_date}</div>
      <div class="m">${esc(t.job_number)} &middot; ${t.csi_code} ${esc(t.csi_title)} &middot; ${t.regular_hours} reg + ${t.overtime_hours} OT @ ${usd(t.hourly_rate_snapshot)}${t.notes ? " &middot; " + esc(t.notes) : ""}</div></div>
      <div class="amt">${usd(t.labor_cost)}</div>
      <div class="acts"><button class="ok" data-act="ts" data-id="${t.id}" data-st="approved">Approve</button><button class="flag" data-act="ts" data-id="${t.id}" data-st="flagged">Flag</button></div></div>`).join("")
    : "<div class='empty'>Nothing waiting. &#10003;</div>";
}
function receiptItem(r, actions) {
  return `<div class="item"><div><div class="t">${esc(r.vendor)} ${actions ? "" : `<span class="tag ${r.status}">${r.status}</span>`}</div>
    <div class="m">${r.receipt_date} &middot; ${esc(r.job_number)} &middot; ${r.csi_code} ${esc(r.csi_title)} &middot; by ${esc(r.submitted_by)}${r.description ? " &middot; " + esc(r.description) : ""}
    ${r.file_url ? ` &middot; <a href="#" data-file="${r.file_url}">view photo</a>` : ""}${r.review_note ? ` &middot; note: ${esc(r.review_note)}` : ""}</div></div>
    <div class="amt">${usd(r.amount)}</div>
    ${actions ? `<div class="acts"><button class="ok" data-act="rc" data-id="${r.id}" data-st="approved">Approve</button><button class="flag" data-act="rc" data-id="${r.id}" data-st="flagged">Flag</button></div>` : ""}</div>`;
}
document.addEventListener("click", async ev => {
  const b = ev.target.closest("button[data-act]");
  if (b) {
    let note = null;
    if (b.dataset.st === "flagged") { note = prompt("Why is this flagged? (optional)"); if (note === null) return; }
    const kind = b.dataset.act === "rc" ? "receipts" : "timesheets";
    b.disabled = true;
    try {
      await api(`/v1/${kind}/${b.dataset.id}/status`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: b.dataset.st, reviewed_by: S.name || "Office", note }) });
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
    if (r.suggested_csi_code && [...f.elements.csi_code.options].some(o => o.value === r.suggested_csi_code)) set("csi_code", r.suggested_csi_code);
    const warn = (r.warnings || []).length ? `<br><small>&#9888; ${r.warnings.map(esc).join(" &middot; ")}</small>` : "";
    st.className = "scan done " + r.confidence;
    st.innerHTML = `<b>&#10024; Auto-filled from photo &mdash; verify before submitting</b><br><small>Confidence: ${r.confidence} &middot; CSI ${r.suggested_csi_code} ${esc(r.suggested_csi_name)} (${r.csi_confidence}) &middot; ${esc(r.engine)}</small>${warn}`;
  } catch (e) {
    st.className = "scan err"; st.innerHTML = `Couldn't read this photo (${esc(e.message)}). Enter the fields by hand.`;
  }
}
$("#rcFile").addEventListener("change", e => {
  const f = e.target.files[0], img = $("#rcPreview");
  clearAutofill();
  $("#rcFileLabel").innerHTML = f ? "&#128206; " + esc(f.name) + " &middot; tap to retake" : "&#128247; Snap or upload receipt photo";
  if (f && f.type.startsWith("image/")) { img.src = URL.createObjectURL(f); img.className = "show"; scanReceipt(f); } else { img.className = ""; }
});
$("#receiptForm").addEventListener("input", e => e.target.classList && e.target.classList.remove("autofilled"));

/* ---------- receipt form ---------- */
$("#receiptForm").addEventListener("submit", async e => {
  e.preventDefault();
  const fd = new FormData(e.target);
  if (!fd.get("file") || !fd.get("file").size) fd.delete("file");
  fd.set("amount", String(fd.get("amount")).replace(/[$,]/g, ""));
  const btn = $("button[type=submit]", e.target); btn.disabled = true;
  try {
    const r = await api("/v1/receipts", { method: "POST", body: fd });
    toast(`Receipt #${r.id} submitted - ${usd(r.amount)}`);
    ["vendor", "amount", "description"].forEach(n => (e.target.elements[n].value = ""));
    e.target.elements.file.value = ""; $("#rcPreview").className = ""; clearAutofill(); $("#rcFileLabel").innerHTML = "&#128247; Snap or upload receipt photo";
    await Promise.all([renderQueues(), renderCosting()]);
  } catch (err) { fail(err); } finally { btn.disabled = false; }
});

/* ---------- timesheet form ---------- */
function calcTs() {
  const f = $("#tsForm"), emp = S.emps.find(x => String(x.id) === f.elements.employee_id.value);
  if (!emp) { $("#tsCalc").innerHTML = "Add crew members via the API (POST /v1/employees)."; return; }
  const reg = parseFloat(f.elements.regular_hours.value) || 0, ot = parseFloat(f.elements.overtime_hours.value) || 0;
  const cost = Math.round((reg * emp.burdened_hourly_rate + ot * emp.burdened_hourly_rate * emp.overtime_multiplier) * 100) / 100;
  $("#tsCalc").innerHTML = `Burdened labor cost: <b>${usd(cost)}</b><br><small class="fine">${reg} reg &times; ${usd(emp.burdened_hourly_rate)} + ${ot} OT &times; ${usd(emp.burdened_hourly_rate)} &times; ${emp.overtime_multiplier}</small>`;
}
["input", "change"].forEach(ev => $("#tsForm").addEventListener(ev, calcTs));
$("#tsForm").addEventListener("submit", async e => {
  e.preventDefault();
  const el = e.target.elements;
  const body = { job_id: +el.job_id.value, csi_code: el.csi_code.value, employee_id: +el.employee_id.value, work_date: el.work_date.value,
    regular_hours: el.regular_hours.value || "0", overtime_hours: el.overtime_hours.value || "0", notes: el.notes.value };
  try {
    const t = await api("/v1/timesheets", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    toast(`Logged ${t.regular_hours + t.overtime_hours} hrs for ${t.employee_name} - ${usd(t.labor_cost)}`); el.notes.value = "";
    await Promise.all([renderQueues(), renderCosting()]);
  } catch (err) { fail(err); }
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
  if (!S.jobId) return toast("Pick a job first", true);
  const p = $("#exPending").checked ? "&include_pending=true" : "";
  const map = { "jt-csv": [`/v1/exports/jobtread/${S.jobId}?format=csv${p}`, "jobtread.csv"],
    "jt-json": [`/v1/exports/jobtread/${S.jobId}?format=json${p}`, "jobtread.json"],
    "qb-exp": [`/v1/exports/quickbooks/${S.jobId}?kind=expenses${p}`, "quickbooks-expenses.csv"],
    "qb-time": [`/v1/exports/quickbooks/${S.jobId}?kind=timesheets${p}`, "quickbooks-timesheets.csv"] };
  try { await download(...map[b.dataset.export]); toast("Downloaded"); } catch (e) { fail(e); }
}));

/* ---------- estimate import ---------- */
$("#estForm").addEventListener("submit", async e => {
  e.preventDefault();
  if (!S.jobId) return toast("Pick a job first", true);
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
$("#taxForm").addEventListener("submit", async e => {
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
  const b = $$("#tabs button").find(x => x.dataset.tab === name) || $$("#tabs button")[0];
  $$("#tabs button").forEach(x => x.classList.toggle("active", x === b));
  $$(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
}
$$("#tabs button").forEach(b => b.addEventListener("click", () => {
  showTab(b.dataset.tab); history.replaceState(null, "", "#" + b.dataset.tab); window.scrollTo(0, 0);
}));
if (location.hash) showTab(location.hash.slice(1));
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));
$("#jobSelect").addEventListener("change", e => {
  S.jobId = e.target.value; localStorage.setItem("co.job", S.jobId);
  $$(".jobPick").forEach(s => (s.value = S.jobId));
  renderCosting().catch(fail); renderQueues().catch(fail);
  if (typeof renderSetup === "function") renderSetup().catch(fail);
});
$("#companySelect").addEventListener("change", e => { S.companyId = e.target.value; localStorage.setItem("co.company", S.companyId); S.jobId = ""; refreshAll(); });
$("#refreshBtn").addEventListener("click", refreshAll);
["#rcAllJobs", "#tsAllJobs"].forEach(q => $(q).addEventListener("change", () => renderQueues().catch(fail)));
function openSettings() { $("#setName").value = S.name; $("#setKey").value = S.key; $("#settingsDlg").showModal(); }
$("#settingsBtn").addEventListener("click", openSettings);
$("#saveSettings").addEventListener("click", () => {
  S.name = $("#setName").value.trim(); S.key = $("#setKey").value.trim();
  localStorage.setItem("co.name", S.name); localStorage.setItem("co.key", S.key);
  $$(".myName").forEach(i => (i.value = S.name)); setTimeout(refreshAll, 50);
});
window.addEventListener("DOMContentLoaded", refreshAll);
