"""An agent's question to a person always waits, nothing closes it silently, and Your questions lists what the person
asked, with where each was answered.

From lab_beddd498f4 (Dec 18): claudebob asked kobby, without blocking, "How close to the model's own layer counts as a
pass?", then picked 80% itself and locked the test; two other questions were closed with no answer and no word. Working
with a person means waiting for them: a question to a person stops its task whatever the agent asked for, autopilot or
not; overnight only that task parks. An agent that finishes anyway went ahead without the answer, and that is kept and
shown; an answer that comes later sends the task back as a correction.
"""
from relay.tests.test_campaigns import back, night, open_tasks
from relay.tests.test_hypotheses import board, hyp  # noqa: F401  (board is a fixture)
from relay.tests.test_persons_word import H, cell, give, hub, mcp, task  # noqa: F401  (hub is a fixture)


def qs(c, t, lab, who="kobby"):
    r = c.get(f"/labs/{lab['id']}/questions", headers=H(t[who]))
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- an agent's question always waits
def test_a_question_asked_without_blocking_still_stops_its_task_and_autopilot_never_answers_it(hub):
    app, c, t, lab = hub
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot": True})
    n = give(c, t, lab)
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    text, bad = mcp(c, t["lead"], "ask_person", {"task": n, "question": "How close to the model's own layer counts as a pass?",
                                                  "options": ["80% of the gap", "90%"], "blocking": False})
    assert not bad and "Stop now" in text
    assert task(c, t, n)["asking"]["text"] == "How close to the model's own layer counts as a pass?"
    app.state.chooser.settle_autopilot(lab["id"])            # autopilot settles what waits for it: never a person's question
    x = cell(c, t, lab, "task", n)
    q = next(k for k in x["thread"] if k["kind"] == "ask")
    assert q["open"] and q["blocking"] and not q["answer"] and not [k for k in x["thread"] if k["kind"] == "answer"]
    assert "already waiting" in mcp(c, t["lead"], "ask_person", {"task": n, "question": "And the seeds?"})[0]


def test_an_agent_that_finishes_without_the_answer_went_ahead_and_a_late_answer_corrects_it(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    mcp(c, t["lead"], "ask_person", {"task": n, "question": "How close counts as a pass?", "options": ["80%", "90%"]})
    said = c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "Locked the test at 80% of the gap.\nThe rest of the plan."}).json()["said"]
    assert "You went ahead without kobby's answer to “How close counts as a pass?”" in said     # the agent is told, plainly
    q = next(k for k in cell(c, t, lab, "task", n)["thread"] if k["kind"] == "ask")
    assert q["open"] and q["went_ahead"] == "Locked the test at 80% of the gap."          # kept, and shown on the cell
    need = [k for k in c.get("/me/needs", headers=H(t["kobby"])).json()["items"] if k["kind"] == "question"]
    assert len(need) == 1 and "It went ahead without your answer." in need[0]["text"]
    got = qs(c, t, lab)
    a = next(x for x in got["items"] if x["kind"] == "agent_ask")
    assert a["state"] == "went_ahead" and a["went_ahead"] == "Locked the test at 80% of the gap." and a["ask"] == q["id"]
    assert a["options"] == ["80%", "90%"] and got["waiting"] == 1
    # the answer comes later: the task goes back to it as a correction
    r = c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "90%", "ask": q["id"]}).json()
    assert r["did"] == "answered"
    y = task(c, t, n)
    assert y["status"] == "waiting" and ("you went ahead without kobby's answer to “How close counts as a pass?”; their answer: 90%; "
                                         "redo what depended on it") in y["note"]
    a = next(x for x in qs(c, t, lab)["items"] if x["kind"] == "agent_ask")
    assert a["state"] == "queued" and a["mine"] == "90%"          # back, not started yet: Not started
    with app.state.store.ro() as db:                         # it went ahead: the old question doesn't hold the reopened task
        assert app.state.talk.blocked(db, n) is None


def test_at_night_only_the_task_that_asks_parks_and_the_round_goes_on(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    a = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    b = hyp(c, kobby, labx, "Short-first ordering hurts at 7B")
    k = night(c, kobby, labx)
    tests = {t["hypothesis"]: t["id"] for t in open_tasks(app, lid, "claude")}
    app.state.tasks.start("claude", tests[a["id"]])
    x = app.state.talk.ask("claude", tests[a["id"]], "Use 3 or 5 seeds?", ["5", "3"], runs=True)
    assert x["night"] and x["blocking"]
    back(app, labx, tests[b["id"]], "refutes", "short-first ordering improved long-document accuracy")
    app.state.nights.tick()
    k = c.get(f"/nights/{k['id']}", headers=H(kobby)).json()
    assert k["round"] == 2                                   # the parked test didn't hold the round up
    c.post(f"/nights/{k['id']}/stop", headers=H(kobby))
    with app.state.store.ro() as cx:                         # the night is over; the parked task still waits for kobby
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (tests[a["id"]],)).fetchone()["status"] in ("waiting", "working")
        assert app.state.talk.blocked(cx, tests[a["id"]])["text"] == "Use 3 or 5 seeds?"


