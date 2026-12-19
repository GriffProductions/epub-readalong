"use strict";
/* epub-readalong service worker: cache the reader shell for offline /
   home-screen use. Network-first for navigations so deploys land
   immediately; cache is only the offline fallback. Book bytes are NOT
   cached here (IndexedDB owns the current book; Drive owns the library). */
const CACHE = "epub-readalong-shell-v7";
const SHELL = ["./", "index.html", "manifest.webmanifest", "icon.svg"];

self.addEventListener("install", (ev) => {
  ev.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (ev) => {
  ev.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (ev) => {
  if (ev.request.method !== "GET") return;
  const url = new URL(ev.request.url);
  if (url.origin !== self.location.origin) return; // Drive endpoint: network only
  // Pre-generated chapter audio: network only, never cached here
  // (multi-MB base64; range/blob handling belongs to the browser).
  if (url.pathname.includes("/audio/")) return;
  ev.respondWith(
    fetch(ev.request)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(ev.request, copy));
        }
        return res;
      })
      .catch(() => caches.match(ev.request, { ignoreSearch: true })
        .then((hit) => hit || caches.match("index.html")))
  );
});
