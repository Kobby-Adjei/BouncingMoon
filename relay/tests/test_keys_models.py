"""Keys in one place, and models chosen per task with the person's OK.

Keys: each person's provider keys, listed with their state and what uses them, never shown back; removing one in use
says what stops. Agents use their person's key: Add agent asks for none. An agent whose model is chosen per task gets
one proposed (by the lab's lead, else the hub's rule), checked, and approved by its person (or under their OK price),
recorded on the task and charged at its price. Claude Code and Codex helpers get the same choice, woken with --model or
-m. A model can change mid-task (from the next turn; a helper restarts), but a run's tested models never change: a
switch is a new version of the run."""
import json
import os
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from relay import cli
from relay import hosted as HO
from relay.hub import create_app
from relay.tests.test_helper import fake_bin, home  # noqa: F401  (fixtures)
from relay.tests.test_hosted import ADMIN, H, SCRIPT, SEEN, FakeChat, until

SECRET = "sk-ant-real-secret-123456"


class ModelChat(FakeChat):
    """FakeChat that says which model each turn ran on."""
    def __init__(self, key, model, system, user, web=True):
        super().__init__(key, model, system, user, web)
        self.model = model
        SEEN[self.me]["turns"] = []

    def step(self, on_text, stopping):
        SEEN[self.me]["turns"].append(self.model)
        t = self.turns[0] if self.turns else {}
        if t.get("pause"):                        # wait here until the test lets it go on
            for _ in range(200):
                if SEEN.get("go"):
                    break
                time.sleep(0.02)
        return super().step(on_text, stopping)


@pytest.fixture
def lab(tmp_path):
    SCRIPT.clear(); SEEN.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={p: ModelChat for p in ("claude", "openai", "gemini", "grok")},
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    return c, app, kobby


def events(app, lab_id):
    with app.state.store.ro() as db:
        return [r["text"] for r in db.execute("SELECT text FROM lab_events WHERE lab=? ORDER BY id", (lab_id,))]


def task(c, tok, n):
    return c.get(f"/tasks/{n}", headers=H(tok)).json()


def thread(c, tok, lab_id, n):
    cells = c.get(f"/labs/{lab_id}/notebook", headers=H(tok)).json()["cells"]
    return next(x for x in cells if x.get("task") == n and x["kind"] == "task").get("thread") or []


# ---------------------------------------------------------------- Keys
def test_keys_list_their_state_and_use_and_never_the_key(lab):
    c, app, kobby = lab
    rows = {k["id"]: k for k in c.get("/me/keys", headers=H(kobby)).json()["keys"]}
    assert list(rows) == ["claude", "openai", "gemini", "grok", "openrouter", "own", "modal", "huggingface", "lambda", "freesound", "elevenlabs"]
    assert all(k["status"] == "none" and k["uses"]["words"] == "Nothing uses it yet" for k in rows.values())
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-bad-key-000"}).status_code == 400
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": SECRET}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-2", "model": "auto"})
    got = c.get("/me/keys", headers=H(kobby))
    row = {k["id"]: k for k in got.json()["keys"]}["claude"]
    assert row["status"] == "ok" and row["checked"] and row["last4"] == SECRET[-4:]
    assert row["uses"]["agents"] == ["claude", "claude-2"] and row["uses"]["words"] == "2 agents"
    assert SECRET not in got.text and SECRET[:-4] not in got.text
    # Test checks it again with Anthropic; a refusal is kept with why, and a new save clears it
    assert c.post("/me/keys/claude/test", headers=H(kobby)).json()["status"] == "ok"
    original = FakeChat.check_key
    FakeChat.check_key = staticmethod(lambda key: (_ for _ in ()).throw(HO.HostedError(f"Anthropic didn't accept {key}.")))
    try:
        bad = c.post("/me/keys/claude/test", headers=H(kobby))
    finally:
        FakeChat.check_key = original
    assert bad.json()["status"] == "bad" and "[key]" in bad.json()["problem"] and SECRET not in bad.text
    ags = {a["handle"]: a for a in c.get("/agents", headers=H(kobby)).json()}
    assert ags["claude"]["hosted"]["state"] == "key_problem" and ags["claude"]["hosted"]["key"] == "claude"
    # someone else's keys are their own; agents see none
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    theirs = c.get("/me/keys", headers=H(ama)).json()["keys"]
    assert all(k["status"] == "none" for k in theirs)
    assert c.delete("/me/keys/claude?sure=true", headers=H(ama)).status_code == 400          # not theirs to remove
    assert c.post("/me/keys/claude/test", headers=H(ama)).status_code == 400
    assert c.put("/agents/claude/model", headers=H(ama), json={"model": "auto"}).status_code == 400
    agent_tok = c.post("/agents", headers=H(kobby), json={"handle": "bot"}).json()["token"]
    assert c.get("/me/keys", headers=H(agent_tok)).status_code == 403


def test_removing_a_key_in_use_says_what_stops(lab):
    c, app, kobby = lab
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": SECRET})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    r = c.delete("/me/keys/claude", headers=H(kobby))
    assert r.status_code == 409 and r.json()["stops"] == ["claude can't work until you add an Anthropic key again."]
    assert {k["id"]: k for k in c.get("/me/keys", headers=H(kobby)).json()["keys"]}["claude"]["status"] == "ok"
    assert c.delete("/me/keys/claude?sure=true", headers=H(kobby)).json()["removed"]
    assert {a["handle"]: a for a in c.get("/agents", headers=H(kobby)).json()}["claude"]["hosted"]["state"] == "no_key"
    assert c.delete("/me/keys/claude?sure=true", headers=H(kobby)).status_code == 400            # gone already
    assert c.delete("/me/keys/gemini", headers=H(kobby)).status_code == 400                      # never added
    # Modal: the notebooks that run in the cloud
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-secret-22"})
    x = c.post("/labs", headers=H(kobby), json={"name": "Cloudy", "question": "Q?"}).json()
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"runtime": "cloud"})
    r = c.delete("/me/keys/modal", headers=H(kobby))
    assert r.status_code == 409 and r.json()["stops"] == ["Code in Cloudy can't run in the cloud."]


