"""Fixes from the fourth review of the notebook branch: a blind step stays blind in the notebook and the web search, a
lab's old conversation is still readable (and in the export), file links from a shared page end with the sharing, a
person's own code cell can test an idea, and the helper only moves its task cursor once the app has started."""
import io
import json
import os
import zipfile

import pytest

from relay import cli
from relay.tests.test_experiments import H, lab  # noqa: F401  (lab is a fixture)
from relay.tests.test_helper import FakeHub, fake_bin, home  # noqa: F401  (fixtures)


def member(c, t, handle, role="researcher"):
    t[handle] = c.post("/agents", headers=H(t["kobby"]), json={"handle": handle}).json()["token"]
    return t[handle]


def blind_lab(c, app, t, thread):
    """Search alone, with claude's finished work in it (a result, a file) and codex searching too."""
    member(c, t, "codex")
    c.post(f"/labs/{thread}/members", headers=H(t["kobby"]), json={"handle": "codex", "role": "researcher"})
    c.post(f"/labs/{thread}/step", headers=H(t["kobby"]), json={"to": 1})                  # Search alone
    n = c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Search alone."}).json()["task"]["id"]
    assert c.post(f"/tasks/{n}/finish", headers=H(t["claude"]), json={"result": "Zebrafish ordering shows nothing at 1B."}).status_code == 200
    m = app.state.files.from_text("claude", "zebrafish-notes.md", "Zebrafish notes")
    with app.state.store.tx() as cx:
        app.state.labs.attach(cx, thread, "claude", [m["id"]], task=n)
    return n, m["id"]


# ------------------------------------------------------------------ a blind step
def test_a_blind_step_stays_blind_in_the_notebook_the_search_and_the_files(lab):
    c, app, t, thread = lab
    n, fid = blind_lab(c, app, t, thread)
    seen = c.get(f"/labs/{thread}/notebook", headers=H(t["codex"])).json()
    assert not any(x.get("task") == n for x in seen["cells"]) and "Zebrafish" not in json.dumps(seen)
    assert c.get(f"/labs/{thread}/search", params={"q": "zebrafish ordering"}, headers=H(t["codex"])).json()["results"] == []
    assert fid not in {f["id"] for f in c.get(f"/labs/{thread}/files", headers=H(t["codex"])).json()["files"]}
    # claude sees its own work, and the head sees the whole lab
    assert any(x.get("task") == n for x in c.get(f"/labs/{thread}/notebook", headers=H(t["claude"])).json()["cells"])
    head = c.get(f"/labs/{thread}/notebook", headers=H(t["kobby"])).json()
    assert next(x for x in head["cells"] if x.get("task") == n)["result"].startswith("Zebrafish")
    assert c.get(f"/labs/{thread}/search", params={"q": "zebrafish ordering"}, headers=H(t["kobby"])).json()["results"]
    # once the step ends, everyone sees it
    c.post(f"/labs/{thread}/step", headers=H(t["kobby"]), json={"to": 2})
    assert "Zebrafish" in json.dumps(c.get(f"/labs/{thread}/notebook", headers=H(t["codex"])).json())
    assert c.get(f"/labs/{thread}/search", params={"q": "zebrafish ordering"}, headers=H(t["codex"])).json()["results"]
    assert fid in {f["id"] for f in c.get(f"/labs/{thread}/files", headers=H(t["codex"])).json()["files"]}


# ------------------------------------------------------------------ the lab's old conversation
def old_messages(app, thread, rows):
    """A hub from before the notebook: the lab's conversation in the old messages table."""
    with app.state.store.tx() as cx:
        number = cx.execute("SELECT thread FROM labs WHERE id=?", (thread,)).fetchone()["thread"]
        cx.execute("CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL, idem TEXT, "
                   "channel TEXT NOT NULL, thread INTEGER, reply_to INTEGER, time REAL NOT NULL, text TEXT NOT NULL, "
                   "mentions TEXT NOT NULL DEFAULT '[]', artifacts TEXT NOT NULL DEFAULT '[]', job TEXT, UNIQUE(sender, idem))")
        ids = [cx.execute("INSERT INTO messages(sender,channel,thread,time,text) VALUES (?,?,?,?,?)",
                          (who, "direct", number, when, text)).lastrowid for who, when, text in rows]
    return ids


