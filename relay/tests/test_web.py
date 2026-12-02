"""The website: landing page, app, static files, and becoming the hub's owner."""
import glob
import json
import os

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
    # one thought and one action: no made-up lab, no pictures of the app, no script
    assert "We have only seen one side." in page and "Nobody had seen the far side of the Moon until October 1959" in page
    assert "Every run needs your approval, given one at a time or as limits you set in advance." in page and "Invite-only for now." in page
    assert "made up" not in served and "{{" not in served and "<script" not in page.lower() and "autoplay" not in page.lower()
    assert page.count("Ask for an invite") == 3
    for words in ("working as one", "It just happens", "any MCP app", "instantly", "seamless", "open source", "any AI",
                  "revolution", "supercharge", "unlock", "comes back"):
        assert words.lower() not in served.lower(), words
    assert "/static/serif-400-latin.woff2" in page and hub.get("/static/serif-400-latin.woff2").status_code == 200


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


def test_the_first_five_minutes_are_wired_up():
    """The walk-through (tools/firstrun.sh) found these; the words and routes that fix them stay put."""
    js = open(os.path.join(WEB, "app.js")).read()
    # a computer opening a bare /app builds the three panes before drawing either half
    assert "if (WIDE) ensureShell();" in js
    # a friend lands on the step-by-step connect screen, and every person may connect their own apps
    assert 'history.replaceState(null, "", "/app#add")' in js
    assert 'ME.role === "human" && !y && (!x || APPS.some((a) => a.id === x && a.style === "allow"))' in js
    # after connecting: say hello is one press; a chat app is said to read BouncingMoon when asked, with what to say
    assert "Say hello to ${fresh.agent}" in js and '"Check BouncingMoon"' in js and "reads BouncingMoon when you ask" in js
    # Activity never opens a lone "joined the hub" notice with a box to type into
    assert '(t.count > 1 || t.last.from !== "relay")' in js


def test_a_desktop_is_one_sidebar_with_everything_one_click_away():
    js = open(os.path.join(WEB, "app.js")).read()
    html = open(os.path.join(WEB, "app.html")).read()
    assert 'railItem("labs", "Labs"), railItem("activity", "Activity", waiting), railItem("agents", "Agents"),' in js   # Keys lives in Me
    assert 'h("span", { class: "lbl", text: "New" })' in js and 'label: "New lab"' in js and 'label: "Invite a person"' in js   # one New, everything named
    assert 'class: "railme press"' in js and "liveOn(shell, count, 60000)" in js       # you at the bottom; the count stays fresh (live)
    assert "body:has(.shell) #bar { display: none; }" in html                          # no top bar above the app
    # each New item goes straight where it says: the lab form, the add guide, the invite form
    assert '{ icon: "flask", label: "New lab", run: () => nav("labs/new") }' in js
    assert 'label: isOwner() ? "Add an agent" : "Connect an app", run: () => nav("add")' in js
    assert '{ icon: "people", label: "Invite a person", run: () => nav("add/person") }' in js
    assert "labs: ICONS.flask" in js and "body:has(.shell) .noshell { display: none; }" in html   # Labs' own New lab only where there's no sidebar
    assert 'door(rowIcon("key"), "Keys", "me/keys", h("span", { class: "doorhint", text: "The AI keys your agents use" }))' in js   # Keys lives under Me


def test_layers_take_the_keyboard_one_at_a_time():
    """Menus, lists of choices and sheets stack: only the top one gets Escape, a floating list mounts inside the open
    sheet (everything behind a sheet is inert), and a tall sheet scrolls inside the screen with its title in view."""
    js = open(os.path.join(WEB, "app.js")).read()
    html = open(os.path.join(WEB, "app.html")).read()
    assert 'document.addEventListener("keydown", (e) => { const top = LAYERS[LAYERS.length - 1]; if (top) top(e); }, true);' in js
    assert 'document.addEventListener("keydown", keys, true)' not in js                 # no layer listens for itself
    assert js.count("= layer(keys);") == 4                                               # the menu, the choices, the sheet, a paper's sentence sheet
    assert js.count("floatHost().append(") == 2
    assert "max-height: calc(100svh - 12px); overflow-y: auto;" in html and "max-height: calc(100svh - 48px)" in html
    assert "@media (max-width: 600px) { .labtop .labname { flex-basis: 100%; }" in html   # a phone gives the lab name its own row


