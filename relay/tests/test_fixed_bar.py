"""A test against a fixed bar (gates version 4). A lab's test was "the matched layer closes at least 80% of the gap", and
the hub only compared two arms, so the lead declared a baseline arm named bar_80 that nothing measured. Now a test may
name a bar instead of a baseline: one arm's per-seed values against the number, a one-sided one-sample t-test at the same
alpha and seed rules. Rows for an arm named like the bar never satisfy it; an idea locked the old way is flagged for a
re-lock with the same meaning; old receipts still verify by their own rules."""
import copy
import json
import re

import pytest
from fastapi.testclient import TestClient

from relay import receipt as RC
from relay.hub import create_app
from relay.hypotheses import HypothesisError, clean_test, directed_test, judge, verdict
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_planted import _check, _cloud

BAR = {"metric": "gap_closed_pct", "arm": "matched_swap", "bar": 80, "higher": True, "seeds": 5}


def rows(arm, values):
    return [{"arm": arm, "seed": i, "value": v} for i, v in enumerate(values)]


def test_a_bar_test_is_one_arm_against_the_number():
    v = verdict(BAR, rows("matched_swap", [85.1, 86.0, 85.6, 83.0, 88.2]))
    assert v["state"] == "pass" and v["gates_version"] == 5 and v["test_words"] == "matched_swap above 80 on gap_closed_pct"
    assert v["says"].startswith("matched_swap above 80 on gap_closed_pct: mean 85.58, Δ = +5.5800 gap_closed_pct from the bar of 80")
    assert "one-sided one-sample t against the bar, 5 seeds" in v["says"] and round(v["counted"]["p_win"], 5) == 0.0013   # scipy: 0.0013007
    # just over the bar with a wide spread: could be chance
    v = verdict(BAR, rows("matched_swap", [80.5, 95.0, 66.0, 81.0, 80.0]))
    assert v["verdict"] == "noise" and "needs p < 0.01" in v["says"]
    # under the bar, clearly: the other way
    v = verdict(BAR, rows("matched_swap", [70.0, 71.0, 70.5, 69.8, 70.2]))
    assert v["verdict"] == "wrong_way" and "matched_swap came out below the bar of 80" in v["says"]
    # lower is better: "below"
    low = {**BAR, "higher": False, "bar": 0.2, "metric": "ece"}
    assert verdict(low, rows("matched_swap", [0.10, 0.11, 0.09, 0.10, 0.12]))["test_words"] == "matched_swap below 0.2 on ece"


def test_rows_for_an_arm_named_like_the_bar_never_satisfy_it():
    # the arm is under the bar; an "arm" printed as bar_80, or as 80, under that again: a baseline would lose, the bar holds
    rs = rows("matched_swap", [70.0, 70.5, 71.0, 70.2, 70.8]) + rows("bar_80", [60.0, 60.5, 61.0, 60.2, 60.8]) + rows("80", [1, 2, 3, 4, 5])
    v = verdict(BAR, rs)
    assert v["state"] == "fail" and v["verdict"] == "wrong_way" and {r["arm"] for r in v["counted"]["rows"]} == {"matched_swap"}
    assert set(v["counted"]["arms"]) == {"matched_swap"}
    # nothing for the arm itself: it hasn't run, whatever the other rows say
    assert verdict(BAR, rows("bar_80", [99.0, 99.5, 98.0, 99.1, 99.2]))["verdict"] == "not_run"


def test_the_same_seed_rules_hold():
    # planned seeds: the first five count; a seed again keeps its first value; groups count once
    rs = rows("matched_swap", [85.1, 86.0, 85.6, 83.0, 88.2]) + [{"arm": "matched_swap", "seed": 0, "value": 10.0},
                                                                  {"arm": "matched_swap", "seed": 9, "value": 10.0}]
    d = directed_test(rs, "matched_swap", None, True, 5, 80.0)
    assert d["beats_noise"] and d["repeats"] == 1 and d["extra"] == 1 and len(d["rows"]) == 5
    few = directed_test(rows("matched_swap", [85.1, 86.0, 85.6]), "matched_swap", None, True, 5, 80.0)
    assert judge(few, "gap", planned=5)["why"] == "few_seeds"
    one = directed_test([{"arm": "matched_swap", "seed": i, "value": 85.0 + i, "group": "rec1"} for i in range(5)], "matched_swap", None, True, 5, 80.0)
    assert judge(one, "gap", planned=5)["why"] == "one_group"
    flat = directed_test(rows("matched_swap", [90.0] * 5), "matched_swap", None, True, 5, 80.0)
    assert judge(flat, "gap", planned=5)["why"] == "flat"


