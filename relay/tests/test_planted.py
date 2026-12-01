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
