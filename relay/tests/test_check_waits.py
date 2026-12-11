"""From a real night (lab_3e70b9fe9b, Dec 11): a skeptic's checks of unfinished work could never record a verdict, so
each check ended asking the head to "close the original"; every Approve on one became a new task named "Approve" for
the lead, which can't finish someone else's work, and the last one ran out its 32 steps. Now:

- a check of work that isn't finished waits, with no model call, and the work's finish starts it;
- an OK with nothing waiting for it is a note, never a new task;
- an agent whose finish is refused for the same reason three times stops there, not after 32 steps.
"""
import pytest

from relay import hosted as HO
from relay.tasks import TaskError
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_talk import hub, reply  # noqa: F401  (hub is a fixture)


def task(c, t, lab, to, what, checks=None):
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": to, "what": what, **({"checks": checks} if checks else {})})
    assert r.status_code == 200, r.text
    return r.json()["task"]["id"]


def count(app):
    with app.state.store.ro() as cx:
        return cx.execute("SELECT COUNT(*) FROM lab_tasks").fetchone()[0]


def test_a_check_of_unfinished_work_waits_and_starts_once_it_is_finished(hub):
    app, c, t, lab = hub
    n = task(c, t, lab, "codex", "Screen the seven clips.")
    k = task(c, t, lab, "gemini", "Check the screening.", checks=n)
    with pytest.raises(TaskError, match=f"checks task {n} by codex, which isn't finished yet"):
        app.state.tasks.start("gemini", k)
    assert k not in [x["id"] for x in c.get("/tasks/mine", headers=H(t["gemini"])).json()["tasks"]]   # a helper isn't woken for it
    app.state.tasks.start("codex", n)
    with app.state.store.tx() as cx:                                    # it got stuck: the check still waits
        cx.execute("UPDATE lab_tasks SET status='stuck', result='Stopped after 32 steps without finishing.' WHERE id=?", (n,))
    with pytest.raises(TaskError, match="which is stuck"):
        app.state.tasks.start("gemini", k)
    assert reply(c, t, n, "Try again.").json()["did"] == "retry"
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, "Seven clips screened: two are silent.", [])
    assert app.state.tasks.start("gemini", k)["checking"]["id"] == n       # finished: the check goes ahead


def test_approve_on_a_check_of_stuck_work_makes_no_task(hub):
    app, c, t, lab = hub
    n = task(c, t, lab, "codex", "Caption test.")
    k = task(c, t, lab, "gemini", "Check the caption test.", checks=n)
    with app.state.store.tx() as cx:                                    # how the live checks ended, before this change
        cx.execute("UPDATE lab_tasks SET status='stuck' WHERE id=?", (n,))
        cx.execute("UPDATE lab_tasks SET status='done', result=? WHERE id=?",
                   ("The run supports it, but the lab will not record this verdict while the original task remains unfinished.\n"
                    "Needs from you: Close the stalled original caption task.", k))
    before = count(app)
    for _ in range(3):                                                  # pressed again and again
        r = reply(c, t, k, "Approve").json()
        assert r["did"] == "note" and r["task"] == k
        assert r["said"] == f"This check waits for task {n} by codex, which is stuck: try that one again. The check runs once it's done."
    assert count(app) == before
    assert reply(c, t, k, "Rerun it with ten seeds.").json()["did"] == "rerouted"    # an instruction still goes to who can act


def test_approve_with_nothing_waiting_on_a_finished_check_is_a_note(hub):
    app, c, t, lab = hub
    n = task(c, t, lab, "codex", "Summarise.")
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, "Two papers found.", [])
    k = task(c, t, lab, "gemini", "Check it.", checks=n)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='done', verdict='holds', result='Both papers say what it claims.' WHERE id=?", (k,))
    before = count(app)
    r = reply(c, t, k, "Approve").json()
    assert r["did"] == "note" and r["said"] == "Noted. Nothing here waits for your OK." and count(app) == before


def test_the_finish_of_the_work_wakes_its_waiting_check(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "kobby", "what": "Record the clips myself."}).json()["task"]["id"]
    SCRIPT["claude"] = [{"calls": [("f", "finish_task", {"result": "The recordings match what the task says.", "verdict": "holds"})]}]
    k = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Check the clips.", "checks": n}).json()["task"]["id"]
    until(lambda: (c.get(f"/tasks/{k}", headers=H(kobby)).json().get("doing") is None) or None, 1.0)
    assert "claude" not in SEEN                                          # waiting costs nothing: no model call
    assert c.get(f"/tasks/{k}", headers=H(kobby)).json()["status"] == "waiting"
    app.state.tasks.start("kobby", n)
    app.state.tasks.finish("kobby", n, "Twelve clips recorded at 44.1 kHz.", [])
    got = until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{k}", headers=H(kobby)).json()))
    assert got and "claude" in SEEN


def test_a_finish_refused_three_times_for_one_reason_stops_early(lab, monkeypatch):
    c, app, kobby = lab
    labx = setup(c, kobby)
    tries = []

    def refuse(me, n, args):
        tries.append(n)
        raise TaskError("Task 362 isn't finished yet: check it once it is.")
    monkeypatch.setattr(app.state.hosted, "_finish", refuse)
    SCRIPT["claude"] = [{"calls": [("f", "finish_task", {"result": f"Try {i}: it holds."})]} for i in range(10)]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Close the check."}).json()["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["status"] == "stuck" and len(tries) == HO.REPEATS_MAX == 3
    assert "refused 3 times for the same reason. Task 362 isn't finished yet" in t["result"]
