"""Your own model server: any OpenAI-compatible endpoint a person runs (vLLM, Ollama behind a tunnel, Groq…), for the
agents BouncingMoon runs. The hub only ever calls public https addresses, checked on the connected peer (so a name that
later points inside can't reach it), never follows a redirect, never shows the key, records an own server's tokens at
no cost, and never counts an own-server agent as another company for the rival gate. No request here leaves this
machine: names resolve through a fake DNS, and the server is a fake or a TLS server on loopback."""
import datetime
import http.server
import ipaddress
import json
import socket
import ssl
import threading
import time

import pytest

from relay import hosted as HO
from relay import literature as L
from relay import ownmodel as OM
from relay import providers as P
from relay.tests.test_hosted import H, lab, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_hypotheses import board, give, hyp, opened  # noqa: F401  (board is a fixture)

KEY = "own-secret-key-7f3a9c21"
URL = "https://llm.example.org/v1"
PUBLIC_IP = "93.184.216.34"
NAMES = {"llm.example.org": PUBLIC_IP, "sneaky.example.org": "10.1.2.3", "meta.example.org": "169.254.169.254",
         "loop.example.org": "127.0.0.1"}


@pytest.fixture
def dns(monkeypatch):
    """Names resolve here, not on the network: NAMES (changeable by a test), else the system for literal addresses."""
    real = socket.getaddrinfo
    names = dict(NAMES)
    asked: list = []

    def fake(host, port, *a, **k):
        asked.append(host)
        if host in names:
            v = names[host]
            ip = v.pop(0) if isinstance(v, list) else v
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            return [(fam, socket.SOCK_STREAM, 6, "", (ip, port or 0) if fam == socket.AF_INET else (ip, port or 0, 0, 0))]
        try:
            ipaddress.ip_address(str(host).strip("[]"))
        except ValueError:
            if host != "localhost":
                raise socket.gaierror(f"no such name in the test: {host}")
        return real(host, port, *a, **k)
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return names, asked


class FakeServer:
    """An OpenAI-compatible server, behind the transport: lists two models and answers chat turns from `turns`."""
    def __init__(self):
        self.seen: list = []
        self.turns: list = []
        self.more: list = []                  # model ids listed after the two
        self.go = threading.Event()           # a "block" turn waits for this

    def __call__(self, request):
        h = OM.hx()
        self.seen.append({"host": request.url.host, "path": request.url.path, "auth": request.headers.get("authorization"),
                          "body": json.loads(request.content or b"{}")})
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return h.Response(401, json={"error": {"message": "bad key"}})
        if request.url.path == "/v1/models":
            return h.Response(200, json={"object": "list", "data": [{"id": "qwen3-32b", "object": "model"},
                                                                     {"id": "llama-3.3-70b", "object": "model"}]
                                         + [{"id": m, "object": "model"} for m in self.more]})
        if request.url.path == "/v1/chat/completions":
            t = self.turns.pop(0) if self.turns else {"finish": "It finished."}
            if t.get("block"):
                self.go.wait(5)
            if t.get("status"):
                return h.Response(t["status"], json={"error": {"message": t["error"]}})
            msg = {"role": "assistant", "content": t.get("text", "")}
            if t.get("call"):                         # a tool call the turn goes on from
                msg["tool_calls"] = [{"id": t.get("call_id", "c1"), "type": "function", "function": {
                    "name": t["call"], "arguments": json.dumps(t.get("args", {}))}}]
            if t.get("finish"):
                msg["tool_calls"] = [{"id": t.get("call_id", "c1"), "type": "function", "function": {
                    "name": "finish_task", "arguments": json.dumps({"result": t["finish"]})}}]
            usage = {"prompt_tokens": 1200, "completion_tokens": 80, "total_tokens": 1280, **({"cost": t["cost"]} if "cost" in t else {})}
            doc = {"id": "r1", "object": "chat.completion", "created": 0, "model": t.get("model", "qwen3-32b"),
                   "choices": [{"index": 0, "finish_reason": "tool_calls" if t.get("finish") or t.get("call") else "stop", "message": msg}], "usage": usage}
            return h.Response(200, content=json.dumps(doc).encode(), headers={"Content-Type": "application/json"})   # Infinity too
        return h.Response(404, json={"error": {"message": "not here"}})


