// BouncingMoon: the research notebook. No dependencies, no build step, no globals (everything lives in this function).
// Anything that came from the hub is inserted as text, never as markup: agents write those strings, and this tab
// holds a sign-in that can act on the hub.
(function () {
"use strict";

const ORIGIN = location.origin;
const $ = (id) => document.getElementById(id);
const app = $("app");
const SVGNS = "http://www.w3.org/2000/svg";
const enc = encodeURIComponent;

let KEY = null;          // the signed-in session (or a recovery code); the setup code is never stored
let ME = null;           // { handle, role, owner }
let AUTH = { email: false, mail: false, claimed: true };   // what this hub offers for signing in; claimed: it has an owner
let timer = null;

// ------------------------------------------------------------------ small helpers
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === false || v == null) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(3)) if (kid != null && kid !== false) e.append(kid);
  return e;
}
function s(tag, attrs, ...kids) {             // an SVG element
  const e = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null && v !== false) { if (k === "text") e.textContent = v; else e.setAttribute(k, v); }
  for (const kid of kids.flat(3)) if (kid != null && kid !== false) e.append(kid);
  return e;
}
const fill = (el, ...kids) => { el.replaceChildren(...kids.flat(3).filter((k) => k != null && k !== false)); return el; };
const pic = (w, hgt, ...kids) => s("svg", { viewBox: `0 0 ${w} ${hgt}`, width: w, height: hgt, "aria-hidden": "true" }, ...kids);
const line = { fill: "none", stroke: "currentColor", "stroke-width": "1.5", "stroke-linecap": "round", "stroke-linejoin": "round" };
const ICON = {
  // BouncingMoon's mark, exactly as the landing page draws it: a solid left half and a dotted right arc. Below 24px the
  // dots would blur, so the small one has fewer, bigger dots on the same arc.
  mark: (px = 30) => s("svg", { viewBox: "0 0 64 64", width: px, height: px, "aria-hidden": "true", class: "mark" },
    s("path", { d: "M30 10a22 22 0 0 0 0 44z", fill: "currentColor" }),
    s("path", { d: "M34 10.4a22 22 0 0 1 0 43.2", fill: "none", stroke: "currentColor", "stroke-width": px < 24 ? "6" : "4", "stroke-linecap": "round", "stroke-dasharray": px < 24 ? "0 17.5" : "0 10.6", "stroke-dashoffset": px < 24 ? "-3.5" : null })),
  load: (say, cls = "boot") => h("div", { class: cls, role: "status" },
    h("div", { class: "bm-load", "aria-hidden": "true" },
      h("span", { class: "bm-floor" }),
      h("span", { class: "bm-moon" },
        s("svg", { viewBox: "0 0 64 64" }, s("path", { d: "M30 10a22 22 0 0 0 0 44z" })),
        h("i"), h("i"), h("i"), h("i"), h("i"), h("i"))),
    say ? h("p", { class: "bm-say", text: say }) : h("span", { class: "vh", text: "Loading…" })),
  down: () => pic(9, 6, s("path", { d: "M1 1l3.5 3.5L8 1", ...line, "stroke-width": "1.4" })),
  toc: () => pic(16, 14, s("path", { d: "M1 2h14M1 7h14M1 12h9", ...line, "stroke-width": "1.6" })),
  files: () => pic(16, 14, s("path", { d: "M1 2.5h5l1.5 2H15v8H1z", ...line })),
  find: () => pic(15, 15, s("circle", { cx: "6.3", cy: "6.3", r: "4.6", ...line }), s("path", { d: "M9.8 9.8L14 14", ...line })),
  check: () => pic(12, 12, s("path", { d: "M2 6.4l2.6 2.6L10 3.4", ...line, "stroke-width": "1.8" })),
  lock: () => pic(11, 13, s("rect", { x: "1", y: "5.5", width: "9", height: "6.5", rx: "1.2", fill: "currentColor" }), s("path", { d: "M3 5.5V3.8a2.5 2.5 0 015 0v1.7", ...line, "stroke-width": "1.4" })),
  trash: () => pic(13, 13, s("path", { d: "M1.5 3.2h10M4.6 3.2V1.6h3.8v1.6M2.8 3.2l.7 8.4h6l.7-8.4", ...line, "stroke-width": "1.3" })),
};
// The shell's icons, one set: a 16-unit grid drawn at 15px, a 1.5 stroke, round caps, the text's colour. Only marks that
// mean one thing without a tooltip; wherever one stands alone, its word is in a title and an aria-label.
const i16 = (...kids) => s("svg", { class: "i", viewBox: "0 0 16 16", width: "15", height: "15", "aria-hidden": "true", focusable: "false", ...line }, ...kids);
const p16 = (...ds) => () => i16(...ds.map((d) => s("path", { d })));
const IC = {
  check: p16("M3 8.6l3.2 3.1L13 4.6"), x: p16("M4 4l8 8M12 4l-8 8"), nextDown: p16("M8 2.5v10.5M3.8 8.8L8 13l4.2-4.2"), play: p16("M5 3.2v9.6L12.6 8z"), pause: p16("M5.5 3.5v9", "M10.5 3.5v9"), back: p16("M3.8 3.5v9", "M12.6 3.8L6.4 8l6.2 4.2z"), fwd: p16("M12.2 3.5v9", "M3.4 3.8L9.6 8l-6.2 4.2z"), plus: p16("M8 3v10M3 8h10"), dash: p16("M4 8h8"),
  stop: () => i16(s("rect", { x: "3.8", y: "3.8", width: "8.4", height: "8.4", rx: "1.2" })),
  down: p16("M8 2.5v8.2M4.4 7.3L8 10.9l3.6-3.6M3 13.5h10"),                       // into a tray: a download
  reply: p16("M6.5 3.8L2.8 7.5l3.7 3.7", "M2.8 7.5h6.7a3.7 3.7 0 0 1 3.7 3.7v1.3"),
  share: p16("M8 2.2v8M5 5.1l3-2.9 3 2.9", "M4.2 7.6H3v6.2h10V7.6h-1.2"),
  more: () => i16(...["3", "8", "13"].map((cx) => s("circle", { cx, cy: "8", r: ".9" }))),
  search: () => i16(s("circle", { cx: "7", cy: "7", r: "4.5" }), s("path", { d: "M10.4 10.4l3.3 3.3" })),
  folder: p16("M2 4.2h4.2l1.5 1.6H14v6.9H2z"),
  cloud: p16("M4.6 12.6h7a2.9 2.9 0 0 0 .5-5.76A4.1 4.1 0 0 0 4.2 6.1a3.25 3.25 0 0 0 .4 6.5z"),   // a cloud machine
  computer: p16("M3 4h10v6.5H3z", "M1.5 12.5h13"),                                               // a computer of yours
  clock: () => i16(s("circle", { cx: "8", cy: "8", r: "5.8" }), s("path", { d: "M8 4.8V8l2.2 1.4" })),
  code: p16("M5.6 4.4L2 8l3.6 3.6M10.4 4.4L14 8l-3.6 3.6"),
  edit: p16("M10.6 2.8l2.6 2.6-7.6 7.6-3.2.6.6-3.2z", "M9.2 4.2l2.6 2.6"),
  key: () => i16(s("circle", { cx: "5.4", cy: "10.6", r: "2.7" }), s("path", { d: "M7.3 8.7l6-6M11.3 4.7l1.8 1.8M9.6 6.4l1.5 1.5" })),
  trash: p16("M2.8 4.4h10.4", "M6.2 4.4V2.8h3.6v1.6", "M4.2 4.4l.7 8.8h6.2l.7-8.8"),
  again: p16("M13 8a5 5 0 1 1-1.46-3.54", "M13.2 2.6v2.8h-2.8"),
  grip: () => i16(...[[6, 4], [10, 4], [6, 8], [10, 8], [6, 12], [10, 12]].map(([cx, cy]) => s("circle", { cx, cy, r: ".9", fill: "currentColor", stroke: "none" }))),                                  // try it again: test a key
  pin: p16("M9.6 2.2l4.2 4.2-1.9.6-2.6 2.6.2 2.6-1.3 1.3L2.5 7.8l1.3-1.3 2.6.2L9 4.1z", "M5.3 10.7L2.2 13.8"),
  // the four checks an idea must pass, each its own mark: a quoted source, code that ran, the data's files, another's eye
  quote: p16("M3.4 11V8.2a3.6 3.6 0 0 1 2.9-3.5M9.7 11V8.2a3.6 3.6 0 0 1 2.9-3.5M3.4 8.4h2.7V11H3.4zM9.7 8.4h2.7V11H9.7z"),
  data: () => i16(s("ellipse", { cx: "8", cy: "4.4", rx: "4.6", ry: "1.9" }), s("path", { d: "M3.4 4.4v7.2c0 1 2.1 1.9 4.6 1.9s4.6-.9 4.6-1.9V4.4M3.4 8c0 1 2.1 1.9 4.6 1.9s4.6-.9 4.6-1.9" })),
  eye: () => i16(s("path", { d: "M1.6 8S4 3.8 8 3.8 14.4 8 14.4 8 12 12.2 8 12.2 1.6 8 1.6 8z" }), s("circle", { cx: "8", cy: "8", r: "1.9" })),
  need: () => i16(s("circle", { cx: "8", cy: "8", r: "3.6", fill: "currentColor", stroke: "none" })),      // blue: needs you
  wait: () => i16(s("circle", { cx: "8", cy: "8", r: "4" })),                                                // grey: waits
  work: () => i16(s("circle", { cx: "8", cy: "8", r: "5", "stroke-dasharray": "2.2 2.4" })),                 // amber: working now
  // the report's reader: listen (headphones), a note (a speech bubble with +), versions (a clock turning back), back, send, a link
  listen: () => i16(s("path", { d: "M2.8 10V8a5.2 5.2 0 0 1 10.4 0v2" }), s("rect", { x: "2.2", y: "9.4", width: "2.8", height: "4.4", rx: "1" }), s("rect", { x: "11", y: "9.4", width: "2.8", height: "4.4", rx: "1" })),
  note: p16("M2.5 3h11v7.6H7l-3 2.6v-2.6H2.5z", "M8 4.9v3.8M6.1 6.8h3.8"),
  history: p16("M2.8 8a5.2 5.2 0 1 0 1.5-3.7", "M2.5 2.6v2.6h2.6M8 5.2V8l2 1.4"),
  chevL: p16("M10 3.5L5.5 8l4.5 4.5"),
  send: p16("M2.5 8h9M8 4.2L11.8 8 8 11.8"),
  link: p16("M6.8 9.2a2.6 2.6 0 0 0 3.7 0l2-2a2.6 2.6 0 0 0-3.7-3.7l-.8.8", "M9.2 6.8a2.6 2.6 0 0 0-3.7 0l-2 2a2.6 2.6 0 0 0 3.7 3.7l.8-.8"),
};

// ---- the theme: the system's by default, or the one picked in View › Theme (theme.js applies it before the first paint)
function theme(v) {
  if (v === undefined) { try { return localStorage.getItem("bm_theme") || "system"; } catch { return "system"; } }
  try { if (v === "system") localStorage.removeItem("bm_theme"); else localStorage.setItem("bm_theme", v); } catch {}
  applyTheme(v);
  return v;
}
function applyTheme(v) {
  const root = document.documentElement, fixed = v === "light" || v === "dark";
  if (fixed) root.setAttribute("data-theme", v); else root.removeAttribute("data-theme");
  for (const m of document.querySelectorAll('meta[name="theme-color"]')) {     // the address bar matches the page
    const dark = fixed ? v === "dark" : /dark/.test(m.getAttribute("media") || "");
    m.setAttribute("content", dark ? "#0f1114" : "#ffffff");
  }
}
applyTheme(theme());

const store = {
  get() { try { return localStorage.getItem("relay_key") || sessionStorage.getItem("relay_key"); } catch { return null; } },
  set(k, remember) {
    try { (remember ? localStorage : sessionStorage).setItem("relay_key", k);
          (remember ? sessionStorage : localStorage).removeItem("relay_key"); } catch {}
  },
  clear() { try { localStorage.removeItem("relay_key"); sessionStorage.removeItem("relay_key"); } catch {} },
  // a sign-out in any tab of this browser leaves a new mark: what a tab started before it (confirming it's you) can see
  // it ended, even before that tab hears of the sign-out
  out() { try { return localStorage.getItem("relay_out") || ""; } catch { return ""; } },
  markOut() { try { localStorage.setItem("relay_out", Date.now().toString(36) + Math.random().toString(36).slice(2)); } catch {} },
  // the "keep me signed in" choice must survive the trip through the email link, which may open a new tab
  remember(v) {
    try { if (v === undefined) return localStorage.getItem("relay_remember") !== "0"; localStorage.setItem("relay_remember", v ? "1" : "0"); } catch {}
    return v === undefined ? true : v;
  },
  last(v) { try { if (v === undefined) return localStorage.getItem("relay_notebook"); if (v) localStorage.setItem("relay_notebook", v); else localStorage.removeItem("relay_notebook"); } catch {} return null; },
};

// `retried`: this call already went once more after confirming it's you, or after taking another tab's new sign-in: it
// doesn't go again (at most one retry per request), and it shows no sheet of its own
async function api(method, path, body, key = KEY, retried = false) {
  const seq = nbSeq;
  const opening = method === "GET" && !NB && /^\/labs\/[^/]+\/notebook(?:\?|$)/.test(path);
  const signal = opening ? AbortSignal.timeout(90000) : undefined;   // a big notebook's first read can take a while
  const headers = {};
  if (key) headers.Authorization = "Bearer " + key;
  // what you last saw may be kept on this device for when there's no signal (sw.js): only when you chose to stay signed in
  if (method === "GET" && key) { try { if (localStorage.getItem("relay_key") === key) headers["X-Relay-Keep"] = "1"; } catch {} }
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let r;
  // While BouncingMoon restarts for an update (a few seconds), its host answers 502/503 or drops the line.
  // Reading and setting things can safely go again; sending can't (it may have gone through), so it says so.
  const again = method !== "POST";
  try {
    for (const pause of again ? [1500, 4000, 0] : [0]) {
      try { r = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store", signal }); }
      catch (e) { if (signal?.aborted || !pause || navigator.onLine === false) throw e; await nap(pause); continue; }
      if (!pause || ![502, 503, 504].includes(r.status) || path.startsWith("/health")) break;
      await nap(pause);
    }
  } catch {
    if (signal?.aborted) throw new Error("This notebook took too long to open.");
    if (opening && seq !== nbSeq) throw new Error("You opened another notebook.");
    const down = navigator.onLine !== false;          // the device has a signal: it's BouncingMoon that can't be reached
    offline(true, down);
    const e = new Error(down ? (method === "GET" ? "Can't reach BouncingMoon. It catches up when it's back." : "Can't reach BouncingMoon, so that wasn't sent. Try again in a moment.")
      : method === "GET" ? "You're offline. BouncingMoon catches up when you're back." : "You're offline, so that wasn't sent. Try again when you're back.");
    e.offline = true;
    throw e;
  }
  if (method === "GET" && r.ok && r.headers.get("X-Relay-State") && seq === nbSeq && LAB && path.split("?")[0] === `/labs/${enc(LAB)}/notebook` && !/[?&]full=1(&|$)/.test(path)) nbState = r.headers.get("X-Relay-State");     // the notebook, as of this state
  if (r.headers.get("X-Relay-Offline") === "1") offline(true, navigator.onLine !== false);   // a kept copy: say so
  else offline(false);
  let data = null;
  try { data = await r.json(); } catch {}
  if (!r.ok) {
    const e = new Error((data && typeof data.detail === "string") ? data.detail
      : [502, 503, 504].includes(r.status) ? (again ? "BouncingMoon is restarting for an update. Try again in a moment." : "BouncingMoon is restarting for an update, so that may not have gone through. Look for it in the notebook, then try again in a moment.")
      : r.status >= 500 ? "Something went wrong on BouncingMoon's side. Try again in a moment." : "That didn't work. Try again.");
    e.status = r.status; e.data = data;
    if (r.status === 401 && key && key === KEY) {
      // another tab may have just swapped this sign-in for a new one (it confirmed it's you): take that, if it's still
      // you, and go again once. Never clear a newer sign-in another tab saved.
      if (!retried && await follow(key)) return api(method, path, body, KEY, true);
      if (key === KEY) signOut(key.startsWith("rly_sess_") ? "Your session ended. Sign in again." : undefined, key);
    }
    // what could make a sign-in last (a passkey, a new recovery code, moving it) asks you to confirm it's you, then goes again
    if (r.status === 403 && data && data.step_up === true && key && key === KEY && !retried) {
      if (await stepUp(data)) return api(method, path, body, KEY, true);      // confirming swapped the session: the new one goes
      e.message = "Not done: confirm it's you first.";
    }
    throw e;
  }
  return data;
}
const nap = (ms) => new Promise((ok) => setTimeout(ok, ms));
const plural = (n, one, many = one + "s") => `${n} ${Number(n) === 1 ? one : many}`;      // 1 minute, 2 minutes
function offline(on, down) {
  const n = $("offnote");
  n.textContent = !on ? "" : down ? "Can't reach BouncingMoon. Showing what you last saw." : "Offline. Showing what you last saw.";
  n.classList.toggle("show", on);
  document.documentElement.classList.toggle("offcopy", on);
}
// BouncingMoon on this device: the app opens at once from a saved copy (sw.js). A deploy makes a new copy, but the page
// open now still runs the old one: so it asks for the new one when you come back to the tab (and every half hour), and
// when the new copy takes over it loads again by itself, at once unless you're typing, in a sheet or mid-tap, else once
// that's over or you leave
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js", { scope: "/" }).then((reg) => {
    const check = () => reg.update().catch(() => {});
    setInterval(check, 30 * 60 * 1000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) check(); });
  }).catch(() => {});
  let had = !!navigator.serviceWorker.controller, stale = false;
  // a field in use (typed in, or just clicked into to type: the first keys come a moment later), or a sheet open: wait
  // until the tab is hidden, or the focus leaves a field nothing was typed in. Dec 19: the page loaded itself again a few
  // seconds after opening, as the Ask box was typed in
  const field = (a) => a && (a.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));
  // or a tap still under way: a menu open, a press on its way to the hub, a row saying what a tap did (its 8 s), or
  // text selected to copy. Dec 19: a load came mid-press, and the Declined row under the finger went with it
  const doing = () => !!openMenu || ui.sending.size > 0 || [...(ui.doneRows || new Map()).values()].some((v) => v.until > Date.now())
    || !!String(getSelection() || "").trim();
  const busy = () => field(document.activeElement) || !!document.querySelector("dialog.sheet[open]") || doing();
  const empty = (a) => !(a.isContentEditable ? a.textContent : a.value || "").trim();
  const reload = () => {                            // the Ask box had the focus: it gets it back after the load (askBar)
    try { const a = document.activeElement; if (a && a.id === "ask-text" && LAB) sessionStorage.setItem("bm_ask_focus", LAB); } catch {}
    location.reload(); };
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (!had) { had = true; return; }               // its first worker on this device: the page is already the new one
    if (document.hidden || !busy()) reload(); else { stale = true; if (!field(document.activeElement)) whenStill(); } });
  document.addEventListener("visibilitychange", () => { if (stale && document.hidden) reload(); });
  // in use: a key, the pointer (moved, held down) or a scroll. A load waits until the pointer is up and the page has been
  // still a moment, so the click that took the focus away lands, and a reload never comes mid-gesture
  let activeAt = 0, held = false, leftAt = null;
  const active = () => { activeAt = Date.now(); };
  for (const k of ["keydown", "pointermove", "wheel", "scroll"]) document.addEventListener(k, active, { capture: true, passive: true });
  document.addEventListener("pointerdown", () => { held = true; active(); }, true);
  for (const k of ["pointerup", "pointercancel"]) document.addEventListener(k, () => { held = false; active(); }, true);
  const STILL = 1500;
  const whenStill = () => { clearTimeout(leftAt); leftAt = setTimeout(() => {
    if (!stale || document.hidden || field(document.activeElement)) return;     // a field took the focus again: it waits on that one
    if (held || busy() || Date.now() - activeAt < STILL) return whenStill();    // a sheet, a menu, a tap under way: once it's over
    reload(); }, STILL); };
  document.addEventListener("focusout", (e) => {    // clicked into, then left with nothing typed: nothing to lose now
    if (stale && field(e.target) && empty(e.target)) whenStill(); });
  setInterval(() => { const a = document.activeElement;     // or left in an empty field for half a minute, untouched: it loads, the focus kept
    if (stale && field(a) && empty(a) && !document.querySelector("dialog.sheet[open]") && !doing() && !held && Date.now() - activeAt > 30000) reload(); }, 10000);
}
function forgetKept() {                       // signing out: what was kept on this device goes too
  try { caches.keys().then((ks) => ks.filter((k) => k.startsWith("relay-data")).forEach((k) => caches.delete(k))); } catch {}
  // and the worker forgets too: a load still on its way when you sign out is never kept (sw.js counts sign-outs)
  try { navigator.serviceWorker.controller && navigator.serviceWorker.controller.postMessage({ relay: "forget" }); } catch {}
}

const isOwner = () => ME && (ME.owner || ME.role === "admin");
const slug = (input) => input.addEventListener("input", () => { const v = input.value.toLowerCase().replace(/\s+/g, "-"); if (v !== input.value) input.value = v; });
// each way of writing a time, made once: a toLocale…String call with options builds its formatter afresh every time, and a
// notebook draws hundreds of times (it was seconds of a big notebook's draw)
const fmt = (() => { const kept = new Map(); return (locale, o) => { const k = JSON.stringify([locale, o]);
  if (!kept.has(k)) kept.set(k, new Intl.DateTimeFormat(locale, o)); return kept.get(k); }; })();
const hhmm = (t) => fmt([], { hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(t * 1000));
const hhmmss = (t) => fmt([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(new Date(t * 1000));
function day(t) {
  const d = new Date(t * 1000), now = new Date();
  return d.toDateString() === now.toDateString() ? hhmm(t) : fmt(undefined, { month: "short", day: "numeric" }).format(d);
}
const stamp = (t) => { const d = new Date(t * 1000); return fmt(undefined, { year: d.getFullYear() === new Date().getFullYear() ? undefined : "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(d); };
// how long something in Needs you has waited, in a word or two: now, 4 min, 2 h, yesterday, Dec 12. The exact time is its
// title. Hours while it's the same day (or under six hours), then the day.
function waited(t) {
  const s_ = Math.max(0, Date.now() / 1000 - t), d = new Date(t * 1000), now = new Date(), y = new Date(now);
  y.setDate(now.getDate() - 1);
  if (s_ < 60) return "now";
  if (s_ < 3600) return `${Math.floor(s_ / 60)} min`;
  if (d.toDateString() === now.toDateString() || s_ < 6 * 3600) return `${Math.floor(s_ / 3600)} h`;
  if (d.toDateString() === y.toDateString()) return "yesterday";
  return fmt(undefined, { month: "short", day: "numeric", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" }).format(d);
}
// the small grey time on a Needs you row (no colour: colour is for state); the clock below keeps its words current
const sinceMark = (t, cls) => t ? h("time", { class: "since" + (cls ? " " + cls : ""), datetime: new Date(t * 1000).toISOString(), "data-t": String(t),
  title: `Waiting since ${stamp(t)}` }, waited(t)) : null;
setInterval(() => { if (document.hidden) return;
  for (const el of document.querySelectorAll("time.since[data-t]")) { const w = waited(Number(el.dataset.t)); if (el.textContent !== w) el.textContent = w; } }, 30000);
const dur = (sec) => sec == null ? "" : sec < 60 ? `${Math.round(sec)}s` : sec < 3600 ? `${Math.round(sec / 60)}m` : `${(sec / 3600).toFixed(sec < 36000 ? 1 : 0)}h`;
const money = (v) => `$${v < 10 ? v.toFixed(2) : Math.round(v)}`;
function num(v, digits = 4) {                 // a measured number, at the precision a results table uses
  if (v == null || !Number.isFinite(v)) return "–";
  const a = Math.abs(v);
  if (a !== 0 && (a < 0.001 || a >= 1e6)) return v.toExponential(2);
  return a >= 100 ? v.toFixed(1) : a >= 10 ? v.toFixed(2) : v.toFixed(digits);
}
const pval = (p) => p == null ? "–" : p < 0.0001 ? p.toExponential(1) : p < 0.01 ? p.toFixed(4) : p.toFixed(2);
const signed = (v, digits = 4) => v == null ? "–" : (v > 0 ? "+" : "") + num(v, digits);

// the old way to copy, when the clipboard API says no: a hidden box selected and copied. Inside an open sheet the box
// goes in the sheet (a modal makes the rest of the page inert, so a box on the page can't be selected), and iPhone
// needs the range set by hand. True when it copied.
function legacyCopy(text, near) {
  const host = (near && near.closest && near.closest("dialog[open]")) || document.body;
  const t = h("textarea", { readonly: "", "aria-hidden": "true", style: "position:fixed;top:0;left:0;opacity:0;font-size:16px" }); t.value = text;
  host.append(t); t.focus({ preventScroll: true }); t.select(); try { t.setSelectionRange(0, text.length); } catch {}
  let ok = false; try { ok = document.execCommand("copy"); } catch {}
  t.remove(); return ok;
}
// a phone's share sheet for a link (Messages, Mail, Copy): offered where there is one and the screen is touch
const shareable = () => typeof navigator.share === "function" && (isIOS() || touchOnly());
async function shareLink(url, btn, label) {
  try { await navigator.share({ url }); }
  catch (x) { if (x && x.name === "AbortError") return; return copy(url, btn, label); }      // closed it: nothing to say
}
async function copy(text, btn, label, link = false) {
  label = label || btn.textContent;
  let ok = false;
  try { await navigator.clipboard.writeText(text); ok = true; } catch { ok = legacyCopy(text, btn); }
  if (!ok && link && typeof navigator.share === "function") {          // a link that won't copy here goes out by the share sheet
    try { await navigator.share({ url: text }); return; } catch (x) { if (x && x.name === "AbortError") return; }
  }
  btn.textContent = ok ? "Copied" : "Couldn't copy. Press and hold the text";     // said on the button that was pressed
  setTimeout(() => { btn.textContent = label; }, ok ? 1500 : 4000);
}
function copyBlock(text, label = "Copy", link = false) {
  const b = h("button", { class: "btn small", type: "button" }, label);
  b.addEventListener("click", () => copy(text, b, label, link));
  const sh = link && shareable() ? h("button", { class: "btn small", type: "button", "data-k": "share-link", onclick: (e) => shareLink(text, b, label) }, "Send…") : null;
  return h("div", { class: "stack tight" }, h("pre", { class: "cmd", text }), h("div", { class: sh ? "row" : null }, b, sh));
}

// ------------------------------------------------------------------ what floats: a word at the bottom, menus, sheets
let toastEl = null, toastTimer = null;
function toast(text, act) {
  if (!act) act = limitAct(text);
  if (!toastEl) toastEl = h("div", { class: "toast", role: "status", "aria-live": "polite" });
  const host = [...document.querySelectorAll("dialog[open]")].pop() || document.querySelector("body > .reader") || document.body;   // a sheet (or the report's reader) hides what is outside it
  if (toastEl.parentNode !== host) host.append(toastEl);
  fill(toastEl, h("span", { text }), act ? h("button", { class: "tact", type: "button", "data-k": "toast-act", onclick: () => { toastEl.hidden = true; act.run(); } }, act.label) : null);
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastEl.hidden = true; }, act ? act.ms || 8000 : Math.min(9000, 2600 + text.length * 45));
}
// Something done says so on the thing itself: a ✓ and a word that fade, beside what was pressed (found again by its data-k
// after a redraw), else beside its cell, else beside the last thing you pressed; in a sheet, inside the sheet. It floats
// in a layer of its own, so the notebook redrawing every few seconds can't take it away, and it follows its button as the
// page scrolls. With nowhere in sight to put it, it is said at the bottom of the screen, never at the top where nobody looks.
const doneWord = (text) => { const t = String(text || "Done").split(/\. /)[0].replace(/[.!]$/, ""), w = t.split(" ");
  return w.length > 5 ? w.slice(0, 5).join(" ") + "…" : t; };
let lastHit = null, markLayer = null;        // lastHit: what you pressed last, and when
const hitOf = (t) => t && t.closest ? t.closest("button, a, [role=menuitem], input, select, textarea, summary") || t : null;
addEventListener("pointerdown", (e) => { lastHit = { el: hitOf(e.target), at: Date.now() }; }, true);
addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") lastHit = { el: hitOf(e.target), at: Date.now() }; }, true);
addEventListener("keydown", (e) => {          // Escape shuts a phone panel, as it shuts a sheet (a sheet or a menu first)
  if (e.key !== "Escape" || e.defaultPrevented || document.querySelector("dialog[open]") || openMenu) return;
  const scrim = document.querySelector(".phscrim"); if (scrim) { e.preventDefault(); scrim.click(); }
});
const seen = (r) => r.width + r.height > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
function done(where, text, whole) {          // whole: the hub's own sentence, said in full (where a reply went, and why)
  const el = where && where.nodeType === 1 ? where : null;
  const k = el ? el.dataset.k : null, cid = typeof where === "string" ? where : el && el.closest("section.cell") ? el.closest("section.cell").id : null;
  const word = "✓ " + (whole ? String(text || "Done").replace(/[.!]$/, "") : doneWord(text)), ms = whole ? 6000 : 2600;
  const hit = lastHit && Date.now() - lastHit.at < 20000 ? lastHit.el : null;
  requestAnimationFrame(() => {
    const live = (x) => x && x.isConnected && !x.closest(".menu") ? x : null;
    const find = () => live(el) || (k && document.querySelector(`[data-k="${CSS.escape(k)}"]`))
      || (cid && document.getElementById(cid.startsWith("c-") ? cid : "c-" + cid)) || null;
    const sheet = [...document.querySelectorAll("dialog[open]")].pop();
    let at = find() || live(hit);
    if (sheet) {                                // a sheet hides what is outside it: inside it, by what was pressed there
      const m = h("span", { class: "donemark", role: "status", text: word, style: `animation-duration:${ms}ms` });
      if (at && sheet.contains(at)) at.after(m); else (sheet.querySelector(".sacts") || sheet).prepend(m);
      setTimeout(() => m.remove(), ms);
      return;
    }
    if (at && !seen(at.getBoundingClientRect())) at = null;     // out of sight: at the bottom of the screen instead
    if (!markLayer || !markLayer.isConnected) { markLayer = h("div", { class: "marks", "aria-live": "polite" }); document.body.append(markLayer); }
    const m = h("span", { class: "donemark float", role: "status", text: word, style: `animation-duration:${ms}ms` });
    markLayer.append(m);
    const cell = at && at.matches("section.cell"), lone = !at;
    const put = () => {                         // beside it, or under it when there's no room beside; the cell: at its top
      if (lone) { const ask = document.querySelector(".askbar"), b = ask ? ask.getBoundingClientRect().top : innerHeight;
        m.style.transform = `translate(${Math.round((innerWidth - m.offsetWidth) / 2)}px, ${Math.round(Math.min(b, innerHeight) - m.offsetHeight - 16)}px)`; return; }
      const now = live(at) || (at = find()); if (!now) return;
      const r = now.getBoundingClientRect(), w = m.offsetWidth, hh = m.offsetHeight;
      let x = r.right + 8, y = r.top + (r.height - hh) / 2;
      if (cell) { x = r.left + 12; y = Math.max(r.top, 0) + 6; }
      else if (now.closest(".askbar")) { x = Math.max(8, r.right - w); y = r.top - hh - 8; }
      else if (x + w > innerWidth - 8) { x = Math.max(8, Math.min(r.left, innerWidth - 8 - w)); y = r.bottom + 4; }
      m.style.transform = `translate(${Math.round(x)}px, ${Math.round(Math.min(Math.max(y, 4), innerHeight - hh - 4))}px)`;
    };
    put();
    const end = Date.now() + ms, follow = () => { if (!m.isConnected) return; if (Date.now() >= end) return m.remove(); put(); requestAnimationFrame(follow); };
    requestAnimationFrame(follow);
  });
}

// A menu under the button that opened it: arrow keys move, Escape closes and gives the focus back. An item is
// { label, run } with, when it has them: `about` (a live value on the right: a count, a price, a key; never an
// explanation), `icon` (one of IC) or `face` (a name) in the slot on the left, `check` (true or false: one of a set, the
// chosen one ticked in that slot), `sub` (a function giving the menu that opens in its place), `need` (the value is
// something waiting for you: blue, with its dot), `off`, `title`. "-" is a rule, { head } a quiet heading.
// Every menu is built this way, so ⌘K can list what the menus hold (commands()).
let openMenu = null, pressFrom = null;      // pressFrom: the button whose menu item is running, for press()
// opts.moon: the row it belongs to, in a sheet. The menu rises from the sheet's right edge beside that row (the row lit and
// joined to it), inside the sheet's own top and bottom; with no room beside the sheet it opens as any menu does
const MOON = (on) => { const NS = "http://www.w3.org/2000/svg", el = (tag, at) => { const e = document.createElementNS(NS, tag); for (const k in at) e.setAttribute(k, at[k]); return e; };
  const s = el("svg", { viewBox: "0 0 14 14", class: "mo", "aria-hidden": "true" });
  s.append(el("circle", { cx: "7", cy: "7", r: "5.6", fill: "none", stroke: "currentColor", "stroke-width": "1.2" }));
  if (on) s.append(el("path", { d: "M7 1.4a5.6 5.6 0 0 0 0 11.2z", fill: "currentColor" }));      // half lit, as the mark is
  return s; };
function menu(btn, items, opts) {
  if (openMenu) { const same = openMenu.btn === btn; openMenu.close(); if (same) return; }
  items = items.filter(Boolean).filter((it, i, all) => it !== "-" || (i > 0 && all[i - 1] !== "-"));   // no rule first or doubled,
  while (items[items.length - 1] === "-") items.pop();                                                // nor last
  const slot = items.some((it) => it.icon || it.face || it.check != null);
  const host = btn.closest("dialog") || document.body;
  const row = opts && opts.moon && host !== document.body ? opts.moon : null;
  const box = h("div", { class: "menu" + (slot ? " slot" : ""), role: "menu", "aria-label": opts && opts.label || null });
  for (const it of items) {
    if (it === "-") { box.append(h("hr")); continue; }
    if (it.head) { box.append(h("div", { class: "mhead" + (it.quiet ? " quiet" : ""), text: it.head })); continue; }
    const lead = !slot ? null : h("span", { class: "ic", "aria-hidden": "true" }, it.face ? avatar(it.face, "sm") : it.check != null && row ? MOON(it.check) : it.check ? IC.check() : it.icon ? IC[it.icon]() : null);
    box.append(h("button", { class: it.danger ? "dangeritem" : null, type: "button", role: it.check != null ? "menuitemradio" : "menuitem", "aria-checked": it.check != null ? String(!!it.check) : null,
      "aria-haspopup": it.sub ? "menu" : null, disabled: !!it.off, title: it.title || null, onclick: () => { close(); if (it.sub) return menu(btn, it.sub(), opts); lastHit = { el: btn, at: Date.now() }; pressFrom = btn; try { it.run(); } finally { pressFrom = null; } } },
      h("span", { class: "ml" }, lead, h("span", { text: it.label })),
      it.sub ? h("span", { class: "about", "aria-hidden": "true", text: "›" }) : it.aboutFace ? h("span", { class: "about face", title: it.about || null }, avatar(it.aboutFace, "sm"))
        : it.about ? h("span", { class: "about" + (it.need ? " need" : ""), text: it.about }) : null));
  }
  host.append(box);
  const band = row ? h("div", { class: "mband", "aria-hidden": "true" }) : null;
  let moon = false;
  let slid = false;
  if (row) { box.classList.add("moon");
    const dr = host.getBoundingClientRect(), need = box.offsetWidth + 8 - (innerWidth - dr.right);
    if (need > 0 && dr.left - need >= 8) { host.style.right = `${2 * need}px`; slid = true; }      // no room beside it: the sheet moves over (centred by auto margins, so twice)
    moon = innerWidth - host.getBoundingClientRect().right - 8 >= box.offsetWidth;
    if (moon) { host.append(band); row.classList.add("lit"); } else { box.classList.remove("moon"); if (slid) { host.style.right = ""; slid = false; } } }
  btn.setAttribute("aria-expanded", "true");
  const kids = () => [...box.querySelectorAll("button:not(:disabled)")];
  function keys(e) {
    const k = kids(), i = k.indexOf(document.activeElement);
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); btn.focus(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); (k[i + 1] || k[0]).focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); (k[i - 1] || k[k.length - 1]).focus(); }
    else if (e.key === "Tab") close();
  }
  function away(e) { if (!box.contains(e.target) && !btn.contains(e.target)) close(); }
  function place() {
    if (moon) {                                   // beside the sheet, joined to its row, never past the sheet's top or bottom
      const rr = row.getBoundingClientRect(), dr = host.getBoundingClientRect(), list = row.closest(".sbody"), lr = list ? list.getBoundingClientRect() : dr;
      if (rr.bottom <= lr.top || rr.top >= lr.bottom) { close(); return; }
      Object.assign(band.style, { left: `${rr.right}px`, top: `${Math.max(rr.top, lr.top)}px`, width: `${Math.max(0, dr.right - rr.right)}px`, height: `${Math.min(rr.bottom, lr.bottom) - Math.max(rr.top, lr.top)}px` });
      box.style.maxHeight = `${dr.height}px`;
      box.style.left = `${dr.right - 1}px`;
      const hgt = box.offsetHeight; let top = Math.max(dr.top, Math.min(rr.top + rr.height / 2 - hgt / 2, dr.bottom - hgt));
      if (dr.bottom - (top + hgt) < 12) top = dr.bottom - hgt; else if (top - dr.top < 12) top = dr.top;      // near an edge: on it, never a sliver off
      box.style.top = `${top}px`;
      return;
    }
    const r = btn.getBoundingClientRect();
    const hr = host === document.body ? null : host.getBoundingClientRect();
    const bounds = {
      left: Math.max(8, (hr ? hr.left : 0) + 8),
      right: Math.min(document.documentElement.clientWidth - 8, (hr ? hr.right : document.documentElement.clientWidth) - 8),
      top: Math.max(8, (hr ? hr.top : 0) + 8),
      bottom: Math.min(innerHeight - 8, (hr ? hr.bottom : innerHeight) - 8)
    };
    if (r.bottom < bounds.top || r.top > bounds.bottom || r.right < bounds.left || r.left > bounds.right) { close(); return; }
    const width = Math.max(0, bounds.right - bounds.left);
    box.style.minWidth = `${Math.min(220, width)}px`;
    box.style.maxWidth = `${width}px`;
    const below = bounds.bottom - r.bottom - 4, above = r.top - bounds.top - 4;
    const up = box.scrollHeight > below && above > below;
    box.style.maxHeight = `${Math.max(60, up ? above : below)}px`;
    const top = up ? r.top - Math.min(box.offsetHeight, above) - 4 : Math.min(r.bottom + 4, bounds.bottom - box.offsetHeight);
    const from = r.left > innerWidth / 2 ? r.right - box.offsetWidth : r.left;
    box.style.top = `${Math.max(bounds.top, top)}px`;
    box.style.left = `${Math.max(bounds.left, Math.min(from, bounds.right - box.offsetWidth))}px`;
  }
  function close() {
    if (openMenu !== me) return;
    openMenu = null; box.remove(); if (band) band.remove(); if (row) row.classList.remove("lit"); if (slid) host.style.right = ""; btn.setAttribute("aria-expanded", "false"); retryDraw();
    document.removeEventListener("keydown", keys, true); document.removeEventListener("pointerdown", away, true);
    document.removeEventListener("scroll", place, true);
    window.removeEventListener("resize", place);
  }
  const me = { btn, close };
  openMenu = me;
  document.addEventListener("keydown", keys, true); document.addEventListener("pointerdown", away, true);
  document.addEventListener("scroll", place, true);
  window.addEventListener("resize", place);
  place();
  const first = kids()[0]; if (first) first.focus();
}

// A sheet: a real dialog (the browser keeps the keyboard inside it and closes it on Escape).
// `run` does the work when the main button is pressed; an error it throws shows in the sheet, which stays open.
const liveSheets = new Set();
function sheet({ title, body, yes, run, validate, no = "Cancel", wide = false, full = false, danger = false, busy, onDraw, pinned = false }) {
  return new Promise((done) => {
    const err = h("p", { class: "err", role: "alert" });
    const go = yes ? h("button", { class: "btn primary" + (danger ? " danger" : ""), type: "submit" }, yes) : null, saves = yes === "Save";
    const titleId = `sheet-title-${++uid}`;
    const d = h("dialog", { class: "sheet" + (full ? " full" : wide ? " wide" : "") + (pinned ? " pinned" : ""), "aria-labelledby": titleId });
    let result = null, sending = false;        // sending: Escape, ✕ and Cancel wait (closing then would look like a cancel, and isn't)
    const content = h(go ? "form" : "div", go ? { method: "dialog", onsubmit: async (e) => {
      e.preventDefault();
      if (go.disabled) return;
      err.textContent = "";
      if (validate && !validate()) return;
      go.disabled = true; sending = true; if (saves) go.classList.add("saving"); if (busy) fill(go, saves ? h("span", { class: "savespin", "aria-hidden": "true" }) : null, busy);
      const free = setTimeout(() => { sending = false; }, 20000);        // a request that hangs never traps you in the sheet
      try { result = run ? ((await run()) ?? true) : true;
        if (saves && !stillMotion()) { go.classList.replace("saving", "saved"); fill(go, IC.check(), "Saved"); await sleep(450); }     // a Save answers: a tick, then the sheet goes
        sending = false; clearTimeout(free); if (run && LAB) await refresh(true); d.close(); }      // what it did is in the notebook when the sheet closes: its caller reads nothing again
      catch (x) { sending = false; clearTimeout(free); err.textContent = x.message || "That didn't work."; err.classList.toggle("ok", !!x.keep); go.disabled = false; go.classList.remove("saving"); go.textContent = x.keep ? "Confirm" : yes; }
    } } : null,
      h("div", { class: "shead" }, h("h2", { id: titleId, text: title }),
        h("button", { class: "x", type: "button", "aria-label": "Close", title: "Close", onclick: () => { if (!sending) d.close(); } }, IC.x())),
      h("div", { class: "sbody" }, body, err),
      yes ? h("div", { class: "sacts" }, no ? h("button", { class: "btn", type: "button", onclick: () => { if (!sending) d.close(); } }, no) : null, go) : null);
    d.append(content);
    d.addEventListener("cancel", (e) => { if (sending) e.preventDefault(); });
    const opener = document.activeElement;           // focus goes back where it came from when the sheet closes
    if (onDraw) liveSheets.add(onDraw);
    d.addEventListener("close", () => { if (onDraw) liveSheets.delete(onDraw); if (toastEl && d.contains(toastEl)) document.body.append(toastEl); d.remove(); done(result);
      const top = [...document.querySelectorAll("dialog[open]")].pop();
      if (opener && opener.isConnected && opener.focus && (!top || top.contains(opener))) opener.focus({ preventScroll: true }); });
    document.body.append(d);
    d.showModal();                                   // modal: the rest of the page is inert, so Tab stays in the sheet
    d.shut = () => d.close();
    const first = d.querySelector(".sbody input, .sbody textarea, .sbody .pick, .sbody button");
    if (first) first.focus();
  });
}
const ib = (icon, label, props = {}) => { const { cls, ...rest } = props;
  return h("button", { class: "ib" + (cls ? " " + cls : ""), type: "button", title: label, "aria-label": label, ...rest }, icon()); };
const closeSheets = () => document.querySelectorAll("dialog.sheet").forEach((d) => d.close());
const field = (label, input, hint) => h("div", null, h("label", { class: "lab", for: input.id, text: label }), input, hint ? h("p", { class: "hint", style: "margin-top:4px", text: hint }) : null);
let uid = 0;
const input = (props) => h("input", { class: "field", id: `f${++uid}`, type: "text", spellcheck: "false", autocomplete: "off", ...props });
const area = (props) => h("textarea", { class: "field", id: `f${++uid}`, rows: "3", ...props });
// A drop-down of the app's own, never the browser's: a button that shows the choice, and a list under it (above it near
// the bottom of the screen, a sheet from the bottom on a phone). To the code that uses it, it is a <select>: .value,
// a "change" event, disabled, an id for <label for>. Options are [value, text] or [value, text, a quieter second line],
// and a fourth, a group: consecutive options of one group sit under its name. With { filter: true } (a long list, like
// OpenRouter's hundreds of models) the open list has a box on top: typing there keeps the options whose words match.
// The focus stays on the button and the list follows it with aria-activedescendant (the ARIA select-only combobox):
// arrows, Home and End move, Enter or Space picks, Escape closes, Tab picks and leaves, typing a name jumps to it.
const PHONE_LIST = matchMedia("(max-width: 600px)");
const select = (options, value, allProps = {}) => {
  const { filter: filterable, preferAbove, ...props } = allProps;
  const id = props.id || `f${++uid}`;
  const opts = options.map(([v, t, sub, g]) => ({ v: String(v), t: String(t), sub: sub ? String(sub) : "", g: g ? String(g) : "" }));
  const words = opts.map((o) => `${o.t} ${o.sub} ${o.g} ${o.v}`.toLowerCase());
  const shown = h("span", { class: "pv" });
  const el = h("button", { type: "button", ...props, id, class: "field pick" + (props.class ? ` ${props.class}` : ""), role: "combobox",
    "aria-haspopup": "listbox", "aria-expanded": "false", "aria-controls": `${id}-list` }, shown, h("span", { class: "chev", "aria-hidden": "true" }, ICON.down()));
  let cur = value == null ? (opts.length ? 0 : -1) : opts.findIndex((o) => o.v === String(value));
  const paint = () => { shown.textContent = cur >= 0 ? opts[cur].t : ""; };
  Object.defineProperty(el, "value", { configurable: true, get: () => cur >= 0 ? opts[cur].v : "",
    set: (v) => { cur = opts.findIndex((o) => o.v === String(v)); paint(); mark(); } });
  paint();
  const choose = (i) => {
    if (i < 0 || i === cur) return;
    cur = i; paint(); mark();
    el.dispatchEvent(new Event("input", { bubbles: true })); el.dispatchEvent(new Event("change", { bubbles: true }));
  };
  // typing jumps: the same letter again goes to the next name that starts with it, a word goes to the first that starts so
  let typed = "", typedAt = 0;
  const find = (ch, from) => {
    const now = Date.now(); typed = now - typedAt > 700 ? ch : typed + ch; typedAt = now;
    const q = typed.toLowerCase(), same = [...q].every((c) => c === q[0]), term = same ? q[0] : q;
    const begin = same ? from + 1 : Math.max(from, 0);
    for (let k = 0; k < opts.length; k++) { const i = (begin + k) % opts.length; if (opts[i].t.toLowerCase().startsWith(term)) return i; }
    return -1;
  };
  let pop = null, lb = null, scrim = null, active = -1, watch = null, tap = null, rows = [], fq = null, none = null;
  // the open list says which option is the value: its tick and aria-selected follow every change, from a pick or from code
  function mark() {
    if (!lb) return;
    rows.forEach((r, i) => { r.setAttribute("aria-selected", String(i === cur)); fill(r.firstChild, i === cur ? ICON.check() : null); });
  }
  function setActive(i, scroll) {
    if (rows[active]) rows[active].classList.remove("on");
    active = i;
    const r = rows[i]; if (!r) { el.removeAttribute("aria-activedescendant"); if (fq) fq.removeAttribute("aria-activedescendant"); return; }
    r.classList.add("on"); el.setAttribute("aria-activedescendant", r.id); if (fq) fq.setAttribute("aria-activedescendant", r.id);
    if (!scroll) return;
    if (r.offsetTop < lb.scrollTop) lb.scrollTop = r.offsetTop;
    else if (r.offsetTop + r.offsetHeight > lb.scrollTop + lb.clientHeight) lb.scrollTop = r.offsetTop + r.offsetHeight - lb.clientHeight;
  }
  const move = (i) => setActive(Math.max(0, Math.min(opts.length - 1, i)), true);
  // with a filter, the keys move among the options still shown
  const shownIdx = () => opts.map((_, i) => i).filter((i) => !rows[i] || !rows[i].hidden);
  const step = (d) => { const sh = shownIdx(); if (!sh.length) return; const k = sh.indexOf(active); setActive(sh[k < 0 ? 0 : Math.max(0, Math.min(sh.length - 1, k + d))], true); };
  function narrow() {
    const terms = fq.value.toLowerCase().split(/\s+/).filter(Boolean);
    rows.forEach((r, i) => { r.hidden = !terms.every((t) => words[i].includes(t)); });
    [...lb.querySelectorAll(".lbg")].forEach((g) => { let n = g.nextElementSibling, any = false; while (n && !n.classList.contains("lbg")) { if (n.classList.contains("lbo") && !n.hidden) { any = true; break; } n = n.nextElementSibling; } g.hidden = !any; });
    const sh = shownIdx();
    none.hidden = sh.length > 0;
    if (!sh.includes(active)) setActive(sh.length ? sh[0] : -1, false);
    lb.scrollTop = 0;
    if (active >= 0) setActive(active, true);
    place();
  }
  // what is on screen: the visual viewport (a pinch zoom shows only part of the page), in the page's fixed coordinates
  const seen = () => { const v = window.visualViewport;
    return v ? { left: v.offsetLeft, top: v.offsetTop, width: v.width, height: v.height } : { left: 0, top: 0, width: document.documentElement.clientWidth, height: innerHeight }; };
  // its button is out of sight: scrolled off the screen, or out of a box that scrolls (a sheet, the side panel)
  const gone = (r, vp) => {
    if (r.bottom <= vp.top || r.top >= vp.top + vp.height || r.right <= vp.left || r.left >= vp.left + vp.width) return true;
    for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
      if (!/(auto|scroll|hidden)/.test(getComputedStyle(a).overflowY)) continue;
      const b = a.getBoundingClientRect(); if (r.bottom <= b.top || r.top >= b.bottom) return true;
    }
    return false;
  };
  function place() {
    if (!pop) return;
    const vp = seen();
    if (pop.classList.contains("sheetlist")) {             // the sheet: across the bottom of what is on screen, zoomed or not
      pop.style.left = `${vp.left}px`; pop.style.width = `${vp.width}px`; pop.style.maxHeight = `${Math.round(vp.height * .62)}px`;
      const tall = pop.getBoundingClientRect().height; pop.style.bottom = "auto"; pop.style.top = `${vp.top + vp.height - tall}px`;
      document.documentElement.style.setProperty("--lift", `${pop.offsetHeight}px`);   // a word at the bottom goes above it
      return;
    }
    const r = el.getBoundingClientRect();
    if (gone(r, vp)) return close(false);
    const right = vp.left + vp.width, bottom = vp.top + vp.height;
    pop.style.minWidth = `${Math.min(r.width, vp.width - 16)}px`; pop.style.maxHeight = "";
    const below = bottom - r.bottom - 12, above = r.top - vp.top - 12, want = Math.min(pop.offsetHeight, 320);
    const up = (preferAbove && above >= want) || (below < want && above > below);
    pop.style.maxHeight = `${Math.max(96, Math.min(320, up ? above : below))}px`;
    pop.style.top = `${up ? r.top - 4 - pop.offsetHeight : r.bottom + 4}px`;
    pop.style.left = `${Math.max(vp.left + 8, Math.min(r.left, right - pop.offsetWidth - 8))}px`;
  }
  const away = (e) => { if (e.target === scrim) return; if (!pop.contains(e.target) && !el.contains(e.target) && !(el.labels && [...el.labels].some((l) => l.contains(e.target)))) close(false); };
  const follow = (e) => { if (pop && !(e.target instanceof Node && pop.contains(e.target))) place(); };
  const resized = () => { if (pop && pop.classList.contains("sheetlist") !== PHONE_LIST.matches) close(false); else place(); };
  function open(at) {
    if (el.disabled || !opts.length) return;
    if (openMenu) openMenu.close();
    const host = el.closest("dialog") || document.body, phone = PHONE_LIST.matches;
    const name = el.getAttribute("aria-label") || (el.labels && el.labels[0] ? el.labels[0].textContent.trim() : "");
    lb = h("div", { class: "lb", id: `${id}-list`, role: "listbox", "aria-label": name || null });
    rows = opts.map((o, i) => h("div", { class: "lbo", id: `${id}-o${i}`, role: "option", "aria-selected": String(i === cur) },
      h("span", { class: "tick", "aria-hidden": "true" }, i === cur ? ICON.check() : null),
      h("span", { class: "lbt" }, h("span", { text: o.t }), o.sub ? h("span", { class: "sub", text: o.sub }) : null)));
    rows.forEach((r, i) => { if (opts[i].g && (i === 0 || opts[i - 1].g !== opts[i].g)) lb.append(h("div", { class: "lbg", role: "presentation", "aria-hidden": "true", text: opts[i].g })); lb.append(r); });
    if (filterable) {
      none = h("div", { class: "lbnone", hidden: true, text: "Nothing matches." }); lb.append(none);
      fq = h("input", { class: "lbq", type: "search", placeholder: "Type to filter", autocomplete: "off", spellcheck: "false", role: "combobox",
        "aria-label": `Filter ${name ? name.toLowerCase() : "the list"}`, "aria-controls": `${id}-list`, "aria-expanded": "true", "aria-autocomplete": "list" });
      fq.addEventListener("input", narrow);
      fq.addEventListener("keydown", (e) => {
        const k = e.key;
        if (k === "ArrowDown") step(1); else if (k === "ArrowUp") step(-1); else if (k === "PageDown") step(10); else if (k === "PageUp") step(-10);
        else if (k === "Enter") { choose(active); close(true); }
        else if (k === "Escape") close(true);
        else if (k === "Tab") { choose(active); close(false); return; }
        else return;
        e.preventDefault(); e.stopPropagation();
      });
      fq.addEventListener("blur", (e) => { if (e.relatedTarget !== el) close(false); });
    }
    pop = h("div", { class: phone ? "lbpop sheetlist" : "lbpop" }, phone && name ? h("div", { class: "lbhead", "aria-hidden": "true", text: name }) : null, fq, lb);
    if (phone) {
      // the sheet's shade: a tap closes it, a swipe does nothing (and never scrolls the page under it, which stays still)
      scrim = h("div", { class: "lbscrim" }); host.append(scrim);
      scrim.addEventListener("pointerdown", (e) => { tap = { x: e.clientX, y: e.clientY }; });
      scrim.addEventListener("pointerup", (e) => { if (tap && Math.hypot(e.clientX - tap.x, e.clientY - tap.y) < 10) close(false); tap = null; });
      scrim.addEventListener("touchmove", (e) => e.preventDefault(), { passive: false });
      document.documentElement.classList.add("lbopen");
    }
    host.append(pop);
    pop.addEventListener("mousedown", (e) => { if (e.target !== fq) e.preventDefault(); });   // the focus stays on the button (or the filter)
    lb.addEventListener("click", (e) => { const o = e.target.closest(".lbo"); if (!o) return; choose(rows.indexOf(o)); close(true); });
    lb.addEventListener("pointermove", (e) => { const o = e.target.closest(".lbo"); if (o && e.pointerType === "mouse") setActive(rows.indexOf(o), false); });
    el.setAttribute("aria-expanded", "true");
    if (fq) fq.focus({ preventScroll: true }); else el.focus({ preventScroll: true });
    document.addEventListener("pointerdown", away, true); addEventListener("scroll", follow, true); addEventListener("resize", resized);
    if (window.visualViewport) { visualViewport.addEventListener("resize", follow); visualViewport.addEventListener("scroll", follow); }
    // it closes when its button goes away or is turned off, whatever did it
    watch = new MutationObserver(() => { if (!el.isConnected || el.disabled) close(false); });
    watch.observe(document.body, { childList: true, subtree: true }); watch.observe(el, { attributes: true, attributeFilter: ["disabled"] });
    openMenu = me;
    if (!phone) el.scrollIntoView({ block: "nearest" });
    place();
    if (pop) move(at);
  }
  function close(back) {
    if (!pop) return;
    const was = pop, shade = scrim;
    pop = null;                                   // first: removing a focused filter box blurs it, which closes again
    was.remove(); if (shade) shade.remove();
    lb = scrim = tap = fq = none = null; active = -1; rows = [];
    document.documentElement.classList.remove("lbopen"); document.documentElement.style.removeProperty("--lift");
    el.setAttribute("aria-expanded", "false"); el.removeAttribute("aria-activedescendant");
    document.removeEventListener("pointerdown", away, true); removeEventListener("scroll", follow, true); removeEventListener("resize", resized);
    if (window.visualViewport) { visualViewport.removeEventListener("resize", follow); visualViewport.removeEventListener("scroll", follow); }
    if (watch) watch.disconnect(); watch = null;
    if (openMenu === me) { openMenu = null; retryDraw(); }
    if (back && el.isConnected) el.focus({ preventScroll: true });
  }
  const me = { btn: el, close: () => close(false) };
  el.addEventListener("click", () => { if (pop) close(true); else open(cur >= 0 ? cur : 0); });
  el.addEventListener("blur", (e) => { if (!fq || e.relatedTarget !== fq) close(false); });
  el.addEventListener("keyup", (e) => { if (e.key === " ") e.preventDefault(); });   // a button clicks on Space's keyup: the list has had it
  el.addEventListener("keydown", (e) => {
    if (el.disabled || e.ctrlKey || e.metaKey) return;
    const k = e.key, last = opts.length - 1, word = typed && Date.now() - typedAt < 700;
    if (!pop) {
      if (k === "ArrowDown" || k === "ArrowUp" || k === "Enter" || k === " ") open(cur >= 0 ? cur : 0);
      else if (k === "Home" || k === "End") open(k === "Home" ? 0 : last);
      else if (k.length === 1 && !e.altKey && filterable && k !== " ") { open(Math.max(cur, 0)); if (fq) { fq.value = k; narrow(); } }
      else if (k.length === 1 && !e.altKey) { const i = find(k, cur); open(i >= 0 ? i : Math.max(cur, 0)); }
      else return;
    } else if (k === "Tab") { choose(active); return close(false); }   // Tab keeps what is highlighted, as a <select> does
    else if (k === "Escape") close(true);
    else if (k === "Enter" || (k === " " && !word) || (k === "ArrowUp" && e.altKey)) { choose(active); close(true); }
    else if (k === "ArrowDown") move(active + 1);
    else if (k === "ArrowUp") move(active - 1);
    else if (k === "Home") move(0);
    else if (k === "End") move(last);
    else if (k === "PageDown") move(active + 10);
    else if (k === "PageUp") move(active - 10);
    else if (k.length === 1 && !e.altKey) { const i = find(k, active); if (i >= 0) move(i); }
    else return;
    e.preventDefault(); e.stopPropagation();
  });
  return el;
};

// ------------------------------------------------------------------ who wrote a cell: a round mark with their letter or their app's logo, in the ink
// a maker only OpenRouter runs shows by its own name (mistral, deepseek…); its agents get the neutral agent colour
const COMPANY = { anthropic: "Anthropic", openai: "OpenAI", google: "Google", xai: "xAI", meta: "Meta", mistral: "Mistral AI", alibaba: "Alibaba (Qwen)",
  deepseek: "DeepSeek", cohere: "Cohere", microsoft: "Microsoft", amazon: "Amazon", nvidia: "NVIDIA", moonshot: "Moonshot AI", zhipu: "Zhipu (Z.ai)", minimax: "MiniMax", perplexity: "Perplexity" };
const COMPANY_OF = { claude: "anthropic", openai: "openai", codex: "openai", gemini: "google", grok: "xai" };
const TINT = { anthropic: "#B5562B", openai: "#0E7C66", google: "#7B4AB8", xai: "#4A5560", person: "#3B5BA9", agent: "#6B5B3E" };
// An agent's own colour, chosen by its person, else its company's: the colour of its name in running text (agentRef)
const AGENT_COLORS = { ink: "#3B3833", blue: "#1E4F90", green: "#1A6B4C", oxide: "#8A3B24", amber: "#835300", plum: "#6B3A78", teal: "#1F6870", slate: "#4F5966" };
const LOGO = { claude: "claude", "claude-code": "claude", codex: "codex", openai: "openai", gemini: "gemini", grok: "grok", muse: "muse", cursor: "cursor", copilot: "copilot", openrouter: "openrouter" };
function who(handle) {                        // what the notebook knows about a name
  const p = (NB && NB.people[handle]) || null, a = AGENTS[handle] || null, q = p || a;
  const person = q ? (q.person === true || q.role === "human") : ME && handle === ME.handle;
  // the company the hub counts for a second opinion (agents it runs, a helper's app, a provider its person set): never a guess from a name
  const company = !q ? null : q.company !== undefined ? q.company || null : a && a.company !== undefined ? a.company || null
    : (a && a.hosted && (a.hosted.maker || COMPANY_OF[a.hosted.provider])) || null;
  const name = (a && a.name) || (p && p.name) || handle;
  const kind = person ? "" : (a && a.kind_label) || (p && p.kind_label) || "";
  const color = (a ? a.color : p && p.color) || null;
  // its app's logo: the model it runs on, the app it was connected from, the helper app on its computer, else the app the hub
  // names in its kind ("Codex · Mac"); never a guess from its handle
  const app = /^(claude code|claude|codex|gemini|grok|cursor|copilot|openai|openrouter)\b/i.exec(kind);
  const logo = person ? null : LOGO[(a && a.hosted && a.hosted.provider) || (q && q.provider)] || LOGO[a && a.listener && a.listener.app]
    || (app && LOGO[app[1].toLowerCase().replace(" ", "-")]) || null;
  return { handle, name, kind, color, logo, person, company, tint: TINT[person ? "person" : company || "agent"] || TINT.agent, you: ME && handle === ME.handle,
    about: (a && a.about) || "", alone: a ? !!a.works_alone : !!(p && (p.runs || p.listening)),
    type: person ? "person" : (a && a.kind) || (p && (p.model ? "hosted" : p.helper ? "helper" : "chat_app")) || "chat_app",
    title: person ? (ME && handle === ME.handle ? "You" : handle) : [name === handle ? handle : `${name} (${handle})`, kind, company ? COMPANY[company] || company : null].filter(Boolean).join(" · ") };
}
// how an agent reads in a list or a picker: its name, then what else is asked for, then the kind, then why it isn't working now
const nowWord = (w) => { const a = AGENTS[w.handle];
  if (a) { const s = agentState(a); return ["", "Person", "Ready", "Working"].includes(s) ? null : /^(Codex|Claude)/.test(s) ? s : s[0].toLowerCase() + s.slice(1); }
  return w.alone || w.type === "person" ? null : w.type === "helper" ? "asleep" : w.type === "chat_app" ? "when asked" : null; };
// in a picker: its name, and under it, quieter, the rest
const optLines = (handle, ...extra) => { const w = who(handle); return [w.name, [...extra, w.kind || null, nowWord(w)].filter(Boolean).join(" · ")]; };
const nm = (handle) => handle === "relay" && !AGENTS.relay ? "the hub" : who(handle).name;     // its name, else its handle; the hub itself is "the hub"
const nmYou = (handle) => who(handle).you ? "You" : nm(handle);
function avatar(handle, cls = "") {
  if (handle == null) return h("span", { class: "av hub " + cls, title: "Worked out by the hub from the record. No model is involved.", "aria-hidden": "true" }, h("i", { text: "H" }));
  const w = who(handle);
  return h("span", { class: `av ${w.you ? "me " : ""}${w.logo ? "logo " : ""}${cls}`, title: w.title, "aria-hidden": "true" },
    w.logo ? h("i", { style: `--logo:url("/logos/${w.logo}.svg")` }) : h("i", { text: w.person && !w.you && !/\bxs\b/.test(cls) ? initials(w.name) : (w.name[0] || "?").toUpperCase() }));
}
// a person other than you: two letters, so they never read as an agent with the same first letter (Gabriel and glm)
const initials = (name) => { const ws = String(name || "?").split(/[\s._-]+/).filter(Boolean);
  return (ws.length > 1 ? ws[0][0] + ws[1][0] : (ws[0] || "?").slice(0, 2)).toUpperCase(); };
// ---- a name in running text. An agent: plain text in its own colour (its colour, else its company's), made dark or light
// enough for 4.5:1 on the page in each theme, with its small mark, linked to its latest cell. A person: bold, in the ink.
const rgbOf = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const lumOf = (rgb) => { const v = rgb.map((c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; }); return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]; };
const ratioOf = (a, b) => { const x = lumOf(a), y = lumOf(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
const GROUNDS = { light: ["#FFFFFF", "#F6F7F8", "#F0F3F8"], dark: ["#0F1114", "#171A1F", "#1C2027"] };   // the page, a code cell, a hover
function inkFor(hex, theme) {                  // the colour, darkened (light theme) or lightened (dark) until it reads at 4.5:1
  let rgb = rgbOf(hex);
  const grounds = GROUNDS[theme].map(rgbOf), ok = () => grounds.every((g) => ratioOf(rgb, g) >= 4.5);
  for (let i = 0; i < 60 && !ok(); i++) rgb = rgb.map((v) => theme === "dark" ? v + (255 - v) * 0.08 : v * 0.92);
  return "#" + rgb.map((v) => Math.round(v).toString(16).padStart(2, "0")).join("").toUpperCase();
}
const colorOf = (handle) => { const w = who(handle); return (w.color && AGENT_COLORS[w.color]) || w.tint; };
function agentRef(handle, text, still) {      // still: no link (inside a button)
  const w = who(handle);
  if (w.person) return h("b", { class: "pn", title: w.title, text: text || nmYou(handle) });
  const c = colorOf(handle), last = NB && !still ? [...NB.cells].reverse().find((k) => k.by === handle) : null;
  return h(last ? "a" : "span", { class: "an", style: `--al:${inkFor(c, "light")};--ad:${inkFor(c, "dark")}`, title: w.title,
    href: last ? "#c-" + last.id : null, onclick: last ? (e) => { e.preventDefault(); jump(last.id); } : null }, avatar(handle, "xs"), text || w.name);
}
const byline = (handle) => h("span", { class: "who", title: handle == null ? "Worked out by the hub from the record. No model is involved." : who(handle).title },
  avatar(handle, "sm"), h("span", { text: handle == null ? "Hub, no model" : nmYou(handle) }));

// ------------------------------------------------------------------ passkeys (Face ID, a fingerprint, the device PIN)
const CAN_PASSKEY = !!(window.PublicKeyCredential && navigator.credentials);
const b64u = (b) => btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64u = (t) => Uint8Array.from(atob(t.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
async function passkeySignIn() {
  const o = await api("POST", "/auth/passkey/options", {}, null);
  const c = await navigator.credentials.get({ publicKey: { challenge: unb64u(o.challenge), rpId: o.rpId,
    userVerification: o.userVerification, timeout: o.timeout, allowCredentials: [] } });
  const r = c.response;
  return api("POST", "/auth/passkey/signin", { id: c.id, type: c.type, response: { clientDataJSON: b64u(r.clientDataJSON),
    authenticatorData: b64u(r.authenticatorData), signature: b64u(r.signature), userHandle: r.userHandle ? b64u(r.userHandle) : null } }, null);
}
async function passkeyAdd(again) {   // the session at each call: confirming it's you (step-up) may swap it in between
  const o = await api("POST", "/auth/passkey/register/options", {});
  const c = await navigator.credentials.create({ publicKey: { ...o, challenge: unb64u(o.challenge), user: { ...o.user, id: unb64u(o.user.id) },
    excludeCredentials: o.excludeCredentials.map((x) => ({ ...x, id: unb64u(x.id) })) } });
  try {
    return await api("POST", "/auth/passkey/register", { id: c.id, type: c.type, label: deviceName(),
      response: { clientDataJSON: b64u(c.response.clientDataJSON), attestationObject: b64u(c.response.attestationObject) } }, KEY, true);
  } catch (x) {
    // asked to confirm only now: this passkey's challenge is used up, so once confirmed it starts over with a new one
    if (!again && x.data && x.data.step_up === true && await stepUp(x.data)) return passkeyAdd(true);
    throw x;
  }
}
function deviceName() {        // what the list calls this passkey: the kind of device it lives on
  const ua = navigator.userAgent || "";
  for (const [rx, name] of [[/iPhone/, "iPhone"], [/iPad/, "iPad"], [/Android/, "Android"], [/CrOS/, "Chromebook"],
    [/Macintosh|Mac OS/, "Mac"], [/Windows/, "Windows"], [/Linux/, "Linux"]]) if (rx.test(ua)) return name;
  return "Passkey";
}
// Confirming it's you: a code sent to the email on file, or a passkey. The hub then swaps the session for a new one, fresh
// for 10 minutes (a copy of the old token stops working); this device keeps the new one where it kept the old.
// Several refused calls at once share one sheet.
// `from`: the sign-in that asked, and `out`: the sign-out mark when it asked. A confirmation that comes back after this
// tab, or any tab of this browser, signed out (or moved to another sign-in) never brings it back: its new session is
// ended on the hub instead. (The hub ends it too: signing out with the old token ends the one it was swapped for.)
function adopt(token, from, out) {
  if (!token) return false;
  if (!from || KEY !== from || store.out() !== out) {
    fetch("/auth/signout", { method: "POST", headers: { Authorization: "Bearer " + token }, cache: "no-store" }).catch(() => {});
    return false;
  }
  let local = true; try { local = localStorage.getItem("relay_key") === from; } catch {}
  KEY = token; store.set(token, local);
  if (ME) listenForChanges();          // the change listener held the old token: it starts again with this one
  return true;
}
// another tab saved a new sign-in in place of `old` (it confirmed it's you): take it, if it's still the same person
async function follow(old) {
  const now = store.get();
  if (!now || now === old || KEY !== old || !ME) return false;
  try {
    const me = await api("GET", "/agents/me", undefined, now, true);
    if (me.handle !== ME.handle || KEY !== old) return false;
  } catch { return false; }
  KEY = now; listenForChanges();
  return true;
}
const pushEndpoint = async () => { try { const s = await pushSub(); return s ? s.endpoint : null; } catch { return null; } };
let stepping = null;
function stepUp(info) {
  stepping = stepping || stepUpSheet(info || {}).finally(() => { stepping = null; });
  return stepping;
}
async function stepUpSheet(info) {
  let byPasskey = false, sent = false;
  const code = input({ inputmode: "numeric", autocomplete: "one-time-code", placeholder: "123 456", "aria-label": "The code from the email", maxlength: "9", "data-k": "stepup-code" });
  const codeRow = field("The code we sent", code); codeRow.hidden = true;
  const said = h("p", { class: "err", role: "alert" });
  const pk = info.passkey && CAN_PASSKEY ? h("button", { class: "btn", type: "button", "data-k": "stepup-passkey", onclick: async (e) => {
    const b = e.currentTarget; b.disabled = true; said.textContent = "";
    try {
      const from = KEY, out = store.out(), endpoint = await pushEndpoint();
      const o = await api("POST", "/auth/step-up/passkey/options", {});
      const c = await navigator.credentials.get({ publicKey: { challenge: unb64u(o.challenge), rpId: o.rpId, userVerification: o.userVerification,
        timeout: o.timeout, allowCredentials: o.allowCredentials.map((x) => ({ ...x, id: unb64u(x.id) })) } });
      const r = c.response;
      const confirmed = await api("POST", "/auth/step-up/passkey", { id: c.id, type: c.type, endpoint, response: { clientDataJSON: b64u(r.clientDataJSON),
        authenticatorData: b64u(r.authenticatorData), signature: b64u(r.signature), userHandle: r.userHandle ? b64u(r.userHandle) : null } }, from);
      byPasskey = adopt(confirmed.token, from, out); b.closest("dialog").close();
    } catch (x) { said.textContent = passkeyErr(x); b.disabled = false; }
  } }, "Use a passkey instead") : null;
  const how = info.email ? `To keep your account yours, confirm it's you. We'll email a code to ${info.email}.`
    : pk ? "To keep your account yours, confirm it's you with your passkey."
    : "To keep your account yours, this needs a recent sign-in. Sign out, sign in again, then try once more.";
  const ok = await sheet({ title: "Confirm it's you", yes: info.email ? "Email me a code" : null, no: "Cancel", busy: "Working…",
    body: [h("p", { class: "hint", text: how }), codeRow, pk ? h("div", null, pk) : null, said],
    run: async () => {
      if (!sent) { await api("POST", "/auth/step-up/email", {}); sent = true; codeRow.hidden = false; code.focus();
        throw Object.assign(new Error(`A code is on its way to ${info.email}. Type it here.`), { keep: true }); }
      const from = KEY, out = store.out();   // this browser's notifications move with it to the new session; a copied token's don't
      return adopt((await api("POST", "/auth/step-up/verify", { code: code.value, endpoint: await pushEndpoint() }, from)).token, from, out);
    } });
  return !!ok || byPasskey;
}
const passkeyErr = (x) => x && x.name === "NotAllowedError" ? "Cancelled, or no passkey for BouncingMoon on this device." : (x && x.message) || "That didn't work.";

// ------------------------------------------------------------------ the door: sign in, join, make the hub yours
// Left: what this is, shown as the thing itself. Right: the one thing to do now.
function door(title, lede, ...kids) {
  stopLive();
  document.title = "BouncingMoon";
  fill(app, h("div", { class: "door" },
    h("section", { class: "about" }, h("a", { class: "wm", href: "/" }, ICON.mark(30), "BouncingMoon"),
      h("img", { class: "doormoon", src: "/static/landing-moon.webp", alt: "", "aria-hidden": "true", decoding: "async" }),
      h("h1", { text: "There's a lot left to prove and disprove." }),
      h("p", { class: "doorsub", text: "Go bend some science." })),
    h("main", { class: "enter" }, h("h2", { text: title }), lede ? h("p", { class: "dim", text: lede }) : null, ...kids)));
}
const ways = (...links) => h("div", { class: "ways" }, ...links.filter(Boolean));
const way = (text, fn) => h("button", { class: "link", type: "button", onclick: fn }, text);

function offerPasskey(title, lede, done, extra) {
  // leaving with neither a passkey nor a saved recovery code would lock you out: skipping waits until the code is copied
  const keep = (extra || []).find((b) => /recovery code/i.test(b.textContent));
  const later = way("Continue without a passkey", done);
  if (keep) { later.disabled = true; later.title = "Copy your recovery code first"; keep.addEventListener("click", () => { later.disabled = false; later.title = ""; }); }
  const err = h("p", { class: "err", role: "alert" });
  const add = h("button", { class: "btn primary", type: "button" }, "Add a passkey");
  add.addEventListener("click", async () => {
    add.disabled = true; err.textContent = "";
    try { await passkeyAdd(); done(); } catch (x) { err.textContent = passkeyErr(x); add.disabled = false; }
  });
  door(title, lede, h("div", { class: "stack tight" }, h("div", null, add), err), ways(...(extra || []), later),
    keep ? h("p", { class: "hint", text: "Without a passkey, your recovery code is the only way back in. Copy it somewhere safe first." }) : null);
}

function signin(message, mode) {
  mode = mode || (!AUTH.claimed ? "key" : AUTH.open ? "email" : CAN_PASSKEY ? "start" : AUTH.email ? "email" : "key");
  if (mode === "email") return emailSignin(message);
  if (mode === "key") return keySignin(message);
  const err = h("p", { class: "err", role: "alert", text: message || "" });
  const b = h("button", { class: "btn primary", type: "button" }, "Sign in with a passkey");
  b.addEventListener("click", async () => {
    b.disabled = true; err.textContent = "";
    try { await signedIn(await passkeySignIn(), true); } catch (x) { err.textContent = passkeyErr(x); b.disabled = false; }
  });
  door("Sign in", "Face ID, a fingerprint or your device PIN.", h("div", { class: "stack tight" }, h("div", null, b), err),
    ways(AUTH.email ? way("Email me a code", () => signin(null, "email")) : null, way(AUTH.claimed ? "Use a recovery code" : "Use the setup code", () => signin(null, "key"))),
    firstTime());
  b.focus();
}
// below the sign-in: a claimed hub is invite-only
const firstTime = () => AUTH.open ? null : AUTH.claimed
  ? h("p", { class: "hint" }, "New here? BouncingMoon is invite-only for now. ", way("Ask for an invite", askInvite))
  : null;

// a stranger asks the hub's owner for an invite: a name, a way back to them, a line about why
function askInvite() {
  const name = input({ placeholder: "Your name", autocomplete: "name", maxlength: "60", "aria-label": "Your name" });
  const contact = input({ placeholder: "Email", autocomplete: "email", maxlength: "120", "aria-label": "How to reach you" });
  const note = input({ placeholder: "What are you researching? (optional)", maxlength: "300", "aria-label": "Note" });
  const trap = h("input", { type: "text", name: "website", tabindex: "-1", autocomplete: "off", class: "trap", "aria-hidden": "true" });
  const err = h("p", { class: "err", role: "alert" });
  const btn = h("button", { class: "btn primary", type: "submit" }, "Ask for an invite");
  const form = h("form", { class: "stack tight", onsubmit: async (e) => {
    e.preventDefault();
    if (!name.value.trim() || contact.value.trim().length < 3) { err.textContent = "Add your name and how to reach you."; return; }
    btn.disabled = true; err.textContent = "";
    try {
      await api("POST", "/invite-requests", { name: name.value.trim(), contact: contact.value.trim(), note: note.value.trim() || null, apps: [], website: trap.value || null }, null);
      door("Asked", "When you're in, you'll get a link.", ways(way("Back", () => signin(null))));
    } catch (x) { err.textContent = x.message; btn.disabled = false; }
  } }, name, contact, note, trap, h("div", null, btn), err);
  door("Ask for an invite", "Whoever runs this BouncingMoon gets your note.", form, ways(way("I have an account", () => signin(null))));
  name.focus();
}

function keySignin(message) {
  const code = input({ type: "password", placeholder: AUTH.claimed ? "Recovery code" : "Setup code", autocomplete: "current-password",
    "aria-label": AUTH.claimed ? "Your recovery code" : "The hub's setup code" });
  const remember = h("input", { type: "checkbox", checked: store.remember() });
  const err = h("p", { class: "err", role: "alert", text: message || "" });
  const btn = h("button", { class: "btn primary", type: "submit" }, "Continue");
  const form = h("form", { class: "stack tight", onsubmit: async (e) => {
    e.preventDefault();
    const k = code.value.trim(); if (!k) return;
    btn.disabled = true; err.textContent = "";
    try {
      const me = await api("GET", "/agents/me", undefined, k);
      store.remember(remember.checked);
      if (me.role === "admin") { KEY = k; ME = me; return claim(remember.checked); }   // first-time setup
      KEY = k; ME = me; store.set(k, remember.checked); enter();
    } catch (x) { err.textContent = x.status === 401 ? "That code isn't recognised." : x.message; btn.disabled = false; }
  } }, code, h("div", null, btn), h("label", { class: "check" }, remember, "Keep me signed in"), err);
  // a hub nobody has made theirs yet: only its setup code opens it (there's no account for an email or a passkey yet)
  if (!AUTH.claimed) door("Set up this BouncingMoon", "Nobody has made this hub theirs yet. Whoever runs the server set a setup code there (RELAY_ADMIN_TOKEN): type it here once, then pick your name and add a passkey.", form);
  else door("Sign in", "The recovery code you saved when you joined.", form,
    ways(CAN_PASSKEY ? way("Use a passkey", () => signin(null, "start")) : null, AUTH.email ? way("Email me a code", () => signin(null, "email")) : null));
  code.focus();
}

function emailSignin(message, prefill) {
  if (!AUTH.email) return door("Sign in", "Email sign-in isn't set up on this hub, so no code would come. Sign in another way.", h("p", { class: "err", role: "alert", text: message || "" }),
    ways(CAN_PASSKEY && AUTH.claimed ? way("Use a passkey", () => signin(null, "start")) : null, way(AUTH.claimed ? "Use a recovery code" : "Use the setup code", () => signin(null, "key"))));
  const email = input({ type: "email", placeholder: "Email", autocomplete: "email", "aria-label": "Email", value: prefill || "" });
  const err = h("p", { class: "err", role: "alert", text: message || "" });
  const btn = h("button", { class: "btn primary", type: "submit" }, "Email me a code");
  const form = h("form", { class: "stack tight", onsubmit: async (e) => {
    e.preventDefault();
    const v = email.value.trim(); if (!v || !v.includes("@")) { err.textContent = "Type your email first."; return; }
    btn.disabled = true; err.textContent = "";
    try { await api("POST", "/auth/email", { email: v }, null); checkEmail(v); }
    catch (x) { err.textContent = x.message; btn.disabled = false; }
  } }, email, h("div", null, btn), err);
  door(AUTH.open ? "Sign in or sign up" : "Sign in", AUTH.open ? "Your email, then the code we send. New here? The same code makes your account." : "We'll email you a code.", form,
    ways(CAN_PASSKEY ? way("Use a passkey", () => signin(null, "start")) : null, way("Use a recovery code", () => signin(null, "key"))));
  email.focus();
}

function checkEmail(email) {
  let left = 60;     // the mail service sends to one address at most once a minute
  const resend = h("button", { class: "link", type: "button", disabled: true });
  const note = h("p", { class: "hint", role: "status" });
  const paint = () => { resend.textContent = left > 0 ? `Resend in ${left}s` : "Resend"; resend.disabled = left > 0; };
  const count = () => { clearInterval(timer); left = 60; paint(); timer = setInterval(() => { left--; paint(); if (left <= 0) { clearInterval(timer); timer = null; } }, 1000); };
  resend.addEventListener("click", async () => {
    resend.disabled = true;
    try { await api("POST", "/auth/email", { email }, null); note.textContent = "Sent again."; count(); }
    catch (x) { note.textContent = x.message; resend.disabled = false; }
  });
  // a code can't be used up by a mail scanner opening links before you do
  const code = input({ inputmode: "numeric", autocomplete: "one-time-code", maxlength: "12", placeholder: "Code", "aria-label": "Code from the email" });
  const go = h("button", { class: "btn primary", type: "submit" }, "Sign in");
  const err = h("p", { class: "err", role: "alert" });
  const form = h("form", { class: "stack tight", onsubmit: async (e) => {
    e.preventDefault();
    const v = code.value.replace(/\s+/g, ""); if (!v) { err.textContent = "Type the code from the email."; return; }
    go.disabled = true; err.textContent = "";
    try { await signedIn(await api("POST", "/auth/verify", { email, code: v }, null)); }
    catch (x) { err.textContent = x.message; go.disabled = false; }
  } }, code, h("div", null, go), err);
  door("Check your email", email, form, ways(resend, way("Use a recovery code", () => { clearInterval(timer); timer = null; signin(null, "key"); })), note);
  code.focus();
  count();
}

async function signedIn(r, byPasskey) {      // a hub session from /auth/session, /auth/verify or a passkey
  clearInterval(timer); timer = null;
  if (r.lab && !/^#n\//.test(location.hash)) history.replaceState(null, "", "#n/" + r.lab);   // invited: the notebook opens
  ME = await api("GET", "/agents/me", undefined, r.token); KEY = r.token;
  store.set(r.token, store.remember());
  if (!byPasskey && CAN_PASSKEY && ME.role === "human") {
    // once per device: "Use Face ID next time?" (whatever other devices have), and not again after a no (Passkeys… in Me adds one later)
    const asked = `bm_pk_offered_${ME.handle}`;
    let before = false; try { before = !!localStorage.getItem(asked); localStorage.setItem(asked, "1"); } catch {}
    if (!before) return offerPasskey("Use Face ID next time?", "Add a passkey on this device: Face ID, a fingerprint or its PIN, instead of an email code.", enter);
  }
  enter();
}
// Mail scanners open links (and run this page) before people do, so a link only signs in on a press.
function finishLink(link) {
  const go = h("button", { class: "btn primary", type: "button" }, "Sign in");
  const err = h("p", { class: "err", role: "alert" });
  go.addEventListener("click", async () => {
    go.disabled = true; err.textContent = "";
    try {
      await signedIn(link.hash ? await api("POST", "/auth/verify", { token_hash: link.hash }, null)
                               : await api("POST", "/auth/session", { access_token: link.token }, null));
    } catch (x) {
      if (x.status === 403) return signin(x.message || "That email isn't on this hub yet. Ask the owner to add you.", "email");
      err.textContent = x.message; go.disabled = false;
    }
  });
  door("One press to finish signing in", null, h("div", { class: "stack tight" }, h("div", null, go), err));
  go.focus();
}

// An invite link (/join#inv_…): a person joins with one press and a passkey; an agent's link shows the line to run.
// The code is read from the #fragment, then wiped from the address bar before anything is drawn.
const installLine = (code, kind) => `curl -fsSL ${ORIGIN}/install.sh | sh -s -- ${code} ${kind}`;
const installLineWin = (code, kind) => `& ([scriptblock]::Create((irm ${ORIGIN}/install.ps1))) -Code ${code} -App ${kind}`;
// the helper's one line, for the computer it goes on: Mac or Linux (a terminal), or Windows (PowerShell), picked from this
// browser and switchable; on a phone, a word that it goes on a computer
function installBlock(code, kind) {
  const win0 = /windows/i.test(navigator.userAgent || "") || computerWord() === "windows";
  const box = h("div", { class: "stack tight" });
  const seg = (on) => { fill(box,
      h("div", { class: "seg", role: "radiogroup", "aria-label": "The computer it goes on" },
        ...[[false, "Mac or Linux"], [true, "Windows"]].map(([w, label]) => h("button", { type: "button", role: "radio", "aria-checked": String(w === on), "data-k": "os-" + (w ? "win" : "unix"), onclick: () => seg(w) }, label))),
      h("p", { class: "hint", text: on ? "In PowerShell on that computer:" : "In a terminal on that computer:" }),
      copyBlock(on ? installLineWin(code, kind) : installLine(code, kind)),
      isPhone() ? h("p", { class: "hint", text: "This goes on the computer where the app is signed in, not on this phone." }) : null); };
  seg(win0);
  return box;
}
async function joinView(code) {
  const out = () => { history.replaceState(null, "", "/app"); signin(); };
  let inv = null;
  if (/^inv_[\w-]{8,}$/.test(code)) { try { inv = await api("POST", "/invites/peek", { code }, null); } catch {} }
  if (!inv || inv.state !== "pending")
    return door("This link has run out", inv && inv.state === "claimed" ? "It was already used. If that was you, sign in." : "Ask whoever sent it for a new one.", ways(way("Sign in", out)));
  if (inv.role !== "human") {
    const kind = { claude: "claude-code", codex: "codex" }[inv.provider];
    return door(`Join as ${inv.handle}`, kind ? "Paste this into a terminal on the computer where the agent works." : "This link is for an agent. Open it where that agent runs.",
      kind ? installBlock(code, kind) : null);
  }
  const err = h("p", { class: "err", role: "alert" });
  const go = h("button", { class: "btn primary", type: "button" }, "Join");
  go.addEventListener("click", async () => {
    go.disabled = true; err.textContent = "";
    try {
      const r = await api("POST", "/invites/claim", { code }, null);
      // the key stays out of the browser: it buys a session that expires, and is offered once as a backup
      const ses = await api("POST", "/auth/session/owner", {}, r.token);
      KEY = ses.token; ME = await api("GET", "/agents/me", undefined, ses.token);
      store.set(ses.token, true);
      history.replaceState(null, "", "/app");
      const backup = way("Copy a recovery code", null);
      backup.addEventListener("click", () => copy(r.token, backup, "Copy a recovery code"));
      if (CAN_PASSKEY) return offerPasskey(`Welcome, ${r.handle}`, "Add a passkey. It's how you'll sign in.", enter, [backup]);
      door(`Welcome, ${r.handle}`, "Keep your recovery code somewhere safe. It's how you'll sign in.",
        h("div", null, h("button", { class: "btn primary", type: "button", onclick: enter }, "Open BouncingMoon")), ways(backup));
    } catch (x) { err.textContent = x.status === 404 ? "This link has run out. Ask for a new one." : x.message; go.disabled = false; }
  });
  door("You're invited", `${inv.host ? inv.host + " added you to BouncingMoon" : "You're invited to BouncingMoon"} as ${inv.handle}.`, h("div", { class: "stack tight" }, h("div", null, go), err));
  go.focus();
}

// first sign-in with the setup code: make the hub yours, then forget the code
function claim(remember) {
  const name = input({ placeholder: "Your name", autocomplete: "username", maxlength: "32", "aria-label": "Your name" });
  slug(name);
  const err = h("p", { class: "err", role: "alert" });
  const btn = h("button", { class: "btn primary", type: "submit" }, "Continue");
  const form = h("form", { class: "stack tight", onsubmit: async (e) => {
    e.preventDefault();
    const handle = name.value.trim(); if (!handle) { err.textContent = "Type your name first."; return; }
    btn.disabled = true; err.textContent = "";
    try {
      const r = await api("POST", "/owner", { handle });
      // the setup code is done now: from here on this hub knows you, and a passkey is how you come back
      const ses = await api("POST", "/auth/session/owner", {}, r.token);
      KEY = ses.token; ME = await api("GET", "/agents/me", undefined, ses.token);
      store.set(ses.token, remember);
      const c = way("Copy a recovery code", null);
      c.addEventListener("click", () => copy(r.token, c, "Copy a recovery code"));
      if (CAN_PASSKEY) return offerPasskey(`Welcome, ${r.handle}`, "The hub is yours. Add a passkey and you won't need a code again.", enter, [c]);
      door(`Welcome, ${r.handle}`, "The hub is yours. Keep your recovery code somewhere safe.",
        h("div", null, h("button", { class: "btn primary", type: "button", onclick: enter }, "Open BouncingMoon")), ways(c));
    } catch (x) { err.textContent = x.message; btn.disabled = false; }
  } }, name, h("div", null, btn), err);
  door("Make it yours", "Pick the name you'll go by.", form);
  name.focus();
}

// `was`: the sign-in that ended. The saved sign-in is cleared only if it is still that one: another tab may have saved a newer one.
function signOut(message, was = KEY) {
  KEYS = null;                                 // the next sign-in in this tab never sees these
  if (message && LAB) {                          // the session ended under them: remember where they were reading
    const at = [...app.querySelectorAll(".nb section.cell[data-cell]")].find((el) => el.getBoundingClientRect().bottom > 80);
    try { localStorage.setItem("bm_resume", JSON.stringify({ lab: LAB, cell: at ? at.dataset.cell : null })); } catch {}
  }
  KEY = null; ME = null; NB = null; pnReset(); VOTES.clear();
  const saved = store.get(); if (!saved || !was || saved === was) { store.clear(); store.markOut(); }
  forgetKept(); stopLive(); clearInterval(timer); timer = null; clearInterval(needsTimer); needsTimer = null; clearTimeout(ui.needsLater); ui.needsLater = null; closeSheets();
  try { for (const k of Object.keys(localStorage)) if (k.startsWith("bm_ask_")) localStorage.removeItem(k); } catch {}
  signin(message);
}
// writing in a cell on a phone: the Ask box and the jump pill step aside, so the keyboard and the cell have the room
document.addEventListener("focusin", (e) => { const t = e.target; document.documentElement.classList.toggle("celledit", !!(t && t.closest && t.closest(".cell.draft, .cell .box.focus, .cell .confirm, .cell .pnote.editing, .treplyform") && !t.closest(".askbar"))); });
document.addEventListener("focusout", () => setTimeout(() => { const t = document.activeElement; if (!t || !t.closest || !t.closest(".cell.draft, .cell .box.focus, .cell .confirm, .cell .pnote.editing, .treplyform")) document.documentElement.classList.remove("celledit"); }, 0));
// a code or text draft changed in another tab: this tab shows it too, unless you're typing in one here
addEventListener("storage", (e) => {
  if (!LAB || e.key !== draftKey(LAB)) return;
  const typing = document.activeElement && document.activeElement.closest && document.activeElement.closest(".cell.draft");
  if (typing) return;
  ui.drafts = ui.drafts.filter((d) => !KEPT.has(d.kind)); restoreDrafts(); draw();
});
// signed out in another tab: this one stops showing the notebook at once, not on its next read
addEventListener("storage", (e) => { if (e.key === "relay_key" && !e.newValue && KEY && e.oldValue === KEY) signOut("You signed out in another tab."); });
// confirmed it's you in another tab: that tab's session was swapped for a new one; this tab takes it, if it's still you
addEventListener("storage", async (e) => {
  if (e.key !== "relay_key" || !e.newValue || !KEY || e.oldValue !== KEY || !ME) return;
  const old = KEY;
  try { const me = await api("GET", "/agents/me", undefined, e.newValue, true);
    if (KEY !== old) return;
    if (me.handle === ME.handle) { KEY = e.newValue; listenForChanges(); } else signOut(undefined, old); } catch {}
});
function userSignOut() {
  const k = KEY;
  KEY = null;    // first, so a 401 here can't loop back into signOut
  // this device stops getting notifications for this person: the next one to use it may not be them
  pushSub().then(async (sub) => {
    if (!sub) return;
    if (k) await fetch("/push/devices/remove", { method: "POST", headers: { Authorization: "Bearer " + k, "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: sub.endpoint }), cache: "no-store" }).catch(() => {});
    await sub.unsubscribe().catch(() => {});
  }).catch(() => {}).finally(() => {
    if (k) fetch("/auth/signout", { method: "POST", headers: { Authorization: "Bearer " + k }, cache: "no-store" }).catch(() => {});   // ends a session on the hub
  });
  history.replaceState(null, "", "/app");
  NEEDS = { count: 0, items: [] }; clearInterval(needsTimer); paintNeeds();
  signOut();
}

// ------------------------------------------------------------------ the notebook: what's loaded, and keeping it current
// A notebook is a lab: its question is the title cell, and each cell below is something the hub's record holds.
let NB = null;            // { lab, me, people, ideas, cells } from GET /labs/{id}/notebook
let AGENTS = {};          // everyone on the hub, by name
let LABS = [];            // the notebooks this person is in
let LAB = null;           // the open notebook's id; null on a blank one
let lastJson = "", liveTimer = null, loading = null, again = false, lastChange = 0;   // loading: the open attempt a read is in flight for
let nbState = "", askedFor = null, nbSeq = 0;         // the hub's state the last notebook read saw (X-Relay-State); the state a queued read was asked for
const ui = { side: matchMedia("(max-width: 760px)").matches ? null : "toc", viewer: null, drafts: [], open: new Set(), said: {}, find: "", fileFilter: "", editing: null, ver: {},
  sending: new Map() };      // what was pressed and is on its way to the hub: by data-k, and "row:" + a Needs you row's uid (press)
// A window narrowed to a phone's width: the contents become a sheet over the notebook, so it shuts (Steps opens it); widened
// again, the contents come back beside the notebook. Never a sheet that opens by itself (Dec 19: Steps 7/7 over the notebook).
matchMedia("(max-width: 760px)").addEventListener("change", (e) => {
  const was = ui.side;
  if (e.matches && ui.side) ui.side = null;
  else if (!e.matches && !ui.side) ui.side = "toc";
  if (ui.side !== was && NB) draw();
});
const idea = (id) => NB && NB.ideas.find((x) => x.id === id);
// ---- a big notebook's older cells come lean (relay/notebook.py lean()): without their long text, with a fingerprint of
// it. What each cell seen whole said is kept here by that fingerprint, and a lean cell is filled from it only when the
// fingerprints agree; else it is asked for whole before it is drawn. So no cell is ever drawn with old or missing text.
const LEAN_F = ["code", "stdout", "stderr", "log", "result", "what", "claims", "report", "words", "narration", "charts"];
const WHOLE = new Map();       // cell id -> { fp, f: its long text, v: each version's, by id }
const leanPart = (x) => { const o = {}; for (const k of LEAN_F) if (k in x) o[k] = x[k]; return o; };
function keepWhole(x) {
  if (!x || !x.fp) return;
  const v = {}; for (const y of x.versions || []) v[y.id] = leanPart(y);
  WHOLE.set(x.id, { fp: x.fp, f: leanPart(x), v });
}
function fillLean(nb) {                        // a read in: keep what came whole, fill what came lean where it can
  nb.cells.forEach((c, i) => {
    if (c.fp) return keepWhole(c);
    const k = c.lean && WHOLE.get(c.id);
    if (!k || k.fp !== c.lean) return;
    const x = { ...c, ...k.f, fp: c.lean }; delete x.lean;
    if (c.versions) x.versions = c.versions.map((y) => ({ ...y, ...(k.v[y.id] || {}) }));
    nb.cells[i] = x;
  });
}
let wholeAsk = null;                           // cells being asked for whole: id -> the promise
const wholeTried = new Map();                  // lean cells a draw asked for, by fingerprint: asked once each, never in a loop
async function fetchWhole(ids) {               // lean cells, whole, from the notebook read the hub keeps
  const lab = LAB, seq = nbSeq, want = ids.filter((id) => !(wholeAsk && wholeAsk.has(id)));
  wholeAsk = wholeAsk || new Map();
  const waits = ids.filter((id) => wholeAsk.has(id)).map((id) => wholeAsk.get(id));
  for (let k = 0; k < want.length; k += 200) {
    const part = want.slice(k, k + 200);
    const p = api("GET", `/labs/${enc(lab)}/notebook/cells?ids=${part.map(encodeURIComponent).join(",")}` + (ui.showHidden ? "&hidden=1" : ""))
      .then((got) => {
        if (lab !== LAB || seq !== nbSeq || !NB) return;
        const at = new Map(NB.cells.map((c, i) => [c.id, i]));
        for (const w of got.cells || []) { keepWhole(w); const i = at.get(w.id); if (i != null && NB.cells[i].lean && NB.cells[i].lean === w.fp) NB.cells[i] = w; }   // a newer cell waits for the list it belongs to
      }).finally(() => { for (const id of part) wholeAsk.delete(id); });
    for (const id of part) wholeAsk.set(id, p);
    waits.push(p);
  }
  try { await Promise.all(waits); return true; } catch { return false; }
}
// ---- the window: a big notebook draws its newest cells first, and earlier work above "Show earlier work" on a press.
// Anything that goes to a cell (a link, Find, Needs you, a notification) widens it to reach that cell.
const WIN = 120, WIN_MORE = 200;               // cells drawn at first; more each press
function winStart() {
  const cs = NB.cells;
  if (ui.winLab !== LAB) { ui.winLab = LAB; ui.winFrom = cs.length > WIN ? cs[cs.length - WIN].id : null; ui.winAt = null; }
  if (ui.winFrom == null) return 0;
  let i = cs.findIndex((c) => c.id === ui.winFrom);
  if (i < 0) { i = Math.max(0, Math.min(ui.winAt ?? 0, cs.length - 1)); ui.winFrom = cs[i] ? cs[i].id : null; }   // that cell went: the same place
  ui.winAt = i;
  return i;
}
const cellAt = (id) => NB ? NB.cells.findIndex((c) => c.id === id || (c.versions || []).some((v) => v.id === id || v.ref === id) || c.ref === id) : -1;
// where a cell is drawn: its own place, or the line it is folded under (a batch of data checks, the lead's housekeeping),
// the first of those in the window when one is
function drawnAt(id, from) {
  const i = cellAt(id); if (i < 0) return -1;
  const c = NB.cells[i], g = dcGroups().find((x) => x.includes(c)) || (choresBy()[c.step || 0] || []).includes(c) && choresBy()[c.step || 0] || ((dt) => dt && !ui.open.has(dt.key) && dt.cells)(detours().get(c.id));
  if (!g) return i;
  const idx = g.map((k) => NB.cells.indexOf(k));
  return idx.find((j) => j >= from) ?? idx[0];
}
// is this cell above the window, and would it be drawn once the window reaches it (not folded)?
function earlier(id) {
  if (!NB) return false;
  const from = winStart(), i = cellAt(id);
  if (i < 0 || i >= from) return false;
  const c = NB.cells[i], g = dcGroups().find((x) => x.includes(c)), ch = (choresBy()[c.step || 0] || []).includes(c);
  const dt = detours().get(c.id);
  return !(g && !ui.open.has(dcKey(g))) && !(ch && !ui.open.has("chores-" + (c.step || 0))) && !(dt && !ui.open.has(dt.key));
}
const leanIn = (a, b) => NB.cells.slice(a, b).filter((c) => c.lean).map((c) => c.id);
// widen the window to reach a cell (with every cell from there on whole), and draw: true when it widened
async function reveal(id) {
  if (!NB) return false;
  const from = winStart(), at = drawnAt(id, from);
  if (at < 0 || at >= from) return false;
  const to = Math.max(0, at - 2), lab = LAB;
  await fetchWhole(leanIn(to, from));
  if (LAB !== lab || !NB || !NB.cells[to]) return false;
  ui.winFrom = NB.cells[to].id; ui.winAt = to;
  draw();
  return true;
}
// the line above the drawn cells: earlier work, on a press (the page stays where it is: what was on screen stays put)
function earlierLine(from) {
  const more = async (all) => {
    const btn = app.querySelector('[data-k="show-earlier"]'), top = btn && btn.closest("section");
    const anchor = top && top.nextElementSibling, y = anchor ? anchor.getBoundingClientRect().top : 0;
    const to = all ? 0 : Math.max(0, from - WIN_MORE), lab = LAB;
    if (btn) { btn.disabled = true; btn.querySelector(".ew").textContent = "Opening earlier work…"; }
    const ok = await fetchWhole(leanIn(to, from));
    if (LAB !== lab || !NB) return;
    if (!ok) { if (btn) { btn.disabled = false; btn.querySelector(".ew").textContent = "Couldn't open it. Show earlier work"; } return; }
    ui.winFrom = NB.cells[to] ? NB.cells[to].id : null; ui.winAt = to;
    draw();
    if (anchor && anchor.isConnected) scrollBy(0, anchor.getBoundingClientRect().top - y);
  };
  const n = from;
  return h("section", { class: "cell chores earlier", id: "c-earlier", "data-cell": "earlier" }, h("div", { class: "gut" }),
    h("div", { class: "cbody" }, h("div", { class: "earlrow" },
      h("button", { class: "choreline", type: "button", "data-k": "show-earlier", onclick: () => more(false) },
        h("span", { class: "ew", text: "Show earlier work" }), h("span", { class: "dim", text: `${n.toLocaleString()} cell${n === 1 ? "" : "s"} before these` })),
      n > WIN_MORE ? h("button", { class: "link", type: "button", "data-k": "show-all", onclick: () => more(true) }, "Show all") : null)));
}
// a cell whose long text is on its way (it changed since it was last seen whole): a quiet line in its place, for a moment
const leanCell = (c, n) => h("section", { class: "cell", id: "c-" + c.id, tabindex: "-1", "data-cell": c.id },
  h("div", { class: "gut" }, n != null ? h("span", { text: `[${n}]` }) : null), h("div", { class: "cbody" }, h("p", { class: "hint", role: "status", text: "Opening…" })));
// an idea or a task by its own words, never "H1" or "task 123": its first few words
const gist = (text, n = 6) => { const w = String(text || "").replace(/\s+/g, " ").trim().split(" "); return w.slice(0, n).join(" ").replace(/[.,;:!?]+$/, "") + (w.length > n ? "…" : ""); };
const iname = (x) => gist(x.text);
const tname = (c) => gist(c.what, 8);
const short = (text, n = 60) => { const t = String(text || "").split(/\s+/).join(" ").trim(); return t.length > n ? t.slice(0, n - 1).trimEnd() + "…" : t; };
const isHead = () => !!(NB && NB.me.head);
const isPerson = () => !!(ME && ME.role === "human");
const agentsIn = () => NB ? Object.values(NB.people).filter((p) => !p.person) : [];
const selfRunning = (p) => p.runs || p.listening;

function stopLive() { clearTimeout(liveTimer); liveTimer = null; }
setInterval(() => { if (NB && LAB && !document.hidden && changesOk && busy()) draw({ live: true }); }, 30000);      // the clocks on running work, with no read
async function loadAgents() {
  try { AGENTS = Object.fromEntries((await api("GET", "/agents")).map((a) => [a.handle, a])); } catch {}
  return AGENTS;
}
async function enter() {                      // signed in: the notebook
  clearInterval(timer); timer = null;
  if (ME.role === "admin") return claim(store.remember());
  await loadAgents();
  if (isPerson()) loadKeys();                  // ready before Keys opens: it opens at once, never on "Loading…"
  route();
  relinkPush(); watchNeeds(); listenForChanges();
}
// What others (and other tabs) do shows within a second or two: the hub answers /changes the moment anything in your
// notebooks changes (a long poll), and the notebook is read again then. The timed reads stay as the fallback.
let changesLoop = 0, changesOk = false, lastNews = 0;   // changesOk: the long poll is answering, so nothing else needs to ask what needs you; lastNews: when it last told of a change
// The hub answers /changes the moment anything the notebook shows changes, so while it answers the timed read is only a
// safety net: once a minute, or every 20 s while work runs and the channel has said nothing for over 20 s (an answer may
// have been lost). With the long poll down: every 2 s while something runs, 4 s after a change, else 20 s. A hidden tab
// reads nothing on a timer: it reads when it is shown again.
function readWait({ hidden, ok, busy, quiet, sinceChange }) {
  if (hidden) return null;
  if (ok) return busy && quiet > 20000 ? 20000 : 60000;
  return busy ? 2000 : sinceChange < 60000 ? 4000 : 20000;
}
async function listenForChanges() {
  const me = ++changesLoop, key = KEY;
  let since = "";
  while (me === changesLoop && KEY && KEY === key) {
    try {
      const r = await api("GET", `/changes?since=${encodeURIComponent(since)}&wait=25`);
      if (me !== changesLoop || KEY !== key) return;
      // your own tap answers this too: its read already saw this state, so the notebook isn't read a second time
      if (since && r.state !== since) { lastNews = Date.now(); if (LAB && !document.hidden) { if (r.state !== nbState) refresh(false, r.state); } else if (!LAB) pickerLive(); loadNeeds(); }
      changesOk = true;
      since = r.state || since;
    } catch (x) {
      if (x.status === 401) return;
      const was = changesOk; changesOk = false;
      if (was && LAB && !loading) { stopLive(); liveTimer = setTimeout(() => refresh(), busy() ? 2000 : 4000); }
      await nap(5000);                           // the hub restarting, or no signal: the timed reads carry on meanwhile
    }
  }
}
function go(hash, replace) {
  if (replace) history.replaceState(null, "", "/app" + (hash ? "#" + hash : "")); else location.hash = hash;
  if (replace) route();
}
addEventListener("hashchange", () => { if (ME) route(); });
let hiddenAt = 0;
document.addEventListener("visibilitychange", () => { if (document.hidden) { hiddenAt = Date.now(); return; }
  if (LAB && hiddenAt && Date.now() - hiddenAt > 10 * 60000 && !(ui.since && ui.since.lab === LAB)) sinceFrom(LAB); });
document.addEventListener("visibilitychange", () => { if (!document.hidden && ME && LAB) refresh(); else if (!document.hidden && ME) pickerLive(); });
addEventListener("online", () => { if (ME && LAB) refresh(); });
addEventListener("offline", () => { changesOk = false; if (ME) offline(true, false); });

async function route() {
  if (!ME) return;
  if (openMenu) openMenu.close();
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  if (parts[0] === "new") return blank();
  if (parts[0] === "labs" && parts[1]) return go(`n/${parts[1]}` + (parts[2] ? "/" + parts.slice(2).join("/") : ""), true);   // the daily email's links: that notebook, that cell
  if (parts[0] === "n" && parts[1]) {
    const id = decodeURIComponent(parts[1]);
    // a notification's link: that cell, or a notebook-wide fix (a limit), shown once the notebook is drawn
    ui.target = parts[2] === "c" && parts[3] ? { cell: decodeURIComponent(parts[3]) } : parts[2] === "fix" && parts[3] ? { fix: decodeURIComponent(parts[3]) } : null;
    // signed back in after a session ended: back at the cell that was on screen
    try { const r = JSON.parse(localStorage.getItem("bm_resume") || "null"); localStorage.removeItem("bm_resume");
      if (r && r.lab === id && r.cell && !ui.target) ui.target = { cell: r.cell, quiet: true }; } catch {}
    ui.viewer = parts[2] === "proof" && parts[3] ? { kind: "proof", id: decodeURIComponent(parts[3]) }
      : parts[2] === "paper" && parts[3] ? { kind: "paper", id: decodeURIComponent(parts[3]) }
      : parts[2] === "compare" && parts[3] && parts[4] ? { kind: "compare", id: `${decodeURIComponent(parts[3])}|${decodeURIComponent(parts[4])}`, a: decodeURIComponent(parts[3]), b: decodeURIComponent(parts[4]) } : null;
    // a link to words in the report (Copy link in its reader): the notebook, then the report open at them
    const rpLink = parts[2] === "report" && parts[3] ? { id: decodeURIComponent(parts[3]), at: parts[4] ? safeDecode(parts.slice(4).join("/")) : null } : null;
    const chainNow = parts[2] === "chain";
    if (chainNow !== !!ui.chain) { ui.chain = chainNow; ui.chainData = null; ui.chainJson = ""; }
    if (chainNow) loadChain(id);
    if (LAB === id && NB) { draw(); goTarget(); if (rpLink) openReportAt(rpLink); return showViewer(); }
    // already opening this one (a second route while its first read is on its way): wait for that read, never start
    // over, which put the loading screen back over the notebook and took the Ask box away while it was being typed in
    if (LAB === id && opening && opening.id === id) return opening.p.then(goTarget).then(() => { if (rpLink && LAB === id) openReportAt(rpLink); });
    return openNotebook(id).then(goTarget).then(() => { if (rpLink && LAB === id) openReportAt(rpLink); });
  }
  // no notebook named: the one last open, else the newest, else a blank one
  try { LABS = await api("GET", "/labs"); } catch (x) { if (x.status === 401) return; LABS = []; }
  const last = store.last();
  const pick = LABS.find((l) => l.id === last) || LABS[0];
  go(pick ? `n/${pick.id}` : "new", true);
}
const safeDecode = (x) => { try { return decodeURIComponent(x); } catch { return x; } };
function openReportAt({ id, at }) {
  if (document.querySelector("body > .reader")) return;
  const f = (ui.data || []).find((x) => x.id === id) || { id, name: "report.md" };
  openReport(f, false, { at });
}
let opening = null;          // { id, p }: the notebook being opened, while its first read is on its way
function openNotebook(id) {
  const p = openNotebook_(id);
  opening = { id, p };
  const end = () => { if (opening && opening.p === p) opening = null; };
  p.then(end, end);
  return p;
}
async function openNotebook_(id) {
  stopLive();
  nbSeq++; LAB = id; NB = null; lastJson = ""; WHOLE.clear(); wholeTried.clear(); wholeAsk = null; ui.winLab = null; nbState = ""; askedFor = null; again = false; ui.drafts = []; ui.said = {}; ui.editing = null; ui.editBrief = null; ui.reply = null; ui.find = ""; ui.fileFilter = ""; ui.data = []; ui.showHidden = false; ui.confirm = null; ui.sel = null; ui.ver = {};
  ui.activityPerson = ""; pnReset();
  restoreDrafts(); restoreNoteEdit(); sinceFrom(id); ui.trace = null;
  loadFiles(id);
  fill(app, shell(ICON.load("Opening notebook…", "boot notebook-load")));
  const seq = nbSeq;                          // still opening after a while: say it's on its way, so it doesn't look stuck
  const slow = setTimeout(() => { const el = app.querySelector(".notebook-load .bm-say"); if (el && seq === nbSeq && !NB) el.textContent = "Still opening. A big notebook takes a little longer the first time."; }, 8000);
  try { await refresh(true); } finally { clearTimeout(slow); }
  if (LAB === id && NB && !ui.target && !ui.viewer) requestAnimationFrame(() => {   // it opens where the work is, never at the top of a long notebook
    if (LAB !== id) return;
    ui.spot = workSpot();
    const land_ = () => { const el = ui.spot && $("c-" + ui.spot.id);
      if (el) el.scrollIntoView({ block: "center", behavior: "instant" }); else scrollTo({ top: 0, behavior: "instant" });
      placeNow(); };
    if (ui.spot && !$("c-" + ui.spot.id) && earlier(ui.spot.id)) reveal(ui.spot.id).then(() => { if (LAB === id) requestAnimationFrame(land_); });   // the work is further back
    else land_();
  });
}
// the notebook's data files, for the Files list (the hub keeps them with the lab; a hub without them shows none)
function loadFiles(id) {
  return api("GET", `/labs/${enc(id)}/files`).then((f) => { if (LAB === id && f && Array.isArray(f.files)) { ui.data = f.files; if (NB) draw(); } }).catch(() => {});
}
let readWaiters = [];        // { seq, r }: presses waiting for the read with their answer in it, by the notebook they were in
const takeWaiters = (seq) => { const w = readWaiters.filter((x) => x.seq === seq); readWaiters = readWaiters.filter((x) => x.seq !== seq); return w; };
async function refresh(force, woke) {
  if (!LAB) return;
  const id = LAB, seq = nbSeq;
  if (loading === seq) { again = again === "force" || force ? "force" : true; askedFor = woke || null;   // after this read, once more,
    return new Promise((r) => { readWaiters.push({ seq, r }); setTimeout(r, 15000); }); }   // and whoever asked waits for that one (what they just did is in it), 15 s at most
  loading = seq;
  try {
    if (ui.chain) loadChain(id);                // the chain screen reads its own part alongside
    const got = await api("GET", `/labs/${enc(id)}/notebook` + (ui.showHidden ? "?hidden=1" : ""));
    if (id !== LAB || seq !== nbSeq) return;
    if (!got?.lab) throw new Error("BouncingMoon didn't send the notebook. Try again in a moment.");
    const json = JSON.stringify(got);
    fillLean(got);
    if (force || json !== lastJson) { if (json !== lastJson) lastChange = Date.now(); NB = got; lastJson = json; store.last(id); draw(force ? undefined : { live: true }); if (force) showViewer();
      loadQuestions(id);                       // Your questions: an answer may have come with this change
      if (ui.side === "files" || atLastStep()) loadFiles(id); if (ui.side === "activity" && ui.acts) { ui.acts.lab = null; } }      // something changed: Files and Activity again
    else if (pendingDraw) draw({ live: true });
    loadPnotes(id);                            // your private notes on its cells: one read, yours alone (it tries again on the next read if it failed)
  } catch (x) {
    if (id !== LAB || seq !== nbSeq || x.status === 401) return;
    if (!NB) {                                // it never opened: say so, and offer the others
      store.last(null); LAB = null;
      if (x.status === 403 || x.status === 404 || (x.status === 400 && /^No lab .*that you're in\.$/.test(x.message))) { notMember(id, seq); return; }
      fill(app, shell(h("div", { class: "empty notebook-load" },
        h("div", { role: "status" }, h("h1", { text: "Couldn't open this notebook" }),
          h("p", { text: x.message + " Work already saved in the notebook is still there." })),
        h("div", { class: "row" },
          h("button", { class: "btn primary", type: "button", "data-k": "notebook-retry", onclick: route }, "Try again"),
          h("button", { class: "btn", type: "button", onclick: openSheet }, "Open another notebook")))));
      return;
    }
  } finally {
    if (loading === seq) loading = null;
    if (id === LAB && seq === nbSeq) {
      stopLive();
      // queued by /changes for a state this read already saw: nothing new to read
      const f = again === "force", skip = again && !f && askedFor && askedFor === nbState;
      const more = again && !skip; again = false; askedFor = null;
      const w = takeWaiters(seq);
      if (more) refresh(f).finally(() => w.forEach((x) => x.r()));
      else w.forEach((x) => x.r());
      if (!more)
      // when the next timed read comes: see readWait. What only time changes (how long a task has been working) is drawn
      // again without a read
      { const wait = readWait({ hidden: document.hidden, ok: changesOk, busy: busy(), quiet: Date.now() - lastNews, sinceChange: Date.now() - lastChange });
        if (wait) liveTimer = setTimeout(() => refresh(), wait); }
    } else takeWaiters(seq).forEach((x) => x.r());      // the notebook changed under it: whoever waited on this one waits no more
  }
}
// a notebook you're not in: whose it is, a way to ask in, and back to your own. Nothing of it is shown.
async function notMember(id, seq) {
  // invited to it by email: opening the link is the yes, so it lets you in (the invite is for this signed-in address)
  if (isPerson()) { try { const j = await api("POST", `/labs/${enc(id)}/invites/accept`); if (j && j.joined && nbSeq === seq && LAB === null) return openNotebook(id); } catch {} }
  let d = null; try { d = await api("GET", `/labs/${enc(id)}/door`); } catch {}
  if (nbSeq !== seq || LAB !== null) return;
  const back = h("button", { class: "btn", type: "button", "data-k": "door-back", onclick: () => go("", true) }, "Back to your notebooks");
  const said = h("p", { class: "hint", role: "status" });
  const ask = d && !d.member && isPerson() ? h("button", { class: "btn primary", type: "button", "data-k": "door-ask", disabled: d.asked || null, onclick: async (e) => {
    const b = e.currentTarget; b.disabled = true;
    try { await api("POST", `/labs/${enc(id)}/join-asks`); b.textContent = "Asked"; said.textContent = `${d.head_name} sees your ask and can let you in.`; }
    catch (x) { said.textContent = x.message; b.disabled = false; } } }, d.asked ? "Asked" : "Ask to join") : null;
  fill(app, shell(h("div", { class: "cell" }, h("div", { class: "gut" }), h("div", { class: "cbody stack", "data-k": "not-member" },
    h("p", { text: d && !d.member ? `You're not a member of this notebook. Its head is ${d.head_name}.` : "This notebook isn't here any more, or you're not in it." }),
    d && d.asked ? h("p", { class: "hint", text: `You asked to join. ${d.head_name} can let you in.` }) : null,
    h("div", { class: "row" }, ask, back), said))));
  LAB = null; store.last(null);
}
// is anything in the notebook moving right now (so it's worth looking again soon)?
function busy() {
  if (!NB) return false;
  const soon = (c) => c.status === "working" || c.status === "waiting" && NB.people[c.by] && selfRunning(NB.people[c.by]);
  return NB.cells.some((c) => (c.kind === "task" || c.kind === "check") && soon(c) || c.kind === "experiment" && ["approved", "running"].includes(c.status)
    || c.kind === "night" && c.status === "running" || c.kind === "paper" && c.digging || c.kind === "run" && c.rerun && c.rerun.status === "running"
    || (c.pending || []).length);
}
// press a button that changes something: one press at a time, the error next to the work, then the notebook again. Until
// the hub has it and the notebook is fresh, the button stays pressed and says Sending…, and its Needs you row is locked
// with the answer it is sending: the notebook redraws every few seconds, and a button that came back unpressed would look
// like nothing happened (and a second press would send it twice).
const press = (fn) => async (e) => {
  const b = e && e.currentTarget || pressFrom, k = b && b.dataset.k, row = b && b.closest(".nrow"), rk = row && row.dataset.uid ? "row:" + row.dataset.uid : null;
  ui.ownAt = Date.now();                       // (the notifications prompt doesn't follow your own taps)
  if (b && (b.disabled || k && ui.sending.has(k) || rk && ui.sending.has(rk))) return;
  if (b) b.disabled = true;
  if (k) ui.sending.set(k, true);
  if (rk) ui.sending.set(rk, (b.textContent || "").trim());
  const was = b ? [...b.childNodes] : null;
  pressing();
  const bar = row && row.closest(".needs"), at = bar ? [...bar.querySelectorAll(".nrow")].indexOf(row) : -1;
  const was_ = row ? rowWas(row, !!(b && b.dataset.main)) : null;       // its words, before the redraw takes the row away
  let said = null, ok = false;
  try { said = await fn(); ok = true; await refresh(true); }
  catch (x) { toast(x.message || "That didn't work."); }
  finally {
    if (k) ui.sending.delete(k);
    if (rk) ui.sending.delete(rk);
    if (b) { b.disabled = false; if (b.classList.contains("pressing")) { b.classList.remove("pressing"); b.removeAttribute("aria-busy"); b.replaceChildren(...was); } }
    if (NB) draw();                            // as the hub has it now: answered, or back as it was when it failed
    const stays = ok && !!was_ && leaveDone(was_, typeof said === "string" ? said : said && said.text, said && typeof said === "object" ? said : {});     // the row stays a moment, saying what the tap did
    if (ok && !stays) done(b, typeof said === "string" ? said : said && said.text || "Done", !!(said && said.whole));     // { text, whole }: the hub's own sentence
    if (ok && at >= 0) nextNeed(row, at);
  }
};
// a decision answered in Needs you stays in its place for a few seconds, grey with a green mark and what the tap did
// ("Approved, queued to run · claudebob's run …"), so a row never just vanishes under the finger that pressed it. A tap
// that did nothing (the hub says it was already answered elsewhere: already) or set it aside (Declined: grey) has the grey
// mark and the hub's own sentence
const DONE_FOR = 8000;
const doneKey = (x) => x.uid ? `${x.k}-${x.uid}` : x.at ? `${x.k}@${x.at}` : null;      // a row, the same across redraws (its data-uid)
// main: the row's own button was pressed. Its done word is that button's ("Approved, queued to run"); anything from ⋯ or
// beside it (Decline run) says what the hub said it did. at: its place among the bar's rows (a row in "N runs to review"
// takes the group's place)
const rowWas = (row, main = true) => { const d = row.dataset, key = d.uid || (d.at ? `${d.need}@${d.at}` : null), t = row.querySelector(".ntext");
  const top = row.parentNode && row.parentNode.matches("details.need-group") ? row.parentNode : row;
  return !key ? null : { uid: key, lab: LAB, word: main && d.done || null, at: [...top.parentNode.children].filter((k) => k.matches(".nrow:not(.ndone), details")).indexOf(top),
    words: ((t && [...t.children].find((k) => !k.classList.contains("ic"))) || t || row).textContent.replace(/\s*(It )?waits for [^.]*?(OK|answer)( to run)?\.?/i, "").trim() }; };
function leaveDone(was, said, how = {}) {
  if (!was || was.lab !== LAB || (barPick()?.needs || []).some((x) => doneKey(x) === was.uid)) return false;     // still there: nothing to stand in for
  const word = (!how.already && was.word) || String(said || "Done").split(/\. /)[0].replace(/[.!]$/, "");
  (ui.doneRows = ui.doneRows || new Map()).set(was.uid, { ...was, word, grey: !!(how.already || how.grey), until: Date.now() + DONE_FOR });
  if (NB) draw({ live: true });
  setTimeout(() => { if (NB && LAB === was.lab) draw({ live: true }); }, DONE_FOR + 50);
  return true;
}
// a decision answered in Needs you: the focus goes on to the one that took its place, so the next is one Enter away
function nextNeed(row, at) {
  if (row.isConnected && row.dataset.uid && document.querySelector(`#c-next .nrow[data-uid="${CSS.escape(row.dataset.uid)}"]`)) return;
  const a = document.activeElement;
  if (a && a !== document.body && !a.closest("#c-next")) return;           // you went on elsewhere: leave the focus there
  const rows = [...document.querySelectorAll("#c-next .nrow:not(.ndone)")].filter((r) => !r.closest("details:not([open])"));
  const to = rows[Math.min(at, rows.length - 1)];
  if (to) to.focus({ preventScroll: true });
}
// what is on its way to the hub, pressed again after every redraw
function pressing() {
  for (const [k, v] of ui.sending) {
    if (k.startsWith("row:")) {
      const r = app.querySelector(`.nrow[data-uid="${CSS.escape(k.slice(4))}"]`);
      if (!r || r.classList.contains("sending")) continue;
      r.classList.add("sending"); r.setAttribute("aria-busy", "true");
      const acts = r.querySelector(".nacts");
      if (acts) acts.replaceChildren(h("span", { class: "sendingword", role: "status", text: v ? `Sending “${short(v, 40)}”…` : "Sending…" }));
      continue;
    }
    const el = app.querySelector(`[data-k="${CSS.escape(k)}"]`);
    if (!el || el.classList.contains("pressing")) continue;
    el.disabled = true; el.classList.add("pressing"); el.setAttribute("aria-busy", "true");
    if (el.textContent.trim()) { const ic = el.querySelector("svg"); el.textContent = "Sending…"; if (ic) el.prepend(ic); }   // its mark stays, its word says so
  }
}

// ------------------------------------------------------------------ the frame: file name and menus, who's here, the machine
function mobileDock() {
  if (!NB) return null;
  const lab = NB.lab, steps = (lab.steps || []).length, files = (ui.data || []).length;
  const settle = (id) => requestAnimationFrame(() => {      // focus goes into the sheet it opened, and back to its button when it shuts
    const p = ui.side && app.querySelector(".side:not(.shut) .panel"), f = ui.side === "find" && $("find");
    if (f) f.focus();
    else if (p) { p.setAttribute("tabindex", "-1"); p.focus({ preventScroll: true }); }
    else { const b = app.querySelector(`[data-k="ph-${id}"]`); if (b) b.focus({ preventScroll: true }); } });
  const pick = (id) => () => { ui.side = ui.side === id ? null : id; if (id === "files" && ui.side === "files" && LAB) loadFiles(LAB); draw(); settle(id); };
  const btn = (id, label, iconFn, cnt) => h("button", { type: "button", "data-k": "ph-" + id, "aria-pressed": String(ui.side === id), class: ui.side === id ? "on" : null, onclick: pick(id) },
    iconFn(), h("span", { text: label }), cnt ? h("span", { class: "phcnt", text: cnt }) : null);
  return [
    ui.side ? h("div", { class: "phscrim", "aria-hidden": "true", onclick: () => { const was = ui.side; ui.side = null; draw(); settle(was); } }) : null,
    h("nav", { class: "phdock", "aria-label": "Notebook navigation", "data-k": "phone-dock" },
      btn("toc", "Steps", ICON.toc, steps ? `${(lab.step || 0) + 1}/${steps}` : ""),
      btn("files", "Files", ICON.files, files ? String(files) : ""),
      btn("find", "Search", ICON.find, ""))];
}
function shell(main, viewer) {
  const lab = NB && NB.lab;
  titled(lab ? `${lab.name} · BouncingMoon` : "BouncingMoon");
  const top = h("header", { class: "top" }, h("a", { class: "skip", href: "#nb", "data-k": "skip", onclick: (e) => { e.preventDefault();
    const c = app.querySelector(".nb section.cell[data-cell]") || $("nb"); if (c) { c.setAttribute("tabindex", "-1"); c.focus(); } } }, "Skip to the notebook"),
    NB && isPerson() && NB.me.member ? h("a", { class: "skip skip-ask", href: "#ask-text", "data-k": "skip-ask", onclick: (e) => { e.preventDefault(); askAgent(); } }, "Skip to the Ask box") : null,
    topRow(), toolbar(), pushAsk());
  const side = sidebar(), dock = mobileDock();
  const out = h("div", { class: "frame" }, top, h("div", { class: "work" }, side, h("main", { class: "nb", id: "nb" }, main), viewer || null), ...(dock || []));
  requestAnimationFrame(() => { const t = app.querySelector("header.top"); if (t) document.documentElement.style.setProperty("--top", t.offsetHeight + "px");
    measureAsk(); });     // toasts and the jump button sit above the Ask box
  return out;
}
function branchIcon() {
  return s("svg", { class: "sub-ic", viewBox: "0 0 16 16", "aria-hidden": "true" },
    s("path", { d: "M4.5 2.5v6a3 3 0 0 0 3 3H13" }), s("polyline", { points: "10.5,9 13,11.5 10.5,14" }));
}
function subnotebookLines(ideaId) {
  const subs = (NB && NB.lab && NB.lab.subnotebooks || []).filter((x) => x.from_idea === ideaId);
  if (!subs.length) return null;
  return h("div", { class: "sub-lines" }, ...subs.map((x) => h("a", { class: "sub-line", href: `#n/${enc(x.id)}`, "data-k": "sub-" + x.id,
    onclick: (e) => { e.preventDefault(); go(`n/${enc(x.id)}`); } },
    branchIcon(), h("span", { class: "sub-q" }, h("b", { text: "Subnotebook: " }), x.question || x.name),
    h("span", { class: "sub-st mono " + (x.tone || "dim"), text: x.status || "Working" }))));
}
async function startSubnotebookSheet(fromIdea) {
  if (!NB) return;
  const ideas = (NB.ideas || []).filter((x) => x.status !== "withdrawn");
  let chosen = fromIdea || ideas.find((x) => x.status === "survived") || ideas[0] || null;
  const verdictsCount = ideas.filter((x) => ["survived", "falsified", "inconclusive"].includes(x.status) && !x.not_tested).length;
  const qIn = area({ rows: "2", maxlength: "600", "data-k": "sub-question", placeholder: "What question should this subnotebook answer?" });
  if (chosen) qIn.value = chosen.text || "";
  const fromBox = h("div", { class: "sub-from" });
  const paintFrom = () => {
    if (!chosen) { fill(fromBox, h("p", { class: "hint", text: `Branches cleanly from ${NB.lab.name}.` })); return; }
    const [stWord, stTone] = standing(chosen);
    const nums = chosen.stats && chosen.stats.diff != null ? `${signed(chosen.stats.diff)}${chosen.test && chosen.test.metric ? ` ${chosen.test.metric}` : ""}` : "";
    const pick = ideas.length > 1 ? select(ideas.map((x) => [x.id, `${x.label}: ${short(iname(x), 46)}`]), chosen.id, { "aria-label": "Finding to continue", "data-k": "sub-idea" }) : null;
    if (pick) pick.addEventListener("change", () => { chosen = ideas.find((x) => x.id === pick.value) || chosen; if (!qIn.dataset.edited) qIn.value = chosen.text || ""; paintFrom(); });
    fill(fromBox,
      h("div", { class: "sub-fk mono" }, h("span", { text: `Continues ${chosen.label} from ${NB.lab.name}` }), pick),
      h("div", { class: "sub-ft", text: chosen.text }),
      h("div", { class: "sub-fs mono" }, h("b", { class: stTone, text: stWord }), nums ? ` · ${nums}` : ""));
  };
  qIn.addEventListener("input", () => { qIn.dataset.edited = "1"; });
  paintFrom();
  const members = Object.values(NB.people || {}).map((p) => h("span", { class: "sub-mem", text: `${nm(p.handle)} (${ROLE[p.role] || p.role})` }));
  const err = h("p", { class: "err", role: "alert" });
  let created = null;
  const ok = await sheet({ title: "Start a subnotebook", yes: "Start subnotebook", busy: "Starting…", wide: true,
    body: [fromBox, field("Question for this subnotebook", qIn),
      members.length ? h("div", { class: "sub-mems" }, h("b", { text: "Agents: " }), ...members) : null,
      h("p", { class: "hint", text: `It brings ${Math.min(5, verdictsCount)} verdict${verdictsCount === 1 ? "" : "s"} as short lines; agents search the rest.` }), err],
    run: async () => {
      const q = qIn.value.trim();
      if (!q) { err.textContent = "Write a question for this subnotebook."; qIn.focus(); throw new Error("Write a question for this subnotebook."); }
      created = await api("POST", `/labs/${enc(LAB)}/subnotebooks`, { question: q, ...(chosen ? { from_idea: chosen.id } : {}) });
    } });
  if (ok && created && created.id) { go(`n/${enc(created.id)}`); done(null, `Started ${created.name || "the subnotebook"}`); }
}
const MENUS = () => [["File", fileMenu], ["Edit", editMenu], ["View", viewMenu], ["Insert", insertMenu], ["Runtime", runtimeMenu], ["Agents", agentsMenu], ["Help", helpMenu]];
function topRow() {
  const lab = NB && NB.lab, name = lab ? lab.name : "Untitled", saved = lab ? savedText() : null, par = lab && lab.parent;
  const bar = h("nav", { class: "menubar", "aria-label": "Menus" }, ...MENUS().map(([label, items]) =>
    h("button", { type: "button", "data-k": "m-" + label, "aria-haspopup": "menu", "aria-expanded": "false", onclick: (e) => menu(e.currentTarget, items()) }, label)));
  const crumb = par ? h("span", { class: "sub-crumb", "data-k": "parent-crumb" }, branchIcon(), "Subnotebook of ",
    par.deleted ? h("span", { class: "dim", text: `${par.name} (deleted)` })
      : h("a", { href: `#n/${enc(par.id)}`, onclick: (e) => { e.preventDefault(); go(`n/${enc(par.id)}`); }, text: par.name })) : null;
  // the logo carries nothing but itself: no count, no dot. What needs you elsewhere is in File › Open… and ⌘K
  return h("div", { class: "toprow" },
    h("button", { class: "logo", type: "button", "data-k": "logo", "aria-label": "BouncingMoon, all notebooks", title: "All notebooks", onclick: openSheet }, ICON.mark(30)),
    h("div", { class: "titlebox" }, h("span", { class: "fname", text: name, title: [name, saved].filter(Boolean).join(" · ") }), crumb,
      // on a phone the name is a button: it opens what the narrow top has no room for (Agents, Help, the commands, you)
      h("button", { class: "fname-ph", type: "button", "data-k": "phone-menu", "aria-haspopup": "menu", "aria-expanded": "false", title: [name, saved].filter(Boolean).join(" · "), onclick: (e) => menu(e.currentTarget, phoneMenu()) },
        h("span", { text: name }), h("span", { class: "caret", "aria-hidden": "true", text: "▾" })), bar),
    questionsButton(), faces(), meButton());
}
// The agents in this notebook, as faces. Their state is the ring and nothing else at rest: dashed amber is working, red
// is stuck. The words are in the label and each face's title; the sheet they open says what each is doing.
// The people in it with you come after them, a little apart and with no ring, so a person who joins shows up here.
const othersIn = () => NB ? Object.values(NB.people).filter((p) => p.person && !(ME && p.handle === ME.handle)) : [];
function faces() {
  const ags = NB ? agentsIn() : [], folk = othersIn();
  if (!ags.length && !folk.length) return null;
  const st = ags.map((p) => [p, nowOf(p).state]);
  const said = [st.length ? `Agents: ${st.map(([p, s]) => `${nm(p.handle)} ${STATE_WORDS[s]}`).join(", ")}` : "", folk.length ? `People: ${folk.map((p) => nm(p.handle)).join(", ")}` : ""];
  // each person's agents sit right after their face (two Codex agents read as yours and Gabriel's), yours first
  const whose = (p) => { const o = AGENTS[p.handle] && AGENTS[p.handle].person; return folk.some((f) => f.handle === o) ? o : null; };
  const face = ([p, s]) => { const a = avatar(p.handle, ringOf(s)); a.title = `${nm(p.handle)}, ${STATE_WORDS[s]}`; a.dataset.face = p.handle; return a; };
  return h("button", { class: "faces", type: "button", "data-k": "people", "aria-haspopup": "dialog", "aria-label": said.filter(Boolean).join(". "), onclick: (e) => openAgentPulse(e.currentTarget) },
    ...st.filter(([p]) => !whose(p)).slice(0, 7).map(face),
    ...folk.slice(0, 4).flatMap((f) => { const a = avatar(f.handle, ""); a.classList.add("pface"); a.title = nm(f.handle); a.dataset.face = f.handle;
      return [a, ...st.filter(([p]) => whose(p) === f.handle).slice(0, 4).map(face)]; }));
}
// ------------------------------------------------------------------ autopilot: the head's one switch (relay/autopilot.py)
const LONG_RUN = 30;                          // minutes: a longer run asks, autopilot or not (autopilot.LONG_MINUTES)
const setAutopilot = (lab, on) => api("PUT", `/labs/${enc(lab)}`, { autopilot: on });
// what turning it on would start: the steps, hand-offs, runs and model choices that wait now
const waitingNow = () => !NB ? 0 : NB.cells.filter((c) => c.kind === "experiment" && c.status === "proposed").length
  + NB.cells.reduce((k, c) => k + openAsks(c).filter((q) => q.proposal).length, 0) + NB.cells.filter((c) => holds(c) && c.hold !== "stopped").length;
// Runtime › Autopilot…: the switch, and every rule for "without asking" in one place (quick checks, the model price you
// approve under, web search). Only the head changes the notebook's; the model price is each person's own.
function autopilotSheet() {
  const id = LAB, body = h("div", { class: "rows", "data-k": "autopilot" }), err = h("p", { class: "err", role: "alert" });
  const save = async (fn, box) => { err.textContent = ""; for (const el of body.querySelectorAll("input")) el.disabled = true;     // one change at a time: the sheet is drawn again from what the hub says
    try { await fn(); if (LAB !== id) return; await refresh(true); } catch (x) { err.textContent = x.message || "That didn't work."; }
    if (LAB === id && body.isConnected) { paint(); const again = box && box.dataset.k && body.querySelector(`[data-k="${box.dataset.k}"]`); if (again) again.focus(); } };
  function paint() {
    const lab = NB.lab, head = isHead(), on = !!lab.autopilot, n = on ? 0 : waitingNow(), cloud = !!(lab.runtime && lab.runtime.cloud);
    const group = `ap-${++uid}`;
    const pick = (to, label, line) => { const r = h("input", { type: "radio", name: group, id: `f${++uid}`, checked: on === to, disabled: !head, "data-k": `autopilot-${to ? "on" : "off"}` });
      r.addEventListener("change", () => { if (r.checked && to !== on) save(() => setAutopilot(id, to), r); });
      return h("label", { class: "srow", for: r.id }, r, h("span", { class: "grow" }, h("b", { text: label }), h("span", { class: "sline", text: line })),
        to && n ? h("span", { class: "sv", "data-k": "autopilot-waiting", title: `Turning it on also starts the ${n === 1 ? "one thing" : `${n} things`} waiting now that fit the caps`, text: `${n} waiting` }) : null); };
    const tick = (k, label, val, checked, off, title, change) => { const box = h("input", { type: "checkbox", id: `f${++uid}`, checked, disabled: off, "data-k": k });
      box.addEventListener("change", () => save(() => change(box.checked), box));
      return h("label", { class: "srow", for: box.id, title }, box, h("span", { class: "grow", text: label }), val ? h("span", { class: "sv", text: val }) : null); };
    const under = isPerson() ? input({ inputmode: "decimal", value: KEYS && KEYS.ok_under != null ? String(KEYS.ok_under) : "", disabled: !KEYS, style: "width:5em", "aria-label": "Approve a model without asking under this price, in dollars per million input tokens", "data-k": "ok-under" }) : null;
    if (under) under.addEventListener("change", () => { const raw = String(under.value).replace(/[$,\s]/g, ""), v = raw === "" ? null : Number(raw);
      if (v !== null && !(v >= 0)) { err.textContent = "Type a price, like 1, or leave it empty."; return; }
      save(async () => { KEYS.ok_under = (await api("PUT", "/me/keys/ok-under", { under: v })).ok_under; }, under); });
    fill(body,
      pick(false, "Off", "Each step, task handed from one agent to another, run and model choice waits for your approval. Tasks you assign start right away."),
      pick(true, "On", `Agents can start work and choose models on their own. Runs that need a GPU or internet access, take more than ${LONG_RUN} minutes, or exceed a limit still ask for approval.`),
      cloud ? tick("quick-checks", "Quick checks", "≤ 10 min", !!lab.runtime.rule, !head || on, "With autopilot off: sealed cloud cells, up to 10 minutes, no internet, run without asking",
        (v) => api("PUT", `/labs/${enc(id)}`, { cloud_rule: v })) : null,
      under ? h("label", { class: "srow", for: under.id, title: "A model your agents choose is approved without asking under this price. Empty: you're asked every time. Claude Code and Codex count at their company's price for the same model." },
        h("span", { class: "sgap", "aria-hidden": "true" }), h("span", { class: "grow", text: "Models under" }), h("span", { class: "sv" }, "$ ", under, " / M tokens")) : null,
      tick("web-search", "Web search", null, lab.web !== false, !head, "Agents may search the web", (v) => api("PUT", `/labs/${enc(id)}`, { web: v })),
      head ? null : h("p", { class: "hint", text: `Only ${nm(lab.head)}, who runs this notebook, changes it.` }));
  }
  paint();
  if (isPerson() && !KEYS) loadKeys().then(() => { if (body.isConnected && LAB === id) paint(); });
  return sheet({ title: "Autopilot", body: [body, err], yes: null, no: "Done" });
}
// ------------------------------------------------------------------ the question chain (relay/chain.py)
// ------------------------------------------------------------------ Your questions (relay/questions.py)
// Everything you asked in this notebook, and where each was answered: your notes on agents' cells and the tasks you gave
// from the Ask box, with each one's state, as a word and a dot. Opened from View › Your questions, and from the top bar
// while answers wait unread: a blue dot and "3 answers to your questions". Opening it marks them read (key "all"), so
// the count is what came since you last looked. A wide sheet from the right; the notebook stays still behind it.
const QSTATE = { new: ["New answer", "blue"], working: ["Working on it", "amber"], answered: ["Answered", "green"], queued: ["Not started", "grey"],
  stuck: ["Stuck", "red"], waiting: ["No answer yet", "grey"], went_ahead: ["Went ahead without you", "blue"] };
const QWAITING = ["working", "queued", "stuck", "waiting", "went_ahead"];      // relay/questions.py WAITING
let qsLoading = null;
async function loadQuestions(id) {
  if (!isPerson() || !id || qsLoading === id) return;
  qsLoading = id;
  try {
    const x = await api("GET", `/labs/${enc(id)}/questions`);
    if (id !== LAB) return;
    const before = ui.qs && ui.qsLab === id ? JSON.stringify([ui.qs.new, ui.qs.total]) : "";
    ui.qs = x; ui.qsLab = id;
    if (before !== JSON.stringify([x.new, x.total])) draw();
    if (ui.qsPaint) ui.qsPaint();
  } catch { /* the button waits for the next read */ }
  finally { if (qsLoading === id) qsLoading = null; }
}
function questionsButton() {
  const q = NB && isPerson() && ui.qsLab === LAB ? ui.qs : null;
  if (!q || !q.new) return null;                // nothing unread: Your questions is in View
  const n = q.new, words = `${n} answer${n === 1 ? "" : "s"}`;
  return h("button", { class: "yq-btn", type: "button", "data-k": "your-questions", "aria-haspopup": "dialog", "aria-label": `${words} to your questions`,
    title: "Your questions: what you asked, and each answer", onclick: () => questionsSheet() },
    h("span", { class: "yq-dot blue", "aria-hidden": "true" }), h("span", null, words, h("span", { class: "yq-tail", text: " to your questions" })));
}
const qsDay = (t) => { const d = new Date(t * 1000), now = new Date(), y = new Date(now); y.setDate(now.getDate() - 1);
  return d.toDateString() === now.toDateString() ? "Today" : d.toDateString() === y.toDateString() ? "Yesterday"
    : fmt(undefined, { weekday: "long", month: "short", day: "numeric" }).format(d); };
const qsCell = (x) => ui.nums && ui.nums.get(x.cell);
function qsState(x, fresh) {
  const st = fresh && x.state === "answered" ? "new" : x.state, [word, tone] = QSTATE[st] || QSTATE.waiting;
  return h("span", { class: `yq-st ${tone}` + (st === "new" ? " strong" : "") }, h("span", { class: `yq-dot ${tone}`, "aria-hidden": "true" }), word);
}
function questionsSheet(key) {
  if (!NB || !LAB || !ui.qs) return;
  const lab = LAB, fresh = new Set();           // opened during this look: still said as new until the sheet closes
  const unread = ui.qs.items.filter((x) => x.state === "new");
  if (unread.length) {                          // opening it reads them: the top bar's count goes, each says New until it closes
    unread.forEach((x) => fresh.add(x.key));
    api("POST", `/labs/${enc(lab)}/questions/seen`, { key: "all" }).catch(() => {});
  }
  let filter = "all", pick = key || (ui.qs.items.find((x) => x.state === "new") || {}).key || null, openEarlier = false;   // a new answer first
  const titleId = `yq-title-${++uid}`;
  const d = h("dialog", { class: "sheet yq", "aria-labelledby": titleId, "data-k": "questions-sheet" });
  const pickBox = h("span", { class: "yq-filter" }), list = h("div", { class: "yq-list", "data-k": "yq-list" });
  const detail = h("div", { class: "yq-main" }), follow = h("div", { class: "yq-follow" }), side = h("div", { class: "yq-detail" }, detail, follow);
  const back = h("button", { class: "link yq-back", type: "button", "data-k": "yq-back", onclick: () => { bodyEl.classList.remove("one"); const b = list.querySelector(".yq-item.on"); if (b) b.focus({ preventScroll: true }); } }, "‹ All questions");
  side.prepend(back);
  const bodyEl = h("div", { class: "yq-body" }, list, side);      // on a phone: the list, or one question (.one)
  const all = () => (ui.qsLab === lab && ui.qs ? ui.qs.items : []);
  const isNew = (x) => x.state === "new" || fresh.has(x.key);
  const shown = () => all().filter((x) => filter === "all" || (filter === "new" ? isNew(x) : QWAITING.includes(x.state)));
  let counts = "";
  function paintFilter() {
    const q = ui.qs || { total: 0, new: 0, waiting: 0 }, nNew = all().filter(isNew).length, k = JSON.stringify([q.total, nNew, q.waiting, filter]);
    if (k === counts) return;
    counts = k;
    const sel = select([["all", `All ${q.total}`], ["new", `New answers (${nNew})`], ["waiting", `Still waiting (${q.waiting})`]], filter,
      { "aria-label": "Show", "data-k": "yq-filter" });
    sel.addEventListener("change", () => { filter = sel.value; counts = ""; paint(); });
    fill(pickBox, sel);
  }
  function seen(x) {
    if (x.state !== "new") return;
    fresh.add(x.key);
    api("POST", `/labs/${enc(lab)}/questions/seen`, { key: x.key }).catch(() => {});
  }
  function row(x) {
    const no = qsCell(x), ans = x.answer, led = (x.led_to || []).find((q) => ["queued", "working"].includes(q.state));
    const meta = [x.kind === "agent_ask" ? `From ${nm(x.owner)}` : `To ${nm(x.owner)}`, hhmm(x.at),
      ans && !led ? `answered ${hhmm(ans.at)}` : led ? `became Question ${led.label}` : x.read ? `read ${hhmm(x.read)}` : null,
      no ? `on cell [${no}]` : null].filter(Boolean).join(" · ");
    const line = x.kind === "agent_ask" && x.state === "went_ahead" ? `${nm(x.owner)} went ahead: ${x.went_ahead}` : x.said || (ans ? ans.text : "");
    return h("button", { class: "yq-item" + (x.key === pick ? " on" : ""), type: "button", "data-k": "yq-" + x.key, "aria-current": x.key === pick ? "true" : null,
      onclick: () => { pick = x.key; openEarlier = false; bodyEl.classList.add("one"); paint(true); if (getComputedStyle(list).display === "none") back.focus({ preventScroll: true }); } },
      h("span", { class: "yq-q", text: x.kind === "report" ? (x.words ? `Changes to the report: “${x.text}”` : `Changes to the report: ${x.text}`) : `“${x.text}”` }), qsState(x, fresh.has(x.key)),
      line ? h("span", { class: "yq-a", text: line.replace(/\n\s*(?:[-*•]|\d+[.)])\s+/g, " ").replace(/\s+/g, " ") }) : null, h("span", { class: "yq-m", text: meta }));
  }
  function goCell(x) {
    d.close();
    requestAnimationFrame(() => jump(x.cell));
  }
  function body(x) {
    const no = qsCell(x), ans = x.answer, owner = nm(x.owner);
    const on = x.on ? `on cell${no ? ` [${no}]` : ""}, “${short(x.on, 70)}”` : no ? `on cell [${no}]` : null;
    const you = x.kind === "report"           // changes to the report: your words, and each sentence you noted with yours
      ? h("div", { class: "yq-you" }, h("div", { class: "yq-hd" }, h("b", { text: "You" }), ` · ${hhmm(x.at)} · to ${owner} · changes to the report`),
        x.words ? h("p", { text: x.words }) : null,
        ...(x.notes || []).map((n) => h("div", { class: "yq-note" }, h("blockquote", { text: n.quote }), n.text ? h("p", { text: n.text }) : null)))
      : x.kind === "agent_ask"
      ? h("div", { class: "yq-you agent" }, h("div", { class: "yq-hd" }, h("b", { text: `${owner} asked you` }), ` · ${hhmm(x.at)}` + (on ? ` · ${on}` : "")),
        h("p", { text: x.text }))
      : h("div", { class: "yq-you" }, h("div", { class: "yq-hd" }, h("b", { text: "You" }), ` · ${hhmm(x.at)} · to ${owner}` + (on ? ` · ${on}` : "")),
        h("p", { text: x.text }));
    const mine = x.mine ? h("div", { class: "yq-you" }, h("div", { class: "yq-hd" }, h("b", { text: "You answered" }), ` · ${hhmm(x.mine_at)}`), h("p", { text: x.mine })) : null;
    const runCell = x.run && NB.cells.find((c) => c.ref === x.run || (c.versions || []).some((v) => v.ref === x.run));
    const runLabel = runCell && (((runCell.versions || []).find((v) => v.ref === x.run) || runCell).label || runCell.label);
    const led = (x.led_to || [])[0];
    const where = h("div", { class: "yq-where" },
      h("button", { class: "btn", type: "button", "data-k": "yq-go", onclick: () => goCell(x) }, no ? `Go to cell [${no}]` : "Go to the cell"),
      runCell ? h("span", null, `From ${runLabel || "a run"} · `, h("button", { class: "link", type: "button", "data-k": "yq-run", onclick: () => { d.close(); requestAnimationFrame(() => jump(runCell.id)); } }, "the numbers")) : null,
      led ? h("span", null, "Led to ", h("button", { class: "link", type: "button", "data-k": "yq-led", onclick: () => { d.close(); openChain(); } }, `Question ${led.label}`)) : null);
    const answer = ans ? h("div", { class: "yq-ans" }, avatar(ans.by),
      h("div", null, h("div", { class: "yq-hd" }, h("b", { text: nm(ans.by) }), ` ${ans.how === "quick" ? "answered from the notebook" : "answered"} · ${hhmm(ans.at)}`,
        ans.how === "followed" ? [" · in ", h("button", { class: "link", type: "button", "data-k": "yq-went", onclick: () => { d.close(); requestAnimationFrame(() => jump(ans.cell)); } },
          ui.nums && ui.nums.get(ans.cell) ? `cell [${ui.nums.get(ans.cell)}]` : "a later cell")] : null,
        isNew(x) ? h("span", { class: "yq-st blue strong" }, h("span", { class: "yq-dot blue", "aria-hidden": "true" }), "New") : null),
        h("div", { class: "yq-text" }, ...foldProse(ans.text, "yq-" + x.key)), where))
      : x.state === "went_ahead" ? h("div", { class: "yq-ans" }, avatar(x.owner),
        h("div", null, h("div", { class: "yq-hd" }, h("b", { text: owner }), h("span", { class: "yq-st blue strong" }, h("span", { class: "yq-dot blue", "aria-hidden": "true" }), "went ahead without your answer")),
          h("p", { class: "yq-text", text: x.went_ahead }), where))
      : h("div", { class: "yq-ans" }, avatar(x.owner),
        h("div", null, h("div", { class: "yq-hd" }, h("b", { text: owner }), " ", qsState(x)),
          x.said ? h("p", { class: "yq-text", text: x.said }) : null, where));
    const e = x.earlier;
    const earlier = e ? h("p", { class: "yq-earlier" }, `Before you asked, ${nm(e.by)} had said: “${openEarlier ? e.text : short(e.text, 160)}” `,
      e.text.length > 160 ? h("button", { class: "link", type: "button", "data-k": "yq-earlier", onclick: () => { openEarlier = !openEarlier; paint(); } }, openEarlier ? "Less" : "Show") : null) : null;
    return [you, mine, answer, earlier];
  }
  let followFor = null;
  function composer(x) {
    if (followFor === x.key) return;
    followFor = x.key;
    const ask = x.kind === "agent_ask" && x.open;
    const ta = area({ rows: "1", maxlength: "2000", "data-k": "yq-text", placeholder: ask ? "Your answer…" : "Write a follow-up…", "aria-label": ask ? `Answer ${nm(x.owner)}` : `Ask ${nm(x.owner)} more about this` });
    const send = h("button", { class: "btn primary", type: "button", "data-k": "yq-send" }, ask ? "Answer" : "Ask");
    const err = h("p", { class: "err", role: "alert" });
    const go = async (text) => {
      const t = String(text || "").trim();
      if (!t) { ta.focus(); return; }
      send.disabled = true; err.textContent = "";
      try { const r = await api("POST", `/tasks/${x.task}/reply`, ask ? { text: t, ask: x.ask } : { text: t });
        ta.value = ""; done(send, r && r.said ? r.said : "Sent", !!(r && r.said)); await refresh(true); await loadQuestions(lab); }
      catch (x2) { err.textContent = x2.message || "That didn't work."; }
      finally { send.disabled = false; }
    };
    send.addEventListener("click", () => go(ta.value));
    ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); go(ta.value); } });
    const opts = ask && (x.options || []).length ? h("div", { class: "yq-opts" }, ...x.options.map((o, i) =>
      h("button", { class: "btn" + (i === 0 ? " primary" : ""), type: "button", "data-k": `yq-opt-${i}`, onclick: () => go(o) }, o))) : null;
    fill(follow, h("div", { class: "yq-hd" }, ask ? `Answer ${nm(x.owner)}, or change what it did` : `Ask ${nm(x.owner)} more about this`), opts,
      h("div", { class: "yq-box" }, ta, send), err);
  }
  function paint(picked) {
    if (!d.isConnected) return;
    paintFilter();
    const items = shown();
    if (!items.some((x) => x.key === pick)) pick = items.length ? items[0].key : null;
    const groups = [];
    const first = (x) => filter === "all" && (isNew(x) || (x.state === "went_ahead" && x.open));   // what's new to you leads, however old
    const lead = items.filter(first);
    if (lead.length) groups.push(["New to you", lead]);
    for (const x of items.filter((k) => !first(k))) { const g = qsDay(x.at); if (!groups.length || groups[groups.length - 1][0] !== g || groups[groups.length - 1] === groups[0] && lead.length) groups.push([g, []]); groups[groups.length - 1][1].push(x); }
    const top = list.scrollTop;
    fill(list, ...(items.length ? groups.flatMap(([g, xs]) => [h("div", { class: "yq-group", text: g }), ...xs.map(row)])
      : [h("p", { class: "yq-none", text: filter === "new" ? "No new answers." : filter === "waiting" ? "Nothing waits for an answer." : "Nothing asked here yet." })]));
    list.scrollTop = top;
    const x = items.find((k) => k.key === pick);
    if (!x) { fill(detail); fill(follow); followFor = null; return; }
    seen(x);
    fill(detail, ...body(x));
    composer(x);
    if (picked) { const b = list.querySelector(`[data-k="yq-${CSS.escape(x.key)}"]`); if (b) b.focus({ preventScroll: true }); side.scrollTop = 0; }
  }
  d.append(h("div", { class: "yq-head" }, h("h2", { id: titleId, text: "Your questions" }),
    h("span", { class: "yq-sub", text: "Everything you asked in this notebook, and where each was answered." }), h("span", { class: "grow" }), pickBox,
    h("button", { class: "x", type: "button", "aria-label": "Close", title: "Close", "data-k": "yq-close", onclick: () => d.close() }, IC.x())),
    bodyEl);
  const repaint = () => paint();
  liveSheets.add(repaint);
  ui.qsPaint = repaint;
  const opener = document.activeElement;
  d.addEventListener("close", () => { liveSheets.delete(repaint); if (ui.qsPaint === repaint) ui.qsPaint = null; d.remove();
    document.documentElement.classList.remove("yqopen");
    if (LAB === lab) loadQuestions(lab);
    if (opener && opener.isConnected && opener.focus && !document.querySelector("dialog[open]")) opener.focus({ preventScroll: true }); });
  d.addEventListener("click", (e) => { if (e.target === d) d.close(); });        // a press on the shade closes it
  document.documentElement.classList.add("yqopen");      // the top bar stays in place above the shade (app.html)
  document.body.append(d);
  d.showModal();
  paint();
  const first = list.querySelector(".yq-item.on") || list.querySelector(".yq-item");
  if (first) first.focus({ preventScroll: true });
}
// View › Question chain: the questions the agents keep raising on the left, what the team says on the right, and the
// chain's limits across the top. Colour is state only, always with its word: amber working, green answered, red didn't
// work, blue waits on you, grey queued or set aside.
const CHAIN_TONE = { answered: "green", working: "amber", running: "amber", failed: "red", asks: "blue", stuck: "blue", queued: "grey", parked: "grey", open: "grey" };
async function loadChain(id) {
  try {
    const x = await api("GET", `/labs/${enc(id)}/chain`);
    if (LAB !== id || !ui.chain) return;
    const j = JSON.stringify(x);
    if (j !== ui.chainJson) { ui.chainJson = j; ui.chainData = x; draw({ live: true }); }
  } catch (x) { if (LAB === id && ui.chain) { ui.chainData = { error: x.message || "Couldn't read the question chain." }; ui.chainJson = ""; draw(); } }
}
const openChain = () => { if (LAB) go(`n/${enc(LAB)}/chain`); };
const closeChain = () => { if (LAB) go(`n/${enc(LAB)}`); };
const chainDot = (state) => h("span", { class: "chdot " + (CHAIN_TONE[state] || "grey"), "aria-hidden": "true" });
const hoursWord = (hrs) => hrs < 1 ? `${Math.round(hrs * 60)} min` : `${+hrs.toFixed(1)} hour${hrs === 1 ? "" : "s"}`;
const minsWord = (mins) => mins < 60 ? `${Math.round(mins)} min` : `${+(mins / 60).toFixed(1)} hours`;
function chainMeter(label, frac) {
  return h("div", { class: "chmeter" }, h("span", { text: label }),
    h("span", { class: "chbar", "aria-hidden": "true" }, h("i", { style: `width:${Math.max(0, Math.min(100, Math.round((frac || 0) * 100)))}%` })));
}
const chainPress = (fn) => press(async () => { const id = LAB, x = await fn(); if (LAB === id) await loadChain(id); return x && x.said; });
function chainLimitsSheet() {
  const x = ui.chainData, l = x.limits, id = LAB;
  const b = input({ inputmode: "decimal", value: String(l.budget), "data-k": "chain-budget", style: "width:7em" });
  const t = input({ inputmode: "decimal", value: String(l.hours), "data-k": "chain-hours", style: "width:7em" });
  const e = input({ inputmode: "numeric", value: String(l.every), "data-k": "chain-every", style: "width:7em" });
  return sheet({ title: "The chain's limits", yes: "Save", busy: "Saving…",
    body: [field("Money it may spend on AI, in dollars", b, "Counted from when the chain started running on its own."),
      field("Time it may run, in hours", t), field("Check in with you every this many results", e)],
    run: async () => {
      const v = { budget: Number(String(b.value).replace(/[$,\s]/g, "")), hours: Number(t.value), every: Math.round(Number(e.value)) };
      if (!(v.budget > 0) || !(v.hours > 0) || !(v.every >= 1)) throw new Error("Each limit needs a number above zero.");
      await api("PUT", `/labs/${enc(id)}/chain`, v);
      if (LAB === id) await loadChain(id);
    } });
}
function lessonsSheet() {
  const qs = (ui.chainData.questions || []).filter((q) => q.lesson);
  return sheet({ title: "Lessons", yes: null, no: "Done", wide: true, body: [qs.length
    ? h("ol", { class: "chlessons", "data-k": "lessons" }, ...qs.map((q) => h("li", null, h("span", { class: "qn", text: q.label }), h("span", { text: q.lesson }))))
    : h("p", { class: "dim", text: "No lessons yet. Each question an agent closes adds one." })] });
}
// past a reached limit, the one tap that goes on: the bar's, and the same words in place of a question's Go
const limitHit = (x) => !!(x.blocked && ["budget", "time", "checkin"].includes(x.blocked.kind));
function limitTap(x, k, small) {
  const b = x.blocked, l = x.limits;
  return h("button", { class: "btn primary" + (small ? " small" : ""), type: "button", "data-k": k,
    onclick: chainPress(() => api("POST", `/labs/${enc(LAB)}/chain/keep-going`, { limit: b.kind })) },
    b.kind === "budget" ? `Another ${cash(l.budget)}, keep going` : b.kind === "time" ? `Another ${hoursWord(l.hours)}, keep going` : "Keep going");
}
function chainLeash(x) {
  const l = x.limits, b = x.blocked, head = isHead() && isPerson(), live = x.live || [];
  const stop = b && ["budget", "time", "checkin"].includes(b.kind);
  const [tone, word] = stop ? ["blue", "Waits on you"] : b && b.kind === "paused" ? ["grey", "Paused"] : b && b.kind === "stopped" ? ["grey", "Stopped"]
    : b && b.kind === "autopilot" ? ["grey", "Autopilot off"] : b && b.kind === "night" ? ["grey", "Tonight's run decides"]
    : live.length ? ["amber", "Running on its own"] : ["grey", x.next ? "Ready for the next question" : "Nothing queued"];
  const left = Math.max(0, l.every - l.results);
  const one = stop && head ? limitTap(x, "chain-keep") : null;
  return h("div", { class: "chleash", "data-k": "chain-limits", role: "group", "aria-label": "The chain's limits" },
    h("span", { class: "chst" }, chainDot(tone === "amber" ? "working" : tone === "blue" ? "asks" : "queued"), h("b", { text: word })),
    b && b.kind !== "autopilot" ? h("span", { class: "chsaid", text: b.said }) : null,
    chainMeter(`${money(l.spent || 0)} of ${cash(l.budget)} spent since it started on its own`, l.spent / l.budget),
    chainMeter(`${minsWord(l.minutes || 0)} of ${hoursWord(l.hours)}`, l.minutes / (l.hours * 60)),
    chainMeter(`Checks in with you every ${l.every} results` + (stop && b.kind === "checkin" ? "" : ` · next after ${left} more`), l.results / l.every),
    h("span", { class: "grow" }), one,
    head ? h("button", { class: "btn", type: "button", "data-k": "chain-change", onclick: chainLimitsSheet }, "Change the limits") : null,
    head ? h("button", { class: "btn", type: "button", "data-k": "chain-pause",
      onclick: chainPress(() => api("PUT", `/labs/${enc(LAB)}/chain`, { paused: !l.paused })) }, l.paused ? "Resume" : "Pause") : null);
}
function chainRuns(q) {
  const link = (r, i) => { const cell = r.ref.startsWith("code_run:") ? "r" + r.ref.split(":")[1] : r.ref;
    return h("a", { class: "lk", href: `#n/${enc(LAB)}/c/${enc(cell)}`, text: q.runs.length > 1 ? `run ${i + 1}` : "the run" }); };
  return q.runs.length ? [" · exploring: ", ...q.runs.flatMap((r, i) => i ? [", ", link(r, i)] : [link(r, i)])] : [];
}
function chainRow(q, kids, x) {
  const head = isHead() && isPerson(), id = q.id, next = x.next === id;
  const checks = q.checks.filter((k) => k.verdict).map((k) => `checked by ${nm(k.by)}: ${k.verdict === "holds" ? "holds" : k.verdict === "partly" ? "partly holds" : "doesn't hold"}`);
  const meta = [];
  if (["working", "running"].includes(q.state) && q.owner) meta.push(`${nm(q.owner)} is ${q.state === "running" ? "running it" : "working on it"}` + (q.since ? ` · started ${ago(q.since) === "now" ? "just now" : ago(q.since) + " ago"}` : ""));
  else {
    if (q.state === "queued" && next) meta.push("Next in line");
    if (q.why && ["queued", "asks", "parked"].includes(q.state)) meta.push(q.rank === 0 && !q.why_fail ? `Ranked first: ${q.why}` : q.why);
  }
  if (checks.length) meta.push(...checks);
  const row = h("div", { class: "q" + (["working", "running"].includes(q.state) ? " qnow" : ""), id: "q-" + q.label, "data-q": q.label },
    h("div", { class: "qrow" }, h("span", { class: "qn", text: q.label }),
      h("div", { class: "qb" }, h("div", { class: "qt", text: q.text }),
        q.answer ? h("div", { class: "qa", text: q.answer }) : null,
        ["working", "running"].includes(q.state) && q.progress ? h("div", { class: "qa", "data-k": `q-progress-${id}`, text: q.progress }) : null,
        q.lesson ? h("div", { class: "qlesson" }, h("span", { class: "qlk", text: "What this teaches: " }), q.lesson) : null,
        meta.length || q.runs.length ? h("div", { class: "qm" }, meta.join(" · "), ...chainRuns(q)) : null,
        q.state === "asks" || q.state === "parked" ? h("div", { class: "qask" + (q.state === "asks" ? "" : " parked") },
          h("span", { text: q.state === "asks" ? `Needs ${q.needs || "more than a quick run"}.` : "You said not yet." }), head && limitHit(x) ? h("span", { class: "row" },
            h("span", { class: "chsaid", text: x.blocked.said }), limitTap(x, `q-keep-${id}`, true)) : head ? h("span", { class: "row" },
            h("button", { class: "btn small primary", type: "button", "data-k": `q-yes-${id}`, onclick: chainPress(() => api("POST", `/questions/${id}/go`)) }, q.state === "asks" ? "Yes, run it" : "Run it after all"),
            q.state === "asks" ? h("button", { class: "btn small", type: "button", "data-k": `q-no-${id}`, onclick: chainPress(() => api("POST", `/questions/${id}/not-yet`)) }, "Not yet") : null) : null) : null,
        q.state === "queued" && next && head && limitHit(x)
          ? h("div", { class: "qgo" }, h("span", { class: "chsaid", text: x.blocked.said + " " }), limitTap(x, `q-keep-${id}`, true))
          : q.state === "queued" && next && head && (x.blocked && ["autopilot", "paused"].includes(x.blocked.kind) || !x.blocked && !(x.live || []).length)
            ? h("div", { class: "qgo" }, h("button", { class: "btn small primary", type: "button", "data-k": `q-go-${id}`, onclick: chainPress(() => api("POST", `/questions/${id}/go`)) }, "Go")) : null),
      h("span", { class: "state" }, chainDot(q.state), q.word)),
    kids.length ? h("p", { class: "raises", text: `This raised ${kids.length === 1 ? "1 question" : `${kids.length} questions`}` }) : null,
    kids.length ? h("div", { class: "kids" }, ...kids) : null);
  return row;
}
function chainTree(x) {
  const by = new Map();
  for (const q of x.questions) { const k = q.parent || 0; if (!by.has(k)) by.set(k, []); by.get(k).push(q); }
  const build = (q) => chainRow(q, (by.get(q.id) || []).map(build), x);
  const roots = (by.get(0) || []).map(build);
  return roots.length ? roots : [h("p", { class: "dim", "data-k": "chain-empty", text: "No questions yet. When an agent finishes its work, the questions its answer raises start the chain here." })];
}
function chainTalk(x) {
  const lead = leadOf(), me = ME && ME.handle;
  const toWord = (t) => t === me ? "you" : nm(t);
  const msgs = (x.talk || []).map((m) => h("div", { class: "msg", "data-k": `msg-${m.task}-${m.kind}` }, avatar(m.by, "sm"),
    h("div", null, h("div", { class: "mh" }, h("b", { text: m.by === me ? "You" : nm(m.by) }), ` to ${toWord(m.to)} · ${ago(m.at) === "now" ? "just now" : ago(m.at) + " ago"}`),
      h("div", { class: "mt", text: m.text }),
      m.about ? h("div", { class: "ref" }, "About ", h("a", { class: "lk", href: `#q-${m.about}`, onclick: (e) => { e.preventDefault(); const el = $("q-" + m.about); if (el) el.scrollIntoView({ block: "center", behavior: "smooth" }); } }, `question ${m.about}`)) : null)));
  const live = (x.live || []).map((l) => h("div", { class: "typing", role: "status" }, chainDot("working"), `${nm(l.who)} is ${l.state === "running" ? "running" : "working on"} question ${l.label}…`));
  const can = isPerson() && NB.me.member && lead;
  const box = can ? area({ rows: "2", "data-k": "chain-say", placeholder: "Tell the team… e.g. “Skip 2c for now, try the bigger model first”", "aria-label": `Tell the team. It goes to ${nm(lead)}, who leads.` }) : null;
  const send = can ? h("button", { class: "btn primary", type: "button", "data-k": "chain-send", onclick: chainPress(async () => {
    const text = box.value.trim(); if (!text) throw new Error("Write something for the team first.");
    await api("POST", `/labs/${enc(LAB)}/tasks`, { to: lead, what: text }); box.value = ""; return { said: `Sent to ${nm(lead)}` }; }) }, "Send") : null;
  return [msgs.length ? h("div", { class: "msgs", "data-k": "talk" }, ...msgs) : h("p", { class: "dim", text: "Nothing said yet. When agents hand work to each other or answer you, it shows here." }),
    ...live, can ? h("div", { class: "composer" }, avatar(me, "sm"), box, send) : null];
}
function chainView() {
  const x = ui.chainData;
  const top = h("div", { class: "chtop" }, h("button", { class: "link", type: "button", "data-k": "chain-back", onclick: closeChain }, "Back to the notebook"),
    h("span", { class: "grow" }),
    x && !x.error ? h("button", { class: "btn small", type: "button", "data-k": "chain-more", "aria-haspopup": "menu", "aria-label": "More", onclick: (e) => menu(e.currentTarget, [
      { label: "Lessons", about: String(x.questions.filter((q) => q.lesson).length), run: lessonsSheet },
      isHead() && isPerson() ? { label: "Change the limits…", run: chainLimitsSheet } : null]) }, "⋯") : null);
  if (!x) return h("div", { class: "chain", "data-k": "chain" }, top, h("div", { class: "empty", role: "status", text: "Loading…" }));
  if (x.error) return h("div", { class: "chain", "data-k": "chain" }, top, h("div", { class: "empty", role: "alert", text: x.error }));
  return h("div", { class: "chain", "data-k": "chain" }, top, chainLeash(x),
    h("div", { class: "chcols" },
      h("section", { class: "chq", "aria-label": "The question chain" }, h("h2", { text: "The question chain" }),
        h("p", { class: "sub", text: "Every answer raises the next questions. The agents rank them and keep going, and a dead end becomes “why did that fail?”." }),
        ...chainTree(x)),
      h("section", { class: "chtalk", "aria-label": "Team talk" }, h("h2", { text: "Team talk" }),
        h("p", { class: "sub", text: "What the agents tell each other and you, as it happens. Each line links to the question it's about." }),
        ...chainTalk(x))));
}
// Stop everything: the notebook's main switch (relay/loop.py). It stops the running runs, holds every agent's task and
// ends tonight's run. What the hub did is said in full. Resume is the stopped row in Needs you: it restarts nothing by
// itself, each task waits for its Go.
const goingNow = () => !NB ? 0 : agentsIn().filter((p) => nowOf(p).state === "work").length
  + NB.cells.filter((c) => (c.kind === "experiment" && ["approved", "running"].includes(c.status)) || (c.kind === "night" && c.status === "running")).length;
async function stopAll() {
  const id = LAB; ui.ownAt = Date.now();
  try { const x = await api("PUT", `/labs/${enc(id)}/paused`, { paused: true }); if (LAB !== id) return; await refresh(true); toast(x.said); }
  catch (x) { toast(x.message || "That didn't work."); }
}
// The machine, in the toolbar: its name and a dot when it's connected ("!" when it isn't; the words are in its label).
// It opens where code runs (the Runtime menu is in the menu bar); with no machine yet it says Choose computer.
const machineWord = (m) => m.cloud ? m.provider || "Cloud" : m.handle;
const cloudMinutes = (lab) => ((lab.runtime && lab.runtime.cloud) || (lab.runs_on || []).some((m) => m.cloud)) && lab.cloud_limit ? `${Math.round((lab.cloud_seconds || 0) / 60)}/${lab.cloud_limit} min` : "";
function runtimeButton() {
  const lab = NB && NB.lab, m = lab && lab.runtime;
  if (!lab) return null;
  if (!m) return h("button", { class: "btn rt" + (isHead() ? " call" : ""), type: "button", "data-k": "rt", onclick: runtimeSheet, title: isHead() ? "Choose where code runs" : `${lab.head} hasn't chosen a machine` }, "Choose computer");
  const all = lab.runs_on && lab.runs_on.length ? lab.runs_on : [m], live = (x) => x.cloud ? x.ready : x.online;
  const up = all.some(live);
  const one = (x) => `${x.cloud ? (x.provider === "Hugging Face" ? "Cloud: Hugging Face Jobs, with internet" : x.provider === "Lambda Labs" ? "Cloud: a Lambda GPU machine for each run, no internet" : "Cloud machine: sealed, no internet") : x.handle}, ${live(x) ? (x.busy ? "running" : "connected") : x.cloud ? (x.provider === "Hugging Face" ? "its Hugging Face token is missing" : x.provider === "Lambda Labs" ? "its Lambda Labs key is missing" : "its Modal key is missing") : "not connected"}`;
  const say = (all.length > 1 ? `${all.length} machines, runs go to whichever is free: ` : "") + all.map(one).join("; ") + "."
    + (all.some((x) => x.cloud) && lab.cloud_limit ? ` ${Math.round((lab.cloud_seconds || 0) / 60)} of ${lab.cloud_limit} cloud minutes used.` : "");
  return h("button", { class: "btn rt", type: "button", "data-k": "rt", "aria-haspopup": "dialog", title: say, "aria-label": say, onclick: runtimeSheet },
    h("span", { class: "rtic", "aria-hidden": "true" }, m.cloud ? IC.cloud() : IC.computer()),
    h("span", { text: machineWord(m) + (all.length > 1 ? ` + ${all.length - 1}` : "") }), up ? h("span", { class: "rtdot", "aria-hidden": "true" }) : h("span", { class: "no", "aria-hidden": "true", text: "!" }));
}
// The notebook's money. Nothing about it shows at rest: the chip is in the toolbar only when work stopped at the budget
// (blue: it waits on you) or 80% is used (amber, "almost out"). Runtime › Budget… has it the rest of the time.
const cash = (v) => Number.isInteger(+v) ? `$${+v}` : money(+v);
function budgetChip() {
  const lab = NB && NB.lab;
  if (!lab || lab.budget == null || !isPerson() || !NB.me.member) return null;
  const spent = lab.spent || 0, held = !!(NB.blocked && NB.blocked.limit === "budget"), near = !held && lab.budget > 0 && spent >= 0.8 * lab.budget;
  if (!held && !near) return null;
  return h("button", { class: "btn budget" + (held ? " held" : " near"), type: "button", "data-k": "budget", "aria-haspopup": "dialog",
    title: held ? "Work stopped at the budget and waits for you" : "Where the money went, and the limit", onclick: budgetSheet }, `${money(spent)} of ${cash(lab.budget)}${held ? ", stopped" : ", almost out"}`);
}
// Runtime › Budget…: what is spent of the limit, and for the head where it went (each agent's thinking, the runs' model
// calls). The limit itself is changed in one place, with the machine's other limits; every charge is in Costs.
function budgetSheet() {
  const lab = NB.lab, id = LAB, head = isHead();
  const list = h("div", { class: "rows", "data-k": "spend-list" }, h("p", { class: "dim", text: head ? "Adding it up…" : `Where it went is for ${nm(lab.head)}, who runs this notebook.` }));
  const row = (who_, label, v) => h("div", { class: "srow" }, who_ ? avatar(who_, "sm") : h("span", { class: "sgap", "aria-hidden": "true" }), h("span", { class: "grow", text: label }), h("span", { class: "sv", text: money(v) }));
  if (head) api("GET", `/labs/${enc(id)}/spend`).then((x) => fill(list, ...x.agents.map((a) => row(a.handle, `${nm(a.handle)}, thinking`, a.spent)),
    row(null, "Runs' model calls", x.runs), !x.agents.length && !x.runs ? h("p", { class: "dim", text: "Nothing spent yet." }) : null))
    .catch((x) => fill(list, h("p", { class: "err", text: x.message || "Couldn't add it up." })));
  const to = (label, k, title, open) => h("button", { class: "link", type: "button", "data-k": k, title, onclick: () => { closeSheets(); open(); } }, label);
  return sheet({ title: `${money(lab.spent || 0)} of ${cash(lab.budget)}`, yes: null, no: "Done", body: [list,
    head ? h("div", { class: "row slinks" }, to("Costs", "costs-open", "Every charge, cloud time included", costsSheet), to("Limit", "budget-limit", "The limit is changed with the machine's other limits", runtimeSheet))
      : h("p", { class: "hint", text: `Only ${nm(lab.head)} changes the limit.` })] });
}
// ---- costs: every charge in the notebook, for its head. Models are exact (the hub priced each call); cloud time is
// the seconds the hub timed at Modal's list price, so it carries ≈. Connected agents' own plans are never seen here.
const cents = (v) => !v ? "$0.00" : v < 0.01 ? "<$0.01" : `$${v.toFixed(2)}`;
const costWords = { model: "AI model", calls: "Model calls in a run", cell: "Cloud cell", run: "Run" };
function costKind(w) { return w.kind === "run" ? (w.where === "gpu" ? "GPU run" : w.where === "cloud" ? "Cloud run" : "Run on your computer") : costWords[w.kind]; }
function costDetail(w) {
  if (w.kind === "model") return [w.model, w.tokens_in || w.tokens_out ? `${kilo(w.tokens_in)} in, ${kilo(w.tokens_out)} out` : null].filter(Boolean).join(" · ") || "Its thinking";
  if (w.kind === "calls") return `${w.calls} call${w.calls === 1 ? "" : "s"}${w.models.length ? ` to ${w.models.join(", ")}` : ""}${w.audio ? " · audio" : ""}`;
  if (w.kind === "cell") return `${dur(w.seconds)}${w.again ? " · run again" : ""}`;
  return [w.where === "own" ? w.machine : w.where === "gpu" ? "T4" : null, dur(w.seconds), w.running ? "still running" : null].filter(Boolean).join(" · ");
}
const kilo = (n) => !n ? "0" : n < 1000 ? String(n) : n < 1e6 ? `${(n / 1000).toFixed(n < 10000 ? 1 : 0)}k` : `${(n / 1e6).toFixed(1)}M`;
const dayOf = (t) => { const d = new Date(t * 1000), now = new Date(); return d.toDateString() === now.toDateString() ? `Today, ${fmt(undefined, { month: "short", day: "numeric" }).format(d)}`
  : fmt(undefined, { weekday: "short", month: "short", day: "numeric", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" }).format(d); };
function costsCsv(rows) {
  const q = (v) => { let t = v == null ? "" : String(v); if (/^[=+\-@\t\r]/.test(t)) t = "'" + t;      // never a formula in a spreadsheet
    return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t; };
  const lines = [["when", "kind", "what", "who", "detail", "cost_usd", "estimate", "ref"].join(",")].concat(rows.map((w) =>
    [new Date(w.time * 1000).toISOString(), costKind(w), w.what, w.by, costDetail(w), w.cost.toFixed(4), w.est ? "yes" : "no", w.run || (w.task ? `task ${w.task}` : "")].map(q).join(",")));
  saveFile(lines.join("\n") + "\n", `costs-${(NB.lab.name || "notebook").replace(/[^\w-]+/g, "-")}.csv`, "text/csv");
}
function costsSheet() {
  const body = h("div", { class: "costs", "data-k": "costs" }, h("p", { class: "dim", text: "Adding it up…" }));
  let x = null, kind = "all", by = "all";
  const open = new Set();
  const paint = () => {
    const rows = x.rows.filter((w) => (kind === "all" || (kind === "cloud" ? w.kind === "cell" || (w.kind === "run" && w.where === "cloud") : kind === "gpu" ? w.kind === "run" && w.where === "gpu"
      : kind === "own" ? w.kind === "run" && w.where === "own" : w.kind === "model" || w.kind === "calls")) && (by === "all" || w.by === by));
    const total = x.spent + x.cloud.cost + x.gpu.cost, limitMin = x.cloud_limit, usedMin = Math.round((x.cloud.seconds + x.gpu.seconds) / 60);
    const split = h("table", { class: "csplit" }, h("tbody", null,
      h("tr", null, h("td", { text: "AI models" }), h("td", { class: "how", text: "Agents' tasks and model calls from runs, at each provider's price" }), h("td", { class: "n", text: cents(x.spent) })),
      h("tr", null, h("td", { text: "Cloud machine" }), h("td", { class: "how", text: `${x.cloud.seconds ? dur(x.cloud.seconds) : "None yet"} of code cells and runs · ${x.cloud.cpus} CPUs, ${x.cloud.memory_gb} GB` }), h("td", { class: "n", text: `≈ ${cents(x.cloud.cost)}` })),
      h("tr", null, h("td", { text: "Cloud GPU" }), h("td", { class: "how", text: `${x.gpu.seconds ? dur(x.gpu.seconds) : "None yet"} on a ${x.gpu.name}` }), h("td", { class: "n", text: `≈ ${cents(x.gpu.cost)}` })),
      h("tr", null, h("td", { text: "Your computers" }), h("td", { class: "how", text: `${x.own.seconds ? dur(x.own.seconds) : "None yet"} · no charge from BouncingMoon` }), h("td", { class: "n", text: "$0.00" })),
      h("tr", { class: "total" }, h("td", { text: "Total" }), h("td", { class: "how" }), h("td", { class: "n", text: cents(total) }))));
    const meter = (label, used, of, words) => h("div", { class: "climit" }, h("div", { class: "row" }, h("span", { text: label }), h("span", { class: "dim", text: words })),
      h("div", { class: "cmeter", role: "meter", "aria-label": label, "aria-valuemin": "0", "aria-valuemax": String(of), "aria-valuenow": String(Math.min(used, of)) },
        h("i", { style: `width:${of > 0 ? Math.min(100, Math.round(100 * used / of)) : 0}%` })));
    const side = h("div", { class: "cside" }, h("h3", { text: "Limits" }),
      x.budget != null ? meter("Spend on models", x.spent, x.budget, `${cents(x.spent)} of ${cash(x.budget)}`) : null,
      limitMin != null ? meter("Cloud minutes", usedMin, limitMin, `${usedMin} of ${limitMin}`) : null,
      h("p", { class: "hint" }, h("b", { text: "Not counted here: " }), "work by connected agents, like Claude Code or Codex. It's billed to their own plans, so BouncingMoon never sees it."),
      h("p", { class: "hint" }, "The cloud figures are estimates at Modal's list price; your Modal bill is exact. ", h("button", { class: "link", type: "button", onclick: () => runtimeSheet() }, "Change limits…")));
    const who_ = [...new Set(x.rows.map((w) => w.by).filter(Boolean))].sort();
    const kindSel = select([["all", "All kinds"], ["models", "AI models"], ["cloud", "Cloud machine"], ["gpu", "Cloud GPU"], ["own", "Your computers"]], kind, { "aria-label": "Kind", "data-k": "costs-kind" });
    kindSel.addEventListener("change", () => { kind = kindSel.value; paint(); });
    const whoSel = select([["all", "Anyone"], ...who_.map((k) => [k, nm(k)])], by, { "aria-label": "Who", "data-k": "costs-who" });
    whoSel.addEventListener("change", () => { by = whoSel.value; paint(); });
    const days = [];
    rows.forEach((w) => { const d = dayOf(w.time); if (!days.length || days[days.length - 1].d !== d) days.push({ d, rows: [] }); days[days.length - 1].rows.push(w); });
    const what = (w) => w.run ? runLink(w.run, w.what) : w.task ? cellLink(`t${w.task}`, w.what) : w.what;
    const line = (w) => h("tr", null, h("td", { class: "t", text: hhmm(w.time) }), h("td", { class: "w" }, what(w)),
      h("td", null, w.by ? h("span", { class: "cwho" }, avatar(w.by, "xs"), h("span", { text: nm(w.by) })) : null), h("td", { text: costKind(w) }),
      h("td", { class: "d", text: costDetail(w) }), h("td", { class: "n", text: (w.est ? "≈ " : "") + cents(w.cost) }));
    const tbody = h("tbody", null, days.map((g) => {
      const small = g.rows.filter((w) => w.cost < 0.01), big = open.has(g.d) || small.length < 3 ? g.rows : g.rows.filter((w) => w.cost >= 0.01);
      const sum = g.rows.reduce((a, w) => a + w.cost, 0);
      return [h("tr", { class: "day" }, h("td", { colspan: "5", text: g.d }), h("td", { class: "n", text: cents(sum) })), big.map(line),
        big.length < g.rows.length ? h("tr", null, h("td"), h("td", { colspan: "4" }, h("button", { class: "link", type: "button", onclick: () => { open.add(g.d); paint(); } },
          `and ${small.length} more, under 1¢ each`)), h("td", { class: "n", text: cents(small.reduce((a, w) => a + w.cost, 0)) })) : null];
    }));
    fill(body,
      h("div", { class: "chead" }, h("div", null, h("p", { class: "ctotal", text: `${cents(total)} spent on this notebook` }),
        h("p", { class: "dim", text: `${x.rows.length} charge${x.rows.length === 1 ? "" : "s"} · the cloud part is an estimate at Modal's list price` })),
        h("button", { class: "btn", type: "button", "data-k": "costs-csv", disabled: !x.rows.length, onclick: () => costsCsv(rows) }, "Download CSV")),
      h("div", { class: "csum" }, split, side),
      h("h3", { text: "Every charge" }),
      h("div", { class: "cfilters" }, kindSel, whoSel, h("span", { class: "grow" }), h("span", { class: "hint", text: "Newest first · a name opens its task or run" })),
      rows.length ? h("div", { class: "cscroll" }, h("table", { class: "t cledger" },
        h("thead", null, h("tr", null, ["When", "What", "Who", "Kind", "Detail"].map((t) => h("th", { text: t })), h("th", { class: "n", text: "Cost" }))), tbody))
        : h("p", { class: "dim", text: x.rows.length ? "Nothing of that kind." : "Nothing spent yet." }));
  };
  api("GET", `/labs/${enc(LAB)}/spend`).then((r) => { x = r; paint(); }).catch((e) => fill(body, h("p", { class: "err", text: e.message || "Couldn't add it up." })));
  return sheet({ title: "Costs", body, yes: null, no: "Done", full: true });
}
// a run that calls models: its Approve says what it may spend (the run's own cap; no number when it has none)
const approveWords = (run, base = "Approve") => run && run.models && run.models.length ? `${base} · up to ${money(Number(run.model_cap != null ? run.model_cap : 2))}` : base;
function toolbar() {
  const lab = NB && NB.lab, off = !lab || !isPerson() || !NB.me.member;
  const why = !lab ? "Open a notebook to add cells" : null;
  const add = (label, kind, title) => h("button", { class: "tool", type: "button", "data-k": "add-" + kind, disabled: off, title: why || title, onclick: () => addDraft(kind) }, label);
  // adding a cell on the left; on the right the commands, the machine, and the money only when it's running out
  return h("div", { class: "toolbar", role: "toolbar", "aria-label": "Add a cell" },
    add("+ Code", "code", "Code that runs on the notebook's machine"),
    add("+ Text", "text", "Your notes: plain text, with headings, lists and links"),
    add("+ Idea", "idea", "What you think is true: its test is drafted for you to check and lock"),
    h("span", { class: "grow" }),
    h("button", { class: "tool cmdk", type: "button", "data-k": "cmdk", "aria-haspopup": "dialog", "aria-keyshortcuts": "Meta+K Control+K", "aria-label": "Commands", title: "Commands (⌘ or Ctrl + K)", onclick: openCmd }, "⌘K"),
    runtimeButton(), budgetChip());
}
const jump = (id) => { if (NB && !$("c-" + id) && drawnAt(id, winStart()) >= 0 && drawnAt(id, winStart()) < winStart()) return reveal(id).then((ok) => { if (ok) jump(id); });   // earlier work: the window widens to it
  const ch = NB && !$("c-" + id) && NB.cells.find((c) => c.id === id && c.chore);
  if (ch) { ui.open.add("chores-" + (ch.step || 0)); draw(); }
  const dg = NB && !$("c-" + id) && dcGroups().find((g) => g.some((k) => k.id === id));      // a check folded in its batch
  if (dg) { ui.open.add(dcKey(dg)); draw(); }
  const dt = NB && !$("c-" + id) && detours().get(id);                    // a cell folded in a detour
  if (dt) { ui.open.add(dt.key); draw(); }
  const b = !$("c-" + id) && baseOf(id), el = $("c-" + id) || (b && $("c-" + inView(b).id));
  if (el) land(el.id); };
// Where a link lands: the part of the cell that matters (what it needs from you, its question's answers, why it
// stopped), else the cell. The page keeps changing as outputs load and the notebook refreshes, so for a few seconds the
// spot is held where it landed, until the person scrolls; it is marked so they see where they are.
// A table people can work with. ⋯ copies it for a spreadsheet, downloads it as CSV, sorts it by a column, or opens it
// full width. A long one shows its first rows and the rest on a press, so the page doesn't turn into one long scroll.
const TABLE_ROWS = 8;
const hashText = (t) => { let x = 0; for (let k = 0; k < t.length; k++) x = (x * 31 + t.charCodeAt(k)) | 0; return (x >>> 0).toString(36); };
const cellNum = (v) => typeof v === "number" ? v : typeof v === "string" && /^\s*[-+−]?\d[\d,]*(\.\d+)?\s*%?\s*$/.test(v) ? Number(v.replace(/[,%\s]/g, "").replace("−", "-")) : null;
function cmpCell(a, b) {
  if (a == null || a === "") return b == null || b === "" ? 0 : 1;
  if (b == null || b === "") return -1;
  const x = cellNum(a), y = cellNum(b);
  return x != null && y != null ? x - y : String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
}
function tableKit(key, name, columns, rows, td) {
  const sorts = ui.tsort || (ui.tsort = new Map()), sort = sorts.get(key);
  const list = rows.map((r) => r);
  if (sort) list.sort((a, b) => cmpCell(a[sort.col], b[sort.col]) * sort.dir);
  const all = ui.open.has("tall-" + key), long = list.length > TABLE_ROWS + 2, shown = all || !long ? list : list.slice(0, TABLE_ROWS);
  const isNum = (k) => rows.every((r) => r[k] == null || typeof r[k] === "number");
  // a column of sentences keeps a reading width, so a narrow screen scrolls the table instead of one word per line
  const isWide = (k) => rows.length && rows.reduce((s, r) => s + (r[k] == null ? 0 : String(r[k]).length), 0) / rows.length > 28;
  const table = (lines) => h("table", { class: "sb-table" },
    h("thead", null, h("tr", null, ...columns.map((col, k) => h("th", { scope: "col", class: isNum(k) ? "n" : isWide(k) ? "wide" : "", "aria-sort": sort && sort.col === k ? (sort.dir > 0 ? "ascending" : "descending") : null },
      String(col), sort && sort.col === k ? (sort.dir > 0 ? " ↑" : " ↓") : "")))),
    h("tbody", null, ...lines.map((r) => h("tr", null, ...columns.map((_, k) => td(r[k], k))))));
  const plain = (v) => v == null ? "" : String(v);
  const grid = () => [columns, ...list].map((r) => columns.map((_, k) => plain(r[k])));
  const csv = () => grid().map((r) => r.map((s) => /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s).join(",")).join("\n");
  const file = (name || "table").replace(/[^\w\- ]+/g, "").trim().replace(/\s+/g, "-").toLowerCase().slice(0, 60) || "table";
  const sortBy = (k) => { const cur = sorts.get(key); sorts.set(key, { col: k, dir: cur && cur.col === k ? -cur.dir : 1 }); draw(); };
  const copied = async () => { let ok = true;
    try { await navigator.clipboard.writeText(grid().map((r) => r.map((s) => s.replace(/[\t\n]/g, " ")).join("\t")).join("\n")); } catch { ok = false; }
    toast(ok ? "Copied. Paste it into a sheet." : "This browser didn't allow copying. Download it as CSV instead."); };
  const more = h("button", { class: "x tmore", type: "button", "data-k": "table-" + key, "aria-haspopup": "menu", "aria-expanded": "false", title: "Copy, download, sort",
    "aria-label": `${name || "Table"}: copy, download or sort`, onclick: (e) => menu(e.currentTarget, [
      { label: "Copy for a spreadsheet", run: copied },
      { label: "Download as CSV", run: () => saveBlob(new Blob([csv()], { type: "text/csv" }), file + ".csv") }, "-",
      { label: "Sort by…", sub: () => [...columns.map((col, k) => ({ label: String(col), check: !!(sort && sort.col === k), run: () => sortBy(k) })),
        sort ? "-" : null, sort ? { label: "Original order", run: () => { sorts.delete(key); draw(); } } : null] },
      { label: "Open full width", run: () => sheet({ title: name || "Table", full: true, yes: null, no: "Close", body: [h("div", { class: "sb-scroll sb-full" }, table(list))] }) }]) }, IC.more());
  return h("div", { class: "sb sb-tablebox" }, h("div", { class: "sb-thead" }, name ? h("p", { class: "sb-title", text: name }) : h("span"), more),
    h("div", { class: "sb-scroll", tabindex: "0", role: "region", "aria-label": name || "Table" }, table(shown)),
    long ? h("button", { class: "link tall", type: "button", "aria-expanded": String(all), onclick: () => { all ? ui.open.delete("tall-" + key) : ui.open.add("tall-" + key); draw(); } },
      all ? "Show fewer rows" : `Show all ${list.length} rows`) : null);
}
// a table cell that is only a state word reads in that state's colour (green held up, red didn't); the word stays
const cellState = (v) => typeof v !== "string" ? "" : /^\s*(?:✓\s*)?(?:holds|held|pass(?:ed|es)?|yes|done|true)\s*$/i.test(v) ? "ok"
  : /^\s*(?:✕\s*)?(?:fails?|failed|no|false|didn't hold)\s*$/i.test(v) ? "no" : "";
const LAND_AT = [".outcome.s-need", ".outcome.s-fail", ".outcome.s-paused", ".topts", ".sb-opts"];
let landing = null;
function land(cid) {
  if (landing) landing();
  const spot = () => { const e = $(cid); if (!e) return null; for (const s of LAND_AT) { const t = e.querySelector(s); if (t) return t; } return e; };
  const first = spot(); if (!first) return;
  for (let d = first.closest("details:not([open])"); d; d = d.parentElement && d.parentElement.closest("details:not([open])")) d.open = true;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const where = (t) => t.getBoundingClientRect().height > innerHeight * 0.6 ? "start" : "center";
  const off = (t) => { const r = t.getBoundingClientRect();
    return where(t) === "start" ? r.top - (parseFloat(getComputedStyle(t).scrollMarginTop) || parseFloat(getComputedStyle($(cid) || t).scrollMarginTop) || 0)
      : r.top + r.height / 2 - innerHeight / 2; };
  first.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: where(first) });
  const cell = $(cid); cell.setAttribute("tabindex", "-1"); cell.focus({ preventScroll: true });
  const t0 = performance.now();
  let tick = null;
  const stop = () => { clearInterval(tick); for (const k of ["wheel", "touchstart", "keydown", "mousedown"]) removeEventListener(k, stop, true);
    if (landing === stop) landing = null; };
  for (const k of ["wheel", "touchstart", "keydown", "mousedown"]) addEventListener(k, stop, { capture: true, passive: true });
  landing = stop;
  tick = setInterval(() => {
    const t = spot(), now = performance.now() - t0;
    if (!t) return stop();
    t.classList.toggle("landed", now < 2400);
    if (now > 600 && Math.abs(off(t)) > 32) t.scrollIntoView({ block: where(t) });   // the page moved under it: back to the spot
    if (now > 3000) { t.classList.remove("landed"); stop(); }
  }, 120);
}

// ------------------------------------------------------------------ the side: contents, files, find
// one word for where an idea stands, agreeing with its verdict and its checks: a run that went the other way didn't hold
// (it's Failed once another company's check confirms the loss), and while it's tested, how many of its checks passed
function standing(x) {
  const g = x.gates || {}, code = g.code || {};
  if (x.status === "survived") return x.novelty.state === "new" ? ["New", "ok"] : x.novelty.state === "already_shown" ? ["Holds, shown before", "warn"] : ["Holds", "ok"];
  if (x.status === "falsified") return ["Failed", "no"];
  if (code.why === "wrong_way" && x.status !== "withdrawn") return ["Didn't hold", "no"];
  // nothing counted toward it yet (the hub's not_tested): the checks stopped it before any result, so it isn't settled either way
  if (x.not_tested) return ["Not tested yet", "dim"];
  if (x.replaced) return ["Replaced", "dim"];
  if (x.status === "inconclusive") return ["Not settled", "dim"];
  if (x.status === "testing") {
    const all = Object.values(g).filter((v) => v && v.state && v.state !== "n/a");     // evidence, code, data, second opinion
    const ok = all.filter((v) => v.state === "pass").length;
    return [ok && all.length ? `Testing: ${ok} of ${all.length} checks` : "Testing", "dim"];
  }
  if (x.status === "withdrawn") return ["Withdrawn", "dim"];
  return ["Not tested yet", "dim"];
}
// One panel at a time. The rail has the three used all the time (contents, files, search); Runs (View), Activity (File)
// and Keys (you) open here too, from their menus, with a ✕ to close.
function showSide(id) {
  ui.side = ui.side === id ? null : id;
  if (id === "files" && ui.side === "files" && LAB) loadFiles(LAB);
  if (NB || [null, "toc"].includes(ui.side)) drawSide();
  if (ui.side === "find") { const f = $("find"); if (f) f.focus(); }
}
function sidebar() {
  const tab = (id, label, icon) => h("button", { type: "button", "data-k": "side-" + id, "aria-label": label, title: label, "aria-pressed": String(ui.side === id), onclick: () => showSide(id) }, icon());
  const rail = h("div", { class: "rail" }, tab("toc", "Table of contents", ICON.toc), tab("files", "Files", ICON.files), tab("find", "Search", ICON.find));
  const off = ["runs", "activity"].includes(ui.side);        // no tab of its own: a ✕ closes it
  const panel = !ui.side ? null : h("div", { class: "panel" + (off ? " closes" : "") },
    off ? h("button", { class: "x pclose", type: "button", "data-k": "side-close", title: "Close", "aria-label": "Close this panel", onclick: () => showSide(ui.side) }, IC.x()) : null,
    ui.side === "toc" ? tocPanel() : ui.side === "runs" ? runsPanel() : ui.side === "files" ? filesPanel() : ui.side === "activity" ? activityPanel() : findPanel());
  return h("nav", { class: "side" + (ui.side ? "" : " shut") + (ui.side === "runs" ? " wide" : ""), "aria-label": "Contents, files and search" }, rail, panel);
}
// a state as a mark from the one set, its word in a title and a label: ✓ done (green), ✕ failed or stuck (red), a dot
// needs you (blue), a dashed ring working (amber), an open ring waits (grey)
const TOC_MARK = { ok: ["check", "ok", "done"], fail: ["x", "no", "failed"], need: ["need", "need", "needs you"], work: ["work", "wk", "working"], wait: ["wait", "dim", "waiting"] };
const tmark = (k, word) => { const [icon, cls, says] = TOC_MARK[k]; return h("span", { class: "st " + cls, role: "img", title: word || says, "aria-label": word || says }, IC[icon]()); };
// a title and its mark, no bare number: a run's result belongs on its cell, with its word (Dec 19: "Δ +55.93", "74.40")
const anchor = (id, cls, label, st) => h("a", { class: cls, href: "#c-" + id, title: label, onclick: (e) => { e.preventDefault(); jump(id); } },
  h("span", { text: label }), !st ? null : st.nodeType ? st : h("span", { class: "st sw " + st[1], text: st[0] }));
// The contents: the question, then each step as a heading that folds (the current one open, the past ones shut), with
// only what the research is under it: ideas and where they stand, papers, runs with ✓/✕ (their numbers are on their cells), what an agent
// found, what waits for you, your notes. The lead's chores (handing a step out, wrapping it up) and the checks under a
// cell stay out: they're in the notebook, one line per step.
function runMarks() {
  const out = {}, walk = (n) => { if (n.kind === "run" && n.cell) out[n.cell] = n; for (const k of n.children || []) walk(k); };
  for (const n of (NB && NB.runs ? NB.runs.tree : [])) walk(n);
  return out;
}
// an agent's first line, without its marks (heading #s, bold, code ticks): what it found, as words
const bareLine = (text) => ((String(text || "").split("\n").find((l) => l.trim()) || "").replace(/^\s*#{1,6}\s+/, "").replace(/\*\*|__|`/g, "")).trim();
const stepOpen = (i) => ui.toc && i in ui.toc ? ui.toc[i] : i === NB.lab.step;
function tocPanel() {
  const lab = NB && NB.lab;
  if (!NB) return h("div", null, h("h2", { class: "vh", text: "Contents" }), h("p", { class: "hint", text: "Start the notebook first." }));
  const runs = runMarks(), by = {}, put = (c, row) => (by[c.step || 0] = by[c.step || 0] || []).push(row);
  const mine = new Set(lab.problems.filter((p) => p.kind === "approval" && p.by === ME.handle).map((p) => p.run));     // runs that wait for your OK
  let going = false;
  for (const c of NB.cells) {
    // a question that only asks to start a run waiting for your OK is that run's line (its approval, one decision)
    const x = c.idea && idea(c.idea), ask = openAsks(c).find((q) => q.to === ME.handle && !(q.for_run && mine.has(q.for_run)));
    if (ask) { put(c, anchor(c.id, "l1 ask", `${nm(c.by)} asks you: ${short(ask.text, 40)}`, tmark("need"))); continue; }
    if (c.chore || c.kind === "check" || c.kind === "novelty" || c.kind === "verdict" || c.kind === "draft" || c.imported) continue;
    if (c.kind === "imported") { put(c, anchor(c.id, "l1", c.path.split("/").pop())); continue; }
    if (c.kind === "paper") put(c, anchor(c.id, "l1", c.title || `arXiv ${c.arxiv}`));
    else if (c.kind === "idea" && x) put(c, anchor(c.id, "l1", iname(x), standing(x)));
    else if (c.kind === "run" || c.kind === "experiment") { const r = runs[c.id]; if (!r) continue;
      const live = c.kind === "experiment" && ["approved", "running"].includes(c.status); going = going || (live && (c.step || 0) === lab.step);
      put(c, anchor(c.id, "l1", c.title || r.label, live ? tmark("work", "running") : c.status === "proposed" ? (mine.has(c.id) ? tmark("need", "waits for your OK") : tmark("wait", "waits for an OK"))
        : r.state === "ok" ? tmark("ok", "ran") : r.state === "fail" ? tmark("fail") : tmark("wait"))); }      // its number is on its cell, with its word
    else if (c.kind === "task" && c.status === "done") put(c, anchor(c.id, "l1", short(bareLine(c.result) || c.what, 96), tmark("ok")));
    else if (c.kind === "task" && c.status === "stuck") put(c, anchor(c.id, "l1", short(c.what, 96), c.on_run ? tmark("wait", "waits on its run") : c.narration && c.narration.state === "paused" ? ["‖", "paused"] : c.narration && c.narration.state === "need" ? tmark("need") : tmark("fail", "stuck")));
    else if (c.kind === "task" && c.status === "working") { going = going || (c.step || 0) === lab.step; put(c, anchor(c.id, "l1", short(c.what, 96), tmark("work"))); }
    else if (c.kind === "task" && c.status === "waiting") put(c, anchor(c.id, "l1", short(c.what, 96), holds(c) && c.hold !== "stopped" && isHead() ? tmark("need", "waits for your OK") : tmark("wait")));
    else if (c.kind === "night") put(c, anchor(c.id, "l1", c.status === "running" ? "Overnight, running" : `Overnight report, ${day(c.started)}`, c.status === "running" ? tmark("work", "running") : null));
    else if (c.kind === "signoff" && c.yours) put(c, anchor(c.id, "l1 ask", `${c.step_name}: your OK`, tmark("need", "waits for your OK")));
    else if (c.kind === "discussion") put(c, anchor(c.id, "l1", "Earlier discussion"));
    else if (c.kind === "note") { const head = /^#{1,6}\s+(.*)$/m.exec(c.text); put(c, anchor(c.id, "l1", short(head ? head[1] : c.text, 96))); }
  }
  ui.toc = ui.toc || {};
  const steps = lab.steps.map((st, i) => {
    const items = by[i] || [];
    return h("details", { class: "tstep" + (items.length ? "" : " bare"), open: stepOpen(i), "data-k": "toc-step-" + i,
      ontoggle: (e) => { ui.toc[i] = e.currentTarget.open; } },
      h("summary", { "aria-current": i === lab.step ? "step" : null }, h("span", { class: "sn", text: String(i + 1) }), h("span", { class: "sname", text: st.name }),
        i < lab.step ? tmark("ok") : i === lab.step ? h("span", { class: "here" + (going ? " wk" : ""), "data-k": "toc-here", role: "img", title: going ? "Agents are working here now" : "The step the notebook is on",
          "aria-label": going ? "now, agents are working here" : "now" }, IC.work()) : null),
      ...items);
  });
  return h("div", null, h("h2", { class: "vh", text: "Contents" }), h("div", { class: "toc" }, ...steps));
}
// ---- Runs: an indented tree of where each run came from. idea → task → run, and under a run its versions, then the
// variants, checks and runs built on it; ideas that refine an idea under it; the nights that ran them. Tick two to compare.
const STATE_MARK = { ok: ["✓", "ok", "ran"], wait: ["…", "dim", "waiting"], fail: ["✕", "no", "failed"] };
const REL = { variant: "variant", check: "check", builds_on: "builds on" };
function runsPanel() {
  if (!NB) return h("p", { class: "hint", text: "Start the notebook first." });
  const tr = NB.runs || { tree: [], nights: [] }, rows = [], pick = ui.cmp || [];
  const pickBox = (ref, label) => { const b = h("input", { type: "checkbox", "data-k": "cmp-" + ref, "aria-label": `Compare ${label}` }); b.checked = pick.includes(ref);
    b.addEventListener("change", () => { const was = (ui.cmp || []).filter((r) => r !== ref); ui.cmp = b.checked ? [...was, ref].slice(-2) : was; draw(); }); return b; };
  const pad = (d) => ({ style: `padding-left:${d * 12}px` });
  const runRow = (n, d, rel) => {
    const [mk, tone, word] = STATE_MARK[n.state] || STATE_MARK.fail;
    rows.push(h("div", { class: "rrow" + (n.hidden ? " dim" : ""), ...pad(d) }, pickBox(n.ref, n.label),
      h("a", { class: "rl", href: "#c-" + n.cell, "data-k": "rt-" + n.ref, onclick: (e) => { e.preventDefault(); jumpRun(n.ref); } }, d ? "└ " : "", n.label),
      rel ? h("span", { class: "rel dim", text: REL[rel] }) : null, h("span", { class: "by", text: nm(n.by) }),
      n.metric ? h("span", { class: "num", text: n.metric }) : null, h("span", { class: "mk " + tone, title: word, text: mk }, h("span", { class: "vh", text: " " + word }))));
  };
  const walk = (n, d) => {
    if (n.kind === "idea") {
      const x = idea(n.idea);
      if (!x) return;
      const st = standing(x);
      rows.push(h("div", { class: "rrow idea", ...pad(d) }, h("a", { href: "#c-" + (n.cell || ""), onclick: (e) => { e.preventDefault(); if (n.cell) jump(n.cell); } }, x.label),
        n.from && idea(n.from) ? h("span", { class: "dim", text: `refines ${idea(n.from).label}` }) : null, h("span", { class: "txt", text: iname(x) }), h("span", { class: "st " + st[1], text: st[0] })));
      for (const k of n.nights || []) rows.push(h("div", { class: "rrow dim", ...pad(d + 1) }, h("a", { href: "#c-" + k.night, onclick: (e) => { e.preventDefault(); jump(k.night); } }, `night ${day(k.started)}`), h("span", { text: `round ${k.round}` })));
      for (const k of n.children) walk(k, d + 1);
    } else if (n.kind === "task") {
      const said = `${nm(n.by)}'s ${n.check ? "check" : "task"}`;
      rows.push(h("div", { class: "rrow task", ...pad(d) }, n.cell ? h("a", { href: "#c-" + n.cell, onclick: (e) => { e.preventDefault(); jump(n.cell); } }, said) : h("span", { text: said }),
        h("span", { class: "txt dim", text: gist(n.what, 6) })));
      for (const k of n.children) walk(k, d + 1);
    } else {
      runRow(n, d, n.rel);
      for (const v of n.versions || []) runRow({ ...v, label: v.label }, d + 1, null);
      for (const k of n.children) walk(k, d + 1);
    }
  };
  for (const n of tr.tree) walk(n, 0);
  for (const k of tr.nights || []) {
    rows.push(h("div", { class: "rrow idea" }, h("a", { href: "#c-" + k.cell, onclick: (e) => { e.preventDefault(); jump(k.cell); } }, `Overnight, ${day(k.started)}`), h("span", { class: "dim", text: k.status === "running" ? "running" : k.rounds.length ? "" : "no idea tested" })));
    for (const r of k.rounds) rows.push(h("div", { class: "rrow", ...pad(1) }, h("span", { class: "dim", text: `round ${r.round}` }),
      ...r.ideas.map((id) => idea(id) ? h("a", { href: "#c-" + id, onclick: (e) => { e.preventDefault(); jump(id); } }, idea(id).label) : null)));
  }
  const ready = pick.length === 2;
  const bar = h("div", { class: "rbar" }, h("button", { class: "btn small", type: "button", "data-k": "cmp-go", disabled: !ready, onclick: () => compareRuns(pick[0], pick[1]) }, "Compare"),
    h("span", { class: "hint", text: ready ? `${runLabel(pick[0])} with ${runLabel(pick[1])}` : pick.length ? `${runLabel(pick[0])} and one more` : "Tick two runs to compare them" }));
  return h("div", null, h("h2", { text: "Runs" }), rows.length ? bar : null,
    h("div", { class: "rtree mono", role: "list" }, ...(rows.length ? rows : [h("span", { class: "hint", text: "No code has run yet." })])));
}
const CSV_RX = /\.(?:csv|tsv)$/i, MD_RX = /\.(?:md|markdown)$/i, JSON_RX = /\.json$/i, TEXT_RX = /\.(?:txt|log|py|js|ts|html|css|yml|yaml|toml|sh|r|tex|bib|xml)$/i;
function fileTypeIcon(name) {
  const n = String(name || "");
  if (CSV_RX.test(n)) return i16(s("rect", { x: 2, y: 2.5, width: 12, height: 11, rx: 1.5 }), s("path", { d: "M2 6h12M6 6v7.5M10 6v7.5" }));
  if (IMAGE_RX.test(n)) return i16(s("rect", { x: 2, y: 2.5, width: 12, height: 11, rx: 1.5 }), s("circle", { cx: 5.8, cy: 6, r: 1 }), s("path", { d: "m2.5 11.5 3.3-3 2.5 2.2 2.2-2 3 2.8" }));
  if (AUDIO_RX.test(n)) return i16(s("path", { d: "M2.5 8v0M5 5.5v5M7.5 3v10M10 5v6M12.5 7v2", "stroke-linecap": "round" }));
  if (JSON_RX.test(n)) return i16(s("path", { d: "M8 2 13 4v4c0 3-2 5.2-5 6-3-.8-5-3-5-6V4l5-2Z" }), s("path", { d: "m6 8.2 1.4 1.4L10.3 6.5" }));
  if (/\.log$/i.test(n)) return i16(s("rect", { x: 2, y: 2.5, width: 12, height: 11, rx: 1.5 }), s("path", { d: "m5 6 2 2-2 2M8.5 10h2.5" }));
  return i16(s("path", { d: "M4 2h5.5L13 5.5V14H4V2Z" }), s("path", { d: "M9.5 2v3.5H13M6 8h5M6 10.5h3.5" }));
}
function openFileViewer(f) {
  ui.viewer = { kind: "file", id: f.id, file: f };
  showViewer(true).then(() => { const pane = $("viewer"); if (pane && matchMedia("(max-width: 760px)").matches) pane.scrollIntoView({ block: "start" }); });
}
let taskCells = { of: null, ids: new Set() };       // the notebook's task cells, worked out once per read (fileItem)
const hasTaskCell = (task) => { if (!NB || task == null) return false;
  if (taskCells.of !== NB.cells) taskCells = { of: NB.cells, ids: new Set(NB.cells.filter((c) => c.kind === "task").map((c) => c.id)) };
  return taskCells.ids.has(`t${task}`); };
function filesPanel() {
  const kids = [];
  const cells = NB ? NB.cells : [];
  const q = (ui.fileFilter || "").trim().toLowerCase();
  const match = (s) => !q || String(s || "").toLowerCase().includes(q);
  const dir = (name, items, openByDefault = true) => {
    if (!items.length) return;
    const fk = "fdir-" + name;
    const isOpen = q ? true : ui.open.has(fk) ? !openByDefault : openByDefault;
    const det = h("details", { class: "fdir", open: isOpen ? "" : null },
      h("summary", null, h("span", { class: "fchev", "aria-hidden": "true", text: "▸" }),
        h("span", { text: name }), h("span", { class: "fcnt", text: String(items.length) })),
      ...items);
    det.addEventListener("toggle", () => { if (!q) { if (det.open === openByDefault) ui.open.delete(fk); else ui.open.add(fk); } });
    kids.push(det);
  };
  const to = (id, label, icoName) => h("a", { class: "frow flink", href: "#c-" + id, onclick: (e) => { e.preventDefault(); jump(id); } },
    h("span", { class: "fico", "aria-hidden": "true" }, fileTypeIcon(icoName || label)),
    h("span", { class: "fname-s", text: label }));
  // the notebook's files by where they came from: fetched from a public source, made by runs (and data checks), uploaded
  const allData = ui.data || [];
  const data = q ? allData.filter((f) => match(`${f.friendly || ""} ${f.name || ""} ${f.origin || ""} ${f.from || ""}`)) : allData;
  const group = (f) => f.origin_kind === "fetched" ? "fetched" : f.origin_kind === "run" || f.origin_kind === "check" ? "made by runs" : "uploaded";
  const reportTasks = new Set(data.filter((f) => REPORT_RX.test(f.name || "") && f.task != null).map((f) => String(f.task)));
  const reports = data.filter((f) => reportTasks.has(String(f.task)));
  const reportIds = new Set(reports.map((f) => f.id));
  dir("reports", reports.map(fileItem));
  dir("papers", cells.filter((c) => c.kind === "paper" && match(c.arxiv)).map((c) => to(c.id, `${c.arxiv}`, "paper.pdf")));
  for (const g of ["fetched", "made by runs", "uploaded"])
    dir(g, data.filter((f) => !reportIds.has(f.id) && group(f) === g).map(fileItem));
  dir("runs", cells.filter((c) => (c.kind === "run" || c.kind === "experiment" && c.log) && match(`${c.kind === "run" ? c.run : c.id}_${c.by}`)).map((c) => to(c.id, `${c.kind === "run" ? c.run : c.id.replace(/^ex_/, "")}_${c.by}.log`, "run.log")), false);
  dir("proof", (NB ? NB.ideas : []).filter((x) => (x.status !== "untested" || x.test) && match(x.label)).map((x) => {
    const [, tone] = standing(x);
    return h("a", { class: "frow flink", href: `#n/${enc(LAB)}/proof/${enc(x.id)}`,
      "aria-current": ui.viewer && ui.viewer.kind === "proof" && ui.viewer.id === x.id ? "true" : null, title: "Its signed proof file" },
      h("span", { class: "fico", "aria-hidden": "true" }, fileTypeIcon("proof.json")),
      h("span", { class: "fname-s", text: `${x.label}.json` }),
      tone === "ok" || tone === "no" ? [h("span", { class: `fdot ${tone}`, "aria-hidden": "true", title: tone === "ok" ? "Holds" : "Didn't hold" }),
        h("span", { class: "vh", text: tone === "ok" ? ", holds" : ", didn't hold" })] : null);
  }));
  if (!kids.length) kids.push(h("p", { class: "files-empty hint", text: q ? `No files match “${ui.fileFilter}”.` : "Agents can read files you add here, such as a paper or a CSV of measurements. Drop a file here to add it." }));
  const up = NB && NB.me.member ? h("button", { class: "btn small up", type: "button", "data-k": "upload", title: "Upload a file (or drag & drop)", onclick: (e) => uploadFile(e.currentTarget) }, "+ Upload") : null;
  const search = allData.length + cells.length > 0 ? h("div", { class: "ffilter" },
    h("input", { type: "search", class: "field", id: "files-filter", "data-k": "files-filter", placeholder: "Filter files…", value: ui.fileFilter || "",
      "aria-label": "Filter files", oninput: (e) => { ui.fileFilter = e.target.value; draw(); const el = $("files-filter"); if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); } } })) : null;
  return h("div", { class: "files-wrap",
    ondragover: (e) => { if (NB && NB.me.member && carriesFiles(e)) { e.preventDefault(); e.currentTarget.classList.add("dropping"); } },
    ondragleave: (e) => { if (!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.classList.remove("dropping"); },
    ondrop: async (e) => { e.currentTarget.classList.remove("dropping"); if (!(NB && NB.me.member && carriesFiles(e))) return;
      e.preventDefault(); for (const file of Array.from(e.dataTransfer.files)) await uploadFileObj(file, up); } },
    h("div", { class: "fhead" }, h("h2", null, "Files", allData.length ? h("span", { class: "dim", text: ` ${allData.length}` }) : null), up),
    search,
    h("div", { class: "files" }, ...kids),
    h("div", { class: "fdrop-veil", "aria-hidden": "true", text: "Drop to add to notebook" }));
}
const carriesFiles = (e) => !!(e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files"));
const sizeWord = (n) => !n ? "" : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`;
// one file in the Files panel: single-line row with file-type icon, click-to-preview in right Viewer, hover actions
function fileItem(f) {
  const audio = AUDIO_RX.test(f.name || ""), image = IMAGE_RX.test(f.name || ""), key = "play-" + f.id, open = ui.open.has(key);
  const active = !!(ui.viewer && ui.viewer.kind === "file" && ui.viewer.id === f.id);
  const meta = [sizeWord(f.size), f.origin || `from ${f.from}`, f.checked ? "checked" : null, f.versions > 1 ? `version ${f.version}` : null].filter(Boolean).join(" · ");
  const hasCell = hasTaskCell(f.task);
  return h("div", { class: "fitem" + (active ? " active" : "") },
    h("div", { class: "frow" },
      h("span", { class: "fico", "aria-hidden": "true" }, fileTypeIcon(f.name)),
      h("button", { class: "f", type: "button", title: `${f.name} · ${meta}`, "data-k": "file-" + f.id, "aria-current": active ? "true" : null,
        onclick: () => openFileViewer(f) }, f.friendly || f.name),
      sizeWord(f.size) ? h("span", { class: "fsize", text: sizeWord(f.size) }) : null,
      h("span", { class: "fquick" },
        audio || image ? h("button", { class: "link fplay", type: "button", "data-k": key, "aria-expanded": String(open),
          onclick: (e) => { e.stopPropagation(); open ? ui.open.delete(key) : ui.open.add(key); draw(); } }, open ? "Close" : audio ? "Play" : "Preview") : null,
        hasCell ? h("button", { class: "fqbtn", type: "button", title: `Jump to task ${f.task}`, "aria-label": `Jump to task ${f.task}`,
          onclick: (e) => { e.stopPropagation(); jump(`t${f.task}`); } }, "↗") : null,
        h("button", { class: "fqbtn", type: "button", title: `Download ${f.name}`, "aria-label": `Download ${f.name}`,
          onclick: (e) => { e.stopPropagation(); downloadFile(f, e.currentTarget); } }, "↓"))),
    open ? (audio ? player(f.id, `Play ${f.name}`) : spectro(f.id, f.name)) : null);
}
// a notebook file's bytes, with your key (the hub never puts a file in a link that works without it)
async function downloadFile(f, btn) {
  if (btn) btn.disabled = true;
  try {
    const r = await fetch(`/files/${enc(f.id)}/original`, { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" });
    if (!r.ok) { let d = null; try { d = await r.json(); } catch {} throw new Error(d && typeof d.detail === "string" ? d.detail : "Couldn't download it."); }
    await saveBlob(await r.blob(), f.name || "file");
  } catch (x) { toast(x.message || "Couldn't download it."); }
  finally { if (btn) btn.disabled = false; }
}
// a file from this computer into the notebook: its bytes to the hub's store, then the notebook's file list
async function uploadFileObj(file, btn) {
  if (!file) return;
  const id = LAB, label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Uploading…"; }
  try {
    const art = await new Promise((ok, no) => {
      const x = new XMLHttpRequest();
      x.open("POST", `/artifacts?name=${enc(file.name || "file")}&mime=${enc(file.type || "application/octet-stream")}`);
      x.setRequestHeader("Authorization", "Bearer " + KEY);
      x.upload.onprogress = (e) => { if (btn && e.lengthComputable) btn.textContent = `Uploading… ${Math.round(100 * e.loaded / e.total)}%`; };
      x.onload = () => { let d = null; try { d = JSON.parse(x.responseText); } catch {}
        if (x.status < 300 && d && d.id) ok(d.id); else no(new Error(x.status === 413 ? "Too big to upload" : x.status === 507 ? "The hub is full" : d && typeof d.detail === "string" ? d.detail : "Couldn't upload it")); };
      x.onerror = () => no(new Error(navigator.onLine === false ? "You're offline" : "Couldn't upload it"));
      x.send(file);
    });
    await api("POST", `/labs/${enc(id)}/files`, { artifact: art, name: file.name || "file" });
    await loadFiles(id);
    if (btn) done(btn, "Added"); else toast(`Added ${file.name}`);
  } catch (x) { toast(x.message || "Couldn't upload it"); }
  finally { if (btn) { btn.disabled = false; btn.textContent = label; } }
}
function uploadFile(btn) {
  const pick = h("input", { type: "file", style: "display:none" });
  pick.addEventListener("change", () => {
    const file = pick.files && pick.files[0]; pick.remove();
    uploadFileObj(file, btn);
  });
  document.body.append(pick);
  pick.click();
}
function findPanel() {
  const box = h("input", { class: "field", id: "find", type: "search", placeholder: "Find in this notebook", "aria-label": "Find in this notebook", value: ui.find });
  const out = h("div", { class: "toc" });
  const text = (c) => { const x = c.idea && idea(c.idea); return [c.text, c.what, c.result, c.code, c.stdout, c.log, c.title, c.arxiv, x && c.kind !== "run" ? x.text : "", ...(c.claims || []).map((k) => `${k.text} ${k.quote || ""}`), ...(c.weak || []).map((k) => k.text), ...(c.messages || []).map((k) => `${k.from}: ${k.text}`)].filter(Boolean).join("\n"); };
  const NAME = { task: "Ask", check: "Second opinion", run: "Code", experiment: "Code", datacheck: "Data check", idea: "Idea", draft: "Idea", verdict: "Verdict", novelty: "Prior work", paper: "Paper", night: "Overnight", signoff: "Plan", discussion: "Discussion", note: "Text" };
  function show() {
    const q = ui.find.trim().toLowerCase();
    if (q.length < 2) return fill(out, h("span", { class: "hint", text: "Type two letters or more." }));
    const lean = NB ? NB.cells.filter((c) => c.lean).map((c) => c.id) : [];
    if (lean.length) {                          // earlier work came without its long text: all of it first, once
      if (!finding) { const lab = LAB; finding = fetchWhole(lean).then((ok) => { finding = null; if (LAB === lab && out.isConnected && ok) show(); else if (!ok) fill(out, h("span", { class: "hint", text: "Couldn't look through the earlier work. Try again in a moment." })); }); }
      return fill(out, h("span", { class: "hint", role: "status", text: "Looking through earlier work…" }));
    }
    // each hit: what kind of cell, then the words around the match, starting on a word, with the match marked
    const title = NB ? { id: "title", kind: "Notebook question", text: [...new Set([NB.lab.question, NB.lab.name])].filter(Boolean).join(" · ") } : null;
    const hits = (title ? [title, ...NB.cells] : []).map((c) => { const t = text(c).replace(/\s+/g, " "), i = t.toLowerCase().indexOf(q); if (i < 0) return null;
      let a = Math.max(0, i - 30); if (a > 0) { const sp = t.indexOf(" ", a); if (sp >= 0 && sp < i) a = sp + 1; }
      return [c, (a > 0 ? "…" : "") + t.slice(a, i), t.slice(i, i + q.length), t.slice(i + q.length, i + q.length + 50) + (i + q.length + 50 < t.length ? "…" : "")]; }).filter(Boolean);
    found = hits;
    if (ui.findAt == null || ui.findAt >= hits.length) ui.findAt = -1;
    fill(out, hits.length ? h("p", { class: "hint", "data-k": "find-count", text: ui.findAt >= 0 ? `${ui.findAt + 1} of ${hits.length}` : hits.length > 40 ? `the first 40 of ${hits.length} · Enter goes to each` : `${hits.length} found · Enter goes to each` }) : null,
      ...(hits.length ? hits.slice(0, 40).map(([c, pre, hit, post], i) => h("a", { class: "hit" + (i === ui.findAt ? " on" : ""), href: "#c-" + c.id, onclick: (e) => { e.preventDefault(); ui.findAt = i; goHit(); } },
      h("span", { class: "dim", text: NAME[c.kind] || c.kind }), pre, h("mark", { text: hit }), post)) : [h("span", { class: "hint", text: "No match in the notebook title, question, or visible cells." })]));
  }
  let found = [], finding = null;
  // to a hit, and the words themselves marked inside its cell
  function goHit() {
    const hit = found[ui.findAt]; if (!hit) return;
    Promise.resolve(jump(hit[0].id)).then(() => { show(); requestAnimationFrame(() => markIn($("c-" + hit[0].id), ui.find.trim())); });
  }
  box.addEventListener("input", () => { ui.find = box.value; ui.findAt = -1; show(); });
  box.addEventListener("keydown", (e) => {          // Enter: the next hit; Shift+Enter: the one before
    if (e.key !== "Enter" || !found.length) return;
    e.preventDefault();
    ui.findAt = ((ui.findAt ?? -1) + (e.shiftKey ? -1 : 1) + found.length) % found.length;
    goHit(); box.focus();
  });
  show();
  return h("div", null, h("h2", { text: "Find" }), h("div", { class: "stack tight" }, box, out));
}

// the matching words inside a cell, marked until the next draw (text nodes only: nothing else in the cell changes)
function markIn(el, q) {
  if (!el || q.length < 2) return;
  el.querySelectorAll("mark.findhit").forEach((m) => m.replaceWith(document.createTextNode(m.textContent)));
  const w = q.toLowerCase(), walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), hits = [];
  for (let n = walk.nextNode(); n && hits.length < 50; n = walk.nextNode()) { const i = n.nodeValue.toLowerCase().indexOf(w); if (i >= 0 && !n.parentElement.closest("button, textarea, input")) hits.push([n, i]); }
  for (const [n, i] of hits) { const r = document.createRange(); r.setStart(n, i); r.setEnd(n, i + q.length); const m = h("mark", { class: "findhit" }); r.surroundContents(m); }
  const first = el.querySelector("mark.findhit"); if (first) first.scrollIntoView({ block: "center" });
}
// ------------------------------------------------------------------ drawing the notebook
// Every draw builds the page afresh, then changes only what differs from what is on screen: a cell whose data and look
// are the same stays the very same element, so a selection, the focus, a caret, a hover, an open menu and the scroll
// all live through it. A live update (the notebook changed on the hub) waits while it would replace what the reader is
// selecting, typing in, or has a menu open from, and lands once that's done.
let pendingDraw = false, retryTimer = null;
// A part that throws while it is drawn (data in a shape the app didn't expect) becomes a cell that says so, in its place:
// the notebook never stays on "Loading…" for one bad cell, and everything else in it is drawn as usual.
function brokenCell(id, n, e) {
  try { console.error("BouncingMoon couldn't draw", id, e); } catch {}
  return h("section", { class: "cell broken", id: "c-" + id, tabindex: "-1", "data-cell": id, "data-k": "broken-" + id }, h("div", { class: "gut" }, gutNum(n, cross("couldn't be drawn"))),
    h("div", { class: "cbody" }, h("p", { class: "outcome s-fail", role: "alert" }, h("b", { class: "sword", text: "This part couldn't be drawn. " }),
      h("span", { text: `${e && e.message ? e.message : "Something in it wasn't as expected"}. Nothing in the record changed, and the rest of the notebook is as it was.` }))));
}
const drawn = (id, fn) => { try { return fn(); } catch (e) { return brokenCell(id, null, e); } };
function draw(opts) {
  if (!NB) return;
  if (ui.chain) {                               // View › Question chain: its own screen, the notebook's frame around it
    const next = [shell([chainView()], null)], doomed = [];
    patch(app, next, false, doomed);
    if (opts && opts.live && inUse(doomed)) { pendingDraw = true; return; }
    pendingDraw = false; patch(app, next, true, []); return;
  }
  const live = !!(opts && opts.live), follow = live && atEnd();     // reading the newest, like a chat: it stays in view as work lands
  const anchor = live && !follow ? readingAnchor() : null;          // reading further up: the cell you read stays where it is
  const act = document.activeElement, k = act && act.dataset && act.dataset.k;
  const keepFind = act && act.id === "find" ? [act.selectionStart, act.selectionEnd] : null;
  let n = 0;
  ui.lastNums = ui.nums || ui.lastNums;         // a link drawn before its cell (a lead's parts) reads the last draw's number
  const nums = ui.nums = new Map();             // each cell's [n], for what points at a cell from outside it (Your questions)
  const pick = barPick();
  ui.pick = pick;                               // the need line above the Ask box shows its first decision
  ui.held = barHolds(pick);                     // what the Needs you bar holds: its cells say so in one line, without the controls
  const look = JSON.stringify([[...ui.held], [...ui.open], ui.said.key || null, ui.confirm, ui.editNote ? ui.editNote.id : null, ui.ver, ui.reply ? [ui.reply.id, ui.reply.ask] : null, askState.pin ? askState.pin.cid : null, ui.change ? ui.change.id : null, PN.rev]);   // what a cell's look depends on, besides its data
  const cells = [], placed = new Set(), chores = choresBy(), lined = new Set(), lead = leadOf();
  const judgedIdeas = new Set(NB.cells.filter((k) => k.kind === "verdict").map((k) => k.idea));     // an idea cell reads differently once its result is in
  const groups = new Map();
  for (const g of dcGroups()) for (const k of g) groups.set(k.id, g);
  const from = winStart(), lean = [];         // cells above `from` wait under "Show earlier work"
  const put = (c, num, raw) => {
    const v = inView(c), x = c.idea && idea(c.idea);
    let el;
    if (c.lean) { lean.push(c.id); el = mark(leanCell(c, num), traced && traced.has(c.id)); cells.push(el); return el; }       // its text is on its way
    try { el = decorate(v, (RENDER[v.kind] || (() => null))(v, num), c); if (el && !raw && narrates(v)) el = narrated(v, el, v.by !== lead); try { pnoteLine(v, el); } catch (e) { console.error(e); } }
    catch (e) { el = brokenCell(v.id, num, e); }
    if (!el) return null;
    mark(el, traced && traced.has(c.id));
    el.setAttribute("data-h", hash(JSON.stringify([c, x || null, namesIn(c, x), x && c.kind === "idea" ? judgedIdeas.has(x.id) : null]) + look));
    cells.push(el);
    return el;
  };
  // the notebook reads in the order things happened (the hub sends the cells oldest first); where the work moves on to a
  // later step, that step's name is a thin divider. A cell of an earlier step that comes in later draws no divider back,
  // and a divider goes in only once something of its step is drawn after it.
  const steps = NB.lab.steps || [];
  let shownStep = -1, stepWait = null;
  const rowAt = new Map();                      // where each folded row went in `cells` (the new-since line can go above one)
  const flushStep = () => { if (!stepWait || cells.length <= stepWait.at) return; cells.splice(stepWait.at, 0, stepLine(stepWait.st));
    for (const [k, v] of rowAt) if (v >= stepWait.at) rowAt.set(k, v + 1);
    shownStep = stepWait.st; stepWait = null; };
  const grouped = new Set();
  const dets = detours();
  if (ui.trace && (ui.trace.lab !== LAB || !idea(ui.trace.idea))) ui.trace = null;     // its idea went: the trace ends, it doesn't come back later
  const traced = ui.trace ? traceSet(ui.trace.idea) : null;
  const mark = (el, has) => { if (traced && el && el.classList) el.classList.add(has ? "traced" : "faded"); return el; };
  const fresh = newSince(), firstNew = fresh.length ? NB.cells.indexOf(fresh[0]) : -1;
  let sinceDone = firstNew < 0;
  for (let i = 0; i < NB.cells.length; i++) {
    const c = NB.cells[i];
    if (i < from) {                             // above the window: counted as drawn, not built
      const st = Math.min(Math.max(0, c.step || 0), Math.max(0, steps.length - 1));
      if (st > shownStep) shownStep = st;
      const g = groups.get(c.id);
      if (g) { if (g[0] === c) ++n; continue; }
      const mine = chores[c.step || 0];
      if (mine && mine.includes(c)) continue;
      if (!["signoff", "discussion", "note", "draft"].includes(c.kind)) nums.set(c.id, ++n);
      continue;
    }
    flushStep();
    const st = Math.min(Math.max(0, c.step || 0), Math.max(0, steps.length - 1));
    if (steps.length > 1 && st > shownStep && !(stepWait && stepWait.st === st)) stepWait = { at: cells.length, st };
    const g = groups.get(c.id), mine_ = chores[c.step || 0], inChores = mine_ && mine_.includes(c);
    if (!sinceDone && i >= firstNew) {
      const dt = dets.get(c.id);
      const at = g && grouped.has(g) ? rowAt.get(g) : inChores && lined.has(c.step || 0) ? rowAt.get("chores-" + (c.step || 0))
        : dt && rowAt.has(dt.key) && !ui.open.has(dt.key) ? rowAt.get(dt.key) : cells.length;
      cells.splice(at, 0, sinceLine(fresh)); sinceDone = true;
      if (stepWait && stepWait.at >= at) stepWait.at++;
      for (const [k, v] of rowAt) if (v >= at) rowAt.set(k, v + 1);
    }
    if (g) {                                    // a batch of data checks: one line where it began; opened, each check under it
      if (grouped.has(g)) continue;             // (or where the window starts, when it began above it: unnumbered there)
      grouped.add(g); rowAt.set(g, cells.length);
      if (g.some((k) => k.lean)) { lean.push(...g.filter((k) => k.lean).map((k) => k.id)); cells.push(mark(leanCell({ id: "dc-" + g[0].id }, g[0] === c ? ++n : null), traced && g.some((k) => traced.has(k.id)))); continue; }
      cells.push(mark(dcGroupCell(g, g[0] === c ? ++n : null, c.by !== lead), traced && g.some((k) => traced.has(k.id))));
      if (ui.open.has(dcKey(g))) for (const k of g) { const el = put(k, null, true); if (el) el.classList.add("inwork"); }
      continue;
    }
    const dt = dets.get(c.id);
    if (dt) {                                   // an idea that didn't hold, with its work: one line where it began; open, each cell
      const num = ++n;                          // where it happened, numbered as it always is (folded, open or not folded at all)
      nums.set(c.id, num);
      if (!rowAt.has(dt.key)) { rowAt.set(dt.key, cells.length); cells.push(mark(detourLine(dt), traced && dt.cells.some((k) => traced.has(k.id)))); }
      if (!ui.open.has(dt.key)) continue;
      const el = put(c, num); if (el) el.classList.add("indetour");
      continue;
    }
    const mine = chores[c.step || 0];
    if (mine && mine.includes(c)) {             // one line where the step's first chore came in; open, the chores under it
      if (lined.has(c.step || 0)) continue;
      lined.add(c.step || 0); rowAt.set("chores-" + (c.step || 0), cells.length);
      cells.push(mark(choreLine(c.step || 0, mine), traced && mine.some((k) => traced.has(k.id))));
      if (ui.open.has("chores-" + (c.step || 0))) for (const k of mine) { const el = put(k, null); if (el) el.classList.add("inchore"); }
      continue;
    }
    const no = ["signoff", "discussion", "note", "draft"].includes(c.kind) ? null : ++n;
    if (no != null) nums.set(c.id, no);
    if (!put(c, no)) continue;
    // a new version being written goes under the code it is a version of; a new cell goes under the focused cell
    for (const d of ui.drafts) if ((d.data && d.data.replaces && baseOf(d.data.replaces) === c) || d.after === c.id) { placed.add(d); cells.push(stand(d.node)); }
  }
  flushStep();
  // a link to a cell further down ("Results came in · cell [n]") learns its number once every cell is counted
  for (const el of cells) if (el && el.querySelectorAll) for (const a of el.querySelectorAll("[data-numfor]")) { const no = nums.get(a.dataset.numfor); if (no) a.textContent = `cell [${no}]`; }
  // an archived notebook says so before anything else, with the way back
  const archived = NB.lab.archived ? h("section", { class: "cell needcell", "data-k": "archived" }, h("div", { class: "gut" }), h("div", { class: "cbody" }, h("div", { class: "needs clear" },
    h("h2", { text: "Archived" }), h("div", { class: "nrow" }, h("span", { class: "ntext", text: "Everything in it is kept as it was, and nothing new starts." }),
      isHead() ? h("span", { class: "nacts" }, h("button", { class: "btn small", type: "button", "data-k": "unarchive", onclick: () => archiveNotebook(false) }, "Take it out of the archive")) : null)))) : null;
  // set up first: nobody works in it until its head presses Start (invite the team before the agents begin)
  const waiting = NB.lab.waiting && !NB.lab.archived ? h("section", { class: "cell needcell", "data-k": "waiting" }, h("div", { class: "gut" }), h("div", { class: "cbody" }, h("div", { class: "needs" },
    h("h2", { text: "Not started" }), h("div", { class: "nrow" }, h("span", { class: "ntext", text: isHead() ? "The agents wait until you start it. Invite your team first if you like." : `The agents wait until ${nm(NB.lab.head)} starts it.` }),
      isHead() ? h("span", { class: "nacts" }, AUTH.mail ? h("button", { class: "btn small", type: "button", "data-k": "waiting-invite", onclick: () => shareSheet() }, "Invite people") : null,
        h("button", { class: "btn small primary", type: "button", "data-k": "waiting-start", onclick: async (e) => { const b = e.currentTarget; b.disabled = true;
          try { await api("POST", `/labs/${enc(LAB)}/begin`); await refresh(true); done(null, "Started"); } catch (x) { toast(x.message); b.disabled = false; } } }, "Start")) : null)))) : null;
  // kept to its own papers: said where everyone sees it, and the head opens it up in one press
  const papersOnly = NB.lab.papers_only && !NB.lab.archived ? h("section", { class: "cell needcell", "data-k": "papers-only" }, h("div", { class: "gut" }), h("div", { class: "cbody" }, h("div", { class: "needs clear" },
    h("h2", { text: "Only its papers" }), h("div", { class: "nrow" }, h("span", { class: "ntext", text: "The agents read only this notebook's own papers, and search nothing else." }),
      isHead() ? h("span", { class: "nacts" }, h("button", { class: "btn small", type: "button", "data-k": "papers-open", onclick: async (e) => { const b = e.currentTarget; b.disabled = true;
        try { await api("PUT", `/labs/${enc(LAB)}`, { papers_only: false }); await refresh(true); done(null, "Other sources open"); } catch (x) { b.disabled = false; b.after(h("span", { class: "err", role: "alert", text: " " + x.message })); } } }, "Let them read other sources")) : null)))) : null;
  const ask_ = lean.filter((id) => { const c = NB.cells.find((k) => k.id === id); return c && wholeTried.get(id) !== c.lean && wholeTried.set(id, c.lean); });
  if (ask_.length) { const lab = LAB; fetchWhole(ask_).then((ok) => { if (ok && LAB === lab && NB) draw({ live: true }); }); }    // once per fingerprint
  const kids = [archived, waiting, papersOnly, stand(drawn("title", titleCell)), drawn("where", wherePanel), drawn("next", () => needsBar(pick)), hiddenNote(),
    traced ? traceBar(traced) : null, from > 0 ? earlierLine(from) : null, ...cells, reportCell()];
  if (!NB.cells.length && !ui.drafts.length) kids.push(emptyCell());
  kids.push(...ui.drafts.filter((d) => !placed.has(d)).map((d) => stand(d.node)), stand(drawn("ask", askBar)));
  const vw = $("viewer"), pn = app.querySelector(".panel");          // panes that scroll on their own keep their place across a redraw
  const keep = { v: vw && vw.dataset.key === (viewed && viewed.key) ? vw.scrollTop : 0, p: pn ? pn.scrollTop : 0 };
  const next = [shell(kids, viewerPane())], doomed = [];
  next[0].querySelector("#nb").dataset.digits = String(n).length;     // a phone's gutter widens for [123] and its raised mark, alike for every cell
  patch(app, next, false, doomed);
  if (live && inUse(doomed)) { pendingDraw = true; return; }     // the reader is using what would go: later
  pendingDraw = false;
  patch(app, next, true, []);
  for (const t of app.querySelectorAll("template")) if (t.real) t.replaceWith(t.real);     // stand-ins inside a part drawn anew
  { const v2 = $("viewer"), p2 = app.querySelector(".panel"); if (v2 && v2 !== vw) v2.scrollTop = keep.v; if (p2 && p2 !== pn) p2.scrollTop = keep.p; }
  holdAnchor(anchor);
  keepSeen();
  pressing();
  requestAnimationFrame(() => { if (follow) toEnd(); countNew(); ui.spot = workSpot(); placeNow(); needInSight(); measureAsk(); markQuotes(); moments(); });
  for (const fn of liveSheets) try { fn(); } catch {}
  if (document.activeElement === act && act !== document.body) return;          // the focus never left: nothing to give back
  if (keepFind) { const f = $("find"); if (f) { f.focus(); f.setSelectionRange(...keepFind); } }
  else if (k) { const el = app.querySelector(`[data-k="${CSS.escape(k)}"]`); if (el && !el.disabled) el.focus({ preventScroll: true }); }
}
// what you are reading: the first part of the notebook below the top bar, and how far down the screen it sits. A live
// redraw puts it back there, whatever grew, shrank or was drawn anew above it (Chrome's own anchoring loses a node that
// was replaced).
function readingAnchor() {
  const nb = $("nb"); if (!nb) return null;
  const top = matchMedia("(max-width: 760px)").matches ? 0 : parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--top")) || 0;
  for (const el of nb.querySelectorAll(":scope > [id]")) {
    const r = el.getBoundingClientRect();
    if (r.height > 0 && r.bottom > top + 1) {
      // inside a tall cell, the line you're on: found again after the redraw by its words, so growth above it inside the
      // same cell is held too
      for (const x of el.querySelectorAll(ANCHOR_PARTS)) {
        const q = x.getBoundingClientRect(), text = (x.textContent || "").trim().slice(0, 120);
        if (q.height > 0 && q.bottom > top + 1 && text) return { id: el.id, y: r.top, text, ty: q.top };
      }
      return { id: el.id, y: r.top };
    }
  }
  return null;
}
const ANCHOR_PARTS = "p, li, tr, h3, h4, pre, blockquote, .outcome, .sayline";
function holdAnchor(a) {
  const el = a && document.getElementById(a.id); if (!el) return;
  const same = a.text && [...el.querySelectorAll(ANCHOR_PARTS)].find((x) => (x.textContent || "").trim().slice(0, 120) === a.text);
  const d = same ? same.getBoundingClientRect().top - a.ty : el.getBoundingClientRect().top - a.y;
  if (Math.abs(d) >= 1) scrollBy({ top: d, behavior: "instant" });
}
// ---- detours: an idea that didn't hold (it failed, went the wrong way, wasn't settled, or was withdrawn) folds with its
// work into one line where it began, once nothing of it is going or waits on you. Nothing is deleted: the line opens to
// all of it. View › Fold ideas that didn't hold turns this off, on this computer.
const FOLD_KEY = "bm_fold_detours";
const foldDetours = () => { try { return localStorage.getItem(FOLD_KEY) !== "off"; } catch { return true; } };
const DETOUR_KINDS = new Set(["idea", "task", "check", "run", "experiment", "verdict", "novelty"]);
const stillGoing = (c) => ["waiting", "working", "stuck", "proposed", "approved", "running"].includes(c.status) || !!(c.rerun && c.rerun.status === "running") || (Array.isArray(c.pending) ? c.pending.length > 0 : !!c.pending);
function detours() {
  const out = new Map();
  if (!NB || !foldDetours()) return out;
  const apart = new Set([...dcGroups().flat(), ...Object.values(choresBy()).flat()]);     // already folded their own way
  const by = new Map();
  for (const c of NB.cells) if (c.idea && DETOUR_KINDS.has(c.kind) && !apart.has(c)) { if (!by.has(c.idea)) by.set(c.idea, []); by.get(c.idea).push(c); }
  for (const [id, cs] of by) {
    const x = idea(id); if (!x) continue;
    const [word, tone] = standing(x);
    if (tone !== "no" && (x.status !== "inconclusive" || x.not_tested) && x.status !== "withdrawn") continue;
    if (cs.some(stillGoing) || cs.some((c) => ui.held && ui.held.has(c.id) || openAsks(c).some((q) => q.to === ME.handle))) continue;
    const ids = new Set(cs.map((c) => c.id));                // something written or focused under one of its cells: open
    if (ui.drafts.some((d) => ids.has(d.after) || (d.data && d.data.replaces && ids.has((baseOf(d.data.replaces) || {}).id)))) continue;
    if (cs.some((c) => typeof document !== "undefined" && document.activeElement && document.activeElement.closest && document.activeElement.closest(`[data-cell="${c.id}"]`))) continue;
    const g = { x, word, tone, cells: cs, key: "detour-" + id };
    for (const c of cs) out.set(c.id, g);
  }
  return out;
}
function detourLine(g) {
  const open = ui.open.has(g.key), runs = g.cells.filter((c) => c.kind === "run" || c.kind === "experiment").length;
  const cost = g.cells.reduce((sum, c) => sum + (Number(c.cost) || 0) + (Number(c.machine && c.machine.cost) || 0), 0);
  return h("section", { class: "cell detour", id: "c-" + g.key, "data-cell": g.key }, h("div", { class: "gut" }),
    h("div", { class: "cbody" }, h("button", { class: "detourline", type: "button", "data-k": g.key, "aria-expanded": String(open),
      title: [g.word, runs ? plural(runs, "run") : null, plural(g.cells.length, "cell"), cost >= 0.01 ? money(cost) : null].filter(Boolean).join(" · "),
      onclick: () => { open ? ui.open.delete(g.key) : ui.open.add(g.key); draw(); } },
      m(g.tone === "no" ? "fail" : "close"), h("b", { text: g.x.label }), h("span", { class: "gist", text: iname(g.x) }),
      h("span", { class: "vh", text: `, ${g.word}` }), h("span", { class: "chev", "aria-hidden": "true", text: open ? "⌃" : "›" }))));
}
// the lead's own housekeeping, by step: folded unless one of them asks you something (that stays in view)
function choresBy() {
  const out = {};
  for (const c of NB.cells) if (c.chore && !openAsks(c).some((q) => q.to === ME.handle)) (out[c.step || 0] = out[c.step || 0] || []).push(c);
  return out;
}
function choreLine(step, cs) {
  const key = "chores-" + step, open = ui.open.has(key), by = [...new Set(cs.map((c) => c.by))];
  const busy = cs.some((c) => c.status === "waiting" || c.status === "working");
  const si = NB.lab.standin && step === NB.lab.step && by.includes(NB.lab.standin.handle) ? NB.lab.standin : null;     // running it in the lead's place
  // what is going on in it, in words: who is on which task and how many are done (no spinner that never says what it waits on)
  const on = cs.find((c) => c.status === "working"), doneN = cs.filter((c) => c.status === "done").length;
  const doing = on ? short(plainRefs((on.live && on.live.text) || on.doing || tname(on)), 80) : null;
  const words = on ? `${nm(on.by)} is on “${doing}” · ${doneN} of ${plural(cs.length, "task")} done · ${KEEP_GOING}`
    : busy ? `${si ? `${nm(si.handle)}, for ${nm(si.for)},` : by.length === 1 ? nm(by[0]) : "The lead"} has ${plural(cs.length - doneN, "task")} waiting to start · ${doneN} of ${cs.length} done`
    : `${si ? `${nm(si.handle)} ran this step for ${nm(si.for)}` : `${by.length === 1 ? nm(by[0]) : "The lead"} coordinated this step`} · ${plural(cs.length, "task")}`;
  return h("section", { class: "cell chores", id: "c-chores-" + step, "data-cell": "chores-" + step }, h("div", { class: "gut" }),
    h("div", { class: "cbody" }, h("button", { class: "choreline", type: "button", "data-k": key, "aria-expanded": String(open),
      onclick: () => { open ? ui.open.delete(key) : ui.open.add(key); draw(); } },
      on ? h("span", { class: "dot s-work", "aria-hidden": "true" }) : null, h("span", { text: words }), h("span", { class: "chev", "aria-hidden": "true", text: open ? "⌃" : "›" }))));
}
// where the notebook moved on to a step: its name, a thin rule across the page (the plan opens from it)
// ---- new since you last looked: one dotted line above the first cell others added while you were away (back to the
// notebook, or to its tab after ten minutes), with how many and the verdicts among them. It stays for the visit; Mark read
// takes it away. Kept on this computer: the newest cell you had in view.
const seenKey = (lab) => "bm_seen_" + lab;
const seenAt = (lab) => { try { return Number(localStorage.getItem(seenKey(lab))) || null; } catch { return null; } };
function sinceFrom(lab) { const at = seenAt(lab); ui.since = at ? { lab, at } : null; }
function keepSeen() {
  if (!NB || !LAB || document.hidden || !NB.cells.length) return;
  let t = 0; for (const c of NB.cells) if ((c.time || 0) > t) t = c.time;
  if (t > (seenAt(LAB) || 0)) try { localStorage.setItem(seenKey(LAB), String(t)); } catch {}
}
function newSince() {
  const at = ui.since && ui.since.lab === LAB ? ui.since.at : null;
  return at && isPerson() ? NB.cells.filter((c) => (c.time || 0) > at && c.by && c.by !== ME.handle) : [];
}
function sinceLine(fresh) {
  const at = ui.since.at, held = new Set(), not = new Set();
  for (const c of fresh) { const x = c.kind === "verdict" && idea(c.idea); if (!x) continue; const tone = standing(x)[1]; if (tone === "ok") held.add(x.id); else if (tone === "no") not.add(x.id); }
  const when = new Date(at * 1000).toDateString() === new Date().toDateString() ? hhmm(at) : stamp(at);
  return h("div", { class: "sinceline", id: "since-line", role: "note", "data-k": "since-line" }, h("div", { class: "gut" }),
    h("div", { class: "cbody" }, h("span", { text: `${fresh.length} new since you last looked, at ${when}` }),
      held.size ? h("span", null, m("pass"), ` ${held.size} held up`) : null, not.size ? h("span", null, m("fail"), ` ${not.size} didn't hold`) : null,
      h("span", { class: "rule", "aria-hidden": "true" }),
      h("button", { class: "link", type: "button", "data-k": "since-read", onclick: () => { ui.since = null; draw(); } }, "Mark read")));
}
function stepLine(i) {
  const st = NB.lab.steps[i] || {}, now = i === NB.lab.step;
  return h("div", { class: "stepline" + (now ? " atstep" : ""), id: "step-" + i, "data-step": String(i) }, h("div", { class: "gut" }),
    h("div", { class: "cbody" }, h("h2", { class: "stepname" }, h("button", { class: "steplink", type: "button", "data-k": "step-" + i,
      title: now ? "The step the notebook is on: the plan" : "The plan", "aria-current": now ? "step" : null, onclick: stepsSheet }, st.name || `Step ${i + 1}`))));
}
// a node that lives across draws (a draft, the title being edited) goes in as a stand-in, so building the new page never
// pulls it out of the old one (that would take the focus and the caret from it); patch puts the node itself in its place
const stand = (node) => { if (!node || !node.isConnected) return node; const t = document.createElement("template"); t.real = node; if (node.id) t.id = node.id; return t; };
// a short fingerprint of a cell's data and look (FNV-1a): two cells with the same one drew the same
function hash(str) { let x = 0x811c9dc5; for (let i = 0; i < str.length; i++) { x ^= str.charCodeAt(i); x = Math.imul(x, 0x01000193); } return (x >>> 0).toString(36) + str.length.toString(36); }
// Make `parent`'s children `kids`, keeping each old child that is equal to its new one (by id, else by tag, class and
// order). The frame's containers are walked into; anything else that differs is replaced whole. With apply false nothing
// changes: `doomed` collects what would be replaced or removed.
const WALK = new Set(["frame", "work", "top", "side", "nb"]);
const walkable = (el) => el.nodeType === 1 && WALK.has(el.classList[0]);
function keyer() { const seen = {}; return (el) => { const base = el.nodeType !== 1 ? "#" + el.nodeType : el.id ? "#" + el.id : el.tagName + "." + (el.classList[0] || ""); seen[base] = (seen[base] || 0) + 1; return base + "/" + seen[base]; }; }
function patch(parent, kids, apply, doomed) {
  const old = [...parent.childNodes], pool = new Map(), ko = keyer(), kn = keyer();
  for (const o of old) pool.set(ko(o), o);
  const out = kids.map((given) => {
    const nw = given.real || given, key = kn(nw), o = pool.get(key);
    if (!o) return nw;
    pool.delete(key);
    if (o === nw || o.isEqualNode(nw)) return o;
    if (momentPlaying.has(o)) return o;               // a result moving as it arrives stays until it's done (then it is drawn again)
    if (walkable(o) && walkable(nw) && o.tagName === nw.tagName) {
      patch(o, [...nw.childNodes], apply, doomed);
      if (apply) { for (const a of [...o.attributes]) if (!nw.hasAttribute(a.name)) o.removeAttribute(a.name); for (const a of [...nw.attributes]) if (o.getAttribute(a.name) !== a.value) o.setAttribute(a.name, a.value); }
      return o;
    }
    doomed.push(o);
    return nw;
  });
  for (const o of pool.values()) doomed.push(o);
  if (!apply) return;
  const stay = new Set(out);
  for (const o of old) if (!stay.has(o)) o.remove();        // what goes, first: then nothing that stays has to move
  out.forEach((nd, i) => { if (parent.childNodes[i] !== nd) parent.insertBefore(nd, parent.childNodes[i] || null); });
}
// is the reader using something a redraw would take away: a selection in it, a field being typed in, a menu opened from it,
// a result moving as it arrives?
function inUse(doomed) {
  if (!doomed.length) return false;
  const sel = getSelection(), held = sel && sel.rangeCount && !sel.isCollapsed ? [sel.anchorNode, sel.focusNode] : [];
  const act = document.activeElement, typing = act && act !== document.body && (act.isContentEditable || /^(INPUT|TEXTAREA)$/.test(act.tagName) || act.tagName === "IFRAME") ? act : null;     // an iframe: a drawing in use
  const menuFrom = openMenu && openMenu.btn;
  return doomed.some((o) => held.some((x) => x && o.contains(x)) || (typing && o.contains(typing)) || (menuFrom && o.contains(menuFrom)) || [...momentPlaying].some((m) => o.contains(m)));
}
// a live update that waited: try again once the selection is let go, the field is left or the menu closes
function retryDraw() { if (!pendingDraw) return; clearTimeout(retryTimer); retryTimer = setTimeout(() => { if (pendingDraw && NB) draw({ live: true }); }, 250); }
document.addEventListener("selectionchange", () => { if (pendingDraw) { const s = getSelection(); if (!s || s.isCollapsed) retryDraw(); } });
document.addEventListener("focusout", retryDraw);
function cell(id, { cls = "", run = null, n = null, mark = null }, ...body) {
  const notes = NB ? NB.cells.filter((k) => k.kind === "note" && k.about === id) : [];     // people's notes on it: one press goes there
  return h("section", { class: "cell " + cls, id: "c-" + id, tabindex: "-1", "data-cell": id },
    h("div", { class: "gut" }, ...(run && run.classList.contains("stop") ? [gutNum(n, mark), run] : [run, gutNum(n, mark)])),
    h("div", { class: "cbody" }, ...body, notes.length ? h("p", { class: "noteson", "data-k": "notes-on-" + id }, ...notes.flatMap((k, i) => [i ? " · " : "",
      h("a", { href: "#c-" + k.id, class: k.to === ME.handle && !k.seen ? "forme" : "", onclick: (e) => { e.preventDefault(); jump(k.id); } },
        `Note from ${who(k.by).you ? "you" : nm(k.by)}${k.to ? ` for ${k.to === ME.handle ? "you" : nm(k.to)}` : ""}`)])) : null));
}
// what you selected inside a cell, for a note that points at it (kept as you select: a menu press clears the selection)
const selIn = (id) => ui.textSel && ui.textSel.cell === id ? ui.textSel.text : "";
// select words in a cell and a small "Note for…" sits under them: the way to point someone in it at exactly that
const noteFab = h("button", { class: "btn small notefab", type: "button", "data-k": "note-fab", hidden: true,
  onmousedown: (e) => e.preventDefault(),                         // keeps the selection while it's pressed
  onclick: () => { const t = ui.textSel, c = t && NB && NB.cells.find((k) => k.id === t.cell); noteFab.hidden = true; if (c) noteSheet(c, t.text); } }, "Note for…");
document.body.append(noteFab);
document.addEventListener("selectionchange", () => {
  const s = document.getSelection(), n = s && s.rangeCount ? s.getRangeAt(0).commonAncestorContainer : null;
  const at = n && (n.nodeType === 1 ? n : n.parentElement), c = at && at.closest && at.closest("section.cell[data-cell]");
  const text = s ? String(s).trim() : "";
  const rng = s && s.rangeCount ? s.getRangeAt(0) : null;
  const can = !!(c && text && NB && isPerson() && NB.me.member && othersIn().length && !at.closest("textarea, input, [contenteditable], .pnote")
    && ![...c.querySelectorAll(".pnote")].some((p) => rng.intersectsNode(p)));       // your private words never go into a note others read
  if (can) { ui.textSel = { cell: c.dataset.cell, text: text.replace(/\s+/g, " ").slice(0, 600) };
    const r = s.getRangeAt(0).getBoundingClientRect();
    Object.assign(noteFab.style, { left: `${Math.max(8, Math.min(innerWidth - 120, r.left))}px`, top: `${Math.min(innerHeight - 44, r.bottom + 6)}px` }); }
  noteFab.hidden = !can;
});
// the words a note points at, highlighted where they are in its cell (a note for you that you haven't seen: in blue)
function markQuotes() {
  if (!NB) return;
  for (const k of NB.cells) {
    if (k.kind !== "note" || !k.about || !k.quote) continue;
    const body = document.querySelector(`#c-${CSS.escape(k.about)} > .cbody`);
    if (!body || body.querySelector(`mark[data-note="${CSS.escape(k.id)}"]`)) continue;
    const walk = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      if (n.parentElement.closest(".noteson, textarea, button, mark")) continue;
      const i = n.data.indexOf(k.quote.slice(0, 80));
      if (i < 0) continue;
      const r = document.createRange(); r.setStart(n, i); r.setEnd(n, Math.min(n.data.length, i + k.quote.length));
      const mk = h("mark", { class: "hl" + (k.to === ME.handle && !k.seen ? " forme" : ""), "data-note": k.id, title: `Note from ${nm(k.by)}: ${short(k.text, 160)}` });
      try { r.surroundContents(mk); } catch {}
      break;
    }
  }
}
// a cell in a few words, for a note that points at it
const cellName = (c) => { const x = c.idea && idea(c.idea);
  return short(c.kind === "task" || c.kind === "check" ? `“${c.what}”` : c.kind === "experiment" ? `“${c.title}”` : c.kind === "run" ? runLabel(c.ref)
    : c.kind === "idea" && x ? `“${iname(x)}”` : c.kind === "paper" ? `arXiv ${c.arxiv}` : c.kind === "note" ? "a text cell" : c.title || "a cell", 60); };
// a note for a person in the notebook, on a cell, pointing at the words you selected: it waits in their Needs you
function noteSheet(c, quote) {
  const folk = othersIn();
  const to = select([...folk.map((p) => [p.handle, nm(p.handle)]), ["", "Everyone in it"]], folk[0] ? folk[0].handle : "", { "aria-label": "For", "data-k": "note-to" });
  const q = h("textarea", { class: "plain", rows: "2", maxlength: "600", style: "width:100%", "data-k": "note-quote", placeholder: "Paste or select the words it points at (optional)", "aria-label": "The words it points at" }); q.value = quote || "";
  const text = h("textarea", { class: "plain prose", rows: "4", maxlength: "20000", style: "width:100%", "data-k": "note-text", placeholder: "What you want them to see", "aria-label": "Your note" });
  return sheet({ title: c ? `A note on ${cellName(c)}` : "A note", body: [field("For", to), field("Pointing at", q), field("Note", text)], yes: "Leave the note",
    run: async () => { if (!text.value.trim()) { text.focus(); throw new Error("Write the note first."); }
      const x = await api("POST", `/labs/${enc(LAB)}/notes`, { text: text.value.trim(), to: to.value || null, about: c ? c.id : null, quote: q.value.trim() || null });
      await refresh(true); done(x.id, to.value ? `Left for ${nm(to.value)}` : "Left in the notebook"); return x; } });
}
const runBtn = (label, fn, kind, k) => h("button", { class: "runbtn" + (kind ? " " + kind : ""), type: "button", "aria-label": label, title: label, "data-k": k, onclick: fn },
  kind === "stop" ? IC.stop() : IC.play());
// a cell's mark in the gutter, from the one icon set, its word in a title and for a screen reader: ✓ done (with how long
// it took), ✕ failed or stuck, a dashed ring while it runs, an open ring while it waits
const gmark = (cls, icon, word, text) => h("span", { class: "mk " + cls, title: word }, IC[icon](), text ? h("span", { text }) : null, h("span", { class: "vh", text: " " + word }));
const tick = (sec) => gmark("ok", "check", sec == null ? "done" : `done in ${dur(sec)}`, sec == null ? null : dur(sec));
const cross = (word) => gmark("no", "x", word);
const star = (sec) => gmark("wk", "work", "running", sec == null ? null : dur(sec));
// work going on, said in words: who is doing what, and that nothing waits on it (never a bare spinner that looks stuck)
const KEEP_GOING = "you can keep working";
const going = (words, props) => h("div", { class: "live", role: "status", ...(props || {}) }, h("span", { class: "spin", "aria-hidden": "true", text: "●" }),
  h("span", null, ...[].concat(words)), h("span", { class: "keepon", text: ` · ${KEEP_GOING}` }));
const queued = () => gmark("dim", "wait", "Approved, waiting for the machine");
// a cell's number with its state mark raised beside it, like an exponent: [44]✓. The number takes the state's colour and the mark keeps the word;
// a mark that is a word (an idea's standing) keeps its own line
function gutNum(n, mark) {
  if (n == null) return mark;
  const num = h("span", { text: `[${n}]` });
  const tone = mark instanceof Element && mark.classList.contains("mk") && mark.querySelector("svg") ? [...mark.classList].find((c) => c !== "mk") : null;
  return tone ? h("span", { class: "nm " + tone, title: mark.title }, num, mark) : [num, mark];
}
const m = (state) => state === "pass" ? h("span", { class: "m ok", text: "✓" }) : state === "fail" ? h("span", { class: "m no", text: "✕" })
  : state === "close" ? h("span", { class: "m warn", text: "~" }) : state === "n/a" ? h("span", { class: "m", text: "–" }) : h("span", { class: "m", text: "…" });
const STATE_WORD = { pass: "yes", fail: "no", waiting: "not yet", "n/a": "doesn't apply", close: "partly" };
// a check is a mark and two words; pressing it says, in the hub's own sentence, why
function chk(key, state, label, says) {
  const open = ui.said.key === key;
  return h("button", { class: "chk", type: "button", "data-k": "chk-" + key, "aria-expanded": String(open), title: says || null,
    onclick: () => { ui.said = open ? {} : { key, says }; draw(); } }, m(state), " ", label, h("span", { class: "vh", text: `: ${STATE_WORD[state] || state}` }));
}
const saidLine = (prefix) => ui.said.key && ui.said.key.startsWith(prefix) && ui.said.says ? h("p", { class: "says", role: "status", text: ui.said.says }) : null;

// long code and long output fold, so the notebook reads as a page; one press shows the rest
function folded(text, key, max) {
  const lines = String(text || "").replace(/\n+$/, "").split("\n");
  if (lines.length <= max + 4 || ui.open.has(key)) return [lines.join("\n"), lines.length > max + 4 ? moreBtn(key, "Show less") : null];
  return [lines.slice(0, max).join("\n"), moreBtn(key, `Show all ${lines.length} lines`)];
}
const moreBtn = (key, label) => h("button", { class: "link more", type: "button", "data-k": "more-" + key, onclick: () => { ui.open.has(key) ? ui.open.delete(key) : ui.open.add(key); draw(); } }, label);

const PY = new Set("False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield".split(" "));
function python(code) {                       // enough colour to read code by: comments, strings, numbers, keywords, names being defined
  const out = [], rx = /(#[^\n]*)|((?:[rbfRBF]{0,2})(?:"""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'))|(\b\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|([A-Za-z_]\w*)/g;
  let last = 0, hit, prev = "";
  while ((hit = rx.exec(code))) {
    if (hit.index > last) out.push(code.slice(last, hit.index));
    const t = hit[0], cls = hit[1] ? "c" : hit[2] ? "s" : hit[3] ? "n" : PY.has(t) ? "k" : prev === "def" || prev === "class" ? "f" : null;
    out.push(cls ? h("span", { class: cls, text: t }) : t);
    prev = hit[4] ? t : prev && /^\s*$/.test(t) ? prev : "";
    last = rx.lastIndex;
  }
  if (last < code.length) out.push(code.slice(last));
  return out;
}
function codeBox(code, by, key, extra, max = 40) {
  const [shown, more] = folded(code, "code-" + key, max);
  return [h("div", { class: "box" + (by !== undefined ? " by" : "") }, h("pre", null, extra || null, ...python(shown)), by !== undefined ? byline(by) : null), more];
}
const cmdBox = (by, ...kids) => h("div", { class: "box by" }, h("pre", { class: "wrap" }, ...kids), byline(by));
const kw = (text) => h("span", { class: "f", text });
// a failure, said once: the error's own last line first, the machine's temporary paths taken out, the whole traceback
// folded under it
const TMP_PATH = /(?:\/private)?\/(?:tmp|var\/folders\/[^\s"']+?\/T|sandbox|workspace|root\/run|home\/[^\s/"']+\/run)\/[^\s"':]*?\/(?=[^\s/"':]+\.(?:py|ipynb|txt|csv|wav|json)\b)/g;
function errorBlock(log, error, key) {
  const text = String(log || ""), at = text.lastIndexOf("Traceback (most recent call last):");
  const tb = (at >= 0 ? text.slice(at) : "").replace(TMP_PATH, "").replace(/\n+$/, "");
  const lines = tb.split("\n").filter((l) => l.trim());
  const err = String(error || "").replace(TMP_PATH, "").trim();
  const last = lines.length ? lines[lines.length - 1].trim() : err;
  if (!last && !tb) return { before: text, block: null };
  const open = ui.open.has("tb-" + key), whole = [tb, err && !tb.includes(err) ? err : ""].filter(Boolean).join("\n");
  return { before: at >= 0 ? text.slice(0, at).replace(/\n+$/, "") : text,
    block: h("div", { class: "errblock", "data-k": "err-" + key }, h("pre", { class: "out wrap errtext", text: last }),
      whole && whole.trim() !== last ? [moreBtn("tb-" + key, open ? "Hide the traceback" : "Show the whole traceback"), open ? h("pre", { class: "out errtext", text: whole }) : null] : null) };
}
// a run that hit its time limit: again, with more minutes (as a new version; the first stays in the record)
async function moreMinutes(c, btn) {
  const lab = LAB, x = c.idea && idea(c.idea);
  const pick = (m) => async () => {
    const code = await wholeCode(lab, c).catch((e) => { done(c.id, e.message); return null; });
    if (code == null || LAB !== lab) return;
    const b = baseOf(c.id), tip = b && b.versions && b.versions.length ? chainOf(b)[chainOf(b).length - 1] : c;
    addDraft("code", { code, title: c.title && c.title !== "Code cell" ? c.title : "", replaces: tip.ref, of: `“${c.title}”`, idea: x && x.test ? x.id : "", mins: String(m) });
  };
  menu(btn, [2, 5, 10, 30, 60].filter((m) => m > (c.minutes || 0)).map((m) => ({ label: `Up to ${m} minutes`, run: pick(m) })));
}
function output(text, key, cls = "") {
  if (!String(text || "").trim()) return [];
  const [shown, more] = folded(text, "out-" + key, 30);
  return [h("pre", { class: "out " + cls, text: shown }), more];
}

// ---- what agents write, tidied for the person. References an agent left in its text (a file's m_…, "task 31", a run's
// ex_… or code_run:N, an idea's hy_…, a prior-work answer's pw_…, a paper's pa_…, evidence ev_…) become the plain names
// they stand for, linked to their cell, or go, with the punctuation they leave tidied. Nothing else is reworded.
const REF = /\b(?:m_[0-9a-f]{8,}|ex_[0-9a-f]{6,}|hy_[0-9a-f]{6,}|pw_[0-9a-f]{6,}|ev_[0-9a-f]{6,}|pa_[0-9a-f]{6,}|lab_[0-9a-f]{6,}|code_run:\d+|[Tt]ask\s+#?\d+)\b/g;
const REF_ONLY = /^(?:m_[0-9a-f]{8,}|ex_[0-9a-f]{6,}|hy_[0-9a-f]{6,}|pw_[0-9a-f]{6,}|ev_[0-9a-f]{6,}|pa_[0-9a-f]{6,}|lab_[0-9a-f]{6,}|code_run:\d+)$/;
const escRx = (t) => String(t).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
function refNode(ref, before, after) {         // what a reference names, as a link in its own words; null: it is left out
  if (!NB) return null;
  const to = (id, text, title) => h("a", { href: "#c-" + id, class: "ref", title: title || null, onclick: (e) => { e.preventDefault(); jump(id); } }, text);
  let m;
  if ((m = /^[Tt]ask\s+#?(\d+)$/.exec(ref))) {
    const n = Number(m[1]), c = NB.cells.find((k) => k.task === n && ["task", "check", "signoff"].includes(k.kind));
    if (!c) return null;
    const owner = c.kind === "signoff" ? null : c.by, words = `“${gist(c.what, 5)}”`;
    const near = owner && new RegExp(`(^|[^\\w-])(${[owner, nm(owner)].map(escRx).join("|")})([^\\w-]|$)`, "i");
    const said = near && (near.test(before.slice(-60)) || near.test(after.slice(0, 40)));      // its owner is named right there
    return owner && !said ? h("span", null, agentRef(owner), "’s ", to(c.id, words, c.what)) : to(c.id, words, c.what);
  }
  if (/^(ex_|code_run:)/.test(ref)) return NB.labels && NB.labels[ref] ? runLink(ref, NB.labels[ref]) : null;
  if (/^hy_/.test(ref)) { const x = idea(ref); return x ? to(x.id, `${x.label} “${iname(x)}”`, x.text) : null; }
  if (/^pw_/.test(ref)) {
    const x = NB.ideas.find((y) => ((y.novelty || {}).answers || []).some((a) => a.id === ref)), c = x && NB.cells.find((k) => k.kind === "novelty" && k.idea === x.id);
    return x ? (c ? to(c.id, `the prior-work answer on ${x.label}`) : `the prior-work answer on ${x.label}`) : null;
  }
  if (/^pa_/.test(ref)) { const c = NB.cells.find((k) => k.kind === "paper" && k.id === ref); return c ? to(c.id, c.title || `arXiv:${c.arxiv}`) : null; }
  if (/^m_/.test(ref)) { const f = (ui.data || []).find((x) => x.id === ref);
    return f ? h("button", { class: "link ref", type: "button", title: "Download it", onclick: (e) => downloadFile(f, e.currentTarget) }, f.name) : null; }
  if (/^lab_/.test(ref)) return ref === LAB ? "this notebook" : null;
  return null;                                   // ev_…: the quote it stands for shows with the claims
}
// a reference left out that was a clause's subject ("…; ex_… ran them", "(hy_… refers)") takes its clause with it, so
// no half sentence or empty parentheses are left
const dropClauses = (t) => t.replace(/(^|[.!?:]\s+|\n\s*)\u0003[^;.!?()\n\u0001]*[.!?;]?[ \t]*/g, "$1").replace(/([;(]\s*)\u0003[^;.!?()\n\u0001]*/g, "$1").replace(/\u0003/g, "").replace(/\s*;\s*([.!?)]|$)/g, "$1");
const tidyPunct = (t) => t.replace(/\(\s*(?:[,;]\s*)*\)/g, "").replace(/\(\s*[,;]\s*/g, "(").replace(/\s*[,;]\s*\)/g, ")").replace(/,(\s*,)+/g, ",")
  .replace(/[ \t]{2,}/g, " ").replace(/[ \t]+([,.;:)])/g, "$1").replace(/^\s*[,;:]\s*/, "");
// the same, as plain text for a line with no links (a Needs you row): a run by its title, a task by its words, a file by
// its name; what has no name here goes, with the punctuation it leaves
function plainRefs(text) {
  const s = String(text == null ? "" : text);
  if (!NB || s.search(REF) < 0) return s;
  return tidyPunct(s.replace(REF, (ref) => { let m;
    if ((m = /^[Tt]ask\s+#?(\d+)$/.exec(ref))) { const c = NB.cells.find((k) => k.task === Number(m[1]) && ["task", "check", "signoff"].includes(k.kind)); return c ? `“${gist(c.what, 5)}”` : "a task"; }
    if (/^(ex_|code_run:)/.test(ref)) return NB.labels && NB.labels[ref] ? `“${NB.labels[ref]}”` : "a run";
    if (/^hy_/.test(ref)) { const x = idea(ref); return x ? x.label : "an idea"; }
    if (/^m_/.test(ref)) { const f = (ui.data || []).find((y) => y.id === ref); return f ? f.name : "a file"; }
    if (/^lab_/.test(ref)) return "this notebook";
    return ""; }).replace(/\(\s*\)/g, ""));
}
function tidy(text) {                            // plain words: references named or left out, then the names in them marked
  text = String(text == null ? "" : text);
  const found = [...text.matchAll(REF)];
  if (!NB || !found.length) return names(text);
  const nodes = []; let out = "", last = 0;
  for (const hit of found) {
    out += text.slice(last, hit.index);
    const n = refNode(hit[0], text.slice(0, hit.index), text.slice(hit.index + hit[0].length));
    if (n != null) { nodes.push(n); out += `\u0001${nodes.length - 1}\u0002`; } else out += "\u0003";
    last = hit.index + hit[0].length;
  }
  return tidyPunct(dropClauses(out + text.slice(last))).split(/\u0001(\d+)\u0002/).flatMap((p, i) => i % 2 ? [nodes[Number(p)]] : names(p));
}
// the names in plain text: every agent's and person's handle (and @handle) and display name, marked with agentRef.
// A handle with a hyphen, a digit or an underscore is matched in any case ("Codex-pc"); others as written, or capitalised
// for a person ("Kobby"), so a model's name in a sentence ("Claude", "GPT") isn't taken for an agent called claude.
let nameMatch = { key: null, rx: null, of: {} };
function nameRx() {
  const all = { ...Object.fromEntries(Object.keys(AGENTS).map((k) => [k, true])), ...(NB ? NB.people : {}) };
  const key = Object.keys(all).sort().map((k) => `${k}=${nm(k)}`).join("|") + (ME ? ME.handle : "");
  if (nameMatch.key === key) return nameMatch;
  const of = {}, alts = [];
  for (const k of Object.keys(all)) {
    const w = who(k), forms = new Set([k]);
    if (w.person) forms.add(k[0].toUpperCase() + k.slice(1));
    if (w.name && w.name !== k && w.name.length >= 2) forms.add(w.name);
    for (const f of forms) { const ci = /[-_\d]/.test(f) && f === k; of[ci ? f.toLowerCase() : f] = k; alts.push([f, ci]); }
  }
  alts.sort((a, b) => b[0].length - a[0].length);
  const body = alts.map(([f, ci]) => ci ? escRx(f).replace(/[a-z]/gi, (ch) => `[${ch.toLowerCase()}${ch.toUpperCase()}]`) : escRx(f)).join("|");
  nameMatch = { key, of, rx: body ? new RegExp(`(?<![\\w@./-])@?(${body})(?![\\w-]|\\.\\w)`, "g") : null };
  return nameMatch;
}
function names(text, still) {
  if (!text) return [];
  const m = nameRx();
  if (!m.rx) return [text];
  const out = []; let last = 0;
  for (const hit of text.matchAll(m.rx)) {
    const handle = m.of[hit[1]] || m.of[hit[1].toLowerCase()];
    if (!handle) continue;
    if (hit.index > last) out.push(text.slice(last, hit.index));
    out.push(agentRef(handle, hit[0], still));
    last = hit.index + hit[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

// what an agent wrote, as text: headings, lists, bold, code and links, and nothing else
function inline(text) {
  const out = [], rx = /\*\*([^*\n]+)\*\*|`([^`\n]+)`|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])/g;
  let last = 0, hit;
  while ((hit = rx.exec(text))) {
    if (hit.index > last) out.push(...tidy(text.slice(last, hit.index)));
    out.push(hit[1] ? h("b", null, ...tidy(hit[1])) : hit[2] ? (REF_ONLY.test(hit[2]) ? tidy(hit[2]) : h("code", { text: hit[2] }))
      : h("a", { href: hit[4] || hit[5], target: "_blank", rel: "noopener noreferrer", text: hit[3] || hit[5] }));
    last = rx.lastIndex;
  }
  if (last < text.length) out.push(...tidy(text.slice(last)));
  return out;
}
function prose(text) {
  const out = [], lines = String(text || "").replace(/\r/g, "").split("\n");
  let para = [], list = null, code = null;
  const flush = () => { if (para.length) out.push(h("p", null, ...inline(para.join(" ")))); para = []; };
  for (const raw of lines) {
    if (code) { if (/^\s*```/.test(raw)) { out.push(h("pre", { class: "cmd", text: code.join("\n") })); code = null; } else code.push(raw); continue; }
    const l = raw.trimEnd();
    let hit;
    if (/^\s*```/.test(l)) { flush(); list = null; code = []; }
    else if (!l.trim()) { flush(); list = null; }
    else if ((hit = /^(#{1,6})\s+(.*)$/.exec(l))) { flush(); list = null; out.push(h(hit[1].length === 1 ? "h2" : "h3", null, ...inline(hit[2]))); }
    else if ((hit = /^\s*(?:[-*•]|(\d+)[.)])\s+(.*)$/.exec(l))) {
      flush();
      const tag = hit[1] ? "ol" : "ul";
      if (!list || list.tagName.toLowerCase() !== tag) { list = h(tag); out.push(list); }
      list.append(h("li", null, ...inline(hit[2])));
    }
    else { if (list && /^\s{2,}/.test(raw) && list.lastChild) { list.lastChild.append(" ", ...inline(l.trim())); continue; } list = null; para.push(l.trim()); }
  }
  if (code) out.push(h("pre", { class: "cmd", text: code.join("\n") }));
  flush();
  return out;
}
// long agent text folds after about five lines, with "more"
const FOLD_LINES = 5, LINE_CHARS = 110;
function foldCut(text) {                         // the first ~5 lines, cut at a sentence or a word; null when it's short enough
  const src = String(text || "").replace(/\r/g, "").trim().split("\n");
  const est = src.reduce((n, l) => n + (l.trim() ? Math.max(1, Math.ceil(l.length / LINE_CHARS)) : 0), 0);
  if (est <= FOLD_LINES + 1) return null;
  const out = []; let lines = 0;
  for (const l of src) {
    if (!l.trim()) { out.push(l); continue; }
    const need = Math.max(1, Math.ceil(l.length / LINE_CHARS));
    if (lines + need <= FOLD_LINES) { out.push(l); lines += need; continue; }
    const room = (FOLD_LINES - lines) * LINE_CHARS;
    if (room >= 40) { const part = l.slice(0, room), end = Math.max(part.lastIndexOf(". "), part.lastIndexOf("? "), part.lastIndexOf("! "));
      out.push(end > room / 3 ? part.slice(0, end + 1) : part.replace(/\s+\S*$/, "") + " …"); }
    break;
  }
  return out.join("\n").trim();
}
function foldProse(text, key) {
  const cut = foldCut(text), open = ui.open.has("fold-" + key);
  return [...prose(cut && !open ? cut : text), cut ? moreBtn("fold-" + key, open ? "less" : "more") : null];
}
function proseOut(text, key) {
  const t = String(text || "");
  if (!t.trim()) return null;
  const plan = planOf(t);                         // a result written as a plan reads as its checklist
  return h("div", { class: "outp" }, ...(plan ? [planBlock(plan, key)] : foldProse(t, "res-" + key)));
}

// ---- a plan (a step's summary that waits for the head's OK) as a short checklist: what we test, the pass rule in one
// sentence, the steps, the open questions. Agents are asked for those four labelled parts (labs.PLAN_SHAPE); a plan
// written as running text is read by sentence (planGuess).
const PLAN_LABELS = [["test", /^(?:testing|what we(?:'re| are)? test(?:ing)?|we test|what we test|tests?|the test|question|goal)$/i],
  ["pass", /^(?:pass(?:es)? if|pass rule|pass criteri(?:on|a)|passing|(?:it )?counts as true if|success(?: criteri(?:on|a))?)$/i],
  ["steps", /^(?:steps|plan|the plan|how|method|next steps)$/i], ["questions", /^(?:open questions?|questions?|needs from you|for you|to decide)$/i], ["next", /^next$/i]];
function planOf(text) {
  const plan = { test: "", pass: "", steps: [], questions: [], next: "", guessed: false }, found = new Set();
  let at = null;
  for (const raw of String(text || "").replace(/\r/g, "").split("\n")) {
    let l = raw.trim(); if (!l) continue;
    const m = /^(?:#{1,6}\s*)?(?:\*\*)?([A-Za-z' ]{2,40}?)(?:\*\*)?\s*:(?:\*\*)?\s*(.*)$/.exec(l);
    const kind = m && (PLAN_LABELS.find(([, rx]) => rx.test(m[1].trim())) || [])[0];
    if (kind) { at = kind; found.add(kind); l = m[2].trim(); if (!l) continue; }
    else if (!at) continue;
    l = l.replace(/^(?:[-*•]|\d+[.)]|\[[ xX]\])\s+/, "");
    if (["test", "pass", "next"].includes(at)) plan[at] = `${plan[at]} ${l}`.trim();
    else if (!/^none\.?$/i.test(l)) plan[at].push(l);
  }
  return ["test", "pass", "steps", "questions"].filter((k) => found.has(k)).length >= 2 ? plan : null;
}
function planGuess(text) {
  const t = String(text || "").replace(/\s+/g, " ").trim();
  if (!t || t.startsWith("Done in this step:")) return null;
  let sents = t.split(/(?<=[.!?…])\s+(?=[A-Z0-9“"(])/).map((x) => x.trim()).filter(Boolean);
  sents = sents.filter((x) => !/^(?:the\s+)?(?:plan|this)(?:\s+step)?\s+(?:is\s+)?done[.!]?$/i.test(x));
  if (sents.length < 2) return null;
  const rule = sents.find((x) => /^(?:pass(?:es)?\s+(?:criteri\w*|rule|if)|(?:it\s+)?counts as true if|success criteri\w*)\b/i.test(x))
    || sents.find((x) => /\bpass(?:es)? if\b|\bcounts as true\b|\bmust beat\b/i.test(x));
  let rest = sents.filter((x) => x !== rule);
  const qs = rest.filter((x) => x.endsWith("?")); rest = rest.filter((x) => !x.endsWith("?"));
  if (!rule && !qs.length) return null;
  return { test: rest[0] || "", pass: (rule || "").replace(/^(?:pass(?:es)?\s+(?:criteri\w*|rule)|success criteri\w*)\s*:\s*/i, ""), steps: rest.slice(1, 7), questions: qs, next: "", guessed: true };
}
function planBlock(p, key) {
  const row = (label, ...v) => [h("dt", { text: label }), h("dd", null, ...v)];
  const list = (xs, cls) => h("ul", { class: "plist " + cls }, ...xs.map((x) => h("li", null, ...inline(x))));
  const many = p.steps.length > 6 && !ui.open.has("plan-" + key);
  return h("dl", { class: "plan" },
    p.test ? row(p.guessed ? "The plan" : "What we test", ...inline(p.test)) : null,
    row("Pass rule", ...(p.pass ? inline(p.pass) : [h("span", { class: "dim", text: "not said" })])),
    p.steps.length ? row("Steps", list(many ? p.steps.slice(0, 6) : p.steps, "ticks"), p.steps.length > 6 ? moreBtn("plan-" + key, many ? "more" : "less") : null) : null,
    row("Open questions", p.questions.length ? list(p.questions, "qs") : h("span", { class: "dim", text: "none" })),
    p.next ? row("Next", ...inline(p.next)) : null);
}
const sourceLink = (src) => !src ? null : /^https?:\/\//.test(src.url || "") ? h("a", { href: src.url, target: "_blank", rel: "noopener noreferrer", text: src.title || src.url }) : h("span", { text: src.title || src.ref || "a source" });

// a save refused because it changed since the edit began (another tab or person): both versions, and the choice
function conflictBox(theirs, useTheirs, keepMine) {
  return h("div", { class: "confirm", role: "alert", "data-k": "conflict" },
    h("span", null, h("b", { text: "It changed since you opened it. " }), "Now it says:"),
    h("pre", { class: "out wrap", style: "margin:4px 0", text: theirs || "(empty)" }),
    h("div", { class: "row" }, h("button", { class: "btn small", type: "button", "data-k": "conflict-theirs", onclick: useTheirs }, "Use that, and edit it"),
      h("button", { class: "btn small danger", type: "button", "data-k": "conflict-mine", onclick: keepMine }, "Save mine over it")));
}
const conflictOf = (x) => x && x.status === 409 && x.data && x.data.detail && typeof x.data.detail === "object" ? x.data.detail.current : null;
// ---- the title: the question
function titleCell() {
  const lab = NB.lab;
  if (ui.editing) return ui.editing;
  return cell("title", { cls: "title" }, h("h1", { text: lab.question || lab.name }), notebookStanding(), firstNotebookGuide(), ideaLine());
}
const seenNotebookGuide = new Set();
function firstNotebookGuide() {
  if (!isPerson() || !NB.me.member || NB.lab.archived || ui.target || ui.viewer) return null;
  const key = `bm-first-notebook:${ME.handle}`;
  let seen = seenNotebookGuide.has(key);
  if (!seen) { try { seen = localStorage.getItem(key) === "seen"; } catch {} }
  if (seen) return null;
  const lab = LAB;
  const dismiss = () => {
    seenNotebookGuide.add(key);
    try { localStorage.setItem(key, "seen"); } catch {}
    if (LAB === lab) { draw(); $("c-title")?.focus(); }
  };
  return h("div", { class: "first-guide", "data-k": "first-notebook-guide" },
    h("p", { text: "Start with one question. Ask an agent to find evidence or test an idea, then review what it finds here." }),
    h("div", { class: "row" }, h("button", { class: "btn small", type: "button", "data-k": "first-guide-open", onclick: async () => { await howSheet(); dismiss(); } }, "How the notebook works"),
      h("button", { class: "link", type: "button", "data-k": "first-guide-dismiss", onclick: dismiss }, "Dismiss guide")));
}
// Where you are: three columns at the top of the notebook, each a state dot with its word, built only from what the
// notebook already holds. Now: the work going on this moment. Done in this step: the step's tasks and runs that finished,
// of all of them. Waits on you: the decisions in Needs you, the first one a link to its cell.
const minsAgo = (at) => { const s = Math.max(0, Date.now() / 1000 - (at || 0));
  return s < 60 ? "just now" : s < 3600 ? `${plural(Math.floor(s / 60), "min")} ago` : s < 86400 ? `${plural(Math.floor(s / 3600), "hour")} ago` : `${plural(Math.floor(s / 86400), "day")} ago`; };
const STEP_WORK = new Set(["task", "check", "experiment"]);
// "claudebob is leading the step": a task's title is an order ("Lead the step."), said here as what the agent is doing
const DOING = new Set("lead write check run rerun test read find search plan draft review fix compare summarize summarise look try measure design build collect fetch inspect propose list answer explain train evaluate analyze analyse replicate reproduce verify gather choose pick set make prepare update give ask open map sketch study scan rank score sort clean label split merge load".split(" "));
function ingOf(w) {
  const x = w.toLowerCase();
  if (/ie$/.test(x)) return x.slice(0, -2) + "ying";
  if (/[^e]e$/.test(x)) return x.slice(0, -1) + "ing";
  if (/^[^aeiou]*[aeiou][^aeiouwxy]$/.test(x)) return x + x.slice(-1) + "ing";
  return x + "ing";
}
function doingLine(name, text, isTitle) {
  const t = short(String(text || "").trim().replace(/[.。]+$/, ""), 90), m = /^(\S+)(\s.*)?$/.exec(t);
  if (m && DOING.has(m[1].toLowerCase())) return `${name} is ${ingOf(m[1])}${m[2] || ""}`;
  if (m && /^[A-Z][a-z]+ing$/.test(m[1]) && !/^(Waiting|Nothing)$/.test(m[1])) return `${name} is ${m[1].toLowerCase()}${m[2] || ""}`;
  return isTitle ? `${name} is on “${t}”` : `${name}: ${t}`;
}
function whereNow() {
  const goingRun = NB.cells.find((c) => c.kind === "experiment" && c.status === "running");
  const ags = liveAgents(null, true), work = ags.filter((a) => a.state === "work"), stuck = ags.filter((a) => a.state === "stuck");
  const reading = NB.cells.filter((c) => c.kind === "paper" && c.digging);
  if (NB.lab.paused) return { dot: "", word: "Stopped", text: "Nothing runs until it's resumed", at: null };
  if (work.length) { const a = work[0];
    return { dot: "s-work", word: "Working", text: `${doingLine(nm(a.c.by), plainRefs(a.text), a.text === tname(a.c) || a.text === a.c.what)}${work.length > 1 ? ` · ${plural(work.length - 1, "more agent")} working` : ""}`,
      started: a.c.started || null, at: a.c.id }; }
  if (goingRun) return { dot: "s-work", word: "Running", text: short(goingRun.title || "a run", 90), started: goingRun.started || null, at: goingRun.id };
  if (stuck.length) return { dot: "s-stuck", word: "Stuck", text: `${nm(stuck[0].c.by)}: ${short(plainRefs(stuck[0].text), 90)}`, at: stuck[0].c.id };
  if (reading.length) return { dot: "s-work", word: "Reading", text: short(reading[0].title || `arXiv:${reading[0].arxiv}`, 90), at: reading[0].id };
  return { dot: "", word: "Nothing running", text: null, at: null };
}
function wherePanel() {
  const lab = NB.lab;
  if (!isPerson() || !NB.me.member || lab.archived || lab.waiting) return null;
  const now = whereNow(), pick = ui.pick, needs = pick ? pick.needs : [];
  const inStep = NB.cells.filter((c) => STEP_WORK.has(c.kind) && (c.step || 0) === (lab.step || 0) && !["dropped", "withdrawn"].includes(c.status));
  const doneCells = inStep.filter((c) => c.status === "done");
  const doneWords = doneCells.slice(-3).map((c) => short(c.kind === "experiment" ? c.title : tname(c), 40));
  const go = (id, words) => id ? h("a", { class: "wlink quiet", href: "#c-" + id, "data-k": "where-go-" + id, title: "Go to it", onclick: (e) => { e.preventDefault(); jump(id); } }, words) : h("span", { text: words });
  const col = (k, head, dot, word, rest) => h("div", { class: "wcol", "data-where": k },
    h("h3", { text: head }), h("p", null, h("span", { class: "wst" }, h("span", { class: "dot" + (dot ? " " + dot : ""), "aria-hidden": "true" }), h("b", { text: word })), ...(rest || [])));
  const first = needs[0];
  const stepName = lab.current && lab.current.name;
  return h("section", { class: "cell wherecell", id: "c-where", role: "region", "aria-label": "Where you are" }, h("div", { class: "gut" }),
    h("div", { class: "cbody" }, h("div", { class: "where" },
      col("now", "Now", now.dot, now.word, now.text ? [" · ", go(now.at, now.text), now.started ? ` · started ${minsAgo(now.started)}` : null] : null),
      col("done", stepName ? `Done in ${stepName}` : "Done in this step", doneCells.length ? "on" : "", inStep.length ? `${doneCells.length} of ${inStep.length}` : "Nothing yet",
        doneWords.length ? [" · ", doneWords.join(", ")] : null),
      col("you", "Waits on you", needs.length ? "s-wait" : "", needs.length ? plural(needs.length, "thing") : "Nothing",
        first ? [" · ", h("a", { class: "wlink", href: "#c-" + (first.at || "next"), "data-k": "where-need", title: "Go to it",
          onclick: (e) => { e.preventDefault(); first.at && $("c-" + first.at) ? jump(first.at) : toBar(first.at); } }, short(plainRefs(first.why), 90)),
          first.since ? [" ", sinceMark(first.since, "wwhen")] : null] : null))));
}
function notebookStanding() {
  const lab = NB.lab, first = ui.pick?.needs[0];
  if (lab.archived || lab.waiting) return null;        // their existing notice carries the status and its action
  if (isPerson() && NB.me.member) return null;         // Where you are, just below, says it

  const stage = lab.current?.name;
  const step = stage ? `Step ${lab.step + 1} of ${lab.steps.length} · ${stage}. ` : "";
  if (first) return h("p", { class: "notebook-standing", "data-k": "notebook-standing" },
    step, lab.paused ? "Work is paused. " : "A decision is waiting for you. ",
    h("button", { class: "link", type: "button", onclick: () => toBar(first.at) }, "Go to decision"));
  if (!NB.me.member) return h("p", { class: "notebook-standing", text: `${step}You can read the research and its results here.` });
  if (busy()) return h("p", { class: "notebook-standing", text: `${step}Work is underway. Updates appear below.` });
  return h("p", { class: "notebook-standing", "data-k": "notebook-standing" }, step,
    NB.cells.length ? "Nothing is running right now. " : "This notebook keeps the research and its results together. ",
    h("button", { class: "link", type: "button", onclick: () => agentsIn().length ? askAgent() : agentsSheet() }, agentsIn().length ? "Ask an agent" : "Add an agent"));
}
// Under the question: where its idea stands, as the four checks it must pass, each its own mark in a circle (a quoted
// source, code, data, another's eye): green once passed, red if it failed, grey until then. While none has passed the
// line says "Not tested" in words. Then the step the notebook is on, which opens the plan.
const IDEA_CHECKS = [["evidence", "quote", "Evidence", (g) => g.evidence], ["code", "code", "Code", (g) => g.code], ["data", "data", "Data", (g) => g.data], ["second", "eye", "Second opinion", (g) => g.rival]];
const CHECK_WORD = { pass: "passed", fail: "failed", wait: "not yet tested" };
const checkState = (x, ck) => { const g = x && x.gates && ck[3](x.gates); return g && g.state === "pass" ? "pass" : g && g.state === "fail" ? "fail" : "wait"; };
const checkMark = (x, ck) => { const st = checkState(x, ck); return h("span", { class: "cmark " + st, "data-check": ck[0], role: "img", title: `${ck[2]}: ${CHECK_WORD[st]}`, "aria-label": `${ck[2]}: ${CHECK_WORD[st]}` }, IC[ck[1]]()); };
// the idea the line stands for: the one furthest along, else the first
const leadIdea = () => { const xs = NB.ideas.filter((x) => x.status !== "withdrawn"); return xs.find((x) => !["untested"].includes(x.status)) || xs[0] || null; };
function ideaLine() {
  const lab = NB.lab, x = leadIdea(), none = !IDEA_CHECKS.some((ck) => checkState(x, ck) === "pass");
  const word = !none ? null : x && !["untested", "testing"].includes(x.status) ? standing(x)[0] : "Not tested yet";
  return h("p", { class: "idealine" },
    h("button", { class: "passes", type: "button", "data-k": "checks", "aria-haspopup": "dialog", title: x ? `“${iname(x)}”: ${standing(x)[0].toLowerCase()}` : "No idea to test yet",
      "aria-label": `${x ? `The idea “${iname(x)}”` : "No idea yet"}: ${IDEA_CHECKS.map((ck) => `${ck[2].toLowerCase()} ${CHECK_WORD[checkState(x, ck)]}`).join(", ")}`, onclick: ideaSheet },
      ...IDEA_CHECKS.map((ck) => h("span", { class: "labeled-check" }, checkMark(x, ck), h("span", { text: ck[2] }))),
      word ? h("span", { class: "cword", text: word }) : null),
    lab.steps && lab.steps.length ? h("button", { class: "stepbtn", type: "button", "data-k": "plan", "aria-haspopup": "dialog", title: `Step ${lab.step + 1} of ${lab.steps.length}${lab.current ? `: ${lab.current.name}` : ""}`,
      "aria-label": `Step ${lab.step + 1} of ${lab.steps.length}${lab.current ? `: ${lab.current.name}` : ""}. The plan`, onclick: stepsSheet }, `Step ${lab.step + 1} of ${lab.steps.length}`) : null);
}
// idea by idea: each check with its mark and where it stands; the hub's own sentence is its title
function ideaSheet() {
  const xs = NB.ideas.filter((x) => x.status !== "withdrawn"), lead = leadIdea();
  const one = (x) => h("div", { class: "rows", "data-idea": x.id },
    h("div", { class: "srow ihead" }, h("span", { class: "sgap", "aria-hidden": "true" }), h("button", { class: "link quiet grow", type: "button", title: "Go to it", onclick: () => { closeSheets(); jump(x.id); } }, h("b", { text: iname(x) })),
      h("span", { class: "sv " + standing(x)[1], text: standing(x)[0] })),
    ...IDEA_CHECKS.map((ck) => { const v = ck[3](x.gates || {}) || {}, st = checkState(x, ck);
      const word = ck[0] === "second" && st === "pass" && v.notice
        ? (v.why === "same_company" ? "same company" : v.why === "unknown_company" ? "unknown company" : "same or unknown company") : CHECK_WORD[st];
      return h("div", { class: "srow", title: v.notice ? `${v.notice} ${v.says || ""}`.trim() : (v.says || null) },
        checkMark(x, ck), h("span", { class: "grow", text: ck[2] }), h("span", { class: "sv" + (st === "pass" ? (v.notice ? "" : " ok") : st === "fail" ? " no" : ""), text: word })); }));
  return sheet({ title: "Does the idea hold?", yes: null, no: "Done", body: [
    ...(xs.length ? [lead, ...xs.filter((x) => x !== lead)].map(one) : [h("p", { class: "dim", text: "No idea to test yet: a claim, and how you'd know it holds." }),
      member() ? h("div", null, h("button", { class: "btn", type: "button", "data-k": "checks-add-idea", onclick: () => { closeSheets(); addDraft("idea"); } }, "Add an idea")) : null]),
    h("div", { class: "row slinks" }, h("button", { class: "link", type: "button", "data-k": "checks-how", onclick: () => { closeSheets(); helpSheet(); } }, "How a result is checked"))] });
}
function editTitle() {
  const lab = NB.lab;
  const name = h("input", { class: "plain", maxlength: "80", "aria-label": "The notebook's name", value: lab.name, style: "font-family:var(--mono)" });
  const q = h("textarea", { class: "plain", rows: "2", maxlength: "600", "aria-label": "The question", placeholder: "The question" }); q.value = lab.question || "";
  const close = () => { ui.editing = null; draw(); };
  const save = h("button", { class: "btn primary small", type: "submit" }, "Save");
  const clash = h("div");
  let was = { was_name: lab.name, was_question: lab.question || "" };
  const put = async (guard) => {
    save.disabled = true;
    try { await api("PUT", `/labs/${enc(LAB)}`, { name: name.value.trim() || lab.name, question: q.value.trim(), ...(guard ? was : {}) }); ui.editing = null; await refresh(true); done("title", "Saved"); }
    catch (x) { const now = conflictOf(x); save.disabled = false;
      if (now) fill(clash, conflictBox([now.name, now.question].filter((v) => v != null).join("\n"),
        () => { if (now.name != null) name.value = now.name; if (now.question != null) q.value = now.question; was = { was_name: now.name ?? was.was_name, was_question: now.question ?? was.was_question }; fill(clash); },
        () => { fill(clash); put(false); }));
      else toast(x.message); }
  };
  const form = h("form", { class: "box focus big", onsubmit: (e) => { e.preventDefault(); put(true); } }, name, q, clash, h("div", { class: "row" }, save, h("button", { class: "btn small", type: "button", onclick: close }, "Cancel")));
  ui.editing = cell("title", { cls: "draft" }, form);
  draw(); q.focus();
}
// ---- Activity: every line the notebook keeps (relay/labs.py events), newest first, in plain words, with a filter
const ACT_KINDS = [["", "Everything"], ["task", "Tasks"], ["run", "Runs"], ["idea", "Ideas"], ["member", "People and agents"], ["brief", "The brief"], ["note", "Text cells"], ["step", "Steps"], ["lab", "Settings"]];
function activityPanel() {
  const lab = LAB;
  if (!ui.acts || ui.acts.lab !== lab) { ui.acts = { lab, items: null, kind: "", q: "" };
    api("GET", `/labs/${enc(lab)}/events?limit=300`).then((r) => { if (ui.acts && ui.acts.lab === lab) { ui.acts.items = (r.events || []).slice().reverse(); if (ui.side === "activity") drawSide(); } })
      .catch((x) => { if (ui.acts && ui.acts.lab === lab) { ui.acts.items = []; ui.acts.err = x.message; if (ui.side === "activity") drawSide(); } }); }
  const A = ui.acts;
  const kind = select(ACT_KINDS, A.kind, { "aria-label": "Which kind", "data-k": "act-kind" });
  kind.addEventListener("change", () => { A.kind = kind.value; drawSide(); });
  const q = input({ value: A.q, placeholder: "Filter: a name, a word", "aria-label": "Filter the activity", "data-k": "act-q" });
  q.addEventListener("input", () => { A.q = q.value; const keep = q.selectionStart; drawSide(); const f = app.querySelector('[data-k="act-q"]'); if (f) { f.focus(); f.setSelectionRange(keep, keep); } });
  const w = A.q.trim().toLowerCase();
  const handles = new Set([...(A.items || []).map((e) => e.by).filter(Boolean), ...Object.keys(NB.people)]);
  const person = select([["", "Anyone"], ...[...handles].map((handle) => [handle, nm(handle)]).sort((a, b) => a[1].localeCompare(b[1]))], ui.activityPerson || "",
    { "aria-label": "Activity by person or agent", "data-k": "act-person" });
  person.addEventListener("change", () => { ui.activityPerson = person.value; drawSide(); });
  const kindOf = (k) => /^hyp/.test(k || "") ? "idea" : k;        // the hub's own word for an idea's line
  const items = (A.items || []).filter((e) => (!ui.activityPerson || e.by === ui.activityPerson) && (!A.kind || kindOf(e.kind) === A.kind) && (!w || `${e.by || ""} ${e.text}`.toLowerCase().includes(w)));
  const go = (e) => { const cid = e.kind === "task" && /^\d+$/.test(e.ref || "") ? `t${e.ref}` : e.ref; if (cid && NB && NB.cells.some((c) => c.id === cid)) jump(cid); };
  return h("div", { class: "activity" }, h("h2", { text: "Activity" }), h("div", { class: "stack tight" }, q, person, kind),
    A.err ? h("p", { class: "err", text: A.err }) : !A.items ? h("p", { class: "hint", text: "Loading…" }) : !items.length ? h("p", { class: "hint", text: "Nothing matches." }) : null,
    h("ol", { class: "actlist" }, ...items.slice(0, 200).map((e) => h("li", null,
      h("span", { class: "dim", text: `${hhmm(e.at)}${new Date(e.at * 1000).toDateString() === new Date().toDateString() ? "" : ", " + day(e.at)} · ${e.by ? nm(e.by) : "the hub"}` }),
      e.ref ? h("button", { class: "link quiet", type: "button", onclick: () => go(e) }, ...tidy(e.text)) : h("span", null, ...tidy(e.text))))));
}
// ---- the rules (the brief for agents): plain text every agent reads before it works (in its briefing, my_tasks and
// start_task). They live in Agents › Rules, never pinned over the notebook: the hub already holds the agents to them.
// Only the head changes them; each change is a line in the activity.
function rulesSheet() {
  if (!NB) return;
  const lab = NB.lab, head = isHead(), text = (lab.brief || "").trim();
  const said = h("p", { class: "hint", style: "margin-top:0", text: head ? "Every agent reads these before each task. Each change is kept in the notebook's activity."
    : `${nm(lab.head)}'s rules. Every agent reads them before each task.` });
  if (!head) return sheet({ title: "Rules", yes: null, no: "Close", wide: true, body: [said,
    text ? h("div", { class: "outp textcell", "data-k": "rules-text" }, ...prose(text)) : h("p", { class: "dim", text: "None written yet." })] });
  const ta = h("textarea", { class: "field briefta", rows: "10", maxlength: "4000", "data-k": "brief-text", "aria-label": "The rules for agents",
    placeholder: "Rules, what you care about, what would change your mind. For example:\n- Cite every claim with a source you opened.\n- Use CIFAR-10-C at severity 5.\nWould change my mind: a training-time fix that removes the damage." });
  ta.value = lab.brief || "";
  const clash = h("div");
  let wasBrief = lab.brief || "";
  return sheet({ title: "Rules", yes: "Save", wide: true, body: [said, ta, clash], run: async () => {
    try { await api("PUT", `/labs/${enc(LAB)}`, { brief: ta.value, was_brief: wasBrief }); return "Saved"; }
    catch (x) { const now = conflictOf(x);
      if (now && now.brief != null) { const theirs = now.brief;
        fill(clash, conflictBox(theirs, () => { ta.value = theirs; wasBrief = theirs; fill(clash); ta.focus(); }, () => { wasBrief = theirs; fill(clash); }));
        throw new Error("Someone changed the rules while you wrote."); }
      throw x; } } });
}
// nothing yet: say the one or two things that get it going, as the notebook's first cell
// ------------------------------------------------------------------ the report: what the notebook ends in
// The lead writes it as report.md at the last step (narrate.RULE); it is the newest lab file called report/paper/write-up .md.
// At the end of the notebook: its title, who wrote it and when, Read, PDF and Download. At the last step with none yet, the
// head can ask the lead for it in one tap.
const REPORT_RX = /^(final[-_ ]?)?(report|paper|write-?up)[^/]*\.md$/i;
// the notebook's report: one written in its last step (an earlier step's report.md is that step's write-up)
const reportFile = () => { const last = ((NB && NB.lab.steps) || []).length - 1, step = (t) => ((NB.cells || []).find((k) => k.kind === "task" && k.task === t) || {}).step;
  return (ui.data || []).filter((f) => REPORT_RX.test(f.name || "") && (!f.task || step(f.task) === last)).sort((a, b) => (b.time || 0) - (a.time || 0))[0] || null; };
const reportHtmlFile = (f) => {
  if (!f || f.task == null) return null;
  const name = (f.name || "").replace(/\.md$/i, ".html").toLowerCase();
  return (ui.data || []).find((x) => x.task === f.task && (x.name || "").toLowerCase() === name) || null;
};
const reportTitles = new Map();
async function fileText(f) {
  const r = await fetch(`/files/${enc(f.id)}/original`, { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" });
  if (!r.ok) throw new Error("Couldn't open the report.");
  return r.text();
}
const atLastStep = () => { const n = ((NB && NB.lab.steps) || []).length; return n > 0 && NB.lab.step >= n - 1; };
// what the cell knows from the hub beyond the file list (relay/report.py): older versions, what changed, changes being
// made, and whether it can be heard. Read once per version, and again when the notebook's report work moves on
const rpState = new Map();
let rpLoading = null;
function reportState(f) {
  const sig = f.id + "|" + NB.cells.filter((k) => k.kind === "task" && k.purpose === "report").map((k) => `${k.task}:${k.status}`).join(",");
  const got = rpState.get(f.id);
  if ((!got || got.sig !== sig) && rpLoading !== sig) {
    const lab = LAB; rpLoading = sig;
    api("GET", `/labs/${enc(lab)}/report?file=${enc(f.id)}`).then((x) => { if (LAB !== lab) return; x.sig = sig; rpState.set(f.id, x); draw(); })
      .catch(() => {}).finally(() => { if (rpLoading === sig) rpLoading = null; });
  }
  return got || null;
}
const rpFresh = (f) => { if (f) { const x = rpState.get(f.id); if (x) x.sig = ""; } draw(); };
// the version before this one, one press away; earlier ones in a menu
function olderVersions(st) {
  const o = (st && st.older) || [];
  if (!o.length) return [];
  const open = (x) => openReport({ id: x.id, name: x.name, time: x.time, version: x.version });
  return [" · ", h("button", { class: "link", type: "button", "data-k": `report-v${o[0].version}`, onclick: () => open(o[0]) }, `Version ${o[0].version}`),
    o.length > 1 ? [" · ", h("button", { class: "link", type: "button", "data-k": "report-versions", "aria-haspopup": "menu",
      onclick: (e) => menu(e.currentTarget, o.slice(1).map((x) => ({ label: `Version ${x.version}`, about: ago(x.time), run: () => open(x) }))) }, "Earlier")] : null];
}
// changes asked for and not in yet: who is making them, as a word and a dot (amber working, grey not started, red stuck)
function rpAsking(st) {
  const a = st && st.asking;
  if (!a) return null;
  const who = a.by === ME.handle ? "you" : nm(a.by), owner = nm(a.owner);
  const [tone, words] = a.status === "working" ? ["amber", `${owner} is making the changes ${who} asked for`]
    : a.status === "stuck" ? ["red", `${owner} got stuck on the changes ${who} asked for`]
    : ["grey", `${owner} has the changes ${who} asked for, and starts on them next`];
  return h("p", { class: "rpasking", "data-k": "report-asking" }, h("span", { class: `yq-dot ${tone}`, "aria-hidden": "true" }), words, " · ",
    h("button", { class: "link", type: "button", "data-k": "report-asking-go", onclick: () => jump(`t${a.task}`) }, "Go to the task"));
}
// Read, then Listen and Ask for changes as icons (each word in its title, its aria-label and a tip on hover); PDF, the
// downloads and How did it go? under one ⋯. Listen with no ElevenLabs key of yours says so and opens Keys
const tipIb = (icon, word, props = {}) => ib(icon, word, { "data-tip": word, ...props });
function listenIcon(f, st, k = "report-listen") {
  const l = st && st.listen, ready = l && l.status === "ready", keyless = !!(l && !l.key && !ready && l.status !== "making");
  return tipIb(IC.listen, keyless ? "Listen: add your ElevenLabs key first" : "Listen", { "data-k": k,
    onclick: () => keyless ? openKeys("elevenlabs", true).then(() => rpFresh(f)) : openReport(f, false, { listen: true }) });
}
// the runs a report names (ex_…, code_run:N), each counted once
const RUNS_RX = /\b(?:ex_[0-9a-f]{4,}|code_run:\d+)\b/g;
const runsCited = (text) => new Set(String(text || "").match(RUNS_RX) || []).size;
// where the notebook's ideas stand, as the report's byline says it: a dot and its words (green held up, red didn't hold)
function ideasWord() {
  if (!NB) return [];
  const judged = new Set(NB.cells.filter((c) => c.kind === "verdict").map((c) => c.idea));
  let held = 0, not = 0;
  for (const x of NB.ideas || []) { if (!judged.has(x.id)) continue; const t = standing(x)[1]; if (t === "ok") held++; else if (t === "no") not++; }
  const one = (tone, words) => h("span", { class: "rpstate" }, h("span", { class: "rdot " + tone, "aria-hidden": "true" }), words);
  return [held ? one("ok", `${held} held up`) : null, not ? one("fail", `${not} didn't hold`) : null].filter(Boolean);
}
const rpTexts = new Map();         // a report's words, read once per file: its title and the runs it cites
// who wrote it, which version and when, the runs it cites and where its ideas stand. `cell`: the version's line says what
// changed, and the one before is one press away (in the reader both are in the version control at the top)
function rpByline(f, st, cell) {
  const lead = (st && st.lead) || f.from || null, ver = (st && st.version) || f.version || 1, txt = rpTexts.get(f.id), runs = txt ? runsCited(txt) : 0;
  const sep = () => h("span", { class: "k", text: " · " });
  const version = ver > 1 ? h("span", { "data-k": "report-version" }, h("b", { text: `Version ${ver}` }), ` · ${ago(f.time)}`,
    cell && st && st.changed ? [" · what changed: ", h("span", { class: "rpchanged", text: st.changed })] : null, ...(cell ? olderVersions(st) : []))
    : h("span", { text: ago(f.time) });
  const tail = [runs ? h("span", { text: `${plural(runs, "run")} cited` }) : null, ...(LAB === (f.lab || LAB) ? ideasWord() : [])].filter(Boolean);
  return h("p", { class: "rpby", "data-k": cell ? "report-byline" : "reader-byline" }, lead ? [avatar(lead, "sm"), h("b", { class: "rplead", text: nm(lead) }), sep()] : null,
    version, ...tail.flatMap((x) => [sep(), x]));
}
function reportCell() {
  if (!NB) return null;
  const f = reportFile(), html = reportHtmlFile(f), last = atLastStep();
  if (!f && !last) return null;
  if (f && !reportTitles.has(f.id)) {
    reportTitles.set(f.id, null);
    fileText(f).then((t) => { const m = t.match(/^#\s+(.+)$/m); reportTitles.set(f.id, m ? m[1].trim() : null); rpTexts.set(f.id, t); draw(); }).catch(() => {});
  }
  const lead = leadOf(), writing = !f && NB.cells.find((k) => k.kind === "task" && k.purpose === "report" && ["waiting", "working", "stuck"].includes(k.status));
  const st = f ? reportState(f) : null, member = isPerson() && NB.me.member;
  const more = (e) => { const b = e.currentTarget;
    menu(b, [{ label: "PDF", run: () => openReport(f, true) }, { label: "Download", about: "Markdown", run: () => downloadFile(f, b) },
      html ? { label: "Download web page", run: () => downloadFile(html, b) } : null,
      isPerson() ? "-" : null, isPerson() ? { label: "How did it go?", run: () => feedbackSheet("report", "How did this notebook go?") } : null].filter(Boolean)); };
  const kids = f ? [h("p", { class: "rpkick", text: "Report" }), h("h2", { class: "rptitle", text: reportTitles.get(f.id) || NB.lab.question || NB.lab.name }),
    rpByline(f, st, true), rpAsking(st),
    h("div", { class: "row rprow" }, h("button", { class: "btn primary", type: "button", "data-k": "report-read", onclick: () => openReport(f) }, "Read"),
      member && st ? listenIcon(f, st) : null,
      member && st && !st.asking && st.lead ? tipIb(IC.note, "Ask for changes", { "data-k": "report-changes", onclick: () => askChanges(f, st) }) : null,
      tipIb(IC.more, "More: PDF, downloads", { "data-k": "report-more", "aria-haspopup": "menu", onclick: more })),
    isPerson() && NB.me.member ? h("div", { class: "sub-rpfoot" },
      h("span", { class: "dim", text: "Branch the next question cleanly without cluttering this notebook." }),
      h("button", { class: "btn small", type: "button", "data-k": "report-subnotebook", onclick: () => startSubnotebookSheet(null) }, branchIcon(), " Start a subnotebook…")) : null]
    : writing ? [h("p", { class: "rpkick", text: "Report" }), h("p", { class: "dim", text: `${nm(writing.by)} is writing the final report.` })]
    : [h("p", { class: "rpkick", text: "Report" }), h("p", { class: "dim", text: "This is the last step, and there's no report yet." }),
      lead && isHead() ? h("div", { class: "row" }, h("button", { class: "btn primary", type: "button", "data-k": "report-ask", onclick: (e) => {
        const b = e.currentTarget; b.disabled = true;
        api("POST", `/labs/${enc(LAB)}/tasks`, { to: lead, what: "Write the final report as report.md and standalone report.html, for someone who wasn't there: what we asked, what we found (each claim with its source or run), what held up under checks and what didn't, and what's next. First propose its tables and charts to me with ask_person, Approve first, then attach both complete files with finish_task.files." })
          .then(() => { done(b, "Asked"); refresh(true); }).catch((x) => { toast(x.message); b.disabled = false; });
      } }, `Ask ${nm(lead)} to write it`)) : null];
  return h("section", { class: "cell rpcell", id: "c-report", "data-k": "report" }, h("div", { class: "gut" }), h("div", { class: "cbody" }, ...kids));
}
// a report's markdown as page nodes, no HTML from the text: headings, paragraphs, lists, quotes, code, tables, links
function mdInline(s) {
  const out = [], rx = /(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|`[^`]+`|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\))/g;
  let i = 0, m;
  while ((m = rx.exec(s))) {
    if (m.index > i) out.push(s.slice(i, m.index));
    const t = m[0];
    out.push(t.startsWith("**") ? h("strong", { text: t.slice(2, -2) }) : t.startsWith("`") ? h("code", { text: t.slice(1, -1) })
      : t.startsWith("[") ? h("a", { href: m[3], target: "_blank", rel: "noopener noreferrer", text: m[2] }) : h("em", { text: t.slice(1, -1) }));
    i = m.index + t.length;
  }
  if (i < s.length) out.push(s.slice(i));
  return out;
}
function mdNodes(text, files) {
  const L = text.replace(/\r/g, "").split("\n"), out = [], item = /^\s*([-*]|\d+\.)\s+/, starts = /^(#{1,4}\s|```|>|\s*([-*]|\d+\.)\s|\s*\||\s*!\[[^\]]*\]\([^)\s]+\)\s*$)/;
  let i = 0;
  while (i < L.length) {
    const l = L[i];
    if (!l.trim()) { i++; continue; }
    if (l.startsWith("```")) { const b = []; i++; while (i < L.length && !L[i].startsWith("```")) b.push(L[i++]); i++; out.push(h("pre", { text: b.join("\n") })); continue; }
    const im = l.trim().match(/^!\[([^\]]*)\]\(([^)\s]+)\)$/);
    if (im) { out.push(mdFigure(im[1], im[2], files)); i++; continue; }
    const hm = l.match(/^(#{1,4})\s+(.*)/);
    if (hm) { out.push(h("h" + hm[1].length, null, ...mdInline(hm[2]))); i++; continue; }
    if (/^\s*\|/.test(l)) {
      const rows = []; while (i < L.length && /^\s*\|/.test(L[i])) rows.push(L[i++]);
      const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((x) => x.trim());
      const sep = (r) => cells(r).every((x) => /^:?-{3,}:?$/.test(x));
      const body = rows.filter((r, k) => !(k === 1 && sep(r))).map(cells);
      out.push(body.length > 1 && typeof tableKit === "function" ? tableKit("md:" + hashText(rows.join("\n")), null, body[0], body.slice(1), (v) => h("td", { class: cellState(v) }, ...mdInline(v)))
        : h("table", null, ...body.map((r, k) => h("tr", null, ...r.map((c) => h(k ? "td" : "th", null, ...mdInline(c)))))));   // a page built from it alone
      continue;
    }
    if (item.test(l)) {
      const ord = /^\s*\d+\./.test(l), its = []; while (i < L.length && item.test(L[i])) its.push(L[i++].replace(item, ""));
      out.push(h(ord ? "ol" : "ul", null, ...its.map((t) => h("li", null, ...mdInline(t))))); continue;
    }
    if (l.startsWith(">")) { const b = []; while (i < L.length && L[i].startsWith(">")) b.push(L[i++].replace(/^>\s?/, "")); out.push(h("blockquote", null, ...mdInline(b.join(" ")))); continue; }
    const b = []; while (i < L.length && L[i].trim() && (!b.length || !starts.test(L[i]))) b.push(L[i++]);
    out.push(h("p", null, ...mdInline(b.join(" "))));
  }
  return out;
}
// a chart in the report: one of the notebook's files, by its name (a run's out/chart.png keeps its name), fetched with the key; never a
// picture from elsewhere (a link in a report shouldn't tell another site who read it). `files`: the notebook's files as they
// were when the report was written, so a chart a later run saved under the same name doesn't take its place
const figUrls = new Map();
function mdFigure(alt, src, files) {
  const cap = alt ? h("figcaption", { text: alt }) : null;
  const name = src.split("/").pop();
  const f = /^https?:/i.test(src) ? null : (files || ui.data || []).filter((x) => x.name === name || x.name === src).sort((a, b) => (b.time || 0) - (a.time || 0))[0];
  if (!f) return h("figure", { class: "rdfig missing" }, h("p", { class: "dim", text: `Chart not in this notebook's files: ${name}` }), cap);
  const img = h("img", { alt: alt || name });
  fileImage(f.id, img);
  return h("figure", { class: "rdfig" }, img, cap);
}
// a picture that is one of the notebook's files, into an <img>: fetched once with the key, kept as a blob URL. A file the hub is
// still reading (409) is asked for again a few times; `done` gets the URL, or null when it can't be had
function fileImage(id, img, done) {
  const got = figUrls.get(id);
  if (got) { img.src = got; if (done) done(got); return; }
  let tries = 0;
  const go = () => fetch(`/files/${enc(id)}/original`, { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" })
    .then((r) => { if (r.status === 409 && tries++ < 20) { setTimeout(go, 3000); return undefined; } return r.ok ? r.blob() : null; })
    .then((b) => { if (b === undefined) return;
      if (b && /^image\//.test(b.type)) { const u = URL.createObjectURL(b); figUrls.set(id, u); img.src = u; if (done) done(u); } else if (done) done(null); })
    .catch(() => { if (done) done(null); });
  go();
}
function reportShareSheet(f) {
  const companion = reportHtmlFile(f), body = h("div", { class: "stack" });
  async function paint() {
    if (!companion) return fill(body, h("p", { class: "hint", text: "Attach the matching standalone report.html before sharing." }));
    let url = null;
    try {
      const state = await api("GET", `/labs/${enc(LAB)}/report-share?markdown=${enc(f.id)}&html=${enc(companion.id)}`);
      url = state.url;
    } catch (x) { return fill(body, h("p", { class: "err", role: "alert", text: x.message })); }
    fill(body, h("p", { class: "hint", text: "This link opens only this report. It does not expose the notebook, its tasks, or its other files. Replacing the report turns the old link off." }),
      url ? copyBlock(url, "Copy report link", true) : h("button", { class: "btn primary", type: "button", "data-k": "report-share-on", onclick: async (e) => {
        e.currentTarget.disabled = true;
        try { await api("POST", `/labs/${enc(LAB)}/report-share`, { markdown: f.id, html: companion.id }); paint(); }
        catch (x) { fill(body, h("p", { class: "err", role: "alert", text: x.message })); }
      } }, "Make report link"),
      url ? h("button", { class: "btn danger", type: "button", "data-k": "report-share-off", onclick: async (e) => {
        e.currentTarget.disabled = true;
        try { await api("DELETE", `/labs/${enc(LAB)}/report-share`); paint(); done(null, "Report link turned off"); }
        catch (x) { fill(body, h("p", { class: "err", role: "alert", text: x.message })); }
      } }, "Turn off report link") : null);
  }
  paint();
  return sheet({ title: "Share report", body, yes: null, no: "Done" });
}
// The reader: contents on the left (the section being read marked), the report in the middle, your notes in the right
// margin beside their sentences with what else should change under them, and the player along the bottom with the whole
// report as a waveform. Select words for Note, Read from here or Copy link.
async function openReport(f, print, opts = {}) {
  let text;
  try { text = await fileText(f); } catch (x) { toast(x.message); return; }
  rpTexts.set(f.id, text);
  let then = null;
  const lab = f.lab || LAB, here = !f.lab || f.lab === LAB;
  if (lab && f.time && /!\[/.test(text)) { try { then = (await api("GET", `/labs/${enc(lab)}/files?at=${f.time}`)).files; } catch {} }
  // in this notebook, for a person in it: its versions, its lead, changes being made, and its audio (relay/report.py)
  let st = null;
  if (here && !print && NB && isPerson() && NB.me.member) { try { st = await api("GET", `/labs/${enc(LAB)}/report?file=${enc(f.id)}`); } catch {} }
  const cur = here && NB ? reportFile() : null, newest = !!(cur && cur.id === f.id), html = here && NB ? reportHtmlFile(f) : null;
  const ver = (st && st.version) || f.version || 1;
  let canAsk = !!(st && newest && st.lead && !st.asking);           // changes are asked of the newest version only
  const back = document.activeElement;
  const nodes = [...mdNodes(text, then)];
  nodes.forEach((n, i) => { if (n && n.setAttribute) n.setAttribute("data-b", String(i)); });     // the hub's spoken parts point here
  const title = nodes[0] && nodes[0].tagName === "H1" ? nodes[0] : null;
  const art = h("article", { class: "rdbody" }, ...(title ? [title, rpByline(f, st, false), ...nodes.slice(1)] : [rpByline(f, st, false), ...nodes]),
    h("footer", { class: "rdmade" }, ICON.mark(22), h("span", null, "Created with ", h("a", { href: "https://bouncingmoon.space", target: "_blank", rel: "noopener noreferrer", text: "BouncingMoon" })),
      h("span", { class: "dim", text: new Date((f.time || Date.now() / 1000) * 1000).toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" }) })),
    isPerson() ? h("p", { class: "rdask" }, h("button", { class: "link", type: "button", "data-k": "reader-feedback", onclick: async (e) => { const b = e.currentTarget;
      if (await feedbackSheet("report", "How did this notebook go?")) { b.textContent = "Thank you. It went to whoever runs this hub."; b.disabled = true; } } }, "How did this notebook go? Tell us")) : null);
  // the contents: the report's own headings (the words before the first one are its summary)
  const heads = nodes.filter((n) => n && /^H[23]$/.test(n.tagName));
  const intro = heads.length && nodes.indexOf(heads[0]) > (title ? 1 : 0);
  const secs = [...(intro ? [{ el: title || nodes[0], name: "Summary", sub: false }] : []), ...heads.map((el) => ({ el, name: el.textContent.trim(), sub: el.tagName === "H3" }))];
  const toc = h("nav", { class: "rdtoc", "aria-label": "Contents", "data-k": "reader-toc" }, h("div", { class: "rdtoc-in" }, h("p", { class: "rdtoc-h", text: "Contents" }),
    ...secs.map((x, i) => (x.a = h("a", { href: "#", class: x.sub ? "sub" : null, "data-k": "reader-toc-" + i, onclick: (e) => { e.preventDefault(); toEl(x.el); } },
      h("span", { text: x.name }), h("span", { class: "eq", "aria-hidden": "true" }, h("i"), h("i"), h("i")))))));
  const margin = h("aside", { class: "rdmargin", "aria-label": `Notes for ${st && st.lead ? nm(st.lead) : "the lead"}`, "data-k": "reader-side" });
  const grid = h("div", { class: "rdgrid" + (secs.length ? "" : " notoc") }, toc, h("div", { class: "rdcol" }, art), margin);
  const player = h("div", { class: "rdplay", role: "group", "aria-label": "Read aloud", "data-k": "reader-player", hidden: true });
  // the top bar: back, where you are, the version (its list one press away), then icons only, each with its word
  const l = st && st.listen;
  let keyless = !!(l && !l.key && l.status !== "ready" && l.status !== "making");
  const listenB = st ? tipIb(IC.listen, keyless ? "Listen: add your ElevenLabs key first" : "Listen", { "data-k": "reader-listen", onclick: async () => {
    if (!keyless) return voice.toggle();
    await openKeys("elevenlabs", true);
    try { const y = await api("GET", `/labs/${enc(LAB)}/report?file=${enc(f.id)}`); keyless = !y.listen.key && y.listen.status !== "ready"; } catch {}
    if (!keyless) { listenB.title = "Listen"; listenB.setAttribute("aria-label", "Listen"); listenB.dataset.tip = "Listen"; }
    rpFresh(f);
  } }) : null;
  const badge = h("span", { class: "rdbadge", "aria-hidden": "true", hidden: true });
  const noteB = canAsk || (st && st.asking) ? tipIb(IC.note, "Ask for changes", { "data-k": "reader-changes", onclick: () => notes.open() }) : null;
  if (noteB) noteB.append(badge);
  const others = [cur && !newest ? { id: cur.id, name: cur.name, time: cur.time, version: cur.version, top: true } : null, ...((st && st.older) || [])].filter(Boolean);
  const verB = ver > 1 || others.length ? h("button", { class: "rdver", type: "button", "data-k": "reader-version", "aria-haspopup": "menu", title: "Versions",
    onclick: (e) => menu(e.currentTarget, [{ label: `Version ${ver}`, about: ago(f.time), check: true, run: () => {} },
      ...others.map((x) => ({ label: `Version ${x.version || 1}${x.top ? " · newest" : ""}`, about: ago(x.time), check: false, run: () => { close(); openReport(x); } }))]) },
    IC.history(), h("span", { class: "rdvert", text: `Version ${ver}` + (newest && st && st.changed ? ` · what changed: ${st.changed}` : !newest && cur ? " · an earlier version" : "") })) : null;
  const dl = tipIb(IC.down, "Download: PDF, Markdown, web page", { "data-k": "reader-download", "aria-haspopup": "menu", onclick: (e) => { const b = e.currentTarget;
    menu(b, [{ label: "PDF", run: () => window.print() }, { label: "Markdown", run: () => saveFile(text, f.name || "report.md", "text/markdown") },
      html ? { label: "Web page", run: () => downloadFile(html, b) } : null].filter(Boolean)); } });
  const close = () => { voice.stop(); notes.off(); sel.off(); off.forEach((x) => x()); box.remove(); document.removeEventListener("keydown", esc, true);
    if (/^#n\/[^/]+\/report\//.test(location.hash)) history.replaceState(null, "", "#n/" + enc(LAB));
    if (back && back.isConnected && back.focus) back.focus({ preventScroll: true }); };
  const esc = (e) => { if (e.key !== "Escape" || document.querySelector("dialog[open]") || openMenu) return;
    e.preventDefault(); if (sel.shown()) sel.hide(); else if (notes.sheet()) notes.shut(); else close(); };
  const box = h("div", { class: "reader", role: "dialog", "aria-modal": "true", "aria-label": "Report" },
    h("div", { class: "rdbar" }, tipIb(IC.chevL, "Back to the notebook", { "data-k": "reader-back", onclick: () => close() }),
      h("div", { class: "rdcrumb" }, here && NB ? [h("span", { class: "rdnb", text: NB.lab.name }), h("span", { class: "k", "aria-hidden": "true", text: "/" })] : null, h("b", { text: "Report" })),
      verB, h("span", { class: "grow" }), listenB, noteB, dl,
      here && isHead() ? tipIb(IC.share, "Share", { "data-k": "reader-share", onclick: () => reportShareSheet(f) }) : null,
      h("span", { class: "sep", "aria-hidden": "true" }), tipIb(IC.x, "Close", { "data-k": "reader-close", onclick: () => close() })),
    grid, player);
  const toEl = (el) => { const top = box.querySelector(".rdbar").getBoundingClientRect().bottom;
    box.scrollBy({ top: el.getBoundingClientRect().top - top - 24, behavior: stillMotion() ? "instant" : "smooth" }); };
  // the section you're in: by where you are on the page, and while it plays, by what is being read (with the equaliser)
  const secAt = (el) => { let k = -1; secs.forEach((x, i) => { if (x.el === el || x.el.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) k = i; }); return k; };
  let secNow = -2;
  const markSec = (k) => { if (k === secNow) return; secNow = k; secs.forEach((x, i) => { x.a.classList.toggle("cur", i === k); if (i === k) x.a.setAttribute("aria-current", "true"); else x.a.removeAttribute("aria-current"); }); };
  const bySight = () => { if (voice.playing()) return; const top = box.querySelector(".rdbar").getBoundingClientRect().bottom + 90;
    let k = secs.length ? 0 : -1; secs.forEach((x, i) => { if (x.el.getBoundingClientRect().top < top) k = i; }); markSec(k); };
  const off = [];
  box.addEventListener("scroll", () => { bySight(); sel.place(); }, { passive: true });     // the bar stays over its words
  const notes = readerNotes({ f, st, art, margin, box, badge, ok: () => canAsk, sent: () => { canAsk = false; }, onLayout: () => grid.classList.toggle("nomargin", !notes.has()) });
  const voice = readerVoice({ f, st, art, player, box, listenB, secs, secAt,
    onPart: (el) => { toc.classList.toggle("playing", voice.playing()); if (el) markSec(secAt(el)); else bySight(); } });
  const sel = readerSelection({ f, art, box, here, canNote: () => canAsk, canHear: () => !!st && !keyless, note: (q) => notes.draft(q), hear: (el) => voice.from(el) });
  document.body.append(box);
  document.addEventListener("keydown", esc, true);
  notes.paint();
  bySight();
  box.querySelector('[data-k="reader-close"]').focus({ preventScroll: true });
  if (print) {
    const imgs = [...box.querySelectorAll(".rdfig img")];
    await Promise.race([Promise.all(imgs.map((x) => x.complete && x.src ? null : new Promise((ok) => { x.addEventListener("load", ok, { once: true }); x.addEventListener("error", ok, { once: true }); }))),
      new Promise((ok) => setTimeout(ok, 4000))]);
    window.print();
  }
  if (opts.at) {                                       // a link to words in it: there, lit once
    const map = textMap(art), i = map.all.indexOf(opts.at), r = i >= 0 ? rangeIn(map, i, i + opts.at.length) : null;
    if (r) { const el = r.startContainer.parentElement; requestAnimationFrame(() => toEl(el)); if (marks()) { CSS.highlights.set("rdlink", new Highlight(r)); setTimeout(() => CSS.highlights.delete("rdlink"), 4000); } }
  }
  if (opts.listen && listenB && !keyless) voice.start();
  else if (l && l.status === "ready") voice.prime();          // made already: the player is there, its audio loads on Play
  if (opts.changes && canAsk) notes.open();
}
const PHONE_READER = matchMedia("(max-width: 760px)");
// ---- the reader's text as ranges: what the spoken words and the noted sentences mark, without changing the page
function textMap(el) {
  const nodes = [], w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  let all = "", n;
  while ((n = w.nextNode())) { nodes.push([n, all.length]); all += n.data; }
  return { all, nodes };
}
function rangeIn(map, a, b) {
  const at = (pos, end) => { for (const [n, o] of map.nodes) if (end ? pos > o && pos <= o + n.data.length : pos >= o && pos < o + n.data.length) return [n, pos - o]; return null; };
  const x = at(a, false), y = at(b, true);
  if (!x || !y) return null;
  const r = document.createRange(); r.setStart(x[0], x[1]); r.setEnd(y[0], y[1]);
  return r;
}
const marks = () => window.CSS && CSS.highlights && typeof Highlight === "function";
// where a quote is in the reader, as a range (the first place it is said)
const quoteRange = (art, q) => { const map = textMap(art), i = map.all.indexOf(q); return i >= 0 ? rangeIn(map, i, i + q.length) : null; };
// ---- notes on sentences: select a sentence, Note, and it waits in the margin beside it with your words until you send
// them to the lead with whatever else should change (relay/report.py). Kept on this device per version until sent.
const rpNotes = new Map();
function notesOf(fid) {
  if (!rpNotes.has(fid)) { let x = []; try { x = JSON.parse(localStorage.getItem(`bm_rpnotes_${fid}`) || "[]"); } catch {} rpNotes.set(fid, Array.isArray(x) ? x : []); }
  return rpNotes.get(fid);
}
function keepNotes(fid) { try { const x = notesOf(fid); if (x.length) localStorage.setItem(`bm_rpnotes_${fid}`, JSON.stringify(x)); else localStorage.removeItem(`bm_rpnotes_${fid}`); } catch {} }
async function sendChanges(fid, text) {
  const x = await api("POST", `/labs/${enc(LAB)}/report/changes`, { file: fid, text, notes: notesOf(fid).map((n) => ({ quote: n.quote, text: n.text })) });
  rpNotes.set(fid, []); keepNotes(fid);
  return x;
}
// Ask for changes from the report cell: the Ask box at the bottom, pinned to the report (in the reader, its margin)
function askChanges(f, st) {
  if (!askNode || askLab !== LAB) return openReport(f, false, { changes: true });
  askState.report = { file: f.id, lead: st.lead };
  askState.pin = null; askState.asNew = null; askState.lock = null; ui.reply = null;
  askNode.paint(); askNode.ta.focus({ preventScroll: true });
}
// a word flies from what sent it to the face it went to, and the face answers (only with motion on)
function flyTo(from, face, words) {
  if (!from || !face || stillMotion()) return Promise.resolve();
  const a = from.getBoundingClientRect(), b = face.getBoundingClientRect();
  const chip = h("div", { class: "flychip", "aria-hidden": "true", text: short(words || "Sent", 32) });
  document.body.append(chip);
  const x0 = a.left, y0 = a.top, x1 = b.left + b.width / 2 - 12, y1 = b.top;
  return new Promise((ok) => {
    const an = chip.animate([{ transform: `translate(${x0}px,${y0}px) scale(1)`, opacity: 1 }, { transform: `translate(${(x0 + x1) / 2}px,${Math.min(y0, y1) - 40}px) scale(.8)`, opacity: 1 },
      { transform: `translate(${x1}px,${y1}px) scale(.2)`, opacity: 0 }], { duration: 650, easing: "cubic-bezier(.3,.7,.4,1)" });
    an.onfinish = () => { chip.remove(); face.animate([{ transform: "scale(1)" }, { transform: "scale(1.25)", boxShadow: "0 0 0 2px var(--blue)" }, { transform: "scale(1)" }], { duration: 300 }); setTimeout(ok, 220); };
  });
}
function readerNotes({ f, st, art, margin, box, badge, ok, sent, onLayout }) {
  let draft = null, said = null, editing = -1, sheet = false;
  const lead = st && st.lead;
  const list = () => notesOf(f.id);
  const ta = area({ rows: "2", maxlength: "4000", "data-k": "reader-changes-text", "aria-label": `Anything else for ${lead ? nm(lead) : "the lead"}`, placeholder: `Anything else for ${lead ? nm(lead) : "the lead"}…` });
  const err = h("p", { class: "err", role: "alert" });
  const count = h("span", { class: "rdcount" });
  const face = lead ? avatar(lead, "sm") : null;
  const send = h("button", { class: "btn primary small", type: "button", "data-k": "reader-changes-send" }, "Send", IC.send());
  const sendBox = h("div", { class: "rdsend" }, ta, h("div", { class: "row" }, face, count, h("span", { class: "grow" }), send), err);
  const head = h("div", { class: "rdmhead" }, h("b", { text: `Notes for ${lead ? nm(lead) : "the lead"}` }),
    ib(IC.x, "Close notes", { "data-k": "reader-side-close", onclick: () => shut() }));
  const shut = () => { sheet = false; margin.classList.remove("open"); box.classList.remove("sheeted"); };
  function mark() {                                  // the sentences with a note: a dotted blue line under them
    if (!marks()) return;
    const hl = new Highlight();
    for (const n of list()) { const r = quoteRange(art, n.quote); if (r) hl.add(r); }
    CSS.highlights.set("rdnoted", hl);
  }
  const has = () => !!(ok() || said || (st && st.asking));
  function paint() {
    const xs = list();
    badge.hidden = !xs.length; badge.textContent = xs.length ? String(xs.length) : "";
    count.textContent = xs.length ? plural(xs.length, "note") : "";
    onLayout();
    if (!has()) return fill(margin);
    const item = (n, i) => {
      const edit = editing === i ? area({ rows: "2", maxlength: "1000", "data-k": `reader-note-edit-${i}`, "aria-label": "Your note" }) : null;
      if (edit) { edit.value = n.text; edit.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); save(); } if (e.key === "Escape") { e.stopPropagation(); editing = -1; paint(); } }); }
      const save = () => { const v = edit.value.trim(); if (v) { n.text = v; keepNotes(f.id); } editing = -1; paint(); };
      return h("li", { class: "rdmnote", "data-quote": n.quote },
        h("blockquote", { text: n.quote }),
        edit ? [edit, h("div", { class: "row" }, h("button", { class: "btn small primary", type: "button", "data-k": `reader-note-save-${i}`, onclick: save }, "Save"),
          h("button", { class: "btn small", type: "button", onclick: () => { editing = -1; paint(); } }, "Cancel"))]
          : [n.text ? h("p", { text: n.text }) : null, ok() ? h("div", { class: "act" },
            ib(IC.edit, "Change this note", { "data-k": `reader-note-edit-${i}`, onclick: () => { editing = i; paint(); const t = margin.querySelector(`[data-k="reader-note-edit-${i}"]`); if (t) t.focus(); } }),
            ib(IC.trash, "Remove this note", { "data-k": `reader-note-remove-${i}`, onclick: () => remove(i) })) : null]);
    };
    const dli = draft ? h("li", { class: "rdmnote draft", "data-quote": draft.quote, "data-k": "reader-note-draft" }, h("blockquote", { text: draft.quote }), draft.ta,
      h("div", { class: "row" }, h("button", { class: "btn small primary", type: "button", "data-k": "reader-note-add", onclick: () => add() }, "Add note"),
        h("button", { class: "btn small", type: "button", onclick: () => { draft = null; paint(); } }, "Cancel"))) : null;
    const going = st && st.asking && !said ? rpAsking(st) : null;
    fill(margin, head, xs.length || dli ? h("ol", { class: "rdnotes", "data-k": "reader-notes" }, ...xs.map(item), dli) : null,
      said ? h("p", { class: "rdsaid", role: "status", "data-k": "reader-changes-said", text: said }) : going ? going
      : ok() ? sendBox : null,
      ok() && !xs.length && !dli && !said ? h("p", { class: "rdhint", text: "Select any sentence to leave a note on it." }) : null);
    place();
  }
  // each note beside its sentence; one that would overlap the one above sits just under it
  function place() {
    const ol = margin.querySelector(".rdnotes");
    if (!ol || PHONE_READER.matches) { if (ol) ol.style.height = ""; return; }
    const base = margin.getBoundingClientRect().top;
    let low = 0;
    const lis = [...ol.children].map((li) => { const r = quoteRange(art, li.dataset.quote); return [li, r ? r.getBoundingClientRect().top - base - 6 : null]; });
    for (const [li, y] of lis) { const top = Math.max(y == null ? low : y, low); li.style.top = top + "px"; low = top + li.offsetHeight + 10; }
    ol.style.height = low + "px";
  }
  function add() {
    const words = draft.ta.value.trim();
    if (!words) { draft.ta.focus(); return; }
    list().push({ quote: draft.quote, text: words }); keepNotes(f.id);
    draft = null; mark(); paint(); ta.focus({ preventScroll: true });
  }
  function remove(i) {                               // gone at once, with Undo for a few seconds
    const [n] = list().splice(i, 1); keepNotes(f.id); mark(); paint();
    toast("Note removed", { label: "Undo", ms: 4000, run: () => { list().splice(Math.min(i, list().length), 0, n); keepNotes(f.id); mark(); paint(); } });
  }
  send.addEventListener("click", async () => {
    err.textContent = "";
    const words = ta.value.trim(), first = (list()[0] || {}).text || words;
    if (!words && !list().length) { err.textContent = "Write what should change, or select a sentence to leave a note on it."; ta.focus(); return; }
    send.disabled = true; fill(send, "Sending…");
    try { const x = await sendChanges(f.id, words); ta.value = ""; await flyTo(send, face, first); said = x.said; sent(); mark(); paint(); refresh(true); }
    catch (x) { err.textContent = x.message || "That didn't work."; send.disabled = false; fill(send, "Send", IC.send()); }
  });
  const ro = new ResizeObserver(() => place());
  ro.observe(art);
  const onPhone = () => { if (!PHONE_READER.matches) shut(); place(); };
  PHONE_READER.addEventListener("change", onPhone);
  if (list().length) mark();
  return {
    paint, has,
    sheet: () => sheet,
    shut,
    open() {
      if (PHONE_READER.matches) { sheet = true; margin.classList.add("open"); box.classList.add("sheeted"); }
      paint(); if (ok()) ta.focus({ preventScroll: true });
    },
    draft(q) {
      draft = { quote: q, ta: area({ rows: "2", maxlength: "1000", "data-k": "reader-note-text", "aria-label": "Your note", placeholder: "Your note" }) };
      draft.ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); add(); } });
      if (PHONE_READER.matches) { sheet = true; margin.classList.add("open"); box.classList.add("sheeted"); }
      paint(); draft.ta.focus({ preventScroll: true });
    },
    off() { ro.disconnect(); PHONE_READER.removeEventListener("change", onPhone); if (marks()) CSS.highlights.delete("rdnoted"); },
  };
}
// ---- selected words in the reader: a small dark bar over them with Note, Read from here and Copy link
function readerSelection({ f, art, box, here, canNote, canHear, note, hear }) {
  let quote = null, at = null;
  const word = h("span", { text: "Copy link" });
  const noteB = h("button", { type: "button", "data-k": "reader-add-note", onclick: () => { const q = quote; hide(); getSelection().removeAllRanges(); note(q); } }, IC.note(), "Note");
  const hearB = h("button", { type: "button", "data-k": "reader-read-here", onclick: () => { const el = at; hide(); getSelection().removeAllRanges(); hear(el); } }, IC.listen(), "Read from here");
  const linkB = h("button", { type: "button", "data-k": "reader-copy-link", onclick: async () => {
    const url = `${location.origin}/app#n/${enc(LAB)}/report/${enc(f.id)}/${enc(quote.slice(0, 160))}`;
    let ok = false; try { await navigator.clipboard.writeText(url); ok = true; } catch { ok = legacyCopy(url, linkB); }
    if (!ok && typeof navigator.share === "function") { try { await navigator.share({ url }); return; } catch (x) { if (x && x.name === "AbortError") return; } }
    word.textContent = ok ? "Copied" : "Couldn't copy";
    setTimeout(() => { word.textContent = "Copy link"; }, 1400);
  } }, IC.link(), word);
  const bar = h("div", { class: "rdsel", role: "toolbar", "aria-label": "The words you selected", hidden: true, onpointerdown: (e) => e.preventDefault() }, noteB, hearB, here ? linkB : null);
  box.append(bar);
  const hide = () => { bar.hidden = true; };
  const on = () => {
    const s = getSelection();
    if (!s || s.isCollapsed || !s.rangeCount) return hide();
    const r = s.getRangeAt(0), q = s.toString().replace(/\s+/g, " ").trim();
    if (!art.contains(r.commonAncestorContainer) || q.length < 2) return hide();
    quote = q.length > 600 ? q.slice(0, 599).trimEnd() + "…" : q;
    const n = r.startContainer.nodeType === 1 ? r.startContainer : r.startContainer.parentElement;
    at = n && n.closest("[data-b] > li, [data-b]");
    noteB.hidden = !canNote(); hearB.hidden = !canHear() || !at;
    if (noteB.hidden && hearB.hidden && !here) return hide();
    bar.hidden = false;
    const rc = r.getBoundingClientRect(), w = bar.offsetWidth, top = box.querySelector(".rdbar").getBoundingClientRect().bottom;
    const y = rc.top - bar.offsetHeight - 8 < top + 4 ? rc.bottom + 8 : rc.top - bar.offsetHeight - 8;
    bar.style.top = Math.min(innerHeight - bar.offsetHeight - 8, y) + "px";
    bar.style.left = Math.max(8, Math.min(innerWidth - w - 8, rc.left + rc.width / 2 - w / 2)) + "px";
  };
  document.addEventListener("selectionchange", on);
  return { hide, place: () => { if (!bar.hidden) on(); }, shown: () => !bar.hidden, off() { document.removeEventListener("selectionchange", on); } };
}
// ---- read aloud: the hub makes the audio once per version with your ElevenLabs key (relay/report.py) and keeps it; here it
// plays, the paragraph being read softly marked and its word highlighted from ElevenLabs' own timings, kept in view. The
// player: previous, play, next, where it is, the whole report as a waveform (a tick at each section; press to go there),
// the time and the speed.
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
const mmss = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
const SPEEDS = [1, 1.25, 1.5, 0.75];
function readerVoice({ f, st, art, player, box, listenB, secs, secAt, onPart }) {
  let au = null, url = null, parts = [], audioId = null, raf = 0, cur = -1, curW = -1, gone = false, rate = 1, want = null, busy = false, peaks = null, dur = 0, drawnDone = -1, pendingB = -1;
  const cache = new Map();
  const bars = PHONE_READER.matches ? 56 : 120;
  const show_ = () => { player.hidden = false; box.classList.add("playing-bar"); if (listenB) listenB.classList.add("on"); };
  const elOf = (p) => { const b = art.querySelector(`[data-b="${p.b}"]`); return b && p.i != null ? b.querySelectorAll(":scope > li")[p.i] || b : b; };
  function ranges(k) {                              // each spoken word of part k as a range on the page, found in order
    if (cache.has(k)) return cache.get(k);
    const p = parts[k], el = elOf(p), out = [];
    if (el && (p.words || []).length) {
      const map = textMap(el);
      let at = 0;
      for (const w of p.words) {
        const core = p.text.slice(w[2], w[3]).replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
        const i = core ? map.all.indexOf(core, at) : -1;
        if (i < 0 || i - at > 240) { out.push(null); continue; }
        out.push(rangeIn(map, i, i + core.length)); at = i + core.length;
      }
    }
    cache.set(k, out);
    return out;
  }
  // what the voice says in the place of a table, a chart or code, said on the page above it too
  function says() {
    for (const p of parts) {
      if (!p.said) continue;
      const el = elOf(p);
      if (!el || (el.previousElementSibling && el.previousElementSibling.classList.contains("rdsays"))) continue;
      el.before(h("p", { class: "rdsays", "data-k": "reader-says" }, IC.listen(), `Read aloud says: “${p.text}”`));
    }
  }
  function show(k, wi) {
    if (k !== cur) {
      for (const x of art.querySelectorAll(".rdnow")) x.classList.remove("rdnow");
      cur = k; curW = -1;
      const el = k >= 0 && elOf(parts[k]);
      if (el) {
        el.classList.add("rdnow");
        const s_ = parts[k].said && el.previousElementSibling; if (s_ && s_.classList.contains("rdsays")) s_.classList.add("rdnow");
        const r = el.getBoundingClientRect(), top = box.querySelector(".rdbar").getBoundingClientRect().bottom;
        if (r.top < top + 12 || r.bottom > innerHeight - 96) el.scrollIntoView({ block: "center", behavior: stillMotion() ? "instant" : "smooth" });
      }
      onPart(el || null);
      paintNow();
    }
    if (wi !== curW && marks()) {
      curW = wi;
      const r = k >= 0 && wi >= 0 ? ranges(k)[wi] : null;
      if (r) CSS.highlights.set("rdword", new Highlight(r)); else CSS.highlights.delete("rdword");
    }
  }
  const partAt = (t) => { let k = -1; for (let i = 0; i < parts.length; i++) if (parts[i].start != null && parts[i].start <= t + 0.02) k = i; return k; };
  const wordAt = (k, t) => { const ws = k >= 0 ? parts[k].words || [] : []; let i = -1; for (let j = 0; j < ws.length; j++) if (ws[j][0] <= t + 0.02) i = j; return i; };
  const now = () => au ? au.currentTime : want != null ? want : 0;
  const total = () => (au && isFinite(au.duration) && au.duration) || dur;
  // the player's parts, made once; what changes is drawn in place
  const prevB = tipIb(IC.back, "Previous paragraph", { "data-k": "reader-prev", onclick: () => { const p = parts[cur]; go(p && now() - p.start > 2 ? cur : cur - 1); } });
  const playB = h("button", { class: "ib pp", type: "button", "data-k": "reader-play", "aria-label": "Play", title: "Play", "data-tip": "Play", onclick: () => toggle() }, IC.play());
  const nextB = tipIb(IC.fwd, "Next paragraph", { "data-k": "reader-next", onclick: () => go(Math.max(0, cur) + (cur < 0 ? 0 : 1)) });
  const nowEl = h("div", { class: "rdpnow", "data-k": "reader-now" }, h("b"), h("small"));
  const wave = h("div", { class: "rdwave", role: "slider", tabindex: "0", "aria-label": "Where in the report", "aria-valuemin": "0", "data-k": "reader-wave",
    onclick: (e) => { const r = wave.getBoundingClientRect(); seek(Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)) * total()); },
    onkeydown: (e) => { if (e.key === "ArrowRight" || e.key === "ArrowLeft") { e.preventDefault(); seek(Math.max(0, Math.min(total(), now() + (e.key === "ArrowRight" ? 5 : -5)))); } } });
  const timeEl = h("span", { class: "rdtime" });
  const speedB = h("button", { class: "rdspeed", type: "button", "data-k": "reader-speed", title: "Speed", "aria-label": "Speed: 1×", onclick: () => {
    rate = SPEEDS[(SPEEDS.indexOf(rate) + 1) % SPEEDS.length]; if (au) au.playbackRate = rate; speedB.textContent = `${rate}×`; speedB.setAttribute("aria-label", `Speed: ${rate}×`); } }, "1×");
  const msg = h("div", { class: "rdpmsg" });
  const controls = [prevB, playB, nextB, nowEl, wave, timeEl, speedB];
  function layout(m) {                              // the controls, or a message in their place (being made, a problem)
    show_();
    if (m) { fill(player, msg); fill(msg, ...m); return; }
    if (player.firstChild !== prevB) fill(player, ...controls);
  }
  function paintWave() {
    const d = total(), xs = [];
    let vs = peaks;
    if (!vs) {                                      // before the sound is decoded (or it is silent): how much is said in each slice
      vs = [];
      for (let i = 0; i < bars; i++) {
        const a = i / bars * d, b = (i + 1) / bars * d; let n = 0;
        if (d) for (const p of parts) for (const w of p.words || []) if (w[0] < b && w[1] > a) n += (w[3] - w[2]) * (Math.min(b, w[1]) - Math.max(a, w[0])) / Math.max(0.01, w[1] - w[0]);
        vs.push(n);
      }
      const top = Math.max(...vs) || 1; vs = vs.map((n) => 0.12 + 0.88 * n / top);
    }
    for (let i = 0; i < bars; i++) xs.push(h("i", { style: `height:${Math.round(4 + vs[i] * 26)}px` }));
    const ticks = d ? secs.map((x) => { const k = parts.findIndex((p) => { const el = elOf(p); return el && secAt(el) >= secs.indexOf(x); });
      return k >= 0 && parts[k].start != null ? h("span", { class: "tick", style: `left:${(parts[k].start / d * 100).toFixed(2)}%`, title: x.name }) : null; }) : [];
    fill(wave, ...xs, ...ticks); drawnDone = -1; paintNow();
  }
  function paintNow() {
    const t = now(), d = total(), done_ = d ? Math.floor(t / d * bars) : 0;
    if (done_ !== drawnDone) { [...wave.querySelectorAll("i")].forEach((b, i) => b.classList.toggle("done", i < done_)); drawnDone = done_; }
    wave.setAttribute("aria-valuemax", String(Math.round(d))); wave.setAttribute("aria-valuenow", String(Math.round(t))); wave.setAttribute("aria-valuetext", `${mmss(t)} of ${mmss(d)}`);
    timeEl.textContent = `${mmss(t)} / ${mmss(d)}`;
    const k = cur >= 0 ? cur : Math.max(0, partAt(t)), el = parts[k] && elOf(parts[k]), si = el ? secAt(el) : -1;
    nowEl.firstChild.textContent = si >= 0 ? secs[si].name : "Read aloud";
    nowEl.lastChild.textContent = parts.length ? `paragraph ${k + 1} of ${parts.length}` : "";
    const playing = au && !au.paused;
    fill(playB, playing ? IC.pause() : IC.play()); playB.setAttribute("aria-label", playing ? "Pause" : "Play"); playB.title = playB.dataset.tip = playing ? "Pause" : "Play";
  }
  function tick() {
    if (!au) return;
    const t = au.currentTime, k = partAt(t);
    show(k, wordAt(k, t));
    paintNow();
    raf = au.paused ? 0 : requestAnimationFrame(tick);
  }
  function seek(t) {
    if (!au) { want = t; cur = -1; paintNow(); return start(); }
    au.currentTime = t; cur = -1; tick();
  }
  const go = (k) => { if (!parts.length) return; k = Math.max(0, Math.min(parts.length - 1, k)); while (k < parts.length - 1 && parts[k].start == null) k++; seek((parts[k].start || 0) + 0.01); };
  function took(x) {                                 // the parts and their timings: the player can be drawn
    parts = x.parts || []; audioId = x.audio;
    dur = parts.reduce((m, p) => Math.max(m, ...(p.words || []).map((w) => w[1]), p.end || 0), 0);
    if (pendingB >= 0) { const j = parts.findIndex((p) => p.b >= pendingB); if (j >= 0 && parts[j].start != null) want = parts[j].start + 0.01; pendingB = -1; }
    says(); layout(); paintWave();
  }
  async function prime() {                           // made already: the player, without fetching the sound until Play
    try { const x = await api("GET", `/labs/${enc(LAB)}/report/listen?file=${enc(f.id)}`); if (!gone && x.status === "ready" && !au && !busy) took(x); } catch {}
  }
  async function start() {
    if (au) { au.play().catch(() => {}); return; }
    if (busy) return;
    busy = true;
    try {
      if (!audioId) {
        layout([h("span", { class: "rdpmsgt", text: "Getting the audio…" })]);
        let x;
        try { x = await api("POST", `/labs/${enc(LAB)}/report/listen`, { file: f.id }); }
        catch (e) { return fail(e.message || "That didn't work.", /ElevenLabs key/.test(e.message || "")); }
        while (!gone && x.status === "making") {
          layout([h("span", { class: "eqbars", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")),
            h("span", { class: "rdpmsgt working", "data-k": "reader-making", text: `Making the audio · paragraph ${Math.min(x.total, x.done + 1)} of ${x.total}` }),
            x.chars ? h("span", { class: "rdpmsgt dim", text: `Once, with about ${x.chars.toLocaleString()} of your ElevenLabs characters. Every replay is free.` }) : null]);
          await sleep(1200);
          try { x = await api("GET", `/labs/${enc(LAB)}/report/listen?file=${enc(f.id)}`); } catch {}
        }
        if (gone) return;
        if (x.status !== "ready") return fail(x.error || "Making the audio didn't work.", false, true);
        took(x);
      }
      let buf;
      try {
        const r = await fetch(`/files/${enc(audioId)}/original`, { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" });
        if (!r.ok) throw new Error("Couldn't load the audio. Press Listen again.");
        buf = await r.arrayBuffer();
      } catch (e) { return fail(e.message, false, true); }
      if (gone) return;
      url = URL.createObjectURL(new Blob([buf], { type: "audio/mpeg" }));
      au = new Audio(url); au.playbackRate = rate;
      au.addEventListener("play", () => { paintNow(); onPart(cur >= 0 ? elOf(parts[cur]) : null); if (!raf) raf = requestAnimationFrame(tick); });
      au.addEventListener("pause", () => { tick(); onPart(cur >= 0 ? elOf(parts[cur]) : null); });
      au.addEventListener("ended", () => { show(-1, -1); paintNow(); onPart(null); });
      au.addEventListener("loadedmetadata", () => { paintWave(); if (want != null) { au.currentTime = want; want = null; } });
      decode(buf);
      layout(); paintNow();
      au.play().catch(() => paintNow());             // a browser that wants a press first: the play button is there
    } finally { busy = false; }
  }
  async function decode(buf) {                       // the waveform from the sound itself; silence keeps the words' shape
    try {
      const C = window.AudioContext || window.webkitAudioContext; if (!C) return;
      const ctx = new C(), a = await ctx.decodeAudioData(buf.slice(0)); ctx.close();
      const ch = a.getChannelData(0), step = Math.max(1, Math.floor(ch.length / bars)), xs = [];
      for (let i = 0; i < bars; i++) { let m = 0; for (let j = i * step; j < Math.min(ch.length, (i + 1) * step); j += 16) m = Math.max(m, Math.abs(ch[j])); xs.push(m); }
      const top = Math.max(...xs);
      if (top > 0.01 && !gone) { peaks = xs.map((v) => v / top); paintWave(); }
    } catch {}
  }
  function fail(why, nokey, again) {
    layout([h("span", { class: "rdot fail", "aria-hidden": "true" }), h("span", { class: "rdpmsgt", role: "alert", "data-k": "reader-listen-error", text: why }),
      nokey ? h("button", { class: "btn small", type: "button", "data-k": "reader-listen-key", onclick: () => openKeys("elevenlabs", true) }, "Add your key") : null,
      again ? h("button", { class: "btn small", type: "button", "data-k": "reader-listen-again", onclick: () => start() }, "Try again") : null]);
  }
  function toggle() { if (au && !au.paused) au.pause(); else start(); }
  return {
    start, prime, toggle,
    playing: () => !!(au && !au.paused),
    from(el) {                                        // Read from here: the part that holds the selected words
      const k = parts.findIndex((p) => { const e = elOf(p); return e && (e === el || e.contains(el)); });
      if (k >= 0 && parts[k].start != null) return seek(parts[k].start + 0.01);
      const b = el && el.closest("[data-b]"), bi = b ? +b.dataset.b : -1;
      if (!parts.length) { want = null; pendingB = bi; return start(); }
      const j = parts.findIndex((p) => p.b >= bi); if (j >= 0) go(j);
    },
    stop() { gone = true; if (au) au.pause(); if (raf) cancelAnimationFrame(raf); if (url) URL.revokeObjectURL(url); if (marks()) CSS.highlights.delete("rdword"); },
  };
}
// ---- moments: when the hub says a result held up (every check passed) and this person sees it arrive, never on a page
// load, the result moves once: its checks tick in one by one, its number counts up past what it was and a Held up stamp
// lands; a new best (better than every earlier held-up value of its metric here) brings the moon, hopping onto the number.
// A loss, or a promising number not yet checked, doesn't move. Reduced motion, or View › Celebrations off: no motion,
// the state is drawn as it is.
const CELEB_KEY = "bm_celebrate";
const celebrate = () => { try { return localStorage.getItem(CELEB_KEY) !== "off"; } catch { return true; } };
const stillMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const heldUp = (x) => !!(x && x.status === "survived" && !x.decided_by);       // the checks' own call, not a person's over them
const SEEN_HELD = (lab) => "bm_seen_held_" + lab;
function seenHeld(lab) { try { const x = JSON.parse(localStorage.getItem(SEEN_HELD(lab)) || "[]"); return new Set(Array.isArray(x) ? x : []); } catch { return new Set(); } }
function keepHeld(lab, set) { try { localStorage.setItem(SEEN_HELD(lab), JSON.stringify([...set].slice(-400))); } catch {} }
// the value a held-up result is about: its arm's mean, the metric's name, which way is better, and what it was before
function heldValue(x) {
  const t = x && x.gates && x.gates.code && x.gates.code.test, st = x && x.stats, A = t && st && st.arms && st.arms[t.arm];
  if (!A || A.mean == null || !isFinite(A.mean)) return null;
  const fixed = t.bar != null, B = !fixed && st.arms[t.baseline];
  const was = fixed ? Number(t.bar) : B && B.mean != null && isFinite(B.mean) ? B.mean : null;
  return { v: A.mean, hi: !!t.higher, metric: (x.test && x.test.metric) || "", was, bar: fixed };
}
// a new best: better than every earlier held-up value of the same metric in this notebook, and there was one to beat
function newBest(c) {
  const me = heldValue(idea(c.idea));
  if (!me || !me.metric) return false;
  const i = NB.cells.indexOf(c);
  const earlier = NB.cells.slice(0, i).filter((k) => k.kind === "verdict" && k.idea !== c.idea && heldUp(idea(k.idea)))
    .map((k) => heldValue(idea(k.idea))).filter((y) => y && y.metric === me.metric);
  return earlier.length > 0 && earlier.every((y) => me.hi ? me.v > y.v : me.v < y.v);
}
// the held-up result's number, large, on a bar from where it was; and its stamp
function heldHead(x) {
  const hv = heldValue(x);
  if (!heldUp(x) || !hv) return null;
  const vals = [hv.v, hv.was].filter((v) => v != null && isFinite(v));
  const unit = vals.every((v) => v >= 0 && v <= 1), lo = Math.min(0, ...vals);
  const top = Math.max(...vals.map(Math.abs)), mag = top > 0 ? 10 ** Math.floor(Math.log10(top)) : 1;
  const hiV = unit ? 1 : Math.ceil(top * 1.15 / mag) * mag || 1;
  const pos = (v) => Math.max(0, Math.min(100, (v - lo) / (hiV - lo) * 100)).toFixed(1), end = (v) => String(Number(v.toPrecision(3)));
  // as it arrives it moves from where it was: up from the bottom when higher is better, down from the old value when lower is
  const from = hv.hi || hv.was == null ? lo : hv.was;
  return h("div", { class: "vhead", "data-k": "vhead-" + x.id },
    h("div", { class: "vnum" }, h("span", { class: "vbig", "data-from": String(from), text: num(hv.v) }), hv.metric ? h("span", { class: "vmetric", text: hv.metric }) : null),
    h("div", { class: "vfill", role: "img", "aria-label": `${num(hv.v)}${hv.was != null ? `, ${hv.bar ? "the bar" : "was"} ${num(hv.was)}` : ""}` },
      h("i", { style: `width:${pos(hv.v)}%`, "data-from": pos(from) }), hv.was != null ? h("span", { class: "vwas", style: `left:${pos(hv.was)}%` }) : null),
    h("div", { class: "vscale" }, h("span", { text: end(lo) }), hv.was != null ? h("span", { text: `${hv.bar ? "bar" : "was"} ${num(hv.was)}` }) : null, h("span", { text: end(hiV) })),
    h("span", { class: "vstamp", "data-k": "vstamp-" + x.id }, IC.check(), "Held up"));
}
let momentSeq = -1;                    // the notebook opening these were primed for
const momentWait = new Map();          // idea → the cell watched until it comes into sight
const momentPlaying = new Set();       // cells moving now: a live redraw waits for them
let momentEye = null;
function moments() {
  if (!NB || !LAB || ui.chain) return;
  const lab = LAB, seen = seenHeld(lab), held = NB.cells.filter((c) => c.kind === "verdict" && heldUp(idea(c.idea)));
  if (momentSeq !== nbSeq) {           // opened (or the page loaded): what has held up already is seen, and stays still
    momentSeq = nbSeq; momentWait.clear(); if (momentEye) momentEye.disconnect();
    for (const c of held) seen.add(c.idea);
    keepHeld(lab, seen);
    return;
  }
  if (!momentEye) momentEye = new IntersectionObserver((es) => {
    for (const e of es) {
      if (!e.isIntersecting) continue;
      const id = e.target.dataset.cell, c = NB && NB.cells.find((k) => k.id === id);
      momentEye.unobserve(e.target);
      if (!c || !momentWait.has(c.idea)) continue;
      momentWait.delete(c.idea);
      if (!heldUp(idea(c.idea))) continue;            // overruled (or no longer held) while it waited out of sight: still
      const s_ = seenHeld(LAB); if (s_.has(c.idea)) continue;
      s_.add(c.idea); keepHeld(LAB, s_);
      if (!document.hidden && celebrate() && !stillMotion()) playMoment(e.target, c);
    }
  }, { threshold: 0.6 });
  for (const c of held) {
    if (seen.has(c.idea)) continue;
    const el = document.getElementById("c-" + c.id);
    if (!el) continue;
    const was = momentWait.get(c.idea);
    if (was === el) continue;
    if (was) momentEye.unobserve(was);
    momentWait.set(c.idea, el); momentEye.observe(el);
  }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && NB) moments(); });
function playMoment(cell, c) {
  const kinds = [], anims = [];
  const run = (el, frames, o) => { if (!el) return null; const a = el.animate(frames, { fill: "backwards", easing: "ease-out", ...o }); anims.push(a); return a; };
  momentPlaying.add(cell);
  // 4 · the checks tick in, one after another, then the verdict's line
  const checks = [...cell.querySelectorAll(".pchecks .pchk")];
  checks.forEach((k, i) => { run(k, [{ opacity: 0.3 }, { opacity: 1 }], { duration: 250, delay: 250 + i * 330 });
    run(k.querySelector(".m"), [{ clipPath: "inset(0 100% 0 0)", transform: "scale(.6)" }, { clipPath: "inset(0 0 0 0)", transform: "scale(1)" }], { duration: 300, delay: 250 + i * 330 }); });
  let t = 250 + checks.length * 330 + 100;
  if (checks.length) kinds.push("checks");
  run(cell.querySelector(".pstatus"), [{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }], { duration: 400, delay: t });
  t += 300;
  // 1 · the number counts up as the bar fills past where it was, then the stamp lands
  const head = cell.querySelector(".vhead"), big = head && head.querySelector(".vbig"), bar = head && head.querySelector(".vfill i"), stamp = head && head.querySelector(".vstamp");
  if (head) {
    kinds.push("count", "stamp");
    const fin = big.textContent, m = fin.match(/^(-?)(\d+)(?:\.(\d+))?$/), D = 900, from = Number(big.dataset.from) || 0;
    run(bar, [{ width: bar.dataset.from + "%" }, { width: bar.style.width }], { duration: D, delay: t, easing: "cubic-bezier(.2,.7,.3,1)" });
    if (m) {
      const v = Number(fin), dec = (m[3] || "").length;
      setTimeout(() => { const t0 = performance.now();
        requestAnimationFrame(function step(now) { const k = Math.min(1, (now - t0) / D), e = 1 - Math.pow(1 - k, 3);
          big.textContent = k < 1 ? (from + (v - from) * e).toFixed(dec) : fin; if (k < 1 && big.isConnected) requestAnimationFrame(step); }); }, t);
      big.textContent = from.toFixed(dec);
    }
    t += D + 120;
    run(stamp, [{ opacity: 0, transform: "scale(1.8) rotate(-8deg)" }, { opacity: 1, transform: "scale(.96) rotate(-4deg)", offset: 0.7 }, { opacity: 1, transform: "scale(1) rotate(-4deg)" }],
      { duration: 420, delay: t, easing: "cubic-bezier(.2,1.5,.4,1)" });
    t += 420;
    // 3 · a new best: the moon hops onto the number three times, a dotted trail behind it, and the number glows once
    if (big && newBest(c)) { kinds.push("moon"); t = moonHop(head, big, t, anims); }
  }
  document.dispatchEvent(new CustomEvent("bm:moment", { detail: { idea: c.idea, kinds } }));
  setTimeout(() => { momentPlaying.delete(cell); if (NB) draw({ live: true }); }, t + 100);
}
function moonHop(head, big, delay, anims) {
  const hr = head.getBoundingClientRect(), nr = big.getBoundingClientRect();
  const tx = nr.left - hr.left + nr.width / 2 - 13, ty = nr.top - hr.top - 24, sx = -8;
  const moon = h("span", { class: "vmoon", "aria-hidden": "true" }, ICON.mark(26));
  const trail = s("svg", { class: "vtrail", "aria-hidden": "true" }), path = s("path", { d: "", fill: "none", stroke: "currentColor", "stroke-width": "2", "stroke-linecap": "round", "stroke-dasharray": "0 7" });
  trail.append(path); head.append(trail, moon);
  const hops = [sx, sx + (tx - sx) * 0.45, sx + (tx - sx) * 0.8, tx], hts = [48, 26, 12], D = 1400;
  moon.style.transform = `translate(${sx}px, ${ty}px)`;
  setTimeout(() => {
    const t0 = performance.now(); let d = "";
    requestAnimationFrame(function f(now) {
      const k = Math.min(1, (now - t0) / D), seg = Math.min(2, Math.floor(k * 3)), u = k * 3 - seg;
      const x = hops[seg] + (hops[seg + 1] - hops[seg]) * u, y = ty - Math.sin(Math.PI * u) * hts[seg];
      moon.style.transform = `translate(${x}px, ${y}px) rotate(${k * 360}deg)`;
      d += (d ? " L" : "M") + (x + 13).toFixed(1) + " " + (y + 13).toFixed(1); path.setAttribute("d", d);
      if (k < 1 && moon.isConnected) return requestAnimationFrame(f);
      moon.style.transform = `translate(${tx}px, ${ty}px)`;
      const g = big.animate([{ boxShadow: "0 0 0 0 transparent", background: "transparent" }, { boxShadow: "0 0 0 6px color-mix(in srgb, var(--green) 18%, transparent)", background: "color-mix(in srgb, var(--green) 12%, transparent)", offset: 0.2 },
        { boxShadow: "0 0 0 14px transparent", background: "transparent" }], { duration: 1400, easing: "ease-out" });
      anims.push(g);
      setTimeout(() => { moon.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 400 }).onfinish = () => { moon.remove(); trail.remove(); }; }, 1200);
    });
  }, delay);
  return delay + D + 1700;
}
function emptyCell() {
  const ags = agentsIn(), rt = NB.lab.runtime;
  const hint = !ags.length && !rt ? "Add an agent and connect a machine, then ask your first question in the box at the bottom"
    : !ags.length ? "Add an agent, or write code with + Code"
    : !rt ? "Connect a machine so code can run. Agents can read papers already: ask one in the box at the bottom, or + Paper"
    : ags.some(selfRunning) ? "Ready. Ask an agent in the box at the bottom; + Idea locks a test before any result" : "Your agents work when you open their app. Ask one in the box at the bottom";
  return cell("empty", { run: h("span", { class: "runbtn", "aria-hidden": "true", style: "opacity:.5" }, IC.play()), n: " " }, h("div", { class: "box" }, h("div", { class: "empty", text: hint })));
}

// ---- an agent's task: what it was asked, what it found, the quotes the hub checked
// ------------------------------------------------------------------ narration first, the work under it (relay/narrate.py)
// Each agent step says what it is for and how it went, in words, from the hub's record (the agent's own `say` lines,
// else lines the hub works out). Its code, output, stats and traceback fold under "Show work". What waits on the
// person is lifted out of the fold, into the words, so it never sits under code. A person's own cells stay as they are.
// The lead's steps are the main thread; other agents' steps are compact lines with their name. Colours: docs/colour.md.
const NARRATED = new Set(["task", "check", "run", "experiment", "datacheck"]);
const narrates = (c) => !!(c && c.narration && NARRATED.has(c.kind) && !who(c.by).person);
const STATE_SAY = { need: "Needs you", work: "Working now", paused: "Paused", ok: "Done", fail: "Failed", plain: "" };
const FAIL_WORD = /^(failed|stuck|couldn|it doesn|it partly|stopped|declined|paused)/i;
function sayMark(st) {
  if (st === "stopped") return h("span", { class: "smk", "aria-hidden": "true" }, h("span", { class: "chdot" }));   // stopped by a person: grey, at rest
  const k = { ok: ["ok", "check"], fail: ["no", "x"], work: ["wk", "work"], need: ["need", "need"] }[st];
  return k ? h("span", { class: "smk " + k[0], "aria-hidden": "true" }, IC[k[1]]()) : h("span", { class: "smk " + (st === "paused" ? "paused" : "dim"), "aria-hidden": "true", text: st === "paused" ? "‖" : "·" });
}
// what a step waits for, in words: the question it asked (and whom), the run it proposed
function needWords(c, held) {
  const q = openAsks(c).slice(-1)[0];
  if (liveClose(c) && !q) return ["Needs you", `${nm(c.by)} ${(c.closing_ask.choices || []).length ? "asks you to choose" : "proposes"}: ${c.closing_ask.text.replace(/^Needs from you:\s*/i, "")}`];
  if (q && held && q.to === ME.handle) return ["Needs you", `${nm(c.by)} asks you: “${q.text}”`];    // the question stays here; its buttons are above
  if (q) return q.to === ME.handle ? ["Needs you", q.went_ahead ? "your answer, below. It went ahead without it." : "your answer, below. It waits for it."] : ["Waiting", `on ${nm(q.to)}'s answer.`];
  return ["Needs you", c.narration.outcome || ""];
}
// who gave a task, when it isn't the hub or the agent itself: the task's words are theirs
const giverOf = (c) => c.kind === "task" && c.giver && c.giver !== c.by && c.giver !== "relay" && !c.chore ? c.giver : null;
function sayBlock(c, side, held) {
  const n = c.narration, st = c.status === "stopped" ? "stopped" : n.state;
  let [word, out] = [STATE_SAY[st], n.outcome || ""];
  if (st === "need") [word, out] = needWords(c, held);
  else if (st === "work") out = n.progress || out;
  if (st === "stopped") [word, out] = ["", stoppedWords(c)];
  const shown = (st === "fail" || st === "paused") && FAIL_WORD.test(out) || st === "ok" || st === "work" || st === "plain" ? null : word;   // a word the line doesn't already say
  const avCls = "sm" + (c.status === "working" ? " busy" : c.status === "stuck" && !c.on_run ? (c.narration && c.narration.state === "need" ? " need" : " stuck") : "");
  // a task's first line is its giver's words (a person's ask, or the line an agent said as it handed the task on): the
  // giver's face leads it, and the agent's face leads its answer under it, so your words never read as the agent's
  const speaker = n.intent_given ? n.intent_by || c.by : giverOf(c);
  const asker = c.helpers && c.helpers.length || !speaker || speaker === c.by || speaker === "relay" ? null : speaker;
  const answerer = asker ? [avatar(c.by, avCls), side ? h("b", { class: "sayby", text: nm(c.by) }) : h("span", { class: "vh", text: nm(c.by) + ": " })] : [];
  return h("div", { class: `say ${side ? "other" : "lead"}${asker ? " handed" : ""}` },
    h("p", { class: "sayline" }, avatar(asker || c.by, asker ? "sm" : avCls), side ? h("b", { class: "sayby", text: asker ? nmYou(asker) : nm(c.by) }) : h("span", { class: "vh", text: (asker ? nmYou(asker) : nm(c.by)) + ": " }),
      h("span", { class: "intent" }, ...tidy(c.helpers && c.helpers.length ? chasing(c) : n.intent || ""))),
    st === "work" && !out ? h("p", { class: "outcome s-work keepline" }, ...answerer, h("span", { class: "keepon", text: `${nm(c.by)} is working on it · ${KEEP_GOING}` })) : null,
    out || shown ? h("p", { class: "outcome s-" + st + (/^Held:/.test(out) ? " held" : "") },     // held while stopped: grey
      ...answerer, st !== "ok" && st !== "plain" ? sayMark(st) : null,
      h("span", null, h("span", { class: "vh", text: !shown && word ? word + ": " : "" }),
        shown ? h("b", { class: "sword", text: word + (out ? (st === "need" && word === "Waiting" ? " " : ": ") : "") }) : null,
        ...(() => { const m = /^(Failed|Paused|Stopped|Stuck|Held):\s*/.exec(out);           // its own first word, in the state's colour
          return m ? [h("b", { class: "sword", text: m[0] }), ...tidy(out.slice(m[0].length))] : tidy(out); })(),
        held ? h("span", { class: "heldup" }, " · ", h("button", { class: "link", type: "button", "data-k": "held-" + c.id, onclick: () => toBar(c.id) }, held)) : null,
        st === "work" ? h("span", { class: "keepon", text: ` · ${KEEP_GOING}` }) : null)) : null,
    n.next && !held ? h("p", { class: "nextline", text: n.next }) : null,
    c.kind === "experiment" && c.approved_by && c.status !== "proposed" ? h("p", { class: "answered" }, h("span", { class: "smk ok", "aria-hidden": "true" }, IC.check()),
      h("span", { text: `${who(c.approved_by).you ? "You" : nm(c.approved_by)} approved it` })) : null);
}
// a question that was answered: one line, "You approved: …" or "You answered: …" (the whole question on hover)
function answeredLines(c) {
  const th = c.thread || [], out = [];
  for (const q of th) if (q.kind === "ask" && !q.open && q.answer) { const a = th.find((x) => x.id === q.answer); if (a) out.push([q, a]); }
  return out.slice(-2).map(([q, a]) => { const yes = goAhead(a.text) || /^approve/i.test(a.text || "");
    return h("p", { class: "answered", title: q.text }, h("span", { class: "smk ok", "aria-hidden": "true" }, IC.check()),
      h("b", { text: `${a.by === "relay" ? "Autopilot" : nmYou(a.by)} ${yes ? "approved" : "answered"}: ` }), h("span", { text: short(yes ? q.text : a.text, 160) })); });
}
const workToggle = (key, open, id) => h("button", { class: "ct", type: "button", "data-k": key, "aria-expanded": String(open), "aria-controls": id, title: open ? "Hide work" : "Show work", "aria-label": open ? "Hide work" : "Show work",
  onclick: () => { open ? ui.open.delete(key) : ui.open.add(key); draw(); } }, IC.code());
// a narrated cell's own tools (Reply, Show work) lead its toolbar
function leadTools(body, ...btns) {
  const b = btns.filter(Boolean);
  if (!b.length) return;
  let t = body.querySelector(":scope > .ctools");
  if (!t) { t = h("div", { class: "ctools", role: "toolbar", "aria-label": "Cell actions" }); body.prepend(t); }
  t.prepend(...b);
}
// a cell drawn as before becomes: its words, what waits on the person, Show work, and (opened) everything it had
function narrated(c, el, side) {
  const body = el && el.querySelector(":scope > .cbody");
  if (!body) return el;
  const key = "work-" + c.id, open = ui.open.has(key);
  const keep = [...body.children].filter((k) => k.matches(".ctools, .hiddenline, .confirm"));
  const lift = [...body.querySelectorAll("[data-lift]")].filter((k) => !k.parentElement.closest("[data-lift]"));
  for (const k of lift) k.remove();
  const rest = [...body.children].filter((k) => !keep.includes(k));
  for (const k of rest) k.remove();
  const tools = body.querySelector(":scope > .ctools"); if (tools) tools.classList.remove("byside");
  el.classList.add("said", side ? "by-other" : "by-lead", "s-" + c.narration.state);
  const held = ui.held && ui.held.get(c.id);
  if (held) {                                   // its controls are in the Needs you bar: here, one line that points up to them
    body.append(sayBlock(c, side, held), ...answeredLines(c)); leadTools(body, rest.length ? workToggle(key, open, "w-" + c.id) : null);
    if (open && rest.length) body.append(h("div", { class: "workbody", id: "w-" + c.id }, ...rest));
    for (const k of keep) if (k.matches(".confirm")) body.append(k);
    return el;
  }
  const talking = lift.some((k) => k.classList.contains("talk"));
  const reply = !talking && mayReply(c) && !c.narration.stuck ? h("button", { class: "ct", type: "button", "data-k": "reply-" + c.id, title: "Reply", "aria-label": "Reply", onclick: () => openReply(c, null) }, IC.reply()) : null;
  const said_ = lift.some((k) => k.classList.contains("runres")) ? { ...c, narration: { ...c.narration, outcome: "", state: "plain", next: null } } : c;     // the result says how it went
  body.append(sayBlock(said_, side), ...(talking ? [] : answeredLines(c)), ...lift); leadTools(body, reply, rest.length ? workToggle(key, open, "w-" + c.id) : null);
  if (open && rest.length) body.append(h("div", { class: "workbody", id: "w-" + c.id }, ...rest));
  for (const k of keep) if (k.matches(".confirm")) body.append(k);
  return el;
}
// a batch of files checked in one go (inspect_data on forty clips) is one step: one line, the checks under Show work
function dcGroups() {
  const out = [];
  let g = null;
  for (const c of NB.cells) {
    if (c.kind === "datacheck" && narrates(c) && g && g[0].task === c.task && g[0].by === c.by && g[0].step === c.step) { g.push(c); continue; }
    g = c.kind === "datacheck" && narrates(c) ? [c] : null;
    if (g) out.push(g);
  }
  return out.filter((x) => x.length > 1);
}
const dcKey = (g) => "work-dc-" + g[0].id;
// what a checked file is, for the one-line table: a model's own files (weights, config, tokenizer) get their version and
// size, never column stats; tables their rows; other data its length or size
const MODEL_FILE = /(^|\/)(config|generation_config|tokenizer|tokenizer_config|special_tokens_map|added_tokens|vocab|merges|preprocessor_config)\.(json|txt|model)$|(^|\/)tokenizer\.model$|\.(safetensors|bin|pt|pth|ckpt|gguf|onnx)$/i;
function dcWhat(k) {
  const name = k.name || "";
  if (k.model || MODEL_FILE.test(name)) return "model";
  return k.check === "table" || /\.(csv|tsv|jsonl|json|parquet|feather|arff)$/i.test(name) ? "table" : "data";
}
const dcWarn = (k) => k.check === "error" || /(^|\n)Watch out/.test(k.words || "");
function dcRows(g) {
  const by = new Map();
  for (const k of g) {
    const what = dcWhat(k), key = what + "|" + (k.dataset || "");
    if (!by.has(key)) by.set(key, { what, dataset: k.dataset || "", files: [] });
    by.get(key).files.push(k);
  }
  const order = { data: 0, model: 1, table: 2 };
  return [...by.values()].sort((x, y) => order[x.what] - order[y.what]).map((r) => {
    const fs = r.files, bad = fs.filter(dcWarn), broke = fs.filter((k) => k.check === "error");
    const label = r.what === "model" ? (r.dataset ? `${r.dataset} model files` : "Model files")
      : r.what === "table" ? (fs.every((k) => k.source === "run") ? "Result tables" : r.dataset ? `${r.dataset} tables` : "Tables") : (r.dataset || "Data files");
    const bytes = fs.reduce((t, k) => t + (Number(k.size) || Number((k.report || {}).size) || 0), 0);
    let fine;
    if (r.what === "model") {
      const recs = [...new Set(fs.map((k) => k.record).filter(Boolean))];
      fine = [recs.length === 1 ? `version ${String(recs[0]).slice(0, 7)}` : recs.length > 1 ? `${recs.length} versions` : "version not recorded", bytes ? `${sizeWord(bytes)} in all` : null];
    } else if (r.what === "table") {
      const rows = fs.reduce((t, k) => t + (Number((k.report || {}).rows) || 0), 0), dup = fs.reduce((t, k) => t + (Number((k.report || {}).duplicates) || 0), 0);
      fine = [rows ? `${rows.toLocaleString("en-US")} rows` : null, rows ? (dup ? `${dup.toLocaleString("en-US")} repeated` : "no repeated rows") : null];
    } else {
      const secs = fs.reduce((t, k) => t + (k.audio ? Number((k.report || {}).duration) || 0 : 0), 0);
      fine = [secs ? `${dur(secs)} of sound` : null, !secs && bytes ? `${sizeWord(bytes)} in all` : null];
    }
    const word = broke.length ? "Couldn't read" : bad.length ? "Look at it" : "Fine";
    const said = bad.length ? `${listWords(bad.slice(0, 3).map((k) => k.friendly || k.name))}${bad.length > 3 ? ` and ${bad.length - 3} more` : ""}` : fine.filter(Boolean).join(", ");
    return { label, n: fs.length, word, tone: bad.length ? "fail" : "ok", said };
  });
}
// a batch of files checked in one go: who checked, one headline ("13 files checked. All usable."), a small table by what
// the files are, and the per-file checks and the raw words one press away each
function dcGroupCell(g, n, side) {
  const first = g[0], key = dcKey(g), open = ui.open.has(key), raw = ui.open.has("dcraw-" + first.id), id = "dc-" + first.id;
  const bad = g.filter(dcWarn);
  const said = g.find((k) => k.narration.intent_given), given = [...g].reverse().find((k) => k.narration.outcome_given);
  const tone = bad.length ? "fail" : "ok";
  const headline = `${plural(g.length, "file")} checked. ${bad.length ? `${bad.length} to look at.` : "All usable."}`;
  const rows = dcRows(g);
  return h("section", { class: `cell said ${side ? "by-other" : "by-lead"} s-${tone}`, id: "c-" + id, tabindex: "-1", "data-cell": id },
    h("div", { class: "gut" }, gutNum(n, tick())),
    h("div", { class: "cbody" }, sayBlock({ ...first, narration: { intent: said ? said.narration.intent : "Checked the data", state: "plain", outcome: "", next: null } }, side),
      h("p", { class: "rhead", "data-k": "dc-head-" + first.id }, h("span", { class: "rdot " + tone, "aria-hidden": "true" }), h("span", { text: headline })),
      h("table", { class: "t rtab dctab" }, h("thead", null, h("tr", null, h("th", { text: "What" }), h("th", { class: "num", text: "Files" }), h("th", { text: "Check" }))),
        h("tbody", null, ...rows.map((r) => h("tr", null, h("td", { text: r.label }), h("td", { class: "num", text: String(r.n) }),
          h("td", null, h("span", { class: "rstate" }, h("span", { class: "rdot " + r.tone, "aria-hidden": "true" }), r.word), r.said ? ` · ${r.said}` : ""))))),
      given ? h("p", { class: "rcap", text: given.narration.outcome }) : null,
      h("div", { class: "rlinks" },
        h("button", { class: "link", type: "button", "data-k": key, "aria-expanded": String(open), onclick: () => { open ? ui.open.delete(key) : ui.open.add(key); draw(); } }, open ? "Hide every file" : "Show every file"),
        h("button", { class: "link", type: "button", "data-k": "dcraw-" + first.id, "aria-expanded": String(raw), onclick: () => { raw ? ui.open.delete("dcraw-" + first.id) : ui.open.add("dcraw-" + first.id); draw(); } }, raw ? "Hide the raw check output" : "Raw check output")),
      raw ? h("pre", { class: "out wrap", "data-k": "dcraw-out-" + first.id, text: g.map((k) => k.words || "").join("\n\n") }) : null));
}
// the plan, pinned at the top: the steps (done, you are here, next) and, in this step, each piece of work from the
// record: what it is, how it stands, why it failed and what comes next. Catch me up asks the lead where things stand.
// what each colour means: one meaning each, and words always go with it (docs/colour.md)
const COLOURS = [["need", "Blue", "Needs you: a question, an approval or a choice that only you can make. The bar at the top and the Ask box turn blue with it."],
  ["work", "Amber", "Working now: a run or a task going right now, with its real numbers. Also paused at a limit: it goes on once the limit allows."], ["ok", "Green", "Done, and it held up."],
  ["fail", "Red", "Failed, or didn't hold. The reason is in words, and what happens next when something is queued."],
  ["dim", "Grey", "Folded detail: code, output, stats and tracebacks under Show work."], ["ink", "Ink", "Everything else: ordinary text."]];
function coloursSheet() {
  sheet({ title: "What the colours mean", yes: null, no: "Close", wide: true, body: [
    h("p", { class: "hint", text: "Each colour means one thing, and a word or mark always goes with it. An agent's own colour is only on its name." }),
    h("dl", { class: "colours" }, ...COLOURS.flatMap(([k, name, says]) => [h("dt", null, h("span", { class: "cdot c-" + k, "aria-hidden": "true" }), name), h("dd", { text: says })]))] });
}
// what an agent is asking this person, from the notebook alone: the question, the buttons that answer it (its own
// options, or the choices of the show it came with) and the cell it sits in, newest first. However long the code above
// it, the Needs you bar at the top is drawn from this.
// the same question, from the same agent, answered already (on this task or another): what you said then
const sameQ = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
function answeredBefore(cells, by, text, not) {
  const want = sameQ(text);
  if (!want) return null;
  let best = null;
  for (const c of cells) {
    if (c.by !== by) continue;
    const th = c.thread || [];
    for (const q of th) {
      if (q.kind !== "ask" || q.open || q.id === not || !q.answer || sameQ(q.text) !== want) continue;
      const a = th.find((x) => x.id === q.answer);
      if (a && (!best || (a.at || 0) > best.at)) best = { text: a.text, at: a.at || 0 };
    }
  }
  return best;
}
// a button that would start a run that no longer waits for an OK (it ran, failed, was declined or replaced): what
// happened to it, said in place of the button doing nothing
function runGone(o, cells) {
  if (!o.action || o.action.kind !== "approve_run") return null;
  const r = (cells || NB.cells).find((k) => k.kind === "experiment" && k.id === o.action.ref);
  if (!r || r.status === "proposed") return null;
  return r.status === "declined" ? "That run was declined" : ["stopped", "superseded"].includes(r.status) && !r.started ? "That run was replaced or stopped before it ran"
    : r.status === "stopped" ? "That run was stopped" : r.status === "failed" ? "That run already ran, and failed"
    : r.status === "done" ? "That run already ran" : "That run already started";
}
function asksFor(cells, me) {
  const out = [];
  for (const c of cells) {
    if (!["waiting", "working", "done"].includes(c.status)) continue;     // asksLive: a done task's question stays answerable
    for (const q of c.thread || []) {
      if (q.kind !== "ask" || !q.open || q.settled || q.to !== me) continue;
      const sh = (c.shows || []).find((s) => s.ask === q.id && s.open), b = sh && sh.blocks.find((k) => k.type === "choices");
      out.push({ cell: c.id, task: c.task, by: c.by, ask: q.id, text: b ? b.prompt : q.text, at: q.at, proposal: q.proposal || null, blocking: !!q.blocking, forRun: q.for_run || null,
        again: q.proposal ? null : answeredBefore(cells, c.by, b ? b.prompt : q.text, q.id),
        options: b ? b.options.map((o, i) => runGone(o, cells) ? null : { label: o.label, show: sh.id, i, primary: !!o.primary,
            ...(o.action && o.action.kind === "approve_run" ? { run: o.action.ref } : {}) }).filter(Boolean)     // a start button whose run no longer waits: left out
          : (q.options || []).map((o, i) => ({ label: o, i })) });
    }
  }
  return out.sort((a, b) => b.at - a.at);
}
function taskChecks(c) {
  const src = c.claims.filter((k) => k.kind === "source");
  const out = [];
  if (src.length) {
    const bad = src.filter((k) => !["verified", "abstract"].includes(k.status));
    out.push(chk(`${c.id}-q`, bad.length ? "fail" : "pass", bad.length ? `${bad.length} quote${bad.length > 1 ? "s" : ""} not found` : "quotes found in the sources",
      bad.length ? "The hub opened each source itself and didn't find these words there." : "The hub opened each source itself and found these exact words." + (src.some((k) => k.status === "abstract") ? " Some sources were read from their abstract only." : "")));
    const ret = src.filter((k) => k.source && k.source.retracted);
    out.push(chk(`${c.id}-r`, ret.length ? "fail" : "pass", ret.length ? "cites a retracted paper" : "none retracted", ret.length ? `Retracted: ${ret[0].source.title}.` : "No source it quotes is marked retracted."));
  }
  for (const k of c.checks) out.push(h("a", { class: "chk", href: `#c-t${k.task}`, onclick: (e) => { e.preventDefault(); jump(`t${k.task}`); } },
    m(k.status !== "done" ? "waiting" : k.verdict === "holds" ? "pass" : k.verdict === "fails" ? "fail" : "close"), ` ${k.by} ${k.status !== "done" ? "is checking" : k.verdict === "holds" ? "checked it" : k.verdict === "fails" ? "says it fails" : "partly agrees"}`));
  return out;
}
// ---- a quote, and where it says it: one press shows the words around it, as the hub cut them from the very text it
// opened (a page, a paper, a run's output), the quoted words marked. Read once per task (GET /tasks/{n}/claims).
const ctxOf = new Map();                         // task → Map(claim id → claim with its context) | "loading" | an Error
function quoteBlock(c, k) {
  const found = ["verified", "abstract", "run"].includes(k.status), key = "ctx-" + k.id, open = !!k.id && ui.open.has(key);
  const src = k.kind === "run" ? h("span", null, "from ", k.source && k.source.ref && NB.labels && NB.labels[k.source.ref] ? runLink(k.source.ref, NB.labels[k.source.ref]) : "a run's output")
    : sourceLink(k.source);
  const btn = found && k.id && c.task != null ? h("button", { class: "link", type: "button", "data-k": key, "aria-expanded": String(open),
    onclick: () => quoteContext(c.task, key, k.id) }, open ? "Fold" : "In source") : null;
  const fromPar = k.source && k.source.from_lab ? h("a", { class: "sub-cite", href: `#n/${enc(k.source.from_lab)}`,
    onclick: (e) => { e.preventDefault(); go(`n/${enc(k.source.from_lab)}`); }, text: `from ${k.source.from_lab_name || "parent"} ↗` }) : null;
  return h("blockquote", null, found ? h("mark", { text: k.quote }) : h("span", { text: k.quote }),
    h("span", { class: "src" }, src, fromPar ? [" · ", fromPar] : null, found ? null : h("span", { class: "no", text: " · words not found in it" }), btn ? " · " : null, btn),
    open ? excerpt(c.task, k) : null);
}
function quoteContext(task, key, id) {
  if (ui.open.has(key)) { ui.open.delete(key); draw(); return; }
  ui.open.add(key);
  const had = ctxOf.get(task);
  if (!had || had instanceof Error || (had instanceof Map && !had.has(id))) {     // never read, failed, or redone since: read again
    ctxOf.set(task, "loading");
    const lab = LAB;
    api("GET", `/tasks/${task}/claims`).then((list) => ctxOf.set(task, new Map((list || []).map((x) => [x.id, x]))), (e) => ctxOf.set(task, e))
      .finally(() => { if (LAB === lab && NB) draw(); });
  }
  draw();
}
function excerpt(task, k) {
  const got = ctxOf.get(task);
  if (!got || got === "loading") return h("div", { class: "excerpt", role: "status", "aria-live": "polite", text: "Opening it…" });
  if (got instanceof Error) return h("div", { class: "excerpt", role: "alert" }, h("span", { class: "err", text: got.message || "That didn't open." }));
  const x = got.get(k.id), cx = x && x.context, ev = x && x.evidence;
  if (!cx || !cx.match) return h("div", { class: "excerpt", text: "The hub kept no text around these words." });
  const opened = ev && ev.opened ? `${ev.abstract_only ? "Abstract, opened" : "Opened"} ${stamp(ev.opened)}` : null;
  return h("div", { class: "excerpt", role: "status", "aria-live": "polite", "data-k": "excerpt-" + k.id },
    h("p", null, cx.before ? `${cx.cut_before ? "…" : ""}${cx.before}${/[\s([“"'‘-]$/.test(cx.before) ? "" : " "}` : "", h("mark", { text: cx.match }),
      cx.after ? `${/^[\s.,;:!?)\]”"'’-]/.test(cx.after) ? "" : " "}${cx.after}${cx.cut_after ? "…" : ""}` : ""),
    opened ? h("span", { class: "when", text: opened }) : null);
}
// ---- Stop any cell (relay/tasks.py stop): the notebook's head, whoever gave the task, or the agent's own person
const mayStop = (c) => isPerson() && NB.me.member && (isHead() || c.giver === ME.handle || (AGENTS[c.by] && AGENTS[c.by].person === ME.handle));
const stopBtn = (c) => { const lab = LAB, task = c.task;
  return runBtn("Stop", here(lab, press(async () => { await api("POST", `/tasks/${task}/stop`); return "Stopped. What it wrote so far is kept."; })), "stop", "stop-" + c.id); };
const stoppedWords = (c) => `Stopped by ${c.stopped_by === ME.handle ? "you" : nm(c.stopped_by || NB.lab.head)}${c.stopped_at ? ` at ${hhmm(c.stopped_at)}` : ""}. What it wrote so far is kept.`;
// a lead that split its question into parts (relay/chain.py helpers): one row each, a face, the part, who, its state
const HELPER_STATE = { done: ["green", "Done"], working: ["amber", "Running"], waiting: ["grey", "Queued"], stuck: ["red", "Stuck"], stopped: ["grey", "Stopped"] };
const chasing = (c) => { const t = String((c.question && c.question.text) || "").replace(/\?$/, "");
  const m = /^Where is (the missing .+)$/i.exec(t);
  return `Chasing ${m ? m[1] : /^What explains the rest$/i.test(t) ? "what explains the rest" : `question ${c.question ? c.question.label : ""}`.trim()}, in ${c.helpers.length} part${c.helpers.length === 1 ? "" : "s"}`; };
function helpersBlock(c) {
  let k = 0;
  const finished = c.helpers.filter((x) => x.status === "done").length, lim = NB.chain || {};
  const rows = c.helpers.map((x) => { const [tone, word] = HELPER_STATE[x.status] || ["grey", x.status], id = `t${x.task}`;
    const num = (ui.nums && ui.nums.get(id)) || (ui.lastNums && ui.lastNums.get(id));
    const whom = x.by === c.by ? `helper ${++k}` : nm(x.by);
    return h("div", { class: "hrow", "data-k": `helper-${x.task}` }, avatar(x.by, "sm"),
      h("span", { class: "hwhat" }, short(String(x.what || "").replace(/\.$/, ""), 110), h("span", { class: "dim", text: ` · ${whom}` })),
      h("span", { class: "hstate" }, h("span", { class: "chdot " + tone, "aria-hidden": "true" }), word,
        NB.cells.some((y) => y.id === id) ? [" · ", h("a", { class: "lk", href: "#c-" + id, onclick: (e) => { e.preventDefault(); jump(id); } }, num ? `cell [${num}]` : "its cell")] : null)); });
  const limits = lim.budget != null ? ` · inside the chain's limits (${cash(lim.budget)}, ${lim.hours < 1 ? Math.round(lim.hours * 60) + " min" : +lim.hours.toFixed(1) + " h"})` : "";
  return h("div", { class: "helpers", "data-lift": "", "data-k": "helpers-" + c.id }, h("div", { class: "hrows" }, ...rows),
    h("p", { class: "hsum", text: `${c.helpers.length} helper${c.helpers.length === 1 ? "" : "s"} · ${finished} done${limits}. Only ${nm(c.by)} gathers and signs off.` }));
}
function taskCell(c, n) {
  const x = c.idea && idea(c.idea), p = NB.people[c.by];
  const open = c.status === "waiting" || c.status === "working";
  const hosted = p && p.runs;
  const run = !isPerson() ? null : c.status === "working" && mayStop(c) ? stopBtn(c)
    : c.status === "waiting" && hosted && !holds(c) && !NB.lab.paused ? runBtn("Run it now", press(() => api("POST", `/tasks/${c.task}/run`)), "go", "run-" + c.id) : null;
  const onRun = c.status === "stuck" && c.on_run;           // stuck only on its own run: it waits, it didn't fail
  const mark = c.status === "done" ? tick(c.seconds) : onRun ? (c.on_run.next ? gmark("ok", "check", `done, went on to task ${c.on_run.next}`) : gmark("dim", "wait", "waits on its run"))
    : c.status === "stuck" ? (c.narration && c.narration.state === "paused" ? gmark("paused", "wait", "paused") : c.narration && c.narration.state === "need" ? gmark("need", "need", "needs you") : cross("stuck"))
    : c.status === "working" ? star()
    : c.status === "waiting" ? (holds(c) || openAsks(c).some((q) => q.to === ME.handle) ? gmark("need", "need", "needs you") : gmark("dim", "wait", "waiting"))
    : c.status === "dropped" ? gmark("dim", "dash", "dropped") : c.status === "stopped" ? gmark("dim", "dash", "stopped") : null;
  const [what, more] = folded(c.what, "what-" + c.id, 8);
  const quotes = c.claims.filter((k) => (k.kind === "source" || k.kind === "run") && k.quote).map((k) => quoteBlock(c, k));
  const yours = open && isPerson() && c.by === ME.handle;
  const waits = yours ? null : c.status === "waiting" ? (c.reach === "asks" ? `${nm(c.by)} picks this up when you open its app and ask it to check BouncingMoon.` : hosted ? "Waiting to start." : `Waiting for ${nm(c.by)}.`) : null;
  const checks = c.status === "done" ? taskChecks(c) : [];
  return cell(c.id, { cls: x ? "" : "gap", run, n, mark },
    cmdBox((narrates(c) && giverOf(c)) || c.by, x ? [kw("test:"), ` ${iname(x)}`, "\n"] : null, ...tidy(what)), more,     // the ask, under its giver's name (an agent's own cell says who does it above)
    c.status === "working" ? (c.asking ? h("div", { class: "live", role: "status" }, h("span", { class: "spin", "aria-hidden": "true", text: "●" }), h("span", { text: `Waiting for ${c.asking.to === ME.handle ? "your" : nm(c.asking.to) + "'s"} answer` }))
      : going(`${nm(c.by)} ${c.quiet ? "has been quiet for a while" : c.doing ? `is on it: ${c.doing}` : "is working on it"}`)) : null,
    c.status === "working" && c.progress && !c.asking ? h("pre", { class: "out wrap dim", text: c.progress }) : null,
    waits ? h("div", { class: "live", text: waits }) : null,
    modelLine(c),
    c.status === "stuck" ? h("div", { class: "outp" }, h("p", null, h("b", { class: "no", text: "Stuck. " }), ...tidy(c.result || ""))) : c.status === "stopped" ? h("p", { class: "outcome s-stopped" }, sayMark("stopped"), h("span", { text: stoppedWords(c) })) : proseOut(firstAnswer(c), c.id),
    c.helpers ? helpersBlock(c) : null,
    c.results_in && !(c.shows || []).some((x) => x.open) ? [resultsIn(c), ...planFold(c)] : showBlocks(c), closingAsk(c),
    taskFix(c), holds(c) ? holdActs(c) : null,
    quotes.length ? h("div", { class: "outp" }, ...quotes) : null,
    checks.length ? h("div", { class: "checks" }, ...checks) : null,
    talkBlock(c),
    yours ? submitLine(c, x) : null, saidLine(c.id + "-"));
}
// a plan whose work went on in other cells (notebook.py Followed): where its results came in leads, the plan folds under it
function resultsIn(c) {
  const r = c.results_in, no = ui.nums && ui.nums.get(r.cell);
  return h("div", { class: "resin", "data-k": "resin-" + c.id, "data-lift": "" },
    h("p", { class: "resin-hd" }, h("span", { class: "resin-st" }, h("span", { class: "yq-dot green", "aria-hidden": "true" }), "Results came in"), " · ",
      h("a", { href: "#c-" + r.cell, "data-k": "resin-go-" + c.id, "data-numfor": r.cell, onclick: (e) => { e.preventDefault(); jump(r.cell); } }, no ? `cell [${no}]` : "a later cell")),
    h("p", { class: "resin-line", text: r.line }));
}
function planFold(c) {
  const key = "plan-" + c.id, open = ui.open.has(key), r = c.results_in;
  const lists = (c.shows || []).flatMap((x) => x.blocks.filter((b) => b.type === "checklist"));
  const first = lists[0], said = first ? (first.title || `${first.items.length} step${first.items.length === 1 ? "" : "s"}`) : "";
  const crashed = r.failed ? ` · ${r.failed} run${r.failed === 1 ? "" : "s"} failed on the way` : "";
  return [h("div", { class: "planwrap", "data-lift": "" }, h("button", { class: "link quiet planfold", type: "button", "data-k": key, "aria-expanded": String(open),
    onclick: () => { open ? ui.open.delete(key) : ui.open.add(key); draw(); } }, `${open ? "▾" : "▸"} The plan when it started${said ? ": " + said : ""}${crashed}`),
    open ? showBlocks(c) : null)];
}
// it ended asking to go ahead in words (no buttons of its own): Approve sends "Approve" back on the task, and the hub
// turns that into "submit the run you proposed"; Not yet just puts the question away on this device
const NOTYET = "relay-notyet";
const notYet = () => { try { return new Set(JSON.parse(localStorage.getItem(NOTYET) || "[]")); } catch { return new Set(); } };
const notYetAt = () => { try { return JSON.parse(localStorage.getItem(NOTYET + "-at") || "{}"); } catch { return {}; } };
function markNotYet(lab, task) {
  const s_ = notYet(), at = notYetAt(); s_.add(`${lab}:${task}`); at[`${lab}:${task}`] = Date.now() / 1000;
  try { localStorage.setItem(NOTYET, JSON.stringify([...s_].slice(-200))); localStorage.setItem(NOTYET + "-at", JSON.stringify(Object.fromEntries(Object.entries(at).slice(-200)))); } catch {}
  draw();
}
// Approve under a finished task: the hand-offs it stands for, by id, so it OKs exactly those (talk.py)
// a pick among the options a finished task ended with: the option's own words go back to its agent
const choiceBody = (o) => ({ text: `Go with option ${o.n}: ${o.text}.` });
const approveBody = (a) => (a && a.handoffs && a.handoffs.length ? { text: "Approve", ok: a.handoffs } : { text: "Approve" });
// the closing ask leads Needs you while it still asks for something: not when a newer ask of its agent stands for it,
// nor once every run and hand-off it asks about was decided (relay/talk.py closing_settled)
const liveClose = (c) => !!(c.closing_ask && !c.closing_ask.older && !c.closing_ask.settled);
const upper = (t) => String(t || "").replace(/^./, (m) => m.toUpperCase());
function closingAsk(c) {
  const a = c.closing_ask;
  if (!a || !mayReply(c) || !(isHead() || c.giver === ME.handle)) return null;
  if (a.settled) return h("p", { class: "answered", "data-k": "settled-" + c.id, title: a.text, "data-lift": "" },     // done detail: grey, a word with it
    h("span", { class: "dim", text: `Nothing to approve now. ${upper(a.settled)}.` }));
  if (notYet().has(`${LAB}:${c.task}`)) {               // put away: a quiet trace, and a way back
    const at = notYetAt()[`${LAB}:${c.task}`], key = `${LAB}:${c.task}`;
    return h("p", { class: "hint", "data-k": "notyet-" + c.id, "data-lift": "" }, `You said not yet${at ? ` · ${hhmm(at)}` : ""} `,
      h("button", { class: "link", type: "button", "data-k": "notyet-undo-" + c.id, onclick: () => { const s_ = notYet(); s_.delete(key); try { localStorage.setItem(NOTYET, JSON.stringify([...s_])); } catch {} draw(); } }, "Show the question again"));
  }
  const lab = LAB, task = c.task;
  if ((a.choices || []).length) {                        // "choose one: (1) … (2) …": a button for each option
    return h("div", { class: "topts askclose", "aria-label": short(a.text, 160), "data-lift": "" },
      h("span", { class: "tbtns" },
        ...a.choices.map((o, i) => h("button", { class: "btn small" + (i ? "" : " primary"), type: "button", title: o.text, "data-k": `close-pick-${o.n}-${c.id}`,
          onclick: here(lab, press(async () => { const x = await api("POST", `/tasks/${task}/reply`, choiceBody(o)); return { text: x.said || `Sent: ${o.label}`, whole: true }; })) }, o.label)),
        h("button", { class: "btn small", type: "button", "data-k": "close-no-" + c.id, onclick: () => markNotYet(lab, task) }, "Not yet")));
  }
  return h("div", { class: "topts askclose", "aria-label": short(a.text, 160), "data-lift": "" },
    h("span", { class: "tbtns" },
      h("button", { class: "btn small primary", type: "button", "data-k": "close-yes-" + c.id, onclick: here(lab, press(async () => { const x = await api("POST", `/tasks/${task}/reply`, approveBody(a)); return { text: x.said || "Approved", whole: true }; })) }, "Approve"),
      h("button", { class: "btn small", type: "button", "data-k": "close-no-" + c.id, onclick: () => markNotYet(lab, task) }, "Not yet")));
}
// a task given to you: say what you found, here (the same finish an agent's tools use)
function submitLine(c, x) {
  return h("div", { class: "checks", "data-lift": "" }, h("span", { text: c.kind === "check" ? "Yours to check" : "Yours to do" }),
    h("button", { class: "link", type: "button", "data-k": "submit-" + c.id, onclick: () => submitResult(c, x) }, c.kind === "check" ? "Give your verdict" : "Submit your result"));
}
async function submitResult(c, x) {
  const result = area({ rows: "6", maxlength: "20000", placeholder: c.kind === "check" ? "What you checked and what you found" : "What you found, with your sources" });
  const check = c.kind === "check";
  const pick = check ? select([["holds", "It holds"], ["partly", "It partly holds"], ["fails", "It doesn't hold"]], "holds")
    : x ? select([["supports", `Supports ${x.label}`], ["refutes", `Refutes ${x.label}`], ["inconclusive", "Inconclusive"]], "supports") : null;
  const stuck = h("input", { type: "checkbox", id: `f${++uid}` });
  const ok = await sheet({ title: check ? "Your verdict" : "Your result", yes: "Submit", busy: "Submitting…", wide: true,
    body: [h("blockquote", { text: short(c.what, 300) }), field(check ? "What you found" : "Your result", result),
      pick ? field(check ? "Verdict" : "What it shows", pick) : null,
      h("label", { class: "check hint", for: stuck.id }, stuck, "I'm stuck: the result says why")],
    run: () => {
      if (!result.value.trim()) throw new Error(stuck.checked ? "Say why you're stuck." : "Write what you found.");
      return api("POST", `/tasks/${c.task}/finish`, { result: result.value.trim(), stuck: stuck.checked,
        ...(pick && !stuck.checked ? (check ? { verdict: pick.value } : { finding: pick.value }) : {}) });
    } });
  if (ok) { done("t" + c.task, stuck.checked ? "Marked stuck" : "Submitted"); }
}

// ---- a second opinion: another agent opened the work itself and says whether it holds
const VERDICT = { holds: ["holds", "ok"], fails: ["doesn't hold", "no"], partly: ["partly holds", "warn"] };
function checkCell(c, n) {
  const x = c.idea && idea(c.idea);
  const mark = c.status === "done" ? tick(c.seconds) : c.status === "stuck" && c.on_run ? gmark("dim", "wait", "waits on its run") : c.status === "stuck" ? cross("stuck") : c.status === "working" ? star() : c.status === "waiting" ? gmark("dim", "wait", "waiting") : null;
  const v = VERDICT[c.verdict];
  const mine = who(c.by).company, theirs = c.of_by && who(c.of_by).company;
  return cell(c.id, { cls: "gap", n, mark },
    cmdBox(c.by, kw("check:"), ` ${x ? iname(x) : (() => { const of = NB.cells.find((k) => k.task === c.of && k.kind === "task"); return of ? tname(of) : "the work"; })()}`, c.of_by ? h("span", { class: "c", text: `   # ${nm(c.of_by)}'s work` + (mine && theirs ? mine !== theirs ? `, checked from ${COMPANY[mine]}` : ", same company" : "") }) : null),
    c.status === "working" ? going(`${nm(c.by)} is checking it${c.doing ? `: ${c.doing}` : ""}`) : null,
    c.status === "waiting" && c.by !== ME.handle ? h("div", { class: "live", text: c.reach === "asks" ? `${nm(c.by)} picks this up when you open its app.` : `Waiting for ${nm(c.by)}.` }) : null,
    c.status === "done" || c.status === "stuck" ? h("div", { class: "outp" }, h("p", null, v ? h("b", { class: v[1], text: `${nm(c.by)}: ${v[0]}. ` }) : h("b", { class: "no", text: "Stuck. " })), ...foldProse(c.result, c.id)) : null,
    ...(c.claims || []).filter((k) => (k.kind === "source" || k.kind === "run") && k.quote).map((k) => quoteBlock(c, k)),
    showBlocks(c), taskFix(c), holds(c) ? holdActs(c) : null, talkBlock(c),
    (c.status === "waiting" || c.status === "working") && isPerson() && c.by === ME.handle ? submitLine(c, x) : null);
}

// ---- an idea: the claim and its test, in the words it was locked with
const barWords = (v) => String(Number(Number(v).toPrecision(10)));     // a fixed bar as declared: 80, 0.75 (the hub's bar_words)
function ideaCell(c, n) {
  const x = idea(c.idea);
  if (!x) return null;
  const t = x.test;
  const pad = (k) => k.padEnd(9);
  // a fixed bar: one arm against a number, said as the hub says it
  const vs = t && t.bar != null ? [pad("bar"), `${t.higher ? "above" : "below"} `, h("span", { class: "n", text: barWords(t.bar) })] : t ? [pad("current"), t.baseline] : null;
  const spec = t ? ["\n\n", pad("new"), t.arm, "\n", ...vs, "\n", pad("metric"), t.metric, h("span", { class: "c", text: `   # ${t.higher ? "higher" : "lower"} is better` }), "\n",
    pad("runs"), h("span", { class: "n", text: String(t.seeds) }), t.bar != null ? " seeds" : " seeds each",
    t.predicted != null ? ["\n", pad("expect"), h("span", { class: "n", text: signed(t.predicted * (t.higher ? 1 : -1), 3) })] : null] : null;
  const can = isPerson() && NB.me.member && x.status !== "withdrawn", ags = agentsIn();
  const run = can && ags.length && x.status === "untested" ? runBtn(`Test “${iname(x)}”`, () => testIdea(x), "go", "run-" + c.id) : null;
  const lockLine = t ? h("div", { class: "lock", title: `Numbers recorded before this moment can never count toward this idea.` }, ICON.lock(),
    x.declared_at ? `Test locked ${hhmmss(x.declared_at)}${new Date(x.declared_at * 1000).toDateString() === new Date().toDateString() ? "" : ", " + day(x.declared_at)}, before any run` : `Test locked before any run`) : null;
  const noTest = x.status === "withdrawn" ? h("div", { class: "checks" }, h("span", null, `Withdrawn${x.reason ? ` · ${x.reason.replace(/^Withdrawn by /, "by ").replace(/\.$/, "")}` : ""}. Out of play, kept in the record.`))
    : !t ? h("div", { class: "checks" }, h("span", null, "No test locked: only sources can settle it.")) : null;
  const det = "det-" + c.id, open = ui.open.has(det), [sw, rest] = plainStatus(x), tone = standing(x)[1];
  const judged = NB.cells.some((k) => k.kind === "verdict" && k.idea === x.id);       // its result cell carries the marks
  return cell(c.id, { cls: "gap", run, n, mark: h("span", { class: "mk " + tone, text: x.label }) },
    h("p", { class: "iwho" }, t ? "The idea, as locked" : "The idea", x.from && idea(x.from) ? [" · refines ", cellLink(x.from, iname(idea(x.from)))] : null),
    h("p", { class: "isay", text: x.text }),
    relockLine(x.relock),
    backLine(x),
    x.status === "withdrawn" ? null : h("p", { class: "pstatus " + tone, "data-k": "istatus-" + x.id }, h("b", { text: sw }), " ", rest),
    countReadyLine(x) || runReadyLine(x),
    x.status === "withdrawn" ? noTest : judged ? h("div", { class: "pchecks" }, h("button", { class: "link pdet", type: "button", "data-k": det, "aria-expanded": String(open),
      onclick: () => { open ? ui.open.delete(det) : ui.open.add(det); draw(); } }, open ? "Hide details" : "Details")) : plainChecks(x, det),
    h("div", { class: "pdetails", id: "d-" + c.id, hidden: open ? null : "" },
      cmdBox(x.by, kw("idea"), x.bar ? " --key" : "", "\n", x.text, x.from && idea(x.from) ? ["\n", kw("refines:"), " ", cellLink(x.from, idea(x.from).label), ` ${iname(idea(x.from))}`] : null,
        x.why ? ["\n", h("span", { class: "c", text: `# ${x.why}` })] : null, spec),
      lockLine, x.status === "withdrawn" ? null : noTest),
    subnotebookLines(x.id));
}
// a test a person locked that nothing will run yet (ideas.py run_state): with autopilot off, one tap gives its lead the
// run; a lead that works only when its person asks it is said so, instead of a task nobody reads
function runReadyLine(x) {
  const st = x.run_ready;
  if (!st || !isPerson() || !NB.me.member) return null;
  if (!st.can) return h("p", { class: "runready", "data-k": "runready-" + x.id }, gmark("need", "need", "needs you"),
    ` Ready to run · ${nm(st.lead)} only works when its person asks it`);
  return h("p", { class: "runready", "data-k": "runready-" + x.id }, gmark("need", "need", "needs you"), " Ready to run · ",
    h("button", { class: "link", type: "button", "data-k": "runask-" + x.id, onclick: here(LAB, press(async () => {
      const r = await api("POST", `/hypotheses/${enc(x.id)}/run-locked`, {}); return `Asked ${nm(r.lead)} to run it`; })) }, `Ask ${nm(st.lead)} to run it`));
}
// a run with numbers this locked test measures that doesn't count yet (ideas.py count_run): proposed after the test was
// locked, and not linked to it then. The test waits for it (relay/hypotheses.py); its head counts it with one tap, and
// every run like it counts with it, so the button says how many
function countReadyLine(x) {
  const st = x.count_ready;
  if (!st || !isPerson() || !isHead()) return null;
  const title = st.title.length > 60 ? st.title.slice(0, 59).trimEnd() + "…" : st.title, more = (st.runs || 1) - 1;
  return h("p", { class: "runready", "data-k": "countready-" + x.id }, gmark("need", "need", "needs you"), " A run measures it · ",
    h("button", { class: "link", type: "button", "data-k": "countrun-" + x.id, title: st.title, onclick: here(LAB, press(async () => {
      const r = await api("POST", `/hypotheses/${enc(x.id)}/count-run`, { run: st.run });
      const n = (r.counted || []).length;
      return n > 1 ? `Counted ${n} runs toward its test` : "Counted toward its test"; })) },
      `Count “${title}”` + (more > 0 ? ` and ${more} more like it` : "")));
}
const signOffAnyway = (relock, step) => sheet({ title: "Sign off with the old test?", yes: "Sign off anyway", busy: "Signing off…",
  body: [...relock.map((w) => h("p", { text: w })), h("p", { class: "hint", text: "If you sign off now, the results are judged against the test as it was locked." })], run: step });
// relay/hypotheses.py relock: the plan changed after this test was locked, and nothing has counted toward it yet
const relockLine = (words) => words ? h("div", { class: "lock relock", role: "status" }, gmark("need", "need", "needs you"), h("span", { text: words })) : null;
// relay/hypotheses.py backwards_words: the locked test counts the unusual way round (a higher damage wins). A locked test
// never changes and can't be withdrawn: the way out is a new idea locked the right way round, and its verdict says which way counted
const backLine = (x) => x.backwards && x.status !== "withdrawn" ? h("div", { class: "lock relock", role: "status", "data-k": "backwards-" + x.id },
  gmark("need", "need", "needs you"), h("span", { text: `${x.backwards} A locked test can't change: if that's not what you meant, lock a new idea the other way round. This one's result will say which way it counted.` })) : null;

// ---- an idea whose test is being drafted: one sentence you change in place. Each part is a dropdown of the run's own
// arms and metrics, said in plain words (the hub's `words`: what the drafter said, else what the run's code says, else
// the name humanised); the names themselves are what gets locked (ideas.py edit, the same PUT and the same checks)
const gainNum = (v) => { v = Number(v); if (Number.isInteger(v) && Math.abs(v) < 1e15) return String(v); const a = Math.abs(v);
  return a >= 1e-6 && a < 1e15 ? v.toFixed(6).replace(/0+$/, "").replace(/\.$/, "") : v.toPrecision(6); };
const testComplete = (f) => !!(f && f.metric && f.arm && (f.fixed != null || (f.baseline && f.arm !== f.baseline)) && (f.higher === true || f.higher === false) && Number.isInteger(f.seeds));
// a code name as words; one that is still a code word (one or two characters) says it is a setting of the run
const nameWords = (c, n) => { const w = ((c.words || {})[n] || String(n || "").replace(/[_\-.]+/g, " ")).trim(); return /^[A-Za-z0-9]{1,2}$/.test(w) ? `the “${w}” setting` : w; };
const TYPE_NAME = "\u0001";
// what a redraft from a note changed (ideas.py _landed), one line per part, in the words the sentence uses
const REV_WORDS = {
  metric: (c, ch) => ["Measured by ", h("b", { text: nameWords(c, ch.now) }), ch.was ? [" ", h("s", { text: nameWords(c, ch.was) })] : null],
  arm: (c, ch) => ["Tests ", h("b", { text: nameWords(c, ch.now) }), ch.was ? [" ", h("s", { text: nameWords(c, ch.was) })] : null],
  baseline: (c, ch) => ch.now ? ["Compared against ", h("b", { text: nameWords(c, ch.now) }), ch.was ? [" ", h("s", { text: nameWords(c, ch.was) })] : null] : null,
  fixed: (c, ch) => ch.now != null ? ["Compared against a fixed bar of ", h("b", { text: gainNum(ch.now) }), ch.was != null ? [" ", h("s", { text: gainNum(ch.was) })] : null]
    : ["No fixed bar now", ch.was != null ? [" ", h("s", { text: gainNum(ch.was) })] : null],
  higher: (c, ch) => [h("b", { text: ch.now === false ? "Lower" : "Higher" }), " is better ", h("s", { text: ch.now === false ? "higher" : "lower" })],
  seeds: (c, ch) => [h("b", { text: `${ch.now} runs` }), ch.was != null ? [" ", h("s", { text: `${ch.was} runs` })] : null],
  predicted: (c, ch) => ch.now != null ? ["A gain of about ", h("b", { text: gainNum(ch.now) }), ch.was != null ? [" ", h("s", { text: gainNum(ch.was) })] : null]
    : ["No gain expected", ch.was != null ? [" ", h("s", { text: gainNum(ch.was) })] : null],
  sentence: (c, ch) => ["The idea now reads ", h("b", { text: `“${short(ch.now, 140)}”` })],
};
const fromNote = (rv) => !rv.note ? "" : rv.asker === ME.handle ? " · from your note" : ` · from ${nm(rv.asker)}'s note`;
function revisionLine(c) {
  const rv = c.revision;
  if (!rv) return null;
  const by = rv.by ? nm(rv.by) : "The hub", face = rv.by ? avatar(rv.by, "sm") : null, when = h("span", { class: "dim", text: ` · ${hhmm(rv.at)}${fromNote(rv)}` });
  if (rv.kept) {
    const f = c.fields || {}, against = f.fixed != null ? `a fixed bar of ${gainNum(f.fixed)}` : nameWords(c, f.baseline);
    const why = rv.why ? `“${short(rv.why, 240)}”`
      : !rv.by && f.metric ? `${!rv.asker || rv.asker === ME.handle ? "Your" : nm(rv.asker) + "'s"} note didn't change any part of the test. It already compares ${nameWords(c, f.arm)} with ${against} on ${nameWords(c, f.metric)}, over ${f.seeds} runs.` : null;
    return h("div", { class: "rev", "data-k": "rev-" + c.id }, face, h("div", { class: "t" }, h("b", { text: `${by} kept it as it was` }), when, why ? h("span", { class: "dim why", text: why }) : null));
  }
  const items = (rv.changes || []).map((ch) => REV_WORDS[ch.field] ? REV_WORDS[ch.field](c, ch) : null).filter(Boolean);
  const n = items.length;
  if (!n) return null;
  return h("div", { class: "rev", "data-k": "rev-" + c.id }, face, h("div", { class: "t" }, h("b", { text: `${by} changed ${n === 1 ? "1 thing" : `${n} things`}` }), when,
    h("ul", null, ...items.map((x) => h("li", null, ...[].concat(x))))));
}
// what the person asked, as they wrote it: their message (when the idea says it in other words) or their latest note
const askedNote = (c) => { const ns = c.notes || [], last = ns[ns.length - 1];
  return last && String(last.text).split(/\s+/).join(" ") !== String(c.text).split(/\s+/).join(" ") ? last : null; };
function draftIdeaCell(c) {
  const f = { ...c.fields }, may = isPerson() && (c.by === ME.handle || isHead()), lab = LAB, id = c.id;
  const revising = ui.revising && ui.revising.has(id), drafting = c.status === "drafting" || revising;
  // the parts the last redraft changed: a dotted blue line under each, until a part is picked by hand
  const moved = new Set(!drafting && c.revision ? (c.revision.changes || []).map((x) => x.field === "fixed" ? "baseline" : x.field) : []);
  const chg = (k) => moved.has(k) ? " chg" : "";
  // the hub made some of it up from weak signals (a metric nobody named, arms read off the sentence): the person picks those first
  const guessed = drafting ? [] : (c.guessed || []), weak = guessed.length > 0;
  const save = (body) => here(lab, async () => { try { await api("PUT", `/idea-drafts/${enc(id)}`, body); refresh(); } catch (x) { toast(x.message || "That didn't save."); refresh(); } })();
  const off = !may || drafting;
  const ch_ = c.choices || {}, arms = ch_.arms || [], metrics = ch_.metrics || [];
  const typing = (k) => ui.typing === `${k}-${id}`;
  // one part of the sentence: a dropdown of names in plain words, or (Type another name…) a short box for a name of your own
  const part = (k, names, label) => {
    names = [...new Set([...names, f[k]].filter(Boolean))];
    if (typing(k) || (!names.length && k !== "baseline")) {
      const el = input({ value: f[k] || "", "aria-label": label, maxlength: "80", disabled: off || null, "data-k": `df-${k}-${id}`, class: "inpick" + (guessed.includes(k) ? " guess" : "") + chg(k),
        style: `width:${Math.max(4, String(f[k] || "").length + 2)}ch` });
      el.addEventListener("input", () => { el.style.width = `${Math.max(4, el.value.length + 2)}ch`; });
      el.addEventListener("change", () => { ui.typing = null; if (el.value.trim()) save({ [k]: el.value.trim() }); else draw(); });
      el.addEventListener("keydown", (e) => { if (e.key === "Escape") { ui.typing = null; draw(); } });
      return el;
    }
    const opts = names.map((n) => [n, nameWords(c, n), n !== nameWords(c, n) ? n : ""]);
    const el = select([...opts, [TYPE_NAME, "Type another name…"]], f[k], { "aria-label": label + (guessed.includes(k) ? " (a guess: pick it)" : ""), disabled: off || null,
      "data-k": `df-${k}-${id}`, class: "inpick" + (guessed.includes(k) ? " guess" : "") + chg(k) });
    el.addEventListener("change", () => { if (el.value === TYPE_NAME) { ui.typing = `${k}-${id}`; draw(); const t = app.querySelector(`[data-k="df-${k}-${CSS.escape(id)}"]`); if (t) t.focus(); return; } save({ [k]: el.value }); });
    return el;
  };
  const arm = part("arm", arms, "The way that should win");
  const dir = select([["1", "higher"], ["0", "lower"]], f.higher === false ? "0" : "1", { "aria-label": "Which way is better", disabled: off || null, "data-k": "df-higher-" + id, class: "inpick" + chg("higher") });
  dir.addEventListener("change", () => save({ higher: dir.value === "1" }));
  const metric = part("metric", metrics, "The metric");
  // what it should beat: another arm the run measures, or a fixed bar (a number the arm must clear)
  const barOn = f.fixed != null || ui.barFor === id;
  let against;
  if (typing("baseline")) against = [part("baseline", [], "The way it should beat")];
  else {
    const others = [...new Set([...arms, f.baseline].filter((a) => a && a !== f.arm))];
    const none = !barOn && !f.baseline;
    const b = select([...(none ? [["", "pick one"]] : []), ...others.map((n) => ["b:" + n, nameWords(c, n), n !== nameWords(c, n) ? n : ""]), ["bar", "a fixed bar of"], [TYPE_NAME, "Type another name…"]],
      barOn ? "bar" : none ? "" : "b:" + f.baseline,
      { "aria-label": "What it should beat" + (guessed.includes("baseline") ? " (a guess: pick it)" : ""), disabled: off || null, "data-k": "df-baseline-" + id, class: "inpick" + (guessed.includes("baseline") ? " guess" : "") + chg("baseline") });
    b.addEventListener("change", () => {
      if (b.value === TYPE_NAME) { ui.typing = `baseline-${id}`; draw(); const t = app.querySelector(`[data-k="df-baseline-${CSS.escape(id)}"]`); if (t) t.focus(); return; }
      if (b.value === "bar") { ui.barFor = id; draw(); const t = app.querySelector(`[data-k="df-bar-${CSS.escape(id)}"]`); if (t) t.focus(); return; }
      if (!b.value) return;
      ui.barFor = null; save({ baseline: b.value.slice(2) });
    });
    const n = barOn ? input({ value: f.fixed != null ? gainNum(f.fixed) : "", inputmode: "decimal", "aria-label": "The fixed bar it must clear", placeholder: "number", disabled: off || null,
      "data-k": "df-bar-" + id, class: "inpick num", style: `width:${Math.max(6, String(f.fixed != null ? gainNum(f.fixed) : "").length + 3)}ch` }) : null;
    if (n) n.addEventListener("change", () => { const v = n.value.trim(); n.setCustomValidity(v && Number.isFinite(Number(v)) ? "" : "The bar is a number, like 0.8.");
      if (!n.reportValidity()) return; ui.barFor = null; save({ fixed: Number(v) }); });
    against = [b, n ? " " : null, n];
  }
  const seedOpts = [...new Set([3, 5, 8, 10, 20, 30, f.seeds].filter((x) => Number.isInteger(x)))].sort((a, b) => a - b).map((x) => [String(x), `${x} runs`]);
  const runs = select(seedOpts, String(f.seeds || 5), { "aria-label": "Runs per arm", disabled: off || null, "data-k": "df-seeds-" + id, class: "inpick" + chg("seeds") });
  runs.addEventListener("change", () => save({ seeds: Number(runs.value) }));
  const said = h("p", { class: "sentence tsent", "data-k": "sentence-" + id }, "It passes if ", arm, " gets a ", dir, " ", metric, " than ", ...against, ", over ", runs, " each",
    f.predicted != null ? [", by about ", h("span", { class: chg("predicted").trim() || null, text: gainNum(f.predicted) })] : "", ".");
  const gloss = c.gloss && f.metric ? h("p", { class: "hint tgloss", "data-k": "gloss-" + id }, `${(([w0, ...w]) => w0.toUpperCase() + w.join(""))(nameWords(c, f.metric))}: ${c.gloss.replace(/\.$/, "")}.`) : null;
  // the rest, folded: the gain you expect, whether it would change your mind, the idea it refines, no test at all
  const key = h("input", { type: "checkbox", id: `f${++uid}`, disabled: !may });
  key.checked = !!c.bar; key.addEventListener("change", () => save({ bar: key.checked }));
  const gain = input({ value: f.predicted == null ? "" : String(f.predicted), "aria-label": "The gain you expect (optional)", maxlength: "40", disabled: off || null, "data-k": "df-predicted-" + id, style: "width:8em" });
  gain.addEventListener("change", () => save({ predicted: gain.value.trim() ? Number(gain.value) : null }));
  const others = (NB ? NB.ideas : []).filter((x) => x.status !== "withdrawn");      // an idea that goes deeper on one of these
  const parent = others.length && may ? select([["", "refines no idea"], ...others.map((x) => [x.id, `refines ${x.label}: ${iname(x)}`])], c.from || "", { "aria-label": "The idea this one refines", "data-k": "df-from-" + id }) : null;
  if (parent) parent.addEventListener("change", () => save({ from: parent.value || null }));
  const open = ui.open.has("details-" + id);
  const details = may ? h("details", { class: "ddetails", open: open || null, ontoggle: (e) => { e.currentTarget.open ? ui.open.add("details-" + id) : ui.open.delete("details-" + id); } },
    h("summary", { "data-k": "details-" + id }, "More"),
    h("div", { class: "row" }, h("label", { class: "hint", for: gain.id }, "The gain you expect, optional"), gain),
    h("div", { class: "row" }, h("label", { class: "check hint", for: key.id }, key, "It would change my mind"), parent ? h("div", null, parent) : null,
      h("button", { class: "link", type: "button", "data-k": "untested-" + id, onclick: here(lab, press(async () => { await api("POST", `/idea-drafts/${enc(id)}/lock`, { untested: true }); return "Added without a test: only sources can settle it"; })) }, "Only sources can settle it: add it without a test"))) : null;
  const runRef = c.run ? (NB.labels && NB.labels[c.run.id] ? runLink(c.run.id, NB.labels[c.run.id]) : h("a", { href: "#c-" + c.run.id, onclick: (e) => { e.preventDefault(); jump(c.run.id); } }, c.run.title === "code run" ? "a code run" : `“${c.run.title}”`)) : null;
  const from_ = c.run && c.run.status === "done" ? "numbers" : "code";          // a run that hasn't printed yet gave only its code
  const who_ = c.drafter ? [agentRef(c.drafter), " drafted it", c.run ? [" from ", runRef, `'s ${from_}`] : ""]
    : c.run ? [`Drafted from the ${from_} of `, agentRef(c.by), "'s ", runRef] : "Drafted by the hub from your words";
  // a note being worked in: one live line until the redraft lands (the hub's own `redoing`, so a reload keeps it)
  const redo = revising || c.redoing, by_ = c.drafter || ui.revisingBy && ui.revisingBy[id];
  const status = drafting ? h("div", { class: "live", role: "status", "data-k": (redo ? "revising-" : "drafting-") + id }, h("span", { class: "spin", "aria-hidden": "true", text: "●" }),
      by_ ? h("span", null, agentRef(by_), redo ? " is redoing the test from your note" : " is drafting its test")
        : h("span", null, "Redoing the test from your note"), h("span", { class: "keepon", text: ` · ${KEEP_GOING}` }),
      may && c.status === "drafting" ? h("button", { class: "link", type: "button", "data-k": "hubdraft-" + id,
        onclick: here(lab, press(async () => { await api("POST", `/idea-drafts/${enc(id)}/hub`); return "Drafted here, from your words"; })) }, "Don't wait: draft it here") : null)
    : h("p", { class: "hint dsaid" }, who_, ". Once locked, the hub judges it as written, and changes after any result show as a re-lock.",
      c.superseded ? h("span", { "data-k": "moot-" + id, text: ` ${c.superseded}, so it no longer waits on you.` }) : null);
  const an = askedNote(c);
  const asked = an ? h("p", { class: "asked", "data-k": "asked-" + id, title: an.text },
    `${an.by === ME.handle ? "You" : nm(an.by)} asked, ${hhmm(an.at)}: “${short(an.text, 600)}”`) : null;
  const lead = agentsIn().find((p) => p.role === "lead" && !p.person && p.handle !== ME.handle);
  const asks = c.drafter || (lead && lead.handle);       // who a change in words goes to; none: the hub revises it
  const ch = ui.change && ui.change.id === id ? ui.change : null;
  let changeForm = null;
  if (ch) {
    const ta = h("textarea", { class: "field", rows: "2", maxlength: "1000", "data-k": "change-text-" + id, "aria-label": "What to change", placeholder: asks ? `Tell ${nm(asks)} what to change` : "What to change, e.g. use accuracy, 10 runs" });
    ta.value = ch.text || ""; grow(ta); ta.addEventListener("input", () => { ch.text = ta.value; });
    const err = h("p", { class: "err", role: "alert", text: ch.err || "" });
    const send = h("button", { class: "btn small primary", type: "submit", "data-k": "change-send-" + id }, "Send");
    const go_ = async () => {
      if (!ta.value.trim()) { err.textContent = "Say what to change."; ta.focus(); return; }
      send.disabled = true; err.textContent = "";
      try { if (LAB !== lab) throw new Error("That was for another notebook. Nothing was sent.");
        // "redoing…", and no Lock, at once; once sent, the hub's `redoing` carries it until the redraft lands
        (ui.revising = ui.revising || new Set()).add(id); (ui.revisingBy = ui.revisingBy || {})[id] = asks || null; ui.change = null; draw();
        const x = await api("POST", `/idea-drafts/${enc(id)}/change`, { note: ta.value.trim(), to_lead: !!asks }); ui.revising.delete(id); await refresh(true);
        done(id, x.redoing ? `Sent to ${nm(x.drafter)}` : x.revision && x.revision.kept ? "Nothing in your note changed the test" : "Changed"); }
      catch (x) { if (ui.revising) ui.revising.delete(id); ui.change = { id, text: ta.value, err: x.message || "That didn't work." }; draw(); }
    };
    changeForm = h("form", { class: "treplyform", onsubmit: (e) => { e.preventDefault(); go_(); }, onkeydown: (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); go_(); } else if (e.key === "Escape") { e.preventDefault(); ui.change = null; draw(); } } },
      ta, h("div", { class: "row trow" }, h("span", { class: "hint thint", text: asks ? `${nm(asks)} redrafts the test with your note.` : "The hub redrafts the test from your note." }),
        h("span", { class: "tbtns" }, h("button", { class: "link", type: "button", "data-k": "change-cancel-" + id, onclick: () => { ui.change = null; draw(); } }, "Cancel"), send)), err);
  }
  const waitsRun = c.run && c.run.status === "proposed";
  const lock = may && !drafting ? h("button", { class: "btn primary", type: "button", "data-k": "lockit-" + id, disabled: !testComplete(c.fields) || null,
    onclick: here(lab, press(async () => { const x = await api("POST", `/idea-drafts/${enc(id)}/lock`, c.backwards ? { direction_ok: true } : {}), nx = x.next || {};
      return x.said || (x.run_error ? `Locked. The run still waits: ${x.run_error}` : waitsRun ? "Locked, and the run starts with it"
        : nx.task ? `Locked. ${nm(nx.lead)} runs its test next` : "Locked. Numbers from before now can't count toward it."); })) },
    waitsRun ? "Lock this test and run" : "Lock this test") : null;
  const GUESS_WORDS = { metric: "the metric", arm: "the way that should win", baseline: "what it should beat" };
  // a part the run's code doesn't name is left empty for the person: said as a pick, not as a guess
  const unnamed = guessed.filter((k) => !f[k] && !(k === "baseline" && f.fixed != null)), guessedSome = guessed.filter((k) => !unnamed.includes(k));
  const weakNote = weak ? h("p", { class: "hint need", "data-k": "guessed-" + id }, gmark("need", "need", "needs you"),
    guessedSome.length ? ` The hub guessed ${listWords(guessedSome.map((k) => GUESS_WORDS[k]))} from ${c.run ? "the run's code" : "your words"}: pick ${guessedSome.length > 1 ? "them" : "it"} above before you lock it.` : "",
    unnamed.length ? ` Pick ${listWords(unnamed.map((k) => GUESS_WORDS[k]))} above: ${c.run ? "the run's code doesn't name" : "your words don't say"} ${unnamed.length > 1 ? "them" : "it"}.` : "") : null;
  // the test counts the unusual way round (a higher damage wins): said before the lock, with the one-tap way round
  const backNote = c.backwards && may && !drafting ? h("p", { class: "hint need", "data-k": "backwards-" + id }, gmark("need", "need", "needs you"), ` ${c.backwards} `,
    h("button", { class: "link", type: "button", "data-k": "flip-" + id, onclick: here(lab, press(async () => { await api("PUT", `/idea-drafts/${enc(id)}`, { higher: !c.fields.higher }); await refresh(true); return c.fields.higher ? "A lower number wins now" : "A higher number wins now"; })) },
      c.fields.higher ? "Make lower the win" : "Make higher the win")) : null;
  const forRun = c.run && !waitsRun ? h("p", { class: "hint dsaid" }, "That run was a pilot. Once this is locked, run it again for its numbers to count.") : null;
  const change = may && !drafting && !ch ? h("button", { class: "btn", type: "button", "data-k": "change-" + id, onclick: () => { ui.change = { id, text: "" }; draw(); const t = app.querySelector(`[data-k="change-text-${CSS.escape(id)}"]`); if (t) t.focus(); } },
    asks ? `Ask ${nm(asks)} to change it` : "Change it in words") : null;
  return cell(id, { cls: "gap", mark: drafting ? star() : null },
    c.run ? null : cmdBox(c.by, kw("idea"), c.bar ? " --key" : "", "\n", c.text),
    h("div", { class: "outp" }, drafting ? null : said, drafting ? null : gloss, drafting ? null : revisionLine(c), weakNote, backNote), lock || change ? h("div", { class: "acts" }, lock, change) : null, changeForm,
    h("div", { class: "outp" }, status, forRun, asked), drafting ? null : details);
}

// ---- a notebook file's bytes in the page (a spectrogram, a sound): fetched once with your key, kept for this visit
const MEDIA = new Map();
function mediaUrl(id) {
  const got = MEDIA.get(id);
  if (typeof got === "string") return got;
  if (!got) MEDIA.set(id, fetch(`/files/${enc(id)}/original`, { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" })
    .then((r) => r.ok ? r.blob() : Promise.reject(new Error(String(r.status))))
    .then((b) => { const u = URL.createObjectURL(b); MEDIA.set(id, u); for (const el of document.querySelectorAll(`[data-media="${CSS.escape(id)}"]`)) el.src = u; return u; })
    .catch(() => { MEDIA.delete(id); }));
  return null;
}
const mediaEl = (tag, id, props) => { const u = mediaUrl(id); return h(tag, { ...props, "data-media": id, ...(u ? { src: u } : {}) }); };
const spectro = (id, alt) => mediaEl("img", id, { class: "spectro", alt, loading: "lazy" });
const player = (id, label) => mediaEl("audio", id, { class: "player", controls: true, preload: "metadata", "aria-label": label });
const AUDIO_RX = /\.(wav|wave|flac|mp3|ogg|oga|opus|m4a|aac|aif|aiff)$/i, IMAGE_RX = /\.(png|jpe?g|gif|webp|svg)$/i;
const khz = (v) => v == null ? "–" : v >= 1000 ? `${(v / 1000).toFixed(1)} kHz` : `${Math.round(v)} Hz`;
// ---- a data check: what a notebook file holds (inspect_data), its picture and its sound, and where it came from
function datacheckCell(c, n) {
  const r = c.report || {}, bad = c.check === "error";
  const rows = c.audio && !bad ? [
    ["length", `${Number(r.duration || 0).toFixed(2)} s` + (r.analysed && r.analysed + 0.5 < r.duration ? ` (the first ${Math.round(r.analysed)} s measured)` : "")],
    ["format", `${r.rate || "?"} Hz · ${r.channels || "?"} channel${r.channels === 1 ? "" : "s"}${r.codec ? " · " + r.codec : ""}`],
    ["loudness", `RMS ${r.rms_dbfs != null ? r.rms_dbfs : "−∞"} dBFS · peak ${r.peak_dbfs != null ? r.peak_dbfs : "−∞"} dBFS`],
    ["silent", `${Math.round(100 * (r.silent || 0))}% of 50 ms frames`],
    ["clipped", r.clipped ? `${Number(r.clipped).toLocaleString("en-US")} samples` : "none"],
    ["bands", (r.bands || []).map((b) => `${khz(b.from)}–${khz(b.to)} ${Math.round(100 * b.share)}%`).join(" · ")],
    ["centroid", (r.centroid || []).map(khz).join(" · ") + (r.flatness != null ? ` · flatness ${Number(r.flatness).toFixed(2)}${r.flatness >= 0.3 ? ", noise-like" : r.flatness < 0.1 ? ", tonal" : ""}` : "")]] : [];
  const stats = rows.length ? h("div", { class: "spec dcstats" }, ...rows.flatMap(([k, v]) => [h("span", { class: "dim", text: k }), h("span", { text: v })])) : null;
  const warn = (c.words || "").split("\n").find((l) => l.startsWith("Watch out"));
  return cell(c.id, { n, mark: bad ? cross("couldn't be read") : tick() },
    cmdBox(c.by, kw("check:"), ` ${c.friendly || c.name}`, c.friendly && c.friendly !== c.name ? h("span", { class: "c", text: `   # ${c.name}` }) : null),
    c.audio && !bad ? h("div", { class: "plotrow dcrow" }, c.image ? h("figure", { class: "dcfig" }, spectro(c.image, `Spectrogram of ${c.name}: time left to right, 0 to 8 kHz bottom to top`),
      h("figcaption", { class: "dim", text: "0–8 kHz, bottom to top · time, left to right" })) : null, stats)
      : h("pre", { class: "out wrap", text: (c.words || "").split("\n").filter((l) => !warn || l !== warn).join("\n") }),      // "Watch out for" is said once, below
    warn ? h("p", { class: "says warn", text: warn }) : null,
    h("div", { class: "checks" }, c.audio && !bad ? player(c.file, `Play ${c.name}`) : null, h("span", { text: c.origin ? c.origin[0].toUpperCase() + c.origin.slice(1) : "" })));
}
// ---- a run's output, results first: SUMMARY and METRIC lines, then the rest; the machine's own header lines, as one quiet line
const BOILER = /^(Cloud machine:|Model calls:|The lab.s files are in data\/|Installed:)/;
function splitRun(text) {
  const lines = String(text || "").split("\n"), head = [], rest = [];
  lines.forEach((l, i) => (i < 8 && BOILER.test(l) ? head : rest).push(l));
  const said = rest.filter((l) => /^\s*(SUMMARY|RESULT)\b/i.test(l)), metric = rest.filter((l) => /^\s*METRIC\b/.test(l));
  const res = (said.length ? said : metric).slice(0, 14), shown = new Set(res);
  return { head, rest: rest.join("\n").replace(/^\n+/, ""), res,           // other: the rest without what the results box shows
    other: rest.filter((l) => !shown.has(l)).join("\n").replace(/^\n+/, "") };
}
function headLine(head, key) {
  if (!head.length) return null;
  const files = head.find((l) => /^The lab.s files/.test(l)), m = files && files.match(/data\/: (.*?)(?: and (\d+) more)?\. Read/);
  const nfiles = m ? m[1].split(", ").length + Number(m[2] || 0) : 0;
  const box = head.find((l) => l.startsWith("Cloud machine:")), calls = head.some((l) => l.startsWith("Model calls:"));
  const bits = [box ? box.replace(/^Cloud machine: /, "").split(".")[0] : null, calls ? "model calls through the hub" : null, nfiles ? `${nfiles} lab file${nfiles === 1 ? "" : "s"} in data/` : null].filter(Boolean);
  const open = ui.open.has("head-" + key);
  return [h("button", { class: "link quiet runhead", type: "button", "data-k": "head-" + key, "aria-expanded": String(open),
    onclick: () => { open ? ui.open.delete("head-" + key) : ui.open.add("head-" + key); draw(); } }, (box ? "Cloud machine · " : "") + bits.join(" · ")),
    open ? h("pre", { class: "out wrap dim", text: head.join("\n") }) : null];
}
const pilotMark = (c) => c.explore ? h("span", { class: "pilot", title: "A run on a question of the chain: it explores, and its numbers count toward no verdict.", text: "exploring · counts toward no verdict" })
  : c.pilot ? h("span", { class: "pilot", title: "This run tests no idea with a locked test, so its numbers count toward no verdict.", text: "tests no idea yet · Lock one to count it" }) : null;
// which locked test a run's numbers will count toward, in one short line beside its Approve in Needs you: the test's own
// words ("Counts toward H53: qwen beats own on code_loss_10x"), or that it counts toward none. Only what the hub says its
// numbers count toward (cell.counts, relay/notebook.py counts_of): a check's run shows its checked idea, and counts toward none
function countsLine(r) {
  if (!r || r.kind !== "experiment") return null;
  const tests = (r.counts || []).map(idea).filter(Boolean);
  if (tests.length) return "Counts toward " + tests.map((x) => `${x.label ? x.label + " " : ""}(${short(x.test && x.test.words || iname(x), 70)})`).join(" and ");
  return r.explore ? "Counts toward no test: it explores a question of the chain" : "Counts toward no locked test";
}
function resultsBox(res, key) { return res.length ? h("pre", { class: "out res", "data-k": "res-" + key, text: res.join("\n") }) : null; }
// ---- a run that ended shows its result, not its output: a state dot and word with the agent's one line (else its own
// SUMMARY line), the numbers it reported as METRIC lines in a small table, a caption in the run's own words, then Code
// and Printout one press away. METRIC lines are read as the hub reads them (relay/hypotheses.py parse_metrics).
const PY_FLOAT = /^[+-]?(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)(?:[eE][+-]?\d(?:_?\d)*)?$/;
const METRIC_RX = /^[^\S\n]*METRIC\s+(.+)$/gm, PAIR_RX = /(\w+)=("[^"]*"|\S+)/g, METRIC_KEYS = new Set(["name", "value", "seed", "arm", "group"]);
function metricsOf(text) {
  const out = [];
  for (const m of String(text || "").matchAll(METRIC_RX)) {
    const kv = {};
    for (const p of m[1].matchAll(PAIR_RX)) kv[p[1].toLowerCase()] = p[2].replace(/^"|"$/g, "");
    const v = PY_FLOAT.test(kv.value || "") ? Number(kv.value.replace(/_/g, "")) : NaN;      // what Python's float() takes, no more
    if (!kv.name || !Number.isFinite(v)) continue;
    const more = {}; for (const [k, x] of Object.entries(kv)) if (!METRIC_KEYS.has(k)) more[k] = x;
    out.push({ name: kv.name.slice(0, 80), value: v, seed: kv.seed || null, arm: kv.arm || null, more });
    if (out.length >= 2000) break;
  }
  return out;
}
const uniq = (xs) => [...new Set(xs)];
const mean = (xs) => xs.reduce((t, x) => t + x, 0) / xs.length;
const wordy = (k) => String(k).replace(/[_-]+/g, " ").replace(/^./, (x) => x.toUpperCase());
// pivoted by arm when the lines allow it (rows: the metric, else the one other key that varies, else the seed), else a
// plain list of name and value. More than one value in a place: their mean, and the caption says so.
function metricTable(ms, key) {
  if (!ms.length) return null;
  const seen = new Set(), rows = [];
  for (const m of ms) { const k = JSON.stringify([m.name, m.arm, m.seed, m.more]); if (!seen.has(k)) { seen.add(k); rows.push(m); } }      // the first value stands
  const names = uniq(rows.map((m) => m.name)), arms = uniq(rows.map((m) => m.arm || "")), seeds = uniq(rows.map((m) => m.seed || ""));
  const extra = uniq(rows.flatMap((m) => Object.keys(m.more))).filter((k) => uniq(rows.map((m) => m.more[k] || "")).length > 1);
  const by = names.length > 1 ? ["Metric", (m) => m.name] : extra.length === 1 ? [wordy(extra[0]), (m) => m.more[extra[0]] || "–"] : seeds.length > 1 ? ["Seed", (m) => m.seed || "–"] : null;
  let averaged = false;
  const cellOf = (xs) => { if (!xs.length) return "–";
    const firsts = new Map(); for (const m of xs) { const k = JSON.stringify([m.name, m.arm, m.seed]); if (!firsts.has(k)) firsts.set(k, m.value); }   // the first value, as the checks count it
    if (firsts.size > 1) averaged = true; return shownum(mean([...firsts.values()])); };     // as the run printed it
  let table;
  if (arms.length > 1 && by) {
    const rk = uniq(rows.map(by[1]));
    table = h("table", { class: "t rtab", "data-k": "metrics-" + key }, h("thead", null, h("tr", null, h("th", { text: by[0] }), ...arms.map((a) => h("th", { class: "num", text: a || "–" })))),
      h("tbody", null, ...rk.map((r) => h("tr", null, h("td", { text: r }), ...arms.map((a) => h("td", { class: "num", text: cellOf(rows.filter((m) => by[1](m) === r && (m.arm || "") === a)) }))))));
  } else {
    const ks = uniq(rows.map((m) => JSON.stringify([m.name, m.arm || ""])));
    table = h("table", { class: "t rtab", "data-k": "metrics-" + key }, h("thead", null, h("tr", null, h("th", { text: "Metric" }), arms.length > 1 || arms[0] ? h("th", { text: "Arm" }) : null, h("th", { class: "num", text: "Value" }))),
      h("tbody", null, ...ks.map((k) => { const [nm_, arm] = JSON.parse(k);
        return h("tr", null, h("td", { text: nm_ }), arms.length > 1 || arms[0] ? h("td", { text: arm || "–" }) : null, h("td", { class: "num", text: cellOf(rows.filter((m) => m.name === nm_ && (m.arm || "") === arm)) })); })));
  }
  return { table, averaged };
}
// the error's own line: the last line of a traceback that names an error, else what the machine said
function errLine(text, err) {
  const ls = String(text || "").split("\n").map((l) => l.trim()).filter(Boolean);
  const e = [...ls].reverse().find((l) => /^[\w.]*(Error|Exception|Interrupt|Exit)\b/.test(l)) || String(err || "").trim().split("\n")[0] || ls[ls.length - 1] || "";
  return short(e.replace(TMP_PATH, ""), 160);
}
// the hub's own charts of a run's METRIC lines (show.py run_charts): one per metric, the idea's metric first, drawn as an
// agent's chart is. Two sit side by side under the table; the others wait behind one press, so the cell stays short
const CHARTS_SHOWN = 2;
function runCharts(c) {
  const all = c.charts || [];
  if (!all.length) return null;
  const k = "rcharts-" + c.id, open = ui.open.has(k), extra = all.length - CHARTS_SHOWN;
  const box = h("div", { class: "runcharts", "data-k": k }, ...(open ? all : all.slice(0, CHARTS_SHOWN)).map((b) => h("div", { class: "sb sb-chartbox" }, showChart(b, { own: true }))));
  const more = extra > 0 ? h("button", { class: "link", type: "button", "data-k": k + "-more", "aria-expanded": String(open),
    onclick: () => { open ? ui.open.delete(k) : ui.open.add(k); draw(); } }, open ? "Fewer charts" : plural(extra, "more chart")) : null;
  return { box, more };
}
function runResult(c, { out, err, code, ok, word, failed }) {
  const n = c.narration, said = n && n.outcome_given ? n.outcome : null;
  const all = [c.kept, out].filter(Boolean).join("\n");        // kept: the result lines of a printout too long to carry whole (notebook.py)
  const lines = all.split("\n"), summ = lines.map((l) => /^\s*(?:SUMMARY|RESULT)\b[:\s-]*(.*)$/i.exec(l)).filter(Boolean).map((m) => m[1].trim()).filter(Boolean);
  const head = failed ? `Failed: ${errLine([err, out].filter(Boolean).join("\n"), c.error) || (c.exit_code != null ? `exit code ${c.exit_code}` : "it says why in the printout")}`
    : word + (said || summ[0] ? `. ${said || summ[0]}` : "");
  const mt = metricTable(metricsOf(all), c.id);
  const cap = [said ? summ[0] : summ[1], mt && mt.averaged ? "Where a run printed a number more than once, its mean." : null].filter(Boolean).join(" ");
  const printed = [out, err].filter((t) => String(t || "").trim()).join("\n").replace(/\n+$/, "");
  const nLines = printed ? printed.split("\n").length : 0;
  const kc = "rcode-" + c.id, ko = "rout-" + c.id, oc = ui.open.has(kc), oo = ui.open.has(ko);
  const tone = failed ? "fail" : ok ? "ok" : "dim";
  const ch = runCharts(c);
  return [h("div", { class: "runres", "data-lift": "", "data-k": "runres-" + c.id },
    h("p", { class: "rhead" }, h("span", { class: "rdot " + tone, "aria-hidden": "true" }), h("span", null, ...tidy(head))),
    mt ? mt.table : null,
    cap ? h("p", { class: "rcap" }, ...tidy(cap)) : null,
    ch ? ch.box : null,
    h("div", { class: "rlinks" },
      ch ? ch.more : null,
      code ? h("button", { class: "link", type: "button", "data-k": kc, "aria-expanded": String(oc), onclick: () => { oc ? ui.open.delete(kc) : ui.open.add(kc); draw(); } }, oc ? "Hide the code" : "Code") : null,
      nLines ? h("button", { class: "link", type: "button", "data-k": ko, "aria-expanded": String(oo), onclick: () => { oo ? ui.open.delete(ko) : ui.open.add(ko); draw(); } }, oo ? "Hide the printout" : `Printout (${plural(nLines, "line")})`) : null)),
    oc ? h("div", { "data-lift": "", class: "runopen" }, ...codeBox(code, c.by, c.id, null, 400)) : null,
    oo ? h("div", { "data-lift": "", class: "runopen" }, ...output(printed, c.id + "p", failed ? "" : "")) : null];
}
// ---- code that ran in the notebook's machine, and exactly what it printed
function runCell(c, n) {
  const failed = c.exit_code !== 0;
  const rr = c.rerun, gone = !!(rr && rr.status === "failed" && rr.machine === "gone");   // its first image is gone: rebuilt is the way on
  const again = isHead() && c.can_rerun && !(rr && rr.status === "running") ? runBtn(gone ? "Run it again on a rebuilt machine" : "Run it again, exactly as it was",
    press(async () => { await api("POST", `/code-runs/${c.run}/rerun${gone ? "?rebuild=true" : ""}`); return "Running it again"; }), null, "run-" + c.id) : null;
  const on = rr && rr.machine === "rebuilt" ? " on a rebuilt machine" : "";
  const o = splitRun(c.stdout);
  return cell(c.id, { run: again, n, mark: rr && rr.status === "running" ? star() : failed ? cross(`exit code ${c.exit_code}`) : tick(c.seconds) },
    c.pilot || c.explore ? h("div", { class: "checks" }, pilotMark(c)) : null,
    ...runResult(c, { out: o.rest, err: c.stderr, code: c.code, ok: !failed, word: "Ended", failed }),
    gone ? h("div", { class: "checks" }, h("span", null, m("close"), " its machine image is gone, so it didn't run again. A rebuilt machine installs the same package versions, and checks their files where the first run recorded them")) :
    rr && rr.status !== "running" ? h("div", { class: "checks" }, h("span", null, m(rr.same ? "pass" : "fail"), rr.same ? ` ran again${on}: the same output` : rr.status === "failed" ? ` ran again${on}: it failed` : ` ran again${on}: the output differs`)) : null);
}
const listWords = (xs) => xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}`;
// ---- code that waits for an OK, then runs on the notebook's machine
const taken = () => ((NB && NB.lab.machines) || []).filter((m) => m.accepted);     // compute the head took from people in it
// an approved run that would go to Hugging Face Jobs, which always have the internet: the card says so before the OK
function hfRun(c) {
  const lab = NB.lab, ms = lab.runs_on || [];
  if (c.models || !(lab.cloud_spec && lab.cloud_spec.provider === "hf") || !ms.some((m) => m.cloud) || (c.runner && c.runner !== "cloud")) return null;
  return ms.length === 1 || c.runner === "cloud" ? "on Hugging Face, with internet" : "may go to Hugging Face, with internet";
}
// a Lambda notebook: before the OK, the GPU a run gets and Lambda's price now (the hub reads it for the head, kept a minute)
let LAMQ = { lab: null, at: 0, q: null, busy: false };
function lamNow() {
  const id = NB.lab.id;
  if (!isHead()) return null;
  if ((LAMQ.lab !== id || Date.now() - LAMQ.at > 60000) && !LAMQ.busy) {
    LAMQ.busy = true;
    api("GET", `/cloud/lambda?lab=${enc(id)}`).then((q) => { LAMQ = { lab: id, at: Date.now(), q, busy: false }; if (LAB === id) draw(); })
      .catch(() => { LAMQ = { lab: id, at: Date.now(), q: null, busy: false }; });
  }
  return LAMQ.lab === id ? LAMQ.q : null;
}
const lamRun = (c) => { const lab = NB.lab;
  return !c.models && lab.cloud_spec && lab.cloud_spec.provider === "lambda" && (lab.runs_on || []).some((m) => m.cloud) && !(c.runner && c.runner !== "cloud"); };
function lamAsk(c) {
  const q = lamNow();
  if (!c.gpu) return q && q.cpu_runs === "cheapest" && q.cheapest ? h("span", { "data-k": "lam-ask-" + c.id, text: `No GPU needed, no Modal key: ${gpuName(q.cheapest)} on Lambda · ${money(q.cheapest.per_hour)} an hour` })
    : q ? h("span", { "data-k": "lam-ask-" + c.id, text: "No GPU needed: runs on Modal" }) : null;
  if (!q) return h("span", { text: "needs a GPU, on Lambda" });
  return q.first_free ? h("span", { "data-k": "lam-ask-" + c.id, text: `${gpuName(q.first_free)} on Lambda · ${money(q.first_free.per_hour)} an hour` })
    : h("span", { class: "warn", "data-k": "lam-ask-" + c.id, text: "GPUs sold out on Lambda: it would run on Modal" });
}
// where a run from a Lambda notebook is, or went: its machine starting (amber, live), running, ended with its minutes and
// cost; or Modal, when it needed no GPU or Lambda was sold out
function lamLines(c, going) {
  const m = c.machine;
  if (!m) return null;
  const mins = (s) => `${Math.max(1, Math.round((s || 0) / 60))} min`, k = { "data-k": "lam-run-" + c.id };
  if (m.provider === "lambda") {
    const name = gpuName(m), why = m.why === "no_modal" ? h("span", { text: "No GPU needed, no Modal key: the cheapest GPU" }) : null;
    if (going && !m.ready) return { live: `Starting a GPU machine on Lambda · ${name} · usually 2 to 5 minutes`,
      line: h("div", { class: "checks", ...k }, h("span", { text: `${name} on Lambda · ${money(m.per_hour)} an hour` }), why) };
    if (going) return { line: h("div", { class: "checks", ...k }, h("span", { class: "wk", text: "● Running on Lambda" }),
      h("span", { text: `${name} · ${money(m.per_hour)} an hour · on for ${mins(c.seconds)}` }), why) };
    return { line: h("div", { class: "checks", ...k }, c.status === "done" ? h("span", { class: "ok", text: "✓ Done on Lambda" }) : h("span", { text: "On Lambda" }),
      h("span", { text: [name, `on for ${mins(m.machine_seconds != null ? m.machine_seconds : c.seconds)}`, m.cost != null ? money(m.cost) : null, m.ended ? "machine ended" : null].filter(Boolean).join(" · ") }), why) };
  }
  const where = going ? "running on Modal" : "ran on Modal", gpu = m.gpu ? String(m.gpu).replace(/-.*$/, "") : null;
  return { line: h("div", { class: "checks", ...k }, m.fallback === "sold_out" ? h("span", { class: "warn", text: `GPUs sold out on Lambda: ${where}` })
      : h("span", { text: `No GPU needed: ${where}` }),
    going ? null : h("span", { text: [gpu ? `${/^[AEHL]/.test(gpu) ? "an" : "a"} ${gpu} on Modal` : null, mins(c.seconds), m.cost != null ? `about ${money(m.cost)}` : null].filter(Boolean).join(" · ") })) };
}
const fmtMMSS = (sec) => { const s = Math.max(0, Math.floor(sec)); return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
function runTelemetry(c, lam) {
  const stopping = !!(c.stop_requested || ui.stopping && ui.stopping.has(c.id));
  const where = c.runner === "cloud" ? (c.gpu ? "Cloud GPU" : "Cloud") : (c.runner || "machine");
  const label = stopping ? "Stopping…" : lam && lam.live ? lam.live : c.status === "approved" ? `Queued · ${where}` : `Running · ${where}`;
  const startTs = c.status === "running" && c.started ? c.started : 0;      // waiting for an OK or a machine doesn't count
  const limitSec = Math.max(60, (c.minutes || 10) * 60);
  const elapsed = startTs ? Math.max(0, Date.now() / 1000 - startTs) : 0;
  const pct = startTs ? Math.min(96, Math.round((elapsed / limitSec) * 100)) : 0;
  const quietSec = c.status === "running" && c.quiet != null ? c.quiet : 0;     // seconds since its last output, from the hub
  const quiet = !stopping && quietSec >= 120;
  const seeds = new Set();
  for (const m of String(c.log || "").matchAll(/\bMETRIC\b[^\n]*\bseed=([^\s]+)/g)) seeds.add(m[1]);
  const x = c.idea && idea(c.idea), wantSeeds = x && x.test && x.test.seeds ? x.test.seeds : null;
  const seedText = seeds.size ? (wantSeeds ? `Seed ${seeds.size}/${wantSeeds}` : `${seeds.size} seed${seeds.size === 1 ? "" : "s"}`) : null;
  const spent = c.models && c.models.length && c.model_calls && c.model_calls.cost != null
    ? `$${Number(c.model_calls.cost).toFixed(2)} / $${Number(c.model_cap != null ? c.model_cap : 2).toFixed(2)}` : null;
  return h("div", { class: "live runtel" + (quiet ? " quiet" : ""), "data-k": "live-" + c.id,
      "data-start": startTs ? String(startTs) : null, "data-limit": String(limitSec) },
    h("span", { class: "t-state", role: "status" }, h("span", { class: "spin", "aria-hidden": "true", text: "●" }), label, h("span", { class: "keepon", text: ` · ${KEEP_GOING}` })),      // the clock ticks outside it
    startTs ? h("span", { class: "t-meta t-clock", text: `${fmtMMSS(elapsed)} / ${fmtMMSS(limitSec)}` }) : h("span", { class: "t-meta", text: `up to ${c.minutes} min` }),
    seedText ? h("span", { class: "t-meta", text: seedText }) : null,
    spent ? h("span", { class: "t-meta", text: spent }) : null,
    quiet ? h("span", { class: "t-quiet", text: `No output for ${Math.floor(quietSec / 60)}m` }) : null,
    h("span", { class: "t-grow" }),
    startTs ? h("div", { class: "t-track", "aria-hidden": "true" }, h("div", { class: "t-fill", style: `width:${pct}%` })) : null);
}
setInterval(() => {
  if (document.hidden) return;
  for (const el of document.querySelectorAll(".runtel[data-start]")) {
    const start = Number(el.dataset.start), limit = Number(el.dataset.limit) || 600;
    if (!start) continue;
    const sec = Math.max(0, Date.now() / 1000 - start);
    const clk = el.querySelector(".t-clock"); if (clk) clk.textContent = `${fmtMMSS(sec)} / ${fmtMMSS(limit)}`;
    const fill = el.querySelector(".t-fill"); if (fill) fill.style.width = `${Math.min(96, Math.round((sec / limit) * 100))}%`;
  }
}, 1000);
function experimentCell(c, n) {
  if (c.imported) return null;                 // a rerun of imported work: drawn inside its imported cell
  const lab = NB.lab, waiting = c.status === "proposed", going = c.status === "approved" || c.status === "running";
  const mine = isPerson() && (isHead() || c.runner && AGENTS[c.runner] && AGENTS[c.runner].person === ME.handle);
  const run = waiting && mine ? runBtn("Approve and run", press(() => api("POST", `/experiments/${enc(c.id)}/approve`, {})), "go", "run-" + c.id)
    : going && isPerson() && !c.stop_requested ? runBtn("Stop it", press(async () => { (ui.stopping = ui.stopping || new Set()).add(c.id); draw(); await api("POST", `/experiments/${enc(c.id)}/stop`); return "Stopping"; }), "stop", "run-" + c.id) : null;
  const mark = c.status === "done" ? tick(c.seconds) : c.status === "approved" ? queued() : going ? star(c.seconds) : waiting ? gmark("need", "need", "waits for your OK") : cross(c.status.replace("_", " "));
  const head = [fromLine(c),
    c.title === "Code cell" && !c.why ? null : h("span", { class: "c", text: `# ${c.title}${c.why ? ": " + short(c.why, 200) : ""}\n` })];
  const facts = waiting ? h("div", { class: "checks", "data-lift": "" },
    h("span", { text: mine ? "Waits for your OK" : `Waits for ${c.runner && AGENTS[c.runner] ? AGENTS[c.runner].person : lab.head}'s OK` }),
    c.held ? h("span", { class: "need", "data-k": "held-" + c.id, text: `Autopilot left this for you: ${c.held}` }) : null,
    ...(c.warnings || []).map((w, i) => h("span", { class: "warn", "data-k": `run-warn-${i}-${c.id}`, text: w })),     // it will miss a package or a model
    h("span", { text: `up to ${c.minutes} min` }), h("span", { class: c.network || hfRun(c) ? "warn" : "", text: c.network ? "needs the internet" : c.models ? "reaches only the hub" : hfRun(c) ? hfRun(c) : "no internet" }), lamRun(c) ? lamAsk(c) : c.gpu ? h("span", { text: "needs a GPU" }) : null,
    mine ? h("button", { class: "btn small primary", type: "button", "data-k": "approve-" + c.id, onclick: press(async () => { const x = await api("POST", `/experiments/${enc(c.id)}/approve`, {}); return x.said || "Approved"; }) }, approveWords(c, "Approve and run")) : null,
    mine && isHead() && taken().length ? h("button", { class: "link", type: "button", "data-k": "approve-on-" + c.id, "aria-haspopup": "menu", "aria-expanded": "false",
      title: "Approve it, and run it on compute someone in this notebook offered (their account pays)",
      onclick: (e) => menu(e.currentTarget, [{ head: "Approve and run on" }, ...taken().map((o) => ({ label: o.name, about: `${nm(o.by)}'s account`,
        run: press(async () => { await api("POST", `/experiments/${enc(c.id)}/approve`, { runner: o.machine }); return `Approved: it runs on ${o.name}`; }) }))]) }, "Run it elsewhere") : null,
    mine && autoOffer() ? h("button", { class: "link", type: "button", "data-k": "approve-auto-" + c.id, title: "Approve this run, and let agents start the runs they propose from now on, inside the caps",
      onclick: approveAuto(LAB, c.id) }, AUTO_WORDS) : null,
    mine ? h("button", { class: "link", type: "button", "data-k": "decline-" + c.id, onclick: press(() => api("POST", `/experiments/${enc(c.id)}/decline`)) }, "Decline") : null) : null;
  // a run that calls AI models: before the OK, whose keys and how much; after, what its calls cost
  const ids = c.model_ids && c.model_ids.length ? c.model_ids : null;
  const keys = c.models && c.models.length ? h("div", { class: "checks", "data-lift": waiting ? "" : null }, h("span", { class: waiting ? "warn" : "", "data-k": "run-models-" + c.id,
    text: `${waiting ? "This run calls" : "Calls"} ${ids ? listWords(ids) : `${listWords(c.models)}, picking models as it runs,`} with ${waiting ? (mine ? "your" : `${lab.head}'s`) : `${c.approved_by || lab.head}'s`} key${c.models.length > 1 ? "s" : ""}, up to $${Number(c.model_cap != null ? c.model_cap : 2).toFixed(2)}` }),
    c.model_calls ? h("span", { text: c.model_calls.words }) : null,
) : null;
  const o = splitRun(c.log), ended = !waiting && !going, first = ended && o.res.length, lam = waiting ? null : lamLines(c, going);
  const draftFor = NB.cells.find((d) => d.kind === "draft" && d.run && d.run.id === c.id);
  const lockNote = draftFor && waiting ? h("div", { class: "checks", "data-lift": "" }, h("span", { class: "need", text: "It tests no idea yet: lock the drafted test and it runs with it, so its numbers count." }),
    h("button", { class: "link", type: "button", "data-k": "goto-draft-" + c.id, onclick: () => jump(draftFor.id) }, "See the drafted test")) : null;
  if (["done", "failed", "timed_out", "stopped"].includes(c.status)) {      // ended: its result, the code and printout a press away
    const failed = c.status === "failed" || (c.status === "done" && c.exit_code != null && c.exit_code !== 0);
    const word = c.status === "timed_out" ? (c.minutes ? `Stopped at its ${c.minutes}-minute limit` : "Stopped at its time limit") : c.status === "stopped" ? "Stopped" : "Ended";
    const more = c.status === "timed_out" && isPerson() && NB.me.member && c.minutes < 60
      ? h("div", { class: "checks", "data-lift": "" }, h("button", { class: "btn small", type: "button", "data-k": "more-minutes-" + c.id, "aria-haspopup": "menu", onclick: (ev) => moreMinutes(c, ev.currentTarget) }, "Run again with more minutes")) : null;
    return cell(c.id, { run, n, mark }, (c.pilot || c.explore) && !draftFor ? h("div", { class: "checks" }, pilotMark(c)) : null, keys,
      ...runResult(c, { out: o.rest, err: c.error, code: c.code, ok: c.status === "done" && !failed, word, failed }), more);
  }
  return cell(c.id, { run, n, mark },
    first ? h("div", { class: "box by" }, h("pre", null, ...head.filter(Boolean)), byline(c.by)) : null,
    (c.pilot || c.explore) && !draftFor ? h("div", { class: "checks" }, pilotMark(c)) : null, lockNote,
    first ? resultsBox(o.res, c.id) : null, keys, facts, lam ? lam.line : null,
    ...headLine(o.head, c.id) || [],
    ...codeBox(c.code, first ? undefined : c.by, c.id, first ? null : head, first ? 6 : 40),
    going ? runTelemetry(c, lam) : null,
    ...(() => {                                  // its output; a failure as one error block
      if (going || c.status === "done" || waiting) return [...output(first ? o.other : o.rest, c.id), c.error && !going && !waiting ? h("pre", { class: "out wrap errtext", text: c.error }) : null];
      const e = errorBlock(first ? o.other : o.rest, c.error, c.id);
      const more = c.status === "timed_out" && isPerson() && NB.me.member && c.minutes < 60
        ? h("div", { class: "checks" }, h("button", { class: "btn small", type: "button", "data-k": "more-minutes-" + c.id, "aria-haspopup": "menu", onclick: (ev) => moreMinutes(c, ev.currentTarget) }, "Run again with more minutes")) : null;
      return [...output(e.before, c.id), e.block, more];
    })());
}
// ---- what its people said before the notebook (the old messages): read-only, folded until opened
function discussionCell(c) {
  const open = ui.open.has("disc-" + c.id), ms = c.messages, first = ms[0], last = ms[ms.length - 1];
  const span = day(first.time) === day(last.time) ? day(first.time) : `${day(first.time)} to ${day(last.time)}`;
  return cell(c.id, { cls: "gap" },
    h("div", { class: "checks" }, h("span", { class: "dim", text: `Earlier discussion · ${ms.length} message${ms.length === 1 ? "" : "s"} · ${span} · read-only` }),
      moreBtn("disc-" + c.id, open ? "Hide it" : "Show it")),
    open ? h("div", { class: "outp talk" }, ...ms.map((k) => h("div", { class: "said" },
      h("p", { class: "who-at", text: `${k.from} · ${stamp(k.time)}` }), ...prose(k.text)))) : null);
}
// ---- a text cell: a member's own notes, drawn as safe text (headings, lists, bold, code, links; nothing else)
const noteKey = (id) => `bm_edit_${id}`;
function restoreNoteEdit() { ui.editNote = null; try { const v = JSON.parse(localStorage.getItem(noteKey(LAB)) || "null"); if (v && v.id) ui.editNote = v; } catch {} }
function keepNoteEdit() { if (!LAB) return; try { if (ui.editNote) localStorage.setItem(noteKey(LAB), JSON.stringify(ui.editNote)); else localStorage.removeItem(noteKey(LAB)); } catch {} }
function noteCell(c) {
  if (ui.gone && ui.gone.has(c.id)) return null;
  const ed = ui.editNote && ui.editNote.id === c.id ? ui.editNote : null;
  if (ed) {
    const ta = h("textarea", { class: "plain prose", rows: "3", maxlength: "20000", "aria-label": "Text", "data-k": "note-edit-" + c.id }); ta.value = ed.text; grow(ta);
    ta.addEventListener("input", () => { ed.text = ta.value; keepNoteEdit(); });
    const err = h("p", { class: "err", role: "alert" });
    if (ed.was == null) ed.was = c.text;                 // what it said when this edit began
    const clash = h("div");
    const save = async (guard = true) => {
      try { await api("PUT", `/labs/${enc(LAB)}/notes/${enc(c.id)}`, { text: ta.value, ...(guard ? { was: ed.was } : {}) }); ui.editNote = null; keepNoteEdit(); await refresh(true); }
      catch (x) { const now = conflictOf(x);
        if (typeof now === "string") fill(clash, conflictBox(now, () => { ta.value = ed.text = ed.was = now; keepNoteEdit(); fill(clash); ta.focus(); }, () => { fill(clash); save(false); }));
        else err.textContent = x.message; }
    };
    const cancel = () => { ui.editNote = null; keepNoteEdit(); draw(); };
    const form = h("form", { class: "box focus", style: "padding:10px 12px;display:grid;gap:8px", onsubmit: (e) => { e.preventDefault(); save(); },
      onkeydown: (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey || e.shiftKey)) { e.preventDefault(); save(); } else if (e.key === "Escape") { e.preventDefault(); cancel(); } } },
      ta, clash, h("div", { class: "row" }, h("button", { class: "btn primary small", type: "submit" }, "Save"), h("button", { class: "btn small", type: "button", onclick: cancel }, "Cancel"),
        h("span", { class: "hint", text: "Ctrl+Enter saves · Esc cancels · kept on this device until saved" })));
    return cell(c.id, { cls: "gap note draft" }, form, err);
  }
  const on = c.about ? NB.cells.find((k) => k.id === c.about) : null, forMe = c.to === ME.handle && !c.seen;
  const head_ = c.to || c.about ? h("p", { class: "notefor", "data-k": "notefor-" + c.id },
    c.to ? ["For ", h("b", { text: c.to === ME.handle ? "you" : nm(c.to) })] : "For everyone",
    on ? [" · on ", h("a", { href: "#c-" + on.id, onclick: (e) => { e.preventDefault(); jump(on.id); } }, cellName(on))] : null,
    forMe ? h("button", { class: "btn small", type: "button", "data-k": "note-seen-" + c.id, style: "margin-left:auto",
      onclick: press(async () => { await api("POST", `/labs/${enc(LAB)}/notes/${enc(c.id)}/seen`); return "Marked seen"; }) }, "Got it") : null) : null;
  return cell(c.id, { cls: "gap note" + (forMe ? " forme" : "") }, head_, c.quote ? h("blockquote", { class: "notequote" }, h("mark", { text: c.quote })) : null,
    h("div", { class: "outp textcell", ondblclick: () => canEditNote(c) && editNote(c) }, ...prose(c.text)),
    h("p", { class: "noteby", text: `${who(c.by).you ? "You" : c.by} · ${stamp(c.updated)}${c.updated - c.created > 2 ? " · edited" : ""}` }));
}
const canEditNote = (c) => isPerson() && c.by === ME.handle;     // its author's words: the head hides or deletes, never rewrites
function editNote(c) { ui.editNote = { id: c.id, text: c.text, was: c.text }; keepNoteEdit(); draw(); const t = app.querySelector(`[data-k="note-edit-${CSS.escape(c.id)}"]`); if (t) { t.focus(); t.setSelectionRange(t.value.length, t.value.length); } }
// deleting your text cell: gone from the page at once, Undo for a few seconds, then gone from the hub
const pendingDeletes = new Map();
function deleteNote(c) {
  ui.gone = ui.gone || new Set(); ui.gone.add(c.id); draw();
  const lab = LAB, go = () => { pendingDeletes.delete(c.id); api("DELETE", `/labs/${enc(lab)}/notes/${enc(c.id)}`).then(() => refresh(true)).catch((x) => { ui.gone.delete(c.id); toast(x.message); draw(); }); };
  pendingDeletes.set(c.id, { lab, timer: setTimeout(go, 8000) });
  toast("Text cell deleted", { label: "Undo", ms: 8000, run: () => { const p = pendingDeletes.get(c.id); if (p) clearTimeout(p.timer); pendingDeletes.delete(c.id); ui.gone.delete(c.id); draw(); } });
}
addEventListener("pagehide", () => {               // leaving with a delete still in its Undo window: it goes now
  for (const [id, p] of pendingDeletes) { clearTimeout(p.timer); try { fetch(`/labs/${enc(p.lab)}/notes/${enc(id)}`, { method: "DELETE", headers: { Authorization: "Bearer " + KEY }, keepalive: true }); } catch {} }
  pendingDeletes.clear();
});

// ---- a private note on any cell: yours alone. Never sent to an agent, a shared page or a report (cellnotes.py). It is one read
// for the notebook, made after the notebook opens, and it comes from your own sign-in only. The cell's ⋯ adds or edits it; it shows
// as a quiet grey line under the cell's words; tapping the line edits it; saving empty text deletes it.
const PN = { lab: null, map: {}, rev: 0, gen: 0, ok: false };      // gen: a read or save that outlives a sign-out or a notebook change is dropped; ok: this notebook's notes are in
const PN_MAX = 2000;
const pnReset = () => { PN.lab = null; PN.map = {}; PN.rev++; PN.gen++; PN.ok = false; ui.pnote = null; };
async function loadPnotes(id) {
  if (!isPerson() || !NB || !NB.me || !NB.me.member || PN.lab === id) return;
  PN.lab = id; const gen = PN.gen;
  try {
    const got = await api("GET", `/labs/${enc(id)}/cell-notes`);
    if (LAB !== id || PN.gen !== gen) return;
    PN.map = got && got.notes || {}; PN.ok = true; PN.rev++;
    if (Object.keys(PN.map).length && NB) draw({ live: true });
  } catch { if (LAB === id && PN.gen === gen) PN.lab = null; }      // the next read of the notebook tries again
}
const pkey = (c) => { const b = NB && baseOf(c.id); return b ? chainKey(b) : c.id; };     // a code cell's versions share one note
const pnotable = (c) => isPerson() && NB && NB.me && NB.me.member && c.kind !== "draft" && !!c.id;
function editPnote(c) {
  if (!PN.ok) { toast("Your notes are still loading. Try again in a moment."); loadPnotes(LAB); return; }      // never start on a blank that hides what is saved
  const id = pkey(c);
  ui.pnote = { id, kind: c.kind, text: PN.map[id] ? PN.map[id].text : "" }; PN.rev++; draw();
  const t = app.querySelector(`[data-k="pnote-edit-${CSS.escape(id)}"]`); if (t) { t.focus(); t.setSelectionRange(t.value.length, t.value.length); t.scrollIntoView({ block: "center" }); }
}
function pnoteLine(c, el) {
  const body = el && el.querySelector(":scope > .cbody");
  if (!body || !pnotable(c)) return el;
  const id = pkey(c), ed = ui.pnote && ui.pnote.id === id ? ui.pnote : null, n = PN.map[id];
  if (!ed && !n) return el;
  let node;
  if (ed) {
    const lab = LAB, gen = PN.gen, ta = h("textarea", { class: "plain", rows: "2", maxlength: String(PN_MAX), "aria-label": "Your private note", placeholder: "Only you can see this", "data-k": "pnote-edit-" + id });
    ta.value = ed.text; grow(ta); ta.addEventListener("input", () => { ed.text = ta.value; });
    const err = h("p", { class: "err", role: "alert" });
    const cancel = () => { ui.pnote = null; PN.rev++; draw(); const b = app.querySelector(`[data-k="pnote-${CSS.escape(id)}"]`) || app.querySelector(`[data-k="ct-more-${CSS.escape(c.id)}"]`); if (b) b.focus(); };
    const save = async () => {
      if (ed.busy) return;                                   // one save at a time
      const sent = ta.value; ed.busy = true;
      try {
        const r = await api("PUT", `/labs/${enc(lab)}/cell-notes/${enc(id)}`, { text: sent, kind: c.kind });
        if (LAB !== lab || PN.gen !== gen) return;
        if (r.note) PN.map[id] = r.note; else delete PN.map[id];
        if (ui.pnote === ed && ed.text === sent) ui.pnote = null;      // more typed meanwhile, or another editor opened: that stays
        PN.rev++; draw();
      } catch (x) { err.textContent = x.message; }
      finally { ed.busy = false; }
    };
    node = h("form", { class: "pnote editing", "data-k": "pnote-form-" + id, onsubmit: (e) => { e.preventDefault(); save(); },
      onkeydown: (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancel(); } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); } } },
      h("span", { class: "pn-tag", text: "Private note" }), ta, err,
      h("div", { class: "row" }, h("button", { class: "btn primary small", type: "submit" }, "Save"), h("button", { class: "btn small", type: "button", onclick: cancel }, "Cancel"),
        h("span", { class: "hint", text: "Only you see this. Clear it and save to delete it." })));
  } else {
    node = h("button", { class: "pnote", type: "button", "data-k": "pnote-" + id, title: `Only you can see this. Written ${stamp(n.created)}. Tap to edit.`, onclick: () => editPnote(c) },
      h("span", { class: "pn-tag", text: "Private note" }), " ", h("span", { class: "pn-text", text: n.text }), " ", h("span", { class: "pn-at", text: ago(n.updated) }));
  }
  const at = body.querySelector(":scope > .say, :scope > .isay");
  if (at) { if (at.matches(".isay")) node.classList.add("flush"); at.after(node); } else { const c0 = [...body.children].find((k) => !k.matches(".ctools, .hiddenline")); if (c0) c0.after(node); else body.append(node); }
  return el;
}

// ---- what each cell lets you do: only what the hub allows this person, on that cell (the referee principle: change what
// isn't evidence yet, never rewrite evidence; evidence can only be hidden from the view)
// ---- trace: an idea's work, lit up. Asked for (Trace its work, in an idea's or verdict's ⋯), never on hover: its idea,
// the ideas it led to, their tasks, runs, variants, checks, verdicts and the notes on them keep their ink and a rule in
// the gutter; the rest fades (back on hover or focus). A line at the top says what is traced: Next, Clear (or Esc).
function traceSet(hid) {
  const set = new Set(), mine = new Set([hid]);
  const walk = (n, inside) => {
    const here = inside || (n.kind === "idea" && n.idea === hid);
    if (here) { if (n.cell) set.add(n.cell); for (const v of n.versions || []) if (v.cell) set.add(v.cell); if (n.kind === "idea") mine.add(n.idea); }
    for (const k of n.children || []) walk(k, here);
  };
  for (const n of (NB.runs ? NB.runs.tree : [])) walk(n, false);
  for (const c of NB.cells) if (c.idea && mine.has(c.idea)) set.add(c.id);
  for (let x = idea(hid), seen = new Set([hid]); x && x.from && !seen.has(x.from); x = idea(x.from)) {     // what it came from: that idea and its verdict
    seen.add(x.from); for (const c of NB.cells) if (c.idea === x.from && (c.kind === "idea" || c.kind === "verdict")) set.add(c.id);
  }
  const tasks = new Set(NB.cells.filter((c) => set.has(c.id) && c.task != null && c.kind === "task").map((c) => c.task));
  for (const c of NB.cells) if ((c.kind === "check" && tasks.has(c.of)) || (c.kind === "note" && set.has(c.about))) set.add(c.id);
  return set;
}
function startTrace(hid) {
  ui.trace = { lab: LAB, idea: hid };
  const dt = detours().get(hid);                 // a detour opens, to show what it did
  if (dt) ui.open.add(dt.key);
  draw();
  requestAnimationFrame(() => traceNext(true));
}
function traceNext(first) {
  const all = [...document.querySelectorAll(".cell.traced")];
  const to = first ? all[0] : all.find((el) => el.getBoundingClientRect().top > innerHeight * 0.4) || all[0];
  if (to) to.scrollIntoView({ block: "center", behavior: smooth() });
}
const clearTrace = () => { ui.trace = null; draw(); };
function traceBar(set) {
  const x = idea(ui.trace.idea);
  return h("div", { class: "tracebar", role: "status", "data-k": "trace-bar" }, h("div", { class: "gut" }),
    h("div", { class: "cbody" }, h("b", { text: x ? x.label : "Idea" }), x ? h("span", { class: "gist", text: iname(x) }) : null,
      h("span", { class: "grow" }),
      ib(IC.nextDown, "Next", { "data-k": "trace-next", onclick: () => traceNext(false) }),
      ib(IC.x, "Clear (Esc)", { "data-k": "trace-clear", "aria-keyshortcuts": "Escape", onclick: clearTrace })));
}
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !ui.trace || e.defaultPrevented || document.querySelector("dialog[open]")) return;
  if (e.target.closest && e.target.closest("input, textarea, [contenteditable], .menu")) return;
  clearTrace();
});
function cellActions(c) {
  const tr = (c.kind === "idea" || c.kind === "verdict") && c.idea && idea(c.idea) ? [{ key: "trace", label: "Trace", run: () => startTrace(c.idea) }] : [];
  return [...tr, ...cellActs(c)];
}
function cellActs(c) {
  if (!isPerson() || !NB.me.member) return c.kind === "run" || c.kind === "experiment" ? [...copyActs(c), ...compareAct(c)] : [];
  const head = isHead(), mine = !!c.mine, acts = [];
  const add = (key, label, icon, run, extra) => acts.push({ key, label, icon, run, ...extra });
  const x = c.idea && idea(c.idea);
  if (c.kind === "note") {
    if (canEditNote(c)) add("edit", "Edit", null, () => editNote(c));
    if (isPerson() && (c.by === ME.handle || isHead())) add("delete", "Delete", null, () => deleteNote(c));      // at once, with Undo: no question first
  } else if (c.kind === "run" || c.kind === "experiment") {
    const going = c.kind === "experiment" && ["approved", "running"].includes(c.status);
    if (!going && (mine || head)) add("edit", c.kind === "experiment" && c.status === "proposed" ? "Edit" : "Edit as a new version", null, async () => {
      const lab = LAB, code = await wholeCode(lab, c).catch((e) => { toast(e.message); return null; });
      if (code == null || LAB !== lab) return;
      const b = baseOf(c.id), tip = b && b.versions && b.versions.length ? chainOf(b)[chainOf(b).length - 1] : c;      // a new version follows the newest
      addDraft("code", { code, title: c.title && c.title !== "Code cell" ? c.title : "", replaces: tip.ref, of: c.kind === "run" ? `code run ${c.run}` : `“${c.title}”`, idea: x && x.test ? x.id : "" });
    });
    if (ranOne(c)) add("variant", "Try a variant", null, async () => {      // a branch: its own run, from this code
      const lab = LAB, code = await wholeCode(lab, c).catch((e) => { toast(e.message); return null; });
      if (code == null || LAB !== lab) return;
      addDraft("code", { code, title: c.title && c.title !== "Code cell" ? `${c.title}, variant` : "", from_run: c.ref, of: runLabel(c.ref) });
    });
    if (c.kind === "experiment" && c.status === "proposed" && (mine || head)) {
      if (c.by !== ME.handle) add("decline", "Decline", null, press(() => api("POST", `/experiments/${enc(c.id)}/decline`)), { rule: true });
      else add("cancel", "Cancel", null, press(() => api("POST", `/experiments/${enc(c.id)}/stop`)), { ask: "Cancel this run before it starts?", yes: "Cancel the run" });
    }
    if (c.kind === "experiment" && !going && c.status !== "proposed" && c.status !== "declined") add("again", "Run again, exactly as it was", null, press(async () => { await api("POST", `/experiments/${enc(c.id)}/again`); return "Running it again"; }));
    if (c.kind === "experiment" && c.model_ids && c.model_ids.length && !going) add("model", "Test another model…", null, () => runSwitchSheet(c));
    acts.push(...copyActs(c), ...compareAct(c));
  } else if (c.kind === "idea" && x) {
    const may = x.by === ME.handle || head, open = !x.test && !x.decided_by && ["untested", "testing"].includes(x.status);
    const live = x.status !== "withdrawn", ags = agentsIn();
    if (live && ags.length && x.status !== "untested") add("test", "Test it again", null, () => testIdea(x));       // untested: the gutter's ▷ tests it
    if (live && !x.test && may && !x.tasks.length) add("lock", "Lock a test", null, () => lockTest(x));
    if (live && x.test) add("code", "Run your own code for it", null, () => addDraft("code", { idea: x.id }));
    if (live && ags.length && x.novelty.state === "waiting") add("prior", "Has anyone shown this?", null, () => askPrior(x));
    const searched = NB.cells.some((k) => k.kind === "novelty" && k.idea === x.id);       // a prior-work answer, or a question out
    if (may && open && x.status === "untested" && !x.tasks.length && !searched) add("edit", "Edit", null, () => editIdea(x));
    if (may && open) add("withdraw", "Withdraw", null, press(async () => { await api("POST", `/hypotheses/${enc(x.id)}/withdraw`); return `“${iname(x)}” withdrawn. It stays in the record.`; }),
      { ask: `Withdraw “${iname(x)}”? It leaves play and stays in the record.`, yes: "Withdraw" });
    if (live) add("subnotebook", "Start a subnotebook…", null, () => startSubnotebookSheet(x), { rule: true });
  } else if (c.kind === "verdict" && x) {
    if (x.status !== "withdrawn") add("subnotebook", "Start a subnotebook…", null, () => startSubnotebookSheet(x));
  } else if (c.kind === "draft") {
    const an = askedNote(c);
    if (an) add("asked", an.by === ME.handle ? "What you asked" : `What ${nm(an.by)} asked`, null, () => sheet({ title: an.by === ME.handle ? "What you asked" : `What ${nm(an.by)} asked`, no: null,
      body: [h("p", { class: "hint", text: `${hhmm(an.at)}, ${day(an.at)}` }), h("p", { class: "askedfull", text: an.text })] }));
    if (c.by === ME.handle || head) add("delete", "Delete", null, press(async () => { await api("DELETE", `/idea-drafts/${enc(c.id)}`); return "Deleted. Nothing was locked."; }), { ask: "Delete this idea? Nothing was locked yet.", yes: "Delete" });
  } else if ((c.kind === "task" || c.kind === "check") && c.status === "waiting" && (c.giver === ME.handle || head)) {
    if (c.kind === "task" && !c.purpose && !c.started && !c.finished && !c.result) add("edit", "Edit what it asks", null, () => editTask(c));
    add("cancel", "Cancel", null, press(async () => { await api("POST", `/tasks/${c.task}/drop`); return "Cancelled"; }), { ask: "Cancel this task? It stays in the activity.", yes: "Cancel the task" });
  } else if (c.kind === "task" && c.result) add("copy-out", "Copy the result", null, () => copyText(c.result, "the result"));
  if (c.kind === "task") {
    if ((head || c.giver === ME.handle) && !c.run && (!c.purpose || COORD.includes(c.purpose)) && c.status !== "stopped") { const gs = givers(c);
      if (gs.length) add("give", "Give to…", null, gs[0].run, { sub: () => gs.map((g) => ({ label: nm(g.handle), run: g.run })) }); }
    if (c.status === "done" && !c.purpose && agentsIn().some((a) => a.handle !== c.by)) add("second", c.checks.length ? "Another second opinion" : "Get a second opinion", null, () => secondOpinion(c));
    const a = AGENTS[c.by];
    if (a && a.person === ME.handle && a.model && ["waiting", "working"].includes(c.status) && (c.model_label || c.model_mode) && !openAsks(c).some((q) => q.proposal))
      add("model", c.status === "working" ? "Switch model…" : "Pick model…", null, () => taskModelSheet(c), { about: c.model_label || "" });
  }
  if (c.kind === "verdict" || c.kind === "night") {
    add("plot", "Download the plot", null, () => savePlot(c, "svg"), { sub: () => [{ label: "As SVG", run: () => savePlot(c, "svg") }, { label: "As PNG", run: () => savePlot(c, "png") }] });
  }
  if (c.hidden) { if (mine || head || c.hidden.by === ME.handle) add("unhide", "Unhide", null, press(() => api("DELETE", `/labs/${enc(LAB)}/hidden/${enc(c.id)}`))); }
  else if ((mine || head) && c.kind !== "signoff" && c.kind !== "draft") add("hide", "Hide from the notebook", null, press(async () => { await api("POST", `/labs/${enc(LAB)}/hidden`, { cell: c.id }); return "Hidden. Nothing in the record changed."; }));
  if ((c.kind === "task" || c.kind === "check") && c.status === "stuck" && !c.on_run && (c.giver === ME.handle || head)) add("drop", "Drop it", null, dropTask(c), { rule: true });
  if ((c.kind === "task" || c.kind === "check") && c.status === "working" && mayStop(c)) add("stop", "Stop", null, stopBtn(c).onclick);
  if (c.kind === "experiment" && ["approved", "running"].includes(c.status) && !c.stop_requested) add("stop", "Stop", null, press(async () => { await api("POST", `/experiments/${enc(c.id)}/stop`); return "Stopping"; }));
  if ((c.kind === "task" || c.kind === "check") && c.status === "stopped" && mayStop(c)) {
    const lab = LAB, task = c.task, gs = c.kind === "task" && (head || c.giver === ME.handle) ? givers(c) : [];
    acts.unshift(...[{ key: "resume", label: "Resume", run: here(lab, press(async () => (await api("POST", `/tasks/${task}/resume`)).said)) },
      gs.length ? { key: "give-else", label: "Give to someone else", run: gs[0].run, sub: () => gs.map((g) => ({ label: nm(g.handle), run: g.run })) } : null,
      mayReply(c) ? { key: "reply", label: `Reply to ${nm(c.by)}`, run: () => openReply(c, null) } : null].filter(Boolean));
    if (head || c.giver === ME.handle) add("drop", "Drop it", null, dropTask(c), { rule: true });
  }
  if (pnotable(c)) acts.push({ key: "pnote", label: PN.map[pkey(c)] ? "Edit note" : "Add a note", icon: null, run: () => editPnote(c), about: "private" });
  if (othersIn().length && c.kind !== "note") add("note-for", "Note for someone…", null, () => noteSheet(c, selIn(c.id)));
  return acts;
}
async function copyText(text, what) {
  let ok = false;
  try { await navigator.clipboard.writeText(text); ok = true; } catch { ok = legacyCopy(text, document.activeElement); }
  if (ok) done(null, "Copied"); else toast(`This browser wouldn't copy ${what || "it"}. Select it and copy it by hand.`);
}
// one Copy button: the code, or (when there is any) its output, from a small menu
const copyActs = (c) => { const out = (c.kind === "run" ? c.stdout : c.log) || "";
  return [{ key: "copy", label: out.trim() ? "Copy" : "Copy the code", icon: null, run: () => copyText(c.code || "", "the code"),
    sub: out.trim() ? () => [{ label: "Copy the code", run: () => copyText(c.code || "", "the code") }, { label: "Copy the output", run: () => copyText(out, "the output") }] : null }]; };
// Compare with…: the other runs, newest first, in a small menu
// (its own family first: the run it was a variant of, its variants, and its other versions; then the rest, newest first)
const kinOf = (c, k) => k.ref === c.from_run ? "its parent" : k.from_run === c.ref ? "a variant of it" : k.ref === c.replaces || k.replaces === c.ref
  || (c.versions || []).some((v) => v.ref === k.ref) ? (k.replaces === c.ref ? "its next version" : "an earlier version") : null;
const compareAct = (c) => { const all = NB.cells.flatMap((k) => k.kind === "run" || k.kind === "experiment" ? [k, ...(k.versions || [])] : []).filter((k) => k.ref !== c.ref && k.label);
  const kin = all.filter((k) => kinOf(c, k)), others = [...kin, ...all.filter((k) => !kinOf(c, k)).slice(-12).reverse()].slice(0, 14);
  return others.length ? [{ key: "compare", label: "Compare with…", icon: null, run: () => compareRuns(c.ref, others[0].ref), sub: () => others.map((k) =>
    ({ label: k.label, about: kinOf(c, k) || "", title: [nm(k.by), short(k.title && k.title !== "Code cell" ? k.title : (k.code || "").split("\n")[0], 60)].filter(Boolean).join(" · "), run: () => compareRuns(c.ref, k.ref) })) }] : []; };
const compareRuns = (a, b) => go(`n/${enc(LAB)}/compare/${enc(a)}/${enc(b)}`);
// the toolbar at a cell's top right, shown on hover and on focus; a delete asks here, inline, first
// Edit and Run again are icons (a pen, ▷); everything rarer is behind ⋯, by name. Nothing here repeats the gutter's button.
const FRONT_TOOLS = { edit: "edit", again: "play" };
function ctools(c, acts) {
  if (!acts.length) return null;
  const ask = (a, e) => { if (a.ask) { ui.confirm = { id: c.id, key: a.key }; draw(); const y = app.querySelector(`[data-k="yes-${CSS.escape(c.id)}"]`); if (y) y.focus(); } else a.run(e); };
  const front = acts.filter((a) => FRONT_TOOLS[a.key]), rest = acts.filter((a) => !FRONT_TOOLS[a.key]);
  return h("div", { class: "ctools", role: "toolbar", "aria-label": "Cell actions" },
    ...front.map((a) => h("button", { class: "ct", type: "button", "data-k": `ct-${a.key}-${c.id}`, "aria-label": a.label, title: a.label, onclick: (e) => ask(a, e) }, IC[FRONT_TOOLS[a.key]]())),
    rest.length ? h("button", { class: "ct", type: "button", "data-k": `ct-more-${c.id}`, "aria-haspopup": "menu", "aria-expanded": "false", "aria-label": "More", title: "More",
      onclick: (e) => menu(e.currentTarget, rest.flatMap((a) => [a.rule ? "-" : null, a.sub ? { label: a.label, sub: a.sub } : { label: a.label, about: a.about, run: () => ask(a, { currentTarget: null }) }])) }, IC.more()) : null);
}
function confirmLine(c, acts) {
  const a = ui.confirm && ui.confirm.id === c.id && acts.find((x) => x.key === ui.confirm.key);
  if (!a) return null;
  const no = () => { ui.confirm = null; draw(); const b = app.querySelector(`[data-k="ct-${CSS.escape(a.key)}-${CSS.escape(c.id)}"]`) || app.querySelector(`[data-k="ct-more-${CSS.escape(c.id)}"]`); if (b) b.focus(); };
  return h("div", { class: "confirm", role: "alert", onkeydown: (e) => { if (e.key === "Escape") { e.preventDefault(); no(); } } }, h("span", { text: a.ask }),
    h("button", { class: "btn small danger", type: "button", "data-k": "yes-" + c.id, onclick: (e) => { ui.confirm = null; a.run(e); if (c.kind === "note") return; draw(); } }, a.yes),
    h("button", { class: "btn small", type: "button", onclick: no }, "Keep it"));
}
// every cell gets its toolbar, an inline question when one is asked, the line that says it's hidden, and its versions.
// base: the cell as the notebook sends it (for code with versions, the one that ran last); c: the version in view
function decorate(c, el, base = c) {
  if (!el) return null;
  const acts = cellActions(c), body = el.querySelector(":scope > .cbody");
  if (body) {
    const tools = ctools(c, acts);
    if (tools) { body.prepend(tools); if (body.querySelector(":scope > .box.by > .who")) tools.classList.add("byside"); }   // left of the author, never over it
    const ask = confirmLine(c, acts);
    if (ask) body.append(ask);
    if (c.hidden) {
      el.classList.add("hiddencell");
      body.prepend(h("p", { class: "hiddenline", text: `Hidden by ${who(c.hidden.by).you ? "you" : c.hidden.by} · ${stamp(c.hidden.at)}. Nothing in it was changed.` }));
    }
    if (base.versions && base.versions.length) body.append(...versionLine(c, base).filter(Boolean));
  }
  return el;
}
// ---- the versions of a code cell: they stay where the work started, and the cell shows the newest that ran.
// A compact switch (v1 · v2) shows any other; a version that hasn't run yet waits here, in its cell, never at the bottom.
const chainOf = (base) => [base, ...(base.versions || [])].sort((a, b) => (a.version || 0) - (b.version || 0));
const chainKey = (base) => chainOf(base)[0].id;
const baseOf = (id) => NB && NB.cells.find((k) => k.id === id || (k.versions || []).some((v) => v.id === id || v.ref === id) || k.ref === id);
function inView(base) {                       // the version of a code cell this reader is looking at
  const want = base.versions && base.versions.length && ui.ver[chainKey(base)];
  return want && chainOf(base).find((v) => v.id === want) || base;
}
const NOT_RUN = { proposed: "waiting for approval", approved: "queued", running: "running", declined: "declined", stopped: "stopped before it ran" };
const ranOne = (v) => v.kind === "run" || (["done", "failed", "timed_out", "stopped"].includes(v.status) && v.seconds != null);
function versionLine(c, base) {
  const chain = chainOf(base), key = chain[0].id;
  const pick = (v) => () => { if (v === base) delete ui.ver[key]; else ui.ver[key] = v.id; draw(); const b = app.querySelector(`[data-k="ver-${CSS.escape(key)}-${v.version}"]`); if (b) b.focus(); };
  const label = (v) => `Version ${v.version}` + (ranOne(v) ? `, ran ${stamp(v.time)}` : `, ${NOT_RUN[v.status] || "not run"}`) + (v.hidden ? ", hidden" : "") + (v === base ? ", the newest that ran" : "");
  const sw = h("span", { class: "vsw", role: "group", "aria-label": "Versions of this code" }, ...chain.map((v) =>
    h("button", { class: "vbtn" + (v.hidden ? " dim" : ""), type: "button", "data-k": `ver-${key}-${v.version}`, "aria-pressed": String(v === c), title: label(v), "aria-label": label(v), onclick: pick(v) }, `v${v.version}`)));
  const waits = chain.filter((v) => v !== c && v.version > (base.version || 0) && !ranOne(v)).map((v) => {      // (the one in view says so itself)
    const mine = isPerson() && (isHead() || v.runner && AGENTS[v.runner] && AGENTS[v.runner].person === ME.handle);
    const word = v.status === "proposed" ? (mine ? "waiting for your approval" : `waiting for ${v.runner && AGENTS[v.runner] ? AGENTS[v.runner].person : NB.lab.head}'s approval`) : NOT_RUN[v.status] || "not run";
    return h("span", { class: "vwait" }, h("span", { class: v.status === "proposed" ? "need" : "", text: `v${v.version} ${word}` }),
      v.status === "proposed" && mine ? [" · ", h("button", { class: "link", type: "button", "data-k": `vgo-${v.id}`, onclick: press(async () => { await api("POST", `/experiments/${enc(v.id)}/approve`, {}); return "Approved: it runs next"; }) }, "Approve and run"),
        " · ", h("button", { class: "link", type: "button", "data-k": `vno-${v.id}`, onclick: press(() => api("POST", `/experiments/${enc(v.id)}/decline`)) }, "Decline")] : null,
      v !== c ? [" · ", h("button", { class: "link", type: "button", "data-k": `vsee-${v.id}`, onclick: pick(v) }, "See its code")] : null);
  });
  const note = c !== base ? h("p", { class: "hint vnote2", text: `Version ${c.version} of ${chain.length}` + (ranOne(c) ? ` · ran ${stamp(c.time)} · stays in the record` : ` · ${NOT_RUN[c.status] || "not run"}`) + (ranOne(base) ? ` · v${base.version} is the newest that ran` : "") }) : null;
  return [h("div", { class: "checks vers" }, h("span", { class: "dim", text: "versions" }), sw, ...waits), note];
}
// ---- where a run came from: "run 2  from: H1 … · task 4 · v2 of run 1 · builds on run 3", each part a link to its cell
const runLabel = (ref) => (NB && NB.labels && NB.labels[ref]) || ref;
// the names of the other runs a cell's from line or counted line shows: when one is renamed, the cell is drawn again
const namesIn = (c, x) => [c, ...(c.versions || [])].flatMap((v) => [v.from_run, ...(v.builds_on || []), ...(v.checks || [])])
  .concat(x && x.counted ? x.counted.map((u) => u.run) : []).filter(Boolean).map(runLabel);
function jumpRun(ref) {                       // a version that isn't the one in view is switched to first
  const b = baseOf(ref), v = b && chainOf(b).find((x) => x.ref === ref);
  if (v && b.versions && b.versions.length) { if (v === b) delete ui.ver[chainKey(b)]; else ui.ver[chainKey(b)] = v.id; draw(); }
  jump(ref);
}
const runLink = (ref, text) => baseOf(ref) ? h("a", { href: "#c-" + baseOf(ref).id, onclick: (e) => { e.preventDefault(); jumpRun(ref); } }, text || runLabel(ref)) : h("span", { text: text || runLabel(ref) });
const cellLink = (id, text) => NB.cells.some((k) => k.id === id) ? h("a", { href: "#c-" + id, onclick: (e) => { e.preventDefault(); jump(id); } }, text) : text;
const joined = (xs, sep = ", ") => xs.flatMap((x, i) => i ? [sep, x] : [x]);
function fromLine(c) {
  const x = c.idea && idea(c.idea), parts = [];
  if (x) parts.push([cellLink(x.id, x.label), ` ${gist(x.text, 4)}`]);
  if (c.task != null) parts.push(cellLink(`t${c.task}`, `${nm(c.task_by)}'s task “${gist(c.task_what, 4)}”`));
  if ((c.version || 1) > 1) { const b = baseOf(c.ref), root = b ? chainOf(b)[0] : null; parts.push([`v${c.version} of `, root ? runLink(root.ref) : (c.label || "").replace(/ v\d+$/, "")]); }
  if (c.from_run) parts.push(["variant of ", runLink(c.from_run)]);
  if (c.builds_on && c.builds_on.length) parts.push(["builds on ", ...joined(c.builds_on.map((r) => runLink(r)))]);
  const ck = c.check && !(c.checks && c.checks.length) ? NB.cells.find((k) => k.kind === "check" && k.task === c.task) : null,
    of = ck && NB.cells.find((k) => k.kind === "task" && k.task === ck.of);
  const line = c.checks && c.checks.length ? [kw("check:"), " ", ...joined(c.checks.map((r) => runLink(r))), c.check_seeds ? ` ${c.check_seeds}` : "", ...parts.flatMap((p) => [" · ", p])]
    : of ? [kw("check:"), " ", cellLink(of.id, `${nm(of.by)}'s task “${gist(of.what, 4)}”`), ...parts.flatMap((p) => [" · ", p])]
    : parts.length ? [kw("from:"), " ", ...joined(parts, " · ")] : [];
  return h("span", { class: "fromln" }, h("span", { class: "rl", text: c.label || "" }), line.length ? "  " : null, ...line.flat(2));
}
function seedWords(seeds) {                  // "seeds 1–5", "seeds 1, 3 and 7", "seed 2"
  const s = [...new Set(seeds)].sort((a, b) => (/^-?\d+$/.test(a) && /^-?\d+$/.test(b) ? a - b : String(a).localeCompare(String(b))));
  if (!s.length) return "";
  if (s.length === 1) return `seed ${s[0]}`;
  if (s.every((v) => /^-?\d+$/.test(v)) && s.every((v, i) => +v === +s[0] + i)) return `seeds ${s[0]}–${s[s.length - 1]}`;
  return s.length > 6 ? `${s.length} seeds` : `seeds ${listWords(s)}`;
}
// the runs a verdict was taken on, as the hub counted them
const countedLine = (x) => x.counted && x.counted.length ? h("p", { class: "counted mono" }, h("span", { class: "dim", text: "counted: " }),
  ...joined(x.counted.map((u) => h("span", null, runLink(u.run), u.seeds.length ? h("span", { class: "dim", text: ` (${seedWords(u.seeds)})` }) : null)))) : null;
// a code cell's whole code: the notebook sends long code cut short, so ask for all of it when it was
async function wholeCode(lab, c) {
  if (!c.code_clipped) return c.code;
  const nb = await api("GET", `/labs/${enc(lab)}/notebook?full=1&hidden=1`);
  const x = nb.cells.flatMap((k) => [k, ...(k.versions || [])]).find((k) => k.id === c.id);   // any version
  if (!x) throw new Error("That cell isn't in the notebook any more.");
  return x.code;
}
// the line above the cells when some are hidden: how many, and Show
function hiddenNote() {
  const n = (NB.hidden || []).length;
  if (!n) return null;
  return h("div", { class: "hiddennote", role: "status" }, h("span", { text: `${n} hidden cell${n === 1 ? "" : "s"}` }), " · ",
    h("button", { class: "link", type: "button", "data-k": "show-hidden", "aria-pressed": String(!!ui.showHidden), onclick: () => { ui.showHidden = !ui.showHidden; refresh(true); } }, ui.showHidden ? "Hide them" : "Show"));
}
async function editIdea(x) {
  const t = area({ rows: "3", maxlength: "600" }); t.value = x.text;
  await sheet({ title: `Edit “${iname(x)}”`, yes: "Save", busy: "Saving…", body: [h("p", { class: "hint", text: "Its words can change until its test is locked or work on it starts. After that it's evidence." }), field("The idea, in a sentence", t)],
    run: () => { if (t.value.trim().length < 3) throw new Error("Say the idea in a sentence."); return api("PUT", `/hypotheses/${enc(x.id)}`, { text: t.value.trim() }); } });
}
async function editTask(c) {
  const t = area({ rows: "4", maxlength: "1000" }); t.value = c.what;
  await sheet({ title: `Edit task ${c.task}`, yes: "Save", busy: "Saving…", body: [h("p", { class: "hint", text: `${nm(c.by)} hasn't started it. Once work starts, what it asked is part of the record.` }), field("What it asks", t)],
    run: () => { if (!t.value.trim()) throw new Error("Say what to do."); return api("PUT", `/tasks/${c.task}`, { what: t.value.trim() }); } });
}
// a plot as a file: the SVG with its colours written in, or a PNG drawn from it at twice the size
function savePlot(c, kind) {
  const svg = app.querySelector(`#c-${CSS.escape(c.id)} svg.plot`);
  if (!svg) return toast("This cell has no plot yet.");
  // a plot for a paper or a slide: in the light palette, whatever the screen shows now
  const root = document.documentElement, was = root.getAttribute("data-theme");
  root.setAttribute("data-theme", "light");
  const clone = svg.cloneNode(true), from = [svg, ...svg.querySelectorAll("*")], to = [clone, ...clone.querySelectorAll("*")];
  from.forEach((el, i) => { const cs = getComputedStyle(el); for (const p of ["fill", "stroke", "stroke-width", "stroke-dasharray", "opacity", "font-size", "font-family", "font-weight", "text-anchor", "dominant-baseline"]) { const v = cs.getPropertyValue(p); if (v) to[i].style.setProperty(p, v); } });
  const box = svg.viewBox.baseVal, w = box && box.width || svg.clientWidth, hh = box && box.height || svg.clientHeight;
  clone.setAttribute("xmlns", SVGNS); clone.setAttribute("width", w); clone.setAttribute("height", hh);
  clone.insertBefore(s("rect", { x: box ? box.x : 0, y: box ? box.y : 0, width: w, height: hh, fill: getComputedStyle(document.body).backgroundColor }), clone.firstChild);
  if (was == null) root.removeAttribute("data-theme"); else root.setAttribute("data-theme", was);
  const text = new XMLSerializer().serializeToString(clone), name = `${(idea(c.idea) || {}).label || c.id}-plot`;
  if (kind === "svg") return saveFile(text, `${name}.svg`, "image/svg+xml");
  const img = new Image();
  img.onload = () => { const cv = h("canvas", { width: String(w * 2), height: String(hh * 2) }); const g = cv.getContext("2d"); g.scale(2, 2); g.drawImage(img, 0, 0, w, hh);
    try { cv.toBlob((b) => b ? saveBlob(b, `${name}.png`) : toast("This browser couldn't make a PNG. Download the SVG instead.")); } catch { toast("This browser couldn't make a PNG. Download the SVG instead."); } };
  img.onerror = () => toast("This browser couldn't make a PNG. Download the SVG instead.");
  img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(text);
}
// Saving a file. A computer: a link with download, clicked. An iPhone or iPad (Safari, and above all the app on the Home
// Screen) drops that silently, so there the file goes to the share sheet (Save to Files, AirDrop, Mail). The share
// sheet needs a fresh tap: after a slow fetch the tap that asked has run out, so one more tap opens it (fileReady).
// Where files can't be shared, the same sheet holds a link to open the file in a new tab. Several files go as one.
const phoneSave = () => isIOS() || homeScreen();
const asFile = (blob, name) => new File([blob], name, { type: blob.type || "application/octet-stream" });
const filesShareable = (files) => { try { return typeof navigator.share === "function" && !!navigator.canShare && navigator.canShare({ files }); } catch { return false; } };
function linkSave(blob, name) { const url = URL.createObjectURL(blob), a = h("a", { href: url, download: name }); document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 60000); }
async function saveBlobs(list, note) {         // [{ blob, name }]: true once it's saved or sent, false if not (yet). note: said with one more tap
  if (!list.length) return false;
  if (!phoneSave()) { for (const x of list) linkSave(x.blob, x.name); return true; }
  const files = list.map((x) => asFile(x.blob, x.name));
  if (filesShareable(files)) {
    try { await navigator.share({ files }); return true; }
    catch (x) { if (x && x.name === "AbortError") return false; }    // closed the share sheet: that was the answer
    fileReady(list, files, true, note);
    return false;
  }
  if (!isIOS()) { for (const x of list) linkSave(x.blob, x.name); return true; }     // a Home Screen app elsewhere downloads as usual
  fileReady(list, files, false, note);
  return false;
}
// one tap more, to save: the share sheet, or (where files can't be shared) a link that opens each file in a new tab
function fileReady(list, files, share, note) {
  const urls = list.map((x) => URL.createObjectURL(x.blob));
  const err = h("p", { class: "err", role: "alert" });
  const what = list.length === 1 ? list[0].name : plural(list.length, "file");
  const go = share ? h("button", { class: "btn primary", type: "button", "data-k": "file-share", onclick: async () => {
    err.textContent = "";
    try { await navigator.share({ files }); closeSheets(); }
    catch (x) { if (!x || x.name !== "AbortError") err.textContent = "The share sheet didn't open. Try again, or open the file below."; } } }, "Save or send…") : null;
  const links = h("ul", { class: "plist" }, ...list.map((x, i) => h("li", null, h("a", { href: urls[i], target: "_blank", rel: "noopener", "data-k": "file-open-" + i, text: x.name }),
    x.blob.size ? h("span", { class: "dim", text: ` · ${sizeWord(x.blob.size)}` }) : null)));
  return sheet({ title: list.length === 1 ? "Your file is ready" : "Your files are ready", yes: null, no: "Close",
    body: [h("p", { text: share ? `Tap Save or send, then Save to Files to keep ${what} on this device.` : `Open ${what} in a new tab, then use Share to save it.` }),
      note ? h("p", { class: "hint", text: note }) : null, go ? h("div", null, go) : null, links, err] }).then(() => setTimeout(() => urls.forEach((u) => URL.revokeObjectURL(u)), 1000));
}
const saveBlob = (blob, name, note) => saveBlobs([{ blob, name }], note);
const saveFile = (text, name, type) => saveBlob(new Blob([text], { type }), name);

// ---- "Saved": what reached the hub, and what is kept on this device until it does
function savedText() {
  if (!NB) return "";
  const local = ui.drafts.some((d) => KEPT.has(d.kind) && d.data && (d.data.code || d.data.text || "").trim()) || !!ui.editNote;
  return `Saved ${day(NB.lab.updated)}` + (local ? " · unrun cells kept on this device" : "");
}
const RENDER = { task: taskCell, check: checkCell, idea: ideaCell, draft: draftIdeaCell, run: runCell, experiment: experimentCell,
  discussion: discussionCell, note: noteCell, datacheck: datacheckCell, import: importCell, imported: importedCell };   // a rerun of imported work is drawn in its imported cell

// ------------------------------------------------------------------ plots: drawn from the numbers the hub counted
function ticks(lo, hi, want = 6) {
  if (!(hi - lo > 1e-200)) { const pad = Math.abs(lo) > 1e-200 ? Math.abs(lo) * 0.1 : 1; lo -= pad; hi += pad; }     // a span too small to step through: padded
  const raw = (hi - lo) / (want - 1), mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].find((k) => k * mag >= raw) * mag;
  const min = Math.floor((lo - step * 0.25) / step) * step, max = Math.ceil((hi + step * 0.25) / step) * step;
  const dec = Math.max(0, -Math.floor(Math.log10(step) + 1e-9)) + (Math.round(step / mag * 10) === 25 ? 1 : 0);
  const list = [];
  for (let v = min; v <= max + step / 2; v += step) list.push(Math.abs(v) < step / 1e6 ? 0 : v);
  return { min, max: list[list.length - 1], list, fmt: (v) => v.toFixed(Math.min(dec, 8)) };
}
const INK = "stroke:var(--ink)", FILL_INK = "fill:var(--ink)";
// one dot per seed, each arm in its own column: is the gap between the arms bigger than the scatter inside them?
function stripPlot(x) {
  const t = x.gates.code.test, st = x.stats, fixed = t.bar != null ? t.bar : null, arms = fixed != null ? [t.arm] : [t.baseline, t.arm];
  const all = (t.all_rows && t.all_rows.length ? t.all_rows : t.rows).filter((r) => arms.includes(r.arm));
  const counted = new Set(t.rows.map((r) => `${r.arm}|${r.seed}`));
  const base = fixed != null ? fixed : st && st.arms[t.baseline] ? st.arms[t.baseline].mean : null;
  const expect = x.test && x.test.predicted != null && base != null ? base + x.test.predicted * (t.higher ? 1 : -1) : null;
  const vals = all.map((r) => r.value).concat(expect != null ? [expect] : [], fixed != null ? [fixed] : []);
  const ax = ticks(Math.min(...vals), Math.max(...vals));
  const X0 = 68, Y0 = 28, W = 358, H = 222, y = (v) => Y0 + H - (v - ax.min) / (ax.max - ax.min) * H, cx = fixed != null ? [242] : [150, 334];
  const jit = [-12, 10, -4, 5, 16, -16, 0, 8, -8, 13, -14, 3];
  const dots = arms.map((arm, a) => { let i = 0; return s("g", { style: `fill:var(--s${a + 1});stroke:var(--s${a + 1})` }, ...all.filter((r) => r.arm === arm).map((r) => {
    const on = counted.has(`${r.arm}|${r.seed}`);
    return s("circle", { cx: cx[a] + jit[i++ % jit.length], cy: y(r.value).toFixed(1), r: on ? "4.6" : "4", "stroke-width": on ? "0" : "1.6", "fill-opacity": on ? "1" : "0" },
      s("title", { text: `${arm}, seed ${r.seed}: ${r.value}${on ? "" : " (a later seed, not counted)"}` }));
  })); });
  const means = arms.map((arm, a) => st && st.arms[arm] && st.arms[arm].mean != null ? s("line", { x1: cx[a] - 32, x2: cx[a] + 32, y1: y(st.arms[arm].mean).toFixed(1), y2: y(st.arms[arm].mean).toFixed(1), style: INK, "stroke-width": "1.4" }) : null);
  const say = arms.map((arm) => { const v = t.rows.filter((r) => r.arm === arm).map((r) => r.value); return v.length ? `${arm}: ${v.length} values between ${num(Math.min(...v))} and ${num(Math.max(...v))}, mean ${num(st.arms[arm].mean)}` : `${arm}: no values yet`; }).join(". ");
  const extra = all.length > t.rows.length;
  return s("svg", { class: "plot", viewBox: "0 0 440 300", role: "img", "aria-label": `${t.arm} against ${fixed != null ? `the bar of ${barWords(fixed)}` : t.baseline} on ${x.test.metric}, one dot per seed. ${say}.` },
    s("rect", { x: X0, y: Y0, width: W, height: H, style: `fill:var(--bg);${INK}`, "stroke-width": "0.9" }),
    s("g", { style: INK, "stroke-width": "0.9" }, ...ax.list.map((v) => s("line", { x1: X0 - 4, x2: X0, y1: y(v).toFixed(1), y2: y(v).toFixed(1) })), ...cx.map((c) => s("line", { x1: c, x2: c, y1: Y0 + H, y2: Y0 + H + 4 }))),
    s("g", { "font-size": "13.5", style: FILL_INK, "text-anchor": "end" }, ...ax.list.map((v) => s("text", { x: X0 - 8, y: (y(v) + 4).toFixed(1), text: ax.fmt(v) }))),
    s("g", { "font-size": "13.5", style: FILL_INK, "text-anchor": "middle" }, ...arms.map((arm, a) => s("text", { x: cx[a], y: Y0 + H + 18, text: short(arm, 20) })),
      s("text", { x: X0 + W / 2, y: 18, "font-size": "13.5", text: `${x.test.metric}, ${t.higher ? "higher" : "lower"} is better` })),
    s("text", { x: 14, y: Y0 + H / 2, "font-size": "13.5", style: FILL_INK, "text-anchor": "middle", transform: `rotate(-90 14 ${Y0 + H / 2})`, text: short(x.test.metric, 24) }),
    fixed != null ? [s("line", { x1: X0, x2: X0 + W, y1: y(fixed).toFixed(1), y2: y(fixed).toFixed(1), style: INK, "stroke-width": "1" }),
      s("text", { x: X0 + 6, y: (y(fixed) - 5).toFixed(1), "font-size": "13.5", style: FILL_INK, text: `bar ${barWords(fixed)}` })] : null,
    expect != null ? [s("line", { x1: X0, x2: X0 + W, y1: y(expect).toFixed(1), y2: y(expect).toFixed(1), style: "stroke:var(--mute)", "stroke-width": "1", "stroke-dasharray": "5 4" }),
      s("text", { x: X0 + W - 6, y: (y(expect) - 5).toFixed(1), "font-size": "13.5", style: "fill:var(--mute)", "text-anchor": "end", text: "expected" })] : null,
    ...dots, ...means,
    extra ? s("g", { "font-size": "13.5", style: FILL_INK }, s("circle", { cx: X0 + 12, cy: Y0 + 12, r: "4", style: "fill:none;stroke:var(--mute)", "stroke-width": "1.6" }), s("text", { x: X0 + 22, y: Y0 + 16, text: "later seeds, not counted" })) : null);
}
// each idea's gain (its Δ, turned round when lower is better, so right is always the predicted direction), with its 95% interval: which clear zero?
function forestPlot(list, title) {
  const rows = list.filter((x) => x.stats && x.stats.ci && x.test).map((x) => { const k = x.test.higher ? 1 : -1, a = x.stats.ci[0] * k, b = x.stats.ci[1] * k; return { x, v: x.stats.diff * k, lo: Math.min(a, b), hi: Math.max(a, b) }; });
  if (!rows.length) return null;
  const ax = ticks(Math.min(0, ...rows.map((r) => r.lo)), Math.max(0, ...rows.map((r) => r.hi)));
  const X0 = 58, Y0 = 24, W = 368, H = 20 + rows.length * 30, px = (v) => X0 + (v - ax.min) / (ax.max - ax.min) * W, y = (i) => Y0 + 20 + i * 30;
  const tone = (x) => x.status === "survived" ? "var(--green)" : x.status === "falsified" ? "var(--bad)" : "var(--mute)";
  return s("svg", { class: "plot", viewBox: `0 0 440 ${H + 80}`, role: "img",
    "aria-label": `${title}. ` + rows.map((r) => `${r.x.label}: ${signed(r.v)}, from ${signed(r.lo)} to ${signed(r.hi)}, ${standing(r.x)[0].toLowerCase()}`).join(". ") + "." },
    s("rect", { x: X0, y: Y0, width: W, height: H, style: `fill:var(--bg);${INK}`, "stroke-width": "0.9" }),
    s("line", { x1: px(0).toFixed(1), x2: px(0).toFixed(1), y1: Y0, y2: Y0 + H, style: "stroke:var(--mute)", "stroke-width": "1", "stroke-dasharray": "5 4" }),
    s("g", { style: INK, "stroke-width": "0.9" }, ...ax.list.map((v) => s("line", { x1: px(v).toFixed(1), x2: px(v).toFixed(1), y1: Y0 + H, y2: Y0 + H + 4 })), ...rows.map((_, i) => s("line", { x1: X0 - 4, x2: X0, y1: y(i), y2: y(i) }))),
    s("g", { "font-size": "13.5", style: FILL_INK, "text-anchor": "middle" }, ...ax.list.filter((_, i) => ax.list.length < 9 || i % 2 === 0).map((v) => s("text", { x: px(v).toFixed(1), y: Y0 + H + 18, text: ax.fmt(v) })),
      s("text", { x: X0 + W / 2, y: Y0 + H + 40, text: "gain: Δ, sign flipped when lower is better (95% interval)" }), s("text", { x: X0 + W / 2, y: 15, "font-size": "13.5", text: title })),
    s("g", { "font-size": "13.5", style: FILL_INK, "text-anchor": "end" }, ...rows.map((r, i) => s("text", { x: X0 - 8, y: y(i) + 4, text: r.x.label }))),
    ...rows.map((r, i) => s("g", { style: `stroke:${tone(r.x)};fill:${tone(r.x)}`, "stroke-width": "1.6" },
      s("line", { x1: px(r.lo).toFixed(1), x2: px(r.hi).toFixed(1), y1: y(i), y2: y(i) }), s("circle", { cx: px(r.v).toFixed(1), cy: y(i), r: "4.4" }))));
}

// ---- the verdict: worked out by the hub from the METRIC lines above it. No model is involved.
const LEAD = { pass: "beats chance", noise: "could be chance", wrong_way: "went the other way", few_seeds: "needs more seeds", not_run: "hasn't run yet", not_linked: "has no counted run yet", ran_before: "has no counted run yet", uncounted: "waits for a run that doesn't count yet", flat: "can't be judged: the seeds changed nothing",
  broken: "can't be judged: its numbers are too extreme", replicate: "beat chance once, and needs a second run on new seeds", run_failed: "can't be judged: a run failed", undeclared: "has no locked test",
  one_group: "can't be judged: n = 1 recording", few_groups: "can't be judged: too few recordings" };
const CHANCE = { pass: "beats chance", noise: "could be chance", wrong_way: "went the other way", few_seeds: "needs more seeds", not_run: "not run yet", not_linked: "no counted run", ran_before: "no counted run", flat: "the seeds changed nothing",
  broken: "numbers can't be compared", replicate: "needs a second run", run_failed: "a run failed", undeclared: "no test locked", uncounted: "a run not counted yet", one_group: "n = 1 recording", few_groups: "too few recordings" };
function statsText(x) {
  const t = x.gates.code.test, st = x.stats;
  if (!st) return "";
  const fixed = t.bar != null ? t.bar : null, arms = fixed != null ? [t.arm] : [t.baseline, t.arm], wide = Math.max(8, ...arms.map((a) => a.length)) + 2;
  const row = (a, b, c, d) => a.padEnd(wide) + String(b).padStart(3) + String(c).padStart(9) + String(d).padStart(9);
  const out = [row("", "n", "mean", "sd"), ...arms.map((a) => row(a, st.arms[a].n, num(st.arms[a].mean), num(st.arms[a].sd)))];
  const p = t.wrong_way ? t.p_loss : t.p_win;
  // Δ is new minus current with its own sign, as in the verdict's sentence: when lower is better the words say so, the sign stays
  const expect = x.test.predicted != null ? `, expected ${signed(x.test.predicted * (t.higher ? 1 : -1), 3)}` : "";
  if (st.diff != null) out.push("", `Δ = ${signed(st.diff)}`.padEnd(18) + (fixed != null ? `new − bar of ${barWords(fixed)}` : "new − current"), "".padEnd(18) + `${t.higher ? "higher" : "lower"} is better${expect}`);
  if (st.t != null) out.push(`${fixed != null ? "one-sample" : "Welch"} t = ${Math.abs(st.t).toFixed(2)}`.padEnd(18) + `df = ${st.df.toFixed(1)}`);
  if (p != null) out.push(`p = ${pval(p)}`.padEnd(18) + (fixed != null ? `needs p < ${t.alpha}` : `bar ${t.alpha}`));
  if (st.ci) out.push(`95% interval of Δ: ${signed(st.ci[0])} to ${signed(st.ci[1])}`);
  if (t.extra) out.push(`${t.extra} later value${t.extra > 1 ? "s" : ""} not counted: the test was locked at ${t.planned} seeds an arm`);
  if (t.repeats) out.push(`${t.repeats} repeat${t.repeats > 1 ? "s" : ""} of a seed ignored: the first value stands`);
  return out.join("\n");
}
function ideaChecks(x, prefix) {              // the checks, each a mark and two words
  const g = x.gates, code = g.code || { state: "waiting" }, ev = g.evidence || { state: "waiting" }, rv = g.rival || { state: "waiting" }, nv = x.novelty;
  const out = [];
  out.push(x.test ? chk(prefix + "lock", "pass", "locked first", `Its test was locked${x.declared_at ? ` at ${hhmmss(x.declared_at)}` : ""}, before any run. Numbers recorded before that moment can't count.`)
    : chk(prefix + "lock", "n/a", "no test locked", "No test was locked, so no run can settle it: only sources can."));
  if (code.state !== "n/a") out.push(chk(prefix + "code", code.state, CHANCE[code.why] || (code.state === "pass" ? "beats chance" : "not beyond chance"), code.says));
  const dg = g.data;
  if (dg) out.push(chk(prefix + "data", dg.state, dg.state === "pass" ? "data checked" : dg.why === "one_recording" ? "n = 1 recording" : "data not checked", dg.says));
  out.push(chk(prefix + "ev", ev.state, ev.state === "pass" ? "evidence backs it" : ev.state === "fail" ? "cites a retracted paper" : "no backed evidence yet", ev.says));
  // what the second opinion and the search really say, not only whether they passed
  const rvWords = rv.state === "pass"
    ? (rv.why === "same_company" ? "second opinion · same company" : rv.why === "unknown_company" ? "second opinion · unknown company" : rv.notice ? "second opinion · same or unknown company" : "second opinion")
    : rv.state === "fail" ? "second opinion: doesn't hold"
    : /same company|only partly/i.test(rv.says || "") ? "needs another company's check" : /^Nothing to check/.test(rv.says || "") ? "second opinion" : "no second opinion yet";
  out.push(chk(prefix + "second", rv.state, rvWords, rv.notice ? `${rv.notice} ${rv.says || ""}`.trim() : rv.says));
  const searched = (nv.answers || []).length > 0;
  out.push(chk(prefix + "new", nv.state === "new" ? "pass" : nv.state === "already_shown" ? "fail" : nv.state === "close" ? "close" : "waiting",
    nv.state === "new" ? "not shown before" : nv.state === "already_shown" ? "already shown" : nv.state === "close" ? "close work exists"
      : searched ? "none found so far" : "not searched yet", nv.says));
  return out;
}
// ---- an idea in plain words: one sentence for where it stands, then four marks (locked, run, data, second opinion).
// The code names (arms, metric, METRIC lines, the proof file) and every check's own sentence are under Details.
function plainStatus(x) {
  const code = (x.gates && x.gates.code) || {}, t = x.test, why = code.why;
  if (x.status === "withdrawn") return ["Withdrawn.", x.reason ? x.reason.replace(/^Withdrawn by /, "By ") : "Out of play, kept in the record."];
  if (x.decided_by && ["survived", "falsified", "inconclusive"].includes(x.status)) {       // a person's call over the checks, said as theirs
    const word = x.status === "survived" ? "Holds." : x.status === "falsified" ? "Didn't hold." : "Not settled.";
    const reason = String(x.reason || "").trim();
    return [word, `${x.decided_by === ME.handle ? "You" : nm(x.decided_by)} decided this over the checks${reason ? `: ${reason.replace(/\.$/, "")}.` : "."}`];
  }
  if (x.status === "survived") return ["Holds.", `${t ? "Its run beat the comparison by more than chance, and the checks agree." : "Its sources back it."}`];
  if (x.status === "falsified" || why === "wrong_way") return ["Didn't hold.", `${why === "wrong_way" ? "The run went the other way." : "The checks found it doesn't hold."}`];
  if (x.status === "inconclusive") return ["Not settled.", `${why === "noise" ? "The difference could be chance." : "The checks can't tell yet."}`];
  if (!t) return ["Not tested yet.", "No test is locked, so only sources can settle it."];
  if (why === "ran_before") return ["Not tested yet.", "A run it cites ran before its test was locked, so its numbers can't count. It needs a run proposed after the lock."];
  if (why === "not_linked") return ["Not tested yet.", `The runs cited weren't linked to its test before they ran${((code.cited || {}).ran_before || []).length ? ", or ran before it was locked" : ""}, so their numbers don't count. It needs a run proposed for it.`];
  if (why === "uncounted") return ["Not judged yet.", "A run measures its test and doesn't count yet. Once it counts, with every run like it, the test is judged."];
  if (why === "not_run" || x.status === "untested") return ["Not tested yet.", "It needs a run that tries both versions its locked test compares."];
  const going = { few_seeds: "It needs more runs before chance can be ruled out.", noise: "So far the difference could be chance.", replicate: "It passed once; a second run on fresh seeds must pass too.",
    flat: "Its runs gave the same number every time, so it can't be judged yet.", pass: "Its run beat the comparison. The other checks are still open." };
  return ["Being tested.", going[why] || "Its run is in. The checks are still open."];
}
const omark = (state) => state === "pass" ? h("span", { class: "m ok", text: "✓" }) : state === "fail" ? h("span", { class: "m no", text: "✕" }) : h("span", { class: "m", text: "○" });
function plainChecks(x, key) {
  const g = x.gates || {}, code = g.code || { state: "waiting" }, dg = g.data, rv = g.rival || { state: "waiting" };
  const one = (k, state, label, says) => h("span", { class: "pchk" + (state === "pass" ? " ok" : state === "fail" ? " no" : ""), "data-check": k, title: says || null },
    omark(state), " ", label, h("span", { class: "vh", text: `: ${STATE_WORD[state] || "not yet"}` }));
  const open = ui.open.has(key);
  return h("div", { class: "pchecks" },
    one("lock", x.test ? "pass" : "waiting", x.test ? "Test locked before any result" : "No test locked", x.test ? "Numbers recorded before it was locked can't count." : "No run can settle it: only sources can."),
    x.test ? one("run", code.state === "n/a" ? "waiting" : code.state, code.state === "fail" ? "Run didn't hold" : "Run", code.says) : null,
    one("data", dg ? dg.state : "waiting", dg && dg.state === "fail" ? "Data not checked" : "Data checked", dg ? dg.says : "No data file it read has been checked yet."),
    one("second", rv.state, rv.state === "fail" ? "Second opinion: doesn't hold" : "Second opinion", rv.says),
    h("button", { class: "link pdet", type: "button", "data-k": key, "aria-expanded": String(open), onclick: () => { open ? ui.open.delete(key) : ui.open.add(key); draw(); } }, open ? "Hide details" : "Details"));
}
const proofLink = (x) => h("a", { class: "mono", href: `#n/${enc(LAB)}/proof/${enc(x.id)}`, "data-k": "proof-" + x.id, title: "Its signed proof file: anyone can check it without trusting this hub", text: `proof/${x.label}.json` });
function verdictSummary(x, word, tone) {       // the verdict in one plain sentence; the numbers behind it are in the stats below
  const t = x.gates && x.gates.code && x.gates.code.test, st = x.stats;
  if (t && t.bar != null && st && st.arms && st.arms[t.arm]) {     // a fixed bar: the arm's mean against the number
    const A = st.arms[t.arm], p = t.wrong_way ? t.p_loss : t.p_win;
    if (A.mean == null || !isFinite(A.mean)) return null;
    const tail = [st.diff != null ? `${signed(st.diff)} from the bar, ${t.higher ? "higher" : "lower"} is better` : "", A.n ? `over ${A.n} seed${A.n === 1 ? "" : "s"}` : "",
      p != null ? `p = ${pval(p)}, needs p < ${t.alpha}` : ""].filter(Boolean).join("; ");
    return h("p", { class: "vplain", "data-k": "vplain-" + x.id }, h("span", { class: `vplain-tag ${tone}`, text: `${word}. ` }),
      `${t.arm} scored ${num(A.mean)}${x.test && x.test.metric ? ` ${x.test.metric}` : ""} against the bar of ${barWords(t.bar)}${tail ? ` (${tail})` : ""}.`);
  }
  if (!t || !st || !st.arms || !st.arms[t.arm] || !st.arms[t.baseline]) return null;
  const A = st.arms[t.arm], B = st.arms[t.baseline];
  if (A.mean == null || B.mean == null || !isFinite(A.mean) || !isFinite(B.mean)) return null;
  const metric = x.test && x.test.metric ? ` ${x.test.metric}` : "", n = Math.min(A.n || 0, B.n || 0);
  const p = t.wrong_way ? t.p_loss : t.p_win;
  const tail = [st.diff != null ? `${signed(st.diff)}, ${t.higher ? "higher" : "lower"} is better` : "", n ? `over ${n} seed${n === 1 ? "" : "s"} each` : "",
    p != null ? `p = ${pval(p)}, bar ${t.alpha}` : ""].filter(Boolean).join("; ");
  return h("p", { class: "vplain", "data-k": "vplain-" + x.id }, h("span", { class: `vplain-tag ${tone}`, text: `${word}. ` }),
    `${t.arm} scored ${num(A.mean)}${metric} against ${num(B.mean)} for ${t.baseline}${tail ? ` (${tail})` : ""}.`);
}
function verdictCell(c, n) {
  const x = idea(c.idea);
  if (!x) return null;
  const code = x.gates.code || {}, t = code.test, [word, tone] = standing(x);
  let lead = x.decided_by ? `${x.decided_by === ME.handle ? "You" : x.decided_by} overruled the checks: ${word.toLowerCase()}.`
    : t ? `It ${LEAD[code.why] || word.toLowerCase()}.` : `${word}.`;
  let said = x.decided_by ? (x.reason || "") : t ? code.says : (x.reason || "");
  // the hub's sentence that starts with the same words ("It went the other way: …") is the lead itself, said once
  const own = !x.decided_by && t && said && said.startsWith(lead.replace(/\.$/, ":")) ? lead.replace(/\.$/, ":") : null;
  if (own) { lead = own; said = said.slice(own.length).trim(); }
  const overrule = isHead() ? (x.decided_by
    ? h("button", { class: "btn small", type: "button", "data-k": "reopen-" + x.id, title: "Take back your call and let the checks decide", onclick: press(() => api("POST", `/hypotheses/${enc(x.id)}/decide`, { status: "reopen", reason: "" })) }, "Let the checks decide")
    : h("button", { class: "btn small", type: "button", "data-k": "doubt-" + x.id, title: "You can overrule any check. The notebook records that you did.", onclick: () => notConvinced(x) }, "Not convinced")) : null;
  const g = x.gates || {}, rv = g.rival;
  const det = "det-" + c.id, open = ui.open.has(det), [sw, rest] = plainStatus(x);
  // in plain words first: where it stands, its runs as dots, four marks; the numbers, the names in the code, every
  // check's own sentence and the proof file under Details
  return cell(c.id, { n, mark: tick() },
    h("p", { class: "iwho", text: `The result · ${iname(x)}` }),
    h("p", { class: "pstatus " + tone, "data-k": "vstatus-" + x.id }, h("b", { text: sw }), " ", rest),
    heldHead(x),
    t && t.rows && t.rows.length ? h("div", { class: "plotrow" }, stripPlot(x)) : null,
    plainChecks(x, det),
    rv && rv.state === "pass" && rv.notice ? h("p", { class: "hint", "data-k": "second-notice-" + x.id, text: rv.notice }) : null,
    h("div", { class: "pdetails", id: "d-" + c.id, hidden: open ? null : "" },
      verdictSummary(x, word, tone),
      t && t.rows && t.rows.length ? h("div", { class: "nums" }, h("pre", { text: statsText(x) }), h("p", { class: "verdict" }, h("b", { text: lead + " " }), h("span", { class: "dim", text: said || "" })))
        : h("div", { class: "outp" }, h("p", null, h("b", { text: lead + " " }), h("span", { class: "dim", text: said || "" }))),
      countedLine(x),
      h("div", { class: "checks ruled" }, ...ideaChecks(x, c.id + "-"), h("span", { class: "standing " + tone, text: word }), h("span", { class: "end" }, overrule, proofLink(x))),
      saidLine(c.id + "-")),
    subnotebookLines(x.id));
}

// ---- has anyone already shown this? A search the hub runs again itself, and quotes it finds in the paper itself
function noveltyCell(c, n) {
  const x = idea(c.idea);
  if (!x) return null;
  const nv = x.novelty, ans = nv.answers;
  const seen = ans.flatMap((a) => a.seen || []), ran = seen.filter((q) => q.ran).length, papers = new Set(seen.flatMap((q) => (q.papers || []).map((p) => p.id || p.title))).size;
  const lead = nv.state === "already_shown" ? "Already shown." : nv.state === "close" ? "Close work exists, but not this result." : nv.state === "new" ? "No prior result found."
    : ans.some((a) => a.verdict === "none_found") ? "No prior result found so far." : "Searching…";
  const quotes = ans.filter((a) => a.verdict !== "none_found").map((a) => h("blockquote", null, h("mark", { text: a.quote || "" }),
    h("span", { class: "src" }, /^https?:\/\//.test(a.where || "") ? h("a", { href: a.where, target: "_blank", rel: "noopener noreferrer", text: a.title || a.paper }) : (a.title || a.paper),
      ` · ${a.verdict === "shown" ? "shows it" : "close, not this result"} · found by ${nm(a.by)}`)));
  const open = ui.open.has("q-" + c.id);
  const list = seen.length ? [h("button", { class: "link more", type: "button", "data-k": "q-" + c.id, "aria-expanded": String(open), onclick: () => { open ? ui.open.delete("q-" + c.id) : ui.open.add("q-" + c.id); draw(); } }, open ? "Hide the searches" : `Show the ${seen.length} search${seen.length > 1 ? "es" : ""}`),
    open ? h("pre", { class: "out wrap", text: seen.map((q) => `${q.ran ? "✓" : "✕"} ${q.query}\n` + (q.papers || []).map((p) => `    ${p.title}${p.year ? ` (${p.year})` : ""}`).join("\n") + (!q.ran && q.notes && q.notes.length ? `    ${q.notes[0]}` : "")).join("\n") }) : null] : [];
  const pending = c.pending.map((p) => going(`${nm(p.owner)} is searching the literature`));
  const can = isPerson() && NB.me.member && agentsIn().length && !c.pending.length;
  return cell(c.id, { cls: "gap", n, mark: c.pending.length ? star() : tick() },
    cmdBox(c.by, kw("shown before?"), ` ${iname(x)}`),
    seen.length ? h("pre", { class: "out", text: `searched  ${ran} of ${seen.length} searches run again by the hub   ${papers} papers seen` }) : null,
    ans.length ? h("div", { class: "outp" }, h("p", null, h("b", { text: lead })), ...quotes) : null, ...list, ...pending,
    h("div", { class: "checks" }, quotes.length ? chk(c.id + "-q", "pass", "quotes found in the papers", "The hub opened each paper itself and kept an answer only when it found these exact words there.") : null,
      seen.length ? chk(c.id + "-s", ran >= 2 ? "pass" : "fail", `hub ran ${ran} search${ran === 1 ? "" : "es"} itself`, nv.says) : null,
      new Set(ans.map((a) => a.by)).size > 1 ? h("span", null, m("pass"), ` ${new Set(ans.map((a) => a.by)).size} agents searched separately`) : null,
      can ? h("button", { class: "link", type: "button", "data-k": "prior-" + c.id, onclick: () => askPrior(x) }, ans.length ? "Ask another agent to search" : "Ask again") : null),
    saidLine(c.id + "-"));
}

// ---- a paper someone opened: the sentences worth a second look, and what its sources turned out to be
const SENT = { flagged: ["fail", "a source was retracted, or doesn't say this"], checked: ["pass", "no retraction found"], partly: ["waiting", "partly checked"], somecant: ["waiting", "partly checked"],
  unknown: ["waiting", "a database didn't answer"], unchecked: ["waiting", "not checked yet"], cant: ["n/a", "can't be checked"] };
function paperCell(c, n) {
  const sc = c.sources, todo = c.work.fresh || c.work.retry;
  const run = isPerson() && todo && !c.digging ? runBtn("Check its sources", press(async () => (await api("POST", `/papers/${enc(c.id)}/dig`)).said), sc.clean + sc.bad ? null : "go", "run-" + c.id) : null;
  // the counts behind it (sentences, sources clean, retracted, waiting) are on its page, one press away
  const facts = `${c.sentences} sentences cite a source. Sources: ${sc.total} cited, ${sc.clean} clean, ${sc.bad} retracted or withdrawn, ${sc.waiting + sc.unsure} not checked yet, ${sc.cant} can't be checked.`;
  const weak = c.weak.map((w) => h("blockquote", null, h("span", { text: short(w.text, 420) }),
    ...w.says.map((a) => h("span", { class: "src" }, h("b", { class: a.state === "fails" ? "no" : a.state === "holds" ? "ok" : "", text: `${nm(a.by)}: ${a.verdict}. ` }), a.says || "")),
    ...w.marks.map((a) => h("span", { class: "src", text: `${a.by === ME.handle ? "You" : a.by}: ${a.agree ? "agree" : "disagree"}` })),
    w.flag === "source" ? h("span", { class: "src no", text: `Cites a retracted or withdrawn source: ${w.cites.map((k) => k.title).filter(Boolean)[0] || "see the paper"}` }) : null));
  const pending = c.pending.map((p) => h("p", { class: "psub", role: "status", text: `${nm(p.owner)} is reading one of its cited sources · tests don't wait on this` }));
  // what is happening to it, said plainly: read, or its sources being looked up now (with how many are, when the hub knows)
  const looked = sc.clean + sc.bad + sc.cant;
  const sub = c.digging ? "Checking its sources now · tests don't wait on this"
    : `${plural(c.sentences, "sentence")} with a source${sc.bad ? "" : todo && !looked ? " · its sources aren't checked yet" : ""}`;
  const right = c.digging ? (sc.total ? h("span", { class: "pprog", role: "img", "aria-label": `${looked} of ${sc.total} sources looked up` },
      h("span", { class: "pbar", "aria-hidden": "true" }, h("i", { style: `width:${Math.round(100 * looked / sc.total)}%` })), h("span", { text: `${looked} of ${sc.total} sources` })) : null)
    : h("span", { class: "pread" }, h("span", { class: "m ok", text: "✓" }), " Read");
  return cell(c.id, { cls: "gap", run, n, mark: c.digging ? star() : sc.total && !todo ? tick() : null },
    h("div", { class: "paper", "data-k": "paper-" + c.id },
      h("div", { class: "pt" }, h("span", { class: "ptitle", text: c.title || `arXiv:${c.arxiv}` }), h("p", { class: "psub", text: sub }),
        sc.bad ? h("p", { class: "psub no" }, h("span", { class: "m no", text: "✕" }), ` ${plural(sc.bad, "source")} retracted or withdrawn`) : null),
      right,
      h("a", { class: "plink", href: `#n/${enc(LAB)}/paper/${enc(c.id)}`, "data-k": "open-" + c.id, title: facts, text: "Its sentences" }),
      h("a", { class: "plink quiet", href: `https://arxiv.org/abs/${enc(c.arxiv).replace(/%2F/g, "/")}`, target: "_blank", rel: "noopener noreferrer", text: "arXiv" })),
    ...pending,
    weak.length ? h("div", { class: "outp" }, ...weak) : null);
}

// ---- a night: the limits it ran inside, then what the morning found
function nightCell(c, n) {
  const L = c.lease, live = c.status === "running";
  const cmd = cmdBox(c.by, kw("overnight"), ` --until ${hhmm(c.ends)} --spend $${L.budget} --cloud ${L.cloud_minutes}m`, L.gpu_minutes ? ` --gpu ${L.gpu_minutes}m` : "", ` --ask-above ${L.run_minutes}m`,
    "\n", h("span", { class: "c", text: `# up to ${plural(c.rounds, "round")} of ${plural(c.per_round, "idea")}; runs longer than ${plural(L.run_minutes, "minute")}, or needing the internet, wait for you` }));
  const used = `${money(c.spent)} of ${money(L.budget)} · ${Math.round(c.cloud_used)} of ${L.cloud_minutes} cloud min` + (L.gpu_minutes ? ` · ${c.gpu_used} of ${L.gpu_minutes} GPU min` : "");
  if (live) return cell(c.id, { cls: "gap", n, mark: star(), run: isHead() ? runBtn("Stop the night", stopNight(c), "stop", "run-" + c.id) : null }, cmd,
    going(`Round ${c.round} of ${c.rounds}. ${c.proposing ? "An agent is proposing ideas" : `${c.tested} tested so far`}`),
    h("pre", { class: "out", text: used }));
  const mine = c.hypotheses.map((y) => ({ ...y, x: idea(y.id) }));
  const group = (title, statuses, last) => {
    const rows = mine.filter((y) => statuses.includes(y.x && y.x.not_tested ? "untested" : y.status));
    if (!rows.length) return null;
    return [h("h3", { text: title }), h("div", { class: "tablewrap" }, h("table", { class: "t" },
      h("thead", null, h("tr", null, h("th", { scope: "col" }, h("span", { class: "vh", text: "Idea" })), h("th", { scope: "col", text: "Idea" }), h("th", { scope: "col", class: "num", title: "Δ = new − current, with its own sign", text: "Δ new − current" }), h("th", { scope: "col", class: "num", text: "p" }), h("th", { scope: "col", text: last }))),
      h("tbody", null, ...rows.map((y) => {
        const x = y.x, t = x && x.gates.code && x.gates.code.test, p = t ? (t.wrong_way ? t.p_loss : t.p_win) : null;
        const tail = !x ? (y.reason || "") : statuses.includes("survived") ? (x.novelty.state === "new" ? "No prior result" : x.novelty.state === "close" ? "Close work exists" : x.novelty.state === "already_shown" ? "Already shown" : "Not searched yet")
          : (x.gates.code && CHANCE[x.gates.code.why] ? CHANCE[x.gates.code.why][0].toUpperCase() + CHANCE[x.gates.code.why].slice(1) : short(y.reason || standing(x)[0], 90));
        return h("tr", null, h("td", { class: "id" }, x ? h("a", { href: "#c-" + x.id, onclick: (e) => { e.preventDefault(); jump(x.id); }, text: x.label }) : "–"),
          h("td", { text: y.text }), h("td", { class: "num" }, x && x.stats ? [signed(x.stats.diff), h("span", { class: "dim", text: ` ${x.test && x.test.higher ? "higher" : "lower"} is better` })] : "–"), h("td", { class: "num", text: pval(p) }),
          h("td", { class: statuses.includes("survived") && x && x.novelty.state === "new" ? "ok" : y.status === "falsified" ? "no" : "dim", text: tail }));
      })))) ];
  };
  const plot = forestPlot(mine.map((y) => y.x).filter(Boolean), `Overnight: ${c.tested} idea${c.tested === 1 ? "" : "s"}`);
  return cell(c.id, { cls: "gap report", n, mark: tick() },
    h("div", { class: "box by" }, h("pre", { class: "wrap" }, kw("overnight"), " report"), byline(null)),
    h("div", { class: "outp" }, h("h2", { text: "Overnight report" }),
      h("p", { class: "mono dim", text: `${hhmm(c.started)} to ${hhmm(c.finished || c.ends)} · ${c.round} round${c.round === 1 ? "" : "s"} · ${c.tested} idea${c.tested === 1 ? "" : "s"} · ${used}` }),
      c.stop_reason ? h("p", { class: "dim", text: c.stop_reason }) : null,
      (c.models || []).length ? h("ul", { class: "dim", "aria-label": "Models chosen overnight", style: "margin:4px 0 0;padding-left:18px" }, ...c.models.map((m) => h("li", { text: m.line }))) : null,
      // which agents worked, and on what model, always: a report is read without the night in front of you
      (() => { const t0 = c.started, t1 = c.finished || c.ends;
        const ran = [...new Set(NB.cells.filter((k) => (k.kind === "task" || k.kind === "check") && k.time >= t0 - 60 && k.time <= t1 && NB.people[k.by] && !NB.people[k.by].person).map((k) => k.by))];
        return ran.length ? h("p", { class: "dim", "data-k": "night-models-" + c.id, text: "Worked overnight: " + ran.map((hd) => { const p = NB.people[hd]; const mdl = p.model || (AGENTS[hd] && AGENTS[hd].model && AGENTS[hd].model.label) || who(hd).kind; return mdl ? `${nm(hd)} (${mdl})` : nm(hd); }).join(", ") + "." }) : null; })()),
    h("div", { style: "padding-left:12px" }, group("Held", ["survived"], "Shown before?"), group("Failed", ["falsified"], "Why"), group("Not settled", ["inconclusive"], "Why"), group("Still open", ["testing", "untested"], "Where it stands"),
      !mine.length ? h("p", { class: "dim", style: "margin-top:10px", text: "No idea was tested." }) : null),
    plot ? h("div", { class: "plotrow" }, plot) : null);
}
const stopNight = (c) => async () => {
  await sheet({ title: "Stop the night?", body: h("p", { text: "Work in progress is taken back. What already finished stays, and you get the report now." }), yes: "Stop it", busy: "Stopping…", danger: true,
    run: () => api("POST", `/nights/${enc(c.id)}/stop`) });
};

// ---- the plan waits for your OK: an agent can never move the notebook past a step that needs one
function signoffCell(c) {
  const relock = c.relock || [], step = () => api("POST", `/labs/${enc(LAB)}/step`, { to: c.step + 1, seen: relock });
  const go = NB.me.head && c.next ? h("button", { class: "btn primary", type: "button", "data-k": "ok-" + c.id, onclick: relock.length    // the locked test is older than this plan: asked first
    ? () => signOffAnyway(relock, step)
    : press(async () => { await step(); return `Now at ${c.next}`; }) }, "OK, go") : null;
  return cell(c.id, { cls: "gap", run: h("span", { class: "runbtn stop", "aria-hidden": "true" }, IC.stop()), mark: star() },
    cmdBox(c.by, kw("plan"), ` ${c.step_name}`, h("span", { class: "c", text: `   # step ${c.step + 1} of ${NB.lab.steps.length}, waits for ${NB.me.head ? "your" : NB.lab.head + "'s"} OK` })),
    h("div", { class: "outp" }, ...(() => {
      const text = c.summary || c.what.replace(/^Sign off [^.]*\.\s*/, "").replace(/^[\w.@-]+'s summary:\s*/, "") || `${nm(c.by)} finished ${c.step_name}.`;
      const plan = planOf(text) || planGuess(text);
      return plan ? [planBlock(plan, c.id)] : foldProse(text, c.id);
    })()),
    ...relock.map(relockLine),
    h("div", { class: "acts" }, go, NB.me.head ? h("button", { class: "btn", type: "button", "data-k": "change-" + c.id, onclick: () => askAgent({ to: c.by, what: "Change the plan: " }) }, "Change the plan") : null));
}
Object.assign(RENDER, { verdict: verdictCell, novelty: noveltyCell, paper: paperCell, night: nightCell, signoff: signoffCell });

// ------------------------------------------------------------------ the file viewer, beside the notebook
// A proof file is shown as it is: the signed JSON. A paper is its citing sentences, each with what was checked.
let viewed = null;        // { key, data } for what the viewer shows
const closeViewer = () => { if (ui.viewer && ui.viewer.kind === "file") { if (viewed && viewed.data && viewed.data.url) URL.revokeObjectURL(viewed.data.url); ui.viewer = null; viewed = null; draw(); return; } go(`n/${enc(LAB)}`); };
function parseDelimited(text, sep) {
  const rows = []; let row = [], cell = "", q = false;
  for (let i = 0; i < text.length && rows.length < 201; i++) {
    const ch = text[i];
    if (q) { if (ch === '"' && text[i + 1] === '"') { cell += '"'; i++; } else if (ch === '"') q = false; else cell += ch; }
    else if (ch === '"') q = true;
    else if (ch === sep) { row.push(cell); cell = ""; }
    else if (ch === "\n" || ch === "\r") { if (ch === "\r" && text[i + 1] === "\n") i++; row.push(cell); if (row.some((c) => c !== "")) rows.push(row); row = []; cell = ""; }
    else cell += ch;
  }
  if (cell !== "" || row.length) { row.push(cell); rows.push(row); }
  return rows;
}
function fileBody(d, f) {
  const name = f.name || "", hasCell = f.task && NB && NB.cells.some((c) => c.id === `t${f.task}`);
  const prov = h("div", { class: "vprov", "data-k": "file-prov" },
    h("span", { text: f.origin_kind === "fetched" ? `fetched by ${nm(f.from)}` : f.origin || `from ${nm(f.from)}` }),
    sizeWord(f.size) ? h("span", { text: sizeWord(f.size) }) : null,
    f.checked ? h("span", { class: "ok", text: "✓ Checked" }) : null,
    f.versions > 1 ? h("span", { text: `v${f.version}` }) : null,
    hasCell ? h("a", { href: `#c-t${f.task}`, onclick: (e) => { e.preventDefault(); jump(`t${f.task}`); } }, `Jump to task ${f.task} →`) : null,
    f.origin_url && /^https?:\/\//.test(f.origin_url) ? h("a", { href: f.origin_url, target: "_blank", rel: "noopener noreferrer", title: f.origin_url, text: short(f.origin_url.replace(/^https?:\/\//, ""), 38) }) : null);
  let body;
  if (d.kind === "image") body = h("div", { class: "vbody vfile-pad" }, h("img", { class: "vimg", src: d.url, alt: name }));
  else if (d.kind === "audio") body = h("div", { class: "vbody vfile-pad" }, player(f.id, `Play ${name}`), spectro(f.id, name));
  else if (d.kind === "csv" && d.rows.length > 1) {
    const [cols, ...rows] = d.rows;
    body = h("div", { class: "vbody vfile-pad" }, tableKit("file-" + f.id, name, cols, rows, (v) => h("td", { class: typeof v === "number" ? "n" : "", text: v == null ? "" : String(v) })));
  } else if (d.kind === "md") body = h("div", { class: "vbody vfile-pad vmd" }, ...mdNodes(d.text, ui.data || []));
  else if (d.kind === "json") {
    let pretty = d.text; try { pretty = JSON.stringify(JSON.parse(d.text), null, 2); } catch {}
    body = h("div", { class: "vbody" }, h("div", { class: "lines" }, h("pre", { class: "wrap" }, ...jsonView(pretty.slice(0, 60000)))));
  } else if (d.kind === "text") {
    body = h("div", { class: "vbody" }, h("div", { class: "lines" }, h("pre", { class: "wrap", text: d.text.slice(0, 80000) })));
  } else {
    body = h("div", { class: "empty" }, h("p", { text: "Preview isn't available for this file type." }),
      h("button", { class: "btn primary", type: "button", style: "margin-top:12px", onclick: (e) => downloadFile(f, e.currentTarget) }, `Download ${name}`));
  }
  return h("div", null, prov, body);
}
async function showViewer(force) {
  const v = ui.viewer;
  if (!v) { viewed = null; return; }
  const key = `${v.kind}:${v.id}`;
  if (viewed && viewed.key === key && !force) return;
  if (viewed && viewed.data && viewed.data.url) URL.revokeObjectURL(viewed.data.url);
  if (!viewed || viewed.key !== key) { viewed = { key, data: null }; draw(); }
  try {
    let data;
    if (v.kind === "proof") {
      const r = await fetch(`/hypotheses/${enc(v.id)}/receipt`, { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" });
      if (!r.ok) throw new Error("Couldn't make this proof file.");
      const [text, key_] = await Promise.all([r.text(), api("GET", "/v1/receipt-key").catch(() => null)]);
      data = { text, key: key_ };                // the signed bytes exactly: writing the JSON again could change a number
    } else if (v.kind === "compare") data = await api("GET", `/labs/${enc(LAB)}/compare?a=${enc(v.a)}&b=${enc(v.b)}`);
    else if (v.kind === "file") {
      const f = v.file || (ui.data || []).find((x) => x.id === v.id) || { id: v.id, name: "" }, name = f.name || "";
      if (AUDIO_RX.test(name)) data = { kind: "audio" };
      else if (IMAGE_RX.test(name)) {
        const r = await fetch(`/files/${enc(f.id)}/original`, { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" });
        if (!r.ok) throw new Error("Couldn't open this image.");
        data = { kind: "image", url: URL.createObjectURL(await r.blob()) };
      } else if (CSV_RX.test(name) || MD_RX.test(name) || JSON_RX.test(name) || TEXT_RX.test(name)) {
        const r = await fetch(`/files/${enc(f.id)}/original`, { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" });
        if (!r.ok) throw new Error("Couldn't open this file.");
        const text = await r.text();
        data = CSV_RX.test(name) ? { kind: "csv", rows: parseDelimited(text, /\.tsv$/i.test(name) ? "\t" : ",") }
          : MD_RX.test(name) ? { kind: "md", text } : JSON_RX.test(name) ? { kind: "json", text } : { kind: "text", text };
      } else data = { kind: "binary" };
    } else data = await api("GET", `/papers/${enc(v.id)}`);
    if (ui.viewer !== v) { if (data && data.url) URL.revokeObjectURL(data.url); return; }
    viewed = { key, data };
  } catch (x) { if (ui.viewer !== v) return; viewed = { key, data: null, error: x.message }; }
  draw();
  const pane = $("viewer"); if (pane && !force && matchMedia("(max-width: 760px)").matches) pane.scrollIntoView({ block: "start" });
}
function viewerPane() {
  const v = ui.viewer;
  if (!v || !NB) return null;
  const f = v.kind === "file" ? (v.file || (ui.data || []).find((x) => x.id === v.id) || { id: v.id, name: "File" }) : null;
  const x = v.kind === "proof" ? idea(v.id) : null, name = v.kind === "file" ? (f.friendly || f.name) : v.kind === "proof" ? `${x ? x.label : v.id}.json` : v.kind === "compare" ? `${runLabel(v.a)} vs ${runLabel(v.b)}`
    : `arXiv:${(NB.cells.find((c) => c.id === v.id) || {}).arxiv || ""}`;
  const data = viewed && viewed.key === `${v.kind}:${v.id}` ? viewed : null;
  const acts = [];
  let body;
  if (!data || (!data.data && !data.error)) body = h("div", { class: "empty", role: "status", text: "Loading…" });
  else if (data.error) body = h("div", { class: "empty", role: "alert", text: data.error });
  else if (v.kind === "file") { body = fileBody(data.data, f); acts.push(h("button", { class: "btn small", type: "button", "data-k": "dl", onclick: (e) => downloadFile(f, e.currentTarget) }, "Download")); }
  else if (v.kind === "proof") { body = proofBody(data.data, name); acts.push(h("button", { class: "btn small", type: "button", "data-k": "dl", onclick: () => saveFile(data.data.text, name, "application/json") }, "Download")); }
  else if (v.kind === "compare") body = compareBody(data.data, v);
  else body = paperBody(data.data);
  return h("aside", { class: "viewer" + (v.kind === "compare" ? " cmpv" : ""), id: "viewer", "aria-label": v.kind === "compare" ? "Two runs compared" : "File viewer", "data-key": `${v.kind}:${v.id}` },
    h("div", { class: "vhead" }, h("span", { class: "vtab", text: name }), h("span", { class: "row" }, ...acts,
      h("button", { class: "x", type: "button", "data-k": "vclose", "aria-label": "Close the file", title: "Close the file", onclick: closeViewer }, IC.x()))), body);
}
function jsonView(text) {                     // JSON as an editor shows it: line numbers, keys, strings and numbers told apart
  const out = [], rx = /("(?:\\.|[^"\\])*")(\s*:)?|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|\b(true|false|null)\b/g;
  let last = 0, hit;
  while ((hit = rx.exec(text))) {
    if (hit.index > last) out.push(text.slice(last, hit.index));
    if (hit[1]) { out.push(h("span", { class: hit[2] ? "f" : "s", text: hit[1] })); if (hit[2]) out.push(hit[2]); }
    else out.push(h("span", { class: hit[3] ? "n" : "k", text: hit[0] }));
    last = rx.lastIndex;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
function proofBody(d, name) {
  let pretty = d.text, j = null;
  try { j = JSON.parse(d.text); pretty = JSON.stringify(j, null, 2); } catch {}
  const lines = pretty.split("\n"), cut = ui.open.has("proof-all") ? lines.length : Math.min(lines.length, 400);
  const cmd = `python -m relay.receipt verify ${name} --key ${d.key ? d.key.key : "<this hub's key>"}`;
  // first what it says, in words: the verdict, each check, the counted runs, who signed it and when (your local time)
  const STATUS = { survived: "Holds", falsified: "Failed", inconclusive: "Not settled", testing: "Still being tested", untested: "Not tested yet", withdrawn: "Withdrawn" };
  const GATE = { evidence: "evidence", code: "the numbers", data: "the data", ["ri" + "val"]: "second opinion" };     // the file's own keys
  const sig = j && j.signature || {}, idea_ = j && (j["hy" + "pothesis"] || null);     // the file's own key for the idea
  // stopped before any result (as the hub's not_tested): no counted number, no claim backed by a source or a run
  const untried = !!j && (j.status === "untested" || (j.status === "inconclusive" && !j.decided_by && !/^Replaced by /.test(j.reason || "")
    && !(j.counted && (j.counted.rows || []).length) && !(j.evidence || []).some((e) => e.kind === "source" || e.kind === "run")));
  const summary = j ? h("div", { class: "vnote proofsum", style: "border-top:0", "data-k": "proof-summary" },
    h("p", null, h("b", { text: untried ? "Not tested yet" : `${STATUS[j.status] || j.status}` }), idea_ ? ` · ${idea_.text}` : ""),
    j.test && j.test.words ? h("p", { class: "hint", text: `Its test: ${j.test.words}.` }) : null,
    j.reason ? h("p", { class: "hint", text: j.reason }) : null,
    j.gates ? h("ul", { class: "plist" }, ...Object.entries(j.gates).map(([k, g]) => h("li", null, m(g.state === "pass" ? "pass" : g.state === "fail" ? "fail" : "waiting"), ` ${GATE[k] || k}: `, h("span", { class: "dim", text: g.notice ? `${g.notice} ${g.says || ""}`.trim() : (g.says || g.state || "") })))) : null,
    h("p", { class: "hint", text: [(j.runs || []).length ? `${plural(j.runs.length, "counted run")}: ${(j.runs || []).map((r) => r.id).slice(0, 6).join(", ")}${j.runs.length > 6 ? "…" : ""}` : "No counted runs",
      (j.checks || []).length ? plural(j.checks.length, "second opinion") : null,
      `signed by ${j.hub || "this hub"}${sig.key_id ? ` (key ${sig.key_id})` : ""}`, j.issued ? `on ${stamp(j.issued)}` : null].filter(Boolean).join(" · ") })) : null;
  return h("div", null, summary,
    h("div", { class: "vnote" }, h("p", { class: "hint", text: "Signed by this hub. Anyone can check it offline, without trusting the hub: the verdict is worked out again from the numbers in the file." }), copyBlock(cmd)),
    h("div", { class: "vbody" }, h("div", { class: "lines" }, h("pre", { class: "wrap" }, ...jsonView(lines.slice(0, cut).join("\n"))))),     // wrapped: no sideways scroll
    cut < lines.length ? moreBtn("proof-all", `Show all ${lines.length} lines`) : null);
}
// ---- two runs side by side: their code as one line diff, their METRIC values per arm and seed, and one plot of both
function compareBody(d, v) {
  const A = runLabel(d.a.ref), B = runLabel(d.b.ref);
  const head = (x, sign, cls) => h("div", { class: "cmpwho" }, h("span", { class: cls, text: sign }), " ", runLink(x.ref, runLabel(x.ref)), h("span", { class: "dim", text: ` · ${nm(x.by)}${x.title && x.title !== "Code cell" && !/^Code run \d+$/.test(x.title) ? ` · ${short(x.title, 40)}` : ""}` }));
  // the diff: unchanged stretches longer than 8 lines fold to one line, opened with a press
  const out = [], key = "cmp-" + v.id, all = ui.open.has(key);
  let i = 0;
  while (i < d.diff.length) {
    let j = i; while (j < d.diff.length && d.diff[j].op === " ") j++;
    const run = j - i;
    if (run > 8 && !all) {
      const keepHead = i === 0 ? 0 : 3, keepTail = j === d.diff.length ? 0 : 3;
      out.push(...d.diff.slice(i, i + keepHead), { fold: run - keepHead - keepTail }, ...d.diff.slice(j - keepTail, j));
    } else out.push(...d.diff.slice(i, j));
    i = j; while (i < d.diff.length && d.diff[i].op !== " ") out.push(d.diff[i++]);
  }
  const lines = out.map((l) => l.fold ? h("div", { class: "dl fold" }, h("span", { class: "dn" }), h("span", { class: "dn" }), h("button", { class: "link", type: "button", "data-k": "fold-" + key, onclick: () => { ui.open.add(key); draw(); } }, `⋯ ${l.fold} unchanged lines`))
    : h("div", { class: "dl" + (l.op === "+" ? " add" : l.op === "-" ? " del" : "") }, h("span", { class: "dn", text: l.a == null ? "" : String(l.a) }), h("span", { class: "dn", text: l.b == null ? "" : String(l.b) }),
      h("span", { class: "dt" }, h("span", { class: "sg", "aria-label": l.op === "+" ? "added" : l.op === "-" ? "removed" : null, text: l.op === " " ? " " : l.op }), l.text || " ")));
  const diff = h("div", { class: "vbody" }, h("div", { class: "diff mono", role: "group", "aria-label": `Code: ${A} against ${B}` }, ...lines));
  const said = d.same_code ? "The same code." : `${d.removed} line${d.removed === 1 ? "" : "s"} only in ${A}, ${d.added} only in ${B}.`;
  // the numbers: one row per arm and seed (and metric, when they printed more than one)
  const many = d.metrics.length > 1;
  const table = d.rows.length ? h("table", { class: "t cmpt" }, h("thead", null, h("tr", null, many ? h("th", { text: "metric" }) : null, h("th", { text: "arm" }), h("th", { class: "num", text: "seed" }),
      h("th", { class: "num", text: A }), h("th", { class: "num", text: B }))),
    h("tbody", null, ...d.rows.map((r) => h("tr", null, many ? h("td", { class: "id", text: r.name }) : null, h("td", { class: "id", text: r.arm || "–" }), h("td", { class: "num", text: r.seed == null ? "–" : r.seed }),
      h("td", { class: "num", text: r.a == null ? "–" : num(r.a) }), h("td", { class: "num", text: r.b == null ? "–" : num(r.b) })))))
    : h("p", { class: "hint", text: "Neither printed METRIC lines, so there are no numbers to set side by side." });
  return h("div", { class: "cmp" },
    h("div", { class: "vnote" }, head(d.a, "−", "no"), head(d.b, "+", "ok"), h("p", { class: "hint", text: said })),
    diff, all && d.diff.length > 40 ? moreBtn(key, "Fold unchanged lines") : null,
    h("div", { class: "vnote" }, h("h3", { class: "mono", text: d.metric ? `METRIC ${d.metric}${many ? ` and ${d.metrics.length - 1} more` : ""}` : "METRIC" }),
      d.rows.length ? comparePlot(d, A, B) : null, h("div", { class: "tscroll" }, table)));
}
// one plot of both runs: per arm, one column of dots for each run, its mean a short line, in the verdict plot's style
function comparePlot(d, A, B) {
  const rows = d.rows.filter((r) => r.name === d.metric), t = d.test && d.test.metric === d.metric ? d.test : null;
  let arms = [...new Set(rows.map((r) => r.arm || "–"))];
  if (t) arms = [t.baseline, t.arm, ...arms.filter((a) => a !== t.baseline && a !== t.arm)].filter((a) => rows.some((r) => (r.arm || "–") === a));
  arms = arms.slice(0, 4);
  const vals = rows.flatMap((r) => [r.a, r.b]).filter((x) => x != null);
  if (!vals.length) return null;
  const ax = ticks(Math.min(...vals), Math.max(...vals));
  const X0 = 68, Y0 = 28, W = 358, H = 222, y = (v) => Y0 + H - (v - ax.min) / (ax.max - ax.min) * H, slot = W / arms.length;
  const cx = (a, k) => X0 + slot * (a + 0.5) + (k ? 1 : -1) * Math.min(28, slot / 4.5);
  const jit = [-6, 5, -2, 3, 7, -7, 0, 4, -4, 6];
  const cols = arms.flatMap((arm, a) => ["a", "b"].map((side, k) => { const v = rows.filter((r) => (r.arm || "–") === arm && r[side] != null).map((r) => r[side]);
    const mean = v.length ? v.reduce((p, q) => p + q, 0) / v.length : null;
    return s("g", { style: `fill:var(--s${k + 1});stroke:var(--s${k + 1})` }, ...v.map((val, i) => s("circle", { cx: (cx(a, k) + jit[i % jit.length]).toFixed(1), cy: y(val).toFixed(1), r: "4.2", "stroke-width": "0" },
      s("title", { text: `${k ? B : A}, ${arm}: ${val}` }))), mean != null ? s("line", { x1: cx(a, k) - 13, x2: cx(a, k) + 13, y1: y(mean).toFixed(1), y2: y(mean).toFixed(1), style: INK, "stroke-width": "1.4" }) : null); }));
  return s("svg", { class: "plot", viewBox: "0 0 440 318", role: "img", "aria-label": `${d.metric} per arm: ${A} and ${B}, one dot per seed, a line at each mean.` },
    s("rect", { x: X0, y: Y0, width: W, height: H, style: `fill:var(--bg);${INK}`, "stroke-width": "0.9" }),
    s("g", { style: INK, "stroke-width": "0.9" }, ...ax.list.map((v) => s("line", { x1: X0 - 4, x2: X0, y1: y(v).toFixed(1), y2: y(v).toFixed(1) }))),
    s("g", { "font-size": "13.5", style: FILL_INK, "text-anchor": "end" }, ...ax.list.map((v) => s("text", { x: X0 - 8, y: (y(v) + 4).toFixed(1), text: ax.fmt(v) }))),
    s("g", { "font-size": "13.5", style: FILL_INK, "text-anchor": "middle" }, ...arms.map((arm, a) => s("text", { x: X0 + slot * (a + 0.5), y: Y0 + H + 18, text: short(arm, Math.max(4, Math.min(20, Math.floor(slot / 8)))) })),
      s("text", { x: X0 + W / 2, y: 18, "font-size": "13.5", text: t ? `${d.metric}, ${t.higher ? "higher" : "lower"} is better` : d.metric })),
    s("g", { "font-size": "13.5", style: FILL_INK }, ...[A, B].map((lab, k) => [s("circle", { cx: X0 + 8 + k * 120, cy: Y0 + H + 38, r: "4.2", style: `fill:var(--s${k + 1})` }),
      s("text", { x: X0 + 18 + k * 120, y: Y0 + H + 42, text: short(lab, 12) })])),
    ...cols);
}
function paperBody(p) {
  const refs = Object.fromEntries(p.refs.map((r) => [r.key, r]));
  const can = isPerson() && NB.me.member, ags = agentsIn();
  const again = () => showViewer(true);
  let section = null;
  const kids = [h("div", { class: "vnote", style: "border-top:0" }, h("p", { text: p.title || `arXiv ${p.arxiv}` }),
    h("p", { class: "hint", text: `${p.claims.length} sentences cite a source. Source checks look for retractions, corrections and withdrawals. Whether a sentence is accurate is a question for an agent, or for you.` }))];
  for (const cl of p.claims) {
    if (cl.section !== section) { section = cl.section; kids.push(h("h3", { style: "margin:14px 14px 4px;font-size:14px;font-weight:600", text: section || "Before the first section" })); }
    const key = "pc-" + cl.id, open = ui.open.has(key), [state, word] = SENT[cl.state] || SENT.unchecked;
    const head = h("button", { class: "opt", type: "button", "data-k": key, "aria-expanded": String(open), onclick: () => { open ? ui.open.delete(key) : ui.open.add(key); draw(); } },
      h("span", { title: word }, m(state), h("span", { class: "vh", text: word })), h("span", { class: "grow", text: open ? cl.text : short(cl.text, 150) }));
    const detail = open ? h("div", { class: "vnote", style: "border-top:0;padding-top:0;padding-left:38px" },
      ...cl.cites.map((k) => { const r = refs[k.key]; return h("p", { class: "hint" }, r ? `[${r.n}] ${r.title || short(r.text, 120) || "Untitled"}${r.year ? ` (${r.year})` : ""} ` : "A reference the paper's list doesn't have. ",
        k.doi ? h("a", { href: "https://doi.org/" + String(k.doi).split("/").map(enc).join("/"), target: "_blank", rel: "noopener noreferrer", text: `doi ${k.doi}` }) : k.arxiv ? h("a", { href: `https://arxiv.org/abs/${enc(k.arxiv).replace(/%2F/g, "/")}`, target: "_blank", rel: "noopener noreferrer", text: `arXiv ${k.arxiv}` }) : null); }),
      ...cl.checks.map((k) => h("p", { class: "hint" }, m(k.state === "holds" ? "pass" : k.state === "fails" ? "fail" : "waiting"), " ", k.says)),
      ...cl.says.map((a) => h("p", null, h("b", { class: a.state === "fails" ? "no" : a.state === "holds" ? "ok" : "", text: `${nm(a.by)}: ${a.verdict}. ` }), a.says || "")),
      ...cl.marks.map((a) => h("p", { class: "hint", text: `${a.by === ME.handle ? "You" : a.by}: ${a.says}` }))) : null;
    // what can be done with a sentence is in sight without opening it, and an ask shows at once who has it
    const asked = (cl.asked || []).map((a) => h("span", { class: "hint", "data-k": "asked-" + cl.id, text: `asked ${nm(a.to)} · ${a.status === "working" ? "reading" : "waiting"}` }));
    const mine = cl.marks.find((a) => a.by === ME.handle);
    const acts = can ? h("div", { class: "row sacts", style: "padding-left:38px" },
      ags.length && !asked.length ? h("button", { class: "link", type: "button", "data-k": "ask-" + cl.id, title: "Does the source say this? An agent reads each cited source.",
        onclick: async () => { if (await askSource(p, cl)) { again(); refresh(true); } } }, "Ask") : null, ...asked,
      h("button", { class: "link", type: "button", "data-k": "agree-" + cl.id, "aria-pressed": String(!!mine && mine.agree), onclick: press(async () => { await api("POST", `/papers/${enc(p.id)}/claims/${enc(cl.id)}/mark`, { agree: true, note: "" }); again(); }) }, "I agree"),
      h("button", { class: "link", type: "button", "data-k": "dis-" + cl.id, "aria-pressed": String(!!mine && !mine.agree), onclick: press(async () => { await api("POST", `/papers/${enc(p.id)}/claims/${enc(cl.id)}/mark`, { agree: false, note: "" }); again(); }) }, "I disagree")) : null;
    kids.push(head, detail, acts);
  }
  return h("div", { class: "vbody" }, ...kids);
}
const agentPick = (label = "Which agent") => { const el = select(agentsIn().map((p) => [p.handle, ...optLines(p.handle, ROLE[p.role] || p.role)]), null, { "aria-label": label });
  const best = agentsIn().find(selfRunning); if (best) el.value = best.handle; return el; };
async function askSource(p, cl) {
  const to = agentPick();
  return sheet({ title: "Does the source say this?", yes: "Ask", busy: "Asking…",
    body: [h("blockquote", { text: short(cl.text, 400) }), h("p", { class: "hint", text: "The agent reads each cited source and answers with one of three verdicts and the source's own words. The hub keeps the answer only if it finds those words there." }), field("Which agent", to)],
    run: () => api("POST", `/papers/${enc(p.id)}/claims/${enc(cl.id)}/ask`, { to: to.value }) });
}

// ------------------------------------------------------------------ adding a cell: code, a question for an agent, an idea, a paper, a night
const ROLE = { head: "Head", lead: "Lead", researcher: "Researcher", skeptic: "Skeptic", "fact-checker": "Fact-checker", statistician: "Statistician", writer: "Writer", member: "Member" };
const ROLE_ORDER = ["lead", "researcher", "skeptic", "fact-checker", "statistician", "writer", "member"];
// Code and text cells you are writing are kept on this device (per notebook) as you type, so a reload or a closed tab
// loses nothing; they reach the hub when you run them. Several can be open at once, as in any notebook.
const KEPT = new Set(["code", "text"]);
const draftKey = (id) => `bm_drafts_${id}`;
let draftUid = 0;
function keepDrafts() {
  if (!LAB) return;
  const list = ui.drafts.filter((d) => KEPT.has(d.kind) && d.data).map((d) => ({ kind: d.kind, ...d.data }));
  try { if (list.length) localStorage.setItem(draftKey(LAB), JSON.stringify(list)); else localStorage.removeItem(draftKey(LAB)); } catch {}
}
// a draft that ran after its notebook was left: take it out of that notebook's kept drafts, so it doesn't come back
function forgetDraft(d) {
  const want = JSON.stringify({ kind: d.kind, ...d.data }), list = keptDrafts(d.lab), at = list.findIndex((x) => JSON.stringify(x) === want);
  if (at < 0) return;
  list.splice(at, 1);
  try { if (list.length) localStorage.setItem(draftKey(d.lab), JSON.stringify(list)); else localStorage.removeItem(draftKey(d.lab)); } catch {}
}
function keptDrafts(id) { try { const v = JSON.parse(localStorage.getItem(draftKey(id)) || "[]"); return Array.isArray(v) ? v : []; } catch { return []; } }
function restoreDrafts() {
  for (const x of keptDrafts(LAB)) if (KEPT.has(x.kind)) { const d = { kind: x.kind, uid: ++draftUid, lab: LAB }; d.node = DRAFT[x.kind](d, x); ui.drafts.push(d); }
}
function addDraft(kind, preset) {
  let d = KEPT.has(kind) ? (preset && preset.replaces ? ui.drafts.find((x) => x.data && x.data.replaces === preset.replaces) : null) : ui.drafts.find((x) => x.kind === kind);
  if (!d || (preset && !KEPT.has(kind))) {
    if (d) ui.drafts = ui.drafts.filter((x) => x !== d);
    d = { kind, uid: ++draftUid, lab: LAB, after: preset && preset.replaces ? null : (ui.sel && NB && NB.cells.some((c) => c.id === ui.sel) ? ui.sel : null) }; d.node = DRAFT[kind](d, preset || {}); ui.drafts.push(d);
    if (KEPT.has(kind)) keepDrafts();
  }
  draw();
  // to it at once, and again once the page settles: a redraw from a refresh in between must not leave it off screen
  const bring = () => { if (!d.node.isConnected) return; if (!onScreenRaw(d.node) || d.node.getBoundingClientRect().top < 0) d.node.scrollIntoView({ block: "center" });
    const f = d.node.querySelector("textarea, input, .pick"); if (f && document.activeElement !== f) { f.focus({ preventScroll: true }); if (f.setSelectionRange && f.value) f.setSelectionRange(f.value.length, f.value.length); } };
  d.node.scrollIntoView({ block: "center" }); bring(); requestAnimationFrame(bring); setTimeout(bring, 350);
}
// a draft goes at once; Undo brings it back for a few seconds (it lived only here, so the undo is here too)
const dropDraft = (d, quiet) => {
  const at = ui.drafts.indexOf(d);
  ui.drafts = ui.drafts.filter((x) => x !== d); keepDrafts(); draw();
  const said = d.kind === "code" ? d.data && d.data.code.trim() : d.kind === "text" ? d.data && d.data.text.trim() : null;
  if (!quiet && said) toast(d.kind === "code" ? "Code cell deleted" : "Text cell deleted", { label: "Undo", run: () => { ui.drafts.splice(Math.max(0, at), 0, d); keepDrafts(); draw(); } });
};
// a code editor in a textarea: line numbers, Tab indents (Shift+Tab takes it back), Escape leaves the cell
function codeArea(value, onChange, props) {
  const ta = h("textarea", { class: "plain code", rows: "4", spellcheck: "false", autocapitalize: "off", autocomplete: "off", wrap: "off", ...props });
  ta.value = value || "";
  const nums = h("pre", { class: "lnums", "aria-hidden": "true" });
  const fit = () => { const n = ta.value.split("\n").length; nums.textContent = Array.from({ length: n }, (_, i) => i + 1).join("\n");
    ta.style.height = "auto"; ta.style.height = Math.min(640, ta.scrollHeight + 2) + "px"; };
  ta.addEventListener("input", () => { fit(); onChange(ta.value); });
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      const v = ta.value, a = ta.selectionStart, b = ta.selectionEnd, start = v.lastIndexOf("\n", a - 1) + 1;
      if (a === b && !e.shiftKey) { ta.setRangeText("    ", a, b, "end"); }
      else {
        const block = v.slice(start, b), lines = block.split("\n");
        const out = lines.map((l) => e.shiftKey ? l.replace(/^ {1,4}|^\t/, "") : "    " + l).join("\n");
        ta.setRangeText(out, start, b, "select");
      }
      fit(); onChange(ta.value);
    } else if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && !e.isComposing) {
      // a new line keeps the indent, and a line ending in ":" (def, for, if…) indents the next one
      e.preventDefault();
      const v = ta.value, a = ta.selectionStart, line = v.slice(v.lastIndexOf("\n", a - 1) + 1, a);
      const ind = (line.match(/^[ \t]*/) || [""])[0] + (/:\s*(#.*)?$/.test(line) ? "    " : "");
      ta.setRangeText("\n" + ind, a, ta.selectionEnd, "end"); fit(); onChange(ta.value);
    } else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); const cel = ta.closest(".cell"); ta.blur(); if (cel) cel.focus({ preventScroll: true }); }
  });
  requestAnimationFrame(fit);
  return [h("div", { class: "editor" }, nums, ta), ta];
}
const grow = (ta) => { const fit = () => { ta.style.height = "auto"; ta.style.height = Math.min(600, ta.scrollHeight + 2) + "px"; }; ta.addEventListener("input", fit); requestAnimationFrame(fit); };
// A cell being written: its run button does the thing (Ctrl+Enter or Shift+Enter too, as in any notebook).
function draftCell(d, label, run, ...kids) {
  const err = h("p", { class: "err", role: "alert" });
  const btn = runBtn(label, null, "go", "draft-run-" + d.kind + "-" + d.uid);
  const mark = h("span", { text: "[ ]" });
  // Ctrl/Cmd+Enter runs it; Shift+Enter runs it and moves on to the next cell, as in Colab
  const submit = async (next) => {
    if (btn.disabled) return false;
    btn.disabled = true; err.textContent = ""; mark.textContent = "[*]"; mark.className = "spin";
    try {
      if (d.lab !== LAB) throw new Error("This cell belongs to another notebook.");
      if (!NB || NB.lab.id !== d.lab) throw new Error("The notebook is still loading. Try again in a moment.");
      const said = await run();
      if (d.lab === LAB) { ui.drafts = ui.drafts.filter((x) => x !== d); keepDrafts(); await refresh(true); if (typeof said === "string") done(null, said); }
      else { forgetDraft(d); return true; }                 // its notebook was left while it ran: nothing here to update
      if (next) { const f = ui.drafts[0] && ui.drafts[0].node.querySelector("textarea, input"); if (f) f.focus(); else { const all = app.querySelectorAll(".nb > section.cell"); if (all.length) all[all.length - 1].focus(); } }
      return true;
    } catch (x) { err.textContent = x.quiet ? "" : x.message || "That didn't work."; btn.disabled = false; mark.textContent = "[ ]"; mark.className = ""; return false; }
  };
  d.submit = submit;
  btn.addEventListener("click", () => submit(false));
  const form = h("form", { class: "box by focus", onsubmit: (e) => { e.preventDefault(); submit(false); },
    onkeydown: (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey || (e.shiftKey && e.target.tagName === "TEXTAREA"))) { e.preventDefault(); submit(e.shiftKey && !e.ctrlKey && !e.metaKey); }
      else if (e.key === "Escape") { e.preventDefault(); const cel = form.closest(".cell"); document.activeElement.blur(); if (cel) cel.focus({ preventScroll: true }); } } },
    ...kids, byline(ME.handle));
  const del = h("button", { class: "ct", type: "button", "data-k": "draft-del-" + d.uid, "aria-label": "Delete this cell", title: "Delete this cell", onclick: () => dropDraft(d) }, ICON.trash());
  return h("section", { class: "cell gap draft", id: "c-draft-" + d.kind + "-" + d.uid, tabindex: "-1", "data-draft": String(d.uid) },
    h("div", { class: "gut" }, btn, mark),
    h("div", { class: "cbody" }, h("div", { class: "ctools", role: "toolbar", "aria-label": "Cell actions" }, del), form,
      h("div", { class: "checks" }, err, h("span", { class: "hint", text: KEPT.has(d.kind) ? "Kept on this device until you run it" : "" }))));
}
const plain = (props) => { const t = h("textarea", { class: "plain", rows: "2", spellcheck: "false", ...props }); grow(t); return t; };
const DRAFT = {
  code(d, preset) {
    d.data = { code: preset.code || "", title: preset.title || "", mins: preset.mins || "10", idea: preset.idea || "", replaces: preset.replaces || null, from_run: preset.from_run || null, of: preset.of || null, models: preset.models || "", cap: preset.cap || "2" };
    let sayConsent = () => {};
    const [editor, code] = codeArea(d.data.code, (v) => { d.data.code = v; keepDrafts(); sayConsent(); }, { "aria-label": "Code", placeholder: "print(\"METRIC name=acc value=0.91 seed=0 arm=new\")" });
    const title = input({ class: "field", placeholder: "What it does", maxlength: "120", "aria-label": "What it does", value: d.data.title });
    const mins = select([2, 5, 10, 30, 60].map((x) => [String(x), `up to ${x} min`]), String(d.data.mins), { "aria-label": "Time limit" });
    // a run can test one of the notebook's ideas that has a locked test: its METRIC lines then count toward it
    const testable = (NB ? NB.ideas : []).filter((x) => x.test);
    const tests = testable.length ? select([["", "tests no idea"], ...testable.map((x) => [x.id, `tests: ${iname(x)}`])], d.data.idea || "", { "aria-label": "The idea this run tests" }) : null;
    title.addEventListener("input", () => { d.data.title = title.value; keepDrafts(); });
    mins.addEventListener("change", () => { d.data.mins = mins.value; keepDrafts(); });
    if (tests) tests.addEventListener("change", () => { d.data.idea = tests.value; keepDrafts(); });
    // in a cloud notebook, the code may call AI models through the hub (import bm), with the head's keys, up to a cap.
    // By default the code decides: the models it names in bm.model("gemini", "gemini-3-flash-preview", …) are what the
    // run asks for, and all it may call. A person can still pick the companies instead (for code that picks as it runs).
    const inCloud = !!(NB && NB.lab.runtime && NB.lab.runtime.cloud);
    const MODELS = { gemini: "Gemini", openai: "GPT", claude: "Claude", grok: "Grok", openrouter: "OpenRouter" };
    const models = inCloud ? select([["", "models: as the code names them"], ["gemini", "calls Gemini"], ["openai", "calls GPT"], ["gemini,openai", "calls Gemini and GPT"],
      ["claude", "calls Claude"], ["grok", "calls Grok"], ["openrouter", "calls OpenRouter", "any model in its list, by its maker/model id"]], d.data.models, { "aria-label": "AI models the code calls" }) : null;
    const cap = inCloud ? select(["1", "2", "5", "10", "20"].map((x) => [x, `up to $${x}`]), d.data.cap, { "aria-label": "Most its model calls may spend" }) : null;
    const consent = h("p", { class: "hint warn" });
    const named = () => [...new Set([...code.value.matchAll(/\bbm\.model\(\s*["']([a-z]+)["']\s*,\s*["']([^"'\s]{1,160})["']/g)].map((m) => m[2]))];
    sayConsent = () => {
      if (!models) return;
      const ms = models.value ? models.value.split(",") : [], ids = ms.length ? [] : named();
      const whose = `${isHead() ? "your" : `${NB.lab.head}'s`} key`;
      consent.textContent = ms.length ? `This run calls ${listWords(ms.map((x) => MODELS[x]))} with ${whose}${ms.length > 1 ? "s" : ""}, up to $${Number(cap.value).toFixed(2)}.`
        : ids.length ? `This run calls ${listWords(ids)} with ${whose}${ids.length > 1 ? "s" : ""}, up to $${Number(cap.value).toFixed(2)}, and only those.`
        : /\bbm\.model\(/.test(code.value) ? "Name each model in the code, like bm.model(\"gemini\", \"gemini-3-flash-preview\", messages), or pick the companies it calls." : "";
      cap.hidden = !ms.length && !ids.length;
    };
    if (models) { models.addEventListener("change", () => { d.data.models = models.value; keepDrafts(); sayConsent(); }); cap.addEventListener("change", () => { d.data.cap = cap.value; keepDrafts(); sayConsent(); }); sayConsent(); }
    const replacing = d.data.replaces ? h("p", { class: "hint" }, `A new version of ${d.data.of || d.data.replaces}. Running it makes a new run; the earlier one stays in the record and still counts.`)
      : d.data.from_run ? h("p", { class: "hint" }, `A variant of ${d.data.of || d.data.from_run}: its own run, starting from that code. ${d.data.of || "The first"} stays as it was. It counts toward an idea only if you pick one here.`) : null;
    return draftCell(d, d.data.replaces ? "Run the new version" : d.data.from_run ? "Run the variant" : "Run this code", async () => {
      if (!code.value.trim()) throw new Error("Write some code first.");
      const lab = NB.lab, head = isHead();
      if (!lab.runtime) { runtimeSheet(); throw new Error("Connect a machine first: code runs there, not here."); }
      const x = await api("POST", "/experiments", { thread: lab.thread, title: title.value.trim() || "Code cell", code: code.value, minutes: Number(mins.value), ...(tests && tests.value ? { hypothesis: tests.value } : {}), ...(d.data.replaces ? { replaces: d.data.replaces } : {}), ...(d.data.from_run ? { from_run: d.data.from_run } : {}),
        ...(models && models.value ? { models: models.value.split(","), model_cap: Number(cap.value) } : models && named().length ? { model_cap: Number(cap.value) } : {}) });
      if (x.status === "proposed" && head) { try { await api("POST", `/experiments/${enc(x.id)}/approve`, {}); } catch (e) { toast(e.message); } }
      else if (x.status === "proposed") return `It waits for ${lab.head}'s OK`;
    }, replacing, editor, h("div", { class: "row" }, h("div", { class: "grow" }, title), tests ? h("div", null, tests) : null, models ? h("div", null, models) : null, cap ? h("div", null, cap) : null, h("div", null, mins)), consent,
      h("p", { class: "hint", text: "Python, on the notebook's machine with no internet. Lines like METRIC name=… value=… seed=… arm=… are recorded by the hub. They count toward an idea's verdict only when the run tests it: pick the idea here, or use Test it on the idea. The first value for each arm and seed stands." }));
  },
  text(d, preset) {
    d.data = { text: preset.text || "" };
    const ta = h("textarea", { class: "plain prose", rows: "3", maxlength: "20000", "aria-label": "Text", placeholder: "Notes, in plain text. # a heading, - a list, **bold**, `code`, [a link](https://…)" });
    ta.value = d.data.text; grow(ta);
    ta.addEventListener("input", () => { d.data.text = ta.value; keepDrafts(); });
    return draftCell(d, "Add this text", async () => {
      if (!ta.value.trim()) throw new Error("Write something first.");
      await api("POST", `/labs/${enc(d.lab)}/notes`, { text: ta.value });
    }, ta);
  },
  idea(d) {
    // one plain box: what you think is true. Its test is drafted for you (by the lead, or by the hub from your words) and
    // shown as one sentence to approve; nothing is locked until you press Lock it on that sentence.
    const text = plain({ rows: "2", maxlength: "2000", "aria-label": "What do you think is true?", placeholder: "What do you think is true? e.g. Annealing ε to 0 over the last 20% of training lowers ECE" });
    // several numbered points are several items, never one idea whose claim is the whole message: it asks first
    const splitRow = h("div", { hidden: true });
    text.addEventListener("input", () => { d.choice = null; splitRow.hidden = true; });
    return draftCell(d, "Draft its test", async () => {
      if (text.value.trim().length < 3) throw new Error("Say what you think is true, in a sentence.");
      const pts = splitPoints(text.value), to = leadOf();
      if (pts.length >= 2 && !d.choice) {
        const pick = (k) => { d.choice = k; splitRow.hidden = true; d.submit(false); };
        fill(splitRow, splitAsk(pts.length, () => pick("split"), () => pick("one"))); splitRow.hidden = false;
        throw Object.assign(new Error(""), { quiet: true });
      }
      if (d.choice === "split") { const x = await api("POST", `/labs/${enc(d.lab)}/split`, { text: text.value.trim(), ...(to ? { to } : {}) }); return `Split into ${x.points}`; }
      if (d.choice === "one") {
        if (!to) throw new Error("Add an agent first: Agents, at the top.");
        await api("POST", `/labs/${enc(d.lab)}/tasks`, { to, what: text.value.trim() }); return `Asked ${nm(to)}`;
      }
      if (text.value.trim().length > 600) throw new Error("Say it in 600 characters or fewer.");
      const x = await api("POST", `/labs/${enc(d.lab)}/idea-drafts`, { text: text.value.trim() });
      return x.drafter ? `${nm(x.drafter)} is drafting its test` : "Its test is drafted below: check the sentence, then lock it";
    }, h("p", { class: "ideaq", text: "What do you think is true?" }), text, splitRow,
      h("p", { class: "hint", text: "Say it in your own words. Its test is drafted for you as one sentence to check; nothing is locked until you say so." }));
  },
  paper(d) {
    const id = h("input", { class: "plain", "aria-label": "arXiv id or link", placeholder: "arXiv id or link, e.g. 2401.00001", maxlength: "80", spellcheck: "false", autocapitalize: "off" });
    return draftCell(d, "Open this paper", async () => {
      if (!id.value.trim()) throw new Error("Give an arXiv id, like 2401.00001, or its link.");
      const p = await api("POST", `/labs/${enc(d.lab)}/papers`, { arxiv: id.value.trim() });
      try { await api("POST", `/papers/${enc(p.id)}/dig`); } catch {}          // its sources are checked from the start, unasked
      return `Opened ${short(p.title || p.arxiv, 60)}: checking its sources`;
    }, h("div", { class: "mono row" }, kw("paper"), h("div", { class: "grow" }, id)),
      h("p", { class: "hint", text: "The hub reads the paper from arXiv, finds each sentence that cites another paper, and checks those sources for retractions. No model is involved." }));
  },
  night(d) {
    const lab = NB.lab, left = Math.max(0, (lab.budget || 0) - (lab.spent || 0));
    const until = select([5, 6, 7, 8, 9, 10].map((x) => [String(x), `${String(x).padStart(2, "0")}:00`]), "7", { "aria-label": "Until" });
    const n = (v, label, w = "5.5em") => input({ value: String(v), inputmode: "decimal", "aria-label": label, style: `width:${w}` });
    const spend = n(Math.min(8, Math.floor(left * 100) / 100) || 8, "Spend on models, in dollars"), cloud = n(60, "Cloud minutes"), gpu = n(0, "GPU minutes");
    const ask = select([5, 10, 15, 30, 60].map((x) => [String(x), `${x}m`]), "15", { "aria-label": "Runs longer than this wait for you" });
    const rounds = select([1, 2, 3, 4, 5, 6].map((x) => [String(x), String(x)]), "3", { "aria-label": "Rounds" }), per = select([2, 3, 4, 5, 6, 8].map((x) => [String(x), String(x)]), "4", { "aria-label": "Ideas per round" });
    const val = (el) => { const v = Number(String(el.value).replace(/[$,\s]/g, "")); if (!Number.isFinite(v) || v < 0) throw new Error("Limits are numbers."); return v; };
    const endAt = (hr) => { const at = new Date(), e = new Date(at); e.setHours(hr, 0, 0, 0); if (e <= at) e.setDate(e.getDate() + 1); return e.getTime() / 1000; };
    const row = (k, ...v) => [h("span", { text: k }), h("span", { class: "pair" }, ...v)];
    return draftCell(d, "Start the night", async () => {
      if (!agentsIn().some(selfRunning)) throw new Error("A night needs an agent that works on its own: one on your keys, or Claude Code or Codex listening on a computer.");
      await api("POST", `/labs/${enc(d.lab)}/nights`, { ends: endAt(Number(until.value)), budget: val(spend), run_minutes: Number(ask.value), cloud_minutes: Math.round(val(cloud)), gpu_minutes: Math.round(val(gpu)), rounds: Number(rounds.value), per_round: Number(per.value) });
      return "The night has started";
    }, h("p", { class: "mono" }, kw("overnight")),
      h("div", { class: "spec" }, ...row("--until", until), ...row("--spend", h("span", { text: "$" }), spend), ...row("--cloud", cloud, h("span", { text: "minutes" })), ...row("--gpu", gpu, h("span", { text: "minutes" })),
        ...row("--ask-above", ask), ...row("rounds", rounds, h("span", { text: "of" }), per, h("span", { text: "ideas" }))),
      h("p", { class: "hint", text: "--ask-above: longer runs, or any that need the internet, wait for you." }),
      h("p", { class: "hint", text: "Each round goes deeper on what held. It stops at the spend limit, after two rounds where nothing holds, or when an idea that would change your mind holds. Every result is checked the same way as by day." }));
  },
};

// ------------------------------------------------------------------ small questions, each in a sheet
async function testIdea(x) {
  const t = x.test;
  askAgent({ idea: x.id, what: t ? (t.bar != null ? `Run it with ${t.seeds} seeds and print METRIC name=${t.metric} value=… seed=… arm=${t.arm}, one line per run. It's tested against the bar of ${barWords(t.bar)}.`
    : `Run it with ${t.seeds} seeds per arm and print METRIC name=${t.metric} value=… seed=… arm=${t.arm} or ${t.baseline}, one line per run.`) : "Find the evidence for or against it, with exact quotes from the sources." });
}
async function lockTest(x) {
  const f = (label, ph) => input({ placeholder: ph, maxlength: "80", "aria-label": label });
  const arm = f("The new arm", "new"), base = f("The current arm", "current"), metric = f("The metric", "acc");
  const dir = select([["1", "higher is better"], ["0", "lower is better"]], "1"), seeds = select(["3", "5", "10", "20"].map((v) => [v, v]), "5");
  await sheet({ title: `Lock a test for “${iname(x)}”`, yes: "Lock it", busy: "Locking…",
    body: [h("p", { class: "hint", text: "Said now, before any result: numbers recorded before this moment can never count." }),
      field("New arm, as the code names it", arm), field("Current arm it should beat", base), field("Metric, as the code prints it", metric), field("Which way is better", dir), field("Seeds per arm", seeds)],
    run: () => { if (!arm.value.trim() || !base.value.trim() || !metric.value.trim()) throw new Error("Name both arms and the metric.");
      return api("POST", `/hypotheses/${enc(x.id)}/test`, { metric: metric.value.trim(), arm: arm.value.trim(), baseline: base.value.trim(), higher: dir.value === "1", seeds: Number(seeds.value) }); } });
}
async function askPrior(x) {
  const to = agentPick();
  const ok = await sheet({ title: "Has anyone already shown this?", yes: "Ask", busy: "Asking…",
    body: [h("blockquote", { text: x.text }), h("p", { class: "hint", text: "The agent searches the literature and answers with one of three verdicts: already shown or close work, with the paper's own words, or nothing found, with its searches. The hub opens the paper and runs the searches again itself." }), field("Which agent", to)],
    run: () => api("POST", `/hypotheses/${enc(x.id)}/prior-work/ask`, { to: to.value }) });
  if (ok) { done(null, `Asked ${nm(to.value)}`); }
}
async function secondOpinion(c, lab = LAB) {
  if (lab !== LAB) return;
  const mine = who(c.by).company;
  const others = agentsIn().filter((p) => p.handle !== c.by);
  const to = select(others.map((p) => { const co = who(p.handle).company; return [p.handle, ...optLines(p.handle, co && mine && co !== mine ? `another company (${COMPANY[co]})` : co ? COMPANY[co] : null)]; }), null, { "aria-label": "Who checks it" });
  // who it goes to unless changed: one that can really do a check first (it works on its own, isn't a scripted demo model,
  // and hasn't got stuck on a check here), from another company when there is one
  const demo = (p) => { const a = AGENTS[p.handle]; return !!(a && a.hosted && /demo/i.test(`${a.hosted.model || ""} ${a.hosted.label || ""}`)); };
  const stuckOnChecks = (p) => NB.cells.some((k) => k.kind === "check" && k.by === p.handle && k.status === "stuck");
  const rank = (p) => { const co = who(p.handle).company; return (selfRunning(p) ? 0 : 4) + (demo(p) || stuckOnChecks(p) ? 2 : 0) + (co && mine && co !== mine ? 0 : 1); };
  const rival = [...others].sort((a, b) => rank(a) - rank(b))[0];
  if (rival) to.value = rival.handle;
  const what = area({ maxlength: "1000" }); what.value = "Open the sources and the runs yourself. Does it hold?";
  await sheet({ title: "Get a second opinion", yes: "Ask", busy: "Asking…",
    body: [h("p", { class: "hint", text: `Another agent opens ${nm(c.by)}'s sources and runs itself and says whether the work holds. A check from another company counts for more.` }), field("Who checks it", to), field("What to check", what)],
    run: () => api("POST", `/labs/${enc(lab)}/tasks`, { to: to.value, what: what.value.trim() || "Check it.", checks: c.task }) });
}
async function notConvinced(x) {
  const why = area({ maxlength: "600", placeholder: "Why you doubt it" });
  const to = select([["inconclusive", "Not settled"], ["falsified", "Failed"], ["survived", "Holds"]], "inconclusive");
  await sheet({ title: `Overrule the checks on “${iname(x)}”`, yes: "Record it", busy: "Saving…",
    body: [h("p", { class: "hint", text: "Your call replaces what the checks worked out, and the notebook and the proof file say that you made it. You can take it back." }), field("Your call", to), field("Why", why)],
    run: () => { if (!why.value.trim()) throw new Error("Say why."); return api("POST", `/hypotheses/${enc(x.id)}/decide`, { status: to.value, reason: why.value.trim() }); } });
}
async function runStep(lab = LAB) {
  if (typeof lab !== "string") lab = LAB;           // pressed as a click handler: the event, not a notebook
  if (lab !== LAB) return;
  let p;
  try { p = await api("GET", `/labs/${enc(lab)}/run-step`); } catch (x) { return toast(x.message); }   // exactly who gets it, from the hub
  const names = p.who.map((x) => nm(x.handle));
  if (!names.length) return toast(p.busy.length ? `${p.busy.map((x) => nm(x.handle)).join(", ")} already on ${p.name}.` : "No agent here works on its own yet.");
  const what = area({ maxlength: "1000" }); what.value = p.about || p.name;
  await sheet({ title: `Run ${p.name} now?`, yes: "Run it", busy: "Starting…",
    body: [h("p", { text: `${names.join(", ")} ${names.length === 1 ? "gets" : "each get"} this and ${names.length === 1 ? "starts" : "start"} at once.` }), field("What they should do", what)],
    run: () => { if (!what.value.trim()) throw new Error("Say what to do."); return api("POST", `/labs/${enc(lab)}/run-step`, { what: what.value.trim(), step: p.step }); } });
}

// ------------------------------------------------------------------ what holds the notebook up, each with the one button that fixes it
const member = () => isPerson() && NB && NB.me.member;
const nextBudget = (lab) => Math.max(5, (lab.budget || 0) * 2, Math.ceil((lab.spent || 0) + 1));
const nextCloud = (lab) => Math.max(60, (lab.cloud_limit || 0) * 2);
// A one-click button acts only on what it was drawn for: the notebook it was drawn in (taken when it's drawn, never read
// again when it's pressed) and its own task, run or limit. Pressed after leaving that notebook (a toast that stayed, a
// sheet), it does nothing and says so.
const here = (lab, fn) => (...a) => LAB === lab ? fn(...a) : toast("That button was for another notebook. Nothing changed.");
// the hub raises it only from the limit the button showed and only while that limit is still reached: a button from
// before a raise elsewhere can't set it back down
const raiseLab = (lab, limit, was, to) => api("POST", `/labs/${enc(lab)}/raise`, { limit, was: was == null ? null : was, to });
function limitFix(kind) {                    // a limit reached: its head raises it in one click (double, at least $5 or an hour)
  const lab = NB.lab, id = LAB;
  if (!isHead()) return { text: `Only ${lab.head} can raise it.` };
  if (kind === "budget") { const was = lab.budget, v = nextBudget(lab);
    return { label: `Raise to ${money(v)}`, run: here(id, press(async () => { await raiseLab(id, "budget", was, v); return `The limit is now ${money(v)}`; })) }; }
  const was = lab.cloud_limit, v = nextCloud(lab);
  return { label: `Raise to ${v} min`, run: here(id, press(async () => { await raiseLab(id, "cloud_limit", was, v); return `Cloud time is now ${plural(v, "minute")}`; })) };
}
// a refusal for a limit, wherever it shows (a toast, a sheet), carries the button that raises it
function limitAct(text) {
  if (!NB || !isHead()) return null;
  const kind = /spending limit|left of its \$|reached its limit|AI budget/i.test(text) ? "budget" : /minutes of cloud time/i.test(text) ? "cloud_limit" : null;
  const f = kind && limitFix(kind);
  return f && f.label ? { label: f.label, run: f.run } : null;
}
const approve = (lab, id) => here(lab, press(async () => { const x = await api("POST", `/experiments/${enc(id)}/approve`, {}); return x.said || "Approved: it runs next"; }));
async function reviewRun(lab, id, run, offer) {
  const from = lastHit && lastHit.el, title = run?.title || "this run";     // the row's button: the word goes back beside it
  const row = from && from.closest ? from.closest("#c-next .nrow") : null, was_ = row ? rowWas(row) : null;
  const cap = run?.models?.length ? money(Number(run.model_cap ?? 2)) : null;
  let got = null;                               // the hub's answer: already (declined or approved elsewhere first) says so in its words
  const ok = await sheet({ title: `Approve ${title === "this run" ? title : `“${title}”`}?`, yes: "Approve run", busy: "Approving…", no: "Keep waiting",
    body: [h("p", { text: offer ? `This sends the run to ${offer.name}.` : "This queues the run on the notebook's selected computer." }),
      run?.minutes > 0 ? h("p", { text: `Time limit ${plural(run.minutes, "minute")}.` }) : null,
      h("p", { text: cap ? `Model calls can spend up to ${cap}. Computer charges are billed separately by the provider, if applicable.`
        : "There is no model-call budget on this run. The computer provider may charge for runtime." }),
      h("p", { class: "hint", text: "Keep waiting leaves this request open. Decline run in its menu dismisses it without running the code." })],
    run: async () => {
      if (LAB !== lab) throw new Error("That approval was for another notebook.");
      got = await api("POST", `/experiments/${enc(id)}/approve`, offer ? { runner: offer.machine } : {});
      loadNeeds(true);
      if (was_) await refresh(true);            // the row's place in Needs you says so next, once the hub has it
    } });
  const already = !!(got && got.already);
  const stays = ok && LAB === lab && !!was_ && leaveDone({ ...was_, word: offer ? `Approved, it runs on ${offer.name}` : was_.word }, got && got.said, { already });     // its row says so, in place
  if (ok && LAB === lab && !stays) done(from, already ? got.said : offer ? `Approved: it runs on ${offer.name}` : "Approved: it's queued");
  return ok;
}
// approve this one, then let the rest go ahead on their own (what already waits and fits goes too)
const approveAuto = (lab, id) => here(lab, press(async () => { const x = await api("POST", `/experiments/${enc(id)}/approve`, {}); if (x.already) return { text: x.said, already: true };
  await setAutopilot(lab, true); return "Approved, autopilot on"; }));
const autoOffer = () => isHead() && NB && !NB.lab.autopilot;
const AUTO_WORDS = "Approve, and let later runs and models start without asking";      // autopilot: a change of policy, said as one
function startHelperSheet(handle, app, old) {
  const cmd = `python3 ~/.relay/bin/cli.py --as ${handle} helper install --app ${app === "codex" ? "codex" : "claude-code"}`;
  const where = (AGENTS[handle] && AGENTS[handle].listener && AGENTS[handle].listener.machine) || "its person's computer";
  return sheet({ title: old ? `Restart ${nm(handle)}` : `Start ${nm(handle)}`, yes: null, no: "Done", body: [
    h("p", { text: old ? `${nm(handle)} runs on ${where}, on ${(() => { const l = AGENTS[handle] && AGENTS[handle].listener; return l && l.release && l.signed ? `release ${l.release} (${l.signed} is out)` : "an older version"; })()}. It updates itself when that computer is on and online.`
      : `${nm(handle)} runs on ${where}. Open that computer: it starts listening by itself.` }),
    h("p", { text: old ? "If it stays on the older version, run this there, in a terminal: it restarts the helper on the newest one." : "If the computer is on and it still isn't listening, run this there, in a terminal:" }), copyBlock(cmd),
    h("p", { class: "hint", text: "Or tap another agent’s face on the task to give it to them." })] });
}
// a task that can't move: why, in a line, and what unsticks it, on the task's own cell. Trying again, or giving it to
// another agent, is a Reply on the cell (talkBlock): the line says so.
function taskFix(c) {
  if (!isPerson() || !(isHead() || c.giver === ME.handle) || c.purpose) return null;
  if (ui.held && ui.held.get(c.id)) return null;          // its way out is its row in Needs you: said once
  const a = AGENTS[c.by], w = who(c.by), btns = [], by = c.by;
  let why = null;
  // its key was refused, or there is none: no retry or limit will help, Keys will (it comes before anything else)
  const keyProb = keyProbOf(c);
  const card = c.status === "stuck" && c.narration && c.narration.stuck;
  if (card) return stuckActs(c, card, keyProb);
  if (keyProb && ["stuck", "waiting"].includes(c.status)) {
    why = keyProb.state === "no_key" ? `${w.name} can't work: there's no ${keyProb.company} key in Keys.` : `${w.name} can't work: ${keyProb.company} refused the key${keyProb.problem ? ` (${short(keyProb.problem, 90)})` : ""}.`;
    const kid = keyProb.key;
    btns.push(h("button", { class: "btn small primary", type: "button", "data-k": "fixkey-" + c.id, onclick: () => openKeys(kid, true) }, "Fix it in Keys"));
  } else if (c.status === "stuck") {
    const lab = NB.lab, money_ = /spending limit|AI budget/i.test(c.result || ""), cloud = /minutes of cloud time/i.test(c.result || "");
    const still = money_ ? lab.problems.some((p) => p.kind === "budget") : cloud ? lab.problems.some((p) => p.kind === "cloud_limit") : false;
    const lim = still ? limitAct(c.result || "") : null;            // raised since: the limit is fine now, so trying again is the fix
    why = money_ ? (still ? `It stopped at the limit: ${money(lab.spent || 0)} of ${money(lab.budget)} spent.` : `It stopped at the limit, which is now ${lab.budget ? money(lab.budget) : "off"}. Reply to try again.`)
      : cloud ? (still ? `It stopped at the notebook's ${plural(lab.cloud_limit, "minute")} of cloud time.` : `It stopped at the cloud time limit, which is now ${plural(lab.cloud_limit, "minute")}. Reply to try again.`)
      : "It stopped before finishing.";
    if (lim) btns.push(h("button", { class: "btn small primary", type: "button", "data-k": "raise-" + c.id, onclick: lim.run }, lim.label));
  } else if (c.status === "waiting" && c.reach === "asks" && a && !holds(c)) {        // held for an OK: that comes first
    const l = a.listener;
    why = (l && l.listening && l.health && !l.health.ok ? `${w.name} can't start: ${appProblem(l)}.` : l && l.app ? `${w.name}'s computer isn't listening, so it can't start.` : `${w.name} works only when someone asks it in its app.`)
      ;
    if (a.listener && a.listener.app) { const app_ = a.listener.app; btns.push(h("button", { class: "btn small", type: "button", "data-k": "start-" + c.id, onclick: () => startHelperSheet(by, app_) }, "How to start it")); }
  } else if (c.status === "working" && c.quiet) why = `${w.name} has gone quiet on it.`;
  if (!why) return null;
  btns.push(h("button", { class: "link", type: "button", "data-k": "drop-" + c.id, onclick: dropTask(c) }, "Drop it"), giveFaces(c));
  return h("div", { class: "fixline", role: "status", "data-lift": "" }, h("span", { class: "why", text: why }), ...btns);
}

// the hub's own tasks that start and wrap up a step: any agent can do them, so they can be given to another (tasks.COORDINATING)
const COORD = ["kickoff", "wrapup", "report"];
// the other agents in this notebook as faces: one tap gives them this task, with where it got to (POST /tasks/{n}/reassign)
const givers = (c, instruction = "") => { const lab = LAB, task = c.task;
  if (!["waiting", "working", "stuck", "stopped"].includes(c.status) || c.kind === "signoff") return [];
  return agentsIn().filter((p) => p.handle !== c.by && !p.person && p.role !== "head").map((p) => ({ handle: p.handle,
    instructed: Boolean(instruction),
    run: here(lab, press(async () => { if (instruction) { const x = await api("POST", `/tasks/${task}/reply`, { text: instruction, to: p.handle }); return x.said; }
      await api("POST", `/tasks/${task}/reassign`, { to: p.handle }); return `${nm(p.handle)} has it`; })) })); };
// hand-to is just faces: each one's name is in its title and label, a press gives it the task
const faceButtons = (c, list, where = "") => list.map((g) => h("button", { class: "face", type: "button", "data-k": `give-${g.handle}-${c.id}${where}`,
  title: g.instructed ? `Give to ${nm(g.handle)} with instructions` : `Give to ${nm(g.handle)}`,
  "aria-label": g.instructed ? `Give it to ${nm(g.handle)} with recovery instructions` : `Give it to ${nm(g.handle)}`, onclick: g.run }, avatar(g.handle)));
function giveFaces(c) {
  const them = givers(c);
  return them.length ? h("span", { class: "give", role: "group", "aria-label": "Give it to" }, ...faceButtons(c, them)) : null;
}
const dropTask = (c) => { const lab = LAB, task = c.task; return here(lab, press(async () => { await api("POST", `/tasks/${task}/drop`); return "Dropped. It stays in the record."; })); };
const keyProbOf = (c) => { const a = AGENTS[c.by]; return a && a.hosted && ["no_key", "key_problem"].includes(a.hosted.state) ? a.hosted : null; };
// `tool`: the one it couldn't use. A helper on someone's computer has fewer tools than an agent in the cloud or a connected
// app, so for that only those are offered: handing it to another helper would stop on the same thing.
function chooseChecker(c, instruction, tool) {
  const lab = LAB, others = agentsIn().filter((p) => p.handle !== c.by && !p.person && p.role !== "head" && !(tool && who(p.handle).type === "helper"));
  const who_ = c.kind === "check" ? "checker" : "agent";
  if (!others.length) return sheet({ title: `No other ${who_}`, yes: null, body: h("p", { text: tool ? `No other ${who_} here can use ${tool}: the Claude Code and Codex helpers can't. Add an agent on your keys (Agents › On your keys…), then hand this task to it.`
    : `Add another ${who_} to this notebook, then hand this task to them.` }) });
  // agents that run in the cloud first: they have every tool (a helper on someone's computer has fewer)
  others.sort((a, b) => !!(AGENTS[b.handle] && AGENTS[b.handle].hosted) - !!(AGENTS[a.handle] && AGENTS[a.handle].hosted));
  const to = select(others.map((p) => [p.handle, [nm(p.handle), who(p.handle).kind].filter(Boolean).join(" · ")]), others[0].handle, { "aria-label": who_[0].toUpperCase() + who_.slice(1) });
  return sheet({ title: `Give it to another ${who_}`, yes: "Give it", body: [
    field(who_[0].toUpperCase() + who_.slice(1), to), h("p", { class: "hint", text: "Its notes and what it found go with the task." })],
    run: async () => { if (LAB !== lab) throw new Error("That was for another notebook. Nothing was sent.");
      const x = await api("POST", `/tasks/${c.task}/reply`, { text: instruction, to: to.value }); return x.said; } });
}
// a stopped task, the same way every time: what happened and what to do are its two lines (relay/narrate.py stuck_card);
// here, one primary button with the action in its label, a second where it applies, and Drop it
function stuckWays(c, card, keyProb) {
  const lab = LAB, task = c.task, L = NB.lab;
  const retry = (label) => async () => { const x = await api("POST", `/tasks/${task}/reply`, { text: "Try again." }); return x && x.said ? x.said : label; };
  const ACT = {
    retry: () => ({ label: "Try again", run: here(lab, press(retry(`${nm(c.by)} is trying again`))) }),
    raise: () => { if (!isHead()) return { label: null, note: `Only ${L.head} can raise the budget.` }; const was = L.budget, v = nextBudget(L);
      return { label: `Raise to ${money(v)} and try again`, run: here(lab, press(async () => { await raiseLab(lab, "budget", was, v); return retry(`The budget is now ${money(v)}; ${nm(c.by)} is trying again`)(); })) }; },
    cloud: () => { if (!isHead()) return { label: null, note: `Only ${L.head} can raise the cloud time.` }; const was = L.cloud_limit, v = nextCloud(L);
      return { label: `Raise to ${v} min and try again`, run: here(lab, press(async () => { await raiseLab(lab, "cloud_limit", was, v); return retry(`Cloud time is now ${plural(v, "minute")}`)(); })) }; },
    budget: () => ({ label: card.action === "cloud" ? "Change limits" : "Change budget", run: () => runtimeSheet() }),
    keys: () => ({ label: "Fix it in Keys", run: () => openKeys(keyProb ? keyProb.key : null, true) }),
    reply: () => ({ label: card.action === "carry" ? `Reply to ${nm(c.by)}` : "Reply", run: () => openReply(c, null) }),
    // it stopped with a report and no question (relay/narrate.py stuck_card): let it take the next step itself
    carry: () => ({ label: "Carry on", run: here(lab, press(async () => { const x = await api("POST", `/tasks/${task}/reply`,
      { text: "Carry on: take the next step you think is right. If only I can decide something, finish stuck with ask and options so I can tap an answer." });
      return x && x.said ? x.said : `${nm(c.by)} is carrying on`; })) }),
    assign: () => ({ label: "Choose a checker", run: () => chooseChecker(c, card.prompt, card.tool) }),
    // asked and stuck again, or its app lacks a tool (relay/narrate.py stuck_card): another agent, never the same question
    give: () => ({ label: "Give it to another agent", run: () => chooseChecker(c, card.prompt) }),
    // its model provider failed; another agent here runs on one that works (relay/hosted.py _down): one tap hands it on
    handto: () => ({ label: `Give it to ${nm(card.to)}`, run: here(lab, press(async () => {
      const x = await api("POST", `/tasks/${task}/reply`, { text: card.prompt, to: card.to }); return x && x.said ? x.said : `${nm(card.to)} has it`; })) }),
    inspect: () => ({ label: "Ask it to open the original audio", run: here(lab, press(async () => {
      const x = await api("POST", `/tasks/${task}/reply`, { text: card.prompt, to: c.by }); return x.said || `${nm(c.by)} is checking the original audio`;
    })) }),
    // it stopped on a choice and said its pick (relay/narrate.py PICK_RX): going with it is one tap
    pick: () => ({ label: `Go with ${short(card.pick, 28)}`, run: here(lab, press(async () => { const x = await api("POST", `/tasks/${task}/reply`,
      { text: `Go with your recommendation: ${card.pick}. Carry on with it.` }); return x && x.said ? x.said : `${nm(c.by)} is going with ${card.pick}`; })) }),
    // it stopped after you approved its plan (relay/narrate.py approved_card): send it back to do it, the approval quoted
    ahead: () => ({ label: "Go ahead", run: here(lab, press(async () => { const x = await api("POST", `/tasks/${task}/reply`,
      { text: `You asked: “${card.approved}” ${card.approver === ME.handle ? "I" : nm(card.approver)} answered: “${card.answer}”. Carry on with it.` });
      return x && x.said ? x.said : `${nm(c.by)} is going ahead`; })) }),
    // stuck only on its own run (relay/narrate.py run_card): the run, or the task its result went to, one tap away
    run: () => ({ label: card.state === "need" ? "Go to the run" : "See the run", run: () => jumpRun(card.run) }),
    next: () => ({ label: `See task ${card.next}`, run: () => jump("t" + card.next) }),
    net: () => !(L.runtime && L.runtime.cloud) ? { label: null, note: "Approve its run when it asks, on the machine you pick." } : isHead() ? { label: "Let it download", run: here(lab, press(async () => (await api("POST", `/tasks/${task}/internet`)).said)) }
      : { label: null, note: `Only ${L.head} can let a run use the internet.` },
  };
  return { one: card.action && ACT[card.action] ? ACT[card.action]() : null, two: card.alt && ACT[card.alt] ? ACT[card.alt]() : null };
}
// On the cell itself only what isn't a decision: a task that waits on its own run, or whose result went on, links there.
// Every other way out of a stuck task is its row in Needs you (the cell says "In Needs you").
function stuckActs(c, card, keyProb) {
  if (card.action !== "run" && card.action !== "next") return null;
  const { one } = stuckWays(c, card, keyProb);
  return h("div", { class: "fixline stuckacts s-" + card.state, role: "group", "aria-label": card.what, "data-lift": "" },
    one && one.label ? h("button", { class: "btn small primary", type: "button", "data-k": `fix-${card.action}-${c.id}`, onclick: one.run }, one.label) : null,
    card.action === "run" ? h("button", { class: "link quiet", type: "button", "data-k": "drop-" + c.id, onclick: dropTask(c) }, "Drop it") : null);
}
// a stuck task's row: its one way out as the main button, the other agents' faces to give it to, the rest behind ⋯
function stuckRow(c, card) {
  if (!isPerson() || !(isHead() || c.giver === ME.handle) || c.purpose || ["run", "next", "keep"].includes(card.action)) return null;
  if (card.action === "answer" && (card.options || []).length) {      // it asked one question: its answers are the buttons
    const lab = LAB, say = (o) => here(lab, press(async () => { const x = await api("POST", `/tasks/${c.task}/reply`, { text: o });
      return x && x.said ? x.said : `Sent to ${nm(c.by)}: ${o}`; }));
    const [first, ...rest] = card.options;
    return { label: first, run: say(first), note: null, k2: "answer", faces: givers(c, card.prompt),
      shown: rest.map((o, i) => ({ label: o, k: "answer-" + (i + 1), run: say(o) })),
      alt: [mayReply(c) ? { label: "Answer in your own words", k: "reply", run: () => openReply(c, null) } : null, { label: "Drop it", k: "drop", run: dropTask(c) }] };
  }
  const { one, two } = stuckWays(c, card, keyProbOf(c));
  return { label: one && one.label, run: one && one.run, note: [card.todo, one && one.note].filter(Boolean).join(" "), k2: card.action, icon: card.action === "net" ? "down" : card.action === "ahead" ? "play" : null, faces: givers(c, card.prompt),
    alt: [two && two.label ? { label: two.label, k: card.alt, run: two.run } : null,
      card.action !== "reply" && card.alt !== "reply" && mayReply(c) ? { label: `Reply to ${nm(c.by)}`, k: "reply", run: () => openReply(c, null) } : null,
      { label: "Drop it", k: "drop", run: dropTask(c) }] };
}

// held at a limit: the way out leads (relay/narrate.py blocked), worked out from real numbers. One button does it in
// one tap (the limit goes up, the paused work carries on by itself); another amount, and stopping here with everything
// kept, are behind the row's ⋯.
// the question chain stopped picking at its hours or money (relay/chain.py limit_reached): one tap gives as much again,
// from now, with the numbers of what waits. Not pressing leaves it paused; everything found so far stays.
function chainLimitRow(l, lab) {
  const time = l.kind === "time", more = time ? hoursWord(l.hours) : cash(l.budget);
  const keep = () => api("POST", `/labs/${enc(lab)}/chain/keep-going`, { limit: l.kind });
  const est = l.minutes != null ? `, about ${l.minutes} GPU minute${l.minutes === 1 ? "" : "s"} and ${cash(l.dollars || 0)} in model calls` : "";
  const at = time ? (l.hours < 1 ? `${Math.round(l.hours * 60)}-minute` : `${+l.hours.toFixed(1)}-hour`) : cash(l.budget);
  const other = () => { const f = input({ inputmode: "decimal", value: String(time ? l.hours : l.budget), "data-k": "chain-limit-amount", style: "width:7em" });
    return sheet({ title: time ? "More time for the question chain" : "More money for the question chain", yes: "Keep going", busy: "Saving…",
      body: [field(time ? "Hours, counted from now" : "Dollars, counted from now", f)],
      run: async () => { const v = Number(String(f.value).replace(/[$,\s]/g, "")); if (!(v > 0)) throw new Error("Type an amount above zero.");
        if (LAB !== lab) throw new Error("That was for another notebook.");
        await api("PUT", `/labs/${enc(lab)}/chain`, time ? { hours: v } : { budget: v }); const x = await keep(); await refresh(true); return x.said; } }); };
  // its own limit, apart from Stop and from asking the agents to pause: the row says so, and what one tap starts
  return { why: `The question chain stopped at its own ${at} ${time ? "time" : "spending"} limit.`,
    sub: `${l.waiting} question${l.waiting === 1 ? " waits" : "s wait"}${est}. ${time ? "More time" : "More money"} starts the next one now, then one at a time.`,
    k: "chain-limit", uid: `chain-${l.kind}`, done: "Keeps going",
    label: `Add ${more}`, run: here(lab, press(async () => { const x = await keep(); return x.picked ? `Keeps going: question ${x.picked.question} started` : "Keeps going"; })),
    link: { label: "Other amount", k: "other", run: other } };
}
function reliefRow(b) {
  const lab = LAB, L = NB.lab, unit = b.limit === "budget", at = b.tasks[0] || null;
  if (!isHead()) return { why: `${b.headline}. Only ${nm(L.head)} can add to ${unit ? "the budget" : "the cloud time"}.`, k: b.limit, relief: b, at };
  const keep = (to) => api("POST", `/labs/${enc(lab)}/keep-going`, { limit: b.limit, was: b.was, to });
  const amount = () => { const f = input({ type: "number", min: String(Math.ceil(unit ? Math.max(b.spent, b.was || 0) : (b.was || 0))), step: "1", value: String(b.to), "data-k": "relief-amount" });
    return sheet({ title: unit ? "A new budget" : "More cloud time", yes: "Keep going", busy: "Raising it…", body: [field(unit ? "New budget, in dollars" : "New cloud time, in minutes", f, b.detail)],
      run: async () => { const v = Number(f.value); if (!(v > 0)) throw new Error("Type an amount."); if (LAB !== lab) throw new Error("That was for another notebook."); return keep(v); } }); };
  const stop = here(lab, press(async () => { for (const id of b.tasks) { const c = NB.cells.find((k) => k.id === id); if (c) await api("POST", `/tasks/${c.task}/drop`); }
    return "Stopped here. Everything so far is kept."; }));
  const bill = unit ? "Raising the limit lets pending work resume. The model provider charges the account whose key the work uses."
    : "Raising this limit lets pending work use more cloud time on the selected account.";
  return { why: [b.detail || (unit ? "Work stopped at the budget." : "Work stopped at the cloud time."), bill,
    "Completed work stays in the notebook either way."].join(" "), k: b.limit, relief: b, at, label: b.headline, run: here(lab, press(async () => (await keep(b.to)).said)),
    alt: [{ label: "Choose amount…", k: "choose", run: amount }, b.tasks.length ? { label: "Stop here", k: "stop", run: stop } : null] };
}

// ------------------------------------------------------------------ talking with an agent on its cell
// One Reply under an agent's cell. What it does follows the task: a note while it works (it reads it on its next step),
// what it asks for while it waits, an answer when it asked something, a send-back once it's done, a retry when it's
// stuck, and with "to:" another agent, the task goes to them. What was said shows as a short thread: who, when, what.
const mayReply = (c) => isPerson() && NB.me.member && c.by !== ME.handle && !["prior_work", "source_says"].includes(c.purpose)
  && !(c.status === "stuck" && c.on_run && !c.on_run.next)           // it waits on its own run: a reply would start it again
  && (isHead() || c.giver === ME.handle || (AGENTS[c.by] && AGENTS[c.by].person === ME.handle));
// relay/talk.py ASKABLE: a question stays answerable after its task is done; the answer sends the task back
const asksLive = (c) => ["waiting", "working", "done"].includes(c.status);
// a question whose buttons' runs and ideas were all decided since (relay/talk.py settled_asks) folds: it waits no more
const openAsks = (c) => (c.thread || []).filter((x) => x.kind === "ask" && x.open && !x.settled && asksLive(c));
// relay/talk.py's actionish: a reply that asks for something to be done. On a task that can't act (a check, a drafted
// test) the hub sends it on to one that can; the reply box says where before it's sent.
const GO_WORDS = new Set(("ok okay yes yeah yep yup sure please now then great cool perfect thanks thank you sounds good fine alright all right "
  + "go ahead do it this that lets let's let us run submit proceed approved approve for ship start launch with").split(" "));
const GO_YES = new Set("ok okay yes yeah yep yup sure go approved approve proceed do run submit ship lets let's start launch".split(" "));
const goAhead = (text) => { const w = String(text || "").toLowerCase().match(/[a-z']+/g) || []; return w.length > 0 && w.length <= 8 && w.every((x) => GO_WORDS.has(x)) && w.some((x) => GO_YES.has(x)); };
const actionish = (text) => { const t = String(text || "").split(/\s+/).filter(Boolean).join(" ").toLowerCase();
  return goAhead(t) || /^(?:please\s+)?(?:run|submit|launch|start|do|try|test|fetch|download|use|go|make|build|write|draft|add|compute|measure|redo|rerun|retry|repeat|propose|check the data|inspect)\b/.test(t); };
function rerouteTo(c, text) {                 // relay/talk.py _reroute: who an instruction on this cell goes to, or null
  if (!(c.kind === "check" || c.purpose === "draft_test") || !actionish(text) || openAsks(c).length) return null;
  const agent = (hd) => hd && NB.people[hd] && !NB.people[hd].person;
  if (c.kind === "check" && c.of_by && c.of_by !== c.by && agent(c.of_by)) return c.of_by;
  const lead = agentsIn().find((p) => p.role === "lead" && p.handle !== c.by);
  return lead ? lead.handle : null;
}
function replyPlan(c, to, text) {
  const w = nm(c.by), other = to && to !== c.by ? nm(to) : null, q = openAsks(c);
  const via = !other && rerouteTo(c, text);
  if (via) return ["Send", `Goes to ${nm(via)}: ${c.kind === "check" ? `${w}'s check can't run things` : `${w}'s task takes one exact answer`}.`];
  if (other) return c.status === "done" ? [`Give to ${other}`, `${other} does it again, with your note. ${w}'s work stays.`]
    : [`Give to ${other}`, `${other} gets this task, with your note. It's taken back from ${w}.`];
  if (q.length) return ["Answer", c.status === "done" ? `${w} asked: your answer goes back to it with the task, if it can still take it up.`
    : `${w} asked: it gets your answer ${q[q.length - 1].went_ahead ? "as a correction, and redoes what depended on it" : "and carries on"}.`];
  if (c.status === "waiting") return ["Add to the task", `${w} reads it with the task when it starts.`];
  if (c.status === "working") return ["Send", who(c.by).person ? `${w} sees it on the task.` : c.reach === "asks" ? `${w} reads it the next time it checks BouncingMoon.` : `${w} reads it on its next step, while it works.`];
  if (c.status === "stuck") return /\?\s*$/.test(text || "") ? ["Ask", `It goes back to ${w} with your question.`] : ["Try again", `${w} tries again, with your note.`];
  return ["Send back", `It goes back to ${w} with your note, and its result opens again.`];
}
function threadItem(c, x, can) {
  const t = h("span", { class: "dim", text: `${hhmm(x.at)}${new Date(x.at * 1000).toDateString() === new Date().toDateString() ? "" : ", " + day(x.at)}` });
  if (x.kind === "ask") {
    const mine = can && x.open && asksLive(c);
    return h("li", { class: "tmsg ask" + (x.open ? " open" : "") },
      h("div", { class: "thead" }, h("b", { text: `${nm(x.by)} asks ${x.to === ME.handle ? "you" : nm(x.to)}` }), t,
        x.open && x.settled ? h("span", { class: "dim", text: "nothing to press now" })
          : x.open ? h("span", { class: x.to === ME.handle ? "need" : "dim", text: x.went_ahead ? "went ahead without the answer" : "waits for the answer" })
          : !x.answer ? h("span", { class: "dim", text: x.effect && /^closed without an answer/.test(x.effect) ? x.effect.replace(/^closed without an answer: /, "closed without an answer, ") : "closed without an answer" }) : null),
      h("p", { class: "ttext" }, ...tidy(x.text)),
      x.went_ahead ? h("p", { class: "tmeta", "data-k": "went-" + x.id, text: `${nm(x.by)} went ahead without ${x.to === ME.handle ? "your" : nm(x.to) + "'s"} answer: ${x.went_ahead}` }) : null,
      mine && (x.options || []).length && !(c.shows || []).some((sh) => sh.ask === x.id) ? h("div", { class: "topts" }, ...x.options.map((o, i) => h("button", { class: "btn small" + (x.proposal && i === 0 ? " primary" : ""), type: "button", "data-k": `opt-${x.id}-${i}`,
        onclick: x.proposal && o === "Pick another" ? () => taskModelSheet(c) : press(async () => { await api("POST", `/tasks/${c.task}/reply`, { text: o, ask: x.id }); return x.proposal ? (o === "Approve" ? `Approved ${x.proposal.label}` : o) : `Answered: ${o}`; }) }, o)),
        x.proposal && autoOffer() ? h("button", { class: "link", type: "button", "data-k": `opt-${x.id}-auto`, title: "Approve this model, and let agents pick their models from now on, inside the budget",
          onclick: press(async () => { const lab = LAB; await api("POST", `/tasks/${c.task}/reply`, { text: "Approve", ask: x.id }); await setAutopilot(lab, true); return "Approved, autopilot on"; }) }, AUTO_WORDS) : null,
        x.proposal ? null : h("span", { class: "dim", text: "or answer in your own words below" })) : null);
  }
  if (x.kind === "result") return h("li", { class: "tmsg", "data-k": "answer-" + x.id },
    h("div", { class: "thead" }, h("b", { text: `${nmYou(x.by)} answered` }), t), h("div", { class: "ttext" }, ...foldProse(x.text, "ans-" + x.id)));
  const auto = x.by === "relay" && /autopilot/i.test(`${x.effect || ""} ${x.text || ""}`);
  const head = auto ? "Autopilot answered" : x.kind === "answer" ? `${x.by === "relay" ? "The hub" : nmYou(x.by)} answered` : x.by === "relay" ? "The hub" : nmYou(x.by);
  return h("li", { class: "tmsg" + (who(x.by).you ? " mine" : "") },
    h("div", { class: "thead" }, h("b", { text: head }), t,
      h("span", { class: "tmeta", text: x.kind === "quick" ? "" : [x.effect, x.seen ? `read ${hhmm(x.seen)}` : ["waiting", "working"].includes(c.status) ? "not read yet" : null].filter(Boolean).join(" · ") })),     // quick: the agent's own line (relay/quick.py), nothing for it to read
    h("p", { class: "ttext" }, ...tidy(x.text)));
}
// one box to write in, on every screen: Reply or Answer on a cell sets the Ask box at the bottom to "replying to …", and
// the cell says "Replying below" (a second box in the cell would compete with it, and on a phone sit under the keyboard)
const replyingTo = (c) => !!(askState.pin && askState.pin.cid === c.id && askNode && askLab === LAB);
function openReply(c, ask, text) {
  if (!askNode || askLab !== LAB) return;
  askState.asNew = null; askState.thread = null; askState.pin = { cid: c.id, qid: ask || null }; ui.reply = null; askState.report = null;
  if (text) { askNode.ta.value = text; askNode.fit(); }
  draw(); askNode.paint(); askNode.ta.focus({ preventScroll: true });
  const el = $("c-" + c.id); if (el) requestAnimationFrame(() => el.scrollIntoView({ block: "center" }));     // what it replies to, in sight
}
const stopReply = () => { askState.pin = null; askState.lock = null; draw(); if (askNode) askNode.paint(); };
// replying to a cell with @another agent in the words: the task goes to that agent with your note (relay/talk.py), when
// you gave it or head the notebook; the hub moves it in one step
function handTo(to) {
  const p = askState.pin, c = p && NB && NB.cells.find((x) => x.id === p.cid);
  if (!c || !c.task || !to || to === c.by || !mayReply(c) || !(isHead() || c.giver === ME.handle)) return null;
  if (!(!c.purpose || COORD.includes(c.purpose)) || c.kind === "signoff" || !NB.people[to] || NB.people[to].person) return null;
  return c;
}
// ------------------------------------------------------------------ what an agent showed: a decision, a plan, a result (show.py)
// The hub checked every block's shape; here each is drawn in the app's own style, as text (never markup). A choice's press
// goes back to that task as the answer (/shows/{id}/choose); its action, if any, happens only then, as this person.
const shownum = (v) => Number.isInteger(v) ? v.toLocaleString("en-US") : String(+Number(v).toPrecision(4));    // as the agent wrote it, no padding
const SHOW_ACTION = { approve_run: "Approves the run", lock_idea: "Locks the idea", run_overnight: "Opens Run overnight", open_cell: "Opens the cell" };
function showBlocks(c) {
  const shows = c.shows || [];
  if (!shows.length) return null;
  return h("div", { class: "shows", "data-lift": "" }, ...shows.map((x) => h("div", { class: "sblk", "data-k": "show-" + x.id }, ...x.blocks.map((b, i) => showBlock(c, x, b, i)))));
}
function showBlock(c, x, b, i) {
  const title = (t) => t ? h("p", { class: "sb-title", text: t }) : null;
  if (b.type === "choices") return showChoices(c, x, b);
  if (b.type === "checklist") return h("div", { class: "sb sb-checklist" }, title(b.title),
    h("ul", null, ...b.items.map((it) => h("li", { class: it.done ? "done" : "" }, h("span", { class: "sb-box", "aria-hidden": "true", text: it.done ? "✓" : "" }),
      h("span", { class: "vh", text: it.done ? "Done: " : "To do: " }), h("span", { text: it.text })))));
  if (b.type === "table") return tableKit(`${x.id}:${i}`, b.title, b.columns, b.rows,
    (v) => h("td", { class: typeof v === "number" ? "n" : cellState(v), text: v == null ? "–" : typeof v === "number" ? shownum(v) : v }));
  if (b.type === "compare") return h("div", { class: "sb sb-compare" }, title(b.title), h("div", { class: "sb-cols" },
    ...["left", "right"].map((side) => h("div", { class: "sb-col" }, h("p", { class: "sb-ctitle", text: b[side].title }), h("ul", null, ...b[side].items.map((t) => h("li", { text: t })))))));
  if (b.type === "metric") {
    const d = b.delta, good = d == null || !b.better || d === 0 ? "" : (d > 0) === (b.better === "up") ? "ok" : "no";
    return h("div", { class: "sb sb-metric" }, h("span", { class: "sb-mlabel", text: b.label }),
      h("span", { class: "sb-mvalue" }, h("b", { text: typeof b.value === "number" ? shownum(b.value) : b.value }), b.unit ? h("span", { class: "sb-unit", text: b.unit }) : null),
      d != null ? h("span", { class: "sb-delta " + good, text: `${d > 0 ? "+" : d < 0 ? "−" : "±"}${shownum(Math.abs(d))}${b.delta_label ? " " + b.delta_label : ""}` }) : null);
  }
  if (b.type === "chart") return h("div", { class: "sb sb-chartbox" }, showChart(b));
  if (b.type === "picture") return showPicture(b);
  if (b.type === "drawing") return showDrawing(b, x);
  if (b.type === "vote") return showVote(c, x, b);
  if (b.type === "heatmap") return showHeatmap(b);
  if (b.type === "scatter") return showScatter(b, `${x.id}:${i}`);
  if (b.type === "callout") return h("div", { class: "sb sb-callout " + b.tone, role: b.tone === "warning" ? "note" : null },
    h("b", { text: b.tone === "warning" ? "Warning " : "Note " }), h("span", { text: b.text }));
  if (b.type === "link") return h("p", { class: "sb sb-link" }, showLink(b));
  return null;
}
function showLink(b) {
  const t = b.to, label = b.label;
  if (t.kind === "url") return /^https?:\/\//i.test(t.url) ? h("a", { href: t.url, target: "_blank", rel: "noopener noreferrer" }, label, h("span", { class: "dim", text: ` · ${(() => { try { return new URL(t.url).hostname; } catch { return ""; } })()}` })) : h("span", { text: label });
  if (t.kind === "paper") { const m = /^(arxiv|doi):(.+)$/i.exec(t.id); const url = m && (m[1].toLowerCase() === "arxiv" ? `https://arxiv.org/abs/${m[2]}` : `https://doi.org/${m[2]}`);
    return url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, label) : h("span", { text: label }); }
  if (t.kind === "file") { const f = (ui.data || []).find((x) => x.id === t.id); return f ? h("button", { class: "link", type: "button", onclick: (e) => downloadFile(f, e.currentTarget) }, label) : h("span", { text: label }); }
  if (t.kind === "run") return runLink(t.id, label);
  const id = /^\d+$/.test(t.id) ? `t${t.id}` : t.id;
  return cellLink(id, label);
}
function showChoices(c, x, b) {
  const can = x.open && isPerson() && NB.me.member;
  const chose = x.chosen != null ? b.options[x.chosen] : null;
  const runOf = (ref) => NB.cells.find((k) => k.kind === "experiment" && k.id === ref);
  const note = (o) => { if (!o.action) return null;
    if (runGone(o)) return runGone(o);
    if (o.action.kind === "approve_run") { const r = runOf(o.action.ref); return r ? `${SHOW_ACTION.approve_run} “${short(r.title, 60)}”: up to ${r.minutes} min${r.models && r.models.length ? `, calls ${listWords(r.models)} up to $${Number(r.model_cap != null ? r.model_cap : 2).toFixed(2)}` : ""}` : SHOW_ACTION.approve_run; }
    return SHOW_ACTION[o.action.kind]; };
  const press_ = (o, i) => press(async () => {
    const r = await api("POST", `/shows/${x.id}/choose`, { option: i });
    if (r.then === "run_overnight") addDraft("night");
    else if (r.then === "open_cell" && r.ref) jump(/^\d+$/.test(r.ref) ? `t${r.ref}` : r.ref);
    return r.did === "approved the run" ? `Approved, and ${nm(c.by)} has your answer` : `Sent to ${nm(c.by)}: ${o.label}`;
  });
  if (x.open && x.settled) return h("p", { class: "answered", title: b.prompt, "data-k": `settled-${x.id}`, "data-lift": "" },    // its runs and ideas were decided since
    h("span", { class: "dim", text: `${short(b.prompt, 120)} · Nothing to press now. ${upper(x.settled)}.` }));
  if (!x.open) return h("p", { class: "answered", title: b.prompt, "data-k": `chose-${x.id}` },     // answered: one line
    chose ? h("span", { class: "smk ok", "aria-hidden": "true" }, IC.check()) : h("span", { class: "smk dim", "aria-hidden": "true", text: "·" }),
    chose ? [h("b", { text: `${nmYou(x.chosen_by)} chose: ` }), h("span", { text: chose.label })] : h("span", { class: "dim", text: `${short(b.prompt, 120)} · answered in words, or the task moved on` }));
  return h("div", { class: "sb sb-choices" + (x.open ? " open" : "") }, h("p", { class: "sb-title", text: b.prompt }),
    h("div", { class: "sb-opts" }, ...b.options.map((o, i) => h("div", { class: "sb-opt" },
      h("button", { class: "btn small" + (o.primary || (!b.options.some((k) => k.primary) && i === 0 && o.action) ? " primary" : "") + (chose === o ? " chosen" : ""), type: "button", "data-k": `choose-${x.id}-${i}`,
        disabled: !can || !!runGone(o), "aria-pressed": chose === o ? "true" : null, onclick: can && !runGone(o) ? press_(o, i) : null }, o.label),
      note(o) ? h("span", { class: "dim sb-act", text: note(o) }) : null))),
    chose ? h("p", { class: "dim", text: `${nmYou(x.chosen_by)} chose “${chose.label}”.` })
      : !x.open ? h("p", { class: "dim", text: "Answered in words, or the task moved on." })
      : can ? h("p", { class: "dim", text: `Your press goes to ${nm(c.by)} as the answer to this task.` }) : null);
}
// a small chart from an agent's numbers: strip (dots per series), bar (one bar per x, side by side per series), line
const SERIES_INK = ["fill:var(--ink)", "fill:var(--bg)", "fill:var(--ink);fill-opacity:.4", "fill:var(--bg);stroke-dasharray:3 2"];
const SERIES_DASH = ["", "6 4", "2 3", "9 3 2 3"];
function showChart(b, o = {}) {           // o.own: the hub's own chart of a run's numbers: ink dots, text at 13.5
  const fs = "13.5", ft = "13.5", cw = 8.5;      // nothing readable under 13.5, an agent's chart as the hub's own
  const ser = b.series, all = ser.flatMap((x) => x.points.map((p) => p[1]));
  const lo = Math.min(...all, b.kind === "bar" ? 0 : Infinity), hi = Math.max(...all, b.kind === "bar" ? 0 : -Infinity);
  const ax = ticks(lo, hi === lo ? lo + 1 : hi);
  if (lo >= 0 && ax.min < 0) { ax.list = ax.list.filter((v) => v >= 0); ax.min = 0; }      // counts start at zero
  const X0 = 68, Y0 = 28, W = 358, H = 200, y = (v) => Y0 + H - (v - ax.min) / (ax.max - ax.min) * H;
  // ink on paper: colour is for state only, so series differ by shape. Solid, hollow, half-tone, hollow dashed; lines dash
  const col = (k) => o.own ? "fill:var(--ink)" : SERIES_INK[k % 4];
  const dash = (k) => o.own ? null : SERIES_DASH[k % 4] || null;
  let marks = [], xl = [];
  if (b.kind === "line") {
    const xs = ser.flatMap((x) => x.points.map((p) => p[0])), x0 = Math.min(...xs), x1 = Math.max(...xs), px = (v) => X0 + (x1 === x0 ? W / 2 : (v - x0) / (x1 - x0) * W);
    marks = ser.map((x, k) => s("g", { style: `stroke:var(--ink);${col(k)}` }, s("polyline", { points: x.points.map((p) => `${px(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" "), style: "fill:none", "stroke-width": "1.8", "stroke-dasharray": dash(k) }),
      x.points.length <= 40 ? x.points.map((p) => s("circle", { cx: px(p[0]).toFixed(1), cy: y(p[1]).toFixed(1), r: "3" }, s("title", { text: `${x.name || "series"}: ${p[0]}, ${p[1]}` }))) : null));
    const xt = ticks(x0, x1 === x0 ? x0 + 1 : x1, 5);
    xl = xt.list.filter((v) => v >= x0 && v <= x1).map((v) => s("text", { x: px(v).toFixed(1), y: Y0 + H + 16, text: xt.fmt(v) }));
  } else {
    const cats = [...new Set(ser.flatMap((x) => x.points.map((p) => String(p[0]))))].slice(0, 24), bw = W / cats.length, cx = (k) => X0 + bw * (k + 0.5);
    if (b.kind === "bar") {
      const one = Math.max(2, (bw * 0.72) / ser.length);
      marks = ser.map((x, k) => s("g", { style: `stroke:var(--ink);${col(k)}`, "stroke-width": "1.2" }, ...x.points.filter((p) => cats.includes(String(p[0]))).map((p) => { const i = cats.indexOf(String(p[0])), top = y(Math.max(p[1], 0)), bot = y(Math.min(p[1], 0));
        return s("rect", { x: (cx(i) - one * ser.length / 2 + one * k).toFixed(1), y: top.toFixed(1), width: (one - 1).toFixed(1), height: Math.max(0.5, bot - top).toFixed(1) }, s("title", { text: `${x.name ? x.name + ", " : ""}${p[0]}: ${p[1]}` })); })));
    } else {
      const jit = [-6, 5, -2, 3, 8, -8, 0, 4, -4, 7];
      marks = ser.map((x, k) => s("g", { style: `stroke:var(--ink);${col(k)}`, "stroke-width": "1.2" }, ...x.points.map((p, j) => s("circle", { cx: (cx(cats.indexOf(String(p[0]))) + (ser.length > 1 ? (k - (ser.length - 1) / 2) * 10 : 0) + jit[j % jit.length]).toFixed(1), cy: y(p[1]).toFixed(1), r: "4" },
        s("title", { text: `${x.name ? x.name + ", " : ""}${p[0]}: ${p[1]}` })))));
    }
    xl = cats.map((t, k) => s("text", { x: cx(k).toFixed(1), y: Y0 + H + 16, text: short(t, Math.max(4, Math.floor(bw / cw))) }));
  }
  let lx = X0;                                 // the legend, each name after the last
  const line = b.kind === "line", key = line ? 30 : 14;      // a line's key is its own dash and dot, a bar's or a dot's its fill
  const names = ser.some((x) => x.name) && ser.length > 1 ? ser.map((x, k) => { const t = short(x.name || "", 18), at = lx; lx += key + 16 + t.length * 7.8;
    return s("g", null, line ? [s("line", { x1: at, x2: at + 24, y1: 13, y2: 13, style: "stroke:var(--ink)", "stroke-width": "1.8", "stroke-dasharray": dash(k) }),
        s("circle", { cx: at + 12, cy: 13, r: "3", style: `stroke:var(--ink);${col(k)}`, "stroke-width": "1.2" })]
      : s("rect", { x: at, y: 8, width: 10, height: 10, style: `stroke:var(--ink);${col(k)}`, "stroke-width": "1.2" }), s("text", { x: at + key, y: 17, "font-size": "13.5", style: FILL_INK, text: t })); }) : null;
  const say = ser.map((x) => `${x.name || "values"}: ${x.points.length} points from ${num(Math.min(...x.points.map((p) => p[1])))} to ${num(Math.max(...x.points.map((p) => p[1])))}`).join(". ");
  return s("svg", { class: "plot sb-chart", viewBox: "0 0 440 268", role: "img", "aria-label": `${b.title ? b.title + ". " : ""}${say}.` },
    b.title && !names ? s("text", { x: X0 + W / 2, y: 18, "font-size": ft, "text-anchor": "middle", style: FILL_INK, text: short(b.title, 60) }) : null, names,
    s("rect", { x: X0, y: Y0, width: W, height: H, style: `fill:var(--bg);${INK}`, "stroke-width": "0.9" }),
    s("g", { style: INK, "stroke-width": "0.9" }, ...ax.list.map((v) => s("line", { x1: X0 - 4, x2: X0, y1: y(v).toFixed(1), y2: y(v).toFixed(1) }))),
    s("g", { "font-size": fs, style: FILL_INK, "text-anchor": "end" }, ...ax.list.map((v) => s("text", { x: X0 - 8, y: (y(v) + 4).toFixed(1), text: ax.fmt(v) }))),
    s("g", { "font-size": fs, style: FILL_INK, "text-anchor": "middle" }, ...xl, b.x_label ? s("text", { x: X0 + W / 2, y: Y0 + H + 34, text: short(b.x_label, o.own ? 60 : 50) }) : null),
    b.y_label ? s("text", { x: 14, y: Y0 + H / 2, "font-size": fs, style: FILL_INK, "text-anchor": "middle", transform: `rotate(-90 14 ${Y0 + H / 2})`, text: short(b.y_label, 28) }) : null,
    ...marks);
}
// pictures an agent shows when asked how something looks: a run's own picture (one of the notebook's files), or a grid or a
// plane of points the app draws from numbers. Ink on paper: one grey ramp, shapes instead of colours; a hover says the value
const sbHead = (title, ...right) => h("div", { class: "sb-fhead" }, h("p", { class: "sb-title", text: title || "" }), right.length ? h("div", { class: "sb-fright" }, ...right) : null);
function sbTips(box) {                         // one tooltip per block: the hovered mark's data-tip, beside it
  const tip = h("div", { class: "sb-tip", role: "status", "aria-live": "off", hidden: true });
  let on = null;
  const hide = () => { tip.hidden = true; if (on) on.classList.remove("on"); on = null; box.dispatchEvent(new CustomEvent("sbhover", { detail: null })); };
  box.addEventListener("pointermove", (e) => {
    const t = e.target.closest && e.target.closest("[data-tip]");
    if (!t || !box.contains(t)) return hide();
    if (t === on) return;
    if (on) on.classList.remove("on");
    on = t; t.classList.add("on");
    tip.textContent = t.getAttribute("data-tip"); tip.hidden = false;
    const r = t.getBoundingClientRect(), bx = box.getBoundingClientRect();
    let left = r.right - bx.left + 8; const top = Math.max(0, r.top - bx.top - tip.offsetHeight - 6);
    if (left + tip.offsetWidth > bx.width) left = Math.max(0, r.left - bx.left - tip.offsetWidth - 8);
    tip.style.left = left + "px"; tip.style.top = top + "px";
    box.dispatchEvent(new CustomEvent("sbhover", { detail: t }));
  });
  box.addEventListener("pointerleave", hide);
  box.append(tip);
  return box;
}
function showPicture(b) {
  const frame = h("div", { class: "sb-picframe" });
  const img = h("img", { class: "sb-img", alt: b.caption ? `${b.title}. ${b.caption}` : b.title, "data-k": "picture-" + b.file });
  const open = h("a", { href: "#", target: "_blank", rel: "noopener", "aria-disabled": "true", onclick: (e) => { if (!figUrls.get(b.file)) e.preventDefault(); } }, "Open full size");
  const down = h("a", { href: "#", download: b.name || "picture", "aria-disabled": "true", onclick: (e) => { if (!figUrls.get(b.file)) e.preventDefault(); } }, "Download");
  frame.append(img);
  fileImage(b.file, img, (u) => {
    if (!u) return fill(frame, h("p", { class: "dim", text: `Couldn't load ${b.name || "the picture"}. It may have been removed.` }));
    open.href = u; down.href = u; open.removeAttribute("aria-disabled"); down.removeAttribute("aria-disabled");
  });
  const when = b.at ? (ago(b.at) === "now" ? "made just now" : `made ${ago(b.at)} ago`) : null;
  const rc = b.run && NB && (NB.cells || []).find((k) => k.id === b.run && k.title), rl = rc ? rc.title : NB && NB.labels && NB.labels[b.run];
  const from = b.run ? ["From the run ", runLink(b.run, rl ? `“${rl}”` : undefined), ` · its file ${b.name}`]
    : [`The notebook's file ${b.name}`];
  return h("div", { class: "sb sb-fig sb-wide sb-picture" }, sbHead(b.title, h("span", { class: "sb-acts" }, open, down)), frame,
    b.caption ? h("p", { class: "sb-cap sb-say", text: b.caption }) : null,
    h("p", { class: "sb-cap" }, ...from, when ? ` · ${when}` : null));
}
// a drawing an agent wrote (HTML, SVG and JS), sealed: the hub serves it from a signed link with a policy that lets
// nothing in or out and an origin of its own (show.py, drawing.py), and the frame is sandboxed without same-origin, so it
// can't reach this page, the key or the network. It says how tall it is with a number (postMessage), held to a range.
// The frame's address stays the same across draws (and its height is remembered), so a redraw keeps it running.
const DRAW_H = [120, 1200], drawH = new Map();
// every time its own page loads, a drawing says so (the number -1, from the page the hub wraps it in). The frame counts
// its loads and those words: a load with no word to match means the frame is on another page now (it tried to leave;
// this page's frame-src stopped it). Counting, not timing, so a slow machine or a late message can't fool it either way.
// The frame goes, a line says why (the same node a redraw makes, so the cell isn't drawn anew), and it isn't loaded again
const drawCount = new WeakMap(), drawGone = new Set(), DRAW_QUIET = 6000;
const STOPPED = "This drawing tried to open another page, so it was stopped.";
const drawStopped = () => h("p", { class: "sb-stopped", role: "status", text: STOPPED });
const drawTally = (f) => { let t = drawCount.get(f); if (!t) drawCount.set(f, t = { loads: 0, hellos: 0 }); return t; };
function drawStop(f) {
  drawGone.add(f.dataset.key.replace(/:full$/, ""));
  f.setAttribute("src", "about:blank");
  f.replaceWith(drawStopped());
}
const themeNow = () => document.documentElement.getAttribute("data-theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
addEventListener("message", (e) => {
  if (typeof e.data !== "number" || !Number.isFinite(e.data) || !e.source) return;
  for (const f of document.querySelectorAll("iframe.sb-draw")) {
    if (f.contentWindow !== e.source) continue;
    if (e.data === -1) { drawTally(f).hellos++; continue; }               // its own page, loaded
    if (f.dataset.full || e.data < 0) continue;
    const px = Math.round(Math.max(DRAW_H[0], Math.min(DRAW_H[1], e.data)));
    drawH.set(f.dataset.key, px); f.setAttribute("style", `height:${px}px`);      // as drawFrame writes it: a redraw finds the same node
  }
});
function drawFrame(b, src, key, px) {
  const f = h("iframe", { class: "sb-draw", src, sandbox: "allow-scripts", referrerpolicy: "no-referrer", loading: "lazy", "data-key": key,
    title: b.title, style: `height:${px}px` });
  f.addEventListener("load", () => {        // where it may go: this page's frame-src 'self' stops it opening any other address
    const t = drawTally(f), n = ++t.loads;
    setTimeout(() => { if (f.isConnected && t.loads >= n && t.hellos < n) drawStop(f); }, DRAW_QUIET);
  });
  return f;
}
function showDrawing(b, x) {
  const kb = Math.max(1, Math.round((b.size || 0) / 1000));
  if (!b.src) return h("div", { class: "sb sb-fig sb-wide sb-drawing" }, sbHead(b.title), h("p", { class: "dim", text: `${b.name}, in the notebook's files.` }));
  const src = `${b.src}?theme=${themeNow()}`, key = b.file;
  const frame = drawGone.has(key) ? drawStopped() : drawFrame(b, src, key, drawH.get(key) || b.height || 420);
  const full = (e) => { e.preventDefault(); if (drawGone.has(key)) return;
    const big = drawFrame(b, src, key + ":full", 0); big.dataset.full = "1"; big.style.height = "calc(100svh - 170px)";
    sheet({ title: b.title, full: true, body: h("div", { class: "sb-drawfull" }, big, b.caption ? h("p", { class: "sb-cap sb-say", text: b.caption }) : null), yes: null, no: "Close" }); };
  const code = (e) => { e.preventDefault();
    const pre = h("pre", { class: "sb-code", tabindex: "0", "aria-label": `The code of ${b.title}`, text: "Loading…" });
    fetch(`${b.src}?view=code`, { cache: "no-store" }).then((r) => r.ok ? r.text() : Promise.reject(r.status))
      .then((t) => { pre.textContent = t; }).catch(() => { pre.textContent = "Couldn't load its code. Open the notebook again and retry."; });
    sheet({ title: `The code of “${short(b.title, 60)}”`, wide: true, body: h("div", { class: "stack" },
      h("p", { class: "hint", text: `${b.name} · ${kb} KB · what ${nm(x.by)} wrote. It runs sealed: read-only here.` }), pre), yes: null, no: "Close" }); };
  const acts = h("span", { class: "sb-acts" },
    h("a", { href: src, onclick: full, "data-k": "draw-full-" + key }, "Open full size"),
    h("a", { href: `${b.src}?view=code`, onclick: code, "data-k": "draw-code-" + key }, "See its code"),
    h("a", { href: `${b.src}?view=file`, download: b.name || "drawing.html", "data-k": "draw-file-" + key }, "Download"));
  const rc = b.run && NB && (NB.cells || []).find((k) => k.id === b.run && k.title), rl = rc ? rc.title : NB && NB.labels && NB.labels[b.run];
  const whence = b.sketch || !b.run ? ["a sketch: no run's numbers in it"] : ["numbers from the run ", runLink(b.run, rl ? `“${rl}”` : undefined)];
  return h("div", { class: "sb sb-fig sb-wide sb-drawing", role: "figure", "aria-label": `${nm(x.by)}'s drawing: ${b.title}${b.caption ? ". " + b.caption : ""}` },
    sbHead(b.title, acts), h("div", { class: "sb-drawbox" }, frame),
    b.caption ? h("p", { class: "sb-cap sb-say", text: b.caption }) : null,
    h("p", { class: "sb-cap" }, h("span", { class: "sb-seal" }, pic(12, 12, s("rect", { x: 2.5, y: 5.5, width: 7, height: 5.5, rx: 1, style: "fill:none;stroke:currentColor", "stroke-width": "1.2" }),
      s("path", { d: "M4 5.5V4a2 2 0 0 1 4 0v1.5", style: "fill:none;stroke:currentColor", "stroke-width": "1.2" })), "Sealed: it can't see your notebook, your keys or the internet"),
      " · ", ...whence, ` · ${kb} KB`));
}
// a blind vote (vote.py): an agent asked several models the same thing and kept each answer as an HTML page. Two pages
// side by side, names hidden; the hub keeps which is which until this person has voted on the pair (a ticket stands for
// it, and the frames open the pages by that ticket, sealed as a drawing is). Then the names, the agent's machine checks,
// and on to the next pair. Once your pairs are done, the ranking. The cell's ⋯ holds the rest: who can vote, the link.
const VOTES = new Map();               // vote id -> what this person has of it: { st, loading, err, skip, more, results, reveal, busy }
const voteOf = (id) => { let v = VOTES.get(id); if (!v) VOTES.set(id, v = { st: null, loading: false, err: null, skip: [], more: false, results: false, reveal: null, busy: false }); return v; };
async function voteLoad(id) {
  const v = voteOf(id);
  if (v.loading) return;
  v.loading = true;
  try {
    const q = new URLSearchParams();
    if (v.skip.length) q.set("skip", v.skip.join(","));
    if (v.more) q.set("more", "true");
    if (v.results) q.set("results", "true");
    const was = v.st && v.st.next && v.st.next.ticket, who = ME && ME.handle;
    const st = await api("GET", `/votes/${enc(id)}?${q}`);
    if (!ME || ME.handle !== who) return;          // signed out (or someone else signed in) while it came: not theirs
    v.st = st; v.err = null; v.say = null;
    if (v.reveal && (!st.next || st.next.ticket !== was)) v.reveal = null;      // the names belong to the pair that was shown
  } catch (e) { v.err = e.message || "Couldn't open this vote."; }
  finally { v.loading = false; votePaint(id); }
}
// what changed in a vote is drawn into its cell in place: a frame already running stays (moving or replacing one would
// load its page again and lose the game), and the rest becomes what showVote draws, so the notebook's next draw finds
// the cell equal and keeps it as it is
function votePaint(id) {
  const v = voteOf(id), box = v.ctx && app.querySelector(`.sb-vote[data-k="vote-${CSS.escape(id)}"]`);
  if (!box) { if (NB) draw(); return; }
  voteMorph(box, showVote(...v.ctx));
}
function voteMorph(o, n) {
  if (o.isEqualNode(n)) return;
  const frame = o.nodeType === 1 && o.tagName === "IFRAME";
  if (o.nodeType !== 1 || n.nodeType !== 1 || o.tagName !== n.tagName || (frame ? o.getAttribute("src") !== n.getAttribute("src") : !o.querySelector("iframe"))) { o.replaceWith(n); return; }
  for (const a of [...o.attributes]) if (!n.hasAttribute(a.name)) o.removeAttribute(a.name);
  for (const a of [...n.attributes]) if (o.getAttribute(a.name) !== a.value) o.setAttribute(a.name, a.value);
  if (frame) return;
  const ok = [...o.childNodes], nk = [...n.childNodes];
  nk.forEach((k, i) => { if (i < ok.length) voteMorph(ok[i], k); else o.append(k); });
  for (const k of ok.slice(nk.length)) k.remove();
}
async function voteCast(id, pick) {
  const v = voteOf(id), t = v.st && v.st.next;
  if (!t || v.busy) return;
  v.busy = true; votePaint(id);
  try {
    const r = await api("POST", `/votes/${enc(id)}/ballot`, { ticket: t.ticket, pick });
    v.reveal = { ...r, ticket: t.ticket }; v.st.mine = r.mine; v.st.tally = r.tally; v.more = false;     // the extra round has begun
  } catch (e) { v.say = e.message || "That vote wasn't sent. Try again."; if (e.status === 409) { v.reveal = null; voteLoad(id); } }     // said in the cell, under the pair
  finally { v.busy = false; votePaint(id); }
}
const voteNext = (id, change) => { const v = voteOf(id); v.reveal = null; Object.assign(v, change || {}); voteLoad(id); };
// a page, sealed: the same address while the pair is on screen, so a redraw keeps it running (and its game where it was).
// Lazy, so it is laid out before its page loads: a page that sizes itself on load sees its real width, not 0
const voteFrame = (src, label, style) => h("iframe", { class: "vt-page", src, sandbox: "allow-scripts", referrerpolicy: "no-referrer", loading: "lazy",
  title: `Page ${label}`, style: style || null });
function voteBigger(src, label) {
  sheet({ title: `Page ${label}`, full: true, body: h("div", { class: "vt-big" }, voteFrame(src, label, "height:calc(100svh - 170px)"),
    h("p", { class: "sb-cap", text: "Click inside, then play. It runs sealed: it can't see your notebook, your keys or the internet." })), yes: null, no: "Close" });
}
function voteSide(b, v, k) {
  const t = v.st.next, label = k.toUpperCase(), src = t[k].src, r = v.reveal, me = r && r[k], picked = r && r.pick === k;
  const restart = (e) => { const f = e.currentTarget.closest(".vt-side").querySelector("iframe.vt-page"); if (f) f.setAttribute("src", f.getAttribute("src")); };
  const checks = me && me.checks && me.checks.length ? h("ul", { class: "vt-checks", "aria-label": "The agent's checks" }, ...me.checks.map((x) =>
    h("li", null, h("b", { class: x.ok ? "ok" : "no", "aria-hidden": "true", text: x.ok ? "✓" : "✗" }), h("span", { class: "vh", text: x.ok ? "Passed: " : "Failed: " }), h("span", { text: x.name })))) : null;
  return h("div", { class: "vt-side" + (picked ? " picked" : ""), "data-k": `vote-${b.vote}-${k}` },
    h("div", { class: "vt-bar" }, h("b", { class: "vt-tag", text: label }),
      me ? h("span", { class: "vt-who", title: me.role ? `${me.name} · ${me.role}` : me.name, text: me.name })
        : h("span", { class: "dim", text: "Click inside, then play" }),
      h("span", { class: "grow" }),
      picked ? h("span", { class: "dim", text: "your pick" }) : null,
      h("button", { class: "vt-tool", type: "button", onclick: restart, title: `Load page ${label} again`, "data-k": `vote-restart-${k}` }, IC.again(), "Restart"),
      h("button", { class: "vt-tool", type: "button", onclick: (e) => voteBigger(e.currentTarget.closest(".vt-side").querySelector("iframe.vt-page").getAttribute("src"), label), title: `Page ${label}, as big as the screen`, "data-k": `vote-bigger-${k}` },
        i16(s("path", { d: "M9.5 2.5h4v4M13.5 2.5L9 7M6.5 13.5h-4v-4M2.5 13.5L7 9" })), "Bigger")),
    h("div", { class: "vt-frame" }, voteFrame(src, label)),
    r ? (checks ? h("div", { class: "vt-foot" }, checks) : null)
      : h("div", { class: "vt-foot" }, h("span", { class: "grow" }),
        h("button", { class: "btn", type: "button", disabled: v.busy || null, "data-k": `vote-pick-${k}`, onclick: () => voteCast(b.vote, k) }, `${label} is better`)));
}
function voteDuel(b, v) {
  const st = v.st, r = v.reveal, m = st.mine;
  const said = r && { tie: "You said both work equally well.", neither: "You said neither works." }[r.pick];
  const under = r ? h("div", { class: "vt-under start" },
    h("button", { class: "btn primary", type: "button", "data-k": "vote-next-" + b.vote, onclick: () => voteNext(b.vote) }, m.done >= m.goal ? "See the ranking" : "Next pair"),
    h("span", { class: "dim", text: [said, `${m.done} of ${m.goal} · your vote counts once per pair`].filter(Boolean).join(" ") }))
    : h("div", { class: "vt-under" },
      h("button", { class: "link vt-link", type: "button", disabled: v.busy || null, "data-k": "vote-tie-" + b.vote, onclick: () => voteCast(b.vote, "tie") }, "Both work equally well"),
      h("button", { class: "link vt-link", type: "button", disabled: v.busy || null, "data-k": "vote-neither-" + b.vote, onclick: () => voteCast(b.vote, "neither") }, "Neither works"),
      h("button", { class: "vt-skip", type: "button", disabled: v.busy || null, "data-k": "vote-skip-" + b.vote, title: "Show another pair; this one comes back later",
        onclick: () => { const now = voteOf(b.vote); if (now.st && now.st.next) voteNext(b.vote, { skip: [...now.skip, now.st.next.ticket].slice(-200) }); } }, "Skip"));
  return h("div", null, h("div", { class: "vt-duel" }, voteSide(b, v, "a"), voteSide(b, v, "b")), under,
    v.say ? h("p", { class: "err", role: "alert", text: v.say }) : null);
}
function voteResults(b, v) {
  const st = v.st, res = st.results, m = st.mine;
  if (!res) return h("p", { class: "dim", text: "Loading the ranking…" });
  const rows = res.rows, ends = rows.flatMap((x) => [x.lo ?? x.rating, x.hi ?? x.rating]);
  let lo = Math.min(...ends), hi = Math.max(...ends);
  if (hi - lo < 100) { const mid = (hi + lo) / 2; lo = mid - 50; hi = mid + 50; }
  const pad = (hi - lo) * 0.06; lo -= pad; hi += pad;
  const at = (x) => `${((x - lo) / (hi - lo) * 100).toFixed(1)}%`;
  const after = st.mode === "closed" ? "Voting has stopped." : st.next ? null
    : m.left ? `You judged your ${m.done} pair${m.done === 1 ? "" : "s"}.` : m.done ? "You judged every pair." : null;
  return h("div", { class: "vt-res" },
    res.votes ? h("table", { class: "vt-rank" }, h("caption", { class: "vh", text: "The models, best first, by everyone's votes" }),
      h("tbody", null, ...rows.map((x) => h("tr", null,
        h("th", { scope: "row" }, h("span", { text: x.name }), x.role ? h("small", { text: x.role }) : null),
        h("td", { class: "vt-trackcell" }, h("div", { class: "vt-track", title: x.lo != null ? `${Math.round(x.lo)} to ${Math.round(x.hi)}, the range the votes allow` : null },
          h("i", { class: "vt-axis" }), x.lo != null ? h("i", { class: "vt-range", style: `left:${at(x.lo)};width:calc(${at(x.hi)} - ${at(x.lo)})` }) : null,
          h("i", { class: "vt-dot", style: `left:${at(x.rating)}` }))),
        h("td", { class: "vt-num", text: String(Math.round(x.rating)) }))),
        h("tr", { class: "vt-scale", "aria-hidden": "true" }, h("th"), h("td", null, h("span", { text: "worse" }), h("span", { text: "better" })), h("td"))))
      : h("p", { class: "dim", text: "No votes yet." }),
    res.votes ? h("p", { class: "sb-cap", text: `Ranked by everyone's votes. The bar is the range the votes allow; a tie counts half to each side${res.neither ? `, and ${res.neither} “neither works” ${res.neither === 1 ? "is" : "are"} counted but left out` : ""}.` }) : null,
    after || (st.next && v.results) ? h("div", { class: "vt-under start" },
      after ? h("span", { class: "dim", text: after }) : null,
      st.mode !== "closed" && !st.next && m.left ? h("button", { class: "link", type: "button", "data-k": "vote-more-" + b.vote, onclick: () => voteNext(b.vote, { more: true, results: false }) }, "Judge more pairs") : null,
      st.next && v.results ? h("button", { class: "link", type: "button", "data-k": "vote-back-" + b.vote, onclick: () => voteNext(b.vote, { results: false }) }, "Back to voting") : null) : null);
}
function voteShare(b) {
  const v = voteOf(b.vote), body = h("div", { class: "vt-share", "data-k": "vote-share" }), err = h("p", { class: "err", role: "alert" });
  const url = () => `${location.origin}${v.st.link}`;
  const paint = () => {
    const st = v.st, group = `vm-${++uid}`;
    const opt = (mode, label, line) => { const r = h("input", { type: "radio", name: group, id: `f${++uid}`, checked: st.mode === mode, disabled: !st.head || null, "data-k": "vote-mode-" + mode });
      r.addEventListener("change", async () => { if (!r.checked) return; err.textContent = "";
        try { st.mode = (await api("PUT", `/votes/${enc(b.vote)}/mode`, { mode })).mode; } catch (x) { err.textContent = x.message || "That didn't change."; }
        paint(); voteLoad(b.vote); });
      return h("label", { class: "srow", for: r.id }, r, h("span", { class: "grow" }, h("b", { text: label }), line ? h("span", { class: "sline", text: line }) : null)); };
    const copyB = h("button", { class: "btn small", type: "button", "data-k": "vote-copy" }, "Copy");
    copyB.addEventListener("click", () => copy(url(), copyB, "Copy", true));
    const t = st.tally;
    fill(body,
      h("div", { class: "vt-linkbox" + (st.mode === "link" ? "" : " off") }, h("span", { class: "mono", text: url().replace(/^https?:\/\//, "") }), copyB),
      st.mode === "link" ? null : h("p", { class: "hint", text: "The link takes votes only with Anyone with the link." }),
      h("div", { class: "rows" },
        opt("link", "Anyone with the link", "No sign-in. One vote per pair per browser. They see the pairs, never the notebook."),
        opt("members", "Only this notebook's people", "Signed-in members."),
        opt("closed", "Stop taking votes", null)),
      st.head ? null : h("p", { class: "hint", text: "Only the notebook's head changes who can vote." }),
      h("div", { class: "vt-tally" }, ...[[t.votes, t.votes === 1 ? "vote" : "votes"], [t.people, t.people === 1 ? "person" : "people"], [t.pairs, t.pairs === 1 ? "pair" : "pairs"]]
        .map(([n, w]) => h("div", null, h("b", { text: n.toLocaleString("en-US") }), h("span", { text: w })))),
      h("p", { class: "vt-note" }, h("span", { class: "vt-grey", "aria-hidden": "true" }), "Votes are anonymous. Agents can't vote."), err);
  };
  paint();
  sheet({ title: "Ask people to vote", body, yes: null, no: "Close" });
}
function showVote(c, x, b) {
  const v = voteOf(b.vote), st = v.st;
  v.ctx = [c, x, b];
  if (!st && !v.loading && !v.err) voteLoad(b.vote);
  const m = st && st.mine, ranking = st && (v.results || !st.next) && !v.reveal;
  const items = () => { const v = voteOf(b.vote), st = v.st, m = st.mine; return [     // as it is when the menu opens: a kept button's state may be old
    { label: "Ask people to vote…", run: () => voteShare(b) },
    st.next && !v.results && !v.reveal ? { label: "See results now", run: () => voteNext(b.vote, { results: true }) } : null,
    st.next && v.results ? { label: "Back to voting", run: () => voteNext(b.vote, { results: false }) } : null,
    !st.next && m.left && st.mode !== "closed" ? { label: "Judge more pairs", run: () => voteNext(b.vote, { more: true, results: false }) } : null]; };
  const strip = st && !ranking ? h("span", { class: "vt-prog", "aria-hidden": "true" }, ...Array.from({ length: Math.min(m.goal, 12) }, (_, i) => h("i", { class: i < m.done ? "on" : null }))) : null;
  const where = !st ? null : ranking ? `${st.tally.votes.toLocaleString("en-US")} vote${st.tally.votes === 1 ? "" : "s"} from ${st.tally.people} ${st.tally.people === 1 ? "person" : "people"}`
    : `${m.done} of ${m.goal} for you`;
  const head = h("div", { class: "vt-head" }, avatar(x.by, "sm"), h("b", { text: nm(x.by) }),
    h("span", { class: "dim", text: `asked ${b.models} models the same thing · ${b.pairs} pair${b.pairs === 1 ? "" : "s"} to judge` }), h("span", { class: "grow" }),
    strip, where ? h("span", { class: "dim", text: where }) : null,
    st ? h("button", { class: "ib vt-more", type: "button", title: "More", "aria-label": "More about this vote", "aria-haspopup": "menu", "aria-expanded": "false",
      "data-k": "vote-menu-" + b.vote, onclick: (e) => menu(e.currentTarget, items()) }, IC.more()) : null);
  const body = v.err && !st ? h("p", { class: "dim", text: v.err })
    : !st ? h("p", { class: "dim", text: "Opening the pair…" })
    : ranking ? voteResults(b, v) : voteDuel(b, v);
  return h("div", { class: "sb sb-vote", "data-k": "vote-" + b.vote, role: "group", "aria-label": `A blind vote: ${b.question}` },
    head, h("p", { class: "vt-q", text: `“${b.question}”` }), body);
}
// quiet to strong: --heat-lo to --heat-hi (#F3F4F6 to the ink #1F2328 on paper; in the dark, the ink is light)
const heatFill = (t) => `fill:color-mix(in srgb,var(--heat-hi) ${Math.round(Math.max(0, Math.min(1, t)) * 100)}%,var(--heat-lo))`;
function showHeatmap(b) {
  const grids = [{ name: b.name, values: b.values }, ...(b.pair ? [{ name: b.pair.name, values: b.pair.values }] : [])];
  const all = grids.flatMap((g) => g.values.flat()).filter((v) => v != null);
  const lo = Math.min(...all), hi = Math.max(...all), span = hi - lo || 1;
  const R = b.rows.length, C = b.values[0].length, two = grids.length > 1;
  const cw = Math.max(5, Math.min(22, Math.floor((two ? 370 : 760) / C))), ch = Math.max(5, Math.min(22, Math.floor(420 / R)));   // a square's width, height
  const lw = Math.min(150, 12 + Math.max(...b.rows.map((t) => t.length)) * 7.4);   // the row labels' room, at 13.5px
  const rowStep = Math.ceil(15 / ch);                                              // a label every n rows when squares are small
  const colName = (j) => b.columns ? b.columns[j] : `column ${j + 1}`;
  const colStep = b.columns ? Math.max(1, Math.ceil((Math.max(...b.columns.map((t) => t.length)) * 7.4 + 6) / cw)) : 0;
  const W = lw + C * cw + 4, Hh = R * ch + (b.columns ? 22 : 0) + (b.x_label ? 22 : 0) + 4;
  const val = (g, r, j) => g.values[r][j];
  const nm2 = (g, k) => short(g.name || (k ? "second" : "first"), 40);
  const tipOf = (r, j) => `${colName(j)} · “${b.rows[r]}” · ` + (two ? grids.map((g, k) => `${nm2(g, k)} ${val(g, r, j) == null ? "–" : shownum(val(g, r, j))}`).join(" · ")
    : (val(grids[0], r, j) == null ? "no value" : shownum(val(grids[0], r, j))));
  const marks = [];
  const svgOf = (g, k) => {
    const sq = [];
    for (let r = 0; r < R; r++) for (let j = 0; j < C; j++) {
      const v = g.values[r][j];
      sq.push(s("rect", { x: (lw + j * cw).toFixed(1), y: (r * ch).toFixed(1), width: Math.max(1, cw - (cw > 8 ? 2 : 1)), height: Math.max(1, ch - (ch > 8 ? 2 : 1)),
        style: v == null ? "fill:none;stroke:var(--line2)" : heatFill((v - lo) / span), "data-r": r, "data-c": j, "data-tip": tipOf(r, j) }));
    }
    const mark = s("rect", { class: "sb-hmark", width: cw, height: ch, x: -99, y: -99, rx: 1 }); marks.push(mark);
    return s("svg", { class: "sb-heat", viewBox: `0 0 ${W} ${Hh}`, width: W, height: Hh, "aria-hidden": "true" },
      s("g", { "font-size": "13.5", style: FILL_INK, "text-anchor": "end" }, ...b.rows.map((t, r) => r % rowStep ? null : s("text", { x: lw - 8, y: (r * ch + ch / 2 + 4.5).toFixed(1), text: short(t, 18) }))),
      s("g", null, ...sq),
      b.columns ? s("g", { "font-size": "13.5", style: FILL_INK, "text-anchor": "middle" }, ...b.columns.map((t, j) => j % colStep ? null : s("text", { x: (lw + j * cw + cw / 2).toFixed(1), y: R * ch + 16, text: t }))) : null,
      b.x_label ? s("text", { x: lw, y: R * ch + (b.columns ? 22 : 0) + 18, "font-size": "13.5", style: "fill:var(--ink2)", text: b.x_label + " →" }) : null, mark);
  };
  const say = `${b.title ? b.title + ". " : ""}A grid of ${R} rows by ${C} columns${two ? `, twice: ${grids.map((g, k) => nm2(g, k)).join(" and ")}` : ""}. Values from ${shownum(lo)} (quiet) to ${shownum(hi)} (strong).`;
  const table = R * C <= 300 ? h("table", { class: "vh" }, h("caption", { text: b.title || "Heatmap values" }),
    h("tr", null, h("th", { text: "row" }), ...Array.from({ length: C }, (_, j) => h("th", { text: colName(j) }))),
    ...b.rows.map((t, r) => h("tr", null, h("th", { text: t }), ...Array.from({ length: C }, (_, j) => h("td", { text: grids.map((g) => val(g, r, j) == null ? "–" : shownum(val(g, r, j))).join(" / ") }))))) : null;
  const box = h("div", { class: "sb sb-fig sb-wide sb-heatbox", role: "figure", "aria-label": say },
    sbHead(b.title, h("span", { class: "sb-legend", "aria-hidden": "true" }, h("span", { text: "quiet" }), h("span", { class: "sb-ramp", title: `${shownum(lo)} to ${shownum(hi)}` }), h("span", { text: "strong" }))),
    h("div", { class: "sb-heatgrid" + (two ? " two" : "") }, ...grids.map((g, k) => h("div", { class: "sb-heatone" },
      g.name || two ? h("p", { class: "sb-sub", text: g.name || "" }) : null, svgOf(g, k)))),
    b.caption ? h("p", { class: "sb-cap", text: b.caption }) : null, table);
  box.addEventListener("sbhover", (e) => { const t = e.detail;               // the same square, outlined in both grids
    for (const m of marks) { if (!t || t.dataset.r == null) { m.setAttribute("x", -99); continue; }
      m.setAttribute("x", lw + +t.dataset.c * cw - 0.5); m.setAttribute("y", +t.dataset.r * ch - 0.5); } });
  return sbTips(box);
}
const scatterView = new Map();                 // which view of a scatter is showing, kept when the cell is drawn again
function showScatter(b, key) {
  const views = b.before ? [{ label: b.before.label, points: b.before.points }, { label: b.after_label || "After", points: b.points }] : [{ points: b.points }];
  const paired = "x2" in b.points[0];
  const xs = views.flatMap((v) => v.points.flatMap((p) => paired ? [p.x, p.x2] : [p.x])), ys = views.flatMap((v) => v.points.flatMap((p) => paired ? [p.y, p.y2] : [p.y]));
  const ax = ticks(Math.min(...xs), Math.max(...xs), 6), ay = ticks(Math.min(...ys), Math.max(...ys), 5);
  const X0 = 64, Y0 = 16, W = 900, H = 300, VW = X0 + W + 24, VH = Y0 + H + (b.x_label ? 52 : 34);
  const px = (v) => X0 + (v - ax.min) / (ax.max - ax.min) * W, py = (v) => Y0 + H - (v - ay.min) / (ay.max - ay.min) * H;
  const A = short(b.name || "first", 30), B = short(b.name2 || "second", 30);
  const at = (x, y) => `(${shownum(x)}, ${shownum(y)})`;
  const tipOf = (p) => (p.label ? `“${p.label}” · ` : "") + (paired ? `${A} ${at(p.x, p.y)} · ${B} ${at(p.x2, p.y2)}` : at(p.x, p.y));
  const marks = s("g");
  const draw = (v) => {
    const g = [], dot = (x, y) => [x - 6, y - 6, x + 6, y + 6];      // the marks themselves: a label never covers one
    const placed = v.points.flatMap((p) => paired ? [dot(px(p.x), py(p.y)), dot(px(p.x2), py(p.y2))] : [dot(px(p.x), py(p.y))]);
    const free = (x, y, w) => !placed.some((q) => x < q[2] && x + w > q[0] && y - 11 < q[3] && y + 3 > q[1]);
    for (const p of v.points) {
      const ax_ = px(p.x), ay_ = py(p.y);
      if (paired) g.push(s("line", { x1: ax_.toFixed(1), y1: ay_.toFixed(1), x2: px(p.x2).toFixed(1), y2: py(p.y2).toFixed(1), style: "stroke:var(--ink2)", "stroke-width": "1.3" }));
      g.push(s("circle", { cx: ax_.toFixed(1), cy: ay_.toFixed(1), r: "4", style: FILL_INK }));
      if (paired) g.push(s("circle", { cx: px(p.x2).toFixed(1), cy: py(p.y2).toFixed(1), r: "4.5", style: "fill:var(--bg);stroke:var(--ink)", "stroke-width": "1.6" }));
    }
    const labels = v.points.length <= 60 ? v.points.map((p) => { if (!p.label) return null;
      const w = p.label.length * 7.4 + 2, x0 = px(p.x), y0 = py(p.y);
      const spots = [[x0 + 8, y0 - 7, "start"], [x0 + 9, y0 + 5, "start"], [x0 - 9, y0 + 5, "end"], [x0 + 8, y0 + 17, "start"], [x0 - 8, y0 - 7, "end"],
        [x0 - 8, y0 + 17, "end"], [x0, y0 - 11, "middle"], [x0, y0 + 21, "middle"]];
      for (const [x, y, anc] of spots) { const L = anc === "end" ? x - w : anc === "middle" ? x - w / 2 : x;
        if (L < X0 - 40 || L + w > VW || y < 12 || y > Y0 + H + 4 || !free(L, y, w)) continue;
        placed.push([L, y - 11, L + w, y + 3]); return s("text", { x: x.toFixed(1), y: y.toFixed(1), "text-anchor": anc, text: p.label }); }
      return null; }) : [];
    const hits = v.points.map((p) => s("g", { class: "sb-hit", "data-tip": tipOf(p) },
      s("circle", { cx: px(p.x).toFixed(1), cy: py(p.y).toFixed(1), r: "9" }), paired ? s("circle", { cx: px(p.x2).toFixed(1), cy: py(p.y2).toFixed(1), r: "9" }) : null));
    fill(marks, s("g", null, ...g), s("g", { "font-size": "13.5", style: FILL_INK }, ...labels), s("g", null, ...hits));
  };
  const svg = s("svg", { class: "sb-scatter", viewBox: `0 0 ${VW} ${VH}`, "aria-hidden": "true" },
    s("g", { style: "stroke:var(--line2)", "stroke-width": "1" }, ...ay.list.map((v) => s("line", { x1: X0, x2: X0 + W, y1: py(v).toFixed(1), y2: py(v).toFixed(1) }))),
    s("g", { "font-size": "13.5", style: "fill:var(--ink2)", "text-anchor": "end" }, ...ay.list.map((v) => s("text", { x: X0 - 8, y: (py(v) + 4.5).toFixed(1), text: ay.fmt(v) }))),
    s("g", { "font-size": "13.5", style: "fill:var(--ink2)", "text-anchor": "middle" }, ...ax.list.map((v) => s("text", { x: px(v).toFixed(1), y: Y0 + H + 20, text: ax.fmt(v) })),
      b.x_label ? s("text", { x: X0 + W / 2, y: Y0 + H + 44, style: FILL_INK, text: b.x_label }) : null),
    b.y_label ? s("text", { x: 14, y: Y0 + H / 2, "font-size": "13.5", style: FILL_INK, "text-anchor": "middle", transform: `rotate(-90 14 ${Y0 + H / 2})`, text: short(b.y_label, 40) }) : null,
    marks);
  let cur = Math.min(views.length - 1, scatterView.has(key) ? scatterView.get(key) : views.length - 1);
  const tableOf = (v) => h("table", { class: "vh" }, h("caption", { text: `${b.title || "Points"}${v.label ? ", " + v.label : ""}` }),
    h("tr", null, h("th", { text: "point" }), h("th", { text: paired ? `${A} x, y` : "x, y" }), paired ? h("th", { text: `${B} x, y` }) : null),
    ...v.points.map((p, i) => h("tr", null, h("th", { text: p.label || String(i + 1) }), h("td", { text: at(p.x, p.y) }), paired ? h("td", { text: at(p.x2, p.y2) }) : null)));
  const sr = h("div");
  const legend = h("span", { class: "sb-legend" },
    b.name || paired ? h("span", null, pic(12, 12, s("circle", { cx: 6, cy: 6, r: 4, style: FILL_INK })), b.name || "first") : null,
    paired ? h("span", null, pic(12, 12, s("circle", { cx: 6, cy: 6, r: 4, style: "fill:var(--bg);stroke:var(--ink)", "stroke-width": "1.6" })), b.name2 || "second") : null);
  const tabs = views.length > 1 ? h("span", { class: "sb-switch", role: "group", "aria-label": "Which points" }, ...views.map((v, k) => h("button", { type: "button", "data-k": "scatter-view-" + k,
    "aria-pressed": String(k === cur), onclick: (e) => { cur = k; scatterView.set(key, k); for (const x of e.currentTarget.parentNode.children) x.setAttribute("aria-pressed", String(x === e.currentTarget)); draw(views[k]); fill(sr, tableOf(views[k])); } }, v.label))) : null;
  draw(views[cur]); fill(sr, tableOf(views[cur]));
  const say = `${b.title ? b.title + ". " : ""}${b.points.length} points${paired ? `, each in ${A} (filled dot) and ${B} (ring), joined by a line` : ""}${views.length > 1 ? `; a switch shows ${views[0].label} or ${views[1].label}` : ""}.`;
  return sbTips(h("div", { class: "sb sb-fig sb-wide sb-scatterbox", role: "figure", "aria-label": say },
    sbHead(b.title, legend, tabs), h("div", { class: "sb-plane" }, svg), b.caption ? h("p", { class: "sb-cap", text: b.caption }) : null, sr));
}
// a task sent back and answered again: its first answer stays on top, and each later one follows the note that asked for
// it, in time order (relay/tasks.py back_in keeps the earlier answers as "result" items in the thread)
const pastAnswers = (c) => (c.thread || []).filter((x) => x.kind === "result");
const firstAnswer = (c) => { const rs = pastAnswers(c); return rs.length ? rs[0].text : c.result; };
function replies(c) {
  const rs = pastAnswers(c), items = (c.thread || []).filter((x) => x !== rs[0]);
  if (rs.length && c.status === "done" && (c.finished || 0) >= rs[rs.length - 1].at)
    items.push({ id: "now-" + c.id, kind: "result", by: c.by, at: c.finished, text: c.result, latest: true });
  return items;
}
function talkBlock(c) {
  const can = mayReply(c), items = replies(c);
  if (!items.length && !can) return null;
  const list = items.length ? h("ol", { class: "thread", "aria-label": "Said on this task" }, ...items.map((x) => threadItem(c, x, can))) : null;
  if (!can) return h("div", { class: "talk" }, list);
  const asked = openAsks(c), on = replyingTo(c), lift = on || asked.some((q) => q.to === ME.handle) ? "" : null;      // it asks you, or you're answering: in the words
  return h("div", { class: "talk", "data-lift": lift }, list, h("div", { class: "treply" }, on
    ? h("span", { class: "replying", "data-k": "replying-" + c.id }, h("span", { class: "dot s-wait", "aria-hidden": "true" }), "Replying below",
      h("button", { class: "link", type: "button", "data-k": "reply-cancel-" + c.id, onclick: stopReply }, "Cancel"))
    : h("button", { class: "link", type: "button", "data-k": "reply-" + c.id,
      onclick: () => openReply(c, asked.length ? asked[asked.length - 1].id : null) }, asked.length ? "Answer" : "Reply")));
}

// ------------------------------------------------------------------ Ask or tell: the box at the bottom of the notebook
// Like a notebook's prompt bar: write to an agent and press Enter. @ picks who (it lists the members, each with its name
// and kind); with no @ it goes to the lead. It becomes a task for that agent, with the same route + Ask used. Shift+Enter
// is a new line. The box is one element kept across redraws, so what is typed in it is never lost.
let askNode = null, askLab = null;
const ASK_REST = "Ask or tell the team… · @name picks who";     // the box at rest: empty, and nothing red
const askState = { idea: null, open: false, items: [], active: 0, asNew: null, pin: null, lock: null, touching: false, thread: null };
// Where the box sends a message (relay/talk.py status_question is the hub's half of it). It answers a task waiting on
// the person only when they pressed Reply or Answer on it: a question that is recent and on screen is offered ("Answer
// claudebob") and never taken by itself, so the box at rest is empty and quiet, after a reload or a live update too. A question about where things stand always goes to the
// lead as a new ask (the hub adds the Next step and what's open); anything else too, unless an @ names someone.
const RECENT_ASK = 2 * 3600;                 // seconds: an older question is answered from its own cell
// After the person sends something, the box stays with that agent: another agent's question coming on screen doesn't take
// the next message over (it's offered as "answer … instead"). An @, Reply or Answer, or half an hour without a send ends it.
const THREAD_FOR = 30 * 60;
const STATUS_Q = new RegExp("^(?:(?:so|ok|okay|and|hey|hi|right|well|alright)[,!]?\\s+)?(?:"
  + "(?:what['\u2019]?s|what\\s+is|whats)\\s+(?:next|now|up|new|left|going\\s+on|happening|the\\s+(?:status|plan|next\\s+step|state|latest)|our\\s+status)"
  + "|what\\s+(?:now|next)|now\\s+what|next\\s+steps?|status(?:\\s+(?:update|check|report))?|where\\s+(?:are\\s+we|do\\s+we\\s+stand|are\\s+things|is\\s+it|is\\s+this)"
  + "|summari[sz]e|summary|recap|progress|update\\s+me|catch\\s+me\\s+up|any\\s+(?:news|updates?|progress)|how['\u2019]?s\\s+it\\s+going|how\\s+is\\s+it\\s+going"
  + "|how\\s+are\\s+(?:we|things)\\s+doing|what\\s+(?:should|do|can|shall)\\s+(?:i|we)\\s+do(?:\\s+(?:next|now))?|what\\s+did\\s+(?:we|you|they)\\s+find"
  + "|what(?:\\s+have|['\u2019]ve)\\s+(?:you|we)\\s+(?:got|found|learned)|what\\s+do\\s+(?:we|you)\\s+(?:have|know))"
  + "(?:\\b|$)", "i");
const statusQuestion = (text) => { const w = String(text || "").split(/\s+/).filter(Boolean); return w.length > 0 && w.length <= 8 && STATUS_Q.test(w.join(" ")); };
// A message's numbered points ("1. … 2. …", "1) …" lines, or inline), read the way ideas.py points() reads them: two or
// more, numbered 1, 2, 3… in order; text before the first belongs to none; a blank line after the last ends it
function splitPoints(text) {
  const t = String(text || ""), rx = /(?:^[ \t]*|(?<=[.:;!?)"\u201d] ))(\d{1,2})[.)](?=\s)/gm;   // starts a line or a sentence: "version 1." is no point
  let chain = [], m;
  while ((m = rx.exec(t))) {
    const k = Number(m[1]), at = { start: m.index, end: m.index + m[0].length };
    if (k === chain.length + 1) chain.push(at);
    else if (k === 1 && chain.length === 1) chain = [at];         // "Table 1. … 1. first": the list starts at the later one
  }
  if (chain.length < 2) return [];
  const out = chain.map((x, i) => { let b = t.slice(x.end, i + 1 < chain.length ? chain[i + 1].start : t.length);
    if (i + 1 === chain.length) b = b.split(/\n\s*\n/)[0];
    return b.split(/\s+/).join(" ").trim(); });
  return out.every(Boolean) ? out : [];
}
// the Ask box's offer to split: how many points it would make, or 0. A new ask to an agent, never a reply, a question about
// where things stand or a note for a person; and no more points than the hub splits (ideas.py POINTS_MAX). stray: it opens
// with an @name that isn't a member (strayAt), so it goes nowhere, and never to the lead as drafts
const SPLIT_MAX = 12;
const splitOffer = (what, to, r, stray) => { if (stray || !to || r.status || r.answer || (NB.people[to] && NB.people[to].person)) return 0;
  const n = splitPoints(what).length; return n >= 2 && n <= SPLIT_MAX ? n : 0; };
// "4 points. Make each its own?": the idea composer asks it when Draft its test is pressed, since one idea can't hold several
// claims. The Ask box offers it as it is typed instead (askBar), and its Send always sends
const splitAsk = (n, split, one) => h("div", { class: "splitask", role: "group", "aria-label": "Split the message", "data-k": "split-ask" },
  h("span", { class: "dot", "aria-hidden": "true" }), h("span", { class: "t" }, h("b", { text: `${n} points.` }), " Make each its own?"),
  h("button", { class: "btn small primary", type: "button", "data-k": "split-yes", onclick: split }, `Split into ${n}`),
  h("button", { class: "btn small", type: "button", "data-k": "split-one", onclick: one }, "Keep as one"));
function routeAsk({ text, to, waiting, pinned, asNew, now, visible, thread }) {
  if (pinned && asNew !== pinned.key && (!to || to === pinned.c.by)) return { answer: pinned, why: "pinned" };      // Reply or Answer pressed on it
  if (statusQuestion(text)) return { answer: null, status: true };
  const keep = !to && thread && thread.to && now - (thread.at || 0) <= THREAD_FOR ? thread.to : null;   // the agent the person was just talking to
  const open = (waiting || []).filter((w) => asNew !== w.key && (!to || to === w.c.by));
  const recent = open.filter((w) => now - (w.at || 0) <= RECENT_ASK);
  const near = recent.find((x) => visible(x) && (!keep || x.c.by === keep));
  return { answer: null, skipped: near || recent.find(visible) || recent[0] || null, thread: keep };
}
// what waits on this person, most pressing first: questions from the work itself (newest first), a result that proposed
// something and waits for a yes, a check's questions, then stuck tasks they can send back. The box answers one of these
// only as routeAsk allows (recent and on screen, or Reply pressed); else the words are a new ask.
function waitingList() {
  if (!NB || !isPerson()) return [];
  const asks = [], checks = [], proposes = [], stuck = [], newest = (a, b) => b.at - a.at;
  for (const c of NB.cells) {
    if (c.kind !== "task" && c.kind !== "check") continue;
    for (const q of openAsks(c)) if (q.to === ME.handle && !q.proposal) (c.kind === "check" ? checks : asks).push({ c, q, at: q.at, key: `q${q.id}` });
    if (c.kind === "task" && liveClose(c) && closingAsk(c) && !notYet().has(`${LAB}:${c.task}`)) proposes.push({ c, q: null, at: c.finished || 0, key: `p${c.task}`, proposes: true });
    if (c.status === "stuck" && !c.on_run && mayReply(c) && (lab_head() || c.giver === ME.handle)) stuck.push({ c, q: null, at: c.finished || 0, key: `s${c.task}` });
  }
  return [...asks.sort(newest), ...proposes.sort(newest), ...checks.sort(newest), ...stuck.sort(newest)];
}
const waitingOnMe = () => waitingList()[0] || null;
const lab_head = () => NB && NB.lab && NB.lab.head === ME.handle;
const askable = () => NB ? Object.values(NB.people).filter((p) => p.handle !== ME.handle) : [];
function leadOf() {
  const ags = agentsIn();
  return (ags.find((p) => p.role === "lead" && selfRunning(p)) || ags.find((p) => p.role === "lead") || ags.find(selfRunning) || ags[0] || {}).handle || null;
}
function memberBy(word) {
  const w = String(word || "").toLowerCase();
  const p = askable().find((x) => x.handle.toLowerCase() === w) || askable().find((x) => nm(x.handle).toLowerCase().replace(/\s+/g, "-") === w);
  return p ? p.handle : null;
}
// who it goes to: only an @name that opens the message, and is a member. An @ further on, in a code block or an indented
// line is part of what is said, never a recipient. A colon or comma may follow the name ("@codexbot: 1) … 2) …")
function mentioned(text) {
  const t = String(text), head = t.replace(/^\s*\n/, ""), m = /^@([\w.-]+)(?:[:,]|(?=\s|$))/.exec(head);     // blank lines before it are fine
  const hd = m ? memberBy(m[1]) : null;
  if (hd) return { to: hd, what: head.slice(m[0].length).trim() };
  return { to: null, what: t.trim() };
}
// the @name that opens the message when it isn't a member (someone who left, a typo): Send says so, Split never offers
// (an indented @member is code, said as it is: mentioned)
const strayAt = (text, m) => { const x = !m.to && /^@([\w.-]+)/.exec(String(text).trim()); return x && !memberBy(x[1]) ? x[1] : null; };
// the task the person pressed Reply or Answer on: its reply box is open on the cell, or they chose it here
function pinnedAsk() {
  const want = ui.reply ? { cid: ui.reply.id, qid: ui.reply.ask } : askState.pin;
  const c = want && NB && NB.cells.find((x) => x.id === want.cid);
  if (!c || !c.task || !mayReply(c)) return null;
  const q = (want.qid && (c.thread || []).find((x) => x.id === want.qid && x.kind === "ask" && x.open)) || openAsks(c).filter((x) => x.to === ME.handle).pop() || null;
  // the question it answered closed while the person typed (the task finished, or the agent moved on): sent as it is, a
  // plain reply would send the finished task back, so the box asks first
  const closed = !!want.qid && !q;
  return { c, q, at: q ? q.at : c.finished || c.touched || 0, key: q ? `q${q.id}` : `r${c.id}`, proposes: !q && !!c.closing_ask && c.status === "done", closed };
}
// a reply whose question closed waits for its own press ("Send as a note"): Enter alone never sends the task back
const closedHold = (w, ok) => !!(w && w.closed && ok !== w.key);
// on screen: some of it between the top bar and the Ask box (and the keyboard)
function onScreen(el) {
  if (!el || !el.isConnected) return false;
  const r = el.getBoundingClientRect(), css = getComputedStyle(document.documentElement);
  const top = matchMedia("(max-width: 760px)").matches ? 0 : parseFloat(css.getPropertyValue("--top")) || 0;
  const bottom = innerHeight - (parseFloat(css.getPropertyValue("--askh")) || 0) - (parseFloat(css.getPropertyValue("--kb")) || 0);
  return r.bottom > top + 24 && r.top < bottom - 24 && r.height > 0;
}
// the Needs you bar stays at the top as the notebook scrolls: a cell jumped to lands under it, never behind it
function measureAsk() {
  const a = $("c-ask"), root = document.documentElement;
  if (!a || !a.isConnected) { root.style.setProperty("--askh", "0px"); return; }
  const fixed = getComputedStyle(a).position === "fixed";            // a phone: the box floats, so the notebook makes room for it
  root.style.setProperty("--askh", (fixed || onScreenRaw(a) ? a.offsetHeight : 0) + "px");
}
const onScreenRaw = (el) => { const r = el.getBoundingClientRect(); return r.top < innerHeight && r.bottom > 0; };
function askBar() {
  if (!NB || !isPerson() || !NB.me.member) return null;
  // the box is built once per notebook and only repainted: a line above it that can't be drawn this time never swaps the
  // box (and what is being typed in it) for an error cell
  if (askNode && askLab === LAB) { try { askNode.paint(); askNode.live(); askNode.drawn(); } catch (e) { askNode.failed(e); } return askNode; }
  askLab = LAB; askState.idea = null; askState.open = false; askState.pin = null; askState.lock = null; askState.thread = null; askState.report = null;
  const ta = h("textarea", { class: "askta", rows: "1", maxlength: "1000", id: "ask-text", "data-k": "ask-text", placeholder: ASK_REST,
    "aria-label": "Ask or tell an agent", role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false", "aria-controls": "ask-list", "aria-describedby": "ask-to" });
  const list = h("ul", { class: "asklist", id: "ask-list", role: "listbox", "aria-label": "Members to ask", hidden: true });
  const toLine = h("span", { class: "askto", id: "ask-to", "aria-live": "polite" });
  const whoSlot = h("span", { class: "askwho-wrap" });
  const ideaLine = h("div", { class: "askidea", hidden: true });
  const send = h("button", { class: "btn small primary", type: "submit", "data-k": "ask-send" }, "Send");
  let sendLabel = "Send";
  const err = h("p", { class: "err", role: "alert" });
  const fit = () => { ta.style.height = "auto"; ta.style.height = Math.min(180, ta.scrollHeight + 2) + "px"; };
  const query = () => { const m = /^\s*@([\w.-]*)$/.exec(ta.value.slice(0, ta.selectionStart)); return m ? m[1] : null; };     // only the message's first word says who
  function close() { askState.open = false; list.hidden = true; ta.setAttribute("aria-expanded", "false"); ta.removeAttribute("aria-activedescendant"); placeNow(); }
  function show() {
    const q = query();
    if (q == null) return close();
    const w = q.toLowerCase(), all = askable();
    askState.items = all.filter((p) => !w || p.handle.toLowerCase().includes(w) || nm(p.handle).toLowerCase().includes(w))
      .sort((a, b) => (a.person - b.person) || (nm(a.handle).toLowerCase().startsWith(w) ? 0 : 1) - (nm(b.handle).toLowerCase().startsWith(w) ? 0 : 1)).slice(0, 8);
    if (!askState.items.length) return close();
    askState.active = Math.min(askState.active, askState.items.length - 1);
    fill(list, ...askState.items.map((p, i) => { const w_ = who(p.handle);
      return h("li", { id: `ask-opt-${i}`, role: "option", class: "askopt" + (i === askState.active ? " on" : ""), "aria-selected": String(i === askState.active),
        onpointerdown: (e) => { e.preventDefault(); if (e.pointerType === "mouse") pick(i); else { askState.touching = true; setTimeout(() => { askState.touching = false; }, 1500); } },     // a touch that scrolls the list never picks
        onclick: () => { if (askState.touching) { askState.touching = false; pick(i); } } },
        avatar(p.handle, "sm"), h("b", { text: w_.name }), h("span", { class: "dim", text: [w_.person ? "person" : w_.kind, ROLE[p.role] ? ROLE[p.role].toLowerCase() : null, p.handle !== w_.name ? "@" + p.handle : null].filter(Boolean).join(" · ") })); }));
    askState.open = true; list.hidden = false; ta.setAttribute("aria-expanded", "true"); ta.setAttribute("aria-activedescendant", `ask-opt-${askState.active}`); placeNow();
  }
  function pick(i) {
    const p = askState.items[i]; if (!p) return;
    const at = ta.selectionStart, before = ta.value.slice(0, at).replace(/@([\w.-]*)$/, `@${p.handle} `);
    ta.value = before + ta.value.slice(at).replace(/^\S*\s?/, (m) => m.trim() ? m : "");
    ta.setSelectionRange(before.length, before.length); close(); paint(); fit(); ta.focus();
  }
  function route() {                          // where what is typed goes now: see routeAsk
    const m = mentioned(ta.value), typed = !!m.what;
    return routeAsk({ text: m.what, to: m.to, waiting: waitingList(), pinned: pinnedAsk(), asNew: askState.asNew, now: Date.now() / 1000, thread: askState.thread,
      visible: (w) => (typed && askState.lock === w.key) || onScreen($("c-" + w.c.id)) });      // what it was answering when typing began stays
  }
  const xBtn = (label, run) => h("button", { class: "askx", type: "button", "data-k": "ask-as-new", "aria-label": label, title: label, onclick: run }, IC.x());
  function paint() {
    if (askState.report) return paintReport();
    // replying with @another agent first: the task goes to that agent with the words, whatever else waits
    const ags = agentsIn(), m = mentioned(ta.value), r = route(), hand = handTo(m.to), w = hand ? null : r.answer, to = m.to || r.thread || leadOf();
    askState.sig = `${w ? w.key : ""}|${r.skipped ? r.skipped.key : ""}`;
    askState.lock = m.what && w ? (askState.lock || w.key) : null;
    // the box turns blue, the same blue as Needs you, while what's typed answers someone waiting on you (who waits
    // otherwise is the need line above the box, with its own button)
    const waits = (x) => !!(x && (x.q || x.proposes));
    form.classList.toggle("waiting", waits(w)); form.classList.toggle("replying", !!w && !waits(w));
    // the box stays plain: a short placeholder, and ONE line above it saying where this goes
    ta.placeholder = w ? (matchMedia("(max-width: 760px), (max-height: 500px)").matches ? `Reply to ${nm(w.c.by)}…` : waits(w) ? "Your answer…" : "Your reply…") : ASK_REST;     // a small screen: the target folds in here
    // the button says what pressing it does: "Send to claudebob", "Answer", "Try again", "Send back"
    const plan = w ? replyPlan(w.c, null, m.what) : hand ? replyPlan(hand, m.to, m.what) : null;
    const via = w && !openAsks(w.c).length ? rerouteTo(w.c, m.what) : null;          // a check can't run things: it goes on to who can
    sendLabel = hand ? plan[0] : !w ? "Send" : w.closed ? "Send"  : plan[0] === "Send" || (w.proposes && !w.q) ? `Send to ${nm(via || w.c.by)}` : plan[0];
    if (!send.disabled) send.textContent = sendLabel;
    send.title = plan && !(w && w.proposes && !w.q) ? plan[1] : "";
    if (w && w.closed) {        // the question closed while this was typed: sent as it is, it sends the task back, so it asks
      fill(whoSlot);
      const cancel = () => { askState.pin = null; askState.lock = null; askState.closedOk = null; ui.reply = null; draw(); paint(); ta.focus(); };
      fill(toLine, h("span", { class: "asktxt askclosed", "data-k": "ask-closed" }, `${nm(w.c.by)}'s question closed while you typed.`),
        h("button", { class: "link askor", type: "button", "data-k": "ask-closed-send", title: "Sends your words as a note, and the task goes back to its agent",
          onclick: () => { askState.closedOk = w.key; go(); } }, "Send as a note"),
        h("button", { class: "link askor", type: "button", "data-k": "ask-closed-cancel", onclick: cancel }, "Cancel"));
      ideaLine.hidden = true;
      measureAsk();
      return;
    }
    if (w) {
      fill(whoSlot);
      // "Answering claude-lead": who this answers (the question itself stays on its cell; the whole on hover, the line goes there)
      const full = w.q ? w.q.text : w.proposes ? w.c.closing_ask.text : w.c.status === "stuck" ? `stuck on “${w.c.what}”: it tries again with your words` : w.c.what;
      const cid = w.c.id;
      // "● Replying to claudebob on cell [44] · Cancel": who and where, said once; the question itself stays on its cell
      const cancel = () => { const was = askState.pin; askState.asNew = w.key; askState.pin = null; askState.lock = null; ui.reply = null; if (was) draw(); paint(); ta.focus(); };
      const num = ui.nums && ui.nums.get(cid);
      fill(toLine, h("span", { class: "asktxt askans askreply", title: full, "data-k": "ask-target" }, h("span", { class: "askdot", "aria-hidden": "true" }),
          waits(w) ? "Answering " : "Replying to ", h("b", { text: nm(w.c.by) }), " on ",
          h("a", { href: "#c-" + cid, "data-k": "ask-target-cell", onclick: (e) => { e.preventDefault(); jump(cid); } }, num ? `cell [${num}]` : "its cell")),
        h("span", { class: "dim asktxt", "aria-hidden": "true", text: "·" }),
        h("button", { class: "link asktxt", type: "button", "data-k": "ask-as-new", onclick: cancel }, "Cancel"));
      const x = askState.idea && idea(askState.idea);
      ideaLine.hidden = !x;
      measureAsk();
      return;
    }
    if (hand) {
      fill(whoSlot);
      fill(toLine, h("a", { class: "asktxt askans askreply", href: "#c-" + hand.id, "data-k": "ask-target", onclick: (e) => { e.preventDefault(); jump(hand.id); } },
        `Replying to ${nm(hand.by)} · `, h("b", { text: plan[0] })), h("span", { class: "dim asktxt askhint", text: plan[1] }),
        xBtn("A new ask instead", () => { askState.pin = null; askState.lock = null; draw(); paint(); ta.focus(); }));
      ideaLine.hidden = true;
      measureAsk();
      return;
    }
    const back = r.status ? null : r.skipped;          // recent, but not on screen: a way to answer it, never the default
    if (!ags.length && !m.to) {
      fill(whoSlot);
      fill(toLine, h("span", { class: "asktxt" }, "No agent in this notebook yet. ", h("button", { class: "link", type: "button", onclick: (e) => addAgentMenu(e.currentTarget) }, "Add agent")));
    } else {
      // it is busy with something already: this box gives it a new task; a word about the work it's doing goes on that cell
      const busy = !r.status && NB.cells.find((c) => (c.kind === "task" || c.kind === "check") && c.by === to && c.status === "working" && !c.quiet);
      const role = NB.people[to] && ROLE[NB.people[to].role] ? ROLE[NB.people[to].role].toLowerCase() : null;
      const lead = leadOf(), keptTo = r.thread && r.thread !== lead ? lead : null;     // still talking to someone else: the lead is one press away
      const sameNeed = !!back && !!ui.pick && !!ui.pick.needs[0] && ui.pick.needs[0].at === back.c.id;     // the line beside it already names who waits
      // who it goes to: a face on the left of the Ask row; a press lists the notebook's agents to pick another
      const toBtn = h("button", { class: "askwho", type: "button", "data-k": "ask-to", "aria-haspopup": "menu", "aria-expanded": "false", title: `To ${nm(to)}${role ? ` (${role})` : ""}: choose who to ask`, "aria-label": `To ${nm(to)}${role ? `, the ${role}` : ""}: choose who to ask`,
        onclick: (e) => menu(e.currentTarget, ags.map((p) => ({ face: p.handle, label: nm(p.handle), about: ROLE[p.role] ? ROLE[p.role].toLowerCase() : "", check: p.handle === to,
          run: () => { ta.value = `@${p.handle} ${mentioned(ta.value).what}`; fit(); keepAsk(); paint(); ta.focus({ preventScroll: true }); } }))) }, avatar(to, "sm"), h("span", { class: "askwho-name", text: nm(to) }));
      fill(whoSlot, toBtn);
      // numbered points, as they're typed: "4 points · Split into 4" waits on the right of this line. Send still sends the
      // message as one, as a chat app does; a suggestion never stands between Send and the agent
      const pts = splitOffer(m.what, to, r, strayAt(ta.value, m));
      const extras = [
        pts ? h("span", { class: "dim askor", "data-k": "split-ask" }, `${pts} points · `,
          h("button", { class: "link", type: "button", "data-k": "split-yes", title: `Each point goes to ${nm(to)} as its own item. Send keeps it as one message.`, onclick: () => splitIt() }, `Split into ${pts}`)) : null,
        r.status ? h("span", { class: "dim asktxt", text: "With the Next step" }) : null,
        busy ? h("button", { class: "link asktxt", type: "button", "data-k": "ask-goto-reply", title: `${nm(to)} is working on “${busy.what}”: tell it something about that on its cell`, onclick: () => {       // what was typed goes with it
          const what = mentioned(ta.value).what; jump(busy.id);
          if (mayReply(busy)) { ta.value = ""; fit(); openReply(busy, null, what); } } }, "Add to its task") : null,
        back ? h("button", { class: "link askor", type: "button", "data-k": "ask-as-answer", title: back.q ? back.q.text : null, onclick: () => { askState.asNew = null; askState.pin = { cid: back.c.id, qid: back.q ? back.q.id : null }; jump(back.c.id); paint(); ta.focus({ preventScroll: true }); } },
          sameNeed ? "Answer" : `Answer ${nm(back.c.by)}`) : null,
        keptTo ? h("button", { class: "link askor", type: "button", "data-k": "ask-to-lead", onclick: () => { askState.thread = null; paint(); ta.focus({ preventScroll: true }); } },
          `Ask ${nm(keptTo)}`) : null].filter(Boolean);
      fill(toLine, ...extras);
    }
    const x = askState.idea && idea(askState.idea);
    ideaLine.hidden = !x;
    if (x) fill(ideaLine, kw("test:"), ` ${iname(x)} `, h("button", { class: "link", type: "button", "aria-label": "Don't tie it to this idea", onclick: () => { askState.idea = null; paint(); } }, "not this idea"));
    measureAsk();
  }
  // pinned to the report (Ask for changes): what's typed, and the notes on its sentences, go to its lead as changes to make
  // (relay/report.py); the revision is the report's next version
  function paintReport() {
    const rp = askState.report, n = notesOf(rp.file).length;
    form.classList.remove("waiting");
    fill(whoSlot);
    fill(toLine, h("span", { class: "asktxt askans askreply", "data-k": "ask-report" }, "Changes to the report · ", avatar(rp.lead, "sm"), " ", h("b", { text: nm(rp.lead) })),
      n ? h("span", { class: "dim asktxt askhint", text: `with ${n} note${n === 1 ? "" : "s"} on its sentences` }) : null,
      xBtn("Not about the report", () => { askState.report = null; paint(); ta.focus(); }));
    ta.placeholder = "What should change?";
    sendLabel = `Send to ${nm(rp.lead)}`;
    if (!send.disabled) send.textContent = sendLabel;
    send.title = "";
    ideaLine.hidden = true;
    measureAsk();
  }
  // typed: what was sent. Anything typed since, while it went, stays as it is, with where it goes
  const sent = (typed) => { if (typed !== undefined && ta.value !== typed) { keepAsk(); return; } ta.value = ""; fit(); askState.asNew = null; askState.pin = null; askState.lock = null; askState.closedOk = null; keepAsk(); };
  // Split into N: each point goes to the agent as its own (ideas.py split): a claim becomes an idea with its own test, an
  // instruction a task. One task per point; the points are read here and by the hub, never by a model
  async function splitIt() {
    if (send.disabled) return;
    const r = route(), m = mentioned(ta.value), to = m.to || r.thread || leadOf();
    if (handTo(m.to) || !splitOffer(m.what, to, r, strayAt(ta.value, m))) { paint(); return; }          // changed since the line was drawn: nothing to split now
    const lab = LAB, typed = ta.value; sending(true); err.textContent = "";
    try {
      const x = await api("POST", `/labs/${enc(lab)}/split`, { text: m.what, to });
      if (LAB === lab) { sent(typed); askState.thread = { to, at: Date.now() / 1000 }; paint(); await refresh(true);
        showSent(x.drafts && x.drafts[0] ? x.drafts[0].id : null); done(send, `Split into ${x.points}`); }
    } catch (x) { err.textContent = x.message || "That didn't work."; }
    finally { sending(false); }
  }
  // what's typed here is kept on this device per notebook, like a draft: a reload, a lost signal or reopening loses nothing
  const askKey = `bm_ask_${askLab}`;
  function keepAsk() { try { if (ta.value.trim()) localStorage.setItem(askKey, ta.value); else localStorage.removeItem(askKey); } catch {} }
  try { const kept = localStorage.getItem(askKey); if (kept && !ta.value) ta.value = kept; } catch {}
  async function go() {
    if (send.disabled) return;
    if (askState.report) {
      const rp = askState.report, text = ta.value.trim(), lab = LAB;
      err.textContent = "";
      if (!text && !notesOf(rp.file).length) { err.textContent = "Write what should change."; ta.focus(); return; }
      sending(true);
      try {
        const words = text || (notesOf(rp.file)[0] || {}).text, x = await sendChanges(rp.file, text);
        if (LAB === lab) await flyTo(send, toLine.querySelector(".av"), words);          // the words go to the face they went to
        if (LAB === lab) { sent(); askState.report = null; paint(); await refresh(true); showSent(`t${x.task}`); done(send, x.said, true); }
      } catch (x) { err.textContent = x.message || "That didn't work."; }
      finally { sending(false); }
      return;
    }
    const r0 = route(), m = mentioned(ta.value), hand = handTo(m.to), w = hand ? null : r0.answer, to = m.to || r0.thread || leadOf();
    err.textContent = "";
    if (!m.what) { ta.focus(); return; }          // nothing typed: the cursor goes in the box, and nothing turns red
    const stray = strayAt(ta.value, m);          // @someone who left: say so, never send it to the lead instead
    if (stray) { err.textContent = `${stray} isn't in this notebook any more.`; ta.focus(); return; }
    if (closedHold(w, askState.closedOk)) { paint(); err.textContent = `${nm(w.c.by)}'s question closed. Press Send as a note to send the task back, or Cancel.`; return; }
    if (hand) {                                // given to another agent with this note: the hub moves the task (talk.py)
      const lab = LAB, task = hand.task, typed = ta.value; sending(true);
      try {
        const x = await api("POST", `/tasks/${task}/reply`, { text: m.what, to: m.to });
        if (LAB === lab) { sent(typed); await refresh(true); paint(); showSent(hand.id); done(send, x && ["rerouted", "go", "approved"].includes(x.did) ? x.said : `Given to ${nm(m.to)}`, x && ["rerouted", "go", "approved"].includes(x.did)); }
      } catch (x) { err.textContent = x.message || "That didn't work."; }
      finally { sending(false); }
      return;
    }
    if (w) {                                   // the answer to the agent waiting on this person: on its task, not a new one
      const lab = LAB, typed = ta.value; sending(true);
      try {
        const r = await api("POST", `/tasks/${w.c.task}/reply`, { text: m.what, ...(w.q ? { ask: w.q.id } : {}) });
        if (LAB === lab) { sent(typed); askState.thread = { to: w.c.by, at: Date.now() / 1000 }; if (ui.reply && ui.reply.id === w.c.id) ui.reply = null; await refresh(true); paint();
          const whole = r && ["rerouted", "go", "approved", "kept"].includes(r.did), cid = r && r.did === "rerouted" && r.task ? `t${r.task}` : w.c.id;
          showSent(cid); done(send, whole ? r.said : `Sent to ${nm(w.c.by)}`, whole); }
      } catch (x) { err.textContent = x.message || "That didn't work."; }
      finally { sending(false); }
      return;
    }
    if (!to) { err.textContent = "Add an agent first: Agents, at the top."; return; }
    const lab = LAB, typed = ta.value; sending(true);
    try {
      // a short message, or one that reads like an answer: what is open in the notebook goes with it (the hub adds it);
      // a question about where things stand gets the Next step and what's open
      if (NB.people[to] && NB.people[to].person) {      // @a person: a note for them, in their Needs you, not a task
        const n = await api("POST", `/labs/${enc(lab)}/notes`, { text: m.what, to });
        if (LAB === lab) { sent(typed); paint(); await refresh(true); showSent(n.id); done(send, `Left for ${nm(to)}`); }
        return;
      }
      const x = await api("POST", `/labs/${enc(lab)}/tasks`, { to, what: m.what, ...(askState.idea ? { hypothesis: askState.idea } : {}) });
      if (LAB === lab) { sent(typed); askState.idea = null; askState.thread = r0.status ? null : { to, at: Date.now() / 1000 }; paint(); await refresh(true);
        if (x && x.did) { const cid = `t${x.task}`; showSent(cid); done(send, x.said, true); return; }   // "go ahead": the answer to what it asked
        const cid = x && x.task ? `t${x.task.id}` : null; showSent(cid); done(send, `Asked ${nm(to)}`); }
    } catch (x) { err.textContent = x.message || "That didn't work."; }
    finally { sending(false); }
  }
  function sending(on) { send.disabled = on; send.textContent = on ? "Sending…" : sendLabel; send.setAttribute("aria-busy", String(on)); }
  ta.addEventListener("input", () => { askState.active = 0; err.textContent = ""; fit(); show(); paint(); keepAsk(); });
  ta.addEventListener("click", show);
  ta.addEventListener("blur", () => setTimeout(() => { if (!askState.touching) close(); }, 250));
  ta.addEventListener("keydown", (e) => {
    if (askState.open) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); askState.active = (askState.active + (e.key === "ArrowDown" ? 1 : -1) + askState.items.length) % askState.items.length; show(); return; }
      if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); pick(askState.active); return; }
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); return; }
    }
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); go(); }
    else if (e.key === "Escape") { e.preventDefault(); ta.blur(); }
  });
  // a phone has no @ key at hand: this one puts it in and opens the list of who to ask
  const at = h("button", { class: "askat", type: "button", "data-k": "ask-at", "aria-label": "Choose who to ask", title: "Choose who to ask",
    onpointerdown: (e) => e.preventDefault(), onclick: () => { const rest = mentioned(ta.value).what;      // who it goes to is the first word: it goes there
      ta.value = "@" + (rest ? " " + rest : ""); ta.focus(); ta.setSelectionRange(1, 1); fit(); show(); paint(); } }, "@");
  ta.title = "Enter sends · Shift+Enter, a new line · @ chooses who";
  // the box has two layers: on top the lead's word on where things stand (its one decision for you, the agents behind their
  // faces), under a hairline the place you type
  const lines = h("div", { class: "asklive", "data-k": "ask-live", role: "status", "aria-live": "polite", "aria-label": "Where things stand" });
  // one line over the box: where things stand on the left, where this goes and its other ways on the right
  const form = h("form", { class: "askform", onsubmit: (e) => { e.preventDefault(); go(); } }, h("div", { class: "askhead" }, lines, h("div", { class: "askfoot" }, toLine)), ideaLine, h("div", { class: "askrow" }, whoSlot, at, ta, send), err);
  askNode = h("section", { class: "askbar", id: "c-ask", "aria-label": "Ask or tell an agent" }, h("div", { class: "gut" }), h("div", { class: "cbody" }, list, form));
  // typing: the lines fold to one, by a class only, so the box, its height and the caret never move
  const typing = () => askNode.classList.toggle("typing", document.activeElement === ta && !!ta.value.trim());
  ta.addEventListener("input", typing); ta.addEventListener("focus", typing); ta.addEventListener("blur", typing);
  askNode.paint = paint; askNode.ta = ta; askNode.fit = fit; askNode.live = () => liveLines(lines);
  askNode.follow = () => { const r = route(), sig = `${r.answer ? r.answer.key : ""}|${r.skipped ? r.skipped.key : ""}`; if (sig !== askState.sig) paint(); };   // scrolled: the target may have changed
  if (window.ResizeObserver) new ResizeObserver(() => { measureAsk(); placeNow(); }).observe(askNode);
  // a line that can't be drawn says so where the box says what went wrong (its error line), in plain words (the cause goes
  // to the console), and the line clears once the lines draw again
  const UNDRAWN = "Some lines above this box couldn't be shown just now. What you type here still sends.";
  askNode.failed = (e) => { try { console.error("BouncingMoon couldn't draw the Ask box's lines", e); } catch {} err.textContent = UNDRAWN; };
  askNode.drawn = () => { if (err.textContent === UNDRAWN) err.textContent = ""; };
  try { paint(); askNode.live(); askNode.drawn(); } catch (e) { askNode.failed(e); }
  // the page loaded itself again (a new version took over) while the box had the focus: it gets it back, with what was typed
  try { if (sessionStorage.getItem("bm_ask_focus") === askLab) { sessionStorage.removeItem("bm_ask_focus");
    requestAnimationFrame(() => { if (ta.isConnected) { ta.focus({ preventScroll: true }); ta.setSelectionRange(ta.value.length, ta.value.length); } }); } } catch {}
  return askNode;
}
// ------------------------------------------------------------------ live lines: what is happening, just above the box
// One faint line per agent at work (its face, its own latest words, how long ago), newest first, three at most; an agent
// that stopped says why in plain words, with Try again where that is the way out; and first, the top thing that needs
// you, with its one button and ⋯ for the rest, so nobody scrolls up to approve. A line's words go to its cell. They are
// drawn again with each read of the notebook (the /changes long poll) and the clocks' redraw: no timer of their own.
const LIVE_MAX = 3;
const ago = (at) => { const s_ = Math.max(0, Date.now() / 1000 - (at || 0));
  return s_ < 60 ? "now" : s_ < 3600 ? `${Math.floor(s_ / 60)}m` : s_ < 86400 ? `${Math.floor(s_ / 3600)}h` : `${Math.floor(s_ / 86400)}d`; };
const ERR_WORDS = { OperationalError: "a database error", DatabaseError: "a database error", TimeoutError: "it timed out", MemoryError: "it ran out of memory", ConnectionError: "the connection dropped" };
function plainTaskProblem(text) {
  if (/inspect_data/i.test(text) && /blocked|denied|permission/i.test(text)) return "The agent couldn't open the data for inspection. Review its access or give the task to another agent.";
  if (/int64.*JSON serializable/i.test(text)) return "The run couldn't save a number in the expected format. Ask the agent to fix the output and try again.";
  if (/\b503\b/.test(text) && /\bAPI\b|provider|model|router/i.test(text)) return "The model provider is temporarily unavailable. Try again or choose a different model.";
  if (/\b404\b/.test(text) && /\bAPI\b|provider|model|router/i.test(text)) return "The model provider couldn't find the requested model. Choose another model or agent.";
  return text;
}
// why a task stopped, said to the person in a few words (the hub's whole line, narrate.py stuck_card, stays on its cell)
function stuckSay(c) {
  const res = String(c.result || "").trim(), card = (c.narration && c.narration.stuck) || {};
  const source = card.what || res, plain = plainTaskProblem(source);
  if (plain !== source) return plain;
  if (/^approve\.?$/i.test(res) || (/^approve\b/i.test(c.what || "") && res.length < 40))
    return `Waiting for your OK on ${short(String(c.what || "").replace(/^approve\s+(?:the\s+)?/i, "the ").replace(/\.$/, ""), 70)}`;
  if (/Stopped after \d+ steps/.test(res)) return "Ran out of steps before finishing";
  const m = /couldn't run this \(([^)]+)\)/.exec(res);
  if (m) return `Its run failed: ${ERR_WORDS[m[1]] || m[1]}`;
  if (/^Failed:/.test(card.what || "")) return `Its run failed: ${short(card.what.replace(/^Failed:\s*/, ""), 70)}`;
  return short(card.what || res || "Stopped before finishing", 90);
}
const isAgent = (handle) => !!(handle && NB.people[handle] && !NB.people[handle].person);
// each agent's one line: working beats waiting for an OK beats stuck; then newest first
function liveAgents(skip, every) {
  const all = [], rank = { work: 0, need: 1, stuck: 2 };
  for (const c of NB.cells) {
    if (c.id === skip || !isAgent(c.by)) continue;
    if ((c.kind === "task" || c.kind === "check") && c.status === "working") {
      const text = c.quiet ? "Gone quiet on it" : c.asking ? `Waiting for ${c.asking.to === ME.handle ? "your" : nm(c.asking.to) + "'s"} answer`
        : (c.live && c.live.text) || c.doing || (c.narration && c.narration.intent) || tname(c);
      all.push({ c, text, at: (c.live && c.live.at) || c.started || c.time, state: c.quiet ? "stuck" : "work" });
    } else if ((c.kind === "task" || c.kind === "check") && c.status === "stuck" && !c.on_run && !(c.narration && c.narration.state === "paused"))
      all.push({ c, text: stuckSay(c), at: c.finished || c.time, state: c.narration && c.narration.state === "need" ? "need" : "stuck" });
    else if (c.kind === "experiment" && c.status === "proposed")
      all.push({ c, text: `Waiting for ${isHead() ? "your" : nm(NB.lab.head) + "'s"} OK on “${short(c.title, 60)}”`, at: c.time, state: "need" });
  }
  const one = new Map();
  for (const x of all.sort((a, b) => rank[a.state] - rank[b.state] || b.at - a.at)) if (!one.has(x.c.by)) one.set(x.c.by, x);
  const out = [...one.values()].sort((a, b) => b.at - a.at);
  return every ? out : out.slice(0, LIVE_MAX);
}
function chev(up) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 12 12"); s.setAttribute("class", "lvchev" + (up ? " up" : "")); s.setAttribute("aria-hidden", "true");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  for (const [k, v] of [["d", "M3 4.5 6 7.5 9 4.5"], ["fill", "none"], ["stroke", "currentColor"], ["stroke-width", "1.5"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"]]) p.setAttribute(k, v);
  s.append(p);
  return s;
}
// Where the research stands above the composer when the lead hasn't written an update.
function goalSay(x) {
  const lab = NB.lab, n = (lab.steps || []).length, cur = lab.current && lab.current.name;
  const ag = liveAgents(null, true), work = ag.filter((a) => a.state === "work"), stuck = ag.filter((a) => a.state === "stuck");
  if (!ag.length && !x) return null;
  // one sentence, the one thing that matters most; who is doing what is in the lines just below it
  const k = (v) => (v === 1 ? "one agent" : v === 2 ? "two agents" : `${v} agents`);
  const where = cur ? (n > 1 ? `We're on ${cur}, step ${Math.min(lab.step + 1, n)} of ${n}` : `We're on ${cur}`) : "";
  const then = x ? "waiting on you" : stuck.length ? `${k(stuck.length)} stuck` : work.length ? `${k(work.length)} on it` : "";
  const t = where && then ? `${where}, ${then}.` : where ? `${where}.` : then ? `${then[0].toUpperCase()}${then.slice(1)}.` : "";
  return { say: t };
}
// Try again, when that is how a stopped task moves (the same press as its row in Needs you)
function liveRetry(c) {
  const card = c.narration && c.narration.stuck;
  if (!card || !isPerson() || !(isHead() || c.giver === ME.handle) || c.purpose || (card.action !== "retry" && card.alt !== "retry")) return null;
  const w = stuckWays(c, card, keyProbOf(c));
  return [w.one, w.two].find((a) => a && a.label === "Try again" && a.run) || null;
}
const liveSaid = new Map();                    // what each line said last: a line whose words change fades in
const BRIEF_LABELS = ["Where we are", "Who did what", "What happens next"];
function briefLines(say) {
  const lines = say.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  if (lines.length !== BRIEF_LABELS.length) return null;
  const parts = BRIEF_LABELS.map((label, i) => {
    const prefix = label + ":";
    return lines[i].toLowerCase().startsWith(prefix.toLowerCase()) ? lines[i].slice(prefix.length).trim() : "";
  });
  return parts.every(Boolean) ? parts : null;
}
function liveLines(box) {
  if (!NB || !box) return;
  if (openMenu && openMenu.btn && box.contains(openMenu.btn)) return;      // a menu open from a line: it stays as it is
  if ([...box.querySelectorAll("[data-dock-need]")].some((b) => ui.sending.has(b.dataset.k))) return;   // its answer is on its way: the button you pressed stays, pressed
  const pick = ui.pick, x = pick && pick.needs[0], c0 = x && x.at ? NB.cells.find((k) => k.id === x.at) : null;
  const rows = [], goal = goalSay(x);
  const w = NB.where && NB.where.say ? NB.where : null;
  // the whole of what you're asked: two lines, then "more" (Dec 19: "claudebob asks yo…" was all you could read before Approve)
  const words = !x ? null : x.k === "approve" && c0 && x.asks ? `${short(plainRefs(x.full), 900)}` : x.k === "approve" && c0 ? `Waiting for ${x.main ? "your" : "an"} OK on “${short(c0.title, 160)}”` : x.k === "stuck" && c0 ? plainRefs(stuckSay(c0)) : short(plainRefs(x.full || x.why), 900);
  // no update from the lead: the line says what you're deciding ("… asks you to choose: A or b."), not only "waiting on you"
  // one line: what waits on you, else where things stand (the lead's update says it first; all of it is one press away)
  const lines = w ? briefLines(w.say) : null, first = w ? (lines ? lines[0] : (w.say.split(/\r?\n/).map((l) => l.trim()).find(Boolean) || w.say)) : null;
  if (goal || w) rows.push({ key: "goal", cls: "s-goal", face: w ? w.by : null,
    text: x ? words : w ? first.replace(/^\s*(Where we are|Who did what|What happens next|Needs from you|Next)\s*:\s*/i, "") : goal.say,
    update: w, lines, at: w ? w.said_at : null });
  if (x) {
    rows.push({ key: "need", cls: "s-need", target: `${x.k}:${x.at || ""}:${(x.ids || []).join(",")}`, face: c0 && c0.by !== ME.handle ? c0.by : null, ring: "need", text: words, at: x.since || null, go: x.at ? () => jump(x.at) : null,
      main: x.main, shown: x.shown || [], more: [...x.more, ...x.faces.map((g) => ({ face: g.handle, label: `Give to ${nm(g.handle)}`, run: g.run }))], also: pick.needs.length > 1, approve: ["model", "proposal"].includes(x.k) });
  }
  for (const a of liveAgents(x && x.at)) {
    const cid = a.c.id;
    rows.push({ key: a.c.by, cls: "s-" + a.state, face: a.c.by, ring: a.state === "work" ? "busy" : a.state === "stuck" ? "stuck" : "need", text: a.text, at: a.at,
      go: () => jump(cid), retry: a.state === "stuck" ? liveRetry(a.c) : null, cid });
  }
  const sig = JSON.stringify([ui.open.has("live-agents"), ui.open.has("live-brief"), x ? ui.open.has("live-q-" + (x.at || x.k)) : null, NB.where ? NB.where.said_at : null, ...rows.map((r) => [r.key, r.target || null, r.main ? r.main.k : null, r.text, r.at == null ? null : ago(r.at), r.ring, r.main ? r.main.label : null, (r.shown || []).map((a) => a.label + "|" + a.k), (r.more || []).length, r.also || 0, !!r.retry, r.cid || null])]);
  box.dataset.need = x ? holdKey(x) : "";          // which Needs-you row this line repeats: hidden only while that row is in sight
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  const had = box.contains(document.activeElement) && document.activeElement.dataset.k;
  const agents = rows.filter((r) => r.cid), openK = "live-agents", open = ui.open.has(openK);
  const gi = rows.findIndex((r) => r.key === "goal"), ni = rows.findIndex((r) => r.key === "need");
  if (gi >= 0 && ni >= 0) { Object.assign(rows[gi], { need: rows[ni] }); rows.splice(ni, 1); }   // the decision sits on the lead's line
  const fullK = "live-brief", full = ui.open.has(fullK);
  const upd = (r) => r.update && (r.lines || r.update.say.trim() !== r.text.trim());       // more to read than the line
  const report = (r) => full && upd(r) ? h("div", { class: "lvreport", id: "lv-update" },
      h("div", { class: "lvreport-title" }, h("b", { class: "lvgoal", text: "Research update" }),
        h("span", { class: "lvage", title: nm(r.face), "aria-label": `Updated by ${nm(r.face)} ${ago(r.at)}` }, avatar(r.face, "lvav"), ` ${ago(r.at)}`)),
      r.lines ? h("dl", { "aria-label": "Research update" }, ...r.lines.flatMap((text, i) => [h("dt", { text: BRIEF_LABELS[i] }), h("dd", { text })]))
        : h("p", { class: "lvfull", text: r.update.say })) : null;
  const toggle = (k) => () => { ui.open.has(k) ? ui.open.delete(k) : ui.open.add(k); box.dataset.sig = ""; liveLines(box); };
  // Waits on you: the question in full (two lines, then more), its one recommended press, and one ⋯ for everything else
  // (where it is, the queue, the update, what each agent does, and the Ask box's own Add to its task / Answer). Fits a phone.
  const qK = "live-q-" + (x ? x.at || x.k : ""), qOpen = ui.open.has(qK);
  const footBtns = () => [...askNode.querySelectorAll('.askfoot [data-k="ask-goto-reply"], .askfoot [data-k="ask-as-answer"], .askfoot [data-k="ask-to-lead"]')];
  const needBrief = (r) => {
    const n = r.need, acts = n.main ? [n.main, ...n.shown] : [];
    const q = h("p", { class: "lvqt", id: "lv-q", title: r.text }, h("b", { class: "lvgoal", text: "Waits on you:" }), " ", r.text);
    const more = h("button", { class: "link lvqmore", type: "button", "data-k": "live-q-more", "aria-expanded": String(qOpen), "aria-controls": "lv-q", hidden: qOpen ? null : "", onclick: toggle(qK) }, qOpen ? "less" : "more");
    const items = () => [...(n.more || []).map((a) => ({ label: a.label, face: a.face, run: a.run })), "-",
      n.go ? { label: "Go to it", run: n.go } : null,
      n.also ? { label: "See queue", run: () => focusNeed($("c-next")?.querySelectorAll(".nrow")[1]) } : null,
      upd(r) ? { label: full ? "Hide the update" : "Full update", run: toggle(fullK) } : null,
      agents.length ? { label: open ? "Hide what each agent is doing" : "What each agent is doing", run: toggle(openK) } : null,
      "-", ...footBtns().map((b) => ({ label: b.textContent.trim(), title: b.title || null, run: () => b.click() }))];
    return h("div", { class: "lv s-goal lvbrief lvneed" + (qOpen ? " qopen" : "") + (full && upd(r) ? " open" : ""), "data-line": "goal" },
      h("span", { class: "lvdot", "aria-hidden": "true" }),
      h("div", { class: "lvq" }, q, sinceMark(n.at, "lvwhen"), more),
      h("div", { class: "lvacts" },
        ...acts.map((a, i) => h("button", { class: "btn small" + (i ? "" : " primary"), type: "button", "data-dock-need": "", "data-k": "live-" + a.k, title: r.text, "aria-label": `${a.label}: ${short(r.text, 200)}`,
          onclick: a.run }, !i && n.approve ? [IC.check(), a.label] : a.label)),
        !acts.length && n.go ? h("button", { class: "btn small", type: "button", "data-k": "live-go-need", onclick: n.go }, "Go to it") : null,
        h("button", { class: "x nmore", type: "button", "data-k": "live-more", "aria-haspopup": "menu", "aria-expanded": "false", title: "More", "aria-label": `More for: ${short(r.text, 60)}`,
          onclick: (e) => menu(e.currentTarget, items()) }, IC.more())),
      report(r));
  };
  const brief = (r) => r.need ? needBrief(r) : h("div", { class: "lv s-goal lvbrief" + (full && upd(r) ? " open" : ""), "data-line": "goal" },
    h("span", { class: "lvgo lvline" }, h("span", { class: "lvt", title: r.text, text: r.text })),
    upd(r) ? h("button", { class: "link lvupd", type: "button", "data-k": "live-go-goal", "aria-expanded": String(full), "aria-controls": "lv-update",
      onclick: () => { full ? ui.open.delete(fullK) : ui.open.add(fullK); box.dataset.sig = ""; liveLines(box); } }, full ? "Hide the update" : "Full update") : null,
    agents.length ? h("button", { class: "lvfaces", type: "button", "data-k": "live-faces", "aria-expanded": String(open), title: open ? "Hide what each agent is doing" : "What each agent is doing",
      "aria-label": `${agents.length} agent${agents.length === 1 ? "" : "s"}: ${agents.map((a) => `${nm(a.face)} ${a.ring === "stuck" ? "stuck" : a.ring === "busy" ? "working" : "needs you"}`).join(", ")}`,
      onclick: () => { ui.open.has(openK) ? ui.open.delete(openK) : ui.open.add(openK); box.dataset.sig = ""; liveLines(box); } },
      ...agents.map((a) => avatar(a.face, "lvav " + a.ring)), chev(open)) : null,
    report(r));
  fill(box, ...rows.map((r) => {
    if (r.key === "goal") return brief(r);
    const fresh = liveSaid.has(r.key) && liveSaid.get(r.key) !== r.text;
    liveSaid.set(r.key, r.text);
    const words = [r.face ? avatar(r.face, "lvav " + r.ring) : r.key === "need" ? h("span", { class: "lvdot", "aria-hidden": "true" }) : null,
      r.head != null ? h("span", { class: "lvt" }, h("b", { class: "lvgoal", text: r.head }), r.rest ? " " + r.rest : "") : h("span", { class: "lvt", text: r.text }), r.at != null ? h("span", { class: "lvage", text: `· ${ago(r.at)}` }) : null];
    return h("div", { class: `lv ${r.cls}${fresh ? " fresh" : ""}${r.cid ? " lvagent" : ""}`, "data-line": r.key, hidden: r.cid && !open ? "" : null },
      r.go ? h("button", { class: "lvgo", type: "button", "data-k": "live-go-" + r.key, title: "Go to it", "aria-label": `${r.face ? nm(r.face) + ": " : ""}${r.text}. Go to it`, onclick: r.go }, ...words)
        : h("span", { class: "lvgo" }, ...words),
      r.main ? h("button", { class: "btn small primary", type: "button", "data-k": "live-" + r.main.k, onclick: r.main.run }, r.approve ? [IC.check(), r.main.label] : r.main.label) : null,
      r.retry ? h("button", { class: "btn small", type: "button", "data-k": "live-retry-" + r.cid, onclick: r.retry.run }, "Try again") : null,
      r.more && r.more.length ? h("button", { class: "x nmore", type: "button", "data-k": "live-more", "aria-haspopup": "menu", "aria-expanded": "false", title: "More", "aria-label": `More for: ${short(r.text, 60)}`,
        onclick: (e) => menu(e.currentTarget, r.more.map((a) => ({ label: a.label, face: a.face, run: a.run }))) }, IC.more()) : null,
      r.also ? h("button", { class: "link lvalso", type: "button", "data-k": "live-needs",
        onclick: () => focusNeed($("c-next")?.querySelectorAll(".nrow")[1]) }, "See queue") : null);
  }));
  if (had) { const el = box.querySelector(`[data-k="${CSS.escape(had)}"]`); if (el) el.focus({ preventScroll: true }); }
  cutQ(box);
  needInSight();
  measureAsk();
}
// "more" under the question only when its two lines cut it: measured once it is laid out, and again when the width changes
function cutQ(box) {
  const go = () => { const qt = box.querySelector(".lvqt"), qm = box.querySelector(".lvqmore");
    if (qt && qm && !qt.closest(".qopen")) qm.hidden = qt.scrollHeight <= qt.clientHeight + 1; };
  go(); requestAnimationFrame(go);
  if (!box.cutWatch && window.ResizeObserver) { box.cutWatch = new ResizeObserver(() => go()); box.cutWatch.observe(box); }
}
// the need line is the Needs you bar's first row: while that row is in sight at the top, it isn't said twice down here
function needInSight() {
  const box = askNode && askNode.querySelector(".asklive");
  if (!box) return;
  const row = box.dataset.need ? [...document.querySelectorAll("#c-next .nrow")].find((n) => n.dataset.hold === box.dataset.need) : null, r = row && row.getBoundingClientRect(), top = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--top")) || 0;
  const seen = !!r && r.height > 0 && r.top >= top && r.bottom <= askNode.getBoundingClientRect().top;
  let changed = false;
  for (const el of box.querySelectorAll('.lv[data-line="need"], [data-dock-need]')) {
    if (el.hidden === seen || (seen && document.activeElement === el)) continue;
    el.hidden = seen; changed = true;
  }
  if (changed) measureAsk();
}
// ------------------------------------------------------------------ the newest, and what came in while you read above
// The notebook opens at its question. At the bottom, new work lands in view.
// Scrolled up to read, nothing moves: "3 new below ↓" with the faces of who wrote them, at the bottom in the middle, takes
// you to the first of them; scrolling down to it clears it. G goes to the newest in command mode.
const incoming = { lab: null, ids: new Set(), unseen: 0, first: null, by: [] };
let nowBtn = null, nowFrame = 0;
const isPhone = () => matchMedia("(max-width: 760px)").matches;
const smooth = () => matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
const atEnd = () => innerHeight + scrollY >= document.documentElement.scrollHeight - 64;
const toEnd = () => scrollTo({ top: document.documentElement.scrollHeight, behavior: "auto" });
function flashEl(el) { el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 4000); }
// where the work is, in this order: a task of this step that stopped, the first thing that waits on you, the task working
// now, else the newest cell. The notebook opens there and the Now button goes back there.
function workSpot() {
  if (!NB || !NB.cells.length) return null;
  const at = (id) => (id && ($("c-" + id) || earlier(id)) ? id : null), step = NB.lab ? NB.lab.step : null, here = (c) => c.step == null || c.step === step;
  const tasks = NB.cells.filter((c) => c.kind === "task" && here(c));
  const stuck = [...tasks].reverse().find((c) => c.status === "stuck" && at(c.id));
  const busy = [...tasks].reverse().find((c) => c.status === "working" && at(c.id));
  if (stuck && !busy) return { id: stuck.id, state: "stopped", word: "Stopped" };   // work that moved on past it is where you go
  const pick = isPerson() ? barPick() : null, need = pick && pick.needs.find((x) => at(x.at));
  if (need) return { id: need.at, state: "needs", word: "Needs you" };
  if (busy) return { id: busy.id, state: "working", word: "Working" };
  const last = [...NB.cells].reverse().find((c) => at(c.id));
  return last ? { id: last.id, state: "", word: "Newest" } : null;
}
function jumpNow() {
  const first = incoming.unseen && incoming.first && $("c-" + incoming.first);
  incoming.unseen = 0; incoming.first = null; incoming.by = [];
  const spot = !first && ui.spot && $("c-" + ui.spot.id);
  if (!first && ui.spot && !spot && earlier(ui.spot.id)) { jump(ui.spot.id); return; }      // the work is in earlier work: there
  if (first) { first.scrollIntoView({ block: "start", behavior: smooth() }); first.setAttribute("tabindex", "-1"); first.focus({ preventScroll: true }); flashEl(first); }
  else if (spot) { spot.scrollIntoView({ block: "center", behavior: smooth() }); spot.setAttribute("tabindex", "-1"); spot.focus({ preventScroll: true }); flashEl(spot); }
  else scrollTo({ top: document.documentElement.scrollHeight, behavior: smooth() });
  placeNow();
}
// after a send: where its answer will come, in view and marked for a moment (the keyboard goes away on a phone, to show it)
function showSent(cid) {
  if (!cid) return;
  requestAnimationFrame(() => {
    const el = $("c-" + cid); if (!el) return;
    if (isPhone() && document.activeElement && document.activeElement.blur) document.activeElement.blur();
    el.scrollIntoView({ block: "start", behavior: smooth() }); flashEl(el);
    incoming.unseen = 0; incoming.first = null; incoming.by = []; placeNow();
  });
}
// a draw brought cells in: counted when the newest is off screen (you're reading further up), never scrolled to
function countNew() {
  if (!NB) return;
  const ids = NB.cells.map((c) => c.id);
  if (incoming.lab !== LAB) { incoming.lab = LAB; incoming.ids = new Set(ids); incoming.unseen = 0; incoming.first = null; incoming.by = []; return; }
  const fresh = ids.filter((id) => !incoming.ids.has(id));
  fresh.forEach((id) => incoming.ids.add(id));
  if (!fresh.length) return;
  const last = $("c-" + fresh[fresh.length - 1]);
  if (last && !onScreen(last)) {
    incoming.unseen += fresh.length; incoming.first = incoming.first || fresh[0];
    const want = new Set(fresh);
    for (const c of NB.cells) if (want.has(c.id) && c.by && !incoming.by.includes(c.by) && incoming.by.length < 3) incoming.by.push(c.by);
  }
}
function placeNow() {
  if (!nowBtn) {
    nowBtn = h("button", { class: "jumpnow", type: "button", "data-k": "jump-now", hidden: true, onclick: jumpNow });
    document.body.append(nowBtn);
  }
  const nb = $("nb");
  if (incoming.unseen && (atEnd() || (incoming.first && onScreen($("c-" + incoming.first))))) { incoming.unseen = 0; incoming.first = null; incoming.by = []; }
  const spotEl = ui.spot && $("c-" + ui.spot.id), away = !incoming.unseen && !!ui.spot && (spotEl ? !onScreen(spotEl) : earlier(ui.spot.id));   // the work is off screen: one tap back
  const foot = askNode && askNode.isConnected && askLab === LAB && onScreenRaw(askNode) ? askNode.querySelector(".askfoot") : null;
  const said = !incoming.unseen && !!foot && !!ui.spot && ui.spot.state === "needs" && !!askNode.querySelector(".lvneed");   // the Waits on you line has Go to it already (in its ⋯)
  const show = !!nb && !!NB && (incoming.unseen > 0 || away) && !said && !askState.open && !document.querySelector("dialog[open]") && !document.documentElement.classList.contains("kbopen");   // typing: the keyboard has the room
  nowBtn.hidden = !show;
  if (!show) return;
  const word = incoming.unseen ? `${incoming.unseen} new below ↓` : ui.spot.word, faces = incoming.unseen ? incoming.by.slice(0, 3) : [];
  const sig = word + "|" + faces.join(",");
  if (nowBtn.dataset.sig !== sig) { nowBtn.dataset.sig = sig; fill(nowBtn, ...faces.map((b) => avatar(b, "sm")), h("span", { text: word })); }
  nowBtn.dataset.state = incoming.unseen ? "" : ui.spot.state;
  nowBtn.classList.toggle("newbelow", !!incoming.unseen);
  nowBtn.setAttribute("aria-label", incoming.unseen ? `${plural(incoming.unseen, "new cell")} below: go to ${incoming.unseen > 1 ? "them" : "it"} (G)`
    : `${ui.spot.word}: go ${!spotEl || spotEl.getBoundingClientRect().top < 0 ? "up" : "down"} to it (G)`);
  nowBtn.title = nowBtn.getAttribute("aria-label");
  // it never covers anything: in the Ask box's own top line when there is one, else floating, lifted clear of any button.
  // New cells below: always floating, in the middle above the Ask box, where the eye goes down to them
  if (foot && !incoming.unseen) {
    if (nowBtn.parentNode !== foot) foot.append(nowBtn);
    nowBtn.classList.add("inbar"); nowBtn.style.right = ""; nowBtn.style.bottom = "";
    return;
  }
  if (nowBtn.parentNode !== document.body) document.body.append(nowBtn);
  nowBtn.classList.remove("inbar");
  const r = nb.getBoundingClientRect();
  if (incoming.unseen) { nowBtn.style.right = "auto"; nowBtn.style.left = Math.round(r.left + r.width / 2) + "px"; }
  else { nowBtn.style.left = ""; nowBtn.style.right = Math.max(12, Math.round(innerWidth - r.right + (isPhone() ? 16 : 32))) + "px"; }
  nowBtn.style.bottom = "";
  for (let lift = 0; lift < 8 && coversSomething(nowBtn); lift++) nowBtn.style.bottom = `${parseFloat(getComputedStyle(nowBtn).bottom) + 40}px`;
}
// a button, link or field under the floating pill (its corners and middle)
function coversSomething(el) {
  const b = el.getBoundingClientRect(), pts = [[b.left + 2, b.top + 2], [b.right - 2, b.top + 2], [b.left + 2, b.bottom - 2], [b.right - 2, b.bottom - 2], [(b.left + b.right) / 2, (b.top + b.bottom) / 2]];
  return pts.some(([x, y]) => document.elementsFromPoint(x, y).some((u) => u !== el && !el.contains(u) && u.closest && u.closest("button, a, input, textarea, select, summary, [role=button], [tabindex='0']")));
}
const followScroll = () => { if (nowFrame) return; nowFrame = requestAnimationFrame(() => { nowFrame = 0; placeNow(); if (askNode && askNode.isConnected) { needInSight(); measureAsk(); askNode.follow(); } }); };
addEventListener("scroll", followScroll, { passive: true });
addEventListener("resize", followScroll);
// the on-screen keyboard: iOS Safari draws it over the page without making the page shorter, so the Ask box is lifted by
// what it covers (Android Chrome makes the page shorter: interactive-widget=resizes-content, and this stays 0)
function keyboardLift() {
  const v = window.visualViewport, root = document.documentElement;
  const kb = v && v.scale < 1.05 ? Math.max(0, Math.round(innerHeight - v.height - v.offsetTop)) : 0, on = kb > 60;
  root.style.setProperty("--kb", (on ? kb : 0) + "px"); root.classList.toggle("kbopen", on);
  followScroll();
}
if (window.visualViewport) { visualViewport.addEventListener("resize", keyboardLift); visualViewport.addEventListener("scroll", keyboardLift); }
// fill the box and go to it: from Test it, Change the plan, Write it up, the Insert menu and the / key
function askAgent(preset = {}) {
  if (!NB || !isPerson() || !NB.me.member) return;
  const bar = askBar(); if (!bar) return;
  if (!bar.isConnected) draw();
  const ta = bar.ta;
  if (preset.what != null || preset.to) ta.value = (preset.to ? `@${preset.to} ` : "") + (preset.what || "");
  if (preset.what != null || preset.to || Object.hasOwn(preset, "idea")) askState.idea = preset.idea || null;
  bar.fit(); bar.paint();
  bar.scrollIntoView({ block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  ta.focus({ preventScroll: true }); ta.setSelectionRange(ta.value.length, ta.value.length);
}

// ------------------------------------------------------------------ Now: what each agent in the notebook is doing, in one row each
const STATE_WORDS = { work: "working", wait: "waiting for you", stuck: "stuck", idle: "idle", pause: "paused" };
// at a limit that lifts by itself (out of credit, a rate limit, its provider not answering): when it tries again
const PAUSE_WORDS = { credit: (co) => `out of ${co} credit`, rate: (co) => `at ${co}'s rate limit`, outage: (co) => `${co} isn't answering` };
const pausedOf = (handle) => { const x = AGENTS[handle] && AGENTS[handle].hosted;
  return x && x.until && PAUSE_WORDS[x.fault] && x.health !== "ready" ? { why: PAUSE_WORDS[x.fault](x.company || "its provider"), at: hhmm(x.until), mine: x.person === (ME && ME.handle) } : null; };
const ringOf = (s) => s === "work" ? "busy" : s === "stuck" ? "stuck" : s === "wait" ? "need" : s === "pause" ? "pause" : "";
function nowOf(p) {
  const mine = NB.cells.filter((c) => (c.kind === "task" || c.kind === "check") && c.by === p.handle);
  const working = mine.find((c) => c.status === "working"), stuck = mine.find((c) => c.status === "stuck" && !c.on_run && c.step === NB.lab.step),
    waiting = mine.find((c) => c.status === "waiting");
  const ask = NB.cells.find((c) => c.kind === "experiment" && c.status === "proposed" && c.by === p.handle);
  const prob = NB.lab.problems.find((q) => q.who === p.handle && ["key", "asleep"].includes(q.kind));
  const asking = mine.find((c) => openAsks(c).length);
  const t = Date.now() / 1000, paused = pausedOf(p.handle);
  if (paused) return { state: "pause", doing: `Paused: ${paused.why}. Tries again at ${paused.at}`, at: null, paused };
  if (prob) return { state: "stuck", doing: prob.text, at: prob.task ? `t${prob.task}` : null };
  if (asking) { const q = openAsks(asking).slice(-1)[0];
    return { state: q.to === ME.handle ? "wait" : "work", doing: `Asks ${q.to === ME.handle ? "you" : nm(q.to)}: ${short(q.text, 48)}`, since: t - q.at, at: asking.id }; }
  if (working) return { state: working.quiet ? "stuck" : "work", doing: working.doing ? `${tname(working)}: ${short(working.doing, 60)}` : tname(working), since: t - (working.started || working.time), at: working.id };
  if (stuck) return { state: stuck.narration && stuck.narration.state === "need" ? "wait" : "stuck", doing: tname(stuck), at: stuck.id };
  if (ask) return { state: "wait", doing: `“${gist(ask.title)}” waits for an OK to run`, at: ask.id };
  // not started yet: the time since it was given isn't time spent working on it, so none is shown
  if (waiting) return { state: selfRunning(p) ? "work" : "wait", doing: `Next: ${tname(waiting)}`, at: waiting.id };
  return { state: "idle", doing: "Nothing to do now", at: null };
}
function openAgentPulse(btn) {
  if (openMenu) { const same = openMenu.btn === btn; openMenu.close(); if (same) return; }
  if (!NB) return;
  const ags = agentsIn(), can = isPerson() && NB.me.member;
  if (!ags.length) return agentsSheet();
  let steer = null;
  const list = h("div", { class: "pulse-rows" });
  const box = h("div", { class: "pulse-pop", role: "dialog", "aria-label": "Live agents", "data-k": "agent-pulse" },
    h("div", { class: "pulse-head" }, h("b", { text: "Agents" }), h("span", { class: "dim pulse-sum" })),
    list,
    h("div", { class: "pulse-foot" },
      h("span"),
      h("button", { class: "link", type: "button", "data-k": "pulse-manage", onclick: () => { close(); agentsSheet(); } }, "Manage team…")));
  function paint() {
    const cur = agentsIn(), states = cur.map((p) => [p, nowOf(p)]);
    const wk = states.filter(([, n]) => n.state === "work").length;
    const wt = states.filter(([, n]) => n.state === "wait").length;
    const sk = states.filter(([, n]) => n.state === "stuck").length, ps = states.filter(([, n]) => n.state === "pause").length;
    const parts = [wk ? `${wk} working` : "", wt ? `${wt} waiting` : "", sk ? `${sk} stuck` : "", ps ? `${ps} paused` : ""].filter(Boolean);
    const sum = box.querySelector(".pulse-sum");
    if (sum) sum.textContent = parts.length ? parts.join(", ") : "All idle";
    fill(list, states.map(([p, n]) => {
      const av = avatar(p.handle, ringOf(n.state));
      const elapsed = n.since && n.since > 15 ? ` · ${dur(n.since)}` : "";
      const row = h("div", { class: "pulse-row" },
        h("div", { class: "pulse-top" }, av,
          h(n.at ? "button" : "div", { class: "pulse-info", ...(n.at ? { type: "button", "data-k": "pulse-jump-" + p.handle, title: "Go to it in the notebook", onclick: () => { close(); jump(n.at); } } : {}) },
            h("div", { class: "pulse-name" }, h("b", { text: nm(p.handle) }), p.role ? h("span", { class: "dim", text: p.role }) : null),
            h("div", { class: `pulse-doing ${n.state === "wait" ? "need" : n.state === "stuck" ? "no" : ""}`, text: `${n.doing}${elapsed}`, title: n.doing })),
          can ? h("div", { class: "pulse-acts" },
            h("button", { class: "btn small", type: "button", "data-k": "pulse-tell-" + p.handle, "aria-expanded": String(steer === p.handle),
              onclick: () => { steer = steer === p.handle ? null : p.handle; paint(); const inp = box.querySelector(`[data-k="pulse-in-${CSS.escape(p.handle)}"]`); if (inp) inp.focus(); } }, "Tell")) : null));
      if (can && steer === p.handle) {
        const inp = h("input", { class: "field", type: "text", placeholder: `Tell ${nm(p.handle)}…`, "data-k": "pulse-in-" + p.handle, maxlength: "1000" });
        const form = h("form", { class: "pulse-steer", onsubmit: async (e) => {
          e.preventDefault(); const txt = inp.value.trim(); if (!txt) return;
          inp.disabled = true;
          try {
            const active = NB.cells.find((c) => (c.kind === "task" || c.kind === "check") && c.by === p.handle && ["waiting", "working"].includes(c.status));
            if (active) await api("POST", `/tasks/${active.task}/reply`, { text: txt });
            else await api("POST", `/labs/${enc(LAB)}/tasks`, { to: p.handle, what: txt });
            steer = null; await refresh(true); toast(`Sent to ${nm(p.handle)}`); paint();
          } catch (x) { inp.disabled = false; toast(x.message || "Couldn't send it."); }
        } }, inp, h("button", { class: "btn small primary", type: "submit" }, "Send"));
        row.append(form);
      }
      return row;
    }));
  }
  function keys(e) {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(true); }
    else if (e.key === "Tab") {                     // Tab stays inside it while it's open
      const f = [...box.querySelectorAll("button:not([disabled]), input:not([disabled])")];
      if (!f.length) return;
      const i = f.indexOf(document.activeElement);
      if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && (i < 0 || i === f.length - 1)) { e.preventDefault(); f[0].focus(); }
    }
  }
  function away(e) { if (!box.contains(e.target) && !btn.contains(e.target)) close(); }
  function close(back) {
    if (openMenu !== me) return;
    openMenu = null; box.remove(); btn.setAttribute("aria-expanded", "false"); retryDraw();
    document.removeEventListener("keydown", keys, true); document.removeEventListener("pointerdown", away, true);
    if (back && btn.isConnected) btn.focus({ preventScroll: true });
  }
  const me = { btn, close };
  openMenu = me;
  btn.setAttribute("aria-expanded", "true");
  document.body.append(box);
  const r = btn.getBoundingClientRect();
  box.style.right = `${Math.max(12, window.innerWidth - r.right)}px`;
  paint();
  const tall = box.offsetHeight, below = window.innerHeight - r.bottom - 14, above = r.top - 14;     // open where it fits: below, else above, else as high as it goes
  box.style.top = `${tall <= below || below >= above ? Math.max(8, Math.min(r.bottom + 6, window.innerHeight - tall - 8)) : Math.max(8, r.top - 6 - tall)}px`;
  const first = box.querySelector(".pulse-rows button"); if (first) first.focus({ preventScroll: true });
  document.addEventListener("keydown", keys, true); document.addEventListener("pointerdown", away, true);
}
// ------------------------------------------------------------------ the next step: the one thing that moves this notebook most, worked out from it
// a task waiting for the head's OK: a step's first task ("Next: …", Go) or a hand-off between agents (OK, Not now)
const holds = (c) => (c.kind === "task" || c.kind === "check") && !!c.hold && ["waiting", "working"].includes(c.status);
const lower1 = (t) => t ? t[0].toLowerCase() + t.slice(1) : "";
function holdWords(c) {
  const what = short(String(c.what || "").replace(/\.$/, ""), 120);
  if (c.hold !== "handoff") return `Next: ${lower1(what)}`;        // a step's first task, or one Stop everything held
  return c.giver && c.giver !== "relay" && who(c.giver).name ? `${nm(c.giver)} wants ${nm(c.by)} to ${lower1(what)}` : `The step asks ${nm(c.by)} to ${lower1(what)}`;
}
function holdItem(c, id, can) {
  const task = c.task, step = c.hold !== "handoff";
  const fix = step && c.hold === "step" && !c.started;     // Change it: only words nobody has worked on; else the second word is Stop
  const ok = (rest) => here(id, press(async () => { const x = await api("POST", `/tasks/${task}/ok`, { rest: !!rest }); return x.said; }));
  const no = here(id, press(async () => { const x = await api("POST", `/tasks/${task}/not-now`, {}); return x.said; }));
  const more = NB.cells.filter((k) => holds(k) && k.step === c.step && k.id !== c.id).length;
  const change = () => { ui.change = { id: c.id, text: c.what }; jump(c.id); draw(); };
  const head = can && isHead();
  return { why: holdWords(c), k: "held", at: c.chore ? null : c.id, step, task, since: c.held_at || c.time,      // a lead's coordinating task is folded: the bar is its place
    opts: head && !NB.lab.paused ? [{ label: c.hold === "step" ? "Start the next step" : "Let it start", primary: true, k: step ? "go" : "ok", run: ok(false) }] : null,
    label: head ? (fix ? "Change it" : step ? "Stop" : "Not now") : null, run: head ? (fix ? change : no) : null,
    alt: head ? (fix ? [{ label: "Stop", k: "stop", run: no }] : !step && more ? [{ label: "OK the rest of this step", k: "rest", run: ok(true) }] : null) : null };
}
// stopped everything (relay/loop.py): the bar's only line, with Resume for the head; held work waits, grey, in its cells
function stoppedItem(id) {
  const resume = here(id, press(async () => { const x = await api("PUT", `/labs/${enc(id)}/paused`, { paused: false });
    return x.said; }));
  return { why: isHead() ? "Everything is stopped. Nothing is running or spending." : `${nm(NB.lab.head)} stopped everything in this notebook.`, k: "stopped", at: null,
    opts: isHead() ? [{ label: "Resume", primary: true, k: "resume", run: resume }] : null };
}
// on the task's own cell, when the bar is showing something else: the same buttons
function holdActs(c) {
  const x = holdItem(c, LAB, member());
  if (NB.lab.paused) return null;                  // its line says "Held: everything is stopped"; Resume is in the bar
  if (!x.opts) return h("p", { class: "hint", "data-lift": "", text: `Waits for ${nm(NB.lab.head)}'s OK.` });
  if (ui.change && ui.change.id === c.id) {        // Change it: the words, in place; Save keeps it waiting for Go
    const lab = LAB, task = c.task, err = h("p", { class: "err", role: "alert", text: ui.change.err || "" });
    const ta = h("textarea", { class: "treply", rows: "3", "data-k": "hold-text-" + c.id, "aria-label": "What it does" });
    ta.value = ui.change.text || "";
    const save = async () => { try { if (LAB !== lab) throw new Error("That was for another notebook."); await api("PUT", `/tasks/${task}`, { what: ta.value.trim() });
      ui.change = null; await refresh(true); done(c.id, "Changed"); } catch (e) { ui.change = { id: c.id, text: ta.value, err: e.message || "That didn't work." }; draw(); } };
    return h("form", { class: "treplyform", "data-lift": "", onsubmit: (e) => { e.preventDefault(); save(); } }, ta,
      h("div", { class: "row trow" }, h("span", { class: "hint thint", text: "It still waits for you to start it." }),
        h("span", { class: "tbtns" }, h("button", { class: "link", type: "button", "data-k": "hold-cancel-" + c.id, onclick: () => { ui.change = null; draw(); } }, "Cancel"),
          h("button", { class: "btn small primary", type: "submit", "data-k": "hold-save-" + c.id }, "Save"))), err);
  }
  return h("div", { class: "fixline holdacts", role: "group", "aria-label": x.why, "data-lift": "" },
    h("span", { class: "why", text: x.why }), h("button", { class: "btn small primary", type: "button", "data-k": `hold-${x.opts[0].k}-${c.id}`, onclick: x.opts[0].run }, x.opts[0].label),
    h("button", { class: "link", type: "button", "data-k": `hold-words-${c.id}`, onclick: x.run }, x.label),
    ...[].concat(x.alt || []).map((a) => h("button", { class: "link", type: "button", "data-k": `hold-${a.k}-${c.id}`, onclick: a.run }, a.label)));
}
// a setup problem (no key, no computer): the hub's name for it, whose first-seen time /me/needs gives (relay/needs.py setup_key)
const setupKey = (lab, p) => `setup:${lab}:${p.kind}:${p.who || ""}:${p.fix || ""}`;
// a row with no time of its own in the notebook: the hub's for the same thing in /me/needs (its cell, or a limit, or Stop)
function needSince(x) {
  const mine = [...NEEDS.items || [], ...(NEEDS.quiet && NEEDS.quiet.items) || []].filter((n) => n.lab === LAB);
  const fix = { budget: "budget", cloud_limit: "cloud_limit", "chain-limit": "chain" }[x.k];
  const m = (x.at && mine.find((n) => n.cell === x.at)) || (fix && mine.find((n) => n.fix === fix)) || (x.k === "stopped" && mine.find((n) => n.kind === "resume"));
  return m ? m.at || null : null;
}
function nextSteps() {
  const out = [], lab = NB.lab, can = member(), id = LAB;       // id: the notebook these buttons were drawn for
  if (lab.paused) { const x = stoppedItem(id); return [{ ...x, since: needSince(x) }]; }     // stopped everything: nothing else to do until Resume
  const add = (why, label, run, k) => out.push({ why, label: can || !run ? label : null, run: run && here(id, run), k });
  // held at a limit: the way out, already worked out, before anything else
  if (NB.blocked) out.push(reliefRow(NB.blocked));
  if (NB.chain && NB.chain.limit && isHead()) out.push(chainLimitRow(NB.chain.limit, id));
  // an agent asked you something: its answer comes first, it may be waiting on it; its own options are buttons here.
  // One that only asks to start a run waiting for your OK (relay/talk.py run_ask_of) is that run's approval, below, in its words
  const folded = new Map(), asksOf = (run, whole) => { const q = folded.get(run); return `${nm(q.by)} asks you: “${whole ? q.text : short(q.text, 140)}”`; };
  for (const q of asksFor(NB.cells, ME.handle)) {
    const cid = q.cell, qid = q.ask, task = q.task, c = NB.cells.find((k) => k.id === cid);
    if (q.forRun && lab.problems.some((p) => p.kind === "approval" && p.run === q.forRun && p.by === ME.handle)) { folded.set(q.forRun, q); continue; }
    if (q.proposal) {                          // the model a task runs on: approve it here, or pick another
      out.push({ why: `${nm(c.by)}: ${q.text}`, label: can ? "Approve model" : null, k: "model", at: cid, uid: `q${qid}`, since: q.at, run: here(id, press(async () => { await api("POST", `/tasks/${task}/reply`, { text: "Approve", ask: qid }); return `Approved ${q.proposal.label}`; })),
        alt: can ? [{ label: "Pick another", run: () => { const cc = NB.cells.find((k) => k.id === cid); if (cc) taskModelSheet(cc); } },
          autoOffer() ? { label: AUTO_WORDS, k: "auto", run: here(id, press(async () => { await api("POST", `/tasks/${task}/reply`, { text: "Approve", ask: qid }); await setAutopilot(id, true); return "Approved, autopilot on"; })) } : null] : null });
      continue;
    }
    const words = () => { jump(cid); const cc = NB.cells.find((k) => k.id === cid); if (cc) openReply(cc, qid); };
    const opts = can && q.options.length ? q.options.map((o) => ({ label: o.label, primary: o.primary, k: `opt-${o.i}`,
      run: here(id, press(async () => { if (o.show != null) { const r = await api("POST", `/shows/${o.show}/choose`, { option: o.i }); if (r.then === "run_overnight") addDraft("night");
          return r.did === "approved the run" ? `${o.label}: approved, queued to run` : `Sent to ${nm(c.by)}: ${o.label}`; }
        await api("POST", `/tasks/${task}/reply`, { text: o.label, ask: qid }); return `Answered: ${o.label}`; })) })) : null;
    out.push({ why: q.again ? `${nm(c.by)} asks again: “${short(q.text, 120)}” You answered “${short(q.again.text, 40)}” ${ago(q.again.at) === "now" ? "just now" : ago(q.again.at) + " ago"}.`
        : `${nm(c.by)} asks you: “${short(q.text, 140)}”` + (q.blocking ? " It waits for your answer." : ""), full: `${nm(c.by)} asks you: “${q.text}”`, label: can ? (opts ? "Answer in words" : "Answer") : null, run: here(id, words), k: "question", at: cid, uid: `q${qid}`, since: q.at, opts,
      counts: (() => { const ref = (q.options.find((o) => o.run) || {}).run; return ref ? countsLine(NB.cells.find((k) => k.id === ref)) : null; })() });
  }
  // your agent, working as Full Claude Code, waits for your OK to open a web page (relay/fetchok.py): Not now after 10 minutes
  for (const f of NB.fetch_asks || []) {
    const say = (answer, done) => here(id, press(async () => { await api("POST", `/fetch-asks/${f.id}`, { answer }); return done; }));
    const page = short(f.url.replace(/^https?:\/\//i, ""), 70);
    out.push({ why: `${nm(f.agent)} wants to open ${page}`, k: "fetch", uid: `f${f.id}`, label: null, since: f.at,
      opts: [{ label: "Allow", primary: true, k: "allow", run: say("once", `Allowed ${f.host}`) },
             { label: "Allow this site for this notebook", k: "site", run: say("site", `${f.host} allowed in this notebook`) }],
      alt: [{ label: "Not now", k: "no", run: say("no", "Not now") }] });
  }
  // autopilot off: a step's first task, and a task one agent hands another, wait for your OK (relay/loop.py)
  // stopped everything: nothing to Go yet, the header's Resume comes first (each task then waits here for its Go)
  if (!NB.lab.paused) for (const c of NB.cells.filter(holds)) out.push(holdItem(c, id, can));
  // an agent's result that ends asking to go ahead: its one obvious action, Approve, here as on its cell
  for (const c of NB.cells) if (c.kind === "task" && liveClose(c) && closingAsk(c) && !notYet().has(`${LAB}:${c.task}`)) {
    const task = c.task, cid = c.id, picks = c.closing_ask.choices || [];
    if (picks.length) {                                  // a choice: the agent's first option leads, the others beside it
      const pick = (o) => here(id, press(async () => { const x = await api("POST", `/tasks/${task}/reply`, choiceBody(o)); return x.said || `Sent: ${o.label}`; }));
      const or = picks.map((o, i) => (i ? o.label[0].toLowerCase() + o.label.slice(1) : o.label)).join(picks.length > 2 ? ", " : " or ").replace(/, ([^,]*)$/, ", or $1");
      out.push({ why: `${nm(c.by)} asks you to choose: ${or}${/[.…?!]$/.test(or) ? "" : "."}`, label: can ? picks[0].label : null, k: "proposal", at: cid, since: c.finished || c.time,
        run: pick(picks[0]),
        shown: can ? picks.slice(1).map((o) => ({ label: o.label, k: `pick${o.n}`, run: pick(o) })) : [],      // every option in view
        alt: can ? [{ label: "Not yet", k: "notyet", run: () => markNotYet(id, task) }, { label: "See it", k: "see", run: () => jump(cid) }] : null });
      continue;
    }
    out.push({ why: `${nm(c.by)} proposes: “${short(c.closing_ask.text.replace(/^Needs from you:\s*/i, ""), 120)}”`, full: `${nm(c.by)} proposes: “${c.closing_ask.text.replace(/^Needs from you:\s*/i, "")}”`, label: can ? "Approve" : null, k: "proposal", at: cid, since: c.finished || c.time,
      counts: c.closing_ask.run && (c.counts || []).length ? countsLine({ kind: "experiment", counts: c.counts }) : null,      // the run isn't made yet: only its task's own test is known
      done: `Approved, ${nm(c.by)} goes ahead`,
      run: here(id, press(async () => { const x = await api("POST", `/tasks/${task}/reply`, approveBody(c.closing_ask));      // approved elsewhere first: the hub says so
        return { text: x.said || "Approved", already: !!x.already || x.did === "settled" }; })),
      alt: can ? [{ label: "Not yet", k: "notyet", run: () => markNotYet(id, task) }, { label: "See it", k: "see", run: () => jump(cid) }] : null });
  }
  // a run that measures the question with no idea: the drafted test, locked with the run in one press
  // once the work moved on (a later run, its task closed, a test locked since: relay/ideas.py superseded) it stays a cell only
  for (const d of NB.cells) if (d.kind === "draft" && d.run && d.status === "ready" && !d.superseded && (d.by === ME.handle || isHead())) {
    const did = d.id, waits = d.run.status === "proposed";
    const runCell = NB.cells.find((k) => k.id === d.run.id), proposer = (runCell && runCell.by) || d.by;      // who proposed the run
    out.push({ why: (folded.has(d.run.id) ? `${asksOf(d.run.id)} ` : "") + `${nm(proposer)}'s run ${d.run.title === "code run" ? "" : `“${short(d.run.title, 60)}” `}measures the question but tests no idea. ` + (waits ? "Lock the drafted test and it runs with it, so its numbers count." : "Lock the drafted test, then run it again so its numbers count."),
      label: can ? ((d.guessed || []).length ? "Check its test" : waits ? "Lock the idea and run" : "Lock the idea for this run") : null, k: "lock-run", at: did, since: d.time,
      run: (d.guessed || []).length ? () => { ui.open.add("details-" + did); jump(did); }       // the hub guessed part of it: checked before it's locked
        : here(id, press(async () => { const x = await api("POST", `/idea-drafts/${enc(did)}/lock`, {}); return x.said || (x.run_error ? `Locked. The run still waits: ${x.run_error}` : "Locked"); })),
      alt: can ? [{ label: "See the test", k: "see", run: () => jump(did) }] : null });
  }
  // what waits for you comes first, a limit before anything it stopped (a task stuck at the limit is the same thing)
  const rank = { hub_address: 0, budget: 0, cloud_limit: 0, approval: 1, join: 1, offer: 1, key: 2, step_stuck: 2, asleep: 3, helper_old: 3, stuck: 4, repeat: 4, quiet: 4, machine: 5 };
  const limited = lab.problems.some((p) => p.kind === "budget" || p.kind === "cloud_limit");
  const probs = lab.problems.filter((p) => p.kind in rank && !(limited && (p.kind === "stuck") && /limit|cloud time|AI budget/i.test(p.text)))
    .sort((a, b) => rank[a.kind] - rank[b.kind]);
  const lockable = new Set(NB.cells.filter((d) => d.kind === "draft" && d.run && d.status === "ready").map((d) => d.run.id));
  // tasks stuck for one reason are one thing to do: one line, and one button for all of them (relay/needs.py cause)
  // an agent that can't work (no key, a computer that isn't listening): the tasks of its that wait on that are this row's.
  // Their cells say "In Needs you"; with one such task, the row also has the faces to give it to and Drop it.
  const theirs = (p) => { const row = out[out.length - 1];
    const cs = NB.cells.filter((k) => k.kind === "task" && k.by === p.who && !k.purpose && !(k.narration && k.narration.stuck) && (p.task ? k.task === p.task : ["stuck", "waiting"].includes(k.status) && !holds(k)) && (isHead() || k.giver === ME.handle));
    if (!can || !cs.length) return;
    row.at = cs[0].id; row.holds = cs.map((k) => k.id);
    if (cs.length === 1) Object.assign(row, { faces: givers(cs[0]), alt: [{ label: "Drop it", k: "drop", run: dropTask(cs[0]) }] }); };
  const stuckBy = new Map(), stuckSaid = new Set();
  for (const p of probs) if (p.kind === "stuck" && p.cause === "net") stuckBy.set("net", [...(stuckBy.get("net") || []), p]);
  for (const p of probs) { const n0 = out.length; try {          // each row it adds waited since the problem's own time (relay/labs.py)
    if (p.kind === "approval" && lockable.has(p.run)) continue;      // its one approval is locking its idea, above
    if (p.kind === "approval") { const run = p.run, info = NB.cells.find((k) => k.id === run);
      const yours = p.text.replace(`for ${ME.handle}'s OK`, "for your OK");      // the agent's question, then the run it asks about
      add(folded.has(run) ? `${asksOf(run)} ${yours}` : yours, p.by === ME.handle ? approveWords(info, "Review run") : "Go to it", p.by === ME.handle ? here(id, () => reviewRun(id, run, info)) : () => jump(run), "approve"); out[out.length - 1].uid = "r" + run;
      Object.assign(out[out.length - 1], { at: run, runApproval: p.by === ME.handle, counts: countsLine(info), done: "Approved, queued to run", ...(folded.has(run) ? { full: `${asksOf(run, true)} ${yours}`, asks: folded.get(run).ask } : {}) });
      if (p.by === ME.handle && can) out[out.length - 1].alt = [autoOffer() ? { label: AUTO_WORDS, k: "auto", run: approveAuto(id, run) } : null,
        ...(isHead() ? taken() : []).map((o) => ({ label: `Review run on ${o.name}`, k: "on-" + o.machine, run: here(id, () => reviewRun(id, run, info, o)) })),
        { label: "Decline run", k: "decline", run: here(id, press(async () => { await api("POST", `/experiments/${enc(run)}/decline`); loadNeeds(true); return { text: "Declined", grey: true }; })) }]; }
    else if (p.kind === "budget" || p.kind === "cloud_limit") { if (NB.blocked && NB.blocked.limit === p.kind) continue; const f = limitFix(p.kind); out.push({ why: f.label ? p.text : `${p.text} ${f.text}`, label: f.label, run: f.run, k: p.kind }); }
    else if (p.kind === "stuck") { const task = p.task, c = NB.cells.find((k) => k.id === `t${task}`), card = c && c.narration && c.narration.stuck;
      const x = c && card ? stuckRow(c, card) : null, n = stuckBy.get("net") ? stuckBy.get("net").length : 0;
      if (p.cause === "net" && n > 1 && isHead() && lab.runtime && lab.runtime.cloud) {       // one cause, one button for all of them: the hub reads which tasks at the tap
        if (stuckSaid.has("net")) continue; stuckSaid.add("net");
        add(`${n} tasks need files from the internet, and runs have none.`, "Let them download", here(id, press(async () => (await api("POST", `/labs/${enc(id)}/internet`)).said)), "stuck");
        Object.assign(out[out.length - 1], { at: `t${task}`, icon: "down", mark: true, all: true }); }
      else { const plain = plainTaskProblem(p.text);
        out.push({ why: (plain === p.text || !c ? plain : `${nm(c.by)} · ${plain}`) + (x && x.note ? ` ${x.note}` : ""), k: "stuck", at: `t${task}`, mark: !card || card.state === "fail", ...(x && can ? x : {}) }); } }
    else if (p.kind === "quiet") { const task = p.task, c = NB.cells.find((k) => k.id === `t${task}`);      // gone quiet: give it to another, or drop it
      out.push({ why: p.text, k: "quiet", at: `t${task}`, ...(c && can && (isHead() || c.giver === ME.handle) ? { faces: givers(c), alt: [mayReply(c) ? { label: `Reply to ${nm(c.by)}`, k: "reply", run: () => openReply(c, null) } : null, { label: "Drop it", k: "drop", run: dropTask(c) }] } : {}) }); }
    else if (p.kind === "asleep" && p.fix === "sign_in") { const who_ = p.who;      // signed out or missing: fixed in that app
      if (p.why === "not_answering" && p.mine && can)                                // not answering: often a blip, so one tap tries again
        add(p.text, "Try again", press(async () => (await api("POST", `/agents/${enc(who_)}/try-again`)).said), "asleep");
      else out.push({ why: p.text, label: null, run: null, k: "asleep" });
      theirs(p); }
    else if (p.kind === "asleep") { const agent = p.who, app_ = p.app; add(p.text, "How to start it", () => startHelperSheet(agent, app_), "asleep"); theirs(p); }
    else if (p.kind === "helper_old") { const agent = p.who, app_ = p.app; add(p.text, "How to restart it", () => startHelperSheet(agent, app_, true), "helper-old"); }
    else if (p.kind === "key" && p.fault === "credit" && p.until) { const kid = AGENTS[p.who] && AGENTS[p.who].hosted && AGENTS[p.who].hosted.key, who_ = p.who, mine = p.person === ME.handle;
      out.push({ why: `${nm(who_)} is out of ${p.company} credit.${p.to ? ` ${nm(p.to)} has its work.` : ""} It tries again at ${hhmm(p.until)}.`, k: "key",
        label: can && mine ? "Try now" : null, run: can && mine ? here(id, press(async () => (await api("POST", `/hosted/agents/${enc(who_)}/try-now`)).said)) : null,
        alt: can && mine ? [{ label: "Keys", k: "keys", run: () => openKeys(kid, true) }] : null }); }
    else if (p.kind === "key") { const kid = AGENTS[p.who] && AGENTS[p.who].hosted && AGENTS[p.who].hosted.key; add(p.text, "Fix it in Keys", () => openKeys(kid, true), "key"); theirs(p); }
    else if (p.kind === "offer") { const mm = p.machine, ans = (take) => api("POST", `/labs/${enc(id)}/machines/${enc(mm)}/answer`, { take });
      add(p.text, "Take it", here(id, press(async () => { await ans(true); return "Taken: send runs to it when you approve them"; })), "offer"); out[out.length - 1].uid = "o" + mm;
      out[out.length - 1].alt = [{ label: "Decline", k: "offer-no", run: here(id, press(async () => { await ans(false); return "Declined"; })) }]; }
    else if (p.kind === "join") { const hd = p.who;
      add(p.text, "Let them in", press(async () => { await api("POST", `/labs/${enc(id)}/members`, { handle: hd, role: NB && LAB === id && !(AGENTS[hd] && AGENTS[hd].role === "human") ? roleFor(hd, Object.values(NB.people).map((q) => [q.handle, q.role])) : "member" }); return `${hd} is in`; }), "join"); out[out.length - 1].uid = "j" + hd;
      out[out.length - 1].alt = [{ label: "Decline", k: "decline", run: here(id, press(async () => { await api("DELETE", `/labs/${enc(id)}/join-asks/${enc(hd)}`); return "Declined"; })) }]; }
    else if (p.kind === "step_stuck") { const task = p.task, to = p.to, c = NB.cells.find((k) => k.id === `t${task}`);
      add(p.text, to && isHead() ? `Give it to ${nm(to)}` : "Go to it",
        to && isHead() ? press(async () => { await api("POST", `/tasks/${task}/reassign`, { to }); return `${nm(to)} has it`; }) : () => jump(`t${task}`), "step-stuck");
      Object.assign(out[out.length - 1], { at: `t${task}`, mark: true, ...(c && can && isHead() ? { faces: givers(c).filter((g) => g.handle !== to) } : {}) }); }
    else if (p.kind === "repeat") { const task = p.task;
      add(p.text, "Go to the latest", () => jump(`t${task}`), "repeat"); Object.assign(out[out.length - 1], { at: `t${task}`, mark: true }); }
    else if (p.kind === "hub_address") out.push({ why: p.text, label: null, run: null, k: "hub-address" });   // fixed in the hub's settings, not here
    else if (p.kind === "machine" && p.fix === "to_cloud" && isHead() && can) { add(p.text, "Run in the cloud", here(id, press(async () => (await api("POST", `/labs/${enc(id)}/runs/to-cloud`)).said)), "machine");
      out[out.length - 1].alt = [{ label: "Connect", k: "connect", run: runtimeSheet }]; }
    else if (p.kind === "machine" && p.fix === "choose") {      // no computer yet: the one that's ready, one tap; or choose
      const use = isHead() && can ? p.use || [] : [], words = use.map((m) => m === "cloud" ? "the cloud" : m).join(" + ");
      if (use.length) { add(p.text, `Use ${words}`, here(id, press(async () => { await api("PUT", `/labs/${enc(id)}`, { runs_on: use }); return `Runs go to ${words}`; })), "machine");
        out[out.length - 1].alt = [{ label: "Choose…", k: "choose-pc", run: runtimeSheet }]; }
      else add(p.text, isHead() ? "Choose computer" : null, isHead() ? runtimeSheet : null, "machine"); }
    else if (p.kind === "machine") p.fix === "modal_key" || p.fix === "hf_key" || p.fix === "lambda_key" ? add(p.text, "Add it in Keys", () => openKeys({ hf_key: "huggingface", lambda_key: "lambda" }[p.fix] || "modal", true), "machine") : add(p.text, "Connect", runtimeSheet, "machine");
  } finally { const at = p.cause === "net" && stuckBy.get("net") ? Math.min(...stuckBy.get("net").map((q) => q.at || Infinity)) : p.at || (NEEDS.since || {})[setupKey(id, p)];
    for (const x of out.slice(n0)) if (x.since == null && at && at !== Infinity) x.since = at; } }
  // nothing is moving in this step: the one thing the old notice bar said that nothing else here does
  for (const p of lab.problems) if (p.kind === "idle") add(p.text, p.fix === "run_step" ? "Run this step" : "Ask an agent", p.fix === "run_step" ? () => runStep(id) : () => askAgent(), "idle");
  for (const c of NB.cells) if (c.kind === "signoff" && c.yours) out.push({ why: `${c.step_name} is done and waits for your OK to move on.`, k: "signoff", at: c.id, since: c.time });
  for (const c of NB.cells) if (c.kind === "note" && c.to === ME.handle && !c.seen) {          // a note someone left you
    out.push({ why: `${nm(c.by)} left you a note: ${short(c.text, 140)}`, k: "note", at: c.id, since: c.time,        // its words go to the note
      label: "Got it", run: here(id, press(async () => { await api("POST", `/labs/${enc(id)}/notes/${enc(c.id)}/seen`); return "Marked seen"; })) }); }
  const ags = agentsIn();
  if (!ags.some(selfRunning)) add(ags.length ? "No agent here works on its own: each waits to be asked in its app." : "No agent is in this notebook yet.", "Add agent", (e) => addAgentMenu(e.currentTarget), "add-agent");
  const ideas = NB.ideas.filter((x) => x.status !== "withdrawn");
  if (!ideas.length) add("There's no idea to test yet: a claim, and how you'd know it holds.", "Add an idea", () => addDraft("idea"), "idea");
  const busy = (x) => NB.cells.some((c) => c.idea === x.id && (["waiting", "working"].includes(c.status) || c.kind === "experiment" && ["proposed", "approved", "running"].includes(c.status)));
  const judged = (x) => NB.cells.some((c) => c.kind === "verdict" && c.idea === x.id);
  for (const x of ideas) if (!x.test && x.status === "untested" && !busy(x)) add(`“${iname(x)}” has no locked test. Say how you'll judge it before any result.`, "Lock its test", () => lockTest(x), "lock");
  for (const x of ideas) if (x.test && !judged(x) && !busy(x)) add(`“${iname(x)}” has a locked test and no runs yet.`, "Test it", () => testIdea(x), "test");
  for (const x of ideas) { const dg = x.gates && x.gates.data;       // its runs read files nobody checked: that before anything else on it
    const checking = NB.cells.some((c) => c.idea === x.id && ["waiting", "working"].includes(c.status) && /inspect_data|check the data/i.test(c.what || ""));
    if (dg && dg.state === "waiting" && dg.why !== "one_recording" && !checking) {       // asked for even while other work on it runs
      const to = leadOf(), what = `Check the data for “${iname(x)}”: inspect_data on every file its runs read, and say where each came from. ${dg.says}`;
      add(`“${iname(x)}”: ${dg.says}`, "Check the data", to ? press(async () => { await api("POST", `/labs/${enc(id)}/tasks`, { to, what, hypothesis: x.id }); return `Asked ${nm(to)}`; }) : null, "data"); } }
  for (const x of ideas) {
    const done = judged(x) && NB.cells.find((c) => c.kind === "task" && c.idea === x.id && c.status === "done" && !c.purpose && !c.checks.length);
    if (done && ags.some((a) => a.handle !== done.by)) add(`“${iname(x)}” has a verdict and no second opinion yet.`, "Get a second opinion", () => secondOpinion(done, id), "second");
  }
  for (const x of ideas) if (!x.novelty.answers.length && !NB.cells.some((c) => c.kind === "novelty" && c.idea === x.id) && ags.length)
    add(`Nobody has searched whether “${iname(x)}” was shown before.`, "Search prior work", () => askPrior(x), "prior");
  if (!out.length && ideas.length) {
    const night = NB.cells.find((c) => c.kind === "night" && c.status === "running");
    if (isHead() && !night) add("Every check is in. Agents can keep testing new ideas overnight, inside limits you set.", "Run overnight", () => addDraft("night"), "night");
    else add("Every check is in.", "Write it up", () => askAgent({ what: "Write up what this notebook found: the question, each idea with its verdict and evidence, and what is still open." }), "write");
  }
  for (const x of out) if (x.since == null) x.since = needSince(x);      // else the time the hub gives it in /me/needs
  // a limit stops everything else, questions included: it comes first (a stable sort keeps the rest in order)
  const first = (x) => ["budget", "cloud_limit", "hub-address"].includes(x.k) ? 0 : 1;
  return out.map((x, i) => [x, i]).sort((a, b) => first(a[0]) - first(b[0]) || a[1] - b[1]).map(([x]) => x);
}
// what blocks on you (a run or a question waiting, a limit, a key, stuck work) comes before what would only help
const NEEDS_YOU = new Set(["stopped", "hub-address", "budget", "cloud_limit", "chain-limit", "key", "fetch", "held", "approve", "lock-run", "model", "question", "proposal", "join", "offer", "note", "signoff", "step-stuck", "stuck", "repeat", "quiet", "asleep", "helper-old", "machine"]);
// A decision as a row: its words, one main button, the rest behind ⋯, and for a stuck task the faces to give it to.
// The main button is the one marked first among its choices, else its own action. "Go to it" is the row's words.
function rowOf(x) {
  const goes = (a) => a && a.label && a.run && a.label !== "Go to it";
  const opts = (x.opts || []).filter(goes), first = opts.find((o) => o.primary) || opts[0] || null;
  const tag = x.uid || x.at || "";
  const suf = tag ? `-${tag}` : "";
  const main = first ? { label: first.label, run: first.run, k: `next-${x.k}-${first.k}${suf}` } : goes(x) ? { label: x.label, run: x.run, k: `next-${x.k}${x.k2 ? "-" + x.k2 : ""}${suf}`, icon: x.icon } : null;
  const more = [...opts.filter((o) => o !== first), first && goes(x) ? { label: x.label, run: x.run, k: "words" } : null, ...[].concat(x.alt || [])].filter(Boolean)
    .map((a) => ({ label: a.label, k: `next-${x.k}-${a.k || "alt"}${suf}`, run: a.run }));
  const shown = (x.shown || []).filter(goes).map((a) => ({ label: a.label, k: `next-${x.k}-${a.k}${suf}`, run: a.run }));   // a question's other answers, in view
  return { ...x, main, more, shown, faces: x.faces || [] };
}
// what the top of the notebook shows: every decision that waits on you, most pressing first; what would only help is
// in ⌘K ("What's next"), never in the bar
function barPick() {
  if (!NB || !isPerson()) return null;
  const all = nextSteps();
  const order = ["stopped", "hub-address", "budget", "cloud_limit", "chain-limit", "fetch", "key", "question", "held", "model", "proposal", "approve", "lock-run", "join", "offer", "note", "signoff", "step-stuck", "stuck", "repeat", "quiet", "asleep", "helper-old", "machine"];
  const needs = all.filter((x) => NEEDS_YOU.has(x.k)).map((x, i) => [x, i]).sort((a, b) => order.indexOf(a[0].k) - order.indexOf(b[0].k) || a[1] - b[1]).map(([x]) => rowOf(x));
  return { all, needs, ideas: all.filter((x) => !NEEDS_YOU.has(x.k)) };
}
// the cells whose decision is a row in the bar: the controls live in one place only, and the cell says where
function barHolds(pick) {
  const out = new Map();
  for (const x of pick ? pick.needs : []) {
    if (x.relief) { for (const t of x.relief.tasks || []) out.set(t, "In Needs you"); continue; }
    if (!x.at || x.all || !(x.main || x.more.length || x.faces.length)) continue;      // only words up there: the cell keeps what it has
    for (const t of x.holds || []) out.set(t, "In Needs you");
    if ((ui.change && ui.change.id === x.at) || (ui.reply && ui.reply.id === x.at)) continue;    // being changed or answered in place: its form is on the cell
    out.set(x.at, "In Needs you");
  }
  return out;
}
// "In Needs you", on a cell: to its row, in focus (Enter there presses its main button)
function toBar(id) {
  const bar = document.getElementById("c-next"), row = bar && ([...bar.querySelectorAll(".nrow")].find((r) => r.dataset.at === id || (r.dataset.tasks || "").split(" ").includes(id)) || bar.querySelector(".nrow"));
  focusNeed(row);
}
function focusNeed(row) {
  if (!row) return;
  const group = row.closest("details.need-group");
  if (group) group.open = true;
  row.scrollIntoView({ block: "center" }); row.focus({ preventScroll: true });
}
// Needs you: a blue rule on the left, one row per decision. A row is its words (they go to the cell), one main button,
// the other agents' faces where the task can be given away, and ⋯ for the rest. Enter on a row presses its button, the
// arrows move between rows. With nothing waiting it is one grey line.
const holdKey = (x) => x.uid || `${x.k}:${x.at || ""}:${(x.ids || []).join(",")}`;
let needHold = null;          // the order of Needs you while the pointer is on it: a new ask never slides a row under your finger
addEventListener("pointerover", (e) => {
  const bar = e.target && e.target.closest ? e.target.closest("#c-next") : null;
  if (bar) { needHold = needHold && Date.now() - needHold.at < 10000 ? { ...needHold, at: Date.now() } : { keys: [...bar.querySelectorAll(".nrow")].map((r) => r.dataset.hold), at: Date.now() }; }
  else if (needHold) { needHold = null; if (NB) draw({ live: true }); }
}, true);
function needsBar(pick) {
  if (!pick) return null;
  let needs = pick.needs;
  const count = needs.length;         // the rows listed here, the same count Where you are says ("Waits on you · 8 things")
  if (needHold && Date.now() - needHold.at < 10000) {        // the pointer is on the list: what's there keeps its place, what's new goes under it
    const pos = new Map(needHold.keys.map((k, i) => [k, i])), at = (x) => pos.has(holdKey(x)) ? pos.get(holdKey(x)) : 1e6;
    needs = [...needs].sort((a, b) => at(a) - at(b));
  }
  const keys = (e) => { const row = e.currentTarget; if (e.target !== row) return;
    if (e.key === "Enter") { e.preventDefault(); const b = row.querySelector(".nacts > .btn:not(:disabled)") || row.querySelector(".ntext"); if (b) b.click(); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault();
      const visible = [...row.closest(".needs").querySelectorAll(".nrow:not(.ndone)")].filter((r) => !r.closest("details:not([open])"));
      visible[visible.indexOf(row) + (e.key === "ArrowDown" ? 1 : -1)]?.focus(); } };
  const seenK = new Set();
  const row = (x, i) => {
    const said = plainRefs(x.why), q = /^(.{1,60}?) asks: (.+)$/.exec(said);
    const words = [x.mark && !q ? h("span", { class: "ic no", role: "img", title: "Stuck", "aria-label": "Stuck" }, IC.x()) : null,
      q ? h("span", null, ...names(q[1], true), " asks: ", h("b", { class: "nq", text: q[2] })) : x.sub ? h("b", { class: "nlead" }, ...names(said, true)) : h("span", null, ...names(said, true)),
      x.sub ? h("span", { class: "nsub", text: x.sub }) : null,
      x.counts ? h("span", { class: "nsub", "data-k": `counts-${x.uid || x.at || i}`, text: x.counts }) : null];
    const m = x.main, icon = m && m.icon;
    let mk = m && m.k;
    if (mk) { if (seenK.has(mk)) mk = `${mk}-${i}`; seenK.add(mk); }
    return h("div", { class: "nrow", "data-hold": holdKey(x), "data-need": x.k, "data-at": x.at || null, "data-uid": x.uid ? `${x.k}-${x.uid}` : null, "data-done": x.done || null, "data-tasks": x.relief ? (x.relief.tasks || []).join(" ") : null, tabindex: "0", "aria-keyshortcuts": m ? "Enter" : null, onkeydown: keys },
      x.at ? h("button", { class: "ntext", type: "button", "data-k": i ? `next-open-${i}` : "next-open", title: "Go to it", tabindex: "-1", onclick: () => jump(x.at) }, ...words) : h("span", { class: "ntext" }, ...words),
      m || x.faces.length || x.more.length || x.link ? h("span", { class: "nacts" },
        m ? h("button", { class: "btn small" + (icon ? " ibtn" : "") + (i === 0 ? " primary" : ""), type: "button", "data-k": mk, "data-main": "1", title: icon ? m.label : null, "aria-label": icon ? m.label : null, onclick: m.run },
          icon ? IC[icon]() : x.k === "model" || x.k === "proposal" ? [IC.check(), m.label] : m.label) : null,
        ...(x.shown || []).map((s) => h("button", { class: "btn small", type: "button", "data-k": s.k, onclick: s.run }, s.label)),
        x.link ? h("button", { class: "link", type: "button", "data-k": `next-${x.k}-${x.link.k}`, onclick: x.link.run }, x.link.label) : null,
        x.faces.length ? h("span", { class: "give", role: "group", "aria-label": "Give it to" }, ...faceButtons({ id: x.at }, x.faces, "-bar")) : null,
        x.more.length ? h("button", { class: "x nmore", type: "button", "data-k": `next-more-${i}`, "aria-haspopup": "menu", "aria-expanded": "false", title: "More", "aria-label": `More for: ${short(x.why, 60)}`,
          onclick: (e) => menu(e.currentTarget, x.more.map((a) => ({ label: a.label, run: a.run }))) }, IC.more()) : null) : null,
      sinceMark(x.since, "nwhen") || h("span", { class: "nwhen", "aria-hidden": "true" }));    // since when it has waited, at the row's right edge, in one column (a row with no time keeps the column, so the buttons line up)
  };
  const extraRuns = needs.filter((x, i) => i > 0 && x.runApproval);
  const grouped = extraRuns.length > 1 ? new Set(extraRuns) : new Set();
  const groupKey = `needs-runs-${LAB}`;
  const rows = needs.map((x, i) => {
    if (!grouped.has(x)) return row(x, i);
    if (x !== extraRuns[0]) return null;
    return h("details", { class: "need-group", open: ui.open.has(groupKey), ontoggle: (e) => {
      if (e.currentTarget.isConnected) { if (e.currentTarget.open) ui.open.add(groupKey); else ui.open.delete(groupKey); }
    } }, h("summary", { text: `${plural(grouped.size, "run")} to review` }), ...extraRuns.map((item) => row(item, needs.indexOf(item))));
  }).filter(Boolean);
  const live = new Set(needs.map(doneKey).filter(Boolean));
  for (const [k, v] of ui.doneRows || []) {
    if (v.until <= Date.now() || v.lab !== LAB || live.has(k)) { if (v.until <= Date.now() || live.has(k)) ui.doneRows.delete(k); continue; }
    rows.splice(Math.max(0, Math.min(v.at, rows.length)), 0, h("div", { class: "nrow ndone", role: "status", "data-k": "next-done-" + k },
      h("span", { class: "ntext" }, v.grey ? h("span", { class: "smk", "aria-hidden": "true" }, h("span", { class: "chdot" })) : h("span", { class: "smk ok", "aria-hidden": "true" }, IC.check()),
        h("b", { text: v.word }), h("span", { text: short(v.words, 120) })),
      h("span", { class: "nwhen", "aria-hidden": "true" })));
  }
  return h("section", { class: "cell needcell", id: "c-next", role: "region", "aria-label": "Needs you" }, h("div", { class: "gut" }),
    h("div", { class: "cbody" }, h("div", { class: "needs" + (needs.length ? "" : " clear") },
      h("h2", { "data-k": "next-label" }, count ? ["Needs you ", h("span", { "data-k": "next-count", text: String(count) })] : "Nothing needs you"), ...rows)));
}
// for ⌘K: this notebook's decisions, each with its main button's words, and what would help next (the suggestions the bar
// no longer shows)
function needCommands() {
  const pick = barPick();
  return !pick ? [] : pick.needs.filter((x) => x.main).map((x, i) => ({
    key: `need-here:${x.k}:${x.uid || x.at || i}:${x.main.label}`,
    label: `${x.main.label}: ${short(x.why, 70)}`, icon: x.main.icon, when: x.since, run: () => x.main.run({ currentTarget: null }) }));
}
function nextCommands() {
  const pick = barPick(), list = pick ? pick.ideas.filter((x) => x.label && x.run && x.k !== "add-agent") : [];
  const twice = (x) => list.filter((y) => y.label === x.label).length > 1;
  return list.map((x) => ({ label: twice(x) ? `${x.label}: ${short(x.why, 60)}` : x.label, title: x.why, run: () => x.run({ currentTarget: null }) }));
}

// ------------------------------------------------------------------ agents: who is in the notebook, in what role, and adding one
const isMachine = (a) => !!a && a.role === "agent" && (a.caps || []).includes("experiment");
const worksAlone = (a) => !!a && (a.answers === "instantly" || (a.answers === "relay" && (!a.hosted || a.hosted.state === "ready")));
const isUsableAgent = (a) => !!a && a.role === "agent" && a.handle !== "relay" && !isMachine(a);
const usable = () => Object.values(AGENTS).filter(isUsableAgent);
// the role an agent's own name asks for: claude-lead leads, claude-checker checks the facts
const ROLE_WORDS = [["lead", "lead"], ["skeptic", "skeptic"], ["checker", "fact-checker"], ["fact", "fact-checker"], ["researcher", "researcher"]];
const roleByName = (handle) => { const t = `${handle} ${nm(handle)}`.toLowerCase(); const m = ROLE_WORDS.find(([word]) => t.includes(word)); return m ? m[1] : null; };
// the role a new agent takes unless you say otherwise: what its name asks for; else someone leads, another company's agent doubts, the rest research
function roleFor(handle, taken) {
  const named = roleByName(handle), lead = taken.some(([, r]) => r === "lead");
  if (named && (named !== "lead" || !lead)) return named;
  if (!lead && !named) return "lead";
  const firm = who(handle).company, firms = new Set(taken.map(([x]) => who(x).company).filter(Boolean));
  return firm && firms.size && !firms.has(firm) && !taken.some(([, r]) => r === "skeptic") ? "skeptic" : "researcher";
}
// why a listening helper's app doesn't work, in a few words (the helper checks it when it starts, every half hour and after each task)
const APP_NAME = { codex: "Codex", "claude-code": "Claude Code" };
function appProblem(l) {
  const app = APP_NAME[l.app] || "Its app", r = l.health && l.health.reason;
  return r === "signed_out" ? `${app} signed out` : r === "missing" ? `${app} missing` : r === "not_answering" ? `${app} not answering`
    : r === "last_failed" ? "Last task failed" : r === "limited" ? `${app} at its usage limit` : `${app} not working`;
}
// an agent's state in one word or a few, and its dot: Ready (filled), Working (blue), something to fix (amber), Asleep or When asked (open)
function agentStatus(a, p) {
  if (!a) return ["", ""];
  if (a.role === "human") return ["Person", ""];
  const busy = p && p.working ? ["Working", "s-work"] : null;
  if (a.answers === "relay") { const st = a.hosted && a.hosted.state;
    return st === "no_key" ? ["Needs a key", "s-wait"] : st === "key_problem" ? ["Key refused", "s-wait"] : busy || ["Ready", "on"]; }
  if (a.answers === "instantly") return busy || ["Ready", "on"];
  const l = a.listener;
  if (l && l.listening && l.health && !l.health.ok) return [appProblem(l), "s-wait"];
  return l && l.app ? ["Asleep", ""] : ["When asked", ""];
}
const agentState = (a, p) => agentStatus(a, p)[0];
// the dot and the words together, never the colour alone
const nowLine = (a, p) => { const [word, dot] = agentStatus(a, p);
  return h("span", { class: "now" }, h("span", { class: "dot" + (dot ? " " + dot : ""), "aria-hidden": "true" }), h("span", { text: word })); };
// an agent's name, and under it what kind it is
const agentName = (handle, extra) => { const w = who(handle);
  return h("span", { class: "aname" }, avatar(handle, "sm"), h("span", { class: "grow" }, h("b", { text: w.you ? `${w.name} (you)` : w.name }),
    w.kind ? h("span", { class: "kind", text: w.kind }) : null, extra || null)); };
async function joinNotebook(handle, role) {
  if (!LAB) return;
  const pick = role || roleFor(handle, Object.values(NB.people).map((p) => [p.handle, p.role]));
  await api("POST", `/labs/${enc(LAB)}/members`, { handle, role: pick === "lead" && !isHead() ? "researcher" : pick });     // the head picks the lead
}
// Agents: who is in this notebook and what each is doing now, one row each. Its face and ring, its name and role, what
// it's on (a press goes there) and for how long, the model of the task it's on. A row's ⋯ holds membership and editing.
// The + adds one: from the hub in one press, or a new one.
function agentsSheet() {
  const body = h("div", { class: "mrows", "data-k": "agents-rows" });
  const act = async (fn, said) => {
    try {
      const r = await fn();
      await refresh(true); paint();
      done(null, typeof said === "function" ? said(r) : said);
      return true;
    } catch (x) { toast(x.message); return false; }
  };
  function paint() {
    const cur = document.activeElement, fk = cur && body.contains(cur) && cur.dataset ? cur.dataset.k : null;
    const head = isHead();
    const byPerson = new Map();
    for (const c of NB.cells) {
      const kind = (c.kind === "task" || c.kind === "check") && c.status === "done" ? "tasks" :
        (c.kind === "experiment" || c.kind === "run") && c.status === "done" ? "runs" : c.kind === "note" ? "notes" : null;
      if (!kind || !c.by) continue;
      if (!byPerson.has(c.by)) byPerson.set(c.by, { tasks: 0, runs: 0, notes: 0 });
      byPerson.get(c.by)[kind]++;
    }
    const takeOut = (p, to) => act(() => api("DELETE", `/labs/${enc(LAB)}/members/${enc(p.handle)}` + (to ? `?to=${enc(to)}` : "")),
      (r) => r && r.handed ? `${nm(r.handed.to)} in, ${nm(p.handle)} out` : `${nm(p.handle)} out`);
    // Swap: the head picks who takes this agent's place (its open tasks, and its role unless the new one has its own), or no one
    const swap = (p) => () => { const takes = (q) => p.role !== "member" && (!q || q.role === "member");      // as the hub decides it
      const item = (handle, q) => ({ face: handle, label: nm(handle), about: ROLE[takes(q) ? p.role : (q ? q.role : "member")] || "", run: () => takeOut(p, handle) });
      const inNb = p.person ? [] : Object.values(NB.people).filter((q) => q.handle !== p.handle && q.role !== "head" && !q.person);
      const outside = p.person ? [] : usable().filter((a) => a.role !== "human" && !NB.people[a.handle]);
      return [inNb.length || outside.length ? { head: `Swap ${nm(p.handle)} for` } : null, ...inNb.map((q) => item(q.handle, q)), inNb.length && outside.length ? "-" : null, ...outside.map((a) => item(a.handle, null)), "-",
        { label: "Remove", run: () => takeOut(p, null) }]; };
    // your own agent in someone else's notebook: you bring it in, set its role (the head picks the lead) and take it out
    const mine = (p) => !p.person && p.role !== "lead" && isPerson() && AGENTS[p.handle] && AGENTS[p.handle].person === ME.handle;
    const leadNow = Object.values(NB.people).find((q) => q.role === "lead");
    const roleSaid = (p, r) => r === "lead" && leadNow && leadNow.handle !== p.handle ? `${nm(p.handle)} is the lead. ${nm(leadNow.handle)} is a researcher` : `${nm(p.handle)}: ${ROLE[r]}`;
    const rowMenu = (p) => p.role === "head" ? null
      : head ? [{ head: "Role", quiet: true }, ...ROLE_ORDER.map((r) => ({ label: ROLE[r], check: p.role === r,
          ...(r === "lead" && leadNow && leadNow.handle !== p.handle ? { aboutFace: leadNow.handle, about: `${nm(leadNow.handle)} leads now` } : {}),
          run: () => p.role === r ? null : act(() => api("POST", `/labs/${enc(LAB)}/members`, { handle: p.handle, role: r }), roleSaid(p, r)) })),
          "-", { label: "Swap", sub: swap(p) }]
      : p.handle === ME.handle ? [{ label: "Leave this notebook", run: () => takeOut(p, null) }]
      : mine(p) ? [{ head: "Role", quiet: true }, ...ROLE_ORDER.filter((r) => r !== "lead").map((r) => ({ label: ROLE[r], check: p.role === r, run: () => p.role === r ? null : act(() => api("POST", `/labs/${enc(LAB)}/members`, { handle: p.handle, role: r }), `${nm(p.handle)}: ${ROLE[r]}`) })),
          "-", { label: "Remove", run: () => takeOut(p, null) }] : null;
    const row = (p) => {
      const w = who(p.handle), n = p.person ? null : nowOf(p), items = rowMenu(p) || [];
      const work = byPerson.get(p.handle);
      const contributions = work ? [work.tasks && plural(work.tasks, "finished task"), work.runs && plural(work.runs, "finished run"), work.notes && plural(work.notes, "note")].filter(Boolean).join(" · ") : "";
      if (mayEdit(AGENTS[p.handle])) {
        if (items.length && !items.some((it) => it.sub)) items.push("-");      // after Swap it needs no second rule
        items.push({ label: "Edit", run: () => openAgentSettings(p.handle) });
      }
      const on = n && n.at && NB.cells.find((c) => c.id === n.at && c.kind === "task" && ["waiting", "working"].includes(c.status));
      const face = avatar(p.handle, n ? ringOf(n.state) : "");
      if (n) face.title = `${w.name}, ${STATE_WORDS[n.state]}`;
      const doing = !n ? null : n.at ? h("button", { class: "link quiet adoing", type: "button", "data-k": "now-" + p.handle, title: "Go to it", onclick: () => { closeSheets(); jump(n.at); } }, ...names(n.doing, true))
        : h("span", { class: "adoing dim" }, ...names(n.doing, true));
      const dot = () => h("span", { class: "dim", "aria-hidden": "true", text: " · " });
      const tryNow = n && n.paused && n.paused.mine ? h("button", { class: "link", type: "button", "data-k": "try-" + p.handle, title: "It was topped up or the limit lifted: try it now",
        onclick: press(async () => { const x = await api("POST", `/hosted/agents/${enc(p.handle)}/try-now`); await loadAgents(); await refresh(true); paint(); return x.said; }) }, "Try now") : null;
      return h("div", { class: "mrow", "data-agent": p.handle }, face,
        h("div", { class: "grow" }, h("b", { text: w.you ? `${w.name} (you)` : w.name }), h("span", { class: "dim", text: ` · ${p.role === "head" ? "Head" : ROLE[p.role] || p.role}` }),
          h("div", { class: "anow" }, n && n.state === "wait" ? h("span", { class: "need", role: "img", title: "Waits for you", "aria-label": "Waits for you" }, IC.need()) : null, doing,
            n && n.since != null ? h("span", { class: "dim", title: `${STATE_WORDS[n.state]} for ${dur(n.since)}`, text: ` · ${dur(n.since)}` }) : null,
            tryNow ? h("span", { text: " " }) : null, tryNow,
            n ? dot() : null, contributions ? h("span", { class: "dim", text: contributions }) : null, contributions ? dot() : null,
            h("button", { class: "link", type: "button", "aria-label": `View activity by ${w.name}`,
              onclick: () => { closeSheets(); ui.activityPerson = p.handle; ui.side = "activity"; drawSide(); } }, "View activity"))),
        on && on.model_mode && on.model_label ? h("span", { class: "amodel", title: "The model of the task it's on. Its cell has Switch model.", text: on.model_label }) : h("span"),
        items.length ? h("button", { class: "x amore", type: "button", "data-k": "member-" + p.handle, "aria-haspopup": "menu", "aria-expanded": "false", title: "Actions",
          "aria-label": `Actions for ${w.name}`, onclick: (e) => menu(e.currentTarget, items, { moon: e.currentTarget.closest(".mrow"), label: `${w.name}: role and actions` }) }, IC.more()) : h("span"));
    };
    const others = usable().filter((a) => !NB.people[a.handle] && (head || (NB.me.member && a.person === ME.handle)));
    const addItems = () => [...others.map((a) => ({ face: a.handle, label: nm(a.handle), about: who(a.handle).kind, run: async () => {
      const dialog = body.closest("dialog");
      const joined = await act(() => joinNotebook(a.handle), `${nm(a.handle)} is in`);
      if (!joined || !dialog?.open) return;
      dialog.close();
      if (!document.querySelector("dialog[open]") && mayEdit(a)) allAgentsSheet(a.handle);
    } })),
      others.length ? "-" : null, ...newAgentItems()];
    const rank = (q) => q.role === "head" ? 0 : q.role === "lead" ? 1 : 2;
    fill(body, ...Object.values(NB.people).map((q, i) => [q, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([q]) => row(q)),
      h("div", { class: "row slinks" },
        isPerson() ? h("button", { class: "btn small ibtn", type: "button", "data-k": "agents-add", "aria-haspopup": "menu", "aria-expanded": "false", title: "Add an agent to this notebook", "aria-label": "Add an agent to this notebook",
          onclick: (e) => menu(e.currentTarget, addItems()) }, IC.plus()) : null,
        h("button", { class: "link", type: "button", "data-k": "agents-all", title: "Every agent on this hub: rename, model, remove", onclick: () => { closeSheets(); allAgentsSheet(); } }, "All agents")));
    if (fk) { const el = body.querySelector(`[data-k="${CSS.escape(fk)}"]`); if (el) el.focus({ preventScroll: true }); }
  }
  paint();
  return sheet({ title: "Agents in this notebook", body, yes: null, no: "Done", wide: true, pinned: true, onDraw: () => { if (NB && !openMenu) paint(); } });
}
// Every agent on the hub, yours first: its name, what kind it is, whether it works on its own; its person (or the owner)
// renames it, says what it's for, gives it a colour, or removes it. Its handle stays its address through a rename.
const mayEdit = (a) => isUsableAgent(a) && (isOwner() || (isPerson() && a.person === ME.handle));
const allAgents = () => usable().sort((a, b) => (b.person === ME.handle) - (a.person === ME.handle) || nm(a.handle).localeCompare(nm(b.handle)));
function openAgentSettings(handle) {
  closeSheets();
  allAgentsSheet(handle);
}
function allAgentsSheet(edit) {
  const body = h("div", { class: "stack" });
  let open = edit && mayEdit(AGENTS[edit]) ? { handle: edit, what: "edit" } : null;
  const after = async (handle) => { await loadAgents(); if (LAB && NB) await refresh(true); open = null; paint(); const r = body.querySelector(`[data-agent="${CSS.escape(handle)}"]`); if (r) r.focus(); };
  function editForm(a) {
    const name = input({ value: a.name || a.handle, maxlength: "40", "data-k": "agent-name" });
    const about = input({ value: a.about || "", maxlength: "200", placeholder: "e.g. Reads papers and checks every citation", "data-k": "agent-about" });
    const group = `col-${++uid}`;
    const sw = (key, label) => h("label", { class: "swatch", title: label },
      h("input", { type: "radio", name: group, value: key, checked: (a.color || "") === key }),
      key ? h("span", { class: "swdot", style: `background:${AGENT_COLORS[key]}` }) : h("span", { class: "swdot" }, avatar(a.handle, "sm")),
      h("span", { class: "vh", text: label }));
    const swatches = h("div", { class: "swatches", role: "radiogroup", "aria-label": "Colour" }, sw("", "Its company's logo"), ...Object.keys(AGENT_COLORS).map((k) => sw(k, k[0].toUpperCase() + k.slice(1))));
    const err = h("p", { class: "err", role: "alert" });
    const save = h("button", { class: "btn primary small", type: "submit", "data-k": "agent-save" }, "Save");
    // its model, when it has one to choose and it's yours: the same control as Add agent and Now
    let mc = null;
    const mbox = h("div", { class: "stack tight" });
    if (a.model && a.person === ME.handle) {
      fill(mbox, h("span", { class: "lab", text: "Model" }), h("p", { class: "hint", text: "Loading its models…" }));
      api("GET", `/agents/${enc(a.handle)}/models`).then((o) => {
        mc = modelChoice({ plan: o.kind === "helper", models: o.models, mode: a.model.mode, model: a.model.model, best: o.default, other: o.other });
        fill(mbox, h("span", { class: "lab", text: "Model" }), mc.el, h("p", { class: "hint", text: `From its next task.${o.kind === "helper" ? " It runs on your Claude Code or Codex plan." : ""}` }));
      }).catch((x) => fill(mbox, h("span", { class: "lab", text: "Model" }), h("p", { class: "hint", text: x.message })));
    }
    // Full Claude Code: its own person's switch, saved the moment it flips (turning it on asks them to confirm it's them).
    // It also takes `helper full on` on that computer, so whoever runs the hub can never hand itself a shell there.
    const hk = a.hosted && a.person === ME.handle ? a.hosted : null;
    const keyNow = hk ? (hk.provider === "own" ? hk.on_key : hk.pinned ? hk.on_key : "") || "" : "";
    const kp = hk ? keyPick(hk.provider, keyNow) : null;
    const fullBox = h("div", { class: "stack tight", "data-k": "agent-full" });
    if (a.person === ME.handle && ((a.listener && a.listener.app === "claude-code") || a.full)) {
      const box = h("input", { type: "checkbox", id: `f${++uid}`, "data-k": "agent-full-on", checked: !!a.full });
      const paintFull = () => {
        const here = a.listener && a.listener.full === true;
        fill(fullBox, h("span", { class: "lab", text: "Full Claude Code" }),
          h("label", { class: "check", for: box.id }, box, "Work like Claude Code in your editor"),
          h("p", { class: "hint", text: box.checked
            ? "On for tasks you or your own agents give it: subagents, file tools and a sandboxed shell in one folder per notebook, web search, web pages you allow one by one, your own skills, up to an hour a task. Tasks from anyone else still get BouncingMoon's tools only."
            : "Off: it uses BouncingMoon's tools only, with nothing on your computer in reach. Turn it on to let it work like Claude Code in your editor, in your own notebooks." }),
          box.checked && !here ? h("p", { class: "hint", text: `Run this once on its computer${a.listener && a.listener.machine ? ` (${a.listener.machine})` : ""} too. Until then it works with BouncingMoon's tools only:` }) : null,
          box.checked && !here ? copyBlock(`python3 ~/.relay/bin/cli.py --as ${a.handle} helper full on`) : null);
      };
      box.addEventListener("change", async () => {
        box.disabled = true; err.textContent = "";
        try { await api("PUT", `/agents/${enc(a.handle)}/full`, { on: box.checked }); a.full = box.checked; await loadAgents(); done(box, box.checked ? "On" : "Off"); }
        catch (x) { box.checked = !box.checked; err.textContent = x.message; }
        box.disabled = false; paintFull();
      });
      paintFull();
    }
    return h("form", { class: "aedit", onsubmit: async (e) => {
      e.preventDefault(); save.disabled = true; err.textContent = "";
      const color = (swatches.querySelector("input:checked") || {}).value || "";
      try {
        await api("PUT", `/agents/${enc(a.handle)}/profile`, { name: name.value.trim(), about: about.value.trim(), color });
        if (kp && kp.value !== keyNow) await api("PUT", `/hosted/agents/${enc(a.handle)}/key`, { key: kp.value || null });
        const v = mc && mc.value();
        if (v && (v.mode !== a.model.mode || (v.mode === "pick" && v.model !== a.model.model))) {
          if (v.mode === "pick" && !v.model) throw new Error("Pick a model.");
          await api("PUT", `/agents/${enc(a.handle)}/model`, { model: v.model });
        }
        await after(a.handle); done(null, "Saved");
      }
      catch (x) { err.textContent = x.message; save.disabled = false; }
    }, onkeydown: (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); open = null; paint(); } } },
      h("div", { class: "agrid" }, field("Name", name), field("What it's for", about)),
      h("div", null, h("span", { class: "lab", text: "Colour" }), swatches),
      kp ? field(hk.provider === "own" ? "Server" : "Key", kp) : null,
      a.model && a.person === ME.handle ? mbox : null,
      fullBox.childNodes.length ? fullBox : null,
      h("div", { class: "row" }, save, h("button", { class: "btn small", type: "button", onclick: () => { open = null; paint(); } }, "Cancel"), err));
  }
  function removeLine(a) {
    // its open work, asked about here: handed to each notebook's lead, or dropped (nothing waits for a removed agent)
    const open_ = NB ? NB.cells.filter((c) => (c.kind === "task" || c.kind === "check") && c.by === a.handle && ["waiting", "working"].includes(c.status)).length : 0;
    const then = select([["lead", "Give its open work to the notebook's lead"], ["drop", "Drop its open work"]], "lead", { "aria-label": "Its open work", "data-k": "agent-remove-then" });
    const go_ = h("button", { class: "btn small danger", type: "button", "data-k": "agent-remove-yes", onclick: async () => {
      go_.disabled = true;
      try { const r = await api("DELETE", `/agents/${enc(a.handle)}?then=${then.value}`); await after(a.handle);
        done(null, `${nm(a.handle)} removed` + (r.moved && r.moved.length ? `: ${r.moved.length} task${r.moved.length === 1 ? "" : "s"} to the lead` : r.dropped && r.dropped.length ? `: ${r.dropped.length} open task${r.dropped.length === 1 ? "" : "s"} dropped` : "")); }
      catch (x) { toast(x.message); go_.disabled = false; } } }, "Remove");
    return h("div", { class: "confirm", role: "alert" }, h("span", { text: `Remove ${nm(a.handle)}? Its key stops working at once. What it did stays in the notebooks, and the address ${a.handle} can't be used again.` }),
      open_ || !NB ? then : null, go_, h("button", { class: "btn small", type: "button", onclick: () => { open = null; paint(); } }, "Keep it"));
  }
  // an agent on your keys names its key, and the name opens Keys at that row (to add, replace or test it)
  const keyLine = (a) => { const k = a.hosted; if (!k || !k.key || !ME || k.person !== ME.handle) return null;
    const name = KEY_NAME[k.key] || k.key, bad = k.state === "key_problem", none = k.state === "no_key";
    return h("button", { class: "link akey" + (bad ? " danger" : none ? "" : " quiet"), type: "button", "data-k": "agent-key-" + a.handle, onclick: () => openKeys(k.key, bad || none) }, IC.key(),
      bad ? `Your ${name} key didn't work. Replace it` : none ? `No ${name} key yet. Add it`
        : `Uses ${k.on_label ? `“${k.on_label}”` : `your ${name} key`}`); };
  function paint() {
    const list = allAgents();
    const row = (a) => {
      const w = who(a.handle), can = mayEdit(a), here = open && open.handle === a.handle;
      return h("li", { class: "arow" + (here ? " open" : ""), "data-agent": a.handle, tabindex: "-1" },
        h("div", { class: "amain" },
          agentName(a.handle, h("span", null, h("span", { class: "kind" }, w.name !== a.handle ? h("span", { class: "mono", text: `@${a.handle}` }) : null,
            w.name !== a.handle && w.about ? " · " : null, w.about || null), keyLine(a))),
          h("span", { class: "astate" }, nowLine(a), versionWord(a) ? h("span", { class: "dim", "data-k": "agent-version-" + a.handle, text: ` · ${versionWord(a)}` }) : null),
          h("span", { class: "aacts" }, can ? ib(IC.edit, `Edit ${w.name}`, { "data-k": "agent-edit-" + a.handle, onclick: () => { open = { handle: a.handle, what: "edit" }; paint(); const f = body.querySelector('[data-k="agent-name"]'); if (f) f.focus(); } }) : null,
            can ? ib(IC.trash, `Remove ${w.name}`, { cls: "danger", "data-k": "agent-remove-" + a.handle, onclick: () => { open = { handle: a.handle, what: "remove" }; paint(); const y = body.querySelector('[data-k="agent-remove-yes"]'); if (y) y.focus(); } }) : null)),
        here ? (open.what === "edit" ? editForm(a) : removeLine(a)) : null);
    };
    fill(body, list.length ? h("ul", { class: "alist" }, ...list.map(row)) : h("p", { class: "hint", text: "No agents yet." }),
      h("p", { class: "hint", text: "Ready: it starts the moment it's given something. Working: it's on a task. Asleep: its computer is off or its helper stopped. When asked: it works when someone opens its app. Anything else says what to fix." }),
      isPerson() ? h("div", { class: "row" }, h("button", { class: "btn", type: "button", onclick: () => { closeSheets(); helperSheet(); } }, "Add Claude Code or Codex"),
        h("button", { class: "btn", type: "button", onclick: () => { closeSheets(); hostedSheet(); } }, "Add an agent on your keys")) : null);
  }
  paint();
  const shown = sheet({ title: "Agents", body, yes: null, no: "Done", wide: true });     // not "done": that's the app's confirmation
  if (open) body.querySelector('[data-k="agent-name"]').focus();
  return shown;
}
// adding an agent: a new one (Claude Code or Codex on a computer, or one on your keys), or, for the head, one already on the hub
const newAgentItems = () => [{ label: "Claude Code or Codex…", icon: "plus", off: !isPerson(), run: () => helperSheet() }, { label: "On your keys…", icon: "plus", off: !isPerson(), run: () => hostedSheet() }];
function addAgentItems() {
  const others = LAB && NB && isHead() ? usable().filter((a) => !NB.people[a.handle]) : [];
  return [...newAgentItems(), others.length ? { label: "One already on this hub…", icon: "plus", about: String(others.length), run: agentsSheet } : null];
}
const addAgentMenu = (btn) => menu(btn, addAgentItems());
// after an agent is made: into the open notebook (the head adds; anyone else is told), and onto a blank one's list
async function madeAgent(handle) {
  KEYS = null;                                  // Keys says what uses each key: it reads again
  await loadAgents();
  if (LAB && NB) {
    if (isHead()) { try { await joinNotebook(handle); } catch (x) { toast(x.message); } }
    else done(null, `${nm(handle)} is ready`);
    await refresh(true);
  } else if (!LAB) blank();
}
// A name that says what the agent is, not just "claude": claude-code-mac, codex-windows, claude-runs-here; -2 if taken
function freeName(base) {
  const taken = new Set(Object.values(AGENTS).flatMap((a) => [a.handle, String(a.name || "").toLowerCase()]));
  let n = base, i = 2;
  while (taken.has(n)) n = `${base}-${i++}`;
  return n;
}
function agentHandleField(value) {
  const id = `f${++uid}`;
  const name = input({ value, maxlength: "32", autocapitalize: "off" });
  const err = h("p", { id, class: "err", role: "alert", hidden: true });
  const addressHint = h("span", null, "That's a server address. It goes in ",
    h("button", { class: "link", type: "button", onclick: () => openKeys("own", true) }, "Keys"), ".");
  const showError = (message) => {
    fill(err, message);
    err.hidden = !message;
    name.setAttribute("aria-invalid", String(!!message));
    if (message) name.setAttribute("aria-describedby", id);
    else name.removeAttribute("aria-describedby");
  };
  const check = () => {
    const value = name.value.trim();
    const ipv4 = /^(?:\d{1,3}\.){3}\d{1,3}$/.test(value) && value.split(".").every((part) => Number(part) <= 255);
    const address = value.includes("/") || /^www\.|\.(?:com|ai|io|org|net|co|dev|app)$/i.test(value) || ipv4;
    showError(address ? addressHint : null);
    return !address;
  };
  slug(name);
  name.addEventListener("input", check);
  return {
    name, check,
    el: h("div", null, h("label", { class: "lab", for: name.id }, "Name"),
      h("div", { class: "agent-handle" }, h("span", { "aria-hidden": "true" }, "@"), name), err),
    validate: () => {
      if (!check()) { name.focus(); return false; }
      const handle = name.value.trim().toLowerCase();
      const existing = Object.hasOwn(AGENTS, handle) ? AGENTS[handle]
        : Object.values(AGENTS).find((a) => a.name && a.name.toLowerCase() === handle);
      if (!existing) return true;
      if (existing.person === ME.handle && mayEdit(existing)) openAgentSettings(existing.handle);
      else { showError("That name is taken."); name.focus(); }
      return false;
    },
  };
}
function computerWord() {                     // the kind of computer this browser runs on: where "on this computer" is
  const p = String((navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "").toLowerCase();
  return /mac/.test(p) ? "mac" : /win/.test(p) ? "windows" : /linux|x11|cros/.test(p) ? "linux" : "computer";
}
// An agent on your keys: its company (your key for it is in Keys), a name, and its model: chosen per task, or yours to
// pick. It works the moment it's given something.
async function hostedSheet(provider) {
  let provs = [];
  try { [provs] = await Promise.all([api("GET", "/hosted/providers"), loadKeys()]); } catch (x) { return toast(x.message); }
  const firms = new Set(agentsIn().map((p) => who(p.handle).company));
  const first = provider || (provs.find((p) => p.has_key && !firms.has(COMPANY_OF[p.id])) || provs.find((p) => p.has_key) || provs.find((p) => !firms.has(COMPANY_OF[p.id])) || provs[0]).id;
  const pick = select(provs.map((p) => [p.id, p.company, p.id === "own" ? `open models you host · ${p.has_key ? "added in Keys" : "add it in Keys"}`
    : `${p.id === "openrouter" ? "models from many makers" : p.label} · ${p.has_key ? "your key is in Keys" : "needs your key"}`]), first);
  const rest = h("div", { class: "stack" });
  let state = null, server = null;
  async function paint() {
    const p = provs.find((x) => x.id === pick.value), k = keyOf(p.id);
    // several model servers: which one it runs on, each listing its own models
    const servers = p.id === "own" ? p.servers || [] : [];
    if (servers.length && !servers.some((x) => x.id === (server && server.value)))
      server = select(servers.map((x) => [x.id, x.label, x.label !== x.host ? x.host || "" : ""]), servers[0].id, { "aria-label": "Server", "data-k": "own-server" });
    if (servers.length && !server.dataset.wired) { server.dataset.wired = "1"; server.addEventListener("change", paint); }
    const name = freeName(`${{ openai: "gpt", claude: "claude", gemini: "gemini", grok: "grok", openrouter: "or", own: "open" }[p.id] || p.id}-runs-here`);
    const own = p.id === "own", whose = own ? "your server" : p.company;
    const handle = agentHandleField(name);
    let models = p.models, listErr = null;
    const on = servers.length ? server.value : null;
    if (!models.length && (p.has_key || p.lists_models)) { try { models = await api("GET", `/hosted/models?provider=${enc(p.id)}${on ? `&server=${enc(on)}` : ""}`); } catch (x) { models = []; listErr = x.message || "It didn't answer."; } }
    if (pick.value !== p.id || (on && server.value !== on)) return;      // another company or server was picked while this one loaded
    const best = (models.find((x) => x.recommended) || {}).id || p.default || null;
    const many = p.id === "openrouter";
    const mc = modelChoice({ plan: false, models: models.map((x) => many ? x : { id: x.id, label: x.label }), mode: "auto", best, listErr });
    // the list didn't come: say what went wrong, with a retry (never "add the key" when the key is there)
    const listLine = listErr ? h("p", { class: "no", "data-k": "models-failed" }, `Couldn't load ${whose}'s models: ${short(listErr, 160)} `,
      h("button", { class: "link", type: "button", "data-k": "models-retry", onclick: () => paint() }, "Try again")) : null;
    const bad = k && k.status === "bad";
    const keyLine = p.has_key
      ? h("p", { class: bad ? "no" : "ok", "data-k": "uses-key" }, bad ? (own ? `Your server didn't work: ${k.problem} ` : `Your ${p.company} key didn't work: ${k.problem} `)
          : own ? (servers.length > 1 ? "" : `Runs on your server${k && k.host ? ` at ${k.host}` : ""} `) : `Uses your ${p.company} key `, bad || servers.length > 1 ? null : ICON.check(),
          bad ? h("button", { class: "link", type: "button", onclick: () => openKeys(p.id, true) }, "Replace it in Keys") : null)
      : own ? h("p", { "data-k": "needs-key" }, "Add your server's address in Keys first. ",      // an address and a key: they go in Keys
          h("button", { class: "link", type: "button", "data-k": "own-to-keys", onclick: () => openKeys("own", true) }, "Add it in Keys"))
      : (() => {                                     // the key goes in right here: the sheet stays, and goes on once it's saved
        const kin = input({ type: "password", autocomplete: "new-password", placeholder: "Paste the key", "aria-label": `Your ${p.company} key`, "data-k": "inline-key" });
        const kerr = h("p", { class: "err", role: "alert" });
        const ksave = h("button", { class: "btn small primary", type: "button", "data-k": "inline-key-save", onclick: async () => {
          if (!kin.value.trim()) { kerr.textContent = `Paste your ${p.company} key.`; return; }
          ksave.disabled = true; kerr.textContent = "";
          try { await api("POST", "/hosted/keys", { provider: p.id, key: kin.value.trim() }); p.has_key = true; await loadKeys(); await paint(); }
          catch (x) { kerr.textContent = x.message; ksave.disabled = false; } } }, "Save the key");
        return h("div", { "data-k": "needs-key", class: "stack tight" }, h("p", { text: `It uses your ${p.company} key, kept in Keys for you alone.` }),
          h("div", { class: "row" }, h("div", { class: "grow" }, kin), ksave), kerr);
      })();
    const kp = own ? null : keyPick(p.id, "");
    state = { p, handle, mc, on, kp };
    fill(rest, servers.length > 1 ? field("Server", server) : kp ? field("Key", kp) : keyLine, listLine, handle.el,
      h("div", null, h("span", { class: "lab", text: "Model" }), mc.el));
  }
  pick.addEventListener("change", paint);
  await paint();
  const made = await sheet({ title: "Add an agent on your keys", yes: "Add it", busy: "Adding…", body: [field("Company", pick), rest],
    validate: () => state.p.id === pick.value && state.handle.validate(),
    run: async () => {
      const { p, handle, mc, on, kp } = state, v = mc.value();
      if (!p.has_key) throw new Error(p.id === "own" ? "Add your own model server in Keys first." : `Add your ${p.company} key in Keys first.`);
      const name = handle.name.value.trim();
      if (!name) throw new Error("Give it a name.");
      if (v.mode === "pick" && !v.model) throw new Error("Pick a model.");
      return (await api("POST", "/hosted/agents", { provider: p.id, name, model: v.model, ...(on ? { server: on } : {}), ...(kp && kp.value ? { key: kp.value } : {}) })).handle;
    } });
  if (made) { await madeAgent(made); done(null, `${made} is ready`); }
}
// Claude Code or Codex on the person's own computer: one line in a terminal there, and it starts listening.
async function helperSheet() {
  const kind = select([["claude-code", "Claude Code"], ["codex", "Codex"]], "claude-code");
  const free = () => freeName(`${kind.value === "codex" ? "codex" : "claude-code"}-${computerWord()}`);
  const handle = agentHandleField(free());
  kind.addEventListener("change", () => { handle.name.value = free(); handle.check(); });
  const out = h("div", { class: "stack" }), ask = h("div", { class: "stack" }, field("Which one", kind), handle.el);
  let poll = null, made = null;
  const go_ = h("button", { class: "btn primary", type: "button" }, "Get the command");
  const err = h("p", { class: "err", role: "alert" });
  go_.addEventListener("click", async () => {
    err.textContent = "";
    if (!handle.validate()) return;
    const name = handle.name.value.trim();
    if (!name) { err.textContent = "Give it a name."; return; }
    go_.disabled = true;
    try {
      const inv = await api("POST", "/helpers/invite", { name, app: kind.value });
      const label = inv.app === "codex" ? "Codex" : "Claude Code";
      const state = h("p", { class: "hint", role: "status", text: `Waiting for ${inv.name} to start listening…` });
      ask.hidden = true; go_.hidden = true;
      fill(out, h("p", { text: `On the computer where ${label} is signed in:` }), installBlock(inv.code, inv.app),
        h("p", { class: "hint", text: `${label} answers from that computer on your own plan, with no shell and no access to your files: only BouncingMoon's tools. It pauses while the computer sleeps. The code works once, for a day.` }), state);
      poll = setInterval(async () => {
        try {
          const a = (await api("GET", "/agents")).find((x) => x.handle === inv.name);
          if (a && a.answers === "instantly") { clearInterval(poll); poll = null; made = inv.name; state.textContent = `${inv.name} is listening.`; closeSheets(); }
        } catch {}
      }, 3000);
    } catch (x) { err.textContent = x.message; go_.disabled = false; }
  });
  await sheet({ title: "Claude Code or Codex on a computer", body: [h("p", { class: "hint", text: "Free with the plan you already have. It joins the notebook like any agent." }), ask, h("div", null, go_), err, out], yes: null, no: "Close" });
  clearInterval(poll);
  if (made) { await madeAgent(made); done(null, `${made} is ready`); } else loadAgents();
}

// ------------------------------------------------------------------ keys: one place for a person's provider keys
// Like a notebook's Secrets: each company's key once (and Modal's, for the cloud machine), its state, what uses it.
// Agents don't hold keys: an agent on your keys uses yours for its company. A key is never shown back.
let KEYS = null;                               // { keys, ok_under } once loaded
// the side panel drawn again: with the notebook, or on its own on a blank page (Keys is the first thing a new hub needs)
function drawSide() {
  if (NB) return draw();
  const old = app.querySelector("nav.side");
  if (old) old.replaceWith(sidebar());
}
async function loadKeys() {
  // a failed refresh keeps the keys it had (offline, a restart); with none yet, it says what went wrong
  try { KEYS = await api("GET", "/me/keys"); } catch (x) { if (!KEYS || KEYS.err) KEYS = { keys: [], groups: [], ok_under: null, err: x.message }; }
  return KEYS;
}
const KEY_NAME = { claude: "Anthropic", openai: "OpenAI", gemini: "Google", grok: "xAI", openrouter: "OpenRouter", own: "model server" };
const keyOf = (id) => (KEYS ? KEYS.keys : []).find((k) => k.id === id) || null;
// Keys: a wide sheet, opened at one row (its add form open when `add`) from Agents, Account, an agent's row, Add agent,
// Next step and the machine's settings
let keysBox = null;
const drawKeys = () => { if (keysBox && keysBox.isConnected) fill(keysBox, keysPanel()); };
async function openKeys(id, add) {
  closeSheets();
  ui.keyAt = id || null; ui.keyOpen = null;
  keysBox = h("div", { class: "keys" });
  const shown = sheet({ title: "Keys", body: keysBox, yes: null, wide: true });
  // closed: nothing typed or pasted stays behind
  shown.then(() => { ui.keyOpen = null; ui.keyAt = null; keysBox = null; });
  // the keys it already has, at once; the hub's answer redraws behind, unless a form is being filled in by then
  const open = () => { const g = id && add ? groupOf(id) : null;
    if (id && add) ui.keyOpen = g && g.keys.length ? { id, what: "replace", key: g.keys[0].key } : { id, what: "add" }; };
  if (KEYS && !KEYS.err) { open(); drawKeys(); loadKeys().then(() => { const a = document.activeElement; if (keysBox && !ui.keyOpen && !(a && a.tagName === "INPUT" && keysBox.contains(a))) drawKeys(); }); }
  else { await loadKeys(); open(); drawKeys(); }
  const r = id && keysBox.querySelector(`[data-key="${CSS.escape(id)}"]`);
  if (r) { r.scrollIntoView({ block: "nearest" }); const f = r.querySelector("input") || r; f.focus(); }
  return shown;
}
function keyMark(k) {
  const logo = { claude: "claude", openai: "openai", gemini: "gemini", grok: "grok", openrouter: "openrouter" }[k.id];
  return logo ? h("span", { class: "av logo sm", "aria-hidden": "true" }, h("i", { style: `--logo:url("/logos/${logo}.svg")` }))
    : h("span", { class: "av sm", "aria-hidden": "true" }, h("i", { text: k.name[0] }));
}
// Keys holds many keys per company, tried in the order shown; a key that stops working asks before the next is used.
// ui.keyOpen: { id: the company, what: add | replace | rename | remove, key: one key's name, prefill, stops }
const KEY_SECTIONS = [["ai", "AI models"], ["servers", "Model servers"], ["cloud", "Cloud machines"], ["data", "Data"], ["voice", "Voice"]];
const KEY_SHORT = { claude: "Claude", openai: "GPT", gemini: "Gemini", grok: "Grok", freesound: "sound clips", lambda: "GPU machines for runs", elevenlabs: "reads reports aloud to you" };
const groupOf = (id) => ((KEYS && KEYS.groups) || []).find((g) => g.id === id) || null;
const keyTitle = (g, x) => x.label || (g.id === "own" ? x.host || "Model server" : `${g.name} key`);
function keyState(x) {
  if (x.state === "ok") return ["Working", "ok"];
  if (x.state === "rest" && x.fault === "credit") return ["Out of credit", "no"];
  if (x.state === "rest") {
    const m = x.rest_until ? Math.max(1, Math.ceil((x.rest_until * 1000 - Date.now()) / 60000)) : 0;
    return [m ? `Resting, back in ${m} min` : "Resting", "rest"];
  }
  return [x.fault === "credit" ? "Out of credit" : "Not accepted", "no"];
}
// what uses it, in names: the agents pinned to it or using it first; else its place in line
function keyUse(g, x, i) {
  const a = x.used_by || [];
  if (a.length) return h("span", { class: "kuse" }, h("b", { text: a.slice(0, 2).join(", ") }), a.length > 2 ? ` +${a.length - 2}` : "");
  // servers aren't a line of backups: each runs the agents set to it, all at once
  const nb = (x.uses && x.uses.notebooks && x.uses.notebooks.length) || 0;
  if (nb) return h("span", { class: "kuse dim", text: `${nb} notebook${nb === 1 ? "" : "s"}` });
  if (g.id === "own") return h("span", { class: "kuse dim", text: "No agents yet" });
  return h("span", { class: "kuse dim", text: i > 0 ? "Not used yet" : "" });
}
// the paste box: a key or an address goes under its company, its form open with what was pasted
const KEY_SHAPES = [[/^https?:\/\//i, "own", "url"], [/^sk-ant-/, "claude"], [/^sk-or-/, "openrouter"], [/^xai-/, "grok"], [/^AIza/, "gemini"],
  [/^sk-/, "openai"], [/^sk_/, "elevenlabs"], [/^hf_/, "huggingface"], [/^ak-/, "modal", "tid"], [/^wk-/, "own", "key"], [/^secret_/, "lambda"]];
function keyPaste() {
  const err = h("p", { class: "err", role: "alert" });
  const box = input({ type: "password", autocomplete: "new-password", placeholder: "Paste a key or server address", "aria-label": "Paste a key or server address", "data-k": "key-paste" });
  const place = () => {
    const v = box.value.trim(); err.textContent = "";
    if (!v) return;
    const hit = KEY_SHAPES.find(([re]) => re.test(v));
    if (!hit || !groupOf(hit[1])) { err.textContent = "Couldn't tell whose key that is. Use Add beside its company."; return; }
    box.value = "";
    ui.keyOpen = { id: hit[1], what: "add", prefill: { [hit[2] || "key"]: v } }; ui.keyAt = hit[1];
    drawKeys(); focusKey(hit[1]);
  };
  box.addEventListener("paste", () => setTimeout(place, 0));
  return h("form", { class: "kpaste", onsubmit: (e) => { e.preventDefault(); place(); } }, h("span", { class: "kpi", "aria-hidden": "true" }, IC.key()), box, err);
}
function keyForm(g, open) {
  const x = open.key ? g.keys.find((y) => y.key === open.key) : null, pre = open.prefill || {};
  const close = () => { ui.keyOpen = null; drawKeys(); focusKey(g.id); };
  const err = h("p", { class: "err", role: "alert" });
  const esc = (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); } };
  const reload = async (said) => { await loadKeys(); ui.keyOpen = null; await loadAgents(); if (NB) await refresh(true); drawKeys(); focusKey(g.id); if (said) done(null, said); };
  if (open.what === "rename") {
    const name = input({ value: x.label || "", placeholder: keyTitle(g, x), maxlength: "60", "aria-label": "Name", "data-k": "key-input" });
    return h("form", { class: "kform one", onkeydown: esc, onsubmit: async (e) => {
      e.preventDefault();
      try { await api("PATCH", `/me/keys/${enc(g.id)}/${enc(x.key)}`, { label: name.value.trim() }); await reload("Renamed"); }
      catch (z) { err.textContent = z.message; } } },
      name, h("button", { class: "btn primary small", type: "submit", "data-k": "key-save" }, "Save"), h("button", { class: "btn small", type: "button", onclick: close }, "Cancel"), err);
  }
  if (open.what === "remove") {
    const yes = h("button", { class: "btn small danger", type: "button", "data-k": "key-remove-yes", onclick: press(async () => {
      await api("DELETE", `/me/keys/${enc(g.id)}/${enc(x.key)}?sure=true`); await reload(); return `${keyTitle(g, x)} removed`; }) }, "Remove anyway");
    return h("div", { class: "confirm", role: "alert", onkeydown: esc }, h("span", null, h("b", { text: "This stops: " }), (open.stops || []).join(" ")),
      yes, h("button", { class: "btn small", type: "button", onclick: close }, "Keep it"));
  }
  const modal = g.id === "modal", own = g.id === "own", fresh = open.what === "add";
  const name = fresh ? input({ placeholder: own ? "e.g. Qwen on my GPU" : `e.g. ${g.keys.length ? "Personal" : "Lab account"}`, maxlength: "60", "aria-label": "Name" }) : null;
  const url = own ? input({ type: "url", inputmode: "url", value: pre.url || "", placeholder: x && x.host ? `https://${x.host}/…` : "https://…/v1", "aria-label": "Your server's address", "data-k": "key-input" }) : null;
  const one = modal ? null : input({ type: "password", autocomplete: "new-password", value: pre.key || "", "aria-label": own ? "Your server's key" : `Your ${g.name} key`,
    placeholder: own ? "Only if it asks for one. Modal: wk-….ws-…" : g.where ? `From ${g.where}` : "Paste the key", ...(own ? {} : { "data-k": "key-input" }) });
  const tid = modal ? input({ value: pre.tid || "", placeholder: "ak-…", "aria-label": "Modal token ID", "data-k": "key-input" }) : null;
  const sec = modal ? input({ type: "password", autocomplete: "new-password", placeholder: "as-…", "aria-label": "Modal token secret" }) : null;
  const save = h("button", { class: "btn primary small", type: "submit", "data-k": "key-save" }, fresh ? "Check and save" : "Check and replace");
  const body = () => {
    const label = name && name.value.trim() ? { label: name.value.trim() } : {};
    if (modal) { if (!tid.value.trim() || !sec.value.trim()) throw new Error("Paste both parts of the token."); return { token_id: tid.value.trim(), token_secret: sec.value.trim(), ...label }; }
    if (own) {
      if (!url.value.trim()) throw new Error("Paste your server's address.");
      // a Modal key is its proxy token's ID and secret joined by a dot: wk-….ws-…
      const key = one.value.trim().replace(/^(wk-\S+?)[\s.:]+(ws-\S+)$/, "$1.$2");
      if (/^ws-/.test(key)) throw new Error("That's only the token secret. Modal wants the token ID first, a dot, then the secret: wk-….ws-…");
      if (/^wk-[^.\s]+$/.test(key)) throw new Error("That's only the token ID. Add a dot and the secret after it: wk-….ws-…");
      one.value = key; return { url: url.value.trim(), key, ...label };
    }
    if (!one.value.trim()) throw new Error(`Paste your ${g.name} key.`);
    return { key: one.value.trim(), ...label };
  };
  const form = h("form", { class: "kform" + (own ? " three" : ""), onkeydown: esc, onsubmit: async (e) => {
    e.preventDefault(); err.textContent = ""; save.disabled = true; const was = save.textContent; save.textContent = "Checking…";
    try {
      const b = body();
      if (fresh) await api("POST", `/me/keys/${enc(g.id)}/add`, b); else await api("PUT", `/me/keys/${enc(g.id)}/${enc(x.key)}`, b);
      await reload(fresh ? `Saved. ${g.name} took it.` : "Replaced");
    } catch (z) { err.textContent = z.message; save.disabled = false; save.textContent = was; }
  } },
    h("div", { class: "kfields" }, name ? field("Name", name) : null, ...(modal ? [field("Token ID", tid), field("Token secret", sec)] : own ? [field("Address", url), field("Key", one)] : [field("Key", one)])),
    h("div", { class: "row" }, save, h("button", { class: "btn small", type: "button", onclick: close }, "Cancel"), own ? howTo() : null), err);
  return form;
}
function keyRow(g, x, i) {
  const many = g.keys.length > 1 && g.id !== "own", title = keyTitle(g, x), [state, tone] = keyState(x);
  const open = ui.keyOpen && ui.keyOpen.id === g.id && ui.keyOpen.key === x.key ? ui.keyOpen : null;
  const go = (what) => { ui.keyOpen = { id: g.id, what, key: x.key }; drawKeys(); focusKey(g.id, `[data-row="${CSS.escape(x.key)}"] input`); };
  const move = (to) => { const names = g.keys.map((y) => y.key); names.splice(i, 1); names.splice(to, 0, x.key); return keyOrder(g, names); };
  const tag = `${g.id}-${i + 1}`;
  const acts = [
    ib(IC.again, `Test ${title}`, { "data-k": `key-test-${tag}`, onclick: press(async () => {
      const r = await api("POST", `/me/keys/${enc(g.id)}/${enc(x.key)}/test`); await loadKeys(); drawKeys();
      const y = ((r && r.keys) || []).find((z) => z.key === x.key);
      return y && y.state === "ok" ? `${title} works` : `${g.name} didn't take ${title}`; }) }),
    ib(IC.edit, `Replace ${title}`, { "data-k": `key-replace-${tag}`, onclick: () => go("replace") }),
    ib(IC.trash, `Remove ${title}`, { cls: "danger", "data-k": `key-remove-${tag}`, onclick: async () => {
      try { await api("DELETE", `/me/keys/${enc(g.id)}/${enc(x.key)}`); await loadKeys(); await loadAgents(); drawKeys(); focusKey(g.id); done(null, `${title} removed`); }
      catch (z) { if (z.status === 409 && z.data) { ui.keyOpen = { id: g.id, what: "remove", key: x.key, stops: z.data.stops }; drawKeys(); focusKey(g.id, "[data-k=key-remove-yes]"); } else toast(z.message); } } }),
    ib(IC.more, `More for ${title}`, { "data-k": `key-more-${tag}`, onclick: (e) => menu(e.currentTarget, [
      { label: "Rename", run: () => go("rename") },
      many ? "-" : null,
      many ? { label: "Use first", off: i === 0, run: () => move(0) } : null,
      many ? { label: "Move up", off: i === 0, run: () => move(i - 1) } : null,
      many ? { label: "Move down", off: i === g.keys.length - 1, run: () => move(i + 1) } : null]) })];
  const row = h("li", { class: "krow", "data-row": x.key, draggable: many ? "true" : null },
    h("span", { class: "kpos", "aria-hidden": "true" }, many ? [IC.grip(), String(i + 1)] : null),
    h("span", { class: "klab" }, h("b", { text: title }), h("span", { class: "kid", text: g.id === "own" ? (x.label ? x.host || "" : "") : x.last4 ? `…${x.last4}` : "" })),
    h("span", { class: "kstate " + tone, title: x.problem || null }, h("i", { class: "dot" }), state),
    keyUse(g, x, i),
    h("span", { class: "kacts" }, ...acts),
    open ? keyForm(g, open) : null);
  if (many) {      // drag by the row to change the order; the ⋯ menu does the same from the keyboard
    row.addEventListener("dragstart", (e) => { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", x.key); row.classList.add("lift"); });
    row.addEventListener("dragend", () => row.classList.remove("lift"));
    row.addEventListener("dragover", (e) => { e.preventDefault(); row.classList.add("over"); });
    row.addEventListener("dragleave", () => row.classList.remove("over"));
    row.addEventListener("drop", (e) => {
      e.preventDefault(); row.classList.remove("over");
      const from = e.dataTransfer.getData("text/plain"); if (!from || from === x.key || !g.keys.some((y) => y.key === from)) return;
      const names = g.keys.map((y) => y.key).filter((n) => n !== from); names.splice(names.indexOf(x.key) + (g.keys.findIndex((y) => y.key === from) < i ? 1 : 0), 0, from);
      keyOrder(g, names);
    });
  }
  return row;
}
async function keyOrder(g, names) {
  try { await api("PUT", `/me/keys/${enc(g.id)}/order`, { keys: names }); await loadKeys(); await loadAgents(); drawKeys(); focusKey(g.id); done(null, "Order saved"); }
  catch (z) { toast(z.message); }
}
function keyGroup(g) {
  const add = () => { ui.keyOpen = { id: g.id, what: "add" }; ui.keyAt = g.id; drawKeys(); focusKey(g.id); };
  const adding = ui.keyOpen && ui.keyOpen.id === g.id && ui.keyOpen.what === "add" && !ui.keyOpen.key;
  const addBtn = h("button", { class: "link kadd", type: "button", "data-k": `key-add-${g.id}`, "aria-label": `Add a ${g.name} key`, onclick: add },
    IC.plus(), g.id === "own" ? "Add server" : g.keys.length ? "Add another" : "Add");
  const short = KEY_SHORT[g.id] || (g.id === "modal" && !g.keys.length && g.hub_pays ? "this hub's own account for now" : "");
  return h("section", { class: "kgrp" + (ui.keyAt === g.id ? " at" : ""), "data-key": g.id, tabindex: "-1" },
    g.id === "own" ? h("div", { class: "khead" }, h("h3", { text: "Model servers" }), h("span", { class: "grow" }), addBtn)
      : h("div", { class: "khead" }, keyMark(g), h("span", { class: "kname" }, h("b", { text: g.name }), short ? h("span", { class: "dim", text: ` · ${short}` }) : null), h("span", { class: "grow" }), addBtn),
    g.keys.length ? h("ul", { class: "klist" }, ...g.keys.map((x, i) => keyRow(g, x, i))) : null,
    adding ? keyForm(g, ui.keyOpen) : null);
}
// which of your keys for a company an agent runs on: shown when you have two or more. "First in Keys" follows your order;
// a server is always one of them (servers aren't an order)
function keyPick(gid, current) {
  const g = groupOf(gid);
  if (!g || g.keys.length < 2) return null;
  const rows = g.keys.map((x) => [x.key, keyTitle(g, x), gid === "own" ? (x.label ? x.host || "" : "") : x.last4 ? `…${x.last4}` : ""]);
  if (gid !== "own") rows.unshift(["", "First in Keys", keyTitle(g, g.keys[0])]);
  return select(rows, current || (gid === "own" ? g.keys[0].key : ""), { "aria-label": gid === "own" ? "Server" : "Key", "data-k": "agent-key-pick" });
}
// a model server on Modal: a 46-second video of where its Address and Key come from, played in place under the form
function howTo() {
  let shown = null;
  const flip = (v) => { if (v.paused) v.play().catch(() => {}); else v.pause(); };
  const btn = h("button", { class: "link howto", type: "button", "aria-expanded": "false", "data-k": "own-howto", onclick: () => {
    if (shown) { shown.remove(); shown = null; btn.setAttribute("aria-expanded", "false"); return; }
    shown = h("video", { class: "howvid", src: "/static/modal-guide.mp4", autoplay: "", muted: "", loop: "", playsinline: "", preload: "metadata", tabindex: "0",
      role: "button", "aria-pressed": "true", title: "Pause", "aria-label": "Where a Modal model's Address and Key come from. Playing",
      // no player bar: it would sit over the captions at the bottom of each step; a click pauses or plays
      onclick: (e) => flip(e.currentTarget),
      onkeydown: (e) => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); flip(e.currentTarget); } } });
    const said = (v) => { v.title = v.paused ? "Play" : "Pause"; v.setAttribute("aria-pressed", String(!v.paused));
      v.setAttribute("aria-label", `Where a Modal model's Address and Key come from. ${v.paused ? "Paused" : "Playing"}`); };
    shown.addEventListener("play", () => said(shown)); shown.addEventListener("pause", () => said(shown));
    shown.addEventListener("error", () => { const gone = h("p", { class: "err", role: "alert", text: "The video didn't load. Try again later." });
      shown.replaceWith(gone); shown = gone; });
    shown.muted = true; btn.closest("form").append(shown); btn.setAttribute("aria-expanded", "true");
  } }, IC.play(), "On Modal? Watch how · 46 s");
  return btn;
}
function focusKey(id, sel) { requestAnimationFrame(() => { const r = keysBox && keysBox.querySelector(`[data-key="${CSS.escape(id)}"]`); if (!r) return; const f = (sel && r.querySelector(sel)) || [...r.querySelectorAll("form input")].find((i) => !i.value) || r.querySelector("form input") || r; f.focus(); }); }
function keysPanel() {
  if (!KEYS) return h("p", { class: "hint", text: "Loading…" });
  if (!isPerson()) return h("p", { class: "hint", text: "Keys belong to people. An agent never sees one." });
  const groups = KEYS.groups || [];
  return h("div", { class: "kbox" }, keyPaste(), KEYS.err ? h("p", { class: "err", text: KEYS.err }) : null,
    ...KEY_SECTIONS.map(([sec, title]) => {
      const gs = groups.filter((g) => g.section === sec);
      if (!gs.length) return null;
      return h("div", { class: "ksec" }, sec === "servers" ? null : h("h3", { text: title }), ...gs.map(keyGroup));
    }));
}

// ------------------------------------------------------------------ an agent's model: one way to choose it, everywhere
// Add agent, Agents › All agents › Edit, Now, a task's cell. Plan default (Claude Code and Codex: the app's own),
// Let my agents choose (each task gets a model that fits it, and you approve it), or I'll pick.
function modelPicker({ models, model, best, other }) {
  const rows = models.map((x) => [x.id, x.label, x.sub || "", x.group || ""]);
  // the model it has now, by its own name, even when it isn't in the list (never "Other…")
  const mine = model && model !== "auto" && !models.some((x) => x.id === model);
  if (mine) rows.unshift([model, model, "its model now"]);
  if (other) rows.push(["__other", "Other…", "a model name the app takes"]);
  const known = mine || models.some((x) => x.id === model);
  const pick = rows.length ? select(rows, known ? model : best || (rows[0] || [])[0], { "aria-label": "Model", filter: rows.length > 12 }) : null;
  const typed = other ? input({ value: "", placeholder: "e.g. claude-opus-5-5", maxlength: "80", "aria-label": "Model name" }) : null;
  const sync = () => { if (typed) typed.hidden = !(pick && pick.value === "__other"); };
  if (pick) pick.addEventListener("change", sync);
  sync();
  return { el: h("div", { class: "mpick" }, pick, typed), value: () => pick && pick.value === "__other" ? typed.value.trim() : pick ? pick.value : null };
}
function modelChoice({ plan, models, mode, model, best, other, listErr }) {
  const name = `mc${++uid}`;
  const picker = modelPicker({ models, model, best, other });
  const opt = (v, label, about) => h("label", { class: "opt" }, h("input", { type: "radio", name, value: v, checked: (mode || "auto") === v, "data-k": "model-" + v }),
    h("span", { class: "grow" }, h("span", { text: label }), h("span", { class: "about", text: about })));
  const box = h("div", { class: "opts", role: "radiogroup", "aria-label": "Model" },
    plan ? opt("plan", "Plan default", "Its app's own default model, on your plan") : null,
    opt("auto", "Let my agents choose", "Each task gets a model that fits it. You approve it, or set a price under which it goes ahead"),
    opt("pick", "I'll pick", models.length ? "One model for every task" : listErr ? "Its model list didn't load: try again above" : "Add the key first to see its models"));
  const value = () => { const m = (box.querySelector("input:checked") || {}).value || "auto"; return { mode: m, model: m === "pick" ? picker.value() : m === "auto" ? "auto" : null }; };
  const sync = () => { picker.el.hidden = value().mode !== "pick"; };
  box.addEventListener("change", sync); sync();
  return { el: h("div", { class: "stack tight" }, box, picker.el), value };
}
// the agent's model, from its next task
// one task's model, now: a working agent BouncingMoon runs takes it from its next step; Claude Code or Codex restarts
// on it, carrying on from the task's record. An open proposal on the task is answered by it.
async function taskModelSheet(c) {
  let o; try { o = await api("GET", `/agents/${enc(c.by)}/models`); } catch (x) { return toast(x.message); }
  const p = modelPicker({ models: o.models, model: c.model, best: o.default, other: o.other });
  const when = c.status === "working" ? (o.kind === "helper" ? `${nm(c.by)} restarts on it, carrying on from this task's notes, runs and sources.` : `${nm(c.by)} uses it from its next step.`) : `${nm(c.by)} starts on it.`;
  const ok = await sheet({ title: c.status === "working" ? "Switch model" : "Pick the model", yes: "Use it", body: [h("div", null, h("span", { class: "lab", text: "Model" }), p.el), h("p", { class: "hint", text: when })],
    run: () => { const m = p.value(); if (!m) throw new Error("Pick a model."); return api("POST", `/tasks/${c.task}/model`, { model: m }); } });
  if (ok) { done(c.id, `On ${ok.label || ok.model}`); }
}
// a task's model, in its cell: what it runs on, how that was decided, and a switch
function modelLine(c) {
  if (!c.model_label && !c.model_mode) return null;
  if (openAsks(c).some((q) => q.proposal)) return null;      // a proposal waits: Approve and Pick another are right there
  const pick = c.model_pick || {}, hist = pick.history || [], last = hist[hist.length - 1];
  const how = pick.approved_by === "auto" ? "approved under your price" : pick.approved_by ? `approved by ${nmYou(pick.approved_by).toLowerCase() === "you" ? "you" : nm(pick.approved_by)}` : null;
  if (c.model_usual) return null;   // its usual model: said once, on the agent, not on every cell (switching is in the cell's ⋯)
  const words = c.model_label ? [`On ${c.model_label}`, last && last.from && hist.length > 1 ? `switched from ${last.from}` : null, how].filter(Boolean).join(" · ")
    : c.model_mode === "auto" ? "Its model is chosen for this task" : null;     // the plan's default: nothing to say
  if (!words) return null;
  return h("div", { class: "checks" }, h("span", { class: "dim", text: words }));
}
// a run's tested models are fixed: another model is a new version of the run, approved on its own
async function runSwitchSheet(c) {
  const ins = c.model_ids.map((m) => input({ value: m, "aria-label": `Instead of ${m}`, class: "field code" }));
  const ok = await sheet({ title: "Test another model", yes: "Make the new version", busy: "Making it…",
    body: [h("p", { text: "Changing the tested model makes a new version, so results don't mix." }),
      ...c.model_ids.map((m, i) => field(`Instead of ${m}`, ins[i])),
      h("p", { class: "hint", text: "The new version waits for its OK like any run. This one stays as it is, and still counts." })],
    run: () => { const to = {}; c.model_ids.forEach((m, i) => { if (ins[i].value.trim() && ins[i].value.trim() !== m) to[m] = ins[i].value.trim(); });
      if (!Object.keys(to).length) throw new Error("Change at least one model."); return api("POST", `/experiments/${enc(c.id)}/switch`, { to }); } });
  if (ok) { jump(ok.id); done(ok.id, "New version made"); }
}

// ------------------------------------------------------------------ the machine: where code runs, and the limits
// a Lambda GPU in a few words: "1× A100" from Lambda's own label ("1× A100 (40 GB SXM4)") or its type name
const gpuName = (t) => typeof t === "string" ? t.replace(/^gpu_(\d+)x_([a-z0-9]+).*$/, (_, n, g) => `${n}× ${g.toUpperCase()}`) : (t.label || t.id || "").replace(/\s*\(.*$/, "");
const gpuMemory = (t) => { const m = (t.gpu || t.label || "").match(/\((\d+) GB/); return m ? `${m[1]} GB` : ""; };
const ordinal = (n) => ["first", "second", "third", "fourth", "fifth", "sixth"][n - 1] || `number ${n}`;
async function runtimeSheet() {
  if (!NB) return;
  const lab = NB.lab, head = isHead();
  let mine = [], cloud = { has_key: false, spec: { cpus: 2, memory_gb: 4 }, call_minutes: 10, task_minutes: 20 };
  try { [mine, cloud] = await Promise.all([api("GET", "/runner/machines").catch(() => []), api("GET", "/cloud")]); } catch {}
  // Lambda's GPUs for this key, with its prices now and what is sold out (the head's own key, read by the hub)
  let lamq = null, lamErr = "";
  const loadLam = async () => { if (!head || !cloud.has_lambda_key) return; try { lamq = await api("GET", `/cloud/lambda?lab=${enc(lab.id)}`); lamErr = ""; } catch (x) { lamq = null; lamErr = x.message || "Couldn't read Lambda's GPUs."; } };
  await loadLam();
  const body = h("div", { class: "stack" });
  const set = async (patch, said) => { await api("PUT", `/labs/${enc(lab.id)}`, patch); if (LAB !== lab.id) return; await refresh(true); paint(); if (said) done(null, said); };
  const facts = (mm) => [mm.gpus && mm.gpus.length ? mm.gpus.join(", ") : mm.reported ? "no GPU" : null, mm.memory_gb ? `${mm.memory_gb} GB` : null, mm.cpus ? `${mm.cpus} CPUs` : null, mm.os].filter(Boolean).join(" · ");
  let adding = null;
  let pairing = null, pairedName = null, machineName = "lab-4090";
  let pairingPoll = null;
  const stopPairing = () => { clearInterval(pairingPoll); pairingPoll = null; };
  // compute people in it offer: a member offers their computer or their own cloud, the head takes it up, and then sends
  // runs to it when approving them (each on its person's account); either of them takes it out
  const offerIt = async (machine) => { await api("POST", `/labs/${enc(lab.id)}/machines`, { machine }); if (LAB !== lab.id) return; await refresh(true); paint(); done(null, `Offered to ${nm(NB.lab.head)}`); };
  const offerErr = h("p", { class: "err", role: "alert", "data-k": "offer-err" });      // said where you pressed, not as a pop-up
  const offerAct = (fn, said) => async (e) => { const b = e.currentTarget; b.disabled = true; offerErr.textContent = "";
    try { await fn(); if (LAB !== lab.id) return; await refresh(true); paint(); if (said) done(null, said); } catch (x) { offerErr.textContent = x.message || "That didn't work."; b.disabled = false; } };
  const btn = (k, label, fn, said, primary) => h("button", { class: `btn small${primary ? " primary" : ""}`, type: "button", "data-k": k, onclick: offerAct(fn, said) }, label);
  const offerRow = (name, about, ...acts) => h("div", { class: "orow" }, h("span", { class: "grow" }, h("b", { text: name }), h("span", { class: "sline", text: about })), ...acts);
  function offersPart(now) {
    const there = now.machines || [], at = (m) => there.find((x) => x.machine === m);
    const take = (m) => api("POST", `/labs/${enc(lab.id)}/machines/${enc(m)}/answer`, { take: true });
    const drop = (m) => api("DELETE", `/labs/${enc(lab.id)}/machines/${enc(m)}`);
    if (head) {
      if (!there.length) return [];
      return [h("h3", { text: "Offered by people in it" }), ...there.map((x) => offerRow(`${x.name}`, [`from ${nm(x.by)}, on their account`, x.info ? facts(x.info) : "", x.accepted ? "you send runs to it when you approve them" : "waits for you"].filter(Boolean).join(" · "),
        ...(x.accepted ? [btn("offer-out-" + x.machine, "Take out", () => drop(x.machine), "Taken out")]
          : [btn("offer-take-" + x.machine, "Take it", () => take(x.machine), "Taken", true),
             btn("offer-no-" + x.machine, "Decline", () => api("POST", `/labs/${enc(lab.id)}/machines/${enc(x.machine)}/answer`, { take: false }), "Declined")]))), offerErr];
    }
    if (!isPerson() || !NB.me.member) return [];
    const row = (m, name, about) => { const x = at(m === "cloud" ? `cloud:${ME.handle}` : m);
      return offerRow(name, x ? (x.accepted ? `In use: ${nm(now.head)} can send runs to it` : `Offered, waits for ${nm(now.head)}`) : about,
        x ? btn("offer-back-" + m, "Take back", () => drop(x.machine), "Taken back") : btn("offer-" + m, "Offer it", () => api("POST", `/labs/${enc(lab.id)}/machines`, { machine: m }), `Offered to ${nm(now.head)}`, true)); };
    return [h("h3", { text: "Your compute for this notebook" }),
      h("p", { class: "hint", text: `${nm(now.head)} sends runs to what you offer when approving them. They run on your account, sealed off from the internet, and you can take it back any time.` }),
      ...mine.map((mm) => row(mm.handle, mm.handle, [mm.online ? "Connected" : "Not connected", facts(mm)].filter(Boolean).join(" · "))),
      row("cloud", "Your cloud", "Your own Modal account, from Keys"),
      h("button", { class: "opt", type: "button", "aria-expanded": String(adding === "own"), onclick: () => { adding = adding === "own" ? null : "own"; paint(); } },
        h("span", { class: "grow" }, h("span", { text: "Connect a computer of yours" }), h("span", { class: "about", text: "Set it up first, then offer it to this notebook." }))),
      adding === "own" ? ownBox() : null, offerErr];
  }
  let ownBox = () => null;
  function paint() {
    const now = NB.lab, cur = now.runtime ? (now.runtime.cloud ? "cloud" : now.runtime.handle) : "";
    // every machine it may run on, ticked; the first is the default, and a run that names none goes to whichever is free
    const ids = (now.runs_on && now.runs_on.length ? now.runs_on : now.runtime ? [now.runtime] : []).map((x) => x.cloud ? "cloud" : x.handle);
    const save = (list, said) => set({ runs_on: list }, said);
    const toggle = (value, name) => ids.includes(value) ? save(ids.filter((x) => x !== value), `${name} is out of this notebook`)
      : save([...ids, value], ids.length ? `${name} added: runs go to whichever is free` : `Code in this notebook now runs on ${name}`);
    const opt = (value, name, about, onPick, icon, ticked) => { const on = ticked !== undefined ? ticked : ids.includes(value), first = on && ids.length > 1 && ids[0] === value;
      return h("div", { class: "optrow" }, h("button", { class: "opt", type: "button", role: "checkbox", "aria-checked": String(on), disabled: !head, "data-k": "rt-" + value,
        onclick: async (e) => { const all = [...e.currentTarget.closest(".sheet, body").querySelectorAll('[data-k^="rt-"]')]; all.forEach((x) => { x.disabled = true; });   // one save at a time: each sends the whole list
          try { await onPick(); } catch (x) { offerErr.textContent = x.message || "That didn't work."; } all.forEach((x) => { x.disabled = !head; }); } },
        h("span", { class: "box", "aria-hidden": "true" }, on ? ICON.check() : null), icon ? h("span", { class: "rtic", "aria-hidden": "true" }, icon()) : null,
        h("span", { class: "grow" }, h("span", { text: name }), h("span", { class: "about", text: about + (first ? " · the default" : "") }))),
        on && !first && ids.length > 1 && head ? h("button", { class: "link quiet", type: "button", "data-k": "rt-default-" + value,
          onclick: () => save([value, ...ids.filter((x) => x !== value)], `${name} is the default`).catch((x) => { offerErr.textContent = x.message; }) }, "Make default") : null); };
    const tokenForm = adding === "cloud" ? h("div", { class: "stack tight", style: "padding:10px 12px" },
      h("p", { class: "hint", text: "The cloud machine runs on Modal, with your own Modal key: a free account at modal.com. Add it in Keys, then pick Cloud here." }),
      h("div", null, h("button", { class: "btn primary", type: "button", "data-k": "modal-to-keys", onclick: () => openKeys("modal", true) }, "Add your Modal key in Keys")))
      : adding === "hf" ? h("div", { class: "stack tight", style: "padding:10px 12px" },
      h("p", { class: "hint", text: "Runs go to Hugging Face Jobs on your account, billed by the minute from its credits. Add a token with Jobs access in Keys, then pick Hugging Face here." }),
      h("div", null, h("button", { class: "btn primary", type: "button", "data-k": "hf-to-keys", onclick: () => openKeys("huggingface", true) }, "Add your Hugging Face token in Keys")))
      : adding === "lambda" ? h("div", { class: "stack tight", style: "padding:10px 12px" },
      h("p", { class: "hint", text: "Each approved run gets its own GPU machine on your Lambda Labs account, ended when the run ends. Add an API key from cloud.lambda.ai in Keys, then pick Lambda Labs here." }),
      h("div", null, h("button", { class: "btn primary", type: "button", "data-k": "lambda-to-keys", onclick: () => openKeys("lambda", true) }, "Add your Lambda Labs key in Keys"))) : null;
    const name = input({ value: machineName, maxlength: "32", "data-k": "machine-name" });
    slug(name);
    const err = h("p", { id: `${name.id}-error`, class: "err", role: "alert" });
    name.setAttribute("aria-describedby", err.id);
    name.addEventListener("input", () => { machineName = name.value; err.textContent = ""; name.removeAttribute("aria-invalid"); });
    const get = async (e) => {
      const b = e.currentTarget, value = name.value.trim();
      err.textContent = "";
      if (!/^[a-z0-9][a-z0-9_.-]{0,31}$/.test(value)) {
        name.setAttribute("aria-invalid", "true");
        err.textContent = value ? "Start with a letter or number. Use letters, numbers, hyphens, underscores or periods." : "Enter a name for the computer.";
        name.focus();
        return;
      }
      b.disabled = true;
      try {
        const inv = await api("POST", "/machines/invite", { name: value });
        if (!body.isConnected || LAB !== lab.id || !b.isConnected) return;
        pairing = { name: inv.name, code: inv.code, started: Date.now(), status: `Waiting for ${inv.name} to connect…` };
        paint();
        body.querySelector('[data-k="machine-command"] button')?.focus();
        stopPairing();
        const thisPairing = pairing;
        let checking = false;
        pairingPoll = setInterval(async () => {
          if (checking) return;
          checking = true;
          try {
            const all = await api("GET", "/runner/machines");
            if (!body.isConnected || pairing !== thisPairing || LAB !== lab.id) return;
            const got = all.find((x) => x.handle === inv.name);
            if (got && got.online) {
              stopPairing(); mine = all; pairedName = inv.name; pairing = null; adding = null; paint();
              body.querySelector('[data-k="machine-connected"]')?.focus();
            } else if (Date.now() - thisPairing.started > 60000) {
              thisPairing.status = got ? "The computer joined. Check that the command is still running and Docker is open."
                : "The computer hasn't joined yet. Check the message in its Terminal window.";
              const state = body.querySelector('[data-k="machine-pair-status"]');
              if (state) state.textContent = thisPairing.status;
            }
          } catch {} finally { checking = false; }
        }, 3000);
      } catch (x) { err.textContent = x.message || "Couldn't get the command. Try again."; b.disabled = false; }
    };
    name.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); own.querySelector('[data-k="machine-command-get"]')?.click(); } });
    const own = adding === "own" ? h("div", { class: "stack tight machine-setup" },
      pairing ? [
        h("ol", { class: "machine-steps" },
          h("li", { text: "On the computer you want to connect, open Terminal. Search for Terminal in Spotlight on a Mac or in the app menu on Linux." }),
          h("li", { text: "Make sure Python 3 is installed and Docker is running. Copy this command, paste it into Terminal and press Enter. It downloads the BouncingMoon runner and connects this computer." })),
        h("div", { "data-k": "machine-command" }, copyBlock(`curl -fsSL ${ORIGIN}/cli.py -o cli.py && python3 cli.py join ${ORIGIN} ${pairing.code} && python3 cli.py --as ${pairing.name} runner`, "Copy command")),
        h("p", { class: "hint", text: "Keep Terminal open. When the computer connects, it will appear in the list above. The command works once and expires in 24 hours." }),
        head ? h("details", null, h("summary", { text: "If you already joined and need to restart" }),
          copyBlock(`python3 cli.py --as ${pairing.name} runner`, "Copy restart command"),
          h("p", { class: "hint", text: "To run directly on this computer, use this command only for code you trust." }),
          copyBlock(`python3 cli.py --as ${pairing.name} runner --no-container`, "Copy direct-run command")) : null,
        h("p", { class: "hint", role: "status", "data-k": "machine-pair-status", text: pairing.status }),
        h("div", null, h("button", { class: "link", type: "button", onclick: () => { stopPairing(); pairing = null; paint(); body.querySelector('[data-k="machine-name"]')?.focus(); } }, "Use a different name"))
      ] : [field("Name this computer", name, "Choose a name you'll recognize in the list."), err,
        h("div", null, h("button", { class: "btn primary", type: "button", "data-k": "machine-command-get", onclick: get }, "Get the command"))]) : null;
    ownBox = () => own;
    const cs = now.cloud_spec || { cpus: 2, memory_gb: 4, gpu: "T4", provider: "modal" }, sizes = cloud.sizes || [], gpus = cloud.gpus || [];
    const hfo = cloud.hf || { cpus: [], gpus: [] }, prov = cs.provider || "modal", onHF = prov === "hf", inCloud = ids.includes("cloud");
    const val = (p) => prov === p ? "cloud" : "cloud-" + p, on_ = (p) => inCloud && prov === p;
    const hfCpu = hfo.cpus.find((f) => f.id === cs.hf_cpu), hfGpu = hfo.gpus.find((f) => f.id === cs.hf_gpu);
    // one cloud a notebook: ticking the other one moves its runs there (in one save, so it's never on neither)
    const pickCloud = async (provider, name) => {
      if (on_(provider)) return toggle("cloud", name);
      return set({ cloud_spec: { provider }, ...(inCloud ? {} : { runs_on: [...ids, "cloud"] }) },
        inCloud ? `Approved runs now go to ${name}` : ids.length ? `${name} added: runs go to whichever is free` : `Code in this notebook now runs on ${name}`); };
    const sizeOf = sizes.find((z) => z.cores === cs.cpus), gpuOf = gpus.find((g) => g.id === cs.gpu);
    const spec = `${cs.cpus} cores · ${cs.memory_gb} GB · ${cs.gpu} for GPU runs`;
    const article = (g) => (/^[AEHL]/.test(g) ? "an " : "a ") + g;
    // the cloud's machine, beside the list: its size for every run, the GPU a GPU run gets, and what an hour costs
    const hfDetail = () => {
      const keep = (patch, said) => set({ cloud_spec: patch }, said).catch((x) => { offerErr.textContent = x.message || "That didn't work."; });
      const mach = select(hfo.cpus.map((f) => [f.id, `${f.label} · ${f.cpus} CPUs · ${f.memory_gb} GB`]), cs.hf_cpu, { "data-k": "hf-cpu", disabled: !head });
      mach.addEventListener("change", () => keep({ hf_cpu: mach.value }, "Hugging Face machine saved"));
      const row = (f) => { const on = f.id === cs.hf_gpu;
        return h("tr", { class: on ? "on" : "" }, h("td", null, h("button", { class: "rad", type: "button", role: "radio", "aria-checked": String(on), disabled: !head, "data-k": "hf-gpu-" + f.id,
          onclick: () => on || keep({ hf_gpu: f.id }, `GPU runs get ${article(f.gpu)}`) }, h("span", { class: "dot", "aria-hidden": "true" }), f.label)),
          h("td", { class: "num", text: `${f.vram} GB` }), h("td", { class: "num", text: `${f.cpus} · ${f.memory_gb} GB` }), h("td", { class: "num", text: money(f.per_hour) })); };
      return h("div", { class: "rtdetail stack", "data-k": "hf-detail" },
        h("h3", { class: "rtname" }, IC.cloud(), "Hugging Face"),
        h("p", { class: "hint", text: "Approved runs become Jobs on your account, which pays by the minute. Jobs always have the internet, so autopilot and overnight runs ask you first. Prices are list prices." }),
        field("Machine", mach, hfCpu ? `For every run · ${money(hfCpu.per_hour)} an hour` : "For every run"),
        h("div", { role: "radiogroup", "aria-label": "GPU for GPU runs" }, h("h4", { class: "shh", text: "GPU for GPU runs" }),
          h("table", { class: "gpus" }, h("thead", null, h("tr", null, h("th", { text: "GPU" }), h("th", { class: "num", text: "Memory" }), h("th", { class: "num", text: "CPUs · RAM" }), h("th", { class: "num", text: "An hour" }))),
            h("tbody", null, ...hfo.gpus.map(row)))),
        h("p", { class: "hint", text: cloud.has_key ? "Cells agents run on their own still use Modal." : "Agents propose runs for you to approve: cells they'd run on their own need Modal." }));
    };
    const cloudDetail = () => {
      const keep = (patch, said) => set({ cloud_spec: patch }, said).catch((x) => { offerErr.textContent = x.message || "That didn't work."; });
      const size = select(sizes.map((z) => [String(z.cores), `${z.cores} cores · ${z.memory_gb} GB`]), String(cs.cpus), { "data-k": "cloud-size", disabled: !head });
      size.addEventListener("change", () => keep({ cores: Number(size.value) }, "Cloud machine saved"));
      // which of your Modal keys this notebook runs on, when you have two or more
      const mk = head ? keyPick("modal", cs.modal_key || "") : null;
      if (mk) { mk.setAttribute("data-k", "cloud-modal-key"); mk.addEventListener("change", () => keep({ modal_key: mk.value }, "Modal key saved")); }
      const row = (g) => { const on = g.id === cs.gpu;
        return h("tr", { class: on ? "on" : "" }, h("td", null, h("button", { class: "rad", type: "button", role: "radio", "aria-checked": String(on), disabled: !head, "data-k": "cloud-gpu-" + g.id,
          onclick: () => on || keep({ gpu: g.id }, `GPU runs get ${article(g.id)}`) }, h("span", { class: "dot", "aria-hidden": "true" }), g.id)),
          h("td", { class: "num", text: `${g.memory_gb} GB` }), h("td", { class: "num", text: money(g.per_hour + (sizeOf ? sizeOf.per_hour : 0)) })); };
      return h("div", { class: "rtdetail stack", "data-k": "cloud-detail" },
        h("h3", { class: "rtname" }, IC.cloud(), "Modal"),
        h("p", { class: "hint", text: "Runs on your Modal account, which pays for it. Prices are Modal's list prices, so they're estimates." }),
        mk ? field("Key", mk) : null,
        field("Machine", size, sizeOf ? `For every cloud run · ${money(sizeOf.per_hour)} an hour` : "For every cloud run"),
        h("div", { role: "radiogroup", "aria-label": "GPU for GPU runs" }, h("h4", { class: "shh", text: "GPU for GPU runs" }),
          h("table", { class: "gpus" }, h("thead", null, h("tr", null, h("th", { text: "GPU" }), h("th", { class: "num", text: "Memory" }), h("th", { class: "num", text: "An hour, with the machine" }))),
            h("tbody", null, ...gpus.map(row)))),
        gpuOf && sizeOf ? h("p", { class: "hint", text: `A GPU run here costs about ${money(gpuOf.per_hour + sizeOf.per_hour)} an hour. All cloud work stops at ${now.cloud_limit} minutes.` }) : null);
    };
    // Lambda Labs: the GPUs a run may get, ticked in order (the number is its place), with Lambda's own prices now
    const lamOrder = cs.lambda_gpus && cs.lambda_gpus.length ? cs.lambda_gpus : ["gpu_1x_a10"];
    const lamDetail = () => {
      const order = lamq && lamq.picks ? lamq.picks.map((p) => p.id) : lamOrder;
      const tick = async (t, on) => {
        const next = on ? order.filter((x) => x !== t.id) : [...order, t.id];
        if (!next.length) { offerErr.textContent = "Keep at least one GPU ticked."; return; }
        offerErr.textContent = "";
        try { await set({ cloud_spec: { lambda_gpus: next } }, on ? `${gpuName(t)} is out` : `${gpuName(t)} added, ${ordinal(next.length)} in line`); await loadLam(); paint(); }
        catch (x) { offerErr.textContent = x.message || "That didn't work."; }
      };
      const row = (t) => { const i = order.indexOf(t.id), on = i >= 0;
        return h("tr", { class: (on ? "on" : "") + (t.available ? "" : " off") },
          h("td", null, h("button", { class: "lamck", type: "button", role: "checkbox", "aria-checked": String(on), disabled: !head, "data-k": "lam-gpu-" + t.id,
            "aria-label": `${gpuName(t)}${on ? `, ${ordinal(i + 1)} in line` : ""}${t.available ? "" : ", sold out"}`, onclick: () => tick(t, on) },
            h("span", { class: "bx", "aria-hidden": "true", text: on ? String(i + 1) : "" }), gpuName(t))),
          h("td", { class: "num", text: gpuMemory(t) }), h("td", { class: "num", text: money(t.per_hour) }),
          h("td", { class: "lamsold", text: t.available ? "" : "Sold out" })); };
      const types = (lamq && lamq.types) || [];
      return h("div", { class: "rtdetail stack", "data-k": "lam-detail" },
        h("h3", { class: "rtname" }, IC.cloud(), "Lambda Labs"),
        h("p", { class: "hint", text: "Each run gets its own GPU machine on your Lambda account. It starts in 2 to 5 minutes and ends with the run, so you pay only while it runs." }),
        types.length ? h("div", { role: "group", "aria-label": "GPUs a run may get, in order" }, h("h4", { class: "shh", text: "GPUs a run may get, in order" }),
          h("table", { class: "gpus lam" }, h("thead", null, h("tr", null, h("th", { text: "GPU" }), h("th", { class: "num", text: "Memory" }),
            h("th", { class: "num", text: "An hour" }), h("th", null, h("span", { class: "vh", text: "Free now" })))),
            h("tbody", null, ...types.map(row))))
          : h("p", { class: "hint", "data-k": "lam-list", text: lamErr || (head ? "Reading Lambda's GPUs…" : `GPUs a run may get, in order: ${lamOrder.map(gpuName).join(", then ")}.`) }),
        h("p", { class: "hint", text: "A run gets the first ticked GPU that's free. If all are sold out, it runs on Modal and says so. "
          + (cloud.has_key ? "A run that needs no GPU runs on Modal. " : "With no Modal key, a run that needs no GPU gets the cheapest ticked GPU. ")
          + "Prices are Lambda's, read just now." }));
    };
    const limit = (label, value, key, hint) => { const el = input({ value: String(value), inputmode: "decimal", style: "width:8em", disabled: !head });
      el.addEventListener("change", () => { const v = Number(String(el.value).replace(/[$,\s]/g, "")); if (!(v >= 0)) return toast("Type a number."); set({ [key]: key === "cloud_limit" ? Math.round(v) : v }, "Limit saved").catch((x) => toast(x.message)); });
      return field(label, el, hint); };
    fill(body, ...[
      head ? null : h("p", { class: "hint", text: `${now.head}, who started this notebook, chooses where its code runs.` }),
      head ? h("p", { class: "hint", text: "Tick one or more. A run goes to whichever is free: one that calls models to the cloud, a GPU run to a GPU. If a computer goes offline, its waiting runs move to another." }) : null,
      h("div", { class: "rtcols" }, h("div", { class: "stack tight" },
        h("div", { class: "rtgroup" }, IC.cloud(), "Clouds"),
        h("div", { class: "opts", role: "group", "aria-label": "Clouds" },
          opt(val("modal"), "Modal", cloud.has_key || on_("modal") ? spec : "Add a Modal key to get started. A free account at modal.com.",
            async () => { if (cloud.has_key || on_("modal")) await pickCloud("modal", "Modal"); else { adding = adding === "cloud" ? null : "cloud"; paint(); } }, IC.cloud, on_("modal")),
          opt(val("hf"), "Hugging Face", cloud.has_hf_key || on_("hf") ? `${hfCpu ? hfCpu.label : "CPU"} · ${hfGpu ? hfGpu.label : "a GPU"} for GPU runs · internet on`
            : "Add a Hugging Face token to get started. Jobs use your account's credits.",
            async () => { if (cloud.has_hf_key || on_("hf")) await pickCloud("hf", "Hugging Face"); else { adding = adding === "hf" ? null : "hf"; paint(); } }, IC.cloud, on_("hf")),
          opt(val("lambda"), "Lambda Labs", cloud.has_lambda_key || on_("lambda") ? `${(lamq && lamq.picks ? lamq.picks : lamOrder).slice(0, 2).map(gpuName).join(", then ")} · a machine for each run · no internet`
            : "Add a Lambda key to get started. GPU machines on your account.",
            async () => { if (cloud.has_lambda_key || on_("lambda")) { await pickCloud("lambda", "Lambda Labs"); await loadLam(); paint(); } else { adding = adding === "lambda" ? null : "lambda"; paint(); } }, IC.cloud, on_("lambda")),
          tokenForm),
        h("div", { class: "rtgroup" }, IC.computer(), "Your computers"),
        h("div", { class: "opts", role: "group", "aria-label": "Your computers" },
          ...(head ? mine : []).map((mm) => opt(mm.handle, mm.handle, [mm.busy ? `Running “${mm.busy.title}”` : mm.online ? "Connected" : "Offline. Start the runner on this computer.", facts(mm)].filter(Boolean).join(" · "), () => toggle(mm.handle, mm.handle), IC.computer)),
          head ? h("button", { class: "opt", type: "button", "aria-expanded": String(adding === "own"), onclick: () => { adding = adding === "own" ? null : "own"; paint(); } }, h("span", { class: "rtic", "aria-hidden": "true" }, IC.plus()), h("span", { class: "grow" }, h("span", { text: "Connect a computer" }), h("span", { class: "about", text: "You get one command to run on it." }))) : null,
          head ? own : null,
          null)),
        inCloud ? (onHF ? hfDetail() : prov === "lambda" ? lamDetail() : cloudDetail()) : cloud.has_key ? cloudDetail() : cloud.has_hf_key ? hfDetail() : cloud.has_lambda_key ? lamDetail() : null),
      pairedName ? h("p", { class: "ok", role: "status", tabindex: "-1", "data-k": "machine-connected",
        text: `${pairedName} is connected. ${head ? "Select it above to use it in this notebook." : "You can now offer it to this notebook."}` }) : null,
      ...offersPart(now),
      h("div", { class: "row", style: "align-items:flex-start;gap:16px" },
        now.cloud_limit != null ? limit("Cloud minutes", now.cloud_limit, "cloud_limit", `${Math.round((now.cloud_seconds || 0) / 60)} used`) : null,
        now.budget != null ? limit("Spend on models ($)", now.budget, "budget", `${money(now.spent || 0)} spent`) : null)].filter(Boolean));
  }
  paint();
  try { await sheet({ title: "Where code runs", body, yes: null, no: "Done", wide: true }); }
  finally { stopPairing(); }
}

// ------------------------------------------------------------------ sharing, the plan, the notebooks, you
// The head invites a person by email: they join when they open the link, signed in with that address
function inviteBox() {
  if (!isHead() || !AUTH.mail) return null;
  const mail = input({ type: "email", placeholder: "name@lab.org", "aria-label": "Their email", autocomplete: "off", "data-k": "invite-email" });
  const note = input({ placeholder: "A note for them (optional)", maxlength: "300", "aria-label": "A note for them", "data-k": "invite-note" });
  const list = h("div", { class: "stack" }), err = h("p", { class: "err", role: "alert" });
  const paint = async () => {
    let got = [];
    try { got = (await api("GET", `/labs/${enc(LAB)}/invites`)).invites || []; } catch {}
    fill(list, got.length ? h("table", { class: "t" }, h("tbody", null, ...got.map((x) => h("tr", null, h("td", { text: x.email }),
      h("td", { class: "dim", text: `waiting, ${ago(x.created)}` }),
      h("td", { class: "num" }, h("button", { class: "link", type: "button", "data-k": "invite-cancel", onclick: async (e) => {
        e.currentTarget.disabled = true;
        try { await api("DELETE", `/labs/${enc(LAB)}/invites/${enc(x.id)}`); paint(); } catch (y) { err.textContent = y.message; }
      } }, "Cancel")))))) : null);
  };
  const go = h("button", { class: "btn primary", type: "submit", "data-k": "invite-send" }, "Invite");
  const form = h("form", { class: "stack", onsubmit: async (e) => {
    e.preventDefault(); err.textContent = "";
    if (!mail.value.trim()) return mail.focus();
    go.disabled = true;
    try {
      const r = await api("POST", `/labs/${enc(LAB)}/invites`, { email: mail.value.trim(), note: note.value.trim() || null });
      mail.value = ""; note.value = ""; done(go, "Invited"); paint();
    } catch (y) { err.textContent = y.message; }
    go.disabled = false;
  } }, h("h3", { class: "shh", text: "Invite by email" }),
    h("p", { class: "hint", text: "They get an email with the notebook. The link works for 7 days." }),
    h("div", { class: "row" }, h("div", { class: "grow" }, mail), go), note, err);
  paint();
  return h("div", { class: "stack" }, form, list);
}
function shareSheet() {
  const lab = NB.lab, body = h("div", { class: "stack" });
  const access = h("div", { class: "stack tight" }, h("h3", { class: "shh", text: "Notebook members" }),
    h("ul", { class: "plist", "data-k": "share-members" }, ...Object.values(NB.people).map((p) =>
      h("li", null, h("b", { text: nmYou(p.handle) }), h("span", { class: "dim", text: ` · ${p.role === "head" ? "Notebook owner" : ROLE[p.role] || "Member"}` })))));
  async function paint() {
    if (!NB.lab.shared) return fill(body, h("p", { text: "Anyone with the link reads this notebook: the question, the ideas and their checks, the runs and their output. They can't run or change anything." }),
      isHead() ? h("div", null, h("button", { class: AUTH.mail ? "btn" : "btn primary", type: "button", onclick: async (e) => { e.currentTarget.disabled = true; try { await api("POST", `/labs/${enc(LAB)}/share`); await refresh(true); paint(); } catch (x) { toast(x.message); } } }, "Make a read-only link")) : null);
    let url = null;
    try { url = (await api("GET", `/labs/${enc(LAB)}/share`)).url; } catch {}
    fill(body, h("p", { text: isHead() ? "Anyone with this link can read the notebook. Nobody can run or change anything from it." : `${lab.head} shared this notebook with a read-only link.` }),
      url ? copyBlock(url, "Copy link", true) : null,
      isHead() ? h("div", null, h("button", { class: "btn danger", type: "button", onclick: async (e) => { e.currentTarget.disabled = true; try { await api("DELETE", `/labs/${enc(LAB)}/share`); await refresh(true); paint(); done(null, "Link turned off"); } catch (x) { toast(x.message); } } }, "Turn off the link")) : null);
  }
  paint();
  const invite = inviteBox();
  return sheet({ title: "Share", body: [access, invite, h("h3", { class: "shh", text: "Read-only link" }), body], yes: null, no: "Done" });
}
function stepsSheet() {
  const lab = NB.lab, next = lab.steps[lab.step + 1];
  const methodDetail = { "Experiment first": "Plan a small pilot run before the full test.",
    "Standard review": "Start by gathering sources, debate the findings, then write up what held." }[lab.method];
  const list = h("ol", { style: "margin:0;padding-left:22px;display:grid;gap:6px" }, ...lab.steps.map((st, i) => h("li", { "aria-current": i === lab.step ? "step" : null, class: i < lab.step ? "dim" : "" },
    h(i === lab.step ? "b" : "span", { text: st.name }), st.signoff ? h("span", { class: "dim", text: i < lab.step ? " · OK given" : ` · waits for ${isHead() ? "your" : lab.head + "'s"} OK` }) : null,
    i === lab.step && st.about ? h("div", { class: "hint", text: st.about }) : null)));
  const can = isPerson() && NB.me.member && agentsIn().some(selfRunning);
  return sheet({ title: `The plan: ${lab.method}`, body: [methodDetail ? h("p", { text: methodDetail }) : null,
    h("p", { class: "hint", text: "Agents move the notebook from step to step. They can never move it past a step that waits for an OK." }), list,
    h("div", { class: "row" }, can ? h("button", { class: "btn", type: "button", onclick: () => { closeSheets(); runStep(); } }, `Run ${lab.current ? lab.current.name : "this step"} now`) : null,
      isHead() && next ? h("button", { class: "btn", type: "button", onclick: async (e) => {
        const stale = lab.current && lab.current.signoff && NB.cells.find((k) => k.kind === "signoff" && (k.relock || []).length);
        if (stale) { closeSheets(); return signOffAnyway(stale.relock, () => api("POST", `/labs/${enc(LAB)}/step`, { to: lab.step + 1, seen: stale.relock })); }   // as its OK, go: asked first
        e.currentTarget.disabled = true; try { await api("POST", `/labs/${enc(LAB)}/step`, { to: lab.step + 1, seen: [] }); closeSheets(); await refresh(true); done(null, `Now at ${next.name}`); } catch (x) { toast(x.message); e.currentTarget.disabled = false; } } }, `Move on to ${next.name}`) : null)], yes: null, no: "Done" });
}
async function openSheet() {
  let all;
  try { [all] = await Promise.all([api("GET", "/labs?archived=1"), loadNeeds(true)]); } catch (x) { return toast(x.message); }
  LABS = all.filter((l) => !l.archived);
  const archCount = all.filter((l) => l.archived).length;
  let showArch = false;
  const q = input({ type: "search", placeholder: "Filter notebooks…", "aria-label": "Filter notebooks" });
  const tabs = archCount ? h("div", { class: "desk-tabs", role: "group", "aria-label": "Which notebooks" }) : null;
  const list = h("div", { class: "desk-list", "data-k": "notebooks-desk" });
  const paintTabs = () => {
    if (!tabs) return;
    fill(tabs, [
      h("button", { type: "button", "aria-pressed": String(!showArch), class: !showArch ? "on" : null, "data-k": "desk-active",
        onclick: (e) => { showArch = false; paintTabs(); paint(); tabs.querySelector('[data-k="desk-active"]').focus(); } }, `Active (${LABS.length})`),
      h("button", { type: "button", "aria-pressed": String(showArch), class: showArch ? "on" : null, "data-k": "desk-archived",
        onclick: (e) => { showArch = true; paintTabs(); paint(); tabs.querySelector('[data-k="desk-archived"]').focus(); } }, `Archived (${archCount})`)]);
  };
  const stateOf = (l, nNeed, nQuiet) => {
    if (l.archived) return ["Archived", "dim"];
    if (nNeed) return [`Needs you · ${nNeed}`, "need"];
    if (nQuiet) return [`Waiting from before · ${nQuiet}`, "dim"];      // a notebook you left: grey, said, not counted
    if (l.autopilot) return [`Autopilot${l.current ? " · " + l.current.name : ""}`, ""];      // running by itself: said, not coloured
    if (l.paused) return ["Paused", "dim"];
    if (l.waiting) return ["Not started", "dim"];
    const step = l.steps && l.steps.length ? `Step ${(l.step || 0) + 1} of ${l.steps.length}` : "";
    return [[step, l.current && l.current.name].filter(Boolean).join(" · ") || "Active", "dim"];
  };
  const paint = () => {
    const need = NEEDS.by_lab || {}, quiet = NEEDS.quiet_by_lab || {};
    const w = q.value.trim().toLowerCase();
    const shown = all.filter((l) => !!l.archived === showArch && (!w || `${l.name} ${l.question} ${l.head}`.toLowerCase().includes(w)))
      .sort((a, b) => (need[b.id] ? 1 : 0) - (need[a.id] ? 1 : 0) || (b.updated || 0) - (a.updated || 0));
    if (!shown.length) return fill(list, h("p", { class: "dim", style: "padding:14px 4px", text: all.length ? "No notebook matches." : "No notebooks yet. Start one with New notebook." }));
    fill(list, shown.map((l) => {
      const open = () => { closeSheets(); go(`n/${l.id}`); };
      const [stText, stTone] = stateOf(l, need[l.id], quiet[l.id]);
      const by = l.head && l.head !== ME.handle ? ` · ${nm(l.head)}` : "";
      return h("button", { type: "button", class: "desk-row" + (l.id === LAB ? " cur" : "") + (l.archived ? " dim" : ""),
          "aria-current": l.id === LAB ? "true" : null, onclick: open },
        h("span", { class: "desk-left" },
          h("span", { class: "desk-title", text: l.name }),
          l.question && l.question !== l.name ? h("span", { class: "desk-q", title: l.question, text: l.question }) : null),
        h("span", { class: "desk-right" },
          h("span", { class: `desk-st ${stTone}`, "data-k": need[l.id] ? "needs-" + l.id : null, text: stText }),
          h("span", { class: "desk-time", text: `${day(l.updated)}${by}` })));
    }));
  };
  q.addEventListener("input", paint); paintTabs(); paint();
  q.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); closeSheets(); } });
  return sheet({ title: "Notebooks", wide: true, yes: null, no: "Close", body: [
    h("div", { class: "desk-tools" }, h("div", { class: "grow" }, q), tabs), list,
    h("div", { class: "row" }, isPerson() ? h("button", { class: "btn primary", type: "button", onclick: () => { closeSheets(); go("new"); } }, "New notebook") : null,
      isPerson() ? h("button", { class: "btn", type: "button", "data-k": "open-import", onclick: () => { closeSheets(); importSheet(null); } }, "Import…") : null,
      h("button", { class: "btn", type: "button", "data-k": "open-reports", onclick: () => { closeSheets(); reportsSheet(null); } }, "Reports"))] });
}
// Reports: every report in every notebook you're in, newest first, in one table to search and sort. From a notebook it
// opens on that notebook's reports, with one tap to see them all. A row reads the report; its HTML page downloads beside it.
async function reportsSheet(only) {
  let all;
  try { all = await api("GET", "/reports"); } catch (x) { return sheet({ title: "Reports", yes: null, no: "Close", body: [h("p", { class: "dim", text: x.message })] }); }
  const q = input({ type: "search", placeholder: "Search reports", "aria-label": "Search reports", "data-k": "reports-q" });
  const mine = h("input", { type: "checkbox", id: `f${++uid}`, "data-k": "reports-here" });
  mine.checked = !!(only && all.some((r) => r.lab === only));
  const list = h("div", { class: "tablewrap" });
  let sort = { col: "time", dir: -1 };
  const title = (r) => r.title || r.question || r.notebook;
  const cols = [["title", "Report"], ["notebook", "Notebook"], ["from", "By"], ["time", "Date"]];
  const key = { title: (r) => title(r).toLowerCase(), notebook: (r) => (r.notebook || "").toLowerCase(), from: (r) => nm(r.from).toLowerCase(), time: (r) => r.time || 0 };
  const read = (r) => { closeSheets(); openReport({ id: r.id, name: r.name, time: r.time, from: r.from, task: r.task, lab: r.lab }); };
  const paint = () => {
    const w = q.value.trim().toLowerCase();
    const shown = all.filter((r) => (!mine.checked || r.lab === only) && (!w || `${title(r)} ${r.notebook} ${r.name} ${nm(r.from)}`.toLowerCase().includes(w)))
      .sort((a, b) => { const x = key[sort.col](a), y = key[sort.col](b); return (x < y ? -1 : x > y ? 1 : 0) * sort.dir; });
    if (!shown.length) return fill(list, h("p", { class: "dim", text: !all.length ? "No reports yet. A notebook's lead writes one at its last step." : mine.checked && !w ? "This notebook has no report yet." : "No report matches." }));
    const th = ([k, label]) => h("th", { scope: "col", class: k === "time" ? "num" : null, "aria-sort": sort.col === k ? (sort.dir > 0 ? "ascending" : "descending") : null },
      h("button", { class: "thsort", type: "button", "data-k": "reports-sort-" + k, onclick: () => { sort = { col: k, dir: sort.col === k ? -sort.dir : k === "time" ? -1 : 1 }; paint(); } },
        label, sort.col === k ? (sort.dir > 0 ? " ↑" : " ↓") : ""));
    fill(list, h("table", { class: "t opent rpt" }, h("thead", null, h("tr", null, ...cols.map(th), h("th", { scope: "col" }, h("span", { class: "vh", text: "Download" })))),
      h("tbody", null, ...shown.map((r) => h("tr", { class: "openrow" + (r.archived ? " dim" : ""), "data-k": "report-" + r.id, onclick: () => read(r) },
        h("td", null, h("button", { class: "link rptname", type: "button", onclick: (e) => { e.stopPropagation(); read(r); } }, title(r)),
          h("span", { class: "dim rpfile", text: ` ${r.name}${r.version > 1 ? ` · version ${r.version}` : ""}${r.shared ? " · link shared" : ""}` })),
        h("td", { class: "dim" }, h("a", { href: `#n/${enc(r.lab)}`, onclick: (e) => { e.stopPropagation(); closeSheets(); }, text: r.notebook }), r.archived ? " · archived" : ""),
        h("td", { class: "dim", text: nmYou(r.from) }),
        h("td", { class: "num dim", text: dayOf(r.time) }),
        h("td", { class: "rpdl" }, h("button", { class: "btn small", type: "button", title: "Download the Markdown", onclick: (e) => { e.stopPropagation(); downloadFile(r, e.currentTarget); } }, "Download"),
          r.html ? h("button", { class: "btn small", type: "button", title: "Download the web page", onclick: (e) => { e.stopPropagation(); downloadFile({ id: r.html, name: r.name.replace(/\.md$/i, ".html") }, e.currentTarget); } }, "HTML") : null))))));
  };
  q.addEventListener("input", paint); mine.addEventListener("change", paint); paint();
  q.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); closeSheets(); } });
  const here = only && all.some((r) => r.lab === only);
  return sheet({ title: "Reports", wide: true, yes: null, no: "Close", body: [h("div", { class: "row" }, h("div", { class: "grow" }, q),
    here ? h("label", { class: "check hint", for: mine.id }, mine, "Only this notebook") : null), list] });
}
async function invitePerson() {
  if (LAB && isHead() && AUTH.mail) {             // in a notebook you lead: by email, as Share does (they get the notebook)
    const lab = LAB, mail = input({ type: "email", placeholder: "name@lab.org", autocomplete: "off", "data-k": "invite-email" });
    const note = input({ placeholder: "A note for them (optional)", maxlength: "300", "aria-label": "A note for them" });
    const r = await sheet({ title: "Invite a person", yes: "Invite", busy: "Sending…", body: [field("Their email", mail, "They get an email with this notebook. The link works for 7 days."), note],
      run: async () => { if (!mail.value.trim()) throw new Error("Their email, please."); return api("POST", `/labs/${enc(lab)}/invites`, { email: mail.value.trim(), note: note.value.trim() || null }); } });
    if (r) done(null, `Invited ${r.email}`, true);
    return;
  }
  const nm = input({ placeholder: "ama or ama@lab.org", maxlength: "254" }); slug(nm);
  const out = h("div", { class: "stack" });
  // an email: we send them the link, and its name part becomes theirs (Ama.Mensah@lab.org → ama.mensah)
  const handleOf = (v) => (v.includes("@") ? v.split("@")[0] : v).toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^[-._]+|[-._]+$/g, "").slice(0, 32);
  const mailOf = (v) => (/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v) ? v : null);
  const made = await sheet({ title: "Invite a person", yes: "Invite", busy: "Sending…",
    body: [field("Their email or a name", nm, AUTH.mail ? "With an email, we send them the link. They join with one press and a passkey. It works once, for three days."
      : "They join with one press and a passkey. The link works once, for three days."), out],
    run: async () => { const v = nm.value.trim(), hd = handleOf(v), em = AUTH.mail ? mailOf(v) : null; if (!hd) throw new Error("Their email or a name, please.");
      for (let i = 1; ; i++) {                        // with an email, a taken name gets a number (ama, ama-2, …)
        const handle = i === 1 ? hd : `${hd.slice(0, 29)}-${i}`;
        try { return await api("POST", "/invites", { handle, hours: 72, role: "human", ...(em ? { email: em } : {}) }); }
        catch (x) { if (!em || i >= 5 || !/already (exists|has an open invite)/.test(x.message)) throw x; }
      } } });
  if (made && made.email) sheet({ title: `Invited ${made.email}`, yes: null, no: "Done", body: [h("p", { text: `We sent them the link. They'll join as ${made.handle}.` }),
    h("p", { class: "hint", text: "If it doesn't arrive, send them this yourself." }), copyBlock(`${ORIGIN}/join#${made.code}`, "Copy link", true)] });
  else if (made) sheet({ title: `A link for ${made.handle}`, yes: null, no: "Done", body: [h("p", { text: "Send them this. It carries no key of yours." }), copyBlock(`${ORIGIN}/join#${made.code}`, "Copy link", true),
    LAB && isHead() ? h("p", { class: "hint", text: `Once they've joined, add them to this notebook from Agents.` }) : null] });
}
// Feedback: a few words to whoever runs this hub, from Me or at a moment that matters (a report is in). `where` says which.
async function feedbackSheet(where, ask) {
  let mood = null;
  const moods = h("div", { class: "seg", role: "radiogroup", "aria-label": "How it went" });
  const paintMood = () => fill(moods, ...[["good", "Went well"], ["mixed", "Mixed"], ["bad", "Didn't work"]].map(([k, label]) =>
    h("button", { type: "button", role: "radio", "aria-checked": String(mood === k), "data-k": "fb-" + k, onclick: () => { mood = mood === k ? null : k; paintMood(); } }, label)));
  paintMood();
  const text = area({ rows: "5", maxlength: "4000", placeholder: "What worked, what got in the way, what you wished it did", "data-k": "fb-text" });
  const r = await sheet({ title: ask || "Send feedback", yes: "Send", busy: "Sending…", body: [moods, field("Your words", text, "It goes to whoever runs this hub. Your name goes with it.")],
    run: async () => { if (!text.value.trim()) throw new Error("A few words, please."); return api("POST", "/feedback", { text: text.value.trim(), where, lab: LAB || null, mood }); } });
  if (r && !document.querySelector(".reader")) done(null, "Thank you", true);
  return !!r;
}
async function feedbackList() {
  let got;
  try { got = await api("GET", "/feedback"); } catch (x) { toast(x.message); return; }
  const mood = { good: "went well", mixed: "mixed", bad: "didn't work" };
  const rows = got.items || [];
  ME.feedbackNew = 0;
  return sheet({ title: "Feedback", wide: true, yes: null, no: "Close", body: [rows.length ? h("div", { class: "tablewrap" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, ...["From", "Where", "What they said", "When"].map((t, i) => h("th", { scope: "col", class: i === 3 ? "num" : null, text: t })))),
    h("tbody", null, ...rows.map((x) => h("tr", { class: x.new ? "fbnew" : null },
      h("td", { class: "fbwho" }, x.new ? h("span", { class: "need", title: "New", text: "● " }) : null, x.by, x.new ? h("span", { class: "vh", text: " (new)" }) : null),
      h("td", { class: "dim", text: [{ me: "Profile", report: "Report" }[x.where] || x.where || "Profile", x.lab_name, mood[x.mood]].filter(Boolean).join(" · ") }),
      h("td", { class: "fbtext", text: x.text }),
      h("td", { class: "num dim", text: ago(x.at) })))))) : h("p", { class: "dim", text: got.all ? "No feedback yet." : "You haven't sent any yet." })] });
}
async function addPasskey() {
  try { await passkeyAdd(); done(null, "Passkey added"); } catch (x) { toast(passkeyErr(x)); }
}
// Me: behind your own picture at the top right (on a phone, under the notebook's name). Everything about you, not about a
// notebook: how you're told, your keys, your email and passkeys, inviting someone, your data to take away, leaving, signing out.
function accountItems() {
  const p = isPerson();
  return [{ head: ME.handle + (ME.owner ? " · runs this hub" : "") },
    p ? { label: "Notifications…", run: notifySheet } : null, p ? { label: "Keys…", run: () => openKeys() } : null,
    p ? { label: "Connect your Claude…", run: claudeSheet } : null,
    p ? { label: "Your email…", run: emailSheet } : null, p ? { label: "Passkeys…", run: passkeysSheet } : null,
    p ? { label: "Invite a person…", icon: "plus", run: invitePerson } : null,
    p ? { label: "Send feedback…", run: () => feedbackSheet("me") } : null,
    ME.owner ? { label: "Feedback from people…", run: feedbackList } : null,
    p ? { label: "Download my data", icon: "down", run: downloadMyData } : null,
    p && ME.owner ? { label: "About your account…", run: deleteAccountSheet } : null,
    "-", { label: "Sign out", run: userSignOut },
    p && !ME.owner ? "-" : null, p && !ME.owner ? { label: "Delete my account…", run: deleteAccountSheet, danger: true } : null];
}
const accountMenu = (btn) => menu(btn, accountItems());
const meButton = () => ME ? h("button", { class: "mebtn", type: "button", "data-k": "me", "aria-haspopup": "menu", "aria-expanded": "false", "aria-label": `Account (${ME.handle}): notifications, keys, your data, sign out`,
  title: "Account", onclick: (e) => accountMenu(e.currentTarget) }, avatar(ME.handle), h("span", { class: "account-word", text: "Account" })) : null;
// A phone's top has room for the name, five menus and the faces. The name opens the rest: the two menus that don't fit,
// the commands, and you (Sign out is here).
const phoneMenu = () => [{ head: NB ? NB.lab.name : "Untitled" }, ...(NB && isPerson() && ui.qsLab === LAB && ui.qs && ui.qs.total
    ? [{ label: "Your questions", about: ui.qs.new ? `${ui.qs.new} new` : "", run: () => questionsSheet() }] : []), { label: "Agents", sub: agentsMenu }, { label: "Help", sub: helpMenu },
  { label: "Commands…", icon: "search", about: "⌘K", run: openCmd }, "-", ...accountItems()];
async function downloadMyData(e) {
  try {
    const r = await fetch("/me/export", { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" });
    if (!r.ok) { let d = null; try { d = await r.json(); } catch {} throw new Error(d && typeof d.detail === "string" ? d.detail : "Couldn't make the download."); }
    const name = ((r.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/) || [])[1] || "bouncingmoon-data.zip";
    if (await saveBlob(await r.blob(), name)) done(null, "Downloaded");
  } catch (x) { sheet({ title: "Download my data", yes: null, no: "Close", body: [h("p", { class: "err", text: x.message || "Couldn't make the download." })] }); }
}
// leaving: said plainly, confirmed by typing your name, here in the sheet
function deleteAccountSheet() {
  if (ME.owner) return sheet({ title: "About your account", yes: null, no: "Close", body: [h("p", { text: "You run this hub. You can download a copy of your data from the Account menu." })] });
  const typed = input({ placeholder: ME.handle, autocomplete: "off", "aria-label": `Type ${ME.handle} to confirm`, "data-k": "delete-confirm" });
  return sheet({ title: "Delete my account", yes: "Delete my account", busy: "Deleting…", danger: true,
    body: [h("p", { text: "This removes you, your agents, your sign-ins, connected apps, saved keys and every file you added. It can't be undone. Download your data first if you want a copy." }),
      field(`Type ${ME.handle} to confirm`, typed)],
    run: async () => { if (typed.value.trim().toLowerCase() !== ME.handle) throw new Error(`Type ${ME.handle} to confirm.`);
      await api("POST", "/me/delete", { confirm: typed.value.trim() }); signOut("Your account was deleted."); } });
}
// your email: shown, and changed by a code sent to the new address and, when there is one, a code sent to the one you use now
async function emailSheet() {
  let now = { email: null, can_send: false }; try { now = await api("GET", "/me/email"); } catch {}
  const box = input({ type: "email", value: now.email || "", autocomplete: "email", "aria-label": "Email", placeholder: "you@example.com" });
  const code = input({ inputmode: "numeric", autocomplete: "one-time-code", placeholder: "123 456", "aria-label": "The code from the email", maxlength: "9" });
  const codeRow = field(now.email ? "The code sent to the new email" : "The code we sent", code); codeRow.hidden = true;
  const oldCode = input({ inputmode: "numeric", autocomplete: "off", placeholder: "123 456", "aria-label": "The code sent to the email you use now", maxlength: "9" });
  const oldRow = field(`The code sent to ${now.email || "the email you use now"}`, oldCode); oldRow.hidden = true;
  let sentTo = null, current = null;
  return sheet({ title: "Your email", yes: now.can_send ? "Send a code" : null, no: now.can_send ? "Cancel" : "Close", busy: "Working…",
    body: [h("p", { class: "hint", text: now.email ? `You sign in with ${now.email}.` : "No email yet: you sign in with a passkey or your recovery code." }),
      now.can_send ? field(now.email ? "A new email" : "Email", box) : h("p", { class: "hint warn", text: "This hub can't send email, so an address can't be confirmed here. Whoever runs it can set up email." }), codeRow, oldRow],
    run: async () => {
      if (!sentTo) { const v = box.value.trim(); if (!v.includes("@")) throw new Error("Type the email first.");
        const r = await api("POST", "/me/email", { email: v }); sentTo = r.email; current = r.current || null;
        codeRow.hidden = false; oldRow.hidden = !current; code.focus();
        throw Object.assign(new Error(current ? `Codes are on their way to ${sentTo} and ${current}. Type both here.` : `A code is on its way to ${sentTo}. Type it here.`), { keep: true }); }
      await api("POST", "/me/email/verify", { email: sentTo, code: code.value, ...(current ? { old_code: oldCode.value } : {}) });
      done(null, `You sign in with ${sentTo} now`); return true;
    } });
}
// passkeys: one per device; a lost phone's is removed here
async function passkeysSheet() {
  let list = [], failed = null; try { list = await api("GET", "/auth/passkeys"); } catch (x) { failed = x.message; }
  const said = h("p", { class: "err", role: "alert", text: failed || "" });
  const rows = h("ul", { class: "plist" }, ...list.map((k) => h("li", { class: "row" }, h("span", { class: "grow" }, h("b", { text: k.name || "Passkey" }),
    h("span", { class: "dim", text: ` · added ${stamp(k.created)}${k.last_used ? `, last used ${stamp(k.last_used)}` : ""}` })),
    h("button", { class: "link danger", type: "button", "data-k": "passkey-del-" + k.id, onclick: async (e) => { const b = e.currentTarget; b.disabled = true;
      try { await api("DELETE", `/auth/passkeys/${enc(k.id)}`); b.closest("li").remove(); done(null, "Removed"); } catch (x) { said.textContent = x.message; b.disabled = false; } } }, "Remove"))));
  return sheet({ title: "Passkeys", yes: null, no: "Close",
    body: [h("p", { class: "hint", text: list.length ? "Each device you sign in with Face ID, a fingerprint or a PIN. Remove one you no longer have." : failed ? "" : "No passkey yet." }), rows, said,
      CAN_PASSKEY ? h("div", null, h("button", { class: "btn", type: "button", "data-k": "passkey-add", onclick: () => { closeSheets(); addPasskey(); } }, "Add a passkey on this device")) : null] });
}
// your own Claude on your notebooks (relay/person_mcp.py): a key shown once, read only unless you choose more, revoked here
const SCOPE_WORDS = { read: "Read only", act: "Read and act" };
async function claudeSheet() {
  let list = [], failed = null; try { list = (await api("GET", "/me/claude-keys")).keys; } catch (x) { failed = x.message; }
  const said = h("p", { class: "err", role: "alert", text: failed || "" });
  const rows = h("ul", { class: "plist" }, ...list.map((k) => h("li", { class: "row" }, h("span", { class: "grow" }, h("b", { text: SCOPE_WORDS[k.scope] || k.scope }),
    h("span", { class: "dim", text: ` · made ${stamp(k.created)} · ${k.last_used ? `last used ${stamp(k.last_used)}` : "not used yet"}` })),
    h("button", { class: "link danger", type: "button", "data-k": "claude-key-del-" + k.id, onclick: async (e) => { const b = e.currentTarget; b.disabled = true;
      try { await api("DELETE", `/me/claude-keys/${enc(k.id)}`); b.closest("li").remove(); done(null, "Revoked"); } catch (x) { said.textContent = x.message; b.disabled = false; } } }, "Revoke"))));
  const name = `ck${++uid}`;
  const opt = (v, about) => h("label", { class: "opt" }, h("input", { type: "radio", name, value: v, checked: v === "read", "data-k": "claude-scope-" + v }),
    h("span", { class: "grow" }, h("span", { text: SCOPE_WORDS[v] }), h("span", { class: "about", text: about })));
  const scope = h("div", { class: "opts", role: "radiogroup", "aria-label": "What Claude may do" },
    opt("read", "It sees what waits on you, stuck work, runs and results, as you do."),
    opt("act", "It can also ask your agents for new work, approve runs, answer agents, retry or hand on tasks. Claude asks you before each one."));
  let made = null;
  await sheet({ title: "Connect your Claude", yes: "Make a key", busy: "Making it…",
    body: [h("p", { class: "hint", text: "Ask your own Claude about your notebooks. What it does shows in the notebook as yours, via Claude." }),
      list.length ? rows : null, said, scope],
    run: async () => { made = await api("POST", "/me/claude-keys", { scope: (scope.querySelector("input:checked") || {}).value || "read" }); } });
  if (!made) return;
  const url = made.url || `${location.origin}/mcp/person`;
  return sheet({ title: "Your key for Claude", yes: null, no: "Done", body: [
    h("p", { text: "Copy it now. It isn't shown again, and you can revoke it here any time." }),
    h("p", { class: "lab", text: "Claude Code" }),
    copyBlock(`claude mcp add --transport http bouncingmoon-me ${url} --header "Authorization: Bearer ${made.key}"`),
    h("p", { class: "lab", text: "Other apps use this address and send the key as Authorization: Bearer" }),
    copyBlock(url, "Copy the address"), copyBlock(made.key, "Copy the key")] });
}
function helpSheet() {
  const row = (mark, name, says) => h("tr", null, h("td", { class: "ok", text: mark }), h("td", null, h("b", { style: "font-weight:600", text: name })), h("td", { class: "dim", text: says }));
  return sheet({ title: "How a result is checked", wide: true, yes: null, no: "Close", body: [h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("tbody", null,
    row("✓", "locked first", "The idea's test (metric, both arms, which way is better, how many seeds) is fixed before any result. Earlier numbers can't count."),
    row("✓", "beats chance", "The hub reads the METRIC lines the code printed and runs a one-sided Welch t-test itself. The bar is p < 0.01. No model is involved."),
    row("✓", "evidence backs it", "Every quoted source is opened by the hub, and the quoted words must be there. A retracted paper can't back a claim."),
    row("✓", "second opinion", "Another agent, from another company when the notebook has one, opens the runs and sources itself and says whether the work holds."),
    row("✓", "not shown before", "An agent searches the literature. The hub runs the searches again and opens any paper quoted. “New” means two searches found nothing: a paper can still be missing from the indexes."),
    row("{}", "proof file", "One signed file per idea with every number counted. Anyone can check it offline with python -m relay.receipt verify, without trusting this hub.")))),
    h("p", { class: "hint", text: "You can overrule any check with “Not convinced”. The notebook and the proof file record that you did." })] });
}

// ------------------------------------------------------------------ the selected cell, and the keyboard (command mode, as in Colab)
// A cell is selected when it, or anything in it, has the focus. In command mode (a cell focused, not a field in it):
// J/K or the arrows move, Enter edits, A/B add a code cell, T a text cell, ? lists the shortcuts.
const selCell = () => { const el = document.activeElement && document.activeElement.closest && document.activeElement.closest("section.cell[data-cell]");
  const id = el ? el.dataset.cell : ui.sel; return NB && id ? NB.cells.flatMap((c) => [c, ...(c.versions || [])]).find((c) => c.id === id) : null; };
document.addEventListener("focusin", (e) => { const el = e.target.closest && e.target.closest("section.cell[data-cell]"); if (el) ui.sel = el.dataset.cell; });
function moveSel(step) {
  const all = [...app.querySelectorAll(".nb section.cell")].filter((el) => el.offsetParent);
  const at = all.indexOf(document.activeElement.closest ? document.activeElement.closest("section.cell") : null);
  const to = all[at < 0 ? (step > 0 ? 0 : all.length - 1) : Math.max(0, Math.min(all.length - 1, at + step))];
  if (to) { to.focus({ preventScroll: true }); to.scrollIntoView({ block: "nearest" }); }
}
function cellAct(key) {
  const c = selCell();
  if (!c) return toast("Select a cell first: click it, or move to it with J and K.");
  const a = cellActions(c).find((x) => x.key === key || (key === "delete" && ["withdraw", "cancel"].includes(x.key)));
  if (!a) return toast(key === "edit" ? "This cell can't be edited: it's evidence, or not yours to change." : key === "delete" ? "This cell can't be deleted: it's evidence. You can hide it." : "Not for this cell.");
  if (a.ask) { ui.confirm = { id: c.id, key: a.key }; draw(); const y = app.querySelector(`[data-k="yes-${CSS.escape(c.id)}"]`); if (y) y.focus(); }
  else a.run({ currentTarget: null });
}
document.addEventListener("keydown", (e) => {
  if (!NB || !ME || e.defaultPrevented || document.querySelector("dialog[open]") || openMenu) return;
  const t = e.target, typing = t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
  if (typing || e.altKey) return;
  if (e.key === "/" && !e.ctrlKey && !e.metaKey && NB.me.member && isPerson()) { e.preventDefault(); askAgent(); return; }
  const cmd = t === document.body || (t.matches && t.matches("section.cell"));
  if (e.key === "?" ) { e.preventDefault(); return shortcutsSheet(); }
  if (!cmd || e.ctrlKey || e.metaKey) return;
  const k = e.key;
  if (k === "j" || k === "ArrowDown") { e.preventDefault(); moveSel(1); }
  else if (k === "k" || k === "ArrowUp") { e.preventDefault(); moveSel(-1); }
  else if ((k === "a" || k === "b") && NB.me.member && isPerson()) { e.preventDefault(); addDraft("code"); }
  else if (k === "t" && NB.me.member && isPerson()) { e.preventDefault(); addDraft("text"); }
  else if (k === "g" || k === "G") { e.preventDefault(); jumpNow(); }
  else if (k === "Enter" && t.matches("section.cell")) {
    e.preventDefault();
    if (t.dataset.draft) { const f = t.querySelector("textarea, input"); if (f) f.focus(); } else cellAct("edit");
  }
});
const SHORTCUTS = [["⌘ or Ctrl + K", "Commands: everything the menus hold, by name"], ["Ctrl/⌘ + Enter", "Run the cell you're writing"], ["Shift + Enter", "Run it and move to the next cell"], ["Esc", "Leave the cell (command mode)"],
  ["Tab · Shift + Tab", "Indent · unindent code"], ["J or ↓ · K or ↑", "Next · previous cell (command mode)"], ["Enter", "Edit the selected cell (command mode)"],
  ["A or B", "Add a code cell (command mode). New cells go at the end: the notebook is in the order things happened"], ["T", "Add a text cell (command mode)"],
  ["/", "Focus the Ask box when you aren't typing. @ picks who to ask"], ["G", "Go to the newest: what came in below, else the bottom of the notebook (command mode)"], ["Enter · Shift + Enter", "In that box: send · a new line"], ["?", "This list"]];
function shortcutsSheet() {
  return sheet({ title: "Keyboard shortcuts", yes: null, no: "Close", body: h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("tbody", null,
    ...SHORTCUTS.map(([k, what]) => h("tr", null, h("td", { class: "id", text: k }), h("td", { text: what })))))) });
}
// ⌘K: every menu item is a command, found by its name or its menu's. With them: what needs you in other notebooks (each
// goes to its cell) and what the selected cell can do. Nothing is listed by hand twice: the list is read off the menus.
const needLab = (x) => x.lab;
const needsElsewhere = () => NEEDS.items.filter((x) => needLab(x) !== LAB);
// the notebooks you left: their waiting things as one line, which opens the list of notebooks
const quietElsewhere = () => { const by = Object.entries(NEEDS.quiet_by_lab || {}).filter(([lab]) => lab !== LAB);
  const n = by.reduce((a, [, k]) => a + k, 0);
  return n ? [{ key: "need-quiet", label: `${plural(n, "older thing")} ${n === 1 ? "waits" : "wait"} in ${plural(by.length, "notebook")} you haven't opened lately`, about: "Open…", run: openSheet }] : []; };
const goNeed = (x) => { const hsh = x.url.split("#")[1]; if (location.hash === "#" + hsh) route(); else location.hash = hsh; };
function cellCommands() {
  const c = NB && selCell(), acts = c ? cellActions(c) : [], has = (...k) => acts.some((a) => k.includes(a.key));
  return [has("edit") ? { label: "Edit the selected cell", icon: "edit", about: "Enter", run: () => cellAct("edit") } : null,
    has("delete", "withdraw", "cancel") ? { label: c.kind === "idea" ? "Withdraw the selected idea" : c.kind === "task" || c.kind === "check" || c.kind === "experiment" ? "Cancel the selected cell" : "Delete the selected cell", run: () => cellAct("delete") } : null,
    has("hide", "unhide") ? { label: c.hidden ? "Unhide the selected cell" : "Hide the selected cell", run: () => cellAct(c.hidden ? "unhide" : "hide") } : null];
}
function commands() {
  const out = [], seen = new Set();
  const walk = (where, items) => { for (const it of items) {
    if (!it || it === "-" || it.head) continue;
    if (it.sub) { walk(where, it.sub()); continue; }
    const label = it.cmd || it.label, key = it.key || label.replace(/…$/, "").toLowerCase();
    if (it.off || seen.has(key)) continue;
    seen.add(key); out.push({ label, where, about: it.about, need: it.need, when: it.when, icon: it.check ? "check" : it.icon, danger: !!it.danger, run: it.run }); } };
  walk("Needs you", needCommands());
  walk("Needs you", needsElsewhere().map((x, i) => ({ key: `need-else:${x.lab}:${x.url || i}:${x.text}`, label: x.text, about: x.name, need: true, when: x.at, run: () => goNeed(x) })));
  walk("Needs you", quietElsewhere());
  walk("What's next", nextCommands());
  walk("Cell", cellCommands());
  for (const [name, items] of MENUS()) walk(name, items());
  walk("Me", accountItems());
  return out.filter((c) => c.run !== openCmd);
}
function openCmd() {
  if (openMenu) { const was = openMenu.cmd; openMenu.close(); if (was) return; }
  if (!ME || document.querySelector("dialog[open]")) return;
  const actions = commands().map((c) => ({ ...c, group: "Actions", peek: c.where ? `${c.where}${c.about ? " · " + c.about : ""}` : c.about || "" }));
  const nbItems = [];
  if (NB) {
    for (const f of (ui.data || [])) {
      const name = f.friendly || f.name || "File";
      const meta = [sizeWord(f.size), f.origin || `from ${nm(f.from)}`].filter(Boolean).join(" · ");
      nbItems.push({ group: "Files", label: name, where: `Files ${f.name || ""} ${f.origin || ""}`, about: sizeWord(f.size) || f.origin_kind || "",
        peek: `${meta} — opens Files`, icon: "folder",
        run: () => { if (typeof openFileViewer === "function") openFileViewer(f); else { ui.side = "files"; draw(); const b = app.querySelector(`[data-k="file-${CSS.escape(f.id)}"]`); if (b) b.focus(); } } });
    }
    for (const x of (NB.ideas || [])) {
      if (x.status !== "untested" || x.test) {
        const [word, tone] = standing(x);
        nbItems.push({ group: "Files", label: `${x.label}.json`, where: `Proof ${x.text || ""}`, about: word, dot: tone,
          peek: `Signed proof · ${gist(x.text, 8)}`, icon: "folder", run: () => go(`n/${enc(LAB)}/proof/${enc(x.id)}`) });
      }
      const [word, tone] = standing(x);
      nbItems.push({ group: "Ideas", label: gist(x.text, 10), where: `Idea ${x.label || ""} ${word}`, about: word, dot: tone,
        peek: `Jumps to ${x.label || "idea"} · ${word}`, run: () => jump(x.id) });
    }
    for (const c of (NB.cells || [])) {
      if (c.kind === "run" || c.kind === "experiment") {
        const title = c.title && c.title !== "Code cell" ? ` · ${short(c.title, 36)}` : "";
        const st = c.status === "running" || c.status === "approved" ? "wk" : c.status === "failed" || c.status === "timed_out" ? "no" : c.status === "done" || c.kind === "run" ? "ok" : null;
        const said = st === "wk" ? (c.status === "approved" ? "Runs next" : "Running") : st === "no" ? (c.status === "timed_out" ? "Timed out" : "Failed") : st === "ok" ? "Done" : "";
        nbItems.push({ group: "Runs", label: `${c.label || c.id}${title}`, where: `Run ${nm(c.by)} ${c.status || ""}`, about: [said, nm(c.by)].filter(Boolean).join(" · "), dot: st,
          peek: `Jumps to ${c.label || "run"} by ${nm(c.by)}`, icon: "play", run: () => jumpRun(c.ref || c.id) });
      }
    }
    (NB.lab.steps || []).forEach((s, i) => {
      const cur = i === NB.lab.step;
      nbItems.push({ group: "Steps", label: `Step ${i + 1} · ${s.name}`, where: `Step ${s.about || ""}`, about: cur ? "Current" : s.signoff ? "Sign-off" : "", dot: cur ? "wk" : null,
        peek: s.about ? short(s.about, 68) : `Jumps to step ${i + 1}`, run: () => { const el = $("step-" + i); if (el) land(el.id); else stepsSheet(); } });
    });
  }
  const all = [...nbItems, ...actions];
  const SCOPES = NB ? ["All", "Files", "Runs", "Ideas", "Steps", "Actions"] : ["All"];
  let scope = "All";
  const back = document.activeElement, btn = app.querySelector('[data-k="cmdk"]') || document.body;
  const q = h("input", { id: "cmdq", type: "text", role: "combobox", placeholder: NB ? "Jump to a file, run, idea, step, or command…" : "Search commands", "aria-label": "Search commands", "aria-controls": "cmdlist", "aria-expanded": "true", "aria-autocomplete": "list", autocomplete: "off", spellcheck: "false" });
  const chips = SCOPES.length > 1 ? h("div", { class: "cmdchips", role: "tablist", "aria-label": "Filter by category" }) : null;
  const list = h("div", { id: "cmdlist", role: "listbox", "aria-label": "Commands" });
  const peek = h("div", { class: "cmdfoot" }, h("span", { class: "cmdpeek", "data-k": "cmd-peek" }), h("span", { class: "cmdkeys", text: NB ? "↑↓ move · Tab filter · ↵ open" : "↑↓ move · ↵ open" }));
  const box = h("div", { class: "menu slot cmdbar", role: "dialog", "aria-label": "Commands" },
    h("div", { class: "cmdq" }, h("span", { class: "ic", "aria-hidden": "true" }, IC.search()), q), chips, list, peek);
  let hits = [], at = 0, opts = [];
  const mark = () => {
    opts.forEach((b, i) => { b.classList.toggle("on", i === at); b.setAttribute("aria-selected", String(i === at)); });
    const p = peek.querySelector(".cmdpeek");
    if (p) p.textContent = hits[at] ? (hits[at].peek || hits[at].where || "") : "Type to search across the notebook";
    if (hits.length && opts[at]) { q.setAttribute("aria-activedescendant", "cmd-" + at); opts[at].scrollIntoView({ block: "nearest" }); } else q.removeAttribute("aria-activedescendant");
  };
  const paintChips = () => {
    if (!chips) return;
    fill(chips, SCOPES.map((s) => h("button", { type: "button", role: "tab", "aria-selected": String(s === scope), class: s === scope ? "on" : null, "data-k": "cmd-scope-" + s.toLowerCase(), tabindex: "-1",
      onclick: () => { scope = s; paintChips(); paint(); q.focus(); } }, s)));
  };
  const paint = () => {
    const w = q.value.trim().toLowerCase();
    const rank = (c) => { const l = c.label.toLowerCase(); return !w ? 0 : l.replace(/…$/, "") === w ? -1 : l.startsWith(w) ? 0 : l.split(/\s+/).some((x) => x.startsWith(w)) ? 1 : 2; };
    const pool = scope === "All" ? all : all.filter((c) => c.group === scope);
    hits = pool.filter((c) => `${c.label} ${c.where} ${c.group}`.toLowerCase().includes(w))
      .map((c, i) => [rank(c), i, c])
      .sort((a, b) => Number(a[2].danger) - Number(b[2].danger) || (w ? a[0] - b[0] : 0) || a[1] - b[1])
      .map((x) => x[2]);
    let kept = 0; hits = hits.filter((c) => c.group === "Actions" || ++kept <= 60);     // a long notebook never pushes the commands out
    at = 0; opts = [];
    if (!hits.length) { fill(list, h("p", { class: "dim cmdnone", role: "status", text: "Nothing matches that." })); mark(); return; }
    const nodes = []; let lastG = null;
    hits.forEach((c, i) => {
      if (scope === "All" && !w && c.group !== lastG) { lastG = c.group; nodes.push(h("div", { class: "cmdgrp", text: c.group })); }
      const b = h("button", { class: c.danger ? "dangeritem" : null, type: "button", role: "option", id: "cmd-" + i, tabindex: "-1",
        onmouseenter: () => { at = i; mark(); }, onclick: () => run(c) },
        h("span", { class: "ml" }, h("span", { class: "ic", "aria-hidden": "true" }, c.icon && IC[c.icon] ? IC[c.icon]() : null), h("span", { class: "cmd-label", text: c.label, title: c.label })),
        c.dot || c.about ? h("span", { class: "about" + (c.need ? " need" : ""), title: c.about || null },
          c.dot ? h("span", { class: `cmddot ${c.dot}`, "aria-hidden": "true" }) : null, c.about ? ` ${c.about}` : null) : null,
        sinceMark(c.when, "cmdwhen"));
      opts.push(b); nodes.push(b);
    });
    fill(list, nodes);
    mark();
  };
  const run = (c) => { close(true); c.run(); };
  function keys(e) {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); if (hits.length) { at = (at + (e.key === "ArrowDown" ? 1 : -1) + hits.length) % hits.length; mark(); } }
    else if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); if (hits[at]) run(hits[at]); }
    else if (e.key === "Tab") { e.preventDefault(); if (chips) { scope = SCOPES[(SCOPES.indexOf(scope) + (e.shiftKey ? -1 : 1) + SCOPES.length) % SCOPES.length]; paintChips(); paint(); } }
  }
  function away(e) { if (!box.contains(e.target) && !btn.contains(e.target)) close(); }
  function close(ran) {
    if (openMenu !== me) return;
    openMenu = null; box.remove(); if (btn !== document.body) btn.setAttribute("aria-expanded", "false"); retryDraw();
    document.removeEventListener("keydown", keys, true); document.removeEventListener("pointerdown", away, true);
    if (!ran && back && back.isConnected && back.focus) back.focus({ preventScroll: true });
  }
  const me = { btn, close, cmd: true };
  openMenu = me;
  if (btn !== document.body) btn.setAttribute("aria-expanded", "true");
  document.body.append(box);
  q.addEventListener("input", paint); paintChips(); paint();
  document.addEventListener("keydown", keys, true); document.addEventListener("pointerdown", away, true);
  q.focus();
}
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k" && ME) { e.preventDefault(); openCmd(); }
});
function howSheet() {
  const step = (n, name, says) => h("tr", null, h("td", { class: "num dim", text: String(n) }), h("td", null, h("b", { style: "font-weight:600", text: name })), h("td", { class: "dim", text: says }));
  return sheet({ title: "How BouncingMoon works", wide: true, yes: null, no: "Close", body: [
    h("p", { text: "A notebook where people and AI agents from different companies work on one question, and every result is checked by the hub, not taken on trust." }),
    h("div", { class: "tablewrap" }, h("table", { class: "t" }, h("tbody", null,
      step(1, "Question", "The title cell: what you want to find out. Under it, the brief every agent reads before it works: your rules, and what would change your mind."),
      step(2, "Papers", "+ Paper opens an arXiv paper and checks each source it cites for retractions. The box at the bottom asks an agent to read and report, with quotes the hub finds in the sources. Reply on its cell to tell it something while it works."),
      step(3, "Idea, test locked", "+ Idea says a claim and its test (metric, both arms, which way is better, how many seeds) before any result. Numbers from before can't count."),
      step(4, "Run", "+ Code runs on the notebook's machine. Lines like METRIC name=… value=… seed=… arm=… are read by the hub. The first value for each seed stands."),
      step(5, "Checks", "The hub works the verdict out itself; another agent gives a second opinion; a search for prior work says whether it's been shown before."),
      step(6, "Proof", "Each idea has a signed proof file with every number counted. Anyone can check it offline without trusting this hub.")))),
    h("p", { class: "hint", text: "What isn't evidence yet can change: your text cells, code you haven't run, an idea before its test is locked, a task nobody started. Evidence never changes. Code that ran is edited as a new version, and any cell can be hidden from the view; the record and the proof files keep everything." }),
    h("div", null, touchOnly() ? null : [h("button", { class: "link", type: "button", onclick: () => { closeSheets(); shortcutsSheet(); } }, "Keyboard shortcuts"), " · "],
      h("button", { class: "link", type: "button", onclick: () => { closeSheets(); helpSheet(); } }, "How a result is checked"))] });
}

// ------------------------------------------------------------------ the notebook as a file: .ipynb and Markdown out, .ipynb in
function exportCells(nb) {
  const idea = (id) => nb.ideas.find((x) => x.id === id);
  const lab = nb.lab, out = [{ md: `# ${lab.question || lab.name}` + ((lab.brief || "").trim() ? `\n\n**Brief for agents**\n\n${lab.brief.trim()}` : "") }];
  for (const c of nb.cells) {
    const x = c.idea && idea(c.idea);
    if (c.kind === "note") out.push({ md: c.text });
    else if (c.kind === "paper") out.push({ md: `**Paper** arXiv:${c.arxiv}${c.title ? ` · ${c.title}` : ""}\n\n${c.sources.total} sources cited · ${c.sources.clean} clean · ${c.sources.bad} retracted or withdrawn` });
    else if (c.kind === "idea" && x) out.push({ md: `**${x.label}** (${standing(x)[0]}) ${x.text}` + (x.test ? (x.test.bar != null ? `\n\nTest, locked before any run: ${x.test.words} (${x.test.higher ? "higher" : "lower"} is better), ${x.test.seeds} seeds.`
      : `\n\nTest, locked before any run: ${x.test.arm} vs ${x.test.baseline} on ${x.test.metric} (${x.test.higher ? "higher" : "lower"} is better), ${x.test.seeds} seeds each.`) : "") });
    else if (c.kind === "verdict" && x) out.push({ md: `**Verdict ${x.label}: ${standing(x)[0]}.** ${x.reason || ""}` + (x.stats ? "\n\n```\n" + statsText(x) + "\n```" : "") });
    else if (c.kind === "task" || c.kind === "check") out.push({ md: `**${c.kind === "check" ? "Second opinion" : "Ask"}** ${nm(c.by)}: ${c.what}` + (c.result ? `\n\n${c.result}` : `\n\n(${c.status})`) });
    else if (c.kind === "novelty" && x) out.push({ md: `**Prior work for ${x.label}:** ${x.novelty.says || x.novelty.state}` });
    else if (c.kind === "night") out.push({ md: `**Overnight** ${stamp(c.started)}: ${c.tested} idea${c.tested === 1 ? "" : "s"} tested.` });
    else if (c.kind === "run" || c.kind === "experiment") {
      for (const v of chainOf(c)) out.push({ code: v.code || "", out: v.kind === "run" ? (v.stdout || "") + (v.stderr ? "\n" + v.stderr : "") : (v.log || ""), title: v.title });
    }
  }
  for (const d of nb.drafts) if (d.kind === "code" && d.data && d.data.code.trim()) out.push({ code: d.data.code, out: null });
  return out;
}
// what is exported: the notebook as it's shown now, with each code cell's whole code (the view cuts long code short)
async function exported() {
  const lab = LAB, drafts = ui.drafts.filter((d) => d.lab === lab), shown = NB;
  const cut = shown.cells.some((k) => k.lean || [k, ...(k.versions || [])].some((v) => v.code_clipped));     // the view's text is cut or lean
  const nb = cut ? await api("GET", `/labs/${enc(lab)}/notebook?full=1` + (ui.showHidden ? "&hidden=1" : "")) : shown;
  return { cells: exportCells({ ...nb, drafts }), name: fileName(nb.lab), lab: nb.lab.id };
}
async function downloadIpynb() {
  let x;
  try { x = await exported(); } catch (e) { return toast(e.message); }
  let n = 0;
  const cells = x.cells.map((c, i) => c.md != null ? { id: `bm-${i + 1}`, cell_type: "markdown", metadata: {}, source: c.md }
    : { id: `bm-${i + 1}`, cell_type: "code", metadata: {}, execution_count: c.out == null ? null : ++n, source: c.code,
        outputs: c.out ? [{ output_type: "stream", name: "stdout", text: c.out }] : [] });
  const nb = { nbformat: 4, nbformat_minor: 5, metadata: { kernelspec: { name: "python3", display_name: "Python 3", language: "python" }, language_info: { name: "python" },
    bouncingmoon: { lab: x.lab, exported: new Date().toISOString() } }, cells };
  saveFile(JSON.stringify(nb, null, 1), `${x.name}.ipynb`, "application/x-ipynb+json");
}
async function downloadMarkdown() {
  let x;
  try { x = await exported(); } catch (e) { return toast(e.message); }
  const text = x.cells.map((x) => x.md != null ? x.md : "```python\n" + x.code.replace(/\n+$/, "") + "\n```" + (x.out ? "\n\nOutput:\n\n```\n" + x.out.replace(/\n+$/, "") + "\n```" : "")).join("\n\n");
  saveFile(text + "\n", `${x.name}.md`, "text/markdown");
}
const fileName = (lab = NB.lab) => (lab.name || "notebook").replace(/[^\w.-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || "notebook";
let downloadingNotebookZip = false;
async function downloadNotebookZip() {
  if (!NB || downloadingNotebookZip) return;
  const lab = NB.lab;
  downloadingNotebookZip = true;
  try {
    const response = await fetch(`/labs/${enc(lab.id)}/notebook.zip`, {
      headers: { Authorization: "Bearer " + KEY }, cache: "no-store",
    });
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new Error(typeof body?.detail === "string" ? body.detail : "Couldn't download the notebook ZIP.");
    }
    const missing = Number(response.headers.get("X-Relay-Missing-Files"));
    const saved = await saveBlob(await response.blob(), `${fileName(lab)}.zip`, missing ? `${plural(missing, "file")} could not be included. See files.json in the ZIP.` : null);
    if (!saved) return;                             // on a phone it waits for one more tap (that sheet says what's missing), or was closed
    if (missing) {
      sheet({ title: "Notebook ZIP downloaded", yes: null, no: "Close", body: [
        h("p", { text: `${plural(missing, "file")} could not be included. See files.json in the ZIP.` }),
      ] });
    } else done(null, "Downloaded");
  } catch (error) {
    sheet({ title: "Download notebook as ZIP", yes: null, no: "Close", body: [
      h("p", { class: "err", text: error.message || "Couldn't download the notebook ZIP." }),
    ] });
  } finally {
    downloadingNotebookZip = false;
  }
}
async function downloadProofs() {
  const list = NB.ideas.filter((x) => x.status !== "untested" || x.test);
  if (!list.length) return toast("No proof files yet: an idea gets one once it's tested or its test is locked.");
  const got = [];                                 // every proof first, then saved together (a phone shares them as one)
  for (const x of list) {
    try { const r = await fetch(`/hypotheses/${enc(x.id)}/receipt`, { headers: { Authorization: "Bearer " + KEY }, cache: "no-store" });
      if (!r.ok) throw new Error(); got.push({ blob: new Blob([await r.text()], { type: "application/json" }), name: `${x.label}.json` }); }
    catch { toast(`Couldn't make ${x.label}.json. Try again in a moment.`); }
  }
  await saveBlobs(got);
}
// ------------------------------------------------------------------ import work done elsewhere (imports.py)
// A Hugging Face Space, a GitHub repo, a ZIP or one .ipynb becomes a notebook: one sheet to give it, one to read what
// came in, then cells that can run again here. Keys are always taken out first; nothing in it runs until you say.
const IMPORTED = () => i16(s("path", { d: "M2 8h8M7 5l3 3-3 3" }), s("path", { d: "M10 2.5h3.5v11H10" }));     // came in: an arrow into a box
async function sendZip(file, into) {
  const q = new URLSearchParams({ name: file.name.slice(0, 120) }); if (into) q.set("into", into);
  let r;
  try { r = await fetch(`/imports/read?${q}`, { method: "POST", headers: { Authorization: "Bearer " + KEY, "Content-Type": "application/zip" }, body: file }); }
  catch { throw new Error("Can't reach BouncingMoon, so that wasn't sent. Try again in a moment."); }
  let data = null; try { data = await r.json(); } catch {}
  if (!r.ok) { const e = new Error(data && typeof data.detail === "string" ? data.detail : r.status === 413 ? "That file is too big to import. Drop the folder that matters." : "That didn't work. Try again."); e.status = r.status; e.data = data; throw e; }
  return data;
}
function importSheet(into) {
  const lab = into && NB && LAB === into ? NB.lab : null;
  const link = input({ placeholder: "https://huggingface.co/spaces/… or https://github.com/…", "aria-label": "A link to a Hugging Face Space or a GitHub repo", "data-k": "import-link", class: "field mono" });
  const pick = h("input", { type: "file", accept: ".zip,.ipynb,application/zip", style: "display:none", "data-k": "import-file" });
  const chosen = h("p", { class: "hint", "data-k": "import-chosen" });
  const blue = h("p", { class: "need", role: "status", "data-k": "import-private" });
  let file = null;
  const take = (f) => { if (!f) return; if (!/\.(zip|ipynb)$/i.test(f.name)) { chosen.textContent = "Drop a .zip or a .ipynb."; return; } file = f; link.value = ""; chosen.textContent = `${f.name} · ${size(f.size)}`; };
  pick.addEventListener("change", () => take(pick.files && pick.files[0]));
  link.addEventListener("input", () => { if (link.value.trim()) { file = null; chosen.textContent = ""; } blue.textContent = ""; });
  const drop = h("div", { class: "idrop", tabindex: "0", role: "button", "data-k": "import-drop", "aria-label": "Drop a ZIP or a .ipynb, or choose one",
    onclick: () => pick.click(), onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick.click(); } },
    ondragover: (e) => { e.preventDefault(); e.currentTarget.classList.add("over"); }, ondragleave: (e) => e.currentTarget.classList.remove("over"),
    ondrop: (e) => { e.preventDefault(); e.currentTarget.classList.remove("over"); take(e.dataTransfer.files && e.dataTransfer.files[0]); } },
    ICON.files(), h("p", { class: "idrop-t", text: "Drop a ZIP or a .ipynb" }), h("p", { class: "mono dim", text: "code/ · logs/ · results/ · README.md" }),
    h("span", { class: "link", text: "Choose a file" }));
  const into_ = select([["new", "A new notebook"], ...(lab ? [[lab.id, lab.name]] : [])], lab ? lab.id : "new", { "aria-label": "Into", "data-k": "import-into" });
  const row = (icon, label, value) => h("div", { class: "iset" }, icon || h("span"), h("span", { text: label }), value);
  const settings = h("div", { class: "isets" }, h("h3", { class: "ih3", text: "Settings" }),
    row(ICON.files(), "Into", into_),
    row(null, "Who sees it", h("span", { class: "dim", text: "Only you, until it has a licence" })),
    row(ICON.lock(), "Keys and tokens", h("span", { text: "Always taken out" })),
    row(null, "Largest file", h("span", { class: "mono", text: "50 MB" })));
  return sheet({ title: "Import work", wide: true, yes: "Read it", busy: "Reading…",
    body: h("div", { class: "igrid" }, h("div", null, drop, pick, chosen, h("p", { class: "ior", text: "or a link" }), link, blue), settings),
    run: async () => {
      blue.textContent = "";
      const where = into_.value === "new" ? null : into_.value;
      let o;
      try { o = file ? await sendZip(file, where) : link.value.trim() ? await api("POST", "/imports/read", { url: link.value.trim(), into: where }) : null; }
      catch (x) { const d = x.data && x.data.detail;
        if (d && d.private) { blue.textContent = d.message; const e = new Error(""); throw e; }
        throw x; }
      if (!o) { throw new Error("Drop a ZIP, or paste a link."); }
      return o;
    } }).then((o) => { if (o && o.id) readingSheet(o); });
}
const size = (n) => n < 1024 ? `${n} bytes` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
// Reading it: what came in and what each thing becomes, what was left out or taken out, and one recommended tap
function readingSheet(o) {
  const src = o.source || {}, rec = o.recommend || {}, into = o.into || "new";
  const make = (rerun) => press(async () => {
    const x = await api("POST", `/imports/${enc(o.id)}/make`, { rerun, into });
    closeSheets(); go(`n/${x.lab}`);
    if (x.error) toast(x.error);
    return x.reruns && x.reruns.length ? `Imported. ${plural(x.reruns.length, "rerun")} started` : "Imported";
  });
  const t = o.test, f = t && t.fields;
  const tests = f ? h("p", { class: "itest" }, h("span", { class: "dim", text: "The test it locks, drafted from the README: " }), t.sentence,
    t.guessed && t.guessed.length ? h("span", { class: "dim", text: ` The ${listWords(t.guessed)} ${t.guessed.length === 1 ? "is a guess" : "are guesses"}: change ${t.guessed.length === 1 ? "it" : "them"} in the drafted test before locking.` }) : null) : null;
  const recBox = h("div", { class: "irec" + (rec.blue ? " blue" : ""), "data-k": "import-recommend" },
    h("p", { class: rec.blue ? "need ilab" : "ilab", text: rec.blue ? "Needs you" : "Recommended" }), h("h3", { class: "ih2", text: rec.title }),
    h("p", { text: rec.says }), rec.action === "claim" ? tests : null,
    h("div", { class: "row" }, h("button", { class: "btn primary", type: "button", "data-k": "import-yes", onclick: make(["claim", "fit"].includes(rec.action) ? rec.action : "none") },
      rec.yes, rec.minutes ? h("span", { class: "bq", text: ` · ${rec.minutes} min` }) : null),
      rec.alt ? h("button", { class: "btn", type: "button", "data-k": "import-only", onclick: make("none") }, rec.alt) : null,
      rec.all ? h("button", { class: "btn", type: "button", "data-k": "import-all", onclick: make("all") }, `Rerun all ${rec.all.n}`, h("span", { class: "bq", text: ` · ${rec.all.minutes} min` })) : null));
  const found = h("div", { class: "tablewrap" }, h("table", { class: "t ifound" }, h("thead", null, h("tr", null, ...["Found", "Becomes", "Detail"].map((x) => h("th", { scope: "col", text: x })))),
    ...(o.found || []).map((g) => h("tbody", null, h("tr", { class: "igrp" }, h("th", { scope: "rowgroup", colspan: "3" }, g.group, h("span", { class: "dim", text: ` ${g.rows.length + (g.more || 0)}` }))),
      ...g.rows.slice(0, 40).map((r) => h("tr", null, h("td", { class: "id", text: r.path }), h("td", { text: r.becomes }), h("td", { class: r.bold ? "" : "dim" }, r.bold ? h("b", { text: r.detail }) : r.detail,
        r.claim ? h("span", { class: "need", text: ` · the claim rests on ${r.claim === 1 ? "1 run" : r.claim + " runs"}` }) : null))),
      g.rows.length > 40 || g.more ? h("tr", null, h("td", { colspan: "3", class: "dim", text: `and ${g.rows.length - Math.min(40, g.rows.length) + (g.more || 0)} more` })) : null))));
  const side = (title, items) => items.length ? h("div", { class: "iside" }, h("h3", { class: "ih3" }, title, h("span", { class: "dim", text: ` ${items.length}` })), h("ul", { class: "ilist" }, ...items)) : null;
  const unplaced = (o.unplaced || []).map((u) => h("li", null, h("span", { class: "mono", text: u.path }), h("span", { class: "dim", text: u.why })));
  const taken = [...(o.taken_out || []).map((x) => h("li", null, h("span", { class: "mono", text: `${x.file}, line ${x.line}` }), h("span", { class: "dim", text: `${x.kind}. Not stored anywhere in the notebook.` }))),
    ...(o.refused || []).map((x) => h("li", null, h("span", { class: "mono", text: x.file }), h("span", { class: "dim", text: x.why })))];
  const runs = o.runs || {}, cloud = o.cloud || {}, left = cloud.ok ? cloud.left : null;
  const bar = (label, mins) => { const most = Math.max(mins, left || 0, 1);
    return h("div", { class: "ibar" }, h("span", { text: label }), h("span", { class: "itrack" }, h("span", { class: "ifill" + (left != null && mins > left ? " short" : ""), style: `width:${Math.min(100, 100 * mins / most)}%` }),
      left != null ? h("span", { class: "iline", style: `left:${Math.min(100, 100 * left / most)}%` }) : null), h("span", { class: "mono", text: `${mins} min` })); };
  const time = runs.all ? h("div", { class: "iside" }, h("h3", { class: "ih3", text: "Cloud time" }),
    runs.claim ? bar(`The ${runs.claim === 1 ? "run" : runs.claim} the claim needs`, runs.claim_minutes) : null,
    !runs.claim && runs.rests ? bar(`The claim's ${runs.rests === 1 ? "run" : runs.rests + " runs"}`, (o.plan || []).reduce((m, x) => m + x.minutes, 0)) : null,
    bar(`All ${runs.all} runs`, runs.all_minutes),
    h("p", { class: "hint", text: left != null ? `The line is the notebook's ${left} min left${cloud.limit ? ` of ${cloud.limit}` : ""}.${runs.gpu ? ` ${plural(runs.gpu, "run")} need a GPU and aren't counted.` : ""}` : cloud.why || "" })) : null;
  const lic = o.licence ? h("span", null, "Licence ", h("b", { text: o.licence.name }), h("span", { class: "dim", text: ` · ${o.licence.from}` }))
    : h("span", { class: "need", "data-k": "import-nolicence" }, "● No licence found: it imports privately, visible only to you. Share stays off until you set one.");
  const head = h("div", { class: "ihead" }, h("p", { class: "mono dim", text: [src.label, src.commit ? `commit ${src.commit.slice(0, 7)}` : null, "read just now", "nothing is made yet"].filter(Boolean).join(" · ") }),
    h("div", { class: "row isetrow" }, h("span", null, "Into ", h("b", { text: into === "new" ? "a new notebook" : o.into_name || "this notebook" })), lic,
      h("span", null, ICON.lock(), " Keys and tokens always taken out"), h("span", { class: "mono dim", style: "margin-left:auto", text: `${plural((o.found || []).reduce((n, g) => n + g.rows.length + (g.more || 0), 0), "file")} · ${size(o.bytes || 0)}` })));
  const claim = o.claim ? h("div", { class: "iside" }, h("h3", { class: "ih3", text: "The README's claim" }), h("blockquote", { class: "iquote", text: `“${o.claim.text}”` }),
    h("p", { class: "hint", text: `README.md, line ${o.claim.line}.${o.claim.word ? ` It calls it “${o.claim.word.word}”.` : ""} The hub hasn't checked it.` })) : null;
  return sheet({ title: "Import work", full: true, pinned: true, yes: null, no: "Cancel",
    body: [head, recBox, h("div", { class: "icols" }, h("div", null, h("h3", { class: "ih3", text: "What it found" }), found),
      h("div", null, claim, side("Couldn't place", unplaced), side("Taken out", taken), time))] });
}
const LICENCE_NOTE = "Only you see this notebook: the imported work has no licence. Share stays off until it has one.";
function licenceSheet(c) {
  const pick = select((c.licences || ["MIT", "Apache-2.0", "BSD-3-Clause", "CC-BY-4.0"]).map((x) => [x, x]), "MIT", { "aria-label": "Licence", "data-k": "licence-pick" });
  return sheet({ title: "Set its licence", yes: "Set the licence", body: [h("p", { text: "Pick the licence its author gave it. With one, you can share this notebook and add people." }), field("Licence", pick)],
    run: () => api("PUT", `/imports/${enc(c.id)}/licence`, { licence: pick.value }) });
}
// The import itself: where it came from, its licence, the README's claim as a drafted test, and one step to rerun it
function importCell(c) {
  const src = c.source || {}, head = isHead(), n = c.claim_runs || 0;
  const line = h("p", { class: "iline1" }, h("b", { text: "Imported" }), ` from ${src.label}`, src.commit ? h("span", { class: "mono", text: ` @ ${src.commit.slice(0, 7)}` }) : null,
    h("span", { class: "dim", text: ` · ${stamp(c.time)} · ${plural(c.scripts || 0, "script")}` }));
  const lic = c.licence ? h("p", { class: "dim", text: `Licence: ${c.licence.name} (${c.licence.from})` })
    : h("div", { class: "needs", "data-k": "import-licence-" + c.id }, h("p", { class: "need", text: "● " + LICENCE_NOTE }),
      head ? h("button", { class: "btn small", type: "button", "data-k": "set-licence-" + c.id, onclick: () => licenceSheet(c) }, "Set its licence") : null);
  const claim = c.claim ? [h("p", { class: "iclaim" }, `“${c.claim.text}”`),
    h("p", { class: "dim", text: `${src.owner || "Its author"}'s README, line ${c.claim.line}${c.claim.word ? `, calls it “${c.claim.word.word}”` : ""}. The hub hasn't checked it.` })] : [];
  const going = c.test_id ? h("div", { class: "checks" }, n ? h("span", { text: `The claim rests on ${plural(n, "run")}:` }) : null,
    c.same ? h("span", { class: "ok" }, "✓ ", `${c.same} the same here`) : null, c.differ ? h("span", { class: "no" }, "✕ ", `${c.differ} differ`) : null,
    c.waiting ? h("span", { class: "wk" }, "● ", `${c.waiting} running`) : null, cellLink(c.test_id, "See the test")) : null;
  const guess = !!(c.test && (c.test.guessed || []).includes("metric")), started = c.same || c.differ || c.waiting;
  const lockRun = (label) => h("button", { class: "btn primary small", type: "button", "data-k": "import-lockrun-" + c.id,
    onclick: press(async () => { const x = await api("POST", `/imports/${enc(c.id)}/lock`); return x.reruns.length ? `${plural(x.reruns.length, "rerun")} started` : "Locked"; }) },
    label, c.claim_minutes ? h("span", { class: "bq", text: ` · ${c.claim_minutes} min` }) : null);
  const ask = !head || !n ? null : !c.test_id && c.draft ? h("div", { class: "needs", "data-k": "import-lock-" + c.id }, h("p", { class: "need ilab", text: "Needs you" }),
    h("p", { text: guess ? "The runs print more than one metric that fits the README's claim. Pick one in the drafted test, then lock it."
      : `The README's claim is drafted as a test. Lock it, and the ${n === 1 ? "run" : n + " runs"} it rests on run again here.` }),
    c.test && c.test.sentence ? h("p", { class: "dim", text: c.test.sentence }) : null,
    h("div", { class: "row" }, guess ? null : lockRun(`Lock and rerun ${n === 1 ? "it" : "the " + n}`),
      h("button", { class: guess ? "btn primary small" : "link", type: "button", onclick: () => jump(c.draft) }, guess ? "Open the drafted test" : "Change the test first")))
    : c.test_id && !started ? h("div", { class: "needs", "data-k": "import-rerun-" + c.id }, h("p", { class: "need ilab", text: "Needs you" }),
      h("p", { text: `The test is locked. Rerun the ${n === 1 ? "run" : n + " runs"} it rests on, so they can count.` }), h("div", { class: "row" }, lockRun(`Rerun ${n === 1 ? "it" : "the " + n}`))) : null;
  const out = [...(c.taken_out || []).map((x) => `${x.kind} in ${x.file}, line ${x.line}`), ...(c.refused || []).map((x) => `${x.file}, refused whole`)];
  const taken = out.length ? h("p", { class: "dim" }, `Taken out before anything was kept: ${out.slice(0, 4).join("; ")}${out.length > 4 ? `; and ${out.length - 4} more` : ""}.`) : null;
  const left = (c.unplaced || []).length ? h("p", { class: "dim", text: `Left out: ${c.unplaced.slice(0, 4).map((u) => u.path).join(", ")}${c.unplaced.length > 4 ? ` and ${c.unplaced.length - 4} more` : ""}.` }) : null;
  return cell(c.id, { cls: "gap imp", mark: h("span", { class: "mk dim", title: "Imported" }, IMPORTED(), h("span", { class: "vh", text: " Imported" })) },
    line, lic, ...claim, ask, going, taken, left);
}
// One imported script: its code in a dashed box, its imported runs as rows, and what each run did here
function hereWord(here) {
  if (!here) return h("span", { class: "dim" }, IMPORTED(), " Imported");
  if (["proposed", "approved", "running"].includes(here.status)) return h("span", { class: "wk" }, "● ", here.status === "proposed" ? "Waits for an OK" : "Running");
  if (here.verdict === "same") return h("span", { class: "ok" }, "✓ Same here", here.counted ? h("span", { class: "dim", text: " · counts" }) : null);
  if (here.verdict === "different") return h("span", { class: "no" }, "✕ Differs");
  if (here.verdict === "apart") return h("span", null, h("span", { class: "ok", text: "✓ Same here" }), h("span", { class: "dim", text: `, apart from ${asideWords(here.diffs)}` }));
  if (here.verdict === "nothing") return h("span", { class: "dim", text: "Ran here · nothing to compare" });
  return h("span", { class: "no", text: `✕ ${(here.status || "failed").replace("_", " ")}` });
}
// timing or machine numbers that moved (time: 0.81, pid 4242) are set apart: shown, never hidden, and never "differs"
const asideWords = (diffs) => { const a = (diffs || []).filter((d) => d.aside), k = new Set(a.map((d) => d.aside));
  return `${a.length} ${k.size > 1 ? "timing or machine" : [...k][0] || "timing"} number${a.length === 1 ? "" : "s"}`; };
const moveText = (ds) => ds.slice(0, 6).map((d) => `${[d.name, d.arm, d.seed != null ? `seed ${d.seed}` : null].filter(Boolean).join(" ")}: ${d.was ?? "none"} → ${d.now ?? "none"}`).join(" · ")
  + (ds.length > 6 ? ` · and ${ds.length - 6} more` : "");
const moved = (here) => { if (!here || !["different", "apart"].includes(here.verdict) || !here.diffs || !here.diffs.length) return null;
  const main = here.diffs.filter((d) => !d.aside), side = here.diffs.filter((d) => d.aside);
  return h("p", { class: "imoved" }, main.length ? [h("span", { class: "no", text: "Moved: " }), moveText(main)] : null,
    side.length ? h("span", { class: "dim", text: `${main.length ? " · " : ""}Apart from ${asideWords(side)}: ${moveText(side)}` }) : null); };
function importedCell(c) {
  const rows = c.rows || [], member = isPerson() && NB.me.member, arms = [c.arm, c.baseline].filter((a) => a && rows.some((r) => r.means && a in r.means));
  const all = rows.length ? rows.every((r) => r.here && r.here.verdict === "same") : !!(c.here && c.here.status === "done");
  const counts = rows.some((r) => r.here && r.here.counted);
  const again = (row) => press(async () => { const x = await api("POST", `/imports/${enc(c.import)}/rerun`, { script: c.id, row }); return x.reruns.some((r) => r.already) ? "Already running" : "Started"; });
  const btn = member && !c.gpu ? h("button", { class: "btn small", type: "button", "data-k": "rerun-" + c.id, onclick: again(null) }, "↻ Run it again here") : null;
  const top = h("div", { class: "checks ihd" }, all ? h("span", { class: "ok" }, "✓ ", h("b", { text: "Ran again here: the same output" })) : h("span", null, IMPORTED(), " ", h("b", { text: "Imported" })),
    h("span", { class: "dim", text: `${c.author ? c.author + " · " : ""}${c.source}${c.commit ? " @ " + c.commit.slice(0, 7) : ""}` }),
    h("span", { class: counts ? "ok" : "dim", text: counts ? "Counts toward the claim" : c.no_metric ? "Its output has no METRIC lines, so it counts toward no verdict" : "Counts toward no verdict yet" }),
    c.gpu ? h("span", { class: "need", text: "Needs a GPU: reruns here run on CPUs for now" }) : null, c.network ? h("span", { class: "dim", text: "reaches the internet" }) : null,
    h("span", { class: "end" }, btn));
  const box = h("div", { class: "box" + (all ? "" : " dashed") }, h("pre", null, ...python(folded(c.code, "code-" + c.id, 12)[0])));
  const more = folded(c.code, "code-" + c.id, 12)[1];
  const path = h("p", { class: "ipath mono dim", text: `${c.path} · ${plural(c.lines || 0, "line")}` });
  const table = rows.length ? h("div", { class: "tablewrap" }, h("table", { class: "t irows" },
    h("thead", null, h("tr", null, h("th", { scope: "col", text: "Run" }), h("th", { scope: "col", class: "num", text: "Took there" }),
      ...arms.map((a) => h("th", { scope: "col", class: "num", text: a })), h("th", { scope: "col", text: "Here" }), h("th", { scope: "col" }, h("span", { class: "vh", text: "More" })))),
    h("tbody", null, ...rows.flatMap((r) => [h("tr", null, h("td", { class: "id" }, r.label, r.claim || r.rests ? h("span", { class: "dim", text: " · claim" }) : null),
      h("td", { class: "num", text: r.seconds ? dur(r.seconds) : "–" }),
      ...arms.map((a) => h("td", { class: "num", text: r.means && a in r.means ? Number(r.means[a]).toPrecision(3) : "–" })),
      h("td", null, hereWord(r.here)),
      h("td", { class: "num" }, h("button", { class: "ib", type: "button", title: "More", "aria-label": `More for ${r.label}`, "aria-haspopup": "menu", "data-k": `row-${c.id}-${r.n}`,
        onclick: (e) => menu(e.currentTarget, [member && !c.gpu ? { label: "Run it again here", run: again(r.n) } : null,
          r.log ? { label: "Its imported output", run: () => sheet({ title: `${c.path} · ${r.label}`, wide: true, yes: null, no: "Close", body: h("pre", { class: "out", text: r.log }) }) } : null,
          r.here && NB.cells.some((k) => k.id === r.here.run) ? { label: "Its output here", run: () => outHere(r.here.run) } : null].filter(Boolean)) }, "⋯")))].concat(
      r.here && ["different", "apart"].includes(r.here.verdict) ? [h("tr", { class: "imv" }, h("td", { colspan: String(arms.length + 4) }, moved(r.here)))] : []))))) : null;
  const caption = rows.length && arms.length ? h("p", { class: "hint", text: `Mean ${c.metric} over each run's seeds, as the imported output printed it.` }) : null;
  const whole = !rows.length ? (c.here ? h("div", null, h("p", null, hereWord(c.here)), c.here.log ? h("pre", { class: "out", text: c.here.log }) : null)
    : h("p", { class: "dim nosaved", text: "No saved output. Its first output comes when it runs here." })) : null;
  return cell(c.id, { cls: "imported" + (all ? " same" : ""), mark: all ? tick(null) : h("span", { class: "mk dim", title: "Imported" }, IMPORTED(), h("span", { class: "vh", text: " Imported" })) },
    top, box, more, path, table, caption, whole);
}
function outHere(run) {
  const x = NB.cells.find((k) => k.id === run);
  return sheet({ title: x ? x.title : "Ran here", wide: true, yes: null, no: "Close", body: h("pre", { class: "out", text: x ? x.log || x.error || "(no output yet)" : "" }) });
}
async function runAll() {
  const lab = LAB, mine = ui.drafts.filter((d) => d.kind === "code" && d.submit && d.data && d.data.code.trim() && d.lab === lab);
  if (!mine.length) return toast("No code cells waiting to run.");
  for (const [i, d] of mine.entries()) {
    if (LAB !== lab) return toast(`Run all stopped after ${i} of ${mine.length}: another notebook was opened.`);
    if (!(await d.submit(false))) return LAB === lab ? toast("Stopped at a cell that didn't run: its error is under it.") : null;
  }
  if (LAB === lab) done(null, `Ran ${mine.length} cell${mine.length === 1 ? "" : "s"}`);
}

// ------------------------------------------------------------------ notebooks: copy, archive, delete
async function copyNotebook() {
  const lab = LAB, nm = input({ maxlength: "80", value: `Copy of ${NB.lab.name}`.slice(0, 80) });
  const made = await sheet({ title: "Make a copy", yes: "Make the copy", busy: "Copying…", body: [field("Name", nm, "The copy has the question, the plan, the people and the text cells you can see, and your unrun code. None of the evidence comes along: no runs, ideas, verdicts or files.")],
    run: () => api("POST", `/labs/${enc(lab)}/duplicate`, { name: nm.value.trim() }) });
  if (!made) return;
  const drafts = keptDrafts(lab);
  try { if (drafts.length) localStorage.setItem(draftKey(made.id), JSON.stringify(drafts)); } catch {}
  go(`n/${made.id}`); done(null, `Made ${made.name}`);
}
async function archiveNotebook(on) {
  const lab = LAB, name = NB.lab.name;
  try { await api("POST", `/labs/${enc(lab)}/archive`, { on }); } catch (x) { return toast(x.message); }
  if (LAB !== lab) return done(null, on ? "Archived" : "Back from the archive");
  if (on) { store.last(null); go("", true); done(null, "Archived"); } else { await refresh(true); done(null, "Back from the archive"); }
}
async function deleteNotebook() {
  const lab = LAB, name = NB.lab.name;
  let status;
  try { status = await api("GET", `/labs/${enc(lab)}/deletion-status`); } catch (x) { return toast(x.message); }
  if (LAB !== lab) return;
  if (!status.can_delete) {
    const archive = await sheet({ title: `Keep the records in ${name}`, yes: status.archived ? null : "Archive notebook", no: status.archived ? "Close" : "Cancel",
      body: h("p", { text: status.archived ? "This notebook contains research records and is already archived. Its work is still available when you open archived notebooks."
        : "This notebook contains research records. Archiving removes it from your active list and keeps its work available." }) });
    if (archive && LAB === lab) await archiveNotebook(true);
    return;
  }
  const ok = await sheet({ title: `Delete ${name}?`, yes: "Delete notebook", busy: "Deleting…", danger: true,
    body: h("p", { text: "This notebook has no research records. Deleting it permanently removes the question, settings and text cells." }),
    run: () => api("DELETE", `/labs/${enc(lab)}`) });
  if (ok) { try { localStorage.removeItem(draftKey(lab)); localStorage.removeItem(noteKey(lab)); } catch {} if (LAB !== lab) return done(null, "Deleted");
    store.last(null); go("", true); done(null, "Deleted"); }
}

// ------------------------------------------------------------------ the menus: only what does something
// The right column is a live value or nothing (a count, a price, a key, on or off). An icon leads an item only where it
// says the same thing everywhere: + a new thing, the tray a download, ▷ runs, □ stops.
const insert = (label, kind, about) => ({ label, about, cmd: `Insert: ${label.toLowerCase()}`, off: !NB || !isPerson() || !NB.me.member, run: () => addDraft(kind) });
function fileMenu() {
  const member = NB && isPerson() && NB.me.member, head = NB && isHead(), n = isPerson() ? NEEDS.count : 0;
  return [isPerson() ? { label: "New notebook…", icon: "plus", run: () => go("new") } : null,
    { label: "Open…", about: n ? String(n) : "", need: !!n, title: n ? `${plural(n, "decision")} across your notebooks` : null, run: openSheet },
    { label: "Reports…", cmd: "Reports: every notebook's", run: () => reportsSheet(NB ? LAB : null) },
    head ? { label: "Rename", cmd: "Rename, or edit the question", run: editTitle } : null,
    member ? { label: "Start a subnotebook…", title: "Continue one finding in a clean subnotebook without copying cells or runs.", run: () => startSubnotebookSheet(null) } : null,
    NB && (NB.lab.subnotebooks || []).length ? { label: "Subnotebooks", about: String(NB.lab.subnotebooks.length),
      sub: () => NB.lab.subnotebooks.map((s) => ({ label: short(s.question || s.name, 46), about: s.status, run: () => go(`n/${enc(s.id)}`) })) } : null,
    member ? { label: "Make a copy…", title: "The question, the plan, the people and your text and unrun code. No evidence comes along.", run: copyNotebook } : null, "-",
    member ? { label: downloadingNotebookZip ? "Preparing notebook ZIP…" : "Download notebook as ZIP",
      icon: "down", off: downloadingNotebookZip, run: downloadNotebookZip } : null,
    NB ? { label: "Download as .ipynb", icon: "down", run: downloadIpynb } : null, NB ? { label: "Download as Markdown", icon: "down", run: downloadMarkdown } : null,
    NB ? { label: "Download the proof files", icon: "down", run: downloadProofs } : null, member ? { label: "Import work…", title: "A Hugging Face Space, a GitHub repo, a ZIP or a .ipynb, as cells to run again here", run: () => importSheet(LAB) } : null, "-",
    NB && (head || NB.lab.shared) ? { label: "Share…", icon: "share", about: NB.lab.shared ? "link on" : "", run: shareSheet } : null,
    NB ? { label: "Activity", icon: "clock", check: ui.side === "activity" ? true : undefined, title: "Everything that happened", run: () => showSide("activity") } : null, "-",
    head ? (NB.lab.archived ? { label: "Restore from archive", run: () => archiveNotebook(false) } : { label: "Archive", title: "Keeps everything; nothing new starts", run: () => archiveNotebook(true) }) : null,
    head ? "-" : null, head ? { label: "Delete…", title: "Only a notebook with no evidence", danger: true, run: deleteNotebook } : null];
}
const toggleHidden = () => { ui.showHidden = !ui.showHidden; incoming.lab = null; refresh(true); };
function editMenu() {
  const n = NB ? (NB.hidden || []).length : 0;
  return [{ label: "Rules…", icon: "edit", off: !NB, title: "What every agent reads before it works", run: rulesSheet },
    { label: ui.showHidden ? "Leave hidden cells out" : "Show hidden cells", about: n ? String(n) : "", off: !n, run: toggleHidden }];
}
function viewMenu() {
  const side = (id, label, icon) => ({ label, icon, check: ui.side === id ? true : icon ? undefined : false, run: () => showSide(id) });
  const keys = NB ? NB.cells.flatMap((c) => [`code-${c.id}`, `out-${c.id}`, `res-${c.id}`, `what-${c.id}`, `rcode-${c.id}`, `rout-${c.id}`]) : [];
  const th = theme(), pick = (v, label) => ({ label, cmd: `Theme: ${label.toLowerCase()}`, check: th === v, run: () => { theme(v); if (NB) draw(); } });
  const qs = NB && isPerson() && ui.qsLab === LAB ? ui.qs : null;
  return [{ label: "Question chain", check: !!ui.chain, off: !NB, run: () => ui.chain ? closeChain() : openChain() },
    { label: "Your questions", about: qs && qs.new ? `${qs.new} new` : "", off: !qs || !qs.total, title: qs && qs.total ? "What you asked, and each answer" : "Nothing asked here yet", run: () => questionsSheet() }, "-",
    side("toc", "Table of contents"), side("files", "Files", "folder"), side("find", "Search", "search"), side("runs", "Runs"), "-",
    { label: "Show all code and output", icon: "code", off: !NB, run: () => { keys.forEach((k) => ui.open.add(k)); draw(); } }, { label: "Fold long code and output", off: !NB, run: () => { keys.forEach((k) => ui.open.delete(k)); draw(); } },
    { label: "Fold ideas that didn't hold", check: foldDetours(), off: !NB, run: () => { try { localStorage.setItem(FOLD_KEY, foldDetours() ? "off" : "on"); } catch {} draw(); } },
    { label: "Celebrations", check: celebrate(), title: "A result that held up moves once as it arrives", run: () => { try { localStorage.setItem(CELEB_KEY, celebrate() ? "off" : "on"); } catch {} } }, "-",
    { head: "Theme" }, pick("system", "System"), pick("light", "Light"), pick("dark", "Dark")];
}
const insertMenu = () => [insert("Code cell", "code", "A"), insert("Text cell", "text", "T"), insert("Idea", "idea"), insert("Paper", "paper")];
function runtimeMenu() {
  const lab = NB && NB.lab, head = NB && isHead(), can = NB && isPerson() && NB.me.member;
  const night = NB && NB.cells.find((c) => c.kind === "night" && c.status === "running");
  const drafts = ui.drafts.filter((d) => d.kind === "code" && d.data && d.data.code.trim()).length;
  const wait = NB && lab.problems.find((p) => p.kind === "approval" && p.by === ME.handle), going = goingNow();
  return [{ label: "Run the waiting cell", icon: "play", about: wait ? (NB.labels && NB.labels[wait.run]) || "" : "", off: !wait, title: wait ? "Approve it: it runs next" : "No run waits for your OK", run: () => approve(LAB, wait.run)() },
    { label: "Run all your unrun code", icon: "play", about: NB ? String(drafts) : "", off: !can || !drafts, run: runAll },
    { label: lab && lab.current ? `Run the ${lab.current.name} step now` : "Run this step now", icon: "play", off: !can || !agentsIn().some(selfRunning), title: "Every agent that works alone starts on this step", run: runStep },
    { label: "The plan…", about: lab ? `${lab.step + 1}/${lab.steps.length}` : "", off: !NB, run: stepsSheet }, "-",
    { label: "Change machine…", cmd: "Change machine, and limits…", about: lab && lab.runtime ? [machineWord(lab.runtime) + ((lab.runs_on || []).length > 1 ? ` + ${lab.runs_on.length - 1}` : ""), cloudMinutes(lab)].filter(Boolean).join(" · ") : "", off: !NB, run: runtimeSheet },
    { label: "Budget…", about: lab && lab.budget != null ? `${money(lab.spent || 0)} / ${cash(lab.budget)}` : "", off: !can || lab.budget == null, run: budgetSheet },
    { label: "Costs…", off: !head, title: NB && !head ? `Only ${lab.head} sees the costs` : "Every charge", run: costsSheet }, "-",
    { label: "Autopilot…", about: lab ? (lab.autopilot ? "on" : "off") : "", off: !NB, run: autopilotSheet },
    night ? { label: "Stop the night", off: !head, run: stopNight(night) } : { label: "Run overnight…", off: !can || !head, run: () => addDraft("night") },
    { label: "Stop everything", icon: "stop", about: going ? String(going) : "", off: !head || !isPerson() || lab.paused || !going,
      title: !NB ? null : !head ? `Only ${lab.head} stops everything` : lab.paused ? "Everything is stopped. Resume is in Needs you." : "Stop the running runs, hold every agent's task, end tonight's run", run: stopAll }];
}
// a helper's version, as its person needs it: up to date, or an update on its way (it updates itself)
const versionWord = (a) => { const l = a && a.listener; return !l || !l.version ? null : l.version === "current" ? "up to date" : "update waiting"; };
const catchUp = () => { const lab = LAB, lead = leadOf(); return here(lab, press(async () => { const x = await api("POST", `/labs/${enc(lab)}/tasks`, { to: lead, what: "Catch me up" });
  if (x && x.task) setTimeout(() => jump(`t${x.task.id}`), 200); return `Asked ${nm(lead)}`; }))(); };
function agentsMenu() {
  const n = NB ? agentsIn().length : 0, lead = NB && leadOf();
  return [{ label: "Now", cmd: "Now: what each agent is doing", off: !NB, run: agentsSheet },
    { label: "Catch me up", off: !(NB && isPerson() && NB.me.member && lead), title: lead ? `${nm(lead)} answers from the notebook's records` : null, run: catchUp }, "-",
    { label: "Agents in this notebook…", about: n ? String(n) : "", off: !NB, run: agentsSheet }, { label: "Rules…", off: !NB, title: "What every agent reads before it works", run: rulesSheet }, { label: "All agents…", run: () => allAgentsSheet() }, { label: "Keys…", off: !isPerson(), run: () => openKeys() }, "-",
    { head: "Add an agent" }, ...addAgentItems()];
}
const touchOnly = () => matchMedia("(hover: none) and (pointer: coarse)").matches;      // no keyboard to speak of: no shortcuts list
const helpMenu = () => [{ label: "How BouncingMoon works", run: howSheet }, { label: "How a result is checked", run: helpSheet }, { label: "What the colours mean", run: coloursSheet }, touchOnly() ? null : { label: "Keyboard shortcuts", about: "?", run: shortcutsSheet }];
// ------------------------------------------------------------------ "needs you": a count in the tab, a dot on the icon, and notifications
// What waits for you (a run for your OK, a task, a limit, stuck work) is counted across your notebooks: "(2) Sound order" in
// the tab and a dot on its icon. Notifications are asked for in context (the first time something needs you, or from
// Notifications…), never on page load. The hub decides what is worth a tap; the app is where it's acted on.
// What waits in notebooks you left (nothing happened and you didn't open them for days, relay/needs.py left) comes as
// NEEDS.quiet: one grey line, not in the count. The notebook you're in always counts whole.
let NEEDS = { count: 0, items: [] }, needsTimer = null, baseTitle = "BouncingMoon", needsAt = 0;
const needCount = (lab) => (NEEDS.by_lab?.[lab] || 0) + (lab && lab === LAB ? NEEDS.quiet_by_lab?.[lab] || 0 : 0);
const pushable = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const isIOS = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const homeScreen = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const askedKey = "relay-push-asked", PUSH_EVERY = 7 * 86400000;
let needsSeen = null;              // the "need you" count when this page first read it: the prompt waits for something new
const OWN_QUIET = 60000;           // after you press something (Stop, Resume, Go), what changes is yours, not news: no prompt
function titled(t) { baseTitle = t; document.title = (NEEDS.count ? `(${NEEDS.count}) ` : "") + t; }
function watchNeeds() {
  clearInterval(needsTimer); clearTimeout(ui.needsLater); ui.needsLater = null;
  loadNeeds(true);
  needsTimer = setInterval(() => { if (!document.hidden && !changesOk) loadNeeds(true); }, 60000);
}
async function loadNeeds(force) {
  if (!ME || !isPerson()) return;
  const wait = 8000 - (Date.now() - needsAt);
  if (!force && wait > 0) {
    if (!ui.needsLater) ui.needsLater = setTimeout(() => { ui.needsLater = null; loadNeeds(true); }, wait);
    return;
  }
  clearTimeout(ui.needsLater); ui.needsLater = null;
  needsAt = Date.now();
  const nseq = (ui.needsSeq = (ui.needsSeq || 0) + 1);
  try {
    const got = await api("GET", "/me/needs" + (LAB && NB ? `?here=${enc(LAB)}` : ""));
    if (nseq !== ui.needsSeq) return;
    const was = NEEDS.count;
    const wasHere = needCount(LAB);
    NEEDS = got || { count: 0, items: [] };
    const mine = Date.now() - (ui.ownAt || 0) < OWN_QUIET;      // a count that went up after your own tap: not news
    const fresh = needsSeen !== null && NEEDS.count > needsSeen && !mine && ui.pushAsk === undefined && pushDue();
    needsSeen = NEEDS.count;
    if (fresh) { ui.pushAsk = true; if (NB) draw({ live: true }); }
    paintNeeds();
    if (!NEEDS.count && ui.pushAsk === true) ui.pushAsk = false;   // nothing needs you now: an offered prompt is done, not saved for later
    if (NB && (was !== NEEDS.count || wasHere !== needCount(LAB))) draw({ live: true });
  } catch {}
}
let iconPlain = null;
function paintNeeds() {
  titled(baseTitle);
  const link = document.querySelector('link[rel="icon"]');
  if (!link) return;
  if (!iconPlain) iconPlain = { href: link.getAttribute("href"), type: link.getAttribute("type") };
  if (!NEEDS.count) { link.setAttribute("href", iconPlain.href); if (iconPlain.type) link.setAttribute("type", iconPlain.type); return; }
  const img = new Image();
  img.onload = () => {
    try {
      const cv = document.createElement("canvas"); cv.width = cv.height = 64;
      const g = cv.getContext("2d");
      g.drawImage(img, 0, 0, 64, 64);
      g.beginPath(); g.arc(48, 16, 15, 0, 2 * Math.PI); g.fillStyle = "#FFFFFF"; g.fill();
      g.beginPath(); g.arc(48, 16, 11, 0, 2 * Math.PI); g.fillStyle = "#C5221F"; g.fill();
      if (NEEDS.count) { link.setAttribute("href", cv.toDataURL("image/png")); link.setAttribute("type", "image/png"); }
    } catch {}
  };
  img.src = "/icon-192.png";
}
async function pushSub() {
  if (!pushable()) return null;
  const reg = await navigator.serviceWorker.getRegistration("/");
  return reg ? reg.pushManager.getSubscription() : null;
}
const tzMinutes = () => -new Date().getTimezoneOffset();
// Each time the app opens signed in: this device's notifications are tied to this sign-in (so they stop when it ends)
async function relinkPush() {
  try {
    if (!ME || !isPerson() || !pushable() || Notification.permission !== "granted") return;
    const sub = await pushSub();
    if (!sub) return;
    const j = sub.toJSON();
    await api("POST", "/push/devices", { endpoint: j.endpoint, keys: j.keys, label: deviceName() });
  } catch {}
}
// Allow: the browser's own question, then this device is told about what needs you
async function turnOnPush() {
  if (await Notification.requestPermission() !== "granted") throw new Error("Notifications weren't allowed. You can allow them in this browser's site settings.");
  const reg = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
  await navigator.serviceWorker.ready;
  const { key } = await api("GET", "/push/key", undefined, null);
  let sub;
  try { sub = (await reg.pushManager.getSubscription()) || await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: unb64u(key) }); }
  catch (x) {                                      // the browser's own words ("Registration failed - permission denied") in plain ones
    const m = String((x && x.message) || "");
    throw new Error(/permission|denied|not allowed/i.test(m) ? "This browser won't let BouncingMoon send notifications. Allow them in its site settings, then try again."
      : /network|service|push service/i.test(m) ? "This browser's notification service didn't answer. Try again in a moment."
      : "This browser can't take notifications from here. Another browser, or the app on your Home Screen, may.");
  }
  const j = sub.toJSON();
  await api("POST", "/push/devices", { endpoint: j.endpoint, keys: j.keys, label: deviceName() });
  await api("PUT", "/me/prefs", { tz: tzMinutes() }).catch(() => {});
  return sub;
}
// what this device can do, in one word: on, off (can ask), blocked, needs the Home Screen (iPhone), or can't
async function pushState() {
  if (isIOS() && !homeScreen()) return "ios";
  if (!pushable()) return "none";
  if (Notification.permission === "denied") return "blocked";
  if (Notification.permission === "granted") { try { if (await pushSub()) return "on"; } catch {} }
  return "off";
}
function asked() { try { return Number(localStorage.getItem(askedKey) || 0); } catch { return 0; } }
function notNow() { ui.pushAsk = false; if (NB) draw(); }
// is it time to offer notifications: they can be turned on here, and it's been a week since the last time it was offered
function pushDue() {
  if (!isPerson() || Date.now() - asked() < PUSH_EVERY) return false;
  return isIOS() && !homeScreen() || pushable() && Notification.permission === "default";
}
// the small prompt under the menus: never on the first load, only once something new needs you while the app is open,
// and at most once a week (offering it counts, answered or not)
function pushAsk() {
  if (ui.pushAsk !== true || !NEEDS.count) return null;
  if (!ui.pushShown) { ui.pushShown = true; try { localStorage.setItem(askedKey, String(Date.now())); } catch {} }
  const ios = isIOS() && !homeScreen();
  const err = h("span", { class: "err", role: "alert" });
  const allow = ios ? null : h("button", { class: "btn small primary", type: "button", "data-k": "push-allow", onclick: async (e) => {
    const b = e.currentTarget; b.disabled = true; err.textContent = "";
    try { await turnOnPush(); ui.pushAsk = false; draw(); done(null, "Notifications on"); }
    catch (x) { err.textContent = x.message || "That didn't work."; b.disabled = false; if (Notification.permission === "denied") notNow(); }
  } }, "Allow");
  return h("div", { class: "pushask", role: "region", "aria-label": "Notifications" },
    h("span", { class: "grow" }, h("b", { text: "Get notified when your agents need you." }), " ",
      h("span", { class: "dim", text: ios ? "On iPhone and iPad, add BouncingMoon to your Home Screen first: tap Share, then Add to Home Screen, and open it from there."
        : `Only when you're needed: a run waits for your OK, a task is yours, a limit is reached. A few a day at most.${NEEDS.items[0] ? ` For example: ${NEEDS.items[0].name} · ${NEEDS.items[0].text}` : ""}` })),
    allow, h("button", { class: "link", type: "button", "data-k": "push-later", onclick: notNow }, "Not now"),
    h("button", { class: "link", type: "button", "data-k": "push-settings", onclick: notifySheet }, "Settings"), err);
}
// Notifications…: this device, which kinds, quiet hours, and the daily email
async function notifySheet() {
  const body = h("div", { class: "stack nset" }, h("p", { class: "hint", text: "Loading…" }));
  sheet({ title: "Notifications", yes: null, no: "Done", body });
  let prefs;
  try { prefs = await api("GET", "/me/prefs"); } catch (x) { fill(body, h("p", { class: "err", text: x.message })); return; }
  const save = async (patch, said) => {
    try { prefs = await api("PUT", "/me/prefs", { tz: tzMinutes(), ...patch }); if (said) done(null, said); }
    catch (x) { toast(x.message); paint(); }
  };
  const err = h("p", { class: "err", role: "alert" });
  const hours = Array.from({ length: 24 }, (_, i) => [i, new Date(2000, 0, 1, i).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })]);
  async function paint() {
    const st = await pushState(), n = prefs.notify;
    const say = { on: "On for this device. You'll get a notification when something below needs you.", off: "Off for this device. Allow it to get a notification when something below needs you.", blocked: "Blocked in this browser's settings for BouncingMoon. Allow notifications there, then come back.",
      ios: "On iPhone and iPad, notifications work only from the Home Screen: in Safari, tap Share, then Add to Home Screen, and open BouncingMoon from the new icon.",
      none: "This browser can't show notifications. Chrome, Edge, Firefox and Safari can." }[st];
    const dev = h("div", { class: "row" }, h("span", { class: "grow" + (st === "on" ? "" : " dim"), "data-k": "push-state", text: say }));
    if (st === "off") dev.append(h("button", { class: "btn small primary", type: "button", "data-k": "push-on", onclick: async (e) => {
      e.currentTarget.disabled = true; err.textContent = "";
      try { await turnOnPush(); prefs = await api("GET", "/me/prefs"); done(null, "Notifications on"); } catch (x) { err.textContent = x.message; }
      paint(); if (NB) draw(); } }, "Allow"));
    if (st === "on") dev.append(
      h("button", { class: "btn small", type: "button", "data-k": "push-test", onclick: async (e) => {
        const b = e.currentTarget; b.disabled = true;
        try { await api("POST", "/push/test"); b.textContent = "Sent"; } catch (x) { err.textContent = x.message; }
        setTimeout(() => { b.disabled = false; b.textContent = "Send a test notification"; }, 3000); } }, "Send a test notification"),
      h("button", { class: "link", type: "button", "data-k": "push-off", onclick: async () => {
        try { const sub = await pushSub(); if (sub) { await api("POST", "/push/devices/remove", { endpoint: sub.endpoint }); await sub.unsubscribe(); } } catch {}
        prefs = await api("GET", "/me/prefs").catch(() => prefs); paint(); } }, "Turn off on this device"));
    const kinds = n.labels.map(([k, label, sub]) => {
      const box = h("input", { type: "checkbox", id: `f${++uid}`, "data-k": "kind-" + k, checked: !!n.kinds[k] });
      box.addEventListener("change", () => save({ notify: { kinds: { [k]: box.checked } } }));
      return h("label", { class: "check", for: box.id }, box, h("span", null, h("span", { class: "kname", text: label }), sub ? h("span", { class: "hint ksub", text: sub }) : null));
    });
    const qOn = h("input", { type: "checkbox", id: `f${++uid}`, "data-k": "quiet-on", checked: n.quiet.on });
    const from = select(hours, n.quiet.start, { "aria-label": "Quiet from", "data-k": "quiet-start" });
    const to = select(hours, n.quiet.end, { "aria-label": "Quiet until", "data-k": "quiet-end" });
    from.disabled = to.disabled = !n.quiet.on;
    qOn.addEventListener("change", () => { from.disabled = to.disabled = !qOn.checked; save({ notify: { quiet: { on: qOn.checked } } }); });
    from.addEventListener("change", () => save({ notify: { quiet: { start: Number(from.value) } } }));
    to.addEventListener("change", () => save({ notify: { quiet: { end: Number(to.value) } } }));
    const mail = prefs.email ? (() => { const box = h("input", { type: "checkbox", id: `f${++uid}`, "data-k": "digest", checked: prefs.digest });
      box.addEventListener("change", () => save({ digest: box.checked }, box.checked ? "Daily email on" : "Daily email off"));
      return h("div", { class: "stack tight" }, h("label", { class: "check", for: box.id }, box,
        h("span", null, "Daily email summary", prefs.address ? ` to ${prefs.address}` : "")),
        h("p", { class: "hint", text: "A new request may wait until the next day's email. Turn on device notifications for requests as they arrive." })); })() : null;
    fill(body,
      h("section", { class: "nsec" }, h("h3", { class: "tlabel", text: "This device" }), dev, err),
      h("section", { class: "nsec" }, h("h3", { class: "tlabel", text: "Tell me when" }), h("div", { class: "nkinds" }, ...kinds),
        h("p", { class: "hint", text: "Only for your notebooks, never for something you just did yourself, and never more than six an hour." })),
      h("section", { class: "nsec" }, h("h3", { class: "tlabel", text: "Quiet hours" }),
        h("div", { class: "row" }, h("label", { class: "check", for: qOn.id }, qOn, "No notifications from"), from, h("span", { class: "dim", text: "to" }), to),
        h("p", { class: "hint", text: "In your own time. Anything that comes in then waits for you in the app." })),
      mail ? h("section", { class: "nsec" }, h("h3", { class: "tlabel", text: "Email" }), mail) : null);
  }
  paint();
}
// a notification tapped while the app is open: the service worker asks it to go there
if ("serviceWorker" in navigator) navigator.serviceWorker.addEventListener("message", (e) => {
  const d = e.data || {};
  if (d.relay !== "open" || typeof d.url !== "string") return;
  try { const u = new URL(d.url, location.origin); if (u.origin === location.origin && u.pathname === "/app") { location.hash = u.hash; loadNeeds(true); } } catch {}
});
// a notification's link: the cell it is about, drawn and in view, or the fix of a notebook-wide thing (a limit)
function goTarget() {
  const t = ui.target;
  if (!t || !NB) return;
  if (t.cell && !$("c-" + t.cell) && drawnAt(t.cell, winStart()) >= 0 && drawnAt(t.cell, winStart()) < winStart()) { reveal(t.cell).then((ok) => { if (ok) goTarget(); }); return; }
  ui.target = null;
  history.replaceState(null, "", `/app#n/${enc(LAB)}`);
  requestAnimationFrame(() => {
    const el = t.cell ? ($("c-" + t.cell) || (baseOf(t.cell) && $("c-" + inView(baseOf(t.cell)).id))) : app.querySelector(t.fix === "join" ? '[data-k="next-join"]' : t.fix === "machine_offer" ? '[data-k^="next-offer"]' : `[data-k="fix-${CSS.escape(t.fix === "budget" || t.fix === "cloud_limit" ? t.fix : "")}"]`);
    if (!el) return toast(t.cell ? "That isn't in this notebook any more, or it's done." : "That's sorted already.");
    if (t.cell) jump(t.cell); else { el.scrollIntoView({ block: "nearest" }); el.focus({ preventScroll: true }); }
    el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash");
    setTimeout(() => el.classList.remove("flash"), 4000);
    // a run waiting for your OK: the cell says so itself, with its Approve right there
    loadNeeds(true);
  });
}

// ------------------------------------------------------------------ a new notebook's team
// Nobody is in a new notebook until you add them: no role is picked for you. Those in come first, each with its role as
// plain text that opens the role menu; the rest fold under one line, "N more agents", each with Add. Each agent's avatar
// carries its state as a small dot, with the status shown beside its name.
// A team (agents and their roles) can be saved under a name, on the hub, and used for the next notebook in one click.
const stateAvatar = (a) => { const [word, dot] = agentStatus(a);
  return h("span", { class: "avst" }, avatar(a.handle, "sm"), h("span", { class: "dot" + (dot ? " " + dot : ""), role: "img", "aria-label": word })); };
const teamAgent = (a) => { const w = who(a.handle), [word] = agentStatus(a);
  return h("span", { class: "aname" }, stateAvatar(a), h("span", { class: "grow" }, h("b", { text: w.name }),
    h("span", { class: "kind" }, w.kind || null, h("span", { class: "stw", text: (w.kind ? " · " : "") + word })))); };
const teamOrder = (list) => list.sort((a, b) => worksAlone(b) - worksAlone(a) || nm(a.handle).localeCompare(nm(b.handle)));
let picker = null;           // the new notebook's team picker on screen: its agents are read again when the hub says so
function teamPicker(mine) {
  const roles = new Map();
  let here = new Set(mine.map((a) => a.handle));
  let teams = [], more = false;
  const inNb = () => mine.filter((a) => roles.has(a.handle));
  const tbody = h("tbody"), note = h("p", { class: "hint", role: "status", "data-k": "team-note" });
  const costLine = h("p", { class: "hint", "data-k": "team-cost" });
  const sayCost = () => { const inn = inNb(), alone = inn.filter(worksAlone);
    costLine.textContent = !inn.length ? "No agent in it yet: add one now or after." : `${plural(inn.length, "agent")} in it` + (alone.length ? `; ${alone.length === 1 ? "one works" : `${alone.length} work`} on its own, so each step spends about ${alone.length}× what one agent would, on your keys or plans.` : ".") + " Add more any time."; };
  const focusOn = (k) => requestAnimationFrame(() => { const el = tbody.querySelector(`[data-k="${CSS.escape(k)}"]`); if (el) el.focus(); });
  const roleBtn = (hd) => h("button", { class: "rolepick", type: "button", "data-k": "role-" + hd, "aria-haspopup": "menu", "aria-label": `${ROLE[roles.get(hd)]}: role for ${nm(hd)}`,
    onclick: (e) => menu(e.currentTarget, [...ROLE_ORDER.map((r) => ({ label: ROLE[r], about: r === roles.get(hd) ? "its role now" : "", run: () => { roles.set(hd, r); draw(); focusOn("role-" + hd); } })), "-",
      { label: "Take out of this notebook", run: () => { roles.delete(hd); draw(); focusOn("team-more"); } }]) },
    h("span", { text: ROLE[roles.get(hd)] }), h("span", { class: "chev", "aria-hidden": "true" }, ICON.down()));
  const row = (a, act) => h("tr", { "data-agent": a.handle }, h("td", null, teamAgent(a)), h("td", { class: "rolec" }, act));
  const draw = () => {
    const inn = inNb(), rest = mine.filter((a) => !roles.has(a.handle));
    fill(tbody, inn.map((a) => row(a, roleBtn(a.handle))),
      !inn.length ? h("tr", null, h("td", { class: "dim", colspan: "2", text: "No agent in this notebook yet." })) : null,
      rest.length ? h("tr", { class: "morerow" }, h("td", { colspan: "2" }, h("button", { class: "foldbtn", type: "button", "data-k": "team-more", "aria-expanded": String(more),
        onclick: () => { more = !more; draw(); focusOn("team-more"); } }, h("span", { class: "chev", "aria-hidden": "true" }, ICON.down()), h("span", { text: plural(rest.length, "more agent") })))) : null,
      more ? rest.map((a) => row(a, h("button", { class: "link", type: "button", "data-k": "add-" + a.handle, "aria-label": `Add ${nm(a.handle)}`,
        onclick: () => { roles.set(a.handle, roleFor(a.handle, [...roles])); draw(); focusOn("role-" + a.handle); } }, "Add"))) : null);
    saveBtn.hidden = !inn.length;
    sayCost();
  };
  const loadTeams = async () => { try { teams = await api("GET", "/teams"); } catch { teams = []; } useBtn.hidden = !teams.length; };
  const useTeam = async (t) => {
    let r;
    try { r = await api("POST", `/teams/${enc(t.id)}/apply`); } catch (x) { note.textContent = x.message; return; }
    roles.clear();
    const skipped = [...r.skipped];
    for (const m of r.members) if (here.has(m.handle)) roles.set(m.handle, m.role); else skipped.push(m.handle);
    more = false; draw();
    note.textContent = `Using ${r.name}.` + (skipped.length ? ` Skipped ${skipped.length === 1 ? "an agent that no longer exists" : `${skipped.length} agents that no longer exist`}: ${skipped.join(", ")}.` : "");
  };
  const saveTeam = async () => {
    const name = input({ maxlength: "60", placeholder: "e.g. Audio team" });
    const r = await sheet({ title: "Save as team", yes: "Save", body: field("Name", name, `${plural(inNb().length, "agent")} and their roles. A saved team's name used again replaces it.`),
      run: async () => { if (!name.value.trim()) throw new Error("Give the team a name.");
        return api("POST", "/teams", { name: name.value.trim(), members: inNb().map((a) => ({ handle: a.handle, role: roles.get(a.handle) })) }); } });
    if (r && r.name) { await loadTeams(); note.textContent = `Saved as ${r.name}. Use a team starts the next notebook with it.`; }
  };
  // rename or delete saved teams: a list, each with Rename and Delete, done in place
  const teamsSheet = async () => {
    const body = h("div");
    let open = null;
    const paint = () => fill(body, teams.length ? h("ul", { class: "alist" }, teams.map((t) => {
      const who_ = t.members.map((m) => `${nm(m.handle)} (${ROLE[m.role] || m.role})`).join(", ") + (t.missing.length ? ` · ${plural(t.missing.length, "agent")} gone` : "");
      if (open && open.id === t.id && open.what === "rename") {
        const f = input({ value: t.name, maxlength: "60", "aria-label": `New name for ${t.name}`, "data-k": "team-rename-field" }), err = h("p", { class: "err", role: "alert" });
        return h("li", { class: "arow open" }, h("form", { class: "teamrow", onsubmit: async (e) => { e.preventDefault();
          try { await api("PUT", `/teams/${enc(t.id)}`, { name: f.value.trim() }); open = null; await loadTeams(); paint(); } catch (x) { err.textContent = x.message; } } },
          f, h("button", { class: "btn small primary", type: "submit" }, "Save"), h("button", { class: "link", type: "button", onclick: () => { open = null; paint(); } }, "Cancel")), err);
      }
      if (open && open.id === t.id && open.what === "delete")
        return h("li", { class: "arow open" }, h("div", { class: "teamrow" }, h("span", { class: "grow", text: `Delete ${t.name}? Notebooks keep their agents.` }),
          h("button", { class: "btn small danger", type: "button", "data-k": "team-delete-yes", onclick: async (e) => { const li = e.currentTarget.closest("li"); try { await api("DELETE", `/teams/${enc(t.id)}`); } catch (x) { li.append(h("p", { class: "err", role: "alert", text: x.message })); return; } open = null; await loadTeams(); paint(); } }, "Delete"),
          h("button", { class: "link", type: "button", onclick: () => { open = null; paint(); } }, "Cancel")));
      return h("li", { class: "arow" }, h("div", { class: "teamrow" }, h("span", { class: "grow" }, h("b", { text: t.name }), h("span", { class: "kind", text: who_ })),
        h("button", { class: "link", type: "button", "aria-label": `Rename ${t.name}`, onclick: () => { open = { id: t.id, what: "rename" }; paint(); const f = body.querySelector('[data-k="team-rename-field"]'); if (f) f.focus(); } }, "Rename"),
        h("button", { class: "link danger", type: "button", "aria-label": `Delete ${t.name}`, onclick: () => { open = { id: t.id, what: "delete" }; paint(); const y = body.querySelector('[data-k="team-delete-yes"]'); if (y) y.focus(); } }, "Delete")));
    })) : h("p", { class: "hint", text: "No saved teams." }));
    paint();
    await sheet({ title: "Teams", body, yes: null, no: "Done" });
  };
  const useBtn = h("button", { class: "link", type: "button", "data-k": "team-use", "aria-haspopup": "menu", hidden: true,
    onclick: (e) => menu(e.currentTarget, [...teams.map((t) => ({ label: t.name, about: plural(t.members.length, "agent") + (t.missing.length ? `, ${t.missing.length} gone` : ""), run: () => useTeam(t) })),
      "-", { label: "Rename or delete teams…", run: teamsSheet }]) }, "Use a team");
  const saveBtn = h("button", { class: "link", type: "button", "data-k": "team-save", hidden: true, onclick: saveTeam }, "Save as team");
  // read the agents again (a helper went to sleep, or its app signed out): what's chosen stays, focus stays where it was
  const reload = async () => {
    if (openMenu || document.querySelector("dialog[open]")) return;            // never under an open menu or sheet
    await loadAgents();
    if (openMenu || document.querySelector("dialog[open]") || !el.isConnected) return;
    mine = teamOrder(usable()); here = new Set(mine.map((a) => a.handle));
    for (const hd of [...roles.keys()]) if (!here.has(hd)) roles.delete(hd);
    const k = tbody.contains(document.activeElement) && document.activeElement.dataset.k;
    draw(); if (k) focusOn(k);
  };
  draw(); loadTeams(); reload();
  const el = h("div", { class: "team" }, h("div", { class: "thead" }, h("h2", { class: "tlabel", text: "Who works on it" }), h("span", { class: "tacts" }, useBtn, saveBtn)),
    h("div", { class: "tablewrap" }, h("table", { class: "t newteam" },
      h("thead", null, h("tr", null, h("th", { scope: "col", text: "Agent" }), h("th", { scope: "col", text: "Notebook role" }))), tbody)), note, costLine,
    h("p", { class: "hint", text: "Ready agents can start as soon as assigned. Open the app for agents marked When asked. Asleep means the agent’s computer or helper is offline." }));
  return { el, reload, members: () => inNb().map((a) => ({ handle: a.handle, role: roles.get(a.handle) })) };
}
// the picker's agents stay true: read again when it opens, when the hub says something changed, when the tab comes back,
// and every 30 s (a helper that stops checking in tells nobody)
const pickerLive = () => { if (picker && picker.el.isConnected && !document.hidden) picker.reload(); else if (picker && !picker.el.isConnected) picker = null; };
setInterval(pickerLive, 30000);

// ------------------------------------------------------------------ a blank notebook: the question, and who works on it
// No tour and no form to fill before the work: a text cell for the question, an optional paper, and Start.
function blank() {
  stopLive();
  LAB = null; NB = null; lastJson = ""; ui.drafts = []; ui.viewer = null; ui.editing = null; ui.editBrief = null; ui.reply = null;
  if (!isPerson()) return fill(app, shell(h("div", { class: "cell" }, h("div", { class: "gut" }), h("div", { class: "cbody" }, h("p", { text: "A person starts a notebook. Open one you're in from File." })))));
  // a question box that looks like one: a bordered field with an example, two labelled optional fields, and a Start button
  const q = h("textarea", { class: "field qfield", id: `f${++uid}`, rows: "3", maxlength: "600", "aria-label": "Your question", placeholder: "e.g. Can frontier models tell which of two sounds came first?" }); grow(q);
  const wc = input({ maxlength: "300", "aria-label": "What would change your mind", placeholder: "e.g. No better than chance" });
  const paper = input({ maxlength: "600", autocapitalize: "off", "aria-label": "Papers to start from: arXiv ids or links", placeholder: "e.g. 2401.01234", class: "field code" });
  const naming = input({ maxlength: "72", "aria-label": "Name", placeholder: "Taken from the question if left empty", "data-k": "new-name" });
  const only = h("input", { type: "checkbox", id: `f${++uid}`, "data-k": "papers-only" });
  const onlyRow = h("label", { class: "check hint", for: only.id, hidden: true }, only, "Only these papers, until I open it to other sources");
  paper.addEventListener("input", () => { onlyRow.hidden = !paper.value.trim(); });
  const people = input({ maxlength: "600", autocapitalize: "off", "aria-label": "Invite people: their emails", placeholder: "ama@lab.org, kofi@lab.org", "data-k": "new-invite" });
  const opt = (label, el) => h("div", null, h("label", { class: "lab", for: el.id }, label, h("span", { class: "optl", text: " optional" })), el);
  // how the agents work: measure early (the default), or a reading-only review for a question only sources can settle
  const how = select([["", "Experiment first", "a short plan, a quick prior-work check, a pilot run, then the full test"],
    ["ready_standard", "Standard review", "reading only: for a question only sources can settle"]], "", { id: `f${++uid}`, "aria-label": "How the agents work", preferAbove: true });
  const mine = teamOrder(usable());
  const team = picker = mine.length ? teamPicker(mine) : null;
  const err = h("p", { class: "err", role: "alert" });
  const btn = runBtn("Start the notebook", null, "go", "start");
  const mark = h("span", { text: "[ ]" });
  // a paper pasted into the question box is a paper: it moves to its own field
  const PAPERISH = /^(?:(?:https?:\/\/)?(?:www\.|export\.)?arxiv\.org\/(?:abs|pdf|html)\/\S+|(?:arxiv:\s*)?\d{4}\.\d{4,5}(?:v\d+)?|(?:(?:https?:\/\/)?(?:dx\.)?doi\.org\/|doi:\s*)?10\.48550\/arxiv\.\S+)$/i;
  const paperErr = h("p", { id: `${paper.id}-error`, class: "err", role: "alert", "data-k": "paper-err" });
  const emailErr = h("p", { id: `${people.id}-error`, class: "err", role: "alert" });
  const setupHint = h("span", { id: `${q.id}-hint`, class: "hint", role: "status" });
  let submitting = false;
  paper.setAttribute("aria-describedby", paperErr.id); people.setAttribute("aria-describedby", emailErr.id); q.setAttribute("aria-describedby", setupHint.id);
  const listValues = (value) => value.trim().split(/[\s,;]+/).filter(Boolean);
  const paperValues = () => listValues(paper.value.replace(/\b(arxiv|doi):\s+/gi, "$1:"));
  const paperShape = (value) => PAPERISH.test(value) || /^(?:arxiv:)?[a-z-]+(?:\.[a-z]{2})?\/\d{7}(?:v\d+)?$/i.test(value);
  const fieldIssue = (el, hint, message) => { hint.textContent = message || ""; if (message) el.setAttribute("aria-invalid", "true"); else el.removeAttribute("aria-invalid"); };
  const validate = (showErrors) => {
    const paps = paperValues(), emails = listValues(people.value), badPaper = paps.find((x) => !paperShape(x));
    const badEmail = emails.find((x) => !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(x));
    const why = paps.length > 10 ? `Up to 10 papers at the start (${paps.length} given). Add more once it's open.`
      : badPaper ? `“${short(badPaper, 60)}” doesn't look like an arXiv ID or link.` : "";
    if (showErrors === paper || (showErrors && paper.hasAttribute("aria-invalid"))) fieldIssue(paper, paperErr, why);
    if (showErrors === people || (showErrors && people.hasAttribute("aria-invalid"))) fieldIssue(people, emailErr, badEmail ? `“${short(badEmail, 60)}” doesn't look like an email address.` : "");
    const present = q.value.trim().length >= 3 || paps.length > 0, valid = present && !why && !badEmail;
    btn.disabled = startBtn.disabled = laterBtn.disabled = submitting || !valid;
    setupHint.textContent = !present ? "Enter a question or add a paper to continue." : !valid ? "Check the paper links and email addresses above." : "";
    return valid;
  };
  const movePaper = () => { const v = q.value.trim(); if (paperShape(v) && !paper.value.trim()) { paper.value = v; q.value = ""; grow(q); validate(paper); onlyRow.hidden = false; } };
  q.addEventListener("paste", () => setTimeout(movePaper, 0)); q.addEventListener("blur", movePaper);
  const submit = async (now = true) => {
    if (btn.disabled) return;
    movePaper();
    if (!validate(paper) || !validate(people)) return;
    const given = q.value.trim(), paps = paperValues(), pap = paps.length > 0, emails = listValues(people.value);
    submitting = true; btn.disabled = startBtn.disabled = laterBtn.disabled = true; err.textContent = paperErr.textContent = ""; mark.textContent = "[*]"; mark.className = "spin";
    const pressed = now ? startBtn : laterBtn, was = pressed.textContent;
    const busy = (t) => { pressed.textContent = setupHint.textContent = t; pressed.setAttribute("aria-busy", "true"); };     // said aloud too
    busy(now ? "Starting…" : "Making it…");
    const undo = () => { submitting = false; pressed.textContent = was; pressed.removeAttribute("aria-busy"); validate(false); mark.textContent = "[ ]"; mark.className = ""; };
    let lab = null;
    const warn = [];
    try {
      // from a paper alone, the question is about the paper (editable once it's open)
      const question = given.length >= 3 ? given : paps.length > 1 ? "What do these papers claim, and does it hold?" : "What does this paper claim, and does it hold?";
      const name = naming.value.trim() || short(question.replace(/[?.!\s]+$/, ""), 72) || "Untitled";
      lab = await api("POST", "/labs", { name, question, members: team ? team.members() : [], start: now && !pap,     // with papers: they open first; set up first: Start in it
        ...(pap && only.checked ? { papers_only: true } : {}),
        ...(how.value ? { method: how.value } : {}) });
      if (pap) {
        const opened = [], bad = [];
        busy(paps.length > 1 ? `Opening ${paps.length} papers…` : "Opening the paper…");
        const got = await Promise.allSettled(paps.map((one) => api("POST", `/labs/${enc(lab.id)}/papers`, { arxiv: one })));     // together, in the order given
        got.forEach((g, i) => g.status === "fulfilled" ? opened.push(g.value) : bad.push(`${paps[i]}: ${g.reason.message}`));
        if (!opened.length) {                   // none opened: no notebook without them; the form stays, the error under the field
          try { await api("DELETE", `/labs/${enc(lab.id)}`); } catch {}
          paperErr.textContent = bad.join(" "); paper.focus(); undo(); return;
        }
        if (bad.length) warn.push(`Couldn't open ${bad.join("; ")}.`);
        await Promise.allSettled(opened.map((p) => api("POST", `/papers/${enc(p.id)}/dig`)));
        const p = opened[0];
        if (given.length < 3 && opened.length === 1 && p.title) { try { await api("PUT", `/labs/${enc(lab.id)}`, { ...(naming.value.trim() ? {} : { name: short(p.title, 72) }), question: `What does “${p.title}” claim, and does it hold?` }); } catch {} }
        if (now) { try { await api("POST", `/labs/${enc(lab.id)}/begin`); } catch {} }
      }
      if (wc.value.trim()) { try { await api("PUT", `/labs/${enc(lab.id)}`, { would_change: wc.value.trim().replace(/^would change my mind:\s*/i, "") }); } catch {} }
      const missed = [];
      for (const em of emails) { try { await api("POST", `/labs/${enc(lab.id)}/invites`, { email: em }); } catch (x) { missed.push(em); } }
      go(`n/${lab.id}`);
      if (missed.length) warn.push(`Couldn't invite ${missed.join(", ")}. Try again from Share.`);
      if (warn.length) toast(warn.join(" "));            // said after the move, so it isn't lost with the form
      else if (emails.length) done(null, `Invited ${emails.length}`, true);
    } catch (x) { err.textContent = x.message; undo(); }
  };
  btn.addEventListener("click", () => submit());
  const startBtn = h("button", { class: "btn primary", type: "submit", "data-k": "start-btn" }, "Start notebook");
  const laterBtn = h("button", { class: "btn", type: "button", "data-k": "setup-btn", title: "Make it now; the agents wait until you press Start in it", onclick: () => submit(false) }, "Set up first");
  q.addEventListener("input", () => validate(false));
  for (const el of [paper, people]) {
    el.addEventListener("input", () => validate(el.hasAttribute("aria-invalid") ? el : false));
    el.addEventListener("blur", () => validate(el));
  }
  validate(false);
  const form = h("form", { class: "newq", onsubmit: (e) => { e.preventDefault(); submit(); }, onkeydown: (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey || e.shiftKey)) { e.preventDefault(); submit(); } } },
    h("label", { class: "lab qlab", for: q.id, text: "What do you want to find out?" }), q,
    h("div", { class: "agrid" }, opt("Name", naming), opt("What would change your mind", wc), h("div", null, opt("Papers to start from", paper), onlyRow, paperErr), opt("How the agents work", how),
      AUTH.mail ? h("div", null, opt("Invite people", people), emailErr) : null),
    h("div", { class: "notebook-start-actions" },
      h("div", null, startBtn, h("p", { class: "hint", text: "Agents can start work right away." })),
      h("div", null, laterBtn, h("p", { class: "hint", text: "Agents wait while you set up the notebook." }))), setupHint);
  const hint = !mine.length ? "Start now and add an agent after, or add one first: Add agent, top right"
    : !mine.some(worksAlone) ? "These agents work when you open their app. An agent on your keys, or Claude Code or Codex, works on its own" : "The lead starts with a plan as soon as the notebook does";
  fill(app, shell([
    h("section", { class: "cell draft", id: "c-title" }, h("div", { class: "gut" }, btn, mark), h("div", { class: "cbody" }, form, h("div", { class: "checks" }, err), team && team.el)),
    cell("empty", { n: " " }, h("div", { class: "box" }, h("div", { class: "empty", text: hint })))]));
  q.focus();
}

// ------------------------------------------------------------------ start
(async function start() {
  // arriving from an old address with a one-time code: read it, and clear it from the address bar at once
  let handoff = null;
  if (location.hash.startsWith("#handoff=")) {
    try { handoff = decodeURIComponent(location.hash.slice(9)); } catch {}
    history.replaceState(null, "", "/app");
  }
  const wantInvite = location.hash === "#invite";          // the landing page's "Ask for an invite"
  if (wantInvite) history.replaceState(null, "", "/app");
  // an invite link: take the code from the #fragment and clear it from the address bar at once
  let joinCode = null;
  if (location.pathname === "/join") {
    try { joinCode = decodeURIComponent(location.hash.slice(1)).trim(); } catch { joinCode = ""; }
    history.replaceState(null, "", "/join");
  }
  // back from an emailed sign-in link: read the fragment, then wipe it from the address bar before anything else
  let link = null;
  if (location.hash.length > 1 || location.search.includes("token_hash=")) {
    const q = new URLSearchParams(location.hash.length > 1 ? location.hash.slice(1) : location.search.slice(1));
    if (q.has("access_token") || q.has("token_hash") || q.has("error") || q.has("error_description")) {
      link = { token: q.get("access_token"), hash: q.get("token_hash"), error: q.get("error_description") || q.get("error") };
      if (q.get("error_code") === "otp_expired")
        link.error = "That link was already used or has expired. Mail scanners sometimes open links before you do. Ask for a new email and type its code.";
      history.replaceState(null, "", "/app");
    }
  }
  try { const c = await api("GET", "/auth/config", undefined, null); AUTH = { email: !!(c && c.email), mail: !!(c && c.mail), claimed: !(c && c.claimed === false), home: (c && c.home) || null, open: !!(c && c.open) }; } catch { AUTH = { email: false, claimed: true }; }
  // the hub moved to a new address: take the person with it, signed in (a one-time code), or just go there
  if (AUTH.home && AUTH.home !== location.origin && /^https?:\/\//.test(AUTH.home)) {
    const saved = store.get();
    let code = null;
    if (saved) { try { code = (await api("POST", "/auth/handoff", undefined, saved)).code; } catch {} }
    location.replace(AUTH.home + "/app" + (code ? "#handoff=" + encodeURIComponent(code) : wantInvite ? "#invite" : location.hash));
    return;
  }
  if (link && (link.token || link.hash)) return finishLink(link);
  if (handoff) {                          // signed in here now; a passkey made on the old address doesn't work here
    try {
      const r = await api("POST", "/auth/handoff/claim", { code: handoff }, null);
      ME = await api("GET", "/agents/me", undefined, r.token); KEY = r.token; store.set(r.token, true);
      if (CAN_PASSKEY) return offerPasskey(`Welcome back, ${ME.handle}`, "BouncingMoon has a new address. Add a passkey for it.", enter);
      return enter();
    } catch (x) { return signin(x.message); }
  }
  if (joinCode !== null) return joinView(joinCode);
  if (link && link.error) return signin(link.error, AUTH.email ? "email" : "key");
  // the saved sign-in; if it no longer works, another tab may have just saved a newer one in its place (it confirmed
  // it's you): that one is tried once, and only the one that failed is ever cleared
  for (let tries = 0, saved = store.get(); saved && tries < 2; tries++) {
    try { ME = await api("GET", "/agents/me", undefined, saved); KEY = saved; return enter(); }
    catch (x) {
      // no signal: stay signed in, say so, and try again when the signal comes back
      if (x.offline) { addEventListener("online", () => location.reload(), { once: true }); return door("You're offline", "BouncingMoon opens as soon as you're back online."); }
      ME = null;
      const now = store.get();
      if (now && now !== saved) { saved = now; continue; }
      if (now === saved) { store.clear(); store.markOut(); }
      break;
    }
  }
  forgetKept();                              // nobody signed in: nothing kept for offline stays on this device
  if (wantInvite && AUTH.claimed) return askInvite();
  signin();
})();
})();
