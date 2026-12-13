/* Contractor Ops - Phase 8: invite / reset links (onboarding screen + admin), subcontractor portal, office view of
   subcontractor uploads. Uses app.js helpers ($, $$, esc, api, S, can, toast, fail, ROLE_LABEL, refreshAll, showTab). */
"use strict";
const DOC_LABEL = { coi: "COI (insurance)", w9: "W-9", invoice: "Invoice / Pay App", photo: "Progress Photo", other: "Other" };
const fmtSize = n => (n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB");
const fmtWhen = iso => new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const SP_JH = { "Content-Type": "application/json" };
function docRow(d, who) {
  return '<div class="item"><div><div class="t">' + esc(d.title) + ' <span class="tag">' + esc(DOC_LABEL[d.doc_type] || d.doc_type) + "</span></div>" +
    '<div class="m">' + (who ? esc(d.uploader_name) + " &middot; " : "") + esc(d.file_name) + " &middot; " + fmtSize(d.file_size) + " &middot; " + esc(fmtWhen(d.created_at)) +
    (d.notes ? " &middot; " + esc(d.notes) : "") + "</div></div>" +
    '<div class="acts"><a class="btnlink" href="' + esc(d.file_url) + '" target="_blank" rel="noopener">Open</a><a class="btnlink" href="' + esc(d.file_url) + '?download=true">Download</a></div></div>';
}
async function copyText(text, input) {
  try { await navigator.clipboard.writeText(text); return true; }
  catch (_) { if (input) { input.focus(); input.select(); try { return document.execCommand("copy"); } catch (__) {} } return false; }
}

/* ---------- 1. invite / reset onboarding: /?invite=<token> ---------- */
(function () {
  const view = $("#inviteView");
  const token = new URLSearchParams(location.search).get("invite");
  if (!view || !token) return;
  const form = $("#inviteForm"), msg = $("#inviteMsg");
  view.hidden = false; document.body.classList.add("locked");
  const clearUrl = () => history.replaceState(null, "", location.pathname + location.hash);
  (async () => {
    try {
      const res = await fetch("/v1/auth/invite-info?token=" + encodeURIComponent(token));
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.detail || "This link isn't valid.");
      $("#inviteTitle").textContent = j.kind === "reset" ? "Reset Your Password" : "Welcome \u2014 Set Your Password";
      $("#inviteWho").innerHTML = "<b>" + esc(j.display_name) + "</b><span>" + esc(j.email) + "</span><small>" +
        esc(ROLE_LABEL[j.role] || j.role) + (j.company_name ? " &middot; " + esc(j.company_name) : "") + "</small>";
      form.hidden = false; form.elements.password.focus();
    } catch (e) {
      $("#inviteTitle").textContent = "Link not valid";
      msg.textContent = e.message === "Failed to fetch" ? "You're offline - open the link again when you have signal." : e.message;
      $("#inviteToLogin").hidden = false;
    }
  })();
  $("#inviteToLogin").addEventListener("click", () => { clearUrl(); view.hidden = true; refreshAll(); });
  form.addEventListener("submit", async e => {
    e.preventDefault();
    const pw = form.elements.password.value, pw2 = form.elements.confirm.value, btn = $("button[type=submit]", form);
    msg.textContent = "";
    if (pw.length < 8) return (msg.textContent = "Use at least 8 characters.");
    if (pw !== pw2) return (msg.textContent = "The two passwords don't match.");
    btn.disabled = true;
    try {
      const res = await fetch("/v1/auth/accept-invite", { method: "POST", credentials: "same-origin", headers: SP_JH, body: JSON.stringify({ token, password: pw }) });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.detail || res.statusText);
      form.reset(); clearUrl(); view.hidden = true; document.body.classList.remove("locked");
      await refreshAll();
      toast("Welcome, " + j.user.display_name + "! You're signed in.");
    } catch (err) { msg.textContent = err.message === "Failed to fetch" ? "You're offline - try again when you have signal." : err.message; }
    finally { btn.disabled = false; }
  });
})();