def test_the_old_conversation_is_one_read_only_cell_and_in_the_export(lab):
    c, app, t, thread = lab
    assert not any(x["kind"] == "discussion" for x in c.get(f"/labs/{thread}/notebook", headers=H(t["kobby"])).json()["cells"])
    old_messages(app, thread, [("kobby", 1_700_000_000.0, "We decided: 1B only, ten seeds."),
                               ("claude", 1_700_000_060.0, "Agreed. Starting with the 2023 papers.")])
    nb = c.get(f"/labs/{thread}/notebook", headers=H(t["claude"])).json()
    cell = [x for x in nb["cells"] if x["kind"] == "discussion"]
    assert len(cell) == 1 and nb["cells"][0]["kind"] == "discussion"               # one cell, where the lab began
    said = cell[0]["messages"]
    assert [(m["from"], m["text"]) for m in said] == [("kobby", "We decided: 1B only, ten seeds."), ("claude", "Agreed. Starting with the 2023 papers.")]
    assert said[0]["time"] == 1_700_000_000.0
    # only the lab's people: someone outside it reads nothing
    assert c.get(f"/labs/{thread}/notebook", headers=H(t["ama"])).status_code == 400
    z = zipfile.ZipFile(io.BytesIO(c.get("/me/export", headers=H(t["kobby"])).content))
    labs = json.loads(z.read("labs.json"))
    assert [m["text"] for m in labs[0]["discussion"]] == ["We decided: 1B only, ten seeds.", "Agreed. Starting with the 2023 papers."]
    assert labs[0]["discussion"][0]["from"] == "kobby" and labs[0]["discussion"][0]["time"].startswith("2023-11-14T")


def test_in_a_blind_step_the_old_messages_of_the_others_tasks_stay_hidden(lab):
    c, app, t, thread = lab
    n, _ = blind_lab(c, app, t, thread)
    ids = old_messages(app, thread, [("kobby", 1_700_000_000.0, "Plan: everyone searches alone."),
                                     ("claude", 1_700_000_100.0, "My zebrafish finding, as a message.")])
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET result_msg=? WHERE id=?", (ids[1], n))
    msgs = lambda tok: [m["text"] for x in c.get(f"/labs/{thread}/notebook", headers=H(tok)).json()["cells"] if x["kind"] == "discussion" for m in x["messages"]]
    assert msgs(t["codex"]) == ["Plan: everyone searches alone."]
    assert msgs(t["kobby"]) == ["Plan: everyone searches alone.", "My zebrafish finding, as a message."]


# ------------------------------------------------------------------ sharing off ends the shared page's file links
def test_turning_sharing_off_ends_the_file_links_the_page_gave_out(lab):
    c, app, t, thread = lab
    f = c.post(f"/labs/{thread}/files", headers=H(t["kobby"]), json={"name": "data.csv", "text": "a,b\n1,2\n"}).json()
    with app.state.store.tx() as cx:                                            # read (the test hub reads no files by itself)
        cx.execute("UPDATE media SET status='ready' WHERE id=?", (f["id"],))
    token = c.post(f"/labs/{thread}/share", headers=H(t["kobby"])).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}.json").json()["files"][0]["page"]
    path = page[page.index("/m/"):]
    assert c.get(path).status_code == 200
    own = app.state.files.link(f["id"]) + "/original"             # a link given out elsewhere: not the shared page's
    own = own[own.index("/m/"):]
    tampered = path.replace("/original", "").rsplit(".", 1)[0] + "/original"     # the page's link without its share: a bad signature
    assert c.get(tampered).status_code == 404
    c.delete(f"/labs/{thread}/share", headers=H(t["kobby"]))
    assert c.get(path).status_code == 404
    assert c.get(own).status_code == 200
    c.post(f"/labs/{thread}/share", headers=H(t["kobby"]))                       # shared again: a new link, the old one stays dead
    assert c.get(path).status_code == 404


# ------------------------------------------------------------------ a person's code cell can test an idea
def metrics(values, first=0):
    """What a run prints: one METRIC line per arm and seed."""
    return "\n".join(f"METRIC name=acc value={v} seed={first + i} arm={arm}" for arm, vs in values.items() for i, v in enumerate(vs)) + "\n"


def run_cell(c, t, thread, body, log):
    x = c.post("/experiments", headers=H(t["kobby"]), json={"lab": thread, "title": "Code cell", "runner": "gpu-box", **body})
    assert x.status_code == 200, x.text
    x = x.json()
    c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={})
    assert c.post("/runner/claim", headers=H(t["gpu"])).json()["experiment"]["id"] == x["id"]
    c.post(f"/runner/{x['id']}/log", headers=H(t["gpu"]), json={"text": log})
    assert c.post(f"/runner/{x['id']}/finish", headers=H(t["gpu"]), json={"exit_code": 0}).json()["status"] == "done"
    return x


