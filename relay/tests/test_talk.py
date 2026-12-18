"""Talking with agents while they work: a Reply on an agent's cell (a note mid-task, an answer, a send-back, a retry, the
task to another agent), the brief every agent reads, and an agent asking its person something (ask_person), for agents
BouncingMoon runs, helpers and chat apps over MCP alike, inside the lab's membership and its blind steps."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from relay import hosted as HO
from relay.hub import create_app
from relay.tests.test_hypotheses import board  # noqa: F401  (a fixture: a lab of agents BouncingMoon runs, played by the test)
from relay.tests.test_needs import World, lines

ADMIN = "talk-admin"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    res = r.json()["result"]
    return res["content"][0]["text"], bool(res.get("isError"))


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    t = {"kobby": c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]}
    for h in ("codex", "gemini", "amabot"):
        t[h] = c.post("/agents", headers=H(t["kobby"]), json={"handle": h}).json()["token"]
    for p in ("ama", "zed"):
        inv = c.post("/invites", headers=H(t["kobby"]), json={"handle": p, "role": "human"}).json()
        t[p] = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    with app.state.store.tx() as db:                                    # amabot is ama's own agent
        db.execute("UPDATE agents SET person='ama' WHERE handle='amabot'")
    lab = c.post("/labs", headers=H(t["kobby"]), json={"method": "ready_standard", "name": "Shift", "question": "Does smoothing help under shift?",
                                                       "members": [{"handle": "codex", "role": "researcher"}, {"handle": "gemini", "role": "skeptic"},
                                                                   {"handle": "amabot", "role": "researcher"}, {"handle": "ama", "role": "member"}]}).json()
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"stance": "it hurts under heavy shift.", "would_change": "a fix that removes the damage."})
    return app, c, t, lab


def give(c, t, lab, to="codex", what="Find the papers that anneal epsilon.", by="kobby"):
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t[by]), json={"to": to, "what": what})
    assert r.status_code == 200, r.text
    return r.json()["task"]["id"]


def reply(c, t, n, text, who="kobby", **kw):
    return c.post(f"/tasks/{n}/reply", headers=H(t[who]), json={"text": text, **kw})


def cell(c, t, lab, n, who="kobby"):
    return next(x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(t[who])).json()["cells"] if x.get("task") == n)


# ------------------------------------------------------------------ a note mid-task, over MCP
def test_a_note_reaches_a_connected_agent_on_its_next_call_and_shows_as_read(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    r = reply(c, t, n, "Only count papers that measure calibration under shift.")
    assert r.status_code == 200 and r.json()["did"] == "note"
    assert "codex reads it the next time it checks BouncingMoon" in r.json()["said"]       # a chat app: on its next call
    x = cell(c, t, lab, n)
    assert x["status"] == "working" and [(m["kind"], m["by"], m["seen"]) for m in x["thread"]] == [("note", "kobby", None)]
    text, bad = mcp(c, t["codex"], "search_lab", {"lab": lab["id"], "query": "epsilon"})       # any tool: the note comes with it
    assert not bad and text.endswith(f"Note from kobby on task {n}: Only count papers that measure calibration under shift.\n"
                                     "Take it into account in what you do next.")
    text, _ = mcp(c, t["codex"], "search_lab", {"lab": lab["id"], "query": "epsilon"})
    assert "Note from kobby" not in text                                                       # once
    assert cell(c, t, lab, n)["thread"][0]["seen"]                                             # and the cell says it was read
    assert any("kobby to codex on task" in e["text"] for e in c.get(f"/labs/{lab['id']}/events", headers=H(t["kobby"])).json()["events"])
    # one that comes after its last call stops its finish once, so it is read before the task closes
    reply(c, t, n, "And say which dataset each used.")
    text, bad = mcp(c, t["codex"], "finish_task", {"task": n, "result": "Three papers."})
    assert bad and "a person wrote to you while you worked" in text and "And say which dataset each used." in text
    text, bad = mcp(c, t["codex"], "finish_task", {"task": n, "result": "Three papers, all on CIFAR-10-C."})
    assert not bad and cell(c, t, lab, n)["status"] == "done"


# ------------------------------------------------------------------ what a Reply does, by the task's state
def test_a_reply_follows_where_the_task_is(hub):
    app, c, t, lab = hub
    # waiting: it goes with what the task asks, as a new turn, so a helper that already looked sees it
    n = give(c, t, lab)
    turn = c.get("/tasks/mine", headers=H(t["codex"])).json()["cursor"]
    assert reply(c, t, n, "Start with 2023.").json()["did"] == "note"
    assert [x["id"] for x in c.get(f"/tasks/mine?after={turn}", headers=H(t["codex"])).json()["tasks"]] == [n]
    text, _ = mcp(c, t["codex"], "start_task", {"task": n})
    assert "Said on this task so far:\nNote from kobby: Start with 2023." in text
    assert cell(c, t, lab, n)["thread"][0]["seen"]                                             # start_task delivered it
    # done: back to its agent with the note (what Send back did)
    mcp(c, t["codex"], "finish_task", {"task": n, "result": "Two papers."})
    r = reply(c, t, n, "Add the 2024 ones too.").json()
    assert r["did"] == "sent_back" and cell(c, t, lab, n)["status"] == "waiting"
    text, _ = mcp(c, t["codex"], "my_tasks", {})
    assert "(kobby sent it back: Add the 2024 ones too.)" in text and "Note from kobby: Add the 2024 ones too." in text
    # stuck: it tries again with the note (what Retry did)
    mcp(c, t["codex"], "start_task", {"task": n})
    mcp(c, t["codex"], "finish_task", {"task": n, "result": "No access to the 2024 PDFs.", "stuck": True,
                                           "ask": "Use the arXiv versions instead?", "options": ["Yes", "No"]})
    r = reply(c, t, n, "Use the arXiv versions.").json()
    assert r["did"] == "retry" and cell(c, t, lab, n)["status"] == "waiting"
    with app.state.store.ro() as db:
        assert db.execute("SELECT note FROM lab_tasks WHERE id=?", (n,)).fetchone()["note"] == "kobby asked it to try again."
    # to another agent while it works: the same task goes to them with the note; the first is taken back
    mcp(c, t["codex"], "start_task", {"task": n})
    r = reply(c, t, n, "Gemini, take this over: codex is slow.", to="gemini").json()
    m = r["task"]
    assert r["did"] == "given" and m != n and cell(c, t, lab, m)["by"] == "gemini"
    said = [(x["text"], x["effect"]) for x in cell(c, t, lab, m)["thread"]]
    assert said[-1] == ("Gemini, take this over: codex is slow.", f"from codex's task {n}")
    assert said[0][1] == f"handed over from task {n}" and "Handing over from codex" in said[0][0]      # where codex got to, first
    with app.state.store.ro() as db:
        assert db.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"] == "dropped"
    assert reply(c, t, n, "hello").status_code == 400                                         # taken back: nothing to reply to
    # to another once done: they do it again; the first result stays
    mcp(c, t["gemini"], "start_task", {"task": m})
    mcp(c, t["gemini"], "finish_task", {"task": m, "result": "Four papers."})
    r = reply(c, t, m, "Codex, check this list against yours.", to="codex").json()
    assert r["did"] == "given" and cell(c, t, lab, m)["status"] == "done" and cell(c, t, lab, r["task"])["by"] == "codex"


def test_who_may_reply(hub):
    app, c, t, lab = hub
    n = give(c, t, lab, to="amabot")
    mcp(c, t["amabot"], "start_task", {"task": n})
    assert reply(c, t, n, "Use the 2023 data.", who="ama").json()["did"] == "note"             # the agent's own person may tell it
    k = give(c, t, lab, to="codex")
    r = reply(c, t, k, "Hurry.", who="ama")
    assert r.status_code == 400 and "Only the lab's head, whoever gave the task, or the agent's person" in r.json()["detail"]
    assert reply(c, t, k, "Hurry.", who="zed").status_code == 400                               # not in this lab at all
    assert reply(c, t, k, "Hurry.", who="codex").status_code == 403                             # an agent doesn't reply as a person
    g = give(c, t, lab, to="gemini", what="Check the list.", by="kobby")
    with app.state.store.tx() as db:                                                            # not even on a task it gave
        db.execute("UPDATE lab_tasks SET giver='codex' WHERE id=?", (g,))
    assert reply(c, t, g, "Do it my way.", who="codex").status_code == 403
    assert mcp(c, t["amabot"], "finish_task", {"task": n, "result": "Done."})[1]                # her note comes first
    assert not mcp(c, t["amabot"], "finish_task", {"task": n, "result": "Done, with the 2023 data."})[1]
    r = reply(c, t, n, "Again.", who="ama")                                                    # sending back is the head's or the giver's
    assert r.status_code == 400 and "can send it back" in r.json()["detail"]


# ------------------------------------------------------------------ the brief
def test_the_brief_reaches_every_agent_and_keeps_the_old_rules(hub):
    app, c, t, lab = hub
    x = c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()
    assert not x["brief_written"] and x["brief"] == ("Rules:\n- Cite every claim with a source you opened.\n- Mark guesses as guesses.\n"
                                                      "- No voting: an idea stays only if its evidence holds up.\n\n"
                                                      "Would change my mind: a fix that removes the damage.\n\nLeaning: it hurts under heavy shift.")
    n = give(c, t, lab)
    for name, args in (("lab", {"lab": lab["id"]}), ("my_tasks", {}), ("start_task", {"task": n})):
        text, _ = mcp(c, t["codex"], name, args)
        assert "- Mark guesses as guesses." in text and "Would change my mind: a fix that removes the damage." in text, name
    assert c.put(f"/labs/{lab['id']}", headers=H(t["ama"]), json={"brief": "Anything goes."}).status_code == 400   # the head's alone
    new = "Use CIFAR-10-C at severity 5 only.\nWould change my mind: a fix that removes the damage."
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"brief": new}).json()["brief"] == new
    for name, args in (("lab", {"lab": lab["id"]}), ("my_tasks", {})):
        text, _ = mcp(c, t["codex"], name, args)
        assert "Use CIFAR-10-C at severity 5 only." in text and "Mark guesses as guesses." not in text, name
    ev = [e for e in c.get(f"/labs/{lab['id']}/events", headers=H(t["kobby"])).json()["events"] if e["kind"] == "brief"]
    assert len(ev) == 1 and ev[0]["by"] == "kobby" and "Use CIFAR-10-C at severity 5 only." in ev[0]["text"]
    with app.state.store.ro() as db:                                                            # the old fields are kept as they were
        r = db.execute("SELECT rules, stance, would_change FROM labs WHERE id=?", (lab["id"],)).fetchone()
    assert "Mark guesses as guesses." in json.loads(r["rules"]) and r["stance"] == "it hurts under heavy shift."


def test_a_hub_from_before_the_brief_makes_it_from_the_rules(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    lab = c.post("/labs", headers=H(kobby), json={"name": "Old", "question": "Q?", "method": "ready_replicate"}).json()
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"would_change": "a clean rerun at 3 seeds."})
    with app.state.store.tx() as db:
        db.execute("ALTER TABLE labs DROP COLUMN brief")                                       # as a hub from before it was
    again = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False))
    x = again.get(f"/labs/{lab['id']}", headers=H(kobby)).json()
    assert x["brief"].startswith("Rules:\n- Change one thing at a time.") and "Would change my mind: a clean rerun at 3 seeds." in x["brief"]
    assert "Run every setup with at least three seeds." in x["rules"]


# ------------------------------------------------------------------ an agent asks its person
def test_an_agent_asks_and_the_answer_comes_back_into_its_task(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    text, bad = mcp(c, t["codex"], "ask_person", {"task": n, "question": "Which benchmark?", "options": ["CIFAR-10-C", "ImageNet-C"],
                                                   "blocking": True})
    assert not bad and "Asked kobby. Stop now" in text
    need = c.get("/me/needs", headers=H(t["kobby"])).json()["items"]
    assert [(x["kind"], x["cell"]) for x in need] == [("question", f"t{n}")] and "codex asks you: “Which benchmark?”" in need[0]["text"]
    assert c.get("/me/needs", headers=H(t["ama"])).json()["count"] == 0
    x = cell(c, t, lab, n)
    q = x["thread"][0]
    assert q["kind"] == "ask" and q["options"] == ["CIFAR-10-C", "ImageNet-C"] and q["blocking"] and q["open"] and q["to"] == "kobby"
    assert x["asking"]["to"] == "kobby"
    with app.state.store.tx() as db:                                                            # waiting for a person isn't going quiet
        db.execute("UPDATE lab_tasks SET touched=touched-5000 WHERE id=?", (n,))
    assert not any(p["kind"] == "quiet" for p in c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["problems"])
    turn = c.get("/tasks/mine", headers=H(t["codex"])).json()["cursor"]
    text, bad = mcp(c, t["codex"], "ask_person", {"task": n, "question": "And which seeds?", "blocking": True})
    assert bad and "already waiting" in text
    r = reply(c, t, n, "CIFAR-10-C", ask=q["id"]).json()                                      # a quick answer, tapped
    assert r["did"] == "answered" and "codex gets it now" in r["said"]
    assert [x["id"] for x in c.get(f"/tasks/mine?after={turn}", headers=H(t["codex"])).json()["tasks"]] == [n]   # its helper wakes it
    text, _ = mcp(c, t["codex"], "my_tasks", {})
    assert "kobby answered “Which benchmark?”: CIFAR-10-C" in text and "You asked kobby: Which benchmark?" in text
    assert c.get("/me/needs", headers=H(t["kobby"])).json()["count"] == 0
    # asked without blocking: a question to a person waits for them all the same (lab_beddd498f4: claudebob asked "How
    # close counts as a pass?" without blocking, picked 80% itself and locked the test). One left open outlives the task
    # (its answer sends the task back: test_persons_word.py)
    text, _ = mcp(c, t["codex"], "ask_person", {"task": n, "question": "Should I include preprints?", "blocking": False})
    assert "Stop now" in text and "Carry on" not in text
    with app.state.store.ro() as db:
        assert app.state.talk.blocked(db, n)["text"] == "Should I include preprints?"
    r = reply(c, t, n, "Yes.").json()
    assert r["did"] == "answered" and "codex gets it now" in r["said"]                          # a typed reply answers it, and wakes it
    text, _ = mcp(c, t["codex"], "search_lab", {"lab": lab["id"], "query": "x"})
    assert "kobby answered your question on task" in text and "(“Should I include preprints?”): Yes." in text
    mcp(c, t["codex"], "ask_person", {"task": n, "question": "Plot or table?"})
    mcp(c, t["codex"], "finish_task", {"task": n, "result": "Done."})
    assert c.get("/me/needs", headers=H(t["kobby"])).json()["count"] == 1
    assert [x["open"] for x in cell(c, t, lab, n)["thread"] if x["kind"] == "ask"] == [False, False, True]
    # only on its own open task, and a few short options
    k = give(c, t, lab, to="gemini")
    assert mcp(c, t["codex"], "ask_person", {"task": k, "question": "Mine?"})[1]
    mcp(c, t["gemini"], "start_task", {"task": k})
    text, bad = mcp(c, t["gemini"], "ask_person", {"task": k, "question": "Which?", "options": ["a", "b", "c", "d", "e"]})
    assert bad and "at most 4" in text


def test_a_question_is_a_notification_for_the_person_it_asks_and_respects_blind_steps(tmp_path):
    w = World(tmp_path)
    w.phone("kobby"), w.phone("ama")
    lid = w.lab["id"]
    n = w.give("ama", "codex", "Check the clip lengths.")                    # ama gave it: she is asked
    mcp(w.c, w.t["codex"], "start_task", {"task": n})
    mcp(w.c, w.t["codex"], "ask_person", {"task": n, "question": "Are 40 ms clips too short to count?", "options": ["Yes", "No"], "blocking": True})
    got = w.flush()
    assert lines(got, "ama") == ["Sound order · codex asks you: “Are 40 ms clips too short to count?” It waits for your answer."]
    assert "kobby" not in got and got["ama"][0]["url"] == f"/app#n/{lid}/c/t{n}"
    w.c.put("/me/prefs", headers=H(w.t["ama"]), json={"notify": {"kinds": {"question": False}}})
    mcp(w.c, w.t["codex"], "finish_task", {"task": n, "result": "Done."})
    k = w.give("ama", "codex", "And the 80 ms ones.")
    mcp(w.c, w.t["codex"], "start_task", {"task": k})
    mcp(w.c, w.t["codex"], "ask_person", {"task": k, "question": "Same rule?"})
    assert w.flush() == {}                                                    # she turned questions off: counted, not sent
    assert w.c.get("/me/needs", headers=H(w.t["ama"])).json()["count"] == 2   # the newer one doesn't close the first
    mcp(w.c, w.t["codex"], "finish_task", {"task": k, "result": "Done."})
    # a blind step: ama can't see codex's work in it, so its question goes to the head, and she can't reply to it
    w.c.post(f"/labs/{lid}/step", headers=H(w.t["kobby"]), json={"to": 1})
    b = w.give("ama", "codex", "Search alone for order effects.")
    mcp(w.c, w.t["codex"], "start_task", {"task": b})
    mcp(w.c, w.t["codex"], "ask_person", {"task": b, "question": "Include speech?"})
    got = w.flush()
    assert "ama" not in got and lines(got, "kobby") == ["Sound order · codex asks you: “Include speech?” It waits for your answer."]
    r = w.c.post(f"/tasks/{b}/reply", headers=H(w.t["ama"]), json={"text": "Yes"})
    assert r.status_code == 400 and "No task" in r.json()["detail"]
    assert w.c.post(f"/tasks/{b}/reply", headers=H(w.t["kobby"]), json={"text": "Yes"}).json()["did"] == "answered"


# ------------------------------------------------------------------ agents BouncingMoon runs
RUNS: dict = {}            # agent -> a script per run (a list of turns), used in order
SEEN: dict = {}            # agent -> what each run was told and given back


class FakeChat:
    def __init__(self, key, model, system, user, web=True):
        self.me = next(n for n in RUNS if f"You are {n}," in system)
        self.turns = list(RUNS[self.me].pop(0)) if RUNS[self.me] else [{"text": "done"}]
        SEEN.setdefault(self.me, []).append({"system": system, "task": user, "results": []})

    def step(self, on_text, stopping):
        t = self.turns.pop(0) if self.turns else {"text": "done"}
        if t.get("hook"):
            t["hook"]()
        return HO.Turn(t.get("text", ""), t.get("calls", []), "tools" if t.get("calls") else "end", 100, 50)

    def results(self, outs, pics=None):
        SEEN[self.me][-1]["results"].extend(outs)

    @staticmethod
    def check_key(key):
        pass

    @staticmethod
    def models(key):
        return ["gpt-test"]


def until(fn, seconds=8.0):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


@pytest.fixture
def runs(tmp_path):
    RUNS.clear(); SEEN.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_chats={"claude": FakeChat, "openai": FakeChat})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-real-secret-123"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    lab = c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "Order", "question": "Does short-first help?",
                                                  "members": [{"handle": "claude", "role": "researcher"}]}).json()
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"brief": "Report numbers to 3 decimals."})
    return app, c, kobby, lab


def test_a_hosted_agent_reads_a_note_in_its_next_turn_and_stops_for_an_answer(runs):
    app, c, kobby, lab = runs
    box = {}
    say = lambda: app.state.talk.reply("kobby", box["n"], "Skip the 2019 paper: it was retracted.")
    RUNS["claude"] = [
        [{"text": "Looking.", "hook": say, "calls": [("a", "search_lab", {"query": "order"})]},
         {"text": "", "calls": [("b", "ask_person", {"question": "Use 3 or 5 seeds?", "options": ["3", "5"], "blocking": True})]},
         {"text": "should never run"}],
        [{"text": "", "calls": [("c", "finish_task", {"result": "Done with 5 seeds."})]}],
    ]
    RUNS_before = len(RUNS["claude"])
    n = box["n"] = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find order effects."}).json()["task"]["id"]
    until(lambda: (lambda t: t["doing"] == "Waiting for kobby's answer")(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    first = SEEN["claude"][0]
    assert "Report numbers to 3 decimals." in first["system"]                                   # the brief, in its system context
    res = {i: text for i, text, _ in first["results"]}
    assert res["a"].endswith(f"Note from kobby on task {n}: Skip the 2019 paper: it was retracted.\nTake it into account in what you do next.")
    assert "You stop here: BouncingMoon starts you again" in res["b"]
    t = c.get(f"/tasks/{n}", headers=H(kobby)).json()
    assert t["status"] == "working" and t["asking"]["text"] == "Use 3 or 5 seeds?" and len(SEEN["claude"]) == 1 == RUNS_before - 1
    app.state.hosted.enqueue(n)                                                                  # a restart or a stray wake: it still waits
    time.sleep(0.3)
    assert len(SEEN["claude"]) == 1
    q = next(x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(kobby)).json()["cells"] if x.get("task") == n)["thread"]
    ask = next(x for x in q if x["kind"] == "ask")
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "5", "ask": ask["id"]}).json()["did"] == "answered"
    done = until(lambda: (lambda t: t if t["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert done["result"] == "Done with 5 seeds."
    again = SEEN["claude"][1]["task"]
    assert "Said on this task so far (carry on from there):" in again and "kobby answered “Use 3 or 5 seeds?”: 5" in again
    assert "Note from kobby: Skip the 2019 paper: it was retracted." in again


def test_a_stopped_hosted_task_tries_again_from_a_reply(runs):
    app, c, kobby, lab = runs
    RUNS["claude"] = [[{"text": "", "calls": [("a", "finish_task", {"result": "Fixed.", "stuck": False})]}]]
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find order effects."}).json()["task"]["id"]
    until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
    with app.state.store.tx() as db:                                                           # as if it was stopped before finishing
        db.execute("UPDATE lab_tasks SET status='stuck', result='Stopped before it finished.', stop_requested=1 WHERE id=?", (n,))
    RUNS["claude"] = [[{"text": "", "calls": [("b", "finish_task", {"result": "Second try worked."})]}]]
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Try the arXiv copy."}).json()["did"] == "retry"
    t = until(lambda: (lambda t: t if t["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["result"] == "Second try worked." and "Note from kobby: Try the arXiv copy." in SEEN["claude"][-1]["task"] + SEEN["claude"][-1]["system"]


# ------------------------------------------------------------------ the shared page, and overnight runs
def test_the_shared_page_shows_the_brief_agents_read_not_the_old_fields(hub):
    app, c, t, lab = hub
    token = c.post(f"/labs/{lab['id']}/share", headers=H(t["kobby"])).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text                                                           # not written yet: made from the old fields
    assert "Brief for agents" in page and "Would change my mind: a fix that removes the damage." in page
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"brief": "Use CIFAR-10-C at severity 5 only."})
    page = c.get(f"/l/{token}").text
    assert "Use CIFAR-10-C at severity 5 only." in page and "Leaning" not in page and "Would change my mind" not in page
    snap = c.get(f"/l/{token}.json").json()["lab"]
    assert snap["brief"] == "Use CIFAR-10-C at severity 5 only." and "stance" not in snap and "would_change" not in snap


def test_an_overnight_run_parks_only_the_task_that_asks(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    r = c.post(f"/labs/{lid}/nights", headers=H(kobby), json={"budget": 4, "rounds": 2, "per_round": 2})
    assert r.status_code == 200, r.text
    with app.state.store.tx() as cx:
        n = app.state.tasks.give(cx, "kobby", lid, "claude", "Find the 2023 paper.")["task"]["id"]
    app.state.tasks.start("claude", n)
    x = app.state.talk.ask("claude", n, "Use 3 or 5 seeds?", ["3", "5"], blocking=False, runs=True)
    assert x["night"] and x["blocking"] and "task {} parks here until kobby answers, and the night's other tasks go on".format(n) in x["said"]
    with app.state.store.ro() as cx:
        assert app.state.talk.blocked(cx, n)["text"] == "Use 3 or 5 seeds?"                     # this task waits for the answer
    assert [i["kind"] for i in c.get("/me/needs", headers=H(kobby)).json()["items"]].count("question") == 1   # it's there in the morning
    c.post(f"/nights/{r.json()['id']}/stop", headers=H(kobby))
    with app.state.store.tx() as cx:
        k = app.state.tasks.give(cx, "kobby", lid, "claude", "And the 2024 one.")["task"]["id"]
    app.state.tasks.start("claude", k)
    y = app.state.talk.ask("claude", k, "Which venue?", runs=True)
    assert y["blocking"] and not y["night"]                                                     # by day it waits too


def test_a_task_sent_back_keeps_its_first_answer_and_the_new_one_follows_the_note(hub):
    # live: a person asked "but why only a little?" on a finished task; the agent's answer replaced the result above the
    # note, so nothing followed the question and the first answer was gone
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    mcp(c, t["codex"], "finish_task", {"task": n, "result": "Lining up helps a little."})
    assert reply(c, t, n, "but why only a little?").json()["did"] == "sent_back"
    x = cell(c, t, lab, n)
    assert [(y["kind"], y["text"]) for y in x["thread"]] == [("result", "Lining up helps a little."), ("note", "but why only a little?")]
    text, _ = mcp(c, t["codex"], "start_task", {"task": n})
    assert "Your earlier answer: Lining up helps a little." in text and "but why only a little?" in text
    mcp(c, t["codex"], "finish_task", {"task": n, "result": "Because reordering only swaps whole channels."})
    x = cell(c, t, lab, n)
    assert x["result"] == "Because reordering only swaps whole channels." and x["finished"] >= x["thread"][-1]["at"]
    assert [y["kind"] for y in x["thread"]] == ["result", "note"]
