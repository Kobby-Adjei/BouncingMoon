"""An agent never spends its turns waiting on a run (Dec 19, lab_beddd498f4). The person wrote to claudebob "approved,
it's running. when it ends: make sure its numbers count toward the test you locked … then post the table and stop." That
became task 1377 with no run tied to it (no ex_ id, and it didn't read like reading results), so it was offered at once.
Claude Code spent all 60 of its turns polling experiment_status, failed (max turns), and its helper woke it again for the
same task every 30, 60, 120 s until the run ended.

Now: a person's words that say to wait for a run ("when it ends") wait for the agent's own going run, and are offered
when it ends; a person's words that don't are offered now, never held by an unrelated run (task 1366, the same day); and
an agent that finds its task needs a run that hasn't ended parks it (finish_task wait_for) instead of polling, and is woken
with it when the run ends."""
from relay.tests.test_helpers_in_labs import helper, hub  # noqa: F401  (hub is a fixture)
from relay.tests.test_hosted import H
from relay.tests.test_wake_agrees import mcp

ASK_1377 = ("approved, it's running. when it ends: make sure its numbers count toward the test you locked, not the drafted "
            "second one, and drop the draft. then post the table and stop.")


def setup(c, app, kobby):
    cc = helper(c, kobby, "cc", "claude-code")
    lab = c.post("/labs", headers=H(kobby), json={"name": "Taps", "question": "Can models hear tap water?",
                                                  "members": [{"handle": "cc", "role": "lead"}]}).json()
    return cc, lab


def run(c, app, kobby, lab, title, by="cc"):
    """A run going in the lab, proposed by `by`."""
    e = c.post("/experiments", headers=H(kobby), json={"thread": lab["thread"], "title": title, "minutes": 30, "code": "print(1)"}).json()
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='running', approved_by='kobby', proposed_by=? WHERE id=?", (by, e["id"]))
    return e["id"]


def end(app, eid):
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='done', finished=1 WHERE id=?", (eid,))
        app.state.tasks.run_ended(cx, cx.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone(), "done", "finished")


def offered(c, tok, after=0):
    """What the helper's poll hands out: the tasks it would wake its app for."""
    got = c.get("/tasks/mine", params={"after": after, "wait": 0}, headers=H(tok)).json()
    return {t["id"]: t["turn"] for t in got["tasks"]}


def waits_on(app, n):
    with app.state.store.ro() as cx:
        return {r["run"] for r in cx.execute("SELECT run FROM task_waits WHERE task=?", (n,))}


def test_a_persons_when_it_ends_waits_for_the_agents_own_run_then_is_offered(hub):
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    mine = run(c, app, kobby, lab, "Same-width arms, 5 seeds")
    other = run(c, app, kobby, lab, "Someone else's long sweep", by="kobby")
    got = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": ASK_1377}).json()
    n = got["task"]["id"]
    assert waits_on(app, n) == {mine}, "it waits for cc's own run, not every run in the lab"
    assert "starts when the run ends" in got["said"], got
    assert n not in offered(c, cc), "the helper isn't woken for a task its agent can't do yet"
    text, _, err = mcp(c, cc, "start_task", {"task": n})
    assert err and "still running" in text and "starts by itself when the run ends" in text
    seen = max(offered(c, cc).values() or [0])
    end(app, other)                                          # the unrelated run ending changes nothing
    assert n not in offered(c, cc)
    end(app, mine)                                           # its run ends: the task is cc's turn, on a new turn
    now = offered(c, cc, seen)
    assert n in now and now[n] > seen
    assert not mcp(c, cc, "start_task", {"task": n})[2]


