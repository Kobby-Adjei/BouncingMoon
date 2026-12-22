"""A hub restart (every Railway deploy) mid cloud run: the old process's thread is gone. A run whose machine was
recorded is reached again and goes on, its output kept from exactly where the log stopped. One that can't be reached
(and any Run again) is ended at startup, plainly: Stop isn't stuck, the run's model token dies, and the lab's cloud
time stops counting on the wall clock."""
import json
import os
import threading

from fastapi.testclient import TestClient

from relay import sandbox as SB
from relay.hub import create_app
from relay.tests.test_hosted import ADMIN, FakeChat, H, lab, setup  # noqa: F401  (lab is a fixture)
from relay.tests.test_modelcalls import BOXES, Box, Provider, call, hub, propose, start  # noqa: F401  (hub is a fixture)
from relay.tests.test_orchestrator import until


def restart(tmp_path):
    """A new process over the same data folder."""
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={"claude": FakeChat, "openai": FakeChat, "gemini": FakeChat, "grok": FakeChat},
                     cloud_box=SB.LocalBox)
    app.state.modelcalls.base = "https://hub.test"
    app.state.modelcalls.send = Provider()
    return app, TestClient(app)


def left(app, lab_id):
    with app.state.store.ro() as db:
        return app.state.cloud.lab_left(db, db.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone())


def forget_machine(app, eid):
    """As a run started before machines were recorded (or one whose record was lost): nothing to reach again."""
    with app.state.store.tx() as db:
        spec = json.loads(db.execute("SELECT spec FROM experiments WHERE id=?", (eid,)).fetchone()[0] or "{}")
        spec.pop("box", None)
        db.execute("UPDATE experiments SET spec=? WHERE id=?", (json.dumps(spec), eid))


def old_machine_ended(box):
    """The run was ended at the restart, so its machine, which nothing uses now, was ended by the new process too (never
    left on, and paid for, until its own time limit). The old in-process thread then ends by itself."""
    until(lambda: not os.path.isdir(box.dir) or None, seconds=10)


def test_a_cloud_run_in_flight_at_restart_is_ended_and_its_token_dies(hub, tmp_path):
    t = hub
    eid, env, box = start(t)                                       # running in its (fake) cloud machine, token minted
    tok = env["BM_MODEL_TOKEN"]
    try:
        forget_machine(t.app, eid)
        app2, c2 = restart(tmp_path)
        x = c2.get(f"/experiments/{eid}", headers=H(t.kobby)).json()
        assert x["status"] == "failed" and "hub restarted" in x["error"]
        t2 = type(t)(c=c2, app=app2, kobby=t.kobby, lab=t.lab, p=None)
        assert call(t2, eid, tok).status_code == 401              # its token died with it
        with app2.state.store.ro() as db:
            assert db.execute("SELECT COUNT(*) FROM model_tokens WHERE experiment=? AND revoked IS NULL", (eid,)).fetchone()[0] == 0
            ev = [r["text"] for r in db.execute("SELECT text FROM lab_events WHERE ref=?", (eid,))]
        assert any("hub restarted" in e for e in ev), ev
        before = left(app2, t.lab["id"])
        assert before > 0
        app2.state.cloud.hub.now = lambda: __import__("time").time() + 36000    # ten hours later
        assert left(app2, t.lab["id"]) == before                   # its minutes stopped counting
        r = c2.post(f"/experiments/{eid}/stop", headers=H(t.kobby))
        assert r.status_code == 400 and "already failed" in r.text
        app3, _ = restart(tmp_path)                                # a second restart changes nothing
        with app3.state.store.ro() as db:
            assert db.execute("SELECT status FROM experiments WHERE id=?", (eid,)).fetchone()[0] == "failed"
    finally:
        old_machine_ended(box)


def _run(app, labx, by="kobby"):
    """A recorded run_code call that Run again can replay."""
    with app.state.store.tx() as db:
        return db.execute("INSERT INTO code_runs(task, lab, by, code, seconds, created, manifest) VALUES (1, ?, ?, 'print(1)', 1, ?, ?)",
                          (labx["id"], by, app.state.cloud.hub.now(), '{"box": "b1"}')).lastrowid


