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
    assert c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json={"metric": "f1", "arm": "a", "baseline": "b"}).status_code == 400


def test_lower_is_better_and_repeats_are_counted():
    rows = [{"arm": "new", "seed": s, "value": v} for s, v in ((1, 2.0), (2, 2.1), (3, 1.9))] + \
           [{"arm": "base", "seed": s, "value": v} for s, v in ((1, 3.0), (2, 3.1), (3, 2.9), (3, 2.95))]
    from relay.hypotheses import directed_test
    d = directed_test(rows, "new", "base", higher=False)
    assert d["beats_noise"] and not d["wrong_way"] and d["repeats"] == 1
