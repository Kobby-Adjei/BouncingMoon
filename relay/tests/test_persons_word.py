"""A person's own word is their OK, an agent's question outlives its task, and a locked test older than the plan is said.

From a real notebook run with autopilot off ("Shared inner structure", Dec 17):
- the head replied on the lead's finished plan, and the task waited for an unlabeled Go: the reply did nothing. Work the
  head sends themself (a send-back, an answer, a task they give) goes now; only what agents start on their own waits;
- the lead asked "How close counts as a pass?" with buttons, then finished its task, and the buttons were gone. A
  question stays answerable after its task is done until answered (a newer one never replaces it), and the answer
  sends the task back;
- the idea's test was locked, then the plan changed, and the hub kept judging the old test without a word. Now the idea
  and the sign-off say so, and signing off asks first. The gates judge exactly as before.
"""
import time

import pytest
from fastapi.testclient import TestClient

from relay import hypotheses as HY
from relay.hub import create_app

ADMIN = "word-admin"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    t = {"kobby": c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]}
    for h in ("lead", "doubter"):
        t[h] = c.post("/agents", headers=H(t["kobby"]), json={"handle": h}).json()["token"]
    lab = c.post("/labs", headers=H(t["kobby"]), json={"name": "Shared inner structure", "question": "Do separately trained models share one structure?",
                                                       "members": [{"handle": "lead", "role": "lead"}, {"handle": "doubter", "role": "skeptic"}]}).json()
    assert lab["autopilot"] is False                    # in the loop: what agents start on their own waits for the head
    return app, c, t, lab


def give(c, t, lab, to="lead", what="Write the plan.", by="kobby"):
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t[by]), json={"to": to, "what": what})
    assert r.status_code == 200, r.text
    return r.json()["task"]["id"]


def task(c, t, n):
    return c.get(f"/tasks/{n}", headers=H(t["kobby"])).json()


def do(c, t, n, who="lead", result="The plan: one test."):
    assert c.post(f"/tasks/{n}/start", headers=H(t[who])).status_code == 200
    r = c.post(f"/tasks/{n}/finish", headers=H(t[who]), json={"result": result})
    assert r.status_code == 200, r.text


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    res = r.json()["result"]
    return res["content"][0]["text"], bool(res.get("isError"))


def cell(c, t, lab, key, val):
    return next(x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kobby"])).json()["cells"] if x.get(key) == val)


# ---------------------------------------------------------------- 1. the person's own word goes now
def test_a_reply_that_sends_a_task_back_is_the_heads_ok_even_if_it_was_held_before(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    assert task(c, t, n)["held"] is None                                       # a task the person gives goes at once
    assert c.post(f"/tasks/{n}/start", headers=H(t["lead"])).status_code == 200
    c.put(f"/labs/{lab['id']}/paused", headers=H(t["kobby"]), json={"paused": True})    # Stop everything while it works
    assert task(c, t, n)["held"] == "stopped"
    assert c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "The plan: one test."}).status_code == 200
    c.put(f"/labs/{lab['id']}/paused", headers=H(t["kobby"]), json={"paused": False})   # Resume
    assert task(c, t, n)["status"] == "done"
    turn = c.get("/tasks/mine", headers=H(t["lead"])).json()["cursor"]
    r = c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "Add two things before I sign off."}).json()
    assert r["did"] == "sent_back"
    x = task(c, t, n)
    assert x["status"] == "waiting" and x["held"] is None                     # no Go to press: the reply was the OK
    assert [k["id"] for k in c.get(f"/tasks/mine?after={turn}", headers=H(t["lead"])).json()["tasks"]] == [n]
    nb = cell(c, t, lab, "task", n)
    assert not nb.get("hold") and (nb.get("narration") or {}).get("outcome") != "Waits for your OK to start"
    assert c.post(f"/tasks/{n}/start", headers=H(t["lead"])).status_code == 200


def test_with_everything_stopped_a_send_back_still_waits_for_resume(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    do(c, t, n)
    c.put(f"/labs/{lab['id']}/paused", headers=H(t["kobby"]), json={"paused": True})
    c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "Add a scrambled control."})
    assert task(c, t, n)["held"] == "stopped"                                  # the main switch still holds everything