def test_a_run_again_in_flight_at_restart_is_ended_and_stops_counting(lab, tmp_path):
    c, app, kobby = lab
    labx = setup(c, kobby)
    rid = _run(app, labx)
    now = app.state.cloud.hub.now()
    with app.state.store.tx() as db:                               # the old process had it running for ten minutes
        db.execute("INSERT INTO code_reruns(run, by, status, created) VALUES (?, 'kobby', 'running', ?)", (rid, now - 600))
    app2, c2 = restart(tmp_path)
    with app2.state.store.ro() as db:
        x = db.execute("SELECT * FROM code_reruns WHERE run=?", (rid,)).fetchone()
    assert x["status"] == "failed" and "hub restarted" in x["stderr"] and x["finished"]
    assert 590 <= x["seconds"] <= 700                               # what it had, up to the restart
    before = left(app2, labx["id"])
    app2.state.cloud.hub.now = lambda: __import__("time").time() + 36000
    assert left(app2, labx["id"]) == before


def test_run_again_without_a_modal_key_takes_no_cloud_time(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)                                         # no Modal key saved
    rid = _run(app, labx)
    r = c.post(f"/code-runs/{rid}/rerun", headers=H(kobby))
    assert r.status_code == 400 and "no Modal key" in r.text
    with app.state.store.ro() as db:
        x = db.execute("SELECT * FROM code_reruns WHERE run=?", (rid,)).fetchone()
    assert x["status"] == "failed" and x["seconds"] == 0 and x["finished"]
    before = left(app, labx["id"])
    app.state.cloud.hub.now = lambda: __import__("time").time() + 36000
    assert left(app, labx["id"]) == before


def test_a_long_outage_charges_a_run_again_only_up_to_its_machines_limit(lab, tmp_path):
    c, app, kobby = lab
    labx = setup(c, kobby)
    rid = _run(app, labx)
    with app.state.store.tx() as db:                               # the hub was down a day after it started
        db.execute("INSERT INTO code_reruns(run, by, status, created) VALUES (?, 'kobby', 'running', ?)", (rid, app.state.cloud.hub.now() - 86400))
    app2, _ = restart(tmp_path)
    with app2.state.store.ro() as db:
        x = db.execute("SELECT * FROM code_reruns WHERE run=?", (rid,)).fetchone()
    assert x["status"] == "failed" and x["seconds"] == SB.RERUN_SECONDS


def test_an_old_run_again_failed_without_a_time_stops_counting_after_restart(lab, tmp_path):
    c, app, kobby = lab
    labx = setup(c, kobby)
    rid = _run(app, labx)
    with app.state.store.tx() as db:                               # written before seconds=0 was recorded for it
        db.execute("INSERT INTO code_reruns(run, by, status, stderr, created) VALUES (?, 'kobby', 'failed', 'No Modal key in Keys.', ?)",
                   (rid, app.state.cloud.hub.now() - 600))
    app2, _ = restart(tmp_path)
    with app2.state.store.ro() as db:
        x = db.execute("SELECT * FROM code_reruns WHERE run=?", (rid,)).fetchone()
    assert x["seconds"] == 0 and x["finished"]
    before = left(app2, labx["id"])
    app2.state.cloud.hub.now = lambda: __import__("time").time() + 36000
    assert left(app2, labx["id"]) == before


def test_a_cloud_run_approved_but_not_started_at_restart_is_started(hub, tmp_path, monkeypatch):
    t = hub
    from relay.tests.test_modelcalls import propose
    t.app.state.experiments.hub.on_cloud_run = lambda eid: None   # the old process dies between approval and start
    x = propose(t, ("gemini",), None, "print(1)", None)
    assert t.c.post(f"/experiments/{x['id']}/approve", headers=H(t.kobby), json={}).status_code == 200
    began = []
    monkeypatch.setattr(SB.Cloud, "run_experiment", lambda self, eid: began.append(eid))
    restart(tmp_path)
    assert began == [x["id"]]


# ---------------------------------------------------------------- reached again after a restart
class Dies(Box):
    """The old process: once the run has printed its first line, its thread is gone (it hangs, as a dead process
    would), while the code goes on in its machine."""
    gone = threading.Event()

    def follow(self, seconds, stop=None, out=None, sent=0):
        def first(text):
            out(text)
            Dies.gone.wait(60)                                     # never comes back while the test runs
        return super().follow(seconds, stop, first, sent)


GOES_ON = ("import os, time\n"
           "print('METRIC acc arm=a seed=1 value=0.5', flush=True)\n"
           "while not os.path.exists('go'):\n"
           "    time.sleep(0.05)\n"
           "print('printed while the hub was down', flush=True)\n"
           "open('out/result.txt', 'w').write('kept')\n"
           "print('token', os.environ.get('BM_MODEL_TOKEN'))\n")


