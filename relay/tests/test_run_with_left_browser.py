"""Run with N min in Chrome, against a hub served here (Dec 23): a run asked for 60 cloud minutes with 58 left, Approve
refused it, and nothing offered a way out but asking its agent to propose it again. Now Needs you offers "Run with 58 min"
as the row's one button (the raise is in its menu), the Review run sheet says the same before the tap, and either one
starts it with a 58-minute limit."""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay import sandbox
from relay.hub import create_app

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False, cloud_box=sandbox.LocalBox)
    app.state.experiments.hub.on_cloud_run = lambda eid: None
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bot = c.post("/agents", headers=H(kob), json={"handle": "claude"}).json()["token"]
    c.post("/cloud/key", headers=H(kob), json={"token_id": "ak-1", "token_secret": "as-2"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Mamba on long audio", "question": "Does it hold on 10 s clips?",
                                                "members": [{"handle": "claude", "role": "lead"}]}).json()
    assert c.post(f"/labs/{lab['id']}/begin", headers=H(kob)).status_code == 200
    c.put(f"/labs/{lab['id']}", headers=H(kob), json={"runtime": "cloud", "cloud_limit": 58})
    t = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claude", "what": "Train the baseline."}).json()["task"]["id"]
    run = c.post("/experiments", headers=H(bot), json={"thread": lab["thread"], "title": "Train Mamba on 10 s clips", "minutes": 60,
                                                       "task": t, "code": "print('mamba')"}).json()
    assert run["status"] == "proposed" and run["cloud_minutes_left"] == 58, run
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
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
            yield b, port, {"kob": kob, "lab": lab["id"], "run": run["id"], "app": app}
            b.close()
    finally:
        server.should_exit = True
        th.join(10)


def page(b, port, s):
    pg = b.new_context(viewport={"width": 1440, "height": 900}, service_workers="block").new_page()
    pg.set_default_timeout(20000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", s["kob"])
    pg.goto(f"http://127.0.0.1:{port}/app#n/{s['lab']}")
    pg.reload(wait_until="load")
    return pg, errors


def test_the_review_sheet_says_it_runs_with_what_is_left_and_the_row_starts_it_in_one_tap(served):
    b, port, s = served
    pg, errors = page(b, port, s)
    row = pg.wait_for_selector('#c-next [data-need="cloud_limit"]')
    assert "“Train Mamba on 10 s clips” asks for 60 cloud minutes and the notebook has 58 left. Run it with 58 minutes, or raise the limit." in row.text_content()
    btn = pg.locator('#c-next [data-need="cloud_limit"] [data-main="1"]')
    assert btn.text_content() == "Run with 58 min"
    assert pg.evaluate("parseFloat(getComputedStyle(document.querySelector('#c-next [data-need=\"cloud_limit\"] .ntext')).fontSize)") >= 13.5
    pg.click('#c-next [data-need="approve"] [data-main="1"]')                  # Review run: the sheet says it before the tap
    sheet = pg.wait_for_selector("dialog[open]")
    said = sheet.text_content()
    assert "It asks for 60 minutes and the notebook has 58 cloud minutes left, so its time limit becomes 58 minutes." in said, said
    assert pg.locator('dialog[open] button:has-text("Run with 58 min")').count() == 1
    pg.click('dialog[open] button:has-text("Keep waiting")')
    with s["app"].state.store.ro() as db:
        assert db.execute("SELECT status FROM experiments WHERE id=?", (s["run"],)).fetchone()[0] == "proposed"
    btn.click()
    for _ in range(100):
        with s["app"].state.store.ro() as db:
            got = db.execute("SELECT status, minutes, asked_minutes FROM experiments WHERE id=?", (s["run"],)).fetchone()
        if got[0] == "approved":
            break
        time.sleep(0.1)
    assert tuple(got) == ("approved", 58, 60)
    # Polled from Python: a string wait_for_function needs eval, which the page's CSP refuses.
    for _ in range(100):
        if not pg.evaluate("() => !!document.querySelector('#c-next [data-need=\"cloud_limit\"]:not(.ndone)')"):
            break
        time.sleep(0.1)
    else:
        raise AssertionError("the cloud-limit row stayed open after Run with 58 min")
    assert errors == []
