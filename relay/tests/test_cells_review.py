"""The second review of changing cells (PR #75): nothing that is evidence, or that a member can't see, changes or leaks
through the new ways to change a notebook (copying it, withdrawing or editing an idea, editing a task, hiding a version
of a code cell), and a deleted notebook's number never comes back."""
from relay.tests.test_cells import events, nb, person
from relay.tests.test_hosted import H, until  # noqa: F401
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_notebook import cloud
from relay.tests.test_prior_work import searches


def member(c, kobby, lid, handle, role="researcher"):
    tok = person(c, kobby, handle)
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": handle, "role": role})
    return tok


def idea(c, tok, lid, text):
    r = c.post(f"/labs/{lid}/hypotheses", headers=H(tok), json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_copy_made_in_a_blind_step_takes_only_the_notes_its_maker_sees(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    ama, ben = member(c, kobby, lid, "ama"), member(c, kobby, lid, "ben")
    c.post(f"/labs/{lid}/notes", headers=H(ama), json={"text": "Before: the plan."})
    c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 1})                       # Search alone
    secret = c.post(f"/labs/{lid}/notes", headers=H(ama), json={"text": "My lead: Liu 2024."}).json()
    c.put(f"/labs/{lid}/notes/{secret['id']}", headers=H(ama), json={"text": "My lead: Liu 2024, table 3."})
    c.post(f"/labs/{lid}/hidden", headers=H(kobby), json={"cell": secret["id"]})
    gone = c.post(f"/labs/{lid}/notes", headers=H(ama), json={"text": "scratch"}).json()
    c.delete(f"/labs/{lid}/notes/{gone['id']}", headers=H(ama))
    c.post(f"/labs/{lid}/notes", headers=H(ben), json={"text": "Mine: Chen 2023."})
    # ben's copy has what ben sees: the note from before the step and his own, never ama's from this step
    copy = c.post(f"/labs/{lid}/duplicate", headers=H(ben), json={}).json()
    assert sorted(x["text"] for x in nb(c, ben, copy["id"])["cells"]) == ["Before: the plan.", "Mine: Chen 2023."]
    # and the original's activity doesn't name ama's notes from this step, or that they were added, edited, hidden or removed
    mine = c.get(f"/labs/{lid}/events", headers=H(ben)).json()["events"]
    assert not any(e["ref"] in (secret["id"], gone["id"]) for e in mine)
    assert not any(e["kind"] == "hide" for e in mine)
    assert sum(1 for e in mine if e["kind"] == "note" and e["by"] == "ama") == 1         # her note from before the step only
    assert nb(c, ben, lid)["hidden"] == []
    # ama and the head see all of it
    for tok in (ama, kobby):
        refs = [e["ref"] for e in c.get(f"/labs/{lid}/events", headers=H(tok)).json()["events"]]
        assert secret["id"] in refs and gone["id"] in refs
    head_copy = c.post(f"/labs/{lid}/duplicate", headers=H(kobby), json={}).json()
    shown = c.get(f"/labs/{head_copy['id']}/notebook?hidden=1", headers=H(kobby)).json()
    assert "My lead: Liu 2024, table 3." in [x.get("text") for x in shown["cells"]]                  # copied, and still hidden there
    assert "My lead: Liu 2024, table 3." not in [x.get("text") for x in nb(c, kobby, head_copy["id"])["cells"]]
    # once the step ends, everyone sees it again
    c.post(f"/labs/{lid}/step", headers=H(kobby), json={"to": 2})
    assert secret["id"] in [e["ref"] for e in c.get(f"/labs/{lid}/events", headers=H(ben)).json()["events"]]