def test_a_persons_note_is_not_held_by_an_unrelated_run(hub):
    """Task 1366: "add three checks to the same-width run…" read like reading results, and waited, unseen, for the run
    going in the lab. A person's words mean now unless they name a run or say to wait for one."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    run(c, app, kobby, lab, "Why-loop 1a", by="kobby")
    got = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={
        "to": "cc", "what": "add three checks to the same-width run, and look at the run's logs for the step count"}).json()
    n = got["task"]["id"]
    assert waits_on(app, n) == set() and not got["task"].get("run"), got
    assert n in offered(c, cc)
    assert not mcp(c, cc, "start_task", {"task": n})[2]


def test_wait_words_are_read_as_people_write_them():
    from relay.tasks import says_wait_for_run
    for s in (ASK_1377, "once the run is done, lock the test", "after the experiment is finished, compare the arms",
              "wait for it to finish and then report the numbers", "when they're done, say which seed won",
              "when the results are in, chart them", "until ex_e3d67a9fc3 ends, do nothing", "the sweep is running; when it ends, chart it"):
        assert says_wait_for_run(s), s
    for s in ("add three checks to the same-width run", "run the tests when you can", "read the paper and say what it ends with",
              "when it starts, watch the first lines",
              "Run the 5-seed sweep, and when it ends post the table.",          # it starts the run itself: nothing to wait for yet
              "Draft the intro, and when it's done send it to me.",               # "it" is the intro, not a run
              "Don't wait for the run: write the methods section now.",
              "no need to wait for the run, write it up now", "Start a new run and once it's done compare"):
        assert not says_wait_for_run(s), s


def test_an_agent_parks_its_task_on_a_going_run_instead_of_polling(hub):
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    eid = run(c, app, kobby, lab, "Same-width arms, 5 seeds", by="kobby")
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Post the table of the arms."}).json()["task"]["id"]
    assert not mcp(c, cc, "start_task", {"task": n})[2]
    seen = offered(c, cc)[n]
    text, _, err = mcp(c, cc, "experiment_status", {"id": eid})      # the run is still going: it says how to wait for free
    assert not err and f'wait_for "{eid}"' in text and f"task {n}" in text, text
    text, _, err = mcp(c, cc, "experiment_status", {"id": eid, "task": n})
    assert err and f'wait_for "{eid}"' in text, text                # opened in the task: the same
    text, data, err = mcp(c, cc, "finish_task", {"task": n, "wait_for": eid})
    assert not err and data["status"] == "waiting" and "woken with task" in text, text
    with app.state.store.ro() as cx:
        r = cx.execute("SELECT status, result FROM lab_tasks WHERE id=?", (n,)).fetchone()
    assert r["status"] == "waiting" and not r["result"], "nothing was finished"
    assert offered(c, cc, 0).get(n) is None, "not offered while the run goes, even to a helper that lost its place"
    text, _, err = mcp(c, cc, "my_tasks")
    assert not err and "can't start yet" in text and "wakes you" in text
    end(app, eid)
    now = offered(c, cc, seen)
    assert n in now and now[n] > seen, "woken with the task when the run ends"
    text, _, err = mcp(c, cc, "start_task", {"task": n})
    assert not err, text


def test_a_park_that_would_wait_for_nothing_is_refused(hub):
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    eid = run(c, app, kobby, lab, "Same-width arms, 5 seeds", by="kobby")
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Post the table of the arms."}).json()["task"]["id"]
    assert not mcp(c, cc, "start_task", {"task": n})[2]
    text, _, err = mcp(c, cc, "finish_task", {"task": n, "wait_for": "ex_0000000000"})
    assert err and "isn't a run in this lab" in text and eid in text, text
    end(app, eid)
    text, _, err = mcp(c, cc, "finish_task", {"task": n, "wait_for": eid})
    assert err and "has ended" in text, text
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"] == "working"
        assert not cx.execute("SELECT 1 FROM task_waits WHERE task=?", (n,)).fetchone()
    text, _, err = mcp(c, cc, "experiment_status", {"id": eid})      # an ended run says nothing about waiting
    assert not err and "wait_for" not in text


def test_a_person_moving_an_agents_reading_hand_off_keeps_its_wait(hub):
    """The words of a task moved on word for word are still its first giver's: an agent's "read the results" hand-off
    moved by the head still waits for the going run."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    cx2 = helper(c, kobby, "cx", "codex")
    c.post(f"/labs/{lab['id']}/members", headers=H(kobby), json={"handle": "cx", "role": "researcher"})
    eid = run(c, app, kobby, lab, "Layer pick", by="kobby")
    with app.state.store.tx() as db:
        n = app.state.tasks.give(db, "cc", lab["id"], "cx", "Read the layer-pick results and say which layer to shrink.")["task"]["id"]
    assert waits_on(app, n) == {eid}
    with app.state.store.tx() as db:                         # moved by a person (as an overnight run's _unstick moves one)
        r = db.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        m = app.state.tasks.move(db, "kobby", r, "cc", app.state.labs.row(db, lab["id"]))["task"]["id"]
    assert waits_on(app, m) == {eid}
    assert cx2


def give(c, kobby, lab, what, to="cc"):
    return c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": to, "what": what}).json()


