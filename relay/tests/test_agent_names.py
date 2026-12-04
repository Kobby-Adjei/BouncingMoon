"""Telling agents apart: a name people can change (the handle stays the address), a line on what it's for, a colour,
and what kind of agent each one is, said by the hub so every screen says it the same way."""
import time

import pytest
from fastapi.testclient import TestClient

from relay import hosted as HO
from relay.hub import create_app

ADMIN = "names-admin"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


class FakeChat:
    def __init__(self, *a, **k):
        pass

    @staticmethod
    def check_key(key):
        return None

    @staticmethod
    def models(key):
        return ["gpt-test"]


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={"claude": FakeChat, "openai": FakeChat, "gemini": FakeChat, "grok": FakeChat})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    return c, kobby, ama


def helper(c, person_tok, name, app="claude-code"):
    inv = c.post("/helpers/invite", headers=H(person_tok), json={"name": name, "app": app}).json()
    return c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]


def agent(c, tok, handle):
    return next(a for a in c.get("/agents", headers=H(tok)).json() if a["handle"] == handle)


def test_its_person_or_the_owner_renames_an_agent_and_the_handle_stays(hub):
    c, kobby, ama = hub
    tok = helper(c, ama, "claude-code-mac")
    r = c.put("/agents/claude-code-mac/profile", headers=H(ama), json={"name": "  Reviewer   Claude ", "about": "Reads papers", "color": "plum"})
    assert r.status_code == 200 and r.json() == {"handle": "claude-code-mac", "name": "Reviewer Claude", "about": "Reads papers", "color": "plum"}
    a = agent(c, kobby, "claude-code-mac")
    assert (a["name"], a["about"], a["color"]) == ("Reviewer Claude", "Reads papers", "plum")
    assert c.get("/agents/me", headers=H(tok)).json()["handle"] == "claude-code-mac"          # its address never changes
    # the hub's owner may too; only the fields sent change
    assert c.put("/agents/claude-code-mac/profile", headers=H(kobby), json={"color": ""}).json()["color"] is None
    assert agent(c, ama, "claude-code-mac")["name"] == "Reviewer Claude"
    # an empty name, or its own handle, goes back to the handle
    assert c.put("/agents/claude-code-mac/profile", headers=H(ama), json={"name": "claude-code-mac"}).json()["name"] is None
    assert c.put("/agents/claude-code-mac/profile", headers=H(ama), json={"name": ""}).json()["name"] is None


def test_only_its_person_or_the_owner_and_only_for_an_agent(hub):
    c, kobby, ama = hub
    tok = helper(c, kobby, "codex-mac", "codex")                       # kobby's, not ama's
    assert c.put("/agents/codex-mac/profile", headers=H(ama), json={"name": "Mine now"}).status_code == 403
    assert c.put("/agents/codex-mac/profile", headers=H(tok), json={"name": "Me"}).status_code == 403    # not the agent itself
    assert c.put("/agents/ama/profile", headers=H(ama), json={"name": "Ama B"}).status_code == 404       # a person isn't an agent
    assert c.put("/agents/nobody/profile", headers=H(kobby), json={"name": "x"}).status_code == 404
    assert c.put("/agents/codex-mac/profile", headers=H(kobby), json={}).status_code == 400
    assert c.put("/agents/codex-mac/profile", headers=H(ADMIN), json={"name": "Codex at home"}).status_code == 200


def test_a_name_is_short_and_nobody_elses(hub):
    c, kobby, ama = hub
    helper(c, ama, "claude-code-mac")
    helper(c, ama, "codex-mac", "codex")
    put = lambda h, body: c.put(f"/agents/{h}/profile", headers=H(ama), json=body)
    assert put("codex-mac", {"name": "x" * 41}).status_code == 400
    assert put("codex-mac", {"name": "x" * 40}).status_code == 200
    assert put("codex-mac", {"about": "y" * 201}).status_code == 400
    assert put("codex-mac", {"color": "neon"}).status_code == 400
    assert put("claude-code-mac", {"name": "Reviewer"}).status_code == 200
    r = put("codex-mac", {"name": "REVIEWER"})                        # another's name, in any case
    assert r.status_code == 409 and "claude-code-mac" in r.json()["detail"]
    assert put("codex-mac", {"name": "Claude-Code-Mac"}).status_code == 409   # another's handle
    assert put("codex-mac", {"name": "kobby"}).status_code == 409              # a person's handle
    assert put("claude-code-mac", {"name": "reviewer"}).status_code == 200     # its own name, in another case
    # and a new agent can't take a name someone goes by
    r = c.post("/helpers/invite", headers=H(ama), json={"name": "reviewer", "app": "codex"})
    assert r.status_code == 409


