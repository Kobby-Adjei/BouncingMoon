"""What you press says so beside it, while it sends and once it's done, and never only at the top of the page where nobody
looks: approving a run from Needs you, in Chrome, against a hub served here, with the hub slowed so the wait shows."""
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


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=True,
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "my-codex"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Flows", "question": "Does a press say so?", "members": [{"handle": "my-codex", "role": "lead"}]}).json()["id"]
    thread = c.get(f"/labs/{lab}", headers=H(kob)).json()["thread"]
    c.post("/cloud/key", headers=H(kob), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{lab}", headers=H(kob), json={"runtime": "cloud"})
    for title in ("First run", "Second run"):              # two runs wait for the person's OK
        assert c.post("/experiments", headers=H(kob), json={"thread": thread, "title": title, "minutes": 2, "code": "print('METRIC x=1')"}).status_code == 200
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            yield b, port, kob, lab
            b.close()
    finally:
        server.should_exit = True
        t.join(10)


def test_approving_a_run_says_so_where_you_are_and_never_at_the_top(served):
    b, port, kob, lab = served
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    # every word that ever lands right under the menu bar is caught (the old fallback put it there, unseen)
    pg.evaluate("""() => { window.__top = []; new MutationObserver(() => { const m = document.querySelector('.menubar + .donemark');
      if (m) window.__top.push(m.textContent); }).observe(document.body, { childList: true, subtree: true }); }""")
    pg.route("**/experiments/*/approve", lambda r: (time.sleep(1.2), r.continue_()))       # a slow hub: the wait has to show
    first = pg.locator('[data-k^="next-approve"]').first
    first.wait_for()
    first.click()
    pg.click('dialog[open] .sacts button.primary, dialog[open] button:has-text("Approve run")')
    pg.wait_for_selector("dialog[open] >> text=Approving…")                       # the sheet says it's sending
    pg.locator("dialog[open]").wait_for(state="detached")
    mark = pg.locator("#c-next .ndone").first                                     # then its row says so, in its own place, in sight
    mark.wait_for()
    assert "Approved, queued to run" in mark.text_content()
    assert not pg.locator(".marks .donemark").count()                             # said once: no second ✓ floating over the bar
    box = mark.bounding_box()
    assert box and 0 <= box["y"] <= 900 - box["height"] and 0 <= box["x"] <= 1440, box
    # the other run's row is its own: its button was never handed the first one's Sending…
    sync_api.expect(pg.locator('[data-k^="next-approve"]')).to_have_count(1)
    assert "Sending" not in pg.locator('[data-k^="next-approve"]').first.text_content()
    assert pg.evaluate("window.__top") == [], pg.evaluate("window.__top")
    assert not errors, errors
    pg.close()


def test_done_never_falls_back_to_the_top_of_the_page():
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "web" / "app.js").read_text()
    body = js[js.index("function done(where, text, whole)"):js.index("// A menu under the button that opened it")]
    assert ".menubar" not in body                                                 # the word nobody saw, under the menu bar
    assert 'class: "marks"' in body and "follow" in body                          # it floats beside what was pressed, redraws or not
    assert "pressFrom = btn" in js and "e && e.currentTarget || pressFrom" in js  # a menu item's press locks the button that opened it
    assert "readWaiters.push({ seq, r })" in js and "takeWaiters(seq)" in js                # a press waits for the read that has its answer
