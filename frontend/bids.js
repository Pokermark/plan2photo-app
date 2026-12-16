/* v8.56.0: Bids tab - bids we are chasing, invited subs, outcomes; due-soon highlight; won bid -> job. */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); };
  var money = function (v) { return v == null ? "-" : (Number(v) < 0 ? "-$" : "$") + Math.abs(Number(v)).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); };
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

  /* ---------- v8.64.0: bid leveling ---------- */
  var LVL = { open: null };
  var ST = { invited: "Invited", bidding: "Bidding", declined: "Declined", quote_received: "Quote received" };
  function lvlHtml(L) {
    if (!L.groups.length) return "<p class='fine'>No subs invited yet. Invite subs with a CSI division to compare their quotes.</p>";
    var h = "<h3 class='bid-lvl-title'>Bid leveling - " + esc(L.project_name) + "</h3>";
    L.groups.forEach(function (g) {
      h += "<div class='bid-lvl-group'><div class='bid-lvl-h'><strong>" + esc(g.label) + "</strong> <span class='fine'>Low " + money(g.low_quote) +
        (g.low_subs.length ? " (" + esc(g.low_subs.join(", ")) + ")" : "") + " - Spread " + money(g.spread) + " - " + g.quote_count + " quote" + (g.quote_count === 1 ? "" : "s") +
        " - Picked: " + esc(g.selected_sub || "none yet") + "</span></div>" +
        "<p class='fine bid-scroll-hint'>Scroll sideways for more columns &#8594;</p><div class='tablewrap bid-lvl-scroll'><table class='bid-lvl-table'><thead><tr><th>Pick</th><th>Sub / supplier</th><th>Status</th><th>Quote</th><th>Over low</th><th>Scope</th><th>Inclusions</th><th>Exclusions</th></tr></thead><tbody>";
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

  /* ---------- v8.64.0: bid proposal ---------- */
  var PROP = { open: null };
  function pct(v) { return (Number(v || 0)).toLocaleString("en-US", { maximumFractionDigits: 2 }) + "%"; }
  function propHtml(P) {
    var h = "<h3 class='bid-lvl-title'>Bid proposal - " + esc(P.project_name) + " <span class='fine'>(" + esc(P.project_type || "contract type not chosen") + ")</span></h3>";
    h += "<div class='tablewrap'><table class='bid-prop-table'><thead><tr><th>CSI division</th><th>Scope / item</th><th>From</th><th>Amount</th></tr></thead><tbody>";
    P.divisions.forEach(function (d) {
      d.subs.forEach(function (s) { h += "<tr><td>" + esc(d.label) + "</td><td>" + esc(s.scope || "") + "</td><td>" + esc(s.sub_name) + (s.basis === "picked" ? "" : " <span class='tag pending'>low quote</span>") + "</td><td class='num'>" + money(s.amount) + "</td></tr>"; });
      d.self_items.forEach(function (it) { h += "<tr><td>" + esc(d.label) + "</td><td>" + esc(it.description) + "</td><td>Self-performed</td><td class='num'>" + money(it.amount) + "</td></tr>"; });
    });
    var line = function (a, b, cls) { return "<tr class='" + (cls || "") + "'><td colspan='3'>" + a + "</td><td class='num'>" + b + "</td></tr>"; };
    h += line("Picked subs", money(P.subs_total)) + line("Self-performed", money(P.self_performed_total)) + line("General conditions", money(P.general_conditions));
    h += line("Cost subtotal", money(P.cost_subtotal), "bid-prop-sub");
    h += line("Overhead (" + pct(P.overhead_pct) + ")", money(P.overhead_amount)) + line("Markup (" + pct(P.markup_pct) + ")", money(P.markup_amount)) + line("Fee (" + pct(P.fee_pct) + ")", money(P.fee_amount));
    if (P.contingency_pct) h += line("Contingency (" + pct(P.contingency_pct) + ")", money(P.contingency_amount));
    h += line("Pre-tax total", money(P.pre_tax_total), "bid-prop-sub");
    if (P.ms_tax_applies) h += line(esc(P.ms_tax_label), money(P.ms_contractor_tax));
    else h += "<tr><td colspan='4' class='fine'>" + esc(P.ms_tax_reason) + "</td></tr>";
    h += line("<strong>Total proposal price</strong>", "<strong>" + money(P.total) + "</strong>", "bid-prop-total");
    h += "</tbody></table></div>";
    if (P.alternates.length) { h += "<p class='fine'><strong>Alternates</strong> (not in the total): " + P.alternates.map(function (a) { return esc(a.description) + " " + money(a.amount); }).join("; ") + "</p>"; }
    h += "<p class='fine'>Valid for " + P.validity_days + " days.</p>";
    var st = P.settings;
    h += "<form class='bid-prop-form' data-propform='" + P.bid_id + "'>" +
      "<label>Overhead %<input name='overhead_pct' type='number' step='0.01' min='0' max='100' value='" + st.overhead_pct + "'></label>" +
      "<label>Markup %<input name='markup_pct' type='number' step='0.01' min='0' max='100' value='" + st.markup_pct + "'></label>" +
      "<label>Fee %<input name='fee_pct' type='number' step='0.01' min='0' max='100' value='" + st.fee_pct + "'></label>" +
      "<label>Contingency %<input name='contingency_pct' type='number' step='0.01' min='0' max='100' value='" + st.contingency_pct + "'></label>" +
      "<label>General conditions $<input name='general_conditions' type='number' step='0.01' min='0' value='" + st.general_conditions + "'></label>" +
      "<label>Valid for (days)<input name='validity_days' type='number' step='1' min='1' max='365' value='" + st.validity_days + "'></label>" +
      "<label class='wide'>Self-performed items (one per line: description | CSI | amount)<textarea name='self_items' rows='3'>" + esc((st.self_items || []).map(function (x) { return x.description + " | " + (x.csi_division || "") + " | " + x.amount; }).join("\n")) + "</textarea></label>" +
      "<label class='wide'>Alternates (one per line: description | amount)<textarea name='alternates' rows='2'>" + esc((st.alternates || []).map(function (x) { return x.description + " | " + x.amount; }).join("\n")) + "</textarea></label>" +
      "<label class='wide'>Cover letter<textarea name='cover_letter' rows='3' placeholder='Leave blank for the standard letter'>" + esc(st.cover_letter || "") + "</textarea></label>" +
      "<label class='wide'>Extra inclusions<textarea name='inclusions_extra' rows='2'>" + esc(st.inclusions_extra || "") + "</textarea></label>" +
      "<label class='wide'>Extra exclusions<textarea name='exclusions_extra' rows='2'>" + esc(st.exclusions_extra || "") + "</textarea></label>" +
      "<button class='sm'>Save proposal</button></form>";
    return h;
  }
  async function loadProp(bidId) {
    var box = $("#bidProp" + bidId); if (!box) return;
    try { box.innerHTML = propHtml(await api("GET", "/v1/bids/" + bidId + "/proposal")); }
    catch (e) { box.innerHTML = "<p class='fine bid-bad'>" + esc(e.message) + "</p>"; }
  }
  function parseLines(txt, withCsi) {
    return String(txt || "").split("\n").map(function (l) { return l.trim(); }).filter(Boolean).map(function (l) {
      var p = l.split("|").map(function (x) { return x.trim(); });
      if (withCsi) return { description: p[0], csi_division: p.length > 2 ? p[1] : "", amount: p.length > 2 ? p[2] : (p[1] || 0) };
      return { description: p[0], amount: p[1] || 0 };
    });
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
          "<a class='ghost sm bid-pdf' href='/v1/bids/" + b.id + "/leveling.pdf' target='_blank' rel='noopener'>Bid leveling sheet PDF</a>" + "<button type='button' class='ghost sm' data-prop='" + b.id + "'>" + (PROP.open === b.id ? "Hide proposal" : "Proposal") + "</button> " +
          "<a class='ghost sm bid-pdf' href='/v1/bids/" + b.id + "/proposal.pdf' target='_blank' rel='noopener'>Proposal PDF</a></div>" +
          (PROP.open === b.id ? "<div class='bid-prop' id='bidProp" + b.id + "'><p class='fine'>Loading proposal...</p></div>" : "") +
          (LVL.open === b.id ? "<div class='bid-lvl' id='bidLvl" + b.id + "'><p class='fine'>Loading leveling...</p></div>" : "") +
          "<ul class='bid-invites'>" + inviteRows(b) + "</ul>" +
          "<form class='bid-invite-form' data-addinv='" + b.id + "'><input name='sub_name' placeholder='Invite a sub' aria-label='Sub name'>" +
          "<input name='csi_division' placeholder='CSI' size='3' aria-label='CSI division'><input name='scope' placeholder='Scope (optional)' size='12' aria-label='Scope'><button class='ghost sm'>Invite</button></form></div>";
      }).join("") : "<p class='fine'>No bids yet. Add one above.</p>";
    } catch (e) { note(e.message, true); }
    if (LVL.open) await loadLvl(LVL.open);
    if (PROP.open) await loadProp(PROP.open);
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
    var pb = ev.target.closest("[data-prop]");
    if (pb) { PROP.open = PROP.open === +pb.dataset.prop ? null : +pb.dataset.prop; await render(); return; }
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
    if (f.dataset && f.dataset.propform) {
      ev.preventDefault();
      var body = { overhead_pct: f.overhead_pct.value, markup_pct: f.markup_pct.value, fee_pct: f.fee_pct.value, contingency_pct: f.contingency_pct.value,
        general_conditions: f.general_conditions.value, validity_days: f.validity_days.value, cover_letter: f.cover_letter.value,
        inclusions_extra: f.inclusions_extra.value, exclusions_extra: f.exclusions_extra.value,
        self_items: parseLines(f.self_items.value, true), alternates: parseLines(f.alternates.value, false) };
      try { await api("PATCH", "/v1/bids/" + f.dataset.propform + "/proposal", body); note("Proposal saved"); await loadProp(+f.dataset.propform); }
      catch (e) { note(e.message, true); }
      return;
    }
    if (f.id === "bidForm") {
      ev.preventDefault();
      var b = { project_name: f.project_name.value, owner_gc: f.owner_gc.value, due_at: f.due_at.value.replace("T", " "),
        amount: f.amount.value || null, estimate_id: f.estimate_id.value || null, project_type: f.project_type.value || null };
      try { await api("POST", "/v1/bids", b); f.reset(); note("Bid added"); await render(); } catch (e) { note(e.message, true); }
    } else if (f.dataset && f.dataset.addinv) {
      ev.preventDefault();
      try { await api("POST", "/v1/bids/" + f.dataset.addinv + "/invites", { sub_name: f.sub_name.value, csi_division: f.csi_division.value || null, scope: (f.scope && f.scope.value) || null }); note("Sub invited"); await render(); }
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
