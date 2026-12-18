"""A choice an agent ends with shows where you look: the line above the composer says who asks you to choose, with a button
for every option, not only "waiting on you" and the first option (Surgical weights, Dec 17). In Chrome, against a hub
served here."""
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


def test_the_composer_line_offers_every_option_of_a_choice():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token="adm", hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "myclaudecode"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Surgical weights", "question": "Does a borrowed layer help?",
                                               "members": [{"handle": "myclaudecode", "role": "lead"}]}).json()["id"]
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "myclaudecode", "what": "Wrap up."}).json()["task"]["id"]
    app.state.tasks.start("myclaudecode", n)
    app.state.tasks.finish("myclaudecode", n, "Only one trick held.\n\nNeeds from you: choose one. (1) Run the borrowed-layer "
                           "test on Pythia. (2) Update the final report and close the notebook.", [])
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
            pg = b.new_page(viewport={"width": 1440, "height": 900})
            pg.set_default_timeout(20000)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{port}/app")
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
            pg.reload(wait_until="load")
            pick2 = pg.locator('[data-dock-need][data-k$="pick2-t%d"]' % n)
            pick2.wait_for(state="attached")         # hidden while the same row is in sight in Needs you at the top
            labels = pg.eval_on_selector_all("[data-dock-need].btn", "bs => bs.map(b => b.textContent)")
            assert labels == ["Run the borrowed-layer test on Pythia", "Update the final report and close the notebook"], labels
            line = pg.locator(".lvbrief").first.text_content()
            assert "asks you to choose:" in line and "waiting on you" not in line, line
            pg.locator('#c-next [data-k$="pick2-t%d"]' % n).click()
            pg.locator('[data-dock-need][data-k$="pick2-t%d"]' % n).wait_for(state="detached")
            with app.state.store.ro() as cx:
                row = cx.execute("SELECT status, note FROM lab_tasks WHERE id=?", (n,)).fetchone()
            assert row["status"] == "waiting" and "Go with option 2: Update the final report" in row["note"]
            assert not errors, errors
            b.close()
    finally:
        server.should_exit = True
