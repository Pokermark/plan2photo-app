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

  /* ---------- v8.62.0: bid leveling ---------- */
  var LVL = { open: null };
  var ST = { invited: "Invited", bidding: "Bidding", declined: "Declined", quote_received: "Quote received" };
  function lvlHtml(L) {
    if (!L.groups.length) return "<p class='fine'>No subs invited yet. Invite subs with a CSI division to compare their quotes.</p>";
    var h = "<h3 class='bid-lvl-title'>Bid leveling - " + esc(L.project_name) + "</h3>";
    L.groups.forEach(function (g) {
      h += "<div class='bid-lvl-group'><div class='bid-lvl-h'><strong>" + esc(g.label) + "</strong> <span class='fine'>Low " + money(g.low_quote) +
        (g.low_subs.length ? " (" + esc(g.low_subs.join(", ")) + ")" : "") + " - Spread " + money(g.spread) + " - " + g.quote_count + " quote" + (g.quote_count === 1 ? "" : "s") +
        " - Picked: " + esc(g.selected_sub || "none yet") + "</span></div>" +
        "<div class='tablewrap'><table class='bid-lvl-table'><thead><tr><th>Pick</th><th>Sub / supplier</th><th>Status</th><th>Quote</th><th>Over low</th><th>Scope</th><th>Inclusions</th><th>Exclusions</th></tr></thead><tbody>";
      g.subs.forEach(function (s) {
        h += "<tr class='" + (s.selected ? "bid-lvl-picked " : "") + (s.is_low ? "bid-lvl-low" : "") + "' data-lvlrow='" + s.invite_id + "'>" +
          "<td><input type='radio' name='pick-" + L.bid_id + "-" + esc(g.key) + "' data-lvlpick='" + s.invite_id + "'" + (s.selected ? " checked" : "") + " aria-label='Pick " + esc(s.sub_name) + " for " + esc(g.label) + "'></td>" +
          "<td>" + esc(s.sub_name) + (s.is_low ? " <span class='tag ok'>Low</span>" : "") + (s.selected ? " <span class='tag'>Picked</span>" : "") + "</td>" +
          "<td>" + esc(ST[s.status] || s.status) + "</td><td class='num'>" + money(s.quote_amount) + "</td><td class='num'>" + (s.over_low ? "+" + money(s.over_low) : (s.quote_amount != null && s.status === "quote_received" ? money(0) : "-")) + "</td>" +
          "<td><input data-lvlf='scope' size='10' value='" + esc(s.scope || "") + "' aria-label='Scope for " + esc(s.sub_name) + "'></td>" +
          "<td><input data-lvlf='inclusions' size='16' value='" + esc(s.inclusions || "") + "' placeholder='What is included' aria-label='Inclusions for " + esc(s.sub_name) + "'></td>" +
          "<td><input data-lvlf='exclusions' size='16' value='" + esc(s.exclusions || "") + "' placeholder='What is excluded' aria-label='Exclusions for " + esc(s.sub_name) + "'></td></tr>";
      });
      h += "</tbody></table></div></div>";
    });
    h += "<p class='fine'>Total of low quotes: <strong>" + money(L.low_total) + "</strong> - With picked subs (low quote where none picked): <strong>" + money(L.selected_total) + "</strong>. Scope, inclusions and exclusions save when you leave the box.</p>";
    return h;
  }
  async function loadLvl(bidId) {
    var box = $("#bidLvl" + bidId); if (!box) return;
    try { box.innerHTML = lvlHtml(await api("GET", "/v1/bids/" + bidId + "/leveling")); }
    catch (e) { box.innerHTML = "<p class='fine bid-bad'>" + esc(e.message) + "</p>"; }
  }
  async function lvlChange(t) {
    var row = t.closest("[data-lvlrow]"); if (!row) return false;
    var id = row.dataset.lvlrow, body = {};
    if (t.dataset.lvlpick) { body.selected = true; if (!t.checked) return true; }
    else if (t.dataset.lvlf) body[t.dataset.lvlf] = t.value;
    else return false;
    var card = t.closest("[data-bid]");
    try { await api("PATCH", "/v1/bid-invites/" + id + "/leveling", body); note("Leveling saved"); if (card) await loadLvl(card.dataset.bid); }
    catch (e) { note(e.message, true); }
    return true;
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
          "<div class='bid-lvl-actions'><button type='button' class='ghost sm' data-level='" + b.id + "'>" + (LVL.open === b.id ? "Hide quote leveling" : "Level quotes") + "</button> " +
          "<a class='ghost sm bid-pdf' href='/v1/bids/" + b.id + "/leveling.pdf' target='_blank' rel='noopener'>Bid leveling sheet PDF</a></div>" +
          (LVL.open === b.id ? "<div class='bid-lvl' id='bidLvl" + b.id + "'><p class='fine'>Loading leveling...</p></div>" : "") +
          "<ul class='bid-invites'>" + inviteRows(b) + "</ul>" +
          "<form class='bid-invite-form' data-addinv='" + b.id + "'><input name='sub_name' placeholder='Invite a sub' aria-label='Sub name'>" +
          "<input name='csi_division' placeholder='CSI' size='3' aria-label='CSI division'><button class='ghost sm'>Invite</button></form></div>";
      }).join("") : "<p class='fine'>No bids yet. Add one above.</p>";
    } catch (e) { note(e.message, true); }
    if (LVL.open) await loadLvl(LVL.open);
  }
  async function onChange(ev) {
    var t = ev.target;
    if (await lvlChange(t)) return;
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
    var lb = ev.target.closest("[data-level]");
    if (lb) { LVL.open = LVL.open === +lb.dataset.level ? null : +lb.dataset.level; await render(); return; }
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