def test_a_hand_off_between_agents_still_waits_and_so_does_an_agents_send_back(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    assert c.post(f"/tasks/{n}/start", headers=H(t["lead"])).status_code == 200
    m = give(c, t, lab, to="doubter", what="Poke holes in the plan.", by="lead")
    assert task(c, t, m)["held"] == "handoff"                                  # an agent's hand-off waits for the head
    assert c.post(f"/tasks/{m}/ok", headers=H(t["kobby"]), json={}).json()["ok"] == [m]
    do(c, t, m, who="doubter", result="Two holes.")
    r = c.post(f"/tasks/{m}/back", headers=H(t["lead"]), json={"note": "Look again at the controls."})
    assert r.status_code == 200, r.text
    x = task(c, t, m)
    assert x["status"] == "waiting" and x["held"] == "handoff"                 # an agent sending work back is a hand-off too
    assert c.post(f"/tasks/{m}/start", headers=H(t["doubter"])).status_code != 200
    c.post(f"/tasks/{m}/ok", headers=H(t["kobby"]), json={})
    assert task(c, t, m)["held"] is None


def test_the_head_sending_back_an_agents_hand_off_goes_at_once(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    m = give(c, t, lab, to="doubter", what="Poke holes in the plan.", by="lead")
    c.post(f"/tasks/{m}/ok", headers=H(t["kobby"]), json={})
    do(c, t, m, who="doubter", result="Two holes.")
    assert c.post(f"/tasks/{m}/reply", headers=H(t["kobby"]), json={"text": "And a third?"}).json()["did"] == "sent_back"
    assert task(c, t, m)["held"] is None


# ---------------------------------------------------------------- 2. a question outlives its task
def test_a_question_stays_answerable_after_its_task_is_done_and_the_answer_sends_it_back(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    text, bad = mcp(c, t["lead"], "ask_person", {"task": n, "question": "How close to the model's own layer counts as a pass?",
                                                  "options": ["80% of the gap", "90%", "50%"]})
    assert not bad
    c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "The plan. Needs from you: pick the pass level with the buttons."})
    x = cell(c, t, lab, "task", n)
    q = next(k for k in x["thread"] if k["kind"] == "ask")
    assert x["status"] == "done" and q["open"] and q["options"] == ["80% of the gap", "90%", "50%"]
    need = c.get("/me/needs", headers=H(t["kobby"])).json()["items"]
    assert [(k["kind"], k["cell"]) for k in need if k["kind"] == "question"] == [("question", f"t{n}")]
    turn = c.get("/tasks/mine", headers=H(t["lead"])).json()["cursor"]
    r = c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "90%", "ask": q["id"]}).json()
    assert r["did"] == "answered" and r["said"] == "Answered. lead gets it now."
    y = task(c, t, n)
    assert y["status"] == "waiting" and y["held"] is None                     # the answer is the head's OK too
    assert [k["id"] for k in c.get(f"/tasks/mine?after={turn}", headers=H(t["lead"])).json()["tasks"]] == [n]
    assert not next(k for k in cell(c, t, lab, "task", n)["thread"] if k["kind"] == "ask")["open"]
    text, _ = mcp(c, t["lead"], "my_tasks", {})
    assert "kobby answered “How close to the model's own layer" in text and "”: 90%" in text
    assert c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "50%", "ask": q["id"]}).status_code == 400   # once


def test_a_newer_question_never_closes_an_older_one_and_a_taken_back_task_closes_its_own_with_why(hub):
    # lab_beddd498f4: two of claudebob's questions were closed with no answer and no word, by its newer question
    app, c, t, lab = hub
    n = give(c, t, lab)
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    mcp(c, t["lead"], "ask_person", {"task": n, "question": "Which pass level?", "options": ["80%", "90%"]})
    c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "The plan."})
    k = give(c, t, lab, what="Fetch the models.")
    c.post(f"/tasks/{k}/start", headers=H(t["lead"]))
    mcp(c, t["lead"], "ask_person", {"task": k, "question": "Five copies or ten?", "options": ["Five", "Ten"]})
    assert next(x for x in cell(c, t, lab, "task", n)["thread"] if x["kind"] == "ask")["open"]       # still there, still answerable
    assert next(x for x in cell(c, t, lab, "task", k)["thread"] if x["kind"] == "ask")["open"]
    assert [x["kind"] for x in c.get("/me/needs", headers=H(t["kobby"])).json()["items"]].count("question") == 2
    # a question on a task that's taken back, or stuck, ends with it, and says why
    c.post(f"/tasks/{k}/drop", headers=H(t["kobby"]))
    with app.state.store.ro() as db:
        q = db.execute("SELECT closed, effect FROM task_notes WHERE task=? AND kind='ask'", (k,)).fetchone()
        assert q["closed"] is not None and q["effect"] == "closed without an answer: its task was taken back"
    j = give(c, t, lab, what="Try the run.")
    c.post(f"/tasks/{j}/start", headers=H(t["lead"]))
    mcp(c, t["lead"], "ask_person", {"task": j, "question": "Bigger machine?"})
    c.post(f"/tasks/{j}/finish", headers=H(t["lead"]), json={"result": "Out of memory.", "stuck": True})
    with app.state.store.ro() as db:
        q = db.execute("SELECT closed, effect FROM task_notes WHERE task=? AND kind='ask'", (j,)).fetchone()
        assert q["closed"] is not None and q["effect"] == "closed without an answer: its task got stuck"


