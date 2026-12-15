/* Contractor Ops v8.14.0 (Phase 30): Sage 100 Contractor-style payroll inside the Accounting tab - payroll runs
   (5-1 Payroll Records) from approved timesheets + salaries, paycheck edits / tax overrides / payroll-service import, Final
   (posts PR), paycheck + direct-deposit advice printing, NACHA / CSV direct-deposit files, employee payroll setup (5-2),
   Payroll Setup + withholding tables with their sources (5-6) and the payroll exports (register, 941, 940, MS, W-2 data).
   Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, usd, today). Spanish via i18n_dict.js phrases. */
"use strict";
(function () {
  const JSONH = { "Content-Type": "application/json" };
  const R = { runs: [], run: null, emps: [], settings: null, rep: null, pc: null, emp: null, tab: null };
  const L = s => s;
  const money = v => usd(Number(v || 0));
  const kpi = (label, value, cls) => "<div class='acct-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>";
  const span = t => "<span>" + esc(t) + "</span>";
  const FEDST = { single: L("Single or married filing separately"), mfj: L("Married filing jointly"), hoh: L("Head of household") };
  /* report field names -> readable labels (line5a_ss_wages -> Line 5a ss wages) */
  const nice = k => { const t = String(k).replace(/^line(\d+[a-z]?)_/, "Line $1 - ").replace(/^box(\d+[a-z]?)_/, "Box $1 - ").replace(/_/g, " ")
    .replace(/\bss\b/g, "Social Security").replace(/\bfit\b/g, "federal income tax").replace(/\baddl\b/g, "additional").replace(/\bms\b/gi, "MS"); return t.charAt(0).toUpperCase() + t.slice(1); };
  const val = v => v && typeof v === "object" ? Object.entries(v).map(([a, b]) => a + ": " + b).join(" | ") : v;
  const paneOn = () => { const b = $("[data-acct-sub='payroll']"); return document.body.dataset.tab === "accounting" && b && b.classList.contains("active"); };
  const FREQ = { weekly: L("Weekly"), biweekly: L("Every two weeks"), semimonthly: L("Twice a month"), monthly: L("Monthly") };
  const STATUS = { draft: L("Draft"), final: L("Final"), void: L("Void") };
  const TAXES = [["fit", L("Federal income tax")], ["ss_ee", L("Social Security")], ["medicare_ee", L("Medicare")], ["ms_wh", L("Mississippi income tax")],
    ["other_deductions", L("Other deductions")], ["ss_er", L("Employer Social Security")], ["medicare_er", L("Employer Medicare")], ["futa", L("FUTA")], ["suta", L("MS SUTA")]];
  const tag = s => "<span class='tag " + ({ draft: "submitted", final: "approved", void: "rejected" }[s] || "") + "'>" + esc(STATUS[s] || s) + "</span>";

  async function openPdf(promise) {
    const w = window.open("", "_blank");
    try { const res = await promise; const url = URL.createObjectURL(await res.blob()); if (w) w.location = url; else window.location = url; }
    catch (err) { if (w) w.close(); throw err; }
  }
  async function download(path, name, opts) {
    const res = await api(path, opts), blob = await res.blob();
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.click(); a.remove();
  }

  async function render() {
    if (!paneOn() || !can("payroll.view")) return;
    if (!$("#prRepYear").value) { $("#prRepYear").value = new Date().getFullYear(); $("#prRepQ").value = String(Math.floor(new Date().getMonth() / 3) + 1); }
    const [runs, emps, set] = await Promise.all([api("/v1/payroll/runs"), api("/v1/payroll/employees"), api("/v1/payroll/settings")]);
    R.runs = runs; R.emps = emps; R.settings = set;
    drawRuns(); drawEmps(); drawSetup();
    const open = R.run ? R.runs.find(r => r.id === R.run.id) : R.runs.find(r => r.status === "draft");
    if (open) await openRun(open.id); else $("#prRunPanel").hidden = true;
  }
  function drawRuns() {
    let html = "<thead><tr><th>" + esc(L("Check date")) + "</th><th>" + esc(L("Period")) + "</th><th>" + esc(L("Pay frequency")) + "</th><th>" + esc(L("Paychecks")) +
      "</th><th class='num'>" + esc(L("Gross")) + "</th><th class='num'>" + esc(L("Net")) + "</th><th>" + esc(L("Status")) + "</th></tr></thead><tbody>";
    for (const r of R.runs) {
      html += "<tr class='gl-row' data-prrun='" + r.id + "' tabindex='0' role='button'><td>" + esc(r.check_date) + "</td><td>" + esc(r.period_start) + " &ndash; " + esc(r.period_end) + "</td><td>" + span(FREQ[r.frequency]) +
        "</td><td>" + r.count + "</td><td class='num'>" + money(r.gross) + "</td><td class='num'>" + money(r.net) + "</td><td>" + tag(r.status) + "</td></tr>";
    }
    if (!R.runs.length) html += "<tr><td colspan='7' class='fine'>" + esc(L("No payrolls yet. Set up employees below, then start a payroll.")) + "</td></tr>";
    $("#prRuns").innerHTML = html + "</tbody>";
  }
  async function openRun(id) {
    R.run = await api("/v1/payroll/runs/" + id);
    drawRun();
  }
  function drawRun() {
    const r = R.run, draft = r.status === "draft";
    $("#prRunPanel").hidden = false;
    $("#prRunTitle").innerHTML = span(L("Payroll Records")) + " - " + esc(r.period_start) + " / " + esc(r.period_end) + " (" + span(L("Check date")) + " " + esc(r.check_date) + ")";
    const t = r.totals;
    const taxes = t.fit + t.ss_ee + t.medicare_ee + t.ms_wh;
    $("#prKpis").innerHTML = kpi(L("Paychecks"), r.count + "") + kpi(L("Gross"), money(t.gross)) + kpi(L("Employee taxes"), money(taxes)) + kpi(L("Net"), money(t.net)) +
      kpi(L("Employer taxes"), money(t.employer_taxes)) + kpi(L("Status"), "<span>" + esc(STATUS[r.status]) + "</span>");
    const warn = $("#prWarn");
    warn.hidden = !r.has_missing;
    warn.textContent = r.has_missing ? L("Some tax amounts are missing (no table for this year). Enter the table in Payroll Setup, or type / import the amounts, before finishing.") : "";
    ["#prRecalc", "#prFinal", "#prDelete"].forEach(q => ($(q).hidden = !draft || !can("payroll.enter")));
    $(".pr-file").hidden = !draft || !can("payroll.enter");
    $("#prPrint").hidden = draft || !can("checks.print") || !can("payroll.enter"); $("#prStartWrap").hidden = $("#prPrint").hidden;
    const hasDd = r.paychecks.some(p => p.method === "dd" && p.status === "final");
    $("#prDdCsv").hidden = $("#prDdAch").hidden = draft || !hasDd || !can("payroll.setup");
    let html = "<thead><tr><th>" + esc(L("Employee")) + "</th><th class='num'>" + esc(L("Hours")) + "</th><th class='num'>" + esc(L("Gross")) + "</th><th class='num'>" + esc(L("Federal")) +
      "</th><th class='num'>" + esc(L("SS / Medicare")) + "</th><th class='num'>" + esc(L("Mississippi")) + "</th><th class='num'>" + esc(L("Other")) + "</th><th class='num'>" + esc(L("Net")) +
      "</th><th>" + esc(L("Pay by")) + "</th><th></th></tr></thead><tbody>";
    for (const p of r.paychecks) {
      const ov = Object.keys(p.overrides || {}).filter(k => k[0] !== "_");
      const mark = k => ov.includes(k) ? " <small class='pr-ov' title='" + esc(L("Changed / imported")) + "'>*</small>" : "";
      const acts = [];
      if (draft && can("payroll.enter")) acts.push("<button type='button' class='ghost sm' data-prpc='" + p.id + "'>" + esc(L("Edit")) + "</button>");
      if (p.status === "final" && can("payroll.enter") && can("checks.void")) acts.push("<button type='button' class='ghost sm' data-prvoid='" + p.id + "'>" + esc(L("Void")) + "</button>");
      html += "<tr" + (p.status === "void" ? " class='gl-off'" : "") + "><td>" + esc(p.employee) + (p.check_number ? " <small>#" + p.check_number + "</small>" : "") +
        (p.notes.length ? "<small class='fine'>" + p.notes.map(n => esc(n)).join("<br>") + "</small>" : "") + (p.status === "void" ? " " + tag("void") : "") +
        "</td><td class='num'>" + (p.regular_hours + p.overtime_hours).toFixed(2) + (p.overtime_hours ? "<small class='fine'>" + esc(L("OT")) + " " + p.overtime_hours.toFixed(2) + "</small>" : "") +
        "</td><td class='num'>" + money(p.gross) + "</td><td class='num'>" + money(p.fit) + mark("fit") + "</td><td class='num'>" + money(p.ss_ee + p.medicare_ee) + mark("ss_ee") + mark("medicare_ee") +
        "</td><td class='num'>" + money(p.ms_wh) + mark("ms_wh") + "</td><td class='num'>" + money(p.other_deductions) + "</td><td class='num'><b>" + money(p.net) + "</b></td><td>" +
        span(p.method === "dd" ? L("Direct deposit") : L("Check")) + "</td><td class='acts'>" + acts.join(" ") + "</td></tr>";
    }
    if (!r.paychecks.length) html += "<tr><td colspan='10' class='fine'>" + esc(L("No paychecks - no approved time in this period for employees on payroll.")) + "</td></tr>";
    $("#prChecks").innerHTML = html + "</tbody>";
  }
  async function newRun(e) {
    e.preventDefault();
    const el = $("#prNewForm").elements;
    const body = { period_start: el.period_start.value, period_end: el.period_end.value, check_date: el.check_date.value, frequency: el.frequency.value };
    const d = await api("/v1/payroll/runs", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
    $("#prNewForm").hidden = true;
    R.run = d;
    toast(d.count + " " + L("paychecks created") + (d.skipped && d.skipped.length ? " - " + d.skipped.length + " " + L("employees with time are not set up for payroll") : ""));
    await render();
  }
  function showNew() {
    const f = $("#prNewForm"), el = f.elements;
    const d = new Date(); const day = d.getDay(); const end = new Date(d); end.setDate(d.getDate() - ((day + 1) % 7));
    const start = new Date(end); start.setDate(end.getDate() - 6);
    const iso = x => { const y = new Date(x); y.setMinutes(y.getMinutes() - y.getTimezoneOffset()); return y.toISOString().slice(0, 10); };
    el.period_start.value = iso(start); el.period_end.value = iso(end); el.check_date.value = today();
    el.frequency.value = (R.settings && R.settings.frequency) || "weekly";
    f.hidden = false;
  }

  /* paycheck edit */
  async function openPc(id) {
    const p = R.run.paychecks.find(x => x.id === +id); R.pc = p;
    const f = $("#prPcForm"); f.reset();
    $("#prPcTitle").textContent = L("Paycheck") + " - " + p.employee;
    f.elements.other_pay.value = p.other_pay || ""; f.elements.other_pay_memo.value = p.other_pay_memo || ""; f.elements.method.value = p.method;
    $("#prPcTaxes").innerHTML = TAXES.map(([k, lbl]) => "<label>" + span(lbl) + " <small>(" + money(p[k]) + ")</small><input type='number' step='0.01' min='0' data-prtax='" + k + "' value='" +
      esc((p.overrides || {})[k] ?? "") + "'></label>").join("");
    const t = await api("/v1/payroll/paychecks/" + p.id + "/time");
    $("#prPcTime").innerHTML = "<thead><tr><th>" + esc(L("Date")) + "</th><th>" + esc(L("Job")) + "</th><th>CSI</th><th class='num'>" + esc(L("Hours")) + "</th><th class='num'>" + esc(L("Wages")) +
      "</th></tr></thead><tbody>" + t.map(x => "<tr><td>" + esc(x.work_date) + "</td><td>" + esc(jobName(x.job_id)) + "</td><td>" + esc(x.csi_code) + "</td><td class='num'>" + (x.regular_hours + x.overtime_hours).toFixed(2) +
      "</td><td class='num'>" + money(x.wages) + "</td></tr>").join("") + "</tbody>";
    $("#prPcDlg").showModal();
  }
  const jobName = id => { const j = (S.jobs || []).find(x => x.id === id); return j ? j.job_number : "#" + id; };
  async function savePc(e) {
    e.preventDefault();
    const el = $("#prPcForm").elements, ov = {};
    $$("[data-prtax]").forEach(i => { if (i.value !== "") ov[i.dataset.prtax] = i.value; });
    try {
      R.run = await api("/v1/payroll/paychecks/" + R.pc.id, { method: "PATCH", headers: JSONH, body: JSON.stringify({ other_pay: el.other_pay.value || 0,
        other_pay_memo: el.other_pay_memo.value, method: el.method.value, overrides: ov }) });
      $("#prPcDlg").close(); drawRun(); toast(L("Paycheck saved"));
    } catch (err) { fail(err); }
  }

  /* employees */
  function drawEmps() {
    let html = "<thead><tr><th>" + esc(L("Employee")) + "</th><th>" + esc(L("On payroll")) + "</th><th>" + esc(L("Pay")) + "</th><th>" + esc(L("Pay frequency")) + "</th><th>" + esc(L("Federal")) +
      "</th><th>" + esc(L("Mississippi")) + "</th><th>" + esc(L("Direct deposit")) + "</th><th></th></tr></thead><tbody>";
    for (const e of R.emps) {
      const pay = !e.setup ? "" : e.pay_type === "salary" ? money(e.salary_per_period) + " / " + esc(L("period")) : (e.hourly_rate != null ? money(e.hourly_rate) + " / " + esc(L("hr")) : "<span class='acct-neg'>" + esc(L("No rate")) + "</span>");
      html += "<tr" + (e.active ? "" : " class='gl-off'") + "><td>" + esc(e.name) + "<small class='fine'>" + esc(L("Job-cost rate")) + " " + money(e.job_cost_rate) + "</small></td><td>" +
        (e.on_payroll ? "<span class='tag approved'>" + esc(L("Yes")) + "</span>" : "") + "</td><td>" + pay + "</td><td>" + (e.setup ? span(FREQ[e.frequency]) : "") + "</td><td>" +
        (e.setup ? esc(e.fed_exempt ? L("Exempt") : FEDST[e.fed_filing_status] || e.fed_filing_status) : "") + "</td><td>" + (e.setup ? esc(e.ms_exempt ? L("Exempt") : money(e.ms_exemption)) : "") + "</td><td>" +
        (e.dd_enabled ? esc(e.dd_account) : "") + "</td><td class='acts'>" + (can("payroll.setup") ? "<button type='button' class='ghost sm' data-premp='" + e.employee_id + "'>" + esc(L("Edit")) + "</button>" : "") + "</td></tr>";
    }
    $("#prEmps").innerHTML = html + "</tbody>";
  }
  function openEmp(id) {
    const e = R.emps.find(x => x.employee_id === +id); R.emp = e;
    const f = $("#prEmpForm"); f.reset();
    $("#prEmpTitle").textContent = L("Employee Payroll Setup") + " - " + e.name;
    const set = (k, v) => { const el = f.elements[k]; if (!el) return; if (el.type === "checkbox") el.checked = !!v; else el.value = v ?? ""; };
    if (e.setup) Object.keys(e).forEach(k => { if (!["ssn", "dd_routing", "dd_account"].includes(k)) set(k, e[k]); });
    else { set("legal_name", e.name); set("frequency", (R.settings && R.settings.frequency) || "weekly"); set("state", "MS"); set("on_payroll", true); }
    f.elements.ssn.placeholder = e.ssn_on_file ? e.ssn + " - " + L("leave blank to keep") : "";
    f.elements.dd_routing.placeholder = e.dd_routing ? e.dd_routing + " - " + L("leave blank to keep") : "";
    f.elements.dd_account.placeholder = e.dd_account ? e.dd_account + " - " + L("leave blank to keep") : "";
    $("#prEmpDlg").showModal();
  }
  async function saveEmp(e) {
    e.preventDefault();
    const f = $("#prEmpForm"), body = {};
    Array.from(f.elements).forEach(el => { if (!el.name) return; if (el.type === "checkbox") body[el.name] = el.checked; else if (["ssn", "dd_routing", "dd_account"].includes(el.name)) { if (el.value.trim()) body[el.name] = el.value.trim(); } else body[el.name] = el.value; });
    try {
      await api("/v1/payroll/employees/" + R.emp.employee_id, { method: "PATCH", headers: JSONH, body: JSON.stringify(body) });
      $("#prEmpDlg").close(); toast(L("Payroll setup saved")); R.emps = await api("/v1/payroll/employees"); drawEmps();
    } catch (err) { fail(err); }
  }

  /* setup + tables */
  function drawSetup() {
    const s = R.settings, w = $("#prSetWarn");
    w.hidden = !s.warnings.length; w.innerHTML = s.warnings.map(x => esc(L(x))).join("<br>");
    let html = "<thead><tr><th>" + esc(L("Table")) + "</th><th>" + esc(L("Tax year")) + "</th><th>" + esc(L("Source")) + "</th><th>" + esc(L("Checked")) + "</th><th></th></tr></thead><tbody>";
    for (const t of s.tables) {
      html += "<tr><td>" + esc(t.jurisdiction === "fed" ? L("Federal (Pub 15-T)") : L("Mississippi")) + "</td><td>" + t.tax_year + "</td><td><small>" + esc(t.source) + "</small></td><td>" +
        (t.confirmed ? "<span class='tag approved'>" + esc(L("Yes")) + "</span>" : "<span class='tag rejected'>" + esc(L("Not confirmed")) + "</span>") + "</td><td class='acts'>" +
        (can("payroll.setup") ? "<button type='button' class='ghost sm' data-prtab='" + t.id + "'>" + esc(L("Edit")) + "</button>" : "") + "</td></tr>";
    }
    const yr = new Date().getFullYear() + 1;
    if (!s.tables.some(t => t.jurisdiction === "ms" && t.tax_year === yr)) html += "<tr><td>" + esc(L("Mississippi")) + "</td><td>" + yr + "</td><td colspan='3' class='acct-neg'>" + esc(L("Not published yet - enter it before the first payroll of the year, or import / type the amounts.")) + "</td></tr>";
    $("#prTables").innerHTML = html + "</tbody>";
  }
  function openSetup() {
    const s = R.settings, f = $("#prSetForm"), el = f.elements;
    ["cash_account", "frequency", "suta_rate", "suta_wage_base", "futa_rate", "futa_wage_base", "employer_ein", "ms_withholding_id", "ms_ui_account", "company_legal_name", "company_address"].forEach(k => (el[k].value = s[k] ?? ""));
    el.ss_wage_base.value = Object.entries(s.ss_wage_base).map(([y, v]) => y + ":" + v).join(", ");
    Object.keys(s.nacha).forEach(k => { if (el["nacha_" + k]) el["nacha_" + k].value = s.nacha[k] || ""; });
    $("#prSetDlg").showModal();
  }
  async function saveSetup(e) {
    e.preventDefault();
    const el = $("#prSetForm").elements, body = { nacha: {}, ss_wage_base: {} };
    ["cash_account", "frequency", "suta_rate", "suta_wage_base", "futa_rate", "futa_wage_base", "employer_ein", "ms_withholding_id", "ms_ui_account", "company_legal_name", "company_address"].forEach(k => (body[k] = el[k].value));
    if (body.suta_rate === "") body.suta_rate = null;
    el.ss_wage_base.value.split(",").forEach(p => { const [y, v] = p.split(":").map(x => (x || "").trim()); if (y && v) body.ss_wage_base[y] = Number(v); });
    ["bank_routing", "bank_name", "immediate_origin", "company_id", "company_name"].forEach(k => (body.nacha[k] = el["nacha_" + k].value));
    try { R.settings = await api("/v1/payroll/settings", { method: "PATCH", headers: JSONH, body: JSON.stringify(body) }); $("#prSetDlg").close(); drawSetup(); toast(L("Payroll setup saved")); }
    catch (err) { fail(err); }
  }
  function openTable(id) {
    const t = id ? R.settings.tables.find(x => x.id === +id) : null; R.tab = t;
    const el = $("#prTabForm").elements;
    el.jurisdiction.value = t ? t.jurisdiction : "ms"; el.tax_year.value = t ? t.tax_year : new Date().getFullYear() + 1;
    el.jurisdiction.disabled = el.tax_year.disabled = !!t;
    const tmpl = R.settings.tables.find(x => x.jurisdiction === el.jurisdiction.value);
    el.data.value = JSON.stringify(t ? t.data : (tmpl ? tmpl.data : {}), null, 1);
    el.source.value = t ? t.source : ""; el.confirmed.checked = t ? t.confirmed : false;
    $("#prTabDlg").showModal();
  }
  async function saveTable(e) {
    e.preventDefault();
    const el = $("#prTabForm").elements;
    let data; try { data = JSON.parse(el.data.value); } catch (_) { toast(L("The table is not valid JSON"), true); return; }
    try {
      await api("/v1/payroll/tax-tables/" + el.jurisdiction.value + "/" + el.tax_year.value, { method: "PUT", headers: JSONH, body: JSON.stringify({ data: data, source: el.source.value, confirmed: el.confirmed.checked }) });
      $("#prTabDlg").close(); R.settings = await api("/v1/payroll/settings"); drawSetup(); toast(L("Withholding table saved"));
    } catch (err) { fail(err); }
  }

  /* reports */
  async function showRep(kind) {
    const y = $("#prRepYear").value, q = $("#prRepQ").value;
    const qs = "year=" + y + (["941", "ms-ui", "ms-withholding"].includes(kind) ? "&quarter=" + q : "");
    const d = await api("/v1/payroll/reports/" + kind + "?" + qs);
    R.rep = { kind: kind, qs: qs };
    let html = "";
    if (d.rows && d.rows.length) {
      const cols = Object.keys(d.rows[0]).filter(c => c !== "employee_id");
      html = "<thead><tr>" + cols.map(c => "<th>" + esc(nice(c)) + "</th>").join("") + "</tr></thead><tbody>" + d.rows.map(r => "<tr>" + cols.map(c => "<td" + (typeof r[c] === "number" ? " class='num'" : "") + ">" + esc(r[c] ?? "") + "</td>").join("") + "</tr>").join("") + "</tbody>";
    } else {
      html = "<tbody>" + Object.entries(d).filter(([k, v]) => k !== "rows").map(([k, v]) => "<tr><td>" + esc(nice(k)) + "</td><td class='num'>" + esc(val(v)) + "</td></tr>").join("") + "</tbody>";
    }
    $("#prRep").innerHTML = "<caption>" + esc(d.form || kind) + "</caption>" + html;
    $("#prRepCsv").hidden = false;
  }

  function onClick(ev) {
    const t = ev.target;
    const go = (sel, fn) => { const b = t.closest(sel); if (b) { Promise.resolve(fn(b)).catch(fail); return true; } return false; };
    if (go("[data-prpc]", b => openPc(b.dataset.prpc))) return;
    if (go("[data-prvoid]", async b => { const vd = prompt(L("Void date (YYYY-MM-DD)"), today()); if (vd === null) return; const why = prompt(L("Reason for voiding"), "") || "";
      R.run = await api("/v1/payroll/paychecks/" + b.dataset.prvoid + "/void", { method: "POST", headers: JSONH, body: JSON.stringify({ void_date: vd, reason: why }) }); drawRun(); toast(L("Paycheck voided - a reversing entry was posted")); })) return;
    if (go("[data-premp]", b => openEmp(b.dataset.premp))) return;
    if (go("[data-prtab]", b => openTable(b.dataset.prtab))) return;
    if (go("[data-prrep]", b => showRep(b.dataset.prrep))) return;
    if (go("[data-prws]", b => { const k = b.dataset.prws, y = $("#prRepYear").value || new Date().getFullYear();
      return openPdf(api("/v1/payroll/worksheets/" + k + ".pdf?year=" + y + (k === "941" ? "&quarter=" + $("#prRepQ").value : ""))); })) return;
    if (t.closest("button, input, select, a")) return;
    go("[data-prrun]", b => openRun(b.dataset.prrun));
  }
  function init() {
    if (!$("#prRuns")) return;
    $$("[data-acct-sub]").forEach(b => b.addEventListener("click", () => { if (b.dataset.acctSub === "payroll") setTimeout(() => render().catch(fail), 0); }));
    window.addEventListener("co:tab", ev => { if (ev.detail === "accounting") setTimeout(() => render().catch(fail), 0); });
    window.addEventListener("co:signed-in", () => { R.run = null; });
    $("[data-acct-pane='payroll']").addEventListener("click", onClick);
    $("#prNewBtn").addEventListener("click", showNew);
    $("#prNewCancel").addEventListener("click", () => ($("#prNewForm").hidden = true));
    $("#prNewForm").addEventListener("submit", ev => newRun(ev).catch(fail));
    $("#prRecalc").addEventListener("click", () => api("/v1/payroll/runs/" + R.run.id + "/recalc", { method: "POST" }).then(d => { R.run = d; drawRun(); toast(L("Recalculated")); }).catch(fail));
    $("#prImport").addEventListener("change", async ev => {
      const f = ev.target.files[0]; if (!f) return; const text = await f.text(); ev.target.value = "";
      try { const d = await api("/v1/payroll/runs/" + R.run.id + "/import", { method: "POST", headers: JSONH, body: JSON.stringify({ csv: text }) }); R.run = d; drawRun();
        toast(d.imported + " " + L("paychecks updated") + (d.problems.length ? " - " + d.problems.join("; ") : ""), !!d.problems.length); } catch (err) { fail(err); }
    });
    $("#prFinal").addEventListener("click", () => { if (!confirm(L("Finish this payroll? It posts to the general ledger and makes the paychecks."))) return;
      api("/v1/payroll/runs/" + R.run.id + "/finalize", { method: "POST" }).then(d => { R.run = d; toast(L("Payroll finished and posted")); return render(); }).catch(fail); });
    $("#prPrint").addEventListener("click", () => openPdf(api("/v1/payroll/runs/" + R.run.id + "/print", { method: "POST", headers: JSONH, body: JSON.stringify({ start_number: $("#prStart").value ? +$("#prStart").value : null }) }))
      .then(() => openRun(R.run.id)).catch(fail));
    $("#prDdCsv").addEventListener("click", () => download("/v1/payroll/runs/" + R.run.id + "/dd.csv", "direct-deposit-" + R.run.id + ".csv").catch(fail));
    $("#prDdAch").addEventListener("click", () => download("/v1/payroll/runs/" + R.run.id + "/dd.ach", "direct-deposit-" + R.run.id + ".ach").catch(fail));
    $("#prDelete").addEventListener("click", () => { if (!confirm(L("Delete this draft payroll?"))) return; api("/v1/payroll/runs/" + R.run.id, { method: "DELETE" }).then(() => { R.run = null; return render(); }).catch(fail); });
    $("#prPcForm").addEventListener("submit", savePc); $("#prPcCancel").addEventListener("click", () => $("#prPcDlg").close());
    $("#prEmpForm").addEventListener("submit", saveEmp); $("#prEmpCancel").addEventListener("click", () => $("#prEmpDlg").close());
    $("#prSetupBtn").addEventListener("click", openSetup); $("#prSetForm").addEventListener("submit", saveSetup); $("#prSetCancel").addEventListener("click", () => $("#prSetDlg").close());
    $("#prAddTable").addEventListener("click", () => openTable(null)); $("#prTabForm").addEventListener("submit", saveTable); $("#prTabCancel").addEventListener("click", () => $("#prTabDlg").close());
    $("#prRepCsv").addEventListener("click", () => R.rep && download("/v1/payroll/reports/" + R.rep.kind + "?" + R.rep.qs + "&format=csv", "payroll-" + R.rep.kind + ".csv").catch(fail));
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
  window.Payroll = { render: () => render().catch(fail) };
})();
