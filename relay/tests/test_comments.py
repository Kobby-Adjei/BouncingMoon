"""Comments on cells, as in Colab: anchored threads, replies, resolve and reopen, edit and delete your own. An @agent is
work for it: on its own task cell a reply on that task (delivered as "Note from …"), elsewhere a new task; its result
lands in the thread; its question waits for the person, and resolving never closes it silently."""
import json

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "comments-admin-token-1234567890"
H = lambda t: {"Authorization": f"Bearer {t}"}


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return json.dumps(r.json())


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bot = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    rex = c.post("/agents", headers=H(kob), json={"handle": "codexrex"}).json()["token"]
    inv = c.post("/invites", headers=H(kob), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Comments", "question": "Does it work?",
                                               "members": [{"handle": "claudebob", "role": "lead"},
                                                           {"handle": "codexrex", "role": "researcher"}]}).json()
    c.post(f"/labs/{lab['id']}/members", headers=H(kob), json={"handle": "ama", "role": "researcher"})
    c.post(f"/labs/{lab['id']}/begin", headers=H(kob))
    task = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Read the paper."}).json()["task"]["id"]
    yield c, app, {"kob": kob, "bot": bot, "rex": rex, "ama": ama}, lab, task
    c.close()


def threads(c, tok, lab):
    r = c.get(f"/labs/{lab['id']}/comments", headers=H(tok))
    assert r.status_code == 200, r.text
    return r.json()["threads"]


def finish(c, tok, n, result):
    assert c.post(f"/tasks/{n}/start", headers=H(tok)).status_code in (200, 400)
    r = c.post(f"/tasks/{n}/finish", headers=H(tok), json={"result": result})
    assert r.status_code == 200, r.text


def test_a_thread_with_replies_edits_deletes_resolves_and_reopens(hub):
    c, app, t, lab, task = hub
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]),
               json={"cell": f"t{task}", "text": "Is table 2 right?", "quote": "table 2", "prefix": "see ", "suffix": " below"})
    assert r.status_code == 200, r.text
    tid = r.json()["thread"]
    rep = c.post(f"/comment-threads/{tid}/replies", headers=H(t["ama"]), json={"text": "I think so."}).json()
    th = threads(c, t["ama"], lab)
    assert len(th) == 1 and th[0]["cell"] == f"t{task}" and th[0]["quote"] == "table 2" and th[0]["prefix"] == "see "
    assert [x["text"] for x in th[0]["comments"]] == ["Is table 2 right?", "I think so."]
    # your own only
    assert c.put(f"/comments/{rep['comment']}", headers=H(t["kob"]), json={"text": "no"}).status_code == 400
    assert c.put(f"/comments/{rep['comment']}", headers=H(t["ama"]), json={"text": "Yes, checked."}).status_code == 200
    assert c.delete(f"/comments/{rep['comment']}", headers=H(t["kob"])).status_code == 400
    assert c.delete(f"/comments/{rep['comment']}", headers=H(t["ama"])).status_code == 200
    cm = threads(c, t["kob"], lab)[0]["comments"]
    assert cm[1]["deleted"] and cm[1]["text"] == "" and cm[1]["edited"]
    assert c.post(f"/comment-threads/{tid}/resolve", headers=H(t["ama"])).status_code == 200
    assert threads(c, t["kob"], lab)[0]["resolved_by"] == "ama"
    nb = c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kob"])).json()
    assert nb["comments"]["open"] == 0
    assert c.post(f"/comment-threads/{tid}/reopen", headers=H(t["kob"])).status_code == 200
    assert threads(c, t["kob"], lab)[0]["resolved"] is None
    assert c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kob"])).json()["comments"]["open"] == 1


def test_only_people_in_the_notebook_comment(hub):
    c, app, t, lab, task = hub
    assert c.post(f"/labs/{lab['id']}/comments", headers=H(t["bot"]), json={"cell": f"t{task}", "text": "hi"}).status_code == 403
    assert c.get(f"/labs/{lab['id']}/comments", headers=H(t["bot"])).status_code == 403
    assert c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]), json={"cell": "t99999", "text": "hi"}).status_code == 400
    assert c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]), json={"cell": f"t{task}", "text": "  "}).status_code == 400


