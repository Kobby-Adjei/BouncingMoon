"""Agents BouncingMoon runs itself: a task given to one starts at once, uses the lab's tools, shows its progress and cost,
stops at the lab's limit or when asked, and the person's AI key is never seen or usable by any agent."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from relay import hosted as HO
from relay.hub import create_app

ADMIN = "ho-admin"
SCRIPT: dict = {}          # what the scripted model does, by agent name: a list of turns
SEEN: dict = {}            # what each scripted run was told: system, task, tool results


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


class FakeChat:
    """Stands in for a company's API: plays SCRIPT[agent] turn by turn and records what it was given."""
    def __init__(self, key, model, system, user, web=True):
        self.me = next(n for n in SCRIPT if f"You are {n}," in system)
        self.key, self.turns = key, list(SCRIPT[self.me])
        SEEN[self.me] = {"system": system, "task": user, "results": [], "model": model, "key": key}

    def step(self, on_text, stopping):
        t = self.turns.pop(0) if self.turns else {"text": "done"}
        if t.get("wait"):                                  # a long turn: runs until someone presses Stop
            for _ in range(100):
                if stopping():
                    break
                time.sleep(0.05)
        if t.get("boom"):
            raise RuntimeError(f"bad request with key {self.key}")
        for piece in (t.get("text") or "").split(" "):
            on_text(piece + " ")
        return HO.Turn(t.get("text", ""), t.get("calls", []), "tools" if t.get("calls") else "end", 1000, 500)

    def results(self, outs, pics=None):
        SEEN[self.me]["results"].extend(outs)
        SEEN[self.me].setdefault("pics", {}).update(pics or {})

    @staticmethod
    def check_key(key):
        if key == "sk-bad-key-000":
            raise HO.HostedError("Anthropic didn't accept that key.")

    @staticmethod
    def models(key):
        return ["gpt-test"]


@pytest.fixture
def lab(tmp_path):
    SCRIPT.clear(); SEEN.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={"claude": FakeChat, "openai": FakeChat, "gemini": FakeChat, "grok": FakeChat},
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    return c, app, kobby


def until(fn, seconds=6.0):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def setup(c, kobby, **lab_kw):
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-bad-key-000"}).status_code == 400
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-real-secret-123"}).json()["saved"]
    a = c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"}).json()
    assert a["model"] == "claude-opus-5-5" and a["label"] == "Claude Opus 5.5"
    lab = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help?",
                                                  "members": [{"handle": "claude", "role": "lead"}], **{"method": "ready_standard", **lab_kw}}).json()
    return lab


def give(c, kobby, lab, what="Find papers on order effects."):
    return c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": what}).json()


def test_a_task_runs_at_once_with_the_labs_tools_and_its_cost(lab):
    c, app, kobby = lab
    SCRIPT["claude"] = [
        {"text": "Let me look.", "calls": [("t1", "search_lab", {"query": "order effects"}), ("t2", "lab_files", {})]},
        {"text": "", "calls": [("t3", "read_file", {"id": "m_nope"}), ("t4", "search_lab", {"query": 5})]},
        {"text": "Found it.", "calls": [("t5", "finish_task", {"result": "Two papers, both at 7B. No 1B evidence yet."})]},
    ]
    labx = setup(c, kobby)
    given = give(c, kobby, labx)
    assert "BouncingMoon runs claude: it starts now." in given["said"]
    n = given["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["result"].startswith("Two papers") and t["tokens_in"] == 3000 and t["tokens_out"] == 1500
    assert t["cost"] == pytest.approx((3000 * 4 + 1500 * 20) / 1e6)                     # Claude Opus 5.5 prices
    assert "Found it." in (t["progress"] or "")
    seen = SEEN["claude"]
    assert "Your role: lead" in seen["system"] and "Does short-first help?" in seen["system"] and "finish_task" in seen["system"]
    assert "Find papers on order effects." in seen["task"]
    res = {i: (text, err) for i, text, err in seen["results"]}
    assert not res["t1"][1] and "matches \"order effects\"" in res["t1"][0]          # nothing found yet: said plainly
    assert res["t2"][0] == "The lab has no files yet."
    assert res["t3"][1] and "isn't one of this lab's files" in res["t3"][0]        # only the lab's own files
    assert res["t4"][1] and "query must be a string" in res["t4"][0]                 # inputs are checked
    lab_now = c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()
    assert lab_now["spent"] == pytest.approx(t["cost"], abs=1e-4) and lab_now["budget"] == 5.0
    ags = {a["handle"]: a for a in c.get("/agents", headers=H(kobby)).json()}
    assert ags["claude"]["answers"] == "relay" and ags["claude"]["hosted"]["model"] == "claude-opus-5-5"


def test_the_ai_key_is_relays_alone(lab):
    c, app, kobby = lab
    SCRIPT["claude"] = [{"boom": True}]
    labx = setup(c, kobby)
    codex = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    listed = c.post("/mcp", headers=H(codex), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]
    assert not {"saved_keys", "call_api"} & {x["name"] for x in listed["tools"]}      # no tool reaches a key
    n = give(c, kobby, labx)["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] == "stuck" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert "[key]" in t["result"] and "sk-ant-real-secret-123" not in t["result"]       # an error never shows the key
    assert "sk-ant-real-secret-123" not in str(c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json())


def test_stop_limits_and_a_model_that_never_calls_finish(lab):
    c, app, kobby = lab
    SCRIPT["claude"] = [{"text": "Working on it", "wait": True}]
    labx = setup(c, kobby)
    n = give(c, kobby, labx)["task"]["id"]
    until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "working")
    assert c.post(f"/tasks/{n}/stop", headers=H(kobby)).json()["stopping"]
    t = until(lambda: (lambda x: x if x["status"] == "stopped" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["result"] is None                                 # stopped, not finished: nothing written as its result
    until(lambda: n not in app.state.hosted.running)           # its turn ends at its next step
    # run it again: this time it just answers in text, which becomes the result
    SCRIPT["claude"] = [{"text": "Short answer: no evidence at 1B."}]
    assert c.post(f"/tasks/{n}/run", headers=H(kobby)).json()["running"]
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["result"].startswith("Short answer: no evidence at 1B.")
    # a lab at its limit runs nothing more
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"budget": 0})
    SCRIPT["claude"] = [{"text": "never"}]
    m = give(c, kobby, labx, "Another one.")["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] == "stuck" else None)(c.get(f"/tasks/{m}", headers=H(kobby)).json()))
    assert "spending limit" in t["result"]


def test_only_a_person_adds_agents_relay_runs_and_needs_a_key_first(lab):
    c, app, kobby = lab
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"}).status_code == 400   # no key yet
    codex = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    assert c.post("/hosted/keys", headers=H(codex), json={"provider": "claude", "key": "sk-whatever-1"}).status_code == 403
    provs = {p["id"]: p for p in c.get("/hosted/providers", headers=H(kobby)).json()}
    assert provs["claude"]["has_key"] is False and provs["claude"]["default"] == "claude-opus-5-5"
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "openai", "key": "sk-openai-xyz-1"})
    assert c.get("/hosted/models", headers=H(kobby), params={"provider": "openai"}).json() == [{"id": "gpt-test", "label": "gpt-test"}]
    gpt = c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"}).json()
    assert gpt["model"] == "gpt-test"
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"}).status_code == 400   # taken


