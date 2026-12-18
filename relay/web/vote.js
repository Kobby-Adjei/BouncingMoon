// The page anyone with a vote's link opens (vote.py): two pages side by side, names hidden, pick the better one. No
// sign-in: this browser keeps a random voter id, and the hub takes one vote per pair from it. The pages run sealed in
// frames of the hub's (CSP sandbox, an origin of their own). Words from the hub are put in as text, never as markup.
(function () {
"use strict";
const root = document.getElementById("vote");
const token = location.pathname.split("/")[2] || "";
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === false || v == null) continue;
    if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(3)) if (kid != null && kid !== false) e.append(kid);
  return e;
}
const fresh = () => { const a = new Uint8Array(18); crypto.getRandomValues(a); return btoa(String.fromCharCode(...a)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""); };
let voter = null;
try { voter = localStorage.getItem("bm_voter"); if (!/^[A-Za-z0-9_-]{16,64}$/.test(voter || "")) { voter = fresh(); localStorage.setItem("bm_voter", voter); } }
catch (e) { voter = fresh(); }            // no storage: a voter for this visit only
let st = null, reveal = null, skip = [], more = false, busy = false, err = "", big = null;
async function call(method, path, body) {
  const r = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined, cache: "no-store" });
  let data = null; try { data = await r.json(); } catch (e) {}
  if (!r.ok) { const x = new Error(data && typeof data.detail === "string" ? data.detail : "That didn't work. Try again in a moment."); x.status = r.status; throw x; }
  return data;
}
async function load() {
  const q = new URLSearchParams({ voter });
  if (skip.length) q.set("skip", skip.join(","));
  if (more) q.set("more", "true");
  try { st = await call("GET", `/v/${encodeURIComponent(token)}/state?${q}`); err = ""; } catch (e) { err = e.message; }
  reveal = null; big = null; draw();
}
async function cast(pick) {
  if (busy || !st || !st.next) return;
  busy = true; draw();
  try { const r = await call("POST", `/v/${encodeURIComponent(token)}/ballot`, { voter, ticket: st.next.ticket, pick }); reveal = r; st.mine = r.mine; err = ""; }
  catch (e) { err = e.message; if (e.status === 409) { busy = false; return load(); } }
  busy = false; draw();
}
// lazy: the frame is laid out before its page loads, so a page that sizes itself on load sees its real width
const frame = (src, label) => h("iframe", { class: "page", src, sandbox: "allow-scripts", referrerpolicy: "no-referrer", loading: "lazy", title: `Page ${label}` });
function side(k) {
  const label = k.toUpperCase(), me = reveal && reveal[k], picked = reveal && reveal.pick === k;
  const restart = (e) => { const f = e.currentTarget.closest(".side").querySelector("iframe"); f.setAttribute("src", f.getAttribute("src")); };
  return h("div", { class: "side" + (picked ? " picked" : "") + (big === k ? " big" : ""), "data-side": k },
    h("div", { class: "bar" }, h("span", { class: "tag", text: label }),
      me ? h("span", { class: "who", text: me.name }) : h("span", { text: "Click inside, then play" }), h("span", { class: "grow" }),
      picked ? h("span", { text: "your pick" }) : null,
      h("button", { class: "tool", type: "button", onclick: restart }, "↻ Restart"),
      h("button", { class: "tool", type: "button", onclick: () => { big = big === k ? null : k; draw(); } }, big === k ? "Smaller" : "⤢ Bigger")),
    frame(st.next[k].src, label),
    reveal ? (me.checks && me.checks.length ? h("div", { class: "foot" }, h("ul", { class: "checks" }, ...me.checks.map((x) =>
      h("li", null, h("b", { class: x.ok ? "ok" : "no", "aria-hidden": "true", text: x.ok ? "✓" : "✗" }), h("span", { class: "vh", text: x.ok ? "Passed: " : "Failed: " }), x.name)))) : null)
      : h("div", { class: "foot" }, h("span", { class: "grow" }), h("button", { class: "btn", type: "button", disabled: busy || null, onclick: () => cast(k) }, `${label} is better`)));
}
// a redraw never moves a frame that is already there (moving one would load its page again and lose the game): while the
// pair is the same, each side keeps its frame and only its bar and foot are drawn again
function patchSide(old, next) {
  old.className = next.className;
  old.querySelector(".bar").replaceWith(next.querySelector(".bar"));
  const was = old.querySelector(".foot"), now = next.querySelector(".foot");
  if (was) was.remove();
  if (now) old.append(now);
}
function draw() {
  const out = [];
  let duel = null;
  if (!st) out.push(h("p", { class: "dim", text: err || "Opening the pair…" }));
  else if (!st.open) out.push(h("p", { class: "vp-say", text: st.say }));
  else {
    const m = st.mine;
    out.push(h("p", { class: "vp-head" }, h("span", { class: "prog", "aria-hidden": "true" }, ...Array.from({ length: Math.min(m.goal, 12) }, (_, i) => h("i", { class: i < m.done ? "on" : null }))),
      h("span", { text: `${m.done} of ${m.goal} for you` })));
    if (!st.next) {
      out.push(h("p", { class: "vp-say", text: m.done ? `Thank you. You judged ${m.done} pair${m.done === 1 ? "" : "s"}.` : "Nothing to judge here now." }),
        m.left ? h("div", { class: "under start" }, h("button", { class: "btn", type: "button", onclick: () => { more = true; load(); } }, "Judge more pairs")) : null);
    } else {
      const old = root.querySelector(".duel");
      if (old && old.dataset.ticket === st.next.ticket) {
        for (const k of ["a", "b"]) patchSide(old.querySelector(`.side[data-side="${k}"]`), side(k));
        duel = old;
      } else duel = h("div", { class: "duel", "data-ticket": st.next.ticket }, side("a"), side("b"));
      out.push(duel);
      const said = reveal && { tie: "You said both work equally well.", neither: "You said neither works." }[reveal.pick];
      out.push(reveal ? h("div", { class: "under start" }, h("button", { class: "btn primary", type: "button", onclick: () => { more = false; load(); } }, m.done >= m.goal ? "Done" : "Next pair"),
        h("span", { class: "dim", text: [said, `${m.done} of ${m.goal} · your vote counts once per pair`].filter(Boolean).join(" ") }))
        : h("div", { class: "under" },
          h("button", { class: "lk", type: "button", disabled: busy || null, onclick: () => cast("tie") }, "Both work equally well"),
          h("button", { class: "lk", type: "button", disabled: busy || null, onclick: () => cast("neither") }, "Neither works"),
          h("button", { class: "skip", type: "button", disabled: busy || null, onclick: () => { skip = [...skip, st.next.ticket].slice(-200); load(); } }, "Skip")));
    }
    if (err) out.push(h("p", { class: "err", role: "alert", text: err }));
  }
  const keep = !!duel && duel.parentNode === root;                          // the duel on screen stays where it is
  for (const n of [...root.childNodes]) if (n !== duel) n.remove();
  if (!keep) { root.append(...out.filter(Boolean)); return; }
  const at = out.indexOf(duel);
  out.slice(0, at).filter(Boolean).forEach((n) => root.insertBefore(n, duel));
  root.append(...out.slice(at + 1).filter(Boolean));
}
load();
})();
