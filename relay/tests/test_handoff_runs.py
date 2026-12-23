"""A hand-off to read a run carries that run, even when its words leave the id out; it waits while the run is going and is
its owner's turn when the run ends; the agent is given the lab's runs by title; and nobody asks a person for a run id."""
import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    lead = c.post("/agents", headers=H(kob), json={"handle": "lead-bot"}).json()["token"]
    res = c.post("/agents", headers=H(kob), json={"handle": "reader-bot"}).json()["token"]
    x = c.post("/labs", headers=H(kob), json={"name": "Weights", "question": "Which layer?",
                                             "members": [{"handle": "lead-bot", "role": "lead"}, {"handle": "reader-bot", "role": "researcher"}]}).json()
    c.put(f"/labs/{x['id']}", headers=H(kob), json={"autopilot": True})
    e = c.post("/experiments", headers=H(kob), json={"thread": x["thread"], "title": "Pick the layer and the shrink", "minutes": 5, "code": "print(1)"}).json()
    with app.state.store.tx() as db:                  # going, as a long run is when its reader is handed the job
        db.execute("UPDATE experiments SET status='running', approved_by='kobby' WHERE id=?", (e["id"],))
    t = c.post(f"/labs/{x['id']}/tasks", headers=H(kob), json={"to": "lead-bot", "what": "Wrap up the data check"}).json()["task"]["id"]
    assert c.post(f"/tasks/{t}/start", headers=H(lead)).status_code == 200
    return c, app, kob, lead, res, x, e, t


def test_a_hand_off_to_read_results_carries_the_going_run_and_waits_for_it(lab):
    c, app, kob, lead, res, x, e, t = lab
    with app.state.store.tx() as db:
        out = app.state.tasks.give(db, "lead-bot", x["id"], "reader-bot", "Read the layer-pick results and say which layer to shrink.")
    n = out["task"]["id"]
    assert f"It reads run {e['id']}" in out["said"] and "starts when the run ends" in out["said"]
    with app.state.store.ro() as db:
        assert db.execute("SELECT run FROM lab_tasks WHERE id=?", (n,)).fetchone()["run"] == e["id"]
    r = c.post(f"/tasks/{n}/start", headers=H(res))          # not yet: the run hasn't ended
    assert r.status_code >= 400 and "still running" in r.text and "starts by itself when the run ends" in r.text
    with app.state.store.tx() as db:                          # the run ends: the reading task is its owner's turn now
        before = db.execute("SELECT turn FROM lab_tasks WHERE id=?", (n,)).fetchone()["turn"]
        db.execute("UPDATE experiments SET status='done', finished=1 WHERE id=?", (e["id"],))
        app.state.tasks.run_ended(db, db.execute("SELECT * FROM experiments WHERE id=?", (e["id"],)).fetchone(), "done", "finished")
        assert db.execute("SELECT turn FROM lab_tasks WHERE id=?", (n,)).fetchone()["turn"] > before
    ctx = c.post(f"/tasks/{n}/start", headers=H(res)).json()
    assert ctx["run"]["id"] == e["id"] and ctx["runs"][0]["title"] == "Pick the layer and the shrink"
    from relay.tasks import runs_text
    assert f"This task reads run {e['id']}" in runs_text(ctx) and "never ask a person for an id" in runs_text(ctx)


def test_running_other_code_is_not_reading_a_run(lab):
    c, app, kob, lead, res, x, e, t = lab
    with app.state.store.tx() as db:
        out = app.state.tasks.give(db, "lead-bot", x["id"], "reader-bot", "Run the checker fixes against the known-right answers.")
    assert "It reads run" not in out["said"] and out["task"].get("run") in (None, "")


