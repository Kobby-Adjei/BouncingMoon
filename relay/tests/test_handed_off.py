"""A coordinating task doesn't run the job it handed out (Dec 2026): a lead gave the pilot run to the skeptic, then
proposed the same pilot in its own wrap-up, and both ran. While the work it handed to another member is open, a run
from a kickoff or wrap-up task is refused, with words naming that task. A run in a task given to do the work (the
lead's own assigned run) is never held, and once the handed work ends (or gets stuck) the wrap-up may run."""
from relay.tasks import DONT_RUN_HANDED, handed_off
from relay.tests.test_experiments import H, lab, tool  # noqa: F401  (lab is a fixture)
from relay.tests.test_review_fixes_4 import member


def setup(c, app, t, thread):
    member(c, t, "codex")
    c.post(f"/labs/{thread}/members", headers=H(t["kobby"]), json={"handle": "codex", "role": "skeptic"})
    hub = app.state
    with hub.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='dropped' WHERE lab=?", (thread,))        # the step's own start, out of the way
        w = hub.tasks.give(cx, "relay", thread, "claude", "Wrap up step 1, Plan")["task"]["id"]
        cx.execute("UPDATE lab_tasks SET purpose='wrapup' WHERE id=?", (w,))
        p = hub.tasks.give(cx, "claude", thread, "codex", "Pilot run (pilot: true, counts toward no idea)", from_task=w)["task"]["id"]
    return w, p


def run(c, t, thread, **kw):
    return tool(c, t["claude"], "run_experiment", {"lab": thread, "title": "Pilot", "code": "print(1)", **kw})


def test_a_wrap_up_cant_run_the_pilot_it_handed_to_the_skeptic(lab):
    c, app, t, thread = lab
    w, p = setup(c, app, t, thread)
    res = run(c, t, thread, task=w, pilot=True)
    assert res["isError"]
    words = res["content"][0]["text"]
    assert f"Task {p} (codex: Pilot run" in words and "still open" in words and f"wait for task {p}'s result" in words
    res = run(c, t, thread)                          # no task named: its only open task in the lab is the wrap-up
    assert res["isError"] and f"Task {p} (codex" in res["content"][0]["text"]
    with app.state.store.ro() as cx:                  # nothing was proposed
        assert not cx.execute("SELECT 1 FROM experiments").fetchone()


def test_the_leads_own_assigned_run_is_never_held(lab):
    c, app, t, thread = lab
    w, p = setup(c, app, t, thread)
    mine = c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Run the baseline."}).json()["task"]["id"]
    res = run(c, t, thread, task=mine)
    assert not res["isError"], res["content"][0]["text"]
    with app.state.store.ro() as cx:
        assert handed_off(cx, mine, "claude") is None


def test_once_the_handed_work_ends_or_sticks_the_wrap_up_may_run(lab):
    c, app, t, thread = lab
    w, p = setup(c, app, t, thread)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='stuck' WHERE id=?", (p,))
        assert handed_off(cx, w, "claude") is None
        cx.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (p,))
        assert handed_off(cx, w, "claude") is None
        cx.execute("UPDATE lab_tasks SET status='working' WHERE id=?", (p,))
        assert handed_off(cx, w, "claude")                                       # open again: held (run_code reads this too)
        cx.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (p,))
    res = run(c, t, thread, task=w)
    assert not res["isError"], res["content"][0]["text"]


def test_work_the_steps_start_handed_out_holds_its_wrap_up_too(lab):
    """The kickoff gave the work; the wrap-up (another coordinating task of the step) is held by it as well."""
    c, app, t, thread = lab
    w, p = setup(c, app, t, thread)
    hub = app.state
    with hub.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET purpose='kickoff', status='done' WHERE id=?", (w,))
        cx.execute("UPDATE lab_tasks SET giver='kobby' WHERE id=?", (p,))       # given by whoever, from the step's start
        w2 = hub.tasks.give(cx, "relay", thread, "claude", "Wrap up step 1, Plan")["task"]["id"]
        cx.execute("UPDATE lab_tasks SET purpose='wrapup' WHERE id=?", (w2,))
        assert f"Task {p}" in handed_off(cx, w2, "claude")


def test_coordinating_briefs_say_dont_run_what_you_handed_off():
    import inspect

    from relay import hosted
    src = inspect.getsource(hosted.Hosted.kickoff) + inspect.getsource(hosted.Hosted.wrapup_task)
    assert src.count("DONT_RUN_HANDED") == 2
    assert DONT_RUN_HANDED.startswith("Don't run what you handed off")


def test_a_run_naming_no_task_is_held_by_any_coordinating_task_of_the_agent(lab):
    c, app, t, thread = lab
    w, p = setup(c, app, t, thread)
    c.post(f"/labs/{thread}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Run the baseline."})   # a second open task
    res = run(c, t, thread)
    assert res["isError"] and f"Task {p} (codex" in res["content"][0]["text"] and "name the task a run is for" in res["content"][0]["text"]
