"""The gates against planted questions with known answers: nothing we know is false gets through, nothing true is missed,
and a hypothesis with no declared test can't pass on numbers that happen to beat noise in either direction."""
from relay import planted as P
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board  # noqa: F401  (board is a fixture)


def _cloud(c, app, kobby, labx):
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})


def test_with_declared_tests_nothing_planted_false_gets_through(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    r = P.run(app, c, kobby, labx, H)
    assert r["score"] == {"false_pass": 0, "planted_false": 34, "missed_true": 0, "planted_true": 4}, r
    assert r["wrong_way"] == ["fail"] * 3                                            # the baseline won: not a pass
    assert r["status"]["wrong_way"] == ["inconclusive"] * 3                           # nobody else has opened those runs yet
    assert r["imported_unrerun"]["code"] != "pass" and r["imported_unrerun"]["status"] == "untested"   # "verified" elsewhere


def test_with_a_rival_checker_nothing_planted_false_gets_through(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    r = P.run(app, c, kobby, labx, H, checker="gpt")
    assert r["score"] == {"false_pass": 0, "planted_false": 40, "missed_true": 0, "planted_true": 4}, r
    assert r["bar_true"] == ["pass"] and r["status"]["bar_true"] == ["survived"]          # one arm clears a fixed bar
    assert r["bar_spread"] == r["pretend_arm"] == r["bar_named_arm"] == ["fail"]
    assert r["status"]["true"] == ["survived"] * 3 and r["status"]["wrong_way"] == ["falsified"] * 3
    assert r["rival_elsewhere"] == ["waiting"] and r["status"]["rival_elsewhere"] == ["testing"]   # the wrong task was checked
    assert r["unchecked_run"] == r["unchecked_replication"] == r["runner_checks_itself"] == ["testing"]
    assert r["failed_run_check"] == ["inconclusive"]
    assert r["altered_quote"] == ([f"{k}=refused" for k, *_ in P.ALTERED]     # each change version 4's 90% match let through
                                  + [f"{k} by pointer=refused" for k, *_ in P.POINTED])    # and each in the claim's own words
    assert r["cited_seen_run"] == ["inconclusive"]          # the linked run lost; the winning runs it cited were seen first


def test_without_a_declared_test_nothing_passes_the_code_gate(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    r = P.run(app, c, kobby, labx, H, declare=False)
    assert "pass" not in r["true"] + r["wrong_way"] + r["noise"]                      # it waits for a test, never guesses a side
    assert set(r["true"]) == {"waiting"}


def test_a_test_is_declared_whole_and_before_the_numbers(board):
    c, app, kobby, labx = board
    half = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Half a test", "metric": "acc"})
    assert half.status_code == 400 and "all three" in half.text
    same = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Same arms", "metric": "acc", "arm": "a", "baseline": "a"})
    assert same.status_code == 400
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Declared later"}).json()
    ok = c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json={"metric": "acc", "arm": "new", "baseline": "base", "higher": False})
    assert ok.status_code == 200 and ok.json()["test"] == {"metric": "acc", "arm": "new", "baseline": "base", "higher": False, "seeds": 3, "predicted": None,
                                                           "bar": None, "words": "new beats base on acc"}
    assert c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json={"metric": "f1", "arm": "a", "baseline": "b", "higher": True}).status_code == 400


def test_lower_is_better_and_repeats_are_counted():
    rows = [{"arm": "new", "seed": s, "value": v} for s, v in ((1, 2.0), (2, 2.1), (3, 1.9))] + \
           [{"arm": "base", "seed": s, "value": v} for s, v in ((1, 3.0), (2, 3.1), (3, 2.9), (3, 2.95))]
    from relay.hypotheses import directed_test
    d = directed_test(rows, "new", "base", higher=False)
    assert d["beats_noise"] and not d["wrong_way"] and d["repeats"] == 1


def _declared(c, kobby, labx, text, **kw):
    body = {"text": text, "metric": "acc", "arm": "new", "baseline": "base", "higher": True, **kw}
    return c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json=body)


def test_a_direction_is_said_outright(board):
    c, app, kobby, labx = board
    r = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "No direction", "metric": "acc", "arm": "new", "baseline": "base"})
    assert r.status_code == 400 and "which way is better" in r.text


def test_retries_and_relabels_cant_replace_a_counted_seed(board):
    from relay.hypotheses import directed_test
    rows = [{"arm": "base", "seed": s, "value": v, "run": "code_run:1"} for s, v in ((0, 44.0), (1, 44.2), (2, 43.9))] + \
           [{"arm": "new", "seed": s, "value": v, "run": "code_run:1"} for s, v in ((0, 41.0), (1, 41.3), (2, 40.8))] + \
           [{"arm": "new", "seed": s, "value": 50.0, "run": "code_run:2"} for s in (0, 1, 2)]    # a later run "retries" the losers
    d = directed_test(rows, "new", "base", higher=True)
    assert d["wrong_way"] and not d["beats_noise"] and d["repeats"] == 3 and d["runs"] == ["code_run:1"]