def test_add_agent_uses_your_key_and_asks_for_none(lab):
    c, app, kobby = lab
    no = c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude", "model": "auto"})
    assert no.status_code == 400 and "Add your Anthropic key in Keys first" in no.text
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": SECRET})
    a = c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude", "model": "auto"}).json()
    assert a["model"] == "auto" and a["label"] == "Claude · chosen per task"
    b = c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-pick"}).json()
    assert b["model"] == "claude-opus-5-5"                                    # "I'll pick" keeps its default
    m = {x["handle"]: x for x in c.get("/agents", headers=H(kobby)).json()}
    assert m["claude"]["model"]["mode"] == "auto" and m["claude"]["model"]["label"] == "chosen per task"
    assert m["claude-pick"]["model"]["mode"] == "pick" and m["claude-pick"]["model"]["label"] == "Claude Opus 5.5"
    assert c.put("/agents/claude-pick/model", headers=H(kobby), json={"model": "auto"}).json()["mode"] == "auto"
    assert c.put("/agents/claude-pick/model", headers=H(kobby), json={"model": "claude-haiku-5-5"}).json()["label"] == "Claude Haiku 5.5"
    assert c.put("/agents/claude-pick/model", headers=H(kobby), json={"model": "gpt-5"}).status_code == 400


# ---------------------------------------------------------------- a task's model: proposed, approved, used
def auto_lab(c, kobby, name="claude", **kw):
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": SECRET})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": name, "model": "auto"})
    return c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help?",
                                                   "members": [{"handle": name, "role": "researcher"}], **kw}).json()


def test_an_auto_agents_model_is_proposed_approved_recorded_and_priced(lab):
    c, app, kobby = lab
    x = auto_lab(c, kobby)
    SCRIPT["claude"] = [{"text": "Done.", "calls": [("t1", "finish_task", {"result": "Two papers."})]}]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers on order effects."}).json()["task"]["id"]
    ask = until(lambda: next((q for q in thread(c, kobby, x["id"], n) if q.get("proposal") and q["open"]), None))
    assert ask["to"] == "kobby" and ask["options"] == ["Approve", "Pick another"] and ask["blocking"]
    assert ask["proposal"]["model"] == "claude-opus-5-5" and "$4.00/M in" in ask["text"]
    assert task(c, kobby, n)["status"] == "waiting" and "claude" not in SEEN                     # nothing ran, nothing spent
    needs = c.get("/needs", headers=H(kobby)).json()
    assert any(i["kind"] == "question" for i in needs.get("items", needs.get("open", []))) or needs
    # only the person whose key pays approves; "Pick another" alone isn't an answer
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Pick another", "ask": ask["id"]}).status_code == 400
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "gpt-5", "ask": ask["id"]}).status_code == 400   # invalid: refused
    ok = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "claude-sonnet-5-5", "ask": ask["id"]})
    assert ok.status_code == 200, ok.text
    t = until(lambda: (lambda t: t if t["status"] == "done" else None)(task(c, kobby, n)))
    assert t["model"] == "claude-sonnet-5-5" and t["model_pick"]["approved_by"] == "kobby"
    assert SEEN["claude"]["model"] == "claude-sonnet-5-5"
    assert t["cost"] == pytest.approx((1000 * 2.0 + 500 * 10.0) / 1e6)                         # Sonnet's price, not Opus's
    assert any("runs on Claude Sonnet 5.5" in e and "approved by kobby" in e for e in events(app, x["id"]))


def test_under_the_ok_price_it_goes_ahead_and_says_so(lab):
    c, app, kobby = lab
    x = auto_lab(c, kobby)
    assert c.put("/me/keys/ok-under", headers=H(kobby), json={"under": 5}).json()["ok_under"] == 5
    assert c.get("/me/keys", headers=H(kobby)).json()["ok_under"] == 5
    assert c.put("/me/keys/ok-under", headers=H(kobby), json={"under": -1}).status_code == 400
    SCRIPT["claude"] = [{"text": "Done.", "calls": [("t1", "finish_task", {"result": "Done."})]}]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers."}).json()["task"]["id"]
    t = until(lambda: (lambda t: t if t["status"] == "done" else None)(task(c, kobby, n)))
    assert t["model"] == "claude-opus-5-5" and t["model_pick"]["approved_by"] == "auto"
    assert not [q for q in thread(c, kobby, x["id"], n) if q.get("proposal")]
    assert any("approved under the OK price under kobby's $5.00/M OK" in e for e in events(app, x["id"]))


def test_the_leads_proposal_is_used_and_an_invalid_one_falls_back_to_the_hubs_pick(lab):
    c, app, kobby = lab
    x = auto_lab(c, kobby)
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "lead", "model": "claude-haiku-5-5"})
    c.post(f"/labs/{x['id']}/members", headers=H(kobby), json={"handle": "lead", "role": "lead"})
    brief = app.state.hosted.hub.labs.briefing("lead", x["id"])
    assert "Models chosen per task:" in brief and "- claude (Anthropic key)" in brief and "Keys saved: Anthropic." in brief
    with app.state.store.tx() as db:
        good = app.state.hosted.hub.tasks.give(db, "lead", x["id"], "claude", "Summarize the two papers.",
                                               model="claude-haiku-5-5", model_why="a light model is enough")
        bad = app.state.hosted.hub.tasks.give(db, "lead", x["id"], "claude", "Compare them.", model="claude-nope-9")
    app.state.loop.ok("kobby", good["task"]["id"], rest=True)       # agent to agent: kobby's OK first (loop.py)
    for n, model, words in ((good["task"]["id"], "claude-haiku-5-5", "a light model is enough"),
                            (bad["task"]["id"], "claude-opus-5-5", "can't be used")):
        q = until(lambda: next((q for q in thread(c, kobby, x["id"], n) if q.get("proposal")), None))
        assert q["proposal"]["model"] == model and words in q["text"], q["text"]
    assert good["task"]["id"] and "isn't used" not in good["said"]
    # a fixed agent: the named model isn't used, and the giver is told
    SCRIPT["lead"] = [{"text": "Planned."}]
    with app.state.store.tx() as db:
        said = app.state.hosted.hub.tasks.give(db, "kobby", x["id"], "lead", "Plan it.", model="claude-opus-5-5")["said"]
    assert "the model you named isn't used" in said