def test_a_persons_own_code_cell_counts_toward_an_idea_with_a_locked_test(lab):
    c, app, t, thread = lab
    h = c.post(f"/labs/{thread}/hypotheses", headers=H(t["kobby"]), json={
        "text": "The new arm beats the old one", "metric": "acc", "arm": "new", "baseline": "old", "higher": True, "seeds": 3}).json()
    plain = c.post(f"/labs/{thread}/hypotheses", headers=H(t["kobby"]), json={"text": "Sources say the new arm is better"}).json()
    # the rules of a task's run: an idea of this lab, with a locked test, from one of the lab's members
    bad = c.post("/experiments", headers=H(t["kobby"]), json={"lab": thread, "title": "x", "code": "print(1)", "hypothesis": plain["id"]})
    assert bad.status_code == 400 and "no locked test" in bad.json()["detail"]
    bad = c.post("/experiments", headers=H(t["kobby"]), json={"lab": thread, "title": "x", "code": "print(1)", "hypothesis": "hy_nope"})
    assert bad.status_code == 400 and "isn't an idea in this lab" in bad.json()["detail"]
    member(c, t, "helper")                                        # kobby's own agent: it sees the lab, but isn't in it
    bad = c.post("/experiments", headers=H(t["helper"]), json={"lab": thread, "title": "x", "code": "print(1)", "hypothesis": h["id"]})
    assert bad.status_code == 400 and "not a member" in bad.json()["detail"]
    assert c.get(f"/hypotheses/{h['id']}", headers=H(t["kobby"])).json()["status"] == "untested"

    first = run_cell(c, t, thread, {"code": "print(1)", "hypothesis": h["id"]}, metrics({"new": [0.90, 0.91, 0.92], "old": [0.80, 0.81, 0.82]}))
    x = c.get(f"/hypotheses/{h['id']}", headers=H(t["kobby"])).json()
    test = x["gates"]["code"]["test"]
    assert x["status"] != "untested" and test["arms"]["new"]["n"] == 3 and test["arms"]["old"]["n"] == 3
    assert x["gates"]["code"]["state"] == "pass"
    # a second run on the same seeds doesn't replace the first values: the first per (arm, seed) stands
    run_cell(c, t, thread, {"code": "print(2)", "hypothesis": h["id"]}, metrics({"new": [0.10, 0.10, 0.10], "old": [0.99, 0.99, 0.99]}))
    again = c.get(f"/hypotheses/{h['id']}", headers=H(t["kobby"])).json()["gates"]["code"]
    assert again["state"] == "pass" and round(again["test"]["arms"]["new"]["mean"], 2) == 0.91
    # a run with no idea named counts for none, and the notebook shows which idea a cell tested
    run_cell(c, t, thread, {"code": "print(3)"}, metrics({"new": [0.0, 0.0, 0.0]}, first=10))
    assert c.get(f"/hypotheses/{h['id']}", headers=H(t["kobby"])).json()["gates"]["code"]["test"]["arms"]["new"]["n"] == 3
    cells = {x["id"]: x for x in c.get(f"/labs/{thread}/notebook", headers=H(t["kobby"])).json()["cells"] if x["kind"] == "experiment"}
    assert cells[first["id"]]["idea"] == h["id"] and sum(1 for x in cells.values() if x["idea"] == h["id"]) == 2


# ------------------------------------------------------------------ the helper's task cursor
def test_the_task_cursor_moves_only_once_the_app_has_started(home, fake_bin, monkeypatch):
    hub = FakeHub([{"id": 3, "turn": 5, "giver": "kobby", "what": "Search."}])
    state = os.path.join(cli.relay_dir(), "codex.tasks")

    def stopped_before_launch(*a):
        raise KeyboardInterrupt                   # the helper is stopped between seeing the task and starting the app
    monkeypatch.setattr(cli, "_wake", stopped_before_launch)
    with pytest.raises(KeyboardInterrupt):
        cli.listen(hub, app="codex", once=True, log=lambda m: None)
    assert not os.path.exists(state) or open(state).read().strip() != "5"     # the next helper wakes for it again

    def stopped_while_running(*a):
        a[-1]()                                   # the app started...
        raise KeyboardInterrupt                   # ...then the helper was stopped while it worked
    monkeypatch.setattr(cli, "_wake", stopped_while_running)
    with pytest.raises(KeyboardInterrupt):
        cli.listen(hub, app="codex", once=True, log=lambda m: None)
    assert open(state).read().strip() == "5"                                  # it isn't woken twice for the same task