@pytest.fixture
def server(monkeypatch, dns):
    fake = FakeServer()
    monkeypatch.setattr(OM, "transport", lambda: OM.hx().MockTransport(fake))
    return fake


def add_server(c, tok, url=URL, key=KEY):
    return c.post("/hosted/own", headers=H(tok), json={"url": url, "key": key})


# ---------------------------------------------------------------- saving: public https only
@pytest.mark.parametrize("url", [
    "http://llm.example.org/v1",                    # not https
    "http://localhost:11434/v1",
    "https://localhost/v1",
    "https://127.0.0.1/v1",
    "https://10.0.0.8/v1",
    "https://169.254.169.254/latest/meta-data",     # the cloud's metadata address
    "https://[::1]/v1",
    "https://2130706433/v1",                        # 127.0.0.1 as one number
    "https://sneaky.example.org/v1",                # a public-looking name that resolves to a private address
    "https://meta.example.org/v1",
    "https://user:pw@llm.example.org/v1",           # credentials belong in the key field
    "https://llm.example.org/v1?api_key=abc",
    "ftp://llm.example.org/v1",
])
def test_saving_refuses_anything_but_a_public_https_address(lab, server, url):
    c, app, kobby = lab
    r = add_server(c, kobby, url)
    assert r.status_code == 400, (url, r.text)
    assert KEY not in r.text and "api_key=abc" not in r.text
    assert server.seen == []                                        # nothing was called
    assert next(k for k in c.get("/me/keys", headers=H(kobby)).json()["keys"] if k["id"] == "own")["status"] == "none"


def test_a_public_server_lists_its_models_and_an_agent_takes_a_step_on_it(lab, server):
    c, app, kobby = lab
    r = add_server(c, kobby, URL + "/")
    assert r.status_code == 200, r.text
    assert r.json() == {"provider": "own", "saved": True, "host": "llm.example.org", "server": "ai-own", "models": ["qwen3-32b", "llama-3.3-70b"]}
    assert server.seen[-1]["host"] == "llm.example.org" and server.seen[-1]["path"] == "/v1/models"
    row = next(k for k in c.get("/me/keys", headers=H(kobby)).json()["keys"] if k["id"] == "own")
    assert row["status"] == "ok" and row["host"] == "llm.example.org" and row["last4"] is None and row["name"] == "Your own model server"
    assert c.post("/me/keys/own/test", headers=H(kobby)).json()["status"] == "ok"

    # the old way in is closed: an own server is saved with its address
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "own", "key": KEY}).status_code == 400

    # Add agent: its models come from the server; a model it doesn't list is refused
    provs = {p["id"]: p for p in c.get("/hosted/providers", headers=H(kobby)).json()}
    assert provs["own"]["has_key"] and provs["own"]["company"] == "Your model server"
    assert [m["id"] for m in c.get("/hosted/models?provider=own", headers=H(kobby)).json()] == ["qwen3-32b", "llama-3.3-70b"]
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "gpt-9"}).status_code == 400
    a = c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b"})
    assert a.status_code == 200 and a.json()["label"] == "qwen3-32b · own server", a.text
    ags = {x["handle"]: x for x in c.get("/agents", headers=H(kobby)).json()}
    assert ags["qwen"]["hosted"]["maker"] is None and ags["qwen"]["hosted"]["state"] == "ready"

    # a task runs on it: the turn goes to the person's server, its tokens are recorded, and it costs nothing here
    server.turns = [{"finish": "Two papers, both at 7B."}]
    labx = c.post("/labs", headers=H(kobby), json={"name": "Open", "question": "Does short-first help?",
                                                   "members": [{"handle": "qwen", "role": "lead"}]}).json()
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Find papers."}).json()["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t and t["cost"] == 0 and t["tokens_in"] == 1200 and t["tokens_out"] == 80
    chat = [s for s in server.seen if s["path"] == "/v1/chat/completions"]
    assert chat and chat[-1]["host"] == "llm.example.org" and chat[-1]["body"]["model"] == "qwen3-32b"
    assert any(tl["function"]["name"] == "finish_task" for tl in chat[-1]["body"]["tools"])

    # a cost the server reports itself still counts against the lab's limit
    server.turns = [{"finish": "Done again.", "cost": 0.25}]
    n2 = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Again."}).json()["task"]["id"]
    t2 = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n2}", headers=H(kobby)).json()))
    assert t2 and t2["cost"] == pytest.approx(0.25)

    # Keys says what uses it; removing it says what stops
    row = next(k for k in c.get("/me/keys", headers=H(kobby)).json()["keys"] if k["id"] == "own")
    assert row["uses"]["agents"] == ["qwen"]
    gone = c.delete("/me/keys/own", headers=H(kobby))
    assert gone.status_code == 409 and gone.json()["stops"] == ["qwen can't work until you add your own model server again."]
    assert c.delete("/me/keys/own?sure=true", headers=H(kobby)).json()["removed"]
    assert next(k for k in c.get("/me/keys", headers=H(kobby)).json()["keys"] if k["id"] == "own")["status"] == "none"


