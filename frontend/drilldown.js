/* Contractor Ops - interactive report drill-down (v8.10.0).
   Any number marked with data-dd (Job Costing table + summary cards, Accounting ledger / WIP / KPIs) opens a sheet that lists
   the exact records behind it (they add up to the number), and each record opens its detail with the source document.
   Rows with data-dd-rec (Accounting ledger items, Commitments) open the record detail directly.
   Uses globals from app.js ($, esc, api, S, usd, fail, i18n). Files are fetched through the existing authenticated routes
   and shown from a blob URL, so a document never needs a public link. Full-screen sheet on phones (see drilldown.css). */
"use strict";
(function () {
  const T = (k, p) => i18n.t(k, p);
  const V = { stack: [], job: null, opener: null, urls: [], seq: 0 };
  const IMG = /^image\//i;

  function fmtDate(s) {
    if (!s) return "";
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
    if (!m) return s;
    return new Date(+m[1], +m[2] - 1, +m[3]).toLocaleDateString(i18n.locale(), { year: "numeric", month: "short", day: "numeric" });
  }
  const money = n => usd(n);
  const st = s => { const k = "drill.st." + s; const v = T(k); return v === k ? s : v; };
  const tag = s => "<span class='tag " + esc(String(s || "").replace(/\s+/g, "_")) + "'>" + esc(st(s)) + "</span>";

  function shell() {
    let el = document.getElementById("ddBackdrop");
    if (el) return el;
    el = document.createElement("div");
    el.id = "ddBackdrop"; el.hidden = true;
    el.innerHTML = "<div id='ddPanel' role='dialog' aria-modal='true' aria-labelledby='ddTitle' tabindex='-1'>" +
      "<header class='dd-head'><button type='button' class='ghost dd-back' id='ddBack' hidden></button>" +
      "<div class='dd-titles'><h2 id='ddTitle'></h2><div class='dd-sub' id='ddSub'></div></div>" +
      "<button type='button' class='ghost dd-x' id='ddClose'></button></header><div id='ddBody' class='dd-body'></div></div>";
    document.body.appendChild(el);
    el.addEventListener("click", e => { if (e.target === el) close(); });
    el.querySelector("#ddClose").addEventListener("click", close);
    el.querySelector("#ddBack").addEventListener("click", back);
    return el;
  }
  function chrome() {
    const el = shell();
    const x = el.querySelector("#ddClose"); x.textContent = "\u00d7"; x.setAttribute("aria-label", T("drill.close")); x.title = T("drill.close");
    const b = el.querySelector("#ddBack"); b.textContent = "\u2190 " + T("drill.back"); b.hidden = V.stack.length < 2;
    return el;
  }
  function show() {
    const el = chrome();
    if (el.hidden) { V.opener = document.activeElement; el.hidden = false; document.body.classList.add("dd-open"); }
    el.querySelector("#ddPanel").focus({ preventScroll: true });
  }
  function revoke() { V.urls.forEach(u => URL.revokeObjectURL(u)); V.urls = []; }
  function close() {
    const el = document.getElementById("ddBackdrop"); if (!el || el.hidden) return;
    el.hidden = true; document.body.classList.remove("dd-open"); revoke(); V.stack = []; V.seq++;
    if (V.opener && V.opener.focus) { try { V.opener.focus({ preventScroll: true }); } catch (_) {} }
  }
  function back() { if (V.stack.length > 1) { V.stack.pop(); V.seq++; revoke(); render(); } }

  function setHead(title, sub) {
    const el = chrome();
    el.querySelector("#ddTitle").textContent = title;
    el.querySelector("#ddSub").textContent = sub || "";
  }
  function body(html) { const b = document.getElementById("ddBody"); b.innerHTML = html; b.scrollTop = 0; return b; }
  const loading = () => body("<p class='dd-msg'>" + esc(T("drill.loading")) + "</p>");
  const failed = e => body("<p class='dd-msg dd-err'>" + esc(T("drill.error", { msg: e.message || String(e) })) + "</p>");

  /* ---------------- level 1: the records behind a number ---------------- */
  async function openCell(metric, code, job) {
    V.job = job || S.jobId; V.stack = [{ kind: "list", metric: metric, code: code || "" }]; V.seq++; revoke();
    show(); loading(); setHead(T("drill.loading"), "");
    await load(V.stack[0]);
  }
  async function load(view) {
    const my = V.seq;
    try {
      const q = "?metric=" + encodeURIComponent(view.metric) + (view.code ? "&csi_code=" + encodeURIComponent(view.code) : "");
      const d = await api("/v1/jobs/" + V.job + "/drilldown" + q);
      if (my !== V.seq) return;
      view.data = d; render();
    } catch (e) { if (my === V.seq) { fail(e); failed(e); } }
  }
  function render() {
    const v = V.stack[V.stack.length - 1]; if (!v) return;
    chrome();
    if (v.kind === "list") renderList(v.data); else renderRecord(v.data);
  }
  function rowHtml(r) {
    const cue = r.has_file ? "<span class='dd-clip' title='" + esc(T("drill.hasDoc")) + "' aria-label='" + esc(T("drill.hasDoc")) + "'>\ud83d\udcce</span>"
      : r.related_file ? "<span class='dd-clip dd-maybe' title='" + esc(T("drill.maybeDoc")) + "' aria-label='" + esc(T("drill.maybeDoc")) + "'>\ud83d\udcce</span>" : "";
    return "<div class='dd-row' role='button' tabindex='0' data-rtype='" + esc(r.type) + "' data-rid='" + esc(r.id) + "'>" +
      "<span class='dd-c dd-date'>" + esc(fmtDate(r.date)) + "</span>" +
      "<span class='dd-c dd-who'><b>" + esc(r.who) + "</b><small><span>" + esc(r.label) + "</span>" + (r.csi_code ? " \u00b7 " + esc(r.csi_code) : "") + "</small></span>" +
      "<span class='dd-c dd-desc'>" + esc(r.description) + "</span>" +
      "<span class='dd-c dd-st'>" + tag(r.status) + "</span>" +
      "<span class='dd-c dd-amt " + (r.amount < 0 ? "neg" : "") + "'>" + money(r.amount) + "</span>" +
      "<span class='dd-c dd-cue'>" + cue + "<i aria-hidden='true'>\u203a</i></span></div>";
  }
  function listRows(rows) {
    let html = "", last = null;
    rows.forEach(r => {
      if (r.group && r.group !== last) { html += "<div class='dd-group'>" + esc(r.group) + "</div>"; last = r.group; }
      html += rowHtml(r);
    });
    return html;
  }
  function renderList(d) {
    const scope = d.csi_code ? d.csi_code + " " + (d.csi_title || "") : T("drill.wholeJob");
    setHead(d.title, scope + " \u00b7 " + d.job.job_number + " " + d.job.name);
    const count = d.value_kind === "count";
    const n = d.count === 1 ? T("drill.record1") : T("drill.records", { n: d.count });
    const ok = d.reconciled
      ? "<span class='dd-ok'>\u2713 " + esc(count ? T("drill.matchesCount") : T("drill.matches")) + "</span>"
      : "<span class='dd-bad'>" + esc(T("drill.mismatch", { value: count ? String(d.cell_value) : money(d.cell_value) })) + "</span>";
    let html = "<div class='dd-sum'><b>" + esc(n) + "</b>" + ok + "</div>";
    if (d.hours != null) html += "<div class='dd-fine'>" + esc(T("drill.hours", { h: d.hours })) + "</div>";
    (d.notes || []).forEach(t => { html += "<p class='dd-fine'>" + esc(t) + "</p>"; });
    html += "<div class='dd-head-row' aria-hidden='true'><span>" + esc(T("drill.colDate")) + "</span><span>" + esc(T("drill.colWho")) + "</span><span>" + esc(T("drill.colDesc")) +
      "</span><span>" + esc(T("drill.colStatus")) + "</span><span class='r'>" + esc(T("drill.colAmount")) + "</span><span></span></div>";
    html += d.rows.length ? "<div class='dd-list'>" + listRows(d.rows) + "</div>" : "<p class='dd-msg'>" + esc(T("drill.empty")) + "</p>";
    html += "<div class='dd-total'><span>" + esc(count ? T("drill.totalAmount") : T("drill.total")) + "</span><b class='" + (d.total < 0 ? "neg" : "") + "'>" + money(d.total) + "</b></div>";
    if (count) html += "<div class='dd-fine'>" + esc(T("drill.countNote", { n: d.count })) + "</div>";
    if (d.excluded && d.excluded.length) {
      html += "<details class='dd-excl'><summary>" + esc(T("drill.excluded")) + " \u00b7 " + d.excluded.length + " \u00b7 " + money(d.excluded_total) + "</summary>" +
        "<p class='dd-fine'>" + esc(T("drill.excludedNote")) + "</p><div class='dd-list'>" + listRows(d.excluded) + "</div></details>";
    }
    body(html);
  }

  /* ---------------- level 2: one record + its document ---------------- */
  async function openRecord(type, id, job, fresh) {
    if (fresh) { V.job = job || S.jobId; V.stack = []; V.seq++; revoke(); show(); }
    else { V.seq++; revoke(); }
    const view = { kind: "record", type: type, id: id };
    V.stack.push(view); chrome(); loading(); setHead(T("drill.loading"), "");
    const my = V.seq;
    try {
      const d = await api("/v1/jobs/" + V.job + "/drilldown/record?type=" + encodeURIComponent(type) + "&id=" + encodeURIComponent(id));
      if (my !== V.seq) return;
      view.data = d; render();
    } catch (e) { if (my === V.seq) { fail(e); failed(e); } }
  }
  function fval(f) {
    if (f.kind === "money") return money(f.value);
    if (f.kind === "date") return fmtDate(f.value);
    if (f.label === "Status") return st(String(f.value));
    return String(f.value);
  }
  function renderRecord(d) {
    setHead(d.title, d.csi_code ? T("drill.division", { c: d.csi_code }) : "");
    let html = "<h3 class='dd-h3'>" + esc(T("drill.details")) + "</h3><dl class='dd-dl'>" +
      d.fields.map(f => "<dt>" + esc(f.label) + "</dt><dd>" + esc(fval(f)) + "</dd>").join("") + "</dl>";
    html += "<h3 class='dd-h3'>" + esc(T("drill.document")) + "</h3>";
    if (d.attachments.length) {
      if (d.attachment_note) html += "<p class='dd-fine'>" + esc(d.attachment_note) + "</p>";
      html += d.attachments.map((a, i) => "<figure class='dd-att' data-att='" + i + "'><figcaption><b>" + esc(a.name || a.file_name || "") + "</b><small>" + esc(a.label || "") +
        (a.relation === "related" ? " \u00b7 " + esc(T("drill.relatedTag")) : "") + "</small></figcaption><div class='dd-view'><p class='dd-msg'>" + esc(T("drill.loading")) + "</p></div></figure>").join("");
    } else {
      html += "<div class='dd-nodoc'><b>" + esc(T("drill.noDoc")) + "</b><p>" + esc(d.no_attachment || T("drill.noDocDefault")) + "</p></div>";
    }
    if (d.related && d.related.length) {
      html += "<h3 class='dd-h3'>" + esc(T("drill.related")) + "</h3><div class='dd-list'>" + d.related.map(r => rowHtml({ type: r.type, id: r.id, label: r.label, date: r.date,
        who: r.who, description: r.description, amount: r.amount, status: r.status })).join("") + "</div>";
    }
    const b = body(html);
    $$(".dd-att", b).forEach(fig => loadAtt(d.attachments[+fig.dataset.att], fig.querySelector(".dd-view"), V.seq));
  }
  async function loadAtt(a, host, my) {
    try {
      const res = await api(a.url), blob = await res.blob();
      if (my !== V.seq) return;
      const url = URL.createObjectURL(blob); V.urls.push(url);
      const mime = (blob.type || a.mime || "").toLowerCase(), name = esc(a.file_name || a.name || "file");
      const open = "<a class='dd-btn' href='" + url + "' target='_blank' rel='noopener'>" + esc(T("drill.openFile")) + "</a>" +
        "<a class='dd-btn ghost' href='" + url + "' download='" + name + "'>" + esc(T("drill.download")) + "</a>";
      if (IMG.test(mime)) host.innerHTML = "<a href='" + url + "' target='_blank' rel='noopener'><img class='dd-img' src='" + url + "' alt='" + esc(a.name || "") + "'></a><div class='dd-btns'>" + open + "</div>";
      else if (mime === "application/pdf") host.innerHTML = "<iframe class='dd-pdf' src='" + url + "' title='" + esc(a.name || "PDF") + "'></iframe><div class='dd-btns'>" + open + "</div>";
      else host.innerHTML = "<div class='dd-btns'>" + open + "</div>";
    } catch (e) { if (my === V.seq) host.innerHTML = "<p class='dd-msg dd-err'>" + esc(T("drill.fileError", { msg: e.message || String(e) })) + "</p>"; }
  }

  /* ---------------- wiring (delegated, so re-rendered tables keep working) ---------------- */
  function inControl(ev, host) { const c = ev.target.closest("button, a, input, select, textarea, label"); return !!c && host.contains(c); }
  function activate(ev) {
    const row = ev.target.closest(".dd-row");
    if (row) { ev.preventDefault(); ev.stopPropagation(); openRecord(row.dataset.rtype, row.dataset.rid, null, false); return true; }
    const cell = ev.target.closest("[data-dd]");
    if (cell && !inControl(ev, cell)) { ev.preventDefault(); ev.stopPropagation(); openCell(cell.dataset.dd, cell.dataset.ddCode, cell.dataset.ddJob); return true; }
    const rec = ev.target.closest("[data-dd-rec]");
    if (rec && !inControl(ev, rec)) { ev.preventDefault(); ev.stopPropagation(); openRecord(rec.dataset.ddRec, rec.dataset.ddId, rec.dataset.ddJob, true); return true; }
    return false;
  }
  document.addEventListener("click", ev => { activate(ev); }, true);
  document.addEventListener("keydown", ev => {
    const bd = document.getElementById("ddBackdrop");
    if (ev.key === "Escape" && bd && !bd.hidden) { ev.preventDefault(); V.stack.length > 1 ? back() : close(); return; }
    if ((ev.key === "Enter" || ev.key === " ") && ev.target.matches && ev.target.matches(".dd-row, [data-dd], [data-dd-rec]")) activate(ev);
  }, true);
  window.addEventListener("co:lang", () => { const bd = document.getElementById("ddBackdrop"); if (bd && !bd.hidden && V.stack.length) render(); });
  window.Drill = { openCell: openCell, openRecord: (t, i, j) => openRecord(t, i, j, true), close: close };
})();
