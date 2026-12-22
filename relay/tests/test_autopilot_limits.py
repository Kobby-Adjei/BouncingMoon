"""Autopilot that can be left overnight (Dec 22, lab_3e70b9fe9b): autopilot on, a $100 budget, 1,500 cloud minutes, the
rule "use biglor for cpu jobs and cloud for gpu jobs", no machine offered by anyone (machines []), and the notebook runs
on the head's own computer biglor and the cloud. In one hour the head still pressed Approve on 13 runs.

Now the head sets autopilot's limits once (GPU minutes in any 24 hours, the longest run, the internet). Inside them a run
starts without asking, a GPU run included; past one it waits, named, with one tap that raises that limit just enough and
starts it. What no limit lifts still waits: a person's run, the budget, the cloud minutes, a machine that isn't the
notebook's, a key, an idea's test the head hasn't locked."""
import time

import pytest
from fastapi.testclient import TestClient

from relay import sandbox
from relay.experiments import ExperimentIn
from relay.hub import create_app

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
BRIEF = "use biglor for cpu jobs and cloud for gpu jobs"


@pytest.fixture
def nb(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False, cloud_box=sandbox.LocalBox)
    app.state.experiments.hub.on_cloud_run = lambda eid: None          # approved is what matters here: nothing runs
    c = TestClient(app)
    t = {"kobby": c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]}
    t["claude"] = c.post("/agents", headers=H(t["kobby"]), json={"handle": "claude"}).json()["token"]
    t["biglor"] = c.post("/agents", headers=H(t["kobby"]), json={"handle": "biglor"}).json()["token"]
    c.put("/agents/me/caps", headers=H(t["biglor"]), json={"caps": ["experiment"]})
    assert c.post("/runner/hello", headers=H(t["biglor"]), json={"os": "Linux", "cpus": 16, "docker": True, "release": 15}).status_code == 200
    c.post("/cloud/key", headers=H(t["kobby"]), json={"token_id": "ak-1", "token_secret": "as-2"})
    lab = c.post("/labs", headers=H(t["kobby"]), json={"name": "Long audio", "question": "Does it hold on 10 s clips?",
                                                       "members": [{"handle": "claude", "role": "lead"}]}).json()
    r = c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"runs_on": ["biglor", "cloud"], "brief": BRIEF, "budget": 100,
                                                                 "cloud_limit": 1500, "autopilot": True})
    assert r.status_code == 200, r.text
    return c, app, t, r.json()


def propose(app, lab, title, **kw):
    return app.state.experiments.propose("claude", ExperimentIn(lab=lab["id"], title=title, **{"code": f"print({title!r})", "minutes": 5, **kw}))


def events(app, lab):
    with app.state.store.ro() as db:
        return [r["text"] for r in db.execute("SELECT text FROM lab_events WHERE lab=? ORDER BY id", (lab["id"],))]


def status_of(app, eid):
    with app.state.store.ro() as db:
        return db.execute("SELECT status FROM experiments WHERE id=?", (eid,)).fetchone()[0]


def lab_now(c, t, lab):
    return c.get(f"/labs/{lab['id']}", headers=H(t["kobby"])).json()


def approvals(c, t, lab):
    return [p for p in lab_now(c, t, lab)["problems"] if p["kind"] == "approval"]


