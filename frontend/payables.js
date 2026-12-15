/* Contractor Ops v8.13.0 (Phase 29): Sage 100 Contractor-style cash screens inside the Accounting tab -
   4-3 Vendor Payments (pay approved bills, receipts, sub pay apps and retainage, partial amounts allowed), 1-1 Checks,
   check printing per cash account (top-check stock PDF), the check register with void / reprint, 1-5 Bank Reconciliation
   and vendors + the year-end 1099-NEC report (data and printout only). Uses globals from app.js ($, $$, esc, api, S, can,
   toast, fail, usd, today). Plain English UI text; i18n.js translates it when Spanish is on (phrases in i18n_dict.js). */
"use strict";
(function () {
  const JSONH = { "Content-Type": "application/json" };
  const P = { cash: [], items: [], sel: {}, rec: null, recSel: new Set(), vendors: [], lines: [], coa: null, jobs: null, t99: null };
  const L = s => s;                                  // marks UI text (the Spanish dictionary test reads these)
  const money = v => usd(Number(v || 0));
  const kpi = (label, value, cls) => "<div class='acct-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>";
  const span = t => "<span>" + esc(t) + "</span>";
  const paneOn = name => { const b = $("[data-acct-sub='" + name + "']"); return document.body.dataset.tab === "accounting" && b && b.classList.contains("active"); };
  const STATUS = { open: L("Not printed"), printed: L("Printed"), issued: L("Issued"), void: L("Void"), draft: L("Draft"), final: L("Finished") };
  const METHOD = { check: L("Check"), eft: L("EFT"), manual: L("Hand-written") };
  const tag = s => "<span class='tag " + ({ open: "submitted", printed: "approved", issued: "approved", void: "rejected", final: "approved", draft: "submitted" }[s] || "") + "'>" + esc(STATUS[s] || s) + "</span>";

  async function openPdf(promise) {
    const w = window.open("", "_blank");
    try {
      const res = await promise;
      const url = URL.createObjectURL(await res.blob());
      if (w) w.location = url; else window.location = url;
    } catch (err) { if (w) w.close(); throw err; }
  }
  async function download(path, name) {
    const res = await api(path), blob = await res.blob();
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.click(); a.remove();
  }
  async function loadCash(force) {
    if (!P.cash.length || force) P.cash = await api("/v1/cash/accounts");
    return P.cash;
  }
  function cashOptions(sel, withAll) {
    return (withAll ? "<option value=''>" + esc(L("All cash accounts")) + "</option>" : "") + P.cash.map(a =>
      "<option value='" + a.account + "'" + (String(a.account) === String(sel) ? " selected" : "") + ">" + a.account + " " + esc(a.name) + "</option>").join("");
  }
  function fillCash(q, withAll) { const s = $(q); const v = s.value || (withAll ? "" : "1000"); s.innerHTML = cashOptions(v, withAll); if (!withAll && !s.value && P.cash[0]) s.value = P.cash[0].account; }

  /* ---------------- 4-3 Vendor Payments ---------------- */
  async function renderPay() {
    await loadCash(true);
    fillCash("#payAcct");
    if (!$("#payDate").value) $("#payDate").value = today();
    P.items = await api("/v1/payables/open?include_retainage=" + ($("#payRet").checked ? "true" : "false"));
    drawPay();
    renderPrint().catch(fail);
  }
  const ikey = it => it.item_type + ":" + it.item_id;
  function drawPay() {
    const q = ($("#paySearch").value || "").toLowerCase();
    const rows = P.items.filter(it => !q || (it.payee + " " + it.job).toLowerCase().includes(q));
    let html = "<thead><tr><th><input type='checkbox' id='payAll' aria-label='" + esc(L("Select all")) + "'></th><th>" + esc(L("Item")) +
      "</th><th>" + esc(L("Job")) + "</th><th>" + esc(L("Date")) + "</th><th class='num'>" + esc(L("Open")) + "</th><th class='num'>" + esc(L("Pay")) + "</th></tr></thead><tbody>";
    let payee = "";
    for (const it of rows) {
      if (it.payee !== payee) { payee = it.payee; html += "<tr class='gl-grp'><td colspan='6'>" + esc(payee) + "</td></tr>"; }
      const k = ikey(it), on = k in P.sel;
      html += "<tr class='pay-row" + (on ? " pay-on" : "") + "'><td data-label='" + esc(L("Pay")) + "'><input type='checkbox' data-pay-sel='" + k + "'" + (on ? " checked" : "") + " aria-label='" + esc(L("Pay")) + "'></td>" +
        "<td>" + esc(it.reference) + (it.description ? "<small class='fine'>" + esc(it.description) + "</small>" : "") + "</td>" +
        "<td>" + esc(it.job_number || "") + (it.csi_code ? " &middot; " + esc(it.csi_code) : "") + "</td><td>" + esc(it.date || "") + "</td>" +
        "<td class='num'>" + money(it.open) + (it.paid ? "<small class='fine'>" + esc(L("Paid so far")) + " " + money(it.paid) + "</small>" : "") + "</td>" +
        "<td class='num'><input type='number' step='0.01' min='0.01' class='pay-amt' data-pay-amt='" + k + "' value='" + (on ? P.sel[k] : it.open) + "'" + (on ? "" : " disabled") + " aria-label='" + esc(L("Amount to pay")) + "'></td></tr>";
    }
    if (!rows.length) html += "<tr><td colspan='6' class='fine'>" + esc(L("Nothing is waiting to be paid.")) + "</td></tr>";
    $("#payTable").innerHTML = html + "</tbody>";
    payTotals();
  }
  function payTotals() {
    const keys = Object.keys(P.sel);
    const total = keys.reduce((s, k) => s + Number(P.sel[k] || 0), 0);
    const payees = new Set(keys.map(k => (P.items.find(i => ikey(i) === k) || {}).payee));
    const owed = P.items.reduce((s, i) => s + i.open, 0);
    $("#payKpis").innerHTML = kpi(L("Owed (shown)"), money(owed)) + kpi(L("Selected"), keys.length + "") + kpi(L("Payments"), payees.size + "") + kpi(L("Total to pay"), money(total));
    $("#payNumWrap").hidden = $("#payMethod").value !== "manual";
  }
  async function createPayments() {
    const items = Object.keys(P.sel).map(k => { const [t, i] = k.split(":"); return { item_type: t, item_id: +i, amount: Number(P.sel[k]) }; });
    if (!items.length) { toast(L("Select the bills / pay apps to pay"), true); return; }
    const method = $("#payMethod").value;
    const body = { items: items, cash_account: +$("#payAcct").value, method: method, check_date: $("#payDate").value || today() };
    if (method === "manual") body.check_number = +$("#payNum").value;
    const d = await api("/v1/payables/pay", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
    P.sel = {};
    toast(d.count + " " + L("payments created") + " - " + money(d.total));
    await renderPay();
  }
  async function renderPrint() {
    const d = await api("/v1/checks?status=open");
    let html = "<thead><tr><th><input type='checkbox' id='prtAll' checked aria-label='" + esc(L("Select all")) + "'></th><th>" + esc(L("Cash account")) + "</th><th>" + esc(L("Payee")) +
      "</th><th>" + esc(L("Date")) + "</th><th class='num'>" + esc(L("Amount")) + "</th><th></th></tr></thead><tbody>";
    for (const c of d.rows) {
      html += "<tr><td><input type='checkbox' data-prt='" + c.id + "' checked aria-label='" + esc(L("Print")) + "'></td><td>" + c.cash_account + "</td><td>" + esc(c.payee) +
        (c.memo ? "<small class='fine'>" + esc(c.memo) + "</small>" : "") + "</td><td>" + esc(c.check_date) + "</td><td class='num'>" + money(c.amount) + "</td>" +
        "<td class='acts'>" + (can("checks.print") ? "<button type='button' class='ghost sm' data-chk-del='" + c.id + "'>" + esc(L("Delete")) + "</button>" : "") + "</td></tr>";
    }
    if (!d.rows.length) html += "<tr><td colspan='6' class='fine'>" + esc(L("No checks waiting to print.")) + "</td></tr>";
    $("#prtTable").innerHTML = html + "</tbody>";
  }
  async function printChecks() {
    const ids = $$("[data-prt]:checked").map(c => +c.dataset.prt);
    if (!ids.length) { toast(L("Pick the checks to print"), true); return; }
    const start = $("#prtStart").value;
    await openPdf(api("/v1/checks/print", { method: "POST", headers: JSONH, body: JSON.stringify({ ids: ids, start_number: start ? +start : null }) }));
    $("#prtStart").value = "";
    toast(L("Checks printed and posted"));
    await renderPay();
  }

  /* ---------------- 1-1 Checks (general ledger check) ---------------- */
  async function openCheck() {
    await loadCash();
    if (!P.coa) P.coa = await api("/v1/gl/accounts");
    if (!P.jobs) P.jobs = (S.jobs && S.jobs.length) ? S.jobs : await api("/v1/jobs");
    if (!P.vendors.length && can("ap.view", "checks.view")) P.vendors = await api("/v1/vendors");
    const f = $("#payCheckForm"); f.reset();
    f.elements.cash_account.innerHTML = cashOptions($("#payAcct").value || 1000);
    f.elements.check_date.value = today();
    $("#payVendorList").innerHTML = P.vendors.map(v => "<option value='" + esc(v.name) + "'>").join("");
    P.lines = [{}, {}];
    drawLines();
    $("#payCheckDlg").showModal();
  }
  function acctOpts(sel) {
    return "<option value=''>" + esc(L("Account")) + "</option>" + P.coa.accounts.filter(a => a.active && !a.dedicated && a.account_type !== "cash").map(a =>
      "<option value='" + a.number + "'" + (String(a.number) === String(sel) ? " selected" : "") + ">" + a.number + " " + esc(a.short_name) + "</option>").join("");
  }
  function jobOpts(sel) {
    return "<option value=''>" + esc(L("No job")) + "</option>" + P.jobs.map(j => "<option value='" + j.id + "'" + (String(j.id) === String(sel) ? " selected" : "") + ">" + esc(j.job_number + " " + j.name) + "</option>").join("");
  }
  function readLines() {
    P.lines = $$("#payLines tbody tr").map(tr => ({ account: $("[data-l=account]", tr).value, amount: $("[data-l=amount]", tr).value,
      job_id: $("[data-l=job]", tr).value, csi_code: $("[data-l=csi]", tr).value, memo: $("[data-l=memo]", tr).value }));
  }
  function drawLines() {
    let html = "<thead><tr><th>" + esc(L("Account")) + "</th><th>" + esc(L("Job")) + "</th><th>" + esc(L("CSI")) + "</th><th>" + esc(L("Memo")) + "</th><th class='num'>" + esc(L("Amount")) + "</th><th></th></tr></thead><tbody>";
    P.lines.forEach((l, i) => {
      html += "<tr><td><select data-l='account' aria-label='" + esc(L("Account")) + "'>" + acctOpts(l.account) + "</select></td><td><select data-l='job' aria-label='" + esc(L("Job")) + "'>" + jobOpts(l.job_id) + "</select></td>" +
        "<td><input data-l='csi' maxlength='2' size='3' value='" + esc(l.csi_code || "") + "' aria-label='CSI'></td><td><input data-l='memo' maxlength='300' value='" + esc(l.memo || "") + "' aria-label='" + esc(L("Memo")) + "'></td>" +
        "<td class='num'><input data-l='amount' type='number' step='0.01' value='" + esc(l.amount || "") + "' aria-label='" + esc(L("Amount")) + "'></td>" +
        "<td><button type='button' class='ghost sm' data-rmline='" + i + "' aria-label='" + esc(L("Remove line")) + "'>&times;</button></td></tr>";
    });
    $("#payLines").innerHTML = html + "</tbody>";
    lineTotal();
  }
  function lineTotal() { readLines(); $("#payLineTotal").textContent = L("Check total") + ": " + money(P.lines.reduce((s, l) => s + Number(l.amount || 0), 0)); }
  async function saveCheck(e) {
    e.preventDefault();
    readLines();
    const el = $("#payCheckForm").elements;
    const body = { payee: el.payee.value.trim(), cash_account: +el.cash_account.value, method: el.method.value, check_date: el.check_date.value,
      memo: el.memo.value, gl_lines: P.lines.filter(l => l.account && Number(l.amount)) };
    if (body.method === "manual") body.check_number = +el.check_number.value;
    try {
      await api("/v1/checks", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
      $("#payCheckDlg").close(); toast(body.method === "check" ? L("Check saved - print it from Checks to Print") : L("Payment recorded and posted"));
      if (paneOn("cash-pay")) renderPay().catch(fail); else renderReg().catch(fail);
    } catch (err) { fail(err); }
  }

  /* ---------------- Check setup ---------------- */
  async function openSetup() {
    await loadCash(true);
    const f = $("#paySetupForm");
    f.elements.account.innerHTML = cashOptions($("#payAcct").value || 1000);
    fillSetup();
    $("#paySetupDlg").showModal();
  }
  function fillSetup() {
    const f = $("#paySetupForm"), a = P.cash.find(x => String(x.account) === f.elements.account.value) || P.cash[0];
    if (!a) return;
    ["bank_name", "next_check_number", "company_name", "company_address", "stub_style", "offset_x_in", "offset_y_in"].forEach(k => (f.elements[k].value = a[k] ?? ""));
    f.elements.print_check_number.checked = !!a.print_check_number;
  }
  async function saveSetup(e) {
    e.preventDefault();
    const el = $("#paySetupForm").elements;
    const body = { bank_name: el.bank_name.value, next_check_number: +el.next_check_number.value, company_name: el.company_name.value,
      company_address: el.company_address.value, stub_style: el.stub_style.value, offset_x_in: +el.offset_x_in.value || 0,
      offset_y_in: +el.offset_y_in.value || 0, print_check_number: el.print_check_number.checked };
    try {
      await api("/v1/cash/accounts/" + el.account.value, { method: "PATCH", headers: JSONH, body: JSON.stringify(body) });
      $("#paySetupDlg").close(); toast(L("Check setup saved")); await loadCash(true);
    } catch (err) { fail(err); }
  }

  /* ---------------- Check register ---------------- */
  async function renderReg() {
    if (!P.regInit) { P.regInit = true; $("#regStart").value = ""; $("#regEnd").value = ""; }   // app.js pre-fills empty dates with today
    await loadCash();
    fillCash("#regAcct", true);
    const qs = new URLSearchParams();
    if ($("#regAcct").value) qs.set("cash_account", $("#regAcct").value);
    if ($("#regStart").value) qs.set("start", $("#regStart").value);
    if ($("#regEnd").value) qs.set("end", $("#regEnd").value);
    if ($("#regStatus").value) qs.set("status", $("#regStatus").value);
    if ($("#regSearch").value.trim()) qs.set("payee", $("#regSearch").value.trim());
    const d = await api("/v1/checks?" + qs.toString());
    $("#regKpis").innerHTML = kpi(L("Payments"), d.count + "") + kpi(L("Total (not void)"), money(d.total)) + kpi(L("Not printed"), d.unprinted + "", d.unprinted ? "acct-neg" : "");
    let html = "<thead><tr><th>" + esc(L("Date")) + "</th><th>" + esc(L("Check #")) + "</th><th>" + esc(L("Payee")) + "</th><th>" + esc(L("Cash account")) +
      "</th><th class='num'>" + esc(L("Amount")) + "</th><th>" + esc(L("Status")) + "</th><th></th></tr></thead><tbody>";
    for (const c of d.rows) {
      const acts = [];
      if (c.status !== "open") acts.push("<button type='button' class='ghost sm' data-chk-copy='" + c.id + "'>" + esc(L("Copy")) + "</button>");
      if (c.status === "printed" && can("checks.print")) {
        acts.push("<button type='button' class='ghost sm' data-chk-re='" + c.id + "'>" + esc(L("Reprint")) + "</button>");
        if (!c.cleared) acts.push("<button type='button' class='ghost sm' data-chk-renum='" + c.id + "'>" + esc(L("Reprint, new #")) + "</button>");
      }
      if ((c.status === "printed" || c.status === "issued") && !c.cleared && c.kind !== "payroll" && can("checks.void")) acts.push("<button type='button' class='ghost sm' data-chk-void='" + c.id + "'>" + esc(L("Void")) + "</button>");
      html += "<tr" + (c.status === "void" ? " class='gl-off'" : "") + "><td>" + esc(c.check_date) + "</td><td class='gl-num'><b>" + (c.check_number || "") + "</b> " + span(METHOD[c.method] || c.method) +
        "</td><td>" + esc(c.payee) + (c.memo ? "<small class='fine'>" + esc(c.memo) + "</small>" : "") + (c.void_reason ? "<small class='fine'>" + esc(L("Void")) + ": " + esc(c.void_reason) + "</small>" : "") +
        "</td><td>" + c.cash_account + "</td><td class='num'>" + money(c.amount) + "</td><td>" + tag(c.status) + (c.cleared ? " <span class='tag approved'>" + esc(L("Cleared")) + "</span>" : "") +
        "</td><td class='acts'>" + acts.join(" ") + "</td></tr>";
    }
    if (!d.rows.length) html += "<tr><td colspan='7' class='fine'>" + esc(L("No checks yet.")) + "</td></tr>";
    $("#regTable").innerHTML = html + "</tbody>";
  }
  async function voidCheck(id) {
    const vd = prompt(L("Void date (YYYY-MM-DD)"), today()); if (vd === null) return;
    const reason = prompt(L("Reason for voiding"), "") ; if (reason === null) return;
    await api("/v1/checks/" + id + "/void", { method: "POST", headers: JSONH, body: JSON.stringify({ void_date: vd, reason: reason }) });
    toast(L("Check voided - a reversing entry was posted"));
    await renderReg();
  }

  /* ---------------- 1-5 Bank Reconciliation ---------------- */
  async function renderRec(keepInputs) {
    await loadCash();
    fillCash("#recAcct");
    const acct = $("#recAcct").value || 1000;
    const qs = "cash_account=" + acct + (keepInputs && $("#recDate").value ? "&statement_date=" + $("#recDate").value : "");
    const d = await api("/v1/bankrec?" + qs);
    P.rec = d;
    P.recSel = new Set(d.lines.filter(l => l.cleared).map(l => l.line_id));
    $("#recDate").value = d.statement_date;
    if (!keepInputs || d.id) $("#recBal").value = d.id ? d.statement_balance : ($("#recBal").value || "");
    $("#recBeg").value = d.beginning_balance; $("#recBeg").disabled = d.beginning_locked;
    drawRec();
    if (P.imp && (P.imp.cash_account !== +acct || P.imp.statement_date !== d.statement_date)) P.imp = null;
    drawImport();
    renderHist().catch(fail);
  }
  function recCalc() {
    const d = P.rec, sel = d.lines.filter(l => P.recSel.has(l.line_id));
    const dep = sel.reduce((s, l) => s + l.deposit, 0), pay = sel.reduce((s, l) => s + l.payment, 0);
    const beg = Number($("#recBeg").value || 0), bal = Number($("#recBal").value || 0);
    const cleared = Math.round((beg + dep - pay) * 100) / 100, diff = Math.round((bal - cleared) * 100) / 100;
    const outChk = d.lines.filter(l => !P.recSel.has(l.line_id)).reduce((s, l) => s + l.payment, 0);
    const outDep = d.lines.filter(l => !P.recSel.has(l.line_id)).reduce((s, l) => s + l.deposit, 0);
    $("#recKpis").innerHTML = kpi(L("Beginning balance"), money(beg)) + kpi(L("Cleared deposits"), money(dep)) + kpi(L("Cleared payments"), money(pay)) +
      kpi(L("Cleared balance"), money(cleared)) + kpi(L("Difference"), money(diff), Math.abs(diff) > 0.004 ? "acct-neg" : "acct-ok") +
      kpi(L("Outstanding checks"), money(outChk)) + kpi(L("Deposits in transit"), money(outDep)) + kpi(L("Book balance"), money(d.book_balance));
    $("#recFinal").disabled = Math.abs(diff) > 0.004 || !$("#recBal").value;
  }
  function drawRec() {
    const d = P.rec;
    let html = "<thead><tr><th>" + esc(L("Cleared")) + "</th><th>" + esc(L("Date")) + "</th><th>" + esc(L("Check #")) + "</th><th>" + esc(L("Description")) +
      "</th><th class='num'>" + esc(L("Deposit")) + "</th><th class='num'>" + esc(L("Payment")) + "</th></tr></thead><tbody>";
    for (const l of d.lines) {
      const on = P.recSel.has(l.line_id);
      html += "<tr class='rec-row" + (on ? " pay-on" : "") + "'><td><input type='checkbox' data-rec='" + l.line_id + "'" + (on ? " checked" : "") + " aria-label='" + esc(L("Cleared")) + "'></td><td>" + esc(l.date) +
        "</td><td class='gl-num'>" + (l.check_number || "") + " <small>" + esc(l.source) + "</small></td><td>" + esc(l.description) + "</td><td class='num'>" + (l.deposit ? money(l.deposit) : "") +
        "</td><td class='num'>" + (l.payment ? money(l.payment) : "") + "</td></tr>";
    }
    if (!d.lines.length) html += "<tr><td colspan='6' class='fine'>" + esc(L("No uncleared transactions through this date.")) + "</td></tr>";
    $("#recTable").innerHTML = html + "</tbody>";
    recCalc();
  }
  async function saveRec(finalize) {
    const body = { cash_account: +$("#recAcct").value, statement_date: $("#recDate").value, statement_balance: Number($("#recBal").value || 0),
      cleared_line_ids: Array.from(P.recSel), finalize: !!finalize, id: P.rec.id };
    if (!$("#recBeg").disabled) body.beginning_balance = Number($("#recBeg").value || 0);
    const d = await api("/v1/bankrec", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
    toast(finalize ? L("Reconciliation finished") : L("Reconciliation saved"));
    if (finalize) { $("#recBal").value = ""; await renderRec(false); if (d.id) openPdf(api("/v1/bankrec/" + d.id + "/report.pdf")).catch(fail); }
    else { P.rec = d; drawRec(); renderHist().catch(fail); }
  }
  /* v8.27.0: bank statement import - read the file, match it on the server (read only), tick the matches here */
  async function importStatement(file) {
    if (!P.rec) return;
    if (!$("#recDate").value) { toast(L("Pick the statement date first"), true); return; }
    if (file.size > 2000000) { toast(L("The file is too large (2 MB max). Download a shorter date range from your bank."), true); return; }
    const text = await file.text();
    const d = await api("/v1/bankrec/import", { method: "POST", headers: JSONH, body: JSON.stringify({ cash_account: +$("#recAcct").value,
      statement_date: $("#recDate").value, text, filename: file.name, rec_id: P.rec.id || null }) });
    P.imp = d;
    drawImport();
  }
  function drawImport() {
    const d = P.imp, box = $("#recImport");
    if (!d) { box.hidden = true; box.innerHTML = ""; return; }
    const known = new Set(P.rec.lines.map(l => l.line_id));
    const sure = d.sure_line_ids.filter(i => known.has(i)), check = d.check_line_ids.filter(i => known.has(i));
    let h = "<div class='rec-imp-head'><b>" + esc(L("Bank statement")) + "</b> <span class='fine'>" + esc(d.format.toUpperCase()) + "</span>" +
      "<button type='button' class='ghost sm' id='recImpClose'>" + esc(L("Close")) + "</button></div>";
    h += "<div class='acct-kpis'>" + kpi(L("Bank lines"), String(d.bank_lines)) + kpi(L("Matched"), String(d.matched_sure), "acct-ok") +
      kpi(L("Check these"), String(d.matched_check), d.matched_check ? "acct-warn" : "") +
      kpi(L("Not in the books"), String(d.unmatched_bank), d.unmatched_bank ? "acct-neg" : "acct-ok") +
      kpi(L("Bank deposits"), money(d.bank_deposits)) + kpi(L("Bank payments"), money(d.bank_payments)) +
      (d.ending_balance != null ? kpi(L("Bank ending balance"), money(d.ending_balance)) : "") + "</div>";
    h += "<div class='rec-imp-acts'>";
    if (sure.length) h += "<button type='button' class='primary sm' id='recImpSure'>" + "<span>" + esc(L("Tick the matched items")) + "</span> (" + sure.length + ")</button> ";
    if (check.length) h += "<button type='button' class='ghost sm' id='recImpAll'>" + "<span>" + esc(L("Tick matched + check these")) + "</span> (" + (sure.length + check.length) + ")</button> ";
    if (d.ending_balance != null) h += "<button type='button' class='ghost sm' id='recImpBal'>" + esc(L("Use the bank ending balance")) + "</button>";
    h += "</div>";
    if (d.after_statement_date) h += "<p class='fine'><span>" + esc(L("Lines dated after the statement date were left out:")) + "</span> " + d.after_statement_date + "</p>";
    const badge = r => !r.match ? "<span class='tag rejected'>" + esc(L("Not in the books")) + "</span>" :
      r.match.sure ? "<span class='tag approved'>" + esc(L("Matched")) + "</span>" : "<span class='tag submitted'>" + esc(L("Check it")) + "</span>";
    const why = m => m.how === "check" ? L("same check number and amount") : m.how === "check_amount_differs" ? L("same check number, different amount") :
      (m.days_apart === 0 ? "<span>" + esc(L("same amount, same day")) + "</span>" : "<span>" + esc(L("same amount")) + "</span>, " + m.days_apart + " <span>" + esc(L("days apart")) + "</span>");
    h += "<div class='tablewrap'><table class='costing gl-table rec-imp-table'><thead><tr><th>" + esc(L("Bank date")) + "</th><th>" + esc(L("Bank description")) +
      "</th><th class='num'>" + esc(L("Amount")) + "</th><th>" + esc(L("Match in the books")) + "</th></tr></thead><tbody>";
    for (const r of d.rows) {
      const m = r.match;
      h += "<tr><td>" + esc(r.date) + "</td><td>" + esc(r.description) + (r.check_number ? " <small class='gl-num'>#" + esc(r.check_number) + "</small>" : "") +
        "</td><td class='num" + (r.amount < 0 ? " acct-neg" : "") + "'>" + money(r.amount) + "</td><td>" + badge(r) +
        (m ? " <small><span translate='no'>" + esc(m.book_date || "") + (m.book_check_number ? " #" + esc(m.book_check_number) : "") + " " + esc(m.book_description || "") + "</span>" +
          " &middot; " + why(m) + "</small>" : " <small>" + esc(L("Enter it in the books (bank fee, interest, deposit not entered yet)")) + "</small>" +
          (r._entered ? " <span class='tag approved'>" + esc(L("Entered and ticked")) + "</span>" : can("bankrec.manage") && can("gl.journal") ?
            " <span class='bi-enter' data-bi-row='" + d.rows.indexOf(r) + "'><button type='button' class='ghost sm' data-bi-open='" + d.rows.indexOf(r) + "'>" + esc(L("Enter it")) + "</button></span>" : "")) + "</td></tr>";
    }
    if (!d.rows.length) h += "<tr><td colspan='4' class='fine'>" + esc(L("No bank lines on or before the statement date.")) + "</td></tr>";
    h += "</tbody></table></div>";
    if (d.unmatched_book.length) h += "<p class='fine'><span>" + esc(L("Book items not on this statement (they stay outstanding):")) + "</span> " + d.unmatched_book.length + "</p>";
    h += "<p class='fine'>" + esc(L("Nothing is saved yet. Tick the matches, check the difference, then Save or Finish as usual.")) + "</p>";
    box.innerHTML = h; box.hidden = false;
    const tick = ids => { ids.forEach(i => P.recSel.add(i)); drawRec(); toast(L("Ticked") + " " + ids.length); };
    const b1 = $("#recImpSure"), b2 = $("#recImpAll"), b3 = $("#recImpBal");
    if (b1) b1.onclick = () => tick(sure);
    if (b2) b2.onclick = () => tick(sure.concat(check));
    if (b3) b3.onclick = () => { $("#recBal").value = d.ending_balance.toFixed(2); recCalc(); };
    $("#recImpClose").onclick = () => { P.imp = null; drawImport(); };
    box.querySelectorAll("[data-bi-open]").forEach(btn => { btn.onclick = () => openBankItem(+btn.dataset.biOpen).catch(fail); });
  }
  /* v8.28.0: one-tap journal entry for a 'Not in the books' line (bank fee -> 8900, interest -> 9100), then tick it */
  async function openBankItem(i) {
    const r = P.imp.rows[i], cell = $("#recImport [data-bi-row='" + i + "']");
    if (!P.biAccts) P.biAccts = await api("/v1/bankrec/item-accounts");
    const A = P.biAccts, def = r.amount < 0 ? A.fee_default : A.interest_default;
    cell.innerHTML = "<select data-bi-acct aria-label='" + esc(L("GL account")) + "'>" + A.accounts.map(a => "<option value='" + a.number + "'" + (a.number === def ? " selected" : "") + ">" +
      a.number + " " + esc(a.name) + "</option>").join("") + "</select> <button type='button' class='primary sm' data-bi-go>" + esc(L("Enter and tick")) + "</button>";
    cell.querySelector("[data-bi-go]").onclick = async () => {
      const acct = +cell.querySelector("[data-bi-acct]").value;
      if (!confirm(L("Make a journal entry for this bank line and tick it cleared?") + "\n" + r.date + "  " + money(Math.abs(r.amount)) + "  " + r.description)) return;
      try {
        const out = await api("/v1/bankrec/bank-item", { method: "POST", headers: JSONH, body: JSON.stringify({ cash_account: +$("#recAcct").value,
          amount: String(r.amount), entry_date: r.date, description: r.description, gl_account: acct }) });
        const keep = new Set(P.recSel);
        const d = await api("/v1/bankrec?cash_account=" + $("#recAcct").value + "&statement_date=" + $("#recDate").value + (P.rec.id ? "&rec_id=" + P.rec.id : ""));
        P.rec = d; P.recSel = keep; if (out.cash_line_id) P.recSel.add(out.cash_line_id);
        r._entered = true; drawRec(); drawImport();
        toast(L("Journal entry") + " " + (out.entry_number || "") + " - " + L("ticked cleared"));
      } catch (e) { fail(e); }
    };
  }
  async function renderHist() {
    const h = await api("/v1/bankrec/history?cash_account=" + ($("#recAcct").value || 1000));
    let html = "<thead><tr><th>" + esc(L("Statement date")) + "</th><th class='num'>" + esc(L("Statement balance")) + "</th><th>" + esc(L("Status")) + "</th><th></th></tr></thead><tbody>";
    const latestFinal = h.find(r => r.status === "final");
    for (const r of h) {
      const acts = ["<button type='button' class='ghost sm' data-rec-pdf='" + r.id + "'>" + esc(L("Report")) + "</button>"];
      if (can("bankrec.manage") && latestFinal && r.id === latestFinal.id) acts.push("<button type='button' class='ghost sm' data-rec-reopen='" + r.id + "'>" + esc(L("Reopen")) + "</button>");
      if (can("bankrec.manage") && r.status === "draft") acts.push("<button type='button' class='ghost sm' data-rec-del='" + r.id + "'>" + esc(L("Delete")) + "</button>");
      html += "<tr><td>" + esc(r.statement_date) + "</td><td class='num'>" + money(r.statement_balance) + "</td><td>" + tag(r.status) + "</td><td class='acts'>" + acts.join(" ") + "</td></tr>";
    }
    if (!h.length) html += "<tr><td colspan='4' class='fine'>" + esc(L("No reconciliations yet.")) + "</td></tr>";
    $("#recHist").innerHTML = html + "</tbody>";
  }

  /* ---------------- Vendors + 1099 ---------------- */
  async function render1099() {
    if (!$("#t99Year").value) $("#t99Year").value = new Date().getFullYear() - (new Date().getMonth() < 1 ? 1 : 0);
    const y = +$("#t99Year").value;
    const tasks = [api("/v1/vendors").then(v => { P.vendors = v; drawVendors(); })];
    if (can("checks.view")) tasks.push(api("/v1/reports/1099?year=" + y).then(draw1099));
    await Promise.all(tasks);
  }
  function draw1099(d) {
    P.t99 = d;
    $("#t99Kpis").innerHTML = kpi(L("Threshold"), money(d.threshold)) + kpi(L("1099s to file"), d.reportable_count + "") + kpi(L("Total reportable"), money(d.reportable_total));
    let html = "<thead><tr><th>" + esc(L("Vendor")) + "</th><th>" + esc(L("Federal Id#")) + "</th><th class='num'>" + esc(L("Checks / EFTs")) + "</th><th class='num'>" + esc(L("Marked paid")) +
      "</th><th class='num'>" + esc(L("Startup / adjustments")) + "</th><th class='num'>" + esc(L("Total")) + "</th><th>" + esc(L("1099-NEC")) + "</th><th></th></tr></thead><tbody>";
    for (const r of d.rows) {
      html += "<tr><td>" + esc(r.name) + (r.warnings.length ? "<small class='fine acct-neg'>" + r.warnings.map(w => esc(L(w))).join(", ") + "</small>" : "") + "</td><td>" + esc(r.tin || "") +
        "</td><td class='num'>" + money(r.checks) + "</td><td class='num'>" + money(r.other_payments) + "</td><td class='num'>" + money(r.adjustments) + "</td><td class='num'><b>" + money(r.total) + "</b></td><td>" +
        (r.reportable ? "<span class='tag approved'>" + esc(L("File")) + "</span>" : r.is_1099 ? span(L("Under threshold")) : span(L("Not a 1099 vendor"))) + "</td><td class='acts'>" +
        (can("ap.enter") ? "<button type='button' class='ghost sm' data-t99-adj='" + r.vendor_id + "'>" + esc(L("Adjust")) + "</button>" : "") + "</td></tr>";
    }
    if (!d.rows.length) html += "<tr><td colspan='8' class='fine'>" + esc(L("No vendor payments this year. Add vendors and mark them as 1099 vendors.")) + "</td></tr>";
    $("#t99Table").innerHTML = html + "</tbody>";
    $("#t99Note").textContent = L("Data and printout only - no e-filing. Credit card payments are excluded (the card company reports them on 1099-K). Payments made in QuickBooks before switching belong in startup / adjustment amounts.");
  }
  function drawVendors() {
    const q = ($("#venSearch").value || "").toLowerCase();
    let html = "<thead><tr><th>" + esc(L("Vendor")) + "</th><th>" + esc(L("City")) + "</th><th>" + esc(L("Federal Id#")) + "</th><th>" + esc(L("1099")) + "</th><th></th></tr></thead><tbody>";
    for (const v of P.vendors.filter(v => !q || v.name.toLowerCase().includes(q))) {
      html += "<tr" + (v.active ? "" : " class='gl-off'") + "><td>" + esc(v.name) + (v.legal_name ? "<small class='fine'>" + esc(v.legal_name) + "</small>" : "") + "</td><td>" + esc([v.city, v.state].filter(Boolean).join(", ")) +
        "</td><td>" + esc(v.tin || "") + "</td><td>" + (v.is_1099 ? "<span class='tag approved'>" + esc(L("Yes")) + "</span>" : "") + "</td><td class='acts'>" +
        (can("ap.enter") ? "<button type='button' class='ghost sm' data-ven-edit='" + v.id + "'>" + esc(L("Edit")) + "</button>" : "") + "</td></tr>";
    }
    if (!P.vendors.length) html += "<tr><td colspan='5' class='fine'>" + esc(L("No vendors yet. Import the names already used on receipts, bills and subcontracts.")) + "</td></tr>";
    $("#venTable").innerHTML = html + "</tbody>";
  }
  let venId = null;
  function openVendor(id) {
    const f = $("#venForm"); f.reset();
    const v = id ? P.vendors.find(x => x.id === +id) : null;
    venId = v ? v.id : null;
    ["name", "legal_name", "address1", "address2", "city", "state", "zip", "phone", "email", "tin_type", "notes"].forEach(k => (f.elements[k].value = v ? (v[k] || "") : ""));
    f.elements.tin.value = ""; f.elements.tin.placeholder = v && v.tin_on_file ? v.tin + " - " + L("leave blank to keep") : "";
    f.elements.is_1099.checked = v ? v.is_1099 : false; f.elements.active.checked = v ? v.active : true;
    $("#venDlg").showModal();
  }
  async function saveVendor(e) {
    e.preventDefault();
    const el = $("#venForm").elements, body = {};
    ["name", "legal_name", "address1", "address2", "city", "state", "zip", "phone", "email", "tin_type", "notes"].forEach(k => (body[k] = el[k].value.trim()));
    if (el.tin.value.trim()) body.tin = el.tin.value.trim();
    body.is_1099 = el.is_1099.checked; body.active = el.active.checked;
    try {
      if (venId) await api("/v1/vendors/" + venId, { method: "PATCH", headers: JSONH, body: JSON.stringify(body) });
      else await api("/v1/vendors", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
      $("#venDlg").close(); toast(L("Vendor saved")); await render1099();
    } catch (err) { fail(err); }
  }
  async function adjust1099(vid) {
    const amt = prompt(L("Startup / adjustment amount for this tax year (payments made outside this app; negative to reduce)"), ""); if (!amt) return;
    const note = prompt(L("Note"), L("Paid in QuickBooks")) || "";
    await api("/v1/vendors/" + vid + "/1099-adjustments", { method: "POST", headers: JSONH, body: JSON.stringify({ tax_year: +$("#t99Year").value, amount: Number(amt), note: note }) });
    toast(L("Adjustment saved")); await render1099();
  }

  /* ---------------- wiring ---------------- */
  function render() {
    if (document.body.dataset.tab !== "accounting") return;
    const job = paneOn("cash-pay") ? renderPay() : paneOn("cash-reg") ? renderReg() : paneOn("cash-rec") ? renderRec(false) : paneOn("cash-1099") ? render1099() : null;
    if (job) job.catch(fail);
  }
  function onClick(ev) {
    const t = ev.target;
    const go = (sel, fn) => { const b = t.closest(sel); if (b) { Promise.resolve(fn(b)).catch(fail); return true; } return false; };
    if (go("[data-chk-copy]", b => openPdf(api("/v1/checks/" + b.dataset.chkCopy + "/pdf")))) return;
    if (go("[data-chk-re]", b => openPdf(api("/v1/checks/" + b.dataset.chkRe + "/reprint", { method: "POST", headers: JSONH, body: JSON.stringify({ new_number: false }) })))) return;
    if (go("[data-chk-renum]", b => confirm(L("Reprint with the next check number? The old number is recorded as spoiled.")) &&
      openPdf(api("/v1/checks/" + b.dataset.chkRenum + "/reprint", { method: "POST", headers: JSONH, body: JSON.stringify({ new_number: true }) })).then(renderReg))) return;
    if (go("[data-chk-void]", b => voidCheck(b.dataset.chkVoid))) return;
    if (go("[data-chk-del]", b => confirm(L("Delete this unprinted check?")) && api("/v1/checks/" + b.dataset.chkDel, { method: "DELETE" }).then(renderPay))) return;
    if (go("[data-rec-pdf]", b => openPdf(api("/v1/bankrec/" + b.dataset.recPdf + "/report.pdf")))) return;
    if (go("[data-rec-reopen]", b => confirm(L("Reopen this reconciliation?")) && api("/v1/bankrec/" + b.dataset.recReopen + "/reopen", { method: "POST" }).then(() => renderRec(false)))) return;
    if (go("[data-rec-del]", b => confirm(L("Delete this draft reconciliation?")) && api("/v1/bankrec/" + b.dataset.recDel, { method: "DELETE" }).then(() => renderRec(false)))) return;
    if (go("[data-ven-edit]", b => openVendor(b.dataset.venEdit))) return;
    if (go("[data-t99-adj]", b => adjust1099(b.dataset.t99Adj))) return;
  }
  function init() {
    if (!$("#payTable")) return;
    $$("[data-acct-sub]").forEach(b => b.addEventListener("click", () => { if (b.dataset.acctSub.startsWith("cash-")) setTimeout(render, 0); }));
    window.addEventListener("co:tab", ev => { if (ev.detail === "accounting") setTimeout(render, 0); });
    window.addEventListener("co:signed-in", () => { P.cash = []; P.coa = null; P.jobs = null; P.vendors = []; });
    $("#tab-accounting").addEventListener("click", onClick);
    $("#payTable").addEventListener("change", ev => {
      const t = ev.target;
      if (t.id === "payAll") { $$("[data-pay-sel]").forEach(c => { const it = P.items.find(i => ikey(i) === c.dataset.paySel); if (t.checked) P.sel[c.dataset.paySel] = it.open; else delete P.sel[c.dataset.paySel]; }); drawPay(); return; }
      if (t.dataset.paySel) { const it = P.items.find(i => ikey(i) === t.dataset.paySel); if (t.checked) P.sel[t.dataset.paySel] = it.open; else delete P.sel[t.dataset.paySel]; drawPay(); return; }
      if (t.dataset.payAmt) { const it = P.items.find(i => ikey(i) === t.dataset.payAmt); let v = Number(t.value || 0); if (v > it.open) { v = it.open; t.value = v; toast(L("That is more than is still open"), true); } P.sel[t.dataset.payAmt] = v; payTotals(); }
    });
    $("#paySearch").addEventListener("input", drawPay);
    $("#payRet").addEventListener("change", () => renderPay().catch(fail));
    $("#payMethod").addEventListener("change", payTotals);
    $("#payCreate").addEventListener("click", () => createPayments().catch(fail));
    $("#prtGo").addEventListener("click", () => printChecks().catch(fail));
    $("#prtTable").addEventListener("change", ev => { if (ev.target.id === "prtAll") $$("[data-prt]").forEach(c => (c.checked = ev.target.checked)); });
    $("#payWriteCheck").addEventListener("click", () => openCheck().catch(fail));
    $("#payAddLine").addEventListener("click", () => { readLines(); P.lines.push({}); drawLines(); });
    $("#payLines").addEventListener("input", lineTotal);
    $("#payLines").addEventListener("click", ev => { const b = ev.target.closest("[data-rmline]"); if (!b) return; readLines(); if (P.lines.length > 1) { P.lines.splice(+b.dataset.rmline, 1); drawLines(); } });
    $("#payCheckForm").addEventListener("submit", saveCheck);
    $("#payCheckCancel").addEventListener("click", () => $("#payCheckDlg").close());
    $("#paySetupBtn").addEventListener("click", () => openSetup().catch(fail));
    $("#paySetupForm").elements.account.addEventListener("change", fillSetup);
    $("#paySetupForm").addEventListener("submit", saveSetup);
    $("#paySetupCancel").addEventListener("click", () => $("#paySetupDlg").close());
    ["#regAcct", "#regStart", "#regEnd", "#regStatus"].forEach(q => $(q).addEventListener("change", () => renderReg().catch(fail)));
    let qt; $("#regSearch").addEventListener("input", () => { clearTimeout(qt); qt = setTimeout(() => renderReg().catch(fail), 300); });
    $("#recAcct").addEventListener("change", () => { $("#recBal").value = ""; renderRec(false).catch(fail); });
    $("#recDate").addEventListener("change", () => { if (!P.rec || !P.rec.id) renderRec(true).catch(fail); });
    ["#recBal", "#recBeg"].forEach(q => $(q).addEventListener("input", () => P.rec && recCalc()));
    $("#recTable").addEventListener("change", ev => { const id = +ev.target.dataset.rec; if (!id) return; if (ev.target.checked) P.recSel.add(id); else P.recSel.delete(id); ev.target.closest("tr").classList.toggle("pay-on", ev.target.checked); recCalc(); });
    $("#recAllPay").addEventListener("click", () => { P.rec.lines.filter(l => l.payment).forEach(l => P.recSel.add(l.line_id)); drawRec(); });
    $("#recAllDep").addEventListener("click", () => { P.rec.lines.filter(l => l.deposit).forEach(l => P.recSel.add(l.line_id)); drawRec(); });
    $("#recNone").addEventListener("click", () => { P.recSel.clear(); drawRec(); });
    $("#recFile").addEventListener("change", ev => { const f = ev.target.files && ev.target.files[0]; ev.target.value = ""; if (f) importStatement(f).catch(fail); });
    $("#recSave").addEventListener("click", () => saveRec(false).catch(fail));
    $("#recFinal").addEventListener("click", () => saveRec(true).catch(fail));
    $("#recReport").addEventListener("click", () => { if (P.rec && P.rec.id) openPdf(api("/v1/bankrec/" + P.rec.id + "/report.pdf")).catch(fail); else toast(L("Save the reconciliation first"), true); });
    $("#t99Year").addEventListener("change", () => render1099().catch(fail));
    $("#t99Pdf").addEventListener("click", () => openPdf(api("/v1/reports/1099/pdf?year=" + $("#t99Year").value)).catch(fail));
    $("#t99Csv").addEventListener("click", () => download("/v1/reports/1099/csv?year=" + $("#t99Year").value, "1099-data-" + $("#t99Year").value + ".csv").catch(fail));
    $("#venSearch").addEventListener("input", drawVendors);
    $("#venAdd").addEventListener("click", () => openVendor(null));
    $("#venImport").addEventListener("click", () => api("/v1/vendors/import", { method: "POST" }).then(d => { toast(d.created + " " + L("vendors added")); return render1099(); }).catch(fail));
    $("#venForm").addEventListener("submit", saveVendor);
    $("#venCancel").addEventListener("click", () => $("#venDlg").close());
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
  window.Payables = { render: render };
})();