def parked(c, app, kobby, lab, cc, eid):
    """A task of cc's, started, then parked on run eid."""
    n = give(c, kobby, lab, "Post the table of the arms.")["task"]["id"]
    assert not mcp(c, cc, "start_task", {"task": n})[2]
    text, _, err = mcp(c, cc, "finish_task", {"task": n, "wait_for": eid})
    assert not err, text
    return n


def test_a_persons_wait_words_hold_only_on_the_owners_own_run(hub):
    """Review of #296 (H1): "when it ends" fell back to every run going in the lab, and "it" matched anything."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    run(c, app, kobby, lab, "kobby's own long sweep", by="kobby")
    for what in ("Run the 5-seed sweep, and when it ends post the table.",     # cc can't start the run it was asked to start
                 "approved, it's running. when it ends, post the table.",        # cc has no run going: not kobby's sweep
                 "Don't wait for the run: write the methods section now."):
        n = give(c, kobby, lab, what)["task"]["id"]
        assert waits_on(app, n) == set() and n in offered(c, cc), what
    run(c, app, kobby, lab, "cc's own run")
    n = give(c, kobby, lab, "Draft the intro, and when it's done send it to me.")["task"]["id"]
    assert waits_on(app, n) == set() and n in offered(c, cc)


def test_an_agents_hand_off_keeps_the_old_rule(hub):
    """H1: an agent's "when it's done, send it to cc" isn't about a run: it never waits on an unrelated one."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    helper(c, kobby, "cx", "codex")
    c.post(f"/labs/{lab['id']}/members", headers=H(kobby), json={"handle": "cx", "role": "researcher"})
    run(c, app, kobby, lab, "unrelated", by="kobby")
    with app.state.store.tx() as db:
        n = app.state.tasks.give(db, "cc", lab["id"], "cx", "Write the related-work section; when it's done, send it to cc.")["task"]["id"]
    assert waits_on(app, n) == set()


def test_the_watchdog_leaves_a_parked_task_where_it_is(hub):
    """H2: an hour later the watchdog moved a parked task to another agent without its wait: the polling loop again."""
    from relay import watchdog as WD
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    helper(c, kobby, "cx", "codex")
    c.post(f"/labs/{lab['id']}/members", headers=H(kobby), json={"handle": "cx", "role": "researcher"})
    c.put(f"/labs/{lab['id']}", headers=H(kobby), json={"autopilot": True})
    eid = run(c, app, kobby, lab, "long GPU run", by="kobby")
    n = parked(c, app, kobby, lab, cc, eid)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET touched=touched-?, created=created-? WHERE id=?", (WD.PICKUP_AFTER + 60, WD.PICKUP_AFTER + 60, n))
    assert app.state.watchdog.unpicked() == []


def test_a_moved_task_keeps_waiting_on_its_run(hub):
    """H2: move() gives the new task the runs the old one still waits on."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    cx = helper(c, kobby, "cx", "codex")
    c.post(f"/labs/{lab['id']}/members", headers=H(kobby), json={"handle": "cx", "role": "researcher"})
    eid = run(c, app, kobby, lab, "long GPU run", by="kobby")
    n = parked(c, app, kobby, lab, cc, eid)
    with app.state.store.tx() as db:
        r = db.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        m = app.state.tasks.move(db, "kobby", r, "cx",
                                 app.state.labs.row(db, lab["id"]))["task"]["id"]
    assert waits_on(app, m) == {eid} and m not in offered(c, cx)
    end(app, eid)
    assert m in offered(c, cx)


def test_a_parked_task_goes_however_its_run_ends(hub):
    """M1: a run stopped or declined by any path that doesn't call release_readers still lets the tasks waiting on it go
    (one place, just before the write commits)."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    e = c.post("/experiments", headers=H(kobby), json={"thread": lab["thread"], "title": "v1", "minutes": 30, "code": "print(1)"}).json()
    with app.state.store.tx() as cx:                         # approved: only a run that ends by itself holds a task
        cx.execute("UPDATE experiments SET proposed_by='cc', status='approved', approved_by='kobby' WHERE id=?", (e["id"],))
    n = parked(c, app, kobby, lab, cc, e["id"])
    seen = max(offered(c, cc, 0).values() or [0])
    with app.state.store.tx() as cx:                         # stopped by a bare write (a run that waits for an OK, which a newer
        cx.execute("UPDATE experiments SET status='stopped' WHERE id=?", (e["id"],))   # version replaces, never holds a task)
    assert n in offered(c, cc, seen)
    other = run(c, app, kobby, lab, "a night's run", by="kobby")
    k = parked(c, app, kobby, lab, cc, other)
    seen = max(offered(c, cc, 0).values() or [0])
    with app.state.store.tx() as cx:                         # a bare write, as a night's end or an agent's removal does
        cx.execute("UPDATE experiments SET status='declined' WHERE id=?", (other,))
    assert k in offered(c, cc, seen)


