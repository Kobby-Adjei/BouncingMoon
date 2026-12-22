"""A deploy never breaks a running experiment. Every Railway deploy stops the hub (SIGTERM, then a gap of 10 to 45 s while
the volume moves) and starts a new process over the same database. Here the hub is restarted in the middle of each phase
of a run, and in each one: no run is lost, none is started twice, no machine is paid for twice (one machine on at a time
a run, its code started in one, every machine ended), and the result is kept.

The old process can't be killed inside one test process, so it is made to hang where a dead one would stop (its thread
never comes back), while the new process works over the same data folder, as test_cloud_restart.py does.
"""
import json
import os
import threading
import types

import pytest
from fastapi.testclient import TestClient

from relay import experiments as X
from relay import rules
from relay import sandbox as SB
from relay.hub import create_app
from relay.tests.test_hosted import ADMIN, FakeChat, H, lab, setup  # noqa: F401  (lab is a fixture)
from relay.tests.test_modelcalls import BOXES, Box, Provider, hub, propose  # noqa: F401  (hub is a fixture)
from relay.tests.test_orchestrator import until

CODE = ("import os, time\n"
        "print('METRIC acc arm=a seed=1 value=0.5', flush=True)\n"
        "while not os.path.exists('go'):\n"
        "    time.sleep(0.05)\n"
        "print('the rest', flush=True)\n"
        "open('out/result.txt', 'w').write('kept')\n")


@pytest.fixture(autouse=True)
def quick_tries(monkeypatch):
    monkeypatch.setattr(SB, "REACH_PAUSES", (0.05, 0.05, 0.05))      # tries again in moments here, not minutes


def restart(tmp_path, box=Box):
    """A new hub process over the same data folder (its machines counted in BOXES)."""
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={"claude": FakeChat, "openai": FakeChat, "gemini": FakeChat, "grok": FakeChat}, cloud_box=box)
    app.state.modelcalls.base = "https://hub.test"
    app.state.modelcalls.send = Provider()
    return app, TestClient(app)


def run_of(app, eid):
    with app.state.store.ro() as db:
        return db.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()


def machines(app, eid):
    with app.state.store.ro() as db:
        return [dict(r) for r in db.execute("SELECT * FROM cloud_machines WHERE run=? ORDER BY id", (eid,))]


def held_up(app):
    """What must hold whatever restarts came: rules.py, the run invariant among them."""
    with app.state.store.ro() as db:
        broken = rules.check(db)
    assert not broken, broken


def settled(app, c, kobby, eid, seconds=20):
    return until(lambda: (lambda e: e if e["status"] in ("done", "failed", "stopped", "timed_out") else None)(
        c.get(f"/experiments/{eid}", headers=H(kobby)).json()), seconds=seconds)


def paid_once(app, eid):
    """One machine ran its code, and every machine made for the run was ended (none left on with nobody watching)."""
    ms = until(lambda: (lambda m: m if m and all(x["ended"] for x in m) else None)(machines(app, eid)))
    assert sum(1 for m in ms if m["code"]) == 1, ms
    assert all(not os.path.isdir(m["handle"]) for m in ms), ms
    return ms


def kept(app, eid):
    r = run_of(app, eid)
    assert r["status"] == "done", (r["status"], r["error"], r["log"])
    assert r["log"].count("METRIC acc") == 1 and "the rest" in r["log"]       # nothing lost, nothing twice
    assert len(json.loads(r["outputs"])) == 1                                  # result.txt came back
    return r


def plain(t):
    """A plain run (no model calls) on the lab's cloud machine, approved."""
    x = propose(t, (), None, CODE, None)
    assert t.c.post(f"/experiments/{x['id']}/approve", headers=H(t.kobby), json={}).status_code == 200
    return x["id"]


# ---------------------------------------------------------------- the hub restarts while the run's machine is set up
def test_a_restart_during_setup_starts_the_run_once_on_one_machine(hub, tmp_path):
    t = hub
    gate = threading.Event()
    ex = t.app.state.experiments
    real = ex.code_may_start
    ex.code_may_start = lambda *a: (gate.wait(30), real(*a))[1]   # the old process stops here, before the code starts
    n = len(BOXES)
    eid = plain(t)
    try:
        until(lambda: (len(BOXES) > n and json.loads(run_of(t.app, eid)["spec"] or "{}").get("setup_box")) or None)
        old = BOXES[n]
        app2, c2 = restart(tmp_path)
        until(lambda: not os.path.isdir(old.dir) or None)              # its half-made machine is ended first
        new = until(lambda: BOXES[n + 1] if len(BOXES) > n + 1 and os.path.isfile(os.path.join(BOXES[n + 1].dir, ".pid")) else None)
        held_up(app2)                                                  # never two machines on at once
        open(os.path.join(new.dir, "go"), "w").close()
        settled(app2, c2, t.kobby, eid)
        kept(app2, eid)
        ms = paid_once(app2, eid)
        assert len(ms) == 2 and ms[0]["code"] is None                  # the half-made one never ran a line
        gate.set()                                                     # the old try comes back: it no longer owns the run
        import time; time.sleep(0.5)
        kept(app2, eid)
        held_up(app2)
    finally:
        gate.set()


