"""The head counts a finished run toward the test locked before it, exactly as the hub would have linked it when the run was
proposed (ideas.py countable, count_run).

From lab_beddd498f4 (Dec 19): the idea hy_3754e33f74 locked "qwen below 2.0664 on code_loss_sizefix", and then the run
ex_e3d67a9fc3 was proposed and finished printing METRIC code_loss_sizefix for qwen and untouched. It was proposed before the
hub linked such runs itself, so nothing counted it and the idea still said "Not tested yet" though its run was done. Only
a run the link would have counted can be counted, and every run like it counts with it, so no run is picked over another.
"""
import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.tests.test_hosted import H

ADMIN = "count-run-admin"
METRIC = "code_loss_sizefix"


def code(arms=(("qwen", 1.90), ("untouched", 2.31)), metric=METRIC):
    return ("for seed in [1,2,3]:\n"
            f"    for arm, v in {list(arms)!r}:\n"
            f"        print(f'METRIC name={metric} value={{v + seed * 0.003:.6f}} seed={{seed}} arm={{arm}}', flush=True)\n")


def log(arms=(("qwen", 1.90), ("untouched", 2.31)), metric=METRIC):
    return "".join(f"METRIC name={metric} value={v + s * 0.003:.6f} seed={s} arm={a}\n" for s in (1, 2, 3) for a, v in arms) + "done\n"


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    x = c.post("/labs", headers=H(kob), json={"name": "Size fix", "question": "Does the size fix help qwen?",
                                              "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    task = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Run the size fix."}).json()["task"]["id"]
    return c, app, kob, bob, x, task


def lock(c, tok, lab):
    r = c.post(f"/labs/{lab['id']}/hypotheses", headers=H(tok), json={
        "text": "With the size fix qwen's code loss stays below 2.0664", "metric": METRIC, "arm": "qwen", "bar_value": 2.0664,
        "higher": False, "seeds": 3})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def old_run(c, app, monkeypatch, tok, lab, task, title="Size fix, 3 seeds", arms=(("qwen", 1.90), ("untouched", 2.31)), metric=METRIC):
    """A run proposed before the hub linked a run to the locked test it measures, and finished: its numbers are recorded,
    and nothing counts them."""
    with monkeypatch.context() as m:
        m.setattr(app.state.ideas, "covering", lambda *a, **k: [])
        r = c.post("/experiments", headers=H(tok), json={"thread": lab["thread"], "title": title, "minutes": 5,
                                                          "code": code(arms, metric), "task": task})
    assert r.status_code == 200, r.text
    run = r.json()
    assert "counts_for" not in run
    out = log(arms, metric)
    with app.state.store.tx() as db:
        now = app.state.hypotheses.hub.now()
        db.execute("UPDATE experiments SET status='done', started=?, finished=?, exit_code=0, log=? WHERE id=?", (now, now, out, run["id"]))
        app.state.hypotheses.record_metrics(db, lab["id"], task, run["id"], out)
    return run["id"]


def idea(c, tok, hid):
    return c.get(f"/hypotheses/{hid}", headers=H(tok)).json()


def count(c, tok, hid, run):
    return c.post(f"/hypotheses/{hid}/count-run", headers=H(tok), json={"run": run})


def card(c, tok, lab, hid):
    return next(i for i in c.get(f"/labs/{lab['id']}/notebook", headers=H(tok)).json()["ideas"] if i["id"] == hid)


