/* Calhoun Field app (v8.15.0): the small phone app for field crews.
   Clock in / out, receipts, job photos and short notes - and nothing else. It uses the same sign-in and the same server
   endpoints as Contractor Ops (time clock, receipts + OCR, job photos), plus /v1/field/* for the job list, notes and
   "my recent entries". Entries made with no signal are saved on the phone (IndexedDB) and sent when the signal is back. */
"use strict";
const L = s => s;                                   /* marks a string for the Spanish dictionary (field_i18n.js) */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const tt = (k, p) => (window.FieldT ? window.FieldT(k, p) : k);
const F = { me: null, jobs: [], punch: null, pending: 0, mode: "in", photos: {}, busy: false, recent: [], timer: null };
const LS = { job: "field.job", jobs: "field.jobs", gps: "field.gps", recent: "field.recent", punch: "field.punch" };
const lsGet = (k, d) => { try { const v = localStorage.getItem(k); return v == null ? d : v; } catch (_) { return d; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (_) {} };
const jget = (k, d) => { try { return JSON.parse(lsGet(k, "")) || d; } catch (_) { return d; } };

/* ---------- small helpers ---------- */
let toastT;
function toast(msg, err = false) {
  const t = $("#toast"); t.textContent = msg; t.className = "show" + (err ? " err" : "");
  clearTimeout(toastT); toastT = setTimeout(() => (t.className = ""), 4200);
}
async function api(path, opts = {}) {
  let res;
  const headers = Object.assign({ "X-Channel": "web", "X-Client": "field-app" }, opts.headers || {});
  try { res = await fetch(path, Object.assign({ credentials: "same-origin" }, opts, { headers })); }
  catch (_) { const e = new Error("offline"); e.offline = true; throw e; }
  if (res.status === 401) { if (path !== "/v1/auth/me") showLogin(L("Your session ended. Please sign in again.")); const e = new Error("401"); e.auth = true; throw e; }
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
      if (res.status === 403 && window.FirstLogin) window.FirstLogin.onForbidden(j); } catch (_) {}
    const e = new Error(msg); e.status = res.status; throw e;
  }
  return (res.headers.get("content-type") || "").includes("json") ? res.json() : res;
}
const fail = e => { if (!e.auth) toast(e.offline ? tt("offline") : e.message, true); };
const pad2 = n => String(n).padStart(2, "0");
const hms = ms => { const s = Math.max(0, Math.floor(ms / 1000)); return pad2(Math.floor(s / 3600)) + ":" + pad2(Math.floor(s / 60) % 60) + ":" + pad2(s % 60); };
const today = () => { const d = new Date(); return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()); };
const clockTime = iso => iso ? new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "";
const dayTime = iso => iso ? new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" }) + " " + clockTime(iso) : "";
const uuid = () => (crypto.randomUUID ? crypto.randomUUID() : "n" + Date.now() + Math.random().toString(16).slice(2));
const can = (...p) => !!F.me && p.some(x => (F.me.permissions || []).includes(x));

/* Phone photos are huge: draw onto a canvas and send a smaller JPEG so it uploads on weak signal. */
function shrinkPhoto(file, max, q) {
  return new Promise((resolve, reject) => {
    if (!file || !/^image\//.test(file.type || "image/")) return reject(new Error(tt("takePhotoErr")));
    const url = URL.createObjectURL(file), img = new Image();
    img.onload = () => {
      try {
        const k = Math.min(1, max / Math.max(img.naturalWidth || 1, img.naturalHeight || 1));
        const c = document.createElement("canvas");
        c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        const data = c.toDataURL("image/jpeg", q);
        URL.revokeObjectURL(url);
        c.toBlob(blob => resolve({ b64: data.split(",")[1], mime: "image/jpeg", url: data, blob }), "image/jpeg", q);
      } catch (e) { URL.revokeObjectURL(url); reject(e); }
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error(tt("photoRead"))); };
    img.src = url;
  });
}
/* ---------- offline queue (IndexedDB) ---------- */
const OQ_DB = "calhoun-field", OQ_STORE = "queue";
let syncing = false;
function oqOpen() {
  return new Promise((resolve, reject) => {
    const r = indexedDB.open(OQ_DB, 1);
    r.onupgradeneeded = () => { if (!r.result.objectStoreNames.contains(OQ_STORE)) r.result.createObjectStore(OQ_STORE, { keyPath: "id", autoIncrement: true }); };
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error);
  });
}
async function oqRun(mode, fn) {
  const db = await oqOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(OQ_STORE, mode), req = fn(tx.objectStore(OQ_STORE));
    tx.oncomplete = () => { db.close(); resolve(req ? req.result : undefined); };
    tx.onerror = () => { db.close(); reject(tx.error); };
  });
}
const queueAll = async () => { try { return (await oqRun("readonly", st => st.getAll())) || []; } catch (_) { return []; } };
const queueDel = id => oqRun("readwrite", st => st.delete(id));
const queuePut = item => oqRun("readwrite", st => st.put(item));
/* kind: punch_in / punch_out {body}, receipt {fields, file, fileName}, photo {body}, note {body}, dailylog {body} (v8.28.0) */
async function queueAdd(item) {
  item.queued_at = new Date().toISOString();
  item.user = F.me ? F.me.username : null;
  await oqRun("readwrite", st => st.add(item));
  await updateSyncBar();
}
async function sendQueued(item) {
  const h = { "X-Channel": "web", "X-Client": "field-app", "X-Offline-Queued-At": item.queued_at };
  const json = { ...h, "Content-Type": "application/json" };
  if (item.kind === "punch_in" || item.kind === "punch_out")
    return fetch(item.kind === "punch_in" ? "/v1/timeclock/clock-in" : "/v1/timeclock/clock-out", { method: "POST", headers: json, body: JSON.stringify(item.body), credentials: "same-origin" });
  if (item.kind === "receipt") {
    const fd = new FormData();
    Object.entries(item.fields).forEach(([k, v]) => fd.append(k, v));
    if (item.file) fd.append("file", item.file, item.fileName || "receipt.jpg");
    return fetch("/v1/receipts", { method: "POST", body: fd, headers: h, credentials: "same-origin" });
  }
  if (item.kind === "photo") return fetch("/v1/job-photos", { method: "POST", headers: json, body: JSON.stringify(item.body), credentials: "same-origin" });
  if (item.kind === "dailylog") return fetch("/v1/field/daily-log", { method: "POST", headers: json, body: JSON.stringify(item.body), credentials: "same-origin" });
  return fetch("/v1/field/notes", { method: "POST", headers: json, body: JSON.stringify(item.body), credentials: "same-origin" });
}
async function syncQueue(manual = false) {
  if (syncing) return;
  if (!navigator.onLine) { if (manual) toast(tt("stillOffline"), true); return; }
  syncing = true;
  let sent = 0, rejected = 0;
  try {
    for (const item of await queueAll()) {
      if (item.error && !manual) continue;
      let res;
      try { res = await sendQueued(item); } catch (_) { break; }                 /* network still down */
      if (res.ok) { await queueDel(item.id); sent++; continue; }
      if (res.status === 401) { showLogin(L("Sign in again to send your saved entries.")); break; }
      if ([408, 429, 500, 502, 503, 504].includes(res.status)) break;            /* try again later */
      let msg = res.statusText;
      try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch (_) {}
      item.error = msg; await queuePut(item); rejected++;
    }
  } finally { syncing = false; }
  await updateSyncBar();
  if (sent) { toast(tt("synced", { n: sent })); reloadAll(); }
  if (rejected) toast(tt("rejected", { n: rejected }), true);
}
const queueLabel = i => ({ punch_in: tt("qIn"), punch_out: tt("qOut"), receipt: tt("qReceipt"), photo: tt("qPhoto"), note: tt("qNote") }[i.kind] || i.kind);
async function updateSyncBar() {
  const items = await queueAll();
  const bar = $("#syncBar");
  bar.hidden = !items.length;
  $("#syncN").textContent = items.length;
  $("#syncErr").innerHTML = items.filter(i => i.error).map(i => "<div>&#9888; " + esc(queueLabel(i)) + ": " + esc(i.error) +
    " <button type='button' class='btn small' data-oq-del='" + i.id + "'>" + esc(tt("discard")) + "</button></div>").join("");
  window.dispatchEvent(new Event("field:queue"));
}
document.addEventListener("click", async ev => {
  if (ev.target.closest("#syncNow")) { await syncQueue(true); return; }
  const d = ev.target.closest("[data-oq-del]");
  if (d && confirm(tt("discardAsk"))) { await queueDel(+d.dataset.oqDel); updateSyncBar(); }
});
function setNet() {
  const b = $("#fNet"), on = navigator.onLine;
  b.hidden = on; b.textContent = on ? "" : tt("offlineBanner");
}
window.addEventListener("online", () => { setNet(); syncQueue(); });
window.addEventListener("offline", setNet);

