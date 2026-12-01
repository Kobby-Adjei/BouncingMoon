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
    assert r["score"] == {"false_pass": 0, "planted_false": 7, "missed_true": 0, "planted_true": 3}, r
    assert r["wrong_way"] == ["fail"] * 3                                            # the baseline won: not a pass
    assert r["status"]["wrong_way"] == ["inconclusive"] * 3                           # nobody else has opened those runs yet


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
    assert ok.status_code == 200 and ok.json()["test"] == {"metric": "acc", "arm": "new", "baseline": "base", "higher": False}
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
    assert x["gates"]["code"]["state"] == "waiting"                                   # every number predates the declaration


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