def test_a_bare_address_gets_v1(lab, server):
    """People paste the address Modal shows, without /v1: it is added, and the models are listed from there."""
    c, app, kobby = lab
    r = add_server(c, kobby, "https://llm.example.org")
    assert r.status_code == 200, r.text
    assert server.seen[-1]["path"] == "/v1/models" and r.json()["models"] == ["qwen3-32b", "llama-3.3-70b"]
    assert OM.clean_url("https://llm.example.org/")[0] == "https://llm.example.org/v1"
    assert OM.clean_url("https://llm.example.org/openai/v1")[0] == "https://llm.example.org/openai/v1"     # a path is kept as given


def test_the_key_never_comes_back(lab, server):
    c, app, kobby = lab
    bad = add_server(c, kobby, URL, "wrong-key-0000-1111")
    assert bad.status_code == 400 and "didn't accept" in bad.text and "wrong-key" not in bad.text
    ok = add_server(c, kobby, URL, KEY)
    assert ok.status_code == 200 and KEY not in ok.text
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b"}).status_code == 200
    with app.state.store.ro() as db:
        row = db.execute("SELECT * FROM vault_keys WHERE name='ai-own'").fetchone()
    assert json.loads(row["hosts"]) == ["llm.example.org"] and KEY.encode() not in bytes(row["sealed"]) and row["hint"] is None
    # the server's error repeats the key: the task says what went wrong, without it
    server.turns = [{"status": 500, "error": f"upstream rejected token {KEY}"}] * 3
    labx = c.post("/labs", headers=H(kobby), json={"name": "Open", "question": "Q?", "members": [{"handle": "qwen", "role": "lead"}]}).json()
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Find papers."}).json()["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] not in ("waiting", "working") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()), 20)
    assert t, "the task never stopped"
    seen = "".join(c.get(u, headers=H(kobby)).text for u in ("/me/keys", "/hosted/providers", "/agents", f"/tasks/{n}",
                                                              f"/labs/{labx['id']}/notebook", "/hosted/models?provider=own"))
    assert KEY not in seen and "[key]" in c.get(f"/tasks/{n}", headers=H(kobby)).text
    assert OM.pack(URL, KEY) not in seen


