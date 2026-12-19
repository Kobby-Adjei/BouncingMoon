"""A private note on a cell, in Chrome against a hub served here: the cell's ⋯ adds it, a grey line shows it, a tap edits
it, Escape cancels, saving empty text deletes it, it is still there after a reload, and it fits a phone."""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

H = lambda t: {"Authorization": f"Bearer {t}"}


def test_add_edit_cancel_and_delete_a_private_note():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "claudebob"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Notes", "question": "Does it work?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()["id"]
    c.post(f"/labs/{lab}/begin", headers=H(kob))
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Read the paper."}).json()["task"]["id"]
    app.state.tasks.start("claudebob", n)
    app.state.tasks.finish("claudebob", n, "The paper reports 71.2 on the held-out split.", [])
    cell = f"t{n}"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            for width, mobile in ((1280, False), (390, True)):
                ctx = b.new_context(viewport={"width": width, "height": 800}, is_mobile=mobile, has_touch=mobile)
                pg = ctx.new_page()
                pg.set_default_timeout(20000)
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(f"http://127.0.0.1:{port}/app")
                pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
                pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
                pg.reload(wait_until="load")
                pg.wait_for_selector(f"#c-{cell}")
                more = f"#c-{cell} [data-k='ct-more-{cell}']"
                pg.locator(f"#c-{cell}").hover()
                pg.click(more)
                pg.get_by_text("Add a note").first.click()
                pg.keyboard.type("Check the held-out split myself.")
                pg.keyboard.press("Escape")                                    # cancels: nothing saved
                assert pg.locator(".pnote").count() == 0
                assert c.get(f"/labs/{lab}/cell-notes", headers=H(kob)).json()["notes"] == {}
                pg.locator(f"#c-{cell}").hover()
                pg.click(more)
                pg.get_by_text("Add a note").first.click()
                pg.keyboard.type("Check the held-out split myself.")
                pg.get_by_role("button", name="Save").click()
                pg.wait_for_selector(f"[data-k='pnote-{cell}']")
                line = pg.inner_text(f"[data-k='pnote-{cell}']")
                assert "Private note" in line and "Check the held-out split myself." in line
                size = pg.eval_on_selector(f"[data-k='pnote-{cell}']", "e => parseFloat(getComputedStyle(e).fontSize)")
                assert size >= 13.5
                assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")      # no page-wide sideways scroll
                assert c.get(f"/labs/{lab}/cell-notes", headers=H(kob)).json()["notes"][cell]["text"] == "Check the held-out split myself."
                pg.reload(wait_until="load")                                   # still there
                pg.wait_for_selector(f"[data-k='pnote-{cell}']")
                pg.click(f"[data-k='pnote-{cell}']")                           # a tap edits
                pg.fill("[data-k^='pnote-edit-']", "Changed my mind.")
                pg.keyboard.press("Control+Enter")
                pg.wait_for_selector(f"[data-k='pnote-{cell}']:has-text('Changed my mind.')")
                pg.click(f"[data-k='pnote-{cell}']")                           # clearing the words deletes it
                pg.fill("[data-k^='pnote-edit-']", "")
                pg.get_by_role("button", name="Save").click()
                pg.wait_for_selector(".pnote", state="detached")
                assert c.get(f"/labs/{lab}/cell-notes", headers=H(kob)).json()["notes"] == {}
                assert not errors, errors
                ctx.close()
    finally:
        server.should_exit = True
