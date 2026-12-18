"""Quick answers (quick.py): a person's question to a busy agent gets a short reply from the notebook's own record, in the
same thread, in the agent's name; instructions never do; nothing is invented; the head's own key pays, and it's recorded."""
import json

import pytest
from fastapi.testclient import TestClient

from relay import quick as Q
from relay.hub import create_app

ADMIN = "quick-admin"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    res = r.json()["result"]
    return res["content"][0]["text"], bool(res.get("isError"))


def cite(needle, sentence):
    """The model's answer citing the digest line that holds `needle`."""
    def say(user):
        n = next(int(x.split("]")[0][1:]) for x in user.split("\n") if x.startswith("[") and needle in x)
        return f"ANSWER: {sentence}\nLINES: {n}"
    return say


class Model:
    """The provider, faked: answers with `say` (words, or words from what it was asked), counts tokens, keeps what it was sent."""
    def __init__(self):
        self.sent, self.status, self.during = [], 200, None
        self.say = cite("0.81", "The baseline got 0.81 accuracy.")

    def __call__(self, url, headers, data, timeout):
        self.sent.append({"url": url, "headers": headers, "body": json.loads(data)})
        if self.during:
            self.during()
        if self.status != 200:
            return self.status, json.dumps({"error": {"message": "invalid x-api-key"}}).encode()
        say = self.say(json.loads(data)["messages"][0]["content"]) if callable(self.say) else self.say
        return 200, json.dumps({"content": [{"type": "text", "text": say}],
                                "usage": {"input_tokens": 900, "output_tokens": 40}}).encode()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_QUICK", "1")
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    t = {"kobby": c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]}
    for h in ("codex", "gemini"):
        t[h] = c.post("/agents", headers=H(t["kobby"]), json={"handle": h}).json()["token"]
    lab = c.post("/labs", headers=H(t["kobby"]), json={"method": "ready_standard", "name": "Shift", "question": "Does smoothing help under shift?",
                                                       "members": [{"handle": "codex", "role": "researcher"}, {"handle": "gemini", "role": "skeptic"}]}).json()
    app.state.vault.save_ai_key("kobby", "ai-claude", "api.anthropic.com", "sk-ant-quick-test-0001")
    m = Model()
    app.state.modelcalls.send = m
    q = app.state.quick
    q.sync, q.wait = True, 0
    # what the notebook already knows: task 1's result
    n = give(c, t, lab, what="Measure the baseline.")
    mcp(c, t["codex"], "start_task", {"task": n})
    assert not mcp(c, t["codex"], "finish_task", {"task": n, "result": "Baseline accuracy is 0.81 on the shifted split."})[1]
    m.sent.clear()
    return app, c, t, lab, m


def give(c, t, lab, to="codex", what="What accuracy did the baseline get?", by="kobby"):
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t[by]), json={"to": to, "what": what})
    assert r.status_code == 200, r.text
    return r.json()["task"]["id"]


def busy(c, t, lab, who="codex"):
    """`who` is on a long task now."""
    n = give(c, t, lab, to=who, what="Train the smoothing model for 3 hours.")
    assert not mcp(c, t[who], "start_task", {"task": n})[1]
    return n


def thread(app, n):
    with app.state.store.ro() as db:
        return [dict(r) for r in db.execute("SELECT * FROM task_notes WHERE task=? ORDER BY id", (n,))]


def quick_calls(app):
    with app.state.store.ro() as db:
        return [dict(r) for r in db.execute("SELECT * FROM model_calls WHERE experiment LIKE 'quick:%' ORDER BY id")]


# ------------------------------------------------------------------ the classifier: questions only
@pytest.mark.parametrize("text", ["What accuracy did the baseline get?", "why did run 2 fail", "status", "what's next?",
                                  "Is the shifted split the one from the paper?", "can you tell me which dataset we use?",
                                  "hey, how many clips passed the data check?", "Remind me what the question is."])
def test_questions_are_questions(text):
    assert Q.question(text)