def test_a_cloud_run_in_flight_at_restart_is_reached_again_and_finishes(hub, tmp_path):
    t = hub
    Dies.gone.clear()
    t.app.state.cloud.Box = Dies
    x = propose(t, ("gemini",), None, GOES_ON, None)
    n = len(BOXES)
    assert t.c.post(f"/experiments/{x['id']}/approve", headers=H(t.kobby), json={}).status_code == 200
    eid = x["id"]
    try:
        def logged():
            with t.app.state.store.ro() as db:
                r = db.execute("SELECT log, spec FROM experiments WHERE id=?", (eid,)).fetchone()
            return r if "METRIC acc" in (r["log"] or "") and json.loads(r["spec"] or "{}").get("sent") else None
        until(logged, seconds=20)                                  # the old process wrote the first line, then died
        box = BOXES[n]
        with t.app.state.store.ro() as db:
            spec = json.loads(db.execute("SELECT spec FROM experiments WHERE id=?", (eid,)).fetchone()[0])
        assert spec["box"] == box.dir and spec["sent"] > 0
        open(os.path.join(box.dir, "go"), "w").close()             # it prints on while nobody watches
        app2, c2 = restart(tmp_path)
        done = until(lambda: (lambda e: e if e["status"] in ("done", "failed", "stopped") else None)(
            c2.get(f"/experiments/{eid}", headers=H(t.kobby)).json()), seconds=20)
        assert done["status"] == "done", done.get("error")
        with app2.state.store.ro() as db:
            log = db.execute("SELECT log FROM experiments WHERE id=?", (eid,)).fetchone()[0]
            live = db.execute("SELECT COUNT(*) FROM model_tokens WHERE experiment=? AND revoked IS NULL", (eid,)).fetchone()[0]
            ev = [r["text"] for r in db.execute("SELECT text FROM lab_events WHERE ref=?", (eid,))]
        assert log.count("METRIC acc") == 1                        # from exactly where the log stopped: nothing twice
        assert "printed while the hub was down" in log and "reached the machine again" in log
        assert "bmm_" not in log and "token [run token]" in log    # the token taken out by its shape: it isn't kept
        assert live == 0                                           # its token died when it ended
        assert not any("hub restarted" in e and "lost" in e for e in ev), ev
        assert done.get("media") or done.get("outputs") or "result.txt" in json.dumps(done)
    finally:
        Dies.gone.set()


def test_a_run_whose_machine_is_gone_at_restart_is_ended_as_lost(hub, tmp_path):
    t = hub
    eid, env, box = start(t)
    try:
        with t.app.state.store.tx() as db:                         # its machine ended while the hub was down
            db.execute("UPDATE experiments SET spec=? WHERE id=?", (json.dumps({"box": str(tmp_path / "no-such-box")}), eid))
        app2, c2 = restart(tmp_path)
        x = until(lambda: (lambda e: e if e["status"] != "running" else None)(
            c2.get(f"/experiments/{eid}", headers=H(t.kobby)).json()), seconds=10)
        assert x["status"] == "failed" and "hub restarted" in x["error"]
        with app2.state.store.ro() as db:
            assert db.execute("SELECT COUNT(*) FROM model_tokens WHERE experiment=? AND revoked IS NULL", (eid,)).fetchone()[0] == 0
    finally:
        old_machine_ended(box)


# ---------------------------------------------------------------- cut off while its machine was being set up
def test_a_run_cut_off_while_being_set_up_starts_again_instead_of_being_lost(hub, tmp_path, monkeypatch):
    """Its machine was made and its files copied, but its code hadn't started, so no machine was recorded to reach again.
    It never ran a line: it's approved again and starts afresh, and the half-made machine is ended. Twice more, and it
    ends as lost, as before."""
    t = hub
    x = propose(t, ("gemini",), None, "print(1)", None)
    t.app.state.experiments.hub.on_cloud_run = lambda eid: None
    assert t.c.post(f"/experiments/{x['id']}/approve", headers=H(t.kobby), json={}).status_code == 200
    eid = x["id"]
    began, ended = [], []
    monkeypatch.setattr(SB.Cloud, "run_experiment", lambda self, e: began.append(e))
    monkeypatch.setattr(SB.Cloud, "_end_box", lambda self, e, b, p: ended.append((e, b)))
    for n in (1, 2):
        with t.app.state.store.tx() as db:                    # the old process, mid setup: running, its machine made
            db.execute("UPDATE experiments SET status='running', started=?, spec=? WHERE id=?",
                       (1.0, json.dumps({"setup": True, "setup_box": f"sb-{n}", "restarts": n - 1}), eid))
        app2, c2 = restart(tmp_path)
        x2 = c2.get(f"/experiments/{eid}", headers=H(t.kobby)).json()
        until(lambda: len(began) == n or None)                 # its half-made machine ended first, then it starts afresh
        assert x2["status"] == "approved" and began[-1] == eid and ended[-1] == (eid, f"sb-{n}")
        assert "starts again" in (x2.get("log") or "")
    with t.app.state.store.tx() as db:                        # a third restart in setup: lost, as before
        db.execute("UPDATE experiments SET status='running', started=?, spec=? WHERE id=?",
                   (1.0, json.dumps({"setup": True, "setup_box": "sb-3", "restarts": 2}), eid))
    app3, c3 = restart(tmp_path)
    assert c3.get(f"/experiments/{eid}", headers=H(t.kobby)).json()["status"] == "failed"