/* ---------- sign in ---------- */
function showView(id) { ["loginView", "noAccessView", "homeView"].forEach(v => ($("#" + v).hidden = v !== id)); }
function showLogin(msg) {
  F.me = null; showView("loginView"); $("#loginMsg").textContent = msg || "";
  $("#fUser").textContent = ""; closeSheets();
}
$("#loginForm").addEventListener("submit", async ev => {
  ev.preventDefault();
  const f = ev.target, btn = $("button[type=submit]", f); btn.disabled = true; $("#loginMsg").textContent = "";
  try {
    const res = await fetch("/v1/auth/login", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: f.username.value.trim(), password: f.password.value }) });
    const j = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(j.detail || res.statusText);
    f.password.value = "";
    await boot();
  } catch (err) { $("#loginMsg").textContent = err.message === "Failed to fetch" ? tt("offlineSignin") : err.message; }
  finally { btn.disabled = false; }
});
async function signOut() {
  try { await fetch("/v1/auth/logout", { method: "POST", credentials: "same-origin" }); } catch (_) {}
  if (navigator.serviceWorker && navigator.serviceWorker.controller) navigator.serviceWorker.controller.postMessage("clear-api-cache");
  ["jobs", "recent", "punch"].forEach(k => { try { localStorage.removeItem(LS[k]); } catch (_) {} });
  showLogin(tt("signedOut"));
}
$("#logoutBtn").addEventListener("click", signOut);
$("#noAccessOut").addEventListener("click", signOut);

/* ---------- home ---------- */
function jobLabel(j) { return j ? j.job_number + " - " + j.name : ""; }
function jobById(id) { return F.jobs.find(j => String(j.id) === String(id)); }
async function loadJobs() {
  try { F.jobs = await api("/v1/field/jobs"); lsSet(LS.jobs, JSON.stringify(F.jobs)); }
  catch (e) { if (e.auth) throw e; F.jobs = jget(LS.jobs, []); }
  const opts = F.jobs.length ? F.jobs.map(j => "<option value='" + j.id + "'>" + esc(jobLabel(j)) + "</option>").join("") : "<option value=''>" + esc(tt("noJobs")) + "</option>";
  ["#ckJob", "#rcJob", "#phJob", "#ntJob", "#dlJob"].forEach(s => { const el = $(s), v = el.value; el.innerHTML = opts; el.value = v || lsGet(LS.job, ""); if (!el.value && F.jobs[0]) el.value = F.jobs[0].id; });
}
/* Which punch is open? The server's, then replay anything saved on the phone (in order). */
async function currentPunch() {
  let server = null, got = false;
  try { const r = await api("/v1/timeclock/active"); server = r.active_punch; got = true; lsSet(LS.punch, JSON.stringify(server)); }
  catch (e) { if (e.auth) throw e; if (e.status === 403 || e.status === 422) server = null; else server = jget(LS.punch, null); }
  let cur = server ? { p: server } : null, pending = 0;
  for (const it of await queueAll()) {
    if (!String(it.kind).startsWith("punch_")) continue;
    pending++;
    if (it.kind === "punch_in") cur = { p: { job_id: it.body.job_id, clock_in_at: it.body.clock_in_at, work_description: it.body.work_description, local: true } };
    else cur = null;
  }
  return { cur, pending, got };
}
async function renderHome() {
  const st = await currentPunch();
  F.punch = st.cur ? st.cur.p : null; F.pending = st.pending;
  const on = !!F.punch, card = $("#statusCard");
  card.classList.toggle("off", !on);
  const badge = $("#stBadge"); badge.className = "stbadge " + (on ? "on" : "off"); badge.textContent = on ? tt("onClock") : tt("offClock");
  const job = on ? (jobById(F.punch.job_id) || { job_number: F.punch.job_number, name: F.punch.job_name }) : null;
  $("#stJob").textContent = on ? (jobLabel(job) || ("#" + F.punch.job_id)) : tt("pickJob");
  const pc = on && F.punch.csi_division ? (jobCodes(F.punch.job_id).find(c => c.code === F.punch.csi_division) || { code: F.punch.csi_division, title: F.punch.csi_title || "" }) : null;
  $("#stCode").textContent = pc ? tt("costCode", { c: codeText(pc) }) : "";
  $("#stSub").textContent = st.pending ? tt("pendingPunch", { n: st.pending }) : (on && F.punch.clock_in_at ? tt("since", { t: clockTime(F.punch.clock_in_at) }) : "");
  const b = $("#btnClock"); b.classList.toggle("out", on); $("#btnClockLbl").textContent = on ? tt("clockOut") : tt("clockIn");
  clearInterval(F.timer); tick();
  if (on) F.timer = setInterval(tick, 1000);
  $("#btnReceipt").hidden = !can("receipts.submit"); $("#btnPhoto").hidden = !can("photos.upload"); $("#btnNote").hidden = !can("dailylogs.write");
  $("#btnDaily").hidden = !can("dailylogs.write"); checkAsk();
  $("#btnClock").hidden = !can("timeclock.use");
}
function tick() { $("#stTimer").textContent = F.punch && F.punch.clock_in_at ? hms(Date.now() - Date.parse(F.punch.clock_in_at)) : "00:00:00"; }

