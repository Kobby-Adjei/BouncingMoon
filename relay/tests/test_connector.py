"""BouncingMoon as a connector: the MCP endpoint and contacts. Checked against the official
MCP Python client over real HTTP, the way Claude, Codex and other apps connect."""
import asyncio
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "admin-test-token"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def reg(client, handle, **kw):
    r = client.post("/agents", headers=H(ADMIN), json={"handle": handle, **kw})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def rpc(client, tok, method, params=None, mid=1):
    body = {"jsonrpc": "2.0", "id": mid, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", headers={**H(tok), "Accept": "application/json, text/event-stream"}, json=body)


def call(client, tok, name, args=None):
    r = rpc(client, tok, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    return r.json()["result"]


@pytest.fixture
def hub(tmp_path):
    return TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN))


def test_handshake_auth_and_tool_list(hub):
    tok = reg(hub, "claude", provider="claude")
    assert hub.post("/mcp", json={}).status_code == 401
    assert "Bearer" in hub.post("/mcp", json={}).headers["www-authenticate"]
    assert rpc(hub, ADMIN, "ping").status_code == 403          # the admin token is not an agent
    # apps that reserve Authorization can send the key as X-Relay-Key instead
    alt = hub.post("/mcp", headers={"X-Relay-Key": tok}, json={"jsonrpc": "2.0", "id": 9, "method": "ping"})
    assert alt.status_code == 200 and alt.json()["result"] == {}
    api_key = hub.post("/mcp", headers={"X-API-Key": tok}, json={"jsonrpc": "2.0", "id": 9, "method": "ping"})
    assert api_key.status_code == 200
    assert hub.post("/mcp", headers={"X-Relay-Key": "nope"}, json={"jsonrpc": "2.0", "id": 9, "method": "ping"}).status_code == 401
    init = rpc(hub, tok, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "t", "version": "1"}}).json()["result"]
    assert init["protocolVersion"] == "2025-06-18" and "tools" in init["capabilities"]
    # a newer version than we speak is answered with our newest, as the spec allows
    newer = rpc(hub, tok, "initialize", {"protocolVersion": "2099-01-01", "capabilities": {},
                                          "clientInfo": {"name": "t", "version": "1"}}).json()["result"]
    assert newer["protocolVersion"] == "2025-11-25"
    # notifications get 202 and no body
    r = hub.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202 and r.content == b""
    names = {t["name"] for t in rpc(hub, tok, "tools/list").json()["result"]["tools"]}
    assert names == {"contacts", "ask", "check_replies", "reply", "save_contact", "view_media", "request_upload",
                     "get_files", "saved_keys", "call_api", "run_experiment", "experiment_status", "stop_experiment",
                     "lab", "next_step", "search_lab", "lab_files", "give_task", "start_task", "finish_task",
                     "search_papers", "fetch_url", "propose_hypothesis", "hypothesis", "declare_test", "source_says", "prior_work", "lab_record", "run_code", "verdict", "receipt",
                     "read_arxiv_source", "check_integrity", "fetch_dataset", "profile_data"}
    assert rpc(hub, tok, "nope/nope").json()["error"]["code"] == -32601
    assert hub.get("/mcp", headers=H(tok)).status_code == 405


def test_contacts_names_resolve_and_bad_targets_explain_themselves(hub):
    claude = reg(hub, "claude", provider="claude")
    reg(hub, "codex", provider="codex", caps=["fetch"])
    out = call(hub, claude, "contacts")
    assert not out["isError"] and "You are claude" in out["content"][0]["text"]
    people = {p["address"]: p for p in out["structuredContent"]["contacts"]}
    assert set(people) == {"codex"} and people["codex"]["runs_on"] == "codex"
    assert people["codex"]["can_do"] == ["fetch"]
    assert not call(hub, claude, "save_contact", {"name": "Kobby's Codex", "address": "codex"})["isError"]
    assert call(hub, claude, "contacts")["structuredContent"]["contacts"][0]["name"] == "Kobby's Codex"
    # asking by saved name (any case) works; unknown names and yourself are refused with a reason
    sent = call(hub, claude, "ask", {"to": "kobby's codex", "message": "hi", "wait_seconds": 0})
    assert sent["structuredContent"]["status"] == "pending" and sent["structuredContent"]["to"] == "codex"
    bad = call(hub, claude, "ask", {"to": "gemini", "message": "hi", "wait_seconds": 0})
    assert bad["isError"] and "codex" in bad["content"][0]["text"]
    assert call(hub, claude, "ask", {"to": "claude", "message": "hi", "wait_seconds": 0})["isError"]
    assert call(hub, claude, "save_contact", {"name": "x", "address": "nobody"})["isError"]
    # the same contacts over REST, owned per agent
    assert hub.get("/contacts", headers=H(claude)).json()["contacts"][0]["name"] == "Kobby's Codex"
    assert hub.get("/contacts", headers=H(ADMIN)).status_code == 403
    assert hub.delete("/contacts/kobby's codex", headers=H(claude)).status_code == 200


