/* Contractor Ops v8.30.0: owner screens for tester logins, the render change log, the approval queue and the tester summary;
   plus small tester-mode tweaks on the Rendering tab. Uses app.js helpers ($, $$, esc, api, S, toast, fail). */
"use strict";
(function () {
  const JSONH = { "Content-Type": "application/json" };
  const isOwner = () => S.me && (S.me.role === "owner" || S.me.kind !== "user");
  const isStaff = () => isOwner() || (S.me && ["pm", "bookkeeper", "superintendent"].includes(S.me.role));
  const when = iso => { try { return new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }); } catch (_) { return iso || ""; } };
  const OUT = { previewed: "Previewed (not confirmed)", kept: "Kept", cancelled: "Cancelled", reverted: "Reverted (went back)",
                not_possible: "Couldn't do it", expired: "Expired" };

  async function renderTesters() {
    const box = $("#tfTesterTable"); if (!box || !isStaff()) return;
    const d = await api("/v1/render-feedback/testers");
    $("#tfMonth").textContent = d.month;
    box.innerHTML = "<thead><tr><th>Tester</th><th>Finals per window</th><th>Drafts per window</th><th>Window (hours)</th><th>Used in window</th><th>Projects</th><th>Last sign-in</th><th>On</th><th></th></tr></thead><tbody>" +
      (d.testers.length ? d.testers.map(t => '<tr data-tester="' + t.id + '"><td class="div">' + esc(t.name) + '<br><small class="useremail">' + esc(t.email) + "</small>" +
        (t.notes ? '<br><small class="fine">' + esc(t.notes) + "</small>" : "") + "</td>" +
        '<td><input type="number" min="0" max="10000" name="fcap" value="' + t.window_final_cap + '" style="width:5em" aria-label="Final renders per window"></td>' +
        '<td><input type="number" min="0" max="10000" name="dcap" value="' + t.window_draft_cap + '" style="width:5em" aria-label="Drafts per window"></td>' +
        '<td><input type="number" min="1" max="168" name="whrs" value="' + t.window_hours + '" style="width:4em" aria-label="Window hours"></td>' +
        "<td>" + t.finals_in_window + " of " + t.window_final_cap + " finals &middot; " + t.drafts_in_window + " of " + t.window_draft_cap + " drafts in " + t.window_hours + " h</td>" +
        "<td>" + t.projects + "</td><td><small>" + (t.last_login_at ? esc(when(t.last_login_at)) : "never") + "</small></td>" +
        '<td><label class="switch"><input type="checkbox" name="active"' + (t.active ? " checked" : "") + '><span></span></label></td>' +
        '<td class="acts"><button class="ok sm" data-tfsave="' + t.id + '">Save</button>' + (isOwner() ? ' <button class="ghost sm" data-tfpw="' + t.id + '">Set PW</button>' : '') + '</td></tr>').join("")
        : '<tr><td colspan="7" class="empty">No tester logins yet.</td></tr>') + "</tbody>";
    let rq = $("#tfLimitRequests");
    if (!rq) { rq = document.createElement("div"); rq.id = "tfLimitRequests"; box.closest("table").parentNode.after(rq); }
    const reqs = d.limit_requests || [];
    rq.innerHTML = "<h3>Need more? bonus grants</h3>" + (reqs.length ? "<ul>" + reqs.map(q => "<li><b>" + esc(q.name) + "</b> (" + esc(q.email) + ") got " +
      (q.bonus_finals || 0) + " bonus finals and " + (q.bonus_drafts || 0) + " bonus drafts &middot; <small>" + esc(q.at_ct) + "</small></li>").join("") + "</ul>" : '<p class="fine">No bonus grants yet.</p>');
  }

  function exHtml(e) {
    return '<li><b>' + esc(e.who) + "</b> (" + esc(e.role) + ", " + esc(when(e.when)) + ", " + esc(e.project) + '): "' + esc(e.instruction) + '" <small class="fine">' + esc(OUT[e.outcome] || e.outcome) + "</small>" +
      '<div class="tfimgs">' + (e.before_image_url ? '<a href="' + e.before_image_url + '" target="_blank" rel="noopener"><img src="' + e.before_image_url + '" alt="Before" loading="lazy"><small>Before #' + "</small></a>" : "") +
      (e.after_image_url ? '<a href="' + e.after_image_url + '" target="_blank" rel="noopener"><img src="' + e.after_image_url + '" alt="After" loading="lazy"></a>' : "") + "</div></li>";
  }

  async function renderQueue() {
    const box = $("#tfQueue"); if (!box || !isOwner()) return;
    const st = $("#tfQueueStatus").value || "pending";
    const d = await api("/v1/render-feedback/queue?status=" + encodeURIComponent(st));
    $("#tfQueueCounts").textContent = d.counts.pending + " waiting, " + d.counts.approved + " approved, " + d.counts.rejected + " rejected";
    box.innerHTML = d.items.length ? d.items.map((q, i) => '<div class="tfq card" data-key="' + esc(q.fix_key) + '"><div class="rnhead"><h3>' + (i + 1) + ". " + esc(q.label) + "</h3>" +
      '<span class="tag ' + (q.status === "approved" ? "approved" : q.status === "rejected" ? "flagged" : "") + '">' + esc(q.status) + "</span></div>" +
      "<p><strong>" + q.count + "</strong> requests from <strong>" + q.people + "</strong> people &middot; kept " + q.kept + " &middot; reverted " + q.reverted + (q.could_not ? " &middot; couldn't do " + q.could_not : "") + "</p>" +
      (q.decided_by ? '<p class="fine">' + esc(q.status) + " by " + esc(q.decided_by) + " " + esc(when(q.decided_at)) + (q.decision_note ? " - " + esc(q.decision_note) : "") + "</p>" : "") +
      "<details><summary>Examples</summary><ul>" + q.examples.map(exHtml).join("") + "</ul></details>" +
      '<div class="rnacts">' + (q.status !== "approved" ? '<button type="button" class="primary sm" data-tfapprove="' + esc(q.fix_key) + '">&#10003; Approve as default</button>' : "") +
      (q.status !== "rejected" ? '<button type="button" class="sm" data-tfreject="' + esc(q.fix_key) + '">Reject</button>' : "") +
      (q.status !== "pending" ? '<button type="button" class="ghost sm" data-tfpending="' + esc(q.fix_key) + '">Back to waiting</button>' : "") +
      (q.status === "approved" ? '<label class="fine"><input type="checkbox" data-tfengine="' + q.suggestion_id + '"' + (q.engine_default_done ? " checked" : "") + "> Built into the render defaults</label>" : "") +
      "</div></div>").join("") : '<p class="empty">Nothing ' + esc(st === "all" ? "here" : st) + ". A fix shows up here once at least " + d.min_people + " different people have asked for it.</p>";
  }

  async function renderLog() {
    const box = $("#tfLogTable"); if (!box || !isOwner()) return;
    const d = await api("/v1/render-feedback/log?days=" + ($("#tfDays").value || 7) + "&limit=200");
    box.innerHTML = "<thead><tr><th>When</th><th>Who</th><th>Project</th><th>What they typed</th><th>How the app read it</th><th>Before / after</th><th>Result</th></tr></thead><tbody>" +
      (d.entries.length ? d.entries.map(e => "<tr><td><small>" + esc(when(e.when)) + "</small></td><td>" + esc(e.who) + '<br><small class="fine">' + esc(e.role) + "</small></td><td><small>" + esc(e.project) + "</small></td>" +
        "<td>" + esc(e.instruction) + "</td><td><small>" + esc((e.could_not_detail && e.outcome === "not_possible") ? e.could_not_detail : e.interpreted).replace(/\\n|\\\\n/g, "<br>") + "</small></td>" +
        "<td>" + (e.before_image_url ? '<a href="' + e.before_image_url + '" target="_blank" rel="noopener">#' + e.before_render_id + "</a>" : "") +
        (e.after_image_url ? ' / <a href="' + e.after_image_url + '" target="_blank" rel="noopener">#' + e.after_render_id + "</a>" : "") + "</td>" +
        "<td>" + esc(OUT[e.outcome] || e.outcome) + (e.could_not && e.outcome !== "not_possible" ? '<br><small class="fine">partly not possible</small>' : "") + "</td></tr>").join("")
        : '<tr><td colspan="7" class="empty">No change requests in this period.</td></tr>') + "</tbody>";
  }

  async function renderSummary() {
    const box = $("#tfSummary"); if (!box || !isOwner()) return;
    const days = $("#tfDays").value || 7;
    const txt = await (await fetch("/v1/render-feedback/summary?days=" + days + "&format=text", { credentials: "same-origin" })).text();
    box.textContent = txt;
  }

  async function renderAll() {
    if (!isStaff() || !$("#tfPanel")) return;
    $("#tfPanel").hidden = false;
    for (const f of [renderTesters, renderQueue, renderLog, renderSummary]) { try { await f(); } catch (e) { fail(e); } }
  }
  window.addEventListener("co:refs", () => { renderAll(); });

  document.addEventListener("click", async ev => {
    const sv = ev.target.closest("[data-tfsave]"), pw = ev.target.closest("[data-tfpw]");
    const ap = ev.target.closest("[data-tfapprove]"), rj = ev.target.closest("[data-tfreject]"), pd = ev.target.closest("[data-tfpending]");
    try {
      if (sv) {
        const tr = sv.closest("tr");
        await api("/v1/render-feedback/testers/" + sv.dataset.tfsave, { method: "PATCH", headers: JSONH,
          body: JSON.stringify(isOwner() ? { window_final_cap: +tr.querySelector('[name="fcap"]').value, window_draft_cap: +tr.querySelector('[name="dcap"]').value, window_hours: +tr.querySelector('[name="whrs"]').value, active: tr.querySelector('[name="active"]').checked }
            : { window_final_cap: +tr.querySelector('[name="fcap"]').value, window_draft_cap: +tr.querySelector('[name="dcap"]').value, window_hours: +tr.querySelector('[name="whrs"]').value }) });
        toast("Tester saved"); await renderTesters();
      } else if (pw) {
        const p = prompt("New password for this tester (min 8 characters). Only this tester login is changed.");
        if (!p) return;
        await api("/v1/render-feedback/testers/" + pw.dataset.tfpw, { method: "PATCH", headers: JSONH, body: JSON.stringify({ password: p }) });
        toast("Tester password set");
      } else if (ap || rj || pd) {
        const b = ap || rj || pd;
        const key = ap ? ap.dataset.tfapprove : rj ? rj.dataset.tfreject : pd.dataset.tfpending;
        await api("/v1/render-feedback/queue/decide", { method: "POST", headers: JSONH,
          body: JSON.stringify({ fix_key: key, decision: ap ? "approved" : rj ? "rejected" : "pending" }) });
        toast(ap ? "Approved - recorded for the render defaults" : rj ? "Rejected" : "Back to waiting"); await renderQueue();
      } else if (ev.target.id === "tfRefresh") { await renderAll(); }
      else if (ev.target.id === "tfCopySummary") {
        const t = $("#tfSummary").textContent; try { await navigator.clipboard.writeText(t); toast("Summary copied"); } catch (_) { toast("Select the summary text to copy it"); }
      }
    } catch (e) { fail(e); }
  });
  document.addEventListener("change", async ev => {
    try {
      if (ev.target.id === "tfQueueStatus") await renderQueue();
      if (ev.target.id === "tfDays") { await renderLog(); await renderSummary(); }
      const en = ev.target.closest("[data-tfengine]");
      if (en) { await api("/v1/render-feedback/approved/" + en.dataset.tfengine, { method: "PATCH", headers: JSONH, body: JSON.stringify({ done: en.checked }) }); toast("Saved"); }
    } catch (e) { fail(e); }
  });
  document.addEventListener("submit", async ev => {
    if (ev.target.id !== "tfNewTester") return;
    ev.preventDefault();
    const f = ev.target.elements;
    try {
      const r = await api("/v1/render-feedback/testers", { method: "POST", headers: JSONH, body: JSON.stringify({
        email: f.email.value.trim(), name: f.name.value.trim(), password: f.password.value || null, monthly_cap: f.monthly_cap.value === "" ? null : +f.monthly_cap.value,
        notes: f.notes.value.trim() || null }) });
      $("#tfCreated").textContent = "Created tester " + r.email + (r.generated_password ? ". Password (shown once): " + r.generated_password : "") + ". Send them the app link, their email and password.";
      ev.target.reset(); f.monthly_cap.value = 30;
      await renderTesters();
    } catch (e) { fail(e); }
  });
})();