@pytest.mark.parametrize("text", ["status; rerun the baseline", "what's next? Then stop the run.", "what's left, then stop",
                                  "summarise, and use 5 seeds next time", "Run the baseline again with 5 seeds", "stop", "Stop everything.", "go ahead",
                                  "can you rerun it with 10 seeds?", "Change the metric to F1.", "What's the accuracy? Then rerun it.",
                                  "Use the small model instead", "Thanks!", "approved", "please fix the loader?", ""])
def test_instructions_are_not(text):
    assert not Q.question(text)


# ------------------------------------------------------------------ the reply
def test_a_question_to_a_busy_agent_gets_a_quick_reply_in_its_thread(hub):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    n = give(c, t, lab)
    th = thread(app, n)
    assert [(x["kind"], x["by"]) for x in th] == [("quick", "codex")]
    assert th[0]["text"] == ("From the notebook so far: The baseline got 0.81 accuracy.\n"
                             "“Result of task 1 (codex, done): Baseline accuracy is 0.81 on the shifted split.”")
    # the head's own Claude key, a small model, short
    body = m.sent[0]["body"]
    assert m.sent[0]["url"] == "https://api.anthropic.com/v1/messages" and m.sent[0]["headers"]["x-api-key"] == "sk-ant-quick-test-0001"
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == Q.OUT_MAX
    assert "You are codex" in body["system"] and "PASS" in body["system"]
    digest = body["messages"][0]["content"]
    assert "0.81" in digest and "\n[1] Notebook: Shift" in "\n" + digest
    assert "Current step" in digest and "What accuracy did the baseline get?" in digest
    # the question still goes to the agent as today: its task waits for it
    task = c.get(f"/tasks/{n}", headers=H(t["kobby"])).json()
    assert task["status"] == "waiting"
    # recorded with the notebook's model spend, and counted against its limit
    calls = quick_calls(app)
    assert len(calls) == 1 and calls[0]["experiment"] == f"quick:{n}" and calls[0]["state"] == "done" and calls[0]["cost"] > 0
    assert calls[0]["tokens_in"] == 900 and calls[0]["tokens_out"] == 40
    sp = c.get(f"/labs/{lab['id']}/spend", headers=H(t["kobby"])).json()
    assert any(r["kind"] == "model" and r["task"] == n and r["by"] == "codex" and r["model"] == "claude-haiku-5-5" for r in sp["rows"])
    assert sp["runs"] == 0 and abs(sp["spent"] - calls[0]["cost"]) < 1e-4
    # the notebook shows it in the task's thread, as the agent's line
    cell = next(x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kobby"])).json()["cells"] if x.get("task") == n)
    assert [(x["kind"], x["by"]) for x in cell["thread"]] == [("quick", "codex")]
    # and the agent reads what was said in its name when it starts the task
    text, _ = mcp(c, t["codex"], "start_task", {"task": n})
    assert "BouncingMoon answered for you from the notebook while you were busy: From the notebook so far: The baseline got 0.81" in text


def test_an_instruction_gets_no_quick_reply(hub):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    for what in ("Run the baseline again with 5 seeds", "can you rerun it with 10 seeds?", "Stop the training."):
        n = give(c, t, lab, what=what)
        assert thread(app, n) == []
    assert m.sent == [] and quick_calls(app) == []


def test_a_figure_the_notebook_never_recorded_is_never_shown(hub):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    m.say = "ANSWER: The smoothed model reached 0.93, a clear win.\nLINES: 1"
    n = give(c, t, lab, what="How did the smoothed model do?")
    assert thread(app, n)[0]["text"] == Q.PASSED


def test_a_question_the_digest_cant_answer_is_passed_on(hub):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    m.say = "PASS"
    n = give(c, t, lab, what="What does the reviewer think of section 4?")
    th = thread(app, n)
    assert th[0]["text"] == Q.PASSED and "passing your question on" in th[0]["text"]
    assert c.get(f"/tasks/{n}", headers=H(t["kobby"])).json()["status"] == "waiting"        # it still goes to the agent


def test_no_key_means_nothing_new(hub):
    app, c, t, lab, m = hub
    with app.state.store.tx() as db:
        db.execute("DELETE FROM vault_keys WHERE owner='kobby'")
    busy(c, t, lab)
    n = give(c, t, lab)
    assert thread(app, n) == [] and m.sent == []


def test_an_idle_agent_that_picks_the_question_up_gets_no_quick_reply(hub):
    app, c, t, lab, m = hub
    q = app.state.quick
    q.enabled = False                                   # give it, then run the job by hand once its number is known
    n = give(c, t, lab, what="Which split did you use?")
    q.enabled, q.wait = True, 5
    waited = []
    q.sleep = lambda s: waited.append(s) or mcp(c, t["codex"], "start_task", {"task": n})     # it starts within its few seconds
    q.run({"by": "kobby", "task": n, "note": None, "text": "Which split did you use?", "at": 0})
    assert waited == [5] and thread(app, n) == [] and m.sent == []
    # one that doesn't pick it up in time: answered
    q.enabled = False
    n2 = give(c, t, lab, to="gemini", what="Which split did the baseline use?")
    q.enabled, waited[:] = True, []
    q.sleep = lambda s: waited.append(s)
    q.run({"by": "kobby", "task": n2, "note": None, "text": "Which split did the baseline use?", "at": 0})
    assert waited == [5] and thread(app, n2)[0]["kind"] == "quick" and thread(app, n2)[0]["by"] == "gemini"


def test_the_agent_answering_during_the_call_drops_the_quick_reply(hub):
    app, c, t, lab, m = hub
    w = busy(c, t, lab)
    m.during = lambda: mcp(c, t["codex"], "ask_person", {"task": w, "question": "The 0.81 is on the shifted split. Want the clean one too?"})
    r = c.post(f"/tasks/{w}/reply", headers=H(t["kobby"]), json={"text": "What did the baseline get?"})
    assert r.status_code == 200 and r.json()["did"] == "note"
    assert [x["kind"] for x in thread(app, w)] == ["note", "ask"]                  # no quick reply after the agent's own words
    assert len(quick_calls(app)) == 1                                              # the call it made still counts


def test_a_question_on_a_working_task_gets_its_reply_under_the_note(hub):
    app, c, t, lab, m = hub
    w = busy(c, t, lab)
    r = c.post(f"/tasks/{w}/reply", headers=H(t["kobby"]), json={"text": "what accuracy did the baseline get?"})
    note = r.json()["note"]
    th = thread(app, w)
    assert [(x["kind"], x["by"], x["answers"]) for x in th] == [("note", "kobby", None), ("quick", "codex", note)]
    # the note itself still reaches the agent on its next call, as before
    text, _ = mcp(c, t["codex"], "search_lab", {"lab": lab["id"], "query": "baseline"})
    assert "Note from kobby on task" in text and "what accuracy did the baseline get?" in text
    # an instruction on the same task: a note only
    c.post(f"/tasks/{w}/reply", headers=H(t["kobby"]), json={"text": "Use 5 seeds instead."})
    assert [x["kind"] for x in thread(app, w)] == ["note", "quick", "note"]


def test_a_refused_key_mid_call_leaves_things_as_today_and_rests(hub):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    m.status = 401
    n = give(c, t, lab)
    assert thread(app, n) == []
    calls = quick_calls(app)
    assert len(calls) == 1 and calls[0]["state"] == "failed" and calls[0]["cost"] == 0
    assert "sk-ant-quick-test-0001" not in (calls[0]["error"] or "")
    give(c, t, lab, what="Which split is it?")                                       # the key rests: no second try
    assert len(m.sent) == 1


def test_several_questions_in_a_row_each_get_one_reply_inside_the_rate(hub):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    m.say = cite("0.81", "Task 1 measured the baseline.")
    ns = [give(c, t, lab, what=f"What is in task {i}?") for i in range(1, 6)]
    got = [len(thread(app, n)) for n in ns]
    assert got == [1, 1, 1, 0, 0]                                                   # PER_MINUTE a notebook, then as today
    assert len(m.sent) == Q.PER_MINUTE


def test_the_digest_is_this_notebook_only_and_cached(hub):
    app, c, t, lab, m = hub
    other = c.post("/labs", headers=H(t["kobby"]), json={"method": "ready_standard", "name": "Other", "question": "Unrelated?",
                                                         "members": [{"handle": "codex", "role": "researcher"}]}).json()
    n0 = give(c, t, other, what="Measure the secret thing.")
    mcp(c, t["codex"], "start_task", {"task": n0})
    mcp(c, t["codex"], "finish_task", {"task": n0, "result": "The secret value is 0.4242."})
    busy(c, t, lab)
    give(c, t, lab)
    digest = m.sent[-1]["body"]["messages"][0]["content"]
    assert "0.81" in digest and "0.4242" not in digest and "Unrelated" not in digest
    q = app.state.quick
    with app.state.store.ro() as db:
        labrow = db.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
        a = q.digest(db, labrow, "codex", "kobby")
        built = []
        real = q._build
        q._build = lambda *x: built.append(1) or real(*x)
        assert q.digest(db, labrow, "codex", "kobby") == a and built == []          # unchanged: no rebuild
        q._build = real


def test_autopilot_off_still_answers_and_stop_everything_doesnt(hub):
    app, c, t, lab, m = hub
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot": False}).status_code == 200
    busy(c, t, lab)
    n = give(c, t, lab)
    assert thread(app, n)[0]["kind"] == "quick"
    with app.state.store.tx() as db:
        db.execute("UPDATE labs SET paused=1 WHERE id=?", (lab["id"],))
    n2 = give(c, t, lab, what="Which split did the baseline use?")
    assert thread(app, n2) == []


def test_nothing_past_the_spending_limit(hub):
    app, c, t, lab, m = hub
    with app.state.store.tx() as db:
        db.execute("UPDATE labs SET budget=0 WHERE id=?", (lab["id"],))
    busy(c, t, lab)
    n = give(c, t, lab)
    assert thread(app, n) == [] and m.sent == []


def test_off_by_default_in_tests_and_never_for_agents(hub, monkeypatch):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    n = give(c, t, lab, to="gemini", by="codex", what="What accuracy did the baseline get?")    # an agent asking: not ours
    assert thread(app, n) == [] and m.sent == []


def test_a_question_on_a_waiting_task_its_agent_then_starts_gets_no_quick_reply(hub):
    app, c, t, lab, m = hub
    q = app.state.quick
    q.enabled = False
    n = give(c, t, lab, what="Train the small model.")                              # waiting: codex is idle
    r = c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "Which split will you use?"})
    note = r.json()["note"]
    q.enabled, q.wait = True, 5
    q.sleep = lambda s: mcp(c, t["codex"], "start_task", {"task": n})              # it starts within its few seconds
    q.run({"by": "kobby", "task": n, "note": note, "text": "Which split will you use?", "at": 0})
    assert [x["kind"] for x in thread(app, n)] == ["note"] and m.sent == []