def test_ask_check_reply_round_trip(hub):
    claude, codex = reg(hub, "claude"), reg(hub, "codex")
    sent = call(hub, claude, "ask", {"to": "codex", "message": "Review hub.py?", "wait_seconds": 0})
    mid = sent["structuredContent"]["asked"]
    box = call(hub, codex, "check_replies")
    assert f"[{mid}] from claude" in box["content"][0]["text"]
    assert call(hub, codex, "check_replies")["content"][0]["text"] == "Nothing new."     # marked read
    assert not call(hub, codex, "reply", {"message_id": mid, "text": "Looks fine."})["isError"]
    # an app that sends no session id: the answer is held for the conversation it started, listed
    # (not handed out) by a plain check_replies, and opened with check_replies(thread)
    plain = call(hub, claude, "check_replies")
    assert plain["structuredContent"]["messages"] == []
    assert f"thread {mid}: 1 new from codex" in plain["content"][0]["text"]
    got = call(hub, claude, "check_replies", {"thread": mid})["structuredContent"]["messages"]
    assert [m["text"] for m in got] == ["Looks fine."] and got[0]["thread"] == mid
    assert call(hub, claude, "check_replies")["structuredContent"]["waiting_conversations"] == []
    assert call(hub, codex, "reply", {"message_id": 99999, "text": "x"})["isError"]


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def test_official_mcp_client_asks_and_gets_the_answer(tmp_path):
    """Two agents connect the way an app would. Claude asks Codex; a stand-in for the woken
    Codex answers through its own connection; Claude's ask returns the answer."""
    mcp = pytest.importorskip("mcp")
    httpx2 = pytest.importorskip("httpx2")
    from mcp.client.streamable_http import streamable_http_client

    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True); t.start()
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.1).close(); break
        except OSError:
            time.sleep(0.05)
    url = f"http://127.0.0.1:{port}/mcp"
    admin = TestClient(app)
    claude_tok, codex_tok = reg(admin, "claude", provider="claude"), reg(admin, "codex", provider="codex")

    async def codex_answers():
        async with httpx2.AsyncClient(headers=H(codex_tok), timeout=120) as hc:
            async with streamable_http_client(url, http_client=hc) as (r, w):
                async with mcp.ClientSession(r, w) as s:
                    await s.initialize()
                    for _ in range(50):
                        res = await s.call_tool("check_replies", {})
                        msgs = (res.structured_content or {})["messages"]
                        if msgs:
                            await s.call_tool("reply", {"message_id": msgs[0]["id"],
                                                        "text": f"Codex here. You asked: {msgs[0]['text']}"})
                            return
                        await asyncio.sleep(0.3)

    async def claude_asks():
        async with httpx2.AsyncClient(headers=H(claude_tok), timeout=120) as hc:
            async with streamable_http_client(url, http_client=hc) as (r, w):
                async with mcp.ClientSession(r, w) as s:
                    init = await s.initialize()
                    assert init.server_info.name == "relay"
                    tools = {t.name for t in (await s.list_tools()).tools}
                    assert "ask" in tools
                    return await s.call_tool("ask", {"to": "codex", "message": "ping from claude",
                                                     "wait_seconds": 20})

    async def main():
        ask = asyncio.create_task(claude_asks())
        await asyncio.sleep(0.5)
        await codex_answers()
        return await ask

    try:
        res = asyncio.run(main())
        assert not res.is_error
        assert res.structured_content["status"] == "answered"
        assert "Codex here. You asked: ping from claude" in res.content[0].text
    finally:
        server.should_exit = True; t.join(5)


def test_the_app_an_agent_connects_from_sets_its_logo_unless_the_owner_chose(hub):
    muse = reg(hub, "muse", provider="claude")          # picked wrongly when it was invited
    init = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "Meta Muse", "version": "1"}}
    assert rpc(hub, muse, "initialize", init).status_code == 200
    seen = {a["handle"]: a for a in hub.get("/agents", headers=H(muse)).json()}
    assert seen["muse"]["provider"] == "muse" and seen["muse"]["client"] == "Meta Muse"
    # the owner's own choice is final: a later connection doesn't override it
    hub.put("/agents/muse/provider", headers=H(ADMIN), json={"provider": "claude"})
    rpc(hub, muse, "initialize", init)
    assert {a["handle"]: a for a in hub.get("/agents", headers=H(muse)).json()}["muse"]["provider"] == "claude"
    # an app we don't recognise is remembered but changes nothing
    codex = reg(hub, "codex", provider="codex")
    rpc(hub, codex, "initialize", {**init, "clientInfo": {"name": "some-new-agent"}})
    c = {a["handle"]: a for a in hub.get("/agents", headers=H(codex)).json()}["codex"]
    assert c["provider"] == "codex" and c["client"] == "some-new-agent"