def test_wait_for_with_stuck_is_refused(hub):
    """M2: stuck skipped the unread-notes check, and parked with nobody asked."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    eid = run(c, app, kobby, lab, "r", by="kobby")
    n = give(c, kobby, lab, "Post the table of the arms.")["task"]["id"]
    assert not mcp(c, cc, "start_task", {"task": n})[2]
    text, _, err = mcp(c, cc, "finish_task", {"task": n, "wait_for": eid, "stuck": True})
    assert err and "not both" in text, text


def test_a_persons_note_lets_a_parked_task_go(hub):
    """M2: "Don't wait for that run, it's broken" sat unread until the run ended. A person's note wakes the agent now;
    it can wait again if it must."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    eid = run(c, app, kobby, lab, "r", by="kobby")
    n = parked(c, app, kobby, lab, cc, eid)
    seen = max(offered(c, cc, 0).values() or [0])
    r = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Don't wait for that run, it's broken; use yesterday's."}).json()
    assert f"waiting for run {eid}" in r["said"] and "wakes cc now" in r["said"], r
    assert n in offered(c, cc, seen)
    text, _, err = mcp(c, cc, "start_task", {"task": n})
    assert not err and "use yesterday's" in text, text
    text, _, err = mcp(c, cc, "finish_task", {"task": n, "wait_for": eid})     # and it can wait again
    assert not err and n not in offered(c, cc, 0), text


def test_wait_for_with_a_result_or_files_is_refused(hub):
    """M3: wait_for dropped result, files, then and claims without a word."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    eid = run(c, app, kobby, lab, "r", by="kobby")
    n = give(c, kobby, lab, "Post the table of the arms.")["task"]["id"]
    assert not mcp(c, cc, "start_task", {"task": n})[2]
    text, _, err = mcp(c, cc, "finish_task", {"task": n, "wait_for": eid, "result": "Half the table: arm A 0.81",
                                             "files": [{"name": "t.csv", "content": "a,b"}], "then": [{"to": "kobby", "what": "x"}]})
    assert err and "result, files, then would be lost" in text, text
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"] == "working"


def test_a_task_never_parks_on_a_run_that_waits_for_an_ok_or_was_declined(hub):
    """Dec 23: a run waiting for the person's OK (that OK blocked by the cloud limit) or declined never ends by itself, so
    finish_task wait_for on it would wait forever. It is refused in plain words, and experiment_status doesn't advise it."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    e = c.post("/experiments", headers=H(kobby), json={"thread": lab["thread"], "title": "Long stage", "minutes": 30, "code": "print(1)"}).json()
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET proposed_by='cc' WHERE id=?", (e["id"],))
    n = give(c, kobby, lab, "Post the table of the arms.")["task"]["id"]
    assert not mcp(c, cc, "start_task", {"task": n})[2]
    text, _, err = mcp(c, cc, "experiment_status", {"id": e["id"]})
    assert not err and "waits for a person's OK, so wait_for can't wait for it" in text and f'wait_for "{e["id"]}"' not in text, text
    text, _, err = mcp(c, cc, "experiment_status", {"id": e["id"], "task": n})
    assert err and "hasn't run: it waits for a person's OK" in text, text
    text, _, err = mcp(c, cc, "finish_task", {"task": n, "wait_for": e["id"]})
    assert err and "it waits for kobby's OK, so it doesn't end by itself and a task can't wait for it" in text, text
    assert "you get a task to read its result" in text, text      # its own run: its end comes back to cc
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"] == "working"
        assert not cx.execute("SELECT 1 FROM task_waits WHERE task=?", (n,)).fetchone()
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='declined' WHERE id=?", (e["id"],))
    text, _, err = mcp(c, cc, "finish_task", {"task": n, "wait_for": e["id"]})
    assert err and "has ended (declined)" in text, text
    text, _, err = mcp(c, cc, "experiment_status", {"id": e["id"], "task": n})
    assert err and "was declined, so it never ran" in text, text


