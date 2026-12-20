"""A run that measures what a locked test measures counts toward it, and the hub drafts no copy; a test the hub drafted
from a run leaves Needs you once the work moved on.

From lab_beddd498f4 (Dec 19): myclaudecode locked "qwen beats own on code_loss_10x" and submitted the run it was for
under the person's plain ask. The run named no idea, so the hub also drafted "qwen beats random on code_loss_10x" from
its METRIC lines, and the agent had to warn the person to lock the run to the locked test, not the draft. And yesterday's
"claudebob's run 'Wikitext-fit control v2' measures the question but tests no idea. Lock the drafted test, then run it
again" still sat in Needs you after later runs and locked tests had replaced that line of work.
"""
import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.tests.test_hosted import H

ADMIN = "covers-admin"
CODE = """ARMS=['qwen','random','own']
for seed in [1,2,3]:
    for arm in ARMS:
        v=1.0
        print(f'METRIC name=code_loss_10x value={v:.6f} seed={seed} arm={arm}',flush=True)
"""


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    x = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do layers transfer?",
                                              "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    task = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Try 10x the training steps."}).json()["task"]["id"]
    return c, app, kob, bob, x, task


def lock(c, tok, lab, arm, baseline, metric="code_loss_10x"):
    r = c.post(f"/labs/{lab['id']}/hypotheses", headers=H(tok), json={
        "text": f"{arm} beats {baseline} on {metric}", "metric": metric, "arm": arm, "baseline": baseline, "higher": False, "seeds": 3})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def propose(c, tok, lab, task, title="Why-loop 1a: Qwen-coder trial with 10x training steps", code=CODE):
    r = c.post("/experiments", headers=H(tok), json={"thread": lab["thread"], "title": title, "minutes": 5, "code": code, "task": task})
    assert r.status_code == 200, r.text
    return r.json()


def notebook(c, kob, lab):
    return c.get(f"/labs/{lab['id']}/notebook", headers=H(kob)).json()


def test_a_run_a_locked_test_measures_counts_toward_it_with_no_draft(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    run = propose(c, bob, x, task)
    assert run["idea_draft"] is None and run["counts_for"] == [hid]
    nb = notebook(c, kob, x)
    assert not [k for k in nb["cells"] if k["kind"] == "draft"]                 # no second test to tell apart from the locked one
    cell = next(k for k in nb["cells"] if k["kind"] == "experiment" and k["id"] == run["id"])
    assert cell["idea"] == hid and not cell["pilot"]
    with app.state.store.ro() as db:
        assert db.execute("SELECT 1 FROM hypothesis_runs WHERE hypothesis=? AND run=?", (hid, run["id"])).fetchone()
        said = " ".join(r["text"] for r in db.execute("SELECT text FROM lab_events WHERE ref=? AND kind='run'", (run["id"],)))
    assert f"Its numbers count toward the locked test {hid}" in said and "drafted" not in said


def test_a_run_two_locked_tests_measure_counts_toward_both(lab):
    c, app, kob, bob, x, task = lab
    a, b = lock(c, bob, x, "qwen", "own"), lock(c, bob, x, "qwen", "random")
    run = propose(c, bob, x, task)
    assert run["counts_for"] == [a, b] and run["idea_draft"] is None
    cell = next(k for k in notebook(c, kob, x)["cells"] if k["kind"] == "experiment" and k["id"] == run["id"])
    assert set(cell["ideas"]) == {a, b}


def test_a_locked_test_on_other_arms_or_another_metric_still_drafts(lab):
    c, app, kob, bob, x, task = lab
    lock(c, bob, x, "qwen", "never_trained")                 # its baseline is no arm this run prints
    lock(c, bob, x, "qwen", "own", metric="code_loss")       # another metric
    run = propose(c, bob, x, task)
    assert run["idea_draft"] and "counts_for" not in run


def test_a_refined_or_decided_test_is_not_linked(lab):
    c, app, kob, bob, x, task = lab
    old = lock(c, bob, x, "qwen", "own")
    with app.state.store.tx() as db:                         # it has its verdict: a new run counts toward nothing decided
        db.execute("UPDATE hypotheses SET status='inconclusive' WHERE id=?", (old,))
    run = propose(c, bob, x, task)
    assert "counts_for" not in run and run["idea_draft"]


def test_only_an_agents_own_work_is_linked_never_a_persons_cell_or_a_check(lab):
    c, app, kob, bob, x, task = lab
    lock(c, bob, x, "qwen", "own")
    mine = c.post("/experiments", headers=H(kob), json={"thread": x["thread"], "title": "My own cell", "minutes": 5, "code": CODE}).json()
    assert "counts_for" not in mine                          # a person's cell says itself which idea it tests, or none
    gem = c.post("/agents", headers=H(kob), json={"handle": "gemini"}).json()["token"]
    c.post(f"/labs/{x['id']}/members", headers=H(kob), json={"handle": "gemini", "role": "skeptic"})
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "gemini", "what": "Check it.", "checks": task}).json()["task"]["id"]
    check = propose(c, gem, x, k, title="Rerun of the 10x trial")
    assert "counts_for" not in check                         # a second opinion's run is no evidence for the test it checks


def drafted(c, kob, x):
    return [k for k in notebook(c, kob, x)["cells"] if k["kind"] == "draft"]


def test_a_drafted_test_leaves_needs_you_once_a_later_run_in_its_task_replaces_it(lab):
    c, app, kob, bob, x, task = lab
    first = propose(c, bob, x, task, title="Wikitext-fit control v2")
    with app.state.store.tx() as db:                         # it ran
        db.execute("UPDATE experiments SET status='done' WHERE id=?", (first["id"],))
    d = drafted(c, kob, x)
    assert len(d) == 1 and d[0]["superseded"] is None        # a run that ran, its draft not yet locked: it still waits on you
    later = CODE.replace("code_loss_10x", "code_loss_mlp")
    propose(c, bob, x, task, title="Why-loop 1b: two-layer translators", code=later)
    moot = next(k for k in drafted(c, kob, x) if k["run"]["id"] == first["id"])
    assert moot["superseded"] == "A later run in the same task took its place"


def test_a_drafted_test_leaves_needs_you_once_its_task_is_closed_or_a_test_is_locked(lab):
    c, app, kob, bob, x, task = lab
    run = propose(c, bob, x, task, title="Code donor trial")
    assert drafted(c, kob, x)[0]["superseded"] is None       # still waiting for its OK: locking its draft is how it runs
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='done' WHERE id=?", (run["id"],))
    hid = lock(c, kob, x, "qwen", "own")                      # the person locked the test the work went on with
    assert drafted(c, kob, x)[0]["superseded"] == "A test locked since measures code_loss_10x"
    c.post(f"/hypotheses/{hid}/withdraw", headers=H(kob), json={"reason": "wrong arms"})
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (task,))
    assert drafted(c, kob, x)[0]["superseded"] == "Its task is closed"


def test_the_agent_is_told_which_locked_test_its_run_counts_toward(lab):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x, "qwen", "own")
    c.post("/mcp", headers=H(bob), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "start_task", "arguments": {"task": task}}})
    r = c.post("/mcp", headers=H(bob), json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "run_experiment", "arguments": {
        "lab": x["id"], "title": "Why-loop 1a", "minutes": 5, "code": CODE, "task": task}}}).json()["result"]
    said = r["content"][0]["text"]
    assert not r.get("isError"), said
    assert f"It counts toward the locked test {hid}" in said and "drafted one" not in said
