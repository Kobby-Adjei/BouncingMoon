"""A person's own app (ChatGPT, the Claude apps, any MCP client) connected to /mcp/person with Allow (oauth.py, person_mcp.py):
paste the address, sign in, pick Look only or Look and act, press Allow, talk. No agent is made. The token is the person's,
for that scope and that endpoint alone: refused at /mcp and on every REST route. Acts that spend, start, stop or discard
read a sentence back first and act only on the yes. The history names the app. Ending it in the app ends it."""
import json
import re
import time
import urllib.parse

import pytest

from relay import oauth as O
from relay import person_mcp as PM
from relay.tests.test_person_mcp import ADMIN, H, events, hub, key, status_of  # noqa: F401  (hub is the fixture)

CB = "https://chatgpt.com/connector_platform_oauth_redirect"
PERSON = "http://testserver/mcp/person"


def register(c, name="ChatGPT"):
    body = {"redirect_uris": [CB]}
    if name is not None:
        body["client_name"] = name
    r = c.post("/oauth/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def pkce():
    import base64
    import hashlib
    import os
    v = base64.urlsafe_b64encode(os.urandom(40)).rstrip(b"=").decode()
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def authorize(c, cid, challenge, resource=PERSON, scope="person:read person:act"):
    q = {"response_type": "code", "client_id": cid, "redirect_uri": CB, "state": "s1", "code_challenge": challenge,
         "code_challenge_method": "S256"}
    if resource:
        q["resource"] = resource
    if scope:
        q["scope"] = scope
    return c.get("/oauth/authorize?" + urllib.parse.urlencode(q), follow_redirects=False)


def boot(page):
    return json.loads(re.search(r"const BOOT=(\{.*?\});", page.text).group(1))


def connect(c, who, scope="read", name="ChatGPT", resource=PERSON, ask="person:read person:act"):
    """The whole dance as ChatGPT does it. Returns (tokens, client_id)."""
    cid = register(c, name)
    v, ch = pkce()
    page = authorize(c, cid, ch, resource, ask)
    assert page.status_code == 200, page.text
    b = boot(page)
    assert b["person"] is True
    d = c.post("/oauth/decide", headers=H(who), json={"request": b["request"], "scope": scope})
    assert d.status_code == 200, d.text
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(d.json()["redirect"]).query))
    assert q["state"] == "s1" and q["iss"] == "http://testserver"
    tok = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": q["code"], "code_verifier": v,
                                       "client_id": cid, "redirect_uri": CB, "resource": PERSON})
    assert tok.status_code == 200, tok.text
    return tok.json(), cid