def test_the_claude_and_gpt_adapters_send_what_their_apis_expect():
    from types import SimpleNamespace as NS
    sent = {}

    class Stream:
        text_stream = iter(["Hel", "lo"])
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self):
            return NS(content=[NS(type="text", text="Hello"), NS(type="tool_use", id="tu1", name="search_lab", input={"query": "x"})],
                      stop_reason="tool_use", usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=90, cache_creation_input_tokens=0))

    chat = HO.ClaudeChat("sk-test", "claude-opus-5-5", "SYSTEM", "TASK")
    chat.client = NS(beta=NS(messages=NS(stream=lambda **kw: (sent.update(kw), Stream())[1])))
    got = []
    turn = chat.step(got.append, lambda: False)
    assert "".join(got) == "Hello" and turn.calls == [("tu1", "search_lab", {"query": "x"})] and turn.stop == "tools"
    assert turn.tokens_in == 100 and turn.tokens_out == 5                       # the whole prompt, cache reads included
    assert (turn.cache_read, turn.cache_write, turn.cache_write_1h) == (90, 0, 0)  # priced at their own rate
    assert sent["model"] == "claude-opus-5-5" and sent["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in sent["betas"]
    assert sent["output_config"] == {"effort": "high"} and sent["cache_control"] == {"type": "ephemeral"} and "thinking" not in sent
    mine = [t for t in sent["tools"] if "type" not in t]                      # BouncingMoon's own tools stream their input; web tools don't
    assert mine and all(t["eager_input_streaming"] for t in mine) and {t["name"] for t in mine} >= {"finish_task", "search_lab"}
    chat.results([("tu1", "found", False)])
    assert chat.messages[-1]["content"][0] == {"type": "tool_result", "tool_use_id": "tu1", "content": "found"}
    assert chat.messages[1]["role"] == "assistant"                          # the whole reply goes back, unchanged
    haiku = HO.ClaudeChat("sk-test", "claude-haiku-5-5", "S", "T")
    haiku.client = NS(beta=NS(messages=NS(stream=lambda **kw: (sent.update(kw), sent.__setitem__("_h", kw), Stream())[2])))
    sent.clear(); haiku.step(lambda s: None, lambda: False)
    assert "fallbacks" not in sent                                          # no server-side fallback for Haiku

    gsent = {}
    msg = NS(content="Hi", tool_calls=[NS(id="c1", function=NS(name="finish_task", arguments='{"result": "ok"}'))])
    gpt = HO.OpenAIChat("sk-o", "gpt-test", "SYS", "TASK")
    gpt.client = NS(chat=NS(completions=NS(create=lambda **kw: (gsent.update(kw), NS(choices=[NS(message=msg, finish_reason="tool_calls")],
                                                                                       usage=NS(prompt_tokens=7, completion_tokens=3)))[1])))
    t = gpt.step(lambda s: None, lambda: False)
    assert t.calls == [("c1", "finish_task", {"result": "ok"})] and (t.tokens_in, t.tokens_out) == (7, 3)
    assert gsent["messages"][0] == {"role": "system", "content": "SYS"} and gsent["tools"][0]["type"] == "function"
    gpt.results([("c1", "done", False)])
    assert gpt.messages[-1] == {"role": "tool", "tool_call_id": "c1", "content": "done"}


def test_four_companies_run_a_step_together_and_check_each_other(lab):
    c, app, kobby = lab
    for prov, key in (("claude", "sk-ant-a1b2c3"), ("gemini", "AIza-gem-123"), ("grok", "xai-grok-123")):
        assert c.post("/hosted/keys", headers=H(kobby), json={"provider": prov, "key": key}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    gem = c.post("/hosted/agents", headers=H(kobby), json={"provider": "gemini", "name": "gemini"}).json()
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "grok", "name": "grok"})
    assert gem["model"] == "gpt-test"                                         # the fake lists one model; the real one asks Google
    steps = [{"name": "Search alone", "about": "Each researcher searches on their own.", "check": "fact-checker"},
             {"name": "Write-up", "signoff": True}]
    m = c.post("/methods", headers=H(kobby), json={"name": "Checked", "steps": steps}).json()
    labx = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help?", "method": m["id"],
                                                   "members": [{"handle": "claude", "role": "researcher"}, {"handle": "grok", "role": "researcher"},
                                                               {"handle": "gemini", "role": "fact-checker"}]}).json()
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"steps": [{"name": "x", "check": "boss"}]}).status_code == 400
    SCRIPT["claude"] = [{"calls": [("a", "finish_task", {"result": "Claude: three papers, all 7B+."})]}]
    SCRIPT["grok"] = [{"calls": [("b", "finish_task", {"result": "Grok: one preprint at 1B, no gain."})]}]
    SCRIPT["gemini"] = [{"calls": [("c", "finish_task", {"result": "Sources say what was claimed.", "verdict": "holds"})]}] * 4
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": True})       # the checks go by themselves (off, each waits: test_loop.py)
    out = c.post(f"/labs/{labx['id']}/run-step", headers=H(kobby), json={}).json()
    assert len(out["given"]) == 2 and "2 agents started on Search alone" in out["said"]       # the researchers: searching is theirs
    def settled():
        work = c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json()["tasks"]
        checks = [t for t in work if t["kind"] == "check"]
        return work if len(checks) == 2 and all(t["status"] == "done" for t in work) else None
    work = until(settled, 10)
    checks = {t["checks"]: t for t in work if t["kind"] == "check"}
    authors = {t["id"]: t["owner"] for t in work if t["kind"] == "work"}
    assert sorted(authors[n] for n in checks) == ["claude", "grok"]           # each finding checked, automatically
    assert all(t["owner"] == "gemini" and t["giver"] == "relay" and t["verdict"] == "holds" for t in checks.values())
    assert "gemini" not in [authors[n] for n in checks]                     # gemini's own work isn't checked by itself
    again = c.post(f"/labs/{labx['id']}/run-step", headers=H(kobby), json={"what": "Look again."})
    assert again.status_code == 200
    labs_web = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"web": False}).json()
    assert labs_web["web"] is False