def test_an_agent_mentioned_on_its_own_working_task_gets_the_note_as_before(hub):
    c, app, t, lab, task = hub
    assert c.post(f"/tasks/{task}/start", headers=H(t["bot"])).status_code == 200
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]),
               json={"cell": f"t{task}", "text": "@claudebob use the 2023 version", "quote": "the paper"}).json()
    assert "claudebob" in r["said"]
    # it reaches the agent at the end of its next tool result, as a person's note always did
    got = mcp(c, t["bot"], "my_tasks", {})
    assert "Note from kobby" in got and "use the 2023 version" in got and "the paper" in got
    th = threads(c, t["kob"], lab)[0]
    assert th["agents"][0]["agent"] == "claudebob" and th["agents"][0]["task"] == task and not th["agents"][0]["opened"]
    assert th["comments"][0]["sent"] == ["claudebob"]
    # a reply with no mention goes on to it while its task is open
    c.post(f"/comment-threads/{r['thread']}/replies", headers=H(t["kob"]), json={"text": "and page 4"})
    assert "and page 4" in mcp(c, t["bot"], "my_tasks", {})
    finish(c, t["bot"], task, "Used the 2023 version; page 4 agrees.")
    cm = threads(c, t["kob"], lab)[0]["comments"]
    assert cm[-1]["by"] == "claudebob" and cm[-1]["text"].startswith("Used the 2023 version") and cm[-1]["task"] == task


def test_changes_on_a_finished_plan_send_it_back_and_the_answer_lands_in_the_thread(hub):
    c, app, t, lab, task = hub
    finish(c, t["bot"], task, "Plan: copy layers 6 to 9 from the twin.")
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]),
               json={"cell": f"t{task}", "text": "@claudebob why the same model? Use a real coder."}).json()
    assert "Sent back to claudebob" in r["said"]
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (task,)).fetchone()["status"] in ("waiting", "working")
    finish(c, t["bot"], task, "Layer copying needs the same shapes, so the donor must be a twin.")
    cm = threads(c, t["kob"], lab)[0]["comments"]
    assert cm[-1]["by"] == "claudebob" and "same shapes" in cm[-1]["text"]


def test_an_agent_mentioned_elsewhere_gets_a_new_task_and_resolve_takes_it_back(hub):
    c, app, t, lab, task = hub
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]),
               json={"cell": f"t{task}", "text": "@codexrex check the tokenizer matches", "quote": "the paper"}).json()
    th = threads(c, t["kob"], lab)[0]
    a = th["agents"][0]
    assert a["agent"] == "codexrex" and a["opened"] and a["status"] == "waiting" and "task" in r["said"]
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM lab_tasks WHERE id=?", (a["task"],)).fetchone()
    assert row["owner"] == "codexrex" and row["giver"] == "kobby" and "the paper" in row["what"]
    assert f"t{task}" in row["brief"] and "posted in the thread" in row["brief"]
    # ama didn't give it, isn't the head: she can't take it back by resolving
    assert c.post(f"/comment-threads/{r['thread']}/resolve", headers=H(t["ama"])).status_code == 400
    out = c.post(f"/comment-threads/{r['thread']}/resolve", headers=H(t["kob"])).json()
    assert "taken back" in out["said"]
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (a["task"],)).fetchone()["status"] == "dropped"


def test_a_question_in_the_thread_waits_and_a_reply_answers_it(hub):
    c, app, t, lab, task = hub
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]),
               json={"cell": f"t{task}", "text": "@codexrex pick a coder model"}).json()
    n = threads(c, t["kob"], lab)[0]["agents"][0]["task"]
    assert c.post(f"/tasks/{n}/start", headers=H(t["rex"])).status_code == 200
    app.state.talk.ask("codexrex", n, "Keep the twin or switch to Qwen?", ["Keep the twin", "Switch to Qwen"])
    th = threads(c, t["kob"], lab)[0]
    assert th["agents"][0]["asks"][0]["text"] == "Keep the twin or switch to Qwen?"
    # resolving never closes the question silently
    no = c.post(f"/comment-threads/{r['thread']}/resolve", headers=H(t["kob"]))
    assert no.status_code == 400 and "codexrex asked" in no.json()["detail"]
    ans = c.post(f"/comment-threads/{r['thread']}/replies", headers=H(t["kob"]), json={"text": "Keep the twin"}).json()
    assert "Answered" in ans["said"]
    assert threads(c, t["kob"], lab)[0]["agents"][0]["asks"] == []


