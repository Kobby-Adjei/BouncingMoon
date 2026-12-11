"""Many keys per provider: a person keeps several keys of one company (and several model servers), in their own order.
What used one key uses the first; an agent on an own server is pinned to its server; nothing switches keys on its own.
Keys saved before (one per provider, named by its kind) open unchanged after the upgrade."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_own_model import KEY, URL, add_server, dns, server  # noqa: F401  (fixtures)

URL2 = "https://llm2.example.org/v1"


def group(c, tok, gid):
    return next(g for g in c.get("/me/keys", headers=H(tok)).json()["groups"] if g["id"] == gid)


# ---------------------------------------------------------------- the upgrade: keys saved before still open
OLD_SCHEMA = """CREATE TABLE vault_keys(
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, hosts TEXT NOT NULL, place TEXT NOT NULL,
  field TEXT, sealed BLOB NOT NULL, hint TEXT, ask TEXT NOT NULL, agents TEXT NOT NULL DEFAULT '[]',
  created REAL NOT NULL, updated REAL, last_used REAL, checked REAL, problem TEXT, UNIQUE(owner, name))"""
OLD_COLS = "id,owner,name,hosts,place,field,sealed,hint,ask,agents,created,updated,last_used,checked,problem"


def test_keys_saved_on_the_old_schema_open_after_two_starts(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_BACKUPS", "0")
    saved = {("kobby", "ai-claude"): "sk-ant-old-secret-1234", ("kobby", "ai-own"): '{"url": "https://x.example.org/v1", "key": "k-12345678"}',
             ("kobby", "cloud-modal"): "ak-1:as-2", ("kobby", "data-freesound"): "fs-old-key-5678",
             ("ada", "ai-openai"): "sk-openai-ada-0001"}
    app = create_app(data_dir=str(tmp_path), admin_token="adm")
    for (owner, name), secret in saved.items():
        app.state.vault.save_ai_key(owner, name, "h.example.org", secret)
    app.state.vault.mark("kobby", "ai-claude", "Anthropic said 401: bad key.")
    # put the table back as the hub before this change kept it: no kind, label, rank, fault, rest_until or backup
    db = str(tmp_path / "relay.db")
    con = sqlite3.connect(db)
    con.executescript(f"""DROP INDEX IF EXISTS vault_keys_kind;
        ALTER TABLE vault_keys RENAME TO vk_new; {OLD_SCHEMA};
        INSERT INTO vault_keys({OLD_COLS}) SELECT {OLD_COLS} FROM vk_new; DROP TABLE vk_new;""")
    con.commit()
    assert "kind" not in {r[1] for r in con.execute("PRAGMA table_info(vault_keys)")}
    con.close()

    for _ in range(2):                                  # the migration runs on every start and changes nothing the second time
        app = create_app(data_dir=str(tmp_path), admin_token="adm")
        v = app.state.vault
        for (owner, name), secret in saved.items():
            assert v.ai_key(owner, name) == secret
            pool = v.pool(owner, name)
            assert [k["key"] for k in pool] == [name] and pool[0]["kind"] == name and pool[0]["backup"] is True
        assert v.pool("kobby", "ai-claude")[0]["problem"] == "Anthropic said 401: bad key."
        assert v.kinds("kobby") == {"ai-claude", "ai-own", "cloud-modal", "data-freesound"}
    # one more key of a kind saved before goes after it, and the old one stays first
    v.add("kobby", "ai-claude", "api.anthropic.com", "sk-ant-second-key-9999")
    assert v.ai_key("kobby", "ai-claude") == "sk-ant-old-secret-1234"
    assert [k["key"].split("~")[0] for k in v.pool("kobby", "ai-claude")] == ["ai-claude", "ai-claude"]
    c = TestClient(app)
    tok = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    g = group(c, tok, "claude")
    assert [k["last4"] for k in g["keys"]] == ["1234", "9999"] and g["keys"][0]["state"] == "bad" and g["keys"][0]["fault"] == "auth"


# ---------------------------------------------------------------- one provider, several keys
def test_add_replace_rename_reorder_remove_and_a_copy_refused(lab):
    c, app, kobby = lab
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-first-key-0001"}).json()["saved"]
    r = c.post("/me/keys/claude/add", headers=H(kobby), json={"key": "sk-ant-second-key-0002", "label": "Lab grant"})
    assert r.status_code == 200, r.text
    second = r.json()["added"]
    assert second.startswith("ai-claude~") and len(second) == len("ai-claude~") + 6
    g = group(c, kobby, "claude")
    assert g["kind"] == "ai-claude" and g["section"] == "ai"
    assert [(k["last4"], k["label"], k["state"]) for k in g["keys"]] == [("0001", None, "ok"), ("0002", "Lab grant", "ok")]
    first = g["keys"][0]["key"]
    assert app.state.vault.ai_key("kobby", "ai-claude") == "sk-ant-first-key-0001"

    # the same key again, in any way in: refused, saying which one it is
    for how in (lambda: c.post("/me/keys/claude/add", headers=H(kobby), json={"key": "sk-ant-second-key-0002"}),
                lambda: c.put(f"/me/keys/claude/{first}", headers=H(kobby), json={"key": "sk-ant-second-key-0002"})):
        x = how()
        assert x.status_code == 400 and x.json()["detail"] == "You already have this as 'Lab grant'." and "sk-ant" not in x.text
    # the company refuses a bad key before it's saved
    bad = c.post("/me/keys/claude/add", headers=H(kobby), json={"key": "sk-bad-key-000"})
    assert bad.status_code == 400 and len(group(c, kobby, "claude")["keys"]) == 2

    # replace: a new secret, same name, label and place
    assert c.put(f"/me/keys/claude/{second}", headers=H(kobby), json={"key": "sk-ant-third-key-0003"}).status_code == 200
    g = group(c, kobby, "claude")
    assert [(k["key"], k["last4"], k["label"]) for k in g["keys"]] == [(first, "0001", None), (second, "0003", "Lab grant")]

    # rename and backup
    assert c.patch(f"/me/keys/claude/{second}", headers=H(kobby), json={"label": "Grant", "backup": False}).status_code == 200
    k2 = group(c, kobby, "claude")["keys"][1]
    assert k2["label"] == "Grant" and k2["backup"] is False
    assert c.patch(f"/me/keys/claude/{second}", headers=H(kobby), json={"label": "x" * 61}).status_code == 422

    # reorder: every key once; the first is what agents use
    assert c.put("/me/keys/claude/order", headers=H(kobby), json={"keys": [second]}).status_code == 400
    assert c.put("/me/keys/claude/order", headers=H(kobby), json={"keys": [second, first]}).status_code == 200
    assert [k["key"] for k in group(c, kobby, "claude")["keys"]] == [second, first]
    assert app.state.vault.ai_key("kobby", "ai-claude") == "sk-ant-third-key-0003"
    assert next(k for k in c.get("/me/keys", headers=H(kobby)).json()["keys"] if k["id"] == "claude")["last4"] == "0003"

    # test one key; a key of another person or kind isn't reachable by name
    assert c.post(f"/me/keys/claude/{first}/test", headers=H(kobby)).status_code == 200
    assert c.post(f"/me/keys/openai/{first}/test", headers=H(kobby)).status_code == 400
    ada = c.post("/owner", headers=H("ho-admin"), json={"handle": "ada"}).json()["token"]
    assert c.delete(f"/me/keys/claude/{first}?sure=true", headers=H(ada)).status_code == 400

    # an agent on Claude uses the first key; removing the first with another left stops nothing
    SCRIPT["claude"] = [{"text": "ok"}]
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"}).status_code == 200
    g = group(c, kobby, "claude")
    assert g["keys"][0]["used_by"] == ["claude"] and g["keys"][1]["used_by"] == []
    out = c.delete(f"/me/keys/claude/{second}", headers=H(kobby))
    assert out.status_code == 200 and out.json() == {"removed": True, "stops": []}
    assert [k["key"] for k in group(c, kobby, "claude")["keys"]] == [first]
    # the last one: in use, so it asks first
    assert c.delete(f"/me/keys/claude/{first}", headers=H(kobby)).status_code == 409
    assert c.delete(f"/me/keys/claude/{first}?sure=true", headers=H(kobby)).json()["removed"]
    assert group(c, kobby, "claude")["keys"] == []


def test_a_refused_first_key_never_hands_its_work_to_the_next(lab):
    """No switching on its own: the person is asked first (a later change). Until then the agent shows the problem."""
    c, app, kobby = lab
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-first-key-0001"})
    c.post("/me/keys/claude/add", headers=H(kobby), json={"key": "sk-ant-second-key-0002"})
    SCRIPT["claude"] = [{"text": "ok"}]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    app.state.vault.mark("kobby", "ai-claude", "Anthropic said 401: invalid x-api-key.")
    ag = next(a for a in c.get("/agents", headers=H(kobby)).json() if a["handle"] == "claude")
    assert ag["hosted"]["state"] == "key_problem"
    assert app.state.vault.ai_key("kobby", "ai-claude") == "sk-ant-first-key-0001"
    g = group(c, kobby, "claude")
    assert [k["state"] for k in g["keys"]] == ["bad", "ok"]
    app.state.vault.mark("kobby", "ai-claude", "Anthropic said 429: rate limit reached.")
    assert group(c, kobby, "claude")["keys"][0]["state"] == "rest" and group(c, kobby, "claude")["keys"][0]["fault"] == "rate"


def test_twenty_of_a_kind_at_most(lab):
    c, app, kobby = lab
    for i in range(20):
        assert c.post("/me/keys/claude/add", headers=H(kobby), json={"key": f"sk-ant-many-keys-{i:04d}"}).status_code == 200
    r = c.post("/me/keys/claude/add", headers=H(kobby), json={"key": "sk-ant-many-keys-9999"})
    assert r.status_code == 400 and "20" in r.json()["detail"]


# ---------------------------------------------------------------- several model servers, each agent on its own
def test_two_servers_each_agent_runs_on_the_one_it_was_given(lab, server, dns):
    c, app, kobby = lab
    dns[0]["llm2.example.org"] = dns[0]["llm.example.org"]
    one = add_server(c, kobby).json()["server"]
    r = c.post("/me/keys/own/add", headers=H(kobby), json={"url": URL2, "key": KEY, "label": "Big box"})
    assert r.status_code == 200, r.text
    two = r.json()["added"]
    assert two.startswith("ai-own~")
    g = group(c, kobby, "own")
    assert g["section"] == "servers" and [(k["host"], k["label"]) for k in g["keys"]] == [("llm.example.org", None), ("llm2.example.org", "Big box")]
    # the same address and key again: refused
    assert c.post("/me/keys/own/add", headers=H(kobby), json={"url": URL2, "key": KEY}).json()["detail"] == "You already have this as 'Big box'."

    servers = {p["id"]: p for p in c.get("/hosted/providers", headers=H(kobby)).json()}["own"]["servers"]
    assert [s["id"] for s in servers] == [one, two]
    server.seen.clear()
    assert [m["id"] for m in c.get(f"/hosted/models?provider=own&server={two}", headers=H(kobby)).json()] == ["qwen3-32b", "llama-3.3-70b"]
    assert server.seen[-1]["host"] == "llm2.example.org"

    # with two servers, a new agent says which; a server that isn't theirs is refused
    no = c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b"})
    assert no.status_code == 400 and "server" in no.json()["detail"]
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b",
                                                            "server": "ai-own~nope00"}).status_code == 400
    for name, srv in (("qwen", one), ("llama", two)):
        a = c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": name, "model": "qwen3-32b", "server": srv})
        assert a.status_code == 200, a.text
    ags = {x["handle"]: x["hosted"] for x in c.get("/agents", headers=H(kobby)).json() if x.get("hosted")}
    assert (ags["qwen"]["server"], ags["qwen"]["host"]) == (one, "llm.example.org")
    assert (ags["llama"]["server"], ags["llama"]["host"]) == (two, "llm2.example.org")
    g = group(c, kobby, "own")
    assert [k["used_by"] for k in g["keys"]] == [["qwen"], ["llama"]]

    # each runs its task on its own server
    labx = c.post("/labs", headers=H(kobby), json={"name": "Open", "question": "Q?", "members": [
        {"handle": "qwen", "role": "lead"}, {"handle": "llama", "role": "researcher"}]}).json()
    for name, host in (("qwen", "llm.example.org"), ("llama", "llm2.example.org")):
        server.seen.clear()
        server.turns = [{"finish": f"{name} done."}]
        n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": name, "what": "Find papers."}).json()["task"]["id"]
        assert until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
        chat = [s for s in server.seen if s["path"] == "/v1/chat/completions"]
        assert chat and {s["host"] for s in chat} == {host}, (name, chat)

    # reordering servers moves no pinned agent
    assert c.put("/me/keys/own/order", headers=H(kobby), json={"keys": [two, one]}).status_code == 200
    ags = {x["handle"]: x["hosted"] for x in c.get("/agents", headers=H(kobby)).json() if x.get("hosted")}
    assert ags["qwen"]["server"] == one and ags["llama"]["server"] == two
    # removing a server says which agent stops: only the one on it
    gone = c.delete(f"/me/keys/own/{two}", headers=H(kobby))
    assert gone.status_code == 409 and gone.json()["stops"] == ["llama can't work until you add your own model server again."]
    # a refusal from one server is pinned on that server alone
    app.state.hosted._problem("kobby", "own", "Your server said 401.", cfg={"provider": "own", "server": two})
    assert [k["state"] for k in group(c, kobby, "own")["keys"]] == ["bad", "ok"]


def test_with_one_server_an_agent_needs_no_server_named(lab, server):
    c, app, kobby = lab
    one = add_server(c, kobby).json()["server"]
    a = c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b"})
    assert a.status_code == 200, a.text
    ag = next(x for x in c.get("/agents", headers=H(kobby)).json() if x["handle"] == "qwen")["hosted"]
    assert ag["server"] == one and ag["state"] == "ready"
    # replacing the server through the old route keeps its name, so the agent stays on it
    assert add_server(c, kobby, URL + "/").json()["server"] == one


def test_an_own_agent_made_before_pinning_stays_on_its_old_server(lab, server, dns):
    """An agent saved before servers were pinned has no server in its config: it keeps the server it always used,
    even after another is added and moved first."""
    c, app, kobby = lab
    dns[0]["llm2.example.org"] = dns[0]["llm.example.org"]
    assert add_server(c, kobby).json()["server"] == "ai-own"
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "own", "name": "qwen", "model": "qwen3-32b"}).status_code == 200
    with app.state.store.tx() as cx:                 # as the hub kept it before: no "server"
        cfg = __import__("json").loads(cx.execute("SELECT hosted FROM agents WHERE handle='qwen'").fetchone()["hosted"])
        cfg.pop("server")
        cx.execute("UPDATE agents SET hosted=? WHERE handle='qwen'", (__import__("json").dumps(cfg),))
    two = c.post("/me/keys/own/add", headers=H(kobby), json={"url": URL2, "key": KEY}).json()["added"]
    assert c.put("/me/keys/own/order", headers=H(kobby), json={"keys": [two, "ai-own"]}).status_code == 200

    ag = next(x for x in c.get("/agents", headers=H(kobby)).json() if x["handle"] == "qwen")["hosted"]
    assert (ag["server"], ag["host"]) == ("ai-own", "llm.example.org")
    assert [k["used_by"] for k in group(c, kobby, "own")["keys"]] == [[], ["qwen"]]
    server.seen.clear()
    assert c.get("/hosted/models?provider=own", headers=H(kobby)).status_code == 200
    assert server.seen[-1]["host"] == "llm.example.org"
    labx = c.post("/labs", headers=H(kobby), json={"name": "Open", "question": "Q?", "members": [{"handle": "qwen", "role": "lead"}]}).json()
    server.seen.clear()
    server.turns = [{"finish": "done."}]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "qwen", "what": "Find papers."}).json()["task"]["id"]
    assert until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
    assert {s["host"] for s in server.seen if s["path"] == "/v1/chat/completions"} == {"llm.example.org"}

    # someone else looking at the agent never sees the person's server
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM agents WHERE handle='qwen'").fetchone()
        theirs = app.state.hosted.public(cx, row, "ada")
        mine = app.state.hosted.public(cx, row, "kobby")
    assert theirs["host"] is None and theirs["server"] is None and theirs["state"] == "ready"
    assert mine["host"] == "llm.example.org"


def test_saving_a_token_kept_further_down_says_so(lab):
    c, app, kobby = lab
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-first-1", "token_secret": "as-first-1"}).status_code == 200
    assert c.post("/me/keys/modal/add", headers=H(kobby), json={"token_id": "ak-second-2", "token_secret": "as-second-2"}).status_code == 200
    r = c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-second-2", "token_secret": "as-second-2"})
    assert r.status_code == 400 and r.json()["detail"].startswith("You already have this as") and "as-second-2" not in r.text
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-first-key-0001"})
    c.post("/me/keys/claude/add", headers=H(kobby), json={"key": "sk-ant-second-key-0002"})
    r = c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-second-key-0002"})
    assert r.status_code == 400 and r.json()["detail"] == "You already have this as '…0002'."


def test_each_agent_can_run_on_its_own_key_all_at_once(lab):
    """Two Anthropic keys: one agent on each, both working. An agent given no key runs on the first; the person moves
    an agent to another key, or back to the first, and its next task uses it. A key that isn't theirs is refused."""
    c, app, kobby = lab
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-first-key-0001"})
    second = c.post("/me/keys/claude/add", headers=H(kobby), json={"key": "sk-ant-second-key-0002", "label": "Personal"}).json()["added"]
    SCRIPT["claude"] = [{"text": "", "calls": [("f1", "finish_task", {"result": "done on my key"})]}]
    SCRIPT["c2"] = [{"text": "", "calls": [("f1", "finish_task", {"result": "done on my key"})]}]
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"}).status_code == 200
    a2 = c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "c2", "key": second})
    assert a2.status_code == 200 and a2.json()["key"] == second, a2.text
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "c3", "key": "ai-claude~nope00"}).status_code == 400

    ags = {a["handle"]: a["hosted"] for a in c.get("/agents", headers=H(kobby)).json() if a.get("hosted")}
    assert ags["claude"]["on_key"] == "ai-claude" and not ags["claude"]["pinned"]
    assert ags["c2"]["on_key"] == second and ags["c2"]["on_label"] == "Personal" and ags["c2"]["pinned"]
    g = group(c, kobby, "claude")
    assert g["keys"][0]["used_by"] == ["claude"] and g["keys"][1]["used_by"] == ["c2"]

    # both run, each on its own key
    lab_ = c.post("/labs", headers=H(kobby), json={"name": "Two keys", "question": "Q?", "method": "ready_standard",
                                                   "members": [{"handle": "claude", "role": "lead"}, {"handle": "c2", "role": "researcher"}]}).json()
    assert "id" in lab_, lab_
    for who in ("claude", "c2"):
        r = c.post(f"/labs/{lab_['id']}/tasks", headers=H(kobby), json={"to": who, "what": "Say hi."}).json()
        assert "task" in r and "id" in r["task"], (lab_, r)
        n = r["task"]["id"]
        until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done" or None)
    assert SEEN["claude"]["key"] == "sk-ant-first-key-0001" and SEEN["c2"]["key"] == "sk-ant-second-key-0002"

    # moved to the second key, then back to the first; someone else's agent can't be moved
    assert c.put("/hosted/agents/claude/key", headers=H(kobby), json={"key": second}).json() == {"handle": "claude", "key": second}
    assert group(c, kobby, "claude")["keys"][1]["used_by"] == ["c2", "claude"]
    assert c.put("/hosted/agents/claude/key", headers=H(kobby), json={"key": None}).json() == {"handle": "claude", "key": None}
    assert group(c, kobby, "claude")["keys"][0]["used_by"] == ["claude"]
    assert c.put("/hosted/agents/claude/key", headers=H(kobby), json={"key": "ai-openai"}).status_code == 400

    # its key removed: the agent has no key; it never moves to another on its own
    assert c.delete(f"/me/keys/claude/{second}?sure=true", headers=H(kobby)).status_code == 200
    ags = {a["handle"]: a["hosted"] for a in c.get("/agents", headers=H(kobby)).json() if a.get("hosted")}
    assert ags["c2"]["state"] == "no_key" and ags["claude"]["state"] == "ready"