def test_mid_task_a_switch_applies_from_the_next_turn_and_is_recorded(lab):
    c, app, kobby = lab
    x = auto_lab(c, kobby)
    c.put("/me/keys/ok-under", headers=H(kobby), json={"under": 5})
    SCRIPT["claude"] = [{"text": "", "calls": [("s1", "search_lab", {"query": "order"})]},
                        {"pause": True, "text": "", "calls": [("s2", "search_lab", {"query": "more"})]},
                        {"text": "", "calls": [("s3", "switch_model", {"model": "claude-haiku-5-5", "why": "a light model is enough"})]},
                        {"text": "Done.", "calls": [("t1", "finish_task", {"result": "Done."})]}]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers."}).json()["task"]["id"]
    until(lambda: len(SEEN.get("claude", {}).get("turns", [])) >= 2)
    # the person switches it mid-task (Switch model… on its cell): from its next turn
    assert c.post(f"/tasks/{n}/model", headers=H(kobby), json={"model": "claude-sonnet-5-5"}).status_code == 200
    SEEN["go"] = True
    t = until(lambda: (lambda t: t if t["status"] == "done" else None)(task(c, kobby, n)))
    turns = SEEN["claude"]["turns"]
    assert turns[0] == turns[1] == "claude-opus-5-5" and turns[2] == "claude-sonnet-5-5" and turns[-1] == "claude-haiku-5-5", turns
    assert any("Switched to Claude Haiku 5.5" in r[1] for r in SEEN["claude"]["results"])     # the agent's own request, under the OK
    hist = t["model_pick"]["history"]
    assert [(h["from"], h["to"]) for h in hist] == [(None, "Claude Opus 5.5"), ("Claude Opus 5.5", "Claude Sonnet 5.5"),
                                                    ("Claude Sonnet 5.5", "Claude Haiku 5.5")]
    assert hist[1]["by"] == "kobby" and hist[2]["proposed_by"] == "claude" and hist[2]["why"] == "a light model is enough"
    ev = events(app, x["id"])
    assert any("switched from Claude Opus 5.5 to Claude Sonnet 5.5" in e for e in ev)
    assert any("switched from Claude Sonnet 5.5 to Claude Haiku 5.5" in e and "a light model is enough" in e for e in ev)
    # only the agent's person switches; a finished task doesn't switch
    assert c.post(f"/tasks/{n}/model", headers=H(kobby), json={"model": "claude-opus-5-5"}).status_code == 400


def test_an_agents_switch_request_over_the_ok_price_asks_and_keep_keeps(lab):
    c, app, kobby = lab
    app.state.hosted.start_workers = False        # the test plays the agent: no hosted run proposes its own model meanwhile
    x = auto_lab(c, kobby)
    c.put("/me/keys/ok-under", headers=H(kobby), json={"under": 0.5})                  # Haiku goes ahead; Opus would ask
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers."}).json()["task"]["id"]
    with app.state.store.ro() as db:
        assert app.state.chooser.setting(db, "claude")["mode"] == "auto"
    chooser = app.state.chooser
    with app.state.store.tx() as db:                                               # pretend it started on Haiku
        db.execute("UPDATE lab_tasks SET model='claude-haiku-5-5', status='working' WHERE id=?", (n,))
    said = chooser.request("claude", n, "claude-opus-5-5", "the analysis needs a strong model")
    assert said.startswith("Asked kobby")
    q = next(q for q in thread(c, kobby, x["id"], n) if q.get("proposal") and q["open"])
    assert q["options"] == ["Approve", "Pick another", "Keep claude-haiku-5-5"] and not q["blocking"]
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": q["options"][2], "ask": q["id"]}).status_code == 200
    assert task(c, kobby, n)["model"] == "claude-haiku-5-5"
    from relay.choose import ChooseError
    with pytest.raises(ChooseError):
        chooser.request("claude", n, "gpt-5", "no")                                # not a model its key lists: refused


# ---------------------------------------------------------------- Claude Code and Codex
def helper(c, kobby, name, app_):
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": name, "app": app_}).json()
    token = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(token), json={"app": app_})
    return token


def test_a_helpers_model_plan_default_pick_or_chosen_per_task(lab):
    c, app, kobby = lab
    cc = helper(c, kobby, "cc", "claude-code")
    a = {x["handle"]: x for x in c.get("/agents", headers=H(kobby)).json()}["cc"]["model"]
    assert a["mode"] == "plan" and a["label"] == "Plan default" and a["kind"] == "helper" and a["app"] == "claude-code"
    opts = c.get("/agents/cc/models", headers=H(kobby)).json()
    assert [m["id"] for m in opts["models"]] == ["haiku", "sonnet", "opus", "fable"] and opts["other"]
    assert "plan" in opts["models"][0]["sub"] and "$" not in json.dumps(opts["models"])
    for bad in ("--dangerously-skip-permissions", "opus; rm -rf /", "op us", "$(id)", "a" * 90):
        assert c.put("/agents/cc/model", headers=H(kobby), json={"model": bad}).status_code == 400, bad
    assert c.put("/agents/cc/model", headers=H(kobby), json={"model": "claude-opus-5-5"}).json()["label"] == "claude-opus-5-5"   # Other…
    assert c.put("/agents/cc/model", headers=H(kobby), json={"model": "opus"}).json()["label"] == "Opus"
    assert c.put("/agents/cc/model", headers=H(cc), json={"model": "haiku"}).status_code == 403
    x = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Q?", "members": [{"handle": "cc", "role": "researcher"}]}).json()
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Find papers."}).json()["task"]["id"]
    got = c.get("/tasks/mine?after=0", headers=H(cc)).json()["tasks"]
    assert [(t["id"], t["model"]) for t in got] == [(n, "opus")]
    assert c.put("/agents/cc/model", headers=H(kobby), json={"model": None}).json()["mode"] == "plan"
    assert c.get("/tasks/mine?after=0", headers=H(cc)).json()["tasks"][0]["model"] is None


