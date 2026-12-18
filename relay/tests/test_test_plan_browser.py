"""A drafted test and a plan's results, in Chrome, against a hub served here.

The test the hub drafted from a run reads as one sentence whose parts are dropdowns, in the run's own words ("rotation",
never a bare "L"), and a pick changes the draft through the same PUT the fields used. A plan whose run crashed and was
run again elsewhere shows where its results came in, with a link there, and folds the checklist under one line.
"""
import socket
import tempfile
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "tp-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
CODE = '''# L: rotation, P: reordering only
ARMS = {"L": "rotation", "P": "reordering only"}
# aligned_weight_corr: how alike two layers' weights are after lining up. 1 is identical, 0 is chance.
for seed in range(5):
    print(f"METRIC name=aligned_weight_corr value={0.4 + seed / 100} seed={seed} arm=L")
    print(f"METRIC name=aligned_weight_corr value={0.2 + seed / 100} seed={seed} arm=P")
print("METRIC name=aligned_weight_corr value=0.41 seed=0 arm=L")
print("METRIC name=aligned_weight_corr value=0.2 seed=0 arm=P")
'''


def make_hub(data_dir=None):
    """(app, kobby's token, the lab, the plan's task, the reading task where its results came in, the draft's id)."""
    app = create_app(data_dir=data_dir or tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    tok = {"kobby": kob}
    for a in ("claudebob", "my-codex"):
        tok[a] = c.post("/agents", headers=H(kob), json={"handle": a}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do two separately trained copies of a model share one inner structure?",
                                                "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "my-codex", "role": "skeptic"}]}).json()
    lid, now = lab["id"], app.state.tasks.hub.now

    def run(who, n, title, code="print(1)"):
        r = c.post("/experiments", headers=H(tok[who]), json={"thread": lab["thread"], "title": title, "minutes": 5, "code": code, "task": n})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def end(eid, status):
        with app.state.store.tx() as db:
            db.execute("UPDATE experiments SET status=?, finished=?, exit_code=? WHERE id=?", (status, now(), 0 if status == "done" else 1, eid))
            app.state.tasks.run_ended(db, db.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone(), status, "finished")
            return db.execute("SELECT id FROM lab_tasks WHERE run=? ORDER BY id DESC LIMIT 1", (eid,)).fetchone()["id"]

    def work(who, n, result):
        c.post(f"/tasks/{n}/start", headers=H(tok[who]))
        assert c.post(f"/tasks/{n}/finish", headers=H(tok[who]), json={"result": result}).status_code == 200

    # 7: a plan, a run that crashed, a hand-off that ran it again, and the reading where the result came in
    a = c.post(f"/labs/{lid}/tasks", headers=H(kob), json={"to": "claudebob", "what": "so in essence rotation is getting us closer… why is it working"}).json()["task"]["id"]
    c.post(f"/tasks/{a}/start", headers=H(tok["claudebob"]))
    c.post("/mcp", headers=H(tok["claudebob"]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "show", "arguments": {
        "task": a, "blocks": [{"type": "checklist", "title": "8 fixes side by side", "items": [{"text": f"Fix {i}: rotate part {i}"} for i in range(1, 9)]}]}}})
    x = run("claudebob", a, "Eight rotation fixes")
    with app.state.store.tx() as db:
        b = app.state.tasks.give(db, "claudebob", lid, "my-codex", "If the eight fixes crash, run them again at full precision.", from_task=a)["task"]["id"]
        db.execute("UPDATE lab_tasks SET held=NULL WHERE id=?", (b,))
    assert c.post(f"/tasks/{a}/finish", headers=H(tok["claudebob"]), json={"result": "Running the eight fixes side by side now."}).status_code == 200
    work("claudebob", end(x, "failed"), "The run crashed: out of memory at half precision.")
    c.post(f"/tasks/{b}/start", headers=H(tok["my-codex"]))
    y = run("my-codex", b, "Eight rotation fixes, full precision")
    c.post(f"/tasks/{b}/finish", headers=H(tok["my-codex"]), json={"result": "Running them again at full precision."})
    cc = end(y, "done")
    work("my-codex", cc, "Rotating the output as well as the input closes about 82% of the damage. Size was never the problem.\n\nThe rest of the table.")
    # 4: a run that measures the question with no idea: the hub drafts the test from its METRIC lines
    n = c.post(f"/labs/{lid}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Does rotation line the copies up better than reordering?"}).json()["task"]["id"]
    c.post(f"/tasks/{n}/start", headers=H(tok["claudebob"]))
    run("claudebob", n, "Rotation against reordering", CODE)
    d = next(k for k in c.get(f"/labs/{lid}/notebook", headers=H(kob)).json()["cells"] if k["kind"] == "draft")
    return app, kob, lid, a, cc, d["id"]


