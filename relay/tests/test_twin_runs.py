"""A paid run is not started twice. In Dec 2026 an agent proposed a second live 1,020-call run of one test while the
first was still running, autopilot approved both, and the second was cut off after 138 paid calls. Now a run that calls
the same models as one of the proposer's runs still approved or running, for the same task or with the same code and
inputs, is refused when it's proposed, at Approve and by autopilot, with what to do instead. A person's own runs
are theirs to repeat."""
from relay.experiments import ExperimentIn
from relay.tests.test_autopilot import lab  # noqa: F401  (fixture)
from relay.tests.test_hosted import H

GEMINI = 'import bm\nr = bm.model("gemini", "gemini-3-flash-preview", [{"role": "user", "content": ["hi"]}])\nprint(r["text"])\n'
GROK = 'import bm\nr = bm.model("grok", "grok-4", [{"role": "user", "content": ["hi"]}])\nprint(r["text"])\n'


def setup(lab, monkeypatch):
    c, app, kobby, x = lab
    monkeypatch.setenv("RELAY_PUBLIC_URL", "https://hub.example")
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "gemini", "key": "AIza-real-secret-0001"})
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "grok", "key": "xai-real-secret-0001"})
    c.post("/agents", headers=H(kobby), json={"handle": "cc"})                   # a connected agent: nothing runs it but this test
    c.post(f"/labs/{x['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "lead"})
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Run the live test"}).json()["task"]["id"]
    return c, app, kobby, x, n


def propose(app, x, who="cc", **kw):
    return app.state.experiments.propose(who, ExperimentIn(lab=x["id"], **{"code": GEMINI, "minutes": 5, **kw}))


def set_status(app, eid, status):
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status=? WHERE id=?", (status, eid))


def refused(app, x, **kw):
    from relay.experiments import ExperimentError
    try:
        propose(app, x, **kw)
    except ExperimentError as e:
        return str(e)
    return None


def test_a_second_paid_run_of_the_same_task_is_refused_while_the_first_runs(lab, monkeypatch):
    c, app, kobby, x, n = setup(lab, monkeypatch)
    first = propose(app, x, title="Live test: 85 recordings", task=n, inputs=[])
    set_status(app, first["id"], "running")
    # another wrapper around the same test, under another title: the same task and models
    why = refused(app, x, title="Qwen 85: live wrong-caption test", task=n, code=GEMINI + "# a thin launcher\n")
    assert why and first["id"] in why and "still running" in why and "pay again" in why and "stop_experiment" in why
    # the same code and inputs with no task is the same run too
    assert refused(app, x, title="Again by hand", code=GEMINI)
    # what isn't a twin still goes: another model, a free run, another agent's own check of it
    assert propose(app, x, title="The same test on Grok", task=n, code=GROK)["status"] in ("proposed", "approved", "running")
    assert propose(app, x, title="Count the rows", task=n, code="print(1)")["id"]
    c.post("/agents", headers=H(kobby), json={"handle": "rival"})
    c.post(f"/labs/{x['id']}/members", headers=H(kobby), json={"handle": "rival", "role": "skeptic"})
    assert propose(app, x, who="rival", title="Rerun to check", code=GEMINI)["id"]
    # a person who starts the same paid run twice means to
    kobby_first = propose(app, x, who="kobby", title="Mine")
    set_status(app, kobby_first["id"], "running")
    assert propose(app, x, who="kobby", title="Mine again")["id"]
    # once the first has finished (or was stopped), the next one may go
    set_status(app, first["id"], "failed")
    assert propose(app, x, title="Live test: 85 recordings, retry", task=n)["id"]


def test_approve_and_autopilot_refuse_the_second_of_two_waiting_twins(lab, monkeypatch):
    c, app, kobby, x, n = setup(lab, monkeypatch)
    a = propose(app, x, title="Live test", task=n)
    b = propose(app, x, title="Live test through a launcher", task=n, code=GEMINI + "# launcher\n")
    assert a["status"] == b["status"] == "proposed"                       # both wait: neither costs anything yet
    set_status(app, a["id"], "running")                                   # the head approved the first, and it runs
    got = c.post(f"/experiments/{b['id']}/approve", headers=H(kobby), json={})
    assert got.status_code == 400 and "cc's run" in got.json()["detail"] and a["id"] in got.json()["detail"]
    with app.state.store.ro() as db:
        lab_r = db.execute("SELECT * FROM labs WHERE id=?", (x["id"],)).fetchone()
        r = db.execute("SELECT * FROM experiments WHERE id=?", (b["id"],)).fetchone()
        assert "pay twice" in app.state.autopilot.blocks(db, lab_r, r)
        assert db.execute("SELECT status FROM experiments WHERE id=?", (b["id"],)).fetchone()["status"] == "proposed"
    set_status(app, a["id"], "done")
    with app.state.store.ro() as db:
        r = db.execute("SELECT * FROM experiments WHERE id=?", (b["id"],)).fetchone()
        assert "pay twice" not in (app.state.autopilot.blocks(db, lab_r, r) or "")


def test_a_second_launcher_on_mostly_the_same_files_under_another_task_is_a_twin(lab, monkeypatch):
    """Dec 13, MiMo: the same agent proposed a second paid rerun of the same 120 calls under another task, through another
    launcher, reading 3 of the first run's 5 files. Sharing most input files is the same work; sharing a guide is not."""
    c, app, kobby, x, n = setup(lab, monkeypatch)
    other = c.post(f"/labs/{x['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Older rerun task"}).json()["task"]["id"]
    ids = []
    for name in ("script.py", "jobs.csv", "guide.csv", "lock.json", "approval.json", "pack.json", "notes.md"):
        art = c.post("/artifacts", params={"name": name, "mime": "text/plain"}, content=name.encode(), headers=H(kobby)).json()["id"]
        ids.append(c.post(f"/labs/{x['id']}/files", headers=H(kobby), json={"artifact": art}).json()["id"])
    script, jobs, guide, lock, approval, pack, notes = ids
    first = propose(app, x, title="MiMo 120 missing calls: live rerun", task=n, inputs=[script, jobs, guide, lock, approval])
    set_status(app, first["id"], "running")
    why = refused(app, x, title="MiMo: paid rerun of the 120 missing calls", task=other, code=GEMINI + "# another launcher\n",
                  inputs=[script, jobs, guide, pack, notes])
    assert why and first["id"] in why and f"(task {n})" in why
    # a different test that only reads the same guide goes ahead
    assert propose(app, x, title="Another test", task=other, code=GEMINI + "# different\n", inputs=[guide, pack, notes])["id"]