def test_every_agent_says_what_kind_it_is(hub):
    c, kobby, ama = hub
    tok = helper(c, ama, "claude-code-mac")
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-x"}).json()["saved"]
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-runs-here"}).status_code == 200
    inv = c.post("/invites", headers=H(kobby), json={"handle": "claude", "provider": "claude", "hours": 1}).json()
    c.post("/invites/claim", json={"code": inv["code"]})               # connected through its chat app only
    inv = c.post("/invites", headers=H(kobby), json={"handle": "chatty", "hours": 1}).json()
    c.post("/invites/claim", json={"code": inv["code"]})
    k = lambda h: {x: agent(c, kobby, h)[x] for x in ("kind", "kind_label", "works_alone", "name", "about", "color")}
    assert k("kobby") == {"kind": "person", "kind_label": "Person", "works_alone": False, "name": None, "about": None, "color": None}
    assert k("claude-runs-here")["kind_label"] == "Claude Opus 5.5 · runs here" and k("claude-runs-here")["works_alone"] is True
    assert k("claude") == {"kind": "chat_app", "kind_label": "Claude · chat app", "works_alone": False, "name": None, "about": None, "color": None}
    assert k("chatty")["kind_label"] == "Chat app"
    # a helper before it ever listened is still a chat app; listening, it works alone and says where
    assert k("claude-code-mac")["kind"] == "chat_app"
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "machine": "Mac"})
    assert k("claude-code-mac") == {"kind": "helper", "kind_label": "Claude Code · on Mac", "works_alone": True,
                                    "name": None, "about": None, "color": None}
    assert agent(c, kobby, "claude-code-mac")["listener"]["machine"] == "Mac"
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code"})                   # an older helper says nothing
    assert k("claude-code-mac")["kind_label"] == "Claude Code · on Mac"                         # the label it said is kept


def test_a_computers_own_name_never_reaches_the_hub(hub):
    """Only a plain label (Mac, Windows PC, Linux): a host name, from an older or odd client, is dropped."""
    c, kobby, ama = hub
    tok = helper(c, ama, "codex-mac", "codex")
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "machine": "Amas-MacBook-Air.local"})
    a = agent(c, kobby, "codex-mac")
    assert a["listener"]["machine"] is None and a["kind_label"] == "Codex · on a computer"
    assert "Amas" not in str(c.get("/agents", headers=H(kobby)).json())
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "machine": "windows pc"})
    assert agent(c, kobby, "codex-mac")["kind_label"] == "Codex · on Windows PC"


def test_two_helpers_alike_each_say_their_handle(hub):
    """Two of one person's Claude Code helpers, both on a Mac, would read the same: each adds its handle. Another
    person's, or another app's, doesn't count."""
    c, kobby, ama = hub
    for name, app, who in (("cc-home", "claude-code", ama), ("cc-lab", "claude-code", ama), ("codex-mac", "codex", ama), ("cc-kobby", "claude-code", kobby)):
        t = helper(c, who, name, app)
        c.put("/agents/me/listener", headers=H(t), json={"app": app, "machine": "Mac"})
    k = lambda h: agent(c, kobby, h)["kind_label"]
    assert (k("cc-home"), k("cc-lab")) == ("Claude Code · on Mac (cc-home)", "Claude Code · on Mac (cc-lab)")
    assert k("codex-mac") == "Codex · on Mac" and k("cc-kobby") == "Claude Code · on Mac"


def test_the_agents_person_removes_it_and_nobody_else(hub):
    c, kobby, ama = hub
    helper(c, ama, "codex-mac", "codex")
    helper(c, kobby, "claude-code-mac")
    assert c.delete("/agents/claude-code-mac", headers=H(ama)).status_code == 403         # kobby's
    assert c.delete("/agents/kobby", headers=H(ama)).status_code == 403                  # a person
    assert c.delete("/agents/codex-mac", headers=H(ama)).json() == {"removed": "codex-mac", "dropped": [], "moved": []}
    assert c.delete("/agents/claude-code-mac", headers=H(kobby)).status_code == 200      # the owner
    handles = {a["handle"] for a in c.get("/agents", headers=H(kobby)).json()}
    assert "codex-mac" not in handles and "claude-code-mac" not in handles


def test_the_helper_reports_only_the_kind_of_computer(monkeypatch):
    from relay import cli
    sent = {}

    class Hub:
        def put(self, path, body):
            sent[path] = body
    monkeypatch.setattr("socket.gethostname", lambda: "Kwabenas-MacBook-Pro.local")
    monkeypatch.setattr(cli, "HEALTH", {})                 # not checked yet: nothing said about its app
    for platform, label in (("darwin", "Mac"), ("win32", "Windows PC"), ("linux", "Linux")):
        monkeypatch.setattr(cli.sys, "platform", platform)
        cli._report(Hub(), "codex", None)
        assert sent["/agents/me/listener"] == {"app": "codex", "woke": None, "machine": label, "release": cli.HELPER_RELEASE}
    assert "socket" not in open(cli.__file__).read().split("def _computer", 1)[1].split("\ndef ", 1)[0]
