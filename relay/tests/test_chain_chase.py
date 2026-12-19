"""The chain keeps chasing (relay/chain.py): a question's answer follows the work it started, a partial answer raises
"where is the missing part?", a limit that stops the chain shows in Needs you, and a lead splits a question into parts
whose results come back to it. Connected agents only: nothing runs but the test."""
from relay.chain import EXPLAINS, missing_part
from relay.tests.test_chain import H, call, chain, give, hub, new_lab, q, text  # noqa: F401  (hub: a fixture)

ROT = [{"text": "Does rotation line the copies up well enough?", "why": "Reordering only moved whole channels."}]


def on_q2(c, app, head, toks, lab):
    """The lead finishes the notebook's first task raising question 2, and the head says Go: its task, for cc."""
    n = give(c, head, lab)
    assert not call(c, toks["cc"], "finish_task", {"task": n, "result": "Reordering helps a little.", "lesson": "x", "raises": ROT}).get("isError")
    x = c.post(f"/questions/{q(chain(c, head, lab), '2')['id']}/go", headers=H(head)).json()
    call(c, toks["cc"], "start_task", {"task": x["task"]})
    return x["task"]


def test_a_partial_answer_is_read_deterministically():
    assert missing_part("Rotating the output as well as the input closes about 82% of the damage.") == "Where is the missing 18%?"
    assert missing_part("Yes, it recovers 64.5 % of the gap on seed 2.") == "Where is the missing 35.5%?"
    assert missing_part("Mostly: the late layers line up, the early ones don't.") == "What explains the rest?"
    assert missing_part("It partly holds.") == "What explains the rest?"
    assert missing_part("Accuracy is 45% on the test set.") is None            # a share with nothing it closes isn't partial
    assert missing_part("It closes 100% of the damage.") is None
    assert missing_part("No. It hurts at every strength.") is None
    assert EXPLAINS.match("Where is the missing 18%?") and EXPLAINS.match("What explains the rest?")


