/* Contractor Ops v8.31.0: Photo mode in the Rendering tab. Upload a photo of a room or a house, type what you want (stage it,
   remodel it), pick colors, get the SAME space back. Edit by typing on the result, optional "Virtually staged" label, full
   resolution on request. Vanilla JS; uses app.js helpers ($, $$, esc, api, can, toast, fail). Kept in its own file - it adds a
   "3D render | Photo mode" switch to the top of the Rendering tab and its own card, and reads the job from #rnJob. */
"use strict";
(function () {
  const root = document.getElementById("tab-rendering");
  if (!root || typeof api !== "function") return;
  const P = { opts: null, edits: [], current: null, colors: [], timer: null, file: null, mode: "stage" };
  const jobSel = () => document.getElementById("rnJob");
  const mayMake = () => (typeof can !== "function") || can("renders.create");

  const css = document.createElement("style");
  css.textContent = [
    ".pmswitch{display:flex;gap:6px;margin:0 0 10px;flex-wrap:wrap}.pmswitch button{flex:1 1 140px;min-height:44px;border-radius:10px}",
    ".pmswitch button[aria-pressed=true]{background:var(--accent,#2b6cb0);color:#fff;border-color:transparent}",
    "#pmCard{max-width:100%;box-sizing:border-box;overflow-x:hidden}#pmCard *{box-sizing:border-box;max-width:100%}",
    ".pmgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}",
    ".pmfield{display:flex;flex-direction:column;gap:4px;margin:6px 0}.pmfield textarea,.pmfield select,.pmfield input{width:100%}",
    ".pmdrop{border:2px dashed #9aa5b1;border-radius:12px;padding:14px;text-align:center;cursor:pointer}",
    ".pmdrop img{max-height:220px;margin-top:8px;border-radius:8px}",
    ".pmcolors{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}.pmchip{display:inline-flex;align-items:center;gap:6px;padding:4px 8px;border-radius:16px;border:1px solid #ccd;background:#fff;font-size:.9em}",
    ".pmchip i{width:16px;height:16px;border-radius:50%;border:1px solid #0003;display:inline-block}",
    ".pmpair{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;margin-top:8px}.pmpair figure{margin:0}",
    ".pmpair img{width:100%;height:auto;border-radius:8px;display:block}.pmpair figcaption{font-size:.85em;opacity:.75;margin-top:2px}",
    ".pmacts{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0}.pmacts button{min-height:40px}",
    ".pmlist{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;margin-top:8px}",
    ".pmthumb{border:2px solid transparent;border-radius:8px;padding:0;background:none;text-align:left}.pmthumb[aria-current=true]{border-color:var(--accent,#2b6cb0)}",
    ".pmthumb img{width:100%;aspect-ratio:4/3;object-fit:cover;border-radius:6px;display:block}.pmthumb span{font-size:.8em;display:block;padding:2px 4px}",
    ".pmfixed{font-size:13px;color:#3b5b3b;background:#eef5ee;border-radius:8px;padding:5px 10px;margin:6px 0}",
    ".pmwarn{background:#fff4e5;border:1px solid #f0b46b;border-radius:8px;padding:6px 10px;margin:6px 0}"].join("");
  document.head.appendChild(css);

  // ---------- the switch + card
  const first = root.querySelector(".card");
  const sw = document.createElement("div");
  sw.className = "pmswitch"; sw.setAttribute("role", "group"); sw.setAttribute("aria-label", "Rendering mode");
  sw.innerHTML = '<button type="button" data-m="3d" aria-pressed="true">&#127968; 3D render</button>' +
                 '<button type="button" data-m="photo" aria-pressed="false">&#128247; Photo mode</button>';
  root.insertBefore(sw, root.firstChild);
  const card = document.createElement("div");
  card.className = "card"; card.id = "pmCard"; card.hidden = true;
  card.innerHTML =
    '<h2>&#128247; Photo mode</h2>' +
    '<p class="fine">Upload a photo of a room or a house, say what you want, pick colors, and get the same space back staged or remodeled. ' +
    'Walls, windows, doors, floors and the camera angle stay where the photo has them.</p>' +
    '<label class="pmfield"><span>Job / project</span><select id="pmJob" aria-label="Job"></select></label><p class="fine" id="pmJobNote"></p>' +
    '<div id="pmDrop" class="pmdrop" tabindex="0" role="button" aria-label="Choose a photo"><b>&#128206; Choose a photo or take one</b>' +
    '<span class="fine" style="display:block">JPG, PNG or WEBP, up to 20 MB</span>' +
    '<span class="pmacts" style="justify-content:center"><label class="btnlink">Choose photo<input type="file" id="pmFile" accept="image/jpeg,image/png,image/webp" hidden></label>' +
    '<label class="btnlink">&#128247; Take a photo<input type="file" id="pmCam" accept="image/*" capture="environment" hidden></label></span>' +
    '<div id="pmPreview"></div></div>' +
    '<div class="pmgrid"><label class="pmfield"><span>What to do</span><select id="pmMode"></select></label>' +
    '<label class="pmfield" id="pmRoomF"><span>Room</span><select id="pmRoom"></select></label>' +
    '<label class="pmfield"><span><input type="checkbox" id="pmLabel"> Add the "Virtually staged" label (many MLS rules require it)</span></label></div>' +
    '<label class="pmfield"><span>What you want - type your instructions</span><textarea id="pmText" rows="3" maxlength="1500"></textarea></label>' +
    '<label class="pmfield"><span>Things in the photo that must stay (filled in automatically from the photo - edit if needed)</span><input id="pmKeep" maxlength="300" autocomplete="off"></label>' +
    '<div class="pmgrid"><label class="pmfield"><span>Color for</span><select id="pmArea"></select></label>' +
    '<label class="pmfield"><span>Color</span><select id="pmColor"></select></label></div>' +
    '<div class="pmbrand"><input type="search" id="pmPaint" autocomplete="off" placeholder="Or a paint color: SW 7029, BM HC-172, Behr..." aria-label="Search paint brand colors">' +
    '<div class="pntres" id="pmPaintRes" role="listbox" hidden></div><small class="fine pntnote">Screen colors are close but not exact. Always check a real paint chip.</small></div>' +
    '<div class="pmacts"><button type="button" id="pmAddColor">+ Add color</button><span class="fine">Optional, up to 10.</span></div>' +
    '<div class="pmcolors" id="pmColors"></div>' +
    '<div class="pmacts"><button type="button" id="pmGo" class="primary big">Make picture</button><span class="fine" id="pmBusy" role="status"></span></div>' +
    '<div id="pmResult"></div><h3>Earlier photo edits for this job</h3><div id="pmList" class="pmlist"></div>' +
    '<p class="fine" id="pmModel"></p>';
  (first && first.parentNode === root ? root.insertBefore(card, first) : root.appendChild(card));
  const $c = sel => card.querySelector(sel);

  function setMode(m) {
    const photo = m === "photo";
    sw.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.m === m)));
    // v8.43.0: three modes - 3D render, Photo mode, Plan from photos (#ppCard, plan_photos.js)
    [...root.children].forEach(el => {
      if (el === sw) return;
      if (el === card) el.hidden = !photo;
      else if (el.id === "ppCard") el.hidden = m !== "plan";
      else el.hidden = m !== "3d";
    });
    try { localStorage.setItem("co.rnmode", m); } catch (_) {}
    if (photo) { ensureOpts().then(refresh); }
    else stopTimer();
    try { document.dispatchEvent(new CustomEvent("rnmode", { detail: m })); } catch (_) {}
  }
  sw.addEventListener("click", e => { const b = e.target.closest("button[data-m]"); if (b) setMode(b.dataset.m); });

  async function ensureOpts() {
    if (P.opts) return P.opts;
    try { P.opts = await api("/v1/photo-mode/options"); } catch (e) { fail(e); return null; }
    const o = P.opts;
    $c("#pmMode").innerHTML = o.modes.map(m => '<option value="' + esc(m.key) + '">' + esc(m.label) + "</option>").join("");
    $c("#pmColor").innerHTML = o.colors.map(c => '<option value="' + esc(c.hex) + '">' + esc(c.name) + "</option>").join("");
    $c("#pmModel").textContent = "Model: " + o.model + " (" + o.license + " license, commercial use allowed) on " + o.provider +
      ", about $" + o.price_per_image_usd.toFixed(2) + " per picture." + (o.configured ? "" : " NOT CONNECTED yet - ask the owner to add RUNPOD_API_KEY in Railway.");
    modeChanged();
    return o;
  }
  function modeChanged() {
    const o = P.opts; if (!o) return;
    const m = $c("#pmMode").value || "stage"; P.mode = m;
    const md = o.modes.find(x => x.key === m) || {};
    $c("#pmText").placeholder = md.placeholder || "";
    $c("#pmArea").innerHTML = (o.areas[m] || []).map(a => '<option>' + esc(a) + "</option>").join("");
    $c("#pmLabel").checked = m === "stage";
    const rooms = (o.rooms && o.rooms[m]) || [];
    $c("#pmRoom").innerHTML = rooms.map(r => "<option>" + esc(r) + "</option>").join("");
    $c("#pmRoomF").hidden = !rooms.length;
  }
  $c("#pmMode").addEventListener("change", modeChanged);

  function drawColors() {
    $c("#pmColors").innerHTML = P.colors.map((c, i) => '<span class="pmchip"><i style="background:' + esc(c.hex) + '"></i>' +
      esc(c.area) + ": " + esc(c.name) + ' <button type="button" class="linkish" data-rm="' + i + '" aria-label="Remove">&times;</button></span>').join("");
  }
  $c("#pmAddColor").addEventListener("click", () => {
    if (P.colors.length >= 10) return toast("Up to 10 colors", true);
    const sel = $c("#pmColor"), area = $c("#pmArea").value;
    P.colors = P.colors.filter(c => c.area !== area).concat([{ area, name: sel.options[sel.selectedIndex].text, hex: sel.value }]);
    drawColors();
  });
  // v8.67.0: paint brand colors (Sherwin-Williams, Benjamin Moore, Behr) for Photo mode
  let pmPaintList = [], pmPaintTimer = null;
  $c("#pmPaint").addEventListener("input", () => {
    const q = $c("#pmPaint").value.trim(), res = $c("#pmPaintRes");
    clearTimeout(pmPaintTimer);
    if (!q) { res.hidden = true; return; }
    pmPaintTimer = setTimeout(async () => {
      try {
        const r = await api("/v1/paint-colors?q=" + encodeURIComponent(q) + "&limit=12");
        pmPaintList = r.results || [];
        res.innerHTML = pmPaintList.length ? pmPaintList.map((c, i) => '<button type="button" role="option" class="pntopt" data-pi="' + i + '"><i class="swchip" style="background:' +
          esc(c.hex) + '"></i><span class="pntname">' + esc(c.name) + '</span><span class="pntcode">' + esc(c.short + " " + c.code) + "</span></button>").join("") :
          '<div class="pntmsg">' + esc(r.match && r.match.status === "not_found" ? r.match.message : "No matching paint color. Try a brand and number, like SW 7029.") + "</div>";
        res.hidden = false;
      } catch (e) { res.innerHTML = '<div class="pntmsg">Paint color search isn\'t available right now.</div>'; res.hidden = false; }
    }, 180);
  });
  $c("#pmPaintRes").addEventListener("click", e => {
    const b = e.target.closest(".pntopt"); if (!b) return;
    const c = pmPaintList[+b.dataset.pi]; if (!c) return;
    if (P.colors.length >= 10) return toast("Up to 10 colors", true);
    const area = $c("#pmArea").value;
    P.colors = P.colors.filter(x => x.area !== area).concat([{ area, name: c.label, hex: c.hex }]);
    drawColors();
    $c("#pmPaintRes").hidden = true; $c("#pmPaint").value = c.label;
  });
  $c("#pmColors").addEventListener("click", e => { const b = e.target.closest("[data-rm]"); if (b) { P.colors.splice(+b.dataset.rm, 1); drawColors(); } });

  function pick(f) {
    if (!f) return;
    P.file = f;
    const url = URL.createObjectURL(f);
    $c("#pmPreview").innerHTML = '<img alt="Your photo" src="' + url + '"><div class="fine">' + esc(f.name || "photo") + '</div><div class="fine" id="pmRead" role="status"></div>';
    readPhoto(f);
  }
  async function readPhoto(f) {
    const note = () => $c("#pmRead");
    if (note()) note().textContent = "Reading the photo for things that must stay...";
    const fd = new FormData(); fd.append("photo", f);
    let r; try { r = await api("/v1/photo-mode/analyze", { method: "POST", body: fd }); } catch (_) { if (note()) note().textContent = ""; return; }
    if (P.file !== f) return;
    if (!r || !r.available) { if (note()) note().textContent = ""; return; }
    const keepEl = $c("#pmKeep");
    if (r.keep && (!keepEl.value.trim() || keepEl.dataset.auto === "1")) { keepEl.value = r.keep; keepEl.dataset.auto = "1"; }
    const modeSel = $c("#pmMode");
    if (r.scene === "exterior" && modeSel.value !== "exterior") { modeSel.value = "exterior"; modeChanged(); }
    else if (r.scene === "interior" && modeSel.value === "exterior") { modeSel.value = "stage"; modeChanged(); }
    const rs = $c("#pmRoom");
    if (r.room && [...rs.options].some(o => o.value === r.room)) rs.value = r.room;
    const n = (r.openings || []).length;
    if (note()) note().textContent = (r.keep ? "Must stay: " + r.keep + ". " : "No fixed features found besides walls, windows and floor. ") +
      (n ? n + " window(s) / door(s) found - the app checks they stay." : "");
  }
  ["#pmFile", "#pmCam"].forEach(id => $c(id).addEventListener("change", e => pick(e.target.files[0])));
  const drop = $c("#pmDrop");
  drop.addEventListener("dragover", e => { e.preventDefault(); });
  drop.addEventListener("drop", e => { e.preventDefault(); pick(e.dataTransfer.files[0]); });
  drop.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $c("#pmFile").click(); } });

  function fillJob() {
    const src = jobSel(), dst = $c("#pmJob");
    if (!src) return;
    if (dst.innerHTML !== src.innerHTML) dst.innerHTML = src.innerHTML;
    dst.value = src.value;
  }
  $c("#pmJob").addEventListener("change", () => {
    const src = jobSel(); if (src) { src.value = $c("#pmJob").value; src.dispatchEvent(new Event("change", { bubbles: true })); }
  });
  function jobId() { const s = $c("#pmJob"); return s && s.value ? s.value : ""; }

  $c("#pmGo").addEventListener("click", async () => {
    if (!mayMake()) return toast("Your login can look at pictures but not make them", true);
    if (!jobId()) return toast("Pick the job or project first", true);
    if (!P.file) return toast("Choose a photo first", true);
    const fd = new FormData();
    fd.append("job_id", jobId()); fd.append("photo", P.file); fd.append("mode", $c("#pmMode").value);
    fd.append("instructions", $c("#pmText").value.trim()); fd.append("colors", JSON.stringify(P.colors));
    fd.append("label", $c("#pmLabel").checked ? "1" : "0");
    if (!$c("#pmRoomF").hidden) fd.append("room", $c("#pmRoom").value);
    fd.append("keep", $c("#pmKeep").value.trim());
    const btn = $c("#pmGo");
    if (btn.disabled || P.starting) return;          // round 8: ignore a second click while the picture is being started
    P.starting = true;
    if (!P.requestId) P.requestId = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2);
    fd.append("request_id", P.requestId);            // a retry of this same start returns the same edit instead of a second one
    btn.disabled = true; $c("#pmBusy").textContent = "Sending...";
    try { const e = await api("/v1/photo-mode/edits", { method: "POST", body: fd }); P.current = e.id; P.requestId = null; await refresh(); }
    catch (e) { fail(e); } finally { P.starting = false; btn.disabled = false; $c("#pmBusy").textContent = ""; }
  });

  const STATUS = { queued: "Waiting in line", running: "Working on it (about 10-30 seconds)", succeeded: "Done", failed: "Failed" };
  function stopTimer() { if (P.timer) { clearTimeout(P.timer); P.timer = null; } }

  async function refresh() {
    stopTimer();
    fillJob();
    const j = jobId();
    $c("#pmJobNote").textContent = j ? "" : "Pick the job or project - photo edits are saved to it. To start a new project, use + New project in 3D render view.";
    if (!j) { $c("#pmList").innerHTML = ""; $c("#pmResult").innerHTML = ""; return; }
    let res; try { res = await api("/v1/photo-mode/edits?job_id=" + encodeURIComponent(j)); } catch (e) { return fail(e); }
    P.edits = res.edits || [];
    if (!P.current || !P.edits.some(e => e.id === P.current)) P.current = P.edits.length ? P.edits[0].id : null;
    drawList(); drawCurrent();
    if (res.pending && !card.hidden) P.timer = setTimeout(refresh, 4000);
  }

  function drawList() {
    $c("#pmList").innerHTML = P.edits.map((e, i) => '<button type="button" class="pmthumb" data-id="' + e.id + '" aria-current="' + (e.id === P.current) + '">' +
      (e.image_url ? '<img loading="lazy" alt="" src="' + e.image_url + '?label=0">' : '<img alt="" src="' + e.before_url + '">') +
      "<span>#" + (P.edits.length - i) + " " + esc(e.stage === "full" ? "Full res" : e.parent_id ? "Edit" : e.mode_label.split(" (")[0]) + " - " + esc(STATUS[e.status] || e.status) + "</span></button>").join("");
  }
  $c("#pmList").addEventListener("click", e => { const b = e.target.closest("[data-id]"); if (b) { P.current = +b.dataset.id; drawList(); drawCurrent(); } });

  function drawCurrent() {
    const e = P.edits.find(x => x.id === P.current), box = $c("#pmResult");
    if (!e) { box.innerHTML = ""; return; }
    const t = Date.now();
    let h = "<h3>" + esc(e.mode_label) + (e.stage === "full" ? " - full resolution" : "") + "</h3><p class='fine'>" + esc(e.instructions || "") + "</p>";
    if (e.status === "failed") h += '<p class="pmwarn">' + esc(e.error || "Failed") + "</p>";
    else if (e.status !== "succeeded") h += '<p class="fine">' + esc(STATUS[e.status] || e.status) + "...</p>";
    h += '<div class="pmpair"><figure><img alt="Before" src="' + e.before_url + '"><figcaption>Before (your photo)</figcaption></figure>';
    if (e.image_url) h += '<figure><img alt="After" src="' + e.image_url + "?t=" + t + '"><figcaption>After - ' + e.width + "x" + e.height +
      (e.cost_usd != null ? " - $" + e.cost_usd.toFixed(2) : "") + "</figcaption></figure>";
    h += "</div>";
    if (e.status === "succeeded") {
      if (e.issues && e.issues.length) h += '<p class="pmwarn">Check this one: ' + esc(e.issues.join("; ")) + (e.attempts > 1 ? " (tried " + e.attempts + " times and kept the best)" : "") + ".</p>";
      if (e.pipeline && e.pipeline.note) h += '<p class="pmfixed">' + esc(e.pipeline.note) + '</p>';
      if (e.opening_warning || (e.issues || []).some(i => i.indexOf("may have changed") >= 0)) {
        const idx = P.edits.findIndex(x => x.id === e.id);
        const prev = P.edits.slice(idx + 1).find(x => x.status === "succeeded" && x.image_url && (x.root_id || x.id) === (e.root_id || e.id))
          || P.edits.slice(idx + 1).find(x => x.status === "succeeded" && x.image_url);
        h += '<p class="pmacts pmearlier">' + (prev
          ? '<button type="button" class="btnlink" id="pmEarlier" data-id="' + prev.id + '">Use earlier draft</button>'
          : '<a class="btnlink" id="pmEarlier" href="' + e.before_url + '" target="_blank" rel="noopener">Use earlier draft (your original photo)</a>') + '</p>';
      }
      else if (e.structure_ok === false) h += '<p class="pmwarn">Check this one: the camera view or the room may have shifted (structure check ' + e.structure_score + "). Try again, or describe the change more simply.</p>";
      h += '<div class="pmacts"><label class="pmlabrow"><input type="checkbox" id="pmLab"' + (e.label ? " checked" : "") + "> " + esc(e.label_text) + ' label</label>' +
        '<a class="btnlink" href="' + e.image_url + '?download=1">Download</a>' +
        (mayMake() ? '<button type="button" id="pmSave">' + (e.photo_id ? "Saved to Job Photos" : "Save to Job Photos") + "</button>" : "") +
        (mayMake() && e.stage === "draft" ? '<button type="button" id="pmFull">Make full resolution (sharper copy of this picture)</button>' : "") +
        (mayMake() ? '<button type="button" id="pmDel">Remove</button>' : "") + "</div>";
      if (mayMake() && e.stage === "draft") h += '<label class="pmfield"><span>Change something - type it (e.g. "make the sofa navy", "remove the plant")</span>' +
        '<textarea id="pmRev" rows="2" maxlength="1500"></textarea></label><div class="pmacts"><button type="button" class="primary" id="pmRevGo">Make this change</button></div>';
    }
    box.innerHTML = h;
    const eb = box.querySelector("button#pmEarlier");
    if (eb) eb.addEventListener("click", () => { P.current = +eb.dataset.id; drawList(); drawCurrent(); });
    const on = (id, fn) => { const el = box.querySelector(id); if (el) el.addEventListener(id === "#pmLab" ? "change" : "click", fn); };
    on("#pmLab", async ev => { try { await api("/v1/photo-mode/edits/" + e.id, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ label: ev.target.checked }) }); await refresh(); } catch (x) { fail(x); } });
    on("#pmSave", async () => { try { await api("/v1/photo-mode/edits/" + e.id + "/save", { method: "POST" }); toast("Saved to Job Photos"); await refresh(); } catch (x) { fail(x); } });
    on("#pmFull", async () => { try { const n = await api("/v1/photo-mode/edits/" + e.id + "/full", { method: "POST" }); P.current = n.id; await refresh(); } catch (x) { fail(x); } });
    on("#pmDel", async () => { if (!confirm("Remove this picture from the list?")) return; try { await api("/v1/photo-mode/edits/" + e.id, { method: "DELETE" }); P.current = null; await refresh(); } catch (x) { fail(x); } });
    on("#pmRevGo", async () => {
      const txt = (box.querySelector("#pmRev").value || "").trim(); if (!txt) return toast("Type the change first", true);
      try { const n = await api("/v1/photo-mode/edits/" + e.id + "/revise", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ changes: txt }) }); P.current = n.id; await refresh(); } catch (x) { fail(x); }
    });
  }

  document.addEventListener("change", ev => { if (ev.target && ev.target.id === "rnJob" && !card.hidden) { P.current = null; refresh(); } });
  let saved = "3d"; try { saved = localStorage.getItem("co.rnmode") || "3d"; } catch (_) {}
  if (saved === "photo") setTimeout(() => setMode("photo"), 0);
  window.PhotoMode = { setMode, refresh };
})();