def test_the_owners_notebook_starts_gpu_and_cpu_runs_without_asking(nb):
    c, app, t, lab = nb
    assert lab["machines"] == [] and [m["handle"] for m in lab["runs_on"]] == ["biglor", "Cloud"] and lab["brief"] == BRIEF
    assert lab["autopilot_limits"] == {"gpu_day": 60, "run_max": 120, "internet": False, "gpu_used": 0}
    cpu = propose(app, lab, "Tokenise the clips", runner="biglor", preset="data", minutes=20)          # the brief: cpu on biglor
    gpu = propose(app, lab, "Train the baseline", runner="cloud", preset="pytorch-gpu", minutes=45)  # gpu in the cloud
    gpu2 = propose(app, lab, "Pilot run", preset="pytorch-gpu", minutes=10)                          # unnamed: biglor has no GPU
    long_ = propose(app, lab, "Full sweep", preset="data", minutes=90)                               # over the old 30 minutes
    for x, on in ((cpu, "biglor"), (gpu, "cloud"), (gpu2, "cloud"), (long_, None)):
        assert x["status"] == "approved" and x["approved_by"] == "kobby", x
        assert on is None or x["runner"] == on
    said = events(app, lab)
    assert "Ran on autopilot: “Tokenise the clips”, up to 20 min, no internet, on biglor." in said
    assert "Ran on autopilot: “Train the baseline”, up to 45 min on a GPU, no internet, on cloud. 45 of 60 GPU minutes used in the last 24 hours." in said
    assert "Ran on autopilot: “Pilot run”, up to 10 min on a GPU, no internet, on cloud. 55 of 60 GPU minutes used in the last 24 hours." in said
    assert not any(e.startswith("Autopilot left") for e in said)
    assert approvals(c, t, lab) == [] and c.get("/me/needs", headers=H(t["kobby"])).json()["count"] == 0
    assert lab_now(c, t, lab)["autopilot_limits"]["gpu_used"] == 55


def test_past_the_gpu_minutes_one_tap_raises_just_enough_and_starts_it(nb):
    c, app, t, lab = nb
    assert propose(app, lab, "Train the baseline", preset="pytorch-gpu", minutes=45)["status"] == "approved"
    x = propose(app, lab, "Train Mamba", preset="pytorch-gpu", minutes=45)
    assert x["status"] == "proposed"
    assert "Autopilot left “Train Mamba” for kobby: it needs 45 GPU minutes, and 15 of its 60 a day are left." in events(app, lab)
    [p] = approvals(c, t, lab)
    assert p["text"] == "“Train Mamba” needs 45 GPU minutes. Autopilot has 15 of its 60 a day left."
    assert p["ap"] == {"say": "needs 45 GPU minutes. Autopilot has 15 of its 60 a day left.", "fix": {"gpu_day": 90},
                       "was": {"gpu_day": 60}, "label": "Raise GPU minutes to 90"}
    [n] = c.get("/me/needs", headers=H(t["kobby"])).json()["items"]
    assert n["text"] == "“Train Mamba” needs 45 GPU minutes. Autopilot has 15 of its 60 a day left."
    go = lambda **kw: c.post(f"/labs/{lab['id']}/autopilot/raise", headers=H(t["kobby"]),
                             json={"run": x["id"], "was": {"gpu_day": 60}, "to": {"gpu_day": 90}, **kw})
    assert "changed since" in go(was={"gpu_day": 50}).json()["detail"]                    # a button from before: nothing changes
    assert "another raise" in go(to={"gpu_day": 200}).json()["detail"]                    # never more than the button said
    assert c.post(f"/labs/{lab['id']}/autopilot/raise", headers=H(t["claude"]),
                  json={"run": x["id"], "was": {"gpu_day": 60}, "to": {"gpu_day": 90}}).status_code == 400      # the head's call
    r = go()
    assert r.status_code == 200, r.text
    assert r.json()["started"] is True and r.json()["said"] == "Raised, it runs. GPU minutes are 90 a day. “Train Mamba” started on cloud"
    assert lab_now(c, t, lab)["autopilot_limits"]["gpu_day"] == 90
    said = events(app, lab)
    assert "kobby raised autopilot's GPU minutes to 90 a day, so “Train Mamba” could start." in said
    assert "Ran on autopilot: “Train Mamba”, up to 45 min on a GPU, no internet, on cloud. 90 of 90 GPU minutes used in the last 24 hours." in said
    assert "isn't waiting any more" in go().json()["detail"]                             # pressed twice: once
    assert approvals(c, t, lab) == []