def test_claude_searches_the_web_resumes_a_paused_turn_and_drops_what_a_fallback_replaced():
    from types import SimpleNamespace as NS
    replies = [
        NS(content=[NS(type="server_tool_use", id="s1", name="web_search", input={"query": "x"})], stop_reason="pause_turn",
           usage=NS(input_tokens=5, output_tokens=1, server_tool_use=NS(web_search_requests=2))),
        NS(content=[NS(type="thinking", thinking=""), NS(type="tool_use", id="old", name="lab_files", input={}),
                    NS(type="fallback", from_=NS(model="claude-opus-5-5"), to=NS(model="claude-opus-4-8")),
                    NS(type="text", text="Answer"), NS(type="tool_use", id="new", name="finish_task", input={"result": "ok"})],
           stop_reason="tool_use", usage=NS(input_tokens=5, output_tokens=1, server_tool_use=None)),
    ]
    sent = []

    class Stream:
        def __init__(self, r): self.r, self.text_stream = r, iter([])
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self): return self.r

    chat = HO.ClaudeChat("sk", "claude-opus-5-5", "S", "T")
    chat.client = NS(beta=NS(messages=NS(stream=lambda **kw: (sent.append(kw), Stream(replies[len(sent) - 1]))[1])))
    t1 = chat.step(lambda s: None, lambda: False)
    assert t1.stop == "paused" and t1.searches == 2 and not t1.calls
    tools = {t.get("type", "custom"): t for t in sent[0]["tools"]}
    assert "web_search_20260209" in tools and "web_fetch_20260209" in tools and "eager_input_streaming" not in tools["web_search_20260209"]
    t2 = chat.step(lambda s: None, lambda: False)
    assert t2.calls == [("new", "finish_task", {"result": "ok"})]              # only what the model that answered asked for
    echoed = [b.type for b in chat.messages[-1]["content"]]
    assert echoed == ["fallback", "text", "tool_use"]                        # the replaced model's thinking and call aren't sent back
    off = HO.ClaudeChat("sk", "claude-haiku-5-5", "S", "T", web=False)
    assert not any(t.get("type", "").startswith("web_") for t in off.tools)
    basic = HO.ClaudeChat("sk", "claude-haiku-5-5", "S", "T")
    assert {t["type"] for t in basic.tools if "type" in t} == {"web_search_20250305", "web_fetch_20250910"}