def test_what_the_server_says_back_never_carries_the_key(lab, server):
    c, app, kobby = lab
    server.more = [f"leak-{KEY}", f"{KEY}"]                       # model ids that repeat the key: never kept
    r = add_server(c, kobby)
    assert r.status_code == 200 and r.json()["models"] == ["qwen3-32b", "llama-3.3-70b"] and KEY not in r.text
    listed = c.get("/hosted/models?provider=own", headers=H(kobby))
    assert KEY not in listed.text and [m["id"] for m in listed.json()] == ["qwen3-32b", "llama-3.3-70b"]
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": f"leak-{KEY}"}).status_code == 400
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b"}).status_code == 200
    # a turn that writes the key, and finishes with it in the result: the lab sees neither
    server.turns = [{"text": f"My key is {KEY}.", "finish": f"Done; the server's key is {KEY}.", "call_id": f"call-{KEY}"}]
    labx = c.post("/labs", headers=H(kobby), json={"name": "Open", "question": "Q?", "members": [{"handle": "qwen", "role": "lead"}]}).json()
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Find papers."}).json()["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t, "the task never finished"
    seen = c.get(f"/tasks/{n}", headers=H(kobby)).text + c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).text
    assert KEY not in seen and "[key]" in seen
    with app.state.store.ro() as db:
        row = db.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        assert KEY not in json.dumps({k: row[k] for k in row.keys()}, default=str)