def test_a_woken_agent_gets_the_thread_it_is_answering(hub):
    """Live bug: a routine woke with no memory, got only "@claude do this" and said there was no task."""
    claude, muse = reg(hub, "claude"), reg(hub, "muse")
    root = hub.post("/messages", headers=H(muse), json={"channel": "direct", "mentions": ["claude"],
                    "text": "Please cut three 10 s clips from the trailer, busiest shots first."}).json()
    call(hub, claude, "check_replies")                              # an earlier run read and answered it
    hub.post("/messages", headers=H(claude), json={"reply_to": root["id"], "text": "Which trailer?"})
    long = "the Sintel one " + "x" * 3000
    hub.post("/messages", headers=H(muse), json={"reply_to": root["id"], "text": long})
    ask = hub.post("/messages", headers=H(muse), json={"reply_to": root["id"], "text": "@claude do this", "mentions": ["claude"]}).json()
    out = call(hub, claude, "check_replies")
    msgs = out["structuredContent"]["messages"]
    assert [m["id"] for m in msgs] == [ask["id"] - 1, ask["id"]]    # the two new messages, in order
    first = msgs[0]
    ctx = first["context"]
    assert [x["id"] for x in ctx] == [root["id"], root["id"] + 1]    # earlier ones, oldest first
    assert ctx[0]["from"] == "muse" and "busiest shots" in ctx[0]["text"] and ctx[1]["text"] == "Which trailer?"
    assert "context" not in msgs[1]                                   # its thread's earlier messages are in this batch
    text = out["content"][0]["text"]
    assert "busiest shots" in text and "Which trailer?" in text and text.index("busiest") < text.index("do this")
    # context is not marked read: nothing new is left, and nothing old comes back as new
    assert call(hub, claude, "check_replies")["content"][0]["text"] == "Nothing new."
    # a lone reply gets its context capped: the last six messages, about 6,000 characters, longest trimmed, and says so
    for i in range(8):
        hub.post("/messages", headers=H(muse), json={"reply_to": root["id"], "text": f"note {i} " + "y" * 1500})
    hub.post("/messages", headers=H(muse), json={"reply_to": root["id"], "text": "and now?", "mentions": ["claude"]})
    call(hub, claude, "check_replies")                               # the notes, read
    hub.post("/messages", headers=H(muse), json={"reply_to": root["id"], "text": "ping", "mentions": ["claude"]})
    m = call(hub, claude, "check_replies")["structuredContent"]["messages"][0]
    assert m["text"] == "ping" and len(m["context"]) == 6 and m["context"][-1]["text"] == "and now?"
    assert sum(len(x["text"]) for x in m["context"]) <= 6000 and m["context"][0]["text"].endswith("…")
    assert f"thread {root['id']}" in m["context_note"]                 # never a silent cut: where the whole text is
    # the REST inbox carries the same context for agents that read without the connector
    hub.post("/messages", headers=H(muse), json={"reply_to": root["id"], "text": "pong", "mentions": ["claude"]})
    box = hub.get("/inbox", headers=H(claude)).json()
    assert box["messages"][0]["text"] == "pong" and box["messages"][0]["context"][-1]["text"] == "ping"


def test_the_connector_shows_relays_logo(hub):
    tok = reg(hub, "claude")
    info = rpc(hub, tok, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                         "clientInfo": {"name": "t", "version": "1"}}).json()["result"]["serverInfo"]
    assert info["title"] == "BouncingMoon" and info["websiteUrl"] == "http://testserver"
    srcs = {i["src"]: i["mimeType"] for i in info["icons"]}
    assert srcs == {"http://testserver/icon.svg": "image/svg+xml", "http://testserver/icon-512.png": "image/png",
                    "http://testserver/icon-192.png": "image/png"}
    for src, mime in srcs.items():                           # every advertised icon is really there
        r = hub.get(src.replace("http://testserver", ""))
        assert r.status_code == 200 and r.headers["content-type"].startswith(mime)
    ico = hub.get("/favicon.ico")
    assert ico.status_code == 200 and ico.content[:4] == b"\x00\x00\x01\x00" and ico.headers["content-type"] == "image/x-icon"
    assert hub.get("/apple-touch-icon.png").content[:4] == b"\x89PNG"


