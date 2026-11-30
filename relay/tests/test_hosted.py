"""Agents Relay runs itself: a task given to one starts at once, uses the lab's tools, shows its progress and cost,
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
    def __init__(self, key, model, system, user):
        self.me = next(n for n in SCRIPT if f"You are {n}," in system)
        self.key, self.turns = key, list(SCRIPT[self.me])
        SEEN[self.me] = {"system": system, "task": user, "results": [], "model": model}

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

    def results(self, outs):
        SEEN[self.me]["results"].extend(outs)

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
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, caption_threads=False, media_threads=False,
                     hosted_chats={"claude": FakeChat, "openai": FakeChat})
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
                                                  "members": [{"handle": "claude", "role": "lead"}], **lab_kw}).json()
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
    assert "Relay runs claude: it starts now." in given["said"]
    n = given["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["result"].startswith("Two papers") and t["tokens_in"] == 3000 and t["tokens_out"] == 1500
    assert t["cost"] == pytest.approx((3000 * 4 + 1500 * 20) / 1e6)                     # Claude Opus 5.5 prices
    assert "Found it." in (t["progress"] or "")
    seen = SEEN["claude"]
    assert "Your role: lead" in seen["system"] and "Does short-first help?" in seen["system"] and "finish_task" in seen["system"]
    assert "Find papers on order effects." in seen["task"]
    res = {i: (text, err) for i, text, err in seen["results"]}
    assert "already knows about \"order effects\"" in res["t1"][0] and res["t2"][0] == "The lab has no files yet."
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
    listed = c.post("/mcp", headers=H(codex), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                    "params": {"name": "saved_keys", "arguments": {}}}).json()["result"]
    assert "ai-claude" not in listed["content"][0]["text"]                            # no agent can use it via call_api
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
    t = until(lambda: (lambda x: x if x["status"] == "stuck" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert "Stopped" in t["result"]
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
    assert turn.tokens_in == 100 and turn.tokens_out == 5
    assert sent["model"] == "claude-opus-5-5" and sent["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in sent["betas"]
    assert sent["output_config"] == {"effort": "high"} and sent["cache_control"] == {"type": "ephemeral"} and "thinking" not in sent
    assert all(t["eager_input_streaming"] for t in sent["tools"]) and {t["name"] for t in sent["tools"]} >= {"finish_task", "search_lab"}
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