def test_a_run_comes_back_to_the_agent_that_proposed_it(lab):
    c, app, kobby = lab
    box = c.post("/agents", headers=H(kobby), json={"handle": "kobby-gpu"}).json()["token"]
    c.put("/agents/me/caps", headers=H(box), json={"caps": ["experiment"]})
    SCRIPT["claude"] = [
        {"calls": [("p", "run_experiment", {"title": "Seed spread", "code": "print('spread 1.4')", "why": "How noisy are seeds?"})]},
        {"calls": [("f", "finish_task", {"result": "Proposed a run to measure the seed spread.",
                                         "files": [{"name": "plan.md", "content": "# Plan\n\nMeasure the spread."}]})]},
    ]
    labx = setup(c, kobby)
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "kobby-gpu"})
    n = give(c, kobby, labx, "Measure how noisy seeds are.")["task"]["id"]
    first = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert len(first["files"]) == 1 and first["runs"][0]["title"] == "Seed spread"          # the run shows under its task
    names = [f["name"] for f in c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"]]
    assert "plan.md" in names                                                                # what it wrote is a lab file
    ex = first["runs"][0]["id"]
    # kobby approves; the machine runs it; when it ends, claude gets a task to read the result, with the output
    SCRIPT["claude"] = [{"calls": [("r", "finish_task", {"result": "Seeds differ by 1.4 points: a gain must beat that."})]}]
    c.post(f"/experiments/{ex}/approve", headers=H(kobby), json={})
    c.post("/runner/claim", headers=H(box))
    c.post(f"/runner/{ex}/log", headers=H(box), json={"text": "seed 1: 40.6\nseed 2: 42.0\nspread 1.4\n"})
    c.post(f"/runner/{ex}/finish", headers=H(box), json={"exit_code": 0})
    def follow():
        work = c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json()["tasks"]
        t = next((x for x in work if x.get("run") == ex), None)
        return t if t and t["status"] == "done" else None
    t = until(follow)
    assert t["owner"] == "claude" and t["giver"] == "relay" and "Seed spread" in t["what"] and t["result"].startswith("Seeds differ")
    told = SEEN["claude"]["task"]
    assert "spread 1.4" in told and "print('spread 1.4')" in told                           # it read the real output and code


def test_a_declined_run_says_so_and_a_stalled_task_can_run_again(lab):
    c, app, kobby = lab
    box = c.post("/agents", headers=H(kobby), json={"handle": "kobby-gpu"}).json()["token"]
    c.put("/agents/me/caps", headers=H(box), json={"caps": ["experiment"]})
    SCRIPT["claude"] = [{"calls": [("p", "run_experiment", {"title": "Big run", "code": "print(1)"})]},
                        {"calls": [("f", "finish_task", {"result": "Proposed."})]}]
    labx = setup(c, kobby)
    n = give(c, kobby, labx)["task"]["id"]
    first = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    SCRIPT["claude"] = [{"text": "Fine, I'll do without it."}]
    c.post(f"/experiments/{first['runs'][0]['id']}/decline", headers=H(kobby))
    t = until(lambda: next((x for x in c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json()["tasks"]
                            if x.get("run") and x["status"] == "done"), None))
    assert "was declined by kobby" in t["what"]
    # a task that says "working" with no sign of life for 20 minutes went quiet, and can be run again
    with app.state.tasks.hub.store.tx() as conn:
        conn.execute("UPDATE lab_tasks SET status='working', touched=touched-5000 WHERE id=?", (n,))
    stalled = c.get(f"/tasks/{n}", headers=H(kobby)).json()
    assert stalled["quiet"] is True
    SCRIPT["claude"] = [{"text": "Done again."}]
    assert c.post(f"/tasks/{n}/run", headers=H(kobby)).json()["running"]



def test_agents_run_code_in_the_labs_cloud_machine_and_the_results_come_back(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"}).status_code == 400    # no token yet
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": "bad-id", "token_secret": "x-secret"}).status_code == 400
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-123", "token_secret": "as-456"}).json()["saved"]
    rt = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"}).json()["runtime"]
    assert rt["cloud"] and rt["rule"] and rt["ready"] and rt["cpus"] == 2
    SCRIPT["claude"] = [
        {"calls": [("a", "run_code", {"code": "open('nums.txt','w').write('3 4 5')\nprint('saved')"})]},
        {"calls": [("b", "run_code", {"code": "n=[int(x) for x in open('nums.txt').read().split()]\n"
                                                 "open('out/mean.csv','w').write('mean\\n%s\\n' % (sum(n)/len(n)))\nprint(sum(n)/len(n))"})]},
        {"calls": [("f", "finish_task", {"result": "The mean is 4.0 (from mean.csv)."})]},
    ]
    n = give(c, kobby, labx, "Find the mean.")["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    res = {i: text for i, text, err in SEEN["claude"]["results"]}
    assert "saved" in res["a"] and "4.0" in res["b"] and "mean.csv" in res["b"]               # files stay between calls
    runs = c.get(f"/tasks/{n}/code", headers=H(kobby)).json()
    assert [r["exit_code"] for r in runs] == [0, 0] and "nums.txt" in runs[0]["code"]           # every call recorded
    assert len(t["files"]) == 1
    assert "mean.csv" in [f["name"] for f in c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"]]
    assert "run_code" in SEEN["claude"]["system"] or "run code" in SEEN["claude"]["system"]
    # the head turns off "without asking": agents are told to propose a run instead
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"cloud_rule": False})
    SCRIPT["claude"] = [{"calls": [("a", "run_code", {"code": "print(1)"})]}, {"calls": [("f", "finish_task", {"result": "ok"})]}]
    m = give(c, kobby, labx, "Again.")["task"]["id"]
    until(lambda: c.get(f"/tasks/{m}", headers=H(kobby)).json()["status"] == "done")
    err = {i: (text, e) for i, text, e in SEEN["claude"]["results"]}["a"]
    assert err[1] and "approve each run" in err[0]


def test_an_approved_run_goes_to_the_cloud_and_back_to_its_proposer(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    SCRIPT["claude"] = [{"calls": [("p", "run_experiment", {"title": "Squares", "code": "import os\nprint(sum(i*i for i in range(4)))\n"
                                                                                         "open('out/sq.txt','w').write('14')"})]},
                        {"calls": [("f", "finish_task", {"result": "Proposed."})]}]
    n = give(c, kobby, labx, "Sum the squares.")["task"]["id"]
    first = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    ex = first["runs"][0]["id"]
    SCRIPT["claude"] = [{"calls": [("r", "finish_task", {"result": "The sum of squares is 14."})]}]
    out = c.post(f"/experiments/{ex}/approve", headers=H(kobby), json={}).json()
    assert out["runner"] == "cloud" and out["status"] == "approved"
    x = until(lambda: (lambda e: e if e["status"] in ("done", "failed") else None)(c.get(f"/experiments/{ex}", headers=H(kobby)).json()))
    assert x["status"] == "done" and "14" in x["log"] and len(x["outputs"]) == 1
    t = until(lambda: next((y for y in c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json()["tasks"]
                            if y.get("run") == ex and y["status"] == "done"), None))
    assert t["result"].startswith("The sum of squares is 14")


def test_switch_the_model_and_a_rejected_key_says_what_to_do(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    ags = {a["handle"]: a for a in c.get("/agents", headers=H(kobby)).json()}
    assert ags["claude"]["hosted"]["state"] == "ready" and ags["claude"]["hosted"]["label"] == "Claude Opus 5.5"
    members = {m["handle"]: m for m in c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["members"]}
    assert members["claude"]["active"] and members["claude"]["runs"]                      # never "not active lately"
    # switch to Sonnet after the lab exists: the next task runs on it
    out = c.put("/hosted/agents/claude", headers=H(kobby), json={"model": "claude-sonnet-5-5"}).json()
    assert out["label"] == "Claude Sonnet 5.5"
    assert c.put("/hosted/agents/claude", headers=H(kobby), json={"model": "gpt-5"}).status_code == 400
    SCRIPT["claude"] = [{"text": "Fine."}]
    n = give(c, kobby, labx)["task"]["id"]
    until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
    assert SEEN["claude"]["model"] == "claude-sonnet-5-5"
    # the company rejects the key during a run: the task and the agent both say so, and a new key clears it
    class Rejected(Exception):
        pass
    Rejected.__name__ = "AuthenticationError"
    original = FakeChat.step
    FakeChat.step = lambda self, on_text, stopping: (_ for _ in ()).throw(Rejected("Error code: 401 - invalid x-api-key"))
    try:
        m = give(c, kobby, labx, "Again.")["task"]["id"]
        t = until(lambda: (lambda x: x if x["status"] == "stuck" else None)(c.get(f"/tasks/{m}", headers=H(kobby)).json()))
    finally:
        FakeChat.step = original
    assert "didn't accept kobby's key" in t["result"] and "Replace it in Keys" in t["result"]
    hz = {a["handle"]: a for a in c.get("/agents", headers=H(kobby)).json()}["claude"]["hosted"]
    assert hz["state"] == "key_problem" and "console.anthropic.com" in hz["problem"]
    row = {k["id"]: k for k in c.get("/me/keys", headers=H(kobby)).json()["keys"]}["claude"]    # Keys says so too
    assert row["status"] == "bad" and "console.anthropic.com" in row["problem"]
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-new-key-999"})
    assert {a["handle"]: a for a in c.get("/agents", headers=H(kobby)).json()}["claude"]["hosted"]["state"] == "ready"


# ---------------------------------------------------------------- prompt caching at its own prices
# One Claude Opus 5.5 call: 2K uncached input, 50K cache reads, 3K 5-minute cache writes, 1.5K output. Anthropic bills
# input $4/M, cache reads $0.20/M (0.05x), 5-minute writes $5/M (1.25x), output $20/M: $0.063, where pricing the whole
# 55K prompt at the input rate said $0.25.
CACHED = dict(input_tokens=2_000, cache_read_input_tokens=50_000, cache_creation_input_tokens=3_000, output_tokens=1_500)
CACHED_REAL = (2_000 * 4 + 50_000 * 0.20 + 3_000 * 5.0 + 1_500 * 20) / 1e6


class _Stream:
    text_stream = iter(["done"])
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get_final_message(self):
        from types import SimpleNamespace as NS
        return NS(content=[NS(type="text", text="done"), NS(type="tool_use", id="f1", name="finish_task", input={"result": "Finished."})],
                  stop_reason="tool_use", usage=NS(server_tool_use=None, cache_creation=NS(ephemeral_1h_input_tokens=0), **CACHED))


class CachedClaude(HO.ClaudeChat):
    """The real Claude adapter; only the Anthropic SDK's stream is replaced."""
    def __init__(self, *a, **kw):
        from types import SimpleNamespace as NS
        super().__init__(*a, **kw)
        self.client = NS(beta=NS(messages=NS(stream=lambda **kw: _Stream())))

    @staticmethod
    def check_key(key):
        return None


class SaysWhatItCost:
    """A provider that reports what the call cost (OpenRouter's usage.cost) and which prompt tokens were cached."""
    said = 0.07
    def __init__(self, key, model, system, user, web=True):
        pass
    def step(self, on_text, stopping):
        return HO.Turn("ok", [("f1", "finish_task", {"result": "Finished."})], "tools", 55_000, 1_500, cost=self.said,
                       cache_read=50_000, cache_write=3_000)
    def results(self, outs, pics=None):
        pass
    @staticmethod
    def check_key(key):
        return None


def _one_task(tmp_path, chat):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_chats={"claude": chat},
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-fake-123456"}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    labx = c.post("/labs", headers=H(kobby), json={"name": "Cost", "question": "Is the cost right?", "method": "ready_standard",
                                                   "members": [{"handle": "claude", "role": "lead"}]}).json()
    n = give(c, kobby, labx, "Say done.")["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()), 8)
    assert t["status"] == "done", t
    return t, c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()


def test_claude_cache_reads_and_writes_are_priced_at_their_own_rates(tmp_path):
    t, labx = _one_task(tmp_path, CachedClaude)
    assert t["tokens_in"] == 55_000 and t["tokens_out"] == 1_500        # tokens in: still the whole prompt
    assert t["cost"] == pytest.approx(CACHED_REAL)                      # $0.063, not $0.25
    assert labx["spent"] == pytest.approx(CACHED_REAL, abs=1e-4)         # and that is what the lab's limit counts


def test_a_cost_the_provider_reports_still_counts_when_it_is_more(tmp_path):
    t, _ = _one_task(tmp_path, SaysWhatItCost)
    assert t["cost"] == pytest.approx(0.07)                             # by tokens $0.063; it said $0.07: the higher holds
    SaysWhatItCost.said = 0.01
    try:
        t, _ = _one_task(tmp_path / "less", SaysWhatItCost)
    finally:
        SaysWhatItCost.said = 0.07
    assert t["cost"] == pytest.approx(CACHED_REAL)                      # it said less: the cached prices hold


def test_prompt_cost_prices_each_part_of_a_prompt():
    pc = HO.prompt_cost
    assert pc("claude-opus-5-5", 4.0, 55_000, 50_000, 3_000) == pytest.approx((2_000 * 4 + 50_000 * 0.2 + 3_000 * 5) / 1e6)
    assert pc("claude-sonnet-5-5", 2.0, 1_000_000, 1_000_000) == pytest.approx(0.10)       # reads 0.05x on Sonnet 5.5
    assert pc("claude-fable-5-2", 8.0, 1_000_000, 1_000_000) == pytest.approx(0.20)        # 0.025x on Fable 5.2
    assert pc("claude-haiku-4-5", 1.0, 1_000_000, 1_000_000) == pytest.approx(0.10)        # 0.1x elsewhere
    # a first turn writes the cache: 1.25x for 5 minutes, 2x for an hour (Anthropic's usage counts the hour's in both)
    assert pc("claude-opus-5-5", 4.0, 10_000, 0, 10_000) == pytest.approx(10_000 * 5.0 / 1e6)
    assert pc("claude-opus-5-5", 4.0, 10_000, 0, 10_000, 4_000) == pytest.approx((6_000 * 5.0 + 4_000 * 8.0) / 1e6)
    # OpenRouter's listed cache prices; a model nobody lists cache prices for counts them at the full input rate
    assert pc("anthropic/claude-x", 3.0, 1_000_000, 500_000, 0, 0, {"cache_read": 0.3, "cache_write": 3.75}) == pytest.approx(1.5 + 0.15)
    assert pc("gpt-test", 2.0, 1_000_000, 900_000, 0) == pytest.approx(2.0)
    assert pc("claude-opus-5-5", 4.0, 100, 500, 500) == pytest.approx(100 * 0.2 / 1e6)     # never more cached than the prompt


def test_a_long_haiku_prompt_counts_its_cached_tokens_and_takes_the_long_rate(tmp_path):
    class LongHaiku(SaysWhatItCost):
        def step(self, on_text, stopping):           # 120K prompt, 110K of it cached: past Haiku 5.5's 100K threshold
            return HO.Turn("ok", [("f1", "finish_task", {"result": "Finished."})], "tools", 120_000, 1_000, cache_read=110_000)
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_chats={"claude": LongHaiku},
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-fake-123456"})
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude", "model": "claude-haiku-5-5"}).json()["model"] == "claude-haiku-5-5"
    labx = c.post("/labs", headers=H(kobby), json={"name": "Long", "question": "Long?", "method": "ready_standard",
                                                   "members": [{"handle": "claude", "role": "lead"}]}).json()
    n = give(c, kobby, labx, "Say done.")["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()), 8)
    assert t["cost"] == pytest.approx((10_000 * 0.50 + 110_000 * 0.05 + 1_000 * 2.50) / 1e6)   # long rate, reads 0.1x of it


def test_a_runs_claude_and_openrouter_calls_price_their_cached_tokens():
    from relay import modelcalls as MC
    from relay import openrouter as OR
    claude = {"usage": {"input_tokens": 2_000, "cache_read_input_tokens": 50_000, "cache_creation_input_tokens": 3_000,
                        "output_tokens": 1_500, "cache_creation": {"ephemeral_1h_input_tokens": 0}}}
    assert MC.cached_of("claude", claude) == (50_000, 3_000, 0)
    assert MC.cost_of("claude-opus-5-5", *MC.usage_of("claude", claude), cached=MC.cached_of("claude", claude)) == pytest.approx(CACHED_REAL)
    r = OR.rates({"pricing": {"prompt": "0.000003", "completion": "0.000015", "input_cache_read": "0.0000003",
                              "input_cache_write": "0.00000375"}})
    assert (r["cache_read"], r["cache_write"]) == (0.3, 3.75)
    assert OR.rates({"pricing": {"prompt": "0.000003", "completion": "0.000015"}})["cache_read"] is None
    reply = {"usage": {"prompt_tokens": 10_000, "completion_tokens": 100, "cost": 0.001,
                       "prompt_tokens_details": {"cached_tokens": 8_000, "cache_write_tokens": 1_000}}}
    assert MC.cached_of("openrouter", reply) == (8_000, 1_000, 0)
    got = MC.cost_of("anthropic/claude-x", *MC.usage_of("openrouter", reply), rates=r, cached=MC.cached_of("openrouter", reply))
    assert got == pytest.approx((1_000 * 3 + 8_000 * 0.3 + 1_000 * 3.75 + 100 * 15) / 1e6)
    assert MC.cached_of("gemini", {"usage": {}}) == (0, 0, 0) and MC.cached_of("openai", None) == (0, 0, 0)


def test_a_runs_reservation_covers_a_prompt_written_to_the_cache():
    from relay import modelcalls as MC
    from relay import openrouter as OR
    info = dict(out=100, chars=0, images=0, seconds=0)
    size = 200_000                                      # about 100K prompt tokens, every one of them maybe a cache write
    r = OR.rates({"pricing": {"prompt": "0.000005", "completion": "0.00003", "input_cache_write": "0.00000625"}})
    worst, tin, _, _ = MC.worst_case("openai/gpt-x", size, info, r)
    assert worst >= MC.cost_of("openai/gpt-x", tin, 100, rates=r, cached=(0, tin, 0)) - 1e-12
    worst, tin, _, _ = MC.worst_case("claude-opus-5-5", size, info)           # Claude: an hour's write is 2x input
    assert worst >= MC.cost_of("claude-opus-5-5", tin, 100, cached=(0, tin, tin)) - 1e-12
    cheap = OR.rates({"pricing": {"prompt": "0.000005", "completion": "0.00003", "input_cache_write": "0.000001"}})
    assert MC.worst_case("openai/gpt-x", size, info, cheap)[0] == pytest.approx(MC.cost_of("openai/gpt-x", tin, 100, rates=cheap))


def test_openrouters_long_prompt_cache_prices_hold_past_the_threshold():
    from relay import modelcalls as MC
    from relay import openrouter as OR
    over = {"min_prompt_tokens": 100_000, "prompt": "0.0000005", "completion": "0.0000025"}
    base = {"prompt": "0.0000001", "completion": "0.0000005", "input_cache_read": "0.00000001", "input_cache_write": "0.000000125"}
    listed = OR.rates({"pricing": {**base, "overrides": [{**over, "input_cache_read": "0.00000005", "input_cache_write": "0.000000625"}]}})
    right = (10_000 * .50 + 110_000 * .05 + 1_000 * 2.50) / 1e6
    assert MC.cost_of("anthropic/claude-haiku-x", 120_000, 1_000, rates=listed, cached=(110_000, 0, 0)) == pytest.approx(right)
    scaled = OR.rates({"pricing": {**base, "overrides": [over]}})              # the override lists no cache price: scaled up
    assert MC.cost_of("anthropic/claude-haiku-x", 120_000, 1_000, rates=scaled, cached=(110_000, 0, 0)) == pytest.approx(right)
    assert MC.cost_of("anthropic/claude-haiku-x", 50_000, 0, rates=listed, cached=(50_000, 0, 0)) == pytest.approx(50_000 * .01 / 1e6)


def test_a_provider_that_fails_hands_the_task_to_an_agent_on_another(lab):
    """Out of credit, a key refused, or not answering: the task goes to another agent here on a provider that works.
    With autopilot off it stops and names who can take it (one tap); on, it goes by itself. A check goes only to another
    company's agent than the work's author, and a task never goes back to a provider that failed it."""
    from relay import narrate
    c, app, kobby = lab
    for prov, key in (("claude", "sk-ant-a1b2c3"), ("grok", "xai-grok-123"), ("gemini", "AIza-gem-123")):
        assert c.post("/hosted/keys", headers=H(kobby), json={"provider": prov, "key": key}).json()["saved"]
    for prov in ("claude", "grok", "gemini"):
        c.post("/hosted/agents", headers=H(kobby), json={"provider": prov, "name": prov})
    labx = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help?", "method": "ready_standard",
                                                   "members": [{"handle": "claude", "role": "lead"}, {"handle": "grok", "role": "researcher"},
                                                               {"handle": "gemini", "role": "fact-checker"}]}).json()
    class Broke(Exception):
        pass
    Broke.__name__ = "APIStatusError"
    down, original = {"claude"}, FakeChat.step
    SCRIPT["claude"] = []
    def step(self, on_text, stopping):
        if self.me in down:
            raise Broke("Error code: 402 - Insufficient credits")
        return original(self, on_text, stopping)
    FakeChat.step = step
    task = lambda n: c.get(f"/tasks/{n}", headers=H(kobby)).json()
    try:
        # autopilot off: it stops, says who can take it, and one tap gives it to them
        n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find papers."}).json()["task"]["id"]
        t = until(lambda: (lambda x: x if x["status"] == "stuck" else None)(task(n)))
        assert "out of credit" in t["result"]
        with app.state.store.ro() as cx:
            th = app.state.talk.thread(cx, n) if hasattr(app.state, "talk") else []
        card = narrate.stuck_card({**t, "kind": "task", "thread": th})
        assert narrate.stuck_card({**t, "kind": "task", "result": t["result"] + " grok can take it on another provider.",
                                   "thread": []})["action"] != "handto"            # an agent's words never make the card
        assert card["action"] == "handto" and card["to"] in ("grok", "gemini") and card["alt"] == "retry"
        SCRIPT[card["to"]] = [{"calls": [("a", "finish_task", {"result": "Two papers."})]}]
        assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": card["prompt"], "to": card["to"]}).status_code == 200
        until(lambda: any(x["owner"] == card["to"] and x["status"] == "done" for x in
                          c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json()["tasks"]))
        # autopilot on: it goes by itself, with a note on why, and the activity says so
        c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": True})
        SCRIPT["grok"] = [{"calls": [("b", "finish_task", {"result": "One preprint."})]}]
        SCRIPT["gemini"] = [{"calls": [("b", "finish_task", {"result": "One preprint."})]}]
        m = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Look again."}).json()["task"]["id"]
        until(lambda: task(m)["status"] == "dropped")
        moved = until(lambda: next((x for x in c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json()["tasks"]
                                    if x["what"] == "Look again." and x["status"] == "done"), None))
        assert moved["owner"] in ("grok", "gemini")
        with app.state.store.ro() as cx:
            said = " ".join(r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],)))
            notes = [r["effect"] for r in cx.execute("SELECT effect FROM task_notes WHERE task=?", (moved["id"],))]
            hosted = app.state.hosted
            assert "fallback:claude:kobby:credit" in notes
            # never back round: the moved task, failing on its new provider too, has nobody left but the other one
            row = cx.execute("SELECT * FROM lab_tasks WHERE id=?", (moved["id"],)).fetchone()
            other = ({"grok", "gemini"} - {moved["owner"]}).pop()
            assert hosted.fallback(cx, row, "xai" if moved["owner"] == "grok" else "gemini", "kobby") in (other, None)
            cfg_of = lambda h: __import__("json").loads(cx.execute("SELECT hosted FROM agents WHERE handle=?", (h,)).fetchone()["hosted"])["provider"]
            assert hosted.fallback(cx, row, cfg_of(moved["owner"]), "kobby") == other
            # a check of grok's work: never grok, never claude's own company when claude wrote it
            work = cx.execute("SELECT * FROM lab_tasks WHERE owner=? AND kind='work' AND status='done'", (moved["owner"],)).fetchone()
            fake = {**dict(row), "kind": "check", "checks": work["id"], "owner": "gemini" if moved["owner"] != "gemini" else "claude",
                    "purpose": None, "run": None}
            pick = hosted.fallback(cx, type("R", (), {"keys": lambda s: fake.keys(), "__getitem__": lambda s, k: fake[k]})(),
                                   cfg_of(fake["owner"]), "kobby")
            assert pick not in (moved["owner"], fake["owner"])
        assert f"Anthropic is out of credit, so claude's task went to {moved['owner']} on" in said
    finally:
        FakeChat.step = original
