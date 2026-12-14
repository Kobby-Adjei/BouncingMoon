// BouncingMoon on this device: it opens at once, and shows what you last saw when there's no signal.
// - The app itself (one page, its script and styles) is kept here, a copy per version of the hub: the hub
//   stamps that version below, so a new deploy brings a new copy and the old one is dropped.
// - What the app last loaded for you (who is on the hub, your notebooks and each one you opened) is kept too, and used only when the network can't
//   be reached: only when you chose to stay signed in, kept apart per sign-in (and shown only to the sign-in that kept
//   it), never shown after the session that fetched it ends (the hub says when, X-Relay-Session-Expires), never older
//   than a sign-in lasts, and deleted when you sign out or the app starts with nobody signed in. A
//   load still on its way when you sign out is never kept. Never a key, an approval or a file. Everything else goes
//   to the hub.
// - Notifications: only when something needs you (the hub decides, relay/needs.py). Shows what the hub sent, and a
//   tap opens the app at the cell it's about.
const VERSION = "__SHELL_VERSION__";
const SHELL = "relay-shell-" + VERSION, DATA = "relay-data";
const SHELL_FILES = ["/app", "/static/app.js", "/static/theme.js", "/icon.svg", "/icon-192.png", "/favicon.ico",
  "/static/plex-sans-var-latin.woff2", "/static/plex-mono-400-latin.woff2", "/static/plex-mono-500-latin.woff2"];
// only these, and only GET: never a key, an approval's details, a file or anything that changes something
const KEEP = /^\/(threads|agents|agents\/me|invite-requests|messages|me\/health|shortcuts|labs|labs\/lab_[0-9a-f]+\/notebook)(\?|$)/;
const OPEN = /^\/(auth\/config|providers)$/;      // the same for everyone: kept the same way, no sign-in needed
const SESSION_MS = 30 * 86400 * 1000;   // a sign-in lasts 30 days on the hub (people.SESSION_DAYS): no copy outlives one
let purges = 0;                          // counts sign-outs: a load that began before one never keeps what it brings back

self.addEventListener("install", (e) => e.waitUntil((async () => {
  const c = await caches.open(SHELL);
  await c.addAll(SHELL_FILES.map((u) => new Request(u, { cache: "reload" })));
  await self.skipWaiting();
})()));
self.addEventListener("activate", (e) => e.waitUntil((async () => {
  for (const k of await caches.keys()) {
    if (k.startsWith("relay-shell-") && k !== SHELL) await caches.delete(k);
    else if (k.startsWith(DATA)) {          // copies older than a sign-in lasts go
      const c = await caches.open(k);
      for (const q of await c.keys()) { const m = await c.match(q); if (!fresh(m)) await c.delete(q); }
    }
  }
  await self.clients.claim();
})()));

self.addEventListener("fetch", (e) => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== "GET" || u.origin !== self.location.origin) return;
  if (r.mode === "navigate" && u.pathname === "/app" || SHELL_FILES.includes(u.pathname) && r.mode !== "navigate") {
    // the app: the network first, so every load is the version deployed now. The kept copy (one whole version, put
    // there when this worker installed, never mixed with a newer file) only offline, when the hub answers with an
    // error (a restart), or when the network takes longer than 4 seconds
    e.respondWith((async () => {
      const kept = () => caches.open(SHELL).then((c) => c.match(u.pathname)).catch(() => undefined);
      const net = fetch(r.mode === "navigate" ? r : new Request(r, { cache: "no-cache" }))
        .then(async (res) => res.ok ? res : (await kept()) || res);
      const late = new Promise((ok) => setTimeout(ok, 4000)).then(kept);
      try { return await Promise.race([net, late.then((x) => x || net)]); }
      catch (err) { const k = await kept(); if (k) return k; throw err; }
    })());
    return;
  }
  const mine = KEEP.test(u.pathname + u.search) && r.headers.get("Authorization") && r.headers.get("X-Relay-Keep") === "1";
  if (mine || OPEN.test(u.pathname)) {
    // what you last saw: the network first, always; the kept copy only when the network can't be reached
    const at = purges;                     // now, before anything waits: a sign-out from here on means this load keeps nothing
    e.respondWith((async () => {
      const open = OPEN.test(u.pathname), who = open ? "open" : await signer(r);
      const box = DATA + "-" + (open ? "open" : who.slice(0, 16)), key = u.pathname + u.search;
      try {
        const res = await fetch(r);
        // kept beside, not before: the page gets the answer as it streams in, not once a copy is written (a big notebook
        // waited for the whole body and the cache write first)
        if (res.ok && at === purges) e.waitUntil(keep(box, key, res.clone(), who, at).catch(() => {}));
        return res;
      } catch (err) {
        const c = await caches.open(box), kept = await c.match(key);
        if (!kept) throw err;
        if (kept.headers.get("X-Relay-Who") !== who || !fresh(kept)) { await c.delete(key); throw err; }   // not this sign-in's, or too old
        const h = new Headers(kept.headers); h.set("X-Relay-Offline", "1");
        return new Response(await kept.blob(), { status: kept.status, headers: h });
      }
    })());
  }
});