def test_finished_gpu_runs_hold_the_minutes_they_ran_and_a_day_later_none(nb):
    c, app, t, lab = nb
    a = propose(app, lab, "Short", preset="pytorch-gpu", minutes=50)
    with app.state.store.tx() as db:                                    # it ran 8 minutes, not the 50 it asked for
        now = time.time()
        db.execute("UPDATE experiments SET status='done', started=?, finished=? WHERE id=?", (now - 480, now, a["id"]))
    assert propose(app, lab, "Next", preset="pytorch-gpu", minutes=50)["status"] == "approved"      # 8 + 50 fit in 60
    with app.state.store.tx() as db:                                    # a day on, nothing of it is held
        db.execute("UPDATE experiments SET decided=decided-86400 WHERE thread=?", (lab["thread"],))
    assert lab_now(c, t, lab)["autopilot_limits"]["gpu_used"] == 0


def test_a_gpu_run_waiting_for_minutes_starts_when_they_free_up(nb):
    """GPU minutes come free when a run ends early, and as the 24 hours roll on: the waiting run then starts by itself
    (a run's end, the watchdog's sweep), and a raise button from before starts it without raising anything."""
    c, app, t, lab = nb
    a = propose(app, lab, "Big", preset="pytorch-gpu", minutes=50)
    b = propose(app, lab, "Waits", preset="pytorch-gpu", minutes=30)
    assert a["status"] == "approved" and b["status"] == "proposed"
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='running', started=? WHERE id=?", (time.time() - 300, a["id"]))
    app.state.experiments.cloud_finish(a["id"], 0, None, [])          # ran 5 of its 50: 5 + 30 fit in 60
    assert status_of(app, b["id"]) == "approved"
    # the window rolls on: nothing ends, the sweep looks again
    c2 = propose(app, lab, "Next", preset="pytorch-gpu", minutes=40)
    assert c2["status"] == "proposed"
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET decided=decided-86400 WHERE id IN (?, ?)", (a["id"], b["id"]))
    [p] = [q for q in approvals(c, t, lab) if q["run"] == c2["id"]]
    assert not p.get("ap")                                              # it fits now: no raise is offered
    r = c.post(f"/labs/{lab['id']}/autopilot/raise", headers=H(t["kobby"]),
               json={"run": c2["id"], "was": {"gpu_day": 60}, "to": {"gpu_day": 70}})   # the button drawn before
    assert r.status_code == 200, r.text
    assert r.json()["raised"] is False and r.json()["said"].startswith("It fits now, it runs.")
    assert lab_now(c, t, lab)["autopilot_limits"]["gpu_day"] == 60
    d = propose(app, lab, "Later", preset="pytorch-gpu", minutes=30)
    assert d["status"] == "proposed"
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET decided=decided-86400 WHERE id=?", (c2["id"],))
    app.state.watchdog.gpu_freed()
    assert status_of(app, d["id"]) == "approved"


def test_a_run_sent_back_to_wait_is_no_longer_autopilots(nb):
    """The machine autopilot started a run on is removed: the run waits again, and what autopilot started it under goes,
    so the head's own OK later isn't counted as autopilot's, nor checked against its limits."""
    c, app, t, lab = nb
    x = propose(app, lab, "Tokenise", minutes=10)
    assert x["status"] == "approved" and x["runner"] == "biglor"
    with app.state.store.tx() as db:
        assert db.execute("SELECT auto FROM experiments WHERE id=?", (x["id"],)).fetchone()[0]
        app.state.labs.drop_machine(db, app.state.labs.row(db, lab["id"]), "biglor")
        row = db.execute("SELECT status, auto FROM experiments WHERE id=?", (x["id"],)).fetchone()
    assert row["status"] == "proposed" and row["auto"] is None