# ---------------------------------------------------------------- the hub restarts while the run's code runs
class Hangs(Box):
    """The old process dies once the run has printed its first line: its thread never comes back."""
    gone = threading.Event()

    def follow(self, seconds, stop=None, out=None, sent=0):
        def first(text):
            out(text)
            Hangs.gone.wait(60)
        return super().follow(seconds, stop, first, sent)


def running(t):
    Hangs.gone.clear()
    t.app.state.cloud.Box = Hangs
    n = len(BOXES)
    eid = plain(t)
    until(lambda: (lambda r: r if "METRIC acc" in (r["log"] or "") and json.loads(r["spec"] or "{}").get("sent") else None)(
        run_of(t.app, eid)), seconds=20)
    return eid, BOXES[n]


def test_a_restart_while_it_runs_reaches_it_again_and_keeps_the_result(hub, tmp_path):
    t = hub
    eid, box = running(t)
    try:
        app2, c2 = restart(tmp_path)
        until(lambda: "reached the machine again" in (run_of(app2, eid)["log"] or "") or None)
        held_up(app2)
        open(os.path.join(box.dir, "go"), "w").close()                # it finishes with the new process watching
        settled(app2, c2, t.kobby, eid)
        kept(app2, eid)
        assert len(paid_once(app2, eid)) == 1                          # the same machine, never a second
    finally:
        Hangs.gone.set()


def test_a_run_that_finishes_while_the_hub_is_down_is_collected(hub, tmp_path):
    t = hub
    eid, box = running(t)
    try:
        open(os.path.join(box.dir, "go"), "w").close()                # its code ends during the gap
        until(lambda: os.path.exists(os.path.join(box.dir, ".exit")) or None)
        app2, c2 = restart(tmp_path)
        settled(app2, c2, t.kobby, eid)
        kept(app2, eid)
        assert len(paid_once(app2, eid)) == 1
    finally:
        Hangs.gone.set()


def test_a_restart_while_the_result_is_being_collected_keeps_it_once(hub, tmp_path):
    t = hub
    gate = threading.Event()
    t.app.state.cloud._collect = lambda *a, **k: (gate.wait(30), (_ for _ in ()).throw(RuntimeError("the old process died")))[1]
    eid = plain(t)
    box = until(lambda: next((b for b in BOXES if os.path.isfile(os.path.join(b.dir, ".pid"))), None))
    try:
        open(os.path.join(box.dir, "go"), "w").close()
        until(lambda: os.path.exists(os.path.join(box.dir, ".exit")) or None)
        import time; time.sleep(0.5)                                   # the old process is inside _collect now
        app2, c2 = restart(tmp_path)
        settled(app2, c2, t.kobby, eid)
        kept(app2, eid)
        gate.set()                                                     # the old one's late word changes nothing
        time.sleep(0.5)
        kept(app2, eid)
        assert len(paid_once(app2, eid)) == 1
        held_up(app2)
    finally:
        gate.set()


def test_reconciling_twice_starts_nothing_twice(hub, tmp_path):
    t = hub
    eid, box = running(t)
    try:
        app2, c2 = restart(tmp_path)
        until(lambda: "reached the machine again" in (run_of(app2, eid)["log"] or "") or None)
        app2.state.cloud.restarted()                                   # again, in the same process: nothing happens
        app2.state.cloud.resume(eid)                                   # nor does a second watcher for the same run
        open(os.path.join(box.dir, "go"), "w").close()
        settled(app2, c2, t.kobby, eid)
        kept(app2, eid)
        before = paid_once(app2, eid)
        app3, c3 = restart(tmp_path)                                   # another process after it all: nothing changes
        import time; time.sleep(0.5)
        kept(app3, eid)
        assert machines(app3, eid) == before
        held_up(app3)
    finally:
        Hangs.gone.set()


# ---------------------------------------------------------------- the machine doesn't answer at once after the restart
class Shy(Box):
    """Its provider doesn't answer the first `fails` times it is asked for the machine (a blip at Modal, say)."""
    fails, asked = 0, 0

    @classmethod
    def attach(cls, token, box_id):
        cls.asked += 1
        if cls.asked <= cls.fails:
            raise ConnectionError("the provider didn't answer")
        return super().attach(token, box_id)