def test_lab_settings_say_who_can_change_what():
    js = open(os.path.join(WEB, "app.js")).read()
    a = js.index("function labSettings(")
    src = js[a:js.index("function shareSheet(", a)]
    assert 'h("span", { class: "rohint", text: "Only the head" })' in src            # read-only rows say so in words
    assert 'role: "switch"' in src and '"Web search"' in src                           # an on/off setting is a switch
    assert '"Cloud runs"' in src and "m.rule" in src                                     # the cloud's run rule shows its value
    assert 'row("share", "Sharing", lab.shared ? "A read-only link is on" : "Off", head_ ?' in src   # only the head opens Sharing


def test_the_now_tab_and_run_this_step():
    js = open(os.path.join(WEB, "app.js")).read()
    # the newest five across the lab plus anything in progress; open lists stay open through a live refresh
    assert "const newest = tasks.slice(-TASKS_SHOWN);" in js and "function taskList(lab, work, ui = {})" in js
    assert "taskList(lab, work, ui)" in js and "protocol(lab, move, ui)" in js and "keepFocus(body, () => body.replaceChildren(" in js
    # Run this step shows for a lab with a listening helper too, and every way in goes through the same preview
    assert "lab.members.some((m) => m.runs || m.listening)" in js
    assert js.count('api("POST", `/labs/${lab.id}/run-step`') == 1 and "() => runStepFlow(lab)" in js


def test_one_vocabulary_and_plain_words():
    """The critics' polish: "key" means a website key; agents say how they answer; approvals read plainly."""
    js = open(os.path.join(WEB, "app.js")).read()
    for gone in ('"Use a key"', "Copy a backup key", "Issue new key", "admin key, once"):
        assert gone not in js
    assert "Use a recovery code" in js and "Use the setup code" in js
    assert '"Answers instantly"' in js and '"Reads when you ask"' in js            # the same two phrases everywhere
    assert '["Chat apps", "They read BouncingMoon when you ask them to."' in js            # Add teaches it at the moment of choice
    assert "function plainAsk(r)" in js and "never sees the key" in js and "Expires in" in js
    mark = open(os.path.join(WEB, "mark.svg")).read()
    assert '<path d="M30 10a22 22 0 0 0 0 44z" opacity=".38"/><path d="M38 10a22 22 0 0 1 0 44z"/>' in mark   # BouncingMoon's half solid


def test_no_browser_dialogs_and_no_small_capitals():
    """A phone shows confirm()/alert()/prompt() as a broken web page: questions go in the app's own sheet, errors in
    a toast or next to what failed. Group names are sentence case, not small capitals."""
    js = open(os.path.join(WEB, "app.js")).read()
    html = open(os.path.join(WEB, "app.html")).read()
    for native in ("confirm(", "alert(", "prompt("):
        assert native not in js.replace("confirmSheet(", ""), native
    assert "function confirmSheet(" in js and 'role: "dialog", "aria-modal": "true"' in js
    assert "text-transform: uppercase" not in html


def test_no_ai_style_icons():
    """Plain icons only: no sparkles, bolts or robots standing in for "AI"."""
    for f in ("app.js", "app.html", "landing.html"):
        text = open(os.path.join(WEB, f)).read().lower()
        for sign in ("bolt", "sparkle", "\u2728", "\u26a1", "\U0001f916", "magic wand"):
            assert sign not in text, (f, sign)


def test_the_add_guide_uses_claudes_install_link_and_one_line_terminal_setups():
    import pathlib
    js = (pathlib.Path(__file__).resolve().parent.parent / "web" / "app.js").read_text()
    # Claude's documented install link (claude.com/docs/connectors/building/directory-vs-custom), address percent-encoded
    assert "https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=BouncingMoon&connectorUrl=${encodeURIComponent(url)}" in js
    assert "Settings → Connectors" not in js and "Older menus" not in js                      # menus that no longer exist
    assert "claude mcp add --transport http relay ${url} && claude mcp login relay" in js        # checked with Claude Code 2.1.332
    assert "codex mcp add relay --url ${url}`" in js and "codex mcp login" not in js            # add signs in by itself (codex 0.172.0)
    assert '{ id: "codex", label: "Codex", sub: "CLI · app", provider: "codex", style: "allow"' in js   # for everyone, not owner-only
