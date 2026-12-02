"""The keys the hub's runtime uses for a person (AI providers, Modal): stored sealed, never shown, never an agent's."""
import os
import stat
import time

import pytest
from fastapi.testclient import TestClient

from relay import vault as V
from relay.hub import create_app

ADMIN = "admin-test-token"
SECRET = "sk-ant-super-secret-token-1234"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_a_saved_key_is_stored_sealed_and_only_its_owner_has_it(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN)
    c = TestClient(app)
    c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"})
    v = app.state.vault
    out = v.save_ai_key("kobby", "ai-claude", "api.anthropic.com", SECRET)
    assert SECRET not in str(out)
    assert v.ai_key("kobby", "ai-claude") == SECRET and v.ai_key("ama", "ai-claude") is None
    with app.state.store.ro() as db:
        row = db.execute("SELECT * FROM vault_keys").fetchone()
    assert SECRET.encode() not in bytes(row["sealed"]) and row["hint"] == SECRET[-4:]
    with open(os.path.join(str(tmp_path), "relay.db"), "rb") as f:
        assert SECRET.encode() not in f.read()
    v.save_ai_key("kobby", "ai-claude", "api.anthropic.com", "sk-ant-the-new-one-5678")      # saving again replaces it
    assert v.ai_key("kobby", "ai-claude") == "sk-ant-the-new-one-5678"
    with pytest.raises(V.VaultError, match="one line"):
        v.save_ai_key("kobby", "ai-claude", "api.anthropic.com", "two\nlines")
    v.forget("kobby")
    assert v.ai_key("kobby", "ai-claude") is None


def test_no_route_or_tool_hands_out_keys(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(kobby), json={"handle": "claude"}).json()["token"]
    app.state.vault.save_ai_key("kobby", "ai-claude", "api.anthropic.com", SECRET)
    assert c.get("/keys", headers=H(kobby)).status_code == 404
    assert c.get("/approvals", headers=H(kobby)).status_code == 404
    tools = c.post("/mcp", headers=H(claude), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
    assert not {"saved_keys", "call_api"} & {t["name"] for t in tools}
    r = c.post("/mcp", headers=H(claude), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                "params": {"name": "call_api", "arguments": {"key": "ai-claude"}}}).json()
    assert r["error"]["code"] == -32602


def test_a_different_vault_key_cannot_open_saved_keys(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN)
    app.state.vault.save_ai_key("kobby", "ai-claude", "api.anthropic.com", SECRET)
    v2 = V.Vault(app.state.store, time.time, "some-other-secret")
    with app.state.store.ro() as db:
        row = db.execute("SELECT * FROM vault_keys").fetchone()
    with pytest.raises(V.VaultError, match="save it again"):
        v2._open(row)


def test_saved_keys_move_off_the_admin_token_and_survive_changing_it(tmp_path):
    """Before the hub had its own secret, keys were sealed with the admin token. The first start with
    the new code moves them; after that the admin token can change without losing anything."""
    d = str(tmp_path)
    app = create_app(data_dir=d, admin_token="old-admin")
    k = app.state.vault.save_ai_key("kobby", "ai-claude", "api.anthropic.com", SECRET)
    store = app.state.store
    old_vault = V.Vault(store, time.time, "old-admin")           # make the row look like the old code wrote it
    with store.tx() as db:
        db.execute("UPDATE vault_keys SET sealed=? WHERE id=?", (old_vault._seal(k["id"], "kobby", SECRET), k["id"]))
    create_app(data_dir=d, admin_token="old-admin")              # the next start moves it
    app3 = create_app(data_dir=d, admin_token="brand-new-admin")
    assert app3.state.vault.ai_key("kobby", "ai-claude") == SECRET
    assert stat.S_IMODE(os.stat(os.path.join(d, "hub_secret")).st_mode) == 0o600


def test_keys_for_other_websites_saved_before_stay_in_the_database_unread(tmp_path):
    """The hub once kept keys for any website. Those rows are left where they are: nothing reads or serves them."""
    d = str(tmp_path)
    app = create_app(data_dir=d, admin_token=ADMIN)
    v = app.state.vault
    with app.state.store.tx() as db:
        db.execute("INSERT INTO vault_keys(id,owner,name,hosts,place,sealed,ask,agents,created) VALUES (?,?,?,?,?,?,?,?,?)",
                   ("k_old", "kobby", "instagram", '["graph.facebook.com"]', "bearer", v._seal("k_old", "kobby", "IGQV-x"),
                    "changes", "[]", time.time()))
    app2 = create_app(data_dir=d, admin_token=ADMIN)
    with app2.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM vault_keys WHERE name='instagram'").fetchone()[0] == 1
