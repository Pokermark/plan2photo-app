/* Contractor Ops v8.19.0 (Phase 35), v8.25.0 / v8.26.1 (Phase 38): Rendering tab. Vanilla JS; uses app.js helpers ($, $$, esc, api, S, can, toast, fail).
   No AI needed: pick the job and options (the dropdowns come from the render service's own presets), Make Draft (fast,
   1280x720), look at it, then Approve & make Final (1920x1080). A final only ever runs from a finished, approved draft -
   the server enforces it. While anything is rendering the tab checks every few seconds. */
"use strict";
(function () {
  const root = $("#tab-rendering");
  if (!root) return;
  const R = { opts: null, renders: [], current: null, timer: null, loading: false, cleared: false, afterNew: null, revText: "", revFile: null, revInfo: null, scheme: "", style: "", kind: "", aiScheme: null };
  const jobSel = $("#rnJob"), sceneSel = $("#rnScene"), fieldsBox = $("#rnFields"), draftBtn = $("#rnDraft");
  const ACT = { "render.draft": "Draft started", "render.approve": "Draft approved", "render.final": "Final started",
                "render.done": "Finished", "render.discarded": "Draft discarded", "render.revise": "Draft revised", "render.deleted": "Final deleted", "render.failed": "Failed", "render.saved": "Saved to Job Photos" };
  const STATUS = { queued: "Waiting in line", running: "Rendering now", succeeded: "Done", failed: "Failed" };
  const when = iso => { try { return new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }); } catch (_) { return iso || ""; } };
  const secs = s => (s == null ? "" : s < 90 ? Math.round(s) + " s" : (s / 60).toFixed(1) + " min");
  const visible = () => root.classList.contains("active") || root.offsetParent !== null;
  const mayMake = () => can("renders.create");
  function p2pShareTools(label, url) {
    if (!window.P2PShare || typeof window.P2PShare.buttonHtml !== "function" || !url) return "";
    return '<span class="p2p-card-tools">' + window.P2PShare.buttonHtml({ title: label || "Render", url: url, media: url }) + "</span>";
  }

  const isTester = () => !!(S.me && S.me.role === "tester");
  function fillJobs() {
    if (isTester()) {                                   /* v8.30.0: testers see ONLY their own projects - never company jobs */
      const keepT = jobSel.value || "";
      jobSel.innerHTML = '<option value="">Pick your project...</option>' + (S.jobs || []).map(j => '<option value="' + j.id + '">' + esc(j.name) + "</option>").join("");
      if (keepT && [...jobSel.options].some(o => o.value === keepT)) jobSel.value = keepT;
      else if ((S.jobs || []).length) jobSel.value = String(S.jobs[0].id);
      if (typeof syncJobType === "function") syncJobType();
      return;
    }
    const keep = jobSel.value || localStorage.getItem("co.rnjob") || (S.jobId ? String(S.jobId) : "");
    const active = (S.jobs || []).filter(j => j.status !== "completed"), rest = (S.jobs || []).filter(j => j.status === "completed");
    const opt = j => '<option value="' + j.id + '">' + esc(j.job_number) + " - " + esc(j.name) + "</option>";
    jobSel.innerHTML = '<option value="">Pick the job...</option>' + active.map(opt).join("") + (rest.length ? '<optgroup label="Completed">' + rest.map(opt).join("") + "</optgroup>" : "");
    if (keep && [...jobSel.options].some(o => o.value === keep)) jobSel.value = keep;
    syncJobType();
  }

  function scene() { return ((R.opts && R.opts.scenes) || []).find(s => s.key === sceneSel.value); }

  /* v8.26.1: color / material swatch picker. A real (hidden) <select data-f> keeps the value so collect() and the tests still work;
     the visible control is a button that opens an inline chip grid (role=listbox) - big touch targets for a phone, arrow keys /
     Home / End / Enter / Escape on a desktop. Swatches come from the render service's own hex (or thumbnail image); the server
     falls back to a name -> hex table. */
  const HEXRE = /^#[0-9A-Fa-f]{3,8}$/, IMGRE = /^(https?:\/\/|data:image\/(png|jpeg|webp|gif);base64,|\/)[^\s"'<>()]+$/;
  function chip(o) {
    const img = o && typeof o.swatch === "string" && IMGRE.test(o.swatch), hx = o && typeof o.hex === "string" && HEXRE.test(o.hex);
    const st = img ? "background-image:url(" + o.swatch + ");background-size:cover" : hx ? "background:" + o.hex : "";
    return '<i class="swchip' + (st ? "" : " none") + '" aria-hidden="true"' + (st ? ' style="' + esc(st) + '"' : "") + "></i>";
  }
  function swatchField(f, opts, cur) {
    const sel = opts.find(o => String(o.value) === String(cur)) || opts[0] || { value: "", label: "" };
    const id = "sw-" + f.name;
    return '<div class="swpick" data-sw="' + f.name + '"><select data-f="' + f.name + '" class="swnative" hidden tabindex="-1" aria-hidden="true">' +
      opts.map(o => '<option value="' + esc(o.value == null ? "" : String(o.value)) + '"' + (o === sel ? " selected" : "") + ">" + esc(o.label) + "</option>").join("") + "</select>" +
      '<button type="button" class="swbtn" id="' + id + '" aria-haspopup="listbox" aria-expanded="false" aria-labelledby="' + id + "-l " + id + '">' + chip(sel) +
      '<span class="swlabel">' + esc(sel.label) + '</span><span class="swcaret" aria-hidden="true">&#9662;</span></button>' +
      '<div class="swlist" role="listbox" aria-labelledby="' + id + '-l" hidden>' + opts.map(o =>
        '<button type="button" role="option" class="swopt" tabindex="-1" data-v="' + esc(o.value == null ? "" : String(o.value)) + '" aria-selected="' + (o === sel) + '">' + chip(o) +
        '<span class="swlabel">' + esc(o.label) + "</span></button>").join("") + "</div></div>";
  }
  function swClose(box, focus) {
    const l = $(".swlist", box), b = $(".swbtn", box);
    l.hidden = true; b.setAttribute("aria-expanded", "false"); if (focus) b.focus();
  }
  function swOpen(box) {
    $$(".swpick").forEach(x => { if (x !== box) swClose(x); });
    const l = $(".swlist", box), b = $(".swbtn", box);
    l.hidden = false; b.setAttribute("aria-expanded", "true");
    const cur = $('.swopt[aria-selected="true"]', l) || $(".swopt", l); if (cur) { cur.tabIndex = 0; cur.focus({ preventScroll: true }); cur.scrollIntoView({ block: "nearest", inline: "nearest" }); resetSideScroll(); }
  }
  function swChoose(box, btn) {
    const sel = $(".swnative", box), v = btn.dataset.v;
    sel.value = v;
    $$(".swopt", box).forEach(x => x.setAttribute("aria-selected", String(x === btn)));
    $(".swbtn", box).innerHTML = btn.querySelector(".swchip").outerHTML + '<span class="swlabel">' + btn.querySelector(".swlabel").innerHTML + '</span><span class="swcaret" aria-hidden="true">&#9662;</span>';
    sel.dispatchEvent(new Event("change", { bubbles: true }));
    swClose(box, true);
  }
  fieldsBox.addEventListener("click", ev => {
    const box = ev.target.closest(".swpick"); if (!box) return;
    const o = ev.target.closest(".swopt");
    if (o) swChoose(box, o);
    else if (ev.target.closest(".swbtn")) ($(".swlist", box).hidden ? swOpen(box) : swClose(box));
  });
  fieldsBox.addEventListener("keydown", ev => {
    const box = ev.target.closest(".swpick"); if (!box) return;
    const opts = $$(".swopt", box), i = opts.indexOf(document.activeElement);
    if (ev.target.closest(".swbtn") && ["ArrowDown", "ArrowUp"].includes(ev.key)) { ev.preventDefault(); swOpen(box); return; }
    if (i < 0) return;
    const go = n => { ev.preventDefault(); opts.forEach(x => (x.tabIndex = -1)); opts[n].tabIndex = 0; opts[n].focus({ preventScroll: true }); opts[n].scrollIntoView({ block: "nearest", inline: "nearest" }); resetSideScroll(); };
    if (ev.key === "ArrowDown" || ev.key === "ArrowRight") go(Math.min(opts.length - 1, i + 1));
    else if (ev.key === "ArrowUp" || ev.key === "ArrowLeft") go(Math.max(0, i - 1));
    else if (ev.key === "Home") go(0);
    else if (ev.key === "End") go(opts.length - 1);
    else if (ev.key === "Escape") { ev.preventDefault(); swClose(box, true); }
    else if (ev.key === "Tab") swClose(box);
  });
  document.addEventListener("click", ev => { if (!ev.target.closest(".swpick")) $$(".swpick").forEach(x => swClose(x)); });

  /* v8.26.1: Color scheme picker - palette cards (name + swatch strip), filter by style; tapping one fills every color field of the
     scene at once, and each color can still be changed below. Palettes come from the render service's presets when it has them,
     otherwise the app's built-in list (sc.schemes). "Suggest from a photo" asks the AI to propose colors for a picture. */
  const KINDS = { harmonious: "Harmonious", complementary: "Complementary", contrasting: "Contrasting", monochrome: "Monochrome" };
  const STYLES = { coastal: "Coastal", warm: "Warm", modern: "Modern", farmhouse: "Farmhouse", traditional: "Traditional" };
  function schemesFor(sc) { return (R.aiScheme && R.aiScheme.scene === sc.key ? [R.aiScheme.card] : []).concat(sc.schemes || []); }
  function schemeBox(sc) {
    const all = schemesFor(sc);
    if (!all.length) return "";
    const styles = [...new Set(all.map(x => x.style).filter(Boolean))];
    const kinds = [...new Set(all.map(x => x.scheme).filter(Boolean))];
    const shown = all.filter(x => (!R.style || (x.styles || [x.style]).includes(R.style) || x.style === R.style || x.key === "ai-photo") && (!R.kind || x.scheme === R.kind || x.key === "ai-photo"));
    return '<fieldset class="rnset rnschemes"><legend>Color scheme</legend>' +
      '<p class="fine">Pick a scheme to fill every color at once. You can still change any single color below.</p>' +
      '<div class="rnstyles" role="group" aria-label="Filter by style"><button type="button" class="rnstyle" data-style="" aria-pressed="' + (!R.style) + '">All</button>' +
      styles.map(x => '<button type="button" class="rnstyle" data-style="' + esc(x) + '" aria-pressed="' + (R.style === x) + '">' + esc(STYLES[x] || x.replace(/_/g, " ")) + "</button>").join("") + "</div>" +
      (kinds.length ? '<div class="rnstyles" role="group" aria-label="Filter by color scheme type"><button type="button" class="rnkind" data-kind="" aria-pressed="' + (!R.kind) + '">All schemes</button>' +
        kinds.map(x => '<button type="button" class="rnkind" data-kind="' + esc(x) + '" aria-pressed="' + (R.kind === x) + '">' + esc(KINDS[x] || x) + "</button>").join("") + "</div>" : "") +
      '<div class="rnschemegrid" role="group" aria-label="Color schemes">' + shown.map(x =>
        '<button type="button" class="rnscheme" data-scheme="' + esc(x.key) + '" aria-pressed="' + (R.scheme === x.key) + '"><span class="rnstrip" aria-hidden="true">' +
        x.swatches.map(h => '<i style="background:' + esc(HEXRE.test(h) ? h : "transparent") + '"></i>').join("") + '</span><span class="rnsname">' + esc(x.label) + "</span>" +
        (x.scheme || x.style ? '<span class="fine">' + esc([x.scheme ? (KINDS[x.scheme] || x.scheme) : "", x.style ? (STYLES[x.style] || x.style.replace(/_/g, " ")) : ""].filter(Boolean).join(" · ")) + "</span>" : "") + "</button>").join("") +
      (shown.length ? "" : '<p class="fine">No palettes match these filters.</p>') + "</div>" +
      '<div class="rnacts"><label class="btnlink">&#128247; Suggest colors from a photo<input type="file" id="rnSuggestFile" accept="image/*" hidden></label>' +
      '<span class="fine" id="rnSuggestBusy" role="status"></span></div><div id="rnSuggestOut"></div></fieldset>';
  }
  fieldsBox.addEventListener("click", ev => {
    const st = ev.target.closest(".rnstyle"), kd = ev.target.closest(".rnkind"), cd = ev.target.closest(".rnscheme");
    if (st) { R.style = st.dataset.style; renderFields(collect()); return; }
    if (kd) { R.kind = kd.dataset.kind; renderFields(collect()); return; }
    if (!cd) return;
    const sc = scene(), x = sc && schemesFor(sc).find(y => y.key === cd.dataset.scheme);
    if (!x) return;
    R.scheme = x.key; renderFields(Object.assign({}, collect(), x.values));
  });
  fieldsBox.addEventListener("change", async ev => {
    if (ev.target.id !== "rnSuggestFile") return;
    const f = ev.target.files[0]; ev.target.value = "";
    if (!f) return;
    if (!jobSel.value) { openNew("Name the project first - then your photo is read.", null); return; }
    $("#rnSuggestBusy").textContent = "Reading the photo...";
    try {
      const fd = new FormData(); fd.append("job_id", jobSel.value); fd.append("scene_type", sceneSel.value); fd.append("suggest_colors", "1"); fd.append("lang", lang());
      fd.append("instructions", "Suggest a color scheme that suits this"); fd.append("files", f, f.name);
      const res = await api("/v1/renders/reference", { method: "POST", body: fd });
      const sc = scene(), vals = {};
      const colorNames = new Set((sc ? sc.fields : []).filter(g => g.kind === "color" || /^roof_/.test(g.name)).map(g => g.name));
      Object.keys(res.options || {}).forEach(k => { if (colorNames.has(k)) vals[k] = res.options[k]; });
      if (!Object.keys(vals).length) { toast("The AI could not suggest colors from that photo"); return; }
      R.aiScheme = { scene: sceneSel.value, card: { key: "ai-photo", label: "Suggested from your photo", style: "", swatches: Object.values(vals).filter(v => HEXRE.test(String(v))).slice(0, 6), values: vals, source: "ai" } };
      R.scheme = "ai-photo"; renderFields(Object.assign({}, collect(), vals));
      const note = $("#rnSuggestOut"); if (note) note.innerHTML = '<div class="rnrefcard">' + list("Why these colors", res.read) + list("Guessed - check these", res.guessed) + '<p class="fine">Saved to Job Photos. Change any color below, then Make Draft.</p></div>';
    } catch (e) { fail(e); }
    const b = $("#rnSuggestBusy"); if (b) b.textContent = "";
  });

  function renderFields(values) {
    R.paint = {};                                                                 // v8.67.0
    if (values && values._paint && typeof values._paint === "object") Object.keys(values._paint).forEach(k => {
      if (typeof values[k] === "string" && /^#[0-9A-Fa-f]{6}$/.test(values[k])) R.paint[k] = { hex: values[k], label: String(values._paint[k]) };
    });
    const sc = scene();
    $("#rnSceneDesc").textContent = sc ? sc.description : "";
    if (!sc) { fieldsBox.innerHTML = ""; return; }
    const groups = {};
    sc.fields.forEach(f => (groups[f.group] = groups[f.group] || []).push(f));
    fieldsBox.innerHTML = schemeBox(sc) + Object.keys(groups).map(g => '<fieldset class="rnset"><legend>' + esc(g) + '</legend><div class="rngrid">' +
      groups[g].map(f => {
        let cur = values && f.name in values ? values[f.name] : f.default;
        let input, wrap = "label";
        const withSw = (f.kind === "color" || f.kind === "select") && (f.options || []).some(o => o.hex || o.swatch);
        if (withSw) {
          const opts = (f.options || []).slice();
          if (cur && HEXRE.test(String(cur)) && !opts.some(o => String(o.value) === String(cur))) {       // a scheme's hex that is a named color: show its name
            const same = opts.find(o => o.hex && String(o.hex).toUpperCase() === String(cur).toUpperCase());
            if (same) cur = same.value;
          }
          const paintLab = values && values._paint && typeof values._paint === "object" ? values._paint[f.name] : null;   // v8.67.0
          if (cur && !opts.some(o => String(o.value) === String(cur))) {
            const card = R.scheme && schemesFor(sc).find(y => y.key === R.scheme);          // v8.26.1: a palette's own color name
            const nm = paintLab || (card && card.labels && card.labels[f.name]);
            opts.unshift({ value: cur, label: nm ? nm + " (" + String(cur) + ")" : String(cur), hex: HEXRE.test(String(cur)) ? String(cur) : null });
          }
          input = swatchField(f, opts, cur); wrap = "div";
        } else if (f.kind === "number") {
          input = '<input type="number" data-f="' + f.name + '" value="' + esc(cur == null ? "" : cur) + '"' + (f.min != null ? ' min="' + f.min + '"' : "") +
            (f.max != null ? ' max="' + f.max + '"' : "") + ' step="' + (f.step || 1) + '" inputmode="decimal">';
        } else {
          const opts = (f.options || []).slice();
          const paintLab2 = values && values._paint && typeof values._paint === "object" ? values._paint[f.name] : null;   // v8.67.0
          if (f.kind === "color" && cur && !opts.some(o => o.value === cur)) opts.unshift({ value: cur, label: paintLab2 ? paintLab2 + " (" + String(cur) + ")" : String(cur) });
          input = '<select data-f="' + f.name + '">' + opts.map(o => '<option value="' + esc(o.value == null ? "" : String(o.value)) + '"' +
            (String(o.value) === String(cur) || (o.value == null && cur == null) ? " selected" : "") + ">" + esc(o.label) + "</option>").join("") + "</select>";
          if (f.kind === "color") input += paintSearch(f.name);
        }
        if (withSw && f.kind === "color") input += paintSearch(f.name);
        return "<" + wrap + ' class="rnfield" title="' + esc(f.help || "") + '"><span' + (withSw ? ' id="sw-' + f.name + '-l"' : "") + ">" + esc(f.label) + "</span>" + input +
          (f.kind === "number" && f.min != null && f.name !== "seed" ? '<small class="fine">' + f.min + " - " + f.max + "</small>" : "") + "</" + wrap + ">";
      }).join("") + "</div></fieldset>").join("");
  }

  // v8.43.0: Plan from photos -> "Render this plan" fills this form (scene + sizes + note) for the user to check and Make Draft
  window.RenderForm = {
    apply(sceneKey, values, note, jobId) {
      if (jobId && [...jobSel.options].some(o => o.value === String(jobId)) && jobSel.value !== String(jobId)) { jobSel.value = String(jobId); jobSel.dispatchEvent(new Event("change")); }
      if (![...sceneSel.options].some(o => o.value === sceneKey)) return false;
      sceneSel.value = sceneKey; renderFields(values || {});
      const n = $("#rnNoteIn"); if (n && note) n.value = String(note).slice(0, 300);
      root.scrollIntoView({ behavior: "smooth", block: "start" });
      return true;
    }
  };

  function collect() {
    const out = {};
    $$("[data-f]", fieldsBox).forEach(el => { if (el.value !== "") out[el.dataset.f] = el.value; });
    const paint = {};                                                            // v8.67.0: brand labels of picked paint colors
    Object.keys(R.paint || {}).forEach(k => { const pl = R.paint[k]; if (pl && out[k] && String(out[k]).toUpperCase() === pl.hex.toUpperCase()) paint[k] = pl.label; });
    if (Object.keys(paint).length) out._paint = paint;
    return out;
  }

  /* v8.67.0: paint brand color search (Sherwin-Williams, Benjamin Moore, Behr) under every color field. Type a brand and a
     number or name ("SW 7029", "Sherwin-Williams Agreeable Gray", "BM HC-172"); pick a result to use that color. The list is
     the app's own static copy (/v1/paint-colors); nothing calls a paint company's site. */
  const PAINT_NOTE = "Screen colors are close but not exact. Always check a real paint chip.";
  function paintSearch(name) {
    return '<div class="pntbox" data-pnt="' + esc(name) + '"><input type="search" class="pntin" autocomplete="off" placeholder="Paint color: SW 7029, BM HC-172, Behr..." aria-label="Search paint brand colors for ' + esc(name.replace(/_/g, " ")) + '">' +
      '<div class="pntres" role="listbox" hidden></div><div class="pntpicked" hidden></div><small class="fine pntnote">' + PAINT_NOTE + "</small></div>";
  }
  function paintRow(c, i) {
    return '<button type="button" role="option" class="pntopt" data-i="' + i + '"><i class="swchip" style="background:' + esc(c.hex) + '"></i>' +
      '<span class="pntname">' + esc(c.name) + '</span><span class="pntcode">' + esc(c.short + " " + c.code) + '</span></button>';
  }
  function paintShow(box, list, msg) {
    const res = $(".pntres", box);
    box._list = list || [];
    res.innerHTML = (list && list.length ? list.map(paintRow).join("") : '<div class="pntmsg">' + esc(msg || "No matching paint color.") + "</div>");
    res.hidden = false;
  }
  function paintPick(box, c) {
    const name = box.dataset.pnt, fld = fieldsBox.querySelector('[data-f="' + name + '"]');
    if (!fld || !c) return;
    R.paint = R.paint || {}; R.paint[name] = { hex: c.hex, label: c.label };
    const text = c.label + " (" + c.hex + ")";
    if (fld.tagName === "SELECT") {
      let o = [...fld.options].find(x => String(x.value).toUpperCase() === c.hex.toUpperCase());
      if (!o) { o = new Option(text, c.hex); fld.insertBefore(o, fld.firstChild); }
      else o.textContent = text;
      fld.value = o.value;
      const sw = fld.closest(".swpick");
      if (sw) {
        let b = [...sw.querySelectorAll(".swopt")].find(x => String(x.dataset.v).toUpperCase() === c.hex.toUpperCase());
        if (!b) {
          b = document.createElement("button"); b.type = "button"; b.setAttribute("role", "option"); b.className = "swopt"; b.tabIndex = -1;
          b.dataset.v = c.hex; $(".swlist", sw).insertBefore(b, $(".swlist", sw).firstChild);
        }
        b.innerHTML = '<i class="swchip" style="background:' + esc(c.hex) + '" aria-hidden="true"></i><span class="swlabel">' + esc(text) + "</span>";
        sw.querySelectorAll(".swopt").forEach(x => x.setAttribute("aria-selected", String(x === b)));
        $(".swbtn", sw).innerHTML = b.querySelector(".swchip").outerHTML + '<span class="swlabel">' + esc(text) + '</span><span class="swcaret" aria-hidden="true">&#9662;</span>';
      }
    }
    fld.dispatchEvent(new Event("change", { bubbles: true }));
    const pk = $(".pntpicked", box);
    pk.innerHTML = '<i class="swchip" style="background:' + esc(c.hex) + '"></i><span>' + esc(c.label) + " (" + esc(c.hex) + ")</span>";
    pk.hidden = false;
    $(".pntin", box).value = c.label;
    $(".pntres", box).hidden = true;
  }
  let pntTimer = null;
  fieldsBox.addEventListener("input", ev => {
    const inp = ev.target.closest(".pntin"); if (!inp) return;
    const box = inp.closest(".pntbox"), q = inp.value.trim();
    clearTimeout(pntTimer);
    if (!q) { $(".pntres", box).hidden = true; return; }
    pntTimer = setTimeout(async () => {
      try {
        const r = await api("/v1/paint-colors?q=" + encodeURIComponent(q) + "&limit=12");
        if (inp.value.trim() !== q) return;
        const mt = r.match;
        paintShow(box, r.results, mt && mt.status === "not_found" ? mt.message : "No matching paint color. Try a brand and number, like SW 7029.");
      } catch (e) { paintShow(box, [], "Paint color search isn't available right now."); }
    }, 180);
  });
  fieldsBox.addEventListener("keydown", ev => {
    const inp = ev.target.closest(".pntin"); if (!inp) return;
    const box = inp.closest(".pntbox");
    if (ev.key === "Enter") { ev.preventDefault(); const b = $(".pntopt", box); if (b) paintPick(box, box._list[+b.dataset.i]); }
    else if (ev.key === "Escape") $(".pntres", box).hidden = true;
    else if (ev.key === "ArrowDown") { ev.preventDefault(); const b = $(".pntopt", box); if (b) b.focus(); }
  });
  fieldsBox.addEventListener("click", ev => {
    const o = ev.target.closest(".pntopt");
    if (o) { const box = o.closest(".pntbox"); paintPick(box, box._list[+o.dataset.i]); return; }
    const sw = ev.target.closest(".swopt, .swbtn");
    if (ev.target.closest(".swopt")) {                                            // a normal swatch replaces a paint pick
      const pick = ev.target.closest(".swpick"), f = pick && pick.dataset.sw;
      if (f && R.paint) delete R.paint[f];
    }
  });
  fieldsBox.addEventListener("change", ev => {
    const f = ev.target.dataset && ev.target.dataset.f;
    if (f && R.paint && R.paint[f] && String(ev.target.value).toUpperCase() !== R.paint[f].hex.toUpperCase()) delete R.paint[f];
  });

  async function loadOptions() {
    try { R.opts = await api("/v1/renders/options"); } catch (e) { R.opts = { ok: false, message: e.message, scenes: [], not_supported: [] }; }
    const o = R.opts, note = $("#rnNote");
    note.hidden = !!o.ok; note.textContent = o.ok ? "" : o.message;
    sceneSel.innerHTML = (o.scenes || []).map(s => '<option value="' + s.key + '">' + esc(s.label) + "</option>").join("");
    const last = localStorage.getItem("co.rnscene");
    if (last && (o.scenes || []).some(s => s.key === last)) sceneSel.value = last;
    renderFields();
    $("#rnGaps").innerHTML = (o.not_supported || []).map(g => "<li>" + esc(g) + "</li>").join("");
    if (o.stages) $("#rnSizes").innerHTML = '<span>Draft</span> ' + esc(o.stages.draft) + ' &middot; <span>Final</span> ' + esc(o.stages.final);
    updateButtons();
  }

  function updateButtons() {
    const ok = R.opts && R.opts.ok;
    const typedNew = !jobSel.value && !!($("#rnJobType") && $("#rnJobType").value.trim()) && canNew();
    draftBtn.disabled = !ok || !(jobSel.value || typedNew) || !mayMake() || R.loading;
    $("#rnRef").hidden = !mayMake(); $("#rnCustNew").hidden = !mayMake(); newBtn.hidden = isTester() || !canNew();          // v8.30.0: testers use the "Name your project" box
    $("#rnNeed").textContent = !mayMake() ? "Your security group needs the Save right on Renderings to start renders." : !(jobSel.value || typedNew) ? "Pick the job first, or type a new job name." : "";
  }

  function progress(r) {
    let h = '<div class="rnprog"><span class="rnspin" aria-hidden="true"></span><b>' + esc(STATUS[r.status] || r.status) + "</b>";
    if (r.elapsed_s != null) h += ' <span class="fine">' + esc(secs(r.elapsed_s)) + "</span>";
    if (r.typical_s) h += ' <span class="fine">(</span><span class="fine">usually about</span> <span class="fine">' + esc(secs(r.typical_s)) + ')</span>';
    h += "</div>";
    if (r.typical_s && r.elapsed_s != null) h += '<div class="rnbar"><i style="width:' + Math.min(95, Math.round(100 * r.elapsed_s / r.typical_s)) + '%"></i></div>';
    return h;
  }

  function pic(r, cls) {
    return '<a href="' + r.image_url + '" target="_blank" rel="noopener"><img class="' + cls + '" src="' + r.image_url + '" alt="' + esc(r.scene_label) + '" loading="lazy"></a>';
  }

  /* v8.29.1: plain-language changes -> preview card -> Confirm makes a NEW draft (POST /v1/ai/confirm, logged in Assistant activity) */
  function editCardHtml() {
    const E = R.edit;
    if (!E) return "";
    if (E.message) return '<div class="rnrefcard rnedit"><b>Nothing to change yet</b><ul>' + E.message.split("\n").filter(Boolean).map(x => "<li>" + esc(x.replace(/^- /, "")) + "</li>").join("") + "</ul></div>";
    const p = E.pending, lines = (p.detail || p.summary || "").split("\n").filter(Boolean);
    let h = '<div class="rnrefcard rnedit"><b>' + esc(lines[0] || "") + "</b><ul>" + lines.slice(1).map(x => /:$/.test(x) ? '</ul><b>' + esc(x) + "</b><ul>" : "<li>" + esc(x.replace(/^- /, "")) + "</li>").join("") + "</ul>";
    if (E.pic && E.pic.image_url) h += '<img class="rnimg" src="' + E.pic.image_url + '" alt="Quick preview">' + '<p class="fine">Quick preview (low quality, 640x360). Confirm makes the real draft.</p>';
    else if (E.pic && E.pic.status === "failed") h += '<p class="rnerr">' + esc(E.pic.error || "The quick preview failed") + "</p>";
    else if (E.pic) h += '<p class="fine"><span class="rnspin" aria-hidden="true"></span> <span>Making a quick preview picture...</span></p>';
    h += '<div class="rnacts"><button type="button" class="primary" data-rn="editok">&#10003; Confirm</button><button type="button" data-rn="editno">Cancel</button>';
    if (!E.restore && !E.pic) h += '<button type="button" data-rn="editpic">Quick preview picture</button>';
    return h + "</div></div>";
  }

  function renderCurrent() {
    const box = $("#rnCurrent");
    const d = R.cleared ? null : R.renders.find(r => r.id === R.current && r.stage === "draft") || R.renders.find(r => r.stage === "draft");
    if (R.cleared && !d) { box.innerHTML = '<p class="fine">Draft discarded. Pick the options above and tap Make Draft to start a new one, or tap a picture in the Gallery.</p>'; return; }
    if (!d) { box.innerHTML = '<p class="fine">No drafts for this job yet. Pick the options above and tap Make Draft.</p>'; return; }
    R.current = d.id;
    let h = '<div class="rncur-h"><b>' + esc(d.scene_label) + '</b> <span class="rntag">Draft</span> <span class="fine">#' + d.id + " &middot; " + esc(d.created_by) + " &middot; " + esc(when(d.created_at)) + "</span></div>";
    if (d.note) h += '<p class="fine">' + esc(d.note) + "</p>";
    if (d.revision_of) h += '<p class="fine"><span>Revision of draft</span> #' + d.revision_of + "</p>";
    if (d.edits && d.edits.length && !(R.revInfo && R.revInfo.id === d.id)) h += '<details class="rnedits"><summary>Changes in this draft</summary><ul>' + d.edits.map(x => "<li>" + esc(x) + "</li>").join("") + "</ul></details>";
    const newest = R.renders.find(r => r.stage === "draft");
    if (mayMake() && newest && newest.id !== d.id && d.status === "succeeded") h += '<div class="rnacts"><button type="button" data-rn="restore" data-id="' + d.id + '">&#8630; Go back to this draft</button></div>';
    const ri = R.revInfo && R.revInfo.id === d.id ? R.revInfo : null;
    if (ri) h += '<div class="rnrefcard"><b>Changes made (revision of #' + ri.of + ")</b><ul>" + (ri.changed.length ? ri.changed : ["(see the options)"]).map(x => "<li>" + esc(x) + "</li>").join("") + "</ul>" +
      (ri.cannot_build.length ? "<b>The render service can't build</b><ul>" + ri.cannot_build.map(x => "<li>" + esc(x) + "</li>").join("") + '</ul><p class="fine">Left out of this draft. Ask the AI assistant to send it to Chief of Staff as a custom rendering.</p>' : "") +
      '<p class="fine">The earlier draft is still in the Gallery below - tap it to go back.</p></div>';
    if (d.status === "succeeded") h += pic(d, "rnimg");
    else if (d.status === "failed") h += '<p class="rnerr">' + esc(d.error || "The render failed") + "</p>";
    else h += progress(d);
    const f = d.final;
    if (d.status === "succeeded") {
      h += '<div class="rnacts">';
      if (!f) h += mayMake() ? '<button type="button" class="primary" data-rn="approve" data-id="' + d.id + '">&#10003; Approve &amp; make Final</button>' : "";
      h += '<button type="button" data-rn="reuse" data-id="' + d.id + '">Change options &amp; redo draft</button>';
      h += '<a class="btnlink" href="' + d.download_url + '">&#8681; Download draft</a>' + p2pShareTools(d.scene_label || "Draft render", d.image_url) + "</div>";
      if (!f) h += '<p class="fine">The Full HD final (1920x1080) only runs after you approve this draft.</p>';
    }
    if (mayMake() && !f && d.status !== "queued" && d.status !== "running") h += '<div class="rnrevise"><label class="rnfield"><span>Changes to make</span><textarea id="rnRevText" rows="2" maxlength="1000" placeholder="e.g. darker roof, add palm trees, make the door red">' + esc(R.revText) + '</textarea></label>' +
      '<div class="rnacts"><label class="btnlink">&#128206; Attach a marked-up photo<input type="file" id="rnRevFile" accept="image/*" hidden></label><span class="fine" id="rnRevPicked">' + esc(R.revFile ? R.revFile.name : "") + '</span>' +
      '<button type="button" class="primary" data-rn="revise" data-id="' + d.id + '">Preview changes</button><span class="fine" id="rnRevBusy" role="status"></span></div>' +
      '<p class="fine">Several changes at once are fine, e.g. move the umbrella onto the deck, turn the chairs to the pool, remove the string lights. You see the changes first; Confirm makes a new draft and this one stays.</p>' +
      '<div id="rnEditCard" aria-live="polite">' + editCardHtml() + '</div></div>';
    if (mayMake() && !f) h += '<div class="rnacts"><button type="button" class="danger" data-rn="discard" data-id="' + d.id + '">&#128465; Discard draft</button></div>';
    if (f) {
      h += '<div class="rnfinal"><div class="rncur-h"><span class="rntag ok">Final</span> <span class="fine">#' + f.id + " &middot; " +
        '<span>Approved by</span> ' + esc(d.approved_by || f.created_by) + " &middot; " + esc(when(d.approved_at || f.created_at)) + "</span></div>";
      if (f.status === "succeeded") h += pic(f, "rnimg") + '<div class="rnacts"><a class="btnlink primary" href="' + f.download_url + '">&#8681; Download final</a>' +
        p2pShareTools(d.scene_label || "Final render", f.image_url) +
        (f.photo_id ? '<span class="fine">Saved to Job Photos</span>' : "") + "</div>";
      else if (f.status === "failed") h += '<p class="rnerr">' + esc(f.error || "The render failed") + "</p>";
      else h += progress(f);
      if (mayMake()) h += '<div class="rnacts"><button type="button" class="danger" data-rn="delfinal" data-id="' + f.id + '">&#128465; Delete final</button></div>';
      h += "</div>";
    }
    box.innerHTML = h;
  }

  function renderGallery() {
    const g = $("#rnGallery");
    if (!R.renders.length) { g.innerHTML = '<p class="fine">Nothing rendered for this job yet.</p>'; return; }
    g.innerHTML = R.renders.map(r => '<div class="rncard' + (r.stage === "final" ? " final" : "") + '" data-pick="' + (r.stage === "final" ? r.draft_id : r.id) + '">' +
      (r.status === "succeeded" ? '<img src="' + r.image_url + '" alt="" loading="lazy">' : '<div class="rnph">' + esc(STATUS[r.status] || r.status) + "</div>") +
      '<div class="rncard-b"><span class="rntag' + (r.stage === "final" ? " ok" : "") + '">' + (r.stage === "final" ? "Final" : "Draft") + "</span> " +
      '<span class="fine">' + esc(r.width + "x" + r.height) + "</span><br><span>" + esc(r.scene_label) + '</span><br><span class="fine">' + esc(r.created_by) + " &middot; " + esc(when(r.created_at)) +
      (r.render_seconds ? " &middot; " + esc(secs(r.render_seconds)) : "") + "</span>" +
      (r.status === "succeeded" ? '<br><a href="' + r.download_url + '">&#8681; Download</a>' + p2pShareTools(r.scene_label || (r.stage === "final" ? "Final render" : "Draft render"), r.image_url) : "") +
      (mayMake() ? '<br><button type="button" class="linkbtn danger" data-rn="' + (r.stage === "final" ? "delfinal" : "discard") + '" data-id="' + r.id + '">&#128465; ' +
        (r.stage === "final" ? "Delete final" : "Discard draft") + "</button>" : "") + "</div></div>").join("");
  }

  async function loadLog() {
    if (!jobSel.value) { $("#rnLog").innerHTML = ""; return; }
    try {
      const rows = await api("/v1/renders/activity?job_id=" + jobSel.value);
      $("#rnLog").innerHTML = rows.length ? '<table class="rnlog"><thead><tr><th>When</th><th>Who</th><th>What</th><th>Rendering</th><th>Time</th></tr></thead><tbody>' +
        rows.map(a => "<tr><td>" + esc(when(a.at)) + "</td><td>" + esc(a.actor) + (a.channel === "ai" ? ' <span class="rntag">Ask AI</span>' : "") + "</td><td>" + esc(ACT[a.action] || a.action) +
          "</td><td>#" + a.render_id + (a.size ? " " + esc(a.size) : "") + "</td><td>" + esc(a.render_seconds ? secs(a.render_seconds) : "") + "</td></tr>").join("") + "</tbody></table>"
        : '<p class="fine">No renders logged for this job yet.</p>';
    } catch (e) { fail(e); }
  }

  async function loadJob() {
    clearTimeout(R.timer);
    if (!jobSel.value) { R.renders = []; renderCurrent(); renderGallery(); loadLog(); loadCustom(); return; }
    try {
      const res = await api("/v1/renders?job_id=" + jobSel.value);
      R.renders = res.renders || [];
      renderCurrent(); renderGallery();
      if (res.pending) R.timer = setTimeout(() => { if (visible()) loadJob(); }, 4000);
    } catch (e) { fail(e); }
    loadLog(); loadCustom();
  }

  draftBtn.addEventListener("click", async () => {
    if (draftBtn.disabled) return;
    R.loading = true; updateButtons();
    try {
      const r = await api("/v1/renders/draft", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: +jobSel.value, scene_type: sceneSel.value, options: collect(), note: $("#rnNoteIn").value }) });
      R.current = r.id; R.cleared = false; toast("Draft started");
      await loadJob();
      $("#rnCurrent").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) { fail(e); }
    R.loading = false; updateButtons();
  });

  root.addEventListener("click", async ev => {
    if (ev.target.closest("[data-p2p-share], .p2p-pop")) return;
    const b = ev.target.closest("[data-rn]"), card = ev.target.closest("[data-pick]");
    if (b && b.dataset.rn === "approve") {
      if (!confirm("Make the Full HD final (1920x1080) from this draft? It takes several minutes on the render service.")) return;
      b.disabled = true;
      try { await api("/v1/renders/" + b.dataset.id + "/approve", { method: "POST" }); toast("Final started"); await loadJob(); }
      catch (e) { fail(e); b.disabled = false; }
    } else if (b && (b.dataset.rn === "discard" || b.dataset.rn === "delfinal")) {
      const fin = b.dataset.rn === "delfinal", id = +b.dataset.id;
      if (!confirm(fin ? "Delete this final? Its copy in Job Photos stays." : "Discard this draft?")) return;
      b.disabled = true;
      try {
        await api("/v1/renders/" + id + (fin ? "?confirm_final=true" : ""), { method: "DELETE" });
        toast(fin ? "Final deleted" : "Draft discarded");
        if (!fin && (R.current === id || !R.current)) { R.cleared = true; R.current = null; }
        await loadJob();
      } catch (e) { fail(e); b.disabled = false; }
    } else if (b && b.dataset.rn === "revise" && !R.revFile) {
      const text = ($("#rnRevText").value || "").trim();
      if (!text) { toast("Write the changes to make, or attach a marked-up picture"); return; }
      R.revText = text; b.disabled = true; $("#rnRevBusy").textContent = "Reading your changes...";
      try {
        const res = await api("/v1/renders/" + b.dataset.id + "/edit-preview", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ changes: text, lang: lang() }) });
        R.edit = res.ok ? { pending: res.pending, pic: null } : { message: res.message };
        $("#rnEditCard").innerHTML = editCardHtml();
      } catch (e) { fail(e); }
      b.disabled = false; $("#rnRevBusy").textContent = "";
    } else if (b && b.dataset.rn === "restore") {
      b.disabled = true;
      try {
        const res = await api("/v1/renders/" + b.dataset.id + "/restore-preview?lang=" + lang(), { method: "POST" });
        R.edit = { pending: res.pending, pic: null, restore: true }; R.cleared = false;
        const box = $("#rnEditCard");
        if (box) box.innerHTML = editCardHtml(); else { $("#rnCurrent").insertAdjacentHTML("beforeend", '<div id="rnEditCard">' + editCardHtml() + "</div>"); }
        $("#rnEditCard").scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (e) { fail(e); }
      b.disabled = false;
    } else if (b && (b.dataset.rn === "editok" || b.dataset.rn === "editno")) {
      const ok = b.dataset.rn === "editok", pend = R.edit && R.edit.pending;
      if (!pend) return;
      b.disabled = true;
      try {
        const res = await api("/v1/ai/confirm", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action_id: pend.action_id, approve: ok, lang: lang() }) });
        R.edit = null;
        if (ok && res.result && res.result.id) { R.current = res.result.id; R.revText = ""; R.cleared = false; toast(pend.tool === "restore_render_draft" ? "Back to that draft" : "Revision started"); await loadJob(); }
        else { const c = $("#rnEditCard"); if (c) c.innerHTML = ""; toast("Cancelled"); }
      } catch (e) { fail(e); b.disabled = false; }
    } else if (b && b.dataset.rn === "editpic") {
      const pend = R.edit && R.edit.pending;
      if (!pend) return;
      b.disabled = true; R.edit.pic = { status: "queued" }; $("#rnEditCard").innerHTML = editCardHtml();
      try {
        await api("/v1/render-edits/" + pend.action_id + "/picture", { method: "POST" });
        const t0 = Date.now();
        while (R.edit && R.edit.pending === pend && Date.now() - t0 < 240000) {
          await new Promise(r => setTimeout(r, 4000));
          const st = await api("/v1/render-edits/" + pend.action_id + "/picture");
          if (!R.edit || R.edit.pending !== pend) break;
          R.edit.pic = st; $("#rnEditCard").innerHTML = editCardHtml();
          if (st.status === "succeeded" || st.status === "failed") break;
        }
      } catch (e) { fail(e); if (R.edit) { R.edit.pic = null; $("#rnEditCard").innerHTML = editCardHtml(); } }
    } else if (b && b.dataset.rn === "revise") {
      const text = ($("#rnRevText").value || "").trim();
      if (!text && !R.revFile) { toast("Write the changes to make, or attach a marked-up picture"); return; }
      b.disabled = true; $("#rnRevBusy").textContent = "Reading your changes...";
      try {
        const fd = new FormData(); fd.append("changes", text); fd.append("lang", lang());
        if (R.revFile) fd.append("files", R.revFile, R.revFile.name);
        const res = await api("/v1/renders/" + b.dataset.id + "/revise", { method: "POST", body: fd });
        R.revText = ""; R.revFile = null; R.cleared = false; R.current = res.render.id;
        R.revInfo = { id: res.render.id, of: res.revision_of, changed: res.changed || [], cannot_build: res.cannot_build || [] };
        toast("Revision started"); await loadJob();
      } catch (e) { fail(e); b.disabled = false; $("#rnRevBusy").textContent = ""; }
    } else if (b && b.dataset.rn === "reuse") {
      const d = R.renders.find(r => r.id === +b.dataset.id);
      if (d) { sceneSel.value = d.scene_type; renderFields(d.options); root.scrollIntoView({ behavior: "smooth", block: "start" }); }
    } else if (card && !ev.target.closest("a")) {
      R.current = +card.dataset.pick; R.cleared = false; renderCurrent();
      $("#rnCurrent").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });


  /* ---------------------------------------------------------------- v8.25.0 (Layer 2): sketches / photos / PDF plan pages
     Drag and drop on a desktop, file or camera picker on a phone, plus a written-instructions box. Everything goes through
     POST /v1/renders/reference (the app's AI reads it into the fields), the summary is shown, and nothing renders until the
     person taps Confirm & make Draft. The pictures are kept in the job's photos. */
  const REF = { files: [], last: null };
  const lang = () => (window.i18n && window.i18n.lang ? window.i18n.lang() : "en");
  function showPicked() { $("#rnRefPicked").textContent = REF.files.map(f => f.name).join(", "); }
  function addFiles(list) {
    const ok = Array.from(list || []).filter(f => /^image\//.test(f.type) || f.type === "application/pdf" || /\.pdf$/i.test(f.name));
    if (Array.from(list || []).length && !ok.length) { toast("Only pictures (JPG, PNG...) and PDF plan pages"); return; }
    REF.files = REF.files.concat(ok).slice(0, 4); showPicked();
  }
  const drop = $("#rnDrop");
  ["dragenter", "dragover"].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", e => addFiles(e.dataTransfer && e.dataTransfer.files));
  drop.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#rnRefFiles").click(); } });
  $("#rnRefFiles").addEventListener("change", e => { addFiles(e.target.files); e.target.value = ""; });
  $("#rnRefCam").addEventListener("change", e => { addFiles(e.target.files); e.target.value = ""; });

  function list(title, items) {
    return items && items.length ? "<b>" + esc(title) + "</b><ul>" + items.map(x => "<li>" + esc(x) + "</li>").join("") + "</ul>" : "";
  }
  function refCard(res) {
    let h = '<div class="rnrefcard"><div class="aipend-h">Check this before the draft</div>';
    if ((res.references || []).length) h += '<div class="rnrefthumbs">' + res.references.map(r => '<a href="' + r.image_url + '" target="_blank" rel="noopener"><img src="' + r.image_url + '" alt=""></a>').join("") +
      '</div><p class="fine">Saved to Job Photos.</p>';
    h += '<p class="rnsum">' + esc(res.summary) + "</p>";
    h += list("Read from the picture", res.read) + list("Guessed - check these", res.guessed) + list("Could not read", res.unclear);
    if ((res.cannot_build || []).length) h += list("The render service can't build", res.cannot_build) +
      '<p class="fine">The draft leaves these out. You can send the whole thing to Chief of Staff for a custom rendering.</p>';
    h += '<p class="fine">Change any field below if something is wrong, then confirm.</p><div class="rnacts">' +
      '<button type="button" class="primary" data-rn="refdraft">Confirm &amp; make Draft</button>' +
      ((res.cannot_build || []).length ? '<button type="button" data-rn="refcustom">Send to Chief of Staff</button>' : "") +
      '<button type="button" data-rn="refclear">Clear</button></div></div>';
    return h;
  }
  $("#rnRefRead").addEventListener("click", async () => {
    const text = $("#rnRefText").value.trim();
    if (!REF.files.length && !text) { toast("Add a sketch, photo or plan page, or write what you want"); return; }
    if (!jobSel.value) { openNew("Name the project - then your drawing is read automatically.", () => $("#rnRefRead").click()); return; }
    const b = $("#rnRefRead"); b.disabled = true; $("#rnRefBusy").textContent = "Reading...";
    try {
      const fd = new FormData();
      fd.append("job_id", jobSel.value); fd.append("instructions", text); fd.append("lang", lang());
      REF.files.forEach(f => fd.append("files", f, f.name));
      const res = await api("/v1/renders/reference", { method: "POST", body: fd });
      REF.last = res; REF.files = []; showPicked();
      if ([...sceneSel.options].some(o => o.value === res.scene_type)) sceneSel.value = res.scene_type;
      renderFields(res.options);
      const ids = (res.references || []).map(r => "#" + r.photo_id).join(", ");
      if (ids) $("#rnNoteIn").value = ("From reference picture (job photo " + ids + ")").slice(0, 300);
      $("#rnRefOut").innerHTML = refCard(res);
    } catch (e) { fail(e); }
    b.disabled = false; $("#rnRefBusy").textContent = "";
  });

  /* ---------------------------------------------------------------- v8.26.1 (Layer 3): custom render requests */
  const CST = { requested: ["Requested", "req"], in_progress: ["In progress", "prog"], delivered: ["Delivered", "del"], cancelled: ["Cancelled", "can"] };
  async function loadCustom() {
    const box = $("#rnCustom");
    if (!jobSel.value) { box.innerHTML = ""; return; }
    try {
      const res = await api("/v1/custom-renders?status=all&job_id=" + jobSel.value);
      box.innerHTML = (res.requests || []).length ? res.requests.map(c => {
        const st = CST[c.status] || [c.status, ""];
        return '<div class="rncust"><span class="rntag ' + st[1] + '">' + esc(st[0]) + "</span> <b>" + esc(c.title) + '</b> <span class="fine">#' + c.id +
          " &middot; " + esc(c.requested_by || "") + " &middot; " + esc(when(c.created_at)) + "</span>" +
          (c.cannot_build && c.cannot_build.length ? '<br><span class="fine">' + esc(c.cannot_build.join("; ")) + "</span>" : "") +
          (c.status_note ? '<br><span class="fine">' + esc(c.status_note) + "</span>" : "") +
          (c.delivered_image ? '<a href="' + c.delivered_image + '" target="_blank" rel="noopener"><img src="' + c.delivered_image + '" alt="" loading="lazy"></a>' : "") + "</div>";
      }).join("") : '<p class="fine">No custom render requests for this job.</p>';
    } catch (e) { box.innerHTML = ""; }
  }
  async function sendCustom(title, cant, extra) {
    const res = REF.last && String(REF.last.job_id) === jobSel.value ? REF.last : null;
    const body = { job_id: +jobSel.value, title, view: $("#rnCustView").value.trim(), scene_type: sceneSel.value || null,
      parameters: collect(), cannot_build: cant, notes: [extra, $("#rnRefText").value.trim()].filter(Boolean).join("\n"),
      reference_photo_ids: res ? (res.references || []).map(r => r.photo_id) : [] };
    const r = await api("/v1/custom-renders", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    toast("Sent to Chief of Staff"); loadCustom(); return r;
  }
  $("#rnCustSend").addEventListener("click", async () => {
    const title = $("#rnCustTitle").value.trim();
    if (!jobSel.value) { toast("Pick the job first."); return; }
    if (!title) { toast("Say what needs to be rendered"); return; }
    const b = $("#rnCustSend"); b.disabled = true;
    try {
      await sendCustom(title, $("#rnCustCant").value.split(/;|\n/).map(x => x.trim()).filter(Boolean), $("#rnCustNotes").value.trim());
      ["#rnCustTitle", "#rnCustView", "#rnCustCant", "#rnCustNotes"].forEach(id => ($(id).value = "")); $("#rnCustNew").open = false;
    } catch (e) { fail(e); }
    b.disabled = false;
  });
  root.addEventListener("click", async ev => {
    const b = ev.target.closest("[data-rn]");
    if (!b) return;
    if (b.dataset.rn === "refdraft") { draftBtn.click(); }
    else if (b.dataset.rn === "refclear") { REF.last = null; $("#rnRefOut").innerHTML = ""; $("#rnRefText").value = ""; }
    else if (b.dataset.rn === "refcustom" && REF.last) {
      b.disabled = true;
      try {
        const t = ($("#rnRefText").value.trim() || REF.last.summary.split("\n")[0]).slice(0, 200);
        await sendCustom(t, REF.last.cannot_build || [], (REF.last.read || []).concat(REF.last.guessed || []).join("\n"));
      } catch (e) { fail(e); b.disabled = false; }
    }
  });


  /* ---------------------------------------------------------------- v8.26.1: start a project right from the Rendering tab
     "+ New project" makes a normal job (POST /v1/jobs, needs the Jobs right) and selects it. Dropping a drawing or typing
     instructions with no project picked opens this form first and then carries on with the read. */
  const newBtn = $("#rnNewBtn"), newForm = $("#rnNewForm");
  const canNew = () => isTester() ? mayMake() : can("jobs.manage") && mayMake();
  function openNew(msg, then) {
    if (!canNew()) { toast("Ask the office to create the project (it needs the Jobs right)."); return; }
    R.afterNew = then || null; newForm.hidden = false; $("#rnNewMsg").textContent = msg || "";
    if (!$("#rnNewName").value) $("#rnNewName").value = ($("#rnRefText").value.trim().split(/[.\n]/)[0] || "").slice(0, 60);
    $("#rnNewName").focus(); newForm.scrollIntoView({ behavior: "smooth", block: "center" });
  }
  function nextNumber() {
    let n = 0;
    (S.jobs || []).forEach(j => { const m = /^RND-(\d+)$/.exec(j.job_number || ""); if (m) n = Math.max(n, +m[1]); });
    return "RND-" + String(n + 1).padStart(3, "0");
  }
  newBtn.addEventListener("click", () => (newForm.hidden ? openNew() : (newForm.hidden = true)));
  $("#rnNewCancel").addEventListener("click", () => { newForm.hidden = true; R.afterNew = null; });
  async function createProject(name, extra) {
    extra = extra || {};
      let job = null;
      for (let tries = 0; tries < 3 && !job; tries++) {
        try {
          job = isTester()
            ? await api("/v1/tester/projects", { method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ name, project_type: extra.project_type || $("#rnNewType").value }) })
            : await api("/v1/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
            job_number: nextNumber(), name, project_type: extra.project_type || $("#rnNewType").value, client_name: extra.client_name != null ? extra.client_name : $("#rnNewClient").value.trim(),
            city_state: extra.city_state != null ? extra.city_state : $("#rnNewAddr").value.trim(), status: "bidding" }) });
        } catch (e) { if (!/already exists/i.test(e.message)) throw e; S.jobs = await api(isTester() ? "/v1/tester/projects" : "/v1/jobs"); }
      }
      if (!job) throw new Error("Could not make a job number - try again");
      S.jobs = await api(isTester() ? "/v1/tester/projects" : "/v1/jobs");
      if (!isTester() && typeof loadRefs === "function") { S.jobId = String(job.id); localStorage.setItem("co.job", S.jobId); await loadRefs(); }
      fillJobs(); jobSel.value = String(job.id); localStorage.setItem("co.rnjob", jobSel.value);
      newForm.hidden = isTester() ? false : true; ["#rnNewName", "#rnNewClient", "#rnNewAddr"].forEach(id => ($(id).value = ""));
      R.current = null; R.cleared = false; updateButtons(); await loadJob();
      toast("Project created");
      const then = R.afterNew; R.afterNew = null; if (then) then();
      return job;
  }
  newForm.addEventListener("submit", async ev => {
    ev.preventDefault();
    const name = $("#rnNewName").value.trim();
    if (!name) { toast("Name the project"); return; }
    const b = $("#rnNewSave"); b.disabled = true;
    try { await createProject(name); } catch (e) { fail(e); }
    b.disabled = false;
  });

  /* v8.29.2: the Job box is a text box with the job list attached, so it always takes typing. Pick a job from the list, or type a
     new job name: the project is created (same as + New project) when you leave the box, press Enter, or start a draft / read a
     drawing. The hidden <select id="rnJob"> still holds the chosen job id, so everything else works as before. Also: the job list
     is filled again when the jobs finish loading (co:refs), so opening Rendering (or signing in on #rendering) before the jobs
     arrived no longer leaves the list empty. */
  const jobType = $("#rnJobType"), jobList = $("#rnJobList");
  const labelOf = o => (o.textContent || "").trim();
  const realOpts = () => [...jobSel.options].filter(o => o.value);
  function syncJobType() {
    if (!jobType) return;
    jobList.innerHTML = realOpts().map(o => '<option value="' + esc(labelOf(o)) + '"></option>').join("");
    const sel = jobSel.value ? [...jobSel.options].find(o => o.value === jobSel.value) : null;
    if (document.activeElement !== jobType) jobType.value = sel ? labelOf(sel) : "";
    jobType.placeholder = isTester() ? "Pick one of your projects or type a new project name"
      : realOpts().length ? "Pick a job or type a new name" : "Type a new job name";
  }
  function matchJob(text) {
    const t = text.trim().toLowerCase();
    if (!t) return null;
    const os = realOpts();
    return os.find(o => labelOf(o).toLowerCase() === t) || os.find(o => { const j = (S.jobs || []).find(x => String(x.id) === o.value); return j && String(j.name || "").trim().toLowerCase() === t; })
      || os.find(o => { const j = (S.jobs || []).find(x => String(x.id) === o.value); return j && String(j.job_number || "").trim().toLowerCase() === t; }) || null;
  }
  function chooseJob(id) {
    if (jobSel.value === String(id)) return;
    jobSel.value = String(id); localStorage.setItem("co.rnjob", jobSel.value); R.current = null; R.cleared = false; updateButtons(); loadJob();
  }
  let resolving = null;
  function resolveTypedJob() {
    if (resolving) return resolving;
    resolving = (async () => {
      const text = jobType.value.trim();
      const sel = jobSel.value ? [...jobSel.options].find(o => o.value === jobSel.value) : null;
      if (sel && labelOf(sel) === text) return true;
      if (!text) { if (jobSel.value) { jobSel.value = ""; localStorage.setItem("co.rnjob", ""); R.current = null; updateButtons(); loadJob(); } return false; }
      const m = matchJob(text);
      if (m) { chooseJob(m.value); jobType.value = labelOf(m); return true; }
      if (isTester()) {                                      // v8.30.0: a typed new name makes a new PRIVATE tester project (never a company job)
        try { const job = await createProject(text, { client_name: "", city_state: "" }); syncJobType(); return !!job; }
        catch (e) { fail(e); return false; }
      }
      if (!canNew()) { toast("No job named \"" + text + "\". Ask the office to create it (it needs the Jobs right)."); return false; }
      try { const job = await createProject(text, { client_name: "", city_state: "" }); syncJobType(); return !!job; }
      catch (e) { fail(e); return false; }
    })().finally(() => { resolving = null; });
    return resolving;
  }
  if (jobType) {
    jobType.addEventListener("input", () => {
      const m = matchJob(jobType.value);
      if (m) chooseJob(m.value);
      else if (!jobType.value.trim() && jobSel.value) { jobSel.value = ""; R.current = null; updateButtons(); loadJob(); }
      else updateButtons();
    });
    jobType.addEventListener("change", () => { resolveTypedJob(); });
    jobType.addEventListener("keydown", ev => { if (ev.key === "Enter") { ev.preventDefault(); jobType.blur(); } });
  }
  // Before an action that needs a job: turn a typed new name into a project first.
  root.addEventListener("click", async ev => {
    const b = ev.target.closest("#rnDraft, #rnRefRead");
    if (!b || !jobType || jobSel.value) return;
    if (!jobType.value.trim()) return;
    ev.preventDefault(); ev.stopImmediatePropagation();
    if (await resolveTypedJob() && jobSel.value) b.click();
  }, true);
  const dropZone = $("#rnDrop");
  if (dropZone) ["click", "drop"].forEach(type => dropZone.addEventListener(type, async ev => {
    if (jobSel.value || !jobType || !jobType.value.trim()) return;
    if (type === "click" && ev.target.closest("label, input")) return;       // file pickers still open; the read button resolves the name
    ev.preventDefault(); ev.stopImmediatePropagation();
    await resolveTypedJob();
  }, true));

  /* v8.29.2: phone fix - focusing a color swatch scrolled the <body> sideways (the option columns made a fieldset wider than the
     screen) and overflow-x: hidden meant it could not be scrolled back. Keep the page at the left edge. */
  function resetSideScroll() {
    const fix = () => { if (document.body.scrollLeft) document.body.scrollLeft = 0; if (document.documentElement.scrollLeft) document.documentElement.scrollLeft = 0; if (window.scrollX) window.scrollTo(0, window.scrollY); };
    fix(); requestAnimationFrame(fix); setTimeout(fix, 350);
  }
  root.addEventListener("focusin", () => { if (document.body.dataset.tab === "rendering") resetSideScroll(); });
  document.body.addEventListener("scroll", () => { if (document.body.scrollLeft && document.body.dataset.tab === "rendering") document.body.scrollLeft = 0; }, { passive: true });

  /* v8.29.2: jobs must show on every load. If the page opens on #rendering, app.js switches to that tab while the page is still
     loading, before this file is running, so the tab event is missed and the Job box was never filled. And if the jobs request
     failed, the list stayed empty with no message. Now: fill on load when Rendering is already open, fill again when the jobs
     arrive (co:refs), fetch the jobs ourselves with retries, and show "Couldn't load jobs - tap to retry" if that fails. */
  let jobsMsg = null, jobsTries = 0, jobsLoading = null;
  function showJobsMsg(text, retry) {
    if (!jobsMsg) {
      jobsMsg = document.createElement("button"); jobsMsg.type = "button"; jobsMsg.id = "rnJobsMsg"; jobsMsg.className = "rnjobsmsg";
      jobsMsg.addEventListener("click", () => { if (jobsMsg.dataset.retry === "1") { jobsTries = 0; loadJobsWithRetry(true); } });
      const row = jobSel.closest(".rnjobrow"); row.parentElement.appendChild(jobsMsg);
    }
    jobsMsg.hidden = !text; jobsMsg.textContent = text || ""; jobsMsg.dataset.retry = retry ? "1" : "0";
  }
  function loadJobsWithRetry(force) {
    if (jobsLoading) return jobsLoading;
    if (!force && Array.isArray(S.jobs) && S.jobs.length) { fillJobs(); showJobsMsg(""); return Promise.resolve(); }
    if (!S.me) return Promise.resolve();                     // not signed in yet; co:refs fills the list after sign-in
    if (isTester()) {                                        // v8.30.0: testers load ONLY their own projects
      return api("/v1/tester/projects").then(js => { S.jobs = Array.isArray(js) ? js : []; }).catch(() => { S.jobs = []; })
        .then(() => { fillJobs(); if (jobSel.value) loadJob(); });
    }
    jobsLoading = (async () => {
      for (let i = 0; i < 3; i++) {
        try {
          const js = await api("/v1/jobs");
          if (!Array.isArray(js)) throw new Error("Unexpected jobs response");
          S.jobs = js; fillJobs();
          showJobsMsg(js.length ? "" : "No jobs yet - type a new job name to start.");
          if (jobSel.value) loadJob();
          return;
        } catch (e) {
          if (e.message === "401") return;
          await new Promise(r => setTimeout(r, 800 * (i + 1)));
        }
      }
      if (!(Array.isArray(S.jobs) && S.jobs.length)) showJobsMsg("Couldn't load jobs - tap to retry. You can still type a new job name.", true);
    })().finally(() => { jobsLoading = null; });
    return jobsLoading;
  }
  window.addEventListener("co:refs", () => { fillJobs(); if (Array.isArray(S.jobs) && S.jobs.length) showJobsMsg(""); else loadJobsWithRetry(); if (jobSel.value) loadJob(); });
  window.addEventListener("co:signed-in", () => { setTimeout(() => { if (document.body.dataset.tab === "rendering") loadJobsWithRetry(); }, 0); });

  $("#rnAskAi").addEventListener("click", () => { if (window.P2PAssistant && window.P2PAssistant.open) { window.P2PAssistant.open(); return; } const b = $("#askAiBtn"); if (b) b.click(); });   // back-and-forth with the assistant, right from this tab
  root.addEventListener("input", ev => { if (ev.target.id === "rnRevText") R.revText = ev.target.value; });
  root.addEventListener("change", ev => { if (ev.target.id === "rnRevFile") { R.revFile = ev.target.files[0] || null; $("#rnRevPicked").textContent = R.revFile ? R.revFile.name : ""; ev.target.value = ""; } });
  jobSel.addEventListener("change", () => { localStorage.setItem("co.rnjob", jobSel.value); R.current = null; R.cleared = false; updateButtons(); loadJob(); });
  sceneSel.addEventListener("change", () => { localStorage.setItem("co.rnscene", sceneSel.value); R.scheme = ""; R.style = ""; R.kind = ""; renderFields(); });

  function testerLayout() {
    if (!isTester() || root.dataset.tester === "1") return;
    root.dataset.tester = "1";
    document.body.classList.add("tester-mode");
    const lab = jobSel.closest(".rnfield").querySelector("span"); if (lab) lab.textContent = "Your project";
    if (jobType) jobType.setAttribute("aria-label", "Your project - pick one of your projects or type a new project name");
    newBtn.hidden = true;
    newForm.hidden = false;                                  // "Name your project" box is always shown for testers
    const h = $("h3", newForm); if (h) h.textContent = "Name your project";
    const nl = $("#rnNewName").closest("label").querySelector("span"); if (nl) nl.textContent = "Name your project";
    $("#rnNewName").placeholder = "e.g. Beach house pool concept";
    ["#rnNewClient", "#rnNewAddr"].forEach(id => { const l = $(id).closest("label"); if (l) l.hidden = true; });
    $("#rnNewCancel").hidden = true;
    $("#rnNewSave").textContent = "Create project";
    const ai = $("#rnAskAi"); if (ai && !window.P2PAssistant) ai.hidden = true;
    const bar = document.createElement("div");
    bar.id = "testerBar"; bar.className = "testerbar";
    bar.innerHTML = '<span id="testerUsage" class="fine" role="status"></span><details id="testerPrefs"><summary>My preferences</summary>' +
      '<p class="fine">When you keep asking for the same kind of fix, it is applied automatically to your own new drafts. Turn any of them off here.</p><div id="testerPrefList"></div></details>';
    root.insertBefore(bar, root.firstChild);
    loadTesterBar();
  }
  async function loadTesterBar() {
    if (!isTester()) return;
    try {
      const u = await api("/v1/tester/me");
      $("#testerUsage").textContent = (u.finals_in_window || 0) + " of " + u.window_final_cap + " finals used in the last " + u.window_hours + " hours - " + (u.drafts_in_window || 0) + " of " + u.window_draft_cap + " drafts";
    } catch (_) {}
    try {
      const pr = await api("/v1/tester/preferences");
      $("#testerPrefList").innerHTML = pr.preferences.length ? pr.preferences.map(x => '<label class="testerpref"><input type="checkbox" data-pref="' + x.id + '"' +
        (x.enabled ? " checked" : "") + "> " + esc(x.label) + ' <small class="fine">(kept ' + x.times_kept + ' times)</small></label>').join("")
        : '<p class="fine">No personal preferences yet.</p>';
    } catch (_) {}
  }
  root.addEventListener("change", async ev => {
    const c = ev.target.closest("[data-pref]"); if (!c) return;
    try { await api("/v1/tester/preferences/" + c.dataset.pref, { method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: c.checked }) }); toast(c.checked ? "Preference on" : "Preference off"); } catch (e) { fail(e); }
  });

  async function enter() {
    testerLayout();
    fillJobs();
    loadJobsWithRetry();
    if (!R.opts || !R.opts.ok) await loadOptions();
    updateButtons();
    loadJob();
    resetSideScroll();
  }
  window.addEventListener("co:tab", ev => { if (ev.detail === "rendering") enter(); else clearTimeout(R.timer); });
  function getState() {
    const active = (R.renders || []).find(r => r.id === R.current) || (R.renders || []).find(r => r.stage === "draft" && r.status === "succeeded") || null;
    return {
      scene_type: sceneSel.value || "",
      options: collect(),
      job_id: jobSel.value ? +jobSel.value : null,
      active_render_id: active ? active.id : null,
      active_render_status: active ? active.status : "",
      active_render_scene_label: active ? (active.scene_label || active.scene_type || "") : "",
    };
  }
  async function applySettings(sceneType, options, paintPicks, note) {
    if (!R.opts || !R.opts.ok) await loadOptions();
    if (sceneType && [...sceneSel.options].some(o => o.value === sceneType) && sceneSel.value !== sceneType) {
      sceneSel.value = sceneType;
      localStorage.setItem("co.rnscene", sceneType);
      R.scheme = ""; R.style = ""; R.kind = "";
      renderFields();
    }
    const merged = Object.assign({}, collect(), options || {});
    renderFields(merged);
    if (paintPicks && typeof paintPicks === "object") {
      Object.keys(paintPicks).forEach(k => {
        const box = fieldsBox.querySelector('.pntbox[data-pnt="' + k + '"]');
        if (box && paintPicks[k]) paintPick(box, paintPicks[k]);
      });
    }
    if (note && $("#rnNoteIn")) $("#rnNoteIn").value = String(note).slice(0, 300);
    Object.keys(options || {}).forEach(k => {
      const fld = fieldsBox.querySelector('[data-f="' + k + '"]');
      const wrap = fld && fld.closest(".rnfield");
      if (wrap) {
        wrap.classList.add("p2p-ai-flash");
        setTimeout(() => wrap.classList.remove("p2p-ai-flash"), 2200);
      }
    });
    updateButtons();
    return getState();
  }
  async function ensureProjectAndDraft() {
    if (!jobSel.value) {
      if (jobType && !jobType.value.trim()) jobType.value = "My Design";
      updateButtons();
    }
    if (draftBtn.disabled) return { ok: false, reason: $("#rnNeed").textContent || "Pick or name a project first." };
    draftBtn.click();
    return { ok: true };
  }
  async function approveFinal(renderId) {
    const res = await api("/v1/renders/" + encodeURIComponent(renderId) + "/approve", { method: "POST" });
    toast("Final started");
    await loadJob();
    return res;
  }
  window.CoRendering = { enter, reload: loadJob, getState, applySettings, makeDraft: ensureProjectAndDraft, approveFinal };
  // Opened directly on #rendering (refresh, installed app, bookmark): the tab event fired before this file loaded.
  if (document.body.dataset.tab === "rendering" || location.hash === "#rendering") enter();
})();
