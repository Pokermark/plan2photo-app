/* Contractor Ops v8.20.0 (Phase 36): On-Screen Takeoff (PlanSwift-style). Vanilla JS; app.js helpers ($, $$, esc, api, S, can, toast, fail).
   Plan PDFs are drawn in the browser with pdf.js (vendored, loaded only when this tab opens; pages render on demand, thumbnails as they
   scroll into view). Every point is kept in PDF units at scale 1 (origin top-left), so the server does the math: length, area (cut-outs),
   counts, wall area (length x height), scale per sheet, assemblies and Send to Estimate. */
"use strict";
(function () {
  const root = $("#tab-takeoff");
  if (!root) return;
  const PDFJS = "/vendor/pdfjs/pdf.min.mjs", WORKER = "/vendor/pdfjs/pdf.worker.min.mjs";
  const T = { lib: null, data: null, sources: [], src: null, doc: null, pageNo: 1, page: null, sheet: null, z: 1, panX: 0, panY: 0,
              tool: "select", draft: [], itemId: null, sel: null, drag: null, snap: true, ortho: false, undo: [], redo: [], renderTok: 0,
              ptrs: new Map(), pinch: null, scalePts: null, editId: null };
  const jobSel = $("#tkJob"), srcSel = $("#tkSource"), view = $("#tkView"), stage = $("#tkStage"), cvs = $("#tkCanvas"), svg = $("#tkSvg");
  const thumbs = $("#tkThumbs"), layers = $("#tkLayers");
  const NS = "http://www.w3.org/2000/svg";
  const mayEdit = () => can("takeoff.edit");
  const maySend = () => can("takeoff.edit") && can("estimates.manage");
  const fmt = (v, d) => (v == null ? "" : Number(v).toLocaleString(undefined, { minimumFractionDigits: d == null ? 2 : d, maximumFractionDigits: d == null ? 2 : d }));
  const money = v => (v == null ? "" : "$" + fmt(v));
  const KIND = { linear: "Linear", area: "Area", count: "Count", wall: "Wall area" };

  /* ---------------------------------------------------------------- loading */
  async function lib() {
    if (!T.lib) { T.lib = await import(PDFJS); T.lib.GlobalWorkerOptions.workerSrc = WORKER; }
    return T.lib;
  }
  function fillJobs() {
    const keep = jobSel.value || localStorage.getItem("co.tkjob") || (S.jobId ? String(S.jobId) : "");
    jobSel.innerHTML = '<option value="">Pick the job...</option>' + (S.jobs || []).map(j => '<option value="' + j.id + '">' + esc(j.job_number) + " - " + esc(j.name) + "</option>").join("");
    if (keep && [...jobSel.options].some(o => o.value === keep)) jobSel.value = keep;
  }
  async function loadJob() {
    T.data = null; T.doc = null; T.sheet = null; T.sel = null; T.undo = []; T.redo = [];
    thumbs.innerHTML = ""; svg.innerHTML = ""; cvs.width = cvs.height = 0;
    if (!jobSel.value) { layers.innerHTML = '<p class="empty">Pick a job.</p>'; srcSel.innerHTML = ""; return; }
    try {
      const [d, src] = await Promise.all([api("/v1/takeoff?job_id=" + jobSel.value), api("/v1/takeoff/sources?job_id=" + jobSel.value)]);
      T.data = d; T.sources = src;
    } catch (e) { fail(e); return; }
    srcSel.innerHTML = T.sources.length ? T.sources.map((s, i) => '<option value="' + i + '">' + esc(s.group) + ": " + esc(s.name) + "</option>").join("")
      : '<option value="">No plan PDFs on this job - add sheets in the Plan Room</option>';
    const keep = localStorage.getItem("co.tksrc." + jobSel.value);
    if (keep && [...srcSel.options].some(o => o.value === keep)) srcSel.value = keep;
    drawLayers();
    if (T.sources.length) await openSource();
  }
  async function refresh() {
    try { T.data = await api("/v1/takeoff?job_id=" + jobSel.value); } catch (e) { fail(e); return; }
    T.sheet = T.data.sheets.find(s => T.sheet && s.id === T.sheet.id) || T.sheet;
    drawLayers(); drawShapes(); showScale();
  }
  async function openSource() {
    const s = T.sources[+srcSel.value];
    if (!s) return;
    T.src = s; localStorage.setItem("co.tksrc." + jobSel.value, srcSel.value);
    $("#tkStatus").textContent = "Opening plan...";
    try {
      const pdfjs = await lib();
      T.doc = await pdfjs.getDocument({ url: s.file_url, withCredentials: true }).promise;
    } catch (e) { $("#tkStatus").textContent = ""; toast("Could not open that PDF: " + e.message, true); return; }
    $("#tkStatus").textContent = "";
    buildThumbs();
    await openPage(1);
  }
  function buildThumbs() {
    thumbs.innerHTML = "";
    const io = new IntersectionObserver(ents => ents.forEach(en => {
      if (!en.isIntersecting || en.target.dataset.done) return;
      en.target.dataset.done = "1"; io.unobserve(en.target); thumb(en.target);
    }), { root: thumbs, rootMargin: "200px" });
    for (let n = 1; n <= T.doc.numPages; n++) {
      const b = document.createElement("button");
      b.className = "tkthumb"; b.dataset.page = n; b.type = "button";
      b.innerHTML = '<canvas width="120" height="80"></canvas><span>' + n + '</span><small class="tkthscale"></small>';
      thumbs.appendChild(b); io.observe(b);
    }
    markThumbs();
  }
  async function thumb(b) {
    try {
      const pg = await T.doc.getPage(+b.dataset.page), v1 = pg.getViewport({ scale: 1 }), sc = 120 / v1.width, vp = pg.getViewport({ scale: sc });
      const c = b.querySelector("canvas"); c.width = Math.round(vp.width); c.height = Math.round(vp.height);
      await pg.render({ canvasContext: c.getContext("2d"), viewport: vp }).promise;
    } catch (_) {}
  }
  function sheetFor(n) {
    return (T.data.sheets || []).find(x => x.source_kind === T.src.kind && x.source_id === T.src.id && x.page === n);
  }
  function markThumbs() {
    $$(".tkthumb", thumbs).forEach(b => {
      const sh = sheetFor(+b.dataset.page);
      b.classList.toggle("on", +b.dataset.page === T.pageNo);
      b.querySelector(".tkthscale").textContent = sh && sh.scale_label ? sh.scale_label : "";
    });
  }
  async function openPage(n) {
    T.pageNo = n; T.draft = []; T.sel = null; T.scalePts = null;
    T.page = await T.doc.getPage(n);
    const v = T.page.getViewport({ scale: 1 });
    T.pw = v.width; T.ph = v.height;
    T.sheet = sheetFor(n) || null;
    if (mayEdit() && (!T.sheet || !T.sheet.page_w)) {
      try {
        T.sheet = await api("/v1/takeoff/sheets", { method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ job_id: +jobSel.value, source_kind: T.src.kind, source_id: T.src.id, page: n, page_w: T.pw, page_h: T.ph,
                                 name: T.src.name + (T.doc.numPages > 1 ? " p" + n : "") }) });
        T.data.sheets = (T.data.sheets || []).filter(x => x.id !== T.sheet.id).concat([T.sheet]);
      } catch (e) { fail(e); }
    }
    svg.setAttribute("viewBox", "0 0 " + T.pw + " " + T.ph);
    fit(); markThumbs(); showScale(); drawShapes();
  }

  /* ---------------------------------------------------------------- view: zoom / pan / render */
  function fit() {
    const r = view.getBoundingClientRect();
    T.z = Math.max(0.05, Math.min((r.width - 16) / T.pw, (r.height - 16) / T.ph));
    T.panX = (r.width - T.pw * T.z) / 2; T.panY = 8;
    place(); render();
  }
  function place() {
    stage.style.width = T.pw + "px"; stage.style.height = T.ph + "px";
    stage.style.transform = "translate(" + T.panX + "px," + T.panY + "px) scale(" + T.z + ")";
    $("#tkZoom").textContent = Math.round(T.z * 100) + "%";
  }
  let renderT;
  function render() {
    clearTimeout(renderT);
    renderT = setTimeout(async () => {
      if (!T.page) return;
      const tok = ++T.renderTok, dpr = window.devicePixelRatio || 1;
      let sc = T.z * dpr;
      const maxPx = 16e6;
      if (T.pw * T.ph * sc * sc > maxPx) sc = Math.sqrt(maxPx / (T.pw * T.ph));
      const vp = T.page.getViewport({ scale: sc }), off = document.createElement("canvas");
      off.width = Math.round(vp.width); off.height = Math.round(vp.height);
      try { await T.page.render({ canvasContext: off.getContext("2d"), viewport: vp }).promise; } catch (_) { return; }
      if (tok !== T.renderTok) return;
      cvs.width = off.width; cvs.height = off.height; cvs.getContext("2d").drawImage(off, 0, 0);
      cvs.style.width = T.pw + "px"; cvs.style.height = T.ph + "px";
    }, 120);
  }
  function zoomAt(f, cx, cy) {
    const r = view.getBoundingClientRect(), x = cx - r.left, y = cy - r.top, nz = Math.max(0.05, Math.min(12, T.z * f));
    T.panX = x - (x - T.panX) * (nz / T.z); T.panY = y - (y - T.panY) * (nz / T.z); T.z = nz;
    place(); render(); drawShapes();
  }
  function toPdf(ev) {
    const r = view.getBoundingClientRect();
    return [(ev.clientX - r.left - T.panX) / T.z, (ev.clientY - r.top - T.panY) / T.z];
  }

  /* ---------------------------------------------------------------- shapes */
  const item = id => (T.data && T.data.items || []).find(i => i.id === id);
  function el(tag, attrs, parent) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    (parent || svg).appendChild(e); return e;
  }
  const ptsAttr = pts => pts.map(p => p[0] + "," + p[1]).join(" ");
  function ringPath(pts) { return "M" + pts.map(p => p[0] + " " + p[1]).join(" L") + " Z"; }
  function drawShapes() {
    svg.innerHTML = "";
    if (!T.data || !T.sheet) return;
    const w = 2 / T.z, r = 5 / T.z;
    T.data.items.forEach(it => {
      if (!it.visible) return;
      it.measures.filter(ms => ms.sheet_id === T.sheet.id).forEach(ms => {
        const g = ms.geometry || {}, pts = g.points || [], sel = T.sel === ms.id;
        const grp = el("g", { "data-mid": ms.id, class: "tkshape" + (sel ? " sel" : "") });
        if (it.kind === "count") pts.forEach(p => el("circle", { cx: p[0], cy: p[1], r: r * 1.4, fill: it.color, stroke: "#fff", "stroke-width": w / 2 }, grp));
        else if (it.kind === "area") {
          el("path", { d: ringPath(pts) + (g.holes || []).map(ringPath).join(" "), "fill-rule": "evenodd", fill: it.color, "fill-opacity": 0.22, stroke: it.color, "stroke-width": w }, grp);
        } else el("polyline", { points: ptsAttr(pts), fill: "none", stroke: it.color, "stroke-width": w * (it.kind === "wall" ? 2 : 1.2), "stroke-linecap": "round" }, grp);
        if (sel) {
          pts.forEach((p, i) => el("rect", { x: p[0] - r, y: p[1] - r, width: 2 * r, height: 2 * r, class: "tkhandle", "data-vi": i, fill: "#fff", stroke: it.color, "stroke-width": w / 2 }, grp));
          (g.holes || []).forEach((h, hi) => h.forEach((p, i) => el("rect", { x: p[0] - r, y: p[1] - r, width: 2 * r, height: 2 * r, class: "tkhandle", "data-vi": i, "data-hi": hi, fill: "#fff", stroke: it.color, "stroke-width": w / 2 }, grp)));
        }
        if (it.kind !== "count" && pts.length) {
          const at = it.kind === "area" ? [pts.reduce((v, q) => v + q[0], 0) / pts.length, pts.reduce((v, q) => v + q[1], 0) / pts.length]
            : [(pts[0][0] + (pts[1] || pts[0])[0]) / 2, (pts[0][1] + (pts[1] || pts[0])[1]) / 2];
          const t = el("text", { x: at[0] + 6 / T.z, y: at[1] - 6 / T.z, "font-size": 12 / T.z, fill: it.color, class: "tklabel" }, grp);
          t.textContent = fmt(ms.value, 1) + (it.kind === "area" ? " SF" : " LF");
        }
      });
    });
    if (T.draft.length) {
      const it = item(T.itemId), c = it ? it.color : "#888";
      if (T.tool === "cutout" || (it && it.kind === "area")) el("polygon", { points: ptsAttr(T.draft), fill: c, "fill-opacity": 0.12, stroke: c, "stroke-width": w, "stroke-dasharray": 4 / T.z });
      else el("polyline", { points: ptsAttr(T.draft), fill: "none", stroke: c, "stroke-width": w, "stroke-dasharray": 4 / T.z });
      T.draft.forEach(p => el("circle", { cx: p[0], cy: p[1], r: r * 0.8, fill: c }));
    }
    if (T.scalePts) T.scalePts.forEach(p => el("circle", { cx: p[0], cy: p[1], r: r, fill: "none", stroke: "#e6194b", "stroke-width": w }));
    $("#tkDraftInfo").textContent = draftInfo();
  }
  function draftInfo() {
    if (!T.draft.length || !T.sheet || !T.sheet.ft_per_unit) return "";
    const f = T.sheet.ft_per_unit;
    let len = 0;
    for (let i = 1; i < T.draft.length; i++) len += Math.hypot(T.draft[i][0] - T.draft[i - 1][0], T.draft[i][1] - T.draft[i - 1][1]);
    return fmt(len * f, 1) + " LF" + (T.draft.length > 2 ? " - " + fmt(shoelace(T.draft) * f * f, 1) + " SF" : "");
  }
  const shoelace = p => Math.abs(p.reduce((s, a, i) => { const b = p[(i + 1) % p.length]; return s + a[0] * b[1] - b[0] * a[1]; }, 0)) / 2;
  function allVertices() {
    const out = [];
    (T.data.items || []).forEach(it => it.measures.forEach(ms => { if (ms.sheet_id === (T.sheet && T.sheet.id)) (ms.geometry.points || []).forEach(p => out.push(p)); }));
    return out.concat(T.draft);
  }
  function adjust(p, ev) {
    let q = p.slice();
    if ((T.ortho || (ev && ev.shiftKey)) && T.draft.length) {
      const a = T.draft[T.draft.length - 1];
      if (Math.abs(q[0] - a[0]) > Math.abs(q[1] - a[1])) q[1] = a[1]; else q[0] = a[0];
    }
    if (T.snap) {
      const tol = 10 / T.z;
      let best = null, bd = tol;
      allVertices().forEach(v => { const d = Math.hypot(v[0] - q[0], v[1] - q[1]); if (d < bd) { bd = d; best = v; } });
      if (best) q = best.slice();
    }
    return [Math.round(q[0] * 100) / 100, Math.round(q[1] * 100) / 100];
  }

  /* ---------------------------------------------------------------- saving + undo/redo */
  const J = b => ({ headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) });
  async function addMeasure(body, record) {
    const ms = await api("/v1/takeoff/measures", { method: "POST", ...J(body) });
    if (record !== false) { T.undo.push({ t: "add", body, id: ms.id }); T.redo = []; }
    return ms;
  }
  function findMeasure(id) {
    for (const it of T.data.items) { const ms = it.measures.find(x => x.id === id); if (ms) return ms; }
    return null;
  }
  async function undo() {
    const op = T.undo.pop(); if (!op) return;
    try {
      if (op.t === "add") await api("/v1/takeoff/measures/" + op.id, { method: "DELETE" });
      else if (op.t === "del") { const ms = await addMeasure(op.body, false); op.id = ms.id; }
      else if (op.t === "move") await api("/v1/takeoff/measures/" + op.id, { method: "PATCH", ...J(op.before) });
      T.redo.push(op); await refresh();
    } catch (e) { fail(e); }
  }
  async function redo() {
    const op = T.redo.pop(); if (!op) return;
    try {
      if (op.t === "add") { const ms = await addMeasure(op.body, false); op.id = ms.id; }
      else if (op.t === "del") await api("/v1/takeoff/measures/" + op.id, { method: "DELETE" });
      else if (op.t === "move") await api("/v1/takeoff/measures/" + op.id, { method: "PATCH", ...J(op.after) });
      T.undo.push(op); await refresh();
    } catch (e) { fail(e); }
  }
  async function deleteSel() {
    if (!T.sel || !mayEdit()) return;
    const ms = findMeasure(T.sel); if (!ms) return;
    try {
      await api("/v1/takeoff/measures/" + ms.id, { method: "DELETE" });
      T.undo.push({ t: "del", id: ms.id, body: { item_id: ms.item_id, sheet_id: ms.sheet_id, points: ms.geometry.points, holes: ms.geometry.holes } }); T.redo = [];
      T.sel = null; await refresh();
    } catch (e) { fail(e); }
  }
  async function finishDraft() {
    const pts = T.draft.slice(); T.draft = [];
    if (T.tool === "cutout") {
      const ms = findMeasure(T.sel);
      if (!ms || pts.length < 3) { drawShapes(); return toast("Select an area first, then draw the cut-out (3+ points)", true); }
      const before = { points: ms.geometry.points, holes: ms.geometry.holes || [] }, after = { points: ms.geometry.points, holes: (ms.geometry.holes || []).concat([pts]) };
      try { await api("/v1/takeoff/measures/" + ms.id, { method: "PATCH", ...J(after) }); T.undo.push({ t: "move", id: ms.id, before, after }); T.redo = []; await refresh(); }
      catch (e) { fail(e); }
      return;
    }
    const it = item(T.itemId);
    if (!it) { drawShapes(); return; }
    const need = it.kind === "area" ? 3 : 2;
    if (pts.length < need) { drawShapes(); return toast("Need at least " + need + " points", true); }
    try { await addMeasure({ item_id: it.id, sheet_id: T.sheet.id, points: pts }); await refresh(); } catch (e) { fail(e); drawShapes(); }
  }

  /* ---------------------------------------------------------------- pointer input (mouse, pen, touch) */
  view.addEventListener("pointerdown", async ev => {
    if (!T.page) return;
    view.setPointerCapture(ev.pointerId);
    T.ptrs.set(ev.pointerId, [ev.clientX, ev.clientY]);
    if (T.ptrs.size === 2) {
      const [a, b] = [...T.ptrs.values()];
      T.pinch = { d: Math.hypot(a[0] - b[0], a[1] - b[1]), z: T.z }; T.drag = null; return;
    }
    const p = toPdf(ev), pan = T.tool === "pan" || ev.button === 1 || ev.button === 2 || (ev.pointerType === "touch" && T.tool === "select");
    const h = ev.target.closest(".tkhandle"), shape = ev.target.closest("[data-mid]");
    if (T.tool === "select" && h && mayEdit()) {
      const ms = findMeasure(T.sel);
      T.drag = { kind: "vertex", ms, vi: +h.dataset.vi, hi: h.dataset.hi == null ? null : +h.dataset.hi, before: JSON.parse(JSON.stringify(ms.geometry)) };
      return;
    }
    if ((T.tool === "select" || T.tool === "cutout") && shape && !T.draft.length) {
      T.sel = +shape.dataset.mid; const ms = findMeasure(T.sel); if (ms) selectItem(ms.item_id, true);
      drawShapes(); if (T.tool === "select") return;
    }
    if (pan || T.tool === "select") { T.sel = T.tool === "select" && !shape ? null : T.sel; T.drag = { kind: "pan", x: ev.clientX, y: ev.clientY, px: T.panX, py: T.panY }; drawShapes(); return; }
    if (!mayEdit() || !T.sheet) return;
    if (T.tool === "scale") {
      T.scalePts = (T.scalePts || []).concat([adjust(p)]);
      drawShapes();
      if (T.scalePts.length === 2) openScale(true);
      return;
    }
    const it = item(T.itemId);
    if (T.tool !== "cutout" && !it) return toast("Pick or add a takeoff item on the right first", true);
    if (it && it.kind !== "count" && !T.sheet.ft_per_unit) return toast("Set the scale on this sheet first", true);
    const q = adjust(p, ev);
    if (T.tool === "draw" && it.kind === "count") {
      try { await addMeasure({ item_id: it.id, sheet_id: T.sheet.id, points: [q] }); await refresh(); } catch (e) { fail(e); }
      return;
    }
    T.draft.push(q); drawShapes();
  });
  view.addEventListener("pointermove", ev => {
    if (T.ptrs.has(ev.pointerId)) T.ptrs.set(ev.pointerId, [ev.clientX, ev.clientY]);
    if (T.pinch && T.ptrs.size === 2) {
      const [a, b] = [...T.ptrs.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]);
      zoomAt((T.pinch.z * d / T.pinch.d) / T.z, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2); return;
    }
    if (!T.drag) return;
    if (T.drag.kind === "pan") { T.panX = T.drag.px + ev.clientX - T.drag.x; T.panY = T.drag.py + ev.clientY - T.drag.y; place(); return; }
    if (T.drag.kind === "vertex") {
      const p = toPdf(ev), g = T.drag.ms.geometry;
      (T.drag.hi == null ? g.points : g.holes[T.drag.hi])[T.drag.vi] = [Math.round(p[0] * 100) / 100, Math.round(p[1] * 100) / 100];
      T.drag.moved = true; drawShapes();
    }
  });
  async function up(ev) {
    T.ptrs.delete(ev.pointerId);
    if (T.ptrs.size < 2) T.pinch = null;
    const d = T.drag; T.drag = null;
    if (d && d.kind === "vertex" && d.moved) {
      const after = { points: d.ms.geometry.points, holes: d.ms.geometry.holes || [] };
      try { await api("/v1/takeoff/measures/" + d.ms.id, { method: "PATCH", ...J(after) }); T.undo.push({ t: "move", id: d.ms.id, before: { points: d.before.points, holes: d.before.holes || [] }, after }); T.redo = []; await refresh(); }
      catch (e) { fail(e); await refresh(); }
    }
  }
  view.addEventListener("pointerup", up);
  view.addEventListener("pointercancel", up);
  view.addEventListener("dblclick", ev => { if (T.draft.length) { ev.preventDefault(); T.draft.pop(); finishDraft(); } });
  view.addEventListener("contextmenu", ev => ev.preventDefault());
  view.addEventListener("wheel", ev => { if (!T.page) return; ev.preventDefault(); zoomAt(ev.deltaY < 0 ? 1.15 : 1 / 1.15, ev.clientX, ev.clientY); }, { passive: false });
  document.addEventListener("keydown", ev => {
    if (!root.classList.contains("active") && root.offsetParent === null) return;
    if (/INPUT|SELECT|TEXTAREA/.test((ev.target.tagName || ""))) return;
    if (ev.key === "Enter" && T.draft.length) finishDraft();
    else if (ev.key === "Escape") { T.draft = []; T.scalePts = null; drawShapes(); }
    else if ((ev.key === "Delete" || ev.key === "Backspace") && T.sel) { ev.preventDefault(); deleteSel(); }
    else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z") { ev.preventDefault(); ev.shiftKey ? redo() : undo(); }
    else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "y") { ev.preventDefault(); redo(); }
  });

  /* ---------------------------------------------------------------- scale */
  function showScale() {
    const s = T.sheet;
    $("#tkScale").textContent = s && s.scale_label ? "Scale: " + s.scale_label : "Scale not set";
    $("#tkScale").classList.toggle("bad", !(s && s.scale_label));
    markThumbs();
  }
  function openScale(known) {
    const dlg = $("#tkScaleDlg");
    $("#tkStd").innerHTML = (T.data.scales || []).map(s => '<option value="' + s.key + '">' + esc(s.group) + ": " + esc(s.label) + "</option>").join("");
    $("#tkKnownMsg").textContent = T.scalePts && T.scalePts.length === 2 ? "Two points picked. Enter their real distance." : "Click Pick 2 points, then click both ends of a dimension you know on the sheet.";
    $("#tkKnownBox").hidden = !known;
    dlg.hidden = false;
  }
  async function saveScale(scale) {
    try {
      T.sheet = await api("/v1/takeoff/sheets", { method: "PUT", ...J({ job_id: +jobSel.value, source_kind: T.src.kind, source_id: T.src.id, page: T.pageNo, scale }) });
      $("#tkScaleDlg").hidden = true; T.scalePts = null; if (T.tool === "scale") setTool("select");
      toast("Scale set: " + T.sheet.scale_label); await refresh();
    } catch (e) { fail(e); }
  }

  /* ---------------------------------------------------------------- layers (items) */
  function selectItem(id, quiet) {
    T.itemId = id; localStorage.setItem("co.tkitem", id);
    $$(".tklayer", layers).forEach(r => r.classList.toggle("on", +r.dataset.id === id));
    if (!quiet && mayEdit()) setTool("draw");
  }
  function drawLayers() {
    if (!T.data) return;
    const its = T.data.items;
    layers.innerHTML = (its.length ? its.map(it => {
      const t = it.totals;
      return '<div class="tklayer' + (it.id === T.itemId ? " on" : "") + '" data-id="' + it.id + '">' +
        '<input type="checkbox" class="tkvis" title="Show / hide" ' + (it.visible ? "checked" : "") + (mayEdit() ? "" : " disabled") + '>' +
        '<span class="tkswatch" style="background:' + esc(it.color) + '"></span>' +
        '<div class="tklname"><b>' + esc(it.name) + '</b><small>' + esc(KIND[it.kind]) + " - CSI " + esc(it.csi_division || "") + (it.assembly_name ? " - " + esc(it.assembly_name) : "") + "</small></div>" +
        '<div class="tkltot"><b>' + fmt(t.quantity_with_waste) + " " + esc(it.unit) + "</b>" +
        (it.kind === "wall" ? "<small>" + fmt(t.wall_lf, 1) + " LF x " + fmt(it.height_ft, 1) + " ft</small>" : "") +
        (t.total_cost != null ? "<small>" + money(t.total_cost) + "</small>" : "") + "</div>" +
        (mayEdit() ? '<button type="button" class="ghost tkedit" title="Edit item">&#9998;</button>' : "") + "</div>" +
        (t.components ? '<div class="tkcomps">' + t.components.map(c => "<div><span>" + esc(c.name) + "</span><b>" + fmt(c.quantity) + " " + esc(c.unit) + "</b></div>").join("") + "</div>" : "");
    }).join("") : '<p class="empty">No takeoff items yet.' + (mayEdit() ? " Click + New item." : "") + "</p>");
    const cost = its.reduce((s, it) => s + (it.totals.total_cost || 0), 0), priced = its.filter(it => it.totals.total_cost != null).length;
    $("#tkTotals").textContent = its.length ? its.length + " items - priced " + priced + " - " + money(cost) : "";
    if (!T.itemId && its.length) T.itemId = +localStorage.getItem("co.tkitem") || its[0].id;
  }
  layers.addEventListener("click", async ev => {
    const row = ev.target.closest(".tklayer"); if (!row) return;
    const id = +row.dataset.id;
    if (ev.target.classList.contains("tkvis")) {
      try { await api("/v1/takeoff/items/" + id, { method: "PATCH", ...J({ visible: ev.target.checked }) }); await refresh(); } catch (e) { fail(e); }
      return;
    }
    if (ev.target.closest(".tkedit")) return openItem(item(id));
    selectItem(id);
  });
  function openItem(it) {
    T.editId = it ? it.id : null;
    const f = $("#tkItemForm"), a = T.data.assemblies;
    f.elements.name.value = it ? it.name : ""; f.elements.kind.value = it ? it.kind : "area"; f.elements.kind.disabled = !!it;
    f.elements.csi_division.value = it ? it.csi_division || "" : ""; f.elements.cost_code.value = it ? it.cost_code || "" : "";
    f.elements.unit.innerHTML = '<option value="">Default for the kind</option>' + T.data.units.map(u => "<option>" + u + "</option>").join(""); f.elements.unit.value = it ? it.unit : "";
    f.elements.waste_pct.value = it ? it.waste_pct : 0; f.elements.height_ft.value = it && it.height_ft ? it.height_ft : "";
    f.elements.unit_cost.value = it && it.unit_cost != null ? it.unit_cost : ""; f.elements.color.value = it ? it.color : "#e6194b";
    const kindAsm = () => '<option value="">No assembly (single item)</option>' + a.filter(x => x.measure_kind === f.elements.kind.value).map(x => '<option value="' + x.id + '">' + esc(x.name) + "</option>").join("");
    f.elements.assembly_id.innerHTML = kindAsm(); f.elements.assembly_id.value = it && it.assembly_id ? it.assembly_id : "";
    f.elements.kind.onchange = () => { f.elements.assembly_id.innerHTML = kindAsm(); showH(); };
    const showH = () => { $("#tkHeightRow").hidden = f.elements.kind.value !== "wall"; };
    showH();
    $("#tkPriceSrc").textContent = it && it.price_source ? "Price from: " + it.price_source : "No price on file - leave blank or type yours.";
    $("#tkItemDel").hidden = !it;
    $("#tkItemDlg").hidden = false;
  }
  $("#tkItemForm").addEventListener("submit", async ev => {
    ev.preventDefault();
    const f = ev.target, b = { name: f.elements.name.value, csi_division: f.elements.csi_division.value, cost_code: f.elements.cost_code.value,
      waste_pct: f.elements.waste_pct.value || 0, unit_cost: f.elements.unit_cost.value === "" ? null : f.elements.unit_cost.value, color: f.elements.color.value,
      assembly_id: f.elements.assembly_id.value || null };
    if (f.elements.unit.value) b.unit = f.elements.unit.value;
    if (f.elements.kind.value === "wall") b.height_ft = f.elements.height_ft.value;
    try {
      const it = T.editId ? await api("/v1/takeoff/items/" + T.editId, { method: "PATCH", ...J(b) })
        : await api("/v1/takeoff/items", { method: "POST", ...J({ ...b, job_id: +jobSel.value, kind: f.elements.kind.value }) });
      $("#tkItemDlg").hidden = true; await refresh(); selectItem(it.id);
    } catch (e) { fail(e); }
  });
  $("#tkItemDel").addEventListener("click", async () => {
    if (!T.editId || !confirm("Delete this item and all of its measurements?")) return;
    try { await api("/v1/takeoff/items/" + T.editId, { method: "DELETE" }); $("#tkItemDlg").hidden = true; T.itemId = null; await refresh(); } catch (e) { fail(e); }
  });

  /* ---------------------------------------------------------------- assembly library */
  const BASES = { linear: ["lf"], wall: ["lf", "sf"], area: ["sf"], count: ["ea"] };
  function openAsm(id) {
    const list = T.data.assemblies, a = list.find(x => x.id === id) || list[0];
    $("#tkAsmList").innerHTML = list.map(x => '<option value="' + x.id + '">' + esc(x.name) + " (" + esc(KIND[x.measure_kind]) + ")</option>").join("") + '<option value="new">+ New assembly</option>';
    $("#tkAsmList").value = a ? a.id : "new";
    asmForm(a || null);
    $("#tkAsmDlg").hidden = false;
  }
  function asmForm(a) {
    const f = $("#tkAsmForm"), ro = !mayEdit();
    f.dataset.id = a ? a.id : "";
    f.elements.name.value = a ? a.name : ""; f.elements.measure_kind.value = a ? a.measure_kind : "area"; f.elements.description.value = a ? a.description || "" : "";
    const rows = a ? a.components : [];
    $("#tkAsmRows").innerHTML = rows.map(compRow).join("");
    $$("input,select,textarea,button.tkrowdel,#tkAsmAdd,#tkAsmSave,#tkAsmDel", f).forEach(x => (x.disabled = ro));
  }
  function compRow(c) {
    c = c || { name: "", csi_division: "", cost_type: "material", unit: "EA", basis: "sf", factor: 1, waste_pct: 0, note: "" };
    const sel = (opts, v) => opts.map(o => "<option" + (o === v ? " selected" : "") + ">" + o + "</option>").join("");
    return '<tr><td><input name="c_name" value="' + esc(c.name) + '" aria-label="Item"></td><td><input name="c_csi" value="' + esc(c.csi_division) + '" size="2" aria-label="CSI"></td>' +
      '<td><select name="c_type">' + sel(["material", "labor", "subcontract", "equipment"], c.cost_type) + "</select></td>" +
      '<td><select name="c_unit">' + sel(T.data.units, c.unit) + '</select></td><td><select name="c_basis">' + sel(["lf", "sf", "ea"], c.basis) + "</select></td>" +
      '<td><input name="c_factor" type="number" step="any" min="0" value="' + c.factor + '" inputmode="decimal" aria-label="Factor"></td>' +
      '<td><input name="c_waste" type="number" step="any" min="0" max="100" value="' + c.waste_pct + '" inputmode="decimal" aria-label="Waste %"></td>' +
      '<td><input name="c_note" value="' + esc(c.note || "") + '" aria-label="Note"></td><td><button type="button" class="ghost tkrowdel" title="Remove">&times;</button></td></tr>';
  }
  $("#tkAsmList").addEventListener("change", ev => asmForm(ev.target.value === "new" ? null : T.data.assemblies.find(x => x.id === +ev.target.value)));
  $("#tkAsmAdd").addEventListener("click", () => $("#tkAsmRows").insertAdjacentHTML("beforeend", compRow({ name: "", csi_division: "", cost_type: "material", unit: "EA", basis: BASES[$("#tkAsmForm").elements.measure_kind.value][0], factor: 1, waste_pct: 0, note: "" })));
  $("#tkAsmRows").addEventListener("click", ev => { if (ev.target.closest(".tkrowdel")) ev.target.closest("tr").remove(); });
  $("#tkAsmForm").addEventListener("submit", async ev => {
    ev.preventDefault();
    const f = ev.target, comps = $$("#tkAsmRows tr").map(tr => {
      const v = n => tr.querySelector("[name=" + n + "]").value;
      return { name: v("c_name"), csi_division: v("c_csi"), cost_type: v("c_type"), unit: v("c_unit"), basis: v("c_basis"), factor: v("c_factor"), waste_pct: v("c_waste"), note: v("c_note") };
    });
    const b = { name: f.elements.name.value, measure_kind: f.elements.measure_kind.value, description: f.elements.description.value, components: comps };
    try {
      const a = f.dataset.id ? await api("/v1/takeoff/assemblies/" + f.dataset.id, { method: "PATCH", ...J(b) }) : await api("/v1/takeoff/assemblies", { method: "POST", ...J(b) });
      toast("Assembly saved"); await refresh(); openAsm(a.id);
    } catch (e) { fail(e); }
  });
  $("#tkAsmDel").addEventListener("click", async () => {
    const id = $("#tkAsmForm").dataset.id;
    if (!id || !confirm("Delete this assembly?")) return;
    try { await api("/v1/takeoff/assemblies/" + id, { method: "DELETE" }); await refresh(); openAsm(); } catch (e) { fail(e); }
  });

  /* ---------------------------------------------------------------- toolbar */
  function setTool(t) {
    T.tool = t; T.draft = []; if (t !== "scale") T.scalePts = null;
    $$("[data-tool]", root).forEach(b => b.classList.toggle("on", b.dataset.tool === t));
    view.dataset.tool = t; drawShapes();
  }
  root.addEventListener("click", async ev => {
    const b = ev.target.closest("[data-tk]"); if (!b) { const t = ev.target.closest("[data-tool]"); if (t) setTool(t.dataset.tool); return; }
    const a = b.dataset.tk;
    if (a === "zin") zoomAt(1.25, view.getBoundingClientRect().left + view.clientWidth / 2, view.getBoundingClientRect().top + view.clientHeight / 2);
    else if (a === "zout") zoomAt(0.8, view.getBoundingClientRect().left + view.clientWidth / 2, view.getBoundingClientRect().top + view.clientHeight / 2);
    else if (a === "fit") fit();
    else if (a === "snap") { T.snap = !T.snap; b.classList.toggle("on", T.snap); }
    else if (a === "ortho") { T.ortho = !T.ortho; b.classList.toggle("on", T.ortho); }
    else if (a === "undo") undo();
    else if (a === "redo") redo();
    else if (a === "del") deleteSel();
    else if (a === "finish") finishDraft();
    else if (a === "scale") { if (T.sheet) openScale(false); }
    else if (a === "pick2") { $("#tkScaleDlg").hidden = true; T.scalePts = []; setTool("scale"); toast("Click both ends of a dimension you know"); }
    else if (a === "std") saveScale({ standard: $("#tkStd").value });
    else if (a === "known") {
      if (!T.scalePts || T.scalePts.length !== 2) return toast("Pick 2 points first", true);
      saveScale({ p1: T.scalePts[0], p2: T.scalePts[1], feet: $("#tkFt").value || 0, inches: $("#tkIn").value || 0 });
    }
    else if (a === "close") { b.closest(".tkdlg").hidden = true; T.scalePts = null; drawShapes(); }
    else if (a === "newitem") openItem(null);
    else if (a === "asm") openAsm();
    else if (a === "csv" || a === "pdf") window.open("/v1/takeoff/export." + a + "?job_id=" + jobSel.value, "_blank");
    else if (a === "send") {
      if (!confirm("Send the takeoff totals to this job's estimate? Lines sent before are updated, not duplicated.")) return;
      try { const r = await api("/v1/takeoff/send-to-estimate", { method: "POST", ...J({ job_id: +jobSel.value }) });
            toast("Estimate " + r.estimate_number + ": " + r.created + " added, " + r.updated + " updated, " + r.removed + " removed"); }
      catch (e) { fail(e); }
    }
  });
  thumbs.addEventListener("click", ev => { const b = ev.target.closest(".tkthumb"); if (b) openPage(+b.dataset.page); });
  jobSel.addEventListener("change", () => { localStorage.setItem("co.tkjob", jobSel.value); loadJob(); });
  srcSel.addEventListener("change", openSource);
  window.addEventListener("resize", () => { if (T.page && (root.classList.contains("active") || root.offsetParent !== null)) render(); });

  async function enter() {
    $$(".tkedit-only", root).forEach(x => (x.hidden = !mayEdit()));
    $$(".tksend-only", root).forEach(x => (x.hidden = !maySend()));
    if (!jobSel.options.length || !T.data) { fillJobs(); await loadJob(); }
    else if (T.page) { fit(); }
  }
  window.addEventListener("co:tab", ev => { if (ev.detail === "takeoff") enter(); });
  window.CoTakeoff = { enter, reload: loadJob, state: T };
})();
