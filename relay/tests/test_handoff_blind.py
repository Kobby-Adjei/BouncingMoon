"""In a blind step, the run list a task gets and the runs a hand-off waits on leave out another member's hidden run."""
from relay.tests.test_blind_runs import blind_run, own_task
from relay.tests.test_experiments import H, lab, tool  # noqa: F401  (lab is a fixture)


def test_a_blind_steps_hidden_run_stays_out_of_the_run_list_and_the_wait(lab):
    c, app, t, thread = lab
    n, ex = blind_run(c, t, thread)
    own_task(c, t, thread)
    with app.state.store.ro() as db:
        labd = db.execute("SELECT * FROM labs WHERE id=? OR thread=?", (thread, thread)).fetchone()
        assert ex not in [x["id"] for x in app.state.tasks.lab_runs(db, labd, "codex")]
        assert ex in [x["id"] for x in app.state.tasks.lab_runs(db, labd, "kobby")]
        assert app.state.tasks.handed_runs(db, labd, f"Read the results of {ex}.", "codex") == []
    out = tool(c, t["codex"], "start_task", {"task": own_task(c, t, thread)})
    assert ex not in out["content"][0]["text"]