def test_the_head_counts_a_finished_run_the_locked_test_measures(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    run = old_run(c, app, monkeypatch, bob, x, task)
    before = idea(c, kob, hid)
    assert before["status"] == "untested" and before["not_tested"]
    assert card(c, kob, x, hid)["count_ready"] == {"run": run, "title": "Size fix, 3 seeds", "runs": 1}     # the card names it for its head
    r = count(c, kob, hid, run)
    assert r.status_code == 200, r.text
    assert r.json()["counted"] == [run]
    after = idea(c, kob, hid)
    assert after["status"] != "untested" and not after["not_tested"]
    code_gate = after["gates"]["code"]
    assert code_gate["state"] == "pass" and code_gate["says"].startswith(f"qwen below 2.0664 on {METRIC}")
    assert code_gate["test"]["bar"] == 2.0664 and {u["run"] for u in code_gate["test"]["rows"]} == {run}
    assert len(code_gate["test"]["rows"]) == 3                 # the numbers it had already recorded are what counted
    assert card(c, kob, x, hid)["count_ready"] is None
    with app.state.store.ro() as db:
        assert db.execute("SELECT 1 FROM hypothesis_runs WHERE hypothesis=? AND run=?", (hid, run)).fetchone()
        assert not db.execute("SELECT 1 FROM idea_drafts WHERE run=? AND status IN ('drafting','ready')", (run,)).fetchone()
        said = [e["text"] for e in db.execute("SELECT text FROM lab_events WHERE ref=? AND kind='run'", (run,))]
    assert any(f"kobby counted “Size fix, 3 seeds” ({run}) toward the locked test {hid}" in s for s in said)


def test_counting_one_run_counts_every_run_like_it(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    first = old_run(c, app, monkeypatch, bob, x, task, title="Size fix, first try", arms=(("qwen", 2.40), ("untouched", 2.31)))
    second = old_run(c, app, monkeypatch, bob, x, task, title="Size fix, second try")
    assert card(c, kob, x, hid)["count_ready"]["run"] == first
    r = count(c, kob, hid, second)                           # the better one named: the earlier one counts as well
    assert r.status_code == 200, r.text
    assert r.json()["counted"] == [second, first]
    t = idea(c, kob, hid)["gates"]["code"]["test"]
    assert {u["run"] for u in t["rows"]} == {first}          # the first value per (arm, seed) stands, as for any run
    assert idea(c, kob, hid)["gates"]["code"]["state"] == "fail"


def test_a_run_proposed_before_the_test_was_locked_cant_count(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    run = old_run(c, app, monkeypatch, bob, x, task)
    hid = lock(c, bob, x)
    assert card(c, kob, x, hid)["count_ready"] is None
    r = count(c, kob, hid, run)
    assert r.status_code == 400 and r.json()["detail"] == "That run was proposed before this test was locked, so it can't count toward it."
    assert idea(c, kob, hid)["status"] == "untested"


def test_a_run_that_doesnt_print_the_metric_or_the_arm_cant_count(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    other_arm = old_run(c, app, monkeypatch, bob, x, task, title="Own only", arms=(("own", 1.9), ("untouched", 2.3)))
    other_metric = old_run(c, app, monkeypatch, bob, x, task, title="Other metric", metric="code_loss_10x")
    for run in (other_arm, other_metric):
        r = count(c, kob, hid, run)
        assert r.status_code == 400 and r.json()["detail"] == f"That run doesn't print {METRIC} for qwen, so it doesn't measure this test."
    assert card(c, kob, x, hid)["count_ready"] is None
    assert idea(c, kob, hid)["status"] == "untested"


def test_only_the_head_counts_a_run_never_another_person_or_an_agent(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    run = old_run(c, app, monkeypatch, bob, x, task)
    inv = c.post("/invites", headers=H(kob), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.post(f"/labs/{x['id']}/members", headers=H(kob), json={"handle": "ama", "role": "member"})
    r = count(c, ama, hid, run)
    assert r.status_code == 400 and r.json()["detail"] == "Only the notebook's head (kobby) counts a run toward a locked test."
    assert card(c, ama, x, hid)["count_ready"] is None       # nor is it offered to them
    r = count(c, bob, hid, run)
    assert r.status_code == 403 and r.json()["detail"] == "Only a person counts a run toward a locked test."
    assert idea(c, kob, hid)["status"] == "untested"


def test_counting_it_again_changes_nothing(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    run = old_run(c, app, monkeypatch, bob, x, task)
    assert count(c, kob, hid, run).status_code == 200
    first = idea(c, kob, hid)
    r = count(c, kob, hid, run)
    assert r.status_code == 200 and r.json()["already"] and r.json()["counted"] == []
    again = idea(c, kob, hid)
    assert again["status"] == first["status"] and again["gates"]["code"]["test"]["rows"] == first["gates"]["code"]["test"]["rows"]
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM hypothesis_runs WHERE hypothesis=? AND run=?", (hid, run)).fetchone()[0] == 1
        assert sum("counted" in e["text"] for e in db.execute("SELECT text FROM lab_events WHERE ref=? AND kind='run'", (run,))) == 1


def test_a_run_the_link_would_never_have_counted_stays_out(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    pilot = old_run(c, app, monkeypatch, bob, x, task, title="A pilot")
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET pilot=1 WHERE id=?", (pilot,))
    r = count(c, kob, hid, pilot)
    assert r.status_code == 400 and r.json()["detail"] == "That run was a pilot: its numbers count toward no idea."
    mine = c.post("/experiments", headers=H(kob), json={"thread": x["thread"], "title": "My cell", "minutes": 5, "code": code()}).json()
    r = count(c, kob, hid, mine["id"])
    assert r.status_code == 400 and "a person's code cell" in r.json()["detail"]
    r = count(c, kob, hid, "ex_0000000000")
    assert r.status_code == 400 and r.json()["detail"] == "That run isn't in this notebook."


def finish(app, lab, task, run, out):
    with app.state.store.tx() as db:
        now = app.state.hypotheses.hub.now()
        db.execute("UPDATE experiments SET status='done', started=?, finished=?, exit_code=0, log=? WHERE id=?", (now, now, out, run))
        app.state.hypotheses.record_metrics(db, lab["id"], task, run, out)


def test_the_test_waits_for_a_run_it_measures_so_a_losing_one_cant_be_left_out(lab, monkeypatch):
    """Judged without it, the head could count such runs only when they win: the old run lost, and a new run linked at
    proposal won on its own. The test isn't judged until the old one counts, and then it's judged on both."""
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    loser = old_run(c, app, monkeypatch, bob, x, task, title="Size fix, lost", arms=(("qwen", 2.40), ("untouched", 2.31)))
    lines = [f"METRIC name={METRIC} value={1.9 + s * 0.003:.6f} seed={s} arm=qwen" for s in (1, 2, 3)]
    new = c.post("/experiments", headers=H(bob), json={"thread": x["thread"], "title": "Size fix, again", "minutes": 5, "task": task,
                                                        "code": "".join(f"print('{m}')\n" for m in lines)}).json()["id"]
    finish(app, x, task, new, "\n".join(lines) + "\n")
    g = idea(c, kob, hid)["gates"]["code"]
    assert g["state"] == "waiting" and g["why"] == "uncounted" and loser in g["says"]
    assert card(c, kob, x, hid)["count_ready"]["run"] == loser
    assert count(c, kob, hid, loser).status_code == 200
    g = idea(c, kob, hid)["gates"]["code"]
    assert g["state"] == "fail" and {u["run"] for u in g["test"]["rows"]} == {loser}     # the first value per (arm, seed) stands


def test_a_run_proposed_while_its_agent_held_a_check_stays_out_after_the_check_ends(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    with app.state.store.tx() as db:
        now = app.state.hypotheses.hub.now()
        db.execute("UPDATE lab_tasks SET status='done', finished=? WHERE id=?", (now, task))
        db.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,checks,status,created,touched) VALUES (?,1,'check','claudebob',"
                   "'kobby','Check it',?,'working',?,?)", (x["id"], task, now, now))
        check = db.execute("SELECT max(id) FROM lab_tasks").fetchone()[0]
    run = c.post("/experiments", headers=H(bob), json={"thread": x["thread"], "title": "Check's run", "minutes": 5, "code": code()}).json()["id"]
    finish(app, x, None, run, log())
    with app.state.store.tx() as db:                         # the check is over: the run was still proposed while it was open
        db.execute("UPDATE lab_tasks SET status='done', finished=? WHERE id=?", (app.state.hypotheses.hub.now(), check))
    assert card(c, kob, x, hid)["count_ready"] is None
    r = count(c, kob, hid, run)
    assert r.status_code == 400 and r.json()["detail"].startswith("That run was proposed while its agent held a check")


def test_a_run_a_task_only_cited_still_counts_with_the_others(lab, monkeypatch):
    """A linked task's citation leaves a row with its task, which adds no numbers (hypotheses.py gates): that run isn't
    counted already, so it can't be kept out of the runs that count together."""
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    win = old_run(c, app, monkeypatch, bob, x, task, title="Won")
    lose = old_run(c, app, monkeypatch, bob, x, task, title="Lost", arms=(("qwen", 2.40), ("untouched", 2.31)))
    with app.state.store.tx() as db:
        db.execute("INSERT INTO hypothesis_runs(hypothesis, run, task, created) VALUES (?,?,?,?)", (hid, lose, task, 1.0))
    assert card(c, kob, x, hid)["count_ready"] == {"run": win, "title": "Won", "runs": 2}
    r = count(c, kob, hid, win)
    assert r.status_code == 200 and r.json()["counted"] == [win, lose]


def test_the_card_finds_the_run_however_many_runs_came_since(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    run = old_run(c, app, monkeypatch, bob, x, task, title="Size fix, early")
    for i in range(21):
        old_run(c, app, monkeypatch, bob, x, task, title=f"Other {i}", metric="code_loss_10x")
    assert card(c, kob, x, hid)["count_ready"] == {"run": run, "title": "Size fix, early", "runs": 1}


def no_task_run(c, app, monkeypatch, tok, lab, title):
    """A run that named no task, proposed before the hub made such a run its agent's one open task's (experiments.py
    _sole_test_task) or linked it to the test it measures: finished, and counted by nothing."""
    from relay.experiments import Experiments
    with monkeypatch.context() as m:
        m.setattr(app.state.ideas, "covering", lambda *a, **k: [])
        m.setattr(Experiments, "_sole_test_task", staticmethod(lambda *a, **k: None))
        r = c.post("/experiments", headers=H(tok), json={"thread": lab["thread"], "title": title, "minutes": 5, "code": code()})
    assert r.status_code == 200, r.text
    run = r.json()["id"]
    finish(app, lab, None, run, log())
    return run


@pytest.mark.parametrize("same", [False, True])
def test_a_run_that_named_no_task_is_its_agents_one_open_test_task(lab, monkeypatch, same):
    """The hub now makes a run that names no task its agent's one open task's when that task tests an idea, so it counts
    toward that idea: toward another locked test it can't count, and toward that task's own test it can."""
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    other = c.post(f"/labs/{x['id']}/hypotheses", headers=H(bob), json={
        "text": "The size fix keeps qwen's other loss below 3", "metric": "code_loss_other", "arm": "qwen", "bar_value": 3.0,
        "higher": False, "seeds": 3}).json()["id"]
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET status='done', finished=? WHERE id=?", (app.state.hypotheses.hub.now(), task))
    tests = hid if same else other
    t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Test it.", "hypothesis": tests})
    assert t.status_code == 200, t.text
    run = no_task_run(c, app, monkeypatch, bob, x, "No task named")
    r = count(c, kob, hid, run)
    if same:
        assert r.status_code == 200 and r.json()["counted"] == [run]
    else:
        assert r.status_code == 400 and r.json()["detail"] == (
            f"That run named no task while its agent's one open task tested {other}, so it's that task's run, and counts "
            "toward that idea.")
        assert card(c, kob, x, hid)["count_ready"] is None


def test_a_run_that_never_ran_isnt_counted_with_the_others(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, bob, x)
    ran = old_run(c, app, monkeypatch, bob, x, task, title="Ran")
    with monkeypatch.context() as m:
        m.setattr(app.state.ideas, "covering", lambda *a, **k: [])
        no = c.post("/experiments", headers=H(bob), json={"thread": x["thread"], "title": "Declined", "minutes": 5, "code": code(),
                                                           "task": task}).json()["id"]
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='declined', finished=? WHERE id=?", (app.state.hypotheses.hub.now(), no))
    assert card(c, kob, x, hid)["count_ready"] == {"run": ran, "title": "Ran", "runs": 1}    # "and 1 more like it" would be false
    r = count(c, kob, hid, no)
    assert r.status_code == 400 and r.json()["detail"].startswith("That run never ran")
    r = count(c, kob, hid, ran)
    assert r.status_code == 200 and r.json()["counted"] == [ran]


def close_on_nothing(c, app, kob, x, hid):
    """The agent reports a run that stopped before its first number: every task on the idea has ended, none supported it,
    so the gates call it inconclusive with nothing counted."""
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Read the run that stopped.",
                                                               "hypothesis": hid}).json()["task"]["id"]
    app.state.tasks.finish("claudebob", n, "The run stopped on a setup check before training: nothing about the idea yet.", [],
                           finding="inconclusive")
    h = idea(c, kob, hid)
    assert h["status"] == "inconclusive" and h["gates"]["code"]["why"] == "not_run", h["status"]


def test_a_run_counts_toward_an_idea_closed_on_nothing(lab, monkeypatch):
    """Dec 20, lab_beddd498f4: the first run stopped on a rounding check, the next on a cloud shutdown, and the agent's
    reports closed the idea before its full run finished. Reopening didn't hold (nothing was pending), so the full run
    could not be counted and the locked test was never judged."""
    c, app, kob, bob, x, task = lab
    hid = lock(c, kob, x)
    close_on_nothing(c, app, kob, x, hid)
    run = old_run(c, app, monkeypatch, bob, x, task)
    assert card(c, kob, x, hid)["count_ready"] == {"run": run, "title": "Size fix, 3 seeds", "runs": 1}   # offered on the page
    r = count(c, kob, hid, run)
    assert r.status_code == 200 and r.json()["counted"] == [run], r.text
    assert card(c, kob, x, hid)["count_ready"] is None
    h = idea(c, kob, hid)
    assert h["gates"]["code"]["state"] == "pass" and h["gates"]["code"]["why"] == "pass", h["gates"]["code"]
    # open again, and judged by its run: not closed again by the old report while its other gates wait
    assert h["status"] == "testing" and h["reason"] is None, (h["status"], h["reason"])
    # a later run like it still counts toward it, the way it would toward any open test
    more = old_run(c, app, monkeypatch, bob, x, task, title="Size fix, again")
    assert card(c, kob, x, hid)["count_ready"]["run"] == more
    assert count(c, kob, hid, more).status_code == 200


def test_an_idea_with_numbers_or_a_persons_verdict_still_takes_no_run(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    hid = lock(c, kob, x)
    close_on_nothing(c, app, kob, x, hid)
    assert c.post(f"/hypotheses/{hid}/decide", headers=H(kob), json={"status": "inconclusive", "reason": "Parked."}).status_code == 200
    run = old_run(c, app, monkeypatch, bob, x, task)
    assert card(c, kob, x, hid)["count_ready"] is None
    r = count(c, kob, hid, run)
    assert r.status_code == 400 and "has its verdict" in r.json()["detail"]                   # a person decided it
    # and an idea whose own numbers closed it (the code gate failed) stays closed
    with app.state.store.ro() as db:
        h = db.execute("SELECT * FROM hypotheses WHERE id=?", (hid,)).fetchone()
        assert not app.state.ideas.closed_on_nothing(db, h)
        fake = dict(h); fake["decided_by"] = None; fake["gates"] = '{"code": {"state": "fail", "why": "wrong_way"}}'
        assert not app.state.ideas.closed_on_nothing(db, fake)


def lock_vs(c, tok, lab, base):
    r = c.post(f"/labs/{lab['id']}/hypotheses", headers=H(tok), json={
        "text": f"qwen beats {base} on the size fix loss", "metric": METRIC, "arm": "qwen", "baseline": base, "higher": False, "seeds": 3})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_counting_toward_a_reopened_idea_takes_the_run_from_no_other_test(lab, monkeypatch):
    """No picking: a head's count toward one idea is never a claim on the run against another test it measures, so a
    losing run can't be kept from that test by counting it somewhere else first."""
    c, app, kob, bob, x, task = lab
    a = lock_vs(c, kob, x, "own")
    close_on_nothing(c, app, kob, x, a)
    b = lock_vs(c, kob, x, "random")
    run = old_run(c, app, monkeypatch, bob, x, task, arms=(("qwen", 2.0), ("own", 2.5), ("random", 1.5)))   # a loss for b
    assert card(c, kob, x, b)["count_ready"]["run"] == run
    assert count(c, kob, a, run).status_code == 200
    assert card(c, kob, x, b)["count_ready"]["run"] == run                   # b still waits for it
    r = count(c, kob, b, run)
    assert r.status_code == 200 and r.json()["counted"] == [run], r.text
    assert idea(c, kob, b)["gates"]["code"]["why"] == "wrong_way"


def test_a_run_waiting_to_be_counted_keeps_its_idea_open(lab, monkeypatch):
    """The full run finished before the agent's report of an earlier stop: the test waits for it, so the report doesn't
    close the idea, and the run is offered to its head."""
    c, app, kob, bob, x, task = lab
    hid = lock(c, kob, x)
    run = old_run(c, app, monkeypatch, bob, x, task)
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Read the run that stopped.",
                                                               "hypothesis": hid}).json()["task"]["id"]
    app.state.tasks.finish("claudebob", n, "An earlier run stopped on a setup check.", [], finding="inconclusive")
    h = idea(c, kob, hid)
    assert h["status"] == "testing" and h["gates"]["code"]["why"] == "uncounted", (h["status"], h["gates"]["code"])
    assert card(c, kob, x, hid)["count_ready"]["run"] == run
    assert count(c, kob, hid, run).status_code == 200


def test_a_losing_run_shows_on_an_idea_closed_on_nothing(lab, monkeypatch):
    """No picking: a run that measures an idea closed on nothing holds it open as a run waiting to be counted, the way it
    would an open one, so its head can't count the runs that won and leave out the ones that lost."""
    c, app, kob, bob, x, task = lab
    hid = lock(c, kob, x)
    close_on_nothing(c, app, kob, x, hid)
    run = old_run(c, app, monkeypatch, bob, x, task, arms=(("qwen", 2.40), ("untouched", 2.31)))   # a loss
    h = idea(c, kob, hid)
    assert h["status"] == "testing" and h["gates"]["code"]["why"] == "uncounted", (h["status"], h["gates"]["code"])
    assert card(c, kob, x, hid)["count_ready"]["run"] == run


def test_an_idea_waiting_on_its_replication_isnt_closed_again_by_the_old_report(lab, monkeypatch):
    c, app, kob, bob, x, task = lab
    r = c.post(f"/labs/{x['id']}/hypotheses", headers=H(kob), json={
        "text": "With the size fix qwen's code loss stays below 2.0664", "metric": METRIC, "arm": "qwen", "bar_value": 2.0664,
        "higher": False, "seeds": 3, "bar": True})
    assert r.status_code == 200, r.text
    hid = r.json()["id"]
    close_on_nothing(c, app, kob, x, hid)
    assert count(c, kob, hid, old_run(c, app, monkeypatch, bob, x, task)).status_code == 200
    h = idea(c, kob, hid)
    assert h["status"] == "testing" and h["gates"]["code"]["why"] == "replicate" and h["reason"] is None, (h["status"], h["reason"])
    assert count(c, kob, hid, old_run(c, app, monkeypatch, bob, x, task, title="Size fix, again")).status_code == 200