def test_an_agent_cant_ask_a_person_for_a_run_id(lab):
    c, app, kob, lead, res, x, e, t = lab
    from relay.talk import TalkError
    with pytest.raises(TalkError) as no:
        app.state.talk.ask("lead-bot", t, "The run id didn't come through. Please paste the run id (it starts with ex_).")
    assert e["id"] in str(no.value) and "Pick the layer and the shrink" in str(no.value)
    from relay.tasks import TaskError
    with pytest.raises(TaskError) as stuck:                    # nor say it's stuck for one
        app.state.tasks.finish("lead-bot", t, "Can't go on without the run id.", [], stuck=True, ask="Which run id should I read?", options=["The latest"])
    assert e["id"] in str(stuck.value)
    assert app.state.talk.ask("lead-bot", t, "Run 3 or 5 seeds per arm?", ["3", "5"])     # an ordinary question still goes


def test_a_run_stopped_before_it_started_lets_its_reader_go(lab):
    c, app, kob, lead, res, x, e, t = lab
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='approved' WHERE id=?", (e["id"],))
        n = app.state.tasks.give(db, "lead-bot", x["id"], "reader-bot", "Read the layer-pick results.")["task"]["id"]
        before = db.execute("SELECT turn FROM lab_tasks WHERE id=?", (n,)).fetchone()["turn"]
    assert c.post(f"/experiments/{e['id']}/stop", headers=H(kob)).status_code == 200
    with app.state.store.ro() as db:
        assert db.execute("SELECT turn FROM lab_tasks WHERE id=?", (n,)).fetchone()["turn"] > before
    assert c.post(f"/tasks/{n}/start", headers=H(res)).status_code == 200


def test_the_run_list_goes_only_with_a_task_about_a_run(lab):
    c, app, kob, lead, res, x, e, t = lab
    with app.state.store.tx() as db:
        n = app.state.tasks.give(db, "lead-bot", x["id"], "reader-bot", "Draft the related-work paragraph.")["task"]["id"]
    ctx = c.post(f"/tasks/{n}/start", headers=H(res)).json()
    assert "runs" not in ctx                              # no tokens spent on runs it has nothing to do with


def test_the_id_guard_answers_only_your_own_task(lab):
    c, app, kob, lead, res, x, e, t = lab
    from relay.tasks import TaskError
    with pytest.raises(TaskError) as no:
        app.state.tasks.finish("reader-bot", t, "Stuck.", [], stuck=True, ask="Please paste the run id", options=["a", "b"])
    assert e["id"] not in str(no.value)


def test_a_hand_off_over_two_going_runs_waits_for_both(lab):
    c, app, kob, lead, res, x, e, t = lab
    e2 = c.post("/experiments", headers=H(kob), json={"thread": x["thread"], "title": "Full coding test", "minutes": 5, "code": "print(2)"}).json()
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='running', approved_by='kobby' WHERE id=?", (e2["id"],))
        out = app.state.tasks.give(db, "lead-bot", x["id"], "reader-bot", "Read the results of both full tests once they finish and give the verdicts.")
    n = out["task"]["id"]
    assert "starts when they end" in out["said"]

    def end(eid):
        with app.state.store.tx() as db:
            db.execute("UPDATE experiments SET status='done', finished=1 WHERE id=?", (eid,))
            app.state.tasks.run_ended(db, db.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone(), "done", "finished")
    end(e["id"])                                               # one ended: still waiting on the other
    assert c.post(f"/tasks/{n}/start", headers=H(res)).status_code >= 400
    end(e2["id"])
    assert c.post(f"/tasks/{n}/start", headers=H(res)).status_code == 200


def test_send_the_run_ids_is_refused_with_the_runs(lab):
    c, app, kob, lead, res, x, e, t = lab
    from relay.talk import TalkError
    with pytest.raises(TalkError) as no:
        app.state.talk.ask("lead-bot", t, "Please send the two run IDs (coding test and tool-calling test) once they have finished.")
    assert e["id"] in str(no.value)
    with pytest.raises(TalkError):
        app.state.talk.ask("lead-bot", t, "Please send the run ID of the tool-calling retry (the one tied to the new idea).")