/* ---------- 2. subcontractor portal (role = subcontractor) ---------- */
const SP = { jobs: [] };
async function renderSubPortal() {
  if (!S.me || S.me.role !== "subcontractor") return;
  showTab(location.hash === "#chat" ? "chat" : "myjobs");
  SP.jobs = await api("/v1/subportal/jobs");
  $("#subJobs").innerHTML = SP.jobs.length ? SP.jobs.map(j => '<div class="item"><div><div class="t">' + esc(j.code) + " &middot; " + esc(j.name) + "</div>" +
    '<div class="m">' + esc([j.city, j.state].filter(Boolean).join(", ")) + ' &middot; <span class="tag">' + esc(j.status) + "</span>" +
    (j.vendor_name ? " &middot; " + esc(j.vendor_name) : "") + '</div></div><div class="acts"><button class="ghost sm" data-subjob="' + j.id + '">Upload</button></div></div>').join("")
    : "<div class='empty'>No jobs assigned yet. Your project manager will add you to a job.</div>";
  const sel = $("#subDocForm").elements.job_id, keep = sel.value;
  sel.innerHTML = SP.jobs.map(j => '<option value="' + j.id + '">' + esc(j.code + " - " + j.name) + "</option>").join("");
  if (keep && SP.jobs.some(j => String(j.id) === keep)) sel.value = keep;
  $("#subDocForm").hidden = !SP.jobs.length;
  await renderSubDocs();
  if (typeof window.renderSubPunch === "function") await window.renderSubPunch();
  if (typeof window.renderSubPlans === "function") await window.renderSubPlans();
}
async function renderSubDocs() {
  const jid = $("#subDocForm").elements.job_id.value;
  if (!jid) { $("#subDocList").innerHTML = ""; return; }
  const docs = await api("/v1/subportal/jobs/" + jid + "/docs");
  $("#subDocList").innerHTML = docs.length ? docs.map(d => docRow(d, false)).join("") : "<div class='empty'>Nothing uploaded for this job yet.</div>";
}
document.addEventListener("click", e => {
  const b = e.target.closest("[data-subjob]"); if (!b) return;
  $("#subDocForm").elements.job_id.value = b.dataset.subjob; renderSubDocs().catch(fail);
  $("#subDocForm").scrollIntoView({ behavior: "smooth", block: "start" });
});
$("#subDocForm").elements.job_id.addEventListener("change", () => renderSubDocs().catch(fail));
$("#subDocForm").elements.file.addEventListener("change", e => {
  const f = e.target.files[0];
  if (f && f.size > 10 * 1024 * 1024) { toast("That file is over 10 MB - choose a smaller one", true); e.target.value = ""; }
  $("#subFileLabel").textContent = f && e.target.value ? "\u{1F4CE} " + f.name + " (" + fmtSize(f.size) + ")" : "\u{1F4CE} Choose a PDF or photo (max 10 MB)";
});
$("#subDocForm").addEventListener("submit", async e => {
  e.preventDefault();
  const f = e.target, el = f.elements, btn = $("button[type=submit]", f);
  if (!el.file.files[0]) return toast("Choose a file first", true);
  const fd = new FormData();
  fd.append("doc_type", el.doc_type.value); fd.append("title", el.title.value.trim()); fd.append("notes", el.notes.value.trim());
  fd.append("file", el.file.files[0]);
  btn.disabled = true;
  try {
    await api("/v1/subportal/jobs/" + el.job_id.value + "/docs", { method: "POST", body: fd });
    toast("Uploaded - the office can see it now"); el.title.value = ""; el.notes.value = ""; el.file.value = "";
    $("#subFileLabel").textContent = "\u{1F4CE} Choose a PDF or photo (max 10 MB)";
    await renderSubDocs();
  } catch (err) { fail(err); } finally { btn.disabled = false; }
});

/* ---------- 3. office: subcontractor uploads on the selected job ---------- */
async function renderSubUploads() {
  if (!S.me || !can("subs.view") || S.me.role === "subcontractor" || !S.jobId) { if ($("#subUploads")) $("#subUploads").innerHTML = ""; return; }
  const docs = await api("/v1/jobs/" + S.jobId + "/sub-docs");
  $("#subUploads").innerHTML = docs.length ? docs.map(d => docRow(d, true)).join("") : "<div class='empty'>No COIs, W-9s, invoices or photos from subcontractors on this job yet.</div>";
}
window.addEventListener("co:signed-in", () => setTimeout(() => renderSubUploads().catch(() => {}), 300));
$("#jobSelect").addEventListener("change", () => renderSubUploads().catch(fail));
$("#refreshBtn").addEventListener("click", () => renderSubUploads().catch(() => {}));