def test_a_typed_reply_on_a_done_task_with_an_open_question_answers_it(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    mcp(c, t["lead"], "ask_person", {"task": n, "question": "Which pass level?", "options": ["80%", "90%"]})
    c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "The plan."})
    r = c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "Go with 80%."}).json()
    assert r["did"] == "answered" and task(c, t, n)["status"] == "waiting"


# ---------------------------------------------------------------- 3. a locked test older than the plan
def lock(app, lab, who="lead", text="A matched moved layer gives lower loss than a scrambled one."):
    with app.state.store.tx() as db:
        hid = app.state.hypotheses.propose(db, who, lab["id"], text, test={"metric": "loss_increase", "arm": "matched_swap",
                                                                            "baseline": "random_perm_swap", "higher": False, "seeds": 5})["id"]
    time.sleep(0.02)
    return hid


def relocked(app, lab):
    with app.state.store.ro() as db:
        return HY.relock(db, db.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone())


WORDS = "The locked test was made before your last plan change. Ask lead to re-lock it so it matches."


def test_a_test_locked_before_the_plan_changed_is_flagged_and_signing_off_asks_first(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    hid = lock(app, lab)                                                       # locked while it writes the plan
    c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "The plan: one test."})
    assert relocked(app, lab) == {}                                            # the plan it was locked with: nothing to say
    with app.state.store.ro() as db:
        before = dict(db.execute("SELECT status, gates, reason FROM hypotheses WHERE id=?", (hid,)).fetchone())
    time.sleep(0.02)
    c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "Pass only if it comes close to the model's own layer."})
    do(c, t, n, result="The plan now has your two additions.")
    assert relocked(app, lab) == {hid: WORDS}
    nb = c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kobby"])).json()
    assert next(x for x in nb["ideas"] if x["id"] == hid)["relock"] == WORDS
    with app.state.store.ro() as db:                                           # the gates judge exactly as before
        assert dict(db.execute("SELECT status, gates, reason FROM hypotheses WHERE id=?", (hid,)).fetchone()) == before
    # the sign-off says it too, and signing off from the person's MCP asks to confirm; the app asks in a sheet
    text, bad = mcp(c, t["lead"], "next_step", {"lab": lab["id"]})
    assert not bad
    s = next(x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kobby"])).json()["cells"] if x["kind"] == "signoff")
    assert s["relock"] == [WORDS]
    # the app pressed Sign off having seen no warning: one that came up since stops it, and it goes once seen
    r = c.post(f"/labs/{lab['id']}/step", headers=H(t["kobby"]), json={"to": 1, "seen": []})
    assert r.status_code >= 400 and WORDS in r.text and "Sign off again" in r.text, r.text
    assert c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["step"] == 0
    k = c.post("/me/claude-keys", headers=H(t["kobby"]), json={"scope": "act"}).json()["key"]
    r = c.post("/mcp/person", headers=H(k), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                   "params": {"name": "sign_off", "arguments": {"lab": lab["id"]}}}).json()["result"]
    said = r["content"][0]["text"]                    # read back first, with the warning, before the person's yes
    assert not r.get("isError") and said.startswith("Read this to the person") and WORDS in said and "confirm=true" in said, said
    assert c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["step"] == 0
    r = c.post("/mcp/person", headers=H(k), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                   "params": {"name": "sign_off", "arguments": {"lab": lab["id"], "confirm": True}}}).json()["result"]
    assert not r.get("isError"), r
    assert c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["step"] == 1
    assert relocked(app, lab) == {}                                            # a new step: the plan is signed off


def test_a_re_lock_or_a_counted_run_clears_the_flag(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    c.post(f"/tasks/{n}/start", headers=H(t["lead"]))
    hid = lock(app, lab)
    c.post(f"/tasks/{n}/finish", headers=H(t["lead"]), json={"result": "The plan."})
    time.sleep(0.02)
    m = give(c, t, lab, what="Rewrite the plan with a similarity score.")      # a new plan task after the lock
    do(c, t, m, result="The new plan.")
    assert relocked(app, lab) == {hid: WORDS}
    with app.state.store.tx() as db:                                           # something already counts: the test stands
        db.execute("INSERT INTO hypothesis_runs(hypothesis, run, task, created) VALUES (?,?,?,?)", (hid, "ex_1", None, time.time()))
    assert relocked(app, lab) == {}
    with app.state.store.tx() as db:
        db.execute("DELETE FROM hypothesis_runs WHERE hypothesis=?", (hid,))
    assert relocked(app, lab) == {hid: WORDS}
    lock(app, lab, text="A matched moved layer closes 80% of the gap to the model's own layer.")   # re-locked after the change
    assert relocked(app, lab) == {}
