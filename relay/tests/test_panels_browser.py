"""Every side panel, menu and sheet opens, and a file opens in the viewer, without a script error, in Chrome, against a hub served here. A panel that
throws (a helper that was never defined) leaves its tab dead while every check on the script's text passes: these press each one."""
import re
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
MENUS = ("File", "Edit", "View", "Insert", "Runtime", "Agents", "Help")


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=True,            # its files are read, as on the hub, so they open
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)       # and a run runs here, so an idea gets its verdict
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    codex = c.post("/agents", headers=H(kob), json={"handle": "my-codex"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Panels", "question": "Do the panels open?", "members": [{"handle": "my-codex", "role": "lead"}]}).json()["id"]
    t = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": "Check the counts"}).json()["task"]["id"]
    assert c.post(f"/tasks/{t}/start", headers=H(codex)).status_code == 200      # an agent at work: what it's doing, and for how long, is drawn
    for name, text in (("notes.md", "# Notes\n\nLayer 9 **hurt least**."), ("scores.csv", "layer,score\n9,31\n"), ("plan.txt", "Plan it.")):
        assert c.post(f"/labs/{lab}/files", headers=H(kob), json={"name": name, "text": text}).status_code == 200
    for _ in range(100):
        if all(f["status"] == "ready" for f in c.get(f"/labs/{lab}/files", headers=H(kob)).json()["files"]):
            break
        time.sleep(0.05)
    from relay.tests.test_notebook import metric_code
    thread = c.get(f"/labs/{lab}", headers=H(kob)).json()["thread"]
    c.post("/cloud/key", headers=H(kob), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{lab}", headers=H(kob), json={"runtime": "cloud"})
    hy = c.post(f"/labs/{lab}/hypotheses", headers=H(kob), json={"text": "Annealing lowers ECE", "metric": "ece", "arm": "anneal",
                                                                 "baseline": "smooth", "higher": False, "seeds": 3}).json()
    x = c.post("/experiments", headers=H(kob), json={"thread": thread, "title": "Anneal", "minutes": 2, "hypothesis": hy["id"],
                                                     "code": metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151])}).json()
    c.post(f"/experiments/{x['id']}/approve", headers=H(kob), json={})
    for _ in range(400):
        if c.get(f"/experiments/{x['id']}", headers=H(kob)).json()["status"] == "done":
            break
        time.sleep(0.05)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "the hub didn't start"
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):        # only a machine without Chrome skips; any other launch failure fails
                    raise
                pytest.skip(f"no Chrome: {e}")
            yield b, port, kob, lab
            b.close()
    finally:
        server.should_exit = True
        thread.join(10)


def _open(b, port, kob, lab, width):
    pg = b.new_page(viewport={"width": width, "height": 900})
    pg.set_default_timeout(20000)                   # a full suite runs beside it
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    # the notebook itself, not the "Opening notebook…" screen: that draws the same menu bar, and a menu opened from it
    # closes when the notebook comes in and draws the bar again
    pg.wait_for_selector("#nb section.cell[data-cell]")
    return pg, errors


def test_every_side_panel_opens_without_a_script_error(served):
    b, port, kob, lab = served
    pg, errors = _open(b, port, kob, lab, 1440)          # the rail; a phone opens the same panels from its menu
    pg.wait_for_selector('[data-k="side-files"]')
    for tab in ("side-files", "side-find", "side-toc", "side-files"):
        pg.click(f'[data-k="{tab}"]')
        pg.wait_for_selector(f'[data-k="{tab}"][aria-pressed="true"]')
        assert not errors, (tab, errors)
    for menu, label in (("View", "Runs"), ("File", "Activity")):  # the side panels the menus open
        pg.click(f'[data-k="m-{menu}"]')
        pg.locator(".menu[role=menu] button").filter(has=pg.locator(".ml > span:last-child", has_text=re.compile(f"^{label}$"))).click(no_wait_after=True)
        pg.wait_for_selector('[data-k="side-toc"][aria-pressed="false"]')
        pg.wait_for_timeout(300)
        assert not errors, (label, errors)
    pg.wait_for_selector(".panel h2 >> text=Activity")
    said = pg.text_content('[data-k^="vplain-"]')                 # the verdict, in one sentence, from the locked test
    assert "anneal scored" in said and "lower is better" in said and "over 3 seeds each" in said and "p = " in said, said
    pg.click('[data-k="side-files"]')
    pg.click(".fitem button.f >> text=notes.md")              # a file opens in the viewer, drawn: markdown, then a table
    pg.wait_for_selector("#viewer strong >> text=hurt least")
    pg.fill("#files-filter", "sc")
    pg.click(".fitem button.f >> text=scores.csv")
    pg.wait_for_selector("#viewer td >> text=31")
    assert not errors, errors
    pg.close()


