"""The record counts what the gates caught, from the database: refused quotes are kept, every hypothesis move is logged,
and the sentences say only what the counts can carry."""
import pytest

from relay import record as RC
from relay.tasks import TaskError
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give, hyp, opened  # noqa: F401  (board is a fixture)


def test_a_refused_quote_is_kept_though_the_finish_is_undone(board):
    c, app, kobby, labx = board
    n = give(app, labx["id"], "claude", "Find it.")
    ev = opened(app, labx, "claude", n)
    with pytest.raises(TaskError, match="Claim 1"):
        app.state.tasks.finish("claude", n, "A 9 point gain.", [], claims=[{"text": "gain", "evidence": ev, "quote": "a 9 point gain at 7B"}])
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] != "done"           # nothing was saved
    with app.state.store.ro() as cx:
        r = cx.execute("SELECT * FROM claim_refusals WHERE task=?", (n,)).fetchone()
    assert r["refused"] == 1 and r["offered"] == 1 and "Claim 1" in r["problems"]
    app.state.tasks.finish("claude", n, "2.1 points.", [], claims=[{"text": "gain", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    rec = c.get(f"/labs/{labx['id']}/record", headers=H(kobby)).json()
    assert rec["caught"]["refused"] == 1 and rec["caught"]["accepted"] == 1 and rec["backed"]["backed"] == 1


def test_every_move_is_logged_and_only_the_gates_overturn(board):
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first ordering helps at 1B")
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "survived", "reason": "looked fine"})
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "falsified", "reason": "a second dataset said no"})
    with app.state.store.ro() as cx:
        moves = [(e["was"], e["now"], e["by"]) for e in cx.execute("SELECT * FROM hypothesis_events WHERE hypothesis=? ORDER BY id", (h["id"],))]
    assert moves == [(None, "untested", "kobby"), ("untested", "survived", "kobby"), ("survived", "falsified", "kobby")]
    rec = c.get(f"/labs/{labx['id']}/record", headers=H(kobby)).json()
    assert rec["overturned"]["overturned"] == 0                                       # the head's own calls aren't a reversal by evidence
    assert rec["caught"]["head_decided"] == 1 and rec["caught"]["settled"] == 0


def test_a_refusal_is_kept_once_and_by_its_kind(board):
    c, app, kobby, labx = board
    n = give(app, labx["id"], "claude", "Find it.")
    ev = opened(app, labx, "claude", n)
    bad = [{"text": "gain", "evidence": ev, "quote": "a 9 point gain at 7B"}]
    for _ in range(2):                                                                # the same refusal sent twice is kept once
        with pytest.raises(TaskError):
            app.state.tasks.finish("claude", n, "x", [], claims=bad)
    with pytest.raises(TaskError):                                                    # a malformed claim isn't a refused quote
        app.state.tasks.finish("claude", n, "x", [], claims=[{"text": "gain", "evidence": "ev_nope", "quote": "x"}])
    with app.state.store.ro() as cx:
        rows = [(r["kind"], r["refused"], r["offered"]) for r in cx.execute("SELECT * FROM claim_refusals WHERE task=? ORDER BY id", (n,))]
    assert rows == [("quote", 1, 1), ("other", 0, 1)]


def test_only_current_members_see_a_labs_record(board):
    c, app, kobby, labx = board
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "ama", "role": "member"})
    assert c.get(f"/labs/{labx['id']}/record", headers=H(ama)).status_code == 200
    c.delete(f"/labs/{labx['id']}/members/ama", headers=H(kobby))
    assert c.get(f"/labs/{labx['id']}/record", headers=H(ama)).status_code == 404


def test_the_record_says_nothing_it_cant_back(board):
    c, app, kobby, labx = board
    rec = c.get(f"/labs/{labx['id']}/record", headers=H(kobby)).json()
    assert rec["sentences"] == {} and rec["backed"]["share"] is None
    assert RC._share(4, 4) is None and RC._share(5, 10) == 0.5


def test_only_the_owner_sees_every_lab(board):
    c, app, kobby, labx = board
    assert c.get("/record", headers=H(kobby)).status_code == 200
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    assert c.get("/record", headers=H(ama)).status_code == 403
    assert c.get(f"/labs/{labx['id']}/record", headers=H(ama)).status_code == 404


def test_stops_are_counted_by_reason(board):
    """'Stopped 5 of 5' hid what stopped them. The planted lab, with another company's checks: the true cases survive,
    the losses are called falsified, the noise stays inconclusive, and the record says which was which."""
    from relay import planted as P
    from relay.tests.test_planted import _cloud
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    r = P.run(app, c, kobby, labx, H, checker="gpt")
    assert r["status"] == {"true": ["survived"] * 3, "wrong_way": ["falsified"] * 3, "noise": ["inconclusive"] * 2,
                           "one_recording": ["inconclusive"],
                           "unchecked_run": ["testing"], "unchecked_replication": ["testing"], "runner_checks_itself": ["testing"],
                           "failed_run_check": ["inconclusive"], "cited_seen_run": ["inconclusive"],
                           "rival_elsewhere": ["testing"], "imported_unrerun": ["untested"],
                           "bar_true": ["survived"], "bar_spread": ["inconclusive"], "pretend_arm": ["inconclusive"],
                           "bar_named_arm": ["falsified"]}, r["status"]   # a rival checked the wrong task: still open
    rec = c.get(f"/labs/{labx['id']}/record", headers=H(kobby)).json()
    k = rec["caught"]
    assert k["settled"] == 15 and k["stopped"] == 11 and k["stopped_by"] == {"wrong_way": 5, "noise": 3, "check_failed": 1, "ungrouped": 1,
                                                                               "pretend_bar": 1} and k["judged"] == 17
    assert rec["sentences"]["stopped"] == ("The gates stopped 11 of 15 hypotheses they settled: 5 went the wrong way, 3 could be chance, "
                                           "1 failed a check, 1 counted rows for a made-up baseline arm, 1 had clips that didn't say their recording.")
    assert "about 0.2 would still clear that bar" in rec["sentences"]["chance"]
    assert "17 from runs' own output" in rec["sentences"]["refused"] and "rerun" in rec and "reproduced" not in rec
    assert k["by_agent"] == [{"by": "claude", "refused": 12, "times": 12}]    # 2 made-up quotes, 5 altered ones, 5 by pointer