def rpc(c, tok, method, params=None):
    return c.post("/mcp/person", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def call(c, tok, name, args=None):
    r = rpc(c, tok, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    return res, res["content"][0]["text"]


def yes(c, tok, name, args=None):
    res, text = call(c, tok, name, args)
    if res["isError"]:
        return res, text
    assert text.startswith("Read this to the person and wait for a yes: "), text
    return call(c, tok, name, {**(args or {}), "confirm": True})


def agents_now(app):
    with app.state.store.ro() as cx:
        return {r["handle"] for r in cx.execute("SELECT handle FROM agents")}


# ------------------------------------------------------------------ discovery
def test_the_person_endpoint_says_where_to_sign_in_and_names_itself(hub):
    c, app, t, x, eid, t1, t2 = hub
    r = c.post("/mcp/person", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r.status_code == 401
    www = r.headers["www-authenticate"]
    assert 'resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp/person"' in www
    assert 'scope="person:read person:act"' in www
    prm = c.get("/.well-known/oauth-protected-resource/mcp/person").json()
    assert prm["resource"] == PERSON and prm["authorization_servers"] == ["http://testserver"]
    assert prm["scopes_supported"] == ["person:read", "person:act"]
    assert c.get("/.well-known/oauth-protected-resource").json()["resource"] == "http://testserver/mcp"   # agents' as before
    for path in ("/.well-known/oauth-authorization-server", "/.well-known/oauth-authorization-server/mcp/person"):
        meta = c.get(path).json()
        assert meta["issuer"] == "http://testserver" and "person:act" in meta["scopes_supported"]
    # a wrong token says so too, and still says where to sign in
    bad = c.post("/mcp/person", headers=H("rly_poat_made-up"), json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert bad.status_code == 401 and 'error="invalid_token"' in bad.headers["www-authenticate"]


# ------------------------------------------------------------------ the whole flow
def test_allow_as_you_look_only_then_look_and_act_and_no_agent_is_made(hub):
    c, app, t, x, eid, t1, t2 = hub
    before = agents_now(app)
    cid = register(c)
    page = authorize(c, cid, pkce()[1])
    assert "Allow ChatGPT to use BouncingMoon as you" in page.text and "Choose the name it goes by" not in page.text
    info = c.get(f"/oauth/request/{boot(page)['request']}", headers=H(t["kobby"])).json()
    assert info["person"] is True and info["you"] == "kobby" and info["preselect"] == "read" and "agents" not in info
    tokens, _ = connect(c, t["kobby"], "read")
    assert tokens["access_token"].startswith("rly_poat_") and tokens["scope"] == "person:read"
    names = {tl["name"] for tl in rpc(c, tokens["access_token"], "tools/list").json()["result"]["tools"]}
    assert "whats_happening" in names and "approve_run" not in names
    act, _ = connect(c, t["kobby"], "act")
    assert act["scope"] == "person:read person:act"
    names = {tl["name"] for tl in rpc(c, act["access_token"], "tools/list").json()["result"]["tools"]}
    assert {"approve_run", "create_notebook", "stop_run", "set_run_rules"} <= names
    assert agents_now(app) == before                                            # nobody new: it is kobby
    with app.state.store.ro() as cx:
        rows = cx.execute("SELECT DISTINCT handle, person, resource, scope FROM oauth_tokens").fetchall()
    assert {(r["handle"], r["person"], r["resource"]) for r in rows} == {("kobby", "kobby", "person")}
    assert {r["scope"] for r in rows} == {"read", "act"}
    # a scope that isn't read or act gives nothing
    cid = register(c)
    rid = boot(authorize(c, cid, pkce()[1]))["request"]
    assert c.post("/oauth/decide", headers=H(t["kobby"]), json={"request": rid, "scope": "admin"}).status_code == 422


def test_an_app_that_asks_only_for_the_person_scopes_gets_the_person_flow(hub):
    c, app, t, x, eid, t1, t2 = hub
    tokens, _ = connect(c, t["kobby"], "read", resource=None, ask="person:read")
    assert tokens["access_token"].startswith("rly_poat_")
    # it asked to look only: Look and act isn't offered, and can't be given
    cid = register(c)
    rid = boot(authorize(c, cid, pkce()[1], scope="person:read"))["request"]
    assert c.get(f"/oauth/request/{rid}", headers=H(t["kobby"])).json()["scopes"] == ["read"]
    assert c.post("/oauth/decide", headers=H(t["kobby"]), json={"request": rid, "scope": "act"}).status_code == 400
    # /mcp with a person scope is a mistake, said as one; another server's resource is refused
    cid = register(c)
    r = authorize(c, cid, pkce()[1], resource="http://testserver/mcp", scope="person:act")
    assert r.status_code == 302 and "error=invalid_scope" in r.headers["location"]
    r = authorize(c, cid, pkce()[1], resource="https://elsewhere.example/mcp/person")
    assert r.status_code == 302 and "error=invalid_target" in r.headers["location"]


def test_a_code_for_the_person_resource_is_not_swapped_for_another(hub):
    c, app, t, x, eid, t1, t2 = hub
    cid = register(c)
    v, ch = pkce()
    rid = boot(authorize(c, cid, ch))["request"]
    d = c.post("/oauth/decide", headers=H(t["kobby"]), json={"request": rid, "scope": "act"}).json()
    code = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(d["redirect"]).query))["code"]
    wrong = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "code_verifier": v, "client_id": cid,
                                         "redirect_uri": CB, "resource": "http://testserver/mcp"})
    assert wrong.status_code == 400 and wrong.json()["error"] == "invalid_target"


