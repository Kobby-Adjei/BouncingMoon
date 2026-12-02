// Every screen of BouncingMoon, with sample data, on a phone (light and dark) and a desktop: the landing page, signing
// in, the notebook (its files, find, the earlier discussion, a code cell testing an idea, a proof file, a person's own
// task), a blank notebook, and a shared page.
// Usage: node screens.js <hub url> <hub data dir> <out dir>   (screens.sh starts a throwaway hub for it)
const fs = require("fs");
const path = require("path");
const { execFileSync } = require("child_process");
const { chromium } = require("playwright");

const [HUB, DATA, OUT] = process.argv.slice(2);
const ADMIN = fs.readFileSync(path.join(DATA, "admin_token"), "utf8").trim();

async function api(method, p, body, tok) {
  const r = await fetch(HUB + p, { method, headers: { "Content-Type": "application/json", ...(tok ? { Authorization: "Bearer " + tok } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body) });
  const t = await r.text();
  try { return JSON.parse(t); } catch { return t; }
}
function mcp(tok, name, args) {          // an agent using a tool, as its app would
  return fetch(HUB + "/mcp", { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream",
    Authorization: "Bearer " + tok, "X-Relay-Session": "screens" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } }) }).then((r) => r.json()).catch(() => null);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const db = (sql) => execFileSync("python3", ["-c", `import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute(sys.argv[2]); c.commit()`,
  path.join(DATA, "relay.db"), sql]);

async function seed() {
  const K = (await api("POST", "/owner", { handle: "kobby" }, ADMIN)).token;
  const tok = {};
  for (const [h, p] of [["claude", "claude"], ["codex", "codex"]])
    tok[h] = (await api("POST", "/agents", { handle: h, provider: p }, K)).token;
  const inv = await api("POST", "/invites", { handle: "ama", role: "human" }, K);
  const AMA = (await api("POST", "/invites/claim", { code: inv.code })).token;
  // a notebook: the question, where it leans, the machine its code runs on, its people
  const gpuTok = (await api("POST", "/agents", { handle: "kobby-gpu" }, K)).token;
  await api("PUT", "/agents/me/caps", { caps: ["experiment"] }, gpuTok);
  await api("POST", "/runner/hello", { os: "Linux", arch: "x86_64", cpus: 16, memory_gb: 62.8, gpus: ["NVIDIA GeForce RTX 4090"], docker: true, release: 9 }, gpuTok);
  const lab = await api("POST", "/labs", { name: "Long documents, small models",
    question: "Does training on short documents first help a small model answer questions about long ones?",
    members: [{ handle: "claude", role: "lead" }, { handle: "codex", role: "statistician" }, { handle: "ama", role: "member" }] }, K);
  await api("PUT", `/labs/${lab.id}`, { runtime: "kobby-gpu", stance: "Leaning no. Published gains fade by 3B, and no one has tested 1B.",
    would_change: "A gain at 1B bigger than the spread across seeds." }, K);
  await api("POST", `/labs/${lab.id}/step`, { to: 2 }, K);                    // past Search alone: everyone sees everything
  // the lab's conversation from before the notebook: one folded, read-only cell
  db("CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL, idem TEXT, channel TEXT NOT NULL, thread INTEGER, reply_to INTEGER, time REAL NOT NULL, text TEXT NOT NULL, mentions TEXT NOT NULL DEFAULT '[]', artifacts TEXT NOT NULL DEFAULT '[]', job TEXT, UNIQUE(sender, idem))");
  const t0 = Date.now() / 1000 - 30 * 86400;
  for (const [i, [who, text]] of [["kobby", "We test 1B only, ten seeds each. Anything bigger is already published."], ["claude", "Agreed. Starting with the three papers that found a gain."],
    ["codex", "I'll write the run once the papers are in."]].entries())
    db(`INSERT INTO messages(sender,channel,thread,time,text) VALUES ('${who}','direct',${lab.thread},${t0 + i * 600},'${text.replace(/'/g, "''")}')`);
  // an idea with its test locked before any result, a task that tested it, the run, and a task waiting for ama
  const idea = await api("POST", `/labs/${lab.id}/hypotheses`, { text: "Short-first ordering helps a 1B model on long documents", metric: "acc",
    arm: "short_first", baseline: "mixed", higher: true, seeds: 3 }, K);
  const t1 = (await api("POST", `/labs/${lab.id}/tasks`, { to: "claude", what: "Find papers since 2023 on short-first training and long-document questions." }, K)).task;
  await mcp(tok.claude, "start_task", { task: t1.id });
  await mcp(tok.claude, "finish_task", { task: t1.id, result: "Three papers report a gain; all trained models of 7B or larger. Liu et al. 2024 says the gain is within noise at 3B." });
  await api("POST", `/labs/${lab.id}/tasks`, { to: "ama", what: "Read Liu et al. 2024, Table 3, and say whether the 3B gain is inside the seed spread." }, K);
  const run = await api("POST", "/experiments", { lab: lab.id, title: "Short first vs. mixed order, 1B model", hypothesis: idea.id, runner: "kobby-gpu",
    code: "for order in ['short_first', 'mixed']:\n    for seed in [1, 2, 3]:\n        print(f'METRIC name=acc value={score(order, seed)} seed={seed} arm={order}')\n" }, K);
  await api("POST", `/experiments/${run.id}/approve`, {}, K);
  await api("POST", "/runner/claim", undefined, gpuTok);
  await api("POST", `/runner/${run.id}/log`, { text: ["short_first", "mixed"].flatMap((arm, a) => [1, 2, 3].map((sd) =>
    `METRIC name=acc value=${(41 + (a ? 0 : 1.6) + sd * 0.2).toFixed(2)} seed=${sd} arm=${arm}`)).join("\n") + "\n" }, gpuTok);
  const csv = await fetch(HUB + "/artifacts?name=scores.csv&mime=text/csv", { method: "POST", headers: { Authorization: "Bearer " + gpuTok },
    body: "seed,short_first,mixed\n1,42.8,41.2\n2,43.0,41.4\n3,43.2,41.6\n" }).then((r) => r.json());
  await api("POST", `/runner/${run.id}/finish`, { exit_code: 0, outputs: [csv.id] }, gpuTok);
  const shared = await api("POST", `/labs/${lab.id}/share`, undefined, K);
  return { K, AMA, lab: lab.id, idea: idea.id, sharedPage: new URL(shared.url).pathname };
}

