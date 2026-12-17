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