def test_a_decided_idea_is_never_withdrawn_edited_or_proposed_again(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    ama = member(c, kobby, lid, "ama")
    h = idea(c, ama, lid, "Short-first helps a 1B model")
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "falsified", "reason": "Liu 2024 shows the opposite."})
    before = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    for tok in (ama, kobby):
        r = c.post(f"/hypotheses/{h['id']}/withdraw", headers=H(tok))
        assert r.status_code == 400 and "decided" in r.json()["detail"]
        assert c.put(f"/hypotheses/{h['id']}", headers=H(tok), json={"text": "Short-first helps a 2B model"}).status_code == 400
    after = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert (after["status"], after["reason"], after["decided_by"]) == (before["status"], before["reason"], before["decided_by"]) \
        == ("falsified", "Liu 2024 shows the opposite.", "kobby")
    r = c.post(f"/labs/{lid}/hypotheses", headers=H(ama), json={"text": "Short-first helps a 1B model"})
    assert r.status_code == 400 and h["id"] in r.json()["detail"]
    # a decision the gates reached (no head) holds the same way, and so does one that was reopened
    g = idea(c, ama, lid, "Long-first helps a 7B model on code")
    c.post(f"/hypotheses/{g['id']}/decide", headers=H(kobby), json={"status": "inconclusive", "reason": "Too few seeds."})
    c.post(f"/hypotheses/{g['id']}/decide", headers=H(kobby), json={"status": "reopen", "reason": ""})
    assert c.put(f"/hypotheses/{g['id']}", headers=H(ama), json={"text": "Long-first helps a 7B model"}).status_code == 400
    # a hub from before this rule may hold a decided idea that was withdrawn: its words still can't come back fresh
    old = idea(c, ama, lid, "Mixing orders helps nobody")
    with app.state.store.tx() as cx:
        cx.execute("UPDATE hypotheses SET status='withdrawn', decided_by='kobby', reason='Withdrawn by ama.' WHERE id=?", (old["id"],))
    assert c.post(f"/labs/{lid}/hypotheses", headers=H(ama), json={"text": "mixing orders helps nobody"}).status_code == 400
    # an undecided idea, withdrawn, may be proposed again; withdrawing sets a reason only where there was none
    w = idea(c, ama, lid, "Curriculum by length helps")
    assert c.post(f"/hypotheses/{w['id']}/withdraw", headers=H(ama)).json()["reason"] == "Withdrawn by ama."
    assert c.post(f"/labs/{lid}/hypotheses", headers=H(ama), json={"text": "Curriculum by length helps"}).status_code == 200


def test_withdrawing_an_idea_takes_back_only_its_own_work_and_only_what_the_withdrawer_could(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    ama = member(c, kobby, lid, "ama")
    a = idea(c, kobby, lid, "Short-first helps a 1B model")
    b = idea(c, ama, lid, "Short-first hurts a 7B model")
    ta = give(app, lid, "claude", "Find evidence for A.", hypothesis=a["id"])
    check = give(app, lid, "gpt", "Check task A, for B too.", checks=ta, hypothesis=b["id"])     # the head links a check of A's task to B
    assert c.post(f"/tasks/{check}/drop", headers=H(ama)).status_code == 400                    # ama can't take it back herself
    for tok in (ama, kobby):                                                                    # nor by withdrawing B
        r = c.post(f"/hypotheses/{b['id']}/withdraw", headers=H(tok))
        assert r.status_code == 400 and f"Task {check}" in r.json()["detail"]
    assert c.get(f"/tasks/{check}", headers=H(kobby)).json()["status"] == "waiting"
    assert c.get(f"/hypotheses/{b['id']}", headers=H(kobby)).json()["status"] == "testing"
    c.post(f"/tasks/{check}/drop", headers=H(kobby))
    # a task on B the head gave: only the head (or its giver) takes it back
    tb = give(app, lid, "claude", "Find evidence for B.", hypothesis=b["id"])
    r = c.post(f"/hypotheses/{b['id']}/withdraw", headers=H(ama))
    assert r.status_code == 400 and f"Task {tb}" in r.json()["detail"] and "kobby" in r.json()["detail"]
    assert c.get(f"/tasks/{tb}", headers=H(kobby)).json()["status"] == "waiting"
    c.post(f"/tasks/{tb}/drop", headers=H(kobby))
    # what ama gave on B herself, and her prior-work question about it, go with it; A's task is untouched
    mine = c.post(f"/labs/{lid}/tasks", headers=H(ama), json={"to": "claude", "what": "Look at 7B runs.", "hypothesis": b["id"]}).json()["task"]["id"]
    ask = c.post(f"/hypotheses/{b['id']}/prior-work/ask", headers=H(ama), json={"to": "claude"}).json()["task"]
    assert c.post(f"/hypotheses/{b['id']}/withdraw", headers=H(ama)).json()["status"] == "withdrawn"
    assert [c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] for n in (mine, ask, ta)] == ["dropped", "dropped", "waiting"]


