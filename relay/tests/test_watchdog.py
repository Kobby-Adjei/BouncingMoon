"""The live watchdog (Dec 11): a day of a live notebook needed a person to step in again and again: work a connected
agent never picked up, a question the work had already answered, checks that could never end. Each sweep now mends what
the hub knows how to mend, and reports every rule that still breaks."""
import pytest

from relay import hosted as HO
from relay import watchdog as WD
from relay.tests.test_hosted import H, SCRIPT, SEEN, FakeChat, until, lab  # noqa: F401  (fixture)


@pytest.fixture
def hub(lab):
    """kobby's notebook: glm and kimi run here, codex is a connected agent (its helper is on someone's computer)."""
    c, app, kobby = lab
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-the-key-0001"}).json()["saved"]
    for name in ("glm", "kimi"):
        assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": name}).status_code == 200
        SCRIPT[name] = []
    c.post("/agents", headers=H(kobby), json={"handle": "codex"})
    original = FakeChat.step

    def step(self, on_text, stopping):
        return HO.Turn("", [("f", "finish_task", {"result": f"Done by {self.me}.", "finding": "inconclusive"})], "tools", 100, 50)
    FakeChat.step = step
    yield c, app, kobby
    FakeChat.step = original


def notebook(c, kobby, autopilot):
    labx = c.post("/labs", headers=H(kobby), json={"name": "Pictures", "question": "Does a wrong picture mislead?", "method": "ready_standard",
                                                   "members": [{"handle": "glm", "role": "lead"}, {"handle": "kimi", "role": "researcher"},
                                                               {"handle": "codex", "role": "researcher"}]}).json()
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": autopilot})
    return labx


def tasks(app, labx):
    with app.state.store.ro() as cx:
        return [dict(r) for r in cx.execute("SELECT * FROM lab_tasks WHERE lab=? ORDER BY id", (labx["id"],))]


def give(c, kobby, labx, to, what):
    r = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": to, "what": what})
    assert r.status_code == 200, r.text
    return r.json()["task"]["id"]


def age(app, n, seconds):
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET created=created-?, touched=COALESCE(touched, created)-? WHERE id=?", (seconds, seconds, n))


def quiet(app):
    until(lambda: not app.state.hosted.running, 10)


def test_on_autopilot_work_nobody_picks_up_goes_to_an_agent_that_runs_here_and_gets_done(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=True)
    quiet(app)
    n = give(c, kobby, labx, "codex", "Prepare the picture data.")
    assert app.state.watchdog.unpicked() == []                    # not an hour yet: it waits for codex
    age(app, n, WD.PICKUP_AFTER + 60)
    moved = app.state.watchdog.sweep()["handed"]
    assert [x[0] for x in moved] == [n] and moved[0][2] in ("glm", "kimi")
    done = until(lambda: next((t for t in tasks(app, labx) if t["what"] == "Prepare the picture data." and t["status"] == "done"), None), 10)
    assert done["owner"] == moved[0][2]
    with app.state.store.ro() as cx:
        said = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert any(f"codex hadn't picked up task {n} in an hour, so it went to" in x for x in said)
    assert app.state.watchdog.sweep()["handed"] == []             # once


def test_with_autopilot_off_work_nobody_picks_up_stays_for_the_person(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    quiet(app)
    n = give(c, kobby, labx, "codex", "Prepare the picture data.")
    age(app, n, WD.PICKUP_AFTER + 60)
    assert app.state.watchdog.sweep()["handed"] == []
    assert next(t for t in tasks(app, labx) if t["id"] == n)["owner"] == "codex"
    # its card says so, and offers it to another agent (labs.problems "quiet")
    probs = c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["problems"]
    assert any(p["kind"] == "quiet" and p["task"] == n for p in probs)


def test_a_task_that_nothing_runs_is_started_again(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    quiet(app)
    with app.state.store.tx() as cx:                              # left waiting by a restart: never queued in this process
        now = app.state.hosted.hub.now()
        n = cx.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,turn) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (labx["id"], 0, "work", "kimi", "kobby", "Read the dataset card.", "waiting", now - WD.SILENT_AFTER - 60,
                        now - WD.SILENT_AFTER - 60, 999)).lastrowid
    assert app.state.watchdog.sweep()["restarted"] == [n]
    until(lambda: next((t for t in tasks(app, labx) if t["id"] == n and t["status"] == "done"), None), 10)
    assert app.state.watchdog.sweep()["restarted"] == []


