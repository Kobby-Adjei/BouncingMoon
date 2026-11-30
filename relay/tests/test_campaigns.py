"""Overnight runs are a system, not a prompt: the hub runs the rounds, gives every supported finding to a rival, stops
by a fixed rule, approves only the runs the head's lease covers, refuses reworded dead ends, and counts the morning
report from the record. The test plays every agent; nothing runs by itself."""
import re

import pytest

from relay.experiments import ExperimentIn
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, hyp, opened  # noqa: F401  (board is a fixture)


def night(c, kobby, labx, **kw):
    r = c.post(f"/labs/{labx['id']}/nights", headers=H(kobby), json={"budget": 4, "rounds": 2, "per_round": 2, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def open_tasks(app, lab_id, owner=None):
    with app.state.store.ro() as cx:
        q = "SELECT * FROM lab_tasks WHERE lab=? AND status IN ('waiting','working')" + (" AND owner=?" if owner else "") + " ORDER BY id"
        return cx.execute(q, (lab_id, owner) if owner else (lab_id,)).fetchall()


def back(app, labx, n, finding, quote="improved long-document accuracy by 2.1 points"):
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, f"It {finding} it.", [], finding=finding, claims=[{"text": "what the source says", "evidence": ev, "quote": quote}])


def test_a_night_runs_rounds_rivals_and_stops_by_rule(board):
    c, app, kobby, labx = board
    lid, nights = labx["id"], app.state.nights
    a = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    b = hyp(c, kobby, labx, "Short-first ordering hurts at 7B")
    k = night(c, kobby, labx)
    assert k["round"] == 1 and k["tested"] == 2 and k["status"] == "running"
    tests = {t["hypothesis"]: t["id"] for t in open_tasks(app, lid, "claude")}
    assert set(tests) == {a["id"], b["id"]}                                        # the hub gave each one a test
    back(app, labx, tests[a["id"]], "supports")
    back(app, labx, tests[b["id"]], "refutes", "short-first ordering improved long-document accuracy")
    nights.tick()
    rival = [t for t in open_tasks(app, lid, "gpt") if t["checks"] == tests[a["id"]]]
    assert rival and "Try to break" in rival[0]["what"]                            # a rival from another company, every time
    opened(app, labx, "gpt", rival[0]["id"])
    app.state.tasks.finish("gpt", rival[0]["id"], "Opened it: it holds.", [], "holds")
    nights.tick()                                                                  # round 1 settled: round 2 needs new hypotheses
    k = c.get(f"/nights/{k['id']}", headers=H(kobby)).json()
    assert k["round"] == 2 and k["proposing"] and k["counts"]["survived"] == 1 and k["counts"]["falsified"] == 1
    prop = [t for t in open_tasks(app, lid, "claude") if "Propose hypotheses for round 2" in t["what"]][0]
    assert "Short-first ordering hurts at 7B" in prop["brief"]                     # the dead end is handed to the proposer
    lab_row = {"id": lid, "thread": labx["thread"], "head": "kobby"}
    with pytest.raises(Exception, match="too close to"):                           # a reworded dead end is refused
        app.state.hosted.call("claude", lab_row, "propose_hypothesis", {"text": "Short-first ordering hurts at the 7B scale"}, prop["id"])
    app.state.hosted.call("claude", lab_row, "propose_hypothesis", {"text": "Mixing lengths beats both orders at 1B"}, prop["id"])
    app.state.tasks.finish("claude", prop["id"], "Proposed one.", [])
    nights.tick()
    t3 = [t for t in open_tasks(app, lid, "claude") if t["what"].startswith("Test: Mixing lengths")][0]
    app.state.tasks.finish("claude", t3["id"], "Can't tell.", [], finding="inconclusive")
    nights.tick()
    k = c.get(f"/nights/{k['id']}", headers=H(kobby)).json()
    assert k["status"] == "done" and k["stop_reason"] == "It ran every round you allowed."
    r = k["report"]
    assert r["tested"] == 3 and r["counts"]["survived"] == 1 and r["counts"]["falsified"] == 1 and r["counts"]["inconclusive"] == 1
    assert r["survivors"][0]["id"] == a["id"] and r["survivors"][0]["gates"]["rival"]["state"] == "pass"
    msgs = c.get(f"/messages?thread={labx['thread']}&limit=80", headers=H(kobby)).json()
    end = [m for m in msgs if m["text"].startswith("Overnight run ended: 3 tested · 1 survived · 1 falsified · 1 inconclusive")]
    assert end and "kobby" in end[0]["mentions"]                                   # told, because something survived


def test_a_survivor_that_would_change_the_labs_mind_ends_the_night(board):
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents", bar=True)
    hyp(c, kobby, labx, "Something else entirely about tokenizers")
    k = night(c, kobby, labx, rounds=4)
    n = next(t["id"] for t in open_tasks(app, labx["id"], "claude") if t["hypothesis"] == h["id"])
    back(app, labx, n, "supports")
    app.state.nights.tick()
    rival = next(t for t in open_tasks(app, labx["id"], "gpt") if t["checks"] == n)
    opened(app, labx, "gpt", rival["id"])
    app.state.tasks.finish("gpt", rival["id"], "Holds.", [], "holds")
    other = next(t["id"] for t in open_tasks(app, labx["id"], "claude"))
    app.state.tasks.finish("claude", other, "Unclear.", [], finding="inconclusive")
    app.state.nights.tick()
    k = c.get(f"/nights/{k['id']}", headers=H(kobby)).json()
    assert k["status"] == "done" and k["stop_reason"] == "A hypothesis that would change your mind survived." and k["round"] == 1


def test_the_lease_approves_only_what_it_covers(board):
    c, app, kobby, labx = board
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    hyp(c, kobby, labx, "Short-first helps at 1B")
    night(c, kobby, labx, run_minutes=15, cloud_minutes=60)
    n = open_tasks(app, labx["id"], "claude")[0]["id"]
    ex = app.state.experiments
    short = ex.propose("claude", ExperimentIn(thread=labx["thread"], title="Seeds", code="print(1)", minutes=10, task=n))
    long_ = ex.propose("claude", ExperimentIn(thread=labx["thread"], title="Sweep", code="print(1)", minutes=90, task=n))
    online = ex.propose("claude", ExperimentIn(thread=labx["thread"], title="Download", code="print(1)", minutes=5, task=n, network=True))
    assert short["status"] in ("approved", "running", "done") and short["approved_by"] == "kobby"      # under the lease
    assert long_["status"] == "proposed" and online["status"] == "proposed"                            # these wait for the head
    msgs = " ".join(m["text"] for m in c.get(f"/messages?thread={labx['thread']}&limit=80", headers=H(kobby)).json())
    assert "Approved under tonight's limits: “Seeds”" in msgs and "tonight's runs get up to 15" in msgs and "needs the internet" in msgs


def test_only_the_head_starts_a_night_and_it_stops_at_the_budget(board):
    c, app, kobby, labx = board
    gpt = c.post("/agents", headers=H(kobby), json={"handle": "outsider"}).json()["token"]
    assert c.post(f"/labs/{labx['id']}/nights", headers=H(gpt), json={}).status_code == 400
    over = c.post(f"/labs/{labx['id']}/nights", headers=H(kobby), json={"budget": 50})
    assert over.status_code == 400 and "Raise the lab's limit" in over.json()["detail"]
    hyp(c, kobby, labx, "Short-first helps at 1B")
    k = night(c, kobby, labx, budget=1)
    assert c.post(f"/labs/{labx['id']}/nights", headers=H(kobby), json={}).status_code == 400            # one at a time
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET cost=1.5 WHERE lab=?", (labx["id"],))
    app.state.nights.tick()
    k = c.get(f"/nights/{k['id']}", headers=H(kobby)).json()
    assert k["status"] == "done" and k["stop_reason"] == "It used the night's AI budget."
    assert not [t for t in open_tasks(app, labx["id"]) if t["purpose"] == "night"]                        # its open work taken back
    assert "kobby" not in [m for x in c.get(f"/messages?thread={labx['thread']}&limit=80", headers=H(kobby)).json()
                           if x["text"].startswith("Overnight run ended") for m in x["mentions"]]           # nothing survived: no ping
