"""Changing a notebook without rewriting its evidence: text cells, new versions of code, ideas and tasks before they are
evidence, and hiding a cell from the view while the record (and its proof file) keeps everything."""
from relay.tests.test_hosted import H, until  # noqa: F401
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_notebook import cloud, metric_code


def person(c, kobby, handle):
    inv = c.post("/invites", headers=H(kobby), json={"handle": handle, "role": "human"}).json()
    return c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]


def events(c, tok, lab):
    return [e["text"] for e in c.get(f"/labs/{lab}/events", headers=H(tok)).json()["events"]]


def nb(c, tok, lab, hidden=False):
    return c.get(f"/labs/{lab}/notebook" + ("?hidden=1" if hidden else ""), headers=H(tok)).json()


def test_text_cells_are_their_authors_to_change(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    ama = person(c, kobby, "ama")
    zed = person(c, kobby, "zed")
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"})
    n = c.post(f"/labs/{lid}/notes", headers=H(ama), json={"text": "# Plan\n- read **Liu 2024** first"}).json()
    assert n["id"].startswith("tx_") and n["by"] == "ama"
    cells = nb(c, kobby, lid)["cells"]
    assert [x["kind"] for x in cells] == ["note"] and cells[0]["text"].startswith("# Plan") and cells[0]["mine"] is False
    assert nb(c, ama, lid)["cells"][0]["mine"] is True
    # only its author changes it (the head can hide or delete it); someone outside the notebook can't even see it
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "zed", "role": "member"})
    assert c.put(f"/labs/{lid}/notes/{n['id']}", headers=H(zed), json={"text": "mine now"}).status_code == 400
    c.delete(f"/labs/{lid}/members/zed", headers=H(kobby))
    assert c.post(f"/labs/{lid}/notes", headers=H(zed), json={"text": "let me in"}).status_code == 400
    assert c.get(f"/labs/{lid}/notebook", headers=H(zed)).status_code == 400
    assert c.put(f"/labs/{lid}/notes/{n['id']}", headers=H(ama), json={"text": "Read Liu 2024 first."}).json()["text"] == "Read Liu 2024 first."
    assert c.put(f"/labs/{lid}/notes/{n['id']}", headers=H(kobby), json={"text": "Read Liu 2024 and Chen 2023."}).status_code == 400   # not under ama's name
    assert c.put(f"/labs/{lid}/notes/{n['id']}", headers=H(ama), json={"text": " "}).status_code in (400, 422)
    # deleting is a real delete; the activity keeps a line that a text cell went, not what it said
    assert c.delete(f"/labs/{lid}/notes/{n['id']}", headers=H(zed)).status_code == 400
    assert c.delete(f"/labs/{lid}/notes/{n['id']}", headers=H(ama)).json() == {"deleted": n["id"]}
    assert nb(c, kobby, lid)["cells"] == []
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT COUNT(*) FROM lab_notes").fetchone()[0] == 0
    said = events(c, kobby, lid)
    assert "ama removed a text cell." in said and not any("Chen 2023" in t for t in said)
    assert c.delete(f"/labs/{lid}/notes/{n['id']}", headers=H(ama)).status_code == 400


def test_a_blind_step_keeps_the_others_notes_back(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    ama, ben = person(c, kobby, "ama"), person(c, kobby, "ben")
    for h in ("ama", "ben"):
        c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": h, "role": "researcher"})
    c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 1})            # Search alone
    c.post(f"/labs/{lid}/notes", headers=H(ama), json={"text": "My lead: Liu 2024."})
    notes = lambda tok: [x["by"] for x in nb(c, tok, lid)["cells"] if x["kind"] == "note"]
    assert notes(ama) == ["ama"] and notes(ben) == [] and notes(kobby) == ["ama"]      # the head sees everything


