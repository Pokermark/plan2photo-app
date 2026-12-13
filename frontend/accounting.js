/* Phase 15 (v8.0.0): Accounting tab - Job Cost Ledger, Commitments (POs & Subs), Progress Billing & WIP, CSI Sub-Codes.
   Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, usd, download). Visible to owner / PM / bookkeeper
   (permission accounting.manage); every endpoint is also role-checked on the server. Colors come from themes.css. */
"use strict";
(function () {
  const JSONH = { "Content-Type": "application/json" };
  const PERM = "accounting.manage";
  const CT_LABEL = { material: "Material", labor: "Labor", subcontract: "Subcontract", equipment: "Equipment", other: "Other" };
  const SRC_TAG = { receipt: "approved", vendor_bill: "approved", sub_pay_app: "submitted", labor: "pending", commitment: "draft",
    subcontract: "draft", change_order: "autocsi" };
  const ST_TAG = { approved: "approved", paid: "paid", pending: "pending", sent: "submitted", draft: "draft", open: "pending",
    closed: "closed", void: "rejected", active: "active", completed: "completed", submitted: "submitted", rejected: "rejected", flagged: "flagged" };
  const A = { sub: "ledger", ct: "", source: "", q: "", open: new Set(), subcodes: [], wip: null, editSc: null };
  const money = v => (typeof usd === "function" ? usd(v) : "$" + Number(v || 0).toFixed(2));
  const pct = v => (v == null ? "&ndash;" : Number(v).toFixed(1) + "%");
  const tag = (cls, txt) => "<span class='tag " + esc(cls || "") + "'>" + esc(txt) + "</span>";
  const n = v => { const s = String(v ?? "").replace(/[$,\s]/g, ""); return s === "" ? undefined : s; };
  const active = () => document.body.dataset.tab === "accounting";
  const allowed = () => S.me && can(PERM);
  const job = () => (S.jobs || []).find(j => String(j.id) === String(S.jobId));
  const kpi = (label, value, cls) => "<div class='acct-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>";

  function setJobNames() {
    const j = job();
    $$("[data-acct-jobname]").forEach(el => (el.textContent = j ? "\u00b7 " + j.job_number + " " + j.name : ""));
  }

  function showSub(name) {
    A.sub = name;
    $$("[data-acct-sub]").forEach(b => { const on = b.dataset.acctSub === name; b.classList.toggle("active", on); b.setAttribute("aria-selected", on); });
    $$("[data-acct-pane]").forEach(p => { const on = p.dataset.acctPane === name; p.hidden = !on; p.classList.toggle("active", on); });
    render();
  }

  async function render() {
    if (!active() || !allowed()) return;
    setJobNames();
    try {
      if (A.sub === "ledger") await renderLedger();
      else if (A.sub === "commitments") await renderCommitments();
      else if (A.sub === "billing") await Promise.all([renderWip(), renderInvoices()]);
      else if (A.sub === "subcodes") await renderSubcodes();
    } catch (e) { fail(e); }
  }

  /* ---------------- 1. Job Cost Ledger ---------------- */
  function ledgerQuery() {
    const p = new URLSearchParams();
    if (A.ct) p.set("cost_type", A.ct);
    if (A.source) p.set("source", A.source);
    if (A.q) p.set("q", A.q);
    const s = p.toString();
    return s ? "?" + s : "";
  }

  function itemsTable(d) {
    const sc = d.subcodes.length ? "<div class='acct-sc'>" + d.subcodes.map(x =>
      "<span class='acct-sc-chip'><b>" + esc(x.code) + "</b> " + esc(x.name) + " &middot; budget " + money(x.budget) + " &middot; actual " + money(x.actual) +
      (x.committed ? " &middot; committed " + money(x.committed) : "") + " &middot; " + pct(x.percent_spent) + "</span>").join("") + "</div>" : "";
    if (!d.items.length) return sc + "<p class='fine'>No transactions match.</p>";
    return sc + "<table class='costing list acct-items'><tr><th>Date</th><th>Source</th><th>Vendor / Worker</th><th>Description</th><th>Sub-code</th><th>Type</th><th>Status</th><th class='num'>Amount</th><th class='num'>Retainage</th></tr>" +
      d.items.map(i => "<tr class='acct-b-" + esc(i.bucket) + "'><td>" + esc(i.date || "") + "</td><td>" + tag(SRC_TAG[i.source], i.source_label) + "</td><td>" + esc(i.vendor_or_worker) +
        "</td><td class='div'>" + esc(i.description) + "</td><td>" + esc(i.subcode || "") + "</td><td>" + esc(CT_LABEL[i.cost_type] || i.cost_type) + "</td><td>" + tag(ST_TAG[i.status], i.status) +
        "</td><td class='num'>" + money(i.amount) + "</td><td class='num'>" + (i.retainage ? money(i.retainage) : "") + "</td></tr>").join("") + "</table>";
  }

  async function renderLedger() {
    const t = $("#acctLedgerTable");
    if (!S.jobId) { t.innerHTML = "<tr><td class='empty'>Pick a job first.</td></tr>"; $("#acctKpis").innerHTML = ""; return; }
    const L = await api("/v1/jobs/" + S.jobId + "/accounting/ledger" + ledgerQuery());
    const s = L.summary;
    const src = $("#acctSource");
    if (src.options.length <= 1) src.innerHTML = "<option value=''>All sources</option>" + L.sources.map(x => "<option value='" + esc(x.key) + "'>" + esc(x.label) + "</option>").join("");
    $("#acctKpis").innerHTML = kpi("Revised Budget", money(s.revised_budget)) + kpi("Committed", money(s.committed)) + kpi("Actual Cost", money(s.actual)) +
      kpi("Remaining", money(s.remaining_budget), s.remaining_budget < 0 ? "bad" : "") + kpi("Projected Final", money(s.projected_final_cost), s.projected_variance < 0 ? "bad" : "ok") +
      kpi("Retainage Held", money(s.retainage_held)) + kpi("Pending (not in actual)", money(s.pending));
    const ct = s.cost_types, tot = Object.values(ct).reduce((a, b) => a + (b.actual || 0), 0) || 1;
    $("#acctCtBar").innerHTML = "<div class='acct-bar'>" + Object.keys(CT_LABEL).map(k => ct[k].actual > 0 ?
      "<i class='acct-ct-" + k + "' style='width:" + (ct[k].actual / tot * 100).toFixed(2) + "%' title='" + CT_LABEL[k] + "'></i>" : "").join("") + "</div>" +
      "<div class='acct-legend'>" + Object.keys(CT_LABEL).map(k => "<span><i class='acct-ct-" + k + "'></i>" + CT_LABEL[k] + " " + money(ct[k].actual) +
      (ct[k].committed ? " <small>(committed " + money(ct[k].committed) + ")</small>" : "") + "</span>").join("") + "</div>";
    const head = "<tr><th>CSI Division</th><th>Budget</th><th>Committed</th><th>Actual</th><th>Remaining</th><th>Projected</th><th>% Spent</th><th>Items</th></tr>";
    const rows = L.divisions.map(d => {
      const open = A.open.has(d.csi_code) || !!(A.q || A.source);
      return "<tr class='acct-div" + (open ? " open" : "") + "' data-div='" + esc(d.csi_code) + "' tabindex='0' role='button' aria-expanded='" + open + "'>" +
        "<td class='div'><span class='acct-caret'>&#9656;</span> " + esc(d.label) + (d.approved_changes ? "<small>incl. " + money(d.approved_changes) + " approved COs</small>" : "") + "</td>" +
        "<td>" + money(d.revised_budget) + "</td><td>" + money(d.committed) + "</td><td>" + money(d.actual) + "</td>" +
        "<td class='" + (d.remaining < 0 ? "acct-neg" : "") + "'>" + money(d.remaining) + "</td><td class='" + (d.variance < 0 ? "acct-neg" : "") + "'>" + money(d.projected_final_cost) + "</td>" +
        "<td>" + tag(d.alert, pct(d.percent_spent)) + "</td><td>" + d.item_count + "</td></tr>" +
        (open ? "<tr class='acct-detail'><td colspan='8'>" + itemsTable(d) + "</td></tr>" : "");
    }).join("");
    t.innerHTML = head + (rows || "<tr><td colspan='8' class='empty'>No costs on this job yet" + (A.ct || A.q || A.source ? " for this filter" : "") + ".</td></tr>") +
      "<tr class='total'><td>Total</td><td>" + money(s.revised_budget) + "</td><td>" + money(s.committed) + "</td><td>" + money(s.actual) + "</td><td>" + money(s.remaining_budget) +
      "</td><td>" + money(s.projected_final_cost) + "</td><td>" + pct(s.percent_spent) + "</td><td>" + L.filtered.count + "</td></tr>";
    $("#acctLedgerNotes").textContent = (L.notes || []).join(" ");
  }

  function toggleDiv(code) { A.open.has(code) ? A.open.delete(code) : A.open.add(code); renderLedger().catch(fail); }

  /* ---------------- 2. Commitments ---------------- */
  async function loadSubcodes() {
    if (!S.jobId) { A.subcodes = []; return; }
    A.subcodes = await api("/v1/jobs/" + S.jobId + "/subcodes");
    const sel = $("#acctCmtSubcode");
    if (sel) sel.innerHTML = "<option value=''>&mdash; none &mdash;</option>" + A.subcodes.map(x => "<option value='" + x.id + "'>" + esc(x.code + " " + x.name) + "</option>").join("");
  }

  async function renderCommitments() {
    const t = $("#acctCmtTable");
    if (!S.jobId) { t.innerHTML = "<tr><td class='empty'>Pick a job first.</td></tr>"; return; }
    const [rows] = await Promise.all([api("/v1/jobs/" + S.jobId + "/commitments"), loadSubcodes()]);
    const T = { o: 0, c: 0, r: 0, b: 0, h: 0, m: 0 };
    rows.filter(x => x.status === "open" || x.status === "closed").forEach(x => { T.o += x.original_amount; T.c += x.approved_co_amount; T.r += x.revised_amount; T.b += x.billed_to_date; T.h += x.retainage_held; T.m += x.remaining_commitment; });
    t.innerHTML = "<tr><th>Commitment</th><th>Division</th><th>Original</th><th>Change Orders</th><th>Revised</th><th>Billed</th><th>Retainage Held</th><th>Remaining</th><th>Status</th><th></th></tr>" +
      (rows.map(x => "<tr><td class='div'><b>" + esc(x.number) + "</b> " + esc(x.vendor_name) + "<small>" + esc(x.kind_label) + " &middot; " + esc(CT_LABEL[x.cost_type] || x.cost_type) +
        (x.subcode ? " &middot; " + esc(x.subcode) : "") + (x.description ? " &middot; " + esc(x.description) : "") + "</small></td><td>" + esc(x.csi_division) +
        "</td><td>" + money(x.original_amount) + "</td><td>" + money(x.approved_co_amount) + "</td><td>" + money(x.revised_amount) + "</td><td>" + money(x.billed_to_date) +
        "<small>" + pct(x.percent_billed) + "</small></td><td>" + money(x.retainage_held) + "<small>" + x.retainage_pct + "%</small></td><td>" + money(x.remaining_commitment) +
        "</td><td>" + tag(ST_TAG[x.status], x.status) + "</td><td class='acts'>" +
        "<button type='button' class='ghost sm' data-cmt-bill='" + x.id + "'>Update billed</button>" +
        (x.status !== "closed" ? "<button type='button' class='ghost sm' data-cmt-st='closed' data-id='" + x.id + "'>Close</button>" : "<button type='button' class='ghost sm' data-cmt-st='open' data-id='" + x.id + "'>Reopen</button>") +
        (x.status !== "void" ? "<button type='button' class='flag sm' data-cmt-st='void' data-id='" + x.id + "'>Void</button>" : "<button type='button' class='flag sm' data-cmt-del='" + x.id + "'>Delete</button>") +
        "</td></tr>").join("") || "<tr><td colspan='10' class='empty'>No POs or subcontracts on this job yet.</td></tr>") +
      (rows.length ? "<tr class='total'><td>Total (open + closed)</td><td></td><td>" + money(T.o) + "</td><td>" + money(T.c) + "</td><td>" + money(T.r) + "</td><td>" + money(T.b) +
        "</td><td>" + money(T.h) + "</td><td>" + money(T.m) + "</td><td></td><td></td></tr>" : "");
  }

  async function patch(path, body) { return api(path, { method: "PATCH", headers: JSONH, body: JSON.stringify(body) }); }

  /* ---------------- 3. Progress Billing & WIP ---------------- */
  async function renderWip() {
    const w = A.wip = await api("/v1/accounting/wip" + ($("#acctWipDone").checked ? "?include_completed=true" : ""));
    const T = w.totals;
    $("#acctWipKpis").innerHTML = kpi("Revised Contracts", money(T.revised_contract)) + kpi("Earned Revenue", money(T.earned_revenue)) +
      kpi("Billed to Date", money(T.billed_to_date)) + kpi("Est. Gross Profit", money(T.estimated_gross_profit), T.estimated_gross_profit < 0 ? "bad" : "ok") +
      kpi("Gross Margin", pct(T.gross_margin_pct)) + kpi("Over-Billed", money(T.over_billed)) + kpi("Under-Billed", money(T.under_billed)) +
      kpi("Retainage Receivable", money(T.retainage_receivable));
    $("#acctWipTable").innerHTML = "<tr><th>Job</th><th>Original</th><th>Owner COs</th><th>Revised Contract</th><th>Revised Budget</th><th>Committed</th><th>Actual Cost</th><th>Projected Final</th>" +
      "<th>Est. GP</th><th>Margin</th><th>% Complete</th><th>Earned</th><th>Billed</th><th>Retainage Rec.</th><th>Collected</th><th>Over / (Under)</th></tr>" +
      (w.jobs.map(r => "<tr><td class='div'><b>" + esc(r.job_number) + "</b> " + esc(r.job_name) + "<small>" + esc(r.project_type) +
        (r.ms_tax_applies ? " &middot; MS tax " + money(r.ms_contractors_tax) + " (x1.0362694)" : "") + "</small></td><td>" + money(r.original_contract) + "</td><td>" + money(r.approved_change_orders) +
        "</td><td>" + money(r.revised_contract) + "</td><td>" + money(r.revised_budget) + "</td><td>" + money(r.committed) + "</td><td>" + money(r.actual_cost) + "</td><td>" + money(r.projected_final_cost) +
        "</td><td class='" + (r.estimated_gross_profit < 0 ? "acct-neg" : "") + "'>" + money(r.estimated_gross_profit) + "</td><td>" + pct(r.gross_margin_pct) + "</td><td>" + pct(r.percent_complete) +
        "</td><td>" + money(r.earned_revenue) + "</td><td>" + money(r.billed_to_date) + "</td><td>" + money(r.retainage_receivable) + "</td><td>" + money(r.collected_to_date) +
        "</td><td>" + tag(r.billing_position === "over_billed" ? "warning" : r.billing_position === "under_billed" ? "pending" : "ok", money(r.over_under_billed)) + "</td></tr>").join("") ||
        "<tr><td colspan='16' class='empty'>No active jobs.</td></tr>") +
      "<tr class='total'><td>Total (" + w.job_count + " jobs)</td><td>" + money(T.original_contract) + "</td><td>" + money(T.approved_change_orders) + "</td><td>" + money(T.revised_contract) +
      "</td><td>" + money(T.revised_budget) + "</td><td>" + money(T.committed) + "</td><td>" + money(T.actual_cost) + "</td><td>" + money(T.projected_final_cost) + "</td><td>" + money(T.estimated_gross_profit) +
      "</td><td>" + pct(T.gross_margin_pct) + "</td><td></td><td>" + money(T.earned_revenue) + "</td><td>" + money(T.billed_to_date) + "</td><td>" + money(T.retainage_receivable) +
      "</td><td>" + money(T.collected_to_date) + "</td><td>" + money(T.over_under_billed) + "</td></tr>";
    $("#acctWipNote").textContent = w.method + " " + w.ms_tax_note;
  }

  function qboCell(i) {
    const q = i.qbo_sync;
    if (!q) return i.status === "sent" || i.status === "paid" ? tag("pending", "Not in QuickBooks yet") : "<span class='fine'>&ndash;</span>";
    if (q.status === "synced") return tag("approved", "QBO Invoice " + (q.qbo_id || ""));
    return tag("flagged", "QBO error") + "<small>" + esc(q.detail || "") + "</small>";
  }

  async function renderInvoices() {
    const t = $("#acctInvTable");
    if (!S.jobId) { t.innerHTML = "<tr><td class='empty'>Pick a job first.</td></tr>"; return; }
    const rows = await api("/v1/jobs/" + S.jobId + "/invoices");
    const live = rows.filter(x => x.status === "sent" || x.status === "paid");
    const sum = k => live.reduce((a, x) => a + x[k], 0);
    t.innerHTML = "<tr><th>Draw</th><th>Period</th><th>Gross</th><th>Retainage</th><th>Net Due</th><th>Status</th><th>QuickBooks</th><th></th></tr>" +
      (rows.map(x => "<tr><td class='div'><b>#" + x.draw_number + "</b> " + esc(x.invoice_number) + "<small>" + esc(x.description) + "</small></td><td>" +
        esc((x.period_start || "") + (x.period_end ? " &ndash; " + x.period_end : "")).replace(/&amp;ndash;/g, "&ndash;") + "</td><td>" + money(x.gross_amount) + "</td><td>" + money(x.retainage_amount) +
        "<small>" + x.retainage_pct + "%</small></td><td>" + money(x.net_amount) + (x.ms_tax_applies ? "<small>MS tax ref. " + money(x.ms_contractors_tax_on_gross) + "</small>" : "") +
        "</td><td>" + tag(ST_TAG[x.status], x.status) + (x.paid_date ? "<small>paid " + esc(x.paid_date) + "</small>" : "") + "</td><td>" + qboCell(x) + "</td><td class='acts'>" +
        (x.status === "draft" ? "<button type='button' class='primary sm' data-inv-st='sent' data-id='" + x.id + "'>Mark Sent</button>" : "") +
        (x.status === "sent" ? "<button type='button' class='ok sm' data-inv-st='paid' data-id='" + x.id + "'>Mark Paid</button>" : "") +
        (x.status !== "void" && x.status !== "paid" ? "<button type='button' class='flag sm' data-inv-st='void' data-id='" + x.id + "'>Void</button>" : "") +
        ((x.status === "draft" || x.status === "void") && !(x.qbo_sync && x.qbo_sync.status === "synced") ? "<button type='button' class='flag sm' data-inv-del='" + x.id + "'>Delete</button>" : "") +
        "</td></tr>").join("") || "<tr><td colspan='8' class='empty'>No draws yet for this job.</td></tr>") +
      (live.length ? "<tr class='total'><td>Billed (sent + paid)</td><td></td><td>" + money(sum("gross_amount")) + "</td><td>" + money(sum("retainage_amount")) + "</td><td>" + money(sum("net_amount")) +
        "</td><td></td><td></td><td></td></tr>" : "");
  }

  function invPreview() {
    const f = $("#acctInvForm").elements, g = Number(n(f.gross_amount.value) || 0), p = Number(n(f.retainage_pct.value) || 0);
    const r = Math.round(g * p) / 100;
    $("#acctInvPrev").innerHTML = g > 0 ? "Retainage withheld: <b>" + money(r) + "</b> &middot; Net due this draw: <b>" + money(g - r) + "</b>" : "";
  }

  /* ---------------- 4. CSI Sub-Codes ---------------- */
  async function renderSubcodes() {
    const t = $("#acctScTable");
    if (!S.jobId) { t.innerHTML = "<tr><td class='empty'>Pick a job first.</td></tr>"; return; }
    await loadSubcodes();
    const rows = A.subcodes;
    const ctOpts = cur => Object.keys(CT_LABEL).map(k => "<option value='" + k + "'" + (k === cur ? " selected" : "") + ">" + CT_LABEL[k] + "</option>").join("");
    let lastDiv = null;
    t.innerHTML = "<tr><th>Code</th><th>Name</th><th>Cost Type</th><th>Line-Item Budget</th><th>Scope</th><th></th></tr>" + (rows.map(x => {
      const hdr = x.csi_division !== lastDiv ? "<tr class='acct-schead'><td colspan='6'>" + esc(x.csi_label) + "</td></tr>" : "";
      lastDiv = x.csi_division;
      if (A.editSc === x.id) {
        return hdr + "<tr data-sc-row='" + x.id + "'><td><input data-f='code' value='" + esc(x.code) + "' aria-label='Code'></td><td><input data-f='name' value='" + esc(x.name) + "' aria-label='Name'></td>" +
          "<td><select data-f='cost_type' aria-label='Cost type'>" + ctOpts(x.cost_type) + "</select></td><td><input data-f='budget_amount' inputmode='decimal' value='" + x.budget_amount + "' aria-label='Budget'></td>" +
          "<td>" + (x.job_id ? "This job" : "Company template") + "</td><td class='acts'><button type='button' class='primary sm' data-sc-save='" + x.id + "'>Save</button><button type='button' class='ghost sm' data-sc-cancel='1'>Cancel</button></td></tr>";
      }
      return hdr + "<tr><td><b>" + esc(x.code) + "</b></td><td>" + esc(x.name) + (x.notes ? "<small>" + esc(x.notes) + "</small>" : "") + "</td><td>" + esc(CT_LABEL[x.cost_type] || x.cost_type) +
        "</td><td>" + money(x.budget_amount) + "</td><td>" + (x.job_id ? "This job" : tag("draft", "Company template")) + "</td><td class='acts'><button type='button' class='ghost sm' data-sc-edit='" + x.id +
        "'>Edit</button><button type='button' class='flag sm' data-sc-del='" + x.id + "'>Delete</button></td></tr>";
    }).join("") || "<tr><td colspan='6' class='empty'>No sub-codes yet. Break a division into line items, e.g. 03-100 Footings, 03-200 Slab, 03-300 Sidewalks, 03-400 Pump Truck.</td></tr>");
  }

  /* ---------------- wiring ---------------- */
  function wire() {
    $$("[data-acct-sub]").forEach(b => b.addEventListener("click", () => showSub(b.dataset.acctSub)));
    $("#acctTypePills").addEventListener("click", e => {
      const b = e.target.closest("[data-ct]"); if (!b) return;
      A.ct = b.dataset.ct; $$("#acctTypePills [data-ct]").forEach(x => x.classList.toggle("active", x === b)); renderLedger().catch(fail);
    });
    $("#acctSource").addEventListener("change", e => { A.source = e.target.value; renderLedger().catch(fail); });
    let qt;
    $("#acctSearch").addEventListener("input", e => { clearTimeout(qt); qt = setTimeout(() => { A.q = e.target.value.trim(); renderLedger().catch(fail); }, 300); });
    $("#acctLedgerTable").addEventListener("click", e => { const r = e.target.closest("tr.acct-div"); if (r) toggleDiv(r.dataset.div); });
    $("#acctLedgerTable").addEventListener("keydown", e => { const r = e.target.closest("tr.acct-div"); if (r && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); toggleDiv(r.dataset.div); } });
    $("#acctLedgerCsv").addEventListener("click", async () => {
      if (!S.jobId) return toast("Pick a job first", true);
      try { await download("/v1/jobs/" + S.jobId + "/accounting/ledger.csv" + ledgerQuery(), "ledger.csv"); toast("Ledger CSV downloaded"); } catch (e) { fail(e); }
    });
    $("#acctWipCsv").addEventListener("click", async () => {
      try { await download("/v1/accounting/wip.csv" + ($("#acctWipDone").checked ? "?include_completed=true" : ""), "wip.csv"); toast("WIP CSV downloaded"); } catch (e) { fail(e); }
    });
    $("#acctWipDone").addEventListener("change", () => renderWip().catch(fail));

    $("#acctCmtForm").addEventListener("submit", async e => {
      e.preventDefault();
      if (!S.jobId) return toast("Pick a job first", true);
      const f = e.target.elements, body = { kind: f.kind.value, vendor_name: f.vendor_name.value.trim(), csi_division: f.csi_division.value,
        original_amount: n(f.original_amount.value) || "0", description: f.description.value.trim() };
      [["number", f.number.value.trim()], ["approved_co_amount", n(f.approved_co_amount.value)], ["retainage_pct", n(f.retainage_pct.value)],
        ["billed_to_date", n(f.billed_to_date.value)], ["paid_to_date", n(f.paid_to_date.value)], ["issued_date", f.issued_date.value],
        ["cost_type", f.cost_type.value], ["subcode_id", f.subcode_id.value ? Number(f.subcode_id.value) : ""]].forEach(([k, v]) => { if (v !== undefined && v !== "") body[k] = v; });
      try {
        const c = await api("/v1/jobs/" + S.jobId + "/commitments", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
        toast(c.number + " added - " + money(c.revised_amount)); e.target.reset(); renderCommitments().catch(fail);
      } catch (err) { fail(err); }
    });
    $("#acctCmtTable").addEventListener("click", async e => {
      const b = e.target.closest("button"); if (!b) return;
      try {
        if (b.dataset.cmtSt) { await patch("/v1/commitments/" + b.dataset.id, { status: b.dataset.cmtSt }); toast("Commitment " + b.dataset.cmtSt); }
        else if (b.dataset.cmtBill) {
          const billed = prompt("Billed to date ($)"); if (billed == null) return;
          const paid = prompt("Paid to date ($) - leave blank to keep"); const body = { billed_to_date: n(billed) || "0" };
          if (paid != null && n(paid) !== undefined) body.paid_to_date = n(paid);
          await patch("/v1/commitments/" + b.dataset.cmtBill, body); toast("Billing updated (retainage recalculated)");
        } else if (b.dataset.cmtDel) {
          if (!confirm("Delete this voided commitment?")) return;
          await api("/v1/commitments/" + b.dataset.cmtDel, { method: "DELETE" }); toast("Deleted");
        } else return;
        renderCommitments().catch(fail);
      } catch (err) { fail(err); }
    });

    $("#acctInvForm").addEventListener("input", invPreview);
    $("#acctInvForm").addEventListener("submit", async e => {
      e.preventDefault();
      if (!S.jobId) return toast("Pick a job first", true);
      const f = e.target.elements, status = (e.submitter && e.submitter.value) || "draft";
      const body = { gross_amount: n(f.gross_amount.value), status };
      [["retainage_pct", n(f.retainage_pct.value)], ["period_start", f.period_start.value], ["period_end", f.period_end.value], ["due_date", f.due_date.value],
        ["invoice_number", f.invoice_number.value.trim()], ["description", f.description.value.trim()]].forEach(([k, v]) => { if (v !== undefined && v !== "") body[k] = v; });
      try {
        const i = await api("/v1/jobs/" + S.jobId + "/invoices", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
        toast("Draw #" + i.draw_number + " " + i.status + " - net due " + money(i.net_amount)); e.target.reset(); f.retainage_pct.value = "10"; invPreview();
        await Promise.all([renderInvoices(), renderWip()]);
      } catch (err) { fail(err); }
    });
    $("#acctInvTable").addEventListener("click", async e => {
      const b = e.target.closest("button"); if (!b) return;
      try {
        if (b.dataset.invSt) {
          if (b.dataset.invSt === "void" && !confirm("Void this draw?")) return;
          const i = await patch("/v1/invoices/" + b.dataset.id, { status: b.dataset.invSt }); toast("Draw #" + i.draw_number + " marked " + i.status);
        } else if (b.dataset.invDel) {
          if (!confirm("Delete this draw?")) return;
          await api("/v1/invoices/" + b.dataset.invDel, { method: "DELETE" }); toast("Deleted");
        } else return;
        await Promise.all([renderInvoices(), renderWip()]);
        setTimeout(() => renderInvoices().catch(() => {}), 2500);      // QuickBooks auto-sync runs right after the change
      } catch (err) { fail(err); }
    });

    $("#acctScForm").addEventListener("submit", async e => {
      e.preventDefault();
      if (!S.jobId) return toast("Pick a job first", true);
      const f = e.target.elements, body = { csi_division: f.csi_division.value, name: f.name.value.trim(), cost_type: f.cost_type.value,
        budget_amount: n(f.budget_amount.value) || "0", company_template: f.company_template.checked };
      if (f.code.value.trim()) body.code = f.code.value.trim();
      if (f.notes.value.trim()) body.notes = f.notes.value.trim();
      try {
        const s = await api("/v1/jobs/" + S.jobId + "/subcodes", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
        toast("Sub-code " + s.code + " " + s.name + " added"); f.name.value = ""; f.code.value = ""; f.budget_amount.value = ""; f.notes.value = ""; renderSubcodes().catch(fail);
      } catch (err) { fail(err); }
    });
    $("#acctScTable").addEventListener("click", async e => {
      const b = e.target.closest("button"); if (!b) return;
      try {
        if (b.dataset.scEdit) { A.editSc = Number(b.dataset.scEdit); return renderSubcodes(); }
        if (b.dataset.scCancel) { A.editSc = null; return renderSubcodes(); }
        if (b.dataset.scSave) {
          const row = b.closest("tr"), body = {};
          $$("[data-f]", row).forEach(i => { body[i.dataset.f] = i.dataset.f === "budget_amount" ? (n(i.value) || "0") : i.value.trim(); });
          await patch("/v1/subcodes/" + b.dataset.scSave, body); A.editSc = null; toast("Sub-code saved");
        } else if (b.dataset.scDel) {
          if (!confirm("Delete this sub-code? Costs coded to it stay on the job (division only).")) return;
          await api("/v1/subcodes/" + b.dataset.scDel, { method: "DELETE" }); toast("Sub-code deleted");
        } else return;
        renderSubcodes().catch(fail);
      } catch (err) { fail(err); }
    });

    window.addEventListener("co:tab", ev => { if (ev.detail === "accounting") render(); });
    $("#jobSelect").addEventListener("change", () => { A.open.clear(); A.editSc = null; if (active()) render(); });
    window.addEventListener("co:signed-out", () => { A.open.clear(); A.wip = null; A.subcodes = []; });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire); else wire();
  window.CoAccounting = { render, showSub };
})();
