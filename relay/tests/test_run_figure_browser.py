"""A finished run reads as a result, in Chrome: its figure leads ("2.6% → 26.7%") when the hub read the numbers (its
METRIC lines, or a "from A to B" whose numbers are both in its printout), with what it is and where it came from beneath;
the agent's whole outcome follows, its first sentence and "more" when it's long; numbers only the prose holds make no
figure; the code stays folded."""
import socket
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient

from relay import sandbox
from relay.hub import create_app

ADMIN = "figure-admin-token-1234567890"
H = lambda t: {"Authorization": f"Bearer {t}"}
LONG = ("Your clean pilot finished: telling the tiny model the function name raises its pass rate from 2.6% to 26.7% "
        "on 90 practice problems, ten times as many passes, and the gain is almost entirely the problems whose tests call "
        "the function by name. Next I'd run the same comparison with a neutral name, to see how much of the gain is the name.")
PILOT_OUT = "Problems: 90, 3 samples each\nWithout the name: 7/270 passed (2.6%)\nWith the name: 72/270 passed (26.7%)"
METRIC_OUT = "\n".join(f"METRIC name=pass_rate value={v} seed={s} arm={a}" for s, (p, n) in enumerate(((0.026, 0.267), (0.030, 0.252), (0.022, 0.274)))
                       for a, v in (("plain", p), ("named", n)))


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    app = create_app(data_dir=str(tmp_path_factory.mktemp("fig")), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "claude-lead"})
    x = c.post("/labs", headers=H(kob), json={"name": "Names", "question": "Does the function name help?",
                                              "members": [{"handle": "claude-lead", "role": "lead"}]}).json()
    runs = {}
    for key, out, said in (("pilot", PILOT_OUT, LONG), ("metric", METRIC_OUT, "The name lifts the pass rate on every seed."),
                           ("prose", "Saved out/table.csv", "Your pass rate went from 3% to 30% on the held-out set.")):
        n = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claude-lead", "what": f"Run {key}."}).json()["task"]["id"]
        app.state.tasks.start("claude-lead", n)
        with app.state.store.tx() as db:
            rid = db.execute("INSERT INTO code_runs(task, lab, by, code, stdout, exit_code, seconds, created) VALUES (?,?,?,?,?,?,?,?)",
                             (n, x["id"], "claude-lead", "print('import torch')", out, 0, 60.0, time.time())).lastrowid
        app.state.narration.narrate("claude-lead", n, said, of=f"code_run:{rid}")
        runs[key] = f"r{rid}"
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
            pg = b.new_page(viewport={"width": 1440, "height": 900})
            pg.set_default_timeout(20000)
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"http://127.0.0.1:{port}/app")
            pg.evaluate("k => localStorage.setItem('relay_key', k)", kob)
            pg.goto(f"http://127.0.0.1:{port}/app#n/{x['id']}")
            pg.reload(wait_until="load")
            pg.wait_for_selector(".runres")
            yield pg, runs, errors
            b.close()
    finally:
        server.should_exit = True
        thread.join(10)


def test_the_figure_leads_and_the_whole_outcome_follows(served):
    pg, runs, errors = served
    res = pg.locator(f'[data-k="runres-{runs["pilot"]}"]')
    assert res.locator(".rnum").text_content() == "2.6%→26.7%"
    assert res.locator(".rwhat").text_content() == "Pass rate, 90 practice problems · Both numbers are in its printout, lines 2 and 3"
    head = res.locator(".rhead").text_content()
    assert head.startswith("Ended. Your clean pilot finished") and head.rstrip().endswith("call the function by name. more")
    assert "…" not in head and "neutral name" not in head                    # the first sentence whole, the rest in place
    res.locator('[data-k^="more-rhead-"]').click()
    pg.wait_for_timeout(200)
    res = pg.locator(f'[data-k="runres-{runs["pilot"]}"]')
    assert "to see how much of the gain is the name. less" in res.locator(".rhead").text_content()
    cell = res.locator("xpath=ancestor::section[1]")
    assert "import torch" not in cell.text_content() and "Code" in res.locator(".rlinks").text_content()     # the code stays folded
    assert errors == [], errors


def test_metric_lines_make_the_figure_and_prose_alone_makes_none(served):
    pg, runs, errors = served
    res = pg.locator(f'[data-k="runres-{runs["metric"]}"]')
    assert res.locator(".rnum").text_content() == "0.026→0.264"
    assert res.locator(".rwhat").text_content() == "Pass rate, plain → named · The mean of 3 seeds each, from its METRIC lines"
    assert res.locator("table.rtab").count() == 1
    prose = pg.locator(f'[data-k="runres-{runs["prose"]}"]')
    assert prose.locator(".rfig").count() == 0                                 # 3% and 30% aren't in its printout
    assert prose.locator(".rhead").text_content() == "Ended. Your pass rate went from 3% to 30% on the held-out set."
    assert errors == [], errors
