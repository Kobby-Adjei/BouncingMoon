"""The website: landing page, app, static files, and becoming the hub's owner."""
import glob
import json
import os
import re

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "admin-test-token"
WEB = os.path.join(os.path.dirname(__file__), "..", "web")


@pytest.fixture
def hub(tmp_path):
    return TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN))


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_pages_and_static_files_are_served_with_a_strict_policy(hub):
    assert "We have only seen one side." in hub.get("/").text and hub.get("/classic").status_code == 404
    assert hub.get("/welcome", follow_redirects=False).headers["location"] == "/"
    for path, kind in [("/app", "text/html"), ("/", "text/html"), ("/static/app.js", "text/javascript"),
                       ("/static/relay.css", "text/css"),
                       ("/static/mark.svg", "image/svg+xml"), ("/static/icon-512.png", "image/png")]:
        r = hub.get(path)
        assert r.status_code == 200 and r.headers["content-type"].startswith(kind), path
        csp = r.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "media-src 'self'" in csp and "default-src 'none'" in csp, path
        assert r.headers["x-content-type-options"] == "nosniff", path
    for bad in ["/static/../hub.py", "/static/hub.py", "/static/nope.js", "/static/specials.js"]:
        assert hub.get(bad).status_code == 404, bad


def test_media_files_stream_in_byte_ranges(hub):
    """Safari and iOS will not play a video unless the server answers range requests: every media file
    the site ships is served that way (the icon stands in for them here)."""
    full = hub.get("/static/icon-512.png")
    assert full.headers.get("accept-ranges") == "bytes" and "max-age" in full.headers["cache-control"]
    r = hub.get("/static/icon-512.png", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100 and r.content == full.content[:100]
    assert r.headers["content-range"] == f"bytes 0-99/{len(full.content)}"
    assert "media-src 'self'" in r.headers["content-security-policy"]


def test_the_landing_page_says_one_thing_plainly(hub):
    page = open(os.path.join(WEB, "landing.html")).read()
    served = hub.get("/").text
    # one thought, told by photographs, and one action: no made-up lab, no pictures of the app
    assert "We have only seen one side." in page and "Every field has a far side." in page and "Yours." in page
    assert 'aria-label="AI"' in page and '<span class="seen">YOU</span>' in page
    assert "made up" not in served and "{{" not in served and "autoplay" not in page.lower()
    assert page.count("Ask for an invite") == 1
    # the page's one script is the site's own file (the policy allows no inline script), and every photo ships with the hub
    assert re.findall(r"<script[^>]*>", page) == ['<script src="/static/landing.js">']
    js = hub.get("/static/landing.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert "getHours()" in js.text and "fetch(" not in js.text
    for name in re.findall(r'href="/static/(landing-[a-z]+\.webp)"', page):
        r = hub.get(f"/static/{name}")
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp", name
    assert len(set(re.findall(r'/static/(landing-[a-z]+\.webp)', page))) == 5
    for words in ("working as one", "It just happens", "any MCP app", "instantly", "seamless", "open source", "any AI",
                  "revolution", "supercharge", "unlock", "comes back"):
        assert words.lower() not in served.lower(), words
    assert "/static/serif-400-latin.woff2" in page and hub.get("/static/serif-400-latin.woff2").status_code == 200


def test_the_landing_example_is_public_and_does_not_expose_notebook_records(hub):
    assert 'href="/example">View an example notebook' in hub.get("/").text
    response = hub.get("/example")
    assert response.status_code == 200 and "script-src 'self'" in response.headers["content-security-policy"]
    assert "Example notebook with simulated results. Read-only." in response.text
    assert "Pilot run" in response.text and "Second opinion" in response.text
    assert "<form" not in response.text and "<script" not in response.text


def test_the_home_page_shows_the_owners_shared_lab(hub):
    owner = hub.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    hub.post("/agents", headers=H(owner), json={"handle": "claude"})
    inv = hub.post("/invites", headers=H(owner), json={"handle": "ama", "role": "human"}).json()
    ama = hub.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    lab = hub.post("/labs", headers=H(owner), json={"name": "Tokenizers", "question": "Do byte tokenizers help small models?",
                                                    "members": [{"handle": "claude", "role": "lead"}]}).json()
    assert hub.put("/home-lab", headers=H(owner), json={"lab": lab["id"]}).status_code == 400   # share it first
    hub.post(f"/labs/{lab['id']}/share", headers=H(owner))
    assert hub.put("/home-lab", headers=H(ama), json={"lab": lab["id"]}).status_code == 400     # the owner chooses
    assert hub.put("/home-lab", headers=H(owner), json={"lab": lab["id"]}).json() == {"home": lab["id"]}
    page = hub.get("/").text
    assert "kobby has opened one lab for reading." in page and ">Do byte tokenizers help small models?</a>" in page
    assert 'href="/l/' in page                                                                # its read-only page
    hub.delete(f"/labs/{lab['id']}/share", headers=H(owner))                                   # unshared: the link goes
    assert "opened one lab for reading" not in hub.get("/").text


def test_no_script_writes_html():
    for path in glob.glob(os.path.join(WEB, "*.js")):
        src = open(path).read()
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert bad not in src, f"{bad} in {os.path.basename(path)}"


def test_landing_page_never_calls_the_api():
    src = open(os.path.join(WEB, "landing.html")).read()
    assert "fetch(" not in src and "XMLHttpRequest" not in src


def test_becoming_the_owner(hub):
    agent = hub.post("/agents", headers=H(ADMIN), json={"handle": "codex"}).json()["token"]
    # only the admin token can make an owner, and only a person's name
    assert hub.post("/owner", headers=H(agent), json={"handle": "kobby"}).status_code == 403
    assert hub.post("/owner", headers=H(ADMIN), json={"handle": "codex"}).status_code == 409
    assert hub.post("/owner", headers=H(ADMIN), json={"handle": "admin"}).status_code == 400
    r = hub.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()
    me = hub.get("/agents/me", headers=H(r["token"])).json()
    assert me["handle"] == "kobby" and me["owner"] is True and me["role"] == "human"
    # the owner can run the hub as themselves...
    assert hub.post("/agents", headers=H(r["token"]), json={"handle": "muse", "provider": "muse"}).status_code == 200
    assert hub.post("/invites", headers=H(r["token"]), json={"handle": "gemini"}).status_code == 200
    assert hub.post("/labs", headers=H(r["token"]), json={"name": "hi", "members": [{"handle": "muse", "role": "lead"}]}).status_code == 200
    # ...and an ordinary agent still can't
    assert hub.post("/agents", headers=H(agent), json={"handle": "x"}).status_code == 403
    listed = {a["handle"]: a for a in hub.get("/agents", headers=H(agent)).json()}
    assert listed["kobby"]["owner"] is True and listed["codex"]["owner"] is False
    # running it again for the same person gives a fresh key and retires the old one
    r2 = hub.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()
    assert hub.get("/agents/me", headers=H(r["token"])).status_code == 401
    assert hub.get("/agents/me", headers=H(r2["token"])).json()["owner"] is True


def test_a_shared_link_shows_relays_card_and_phones_can_add_it_to_the_home_screen(hub):
    page = hub.get("/").text
    assert '<meta property="og:image" content="http://testserver/og.png">' in page
    assert '<meta name="twitter:card" content="summary_large_image">' in page and "{{origin}}" not in page
    img = hub.get("/og.png")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and img.content[:4] == b"\x89PNG"
    m = hub.get("/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    j = m.json()
    assert j["name"] == "BouncingMoon" and j["start_url"] == "/app" and {i["sizes"] for i in j["icons"]} >= {"192x192", "512x512"}
    assert "manifest-src 'self'" in hub.get("/app").headers["content-security-policy"]


def app_files():
    return open(os.path.join(WEB, "app.js")).read(), open(os.path.join(WEB, "app.html")).read()


def test_the_app_is_one_screen_a_notebook():
    """Colab's frame: the file name and menus on top, a toolbar that adds cells, contents and files on the left, the
    machine at the top right. A lab is a notebook, read in one call."""
    js, html = app_files()
    assert 'const MENUS = () => [["File", fileMenu], ["Edit", editMenu], ["View", viewMenu], ["Insert", insertMenu], ["Runtime", runtimeMenu], ["Agents", agentsMenu], ["Help", helpMenu]];' in js
    for add in ('add("+ Code", "code"', 'add("+ Text", "text"', 'add("+ Idea", "idea"', 'insert("Paper", "paper"', '"Run overnight…"'):
        assert add in js, add
    # asking an agent is the box at the bottom, not a toolbar button and a draft cell; the step the notebook is on is a
    # small button under the question (it opens the plan), never a control in the toolbar
    assert '"+ Ask"' not in js and "ask(d, preset)" not in js and '"data-k": "steps"' not in js and 'class: "stepbtn", type: "button", "data-k": "plan"' in js
    assert 'const ASK_REST = "Ask or tell the team… · @name picks who";' in js and "placeholder: ASK_REST," in js and 'stand(drawn("ask", askBar))' in js and ".askbar { position: sticky; bottom: 0;" in html
    assert 'h("div", { class: "rail" }, tab("toc", "Table of contents", ICON.toc), tab("files", "Files", ICON.files), tab("find", "Search", ICON.find),' in js
    assert 'cmOn() ? tab("comments", ' in js            # comments (relay/comments.py): a fourth tab, for the notebook's people
    assert 'api("GET", `/labs/${enc(id)}/notebook` + (ui.showHidden ? "?hidden=1" : ""))' in js and "function runtimeButton()" in js
    # it opens on the notebook last open, else the newest, else a blank one with a question box
    assert 'go(pick ? `n/${pick.id}` : "new", true);' in js and '"aria-label": "Your question"' in js and "Papers to start from: arXiv ids or links" in js
    assert '<main class="nb"' not in html and 'h("main", { class: "nb", id: "nb" }, main)' in js       # drawn by the script, from the hub's data
    assert "/static/relay.css" not in html and "max-width: 680px" not in html                          # its own plain page: no centred column


def test_the_shell_is_the_approved_design():
    """The redesign's shell. Row one: the mark, the name, the menus, the agents' faces, you. Row two: + Code, + Text, + Idea,
    ⌘K, the machine, and money only when it runs low. The founder's rules for it: nothing on the logo, an agent's state at
    rest is its ring and no words, an icon only where it means one thing, no arrow or swap glyphs, a menu's right column
    is a live value, and "+ Code", "+ Text" and "Swap" stay words. (The same in a browser: relay/tests/parity/shell.py.)"""
    import re
    js, html = app_files()
    cut = lambda a, b: js[js.index(a):js.index(b, js.index(a))]
    top = cut("function topRow() {", "function faces() {")
    logo = [line for line in top.split("\n") if 'class: "logo"' in line]
    assert len(logo) == 1 and logo[0].rstrip().endswith('title: "All notebooks", onclick: openSheet }, ICON.mark(30)),') and "NEEDS" not in top   # never a badge or a count on it
    assert "faces(), meButton());" in top and "share" not in top.lower() and "runtimeButton" not in top
    faces = cut("function faces() {", "// ------------------------------------------------------------------ autopilot")
    assert "avatar(p.handle, ringOf(s))" in faces and 'const ringOf = (s) => s === "work" ? "busy" : s === "stuck" ? "stuck" : s === "wait" ? "need" : s === "pause" ? "pause" : "";' in js and "`Agents: ${st.map(([p, s]) => `${nm(p.handle)} ${STATE_WORDS[s]}`).join(\", \")}`" in faces
    # the people in it with you show too, after the agents and with no ring: a person who joins shows up
    assert 'avatar(f.handle, ""); a.classList.add("pface");' in faces and "whose(p) === f.handle" in faces and "People: ${folk.map" in faces and ".faces > :not(.pface) + .pface" in html
    assert "text:" not in faces and "h(\"span\"" not in faces                                    # no words beside the faces
    assert ".av.busy { box-shadow: none; border: 2px dashed var(--amber);" in html and ".av.stuck { box-shadow: none; border: 3px double var(--red); }" in html
    # a face has no colour of its own: you are solid ink, everyone else paper with an ink line
    assert "background:" not in cut("function avatar(", "// ---- a name in running text.") and ".av.me { background: var(--ink); color: var(--bg); box-shadow: none; }" in html
    bar = cut("function toolbar() {", "const jump = (id) =>")
    assert '"aria-keyshortcuts": "Meta+K Control+K"' in bar and "runtimeButton(), budgetChip());" in bar
    for gone in ("autopilot", "pause", "nowbtn", "night", "paper"):
        assert gone not in bar.lower(), gone
    # the machine opens where code runs, with its cloud's icon and name; with none chosen it goes straight there too
    rt = cut("function runtimeButton() {", "// The notebook's money.")
    assert '"aria-haspopup": "dialog", title: say, "aria-label": say, onclick: runtimeSheet }' in rt and "IC.cloud()" in rt and 'onclick: runtimeSheet, title: isHead() ? "Choose where code runs"' in rt and "ICON.down" not in rt
    # the menus: an explanation is never in the right column (it is a count, a price, a key, on or off), and no arrows
    menus = cut("// ------------------------------------------------------------------ the menus: only what does something", '// ------------------------------------------------------------------ "needs you"')
    assert set(re.findall(r'about: "([^"]*)"', menus)) <= {"", "?"}, set(re.findall(r'about: "([^"]*)"', menus))
    people = cut("function agentsSheet() {", "// Every agent on the hub, yours first") + cut("// Me: behind your own picture", "async function downloadMyData")
    for glyph in "→←⇄↔⇆↩":
        assert glyph not in menus + top + faces + bar + people, glyph
    assert '{ label: "Swap", sub: swap(p) }' in people and '{ head: "Role", quiet: true }' in people and '{ label: "Leave this notebook"' in people
    assert set(re.findall(r'icon: "(\w+)"', menus + people)) <= {"plus", "down", "share", "clock", "edit", "folder", "search", "code", "play", "stop"}
    for name in re.findall(r'icon: "(\w+)"', menus + people):
        assert f"  {name}: " in cut("const IC = {", "\n};") or f" {name}: p16(" in cut("const IC = {", "\n};"), name
    # every menu item is a command: ⌘K reads the menus, nothing is listed by hand twice
    cmds = cut("function commands() {", "function openCmd() {")
    assert "for (const [name, items] of MENUS()) walk(name, items());" in cmds and 'walk("Me", accountItems());' in cmds
    assert 'walk("Needs you", needsElsewhere().map(' in cmds and 'walk("Cell", cellCommands());' in cmds
    assert '(e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k"' in js
    # the rail keeps what's used all the time; Runs, Activity and Keys open in the same panel from their menus
    assert 'const off = ["runs", "activity"].includes(ui.side);' in js and 'run: () => showSide("activity")' in js and '{ label: "Keys…", run: () => openKeys() }' in js
    # the contents: each state a mark from the one set, with its word
    assert 'const TOC_MARK = { ok: ["check", "ok", "done"], fail: ["x", "no", "failed"], need: ["need", "need", "needs you"], work: ["work", "wk", "working"], wait: ["wait", "dim", "waiting"] };' in js
    assert 'role: "img", title: word || says, "aria-label": word || says' in js
    # A keeps Colab's meaning
    assert '(k === "a" || k === "b") && NB.me.member && isPerson()) { e.preventDefault(); addDraft("code"); }' in js
    # what the shell replaced is gone, not kept beside it
    for gone in ("function needsButton(", "function budgetPop(", "function popover(", "function nowPanel(", "function planCard(", "function savedWord(", "ICON.now", "ICON.night", '"Add agent", ICON.down()'):
        assert gone not in js, gone
    for gone in (".menubar .saved", ".toolbar .sep", ".toc a.l2", ".nowrow", ".plancell", ".btn.needs", ".people"):
        assert gone not in html, gone


def test_every_kind_of_cell_is_drawn():
    js, _ = app_files()
    from relay import notebook
    src = open(notebook.__file__).read()
    for kind in ("task", "check", "idea", "run", "experiment", "verdict", "novelty", "paper", "night", "signoff"):
        assert f'"kind": "{kind}"' in src, kind                              # the hub sends it
        assert f"{kind}: {kind}Cell" in js, kind                              # and the notebook draws it
    # a cell is its run button and count, what ran with who wrote it, then what came out
    assert 'h("div", { class: "gut" }, ...(run && run.classList.contains("stop") ? [gutNum(n, mark), run] : [run, gutNum(n, mark)]))' in js
    # its state sits raised beside the number, like an exponent: the number takes the state's colour, the mark keeps the word
    assert 'return tone ? h("span", { class: "nm " + tone, title: mark.title }, num, mark) : [num, mark];' in js
    html = open(os.path.join(WEB, "app.html")).read()
    assert 'next[0].querySelector("#nb").dataset.digits = String(n).length;' in js and '.nb[data-digits="3"] .gut { flex-basis: 56px; }' in html   # [123] keeps its mark raised on a phone
    assert ".gut .nm .mk > span:not(.vh) { display: none; }" in html                  # the time is in the hover and the screen reader
    assert ".gut .nm.no > span:first-child { text-decoration: underline wavy var(--red) 1px;" in html   # a failed number is marked by more than its colour
    assert "function byline(" not in js and "const byline = (handle) =>" in js and '"Hub, no model"' in js
    # a cell being written runs with its button, or Ctrl+Enter and Shift+Enter as in any notebook
    assert 'e.key === "Enter" && (e.ctrlKey || e.metaKey || (e.shiftKey && e.target.tagName === "TEXTAREA"))' in js


def test_only_what_the_hub_can_do_has_a_button():
    """Each cell's action is a real call; nothing about conversations, shared media, wake-ups or saved website keys is
    left in the app. Notifications are back only as "needs you" (test_needs.py)."""
    import re
    js, html = app_files()
    for call in ('api("POST", "/experiments", { thread: lab.thread', "`/experiments/${enc(c.id)}/approve`", "`/labs/${enc(lab)}/tasks`, { to, what: m.what", "`/labs/${enc(d.lab)}/idea-drafts`", "`/idea-drafts/${enc(id)}/lock`",
                 "`/idea-drafts/${enc(id)}/change`", "`/idea-drafts/${enc(id)}/hub`", "`/idea-drafts/${enc(id)}`",
                 "`/hypotheses/${enc(x.id)}/test`", "`/hypotheses/${enc(x.id)}/prior-work/ask`", "`/hypotheses/${enc(x.id)}/decide`", "`/labs/${enc(d.lab)}/papers`",
                 "`/papers/${enc(c.id)}/dig`", "`/labs/${enc(d.lab)}/nights`", "`/nights/${enc(c.id)}/stop`", "`/code-runs/${c.run}/rerun${gone ? \"?rebuild=true\" : \"\"}`", "`/hypotheses/${enc(v.id)}/receipt`",
                 "`/labs/${enc(LAB)}/step`", "`/labs/${enc(lab)}/run-step`", "`/labs/${enc(LAB)}/share`", "`/tasks/${task}/stop`",
                 "`/tasks/${c.task}/finish`", "`/files/${enc(f.id)}/original`", "`/artifacts?name=", "`/labs/${enc(id)}/files`"):
        assert call in js, call
    # a lab file's bytes go up as an artifact and into the lab (POST /labs/{id}/files): the only use of /artifacts
    gone = re.findall(r'["`]/(threads|messages|contacts|media|approvals|inbox|shortcuts|keys|search|jobs)\b', js)
    assert gone == [], gone
    for word in ("wake", "conversation", "/push/act", "/push/devices/kinds"):
        assert word not in js, word
    pushes = set(re.findall(r'["`](/push/[a-z/]+)', js)) | set(re.findall(r'["`](/me/(?:prefs|needs))', js))
    assert pushes == {"/push/key", "/push/devices", "/push/devices/remove", "/push/test", "/me/prefs", "/me/needs"}, pushes
    assert "%papers" not in js and "%%idea" not in js                        # the design's magic commands became buttons and cells


def test_plain_words_for_the_checks():
    """An idea, its checks, a second opinion and a proof file: the old words (hypothesis, gate, rival check, receipt)
    stay in the hub's API and never reach the page as the app's own words."""
    import re
    js, html = app_files()
    words = re.sub(r"/hypotheses|hypothesis:|\.hypotheses|\.gates|g\.rival|rival\b(?=[ .)])|/receipt|receipt-key|relay\.receipt", "", js)
    for old in ("ypothes", "gate", "Gate", "rival", "Rival", "eceipt", "lab's", "the lab ", "a lab "):
        assert old not in words.replace("navigator", "").replace("A notebook is a lab", "").replace("with the lab;", ""), old
    for said in ('"locked first"', 'pass: "beats chance"', '"second opinion"', '"not shown before"', "`proof/${x.label}.json`", '"Not convinced"', '"Has anyone shown this?"'):
        assert said in js, said
    assert 'if (x.status === "survived") return x.novelty.state === "new" ? ["New", "ok"]' in js      # new only when it held and a search found nothing
    # a check is a mark and two words; its sentence (the hub's own) shows when asked for
    assert 'function chk(key, state, label, says)' in js and '"aria-expanded": String(open)' in js


def test_the_verdict_is_drawn_from_the_hubs_numbers():
    js, _ = app_files()
    a = js.index("function stripPlot(x)")
    plot = js[a:js.index("function forestPlot(", a)]
    assert "x.gates.code.test" in plot and "t.rows" in plot and 'role: "img", "aria-label":' in plot      # the rows the hub counted; said in words too
    stats = js[js.index("function statsText(x)"):js.index("function ideaChecks(")]
    assert "x.stats" in stats and "st.t" in stats and "st.df" in stats and "t.p_win" in stats            # nothing is worked out in the browser
    assert "Math.sqrt" not in js and "variance" not in js
    v = js[js.index("function verdictCell("):js.index("function noveltyCell(")]
    assert 'text: `The result · ${iname(x)}`' in v and "plainChecks(x, det)" in v and "statsText(x)" in v     # plain words first; the numbers under Details


def test_sign_in_and_adding_agents_are_kept():
    js, _ = app_files()
    for kept in ('api("POST", "/auth/passkey/options", {}, null)', 'api("POST", "/auth/email", { email: v }, null)', 'api("POST", "/auth/verify", { email, code: v }, null)',
                 'api("POST", "/invites/claim", { code }, null)', 'api("POST", "/owner", { handle })', 'api("POST", "/auth/session/owner", {}, r.token)',
                 '"Use a recovery code"', '"Use the setup code"', 'history.replaceState(null, "", "/join")', "Copy your recovery code first"):
        assert kept in js, kept
    # an agent on a model key, or Claude Code or Codex through the one-line helper; each takes a role in the notebook
    # a person's keys are saved in Keys (checked with the company first); Add agent asks for none, it uses them
    # many keys per company: each added, replaced, tested, reordered and removed by its own name
    assert 'await api("POST", `/me/keys/${enc(g.id)}/add`, b)' in js and 'await api("PUT", `/me/keys/${enc(g.id)}/${enc(x.key)}`, b)' in js and 'api("POST", "/hosted/agents"' in js
    assert 'return { token_id: tid.value.trim(), token_secret: sec.value.trim(), ...label }' in js and 'api("PUT", `/me/keys/${enc(g.id)}/order`, { keys: names })' in js
    assert 'api("POST", "/helpers/invite", { name, app: kind.value })' in js
    assert "const installLine = (code, kind) => `curl -fsSL ${ORIGIN}/install.sh | sh -s -- ${code} ${kind}`;" in js
    assert 'const ROLE_ORDER = ["lead", "researcher", "skeptic", "fact-checker", "statistician", "writer", "member"];' in js
    assert "api(\"POST\", `/labs/${enc(LAB)}/members`, { handle: p.handle, role: r })" in js    # the head changes a role, in the row's menu
    assert 'navigator.serviceWorker.register("/sw.js", { scope: "/" })' in js
    # a deploy reaches an open page: it checks for the new copy, and loads again when it takes over (not while you type)
    assert 'addEventListener("controllerchange"' in js and "reg.update()" in js and 'document.querySelector("dialog.sheet[open]")' in js
    assert "a.value.trim()" in js     # an empty focused box isn't typing: the composer is focused on every load
    # a stale page waiting on a field it was only clicked into: it loads once the focus leaves it empty and the pointer is
    # up and the page still a moment, or after half a minute untouched in one (keys, pointer, wheel and scroll all count as
    # use), and every way (the hidden tab's too) brings the Ask box's focus back (bm_ask_focus, askBar)
    sw = js[js.index('if ("serviceWorker" in navigator) {'):js.index("function forgetKept()")]
    assert sw.count("reload()") >= 4 and sw.count("location.reload()") == 1 and 'sessionStorage.setItem("bm_ask_focus", LAB)' in sw
    assert 'document.addEventListener("focusout"' in sw and "field(e.target) && empty(e.target)) whenStill()" in sw
    assert 'for (const k of ["keydown", "pointermove", "wheel", "scroll"]) document.addEventListener(k, active, { capture: true, passive: true });' in sw
    assert 'for (const k of ["pointerup", "pointercancel"])' in sw and "if (held || busy() || Date.now() - activeAt < STILL) return whenStill();" in sw
    # a tap under way holds the load too: a menu open, a press on its way, a row saying what a tap did, selected text
    assert "!!openMenu || ui.sending.size > 0 || [...(ui.doneRows || new Map()).values()].some((v) => v.until > Date.now())" in sw
    assert "!held && Date.now() - activeAt > 30000" in sw and "setTimeout(() => { if (stale && !busy()" not in sw
    html = open(os.path.join(WEB, "app.html")).read()
    assert "html:has(dialog:modal), html:has(.reader) { overflow: hidden;" in html   # nothing scrolls beneath a sheet
    assert "html:has(dialog:modal) body, html:has(.reader) body { overflow: clip; }" in html   # and the sidebar stays stuck
    assert "html:has(.viewer.cmpv) { overflow: hidden;" in html and "html:has(.viewer.cmpv) body { overflow: clip; }" in html


def test_adding_an_agent_labels_its_name_and_sends_server_addresses_to_keys():
    js, _ = app_files()
    name_field = js[js.index("function agentHandleField("):js.index("function computerWord(")]
    hosted = js[js.index("async function hostedSheet("):js.index("async function helperSheet(")]
    helper = js[js.index("async function helperSheet("):js.index("let KEYS = null;")]
    assert 'h("label", { class: "lab", for: name.id }, "Name")' in name_field
    assert 'h("span", { "aria-hidden": "true" }, "@"), name' in name_field
    assert "Its address here" not in js and "Lowercase, and it stays." not in js
    assert "slug(name);" in name_field
    assert "That's a server address. It goes in " in name_field
    assert 'onclick: () => openKeys("own", true) }, "Keys"), ".")' in name_field
    assert "if (!check()) { name.focus(); return false; }" in name_field
    assert "agentHandleField(name)" in hosted and "state.handle.validate()" in hosted
    assert "agentHandleField(free())" in helper and "if (!handle.validate()) return;" in helper


def test_add_agent_validates_addresses_and_only_opens_your_own_agent():
    js, _ = app_files()
    name_field = js[js.index("function agentHandleField("):js.index("function computerWord(")]
    got = _node(name_field + r"""
let uid = 0;
const h = (tag, props, ...children) => ({ ...props, children });
const fill = (el, message) => { el.message = message; };
const slug = () => {};
const input = () => ({
  attributes: {},
  addEventListener(event, handler) { this.oninput = handler; },
  setAttribute(key, value) { this.attributes[key] = value; },
  removeAttribute(key) { delete this.attributes[key]; },
  focus() { this.focused = true; },
});
const ME = { handle: "me", owner: true };
const AGENTS = {
  mine: { handle: "mine", name: "MyAgent", person: "me" },
  theirs: { handle: "theirs", name: "TheirAgent", person: "member" },
};
const mayEdit = () => ME.owner;
let opened = null;
const openAgentSettings = (handle) => { opened = handle; };
const field = agentHandleField("");
const err = field.el.children[2];
function validate(value) {
  opened = null;
  field.name.focused = false;
  field.name.value = value;
  const valid = field.validate();
  return { valid, opened, hidden: err.hidden, message: err.message, focused: field.name.focused,
    described: field.name.attributes["aria-describedby"] === err.id };
}
const addresses = ["model://host", "WWW.host", "host/path", "192.168.0.1",
  ...["com", "ai", "io", "org", "net", "co", "dev", "app"].map((tld) => "model." + tld)];
const names = ["research.v2", "http-checker", "research.dev-notes", "www-checker", "256.168.0.1"];
const results = {
  addresses: addresses.map(validate), names: names.map(validate),
  mine: validate("mine"), my_alias: validate("MyAgent"),
  theirs: validate("theirs"), their_alias: validate("TheirAgent"),
};
field.name.value = "new-name";
field.name.oninput();
console.log(JSON.stringify({ ...results, edited: err.hidden }));
""")
    for address in got["addresses"]:
        assert not address["valid"] and address["focused"] and address["described"] and not address["hidden"]
        assert address["message"]["children"][0] == "That's a server address. It goes in "
    assert all(name["valid"] and name["hidden"] and not name["described"] for name in got["names"])
    for own in ("mine", "my_alias"):
        assert not got[own]["valid"] and got[own]["opened"] == "mine"
    for other in ("theirs", "their_alias"):
        assert got[other] == {"valid": False, "opened": None, "hidden": False, "message": "That name is taken.",
                              "focused": True, "described": True}
    assert got["edited"]


def test_joining_an_existing_agent_only_closes_the_dialog_that_started_it():
    js, _ = app_files()
    agents_sheet = js[js.index("function agentsSheet("):js.index("// Every agent on the hub, yours first")]
    got = _node(agents_sheet + r"""
const NB = { people: {}, cells: [] };
const usable = () => [{ handle: "agent" }];
const nm = (handle) => handle;
const who = () => ({ kind: "Codex" });
const isHead = () => true, isPerson = () => true, mayEdit = () => true;
const IC = { plus: () => null };
const h = (tag, props, ...children) => ({ props, children });
const fill = (node, ...children) => { node.children = children; };
const newAgentItems = () => [];
const refresh = async () => {};
const done = () => {};
const toast = (message) => { throw new Error(message); };
let dialogs, joinItem, finishJoin, editor;
const joinNotebook = () => new Promise((resolve) => { finishJoin = resolve; });
const document = { querySelector: () => dialogs.find((dialog) => dialog.open) };
const allAgentsSheet = (handle) => { editor = handle; };
const openAgentSettings = (handle) => { dialogs.forEach((dialog) => dialog.close()); allAgentsSheet(handle); };
const menu = (_, items) => { joinItem = items[0]; };
function makeDialog() {
  const dialog = { open: true, close() { this.open = false; } };
  dialogs.push(dialog);
  return dialog;
}
function sheet({ body }) {
  const dialog = makeDialog();
  body.closest = (selector) => selector === "dialog" || (selector === "dialog[open]" && dialog.open) ? dialog : null;
  body.children.at(-1).children[0].props.onclick({ currentTarget: null });
  return dialog;
}
async function join({ openSecond = false, closeFirst = false } = {}) {
  dialogs = [];
  editor = null;
  const first = agentsSheet();
  const pending = joinItem.run();
  if (closeFirst) first.close();
  const second = openSecond ? makeDialog() : null;
  finishJoin();
  await pending;
  return { first: first.open, second: second?.open ?? null, editor };
}
(async () => {
  console.log(JSON.stringify({
    alone: await join(),
    stacked: await join({ openSecond: true }),
    replaced: await join({ openSecond: true, closeFirst: true }),
  }));
})();
""")
    assert got["alone"] == {"first": False, "second": None, "editor": "agent"}
    assert got["stacked"] == {"first": False, "second": True, "editor": None}
    assert got["replaced"] == {"first": False, "second": True, "editor": None}


def test_the_saved_copy_of_the_app_names_files_that_exist(hub):
    import re
    sw = hub.get("/sw.js").text
    files = re.search(r"const SHELL_FILES = \[(.*?)\];", sw, re.S).group(1)
    paths = re.findall(r'"([^"]+)"', files)
    assert "/app" in paths and "/static/app.js" in paths and len(paths) >= 5
    for path in paths:                                  # one missing file and the copy is never saved
        assert hub.get(path).status_code == 200, path


def test_no_browser_dialogs_and_no_small_capitals():
    """A phone shows confirm()/alert()/prompt() as a broken web page: questions go in the app's own sheet (a real
    dialog element, so the keyboard stays inside it), errors next to what failed or in a word at the bottom."""
    js, html = app_files()
    for native in ("confirm(", "alert(", "prompt("):
        assert native not in js, native
    assert "function sheet({" in js and "d.showModal();" in js and 'h("dialog", { class: "sheet"' in js
    assert "text-transform: uppercase" not in html
    # menus: arrow keys move, Escape closes and gives the focus back
    assert 'role: "menu"' in js and 'e.key === "ArrowDown"' in js and 'if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); btn.focus(); }' in js


def test_drop_downs_and_tick_boxes_are_the_apps_own():
    """No control is drawn by the browser: a drop-down is a button and a list of the app's own (the ARIA select-only
    combobox, with its keys), a sheet from the bottom on a phone; a tick box is the real checkbox, drawn plainly."""
    js, html = app_files()
    assert 'h("select"' not in js and 'h("option"' not in js and "select.field" not in html
    assert 'role: "combobox"' in js and '"aria-haspopup": "listbox"' in js and 'role: "listbox"' in js and 'role: "option", "aria-selected"' in js
    assert 'el.setAttribute("aria-activedescendant", r.id)' in js and 'Object.defineProperty(el, "value"' in js
    assert 'el.dispatchEvent(new Event("change", { bubbles: true }))' in js
    for key in ('"ArrowDown"', '"ArrowUp"', '"Home"', '"End"', '"Enter"', '"Escape"', '"Tab"'):
        assert f"k === {key}" in js, key
    assert 'matchMedia("(max-width: 600px)")' in js and ".lbpop.sheetlist {" in html and "openMenu = me;" in js
    assert 'input[type="checkbox"] { -webkit-appearance: none; appearance: none;' in html and 'input[type="checkbox"]:focus-visible' in html
    assert "::-webkit-inner-spin-button" in html and "scrollbar-width: thin" in html
    # Tab keeps the highlighted choice; an open list follows .value set by code; a list whose button scrolls away closes
    assert 'else if (k === "Tab") { choose(active); return close(false); }' in js and "set: (v) => { cur = opts.findIndex((o) => o.v === String(v)); paint(); mark(); } });" in js
    assert "if (gone(r, vp)) return close(false);" in js
    # a phone's sheet: placed on what is on screen when pinch-zoomed, the page under it still, a tap (not a swipe) closes it
    assert "window.visualViewport" in js and 'visualViewport.addEventListener("scroll", follow)' in js
    assert ".lbscrim {" in html and "touch-action: none" in html and "html.lbopen { overflow: hidden;" in html and "html.lbopen body { overflow: clip; }" in html
    assert "Math.hypot(e.clientX - tap.x, e.clientY - tap.y) < 10" in js
    # high contrast keeps the highlighted row; a word at the bottom never covers an option
    assert "@media (forced-colors: active)" in html and ".lbo.on { forced-color-adjust: none; background: Highlight;" in html
    assert ".lbpop { position: fixed; z-index: 42;" in html and "var(--lift, max(var(--askh, 0px), env(safe-area-inset-bottom)))" in html and ".toast { position: fixed; z-index: 40;" in html


def test_it_works_on_a_phone_and_for_people_who_ask_for_less_motion():
    js, html = app_files()
    assert "@media (max-width: 760px)" in html and ".side.shut .panel { display: none; }" in html      # the side folds away
    assert "@media (prefers-reduced-motion: reduce)" in html and ":focus-visible { outline: 2px solid var(--blue)" in html
    assert 'matchMedia("(max-width: 760px)").matches ? null : "toc"' in js                             # a phone starts with it folded


def test_text_keeps_its_contrast_in_both_themes():
    """4.5 to 1 for every text colour, on the page and on a code cell, light and dark."""
    import re
    _, html = app_files()
    def lum(hexc):
        v = [int(hexc[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        v = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in v]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
    def ratio(a, b):
        hi, lo = sorted((lum(a), lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)
    light = html[html.index(":root {"):html.index("@media (prefers-color-scheme: dark)")]
    dark = html[html.index("@media (prefers-color-scheme: dark)"):html.index("* { box-sizing")]
    for name, block in (("light", light), ("dark", dark)):
        v = dict(re.findall(r"--([a-z0-9-]+): (#[0-9A-Fa-f]{6})", block))
        for ink in ("ink", "ink2", "blue", "green", "red", "amber", "k", "s", "n", "c"):
            for ground in ("bg", "code"):
                assert ratio(v[ink], v[ground]) >= 4.5, (name, ink, ground, round(ratio(v[ink], v[ground]), 2))
        assert ratio(v["on-btn"], v["btn"]) >= 4.5 and ratio(v["blue"], v["wash"]) >= 4.5, name
        for ink in ("ink", "ink2"):                                 # the Needs you bar and the waiting Ask box are on the wash
            assert ratio(v[ink], v["wash"]) >= 4.5, (name, ink, "wash")
    for tint in re.findall(r'(?:anthropic|openai|google|xai|person|agent): "(#[0-9A-F]{6})"', open(os.path.join(WEB, "app.js")).read()):
        assert ratio("#FFFFFF", tint) >= 4.5, tint                       # the letter on each author's mark


def test_no_ai_style_icons():
    """Plain icons only: no sparkles, bolts or robots standing in for "AI"."""
    for f in ("app.js", "app.html", "landing.html"):
        text = open(os.path.join(WEB, f)).read().lower()
        for sign in ("bolt", "sparkle", "✨", "⚡", "\U0001f916", "magic wand"):
            assert sign not in text, (f, sign)


def test_cells_change_without_rewriting_evidence():
    """Each cell's toolbar offers only what the hub allows: text cells, unrun code, an edit of run code as a new version,
    an idea before its test is locked, a task nobody started; anything else can only be hidden."""
    js, html = app_files()
    for call in ("api(\"POST\", `/labs/${enc(d.lab)}/notes`, { text: ta.value })", "api(\"PUT\", `/labs/${enc(LAB)}/notes/${enc(c.id)}`",
                 "`/labs/${enc(lab)}/notes/${enc(c.id)}`", "api(\"POST\", `/labs/${enc(LAB)}/hidden`, { cell: c.id })",
                 "api(\"DELETE\", `/labs/${enc(LAB)}/hidden/${enc(c.id)}`)", "api(\"POST\", `/hypotheses/${enc(x.id)}/withdraw`)",
                 "api(\"PUT\", `/hypotheses/${enc(x.id)}`, { text: t.value.trim() })", "api(\"PUT\", `/tasks/${c.task}`, { what: t.value.trim() })",
                 "api(\"POST\", `/tasks/${c.task}/drop`)", "...(d.data.replaces ? { replaces: d.data.replaces } : {})",
                 "api(\"POST\", `/labs/${enc(lab)}/duplicate`", "api(\"POST\", `/labs/${enc(lab)}/archive`, { on })", "api(\"DELETE\", `/labs/${enc(lab)}`)",
                 'api("GET", "/labs?archived=1")', "api(\"POST\", `/experiments/${enc(c.id)}/again`)"):
        assert call in js, call
    assert 'add("+ Text", "text"' in js and 'role: "toolbar", "aria-label": "Cell actions"' in js and '"aria-label": a.label, title: a.label' in js
    # a delete asks inline first; deleting your own text cell or draft can be undone for a few seconds
    assert "function confirmLine(c, acts)" in js and 'toast("Text cell deleted", { label: "Undo"' in js
    # unrun cells are kept on this device as you type, so a reload loses nothing
    assert "localStorage.setItem(draftKey(LAB), JSON.stringify(list))" in js and "function restoreDrafts()" in js
    # hidden cells: left out unless asked for, and the notebook says how many
    assert "`${n} hidden cell${n === 1 ? \"\" : \"s\"}`" in js and 'ui.showHidden ? "?hidden=1" : ""' in js


def test_notebook_basics():
    js, html = app_files()
    # a code editor: line numbers, Tab indents, Escape leaves the cell; Shift+Enter runs and moves on; command-mode keys
    assert 'h("pre", { class: "lnums", "aria-hidden": "true" })' in js and 'e.key === "Tab"' in js and "submit(e.shiftKey && !e.ctrlKey && !e.metaKey)" in js
    assert "const SHORTCUTS = [" in js and 'k === "a" || k === "b"' in js and 'e.key === "?"' in js
    # File: copy, archive, delete; .ipynb and Markdown out, .ipynb in, proof files; Help: how it works and the shortcuts
    for fn in ("function downloadIpynb()", "function downloadMarkdown()", "function importSheet(into)", "function downloadProofs()", "function runAll()",
               "function howSheet()", "function shortcutsSheet()", "function savePlot(c, kind)", "function copyNotebook()"):
        assert fn in js, fn
    assert 'nbformat: 4' in js and 'output_type: "stream"' in js


def test_cell_work_stays_with_its_notebook_and_its_whole_code():
    """The second review of PR #75, on the page: a draft, an import and Run all act on the notebook they started in; the
    long code a cell shows cut short is fetched whole to edit or export; the export is nbformat 4.5, with cell ids; the
    cell toolbar sits left of the author's name; each version of a code cell hides on its own."""
    js, html = app_files()
    assert "uid: ++draftUid, lab: LAB }" in js and 'if (d.lab !== LAB) throw new Error("This cell belongs to another notebook.")' in js
    assert "`/labs/${enc(d.lab)}/notes`" in js and "`/labs/${enc(LAB)}/notes`, { text: ta.value }" not in js
    assert "const lab = LAB, mine = ui.drafts.filter(" in js and 'await api("POST", `/labs/${enc(lab)}/notes`' in js
    assert "notebook?full=1&hidden=1" in js and "notebook?full=1` + (ui.showHidden" in js and "c.code_clipped" in js
    assert 'id: `bm-${i + 1}`, cell_type: "markdown"' in js and 'id: `bm-${i + 1}`, cell_type: "code"' in js and "nbformat_minor: 5" in js
    assert 'tools.classList.add("byside")' in js and ".ctools.byside, .draft .cbody > .ctools { right: 136px; }" in html
    assert "function versionLine(c, base)" in js and "function inView(base)" in js and ".vbtn[aria-pressed=\"true\"]" in html


def test_the_theme_follows_the_system_or_the_choice():
    js, html = app_files()
    # before the first paint, from a file (the page allows no inline script); tokens for both, and a fixed choice wins
    assert html.index('<script src="/static/theme.js"></script>') < html.index("<style>")
    assert '@media (prefers-color-scheme: dark) {\n  :root:not([data-theme="light"])' in html and ':root[data-theme="dark"] {' in html
    assert '<meta name="theme-color" content="#0f1114" media="(prefers-color-scheme: dark)">' in html
    theme_js = open(os.path.join(WEB, "theme.js")).read()
    assert 'localStorage.getItem("bm_theme")' in theme_js and "try" in theme_js
    assert 'pick("system", "System"), pick("light", "Light"), pick("dark", "Dark")' in js


def test_the_app_uses_the_landing_mark():
    """The logo is the landing page's mark exactly: the solid left half and the dotted right arc."""
    js, _ = app_files()
    landing = open(os.path.join(WEB, "landing.html")).read()
    half, arc = "M30 10a22 22 0 0 0 0 44z", "M34 10.4a22 22 0 0 1 0 43.2"
    assert half in landing and arc in landing and 'stroke-dasharray="0 10.6"' in landing
    assert f'd: "{half}"' in js and f'd: "{arc}"' in js and '"0 10.6"' in js and "ICON.moon" not in js
    assert js.count("ICON.mark(30)") == 2                                         # the top-left logo and the sign-in wordmark
    for f in ("icon.svg", "mark.svg"):                                            # the tab icon too, following dark mode
        svg = open(os.path.join(WEB, f)).read()
        assert half in svg and arc in svg and "prefers-color-scheme:dark" in svg and "opacity=\".38\"" not in svg


def test_agents_are_told_apart_by_name_kind_and_colour():
    """Every place an agent shows says its name (else its handle) and what kind it is, from the hub's own words; its
    avatar has its colour, else its company's logo. Its person renames, describes, colours or removes it, inline."""
    js, html = app_files()
    assert 'const name = (a && a.name) || (p && p.name) || handle;' in js and '(a && a.kind_label) || (p && p.kind_label)' in js
    assert 'h("span", { text: handle == null ? "Hub, no model" : nmYou(handle) })' in js             # a cell's author
    assert 'h("i", { style: `--logo:url("/logos/${w.logo}.svg")` })' in js and "mask: var(--logo)" in html
    assert "...optLines(p.handle, ROLE[p.role] || p.role)" in js                                     # Ask and other pickers: name, then a quieter line
    assert 'api("PUT", `/agents/${enc(a.handle)}/profile`, { name: name.value.trim(), about: about.value.trim(), color })' in js
    assert 'field("Name", name), field("What it\'s for", about)' in js
    assert 'type: "submit", "data-k": "agent-save" }, "Save")' in js
    assert 'text: `@${a.handle}`' in js
    assert 'items.push({ label: "Edit", run: () => openAgentSettings(p.handle) })' in js
    assert 'let open = edit && mayEdit(AGENTS[edit]) ? { handle: edit, what: "edit" } : null;' in js
    assert 'api("DELETE", `/agents/${enc(a.handle)}?then=${then.value}`)' in js and "Remove ${nm(a.handle)}? Its key stops working at once." in js
    assert "function agentsMenu() {" in js and "dot: agentStatus(a)" not in js       # the menu names no agent: the faces and the Agents sheet do
    assert 'nowLine(a), versionWord(a) ? h("span", { class: "dim", "data-k": "agent-version-" + a.handle' in js      # a helper's version: in All agents
    # names that say what an agent is: claude-code-mac, codex-mac, claude-runs-here
    assert 'freeName(`${kind.value === "codex" ? "codex" : "claude-code"}-${computerWord()}`)' in js and "-runs-here`" in js


def test_a_new_notebook_asks_its_question_plainly_and_names_pick_roles():
    js, html = app_files()
    assert 'placeholder: "e.g. Can frontier models tell which of two sounds came first?"' in js and '"Start notebook"' in js
    assert 'opt("What would change your mind", wc), opt("How the agents work", how)),\n    h("div", { class: "nwgrid" }, h("div", null, opt("Papers to start from", paper), onlyRow, paperErr)' in js and ".newq .qfield {" in html
    assert 'const ROLE_WORDS = [["lead", "lead"], ["skeptic", "skeptic"], ["checker", "fact-checker"], ["fact", "fact-checker"], ["researcher", "researcher"]];' in js
    assert "function starterRoles(" not in js and "const team = picker = mine.length ? teamPicker(mine) : null;" in js     # nobody is in until added


def test_what_holds_a_notebook_up_has_its_one_button():
    """A limit reached is raised in one click by the head; a run waiting for an OK is approved where it's said; a stuck
    task is tried again, given to another agent (a tap on its face) or dropped on its own cell; a helper whose computer isn't
    listening says how to start it. A refusal for a limit, wherever it shows, carries the same Raise button. What holds the
    notebook up shows on its cell and in Next step, never in a bar across the top."""
    js, html = app_files()
    assert 'raiseLab(id, "budget", was, v)' in js and 'raiseLab(id, "cloud_limit", was, v)' in js and "if (!act) act = limitAct(text);" in js
    assert 'api("POST", `/tasks/${task}/drop`)' in js
    # giving it to another agent is one tap on that agent's face; stuck-check handoffs carry the recovery instruction
    assert "function giveFaces(c)" in js and 'api("POST", `/tasks/${task}/reassign`, { to: p.handle })' in js and 'const givers = (c, instruction = "") =>' in js
    assert '{ text: instruction, to: p.handle }' in js and "faces: givers(c, card.prompt)" in js
    assert "function chooseChecker(c, instruction, tool)" in js and "chooseChecker(c, card.prompt, card.tool)" in js and "!(tool && who(p.handle).type === \"helper\")" in js
    assert '{ text: card.prompt, to: c.by }' in js
    assert 'g.instructed ? `Give to ${nm(g.handle)} with instructions`' in js and "faceButtons({ id: x.at }, x.faces, \"-bar\")" in js   # faces only, on the cell and in its row
    assert '"Retry"' not in js and '"Give to another agent"' not in js and "/back`" not in js           # one Reply replaced them
    assert "function startHelperSheet(handle, app, old)" in js and "helper install --app" in js
    # the notice bar is gone: every kind of problem the hub names has its place in Next step
    assert "function notices()" not in js and 'class: "notice"' not in js and ".notice {" not in html
    for kind in ("budget", "cloud_limit", "approval", "key", "asleep", "stuck", "quiet", "machine"):
        assert f"{kind}:" in js[js.index("function nextSteps()"):js.index("function barPick()")] or f'"{kind}"' in js, kind
    assert 'if (p.kind === "idle") add(p.text' in js and 'if (!ags.some(selfRunning)) add(' in js          # idle; nobody works alone


def test_now_says_what_each_agent_is_doing_and_the_next_step_is_one_button():
    js, html = app_files()
    assert 'const STATE_WORDS = { work: "working", wait: "waiting for you", stuck: "stuck", idle: "idle", pause: "paused" };' in js
    # Now is the Agents sheet (the faces open it): one row per agent, what it's on and for how long. No panel, no strip.
    assert "function nowPanel()" not in js and "function nowStrip()" not in js and ".nowstrip" not in html and ".nowrow" not in html
    assert '"data-k": "now-" + p.handle, title: "Go to it", onclick: () => { closeSheets(); jump(n.at); }' in js
    # a big notebook draws its newest cells, with a line above them for the earlier work (relay/tests/test_big_notebook.py)
    assert ('const kids = [archived, waiting, papersOnly, stand(drawn("title", titleCell)), drawn("where", wherePanel), drawn("next", () => needsBar(pick)), hiddenNote(),\n'
            '    traced ? traceBar(traced) : null, from > 0 ? earlierLine(from) : null, ...cells, reportCell()];') in js and '"Nothing needs you"' in js
    for step in ('"Add an idea"', '"Lock its test"', '"Test it"', '"Get a second opinion"', '"Search prior work"', '"Run overnight"', '"Write it up"'):
        assert step in js, step
    # ideas and tasks by their own words: no "H1" or task numbers in headers and the contents
    assert "const iname = (x) => gist(x.text);" in js and 'put(c, anchor(c.id, "l1", iname(x), standing(x)));' in js
    assert 'fill(ideaLine, kw("test:"), ` ${iname(x)} `' in js and "`${nm(c.task_by)}'s task “${gist(c.task_what, 4)}”`" in js   # a run's task: whose, and its words
    assert "[task ${c.of}]" not in js and "`test ${x.label}`" not in js


def test_where_each_run_came_from():
    """Lineage on the page: a from line on every run (each part a link to its cell), Try a variant beside Edit, a Runs
    tab with an indented text tree (no graph canvas), two runs compared in the viewer (a line diff, one table, one plot),
    the runs a verdict counted, and an idea that refines another."""
    js, html = app_files()
    assert "function fromLine(c)" in js and "const head = [fromLine(c)," in js
    assert "...runResult(c, { out: o.rest, err: c.stderr, code: c.code, ok: !failed, word: \"Ended\", failed })," in js     # a run shows its result; code a press away
    assert 'kw("from:")' in js and 'kw("check:")' in js and '"variant of "' in js and '"builds on "' in js and "`v${c.version} of `" in js
    assert "function jumpRun(ref)" in js and "ui.ver[chainKey(b)] = v.id" in js
    # versions stay Edit; a variant is a branch with its own draft and cell
    assert 'add("variant", "Try a variant", null' in js and "from_run: c.ref" in js and "...(d.data.from_run ? { from_run: d.data.from_run } : {})" in js
    assert '"Run the variant"' in js
    # Runs opens from View, in the side panel; text rows, ticks to pick two, never a canvas
    assert 'side("runs", "Runs")' in js and 'tab("runs"' not in js and "function runsPanel()" in js
    assert 'ui.side === "runs" ? runsPanel()' in js and ".rtree {" in html and ".side.wide {" in html
    assert 'h("canvas"' not in js.replace('h("canvas", { width: String(w * 2)', "")             # (the PNG export draws on one; the tree never)
    assert "ui.cmp = b.checked ? [...was, ref].slice(-2) : was;" in js and '"Tick two runs to compare them"' in js
    # compare: the viewer, a diff with both line numbers, one table per arm and seed, one plot; a full-screen sheet on a phone
    assert "function compareBody(d, v)" in js and "function comparePlot(d, A, B)" in js and 'parts[2] === "compare"' in js
    assert "`/labs/${enc(LAB)}/compare?a=${enc(v.a)}&b=${enc(v.b)}`" in js and 'label: "Compare with…"' in js
    assert ".viewer.cmpv { position: fixed; inset: 0;" in html and ".dl.add {" in html and ".dl.del {" in html
    # a verdict says which runs it counted; an idea says what it refines
    assert "      countedLine(x),\n" in js[js.index("function verdictCell("):] and '"counted: "' in js and "function seedWords(seeds)" in js
    assert 'kw("refines:")' in js and 'save({ from: parent.value || null })' in js


def test_an_idea_is_one_plain_box_and_its_test_one_sentence_to_approve():
    """+ Idea asks one thing, "What do you think is true?"; the test comes back drafted as one sentence whose parts are
    dropdowns in plain words, with Lock this test and Ask <lead> to change it; the rest folds under More."""
    js, html = app_files()
    box = js[js.index("  idea(d) {"):js.index("  paper(d) {")]
    assert '"What do you think is true?"' in box and "/idea-drafts`" in box and '"Draft its test"' in box
    for gone in ('"new"', '"current"', '"metric"', "seeds", "expect"):                   # no test fields in the box itself
        assert gone not in box, gone
    assert 'draft: draftIdeaCell' in js
    cell = js[js.index("function draftIdeaCell(c)"):js.index("// ---- a notebook file's bytes in the page")]
    assert '"Lock this test"' in cell and '`Ask ${nm(asks)} to change it`' in cell and 'h("summary", { "data-k": "details-" + id }, "More")' in cell
    assert "Don't wait: draft it here" in cell and 'redo ? " is redoing the test from your note" : " is drafting its test")' in cell
    assert 'h("span", { class: "keepon", text: ` · ${KEEP_GOING}` })' in cell
    # a redraft says what it changed, or that it kept the test, and the person's own words stay under it
    assert "function revisionLine(c)" in js and "revisionLine(c)" in cell and '`${by} kept it as it was`' in js and "changed ${n === 1" in js
    assert 'class: "asked", "data-k": "asked-" + id' in cell and ".tsent .inpick.chg" in html
    assert '"It passes if ", arm, " gets a ", dir, " ", metric, " than ", ...against, ", over ", runs, " each"' in cell
    assert "Once locked, the hub judges it as written, and changes after any result show as a re-lock." in cell
    for gone in ("It counts as true", "Check this test", "Lock it as it is", "METRIC lines, no model"):
        assert gone not in cell, gone
    from relay import ideas
    src = open(ideas.__file__).read()
    assert 'f"It counts as true if {f[\'arm\']} gets a {\'higher\' if f[\'higher\'] else \'lower\'} {f[\'metric\']} than "' in src
    assert ".tsent {" in html and ".ddetails > summary {" in html


def test_what_agents_write_is_tidied_for_the_person():
    """References an agent left (m_…, task 31, ex_…, hy_…, pw_…, code_run:N) become the plain names they stand for, linked,
    or go; long agent text folds after about five lines with "more"; a plan reads as a short checklist. The shared page
    does the same (readonly.py)."""
    js, html = app_files()
    assert "const REF = /\\b(?:m_[0-9a-f]{8,}|ex_[0-9a-f]{6,}|hy_[0-9a-f]{6,}|pw_[0-9a-f]{6,}|ev_[0-9a-f]{6,}|pa_[0-9a-f]{6,}|lab_[0-9a-f]{6,}|code_run:\\d+|[Tt]ask\\s+#?\\d+)\\b/g;" in js
    assert "if (hit.index > last) out.push(...tidy(text.slice(last, hit.index)));" in js           # every piece of an agent's text
    assert 'h("p", { class: "ttext" }, ...tidy(x.text))' in js                                  # what was said on a task too
    assert 'return owner && !said ? h("span", null, agentRef(owner), "’s ", to(c.id, words, c.what)) : to(c.id, words, c.what);' in js
    assert "const FOLD_LINES = 5, LINE_CHARS = 110;" in js and 'moreBtn("fold-" + key, open ? "less" : "more")' in js
    assert "t.length > 2400" not in js                                                           # the old 2,400-character cut is gone
    # a plan: four labelled parts (asked of the agents), else read by sentence; shown as a checklist
    assert "function planOf(text)" in js and "function planGuess(text)" in js and "function planBlock(p, key)" in js
    for label in ('"What we test"', '"Pass rule"', 'row("Steps"', 'row("Open questions"'):
        assert label in js, label
    assert "const plan = planOf(text) || planGuess(text);" in js and "c.summary ||" in js
    assert ".plan { display: grid;" in html and ".plist.ticks { list-style: decimal;" in html and ".plist.ticks li::before" not in html and ".fold:has(> details[open]) > .cut { display: none; }" in html
    from relay import readonly
    src = open(readonly.__file__).read()
    assert "def plan_of(text)" in src and "def plan_guess(text)" in src and "def fold_prose(text)" in src and "def tidy(self, text: str)" in src


def test_the_app_marks_names_the_same_way():
    """An agent named in running text: its own colour per theme, its small mark, a link to its latest cell; a person bold.
    In every agent's text, what was said on a task, Next step and Now (test_clear_names.py checks the colours)."""
    js, html = app_files()
    assert "function agentRef(handle, text, still)" in js and "function names(text, still)" in js and "function nameRx()" in js
    assert 'style: `--al:${inkFor(c, "light")};--ad:${inkFor(c, "dark")}`' in js and 'avatar(handle, "xs"), text || w.name' in js
    assert 'if (w.person) return h("b", { class: "pn"' in js
    assert "return tidyPunct(dropClauses(out + text.slice(last))).split(/\\u0001(\\d+)\\u0002/).flatMap((p, i) => i % 2 ? [nodes[Number(p)]] : names(p));" in js
    assert 'h("span", null, ...names(said, true))' in js and "...names(n.doing, true))" in js   # Needs you and Now
    assert ".an { color: var(--al);" in html and ':root[data-theme="dark"] .an { color: var(--ad); }' in html
    assert ':root:not([data-theme="light"]) .an { color: var(--ad); }' in html and ".av.xs {" in html
    assert "chip" not in html.split(".an {")[1].split("}")[0] and "background" not in html.split(".an {")[1].split("}")[0]   # plain coloured text


def test_a_new_notebook_measures_early_and_can_be_a_reading_only_review():
    """The default method is Experiment first; Standard review stays a choice for a question only sources can settle."""
    js, _ = app_files()
    assert 'opt("What would change your mind", wc), opt("How the agents work", how)),\n    h("div", { class: "nwgrid" }, h("div", null, opt("Papers to start from", paper), onlyRow, paperErr)' in js     # papers beside your work, to start from
    assert '["", "Experiment first", "a short plan, a quick prior-work check, a pilot run, then the full test"]' in js
    assert '["ready_standard", "Standard review", "reading only: for a question only sources can settle"]' in js
    assert "...(how.value ? { method: how.value } : {})" in js


def test_the_contents_and_the_notebook_show_research_not_plumbing():
    """The contents: the question, then each step as a heading that folds (the current one open), with only the research
    under it. The lead's chores (marked by the hub, never guessed from their words) leave the contents and fold into one
    quiet line per step in the notebook, which opens; going to one opens its fold. The shared page folds the same way."""
    js, html = app_files()
    from relay import notebook, readonly, tasks
    assert tasks.CHORES.keys() == {"kickoff", "wrapup"} and '"chore": purpose in CHORES' in open(notebook.__file__).read()
    toc = js[js.index("function tocPanel()"):js.index("// ---- Runs: an indented tree")]
    assert "if (c.chore || c.kind === \"check\"" in toc and "Coordinate" not in toc and "Wrap up" not in toc      # by the field, not by words
    assert 'h("details", { class: "tstep"' in toc and "const stepOpen = (i) => ui.toc && i in ui.toc ? ui.toc[i] : i === NB.lab.step;" in js
    assert "shortNum" not in toc and 'class: "num"' not in toc and 'r.state === "ok" ? tmark("ok", "ran") : r.state === "fail" ? tmark("fail") : tmark("wait")' in toc and '`${nm(c.by)} asks you: ${short(ask.text, 40)}`' in toc
    assert "function choresBy()" in js and "function choreLine(step, cs)" in js and 'coordinated this step`} · ${plural(cs.length, "task")}`' in js and 'ran this step for ${nm(si.for)}' in js
    assert 'is on “${doing}” · ${doneN} of ${plural(cs.length, "task")} done' in js and '"is coordinating"' not in js     # words, not a spinner
    assert '!openAsks(c).some((q) => q.to === ME.handle)' in js                      # a chore asking you something stays in view
    assert 'if (ch) { ui.open.add("chores-" + (ch.step || 0)); draw(); }' in js
    assert "details.tstep > summary" in html and ".choreline {" in html
    src = open(readonly.__file__).read()
    assert "def chores(self, cs: list)" in src and "<details class=chorefold>" in src and "<details class='tstep" in src


def test_autopilot_is_one_switch_by_the_runtime():
    """One notebook-level switch, the head's, in Runtime › Autopilot…: a sheet with Off, On and the rules for "without asking"
    (quick checks, the model price, web search). The switch explains both states. Each approval offers a worded Approve first, and the
    autopilot one beside it, said plainly as a change for later runs."""
    js, html = app_files()
    # row one is the document, the agents working in it (faces; their state is a ring) and you; row two makes cells on the
    # left and has the commands, the machine, and money only when it runs low
    assert "faces(), meButton());" in js and "runtimeButton(), budgetChip());" in js
    assert "function autopilotSheet()" in js and '{ label: "Autopilot…", about: lab ? (lab.autopilot ? "on" : "off") : "", off: !NB, run: autopilotSheet }' in js
    assert 'pick(true, "On", "Agents start work, choose models and start runs on their own, inside these limits' in js
    assert 'api("PUT", `/labs/${enc(lab)}`, { autopilot: on })' in js and "disabled: !head" in js
    # its limits, right under the switch, as plain numbers with the defaults filled in (relay/autopilot.py LIMITS)
    assert "const AP_LIMITS = { gpu_day: 60, run_max: 120, internet: false };" in js
    from relay.autopilot import LIMITS
    assert {k: v[1] for k, v in LIMITS.items()} == {"gpu_day": 60, "run_max": 120, "internet": 0}
    assert '"GPU minutes a day"' in js and '"Longest run"' in js and 'h("b", { text: "Internet" })' in js
    assert "Agents may run code without asking" not in js and '{ cloud_rule: v }' in js        # moved, not doubled
    assert js.count("AUTO_WORDS") == 5 and 'const AUTO_WORDS = "Approve, and let later runs and models start without asking"' in js
    assert '"data-k": "approve-" + c.id' in js and '"Approve and run")' in js          # the run's own cell: a worded primary Approve
    assert "const autoOffer = () => isHead() && NB && !NB.lab.autopilot;" in js
    # the rules that were elsewhere are here now, once: the model price (was in Keys), web search (was with the machine)
    assert 'api("PUT", "/me/keys/ok-under", { under: v })' in js and js.count('"data-k": "ok-under"') == 1 and 'class: "kok"' not in js
    assert 'tick("web-search", "Web search"' in js and '"Agents may search the web");' not in js
    assert ".btn.autopilot" not in html and ".menu.pop {" not in html and "function popover(" not in js and "function autopilotButton()" not in js


def test_nothing_pops_up_unasked():
    """One place for "needs you". A success is a ✓ that fades on the thing itself, not a toast; the notification prompt
    waits for something new, never on the first load, at most once a week; nothing grabs the focus by itself."""
    import re
    js, html = app_files()
    assert "function done(where, text, whole)" in js and ".donemark {" in html and "animation: donefade" in html
    assert 'if (ok && !stays) done(b, typeof said === "string" ? said : said && said.text || "Done"' in js and 'if (typeof said === "string") toast(said)' not in js
    # pressed stays pressed until the hub has it: the notebook redraws meanwhile, and the press is drawn again each time
    assert "ui.sending.set(k, true)" in js and "\n  pressing();\n  requestAnimationFrame(" in js and ".nrow.sending" in html
    for gone in ('toast("Saved', 'toast("Passkey added")', 'toast("Link turned off")', 'toast(`Copied', 'toast("Notifications on',
                 'toast("Deleted")', 'toast(`Made ', 'toast(`Asked ', '"This run waits for your OK."'):
        assert gone not in js, gone
    # toasts left: errors, Undo, and why nothing happened (96 before, every success among them)
    assert js.count("toast(") <= 62, js.count("toast(")      # +1: your private notes not loaded yet (editing then would hide what is saved); +1: an idea field that failed to save (it saves quietly now); +1: a copy the browser refused; +1: a pin the hub refused (it was shown at once, and is put back)
    assert "const PUSH_EVERY = 7 * 86400000" in js.replace("askedKey = \"relay-push-asked\", ", "const ")
    assert "if (ui.pushAsk !== true || !NEEDS.count) return null;" in js and "needsSeen !== null && NEEDS.count > needsSeen" in js
    assert "if (document.activeElement === document.body) ta.focus();" not in js
    assert '.toprow > .btn[data-k="share"], .toprow > .btn[data-k="agents"]:not(.call) { display: none; }' not in html     # a phone keeps them (the row scrolls)


def test_the_notifications_prompt_never_follows_your_own_tap():
    """Kobby pressed Stop everything and "Get notified when your agents need you" appeared. The prompt waits for
    something new that needs you; a count that went up within a minute of your own tap (Stop, Resume, Go) is yours."""
    js, html = app_files()
    a = js.index("async function loadNeeds(force)")
    b = js.index("\n}\n", a) + 3
    assert "ui.ownAt = Date.now();" in js.split("const press = (fn) =>")[1].split("};")[0]                # every press
    stop = js.split("async function stopAll()")[1].split("\n}\n")[0]
    assert "ui.ownAt = Date.now();" in stop                                                                  # Stop and Resume
    got = _node(r"""
let ME = { handle: "kobby" }, NB = null, NEEDS = { count: 0, items: [] }, needsSeen = null, needsAt = 0, counts = [0, 1, 1, 2, 0];
const LAB = "lab_here", needCount = (lab) => NEEDS.by_lab?.[lab] || 0;
const OWN_QUIET = 60000, ui = {}, isPerson = () => true, pushDue = () => true, paintNeeds = () => {}, draw = () => {};
const api = async () => { const n = counts.shift(); return { count: n, items: [] }; };
""" + js[a:b] + r"""
(async () => {
  const seen = [];
  await loadNeeds(true); seen.push(ui.pushAsk);                       // the first load: never
  ui.ownAt = Date.now(); await loadNeeds(true); seen.push(ui.pushAsk);  // Stop pressed just now: the count went up, but it's yours
  await loadNeeds(true); seen.push(ui.pushAsk);                       // nothing new
  ui.ownAt = Date.now() - 120000; await loadNeeds(true); seen.push(ui.pushAsk);   // later, something new needs you: once
  await loadNeeds(true); seen.push(ui.pushAsk);                       // (Stop) nothing needs you: the offer is over, not saved for Resume
  console.log(JSON.stringify(seen.map((x) => x === undefined ? null : x)));
})();
""")
    assert got == [None, None, None, True, False]
    assert "if (NB && (was !== NEEDS.count || wasHere !== needCount(LAB))) draw({ live: true });" in js


def test_rigor_shows_data_checks_files_and_a_closing_ask_as_buttons():
    """A data check is a cell with its spectrogram, a player and where the file came from; the Files panel groups files by
    where they came from with a friendly name, size and play; a run's results come first, its machine header one quiet
    line, a pilot says it doesn't count; a closing ask in words is Approve / Not yet; replies say where they went; Next step
    locks a drafted idea with its run, asks for the data check and names an old helper; Agents says each helper's version."""
    js, html = app_files()
    assert "datacheck: datacheckCell" in js and 'spectro(c.image, `Spectrogram of ${c.name}' in js and "player(c.file, `Play ${c.name}`)" in js
    files = js.split("function filesPanel()")[1].split("\n}\n")[0]
    assert 'dir("reports", reports.map(fileItem));' in files
    assert 'for (const g of ["fetched", "made by runs", "uploaded"])' in files
    assert 'dir(g, data.filter((f) => !reportIds.has(f.id) && group(f) === g).map(fileItem));' in files
    assert 'open ? "Close" : audio ? "Play" : "Preview"' in js and "f.friendly || f.name" in js
    assert 'text: "tests no idea yet · Lock one to count it"' in js and "resultsBox(o.res, c.id)" in js and "headLine(o.head, c.id)" in js
    assert '}, "Approve"),' in js and '"Not yet")' in js and "closingAsk(c)" in js
    assert '["rerouted", "go", "approved", "kept"].includes(r.did)' in js and 'done(send, whole ? r.said : `Sent to ${nm(w.c.by)}`, whole)' in js
    assert '"Lock the idea and run" : "Lock the idea for this run"' in js and '"Check the data"' in js and '"How to restart it"' in js
    assert '"up to date" : "update waiting"' in js and "On its plan's default model" not in js
    assert "one_group: \"n = 1 recording\"" in js and '"data checked"' in js
    assert ".spectro {" in html and "filter: invert(1) hue-rotate(180deg)" in html and ".files .fitem {" in html and "pre.out.res {" in html


def _route_js():
    """The Ask box's routing, as the app runs it: RECENT_ASK, STATUS_Q, statusQuestion and routeAsk, cut from app.js."""
    js, _ = app_files()
    a = js.index("const RECENT_ASK")
    b = js.index("\n}\n", js.index("function routeAsk")) + 3
    return js[a:b]


def _node(script):
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _cut_js(js, start, end="\n}\n"):
    a = js.index(start)
    return js[a:js.index(end, a) + len(end)]


def test_only_a_leading_at_name_says_who_the_ask_box_sends_to():
    """An @name counts as the recipient only when it opens the message; one mid-sentence, in a code block or on an
    indented line is part of what is said."""
    js, _ = app_files()
    got = _node(_cut_js(js, "function mentioned(text)") + r"""
function memberBy(w) { return ["claudebob", "codexdoubter"].includes(w) ? w : null; }
const r = (t) => mentioned(t);
console.log(JSON.stringify({
  lead: r("@codexdoubter please rerun it"),
  blank_lines: r("\n\n@claudebob go"),
  mid: r("tell @codexdoubter to rerun it"),
  fence: r("```\n@claudebob\n```\nfix this"),
  indented: r("    @claudebob = 1"),
  stranger: r("@nobody hi"),
  alone: r("@claudebob"),
  colon: r("@claudebob: 1) a 2) b"),
  comma: r("@codexdoubter, rerun it"),
  tight: r("@claudebob:go"),
  stranger_colon: r("@nobody: hi"),
}));
""")
    assert got["lead"] == {"to": "codexdoubter", "what": "please rerun it"}
    assert got["blank_lines"] == {"to": "claudebob", "what": "go"}
    assert got["mid"] == {"to": None, "what": "tell @codexdoubter to rerun it"}
    assert got["fence"]["to"] is None and got["indented"]["to"] is None and got["stranger"]["to"] is None
    assert got["alone"] == {"to": "claudebob", "what": ""}
    # a colon or comma after the name: still that member, and not part of what's said
    assert got["colon"] == {"to": "claudebob", "what": "1) a 2) b"} and got["comma"] == {"to": "codexdoubter", "what": "rerun it"}
    assert got["tight"] == {"to": "claudebob", "what": "go"} and got["stranger_colon"]["to"] is None


def test_a_reply_whose_question_closed_waits_for_its_own_press():
    """Answer opened, then the question closed while the person typed: the composer says so and Enter alone never sends
    the finished task back; Send as a note does."""
    js, _ = app_files()
    got = _node(_cut_js(js, "function pinnedAsk()") + _cut_js(js, "const closedHold", ";\n") + r"""
const ME = { handle: "kobby" }, ui = { reply: null }, askState = { pin: { cid: "t5", qid: 9 } };
const mayReply = () => true, openAsks = (c) => (c.thread || []).filter((x) => x.kind === "ask" && x.open);
let NB = { cells: [{ id: "t5", task: 5, by: "claudebob", status: "working", thread: [{ id: 9, kind: "ask", open: true, to: "kobby", at: 1 }] }] };
const open_ = pinnedAsk();
NB.cells[0].status = "done"; NB.cells[0].thread[0].open = false;
const shut = pinnedAsk();
console.log(JSON.stringify({ open: open_.closed, shut: shut.closed, key: shut.key,
  hold: closedHold(shut, null), pressed: closedHold(shut, shut.key), hold_open: closedHold(open_, null) }));
""")
    assert got == {"open": False, "shut": True, "key": "rt5", "hold": True, "pressed": False, "hold_open": False}
    assert 'onclick: () => { askState.closedOk = w.key; go(); } }, "Send as a note")' in js
    assert "if (closedHold(w, askState.closedOk))" in js


def test_replying_with_an_at_name_hands_the_task_over():
    """Replying on a task with @another agent first gives the task to that agent with the words, even though the reply
    pins the task: the pinned answer never swallows the mention."""
    js, _ = app_files()
    assert "hand = handTo(m.to), w = hand ? null : r.answer" in js
    assert "hand = handTo(m.to), w = hand ? null : r0.answer" in js
    assert "!w && handTo(" not in js


def test_the_timed_read_is_a_safety_net_while_the_live_channel_answers():
    """While /changes answers, the notebook is read on a timer once a minute, or every 20 s only while work runs and the
    channel has been silent over 20 s; a hidden tab reads nothing on a timer."""
    js, _ = app_files()
    got = _node(_cut_js(js, "function readWait(") + r"""
const w = (o) => readWait({ hidden: false, ok: true, busy: false, quiet: 0, sinceChange: 999999, ...o });
console.log(JSON.stringify([w({}), w({ busy: true, quiet: 5000 }), w({ busy: true, quiet: 25000 }), w({ hidden: true, busy: true, quiet: 99999 }),
  w({ ok: false, busy: true }), w({ ok: false, sinceChange: 1000 }), w({ ok: false }), w({ ok: false, hidden: true })]));
""")
    assert got == [60000, 60000, 20000, None, 2000, 4000, 20000, None]
    assert "lastNews = Date.now();" in js


def test_the_ask_box_answers_only_a_question_you_chose():
    """The box answers a waiting task only when Reply or Answer was pressed on it (Dec 18: a stuck task, recent and on
    screen, put the box in "Replying to claudebob" by itself and kept it there). A recent question on screen is offered
    ("Answer claudebob"), never taken; an old one isn't even offered; a status question always goes to the lead as a new
    ask; an @ to someone else is a new ask to them."""
    got = _node(_route_js() + r"""
const now = 1000000, H = 3600;
const old = { key: "q1", c: { id: "t7", by: "claude-code-pc" }, at: now - 3 * 86400 };
const fresh = { key: "q2", c: { id: "t11", by: "codex-pc" }, at: now - 300 };
const on = (ids) => (w) => ids.includes(w.c.id);
const r = (o) => { const x = routeAsk({ text: "", to: null, waiting: [], pinned: null, asNew: null, now, visible: on([]), ...o });
  return { answer: x.answer ? x.answer.c.id : null, status: !!x.status, why: x.why || null, skipped: x.skipped ? x.skipped.c.id : null, ...(x.thread ? { thread: x.thread } : {}) }; };
console.log(JSON.stringify({
  old_on_screen: r({ text: "use sox", waiting: [old], visible: on(["t7"]) }),
  fresh_on_screen: r({ text: "rename them", waiting: [old, fresh], visible: on(["t7", "t11"]) }),
  fresh_off_screen: r({ text: "rename them", waiting: [fresh], visible: on([]) }),
  whats_next_fresh_on_screen: r({ text: "what's next?", waiting: [fresh], visible: on(["t11"]) }),
  whats_next_old: r({ text: "what's next?", waiting: [old], visible: on(["t7"]) }),
  pinned_old: r({ text: "sox, please", waiting: [old, fresh], pinned: old, visible: on([]) }),
  pinned_status: r({ text: "what's next?", pinned: old }),
  pinned_dismissed: r({ text: "sox", pinned: old, asNew: "q1" }),
  dismissed_fresh: r({ text: "rename them", waiting: [fresh], asNew: "q2", visible: on(["t11"]) }),
  mention_other: r({ text: "check the pilot", to: "claude-code-pc", waiting: [fresh], visible: on(["t11"]) }),
  edge: r({ text: "ok", waiting: [{ ...fresh, at: now - 2 * H - 1 }], visible: on(["t11"]) }),
  kept: r({ text: "also list them by uploader", waiting: [fresh], visible: on(["t11"]), thread: { to: "lead-a", at: now - 60 } }),
  kept_own_question: r({ text: "start", waiting: [{ ...fresh, c: { id: "t12", by: "lead-a" } }], visible: on(["t12"]), thread: { to: "lead-a", at: now - 60 } }),
  kept_ended: r({ text: "rename them", waiting: [fresh], visible: on(["t11"]), thread: { to: "lead-a", at: now - 31 * 60 } }),
  kept_status: r({ text: "what's next?", waiting: [fresh], visible: on(["t11"]), thread: { to: "codex-pc", at: now - 60 } }),
  status: ["what's next?", "Whats next", "status", "where are we?", "summarise", "so what now", "What should I do next?", "how’s it going?"].map(statusQuestion),
  not_status: ["use sox", "yes", "rerun the pilot", "what's the sample rate of clip 3 and can you convert it to wav and check it?"].map(statusQuestion),
}));
""")
    assert got["old_on_screen"] == {"answer": None, "status": False, "why": None, "skipped": None}     # 3 days old: a new ask
    assert got["fresh_on_screen"]["answer"] is None and got["fresh_on_screen"]["skipped"] == "t11"      # offered, never taken by itself
    assert got["fresh_off_screen"]["answer"] is None and got["fresh_off_screen"]["skipped"] == "t11"   # offered, never the default
    assert got["whats_next_fresh_on_screen"] == {"answer": None, "status": True, "why": None, "skipped": None}
    assert got["whats_next_old"]["status"] and got["whats_next_old"]["answer"] is None
    assert got["pinned_old"]["answer"] == "t7" and got["pinned_old"]["why"] == "pinned"                # explicit Reply wins
    assert got["pinned_status"]["answer"] == "t7"
    assert got["pinned_dismissed"]["answer"] is None and got["dismissed_fresh"]["answer"] is None      # × makes it a new ask
    assert got["mention_other"]["answer"] is None
    assert got["edge"]["answer"] is None
    # after asking the lead, another agent's question coming on screen doesn't take the follow-up: it's offered instead
    assert got["kept"] == {"answer": None, "status": False, "why": None, "skipped": "t11", "thread": "lead-a"}
    assert got["kept_own_question"]["answer"] is None and got["kept_own_question"]["skipped"] == "t12"  # the lead's own question: offered first
    assert got["kept_ended"]["answer"] is None and got["kept_ended"]["skipped"] == "t11" and got["kept_status"]["status"]
    assert all(got["status"]) and not any(got["not_status"])


def test_the_hub_and_the_app_agree_on_what_a_status_question_is():
    from relay.talk import status_question
    for t in ("what's next?", "Whats next", "status", "where are we?", "summarise", "so what now", "What should I do next?", "how’s it going?"):
        assert status_question(t), t
    for t in ("use sox", "yes", "rerun the pilot", "what's the sample rate of clip 3 and can you convert it to wav and check it?", ""):
        assert not status_question(t), t


def test_whats_next_goes_to_the_lead_with_the_next_step_and_open_items(hub):
    """A short status question to the lead carries where the notebook stands: the step, what holds it up, the questions
    waiting for the person (with how old they are), what's working, stuck, and the latest results; and it asks the lead
    to answer with show (a checklist, and choices when a decision is the person's). Other short words keep the old
    context; a task of its own gets none."""
    import time as _t
    owner = hub.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    tok = {h: hub.post("/agents", headers=H(owner), json={"handle": h}).json()["token"] for h in ("lead-a", "skep-b")}
    lab = hub.post("/labs", headers=H(owner), json={"name": "Tap", "question": "Can models hear tap water?",
                                                     "members": [{"handle": "lead-a", "role": "lead"}, {"handle": "skep-b", "role": "skeptic"}]}).json()["id"]

    def mcp(who, name, args):
        r = hub.post("/mcp", headers=H(tok[who]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).json()["result"]
        assert not r.get("isError"), r["content"][0]["text"]
        return r["content"][0]["text"]

    give = lambda who, what: hub.post(f"/labs/{lab}/tasks", headers=H(owner), json={"to": who, "what": what}).json()["task"]["id"]
    n = give("lead-a", "Find tap clips.")
    mcp("lead-a", "start_task", {"task": n}); mcp("lead-a", "finish_task", {"task": n, "result": "FSD50K has 280 tap clips."})
    q = give("skep-b", "Check the controls.")
    mcp("skep-b", "start_task", {"task": q})
    mcp("skep-b", "ask_person", {"task": q, "question": "Is the file name a fair control?", "options": ["Rename them", "Keep the names"]})
    s = give("skep-b", "Fetch ESC-50.")
    mcp("skep-b", "start_task", {"task": s}); mcp("skep-b", "finish_task", {"task": s, "stuck": True, "result": "Rate-limited twice.", "ask": "Try again in an hour?", "options": ["Try again later", "Give it to another"]})

    m = give("lead-a", "what's next?")
    brief = hub.get(f"/tasks/{m}", headers=H(owner)).json()["brief"]
    assert "asks where the notebook stands" in brief and "Step 1 of" in brief
    assert "Next step and open items:" in brief and "skep-b asked kobby on task" in brief and "Is the file name a fair control?" in brief
    assert "options: Rename them, Keep the names" in brief and "(just now)" in brief
    assert f"Working now: skep-b on task {q}" in brief and f"Stuck: skep-b on task {s}" in brief
    assert "Latest results:" in brief and "FSD50K has 280 tap clips." in brief
    assert "Call show on this task with a checklist" in brief and "choices with 2 to 4 options" in brief

    other = give("lead-a", "use sox")                               # short, but an answer to something: the old context
    b2 = hub.get(f"/tasks/{other}", headers=H(owner)).json()["brief"] or ""
    assert "asks where the notebook stands" not in b2 and "most likely answers" in b2
    own = give("lead-a", "Download the twelve FSD50K tap clips and convert each of them to sixteen kilohertz mono wav files.")
    assert not hub.get(f"/tasks/{own}", headers=H(owner)).json()["brief"]


def test_chat_works_on_a_phone_and_jump_to_now():
    """On a phone the Ask box is a bar fixed at the bottom, above the home indicator and lifted over the keyboard
    (visualViewport); 16px text so iOS doesn't zoom, a 44px Send and @ button for touch, the notebook makes room for it.
    The notebook follows the newest like a chat; new cells while reading above are never scrolled to: "New below" takes
    you there, and G. The target is always in sight, and a send goes to its cell and marks it."""
    js, html = app_files()
    assert ".askbar { position: fixed; left: 0; right: 0; bottom: var(--kb, 0px);" in html and "env(safe-area-inset-bottom)" in html
    assert ".askta { font-size: 16px;" in html and ".askrow .btn { min-height: 44px; min-width: 64px; }" in html and ".askopt { min-height: 44px; }" in html
    assert ".nb { padding-bottom: calc(var(--askh, 120px) + 32px); }" in html and ".jumpnow {" in html
    assert 'visualViewport.addEventListener("resize", keyboardLift)' in js and 'root.classList.toggle("kbopen", on)' in js
    assert 'else if (k === "g" || k === "G") { e.preventDefault(); jumpNow(); }' in js and '["G", "Go to the newest' in js
    assert '`${incoming.unseen} new below ↓`' in js and "function countNew()" in js and "function nowTarget()" not in js and '"Now"' not in js[js.index("function placeNow()"):js.index("function coversSomething(el)")]
    assert "scrollIntoView" not in js[js.index("function countNew()"):js.index("function placeNow()")]       # counted, never scrolled to
    assert 'h("b", { text: nm(w.c.by) }), " on ",' in js and 'num ? `cell [${num}]` : "its cell"' in js      # "Replying to claudebob on cell [44] · Cancel"
    assert "function openReply(c, ask, text) {\n  if (!askNode || askLab !== LAB) return;" in js and '"A new ask instead"' in js     # Reply sets the one box at the bottom
    assert '"Replying below"' in js and 'h("textarea"' not in js[js.index("function talkBlock(c)"):js.index("function talkBlock(c)") + 2000]   # no second box in the cell
    assert '"With the Next step"' in js and "showSent(cid)" in js
    assert 'if (e.pointerType === "mouse") pick(i); else { askState.touching = true;' in js


def test_the_reply_box_says_where_an_instruction_on_a_check_really_goes():
    """A check can't run things: an instruction replied on it goes to the author of the work it checks (relay/talk.py
    _reroute). The reply box says so while it's typed, with the hub's own words, not "Send back to" the checker."""
    from relay import talk
    js, _ = app_files()
    a, b = js.index("const GO_WORDS"), js.index("function rerouteTo")
    got = _node(js[a:b] + r"""
console.log(JSON.stringify({ words: [...GO_WORDS].sort(), yes: [...GO_YES].sort(),
  act: ["sure lets go", "run the full test", "please fetch ESC-50", "the controls look fine", "why 5 seeds?", "check the data first"].map(actionish) }));
""")
    assert got["words"] == sorted(talk.GO_WORDS) and got["yes"] == sorted(talk.GO_YES)
    assert got["act"] == [talk.actionish(t) for t in ("sure lets go", "run the full test", "please fetch ESC-50", "the controls look fine",
                                                       "why 5 seeds?", "check the data first")] == [True, True, True, False, False, True]
    assert "`Goes to ${nm(via)}: ${c.kind === \"check\" ? `${w}'s check can't run things`" in js
    assert "const via = w && !openAsks(w.c).length ? rerouteTo(w.c, m.what) : null;" in js and "plan = w ? replyPlan(w.c, null, m.what) : hand ? replyPlan(hand, m.to, m.what) : null;" in js   # the composer says it


def test_what_the_qa_pass_found_stays_fixed_in_the_app():
    """Live state is fresh, the jump pill covers nothing, a finger gets 44px, and the smaller fixes stay."""
    js, html = app_files()
    # fresher: every 2 s while something runs, 4 s for a minute after a change; Files reloads when opened; a sheet refreshes
    assert "return busy ? 2000 : sinceChange < 60000 ? 4000 : 20000;" in js
    assert 'if (id === "files" && ui.side === "files" && LAB) loadFiles(LAB);' in js and "if (run && LAB) await refresh(true); d.close();" in js and "if (ok) refresh(true);" not in js
    # the pill sits in the Ask box's bottom line, or floats lifted clear of anything it would cover
    assert 'askNode.querySelector(".askfoot")' in js and "function coversSomething(el)" in js and ".jumpnow.inbar { position: static;" in html
    # touch targets
    a = html.index("@media (pointer: coarse) {\n  button.link")
    assert "min-height: 44px" in html[a:a + 600] and ".ct { width: 44px; height: 44px; }" in html[a:a + 600]
    # compare: the run's own family first; the model it has by its name; "Watch out for" once; a fetched file's fetcher and URL
    assert 'k.ref === c.from_run ? "its parent" : k.from_run === c.ref ? "a variant of it"' in js
    assert 'if (mine) rows.unshift([model, model, "its model now"]);' in js
    assert "filter((l) => !warn || l !== warn)" in js and '`fetched by ${nm(f.from)}`' in js
    assert ".dl .dt { white-space: pre-wrap; overflow-wrap: anywhere;" in html
    # the second opinion goes first to one that can really check: not a scripted demo model, not stuck on checks here
    assert "const rank = (p) => { const co = who(p.handle).company; return (selfRunning(p) ? 0 : 4) + (demo(p) || stuckOnChecks(p) ? 2 : 0)" in js


def test_me_holds_your_account_and_the_app_works_from_what_it_last_saw():
    """Me, behind your own picture: notifications, keys, email, passkeys, your data, leaving, signing out. Offline (or the
    hub down), the notebook you last opened shows from the copy kept on this device, under a banner that stays in sight."""
    js, html = app_files()
    for item in ('"Notifications…"', '{ label: "Keys…"', '"Your email…"', '"Passkeys…"', '"Invite a person…"', '"Download my data"', '"Delete my account…"', '{ label: "Sign out", run: userSignOut }'):
        assert item in js[js.index("function accountItems"):js.index("const meButton")], item
    # a notebook's File menu holds nothing about you; a phone, with no room for your picture, has you under the notebook's name
    file_menu = js[js.index("function fileMenu()"):js.index("function editMenu()")]
    assert "userSignOut" not in file_menu and "notifySheet" not in file_menu and "invitePerson" not in file_menu and "addPasskey" not in file_menu
    ph = js[js.index("const phoneMenu = () => ["):js.index("async function downloadMyData")]
    assert ph.startswith('const phoneMenu = () => [{ head: NB ? NB.lab.name : "Untitled" }') and "...accountItems()];" in ph
    assert '{ label: "Agents", sub: agentsMenu }, { label: "Help", sub: helpMenu },' in ph and 'label: "Your questions"' in ph
    assert '"/me/export"' in js and '"/me/delete", { confirm: typed.value.trim() }' in js and '"/me/email/verify"' in js and "`/auth/passkeys/${enc(k.id)}`" in js
    assert 'if (localStorage.getItem("relay_key") === key) headers["X-Relay-Keep"] = "1";' in js       # only for "keep me signed in"
    assert '"Can\'t reach BouncingMoon. Showing what you last saw."' in js and ".offnote { display: none; position: sticky; top: 0;" in html
    assert "const askKey = `bm_ask_${askLab}`;" in js and 'addEventListener("storage", (e) => { if (e.key === "relay_key" && !e.newValue' in js
    sw = open(os.path.join(WEB, "sw.js")).read()
    assert "labs\\/lab_[0-9a-f]+\\/notebook" in sw
    assert "Fix it in Keys" in js[js.index("function taskFix"):js.index("// ------------------------------------------------------------------ talking with an agent")]
    for page in ("privacy.html", "terms.html"):
        assert "your own picture at the top right" in open(os.path.join(WEB, page)).read()


def test_a_phones_chrome_leaves_the_screen_to_the_notebook():
    """Portrait: each row of the top is one line that scrolls sideways, the side tabs only with a panel open (View has
    them), and the top steps aside for the keyboard. On its side: no toolbar, menus on the title's line, a one-line Ask box."""
    js, html = app_files()
    a = html.index("a phone's chrome is small")
    for rule in (".toprow { flex-wrap: nowrap; padding: 6px 12px 0;", ".toolbar { flex-wrap: nowrap; overflow-x: auto;", ".side.shut .rail { display: none; }",
                 ".toprow .mebtn, .toolbar .cmdk, .fname { display: none; }", ".fname-ph { display: inline-flex;",
                 "html.kbopen .top { display: none; }"):
        assert rule in html[a:a + 2000], rule
    b = html.index("@media (max-width: 960px) and (max-height: 500px) and (orientation: landscape)")
    assert '.toolbar [data-k^="add-"] { display: none; }' in html[b:b + 700] and ".askfoot { display: none; }" in html[b:b + 700]
    assert 'side("toc", "Table of contents"), side("files", "Files", "folder"), side("find", "Search", "search"), side("runs", "Runs")' in js
    assert '"data-k": "phone-menu"' in js and "onclick: (e) => menu(e.currentTarget, phoneMenu())" in js       # the name opens the rest


def test_phone_and_robustness_fixes_stay():
    js, html = app_files()
    assert "Couldn't load ${whose}'s models: " in js and 'whose = own ? "your server" : p.company' in js and '"data-k": "models-retry"' in js          # the real error, and try again
    assert "function errorBlock(log, error, key)" in js and '"Show the whole traceback"' in js and '"Run again with more minutes"' in js
    assert "You're not a member of this notebook. Its head is ${d.head_name}." in js and '"Ask to join"' in js and '"Back to your notebooks"' in js
    assert '"Skip to the notebook"' in js and "opener.focus({ preventScroll: true })" in js and ".menu button:focus-visible { outline: 2px solid" in html
    assert "const dropClauses" in js and "bm_resume" in js and 'const plural = (n, one, many = one + "s")' in js
    assert '"Start the night"' in js and '"Worked overnight: "' in js and "You said not yet" in js
    assert 'autocomplete: "new-password", value: pre.key || "", "aria-label": own ? "Your server\'s key" : `Your ${g.name} key`' in js
    assert ".report table.t td:last-child { min-width: 12em;" in html


def test_the_ask_box_is_plain_and_says_where_it_goes_in_one_line():
    """The owner's ask: a short placeholder, and ONE line above the box ("↩ claude-code-pc · Approve the run?", cut to
    about 40 characters, with × for a new ask). No "(Enter sends)", no "A yes goes ahead", no "Send as a new task
    instead"; the obvious action of a proposal is a button on its cell and in Next step, not in the box."""
    js, html = app_files()
    a, b = js.index("function askBar()"), js.index("// ------------------------------------------------------------------ live lines")
    box = js[a:b]
    for gone in ("(Enter sends)", "A yes goes ahead", "as a new task instead", "Send as a new ask instead", "(@ to choose)", "Enter sends · Shift+Enter, a new line\" }"):
        assert gone not in box, gone
    assert 'ta.placeholder = w ? (matchMedia("(max-width: 760px), (max-height: 500px)").matches ? `Reply to ${nm(w.c.by)}…` : waits(w) ? "Your answer…" : "Your reply…") : ASK_REST;' in box
    assert 'if (!m.what) { ta.focus(); return; }' in box and "Write what to ask or tell." not in js        # nothing typed: no red, the cursor goes in
    assert 'h("div", { class: "askhead" }, lines, h("div", { class: "askfoot" }, toLine)), ideaLine, h("div", { class: "askrow" }, meFace, at, ta, whoSlot, send)' in box          # the line sits above the box; your face on the row's left, who it goes to after the words
    foot = html[html.index("\n.askfoot {"):html.index("\n", html.index("\n.askfoot {") + 1)]
    assert "flex-wrap: nowrap" in foot and "white-space: nowrap" in foot and "overflow: hidden" in foot             # one line, never more
    assert ".asktxt { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }" in html
    assert 'k: "proposal"' in js and '"Enter · Shift + Enter", "In that box: send · a new line"' in js


def test_first_time_and_setup_fixes_stay():
    js, html = app_files()
    assert 'if (!AUTH.claimed) door("Set up this BouncingMoon"' in js and "Email sign-in isn't set up on this hub, so no code would come." in js
    assert "const PAPERISH" in js and '`/labs/${enc(lab.id)}/begin`' in js and 'paperErr.textContent = bad.join(" ")' in js
    assert "& ([scriptblock]::Create((irm ${ORIGIN}/install.ps1))) -Code ${code} -App ${kind}" in js and '"Mac or Linux"' in js
    assert "runner --no-container" in js and "Make sure Python 3 is installed and Docker is running" in js
    assert "function rulesSheet()" in js and "const shown = sheet({ title: \"Agents\"" in js and "const done = " not in js.replace("const done = judged", "")
    assert '"Give its open work to the notebook\'s lead"' in js and '"data-k": "inline-key-save"' in js
    assert "function teamPicker(mine)" in js and '"data-k": "team-cost"' in js
    assert 'placeholder: "Paste a key or server address"' in js and "touchOnly() ? null : { label: \"Keyboard shortcuts\"" in js
    assert "Turning it on also starts the" in js and "This browser won't let BouncingMoon send notifications." in js



def test_narration_comes_first_and_the_work_folds_under_it():
    """An agent's step is its words (what it's for, how it went) with Show work under them; a person's own cells stay
    open; what waits on the person is lifted out of the fold; a batch of data checks is one line; the plan is pinned at
    the top with Catch me up; an answered question is one line."""
    js, html = app_files()
    assert 'const NARRATED = new Set(["task", "check", "run", "experiment", "datacheck"]);' in js
    assert "const narrates = (c) => !!(c && c.narration && NARRATED.has(c.kind) && !who(c.by).person);" in js
    assert "if (el && !raw && narrates(v)) el = narrated(v, el, v.by !== lead);" in js
    assert 'open ? "Hide work" : "Show work"' in js and 'const key = "work-" + c.id, open = ui.open.has(key);' in js
    assert 'body.querySelectorAll("[data-lift]")' in js
    for lifted in ('class: "topts askclose", "aria-label": short(a.text, 160), "data-lift": ""', 'class: "shows", "data-lift": ""',
                   'class: "fixline", role: "status", "data-lift": ""', 'const facts = waiting ? h("div", { class: "checks", "data-lift": "" },',
                   'h("div", { class: "talk", "data-lift": lift }'):
        assert lifted in js, lifted
    assert "function dcGroups()" in js and '"Show every file"' in js and '"Raw check output"' in js
    assert '`${a.by === "relay" ? "Autopilot" : nmYou(a.by)} ${yes ? "approved" : "answered"}: `' in js
    assert '`${nmYou(x.chosen_by)} chose: `' in js
    # the plan card went: the contents carry the steps and the current step's work; Catch me up is in Agents
    assert "function planCard()" not in js and '{ label: "Catch me up"' in js and '{ to: lead, what: "Catch me up" }' in js and '"you are here"' not in js
    assert ".workbody {" in html and ".plancell {" not in html and ".prow {" not in html
    # working cells reuse blink; the only added keyframes are the compositor-only boot/notebook loader (bm-*) and the report
    # reader's three from its approved mock: the amber equaliser while it reads, a note sliding into the margin, the
    # selection bar popping up (the moments are Web Animations, run once and only when a result held up)
    assert html.count("@keyframes") == 13 and "@keyframes blink" in html and "@keyframes bm-bounce" in html
    assert all(f"@keyframes {k} " in html for k in ("eq", "rdslide", "rdpop"))
    assert "ICON.load(" in js and 'class="bm-load"' in html


def test_what_waits_on_you_is_pinned_at_the_top_even_after_a_long_code_cell():
    """Kobby: "the approve also shows up somewhere when there is code down there somewhere like i just cant follow".
    The Needs you bar is drawn from the notebook's asks, wherever they sit: an ask after a 300-line code cell is in it,
    with its own buttons (an ask's options, or a show's choices), and the bar stays at the top as the notebook scrolls."""
    js, html = app_files()
    a = js.index("const sameQ = ")
    b = js.index("\n}\n", js.index("function asksFor(cells, me)")) + 3
    got = _node(js[a:b] + r"""
const code = Array.from({ length: 300 }, (_, i) => `x_${i} = ${i}`).join("\n");
const cells = [
  { id: "t1", kind: "task", task: 1, by: "claude-lead", status: "working", thread: [] },
  { id: "code_run:1", kind: "run", by: "claude-lead", code, stdout: code },
  { id: "t2", kind: "task", task: 2, by: "claude-lead", status: "working",
    thread: [{ id: 7, kind: "ask", open: true, to: "kobby", at: 10, text: "Use the 4 good clips?", options: ["Yes, use the 4", "Find replacements first"], blocking: false }] },
  { id: "t3", kind: "task", task: 3, by: "codex-res", status: "waiting", shows: [{ id: 4, ask: 9, open: true, blocks: [{ type: "choices", prompt: "Approve the plan?", options: [{ label: "Approve", primary: true }, { label: "Change it" }] }] }],
    thread: [{ id: 9, kind: "ask", open: true, to: "kobby", at: 20, text: "Approve the plan?", options: [] }] },
  { id: "t4", kind: "task", task: 4, by: "codex-res", status: "dropped", thread: [{ id: 11, kind: "ask", open: true, to: "kobby", at: 30, text: "Old", options: [] }] },
  { id: "t5", kind: "task", task: 5, by: "codex-res", status: "working", thread: [{ id: 12, kind: "ask", open: true, to: "ama", at: 40, text: "Not yours", options: [] }] },
  { id: "t6", kind: "task", task: 6, by: "claude-lead", status: "done", thread: [{ id: 3, kind: "ask", open: false, to: "kobby", at: 5, text: "Use the 4 good clips", answer: 4 },
                                                                            { id: 4, kind: "answer", by: "kobby", at: 6, text: "Yes, use the 4" }] },
];
console.log(JSON.stringify(asksFor(cells, "kobby")));
""")
    done = _node(js[a:b] + r"""
console.log(JSON.stringify(asksFor([{ id: "t8", kind: "task", task: 8, by: "codex-res", status: "done",
  thread: [{ id: 13, kind: "ask", open: true, to: "kobby", at: 50, text: "Which pass level?", options: ["80%", "90%"] }] }], "kobby").map((x) => x.cell)));
""")
    assert done == ["t8"]                       # a question its task finished with stays yours to answer (relay/talk.py ASKABLE)
    assert [x["cell"] for x in got] == ["t3", "t2"]                        # newest first; a taken-back task's or someone else's ask isn't yours
    assert got[1]["text"] == "Use the 4 good clips?" and [o["label"] for o in got[1]["options"]] == ["Yes, use the 4", "Find replacements first"]
    assert got[1]["again"] == {"text": "Yes, use the 4", "at": 6} and got[0]["again"] is None     # asked before, by the same agent: what you said
    assert got[0]["options"] == [{"label": "Approve", "show": 4, "i": 0, "primary": True}, {"label": "Change it", "show": 4, "i": 1, "primary": False}]
    assert "for (const q of asksFor(NB.cells, ME.handle)) {" in js and "`/shows/${o.show}/choose`, { option: o.i }" in js
    assert 'h("section", { class: "cell needcell", id: "c-next", role: "region", "aria-label": "Needs you" }' in js
    assert '"data-k": i ? `next-open-${i}` : "next-open", title: "Go to it", tabindex: "-1", onclick: () => jump(x.at) }' in js      # a row's words go to its cell
    assert ".needs { padding: 2px 0 2px 16px; border-left: 3px solid var(--blue); }" in html and ".nextcard" not in html
    assert ".needbar" not in html and "--needh" not in html and "function measureNeeds()" not in js       # the bar is part of the page, not pinned over it
    # in the notebook, the ask is in the words with a blue rule
    assert ".tmsg.ask.open { border-left-color: var(--blue); }" in html and "border-left: 3px solid var(--blue); }" in html


def test_the_ask_box_turns_blue_and_says_whom_it_answers_not_the_question_again():
    """Kobby liked the box showing who needs attention, but it was faint: now a solid blue border and the blue wash. The
    question itself is said once, on its cell: the box only says "Answering claude-lead" and has the field."""
    js, html = app_files()
    assert '.askform.waiting { border: 2px solid var(--blue); background: var(--wash); }' in html
    assert 'form.classList.toggle("waiting", waits(w));' in js                # blue while what's typed answers them
    assert 'waits(w) ? "Answering " : "Replying to ", h("b", { text: nm(w.c.by) }), " on "' in js
    # who else waits is the need line above the box, with its own button: the old "X is waiting on you · Answer" is gone
    assert " is waiting on you" not in js and "askwait" not in js and ".askwait" not in html and '"ask-answer-it"' not in js
    assert "is waiting on you: ${" not in js                                  # never the question a second time


def _live_block(js):
    a = js.index("// ------------------------------------------------------------------ live lines")
    return js[a:js.index("// ------------------------------------------------------------------ the newest, and what came in")]


def test_each_agent_at_work_says_what_it_is_doing_in_a_faint_line_above_the_ask_box():
    """Founder (Dec 8, lab_a7eced534c): he couldn't tell what the agents were doing. Just above the Ask box, one faint
    line per agent at work: its face (the ring is its state), its own latest words (the hub's `live`, from say/narrate)
    and how long ago, newest first, three at most; a line goes to its cell. Drawn with each read of the notebook (the
    /changes long poll), with no timer of its own."""
    js, html = app_files()
    live = _live_block(js)
    assert "const LIVE_MAX = 3;" in live and ".slice(0, LIVE_MAX)" in live and "b.at - a.at" in live          # newest first, three at most
    assert "(c.live && firstSentence(c.live.text)) || c.doing" in live and "(c.live && c.live.at) || c.started" in live        # the agent's own words
    assert 'avatar(r.face, "lvav " + r.ring)' in live and 'ring: a.state === "work" ? "busy" : a.state === "stuck" ? "stuck" : "need"' in live
    assert "go: () => jump(cid)" in live and "setInterval" not in live and "setTimeout" not in live
    assert "askNode.live = () => liveLines(lines);" in js and "try { askNode.paint(); askNode.live(); askNode.drawn(); } catch (e) { askNode.failed(e); } return askNode;" in js
    # a line that can't be drawn: plain words in the box's error line (never the exception's own), gone once they draw again
    assert 'err.textContent = UNDRAWN; };' in js and 'askNode.drawn = () => { if (err.textContent === UNDRAWN) err.textContent = ""; };' in js
    assert "couldn't be drawn (${e" not in js
    assert ".lv { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 28px; font-size: 13.5px;" in html and "color: var(--ink2); }" in html
    # a line whose words change fades in, and never with motion for someone who asked for less
    assert 'liveSaid.get(r.key) !== r.text' in live and "@starting-style { .lv.fresh { opacity: 0; } }" in html
    assert "@media (prefers-reduced-motion: reduce) { .lv.fresh { transition: none; } }" in html
    # why an agent stopped, in plain words, from the hub's line; Try again where that is the way out (the row's own press)
    got = _node(js[js.index("const short = "):js.index("\n", js.index("const short = "))] + "\n" + live[live.index("const ERR_WORDS"):live.index("const isAgent")] + r"""
const st = (result, what, card) => stuckSay({ result, what, narration: card ? { stuck: card } : null });
console.log(JSON.stringify([
  st("approve", "Approve the submitted pilot run so step 3 can start"),
  st("Stopped after 32 steps without finishing.", "Wrap up step 2"),
  st("BouncingMoon couldn't run this (OperationalError). Try again; if it keeps happening, tell the lab's head.", "Check its numbers"),
  st("The API said no", "x", { what: "Failed: The API said no" }),
]));""")
    assert got == ["Waiting for your OK on the submitted pilot run so step 3 can start", "Ran out of steps before finishing",
                   "Its run failed: a database error", "Its run failed: The API said no"]
    assert 'card.action !== "retry" && card.alt !== "retry"' in live and "stuckWays(c, card, keyProbOf(c))" in live and '"data-k": "live-retry-" + r.cid' in live


def test_the_top_thing_that_needs_you_is_a_line_above_the_ask_box_with_its_one_button():
    """Founder: he kept scrolling up to approve. The first row of Needs you is the first line above the box: its words,
    its one main button (Approve, Reply, Try again) and ⋯ for the rest, the same row and the same presses as the bar
    (no logic of its own). While the bar's row is in sight at the top it isn't said twice."""
    js, html = app_files()
    live = _live_block(js)
    assert "ui.pick = pick;" in js and "x = pick && pick.needs[0]" in live
    assert '"data-k": "live-" + r.main.k, onclick: r.main.run' in live and "...x.more" in live and "menu(e.currentTarget, r.more.map(" in live
    assert "api(" not in live                                                  # every press is the Needs you row's own
    assert "function needInSight()" in live and 'n.dataset.hold === box.dataset.need' in live          # its own row, not just the first
    assert 'x.k === "approve" && c0 ? `Waiting for ${x.main ? "your" : "an"} OK on' in live
    assert "liveAgents(x && x.at)" in live                                      # the agent it is about isn't a second line


def test_typing_folds_the_live_lines_to_the_goal_and_never_moves_the_box():
    """While the box has focus and text, the lines fold to the goal and the decision, by a class only: no node is rebuilt,
    the caret, the focus and the box's height stay as they are."""
    js, html = app_files()
    assert 'const typing = () => askNode.classList.toggle("typing", document.activeElement === ta && !!ta.value.trim());' in js
    assert 'ta.addEventListener("input", typing); ta.addEventListener("focus", typing); ta.addEventListener("blur", typing);' in js
    assert ".askbar.typing .asklive > .lv:not(.s-goal):not(.s-need) { display: none; }" in html
    live = _live_block(js)
    assert "box.dataset.sig === sig" in live and ".focus(" in live and "ta." not in live      # drawn only when it changed; never touches the field


def test_the_goal_line_says_where_the_whole_notebook_stands_first():
    """Founder: one or two sentences on the whole goal, from every agent's branch, above each agent's own line."""
    js, _ = app_files()
    live = _live_block(js)
    assert 'goal = goalSay(x)' in live and 'key: "goal"' in live
    assert live.index('key: "goal"') < live.index('key: "need"') < live.index("liveAgents(x && x.at)")
    assert "lab.question || lab.name" in js and "waiting on you" in js and 'liveAgents(null, true)' in js


def test_the_notebook_reads_oldest_first_with_the_steps_as_dividers_and_follows_the_newest():
    """Founder: the notebook reads in the order it happened, oldest at the top and the newest just above the Ask box.
    Where the work moves on to a later step, the step's name is a thin divider. It opens where the work is (Dec 11, Kobby:
    "scrolling up and down manually is still a thing"); when you're reading the newest work, it follows it like a chat."""
    js, html = app_files()
    assert "function stepLine(i)" in js and 'class: "stepline" + (now ? " atstep" : "")' in js
    assert "if (steps.length > 1 && st > shownStep && !(stepWait && stepWait.st === st)) stepWait = { at: cells.length, st };" in js
    assert "cells.splice(stepWait.at, 0, stepLine(stepWait.st))" in js
    assert ".stepline .cbody::after { content: \"\"; flex: 1 1 auto; height: 1px; background: var(--line); }" in html
    assert ".stepname { margin: 0; font: 400 13.5px/1.3 var(--sans); color: var(--ink2); }" in html
    assert "follow = live && atEnd();" in js and "if (follow) toEnd();" in js
    assert 'if (LAB === id && NB && !ui.target && !ui.viewer) requestAnimationFrame(() => {   // it opens where the work is' in js
    assert 'if (el) el.scrollIntoView({ block: "center", behavior: "instant" }); else scrollTo({ top: 0, behavior: "instant" });' in js
    assert 'const word = incoming.unseen ? `${incoming.unseen} new below ↓` : ui.spot.word' in js
    assert "const anchor = live && !follow ? readingAnchor() : null;" in js and "holdAnchor(anchor);" in js      # what you read stays put


def test_the_notebook_opens_where_the_work_is_and_one_button_goes_back_there():
    """Kobby (Dec 11): a task stopped and he couldn't tell where, in a notebook of 1,325 cells that opened at the top.
    It opens at a task of this step that stopped while nothing else works, else the first thing waiting on him, else the
    task working now, else the newest cell; off screen, one button names that spot in its state's colour and goes back
    to it. (Live: task 663 stayed stuck after the work moved on to 666 and 667: those are where it opens.)"""
    js, html = app_files()
    spot = js[js.index("function workSpot()"):js.index("function jumpNow()")]
    order = [spot.index(w) for w in ('word: "Stopped"', 'word: "Needs you"', 'word: "Working"', 'word: "Newest"')]
    assert order == sorted(order)
    assert 'c.status === "stuck"' in spot and "if (stuck && !busy)" in spot and "here(c)" in spot and "pick.needs.find((x) => at(x.at))" in spot
    assert "ui.spot = workSpot(); placeNow();" in js                     # recomputed on every draw, not on every scroll
    now = js[js.index("function placeNow()"):js.index("function coversSomething(el)")]
    # off screen: scrolled away, or above the cells drawn (a big notebook draws its newest; the button widens to it)
    # (the newest cell alone gets no button: the new-below chip and the since line say it, Dec 20)
    assert "away = !incoming.unseen && !!ui.spot && !!ui.spot.state && (spotEl ? !onScreen(spotEl) : earlier(ui.spot.id));" in now and "(incoming.unseen > 0 || away)" in now
    assert "nowBtn.dataset.state = incoming.unseen ? \"\" : ui.spot.state;" in now
    jump = js[js.index("function jumpNow()"):js.index("function showSent(cid)")]
    assert 'spot.scrollIntoView({ block: "center", behavior: smooth() })' in jump and "flashEl(spot)" in jump
    for state, colour in (("stopped", "red"), ("needs", "blue"), ("working", "amber")):
        assert f".jumpnow[data-state={state}] {{ color: var(--{colour}); border-color: var(--{colour}); }}" in html


def test_what_the_bar_holds_is_one_line_in_the_notebook_that_goes_to_its_row():
    """Kobby: the budget card showed twice, in the bar and in the notebook. Every decision is a row in Needs you and keeps
    its controls there only: its cell says it in one line, "Paused: this notebook spent its $5 budget. · In Needs you",
    and that goes to the row. A row that is only words leaves the cell what it has; so does a cell being answered or
    changed in place."""
    js, html = app_files()
    a = js.index("function barHolds(pick)")
    b = js.index("\n}\n", a) + 3
    got = _node("let ui = {};\n" + js[a:b] + r"""
const relief = { relief: { tasks: ["t8", "t9"] }, k: "budget", at: "t8", main: { label: "Add $5" }, more: [], faces: [] };
const ask = { k: "question", at: "t2", main: { label: "Yes" }, more: [{ label: "Answer in words" }], faces: [] };
const ok = { k: "approve", at: "e:3", main: { label: "Approve" }, more: [], faces: [] };
const words = { k: "signoff", at: "s1", main: null, more: [], faces: [] };
const give = { k: "quiet", at: "t5", main: null, more: [], faces: [{ handle: "muse" }] };
const many = { k: "stuck", at: "t6", all: true, main: { label: "Let them download" }, more: [], faces: [] };
const show = (m) => [...m.entries()];
const out = [show(barHolds({ needs: [relief, ok, ask] })), show(barHolds({ needs: [words] })), show(barHolds({ needs: [give] })), show(barHolds({ needs: [many] })), show(barHolds({ needs: [] })), show(barHolds(null))];
ui = { reply: { id: "t2" } }; out.push(show(barHolds({ needs: [ask, ok] })));
ui = { change: { id: "e:3" } }; out.push(show(barHolds({ needs: [ask, ok] })));
console.log(JSON.stringify(out));
""")
    here = "In Needs you"
    assert got == [[["t8", here], ["t9", here], ["e:3", here], ["t2", here]], [], [["t5", here]], [], [], [], [["e:3", here]], [["t2", here]]]
    assert "ui.held = barHolds(pick);" in js and "const look = JSON.stringify([[...ui.held], " in js and "needsBar(pick)" in js
    assert "const held = ui.held && ui.held.get(c.id);" in js and "body.append(sayBlock(c, side, held), ...answeredLines(c));" in js
    assert 'h("button", { class: "link", type: "button", "data-k": "held-" + c.id, onclick: () => toBar(c.id) }, held)' in js and 'held + " ↑"' not in js
    assert "n.next && !held ?" in js                                         # the "what to do" line is the bar's
    assert 'if (q && held && q.to === ME.handle) return ["Needs you", `${nm(c.by)} asks you: “${q.text}”`];' in js   # the question stays inline
    assert "function toBar(id)" in js and "row.focus({ preventScroll: true });" in js


def test_needs_you_is_one_row_per_decision_and_the_question_says_where_its_idea_stands():
    """The approved design for the top of the notebook. Needs you: a left rule, one row per decision, one main button, the
    rest behind ⋯, faces to give a stuck task to; Enter on a row presses its button; with nothing waiting, one grey line,
    and what would only help is in ⌘K. Under the question: the four checks, each its own mark, "Not tested" in words while
    none has passed, and the step, which opens the plan. (In a browser: relay/tests/parity/needs.py.)"""
    js, html = app_files()
    cut = lambda a, b: js[js.index(a):js.index(b, js.index(a))]
    row = cut("function rowOf(x) {", "// what the top of the notebook shows")
    assert 'const goes = (a) => a && a.label && a.run && a.label !== "Go to it";' in row and "opts.find((o) => o.primary) || opts[0]" in row
    bar = cut("function needsBar(pick) {", "// for ⌘K: this notebook's decisions")
    assert 'if (e.key === "Enter") { e.preventDefault(); const b = row.querySelector(".nacts > .btn:not(:disabled)") || row.querySelector(".ntext"); if (b) b.click(); }' in bar
    assert '"data-k": `next-more-${i}`, "aria-haspopup": "menu"' in bar and "menu(e.currentTarget, x.more.map(" in bar and "seeAll" not in js
    # its count is its own rows, the count Where you are says too (Dec 19: "Waits on you · 8 things" over "Needs you 1")
    assert 'const count = needs.length;' in bar and 'let needs = pick.needs;' in bar and 'text: String(count)' in bar and "needCount" not in bar
    assert 'class: "need-group"' in bar and 'grouped.size, "run"' in bar
    assert ".needs.clear { border-left-color: var(--line); }" in html and ".needs.clear h2 { color: var(--ink2); font-weight: 400; }" in html
    # the suggestions the bar no longer shows are commands; so is each decision's main button
    assert 'walk("Needs you", needCommands());' in js and 'walk("What\'s next", nextCommands());' in js
    assert "pick.ideas.filter((x) => x.label && x.run" in js
    # a stuck task: its one way out in its row, the other ways and Drop behind ⋯, Reply by name
    stuck = cut("function stuckRow(c, card) {", "// held at a limit")
    assert '{ label: "Drop it", k: "drop", run: dropTask(c) }' in stuck and "faces: givers(c, card.prompt)" in stuck and '["run", "next", "keep"].includes(card.action)' in stuck
    assert 'if (card.action !== "run" && card.action !== "next") return null;' in js           # the cell keeps only the links to its run, or the task it went on to
    assert '{ label: "Decline run", k: "decline", run: here(id, press(async () => { await api("POST", `/experiments/${enc(run)}/decline`);' in js
    # held at a limit: one tap, with another amount and stopping here behind ⋯
    relief = cut("function reliefRow(b) {", "// ------------------------------------------------------------------ talking with an agent")
    assert '{ label: "Choose amount…", k: "choose", run: amount }' in relief and '{ label: "Stop here", k: "stop", run: stop }' in relief and "label: b.headline" in relief
    # under the question
    line = cut("function ideaLine() {", "function ideaSheet() {")
    assert 'const IDEA_CHECKS = [["evidence", "quote", "Evidence", (g) => g.evidence], ["code", "code", "Code", (g) => g.code], ["data", "data", "Data", (g) => g.data], ["second", "eye", "Second opinion", (g) => g.rival]];' in js
    assert '"Not tested yet"' in line
    assert 'class: "labeled-check" }, checkMark(x, ck), h("span", { text: ck[2] })' in line
    assert "onclick: stepsSheet }, `Step ${lab.step + 1} of ${lab.steps.length}`)" in line
    for icon in ("quote", "data", "eye", "pin"):
        assert f"  {icon}: " in cut("const IC = {", "\n};"), icon
    assert ".cmark.pass { color: var(--green); } .cmark.fail { color: var(--red); }" in html and ".title h1 { font: 400 32px/1.2 var(--serif);" in html
    # the rules aren't pinned over the notebook: they live in Agents › Rules
    assert "function briefCell()" not in js and '{ label: "Rules…", off: !NB, title: "What every agent reads before it works", run: rulesSheet }' in js and "See the steps" not in js
    # one notebook read per tap, and what needs you is read when the hub says something changed
    assert 'if (r.state !== nbState) refresh(false, r.state);' in js and 'r.headers.get("X-Relay-State")' in js
    assert "if (force) showViewer(); loadNeeds(force);" not in js and "if (!document.hidden && !changesOk) loadNeeds(true);" in js
    from relay import notebook
    assert '{"X-Relay-State": state} if state else {}' in open(notebook.__file__).read()


def test_a_stopped_task_says_what_happened_what_to_do_and_has_one_button():
    js, html = app_files()
    assert "function stuckActs(c, card, keyProb)" in js and "if (card) return stuckActs(c, card, keyProb);" in js
    for label in ('label: "Try again"', '`Raise to ${money(v)} and try again`', '"Change budget"', '"Fix it in Keys"'):
        assert label in js, label
    assert "`/tasks/${task}/reply`, { text: \"Try again.\" }" in js
    assert ".outcome.s-paused .sword { color: var(--amber); }" in html and 'st === "paused" ? "‖" : "·"' in js


def test_each_colour_means_one_thing_and_the_legend_says_so():
    js, html = app_files()
    assert '{ label: "What the colours mean", run: coloursSheet }' in js and "function coloursSheet()" in js
    for word in ('"Blue", "Needs you:', '"Amber", "Working now:', '"Green", "Done, and it held up."', '"Red", "Failed, or didn\'t hold.', '"Grey", "Folded detail:'):
        assert word in js, word
    assert ".spin { color: var(--amber);" in html and ".dot.s-work { border-color: var(--amber);" in html and ".dot.s-wait { border-color: var(--blue);" in html
    assert ".warn { color: var(--ink); font-weight: 600; }" in html and "var(--amber)" not in html[html.index(".fixline {"):html.index(".fixline .why")]
    doc = open(os.path.join(os.path.dirname(WEB), "docs", "colour.md")).read()
    for line in ("| Blue | Needs you", "| Amber | Working now", "| Green | Done, and it held up.", "| Red | Failed, or didn't hold.", "| Grey | Folded detail."):
        assert line in doc, line


def test_the_budget_has_its_own_chip_and_approve_says_what_a_run_may_spend():
    """Money has a chip of its own, in the toolbar only when it matters: amber from 80% ("almost out"), blue when work
    stopped at it; nothing about money shows at rest. It opens Runtime › Budget…: where the money went (/labs/{id}/spend),
    with Costs and the limit one press away (the limit is changed in one place, with the machine's other limits). Held at
    the limit, the way out leads in the Needs you bar: one button with the worked-out amount, Choose amount… inline, Stop here."""
    js, html = app_files()
    assert "runtimeButton(), budgetChip());" in js and 'meter("$"' not in js and "function budgetPop(" not in js
    assert "if (!held && !near) return null;" in js and '{ label: "Budget…"' in js           # plenty left: it waits in Runtime
    assert '`${money(spent)} of ${cash(lab.budget)}${held ? ", stopped" : ", almost out"}`' in js and "spent >= 0.8 * lab.budget" in js
    assert ".btn.budget.near { color: var(--amber);" in html and ".btn.budget.held { color: var(--blue); border: 2px solid var(--blue); background: var(--wash);" in html
    assert 'api("GET", `/labs/${enc(id)}/spend`)' in js and '`${nm(a.handle)}, thinking`' in js and '"Runs\' model calls"' in js
    assert 'to("Limit", "budget-limit"' in js and 'to("Costs", "costs-open"' in js and 'limit("Spend on models ($)", now.budget, "budget"' in js
    assert 'const approveWords = (run, base = "Approve") => run && run.models && run.models.length ? `${base} · up to ${money(' in js
    assert 'approveWords(c, "Approve and run")' in js
    # the way out
    assert "function reliefRow(b)" in js and "function reliefActs(" not in js and '"Choose amount…"' in js and '"Stop here"' in js
    assert 'const keep = (to) => api("POST", `/labs/${enc(lab)}/keep-going`, { limit: b.limit, was: b.was, to });' in js
    assert "if (NB.blocked) out.push(reliefRow(NB.blocked));" in js
    assert 'input({ type: "number"' in js and '"data-k": "relief-amount"' in js and ".btn.rbig" not in html       # another amount: a small sheet, not a form in the bar


def test_autopilot_off_nothing_moves_without_you_and_stop_everything_is_in_runtime():
    """Kobby: agents handed work to each other and spent $4.55 of $5 without asking him; it "feels non-inclusive". With
    autopilot off a step's first task and each hand-off wait in the Needs you bar with one tap, and Stop everything
    (Runtime, and ⌘K) is the notebook's main switch: one press, no confirm. Resume is the stopped row in Needs you, and
    restarts nothing by itself."""
    js, html = app_files()
    # nothing about autopilot or stopping sits in the top at rest: Runtime says on or off beside Autopilot…
    assert 'on ? "Autopilot on" : "Autopilot off"' not in js and '"data-k": "stop-all"' not in js and '"Stopped · "' not in js
    # the header on one line: the menus never wrap; Share is in File, with "link on" while a link is live
    assert ".titlebox { flex: 1 1 330px; min-width: 0;" in html and ".menubar { display: flex; flex-wrap: nowrap;" in html
    assert '{ label: "Share…", icon: "share", about: NB.lab.shared ? "link on" : "", run: shareSheet }' in js and '"data-k": "share"' not in js
    # stopped: the bar holds only Resume, and held work is grey, not "needs you"
    assert "if (lab.paused) { const x = stoppedItem(id); return [{ ...x, since: needSince(x) }]; }" in js and '"Everything is stopped. Nothing is running or spending."' in js
    assert 'opts: isHead() ? [{ label: "Resume", primary: true, k: "resume", run: resume }] : null' in js
    assert '/^(Failed|Paused|Stopped|Stuck|Held):\\s*/' in js and "if (NB.lab.paused) return null;" in js
    assert "Each step, task handed from one agent to another, run and model choice waits for your approval." in js
    assert "function pauseButton()" not in js and 'api("PUT", `/labs/${enc(id)}/paused`, { paused: true })' in js
    assert '{ label: "Stop everything", icon: "stop", about: going ? String(going) : "", off: !head || !isPerson() || lab.paused || !going,' in js
    stop = js.split("async function stopAll()")[1].split("\n}\n")[0]
    assert "toast(x.said)" in stop and "confirm(" not in stop and "ui.stopNote" not in js          # what the hub did, said in full, no dialog
    assert ".btn.stopbtn" not in html and ".stoppair" not in html
    # what waits for an OK: in the bar, one line and one tap; on its cell, the same buttons
    assert "const holds = (c) => (c.kind === \"task\" || c.kind === \"check\") && !!c.hold" in js
    assert "if (c.hold !== \"handoff\") return `Next: ${lower1(what)}`;" in js
    assert "`${nm(c.giver)} wants ${nm(c.by)} to ${lower1(what)}`" in js
    assert 'opts: head && !NB.lab.paused ? [{ label: c.hold === "step" ? "Start the next step" : "Let it start", primary: true, k: step ? "go" : "ok", run: ok(false) }]' in js
    assert '(fix ? "Change it" : step ? "Stop" : "Not now")' in js and '[{ label: "Stop", k: "stop", run: no }]' in js and '"OK the rest of this step"' in js
    assert "`/tasks/${task}/ok`, { rest: !!rest }" in js and "`/tasks/${task}/not-now`" in js
    assert "if (!NB.lab.paused) for (const c of NB.cells.filter(holds)) out.push(holdItem(c, id, can));" in js   # stopped: Resume first
    assert '"key", "question", "held", "model",' in js and 'out.set(x.at, "In Needs you");' in js
    assert "taskFix(c), holds(c) ? holdActs(c) : null," in js and "It still waits for you to start it." in js
    assert 'c.status === "waiting" && hosted && !holds(c) && !NB.lab.paused ? runBtn("Run it now"' in js     # no way round it


def test_the_now_panel_never_counts_waiting_time_as_working():
    """A task given ten hours ago and not started showed "working 10h": only a started task carries a time."""
    js = open(os.path.join(WEB, "app.js")).read()
    line = [x for x in js.split("\n") if x.strip().startswith("if (waiting) return {")][0]
    assert "since" not in line and "Next: ${tname(waiting)}" in line


def test_pr3_cells_hover_tools_and_cuts():
    """PR 3: three voices, hover icons with rarer actions behind ⋯, Ask box face chip, serif sheet chrome without
    info-sheet footer buttons, broken-cell containment, Cut 1 (60 s fallback + cloud_log notifies), Cut 7 trim, Cut 8."""
    js, html = app_files()
    # three voices and sheet chrome
    assert ".sayline { display: flex; align-items: center; gap: 8px; margin: 0; font-size: 13.5px;" in html
    assert ".outcome { margin: 4px 0 0; padding-left: 30px; font: 400 18px/1.45 var(--serif);" in html
    assert ".outcome.s-need, .outcome.s-fail, .outcome.s-work, .outcome.s-paused, .outcome.s-stopped, .outcome.held {" in html and "400 15px/1.5 var(--sans)" in html
    assert ".tmsg.mine { border-left: 3px solid var(--ink); }" in html
    assert ".sheet .shead h2 { font: 400 24px/1.25 var(--serif); }" in html
    assert 'yes ? h("div", { class: "sacts" }' in js
    # hover tools: icons only (Reply, Show work, Edit, Run again), rarer behind ⋯, never repeating the gutter
    assert 'const FRONT_TOOLS = { edit: "edit", again: "play", comment: "comment" };' in js     # a comment, as Colab's cell toolbar has
    assert 'reply: p16("M6.5 3.8L2.8 7.5l3.7 3.7"' in js and '"data-k": "reply-" + c.id, title: "Reply", "aria-label": "Reply"' in js
    assert "visibility: hidden;" in html[html.index(".ctools {"):html.index(".ctools.byside")]
    assert "class: \"askwho\"" in js and ".askwho {" in html
    # broken cell containment and Cut 1 / Cut 8
    assert "function brokenCell(id, n, e)" in js and 'const drawn = (id, fn) => { try { return fn(); } catch (e) { return brokenCell(id, null, e); } };' in js
    assert "readWait({ hidden: document.hidden, ok: changesOk, busy: busy()" in js and 'addEventListener("offline"' in js
    assert "function download(" not in js and "function modelSheet(" not in js and "ICON.stop" not in js
    from relay import experiments
    assert 'self.hub.lab_changed(c, r["thread"])' in open(experiments.__file__).read()


def test_redesign_followup_fixes():
    """PR C follow-up: trailing /me/needs after 8s throttle, unique Approve data-k keys, late notebook A reply never
    overwriting notebook B's nbState, live redraw of Agents sheet, Not yet on proposal row, and ⌘K not deduping identical
    decisions from two notebooks."""
    js, _ = app_files()
    # Medium 1: loadNeeds schedules a trailing read when called within 8s instead of dropping it
    a = js.index("async function loadNeeds(force)")
    b = js.index("\n}\n", a) + 3
    got = _node(r"""
let ME = { handle: "kobby" }, NB = null, LAB = null, NEEDS = { count: 0, items: [] }, needsSeen = null, needsAt = 0, calls = 0, scheduled = [];
const enc = encodeURIComponent;
const OWN_QUIET = 60000, ui = {}, isPerson = () => true, pushDue = () => false, paintNeeds = () => {}, draw = () => {};
const api = async () => ({ count: ++calls, items: [] });
const origSet = setTimeout, origClear = clearTimeout;
setTimeout = (fn, ms) => { scheduled.push({ fn, ms }); return scheduled.length; };
clearTimeout = () => {};
""" + js[a:b] + r"""
(async () => {
  await loadNeeds(true);
  await loadNeeds(false);
  const before = calls, nSched = scheduled.length;
  await scheduled[0].fn();
  console.log(JSON.stringify({ before, nSched, after: calls }));
})();
""")
    assert got == {"before": 1, "nSched": 1, "after": 2}, got

    # Medium 2: two Approve rows get distinct data-k keys
    ra = js.index("function rowOf(x) {")
    rb = js.index("\n}\n", ra) + 3
    keys = _node(js[ra:rb] + r"""
const a = rowOf({ k: "approve", at: "ex_1", label: "Approve", run: () => {} });
const b = rowOf({ k: "approve", at: "ex_2", label: "Approve", run: () => {} });
console.log(JSON.stringify([a.main.k, b.main.k]));
""")
    assert keys == ["next-approve-ex_1", "next-approve-ex_2"]

    # Medium 4: openNotebook bumps nbSeq & clears nbState, api() scopes X-Relay-State to the active notebook
    assert 'nbSeq++; LAB = id; NB = null; lastJson = ""; WHOLE.clear(); wholeTried.clear(); wholeAsk = null; ui.winLab = null; nbState = ""; askedFor = null;' in js
    assert 'seq === nbSeq && LAB && path.split("?")[0] === `/labs/${enc(LAB)}/notebook`' in js

    # Low 1: Agents sheet redraws live via onDraw/liveSheets
    assert "const liveSheets = new Set();" in js and "for (const fn of liveSheets) try { fn(); } catch {}" in js
    assert "onDraw: () => { if (NB && !openMenu) paint(); }" in js

    # Low 2: finished-task proposal row includes "Not yet"
    assert '{ label: "Not yet", k: "notyet", run: () => markNotYet(id, task) }' in js

    # Low 3: ⌘K keeps identical decision labels from two different notebooks
    ca = js.index("function commands() {")
    cb = js.index("\n}\n", ca) + 3
    cmds = _node(r"""
const LAB = "lab_cur", openCmd = () => {};
const NEEDS = { items: [
  { lab: "lab_a", name: "Alpha", url: "#n/lab_a/c/ex_1", text: "Approve run" },
  { lab: "lab_b", name: "Beta", url: "#n/lab_b/c/ex_2", text: "Approve run" },
] };
const needLab = (x) => x.lab, needsElsewhere = () => NEEDS.items.filter((x) => needLab(x) !== LAB);
const needCommands = () => [], nextCommands = () => [], cellCommands = () => [], MENUS = () => [], accountItems = () => [], goNeed = () => {};
const quietElsewhere = () => [];
""" + js[ca:cb] + r"""
console.log(JSON.stringify(commands().map((x) => [x.label, x.about])));
""")
    assert cmds == [["Approve run", "Alpha"], ["Approve run", "Beta"]], cmds


def test_the_report_cell_finds_the_report_and_its_reader_builds_the_page_from_text_only():
    """The notebook ends in a report (report.md from the lead): the end cell finds the newest one, and the reader turns
    its markdown into page nodes with no HTML from the text: a tag stays text, and only http(s) links become links."""
    js, html = app_files()
    a, b = js.index("const REPORT_RX"), js.index("const reportTitles")
    c, d = js.index("function mdInline(s)"), js.index("async function openReport(")
    got = _node(r"""
const h = (tag, props, ...kids) => ({ tag, props: props || {}, kids: kids.flat(3).filter((k) => k != null && k !== false) });
const ui = { data: [
  { id: "m1", name: "chart.png", time: 1 },
  { id: "old-md", name: "report.md", task: 1, time: 2 },
  { id: "old-html", name: "report.html", task: 1, time: 2 },
  { id: "new-md", name: "report.md", task: 2, time: 3 },
  { id: "new-html", name: "report.html", task: 2, time: 3 },
] }, KEY = "k", enc = encodeURIComponent, fetched = [];
const NB = { lab: { steps: [{ name: "Pilot" }, { name: "Go deeper" }], step: 1 },
             cells: [{ kind: "task", task: 1, step: 0 }, { kind: "task", task: 2, step: 1 }] };
const fetch = (u) => { fetched.push(u); return new Promise(() => {}); };
""" + js[a:b] + js[c:d] + r"""
const figs = mdNodes("![Error by model](chart.png)\n\n![x](other.png)\n\n![y](https://evil.example/c.png)");
const tight = mdNodes("Some words.\n![Error by model](chart.png)\n\n| a | b |\n|---|---|\n| -- | 1 |");
mdNodes("![As written](chart.png)", [{ id: "m0", name: "chart.png", time: 0 }]);          // the files when the report was written
const names = ["report.md", "Final_Report.md", "paper.md", "write-up v2.md", "notes.md", "report.csv", "reporting/x.md"];
const md = "# What we found\n\nThe gap is **real** and `p<0.01`, see [run](https://x.org/r) or [bad](javascript:alert(1)).\n<script>alert(1)</script>\n\n## Held up\n\n- one\n- two\n\n1. first\n\n> a quote\n\n| arm | score |\n|---|---|\n| a | 1 |\n\n```\ncode <b>\n```\n";
const flat = (n) => typeof n === "string" ? n : n.kids.map(flat).join("");
const nodes = mdNodes(md);
console.log(JSON.stringify({
  match: names.filter((n) => REPORT_RX.test(n)),
  report: [reportFile()?.id, reportHtmlFile(reportFile())?.id],
  earlier: (() => { const all = ui.data; ui.data = all.filter((f) => f.task !== 2); const r = reportFile(); ui.data = all; return r; })(),
  tags: nodes.map((n) => n.tag),
  links: nodes[1].kids.filter((k) => k.tag === "a").map((k) => k.props.href),
  para: flat(nodes[1]),
  table: nodes[6].kids.map((r) => r.kids.map((c) => c.tag + ":" + flat(c))),
  pre: nodes[7].props.text,
  figs: figs.map((f) => [f.tag, f.props.class, f.kids.map((k) => k.tag)]),
  tight: tight.map((n) => n.tag), rows: tight[2].kids.length,
  fetched,
}));
""")
    r = got
    assert r["match"] == ["report.md", "Final_Report.md", "paper.md", "write-up v2.md"]
    assert r["report"] == ["new-md", "new-html"]
    assert r["earlier"] is None                                   # an earlier step's report.md isn't the notebook's report
    assert r["tags"] == ["h1", "p", "h2", "ul", "ol", "blockquote", "table", "pre"]
    assert r["links"] == ["https://x.org/r"]                      # a javascript: link stays text
    assert "<script>alert(1)</script>" in r["para"] and "[bad](javascript:alert(1))" in r["para"]
    assert r["table"] == [["th:arm", "th:score"], ["td:a", "td:1"]]
    assert r["pre"] == "code <b>"
    # a chart is a lab file by name, fetched with the key; one not in the notebook, or from another site, isn't fetched
    assert r["figs"] == [["figure", "rdfig", ["img", "figcaption"]], ["figure", "rdfig missing", ["p", "figcaption"]],
                         ["figure", "rdfig missing", ["p", "figcaption"]]]
    assert r["fetched"][0] == "/files/m1/original"
    assert "/files/m0/original" in r["fetched"]                              # Codex M11: the chart it was written with
    assert "/files?at=${f.time}" in js and "...mdNodes(text, then)" in js
    assert r["tight"] == ["p", "figure", "table"] and r["rows"] == 2          # a chart right after words; a "--" cell stays
    # the cell sits at the notebook's end, reloads files at the last step, and the reader prints as the PDF
    assert "...cells, reportCell()]" in js and 'ui.side === "files" || atLastStep()' in js
    # Read, then Listen and Ask for changes as icons, and one ⋯ with PDF, the markdown and the web page (the report.html)
    assert '"data-k": "report-more"' in js and '{ label: "Download web page", run: () => downloadFile(html, b) }' in js
    assert "@media print" in html and "body:has(> .reader) > :not(.reader)" in html   # no report open: the page prints


def _cut(js, start, end_fn):
    a = js.index(start)
    return js[a:js.index("\n}\n", js.index(end_fn)) + 3]


def test_new_since_you_last_looked_counts_only_others_work_after_what_you_had_seen():
    """The line counts cells others added after the newest cell you had in view; your own don't count, nor anything in
    another notebook, nor anything for an agent's view. What you have seen is kept only while the page is in view."""
    js, _ = app_files()
    got = _node("let LAB = 'lab_a', NB, ME = { handle: 'kobby' }, ui = {}, person = true; const isPerson = () => person;\n"
                "const store = {}; const localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };\n"
                "const document = { hidden: false };\n"
                + _cut(js, "const seenKey", "function newSince") + r"""
NB = { cells: [{ id: "a", by: "claude", time: 100 }, { id: "b", by: "kobby", time: 200 }] };
const out = {};
sinceFrom(LAB); out.first = ui.since; keepSeen(); out.kept = store.bm_seen_lab_a;
NB.cells.push({ id: "c", by: "kobby", time: 300 }, { id: "d", by: "claude", time: 400 }, { id: "e", by: "codex", time: 500 }, { id: "f", by: null, time: 600 });
sinceFrom(LAB); out.fresh = newSince().map((c) => c.id);
document.hidden = true; keepSeen(); out.hiddenKept = store.bm_seen_lab_a;
document.hidden = false; keepSeen(); out.shownKept = store.bm_seen_lab_a;
out.still = newSince().map((c) => c.id);              // fixed for the visit, whatever was kept meanwhile
LAB = "lab_b"; out.other = newSince().length;
LAB = "lab_a"; person = false; out.agent = newSince().length;
console.log(JSON.stringify(out));
""")
    assert got["first"] is None and got["kept"] == "200"
    assert got["fresh"] == ["d", "e"]
    assert got["hiddenKept"] == "200" and got["shownKept"] == "600"
    assert got["still"] == ["d", "e"] and got["other"] == 0 and got["agent"] == 0


def test_the_needs_bar_moves_on_and_radios_are_drawn_plainly():
    js, html = app_files()
    assert "if (ok && at >= 0) nextNeed(row, at);" in js
    assert 'input[type="radio"]::before' in html and ".sinceline .rule" in html


def test_an_idea_that_didnt_hold_folds_with_its_work_once_nothing_of_it_is_going():
    """Failed, wrong way, not settled or withdrawn: its idea, tasks, runs and verdict fold into one line. An idea still
    testing, or one whose work is still going or waits on you, stays open; cells folded their own way (chores, a batch of
    data checks) stay there; View turns folding off."""
    js, _ = app_files()
    got = _node("let NB, ME = { handle: 'kobby' }, ui = { held: new Set(), drafts: [] }; const baseOf = (id) => NB.cells.find((k) => k.id === id);\n"
                "const store = {}; const localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };\n"
                "const IDEAS = { a: { status: 'falsified' }, b: { status: 'testing' }, c: { status: 'inconclusive' }, d: { status: 'falsified' }, e: { status: 'withdrawn' } };\n"
                "const idea = (id) => IDEAS[id];\n"
                "const standing = (x) => x.status === 'falsified' ? ['Failed', 'no'] : x.status === 'inconclusive' ? ['Not settled', 'dim'] : ['Testing', 'dim'];\n"
                "let CHORES = {}; const dcGroups = () => [], choresBy = () => CHORES, openAsks = (c) => c.thread || [];\n"
                + _cut(js, "const FOLD_KEY", "function detours") + r"""
NB = { cells: [
  { id: "a1", kind: "idea", idea: "a" }, { id: "a2", kind: "experiment", idea: "a", status: "done" }, { id: "a3", kind: "verdict", idea: "a" },
  { id: "a4", kind: "note", idea: "a" },
  { id: "b1", kind: "idea", idea: "b" },
  { id: "c1", kind: "idea", idea: "c" }, { id: "c2", kind: "task", idea: "c", status: "done", thread: [{ kind: "ask", to: "kobby" }] },
  { id: "d1", kind: "idea", idea: "d" }, { id: "d2", kind: "experiment", idea: "d", status: "running" },
  { id: "e1", kind: "idea", idea: "e" }, { id: "e2", kind: "task", idea: "e", status: "done", chore: true },
] };
CHORES = { 0: [NB.cells[10]] };
const out = {};
const ids = () => [...detours().keys()].sort();
out.on = ids();
ui.held.add("e1"); out.held = ids(); ui.held.clear();
ui.drafts = [{ after: "a2" }]; out.draft = ids(); ui.drafts = [{ data: { replaces: "a2" } }]; out.version = ids(); ui.drafts = [];
store.bm_fold_detours = "off"; out.off = ids();
console.log(JSON.stringify(out));
""")
    assert got["on"] == ["a1", "a2", "a3", "e1"]          # b testing, c asks you, d still running, notes and chores apart
    assert got["held"] == ["a1", "a2", "a3"] and got["off"] == []
    assert got["draft"] == ["e1"] and got["version"] == ["e1"]        # a cell being written under stays open
    assert "if (dt) { ui.open.add(dt.key); draw(); }" in js and "Fold ideas that didn't hold" in js


def test_trace_lights_an_ideas_work_and_the_ideas_it_led_to_never_its_neighbours():
    """Its idea, tasks, runs and their variants, checks of its tasks, the ideas built on it with their work, notes on any
    of them; of the idea it came from, only that idea and its verdict. Asked for from a ⋯ menu, never on hover."""
    js, html = app_files()
    a = js.index("function traceSet(hid)")
    got = _node("let NB; const IDEAS = { h1: { from: 'h0' }, h0: {}, h2: { from: 'h1' }, h9: {} }; const idea = (id) => IDEAS[id];\n"
                + js[a:js.index("\n}\n", a) + 3] + r"""
NB = { runs: { tree: [
  { kind: "idea", idea: "h1", cell: "h1", children: [
    { kind: "task", task: 4, cell: "t4", children: [{ kind: "run", cell: "ex_a", versions: [{ cell: "ex_a1" }], children: [{ kind: "run", cell: "ex_v", children: [] }] }] },
    { kind: "idea", idea: "h2", cell: "h2", children: [] }] },
  { kind: "idea", idea: "h9", cell: "h9", children: [{ kind: "run", cell: "ex_z", children: [] }] }] },
  cells: [
    { id: "h0", kind: "idea", idea: "h0" }, { id: "t0", kind: "task", task: 1, idea: "h0" }, { id: "v_h0", kind: "verdict", idea: "h0" },
    { id: "h1", kind: "idea", idea: "h1" }, { id: "t4", kind: "task", task: 4, idea: "h1" }, { id: "k5", kind: "check", of: 4 },
    { id: "v_h1", kind: "verdict", idea: "h1" }, { id: "n1", kind: "note", about: "ex_v" },
    { id: "h2", kind: "idea", idea: "h2" }, { id: "t6", kind: "task", task: 6, idea: "h2" },
    { id: "h9", kind: "idea", idea: "h9" }, { id: "ex_z", kind: "experiment", idea: "h9" }, { id: "n2", kind: "note", about: "ex_z" }] };
console.log(JSON.stringify([...traceSet("h1")].sort()));
""")
    assert got == sorted(["h1", "t4", "ex_a", "ex_a1", "ex_v", "h2", "v_h1", "t6", "k5", "n1", "h0", "v_h0"])
    assert 'label: "Trace", run' in js and "mouseover" not in js[a:a + 4000] and ".cell.faded:hover" in html


def test_a_quote_opens_where_it_says_it():
    js, html = app_files()
    assert "api(\"GET\", `/tasks/${task}/claims`)" in js and '"In source"' in js
    assert "(k.kind === \"source\" || k.kind === \"run\") && k.quote" in js          # quotes from a run's output show too
    assert ".excerpt mark" in html


def css_rule(html, selector):
    """The declarations of the rule whose selector list is exactly `selector`, as {property: value}."""
    m = re.search(r"(?m)^" + re.escape(selector) + r" \{([^}]*)\}", html)
    assert m, selector
    return {k.strip(): v.strip() for k, v in (d.split(":", 1) for d in m.group(1).split(";") if ":" in d)}


def test_color_hierarchy_keeps_content_above_attribution_and_structure():
    """Another's words read in full ink, who said them a step back (--ink2), and the structure stays quiet (--ink3): cell
    numbers, waiting times, the chore fold line and an empty box's placeholder. Your own face stays solid ink, a face's
    ring stays the --ink2 line, and Send goes quiet only while the Waits on you line shows its own blue press."""
    _, html = app_files()
    color = lambda sel: css_rule(html, sel)["color"]
    assert color(".say.other .intent") == "var(--ink)"
    assert color(".say.handed > .sayline .intent") == "var(--ink)"                     # your words to an agent, in full ink
    assert color(".sayline") == "var(--ink2)"                       # the lead's own line on what it did stays grey
    assert color(".say.other .sayby") == "var(--ink2)"
    assert css_rule(html, ".say.handed > .outcome > .sayby")["color"] == "var(--ink2)"
    for sel in (".choreline", "time.since", ".askta::placeholder"):
        assert color(sel) == "var(--ink3)", sel
    gut = css_rule(html, ".gut")
    assert gut["color"] == "var(--ink3)" and "13.5px" in gut["font"]
    assert color(".askform.waiting .askta::placeholder") == "var(--ink2)"     # on the wash --ink3 falls under 4.5:1
    # a face in a cell: only the letter steps back, never your own, and never the ring
    face = css_rule(html, ".sayline .av:not(.me), .say.handed > .outcome > .av:not(.me)")
    assert face == {"color": "var(--ink2)"}, face
    assert css_rule(html, ".av")["box-shadow"] == "inset 0 0 0 1.5px var(--ink2)"
    states = ".sayline .av.busy, .sayline .av.need, .sayline .av.stuck, .sayline .av.pause,\n.say.handed > .outcome > .av.busy, .say.handed > .outcome > .av.need, .say.handed > .outcome > .av.stuck, .say.handed > .outcome > .av.pause"
    assert css_rule(html, states)["box-shadow"] == "none"
    held = css_rule(html, ".outcome:has(.heldup)")
    assert "15px" in held["font"] and "var(--sans)" in held["font"]
    quiet = re.search(r"(?m)^(\.askform[^{]*\.askrow \.btn\.primary) \{", html).group(1)
    assert ":not(.waiting)" in quiet and ":not(:has(.askhead .askreply, .askhead .askclosed))" in quiet
    assert ".lvneed:not([hidden]) .lvacts .btn.primary:not([hidden]))" in quiet and ":has(.askta:placeholder-shown)" in quiet


def test_every_grey_text_reads_at_4_5_to_1_on_every_ground_in_both_themes():
    """--ink and --ink2 read at 4.5:1 or more on every ground text sits on (the page, a code cell, a hovered row, the blue
    wash, a pressed --line2 button); --ink3 on the page, a code cell and a hovered row, never on the wash. Both dark
    copies (the system's and the chosen theme) say the same."""
    _, html = app_files()

    def lum(h):
        v = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        v = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in v]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]

    def ratio(a, b):
        hi, lo = sorted((lum(a), lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    def block(start):
        body = html[html.index(start) + len(start):]
        return dict(re.findall(r"--([a-z0-9-]+): (#[0-9A-Fa-f]{6})", body[:body.index("}")]))

    light, system_dark, dark = block(":root {"), block(':root:not([data-theme="light"]) {'), block(':root[data-theme="dark"] {')
    assert system_dark == dark, {k: (system_dark.get(k), dark.get(k)) for k in set(system_dark) | set(dark) if system_dark.get(k) != dark.get(k)}
    for theme in (light, system_dark, dark):
        for ink, grounds in (("ink", ("bg", "code", "hover", "wash", "line2")), ("ink2", ("bg", "code", "hover", "wash", "line2")),
                             ("ink3", ("bg", "code", "hover"))):
            for ground in grounds:
                r = ratio(theme[ink], theme[ground])
                assert r >= 4.5, (ink, theme[ink], ground, theme[ground], round(r, 2))
        assert ratio(theme["ink2"], theme["bg"]) >= 3, "a face's ring is a graphic: 3:1 at least"
    # --ink3 is never put on the wash: the one wash box with a placeholder, the answer box, takes --ink2
    assert "--ink3" not in "".join(re.findall(r"(?m)^\.askform\.waiting[^{]*\{[^}]*\}", html))


def test_turning_the_read_only_link_on_or_off_shows_it_without_reading_the_notebook_again():
    """POST /labs/{id}/share answers with the link: the sheet shows it from that answer and sets the notebook's one flag,
    and reads neither the whole notebook nor the link again (Dec 21: on a big notebook each press waited 5 to 7 s on a
    whole read before the link showed). Opening the sheet on a shared notebook still asks for its link."""
    js, _ = app_files()
    share = js[js.index("function shareSheet"):js.index("function stepsSheet")]
    assert "await refresh" not in share and "refresh(true)" not in share      # nothing waits on a whole read
    assert "NB.lab.shared = on; paint(url); refresh(); }" in share             # one more read after any already on its way
    assert 'const x = await api("POST", `/labs/${enc(id)}/share`); turned(id, true, x && x.url);' in share
    assert 'await api("DELETE", `/labs/${enc(id)}/share`); turned(id, false);' in share
    assert "NB.lab.shared = on; paint(url);" in share and "let url = known || null;" in share
    assert 'if (!url) try { url = (await api("GET", `/labs/${enc(LAB)}/share`)).url; } catch {}' in share