def test_an_edited_run_is_a_new_version_and_the_first_seeds_still_count(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    h = c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Annealing lowers ECE", "metric": "ece", "arm": "anneal",
                                                                   "baseline": "smooth", "higher": False, "seeds": 3}).json()
    first = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Anneal", "minutes": 2, "hypothesis": h["id"],
                                                           "code": metric_code([0.171, 0.166, 0.178], [0.148, 0.143, 0.151])}).json()
    c.post(f"/experiments/{first['id']}/approve", headers=H(kobby), json={})
    until(lambda: c.get(f"/experiments/{first['id']}", headers=H(kobby)).json()["status"] == "done", 20)
    # the edit runs as a new run that names the one it replaces; it can't take a seed's number back
    second = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Anneal, fixed", "minutes": 2, "hypothesis": h["id"],
                                                            "replaces": first["id"], "code": metric_code([0.100, 0.100, 0.100], [0.300, 0.310, 0.320])}).json()
    assert second["replaces"] == first["id"]
    c.post(f"/experiments/{second['id']}/approve", headers=H(kobby), json={})
    until(lambda: c.get(f"/experiments/{second['id']}", headers=H(kobby)).json()["status"] == "done", 20)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    rows = x["gates"]["code"]["test"]["rows"]
    assert {r["run"] for r in rows} == {first["id"]} and sorted(r["value"] for r in rows if r["arm"] == "anneal") == [0.143, 0.148, 0.151]
    # the notebook shows the newest version, with the earlier one under it
    cells = [x for x in nb(c, kobby, lid)["cells"] if x["kind"] == "experiment"]
    assert len(cells) == 1 and cells[0]["id"] == second["id"] and cells[0]["version"] == 2
    assert [v["id"] for v in cells[0]["versions"]] == [first["id"]]
    assert any("New version of “Anneal”" in t for t in events(c, kobby, lid))
    receipt = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert {r["id"]: r.get("replaces") for r in receipt["runs"]} == {first["id"]: None, second["id"]: first["id"]}
    # only a run of this notebook, and only its author or the head
    assert c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "x", "code": "print(1)", "replaces": "ex_nope"}).status_code == 400
    ama = person(c, kobby, "ama")
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"})
    r = c.post("/experiments", headers=H(ama), json={"thread": labx["thread"], "title": "x", "code": "print(1)", "replaces": second["id"]})
    assert r.status_code == 400 and "head" in r.json()["detail"]


def test_editing_code_that_waits_for_its_ok_replaces_it_before_it_runs(board):
    c, app, kobby, labx = board
    cloud(c, app, kobby, labx)
    old = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Count", "code": "print(1 + 2)", "minutes": 2}).json()
    new = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Count", "code": "print(1 + 3)", "minutes": 2,
                                                         "replaces": old["id"]}).json()
    was = c.get(f"/experiments/{old['id']}", headers=H(kobby)).json()
    assert was["status"] == "stopped" and new["id"] in was["error"] and was["code"] == "print(1 + 2)"


def test_an_idea_changes_only_before_its_test_is_locked(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    ama = person(c, kobby, "ama")
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"})
    h = c.post(f"/labs/{lid}/hypotheses", headers=H(ama), json={"text": "Short-first helps a 1B model"}).json()
    ben = person(c, kobby, "ben")
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ben", "role": "member"})
    assert c.put(f"/hypotheses/{h['id']}", headers=H(ben), json={"text": "Not yours"}).status_code == 400
    assert c.put(f"/hypotheses/{h['id']}", headers=H(ama), json={"text": "Short-first helps a 1B model on code"}).json()["text"] == "Short-first helps a 1B model on code"
    assert c.put(f"/hypotheses/{h['id']}", headers=H(kobby), json={"text": "Short-first helps a 1B model on Python"}).status_code == 200
    assert any("edited idea" in t for t in events(c, kobby, lid))
    # work started on it: its words are what that work tested
    n = give(app, lid, "claude", "Find evidence.", hypothesis=h["id"])
    app.state.tasks.start("claude", n)
    r = c.put(f"/hypotheses/{h['id']}", headers=H(ama), json={"text": "Something else entirely"})
    assert r.status_code == 400 and "started" in r.json()["detail"]
    # withdrawing: before its test is locked, by its proposer or the head; it leaves play and stays in the record
    assert c.post(f"/hypotheses/{h['id']}/withdraw", headers=H(ben)).status_code == 400
    # its open work goes with it, but only what the withdrawer could take back: the head gave this task, so the head
    r = c.post(f"/hypotheses/{h['id']}/withdraw", headers=H(ama))
    assert r.status_code == 400 and f"Task {n}" in r.json()["detail"]
    w = c.post(f"/hypotheses/{h['id']}/withdraw", headers=H(kobby)).json()
    assert w["status"] == "withdrawn" and w["status_words"] == "Withdrawn"
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "dropped"
    assert c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "claude", "what": "Test it", "hypothesis": h["id"]}).status_code == 400
    assert c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "survived", "reason": "x"}).status_code == 400
    with app.state.store.tx() as cx:
        assert app.state.hypotheses.evaluate(cx, h["id"]) == "withdrawn"
    assert c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()["status"] == "withdrawn"
    assert any(e.get("now") == "withdrawn" for e in c.get(f"/labs/{lid}/events", headers=H(kobby)).json()["events"])
    # the same words can be proposed again, fresh
    assert c.post(f"/labs/{lid}/hypotheses", headers=H(ama), json={"text": "Short-first helps a 1B model on Python"}).status_code == 200
    # a locked test makes it evidence: no edit, no withdraw
    locked = c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Annealing lowers ECE", "metric": "ece", "arm": "a",
                                                                        "baseline": "b", "higher": False}).json()
    assert "locked" in c.put(f"/hypotheses/{locked['id']}", headers=H(kobby), json={"text": "Annealing lowers ECE a lot"}).json()["detail"]
    assert c.post(f"/hypotheses/{locked['id']}/withdraw", headers=H(kobby)).status_code == 400