def test_an_agent_can_hand_itself_a_step_that_waits_for_a_run(lab):
    c, app, kob, lead, res, x, e, t = lab
    from relay.tasks import TaskError
    with app.state.store.tx() as db:
        out = app.state.tasks.give(db, "lead-bot", x["id"], "lead-bot", f"Read {e['id']} when it finishes and lock the test.")
        assert "starts when the run ends" in out["said"]
    with pytest.raises(TaskError):                             # with nothing to wait for, it just does it
        with app.state.store.tx() as db:
            app.state.tasks.give(db, "lead-bot", x["id"], "lead-bot", "Write the summary.")


def test_a_run_sent_back_for_an_ok_no_longer_holds_its_reader(lab):
    """Dec 23: only a run that ends by itself (approved or running) holds a task. One sent back for another OK waits for a
    person, who isn't told a task waits on it, so its reader goes."""
    c, app, kob, lead, res, x, e, t = lab
    with app.state.store.tx() as db:
        n = app.state.tasks.give(db, "lead-bot", x["id"], "reader-bot", "Read the layer-pick results.")["task"]["id"]
        db.execute("UPDATE experiments SET status='proposed', started=NULL WHERE id=?", (e["id"],))   # sent back for another OK
    ctx = c.post(f"/tasks/{n}/start", headers=H(res)).json()
    from relay.tasks import runs_text
    assert ctx["run"]["status"] == "proposed" and "It hasn't run: it waits for a person's OK, so don't wait for it" in runs_text(ctx)


def test_a_hand_off_over_runs_that_wait_for_an_ok_or_were_declined_starts_now_and_says_why(lab):
    """Dec 23, task 1664: "It reads runs ex_142a32b8bb, ex_b7fd6eb4bc, not all ended: myclaudecode starts when they end."
    One waited for the person's OK (blocked by the cloud limit), the other was declined: it would never have started."""
    c, app, kob, lead, res, x, e, t = lab
    asks = c.post("/experiments", headers=H(kob), json={"thread": x["thread"], "title": "Second pass", "minutes": 5, "code": "print(2)"}).json()
    no = c.post("/experiments", headers=H(kob), json={"thread": x["thread"], "title": "Third pass", "minutes": 5, "code": "print(3)"}).json()
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='proposed' WHERE id=?", (asks["id"],))
        db.execute("UPDATE experiments SET status='declined' WHERE id=?", (no["id"],))
        out = app.state.tasks.give(db, "lead-bot", x["id"], "reader-bot", f"Read {asks['id']} and {no['id']} and compare them.")
    n = out["task"]["id"]
    assert "starts when" not in out["said"] and "not all ended" not in out["said"], out["said"]
    assert f"Run {asks['id']} (“Second pass”) waits for kobby's OK; run {no['id']} (“Third pass”) was declined, so they don't hold the task." in out["said"], out["said"]
    assert c.post(f"/tasks/{n}/start", headers=H(res)).status_code == 200      # nothing holds it
    with app.state.store.tx() as db:                    # with one going too: it waits for that one only, and says so
        out = app.state.tasks.give(db, "lead-bot", x["id"], "reader-bot", f"Read {e['id']} and {asks['id']} and compare them.")
    assert f"It reads run {e['id']} (“Pick the layer and the shrink”), still running: reader-bot starts when the run ends." in out["said"], out["said"]
    assert f"Run {asks['id']} (“Second pass”) waits for kobby's OK, so it doesn't hold the task." in out["said"], out["said"]
    assert c.post(f"/tasks/{out['task']['id']}/start", headers=H(res)).status_code >= 400


def test_plain_questions_about_run_ids_and_running_tests_are_left_alone():
    from relay.talk import ASKS_FOR_ID
    from relay.tasks import RUN_ABOUT
    assert not ASKS_FOR_ID.search("What is a run ID?")
    assert not ASKS_FOR_ID.search("Tell me what the run ID means")
    assert ASKS_FOR_ID.search("Please paste the run id of the coding test")
    assert not RUN_ABOUT.search("Run the full test suite and write a summary")
    assert RUN_ABOUT.search("Read the results and say what they show")
