"""A task stuck on a hub rule (a notebook kept to its own papers) isn't reopened while the rule still holds: an answer that
changes nothing would only get it stuck the same way (one task reopened 9 times in a day). The head's "go ahead" opens
outside sources and reopens it; a reply that doesn't, says what would."""
from relay.tests.test_helpers_in_labs import helper, hub  # noqa: F401  (hub is a fixture)
from relay.tests.test_hosted import H
from relay.tests.test_wake_agrees import lab_of, mcp


def stuck_on_papers(c, app, kobby):
    tok = helper(c, kobby, "cc", "claude-code")
    lab = lab_of(c, kobby, [{"handle": "cc", "role": "lead"}])
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"papers_only": True})
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Find prior work on tap sounds."}).json()["task"]["id"]
    said, _, err = mcp(c, tok, "start_task", {"task": n})
    assert not err, said
    text, _, err = mcp(c, tok, "search_papers", {"query": "tap water acoustics", "task": n})
    assert err                                               # kept to its own papers: refused
    said, _, err = mcp(c, tok, "finish_task", {"task": n, "result": "Outside sources are blocked here, so I can't search.",
                                            "stuck": True, "ask": "Open outside sources?",
                                            "options": ["Open outside sources", "Keep to its papers"]})
    assert not err, said
    return tok, lab, n


def test_a_reply_that_changes_nothing_doesnt_reopen_it(hub):
    c, app, kobby = hub
    tok, lab, n = stuck_on_papers(c, app, kobby)
    for text in ("Keep to its papers", "Why did it stop?"):
        r = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": text})
        assert r.status_code == 200 and r.json()["did"] == "kept" and "go ahead" in r.json()["said"], r.text
    with app.state.store.ro() as db:
        assert db.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"] == "stuck"


def test_the_heads_go_ahead_opens_outside_sources_and_reopens_it(hub):
    c, app, kobby = hub
    tok, lab, n = stuck_on_papers(c, app, kobby)
    r = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Approve"})
    assert r.status_code == 200 and "Outside sources are open now" in r.json()["said"]
    assert c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["papers_only"] is False
    with app.state.store.ro() as db:
        row = db.execute("SELECT status, blocked_by FROM lab_tasks WHERE id=?", (n,)).fetchone()
    assert row["status"] in ("waiting", "working") and row["blocked_by"] is None


def test_once_the_head_opened_sources_in_settings_any_answer_reopens_it(hub):
    c, app, kobby = hub
    tok, lab, n = stuck_on_papers(c, app, kobby)
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"papers_only": False})
    assert c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Try now."}).status_code == 200


def test_only_a_whole_yes_opens_sources(hub):
    from relay.talk import OPEN_SOURCES, go_ahead
    yes = lambda t: go_ahead(t) or bool(OPEN_SOURCES.fullmatch(t.strip().lower()))
    for t in ("Open outside sources", "Approve", "go ahead", "Yes, open them"):
        assert yes(t), t
    for t in ("Open question: should we keep the restriction?", "I approve keeping papers closed", "Don't open them",
              "Keep to its papers"):
        assert not yes(t), t


def test_a_giver_who_isnt_the_head_leaves_a_note_and_it_stays_stuck(hub):
    c, app, kobby = hub
    tok, lab, n = stuck_on_papers(c, app, kobby)
    with app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET giver='ama' WHERE id=?", (n,))
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.post(f"/labs/{lab['id']}/members", headers=H(kobby), json={"handle": "ama", "role": "member"})
    r = c.post(f"/tasks/{n}/reply", headers=H(ama), json={"text": "Go ahead"})
    assert r.status_code == 200 and r.json()["did"] == "kept" and "Only kobby" in r.json()["said"], r.text
    assert c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["papers_only"] is True