def test_only_a_person_allows_an_app_as_themself(hub):
    c, app, t, x, eid, t1, t2 = hub
    cid = register(c)
    rid = boot(authorize(c, cid, pkce()[1]))["request"]
    assert c.get(f"/oauth/request/{rid}", headers=H(ADMIN)).status_code == 403
    assert c.post("/oauth/decide", headers=H(ADMIN), json={"request": rid, "scope": "act"}).status_code == 403
    assert c.post("/oauth/decide", headers=H(t["lead"]), json={"request": rid, "scope": "act"}).status_code == 403
    # still there for the person to allow: a wrong sign-in didn't use it up
    assert c.post("/oauth/decide", headers=H(t["kobby"]), json={"request": rid, "scope": "read"}).status_code == 200


def test_refresh_rotates_and_a_copied_refresh_token_ends_the_connection(hub, monkeypatch):
    monkeypatch.setattr(O, "REFRESH_GRACE", 0)
    c, app, t, x, eid, t1, t2 = hub
    tokens, cid = connect(c, t["kobby"], "act")
    new = c.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": cid,
                                       "resource": PERSON}).json()
    assert new["access_token"].startswith("rly_poat_") and new["refresh_token"] != tokens["refresh_token"]
    assert new["scope"] == "person:read person:act"                            # the scope the person chose carries on
    assert rpc(c, new["access_token"], "tools/list").status_code == 200
    stolen = c.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": cid})
    assert stolen.json()["error"] == "invalid_grant"
    assert rpc(c, new["access_token"], "tools/list").status_code == 401


# ------------------------------------------------------------------ where the token works
def test_the_token_opens_mcp_person_and_nothing_else(hub):
    c, app, t, x, eid, t1, t2 = hub
    tok = connect(c, t["kobby"], "act")[0]["access_token"]
    assert rpc(c, tok, "tools/list").status_code == 200
    assert c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401
    for method, path in (("GET", "/labs"), ("GET", f"/labs/{x['id']}"), ("POST", f"/experiments/{eid}/approve"),
                         ("GET", "/agents/me"), ("GET", "/me/claude-keys"), ("POST", "/me/claude-keys"), ("GET", "/oauth/connections"),
                         ("GET", "/tasks/mine"), ("POST", "/labs"), ("GET", "/backup/status")):
        assert c.request(method, path, headers=H(tok), json={}).status_code == 401, path
    assert status_of(app, eid) == "proposed"
    # and an agent's app token, as before, never opens /mcp/person
    from relay.tests.test_oauth import connect as connect_agent
    agent = connect_agent(c, t["kobby"], new_agent="claude")[0]["access_token"]
    assert rpc(c, agent, "tools/list").status_code == 401


def test_look_only_cant_act(hub):
    c, app, t, x, eid, t1, t2 = hub
    tok = connect(c, t["kobby"], "read")[0]["access_token"]
    for name, args in (("approve_run", {"run": eid}), ("approve_run", {"run": eid, "confirm": True}),
                       ("drop_task", {"task": t2}), ("create_notebook", {"question": "Does it hold?"})):
        res, text = call(c, tok, name, args)
        assert res["isError"] and "can only read" in text and "Look and act" in text, text
    assert status_of(app, eid) == "proposed"
    res, text = call(c, tok, "notebook_status", {"lab": "Weights"})
    assert not res["isError"] and "GPU rerun" in text


