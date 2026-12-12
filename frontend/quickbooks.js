/* Phase 13 (v7.5.0): QuickBooks Online two-way sync card (Setup > Integrations). Uses globals from app.js
   ($, esc, api, S, can, toast). Tokens never reach the browser. */
"use strict";
(function () {
  const card = () => document.getElementById("qboCard");
  const JSONH = { "Content-Type": "application/json" };
  const money = v => (typeof usd === "function" ? usd(v) : "$" + Number(v || 0).toFixed(2));
  const when = s => { try { return new Date(s).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }); } catch (_) { return s || ""; } };
  const ACTION = { create: "Will create", retry: "Will retry", already_synced: "Already in QuickBooks", skipped_jobtread: "Skipped (JobTread)",
    missing_mapping: "Needs account mapping", synced: "Synced", error: "Error" };
  const TAG = { create: "pending", retry: "pending", already_synced: "approved", synced: "approved", skipped_jobtread: "pending",
    missing_mapping: "flagged", error: "flagged" };
  let QBO = null;

  function badge(s) {
    if (s.state === "connected") return "<span class='tag approved'>&#10003; Connected to " + esc(s.company_name || "QuickBooks") + "</span>" +
      (s.environment === "sandbox" ? " <span class='tag pending'>Sandbox</span>" : "");
    if (s.state === "ready") return "<span class='tag pending'>Ready to Connect</span>";
    return "<span class='tag flagged'>Not Configured</span> <span class='fine'>QBO_CLIENT_ID / QBO_CLIENT_SECRET are not set on the server.</span>";
  }

  function mapRows(s) {
    const accts = s.accounts || [];
    return s.mapping_keys.map(k => {
      const cur = s.account_mappings[k.key] || "";
      const opts = "<option value=''>&mdash; not mapped &mdash;</option>" + accts.map(a =>
        "<option value='" + esc(a.id) + "'" + (a.id === cur ? " selected" : "") + ">" + esc(a.name) + (a.type ? " (" + esc(a.type) + ")" : "") + "</option>").join("");
      return "<label>" + esc(k.label) + "<select data-qbo-map='" + esc(k.key) + "'>" + opts + "</select></label>";
    }).join("");
  }

  async function loadStatus() {
    const el = card();
    if (!el || el.hidden || !S.me || !can("quickbooks.manage")) return;
    const st = $("#qboStatus");
    st.innerHTML = "<span class='tag pending'>Checking QuickBooks&hellip;</span>";
    try {
      const s = QBO = await api("/v1/integrations/quickbooks/status");
      st.innerHTML = badge(s) + "<div class='fine'>" + (s.connected ? (s.last_synced_at ? "Last sync: " + esc(when(s.last_synced_at)) : "Never synced yet") +
        " &middot; " + s.counts.synced + " synced, " + s.counts.skipped_jobtread + " skipped (JobTread), " + s.counts.error + " errors" : "") + "</div>" +
        (s.last_error ? "<div class='fine'><span class='tag flagged'>Last error</span> " + esc(s.last_error) + "</div>" : "");
      $("#qboConnect").hidden = s.connected; $("#qboConnect").disabled = !s.configured;
      $("#qboDisconnect").hidden = !s.connected;
      $("#qboSettings").hidden = !s.connected;
      $("#qboSync").disabled = !s.connected;
      if (s.connected) {
        $("#qboAuto").checked = !!s.auto_sync; $("#qboSkipJt").checked = !!s.skip_jobtread_bills;
        $("#qboMaps").innerHTML = mapRows(s);
      }
      loadLogs();
    } catch (e) { st.innerHTML = "<span class='tag flagged'>" + esc(e.message) + "</span>"; }
  }

  async function loadLogs() {
    try {
      const rows = await api("/v1/integrations/quickbooks/logs?limit=50");
      $("#qboLog").innerHTML = "<tr><th>When</th><th>Item</th><th>QuickBooks</th><th>Status</th><th>Detail</th></tr>" + (rows.map(r =>
        "<tr><td>" + esc(when(r.last_synced_at)) + "</td><td>" + esc(r.local_type) + " #" + r.local_id + "</td><td>" + esc((r.qbo_entity_type || "") + (r.qbo_id ? " " + r.qbo_id : "")) +
        "</td><td><span class='tag " + (TAG[r.status] || "") + "'>" + esc(ACTION[r.status] || r.status) + "</span></td><td class='fine'>" + esc(r.detail || "") + "</td></tr>").join("") ||
        "<tr><td colspan=5 class='empty'>No sync activity yet.</td></tr>");
    } catch (_) { /* log is optional */ }
  }

  function itemsTable(items, key) {
    if (!items || !items.length) return "<p class='fine'>Nothing to send.</p>";
    return "<table class='costing list'><tr><th>Item</th><th class='num'>Amount</th><th>QuickBooks</th><th>Result</th><th>Detail</th></tr>" + items.map(i => {
      const a = i[key];
      return "<tr><td>" + esc(i.local_type) + " &middot; " + esc(i.label || ("#" + i.local_id)) + "</td><td class='num'>" + (i.amount != null ? money(i.amount) : "") +
        "</td><td>" + esc(i.qbo_entity_type || "") + "</td><td><span class='tag " + (TAG[a] || "") + "'>" + esc(ACTION[a] || a) + "</span></td><td class='fine'>" + esc(i.detail || "") + "</td></tr>";
    }).join("") + "</table>";
  }

  function counts(c) { return Object.keys(c || {}).map(k => esc(ACTION[k] || k) + ": <b>" + c[k] + "</b>").join(" &middot; "); }

  async function run(kind) {
    const out = $("#qboResult"), b1 = $("#qboPreview"), b2 = $("#qboSync");
    b1.disabled = b2.disabled = true;
    out.innerHTML = "<p class='fine'>" + (kind === "sync" ? "Syncing with QuickBooks&hellip;" : "Building preview&hellip;") + "</p>";
    try {
      const r = await api("/v1/integrations/quickbooks/" + kind, { method: "POST", headers: JSONH, body: "{}" });
      if (kind === "preview") out.innerHTML = "<h3>Preview &mdash; nothing sent yet</h3><p>" + counts(r.counts) + "</p>" + itemsTable(r.items, "action");
      else {
        out.innerHTML = "<h3>&#10003; QuickBooks sync finished</h3><p class='fine'>Pulled " + r.pulled.accounts + " accounts, " + r.pulled.vendors + " vendors, " +
          r.pulled.customers + " customers; " + r.pulled.marked_paid + " pay apps marked paid from QuickBooks.</p><p>" + counts(r.counts) + "</p>" + itemsTable(r.items, "result");
        toast("QuickBooks sync finished");
      }
    } catch (e) { out.innerHTML = "<p class='tag flagged'>" + esc(e.message) + "</p>"; }
    finally { b1.disabled = false; loadStatus(); }
  }

  async function connect() {
    try { const r = await api("/v1/integrations/quickbooks/connect"); location.href = r.authorize_url; }
    catch (e) { toast(e.message, true); }
  }

  async function disconnect() {
    if (!confirm("Disconnect QuickBooks Online? Nothing already in QuickBooks is changed.")) return;
    try { await api("/v1/integrations/quickbooks/disconnect", { method: "POST" }); toast("QuickBooks disconnected"); loadStatus(); }
    catch (e) { toast(e.message, true); }
  }

  async function save() {
    const account_mappings = {};
    document.querySelectorAll("[data-qbo-map]").forEach(s => (account_mappings[s.dataset.qboMap] = s.value || null));
    try {
      await api("/v1/integrations/quickbooks/settings", { method: "PATCH", headers: JSONH, body: JSON.stringify({
        auto_sync: $("#qboAuto").checked, skip_jobtread_bills: $("#qboSkipJt").checked, account_mappings }) });
      toast("QuickBooks settings saved"); loadStatus();
    } catch (e) { toast(e.message, true); }
  }

  document.addEventListener("click", e => {
    const id = e.target && e.target.id;
    if (id === "qboPreview") run("preview");
    else if (id === "qboSync") run("sync");
    else if (id === "qboConnect") connect();
    else if (id === "qboDisconnect") disconnect();
    else if (id === "qboSave") save();
  });
  document.addEventListener("change", e => {
    if (e.target && e.target.id === "qboSkipJt" && !e.target.checked &&
        !confirm("JobTread already posts its bills to QuickBooks. Turning this off can DOUBLE-POST them. Turn it off anyway?")) e.target.checked = true;
  });
  window.addEventListener("co:tab", e => { if (e.detail === "setup") loadStatus(); });
  window.addEventListener("co:signed-in", () => { if (location.hash === "#setup") loadStatus(); });
  const qs = new URLSearchParams(location.search);
  if (qs.get("qbo")) {
    setTimeout(() => toast(qs.get("qbo") === "connected" ? "QuickBooks Online connected" : "QuickBooks: " + (qs.get("reason") || "connection failed"), qs.get("qbo") !== "connected"), 600);
    history.replaceState(null, "", location.pathname + location.hash);
  }
})();