def test_a_test_says_a_baseline_or_a_bar_never_a_made_up_arm():
    with pytest.raises(HypothesisError, match="not both"):
        clean_test({**BAR, "baseline": "base"})
    with pytest.raises(HypothesisError, match="give bar: 80"):
        clean_test({"metric": "gap", "arm": "matched_swap", "baseline": "bar_80", "higher": True})
    with pytest.raises(HypothesisError, match="bar: the fixed number"):
        clean_test({**BAR, "bar": True})
    assert clean_test(BAR)["baseline"] is None and clean_test(BAR)["bar"] == 80.0


def test_a_lab_idea_with_a_bar_shows_and_receipts_it_plainly(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={
        "text": "The matched layer closes at least 80% of the gap", "metric": "gap", "arm": "new", "bar_value": 80, "higher": True}).json()
    assert h["test"]["bar"] == 80 and h["test"]["baseline"] is None and h["test"]["words"] == "new above 80 on gap"
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    code = "\n".join(f"print('METRIC name=gap value={v} seed={i} arm={a}')" for a, vs in (("new", [85.1, 86.0, 85.6]), ("bar_80", [1, 2, 3]))
                     for i, v in enumerate(vs)) + "\nprint('done')"
    ev = re.search(r"ev_[0-9a-f]{10}", app.state.cloud.run_code("claude", row, n, code)).group()
    app.state.cloud.close(n)
    app.state.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    _check(app, labx, n)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "survived" and x["gates"]["code"]["says"].startswith("new above 80 on gap: mean 85.57")
    assert set(x["gates"]["code"]["test"]["arms"]) == {"new"}
    # the receipt carries the bar and verifies offline; a changed bar breaks it
    r = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    key = c.get("/v1/receipt-key").json()["key"]
    assert r["gates_version"] == 5 and r["test"]["bar"] == 80 and r["test"]["words"] == "new above 80 on gap"
    assert RC.verify(r, key) == []
    bad = copy.deepcopy(r)
    bad["test"]["bar"] = 90
    assert any("signature" in p for p in RC.verify(bad, key))
    # the notebook's idea cell and stats, and the shared page, say it plainly
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    idea = next(i for i in nb["ideas"] if i["id"] == h["id"])
    assert idea["stats"]["bar"] == 80 and round(idea["stats"]["diff"], 2) == 5.57 and idea["stats"]["ci"]
    token = c.post(f"/labs/{labx['id']}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text
    assert "new above 80 on gap" in page and "bar 80" in page and "new − bar of 80" in page and "one-sample t" in page


def test_an_idea_locked_with_a_made_up_bar_arm_is_flagged_and_relocked_the_same_way(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    text = "The matched layer closes at least 80% of the gap"
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": text, "metric": "gap", "arm": "new", "baseline": "base",
                                                                          "higher": True}).json()
    with app.state.store.tx() as cx:              # as a hub before version 4 stored it
        cx.execute("UPDATE hypotheses SET baseline='bar_80' WHERE id=?", (h["id"],))
        app.state.hypotheses.evaluate(cx, h["id"])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["why"] == "relock" and "Lock the test again with a fixed bar (new above 80 on gap)" in x["gates"]["code"]["says"]
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    words = next(i for i in nb["ideas"] if i["id"] == h["id"])["relock"]
    assert words.startswith("This test compares new with “bar_80”, a made-up arm that no run measures.") and "new above 80 on gap" in words
    # locked again with another bar (chosen after the fact): refused; with the bar its name stood for: replaces it
    assert c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": text, "metric": "gap", "arm": "new", "bar_value": 75,
                                                                             "higher": True}).status_code == 400
    new = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": text, "metric": "gap", "arm": "new", "bar_value": 80,
                                                                            "higher": True})
    assert new.status_code == 200, new.text
    old = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert old["status"] == "inconclusive" and old["reason"] == f"Replaced by {new.json()['id']}, locked again with a fixed bar."
    assert old["status_words"] == "Replaced"