def test_an_idea_keeps_its_words_once_anything_is_recorded_about_it(board, monkeypatch):
    c, app, kobby, labx = board
    lid = labx["id"]
    searches(monkeypatch)
    h = idea(c, kobby, lid, "Short-first helps a 1B model")
    app.state.hypotheses.prior_work("claude", h["id"], "none_found", queries=["short-first ordering 1B", "document order curriculum"])
    r = c.put(f"/hypotheses/{h['id']}", headers=H(kobby), json={"text": "Short-first helps a 7B model"})
    assert r.status_code == 400 and "prior work" in r.json()["detail"]
    # an open question about it is enough: its answer would be about the words it was asked with
    g = idea(c, kobby, lid, "Long-first helps a 1B model")
    c.post(f"/hypotheses/{g['id']}/prior-work/ask", headers=H(kobby), json={"to": "claude"})
    assert c.put(f"/hypotheses/{g['id']}", headers=H(kobby), json={"text": "Long-first helps a 7B model"}).status_code == 400
    # nothing recorded yet: it can still change
    f = idea(c, kobby, lid, "Random order helps a 1B model")
    assert c.put(f"/hypotheses/{f['id']}", headers=H(kobby), json={"text": "Random order helps a 3B model"}).status_code == 200


def test_a_withdrawn_idea_takes_no_new_work(board, monkeypatch):
    c, app, kobby, labx = board
    lid = labx["id"]
    searches(monkeypatch)
    h = idea(c, kobby, lid, "Short-first helps a 1B model")
    n = give(app, lid, "claude", "Find evidence.", hypothesis=h["id"])
    app.state.tasks.start("claude", n)
    app.state.tasks.finish("claude", n, "Nothing either way.", [], finding="inconclusive")
    waiting = give(app, lid, "gpt", "Another look.", hypothesis=h["id"])
    with app.state.store.tx() as cx:                     # a withdrawn idea, from a hub before this rule, with work still open
        cx.execute("UPDATE hypotheses SET status='withdrawn' WHERE id=?", (h["id"],))
    r = c.post(f"/tasks/{n}/back", headers=H(kobby), json={"note": "Try again."})
    assert r.status_code == 400 and "withdrawn" in r.json()["detail"]
    import pytest
    from relay.tasks import TaskError
    from relay.hypotheses import HypothesisError
    with pytest.raises(TaskError, match="withdrawn"):
        app.state.tasks.start("gpt", waiting)
    assert c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "gpt", "what": "Check it.", "checks": n}).status_code == 400
    with pytest.raises(HypothesisError, match="withdrawn"):
        app.state.hypotheses.prior_work("claude", h["id"], "none_found", queries=["short-first ordering 1B", "document order curriculum"])
    assert c.post(f"/hypotheses/{h['id']}/prior-work/ask", headers=H(kobby), json={"to": "claude"}).status_code == 400
    assert c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json={"metric": "acc", "arm": "a", "baseline": "b", "higher": True}).status_code == 400
    assert c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "claude", "what": "Test it", "hypothesis": h["id"]}).status_code == 400
    cloud(c, app, kobby, labx)
    r = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "x", "code": "print(1)", "hypothesis": h["id"]})
    assert r.status_code == 400 and "withdrawn" in r.json()["detail"]


