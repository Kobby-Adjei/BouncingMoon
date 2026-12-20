"""Overnight runs are a system, not a prompt: the hub runs the rounds, gives every supported finding to a rival, stops
by a fixed rule, approves only the runs the head's lease covers, refuses reworded dead ends, and counts the morning
report from the record. The test plays every agent; nothing runs by itself."""
import re

import pytest

from relay.experiments import ExperimentError, ExperimentIn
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
    acts = c.get(f"/labs/{labx['id']}/events", headers=H(kobby)).json()["events"]
    end = [e for e in acts if e["text"].startswith("Overnight run ended: 3 tested · 1 survived · 1 falsified · 1 inconclusive")]
    assert end and end[0]["kind"] == "night" and end[0]["ref"] == k["id"]        # the night's summary, in the lab's activity
    moves = {(e["ref"], e["now"]) for e in acts if e["kind"] == "hypothesis"}
    assert (a["id"], "survived") in moves                                         # and every verdict it reached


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
    msgs = " ".join(e["text"] for e in c.get(f"/labs/{labx['id']}/events", headers=H(kobby)).json()["events"])
    assert "Ran on autopilot, inside tonight's limits: “Seeds”" in msgs and "tonight's runs get up to 15" in msgs and "needs the internet" in msgs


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
    assert [e for e in c.get(f"/labs/{labx['id']}/events", headers=H(kobby)).json()["events"]
            if e["text"].startswith("Overnight run ended: 0 tested · 0 survived")]                       # how it ended, kept


def test_the_lease_covers_only_tonights_work_and_reserves_its_minutes(board):
    c, app, kobby, labx = board
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    hyp(c, kobby, labx, "Short-first helps at 1B")
    k = night(c, kobby, labx, run_minutes=15, cloud_minutes=60, gpu_minutes=10)
    n = open_tasks(app, labx["id"], "claude")[0]["id"]
    ex = app.state.experiments
    with app.state.store.tx() as cx:                                                # a task that isn't the night's
        other = app.state.tasks.give(cx, "kobby", labx["id"], "claude", "Something else.")["task"]["id"]
    off = ex.propose("claude", ExperimentIn(thread=labx["thread"], title="Off night", code="print(1)", minutes=5, task=other))
    assert off["status"] == "proposed"                                              # not tonight's work: waits for the head
    g1 = ex.propose("claude", ExperimentIn(thread=labx["thread"], title="GPU a", code="print(1)", minutes=6, task=n, preset="pytorch-gpu"))
    g2 = ex.propose("claude", ExperimentIn(thread=labx["thread"], title="GPU b", code="print(1)", minutes=6, task=n, preset="pytorch-gpu"))
    assert g1["approved_by"] == "kobby" and g2["status"] == "proposed"              # the first one's minutes were held
    c.post(f"/nights/{k['id']}/stop", headers=H(kobby))
    with app.state.store.ro() as cx:
        st = cx.execute("SELECT status, stop_requested FROM experiments WHERE id=?", (g1["id"],)).fetchone()
        t = cx.execute("SELECT status, stop_requested FROM lab_tasks WHERE id=?", (n,)).fetchone()
    assert st["status"] in ("declined", "done", "failed", "stopped") or st["stop_requested"] == 1   # not started: declined; running: told to stop
    assert t["status"] == "dropped" and t["stop_requested"] == 1
    with pytest.raises(ExperimentError, match="taken back"):                        # the night is over: nothing more under it
        ex.propose("claude", ExperimentIn(thread=labx["thread"], title="After", code="print(1)", minutes=5, task=n))


