"""A plan on a cell shows where its results went, and a "running it now" answer in Your questions is followed there.

From lab_beddd498f4 (Dec 18): claudebob posted 8 rotation fixes as a checklist and started a run. The run crashed, the
work was handed on and run again, and the result came in three cells later; the plan's cell still said "To do" for all
eight. The hub follows the runs a task started, the tasks it handed on, and the tasks that read those runs, and the
latest one with a real result is where the plan's results went (notebook.Followed).
"""
from relay.tests.test_persons_word import H, cell, give, hub, mcp  # noqa: F401  (hub is a fixture)


def run(c, t, lab, who, n, title):
    r = c.post("/experiments", headers=H(t[who]), json={"thread": lab["thread"], "title": title, "minutes": 5, "code": "print(1)", "task": n})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def end(app, eid, status):
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status=?, finished=?, exit_code=? WHERE id=?",
                   (status, app.state.tasks.hub.now(), 0 if status == "done" else 1, eid))
        x = db.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
        app.state.tasks.run_ended(db, x, status, "finished" if status == "done" else "failed")
        return db.execute("SELECT id FROM lab_tasks WHERE run=? ORDER BY id DESC LIMIT 1", (eid,)).fetchone()["id"]


def finish(c, t, n, who, result):
    with_ = c.post(f"/tasks/{n}/start", headers=H(t[who]))
    assert with_.status_code == 200, with_.text
    r = c.post(f"/tasks/{n}/finish", headers=H(t[who]), json={"result": result})
    assert r.status_code == 200, r.text


def story(hub):
    """Task A posts a plan and starts run X, which fails. Task B, handed on from A, runs it again as run Y. Task C reads
    Y and has the real result."""
    app, c, t, lab = hub
    a = give(c, t, lab, what="So in essence rotation is getting us closer. Why is it working?")
    assert c.post(f"/tasks/{a}/start", headers=H(t["lead"])).status_code == 200
    c.post(f"/tasks/{a}/reply", headers=H(t["kobby"]), json={"text": "Which part of the rotation does the work?"})
    text, bad = mcp(c, t["lead"], "show", {"task": a, "blocks": [{"type": "checklist", "title": "8 fixes side by side",
                                                                  "items": [{"text": "Rotate the input"}, {"text": "Rotate the output"}]}]})
    assert not bad, text
    x = run(c, t, lab, "lead", a, "Eight rotation fixes")
    with app.state.store.tx() as db:
        b = app.state.tasks.give(db, "lead", lab["id"], "doubter", "Run the eight fixes again at full precision if the first run crashes.",
                                 from_task=a)["task"]["id"]
        db.execute("UPDATE lab_tasks SET held=NULL WHERE id=?", (b,))
    assert c.post(f"/tasks/{a}/finish", headers=H(t["lead"]), json={"result": "Running the eight fixes now; results come in on run X."}).status_code == 200
    rx = end(app, x, "failed")                       # X crashes: its reading says so, which is no result
    finish(c, t, rx, "lead", "Run X crashed: out of memory at half precision.")
    assert c.post(f"/tasks/{b}/start", headers=H(t["doubter"])).status_code == 200
    y = run(c, t, lab, "doubter", b, "Eight rotation fixes, full precision")
    assert c.post(f"/tasks/{b}/finish", headers=H(t["doubter"]), json={"result": "Rerunning at full precision as run Y."}).status_code == 200
    cc = end(app, y, "done")
    finish(c, t, cc, "doubter", "Rotating the output as well as the input closes about 82% of the damage.\nSize was never the problem.")
    return app, c, t, lab, a, b, cc


def test_a_plan_whose_work_went_on_elsewhere_links_to_where_its_results_came_in(hub):
    app, c, t, lab, a, b, cc = story(hub)
    x = cell(c, t, lab, "task", a)
    r = x["results_in"]
    assert r["cell"] == f"t{cc}" and r["task"] == cc
    assert r["line"] == "Rotating the output as well as the input closes about 82% of the damage."
    assert r["failed"] == 1 and r["runs"] == 2
    assert x["shows"][0]["blocks"][0]["type"] == "checklist"            # the plan is still there, to fold under it


def test_a_plan_with_nothing_after_it_and_a_cell_with_no_plan_say_nothing(hub):
    app, c, t, lab = hub
    a = give(c, t, lab)
    assert c.post(f"/tasks/{a}/start", headers=H(t["lead"])).status_code == 200
    mcp(c, t["lead"], "show", {"task": a, "blocks": [{"type": "checklist", "items": [{"text": "One test"}]}]})
    assert c.post(f"/tasks/{a}/finish", headers=H(t["lead"]), json={"result": "The plan: one test."}).status_code == 200
    assert cell(c, t, lab, "task", a).get("results_in") is None
    n = give(c, t, lab, what="Read the paper.")
    finish(c, t, n, "lead", "It says so.")
    assert "results_in" not in cell(c, t, lab, "task", n)


def test_a_reading_of_a_failed_run_is_never_where_the_results_went(hub):
    app, c, t, lab = hub
    a = give(c, t, lab)
    assert c.post(f"/tasks/{a}/start", headers=H(t["lead"])).status_code == 200
    mcp(c, t["lead"], "show", {"task": a, "blocks": [{"type": "checklist", "items": [{"text": "One run"}]}]})
    x = run(c, t, lab, "lead", a, "One run")
    assert c.post(f"/tasks/{a}/finish", headers=H(t["lead"]), json={"result": "Running it now."}).status_code == 200
    finish(c, t, end(app, x, "failed"), "lead", "It crashed.")
    assert cell(c, t, lab, "task", a).get("results_in") is None


def test_your_question_answered_with_running_it_now_gets_the_result_where_the_work_ended(hub):
    app, c, t, lab, a, b, cc = story(hub)
    got = c.get(f"/labs/{lab['id']}/questions", headers=H(t["kobby"])).json()
    q = next(x for x in got["items"] if x["text"] == "Which part of the rotation does the work?")
    ans = q["answer"]
    assert ans["how"] == "followed" and ans["cell"] == f"t{cc}" and ans["by"] == "doubter"
    assert ans["text"].startswith("Rotating the output as well as the input closes about 82%")
    assert ans["first"].startswith("Running the eight fixes now")
    assert q["cell"] == f"t{a}"                                      # still asked where it was asked



def test_a_reading_that_also_waited_on_a_failed_run_is_no_result(hub):
    app, c, t, lab, a, b, cc = story(hub)
    from relay.notebook import Followed
    with app.state.store.ro() as db:
        assert Followed(db, lab["id"]).where(a)["task"] == cc
    with app.state.store.tx() as db:                  # C also waited on the run that crashed: its result can't stand
        x = db.execute("SELECT id FROM experiments WHERE status='failed' ORDER BY rowid LIMIT 1").fetchone()["id"]
        db.execute("INSERT OR IGNORE INTO task_waits(task, run) VALUES (?,?)", (cc, x))
    with app.state.store.ro() as db:
        w = Followed(db, lab["id"]).where(a)
    assert w is None or w["task"] != cc
