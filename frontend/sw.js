/* Contractor Ops service worker: app shell cache + read-only list cache so the app opens offline.
   Receipt / timesheet POSTs made while offline are queued in IndexedDB by the page (offline.js) and
   replayed when the connection comes back; this worker never replays writes itself. */
"use strict";
const VERSION = "co-shell-v8.71.0";
const API_CACHE = "co-api-v1";
const SHELL = ["/", "/index.html", "/launch", "/styles.css", "/themes.css", "/themes.js", "/i18n.js", "/i18n_dict.js", "/i18n.css", "/drilldown.css", "/gl.css", "/payables.css", "/reports.css", "/calhoun-logo.svg", "/app.js", "/setup.js", "/cos_subs.js", "/offline.js", "/ai_drawer.js", "/chat.js", "/crewmap.js", "/subportal.js", "/jobtread.js", "/photos.js", "/quickbooks.js", "/accounting.js", "/gl.js", "/payables.js", "/payroll.js", "/security.js", "/drilldown.js", "/estimating.js", "/bids.js", "/compliance.js", "/aging_aia.js", "/field_ops.js", "/closeout.js", "/plans.js", "/reports.js", "/rendering.js", "/photo_mode.js", "/paint_compare.js", "/plan_photos.js", "/calhoun_screen_logo.js", "/testers.js", "/p2p_admin.js", "/takeoff.js", "/v828.js", "/first_login.js", "/password_eye.js", "/tabbar.js",
  "/manifest.webmanifest", "/icons/icon-192.png", "/icons/icon-512.png"];
// Read-only lists the field needs offline (network-first, cached copy when offline)
const CACHEABLE_API = [/^\/v1\/jobs$/, /^\/v1\/cost-codes$/, /^\/v1\/crew$/, /^\/v1\/employees$/, /^\/v1\/auth\/me$/,
  /^\/v1\/auth\/config$/, /^\/v1\/companies$/, /^\/v1\/timeclock\/active$/];

self.addEventListener("install", ev => {
  ev.waitUntil(caches.open(VERSION).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", ev => {
  let hadOldShell = false;
  ev.waitUntil(caches.keys().then(keys => { hadOldShell = keys.some(k => k.startsWith("co-shell-") && k !== VERSION); return Promise.all(keys.filter(k => k !== VERSION && k !== API_CACHE && !k.startsWith("co-field-"))
    .map(k => caches.delete(k))); }).then(() => self.clients.claim()).then(() => {
    // v8.9.2: if an older release was cached, reload open windows / installed apps once so they run the new build
    // even when that older page has no update listener of its own.
    if (!hadOldShell) return;
    return self.clients.matchAll({ type: "window" }).then(cs => Promise.all(cs.map(c => c.navigate(c.url).catch(() => null))));
  }));
});

self.addEventListener("message", ev => {
  if (ev.data === "clear-api-cache") caches.delete(API_CACHE);   // on sign-out: drop cached lists
});

async function networkFirst(req) {
  const cache = await caches.open(API_CACHE);
  try {
    const res = await fetch(req);
    if (res.ok) cache.put(req, res.clone());
    return res;
  } catch (err) {
    const hit = await cache.match(req);
    if (hit) { const h = new Headers(hit.headers); h.set("X-From-Offline-Cache", "1");
      return new Response(await hit.blob(), { status: 200, headers: h }); }
    throw err;
  }
}

// v8.9.2: network-first for the page and its JS/CSS so an installed app always opens the newest release when online;
// the cached copy is only used when the network fails (offline).
async function networkFirstShell(req) {
  const cache = await caches.open(VERSION);
  try {
    const res = await fetch(req, { cache: "no-cache" });
    if (res.ok && res.type === "basic") cache.put(req, res.clone());
    return res;
  } catch (err) {
    const hit = await cache.match(req, { ignoreSearch: true });
    if (hit) return hit;
    if (req.mode === "navigate") return (await cache.match("/")) || (await cache.match("/index.html")) || Response.error();
    return Response.error();
  }
}

async function staleWhileRevalidate(req) {
  const cache = await caches.open(VERSION);
  const hit = await cache.match(req, { ignoreSearch: req.mode === "navigate" });
  const net = fetch(req).then(res => { if (res.ok && res.type === "basic") cache.put(req, res.clone()); return res; })
    .catch(() => null);
  if (hit) { net.catch(() => {}); return hit; }
  const res = await net;
  if (res) return res;
  if (req.mode === "navigate") return (await cache.match("/")) || Response.error();
  return Response.error();
}

self.addEventListener("fetch", ev => {
  const req = ev.request;
  if (req.method !== "GET") return;                 // writes go to the network (page queues them offline)
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/v1/")) {
    if (CACHEABLE_API.some(rx => rx.test(url.pathname))) ev.respondWith(networkFirst(req));
    return;                                          // everything else under /v1 is live-only
  }
  if (url.pathname === "/sw.js" || url.pathname === "/health" || url.pathname.startsWith("/docs")) return;
  if (url.pathname === "/field" || url.pathname.startsWith("/field/") || url.pathname === "/field-sw.js") return;   // v8.12.0: Calhoun Field app has its own worker and caches
  const p = url.pathname;
  const fresh = req.mode === "navigate" || p === "/" || p.endsWith(".html") || p.endsWith(".js") || p.endsWith(".css")
    || p === "/manifest.webmanifest";
  ev.respondWith(fresh ? networkFirstShell(req) : staleWhileRevalidate(req));
});
