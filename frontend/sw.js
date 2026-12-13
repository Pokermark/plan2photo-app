/* Contractor Ops service worker: app shell cache + read-only list cache so the app opens offline.
   Receipt / timesheet POSTs made while offline are queued in IndexedDB by the page (offline.js) and
   replayed when the connection comes back; this worker never replays writes itself. */
"use strict";
const VERSION = "co-shell-v8.9.0";
const API_CACHE = "co-api-v1";
const SHELL = ["/", "/index.html", "/styles.css", "/themes.css", "/themes.js", "/i18n.js", "/i18n_dict.js", "/i18n.css", "/calhoun-logo.svg", "/app.js", "/setup.js", "/cos_subs.js", "/offline.js", "/ai_drawer.js", "/chat.js", "/crewmap.js", "/subportal.js", "/jobtread.js", "/photos.js", "/quickbooks.js", "/accounting.js", "/estimating.js", "/compliance.js", "/aging_aia.js", "/field_ops.js", "/closeout.js", "/plans.js",
  "/manifest.webmanifest", "/icons/icon-192.png", "/icons/icon-512.png"];
// Read-only lists the field needs offline (network-first, cached copy when offline)
const CACHEABLE_API = [/^\/v1\/jobs$/, /^\/v1\/cost-codes$/, /^\/v1\/crew$/, /^\/v1\/employees$/, /^\/v1\/auth\/me$/,
  /^\/v1\/auth\/config$/, /^\/v1\/companies$/, /^\/v1\/timeclock\/active$/];

self.addEventListener("install", ev => {
  ev.waitUntil(caches.open(VERSION).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", ev => {
  ev.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== VERSION && k !== API_CACHE)
    .map(k => caches.delete(k)))).then(() => self.clients.claim()));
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
  ev.respondWith(staleWhileRevalidate(req));
});
