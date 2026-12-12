/* Phase 9: JobTread Sync card (Setup tab). Read-only import JobTread -> Contractor Ops. Uses globals from app.js. */
"use strict";
(function () {
  const card = () => document.getElementById("jtCard");
  const money = v => (typeof usd === "function" ? usd(v) : "$" + Number(v || 0).toFixed(2));
  const when = s => { try { return new Date(s).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }); } catch (_) { return s; } };

  async function loadStatus() {
    const el = card();
    if (!el || el.hidden || !S.me || !can("integrations.manage")) return;
    const st = $("#jtStatus");
    st.innerHTML = "<span class='tag pending'>Checking JobTread&hellip;</span>";
    try {
      const s = await api("/v1/integrations/jobtread/status");
      if (!s.configured) st.innerHTML = "<span class='tag flagged'>Not connected</span> <span class='fine'>JOBTREAD_GRANT_KEY is not set on the server.</span>";
      else if (!s.connected) st.innerHTML = "<span class='tag flagged'>Connection problem</span> <span class='fine'>" + esc(s.error || "") + "</span>";
      else st.innerHTML = "<span class='tag approved'>&#10003; Connected</span> <b>" + esc(s.organization_name || "") + "</b>" +
        " <span class='fine'>(grant: " + esc(s.grant_user || "?") + (s.grant_role ? ", " + esc(s.grant_role) : "") + ")</span>" +
        "<div class='fine'>" + (s.last_sync_at ? "Last sync: " + esc(when(s.last_sync_at)) : "Never synced yet") + " &middot; read-only (nothing is ever written to JobTread)</div>";
      $("#jtPreview").disabled = $("#jtSync").disabled = !s.connected;
    } catch (e) { st.innerHTML = "<span class='tag flagged'>" + esc(e.message) + "</span>"; }
  }

  function row(label, v) { return "<tr><td>" + esc(label) + "</td><td class='num'>" + v + "</td></tr>"; }

  const ROLE_LABEL = { owner: "Owner", pm: "Project Manager", superintendent: "Superintendent", bookkeeper: "Bookkeeper", field: "Field" };

  function renderEmployees(list) {
    if (!list || !list.length) return "";
    return "<h4>Team members</h4><table class='costing list'><tr><th>Name</th><th>Email</th><th>JobTread role</th><th>Contractor Ops role</th><th>Result</th></tr>" +
      list.map(e => "<tr><td>" + esc(e.name) + "</td><td>" + esc(e.email || "") + "</td><td>" + esc(e.jobtread_role || "") + "</td><td>" +
        esc(ROLE_LABEL[e.role || e.mapped_role] || e.role || e.mapped_role || "") + "</td><td>" + esc(e.action ? e.action + (e.reason ? " (" + e.reason + ")" : "") : "") + "</td></tr>").join("") + "</table>";
  }

  function renderPreview(r) {
    const w = r.would_import, j = r.jobtread;
    let h = "<h3>Preview &mdash; nothing saved yet</h3><table class='costing list'>" +
      row("Employees (new / updated / unchanged)", w.employees_created + " / " + w.employees_updated + " / " + w.employees_unchanged) +
      row("Jobs (new / updated / unchanged)", w.jobs_created + " / " + w.jobs_updated + " / " + w.jobs_unchanged) +
      row("Skipped Template / test jobs", w.jobs_skipped) +
      row("Vendors / customers", j.vendors + " / " + j.customers) +
      row("Budget lines (CSI division x cost type)", j.budget_lines + " (" + money(w.budget_total) + ")") +
      row("Approved vendor bills", j.approved_bills + " (" + money(j.approved_bills_total) + ")") +
      row("JobTread cost codes", j.cost_codes.total + " (" + j.cost_codes.divisions + " divisions)") + "</table>";
    h += "<table class='costing list'><tr><th>Job</th><th>Status</th><th class='num'>Contract</th><th class='num'>Budget</th><th class='num'>Approved bills</th></tr>" +
      j.jobs.map(x => "<tr><td>" + esc(x.name) + "<div class='fine'>" + esc(x.site) + (x.budget_basis === "price" ? " &middot; budget from JobTread prices (no costs entered)" : "") + "</div></td><td>" + esc(x.status) +
        "</td><td class='num'>" + money(x.contract_price) + "</td><td class='num'>" + money(x.budget_total) + "</td><td class='num'>" + x.approved_bills + " &middot; " + money(x.approved_bills_total) + "</td></tr>").join("") + "</table>";
    h += renderEmployees(w.employees);
    if (j.skipped_jobs.length) h += "<p class='fine'>Skipped: " + j.skipped_jobs.map(x => esc(x.name)).join(", ") + "</p>";
    return h;
  }

  function renderSync(r) {
    return "<h3>&#10003; Synced from JobTread</h3><table class='costing list'>" +
      row("Employees created / updated / unchanged", r.employees_created + " / " + r.employees_updated + " / " + r.employees_unchanged) +
      row("Jobs created / updated / unchanged", r.jobs_created + " / " + r.jobs_updated + " / " + r.jobs_unchanged) +
      row("Vendors synced", r.vendors_synced) + row("Customers synced", r.customers_synced) +
      row("Budget lines synced", r.budget_lines_synced + " (" + money(r.budget_total) + ")") +
      row("Approved vendor bills synced", r.bills_synced + " (" + money(r.actuals_imported) + ")") +
      row("New bill lines this run", r.bill_lines_created) + row("Skipped Template / test jobs", r.jobs_skipped) + "</table>" + renderEmployees(r.employees) +
      "<p class='fine'>New team members get a random password they never see: set their 4-digit clock PIN or password under Setup &rarr; Users. Running it again only updates what changed in JobTread &mdash; it never creates duplicates. New jobs come in as Residential; switch any commercial job to Commercial under Setup so MS contractor's tax is applied.</p>";
  }

  async function run(kind) {
    const out = $("#jtResult"), b1 = $("#jtPreview"), b2 = $("#jtSync");
    b1.disabled = b2.disabled = true;
    out.innerHTML = "<p class='fine'>Reading JobTread&hellip; this can take 10&ndash;30 seconds.</p>";
    try {
      const r = await api("/v1/integrations/jobtread/" + kind, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ skip_test_records: $("#jtSkip").checked }) });
      out.innerHTML = kind === "sync" ? renderSync(r) : renderPreview(r);
      if (kind === "sync") { toast("JobTread sync finished"); if (typeof refreshAll === "function") refreshAll(); loadStatus(); }
    } catch (e) { out.innerHTML = "<p class='tag flagged'>" + esc(e.message) + "</p>"; }
    finally { b1.disabled = b2.disabled = false; }
  }

  document.addEventListener("click", e => {
    if (e.target && e.target.id === "jtPreview") run("preview");
    if (e.target && e.target.id === "jtSync") run("sync");
  });
  window.addEventListener("co:tab", e => { if (e.detail === "setup") loadStatus(); });
  window.addEventListener("co:signed-in", () => { if (location.hash === "#setup") loadStatus(); });
})();
