"""Autopilot's limits in Chrome, against a hub served here (Dec 22, lab_3e70b9fe9b, where the head pressed Approve on 13
runs in an hour):

- Runtime › Autopilot… shows the limits right under the switch, as plain numbers with the defaults filled in, and a
  change is saved and said; the sheet holds the page still;
- a run past a limit says in Needs you which limit, and its one button raises it just enough and starts the run.
"""
import os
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
SHOTS = os.environ.get("AP_SHOTS")       # a folder to keep screenshots in, when looking at it by hand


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
    c.put(f"/labs/{lab['id']}", headers=H(kob), json={"runtime": "cloud", "autopilot": True, "budget": 100})
    t = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claude", "what": "Train the baseline."}).json()["task"]["id"]
    first = c.post("/experiments", headers=H(bot), json={"thread": lab["thread"], "title": "Baseline CNN", "minutes": 45, "task": t,
                                                         "preset": "pytorch-gpu", "code": "print('cnn')"}).json()
    assert first["status"] == "approved"
    run = c.post("/experiments", headers=H(bot), json={"thread": lab["thread"], "title": "Train Mamba on 10 s clips", "minutes": 45, "task": t,
                                                       "preset": "pytorch-gpu", "code": "print('mamba')"}).json()
    assert run["status"] == "proposed"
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


def test_a_run_past_the_gpu_minutes_is_one_tap_away(served):
    b, port, s = served
    pg, errors = page(b, port, s)
    row = pg.wait_for_selector('#c-next [data-need="raise"]')
    assert "“Train Mamba on 10 s clips” needs 45 GPU minutes. Autopilot has 15 of its 60 a day left." in row.text_content()
    btn = pg.locator('#c-next [data-need="raise"] [data-main="1"]')
    assert btn.text_content() == "Raise GPU minutes to 90"
    assert pg.evaluate("parseFloat(getComputedStyle(document.querySelector('#c-next .ntext')).fontSize)") >= 13.5
    if SHOTS:
        pg.locator("#c-next").screenshot(path=f"{SHOTS}/needs-row-raise.png")
    btn.click()
    done = pg.wait_for_selector('#c-next .ndone')
    assert "Raised, it runs" in done.text_content()
    with s["app"].state.store.ro() as db:
        assert db.execute("SELECT status FROM experiments WHERE id=?", (s["run"],)).fetchone()[0] == "approved"
        assert db.execute("SELECT ap_gpu_day FROM labs WHERE id=?", (s["lab"],)).fetchone()[0] == 90
    assert errors == []


def test_the_limits_sit_under_the_switch_and_save(served):
    b, port, s = served
    pg, errors = page(b, port, s)
    pg.wait_for_selector('.cell')                                                                # the notebook is drawn: its menus are live
    pg.click('button:has-text("Runtime")')
    pg.click('[role="menuitem"]:has-text("Autopilot"):not([disabled])')
    sheet = pg.wait_for_selector('dialog[open] [data-k="autopilot"]')
    assert pg.evaluate("getComputedStyle(document.documentElement).overflow") == "hidden"        # the page holds still
    gpu, run = pg.locator('[data-k="ap-gpu_day"]'), pg.locator('[data-k="ap-run_max"]')
    assert gpu.input_value() == "90" and run.input_value() == "120"                             # raised a moment ago; the default
    assert not pg.locator('[data-k="ap-internet"]').is_checked()
    said = sheet.text_content()
    assert "GPU minutes a day" in said and "90 used in the last 24 hours" in said and "Longest run" in said and "Internet" in said
    if SHOTS:
        pg.screenshot(path=f"{SHOTS}/autopilot-limits.png")
    run.fill("180")
    run.press("Tab")
    pg.wait_for_function("() => document.querySelector('[data-k=\"ap-run_max\"]') && document.querySelector('[data-k=\"ap-run_max\"]').value === '180'")
    for _ in range(50):
        with s["app"].state.store.ro() as db:
            if db.execute("SELECT ap_run_max FROM labs WHERE id=?", (s["lab"],)).fetchone()[0] == 180:
                break
        time.sleep(0.1)
    with s["app"].state.store.ro() as db:
        assert db.execute("SELECT ap_run_max FROM labs WHERE id=?", (s["lab"],)).fetchone()[0] == 180
        assert db.execute("SELECT 1 FROM lab_events WHERE lab=? AND text LIKE 'kobby set autopilot''s limits: 90 GPU minutes a day, runs up to 3 h, no internet.'",
                          (s["lab"],)).fetchone()
    run.fill("abc")                                                                              # not a number: said, nothing saved
    run.press("Tab")
    assert "a whole number from 1 to 360" in pg.text_content('dialog[open] .err')
    pg.keyboard.press("Escape")
    assert errors == []
