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


# ---------------------------------------------------------------- the notebook mends itself (the same night, part two)
def status(app, n):
    with app.state.store.ro() as cx:
        return cx.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"]


def test_a_check_of_a_check_or_of_work_taken_back_is_refused(hub):
    app, c, t, lab = hub
    n = task(c, t, lab, "codex", "Screen the clips.")
    k = task(c, t, lab, "gemini", "Check the screening.", checks=n)
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "amabot", "what": "Check the check.", "checks": k})
    assert r.status_code == 400 and f"Task {k} is itself a check of task {n}. Check task {n} instead." in r.text
    gone = task(c, t, lab, "codex", "Caption test.")
    c.post(f"/tasks/{gone}/drop", headers=H(t["kobby"]))
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "gemini", "what": "Check it.", "checks": gone})
    assert r.status_code == 400 and "was taken back: there's nothing to check" in r.text


def test_taking_work_back_takes_its_open_checks_with_it(hub):
    app, c, t, lab = hub
    n = task(c, t, lab, "codex", "Caption test.")
    k = task(c, t, lab, "gemini", "Check the caption test.", checks=n)
    with app.state.store.tx() as cx:                                    # a check that already finished keeps its place
        cx.execute("UPDATE lab_tasks SET status='stuck' WHERE id=?", (k,))
    assert c.post(f"/tasks/{n}/drop", headers=H(t["kobby"])).status_code == 200
    assert status(app, n) == "dropped" and status(app, k) == "dropped"


def test_at_start_checks_that_can_never_end_are_taken_back(hub):
    """How lab_3e70b9fe9b was left: checks of a check (614-616 on 494) and of an Approve task taken back (618, 620 on 551)."""
    app, c, t, lab = hub
    work = task(c, t, lab, "codex", "Screening rerun.")
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (work,))
    first = task(c, t, lab, "gemini", "Check the screening.", checks=work)
    gone = task(c, t, lab, "codex", "Approve")
    late = [task(c, t, lab, "gemini", "Check the caption test.", checks=gone)]
    hooks, app.state.store.before_commit = app.state.store.before_commit, []    # written by an older release, past today's
    with app.state.store.tx() as cx:                                            # rules (which now take such checks back as they write)
        cx.execute("UPDATE lab_tasks SET status='stuck' WHERE id=?", (first,))
        cx.execute("UPDATE lab_tasks SET status='dropped' WHERE id=?", (gone,))
        cx.execute("UPDATE lab_tasks SET status='stuck' WHERE id=?", (late[0],))
        for _ in range(3):
            late.append(cx.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,checks,status,created,touched,turn) "
                                   "VALUES (?,0,'check','amabot','kobby','Close the stuck check.',?,'stuck',0,0,0)", (lab["id"], first)).lastrowid)
        cx.execute("DELETE FROM dropped_work")
    app.state.store.before_commit = hooks
    from relay import rules
    with app.state.store.ro() as cx:
        assert len(rules.checks_can_end(cx)) == 4
    assert sorted(app.state.tasks.tidy()) == sorted(late)
    assert status(app, first) == "stuck" and all(status(app, k) == "dropped" for k in late)   # the real check stays
    with app.state.store.ro() as cx:
        assert rules.check(cx) == []
    assert app.state.tasks.tidy() == []


def test_after_two_stuck_checks_agents_stop_checking_and_the_person_sees_one_card(hub):
    app, c, t, lab = hub
    work = task(c, t, lab, "codex", "Screening rerun.")
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (work,))
    ks = [task(c, t, lab, "gemini", "Check the screening.", checks=work) for _ in range(2)]
    with app.state.store.tx() as cx:
        for k in ks:
            cx.execute("UPDATE lab_tasks SET status='stuck', result='The original inspections cannot be opened.' WHERE id=?", (k,))
    r = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["amabot"]), json={"to": "gemini", "what": "Close the stuck check.", "checks": work})
    assert r.status_code == 400 and "was checked 2 times and each check got stuck. Don't check it again: kobby decides" in r.text
    cards = [p for p in c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["problems"] if p.get("task") in ks]
    assert [p["task"] for p in cards] == [ks[-1]]                        # one card: the latest check
    assert cards[0]["text"].startswith("2 checks of “Screening rerun.” got stuck, so agents won't check it again. The last, by gemini")
    assert task(c, t, lab, "amabot", "Check the screening once more.", checks=work)   # the person still may