def test_each_notebook_can_run_on_its_own_modal_key(lab):
    """Two Modal keys: a notebook set to the second runs there while the rest use the first. Cleared, it's back on the
    first; a key that isn't the head's is refused; its key removed, it runs on none rather than another account."""
    c, app, kobby = lab
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-first-1", "token_secret": "as-first-1"}).status_code == 200
    second = c.post("/me/keys/modal/add", headers=H(kobby), json={"token_id": "ak-second-2", "token_secret": "as-second-2"}).json()["added"]
    lx = c.post("/labs", headers=H(kobby), json={"name": "On two", "question": "Q?", "method": "ready_standard"}).json()
    assert c.put(f"/labs/{lx['id']}", headers=H(kobby), json={"runs_on": ["cloud"]}).status_code == 200
    def row():
        with app.state.store.ro() as cx:
            return cx.execute("SELECT * FROM labs WHERE id=?", (lx["id"],)).fetchone()
    tok = lambda: app.state.cloud.token("kobby", row())
    assert tok() == "ak-first-1:as-first-1"

    r = c.put(f"/labs/{lx['id']}", headers=H(kobby), json={"cloud_spec": {"modal_key": second}})
    assert r.status_code == 200, r.text
    assert tok() == "ak-second-2:as-second-2" and app.state.cloud.runs_ready(row())
    g = group(c, kobby, "modal")
    assert g["keys"][0]["uses"]["notebooks"] == [] and g["keys"][1]["uses"]["notebooks"] == ["On two"]
    assert c.put(f"/labs/{lx['id']}", headers=H(kobby), json={"cloud_spec": {"modal_key": "ai-claude"}}).status_code == 400
    assert c.put(f"/labs/{lx['id']}", headers=H(kobby), json={"cloud_spec": {"modal_key": ""}}).status_code == 200
    assert tok() == "ak-first-1:as-first-1"

    assert c.put(f"/labs/{lx['id']}", headers=H(kobby), json={"cloud_spec": {"modal_key": second, "cores": 8}}).status_code == 200
    assert c.delete(f"/me/keys/modal/{second}?sure=true", headers=H(kobby)).status_code == 200
    assert tok() is None and not app.state.cloud.runs_ready(row())