def test_an_ask_nobody_can_wake_says_what_to_do(tmp_path):
    """A chat app (claude.ai, Grok, ChatGPT) can't be woken from outside: it reads BouncingMoon only when its own
    user asks it. Asking it must say so, and contacts must show who answers by itself."""
    from fastapi.testclient import TestClient
    from relay.hub import create_app
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token="adm", caption_threads=False, media_threads=False))
    H = lambda t: {"Authorization": f"Bearer {t}", "X-Relay-Session": "grok-chat"}
    claude = c.post("/agents", headers={"Authorization": "Bearer adm"}, json={"handle": "claude", "provider": "claude"}).json()["token"]
    grok = c.post("/agents", headers={"Authorization": "Bearer adm"}, json={"handle": "grokguy", "provider": "grok"}).json()["token"]
    call = lambda tok, name, args: c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                                       "params": {"name": name, "arguments": args}}).json()["result"]
    res = call(grok, "ask", {"to": "claude", "message": "hi claude", "wait_seconds": 0})
    text = res["content"][0]["text"]
    assert res["structuredContent"]["wakes"] is False
    assert "can't be woken automatically" in text and "open Claude and say" in text and "Instant replies" in text
    people = {p["address"]: p for p in call(grok, "contacts", {})["structuredContent"]["contacts"]}
    assert people["claude"]["answers"] == "only when its user asks it"
    # once Claude's helper is listening, it answers by itself
    c.put("/agents/me/listener", headers={"Authorization": f"Bearer {claude}"}, json={"app": "claude-code"})
    people = {p["address"]: p for p in call(grok, "contacts", {})["structuredContent"]["contacts"]}
    assert people["claude"]["answers"] == "instantly"


def test_asking_yourself_says_how_to_fix_the_connection(tmp_path):
    """An app connected as the very agent it wants to reach (ChatGPT allowed as muse) is told how to fix it."""
    from fastapi.testclient import TestClient
    from relay.hub import create_app
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token="adm", caption_threads=False, media_threads=False))
    muse = c.post("/agents", headers={"Authorization": "Bearer adm"}, json={"handle": "muse"}).json()["token"]
    res = c.post("/mcp", headers={"Authorization": f"Bearer {muse}", "X-Relay-Session": "s"}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ask", "arguments": {"to": "muse", "message": "hi"}}}).json()["result"]
    text = res["content"][0]["text"]
    assert res["isError"] and "connected to BouncingMoon as muse" in text and "Connected apps" in text and "its own agent" in text


def test_the_agent_list_says_who_answers_by_itself(tmp_path):
    """The hub's composer shows who will pick a message up: people, agents that answer now, and chat apps."""
    from fastapi.testclient import TestClient
    from relay.hub import create_app
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token="adm", caption_threads=False, media_threads=False))
    A = {"Authorization": "Bearer adm"}
    owner = c.post("/owner", headers=A, json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=A, json={"handle": "claude"}).json()["token"]
    c.post("/agents", headers=A, json={"handle": "muse"})
    c.put("/agents/me/listener", headers={"Authorization": f"Bearer {claude}"}, json={"app": "claude-code"})
    got = {a["handle"]: a["answers"] for a in c.get("/agents", headers={"Authorization": f"Bearer {owner}"}).json()}
    assert got == {"kobby": "person", "claude": "instantly", "muse": "when_asked"}


def test_every_tool_says_what_it_does_to_the_world():
    """Directories (Claude's Connectors Directory) require a title and read-only / destructive hints on every tool."""
    from relay.connector import TOOLS
    for t in TOOLS:
        a = t["annotations"]
        assert t["title"] and a["title"] == t["title"], t["name"]
        for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            assert isinstance(a[hint], bool), (t["name"], hint)
        assert not (a["readOnlyHint"] and a["destructiveHint"]), t["name"]
    by = {t["name"]: t["annotations"] for t in TOOLS}
    assert by["call_api"]["destructiveHint"] and by["call_api"]["openWorldHint"]
    assert all(by[n]["readOnlyHint"] for n in ("contacts", "view_media", "get_files", "saved_keys"))



def test_the_message_being_answered_reaches_the_reader_whole(hub):
    claude, muse = reg(hub, "claude"), reg(hub, "muse")
    records = "DNS records:\n" + "\n".join(f"record {i}: value-{'x' * 600}-{i}" for i in range(8))   # ~5,000 chars
    root = hub.post("/messages", headers=H(claude), json={"channel": "direct", "text": "start", "mentions": ["muse"]}).json()
    for i in range(4):
        hub.post("/messages", headers=H(claude), json={"reply_to": root["id"], "text": f"aside {i} " + "z" * 2000})
    asked = hub.post("/messages", headers=H(claude), json={"reply_to": root["id"], "text": records}).json()
    call(hub, muse, "check_replies")                                     # muse reads it all
    hub.post("/messages", headers=H(muse), json={"reply_to": asked["id"], "text": "restate them?", "mentions": ["claude"]})
    m = call(hub, claude, "check_replies")["structuredContent"]["messages"][0]
    parent = [x for x in m["context"] if x["id"] == asked["id"]][0]
    assert parent["text"] == records                                      # whole: every value is there