def test_approve_on_a_finished_kickoff_never_opens_a_second_coordinator(tmp_path, monkeypatch):
    """Found by the chaos test's new Approve press: a finished kickoff sent back while its step's wrap-up was open made two
    coordinators for one step."""
    from relay import rules
    from relay.tests.sim import H as SH, Sim
    s = Sim(tmp_path, monkeypatch)
    s.agent("glm", "claude", s.key("claude", "sk-ant-key-aaaa-0001"))
    s.lab([{"handle": "glm", "role": "lead"}], False)
    s.drain()
    kick = next(t for t in s.tasks() if t.get("purpose") == "kickoff" or t["what"].startswith("Coordinate"))
    r = s.c.post(f"/tasks/{kick['id']}/reply", headers=SH(s.tok), json={"text": "Approve"})
    assert r.status_code == 200 and r.json()["did"] == "settled" and "The step has already moved on from task" in r.json()["said"]
    with s.app.state.store.ro() as cx:
        assert rules.one_coordinator(cx) == []


def test_approve_on_finished_work_of_an_agent_taken_out_never_reopens_it_for_them(hub):
    """Also found by the chaos test: sending back a finished task reopened it for an agent no longer in the notebook."""
    app, c, t, lab = hub
    n = task(c, t, lab, "codex", "Summarise.")
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, "Two papers found.", [])
    assert c.delete(f"/labs/{lab['id']}/members/codex", headers=H(t["kobby"])).status_code == 200
    r = reply(c, t, n, "Approve")
    assert r.status_code == 200 and r.json()["did"] == "settled" and "codex isn't in this notebook any more" in r.json()["said"]
    assert status(app, n) == "done"


# ---------------------------------------------------------------- nothing hidden in silence (the same notebook, part three)
def test_a_newer_check_that_gives_its_verdict_takes_the_older_ones_with_it(hub):
    """lab_3e70b9fe9b kept eight stuck re-checks of tasks 341 and 362, hidden because newer checks replaced them."""
    app, c, t, lab = hub
    work = task(c, t, lab, "codex", "Pilot clips.")
    app.state.tasks.start("codex", work)
    app.state.tasks.finish("codex", work, "Twelve clips, two silent.", [])
    old = [task(c, t, lab, "gemini", "Check the pilot.", checks=work) for _ in range(2)]
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='stuck' WHERE id=?", (old[0],))
    new = task(c, t, lab, "amabot", "Check the pilot again.", checks=work)
    app.state.tasks.start("amabot", new)
    app.state.tasks.finish("amabot", new, "The clips are as the pilot says.", [], verdict="fails")
    assert [status(app, k) for k in old] == ["dropped", "dropped"] and status(app, new) == "done"


def test_at_start_checks_a_newer_finished_check_replaced_are_taken_back(hub):
    app, c, t, lab = hub
    work = task(c, t, lab, "codex", "Pilot clips.")
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (work,))
    old, new = task(c, t, lab, "gemini", "Check the pilot.", checks=work), task(c, t, lab, "amabot", "Check again.", checks=work)
    with app.state.store.tx() as cx:                                    # as an older release left them
        cx.execute("UPDATE lab_tasks SET status='stuck' WHERE id=?", (old,))
        cx.execute("UPDATE lab_tasks SET status='done', verdict='holds' WHERE id=?", (new,))
    assert app.state.tasks.tidy() == [old] and status(app, new) == "done"


def test_work_an_agent_the_hub_doesnt_run_hasnt_picked_up_shows_after_an_hour(hub):
    """my-codex (Codex, out of usage until Dec 15) had four tasks waiting with no card at all."""
    app, c, t, lab = hub
    n = task(c, t, lab, "codex", "Run the caption test.")
    cards = lambda: [p for p in c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["problems"] if p.get("task") == n]
    assert cards() == []                                                # just given: nothing to say yet
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET touched=touched-7300, created=created-7300 WHERE id=?", (n,))
    got = cards()
    assert len(got) == 1 and got[0]["kind"] == "quiet" and got[0]["text"] == "codex hasn't picked up “Run the caption test.” in 2 hours."
    k = task(c, t, lab, "gemini", "Check the caption test.", checks=n)  # a check waiting for that work isn't late: it waits
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET touched=touched-7300, created=created-7300 WHERE id=?", (k,))
    assert not [p for p in c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()["problems"] if p.get("task") == k]


