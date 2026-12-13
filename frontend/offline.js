/* Contractor Ops offline support: service worker registration, Online/Offline pill and an IndexedDB
   'offline_queue' for receipt (incl. photo Blob) and timesheet POSTs made with no signal. */
"use strict";
const OQ_DB = "contractor-ops", OQ_STORE = "offline_queue";
let oqSyncing = false;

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
const queueAll = () => oqRun("readonly", st => st.getAll());
const queueDel = id => oqRun("readwrite", st => st.delete(id));
const queuePut = item => oqRun("readwrite", st => st.put(item));

/* kind: "receipt" -> {fields:{...}, file: Blob|null, fileName}; "timesheet" -> {body:{...}};
   "punch_in" / "punch_out" (time clock) -> {body:{...incl. exact device clock_in_at / clock_out_at + GPS}, crew} */
async function queueAdd(item) {
  item.queued_at = new Date().toISOString();
  item.company_id = S.companyId || null;
  item.user = S.me ? S.me.username || S.me.display_name : null;
  await oqRun("readwrite", st => st.add(item));
  await updateSyncBar();
}
function receiptToQueue(fd) {
  const fields = {}; let file = null, fileName = null;
  for (const [k, v] of fd.entries()) {
    if (v instanceof Blob) { if (v.size) { file = v; fileName = v.name || "receipt.jpg"; } } else fields[k] = v;
  }
  return { kind: "receipt", fields, file, fileName };
}

async function sendQueued(item) {
  const h = { "X-Channel": "web", "X-Offline-Queued-At": item.queued_at };
  if (item.company_id) h["X-Company-Id"] = item.company_id;
  if (S.key) h["X-API-Key"] = S.key;
  if (S.name) h["X-Actor"] = S.name;
  if (item.kind === "punch_in" || item.kind === "punch_out") {
    return fetch(item.kind === "punch_in" ? "/v1/timeclock/clock-in" : "/v1/timeclock/clock-out", { method: "POST",
      headers: { ...h, "Content-Type": "application/json" }, body: JSON.stringify(item.body), credentials: "same-origin" });
  }
  if (item.kind === "receipt") {
    const fd = new FormData();
    Object.entries(item.fields).forEach(([k, v]) => fd.append(k, v));
    if (item.file) fd.append("file", item.file, item.fileName || "receipt.jpg");
    return fetch("/v1/receipts", { method: "POST", body: fd, headers: h, credentials: "same-origin" });
  }
  return fetch("/v1/timesheets", { method: "POST", headers: { ...h, "Content-Type": "application/json" },
    body: JSON.stringify(item.body), credentials: "same-origin" });
}

async function syncQueue(manual = false) {
  if (oqSyncing) return;
  if (!navigator.onLine) { if (manual) toast("Still offline - will sync when you have signal", true); return; }
  oqSyncing = true;
  let sent = 0, rejected = 0;
  try {
    for (const item of await queueAll()) {
      if (item.error && !manual) continue;
      let res;
      try { res = await sendQueued(item); } catch (_) { break; }          // network still down
      if (res.ok) { await queueDel(item.id); sent++; continue; }
      if (res.status === 401) { showLogin("Sign in again to sync your saved entries"); break; }
      if ([408, 429, 500, 502, 503, 504].includes(res.status)) break;      // try again later
      let msg = res.statusText;
      try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch (_) {}
      item.error = msg; await queuePut(item); rejected++;
    }
  } finally { oqSyncing = false; }
  await updateSyncBar();
  if (sent) { toast(`Synced ${sent} offline entr${sent === 1 ? "y" : "ies"}`); if (typeof refreshAll === "function") refreshAll(); }
  if (rejected) toast(`${rejected} saved entr${rejected === 1 ? "y was" : "ies were"} rejected - see the sync bar`, true);
}

async function updateSyncBar() {
  let items = [];
  try { items = await queueAll(); } catch (_) {}
  window.dispatchEvent(new Event("co:queue-changed"));
  const bar = $("#syncBar");
  if (!bar) return;
  bar.hidden = !items.length;
  $("#syncN").textContent = items.length;
  const bad = items.filter(i => i.error);
  $("#syncErr").innerHTML = bad.map(i => `<div>&#9888; ${i.kind === "receipt" ? esc(i.fields.vendor) + " " + esc(i.fields.amount) : queueLabel(i)}: ${esc(i.error)}
    <button class="ghost sm" data-oq-del="${i.id}">Discard</button></div>`).join("");
}

function queueLabel(i) {
  if (i.kind === "punch_in") return "Clock-in " + esc(String(i.body.clock_in_at || "").slice(0, 16).replace("T", " ")) + " UTC";
  if (i.kind === "punch_out") return "Clock-out " + esc(String(i.body.clock_out_at || "").slice(0, 16).replace("T", " ")) + " UTC";
  return "Hours " + esc(i.body.work_date);
}