def test_a_declared_test_must_run_before_it_passes(board):
    c, app, kobby, labx = board
    import re
    from relay.tests.test_hypotheses import give, opened
    h = _declared(c, kobby, labx, "Short-first ordering helps at 1B").json()
    n = give(app, labx["id"], "claude", "Find the paper.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, "A paper says so.", [], finding="supports",
                           claims=[{"text": "gain", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["evidence"]["state"] == "pass" and x["gates"]["code"]["state"] == "waiting" and x["status"] != "survived"


def test_a_test_cant_be_declared_once_work_has_started_but_can_be_restated(board):
    c, app, kobby, labx = board
    from relay.tests.test_hypotheses import give
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Warmup helps"}).json()
    n = give(app, labx["id"], "claude", "Try it.", hypothesis=h["id"])
    app.state.tasks.start("claude", n)
    late = c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json={"metric": "acc", "arm": "new", "baseline": "base", "higher": True})
    assert late.status_code == 400 and "started" in late.text
    again = _declared(c, kobby, labx, "Warmup helps")                                   # the same idea, with its test said first
    assert again.status_code == 200
    old = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert old["status"] == "inconclusive" and again.json()["id"] in old["reason"]


def test_numbers_from_before_the_declaration_dont_count(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Dropout helps").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    with app.state.store.tx() as cx:                    # numbers stamped before the test was said
        cx.execute("UPDATE hypotheses SET declared_at=? WHERE id=?", (app.state.store and 10**12, h["id"]))
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    import re
    ev = re.search(r"ev_[0-9a-f]{10}", app.state.cloud.run_code("claude", row, n, P._code([40.0, 40.4, 40.8], [42.0, 42.3, 42.5]))).group()
    app.state.cloud.close(n)
    app.state.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["test"]["arms"]["new"]["n"] == 0                        # every number predates the declaration
    assert x["gates"]["code"]["state"] == "fail" and x["gates"]["code"]["why"] == "declared_late"   # and the run came first


def _run(app, labx, n, base, new):
    import re
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    ev = re.search(r"ev_[0-9a-f]{10}", app.state.cloud.run_code("claude", row, n, P._code(base, new))).group()
    app.state.cloud.close(n)
    return ev


def _check(app, labx, n, who="gpt"):
    from relay.tests.test_hypotheses import give
    k = give(app, labx["id"], who, "Open the run and check it.", checks=n)
    with app.state.store.tx() as cx:
        for e in cx.execute("SELECT e.ref, e.text FROM claims cl JOIN evidence e ON e.id=cl.evidence WHERE cl.task=? AND cl.kind='run'", (n,)).fetchall():
            app.state.provenance.record(cx, labx["id"], k, who, "run", e["ref"], e["text"])
    app.state.tasks.finish(who, k, "Opened the run.", [], "holds")


def test_a_losing_run_cant_be_dropped_by_its_label(board):
    """A loss finished as 'inconclusive', then the same seeds run again and finished 'supports': the first values stand."""
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Larger batch helps").json()
    n1 = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev1 = _run(app, labx, n1, [55.0, 55.3, 54.8], [51.0, 51.2, 50.7])
    app.state.tasks.finish("claude", n1, "Unclear.", [], finding="inconclusive", claims=[{"text": "ran", "kind": "run", "evidence": ev1, "quote": "done"}])
    n2 = give(app, labx["id"], "claude", "Run it again.", hypothesis=h["id"])
    ev2 = _run(app, labx, n2, [50.0, 50.2, 49.8], [56.0, 56.3, 55.9])
    app.state.tasks.finish("claude", n2, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev2, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["state"] == "fail" and x["gates"]["code"]["why"] == "wrong_way" and x["gates"]["code"]["test"]["repeats"] == 6


def test_a_fixed_bar_holds_its_alpha_and_gains_power():
    """One arm against a fixed bar (one-sample t): pure noise passes about 1 in 100, a real effect more often with seeds."""
    sw = P.sweep_bar(draws=2000)
    real = [x["pass"] for x in sw if x["effect_sd"] == 2.0]
    assert real == sorted(real) and real[-1] > 0.9
    for x in sw:
        if x["effect_sd"] == 0.0:
            assert x["pass"] <= 0.02 and x["wrong_way"] <= 0.02, x


def test_more_seeds_never_lower_power():
    sw = P.sweep(draws=2000)
    real = [x["pass"] for x in sw if x["effect_sd"] == 2.0]
    assert real == sorted(real) and real[-1] > 0.9                                    # 3, 5, 10 seeds: power only rises
    for x in sw:
        if x["effect_sd"] == 0.0:                                                     # pure noise: about 1 in 100 each way
            assert x["pass"] <= 0.02 and x["wrong_way"] <= 0.02, x


def test_identical_seeds_dont_pass(board):
    from relay.hypotheses import directed_test
    rows = [{"arm": "base", "seed": i, "value": 40.0} for i in range(3)] + [{"arm": "new", "seed": i, "value": 40.5} for i in range(3)]
    d = directed_test(rows, "new", "base", True)
    assert d["flat"] and not d["beats_noise"] and not d["wrong_way"]
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Fixed seeds help").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev = _run(app, labx, n, [40.0, 40.0, 40.0], [40.5, 40.5, 40.5])
    app.state.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["why"] == "flat" and "seeds changed nothing" in x["gates"]["code"]["says"] and x["status"] != "survived"


def test_wrong_way_is_falsified_only_after_a_rival_check(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Label smoothing helps calibration").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev = _run(app, labx, n, [80.0, 80.4, 79.8], [76.0, 76.3, 75.9])
    app.state.tasks.finish("claude", n, "It hurt.", [], finding="refutes", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "inconclusive" and "Not called falsified" in x["reason"]  # unchecked: swapped labels look the same
    _check(app, labx, n)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "falsified" and "gpt opened the run and its check held" in x["reason"]
    again = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Label smoothing helps calibration a lot"})
    assert again.status_code == 400 and "falsified" in again.text                     # a dead end reworded is still one


def test_noise_plus_refutes_isnt_falsified(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Cosine schedule beats linear").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev = _run(app, labx, n, [40.0, 41.5, 40.2], [40.6, 41.0, 40.1])
    app.state.tasks.finish("claude", n, "No better.", [], finding="refutes", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    _check(app, labx, n)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "inconclusive" and x["gates"]["code"]["why"] == "noise"     # chance can't kill a hypothesis


def test_without_a_declared_test_runs_cant_falsify(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Bigger vocab helps"}).json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev = _run(app, labx, n, [55.0, 55.3, 54.8], [51.0, 51.2, 50.7])
    app.state.tasks.finish("claude", n, "It hurt.", [], finding="refutes", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "falsified"


def test_a_bar_hypothesis_needs_a_fresh_seed_replication(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Short-first helps at 1B", bar=True).json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev = _run(app, labx, n, [40.0, 40.4, 40.8], [42.0, 42.3, 42.5])
    app.state.tasks.finish("claude", n, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["state"] == "waiting" and x["gates"]["code"]["why"] == "replicate"
    import re
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    m = give(app, labx["id"], "claude", "Run it on fresh seeds.", hypothesis=h["id"])
    code = "\n".join([f"print('METRIC name=acc value={v} seed={i + 10} arm=base')" for i, v in enumerate([40.1, 40.5, 40.7])]
                     + [f"print('METRIC name=acc value={v} seed={i + 10} arm=new')" for i, v in enumerate([42.1, 42.2, 42.6])] + ["print('done')"])
    ev2 = re.search(r"ev_[0-9a-f]{10}", app.state.cloud.run_code("claude", row, m, code)).group()
    app.state.cloud.close(m)
    app.state.tasks.finish("claude", m, "Again.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev2, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["state"] == "pass"


# ---------------------------------------------------------------- the high-rigor review's cases
def _run_as(app, labx, who, n, code):
    import re
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    out = app.state.cloud.run_code(who, row, n, code)
    app.state.cloud.close(n)
    return re.search(r"ev_[0-9a-f]{10}", out).group(), int(re.search(r"code_run:(\d+)", out).group(1)) if "code_run:" in out else None


def _seeds(base, new, start=0):
    return "\n".join([f"print('METRIC name=acc value={v} seed={i + start} arm=base')" for i, v in enumerate(base)]
                     + [f"print('METRIC name=acc value={v} seed={i + start} arm=new')" for i, v in enumerate(new)] + ["print('done')"])


def _ref(app, ev):
    with app.state.store.ro() as cx:
        return cx.execute("SELECT ref FROM evidence WHERE id=?", (ev,)).fetchone()["ref"]


def test_a_check_that_carries_the_losing_numbers_still_counts(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Larger batch helps convergence").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    k = give(app, labx["id"], "gpt", "Run it yourself too.", checks=n, hypothesis=h["id"])
    _run_as(app, labx, "gpt", k, _seeds([55.0, 55.3, 54.8], [51.0, 51.2, 50.7]))            # the check's run loses, first
    ev, _ = _run_as(app, labx, "claude", n, _seeds([50.0, 50.2, 49.8], [56.0, 56.3, 55.9]))
    app.state.tasks.finish("claude", n, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["why"] == "wrong_way" and x["status"] != "survived"


def test_a_cited_run_counts_only_if_it_was_linked_before_it_ran(board):
    c, app, kobby, labx = board
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Warmup helps").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    with app.state.store.tx() as cx:                    # an experiment with no task, linked only by the citation: its numbers
        app.state.hypotheses.record_metrics(cx, labx["id"], None, "ex_seen", _seeds([58.0, 58.1, 57.9], [61.0, 61.2, 60.8]).replace("print('", "").replace("')", ""))
        ev = app.state.provenance.record(cx, labx["id"], n, "claude", "run", "ex_seen", "done")      # could have been seen first
    app.state.tasks.finish("claude", n, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["state"] != "pass" and x["gates"]["code"]["test"]["runs"] == []
    with app.state.store.ro() as cx:                    # remembered as cited (the rival gate and the receipt), with its task
        assert cx.execute("SELECT task FROM hypothesis_runs WHERE hypothesis=? AND run='ex_seen'", (h["id"],)).fetchone()["task"] == n
    # a run linked to it before it ran (link_run: no task) counts, and stays counted after its claim is replaced
    with app.state.store.tx() as cx:
        app.state.hypotheses.link_run(cx, "kobby", app.state.labs.row(cx, labx["id"]), h["id"], "ex_lost")
        app.state.hypotheses.record_metrics(cx, labx["id"], None, "ex_lost", _seeds([61.0, 61.2, 60.8], [58.0, 58.1, 57.9]).replace("print('", "").replace("')", ""))
        ev = app.state.provenance.record(cx, labx["id"], n, "claude", "run", "ex_lost", "done")
    app.state.tasks.back("kobby", n, "Redo it.")
    app.state.tasks.finish("claude", n, "Unclear.", [], finding="inconclusive", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["code"]["why"] == "wrong_way"
    app.state.tasks.back("kobby", n, "Redo it.")
    app.state.tasks.finish("claude", n, "Fine now.", [], finding="supports")               # the citation is gone from its claims
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["why"] == "wrong_way" and x["gates"]["code"]["test"]["runs"] == ["ex_lost"]


def test_nobody_confirms_a_loss_with_their_own_run(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Label smoothing helps calibration").json()
    a = give(app, labx["id"], "claude", "Run seed 0.", hypothesis=h["id"])
    ev_a, _ = _run_as(app, labx, "claude", a, _seeds([80.0], [76.0]))
    app.state.tasks.finish("claude", a, "One seed.", [], finding="inconclusive", claims=[{"text": "ran", "kind": "run", "evidence": ev_a, "quote": "done"}])
    b = give(app, labx["id"], "gpt", "Run seeds 1 and 2.", hypothesis=h["id"])
    ev_b, _ = _run_as(app, labx, "gpt", b, _seeds([80.4, 79.8], [76.3, 75.9], start=1))
    app.state.tasks.finish("gpt", b, "Two seeds.", [], finding="refutes", claims=[{"text": "ran", "kind": "run", "evidence": ev_b, "quote": "done"}])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["code"]["why"] == "wrong_way"
    k = give(app, labx["id"], "gpt", "Check task a.", checks=a)                              # gpt checks a, but opens its own run
    with app.state.store.tx() as cx:
        app.state.provenance.record(cx, labx["id"], k, "gpt", "run", _ref(app, ev_b), "done")
        app.state.provenance.record(cx, labx["id"], k, "gpt", "run", _ref(app, ev_a), "done")   # (a's run too, so the check can hold)
    app.state.tasks.finish("gpt", k, "Holds.", [], "holds")
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "falsified"   # gpt's own run is still unchecked
    j = give(app, labx["id"], "claude", "Check task b.", checks=b)                           # claude checks gpt's run: every run confirmed
    with app.state.store.tx() as cx:
        app.state.provenance.record(cx, labx["id"], j, "claude", "run", _ref(app, ev_b), "done")
    app.state.tasks.finish("claude", j, "Holds.", [], "holds")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "falsified"                                                     # each run opened by someone with no hand in it
    with app.state.store.tx() as cx:                                                      # without a's run opened, gpt's own doesn't count
        cx.execute("DELETE FROM evidence WHERE task=? AND ref=?", (k, _ref(app, ev_a)))
        cx.execute("UPDATE hypotheses SET status='testing', gates_version=0 WHERE id=?", (h["id"],))
        app.state.hypotheses.evaluate(cx, h["id"])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "falsified"


def test_only_an_outside_source_refutes_a_declared_test(board):
    c, app, kobby, labx = board
    from relay.tests.test_hypotheses import give, opened
    h = _declared(c, kobby, labx, "Short-first helps at 1B").json()
    n = give(app, labx["id"], "claude", "Look.", hypothesis=h["id"])
    with app.state.store.tx() as cx:                    # a file the lab wrote (a run's output saved as a file) isn't an outside source
        fev = app.state.provenance.record(cx, labx["id"], n, "claude", "file", "m_out", "Result: short-first did not help at 1B.")
    app.state.tasks.finish("claude", n, "It didn't help.", [], finding="refutes", claims=[{"text": "no", "evidence": fev, "quote": "short-first did not help at 1B"}])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "falsified"
    m = give(app, labx["id"], "claude", "Find the paper.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", m)
    app.state.tasks.finish("claude", m, "The paper.", [], finding="refutes", claims=[{"text": "it", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "falsified"   # a declared test: checked by a rival first
    k = give(app, labx["id"], "gpt", "Check it.", checks=m)
    opened(app, labx, "gpt", k)
    app.state.tasks.finish("gpt", k, "The paper says that.", [], "holds")
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "falsified"
    with app.state.store.tx() as cx:                    # the paper is retracted: its refutation no longer stands
        cx.execute("UPDATE evidence SET retracted=1 WHERE id=?", (ev,))
        app.state.hypotheses.evaluate(cx, h["id"])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "falsified"


def test_relabelled_seeds_replays_and_extra_looks_dont_pass():
    from relay.hypotheses import directed_test, replications
    one = [{"arm": "base", "seed": s, "value": v, "run": "r1"} for s, v in ((0, 40.0), (1, 40.4), (2, 40.8))] + \
          [{"arm": "new", "seed": s, "value": v, "run": "r1"} for s, v in ((0, 42.0), (1, 42.3), (2, 42.5))]
    replay = [dict(r, run="r2", seed=f" {r['seed']}.0 ") for r in one]                    # the same six numbers, seeds re-spelled
    d = directed_test(one + replay, "new", "base", True)
    assert d["repeats"] == 6 and len(d["rows"]) == 6 and replications(d) == 1
    fresh = [dict(r, run="r3", seed=r["seed"] + 10) for r in one]                        # the same numbers on new seeds: a replay
    assert replications(directed_test(one + fresh, "new", "base", True)) == 1
    noise = [{"arm": a, "seed": i, "value": v} for i, (a, v) in enumerate([("base", 40.0), ("base", 41.5), ("base", 40.2)])] + \
            [{"arm": "new", "seed": i, "value": v} for i, v in enumerate([40.6, 41.0, 40.1])]
    later = [{"arm": "base", "seed": i, "value": 40.0 + i * 0.01} for i in range(3, 20)] + [{"arm": "new", "seed": i, "value": 45.0 + i * 0.01} for i in range(3, 20)]
    d = directed_test(noise + later, "new", "base", True, 3)                              # planned 3: more seeds can't rescue it
    assert not d["beats_noise"] and d["extra"] == 34


def test_numbers_at_any_scale_get_the_same_verdict():
    from relay.hypotheses import welch
    a, b = [42.0, 42.3, 42.5], [40.0, 40.4, 40.8]
    base = welch(a, b)["p_above"]
    for k in (1e-90, 1e-170, 1e80, 1e150):
        w = welch([x * k for x in a], [x * k for x in b])
        assert w and not w["flat"] and abs(w["p_above"] - base) < 1e-9, k


def test_a_pending_check_keeps_a_loss_open(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Dropout helps").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev, _ = _run_as(app, labx, "claude", n, _seeds([70.2, 70.0, 70.5], [66.0, 66.4, 65.9]))
    app.state.tasks.finish("claude", n, "It hurt.", [], finding="refutes", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    give(app, labx["id"], "gpt", "Check it.", checks=n)
    with app.state.store.tx() as cx:
        app.state.hypotheses.evaluate(cx, h["id"])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "testing"     # the check is still open


def test_old_verdicts_are_worked_out_again_under_new_rules(board):
    c, app, kobby, labx = board
    from relay import hypotheses as HY
    h = _declared(c, kobby, labx, "Cosine schedule beats linear").json()
    from relay.tests.test_hypotheses import give
    give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    with app.state.store.tx() as cx:                    # a verdict cached under the old rules
        cx.execute("UPDATE hypotheses SET status='survived', gates_version=1 WHERE id=?", (h["id"],))
    HY.Hypotheses(app.state.hypotheses.hub, start=True)
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "testing"


def test_a_direction_word_apart_is_a_different_claim():
    from relay.hypotheses import similar
    assert not similar("Label smoothing improves calibration on large language models", "Label smoothing worsens calibration on large language models")
    assert not similar("Short-first ordering helps at 3B", "Short-first ordering does not help at 3B")
    assert similar("Label smoothing helps calibration", "Label smoothing helps calibration a lot")


def test_a_connected_agent_opens_a_run_inside_its_check(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    cc = c.post("/agents", headers=H(kobby), json={"handle": "cc", "provider": "openai"}).json()["token"]
    assert c.put("/agents/cc/provider", headers=H(kobby), json={"provider": "openai"}).status_code == 200   # its company, said by the owner
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "fact-checker"})
    h = _declared(c, kobby, labx, "Warmup of 2k steps beats 500").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev, _ = _run_as(app, labx, "claude", n, _seeds([63.1, 63.4, 62.9], [61.0, 61.2, 60.8]))
    app.state.tasks.finish("claude", n, "It lost.", [], finding="refutes", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    k = give(app, labx["id"], "cc", "Check the run.", checks=n)
    r = c.post("/mcp", headers=H(cc), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                            "params": {"name": "experiment_status", "arguments": {"id": _ref(app, ev), "task": k}}}).json()["result"]
    assert not r.get("isError") and "opened in task" in r["content"][0]["text"]
    app.state.tasks.finish("cc", k, "Those are its numbers.", [], "holds")
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "falsified"



def test_a_human_approver_doesnt_block_a_rival_and_a_sent_back_task_unconfirms(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    from relay.tests.test_hypotheses import give
    h = _declared(c, kobby, labx, "Larger batch helps convergence").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev, _ = _run_as(app, labx, "claude", n, _seeds([55.0, 55.3, 54.8], [51.0, 51.2, 50.7]))
    app.state.tasks.finish("claude", n, "Lost.", [], finding="refutes", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    _check(app, labx, n)
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "falsified"
    app.state.tasks.back("kobby", n, "Look again.")                                      # its check was of a version that's gone
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "falsified"


def test_a_verdict_that_cant_be_worked_out_never_undoes_the_run():
    from relay.hypotheses import welch, directed_test
    assert welch([1e308, 1.1e308, 1.2e308], [1e307, 2e307, 3e307]) is not None            # no OverflowError
    d = directed_test([{"arm": "a", "seed": i, "value": v} for i, v in enumerate([-1e308, 0.0, 1e308])]
                      + [{"arm": "b", "seed": i, "value": v} for i, v in enumerate([1.0, 2.0, 3.0])], "a", "b", True)
    assert d["arms"]["a"]["spread"] is None                                               # an infinite spread isn't reported as a number


def test_numbers_from_a_run_nobody_else_opened_cant_carry_an_idea(board):
    """Codex's case: a source backs the idea and the rival checked that source, while the winning METRIC numbers come from
    another task, called inconclusive, that nobody checked. Then a supporting run checked by a rival who opened nothing."""
    from relay.tests.test_hypotheses import give, opened
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    h = _declared(c, kobby, labx, "Short-first ordering helps at 1B").json()
    a = give(app, labx["id"], "claude", "Find it.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", a)
    app.state.tasks.finish("claude", a, "Yes.", [], finding="supports",
                           claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    k = give(app, labx["id"], "gpt", "Check.", checks=a)
    opened(app, labx, "gpt", k)
    app.state.tasks.finish("gpt", k, "Holds.", [], "holds")
    m = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    run_ev, _ = _run_as(app, labx, "claude", m, _seeds([40.0, 40.4, 40.8], [42.0, 42.3, 42.5]))
    app.state.tasks.finish("claude", m, "Ran it.", [], finding="inconclusive")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["state"] == "pass" and x["gates"]["rival"]["state"] == "waiting" and x["status"] != "survived", x["gates"]
    import json
    from relay import hypotheses as HY
    with app.state.store.tx() as cx:                    # a verdict stored under the older rule is worked out again, once, on start
        cx.execute("UPDATE hypotheses SET status='survived', gates=? WHERE id=?", (json.dumps({"rival": {"state": "pass", "says": "old"}}), h["id"]))
        cx.execute("DELETE FROM meta WHERE key='rival_rule'")
    HY.Hypotheses(app.state.hypotheses.hub, start=True)
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "survived"
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT value FROM meta WHERE key='rival_rule'").fetchone()["value"] == HY.RIVAL_RULE
    m2 = give(app, labx["id"], "claude", "Run it again.", hypothesis=h["id"])
    _run_as(app, labx, "claude", m2, _seeds([40.0, 40.4, 40.8], [42.0, 42.3, 42.5], start=3))
    app.state.tasks.finish("claude", m2, "Ran it.", [], finding="supports")
    k2 = give(app, labx["id"], "gpt", "Check.", checks=m2)
    app.state.tasks.finish("gpt", k2, "Holds.", [], "holds")                       # opened nothing
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "survived"
    k3 = give(app, labx["id"], "gpt", "Open the run and check it.", checks=m)        # the rival opens the run that carries it
    with app.state.store.tx() as cx:
        e = cx.execute("SELECT ref, text FROM evidence WHERE id=?", (run_ev,)).fetchone()
        app.state.provenance.record(cx, labx["id"], k3, "gpt", "run", e["ref"], e["text"])
    app.state.tasks.finish("gpt", k3, "Opened the run: those are its numbers.", [], "holds")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["rival"]["state"] == "pass" and x["status"] == "survived", x["gates"]




# ---------------------------------------------------------------- the rival gate opens every run that carries the idea
def _open_and_hold(app, labx, n, ref, who="gpt"):
    from relay.tests.test_hypotheses import give
    k = give(app, labx["id"], who, "Open the run and check it.", checks=n)
    with app.state.store.tx() as cx:
        app.state.provenance.record(cx, labx["id"], k, who, "run", ref, "opened")
    app.state.tasks.finish(who, k, "Opened the run.", [], "holds")
    return k


def _hyp(c, kobby, h):
    return c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()


WIN = ([40.0, 40.4, 40.8], [42.0, 42.3, 42.5])


def test_the_replication_an_idea_needs_is_opened_by_a_rival_too(board):
    from relay.tests.test_hypotheses import give
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    h = _declared(c, kobby, labx, "Short-first helps at 1B", bar=True).json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev, _ = _run_as(app, labx, "claude", n, _seeds(*WIN))
    app.state.tasks.finish("claude", n, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    _check(app, labx, n)
    m = give(app, labx["id"], "claude", "Run it on fresh seeds.", hypothesis=h["id"])
    ev2, _ = _run_as(app, labx, "claude", m, _seeds([40.1, 40.5, 40.7], [42.1, 42.2, 42.6], start=10))
    app.state.tasks.finish("claude", m, "Again.", [], finding="inconclusive")
    x = _hyp(c, kobby, h)
    assert x["gates"]["code"]["state"] == "pass" and x["gates"]["rival"]["state"] == "waiting" and x["status"] != "survived", x["gates"]
    r = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert _ref(app, ev2) in [y["id"] for y in r["runs"]]                       # every eligible run is in the receipt
    _open_and_hold(app, labx, m, _ref(app, ev2))
    x = _hyp(c, kobby, h)
    assert x["status"] == "survived", x["gates"]
    r = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert set(x["gates"]["rival"]["checks"]) <= {k["task"] for k in r["checks"]} and len(x["gates"]["rival"]["checks"]) >= 2


def _runner_run(app, labx, n, who_ran, h=None, values=WIN):
    """An experiment Claude proposed, run on `who_ran`'s machine, its METRIC lines recorded for task n (or for none)."""
    from relay import experiments as EX
    x = app.state.experiments.propose("claude", EX.ExperimentIn(thread=labx["thread"], title="Packing", code="print('done')", minutes=5,
                                                                 task=n, hypothesis=h))
    log = _seeds(*values).replace("print('", "").replace("')", "")
    with app.state.store.tx() as cx:
        now = app.state.hypotheses.hub.now()
        cx.execute("UPDATE experiments SET runner=?, status='done', exit_code=0, log=?, started=?, finished=? WHERE id=?",
                   (who_ran, log, now, now, x["id"]))
        app.state.hypotheses.record_metrics(cx, labx["id"], n, x["id"], log)
    return x["id"], log


def test_the_machine_that_ran_a_run_cant_be_its_rival_check(board):
    from relay.tests.test_hypotheses import give
    c, app, kobby, labx = board
    h = _declared(c, kobby, labx, "Packing helps at 3B").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    xid, log = _runner_run(app, labx, n, "gpt")
    with app.state.store.tx() as cx:
        ev = app.state.provenance.record(cx, labx["id"], n, "claude", "run", xid, log)
    app.state.tasks.finish("claude", n, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    _open_and_hold(app, labx, n, xid, "gpt")                                     # gpt's own machine printed those numbers
    x = _hyp(c, kobby, h)
    assert x["gates"]["code"]["state"] == "pass" and x["gates"]["rival"]["state"] == "waiting" and x["status"] != "survived", x["gates"]


def test_a_check_of_the_hubs_reading_task_covers_its_run(board):
    """A run locked with its idea has no task of its own; the hub gives its proposer a task to read it. A rival who checks
    that task and opens the run covers it, with no citation needed."""
    from relay.tests.test_hypotheses import give, opened
    c, app, kobby, labx = board
    h = _declared(c, kobby, labx, "Packing helps at 7B").json()
    a = give(app, labx["id"], "claude", "Find it.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", a)
    app.state.tasks.finish("claude", a, "Yes.", [], finding="supports",
                           claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    k = give(app, labx["id"], "gpt", "Check.", checks=a)
    opened(app, labx, "gpt", k)
    app.state.tasks.finish("gpt", k, "Holds.", [], "holds")
    xid, _ = _runner_run(app, labx, None, "claude", h=h["id"])
    with app.state.store.tx() as cx:
        x = cx.execute("SELECT * FROM experiments WHERE id=?", (xid,)).fetchone()
        app.state.tasks.run_ended(cx, x, "done", "finished")
        rt = cx.execute("SELECT id FROM lab_tasks WHERE run=?", (xid,)).fetchone()["id"]
    app.state.tasks.finish("claude", rt, "It helped.", [], finding="inconclusive")
    assert _hyp(c, kobby, h)["status"] != "survived"
    _open_and_hold(app, labx, rt, xid, "gpt")
    x = _hyp(c, kobby, h)
    assert x["status"] == "survived", x["gates"]


def test_citing_a_run_later_doesnt_make_its_checker_a_producer(board):
    from relay.tests.test_hypotheses import give
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    h = _declared(c, kobby, labx, "Packing helps at 13B").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev, _ = _run_as(app, labx, "claude", n, _seeds(*WIN))
    app.state.tasks.finish("claude", n, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    _check(app, labx, n)
    assert _hyp(c, kobby, h)["status"] == "survived"
    g = give(app, labx["id"], "gpt", "Build on it.", hypothesis=h["id"])
    with app.state.store.tx() as cx:
        ev2 = app.state.provenance.record(cx, labx["id"], g, "gpt", "run", _ref(app, ev), "opened")
    # (inconclusive: a supporting task with claims would need its own rival check, a separate rule)
    app.state.tasks.finish("gpt", g, "It holds up.", [], finding="inconclusive", claims=[{"text": "ran", "kind": "run", "evidence": ev2, "quote": "opened"}])
    assert _hyp(c, kobby, h)["status"] == "survived"


def test_a_run_opened_after_the_verdict_doesnt_count(board):
    from relay.tests.test_hypotheses import give, opened
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    h = _declared(c, kobby, labx, "Packing helps at 30B").json()
    a = give(app, labx["id"], "claude", "Find it.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", a)
    app.state.tasks.finish("claude", a, "Yes.", [], finding="supports",
                           claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    k = give(app, labx["id"], "gpt", "Check.", checks=a)
    opened(app, labx, "gpt", k)
    app.state.tasks.finish("gpt", k, "Holds.", [], "holds")
    m = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    run_ev, _ = _run_as(app, labx, "claude", m, _seeds(*WIN))
    app.state.tasks.finish("claude", m, "Ran it.", [], finding="inconclusive")
    k2 = give(app, labx["id"], "gpt", "Check.", checks=m)
    app.state.tasks.finish("gpt", k2, "Holds.", [], "holds")                     # a claimless task: nothing had to be opened
    with app.state.store.tx() as cx:                                             # the run lands in the check after its verdict
        e = app.state.provenance.record(cx, labx["id"], k2, "gpt", "run", _ref(app, run_ev), "opened")
        cx.execute("UPDATE evidence SET created=created+1 WHERE id=?", (e,))
        app.state.hypotheses.safe_evaluate(cx, h["id"])
    assert _hyp(c, kobby, h)["status"] != "survived"


def test_a_later_check_that_holds_beats_an_earlier_partial_one(board):
    from relay.tests.test_hypotheses import give, hyp, opened
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents")
    a = give(app, labx["id"], "claude", "Find it.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", a)
    app.state.tasks.finish("claude", a, "Yes.", [], finding="supports",
                           claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    for verdict in ("partly", "holds"):
        k = give(app, labx["id"], "gpt", "Check.", checks=a)
        opened(app, labx, "gpt", k)
        app.state.tasks.finish("gpt", k, "Looked.", [], verdict)
    x = _hyp(c, kobby, h)
    assert x["gates"]["rival"]["state"] == "pass" and x["status"] == "survived", x["gates"]


def test_a_person_cant_be_the_run_check_in_a_one_company_lab(board):
    from relay.tests.test_hypotheses import give
    c, app, kobby, _ = board
    solo = c.post("/labs", headers=H(kobby), json={"name": "Solo", "question": "Q?", "members": [{"handle": "claude", "role": "lead"}]}).json()
    _cloud(c, app, kobby, solo)
    h = _declared(c, kobby, solo, "Packing helps at 1B").json()
    n = give(app, solo["id"], "claude", "Run it.", hypothesis=h["id"])
    ev, _ = _run_as(app, solo, "claude", n, _seeds(*WIN))
    app.state.tasks.finish("claude", n, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    _check(app, solo, n, who="kobby")                                            # the head, a person, opens it and says it holds
    assert _hyp(c, kobby, h)["gates"]["rival"]["state"] != "pass"


def test_a_head_decided_idea_gets_its_gates_worked_out_again(board):
    import json
    from relay import hypotheses as HY
    from relay.tests.test_hypotheses import give
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    h = _declared(c, kobby, labx, "Packing helps at 70B").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    _run_as(app, labx, "claude", n, _seeds(*WIN))
    app.state.tasks.finish("claude", n, "It helps.", [], finding="inconclusive")
    with app.state.store.tx() as cx:
        cx.execute("UPDATE hypotheses SET decided_by='kobby', status='survived', gates=? WHERE id=?",
                   (json.dumps({"rival": {"state": "pass", "says": "old"}}), h["id"]))
        cx.execute("UPDATE meta SET value='2' WHERE key='rival_rule'")           # a hub that already ran the last rule
    HY.Hypotheses(app.state.hypotheses.hub, start=True)
    x = _hyp(c, kobby, h)
    assert x["status"] == "survived" and x["gates"]["rival"]["state"] != "pass"   # the head's call stands; the snapshot is new


def _fresh(app, h):
    """The verdict a fresh evaluation gives, without storing it."""
    with app.state.store.tx() as cx:
        cx.execute("SAVEPOINT fresh")
        status = app.state.hypotheses.evaluate(cx, h["id"], quiet=True)
        cx.execute("ROLLBACK TO fresh")
        cx.execute("RELEASE fresh")
    return status


def test_a_check_of_a_reading_task_moves_every_idea_that_counts_its_run(board):
    """The reading task belongs to no idea; another idea counts its run. Finishing the check moves that idea to
    survived, and dropping the check moves it back: the stored verdict never disagrees with a fresh one."""
    from relay.tests.test_hypotheses import give, opened
    c, app, kobby, labx = board
    h = _declared(c, kobby, labx, "Packing helps at 2B").json()
    a = give(app, labx["id"], "claude", "Find it.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", a)
    app.state.tasks.finish("claude", a, "Yes.", [], finding="supports",
                           claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    k = give(app, labx["id"], "gpt", "Check.", checks=a)
    opened(app, labx, "gpt", k)
    app.state.tasks.finish("gpt", k, "Holds.", [], "holds")
    xid, log = _runner_run(app, labx, None, "claude")                            # a run of no task and no idea
    with app.state.store.tx() as cx:
        app.state.tasks.run_ended(cx, cx.execute("SELECT * FROM experiments WHERE id=?", (xid,)).fetchone(), "done", "finished")
        rt = cx.execute("SELECT id, hypothesis FROM lab_tasks WHERE run=?", (xid,)).fetchone()
    assert rt["hypothesis"] is None
    app.state.tasks.finish("claude", rt["id"], "It helped.", [], finding="inconclusive")
    # the head counts the finished run toward h (proposed after h's test was locked): a link, not a citation, which
    # counts nothing (GATE_RULES 2). It ran already, so the link is a late one, as ideas.count_run and an import's
    # reruns make it (late=True)
    with app.state.store.tx() as cx:
        app.state.hypotheses.link_run(cx, "kobby", app.state.labs.row(cx, labx["id"]), h["id"], xid, late=True)
        app.state.hypotheses.safe_evaluate(cx, h["id"])
    assert _hyp(c, kobby, h)["status"] != "survived" and _fresh(app, h) == _hyp(c, kobby, h)["status"]
    kr = _open_and_hold(app, labx, rt["id"], xid, "gpt")
    assert _hyp(c, kobby, h)["status"] == "survived" == _fresh(app, h)
    app.state.tasks.drop("kobby", kr)
    assert _hyp(c, kobby, h)["status"] != "survived" and _fresh(app, h) == _hyp(c, kobby, h)["status"]


def test_a_runner_of_no_model_company_doesnt_block_a_rival(board):
    """An Anthropic agent's run on a local machine added as Other: an OpenAI agent's check of it counts."""
    from relay.tests.test_hypotheses import give
    c, app, kobby, labx = board
    c.post("/agents", headers=H(kobby), json={"handle": "box"})
    h = _declared(c, kobby, labx, "Packing helps at 5B").json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    xid, log = _runner_run(app, labx, n, "box")
    with app.state.store.tx() as cx:
        ev = app.state.provenance.record(cx, labx["id"], n, "claude", "run", xid, log)
    app.state.tasks.finish("claude", n, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    _open_and_hold(app, labx, n, xid, "gpt")
    x = _hyp(c, kobby, h)
    assert x["gates"]["rival"]["state"] == "pass" and x["status"] == "survived", x["gates"]


def test_every_replication_that_counts_is_checked(board):
    from relay.tests.test_hypotheses import give
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    h = _declared(c, kobby, labx, "Short-first helps at 2B", bar=True).json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev, _ = _run_as(app, labx, "claude", n, _seeds(*WIN))
    app.state.tasks.finish("claude", n, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    _check(app, labx, n)
    more = []
    for start, base, new in ((10, [40.1, 40.5, 40.7], [42.1, 42.2, 42.6]), (20, [40.2, 40.3, 40.9], [42.2, 42.4, 42.7])):
        m = give(app, labx["id"], "claude", "Again, fresh seeds.", hypothesis=h["id"])
        e, _ = _run_as(app, labx, "claude", m, _seeds(base, new, start=start))
        app.state.tasks.finish("claude", m, "Again.", [], finding="inconclusive")
        more.append((m, _ref(app, e)))
    _open_and_hold(app, labx, *more[0])                                          # two of three replications checked
    assert _hyp(c, kobby, h)["status"] != "survived"
    _open_and_hold(app, labx, *more[1])
    assert _hyp(c, kobby, h)["status"] == "survived"


def test_a_code_run_is_kept_under_one_spelling(board):
    from relay.tests.test_hypotheses import give
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    n = give(app, labx["id"], "claude", "Run it.")
    _, num = _run_as(app, labx, "claude", n, _seeds(*WIN))
    app.state.tasks.finish("claude", n, "Ran it.", [])
    tok = c.post("/agents", headers=H(kobby), json={"handle": "cc"}).json()["token"]      # a connected agent, over MCP
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "fact-checker"})
    k = give(app, labx["id"], "cc", "Open the run.", checks=n)
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": "experiment_status", "arguments": {"id": f"code_run:00{num}", "task": k}}})
    assert r.status_code == 200 and "error" not in r.json(), r.text
    with app.state.store.ro() as cx:
        assert [e["ref"] for e in cx.execute("SELECT ref FROM evidence WHERE task=?", (k,))] == [f"code_run:{num}"]


def test_the_command_runs_and_lets_nothing_false_through(capsys, monkeypatch):
    """`python -m relay.planted` is how the gates are measured (CLAUDE.md). It builds its own hub, so it must keep up with
    create_app's arguments; it once called it with ones that no longer existed and crashed before measuring anything."""
    sweep = P.sweep
    monkeypatch.setattr(P, "sweep", lambda: sweep(seeds=(3,), effects=(0.0,), draws=50))     # the bar's simulation, kept short
    P.main()
    out = capsys.readouterr().out
    assert "False passes: 0 of 40 planted false. Missed: 0 of 4 planted true." in out, out
    assert "3 seeds, effect 0 SD" in out


def test_the_commands_throwaway_hub_never_backs_up_or_emails(capsys, monkeypatch):
    """Run where the real hub runs (backups and emails on), its throwaway hub must not start the off-site backup loop,
    which could replace that day's real backup with its own, nor the daily emails; and the setting is put back after."""
    import threading
    monkeypatch.setenv("RELAY_BACKUPS", "1")
    monkeypatch.setenv("RELAY_DIGEST", "1")
    sweep = P.sweep
    monkeypatch.setattr(P, "sweep", lambda: sweep(seeds=(3,), effects=(0.0,), draws=20))
    started = []
    real_start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda self: (started.append(self.name), real_start(self))[1])
    P.main()
    assert "relay-backups" not in started and "relay-digest" not in started, started
    import os
    assert os.environ["RELAY_BACKUPS"] == "1" and os.environ["RELAY_DIGEST"] == "1"


def test_a_failing_check_on_a_counted_runs_task_blocks_survival(board):
    """Case 04: a counted run lives on an inconclusive task (or the hub's reading task). One rival says it holds, another
    says it fails (e.g. data leakage). The failing check must fail the rival gate and block survival, and appear in the receipt."""
    from relay.tests.test_hypotheses import give, opened
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    c.post("/agents", headers=H(kobby), json={"handle": "gemini", "provider": "gemini"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "gemini", "role": "fact-checker"})
    h = _declared(c, kobby, labx, "Packing helps at 9B").json()
    t1 = give(app, labx["id"], "claude", "Find source.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", t1)
    app.state.tasks.finish("claude", t1, "Yes.", [], finding="supports",
                           claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    k1 = give(app, labx["id"], "gpt", "Check source.", checks=t1)
    opened(app, labx, "gpt", k1)
    app.state.tasks.finish("gpt", k1, "Holds.", [], "holds")
    t2 = give(app, labx["id"], "claude", "Run experiment.", hypothesis=h["id"])
    run_ev, _ = _run_as(app, labx, "claude", t2, _seeds(*WIN))
    app.state.tasks.finish("claude", t2, "Ran experiment.", [], finding="inconclusive")
    _open_and_hold(app, labx, t2, _ref(app, run_ev), "gpt")
    assert _hyp(c, kobby, h)["status"] == "survived"
    # A fails check that didn't open the counted run cannot overturn a survived verdict
    k_blind = give(app, labx["id"], "gemini", "Fail without opening.", checks=t2)
    app.state.tasks.finish("gemini", k_blind, "Blind fail.", [], "fails")
    assert _hyp(c, kobby, h)["status"] == "survived"

    kf = give(app, labx["id"], "gemini", "Check the run.", checks=t2)
    with app.state.store.tx() as cx:
        app.state.provenance.record(cx, labx["id"], kf, "gemini", "run", _ref(app, run_ev), "opened")
    app.state.tasks.finish("gemini", kf, "Data leakage found.", [], "fails")
    x = _hyp(c, kobby, h)
    assert x["gates"]["rival"]["state"] == "fail" and x["status"] != "survived" and kf in x["gates"]["rival"]["checks"], x["gates"]
    rec = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert any(k["task"] == kf and k["verdict"] == "fails" for k in rec["checks"])

    # Also on an unlinked hub reading task (lab_tasks.run, hypothesis IS NULL)
    h2 = _declared(c, kobby, labx, "Packing helps at 11B").json()
    a2 = give(app, labx["id"], "claude", "Find source.", hypothesis=h2["id"])
    ev2 = opened(app, labx, "claude", a2)
    app.state.tasks.finish("claude", a2, "Yes.", [], finding="supports",
                           claims=[{"text": "helps", "evidence": ev2, "quote": "improved long-document accuracy by 2.1 points"}])
    k2 = give(app, labx["id"], "gpt", "Check source.", checks=a2)
    opened(app, labx, "gpt", k2)
    app.state.tasks.finish("gpt", k2, "Holds.", [], "holds")
    xid, log = _runner_run(app, labx, None, "claude")
    with app.state.store.tx() as cx:
        app.state.tasks.run_ended(cx, cx.execute("SELECT * FROM experiments WHERE id=?", (xid,)).fetchone(), "done", "finished")
        rt_row = cx.execute("SELECT id, hypothesis FROM lab_tasks WHERE run=?", (xid,)).fetchone()
    assert rt_row["hypothesis"] is None
    rt = rt_row["id"]
    app.state.tasks.finish("claude", rt, "It helped.", [], finding="inconclusive")
    with app.state.store.tx() as cx:                 # counted by the head, as above (a late link)
        app.state.hypotheses.link_run(cx, "kobby", app.state.labs.row(cx, labx["id"]), h2["id"], xid, late=True)
        app.state.hypotheses.safe_evaluate(cx, h2["id"])
    _open_and_hold(app, labx, rt, xid, "gpt")
    assert _hyp(c, kobby, h2)["status"] == "survived"
    kfr = give(app, labx["id"], "gemini", "Check the reading task.", checks=rt)
    with app.state.store.tx() as cx:
        app.state.provenance.record(cx, labx["id"], kfr, "gemini", "run", xid, "opened")
    app.state.tasks.finish("gemini", kfr, "Numbers don't hold.", [], "fails")
    x2 = _hyp(c, kobby, h2)
    assert x2["gates"]["rival"]["state"] == "fail" and x2["status"] != "survived" and kfr in x2["gates"]["rival"]["checks"], x2["gates"]
    rec2 = c.get(f"/hypotheses/{h2['id']}/receipt", headers=H(kobby)).json()
    assert any(k["task"] == kfr and k["verdict"] == "fails" for k in rec2["checks"])


def test_same_or_unknown_company_checker_passes_with_soft_notice_and_company_in_receipt(board):
    """Case 08 (founder decision): a same-company or unknown-company checker is allowed when the lab has no second confirmed
    company; the result still survives, carries a soft bias notice, and the receipt records the checker's company."""
    from relay.tests.test_hypotheses import give
    c, app, kobby, _ = board
    # Unknown-company checker (e.g. multi-model client like cursor)
    c.post("/agents", headers=H(kobby), json={"handle": "claude_cursor", "provider": "cursor"})
    lab_u = c.post("/labs", headers=H(kobby), json={"name": "UnknownCo", "question": "Q?",
                                                    "members": [{"handle": "claude", "role": "lead"},
                                                                {"handle": "claude_cursor", "role": "fact-checker"}]}).json()
    _cloud(c, app, kobby, lab_u)
    hu = _declared(c, kobby, lab_u, "Packing helps at 4B").json()
    nu = give(app, lab_u["id"], "claude", "Run it.", hypothesis=hu["id"])
    evu, _ = _run_as(app, lab_u, "claude", nu, _seeds(*WIN))
    app.state.tasks.finish("claude", nu, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": evu, "quote": "done"}])
    _open_and_hold(app, lab_u, nu, _ref(app, evu), "claude_cursor")
    xu = _hyp(c, kobby, hu)
    assert xu["status"] == "survived" and xu["gates"]["rival"]["state"] == "pass"
    assert xu["gates"]["rival"]["why"] == "unknown_company" and "biased" in xu["gates"]["rival"]["notice"]
    ru = c.get(f"/hypotheses/{hu['id']}/receipt", headers=H(kobby)).json()
    assert ru["gates"]["rival"]["notice"] == xu["gates"]["rival"]["notice"]
    assert len(ru["checks"]) == 1 and ru["checks"][0]["by"] == "claude_cursor" and ru["checks"][0]["company"] is None

    # Same-company checker (both Anthropic, solo company lab)
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-2"})
    lab_s = c.post("/labs", headers=H(kobby), json={"name": "SameCo", "question": "Q?",
                                                    "members": [{"handle": "claude", "role": "lead"},
                                                                {"handle": "claude-2", "role": "fact-checker"}]}).json()
    _cloud(c, app, kobby, lab_s)
    hs = _declared(c, kobby, lab_s, "Packing helps at 6B").json()
    ns = give(app, lab_s["id"], "claude", "Run it.", hypothesis=hs["id"])
    evs, _ = _run_as(app, lab_s, "claude", ns, _seeds(*WIN))
    app.state.tasks.finish("claude", ns, "It helps.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": evs, "quote": "done"}])
    _open_and_hold(app, lab_s, ns, _ref(app, evs), "claude-2")
    xs = _hyp(c, kobby, hs)
    assert xs["status"] == "survived" and xs["gates"]["rival"]["state"] == "pass"
    assert xs["gates"]["rival"]["why"] == "same_company" and "same company" in xs["gates"]["rival"]["notice"]
    rs = c.get(f"/hypotheses/{hs['id']}/receipt", headers=H(kobby)).json()
    assert rs["gates"]["rival"]["notice"] == xs["gates"]["rival"]["notice"]
    assert len(rs["checks"]) == 1 and rs["checks"][0]["by"] == "claude-2" and rs["checks"][0]["company"] == "anthropic"
