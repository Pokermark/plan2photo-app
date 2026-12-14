/* Contractor Ops v8.19.0 (Phase 35): Rendering tab. Vanilla JS; uses app.js helpers ($, $$, esc, api, S, can, toast, fail).
   No AI needed: pick the job and options (the dropdowns come from the render service's own presets), Make Draft (fast,
   800x450), look at it, then Approve & make Final (1920x1080). A final only ever runs from a finished, approved draft -
   the server enforces it. While anything is rendering the tab checks every few seconds. */
"use strict";
(function () {
  const root = $("#tab-rendering");
  if (!root) return;
  const R = { opts: null, renders: [], current: null, timer: null, loading: false };
  const jobSel = $("#rnJob"), sceneSel = $("#rnScene"), fieldsBox = $("#rnFields"), draftBtn = $("#rnDraft");
  const ACT = { "render.draft": "Draft started", "render.approve": "Draft approved", "render.final": "Final started",
                "render.done": "Finished", "render.failed": "Failed", "render.saved": "Saved to Job Photos" };
  const STATUS = { queued: "Waiting in line", running: "Rendering now", succeeded: "Done", failed: "Failed" };
  const when = iso => { try { return new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }); } catch (_) { return iso || ""; } };
  const secs = s => (s == null ? "" : s < 90 ? Math.round(s) + " s" : (s / 60).toFixed(1) + " min");
  const visible = () => root.classList.contains("active") || root.offsetParent !== null;
  const mayMake = () => can("renders.create");

  function fillJobs() {
    const keep = jobSel.value || localStorage.getItem("co.rnjob") || (S.jobId ? String(S.jobId) : "");
    const active = (S.jobs || []).filter(j => j.status !== "completed"), rest = (S.jobs || []).filter(j => j.status === "completed");
    const opt = j => '<option value="' + j.id + '">' + esc(j.job_number) + " - " + esc(j.name) + "</option>";
    jobSel.innerHTML = '<option value="">Pick the job...</option>' + active.map(opt).join("") + (rest.length ? '<optgroup label="Completed">' + rest.map(opt).join("") + "</optgroup>" : "");
    if (keep && [...jobSel.options].some(o => o.value === keep)) jobSel.value = keep;
  }

  function scene() { return ((R.opts && R.opts.scenes) || []).find(s => s.key === sceneSel.value); }

  function renderFields(values) {
    const sc = scene();
    $("#rnSceneDesc").textContent = sc ? sc.description : "";
    if (!sc) { fieldsBox.innerHTML = ""; return; }
    const groups = {};
    sc.fields.forEach(f => (groups[f.group] = groups[f.group] || []).push(f));
    fieldsBox.innerHTML = Object.keys(groups).map(g => '<fieldset class="rnset"><legend>' + esc(g) + '</legend><div class="rngrid">' +
      groups[g].map(f => {
        const cur = values && f.name in values ? values[f.name] : f.default;
        let input;
        if (f.kind === "number") {
          input = '<input type="number" data-f="' + f.name + '" value="' + esc(cur == null ? "" : cur) + '"' + (f.min != null ? ' min="' + f.min + '"' : "") +
            (f.max != null ? ' max="' + f.max + '"' : "") + ' step="' + (f.step || 1) + '" inputmode="decimal">';
        } else {
          const opts = (f.options || []).slice();
          if (f.kind === "color" && cur && !opts.some(o => o.value === cur)) opts.unshift({ value: cur, label: String(cur) });
          input = '<select data-f="' + f.name + '">' + opts.map(o => '<option value="' + esc(o.value == null ? "" : String(o.value)) + '"' +
            (String(o.value) === String(cur) || (o.value == null && cur == null) ? " selected" : "") + ">" + esc(o.label) + "</option>").join("") + "</select>";
        }
        return '<label class="rnfield" title="' + esc(f.help || "") + '"><span>' + esc(f.label) + "</span>" + input +
          (f.kind === "number" && f.min != null && f.name !== "seed" ? '<small class="fine">' + f.min + " - " + f.max + "</small>" : "") + "</label>";
      }).join("") + "</div></fieldset>").join("");
  }

  function collect() {
    const out = {};
    $$("[data-f]", fieldsBox).forEach(el => { if (el.value !== "") out[el.dataset.f] = el.value; });
    return out;
  }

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
    draftBtn.disabled = !ok || !jobSel.value || !mayMake() || R.loading;
    $("#rnNeed").textContent = !mayMake() ? "Your security group needs the Save right on Renderings to start renders." : !jobSel.value ? "Pick the job first." : "";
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

  function renderCurrent() {
    const box = $("#rnCurrent");
    const d = R.renders.find(r => r.id === R.current && r.stage === "draft") || R.renders.find(r => r.stage === "draft");
    if (!d) { box.innerHTML = '<p class="fine">No drafts for this job yet. Pick the options above and tap Make Draft.</p>'; return; }
    R.current = d.id;
    let h = '<div class="rncur-h"><b>' + esc(d.scene_label) + '</b> <span class="rntag">Draft</span> <span class="fine">#' + d.id + " &middot; " + esc(d.created_by) + " &middot; " + esc(when(d.created_at)) + "</span></div>";
    if (d.note) h += '<p class="fine">' + esc(d.note) + "</p>";
    if (d.status === "succeeded") h += pic(d, "rnimg");
    else if (d.status === "failed") h += '<p class="rnerr">' + esc(d.error || "The render failed") + "</p>";
    else h += progress(d);
    const f = d.final;
    if (d.status === "succeeded") {
      h += '<div class="rnacts">';
      if (!f) h += mayMake() ? '<button type="button" class="primary" data-rn="approve" data-id="' + d.id + '">&#10003; Approve &amp; make Final</button>' : "";
      h += '<button type="button" data-rn="reuse" data-id="' + d.id + '">Change options &amp; redo draft</button>';
      h += '<a class="btnlink" href="' + d.download_url + '">&#8681; Download draft</a></div>';
      if (!f) h += '<p class="fine">The Full HD final (1920x1080) only runs after you approve this draft.</p>';
    }
    if (f) {
      h += '<div class="rnfinal"><div class="rncur-h"><span class="rntag ok">Final</span> <span class="fine">#' + f.id + " &middot; " +
        '<span>Approved by</span> ' + esc(d.approved_by || f.created_by) + " &middot; " + esc(when(d.approved_at || f.created_at)) + "</span></div>";
      if (f.status === "succeeded") h += pic(f, "rnimg") + '<div class="rnacts"><a class="btnlink primary" href="' + f.download_url + '">&#8681; Download final</a>' +
        (f.photo_id ? '<span class="fine">Saved to Job Photos</span>' : "") + "</div>";
      else if (f.status === "failed") h += '<p class="rnerr">' + esc(f.error || "The render failed") + "</p>";
      else h += progress(f);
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
      (r.status === "succeeded" ? '<br><a href="' + r.download_url + '">&#8681; Download</a>' : "") + "</div></div>").join("");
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
    if (!jobSel.value) { R.renders = []; renderCurrent(); renderGallery(); loadLog(); return; }
    try {
      const res = await api("/v1/renders?job_id=" + jobSel.value);
      R.renders = res.renders || [];
      renderCurrent(); renderGallery();
      if (res.pending) R.timer = setTimeout(() => { if (visible()) loadJob(); }, 4000);
    } catch (e) { fail(e); }
    loadLog();
  }

  draftBtn.addEventListener("click", async () => {
    if (draftBtn.disabled) return;
    R.loading = true; updateButtons();
    try {
      const r = await api("/v1/renders/draft", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: +jobSel.value, scene_type: sceneSel.value, options: collect(), note: $("#rnNoteIn").value }) });
      R.current = r.id; toast("Draft started");
      await loadJob();
      $("#rnCurrent").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) { fail(e); }
    R.loading = false; updateButtons();
  });

  root.addEventListener("click", async ev => {
    const b = ev.target.closest("[data-rn]"), card = ev.target.closest("[data-pick]");
    if (b && b.dataset.rn === "approve") {
      if (!confirm("Make the Full HD final (1920x1080) from this draft? It takes several minutes on the render service.")) return;
      b.disabled = true;
      try { await api("/v1/renders/" + b.dataset.id + "/approve", { method: "POST" }); toast("Final started"); await loadJob(); }
      catch (e) { fail(e); b.disabled = false; }
    } else if (b && b.dataset.rn === "reuse") {
      const d = R.renders.find(r => r.id === +b.dataset.id);
      if (d) { sceneSel.value = d.scene_type; renderFields(d.options); root.scrollIntoView({ behavior: "smooth", block: "start" }); }
    } else if (card && !ev.target.closest("a")) {
      R.current = +card.dataset.pick; renderCurrent();
      $("#rnCurrent").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });

  jobSel.addEventListener("change", () => { localStorage.setItem("co.rnjob", jobSel.value); R.current = null; updateButtons(); loadJob(); });
  sceneSel.addEventListener("change", () => { localStorage.setItem("co.rnscene", sceneSel.value); renderFields(); });

  async function enter() {
    fillJobs();
    if (!R.opts || !R.opts.ok) await loadOptions();
    updateButtons();
    loadJob();
  }
  window.addEventListener("co:tab", ev => { if (ev.detail === "rendering") enter(); else clearTimeout(R.timer); });
  window.CoRendering = { enter, reload: loadJob };
})();
