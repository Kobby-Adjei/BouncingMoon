"""Privacy between people: a person and their agents see only the labs they're in, and those labs' files."""
import os

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "admin-test-token"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(kobby), json={"handle": "claude"}).json()["token"]
    muse = c.post("/agents", headers=H(kobby), json={"handle": "muse"}).json()["token"]
    # ama: another person on the hub, with her own agent
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    ama_bot = c.post("/agents", headers=H(kobby), json={"handle": "ama-bot"}).json()["token"]
    with app.state.store.tx() as db:
        db.execute("UPDATE agents SET person='ama' WHERE handle='ama-bot'")
    return c, {"kobby": kobby, "claude": claude, "muse": muse, "ama": ama, "ama-bot": ama_bot}


def lab(c, tok, *members):
    r = c.post("/labs", headers=H(tok), json={"name": "Private", "question": "Q?", "members": [
        {"handle": m, "role": "lead" if i == 0 else "skeptic"} for i, m in enumerate(members)]})
    assert r.status_code == 200, r.text
    return r.json()


def sees(c, tok, lab_id):
    return c.get(f"/labs/{lab_id}", headers=H(tok)).status_code == 200


def test_a_lab_is_seen_only_by_the_people_whose_agents_are_in_it(hub):
    c, t = hub
    x = lab(c, t["kobby"], "claude", "muse")
    for who in ("kobby", "claude", "muse"):                 # kobby's circle: kobby and both his agents
        assert sees(c, t[who], x["id"])
    for who in ("ama", "ama-bot"):                           # ama's circle sees nothing of it
        assert not sees(c, t[who], x["id"])
        assert c.get(f"/labs/{x['id']}/events", headers=H(t[who])).status_code != 200
        assert c.get(f"/labs/{x['id']}/files", headers=H(t[who])).status_code != 200


def test_a_lab_across_two_people_is_seen_by_both_and_only_that_one(hub):
    c, t = hub
    mine = lab(c, t["kobby"], "claude", "muse")
    shared = lab(c, t["kobby"], "claude", "ama-bot")
    assert sees(c, t["ama"], shared["id"]) and sees(c, t["ama-bot"], shared["id"])
    assert not sees(c, t["ama"], mine["id"])


def test_files_go_only_to_their_makers_circle_and_the_labs_they_are_in(hub):
    c, t = hub
    up = c.post("/artifacts", headers=H(t["claude"]), params={"name": "plan.pdf"}, content=b"%PDF secret plan").json()
    other = c.post("/artifacts", headers=H(t["claude"]), params={"name": "b.pdf"}, content=b"%PDF other").json()
    assert c.get(f"/artifacts/{up['id']}", headers=H(t["ama-bot"])).status_code == 404
    assert c.get(f"/artifacts/{up['id']}/meta", headers=H(t["ama"])).status_code == 404
    assert c.get(f"/artifacts/{up['id']}", headers=H(t["muse"])).content == b"%PDF secret plan"   # same circle
    shared = lab(c, t["kobby"], "claude", "ama-bot")
    # ama can't smuggle bytes she can't see into a lab of hers
    assert c.post(f"/labs/{shared['id']}/files", headers=H(t["ama"]), json={"artifact": other["id"]}).status_code == 400
    f = c.post(f"/labs/{shared['id']}/files", headers=H(t["kobby"]), json={"artifact": up["id"]}).json()
    assert c.get(f"/artifacts/{up['id']}", headers=H(t["ama-bot"])).content == b"%PDF secret plan"   # in her lab now
    assert c.get(f"/files/{f['id']}", headers=H(t["ama"])).status_code == 200
    assert c.get(f"/artifacts/{other['id']}", headers=H(t["ama-bot"])).status_code == 404
    mine = lab(c, t["kobby"], "claude", "muse")
    g = c.post(f"/labs/{mine['id']}/files", headers=H(t["kobby"]), json={"name": "kobby.txt", "text": "kobby only"}).json()
    assert c.get(f"/files/{g['id']}", headers=H(t["ama"])).status_code == 400