def test_a_paused_notebook_or_a_task_waiting_on_a_question_isnt_started(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    quiet(app)
    with app.state.store.tx() as cx:
        now = app.state.hosted.hub.now()
        n = cx.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,turn) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (labx["id"], 0, "work", "kimi", "kobby", "Read the card.", "working", now - 5000, now - 5000, 999)).lastrowid
        cx.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,blocking) VALUES (?,?,?,?,?,?,1)", (n, labx["id"], "kimi", "ask", "Which card?", now - 5000))
    assert app.state.watchdog.silent() == []


def test_a_question_the_work_has_since_answered_is_closed_and_its_agent_carries_on(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    quiet(app)
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={
        "text": "A wrong caption lowers accuracy", "metric": "acc", "arm": "wrong", "baseline": "plain", "higher": False, "seeds": 5}).json()
    with app.state.store.tx() as cx:
        now = app.state.hosted.hub.now()
        ask_on = cx.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,turn,hypothesis) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (labx["id"], 0, "work", "kimi", "kobby", "Run the caption test under the idea.", "working", now - 100, now - 100, 1, h["id"])).lastrowid
        q = cx.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,blocking,options) VALUES (?,?,?,?,?,?,1,?)",
                       (ask_on, labx["id"], "kimi", "ask", "Approve the rerun?", now - 90, '["Approve", "Do not rerun"]')).lastrowid
    assert app.state.watchdog.stale_asks() == []                  # nothing has answered it yet
    with app.state.store.tx() as cx:                              # then another task did that work on the same idea
        cx.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,turn,hypothesis,finished,result) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (labx["id"], 0, "work", "glm", "kobby", "Rerun it.", "done", now - 80, now - 10, 2, h["id"], now - 10, "Ran it: 95.0% vs 68.5%."))
    assert app.state.watchdog.sweep()["closed"] == [(ask_on, q)]
    with app.state.store.ro() as cx:
        ans = cx.execute("SELECT * FROM task_notes WHERE answers=?", (q,)).fetchone()
        assert ans["by"] == "relay" and "did this work on the same idea since you asked" in ans["text"]
        assert cx.execute("SELECT closed FROM task_notes WHERE id=?", (q,)).fetchone()["closed"]
    until(lambda: next((t for t in tasks(app, labx) if t["id"] == ask_on and t["status"] == "done"), None), 10)
    assert app.state.watchdog.stale_asks() == []


def test_a_rule_it_cant_mend_is_reported_once_and_marked_gone_when_mended(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    quiet(app)
    with app.state.store.tx() as cx:                              # two open wrap-ups of one step: a broken rule
        now = app.state.hosted.hub.now()
        cx.execute("UPDATE labs SET step=3 WHERE id=?", (labx["id"],))
        ids = [cx.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,turn,purpose,held) VALUES (?,?,?,?,?,?,?,?,?,?,?,1)",
                          (labx["id"], 3, "work", "glm", "relay", "Wrap up.", "waiting", now, now, 9 + i, "wrapup")).lastrowid for i in range(2)]
    found = app.state.watchdog.sweep()["found"]
    assert any(x.startswith("one_coordinator:") for x in found)
    app.state.watchdog.sweep()
    seen = c.get("/watch", headers=H(kobby)).json()["findings"]
    row = next(f for f in seen if f["text"].startswith("one_coordinator:"))
    assert row["seen"] == 2 and row["gone"] is None
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='dropped' WHERE id=?", (ids[1],))
    app.state.watchdog.sweep()
    assert not any(f["text"].startswith("one_coordinator:") for f in c.get("/watch", headers=H(kobby)).json()["findings"])
    assert any(f["gone"] for f in c.get("/watch?all=1", headers=H(kobby)).json()["findings"])
    # the hub's owner only
    other = c.post("/agents", headers=H(kobby), json={"handle": "ana", "role": "human"}).json().get("token")
    if other:
        assert c.get("/watch", headers=H(other)).status_code == 403


