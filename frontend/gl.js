/* Contractor Ops v8.11.0 (Phase 27): Sage 100 Contractor-style General Ledger screens inside the Accounting tab -
   Chart of Accounts, Trial Balance (+ posting periods), GL Account Inquiry and the Journal (list, entry detail, new entry,
   void). Every number drills down: trial balance row -> account inquiry -> journal entry -> source record + document
   (window.Drill from drilldown.js). Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, usd, today).
   All text is plain English UI text; i18n.js translates it live when Spanish is on (phrases in i18n_dict.js). */
"use strict";
(function () {
  const JSONH = { "Content-Type": "application/json" };
  const G = { coa: null, sub: null, jeLines: [], editNum: null };
  const L = s => s;                                  // marks UI text (the Spanish dictionary test reads these)
  const money = v => usd(Number(v || 0));
  const SRC = { JE: L("Journal"), AR: L("Receivable invoice"), CR: L("Cash receipt"), AP: L("Payable"), CD: L("Cash disbursement"),
    SC: L("Subcontract pay app"), PR: L("Payroll / labor") };
  const CT = { 1: L("Material"), 2: L("Labor"), 3: L("Equipment"), 4: L("Subcontract"), 5: L("Other") };
  const span = t => "<span>" + esc(t) + "</span>";
  const paneOn = name => { const b = $("[data-acct-sub='" + name + "']"); return document.body.dataset.tab === "accounting" && b && b.classList.contains("active"); };
  const kpi = (label, value, cls) => "<div class='acct-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>";
  const fy0 = () => new Date().getFullYear();

  async function loadCoa(force) {
    if (!G.coa || force) G.coa = await api("/v1/gl/accounts");
    return G.coa;
  }
  function acctOptions(sel, activeOnly) {
    return (G.coa ? G.coa.accounts : []).filter(a => !activeOnly || a.active).map(a =>
      "<option value='" + a.number + "'" + (String(a.number) === String(sel) ? " selected" : "") + ">" + a.number + " " + esc(a.short_name) + "</option>").join("");
  }

  /* ---------------- Chart of Accounts ---------------- */
  async function renderCoa() {
    const d = await loadCoa(true);
    const w = $("#glCoaWarn"); w.hidden = !d.warning; w.textContent = d.warning || "";
    $("#glRanges").innerHTML = d.ranges.map(r => "<span class='gl-range'><b>" + r.low + "&ndash;" + r.high + "</b> " + span(r.label) + "</span>").join("");
    let html = "<thead><tr><th>" + esc(L("Account")) + "</th><th>" + esc(L("Name")) + "</th><th>" + esc(L("Cost type")) + "</th><th>" +
      esc(L("Subsidiary")) + "</th><th class='num'>" + esc(L("Balance")) + "</th><th></th></tr></thead><tbody>";
    let type = "";
    for (const a of d.accounts) {
      if (a.account_type !== type) { type = a.account_type; html += "<tr class='gl-grp'><td colspan='6'>" + span(a.type_label) + "</td></tr>"; }
      html += "<tr class='gl-row" + (a.active ? "" : " gl-off") + "' data-gl-acct='" + a.number + "' tabindex='0' role='button'>" +
        "<td class='gl-num'><b>" + a.number + "</b></td><td>" + esc(a.short_name) +
        (a.dedicated ? " <span class='tag submitted'>" + esc(L("Dedicated")) + "</span>" : "") + (a.active ? "" : " <span class='tag rejected'>" + esc(L("Inactive")) + "</span>") +
        "</td><td>" + (a.cost_type ? a.cost_type + " " + span(CT[a.cost_type] || "") : "") + "</td><td>" + (a.subsidiary !== "none" ? span(cap(a.subsidiary)) : "") +
        "</td><td class='num'>" + money(a.balance) + "</td><td class='acts'>" +
        (can("gl.accounts") ? "<button type='button' class='ghost sm' data-gl-edit='" + a.number + "'>" + esc(L("Edit")) + "</button>" : "") + "</td></tr>";
    }
    $("#glCoaTable").innerHTML = html + "</tbody>";
  }
  const cap = s => ({ job: L("Job"), vendor: L("Vendor"), employee: L("Employee") }[s] || s);

  function openAcct(num) {
    const f = $("#glAcctForm"); f.reset();
    const a = num ? G.coa.accounts.find(x => x.number === +num) : null;
    G.editNum = a ? a.number : null;
    $("#glAcctTitle").textContent = a ? L("Edit Ledger Account") : L("Add Ledger Account");
    f.elements.cost_type.innerHTML = "<option value=''>" + esc(L("None")) + "</option>" + Object.entries(CT).map(([k, v]) => "<option value='" + k + "'>" + k + " " + esc(v) + "</option>").join("");
    if (a) {
      f.elements.number.value = a.number; f.elements.short_name.value = a.short_name; f.elements.long_name.value = a.long_name;
      f.elements.cost_type.value = a.cost_type || ""; f.elements.subsidiary.value = a.subsidiary; f.elements.summary_account.value = a.summary_account || "";
      f.elements.active.checked = a.active; f.elements.notes.value = a.notes;
      f.elements.number.readOnly = a.has_postings;
    } else f.elements.number.readOnly = false;
    $("#glAcctHint").textContent = a && a.has_postings ? L("This account has postings, so its number is locked.") : L("The number decides the account type from the account ranges.");
    $("#glAcctDlg").showModal();
  }
  async function saveAcct(e) {
    e.preventDefault();
    const el = $("#glAcctForm").elements;
    const body = { number: el.number.value.trim(), short_name: el.short_name.value.trim(), long_name: el.long_name.value.trim(),
      cost_type: el.cost_type.value ? +el.cost_type.value : null, subsidiary: el.subsidiary.value,
      summary_account: el.summary_account.value ? +el.summary_account.value : null, active: el.active.checked, notes: el.notes.value };
    try {
      if (G.editNum) await api("/v1/gl/accounts/" + G.editNum, { method: "PATCH", headers: JSONH, body: JSON.stringify(body) });
      else await api("/v1/gl/accounts", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
      $("#glAcctDlg").close(); toast(L("Account saved")); await renderCoa();
    } catch (err) { fail(err); }
  }
  function openSetup() {
    const f = $("#glSetupForm"), d = G.coa;
    f.elements.fiscal_year_end_month.value = d.fiscal_year_end_month; f.elements.auto_post.checked = d.auto_post;
    $("#glOptGrid").innerHTML = (d.options || []).map(o => "<label class='gl-inline'><input type='checkbox' data-glopt='" + o.key + "'" + (o.on ? " checked" : "") + "> " + span(o.label) + "</label>").join("");
    $("#glPostGrid").innerHTML = d.posting_accounts.map(p => "<label>" + span(p.label) + "<select data-post='" + p.key + "'>" + acctOptions(p.number, true) + "</select></label>").join("");
    $("#glSetupDlg").showModal();
  }
  async function saveSetup(e) {
    e.preventDefault();
    const f = $("#glSetupForm"), pa = {};
    $$("[data-post]", f).forEach(s => (pa[s.dataset.post] = +s.value));
    const opts = {}; $$("[data-glopt]", f).forEach(c => (opts[c.dataset.glopt] = c.checked));
    try {
      G.coa = await api("/v1/gl/setup", { method: "PATCH", headers: JSONH, body: JSON.stringify({ posting_accounts: pa, options: opts,
        fiscal_year_end_month: +f.elements.fiscal_year_end_month.value, auto_post: f.elements.auto_post.checked }) });
      $("#glSetupDlg").close(); toast(L("General Ledger Setup saved")); await renderCoa();
    } catch (err) { fail(err); }
  }

  /* ---------------- Trial Balance + periods ---------------- */
  async function renderTb() {
    const asOf = $("#glTbAsOf").value || today();
    $("#glTbAsOf").value = asOf;
    const d = await api("/v1/gl/trial-balance?as_of=" + asOf + ($("#glTbZero").checked ? "&include_zero=true" : ""));
    $("#glTbKpis").innerHTML = kpi(L("Total debits"), money(d.total_debit)) + kpi(L("Total credits"), money(d.total_credit)) +
      kpi(L("Status"), "<span>" + esc(d.in_balance ? L("In balance") : L("Out of balance")) + "</span>", d.in_balance ? "" : "acct-neg") +
      kpi(L("Fiscal year / period"), d.fiscal_year + " / " + d.period);
    let html = "<thead><tr><th>" + esc(L("Account")) + "</th><th>" + esc(L("Name")) + "</th><th class='num'>" + esc(L("Debit")) + "</th><th class='num'>" + esc(L("Credit")) + "</th></tr></thead><tbody>";
    let type = "";
    for (const r of d.rows) {
      if (r.account_type !== type) { type = r.account_type; html += "<tr class='gl-grp'><td colspan='4'>" + span(r.type_label) + "</td></tr>"; }
      html += "<tr class='gl-row' data-gl-inq='" + r.number + "' data-gl-from='" + (r.from || "") + "' data-gl-to='" + d.as_of + "' tabindex='0' role='button' title='" + esc(L("Show the postings behind this balance")) + "'>" +
        "<td class='gl-num'><b>" + r.number + "</b></td><td>" + esc(r.name) + (r.note ? "<small class='fine'>" + span(r.note) + "</small>" : "") + "</td>" +
        "<td class='num'>" + (r.debit ? money(r.debit) : "") + "</td><td class='num'>" + (r.credit ? money(r.credit) : "") + "</td></tr>";
    }
    html += "</tbody><tfoot><tr><th colspan='2'>" + esc(L("Totals")) + "</th><th class='num'>" + money(d.total_debit) + "</th><th class='num'>" + money(d.total_credit) + "</th></tr></tfoot>";
    if (!d.rows.length) html = "<tr><td>" + esc(L("Nothing posted yet.")) + "</td></tr>";
    $("#glTbTable").innerHTML = html;
    await renderPeriods();
  }
  async function renderPeriods() {
    const fy = $("#glFy").value || "";
    const d = await api("/v1/gl/periods" + (fy ? "?fiscal_year=" + fy : ""));
    $("#glFy").value = d.fiscal_year;
    const edit = can("gl.periods");
    $("#glPeriods").innerHTML = d.periods.map(p => "<div class='gl-per" + (p.closed ? " closed" : "") + "'><b>" + (p.period === 0 ? "0" : p.period) + "</b>" +
      "<small>" + esc(p.period === 0 ? L("Starting balances") : p.start.slice(5) + " \u2013 " + p.end.slice(5)) + "</small>" +
      "<span class='tag " + (p.closed ? "rejected" : "approved") + "'>" + esc(p.closed ? L("Closed") : L("Open")) + "</span>" +
      (edit ? "<button type='button' class='ghost sm' data-gl-per='" + p.period + "' data-gl-close='" + (p.closed ? "0" : "1") + "'>" + esc(p.closed ? L("Reopen") : L("Close")) + "</button>" : "") + "</div>").join("");
  }

  /* ---------------- Account inquiry ---------------- */
  async function renderInq() {
    await loadCoa();
    if (!G.inqDatesReset) { G.inqDatesReset = true; $("#glInqStart").value = ""; }   // server picks the fiscal-year start
    const sel = $("#glInqAcct");
    if (!sel.options.length) sel.innerHTML = acctOptions(G.coa.accounts[0] && G.coa.accounts[0].number);
    if (!$("#glInqEnd").value) $("#glInqEnd").value = today();
    if (!sel.value) return;
    const p = new URLSearchParams();
    if ($("#glInqStart").value) p.set("start", $("#glInqStart").value);
    if ($("#glInqEnd").value) p.set("end", $("#glInqEnd").value);
    const d = await api("/v1/gl/accounts/" + sel.value + "/inquiry?" + p.toString());
    if (!$("#glInqStart").value) $("#glInqStart").value = d.start;
    $("#glInqKpis").innerHTML = kpi(L("Beginning balance"), money(d.beginning_balance)) + kpi(L("Debits"), money(d.total_debit)) +
      kpi(L("Credits"), money(d.total_credit)) + kpi(L("Ending balance"), money(d.ending_balance));
    let html = "<thead><tr><th>" + esc(L("Date")) + "</th><th>" + esc(L("Entry")) + "</th><th>" + esc(L("Source")) + "</th><th>" + esc(L("Description")) +
      "</th><th>" + esc(L("Job")) + "</th><th class='num'>" + esc(L("Debit")) + "</th><th class='num'>" + esc(L("Credit")) + "</th><th class='num'>" + esc(L("Balance")) + "</th></tr></thead><tbody>";
    html += d.rows.map(r => "<tr class='gl-row' data-gl-entry='" + r.entry_id + "' tabindex='0' role='button' title='" + esc(L("Open this journal entry")) + "'>" +
      "<td>" + esc(r.date) + "</td><td class='gl-num'>JE " + r.entry_number + "</td><td>" + span(SRC[r.source] || r.source) + "</td><td>" + esc(r.description) +
      (r.memo ? "<small class='fine'>" + esc(r.memo) + "</small>" : "") + "</td><td>" + esc(r.job || "") + (r.csi_code ? "<small class='fine'>CSI " + esc(r.csi_code) + (r.cost_type ? " \u00b7 " + r.cost_type + " " + esc(CT[r.cost_type] || "") : "") + "</small>" : "") +
      "</td><td class='num'>" + (r.debit ? money(r.debit) : "") + "</td><td class='num'>" + (r.credit ? money(r.credit) : "") + "</td><td class='num'>" + money(r.balance) + "</td></tr>").join("");
    if (!d.rows.length) html += "<tr><td colspan='8'>" + esc(L("No postings in this date range.")) + "</td></tr>";
    $("#glInqTable").innerHTML = html + "</tbody>";
  }
  function goInquiry(num, from, to) {
    const sel = $("#glInqAcct");
    loadCoa().then(() => {
      if (!sel.options.length) sel.innerHTML = acctOptions(num);
      sel.value = String(num);
      G.inqDatesReset = true; $("#glInqStart").value = from || ""; $("#glInqEnd").value = to || today();
      $("[data-acct-sub='gl-inq']").click();
    }).catch(fail);
  }

  /* ---------------- Journal ---------------- */
  async function renderJe() {
    // app.js fills every empty date box with today; the journal list starts unfiltered (all dates)
    if (!G.jeDatesReset) { G.jeDatesReset = true; $("#glJeStart").value = ""; $("#glJeEnd").value = ""; }
    const s = $("#glJeSource");
    if (!s.options.length) s.innerHTML = "<option value=''>" + esc(L("All sources")) + "</option>" + Object.entries(SRC).map(([k, v]) => "<option value='" + k + "'>" + k + " \u2013 " + esc(v) + "</option>").join("");
    const p = new URLSearchParams();
    if ($("#glJeStart").value) p.set("start", $("#glJeStart").value);
    if ($("#glJeEnd").value) p.set("end", $("#glJeEnd").value);
    if (s.value) p.set("source", s.value);
    if ($("#glJeSearch").value.trim()) p.set("q", $("#glJeSearch").value.trim());
    const d = await api("/v1/gl/journal?" + p.toString());
    let html = "<thead><tr><th>" + esc(L("Entry")) + "</th><th>" + esc(L("Date")) + "</th><th>" + esc(L("Period")) + "</th><th>" + esc(L("Source")) +
      "</th><th>" + esc(L("Description")) + "</th><th class='num'>" + esc(L("Amount")) + "</th></tr></thead><tbody>";
    html += d.rows.map(r => "<tr class='gl-row" + (r.status !== "posted" ? " gl-off" : "") + "' data-gl-entry='" + r.id + "' tabindex='0' role='button'>" +
      "<td class='gl-num'><b>JE " + r.entry_number + "</b></td><td>" + esc(r.date) + "</td><td>" + r.fiscal_year + "-" + String(r.period).padStart(2, "0") + "</td><td>" + esc(r.source) + " " + span(SRC[r.source] || "") +
      "</td><td>" + esc(r.description) + (r.source_ref ? "<small class='fine'>" + esc(r.source_ref) + "</small>" : "") +
      (r.status !== "posted" ? " <span class='tag rejected'>" + esc(r.status === "void" ? L("Void") : L("Reversed")) + "</span>" : "") + "</td><td class='num'>" + money(r.amount) + "</td></tr>").join("");
    if (!d.rows.length) html += "<tr><td colspan='6'>" + esc(L("No journal entries match.")) + "</td></tr>";
    $("#glJeTable").innerHTML = html + "</tbody>";
    $("#glJeCount").innerHTML = span(L("Entries")) + ": " + d.total;
  }
  async function openEntry(id) {
    const e = await api("/v1/gl/journal/" + id);
    $("#glEntryTitle").textContent = "JE " + e.entry_number + " \u00b7 " + e.date;
    let html = "<dl class='gl-dl'><dt>" + esc(L("Source")) + "</dt><dd>" + esc(e.source) + " " + span(SRC[e.source] || "") + (e.source_ref ? " \u00b7 " + esc(e.source_ref) : "") + "</dd>" +
      "<dt>" + esc(L("Description")) + "</dt><dd>" + esc(e.description) + "</dd><dt>" + esc(L("Period")) + "</dt><dd>" + e.fiscal_year + " / " + e.period + "</dd>" +
      "<dt>" + esc(L("Posted by")) + "</dt><dd>" + esc(e.created_by) + "</dd><dt>" + esc(L("Status")) + "</dt><dd>" + span(e.status === "posted" ? L("Posted") : e.status === "void" ? L("Void") : L("Reversed")) + "</dd>";
    if (e.reverses_entry_number) html += "<dt>" + esc(L("Reverses")) + "</dt><dd><a href='#' data-gl-entry='" + e.reverses_entry_id + "'>JE " + e.reverses_entry_number + "</a></dd>";
    if (e.reversed_by_entry_number) html += "<dt>" + esc(L("Reversed by")) + "</dt><dd><a href='#' data-gl-entry='" + e.reversed_by_entry_id + "'>JE " + e.reversed_by_entry_number + "</a></dd>";
    html += "</dl><div class='tablewrap'><table class='costing gl-table'><thead><tr><th>" + esc(L("Account")) + "</th><th>" + esc(L("Job")) + "</th><th>" + esc(L("Memo")) +
      "</th><th class='num'>" + esc(L("Debit")) + "</th><th class='num'>" + esc(L("Credit")) + "</th></tr></thead><tbody>" +
      e.lines.map(l => "<tr class='gl-row' data-gl-inq='" + l.account + "' tabindex='0' role='button'><td class='gl-num'><b>" + l.account + "</b> " + esc(l.account_name) + "</td><td>" + esc(l.job || "") +
        (l.csi_code ? "<small class='fine'>CSI " + esc(l.csi_code) + (l.cost_type ? " \u00b7 " + l.cost_type + " " + esc(CT[l.cost_type] || "") : "") + "</small>" : "") +
        (l.subaccount ? "<small class='fine'>" + esc(l.subaccount) + "</small>" : "") + "</td><td>" + esc(l.memo) +
        "</td><td class='num'>" + (l.debit ? money(l.debit) : "") + "</td><td class='num'>" + (l.credit ? money(l.credit) : "") + "</td></tr>").join("") +
      "</tbody><tfoot><tr><th colspan='3'>" + esc(L("Totals")) + "</th><th class='num'>" + money(e.total_debit) + "</th><th class='num'>" + money(e.total_credit) + "</th></tr></tfoot></table></div>";
    if (e.invoice) html += "<p class='fine'>" + span(L("Invoice")) + " " + esc(e.invoice.invoice_number || "#" + e.invoice.draw_number) + " \u00b7 " + span(L("Gross")) + " " + money(e.invoice.gross) +
      " \u00b7 " + span(L("Retainage")) + " " + money(e.invoice.retainage) + " \u00b7 " + span(L("Net")) + " " + money(e.invoice.net) + "</p>";
    html += "<div class='acts'>";
    if (e.drill && window.Drill) html += "<button type='button' class='primary sm' data-gl-src='" + esc(e.drill.type) + "' data-gl-srcid='" + e.drill.id + "' data-gl-srcjob='" + e.drill.job_id + "'>" + esc(L("Open source record")) + "</button>";
    if (e.can_void && can("gl.void")) html += "<button type='button' class='flag sm' data-gl-void='" + e.id + "'>" + esc(L("Void Entry")) + "</button>";
    html += "</div>";
    $("#glEntryBody").innerHTML = html;
    const dlg = $("#glEntryDlg"); if (!dlg.open) dlg.showModal();
  }

  /* ---------------- New journal entry ---------------- */
  function jeLineHtml(l, i) {
    const jobs = (S.jobs || []).map(j => "<option value='" + j.id + "'" + (String(j.id) === String(l.job_id) ? " selected" : "") + ">" + esc(j.job_number + " " + j.name) + "</option>").join("");
    return "<div class='gl-jeline' data-i='" + i + "'><select data-f='account' aria-label='" + esc(L("Account")) + "'><option value=''>" + esc(L("Account")) + "</option>" + acctOptions(l.account, true) + "</select>" +
      "<select data-f='job_id' aria-label='" + esc(L("Job")) + "'><option value=''>" + esc(L("No job")) + "</option>" + jobs + "</select>" +
      "<input data-f='csi_code' maxlength='2' inputmode='numeric' placeholder='CSI' aria-label='CSI' value='" + esc(l.csi_code || "") + "'>" +
      "<input data-f='debit' inputmode='decimal' placeholder='" + esc(L("Debit")) + "' aria-label='" + esc(L("Debit")) + "' value='" + esc(l.debit || "") + "'>" +
      "<input data-f='credit' inputmode='decimal' placeholder='" + esc(L("Credit")) + "' aria-label='" + esc(L("Credit")) + "' value='" + esc(l.credit || "") + "'>" +
      "<input data-f='memo' maxlength='300' placeholder='" + esc(L("Memo")) + "' aria-label='" + esc(L("Memo")) + "' value='" + esc(l.memo || "") + "'>" +
      "<button type='button' class='ghost sm' data-gl-rmline='" + i + "' aria-label='" + esc(L("Remove line")) + "'>&times;</button></div>";
  }
  function readLines() {
    G.jeLines = $$(".gl-jeline").map(r => { const o = {}; $$("[data-f]", r).forEach(x => (o[x.dataset.f] = x.value)); return o; });
  }
  function drawLines() {
    $("#glJeLines").innerHTML = G.jeLines.map(jeLineHtml).join("");
    jeTotals();
  }
  function jeTotals() {
    readLines();
    const n = v => Number(String(v || "").replace(/[$,]/g, "")) || 0;
    const dr = G.jeLines.reduce((s, l) => s + n(l.debit), 0), cr = G.jeLines.reduce((s, l) => s + n(l.credit), 0);
    const ok = Math.abs(dr - cr) < 0.005 && dr > 0;
    $("#glJeTot").innerHTML = span(L("Debits")) + " <b>" + money(dr) + "</b> \u00b7 " + span(L("Credits")) + " <b>" + money(cr) + "</b> \u00b7 <span class='tag " + (ok ? "approved" : "flagged") + "'>" +
      esc(ok ? L("In balance") : L("Out of balance")) + "</span>";
  }
  async function openNewJe() {
    await loadCoa();
    const f = $("#glJeForm"); f.reset(); f.elements.entry_date.value = today();
    G.jeLines = [{}, {}]; drawLines();
    $("#glJeDlg").showModal();
  }
  async function postJe(e) {
    e.preventDefault();
    readLines();
    const f = $("#glJeForm").elements;
    const clean = v => String(v || "").replace(/[$,\s]/g, "");
    const lines = G.jeLines.filter(l => l.account).map(l => ({ account: +l.account, job_id: l.job_id ? +l.job_id : null, csi_code: l.csi_code || null,
      debit: clean(l.debit) || "0", credit: clean(l.credit) || "0", memo: l.memo }));
    try {
      const d = await api("/v1/gl/journal", { method: "POST", headers: JSONH, body: JSON.stringify({ entry_date: f.entry_date.value,
        description: f.description.value, reference: f.reference.value, starting_balance: f.starting_balance.checked, lines }) });
      $("#glJeDlg").close(); toast(L("Journal entry posted"));
      if (paneOn("gl-je")) renderJe().catch(fail);
    } catch (err) { fail(err); }
  }

  /* ---------------- wiring ---------------- */
  function render() {
    if (document.body.dataset.tab !== "accounting" || !can("gl.view")) return;
    const job = paneOn("gl-coa") ? renderCoa() : paneOn("gl-tb") ? renderTb() : paneOn("gl-inq") ? renderInq() : paneOn("gl-je") ? renderJe() : null;
    if (job) job.catch(fail);
  }
  function fixSubtab() {
    // GL-only logins (no accounting.manage) land on the first sub-tab they may open
    const act = $("[data-acct-sub].active");
    if (act && act.hidden) { const first = $$("[data-acct-sub]").find(b => !b.hidden); if (first) first.click(); }
  }
  function onRowActivate(ev) {
    const t = ev.target;
    const edit = t.closest("[data-gl-edit]"); if (edit) { openAcct(edit.dataset.glEdit); return; }
    const src = t.closest("[data-gl-src]"); if (src) { window.Drill.openRecord(src.dataset.glSrc, src.dataset.glSrcid, src.dataset.glSrcjob); return; }
    const vd = t.closest("[data-gl-void]");
    if (vd) { if (confirm(L("Void this journal entry? A reversing entry will be posted."))) api("/v1/gl/journal/" + vd.dataset.glVoid + "/void", { method: "POST" })
      .then(d => { toast(L("Entry voided")); openEntry(d.id); render(); }).catch(fail); return; }
    const per = t.closest("[data-gl-per]");
    if (per) { api("/v1/gl/periods", { method: "POST", headers: JSONH, body: JSON.stringify({ fiscal_year: +$("#glFy").value, period: +per.dataset.glPer, closed: per.dataset.glClose === "1" }) })
      .then(renderPeriods).catch(fail); return; }
    if (t.closest("button, input, select, a:not([data-gl-entry])")) return;
    const en = t.closest("[data-gl-entry]"); if (en) { ev.preventDefault(); openEntry(en.dataset.glEntry).catch(fail); return; }
    const iq = t.closest("[data-gl-inq]");
    if (iq) { const dlg = $("#glEntryDlg"); if (dlg.open) dlg.close(); goInquiry(iq.dataset.glInq, iq.dataset.glFrom, iq.dataset.glTo); return; }
    const ac = t.closest("[data-gl-acct]"); if (ac) goInquiry(ac.dataset.glAcct, "", "");
  }
  function init() {
    if (!$("#glCoaTable")) return;
    $$("[data-acct-sub]").forEach(b => b.addEventListener("click", () => { if (b.dataset.acctSub.startsWith("gl-")) setTimeout(render, 0); }));
    window.addEventListener("co:tab", ev => { if (ev.detail === "accounting") setTimeout(() => { fixSubtab(); render(); }, 0); });
    window.addEventListener("co:signed-in", () => { G.coa = null; setTimeout(fixSubtab, 0); });
    ["#tab-accounting", "#glEntryDlg"].forEach(q => {
      const host = $(q); if (!host) return;
      host.addEventListener("click", onRowActivate);
      host.addEventListener("keydown", ev => { if ((ev.key === "Enter" || ev.key === " ") && ev.target.matches(".gl-row")) { ev.preventDefault(); onRowActivate(ev); } });
    });
    $("#glAddAcct").addEventListener("click", () => loadCoa().then(() => openAcct(null)).catch(fail));
    $("#glSetupBtn").addEventListener("click", () => loadCoa().then(openSetup).catch(fail));
    $("#glPostNow").addEventListener("click", () => api("/v1/gl/post", { method: "POST" }).then(d => { toast(L("The general ledger is up to date")); render(); }).catch(fail));
    $("#glAcctForm").addEventListener("submit", saveAcct);
    $("#glAcctCancel").addEventListener("click", () => $("#glAcctDlg").close());
    $("#glSetupForm").addEventListener("submit", saveSetup);
    $("#glSetupCancel").addEventListener("click", () => $("#glSetupDlg").close());
    $("#glEntryClose").addEventListener("click", () => $("#glEntryDlg").close());
    $("#glTbAsOf").addEventListener("change", () => renderTb().catch(fail));
    $("#glTbZero").addEventListener("change", () => renderTb().catch(fail));
    $("#glFy").addEventListener("change", () => renderPeriods().catch(fail));
    ["#glInqAcct", "#glInqStart", "#glInqEnd"].forEach(q => $(q).addEventListener("change", () => renderInq().catch(fail)));
    ["#glJeStart", "#glJeEnd", "#glJeSource"].forEach(q => $(q).addEventListener("change", () => renderJe().catch(fail)));
    let qt; $("#glJeSearch").addEventListener("input", () => { clearTimeout(qt); qt = setTimeout(() => renderJe().catch(fail), 300); });
    $("#glNewJe").addEventListener("click", () => openNewJe().catch(fail));
    $("#glJeAddLine").addEventListener("click", () => { readLines(); G.jeLines.push({}); drawLines(); });
    $("#glJeLines").addEventListener("input", jeTotals);
    $("#glJeLines").addEventListener("click", ev => { const b = ev.target.closest("[data-gl-rmline]"); if (!b) return; readLines(); if (G.jeLines.length > 2) { G.jeLines.splice(+b.dataset.glRmline, 1); drawLines(); } });
    $("#glJeForm").addEventListener("submit", postJe);
    $("#glJeCancel").addEventListener("click", () => $("#glJeDlg").close());
    $("#glFy").value = fy0();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
  window.GL = { render: render, openEntry: id => openEntry(id).catch(fail) };
})();