def test_a_run_whose_code_started_is_never_started_again(hub, tmp_path):
    """Its code ran (the machine was recorded, then the record lost): starting it again could repeat what it did."""
    t = hub
    eid, env, box = start(t)
    try:
        with t.app.state.store.ro() as db:
            spec = json.loads(db.execute("SELECT spec FROM experiments WHERE id=?", (eid,)).fetchone()[0])
        assert "box" in spec and not spec.get("setup")        # once its code starts, it is no longer in setup
        forget_machine(t.app, eid)
        app2, c2 = restart(tmp_path)
        assert c2.get(f"/experiments/{eid}", headers=H(t.kobby)).json()["status"] == "failed"
    finally:
        old_machine_ended(box)


def test_only_the_try_that_owns_the_run_may_start_its_code(hub, tmp_path, monkeypatch):
    """The gate before code: a try whose run a restart started afresh never starts the code; Stop pressed during setup
    stops it there; and the cloud time a cut-off setup took still counts on the lab."""
    t = hub
    x = propose(t, ("gemini",), None, "print(1)", None)
    t.app.state.experiments.hub.on_cloud_run = lambda eid: None
    assert t.c.post(f"/experiments/{x['id']}/approve", headers=H(t.kobby), json={}).status_code == 200
    eid, ex = x["id"], t.app.state.experiments
    with t.app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='running', started=?, spec=? WHERE id=?",
                   (t.app.state.cloud.hub.now() - 300, json.dumps({"setup": True, "attempt": "old", "setup_box": "sb"}), eid))
    before = left(t.app, t.lab["id"])
    monkeypatch.setattr(SB.Cloud, "run_experiment", lambda self, e: None)
    monkeypatch.setattr(SB.Cloud, "_end_box", lambda self, e, b, p: None)
    app2, c2 = restart(tmp_path)                                  # requeued: the old try no longer owns it
    assert app2.state.experiments.code_may_start(eid, "old", {}) == "gone"
    assert abs(left(app2, t.lab["id"]) - before) < 5              # its 5 minutes of setup still count
    with app2.state.store.tx() as db:                             # the new try, mid setup, and Stop is pressed
        db.execute("UPDATE experiments SET status='running', started=?, spec=?, stop_requested=1 WHERE id=?",
                   (app2.state.cloud.hub.now(), json.dumps({"setup": True, "attempt": "new", "spent": 300}), eid))
    assert app2.state.experiments.code_may_start(eid, "new", {}) == "stopped"
    with app2.state.store.tx() as db:
        db.execute("UPDATE experiments SET stop_requested=0 WHERE id=?", (eid,))
    assert app2.state.experiments.code_may_start(eid, "new", {"cpus": 2}) == "ok"
    with app2.state.store.ro() as db:                             # out of setup: a restart from here never starts it again
        assert "setup" not in json.loads(db.execute("SELECT spec FROM experiments WHERE id=?", (eid,)).fetchone()[0])


def test_a_try_that_no_longer_owns_the_run_ends_its_machine_and_leaves_the_run_alone(hub, monkeypatch):
    """A restart started the run afresh while the old try was still making its machine: the old try ends its machine,
    and neither ends the run nor revokes the model token the new try now holds."""
    t = hub
    ex = t.app.state.experiments
    monkeypatch.setattr(ex, "code_may_start", lambda eid, attempt, spec: "gone")
    x = propose(t)
    n = len(BOXES)
    assert t.c.post(f"/experiments/{x['id']}/approve", headers=H(t.kobby), json={}).status_code == 200
    box = until(lambda: BOXES[n] if len(BOXES) > n else None)
    until(lambda: not os.path.exists(box.dir) or None)            # its machine is ended
    import time; time.sleep(0.3)
    with t.app.state.store.ro() as db:
        st = db.execute("SELECT status FROM experiments WHERE id=?", (x["id"],)).fetchone()[0]
        live = db.execute("SELECT COUNT(*) FROM model_tokens WHERE experiment=? AND revoked IS NULL", (x["id"],)).fetchone()[0]
    assert st == "running"                                          # the run is the new try's to finish
    assert live == 1                                                # and so is its token