/* ---------- 4. admin: invite links, reset links, subcontractor job access ---------- */
function inviteJobBoxes() {
  return S.jobs.filter(j => j.status !== "completed").map(j => '<label class="inline"><input type="checkbox" name="job_ids" value="' + j.id + '"> ' + esc(j.job_number + " - " + j.name) + "</label>").join("")
    || "<p class='fine'>No open jobs yet.</p>";
}
function showLink(r) {
  $("#inviteResult").hidden = false;
  $("#inviteLink").value = r.invite_url;
  $("#inviteResultMsg").innerHTML = (r.kind === "reset" ? "Password-reset link" : "Invite link") + " for <b>" + esc(r.display_name) + "</b> (" + esc(r.email) + ") &middot; works once &middot; expires " + esc(fmtWhen(r.expires_at)) +
    ". Text or email it to them - it won't be shown again.";
  $("#inviteResult").scrollIntoView({ behavior: "smooth", block: "nearest" });
}
async function renderInviteAdmin() {
  if (!can("users.manage") || !$("#newInviteForm")) return;
  const f = $("#newInviteForm");
  const roleSel = f.elements.role, keep = roleSel.value || "field";
  roleSel.innerHTML = ROLES.filter(r => r !== "owner" || S.me.role === "owner").map(r => '<option value="' + r + '">' + esc(ROLE_LABEL[r] || r) + "</option>").join("");
  roleSel.value = keep;
  f.elements.employee_id.innerHTML = "<option value=''>- not linked -</option>" + (SETUP.crew || []).map(e => '<option value="' + e.id + '">' + esc(e.name) + "</option>").join("");
  $("#inviteJobs").innerHTML = inviteJobBoxes();
  syncInviteRole();
  const inv = await api("/v1/auth/invites");
  const pending = inv.filter(i => i.status === "pending");
  $("#invitesTable").innerHTML = pending.length ? "<thead><tr><th>Person</th><th>Role</th><th>Type</th><th>Expires</th><th></th></tr></thead><tbody>" + pending.map(i =>
    "<tr><td>" + esc(i.display_name) + "<br><small class='fine'>" + esc(i.email) + "</small></td><td>" + esc(ROLE_LABEL[i.role] || i.role) + "</td><td>" + i.kind +
    "</td><td><small>" + esc(fmtWhen(i.expires_at)) + "</small></td><td><button class='ghost sm' data-revoke='" + i.id + "'>Revoke</button></td></tr>").join("") + "</tbody>"
    : "<tbody><tr><td class='empty'>No open invite links.</td></tr></tbody>";
  if (can("subs.view")) await renderSubsAdmin();
}
function syncInviteRole() {
  const f = $("#newInviteForm"), r = f.elements.role.value;
  $("#inviteSubBox").hidden = r !== "subcontractor";
  f.elements.employee_id.closest("label").hidden = r === "subcontractor";
}
$("#newInviteForm").elements.role.addEventListener("change", syncInviteRole);
$("#newInviteForm").addEventListener("submit", async e => {
  e.preventDefault();
  const el = e.target.elements, role = el.role.value;
  const body = { email: el.email.value.trim(), display_name: el.display_name.value.trim(), role };
  if (role === "subcontractor") { body.job_ids = $$("input[name=job_ids]:checked", e.target).map(c => +c.value); body.vendor_name = el.vendor_name.value.trim(); }
  else if (el.employee_id.value) body.employee_id = +el.employee_id.value;
  try { const r = await api("/v1/auth/invites", { method: "POST", headers: SP_JH, body: JSON.stringify(body) }); showLink(r); e.target.reset(); syncInviteRole(); renderInviteAdmin().catch(fail); }
  catch (err) { fail(err); }
});
$("#copyInvite").addEventListener("click", async () => { toast((await copyText($("#inviteLink").value, $("#inviteLink"))) ? "Link copied - paste it in a text or email" : "Press and hold the link to copy it", false); });
document.addEventListener("click", async e => {
  const rs = e.target.closest("[data-userreset]"), rv = e.target.closest("[data-revoke]");
  if (rs) {
    try { const r = await api("/v1/auth/invites", { method: "POST", headers: SP_JH, body: JSON.stringify({ kind: "reset", user_id: +rs.dataset.userreset }) }); showLink(r); renderInviteAdmin().catch(fail); }
    catch (err) { fail(err); }
  } else if (rv) {
    try { await api("/v1/auth/invites/" + rv.dataset.revoke, { method: "DELETE" }); toast("Link revoked"); renderInviteAdmin().catch(fail); } catch (err) { fail(err); }
  }
});
async function renderSubsAdmin() {
  const box = $("#subsAdmin"); if (!box) return;
  const subs = await api("/v1/subcontractors"), manage = can("subs.manage");
  const open = S.jobs.filter(j => j.status !== "completed");
  box.innerHTML = subs.length ? subs.map(s => '<div class="item subadm"><div><div class="t">' + esc(s.display_name) + (s.active ? "" : ' <span class="tag flagged">off</span>') + "</div>" +
    '<div class="m">' + esc(s.email) + (s.jobs[0] && s.jobs[0].vendor_name ? " &middot; " + esc(s.jobs[0].vendor_name) : "") + "</div><div class='subjobs'>" +
    open.map(j => '<label class="inline"><input type="checkbox" data-subuser="' + s.user_id + '" data-subjobid="' + j.id + '"' + (s.jobs.some(x => x.job_id === j.id) ? " checked" : "") + (manage ? "" : " disabled") + "> " + esc(j.job_number) + "</label>").join("") +
    "</div></div></div>").join("") : "<div class='empty'>No subcontractor logins yet - create an invite link with role Subcontractor.</div>";
}
document.addEventListener("change", async e => {
  const c = e.target.closest("[data-subuser]"); if (!c) return;
  const u = c.dataset.subuser, j = c.dataset.subjobid;
  try {
    if (c.checked) await api("/v1/subcontractors/" + u + "/jobs", { method: "POST", headers: SP_JH, body: JSON.stringify({ job_ids: [+j] }) });
    else await api("/v1/subcontractors/" + u + "/jobs/" + j, { method: "DELETE" });
    toast(c.checked ? "Job access added" : "Job access removed");
  } catch (err) { c.checked = !c.checked; fail(err); }
});


