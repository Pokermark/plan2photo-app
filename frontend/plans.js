/* Phase 22 (v8.7.0): Plan Room tab - drawing sheets for the job picked in the job bar.
   KPI strip (current sheets, stamped IFC, out for PE stamp, drafts, total revisions), discipline / stamp-status filters,
   "Show Revision History" toggle, Upload Sheet / New Revision form (same sheet # = next revision, older ones superseded),
   sheet cards with unmistakable badges (UNSTAMPED - NOT FOR CONSTRUCTION, STAMPED - IFC, AS-BUILT, SUPERSEDED),
   Open / Download, Update Stamp Status / Edit, Upload New Revision and Delete (owner / PM / super only).
   Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, download). Everything lives inside this IIFE so it
   declares nothing at the top level (no const / let / class collisions with the other scripts). Every endpoint is also
   role-checked on the server. */
"use strict";
(function () {
  var JSONH = { "Content-Type": "application/json" };
  var DISC = { architectural: "Architectural", structural: "Structural", mechanical: "Mechanical", electrical: "Electrical",
    plumbing: "Plumbing", fire_life_safety: "Fire / Life Safety", civil: "Civil", interior: "Interior", other: "Other" };
  var STAMP = { draft: "Draft", out_for_pe_stamp: "Out for PE Stamp", stamped_ifc: "Stamped - IFC", as_built: "As-Built", superseded: "Superseded" };
  var P = { jobId: null, data: null, edit: null, busy: false };

  function allowed() { return S.me && can("plans.view"); }
  function manage() { return can("plans.manage"); }
  function paneOn() { return document.body.dataset.tab === "plans"; }
  function show(el, on) { if (el) el.hidden = !on; }
  function kpi(label, value, cls) { return "<div class='acct-kpi pl-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>"; }
  function size(n) { n = Number(n || 0); return n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB"; }
  function short(s) {
    if (!s) return "-";
    var p = String(s).slice(0, 10).split("-"); var d = new Date(Number(p[0]), Number(p[1]) - 1, Number(p[2]));
    return isNaN(d) ? s : d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  }
  function badge(s) {
    if (s.stamp_status === "stamped_ifc") return "<span class='pl-badge pl-ifc'>&#10004; STAMPED &mdash; IFC</span>";
    if (s.stamp_status === "as_built") return "<span class='pl-badge pl-asbuilt'>AS-BUILT</span>";
    if (s.stamp_status === "superseded") return "<span class='pl-badge pl-old'>SUPERSEDED &mdash; DO NOT USE</span>";
    return "<span class='pl-badge pl-unstamped" + (s.stamp_status === "out_for_pe_stamp" ? " pl-out" : "") + "'>&#9888; UNSTAMPED &mdash; NOT FOR CONSTRUCTION</span>";
  }
  function find(id) { return ((P.data && P.data.sheets) || []).find(function (x) { return String(x.id) === String(id); }); }
  function query() {
    var q = [], d = $("#plDiscipline").value, st = $("#plStamp").value;
    if ($("#plHistory").checked || st === "superseded") q.push("include_history=true");
    if (d) q.push("discipline=" + encodeURIComponent(d));
    if (st) q.push("stamp_status=" + encodeURIComponent(st));
    return q.length ? "?" + q.join("&") : "";
  }

  function card(s) {
    var cls = s.stamp_status === "stamped_ifc" ? " ok" : s.stamp_status === "as_built" ? " built" : s.stamp_status === "superseded" ? " old" : " unstamped";
    var acts = "<a class='btnlink pl-open' href='" + esc(s.file_url) + "' target='_blank' rel='noopener'>Open</a>" +
      "<button type='button' class='ghost sm' data-pl-dl='" + s.id + "'>&#8681; Download</button>";
    if (manage() && s.is_current) {
      acts += "<button type='button' class='ghost sm' data-pl-edit='" + s.id + "'>Update Stamp Status / Edit</button>" +
        "<button type='button' class='primary sm' data-pl-rev='" + s.id + "'>Upload New Revision</button>";
    }
    if (manage()) acts += "<button type='button' class='flag sm' data-pl-del='" + s.id + "'>Delete</button>";
    var rev = esc(s.revision_display) + (s.revision_label ? " &middot; " + esc(s.revision_label) : "");
    return "<article class='pl-card" + cls + (s.is_current ? "" : " hist") + "'>" +
      "<header class='pl-card-h'><div><h3>" + esc(s.sheet_number) + " <span class='pl-rev'>" + rev + "</span></h3>" +
      "<p class='pl-title'>" + esc(s.title || "") + "</p></div>" + badge(s) + "</header>" +
      "<div class='pl-meta'><span>" + esc(DISC[s.discipline] || s.discipline) + "</span>" +
      "<span>Status <b>" + esc(STAMP[s.stamp_status] || s.stamp_status) + "</b></span>" +
      (s.engineer_name ? "<span>Engineer <b>" + esc(s.engineer_name) + "</b></span>" : "") +
      (s.stamped_date ? "<span>Stamped <b>" + esc(short(s.stamped_date)) + "</b></span>" : "") +
      (s.revision_count > 1 && s.is_current ? "<span>" + s.revision_count + " revisions</span>" : "") +
      (s.is_current ? "" : "<span class='pl-histtag'>History</span>") + "</div>" +
      "<div class='pl-file'>&#128196; " + esc(s.file_name) + " <small>" + size(s.file_size_bytes) + " &middot; uploaded " + esc(short(s.created_at)) +
      (s.uploaded_by ? " by " + esc(s.uploaded_by) : "") + "</small></div>" +
      (s.notes ? "<p class='pl-note'>" + esc(s.notes) + "</p>" : "") +
      "<div class='pl-acts'>" + acts + "</div></article>";
  }

  async function render() {
    if (!allowed() || !paneOn()) return;
    show($("#plNewSheet"), manage());
    if (!manage()) { show($("#plUploadWrap"), false); show($("#plEditWrap"), false); }
    if (String(P.jobId) !== String(S.jobId)) { P.jobId = S.jobId; show($("#plUploadWrap"), false); show($("#plEditWrap"), false); P.edit = null; }
    var j = (S.jobs || []).find(function (x) { return String(x.id) === String(S.jobId); });
    $("#plJobName").textContent = j ? j.job_number + " - " + j.name : "";
    if (!S.jobId) { $("#plKpis").innerHTML = ""; $("#plList").innerHTML = "<p class='empty'>Pick a job in the job bar first.</p>"; return; }
    var jid = S.jobId;
    var d = await api("/v1/jobs/" + jid + "/plans" + query());
    if (String(jid) !== String(S.jobId)) return;
    P.data = d;
    var k = d.summary;
    $("#plKpis").innerHTML = kpi("Current Sheets", k.current_count) + kpi("Stamped IFC", k.stamped_ifc_count, "ok") +
      kpi("Out for PE Stamp", k.out_for_stamp_count, k.out_for_stamp_count ? "warn" : "") +
      kpi("Drafts", k.draft_count, k.draft_count ? "bad" : "") + kpi("Total Revisions", k.total_revisions);
    $("#plList").innerHTML = d.sheets.length ? d.sheets.map(card).join("") :
      "<p class='empty'>" + (k.total_revisions ? "No sheets match these filters." : "No drawings yet." + (manage() ? " Tap <b>+ Upload Sheet</b> to add the first sheet." : "")) + "</p>";
  }

  function openUpload(sheet) {
    if (!S.jobId) return toast("Pick a job first", true);
    var f = $("#plUploadForm"); f.reset();
    show($("#plEditWrap"), false);
    if (sheet) {
      f.sheet_number.value = sheet.sheet_number; f.title.value = sheet.title || ""; f.discipline.value = sheet.discipline;
      f.engineer_name.value = sheet.engineer_name || "";
      $("#plUploadTitle").textContent = "Upload New Revision - " + sheet.sheet_number + " (will be Rev " + (sheet.revision_number + 1) + ")";
    } else $("#plUploadTitle").textContent = "Upload Sheet";
    show($("#plUploadWrap"), true);
    $("#plUploadWrap").scrollIntoView({ behavior: "smooth", block: "start" });
    (sheet ? f.file : f.sheet_number).focus();
  }

  async function saveUpload(ev) {
    ev.preventDefault();
    if (P.busy) return;
    var f = ev.target;
    if (!f.file.files[0]) return toast("Choose a drawing file", true);
    var fd = new FormData();
    ["sheet_number", "title", "discipline", "stamp_status", "engineer_name", "stamped_date", "revision_label", "notes"].forEach(function (k) {
      var v = String(f[k].value || "").trim(); if (v) fd.append(k, v);
    });
    fd.append("file", f.file.files[0]);
    P.busy = true; $("#plUploadSave").disabled = true;
    try {
      var s = await api("/v1/jobs/" + S.jobId + "/plans", { method: "POST", body: fd });
      toast(s.sheet_number + " " + s.revision_display + " uploaded" + (s.revision_number ? " - older revisions superseded" : ""));
      f.reset(); show($("#plUploadWrap"), false);
      await render();
    } finally { P.busy = false; $("#plUploadSave").disabled = false; }
  }

  function openEdit(s) {
    if (!s) return;
    P.edit = s.id;
    var f = $("#plEditForm");
    f.title.value = s.title || ""; f.discipline.value = s.discipline; f.stamp_status.value = s.stamp_status;
    f.engineer_name.value = s.engineer_name || ""; f.stamped_date.value = s.stamped_date || "";
    f.revision_label.value = s.revision_label || ""; f.notes.value = s.notes || "";
    $("#plEditTitle").textContent = "Update Stamp Status - " + s.sheet_number + " " + s.revision_display;
    show($("#plUploadWrap"), false); show($("#plEditWrap"), true);
    $("#plEditWrap").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  async function saveEdit(ev) {
    ev.preventDefault();
    if (!P.edit) return;
    var f = ev.target;
    var body = { title: f.title.value.trim(), discipline: f.discipline.value, stamp_status: f.stamp_status.value,
      engineer_name: f.engineer_name.value.trim() || null, stamped_date: f.stamped_date.value || null,
      revision_label: f.revision_label.value.trim() || null, notes: f.notes.value.trim() || null };
    var s = await api("/v1/plans/" + P.edit, { method: "PATCH", headers: JSONH, body: JSON.stringify(body) });
    toast(s.sheet_number + " is now " + (STAMP[s.stamp_status] || s.stamp_status));
    P.edit = null; show($("#plEditWrap"), false);
    await render();
  }

  function onClick(e) {
    var b = e.target.closest("[data-pl-dl],[data-pl-edit],[data-pl-rev],[data-pl-del]");
    if (!b || !$("#tab-plans").contains(b)) return;
    var d = b.dataset;
    if (d.plDl) { var s = find(d.plDl); return download("/v1/plans/" + d.plDl + "/file?download=true", s ? s.file_name : "sheet").catch(fail); }
    if (d.plEdit) return openEdit(find(d.plEdit));
    if (d.plRev) return openUpload(find(d.plRev));
    if (d.plDel) {
      var x = find(d.plDel);
      var msg = x && x.is_current && x.revision_count > 1 ? "Delete " + x.sheet_number + " " + x.revision_display + "? The previous revision becomes current again." : "Delete this sheet revision? This can't be undone.";
      if (!confirm(msg)) return;
      api("/v1/plans/" + d.plDel, { method: "DELETE" }).then(function () { toast("Sheet deleted"); return render(); }).catch(fail);
    }
  }

  function init() {
    if (!$("#tab-plans")) return;
    document.addEventListener("click", onClick);
    $("#plNewSheet").addEventListener("click", function () { openUpload(null); });
    $("#plUploadCancel").addEventListener("click", function () { show($("#plUploadWrap"), false); });
    $("#plEditCancel").addEventListener("click", function () { show($("#plEditWrap"), false); P.edit = null; });
    $("#plUploadForm").addEventListener("submit", function (ev) { saveUpload(ev).catch(fail); });
    $("#plEditForm").addEventListener("submit", function (ev) { saveEdit(ev).catch(fail); });
    ["#plDiscipline", "#plStamp", "#plHistory"].forEach(function (s) { $(s).addEventListener("change", function () { render().catch(fail); }); });
    window.addEventListener("co:tab", function (ev) { if (ev.detail === "plans") setTimeout(function () { render().catch(fail); }, 0); });
    window.addEventListener("co:refs", function () { if (paneOn()) setTimeout(function () { render().catch(fail); }, 0); });
    window.addEventListener("co:signed-out", function () { P.data = null; P.jobId = null; });
    var js = $("#jobSelect");
    if (js) js.addEventListener("change", function () { setTimeout(function () { render().catch(fail); }, 0); });
    var rb = $("#refreshBtn");
    if (rb) rb.addEventListener("click", function () { setTimeout(function () { render().catch(fail); }, 0); });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