def test_on_autopilot_a_step_left_with_nothing_open_starts_again_and_only_so_often(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=True)
    assert c.post(f"/labs/{labx['id']}/begin", headers=H(kobby)).status_code == 200
    quiet(app)
    with app.state.store.tx() as cx:                              # the head took back the step's only start: nothing open, nothing asked
        cx.execute("UPDATE lab_tasks SET status='dropped' WHERE lab=? AND status IN ('waiting','working','stuck')", (labx["id"],))
        cx.execute("UPDATE lab_tasks SET touched=touched-?, created=created-? WHERE lab=?", (WD.SILENT_AFTER + 60, WD.SILENT_AFTER + 60, labx["id"]))
    with app.state.store.ro() as cx:
        step = cx.execute("SELECT step FROM labs WHERE id=?", (labx["id"],)).fetchone()["step"]
    resumed = app.state.watchdog.sweep()["resumed"]
    assert [x[0] for x in resumed] == [labx["id"]]
    with app.state.store.ro() as cx:
        said = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert f"Nothing was open in step {step + 1}, so BouncingMoon started it again." in said
    assert app.state.watchdog.stalled() == []                     # it just moved: not again
    quiet(app)
    for _ in range(WD.RESTARTS_MAX + 2):                          # keeps stalling: it stops starting it
        with app.state.store.tx() as cx:
            if cx.execute("SELECT step FROM labs WHERE id=?", (labx["id"],)).fetchone()["step"] != step:
                break
            cx.execute("UPDATE lab_tasks SET status='dropped' WHERE lab=? AND status IN ('waiting','working','stuck')", (labx["id"],))
            cx.execute("UPDATE lab_tasks SET touched=touched-?, created=created-? WHERE lab=?", (WD.SILENT_AFTER + 60, WD.SILENT_AFTER + 60, labx["id"]))
        app.state.watchdog.stalled()
        quiet(app)
    with app.state.store.ro() as cx:
        starts = cx.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND step=? AND purpose='kickoff'", (labx["id"], step)).fetchone()[0]
    assert starts <= WD.RESTARTS_MAX + 1


def test_a_task_stuck_in_an_earlier_step_doesnt_keep_a_stalled_step_from_starting_again(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=True)
    assert c.post(f"/labs/{labx['id']}/begin", headers=H(kobby)).status_code == 200
    quiet(app)
    with app.state.store.tx() as cx:                              # step 2's work is all done; a step-1 task was left stuck
        cx.execute("UPDATE lab_tasks SET status='done', finished=created WHERE lab=? AND status IN ('waiting','working','stuck')", (labx["id"],))
        cx.execute("UPDATE lab_tasks SET step=1 WHERE lab=?", (labx["id"],))
        cx.execute("UPDATE labs SET step=1 WHERE id=?", (labx["id"],))
        now = app.state.hosted.hub.now()
        cx.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,turn) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (labx["id"], 0, "work", "glm", "kimi", "Finish the pilot check.", "stuck", now, now, 99))
        cx.execute("UPDATE lab_tasks SET touched=touched-?, created=created-? WHERE lab=?", (WD.SILENT_AFTER + 60, WD.SILENT_AFTER + 60, labx["id"]))
    resumed = app.state.watchdog.stalled()
    assert [x[0] for x in resumed] == [labx["id"]]
    with app.state.store.ro() as cx:
        said = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert "Nothing was open in step 2, so BouncingMoon started it again." in said