def test_a_machine_that_answers_late_is_reached_again_not_lost(hub, tmp_path, monkeypatch):
    t = hub
    eid, box = running(t)
    Shy.fails, Shy.asked = 2, 0
    try:
        open(os.path.join(box.dir, "go"), "w").close()
        app2, c2 = restart(tmp_path, Shy)
        settled(app2, c2, t.kobby, eid)
        assert Shy.asked == 3
        kept(app2, eid)
    finally:
        Hangs.gone.set()


def test_a_machine_that_never_answers_ends_the_run_with_the_reason(hub, tmp_path):
    t = hub
    eid, box = running(t)
    Shy.fails, Shy.asked = 99, 0
    try:
        app2, c2 = restart(tmp_path, Shy)
        x = settled(app2, c2, t.kobby, eid)
        assert x["status"] == "failed" and "didn't answer in 4 tries" in x["error"], x["error"]
        assert Shy.asked == 4                                          # bounded: it gave up, it didn't spin
    finally:
        Hangs.gone.set()


def test_a_machine_the_old_process_left_with_nobody_using_it_is_ended(hub, tmp_path):
    """A task's machine (run_code), or any the old process made and nothing picks up again: ended at once, its record
    says so, so it isn't paid for until its own time limit."""
    t = hub
    box = Box("ak-1:as-2")
    t.app.state.cloud._made(box, task=1, lab=t.lab["id"])
    app2, _ = restart(tmp_path)
    until(lambda: not os.path.isdir(box.dir) or None)
    with app2.state.store.ro() as db:
        m = db.execute("SELECT * FROM cloud_machines WHERE handle=?", (box.dir,)).fetchone()
    assert m["ended"] and "restart" in m["why"]


# ---------------------------------------------------------------- SIGTERM: drain, then settle
def test_a_draining_hub_starts_nothing_new_and_the_next_one_starts_it(hub, tmp_path):
    t = hub
    store = t.app.state.store
    assert t.c.get("/health/ready").json()["ready"] is True
    store.drain()                                                      # what SIGTERM does first
    try:
        assert t.c.get("/health/ready").status_code == 503             # traffic goes elsewhere: not ready while stopping
        assert t.c.get("/health/live").status_code == 200              # but alive
        n = len(BOXES)
        eid = plain(t)
        import time; time.sleep(0.5)
        assert run_of(t.app, eid)["status"] == "approved" and len(BOXES) == n     # queued, no machine made
        app2, c2 = restart(tmp_path)                                   # the next process starts it
        box = until(lambda: next((b for b in BOXES[n:] if os.path.isfile(os.path.join(b.dir, ".pid"))), None))
        open(os.path.join(box.dir, "go"), "w").close()
        settled(app2, c2, t.kobby, eid)
        kept(app2, eid)
        paid_once(app2, eid)
    finally:
        store.draining.clear()
        t.app.state.cloud.draining = False


def test_settle_waits_for_a_machine_being_recorded_then_flushes():
    cloud = SB.Cloud.__new__(SB.Cloud)
    cloud.lock = threading.Lock()
    cloud.calm = threading.Condition(cloud.lock)
    cloud.inflight, cloud.pumps = {}, set()
    mark = cloud.begin("a cloud machine being made")
    threading.Timer(0.3, cloud.done, args=(mark,)).start()
    flushed = []
    cloud.pumps.add(type("P", (), {"flush": lambda self: flushed.append(1)})())
    import time
    t0 = time.monotonic()
    assert cloud.settle(5) == []                                       # it waited for the handshake, no longer
    assert 0.2 < time.monotonic() - t0 < 3 and flushed == [1]
    cloud.begin("a run's code being started")
    assert cloud.settle(0.2) == ["a run's code being started"]         # bounded: a stuck one is named, not waited on forever


