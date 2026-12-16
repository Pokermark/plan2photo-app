/* Contractor Ops v8.12.0: phone bottom tab bar.
   On phones (under 760px) the bar shows at most 4 of the most-used tabs the person may open (each with its icon and a short
   label) plus a "More" button. More opens a sheet listing every other tab the person can use. The active tab stays highlighted,
   also when it lives in More (the More button is highlighted). Desktop / tablet (760px and up) are untouched: the tabs wrap there.
   Which tabs a person has is still decided by app.js (permissions / security groups); this file only arranges the ones they have. */
"use strict";
(function () {
  var PRIORITY = ["myjobs", "dashboard", "timesheets", "receipts", "photos", "fieldops", "chat", "accounting", "reports", "closeout", "cos", "plans", "estimating", "bids", "tools", "setup"];
  var SHORT = { myjobs: ["Jobs", "Obras"], dashboard: ["Costing", "Costos"], receipts: ["Receipts", "Recibos"], timesheets: ["Hours", "Horas"],
    photos: ["Photos", "Fotos"], fieldops: ["Schedule", "Agenda"], closeout: ["Punch", "Lista"], plans: ["Plans", "Planos"], rendering: ["Renders", "Render"], takeoff: ["Takeoff", "Medición"],
    estimating: ["Estimates", "Estimados"], bids: ["Bids", "Ofertas"], cos: ["COs/Subs", "Cambios"], accounting: ["Accounts", "Cuentas"], chat: ["Chat", "Chat"],
    tools: ["Exports", "Exportar"], setup: ["Setup", "Config."], reports: ["Reports", "Reportes"] };
  var MAX_BAR = 4;                                   /* tabs on the bar when More is needed (the 5th slot is More) */
  var mq = window.matchMedia ? window.matchMedia("(max-width:759px)") : { matches: false };
  var nav, more, sheet, lastFocus = null, raf = 0;
  var lang = function () { return window.i18n && window.i18n.lang ? window.i18n.lang() : "en"; };
  var tr = function (s) { return window.i18n && window.i18n.tr ? window.i18n.tr(s) : s; };
  function ownText(b) { var s = ""; b.childNodes.forEach(function (n) { if (n.nodeType === 3) s += n.nodeValue; }); return s.replace(/\s+/g, " ").trim(); }
  function icon(b) { var sp = b.querySelector("span"); return sp ? sp.innerHTML : ""; }
  function rank(b) { var i = PRIORITY.indexOf(b.dataset.tab); return i < 0 ? 99 : i; }

  function ensureMore() {
    if (more) return more;
    more = document.createElement("button");
    more.type = "button"; more.id = "moreTab"; more.className = "moretab"; more.hidden = true;
    more.setAttribute("aria-haspopup", "dialog"); more.setAttribute("aria-controls", "moreSheet"); more.setAttribute("aria-expanded", "false");
    more.innerHTML = '<span aria-hidden="true">&#8943;</span><i class="sh"></i><b class="pill" aria-hidden="true"></b>';
    nav.appendChild(more);
    more.addEventListener("click", openSheet);
    return more;
  }
  function ensureSheet() {
    if (sheet) return sheet;
    sheet = document.createElement("div");
    sheet.id = "moreSheet"; sheet.className = "moresheet"; sheet.hidden = true;
    sheet.innerHTML = '<div class="more-ov" data-more-close></div><div class="more-panel" role="dialog" aria-modal="true" aria-labelledby="moreTitle">' +
      '<div class="more-head"><h2 id="moreTitle">More</h2><button type="button" class="more-x" data-more-close aria-label="Close">&#10005;</button></div>' +
      '<div class="more-grid" id="moreGrid"></div></div>';
    document.body.appendChild(sheet);
    sheet.addEventListener("click", function (e) {
      if (e.target.closest("[data-more-close]")) return closeSheet();
      var it = e.target.closest("[data-more-tab]");
      if (!it) return;
      var b = nav.querySelector('button[data-tab="' + it.dataset.moreTab + '"]');
      closeSheet(true);
      if (b) b.click();
    });
    return sheet;
  }
  function renderSheet() {
    var items = [].slice.call(nav.querySelectorAll("button[data-tab].in-more")).filter(function (b) { return !b.hidden; });
    items.sort(function (a, b) { return rank(a) - rank(b); });
    document.getElementById("moreGrid").innerHTML = items.map(function (b) {
      var pill = b.querySelector(".pill"), n = pill ? pill.textContent.trim() : "";
      return '<button type="button" class="more-item' + (b.classList.contains("active") ? " active" : "") + '" data-more-tab="' + b.dataset.tab + '"' +
        (b.classList.contains("active") ? ' aria-current="page"' : "") + '><span class="mi" aria-hidden="true">' + icon(b) + '</span><span class="ml">' +
        ownText(b).replace(/[&<>]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]; }) + '</span>' + (n ? '<b class="pill">' + n + "</b>" : "") + "</button>";
    }).join("");
  }
  function openSheet() {
    ensureSheet(); renderSheet();
    lastFocus = document.activeElement; sheet.hidden = false; document.body.classList.add("more-open");
    more.setAttribute("aria-expanded", "true");
    var a = sheet.querySelector(".more-item.active") || sheet.querySelector(".more-item") || sheet.querySelector(".more-x");
    if (a) a.focus();
  }
  function closeSheet(noFocus) {
    if (!sheet || sheet.hidden) return;
    sheet.hidden = true; document.body.classList.remove("more-open");
    if (more) more.setAttribute("aria-expanded", "false");
    if (!noFocus && lastFocus && lastFocus.focus) lastFocus.focus();
  }
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeSheet(); });

  function setActiveMore() {
    if (!more) return;
    var act = nav.querySelector("button[data-tab].active");
    more.classList.toggle("active", !!(act && act.classList.contains("in-more")));
    var dot = [].some.call(nav.querySelectorAll("button[data-tab].in-more:not([hidden]) .pill"), function (p) { return p.textContent.trim() !== ""; });
    var pill = more.querySelector(".pill"), want = dot ? "\u2022" : ""; if (pill.textContent !== want) pill.textContent = want;
  }
  function layout() {
    raf = 0;
    nav = nav || document.getElementById("tabs"); if (!nav) return;
    ensureMore();
    var L = lang() === "es" ? 1 : 0;
    var btns = [].slice.call(nav.querySelectorAll("button[data-tab]"));
    btns.forEach(function (b) {                       /* the short label for the phone bar; the full label stays for desktop / tablet and More */
      var sh = b.querySelector(":scope > i.sh");
      if (!sh) { sh = document.createElement("i"); sh.className = "sh"; sh.setAttribute("aria-hidden", "true"); b.insertBefore(sh, b.querySelector(".pill")); }
      var t = (SHORT[b.dataset.tab] || [ownText(b), ownText(b)])[L];
      if (sh.textContent !== t) sh.textContent = t;
      var full = ownText(b); if (full && b.getAttribute("aria-label") !== full) b.setAttribute("aria-label", full);
    });
    var mt = more.querySelector("i.sh"), mtxt = L ? "M\u00e1s" : "More"; if (mt.textContent !== mtxt) mt.textContent = mtxt;
    more.setAttribute("aria-label", mtxt);
    var vis = btns.filter(function (b) { return !b.hidden; });
    var useMore = mq.matches && vis.length > MAX_BAR + 1;
    var keep = useMore ? vis.slice().sort(function (a, b) { return rank(a) - rank(b); }).slice(0, MAX_BAR) : vis;
    btns.forEach(function (b) { b.classList.toggle("in-more", useMore && !b.hidden && keep.indexOf(b) < 0); });
    more.hidden = !useMore;
    nav.style.setProperty("grid-template-columns", "repeat(" + Math.max(1, keep.length + (useMore ? 1 : 0)) + ",minmax(0,1fr))", "important");
    nav.classList.toggle("has-more", useMore);
    if (!useMore) closeSheet(true);
    setActiveMore();
    if (sheet && !sheet.hidden) renderSheet();
  }
  function soon() { if (!raf) raf = requestAnimationFrame(layout); }
  function init() {
    nav = document.getElementById("tabs"); if (!nav) return;
    layout();
    window.addEventListener("resize", soon);
    if (mq.addEventListener) mq.addEventListener("change", soon);
    ["co:signed-in", "co:lang", "orientationchange"].forEach(function (ev) { window.addEventListener(ev, soon); });
    window.addEventListener("co:tab", function () { setActiveMore(); });
    new MutationObserver(function (recs) {
      var relayout = false, dot = false;
      recs.forEach(function (r) {
        if (r.type === "attributes" && r.target.matches && r.target.matches("button[data-tab]")) relayout = true;
        else if (r.target.nodeType) { var el = (r.target.nodeType === 1 ? r.target : r.target.parentElement) || nav; if (el.closest(".pill") && !el.closest("#moreTab")) dot = true; }
      });
      if (relayout) soon(); else if (dot) setActiveMore();
    }).observe(nav, { attributes: true, attributeFilter: ["hidden"], subtree: true, childList: true, characterData: true });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
