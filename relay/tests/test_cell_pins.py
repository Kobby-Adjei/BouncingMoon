"""A pin on a cell is its person's alone, like a private note: pinned and unpinned by them, on any device they sign in
on; not seen by another member, an agent (its tools, the MCP, a hosted agent's context), a shared page, a report, the
notebook read, the activity or a download of the notebook; capped; dropped when its text cell is deleted; kept (but not
shown) when they leave; and gone with their account."""
import io
import json
import pathlib
import re
import zipfile

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "pins-admin-token-1234567890"
H = lambda t: {"Authorization": f"Bearer {t}"}
RELAY = pathlib.Path(__file__).resolve().parents[1]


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
    lab = c.post("/labs", headers=H(kob), json={"name": "Pins", "question": "Does it work?",
                                               "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    c.post(f"/labs/{lab['id']}/members", headers=H(kob), json={"handle": "ama", "role": "researcher"})
    c.post(f"/labs/{lab['id']}/begin", headers=H(kob))
    task = c.post(f"/labs/{lab['id']}/tasks", headers=H(kob), json={"to": "claudebob", "what": "Read the paper."}).json()["task"]["id"]
    yield c, app, kob, ama, bot, lab, f"t{task}"
    c.close()


def pins(c, tok, lab):
    return c.get(f"/labs/{lab['id']}/pins", headers=H(tok))


def test_a_person_pins_unpins_and_unpins_all(hub):
    c, app, kob, ama, bot, lab, cell = hub
    lid = lab["id"]
    assert pins(c, kob, lab).json() == {"pins": []}
    assert c.put(f"/labs/{lid}/pins/{cell}", headers=H(kob)).json() == {"cell": cell, "pinned": True}
    assert c.put(f"/labs/{lid}/pins/{cell}", headers=H(kob)).status_code == 200          # twice is one pin
    note = c.post(f"/labs/{lid}/notes", headers=H(kob), json={"text": "A text cell"}).json()["id"]
    c.put(f"/labs/{lid}/pins/{note}", headers=H(kob))
    got = pins(c, kob, lab)
    assert got.json() == {"pins": [cell, note]} and got.headers["cache-control"] == "private, no-store"
    assert c.delete(f"/labs/{lid}/pins/{cell}", headers=H(kob)).json() == {"cell": cell, "pinned": False}
    assert pins(c, kob, lab).json() == {"pins": [note]}
    c.put(f"/labs/{lid}/pins/{cell}", headers=H(kob))
    assert c.delete(f"/labs/{lid}/pins", headers=H(kob)).json() == {"unpinned": 2}
    assert pins(c, kob, lab).json() == {"pins": []}
    assert c.put(f"/labs/{lid}/pins/bad%20cell!", headers=H(kob)).status_code == 400


def test_pins_are_capped(hub):
    c, app, kob, ama, bot, lab, cell = hub
    from relay import cellnotes
    with app.state.store.tx() as cx:
        cx.executemany("INSERT INTO cell_pins(person,lab,cell,created) VALUES ('kobby',?,?,1)",
                       [(lab["id"], f"c{i}") for i in range(cellnotes.PINS_MAX)])
    r = c.put(f"/labs/{lab['id']}/pins/{cell}", headers=H(kob))
    assert r.status_code == 400 and str(cellnotes.PINS_MAX) in r.json()["detail"]
    assert c.put(f"/labs/{lab['id']}/pins/c5", headers=H(kob)).status_code == 200      # one already there is fine


def test_they_follow_the_person_and_nobody_else_has_them(hub):
    c, app, kob, ama, bot, lab, cell = hub
    lid = lab["id"]
    c.put(f"/labs/{lid}/pins/{cell}", headers=H(kob))
    # another device: a fresh client with the same sign-in reads the same pins (nothing is kept in a browser)
    other = TestClient(app)
    assert other.get(f"/labs/{lid}/pins", headers=H(kob)).json() == {"pins": [cell]}
    # another member has their own (none), and their unpin touches only theirs
    assert pins(c, ama, lab).json() == {"pins": []}
    c.delete(f"/labs/{lid}/pins/{cell}", headers=H(ama)); c.delete(f"/labs/{lid}/pins", headers=H(ama))
    assert pins(c, kob, lab).json() == {"pins": [cell]}
    # an agent's key, the admin token and no token get nothing
    for verb, url in (("get", f"/labs/{lid}/pins"), ("put", f"/labs/{lid}/pins/{cell}"), ("delete", f"/labs/{lid}/pins/{cell}"), ("delete", f"/labs/{lid}/pins")):
        assert getattr(c, verb)(url, headers=H(bot)).status_code == 403
        assert getattr(c, verb)(url, headers=H(ADMIN)).status_code == 403
        assert getattr(c, verb)(url).status_code in (401, 403)
    assert pins(c, kob, lab).json() == {"pins": [cell]}


def reads(c, kob, ama, bot, lid):
    """Everything anyone but the person could be given about the notebook."""
    out = [c.get(f"/labs/{lid}/notebook", headers=H(t)).text for t in (kob, ama, bot)]
    out += [c.get(f"/labs/{lid}/notebook?hidden=1&full=1", headers=H(kob)).text, c.get(f"/labs/{lid}", headers=H(kob)).text,
            c.get(f"/labs/{lid}/events", headers=H(ama)).text, c.get(f"/labs/{lid}/record", headers=H(kob)).text]
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/labs/{lid}/notebook.zip", headers=H(kob)).content))
    out += [z.read(n).decode("utf8", "replace") for n in sorted(z.namelist())]
    out += [mcp(c, bot, "lab", {"lab": lid}), mcp(c, bot, "my_tasks", {}), mcp(c, bot, "search_lab", {"query": "Read"})]
    token = c.post(f"/labs/{lid}/share", headers=H(kob)).json()["url"].rsplit("/l/", 1)[1]
    out += [c.get(f"/l/{token}").text, c.get(f"/l/{token}.json").text]
    return out


def strip_times(text):
    return re.sub(r"\d{9,}(\.\d+)?|\d{4}-\d\d-\d\dT[\d:.]+Z?|\d+ (?:sec|min)\w*", "T", text)


def test_no_other_read_changes_when_a_cell_is_pinned(hub):
    c, app, kob, ama, bot, lab, cell = hub
    lid = lab["id"]
    reads(c, kob, ama, bot, lid)                     # the first read settles what reading itself changes (seen, a share link)
    before = [strip_times(t) for t in reads(c, kob, ama, bot, lid)]
    for t in (kob, ama):
        c.put(f"/labs/{lid}/pins/{cell}", headers=H(t))
    after = [strip_times(t) for t in reads(c, kob, ama, bot, lid)]
    assert after == before                           # byte for byte, but for the clock


def test_only_the_pin_routes_and_the_persons_own_data_touch_the_table():
    """Nothing that builds an agent's context (hosted.py, the MCP, the prompts), a report, a shared page or an export reads
    pins: the table is named only where it is kept, where it is deleted with its cell, notebook or account, and in the
    person's own download."""
    users = sorted(p.name for p in RELAY.glob("*.py") if "cell_pins" in p.read_text(encoding="utf8"))
    assert users == ["cellnotes.py", "hub.py", "labs.py"]
    hub_src = (RELAY / "hub.py").read_text(encoding="utf8")
    assert hub_src.count("cell_pins") == 3          # the account's deletion and the person's own download, nowhere else
    assert "drop_pins" in (RELAY / "cells.py").read_text(encoding="utf8")
    web = (RELAY / "web" / "app.js").read_text(encoding="utf8")
    assert "/pins" in web and "localStorage" not in web[web.index("// ---- pins:"):web.index("// what a pin is called")]


def test_deleting_a_text_cell_drops_everyones_pins_on_it(hub):
    c, app, kob, ama, bot, lab, cell = hub
    lid = lab["id"]
    note = c.post(f"/labs/{lid}/notes", headers=H(kob), json={"text": "Soon gone"}).json()["id"]
    for t in (kob, ama):
        c.put(f"/labs/{lid}/pins/{note}", headers=H(t)); c.put(f"/labs/{lid}/pins/{cell}", headers=H(t))
    assert c.delete(f"/labs/{lid}/notes/{note}", headers=H(kob)).status_code == 200
    assert pins(c, kob, lab).json() == {"pins": [cell]} and pins(c, ama, lab).json() == {"pins": [cell]}


def test_leaving_hides_them_and_the_account_and_notebook_take_them(hub):
    c, app, kob, ama, bot, lab, cell = hub
    lid = lab["id"]
    c.put(f"/labs/{lid}/pins/{cell}", headers=H(ama))
    assert c.delete(f"/labs/{lid}/members/ama", headers=H(kob)).status_code == 200
    assert pins(c, ama, lab).status_code == 400 and c.put(f"/labs/{lid}/pins/{cell}", headers=H(ama)).status_code == 400
    c.post(f"/labs/{lid}/members", headers=H(kob), json={"handle": "ama", "role": "researcher"})
    assert pins(c, ama, lab).json() == {"pins": [cell]}
    # their own download has them; another person's doesn't
    mine = zipfile.ZipFile(io.BytesIO(c.get("/me/export", headers=H(ama)).content))
    got = json.loads(mine.read("pins.json"))
    assert [(p["notebook"], p["cell"]) for p in got] == [(lid, cell)] and got[0]["pinned"]
    theirs = zipfile.ZipFile(io.BytesIO(c.get("/me/export", headers=H(kob)).content))
    assert json.loads(theirs.read("pins.json")) == []
    assert c.delete("/people/ama", headers=H(kob)).status_code == 200
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM cell_pins WHERE person='ama'").fetchone()[0] == 0
    # a notebook with nothing in it yet, deleted, takes its pins with it
    empty = c.post("/labs", headers=H(kob), json={"name": "Empty", "question": "Anything?"}).json()["id"]
    c.put(f"/labs/{empty}/pins/x1", headers=H(kob))
    assert c.delete(f"/labs/{empty}", headers=H(kob)).status_code == 200
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM cell_pins WHERE lab=?", (empty,)).fetchone()[0] == 0


def test_the_table_is_added_safely_to_an_existing_hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    with app.state.store.tx() as cx:
        cx.execute("DROP TABLE cell_pins")
    app2 = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    with app2.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM cell_pins").fetchone()[0] == 0