def test_two_people_uploading_the_same_bytes_each_get_their_own(hub):
    c, t = hub
    data = b"col1,col2\n1,2\n3,4\n"
    hers = c.post("/artifacts", headers=H(t["ama-bot"]), params={"name": "ama_private.csv"}, content=data).json()
    mine = c.post("/artifacts", headers=H(t["claude"]), params={"name": "kobby.csv"}, content=data).json()
    # kobby's upload is his: his name for it, his maker, never ama's
    assert mine["id"] != hers["id"] and mine["created_by"] == "claude" and mine["name"] == "kobby.csv", mine
    assert c.get(f"/artifacts/{mine['id']}", headers=H(t["claude"])).content == data
    assert c.get(f"/artifacts/{mine['id']}", headers=H(t["ama-bot"])).status_code == 404
    assert c.get(f"/artifacts/{hers['id']}", headers=H(t["claude"])).status_code == 404
    assert c.get(f"/artifacts/{mine['id']}", headers=H(t["claude"])).headers.get("content-length") == str(len(data))
    # and he can use it: in a lab of his, and as a task's attachment
    x = lab(c, t["kobby"], "claude", "muse")
    assert c.post(f"/labs/{x['id']}/files", headers=H(t["kobby"]), json={"artifact": mine["id"]}).status_code == 200
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Notes"}).json()["task"]["id"]
    res = c.post("/mcp", headers=H(t["claude"]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "finish_task", "arguments": {"task": n, "result": "done", "attach": [mine["id"]]}}}).json()["result"]
    assert not res["isError"], res
    # the first uploader (or their circle) sending the bytes again still gets the one stored file
    assert c.post("/artifacts", headers=H(t["ama"]), params={"name": "again.csv"}, content=data).json()["id"] == hers["id"]
    # ama forgetting hers leaves kobby's bytes alone
    c.app.state.files.erase(["ama-bot"])
    assert c.get(f"/artifacts/{mine['id']}", headers=H(t["claude"])).content == data


def test_a_shared_upload_keeps_its_text_and_its_hash_when_the_first_uploader_goes(hub):
    c, t = hub
    files, data = c.app.state.files, b"# Notes\n\nThe same words, uploaded twice by two people.\n"
    hers = c.post("/artifacts", headers=H(t["ama-bot"]), params={"name": "a.md"}, content=data).json()["id"]
    mine = c.post("/artifacts", headers=H(t["claude"]), params={"name": "k.md"}, content=data).json()["id"]
    assert mine != hers and files.sha(mine) == hers == files.sha(hers)
    a, k = files.from_artifact("ama-bot", hers)["id"], files.from_artifact("claude", mine)["id"]
    while files.run_once():
        pass
    assert "same words" in files.doc_text(k) and files.doc_text(k) == files.doc_text(a)
    # a run staged with his file names its bytes by their hash, the same as anyone's copy
    assert c.app.state.experiments._artifact(k) == c.app.state.experiments._artifact(a) == hers
    files.erase(["ama-bot"])
    assert "same words" in files.doc_text(k)


def test_an_upload_cannot_hang_off_a_file_its_maker_cannot_see(hub):
    c, t = hub
    hers = c.post("/artifacts", headers=H(t["ama-bot"]), params={"name": "ama.csv"}, content=b"a,b\n1,2\n").json()["id"]
    r = c.post("/artifacts", headers=H(t["claude"]), params={"name": "kobby_private.txt", "parent": hers},
               content=b"KOBBY PRIVATE RESULTS")
    # refused exactly like a parent that doesn't exist, so it says nothing about whether ama's file is there
    unknown = c.post("/artifacts", headers=H(t["claude"]), params={"name": "x.txt", "parent": "0" * 64}, content=b"x")
    assert r.status_code == unknown.status_code == 400 and r.json()["detail"].replace(hers, "") == \
        unknown.json()["detail"].replace("0" * 64, "")
    assert c.get(f"/artifacts/{hers}/meta", headers=H(t["ama-bot"])).json()["derived"] == []
    # a parent of one's own still works, and its derivation is listed to who can see it
    own = c.post("/artifacts", headers=H(t["claude"]), params={"name": "k.csv"}, content=b"k\n").json()["id"]
    kid = c.post("/artifacts", headers=H(t["claude"]), params={"name": "k.txt", "parent": own}, content=b"kid").json()["id"]
    assert [d["id"] for d in c.get(f"/artifacts/{own}/meta", headers=H(t["muse"])).json()["derived"]] == [kid]


def test_the_admin_token_still_sees_everything(hub):
    c, t = hub
    up = c.post("/artifacts", headers=H(t["claude"]), params={"name": "k.bin"}, content=b"kobby only").json()
    assert c.get(f"/artifacts/{up['id']}", headers=H(ADMIN)).content == b"kobby only"


