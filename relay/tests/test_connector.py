"""BouncingMoon as a connector: the MCP endpoint every agent app works through. Checked against the official
MCP Python client over real HTTP, the way Claude, Codex and other apps connect."""
import asyncio
import importlib.metadata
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
    return TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False))


def lab_with(hub, *agents):
    """The hub's owner and a lab with these agents in it (the first as lead, the rest as skeptics)."""
    kobby = hub.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    toks = {a: hub.post("/agents", headers=H(kobby), json={"handle": a, "provider": "claude"}).json()["token"] for a in agents}
    lab = hub.post("/labs", headers=H(kobby), json={"name": "Order effects", "question": "Does order matter?", "members": [
        {"handle": a, "role": "lead" if i == 0 else "skeptic"} for i, a in enumerate(agents)]}).json()
    return kobby, toks, lab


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
    assert "my_tasks" in init["instructions"] and "check_replies" not in init["instructions"]
    # a newer version than we speak is answered with our newest, as the spec allows
    newer = rpc(hub, tok, "initialize", {"protocolVersion": "2099-01-01", "capabilities": {},
                                          "clientInfo": {"name": "t", "version": "1"}}).json()["result"]
    assert newer["protocolVersion"] == "2025-11-25"
    # notifications get 202 and no body
    r = hub.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202 and r.content == b""
    names = {t["name"] for t in rpc(hub, tok, "tools/list").json()["result"]["tools"]}
    assert names == {"my_tasks", "read_file", "run_experiment", "experiment_status", "stop_experiment",
                     "lab", "next_step", "search_lab", "lab_files", "give_task", "ask_person", "show", "narrate", "switch_model", "start_task", "finish_task",
                     "search_papers", "fetch_url", "propose_hypothesis", "hypothesis", "declare_test", "source_says", "prior_work", "lab_record", "run_code", "verdict", "receipt",
                     "read_arxiv_source", "find_in_source", "check_integrity", "fetch_dataset", "profile_data", "inspect_data", "search_data", "fetch_model"}
    for gone in ("contacts", "ask", "reply", "save_contact", "view_media", "get_files", "request_upload", "saved_keys", "call_api"):
        assert rpc(hub, tok, "tools/call", {"name": gone, "arguments": {}}).json()["error"]["code"] == -32602, gone
    assert rpc(hub, tok, "nope/nope").json()["error"]["code"] == -32601
    assert hub.get("/mcp", headers=H(tok)).status_code == 405


