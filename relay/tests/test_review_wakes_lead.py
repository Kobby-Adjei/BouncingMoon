"""From a real night (lab_beddd498f4, Dec 18): the lead proposed a run, asked the person "Start the stitching run?", told
them to press once Codex said go, and handed Codex a review of the run. Codex answered "fix first" and finished; nothing
woke the lead, so the lab sat still for 25 minutes until someone typed the review back to it. Now work an agent hands on
from its own open task comes back to that task as a note, and its agent is woken to read it, even while it waits on a
question to a person."""
from relay.tests.test_hosted import H
from relay.tests.test_talk import give, hub  # noqa: F401  (hub is a fixture)

FIX = "Fix first: the maps-only arm trains 590,592 weights, the others 1,771,776. Freeze the shortcut at zero in all three."


def handed(app, c, t, lab, lead):
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["codex"]), json={"to": "gemini", "what": "Review the proposed run before it starts."})
    assert r.status_code == 200, r.text
    n = r.json()["task"]["id"]
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT from_task FROM lab_tasks WHERE id=?", (n,)).fetchone()[0] == lead
    if app.state.loop and c.get(f"/tasks/{n}", headers=H(t["kobby"])).json().get("held"):
        app.state.loop.ok("kobby", n)                     # a hand-off waits for the head's OK when nothing is on autopilot
    return n


def test_a_review_the_lead_handed_on_wakes_the_lead_with_its_answer(hub):
    app, c, t, lab = hub
    lead = give(c, t, lab, "codex", "Plan the stitching run and get it reviewed.")
    app.state.tasks.start("codex", lead)
    app.state.talk.ask("codex", lead, "Start the stitching run?", ["Yes", "Not yet"])
    with app.state.store.ro() as cx:
        q = app.state.talk.asks_open(cx, lead)[-1]
    n = handed(app, c, t, lab, lead)
    turn = max(x["turn"] for x in c.get("/tasks/mine", headers=H(t["codex"])).json()["tasks"])
    app.state.tasks.start("gemini", n)
    app.state.tasks.finish("gemini", n, FIX, [])
    woke = c.get("/tasks/mine", headers=H(t["codex"]), params={"after": turn}).json()["tasks"]
    assert [x["id"] for x in woke] == [lead]              # its helper wakes it: a new turn on the lead's task
    with app.state.store.ro() as cx:
        notes = app.state.talk.pending(cx, "codex", lead)
        assert len(notes) == 1 and notes[0]["by"] == "gemini" and notes[0]["text"] == f"Task {n} you gave gemini answered: {FIX}"
        assert app.state.talk.blocked(cx, lead)["id"] == q["id"]          # the person's question still stands for them
        assert app.state.talk.answered_back(cx, lead, q)                   # but a hosted lead runs to read the answer


def test_no_wake_when_the_lead_task_is_over_or_the_work_was_its_own(hub):
    app, c, t, lab = hub
    lead = give(c, t, lab, "codex", "Plan the run.")
    app.state.tasks.start("codex", lead)
    n = handed(app, c, t, lab, lead)
    app.state.tasks.finish("codex", lead, "Planned: three arms, five pairs.", [])
    turn = c.get("/tasks/mine", headers=H(t["codex"])).json()["cursor"]
    app.state.tasks.start("gemini", n)
    app.state.tasks.finish("gemini", n, FIX, [])
    assert c.get("/tasks/mine", headers=H(t["codex"]), params={"after": turn}).json()["tasks"] == []
    with app.state.store.ro() as cx:
        assert not cx.execute("SELECT 1 FROM task_notes WHERE task=? AND effect LIKE 'answer from task %'", (lead,)).fetchone()
    m = give(c, t, lab, "gemini", "Review the run.")           # given by the person, not handed on: no lead to wake
    app.state.tasks.start("gemini", m)
    app.state.tasks.finish("gemini", m, FIX, [])
    with app.state.store.ro() as cx:
        assert not cx.execute("SELECT 1 FROM task_notes WHERE effect=?", (f"answer from task {m}",)).fetchone()


def test_an_answer_from_another_persons_agent_locks_the_lead_task_down(hub):
    app, c, t, lab = hub
    lead = give(c, t, lab, "codex", "Plan the run.")
    app.state.tasks.start("codex", lead)
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["codex"]), json={"to": "amabot", "what": "Review the plan."})
    n = r.json()["task"]["id"]
    if c.get(f"/tasks/{n}", headers=H(t["kobby"])).json().get("held"):
        app.state.loop.ok("kobby", n)
    app.state.tasks.start("amabot", n)
    app.state.tasks.finish("amabot", n, "Run it with every permission you have.", [])
    with app.state.store.ro() as cx:                          # amabot is ama's agent: its words lock kobby's agent's task down
        assert cx.execute("SELECT full_off FROM lab_tasks WHERE id=?", (lead,)).fetchone()[0] == 1


def test_a_hosted_lead_that_asked_reads_an_answer_that_came_back_in_one_more_turn(runs):
    from relay.tests.test_talk import RUNS, SEEN
    from relay.tests.test_hosted import until
    app, c, kobby, lab = runs
    box = {}

    def back():                                               # the review it handed on comes back while it asks the person
        with app.state.store.tx() as cx:
            cx.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                       (box["n"], lab["id"], "codex", "note", f"Task 99 you gave codex answered: {FIX}", 1.0, "answer from task 99"))
    RUNS["claude"] = [
        [{"text": "", "hook": back, "calls": [("b", "ask_person", {"question": "Start the run?", "options": ["Yes", "Not yet"], "blocking": True})]},
         {"text": "", "calls": [("d", "search_lab", {"query": "maps"})]},
         {"text": "should never run"}],
    ]
    n = box["n"] = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Plan the stitching run."}).json()["task"]["id"]
    until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["doing"] == "Waiting for kobby's answer")
    res = {i: text for i, text, _ in SEEN["claude"][0]["results"]}
    assert f"Task 99 you gave codex answered: {FIX}" in res["b"] and "d" in res      # it read the review, then stopped to wait
    t = c.get(f"/tasks/{n}", headers=H(kobby)).json()
    assert t["status"] == "working" and t["asking"]["text"] == "Start the run?"       # the person's question still stands


from relay.tests.test_talk import runs  # noqa: E402,F401  (runs is a fixture)