# ------------------------------------------------------------------ read-back, then the act
def test_an_act_reads_back_first_and_acts_only_on_the_yes(hub):
    c, app, t, x, eid, t1, t2 = hub
    tok = connect(c, t["kobby"], "act", name="ChatGPT")[0]["access_token"]
    res, text = call(c, tok, "approve_run", {"run": eid})
    assert not res["isError"] and res["structuredContent"]["needs_confirm"] is True
    assert text.startswith("Read this to the person and wait for a yes: Approve the run “GPU rerun” from lead-bot: it runs for "
                           "up to 5 minutes on kobby-box.") and text.endswith("confirm=true.")
    assert status_of(app, eid) == "proposed"
    # confirm=true with no read-back for it first is read back, not done: a yes needs a question
    res, text = call(c, tok, "decline_run", {"run": eid, "confirm": True})
    assert text.startswith("Read this to the person") and status_of(app, eid) == "proposed"
    res, text = call(c, tok, "approve_run", {"run": eid, "confirm": True})
    assert not res["isError"] and status_of(app, eid) == "approved", text
    # the yes is used up: the same call again is a new question
    res, text = call(c, tok, "decline_run", {"run": eid, "confirm": True})
    assert res["isError"] and "isn't waiting for an OK" in text
    # what the person dictated goes in one step
    res, text = call(c, tok, "ask_notebook", {"lab": x["id"], "what": "Find prior papers on layer stitching."})
    assert not res["isError"] and text.startswith("Asked lead-bot"), text


def test_the_history_names_the_app(hub):
    c, app, t, x, eid, t1, t2 = hub
    tok = connect(c, t["kobby"], "act", name="ChatGPT")[0]["access_token"]
    res, text = yes(c, tok, "approve_run", {"run": eid})
    assert not res["isError"], text
    line = [e for e in events(c, t["kobby"], x) if e["kind"] == "run" and e["ref"] == eid][-1]
    assert line["by"] == "kobby" and line["text"].endswith("(via ChatGPT)") and "(via Claude)" not in line["text"]
    nameless = connect(c, t["kobby"], "act", name=None)[0]["access_token"]
    res, text = yes(c, nameless, "drop_task", {"task": t2})
    assert not res["isError"], text
    assert any(e["text"].endswith("(via an app)") for e in events(c, t["kobby"], x) if e["by"] == "kobby")
    # a pasted key keeps "(via Claude)"
    k = key(c, t["kobby"])["key"]
    res, text = call(c, k, "pause_notebook", {"lab": x["id"]})
    res, text = call(c, k, "pause_notebook", {"lab": x["id"], "confirm": True})
    assert not res["isError"], text
    assert events(c, t["kobby"], x)[-1]["text"].endswith("(via Claude)")


def test_an_apps_name_is_cleaned_and_capped_for_the_history():
    assert PM.via_name("ChatGPT") == "ChatGPT"
    assert PM.via_name("Claude (claude.ai)") == "Claude claude.ai"
    assert PM.via_name("  An app ") == "an app" and PM.via_name(None) == "an app" and PM.via_name("<>()") == "an app"
    assert PM.via_name("A very long connector name that goes on and on") == "A very long connector name"
    assert PM.via_name("Evil)\n(via Claude") == "Evil via Claude"


def test_ending_the_connection_ends_it(hub):
    c, app, t, x, eid, t1, t2 = hub
    tok = connect(c, t["kobby"], "act", name="ChatGPT")[0]["access_token"]
    mine = c.get("/me/claude-keys", headers=H(t["kobby"])).json()
    assert [(a["app"], a["scope"]) for a in mine["apps"]] == [("ChatGPT", "act")]
    conns = c.get("/oauth/connections", headers=H(t["kobby"])).json()
    you = [x_ for x_ in conns if x_["as_you"]]
    assert len(you) == 1 and you[0]["agent"] is None and you[0]["app"] == "ChatGPT" and you[0]["scope"] == "act"
    assert c.delete(f"/oauth/connections/{mine['apps'][0]['id']}", headers=H(t["ann"])).status_code == 404    # not hers
    assert c.delete(f"/oauth/connections/{mine['apps'][0]['id']}", headers=H(t["kobby"])).status_code == 200
    assert rpc(c, tok, "tools/list").status_code == 401
    assert c.get("/me/claude-keys", headers=H(t["kobby"])).json()["apps"] == []
    # the app's own revoke ends it too
    tokens, _ = connect(c, t["kobby"], "read")
    c.post("/oauth/revoke", data={"token": tokens["refresh_token"]})
    assert rpc(c, tokens["access_token"], "tools/list").status_code == 401