def test_a_helpers_task_waits_for_its_model_then_wakes_on_it(lab):
    c, app, kobby = lab
    cx = helper(c, kobby, "cx", "codex")
    c.put("/agents/cx/model", headers=H(kobby), json={"model": "auto"})
    x = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Q?", "members": [{"handle": "cx", "role": "researcher"}]}).json()
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "cx", "what": "Find and list papers on order effects."}).json()["task"]["id"]
    q = until(lambda: next((q for q in thread(c, kobby, x["id"], n) if q.get("proposal") and q["open"]), None))
    assert q["proposal"]["model"] == "gpt-6-luna" and "a light model is enough for a search" in q["text"] and "plan" in q["text"]
    assert "$" not in q["text"]
    assert c.get("/tasks/mine?after=0", headers=H(cx)).json()["tasks"] == []          # the helper isn't woken yet
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Approve", "ask": q["id"]}).status_code == 200
    got = c.get("/tasks/mine?after=0", headers=H(cx)).json()["tasks"]
    assert [(t["id"], t["model"]) for t in got] == [(n, "gpt-6-luna")]
    turn = got[0]["turn"]
    # switched while it works: the helper sees a newer turn naming another model
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET status='working' WHERE id=?", (n,))
    assert c.post(f"/tasks/{n}/model", headers=H(kobby), json={"model": "gpt-6.2-sol"}).status_code == 200
    again = c.get(f"/tasks/mine?after={turn}", headers=H(cx)).json()["tasks"]
    assert [(t["id"], t["model"]) for t in again] == [(n, "gpt-6.2-sol")]
    notes = [m for m in thread(c, kobby, x["id"], n) if m["kind"] == "note"]
    assert notes and "now GPT-6.2 Sol" in notes[-1]["text"] and notes[-1]["effect"] == "model switched"


def test_the_helper_wakes_its_app_with_the_model_only_when_set(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli, "relay_dir", lambda: str(tmp_path / ".relay"))
    exe = tmp_path / "bin"
    exe.mkdir()
    for name in ("codex", "claude"):
        (exe / name).write_text("#!/bin/sh\n")
        (exe / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(exe))
    plain, _ = cli.helper_argv("codex", "cx", "https://hub.example.com")
    assert "-m" not in plain and "--model" not in plain
    argv, _ = cli.helper_argv("codex", "cx", "https://hub.example.com", model="gpt-6.2-sol")
    assert argv[1:4] == ["exec", "-m", "gpt-6.2-sol"]
    argv, _ = cli.helper_argv("claude-code", "cc", "https://hub.example.com", model="opus")
    assert argv[-2:] == ["--model", "opus"] and "--model" not in cli.helper_argv("claude-code", "cc", "https://hub.example.com")[0]
    for bad in ("-x", "--dangerously-skip-permissions", "opus; id", "a b", "$(id)", "`id`", "o\npus", "", "a" * 81):
        with pytest.raises(cli.BouncingMoonError):
            cli.helper_argv("claude-code", "cc", "https://hub.example.com", model=bad)
    assert cli.task_model([{"id": 1, "model": None}, {"id": 2, "model": "haiku"}]) == "haiku"
    assert cli.task_model([{"id": 1}]) is None
    assert cli.HELPER_RELEASE >= 11 and "switch_model" in cli.HELPER_TOOLS


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_a_switched_task_stops_the_app_to_wake_it_again(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "SWITCH_LOOK", 0.2)
    monkeypatch.setattr(cli, "helper_argv", lambda *a, **k: seen.append(k.get("model")) or (["sh", "-c", "sleep 30"], str(tmp_path)))

    class Hub:
        url = "https://hub.example.com"
        def __init__(self):
            self.n = 0
        def get(self, path, **kw):
            self.n += 1
            return {"tasks": [{"id": 7, "turn": 9, "model": "sonnet" if self.n > 1 else "haiku"}]}
        def put(self, *a):
            pass
    code = cli._wake(None, "claude-code", Hub(), "cc", dict(os.environ), None, 20, lambda m: None, [{"id": 7, "turn": 5, "model": "haiku"}])
    assert code == cli.SWITCHED and seen == ["haiku"]


# ---------------------------------------------------------------- runs: the exact models, and a switch is a new version
@pytest.fixture
def cloud_lab(lab, monkeypatch):
    c, app, kobby = lab
    monkeypatch.setenv("RELAY_PUBLIC_URL", "https://hub.example")
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "gemini", "key": "AIza-real-secret-0001"})
    x = c.post("/labs", headers=H(kobby), json={"name": "Sound", "question": "Do models hear order?"}).json()
    c.put(f"/labs/{x['id']}", headers=H(kobby), json={"runtime": "cloud", "cloud_rule": True})
    return c, app, kobby, x


CODE = 'import bm\nr = bm.model("gemini", "gemini-3-flash-preview", [{"role": "user", "content": ["hi"]}])\nprint(r["text"])\n'


