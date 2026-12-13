/* Phase 21 (v8.6.0): RFIs & Punch tab - RFIs, Material Submittals and Punch Lists for the job picked in the job bar.
   RFIs: KPI strip (total, open, overdue, answered / closed, cost & schedule impact), status / CSI filters, add / edit /
   answer / delete, branded Calhoun & Co RFI Log PDF and one-click Official RFI PDF per RFI.
   Submittals: KPI strip (total, pending / submitted, approved incl. as-noted, revise / rejected, overdue), status / CSI
   filters, add / edit / review / Resubmit (bumps the revision) / delete, procurement order-by date + risk flag.
   Punch Lists: retainage release banner (HOLD until every item is signed off), KPIs, status / room / trade filters,
   mobile cards with issue + sign-off photos, quick status buttons, Sign Off (with an optional Job Photos picker),
   branded Punch List PDF. Field logins add / edit items up to Ready for Review; owner / PM / super sign off.
   Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, download). Everything lives inside this IIFE so it
   declares nothing at the top level (no const / let / class collisions with the other scripts). Every endpoint is also
   role-checked on the server. */
"use strict";
(function () {
  var JSONH = { "Content-Type": "application/json" };
  var RFI_ST = { open: "Open", answered: "Answered", closed: "Closed", void: "Void" };
  var SUB_ST = { pending: "Pending", submitted: "Submitted", approved: "Approved", approved_as_noted: "Approved as Noted",
    revise_resubmit: "Revise & Resubmit", rejected: "Rejected" };
  var PL_ST = { open: "Open", in_progress: "In Progress", ready_for_review: "Ready for Review", signed_off: "Signed Off" };
  var PRI = { low: "Low", normal: "Normal", high: "High", critical: "Critical" };
  var C = { sub: "rfis", jobId: null, rfis: null, subs: null, punch: null, photos: [], photosJob: null,
    editRfi: null, editSub: null, editPunch: null, signoff: null };

  function canAny() { return S.me && can("rfis.view", "submittals.view", "punch.view"); }
  function paneOn() { return document.body.dataset.tab === "closeout"; }
  function send(method, path, body) { return api(path, { method: method, headers: JSONH, body: JSON.stringify(body || {}) }); }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function today() { var d = new Date(); return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
  function short(s) {
    if (!s) return "-";
    var p = String(s).slice(0, 10).split("-"); var d = new Date(Number(p[0]), Number(p[1]) - 1, Number(p[2]));
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  }
  function when(iso) { if (!iso) return "-"; var d = new Date(iso); return isNaN(d) ? short(iso) : d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }); }
  function txt(v) { var s = String(v == null ? "" : v).trim(); return s === "" ? null : s; }
  function intOrNull(v) { var s = String(v == null ? "" : v).trim(); return s === "" || isNaN(Number(s)) ? null : Math.round(Number(s)); }
  function numOrNull(v) { var s = String(v == null ? "" : v).trim(); return s === "" || isNaN(Number(s)) ? null : Number(s); }
  function money(v) { if (v == null) return "-"; var n = Number(v); return (n < 0 ? "-$" : "$") + Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function kpi(label, value, cls) { return "<div class='acct-kpi cl-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>"; }
  function pill(kind, st, labels) { return "<span class='tag cl-pill " + kind + "-" + esc(st) + "'>" + esc(labels[st] || st) + "</span>"; }
  function csiQ(v) { var s = String(v || "").replace(/\D/g, ""); return s ? (s.length === 1 ? "0" + s : s.slice(0, 2)) : ""; }
  function clean(body) { Object.keys(body).forEach(function (k) { if (body[k] === null) delete body[k]; }); return body; }
  function show(el, on) { if (el) el.hidden = !on; }
  function scrollTo(el) { if (el && el.scrollIntoView) el.scrollIntoView({ behavior: "smooth", block: "start" }); }

  /* ---------------- sub-tabs ---------------- */
  function showSub(name) {
    var btns = $$("[data-cl-sub]").filter(function (b) { return !b.hidden; });
    var b = btns.find(function (x) { return x.dataset.clSub === name; }) || btns[0];
    if (!b) return;
    C.sub = b.dataset.clSub;
    $$("[data-cl-sub]").forEach(function (x) { var on = x === b; x.classList.toggle("active", on); x.setAttribute("aria-selected", on); });
    $$(".cl-pane").forEach(function (p) { p.hidden = p.id !== "cl-" + C.sub; });
    render().catch(fail);
  }

  function applyPerms() {
    if (!S.me || !$("#tab-closeout")) return;
    $("[data-cl-sub='rfis']").hidden = !can("rfis.view");
    $("[data-cl-sub='submittals']").hidden = !can("submittals.view");
    $("[data-cl-sub='punch']").hidden = !can("punch.view");
    show($("#clNewRfi"), can("rfis.manage"));
    show($("#clNewSub"), can("submittals.manage"));
    show($("#clNewPunch"), can("punch.write"));
    var opt = $("#clPunchForm [data-cl-signoff-opt]");
    if (opt) { opt.hidden = !can("punch.manage"); opt.disabled = !can("punch.manage"); }
  }

  function closeForms() { ["#clRfiWrap", "#clSubWrap", "#clPunchWrap", "#clSignoffWrap"].forEach(function (s) { show($(s), false); }); C.editRfi = C.editSub = C.editPunch = C.signoff = null; }

  async function render() {
    if (!canAny() || !paneOn()) return;
    applyPerms();
    if (String(C.jobId) !== String(S.jobId)) { C.jobId = S.jobId; closeForms(); }
    var j = (S.jobs || []).find(function (x) { return String(x.id) === String(S.jobId); });
    $$(".cl-jobname").forEach(function (el) { el.textContent = j ? j.job_number + " - " + j.name : ""; });
    if (!S.jobId) {
      ["#clRfiList", "#clSubList", "#clPunchList"].forEach(function (s) { $(s).innerHTML = "<p class='empty'>Pick a job in the job bar first.</p>"; });
      ["#clRfiKpis", "#clSubKpis", "#clPunchKpis", "#clRetainage"].forEach(function (s) { $(s).innerHTML = ""; });
      return;
    }
    if (C.sub === "rfis" && can("rfis.view")) await renderRfis();
    else if (C.sub === "submittals" && can("submittals.view")) await renderSubs();
    else if (C.sub === "punch" && can("punch.view")) await renderPunch();
  }

  /* ---------------- RFIs ---------------- */
  async function renderRfis() {
    var q = [], st = $("#clRfiStatus").value, cs = csiQ($("#clRfiCsi").value);
    if (st) q.push("status=" + encodeURIComponent(st));
    if (cs) q.push("csi_division=" + cs);
    C.rfis = await api("/v1/jobs/" + S.jobId + "/rfis" + (q.length ? "?" + q.join("&") : ""));
    var s = C.rfis.summary;
    $("#clRfiKpis").innerHTML = kpi("Total RFIs", s.total) + kpi("Open", s.open, s.open ? "" : "ok") +
      kpi("Overdue", s.overdue, s.overdue ? "bad" : "ok") + kpi("Answered / Closed", s.answered + " / " + s.closed) +
      kpi("Cost Impact", money(s.cost_impact_total) + " <small>(" + s.cost_impact_count + ")</small>", s.cost_impact_count ? "warn" : "") +
      kpi("Schedule Impact", s.schedule_impact_days + " <small>day" + (s.schedule_impact_days === 1 ? "" : "s") + "</small>", s.schedule_impact_days ? "warn" : "");
    var el = $("#clRfiList"), items = C.rfis.rfis;
    if (!items.length) { el.innerHTML = "<p class='empty'>" + (s.total ? "No RFIs match these filters." : "No RFIs on this job yet." + (can("rfis.manage") ? " Tap <b>+ New RFI</b>." : "")) + "</p>"; return; }
    el.innerHTML = items.map(rfiCard).join("");
  }

  function rfiCard(r) {
    var mg = can("rfis.manage");
    var impact = (r.cost_impact ? "<span class='tag cl-flag warn'>Cost " + esc(money(r.cost_impact_amount)) + "</span>" : "") +
      (r.schedule_impact ? "<span class='tag cl-flag warn'>+" + esc(r.schedule_impact_days == null ? "?" : r.schedule_impact_days) + " days</span>" : "");
    return "<article class='cl-card" + (r.is_overdue ? " late" : "") + (r.status === "void" ? " dim" : "") + "'>" +
      "<header class='cl-card-h'><div><h3>" + esc(r.rfi_number) + " &middot; " + esc(r.subject) + "</h3><small>" +
      esc([r.csi_division ? "Div " + r.csi_division + (r.csi_title ? " " + r.csi_title : "") : "", r.spec_section ? "Spec " + r.spec_section : ""].filter(Boolean).join(" \u00b7 ") || "No CSI division") +
      "</small></div><div class='cl-badges'>" + pill("rfi", r.status, RFI_ST) + (r.is_overdue ? "<span class='tag cl-flag bad'>Overdue " + r.days_overdue + "d</span>" : "") + impact + "</div></header>" +
      "<p class='cl-body'>" + esc(r.question) + "</p>" +
      "<div class='cl-meta'><span>To: <b>" + esc(r.assigned_to || "-") + "</b></span><span>Submitted <b>" + esc(short(r.date_submitted)) + "</b></span>" +
      "<span>Due <b>" + esc(short(r.due_date)) + "</b></span>" + (r.days_open != null ? "<span><b>" + r.days_open + "</b> days open</span>" : "") + "</div>" +
      (r.official_response ? "<div class='cl-response'><b>Official response" + (r.responded_by ? " - " + esc(r.responded_by) : "") + (r.responded_date ? ", " + esc(short(r.responded_date)) : "") + ":</b> " + esc(r.official_response) + "</div>" : "") +
      (r.notes ? "<p class='cl-note'>" + esc(r.notes) + "</p>" : "") +
      "<div class='cl-acts'><button type='button' class='ghost sm' data-cl-rfi-pdf='" + r.id + "'>&#128196; PDF</button>" +
      (mg ? "<button type='button' class='ghost sm' data-cl-edit-rfi='" + r.id + "'>" + (r.status === "open" ? "Answer / Edit" : "Edit") + "</button>" +
        "<button type='button' class='flag sm' data-cl-del-rfi='" + r.id + "'>Delete</button>" : "") + "</div></article>";
  }

  function openRfi(r) {
    var f = $("#clRfiForm");
    C.editRfi = r ? r.id : null; f.reset();
    $("#clRfiTitle").textContent = r ? "Edit " + r.rfi_number + " - " + r.subject : "New RFI";
    ["subject", "csi_division", "spec_section", "assigned_to", "date_submitted", "due_date", "question", "official_response",
      "responded_by", "responded_date", "cost_impact_amount", "schedule_impact_days", "notes"].forEach(function (k) { f[k].value = r && r[k] != null ? r[k] : ""; });
    f.status.value = r ? r.status : "open";
    if (!r) f.date_submitted.value = today();
    f.cost_impact.checked = !!(r && r.cost_impact); f.schedule_impact.checked = !!(r && r.schedule_impact);
    show($("#clRfiWrap"), true); f.subject.focus(); scrollTo($("#clRfiWrap"));
  }

  async function saveRfi(ev) {
    ev.preventDefault();
    var f = ev.target;
    var body = { subject: (f.subject.value || "").trim(), question: (f.question.value || "").trim(), csi_division: txt(f.csi_division.value),
      spec_section: txt(f.spec_section.value), assigned_to: txt(f.assigned_to.value), date_submitted: txt(f.date_submitted.value),
      due_date: txt(f.due_date.value), status: f.status.value, official_response: txt(f.official_response.value), responded_by: txt(f.responded_by.value),
      responded_date: txt(f.responded_date.value), cost_impact: f.cost_impact.checked, cost_impact_amount: numOrNull(f.cost_impact_amount.value),
      schedule_impact: f.schedule_impact.checked, schedule_impact_days: intOrNull(f.schedule_impact_days.value), notes: txt(f.notes.value) };
    if (!body.subject || !body.question) { toast("An RFI needs a subject and a question", true); return; }
    if (body.status === "answered" && !body.official_response) { toast("Enter the official response to mark it answered", true); return; }
    if (C.editRfi) { if (!body.date_submitted) delete body.date_submitted; await send("PATCH", "/v1/rfis/" + C.editRfi, body); }
    else await send("POST", "/v1/jobs/" + S.jobId + "/rfis", clean(body));
    toast(C.editRfi ? "RFI updated" : "RFI created");
    show($("#clRfiWrap"), false); C.editRfi = null;
    await renderRfis();
  }

  /* ---------------- Submittals ---------------- */
  async function renderSubs() {
    var q = [], st = $("#clSubStatus").value, cs = csiQ($("#clSubCsi").value);
    if (st) q.push("status=" + encodeURIComponent(st));
    if (cs) q.push("csi_division=" + cs);
    C.subs = await api("/v1/jobs/" + S.jobId + "/submittals" + (q.length ? "?" + q.join("&") : ""));
    var s = C.subs.summary;
    $("#clSubKpis").innerHTML = kpi("Total", s.total) + kpi("Pending / Submitted", s.pending_submitted) +
      kpi("Approved", s.approved + (s.approved_as_noted ? " <small>(" + s.approved_as_noted + " as noted)</small>" : ""), s.approved && s.approved === s.total ? "ok" : "") +
      kpi("Revise / Rejected", s.revise_rejected, s.revise_rejected ? "warn" : "") + kpi("Overdue", s.overdue, s.overdue ? "bad" : "ok") +
      kpi("Procurement Risk", s.procurement_at_risk, s.procurement_at_risk ? "bad" : "ok");
    var el = $("#clSubList"), items = C.subs.submittals;
    if (!items.length) { el.innerHTML = "<p class='empty'>" + (s.total ? "No submittals match these filters." : "No submittals on this job yet." + (can("submittals.manage") ? " Tap <b>+ New Submittal</b>." : "")) + "</p>"; return; }
    el.innerHTML = items.map(subCard).join("");
  }

  function subCard(x) {
    var mg = can("submittals.manage");
    return "<article class='cl-card" + (x.is_overdue || x.procurement_at_risk ? " late" : "") + "'>" +
      "<header class='cl-card-h'><div><h3>" + esc(x.label) + " &middot; " + esc(x.title) + "</h3><small>" +
      esc([x.csi_division ? "Div " + x.csi_division + (x.csi_title ? " " + x.csi_title : "") : "No CSI division", x.spec_section ? "Spec " + x.spec_section : "", x.vendor_or_sub || ""].filter(Boolean).join(" \u00b7 ")) +
      "</small></div><div class='cl-badges'>" + pill("sub", x.status, SUB_ST) + (x.is_overdue ? "<span class='tag cl-flag bad'>Overdue " + x.days_overdue + "d</span>" : "") +
      (x.procurement_at_risk ? "<span class='tag cl-flag bad'>Order by " + esc(short(x.order_by_date)) + "</span>" : "") + "</div></header>" +
      "<div class='cl-meta'><span>Submitted <b>" + esc(short(x.submitted_date)) + "</b></span><span>Due <b>" + esc(short(x.due_date)) + "</b></span>" +
      (x.reviewed_date ? "<span>Reviewed <b>" + esc(short(x.reviewed_date)) + "</b>" + (x.reviewed_by ? " by " + esc(x.reviewed_by) : "") + "</span>" : "") +
      (x.lead_time_days != null ? "<span>Lead time <b>" + x.lead_time_days + "</b> days</span>" : "") +
      (x.required_on_site_date ? "<span>On site <b>" + esc(short(x.required_on_site_date)) + "</b></span>" : "") +
      (x.order_by_date && !x.procurement_at_risk ? "<span>Order by <b>" + esc(short(x.order_by_date)) + "</b></span>" : "") + "</div>" +
      (x.reviewer_notes ? "<div class='cl-response'><b>Reviewer:</b> " + esc(x.reviewer_notes) + "</div>" : "") +
      (x.notes ? "<p class='cl-note'>" + esc(x.notes) + "</p>" : "") +
      (mg ? "<div class='cl-acts'>" + ((x.status === "revise_resubmit" || x.status === "rejected") ? "<button type='button' class='primary sm' data-cl-resub='" + x.id + "'>Resubmit (Rev " + (x.revision + 1) + ")</button>" : "") +
        "<button type='button' class='ghost sm' data-cl-edit-sub='" + x.id + "'>Review / Edit</button><button type='button' class='flag sm' data-cl-del-sub='" + x.id + "'>Delete</button></div>" : "") + "</article>";
  }

  function openSub(x) {
    var f = $("#clSubForm");
    C.editSub = x ? x.id : null; f.reset();
    $("#clSubTitle").textContent = x ? "Edit " + x.label + " - " + x.title : "New Submittal";
    ["title", "csi_division", "spec_section", "vendor_or_sub", "submitted_date", "due_date", "reviewed_date", "reviewed_by", "lead_time_days",
      "required_on_site_date", "reviewer_notes", "notes"].forEach(function (k) { f[k].value = x && x[k] != null ? x[k] : ""; });
    f.revision.value = x ? x.revision : 0; f.status.value = x ? x.status : "pending";
    show($("#clSubWrap"), true); f.title.focus(); scrollTo($("#clSubWrap"));
  }

  async function saveSub(ev) {
    ev.preventDefault();
    var f = ev.target;
    var body = { title: (f.title.value || "").trim(), csi_division: txt(f.csi_division.value), spec_section: txt(f.spec_section.value),
      vendor_or_sub: txt(f.vendor_or_sub.value), revision: intOrNull(f.revision.value) || 0, status: f.status.value,
      submitted_date: txt(f.submitted_date.value), due_date: txt(f.due_date.value), reviewed_date: txt(f.reviewed_date.value),
      reviewed_by: txt(f.reviewed_by.value), lead_time_days: intOrNull(f.lead_time_days.value),
      required_on_site_date: txt(f.required_on_site_date.value), reviewer_notes: txt(f.reviewer_notes.value), notes: txt(f.notes.value) };
    if (!body.title) { toast("A submittal needs a title", true); return; }
    if (C.editSub) await send("PATCH", "/v1/submittals/" + C.editSub, body);
    else await send("POST", "/v1/jobs/" + S.jobId + "/submittals", clean(body));
    toast(C.editSub ? "Submittal updated" : "Submittal created");
    show($("#clSubWrap"), false); C.editSub = null;
    await renderSubs();
  }

  /* ---------------- Punch lists ---------------- */
  async function loadPhotos() {
    if (C.photosJob === S.jobId || !can("photos.view")) return;
    try { C.photos = await api("/v1/job-photos?job_id=" + S.jobId); } catch (e) { C.photos = []; }
    C.photosJob = S.jobId;
  }
  function photoOptions(sel, cur) {
    sel.innerHTML = "<option value=''>- no photo -</option>" + (C.photos || []).map(function (p) {
      return "<option value='" + p.id + "'>#" + p.id + " \u00b7 " + esc(short(p.created_at)) + " \u00b7 " + esc(p.caption || p.category || "photo") + "</option>";
    }).join("");
    sel.value = cur ? String(cur) : "";
  }

  async function renderPunch() {
    var q = [], st = $("#clPunchStatus").value, rm = $("#clPunchRoom").value, tr = $("#clPunchTrade").value;
    if (st) q.push("status=" + encodeURIComponent(st));
    if (rm) q.push("room_location=" + encodeURIComponent(rm));
    if (tr) q.push("trade=" + encodeURIComponent(tr));
    C.punch = await api("/v1/jobs/" + S.jobId + "/punch-items" + (q.length ? "?" + q.join("&") : ""));
    var s = C.punch.summary, ready = s.retainage_release_ready && s.total > 0;
    var ban = $("#clRetainage");
    ban.className = "cl-retainage " + (ready ? "ok" : (s.total ? "hold" : "none"));
    ban.innerHTML = "<b>" + (ready ? "\u2705 Retainage release: READY" : (s.total ? "\u26d4 Retainage release: HOLD" : "\u2139\ufe0f Retainage release: no punch list yet")) + "</b><span>" + esc(s.retainage_status) + "</span>";
    $("#clPunchKpis").innerHTML = kpi("Total Items", s.total) + kpi("Open (all)", s.open_count + " <small>" + s.open + " open / " + s.in_progress + " in progress</small>", s.open_count ? "warn" : "ok") +
      kpi("Ready for Review", s.ready_for_review, s.ready_for_review ? "warn" : "") + kpi("Signed Off", s.signed_off_count + " <small>(" + Number(s.percent_complete || 0).toFixed(0) + "%)</small>", ready ? "ok" : "") +
      kpi("Critical Open", s.critical_open, s.critical_open ? "bad" : "ok") + kpi("Overdue", s.overdue, s.overdue ? "bad" : "ok");
    fillFilter($("#clPunchRoom"), C.punch.rooms, rm); fillFilter($("#clPunchTrade"), C.punch.trades, tr);
    $("#clRoomList").innerHTML = C.punch.rooms.map(function (r) { return "<option value='" + esc(r) + "'>"; }).join("");
    $("#clTradeList").innerHTML = C.punch.trades.map(function (r) { return "<option value='" + esc(r) + "'>"; }).join("");
    var el = $("#clPunchList"), items = C.punch.items;
    if (!items.length) { el.innerHTML = "<p class='empty'>" + (s.total ? "No punch items match these filters." : "No punch items on this job yet." + (can("punch.write") ? " Tap <b>+ Add Punch Item</b> during the walk." : "")) + "</p>"; return; }
    el.innerHTML = items.map(punchCard).join("");
  }
  function fillFilter(sel, vals, cur) {
    sel.innerHTML = "<option value=''>All</option>" + vals.map(function (v) { return "<option>" + esc(v) + "</option>"; }).join("");
    sel.value = cur && vals.indexOf(cur) >= 0 ? cur : "";
  }

  function punchCard(p) {
    var wr = can("punch.write"), mg = can("punch.manage"), done = p.status === "signed_off";
    var acts = [];
    if (!done && wr) {
      if (p.status === "open") acts.push("<button type='button' class='ghost sm' data-cl-pstat='in_progress' data-cl-pid='" + p.id + "'>Start</button>");
      if (p.status !== "ready_for_review") acts.push("<button type='button' class='ghost sm' data-cl-pstat='ready_for_review' data-cl-pid='" + p.id + "'>Ready for Review</button>");
    }
    if (!done && mg) acts.push("<button type='button' class='primary sm' data-cl-signoff='" + p.id + "'>&#10004; Sign Off</button>");
    if (done && mg) acts.push("<button type='button' class='ghost sm' data-cl-pstat='open' data-cl-pid='" + p.id + "'>Reopen</button>");
    if (wr && (!done || mg)) acts.push("<button type='button' class='ghost sm' data-cl-edit-punch='" + p.id + "'>Edit</button>");
    if (mg) acts.push("<button type='button' class='flag sm' data-cl-del-punch='" + p.id + "'>Delete</button>");
    return "<article class='cl-card pri-" + esc(p.priority) + (p.is_overdue ? " late" : "") + (done ? " done" : "") + "'>" +
      "<header class='cl-card-h'><div><h3>" + esc(p.item_number) + " &middot; " + esc(p.room_location || "General") + "</h3><small>" +
      esc([p.trade, p.csi_division ? "Div " + p.csi_division : ""].filter(Boolean).join(" \u00b7 ") || "No trade") + "</small></div>" +
      "<div class='cl-badges'>" + pill("pl", p.status, PL_ST) + "<span class='tag cl-pri " + esc(p.priority) + "'>" + esc(PRI[p.priority] || p.priority) + "</span>" +
      (p.is_overdue ? "<span class='tag cl-flag bad'>Overdue</span>" : "") + "</div></header>" +
      "<p class='cl-body'>" + esc(p.description) + "</p>" +
      "<div class='cl-meta'><span>Sub: <b>" + esc(p.assigned_sub_name || "-") + "</b>" + (p.assigned_sub_id ? " <small class='cl-portal'>portal</small>" : "") + "</span>" +
      "<span>Due <b>" + esc(short(p.due_date)) + "</b></span>" +
      (done ? "<span>Signed off by <b>" + esc(p.signed_off_by || "-") + "</b> " + esc(when(p.signed_off_at)) + "</span>" : "") + "</div>" +
      ((p.photo_url || p.signoff_photo_url) ? "<div class='cl-photos'>" +
        (p.photo_url ? "<a href='" + esc(p.photo_url) + "' target='_blank' rel='noopener'><img loading='lazy' alt='Issue photo' src='" + esc(p.photo_url) + "'><small>Issue</small></a>" : "") +
        (p.signoff_photo_url ? "<a href='" + esc(p.signoff_photo_url) + "' target='_blank' rel='noopener'><img loading='lazy' alt='Sign-off photo' src='" + esc(p.signoff_photo_url) + "'><small>Sign-off</small></a>" : "") + "</div>" : "") +
      (p.notes ? "<p class='cl-note'>" + esc(p.notes) + "</p>" : "") +
      (acts.length ? "<div class='cl-acts'>" + acts.join("") + "</div>" : "") + "</article>";
  }

  async function openPunch(p) {
    var f = $("#clPunchForm");
    C.editPunch = p ? p.id : null; f.reset();
    await loadPhotos();
    $("#clPunchTitle").textContent = p ? "Edit " + p.item_number : "Add Punch Item";
    ["description", "room_location", "trade", "csi_division", "assigned_sub_name", "due_date", "notes"].forEach(function (k) { f[k].value = p && p[k] != null ? p[k] : ""; });
    f.priority.value = p ? p.priority : "normal"; f.status.value = p ? p.status : "open";
    var subs = (C.punch && C.punch.assignable_subs) || [];
    f.assigned_sub_id.innerHTML = "<option value=''>- none -</option>" + subs.map(function (s) { return "<option value='" + s.user_id + "'>" + esc(s.label) + "</option>"; }).join("");
    f.assigned_sub_id.value = p && p.assigned_sub_id ? String(p.assigned_sub_id) : "";
    photoOptions(f.photo_id, p && p.photo_id);
    show($("#clPunchWrap"), true); f.description.focus(); scrollTo($("#clPunchWrap"));
  }

  async function savePunch(ev) {
    ev.preventDefault();
    var f = ev.target;
    var body = { description: (f.description.value || "").trim(), room_location: txt(f.room_location.value), trade: txt(f.trade.value),
      csi_division: txt(f.csi_division.value), priority: f.priority.value, status: f.status.value, due_date: txt(f.due_date.value),
      assigned_sub_id: f.assigned_sub_id.value ? Number(f.assigned_sub_id.value) : null, assigned_sub_name: txt(f.assigned_sub_name.value),
      photo_id: f.photo_id.value ? Number(f.photo_id.value) : null, notes: txt(f.notes.value) };
    if (!body.description) { toast("Describe the punch item", true); return; }
    if (body.status === "signed_off" && !can("punch.manage")) { toast("Only an owner, PM or superintendent can sign off", true); return; }
    if (C.editPunch) await send("PATCH", "/v1/punch-items/" + C.editPunch, body);
    else await send("POST", "/v1/jobs/" + S.jobId + "/punch-items", clean(body));
    toast(C.editPunch ? "Punch item updated" : "Punch item added");
    show($("#clPunchWrap"), false); C.editPunch = null;
    await renderPunch();
  }

  async function openSignoff(p) {
    var f = $("#clSignoffForm");
    C.signoff = p.id; f.reset();
    await loadPhotos();
    $("#clSignoffTitle").textContent = "Sign Off " + p.item_number + " - " + (p.room_location || "General");
    photoOptions(f.signoff_photo_id, null);
    show($("#clSignoffWrap"), true); scrollTo($("#clSignoffWrap"));
  }

  async function saveSignoff(ev) {
    ev.preventDefault();
    var f = ev.target;
    var body = clean({ signed_off_by: txt(f.signed_off_by.value), signoff_photo_id: f.signoff_photo_id.value ? Number(f.signoff_photo_id.value) : null, notes: txt(f.notes.value) });
    await send("POST", "/v1/punch-items/" + C.signoff + "/sign-off", body);
    toast("Punch item signed off");
    show($("#clSignoffWrap"), false); C.signoff = null;
    await renderPunch();
  }

  /* ---------------- events ---------------- */
  function find(list, id) { return (list || []).find(function (x) { return String(x.id) === String(id); }); }
  function onClick(ev) {
    var b = ev.target.closest("button");
    if (!b || !$("#tab-closeout") || !$("#tab-closeout").contains(b)) return;
    var d = b.dataset, run = function (p) { Promise.resolve(p).catch(fail); };
    if (d.clSub) return showSub(d.clSub);
    if (d.clRfiPdf) return run(download("/v1/rfis/" + d.clRfiPdf + "/pdf", "Calhoun-Co-RFI.pdf"));
    if (d.clEditRfi) return openRfi(find(C.rfis && C.rfis.rfis, d.clEditRfi));
    if (d.clDelRfi) { if (!confirm("Delete this RFI? This can't be undone.")) return; return run(api("/v1/rfis/" + d.clDelRfi, { method: "DELETE" }).then(function () { toast("RFI deleted"); return renderRfis(); })); }
    if (d.clEditSub) return openSub(find(C.subs && C.subs.submittals, d.clEditSub));
    if (d.clResub) return run(send("POST", "/v1/submittals/" + d.clResub + "/resubmit", {}).then(function (x) { toast("Resubmitted as Rev " + x.revision); return renderSubs(); }));
    if (d.clDelSub) { if (!confirm("Delete this submittal? This can't be undone.")) return; return run(api("/v1/submittals/" + d.clDelSub, { method: "DELETE" }).then(function () { toast("Submittal deleted"); return renderSubs(); })); }
    var items = C.punch && C.punch.items;
    if (d.clEditPunch) return run(openPunch(find(items, d.clEditPunch)));
    if (d.clSignoff) return run(openSignoff(find(items, d.clSignoff)));
    if (d.clPstat) return run(send("PATCH", "/v1/punch-items/" + d.clPid, { status: d.clPstat }).then(function () { toast("Marked " + PL_ST[d.clPstat]); return renderPunch(); }));
    if (d.clDelPunch) { if (!confirm("Delete this punch item? This can't be undone.")) return; return run(api("/v1/punch-items/" + d.clDelPunch, { method: "DELETE" }).then(function () { toast("Punch item deleted"); return renderPunch(); })); }
  }

  function init() {
    if (!$("#tab-closeout")) return;
    document.addEventListener("click", onClick);
    $("#clNewRfi").addEventListener("click", function () { openRfi(null); });
    $("#clRfiCancel").addEventListener("click", function () { show($("#clRfiWrap"), false); C.editRfi = null; });
    $("#clRfiForm").addEventListener("submit", function (ev) { saveRfi(ev).catch(fail); });
    $("#clRfiLogPdf").addEventListener("click", function () { if (!S.jobId) return toast("Pick a job first", true); download("/v1/jobs/" + S.jobId + "/rfis/log.pdf", "Calhoun-Co-RFI-Log.pdf").catch(fail); });
    $("#clNewSub").addEventListener("click", function () { openSub(null); });
    $("#clSubCancel").addEventListener("click", function () { show($("#clSubWrap"), false); C.editSub = null; });
    $("#clSubForm").addEventListener("submit", function (ev) { saveSub(ev).catch(fail); });
    $("#clNewPunch").addEventListener("click", function () { openPunch(null).catch(fail); });
    $("#clPunchCancel").addEventListener("click", function () { show($("#clPunchWrap"), false); C.editPunch = null; });
    $("#clPunchForm").addEventListener("submit", function (ev) { savePunch(ev).catch(fail); });
    $("#clSignoffCancel").addEventListener("click", function () { show($("#clSignoffWrap"), false); C.signoff = null; });
    $("#clSignoffForm").addEventListener("submit", function (ev) { saveSignoff(ev).catch(fail); });
    $("#clPunchPdf").addEventListener("click", function () { if (!S.jobId) return toast("Pick a job first", true); download("/v1/jobs/" + S.jobId + "/punch-list.pdf", "Calhoun-Co-Punch-List.pdf").catch(fail); });
    $("#clRfiForm").official_response.addEventListener("input", function (ev) { var f = ev.target.form; if (ev.target.value.trim() && f.status.value === "open") f.status.value = "answered"; });
    ["#clRfiStatus", "#clRfiCsi"].forEach(function (s) { $(s).addEventListener("change", function () { renderRfis().catch(fail); }); });
    ["#clSubStatus", "#clSubCsi"].forEach(function (s) { $(s).addEventListener("change", function () { renderSubs().catch(fail); }); });
    ["#clPunchStatus", "#clPunchRoom", "#clPunchTrade"].forEach(function (s) { $(s).addEventListener("change", function () { renderPunch().catch(fail); }); });
    window.addEventListener("co:tab", function (ev) { if (ev.detail === "closeout") setTimeout(function () { showSub(C.sub); }, 0); });
    window.addEventListener("co:signed-in", applyPerms);
    window.addEventListener("co:refs", function () { C.photosJob = null; if (paneOn()) setTimeout(function () { render().catch(fail); }, 0); });
    var js = $("#jobSelect");
    if (js) js.addEventListener("change", function () { C.photosJob = null; setTimeout(function () { render().catch(fail); }, 0); });
    var rb = $("#refreshBtn");
    if (rb) rb.addEventListener("click", function () { C.photosJob = null; setTimeout(function () { render().catch(fail); }, 0); });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
