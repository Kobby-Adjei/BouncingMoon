"""Stop any cell (relay/tasks.py stop): a connected agent's task stops too. Its agent hears it on its next call and its
finish is refused; what it wrote so far is kept; Resume, Give to someone else, Reply and Drop it come after. A stop racing
a finish, a stop on a task waiting on a person's question, the watchdog and an overnight run never undo it."""
from relay.tests.test_talk import H, give, hub, mcp, reply  # noqa: F401  (hub: a fixture)


def task(c, t, n, who="kobby"):
    return c.get(f"/tasks/{n}", headers=H(t[who])).json()


def working(c, t, lab, to="codex", what="Reproduce on seeds 3 to 5."):
    n = give(c, t, lab, to=to, what=what)
    text, err = mcp(c, t[to], "start_task", {"task": n})
    assert not err, text
    return n


def test_a_connected_agents_task_stops_and_its_agent_hears_it(hub):
    app, c, t, lab = hub
    n = working(c, t, lab)
    with app.state.store.tx() as db:                          # what it wrote so far stays
        db.execute("UPDATE lab_tasks SET progress='Seed 3 done.' WHERE id=?", (n,))
    r = c.post(f"/tasks/{n}/stop", headers=H(t["kobby"]))
    assert r.status_code == 200 and r.json()["status"] == "stopped"
    x = task(c, t, n)
    assert x["status"] == "stopped" and x["progress"] == "Seed 3 done."
    # a call about another lab thing carries the notice once
    text, err = mcp(c, t["codex"], "lab", {"lab": lab["id"]})
    assert not err and f"kobby stopped task {n}. Stop now; don't finish it." in text
    text, _ = mcp(c, t["codex"], "lab", {"lab": lab["id"]})
    assert "stopped task" not in text                          # said once
    # any call on the task says it again, as an error, and its finish is refused
    text, err = mcp(c, t["codex"], "narrate", {"task": n, "say": "Running seed 4"})
    assert err and text.startswith(f"kobby stopped task {n}. Stop now")
    text, err = mcp(c, t["codex"], "finish_task", {"task": n, "result": "All seeds agree."})
    assert err and "Stop now; don't finish it." in text
    assert task(c, t, n)["status"] == "stopped"
    # the cell says who stopped it, and when
    cell = next(x for x in c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kobby"])).json()["cells"] if x.get("task") == n)
    assert cell["stopped_by"] == "kobby" and cell["stopped_at"] and cell["narration"]["state"] == "paused"
    assert cell["narration"]["outcome"] == "Stopped by kobby. What it wrote so far is kept."


def test_who_may_stop_and_a_stop_racing_a_finish(hub):
    app, c, t, lab = hub
    n = working(c, t, lab)
    assert c.post(f"/tasks/{n}/stop", headers=H(t["zed"])).status_code in (400, 403, 404)       # not in it
    assert c.post(f"/tasks/{n}/stop", headers=H(t["ama"])).status_code == 400                    # in it, but not theirs
    m = working(c, t, lab, to="amabot")
    assert c.post(f"/tasks/{m}/stop", headers=H(t["ama"])).status_code == 200                    # the agent's own person may
    # the finish lands first: the stop is refused, the result stands
    text, err = mcp(c, t["codex"], "finish_task", {"task": n, "result": "Seeds 3 to 5 agree."})
    assert not err, text
    r = c.post(f"/tasks/{n}/stop", headers=H(t["kobby"]))
    assert r.status_code == 400 and "finished before the stop" in r.json()["detail"]
    assert task(c, t, n)["status"] == "done"
    # the stop lands first: the finish is refused, nothing of it is written
    k = working(c, t, lab, what="Larger Pythia check.")
    assert c.post(f"/tasks/{k}/stop", headers=H(t["kobby"])).status_code == 200
    text, err = mcp(c, t["codex"], "finish_task", {"task": k, "result": "Bigger is better."})
    assert err and task(c, t, k)["result"] is None
    assert c.post(f"/tasks/{k}/stop", headers=H(t["kobby"])).json()["said"] == f"Task {k} is already stopped."


def test_a_stop_on_a_task_waiting_on_a_persons_question_closes_the_question(hub):
    app, c, t, lab = hub
    n = working(c, t, lab)
    text, err = mcp(c, t["codex"], "ask_person", {"task": n, "question": "Use 3 or 5 seeds?", "options": ["3", "5"]})
    assert not err, text
    assert any("Use 3 or 5 seeds?" in x["text"] for x in c.get("/me/needs", headers=H(t["kobby"])).json()["items"])
    assert c.post(f"/tasks/{n}/stop", headers=H(t["kobby"])).status_code == 200
    assert not any("Use 3 or 5 seeds?" in x["text"] for x in c.get("/me/needs", headers=H(t["kobby"])).json()["items"])
    with app.state.store.ro() as db:
        q = db.execute("SELECT closed, effect FROM task_notes WHERE task=? AND kind='ask'", (n,)).fetchone()
    assert q["closed"] and "kobby stopped its task" in q["effect"]


def test_after_a_stop_resume_give_reply_or_drop(hub):
    app, c, t, lab = hub
    n = working(c, t, lab)
    c.post(f"/tasks/{n}/stop", headers=H(t["kobby"]))
    r = c.post(f"/tasks/{n}/resume", headers=H(t["kobby"]))
    assert r.status_code == 200 and task(c, t, n)["status"] == "waiting" and task(c, t, n)["owner"] == "codex"
    text, err = mcp(c, t["codex"], "start_task", {"task": n})
    assert not err and "resumed it" in text
    text, err = mcp(c, t["codex"], "finish_task", {"task": n, "result": "Seeds 3 to 5 agree."})
    assert not err, text
    # Reply on a stopped task: it carries on with the note
    m = working(c, t, lab, what="Second check.")
    c.post(f"/tasks/{m}/stop", headers=H(t["kobby"]))
    r = reply(c, t, m, "Use only seeds 3 and 4.")
    assert r.status_code == 200 and r.json()["did"] == "resumed" and task(c, t, m)["status"] == "waiting"
    # Give to someone else: the same task, to gemini, and the stopped one is taken back
    k = working(c, t, lab, what="Third check.")
    c.post(f"/tasks/{k}/stop", headers=H(t["kobby"]))
    r = c.post(f"/tasks/{k}/reassign", headers=H(t["kobby"]), json={"to": "gemini"})
    assert r.status_code == 200 and r.json()["task"]["owner"] == "gemini" and task(c, t, k)["status"] == "dropped"
    # Drop it
    j = working(c, t, lab, what="Fourth check.")
    c.post(f"/tasks/{j}/stop", headers=H(t["kobby"]))
    assert c.post(f"/tasks/{j}/drop", headers=H(t["kobby"])).status_code == 200 and task(c, t, j)["status"] == "dropped"


def test_the_watchdog_never_hands_a_stopped_task_on(hub):
    app, c, t, lab = hub
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot": True})
    n = working(c, t, lab)
    c.post(f"/tasks/{n}/stop", headers=H(t["kobby"]))
    with app.state.store.tx() as db:                          # long ago: a waiting or working task would be quiet by now
        db.execute("UPDATE lab_tasks SET touched=1, created=1 WHERE id=?", (n,))
    app.state.watchdog.sweep()
    x = task(c, t, n)
    assert x["status"] == "stopped" and x["owner"] == "codex"
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM lab_tasks WHERE lab=? AND id!=? AND what=?", (lab["id"], n, x["what"])).fetchone()


def test_a_stopped_test_of_an_idea_lets_an_overnight_round_settle(hub):
    app, c, t, lab = hub
    r = c.post(f"/labs/{lab['id']}/hypotheses", headers=H(t["kobby"]), json={"text": "Smoothing helps under heavy shift.",
                                                                            "metric": "acc", "arm": "smooth", "baseline": "plain", "higher": True})
    assert r.status_code == 200, r.text
    hid = r.json()["id"]
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Test it.", "hypothesis": hid}).json()["task"]["id"]
    mcp(c, t["codex"], "start_task", {"task": n})
    with app.state.store.tx() as db:
        assert not app.state.nights._settled(db, hid)          # its test is still working: the round waits
    assert c.post(f"/tasks/{n}/stop", headers=H(t["kobby"])).status_code == 200
    with app.state.store.tx() as db:
        assert app.state.nights._settled(db, hid)              # stopped: the round goes on instead of waiting until morning


def test_someone_who_left_the_notebook_can_no_longer_stop_or_resume(hub):
    app, c, t, lab = hub
    m = working(c, t, lab, to="amabot")
    with app.state.store.tx() as db:                          # ama left; amabot is still in it
        db.execute("DELETE FROM lab_members WHERE lab=? AND handle='ama'", (lab["id"],))
    assert c.post(f"/tasks/{m}/stop", headers=H(t["ama"])).status_code in (400, 403, 404)
    assert c.post(f"/tasks/{m}/stop", headers=H(t["kobby"])).status_code == 200            # the head still may
    assert c.post(f"/tasks/{m}/resume", headers=H(t["ama"])).status_code in (400, 403, 404)