// each sign-in's copy is kept apart: a box named after a hash of it, and each copy stamped with the whole hash and
// when it was kept, so one sign-in never sees another's and nothing is shown after its sign-in could have ended
async function signer(r) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(r.headers.get("Authorization") || ""));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
// shown no later than the session that fetched it ends, as the hub said with it (for a recovery code, 30 days on). A copy
// that doesn't say (kept before the hub said) is never shown, and goes when the worker starts
const fresh = (m) => {
  if (!m) return false;
  const kept = Number(m.headers.get("X-Relay-Kept")) || 0, ends = m.headers.get("X-Relay-Session-Expires");
  return Date.now() - kept < SESSION_MS && ends !== null && Date.now() < Number(ends) * 1000;
};
async function keep(box, key, res, who, at) {
  const h = new Headers(res.headers); h.set("X-Relay-Who", who); h.set("X-Relay-Kept", String(Date.now()));
  // the same for everyone (no sign-in): it ends when a sign-in would
  if (who === "open" && !h.has("X-Relay-Session-Expires")) h.set("X-Relay-Session-Expires", String(Math.floor(Date.now() / 1000) + SESSION_MS / 1000));
  const copy = new Response(await res.blob(), { status: res.status, headers: h });
  if (at !== purges) return;                       // signed out while it was on its way
  await (await caches.open(box)).put(key, copy);
  if (at !== purges) await caches.delete(box);     // signed out while it was being written
}
async function forget() {
  purges++;
  for (const k of await caches.keys()) if (k.startsWith(DATA)) await caches.delete(k);
}
self.addEventListener("message", (e) => {      // signing out: forget what was kept
  if (e.data && e.data.relay === "forget") e.waitUntil(forget());
});

self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch { d = { body: e.data && e.data.text() }; }
  // the count on the Home Screen icon, as the hub saw it when it sent this
  if (typeof d.badge === "number" && self.navigator && self.navigator.setAppBadge)
    (d.badge ? self.navigator.setAppBadge(d.badge) : self.navigator.clearAppBadge()).catch(() => {});
  e.waitUntil(self.registration.showNotification(d.title || "BouncingMoon", {
    body: d.body || "",
    icon: "/icon-192.png",
    badge: "/icon-192.png",
    tag: d.tag || undefined,          // a newer one about the same thing replaces the older
    renotify: !!d.tag,
    data: { url: d.url || "/app" },
    timestamp: Date.now(),
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const data = e.notification.data || {};
  const url = new URL(data.url || "/app", self.location.origin).href;
  e.waitUntil(openOrFocus(url));
});

async function openOrFocus(url) {
  const open = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
  for (const c of open) {                     // BouncingMoon is already open: take it to that cell, without reloading
    const at = new URL(c.url);
    if (at.origin === self.location.origin && "focus" in c) {
      await c.focus();
      if (at.pathname === "/app") return c.postMessage({ relay: "open", url });
      if ("navigate" in c) return c.navigate(url);
    }
  }
  return self.clients.openWindow(url);
}
