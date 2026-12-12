"""The final report (Dec 12): a live notebook reached the end of its last step and stopped there. Its report waited
for the head to find a button. Now the hub asks the lead for it, once, when the last step is over."""
import json

from relay import hosted as HO
from relay import watchdog as WD
from relay.tests.test_hosted import H, lab, until  # noqa: F401  (fixture)
from relay.tests.test_watchdog import give, hub, notebook, quiet, tasks  # noqa: F401  (fixture)


def last_step(app, labx):
    """The notebook jumps to its last step, and the step starts (its lead gets the kickoff)."""
    with app.state.store.tx() as cx:
        lab = app.state.labs.row(cx, labx["id"])
        cx.execute("UPDATE labs SET step=?, waiting=0 WHERE id=?", (len(json.loads(lab["steps"])) - 1, labx["id"]))   # begun
        app.state.hosted.kickoff(cx, app.state.labs.row(cx, labx["id"]))


def reports(app, labx):
    return [t for t in tasks(app, labx) if t["purpose"] == "report"]


def test_the_last_step_over_its_lead_writes_the_final_report_once(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=True)
    quiet(app)
    assert reports(app, labx) == []                               # earlier steps end without one
    last_step(app, labx)
    quiet(app)
    got = until(lambda: reports(app, labx), 10)
    assert len(got) == 1 and got[0]["owner"] == "glm" and got[0]["what"] == HO.REPORT_WHAT
    assert "report.md" in got[0]["brief"] and "report.html" in got[0]["brief"] and "Research artifacts" not in got[0]["brief"]
    until(lambda: reports(app, labx)[0]["status"] == "done", 10)
    with app.state.store.tx() as cx:                              # the last step wrapped up again: no second report
        wrap = dict(next(t for t in tasks(app, labx) if t["purpose"] == "kickoff" and t["step"] == got[0]["step"]))
        assert app.state.hosted.report(cx, wrap) is None
        said = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert any(f"The last step is done, so glm writes the notebook's final report (task {got[0]['id']})." == x for x in said)
    assert len(reports(app, labx)) == 1


def test_the_report_waits_for_the_last_steps_work_and_its_wrap_up(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=True)
    quiet(app)
    last_step(app, labx)
    n = give(c, kobby, labx, "codex", "Run the harder caption test.")   # codex is connected: it stays open until it finishes
    quiet(app)
    assert reports(app, labx) == []
    app.state.tasks.start("codex", n)                              # codex finishes it
    app.state.tasks.finish("codex", n, "It held.", [], finding="inconclusive")
    quiet(app)
    got = until(lambda: reports(app, labx), 10)
    wraps = [t for t in tasks(app, labx) if t["purpose"] == "wrapup" and t["step"] == got[0]["step"]]
    assert len(got) == 1 and wraps and wraps[-1]["status"] == "done" and wraps[-1]["id"] < got[0]["id"]


def add_report(app, labx, mid, at):
    with app.state.store.tx() as cx:
        cx.execute("INSERT INTO media(id,kind,name,created_by,status) VALUES (?,'document','report.md','glm','ready')", (mid,))
        cx.execute("INSERT INTO lab_files(lab,file,by,at,task) VALUES (?,?,?,?,NULL)", (labx["id"], mid, "glm", at))


def unreport(app, labx):
    """As if the notebook ended before the hub wrote reports by itself."""
    with app.state.store.tx() as cx:
        cx.execute("DELETE FROM lab_tasks WHERE lab=? AND purpose='report'", (labx["id"],))


def test_an_earlier_steps_report_isnt_the_notebooks_but_one_from_the_last_step_is(hub):
    """Dec 12: a live notebook had a report.md from its pilot step, so its last step ended with no final report."""
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=True)
    quiet(app)
    add_report(app, labx, "m_pilot", 1.0)                         # the pilot's write-up, long before the last step
    last_step(app, labx)
    quiet(app)
    assert len(until(lambda: reports(app, labx), 10)) == 1        # the notebook still gets its final report
    until(lambda: reports(app, labx)[0]["status"] == "done", 10)
    unreport(app, labx)
    add_report(app, labx, "m_final", app.state.tasks.hub.now())   # written in the last step: that one is the report
    with app.state.store.tx() as cx:
        assert app.state.hosted.write_report(cx, app.state.labs.row(cx, labx["id"])) is None


def test_the_watchdog_asks_for_the_report_a_finished_notebook_never_got_and_only_a_recent_one(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=True)
    quiet(app)
    last_step(app, labx)
    quiet(app)
    until(lambda: reports(app, labx) and reports(app, labx)[0]["status"] == "done", 10)
    unreport(app, labx)
    assert app.state.watchdog.unreported() == []                  # it just finished: give it a moment
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET created=created-?, touched=COALESCE(touched, created)-? WHERE lab=?",
                   (WD.REPORT_WITHIN + 60,) * 2 + (labx["id"],))
    assert app.state.watchdog.unreported() == []                  # finished days ago: never spent on unasked
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET created=created+?, touched=touched+? WHERE lab=?",
                   (WD.REPORT_WITHIN + 60 - WD.SILENT_AFTER - 60,) * 2 + (labx["id"],))
        cx.execute("UPDATE labs SET archived=1 WHERE id=?", (labx["id"],))
    assert app.state.watchdog.unreported() == []                  # put away by its head
    with app.state.store.tx() as cx:
        cx.execute("UPDATE labs SET archived=NULL WHERE id=?", (labx["id"],))
    got = app.state.watchdog.sweep()["reported"]
    assert len(got) == 1 and got[0][0] == labx["id"]
    assert [t["id"] for t in reports(app, labx)] == [got[0][1]] and app.state.watchdog.unreported() == []


def test_a_report_task_can_go_to_another_agent_and_stays_the_report(hub):
    c, app, kobby = hub
    labx = notebook(c, kobby, autopilot=False)
    quiet(app)
    last_step(app, labx)
    with app.state.store.tx() as cx:                              # off autopilot the start waits for the head; the report too
        k = next(t for t in tasks(app, labx) if t["purpose"] == "kickoff" and t["status"] in ("waiting", "working"))
        cx.execute("UPDATE lab_tasks SET status='done', finished=? WHERE id=?", (app.state.tasks.hub.now(), k["id"]))
        n = app.state.hosted.report(cx, dict(cx.execute("SELECT * FROM lab_tasks WHERE id=?", (k["id"],)).fetchone()))
    assert n and reports(app, labx)[0]["owner"] == "glm"
    r = c.post(f"/tasks/{n}/reassign", headers=H(kobby), json={"to": "kimi"})
    assert r.status_code == 200, r.text
    moved = [t for t in reports(app, labx) if t["status"] != "dropped"]
    assert len(moved) == 1 and moved[0]["owner"] == "kimi"
