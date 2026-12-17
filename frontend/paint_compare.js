/* Contractor Ops / Plan2Photo v8.68.0: Compare paint colors (Rendering tab).
   Pick 2 or 3 paint colors (SW 7029, BM HC-172, Behr ... or #RRGGBB) for the walls and optional trim. The app makes the SAME
   view as drafts in each color at morning, noon and sunset, then shows a labeled grid: rows are the colors, columns the
   times of day. Drafts only (never finals). A comparison bigger than a tester's draft limit gets smaller choices, never a
   hard stop. No company names or logos here - the same screen serves testers and staff. */
"use strict";
(function () {
  const root = document.getElementById("tab-rendering");
  if (!root || typeof api !== "function") return;
  const NOTE = "Screen colors are close but not exact. Always check a real paint chip before you buy.";
  const SUPPORTED = { exterior_gulf_coast: 1, exterior_commercial: 1 };
  const DIRS = [["", "Not sure"], ["N", "North"], ["NE", "Northeast"], ["E", "East"], ["SE", "Southeast"], ["S", "South"], ["SW", "Southwest"], ["W", "West"], ["NW", "Northwest"]];
  const h = (s) => (typeof esc === "function" ? esc(s) : String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])));
  const C = { group: null, timer: null, plan: null };
  const anchor = document.getElementById("rnNeed") || document.getElementById("rnDraft");
  if (!anchor) return;
  const box = document.createElement("details");
  box.className = "pcmp"; box.id = "pcmp";
  const colorRow = (i) => '<div class="pcmprow" data-row="' + i + '"><b class="pcmpnum">' + (i + 1) + '</b>' +
    '<label class="rnfield"><span>Walls' + (i < 2 ? "" : " (optional)") + '</span><input class="pcmpin" data-k="wall" list="pcmpList" autocomplete="off" placeholder="' + (i === 0 ? "SW 7029 Agreeable Gray" : i === 1 ? "BM HC-172 Revere Pewter" : "Behr, SW, BM or #RRGGBB") + '"></label>' +
    '<label class="rnfield"><span>Trim (optional)</span><input class="pcmpin" data-k="trim" list="pcmpList" autocomplete="off" placeholder="SW 7006 Extra White"></label>' +
    '<span class="pcmpchip" data-chip="wall"></span><span class="pcmpchip" data-chip="trim"></span></div>';
  box.innerHTML = '<summary><span class="pcmptitle">&#127912; Compare paint colors</span> <span class="fine">See 2 or 3 colors in morning, noon and sunset light</span></summary>' +
    '<div class="pcmpbody"><p class="fine pcmpintro">Sunlight changes how paint looks. Pick your colors and we\'ll draft this same view in each one at three times of day, side by side.</p>' +
    '<p class="pcmpwarn" id="pcmpScene" hidden></p>' +
    '<datalist id="pcmpList"></datalist>' + [0, 1, 2].map(colorRow).join("") +
    '<div class="pcmpopts"><label class="rnfield"><span>Which way does the front of the house face?</span><select id="pcmpFront">' + DIRS.map(d => '<option value="' + d[0] + '">' + d[1] + "</option>").join("") + "</select></label>" +
    '<fieldset class="pcmptimes"><legend>Times of day</legend>' + [["morning", "Morning"], ["noon", "Noon"], ["sunset", "Sunset"]].map(t => '<label><input type="checkbox" value="' + t[0] + '" checked> ' + t[1] + "</label>").join("") + "</fieldset></div>" +
    '<div class="rnacts"><button type="button" class="primary" id="pcmpGo">Compare colors</button><span class="fine" id="pcmpCount" role="status"></span></div>' +
    '<div id="pcmpMsg" class="pcmpmsg" role="status" hidden></div>' +
    '<p class="fine pntnote">' + h(NOTE) + "</p>" +
    '<div id="pcmpOut"></div></div>';
  anchor.parentNode.insertBefore(box, anchor.nextSibling);
  const $q = (s) => box.querySelector(s);
  const jobId = () => (document.getElementById("rnJob") || {}).value || "";
  const sceneKey = () => (document.getElementById("rnScene") || {}).value || "";
  const frontKey = () => "co.pcmpfront." + jobId();

  function colors() {
    return [...box.querySelectorAll(".pcmprow")].map(r => ({ wall: r.querySelector('[data-k="wall"]').value.trim(), trim: r.querySelector('[data-k="trim"]').value.trim() })).filter(c => c.wall);
  }
  function times() { return [...box.querySelectorAll(".pcmptimes input:checked")].map(x => x.value); }
  function baseOptions() {
    const out = {};
    document.querySelectorAll("#rnFields [data-f]").forEach(el => { if (el.value !== "") out[el.dataset.f] = el.value; });
    return out;
  }
  function count() {
    const n = colors().length * times().length;
    $q("#pcmpCount").textContent = n ? "Makes " + n + " draft" + (n > 1 ? "s" : "") + " (drafts only, no finals)" : "Type at least 2 colors";
    $q("#pcmpGo").textContent = n ? "Compare colors (" + n + " drafts)" : "Compare colors";
  }
  function sceneCheck() {
    const ok = !!SUPPORTED[sceneKey()], w = $q("#pcmpScene");
    w.hidden = ok; w.textContent = ok ? "" : "Compare colors works on house and storefront outside views for now. Pick an outside view above to use it.";
    $q("#pcmpGo").disabled = !ok;
  }
  function msg(text, kind) { const m = $q("#pcmpMsg"); m.hidden = !text; m.className = "pcmpmsg" + (kind ? " " + kind : ""); m.innerHTML = text || ""; }

  box.addEventListener("input", ev => {
    const inp = ev.target.closest(".pcmpin"); count();
    if (!inp) return;
    const q = inp.value.trim(), chip = inp.closest(".pcmprow").querySelector('[data-chip="' + inp.dataset.k + '"]');
    clearTimeout(inp._t);
    if (!q) { chip.innerHTML = ""; return; }
    inp._t = setTimeout(async () => {
      try {
        const r = await api("/v1/paint-colors?q=" + encodeURIComponent(q) + "&limit=8");
        $q("#pcmpList").innerHTML = (r.results || []).map(c => '<option value="' + h(c.label) + '">').join("");
        const mt = r.match;
        if (/^#[0-9a-f]{6}$/i.test(q)) chip.innerHTML = '<i class="swchip" style="background:' + h(q) + '"></i>' + h(q.toUpperCase());
        else if (mt && mt.status === "found") chip.innerHTML = '<i class="swchip" style="background:' + h(mt.hex) + '"></i>' + h(mt.label);
        else if (mt && mt.status === "not_found") chip.innerHTML = '<span class="pcmpbad">' + h(mt.message) + "</span>";
        else chip.innerHTML = "";
      } catch (_) { chip.innerHTML = ""; }
    }, 200);
  });
  box.addEventListener("change", ev => {
    if (ev.target.id === "pcmpFront") { try { localStorage.setItem(frontKey(), ev.target.value); } catch (_) {} }
    count();
  });
  document.addEventListener("change", ev => {
    if (ev.target && (ev.target.id === "rnScene" || ev.target.id === "rnJob")) {
      sceneCheck();
      try { $q("#pcmpFront").value = localStorage.getItem(frontKey()) || ""; } catch (_) {}
    }
  });
  box.addEventListener("toggle", () => { if (box.open) { sceneCheck(); count(); try { $q("#pcmpFront").value = localStorage.getItem(frontKey()) || $q("#pcmpFront").value; } catch (_) {} } });

  function body(extra) {
    return Object.assign({ job_id: jobId(), scene_type: sceneKey(), colors: colors(), times: times(), front_faces: $q("#pcmpFront").value, options: baseOptions() }, extra || {});
  }
  async function go(override) {
    const b = body(override);
    if (!b.job_id) { msg("Pick or create a project first.", "warn"); return; }
    if (b.colors.length < 1) { msg("Type at least one paint color, like SW 7029 Agreeable Gray. Two or three makes the best comparison.", "warn"); return; }
    const btn = $q("#pcmpGo"); btn.disabled = true;
    try {
      const r = await api("/v1/paint-compare", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) });
      if (!r.ok && !r.queued) { offer(r, b); return; }
      msg(h(r.message), r.ok ? "good" : "warn");
      C.group = r.group; poll();
    } catch (e) { msg(h(e.message || "Couldn't start the comparison right now."), "warn"); }
    finally { btn.disabled = !SUPPORTED[sceneKey()]; }
  }
  function offer(r, b) {
    let x = h(r.message);
    if ((r.suggestions || []).length) x += '<div class="pcmpsugg">' + r.suggestions.map((s, i) => '<button type="button" data-s="' + i + '">' + h(s.label) + " (" + s.drafts + " drafts)</button>").join("") + "</div>";
    msg(x, "warn");
    C.plan = { r, b };
  }
  box.addEventListener("click", ev => {
    if (ev.target.id === "pcmpGo") { go(); return; }
    const s = ev.target.closest("[data-s]");
    if (s && C.plan) { const sg = C.plan.r.suggestions[+s.dataset.s]; go({ colors: C.plan.b.colors.slice(0, sg.colors), times: sg.times }); }
  });

  function cell(c) {
    if (!c) return '<div class="pcmpcell pcmpph">Not made</div>';
    const pic = c.status === "succeeded" ? '<a href="' + h(c.image_url) + '" target="_blank" rel="noopener"><img src="' + h(c.image_url) + '" alt="' + h(c.label) + '" loading="lazy"></a>'
      : '<div class="pcmpph">' + ({ queued: "Waiting in line", running: "Rendering now", failed: "Didn't render" }[c.status] || h(c.status)) + "</div>";
    return '<figure class="pcmpcell">' + pic + "<figcaption>" + h(c.label) + "</figcaption></figure>";
  }
  function showGrid(g) {
    const cols = g.times.length;
    let x = '<div class="pcmpgrid" style="--pcmp-cols:' + cols + '"><div class="pcmpcorner"></div>' +
      g.time_labels.map((t, j) => '<div class="pcmphead"><b>' + h(t) + '</b><small>' + h(g.sun[j] || "") + "</small></div>").join("");
    g.rows.forEach(r => { x += '<div class="pcmprowlab">' + h(r.color) + "</div>" + r.cells.map(cell).join(""); });
    x += "</div>";
    x += '<div class="rnacts">' + (g.finished ? '<a class="btnlink" href="' + h(g.grid_url) + '?download=1">Download the grid</a>' : '<span class="fine">' + g.done + " of " + g.total + " done. This updates by itself.</span>") + "</div>";
    x += '<p class="fine pntnote">' + h(g.note) + "</p>";
    $q("#pcmpOut").innerHTML = '<h3 class="pcmph3">Color comparison</h3>' + x;
  }
  async function poll() {
    clearTimeout(C.timer);
    if (!C.group) return;
    try {
      const g = await api("/v1/paint-compare/" + encodeURIComponent(C.group));
      showGrid(g);
      if (!g.finished) C.timer = setTimeout(poll, 5000);
    } catch (e) { C.timer = setTimeout(poll, 10000); }
  }
  window.PaintCompare = { show: showGrid, open: () => { box.open = true; sceneCheck(); count(); } };
  sceneCheck(); count();
})();