# ---------------------------------------------------------------- "go ahead" in the notebook's box (task 646)
def say_in_box(c, t, lab, to, what):
    return c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": to, "what": what})


def test_go_ahead_in_the_box_answers_the_agents_open_question(hub):
    app, c, t, lab = hub
    n = task(c, t, lab, "codex", "Plan the picture test.")
    app.state.tasks.start("codex", n)
    app.state.talk.ask("codex", n, "Use the 40 packed clips for the picture test?", ["Yes", "No"])
    before = count(app)
    r = say_in_box(c, t, lab, "codex", "go ahead").json()
    assert r["did"] == "answered" and r["task"] == n and count(app) == before


def test_go_ahead_in_the_box_approves_what_its_finished_work_asked(hub):
    app, c, t, lab = hub
    n = task(c, t, lab, "codex", "Plan it.")
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, "The pilot worked.\nNeeds from you: approve the full run on 12 clips.", [])
    before = count(app)
    r = say_in_box(c, t, lab, "codex", "Go ahead").json()
    assert r["task"] == n and r["did"] in ("go", "sent_back") and count(app) == before
    assert status(app, n) == "waiting"                                  # its own work goes on, with its own context


def test_go_ahead_with_nothing_waiting_is_still_a_task(hub):
    app, c, t, lab = hub
    r = say_in_box(c, t, lab, "codex", "go ahead").json()
    assert r["task"]["owner"] == "codex"


def test_the_leads_three_lines_are_never_cut_mid_word(hub):
    """The live update read "…no new ca": it was cut at 400 characters."""
    app, c, t, lab = hub
    c.post(f"/labs/{lab['id']}/members", headers=H(t["kobby"]), json={"handle": "codex", "role": "lead"})
    n = task(c, t, lab, "codex", "Lead the step.")
    app.state.tasks.start("codex", n)
    where = ("Where we are: the literature search is complete and the pilot and clip checks hold.\n"
             "Who did what: researchers ran the tests; independent checkers re-counted the answers and checked the clips.\n"
             "What happens next: the lead will try to advance the notebook, then prepare the picture test. Two old clip-check "
             "tasks still need record handling; no new cards for you, and the picture test waits only for its pictures.")
    assert 400 < len(where) <= 500
    app.state.narration.narrate("codex", n, None, where=where)
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT say FROM narration WHERE lab=? AND ref='where'", (lab["id"],)).fetchone()["say"] == where
    with pytest.raises(ValueError, match="Say it in under 400"):
        app.state.narration.narrate("codex", n, None, where=where + " " + "More detail. " * 10)


def test_work_taken_back_by_a_plain_write_takes_its_checks_in_that_same_write(hub):
    """Any path that takes work back (here a bare UPDATE, as nine paths do) takes its open checks with it before the
    write commits, so nobody can read the notebook in between with a check that can never end."""
    app, c, t, lab = hub
    work = task(c, t, lab, "codex", "Screening rerun.")
    check = task(c, t, lab, "gemini", "Check the screening.", checks=work)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='dropped' WHERE id=?", (work,))
    assert status(app, check) == "dropped"
    from relay import rules
    with app.state.store.ro() as cx:
        assert rules.checks_can_end(cx) == [] and cx.execute("SELECT COUNT(*) FROM dropped_work").fetchone()[0] == 0


def test_checks_go_with_their_work_even_when_telling_the_notebook_fails(hub, monkeypatch):
    app, c, t, lab = hub
    work = task(c, t, lab, "codex", "Screening rerun.")
    check = task(c, t, lab, "gemini", "Check the screening.", checks=work)
    def boom(*a, **k):
        raise RuntimeError("notice failed")
    monkeypatch.setattr(app.state.tasks, "_ended", boom)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='dropped' WHERE id=?", (work,))
    assert status(app, work) == "dropped" and status(app, check) == "dropped"