def test_a_mention_of_a_person_sets_no_agent_to_work(hub):
    c, app, t, lab, task = hub
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]), json={"cell": f"t{task}", "text": "@ama can you look?"}).json()
    assert r["said"] == "Comment added."
    assert threads(c, t["kob"], lab)[0]["agents"] == []


def test_deleting_the_notebook_takes_its_comments(hub, tmp_path):
    c, app, t, lab, task = hub
    lab2 = c.post("/labs", headers=H(t["kob"]), json={"name": "Empty", "question": "Q?"}).json()
    c.post(f"/labs/{lab2['id']}/comments", headers=H(t["kob"]), json={"cell": "discussion", "text": "first"})
    assert c.delete(f"/labs/{lab2['id']}", headers=H(t["kob"])).status_code == 200
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM comments WHERE lab=?", (lab2["id"],)).fetchone()[0] == 0
        assert cx.execute("SELECT COUNT(*) FROM comment_threads WHERE lab=?", (lab2["id"],)).fetchone()[0] == 0


def test_change_the_plan_from_its_sign_off_is_a_task_for_the_lead(hub):
    c, app, t, lab, task = hub
    with app.state.store.tx() as cx:
        s = app.state.tasks.give(cx, "claudebob", lab["id"], "kobby", "Sign off Plan to move on. claudebob's summary: copy layers 6 to 9.",
                                 kind="signoff")["task"]["id"]
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]), json={"cell": f"s{s}", "text": "@claudebob use a real coder model"}).json()
    a = threads(c, t["kob"], lab)[0]["agents"][0]
    assert a["agent"] == "claudebob" and a["opened"] and a["task"] != s
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM lab_tasks WHERE id=?", (a["task"],)).fetchone()
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (s,)).fetchone()["status"] == "waiting"     # the sign-off still waits
    assert row["what"] == "use a real coder model" and "sign-off" in row["brief"] and "revised plan" in row["brief"]
    finish(c, t["bot"], a["task"], "Revised plan: Qwen2.5-Coder-0.5B against its base.")
    assert threads(c, t["kob"], lab)[0]["comments"][-1]["text"].startswith("Revised plan")


def test_in_a_blind_step_an_agents_answer_waits_for_the_others_like_its_task(hub):
    c, app, t, _, _ = hub
    lab = c.post("/labs", headers=H(t["kob"]), json={"method": "ready_standard", "name": "Blind", "question": "Q?",
                                                     "members": [{"handle": "claudebob", "role": "lead"}, {"handle": "codexrex", "role": "researcher"}]}).json()
    c.post(f"/labs/{lab['id']}/members", headers=H(t["kob"]), json={"handle": "ama", "role": "researcher"})
    c.post(f"/labs/{lab['id']}/begin", headers=H(t["kob"]))
    task = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kob"]), json={"to": "claudebob", "what": "Read the paper."}).json()["task"]["id"]
    assert c.post(f"/labs/{lab['id']}/step", headers=H(t["kob"]), json={"to": 1}).status_code == 200
    assert c.get(f"/labs/{lab['id']}", headers=H(t["kob"])).json()["current"].get("blind")
    c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]), json={"cell": f"t{task}", "text": "@codexrex what does it say alone?"})
    n = threads(c, t["kob"], lab)[0]["agents"][0]["task"]
    finish(c, t["rex"], n, "BLIND-CANARY its own finding")
    assert "BLIND-CANARY" in json.dumps(threads(c, t["kob"], lab))           # the head sees every task
    seen = json.dumps(threads(c, t["ama"], lab))                                # another member doesn't, until the step ends
    assert "BLIND-CANARY" not in seen and threads(c, t["ama"], lab)[0]["agents"] == []


