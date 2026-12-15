/* Phase 16 (v8.1.0): interactive cost-code entries (add / edit / delete your own materials under any division or sub-code).
   Phase 15 (v8.0.0): Accounting tab - Job Cost Ledger, Commitments (POs & Subs), Progress Billing & WIP, CSI Sub-Codes.
   Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, usd, download). Visible to owner / PM / bookkeeper
   (permission accounting.manage); every endpoint is also role-checked on the server. Colors come from themes.css. */
"use strict";
(function () {
  const JSONH = { "Content-Type": "application/json" };
  const PERM = "accounting.manage";
  const CT_LABEL = { material: "Material", labor: "Labor", subcontract: "Subcontract", equipment: "Equipment", other: "Other" };
  const SRC_TAG = { receipt: "approved", vendor_bill: "approved", sub_pay_app: "submitted", labor: "pending", commitment: "draft",
    subcontract: "draft", change_order: "autocsi", manual_entry: "approved" };
  const UNITS = ["EA", "SF", "LF", "CY", "TON", "HR", "DAY", "LS", "BF", "GAL", "BOX", "LOAD"];
  const ST_TAG = { approved: "approved", paid: "paid", pending: "pending", sent: "submitted", draft: "draft", open: "pending",
    closed: "closed", void: "rejected", active: "active", completed: "completed", submitted: "submitted", rejected: "rejected", flagged: "flagged" };
  const A = { sub: "ledger", ct: "", source: "", q: "", open: new Set(), subcodes: [], wip: null, editSc: null, ledger: null };
  const E = { id: null, kind: "actual", saving: false };
  const REC_TYPE = { receipt: "receipt", vendor_bill: "receipt", sub_pay_app: "draw", labor: "timesheet", subcontract: "subcontract", commitment: "commitment", manual_entry: "cost_entry" };
  const recAttrs = i => REC_TYPE[i.source] ? " data-dd-rec='" + REC_TYPE[i.source] + "' data-dd-id='" + i.ref_id + "' data-dd-job='" + S.jobId + "' tabindex='0' role='button' title='Show the details and documents for this record'" : "";
  const money = v => (typeof usd === "function" ? usd(v) : "$" + Number(v || 0).toFixed(2));
  const pct = v => (v == null ? "&ndash;" : Number(v).toFixed(1) + "%");
  const tag = (cls, txt) => "<span class='tag " + esc(cls || "") + "'>" + esc(txt) + "</span>";
  const n = v => { const s = String(v ?? "").replace(/[$,\s]/g, ""); return s === "" ? undefined : s; };
  const active = () => document.body.dataset.tab === "accounting";
  const allowed = () => S.me && can(PERM);
  const job = () => (S.jobs || []).find(j => String(j.id) === String(S.jobId));
  const kpi = (label, value, cls, dd) => "<div class='acct-kpi " + (cls || "") + "'" + (dd || "") + "><small>" + esc(label) + "</small><b>" + value + "</b></div>";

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

  const fmtQty = q => Number(q || 0).toLocaleString("en-US", { maximumFractionDigits: 4 });
  const qtyLine = i => fmtQty(i.quantity) + " " + esc(i.unit) + " &times; " + money(i.unit_cost) + " = <b>" + money(i.amount) + "</b>";
  const entryActs = i => "<td class='acts'><button type='button' class='ghost sm' data-edit-entry='" + i.entry_id + "'>Edit</button>" +
    "<button type='button' class='flag sm' data-del-entry='" + i.entry_id + "'>Delete</button></td>";

  function subcodeCards(d) {
    if (!d.sub_codes.length) return "";
    return "<div class='acct-scs'>" + d.sub_codes.map(x =>
      "<div class='acct-sccard'><div class='acct-schd'><b>" + esc(x.code) + "</b> " + esc(x.name) + "<small>" + esc(CT_LABEL[x.cost_type] || x.cost_type) +
      (x.entry_count ? " &middot; " + x.entry_count + " item" + (x.entry_count === 1 ? "" : "s") : "") + "</small></div>" +
      "<div class='acct-scnums'><span>Budget<b>" + money(x.budget) + "</b></span><span>Actual<b>" + money(x.actual) + "</b></span>" +
      "<span class='" + (x.variance < 0 ? "acct-neg" : "") + "'>Variance<b>" + money(x.variance) + "</b></span>" +
      (x.committed ? "<span>Committed<b>" + money(x.committed) + "</b></span>" : "") + "</div>" +
      "<button type='button' class='ghost sm' data-add-item='" + esc(d.csi_code) + "' data-sc='" + x.id + "'>+ Add Item</button></div>").join("") + "</div>";
  }

  function budgetTable(d) {
    const head = "<div class='acct-sec-h'><h4>Budget / Takeoff Items</h4><button type='button' class='ghost sm' data-add-item='" + esc(d.csi_code) + "' data-kind='budget'>+ Add Budget Item</button></div>";
    if (!d.budget_items.length) return head + "<p class='fine'>No takeoff lines yet. Add the materials you estimated for this division (qty &times; unit cost) and they add to its budget.</p>";
    return head + "<table class='costing list acct-items acct-budget'><tr><th>Item</th><th>Sub-code</th><th>Type</th><th>Qty &times; Unit @ Cost</th><th>Vendor</th><th class='num'>Total</th><th></th></tr>" +
      d.budget_items.map(i => "<tr><td class='div'>" + esc(i.description) + (i.notes ? "<small>" + esc(i.notes) + "</small>" : "") + "</td><td>" + esc(i.subcode || "") + "</td><td>" +
        esc(CT_LABEL[i.cost_type] || i.cost_type) + "</td><td>" + fmtQty(i.quantity) + " " + esc(i.unit) + " @ " + money(i.unit_cost) + "</td><td>" + esc(i.vendor_name || "") +
        "</td><td class='num'>" + money(i.amount) + "</td>" + entryActs(i) + "</tr>").join("") +
      "<tr class='total'><td colspan='5'>Takeoff total (added to division budget)</td><td class='num'>" + money(d.budget_items_total) + "</td><td></td></tr></table>";
  }

  function itemsTable(d) {
    const scHead = "<div class='acct-sec-h'><h4>Sub-Codes</h4><button type='button' class='ghost sm' data-add-sc='" + esc(d.csi_code) + "'>+ Sub-Code</button></div>";
    const actHead = "<div class='acct-sec-h'><h4>Actual Cost Entries</h4><button type='button' class='primary sm' data-add-item='" + esc(d.csi_code) + "'>+ Add Item</button></div>";
    const body = !d.items.length ? "<p class='fine'>No actual costs match. Use + Add Item to record materials you bought.</p>" :
      "<table class='costing list acct-items'><tr><th>Date</th><th>Source</th><th>Vendor / Worker</th><th>Description</th><th>Sub-code</th><th>Type</th><th>Status</th><th class='num'>Amount</th><th class='num'>Retainage</th><th></th></tr>" +
      d.items.map(i => {
        const man = i.source === "manual_entry";
        return "<tr class='acct-b-" + esc(i.bucket) + "'" + recAttrs(i) + "><td>" + esc(i.date || "") + "</td><td>" + tag(SRC_TAG[i.source], i.source_label) + "</td><td>" + esc(i.vendor_or_worker) +
          "</td><td class='div'>" + esc(i.description) + (man ? "<small>" + qtyLine(i) + (i.invoice_number ? " &middot; Inv/Rcpt # " + esc(i.invoice_number) : "") + (i.notes ? " &middot; " + esc(i.notes) : "") + "</small>" : "") +
          "</td><td>" + esc(i.subcode || "") + "</td><td>" + esc(CT_LABEL[i.cost_type] || i.cost_type) + "</td><td>" + tag(ST_TAG[i.status], i.status) +
          "</td><td class='num'>" + money(i.amount) + "</td><td class='num'>" + (i.retainage ? money(i.retainage) : "") + "</td>" + (man ? entryActs(i) : "<td></td>") + "</tr>";
      }).join("") + "</table>";
    return scHead + (subcodeCards(d) || "<p class='fine'>No sub-codes yet. Break this division into your own line items (e.g. Subfloor, Framing, Trim) with + Sub-Code.</p>") + budgetTable(d) + actHead + body;
  }

  async function renderLedger() {
    const t = $("#acctLedgerTable");
    if (!S.jobId) { t.innerHTML = "<tr><td class='empty'>Pick a job first.</td></tr>"; $("#acctKpis").innerHTML = ""; return; }
    const [L, wip] = await Promise.all([api("/v1/jobs/" + S.jobId + "/accounting/ledger" + ledgerQuery()),
      api("/v1/jobs/" + S.jobId + "/accounting/wip").catch(() => null)]);
    A.ledger = L;
    const s = L.summary;
    const src = $("#acctSource");
    if (src.options.length <= 1) src.innerHTML = "<option value=''>All sources</option>" + L.sources.map(x => "<option value='" + esc(x.key) + "'>" + esc(x.label) + "</option>").join("");
    $("#acctKpis").innerHTML = kpi("Revised Budget", money(s.revised_budget), "", ddAttrs("l_budget")) + kpi("Committed", money(s.committed), "", ddAttrs("l_committed")) + kpi("Actual Cost", money(s.actual), "", ddAttrs("l_actual")) +
      kpi("Remaining", money(s.remaining_budget), s.remaining_budget < 0 ? "bad" : "", ddAttrs("l_remaining")) + kpi("Projected Final", money(s.projected_final_cost), s.projected_variance < 0 ? "bad" : "ok") +
      kpi("Retainage Held", money(s.retainage_held)) + kpi("Pending (not in actual)", money(s.pending), "", ddAttrs("l_pending")) +
      (wip ? kpi("Earned Revenue (WIP)", money(wip.earned_revenue)) + kpi("Est. Gross Profit", money(wip.estimated_gross_profit) + " <small>" + pct(wip.gross_margin_pct) + "</small>", wip.estimated_gross_profit < 0 ? "bad" : "ok") : "");
    const ct = s.cost_types, tot = Object.values(ct).reduce((a, b) => a + (b.actual || 0), 0) || 1;
    $("#acctCtBar").innerHTML = "<div class='acct-bar'>" + Object.keys(CT_LABEL).map(k => ct[k].actual > 0 ?
      "<i class='acct-ct-" + k + "' style='width:" + (ct[k].actual / tot * 100).toFixed(2) + "%' title='" + CT_LABEL[k] + "'></i>" : "").join("") + "</div>" +
      "<div class='acct-legend'>" + Object.keys(CT_LABEL).map(k => "<span><i class='acct-ct-" + k + "'></i>" + CT_LABEL[k] + " " + money(ct[k].actual) +
      (ct[k].committed ? " <small>(committed " + money(ct[k].committed) + ")</small>" : "") + "</span>").join("") + "</div>";
    const head = "<tr><th>CSI Division</th><th>Budget</th><th>Committed</th><th>Actual</th><th>Remaining</th><th>Projected</th><th>% Spent</th><th>Items</th></tr>";
    const rows = L.divisions.map(d => {
      const open = A.open.has(d.csi_code) || !!(A.q || A.source);
      return "<tr class='acct-div" + (open ? " open" : "") + "' data-div='" + esc(d.csi_code) + "' tabindex='0' role='button' aria-expanded='" + open + "'>" +
        "<td class='div'><span class='acct-caret'>&#9656;</span> " + esc(d.label) + (d.approved_changes ? "<small>incl. " + money(d.approved_changes) + " approved COs</small>" : "") +
        (d.manual_budget ? "<small>incl. " + money(d.manual_budget) + " takeoff items</small>" : "") +
        "<span class='acct-rowacts'><button type='button' class='primary sm' data-add-item='" + esc(d.csi_code) + "'>+ Add Item</button>" +
        "<button type='button' class='ghost sm' data-add-sc='" + esc(d.csi_code) + "'>+ Sub-Code</button></span></td>" +
        "<td" + ddAttrs("l_budget", d.csi_code) + ">" + money(d.revised_budget) + "</td><td" + ddAttrs("l_committed", d.csi_code) + ">" + money(d.committed) + "</td><td" + ddAttrs("l_actual", d.csi_code) + ">" + money(d.actual) + "</td>" +
        "<td class='" + (d.remaining < 0 ? "acct-neg" : "") + "'" + ddAttrs("l_remaining", d.csi_code) + ">" + money(d.remaining) + "</td><td class='" + (d.variance < 0 ? "acct-neg" : "") + "'>" + money(d.projected_final_cost) + "</td>" +
        "<td>" + tag(d.alert, pct(d.percent_spent)) + "</td><td>" + (d.item_count + d.budget_item_count) + "</td></tr>" +
        (open ? "<tr class='acct-detail'><td colspan='8'>" + itemsTable(d) + "</td></tr>" : "");
    }).join("");
    t.innerHTML = head + (rows || "<tr><td colspan='8' class='empty'>No costs on this job yet" + (A.ct || A.q || A.source ? " for this filter" : "") + ". Tap <b>+ Add Material / Cost</b> to start your own line items.</td></tr>") +
      "<tr class='total'><td>Total</td><td" + ddAttrs("l_budget") + ">" + money(s.revised_budget) + "</td><td" + ddAttrs("l_committed") + ">" + money(s.committed) + "</td><td" + ddAttrs("l_actual") + ">" + money(s.actual) + "</td><td" + ddAttrs("l_remaining") + ">" + money(s.remaining_budget) +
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
    const [rows, , pcos] = await Promise.all([api("/v1/jobs/" + S.jobId + "/commitments"), loadSubcodes(),
      api("/v1/commitment-change-orders?job_id=" + S.jobId).catch(() => [])]);
    const T = { o: 0, c: 0, r: 0, b: 0, h: 0, m: 0 };
    rows.filter(x => x.status === "open" || x.status === "closed").forEach(x => { T.o += x.original_amount; T.c += x.approved_co_amount; T.r += x.revised_amount; T.b += x.billed_to_date; T.h += x.retainage_held; T.m += x.remaining_commitment; });
    t.innerHTML = "<tr><th>Commitment</th><th>Division</th><th>Original</th><th>Change Orders</th><th>Revised</th><th>Billed</th><th>Retainage Held</th><th>Remaining</th><th>Status</th><th></th></tr>" +
      (rows.map(x => "<tr><td class='div' data-dd-rec='commitment' data-dd-id='" + x.id + "' data-dd-job='" + S.jobId + "' tabindex='0' role='button' title='Show the details and documents for this record'><b>" + esc(x.number) + "</b> " + esc(x.vendor_name) + "<small>" + esc(x.kind_label) + " &middot; " + esc(CT_LABEL[x.cost_type] || x.cost_type) +
        (x.subcode ? " &middot; " + esc(x.subcode) : "") + (x.description ? " &middot; " + esc(x.description) : "") + "</small></td><td>" + esc(x.csi_division) +
        "</td><td>" + money(x.original_amount) + "</td><td>" + money(x.approved_co_amount) + coLogNote(x) + "</td><td>" + money(x.revised_amount) + "</td><td>" + money(x.billed_to_date) +
        "<small>" + pct(x.percent_billed) + "</small></td><td>" + money(x.retainage_held) + "<small>" + x.retainage_pct + "%</small></td><td>" + money(x.remaining_commitment) +
        "</td><td>" + tag(ST_TAG[x.status], x.status) + "</td><td class='acts'>" +
        (x.status !== "void" ? "<button type='button' class='ghost sm' data-cmt-co='" + x.id + "' title='Add a numbered PO change order (pending until approved)'>+ Change</button>" : "") +
        "<button type='button' class='ghost sm' data-cmt-bill='" + x.id + "'>Update billed</button>" +
        "<button type='button' class='ghost sm' data-cmt-pdf='" + x.id + "' title='" + (x.kind === "subcontract" ? "Subcontract for the sub to sign" : "Purchase order for the vendor") + "'>PDF</button>" +
        (x.status !== "closed" ? "<button type='button' class='ghost sm' data-cmt-st='closed' data-id='" + x.id + "'>Close</button>" : "<button type='button' class='ghost sm' data-cmt-st='open' data-id='" + x.id + "'>Reopen</button>") +
        (x.status !== "void" ? "<button type='button' class='flag sm' data-cmt-st='void' data-id='" + x.id + "'>Void</button>" : "<button type='button' class='flag sm' data-cmt-del='" + x.id + "'>Delete</button>") +
        "</td></tr>").join("") || "<tr><td colspan='10' class='empty'>No POs or subcontracts on this job yet.</td></tr>") +
      (rows.length ? "<tr class='total'><td>Total (open + closed)</td><td></td><td>" + money(T.o) + "</td><td>" + money(T.c) + "</td><td>" + money(T.r) + "</td><td>" + money(T.b) +
        "</td><td>" + money(T.h) + "</td><td>" + money(T.m) + "</td><td></td><td></td></tr>" : "");
    renderPcos(rows, pcos || []);
  }

  /* v8.28.0: PO / commitment change-order log - committed cost is calculated from approved PCOs, not typed */
  function coLogNote(x) {
    if (!x.co_log_count && !x.co_typed_before_log) return "";
    return "<small>" + (x.co_log_count ? "<span>" + x.co_log_count + "</span> <span>in the PCO log</span>" + (x.co_log_pending ? " &middot; <span>" + x.co_log_pending + "</span> <span>pending</span>" : "") : "") +
      (x.co_typed_before_log ? (x.co_log_count ? " &middot; " : "") + "<span>" + money(x.co_typed_before_log) + "</span> <span>typed before the log</span>" : "") + "</small>";
  }
  function renderPcos(rows, pcos) {
    let box = $("#acctPcoBox");
    if (!box) {
      box = document.createElement("div"); box.id = "acctPcoBox"; box.className = "pco-box";
      const t = $("#acctCmtTable"); (t.closest(".tablewrap") || t).insertAdjacentElement("afterend", box);
    }
    const by = {}; rows.forEach(r => { by[r.id] = r; });
    box.innerHTML = "<h4>PO change orders</h4><p class='hint'>Each change to a PO or subcontract commitment gets a number (PCO-001...). Approving one adds it to committed cost; voiding takes it back out. Nothing is deleted.</p>" +
      "<table class='grid'><tr><th>PCO</th><th>Commitment</th><th>Description</th><th>Amount</th><th>Committed after</th><th>Status</th><th></th></tr>" +
      (pcos.map(c => { const cm = by[c.commitment_id] || {}; return "<tr><td><b>" + esc(c.label) + "</b><small>" + esc((c.created_by || "") + " " + (c.created_at || "").slice(0, 10)) + "</small></td><td>" +
        esc((cm.number || "") + " " + (cm.vendor_name || "")) + "</td><td>" + esc(c.description) + (c.void_note ? "<small><span>Void note</span>: " + esc(c.void_note) + "</small>" : "") + "</td><td>" + money(c.amount) +
        "</td><td>" + (c.status === "approved" ? money(c.committed_after) : "") + "</td><td>" + tag(c.status === "approved" ? "approved" : c.status === "void" ? "flagged" : "pending", c.status) + "</td><td class='acts'>" +
        (c.status === "pending" ? "<button type='button' class='sm' data-pco-ok='" + c.id + "'>Approve</button>" : "") +
        (c.status !== "void" ? "<button type='button' class='flag sm' data-pco-void='" + c.id + "'>Void</button>" : "") + "</td></tr>"; }).join("") ||
        "<tr><td colspan='7' class='empty'>No PO change orders on this job yet. Use + Change on a commitment.</td></tr>") + "</table>";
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
        (r.ms_tax_applies ? " &middot; MS tax " + money(r.ms_contractors_tax) + " (x1.0362694)" : "") + "</small></td><td" + ddAttrs("contract_original", "", r.job_id) + ">" + money(r.original_contract) + "</td><td" + ddAttrs("contract_cos", "", r.job_id) + ">" + money(r.approved_change_orders) +
        "</td><td" + ddAttrs("contract_pretax", "", r.job_id) + ">" + money(r.revised_contract) + "</td><td" + ddAttrs("l_budget", "", r.job_id) + ">" + money(r.revised_budget) + "</td><td" + ddAttrs("l_committed", "", r.job_id) + ">" + money(r.committed) + "</td><td" + ddAttrs("l_actual", "", r.job_id) + ">" + money(r.actual_cost) + "</td><td>" + money(r.projected_final_cost) +
        "</td><td class='" + (r.estimated_gross_profit < 0 ? "acct-neg" : "") + "'>" + money(r.estimated_gross_profit) + "</td><td>" + pct(r.gross_margin_pct) + "</td><td>" + pct(r.percent_complete) +
        "</td><td>" + money(r.earned_revenue) + "</td><td" + ddAttrs("billed", "", r.job_id) + ">" + money(r.billed_to_date) + "</td><td" + ddAttrs("retainage_receivable", "", r.job_id) + ">" + money(r.retainage_receivable) + "</td><td" + ddAttrs("collected", "", r.job_id) + ">" + money(r.collected_to_date) +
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

  /* ---------------- 5. Add / edit cost-code items (Phase 16) ---------------- */
  const numIn = (v, dflt) => { const t = String(v ?? "").replace(/[$,\s]/g, ""); if (t === "") return dflt; const x = Number(t); return Number.isFinite(x) && x >= 0 ? x : null; };
  const calcTotal = (q, u) => Math.round((q * u + Number.EPSILON) * 100) / 100;
  const ef = () => $("#acctEntryForm").elements;

  function setKind(k) {
    E.kind = k;
    $$("#acctEntryDlg [data-kind]").forEach(b => { const on = b.dataset.kind === k; b.classList.toggle("active", on); b.setAttribute("aria-pressed", on); });
    $("#acctEntryHint").textContent = k === "budget" ? "Budget / takeoff: adds to this division's budget. It is an estimate, not money spent." : "Actual cost: money spent. Rolls into actual cost, variance, WIP and the ledger CSV.";
  }

  function fillSubs(div, sel) {
    const subs = A.subcodes.filter(x => x.csi_division === div);
    ef().sub_code_id.innerHTML = "<option value=''>&mdash; none (division level) &mdash;</option>" +
      subs.map(x => "<option value='" + x.id + "'>" + esc(x.code + " " + x.name) + "</option>").join("") + "<option value='__new'>+ New Sub-Code&hellip;</option>";
    ef().sub_code_id.value = sel && subs.some(x => x.id === Number(sel)) ? String(sel) : "";
    $("#aeNewScRow").hidden = true;
  }

  function updateTotal() {
    const f = ef(), q = numIn(f.quantity.value, 1), u = numIn(f.unit_cost.value, 0);
    $("#aeTotal").textContent = q == null || u == null ? "--" : money(calcTotal(q, u));
  }

  async function openEntry(o = {}) {
    if (!S.jobId) return toast("Pick a job first", true);
    try { await loadSubcodes(); } catch (e) { return fail(e); }
    const en = o.entry || null, f = ef();
    E.id = en ? en.entry_id : null;
    $("#acctEntryTitle").textContent = en ? "Edit Item" : "Add Material / Cost";
    $("#aeAgain").hidden = !!en;
    setKind(en ? en.entry_kind : (o.kind || "actual"));
    const div = en ? en.csi_division : (o.div || (S.codes[0] || {}).code || "01");
    f.division_code.innerHTML = csiOptions(div);
    f.division_code.value = div;
    fillSubs(div, en ? en.subcode_id : o.sc);
    f.cost_type.value = en ? en.cost_type : "material";
    f.description.value = en ? en.description : "";
    f.quantity.value = en ? en.quantity : "1";
    f.unit.innerHTML = UNITS.concat(en && !UNITS.includes(en.unit) ? [en.unit] : []).map(u => "<option>" + esc(u) + "</option>").join("");
    f.unit.value = en ? en.unit : "EA";
    f.unit_cost.value = en ? en.unit_cost : "";
    f.vendor_name.value = en ? (en.vendor_name || "") : "";
    f.entry_date.value = en ? (en.date || today()) : today();
    f.invoice_number.value = en ? (en.invoice_number || "") : "";
    f.notes.value = en ? (en.notes || "") : "";
    updateTotal();
    const dlg = $("#acctEntryDlg");
    if (!dlg.open) dlg.showModal();
    setTimeout(() => f.description.focus(), 30);
  }

  async function afterChange() {
    A.wip = null;
    await Promise.all([renderLedger(), A.sub === "billing" ? renderWip() : null]);
  }

  async function saveEntry(again) {
    if (E.saving) return;
    const f = ef(), desc = f.description.value.trim(), q = numIn(f.quantity.value, 1), u = numIn(f.unit_cost.value, 0);
    if (!desc) { toast("Description is required", true); f.description.focus(); return; }
    if (q == null) { toast("Quantity must be a number (0 or more)", true); f.quantity.focus(); return; }
    if (u == null) { toast("Unit cost must be a dollar amount (0 or more)", true); f.unit_cost.focus(); return; }
    if (f.sub_code_id.value === "__new") { toast("Create the new sub-code first, or pick one", true); return; }
    const body = { entry_kind: E.kind, division_code: f.division_code.value, sub_code_id: f.sub_code_id.value ? Number(f.sub_code_id.value) : null,
      cost_type: f.cost_type.value, description: desc, quantity: q, unit: f.unit.value, unit_cost: u, vendor_name: f.vendor_name.value.trim(),
      invoice_number: f.invoice_number.value.trim(), notes: f.notes.value.trim() };
    if (f.entry_date.value) body.entry_date = f.entry_date.value;
    E.saving = true;
    $$("#acctEntryForm button").forEach(b => (b.disabled = true));
    try {
      const r = E.id ? await patch("/v1/accounting/cost-entries/" + E.id, body)
        : await api("/v1/accounting/jobs/" + S.jobId + "/cost-entries", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
      A.open.add(r.division_code);
      toast((E.id ? "Updated " : "Added ") + r.description + " - " + money(r.total_cost) + (r.entry_kind === "budget" ? " (budget)" : ""));
      if (again && !E.id) {
        f.description.value = ""; f.quantity.value = "1"; f.unit_cost.value = ""; f.invoice_number.value = ""; f.notes.value = ""; updateTotal(); f.description.focus();
      } else $("#acctEntryDlg").close();
      await afterChange();
    } catch (err) { fail(err); }
    finally { E.saving = false; $$("#acctEntryForm button").forEach(b => (b.disabled = false)); }
  }

  async function createInlineSubcode() {
    const f = ef(), name = $("#aeNewScName").value.trim();
    if (!name) { toast("Name the new sub-code (e.g. Subfloor)", true); return; }
    try {
      const sc = await api("/v1/jobs/" + S.jobId + "/subcodes", { method: "POST", headers: JSONH,
        body: JSON.stringify({ csi_division: f.division_code.value, name, cost_type: f.cost_type.value }) });
      await loadSubcodes();
      fillSubs(f.division_code.value, sc.id);
      $("#aeNewScName").value = "";
      toast("Sub-code " + sc.code + " " + sc.name + " added");
    } catch (err) { fail(err); }
  }

  function openSubcode(div) {
    if (!S.jobId) return toast("Pick a job first", true);
    const f = $("#acctScDlgForm").elements;
    f.csi_division.innerHTML = csiOptions(div); f.csi_division.value = div;
    f.name.value = ""; f.code.value = ""; f.budget_amount.value = ""; f.cost_type.value = "material";
    $("#acctScDlg").showModal();
    setTimeout(() => f.name.focus(), 30);
  }

  async function saveSubcode() {
    const f = $("#acctScDlgForm").elements, name = f.name.value.trim();
    if (!name) { toast("Name is required (e.g. Subfloor)", true); f.name.focus(); return; }
    const body = { csi_division: f.csi_division.value, name, cost_type: f.cost_type.value, budget_amount: n(f.budget_amount.value) || "0" };
    if (f.code.value.trim()) body.code = f.code.value.trim();
    try {
      const sc = await api("/v1/jobs/" + S.jobId + "/subcodes", { method: "POST", headers: JSONH, body: JSON.stringify(body) });
      $("#acctScDlg").close();
      A.open.add(sc.csi_division);
      toast("Sub-code " + sc.code + " " + sc.name + " added");
      await loadSubcodes();
      await afterChange();
    } catch (err) { fail(err); }
  }

  function findEntry(id) {
    const L = A.ledger; if (!L) return null;
    for (const d of L.divisions) for (const i of [...d.items, ...d.budget_items]) if (i.source === "manual_entry" && i.entry_id === id) return i;
    return null;
  }

  async function ledgerAction(b) {
    const d = b.dataset;
    if (d.addItem !== undefined) return openEntry({ div: d.addItem, sc: d.sc ? Number(d.sc) : null, kind: d.kind });
    if (d.addSc !== undefined) return openSubcode(d.addSc);
    if (d.editEntry) { const it = findEntry(Number(d.editEntry)); if (it) return openEntry({ entry: it }); return toast("Refresh the ledger and try again", true); }
    if (d.delEntry) {
      const it = findEntry(Number(d.delEntry));
      if (!confirm("Delete " + (it ? "'" + it.description + "' (" + money(it.amount) + ")" : "this item") + "? This updates the budget / actuals and WIP.")) return;
      try { await api("/v1/accounting/cost-entries/" + d.delEntry, { method: "DELETE" }); toast("Item deleted"); await afterChange(); } catch (e) { fail(e); }
    }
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
    $("#acctLedgerTable").addEventListener("click", e => {
      const b = e.target.closest("button");
      if (b) { e.stopPropagation(); ledgerAction(b).catch(fail); return; }          // buttons never toggle the division row
      const r = e.target.closest("tr.acct-div"); if (r) toggleDiv(r.dataset.div);
    });
    $("#acctLedgerTable").addEventListener("keydown", e => {
      if (e.target.closest("button")) return;
      const r = e.target.closest("tr.acct-div"); if (r && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); toggleDiv(r.dataset.div); }
    });
    $("#acctAddEntry").addEventListener("click", () => openEntry({ div: [...A.open][0] }).catch(fail));
    $$("#acctEntryDlg [data-kind]").forEach(b => b.addEventListener("click", () => setKind(b.dataset.kind)));
    $("#acctEntryForm").addEventListener("input", updateTotal);
    $("#acctEntryForm").addEventListener("submit", e => { e.preventDefault(); saveEntry(false); });
    $("#aeAgain").addEventListener("click", () => saveEntry(true));
    $("#aeCancel").addEventListener("click", () => $("#acctEntryDlg").close());
    ef().division_code.addEventListener("change", e => fillSubs(e.target.value, ""));
    ef().sub_code_id.addEventListener("change", e => { const nw = e.target.value === "__new"; $("#aeNewScRow").hidden = !nw; if (nw) $("#aeNewScName").focus(); });
    $("#aeNewScBtn").addEventListener("click", () => createInlineSubcode());
    $("#aeNewScName").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); createInlineSubcode(); } });
    $("#acctScDlgForm").addEventListener("submit", e => { e.preventDefault(); saveSubcode(); });
    $("#aScCancel").addEventListener("click", () => $("#acctScDlg").close());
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
    document.addEventListener("click", async e => {
      const b = e.target.closest("#acctPcoBox button"); if (!b) return;
      try {
        if (b.dataset.pcoOk) {
          if (!confirm("Approve this PO change order? Its amount is added to committed cost.")) return;
          await api("/v1/commitment-change-orders/" + b.dataset.pcoOk + "/approve", { method: "POST" }); toast("PO change order approved");
        } else if (b.dataset.pcoVoid) {
          const note = prompt("Void this PO change order? An approved one is taken back out of committed cost. Reason (optional):");
          if (note == null) return;
          await api("/v1/commitment-change-orders/" + b.dataset.pcoVoid + "/void", { method: "POST", headers: JSONH, body: JSON.stringify({ note: note || null }) }); toast("PO change order voided");
        } else return;
        renderCommitments().catch(fail);
      } catch (err) { fail(err); }
    });
    $("#acctCmtTable").addEventListener("click", async e => {
      const b = e.target.closest("button"); if (!b) return;
      if (b.dataset.cmtCo) {
        const amt = prompt("PO change order amount ($) - use a minus sign for a deduct"); if (amt == null || n(amt) === undefined) return;
        const desc = prompt("What changed?"); if (!desc) return;
        try {
          const c = await api("/v1/commitments/" + b.dataset.cmtCo + "/change-orders", { method: "POST", headers: JSONH, body: JSON.stringify({ amount: n(amt), description: desc }) });
          toast(c.label + " added (pending approval)"); renderCommitments().catch(fail);
        } catch (err) { fail(err); }
        return;
      }
      if (b.dataset.cmtPdf) {
        const w = window.open("", "_blank");
        try { const res = await api("/v1/commitments/" + b.dataset.cmtPdf + "/pdf"); const url = URL.createObjectURL(await res.blob()); if (w) w.location = url; else window.location = url; }
        catch (err) { if (w) w.close(); fail(err); }
        return;
      }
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
  window.CoAccounting = { render, showSub, openEntry, openSubcode };
})();
