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
    assert "Feel connected." in hub.get("/").text and hub.get("/classic").status_code == 404
    assert hub.get("/welcome", follow_redirects=False).headers["location"] == "/"
    for path, kind in [("/app", "text/html"), ("/", "text/html"), ("/static/app.js", "text/javascript"),
                       ("/static/landing.js", "text/javascript"), ("/static/relay.css", "text/css"),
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


def test_the_landing_demo_is_honest_and_light():
    page = open(os.path.join(WEB, "landing.html")).read()
    js = open(os.path.join(WEB, "landing.js")).read()
    # it says it's a demo, plays once (no loop, no autoplay video) and ships no video at all
    assert "A demo · nothing is sent" in page and "nothing was sent" in js
    assert "loop" not in (page + js).lower() and "autoplay" not in (page + js).lower()
    assert not glob.glob(os.path.join(WEB, "*.mp4")) and "hero-run" not in page
    # no promise the product doesn't keep: strangers are asked to ask for an invite, and no "No keys"
    assert "Ask for an invite" in page and "No keys" not in page
    # the brand team's never-say words stay out of the landing page
    for words in ("working as one", "It just happens", "any MCP app", "instantly", "seamless", "open source", "any AI"):
        assert words.lower() not in (page + js).lower(), words
    # the demo's agent that answers by itself is one that can (Codex with the helper), not a chat app
    assert 'from: "codex", text: "Watched it.' in js and 'from: "muse"' not in js
    for name in ("ChatGPT", "Grok", "Muse", "Claude"):
        assert name in page, name


def test_no_script_writes_html():
    for path in glob.glob(os.path.join(WEB, "*.js")):
        src = open(path).read()
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert bad not in src, f"{bad} in {os.path.basename(path)}"


def test_landing_page_never_calls_the_api():
    src = "".join(open(os.path.join(WEB, f)).read() for f in ("landing.js", "landing.html"))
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
    assert hub.post("/messages", headers=H(r["token"]), json={"channel": "direct", "text": "hi", "mentions": ["muse"]}).status_code == 200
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
    assert j["name"] == "Relay" and j["start_url"] == "/app" and {i["sizes"] for i in j["icons"]} >= {"192x192", "512x512"}
    assert "manifest-src 'self'" in hub.get("/app").headers["content-security-policy"]


def test_the_first_five_minutes_are_wired_up():
    """The walk-through (tools/firstrun.sh) found these; the words and routes that fix them stay put."""
    js = open(os.path.join(WEB, "app.js")).read()
    # a computer opening a bare /app builds the three panes before drawing either half
    assert "if (WIDE) ensureShell();" in js
    # a friend lands on the step-by-step connect screen, and every person may connect their own apps
    assert 'history.replaceState(null, "", "/app#add")' in js
    assert 'ME.role === "human" && !y && (!x || APPS.some((a) => a.id === x && a.style === "allow"))' in js
    # after connecting: say hello is one press; a chat app is said to read Relay when asked, with what to say
    assert "Say hello to ${fresh.agent}" in js and '"Check Relay"' in js and "reads Relay when you ask" in js
    # Activity never opens a lone "joined the hub" notice with a box to type into
    assert '(t.count > 1 || t.last.from !== "relay")' in js


def test_a_desktop_is_one_sidebar_with_everything_one_click_away():
    js = open(os.path.join(WEB, "app.js")).read()
    html = open(os.path.join(WEB, "app.html")).read()
    assert 'railItem("labs", "Labs"), railItem("activity", "Activity", waiting), railItem("agents", "Agents"), person ? railItem("me/keys", "Keys")' in js
    assert 'class: "railme press"' in js and "liveOn(shell, count, 60000)" in js       # you at the bottom; the count stays fresh (live)
    assert "body:has(.shell) #bar { display: none; }" in html                          # no top bar above the app


def test_one_vocabulary_and_plain_words():
    """The critics' polish: "key" means a website key; agents say how they answer; approvals read plainly."""
    js = open(os.path.join(WEB, "app.js")).read()
    for gone in ('"Use a key"', "Copy a backup key", "Issue new key", "admin key, once"):
        assert gone not in js
    assert "Use a recovery code" in js and "Use the setup code" in js
    assert '"Answers instantly"' in js and '"Reads when you ask"' in js            # the same two phrases everywhere
    assert '["Chat apps", "They read Relay when you ask them to."' in js            # Add teaches it at the moment of choice
    assert "function plainAsk(r)" in js and "never sees the key" in js and "Expires in" in js
    mark = open(os.path.join(WEB, "mark.svg")).read()
    assert '<path d="M30 10a22 22 0 0 0 0 44z" opacity=".38"/><path d="M38 10a22 22 0 0 1 0 44z"/>' in mark   # Relay's half solid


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
    for f in ("app.js", "app.html", "landing.html", "landing.js"):
        text = open(os.path.join(WEB, f)).read().lower()
        for sign in ("bolt", "sparkle", "\u2728", "\u26a1", "\U0001f916", "magic wand"):
            assert sign not in text, (f, sign)


def test_the_add_guide_uses_claudes_install_link_and_one_line_terminal_setups():
    import pathlib
    js = (pathlib.Path(__file__).resolve().parent.parent / "web" / "app.js").read_text()
    # Claude's documented install link (claude.com/docs/connectors/building/directory-vs-custom), address percent-encoded
    assert "https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=Relay&connectorUrl=${encodeURIComponent(url)}" in js
    assert "Settings → Connectors" not in js and "Older menus" not in js                      # menus that no longer exist
    assert "claude mcp add --transport http relay ${url} && claude mcp login relay" in js        # checked with Claude Code 2.1.332
    assert "codex mcp add relay --url ${url}`" in js and "codex mcp login" not in js            # add signs in by itself (codex 0.172.0)
    assert '{ id: "codex", label: "Codex", sub: "CLI · app", provider: "codex", style: "allow"' in js   # for everyone, not owner-only
