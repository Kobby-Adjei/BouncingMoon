"""The question chain (relay/chain.py): every answer raises the next questions, a dead end asks why, autopilot goes on
to the next one inside the limits, and the person's Go, Yes and Not yet decide everything else. Two connected agents,
no hosted ones: nothing runs but the test."""
import re

import pytest
from fastapi.testclient import TestClient

from relay import sandbox
from relay.hub import create_app

ADMIN = "chain-admin-token-1234567890"
H = lambda t: {"Authorization": f"Bearer {t}"}


def call(c, tok, name, args):
    return c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                "params": {"name": name, "arguments": args}}).json()["result"]


def text(r):
    return r["content"][0]["text"]


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_workers=False, cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    head = c.post("/owner", headers=H(ADMIN), json={"handle": "head"}).json()["token"]
    toks = {}
    for handle, provider in (("cc", "claude"), ("cx", "openai")):
        toks[handle] = c.post("/agents", headers=H(head), json={"handle": handle}).json()["token"]
        assert c.put(f"/agents/{handle}/provider", headers=H(head), json={"provider": provider}).status_code == 200
    c.post("/cloud/key", headers=H(head), json={"token_id": "ak-1", "token_secret": "as-2"})
    return c, app, head, toks


def new_lab(c, head, name="Pythia", q="Do two Pythia-70m models line up after reordering?"):
    x = c.post("/labs", headers=H(head), json={"name": name, "question": q,
                                               "members": [{"handle": "cc", "role": "lead"}, {"handle": "cx", "role": "skeptic"}]}).json()
    c.put(f"/labs/{x['id']}", headers=H(head), json={"runtime": "cloud", "cloud_rule": True})
    return x


def give(c, head, lab, to="cc", what="Compare the two models layer by layer."):
    return c.post(f"/labs/{lab['id']}/tasks", headers=H(head), json={"to": to, "what": what}).json()["task"]["id"]


def chain(c, head, lab):
    return c.get(f"/labs/{lab['id']}/chain", headers=H(head)).json()


def q(view, label):
    return next(x for x in view["questions"] if x["label"] == label)


RAISES = [{"text": "Why do deep layers match less?", "why": "It decides whether the match holds everywhere."},
          {"text": "Does a moved early layer still work?", "why": "A match should mean the layer can stand in."},
          {"text": "Does it hold in a bigger model (410M)?", "why": "Size could change it.", "needs": "the graphics card, about 20 minutes"}]


def test_an_answer_raises_ranked_questions_and_autopilot_off_waits_for_go(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    n = give(c, head, lab)
    r = call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly. Early layers match (0.88); deep ones less (0.41).",
                                            "lesson": "Early layers are alike across runs; deep ones differ.", "raises": RAISES})
    assert not r.get("isError"), text(r)
    assert "Raised question 2, question 3, question 4 (waits for the person's Yes)" in text(r)
    v = chain(c, head, lab)
    assert [x["label"] for x in v["questions"]] == ["1", "2", "3", "4"]
    root = q(v, "1")
    assert root["state"] == "answered" and root["answer"].startswith("Partly") and root["lesson"].startswith("Early layers")
    assert q(v, "2")["state"] == "queued" and q(v, "2")["why"].startswith("It decides")
    assert q(v, "4")["state"] == "asks" and q(v, "4")["needs"].startswith("the graphics card")
    assert v["blocked"]["kind"] == "autopilot" and v["next"] == q(v, "2")["id"]       # off: nothing is picked by itself
    assert not any(x["state"] == "working" for x in v["questions"])
    # the head's Go gives it now, to the lead, and it says which question it is
    x = c.post(f"/questions/{q(v, '2')['id']}/go", headers=H(head)).json()
    assert x["owner"] == "cc" and x["question"] == "2"
    t = c.get(f"/tasks/{x['task']}", headers=H(head)).json()
    assert t["what"].startswith("Question 2: Why do deep layers") and t["status"] == "waiting" and not t.get("held")
    assert t.get("hypothesis") is None                       # exploring: never linked to an idea, so its runs count toward none
    # closing a question needs its lesson
    r = call(c, toks["cc"], "finish_task", {"task": x["task"], "result": "200 sentences is too few for deep layers."})
    assert r.get("isError") and "lesson" in text(r)
    r = call(c, toks["cc"], "finish_task", {"task": x["task"], "result": "200 sentences is too few for deep layers.",
                                            "lesson": "Deep layers need more examples to compare fairly."})
    assert not r.get("isError"), text(r)
    v = chain(c, head, lab)
    assert q(v, "2")["state"] == "answered" and q(v, "2")["lesson"] == "Deep layers need more examples to compare fairly."