def test_a_moved_task_carries_only_the_waits_that_still_hold(hub):
    """A task moved to another agent keeps waiting on a run going now, never on one that waits for an OK."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    helper(c, kobby, "cx", "codex")
    c.post(f"/labs/{lab['id']}/members", headers=H(kobby), json={"handle": "cx", "role": "researcher"})
    going = run(c, app, kobby, lab, "Layer pick", by="kobby")
    asks = c.post("/experiments", headers=H(kobby), json={"thread": lab["thread"], "title": "Second pass", "minutes": 5, "code": "print(2)"}).json()["id"]
    with app.state.store.tx() as db:
        n = app.state.tasks.give(db, "cc", lab["id"], "cx", f"Read {going} and {asks} and compare them.")["task"]["id"]
        r = db.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        m = app.state.tasks.move(db, "kobby", r, "cc", app.state.labs.row(db, lab["id"]))["task"]["id"]
        assert app.state.tasks.run_going(db, db.execute("SELECT * FROM lab_tasks WHERE id=?", (m,)).fetchone())["id"] == going
    end(app, going)
    with app.state.store.ro() as db:
        assert app.state.tasks.run_going(db, db.execute("SELECT * FROM lab_tasks WHERE id=?", (m,)).fetchone()) is None


def test_a_run_sent_back_to_wait_for_an_ok_offers_the_task_that_waited_on_it(hub):
    """Review of #332: a run that calls models stranded on a computer, or on a machine its person took back, goes from
    approved back to proposed by a bare write. It no longer holds the task that waited on it, so that task is its owner's
    turn then (the trigger), past where the helper had already looked."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    eid = run(c, app, kobby, lab, "Layer pick", by="kobby")
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='approved', started=NULL WHERE id=?", (eid,))
    n = give(c, kobby, lab, f"Read {eid} and post the table.")["task"]["id"]
    assert waits_on(app, n) == {eid} and n not in offered(c, cc)
    other = give(c, kobby, lab, "Write the related-work paragraph.")["task"]["id"]
    cursor = offered(c, cc)[other]                           # the helper has looked past the waiting task
    with app.state.store.tx() as cx:                         # as experiments.py's stranded path and labs.drop_machine do
        cx.execute("UPDATE experiments SET status='proposed', runner=NULL, approved_by=NULL, decided=NULL WHERE id=?", (eid,))
    assert n in offered(c, cc, cursor)


def test_tasks_an_older_hub_left_waiting_on_a_run_that_waits_for_an_ok_go_once_at_startup(hub, tmp_path):
    """Task 1664 waited on ex_142a32b8bb, which waited for an OK: nothing would ever offer it. Once, when the hub starts,
    such tasks are their owners' turn."""
    c, app, kobby = hub
    cc, lab = setup(c, app, kobby)
    eid = run(c, app, kobby, lab, "Long stage", by="kobby")
    n = give(c, kobby, lab, f"Read {eid} and post the table.")["task"]["id"]
    other = give(c, kobby, lab, "Write the related-work paragraph.")["task"]["id"]
    cursor = offered(c, cc)[other]
    with app.state.store.tx() as cx:                         # as an older hub left it: nothing fired when it went back
        cx.execute("DROP TRIGGER run_readers_go")
        cx.execute("UPDATE experiments SET status='proposed' WHERE id=?", (eid,))
        cx.execute("DELETE FROM meta WHERE key='readers_freed_v1'")
    assert n not in offered(c, cc, cursor)
    from relay.hub import create_app
    from relay.tests.test_helpers_in_labs import ADMIN
    again = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    with again.state.store.ro() as cx:
        assert cx.execute("SELECT turn FROM lab_tasks WHERE id=?", (n,)).fetchone()["turn"] > cursor
        assert cx.execute("SELECT 1 FROM sqlite_master WHERE name='run_readers_go'").fetchone()
        assert cx.execute("SELECT value FROM meta WHERE key='readers_freed_v1'").fetchone()
    with again.state.store.tx() as cx:                       # once: a second start leaves turns where they are
        before = cx.execute("SELECT turn FROM lab_tasks WHERE id=?", (n,)).fetchone()["turn"]
    third = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    with third.state.store.ro() as cx:
        assert cx.execute("SELECT turn FROM lab_tasks WHERE id=?", (n,)).fetchone()["turn"] == before
