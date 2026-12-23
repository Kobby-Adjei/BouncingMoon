"""From a real night (lab_beddd498f4, Dec 18): "recheck v5 (ex_4a4708c13f) before it runs" named the run, so its task waited
for the run to end (it reads runs it names), and the run waited for that review: Codex's helper was never woken. A review
of a run's code before it runs starts while the run waits for its OK. Since Dec 23 no task waits on a run that waits for
an OK (only a person ends that wait, and nothing told them): a task that reads its results starts too, and is told the run
hasn't run. Once the run is approved and going, a task that reads it waits for it to end."""
from relay.tests.test_hosted import H
from relay.tests.test_review_wakes_lead import proposed
from relay.tests.test_talk import give, hub  # noqa: F401  (hub is a fixture)


def woken(c, t, who="gemini"):
    return [x["id"] for x in c.get("/tasks/mine", headers=H(t[who]), params={"after": 0}).json()["tasks"]]


def test_no_task_waits_on_a_run_that_waits_for_its_ok_and_a_going_one_holds_them(hub):
    app, c, t, lab = hub
    run = proposed(c, t, lab, "Locked test v5")
    review = give(c, t, lab, "gemini", f"recheck v5 ({run}) before it runs: open its code with experiment_status code=true. say clean or what to fix")
    read = give(c, t, lab, "gemini", f"Read the output of {run} and say what it shows.")
    later = give(c, t, lab, "gemini", f"Review {run} when it ends: are the numbers right?")
    ids = woken(c, t)
    assert review in ids and read in ids and later in ids        # nothing holds them: the run waits for a person
    app.state.tasks.start("gemini", review)                   # it can start: nothing holds it
    with app.state.store.tx() as cx:                          # once the run is approved and going, a review of it waits as before
        cx.execute("UPDATE experiments SET status='running' WHERE id=?", (run,))
    k = give(c, t, lab, "gemini", f"Recheck {run} before it runs.")
    assert k not in woken(c, t)
