/* Contractor Ops v8.16.0 (Phase 32): Reports tab - Sage 100 Contractor-style numbered report menu.
   1 General Ledger (trial balance, balance sheet, income statement, GL detail), 2 Receivables (AR aging), 3 Payables
   (AP aging, vendor payment history, 1099 summary), 4 Job Cost (by job, by CSI division / cost type, WIP schedule) and
   5 Payroll (payroll register + links). The numbers are this app's labels, not checked against Sage's report numbers.
   Every report: date / period filters, print-friendly layout, PDF + CSV (Print right) and drilldown to the GL lines.
   Uses globals from app.js ($, $$, esc, api, can, toast, fail, showTab). Spanish comes from i18n_dict.js. */
"use strict";
(function () {
  const L = s => s;                                  // marks UI text (the Spanish dictionary test reads these)
  const R = { menu: null, key: null, params: {}, doc: null, stack: [] };
  const FL = { as_of: L("As of"), compare_as_of: L("Compare with"), start: L("From"), end: L("To"), compare: L("Compare"),
    include_zero: L("Show zero balances"), account: L("Account"), job_id: L("Job"), csi_code: L("CSI division"), cost_type: L("Cost type"),
    source: L("Source"), vendor: L("Vendor name contains"), include_void: L("Include void checks"), year: L("Tax year"), status: L("Jobs") };
  const CMP = [["prior_year", L("Prior year")], ["prior_period", L("Prior period")], ["none", L("No comparison")]];
  const STAT = [["active", L("Active")], ["completed", L("Completed")], ["all", L("All")]];
  const NUM = { money: 1, pct: 1, num: 1 };

  function fmt(v, kind) {
    if (v === null || v === undefined || v === "") return "";
    if (kind === "money") {
      const n = Number(v), s = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      return n < 0 ? "(" + s + ")" : s;
    }
    if (kind === "pct") return Number(v).toFixed(1) + "%";
    if (kind === "num") return Number(v).toLocaleString("en-US", { maximumFractionDigits: 2 });
    return String(v);
  }
  const span = t => "<span>" + esc(t) + "</span>";

  /* ---------------- menu ---------------- */
  async function loadMenu(force) {
    if (!R.menu || force) R.menu = await api("/v1/reports");
    const m = R.menu;
    let html = "<h2>" + esc(L("Reports")) + "</h2>";
    for (const g of m.groups) {
      html += "<div class='rp-grp'><h3><b class='rp-gnum'>" + esc(g.number) + "</b> " + span(g.title) + "</h3><ul>";
      for (const it of g.items) {
        const attr = it.kind === "link" ? "data-rp-link='" + esc(it.sub) + "'" : "data-rp-key='" + esc(it.key) + "'";
        html += "<li><button type='button' class='rp-item" + (it.key === R.key ? " active" : "") + "' " + attr + ">" +
          "<b class='rp-num'>" + esc(it.number) + "</b> " + span(it.title) + (it.kind === "link" ? " <small class='rp-ext'>&#8599;</small>" : "") + "</button></li>";
      }
      html += "</ul></div>";
    }
    if (!m.groups.length) html += "<p class='fine'>" + span(L("Your security group has no report windows.")) + "</p>";
    html += "<p class='fine rp-numnote'>" + span(L("Report numbers are this app's labels, grouped like Sage 100 Contractor's menus - labels only, not Sage's own report numbers.")) + "</p>";
    if (!m.can_print) html += "<p class='fine'>" + span(L("Print, PDF and CSV need the Print right (Setup > Security Groups).")) + "</p>";
    $("#rpMenu").innerHTML = html;
  }

  /* ---------------- filters ---------------- */
  function input(name, type, value, extra) {
    return "<label>" + span(FL[name] || name) + "<input type='" + type + "' name='" + name + "' value='" + esc(value == null ? "" : String(value)) + "'" + (extra || "") + "></label>";
  }
  function select(name, opts, value, blank) {
    return "<label>" + span(FL[name] || name) + "<select name='" + name + "'>" + (blank ? "<option value=''>" + esc(blank) + "</option>" : "") +
      opts.map(([v, t]) => "<option value='" + esc(String(v)) + "'" + (String(v) === String(value == null ? "" : value) ? " selected" : "") + ">" + esc(t) + "</option>").join("") + "</select></label>";
  }
  function filters(d) {
    const p = d.params || {}, o = d.options || {};
    let h = "";
    for (const f of d.filters) {
      if (["as_of", "start", "end"].includes(f)) h += input(f, "date", p[f]);
      else if (f === "compare_as_of") h += input(f, "date", p[f] === "none" ? "" : p[f]);
      else if (f === "compare") h += select(f, CMP, p[f] || "prior_year");
      else if (f === "status") h += select(f, STAT, p[f] || "active");
      else if (f === "include_zero" || f === "include_void") h += "<label class='rp-chk'><input type='checkbox' name='" + f + "'" + (p[f] ? " checked" : "") + "> " + span(FL[f]) + "</label>";
      else if (f === "year") h += input(f, "number", p[f], " min='2000' max='2100' step='1'");
      else if (f === "vendor") h += input(f, "search", p[f]);
      else if (f === "csi_code") h += input(f, "text", p[f], " maxlength='2' inputmode='numeric' placeholder='03'");
      else if (f === "job_id") h += select(f, (o.jobs || []).map(j => [j.id, j.label]), p[f], d.key === "job-cost-division" ? null : L("All jobs"));
      else if (f === "account") { if ((o.accounts || []).length) h += select(f, o.accounts.map(a => [a.number, a.label]), p[f], L("All accounts")); }
      else if (f === "cost_type") h += select(f, (o.cost_types || []).map(c => [c.key, c.key + " " + c.label]), p[f], L("All cost types"));
      else if (f === "source") h += select(f, (o.sources || []).map(s => [s.key, s.key + " " + s.label]), p[f], L("All sources"));
    }
    $("#rpFilters").innerHTML = h;
  }
  function readFilters() {
    const out = { ...R.params };
    $$("#rpFilters [name]").forEach(el => {
      if (el.type === "checkbox") { if (el.checked) out[el.name] = "true"; else delete out[el.name]; }
      else if (el.value === "") { if (el.name === "compare_as_of") out[el.name] = "none"; else delete out[el.name]; }
      else out[el.name] = el.value;
    });
    return out;
  }
  const qs = p => { const u = new URLSearchParams(); Object.entries(p || {}).forEach(([k, v]) => { if (v !== null && v !== undefined && v !== "") u.set(k, String(v)); }); return u.toString(); };

  /* ---------------- report ---------------- */
  async function open(key, params, push) {
    if (push && R.key) R.stack.push({ key: R.key, params: R.params });
    R.key = key; R.params = params || {};
    $("#rpWrap").classList.add("rp-open");
    $("#rpEmpty").hidden = true; $("#rpReport").hidden = false;
    $("#rpTable").innerHTML = "<tr><td>" + esc(L("Loading...")) + "</td></tr>";
    $$("#rpMenu .rp-item").forEach(b => b.classList.toggle("active", b.dataset.rpKey === key));
    try {
      const d = await api("/v1/reports/" + key + "?" + qs(R.params));
      R.doc = d; R.params = { ...R.params, ...Object.fromEntries(Object.entries(d.params || {}).filter(([, v]) => v !== null && v !== "" && v !== false)) };
      draw(d);
    } catch (e) { $("#rpTable").innerHTML = "<tr><td>" + esc(e.message) + "</td></tr>"; fail(e); }
  }
  function draw(d) {
    $("#rpCompany").textContent = d.company || "";
    $("#rpNum").textContent = d.number; $("#rpTitle").textContent = d.title;
    $("#rpSub").textContent = d.subtitle;
    $("#rpDesc").textContent = d.description;
    $("#rpBack").hidden = !R.stack.length && !window.matchMedia("(max-width:759px)").matches;
    $("#rpBack").textContent = R.stack.length ? L("Back") : L("Reports menu");
    ["#rpPrint", "#rpPdf", "#rpCsv"].forEach(q => ($(q).hidden = !d.can_print));
    $("#rpNoPrint").hidden = !!d.can_print;
    filters(d);
    $("#rpKpis").innerHTML = (d.summary || []).map(s => "<div class='acct-kpi'><small>" + span(s.label) + "</small><b>" + (s.kind === "text" ? span(s.value) : esc(fmt(s.value, s.kind))) + "</b></div>").join("");
    const cols = d.columns;
    let h = "<thead><tr>" + cols.map(c => "<th class='" + (NUM[c.kind] ? "num" : "") + "'>" + span(c.label) + "</th>").join("") + "</tr></thead><tbody>";
    d.rows.forEach((r, i) => {
      if (r.t === "group" || r.t === "group2") { h += "<tr class='rp-" + r.t + "'><td colspan='" + cols.length + "'>" + span(r.label || "") + "</td></tr>"; return; }
      const dr = !!r.drill;
      h += "<tr class='rp-" + r.t + (dr ? " rp-drill" : "") + "' data-ri='" + i + "'" + (dr ? " tabindex='0' role='button' title='" + esc(L("Show the detail behind this line")) + "'" : "") + ">";
      cols.forEach((c, ci) => {
        const v = fmt(r.c[c.key], c.kind), cd = r.cdrill && r.cdrill[c.key];
        const lbl = NUM[c.kind] && v ? "<span class='rp-lbl'>" + esc(c.label) + "</span>" : "";
        const inner = lbl + (cd && v ? "<button type='button' class='rp-link' data-cd='" + esc(c.key) + "'>" + esc(v) + "</button>" : (c.kind === "text" && v ? span(v) : esc(v)));
        h += "<td class='" + (NUM[c.kind] ? "num" : "") + (ci === 1 && r.t === "detail" ? " rp-ind" : "") + "' data-label='" + esc(c.label) + "'>" + inner + "</td>";
      });
      h += "</tr>";
    });
    if (!d.rows.length) h += "<tr><td colspan='" + cols.length + "'>" + esc(L("Nothing to report for these dates.")) + "</td></tr>";
    $("#rpTable").innerHTML = h + "</tbody>";
    $("#rpNotes").innerHTML = (d.notes || []).map(n => "<li>" + span(n) + "</li>").join("");
    $("#rpPrinted").textContent = new Date().toLocaleString("en-US", { timeZone: "America/Chicago", dateStyle: "medium", timeStyle: "short" }) + " CT";
  }
  function drill(dd) {
    if (!dd) return;
    if (dd.kind === "report") return open(dd.key, dd.params || {}, true);
    if (dd.kind === "entry") {
      if (window.GL && can("gl.view")) window.GL.openEntry(dd.id); else toast(L("Opening a journal entry needs the General Ledger window."), true);
    }
  }
  function onClick(ev) {
    const t = ev.target;
    const it = t.closest("[data-rp-key]");
    if (it) { R.stack = []; return open(it.dataset.rpKey, {}, false); }
    const ln = t.closest("[data-rp-link]");
    if (ln) {
      showTab("accounting");
      setTimeout(() => { const b = $("[data-acct-sub='" + ln.dataset.rpLink + "']"); if (b) b.click(); }, 0);
      return;
    }
    const cd = t.closest("[data-cd]");
    if (cd) { const r = R.doc.rows[+cd.closest("tr").dataset.ri]; ev.stopPropagation(); return drill(r.cdrill[cd.dataset.cd]); }
    const tr = t.closest("tr.rp-drill");
    if (tr) return drill(R.doc.rows[+tr.dataset.ri].drill);
  }
  async function openPdf(path) {
    const w = window.open("", "_blank");
    try {
      const res = await api(path);
      const url = URL.createObjectURL(await res.blob());
      if (w) w.location = url; else window.location = url;
    } catch (err) { if (w) w.close(); fail(err); }
  }
  async function downloadCsv(path, name) {
    try {
      const res = await api(path), blob = await res.blob();
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; document.body.appendChild(a); a.click(); a.remove();
    } catch (err) { fail(err); }
  }
  function back() {
    const prev = R.stack.pop();
    if (prev) return open(prev.key, prev.params, false);
    $("#rpWrap").classList.remove("rp-open");
  }

  function init() {
    if (!$("#tab-reports")) return;
    window.addEventListener("co:tab", ev => { if (ev.detail === "reports") setTimeout(() => loadMenu().catch(fail), 0); });
    window.addEventListener("co:signed-in", () => { R.menu = null; R.key = null; R.stack = []; R.doc = null;
      $("#rpReport").hidden = true; $("#rpEmpty").hidden = false; $("#rpWrap").classList.remove("rp-open"); });
    $("#tab-reports").addEventListener("click", onClick);
    $("#rpTable").addEventListener("keydown", ev => { if ((ev.key === "Enter" || ev.key === " ") && ev.target.matches("tr.rp-drill")) { ev.preventDefault(); onClick(ev); } });
    $("#rpFilters").addEventListener("change", () => open(R.key, readFilters(), false));
    $("#rpFilters").addEventListener("submit", ev => { ev.preventDefault(); open(R.key, readFilters(), false); });
    $("#rpBack").addEventListener("click", back);
    $("#rpPrint").addEventListener("click", () => window.print());
    $("#rpPdf").addEventListener("click", () => openPdf("/v1/reports/" + R.key + "/pdf?" + qs(R.params)));
    $("#rpCsv").addEventListener("click", () => downloadCsv("/v1/reports/" + R.key + "/csv?" + qs(R.params), "report-" + R.key + ".csv"));
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
  window.Reports = { open: (k, p) => { showTab("reports"); return loadMenu().then(() => open(k, p || {}, false)); } };
})();
