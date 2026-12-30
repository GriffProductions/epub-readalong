"use strict";
/* epub-readalong service worker: cache the reader shell for offline /
   home-screen use. Network-first for navigations so deploys land
   immediately; cache is only the offline fallback. Book bytes are NOT
   cached here (IndexedDB owns the current book; Drive owns the library). */
const CACHE = "epub-readalong-shell-v15";
const AUDIO_CACHE = "epub-readalong-audio-2026-12-26a";
const SHELL = ["./", "index.html", "manifest.webmanifest", "icon.svg"];

self.addEventListener("install", (ev) => {
  ev.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (ev) => {
  ev.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE && k !== AUDIO_CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (ev) => {
  if (ev.request.method !== "GET") return;
  const url = new URL(ev.request.url);
  if (url.origin !== self.location.origin) return; // Drive endpoint: network only
  // Pre-generated chapter audio: cache-first (immutable per build;
  // bump AUDIO_CACHE on regeneration). Repeat chapter loads and
  // cross-chapter page seeks skip the network entirely.
  if (url.pathname.includes("/audio/") && !url.pathname.endsWith("manifest.json")) {
    ev.respondWith(
      caches.open(AUDIO_CACHE).then(async (cache) => {
        const hit = await cache.match(ev.request);
        if (hit) return hit;
        const res = await fetch(ev.request);
        if (res.ok) cache.put(ev.request, res.clone());
        return res;
      })
    );
    return;
  }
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