def test_autopilot_goes_on_one_at_a_time_and_a_dead_end_asks_why(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    c.put(f"/labs/{lab['id']}", headers=H(head), json={"autopilot": True})
    n = give(c, head, lab)
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x", "raises": RAISES[:2]})
    v = chain(c, head, lab)
    working = [x for x in v["questions"] if x["state"] == "working"]
    assert [x["label"] for x in working] == ["2"] and working[0]["owner"] == "cc"     # the top one, and only one
    assert v["limits"]["started"] and v["live"] == [{"who": "cc", "label": "2", "state": "working"}]
    # a dead end: "Why did that fail?" comes by itself, first in line, and goes to the skeptic
    r = call(c, toks["cc"], "finish_task", {"task": working[0]["task"], "result": "Matching by weights made it worse (0.12).",
                                            "dead_end": True, "lesson": "Weights alone don't show what a layer does."})
    assert "asks why it failed" in text(r), text(r)
    v = chain(c, head, lab)
    assert q(v, "2")["state"] == "failed" and q(v, "2")["word"] == "Didn't work"
    why = q(v, "2a")
    assert why["text"] == "Why did that fail?" and why["state"] == "working" and why["owner"] == "cx"
    assert q(v, "3")["state"] == "queued"
    # a why that fails doesn't ask why again
    r = call(c, toks["cx"], "finish_task", {"task": why["task"], "result": "Can't tell yet.", "dead_end": True, "lesson": "Not enough data."})
    v = chain(c, head, lab)
    assert not [x for x in v["questions"] if x["parent"] == why["id"]]
    assert q(v, "3")["state"] == "working"                    # and the chain goes on to what's next


def test_costly_questions_wait_for_yes_and_not_yet_sets_them_aside(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    n = give(c, head, lab)
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x", "raises": [RAISES[2]]})
    v = chain(c, head, lab)
    big = q(v, "2")
    assert big["state"] == "asks" and big["word"] == "Waits on you"                # autopilot off: it waits for Yes
    assert c.post(f"/questions/{big['id']}/not-yet", headers=H(head)).json()["said"] == "Question 2 set aside"
    assert q(chain(c, head, lab), "2")["state"] == "parked"
    assert c.post(f"/questions/{big['id']}/go", headers=H(toks['cc'])).status_code == 403     # only a person says yes
    x = c.post(f"/questions/{big['id']}/go", headers=H(head)).json()
    t = c.get(f"/tasks/{x['task']}", headers=H(head)).json()
    assert "said yes to what it needs: the graphics card" in (t.get("brief") or "")


def test_limits_stop_the_picking_and_one_tap_goes_on(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    c.put(f"/labs/{lab['id']}", headers=H(head), json={"autopilot": True})
    assert c.put(f"/labs/{lab['id']}/chain", headers=H(head), json={"every": 2}).status_code == 200
    n = give(c, head, lab)
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x", "raises": RAISES[:2]})
    w = [x for x in chain(c, head, lab)["questions"] if x["state"] == "working"][0]
    call(c, toks["cc"], "finish_task", {"task": w["task"], "result": "More data helped.", "lesson": "y"})
    v = chain(c, head, lab)
    assert v["blocked"]["kind"] == "checkin" and q(v, "3")["state"] == "queued"     # 2 results since the head looked
    x = c.post(f"/labs/{lab['id']}/chain/keep-going", headers=H(head), json={"limit": "checkin"}).json()
    assert x["picked"]["question"] == "3"
    # money: past the cap, nothing new; another as much from now, and it goes on
    c.put(f"/labs/{lab['id']}/chain", headers=H(head), json={"budget": 1, "every": 20})
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET cost=2 WHERE id=?", (n,))
    r = call(c, toks["cc"], "finish_task", {"task": x["picked"]["task"], "result": "Yes, 92%.", "lesson": "z",
                                            "raises": [{"text": "Does the match grow with training?"}]})
    v = chain(c, head, lab)
    assert v["blocked"]["kind"] == "budget" and q(v, "3a")["state"] == "queued"
    assert c.post(f"/labs/{lab['id']}/chain/keep-going", headers=H(head), json={"limit": "budget"}).json()["picked"]["question"] == "3a"
    # Pause: nothing new until resumed
    c.put(f"/labs/{lab['id']}/chain", headers=H(head), json={"paused": True})
    assert chain(c, head, lab)["blocked"]["kind"] == "paused"


def test_runaway_guards_duplicates_depth_and_count(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    n = give(c, head, lab)
    r = call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x",
                                            "raises": RAISES + [{"text": "A fourth one"}]})
    assert not r.get("isError") and "only the first 3 are kept" in text(r)          # 3 at most, said so
    labs = app.state.labs
    ch = app.state.chain
    with app.state.store.tx() as db:
        lab_row = db.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
        parent = db.execute("SELECT * FROM questions WHERE lab=? AND label='2'", (lab["id"],)).fetchone()
        added, left = ch.add(db, lab_row, parent, [{"text": "why do DEEP layers match less"}], "cc")
        assert not added and "already in the chain" in left[0]
        for _ in range(4):                                     # go down: 2a, 2a.1 … until the depth cap
            added, left = ch.add(db, lab_row, parent, [{"text": f"Deeper {parent['depth']}"}], "cc")
            if not added:
                break
            parent = added[0]
        assert parent["depth"] == 4 and "levels deep" in left[0]
        assert [r["label"] for r in db.execute("SELECT label FROM questions WHERE lab=? ORDER BY id", (lab["id"],))] == \
            ["1", "2", "3", "4", "2a", "2a.1", "2a.1.1"]


def test_an_agent_leaving_mid_question_puts_it_back_and_a_reassign_follows(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    n = give(c, head, lab)
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x", "raises": RAISES[:2]})
    v = chain(c, head, lab)
    x = c.post(f"/questions/{q(v, '2')['id']}/go", headers=H(head)).json()
    r = c.post(f"/tasks/{x['task']}/reassign", headers=H(head), json={"to": "cx"})
    assert r.status_code == 200, r.text
    v = chain(c, head, lab)
    assert q(v, "2")["state"] == "working" and q(v, "2")["owner"] == "cx" and q(v, "2")["task"] != x["task"]
    assert c.post(f"/tasks/{q(v, '2')['task']}/drop", headers=H(head)).status_code == 200
    v = chain(c, head, lab)
    assert q(v, "2")["state"] == "queued" and q(v, "2")["task"] is None


def test_each_notebook_keeps_its_own_chain_and_the_team_talk_links_questions(hub):
    c, app, head, toks = hub
    a, b = new_lab(c, head), new_lab(c, head, "Other", "Does warmup help?")
    n = give(c, head, a)
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x", "raises": RAISES[:1]})
    m = give(c, head, b)
    r = call(c, toks["cc"], "finish_task", {"task": m, "result": "Not yet clear.", "raises": [{"text": "Is warmup length what matters?"}]})
    assert not r.get("isError") and "Raised question 2" in text(r)
    vb = chain(c, head, b)
    assert [x["text"] for x in vb["questions"]] == ["Does warmup help?", "Is warmup length what matters?"]
    va = chain(c, head, a)
    assert "Is warmup length what matters?" not in [x["text"] for x in va["questions"]]
    # an agent asks another on its question's task: the talk shows it, linked to the question
    x = c.post(f"/questions/{q(va, '2')['id']}/go", headers=H(head)).json()
    call(c, toks["cc"], "start_task", {"task": x["task"]})
    r = call(c, toks["cc"], "give_task", {"lab": a["id"], "to": "cx", "what": "Check my matching isn't unfair to deep layers.",
                                          "say": "Can you check my matching isn't unfair to deep layers?"})
    assert not r.get("isError"), text(r)
    talk = chain(c, head, a)["talk"]
    asked = [m for m in talk if m["by"] == "cc" and m["to"] == "cx"]
    assert asked and asked[-1]["text"] == "Can you check my matching isn't unfair to deep layers?"
    said = [m for m in talk if m["by"] == "cc" and m["kind"] == "answer"]
    assert said and said[0]["to"] == "head" and said[0]["about"] == "1"
    r = call(c, toks["cc"], "lab", {"lab": a["id"]})               # the briefing carries the chain, short
    assert "Question chain (2 working on it: Why do deep layers match less?)" in text(r) and "Learned so far: (1) x" in text(r)


def test_runs_on_a_question_are_exploring_and_count_toward_nothing(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    c.put(f"/labs/{lab['id']}", headers=H(head), json={"autopilot": True})
    n = give(c, head, lab)
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x", "raises": RAISES[:1]})
    w = [x for x in chain(c, head, lab)["questions"] if x["state"] == "working"][0]
    r = call(c, toks["cc"], "run_code", {"task": w["task"], "code": "print('METRIC name=acc value=1 seed=1 arm=a')"})
    assert not r.get("isError"), text(r)
    run = int(re.search(r"code_run:(\d+)", text(r)).group(1))
    nb = c.get(f"/labs/{lab['id']}/notebook", headers=H(head)).json()
    cell = next(x for x in nb["cells"] if x["kind"] == "run" and x["run"] == run)
    assert cell["explore"] is True and not cell.get("idea")
    assert w["task"] in chain(c, head, lab)["explore_tasks"]


def test_a_persons_go_never_steps_past_a_reached_limit(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    c.put(f"/labs/{lab['id']}/chain", headers=H(head), json={"every": 1})
    n = give(c, head, lab)
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x", "raises": RAISES})
    v = chain(c, head, lab)
    assert v["blocked"]["kind"] == "checkin"                       # the root's answer is 1 result
    for label in ("2", "4"):                                       # Go, and Yes on a costly one: both refused, the one tap named
        r = c.post(f"/questions/{q(v, label)['id']}/go", headers=H(head))
        assert r.status_code == 400 and "Look over the results and keep going first" in r.json()["detail"], r.text
    assert not [x for x in chain(c, head, lab)["questions"] if x["state"] == "working"]
    c.post(f"/labs/{lab['id']}/chain/keep-going", headers=H(head), json={"limit": "checkin"})
    assert c.post(f"/questions/{q(v, '2')['id']}/go", headers=H(head)).json()["question"] == "2"


def test_an_agent_removed_mid_question_requeues_it_and_autopilot_goes_on_without_anyone_looking(hub):
    c, app, head, toks = hub
    lab = new_lab(c, head)
    c.put(f"/labs/{lab['id']}", headers=H(head), json={"autopilot": True})
    n = give(c, head, lab)
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x", "raises": RAISES[:1]})
    with app.state.store.ro() as db:
        t2 = db.execute("SELECT task FROM questions WHERE lab=? AND label='2'", (lab["id"],)).fetchone()["task"]
    call(c, toks["cc"], "finish_task", {"task": t2, "result": "Worse.", "dead_end": True, "lesson": "y"})
    def st(label):
        with app.state.store.ro() as db:
            return dict(db.execute("SELECT q.state, t.owner, t.id FROM questions q LEFT JOIN lab_tasks t ON t.id=q.task "
                                   "WHERE q.lab=? AND q.label=?", (lab["id"], label)).fetchone())
    why = st("2a")
    assert why["state"] == "working" and why["owner"] == "cx"
    assert c.delete(f"/labs/{lab['id']}/members/cx", headers=H(head)).status_code == 200
    again = st("2a")                                                # read straight from the record: nobody opened the chain
    assert again["state"] == "working" and again["owner"] == "cc" and again["id"] != why["id"]
    # stuck on the person: the question says so at once; back to work: it follows
    r = call(c, toks["cc"], "finish_task", {"task": again["id"], "result": "Need the bigger dataset.", "stuck": True,
                                            "ask": "Fetch the 2,000-sentence set?", "options": ["Yes", "No"]})
    assert not r.get("isError"), text(r)
    assert st("2a")["state"] == "stuck"


def test_on_autopilot_a_costly_question_goes_on_inside_autopilots_limits(hub):
    """Dec 22: a question that needs a GPU or a long run waited for Yes even on autopilot, so the chain stopped for the
    night. Autopilot's limits now hold its runs (GPU minutes a day, the longest run), so autopilot picks it, after the
    cheap ones, and tells the agent so."""
    c, app, head, toks = hub
    lab = new_lab(c, head)
    c.put(f"/labs/{lab['id']}", headers=H(head), json={"autopilot": True})
    n = give(c, head, lab)
    call(c, toks["cc"], "finish_task", {"task": n, "result": "Partly.", "lesson": "x", "raises": [RAISES[2]]})
    big = q(chain(c, head, lab), "2")
    assert big["state"] == "working", big
    brief = c.get(f"/tasks/{big['task']}", headers=H(head)).json()["brief"]
    assert "It needs the graphics card" in brief and "a run past one waits for" in brief