@pytest.fixture(scope="module")
def served():
    app, kob, lab, a, cc, did = make_hub()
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
                if "is not found" not in str(e):
                    raise
                pytest.skip(f"no Chrome: {e}")
            yield b, port, kob, lab, a, cc, did
            b.close()
    finally:
        server.should_exit = True
        thread.join(10)


def until(pg, js, tries=100):
    for _ in range(tries):
        if pg.evaluate(js):
            return
        pg.wait_for_timeout(100)
    raise AssertionError(f"never held: {js}")


def opened(b, port, kob, lab):
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.set_default_timeout(60000)
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{port}/app")
    pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
    pg.goto(f"http://127.0.0.1:{port}/app#n/{lab}")
    pg.reload(wait_until="load")
    pg.wait_for_selector(".cell")
    return pg, errors


def test_the_drafted_test_is_one_sentence_of_dropdowns_in_plain_words(served):
    b, port, kob, lab, a, cc, did = served
    pg, errors = opened(b, port, kob, lab)
    s = f'[data-k="sentence-{did}"]'
    pg.wait_for_selector(s)
    said = pg.text_content(s)
    assert said.startswith("It passes if rotation") and "reordering only" in said and "5 runs" in said, said
    assert " L " not in said and "current" not in said and "aligned_weight_corr" not in said
    assert "how alike two layers' weights are" in pg.text_content(f'[data-k="gloss-{did}"]')
    assert pg.text_content(f'[data-k="lockit-{did}"]') == "Lock this test and run"
    assert pg.text_content(f'[data-k="change-{did}"]') == "Ask claudebob to change it"
    cell = pg.text_content(f"#c-{did}")
    for gone in ("It counts as true", "Check this test", "Lock it as it is", "Drafted by the hub from the run's own METRIC lines"):
        assert gone not in cell, gone
    assert "Once locked, the hub judges it as written" in cell
    # a pick edits the draft: lower, then 8 runs, then a fixed bar of 0.3
    pg.click(f'[data-k="df-higher-{did}"]')
    pg.click('[role="option"] >> text=lower')
    until(pg, f"document.querySelector('[data-k=\"sentence-{did}\"]').textContent.includes('gets a lower')")
    pg.click(f'[data-k="df-seeds-{did}"]')
    pg.click('[role="option"] >> text=8 runs')
    until(pg, f"document.querySelector('[data-k=\"sentence-{did}\"]').textContent.includes('8 runs')")
    pg.click(f'[data-k="df-baseline-{did}"]')
    pg.click('[role="option"] >> text=a fixed bar of')
    pg.fill(f'[data-k="df-bar-{did}"]', "0.3")
    pg.press(f'[data-k="df-bar-{did}"]', "Enter")
    until(pg, f"!document.querySelector('[data-k=\"sentence-{did}\"]').textContent.includes('reordering only')")
    for _ in range(50):                                   # the same PUT the fields used: the hub holds a fixed bar now
        f = pg.evaluate("([k, id]) => fetch('/idea-drafts/' + id, { headers: { Authorization: 'Bearer ' + k } }).then((r) => r.json())", [kob, did])["fields"]
        if f["fixed"] == 0.3:
            break
        pg.wait_for_timeout(100)
    assert f["fixed"] == 0.3 and f["baseline"] == "" and f["higher"] is False and f["seeds"] == 8, f
    assert pg.input_value(f'[data-k="df-bar-{did}"]') == "0.3"
    assert pg.evaluate("[...document.querySelectorAll('.tsent, .tsent *, .tgloss, .dsaid')].every((e) => !e.textContent.trim() || parseFloat(getComputedStyle(e).fontSize) >= 13.5)")
    assert not errors, errors


def test_a_plan_says_where_its_results_came_in_and_folds_the_checklist(served):
    b, port, kob, lab, a, cc, did = served
    pg, errors = opened(b, port, kob, lab)
    box = f'[data-k="resin-t{a}"]'
    pg.wait_for_selector(box)
    assert "Results came in" in pg.text_content(box)
    assert "closes about 82% of the damage" in pg.text_content(f"{box} .resin-line")
    assert pg.evaluate(f"getComputedStyle(document.querySelector('{box} .resin-line')).fontFamily").startswith('"BM Serif"')
    fold = f'[data-k="plan-t{a}"]'
    assert pg.text_content(fold).startswith("▸ The plan when it started: 8 fixes side by side")
    assert "1 run failed" in pg.text_content(fold)
    assert pg.locator(f"#c-t{a} .sb-checklist").count() == 0
    pg.click(fold)
    pg.wait_for_selector(f"#c-t{a} .sb-checklist")
    pg.click(f'[data-k="resin-go-t{a}"]')
    until(pg, f"(() => {{ const r = document.getElementById('c-t{cc}').getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight; }})()")
    assert not errors, errors