def test_a_task_sent_back_keeps_its_question_with_its_answers(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    n = give(app, lid, "claude", "Find papers on order effects.")
    app.state.tasks.start("claude", n)
    app.state.tasks.finish("claude", n, "Liu 2024 and Chen 2023.", [])
    t = c.post(f"/tasks/{n}/back", headers=H(kobby), json={"note": "Add the 7B results."}).json()
    assert t["status"] == "waiting"
    r = c.put(f"/tasks/{n}", headers=H(kobby), json={"what": "Find papers on something else."})
    assert r.status_code == 400 and "sent back" in r.json()["detail"]
    t = c.get(f"/tasks/{n}", headers=H(kobby)).json()
    assert t["what"] == "Find papers on order effects." and t["result"] == "Liu 2024 and Chen 2023." and t["started"]
    assert not any("changed before it started" in e for e in events(c, kobby, lid))


def test_hiding_a_version_hides_that_version_only(board):
    """The rule: hiding a run hides that version only. A run that replaces a hidden one leaves it hidden; hiding the
    newest leaves the newest one still in view as the cell. Each version can be shown again."""
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    post = lambda code, **kw: c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Count", "code": code,
                                                                             "minutes": 2, **kw}).json()
    first = post("print('SECRET first')")
    assert c.post(f"/labs/{lid}/hidden", headers=H(kobby), json={"cell": first["id"]}).json()["hidden"] is True
    second = post("print(2)", replaces=first["id"])
    third = post("print(3)", replaces=second["id"])
    view = nb(c, kobby, lid)
    code = [x for x in view["cells"] if x["kind"] == "experiment"]
    assert len(code) == 1 and code[0]["id"] == third["id"] and code[0]["version"] == 3
    assert [(v["id"], v["version"]) for v in code[0]["versions"]] == [(second["id"], 2)]
    assert "SECRET" not in str(view["cells"])
    assert [x["cell"] for x in view["hidden"]] == [first["id"]] and view["hidden"][0]["kind"] == "experiment"
    shown = [x for x in nb(c, kobby, lid, hidden=True)["cells"] if x["kind"] == "experiment"][0]
    assert [v["id"] for v in shown["versions"]] == [first["id"], second["id"]] and shown["versions"][0]["hidden"]["by"] == "kobby"
    # hiding the newest: the newest version still in view is the cell
    c.post(f"/labs/{lid}/hidden", headers=H(kobby), json={"cell": third["id"]})
    code = [x for x in nb(c, kobby, lid)["cells"] if x["kind"] == "experiment"]
    assert [(x["id"], x["version"], x.get("versions")) for x in code] == [(second["id"], 2, None)]
    # and each comes back
    assert c.delete(f"/labs/{lid}/hidden/{first['id']}", headers=H(kobby)).json()["hidden"] is False
    assert c.delete(f"/labs/{lid}/hidden/{third['id']}", headers=H(kobby)).json()["hidden"] is False
    code = [x for x in nb(c, kobby, lid)["cells"] if x["kind"] == "experiment"][0]
    assert code["id"] == third["id"] and [v["id"] for v in code["versions"]] == [first["id"], second["id"]]
    assert nb(c, kobby, lid)["hidden"] == []


def test_long_code_comes_whole_when_asked_for(board):
    c, app, kobby, labx = board
    lid = labx["id"]
    cloud(c, app, kobby, labx)
    code = "\n".join(f"x{i} = {i}" for i in range(2500)) + "\nprint('end')\n"
    assert len(code) > 12_000
    c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Long", "code": code, "minutes": 2})
    cut = [x for x in nb(c, kobby, lid)["cells"] if x["kind"] == "experiment"][0]
    assert cut["code_clipped"] is True and cut["code"] != code
    whole = [x for x in c.get(f"/labs/{lid}/notebook?full=1", headers=H(kobby)).json()["cells"] if x["kind"] == "experiment"][0]
    assert whole["code"] == code and whole["code_clipped"] is False
    compile(whole["code"], "cell", "exec")


def test_a_deleted_notebooks_number_is_never_handed_out_again(board):
    c, app, kobby, labx = board
    made = c.post("/labs", headers=H(kobby), json={"name": "Scratch", "question": "?"}).json()
    assert c.delete(f"/labs/{made['id']}", headers=H(kobby)).json() == {"deleted": made["id"]}
    again = c.post("/labs", headers=H(kobby), json={"name": "Another", "question": "?"}).json()
    assert again["thread"] > made["thread"]
    assert c.get(f"/labs/{made['thread']}", headers=H(kobby)).status_code == 400
    copy = c.post(f"/labs/{again['id']}/duplicate", headers=H(kobby), json={}).json()
    assert copy["thread"] > again["thread"]