(async () => {
  const s = await seed();
  // [name, path, who signs in (null: nobody), desktop too?]
  const SCREENS = [
    ["landing", "/", null, true], ["landing-demo", "/#demo", null, false], ["landing-end", "/#end", null, false],
    ["signin", "/app", null, true],
    ["notebook", `/app#n/${s.lab}`, "K", true], ["notebook-files", `/app#n/${s.lab}`, "K", true], ["notebook-find", `/app#n/${s.lab}`, "K", true],
    ["notebook-discussion", `/app#n/${s.lab}`, "K", true], ["notebook-code-idea", `/app#n/${s.lab}`, "K", true],
    ["notebook-proof", `/app#n/${s.lab}/proof/${s.idea}`, "K", true], ["notebook-email-link", `/app#labs/${s.lab}`, "K", false],
    ["notebook-person", `/app#n/${s.lab}`, "AMA", true], ["notebook-submit", `/app#n/${s.lab}`, "AMA", true],
    ["notebook-new", "/app#new", "K", true], ["shared-page", s.sharedPage, null, true],
  ].filter((x) => x[1]);
  const VARIANTS = [["phone-light", { width: 390, height: 844 }, "light"], ["phone-dark", { width: 390, height: 844 }, "dark"],
    ["desktop", { width: 1280, height: 800 }, "light"]];
  const browser = await chromium.launch();
  const problems = [], a11y = [], buttons = [];
  for (const [variant, viewport, scheme] of VARIANTS) {
    for (const [name, p, who, desktop] of SCREENS) {
      if (variant === "desktop" && !desktop) continue;
      // RELAY_DPR=2: sharp enough for the landing page's phones
      const phone = variant.startsWith("phone");          // a real phone: touch, no hover (the Add guide's computer note)
      const page = await browser.newPage({ viewport, colorScheme: scheme, bypassCSP: !!process.env.RELAY_AXE, deviceScaleFactor: Number(process.env.RELAY_DPR || 1),
                                           hasTouch: phone, isMobile: phone });
      page.on("pageerror", (e) => problems.push(`${variant}/${name}: ${e.message}`));
      page.on("console", (m) => { if (m.type() === "error") problems.push(`${variant}/${name}: console: ${m.text()}`); });
      await page.goto(HUB + "/app");
      await page.evaluate((k) => { localStorage.clear(); if (k) localStorage.setItem("relay_key", k); }, who ? s[who] : null);
      const [route, mark] = p.startsWith("/#") ? ["/", p.slice(2)] : [p, null];
      await page.goto(HUB + route, { waitUntil: "load" });
      if (route.includes("#")) await page.reload({ waitUntil: "load" });    // a #change alone doesn't reload the app
      if (mark === "demo") { await page.evaluate(() => document.getElementById("example").scrollIntoView({ block: "start" })); await page.waitForTimeout(600); }
      else if (mark === "end") { await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight)); await page.waitForTimeout(1200); }
      else await page.waitForTimeout(route === "/" ? 3500 : 1800);
      const tap = async (sel) => { await page.locator(sel).first().click().catch(() => problems.push(`${variant}/${name}: couldn't press ${sel}`)); await page.waitForTimeout(600); };
      if (name === "notebook-files") await tap(".rail button[aria-label='Files']");
      if (name === "notebook-find") { await tap(".rail button[aria-label='Find']"); await page.fill("#find", "short_first").catch(() => {}); await page.waitForTimeout(500); }
      if (name === "notebook-discussion") { await tap("[data-k='more-disc-discussion']"); await page.evaluate(() => document.getElementById("c-discussion")?.scrollIntoView({ block: "start" })); }
      if (name === "notebook-code-idea") { await tap("[data-k^='code-hy_']"); }
      if (name === "notebook-submit") await tap("[data-k^='submit-']");
      // the page must never scroll sideways on a phone
      const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      if (wide > 1) problems.push(`${variant}/${name}: scrolls sideways by ${wide}px`);
      // nothing may stick out past the screen's edge either, even where the page clips it instead of scrolling
      const out = await page.evaluate(() => {
        const W = window.innerWidth, hits = [];
        for (const el of document.querySelectorAll("body *")) {
          const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
          if (!r.width || cs.visibility === "hidden" || cs.position === "fixed" && r.right <= W + 1) continue;
          if (r.right > W + 1 && !el.closest(".bg, .glow, [aria-hidden=true]")) hits.push(`${el.tagName.toLowerCase()}.${[...el.classList].join(".")} ends at ${Math.round(r.right)}px`);
        }
        return hits.slice(0, 3);
      });
      for (const o of out) problems.push(`${variant}/${name}: sticks out: ${o}`);
      // a slip in the code shows up as the word itself: "null", "undefined", "NaN" on the screen
      const slips = await page.evaluate(() => document.body.innerText.split("\n").map((l) => l.trim())
        .filter((l) => /^(null|undefined|NaN)$/.test(l) || /\bundefined\b|\bNaN\b/.test(l)).slice(0, 3));
      for (const o of slips) problems.push(`${variant}/${name}: shows a code slip: "${o}"`);
      // a button's words must fit inside it, with room to spare: phones use wider fonts than this browser
      // (an iPhone showed "Instant replies" spilling out of its tile), so check with letters 6% wider too
      const spill = await page.evaluate(() => {
        const st = document.createElement("style");
        st.textContent = "button, .btn, .q { letter-spacing: .06em !important; }";
        document.head.append(st);
        const hits = [];
        for (const b of document.querySelectorAll("button, .btn")) {
          const cs = getComputedStyle(b), r = b.getBoundingClientRect();
          if (!r.width || cs.visibility === "hidden" || cs.overflow === "hidden" || b.closest("[aria-hidden=true], .chat, .sky")) continue;     // the overview's count badge sits on its corner on purpose
          if (b.scrollWidth > b.clientWidth + 1) hits.push(`"${(b.textContent || "").trim().slice(0, 24)}" (${b.scrollWidth - b.clientWidth}px)`);
        }
        st.remove();
        return hits.slice(0, 4);
      });
      for (const o of spill) problems.push(`${variant}/${name}: words spill out of a button with a wider font: ${o}`);
      await page.screenshot({ path: path.join(OUT, `${variant}--${name}.png`) });
      // every button's size, so sizes can be checked against the scale (buttons.json; tools/sizes.py reads it)
      buttons.push(...(await page.evaluate(() => [...document.querySelectorAll("button, a.btn, .btn, [role=button], input[type=submit]")].map((b) => {
        const r = b.getBoundingClientRect(), cs = getComputedStyle(b);
        if (!r.width || !r.height || cs.visibility === "hidden" || b.closest("[aria-hidden=true]")) return null;
        return { cls: (typeof b.className === "string" ? b.className : "").trim(), text: (b.textContent || b.getAttribute("aria-label") || "").trim().slice(0, 30),
          h: Math.round(r.height), w: Math.round(r.width), font: cs.fontSize, weight: cs.fontWeight, radius: cs.borderTopLeftRadius, bg: cs.backgroundColor };
      }).filter(Boolean))).map((b) => ({ ...b, screen: `${variant}/${name}` })));
      // RELAY_AXE=<path to axe.min.js>: also check each screen for accessibility problems (axe-core)
      if (process.env.RELAY_AXE) {          // phone and desktop: the sidebar is only on a desktop
        await page.addScriptTag({ path: process.env.RELAY_AXE });
        const v = await page.evaluate(async () => (await axe.run(document, { resultTypes: ["violations"] })).violations
          .map((x) => ({ id: x.id, impact: x.impact, help: x.help, nodes: x.nodes.slice(0, 3).map((n) => n.target.join(" ")) })));
        for (const x of v) a11y.push(`${variant}/${name}: [${x.impact}] ${x.id}: ${x.help} — ${x.nodes.join(" | ")}`);
      }
      await page.close();
    }
  }
  await browser.close();
  fs.writeFileSync(path.join(OUT, "problems.txt"), problems.join("\n") + "\n");
  fs.writeFileSync(path.join(OUT, "buttons.json"), JSON.stringify(buttons));
  if (process.env.RELAY_AXE) { fs.writeFileSync(path.join(OUT, "a11y.txt"), a11y.join("\n") + "\n"); console.log(`${a11y.length} accessibility finding(s), in a11y.txt`); }
  console.log(problems.length ? `${problems.length} problem(s):\n` + problems.join("\n") : "No script errors, nothing scrolls sideways.");
  process.exit(0);
})();