def test_a_question_or_its_answer_changes_the_rev_so_the_app_reads_again(hub):
    c, app, t, lab, task = hub
    c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]), json={"cell": f"t{task}", "text": "@codexrex pick one"})
    n = threads(c, t["kob"], lab)[0]["agents"][0]["task"]
    rev = lambda: c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kob"])).json()["comments"]["rev"]
    r0 = rev()
    assert c.post(f"/tasks/{n}/start", headers=H(t["rex"])).status_code == 200
    r1 = rev()
    assert r1 != r0                                                            # it started: the thread says working
    q = app.state.talk.ask("codexrex", n, "A or B?", ["A", "B"])
    r2 = rev()
    assert r2 != r1                                                            # asked: the thread shows the question
    c.post(f"/tasks/{n}/reply", headers=H(t["kob"]), json={"text": "A"})       # answered from the cell, not the thread
    assert rev() != r2


def test_a_quick_answer_answers_exactly_the_question_pressed(hub):
    c, app, t, lab, task = hub
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]), json={"cell": f"t{task}", "text": "@codexrex @claudebob each pick a model"}).json()
    ags = {a["agent"]: a["task"] for a in threads(c, t["kob"], lab)[0]["agents"]}
    assert set(ags) == {"codexrex", "claudebob"}
    for a, tok in (("codexrex", t["rex"]), ("claudebob", t["bot"])):
        assert c.post(f"/tasks/{ags[a]}/start", headers=H(tok)).status_code == 200
    app.state.talk.ask("codexrex", ags["codexrex"], "Older: 3 or 5 seeds?", ["3", "5"])
    with app.state.store.tx() as cx:          # a second question open on the same task (one it went ahead from, say)
        cx.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,options) VALUES (?,?,?,?,?,?,?)",
                   (ags["codexrex"], lab["id"], "codexrex", "ask", "Newer: Qwen or Pythia?", 9e9, json.dumps(["Qwen", "Pythia"])))
    app.state.talk.ask("claudebob", ags["claudebob"], "Qwen or Pythia?", ["Qwen", "Pythia"])
    asks = {a["agent"]: a["asks"] for a in threads(c, t["kob"], lab)[0]["agents"]}
    older = next(q for q in asks["codexrex"] if q["text"].startswith("Older"))
    got = c.post(f"/comment-threads/{r['thread']}/replies", headers=H(t["kob"]), json={"text": "5", "ask": older["id"]})
    assert got.status_code == 200, got.text
    left = {a["agent"]: [q["text"] for q in a["asks"]] for a in threads(c, t["kob"], lab)[0]["agents"]}
    assert left == {"codexrex": ["Newer: Qwen or Pythia?"], "claudebob": ["Qwen or Pythia?"]}     # the other agent's waits
    # a question of another thread, or one answered already, is refused and nothing is posted
    before = len(threads(c, t["kob"], lab)[0]["comments"])
    assert c.post(f"/comment-threads/{r['thread']}/replies", headers=H(t["kob"]), json={"text": "5", "ask": older["id"]}).status_code == 400
    assert len(threads(c, t["kob"], lab)[0]["comments"]) == before


def test_two_replies_at_once_never_give_an_agent_two_tasks(hub, monkeypatch):
    c, app, t, lab, task = hub
    from relay import comments
    real = comments.Comments._live
    # both replies read the thread before either gave the task (the race): only the check inside the write sees it
    monkeypatch.setattr(comments.Comments, "_live", lambda self, cx, tid: real(self, cx, tid) if cx.in_transaction else {})
    r = c.post(f"/labs/{lab['id']}/comments", headers=H(t["kob"]), json={"cell": f"t{task}", "text": "@codexrex check the tokenizer"}).json()
    again = c.post(f"/comment-threads/{r['thread']}/replies", headers=H(t["kob"]), json={"text": "@codexrex and the vocab"}).json()
    assert "Given" not in again["said"]
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner='codexrex'").fetchone()[0] == 1
        assert cx.execute("SELECT COUNT(*) FROM comment_tasks WHERE thread=?", (r["thread"],)).fetchone()[0] == 1
