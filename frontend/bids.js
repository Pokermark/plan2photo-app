/* v8.56.0: Bids tab - bids we are chasing, invited subs, outcomes; due-soon highlight; won bid -> job. */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); };
  var money = function (v) { return v == null ? "-" : "$" + Number(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); };
  var OUT = { pending: "Pending", won: "Won", lost: "Lost", no_bid: "No-bid" };
  var INV = { invited: "Invited", bidding: "Bidding", declined: "Declined", quote_received: "Quote received" };
  async function api(method, url, body) {
    var r = await fetch(url, { method: method, credentials: "same-origin", headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
    var j = null; try { j = await r.json(); } catch (e) { j = null; }
    if (!r.ok) throw new Error((j && (typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail))) || ("HTTP " + r.status));
    return j;
  }
  function note(msg, bad) { var n = $("#bidMsg"); if (!n) return; n.textContent = msg; n.className = "fine " + (bad ? "bid-bad" : "bid-ok"); }
  function inviteRows(b) {
    return (b.invites || []).map(function (i) {
      var opts = Object.keys(INV).map(function (k) { return "<option value='" + k + "'" + (k === i.status ? " selected" : "") + ">" + INV[k] + "</option>"; }).join("");
      return "<li>" + esc(i.sub_name) + (i.csi_division ? " <span class='fine'>CSI " + esc(i.csi_division) + "</span>" : "") +
        " <select data-inv='" + i.id + "' aria-label='Status for " + esc(i.sub_name) + "'>" + opts + "</select>" +
        (i.status === "quote_received" ? " " + money(i.quote_amount) : "") + "</li>";
    }).join("");
  }
  async function render() {
    var box = $("#bidList"); if (!box) return;
    try {
      var d = await api("GET", "/v1/bids");
      $("#bidKpis").textContent = d.bids.length + " bids - " + d.due_soon + " due in the next " + d.due_soon_hours + " h - " + d.overdue + " overdue";
      box.innerHTML = d.bids.length ? d.bids.map(function (b) {
        var cls = b.overdue ? "bid-card bid-overdue" : b.due_soon ? "bid-card bid-due-soon" : "bid-card";
        var outs = Object.keys(OUT).map(function (k) { return "<option value='" + k + "'" + (k === b.outcome ? " selected" : "") + ">" + OUT[k] + "</option>"; }).join("");
        return "<div class='panel " + cls + "' data-bid='" + b.id + "'><div class='bid-head'><strong>" + esc(b.project_name) + "</strong>" +
          (b.due_soon ? " <span class='tag pending'>Due soon</span>" : "") + (b.overdue ? " <span class='tag flagged'>Past due</span>" : "") +
          "</div><div class='fine'>" + esc(b.owner_gc || "Owner / GC not set") + " - due " + esc(b.due_local) +
          (b.estimate_number ? " - estimate " + esc(b.estimate_number) : "") + " - " + money(b.amount) + "</div>" +
          "<label>Outcome <select data-outcome='" + b.id + "'>" + outs + "</select></label>" +
          (b.can_convert ? " <button type='button' class='sm' data-convert='" + b.id + "'>Turn into a job</button>" : "") +
          (b.job_id ? " <span class='fine'>Job #" + b.job_id + "</span>" : "") +
          "<ul class='bid-invites'>" + inviteRows(b) + "</ul>" +
          "<form class='bid-invite-form' data-addinv='" + b.id + "'><input name='sub_name' placeholder='Invite a sub' aria-label='Sub name'>" +
          "<input name='csi_division' placeholder='CSI' size='3' aria-label='CSI division'><button class='ghost sm'>Invite</button></form></div>";
      }).join("") : "<p class='fine'>No bids yet. Add one above.</p>";
    } catch (e) { note(e.message, true); }
  }
  async function onChange(ev) {
    var t = ev.target;
    try {
      if (t.dataset.outcome) {
        await api("PATCH", "/v1/bids/" + t.dataset.outcome, { outcome: t.value });
        note("Outcome saved" + (t.value === "won" ? " - use 'Turn into a job' to set up the job" : ""));
        await render();
      } else if (t.dataset.inv) {
        var body = { status: t.value };
        if (t.value === "quote_received") {
          var a = prompt("Quote amount?"); if (a == null || a === "") { await render(); return; }
          body.quote_amount = a;
        }
        await api("PATCH", "/v1/bid-invites/" + t.dataset.inv, body); note("Sub status saved"); await render();
      }
    } catch (e) { note(e.message, true); await render(); }
  }
  async function onClick(ev) {
    var t = ev.target.closest("[data-convert]"); if (!t) return;
    var body = {};
    try {
      var b = await api("GET", "/v1/bids/" + t.dataset.convert);
      if (!b.estimate_id) {
        body.job_number = prompt("Job number for the new job?") || "";
        if (!body.job_number) return;
        if (b.project_type !== "commercial" && b.project_type !== "residential") {
          var pt = (prompt("Commercial or residential?") || "").toLowerCase().trim();
          if (pt !== "commercial" && pt !== "residential") { note("Choose commercial or residential", true); return; }
          body.project_type = pt;
        }
      }
      if (!confirm("Turn '" + b.project_name + "' into a job?")) return;
      var out = await api("POST", "/v1/bids/" + b.id + "/convert-to-job", body);
      note("Job #" + out.job_id + " created"); await render();
    } catch (e) { note(e.message, true); }
  }
  async function onSubmit(ev) {
    var f = ev.target;
    if (f.id === "bidForm") {
      ev.preventDefault();
      var b = { project_name: f.project_name.value, owner_gc: f.owner_gc.value, due_at: f.due_at.value.replace("T", " "),
        amount: f.amount.value || null, estimate_id: f.estimate_id.value || null, project_type: f.project_type.value || null };
      try { await api("POST", "/v1/bids", b); f.reset(); note("Bid added"); await render(); } catch (e) { note(e.message, true); }
    } else if (f.dataset && f.dataset.addinv) {
      ev.preventDefault();
      try { await api("POST", "/v1/bids/" + f.dataset.addinv + "/invites", { sub_name: f.sub_name.value, csi_division: f.csi_division.value || null }); note("Sub invited"); await render(); }
      catch (e) { note(e.message, true); }
    }
  }
  document.addEventListener("DOMContentLoaded", function () {
    var tab = $("#tab-bids"); if (!tab) return;
    tab.addEventListener("change", onChange); tab.addEventListener("click", onClick); tab.addEventListener("submit", onSubmit);
    document.querySelectorAll('button[data-tab="bids"]').forEach(function (btn) { btn.addEventListener("click", function () { setTimeout(render, 50); }); });
    if (location.hash === "#bids") render();
  });
  window.coBids = { render: render };
})();