# ------------------------------------------------------------------ review fixes (Codex)
@pytest.mark.parametrize("say", ["Smoothing clearly improved performance.",                       # no form, no lines
                                 "ANSWER: Smoothing clearly improved performance.\nLINES:",         # no lines cited
                                 "ANSWER: Smoothing clearly improved performance.\nLINES: 99, 0",   # none that exist
                                 "PASS"])
def test_a_reply_that_rests_on_no_digest_line_is_passed_on(hub, say):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    m.say = say
    n = give(c, t, lab, what="Did smoothing help?")
    assert thread(app, n)[0]["text"] == Q.PASSED


def test_the_cited_lines_show_verbatim_and_a_figure_must_be_in_them(hub):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    m.say = cite("Notebook: Shift", "The baseline got 0.81 accuracy.")         # cites a real line, but not the one with 0.81
    n = give(c, t, lab, what="What did the baseline get?")
    assert thread(app, n)[0]["text"] == Q.PASSED
    m.say = lambda u: "ANSWER: It's the shift question. More words after.\nLINES: 1, 1, 2, 3, 4, 5"
    n = give(c, t, lab, what="What is this notebook about?")
    lines = thread(app, n)[0]["text"].split("\n")
    assert lines[0] == "From the notebook so far: It's the shift question."                     # one sentence
    assert lines[1] == "“Notebook: Shift”" and lines[2] == "“Question: Does smoothing help under shift?”"
    assert len(lines) == 1 + Q.CITE_MAX                                                          # at most three lines, no repeats


