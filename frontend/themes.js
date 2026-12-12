/* Phase 14 (v7.6.0): colour themes. Applies data-theme on <html>, persists in localStorage ("co.theme"),
   top-bar palette menu + Settings dropdown (any logged-in user). Default: calhoun. */
(function () {
  "use strict";
  var KEY = "co.theme", DEFAULT = "calhoun";
  var THEMES = [
    { id: "calhoun", name: "Calhoun & Co", sw: ["#002366", "#F6F2EA", "#A6977F"] },
    { id: "gulf-coast", name: "Gulf Coast", sw: ["#0B3C49", "#F5F1E8", "#FF8F7A"] },
    { id: "high-vis", name: "Jobsite High-Vis", sw: ["#23282F", "#ECEDEF", "#F5B301"] },
    { id: "blueprint", name: "Blueprint", sw: ["#0F3A78", "#EEF3FA", "#9CC9FF"] },
    { id: "forest", name: "Forest", sw: ["#17382A", "#F3ECDB", "#B07A2E"] },
    { id: "dark", name: "Dark Mode", sw: ["#0A0D12", "#171C24", "#D4AF37"] }
  ];
  function valid(id) { return THEMES.some(function (t) { return t.id === id; }); }
  function stored() { try { var v = localStorage.getItem(KEY); return valid(v) ? v : DEFAULT; } catch (_) { return DEFAULT; } }
  function current() { var a = document.documentElement.getAttribute("data-theme"); return valid(a) ? a : DEFAULT; }
  function paint() {
    var cur = current();
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) { var bg = getComputedStyle(document.documentElement).getPropertyValue("--hdr-bg").trim(); if (bg) meta.setAttribute("content", bg); }
    var sel = document.getElementById("setTheme"); if (sel) sel.value = cur;
    var menu = document.getElementById("themeMenu");
    if (menu) Array.prototype.forEach.call(menu.querySelectorAll("button[data-theme-id]"), function (b) {
      var on = b.getAttribute("data-theme-id") === cur; b.setAttribute("aria-checked", on ? "true" : "false"); b.classList.toggle("on", on);
    });
  }
  function apply(id) { document.documentElement.setAttribute("data-theme", valid(id) ? id : DEFAULT); paint(); }
  function set(id) {
    if (!valid(id)) id = DEFAULT;
    try { localStorage.setItem(KEY, id); } catch (_) {}
    apply(id);
  }
  window.coTheme = { THEMES: THEMES, get: current, set: set, apply: apply };
  apply(stored());

  function build() {
    var menu = document.getElementById("themeMenu"), btn = document.getElementById("themeBtn"), sel = document.getElementById("setTheme");
    if (sel) {
      sel.innerHTML = THEMES.map(function (t) { return '<option value="' + t.id + '">' + t.name + "</option>"; }).join("");
      sel.value = current(); sel.addEventListener("change", function () { set(sel.value); });
    }
    if (menu && btn) {
      menu.innerHTML = THEMES.map(function (t) {
        return '<button type="button" role="menuitemradio" aria-checked="false" data-theme-id="' + t.id + '"><span class="thsw">' +
          t.sw.map(function (c) { return '<i style="background:' + c + '"></i>'; }).join("") + "</span><span>" + t.name + '</span><b aria-hidden="true">&#10003;</b></button>';
      }).join("");
      function close() { menu.hidden = true; btn.setAttribute("aria-expanded", "false"); }
      btn.addEventListener("click", function (e) { e.stopPropagation(); var open = menu.hidden; menu.hidden = !open; btn.setAttribute("aria-expanded", open ? "true" : "false"); });
      menu.addEventListener("click", function (e) {
        var b = e.target.closest("button[data-theme-id]"); if (!b) return; set(b.getAttribute("data-theme-id")); close();
      });
      document.addEventListener("click", function (e) { if (!menu.hidden && !menu.contains(e.target) && e.target !== btn) close(); });
      document.addEventListener("keydown", function (e) { if (e.key === "Escape") close(); });
    }
    paint();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", build); else build();
  window.addEventListener("storage", function (e) { if (e.key === KEY) apply(stored()); });
})();
