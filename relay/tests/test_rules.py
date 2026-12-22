"""The rules catch what they say they catch: each one, planted broken in a real hub's database, is reported, and a healthy
notebook reports nothing (the way relay.planted measures the gates)."""
import pytest

from relay import rules
from relay.tests.sim import H, Sim


@pytest.fixture
def sim(tmp_path, monkeypatch):
    s = Sim(tmp_path, monkeypatch)
    a, b = s.key("claude", "sk-ant-key-aaaa-0001"), s.key("claude", "sk-ant-key-bbbb-0002")
    s.agent("glm", "claude", a)
    s.agent("kimi", "claude", b)
    s.lab([{"handle": "glm", "role": "lead"}, {"handle": "kimi", "role": "researcher"}], autopilot=True)
    s.drain()
    return s


def plant(s, sql, *args):
    with s.app.state.store.tx() as c:
        c.execute(sql, args)


def broken(s):
    with s.app.state.store.ro() as c:
        return rules.check(c)


def give(s, to, what):
    return s.c.post(f"/labs/{s.labx['id']}/tasks", headers=H(s.tok), json={"to": to, "what": what}).json()["task"]["id"]


def test_a_healthy_notebook_breaks_no_rule(sim):
    give(sim, "kimi", "Find papers.")
    sim.drain()
    assert broken(sim) == []


def test_two_open_coordinators_in_one_step_are_caught(sim):
    n, m = give(sim, "glm", "Coordinate."), give(sim, "kimi", "Coordinate too.")
    plant(sim, "UPDATE lab_tasks SET purpose='wrapup', step=0 WHERE id IN (?,?)", n, m)
    assert any(x.startswith("one_coordinator") for x in broken(sim))


def test_open_work_for_someone_not_in_the_notebook_is_caught(sim):
    n = give(sim, "kimi", "Find papers.")
    plant(sim, "DELETE FROM lab_members WHERE handle='kimi'")
    assert any(x.startswith("owners_are_here") for x in broken(sim))


def test_a_move_that_loses_anything_is_caught(sim):
    n = give(sim, "kimi", "Find papers.")
    plant(sim, "UPDATE lab_tasks SET started=?, progress='Read 3 papers', worklog='search_papers(q=x) → 3 results' WHERE id=?",
          sim.clock(), n)
    assert sim.c.post(f"/tasks/{n}/reassign", headers=H(sim.tok), json={"to": "glm"}).status_code == 200
    assert broken(sim) == []                           # a real move keeps everything
    with sim.app.state.store.ro() as c:
        m = c.execute("SELECT moved_to FROM lab_tasks WHERE id=?", (n,)).fetchone()["moved_to"]
    plant(sim, "UPDATE lab_tasks SET what='Something else' WHERE id=?", m)
    plant(sim, "DELETE FROM task_notes WHERE task=?", m)
    got = broken(sim)
    assert any("lost its what" in x for x in got) and any("no handover" in x for x in got)
    assert any("looked up didn't go with it" in x for x in got)


def test_checking_your_own_work_is_caught(sim):
    n = give(sim, "kimi", "Find papers.")
    sim.drain()
    k = give(sim, "glm", "Check it.")
    plant(sim, "UPDATE lab_tasks SET kind='check', checks=?, owner='kimi' WHERE id=?", n, k)
    assert any(x.startswith("checks_are_independent") for x in broken(sim))


def test_a_task_taken_back_mid_run_gets_no_more_calls(sim):
    """The simulator's own watch, on the case chaos found: a task dropped while its agent thinks makes no more calls."""
    n, before = give(sim, "kimi", "Find papers."), sim.calls
    sim.during(lambda: sim.c.post(f"/tasks/{n}/drop", headers=H(sim.tok)))
    sim.drain()
    assert sim.broken == [] and sim.calls == before + 1
    assert next(t for t in sim.tasks() if t["id"] == n)["status"] == "dropped"


def test_a_key_removed_mid_run_is_never_called_again(sim):
    n, before = give(sim, "kimi", "Find papers."), sim.calls
    with sim.app.state.store.ro() as c:
        kname = c.execute("SELECT name FROM vault_keys WHERE hint='0002'").fetchone()["name"]
    sim.during(lambda: sim.c.delete(f"/me/keys/claude/{kname}", headers=H(sim.tok), params={"sure": True}))
    sim.drain()
    assert sim.broken == []
    moved = next(t for t in sim.tasks() if t["id"] == n)        # it stopped on that key and went on with glm
    assert moved["status"] == "dropped" and next(t for t in sim.tasks() if t["id"] == moved["moved_to"])["owner"] == "glm"


def _imported(sim, licence=False):
    """Imported work in the notebook (a ZIP, read and made into it), with or without a licence."""
    from relay.tests.test_imports import project, zip_of
    o = sim.c.post("/imports/read", params={"name": "w.zip"}, content=zip_of(project(licence=licence)),
                   headers={**H(sim.tok), "content-type": "application/zip"}).json()
    sim.c.post(f"/imports/{o['id']}/make", headers=H(sim.tok), json={"rerun": "none", "into": sim.labx["id"]})
    return o["id"]


def test_unlicensed_imported_work_with_a_link_is_caught(sim):
    _imported(sim)
    assert broken(sim) == []
    plant(sim, "UPDATE labs SET share='s_planted' WHERE id=?", sim.labx["id"])
    assert any(x.startswith("unlicensed_stays_private") for x in broken(sim))


def test_an_imported_rerun_that_counts_without_matching_is_caught(sim):
    iid = _imported(sim, licence=True)
    with sim.app.state.store.ro() as c:
        sid = c.execute("SELECT id FROM imported_scripts WHERE import=?", (iid,)).fetchone()["id"]
    plant(sim, "INSERT INTO import_reruns(run,script,row,by,created,verdict,counted) VALUES ('ex_planted',?,0,'x',0,'different',1)", sid)
    assert any(x.startswith("imported_numbers_need_a_same_rerun") for x in broken(sim))


def _run(sim, eid, minutes, preset="python", network=0, sealed=1, auto='{"gpu_day": 60, "run_max": 120, "internet": false}', later=0):
    plant(sim, "INSERT INTO experiments(id,thread,proposed_by,title,filename,code,preset,minutes,status,created,updated,decided,"
               "network,sealed_only,auto) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
          eid, sim.labx["thread"], "glm", eid, "main.py", "print(1)", preset, minutes, "approved", sim.clock(), sim.clock(), sim.clock() + later,
          network, sealed, auto)


def test_a_run_autopilot_started_past_its_limits_is_caught(sim):
    _run(sim, "ex_fits", 40, preset="pytorch-gpu")
    assert broken(sim) == []                                     # inside its limits: nothing to say
    _run(sim, "ex_long", 200)
    _run(sim, "ex_online", 5, network=1, sealed=0)
    _run(sim, "ex_gpu", 30, preset="pytorch-gpu", later=600)     # 40 + 30 GPU minutes in a day, past 60
    got = [x for x in broken(sim) if x.startswith("autopilot_within_its_limits")]
    assert any("ex_long asks for 200 minutes, past autopilot's 120" in x for x in got)
    assert any("ex_online was let online on autopilot" in x for x in got)
    assert any("ex_gpu took autopilot to 70 GPU minutes in a day, past its 60" in x for x in got)
    assert not any("ex_fits" in x for x in got)