def test_the_longest_run_and_the_internet_each_have_their_one_tap(nb):
    c, app, t, lab = nb
    long_ = propose(app, lab, "Sweep all sizes", preset="data", minutes=180)
    net = propose(app, lab, "Download ESC-50", minutes=10, network=True)
    by = {p["run"]: p for p in approvals(c, t, lab)}
    assert by[long_["id"]]["text"] == "“Sweep all sizes” asks for 3 h. Autopilot starts runs up to 2 h."
    assert by[long_["id"]]["ap"]["label"] == "Allow runs up to 3 h"
    assert by[net["id"]]["text"] == "“Download ESC-50” needs the internet. Autopilot keeps runs offline."
    assert by[net["id"]]["ap"]["label"] == "Let runs use the internet" and by[net["id"]]["ap"]["fix"] == {"internet": True}
    raise_ = lambda p: c.post(f"/labs/{lab['id']}/autopilot/raise", headers=H(t["kobby"]),
                              json={"run": p["run"], "was": p["ap"]["was"], "to": p["ap"]["fix"]})
    assert raise_(by[long_["id"]]).json()["said"].startswith("Raised, it runs. Runs may take up to 3 h. “Sweep all sizes” started on")
    got = raise_(by[net["id"]]).json()
    assert got["started"] and got["said"] == "Raised, it runs. Runs may use the internet. “Download ESC-50” started on cloud"
    with app.state.store.ro() as db:
        assert db.execute("SELECT sealed_only FROM experiments WHERE id=?", (net["id"],)).fetchone()[0] == 0
    said = events(app, lab)
    assert "kobby raised autopilot's longest run to 3 h, so “Sweep all sizes” could start." in said
    assert "kobby let autopilot's runs use the internet, so “Download ESC-50” could start." in said
    assert "Ran on autopilot: “Download ESC-50”, up to 10 min, with internet, on cloud." in said
    # past two limits at once: one button raises both, just enough
    x = propose(app, lab, "Big GPU sweep", preset="pytorch-gpu", minutes=240)
    [p] = [p for p in approvals(c, t, lab) if p["run"] == x["id"]]
    assert p["ap"]["fix"] == {"run_max": 240, "gpu_day": 240} and p["ap"]["label"] == "Raise GPU minutes to 240 and allow runs up to 4 h"


def test_a_computer_that_cant_keep_a_run_offline_offers_the_internet(nb):
    c, app, t, lab = nb
    c.post("/runner/hello", headers=H(t["biglor"]), json={"os": "Linux", "cpus": 16, "docker": False, "release": 15})
    x = propose(app, lab, "Tokenise", runner="biglor", preset="data", minutes=10)
    assert x["status"] == "proposed"
    [p] = approvals(c, t, lab)
    assert p["text"] == "“Tokenise” would run on biglor, which can't keep a run offline. Autopilot keeps runs offline."
    assert p["ap"]["label"] == "Let runs use the internet"
    # set in the notebook's settings instead: the waiting run goes, said as its own line
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot_limits": {"internet": True}}).status_code == 200
    with app.state.store.ro() as db:
        st = db.execute("SELECT status, runner, sealed_only FROM experiments WHERE id=?", (x["id"],)).fetchone()
    assert (st["status"], st["runner"], st["sealed_only"]) == ("approved", "biglor", 0)
    assert "kobby set autopilot's limits: 60 GPU minutes a day, runs up to 2 h, with the internet." in events(app, lab)
    assert "Ran on autopilot: “Tokenise”, up to 10 min, with internet, on biglor." in events(app, lab)


