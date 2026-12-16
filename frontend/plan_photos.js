/* Contractor Ops v8.43.0: "Plan from photos" in the Rendering tab (Plan2Photo). Upload 1-12 photos of a house or room, an
   optional hand sketch and any known measurements; Grok reads them into a plan; the app draws a clean 2D floor plan
   (Approximate, not for construction). Fix room names / sizes in the table and redraw. "Render this plan" fills the 3D render
   form with the room (or house) sizes. Uses app.js helpers ($, esc, api, can, toast, fail) and the switch from photo_mode.js. */
"use strict";
(function () {
  const root = document.getElementById("tab-rendering");
  if (!root || typeof api !== "function") return;
  const S = { opts: null, plans: [], current: null, photos: [], sketch: null, busy: false };
  const mayMake = () => (typeof can !== "function") || can("renders.create");
  const css = document.createElement("style");
  css.textContent = [
    "#ppCard{max-width:100%;box-sizing:border-box;overflow-x:hidden}#ppCard *{box-sizing:border-box;max-width:100%}",
    ".ppthumbs{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}.ppthumbs figure{margin:0;position:relative}.ppthumbs img{width:84px;height:64px;object-fit:cover;border-radius:6px;display:block}",
    ".ppthumbs figcaption{position:absolute;top:2px;left:4px;background:#000a;color:#fff;font-size:.75em;padding:0 4px;border-radius:4px}",
    ".ppplan{width:100%;height:auto;border:1px solid #dde;border-radius:8px;background:#fff;display:block;margin:8px 0}",
    ".pptable{width:100%;border-collapse:collapse;font-size:.92em;table-layout:fixed}.pptable td,.pptable th{border-bottom:1px solid #e3e3e3;padding:4px;text-align:left}",
    ".pptable input{width:100%;min-width:0}.pptable input[type=number]{max-width:90px}",
    "@media (max-width:520px){.pptable th:first-child,.pptable td:first-child{width:40%}.pptable th:nth-child(4),.pptable td:nth-child(4){width:16%}.pptable th:last-child,.pptable td:last-child{width:19%}.pptable td,.pptable th{padding:4px 2px}.pptable input{padding-left:4px;padding-right:4px;font-size:14px}.pptable td:first-child input{font-size:13px;padding-left:3px;padding-right:2px}.pptable button{padding-left:6px;padding-right:6px}}",
    ".pptag{font-size:.75em;padding:1px 6px;border-radius:10px;background:#eef}.pptag.m{background:#e6f6ea}",
    ".ppwarn{background:#fff4e5;border:1px solid #f0b46b;border-radius:8px;padding:6px 10px;margin:6px 0}"].join("");
  document.head.appendChild(css);

  const card = document.createElement("div");
  card.className = "card"; card.id = "ppCard"; card.hidden = true;
  card.innerHTML =
    '<h2>&#128208; Plan from photos</h2>' +
    '<p class="fine">Upload photos of a house or a room (inside, outside or both), add a hand sketch if you have one and any measurements you know. ' +
    'The app draws an approximate floor plan you can correct, then render.</p>' +
    '<label class="pmfield"><span>Job / project</span><select id="ppJob" aria-label="Job"></select></label>' +
    '<div class="pmdrop"><b>&#128247; Photos (1-12)</b><span class="pmacts" style="justify-content:center">' +
    '<label class="btnlink">Choose photos<input type="file" id="ppFiles" accept="image/jpeg,image/png,image/webp" multiple hidden></label>' +
    '<label class="btnlink">Take a photo<input type="file" id="ppCam" accept="image/*" capture="environment" hidden></label>' +
    '<button type="button" id="ppClear">Clear</button></span><div class="ppthumbs" id="ppThumbs"></div></div>' +
    '<div class="pmdrop" style="margin-top:8px"><b>&#9999;&#65039; Hand sketch (optional)</b><span class="pmacts" style="justify-content:center">' +
    '<label class="btnlink">Choose sketch<input type="file" id="ppSketch" accept="image/*" hidden></label></span><div class="ppthumbs" id="ppSketchThumb"></div></div>' +
    '<label class="pmfield"><span>Measurements you know (optional) - e.g. living room 14x18, kitchen 12x13, ceiling 9 ft</span>' +
    '<textarea id="ppMeas" rows="2" maxlength="1000"></textarea></label>' +
    '<p class="fine" id="ppRough"><b>Photo-only sizes are rough.</b> Typed measurements (even one, like the overall width) or a hand sketch with sizes written on it make the plan much more accurate.</p>' +
    '<p class="fine pphint" id="ppHint"><b>Help accuracy:</b> if you know one measurement, type it above - the overall width of the house ' +
    '(e.g. overall width 40 ft) or one room (e.g. living room 14x18). All the other sizes are scaled from it. Optional, never required.</p>' +
    '<label class="pmfield"><span>Plan name (optional)</span><input id="ppName" maxlength="120" autocomplete="off"></label>' +
    '<div class="pmacts"><button type="button" id="ppGo" class="primary">Draw the plan</button><span class="fine" id="ppBusy" role="status"></span></div>' +
    '<div id="ppResult"></div><h3>Earlier plans for this job</h3><div id="ppList" class="pmlist"></div><p class="fine" id="ppInfo"></p>';
  const sw = root.querySelector(".pmswitch");
  const pm = document.getElementById("pmCard");
  (pm && pm.parentNode === root ? root.insertBefore(card, pm.nextSibling) : root.appendChild(card));
  const $c = s => card.querySelector(s);

  function syncJobs() {
    const src = document.getElementById("rnJob"), dst = $c("#ppJob");
    if (!src) return;
    const keep = dst.value || src.value;
    dst.innerHTML = src.innerHTML;
    if ([...dst.options].some(o => o.value === keep)) dst.value = keep;
  }
  $c("#ppJob").addEventListener("change", () => {
    const src = document.getElementById("rnJob");
    if (src && [...src.options].some(o => o.value === $c("#ppJob").value)) { src.value = $c("#ppJob").value; src.dispatchEvent(new Event("change")); }
    S.current = null; refresh();
  });

  function thumbs() {
    $c("#ppThumbs").innerHTML = S.photos.map((f, i) => '<figure><img alt="" src="' + URL.createObjectURL(f) + '"><figcaption>' + (i + 1) + "</figcaption></figure>").join("");
    $c("#ppSketchThumb").innerHTML = S.sketch ? '<figure><img alt="" src="' + URL.createObjectURL(S.sketch) + '"><figcaption>sketch</figcaption></figure>' : "";
  }
  function addPhotos(list) {
    for (const f of list) { if (S.photos.length >= 12) { toast("Up to 12 photos"); break; } if (/^image\//.test(f.type)) S.photos.push(f); }
    thumbs();
  }
  $c("#ppFiles").addEventListener("change", e => { addPhotos(e.target.files); e.target.value = ""; });
  $c("#ppCam").addEventListener("change", e => { addPhotos(e.target.files); e.target.value = ""; });
  $c("#ppSketch").addEventListener("change", e => { S.sketch = e.target.files[0] || null; e.target.value = ""; thumbs(); });
  $c("#ppClear").addEventListener("click", () => { S.photos = []; S.sketch = null; thumbs(); });

  $c("#ppGo").addEventListener("click", async () => {
    if (S.busy) return;
    const job = $c("#ppJob").value;
    if (!job) { toast("Pick the job or project first"); return; }
    if (!S.photos.length && !S.sketch) { toast("Add at least one photo"); return; }
    const fd = new FormData();
    fd.append("job_id", job);
    S.photos.forEach(f => fd.append("photos", f, f.name || "photo.jpg"));
    if (S.sketch) fd.append("sketch", S.sketch, S.sketch.name || "sketch.jpg");
    fd.append("measurements", $c("#ppMeas").value.trim()); fd.append("name", $c("#ppName").value.trim());
    S.busy = true; $c("#ppGo").disabled = true; $c("#ppBusy").textContent = "Reading the photos and drawing the plan - this takes about a minute or two...";
    try {
      const r = await api("/v1/plan-photos", { method: "POST", body: fd });
      S.current = r; toast("Plan drawn"); show(); refreshList();
    } catch (e) { fail(e); }
    S.busy = false; $c("#ppGo").disabled = false; $c("#ppBusy").textContent = "";
  });

  const fmt = v => { const i = Math.round(v * 12); return Math.floor(i / 12) + "'-" + (i % 12) + '"'; };
  function show() {
    const r = S.current, box = $c("#ppResult");
    if (!r || !r.plan) { box.innerHTML = ""; return; }
    const p = r.plan, bust = "?t=" + Date.now();
    let h = '<h3>' + esc(r.name) + " (plan #" + r.id + ')</h3><p class="ppwarn"><b>' + esc(r.disclaimer) + "</b> - sizes are read from photos; check them before anyone builds from this.</p>" +
      '<img class="ppplan" alt="Floor plan" src="' + r.png_url + bust + '">' +
      '<div class="pmacts"><a class="btnlink" href="' + r.png_url + '?download=1">Download PNG</a><a class="btnlink" href="' + r.svg_url + '?download=1">Download SVG</a>' +
      '<a class="btnlink" href="' + r.json_url + '" target="_blank" rel="noopener">' + ((document.body.dataset.role === "tester") ? "Advanced: plan data" : "Plan JSON") + '</a></div>' +
      '<table class="pptable"><thead><tr><th>Room</th><th>Width ft</th><th>Depth ft</th><th>Basis</th><th></th></tr></thead><tbody>' +
      p.rooms.map(x => '<tr data-id="' + esc(x.id) + '"><td><input data-k="name" value="' + esc(x.name) + '" aria-label="Room name"></td>' +
        '<td><input type="number" step="0.25" min="2" max="80" data-k="width" value="' + x.width + '" aria-label="Width"></td>' +
        '<td><input type="number" step="0.25" min="2" max="80" data-k="depth" value="' + x.depth + '" aria-label="Depth"></td>' +
        '<td><span class="pptag' + (x.basis === "measured" ? " m" : "") + '">' + esc(x.basis) + "</span></td>" +
        '<td><button type="button" data-render="' + esc(x.id) + '" title="Render this room">Render</button></td></tr>').join("") + "</tbody></table>" +
      (mayMake() ? '<div class="pmacts"><button type="button" id="ppRedraw">Save changes and redraw</button>' +
        '<button type="button" data-render="" class="primary">&#127968; Render this plan (house exterior)</button></div>' : "") +
      '<p class="fine">Area about ' + Math.round(p.footprint.area_sqft) + " sq ft, overall " + fmt(p.footprint.width_ft) + " x " + fmt(p.footprint.depth_ft) +
      ". Cost about $" + (r.cost_usd == null ? "?" : r.cost_usd.toFixed(3)) + " (" + esc(r.model || "Grok") + ").</p>" +
      ((p.notes || []).length ? '<details><summary>How sizes were figured</summary><ul>' + p.notes.map(n => "<li>" + esc(n) + "</li>").join("") + "</ul></details>" : "") +
      ((p.unclear || []).length ? '<details><summary>Could not tell</summary><ul>' + p.unclear.map(n => "<li>" + esc(n) + "</li>").join("") + "</ul></details>" : "");
    box.innerHTML = h;
  }

  card.addEventListener("click", async e => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.id === "ppRedraw" && S.current) {
      const rooms = [...card.querySelectorAll(".pptable tr[data-id]")].map(tr => ({ id: tr.dataset.id,
        name: tr.querySelector('[data-k=name]').value, width: +tr.querySelector('[data-k=width]').value, depth: +tr.querySelector('[data-k=depth]').value }));
      b.disabled = true;
      try { S.current = await api("/v1/plan-photos/" + S.current.id, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ rooms }) });
        toast("Plan redrawn"); show(); } catch (er) { fail(er); b.disabled = false; }
    } else if (b.hasAttribute("data-render") && S.current) {
      try {
        const room = b.getAttribute("data-render");
        const sp = await api("/v1/plan-photos/" + S.current.id + "/render-spec" + (room ? "?room=" + encodeURIComponent(room) : ""));
        if (!window.RenderForm || !window.PhotoMode) { toast("Open the 3D render tab to use these sizes"); return; }
        window.PhotoMode.setMode("3d");
        const ok = window.RenderForm.apply(sp.scene_type, sp.options, sp.note, sp.job_id);
        toast(ok ? "Sizes copied into the 3D render form - check them, then Make Draft" + (sp.clamped.length ? " (" + sp.clamped.length + " size limited to the renderer's range)" : "")
                 : "The renderer isn't connected right now");
      } catch (er) { fail(er); }
    } else if (b.dataset.plan) {
      try { S.current = await api("/v1/plan-photos/" + b.dataset.plan); show(); $c("#ppResult").scrollIntoView({ behavior: "smooth" }); } catch (er) { fail(er); }
    }
  });

  async function refreshList() {
    const job = $c("#ppJob").value;
    if (!job) { $c("#ppList").innerHTML = ""; return; }
    try {
      const r = await api("/v1/plan-photos?job_id=" + encodeURIComponent(job));
      S.plans = r.plans || [];
      $c("#ppList").innerHTML = S.plans.length ? S.plans.map(x => '<button type="button" class="pmthumb" data-plan="' + x.id + '"' + (S.current && S.current.id === x.id ? ' aria-current="true"' : "") +
        '><img alt="" loading="lazy" src="' + x.png_url + '"><span>#' + x.id + " " + esc(x.name) + " - " + x.rooms + " rooms</span></button>").join("") : '<p class="fine">No plans yet.</p>';
    } catch (e) { $c("#ppList").innerHTML = ""; }
  }
  async function refresh() {
    syncJobs();
    if (!S.opts) { try { S.opts = await api("/v1/plan-photos/options"); } catch (e) { S.opts = null; } }
    $c("#ppInfo").textContent = S.opts ? (S.opts.available ? "Reads photos with Grok. " : "Grok isn't connected - add XAI_API_KEY in Railway. ") + S.opts.notes.join(" ") : "";
    $c("#ppGo").disabled = !mayMake();
    show(); refreshList();
  }
  window.PlanPhotos = { refresh, card };
  document.addEventListener("rnmode", e => { if (e.detail === "plan") refresh(); });
  if (sw && !sw.querySelector('[data-m="plan"]')) {
    const b = document.createElement("button");
    b.type = "button"; b.dataset.m = "plan"; b.setAttribute("aria-pressed", "false"); b.innerHTML = "&#128208; Plan from photos";
    sw.appendChild(b);
  }
  let saved = "3d"; try { saved = localStorage.getItem("co.rnmode") || "3d"; } catch (_) {}
  if (saved === "plan" && window.PhotoMode) setTimeout(() => window.PhotoMode.setMode("plan"), 0);
})();