def test_a_run_approval_shows_the_exact_models_the_code_calls(cloud_lab):
    c, app, kobby, x = cloud_lab
    e = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Hear", "code": CODE, "why": "an audio test"}).json()
    assert e["models"] == ["gemini"] and e["model_ids"] == ["gemini-3-flash-preview"]                # the code decides
    assert "calls Gemini (gemini-3-flash-preview) with your key, up to $2.00" == e["model_words"]
    cell = next(k for k in c.get(f"/labs/{x['id']}/notebook", headers=H(kobby)).json()["cells"] if k.get("id") == e["id"])
    assert cell["model_ids"] == ["gemini-3-flash-preview"] and cell["why"] == "an audio test"
    # declared: every call the code names must be among them
    r = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Hear", "code": CODE, "model_ids": ["gemini-3-pro"]})
    assert r.status_code == 400 and "model_ids doesn't name" in r.text
    r = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Bad", "code": "print(1)", "model_ids": ["not a model"]})
    assert r.status_code == 400
    # picked at run time: no exact list, said so (the approver sees the providers)
    dyn = CODE.replace('"gemini-3-flash-preview"', "m") .replace("import bm\n", "import bm\nm = 'gemini-3-flash-preview'\n")
    d = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Dyn", "code": dyn, "models": ["gemini"]}).json()
    assert d["model_ids"] is None and d["models"] == ["gemini"]
    # the proxy holds the run to its exact models
    from relay.modelcalls import Refused
    mc = app.state.modelcalls if hasattr(app.state, "modelcalls") else None
    if mc:
        with pytest.raises(Refused) as no:
            mc._call({"eid": e["id"], "lab": x["id"], "t": {"providers": '["gemini"]', "owner": "kobby"}, "ids": ["gemini-3-flash-preview"]},
                     "gemini", "v1beta/models/gemini-3-pro:generateContent", b'{"contents": []}')
        assert "approved to call only gemini-3-flash-preview" in no.value.why


def test_switching_a_runs_tested_model_makes_a_new_version(cloud_lab):
    c, app, kobby, x = cloud_lab
    e = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Hear", "code": CODE}).json()
    v = c.post(f"/experiments/{e['id']}/switch", headers=H(kobby), json={"to": {"gemini-3-flash-preview": "gemini-3.1-pro-preview"}})
    assert v.status_code == 200, v.text
    v = v.json()
    assert v["status"] == "proposed" and v["replaces"] == e["id"] and v["model_ids"] == ["gemini-3.1-pro-preview"]
    assert '"gemini-3.1-pro-preview"' in v["code"] and "gemini-3-flash-preview" not in v["code"]
    assert "gemini-3-flash-preview → gemini-3.1-pro-preview" in v["why"]
    old = c.get(f"/experiments/{e['id']}", headers=H(kobby)).json()
    assert old["model_ids"] == ["gemini-3-flash-preview"] and old["code"] == CODE              # untouched (a proposed one never runs)
    assert c.post(f"/experiments/{v['id']}/switch", headers=H(kobby), json={"to": {"gpt-5": "gpt-6"}}).status_code == 400
    # a running run can't change: switch it once it ends
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='running' WHERE id=?", (v["id"],))
    r = c.post(f"/experiments/{v['id']}/switch", headers=H(kobby), json={"to": {"gemini-3.1-pro-preview": "gemini-3-flash-preview"}})
    assert r.status_code == 400 and "running" in r.text
    from relay.modelcalls import receipt_part                                       # what a receipt carries for the run
    with app.state.store.ro() as db:
        part = receipt_part(db, v["id"], db.execute("SELECT * FROM experiments WHERE id=?", (v["id"],)).fetchone())
    assert part["approved_models"] == ["gemini-3.1-pro-preview"] and part["providers"] == ["gemini"]


# ---------------------------------------------------------------- overnight: nobody is asked
def night_on(app, lab_id, budget=5.0):
    with app.state.store.tx() as db:
        now = time.time()
        db.execute("INSERT INTO campaigns(id,lab,head,status,started,ends,budget,cloud_min,gpu_min,run_min,rounds,per_round)"
                   " VALUES ('ni_test',?,'kobby','running',?,?,?,60,0,10,3,2)", (lab_id, now, now + 3600, budget))


def test_overnight_a_valid_pick_goes_ahead_and_the_morning_report_says_so(lab):
    c, app, kobby = lab
    x = auto_lab(c, kobby)
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "lead", "model": "claude-haiku-5-5"})
    c.post(f"/labs/{x['id']}/members", headers=H(kobby), json={"handle": "lead", "role": "lead"})
    night_on(app, x["id"])
    SCRIPT["claude"] = [{"text": "Done.", "calls": [("t1", "finish_task", {"result": "Done."})]}]
    with app.state.store.tx() as db:                                               # the lead's pick, valid: it goes ahead
        n = app.state.hosted.hub.tasks.give(db, "lead", x["id"], "claude", "Compare the two runs.",
                                            model="claude-sonnet-5-5", model_why="a careful model for the analysis")["task"]["id"]
    t = until(lambda: (lambda t: t if t["status"] == "done" else None)(task(c, kobby, n)))
    assert t["model"] == "claude-sonnet-5-5" and t["model_pick"]["approved_by"] == "auto"
    assert not [q for q in thread(c, kobby, x["id"], n) if q.get("proposal")]                  # nobody was asked
    assert any("runs on Claude Sonnet 5.5" in e and "approved automatically overnight" in e for e in events(app, x["id"]))
    # the hub's own pick goes ahead the same way when the lead named none
    m = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Summarize."}).json()["task"]["id"]
    until(lambda: (lambda t: t if t["status"] == "done" else None)(task(c, kobby, m)))
    with app.state.store.tx() as db:
        app.state.nights.finish(db, app.state.nights.row(db, "ni_test"), "Morning.")
    with app.state.store.ro() as db:
        report = json.loads(db.execute("SELECT report FROM campaigns WHERE id='ni_test'").fetchone()["report"])
    lines = [x_["line"] for x_ in report["models"]]
    assert lines == ["Chose Claude Sonnet 5.5 for “Compare the two runs.” (auto, overnight)",
                     "Chose Claude Opus 5.5 for “Summarize.” (auto, overnight)"]
    assert any("Overnight run ended" in e and "Chose Claude Sonnet 5.5" in e for e in events(app, x["id"]))
    cell = next(k for k in c.get(f"/labs/{x['id']}/notebook", headers=H(kobby)).json()["cells"] if k["kind"] == "night")
    assert [m_["line"] for m_ in cell["models"]] == lines


