"""What a skeptic's review of the lab redo found, each pinned down: a fetch can't be steered to a private address by
DNS that answers differently the second time, a lab's files only go to the machine its head chose, removed files stay
removed, a lead whose team finished first still wraps up, a stale move never happens, a blind step stays blind in
search, the lab's limit holds every turn, and a task or run shows the exact (older) file it made."""
import http.server
import threading

import pytest
from fastapi.testclient import TestClient

from relay import hosted as HO
from relay import literature as L
from relay.experiments import ExperimentError, ExperimentIn
from relay.hub import create_app
from relay.tests.test_hosted import ADMIN, H, SCRIPT, FakeChat, lab, setup, until  # noqa: F401  (lab is a fixture)


@pytest.fixture
def still(tmp_path):
    """A hub whose agents don't start on their own: the test moves every task itself."""
    SCRIPT.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, caption_threads=False, media_threads=False, hosted_workers=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    labx = setup(c, kobby)                                  # claude, the lead
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "openai", "key": "sk-openai-test-123"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "gpt", "role": "researcher"})
    return c, app, kobby, labx


def test_a_fetch_that_lands_on_a_private_address_is_refused(monkeypatch):
    srv = http.server.HTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(L, "public", lambda host, resolve=None: True)   # the check's lookup said "public"…
        with pytest.raises(L.FetchError, match="private network"):           # …the connection reached 127.0.0.1
            L.get(f"http://127.0.0.1:{srv.server_port}/")
        assert L.get(f"http://127.0.0.1:{srv.server_port}/", allow_private=True)[2]   # a hub allowed to: it reads
    finally:
        srv.shutdown()


def test_lab_files_go_only_to_the_machine_the_head_chose(still):
    c, app, kobby, labx = still
    art = c.post("/artifacts", params={"name": "data.csv", "mime": "text/csv"}, content=b"x\n1\n", headers=H(kobby)).json()["id"]
    mid = c.post("/media", headers=H(kobby), json={"artifact": art}).json()["id"]
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "data", "media": [mid]})
    app.state.media.run_once()
    toks = {}
    for name in ("lab-box", "other-box"):
        code = c.post("/machines/invite", headers=H(kobby), json={"name": name}).json()["code"]
        toks[name] = c.post("/invites/claim", json={"code": code}).json()["token"]
        c.post("/runner/hello", headers=H(toks[name]), json={"os": "Linux"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "lab-box"})
    ex = app.state.experiments
    with pytest.raises(ExperimentError, match="isn't a file shared with you"):   # claude can't send it to another machine
        ex.propose("claude", ExperimentIn(thread=labx["thread"], title="t", code="print(1)", runner="other-box", inputs=[mid]))
    ok = ex.propose("claude", ExperimentIn(thread=labx["thread"], title="t", code="print(1)", inputs=[mid]))
    assert ok["runner"] == "lab-box" and ok["lab_files"]
    other = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "o", "code": "print(1)", "runner": "other-box"}).json()
    assert other["lab_files"] is False
    c.post(f"/experiments/{other['id']}/approve", headers=H(kobby), json={})
    job = c.post("/runner/claim", headers=H(toks["other-box"]), json={}).json()["experiment"]
    assert job["input_files"] == []                                              # nothing of the lab's went there


def test_a_removed_file_stays_removed(still):
    c, app, kobby, labx = still
    v = app.state.media.from_text("kobby", "notes.md", "secret notes")
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "notes", "media": [v["id"]]})
    lab_row = {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}
    assert "isn't ready" in app.state.hosted.call("claude", lab_row, "view_file", {"id": v["id"]})[0]
    app.state.media.revoke("kobby", v["id"])
    for tool in ("view_file", "read_file"):
        with pytest.raises(HO.HostedError, match="was removed"):
            app.state.hosted.call("claude", lab_row, tool, {"id": v["id"]})


def test_a_lead_wraps_up_even_when_its_team_finished_first(still):
    c, app, kobby, labx = still
    hosted, tasks, lid = app.state.hosted, app.state.tasks, labx["id"]
    with app.state.store.tx() as cx:
        k = hosted.kickoff(cx, app.state.labs.row(cx, lid))
        d = tasks.give(cx, "claude", lid, "researcher", "Search.")["task"]["id"]
    tasks.finish("gpt", d, "Found two papers.", [])                    # the team is done while the kickoff is still open
    tasks.finish("claude", k, "Gave the search to gpt.", [])           # now the kickoff ends: the wrap-up must follow
    with app.state.store.ro() as cx:
        wrap = cx.execute("SELECT * FROM lab_tasks WHERE lab=? AND purpose='wrapup'", (lid,)).fetchall()
    assert len(wrap) == 1 and wrap[0]["owner"] == "claude"


def test_a_stale_move_doesnt_happen(still):
    c, app, kobby, labx = still
    me = {"handle": "claude", "role": "agent"}
    assert app.state.labs.move(me, labx["id"], 1, expect=4)["step"] == 0          # asked from a step the lab isn't on
    with app.state.store.tx() as cx:
        app.state.tasks.give(cx, "kobby", labx["id"], "gpt", "Still working.")
    assert app.state.labs.move(me, labx["id"], 1, expect=0)["step"] == 0          # new work came in meanwhile


def test_a_blind_step_stays_blind_in_search(still):
    c, app, kobby, labx = still
    lid, tasks = labx["id"], app.state.tasks
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "claude", "role": "researcher"})
    c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 1})              # Search alone
    with app.state.store.tx() as cx:
        g = tasks.give(cx, "kobby", lid, "gpt", "Search alone.")["task"]["id"]
    tasks.finish("gpt", g, "Zebrafish ordering study shows nothing at 1B.", [])
    lab_row = {"id": lid, "thread": labx["thread"], "head": "kobby"}
    hidden = app.state.hosted.call("claude", lab_row, "search_lab", {"query": "zebrafish ordering"})
    assert "Zebrafish" not in hidden
    c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 2})              # Share: now everyone sees it
    assert "Zebrafish" in app.state.hosted.call("claude", lab_row, "search_lab", {"query": "zebrafish ordering"})


def test_the_labs_limit_holds_every_turn(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"budget": 0.001})
    SCRIPT["claude"] = [{"calls": [("s", "search_lab", {"query": "a"})]}] * 2 + [{"calls": [("f", "finish_task", {"result": "x"})]}]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Go."}).json()["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["status"] == "stuck" and "spending limit ($0.00)" in t["result"]


def test_a_task_shows_the_exact_older_file_it_made(still):
    c, app, kobby, labx = still
    v1 = app.state.media.from_text("kobby", "results.csv", "a\n1\n")
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "v1", "media": [v1["id"]]})
    v2 = app.state.media.from_text("kobby", "results.csv", "a\n2\n")
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "v2", "media": [v2["id"]]})
    latest = c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"]
    assert [f["id"] for f in latest] == [v2["id"]]
    exact = c.get(f"/labs/{labx['id']}/files?ids={v1['id']}", headers=H(kobby)).json()["files"]
    assert [f["id"] for f in exact] == [v1["id"]]
