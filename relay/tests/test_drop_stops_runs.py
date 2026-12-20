"""A task taken back takes its waiting runs with it, and gets no new ones.

From the live notebook (Dec 20): kobby dropped task 1403. A minute later its agent proposed a new version of the task's run,
and the hub took it. The new version replaced the old one, so the old one showed as stopped, while the new one (110 cloud
minutes) still waited for an OK under a task nobody wanted any more. Dropping a task also left any of its runs that hadn't
started waiting for approval. Now a drop stops a task's runs as Stop does, and a dropped or stopped task gets no new runs.
"""
from relay.tests.test_locked_test_covers_run import CODE, H, lab  # noqa: F401


def propose(c, tok, x, task, **more):
    return c.post("/experiments", headers=H(tok), json={"thread": x["thread"], "title": "a run", "minutes": 5, "code": CODE,
                                                        "task": task, **more})


def status(app, eid):
    with app.state.store.ro() as db:
        return db.execute("SELECT status FROM experiments WHERE id=?", (eid,)).fetchone()["status"]


def test_dropping_a_task_stops_its_runs_that_wait_for_an_ok(lab):
    c, app, kob, bob, x, task = lab
    r = propose(c, bob, x, task)
    assert r.status_code == 200, r.text
    eid = r.json()["id"]
    assert status(app, eid) == "proposed"
    d = c.post(f"/tasks/{task}/drop", headers=H(kob))
    assert d.status_code == 200, d.text
    assert status(app, eid) == "stopped"
    a = c.post(f"/experiments/{eid}/approve", headers=H(kob), json={})
    assert a.status_code != 200 or status(app, eid) == "stopped", a.text


def test_a_dropped_task_gets_no_new_run_and_its_old_run_is_left_as_it_was(lab):
    c, app, kob, bob, x, task = lab
    first = propose(c, bob, x, task).json()["id"]
    c.post(f"/tasks/{task}/drop", headers=H(kob))
    r = propose(c, bob, x, task)
    assert r.status_code == 400 and "taken back" in r.text, r.text
    r = propose(c, bob, x, task, replaces=first)          # a new version of its run is refused too, and changes nothing
    assert r.status_code == 400 and "taken back" in r.text, r.text
    with app.state.store.ro() as db:
        n = db.execute("SELECT COUNT(*) FROM experiments WHERE task=?", (task,)).fetchone()[0]
    with app.state.store.ro() as db:                      # the refused new version wrote nothing (the old run isn't "replaced")
        e = db.execute("SELECT error, replaces FROM experiments WHERE id=?", (first,)).fetchone()
    assert n == 1 and status(app, first) == "stopped" and not e["error"], dict(e)


def test_dropping_a_finished_task_leaves_its_runs_going(lab):
    c, app, kob, bob, x, task = lab
    eid = propose(c, bob, x, task).json()["id"]           # it may count toward an idea in its own right
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (task,))
    c.post(f"/tasks/{task}/drop", headers=H(kob))
    assert status(app, eid) == "proposed"


def test_the_drop_says_its_runs_wont_run(lab):
    c, app, kob, bob, x, task = lab
    propose(c, bob, x, task)
    c.post(f"/tasks/{task}/drop", headers=H(kob))
    with app.state.store.ro() as db:
        said = db.execute("SELECT text FROM lab_events WHERE ref=? ORDER BY rowid DESC LIMIT 1", (str(task),)).fetchone()
    assert said and "won't run" in said[0], said


def test_a_stopped_task_gets_no_new_run_until_it_is_resumed(lab):
    c, app, kob, bob, x, task = lab
    s = c.post(f"/tasks/{task}/stop", headers=H(kob))
    assert s.status_code == 200, s.text
    r = propose(c, bob, x, task)
    assert r.status_code == 400 and "stopped" in r.text, r.text


def test_dropping_a_task_tells_its_running_run_to_stop(lab):
    c, app, kob, bob, x, task = lab
    eid = propose(c, bob, x, task).json()["id"]
    with app.state.store.tx() as db:                      # as if approved and started on its machine
        db.execute("UPDATE experiments SET status='running' WHERE id=?", (eid,))
    c.post(f"/tasks/{task}/drop", headers=H(kob))
    with app.state.store.ro() as db:
        e = db.execute("SELECT status, stop_requested FROM experiments WHERE id=?", (eid,)).fetchone()
    assert e["status"] == "running" and e["stop_requested"] == 1  # its machine ends it, keeping what it printed
