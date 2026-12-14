/* Setup tab: jobs, CSI budget lines, crew & burdened rates. Uses globals from app.js (S, api, $, $$, usd, esc, toast, fail). */
"use strict";
const ROLES = ["field", "superintendent", "pm", "owner", "bookkeeper", "subcontractor"];
let SETUP = { crew: [], lines: [] };

function csiOptions(sel) {
  return S.codes.filter(c => c.active).map(c => `<option value="${c.code}"${c.code === sel ? " selected" : ""}>${esc(c.label)}</option>`).join("");
}
const taxTimers = {};
function taxPreview(form, outSel) {
  clearTimeout(taxTimers[outSel]);
  taxTimers[outSel] = setTimeout(async () => {
    const el = form.elements, out = $(outSel);
    const amt = String(el.pre_tax_contract_amount.value || "0").replace(/[$,]/g, "");
    const ptype = (form.querySelector("input[name=project_type]:checked") || {}).value || "commercial";
    if (isNaN(parseFloat(amt))) { out.innerHTML = ""; return; }
    try {
      const r = await api("/v1/tax/ms-contractors", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pre_tax_amount: amt, project_type: ptype }) });
      out.className = "taxprev " + (r.taxable ? "tax" : "notax");
      out.innerHTML = r.taxable
        ? `<b>MS Contractor's Tax ${usd(r.ms_contractors_tax)}</b> &middot; ${usd(r.pre_tax_amount)} &times; 1.0362694 = <b>${usd(r.total_with_tax)}</b> total contract`
        : `<b>MS Contractor's Tax $0.00</b> &middot; ${ptype === "residential" ? "residential contract" : "commercial &le; $10,000"} &middot; total ${usd(r.total_with_tax)}`;
    } catch (e) { out.innerHTML = ""; }
  }, 200);
}

async function renderSetup() {
  if (!$("#tab-setup")) return;
  const job = S.jobs.find(j => String(j.id) === S.jobId);
  const f = $("#editJobForm");
  $("#editJobEmpty").style.display = job ? "none" : "block";
  f.style.display = job ? "block" : "none";
  $("#budgetPanel").style.display = job ? "block" : "none";
  if (job) {
    $("#editJobTitle").textContent = job.job_number + " - " + job.name;
    for (const k of ["job_number", "name", "client_name", "city_state", "status", "jobtread_job_id"]) f.elements[k].value = job[k] ?? "";
    f.elements.pre_tax_contract_amount.value = job.pre_tax_contract_amount.toFixed(2);
    f.elements.site_lat.value = job.site_lat ?? ""; f.elements.site_lng.value = job.site_lng ?? "";
    f.elements.geofence_radius_ft.value = job.geofence_radius_ft ?? 500;
    f.querySelectorAll("input[name=project_type]").forEach(r => (r.checked = r.value === job.project_type));
    taxPreview(f, "#editTax");
    SETUP.lines = await api(`/v1/jobs/${job.id}/budget-lines`);
    renderLines(job);
  }
  if (can("employees.rates")) { SETUP.crew = await api("/v1/employees"); renderCrew(); }
  if (can("users.manage")) await renderUsers();
  taxPreview($("#newJobForm"), "#newTax");
}

function renderLines(job) {
  const total = SETUP.lines.reduce((a, l) => a + l.budget_amount, 0);
  const rows = SETUP.lines.map(l => `<tr data-line="${l.id}">
      <td><select name="csi_code">${csiOptions(l.csi_code)}</select></td>
      <td><input name="description" value="${esc(l.description)}"></td>
      <td><input name="budget_amount" inputmode="decimal" value="${l.budget_amount.toFixed(2)}"></td>
      <td class="acts"><button class="primary sm" data-bl="save">Save</button><button class="flag sm" data-bl="del" title="Delete line">&times;</button></td></tr>`).join("");
  const markup = job.pre_tax_contract_amount - total;
  $("#linesTable").innerHTML = `<thead><tr><th>CSI Division</th><th>Description</th><th>Budget ($)</th><th></th></tr></thead><tbody>${rows ||
    "<tr><td colspan=4 class='empty'>No budget lines yet - add one below or import an estimate.</td></tr>"}
    <tr class="newline"><td><select name="csi_code">${csiOptions("01")}</select></td><td><input name="description" placeholder="New line description"></td>
    <td><input name="budget_amount" inputmode="decimal" placeholder="0.00"></td><td class="acts"><button class="ok sm" data-bl="add">+ Add</button></td></tr>
    <tr class="total"><td>Budget total</td><td class="fine">Pre-tax contract ${usd(job.pre_tax_contract_amount)} &middot; margin ${usd(markup)}</td><td>${usd(total)}</td><td></td></tr></tbody>`;
}