def test_a_later_result_in_the_work_a_question_started_answers_it_and_asks_for_the_rest(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    t2 = on_q2(c, app, head, toks, lab)
    # while on it, the lead hands the rotation run to cx (a part of the question), then gives up on its own approach
    r = call(c, toks["cc"], "give_task", {"lab": lab["id"], "to": "cx", "what": "Rotate both sides and measure the damage closed."})
    assert not r.get("isError"), text(r)
    part = r["structuredContent"]["id"]
    assert c.post(f"/tasks/{part}/ok", headers=H(head), json={}).status_code == 200     # autopilot off: a hand-off waits for the head
    r = call(c, toks["cc"], "finish_task", {"task": t2, "result": "Rotating one side didn't help.", "dead_end": True,
                                            "lesson": "One-sided rotation isn't enough."})
    assert not r.get("isError"), text(r)
    assert q(chain(c, head, lab), "2")["state"] == "failed"
    # the part finds 82%: question 2 follows it (answered, with its answer and lesson), and asks where the other 18% is
    r = call(c, toks["cx"], "finish_task", {"task": part, "result": "Yes, mostly: rotating both sides closes about 82% of the damage.",
                                            "lesson": "The output's direction was off, not its size."})
    assert not r.get("isError"), text(r)
    v = chain(c, head, lab)
    two = q(v, "2")
    assert two["state"] == "answered" and two["answer"].startswith("Yes, mostly") and two["lesson"].startswith("The output's direction")
    kid = next(x for x in v["questions"] if x["parent"] == two["id"] and x["text"] == "Where is the missing 18%?")
    assert kid["state"] == "queued" and kid["rank"] == -1 and v["next"] == kid["id"]       # it goes first
    assert part in v["explore_tasks"]                        # the part's runs are exploring, like the question's own
    # the lead heard the part's result on its own task, as a note
    with app.state.store.ro() as db:
        note = db.execute("SELECT text FROM task_notes WHERE task=? AND kind='note'", (t2,)).fetchone()
    assert note and f"task {part}, cx" in note["text"] and "82%" in note["text"]
    # its task tells the lead to answer it with one batched run that loops over the variants
    x = c.post(f"/questions/{kid['id']}/go", headers=H(head)).json()
    brief = c.get(f"/tasks/{x['task']}", headers=H(head)).json()["brief"]
    assert "one batched run that loops over the variants" in brief and "METRIC line per variant" in brief
    # asked once: a second partial answer on question 2 doesn't add another
    with app.state.store.tx() as db:
        lab_row = db.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
        assert app.state.chain.chase_rest(db, lab_row, db.execute("SELECT * FROM questions WHERE id=?", (two["id"],)).fetchone(), "cc") is None


def test_work_given_on_is_followed_too_and_an_older_result_never_overwrites(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    t2 = on_q2(c, app, head, toks, lab)
    r = call(c, toks["cc"], "give_task", {"lab": lab["id"], "to": "cx", "what": "Rotate both sides."})
    part = r["structuredContent"]["id"]
    call(c, toks["cc"], "finish_task", {"task": t2, "result": "Handed the rotation to cx.", "lesson": "Wait for cx."})
    # the part is taken back and given on to cc: the new task is still in question 2's work
    m = c.post(f"/tasks/{part}/reassign", headers=H(head), json={"to": "cc"}).json()["task"]["id"]
    call(c, toks["cc"], "start_task", {"task": m})          # it reads the handover note first
    r = call(c, toks["cc"], "finish_task", {"task": m, "result": "Both-side rotation closes 70% of the damage.", "lesson": "Direction matters."})
    assert not r.get("isError"), text(r)
    v = chain(c, head, lab)
    assert q(v, "2")["answer"].startswith("Both-side rotation closes 70%")
    assert any(x["text"] == "Where is the missing 30%?" for x in v["questions"])


def test_a_limit_that_stops_the_chain_shows_in_needs_you_with_one_tap(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    c.put(f"/labs/{lab['id']}", headers=H(head), json={"autopilot": True})
    n = give(c, head, lab)
    raises = [{"text": "Does rotation help?"}, {"text": "Does it hold on seeds 3 to 5?"},
              {"text": "Does a larger Pythia match?", "needs": "a GPU for about 40 min and $1.50 of model calls"}]
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Reordering helps a little.", "lesson": "x", "raises": raises})
    w = [x for x in chain(c, head, lab)["questions"] if x["state"] == "working"][0]
    with app.state.store.tx() as db:                         # the chain ran 202 minutes of its 120
        db.execute("UPDATE chain_limits SET started=? WHERE lab=?", (app.state.chain.hub.now() - 202 * 60, lab["id"]))
    call(c, toks["cc"], "finish_task", {"task": w["task"], "result": "No.", "lesson": "y"})
    v = chain(c, head, lab)
    assert v["blocked"]["kind"] == "time" and not any(x["state"] == "working" for x in v["questions"])
    items = c.get("/me/needs", headers=H(head)).json()["items"]
    row = next(x for x in items if x["id"].startswith("chain:"))
    assert row["text"] == "The question chain stopped at its own 2-hour time limit. 2 questions wait."
    lim = c.get(f"/labs/{lab['id']}/notebook", headers=H(head)).json()["chain"]["limit"]
    assert lim["kind"] == "time" and lim["hours"] == 2 and lim["waiting"] == 2 and lim["minutes"] == 40 and lim["dollars"] == 1.5
    # Add 2 hours is the chain's own keep-going: the next question starts, and the row is gone
    x = c.post(f"/labs/{lab['id']}/chain/keep-going", headers=H(head), json={"limit": "time"}).json()
    assert x["picked"]["question"] == "3"
    assert not any(x["id"].startswith("chain:") for x in c.get("/me/needs", headers=H(head)).json()["items"])
    # not pressing leaves it paused: paused by the head is not a limit, and says nothing in Needs you
    c.put(f"/labs/{lab['id']}/chain", headers=H(head), json={"paused": True})
    assert c.get(f"/labs/{lab['id']}/notebook", headers=H(head)).json()["chain"]["limit"] is None


def test_a_lead_splits_a_question_into_parts_that_report_back_and_only_it_moves_the_step(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    t2 = on_q2(c, app, head, toks, lab)
    parts = []
    for what in ("Which layer and part leak the most.", "Reorder MLP neurons, rotate the main path.", "Seeds 3 to 5 and a larger model."):
        r = call(c, toks["cc"], "give_task", {"lab": lab["id"], "to": "cc" if "MLP" in what or "leak" in what else "cx", "what": what})
        assert not r.get("isError"), text(r)                 # a connected lead may give parts to itself: it runs its own sub-agents
        parts.append(r["structuredContent"]["id"])
    r = call(c, toks["cc"], "give_task", {"lab": lab["id"], "to": "cx", "what": "A fourth part."})
    assert r.get("isError") and "already has 3 parts working" in text(r)
    cell = next(x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(head)).json()["cells"] if x.get("task") == t2)
    assert cell["question"]["label"] == "2" and [h["task"] for h in cell["helpers"]] == parts
    # a part can't move the step on: only the lead gathers and signs off
    r = call(c, toks["cx"], "next_step", {"task": parts[2]})
    assert r.get("isError") and f"only cc gathers the parts" in text(r)
    # a part's result reaches the lead on its next call, as a note on its task
    for p in parts[:2]:
        assert c.post(f"/tasks/{p}/ok", headers=H(head), json={}).status_code == 200
    call(c, toks["cc"], "start_task", {"task": parts[0]})
    r = call(c, toks["cc"], "finish_task", {"task": parts[0], "result": "Layer 4's MLP leaks the most.", "lesson": "MLPs leak."})
    assert f"Note from relay on task {t2}: Part (task {parts[0]}, cc) found: Layer 4's MLP leaks the most." in text(r)
    with app.state.store.ro() as db:
        assert db.execute("SELECT 1 FROM lab_tasks WHERE id=? AND status='working'", (t2,)).fetchone()   # the lead's task is still its


def test_a_stopped_lead_hands_out_no_parts(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    t2 = on_q2(c, app, head, toks, lab)
    assert c.post(f"/tasks/{t2}/stop", headers=H(head)).status_code == 200
    r = call(c, toks["cc"], "give_task", {"lab": lab["id"], "to": "cx", "what": "Seeds 3 to 5.", "task": t2})
    assert r.get("isError") and (f"Task {t2} isn't running" in text(r) or f"stopped task {t2}" in text(r))
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM lab_tasks WHERE from_task=?", (t2,)).fetchone()
    from relay.tasks import TaskError                          # the hub refuses it too, whatever path asks
    import pytest
    with pytest.raises(TaskError, match="isn't running"):
        with app.state.store.tx() as db:
            app.state.tasks.give(db, "cc", lab["id"], "cx", "Seeds 3 to 5.", from_task=t2)
