/* Contractor Ops v8.28.0: budget alerts on the Job Costing dashboard (90% / 100% incl. committed cost) and the owners'
   Setup > Assistant activity log (who did what through Ask AI). Uses globals from app.js ($, $$, esc, api, S, can, usd, fail). */
"use strict";
(function () {
  const money = v => usd(Number(v || 0));
  const lvlTag = l => "<span class='tag " + (l === "over" ? "rejected" : "submitted") + "'>" + esc(l === "over" ? "Over budget" : "Near budget") + "</span>";
  let allJobs = false;

  async function renderAlerts() {
    const box = $("#budgetAlertsPanel"); if (!box) return;
    if (!can("costing.full", "costing.budget") || (!S.jobId && !allJobs)) { box.hidden = true; return; }
    const d = await api(allJobs ? "/v1/budget-alerts" : "/v1/jobs/" + S.jobId + "/budget-alerts");
    const rows = d.alerts || [];
    box.hidden = false;
    $("#baAll").textContent = allJobs ? "This job" : "All jobs";
    $("#baTable").innerHTML = "<thead><tr>" + (allJobs ? "<th>Job</th>" : "") + "<th>Cost code</th><th>Budget</th><th>Actual</th><th>Open commitments</th><th>Actual + committed</th><th>Used</th><th>Status</th></tr></thead><tbody>" +
      (rows.map(a => "<tr>" + (allJobs ? "<td>" + esc(a.job_number + " " + a.job_name) + "</td>" : "") + "<td>" + esc(a.label) + "</td><td>" + money(a.budget) + "</td><td>" + money(a.actual) +
        "</td><td>" + money(a.open_commitments) + "</td><td><b>" + money(a.exposure) + "</b></td><td>" + (a.percent == null ? "-" : a.percent + "%") + "</td><td>" + lvlTag(a.level) +
        (a.over_by > 0 ? " <small><span>over by</span> " + money(a.over_by) + "</small>" : "") + "</td></tr>").join("") ||
        "<tr><td colspan='8' class='empty'>No cost codes at 90% or more of budget.</td></tr>") + "</tbody>";
    const n = $("#baCount"); if (n) n.textContent = rows.length ? String(rows.length) : "";
  }

  async function renderActivity() {
    const box = $("#aiActivityPanel"); if (!box) return;
    if (!can("audit.view")) { box.hidden = true; return; }
    box.hidden = false;
    const kind = $("#aiActKind").value;
    const d = await api("/v1/ai/activity?limit=150" + (kind ? "&kind=" + kind : ""));
    $("#aiActTable").innerHTML = "<thead><tr><th>When</th><th>Who</th><th>What they asked</th><th>Action</th><th>Result</th><th>Records</th></tr></thead><tbody>" +
      (d.rows.map(r => "<tr><td>" + esc(new Date(r.at).toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short" })) + "</td><td>" + esc(r.user) + "<small>" + esc(r.role) + "</small></td><td class='ai-act-prompt'>" + esc(r.prompt || "") +
        "</td><td><code translate='no'>" + esc(r.tool) + "</code></td><td><span class='tag " + ({ confirmed: "approved", proposed: "submitted", cancelled: "draft", denied: "rejected", failed: "rejected" }[r.kind] || "") +
        "'>" + esc(r.kind) + "</span><small>" + esc((r.summary || "").slice(0, 300)) + "</small></td><td><small translate='no'>" +
        esc(Object.entries(r.record_ids || {}).map(([k, v]) => k + " " + v).join(", ")) + "</small></td></tr>").join("") ||
        "<tr><td colspan='6' class='empty'>No assistant activity yet.</td></tr>") + "</tbody>";
  }

  function init() {
    if ($("#baAll")) $("#baAll").addEventListener("click", () => { allJobs = !allJobs; renderAlerts().catch(fail); });
    if ($("#aiActKind")) $("#aiActKind").addEventListener("change", () => renderActivity().catch(fail));
    if ($("#aiActRefresh")) $("#aiActRefresh").addEventListener("click", () => renderActivity().catch(fail));
    window.addEventListener("co:refs", () => renderAlerts().catch(() => {}));
    window.addEventListener("co:tab", ev => {
      if (ev.detail === "dashboard") renderAlerts().catch(() => {});
      if (ev.detail === "setup") renderActivity().catch(() => {});
    });
    const js = $("#jobSelect"); if (js) js.addEventListener("change", () => setTimeout(() => renderAlerts().catch(() => {}), 0));
    window.addEventListener("co:signed-out", () => { allJobs = false; });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
  window.BudgetAlerts = { render: () => renderAlerts().catch(fail) };
  window.AiActivity = { render: () => renderActivity().catch(fail) };
})();