function renderCrew() {
  $("#crewTable").innerHTML = `<thead><tr><th>Name</th><th>Role</th><th>Burdened $/hr</th><th>OT &times;</th><th>Active</th><th></th></tr></thead><tbody>${
    SETUP.crew.map(e => `<tr data-emp="${e.id}" class="${e.active ? "" : "inactive"}">
      <td><input name="name" value="${esc(e.name)}"></td>
      <td><select name="role">${ROLES.map(r => `<option${r === e.role ? " selected" : ""}>${r}</option>`).join("")}</select></td>
      <td><input name="burdened_hourly_rate" inputmode="decimal" value="${e.burdened_hourly_rate.toFixed(2)}"></td>
      <td><input name="overtime_multiplier" inputmode="decimal" value="${e.overtime_multiplier}"></td>
      <td><label class="switch"><input type="checkbox" name="active"${e.active ? " checked" : ""}><span></span></label></td>
      <td class="acts"><button class="primary sm" data-emp-save>Save</button></td></tr>`).join("") || "<tr><td colspan=6 class='empty'>No crew yet.</td></tr>"}</tbody>`;
}

function rowVals(tr) { const o = {}; tr.querySelectorAll("input,select").forEach(i => (o[i.name] = i.type === "checkbox" ? i.checked : i.value)); return o; }
const JSONH = { "Content-Type": "application/json" };

document.addEventListener("click", async ev => {
  const bl = ev.target.closest("button[data-bl]");
  if (bl) {
    ev.preventDefault();
    const tr = bl.closest("tr"), v = rowVals(tr);
    if (v.budget_amount !== undefined) v.budget_amount = String(v.budget_amount).replace(/[$,]/g, "");
    try {
      if (bl.dataset.bl === "add") {
        if (!v.budget_amount) return toast("Enter a budget amount", true);
        await api(`/v1/jobs/${S.jobId}/budget-lines`, { method: "POST", headers: JSONH, body: JSON.stringify(v) }); toast("Budget line added");
      } else if (bl.dataset.bl === "save") {
        await api(`/v1/jobs/${S.jobId}/budget-lines/${tr.dataset.line}`, { method: "PATCH", headers: JSONH, body: JSON.stringify(v) }); toast("Budget line saved");
      } else {
        if (!confirm("Delete this budget line?")) return;
        await api(`/v1/jobs/${S.jobId}/budget-lines/${tr.dataset.line}`, { method: "DELETE" }); toast("Budget line deleted");
      }
      await renderSetup(); renderCosting().catch(fail);
    } catch (e) { fail(e); }
    return;
  }
  const es = ev.target.closest("button[data-emp-save]");
  if (es) {
    ev.preventDefault();
    const tr = es.closest("tr"), v = rowVals(tr);
    v.burdened_hourly_rate = String(v.burdened_hourly_rate).replace(/[$,]/g, "");
    try {
      const e = await api(`/v1/employees/${tr.dataset.emp}`, { method: "PATCH", headers: JSONH, body: JSON.stringify(v) });
      toast(`Saved ${e.name} - new rate applies to new timesheets only`); await renderSetup(); await loadRefs();
    } catch (err) { fail(err); }
  }
});