/* ---------- 5. Phase 21 (v8.6.0): subcontractor punch list (assigned items only, internal notes hidden by the server) ----------
   A sub can mark its own items In Progress or Ready for Review; only Calhoun & Co (owner / PM / super) signs them off. */
(function () {
  var PL_LABEL = { open: "Open", in_progress: "In Progress", ready_for_review: "Ready for Review", signed_off: "Signed Off" };
  var PRI_LABEL = { low: "Low", normal: "Normal", high: "High", critical: "Critical" };
  function card(p) {
    var done = p.status === "signed_off";
    var acts = done ? "" : (p.status === "open" ? "<button type='button' class='ghost sm' data-subpunch='" + p.id + "' data-subpunch-st='in_progress'>Start</button>" : "") +
      (p.status !== "ready_for_review" ? "<button type='button' class='primary sm' data-subpunch='" + p.id + "' data-subpunch-st='ready_for_review'>Ready for Review</button>" : "<span class='fine'>Waiting for Calhoun &amp; Co sign-off</span>");
    return "<article class='cl-card pri-" + esc(p.priority) + (p.is_overdue ? " late" : "") + (done ? " done" : "") + "'>" +
      "<header class='cl-card-h'><div><h3>" + esc(p.item_number) + " &middot; " + esc(p.room_location || "General") + "</h3><small>" + esc(p.job_number + " - " + p.job_name) +
      (p.trade ? " &middot; " + esc(p.trade) : "") + "</small></div><div class='cl-badges'><span class='tag cl-pill pl-" + esc(p.status) + "'>" + esc(PL_LABEL[p.status] || p.status) + "</span>" +
      "<span class='tag cl-pri " + esc(p.priority) + "'>" + esc(PRI_LABEL[p.priority] || p.priority) + "</span>" + (p.is_overdue ? "<span class='tag cl-flag bad'>Overdue</span>" : "") + "</div></header>" +
      "<p class='cl-body'>" + esc(p.description) + "</p>" +
      "<div class='cl-meta'><span>Due <b>" + esc(p.due_date || "-") + "</b></span>" + (done ? "<span>Signed off by <b>" + esc(p.signed_off_by || "-") + "</b></span>" : "") + "</div>" +
      (p.photo_url ? "<div class='cl-photos'><a href='" + esc(p.photo_url) + "' target='_blank' rel='noopener'><img loading='lazy' alt='Issue photo' src='" + esc(p.photo_url) + "'><small>Issue</small></a></div>" : "") +
      (acts ? "<div class='cl-acts'>" + acts + "</div>" : "") + "</article>";
  }
  async function renderSubPunch() {
    var box = $("#subPunchList");
    if (!box || !S.me || S.me.role !== "subcontractor") return;
    var d = await api("/v1/subportal/punch-items");
    box.innerHTML = d.items.length ? d.items.map(card).join("") : "<div class='empty'>No punch items assigned to you right now.</div>";
  }
  window.renderSubPunch = renderSubPunch;
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-subpunch]"); if (!b) return;
    var st = b.dataset.subpunchSt;
    api("/v1/subportal/punch-items/" + b.dataset.subpunch, { method: "PATCH", headers: SP_JH, body: JSON.stringify({ status: st }) })
      .then(function () { toast(st === "ready_for_review" ? "Marked ready for review - Calhoun & Co will inspect and sign off" : "Marked in progress"); return renderSubPunch(); })
      .catch(fail);
  });
})();


