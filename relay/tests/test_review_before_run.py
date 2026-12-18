"""From a real night (lab_beddd498f4, Dec 18): "recheck v5 (ex_4a4708c13f) before it runs" named the run, so its task waited
for the run to end (it reads runs it names), and the run waited for that review: Codex's helper was never woken. A review
of a run's code before it runs now starts while the run waits for its OK; reading a run's results still waits for it."""
from relay.tests.test_hosted import H
from relay.tests.test_review_wakes_lead import proposed
from relay.tests.test_talk import give, hub  # noqa: F401  (hub is a fixture)


def woken(c, t, who="gemini"):
    return [x["id"] for x in c.get("/tasks/mine", headers=H(t[who]), params={"after": 0}).json()["tasks"]]


def test_a_review_before_the_run_starts_while_the_run_waits_and_reading_it_waits(hub):
    app, c, t, lab = hub
    run = proposed(c, t, lab, "Locked test v5")
    review = give(c, t, lab, "gemini", f"recheck v5 ({run}) before it runs: open its code with experiment_status code=true. say clean or what to fix")
    read = give(c, t, lab, "gemini", f"Read the output of {run} and say what it shows.")
    later = give(c, t, lab, "gemini", f"Review {run} when it ends: are the numbers right?")
    ids = woken(c, t)
    assert review in ids and read not in ids and later not in ids
    app.state.tasks.start("gemini", review)                   # it can start: nothing holds it
    with app.state.store.tx() as cx:                          # once the run is approved and going, a review of it waits as before
        cx.execute("UPDATE experiments SET status='running' WHERE id=?", (run,))
    k = give(c, t, lab, "gemini", f"Recheck {run} before it runs.")
    assert k not in woken(c, t)


def test_which_words_mean_before_the_run():
    from relay.tasks import AFTER_RUN, BEFORE_RUN
    before = lambda w: bool(BEFORE_RUN.search(w)) and not AFTER_RUN.search(w)
    for w in ("recheck v5 (ex_4a4708c13f) before it runs: open its code with experiment_status code=true",
              "Recheck the v4 stitching run (ex_4e4ba83d2a, waiting for approval) against your v3 timer finding",
              "Before kobby approves it, poke holes in the proposed stitching run ex_a582e9a12e",
              "Inspect the code of ex_abcdef before execution", "Check ex_abcdef before we run it"):
        assert before(w), w
    for w in ("Review the results of ex_abcdef", "Recheck the output of ex_abcdef after it has finished",
              "Read the layer-pick results.", "Review ex_abcdef when it ends: are the numbers right?"):
        assert not before(w), w
