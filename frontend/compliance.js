/* Phase 18 (v8.3.0): Sub Compliance Holds & Lien Waivers - Accounting > Compliance & Waivers.
   KPI cards, Payment Hold Rules, Subcontractor Compliance Matrix (GL / WC COI, W-9, MS license, status, docs) and the
   Lien Waivers table (Mark Received / Verified, Download PDF, edit / delete).
   Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, usd, download). Everything lives inside this IIFE so
   it declares nothing at the top level (no const / let / class collisions with the other scripts).
   Visible to owner / PM / bookkeeper (accounting.manage); every endpoint is also role-checked on the server. */
"use strict";
(function () {
  var JSONH = { "Content-Type": "application/json" };
  var PERM = "accounting.manage";
  var COLS = [["coi_gl", "GL COI"], ["coi_wc", "WC COI"], ["w9", "W-9"], ["ms_license", "MS License"]];
  var DOC_LBL = { coi_gl: "General Liability COI", coi_wc: "Workers' Comp COI", coi_auto: "Auto Liability COI", w9: "W-9", ms_license: "Mississippi Contractor License", other: "Other" };
  var ST = { valid: ["ok", "Valid"], expiring_soon: ["warning", "Expiring"], expired: ["flagged", "Expired"], missing: ["draft", "Missing"],
    compliant: ["ok", "Compliant"], hold: ["flagged", "Payment Hold"], requested: ["pending", "Requested"], received: ["submitted", "Received"], verified: ["approved", "Verified"] };
  var WT = { conditional_progress: "Conditional - Progress", unconditional_progress: "Unconditional - Progress", conditional_final: "Conditional - Final", unconditional_final: "Unconditional - Final" };
  var X = { sum: null, waivers: [], open: {}, docId: null, wId: null };

  function money(v) { return typeof usd === "function" ? usd(Number(v || 0)) : "$" + Number(v || 0).toFixed(2); }
  function pill(st, extra) { var p = ST[st] || ["draft", st]; return "<span class='tag cmp-pill " + p[0] + "'>" + esc(p[1]) + (extra ? " " + esc(extra) : "") + "</span>"; }
  function allowed() { return S.me && can(PERM); }
  function paneOn() { var b = $("[data-acct-sub='compliance']"); return document.body.dataset.tab === "accounting" && b && b.classList.contains("active"); }
  function kpi(label, value, cls) { return "<div class='acct-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>"; }
  function send(method, path, body) { return api(path, { method: method, headers: JSONH, body: JSON.stringify(body || {}) }); }
  function num(v) { var s = String(v == null ? "" : v).replace(/[$,\s]/g, ""); return s === "" ? null : Number(s); }
  function val(v) { v = String(v == null ? "" : v).trim(); return v === "" ? null : v; }
  function shortDate(s) { return s ? s.slice(5) + "/" + s.slice(2, 4) : ""; }

  /* ---------------- render ---------------- */
  async function render() {
    if (!allowed() || !paneOn()) return;
    var q = [];
    if ($("#cmpWJob").value) q.push("job_id=" + encodeURIComponent($("#cmpWJob").value));
    if ($("#cmpWStatus").value) q.push("status=" + encodeURIComponent($("#cmpWStatus").value));
    var res = await Promise.all([api("/v1/compliance/summary"), api("/v1/compliance/lien-waivers" + (q.length ? "?" + q.join("&") : ""))]);
    X.sum = res[0]; X.waivers = res[1];
    renderKpis(); renderRules(); renderMatrix(); renderWaivers(); fillJobs();
    $("#cmpSubNames").innerHTML = X.sum.matrix.map(function (r) { return "<option value='" + esc(r.subcontractor_name) + "'>"; }).join("");
  }

  function renderKpis() {
    var k = X.sum.kpis;
    $("#cmpKpis").innerHTML = kpi("Compliant Subs", String(k.compliant), "ok") + kpi("Expiring Soon", String(k.expiring_soon), k.expiring_soon ? "warn" : "") +
      kpi("On Payment Hold", String(k.on_hold), k.on_hold ? "bad" : "") + kpi("Pending Lien Waivers", String(k.pending_waivers), k.pending_waivers ? "warn" : "");
  }

  function renderRules() {
    var f = $("#cmpRules"), s = X.sum.settings;
    ["enforce_payment_holds", "require_coi_gl", "require_coi_wc", "require_w9", "require_ms_license", "require_lien_waiver"].forEach(function (n) { f[n].checked = !!s[n]; });
    if (document.activeElement !== f.expiring_warning_days) f.expiring_warning_days.value = s.expiring_warning_days;
  }

  function cell(d) {
    var st = d ? d.status : "missing";
    var sub = d && d.expiration_date ? "<small>" + esc(d.expiration_date) + "</small>" : (d && st === "missing" && !d.required ? "<small>not required</small>" : "");
    return "<td class='cmp-cell'>" + pill(st) + sub + "</td>";
  }

  function renderMatrix() {
    var rows = X.sum.matrix.map(function (r, i) {
      var key = r.subcontractor_name.toLowerCase();
      var why = r.hold_reasons.concat(r.warnings);
      var html = "<tr class='cmp-row'><td class='div'><button type='button' class='linkish' data-cmp-toggle='" + i + "'>" + (X.open[key] ? "&#9662; " : "&#9656; ") + esc(r.subcontractor_name) + "</button>" +
        (why.length ? "<small class='cmp-why'>" + why.map(esc).join(" &middot; ") + "</small>" : "") + "</td>" +
        COLS.map(function (c) { return cell(r.docs[c[0]]); }).join("") +
        "<td>" + pill(r.status) + "</td><td class='acts'><button type='button' class='ghost sm' data-cmp-adddoc='" + i + "'>+ Add Doc</button></td></tr>";
      if (X.open[key]) {
        var docs = r.documents.map(function (d) {
          return "<tr class='cmp-doc'><td colspan='2'>" + esc(DOC_LBL[d.doc_type] || d.doc_type) + (d.verified ? "" : " <small>(unverified)</small>") +
            "<small>" + esc([d.carrier_name, d.policy_number, d.file_name].filter(Boolean).join(" \u00b7 ")) + "</small></td>" +
            "<td>" + (d.coverage_amount != null ? money(d.coverage_amount) : "-") + "</td><td>" + esc(d.effective_date || "-") + " &rarr; " + esc(d.expiration_date || "no expiration") + "</td>" +
            "<td>" + pill(d.status) + "</td><td class='acts' colspan='2'><button type='button' class='ghost sm' data-cmp-editdoc='" + d.id + "'>Edit</button>" +
            "<button type='button' class='flag sm' data-cmp-deldoc='" + d.id + "'>Delete</button></td></tr>";
        }).join("");
        html += docs || "<tr class='cmp-doc'><td colspan='7' class='empty'>No documents on file yet. Use + Add Doc.</td></tr>";
      }
      return html;
    }).join("");
    $("#cmpMatrix").innerHTML = "<thead><tr><th>Subcontractor</th>" + COLS.map(function (c) { return "<th>" + c[1] + "</th>"; }).join("") + "<th>Status</th><th></th></tr></thead><tbody>" +
      (rows || "<tr><td colspan='7' class='empty'>No subcontractors yet. Subs appear here from subcontracts, sub commitments and documents.</td></tr>") + "</tbody>";
  }

  function renderWaivers() {
    var rows = X.waivers.map(function (w) {
      var acts = [];
      if (w.status === "requested") acts.push("<button type='button' class='ok sm' data-cmp-wst='received' data-id='" + w.id + "'>Mark Received</button>");
      if (w.status !== "verified") acts.push("<button type='button' class='ok sm' data-cmp-wst='verified' data-id='" + w.id + "'>Mark Verified</button>");
      acts.push("<button type='button' class='ghost sm' data-cmp-wpdf='" + w.id + "'>Download PDF</button>");
      acts.push("<button type='button' class='ghost sm' data-cmp-wedit='" + w.id + "'>Edit</button>");
      acts.push("<button type='button' class='flag sm' data-cmp-wdel='" + w.id + "'>Delete</button>");
      return "<tr><td class='div'>" + esc(w.subcontractor_name) + "<small>" + esc((w.job_number || "") + " " + (w.job_name || "")) + (w.draw_id ? " &middot; draw id " + w.draw_id : "") + "</small></td>" +
        "<td>" + esc(WT[w.waiver_type] || w.waiver_type) + "</td><td>" + esc(w.through_date) + "</td><td>" + money(w.amount) + "</td>" +
        "<td>" + pill(w.status) + (w.signed_by ? "<small>" + esc(w.signed_by) + "</small>" : "") + "</td><td class='acts'>" + acts.join("") + "</td></tr>";
    }).join("");
    $("#cmpWaivers").innerHTML = "<thead><tr><th>Subcontractor / Job</th><th>Type</th><th>Through</th><th>Amount</th><th>Status</th><th></th></tr></thead><tbody>" +
      (rows || "<tr><td colspan='6' class='empty'>No lien waivers yet. Use + New Lien Waiver.</td></tr>") + "</tbody>";
  }

  function jobOpts() { return (S.jobs || []).map(function (j) { return "<option value='" + j.id + "'>" + esc(j.job_number + " " + j.name) + "</option>"; }).join(""); }
  function fillJobs() { var s = $("#cmpWJob"), v = s.value; s.innerHTML = "<option value=''>All jobs</option>" + jobOpts(); s.value = v; }

  /* ---------------- rules ---------------- */
  async function saveRules(ev) {
    ev.preventDefault();
    var f = ev.target, b = {};
    ["enforce_payment_holds", "require_coi_gl", "require_coi_wc", "require_w9", "require_ms_license", "require_lien_waiver"].forEach(function (n) { b[n] = f[n].checked; });
    var d = parseInt(f.expiring_warning_days.value, 10); if (!isNaN(d)) b.expiring_warning_days = d;
    try { await send("PATCH", "/v1/compliance/settings", b); toast("Payment hold rules saved"); await render(); } catch (e) { fail(e); }
  }

  /* ---------------- docs ---------------- */
  function openDoc(opts) {
    var f = $("#cmpDocForm"); f.reset(); X.docId = opts.id || null;
    $("#cmpDocTitle").textContent = X.docId ? "Edit Compliance Document" : "Add Compliance Document";
    if (X.docId) {
      var d = null; X.sum.matrix.forEach(function (r) { r.documents.forEach(function (x) { if (x.id === X.docId) d = x; }); });
      if (!d) return;
      ["subcontractor_name", "doc_type", "policy_number", "carrier_name", "coverage_amount", "effective_date", "expiration_date", "file_name", "notes"].forEach(function (n) { f[n].value = d[n] == null ? "" : d[n]; });
      f.verified.checked = !!d.verified;
    } else { f.verified.checked = true; if (opts.name) f.subcontractor_name.value = opts.name; if (opts.type) f.doc_type.value = opts.type; }
    $("#cmpDocDlg").showModal();
  }
  async function saveDoc(ev) {
    ev.preventDefault();
    var f = ev.target;
    var b = { subcontractor_name: (f.subcontractor_name.value || "").trim(), doc_type: f.doc_type.value, policy_number: val(f.policy_number.value), carrier_name: val(f.carrier_name.value),
      coverage_amount: num(f.coverage_amount.value), effective_date: val(f.effective_date.value), expiration_date: val(f.expiration_date.value), verified: f.verified.checked,
      file_name: val(f.file_name.value), notes: val(f.notes.value) };
    if (!b.subcontractor_name) return toast("Enter the subcontractor's name", true);
    try {
      if (X.docId) await send("PATCH", "/v1/compliance/docs/" + X.docId, b); else await send("POST", "/v1/compliance/docs", b);
      X.open[b.subcontractor_name.toLowerCase()] = true;
      $("#cmpDocDlg").close(); toast(X.docId ? "Document updated" : "Document added"); await render();
    } catch (e) { fail(e); }
  }

  /* ---------------- waivers ---------------- */
  async function loadDraws(jobId, keep) {
    var sel = $("#cmpWForm").draw_id;
    sel.innerHTML = "<option value=''>- none -</option>";
    if (!jobId) return;
    try {
      var draws = await api("/v1/draws?job_id=" + encodeURIComponent(jobId));
      sel.innerHTML += draws.map(function (d) { return "<option value='" + d.id + "'>" + esc(d.subcontractor_name + " - draw #" + d.draw_number + " (" + d.invoice_date + ", net " + money(d.net_payable) + ", " + d.status + ")") + "</option>"; }).join("");
      if (keep) sel.value = String(keep);
    } catch (e) { fail(e); }
  }
  async function openWaiver(id) {
    var f = $("#cmpWForm"); f.reset(); X.wId = id || null;
    $("#cmpWTitle").textContent = X.wId ? "Edit Lien Waiver" : "New Lien Waiver";
    f.job_id.innerHTML = jobOpts();
    var w = X.wId ? X.waivers.find(function (x) { return x.id === X.wId; }) : null;
    if (w) {
      f.job_id.value = String(w.job_id);
      ["subcontractor_name", "waiver_type", "through_date", "amount", "status", "check_or_ref", "signed_by", "signed_date", "notes"].forEach(function (n) { f[n].value = w[n] == null ? "" : w[n]; });
    } else if (S.jobId) f.job_id.value = String(S.jobId);
    $("#cmpWDlg").showModal();
    await loadDraws(f.job_id.value, w && w.draw_id);
  }
  async function saveWaiver(ev) {
    ev.preventDefault();
    var f = ev.target;
    var b = { job_id: num(f.job_id.value), draw_id: num(f.draw_id.value), subcontractor_name: val(f.subcontractor_name.value), waiver_type: f.waiver_type.value,
      through_date: val(f.through_date.value), amount: num(f.amount.value), status: f.status.value, check_or_ref: val(f.check_or_ref.value),
      signed_by: val(f.signed_by.value), signed_date: val(f.signed_date.value), notes: val(f.notes.value) };
    if (!b.job_id) return toast("Pick a job", true);
    if (!b.draw_id && !b.subcontractor_name) return toast("Pick a sub draw or enter the subcontractor", true);
    if (!b.draw_id && !b.through_date) return toast("Enter the through date", true);
    Object.keys(b).forEach(function (k) { if (b[k] === null && !X.wId) delete b[k]; });
    if (X.wId) { if (b.draw_id === null) delete b.draw_id; if (b.amount === null) delete b.amount; if (b.through_date === null) delete b.through_date; if (b.subcontractor_name === null) delete b.subcontractor_name; }
    try {
      if (X.wId) await send("PATCH", "/v1/compliance/lien-waivers/" + X.wId, b); else await send("POST", "/v1/compliance/lien-waivers", b);
      $("#cmpWDlg").close(); toast(X.wId ? "Lien waiver updated" : "Lien waiver created"); await render();
    } catch (e) { fail(e); }
  }

  /* ---------------- wiring ---------------- */
  function rowBy(i) { return X.sum && X.sum.matrix[Number(i)]; }
  async function onClick(ev) {
    var b = ev.target.closest("button");
    if (!b) return;
    try {
      if (b.dataset.cmpToggle != null) { var r = rowBy(b.dataset.cmpToggle), k = r.subcontractor_name.toLowerCase(); X.open[k] = !X.open[k]; renderMatrix(); return; }
      if (b.dataset.cmpAdddoc != null) { var r2 = rowBy(b.dataset.cmpAdddoc), miss = COLS.find(function (c) { return r2.docs[c[0]] && r2.docs[c[0]].status === "missing" && r2.docs[c[0]].required; });
        return openDoc({ name: r2.subcontractor_name, type: miss ? miss[0] : "coi_gl" }); }
      if (b.dataset.cmpEditdoc) return openDoc({ id: Number(b.dataset.cmpEditdoc) });
      if (b.dataset.cmpDeldoc) { if (!confirm("Delete this compliance document?")) return; await api("/v1/compliance/docs/" + b.dataset.cmpDeldoc, { method: "DELETE" }); toast("Document deleted"); return render(); }
      if (b.dataset.cmpWst) { await send("PATCH", "/v1/compliance/lien-waivers/" + b.dataset.id, { status: b.dataset.cmpWst }); toast("Lien waiver " + b.dataset.cmpWst); return render(); }
      if (b.dataset.cmpWpdf) return download("/v1/compliance/lien-waivers/" + b.dataset.cmpWpdf + "/pdf", "Calhoun-Co-Lien-Waiver-" + b.dataset.cmpWpdf + ".pdf");
      if (b.dataset.cmpWedit) return openWaiver(Number(b.dataset.cmpWedit));
      if (b.dataset.cmpWdel) { if (!confirm("Delete this lien waiver?")) return; await api("/v1/compliance/lien-waivers/" + b.dataset.cmpWdel, { method: "DELETE" }); toast("Lien waiver deleted"); return render(); }
    } catch (e) { fail(e); }
  }

  function wire() {
    if (!$("#cmpMatrix")) return;
    $$("[data-acct-sub]").forEach(function (b) { b.addEventListener("click", function () { if (b.dataset.acctSub === "compliance") setTimeout(function () { render().catch(fail); }, 0); }); });
    window.addEventListener("co:tab", function (ev) { if (ev.detail === "accounting") setTimeout(function () { render().catch(fail); }, 0); });
    window.addEventListener("co:signed-out", function () { X.sum = null; X.waivers = []; X.open = {}; });
    $("[data-acct-pane='compliance']").addEventListener("click", onClick);
    $("#cmpRules").addEventListener("submit", saveRules);
    $("#cmpAddDocTop").addEventListener("click", function () { if (X.sum) openDoc({}); });
    $("#cmpNewWaiver").addEventListener("click", function () { openWaiver(null).catch(fail); });
    $("#cmpWJob").addEventListener("change", function () { render().catch(fail); });
    $("#cmpWStatus").addEventListener("change", function () { render().catch(fail); });
    $("#cmpDocForm").addEventListener("submit", saveDoc);
    $("#cmpDocCancel").addEventListener("click", function () { $("#cmpDocDlg").close(); });
    $("#cmpWForm").addEventListener("submit", saveWaiver);
    $("#cmpWForm").job_id.addEventListener("change", function (ev) { loadDraws(ev.target.value); });
    $("#cmpWCancel").addEventListener("click", function () { $("#cmpWDlg").close(); });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire); else wire();
  window.CoCompliance = { render: render };
})();