def test_a_task_changes_only_while_it_waits(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    n = give(app, lid, "claude", "Find papers on order effects.")
    ama = person(c, kobby, "ama")
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"})
    assert c.put(f"/tasks/{n}", headers=H(ama), json={"what": "Not mine to change"}).status_code == 400
    t = c.put(f"/tasks/{n}", headers=H(kobby), json={"what": "Find papers on curriculum order effects."}).json()
    assert t["what"] == "Find papers on curriculum order effects." and t["status"] == "waiting"
    assert any("changed before it started" in e for e in events(c, kobby, lid))
    app.state.tasks.start("claude", n)
    r = c.put(f"/tasks/{n}", headers=H(kobby), json={"what": "Something else"})
    assert r.status_code == 400 and "working" in r.json()["detail"]
    # cancelling is the drop that was always there
    m = give(app, lid, "claude", "Another one.")
    assert c.post(f"/tasks/{m}/drop", headers=H(kobby)).json()["status"] == "dropped"


def test_hiding_a_cell_changes_the_view_not_the_record(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    h = c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Short-first helps a 1B model"}).json()
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "inconclusive", "reason": "Not enough to go on."})
    cells = nb(c, kobby, lid)["cells"]
    assert [x["id"] for x in cells] == [h["id"], f"v_{h['id']}"]
    ama = person(c, kobby, "ama")
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"})
    # a verdict is the hub's: only the head hides it; the title can't be hidden; a cell must exist
    assert c.post(f"/labs/{lid}/hidden", headers=H(ama), json={"cell": f"v_{h['id']}"}).status_code == 400
    assert c.post(f"/labs/{lid}/hidden", headers=H(kobby), json={"cell": "title"}).status_code == 400
    assert c.post(f"/labs/{lid}/hidden", headers=H(kobby), json={"cell": "v_nope"}).status_code == 400
    assert c.post(f"/labs/{lid}/hidden", headers=H(kobby), json={"cell": f"v_{h['id']}"}).json()["hidden"] is True
    view = nb(c, kobby, lid)
    assert [x["id"] for x in view["cells"]] == [h["id"]]
    assert view["hidden"] == [{"cell": f"v_{h['id']}", "kind": "verdict", "by": "kobby", "at": view["hidden"][0]["at"]}]
    shown = nb(c, kobby, lid, hidden=True)["cells"]
    assert shown[1]["id"] == f"v_{h['id']}" and shown[1]["hidden"]["by"] == "kobby"
    # nothing in the record moved, and the proof file still has it all, saying what was hidden and by whom
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "inconclusive" and x["reason"] == "Not enough to go on."
    rc = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert rc["status"] == "inconclusive" and rc["hidden"] == [{"cell": f"v_{h['id']}", "kind": "verdict", "by": "kobby", "at": rc["hidden"][0]["at"]}]
    from relay import receipt as R
    assert R.verify(rc, rc["signature"]["key"]) == []
    said = events(c, kobby, lid)
    assert any("hid a verdict cell" in t for t in said)
    # the shared page hides it too, and says how many are hidden
    token = c.post(f"/labs/{lid}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    snap = c.get(f"/l/{token}.json").json()
    assert snap["hidden"] == 1 and snap["hypotheses"][0]["reason"] is None
    page = c.get(f"/l/{token}").text
    assert "1 hidden cell" in page and "Not enough to go on." not in page[:page.index("<h2>Activity")]   # the activity is the log: kept
    c.post(f"/labs/{lid}/hidden", headers=H(kobby), json={"cell": h["id"]})
    assert c.get(f"/l/{token}.json").json()["hypotheses"] == []
    # unhide: it's back, and that's in the activity too
    assert c.delete(f"/labs/{lid}/hidden/v_{h['id']}", headers=H(ama)).status_code == 400
    assert c.delete(f"/labs/{lid}/hidden/v_{h['id']}", headers=H(kobby)).json()["hidden"] is False
    assert [x["id"] for x in nb(c, kobby, lid)["cells"]] == [f"v_{h['id']}"]
    assert any("showed a hidden verdict cell" in t for t in events(c, kobby, lid))
    # an author hides their own cell
    n = c.post(f"/labs/{lid}/notes", headers=H(ama), json={"text": "scratch"}).json()
    assert c.post(f"/labs/{lid}/hidden", headers=H(ama), json={"cell": n["id"]}).status_code == 200


def test_people_outside_a_notebook_change_nothing_in_it(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    zed = person(c, kobby, "zed")
    h = c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Short-first helps a 1B model"}).json()
    n = give(app, lid, "claude", "Find papers.")
    note = c.post(f"/labs/{lid}/notes", headers=H(kobby), json={"text": "mine"}).json()
    for method, path, body in (("post", f"/labs/{lid}/notes", {"text": "hi"}), ("put", f"/labs/{lid}/notes/{note['id']}", {"text": "hi"}),
                               ("delete", f"/labs/{lid}/notes/{note['id']}", None), ("post", f"/labs/{lid}/hidden", {"cell": h["id"]}),
                               ("delete", f"/labs/{lid}/hidden/{h['id']}", None), ("put", f"/hypotheses/{h['id']}", {"text": "Taken over"}),
                               ("post", f"/hypotheses/{h['id']}/withdraw", None), ("put", f"/tasks/{n}", {"what": "Taken over"}),
                               ("post", f"/labs/{lid}/archive", {"on": True}), ("delete", f"/labs/{lid}", None),
                               ("post", f"/labs/{lid}/duplicate", {})):
        r = getattr(c, method)(path, headers=H(zed), **({"json": body} if body is not None else {}))
        assert r.status_code in (400, 403, 404), (method, path, r.status_code)
    assert c.post(f"/labs/{lid}/notes", headers=H("admin-test-token"), json={"text": "x"}).status_code in (401, 403)


def test_a_notebook_with_evidence_is_archived_never_deleted(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    c.post(f"/labs/{lid}/notes", headers=H(kobby), json={"text": "Start with Liu 2024."})
    copy = c.post(f"/labs/{lid}/duplicate", headers=H(kobby), json={}).json()
    assert copy["name"] == "Copy of Order" and copy["question"] == labx["question"] and copy["head"] == "kobby"
    assert {m["handle"] for m in copy["members"]} == {m["handle"] for m in c.get(f"/labs/{lid}", headers=H(kobby)).json()["members"]}
    assert [x["text"] for x in nb(c, kobby, copy["id"])["cells"]] == ["Start with Liu 2024."]
    original_status = f"/labs/{lid}/deletion-status"
    copy_status = f"/labs/{copy['id']}/deletion-status"
    assert c.get(original_status, headers=H(kobby)).json() == {"can_delete": True, "archived": False}
    ama = person(c, kobby, "ama")
    assert c.get(original_status, headers=H(ama)).status_code == 400
    c.post(f"/labs/{lid}/hypotheses", headers=H(kobby), json={"text": "Short-first helps a 1B model"})
    assert c.get(original_status, headers=H(kobby)).json() == {"can_delete": False, "archived": False}
    assert c.get(copy_status, headers=H(kobby)).json() == {"can_delete": True, "archived": False}
    r = c.delete(f"/labs/{lid}", headers=H(kobby))
    assert r.status_code == 400 and "Archive it instead" in r.json()["detail"]
    assert c.delete(f"/labs/{copy['id']}", headers=H(kobby)).json() == {"deleted": copy["id"]}
    assert c.get(f"/labs/{copy['id']}", headers=H(kobby)).status_code == 400
    assert c.post(f"/labs/{lid}/archive", headers=H(kobby), json={"on": True}).json()["archived"]
    assert c.get(original_status, headers=H(kobby)).json() == {"can_delete": False, "archived": True}
    assert lid not in [x["id"] for x in c.get("/labs", headers=H(kobby)).json()]
    assert lid in [x["id"] for x in c.get("/labs?archived=1", headers=H(kobby)).json()]
    assert nb(c, kobby, lid)["ideas"][0]["text"] == "Short-first helps a 1B model"         # everything in it is kept
    assert c.post(f"/labs/{lid}/archive", headers=H(kobby), json={"on": False}).json()["archived"] is None


def test_a_note_for_a_person_points_at_words_in_a_cell_and_waits_in_their_needs_you(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    ama, zed = person(c, kobby, "ama"), person(c, kobby, "zed")
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "ama", "role": "member"})
    first = c.post(f"/labs/{lid}/notes", headers=H(kobby), json={"text": "The plan: read Liu 2024 first."}).json()
    send = lambda tok, **kw: c.post(f"/labs/{lid}/notes", headers=H(tok), json={"text": "Look at this line", **kw})
    assert send(kobby, to="zed").status_code == 400                                 # not in the notebook
    assert send(kobby, to="kobby").status_code == 400                               # not yourself
    n = send(kobby, to="ama", about=first["id"], quote="read  Liu\n2024").json()
    assert n["to_"] == "ama" and n["about"] == first["id"] and n["quote"] == "read Liu 2024"
    cell = [k for k in nb(c, ama, lid)["cells"] if k["id"] == n["id"]][0]
    assert cell["to"] == "ama" and cell["quote"] == "read Liu 2024" and cell["seen"] is None
    need = [x for x in c.get("/me/needs", headers=H(ama)).json()["items"] if x["kind"] == "note"]
    assert need and need[0]["cell"] == n["id"]                                      # it waits for her
    assert not [x for x in c.get("/me/needs", headers=H(kobby)).json()["items"] if x["kind"] == "note"]
    assert c.post(f"/labs/{lid}/notes/{n['id']}/seen", headers=H(kobby)).status_code == 400   # only she says she saw it
    assert c.post(f"/labs/{lid}/notes/{n['id']}/seen", headers=H(ama)).json()["seen"]
    assert not [x for x in c.get("/me/needs", headers=H(ama)).json()["items"] if x["kind"] == "note"]
    assert c.post(f"/labs/{lid}/notes", headers=H(zed), json={"text": "hi", "to": "kobby"}).status_code == 400   # zed isn't in it
    # a note for her is between the two of them: someone else in the notebook, an agent, and a shared page don't see it
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "zed", "role": "member"})
    assert n["id"] not in [k["id"] for k in nb(c, zed, lid)["cells"]]
    assert first["id"] in [k["id"] for k in nb(c, zed, lid)["cells"]]
    bot = c.post("/agents", headers=H(kobby), json={"handle": "kb-bot"}).json()["token"]
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "kb-bot", "role": "researcher"})
    assert n["id"] not in [k["id"] for k in nb(c, bot, lid)["cells"]]
    assert send(bot, to="ama").status_code == 400                                   # notes for a person come from a person
    from relay import notebook as notebook_mod
    shared = notebook_mod.build(notebook_mod.parts(app), {"handle": "kobby", "role": "human"}, lid, public=True)
    assert n["id"] not in [k["id"] for k in shared["cells"]]
    assert "left ama a note" not in c.get(f"/labs/{lid}", headers=H(zed)).text


def test_a_runs_cell_says_when_it_started_so_its_clock_skips_the_wait(board):
    """The live strip counts from the run's start: a run that waited for its OK or a machine hasn't been running that long."""
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Count", "code": "print(1 + 2)", "minutes": 2}).json()
    cell = next(y for y in nb(c, kobby, lid)["cells"] if y["id"] == x["id"])
    assert "started" in cell and cell["started"] is None             # proposed: no clock yet
    c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    until(lambda: c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["status"] == "done", 20)
    cell = next(y for y in nb(c, kobby, lid)["cells"] if y["id"] == x["id"])
    assert cell["started"] and cell["started"] >= cell["time"]