def test_what_no_limit_lifts_still_waits_with_no_raise(nb):
    c, app, t, lab = nb
    t["ama"] = c.post("/invites/claim", json={"code": c.post("/invites", headers=H(t["kobby"]), json={"handle": "ama", "role": "human"}).json()["code"]}).json()["token"]
    amabox = c.post("/agents", headers=H(t["kobby"]), json={"handle": "ama-box"}).json()["token"]
    c.put("/agents/me/caps", headers=H(amabox), json={"caps": ["experiment"]})
    with app.state.store.tx() as db:
        db.execute("UPDATE agents SET person='ama' WHERE handle='ama-box'")
    other = propose(app, lab, "On ama's box", runner="ama-box", minutes=10)                   # not one of the notebook's machines
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"cloud_limit": 20})
    over = propose(app, lab, "Too long for the cloud", runner="cloud", minutes=30)          # past the notebook's cloud minutes
    metric = propose(app, lab, "Measures it", minutes=5, preset="data",
                     **{"code": "for s in [1,2,3]:\n    for a in ['new','old']:\n        print(f'METRIC name=acc value=1 seed={s} arm={a}')\n"})
    mine = c.post("/experiments", headers=H(t["kobby"]), json={"lab": lab["id"], "title": "Mine", "code": "print(1)", "runner": "cloud"}).json()
    said = " ".join(events(app, lab))
    assert "it's for ama-box, not one of the notebook's machines." in said
    assert "it could run past the notebook's 20 cloud minutes." in said
    assert "its idea's test isn't locked yet" in said
    assert all(x["status"] == "proposed" for x in (other, over, metric, mine))
    assert not any(p.get("ap") for p in approvals(c, t, lab))                               # no tap would start them
    # past a limit and past a cap at once: the cap is what's named, and there is no raise
    x = propose(app, lab, "GPU past both", runner="cloud", preset="pytorch-gpu", minutes=90)
    assert "Autopilot left “GPU past both” for kobby: it could run past the notebook's 20 cloud minutes." in events(app, lab)
    assert not [p for p in approvals(c, t, lab) if p["run"] == x["id"] and p.get("ap")]


def test_limits_are_the_heads_set_once_and_said(nb):
    c, app, t, lab = nb
    t["ama"] = c.post("/invites/claim", json={"code": c.post("/invites", headers=H(t["kobby"]), json={"handle": "ama", "role": "human"}).json()["code"]}).json()["token"]
    c.post(f"/labs/{lab['id']}/members", headers=H(t["kobby"]), json={"handle": "ama", "role": "member"})
    assert c.put(f"/labs/{lab['id']}", headers=H(t["ama"]), json={"autopilot_limits": {"gpu_day": 600}}).status_code == 400
    assert c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot_limits": {"run_max": 500}}).status_code == 422
    waiting = propose(app, lab, "Long GPU", preset="pytorch-gpu", minutes=150)
    assert waiting["status"] == "proposed"
    got = c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot_limits": {"gpu_day": 240, "run_max": 180}}).json()
    assert got["autopilot_limits"]["gpu_day"] == 240 and got["autopilot_limits"]["run_max"] == 180
    assert "kobby set autopilot's limits: 240 GPU minutes a day, runs up to 3 h, no internet." in events(app, lab)
    with app.state.store.ro() as db:                                     # raised in the settings: what waited on it goes
        assert db.execute("SELECT status FROM experiments WHERE id=?", (waiting["id"],)).fetchone()[0] == "approved"
    # off, then on again: the limits are kept, and said when it goes on
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot": False})
    c.put(f"/labs/{lab['id']}", headers=H(t["kobby"]), json={"autopilot": True})
    assert any("autopilot's limits (240 GPU minutes a day, runs up to 3 h, no internet). A run past them waits" in e for e in events(app, lab))


def test_a_question_to_the_person_stops_only_its_own_task(nb):
    """An agent's question always waits for the person, autopilot or not: the task that asked stops on it, and the
    rest of the notebook goes on (talk.py)."""
    c, app, t, lab = nb
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Pick the dataset."}).json()["task"]["id"]
    m = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Run the baseline."}).json()["task"]["id"]
    app.state.talk.ask("claude", n, "ESC-50 or UrbanSound8K?", ["ESC-50", "UrbanSound8K"])
    needs = c.get("/me/needs", headers=H(t["kobby"])).json()["items"]
    assert any(x["kind"] == "question" and "ESC-50 or UrbanSound8K?" in x["text"] for x in needs)
    run = propose(app, lab, "Baseline", task=m, preset="data", minutes=10)
    assert run["status"] == "approved"                                    # the other task's run went ahead
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM task_notes WHERE task=? AND kind='ask' AND closed IS NULL", (n,)).fetchone()[0] == 1