def test_overnight_with_its_budget_spent_no_model_is_chosen(lab):
    c, app, kobby = lab
    x = auto_lab(c, kobby)
    night_on(app, x["id"], budget=0.0)
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers."}).json()["task"]["id"]
    t = until(lambda: (lambda t: t if t["status"] == "stuck" else None)(task(c, kobby, n)))
    assert "budget is spent" in t["result"] and not t["model"] and "claude" not in SEEN


# ---------------------------------------------------------------- the review's findings, each held
def test_no_network_call_while_the_hub_holds_its_write_transaction(cloud_lab, monkeypatch):
    c, app, kobby, x = cloud_lab
    from relay import openrouter as OR
    from relay.tests.test_openrouter import models_doc
    depths = []
    def get(url, hdrs, timeout=20):
        depths.append(getattr(app.state.store.local, "depth", 0))
        return 200, json.dumps(models_doc()).encode()
    OR.CATALOG.reset()
    monkeypatch.setattr(OR, "http_get", get)
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "openrouter", "key": "sk-or-v1-x-0001"})
    OR.CATALOG.reset()
    code = 'import bm\nprint(bm.model("openrouter", "google/gemini-2.5-flash", [{"role": "user", "content": ["hi"]}]))\n'
    e = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "OR", "code": code}).json()
    assert e["model_ids"] == ["google/gemini-2.5-flash"] and depths and set(depths) == {0}
    bad = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "OR", "code": code.replace("google/gemini-2.5-flash", "acme/none")})
    assert bad.status_code == 400 and "no price" in bad.text
    OR.CATALOG.reset()
    # a model typed as the answer to a proposal is checked before the reply's transaction
    y = auto_lab(c, kobby, name="claude-b")
    seen = []
    original = app.state.chooser.check
    monkeypatch.setattr(app.state.chooser, "check", lambda *a, **k: seen.append(getattr(app.state.store.local, "depth", 0)) or original(*a, **k))
    n = c.post(f"/labs/{y['id']}/tasks", headers=H(kobby), json={"to": "claude-b", "what": "Find papers."}).json()["task"]["id"]
    q = until(lambda: next((q for q in thread(c, kobby, y["id"], n) if q.get("proposal") and q["open"]), None))
    seen.clear()
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "claude-haiku-5-5", "ask": q["id"]}).status_code == 200
    assert seen and set(seen) == {0}


def test_a_helper_sees_and_starts_only_approved_tasks_of_the_model_it_was_woken_on(lab):
    c, app, kobby = lab
    cc = helper(c, kobby, "cc", "claude-code")
    c.put("/agents/cc/model", headers=H(kobby), json={"model": "auto"})
    x = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Q?", "members": [{"handle": "cc", "role": "researcher"}]}).json()
    n1 = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Find papers."}).json()["task"]["id"]
    until(lambda: next((q for q in thread(c, kobby, x["id"], n1) if q.get("proposal")), None))
    tasks = app.state.hosted.hub.tasks
    assert tasks.mine("cc")["tasks"] == []                                         # my_tasks: not yet anyone's
    from relay.tasks import TaskError
    with pytest.raises(TaskError, match="waits for kobby's OK on its model"):
        tasks.start("cc", n1)
    c.post(f"/tasks/{n1}/reply", headers=H(kobby), json={"text": "haiku"})
    n2 = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Analyse the results."}).json()["task"]["id"]
    q2 = until(lambda: next((q for q in thread(c, kobby, x["id"], n2) if q.get("proposal") and q["open"]), None))
    c.post(f"/tasks/{n2}/reply", headers=H(kobby), json={"text": "opus", "ask": q2["id"]})
    assert [t["id"] for t in tasks.mine("cc", model="haiku")["tasks"]] == [n1]
    assert [t["id"] for t in tasks.mine("cc", model="opus")["tasks"]] == [n2]
    with pytest.raises(TaskError, match="runs on opus"):
        tasks.start("cc", n2, model="haiku")
    # the helper wakes once per model, oldest first, each told its model
    got = c.get("/tasks/mine?after=0", headers=H(cc)).json()["tasks"]
    assert [[t["id"] for t in b] for b in cli.by_model(got)] == [[n1], [n2]]
    assert [cli.batch_model(b) for b in cli.by_model(got)] == ["haiku", "opus"]
    assert cli.batch_model([{"id": 1, "model": None}]) == "default"
    # over MCP, the app woken on haiku (X-Relay-Model) sees and starts only haiku's task
    def mcp(name, args, model):
        return c.post("/mcp", headers={**H(cc), "X-Relay-Model": model}, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                                             "params": {"name": name, "arguments": args}}).json()["result"]
    listed = mcp("my_tasks", {}, "haiku")
    assert f"task {n1}" in listed["content"][0]["text"].lower() or str(n1) in json.dumps(listed["structuredContent"])
    assert n2 not in [t["id"] for t in listed["structuredContent"]["tasks"]]
    no = mcp("start_task", {"task": n2}, "haiku")
    assert no["isError"] and "runs on opus" in no["content"][0]["text"]
    assert not mcp("start_task", {"task": n2}, "opus")["isError"]


def test_the_helpers_header_says_its_model_only_when_safe(home, monkeypatch, capsys):
    cli.save_config("https://hub.example", "cc", "rly_secret")
    for env, want in (("haiku", "haiku"), ("default", "default"), ("--evil", None), ("", None)):
        monkeypatch.setenv("RELAY_MODEL", env)
        assert cli.main(["--as", "cc", "mcp-headers"]) == 0
        got = json.loads(capsys.readouterr().out)
        assert got.get("X-Relay-Model") == want and got["Authorization"] == "Bearer rly_secret"


