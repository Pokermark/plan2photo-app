/* Phase 19 (v8.4.0): AIA Pay Apps & Aging - Accounting > AIA Pay Apps & Aging.
   KPI strip (Open AR, Open AP, Net 90-Day Cash Flow, Labor Burden %), AIA G702 / G703 pay apps for the selected job
   (+ New Pay App with the SOV auto-filled from the budget, interactive G703 line editor with a live Current Payment Due
   preview, status buttons, Download G702/G703 PDF), 30 / 60 / 90-day cash-flow forecast, AR + AP aging tables and the
   payroll labor burden settings (which load labor in the Job Cost Ledger & WIP).
   Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, usd, download). Everything lives inside this IIFE so
   it declares nothing at the top level (no const / let / class collisions with the other scripts).
   Visible to owner / PM / bookkeeper (accounting.manage); every endpoint is also role-checked on the server. */
"use strict";
(function () {
  var JSONH = { "Content-Type": "application/json" };
  var PERM = "accounting.manage";
  var BUCKETS = [["current", "Current"], ["d1_30", "1-30"], ["d31_60", "31-60"], ["d61_90", "61-90"], ["d90_plus", "90+"]];
  var BURDEN = ["fica_pct", "futa_suta_pct", "workers_comp_pct", "gl_insurance_pct", "benefits_pct"];
  var ST = { draft: ["draft", "Draft"], submitted: ["submitted", "Submitted"], approved: ["approved", "Approved"], paid: ["paid", "Paid"] };
  var NEXT = { draft: [["submitted", "Mark Submitted"]], submitted: [["approved", "Mark Approved"], ["draft", "Back to Draft"]],
    approved: [["paid", "Mark Paid"], ["submitted", "Back to Submitted"]], paid: [["approved", "Reopen (Approved)"]] };
  var X = { apps: [], cur: null, lines: [], dirty: false, kpis: null, jobId: null };

  function money(v) { return typeof usd === "function" ? usd(Number(v || 0)) : "$" + Number(v || 0).toFixed(2); }
  function r2(v) { return Math.round((Number(v) || 0) * 100) / 100; }
  function num(v) { var s = String(v == null ? "" : v).replace(/[$,%\s]/g, ""); return s === "" || isNaN(Number(s)) ? 0 : Number(s); }
  function pill(st) { var p = ST[st] || ["draft", st]; return "<span class='tag aia-pill " + p[0] + "'>" + esc(p[1]) + "</span>"; }
  function allowed() { return S.me && can(PERM); }
  function paneOn() { var b = $("[data-acct-sub='aia']"); return document.body.dataset.tab === "accounting" && b && b.classList.contains("active"); }
  function kpi(label, value, cls) { return "<div class='acct-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>"; }
  function send(method, path, body) { return api(path, { method: method, headers: JSONH, body: JSON.stringify(body || {}) }); }

  /* ---------------- render ---------------- */
  async function render() {
    if (!allowed() || !paneOn()) return;
    if (String(X.jobId) !== String(S.jobId)) { X.cur = null; X.lines = []; X.dirty = false; X.jobId = S.jobId; }
    var res = await Promise.all([api("/v1/accounting/aging/kpis"), api("/v1/accounting/cashflow"), api("/v1/accounting/aging/ar"),
      api("/v1/accounting/aging/ap"), api("/v1/accounting/labor-burden"), S.jobId ? api("/v1/jobs/" + S.jobId + "/aia-pay-apps") : Promise.resolve([])]);
    X.kpis = res[0]; X.apps = res[5];
    renderKpis(res[0]); renderCash(res[1]); renderAging("#aiaAr", res[2], "job"); renderAging("#aiaAp", res[3], "vendor");
    renderBurden(res[4]); renderApps();
    if (X.cur && !X.dirty) await openApp(X.cur.id);
    else if (!X.cur && X.apps.length) await openApp(X.apps[X.apps.length - 1].id);
    else if (!X.apps.length) { $("#aiaEditor").hidden = true; }
  }

  function renderKpis(k) {
    $("#aiaKpis").innerHTML = kpi("Open AR", money(k.open_ar), k.ar_past_due > 0 ? "warn" : "ok") +
      kpi("Open AP", money(k.open_ap), k.ap_past_due > 0 ? "warn" : "") +
      kpi("Net 90-Day Cash Flow", money(k.net_90_day_cash_flow), k.net_90_day_cash_flow < 0 ? "bad" : "ok") +
      kpi("Active Labor Burden %", Number(k.labor_burden_pct || 0).toFixed(2) + "%", k.labor_burden_pct > 0 ? "ok" : "");
  }

  function renderCash(cf) {
    var keys = ["next_30", "days_31_60", "days_61_90", "total_90"];
    $("#aiaCash").innerHTML = keys.map(function (k) {
      var w = cf.windows[k];
      return "<div class='aia-cash-card" + (k === "total_90" ? " total" : "") + "'><small>" + esc(w.label) + "</small>" +
        "<div class='aia-cash-row in'><span>Inflow (" + w.inflow_count + ")</span><b>" + money(w.inflow) + "</b></div>" +
        "<div class='aia-cash-row out'><span>Outflow (" + w.outflow_count + ")</span><b>" + money(w.outflow) + "</b></div>" +
        "<div class='aia-cash-row net " + (w.net < 0 ? "neg" : "pos") + "'><span>Net</span><b>" + money(w.net) + "</b></div></div>";
    }).join("") + "<p class='fine aia-cash-note'>Retainage receivable " + money(cf.retainage_receivable) + " &middot; retainage payable " +
      money(cf.retainage_payable) + " (released at completion, not in the forecast). Beyond 90 days: in " + money(cf.beyond_90.inflow) +
      " / out " + money(cf.beyond_90.outflow) + ".</p>";
  }

  function renderAging(sel, data, who) {
    var rows = (who === "job" ? data.jobs : data.vendors) || [];
    var head = "<thead><tr><th>" + (who === "job" ? "Job" : "Vendor / Sub") + "</th>" + BUCKETS.map(function (b) { return "<th>" + b[1] + "</th>"; }).join("") +
      "<th>Open Total</th><th>Retainage</th><th>Total incl. Ret.</th></tr></thead>";
    var body = rows.map(function (r) {
      var label = who === "job" ? (r.job_label || "-") : r.vendor;
      return "<tr><td class='div'>" + esc(label) + "</td>" + BUCKETS.map(function (b) {
        return "<td class='" + (b[0] !== "current" && r[b[0]] > 0 ? "aia-late" : "") + "'>" + (r[b[0]] ? money(r[b[0]]) : "&ndash;") + "</td>";
      }).join("") + "<td><b>" + money(r.total) + "</b></td><td>" + (r.retainage ? money(r.retainage) : "&ndash;") + "</td><td>" + money(r.total_with_retainage) + "</td></tr>";
    }).join("");
    var t = data.totals;
    var foot = "<tfoot><tr class='aia-tot'><td>Totals (" + t.count + " open)</td>" + BUCKETS.map(function (b) { return "<td>" + money(t[b[0]]) + "</td>"; }).join("") +
      "<td>" + money(t.total) + "</td><td>" + money(t.retainage) + "</td><td>" + money(t.total_with_retainage) + "</td></tr></tfoot>";
    $(sel).innerHTML = head + "<tbody>" + (body || "<tr><td colspan='9' class='empty'>Nothing open.</td></tr>") + "</tbody>" + foot;
    var items = data.items || [];
    var list = $(sel + "Items");
    if (list) list.innerHTML = items.length ? "<thead><tr><th>Document</th><th>" + (who === "job" ? "Job" : "Vendor") + "</th><th>Due</th><th>Days Past Due</th><th>Bucket</th><th>Amount</th><th></th></tr></thead><tbody>" +
      items.map(function (i) {
        var act = i.kind === "receipt" || i.kind === "reimbursement" || i.kind === "vendor_bill" ? "<button type='button' class='ghost sm' data-aia-paid='" + i.ref_id + "'>Mark Paid</button>" : "";
        return "<tr><td>" + esc(i.document) + "</td><td>" + esc(who === "job" ? (i.job_number + " " + i.job_name) : i.party) + "</td><td>" + esc(i.due_date) + "</td><td>" +
          (i.days_past_due || "&ndash;") + "</td><td>" + esc((BUCKETS.find(function (b) { return b[0] === i.bucket; }) || [0, i.bucket])[1]) + "</td><td>" + money(i.amount) + "</td><td class='acts'>" + act + "</td></tr>";
      }).join("") + "</tbody>" : "";
  }

  function burdenTotal() { var f = $("#aiaBurden"); return r2(BURDEN.reduce(function (s, n) { return s + num(f[n].value); }, 0)); }
  function renderBurden(b) {
    var f = $("#aiaBurden");
    BURDEN.forEach(function (n) { if (document.activeElement !== f[n]) f[n].value = b[n]; });
    $("#aiaBurdenTotal").textContent = "Total Burden " + burdenTotal().toFixed(2) + "%";
  }

  /* ---------------- pay apps ---------------- */
  function renderApps() {
    var j = (S.jobs || []).find(function (x) { return String(x.id) === String(S.jobId); });
    $("#aiaJobName").textContent = j ? "\u00b7 " + j.job_number + " " + j.name : "";
    $("#aiaList").innerHTML = X.apps.length ? X.apps.map(function (a) {
      return "<button type='button' class='aia-app" + (X.cur && X.cur.id === a.id ? " active" : "") + "' data-aia-open='" + a.id + "'><b>App #" + a.application_number + "</b>" +
        "<small>Period to " + esc(a.period_to) + "</small>" + pill(a.status) + "<span>" + money(a.current_payment_due) + " due &middot; " + Number(a.percent_complete).toFixed(1) + "%</span></button>";
    }).join("") : "<p class='empty'>" + (S.jobId ? "No pay applications on this job yet. Use + New Pay App to auto-fill the Schedule of Values from the job budget." : "Pick a job first.") + "</p>";
  }

  async function openApp(id) {
    var a = await api("/v1/aia-pay-apps/" + id);
    X.cur = a; X.lines = a.lines.map(function (l) { return Object.assign({}, l); }); X.dirty = false;
    renderApps(); renderEditor();
  }

  function renderEditor() {
    var a = X.cur, f = $("#aiaHdr");
    $("#aiaEditor").hidden = !a;
    if (!a) return;
    $("#aiaEdTitle").textContent = "Application #" + a.application_number;
    $("#aiaEdStatus").innerHTML = pill(a.status);
    ["period_to", "owner_name", "architect_name", "contract_date", "original_contract_sum", "net_change_orders", "retainage_work_pct", "retainage_stored_pct"].forEach(function (n) {
      f[n].value = a[n] == null ? "" : a[n];
    });
    f.less_previous_certificates.value = a.less_previous_certificates_override == null ? "" : a.less_previous_certificates_override;
    f.less_previous_certificates.placeholder = "Auto: " + money(a.g702.less_previous_certificates);
    $("#aiaStatusBtns").innerHTML = (NEXT[a.status] || []).map(function (s) { return "<button type='button' class='" + (s[0] === "draft" || s[1].indexOf("Back") === 0 || s[1].indexOf("Reopen") === 0 ? "ghost" : "primary") + " sm' data-aia-status='" + s[0] + "'>" + esc(s[1]) + "</button>"; }).join("");
    renderLines();
  }

  function lineCalc(l, a) {
    var prev = num(l.work_previous), th = num(l.work_this_period), st = num(l.materials_stored), sv = num(l.scheduled_value);
    var rp = l.retainage_pct == null || l.retainage_pct === "" ? num(a.retainage_work_pct) : num(l.retainage_pct);
    var g = r2(prev + th + st);
    return { g: g, pct: sv > 0 ? g / sv * 100 : 0, bal: r2(sv - g), ret: r2((prev + th) * rp / 100) + r2(st * num(a.retainage_stored_pct) / 100) };
  }

  function preview() {
    var a = X.cur, f = $("#aiaHdr");
    var hdr = { retainage_work_pct: num(f.retainage_work_pct.value), retainage_stored_pct: num(f.retainage_stored_pct.value) };
    var T = { sv: 0, prev: 0, th: 0, st: 0, g: 0, bal: 0, ret: 0 };
    X.lines.forEach(function (l) {
      if (l._delete) return;
      var c = lineCalc(l, hdr);
      T.sv += num(l.scheduled_value); T.prev += num(l.work_previous); T.th += num(l.work_this_period); T.st += num(l.materials_stored);
      T.g += c.g; T.bal += c.bal; T.ret += c.ret;
    });
    var toDate = num(f.original_contract_sum.value) + num(f.net_change_orders.value);
    var earned = r2(T.g - T.ret);
    var lessPrev = f.less_previous_certificates.value.trim() === "" ? a.g702.less_previous_certificates : num(f.less_previous_certificates.value);
    var due = r2(earned - lessPrev);
    var rows = [["1. Original Contract Sum", num(f.original_contract_sum.value)], ["2. Net Change by Change Orders", num(f.net_change_orders.value)],
      ["3. Contract Sum to Date", toDate], ["4. Total Completed & Stored to Date", T.g], ["5. Retainage (work + stored)", T.ret],
      ["6. Total Earned Less Retainage", earned], ["7. Less Previous Certificates", lessPrev], ["8. Current Payment Due", due],
      ["9. Balance to Finish incl. Retainage", r2(toDate - earned)]];
    $("#aiaG702").innerHTML = rows.map(function (r, i) {
      return "<div class='aia-g7" + (i === 7 ? " due" : "") + "'><span>" + esc(r[0]) + "</span><b>" + money(r[1]) + "</b></div>";
    }).join("") + (Math.abs(r2(T.sv) - r2(toDate)) > 0.005 ? "<p class='aia-warn'>Schedule of Values total " + money(T.sv) + " does not match the contract sum to date " + money(toDate) + ".</p>" : "") +
      (X.dirty ? "<p class='fine'>Unsaved changes &mdash; preview only. Click Save Changes.</p>" : "");
    $("#aiaDueBadge").textContent = "Current Payment Due " + money(due);
    var tf = $("#aiaLines tfoot");
    if (tf) tf.innerHTML = "<tr class='aia-tot'><td colspan='2'>Grand Total</td><td>" + money(T.sv) + "</td><td>" + money(T.prev) + "</td><td>" + money(T.th) + "</td><td></td><td>" + money(T.st) +
      "</td><td>" + money(T.g) + "</td><td>" + (T.sv > 0 ? (T.g / T.sv * 100).toFixed(1) : "0.0") + "%</td><td>" + money(T.bal) + "</td><td>" + money(T.ret) + "</td><td></td></tr>";
  }

  function inp(i, name, v, cls) {
    return "<input class='aia-in " + (cls || "") + "' data-li='" + i + "' data-f='" + name + "' value='" + esc(v == null ? "" : String(v)) + "' inputmode='decimal'>";
  }

  function renderLines() {
    var a = X.cur, locked = a.status === "paid";
    var body = X.lines.map(function (l, i) {
      if (l._delete) return "";
      var c = lineCalc(l, a), sv = num(l.scheduled_value);
      var pct = sv > 0 ? r2(num(l.work_this_period) / sv * 100) : 0;
      return "<tr data-row='" + i + "'><td>" + inp(i, "csi_division", l.csi_division, "sm") + "</td><td>" + inp(i, "description", l.description, "wide") + "</td>" +
        "<td>" + inp(i, "scheduled_value", l.scheduled_value) + "</td><td>" + money(l.work_previous) + "</td>" +
        "<td>" + inp(i, "work_this_period", l.work_this_period) + "</td><td>" + inp(i, "this_period_pct", pct, "sm") + "</td>" +
        "<td>" + inp(i, "materials_stored", l.materials_stored) + "</td><td class='g'>" + money(c.g) + "</td>" +
        "<td>" + c.pct.toFixed(1) + "%</td><td>" + money(c.bal) + "</td><td>" + money(c.ret) + "</td>" +
        "<td class='acts'>" + (locked ? "" : "<button type='button' class='flag sm' data-aia-dline='" + i + "' aria-label='Remove line'>&times;</button>") + "</td></tr>";
    }).join("");
    $("#aiaLines").innerHTML = "<thead><tr><th>A CSI</th><th>B Description</th><th>C Scheduled Value</th><th>D Previous</th><th>E This Period $</th><th>This Period %</th>" +
      "<th>F Stored Materials</th><th>G Completed &amp; Stored</th><th>% (G/C)</th><th>H Balance</th><th>I Retainage</th><th></th></tr></thead><tbody>" +
      (body || "<tr><td colspan='12' class='empty'>No Schedule of Values lines. Use + Add Line.</td></tr>") + "</tbody><tfoot></tfoot>";
    $$("#aiaLines input").forEach(function (el) { el.disabled = locked; });
    preview();
  }

  function onLineInput(ev) {
    var el = ev.target;
    if (!el.classList || !el.classList.contains("aia-in")) return;
    var i = Number(el.dataset.li), f = el.dataset.f, l = X.lines[i];
    if (f === "this_period_pct") l.work_this_period = r2(num(l.scheduled_value) * num(el.value) / 100);
    else if (f === "csi_division" || f === "description") l[f] = el.value;
    else l[f] = num(el.value);
    X.dirty = true;
    var row = el.closest("tr"), c = lineCalc(l, { retainage_work_pct: num($("#aiaHdr").retainage_work_pct.value), retainage_stored_pct: num($("#aiaHdr").retainage_stored_pct.value) });
    var cells = row.children;
    if (f === "this_period_pct") cells[4].querySelector("input").value = l.work_this_period;
    if (f === "work_this_period" || f === "scheduled_value") { var sv = num(l.scheduled_value); cells[5].querySelector("input").value = sv > 0 ? r2(num(l.work_this_period) / sv * 100) : 0; }
    cells[7].textContent = money(c.g); cells[8].textContent = c.pct.toFixed(1) + "%"; cells[9].textContent = money(c.bal); cells[10].textContent = money(c.ret);
    preview();
  }

  function payload() {
    var f = $("#aiaHdr"), body = {};
    ["period_to", "contract_date"].forEach(function (n) { body[n] = f[n].value || null; });
    if (!body.period_to) delete body.period_to;
    ["owner_name", "architect_name"].forEach(function (n) { body[n] = f[n].value.trim() || null; });
    ["original_contract_sum", "net_change_orders", "retainage_work_pct", "retainage_stored_pct"].forEach(function (n) { body[n] = num(f[n].value); });
    body.less_previous_certificates = f.less_previous_certificates.value.trim() === "" ? null : num(f.less_previous_certificates.value);
    body.lines = X.lines.map(function (l, i) {
      if (l._delete) return l.id ? { id: l.id, delete: true } : null;
      var o = { csi_division: String(l.csi_division || "01"), description: l.description || "", scheduled_value: num(l.scheduled_value),
        work_this_period: num(l.work_this_period), materials_stored: num(l.materials_stored), sort_order: (i + 1) * 10 };
      if (l.id) o.id = l.id;
      return o;
    }).filter(Boolean);
    return body;
  }

  async function save() {
    if (!X.cur) return;
    try { X.cur = await send("PATCH", "/v1/aia-pay-apps/" + X.cur.id, payload()); X.lines = X.cur.lines.map(function (l) { return Object.assign({}, l); });
      X.dirty = false; toast("Pay application saved"); renderEditor(); await refreshSide(); } catch (e) { fail(e); }
  }

  async function refreshSide() {
    X.apps = await api("/v1/jobs/" + S.jobId + "/aia-pay-apps"); renderApps();
    var res = await Promise.all([api("/v1/accounting/aging/kpis"), api("/v1/accounting/cashflow"), api("/v1/accounting/aging/ar")]);
    renderKpis(res[0]); renderCash(res[1]); renderAging("#aiaAr", res[2], "job");
  }

  async function newApp() {
    if (!S.jobId) return toast("Pick a job first", true);
    try {
      var a = await send("POST", "/v1/jobs/" + S.jobId + "/aia-pay-apps", { seed_from_budget: true });
      toast("Application #" + a.application_number + " created" + (a.application_number > 1 ? " (carried forward from #" + (a.application_number - 1) + ")" : " from the job budget"));
      X.cur = a; X.lines = a.lines.map(function (l) { return Object.assign({}, l); }); X.dirty = false;
      await refreshSide(); renderEditor();
    } catch (e) { fail(e); }
  }

  async function onClick(ev) {
    var b = ev.target.closest("button");
    if (!b) return;
    try {
      if (b.dataset.aiaOpen) { if (X.dirty && !confirm("Discard unsaved changes?")) return; return openApp(Number(b.dataset.aiaOpen)); }
      if (b.dataset.aiaStatus) { if (X.dirty) await save(); X.cur = await send("PATCH", "/v1/aia-pay-apps/" + X.cur.id, { status: b.dataset.aiaStatus });
        toast("Application #" + X.cur.application_number + " " + b.dataset.aiaStatus); X.lines = X.cur.lines.map(function (l) { return Object.assign({}, l); }); renderEditor(); return refreshSide(); }
      if (b.dataset.aiaDline != null) { var l = X.lines[Number(b.dataset.aiaDline)]; l._delete = true; X.dirty = true; return renderLines(); }
      if (b.dataset.aiaPaid) { await send("PATCH", "/v1/accounting/payables/receipts/" + b.dataset.aiaPaid, {}); toast("Marked paid"); return render(); }
      if (b.id === "aiaAddLine") { X.lines.push({ csi_division: "01", description: "", scheduled_value: 0, work_previous: 0, work_this_period: 0, materials_stored: 0 }); X.dirty = true; return renderLines(); }
      if (b.id === "aiaSave") return save();
      if (b.id === "aiaPdf") { if (X.dirty) await save(); return download("/v1/aia-pay-apps/" + X.cur.id + "/pdf", "Calhoun-Co-AIA-Pay-App-" + X.cur.application_number + ".pdf"); }
      if (b.id === "aiaDelete") { if (!confirm("Delete application #" + X.cur.application_number + "?")) return;
        await api("/v1/aia-pay-apps/" + X.cur.id, { method: "DELETE" }); toast("Pay application deleted"); X.cur = null; X.dirty = false; return render(); }
      if (b.id === "aiaNew") return newApp();
    } catch (e) { fail(e); }
  }

  async function saveBurden(ev) {
    ev.preventDefault();
    var f = $("#aiaBurden"), body = {};
    BURDEN.forEach(function (n) { body[n] = num(f[n].value); });
    try { var b = await send("PATCH", "/v1/accounting/labor-burden", body); renderBurden(b);
      toast("Labor burden saved: " + Number(b.total_burden_pct).toFixed(2) + "% - Job Cost Ledger & WIP now show loaded labor");
      var k = await api("/v1/accounting/aging/kpis"); renderKpis(k); } catch (e) { fail(e); }
  }

  function wire() {
    if (!$("#aiaLines")) return;
    $$("[data-acct-sub]").forEach(function (b) { b.addEventListener("click", function () { if (b.dataset.acctSub === "aia") setTimeout(function () { render().catch(fail); }, 0); }); });
    window.addEventListener("co:tab", function (ev) { if (ev.detail === "accounting") setTimeout(function () { render().catch(fail); }, 0); });
    window.addEventListener("co:signed-out", function () { X.apps = []; X.cur = null; X.lines = []; X.dirty = false; });
    var js = $("#jobSelect");
    if (js) js.addEventListener("change", function () { X.cur = null; X.dirty = false; setTimeout(function () { render().catch(fail); }, 0); });
    var pane = $("[data-acct-pane='aia']");
    pane.addEventListener("click", onClick);
    $("#aiaLines").addEventListener("input", onLineInput);
    $("#aiaHdr").addEventListener("input", function () { X.dirty = true; preview(); });
    $("#aiaHdr").addEventListener("submit", function (ev) { ev.preventDefault(); save(); });
    $("#aiaBurden").addEventListener("input", function () { $("#aiaBurdenTotal").textContent = "Total Burden " + burdenTotal().toFixed(2) + "%"; });
    $("#aiaBurden").addEventListener("submit", saveBurden);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire); else wire();
  window.CoAgingAia = { render: render };
})();
