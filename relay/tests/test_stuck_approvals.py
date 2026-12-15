"""An Approve that has nothing left to approve clears instead of refusing. Live (Dec 15): Kobby pressed Approve under a
finished wrap-up 14 times (refused: its step had moved on, and nothing recorded the press, so it came back), locked a draft
the hub had made from a run whose idea was already saved 7 times, and approved runs already under way."""
from relay.tests.test_experiments import lab, propose  # noqa: F401  (lab is a fixture)
from relay.tests.test_hosted import H
from relay.tests.test_talk import cell, hub, reply  # noqa: F401  (hub is a fixture)

ASKS = "The step's work is done.\nNeeds from you: approve the run on the bigger model."


def finished(app, c, t, lab, result=ASKS):
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Wrap up the step."}).json()["task"]["id"]
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, result, [])
    return n


def test_a_finished_wrap_up_from_a_step_that_is_over_asks_nothing_and_its_approve_settles(hub):
    app, c, t, lab = hub
    n = finished(app, c, t, lab)
    with app.state.store.tx() as cx:                         # it wrapped up step 1; the notebook is on step 2 now
        cx.execute("UPDATE lab_tasks SET purpose='wrapup', step=0 WHERE id=?", (n,))
    assert cell(c, t, lab, n)["closing_ask"]                 # while its step is on, it asks
    with app.state.store.tx() as cx:
        cx.execute("UPDATE labs SET step=1 WHERE id=?", (lab["id"],))
    assert "closing_ask" not in cell(c, t, lab, n)            # over: no Approve that can't do anything
    r = reply(c, t, n, "Approve")                             # a press from a page drawn before: settled, said, not refused
    assert r.status_code == 200 and r.json()["did"] == "settled"
    assert r.json()["said"].startswith("Nothing left to approve here. Task") and "coordinated step 1" in r.json()["said"]
    assert reply(c, t, n, "Approve").status_code == 200       # pressed again: the same answer, never an error
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"] == "done"   # not reopened
    assert any(e["effect"] == "nothing left to approve" for e in cell(c, t, lab, n)["thread"])
    # anything but an approval still says why it can't be sent back
    r = reply(c, t, n, "Redo the summary with the new numbers.")
    assert r.status_code == 400 and "coordinated step 1" in r.json()["detail"]


def test_a_finished_task_whose_step_is_on_still_asks_and_its_approve_still_acts(hub):
    app, c, t, lab = hub
    n = finished(app, c, t, lab, "The pilot worked.\nNeeds from you: approve the full run on 12 clips.")
    assert cell(c, t, lab, n)["closing_ask"]["text"].startswith("Needs from you: approve")
    assert reply(c, t, n, "Approve").json()["did"] == "go"


def test_approving_a_run_already_under_way_or_ended_answers_so_and_an_agent_is_still_refused(lab):
    c, app, t, thread = lab
    x = propose(c, t, thread)
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={}).status_code == 200
    r = c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={})   # a second press, or a stale card
    assert r.status_code == 200 and r.json()["already"] and r.json()["said"].startswith("Already approved")
    assert r.json()["id"] == x["id"]
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(t["claude"]), json={}).status_code == 400   # a person's press only
    y = propose(c, t, thread, title="Another")
    assert c.post(f"/experiments/{y['id']}/decline", headers=H(t["kobby"]), json={}).status_code == 200
    r = c.post(f"/experiments/{y['id']}/approve", headers=H(t["kobby"]), json={})
    assert r.status_code == 200 and r.json()["said"] == "Nothing to approve: it declined."
    assert c.post("/experiments/ex_nope/approve", headers=H(t["kobby"]), json={}).status_code == 400


def test_a_run_that_counts_toward_an_idea_gets_no_draft_and_linking_one_puts_its_draft_away(hub):
    app, c, t, lab = hub
    code = "print('METRIC name=accuracy value=0.5 seed=1 arm=new')\nprint('METRIC name=accuracy value=0.4 seed=1 arm=current')"
    with app.state.store.tx() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
        did = app.state.ideas.for_run(cx, "codex", row, "code_run:1", code)
        assert did and cx.execute("SELECT status FROM idea_drafts WHERE id=?", (did,)).fetchone()["status"] == "ready"
        hid = app.state.hypotheses.propose(cx, "kobby", lab["id"], "The new way scores higher accuracy", None, False,
                                           {"metric": "accuracy", "arm": "new", "baseline": "current", "higher": True, "seeds": 3})["id"]
        app.state.hypotheses.link_run(cx, "kobby", row, hid, "code_run:1")
        assert cx.execute("SELECT status FROM idea_drafts WHERE id=?", (did,)).fetchone()["status"] == "dropped"
        assert app.state.ideas.for_run(cx, "codex", row, "code_run:1", code) is None      # counted already: no copy
