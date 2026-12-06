"""Night work nobody picks up goes to someone who can do it: a test held by a helper whose computer stopped listening
goes to another tester, a check to another company's agent than the work's author, never the same company, and with
nobody to take it, it is taken back as before. And a check that keeps failing after fixes goes to the person after
two rounds, instead of another round."""
from relay.tests.test_campaigns import night, open_tasks
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, hyp, opened  # noqa: F401  (board is a fixture)


def helper(c, app, kobby, labx, name="codex-mac", role="researcher"):
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": name, "app": "codex"}).json()
    tok = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "machine": "Mac"})
    assert c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": name, "role": role}).status_code == 200
    return tok


def busy(app, labx, who):
    """An open task of someone else's, so the night's pick (fewest open tasks) goes past them."""
    with app.state.store.tx() as cx:
        app.state.tasks.give(cx, "kobby", labx["id"], who, f"Something else for {who}.")


def asleep(app, handle, *tasks):
    """The helper's computer stopped listening, and its night tasks have had nothing from it for 25 minutes."""
    now = app.state.tasks.hub.now()
    with app.state.store.tx() as cx:
        cx.execute("UPDATE agents SET listener_seen=? WHERE handle=?", (now - 3600, handle))
        for n in tasks:
            cx.execute("UPDATE lab_tasks SET touched=?, created=? WHERE id=?", (now - 1500, now - 1500, n))


def row(app, n):
    with app.state.store.ro() as cx:
        return cx.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()


def test_a_quiet_night_test_goes_to_another_tester(board):
    c, app, kobby, labx = board
    helper(c, app, kobby, labx)
    busy(app, labx, "claude")
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    k = night(c, kobby, labx, per_round=1)
    old = next(t for t in open_tasks(app, labx["id"], "codex-mac") if t["hypothesis"] == h["id"])
    asleep(app, "codex-mac", old["id"])
    app.state.nights.tick()
    assert row(app, old["id"])["status"] == "dropped"
    new = [t for t in open_tasks(app, labx["id"], "claude") if t["hypothesis"] == h["id"]]
    assert len(new) == 1 and new[0]["purpose"] == "night" and new[0]["what"] == old["what"]
    assert new[0]["brief"] == old["brief"]                                   # the night's brief, word for word
    with app.state.store.ro() as cx:
        note = cx.execute("SELECT text FROM task_notes WHERE task=?", (new[0]["id"],)).fetchone()
    assert note and note["text"].startswith(f"Handing over from codex-mac, who had task {old['id']}.")
    k = c.get(f"/nights/{k['id']}", headers=H(kobby)).json()
    assert k["status"] == "running" and k["round"] == 1                     # the round waits for the new test