function jobBody(form) {
  const el = form.elements, o = {};
  for (const k of ["job_number", "name", "client_name", "city_state", "status", "jobtread_job_id"]) if (el[k]) o[k] = el[k].value.trim();
  o.project_type = (form.querySelector("input[name=project_type]:checked") || {}).value;
  o.pre_tax_contract_amount = String(el.pre_tax_contract_amount.value || "0").replace(/[$,]/g, "");
  const lat = el.site_lat.value.trim(), lng = el.site_lng.value.trim(), rad = el.geofence_radius_ft.value.trim();
  if (lat !== "" || lng !== "") { o.site_lat = lat === "" ? null : Number(lat); o.site_lng = lng === "" ? null : Number(lng); }
  else if (form.id === "editJobForm") { o.site_lat = null; o.site_lng = null; }                 // both blank on an edit = remove the geofence
  if (rad !== "") o.geofence_radius_ft = Number(rad);
  return o;
}
document.addEventListener("click", async e => {                       // "Use My Current Location" (stand on the jobsite, tap)
  const b = e.target.closest("button.geoHere"); if (!b) return;
  const f = b.closest("form"), old = b.innerHTML;
  b.disabled = true; b.textContent = "Getting location\u2026";
  try {
    const g = await getGps();
    if (!g) return toast("Couldn't get your location - allow location access for this site, or type the coordinates.", true);
    f.elements.site_lat.value = g.lat; f.elements.site_lng.value = g.lng;
    toast("Location filled in (accurate to about " + (g.accuracy_m || "?") + " m). Tap Save to keep it.");
  } finally { b.disabled = false; b.innerHTML = old; }
});
$("#newJobForm").addEventListener("input", () => taxPreview($("#newJobForm"), "#newTax"));
$("#editJobForm").addEventListener("input", () => taxPreview($("#editJobForm"), "#editTax"));
$("#newJobForm").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    const j = await api("/v1/jobs", { method: "POST", headers: JSONH, body: JSON.stringify(jobBody(e.target)) });
    toast(`Created job ${j.job_number}`); e.target.reset(); S.jobId = String(j.id); localStorage.setItem("co.job", S.jobId); await refreshAll();
  } catch (err) { fail(err); }
});
$("#editJobForm").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    const j = await api(`/v1/jobs/${S.jobId}`, { method: "PATCH", headers: JSONH, body: JSON.stringify(jobBody(e.target)) });
    toast(`Saved ${j.job_number} - MS tax ${usd(j.ms_contractors_tax)}`); await refreshAll();
  } catch (err) { fail(err); }
});
$("#newCrewForm").addEventListener("submit", async e => {
  e.preventDefault();
  const el = e.target.elements;
  const body = { name: el.name.value.trim(), role: el.role.value, burdened_hourly_rate: String(el.burdened_hourly_rate.value).replace(/[$,]/g, ""),
    overtime_multiplier: el.overtime_multiplier.value || "1.5" };
  try { const emp = await api("/v1/employees", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
    toast(`Added ${emp.name}`); e.target.reset(); el.overtime_multiplier.value = "1.5"; await renderSetup(); await loadRefs(); } catch (err) { fail(err); }
});


/* ---------- user logins (owner / pm) ---------- */
const ROLE_HELP = { owner: "everything", pm: "everything except company admin", bookkeeper: "costing, approvals, exports (no job edits / logins)",
  superintendent: "receipts, crew hours, budgets & sub draws (no contract $ / pay rates)", field: "own receipts & hours only",
  subcontractor: "outside portal: assigned jobs, own uploads, job chat + DMs with owner/PM/super - nothing else" };
async function renderUsers() {
  if (!$("#usersTable") || !can("users.manage")) return;
  const users = await api("/v1/auth/users");
  const emps = SETUP.crew || [];
  const empOpts = sel => "<option value=''>- not linked -</option>" + emps.map(e => `<option value="${e.id}" ${e.id === sel ? "selected" : ""}>${esc(e.name)}</option>`).join("");
  const roleOpts = sel => ROLES.filter(r => r !== "owner" || S.me.role === "owner" || sel === "owner")
    .map(r => `<option ${r === sel ? "selected" : ""}>${r}</option>`).join("");
  $("#usersTable").innerHTML = `<thead><tr><th>Login</th><th>Role</th><th>Crew link</th><th>Active</th><th>Clock PIN</th><th>Last sign-in</th><th></th></tr></thead><tbody>${
    users.map(u => `<tr data-user="${u.id}"><td class="div">${esc(u.display_name)}<br><small class="useremail">${esc(u.username)}${u.is_demo ? " &middot; demo" : ""}</small></td>
      <td><select name="role">${roleOpts(u.role)}</select></td><td><select name="employee_id">${empOpts(u.employee_id)}</select></td>
      <td><label class="switch"><input type="checkbox" name="active" ${u.active ? "checked" : ""}><span></span></label></td>
      <td>${u.role === "subcontractor" ? '<small class="fine">n/a</small>' : (u.has_clock_pin ? '<span class="tag approved">PIN set</span>' : '<span class="tag flagged">No PIN</span>') + ' <button class="ghost sm" data-userpin="' + u.id + '" data-name="' + esc(u.display_name) + '">Set PIN</button>'}</td>
      <td><small>${u.last_login_at ? new Date(u.last_login_at).toLocaleString() : "never"}</small></td>
      <td class="acts"><button class="ok sm" data-usersave="${u.id}">Save</button><button class="ghost sm" data-userreset="${u.id}" title="Make a one-time link so they can set a new password">Reset Link</button><button class="ghost sm" data-userpw="${u.id}">Set PW</button><button class="ghost sm" data-usertemp="${u.id}" data-name="${esc(u.display_name)}" title="Put this login back on the temporary password and PIN; they must choose their own the next time they sign in">Reset to temporary login</button>${u.must_change_credentials ? ' <span class="tag flagged">Temporary login</span>' : ''}</td></tr>`).join("")}</tbody>`;
  $("#newUserForm").elements.employee_id.innerHTML = empOpts(null);
  $("#newUserForm").elements.role.innerHTML = roleOpts("field");
  $("#roleHelp").innerHTML = Object.entries(ROLE_HELP).map(([r, h]) => `<b>${r}</b>: ${h}`).join(" &middot; ");
  if (typeof renderInviteAdmin === "function") await renderInviteAdmin();
}
document.addEventListener("click", async ev => {
  const s = ev.target.closest("[data-usersave]"), p = ev.target.closest("[data-userpw]");
  if (!s && !p) return;
  const id = (s || p).dataset.usersave || (s || p).dataset.userpw;
  let body;
  if (s) {
    const tr = s.closest("tr"), v = rowVals(tr);
    body = { role: v.role, active: v.active, employee_id: v.employee_id ? +v.employee_id : null };
  } else {
    const pw = prompt("New password for this login (min 8 characters). Their other sessions will be signed out.");
    if (!pw) return; body = { password: pw };
  }
  try { await api(`/v1/auth/users/${id}`, { method: "PATCH", headers: JSONH, body: JSON.stringify(body) }); toast(s ? "Login saved" : "Password reset"); renderUsers(); }
  catch (e) { fail(e); }
});
$("#newUserForm").addEventListener("submit", async e => {
  e.preventDefault();
  const el = e.target.elements;
  const body = { username: el.username.value.trim(), display_name: el.display_name.value.trim(), role: el.role.value,
    password: el.password.value.trim() || null, employee_id: el.employee_id.value ? +el.employee_id.value : null };
  try {
    const u = await api("/v1/auth/users", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
    toast(`Login created for ${u.display_name} (${u.role})` + (u.must_change_credentials ? " - temporary login; they set their own password and PIN the first time they sign in" : "")); e.target.reset(); renderUsers();
  } catch (err) { fail(err); }
});


/* Phase 10: owner / PM set or clear a login's 4-digit time-clock PIN (stored hashed; never shown again) */
document.addEventListener("click", async ev => {
  const b = ev.target.closest("[data-userpin]");
  if (!b) return;
  const pin = prompt("New 4-digit clock PIN for " + b.dataset.name + " (leave blank to remove it). They type it on Clock In and Clock Out.");
  if (pin === null) return;
  const v = pin.trim();
  if (v && !/^\d{4}$/.test(v)) return toast("The clock PIN must be exactly 4 digits", true);
  try {
    await api("/v1/auth/users/" + b.dataset.userpin + "/clock-pin", { method: "POST", headers: JSONH, body: JSON.stringify({ pin: v || null }) });
    toast(v ? "Clock PIN set for " + b.dataset.name : "Clock PIN removed"); renderUsers();
  } catch (e) { fail(e); }
});

/* v8.23.0: owner / PM put a login back on the shared temporary password + PIN (must change on next sign-in) */
document.addEventListener("click", async ev => {
  const b = ev.target.closest("[data-usertemp]");
  if (!b) return;
  if (!confirm("Reset " + b.dataset.name + " to the temporary login? Their password and PIN go back to the temporary ones, they are signed out, and they must choose their own password and PIN the next time they sign in.")) return;
  try {
    await api("/v1/auth/users/" + b.dataset.usertemp + "/reset-temporary", { method: "POST", headers: JSONH, body: "{}" });
    toast(b.dataset.name + " is back on the temporary login"); renderUsers();
  } catch (e) { fail(e); }
});