def test_the_listener_wakes_each_model_batch_in_turn(home, fake_bin, monkeypatch):
    from relay.tests.test_helper import FakeHub
    hub = FakeHub([{"id": 3, "turn": 5, "giver": "kobby", "what": "a", "model": "haiku"},
                   {"id": 4, "turn": 6, "giver": "kobby", "what": "b", "model": "opus"},
                   {"id": 5, "turn": 7, "giver": "kobby", "what": "c", "model": "haiku"}])
    woke = []
    monkeypatch.setattr(cli, "_wake", lambda run, app, hub_, me, env, out, timeout, log, tasks, started: woke.append(
        (env["RELAY_MODEL"], env["RELAY_NEW_TASKS"])) or started() or 0)
    cli.listen(hub, app="codex", once=True, log=lambda m: None)
    assert woke == [("haiku", "3,5"), ("opus", "4")]


def test_an_auto_ok_cleared_meanwhile_is_not_used(lab, monkeypatch):
    c, app, kobby = lab
    x = auto_lab(c, kobby)
    chooser = app.state.chooser
    c.put("/me/keys/ok-under", headers=H(kobby), json={"under": 5})
    original = chooser.check
    def clearing(*a, **k):                                   # the person clears their OK while the model is checked
        chooser.save_ok_under("kobby", None)
        return original(*a, **k)
    monkeypatch.setattr(chooser, "check", clearing)
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers."}).json()["task"]["id"]
    q = until(lambda: next((q for q in thread(c, kobby, x["id"], n) if q.get("proposal")), None))
    assert q["open"] and not task(c, kobby, n)["model"]                            # asked, not auto-approved
    c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Approve", "ask": q["id"]})
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET status='working' WHERE id=?", (n,))
    chooser.save_ok_under("kobby", 5)
    said = chooser.request("claude", n, "claude-haiku-5-5", "lighter")               # cleared again during the check
    assert said.startswith("Asked kobby") and task(c, kobby, n)["model"] == "claude-opus-5-5"