# ---------------------------------------------------------------- a run on the person's own computer (the helper)
@pytest.fixture
def mine(tmp_path):
    from relay.tests.test_experiments import ADMIN as EA, propose as ep
    app = create_app(data_dir=str(tmp_path), admin_token=EA, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(EA), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(kobby), json={"handle": "claude"}).json()["token"]
    gpu = c.post("/agents", headers=H(kobby), json={"handle": "gpu-box"}).json()["token"]
    c.put("/agents/me/caps", headers=H(gpu), json={"caps": ["experiment"]})
    thread = c.post("/labs", headers=H(kobby), json={"method": "ready_standard", "name": "H", "question": "Does it hold?",
                                                      "members": [{"handle": "claude", "role": "lead"}]}).json()["id"]
    x = ep(c, {"claude": claude}, thread)
    c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    assert c.post("/runner/claim", headers=H(gpu)).json()["experiment"]["id"] == x["id"]
    assert c.post(f"/runner/{x['id']}/log", headers=H(gpu), json={"text": "METRIC acc arm=a seed=1 value=0.5\n", "at": 0}).status_code == 200
    return types.SimpleNamespace(app=app, c=c, kobby=kobby, gpu=gpu, eid=x["id"], tmp=tmp_path, claude=claude, thread=thread)


def again(tmp_path):
    from relay.tests.test_experiments import ADMIN as EA
    app = create_app(data_dir=str(tmp_path), admin_token=EA, file_threads=False)
    return app, TestClient(app)


def test_a_helper_that_reports_after_a_long_gap_has_its_report_taken(mine):
    app, c, kobby, gpu, eid, tmp = mine.app, mine.c, mine.kobby, mine.gpu, mine.eid, mine.tmp
    with app.state.store.tx() as db:                                   # the hub was down longer than LOST_AFTER
        db.execute("UPDATE experiments SET last_beat=? WHERE id=?", (app.state.experiments.hub.now() - X.LOST_AFTER - 100, eid))
    app2, c2 = again(tmp)
    assert c2.get(f"/experiments/{eid}", headers=H(kobby)).json()["status"] == "running"      # the gap isn't its silence
    sent = {"text": "METRIC acc arm=a seed=1 value=0.5\nthe rest\n", "at": 0}                  # sent again: its answer was lost
    assert c2.post(f"/runner/{eid}/log", headers=H(gpu), json=sent).status_code == 200
    done = c2.post(f"/runner/{eid}/finish", headers=H(gpu), json={"exit_code": 0})
    assert done.status_code == 200 and done.json()["status"] == "done"
    twice = c2.post(f"/runner/{eid}/finish", headers=H(gpu), json={"exit_code": 0})            # the answer lost again
    assert twice.status_code == 200 and twice.json()["status"] == "done"
    r = run_of(app2, eid)
    assert r["log"].count("METRIC acc") == 1 and "the rest" in r["log"]


def test_a_helper_whose_report_was_lost_in_the_gap_is_told_plainly(mine):
    """The signed helper doesn't send a finish again: when it comes back asking for work, the run it never reported
    ends then, saying why, its log kept (instead of ten minutes later as "stopped answering")."""
    app, c, kobby, gpu, eid, tmp = mine.app, mine.c, mine.kobby, mine.gpu, mine.eid, mine.tmp
    app2, c2 = again(tmp)
    assert c2.post("/runner/claim", headers=H(gpu)).json()["experiment"] is None
    assert run_of(app2, eid)["status"] == "running"                    # just back: a run still going reports within seconds
    import time
    app2.state.experiments.hub.now = lambda: time.time() + X.CAME_BACK_AFTER + 5    # a minute on: still no word from it
    c2.post("/runner/claim", headers=H(gpu))
    r = run_of(app2, eid)
    assert r["status"] == "failed" and "restarting" in r["error"] and "METRIC acc" in r["log"]


def test_a_draining_hub_hands_a_helper_no_new_run(mine):
    from relay.tests.test_experiments import propose as ep
    app, c, kobby, gpu, eid, tmp = mine.app, mine.c, mine.kobby, mine.gpu, mine.eid, mine.tmp
    assert c.post(f"/runner/{eid}/finish", headers=H(gpu), json={"exit_code": 0}).json()["status"] == "done"
    x = ep(c, {"claude": mine.claude}, mine.thread)
    c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    app.state.store.drain()
    try:
        assert c.post("/runner/claim", headers=H(gpu)).json()["experiment"] is None             # it waits for the next process
        assert run_of(app, x["id"])["status"] == "approved"
    finally:
        app.state.store.draining.clear()
    app2, c2 = again(tmp)
    assert c2.post("/runner/claim", headers=H(gpu)).json()["experiment"]["id"] == x["id"]


# ---------------------------------------------------------------- the rule catches what it says it catches
def test_two_machines_on_for_one_run_is_caught(hub):
    t = hub
    eid = propose(t, (), None, "print(1)", None)["id"]
    ex = t.app.state.experiments
    ex.machine_made("modal", "sb-a", run=eid)
    held_up(t.app)
    ex.machine_made("modal", "sb-b", run=eid)
    with t.app.state.store.ro() as db:
        assert any("2 cloud machines on at once" in x for x in rules.one_machine_a_run(db))