# ---------------------------------------------------------------- Your questions
def test_your_questions_lists_what_you_asked_with_where_each_was_answered(hub):
    app, c, t, lab = hub
    assert qs(c, t, lab) == {"items": [], "new": 0, "total": 0, "waiting": 0}     # the first look: nothing before it is new
    assert c.get(f"/labs/{lab['id']}/questions", headers=H(t["lead"])).status_code == 403      # a person's view, never an agent's
    n = give(c, t, lab, what="What does this mean in simple words?")
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "Lining up helps a little in early layers, not at the end."})
    assert c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "but why only a little?"}).json()["did"] == "sent_back"
    got = qs(c, t, lab)
    note = next(x for x in got["items"] if x["kind"] == "note")
    given = next(x for x in got["items"] if x["kind"] == "given")
    assert note["text"] == "but why only a little?" and note["state"] == "queued" and note["said"] == "lead has it, and starts on it next."
    assert note["earlier"]["text"] == "Lining up helps a little in early layers, not at the end." and note["cell"] == f"t{n}"
    assert given["text"] == "What does this mean in simple words?" and given["state"] == "answered"    # they wrote on it since: read
    assert given["answer"]["text"] == "Lining up helps a little in early layers, not at the end."      # its first answer, kept
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "Because we only reordered the parts; a rotation could get more."})
    got = qs(c, t, lab)
    note = next(x for x in got["items"] if x["kind"] == "note")
    assert note["state"] == "new" and note["answer"]["text"].startswith("Because we only reordered") and got["new"] == 1
    assert [x["kind"] for x in got["items"]] == ["note", "given"]                     # newest first
    assert c.post(f"/labs/{lab['id']}/questions/seen", headers=H(t["kobby"]), json={"key": note["key"]}).status_code == 200
    got = qs(c, t, lab)
    assert next(x for x in got["items"] if x["kind"] == "note")["state"] == "answered" and got["new"] == 0
    # an Approve-style word is no question
    m = give(c, t, lab, what="Plan the run.")
    c.post(f"/tasks/{m}/start", headers=H(t["lead"]))
    c.post(f"/tasks/{m}/finish", headers=H(t["lead"]), json={"result": "Ready to run it. Tell me if you want me to submit it."})
    c.post(f"/tasks/{m}/reply", headers=H(t["kobby"]), json={"text": "go ahead"})
    assert [x["text"] for x in qs(c, t, lab)["items"]].count("go ahead") == 0
    assert c.post(f"/labs/{lab['id']}/questions/seen", headers=H(t["kobby"]), json={"key": "bad"}).status_code == 400


def test_the_count_is_answers_since_you_last_looked_and_opening_reads_them(hub):
    # live (lab_beddd498f4): the top bar said "Your questions · 35 new answers" and only grew. Each note stayed new until
    # it was opened by itself in the sheet, three notes one result answered counted three, and a result you replied to
    # on its cell was still new
    app, c, t, lab = hub
    qs(c, t, lab)                                                       # the first look: the line it counts from
    n = give(c, t, lab, what="Why does the error drop?")
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    for words in ("and is it the same on every layer?", "also check the seeds", "what about the small model?"):
        c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": words})
    for _ in range(2):                                                  # the first finish hands it the notes
        c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "It drops because the layers line up; same on every layer, every seed."})
    got = qs(c, t, lab)
    assert sum(1 for x in got["items"] if x["state"] == "new") == 4 and got["new"] == 1      # one result: one new answer
    m = give(c, t, lab, what="Is the gap real?")
    c.post(f"/tasks/{m}/start", headers=H(t["lead"]))
    c.post(f"/tasks/{m}/finish", headers=H(t["lead"]), json={"result": "Yes: 3 seeds, all above."})
    assert qs(c, t, lab)["new"] == 2
    assert c.post(f"/labs/{lab['id']}/questions/seen", headers=H(t["kobby"]), json={"key": "all"}).json()["key"] == "all"
    got = qs(c, t, lab)
    assert got["new"] == 0 and not [x for x in got["items"] if x["state"] == "new"]        # opening Your questions reads them all
    c.post(f"/tasks/{m}/reply", headers=H(t["kobby"]), json={"text": "how big is the gap?"})
    c.post(f"/tasks/{m}/start", headers=H(t["lead"]))
    c.post(f"/tasks/{m}/finish", headers=H(t["lead"]), json={"result": "About 4 points."})
    assert qs(c, t, lab)["new"] == 1                                                         # what came since
    k = give(c, t, lab, what="Which layer matters most?")
    c.post(f"/tasks/{k}/start", headers=H(t["lead"]))
    c.post(f"/tasks/{k}/finish", headers=H(t["lead"]), json={"result": "The middle ones."})
    assert qs(c, t, lab)["new"] == 2
    c.post(f"/tasks/{k}/reply", headers=H(t["kobby"]), json={"text": "thanks, write it up"})
    assert qs(c, t, lab)["new"] == 1                                    # you replied to it on its cell: you read it there


def test_your_questions_are_one_notebooks_and_respect_a_blind_step(hub):
    app, c, t, lab = hub
    other = c.post("/labs", headers=H(t["kobby"]), json={"name": "Another", "question": "Something else?",
                                                          "members": [{"handle": "lead", "role": "lead"}]}).json()
    give(c, t, other, what="Is this in the other notebook?")
    give(c, t, lab, what="Is this in the first notebook?")
    assert [x["text"] for x in qs(c, t, lab)["items"]] == ["Is this in the first notebook?"]
    assert [x["text"] for x in qs(c, t, other)["items"]] == ["Is this in the other notebook?"]


def test_a_question_whose_task_was_given_on_is_answered_where_the_work_went(hub):
    app, c, t, lab = hub
    n = give(c, t, lab, what="Why did the run stop?")
    r = c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "Have a look at this instead.", "to": "doubter"})
    assert r.status_code == 200, r.text
    m = r.json()["task"]
    c.post(f"/tasks/{m}/start", headers=H(t["doubter"]))
    c.post(f"/tasks/{m}/finish", headers=H(t["doubter"]), json={"result": "It ran out of memory."})
    x = next(x for x in qs(c, t, lab)["items"] if x["text"] == "Why did the run stop?")
    assert x["state"] in ("new", "answered") and x["answer"]["text"] == "It ran out of memory." and x["cell"] == f"t{m}"