/* ---------- 6. Phase 22 (v8.7.0): Stamped Plans (IFC) - current stamped / as-built sheets on my assigned jobs ----------
   The server only ever returns current sheets that are stamped IFC or as-built (never drafts, sheets out for PE stamp or
   superseded revisions) and strips internal notes. One-tap View (opens inline) or Download. */
(function () {
  var DISC = { architectural: "Architectural", structural: "Structural", mechanical: "Mechanical", electrical: "Electrical",
    plumbing: "Plumbing", fire_life_safety: "Fire / Life Safety", civil: "Civil", interior: "Interior", other: "Other" };
  function card(s) {
    var b = s.stamp_status === "as_built" ? "<span class='pl-badge pl-asbuilt'>AS-BUILT</span>" : "<span class='pl-badge pl-ifc'>&#10004; STAMPED &mdash; IFC</span>";
    return "<article class='pl-card " + (s.stamp_status === "as_built" ? "built" : "ok") + "'><header class='pl-card-h'><div><h3>" + esc(s.sheet_number) +
      " <span class='pl-rev'>" + esc(s.revision_display) + (s.revision_label ? " &middot; " + esc(s.revision_label) : "") + "</span></h3>" +
      "<p class='pl-title'>" + esc(s.title || "") + "</p></div>" + b + "</header>" +
      "<div class='pl-meta'><span>" + esc(s.job_number + " - " + s.job_name) + "</span><span>" + esc(DISC[s.discipline] || s.discipline) + "</span>" +
      (s.engineer_name ? "<span>Engineer <b>" + esc(s.engineer_name) + "</b></span>" : "") +
      (s.stamped_date ? "<span>Stamped <b>" + esc(s.stamped_date) + "</b></span>" : "") + "</div>" +
      "<div class='pl-acts'><a class='btnlink pl-open' href='" + esc(s.file_url) + "' target='_blank' rel='noopener'>View</a>" +
      "<button type='button' class='ghost sm' data-subplan-dl='" + s.id + "' data-subplan-name='" + esc(s.file_name) + "'>&#8681; Download</button></div></article>";
  }
  async function renderSubPlans() {
    var box = $("#subPlansList");
    if (!box || !S.me || S.me.role !== "subcontractor") return;
    var d = await api("/v1/subportal/plans");
    box.innerHTML = d.sheets.length ? d.sheets.map(card).join("") : "<div class='empty'>No stamped drawings have been issued for your jobs yet.</div>";
  }
  window.renderSubPlans = renderSubPlans;
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-subplan-dl]"); if (!b) return;
    download("/v1/subportal/plans/" + b.dataset.subplanDl + "/file?download=true", b.dataset.subplanName || "plan-sheet").catch(fail);
  });
})();