const RTYPE = { punch: "\u23F1", receipt: "\uD83E\uDDFE", photo: "\uD83D\uDCF7", note: "\uD83D\uDCDD" };
function recentRow(r) {
  let title = "", meta = r.job || "";
  if (r.type === "punch") {
    title = r.clock_out_at ? tt("rPunchDone", { a: clockTime(r.clock_in_at), b: clockTime(r.clock_out_at), h: r.hours }) : tt("rPunchOpen", { a: clockTime(r.clock_in_at) });
  } else if (r.type === "receipt") title = tt("rReceipt", { v: r.vendor, a: Number(r.amount).toFixed(2) });
  else if (r.type === "photo") title = tt("rPhoto") + (r.detail ? ": " + r.detail : "");
  else title = tt("rNote") + ": " + (r.detail || "").slice(0, 90);
  const tag = r.status && r.status !== "sent" ? "<span class='tag'>" + esc(tt("st_" + r.status)) + "</span>" : "";
  return "<li>" + tag + "<b>" + RTYPE[r.type] + " " + esc(title) + "</b><span class='meta'>" + esc(dayTime(r.when)) + (meta ? " \u00b7 " + esc(meta) : "") + "</span></li>";
}
async function renderRecent() {
  try { F.recent = await api("/v1/field/recent?limit=12"); lsSet(LS.recent, JSON.stringify(F.recent)); }
  catch (e) { if (e.auth) throw e; F.recent = jget(LS.recent, []); }
  const waiting = (await queueAll()).slice().reverse().map(i => "<li><span class='tag wait'>" + esc(tt("waiting")) + "</span><b>" + esc(queueLabel(i)) + "</b>" +
    "<span class='meta'>" + esc(dayTime(i.queued_at)) + "</span></li>").join("");
  $("#recentList").innerHTML = waiting + F.recent.map(recentRow).join("");
  $("#recentEmpty").hidden = !!(waiting || F.recent.length);
}
/* v8.27.0: my hours this week (Mon-Sun) from my own clock punches - hours only, never pay */
F.wk = 0; F.week = null;
const hh = n => (Math.round(Number(n || 0) * 100) / 100).toFixed(2);
function paintWeek() {
  const w = F.week, box = $("#myWeek");
  if (!box) return;
  if (!w) { box.hidden = true; return; }
  box.hidden = !can("timeclock.use");
  $("#wkTitle").textContent = w.offset === 0 ? tt("wkThis") : w.offset === -1 ? tt("wkLast") : tt("wkAgo", { n: -w.offset });
  const loc = (window.i18n && window.i18n.lang && window.i18n.lang() === "es") ? "es-US" : "en-US";
  const f = d => new Date(d + "T12:00:00").toLocaleDateString(loc, { month: "short", day: "numeric" });
  $("#wkRange").textContent = f(w.week_start) + " – " + f(w.week_end);
  $("#wkPrev").disabled = w.offset <= -12; $("#wkNext").disabled = w.offset >= 0;
  if (!w.linked) { $("#wkTotal").textContent = ""; $("#wkDays").innerHTML = ""; $("#wkNote").textContent = tt("wkNoLink"); return; }
  $("#wkTotal").innerHTML = "<b>" + esc(tt("wkTotal", { h: hh(w.total_hours) })) + "</b>" + (w.overtime_hours > 0 ? "<span class='wkot'>" + esc(tt("wkOt", { r: hh(w.regular_hours), o: hh(w.overtime_hours) })) + "</span>" : "") +
    (w.open_punch ? "<span class='wkon'>" + esc(tt("wkOn")) + "</span>" : "");
  const todayIso = new Date().toLocaleDateString("en-CA");
  $("#wkDays").innerHTML = w.days.map((d, i) => "<li class='" + (d.date === todayIso ? "today " : "") + (d.hours ? "has" : "") + "'><span class='wkd'>" + esc(tt(["d0", "d1", "d2", "d3", "d4", "d5", "d6"][i])) + "</span><span class='wkn'>" + esc(f(d.date)) + "</span><b>" +
    (d.hours ? hh(d.hours) : "–") + "</b>" + (d.entries.length ? "<small>" + esc([...new Set(d.entries.map(e => e.job.split(" - ")[0]))].join(", ")) + "</small>" : "") + "</li>").join("");
  $("#wkNote").textContent = (F.weekOff ? tt("wkOff") + " " : "") + (w.total_hours ? tt("wkApproved", { a: hh(w.approved_hours), p: hh(w.pending_hours) }) + " " : "") + tt("wkNote");
}
async function renderWeek() {
  if (!can("timeclock.use")) { $("#myWeek").hidden = true; return; }
  try { F.week = await api("/v1/field/my-week?offset=" + F.wk); F.weekOff = false; if (F.wk === 0) lsSet("field.week", JSON.stringify(F.week)); }
  catch (e) { if (e.auth) throw e; if (F.wk === 0) { F.week = jget("field.week", null); F.weekOff = true; } }
  paintWeek();
}
async function reloadAll() {
  if (!F.me) return;
  try { await loadJobs(); await renderHome(); await renderRecent(); await renderWeek(); } catch (e) { fail(e); }
}
window.refreshAll = () => { if (F.me) { renderHome(); renderRecent(); renderWeek().catch(() => {}); } };           /* called by the language toggle */
window.addEventListener("field:queue", () => { if (F.me) { renderHome(); renderRecent(); } });