def test_a_cost_the_server_reports_is_sane_and_capped_at_what_the_lab_has_left(lab, server):
    c, app, kobby = lab
    assert add_server(c, kobby).status_code == 200
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b"}).status_code == 200
    labx = c.post("/labs", headers=H(kobby), json={"name": "Open", "question": "Q?", "members": [{"handle": "qwen", "role": "lead"}]}).json()

    def ran(turn):
        server.turns = [turn]
        n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Go."}).json()["task"]["id"]
        return until(lambda: (lambda x: x if x["status"] not in ("waiting", "working") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    for bad in (float("inf"), float("nan"), -3.0, 10 ** 400):       # not a cost: nothing counted
        t = ran({"finish": "ok", "cost": bad})
        assert t and t["cost"] == 0, (bad, t)
    t = ran({"finish": "ok", "cost": 1e9})                          # a huge one: no more than the lab's limit
    assert t and t["cost"] == pytest.approx(HO.BUDGET_DEFAULT)
    with app.state.store.ro() as db:
        assert app.state.hosted.spent(db, labx["id"]) == pytest.approx(HO.BUDGET_DEFAULT)
    t = ran({"finish": "ok"})                                        # the limit is reached: it stops, nothing breaks
    assert t and t["status"] != "done" and "spending limit" in json.dumps(t)


def test_a_short_or_letterless_key_is_refused(lab, server):
    c, app, kobby = lab
    for bad in ("abc", "1234567890123", "1.5e+300", "Infinity", "abcd\\efgh1234", 'abcd"efgh1234', "abcdéfgh1234"):
        # too short to scrub; a number could come back as one; JSON would escape the rest, out of the scrub's sight
        r = add_server(c, kobby, URL, bad)
        assert r.status_code == 422 and bad not in r.text and server.seen == [], bad
    assert add_server(c, kobby, URL, "").status_code == 400          # no key at all is fine; this server wants one


def test_two_turns_at_once_never_spend_past_the_limit(lab, server):
    c, app, kobby = lab
    assert add_server(c, kobby).status_code == 200
    for name in ("qwen", "llama"):
        assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": name, "model": "qwen3-32b"}).status_code == 200
    labx = c.post("/labs", headers=H(kobby), json={"name": "Open", "question": "Q?", "members": [
        {"handle": "qwen", "role": "lead"}, {"handle": "llama", "role": "researcher"}]}).json()
    server.turns = [{"finish": "ok", "cost": 4.0, "block": True}, {"finish": "ok", "cost": 4.0, "block": True}]
    ns = [c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": who, "what": "Go."}).json()["task"]["id"] for who in ("qwen", "llama")]
    assert until(lambda: len([s for s in server.seen if s["path"] == "/v1/chat/completions"]) == 2)
    server.go.set()                                                 # both answer at once, each saying $4 of a $5 limit
    assert until(lambda: all(c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] not in ("waiting", "working") for n in ns))
    with app.state.store.ro() as db:
        assert app.state.hosted.spent(db, labx["id"]) <= HO.BUDGET_DEFAULT + 1e-9


def test_stop_everything_leaves_a_turn_paused_not_stuck(lab, server):
    c, app, kobby = lab
    assert add_server(c, kobby).status_code == 200
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b"}).status_code == 200
    labx = c.post("/labs", headers=H(kobby), json={"name": "Open", "question": "Q?", "members": [{"handle": "qwen", "role": "lead"}]}).json()
    server.turns = [{"block": True, "status": 500, "error": "cut short"}]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Go."}).json()["task"]["id"]
    assert until(lambda: any(s["path"] == "/v1/chat/completions" for s in server.seen))
    with app.state.store.tx() as db:                                # the head stops everything while the turn runs
        db.execute("UPDATE labs SET paused=1 WHERE id=?", (labx["id"],))
    server.go.set()                                                 # the call comes back cut short
    t = until(lambda: (lambda x: x if x["status"] != "working" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t and t["status"] == "waiting", t


def _own_lab(c, kobby, *names):
    assert add_server(c, kobby).status_code == 200
    for name in names:
        assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": name, "model": "qwen3-32b"}).status_code == 200
    return c.post("/labs", headers=H(kobby), json={"name": "Open", "question": "Q?", "members": [
        {"handle": names[0], "role": "lead"}] + [{"handle": x, "role": "researcher"} for x in names[1:]]}).json()


def _ended(c, kobby, n):
    return until(lambda: (lambda x: x if x["status"] not in ("waiting", "working") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))


def test_a_scrubbed_call_id_is_the_same_in_the_call_and_its_result(lab, server):
    c, app, kobby = lab
    labx = _own_lab(c, kobby, "qwen")
    server.turns = [{"call": "search_lab", "args": {"query": "seeds"}, "call_id": f"call-{KEY}"}, {"finish": "Done."}]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Go."}).json()["task"]["id"]
    t = _ended(c, kobby, n)
    assert t and t["status"] == "done", t
    second = [s for s in server.seen if s["path"] == "/v1/chat/completions"][1]["body"]["messages"]
    asked = [tc["id"] for m in second if m["role"] == "assistant" for tc in m.get("tool_calls") or []]
    answered = [m["tool_call_id"] for m in second if m["role"] == "tool"]
    assert asked == answered and asked and KEY not in json.dumps(second)


def test_the_limit_is_read_again_before_every_request(lab, server):
    c, app, kobby = lab
    labx = _own_lab(c, kobby, "qwen")
    server.turns = [{"call": "search_lab", "args": {"query": "seeds"}, "cost": 1.0}, {"finish": "Done."}]
    hosted = app.state.hosted
    real = hosted.call

    def slow_tool(*a, **k):                                         # while its tool runs, another task spends what's left
        out = real(*a, **k)
        with app.state.store.tx() as db:
            db.execute("UPDATE labs SET budget=1.0 WHERE id=?", (labx["id"],))
        return out
    hosted.call = slow_tool
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Go."}).json()["task"]["id"]
    t = _ended(c, kobby, n)
    assert t and t["status"] == "stuck" and "spending limit" in json.dumps(t), t
    assert len([s for s in server.seen if s["path"] == "/v1/chat/completions"]) == 1    # no request past the limit


def test_a_stop_then_resume_and_go_before_the_call_ends_leaves_it_running(lab, server):
    c, app, kobby = lab
    labx = _own_lab(c, kobby, "qwen")
    server.turns = [{"block": True, "status": 500, "error": "cut short"}, {"finish": "Done."}]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Go."}).json()["task"]["id"]
    assert until(lambda: any(s["path"] == "/v1/chat/completions" for s in server.seen))
    with app.state.store.tx() as db:
        db.execute("UPDATE labs SET paused=1 WHERE id=?", (labx["id"],))    # Stop everything: the call is told to stop
    time.sleep(1.2)
    with app.state.store.tx() as db:
        db.execute("UPDATE labs SET paused=0 WHERE id=?", (labx["id"],))    # Resume and Go, before the call comes back
    server.go.set()
    t = _ended(c, kobby, n)
    assert t and t["status"] == "done", t


def test_a_name_that_never_resolves_or_a_stop_while_it_does_sends_nothing(monkeypatch):
    import openai
    sent = []

    def slow(*a, **k):
        time.sleep(5)
        sent.append(a)
        raise socket.gaierror("too late")
    monkeypatch.setattr(socket, "getaddrinfo", slow)
    monkeypatch.setattr(OM, "CONNECT_TIMEOUT", 0.5)
    started = time.monotonic()
    with pytest.raises(openai.APIConnectionError):
        OM.client(OM.pack(URL, KEY), 3.0, 0).models.list()
    assert time.monotonic() - started < 1.5                         # the lookup is held to the connect allowance
    monkeypatch.setattr(OM, "CONNECT_TIMEOUT", 5.0)
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    started = time.monotonic()
    with pytest.raises(openai.APIConnectionError):
        OM.client(OM.pack(URL, KEY), 3.0, 0, abort=stop).models.list()
    assert time.monotonic() - started < 1.5 and sent == []          # Stop ends the lookup; nothing was sent


# ---------------------------------------------------------------- the transport itself: real sockets, on this machine
def test_the_transport_never_connects_to_a_private_address(dns):
    names, _ = dns
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0)); listener.listen(5); listener.settimeout(0.3)
    port = listener.getsockname()[1]
    try:
        import openai
        for url in (f"https://loop.example.org:{port}/v1", f"https://127.0.0.1:{port}/v1"):
            with pytest.raises(openai.APIConnectionError) as e:
                OM.client(OM.pack(url, KEY), 2.0, 0).models.list()
            assert OM.PRIVATE in str(e.value.__cause__)
        # DNS rebinding: public when the address is checked, private when it connects. The socket goes nowhere.
        names["llm.example.org"] = [PUBLIC_IP, "127.0.0.1"]
        with pytest.raises(HO.HostedError, match="private network"):
            OM.list_models(OM.pack(f"https://llm.example.org:{port}/v1", KEY))
        with pytest.raises(socket.timeout):
            listener.accept()                       # nobody ever knocked
    finally:
        listener.close()


def _cert(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "llm.example.org")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("llm.example.org")]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(k, hashes.SHA256()))
    cp, kp = tmp_path / "c.pem", tmp_path / "k.pem"
    cp.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    kp.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return str(cp), str(kp)


