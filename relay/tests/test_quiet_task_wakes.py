"""A working task whose app stopped under it comes back to its helper (Dec 19, lab_beddd498f4): the Mac slept, the helper
crashed and restarted, and task 1352 said "working" with nothing running it. The person's notes on it waited for a tool
call that never came, and the restarted helper only listened. Now an idle helper's poll (/tasks/mine with a wait) gives
such a task a new turn once per quiet spell (tasks.wake_quiet), so the helper wakes the app, and start_task hands over
the notes."""
from relay.tasks import QUIET_AFTER, WAKES_AGAIN_MAX
from relay.tests.test_helpers_in_labs import helper, hub  # noqa: F401  (hub is a fixture)
from relay.tests.test_hosted import H
from relay.tests.test_wake_agrees import mcp


def setup(c, app, kobby):
    cc = helper(c, kobby, "cc", "claude-code")
    lab = c.post("/labs", headers=H(kobby), json={"name": "Taps", "question": "Can models hear tap water?",
                                                  "members": [{"handle": "cc", "role": "lead"}]}).json()["id"]
    n = c.post(f"/labs/{lab}/tasks", headers=H(kobby), json={"to": "cc", "what": "Read the clips list."}).json()["task"]["id"]
    assert not mcp(c, cc, "start_task", {"task": n})[2]
    return cc, lab, n


def poll(c, tok, after, wait=1):
    """What the helper gets: its idle long-poll (wait > 0), or its look while the app runs (wait=0)."""
    got = c.get("/tasks/mine", params={"after": after, "wait": wait}, headers=H(tok)).json()
    return {t["id"]: t["turn"] for t in got["tasks"]}


def turn_of(c, tok, n):
    return poll(c, tok, 0, 0)[n]


def age(app, n, by=QUIET_AFTER + 60):
    """`by` seconds pass for task n."""
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET touched=touched-?, started=started-?, created=created-?, woke_again=woke_again-? WHERE id=?",
                   (by, by, by, by, n))


def test_a_quiet_working_task_comes_back_once_to_the_idle_helper(hub):
    c, app, kobby = hub
    cc, lab, n = setup(c, app, kobby)
    seen = turn_of(c, cc, n)                                  # the helper woke the app for it: its cursor is past it
    assert poll(c, cc, seen) == {}
    age(app, n)
    assert poll(c, cc, seen, wait=0) == {}                    # a look while the app runs never re-offers
    got = poll(c, cc, seen)                                   # the idle helper asks: the task comes back, on a new turn
    assert list(got) == [n] and got[n] > seen
    again = got[n]
    assert poll(c, cc, again) == {}                           # once per quiet spell: not again while nothing happened
    assert poll(c, cc, seen) == {n: again}                    # a helper that lost the answer (crashed) still gets it
    with app.state.store.tx() as cx:                          # two polls at once: the second finds nothing to do
        assert app.state.tasks.wake_quiet(cx, "cc") == []
    ev = c.get(f"/labs/{lab}/events", headers=H(kobby)).json()
    assert any(f"cc went quiet on task {n}, so BouncingMoon woke it again" in e["text"] for e in ev.get("events", ev)), ev


def test_a_task_its_agent_is_working_on_never_comes_back(hub):
    c, app, kobby = hub
    cc, lab, n = setup(c, app, kobby)
    seen = turn_of(c, cc, n)
    assert poll(c, cc, seen) == {}                            # just started: alive
    age(app, n, by=QUIET_AFTER - 120)
    assert poll(c, cc, seen) == {}                            # quiet a while, not long enough
    age(app, n, by=300)
    assert not mcp(c, cc, "lab", {"lab": lab})[2]              # a tool call about its lab: a sign of life
    assert poll(c, cc, seen) == {}


def test_notes_sent_to_a_quiet_task_reach_the_agent_when_it_is_woken(hub):
    c, app, kobby = hub
    cc, lab, n = setup(c, app, kobby)
    seen = turn_of(c, cc, n)
    age(app, n)
    said = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Use the second list, not the first."}).json()
    assert said["did"] == "note" and "went quiet on this task, so its helper wakes it" in said["said"], said
    assert list(poll(c, cc, seen)) == [n]
    text, _, err = mcp(c, cc, "start_task", {"task": n})       # the woken app picks it up again
    assert not err and "Note from kobby: Use the second list, not the first." in text, text
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT delivered FROM task_notes WHERE task=? AND kind='note'", (n,)).fetchone()["delivered"]


def test_it_comes_back_after_each_new_quiet_spell_up_to_the_cap(hub):
    c, app, kobby = hub
    cc, lab, n = setup(c, app, kobby)
    cursor = turn_of(c, cc, n)
    for _ in range(WAKES_AGAIN_MAX):
        age(app, n)
        got = poll(c, cc, cursor)
        assert list(got) == [n]
        cursor = got[n]
        assert not mcp(c, cc, "start_task", {"task": n})[2]   # woken, it works again, then its app stops once more
    age(app, n)
    assert poll(c, cc, cursor) == {}                          # enough: its card says it went quiet, the person decides
    said = c.post(f"/tasks/{n}/reply", headers=H(kobby), json={"text": "Still there?"}).json()
    assert "it reads this when it works on it again" in said["said"], said


def test_a_task_waiting_for_its_persons_answer_or_finished_meanwhile_never_comes_back(hub):
    c, app, kobby = hub
    cc, lab, n = setup(c, app, kobby)
    seen = turn_of(c, cc, n)
    assert not mcp(c, cc, "ask_person", {"task": n, "question": "Which list?", "options": ["First", "Second"]})[2]
    age(app, n)
    assert poll(c, cc, seen) == {}                            # it stopped for the person: their answer wakes it
    m = c.post(f"/labs/{lab}/tasks", headers=H(kobby), json={"to": "cc", "what": "Count the clips."}).json()["task"]["id"]
    assert not mcp(c, cc, "start_task", {"task": m})[2]
    seen = turn_of(c, cc, m)
    age(app, m)
    assert not mcp(c, cc, "finish_task", {"task": m, "result": "There are 40 clips."})[2]   # it finished after all
    assert m not in poll(c, cc, seen)


def test_a_stopped_notebook_wakes_nothing(hub):
    c, app, kobby = hub
    cc, lab, n = setup(c, app, kobby)
    seen = turn_of(c, cc, n)
    c.put(f"/labs/{lab}/paused", headers=H(kobby), json={"paused": True})
    age(app, n)
    assert poll(c, cc, seen) == {}