def test_every_menu_and_sheet_opens_without_a_script_error(served):
    b, port, kob, lab = served
    pg, errors = _open(b, port, kob, lab, 1440)
    pg.wait_for_selector('[data-k="m-File"]')
    for m in MENUS:                                           # each menu bar menu opens and closes
        pg.click(f'[data-k="m-{m}"]')
        pg.wait_for_selector(".menu[role=menu]")
        pg.keyboard.press("Escape")
        pg.wait_for_selector(".menu[role=menu]", state="detached")
        assert not errors, (m, errors)
    pg.click('[data-k="people"]')                             # the faces: who's doing what, Tell opens a line to one agent
    pg.wait_for_selector('[data-k="agent-pulse"]')
    pg.wait_for_timeout(300)
    assert not errors, errors
    box = pg.locator('[data-k="agent-pulse"]').bounding_box()                # on the screen, not drawn below it
    assert box and 0 <= box["y"] and box["y"] + box["height"] <= 900 and box["height"] > 100, box
    pg.click('[data-k="pulse-tell-my-codex"]')
    pg.wait_for_selector('[data-k="pulse-in-my-codex"]')
    pg.keyboard.press("Escape")
    pg.wait_for_selector('[data-k="agent-pulse"]', state="detached")
    assert not errors, errors
    pg.keyboard.press("Control+k")                            # the command palette: open, search, close
    pg.wait_for_selector("#cmdq")
    for q in ("notes", "run", "idea", "step", "share", ""):
        pg.fill("#cmdq", q)
        pg.wait_for_timeout(150)
        assert not errors, (q, errors)
    pg.keyboard.press("Tab")                                  # Tab steps through its filters: Files, then Runs
    pg.wait_for_selector('[data-k="cmd-scope-files"][aria-selected="true"]')
    pg.wait_for_selector("#cmdlist >> text=notes.md")
    pg.keyboard.press("Tab")
    pg.wait_for_selector('[data-k="cmd-scope-runs"][aria-selected="true"]')
    assert not errors, errors
    pg.keyboard.press("Escape")
    pg.wait_for_selector("#cmdq", state="detached")
    pg.locator("body").focus()
    pg.keyboard.press("?")                                    # the shortcuts sheet
    pg.wait_for_selector("dialog[open]")
    pg.keyboard.press("Escape")
    pg.wait_for_selector("dialog[open]", state="detached")
    assert not errors, errors
    pg.goto(f"http://127.0.0.1:{port}/app#new")               # a new notebook
    pg.wait_for_timeout(500)
    pg.goto(f"http://127.0.0.1:{port}/app")                   # the notebooks list
    pg.wait_for_timeout(500)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")           # and the Notebooks sheet, from the File menu
    pg.wait_for_selector('[data-k="m-File"]')
    for _ in range(4):                                         # a live redraw under load can take the menu away mid-click
        if not pg.locator(".menu[role=menu]").count():
            pg.click('[data-k="m-File"]')
        try:
            pg.locator(".menu[role=menu] button").filter(has=pg.locator(".ml > span:last-child", has_text=re.compile("^Open…$"))).click(no_wait_after=True, timeout=5000)
            break
        except Exception:
            pg.keyboard.press("Escape")
    pg.wait_for_selector('[data-k="notebooks-desk"] .desk-row')
    pg.keyboard.press("Escape")
    assert not errors, errors
    pg.wait_for_selector("dialog[open]", state="detached")
    for _ in range(4):                                         # File > Start a subnotebook…: it opens the new notebook
        if not pg.locator(".menu[role=menu]").count():
            pg.click('[data-k="m-File"]')
        try:
            pg.locator(".menu[role=menu] button").filter(has=pg.locator(".ml > span:last-child", has_text=re.compile("^Start a subnotebook…$"))).click(no_wait_after=True, timeout=5000)
            break
        except Exception:
            pg.keyboard.press("Escape")
    pg.wait_for_selector('[data-k="sub-question"]')
    pg.fill('[data-k="sub-question"]', "Does the edit make it a better agent?")
    pg.click('dialog[open] button[type="submit"]', no_wait_after=True)
    pg.wait_for_selector('[data-k="parent-crumb"]')
    assert lab not in pg.url, pg.url
    assert not errors, errors
    pg.close()
    pg, errors = _open(b, port, kob, lab, 390)                # a phone: the dock opens each panel as a sheet, then its one menu
    pg.wait_for_selector('[data-k="phone-dock"]')
    for d in ("ph-toc", "ph-files", "ph-find", "ph-find"):
        pg.click(f'[data-k="{d}"]')
        pg.wait_for_timeout(200)
        assert not errors, (d, errors)
    pg.wait_for_selector('[data-k="phone-menu"]')
    pg.click('[data-k="phone-menu"]')
    pg.wait_for_selector(".menu[role=menu]")
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(300)
    assert not errors, errors
    pg.close()
