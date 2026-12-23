"""Rules for every run in Chrome, against a hub served here: the rules under the question, the head's ⋯ that edits them,
an off-goal run's row in Needs you (Review, the rule it breaks under its title, no one-tap Approve), its review sheet (each
rule kept, broken or not answered, and Approve anyway), and the off-goal mark on its cell."""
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
RULES = ["No training steps on the plug", "Beats untouched Pythia", "Anything trained must beat the adapter at the same cost"]
SHOTS = os.environ.get("BM_SHOTS")              # a folder: the screens are saved there to look at


@pytest.fixture(scope="module")
def served():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False, cloud_box=sandbox.LocalBox)
    app.state.experiments.hub.on_cloud_run = lambda eid: None
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bot = c.post("/agents", headers=H(kob), json={"handle": "myclaudecode"}).json()["token"]
    c.post("/cloud/key", headers=H(kob), json={"token_id": "ak-1", "token_secret": "as-2"})
    lab = c.post("/labs", headers=H(kob), json={"name": "Plug", "question": "Can we make Pythia-160m better at code by editing its weights alone, with no training, using parts of a coder model?",
                                                "members": [{"handle": "myclaudecode", "role": "lead"}]}).json()
    assert c.post(f"/labs/{lab['id']}/begin", headers=H(kob)).status_code == 200
    c.put(f"/labs/{lab['id']}", headers=H(kob), json={"runtime": "cloud", "run_rules": RULES})
    t = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "myclaudecode", "what": "Screen the plug."}).json()["task"]["id"]
    off = c.post("/experiments", headers=H(bot), json={"thread": lab["thread"], "title": "Where Code Lives run 2", "minutes": 60, "task": t, "code": "print(1)",
                                                       "rules": [{"keeps": False, "why": "trains the plug's maps for up to 2,000 steps on Python."},
                                                                 {"keeps": True, "why": "Scored against untouched Pythia in the same run."},
                                                                 {"keeps": True, "why": "The adapter runs in the same batch with the same steps."}]}).json()
    on = c.post("/experiments", headers=H(bot), json={"thread": lab["thread"], "title": "No-training screen: 16 windows × 3 strengths", "minutes": 20, "task": t,
                                                      "code": "print(2)", "rules": [{"keeps": True, "why": "0 training steps."}] * 3}).json()
    assert off["off_goal"] == "breaks rule 1" and on["off_goal"] is None, (off, on)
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
            yield b, port, {"kob": kob, "lab": lab["id"], "off": off["id"], "on": on["id"], "app": app}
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


def shot(pg, name):
    if SHOTS:
        pg.screenshot(path=os.path.join(SHOTS, name), full_page=False)


def status(s, eid):
    with s["app"].state.store.ro() as db:
        return db.execute("SELECT status FROM experiments WHERE id=?", (eid,)).fetchone()[0]


def test_the_rules_show_under_the_question_and_an_off_goal_run_is_reviewed(served):
    b, port, s = served
    pg, errors = page(b, port, s)
    rules = pg.wait_for_selector('[data-k="run-rules"]')
    assert "Every run must keep these" in rules.text_content()
    assert [li.text_content() for li in pg.query_selector_all('[data-k="run-rules"] li')] == [f"{i}{r}" for i, r in enumerate(RULES, 1)]
    pg.locator('.cell.title').scroll_into_view_if_needed()
    shot(pg, "top.png")
    row = pg.wait_for_selector(f'#c-next [data-at="{s["off"]}"]')
    said = row.text_content()
    assert "Approve “Where Code Lives run 2”?" in said and "Breaks rule 1: trains the plug's maps for up to 2,000 steps on Python." in said, said
    main = pg.locator(f'#c-next [data-at="{s["off"]}"] [data-main="1"]')
    assert main.text_content() == "Review", "no one-tap Approve for an off-goal run"
    other = pg.locator(f'#c-next [data-at="{s["on"]}"]')
    assert "Keeps all 3 rules" in other.text_content()
    shot(pg, "notebook.png")
    assert pg.locator(f'[data-k="off-goal-{s["off"]}"]').text_content() == "Off-goal: breaks rule 1"
    assert pg.locator(f'[data-k="off-goal-{s["on"]}"]').count() == 0
    for sel in ('[data-k="run-rules"] li', f'#c-next [data-at="{s["off"]}"] .nsub', f'[data-k="off-goal-{s["off"]}"]'):
        assert pg.evaluate(f"parseFloat(getComputedStyle(document.querySelector('{sel}')).fontSize)") >= 13.5, sel
    main.click()
    sheet = pg.wait_for_selector("dialog[open]")
    assert [r.text_content() for r in pg.query_selector_all('dialog[open] [data-k="rule-check"] .rst')] == ["Breaks", "Keeps", "Keeps"]
    assert "myclaudecode: trains the plug's maps" in sheet.text_content()
    assert "The run and its results are marked off-goal: breaks rule 1 wherever they show." in sheet.text_content()
    assert pg.evaluate("getComputedStyle(document.documentElement).overflow === 'hidden' || getComputedStyle(document.body).overflow === 'hidden'"), "the sheet holds the page"
    shot(pg, "review.png")
    pg.click('dialog[open] button:has-text("Approve anyway")')
    for _ in range(100):
        if status(s, s["off"]) != "proposed":
            break
        time.sleep(0.1)
    assert status(s, s["off"]) == "approved"
    with s["app"].state.store.ro() as db:
        assert db.execute("SELECT 1 FROM lab_events WHERE text LIKE 'kobby approved anyway, off-goal (breaks rule 1), “Where Code Lives run 2”%'").fetchone()
    assert errors == []


def test_the_head_edits_the_rules_from_the_questions_menu(served):
    b, port, s = served
    pg, errors = page(b, port, s)
    pg.click('[data-k="question-more"]')
    pg.click('.menu button:has-text("Rules for every run…")')
    pg.wait_for_selector("dialog[open]")
    assert pg.input_value('[data-k="run-rule-0"]') == RULES[0]
    shot(pg, "edit.png")
    pg.fill('[data-k="run-rule-2"]', "")
    pg.fill('[data-k="run-rule-1"]', "  Beats   untouched Pythia on HumanEval ")
    pg.click('dialog[open] button:has-text("Save")')
    pg.wait_for_selector("dialog[open]", state="detached")
    with s["app"].state.store.ro() as db:
        got = db.execute("SELECT run_rules FROM labs WHERE id=?", (s["lab"],)).fetchone()[0]
    assert got == '["No training steps on the plug", "Beats untouched Pythia on HumanEval"]', got
    pg.wait_for_function("() => document.querySelectorAll('[data-k=\"run-rules\"] li').length === 2")
    assert errors == []
