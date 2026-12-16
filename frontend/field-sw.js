/* Calhoun Field service worker (v8.17.0): its own scope (/field), its own caches.
   Same update rules as the main app: pages / JS / CSS are network-first (the cached copy is only used offline), the worker
   file is never cached, and caches from older Field releases are deleted when a new worker takes over.
   Entries made with no signal are queued by the page (IndexedDB) and sent when the signal is back; this worker never replays writes. */
"use strict";
const VERSION = "co-field-v8.39.0";
const API_CACHE = "co-field-api-v1";
const SHELL = ["/field", "/field.css", "/field.js", "/field_i18n.js", "/first_login.js", "/password_eye.js", "/i18n.js", "/i18n_dict.js", "/calhoun-logo.svg", "/field/manifest.webmanifest",
  "/icons/field-192.png", "/icons/field-512.png", "/icons/field-maskable-512.png", "/icons/field-apple-touch.png"];
const CACHEABLE_API = [/^\/v1\/field\/jobs$/, /^\/v1\/field\/recent$/, /^\/v1\/auth\/me$/, /^\/v1\/timeclock\/active$/];

self.addEventListener("install", ev => {
  ev.waitUntil(caches.open(VERSION).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", ev => {
  let hadOld = false;
  ev.waitUntil(caches.keys().then(keys => {
    hadOld = keys.some(k => k.startsWith("co-field-v") && k !== VERSION);
    return Promise.all(keys.filter(k => k.startsWith("co-field-") && k !== VERSION && k !== API_CACHE).map(k => caches.delete(k)));
  }).then(() => self.clients.claim()).then(() => {
    if (!hadOld) return;                          // an older Field release was installed: reload open windows once onto the new build
    return self.clients.matchAll({ type: "window" }).then(cs => Promise.all(cs.map(c => c.navigate(c.url).catch(() => null))));
  }));
});

self.addEventListener("message", ev => {
  if (ev.data === "clear-api-cache") caches.delete(API_CACHE);       // on sign-out: drop the cached lists
});

async function apiNetworkFirst(req) {
  const cache = await caches.open(API_CACHE);
  try {
    const res = await fetch(req);
    if (res.ok) cache.put(req, res.clone());
    return res;
  } catch (err) {
    const hit = await cache.match(req);
    if (hit) return hit;
    throw err;
  }
}

async function shellNetworkFirst(req) {
  const cache = await caches.open(VERSION);
  try {
    const res = await fetch(req, { cache: "no-cache" });
    if (res.ok && res.type === "basic") cache.put(req, res.clone());
    return res;
  } catch (err) {
    const hit = await cache.match(req, { ignoreSearch: true });
    if (hit) return hit;
    if (req.mode === "navigate") return (await cache.match("/field")) || Response.error();
    return Response.error();
  }
}

self.addEventListener("fetch", ev => {
  const req = ev.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/v1/")) {
    if (CACHEABLE_API.some(rx => rx.test(url.pathname))) ev.respondWith(apiNetworkFirst(req));
    return;
  }
  if (url.pathname === "/field-sw.js" || url.pathname === "/health") return;
  ev.respondWith(shellNetworkFirst(req));
});
