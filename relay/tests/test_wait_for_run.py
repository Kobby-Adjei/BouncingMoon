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
    from relay.tasks import WAITS_FOR_RUN
    for s in ("when it ends: post the table", "once the run is done, lock the test", "after it's finished, compare",
              "wait for it to finish and then report", "when they're done, say which arm won", "when the results are in, chart them",
              "until ex_e3d67a9fc3 ends, do nothing"):
        assert WAITS_FOR_RUN.search(s), s
    for s in ("add three checks to the same-width run", "run the tests when you can", "read the paper and say what it ends with",
              "when it starts, watch the first lines"):
        assert not WAITS_FOR_RUN.search(s), s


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
