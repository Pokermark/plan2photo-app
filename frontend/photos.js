/* Contractor Ops - Job Photos (Phase 12, v7.4.0). Vanilla JS; uses app.js helpers ($, $$, esc, api, S, can, toast, fail).
   Field crew: pick (or auto-selected) job -> Take Photo / Choose from Library -> Send Photo. Nothing else is required.
   Office roles also get a filterable gallery of every company photo. The server enforces who may see / delete what. */
"use strict";
(function () {
  const root = $("#tab-photos");
  if (!root) return;
  const MAX_EDGE = 1600, QUALITY = 0.82, MAX_BYTES = 10 * 1024 * 1024;
  const CATS = { progress: "Progress", issue: "Issue", delivery: "Delivery", inspection: "Inspection", safety: "Safety", before_after: "Before / After", other: "Other" };
  const PILLS = ["progress", "issue", "delivery", "inspection", "safety", "before_after"];
  const PH = { staged: [], cat: "progress", gps: null, gpsAsked: false, sending: false, loaded: false, photos: [], uploaders: {}, doneT: null };
  const jobSel = $("#phJob"), sendBtn = $("#phSend"), stage = $("#phStage"), noteIn = $("#phNote"), done = $("#phDone");

  /* ---------- GPS: attached silently when allowed, never blocks ---------- */
  function askGps() {
    if (!navigator.geolocation) return;
    try {
      navigator.geolocation.getCurrentPosition(pos => { PH.gps = { lat: pos.coords.latitude, lng: pos.coords.longitude, at: Date.now() }; },
        () => {}, { enableHighAccuracy: false, timeout: 4000, maximumAge: 120000 });
    } catch (_) {}
  }
  const gpsNow = () => (PH.gps && Date.now() - PH.gps.at < 10 * 60 * 1000 ? PH.gps : null);

  /* ---------- jobs + auto-select the job I'm clocked into ---------- */
  function fillJobs() {
    const keep = jobSel.value;
    const active = (S.jobs || []).filter(j => j.status !== "completed"), rest = (S.jobs || []).filter(j => j.status === "completed");
    const opt = j => '<option value="' + j.id + '">' + esc(j.job_number) + " - " + esc(j.name) + "</option>";
    jobSel.innerHTML = '<option value="">Pick the job...</option>' + active.map(opt).join("") + (rest.length ? '<optgroup label="Completed">' + rest.map(opt).join("") + "</optgroup>" : "");
    const gal = $("#phFJob"), gk = gal.value;
    gal.innerHTML = '<option value="">All jobs</option>' + (S.jobs || []).map(opt).join(""); gal.value = gk;
    if (keep && [...jobSel.options].some(o => o.value === keep)) jobSel.value = keep;
  }
  async function autoJob() {
    let note = "", chosen = "";
    if (can("timeclock.use", "timeclock.view_all")) {
      try {
        const r = await api("/v1/timeclock/active");
        const pu = r && r.active_punch;
        if (pu && pu.job_id && [...jobSel.options].some(o => o.value === String(pu.job_id))) {
          chosen = String(pu.job_id); note = "\u2713 Job picked for you - you're clocked in here.";
        }
      } catch (e) { /* offline or no punch: fall back to the dropdown */ }
    }
    if (!chosen) {
      const last = localStorage.getItem("co.phjob");
      if (last && [...jobSel.options].some(o => o.value === last)) chosen = last;
    }
    if (chosen && (!jobSel.value || note)) jobSel.value = chosen;
    $("#phJobHint").textContent = note;
    updateSend();
  }

  /* ---------- photo handling: shrink on the phone so weak signal still works ---------- */
  function shrink(file) {
    return new Promise(resolve => {
      const url = URL.createObjectURL(file), img = new Image();
      img.onload = () => {
        try {
          const w = img.naturalWidth || 1, h = img.naturalHeight || 1, k = Math.min(1, MAX_EDGE / Math.max(w, h));
          const c = document.createElement("canvas");
          c.width = Math.max(1, Math.round(w * k)); c.height = Math.max(1, Math.round(h * k));
          const ctx = c.getContext("2d");
          ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, c.width, c.height);
          ctx.drawImage(img, 0, 0, c.width, c.height);
          c.toBlob(b => { URL.revokeObjectURL(url); b ? resolve({ blob: b, name: "photo.jpg" }) : fallback(); }, "image/jpeg", QUALITY);
        } catch (_) { URL.revokeObjectURL(url); fallback(); }
      };
      img.onerror = () => { URL.revokeObjectURL(url); fallback(); };
      const fallback = () => resolve(/^image\/(jpeg|png|webp|gif)$/.test(file.type) && file.size <= MAX_BYTES ? { blob: file, name: file.name || "photo" } : null);
      img.src = url;
    });
  }
  async function addFiles(files) {
    const list = [...files].filter(f => f && (!f.type || /^image\//.test(f.type)));
    if (!list.length) return;
    sendBtn.disabled = true; sendBtn.textContent = "Getting photo ready\u2026";
    for (const f of list) {
      const s = await shrink(f);
      if (!s) { toast("Couldn't read one of those photos", true); continue; }
      s.url = URL.createObjectURL(s.blob); PH.staged.push(s);
    }
    done.hidden = true; renderStage(); askGps();
  }
  function renderStage() {
    stage.innerHTML = PH.staged.map((s, i) => '<span class="phchip"><img src="' + s.url + '" alt="Photo ' + (i + 1) + '"><button type="button" class="phx" data-i="' + i + '" aria-label="Remove photo">&times;</button></span>').join("");
    stage.hidden = !PH.staged.length;
    updateSend();
  }
  function updateSend() {
    const n = PH.staged.length;
    sendBtn.textContent = PH.sending ? "Sending\u2026" : n > 1 ? "Send " + n + " Photos" : "Send Photo";
    sendBtn.disabled = PH.sending || !n || !jobSel.value;
    $("#phNeed").textContent = !n ? "Take or choose a photo to send." : !jobSel.value ? "Pick the job, then tap Send." : "";
  }
  stage.addEventListener("click", e => {
    const b = e.target.closest(".phx"); if (!b) return;
    const [s] = PH.staged.splice(+b.dataset.i, 1); if (s) URL.revokeObjectURL(s.url);
    renderStage();
  });
  ["#phCam", "#phLib"].forEach(q => $(q).addEventListener("change", async e => { const fs = e.target.files; await addFiles(fs); e.target.value = ""; }));
  jobSel.addEventListener("change", () => { localStorage.setItem("co.phjob", jobSel.value); $("#phJobHint").textContent = ""; updateSend(); });

  /* ---------- category pills (optional; tap again to clear back to Progress) ---------- */
  $("#phPills").innerHTML = PILLS.map(c => '<button type="button" class="phpill' + (c === "progress" ? " on" : "") + '" data-c="' + c + '" aria-pressed="' + (c === "progress") + '">' + CATS[c] + "</button>").join("");
  $("#phPills").addEventListener("click", e => {
    const b = e.target.closest(".phpill"); if (!b) return;
    PH.cat = b.classList.contains("on") && b.dataset.c !== "progress" ? "progress" : b.dataset.c;
    $$(".phpill").forEach(x => { x.classList.toggle("on", x.dataset.c === PH.cat); x.setAttribute("aria-pressed", String(x.dataset.c === PH.cat)); });
  });

  /* ---------- send ---------- */
  async function send() {
    if (PH.sending || !PH.staged.length || !jobSel.value) return;
    PH.sending = true; updateSend();
    const total = PH.staged.length; let ok = 0;
    const gps = gpsNow(), note = noteIn.value.trim().slice(0, 500);
    try {
      while (PH.staged.length) {
        const s = PH.staged[0], fd = new FormData();
        fd.append("job_id", jobSel.value); fd.append("category", PH.cat);
        if (note) fd.append("caption", note);
        if (gps) { fd.append("lat", String(gps.lat)); fd.append("lng", String(gps.lng)); }
        fd.append("photo", s.blob, s.name);
        await api("/v1/job-photos", { method: "POST", body: fd });
        URL.revokeObjectURL(s.url); PH.staged.shift(); ok++; renderStage();
      }
      noteIn.value = ""; PH.cat = "progress"; $$(".phpill").forEach(x => x.classList.toggle("on", x.dataset.c === "progress"));
      showDone(ok === 1 ? "Photo sent!" : ok + " photos sent!");
      loadGallery().catch(() => {});
    } catch (e) {
      if (e.message !== "401") toast(e.offline ? "No signal - your photo is still here. Tap Send again when you have bars." : e.message, true);
      if (ok) showDone(ok + " of " + total + " sent");
    } finally { PH.sending = false; updateSend(); }
  }
  function showDone(msg) {
    done.textContent = "\u2713 " + msg; done.hidden = false;
    if (navigator.vibrate) try { navigator.vibrate(60); } catch (_) {}
    clearTimeout(PH.doneT); PH.doneT = setTimeout(() => (done.hidden = true), 6000);
  }
  sendBtn.addEventListener("click", send);

  /* ---------- gallery ---------- */
  const office = () => can("photos.view_all");
  const canDelete = ph => !!S.me && (["owner", "pm"].includes(S.me.role) || (S.me.user_id != null && ph.uploaded_by_user_id === S.me.user_id));
  function fmt(iso) {
    const d = new Date(iso);
    return d.toLocaleDateString([], { month: "short", day: "numeric" }) + ", " + d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }
  async function loadGallery() {
    const q = new URLSearchParams({ limit: "100" });
    const j = $("#phFJob").value, c = $("#phFCat").value, u = $("#phFUser").value;
    if (j) q.set("job_id", j); if (c) q.set("category", c); if (u && office()) q.set("uploaded_by_user_id", u);
    PH.photos = await api("/v1/job-photos?" + q.toString());
    PH.photos.forEach(p => { if (p.uploaded_by_user_id != null) PH.uploaders[p.uploaded_by_user_id] = p.uploaded_by_name; });
    if (office()) {
      const sel = $("#phFUser"), keep = sel.value;
      sel.innerHTML = '<option value="">Everyone</option>' + Object.entries(PH.uploaders).sort((a, b) => a[1].localeCompare(b[1])).map(([id, n]) => '<option value="' + id + '">' + esc(n) + "</option>").join("");
      sel.value = keep;
    }
    renderGrid();
  }
  function renderGrid() {
    $("#phGrid").innerHTML = PH.photos.length ? PH.photos.map(p => '<button type="button" class="phcard" data-id="' + p.id + '" aria-label="Open photo from ' + esc(p.job_name || "job") + '">' +
      '<img src="' + esc(p.image_url) + '" alt="' + esc(p.job_name || "Job photo") + '" loading="lazy">' +
      '<span class="phbadge ' + esc(p.category) + '">' + esc(CATS[p.category] || p.category) + "</span>" +
      '<span class="phmeta"><b>' + esc(p.job_name || "") + "</b><small>" + esc(p.uploaded_by_name) + " &middot; " + esc(fmt(p.created_at)) + "</small>" +
      (p.caption ? "<em>" + esc(p.caption) + "</em>" : "") + "</span></button>").join("")
      : '<p class="fine phempty">No photos yet. Snap the first one above.</p>';
  }
  ["#phFJob", "#phFCat", "#phFUser"].forEach(q => $(q).addEventListener("change", () => loadGallery().catch(fail)));
  $("#phGrid").addEventListener("click", e => { const c = e.target.closest(".phcard"); if (c) openBox(+c.dataset.id); });

  /* ---------- lightbox ---------- */
  function openBox(id) {
    const p = PH.photos.find(x => x.id === id); if (!p) return;
    const m = document.createElement("div");
    m.className = "photomodal phbox"; m.setAttribute("role", "dialog"); m.setAttribute("aria-label", "Job photo");
    m.innerHTML = '<div class="phboxin"><img alt="' + esc(p.job_name || "Job photo") + '" src="' + esc(p.image_url) + '">' +
      '<div class="phboxcap"><b>' + esc(p.job_number || "") + " " + esc(p.job_name || "") + '</b> <span class="phbadge ' + esc(p.category) + ' inl">' + esc(CATS[p.category] || p.category) + "</span>" +
      "<div>" + esc(p.uploaded_by_name) + " &middot; " + esc(fmt(p.created_at)) + "</div>" + (p.caption ? "<div>" + esc(p.caption) + "</div>" : "") +
      (p.lat != null && p.lng != null ? '<div><a target="_blank" rel="noopener" href="https://www.openstreetmap.org/?mlat=' + p.lat + "&mlon=" + p.lng + '#map=18/' + p.lat + "/" + p.lng + '">&#128205; View on map</a></div>' : "") +
      '<div class="phboxbtns"><button type="button" class="ghost" data-act="close">Close</button>' + (canDelete(p) ? '<button type="button" class="danger" data-act="del">Delete</button>' : "") + "</div></div></div>";
    const close = () => { m.remove(); document.removeEventListener("keydown", onKey); };
    const onKey = ev => { if (ev.key === "Escape") close(); };
    m.addEventListener("click", async ev => {
      const act = ev.target.closest("[data-act]");
      if (ev.target === m || (act && act.dataset.act === "close")) return close();
      if (act && act.dataset.act === "del") {
        if (!confirm("Delete this photo?")) return;
        try { await api("/v1/job-photos/" + p.id, { method: "DELETE" }); close(); toast("Photo deleted"); await loadGallery(); } catch (e) { fail(e); }
      }
    });
    document.addEventListener("keydown", onKey); document.body.appendChild(m);
  }

  /* ---------- lifecycle ---------- */
  async function enter() {
    fillJobs(); askGps();
    $("#phFUserWrap").hidden = !office();
    await autoJob();
    try { await loadGallery(); } catch (e) { fail(e); }
  }
  window.addEventListener("co:tab", ev => { if (ev.detail === "photos" && S.me) enter(); });
  window.addEventListener("co:signed-in", () => { fillJobs(); if (document.body.dataset.tab === "photos") enter(); });
  window.addEventListener("co:signed-out", () => {
    PH.staged.forEach(s => URL.revokeObjectURL(s.url)); PH.staged = []; PH.photos = []; PH.uploaders = {}; renderStage(); renderGrid(); done.hidden = true;
  });
  renderStage(); renderGrid();
})();
