// Scriptorium service worker: keeps a copy of the app so it opens offline,
// shows push notifications and opens the app when one is tapped.
// (Documents themselves are kept by the page, in IndexedDB.)
const SHELL = "scriptorium-shell-v1";

async function cacheShell() {
  const c = await caches.open(SHELL);
  const r = await fetch("/", { cache: "no-store" });
  if (!r.ok || r.redirected) return;
  const html = await r.clone().text();
  await c.put("/", r);
  const urls = new Set(["/manifest.webmanifest", "/static/icon-192.png", "/static/apple-touch-icon.png"]);
  for (const m of html.matchAll(/(?:src|href)="(\/static\/[^"]+)"/g)) urls.add(m[1]);
  await Promise.all([...urls].map(async u => { if (!(await c.match(u))) await keep(c, u).catch(() => {}); }));
}
// Store a static file, dropping older versions of it (app.js?v=1 when app.js?v=2 arrives).
async function keep(c, url, resp) {
  resp = resp || await fetch(url);
  if (!resp.ok) return resp;
  const path = new URL(url, self.location.origin).pathname;
  for (const k of await c.keys()) {
    const u = new URL(k.url);
    if (u.pathname === path && u.href !== new URL(url, self.location.origin).href) await c.delete(k);
  }
  await c.put(url, resp.clone());
  return resp;
}

self.addEventListener("install", e => { self.skipWaiting(); e.waitUntil(cacheShell().catch(() => {})); });
self.addEventListener("activate", e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k.startsWith("scriptorium-shell-") && k !== SHELL) await caches.delete(k);
  await self.clients.claim();
})()));

self.addEventListener("fetch", event => {
  const req = event.request, url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return;
  if (req.mode === "navigate" && url.pathname === "/") {
    // The page: always try the NAS first so updates arrive; fall back to the saved copy.
    event.respondWith((async () => {
      try {
        const r = await fetch(req);
        if (r.ok && !r.redirected) { const c = await caches.open(SHELL); await c.put("/", r.clone()); cacheShell().catch(() => {}); }
        return r;
      } catch {
        const hit = await caches.match("/", { cacheName: SHELL });
        return hit || new Response("Scriptorium is offline and hasn't been saved on this device yet.", { status: 503 });
      }
    })());
    return;
  }
  if (url.pathname.startsWith("/static/") || url.pathname === "/manifest.webmanifest") {
    // Versioned files never change once saved, so the saved copy is used first.
    event.respondWith((async () => {
      const c = await caches.open(SHELL);
      const hit = await c.match(req);
      if (hit) return hit;
      try { return await keep(c, req.url, await fetch(req)); }
      catch { return (await c.match(req, { ignoreSearch: true })) || Response.error(); }
    })());
  }
});

self.addEventListener("push", event => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch { d = { body: event.data && event.data.text() }; }
  event.waitUntil(self.registration.showNotification(d.title || "Scriptorium", {
    body: d.body || "",
    icon: "/static/icon-192.png",
    badge: "/static/badge-96.png?v=2",
    tag: d.tag || "scriptorium",
    data: { url: d.url || "/" },
  }));
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const url = new URL(event.notification.data?.url || "/", self.location.origin).href;
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const c of all) {
      if (c.url.startsWith(self.location.origin)) { await c.focus(); if (c.url !== url) c.navigate(url); return; }
    }
    await self.clients.openWindow(url);
  })());
});