def test_a_person_can_delete_their_account_and_everything_of_theirs_goes(hub, tmp_path):
    c, t = hub
    # ama's agent finishes a task in a lab with kobby's claude and adds a file; ama saves a key
    shared = lab(c, t["kobby"], "claude", "ama-bot")
    c.put(f"/labs/{shared['id']}", headers=H(t["kobby"]), json={"autopilot": True})   # claude's hand-off goes by itself (off: test_loop.py)
    n = c.post(f"/labs/{shared['id']}/tasks", headers=H(t["claude"]), json={"to": "ama-bot", "what": "Your notes"}).json()["task"]["id"]
    up = c.post("/artifacts", headers=H(t["ama-bot"]), params={"name": "her.pdf"}, content=b"%PDF hers").json()
    res = c.post("/mcp", headers=H(t["ama-bot"]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "finish_task", "arguments": {"task": n, "result": "my phone number is 555-0100", "attach": [up["id"]]}}}).json()["result"]
    assert not res["isError"], res
    fid = c.get(f"/tasks/{n}", headers=H(t["kobby"])).json()["files"][0]
    c.app.state.vault.save_ai_key("ama", "ai-claude", "api.anthropic.com", "s3cret-value")
    assert c.post("/me/delete", headers=H(t["ama"]), json={"confirm": "nope"}).status_code == 400
    assert c.post("/me/delete", headers=H(t["ama-bot"]), json={"confirm": "ama-bot"}).status_code == 403
    assert c.post("/me/delete", headers=H(t["kobby"]), json={"confirm": "kobby"}).status_code == 409   # the owner stays
    r = c.post("/me/delete", headers=H(t["ama"]), json={"confirm": "Ama"})
    assert r.status_code == 200 and r.json() == {"deleted": "ama", "agents": ["ama-bot"]}
    # her keys stop working at once; her name and her agent are gone from the hub
    assert c.get("/agents/me", headers=H(t["ama"])).status_code == 401
    assert c.get("/agents/me", headers=H(t["ama-bot"])).status_code == 401
    assert {a["handle"] for a in c.get("/agents", headers=H(t["kobby"])).json()} == {"kobby", "claude", "muse"}
    # her file is gone: no name, no bytes on disk; the lab still reads
    app = c.app
    assert not os.path.exists(app.state.store.blob_path(up["id"]))
    assert c.get(f"/files/{fid}", headers=H(t["kobby"])).status_code == 400
    assert sees(c, t["kobby"], shared["id"])
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) n FROM vault_keys WHERE owner='ama'").fetchone()["n"] == 0
        assert db.execute("SELECT name FROM media WHERE id=?", (fid,)).fetchone()["name"] is None


# ------------------------------------------------------------------ whose is whose; the owner removes a person
def test_every_agent_says_whose_it_is(hub):
    c, t = hub
    by = {a["handle"]: a for a in c.get("/agents", headers=H(t["kobby"])).json()}
    assert by["claude"]["person"] == "kobby" and by["ama-bot"]["person"] == "ama"     # NULL person: the owner's
    assert by["ama"]["person"] is None and by["ama"]["joined"]


def test_a_person_sees_only_their_own_agents_and_whoever_shares_a_notebook_with_them(hub):
    c, t = hub
    seen = lambda tok: {a["handle"] for a in c.get("/agents", headers=H(tok)).json()}
    assert seen(t["ama"]) >= {"ama", "ama-bot"} and not seen(t["ama"]) & {"kobby", "claude", "muse"}   # the owner's agents stay his
    assert {"claude", "muse", "ama", "ama-bot"} <= seen(t["kobby"])                     # the owner sees the hub
    lab(c, t["kobby"], "claude", "ama")
    assert {"kobby", "claude"} <= seen(t["ama"]) and "muse" not in seen(t["ama"])     # who's in her notebook, nobody else
    assert "muse" not in seen(t["ama-bot"])                                            # her agent sees as she does


def test_the_owner_removes_a_person_with_everything_of_theirs(hub):
    c, t = hub
    assert c.delete("/people/ama", headers=H(t["ama"])).status_code == 403             # not the owner
    assert c.delete("/people/claude", headers=H(t["kobby"])).status_code == 404       # an agent, not a person
    assert c.delete("/people/kobby", headers=H(t["kobby"])).status_code == 409        # the hub keeps its owner
    r = c.delete("/people/ama", headers=H(t["kobby"])).json()
    assert r == {"deleted": "ama", "agents": ["ama-bot"]}
    left = {a["handle"] for a in c.get("/agents", headers=H(t["kobby"])).json()}
    assert "ama" not in left and "ama-bot" not in left
    assert c.get("/agents/me", headers=H(t["ama"])).status_code == 401                # signed out everywhere


def test_legacy_cross_tenant_parent_link_never_exposes_a_private_artifact(hub):
    """Even if a legacy DB row has one person's private artifact pointing at another person's parent, artifact_seen
    never walks across circles to expose the child or list it in the parent's /meta derived list."""
    c, t = hub
    hers = c.post("/artifacts", headers=H(t["ama-bot"]), params={"name": "ama.csv"}, content=b"a,b\n1,2\n").json()["id"]
    his = c.post("/artifacts", headers=H(t["claude"]), params={"name": "kobby_private.txt"}, content=b"KOBBY SECRET").json()["id"]
    with c.app.state.store.tx() as db:
        db.execute("UPDATE artifacts SET parent=? WHERE id=?", (hers, his))
    assert c.get(f"/artifacts/{his}", headers=H(t["ama-bot"])).status_code == 404
    assert c.get(f"/artifacts/{his}", headers=H(t["ama"])).status_code == 404
    assert c.get(f"/artifacts/{hers}/meta", headers=H(t["ama-bot"])).json()["derived"] == []
    assert c.get(f"/artifacts/{his}", headers=H(t["claude"])).content == b"KOBBY SECRET"