function setNet() {
  const p = $("#netPill");
  if (!p) return;
  const on = navigator.onLine;
  const pwa = "serviceWorker" in navigator && navigator.serviceWorker.controller ? " &middot; PWA" : "";
  p.className = "net " + (on ? "on" : "off");
  p.innerHTML = (on ? "&#9679; Online" : "&#9675; Offline") + pwa;
  p.title = on ? "Connected. Entries post immediately." : "No connection. Receipts and hours are saved on this device and sync automatically.";
}

window.addEventListener("online", () => { setNet(); syncQueue(); });
window.addEventListener("offline", setNet);
document.addEventListener("click", async ev => {
  if (ev.target.closest("#syncNow")) { await syncQueue(true); return; }
  const d = ev.target.closest("[data-oq-del]");
  if (d && confirm("Discard this saved entry? It will not be sent.")) { await queueDel(+d.dataset.oqDel); updateSyncBar(); }
});
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    const hadController = !!navigator.serviceWorker.controller;   // false on the very first install: no reload then
    navigator.serviceWorker.register("/sw.js", { scope: "/", updateViaCache: "none" }).then(reg => {
      navigator.serviceWorker.ready.then(setNet);
      // v8.9.2: look for a new release on launch, whenever the app comes back to the foreground, and every 30 minutes
      const check = () => { if (navigator.onLine) reg.update().catch(() => {}); };
      check();
      document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") check(); });
      window.addEventListener("focus", check);
      setInterval(check, 30 * 60 * 1000);
    }).catch(() => {});
    let reloading = false;
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      setNet();
      if (!hadController || reloading) return;
      reloading = true;                       // a new version took over: reload once to run it
      try { sessionStorage.setItem("co.updated", "1"); } catch (e) {}
      location.reload();
    });
  });
}
window.addEventListener("DOMContentLoaded", () => { setNet(); updateSyncBar(); if (navigator.onLine) setTimeout(syncQueue, 1500); });

/* v8.9.2: show the running app version (from /health, network-first) in Settings and on the sign-in screen. */
(function () {
  function showVersion() {
    fetch("/health", { cache: "no-store" }).then(r => r.json()).then(h => {
      if (!h || !h.version) return;
      ["appVersionSettings", "appVersionLogin"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.textContent = "Contractor Ops v" + h.version;
      });
    }).catch(() => {});
  }
  window.addEventListener("DOMContentLoaded", showVersion);
})();

/* v8.9.2: "Install Contractor Ops app" link on the sign-in page, on desktop and phones.
   Android / desktop Chrome: uses the browser install prompt when it is available; otherwise shows short steps.
   iPhone / iPad: shows Share > Add to Home Screen. Hidden only when the app is already running installed (standalone). */
(function () {
  let deferredPrompt = null;
  const standalone = () => (window.matchMedia && (window.matchMedia("(display-mode: standalone)").matches
      || window.matchMedia("(display-mode: fullscreen)").matches || window.matchMedia("(display-mode: minimal-ui)").matches))
    || window.navigator.standalone === true;
  const isIOS = () => /iphone|ipad|ipod/i.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const t = s => (window.i18n && window.i18n.lang() === "es" && window.i18n.tr) ? (window.i18n.tr(s) || s) : s;
  function refresh() {
    const row = document.getElementById("installRow");
    if (row) row.hidden = standalone();
  }
  function showHelp(msg) {
    const h = document.getElementById("installHelp");
    if (!h) return;
    h.textContent = msg; h.hidden = false;
  }
  window.addEventListener("beforeinstallprompt", ev => { ev.preventDefault(); deferredPrompt = ev; });
  window.addEventListener("appinstalled", () => {
    deferredPrompt = null;
    const row = document.getElementById("installRow"); if (row) row.hidden = true;
    const h = document.getElementById("installHelp"); if (h) h.hidden = true;
  });
  document.addEventListener("click", async ev => {
    const a = ev.target.closest && ev.target.closest("#installLink");
    if (!a) return;
    ev.preventDefault();
    if (deferredPrompt) {
      const dp = deferredPrompt; deferredPrompt = null;
      try { dp.prompt(); await dp.userChoice; } catch (e) {}
      return;
    }
    if (isIOS()) showHelp(t("To install: tap the Share button, then tap Add to Home Screen."));
    else showHelp(t("To install: tap the Chrome menu (⋮), then tap Install app or Add to Home screen."));
  });
  window.addEventListener("DOMContentLoaded", refresh);
  window.addEventListener("load", refresh);
})();