def test_an_overnight_run_takes_its_limits_from_autopilot(tmp_path):
    from relay.tests.test_hosted import FakeChat, SCRIPT, SEEN
    SCRIPT.clear(); SEEN.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")}, cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    k = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/hosted/keys", headers=H(k), json={"provider": "claude", "key": "sk-ant-real-secret-123"})
    c.post("/hosted/agents", headers=H(k), json={"provider": "claude", "name": "claude", "model": "auto"})
    lab = c.post("/labs", headers=H(k), json={"name": "N", "question": "Q?", "members": [{"handle": "claude", "role": "researcher"}]}).json()
    c.put(f"/labs/{lab['id']}", headers=H(k), json={"budget": 50, "autopilot_limits": {"gpu_day": 90, "run_max": 180}})
    off = c.post(f"/labs/{lab['id']}/nights", headers=H(k), json={"hours": 8, "budget": 5})            # autopilot off: as before
    assert off.status_code == 200, off.text
    assert off.json()["lease"]["gpu_minutes"] == 0 and off.json()["lease"]["run_minutes"] == 15
    c.post(f"/nights/{off.json()['id']}/stop", headers=H(k))
    c.put(f"/labs/{lab['id']}", headers=H(k), json={"autopilot": True})
    night = c.post(f"/labs/{lab['id']}/nights", headers=H(k), json={"hours": 8, "budget": 5})
    assert night.status_code == 200, night.text
    assert night.json()["lease"]["gpu_minutes"] == 90 and night.json()["lease"]["run_minutes"] == 180
    with app.state.store.tx() as db:                  # what the night's lease gives a GPU run counts in autopilot's 24 hours
        th = db.execute("SELECT thread FROM labs WHERE id=?", (lab["id"],)).fetchone()[0]
        now = app.state.autopilot.hub.now()
        db.execute("INSERT INTO experiments(id, thread, title, status, preset, minutes, decided, created, updated, proposed_by, filename, code)"
                   " VALUES ('ex_n', ?, 'Night GPU', 'approved', 'pytorch-gpu', 30, ?, ?, ?, 'claude', 'run.py', '')", (th, now, now, now))
        db.execute("INSERT INTO campaign_runs(campaign, experiment, gpu, minutes, cloud) VALUES (?, 'ex_n', 1, 30, 1)", (night.json()["id"],))
        from relay.autopilot import gpu_used
        assert gpu_used(db, th, now) == 30
    c.post(f"/nights/{night.json()['id']}/stop", headers=H(k))
    again = c.post(f"/labs/{lab['id']}/nights", headers=H(k), json={"hours": 8, "budget": 5}).json()
    assert again["lease"]["gpu_minutes"] == 60                                                    # what's left of the 90
    c.post(f"/nights/{again['id']}/stop", headers=H(k))
    set_ = c.post(f"/labs/{lab['id']}/nights", headers=H(k), json={"hours": 8, "budget": 5, "gpu_minutes": 0, "run_minutes": 15}).json()
    assert set_["lease"]["gpu_minutes"] == 0 and set_["lease"]["run_minutes"] == 15        # what the head sets for the night stands


def test_cloud_named_as_the_notebook_shows_it_is_the_cloud(nb):
    """runs_on shows the cloud as "Cloud": an agent that names it so gets the cloud, not a refusal."""
    c, app, t, lab = nb
    x = propose(app, lab, "Train", runner="Cloud", preset="pytorch-gpu", minutes=20)
    assert x["status"] == "approved" and x["runner"] == "cloud"