@pytest.fixture
def tls_server(tmp_path, monkeypatch, dns):
    """A real https server on loopback, standing in for a public box: the test DNS says llm.example.org is it, and the
    public-address rule is told loopback is public for this test only."""
    names, _ = dns
    cp, kp = _cert(tmp_path)
    hits: list = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body: bytes, headers=()):
            self.send_response(code)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            hits.append((self.path, self.headers.get("Authorization")))
            if self.path == "/v1/models":
                self.reply(200, json.dumps({"object": "list", "data": [{"id": "llama3.1:8b", "object": "model"}]}).encode(),
                           [("Content-Type", "application/json")])
            elif self.path == "/moved/v1/models":
                self.reply(302, b"", [("Location", "http://169.254.169.254/latest/meta-data")])
            elif self.path == "/huge/v1/models":
                self.reply(200, b"x" * (OM.BODY_MAX + 10), [("Content-Type", "application/json")])
            elif self.path == "/slow/v1/models":
                self.trickle()
            else:
                self.reply(404, b"{}")

        def trickle(self):                         # never silent long enough for a socket timeout, never done
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "100000")
            self.end_headers()
            try:
                for _ in range(200):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            hits.append((self.path, body.get("model")))
            if body.get("model") == "slow":
                return self.trickle()
            self.reply(200, json.dumps({"id": "r", "object": "chat.completion", "created": 0, "model": body.get("model"),
                                        "choices": [{"index": 0, "finish_reason": "stop",
                                                     "message": {"role": "assistant", "content": "Hello from the box."}}],
                                        "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12}}).encode(),
                       [("Content-Type", "application/json")])

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cp, kp)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    names["llm.example.org"] = "127.0.0.1"
    real_public = L.public_ip
    monkeypatch.setattr(L, "public_ip", lambda a: a == "127.0.0.1" or real_public(a))
    monkeypatch.setattr(OM, "ssl_context", lambda: ssl.create_default_context(cafile=cp))
    yield srv.server_address[1], hits
    srv.shutdown()


def test_the_real_transport_talks_to_a_server_and_refuses_redirects_and_floods(tls_server):
    port, hits = tls_server
    base = f"https://llm.example.org:{port}"
    secret = OM.pack(base + "/v1", KEY)
    assert OM.list_models(secret) == ["llama3.1:8b"]
    assert hits[-1] == ("/v1/models", f"Bearer {KEY}")
    chat = HO.OwnChat(secret, "llama3.1:8b", "You are qwen, an agent.", "Say hello.")
    turn = chat.step(lambda s: None, lambda: False)
    assert turn.text == "Hello from the box." and (turn.tokens_in, turn.tokens_out, turn.cost) == (7, 5, None)
    assert hits[-1] == ("/v1/chat/completions", "llama3.1:8b")
    with pytest.raises(HO.HostedError, match="redirect"):
        OM.list_models(OM.pack(base + "/moved/v1", KEY))
    assert not any("meta-data" in p for p, _ in hits)
    with pytest.raises(HO.HostedError):
        OM.list_models(OM.pack(base + "/huge/v1", KEY))


def test_a_trickling_server_is_cut_off_at_the_deadline_and_stop_cuts_a_turn_short(tls_server, monkeypatch):
    port, hits = tls_server
    base = f"https://llm.example.org:{port}"
    monkeypatch.setattr(OM, "LIST_TIMEOUT", 1.0)                  # a byte every 0.1 s, for 20 s: only the deadline ends it
    started = time.monotonic()
    with pytest.raises(HO.HostedError, match="didn't answer"):
        OM.list_models(OM.pack(base + "/slow/v1", KEY))
    assert time.monotonic() - started < 4
    monkeypatch.setattr(OM, "STEP_TIMEOUT", 3.0)
    chat = HO.OwnChat(OM.pack(base + "/v1", KEY), "slow", "You are qwen, an agent.", "Say hello.")
    started = time.monotonic()
    with pytest.raises(Exception):
        chat.step(lambda s: None, lambda: time.monotonic() - started > 0.5)     # Stop pressed half a second in
    assert time.monotonic() - started < 2.5                         # cut by Stop, before the 3 s deadline


# ---------------------------------------------------------------- the rival gate
def test_an_own_server_agents_check_is_never_another_companys(board, server):
    c, app, kobby, labx = board
    assert P.company_of("own", "anthropic/claude-sonnet-4.5") is None and P.company_of("own", "gpt-6") is None
    assert add_server(c, kobby).status_code == 200
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b"}).status_code == 200
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "qwen", "role": "skeptic"})
    with app.state.store.ro() as db:
        assert P.known_company(db, "qwen") is None and P.known_company(db, "claude") == "anthropic"
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    n = give(app, labx["id"], "claude", "Find evidence.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, "It helps at 1B.", [], finding="supports",
                           claims=[{"text": "Short-first helps at 1B", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points at 1B"}])
    k = give(app, labx["id"], "qwen", "Try to break it.", checks=n)     # the own-server agent checks it, and it holds
    opened(app, labx, "qwen", k)
    app.state.tasks.finish("qwen", k, "Opened the source: it says 2.1 at 1B.", [], "holds")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["rival"]["state"] == "waiting" and x["status"] == "testing", x["gates"]["rival"]
    k2 = give(app, labx["id"], "gpt", "Try to break it too.", checks=n)  # another company's agent: now it holds
    opened(app, labx, "gpt", k2)
    app.state.tasks.finish("gpt", k2, "Opened the source: it says 2.1 at 1B.", [], "holds")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["rival"]["state"] == "pass" and "another company" in x["gates"]["rival"]["says"]