/* ---------- sheets ---------- */
function openSheet(id) { closeSheets(); $("#" + id).hidden = false; $("#" + id).scrollTop = 0; document.body.style.overflow = "hidden"; }
function closeSheets() { $$(".sheet").forEach(s => (s.hidden = true)); document.body.style.overflow = ""; }
document.addEventListener("click", e => { if (e.target.closest("[data-close]")) closeSheets(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") closeSheets(); });
function setPhoto(slot, file, prevSel, lblSel, btnSel, doneText, idleText) {
  const lbl = $(lblSel);
  lbl.textContent = tt("processing");
  return shrinkPhoto(file, slot === "receipt" ? 1600 : 1280, slot === "receipt" ? 0.85 : 0.8).then(ph => {
    F.photos[slot] = ph; const pv = $(prevSel); pv.src = ph.url; pv.hidden = false;
    lbl.textContent = doneText; $(btnSel).classList.add("ok"); return ph;
  }).catch(err => { F.photos[slot] = null; lbl.textContent = idleText; $(btnSel).classList.remove("ok"); toast(err.message, true); return null; });
}
const pickJobDefault = () => (F.punch && jobById(F.punch.job_id) ? String(F.punch.job_id) : lsGet(LS.job, "") || (F.jobs[0] ? String(F.jobs[0].id) : ""));
function setJobSelects() { const v = pickJobDefault(); ["#rcJob", "#phJob", "#ntJob", "#ckJob", "#dlJob"].forEach(s => { if ([...$(s).options].some(o => o.value === v)) $(s).value = v; }); }

/* clock in / out */
/* Cost code (Auto-CSI from plain words, from the job's budget) - used by the clock sheet and the receipt sheet. */
const codeTitle = t => (window.i18n && window.i18n.tr ? window.i18n.tr(t || "") : t || "");
const codeText = c => c.code + " " + codeTitle(c.title);
const jobCodes = id => { const j = jobById(id); return j && j.codes ? j.codes : []; };
const S_ = { clock: { sug: null, seq: 0, t: 0 }, rc: { sug: null, seq: 0, t: 0 } };
function paintCodes(kind) {
  const cfg = kind === "rc" ? { sel: "#rcCode", pill: "#rcCsiPill", job: "#rcJob", wrap: "#rcCsiWrap" } : { sel: "#ckCode", pill: "#ckCsiPill", job: "#ckJob", wrap: "#ckCsiWrap" };
  const st = S_[kind], sel = $(cfg.sel), keep = sel.value;
  const jid = kind === "clock" && F.mode === "out" ? (F.punch && F.punch.job_id) : $(cfg.job).value, codes = jobCodes(jid), job = jobById(jid);
  const auto = st.sug ? tt("codeAuto", { c: codeText(st.sug) }) : tt("codeAutoNone");
  sel.innerHTML = "<option value=''>" + esc(auto) + "</option>" + codes.map(c => "<option value='" + esc(c.code) + "'>" + esc(codeText(c)) + "</option>").join("");
  sel.value = codes.some(c => c.code === keep) ? keep : "";
  const pick = codes.find(c => c.code === sel.value), pill = $(cfg.pill);
  let msg, cls = "csipill";
  if (pick) { msg = tt("codeChosen", { c: codeText(pick) }); }
  else if (st.sug) { msg = tt("codeSuggested", { c: codeText(st.sug) }) + (st.sug.confidence === "low" ? " - " + tt("codeCheck") : ""); if (st.sug.confidence === "low") cls += " low"; }
  else msg = st.offline ? tt("codeOffline") : tt(kind === "rc" ? "codeHintRc" : "codeHint");
  pill.className = cls; pill.textContent = msg;
  if (!(kind === "clock" && F.mode === "out")) $(cfg.wrap).hidden = !job;
  if (job && !job.budget) pill.textContent += " " + tt("codeNoBudget");
}
function suggestCode(kind) {
  const st = S_[kind], jid = kind === "rc" ? $("#rcJob").value : $("#ckJob").value;
  const text = kind === "rc" ? ($("#rcDesc").value + " " + $("#rcVendor").value).trim() : $("#ckWhat").value.trim();
  clearTimeout(st.t); const mine = ++st.seq;
  if (!jid || !text) { st.sug = null; st.offline = false; paintCodes(kind); ckNeed(); return; }
  st.t = setTimeout(async () => {
    try {
      if (!navigator.onLine) { const e = new Error("offline"); e.offline = true; throw e; }
      const r = await api("/v1/field/csi-suggest?job_id=" + encodeURIComponent(jid) + "&text=" + encodeURIComponent(text.slice(0, 300)));
      if (mine !== st.seq) return;
      st.sug = r.suggestion; st.offline = false;
    } catch (e) { if (mine !== st.seq) return; st.sug = null; st.offline = !!e.offline; }
    paintCodes(kind); ckNeed();
  }, 350);
}
/* Location: a punch always carries GPS. States: none | getting | ok | denied | fail */
const G = { state: "none", gps: null, at: 0, why: "" };
const distFt = (a, b, c, d) => { const R = 20902231, r = x => x * Math.PI / 180, dl = r(c - a), dg = r(d - b);
  const h = Math.sin(dl / 2) ** 2 + Math.cos(r(a)) * Math.cos(r(c)) * Math.sin(dg / 2) ** 2; return 2 * R * Math.asin(Math.min(1, Math.sqrt(h))); };
const fmtFt = ft => ft >= 2000 ? (ft / 5280).toFixed(1) + " mi" : Math.round(ft).toLocaleString("en-US") + " ft";
const isIOS = () => /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
/* One position fix. Resolves {gps} or {err: denied | unavailable | timeout | unsupported}; never rejects. */
function readGps() {
  return new Promise(resolve => {
    if (!navigator.geolocation) return resolve({ err: "unsupported" });
    let done = false;
    const finish = v => { if (!done) { done = true; clearTimeout(guard); resolve(v); } };
    const guard = setTimeout(() => finish({ err: "timeout" }), 16000);
    try {
      navigator.geolocation.getCurrentPosition(
        pos => finish({ gps: { lat: +pos.coords.latitude.toFixed(6), lng: +pos.coords.longitude.toFixed(6), accuracy_m: Math.round(pos.coords.accuracy || 0) } }),
        e => finish({ err: e && e.code === 1 ? "denied" : e && e.code === 3 ? "timeout" : "unavailable" }),
        { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 });
    } catch (_) { finish({ err: "unsupported" }); }
  });
}
async function getLocation() {
  G.state = "getting"; paintGps();
  try {
    if (navigator.permissions && navigator.permissions.query) {
      const p = await navigator.permissions.query({ name: "geolocation" });
      if (p.state === "denied") { G.state = "denied"; G.gps = null; paintGps(); ckNeed(); return false; }
    }
  } catch (_) { /* some phones can't be asked: just try */ }
  const r = await readGps();
  if (r.gps) { G.gps = r.gps; G.at = Date.now(); G.state = "ok"; }
  else { G.gps = null; G.state = r.err === "denied" ? "denied" : "fail"; G.why = r.err; }
  paintGps(); ckNeed();
  return G.state === "ok";
}
function clockJob() { return F.mode === "out" ? (F.punch && jobById(F.punch.job_id)) : jobById($("#ckJob").value); }
/* outside the job's circle? -> {ft, radius} or null. Needs a job with site coordinates and a GPS fix. */
function fenceCheck(gps) {
  const j = clockJob();
  if (!gps || !j || j.site_lat == null || j.site_lng == null) return null;
  const ft = distFt(+j.site_lat, +j.site_lng, gps.lat, gps.lng), radius = j.geofence_radius_ft || 500;
  return ft > radius ? { ft: ft, radius: radius } : null;
}
function paintGps() {
  const note = $("#ckGpsNote"), help = $("#ckGpsHelp"), retry = $("#ckGpsRetry"), box = $("#ckGps");
  box.className = "gpsbox " + (G.state === "ok" ? "ok" : G.state === "getting" || G.state === "none" ? "wait" : "bad");
  retry.hidden = !(G.state === "denied" || G.state === "fail"); help.hidden = true;
  if (G.state === "getting" || G.state === "none") note.textContent = tt("gettingGps");
  else if (G.state === "ok") note.textContent = tt("gpsOk", { m: G.gps.accuracy_m || 0 });
  else if (G.state === "denied") { note.textContent = tt("gpsDeniedTitle"); help.hidden = false; help.textContent = tt(isIOS() ? "gpsHelpIos" : "gpsHelpAndroid"); }
  else { note.textContent = tt("gpsFail"); help.hidden = false; help.textContent = tt("gpsFailHelp"); }
  const out = fenceCheck(G.state === "ok" ? G.gps : null), fb = $("#ckFence");
  fb.hidden = !out;
  if (out) $("#ckFenceMsg").textContent = tt("fenceWarn", { d: fmtFt(out.ft), r: fmtFt(out.radius), w: F.mode === "out" ? tt("out") : tt("in") });
}
function ckNeed() {
  const out = F.mode === "out", pinOk = /^\d{4}$/.test($("#ckPin").value), photoOk = !!F.photos.clock, jobOk = out || !!$("#ckJob").value;
  const whatOk = out || !!$("#ckWhat").value.trim() || !!$("#ckCode").value;
  const fence = fenceCheck(G.state === "ok" ? G.gps : null), excuseOk = !fence || $("#ckExcuse").value.trim().length >= 3;
  const msg = [];
  if (!jobOk) msg.push(tt("needJob")); if (!whatOk) msg.push(tt("needWhat")); if (G.state !== "ok") msg.push(tt("needGps"));
  if (!excuseOk) msg.push(tt("needExcuse")); if (!pinOk) msg.push(tt("needPin")); if (!photoOk) msg.push(tt("needPhoto"));
  const el = $("#ckNeed"); el.textContent = msg.length ? tt("toClock", { w: out ? tt("out") : tt("in"), list: msg.join(" + ") }) : "\u2713 " + tt("ready");
  el.className = "need" + (msg.length ? "" : " ready");
  $("#ckSubmit").disabled = F.busy || msg.length > 0;
}
function openClock() {
  const out = !!F.punch; F.mode = out ? "out" : "in"; F.photos.clock = null;
  $("#ckTitle").textContent = out ? tt("clockOut") : tt("clockIn"); $("#ckSubmit").textContent = out ? tt("clockOut") : tt("clockIn");
  $("#ckJobWrap").hidden = out; $("#ckWhatWrap").hidden = out; $("#ckBreakWrap").hidden = !out; $("#ckJobShown").hidden = !out;
  if (out) { const j = jobById(F.punch.job_id) || { job_number: F.punch.job_number, name: F.punch.job_name }; $("#ckJobShown").textContent = jobLabel(j) || "#" + F.punch.job_id; }
  setJobSelects();
  $("#ckPin").value = ""; $("#ckPhoto").value = ""; $("#ckPrev").hidden = true; $("#ckPhotoBtn").classList.remove("ok");
  $("#ckPhotoLbl").textContent = tt("photoReq"); $("#ckWhat").value = ""; $("#ckExcuse").value = "";
  S_.clock.sug = null; S_.clock.offline = false; $("#ckCode").value = "";
  $$("#ckBreakChips .chip").forEach(c => c.classList.toggle("on", c.dataset.min === "0"));
  $("#ckCsiWrap").hidden = out;
  if (!out) paintCodes("clock");
  G.state = "none"; G.gps = null; paintGps();
  ckNeed(); openSheet("sheetClock");
  getLocation();                                        /* ask for the location right away so the person sees any problem before typing */
}
$("#ckGpsRetry").addEventListener("click", getLocation);
$("#ckPin").addEventListener("input", e => { e.target.value = e.target.value.replace(/\D/g, "").slice(0, 4); ckNeed(); });
$("#ckJob").addEventListener("change", () => { $("#ckCode").value = ""; suggestCode("clock"); paintGps(); ckNeed(); });
$("#ckWhat").addEventListener("input", () => { suggestCode("clock"); ckNeed(); });
$("#ckCode").addEventListener("change", () => { paintCodes("clock"); ckNeed(); });
$("#ckExcuse").addEventListener("input", ckNeed);
$("#ckPhoto").addEventListener("change", async e => { const f = e.target.files && e.target.files[0]; if (!f) return;
  await setPhoto("clock", f, "#ckPrev", "#ckPhotoLbl", "#ckPhotoBtn", tt("photoReady"), tt("photoReq")); ckNeed(); });
$("#ckBreakChips").addEventListener("click", e => { const c = e.target.closest(".chip"); if (!c) return; $$("#ckBreakChips .chip").forEach(x => x.classList.toggle("on", x === c)); });
$("#clockForm").addEventListener("submit", async ev => {
  ev.preventDefault(); if (F.busy) return;
  const out = F.mode === "out", tapped = new Date().toISOString();
  F.busy = true; ckNeed();
  try {
    /* a fresh location for THIS tap; if the phone can't give one right now, a fix from the last 2 minutes is still good */
    $("#ckGpsNote").textContent = tt("gettingGps");
    const r = await readGps();
    let gps = r.gps || (G.gps && Date.now() - G.at < 120000 ? G.gps : null);
    if (!gps) { G.state = r.err === "denied" ? "denied" : "fail"; G.gps = null; paintGps(); toast(tt("gpsBlocked"), true); return; }
    G.gps = gps; G.at = Date.now(); G.state = "ok"; paintGps();
    const fence = fenceCheck(gps), excuse = $("#ckExcuse").value.trim();
    if (fence && excuse.length < 3) { $("#ckExcuse").focus(); toast(tt("needExcuseToast"), true); return; }
    const what = $("#ckWhat").value.trim(), pick = $("#ckCode").value, pc = jobCodes($("#ckJob").value).find(c => c.code === pick);
    const body = Object.assign(out ? { break_minutes: +(($("#ckBreakChips .chip.on") || {}).dataset || {}).min || 0 }
      : { job_id: +$("#ckJob").value, work_description: what || (pc ? codeTitle(pc.title) : ""), ...(pick ? { csi_division: pick } : {}) }, gps);
    if (fence) body.outside_note = excuse;
    body.pin = $("#ckPin").value.trim(); body.photo_base64 = F.photos.clock.b64; body.photo_mime = F.photos.clock.mime;
    if (!out) lsSet(LS.job, String(body.job_id));
    try {
      if (!navigator.onLine) { const err = new Error("offline"); err.offline = true; throw err; }
      const res = await api(out ? "/v1/timeclock/clock-out" : "/v1/timeclock/clock-in", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const pu = res.punch || {}, outside = (out ? pu.clock_out_geofence_status : pu.clock_in_geofence_status) === "outside";
      const code = !out && pu.csi_division ? " " + tt("codeUsed", { c: pu.csi_division + " " + codeTitle(pu.csi_title) }) : "";
      if (out) { const t = res.timesheet || {}; toast(tt("clockedOut", { h: ((t.regular_hours || 0) + (t.overtime_hours || 0)).toFixed(2) }) + (outside ? " " + tt("outsideSaved") : ""), outside); }
      else toast(tt("clockedIn") + code + (outside ? " " + tt("outsideSaved") : ""), outside);
    } catch (err) {
      if (!err.offline) throw err;
      body[out ? "clock_out_at" : "clock_in_at"] = tapped;                  /* the queued punch keeps its GPS and any excuse note */
      await queueAdd({ kind: out ? "punch_out" : "punch_in", body });
      toast(out ? tt("offlineOut") : tt("offlineIn"));
    }
    closeSheets();
  } catch (e) { fail(e); }
  finally { F.busy = false; ckNeed(); await reloadAll(); }
});

/* receipt */
function openReceipt() {
  F.photos.receipt = null; $("#receiptForm").reset(); $("#rcPrev").hidden = true; $("#rcScan").hidden = true; $("#rcPhotoBtn").classList.remove("ok");
  $("#rcPhotoLbl").textContent = tt("snapReceipt"); $("#rcDate").value = today(); setJobSelects();
  S_.rc.sug = null; S_.rc.offline = false; $("#rcCode").value = ""; paintCodes("rc"); openSheet("sheetReceipt");
}
$("#rcPhoto").addEventListener("change", async e => {
  const f = e.target.files && e.target.files[0]; if (!f) return;
  const ph = await setPhoto("receipt", f, "#rcPrev", "#rcPhotoLbl", "#rcPhotoBtn", tt("photoReadyReceipt"), tt("snapReceipt"));
  if (!ph) return;
  const sc = $("#rcScan"); sc.hidden = false; sc.className = "scan";
  if (!navigator.onLine) { sc.textContent = tt("scanOffline"); return; }
  sc.textContent = tt("scanning");
  try {
    const fd = new FormData(); fd.append("file", ph.blob, "receipt.jpg");
    const r = await api("/v1/receipts/scan", { method: "POST", body: fd });
    if (r.vendor && !$("#rcVendor").value) $("#rcVendor").value = r.vendor;
    if (r.amount != null && !$("#rcAmount").value) $("#rcAmount").value = Number(r.amount).toFixed(2);
    if (r.receipt_date) $("#rcDate").value = r.receipt_date;
    if (r.description && !$("#rcDesc").value) $("#rcDesc").value = String(r.description).slice(0, 300);
    sc.textContent = tt("scanDone"); suggestCode("rc");
  } catch (err) { if (err.auth) return; sc.className = "scan err"; sc.textContent = err.offline ? tt("scanOffline") : tt("scanFail"); }
});
$("#rcJob").addEventListener("change", () => { $("#rcCode").value = ""; suggestCode("rc"); });
$("#rcDesc").addEventListener("input", () => suggestCode("rc"));
$("#rcVendor").addEventListener("change", () => suggestCode("rc"));
$("#rcCode").addEventListener("change", () => paintCodes("rc"));
$("#receiptForm").addEventListener("submit", async ev => {
  ev.preventDefault(); if (F.busy) return;
  if (!F.photos.receipt) { toast(tt("needReceiptPhoto"), true); return; }
  const fields = { job_id: $("#rcJob").value, vendor: $("#rcVendor").value.trim(), amount: $("#rcAmount").value.replace(/[$,\s]/g, ""),
    receipt_date: $("#rcDate").value, payment_method: $("#rcPay").value, description: $("#rcDesc").value.trim() };
  if (!fields.job_id) { toast(tt("needJob"), true); return; }
  const rcPick = $("#rcCode").value;                                     /* the cost code: the worker's pick, else the suggestion shown */
  if (rcPick) fields.csi_code = rcPick;
  else if (S_.rc.sug) { fields.csi_code = S_.rc.sug.code; fields.csi_auto = S_.rc.sug.confidence; }
  lsSet(LS.job, fields.job_id);
  F.busy = true; $("#rcSubmit").disabled = true;
  try {
    try {
      if (!navigator.onLine) { const err = new Error("offline"); err.offline = true; throw err; }
      const fd = new FormData(); Object.entries(fields).forEach(([k, v]) => fd.append(k, v)); fd.append("file", F.photos.receipt.blob, "receipt.jpg");
      await api("/v1/receipts", { method: "POST", body: fd });
      toast(tt("receiptSent"));
    } catch (err) {
      if (!err.offline) throw err;
      await queueAdd({ kind: "receipt", fields, file: F.photos.receipt.blob, fileName: "receipt.jpg" });
      toast(tt("offlineReceipt"));
    }
    closeSheets();
  } catch (e) { fail(e); }
  finally { F.busy = false; $("#rcSubmit").disabled = false; await reloadAll(); }
});

/* job photo */
function openPhoto() {
  F.photos.photo = null; $("#photoForm").reset(); $("#phPrev").hidden = true; $("#phPhotoBtn").classList.remove("ok");
  $("#phPhotoLbl").textContent = tt("takeJobPhoto"); setJobSelects(); openSheet("sheetPhoto");
}
$("#phPhoto").addEventListener("change", e => { const f = e.target.files && e.target.files[0]; if (f) setPhoto("photo", f, "#phPrev", "#phPhotoLbl", "#phPhotoBtn", tt("photoReady"), tt("takeJobPhoto")); });
$("#photoForm").addEventListener("submit", async ev => {
  ev.preventDefault(); if (F.busy) return;
  if (!F.photos.photo) { toast(tt("needJobPhoto"), true); return; }
  if (!$("#phJob").value) { toast(tt("needJob"), true); return; }
  const body = { job_id: +$("#phJob").value, photo_base64: F.photos.photo.b64, photo_mime: F.photos.photo.mime, caption: $("#phCap").value.trim(), category: "progress" };
  lsSet(LS.job, String(body.job_id));
  F.busy = true; $("#phSubmit").disabled = true;
  try {
    try {
      if (!navigator.onLine) { const err = new Error("offline"); err.offline = true; throw err; }
      await api("/v1/job-photos", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      toast(tt("photoSent"));
    } catch (err) { if (!err.offline) throw err; await queueAdd({ kind: "photo", body }); toast(tt("offlinePhoto")); }
    closeSheets();
  } catch (e) { fail(e); }
  finally { F.busy = false; $("#phSubmit").disabled = false; await reloadAll(); }
});

/* note */
function openNote() { $("#noteForm").reset(); setJobSelects(); openSheet("sheetNote"); setTimeout(() => $("#ntBody").focus(), 50); }
$("#noteForm").addEventListener("submit", async ev => {
  ev.preventDefault(); if (F.busy) return;
  const body = { job_id: +$("#ntJob").value, body: $("#ntBody").value.trim(), client_id: uuid() };
  if (!body.job_id) { toast(tt("needJob"), true); return; }
  if (!body.body) { toast(tt("needNote"), true); return; }
  lsSet(LS.job, String(body.job_id));
  F.busy = true; $("#ntSubmit").disabled = true;
  try {
    try {
      if (!navigator.onLine) { const err = new Error("offline"); err.offline = true; throw err; }
      await api("/v1/field/notes", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      toast(tt("noteSent"));
    } catch (err) { if (!err.offline) throw err; await queueAdd({ kind: "note", body }); toast(tt("offlineNote")); }
    closeSheets();
  } catch (e) { fail(e); }
  finally { F.busy = false; $("#ntSubmit").disabled = false; await reloadAll(); }
});

$("#btnClock").addEventListener("click", openClock);
$("#btnReceipt").addEventListener("click", openReceipt);
$("#btnPhoto").addEventListener("click", openPhoto);
$("#btnNote").addEventListener("click", openNote);

/* v8.28.0: daily log - weather / counts are set (latest wins), text is added with your name; queued when offline */
async function showDaily() {
  const jid = $("#dlJob").value, box = $("#dlToday");
  if (!jid) { box.textContent = ""; return; }
  if (!navigator.onLine) { box.textContent = tt("dlOffline"); return; }
  try {
    const d = await api("/v1/field/daily-log?job_id=" + jid);
    const bits = [];
    if (d.weather) bits.push(tt("dlWeatherIs", { w: codeTitle(d.weather) }));
    if (d.crew_count != null) bits.push(tt("dlCrewIs", { n: d.crew_count }));
    if (d.photo_count) bits.push(tt("dlPhotos", { n: d.photo_count }));
    box.innerHTML = "<b>" + esc(tt("dlSoFar")) + "</b> " + esc(bits.join(" · ") || tt("dlEmpty")) + (d.work_completed ? "<pre>" + esc(d.work_completed) + "</pre>" : "");
  } catch (e) { box.textContent = ""; }
}
function openDaily() { $("#dailyForm").reset(); setJobSelects(); openSheet("sheetDaily"); showDaily(); }
$("#dlJob").addEventListener("change", showDaily);
$("#dailyForm").addEventListener("submit", async ev => {
  ev.preventDefault(); if (F.busy) return;
  const body = { job_id: +$("#dlJob").value, client_id: uuid(), logged_at: new Date().toISOString() };
  const num = s => { const v = $(s).value; return v === "" ? null : +v; };
  if ($("#dlWeather").value) body.weather = $("#dlWeather").value;
  if ($("#dlDelay").checked) body.weather_delay = true;
  [["crew_count", "#dlCrew"], ["sub_count", "#dlSubs"], ["temp_high_f", "#dlTemp"]].forEach(([k, sel]) => { const v = num(sel); if (v !== null) body[k] = v; });
  [["work_completed", "#dlWork"], ["delays_issues", "#dlIssues"], ["safety_notes", "#dlSafety"], ["materials_delivered", "#dlDeliv"]].forEach(([k, sel]) => { const v = $(sel).value.trim(); if (v) body[k] = v; });
  if (!body.job_id) { toast(tt("needJob"), true); return; }
  if (Object.keys(body).length <= 3) { toast(tt("dlNeedSomething"), true); return; }
  lsSet(LS.job, String(body.job_id));
  F.busy = true; $("#dlSubmit").disabled = true;
  try {
    try {
      if (!navigator.onLine) { const err = new Error("offline"); err.offline = true; throw err; }
      await api("/v1/field/daily-log", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      toast(tt("dlSaved"));
    } catch (err) { if (!err.offline) throw err; await queueAdd({ kind: "dailylog", body }); toast(tt("dlQueued")); }
    closeSheets();
  } catch (e) { fail(e); }
  finally { F.busy = false; $("#dlSubmit").disabled = false; await reloadAll(); }
});
$("#btnDaily").addEventListener("click", openDaily);

/* v8.28.0: Ask AI on the phone - the server allows only the phone tools; every change is a card to confirm */
const AK = { history: [], ready: false };
async function checkAsk() {
  try { const d = await api("/v1/ai/providers"); AK.ready = (d.providers || []).some(p => p.configured) && (d.allowed_tools || []).length > 0; }
  catch (e) { AK.ready = false; }
  $("#btnAsk").hidden = !AK.ready;
}
function akAdd(cls, html) { const el = document.createElement("div"); el.className = "akmsg " + cls; el.innerHTML = html; $("#akLog").appendChild(el); el.scrollIntoView({ block: "end" }); return el; }
function akPending(pa) {
  const el = akAdd("bot pend", "<b>" + esc(tt("akWaiting")) + "</b><div class='akcard'>" + esc(pa.detail || pa.summary) + "</div><div class='akacts'><button type='button' class='btn primary small' data-y>" +
    esc(tt("akConfirm")) + "</button> <button type='button' class='btn small' data-n>" + esc(tt("akCancel")) + "</button></div>");
  const go = async yes => {
    el.querySelectorAll("button").forEach(b => (b.disabled = true));
    try {
      const r = await api("/v1/ai/confirm", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action_id: pa.action_id, approve: yes,
        lang: window.i18n && window.i18n.lang ? window.i18n.lang() : "en" }) });
      if (r.status === "needs_second_confirmation" && r.pending) { el.remove(); akPending(r.pending); return; }
      el.innerHTML = "<b>" + esc(yes ? tt("akDone") : tt("akCancelled")) + "</b><div class='akcard'>" + esc(r.summary) + "</div>";
      AK.history.push({ role: "assistant", content: (yes ? "[Confirmed by user] " : "[Cancelled by user] ") + r.summary });
      if (yes) reloadAll();
    } catch (e) { el.querySelectorAll("button").forEach(b => (b.disabled = false)); fail(e); }
  };
  el.querySelector("[data-y]").onclick = () => go(true); el.querySelector("[data-n]").onclick = () => go(false);
}
$("#btnAsk").addEventListener("click", () => { openSheet("sheetAsk"); if (!$("#akLog").children.length) akAdd("bot", esc(tt("akHello"))); setTimeout(() => $("#akInput").focus(), 50); });
$("#askForm").addEventListener("submit", async ev => {
  ev.preventDefault();
  const text = $("#akInput").value.trim(); if (!text) return;
  if (!navigator.onLine) { toast(tt("akOffline"), true); return; }
  $("#akInput").value = ""; akAdd("me", esc(text)); AK.history.push({ role: "user", content: text });
  const wait = akAdd("bot", "…"); $("#akSend").disabled = true;
  try {
    const body = { messages: AK.history.slice(-16), lang: window.i18n && window.i18n.lang ? window.i18n.lang() : "en" };
    const jid = pickJobDefault(); if (jid) body.job_id = +jid;
    const r = await api("/v1/ai/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    wait.remove(); akAdd("bot", esc(r.reply).replace(/\n/g, "<br>")); AK.history.push({ role: "assistant", content: r.reply });
    (r.pending_actions || []).forEach(akPending);
  } catch (e) { wait.remove(); AK.history.pop(); akAdd("bot err", esc(e.message)); }
  finally { $("#akSend").disabled = false; }
});

/* ---------- boot ---------- */
async function boot() {
  try { F.me = await api("/v1/auth/me"); }
  catch (e) { if (e.auth) { showLogin(""); return; } F.me = jget("field.me", null); if (!F.me) { showLogin(tt("offlineSignin")); return; } }
  if (!F.me || F.me.kind !== "user") { showLogin(""); return; }
  if (window.FirstLogin && window.FirstLogin.check(F.me)) { showView(""); return; }   /* v8.23.0: temporary login - set own password + PIN first */
  lsSet("field.me", JSON.stringify({ kind: F.me.kind, username: F.me.username, display_name: F.me.display_name, permissions: F.me.permissions, role: F.me.role, field_app_only: F.me.field_app_only }));
  $("#fUser").textContent = F.me.display_name || F.me.username;
  if (!can("timeclock.use", "receipts.submit", "photos.upload", "dailylogs.write")) { showView("noAccessView"); return; }
  $("#fullAppLink").hidden = !!F.me.field_app_only;                  /* office roles can jump to the full app; field-only logins can't */
  showView("homeView");
  await reloadAll();
  if (navigator.onLine) setTimeout(syncQueue, 1200);
}
const setPh = () => { $("#ntBody").placeholder = tt("notePh"); };
window.addEventListener("co:lang", () => { setPh(); setNet(); paintCodes("clock"); paintCodes("rc"); paintGps(); if (F.me) { renderHome(); paintWeek(); } });
$("#wkPrev").addEventListener("click", () => { if (F.wk > -12) { F.wk--; renderWeek().catch(fail); } });
$("#wkNext").addEventListener("click", () => { if (F.wk < 0) { F.wk++; renderWeek().catch(fail); } });
window.addEventListener("DOMContentLoaded", () => { setNet(); setPh(); updateSyncBar(); boot(); showVersion(); });
function showVersion() {
  fetch("/health", { cache: "no-store" }).then(r => r.json()).then(h => { if (h && h.version) $("#appVer").textContent = "Calhoun Field v" + h.version; }).catch(() => {});
}

/* ---------- own service worker, auto-update, install link ---------- */
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    const hadController = !!navigator.serviceWorker.controller;
    navigator.serviceWorker.register("/field-sw.js", { scope: "/field", updateViaCache: "none" }).then(reg => {
      const check = () => { if (navigator.onLine) reg.update().catch(() => {}); };
      check();
      document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") check(); });
      window.addEventListener("focus", check);
      setInterval(check, 30 * 60 * 1000);
    }).catch(() => {});
    let reloading = false;
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (!hadController || reloading) return;
      reloading = true; location.reload();                           /* a new version took over: reload once to run it */
    });
  });
}
(function () {
  /* v8.17.0: one big "Add to Home Screen" button.
     Android / Chrome / Edge: beforeinstallprompt is saved and the tap opens the browser's Install dialog.
     iPhone / iPad Safari: no install prompt exists, so the tap opens picture steps (Share > Add to Home Screen > Add).
     Other iPhone browsers (Chrome, Firefox, Edge...): the steps say to open the page in Safari.
     Hidden when the page already runs as an installed app. If the browser never offers the prompt (for example desktop
     Firefox), the button shows the menu instructions instead. */
  let deferred = null;
  const standalone = () => (window.matchMedia && (window.matchMedia("(display-mode: standalone)").matches || window.matchMedia("(display-mode: fullscreen)").matches ||
    window.matchMedia("(display-mode: minimal-ui)").matches)) || window.navigator.standalone === true;
  const ua = navigator.userAgent || "";
  const isIOS = () => /iphone|ipad|ipod/i.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const isIOSOtherBrowser = () => isIOS() && /CriOS|FxiOS|EdgiOS|OPiOS|OPT\/|DuckDuckGo|GSA\/|FBAN|FBAV|Instagram/i.test(ua);
  const rows = () => ["#installRowLogin", "#installRowHome"].map(s => $(s));
  const helps = () => ["#installHelpLogin", "#installHelpHome"].map(s => $(s));
  const refresh = () => rows().forEach(r => r && (r.hidden = standalone()));
  window.addEventListener("beforeinstallprompt", ev => { ev.preventDefault(); deferred = ev; window.__fieldInstallReady = true; if (!isIOS()) document.body.classList.add("can-install"); });
  window.addEventListener("appinstalled", () => { deferred = null; document.body.classList.remove("can-install"); rows().concat(helps()).forEach(e => e && (e.hidden = true)); });
  function openSteps() {
    closeSheets();
    const other = isIOSOtherBrowser();
    $("#inSafari").hidden = !other;
    $("#sheetInstall").hidden = false;
    document.body.style.overflow = "hidden";
    $("#sheetInstall").scrollTop = 0;
  }
  document.addEventListener("click", async ev => {
    const a = ev.target.closest && ev.target.closest(".installBtn");
    if (!a) return;
    ev.preventDefault();
    if (deferred && !isIOS()) { const dp = deferred; deferred = null; try { dp.prompt(); await dp.userChoice; } catch (e) {} refresh(); return; }
    if (isIOS()) { openSteps(); return; }
    const msg = tt("installAndroid");
    helps().forEach(h => { if (h) { h.textContent = msg; h.hidden = false; } });
  });
  window.addEventListener("co:lang", () => { helps().forEach(h => { if (h && !h.hidden) h.textContent = tt("installAndroid"); }); });
  window.addEventListener("DOMContentLoaded", refresh);
  window.addEventListener("load", refresh);
  if (window.matchMedia) { try { window.matchMedia("(display-mode: standalone)").addEventListener("change", refresh); } catch (e) {} }
})();
