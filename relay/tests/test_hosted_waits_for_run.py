"""A hosted agent's task that reads a run still to come waits for it (the run's end wakes it); it isn't marked stuck."""
from relay.tests.test_hosted import H, SCRIPT, give, lab, setup, until  # noqa: F401  (lab: fixture)


def test_a_hosted_task_that_reads_a_run_still_to_come_waits_and_runs_when_it_ends(lab):
    c, app, kobby = lab
    SCRIPT["claude"] = [{"text": "Read it.", "calls": [("t1", "finish_task", {"result": "The 100% level gives 246/500."})]}]
    labx = setup(c, kobby)
    e = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Step-by-step restore",
                                                        "minutes": 5, "code": "print(1)"}).json()
    with app.state.store.tx() as db:                              # approved: a run that ends by itself (one waiting for an OK holds nothing)
        assert db.execute("SELECT status FROM experiments WHERE id=?", (e["id"],)).fetchone()["status"] == "proposed"
        db.execute("UPDATE experiments SET status='approved', approved_by='kobby' WHERE id=?", (e["id"],))
    n = give(c, kobby, labx, f"Once run {e['id']} finishes, read its output and report.")["task"]["id"]
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET run=? WHERE id=?", (e["id"], n))
    app.state.hosted.enqueue(n)
    t = until(lambda: (lambda x: x if (x.get("doing") or "").startswith("Waiting for run") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["status"] == "waiting" and e["id"] in t["doing"]
    app.state.hosted.enqueue(n)                                   # a person's OK or reply wakes it again: still no crash
    import time; time.sleep(0.5)
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "waiting"
    with app.state.store.tx() as db:                              # the run ends: its reader runs
        db.execute("UPDATE experiments SET status='done', finished=1 WHERE id=?", (e["id"],))
        app.state.tasks.run_ended(db, db.execute("SELECT * FROM experiments WHERE id=?", (e["id"],)).fetchone(), "done", "finished")
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()), 10)
    assert t["result"].startswith("The 100% level")


def test_a_run_that_ends_just_as_the_start_is_refused_still_runs_its_reader(lab, monkeypatch):
    c, app, kobby = lab
    SCRIPT["claude"] = [{"text": "Read it.", "calls": [("t1", "finish_task", {"result": "Read the run."})]}]
    labx = setup(c, kobby)
    e = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Restore", "minutes": 5, "code": "print(1)"}).json()
    from relay.tasks import TaskError
    real, raced = app.state.tasks.start, []

    def start(me, n, *a, **k):                                    # refused while the run is going, then it ends at once
        if not raced:
            raced.append(n)
            with app.state.store.tx() as db:
                db.execute("UPDATE experiments SET status='done', finished=1 WHERE id=?", (e["id"],))
            raise TaskError(f"Task {n} reads run {e['id']}, which is still proposed.")
        return real(me, n, *a, **k)
    monkeypatch.setattr(app.state.tasks, "start", start)
    n = give(c, kobby, labx, "Report on the restore run.")["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()), 10)
    assert raced and t["status"] == "done" and t["result"] == "Read the run."