def test_pasted_keys_still_work_beside_apps(hub):
    c, app, t, x, eid, t1, t2 = hub
    connect(c, t["kobby"], "act")
    k = key(c, t["kobby"], "read")["key"]
    res, text = call(c, k, "needs_me")
    assert not res["isError"] and "GPU rerun" in text
    names = {tl["name"] for tl in rpc(c, k, "tools/list").json()["result"]["tools"]}
    assert "whats_happening" in names and "approve_run" not in names


# ------------------------------------------------------------------ for voice
def test_whats_happening_is_two_or_three_short_sentences_without_ids(hub):
    c, app, t, x, eid, t1, t2 = hub
    tok = connect(c, t["kobby"], "read")[0]["access_token"]
    res, text = call(c, tok, "whats_happening")
    assert not res["isError"], text
    assert "ex_" not in text and "lab_" not in text and not re.search(r"[*`#\[\]]", text), text
    assert 2 <= len(re.findall(r"[.!?…](\s|$)", text)) <= 3 and len(text) < 600, text
    assert text.startswith("In Weights, lead-bot is working on") and "2 things wait on you" in text, text
    assert res["structuredContent"]["lab"]["id"] == x["id"]
    res, text = call(c, tok, "whats_happening", {"lab": "Weights"})
    assert text.startswith("In Weights")
    # a run under way says how far along, rounded; a number in a result is rounded too
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='running', started=? WHERE id=?", (time.time() - 120, eid))
    _, text = call(c, tok, "whats_happening")
    assert "the run GPU rerun is about 40 percent through its 5 minutes" in text, text


def test_spoken_words_lose_ids_marks_and_long_numbers():
    from relay import spoken
    assert spoken.plain("**Accuracy** 0.87342 on run ex_336f3c26f0 (lab_5a270576b3), see https://x.example/a") == \
        "Accuracy 0.87 on run, see"
    assert spoken.plain("p = 0.000123, loss 12.68, 3.14159") == "p = 0.00012, loss 13, 3.1"


# ------------------------------------------------------------------ running a notebook by voice
def test_create_notebook_reads_back_then_starts_it_and_says_its_link(hub):
    c, app, t, x, eid, t1, t2 = hub
    tok = connect(c, t["kobby"], "act")[0]["access_token"]
    q = "Does layer stitching work across model sizes?"
    res, text = call(c, tok, "create_notebook", {"question": q, "agents": ["lead-bot", "check-bot"]})
    assert not res["isError"] and "Start a new notebook called “Does layer stitching work across model sizes”" in text, text
    assert "lead-bot and check-bot, lead-bot leading" in text
    assert len(c.get("/labs", headers=H(t["kobby"])).json()) == 1                          # nothing made yet
    res, text = call(c, tok, "create_notebook", {"question": q, "agents": ["lead-bot", "check-bot"], "confirm": True})
    assert not res["isError"], text
    lab = res["structuredContent"]["lab"]
    assert text == f"Started {lab['name']}. It's at http://testserver/app#labs/{lab['id']}"
    got = c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()
    assert got["question"] == q and got["head"] == "kobby"
    assert {m["handle"]: m["role"] for m in got["members"]}["lead-bot"] == "lead"
    assert any(e["text"].endswith("(via ChatGPT)") for e in c.get(f"/labs/{lab['id']}/events", headers=H(t["kobby"])).json()["events"])
    # someone else's agent, or none called that, is said before anything is made
    res, text = call(c, tok, "create_notebook", {"question": q, "agents": ["nobody-bot"]})
    assert res["isError"] and "No agent called nobody-bot" in text
    res, text = call(c, connect(c, t["ann"], "act")[0]["access_token"], "create_notebook", {"question": q, "agents": ["lead-bot"]})
    assert res["isError"] and "isn't one of your agents" in text