def test_rows_printed_for_a_made_up_bar_arm_cant_pass_the_old_test(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Closes the gap", "metric": "gap", "arm": "new", "baseline": "base",
                                                                          "higher": True}).json()
    with app.state.store.tx() as cx:
        cx.execute("UPDATE hypotheses SET baseline='bar_80' WHERE id=?", (h["id"],))
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    code = "\n".join(f"print('METRIC name=gap value={v} seed={i} arm={a}')" for a, vs in (("new", [85.1, 86.0, 85.6]), ("bar_80", [80.0, 80.2, 79.9]))
                     for i, v in enumerate(vs))
    app.state.cloud.run_code("claude", row, n, code)
    app.state.cloud.close(n)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["state"] == "fail" and x["gates"]["code"]["why"] == "pretend_bar"
    assert "numbers someone typed and can't count" in x["gates"]["code"]["says"]
    # the same numbers under gates version 3 passed (Welch on two arms): a receipt judged then still verifies by those rules
    d = directed_test([{**u, "run": None} for u in x["gates"]["code"]["test"]["rows"]], "new", "bar_80", True, 3)
    assert judge(d, "gap", version=3)["why"] == "pass" and judge(d, "gap")["why"] == "pretend_bar"


def test_a_receipt_from_gates_version_3_still_verifies(tmp_path):
    """A receipt signed under version 3 (a head's decision keeps its version) recomputes by version 3's rules; one that
    says version 3 and carries a fixed bar can't, since version 3 had none."""
    app = create_app(data_dir=str(tmp_path), admin_token="adm-1234567890-receipt-v3", file_threads=False, hosted_workers=False)
    c = TestClient(app)
    signer = RC.Signer(app.state.store.dir)
    eligible = [{"arm": a, "seed": i, "value": v, "run": "code_run:1"} for a, vs in (("base", [40.0, 40.4, 40.8]), ("new", [42.0, 42.3, 42.5]))
                for i, v in enumerate(vs)]
    d = directed_test([dict(u, task=None) for u in eligible], "new", "base", True, 3)
    body = {"kind": RC.KIND, "v": 1, "gates_version": 3, "hypothesis": {"id": "hy_x", "bar": False},
            "test": {"metric": "acc", "arm": "new", "baseline": "base", "higher": True, "seeds": 3},
            "gates": {"code": {"state": "pass", "why": "pass"}},
            "counted": {"eligible": eligible, "rows": [{k: u[k] for k in ("arm", "seed", "value", "run")} for u in d["rows"]],
                        "p_win": d["p_win"], "p_loss": d["p_loss"]}}
    r = json.loads(json.dumps(signer.sign(body)))
    assert RC.verify(r, signer.public.hex()) == []
    forged = signer.sign({**body, "test": {**body["test"], "bar": 41.0}})
    assert any("gates version 3 didn't have" in p for p in RC.verify(forged, signer.public.hex()))
    assert any("this verifier knows versions 3, 4, 5" in p for p in RC.verify(signer.sign({**body, "gates_version": 2}), signer.public.hex()))
    c.close()


def test_agents_are_told_the_bar_in_words(board):
    c, app, kobby, labx = board
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={
        "text": "Closes most of the gap", "metric": "gap", "arm": "new", "bar_value": 80, "higher": True}).json()
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT pass_bar, baseline FROM hypotheses WHERE id=?", (h["id"],)).fetchone()[:] == (80.0, None)
    from relay import connector
    src = open(connector.__file__).read()
    assert '"bar_value": {"type": "number"' in src and '"bar": {"type": "number"' in src
    from relay import hosted
    assert '"bar_value": {"type": "number"' in open(hosted.__file__).read()


def test_a_bar_name_keeps_its_sign_and_decimals():
    from relay.hypotheses import Hypotheses, pretend_bar
    assert [pretend_bar(x) for x in ("bar_80", "bar-0.8", "bar_0.8", "bar_-3", "bar--3", "bar80", "barrier")] == [80, 0.8, 0.8, -3, -3, 80, None]
    old = {"metric": "loss", "arm": "new", "baseline": "bar_-3", "higher": False, "pass_bar": None}
    assert Hypotheses.relocks_bar(old, {"metric": "loss", "arm": "new", "bar": -3.0, "higher": False})
    assert not Hypotheses.relocks_bar(old, {"metric": "loss", "arm": "new", "bar": 3.0, "higher": False})
    with pytest.raises(HypothesisError, match="give it a name that isn't a bar"):
        clean_test({"metric": "gap", "arm": "matched_swap", "baseline": "bar_0.8", "higher": True})


def test_a_replaced_idea_stays_replaced_when_its_old_task_finishes(board):
    c, app, kobby, labx = board
    text = "Short-first helps at 7B"
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": text}).json()           # no test yet
    n = give(app, labx["id"], "claude", "Look for it.", hypothesis=h["id"])
    new = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": text, "metric": "acc", "arm": "new",
                                                                            "baseline": "base", "higher": True}).json()
    app.state.tasks.finish("claude", n, "Found nothing either way.", [], finding="refutes")
    old = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert old["status"] == "inconclusive" and old["reason"].startswith(f"Replaced by {new['id']}") and old["status_words"] == "Replaced"