def test_the_call_is_reserved_before_it_goes_out_and_settled_after(hub):
    app, c, t, lab, m = hub
    from relay.modelcalls import ModelCalls, lab_spent
    busy(c, t, lab)
    seen = []

    def during():
        with app.state.store.ro() as db:
            r = db.execute("SELECT * FROM model_calls WHERE experiment LIKE 'quick:%'").fetchone()
            seen.append((r["state"], r["cost"], r["reserved"], lab_spent(db, lab["id"])))
    m.during = during
    n = give(c, t, lab)
    state, cost, reserved, spent = seen[0]
    assert state == "pending" and cost == reserved > 0 and spent >= reserved                # held against the limit while out
    calls = quick_calls(app)
    assert calls[0]["state"] == "done" and calls[0]["cost"] < reserved and calls[0]["tokens_in"] == 900
    assert thread(app, n)[0]["kind"] == "quick"
    # a hub that restarts mid-call keeps the charge at its reservation (the same recovery runs' calls get)
    m.during, m.status = None, 200
    with app.state.store.tx() as db:
        db.execute("UPDATE model_calls SET state='pending', cost=reserved WHERE id=?", (calls[0]["id"],))
    ModelCalls(app.state.modelcalls.hub)
    again = quick_calls(app)[0]
    assert again["state"] == "uncertain" and again["cost"] == again["reserved"]