def test_stop_run_reads_back_the_runs_name_and_stops_it(hub):
    c, app, t, x, eid, t1, t2 = hub
    tok = connect(c, t["kobby"], "act")[0]["access_token"]
    assert not yes(c, tok, "approve_run", {"run": eid})[0]["isError"]
    res, text = call(c, tok, "stop_run", {"run": eid})
    assert "Stop the run “GPU rerun” before it starts." in text and status_of(app, eid) == "approved"
    res, text = call(c, tok, "stop_run", {"run": eid, "confirm": True})
    assert not res["isError"] and status_of(app, eid) == "stopped", text
    res, text = call(c, tok, "stop_run", {"run": eid})
    assert res["isError"] and "nothing to stop" in text


def test_set_run_rules_is_for_the_head_only(hub):
    c, app, t, x, eid, t1, t2 = hub
    ann = connect(c, t["ann"], "act")[0]["access_token"]
    res, text = call(c, ann, "set_run_rules", {"lab": x["id"], "rules": ["No training on the test set."]})
    assert res["isError"] and "Only kobby, who heads Weights" in text
    kob = connect(c, t["kobby"], "act")[0]["access_token"]
    res, text = call(c, kob, "set_run_rules", {"lab": x["id"], "rules": ["a", "b", "c", "d"]})
    assert res["isError"] and "At most 3 rules" in text
    rules = ["No training on the test set", "Three seeds per arm."]
    res, text = call(c, kob, "set_run_rules", {"lab": x["id"], "rules": rules})
    assert "1. No training on the test set. 2. Three seeds per arm." in text, text
    assert c.get(f"/labs/{x['id']}", headers=H(t["kobby"])).json()["run_rules"] == []
    res, text = call(c, kob, "set_run_rules", {"lab": x["id"], "rules": rules, "confirm": True})
    assert not res["isError"], text
    assert c.get(f"/labs/{x['id']}", headers=H(t["kobby"])).json()["run_rules"] == rules