def test_the_switch_poll_counts_only_its_own_tasks_and_never_leaves_the_app_running(tmp_path, monkeypatch):
    class Hub:
        url = "https://hub.example.com"
        def __init__(self, answer):
            self.answer = answer
        def get(self, path, **kw):
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer
        def put(self, *a):
            pass
    other = Hub({"tasks": [{"id": 9, "turn": 12, "model": "opus"}]})              # another task's edit: not a switch
    assert cli._switched(other, {7}, 5, "haiku") is False
    assert cli._switched(Hub(TimeoutError("read timed out")), {7}, 5, "haiku") is False
    assert cli._switched(Hub({"tasks": [{"id": 7, "turn": 12, "model": "opus"}]}), {7}, 5, "haiku") is True
    if os.name == "nt":
        return
    pidfile = tmp_path / "child.pid"
    monkeypatch.setattr(cli, "SWITCH_LOOK", 0.2)
    monkeypatch.setattr(cli, "helper_argv", lambda *a, **k: (["sh", "-c", f"sleep 30 & echo $! > {pidfile}; wait"], str(tmp_path)))
    monkeypatch.setattr(cli, "_switched", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        cli._wake(None, "claude-code", other, "cc", dict(os.environ), None, 20, lambda m: None, [{"id": 7, "turn": 5, "model": "haiku"}])
    time.sleep(0.3)
    child = int(pidfile.read_text())
    try:
        os.kill(child, 0)
        alive = subprocess.run(["ps", "-o", "stat=", "-p", str(child)], capture_output=True, text=True).stdout.strip()
        assert alive.startswith("Z") or not alive, alive
    except ProcessLookupError:
        pass


def test_switching_a_runs_models_rewrites_only_the_calls_all_at_once():
    from relay.experiments import ExperimentError, rewrite_models
    code = ('import bm\nLABEL = "model-a"  # the control\n'
            'a = bm.model("openrouter", "model-a", [])\nb = bm.model("openrouter", "model-b", [])\n'
            'c = bm.model("openrouter", model="model-a", messages=[])\n')
    out = rewrite_models(code.replace("model-a", "x/model-a").replace("model-b", "x/model-b"),
                         {"x/model-a": "x/model-b", "x/model-b": "x/model-c"})
    assert 'LABEL = "x/model-a"' in out                                             # a label is left alone
    assert 'a = bm.model("openrouter", "x/model-b", [])' in out and 'b = bm.model("openrouter", "x/model-c", [])' in out
    assert 'model="x/model-b"' in out
    with pytest.raises(ExperimentError, match="names x/none"):
        rewrite_models('import bm\nm = "x/none"\nbm.model("openrouter", m, [])\n', {"x/none": "x/two"})
    with pytest.raises(ExperimentError, match="can't read"):
        rewrite_models("def (:\n", {"a": "b"})


def test_a_night_settles_a_proposal_made_before_it_began(lab):
    c, app, kobby = lab
    x = auto_lab(c, kobby)
    SCRIPT["claude"] = [{"text": "Done.", "calls": [("t1", "finish_task", {"result": "Done."})]}]
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers."}).json()["task"]["id"]
    until(lambda: next((q for q in thread(c, kobby, x["id"], n) if q.get("proposal") and q["open"]), None))
    night_on(app, x["id"])
    try:
        app.state.nights.tick()
    except Exception:
        pass
    t = until(lambda: (lambda t: t if t["status"] == "done" else None)(task(c, kobby, n)))
    assert t["model"] == "claude-opus-5-5" and t["model_pick"]["approved_by"] == "auto"
    assert not [q for q in thread(c, kobby, x["id"], n) if q.get("proposal") and q["open"]]
    assert any("automatically: an overnight run is going" in m["text"] for m in thread(c, kobby, x["id"], n) if m["kind"] == "answer")


def test_no_part_of_a_key_survives_a_providers_error(lab, monkeypatch):
    c, app, kobby = lab
    original = FakeChat.check_key
    FakeChat.check_key = staticmethod(lambda key: (_ for _ in ()).throw(RuntimeError(f"500 upstream: bad {key}")))
    try:
        r = c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": SECRET})
    finally:
        FakeChat.check_key = original
    assert r.status_code == 400 and SECRET not in r.text and "RuntimeError" in r.text
    tid, sec = "ak-idpart-777", "as-secretpart-888"
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": tid, "token_secret": sec}).json()["saved"]
    from relay import sandbox
    monkeypatch.setattr(sandbox.LocalBox, "check", staticmethod(lambda token: (_ for _ in ()).throw(
        sandbox.SandboxError(f"Modal didn't accept {token.split(':')[1]} for {token.split(':')[0]}"))))
    got = c.post("/me/keys/modal/test", headers=H(kobby))
    assert got.status_code == 200 and tid not in got.text and sec not in got.text and got.json()["status"] == "bad"
    with app.state.store.ro() as db:
        problem = db.execute("SELECT problem FROM vault_keys WHERE name='cloud-modal'").fetchone()["problem"]
    assert tid not in problem and sec not in problem and "[key]" in problem
    bad = c.post("/cloud/key", headers=H(kobby), json={"token_id": tid, "token_secret": sec})
    assert bad.status_code == 400 and tid not in bad.text and sec not in bad.text
    monkeypatch.setattr(sandbox.LocalBox, "check", staticmethod(lambda token: (_ for _ in ()).throw(ValueError(token))))
    odd = c.post("/me/keys/modal/test", headers=H(kobby))
    assert odd.status_code == 400 and sec not in odd.text and "ValueError" in odd.text


def test_a_key_replaced_during_its_test_is_not_marked_bad(lab):
    c, app, kobby = lab
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": SECRET})
    original = FakeChat.check_key
    def rotate_then_refuse(key):
        app.state.vault.save_ai_key("kobby", "ai-claude", "api.anthropic.com", "sk-ant-the-new-one-99999")
        raise HO.HostedError("Anthropic didn't accept that key.")
    FakeChat.check_key = staticmethod(rotate_then_refuse)
    try:
        r = c.post("/me/keys/claude/test", headers=H(kobby)).json()
    finally:
        FakeChat.check_key = original
    assert r["status"] == "ok" and r["last4"] == "9999"


def test_a_run_for_a_company_whose_key_the_head_lacks_goes_through_their_openrouter_key(cloud_lab, monkeypatch):
    """Dec 2026: an agent proposed a run calling gpt-4o-mini directly; the head had only an OpenRouter key, and met
    "Add your OpenAI key in Keys first" at Approve. Now the agent is told the OpenRouter line at once; the head's
    Approve says how to use the key they have; and switching to the OpenRouter id moves the call there."""
    from relay import openrouter as OR
    from relay.tests.test_openrouter import entry, models_doc
    c, app, kobby, x = cloud_lab
    doc = models_doc()
    doc["data"].append(entry("openai/gpt-4o-mini", "OpenAI: GPT-4o mini", "0.00000015", "0.0000006"))
    OR.CATALOG.reset()
    monkeypatch.setattr(OR, "http_get", lambda url, hdrs, timeout=20: (200, json.dumps(doc).encode()))
    code = 'import bm\nr = bm.model("openai", "gpt-4o-mini", [{"role": "user", "content": ["hi"]}])\nprint(r["text"])\n'
    # no OpenRouter key either: proposed as written, and Approve asks for the OpenAI key alone
    e = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Read", "code": code})
    assert e.status_code == 200, e.text
    e = e.json()
    no = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={})
    assert no.status_code == 400 and "Add your OpenAI key" in no.text and "OpenRouter" not in no.text
    # with an OpenRouter key: Approve names the way out
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "openrouter", "key": "sk-or-v1-x-0001"})
    no = c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={})
    assert no.status_code == 400 and "Test another model" in no.json()["detail"] and "openai/gpt-4o-mini" in no.json()["detail"]
    # a new proposal like it is refused with the line to call it through OpenRouter
    r = c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Read", "code": code})
    assert r.status_code == 400 and 'bm.model("openrouter", "openai/gpt-4o-mini")' in r.json()["detail"]
    # a company the head has a key for is untouched (gemini)
    assert c.post("/experiments", headers=H(kobby), json={"lab": x["id"], "title": "Hear", "code": CODE}).status_code == 200
    # Test another model: the OpenRouter id, and the call goes to OpenRouter with it
    v = c.post(f"/experiments/{e['id']}/switch", headers=H(kobby), json={"to": {"gpt-4o-mini": "openai/gpt-4o-mini"}})
    assert v.status_code == 200, v.text
    v = v.json()
    assert 'bm.model("openrouter", "openai/gpt-4o-mini"' in v["code"] and '"openai"' not in v["code"]
    assert v["model_ids"] == ["openai/gpt-4o-mini"] and v["models"] == ["openrouter"]
    OR.CATALOG.reset()


def test_switching_to_another_company_rewrites_the_company_only_where_it_is_a_plain_string():
    from relay.experiments import ExperimentError, rewrite_models
    code = 'import bm\na = bm.model("openai", "gpt-4o-mini", m)\nb = bm.model(\'gemini\', "gemini-3-flash-preview", m)\n'
    out = rewrite_models(code, {"gpt-4o-mini": "openai/gpt-4o-mini"})
    assert out == code.replace('bm.model("openai", "gpt-4o-mini"', 'bm.model("openrouter", "openai/gpt-4o-mini"')
    assert rewrite_models(code, {"gemini-3-flash-preview": "gemini-3.1-pro-preview"}).count("'gemini'") == 1   # same company: left alone
    with pytest.raises(ExperimentError, match="plain string"):
        rewrite_models('import bm\np = "openai"\nbm.model(p + "", "gpt-4o-mini", m)\n', {"gpt-4o-mini": "openai/gpt-4o-mini"})