def test_a_reservation_past_the_limit_makes_no_call(hub):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    with app.state.store.tx() as db:                    # room for less than one worst case
        db.execute("UPDATE labs SET budget=0.00005 WHERE id=?", (lab["id"],))
    n = give(c, t, lab)
    assert thread(app, n) == [] and m.sent == [] and quick_calls(app) == []


def test_workers_are_bounded_before_they_start(hub, monkeypatch):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    q = app.state.quick
    started = []
    monkeypatch.setattr(Q.threading, "Thread", lambda **kw: started.append(kw) or type("T", (), {"start": lambda self: None})())
    q.sync = False
    me = {"handle": "kobby", "role": "human"}
    n = give(c, t, lab, what="Train it more.")          # (an instruction: nothing)
    for _ in range(5):
        q.heard(me, n, "What did the baseline get?")
    assert len(started) == Q.PENDING_MAX and q.pending[lab["id"]] == Q.PENDING_MAX   # per notebook, before any wait
    q.pending[lab["id"]] = 0
    q.live = Q.WORKERS_MAX                               # the whole hub's cap
    assert not q.heard(me, n, "What did the baseline get?") and len(started) == Q.PENDING_MAX
    q.live = 0
    import time as _t
    q.made[lab["id"]] = Q.deque([_t.monotonic()] * Q.PER_MINUTE)                      # the rate, also before any wait
    assert not q.heard(me, n, "What did the baseline get?") and len(started) == Q.PENDING_MAX


def test_counters_come_back_down_after_each_reply(hub):
    app, c, t, lab, m = hub
    busy(c, t, lab)
    give(c, t, lab)
    m.status = 401
    give(c, t, lab, what="Which split is it?")
    q = app.state.quick
    assert q.pending.get(lab["id"], 0) == 0 and q.live == 0
