"""Every side panel opens without a script error, in Chrome, against a hub served here. A panel that throws (a helper
that was never defined) leaves its tab dead while every check on the script's text passes: this one presses each tab."""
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


def test_every_side_panel_opens_without_a_script_error():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "my-codex"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Panels", "question": "Do the panels open?", "members": [{"handle": "my-codex", "role": "lead"}]}).json()["id"]
    for name, text in (("notes.md", "# Notes\n\nLayer 9 **hurt least**."), ("scores.csv", "layer,score\n9,31\n"), ("plan.txt", "Plan it.")):
        assert c.post(f"/labs/{lab}/files", headers=H(kob), json={"name": name, "text": text}).status_code == 200
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        with sync_api.sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome")
            except Exception as e:                      # no Chrome on this machine
                pytest.skip(f"no Chrome: {e}")
            for w in (1440,):                           # the rail; a phone opens the same panels from its menu
                pg = b.new_page(viewport={"width": w, "height": 900})
                pg.set_default_timeout(10000)
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(f"http://127.0.0.1:{port}/app")
                pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
                pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
                pg.reload(wait_until="load")
                pg.wait_for_selector('[data-k="side-files"]')
                for tab in ("side-files", "side-find", "side-toc", "side-files"):
                    pg.click(f'[data-k="{tab}"]')
                    pg.wait_for_selector(f'[data-k="{tab}"][aria-pressed="true"]')
                    assert not errors, (tab, w, errors)
                pg.locator(".fitem button.f").first.click()     # the files are listed, and one opens in the viewer
                pg.wait_for_selector("#viewer")
                pg.fill("#files-filter", "sc")
                pg.wait_for_selector(".fitem button.f >> text=scores.csv")
                assert not errors, (w, errors)
                pg.close()
            b.close()
    finally:
        server.should_exit = True