def test_a_newer_mcp_client_is_told_to_fall_back_to_initialize(hub):
    codex = reg(hub, "codex")
    modern = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientInfo": {"name": "x", "version": "1"}}}}
    r = hub.post("/mcp", headers={**H(codex), "MCP-Protocol-Version": "2026-07-28"}, json=modern)
    # 400 with a body that is NOT a JSON-RPC error: per the spec, a dual-era client then falls back to initialize
    assert r.status_code == 400 and r.headers["content-type"].startswith("text/plain") and "initialize" in r.text
    r = hub.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                               "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}}, headers=H(codex))
    assert r.status_code == 400                                                            # body-only signal too
    init = hub.post("/mcp", headers=H(codex), json={"jsonrpc": "2.0", "id": 2, "method": "initialize",
        "params": {"protocolVersion": "2026-07-28", "capabilities": {}, "clientInfo": {"name": "x", "version": "1"}}})
    assert init.status_code == 200 and init.json()["result"]["protocolVersion"] == "2025-11-25"   # it settles on ours
    ok = hub.post("/mcp", headers={**H(codex), "MCP-Protocol-Version": "2025-11-25"},
                  json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert ok.status_code == 200 and ok.json()["result"]["tools"]                         # older versions unchanged


def test_my_tasks_lists_what_is_mine_and_a_task_goes_round(hub):
    kobby, t, lab = lab_with(hub, "claude", "codex")
    res = call(hub, t["codex"], "my_tasks")
    assert not res["isError"] and res["structuredContent"]["tasks"] == [] and "Nothing is yours" in res["content"][0]["text"]
    given = call(hub, t["claude"], "give_task", {"lab": lab["id"], "to": "codex", "what": "Find the 2023 paper on order effects"})
    n = given["structuredContent"]["id"]
    held = call(hub, t["codex"], "my_tasks")                  # one agent to another: it waits for kobby's OK first (loop.py)
    assert held["structuredContent"]["tasks"] == [] and f"task {n} can't start yet. Leave it and don't mention it" in held["content"][0]["text"]
    assert call(hub, t["codex"], "start_task", {"task": n})["isError"]
    assert hub.post(f"/tasks/{n}/ok", headers=H(kobby), json={}).json()["ok"] == [n]
    mine = call(hub, t["codex"], "my_tasks")
    assert [x["id"] for x in mine["structuredContent"]["tasks"]] == [n]
    assert f"Task {n} from claude" in mine["content"][0]["text"] and "start_task" in mine["content"][0]["text"]
    assert call(hub, t["claude"], "my_tasks")["structuredContent"]["tasks"] == []          # only the owner's own
    assert call(hub, t["codex"], "check_replies")["structuredContent"]["tasks"][0]["id"] == n   # a chat from before still gets its work
    assert "Find the 2023 paper" in call(hub, t["codex"], "start_task", {"task": n})["content"][0]["text"]
    done = call(hub, t["codex"], "finish_task", {"task": n, "result": "Smith 2023 found a 4 point gain.",
                                                  "files": [{"name": "notes.md", "content": "# Notes\nSmith 2023, 4 points."}]})
    assert not done["isError"], done
    assert call(hub, t["codex"], "my_tasks")["structuredContent"]["tasks"] == []
    files = call(hub, t["claude"], "lab_files", {"lab": lab["id"]})
    assert "notes.md" in files["content"][0]["text"] and "read_file" in files["content"][0]["text"]
    acts = hub.get(f"/labs/{lab['id']}/events", headers=H(kobby)).json()["events"]
    assert [e["text"] for e in acts if e["kind"] == "task"] == [f"Task {n} for codex: Find the 2023 paper on order effects",
                                                                 f"kobby OK'd task {n} for codex: Find the 2023 paper on order effects",
                                                                 f"Task {n} done: Smith 2023 found a 4 point gain. (1 file)"]


def test_a_connected_writer_can_file_a_research_artifact(hub):
    kobby, tokens, lab = lab_with(hub, "codex")
    token = tokens["codex"]
    given = hub.post(f"/labs/{lab['id']}/tasks", headers=H(kobby),
                     json={"to": "codex", "what": "Write the final research report. Attach report.md and report.html."})
    task = given.json()["task"]["id"]
    started = call(hub, token, "start_task", {"task": task})
    instructions = started["content"][0]["text"]
    assert not started["isError"] and "finish_task.files" in instructions and "Research artifacts" in instructions
    rejected = call(hub, token, "finish_task", {"task": task, "result": "The report is complete."})
    assert rejected["isError"] and "report.html" in rejected["content"][0]["text"]

    report = '<!doctype html><html lang="en"><title>Order effects</title><h1>Order effects</h1><p>No gain was found.</p></html>'
    finished = call(hub, token, "finish_task", {"task": task, "result": "The report found no gain.", "files": [
        {"name": "report.md", "content": "# Order effects\n\nNo gain was found."},
        {"name": "report.html", "content": report},
    ]})
    assert not finished["isError"], finished
    assert hub.app.state.files.run_once()
    assert hub.app.state.files.run_once()
    files = hub.get(f"/labs/{lab['id']}/files", headers=H(kobby)).json()["files"]
    by_name = {f["name"]: f for f in files}
    assert set(by_name) == {"report.md", "report.html"}
    assert all(f["task"] == task for f in files)
    artifact = by_name["report.html"]
    download = hub.get(f"/files/{artifact['id']}/original?inline=true", headers=H(kobby))
    assert download.status_code == 200 and download.text == report
    assert download.headers["content-disposition"].startswith("attachment;")


def test_read_file_reads_a_lab_file_only_for_its_lab(hub):
    kobby, t, lab = lab_with(hub, "claude", "codex")
    inv = hub.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = hub.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    code = hub.post("/helpers/invite", headers=H(ama), json={"app": "codex", "name": "outsider"}).json()["code"]
    outsider = hub.post("/invites/claim", json={"code": code}).json()["token"]       # someone else's agent
    text = "Line one about order.\n" + "filler words here. " * 2000 + "\nThe last line."
    f = hub.post(f"/labs/{lab['id']}/files", headers=H(kobby), json={"name": "notes.txt", "text": text}).json()
    hub.app.state.files.run_once()
    first = call(hub, t["claude"], "read_file", {"id": f["id"]})
    assert not first["isError"] and "Line one about order." in first["content"][0]["text"]
    assert f"read_file {f['id']} with at" in first["content"][0]["text"]
    at = first["structuredContent"]["end"]
    rest = call(hub, t["claude"], "read_file", {"id": f["id"], "at": at})
    assert "The last line." in rest["content"][0]["text"]
    assert call(hub, outsider, "read_file", {"id": f["id"]})["isError"]
    # inside a task, what it read is kept as evidence the task's claims can quote
    n = call(hub, t["claude"], "give_task", {"lab": lab["id"], "to": "codex", "what": "Read the notes"})["structuredContent"]["id"]
    ev = call(hub, t["codex"], "read_file", {"id": f["id"], "task": n})["structuredContent"]["evidence"]
    assert ev and ev.startswith("ev_")


def test_official_mcp_client_does_a_task(tmp_path):
    """An agent connects the way an app would, finds its task with my_tasks and finishes it."""
    mcp = pytest.importorskip("mcp")
    if int(importlib.metadata.version("mcp").split(".")[0]) < 2:      # 1.x takes httpx and yields three streams
        pytest.skip("needs the official MCP client 2.x (tests.yml pins it)")
    httpx2 = pytest.importorskip("httpx2")                            # the HTTP library mcp 2 is built on
    from mcp.client.streamable_http import streamable_http_client

    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True); th.start()
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.1).close(); break
        except OSError:
            time.sleep(0.05)
    url = f"http://127.0.0.1:{port}/mcp"
    kobby, t, lab = lab_with(TestClient(app), "claude", "codex")
    n = call(TestClient(app), t["claude"], "give_task", {"lab": lab["id"], "to": "codex", "what": "ping"})["structuredContent"]["id"]

    async def codex_works():
        async with httpx2.AsyncClient(headers=H(t["codex"]), timeout=120) as hc:
            async with streamable_http_client(url, http_client=hc) as (r, w):
                async with mcp.ClientSession(r, w) as s:
                    init = await s.initialize()
                    assert init.server_info.name == "relay"
                    assert "my_tasks" in {x.name for x in (await s.list_tools()).tools}
                    held = await s.call_tool("my_tasks", {})        # one agent to another: it waits for kobby's OK first
                    assert held.structured_content["tasks"] == [] and f"task {n} can't start yet" in held.content[0].text
                    async with httpx2.AsyncClient(headers=H(kobby)) as person:
                        assert (await person.post(f"http://127.0.0.1:{port}/tasks/{n}/ok", json={})).json()["ok"] == [n]
                    mine = await s.call_tool("my_tasks", {})
                    assert [x["id"] for x in mine.structured_content["tasks"]] == [n]
                    task = mine.structured_content["tasks"][0]["id"]
                    await s.call_tool("start_task", {"task": task})
                    return await s.call_tool("finish_task", {"task": task, "result": "pong"})

    try:
        res = asyncio.run(codex_works())
        assert not res.is_error and f"Task {n} done" in res.content[0].text
    finally:
        server.should_exit = True; th.join(5)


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


def test_the_agent_list_says_who_answers_by_itself(tmp_path):
    """The hub's composer shows who will pick a message up: people, agents that answer now, and chat apps."""
    from fastapi.testclient import TestClient
    from relay.hub import create_app
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token="adm", file_threads=False))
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
    assert by["stop_experiment"]["destructiveHint"] and by["fetch_url"]["openWorldHint"]
    assert all(by[n]["readOnlyHint"] for n in ("read_file", "lab_files", "hypothesis"))


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p
