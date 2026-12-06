"""A hub restart (every Railway deploy) mid cloud run: the old process's thread is gone, so the run and any Run again
it had going are ended at startup, plainly. Stop isn't stuck, the run's model token dies, and the lab's cloud time
stops counting on the wall clock."""
import os

from fastapi.testclient import TestClient

from relay import sandbox as SB
from relay.hub import create_app
from relay.tests.test_hosted import ADMIN, FakeChat, H, lab, setup  # noqa: F401  (lab is a fixture)
from relay.tests.test_modelcalls import Provider, call, hub, start  # noqa: F401  (hub is a fixture)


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


def test_a_cloud_run_in_flight_at_restart_is_ended_and_its_token_dies(hub, tmp_path):
    t = hub
    eid, env, box = start(t)                                       # running in its (fake) cloud machine, token minted
    tok = env["BM_MODEL_TOKEN"]
    try:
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
        open(os.path.join(box.dir, "stop"), "w").close()            # let the in-process old thread end (test hygiene)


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