def test_a_quiet_night_check_goes_to_another_company_never_the_authors(board):
    c, app, kobby, labx = board
    helper(c, app, kobby, labx, role="skeptic")                              # OpenAI, as gpt is
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-two"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude-two", "role": "skeptic"})   # Anthropic, as the author
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    night(c, kobby, labx, per_round=1)
    work = next(t for t in open_tasks(app, labx["id"], "claude") if t["hypothesis"] == h["id"])
    ev = opened(app, labx, "claude", work["id"])
    app.state.tasks.finish("claude", work["id"], "It supports it.", [], finding="supports",
                           claims=[{"text": "what the source says", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    busy(app, labx, "gpt")
    app.state.nights.tick()
    chk = next(t for t in open_tasks(app, labx["id"], "codex-mac") if t["checks"] == work["id"])
    asleep(app, "codex-mac", chk["id"])
    app.state.nights.tick()
    assert row(app, chk["id"])["status"] == "dropped"
    again = [t for t in open_tasks(app, labx["id"]) if t["checks"] == work["id"]]
    assert [t["owner"] for t in again] == ["gpt"] and again[0]["purpose"] == "night" and again[0]["kind"] == "check"
    assert not [t for t in open_tasks(app, labx["id"], "claude-two") if t["checks"] == work["id"]]


def test_with_only_the_authors_company_left_a_quiet_check_is_taken_back(board):
    c, app, kobby, labx = board
    helper(c, app, kobby, labx, role="skeptic")
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-two"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude-two", "role": "skeptic"})
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    night(c, kobby, labx, per_round=1)
    work = next(t for t in open_tasks(app, labx["id"], "claude") if t["hypothesis"] == h["id"])
    ev = opened(app, labx, "claude", work["id"])
    app.state.tasks.finish("claude", work["id"], "It supports it.", [], finding="supports",
                           claims=[{"text": "what the source says", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    with app.state.store.tx() as cx:                                         # gpt leaves: the only rival left is the helper
        cx.execute("DELETE FROM lab_members WHERE lab=? AND handle='gpt'", (labx["id"],))
    app.state.nights.tick()
    chk = next(t for t in open_tasks(app, labx["id"], "codex-mac") if t["checks"] == work["id"])
    asleep(app, "codex-mac", chk["id"])
    app.state.nights.tick()
    assert row(app, chk["id"])["status"] == "dropped"
    assert not [t for t in open_tasks(app, labx["id"]) if t["checks"] == work["id"]]   # never to claude-two, the author's company


def test_with_nobody_else_a_quiet_night_test_is_taken_back(board):
    c, app, kobby, labx = board
    helper(c, app, kobby, labx)
    busy(app, labx, "claude")
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    night(c, kobby, labx, per_round=1)
    old = next(t for t in open_tasks(app, labx["id"], "codex-mac") if t["hypothesis"] == h["id"])
    with app.state.store.tx() as cx:
        cx.execute("DELETE FROM lab_members WHERE lab=? AND handle IN ('claude','gpt')", (labx["id"],))
    asleep(app, "codex-mac", old["id"])
    app.state.nights.tick()
    assert row(app, old["id"])["status"] == "dropped"
    assert not [t for t in open_tasks(app, labx["id"]) if t["hypothesis"] == h["id"]]


def test_a_check_that_keeps_failing_goes_to_the_person_after_two_rounds(board):
    c, app, kobby, labx = board
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": True}).json()["autopilot"] is True
    tasks = app.state.tasks
    with app.state.store.tx() as cx:
        work = tasks.give(cx, "kobby", labx["id"], "claude", "Measure the effect of short-first ordering.")["task"]["id"]
    tasks.finish("claude", work, "It helps by 2 points.", [])
    fixes = []
    for i in range(3):
        with app.state.store.tx() as cx:
            chk = tasks.give(cx, "kobby", labx["id"], "gpt", f"Check task {work}.", checks=work)["task"]["id"]
        out = tasks.finish("gpt", chk, f"It doesn't hold, round {i + 1}.", [], "fails")
        fix = [t for t in open_tasks(app, labx["id"], "claude") if "didn't hold" in t["what"]]
        if i < 2:                                                           # rounds 1 and 2: the author gets the fix
            assert len(fix) == 1 and fix[0]["from_task"] == chk
            fixes.append(fix[0]["id"])
            tasks.finish("claude", fix[0]["id"], f"Fixed, round {i + 1}.", [])
            work = fix[0]["id"]
        else:                                                               # round 3: the person decides, no third fix
            assert not fix
            mine = [t for t in open_tasks(app, labx["id"], "kobby") if "Decide" in t["what"]]
            assert len(mine) == 1 and f"after 2 rounds of fixes" in mine[0]["what"] and "one more fix" in mine[0]["what"]
            assert "kobby" in out["said"]
    assert len(fixes) == 2
    needs = c.get(f"/labs/{labx['id']}/work", headers=H(kobby)).json()["needs_you"]
    assert any(x["kind"] == "yours" for x in needs)


def test_a_quiet_proposal_goes_to_another_member_and_the_night_waits_for_it(board):
    c, app, kobby, labx = board
    with app.state.store.tx() as cx:                                         # the helper is the lead: it proposes first
        cx.execute("UPDATE lab_members SET role='researcher' WHERE lab=? AND role='lead'", (labx["id"],))
    helper(c, app, kobby, labx, role="lead")
    k = night(c, kobby, labx, per_round=1)                                   # an empty board: round 1 starts with a proposal

    def proposing():
        with app.state.store.ro() as cx:
            return cx.execute("SELECT proposing FROM campaigns WHERE id=?", (k["id"],)).fetchone()["proposing"]
    old = proposing()
    assert old and row(app, old)["owner"] == "codex-mac"
    asleep(app, "codex-mac", old)
    app.state.nights.tick()
    assert row(app, old)["status"] == "dropped"
    assert c.get(f"/nights/{k['id']}", headers=H(kobby)).json()["status"] == "running"
    assert proposing() and proposing() != old
    new = row(app, proposing())
    assert new["status"] == "waiting" and new["owner"] != "codex-mac" and new["purpose"] == "night"


def test_a_quiet_check_never_goes_to_whoever_already_has_a_check_of_it(board):
    c, app, kobby, labx = board
    helper(c, app, kobby, labx, role="skeptic")
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    night(c, kobby, labx, per_round=1)
    work = next(t for t in open_tasks(app, labx["id"], "claude") if t["hypothesis"] == h["id"])
    ev = opened(app, labx, "claude", work["id"])
    app.state.tasks.finish("claude", work["id"], "It supports it.", [], finding="supports",
                           claims=[{"text": "what the source says", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    busy(app, labx, "gpt")
    app.state.nights.tick()
    chk = next(t for t in open_tasks(app, labx["id"], "codex-mac") if t["checks"] == work["id"])
    with app.state.store.tx() as cx:                                         # gpt already holds a check of the same work
        app.state.tasks.give(cx, "kobby", labx["id"], "gpt", f"Check task {work['id']}.", checks=work["id"])
    asleep(app, "codex-mac", chk["id"])
    app.state.nights.tick()
    assert row(app, chk["id"])["status"] == "dropped"
    assert [t["owner"] for t in open_tasks(app, labx["id"]) if t["checks"] == work["id"]] == ["gpt"]   # one copy, not two


def test_a_reassigned_fix_still_counts_toward_the_two_rounds(board):
    c, app, kobby, labx = board
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": True}).json()["autopilot"] is True
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-two"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude-two", "role": "researcher"})
    tasks = app.state.tasks
    with app.state.store.tx() as cx:
        work = tasks.give(cx, "kobby", labx["id"], "claude", "Measure the effect of short-first ordering.")["task"]["id"]
    tasks.finish("claude", work, "It helps by 2 points.", [])
    for i in range(3):
        with app.state.store.tx() as cx:
            chk = tasks.give(cx, "kobby", labx["id"], "gpt", f"Check task {work}.", checks=work)["task"]["id"]
        tasks.finish("gpt", chk, f"It doesn't hold, round {i + 1}.", [], "fails")
        fix = [t for t in open_tasks(app, labx["id"]) if "didn't hold" in t["what"] and t["owner"] != "kobby"]
        if i == 2:
            assert not fix and [t for t in open_tasks(app, labx["id"], "kobby") if "Decide" in t["what"]]
            break
        n = fix[0]["id"]
        if i == 1:                                                          # the head gives the 2nd fix to someone else
            with app.state.store.tx() as cx:
                n = tasks.move(cx, "kobby", tasks.row(cx, n), "claude-two", app.state.labs.row(cx, labx["id"]))["task"]["id"]
            assert row(app, n)["from_task"] == chk
        owner = row(app, n)["owner"]
        try:
            tasks.finish(owner, n, f"Fixed, round {i + 1}.", [])
        except Exception as e:                                              # the handover note is read first
            assert "Not finished yet" in str(e)
            tasks.finish(owner, n, f"Fixed, round {i + 1}.", [])
        work = n


def test_in_a_blind_step_a_quiet_night_task_is_taken_back_not_handed_over(board):
    c, app, kobby, labx = board
    import json
    helper(c, app, kobby, labx)
    busy(app, labx, "claude")
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    night(c, kobby, labx, per_round=1)
    old = next(t for t in open_tasks(app, labx["id"], "codex-mac") if t["hypothesis"] == h["id"])
    with app.state.store.tx() as cx:
        lab = app.state.labs.row(cx, labx["id"])
        steps = json.loads(lab["steps"])
        steps[lab["step"]]["blind"] = True
        cx.execute("UPDATE labs SET steps=? WHERE id=?", (json.dumps(steps), labx["id"]))
    from relay.labs import is_blind
    assert is_blind(steps[lab["step"]])
    asleep(app, "codex-mac", old["id"])
    app.state.nights.tick()
    assert row(app, old["id"])["status"] == "dropped"
    assert not [t for t in open_tasks(app, labx["id"]) if t["hypothesis"] == h["id"]]
