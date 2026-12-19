"""A person's private note on a cell is theirs alone: saved, edited and deleted by them; not seen by another member, an
agent, a shared page, the notebook read or the activity; capped; kept (but not shown) when they leave the notebook; and
the notebook read stays the same size."""
import io
import json
import sqlite3
import zipfile

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "notes-admin-token-1234567890"
H = lambda t: {"Authorization": f"Bearer {t}"}
CANARY = "PRIVATE-CANARY-7731 my doubts about this run"


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return json.dumps(r.json())


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bot = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    inv = c.post("/invites", headers=H(kob), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Notes", "question": "Does it work?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    c.post(f"/labs/{lab['id']}/members", headers=H(kob), json={"handle": "ama", "role": "researcher"})
    c.post(f"/labs/{lab['id']}/begin", headers=H(kob))
    task = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Read the paper."}).json()["task"]["id"]
    yield c, app, kob, ama, bot, lab, f"t{task}"
    c.close()


def notes(c, tok, lab):
    return c.get(f"/labs/{lab['id']}/cell-notes", headers=H(tok))


def test_a_person_writes_edits_and_deletes_a_note(hub):
    c, app, kob, ama, bot, lab, cell = hub
    url = f"/labs/{lab['id']}/cell-notes/{cell}"
    assert notes(c, kob, lab).json() == {"notes": {}}
    put = c.put(url, headers=H(kob), json={"text": "  Check the second table  ", "kind": "task"})
    assert put.status_code == 200 and put.json()["note"]["text"] == "Check the second table"
    first = put.json()["note"]
    assert notes(c, kob, lab).json()["notes"][cell]["text"] == "Check the second table"
    assert notes(c, kob, lab).headers["cache-control"] == "private, no-store"
    again = c.put(url, headers=H(kob), json={"text": "Check the second table twice"}).json()["note"]
    assert again["created"] == first["created"] and again["updated"] >= first["updated"]
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM cell_notes").fetchone()[0] == 1          # one per person and cell
    # clearing the words deletes it
    assert c.put(url, headers=H(kob), json={"text": "   "}).json()["note"] is None
    assert notes(c, kob, lab).json() == {"notes": {}}
    c.put(url, headers=H(kob), json={"text": "again"})
    assert c.delete(url, headers=H(kob)).json()["note"] is None
    assert notes(c, kob, lab).json() == {"notes": {}}


def test_the_length_and_count_are_capped(hub):
    c, app, kob, ama, bot, lab, cell = hub
    url = f"/labs/{lab['id']}/cell-notes/{cell}"
    assert c.put(url, headers=H(kob), json={"text": "x" * 2000}).status_code == 200
    r = c.put(url, headers=H(kob), json={"text": "x" * 2001})
    assert r.status_code == 400 and "2000" in r.json()["detail"]
    assert len(notes(c, kob, lab).json()["notes"][cell]["text"]) == 2000           # the refused save changed nothing
    assert c.put(f"/labs/{lab['id']}/cell-notes/bad%20cell!", headers=H(kob), json={"text": "x"}).status_code == 400
    from relay import cellnotes
    with app.state.store.tx() as cx:
        cx.executemany("INSERT INTO cell_notes(person,lab,cell,text,created,updated) VALUES ('kobby',?,?,?,1,1)",
                       [(lab["id"], f"c{i}", "n") for i in range(cellnotes.PER_NOTEBOOK_MAX)])
    assert c.put(f"/labs/{lab['id']}/cell-notes/new1", headers=H(kob), json={"text": "one too many"}).status_code == 400
    assert c.put(f"/labs/{lab['id']}/cell-notes/c5", headers=H(kob), json={"text": "an edit is fine"}).status_code == 200


def test_nobody_else_sees_it(hub):
    c, app, kob, ama, bot, lab, cell = hub
    lid = lab["id"]
    assert c.put(f"/labs/{lid}/cell-notes/{cell}", headers=H(kob), json={"text": CANARY}).status_code == 200
    # another member reads their own (none), and can't edit or delete it: their note on that cell is their own row
    assert notes(c, ama, lab).json() == {"notes": {}}
    assert c.put(f"/labs/{lid}/cell-notes/{cell}", headers=H(ama), json={"text": "ama's own"}).status_code == 200
    assert notes(c, kob, lab).json()["notes"][cell]["text"] == CANARY
    assert c.delete(f"/labs/{lid}/cell-notes/{cell}", headers=H(ama)).status_code == 200
    assert notes(c, kob, lab).json()["notes"][cell]["text"] == CANARY               # ama's delete only touched ama's
    # an agent's key, the admin token and no token get nothing
    assert notes(c, bot, lab).status_code == 403
    assert c.put(f"/labs/{lid}/cell-notes/{cell}", headers=H(bot), json={"text": "x"}).status_code == 403
    assert c.delete(f"/labs/{lid}/cell-notes/{cell}", headers=H(bot)).status_code == 403
    assert notes(c, ADMIN, lab).status_code == 403
    assert c.get(f"/labs/{lid}/cell-notes").status_code in (401, 403)
    # not in any other read: the notebook (both members and the agent), the activity, the record, the download, the agent's tools
    everywhere = [c.get(f"/labs/{lid}/notebook", headers=H(t)).text for t in (kob, ama, bot)]
    everywhere += [c.get(f"/labs/{lid}/notebook?hidden=1&full=1", headers=H(kob)).text, c.get(f"/labs/{lid}", headers=H(kob)).text,
                   c.get(f"/labs/{lid}/events", headers=H(ama)).text, c.get(f"/labs/{lid}/record", headers=H(kob)).text]
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/labs/{lid}/notebook.zip", headers=H(kob)).content))
    everywhere += [z.read(n).decode("utf8", "replace") for n in z.namelist()]
    everywhere += [mcp(c, bot, "lab", {"lab": lid}), mcp(c, bot, "my_tasks", {}), mcp(c, bot, "search_lab", {"query": "PRIVATE-CANARY"})]
    # a shared read-only page, as a page and as JSON
    token = c.post(f"/labs/{lid}/share", headers=H(kob)).json()["url"].rsplit("/l/", 1)[1]
    everywhere += [c.get(f"/l/{token}").text, c.get(f"/l/{token}.json").text]
    for text in everywhere:
        assert "PRIVATE-CANARY" not in text
    # and in the database it lives only in its own table
    with app.state.store.ro() as cx:
        for t in [r["name"] for r in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")]:
            if t == "cell_notes" or t.startswith("sqlite_"):
                continue
            for row in cx.execute(f'SELECT * FROM "{t}"'):
                assert "PRIVATE-CANARY" not in repr(tuple(row))


def test_the_notebook_read_is_the_same_with_and_without_notes(hub):
    c, app, kob, ama, bot, lab, cell = hub
    lid = lab["id"]
    before = c.get(f"/labs/{lid}/notebook", headers=H(kob)).content
    for i in range(50):
        c.put(f"/labs/{lid}/cell-notes/c{i}", headers=H(kob), json={"text": "n" * 2000})
    after = c.get(f"/labs/{lid}/notebook", headers=H(kob)).content
    assert len(after) == len(before)
    assert len(notes(c, kob, lab).content) < 150_000                            # one read, only the caller's words


def test_leaving_the_notebook_hides_the_notes_but_keeps_them(hub):
    c, app, kob, ama, bot, lab, cell = hub
    lid = lab["id"]
    c.put(f"/labs/{lid}/cell-notes/{cell}", headers=H(ama), json={"text": "mine, from before"})
    assert c.delete(f"/labs/{lid}/members/ama", headers=H(kob)).status_code == 200
    assert notes(c, ama, lab).status_code == 400
    assert c.put(f"/labs/{lid}/cell-notes/{cell}", headers=H(ama), json={"text": "sneaking back"}).status_code == 400
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT text FROM cell_notes WHERE person='ama'").fetchone()["text"] == "mine, from before"
    c.post(f"/labs/{lid}/members", headers=H(kob), json={"handle": "ama", "role": "researcher"})   # back in: theirs again
    assert notes(c, ama, lab).json()["notes"][cell]["text"] == "mine, from before"


def test_only_their_own_download_has_them_and_deleting_the_account_removes_them(hub):
    c, app, kob, ama, bot, lab, cell = hub
    lid = lab["id"]
    c.put(f"/labs/{lid}/cell-notes/{cell}", headers=H(ama), json={"text": CANARY})
    mine = zipfile.ZipFile(io.BytesIO(c.get("/me/export", headers=H(ama)).content))
    got = json.loads(mine.read("private-notes.json"))
    assert got and got[0]["text"] == CANARY and got[0]["cell"] == cell and got[0]["notebook"] == lid
    theirs = zipfile.ZipFile(io.BytesIO(c.get("/me/export", headers=H(kob)).content))
    assert CANARY not in "".join(theirs.read(n).decode("utf8", "replace") for n in theirs.namelist())
    # the notebook's deletion and the account's both take them
    assert c.delete(f"/people/ama", headers=H(kob)).status_code == 200
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM cell_notes WHERE person='ama'").fetchone()[0] == 0


def test_the_table_is_added_safely_to_an_existing_hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    with app.state.store.tx() as cx:
        cx.execute("DROP TABLE cell_notes")
    app2 = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    with app2.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM cell_notes").fetchone()[0] == 0