def test_spend_counts_every_task_and_a_finished_night_stays_as_it_ended(board):
    c, app, kobby, labx = board
    with app.state.store.tx() as cx:                                                # a task from before the night, still spending
        early = app.state.tasks.give(cx, "kobby", labx["id"], "claude", "Long job.")["task"]["id"]
        cx.execute("UPDATE lab_tasks SET cost=0.5 WHERE id=?", (early,))
    h = hyp(c, kobby, labx, "Short-first helps at 1B")
    k = night(c, kobby, labx, budget=1)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET cost=1.6 WHERE id=?", (early,))           # +$1.10 during the night
    app.state.nights.tick()
    k = c.get(f"/nights/{k['id']}", headers=H(kobby)).json()
    assert k["status"] == "done" and k["stop_reason"] == "It used the night's AI budget." and abs(k["spent"] - 1.1) < 1e-6
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "survived", "reason": "Head's call later."})
    again = c.get(f"/nights/{k['id']}", headers=H(kobby)).json()
    assert again["counts"] == k["counts"] and again["spent"] == k["spent"]           # the report doesn't drift with the lab


def test_a_heads_decision_settles_the_round_and_the_labs_own_checker_isnt_the_rival(board):
    c, app, kobby, labx = board
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-2"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude-2", "role": "fact-checker"})
    a = hyp(c, kobby, labx, "Short-first helps at 1B")
    b = hyp(c, kobby, labx, "Warmup explains the gain")
    k = night(c, kobby, labx, rounds=1)
    tests = {t["hypothesis"]: t["id"] for t in open_tasks(app, labx["id"], "claude")}
    back(app, labx, tests[a["id"]], "supports")
    with app.state.store.tx() as cx:                                                # the lab's own same-company checker gets there first
        app.state.tasks.give(cx, "kobby", labx["id"], "claude-2", "Check it.", tests[a["id"]])
    app.state.nights.tick()
    assert any(t["checks"] == tests[a["id"]] for t in open_tasks(app, labx["id"], "gpt"))   # the rival is still given
    with app.state.store.tx() as cx:                                                # its test asked kobby something, still open
        q = cx.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,blocking,ask_for) VALUES (?,?,?,?,?,?,?,?)",
                       (tests[b["id"]], labx["id"], "claude", "ask", "Which seed?", 1.0, 1, "kobby")).lastrowid
    c.post(f"/hypotheses/{b['id']}/decide", headers=H(kobby), json={"status": "falsified", "reason": "Known artifact."})
    with app.state.store.tx() as cx:
        assert app.state.nights._settled(cx, b["id"])                               # the head decided: settled, its test taken back
        r = cx.execute("SELECT closed, effect FROM task_notes WHERE id=?", (q,)).fetchone()
        assert r["closed"] and r["effect"]                                          # its question closed with why, never silently


def test_the_duplicate_check_reads_word_order():
    from relay.hypotheses import similar
    assert not similar("Treatment A improves accuracy more than treatment B", "Treatment B improves accuracy more than treatment A")
    assert similar("Short-first ordering hurts at 7B", "Short-first ordering hurts at the 7B scale")


def test_a_failed_check_is_a_verdict_and_the_round_settles(board):
    """A rival's 'fails' isn't asked again and again until morning: it's what the check said, and the round goes on."""
    c, app, kobby, labx = board
    lid, nights = labx["id"], app.state.nights
    a = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    b = hyp(c, kobby, labx, "Short-first ordering hurts at 7B")
    night(c, kobby, labx)
    t = [x for x in open_tasks(app, lid, "claude") if x["hypothesis"] == a["id"]][0]
    back(app, labx, t["id"], "supports")
    nights.tick()
    rival = [x for x in open_tasks(app, lid, "gpt") if x["checks"] == t["id"]][0]
    opened(app, labx, "gpt", rival["id"])
    app.state.tasks.finish("gpt", rival["id"], "The table says otherwise.", [], "fails")
    for _ in range(3):
        nights.tick()
    with app.state.store.ro() as cx:
        asked = cx.execute("SELECT COUNT(*) FROM lab_tasks WHERE checks=? AND kind='check'", (t["id"],)).fetchone()[0]
    assert asked == 1                                                                   # not asked again
