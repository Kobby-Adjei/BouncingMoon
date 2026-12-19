"""Each row in Needs you carries a small grey time, since when it has waited ("4 min", "2 h", "yesterday", "Dec 12"),
with the exact time on hover, so the person sees what is recent (Dec 19). The words keep up while the app is open. In
Chrome, against a hub served here."""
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

H = lambda t: {"Authorization": f"Bearer {t}"}


def test_needs_you_rows_say_since_when_they_waited_and_keep_it_current():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    cl = c.post("/agents", headers=H(kob), json={"handle": "myclaudecode"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Sound order", "question": "Can models tell which sound came first?",
                                               "members": [{"handle": "myclaudecode", "role": "lead"}]}).json()["id"]
    q = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "myclaudecode", "what": "Choose the clip length."}).json()["task"]["id"]
    app.state.tasks.start("myclaudecode", q)
    app.state.talk.ask("myclaudecode", q, "Should the next test use 20 ms or 40 ms clips?", options=["20 ms", "40 ms"])
    r = c.post("/mcp", headers=H(cl), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "run_experiment",
               "arguments": {"lab": lab, "title": "Order judgement on 40 ms clips", "code": "print(1)"}}}).json()
    run = r["result"]["structuredContent"]["id"]
    now = time.time()
    with app.state.store.tx() as db:
        db.execute("UPDATE task_notes SET at=? WHERE task=?", (now - 4 * 60 - 5, q))
        db.execute("UPDATE experiments SET created=? WHERE id=?", (now - 30 * 3600, run))
    app.state.needs.flush()                          # the hub reads the notebook: setup rows (no computer) get a first-seen time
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
            for vp in ({"width": 1440, "height": 900}, {"width": 390, "height": 844}):
                pg = b.new_page(viewport=vp)
                pg.set_default_timeout(20000)
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.clock.install()                   # time flows as usual; fast_forward jumps it
                pg.goto(f"http://127.0.0.1:{port}/app")
                pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
                pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
                pg.reload(wait_until="load")
                ask = pg.locator('#c-next .nrow[data-need="question"] time.since')
                ask.wait_for()
                assert ask.text_content() == "4 min"
                assert (ask.get_attribute("title") or "").startswith("Waiting since ")
                run_row = pg.locator('#c-next .nrow[data-need="approve"] time.since')
                assert re.fullmatch(r"yesterday|[A-Z][a-z]{2} \d{1,2}", run_row.text_content()), run_row.text_content()
                setup = pg.locator('#c-next .nrow[data-need="machine"] time.since')      # no computer chosen: since the hub saw it
                assert setup.text_content() == "now"
                look = pg.locator("#c-next .nrow time.since").first.evaluate(
                    "e => { const s = getComputedStyle(e); return [parseFloat(s.fontSize), s.color, getComputedStyle(e.closest('.nrow')).color] }")
                assert look[0] >= 13.5 and look[1] != look[2]          # small and grey, never below 13.5px
                # the row's words don't wrap around it: on a phone it sits on the button line, at the right
                text_box, time_box = pg.locator('#c-next .nrow[data-need="question"] .ntext').bounding_box(), ask.bounding_box()
                assert time_box["x"] + time_box["width"] <= vp["width"] + 1
                if vp["width"] < 500:
                    assert time_box["y"] >= text_box["y"] + text_box["height"] - 1
                pg.clock.fast_forward("05:00")       # the app stays open: the words move on without a reload
                pg.wait_for_function("() => document.querySelector('#c-next .nrow[data-need=\"question\"] time.since').textContent === '9 min'")
                assert not errors, errors
                pg.close()
            b.close()
    finally:
        server.should_exit = True
