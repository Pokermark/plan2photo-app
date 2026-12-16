/* Phase 17 (v8.2.0): Estimating & branded Calhoun & Co proposals. v8.8.0: now the top-level Estimating tab (next to Plan Room),
   with Estimates & Proposals and Import Estimate sub-views (it used to live under Accounting).
   Estimate list, estimate workspace (header, markups, MS contractor's tax, scope / exclusions / terms), CSI division
   takeoff lines, branded PDF proposal, Mark Sent / Approved and Convert to Live Job Budget.
   Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, usd, download, loadRefs). Everything lives inside this
   IIFE so it declares nothing at the top level (no const / let / class collisions with the other scripts).
   Visible to owner / PM / superintendent / bookkeeper (estimates.manage); converting an estimate into a live job needs
   estimates.convert (owner / PM / bookkeeper). Every endpoint is also role-checked on the server. */
"use strict";
(function () {
  var JSONH = { "Content-Type": "application/json" };
  var PERM = "estimates.manage";
  var CT = { material: "Material", labor: "Labor", subcontract: "Subcontract", equipment: "Equipment", allowance: "Allowance", other: "Other" };
  var ST_TAG = { draft: "draft", sent: "submitted", approved: "approved", declined: "rejected", converted: "paid" };
  var ST_LABEL = { draft: "Draft", sent: "Sent", approved: "Approved", declined: "Declined", converted: "Converted" };
  var MS_RATE = 0.0362694;
  var X = { list: [], cur: null, ctype: null, lineId: null, saving: false, filter: "" };

  function money(v) { return typeof usd === "function" ? usd(Number(v || 0)) : "$" + Number(v || 0).toFixed(2); }
  function tag(cls, txt) { return "<span class='tag " + esc(cls || "") + "'>" + esc(txt) + "</span>"; }
  function num(v) { var s = String(v == null ? "" : v).replace(/[$,%\s]/g, ""); return s === "" ? null : Number(s); }
  function r2(v) { var c = Math.round(Math.abs(v) * 100 + 1e-7) / 100; return v < 0 ? -c : c; }
  function allowed() { return S.me && can(PERM); }
  function tabOn() { return document.body.dataset.tab === "estimating"; }
  function canConvert() { return S.me && can("estimates.convert"); }
  function showSub(name) {
    $$("[data-est-sub]").forEach(function (b) { var on = b.dataset.estSub === name; b.classList.toggle("active", on); b.setAttribute("aria-selected", on ? "true" : "false"); });
    $$("[data-est-pane]").forEach(function (p) { p.hidden = p.dataset.estPane !== name; });
    if (name === "import") impTargets();
  }
  function kpi(label, value, cls) { return "<div class='acct-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>"; }
  function ctypeTag(t) { if (t !== "commercial" && t !== "residential") return tag("flagged", "Type not chosen"); return tag(t === "commercial" ? "pending" : "draft", t === "commercial" ? "Commercial" : "Residential"); }
  function divLabel(code) { var c = (S.codes || []).find(function (x) { return x.code === code; }); return c ? c.label : code; }
  function patchJson(path, body) { return api(path, { method: "PATCH", headers: JSONH, body: JSON.stringify(body) }); }
  function postJson(path, body) { return api(path, { method: "POST", headers: JSONH, body: JSON.stringify(body || {}) }); }

  /* ---------------- pricing (mirrors backend/services/estimating.py; the server total is authoritative) ---------------- */
  function pricing(lines, h) {
    var direct = 0, allow = 0;
    (lines || []).forEach(function (l) { direct += Number(l.line_cost || 0); if (l.is_allowance) allow += Number(l.line_cost || 0); });
    direct = r2(direct); allow = r2(allow);
    var oh = r2(direct * (h.overhead_pct || 0) / 100);
    var pr = r2((direct + oh) * (h.profit_pct || 0) / 100);
    var cg = r2(direct * (h.contingency_pct || 0) / 100);
    var pre = r2(direct + oh + pr + cg);
    var applies = h.contract_type === "commercial" && pre > 10000 && !!h.ms_tax_enabled;  /* blank type: no tax, and saving is blocked */
    var tax = applies ? r2(pre * MS_RATE) : 0;
    return { direct_cost: direct, allowances_total: allow, overhead_amount: oh, profit_amount: pr, contingency_amount: cg,
      pre_tax_total: pre, ms_tax_applies: applies, ms_contractor_tax: tax, grand_total: r2(pre + tax),
      overhead_pct: h.overhead_pct || 0, profit_pct: h.profit_pct || 0, contingency_pct: h.contingency_pct || 0 };
  }

  function formHeader() {
    var f = $("#estHdrForm");
    return { contract_type: X.ctype, overhead_pct: num(f.overhead_pct.value) || 0, profit_pct: num(f.profit_pct.value) || 0,
      contingency_pct: num(f.contingency_pct.value) || 0, ms_tax_enabled: f.ms_tax_enabled.checked };
  }

  function renderKpis() {
    var p = pricing(X.cur ? X.cur.lines : [], formHeader());
    var taxLbl = !X.ctype ? "<span class='est-na'>Choose a contract type</span>" : p.ms_tax_applies ? money(p.ms_contractor_tax) : "<span class='est-na'>N/A</span>";
    $("#estKpis").innerHTML = kpi("Direct Cost", money(p.direct_cost)) +
      (p.allowances_total ? kpi("Allowances", money(p.allowances_total)) : "") +
      kpi("Overhead " + p.overhead_pct + "%", money(p.overhead_amount)) + kpi("Profit " + p.profit_pct + "%", money(p.profit_amount)) +
      (p.contingency_pct ? kpi("Contingency " + p.contingency_pct + "%", money(p.contingency_amount)) : "") +
      kpi("Pre-Tax Total", money(p.pre_tax_total)) + kpi("MS Contractor's Tax 3.62694%", taxLbl) +
      kpi("Grand Total", money(p.grand_total), "ok est-grand");
  }

  /* ---------------- list ---------------- */
  async function renderList() {
    var q = X.filter ? "?status=" + encodeURIComponent(X.filter) : "";
    X.list = await api("/v1/estimates" + q);
    var el = $("#estList");
    if (!X.list.length) { el.innerHTML = "<p class='fine'>No estimates yet. Tap <b>+ New Estimate</b> to price your first bid.</p>"; return; }
    el.innerHTML = X.list.map(function (e) {
      return "<button type='button' class='est-card' data-open-est='" + e.id + "'><span class='est-card-h'><b>" + esc(e.estimate_number) + "</b> " +
        tag(ST_TAG[e.status] || "draft", ST_LABEL[e.status] || e.status) + " " + ctypeTag(e.contract_type) + "</span>" +
        "<span class='est-card-t'>" + esc(e.title) + "</span><small>" + esc(e.client_name || "No client yet") +
        (e.project_address ? " &middot; " + esc(e.project_address) : "") + "</small>" +
        "<span class='est-card-n'><small>" + e.line_count + " line" + (e.line_count === 1 ? "" : "s") + (e.pricing.ms_tax_applies ? " &middot; incl. MS tax" : "") +
        "</small><b>" + money(e.grand_total) + "</b></span></button>";
    }).join("");
  }

  function showList() {
    X.cur = null;
    $("#estWork").hidden = true; $("#estListPanel").hidden = false;
    renderList().then(impTargets).catch(fail);
  }

  /* ---------------- workspace ---------------- */
  function jobOptions(sel) {
    var opts = "<option value=''>&mdash; New prospect (creates a job on convert) &mdash;</option>" + (S.jobs || []).map(function (j) {
      return "<option value='" + j.id + "'>" + esc(j.job_number) + " - " + esc(j.name) + "</option>";
    }).join("");
    $("#estJobSel").innerHTML = opts; $("#estJobSel").value = sel ? String(sel) : "";
  }

  function setCtype(t) {
    X.ctype = (t === "residential" || t === "commercial") ? t : null;   /* v8.55.0: never assumed */
    $$("[data-ctype]").forEach(function (b) { var on = b.dataset.ctype === X.ctype; b.classList.toggle("active", on); b.setAttribute("aria-pressed", on); });
    renderKpis();
  }

  function fillForm(e) {
    var f = $("#estHdrForm");
    ["title", "estimate_number", "client_name", "client_email", "client_phone", "project_address", "scope_summary", "exclusions", "payment_terms", "notes", "valid_until"]
      .forEach(function (k) { f[k].value = e && e[k] != null ? e[k] : ""; });
    f.overhead_pct.value = e ? e.overhead_pct : 10; f.profit_pct.value = e ? e.profit_pct : 10; f.contingency_pct.value = e ? e.contingency_pct : 0;
    f.ms_tax_enabled.checked = e ? !!e.ms_tax_enabled : true;
    f.status.value = e ? e.status : "draft";
    f.status.disabled = !!(e && e.status === "converted");
    if (!e) { var d = new Date(); d.setDate(d.getDate() + 30); f.valid_until.value = d.toISOString().slice(0, 10); }
    jobOptions(e ? e.job_id : "");
    setCtype(e ? e.contract_type : null);
  }

  function renderHead() {
    var e = X.cur;
    $("#estWorkTitle").textContent = e ? e.estimate_number + " \u00b7 " + e.title : "New Estimate";
    $("#estWorkTags").innerHTML = e ? tag(ST_TAG[e.status] || "draft", ST_LABEL[e.status] || e.status) + " " + ctypeTag(e.contract_type) +
      (e.converted_job_id ? " <button type='button' class='ghost sm' data-goto-job='" + e.converted_job_id + "'>Open live job &rsaquo;</button>" : "") : "";
    var has = !!e, done = has && e.status === "converted";
    ["#estPdf", "#estDelete"].forEach(function (s) { $(s).disabled = !has; });
    $("#estSent").disabled = !has || done || e.status === "sent";
    $("#estApproved").disabled = !has || done || e.status === "approved";
    $("#estConvert").disabled = !has || done || e.status === "declined" || !e.lines.length;
    $("#estSave").textContent = has ? "Save Estimate" : "Create Estimate";
    $("#estLinesWrap").hidden = !has;
  }

  function renderLines() {
    var e = X.cur, t = $("#estLines");
    if (!e) { t.innerHTML = ""; return; }
    if (!e.lines.length) {
      t.innerHTML = "<tr><td class='fine'>No takeoff lines yet. Tap <b>+ Add Line</b>, or <b>Import from Current Job</b> to pull the selected job's budget and takeoff items.</td></tr>";
      return;
    }
    var groups = {};
    e.lines.forEach(function (l) { (groups[l.csi_division] = groups[l.csi_division] || []).push(l); });
    var html = "<tr><th>Item</th><th>Type</th><th>Qty &times; Unit @ Cost</th><th>Vendor</th><th class='num'>Line Total</th><th></th></tr>";
    Object.keys(groups).sort().forEach(function (code) {
      var rows = groups[code], sub = r2(rows.reduce(function (a, l) { return a + Number(l.line_cost || 0); }, 0));
      html += "<tr class='est-divrow'><td colspan='4'><b>" + esc(divLabel(code)) + "</b> <small>" + rows.length + " line" + (rows.length === 1 ? "" : "s") +
        "</small></td><td class='num'><b>" + money(sub) + "</b></td><td class='acts'><button type='button' class='ghost sm' data-add-line='" + esc(code) + "'>+ Add Line</button></td></tr>";
      rows.forEach(function (l) {
        html += "<tr><td class='div'>" + esc(l.description) + (l.is_allowance ? " " + tag("warning", "Allowance") : "") + (l.notes ? "<small>" + esc(l.notes) + "</small>" : "") +
          "</td><td>" + esc(CT[l.cost_type] || l.cost_type) + "</td><td>" + Number(l.quantity || 0).toLocaleString("en-US", { maximumFractionDigits: 4 }) + " " + esc(l.unit) +
          " @ " + money(l.unit_cost) + "</td><td>" + esc(l.vendor_name || "") + "</td><td class='num'>" + money(l.line_cost) + "</td>" +
          "<td class='acts'><button type='button' class='ghost sm' data-edit-line='" + l.id + "'>Edit</button><button type='button' class='flag sm' data-del-line='" + l.id + "'>Delete</button></td></tr>";
      });
    });
    var p = e.pricing;
    html += "<tr class='total'><td colspan='4'>Total Direct Cost</td><td class='num'>" + money(p.direct_cost) + "</td><td></td></tr>";
    t.innerHTML = html;
  }

  async function openEstimate(id) {
    X.cur = id ? await api("/v1/estimates/" + id) : null;
    $("#estListPanel").hidden = true; $("#estWork").hidden = false;
    fillForm(X.cur); renderHead(); renderLines(); renderKpis(); impTargets();
    window.scrollTo(0, 0);
  }

  async function reload() {
    if (!X.cur) return;
    X.cur = await api("/v1/estimates/" + X.cur.id);
    renderHead(); renderLines(); renderKpis();
  }

  function headerBody() {
    var f = $("#estHdrForm"), b = formHeader();
    ["title", "estimate_number", "client_name", "client_email", "client_phone", "project_address", "scope_summary", "exclusions", "payment_terms", "notes"]
      .forEach(function (k) { b[k] = f[k].value.trim(); });
    if (!b.estimate_number) delete b.estimate_number;
    b.valid_until = f.valid_until.value || null;
    b.job_id = f.job_id.value ? Number(f.job_id.value) : null;
    if (!f.status.disabled) b.status = f.status.value;
    return b;
  }

  async function saveHeader(ev) {
    if (ev) ev.preventDefault();
    if (X.saving) return;
    var b = headerBody();
    if (!b.title) { toast("Give the estimate a title", true); $("#estHdrForm").title.focus(); return; }
    if (!b.contract_type) { toast("Choose Commercial or Residential first - Mississippi contractor's tax depends on it", true); return; }
    X.saving = true;
    try {
      if (X.cur) { X.cur = await patchJson("/v1/estimates/" + X.cur.id, b); toast("Estimate saved"); }
      else { if (b.job_id == null) delete b.job_id; X.cur = await postJson("/v1/estimates", b); toast("Estimate " + X.cur.estimate_number + " created"); }
      fillForm(X.cur); renderHead(); renderLines(); renderKpis();
    } catch (e) { fail(e); } finally { X.saving = false; }
  }

  async function setStatus(st) {
    try { X.cur = await patchJson("/v1/estimates/" + X.cur.id, { status: st }); fillForm(X.cur); renderHead(); toast("Marked " + ST_LABEL[st]); }
    catch (e) { fail(e); }
  }

  async function gotoJob(jobId) {
    if (typeof loadRefs === "function") { try { await loadRefs(); } catch (_) { /* jobs list refresh is best effort */ } }
    S.jobId = String(jobId); localStorage.setItem("co.job", S.jobId);
    var sel = $("#jobSelect");
    if (sel) { sel.value = S.jobId; sel.dispatchEvent(new Event("change")); }
    var tab = can("accounting.manage") ? "accounting" : "dashboard";   // superintendents never get the Accounting tab
    if (typeof showTab === "function") { showTab(tab); history.replaceState(null, "", "#" + tab); window.scrollTo(0, 0); }
    if (tab === "accounting" && window.CoAccounting && window.CoAccounting.showSub) window.CoAccounting.showSub("ledger");
  }

  async function convert() {
    var e = X.cur;
    if (!e) return;
    var p = pricing(e.lines, formHeader());
    var target = e.job_id ? "update the linked job's contract and add these lines to its budget" : "create a new live job";
    if (!confirm("Convert " + e.estimate_number + " into a live job budget?\n\nThis will " + target + " with a pre-tax contract of " +
      money(p.pre_tax_total) + " (grand total " + money(p.grand_total) + ") and " + e.lines.length + " CSI budget line" + (e.lines.length === 1 ? "" : "s") + ".")) return;
    try {
      var out = await postJson("/v1/estimates/" + e.id + "/convert-to-job", {});
      X.cur = out.estimate; fillForm(X.cur); renderHead(); renderLines(); renderKpis();
      toast((out.created_job ? "Created job " : "Updated job ") + out.job_number + " with " + out.budget_lines_created + " budget lines");
      if (confirm("Job " + out.job_number + " is live. Open its Job Cost Ledger now?")) await gotoJob(out.job_id);
    } catch (err) { fail(err); }
  }

  async function importJob() {
    if (!X.cur) return;
    var jid = S.jobId;
    if (!jid) { toast("Pick a job in the job selector first", true); return; }
    var j = (S.jobs || []).find(function (x) { return String(x.id) === String(jid); });
    if (!confirm("Import the budget and takeoff lines from " + (j ? j.job_number + " " + j.name : "the current job") + " into " + X.cur.estimate_number + "?")) return;
    try {
      var r = await api("/v1/estimates/" + X.cur.id + "/import-job/" + jid, { method: "POST" });
      X.cur = r.estimate; renderHead(); renderLines(); renderKpis();
      toast("Imported " + r.imported + " line" + (r.imported === 1 ? "" : "s") + " from " + r.job_number);
    } catch (e) { fail(e); }
  }

  async function removeEstimate() {
    if (!X.cur || !confirm("Delete estimate " + X.cur.estimate_number + " and all of its lines? A job it already created stays.")) return;
    try { await api("/v1/estimates/" + X.cur.id, { method: "DELETE" }); toast("Estimate deleted"); showList(); } catch (e) { fail(e); }
  }

  /* ---------------- line dialog ---------------- */
  function lineTotal() {
    var f = $("#estLineForm"), q = num(f.quantity.value), u = num(f.unit_cost.value), ls = num(f.line_cost.value);
    var t = u != null ? r2((q == null ? 1 : q) * u) : (ls != null ? r2(ls) : 0);
    $("#elTotal").textContent = money(isFinite(t) ? t : 0);
  }

  function openLine(o) {
    o = o || {};
    var f = $("#estLineForm"), l = o.id ? X.cur.lines.find(function (x) { return x.id === o.id; }) : null;
    X.lineId = l ? l.id : null;
    $("#elDiv").innerHTML = (S.codes || []).filter(function (c) { return c.active; }).map(function (c) { return "<option value='" + c.code + "'>" + esc(c.label) + "</option>"; }).join("");
    f.reset();
    f.csi_division.value = l ? l.csi_division : (o.div || "01");
    f.cost_type.value = l ? l.cost_type : "material";
    f.description.value = l ? l.description : "";
    f.quantity.value = l ? l.quantity : 1;
    f.unit.value = l ? l.unit : "EA";
    f.unit_cost.value = l ? l.unit_cost : "";
    f.line_cost.value = "";
    f.is_allowance.checked = !!(l && l.is_allowance);
    f.vendor_name.value = l && l.vendor_name ? l.vendor_name : "";
    f.sort_order.value = l && l.sort_order ? l.sort_order : "";
    f.notes.value = l && l.notes ? l.notes : "";
    $("#estLineTitle").textContent = l ? "Edit Takeoff Line" : "Add Takeoff Line";
    $("#elAgain").hidden = !!l;
    lineTotal();
    var d = $("#estLineDlg");
    if (d.showModal) d.showModal(); else d.setAttribute("open", "");
    setTimeout(function () { f.description.focus(); }, 30);
  }

  function closeLine() { var d = $("#estLineDlg"); if (d.close) d.close(); else d.removeAttribute("open"); }

  async function saveLine(again) {
    var f = $("#estLineForm");
    var b = { csi_division: f.csi_division.value, cost_type: f.cost_type.value, description: f.description.value.trim(),
      unit: f.unit.value.trim() || "EA", is_allowance: f.is_allowance.checked || f.cost_type.value === "allowance",
      vendor_name: f.vendor_name.value.trim(), notes: f.notes.value.trim() };
    var q = num(f.quantity.value), u = num(f.unit_cost.value), ls = num(f.line_cost.value), so = num(f.sort_order.value);
    if (!b.description) { toast("Describe the line item", true); f.description.focus(); return; }
    if ([q, u, ls].some(function (v) { return v != null && (!isFinite(v) || v < 0); })) { toast("Quantity and costs must be positive numbers", true); return; }
    b.quantity = q == null ? 1 : q;
    if (u != null) b.unit_cost = u; else if (ls != null) b.line_cost = ls; else b.unit_cost = 0;
    if (so != null && isFinite(so)) b.sort_order = Math.round(so);
    if (X.saving) return;
    X.saving = true;
    try {
      if (X.lineId) await patchJson("/v1/estimates/lines/" + X.lineId, b);
      else await postJson("/v1/estimates/" + X.cur.id + "/lines", b);
      toast(X.lineId ? "Line updated" : "Line added");
      await reload();
      if (again) { var div = b.csi_division; X.saving = false; openLine({ div: div }); return; }
      closeLine();
    } catch (e) { fail(e); } finally { X.saving = false; }
  }


  /* ---------------- Phase 22 (v8.7.0): Import Estimate (AI JSON / CSV, PlanSwift CSV, DXF CAD takeoff) ---------------- */
  function impAllowed() { return S.me && can("estimates.import"); }
  function impTargets() {
    var sel = $("#estImpTarget"); if (!sel) return;
    var keep = sel.value || (X.cur ? String(X.cur.id) : "");
    var rows = (X.list || []).filter(function (e) { return e.status !== "converted"; });
    if (X.cur && X.cur.status !== "converted" && !rows.some(function (e) { return e.id === X.cur.id; })) rows.unshift(X.cur);
    sel.innerHTML = rows.length ? rows.map(function (e) { return "<option value='" + e.id + "'>" + esc(e.estimate_number + " - " + e.title) + "</option>"; }).join("")
      : "<option value=''>No open estimates yet</option>";
    if (X.cur && X.cur.status !== "converted") sel.value = String(X.cur.id); else if (keep) sel.value = keep;
    impMode();
  }
  function impMode() {
    var m = $("#estImpMode").value, appending = m !== "create";
    $("#estImpTarget").disabled = !appending;
    $("#estImpName").disabled = appending; $("#estImpType").disabled = appending;
  }
  async function runImport(ev) {
    ev.preventDefault();
    var f = ev.target, file = f.file.files[0];
    if (!file) return toast("Choose a CSV, JSON or DXF file", true);
    var mode = f.mode.value, fd = new FormData();
    fd.append("file", file);
    if (mode !== "create") {
      if (!f.estimate_id.value) return toast("Pick the estimate to " + (mode === "replace" ? "replace" : "append to"), true);
      if (mode === "replace" && !confirm("Replace every line on the selected estimate with this file?")) return;
      fd.append("estimate_id", f.estimate_id.value); fd.append("mode", mode);
    } else {
      if (f.name.value.trim()) fd.append("name", f.name.value.trim());
      if (f.job_type.value) fd.append("job_type", f.job_type.value);
    }
    $("#estImpGo").disabled = true;
    try {
      var r = await api("/v1/accounting/estimates/import", { method: "POST", body: fd });
      var box = $("#estImpResult");
      box.hidden = false;
      box.innerHTML = "<p><b>" + esc(r.format_detected.toUpperCase()) + "</b> import: <b>" + r.imported_count + "</b> line" + (r.imported_count === 1 ? "" : "s") +
        " imported" + (r.skipped_count ? ", " + r.skipped_count + " skipped" : "") + " into <b>" + esc(r.estimate.estimate_number + " - " + r.estimate.title) + "</b>.</p>" +
        (r.warnings.length ? "<ul>" + r.warnings.slice(0, 40).map(function (w) { return "<li>" + esc(w) + "</li>"; }).join("") + "</ul>" : "") +
        "<p><button type='button' class='primary sm' id='estImpView'>Open Estimate &rsaquo;</button></p>";
      $("#estImpView").addEventListener("click", function () { showSub("estimates"); window.scrollTo(0, 0); });
      toast(r.imported_count + " lines imported into " + r.estimate.estimate_number);
      f.reset(); impMode();
      await openEstimate(r.estimate.id);
      impTargets();
    } finally { $("#estImpGo").disabled = false; }
  }
  function wireImport() {
    if (!$("#estImpForm")) return;
    $("#estImpForm").addEventListener("submit", function (ev) { runImport(ev).catch(fail); });
    $("#estImpMode").addEventListener("change", impMode);
    $("#estImpTplCsv").addEventListener("click", function () { download("/v1/accounting/estimates/import-template?fmt=csv", "calhoun-co-estimate-import-template.csv").catch(fail); });
    $("#estImpTplJson").addEventListener("click", function () { download("/v1/accounting/estimates/import-template?fmt=json", "calhoun-co-estimate-import-template.json").catch(fail); });
    window.addEventListener("co:signed-in", function () { $("#estImpPanel").hidden = !impAllowed(); });
    impMode();
  }

  /* ---------------- wiring ---------------- */
  function render() {
    if (!allowed() || !tabOn()) return;
    $("#estImpPanel").hidden = !impAllowed();
    $("#estConvert").hidden = !canConvert();
    if (!impAllowed() && $("[data-est-pane='import']") && !$("[data-est-pane='import']").hidden) showSub("estimates");
    if (X.cur) reload().then(impTargets).catch(fail); else { $("#estWork").hidden = true; $("#estListPanel").hidden = false; renderList().then(impTargets).catch(fail); }
  }

  function wire() {
    if (!$("#estList")) return;
    $$("[data-est-sub]").forEach(function (b) { b.addEventListener("click", function () { showSub(b.dataset.estSub); }); });
    window.addEventListener("co:tab", function (ev) { if (ev.detail === "estimating") setTimeout(render, 0); });
    window.addEventListener("co:signed-out", function () { X.cur = null; X.list = []; });
    $("#estNew").addEventListener("click", function () { openEstimate(null).catch(fail); });
    $("#estStatusFilter").addEventListener("change", function (ev) { X.filter = ev.target.value; renderList().catch(fail); });
    $("#estList").addEventListener("click", function (ev) { var b = ev.target.closest("[data-open-est]"); if (b) openEstimate(Number(b.dataset.openEst)).catch(fail); });
    $("#estBack").addEventListener("click", showList);
    $("#estHdrForm").addEventListener("submit", saveHeader);
    $("#estHdrForm").addEventListener("input", function (ev) { if (/_pct$/.test(ev.target.name || "")) renderKpis(); });
    $("#estHdrForm").ms_tax_enabled.addEventListener("change", renderKpis);
    $$("[data-ctype]").forEach(function (b) { b.addEventListener("click", function () { setCtype(b.dataset.ctype); }); });
    $("#estPdf").addEventListener("click", function () {
      if (!X.cur) return;
      download("/v1/estimates/" + X.cur.id + "/proposal.pdf", "Calhoun-Co-Proposal-" + X.cur.estimate_number + ".pdf").catch(fail);
    });
    $("#estSent").addEventListener("click", function () { if (X.cur) setStatus("sent"); });
    $("#estApproved").addEventListener("click", function () { if (X.cur) setStatus("approved"); });
    $("#estConvert").addEventListener("click", convert);
    $("#estDelete").addEventListener("click", removeEstimate);
    $("#estImport").addEventListener("click", importJob);
    $("#estAddLine").addEventListener("click", function () { if (X.cur) openLine({}); });
    $("#estWork").addEventListener("click", async function (ev) {
      var b = ev.target.closest("button");
      if (!b) return;
      if (b.dataset.addLine) return openLine({ div: b.dataset.addLine });
      if (b.dataset.editLine) return openLine({ id: Number(b.dataset.editLine) });
      if (b.dataset.gotoJob) return gotoJob(b.dataset.gotoJob).catch(fail);
      if (b.dataset.delLine) {
        if (!confirm("Delete this takeoff line?")) return;
        try { await api("/v1/estimates/lines/" + b.dataset.delLine, { method: "DELETE" }); toast("Line deleted"); await reload(); } catch (e) { fail(e); }
      }
    });
    var lf = $("#estLineForm");
    lf.addEventListener("input", lineTotal);
    lf.cost_type.addEventListener("change", function () { if (lf.cost_type.value === "allowance") lf.is_allowance.checked = true; });
    lf.addEventListener("submit", function (ev) { ev.preventDefault(); saveLine(false); });
    $("#elAgain").addEventListener("click", function () { saveLine(true); });
    $("#elCancel").addEventListener("click", closeLine);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { wire(); wireImport(); }); else { wire(); wireImport(); }
  window.CoEstimating = { render: render, open: openEstimate, pricing: pricing, showSub: showSub };
})();