def test_the_rest_of_the_app_by_voice(hub):
    c, app, t, x, eid, t1, t2 = hub
    kob = connect(c, t["kobby"], "act")[0]["access_token"]
    res, text = yes(c, kob, "edit_question", {"lab": x["id"], "question": "Which layer carries the signal?"})
    assert not res["isError"] and c.get(f"/labs/{x['id']}", headers=H(t["kobby"])).json()["question"] == "Which layer carries the signal?"
    res, text = call(c, kob, "set_autopilot", {"lab": x["id"], "on": True})
    assert "Turn autopilot on in Weights" in text and "limits" in text
    assert not call(c, kob, "set_autopilot", {"lab": x["id"], "on": True, "confirm": True})[0]["isError"]
    assert c.get(f"/labs/{x['id']}", headers=H(t["kobby"])).json()["autopilot"] is True
    box = c.post("/agents", headers=H(t["kobby"]), json={"handle": "write-bot"}).json()
    assert box
    res, text = call(c, kob, "add_agent", {"lab": x["id"], "agent": "write-bot", "role": "writer"})
    assert text.startswith("Read this to the person and wait for a yes: Put write-bot in Weights as its writer."), text
    assert not call(c, kob, "add_agent", {"lab": x["id"], "agent": "write-bot", "role": "writer", "confirm": True})[0]["isError"]
    res, text = yes(c, kob, "remove_agent", {"lab": x["id"], "agent": "write-bot"})
    assert not res["isError"], text
    assert "write-bot" not in {m["handle"] for m in c.get(f"/labs/{x['id']}", headers=H(t["kobby"])).json()["members"]}
    # reads: the short list, results, a cell, search, files
    res, text = call(c, kob, "notebooks")
    assert text.startswith("You have 1 notebook:") and "- Weights: 2 things wait on you" in text, text
    res, text = call(c, kob, "cell", {"lab": "Weights", "cell": f"t{t2}"})
    assert "Check the numbers" in text
    res, text = call(c, kob, "search_notebook", {"lab": "Weights", "query": "numbers"})
    assert not res["isError"], text
    res, text = call(c, kob, "results", {"lab": "Weights"})
    assert not res["isError"] and "No results in Weights yet." == text
    hid = c.post(f"/labs/{x['id']}/hypotheses", headers=H(t["kobby"]), json={
        "text": "Layer 6 carries the signal better than layer 2.", "metric": "acc", "arm": "l6", "baseline": "l2", "higher": True,
        "seeds": 3}).json()["id"]
    res, text = call(c, kob, "ideas", {"lab": "Weights"})
    assert f"- Not tested yet: Layer 6 carries the signal better than layer 2. [{hid}]" in text, text
    res, text = call(c, kob, "cell", {"lab": "Weights", "cell": hid})
    assert "Its test: l6 beats l2 on acc, 3 seeds an arm." in text, text
    c.post(f"/labs/{x['id']}/files", headers=H(t["kobby"]), json={"name": "notes.md", "text": "Seed 3 looks off."})
    res, text = call(c, kob, "files", {"lab": "Weights"})
    f = res["structuredContent"]["files"][0]
    assert not res["isError"] and f["name"] == "notes.md" and f"notes.md ({f['id']}" in text
    res, text = call(c, kob, "read_file", {"file": f["id"]})
    assert not res["isError"] and text == "notes.md is still being read. Try again in a minute."   # this test hub reads none


def test_keys_billing_limits_account_and_deleting_stay_in_the_app(hub):
    c, app, t, x, eid, t1, t2 = hub
    tok = connect(c, t["kobby"], "act")[0]["access_token"]
    for name in ("set_budget", "delete_notebook", "add_key", "raise_limit", "change_email"):
        res, text = call(c, tok, name, {"lab": x["id"]})
        assert res["isError"] and text.endswith("Do that in the app."), (name, text)
    res, text = call(c, tok, "edit_question", {"lab": x["id"], "question": "New?", "budget": 500})
    assert res["isError"] and "Do that in the app." in text
    assert c.get(f"/labs/{x['id']}", headers=H(t["kobby"])).json()["question"] == "Which layer?"
    r = rpc(c, tok, "tools/call", {"name": "teleport", "arguments": {}}).json()
    assert r["error"]["code"] == -32602                                        # an unknown tool is still just unknown


def test_connected_since_is_when_it_was_allowed_not_its_last_refresh(hub):
    c, app, t, x, eid, t1, t2 = hub
    tokens, cid = connect(c, t["kobby"], "act")
    with app.state.store.tx() as db:                        # allowed an hour ago; its first access token has run out
        db.execute("UPDATE oauth_tokens SET created=created-3600")
        db.execute("UPDATE agents SET created=created-7200 WHERE handle='kobby'")
        db.execute("UPDATE oauth_tokens SET expires=? WHERE kind='access'", (time.time() - 1,))
        first = db.execute("SELECT MIN(created) FROM oauth_tokens").fetchone()[0]
    new = c.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": cid,
                                       "resource": PERSON}).json()
    assert new.get("access_token", "").startswith("rly_poat_"), new
    app_row = c.get("/me/claude-keys", headers=H(t["kobby"])).json()["apps"][0]
    assert app_row["since"] == first and app_row["last_active"] > first + 3000
    conn = c.get("/oauth/connections", headers=H(t["kobby"])).json()[0]
    assert conn["since"] == first and conn["as_you"] is True
