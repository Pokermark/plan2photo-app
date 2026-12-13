/* Phase 20 (v8.5.0): Schedule & Logs tab - Daily Field Logs + Job Schedule for the job picked in the job bar.
   Daily Field Logs: + New Daily Log form (date, weather, high temp, weather delay, crew / sub counts, work completed,
   deliveries, delays / issues, safety notes, visitors), Download Weekly Owner Update PDF (branded Calhoun & Co), and
   newest-first log cards with the job photos sent in that day, weather-delay badges, Edit and Delete.
   Job Schedule: KPI cards (Total Tasks, Completed, Delayed / Alerts, Overall %), a slip-alert banner (overdue tasks and
   tasks starting before a delayed / unfinished predecessor), a timeline table with % complete bars and status pills,
   quick Edit / Mark Complete / Delete, and the + Add Task / Milestone form with a predecessor picker.
   Uses globals from app.js ($, $$, esc, api, S, can, toast, fail, download, showTab). Everything lives inside this IIFE
   so it declares nothing at the top level (no const / let / class collisions with the other scripts).
   Every endpoint is also role-checked on the server (field: logs + read schedule; office / super: everything). */
"use strict";
(function () {
  var JSONH = { "Content-Type": "application/json" };
  var WEATHER = ["Clear", "Partly Cloudy", "Cloudy", "Rain", "Storm / Wind", "Fog", "Extreme Heat", "Cold"];
  var WX_ICON = { "Clear": "\u2600\ufe0f", "Partly Cloudy": "\u26c5", "Cloudy": "\u2601\ufe0f", "Rain": "\ud83c\udf27\ufe0f",
    "Storm / Wind": "\u26c8\ufe0f", "Fog": "\ud83c\udf2b\ufe0f", "Extreme Heat": "\ud83d\udd25", "Cold": "\u2744\ufe0f" };
  var ST = { not_started: "Not Started", in_progress: "In Progress", completed: "Completed", delayed: "Delayed" };
  var F = { sub: "logs", logs: [], sched: null, editLog: null, editTask: null, jobId: null };

  function canAny() { return S.me && can("dailylogs.view", "schedule.view"); }
  function paneOn() { return document.body.dataset.tab === "fieldops"; }
  function send(method, path, body) { return api(path, { method: method, headers: JSONH, body: JSON.stringify(body || {}) }); }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function iso(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
  function today() { return iso(new Date()); }
  function daysAgo(n) { var d = new Date(); d.setDate(d.getDate() - n); return iso(d); }
  function nice(s) {
    if (!s) return "-";
    var p = String(s).split("-"); var d = new Date(Number(p[0]), Number(p[1]) - 1, Number(p[2]));
    return d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" });
  }
  function short(s) {
    if (!s) return "-";
    var p = String(s).split("-"); var d = new Date(Number(p[0]), Number(p[1]) - 1, Number(p[2]));
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  function intOrNull(v) { var s = String(v == null ? "" : v).trim(); return s === "" || isNaN(Number(s)) ? null : Math.round(Number(s)); }
  function txt(v) { var s = String(v == null ? "" : v).trim(); return s === "" ? null : s; }
  function kpi(label, value, cls) { return "<div class='acct-kpi fo-kpi " + (cls || "") + "'><small>" + esc(label) + "</small><b>" + value + "</b></div>"; }
  function pill(st) { return "<span class='tag fo-pill " + esc(st) + "'>" + esc(ST[st] || st) + "</span>"; }

  /* ---------------- sub-tabs ---------------- */
  function showSub(name) {
    var btns = $$("[data-fo-sub]").filter(function (b) { return !b.hidden; });
    var b = btns.find(function (x) { return x.dataset.foSub === name; }) || btns[0];
    if (!b) return;
    F.sub = b.dataset.foSub;
    $$("[data-fo-sub]").forEach(function (x) { var on = x === b; x.classList.toggle("active", on); x.setAttribute("aria-selected", on); });
    $$(".fo-pane").forEach(function (p) { p.hidden = p.id !== "fo-" + F.sub; });
    render().catch(fail);
  }

  function applyPerms() {
    if (!S.me) return;
    $("[data-fo-sub='logs']").hidden = !can("dailylogs.view");
    $("[data-fo-sub='schedule']").hidden = !can("schedule.view");
    $("#foNewLog").hidden = !can("dailylogs.write");
    $("#foNewTask").hidden = !can("schedule.manage");
  }

  async function render() {
    if (!canAny() || !paneOn()) return;
    applyPerms();
    if (String(F.jobId) !== String(S.jobId)) { F.jobId = S.jobId; closeLogForm(); closeTaskForm(); }
    var name = (S.jobs || []).find(function (j) { return String(j.id) === String(S.jobId); });
    $$(".fo-jobname").forEach(function (el) { el.textContent = name ? name.job_number + " - " + name.name : ""; });
    if (!S.jobId) {
      $("#foLogList").innerHTML = "<p class='empty'>Pick a job in the job bar first.</p>";
      $("#foTaskTable").innerHTML = ""; $("#foKpis").innerHTML = ""; $("#foAlerts").hidden = true;
      return;
    }
    if (F.sub === "logs" && can("dailylogs.view")) await renderLogs();
    else if (F.sub === "schedule" && can("schedule.view")) await renderSchedule();
  }

  /* ---------------- daily logs ---------------- */
  async function renderLogs() {
    F.logs = await api("/v1/jobs/" + S.jobId + "/daily-logs");
    var el = $("#foLogList");
    if (!F.logs.length) { el.innerHTML = "<p class='empty'>No daily logs on this job yet." + (can("dailylogs.write") ? " Tap <b>+ New Daily Log</b> to add today's." : "") + "</p>"; return; }
    var wk = F.logs.filter(function (l) { return l.log_date >= daysAgo(6); });
    var md = wk.reduce(function (a, l) { return a + l.man_days; }, 0);
    var wd = wk.filter(function (l) { return l.weather_delay; }).length;
    $("#foLogStats").innerHTML = "<span><b>" + F.logs.length + "</b> log" + (F.logs.length === 1 ? "" : "s") + "</span>" +
      "<span>Last 7 days: <b>" + md + "</b> man-days</span><span><b>" + wd + "</b> weather delay day" + (wd === 1 ? "" : "s") + "</span>";
    el.innerHTML = F.logs.map(logCard).join("");
  }

  function logCard(l) {
    var extra = [["\ud83d\ude9a Deliveries", l.materials_delivered], ["\u26a0\ufe0f Delays / Issues", l.delays_issues],
      ["\ud83e\uddba Safety", l.safety_notes], ["\ud83d\udc64 Visitors", l.visitors]].filter(function (x) { return x[1]; });
    var acts = (can("dailylogs.write") ? "<button type='button' class='ghost sm' data-fo-edit-log='" + l.id + "'>Edit</button>" : "") +
      (can("dailylogs.delete") ? "<button type='button' class='flag sm' data-fo-del-log='" + l.id + "'>Delete</button>" : "");
    return "<article class='fo-log" + (l.weather_delay ? " delay" : "") + "'>" +
      "<header class='fo-log-h'><div><h3>" + esc(nice(l.log_date)) + "</h3><small>" + esc(l.created_by ? "Logged by " + l.created_by : "") + "</small></div>" +
      "<div class='fo-badges'><span class='tag fo-wx'>" + (WX_ICON[l.weather] || "") + " " + esc(l.weather) +
      (l.temp_high_f != null ? " &middot; " + esc(l.temp_high_f) + "&deg;F" : "") + "</span>" +
      (l.weather_delay ? "<span class='tag fo-delay'>Weather Delay</span>" : "") +
      "<button type='button' class='tag fo-photos" + (l.photo_count ? " has" : "") + "' data-fo-photos='1' title='Photos sent in from this job on this day'>" +
      "\ud83d\udcf7 " + l.photo_count + " photo" + (l.photo_count === 1 ? "" : "s") + "</button></div></header>" +
      "<div class='fo-crew'><span><b>" + l.crew_count + "</b> crew</span><span><b>" + l.sub_count + "</b> subs</span><span><b>" + l.man_days + "</b> man-days</span></div>" +
      "<p class='fo-work'>" + esc(l.work_completed) + "</p>" +
      (extra.length ? "<dl class='fo-extra'>" + extra.map(function (x) { return "<dt>" + x[0] + "</dt><dd>" + esc(x[1]) + "</dd>"; }).join("") + "</dl>" : "") +
      (acts ? "<div class='fo-acts'>" + acts + "</div>" : "") + "</article>";
  }

  function openLogForm(l) {
    var f = $("#foLogForm");
    F.editLog = l ? l.id : null;
    f.reset();
    $("#foLogTitle").textContent = l ? "Edit Daily Log - " + nice(l.log_date) : "New Daily Log";
    f.log_date.value = l ? l.log_date : today();
    f.weather.value = l ? l.weather : "Clear";
    f.temp_high_f.value = l && l.temp_high_f != null ? l.temp_high_f : "";
    f.weather_delay.checked = !!(l && l.weather_delay);
    f.crew_count.value = l ? l.crew_count : "";
    f.sub_count.value = l ? l.sub_count : "";
    ["work_completed", "materials_delivered", "delays_issues", "safety_notes", "visitors"].forEach(function (k) { f[k].value = l && l[k] ? l[k] : ""; });
    $("#foLogWrap").hidden = false;
    f.work_completed.focus();
    $("#foLogWrap").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function closeLogForm() { F.editLog = null; var w = $("#foLogWrap"); if (w) w.hidden = true; }

  async function saveLog(ev) {
    ev.preventDefault();
    var f = ev.target;
    var body = { log_date: f.log_date.value || today(), weather: f.weather.value || "Clear", temp_high_f: intOrNull(f.temp_high_f.value),
      weather_delay: f.weather_delay.checked, crew_count: intOrNull(f.crew_count.value) || 0, sub_count: intOrNull(f.sub_count.value) || 0,
      work_completed: (f.work_completed.value || "").trim(), materials_delivered: txt(f.materials_delivered.value),
      delays_issues: txt(f.delays_issues.value), safety_notes: txt(f.safety_notes.value), visitors: txt(f.visitors.value) };
    if (!body.work_completed) { toast("Describe the work completed", true); return; }
    if (F.editLog) await send("PATCH", "/v1/daily-logs/" + F.editLog, body);
    else { if (body.temp_high_f == null) delete body.temp_high_f; await send("POST", "/v1/jobs/" + S.jobId + "/daily-logs", body); }
    toast(F.editLog ? "Daily log updated" : "Daily log saved");
    closeLogForm();
    await renderLogs();
  }

  async function weeklyPdf() {
    if (!S.jobId) { toast("Pick a job first", true); return; }
    var s = $("#foWkStart").value || daysAgo(6), e = $("#foWkEnd").value || today();
    if (s > e) { toast("Start date must be on or before the end date", true); return; }
    await download("/v1/jobs/" + S.jobId + "/daily-logs/weekly-report.pdf?start_date=" + s + "&end_date=" + e, "Calhoun-Co-Weekly-Update.pdf");
  }

  /* ---------------- schedule ---------------- */
  async function renderSchedule() {
    F.sched = await api("/v1/jobs/" + S.jobId + "/schedule");
    var s = F.sched.summary, al = F.sched.slip_alerts;
    $("#foKpis").innerHTML = kpi("Total Tasks", s.total + (s.milestones ? " <small>(" + s.milestones + " milestone" + (s.milestones === 1 ? "" : "s") + ")</small>" : "")) +
      kpi("Completed", s.completed + " <small>/ " + s.in_progress + " in progress</small>", s.completed && s.completed === s.total ? "ok" : "") +
      kpi("Delayed / Alerts", s.delayed + " / " + al.length, (s.delayed || al.length) ? "bad" : "ok") +
      kpi("Overall %", Number(s.overall_pct || 0).toFixed(1) + "%" + bar(s.overall_pct), "");
    var ab = $("#foAlerts");
    ab.hidden = !al.length;
    ab.innerHTML = al.length ? "<b>\u26a0\ufe0f " + al.length + " schedule slip alert" + (al.length === 1 ? "" : "s") + "</b><ul>" +
      al.map(function (a) { return "<li><span class='tag fo-alert-type'>" + (a.type === "overdue" ? "Overdue" : "Blocked") + "</span> " + esc(a.message) + "</li>"; }).join("") + "</ul>" : "";
    renderTaskTable();
    fillPredecessors();
  }

  function bar(p) {
    var v = Math.max(0, Math.min(100, Number(p) || 0));
    return "<span class='fo-bar' role='progressbar' aria-valuenow='" + v + "' aria-valuemin='0' aria-valuemax='100'><i style='width:" + v + "%'></i></span>";
  }

  function renderTaskTable() {
    var t = $("#foTaskTable"), tasks = F.sched.tasks, mg = can("schedule.manage");
    if (!tasks.length) { t.innerHTML = "<tbody><tr><td class='empty'>No schedule tasks yet." + (mg ? " Add the first task or milestone below." : "") + "</td></tr></tbody>"; return; }
    var lo = F.sched.summary.start_date, hi = F.sched.summary.finish_date;
    var span = Math.max(1, dayDiff(lo, hi) + 1);
    t.innerHTML = "<thead><tr><th>CSI</th><th>Task / Milestone</th><th>Trade / Sub</th><th>Start &ndash; End</th><th class='fo-tl'>Timeline</th><th>% Complete</th><th>Status</th>" +
      (mg ? "<th></th>" : "") + "</tr></thead><tbody>" + tasks.map(function (x) {
        var left = dayDiff(lo, x.start_date) / span * 100, width = Math.max(x.duration_days / span * 100, 1.5);
        var flags = (x.is_overdue ? "<span class='tag fo-flag bad'>Overdue</span>" : "") + (x.is_blocked ? "<span class='tag fo-flag warn'>Blocked</span>" : "");
        return "<tr class='" + (x.is_overdue || x.is_blocked || x.status === "delayed" ? "fo-late " : "") + (x.status === "completed" ? "fo-done" : "") + "'>" +
          "<td data-l='CSI'>" + esc(x.csi_division || "-") + "</td>" +
          "<td data-l='Task'><b>" + (x.is_milestone ? "<span class='tag fo-ms'>\u25c6 Milestone</span> " : "") + esc(x.title) + "</b>" +
          (x.predecessor_title ? "<small>after " + esc(x.predecessor_title) + "</small>" : "") + (x.notes ? "<small>" + esc(x.notes) + "</small>" : "") + flags + "</td>" +
          "<td data-l='Trade / Sub'>" + esc(x.assigned_trade || "-") + "</td>" +
          "<td data-l='Dates' class='fo-dates'>" + esc(short(x.start_date)) + (x.end_date !== x.start_date ? " &ndash; " + esc(short(x.end_date)) : "") +
          "<small>" + x.duration_days + " day" + (x.duration_days === 1 ? "" : "s") + "</small></td>" +
          "<td class='fo-tl' data-l='Timeline'><span class='fo-gantt'><i class='" + esc(x.status) + (x.is_milestone ? " ms" : "") + "' style='left:" + left.toFixed(2) + "%;width:" + width.toFixed(2) + "%'></i></span></td>" +
          "<td data-l='% Complete' class='fo-pct'>" + bar(x.percent_complete) + "<small>" + x.percent_complete + "%</small></td>" +
          "<td data-l='Status'>" + pill(x.status) + "</td>" +
          (mg ? "<td class='fo-row-acts'><button type='button' class='ghost sm' data-fo-edit-task='" + x.id + "'>Edit</button>" +
            (x.status !== "completed" ? "<button type='button' class='primary sm' data-fo-done-task='" + x.id + "'>Mark Complete</button>" : "") +
            "<button type='button' class='flag sm' data-fo-del-task='" + x.id + "'>Delete</button></td>" : "") + "</tr>";
      }).join("") + "</tbody>";
  }

  function dayDiff(a, b) {
    if (!a || !b) return 0;
    var pa = a.split("-"), pb = b.split("-");
    return Math.round((Date.UTC(+pb[0], +pb[1] - 1, +pb[2]) - Date.UTC(+pa[0], +pa[1] - 1, +pa[2])) / 86400000);
  }

  function fillPredecessors() {
    var sel = $("#foTaskForm").predecessor_id, cur = sel.value;
    sel.innerHTML = "<option value=''>None</option>" + (F.sched ? F.sched.tasks : []).filter(function (x) { return x.id !== F.editTask; })
      .map(function (x) { return "<option value='" + x.id + "'>" + esc((x.csi_division ? x.csi_division + " - " : "") + x.title + " (ends " + short(x.end_date) + ")") + "</option>"; }).join("");
    sel.value = cur;
  }

  function openTaskForm(x) {
    var f = $("#foTaskForm");
    F.editTask = x ? x.id : null;
    f.reset();
    fillPredecessors();
    $("#foTaskTitle").textContent = x ? "Edit Task - " + x.title : "Add Task / Milestone";
    f.title.value = x ? x.title : "";
    f.csi_division.value = x && x.csi_division ? x.csi_division : "";
    f.assigned_trade.value = x && x.assigned_trade ? x.assigned_trade : "";
    f.start_date.value = x ? x.start_date : today();
    f.end_date.value = x ? x.end_date : "";
    f.status.value = x ? x.status : "not_started";
    f.percent_complete.value = x ? x.percent_complete : 0;
    f.is_milestone.checked = !!(x && x.is_milestone);
    f.predecessor_id.value = x && x.predecessor_id ? String(x.predecessor_id) : "";
    f.notes.value = x && x.notes ? x.notes : "";
    $("#foTaskWrap").hidden = false;
    f.title.focus();
    $("#foTaskWrap").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function closeTaskForm() { F.editTask = null; var w = $("#foTaskWrap"); if (w) w.hidden = true; }

  async function saveTask(ev) {
    ev.preventDefault();
    var f = ev.target;
    var body = { title: (f.title.value || "").trim(), csi_division: txt(f.csi_division.value), assigned_trade: txt(f.assigned_trade.value),
      start_date: f.start_date.value, end_date: f.end_date.value || f.start_date.value, status: f.status.value,
      percent_complete: Math.max(0, Math.min(100, intOrNull(f.percent_complete.value) || 0)), is_milestone: f.is_milestone.checked,
      predecessor_id: f.predecessor_id.value ? Number(f.predecessor_id.value) : null, notes: txt(f.notes.value) };
    if (!body.title || !body.start_date) { toast("A task needs a name and a start date", true); return; }
    if (body.end_date < body.start_date) { toast("End date can't be before the start date", true); return; }
    if (F.editTask) await send("PATCH", "/v1/schedule/" + F.editTask, body);
    else {
      Object.keys(body).forEach(function (k) { if (body[k] === null) delete body[k]; });
      await send("POST", "/v1/jobs/" + S.jobId + "/schedule", body);
    }
    toast(F.editTask ? "Task updated" : (body.is_milestone ? "Milestone added" : "Task added"));
    closeTaskForm();
    await renderSchedule();
  }

  /* ---------------- events ---------------- */
  function onClick(ev) {
    var b = ev.target.closest("button");
    if (!b || !$("#tab-fieldops").contains(b)) return;
    var d = b.dataset, run = function (p) { Promise.resolve(p).catch(fail); };
    if (d.foSub) return showSub(d.foSub);
    if (d.foEditLog) return openLogForm(F.logs.find(function (l) { return String(l.id) === d.foEditLog; }));
    if (d.foDelLog) {
      if (!confirm("Delete this daily log? This can't be undone.")) return;
      return run(api("/v1/daily-logs/" + d.foDelLog, { method: "DELETE" }).then(function () { toast("Daily log deleted"); return renderLogs(); }));
    }
    if (d.foPhotos) { if (typeof showTab === "function") showTab("photos"); return; }
    var task = function () { return F.sched.tasks.find(function (x) { return String(x.id) === (d.foEditTask || d.foDoneTask || d.foDelTask); }); };
    if (d.foEditTask) return openTaskForm(task());
    if (d.foDoneTask) return run(send("PATCH", "/v1/schedule/" + d.foDoneTask, { status: "completed" }).then(function () { toast("Marked complete"); return renderSchedule(); }));
    if (d.foDelTask) {
      var t = task();
      if (!confirm("Delete \"" + (t ? t.title : "this task") + "\" from the schedule?")) return;
      return run(api("/v1/schedule/" + d.foDelTask, { method: "DELETE" }).then(function () { toast("Task deleted"); return renderSchedule(); }));
    }
  }

  function init() {
    if (!$("#tab-fieldops")) return;
    $("#foWkStart").value = daysAgo(6); $("#foWkEnd").value = today();
    $("#foLogForm").weather.innerHTML = WEATHER.map(function (w) { return "<option>" + esc(w) + "</option>"; }).join("");
    document.addEventListener("click", onClick);
    $("#foNewLog").addEventListener("click", function () { openLogForm(null); });
    $("#foLogCancel").addEventListener("click", closeLogForm);
    $("#foLogForm").addEventListener("submit", function (ev) { saveLog(ev).catch(fail); });
    $("#foWeeklyPdf").addEventListener("click", function () { weeklyPdf().catch(fail); });
    $("#foNewTask").addEventListener("click", function () { openTaskForm(null); });
    $("#foTaskCancel").addEventListener("click", closeTaskForm);
    $("#foTaskForm").addEventListener("submit", function (ev) { saveTask(ev).catch(fail); });
    $("#foTaskForm").is_milestone.addEventListener("change", function (ev) { var f = ev.target.form; if (ev.target.checked) f.end_date.value = f.start_date.value; });
    $("#foTaskForm").status.addEventListener("change", function (ev) { if (ev.target.value === "completed") ev.target.form.percent_complete.value = 100; });
    window.addEventListener("co:tab", function (ev) { if (ev.detail === "fieldops") setTimeout(function () { showSub(F.sub); }, 0); });
    window.addEventListener("co:signed-in", applyPerms);
    window.addEventListener("co:refs", function () { if (paneOn()) setTimeout(function () { render().catch(fail); }, 0); });
    var js = $("#jobSelect");
    if (js) js.addEventListener("change", function () { setTimeout(function () { render().catch(fail); }, 0); });
    var rb = $("#refreshBtn");
    if (rb) rb.addEventListener("click", function () { setTimeout(function () { render().catch(fail); }, 0); });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