def test_a_task_stuck_waiting_for_its_runs_ok_goes_once_the_run_is_decided_and_the_step_starts_again(hub):
    """Dec 15, a live notebook of connected agents: an agent's task stopped as stuck, asking for its run's OK. The OK
    came, the run ran and its result came back as its own task, but the stuck task stayed, and a step with work open is
    never started again: the night sat still. Its run decided, the stuck task goes, and the quiet step starts again."""
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=True)
    assert c.post(f"/labs/{labx['id']}/begin", headers=H(kobby)).status_code == 200
    quiet(app)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='done', finished=created WHERE lab=? AND status IN ('waiting','working','stuck')", (labx["id"],))
        step = cx.execute("SELECT step, thread FROM labs WHERE id=?", (labx["id"],)).fetchone()
        now = app.state.hosted.hub.now()
        cur = cx.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,turn) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (labx["id"], step["step"], "work", "codex", "glm", "Run the pilot on the small model.", "stuck", now, now, 99))
        stuck = cur.lastrowid
        def run(rid, status):
            cx.execute("INSERT INTO experiments(id,thread,proposed_by,title,filename,code,preset,minutes,status,created,updated,task)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (rid, step["thread"], "codex", "Pilot", "run.py", "print(1)", "python", 10, status, now, now, stuck))
        run("ex_wait", "proposed")
    assert stuck not in app.state.tasks.moot()                     # its run still waits for the OK: it stays
    for status in ("approved", "running", "stopped"):              # approved but not over, or over with no result task: it stays
        with app.state.store.tx() as cx:
            cx.execute("UPDATE experiments SET status=? WHERE id='ex_wait'", (status,))
        assert stuck not in app.state.tasks.moot()
    with app.state.store.tx() as cx:                               # a run proposed after it stopped isn't what it waits on
        run("ex_later", "done"); cx.execute("UPDATE experiments SET created=? WHERE id='ex_later'", (now + 5,))
        cx.execute("UPDATE experiments SET status='proposed' WHERE id='ex_wait'")
    assert stuck not in app.state.tasks.moot()
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='failed', finished=? WHERE id='ex_wait'", (now,))     # its run is over
        back = WD.SILENT_AFTER + 60                                # and all of it a while ago
        cx.execute("UPDATE lab_tasks SET touched=touched-?, created=created-? WHERE lab=?", (back, back, labx["id"]))
        cx.execute("UPDATE experiments SET created=created-?, finished=finished-? WHERE task=?", (back, back, stuck))
    out = app.state.watchdog.sweep()
    assert stuck in out["mooted"]
    with app.state.store.ro() as cx:                               # the step moves again: its lead wraps it up or starts it again
        moving = cx.execute("SELECT purpose FROM lab_tasks WHERE lab=? AND step=? AND id>? AND purpose IN ('wrapup','kickoff')",
                            (labx["id"], step["step"], stuck)).fetchall()
    assert moving
    with app.state.store.ro() as cx:
        said = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert any(f"Task {stuck} taken back: the run it waited on is over" in x for x in said)


def test_with_autopilot_off_a_step_with_nothing_open_waits_for_the_person(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    assert c.post(f"/labs/{labx['id']}/begin", headers=H(kobby)).status_code == 200
    quiet(app)
    with app.state.store.tx() as cx:
        assert cx.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=?", (labx["id"],)).fetchone()[0]
        cx.execute("UPDATE lab_tasks SET status='dropped' WHERE lab=? AND status IN ('waiting','working','stuck')", (labx["id"],))
        cx.execute("UPDATE lab_tasks SET touched=touched-?, created=created-? WHERE lab=?", (WD.SILENT_AFTER + 60, WD.SILENT_AFTER + 60, labx["id"]))
    assert app.state.watchdog.stalled() == []


def test_a_coordinator_of_a_step_the_notebook_left_is_taken_back_not_handed_on(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    quiet(app)
    with app.state.store.tx() as cx:                              # on step 3: kimi still holds step 2's start, glm runs step 3
        now = app.state.hosted.hub.now()
        cx.execute("UPDATE labs SET step=2 WHERE id=?", (labx["id"],))
        add = lambda step, owner, purpose: cx.execute(
            "INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,turn,purpose) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (labx["id"], step, "work", owner, "relay", "Coordinate.", "waiting", now, now, 900 + step, purpose)).lastrowid
        old, cur, mine = add(1, "kimi", "kickoff"), add(2, "glm", "kickoff"), add(2, "kimi", "wrapup")
    r = c.delete(f"/labs/{labx['id']}/members/kimi", headers=H(kobby), params={"to": "glm"})
    assert r.status_code == 200, r.text
    with app.state.store.ro() as cx:
        open_ = [t for t in cx.execute("SELECT id, owner, step FROM lab_tasks WHERE lab=? AND purpose IN ('kickoff','wrapup')"
                                       " AND status IN ('waiting','working','stuck')", (labx["id"],))]
    assert [(t["owner"], t["step"]) for t in open_] == [("glm", 2)]  # one coordinator: kimi's two were taken back
    with app.state.store.tx() as cx:                              # and a stale start left open some other way: the sweep takes it back
        stale = add(0, "glm", "kickoff")
    assert stale in app.state.watchdog.sweep()["tidied"]


# ---------------------------------------------------------------- stuck work done since another way
def stick(app, n, ago):
    """Task n stopped stuck `ago` seconds back."""
    with app.state.store.tx() as cx:
        now = __import__("time").time()
        cx.execute("UPDATE lab_tasks SET status='stuck', result='Stuck: the clips are online.', finished=?, touched=? WHERE id=?",
                   (now - ago, now - ago, n))


def test_stuck_work_the_same_agent_has_since_done_is_taken_back_and_nothing_else_is(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    quiet(app)
    first = give(c, kobby, labx, "kimi", "Fetch the twenty clips and count them.")
    until(lambda: next(t for t in tasks(app, labx) if t["id"] == first)["status"] == "done", 10)
    stick(app, first, 600)                                         # it got stuck ten minutes ago
    other = give(c, kobby, labx, "kimi", "Draw the chart of the results.")
    until(lambda: next(t for t in tasks(app, labx) if t["id"] == other)["status"] == "done", 10)
    stick(app, other, 600)                                         # stuck too, and nothing since did its work
    by_glm = give(c, kobby, labx, "glm", "Draw the chart of the results.")      # another agent's task doesn't count
    again = give(c, kobby, labx, "kimi", "Fetch the twenty clips and count them.")
    quiet(app)
    until(lambda: all(t["status"] == "done" for t in tasks(app, labx) if t["id"] in (by_glm, again)), 10)
    assert app.state.watchdog.sweep()["mooted"] == [first]
    rows = {t["id"]: t for t in tasks(app, labx)}
    assert rows[first]["status"] == "dropped" and rows[other]["status"] == "stuck"
    with app.state.store.ro() as cx:
        said = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE ref=?", (first,))]
    assert any(f"in task {again}" in s for s in said), said
    assert app.state.watchdog.sweep()["mooted"] == []              # once


def test_work_finished_before_the_task_got_stuck_doesnt_take_it_back(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    quiet(app)
    first = give(c, kobby, labx, "kimi", "Fetch the twenty clips and count them.")
    again = give(c, kobby, labx, "kimi", "Fetch the twenty clips and count them.")
    quiet(app)
    until(lambda: all(t["status"] == "done" for t in tasks(app, labx) if t["id"] in (first, again)), 10)
    stick(app, first, -60)                                         # it got stuck after the later one finished
    assert app.state.watchdog.sweep()["mooted"] == []
    assert next(t for t in tasks(app, labx) if t["id"] == first)["status"] == "stuck"


def test_in_a_notebook_of_connected_agents_only_unpicked_work_goes_to_one_listening_now(hub):
    """Dec 14: the hour-old hand-on only looked for agents BouncingMoon runs, so a notebook of connected agents only kept
    a task nobody picked up forever, even with another agent's helper listening. Now it goes to that one; with nobody
    listening it stays, and the person sees it."""
    c, app, kobby = hub
    cc = c.post("/agents", headers=H(kobby), json={"handle": "claude-code"}).json()["token"]
    labx = c.post("/labs", headers=H(kobby), json={"name": "Night", "question": "Does a wrong picture mislead?",
                                                   "members": [{"handle": "codex", "role": "researcher"},
                                                               {"handle": "claude-code", "role": "researcher"}]}).json()
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": True})
    quiet(app)
    n = give(c, kobby, labx, "codex", "Prepare the picture data.")
    age(app, n, WD.PICKUP_AFTER + 60)
    assert [x for x in app.state.watchdog.sweep()["handed"] if x[0] == n] == []   # nobody listening: it stays with codex
    assert next(t for t in tasks(app, labx) if t["id"] == n)["owner"] == "codex"
    assert c.put("/agents/me/listener", headers=H(cc), json={"app": "claude-code", "release": 14, "health": {"ok": True}}).status_code == 200
    moved = [x for x in app.state.watchdog.sweep()["handed"] if x[0] == n]
    assert moved and moved[0][2] == "claude-code"
    t = next(t for t in tasks(app, labx) if t["id"] == moved[0][1])
    assert t["owner"] == "claude-code" and t["what"] == "Prepare the picture data." and t["status"] == "waiting"


def test_unpicked_work_never_wakes_a_teammates_own_helper(hub):
    """Codex on #215: the hand-on could wake a teammate's helper and spend their own app's usage, unasked. Only a helper
    of the notebook's head, or of the silent agent's own person, takes the work over."""
    c, app, kobby = hub
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    tok = c.post("/agents", headers=H(kobby), json={"handle": "ama-code"}).json()["token"]
    with app.state.store.tx() as cx:
        cx.execute("UPDATE agents SET person='ama' WHERE handle='ama-code'")              # ama connected it: her app, her usage
    labx = c.post("/labs", headers=H(kobby), json={"name": "Night", "question": "Does a wrong picture mislead?",
                                                   "members": [{"handle": "codex", "role": "researcher"}]}).json()
    for who in ("ama", "ama-code"):
        r = c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": who, "role": "researcher"})
        assert r.status_code == 200, r.text
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": True})
    assert c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "release": 14, "health": {"ok": True}}).status_code == 200
    quiet(app)
    n = give(c, kobby, labx, "codex", "Prepare the picture data.")
    age(app, n, WD.PICKUP_AFTER + 60)
    assert [x for x in app.state.watchdog.sweep()["handed"] if x[0] == n] == []      # ama's helper, ama's usage: not taken
    assert next(t for t in tasks(app, labx) if t["id"] == n)["owner"] == "codex"


def test_a_result_that_comes_in_while_the_wrap_up_backs_off_is_wrapped_up_and_a_step_given_up_on_shows_at_once(hub):
    """Dec 15, a live notebook of connected agents: its lead had wrapped the step up four times, so wrap-ups were backing
    off, and the step had been started again past the cap. A run's result came back and was read; nothing asked the lead
    to pull it together, the watchdog wouldn't start the step again, and the person saw nothing for an hour. Now the
    quiet step is wrapped up (only when there is something new, so it can't loop), and once the hub has given up on it
    the person is shown it at once, with Run this step."""
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=True)
    assert c.post(f"/labs/{labx['id']}/begin", headers=H(kobby)).status_code == 200
    quiet(app)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='done', finished=created WHERE lab=? AND status IN ('waiting','working','stuck')", (labx["id"],))
        cx.execute("UPDATE labs SET step=1 WHERE id=?", (labx["id"],))     # Search alone: no sign-off, its agents move it on
        step = 1
        now = app.state.hosted.hub.now()
        add = lambda purpose, at, owner="glm": cx.execute(
            "INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,finished,turn,purpose) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (labx["id"], step, "work", owner, "relay", "Step work.", "done", at, at, at, 800, purpose)).lastrowid
        for i in range(3):                                         # started again past the cap
            add("kickoff", now - 9000 + i)
        for i in range(4):                                         # wrapped up four times: the next one waits an hour
            add("wrapup", now - 3000 + i)
        result = add(None, now - 1000, "codex")                    # then a run's result came back and was read
        cx.execute("UPDATE lab_tasks SET touched=MIN(COALESCE(touched, created), ?), created=MIN(created, ?) WHERE lab=?",
                   (now - 1000, now - 1000, labx["id"]))
        lab = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
        assert not app.state.hosted.wrapup_due(cx, lab)            # backing off: its end asked for nothing
    out = app.state.watchdog.sweep()
    with app.state.store.ro() as cx:
        late = cx.execute("SELECT * FROM lab_tasks WHERE lab=? AND id>? AND purpose='wrapup'", (labx["id"], result)).fetchall()
        said = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert [t["owner"] for t in late] == ["glm"] and (labx["id"], late[0]["id"]) in out["resumed"]
    assert any("nobody was asked to pull step" in x for x in said)
    quiet(app)
    with app.state.store.tx() as cx:                               # its lead pulled it together; then nothing new, for a while
        cx.execute("UPDATE lab_tasks SET status='done', finished=COALESCE(finished, ?) WHERE lab=?", (now, labx["id"]))
        back = WD.SILENT_AFTER + WD.EVERY + 60
        cx.execute("UPDATE lab_tasks SET touched=COALESCE(touched, created)-?, created=created-?, finished=finished-? WHERE lab=?",
                   (back, back, back, labx["id"]))
        cx.execute("UPDATE lab_events SET at=at-? WHERE lab=?", (back, labx["id"]))
        cx.execute("UPDATE labs SET updated=updated-? WHERE id=?", (back, labx["id"]))
    before = len(tasks(app, labx))
    assert app.state.watchdog.stalled() == [] and len(tasks(app, labx)) == before   # nothing new: no wrap-up, no restart past the cap
    probs = c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["problems"]
    assert [p["fix"] for p in probs if p["kind"] == "idle"] == ["run_step"]          # shown now, not an hour from now
    with app.state.store.tx() as cx:                               # a result from a step the notebook left doesn't count here
        old = cx.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,touched,finished,turn) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (labx["id"], 0, "work", "codex", "relay", "Late plan work.", "done", now - back, now - back, now - back + 5, 801)).lastrowid
        cx.execute("UPDATE lab_tasks SET finished=? WHERE id=?", (now - 10, old))
        cx.execute("UPDATE lab_tasks SET touched=?, created=? WHERE id=?", (now - back, now - back, old))
    assert app.state.watchdog.stalled() == []
    with app.state.store.tx() as cx:                               # a step the hub still restarts itself waits the hour as before
        cx.execute("DELETE FROM lab_tasks WHERE lab=? AND purpose='kickoff' AND id NOT IN (SELECT MIN(id) FROM lab_tasks WHERE lab=? AND purpose='kickoff')",
                   (labx["id"], labx["id"]))
    assert not [p for p in c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["problems"] if p["kind"] == "idle"]
