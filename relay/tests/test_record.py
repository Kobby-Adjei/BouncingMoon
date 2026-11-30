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


def test_every_hypothesis_move_is_logged_and_overturns_are_counted(board):
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first ordering helps at 1B")
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "survived", "reason": "looked fine"})
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "falsified", "reason": "a second dataset said no"})
    with app.state.store.ro() as cx:
        moves = [(e["was"], e["now"], e["by"]) for e in cx.execute("SELECT * FROM hypothesis_events WHERE hypothesis=? ORDER BY id", (h["id"],))]
    assert moves[-2:] == [("untested", "survived", "kobby"), ("survived", "falsified", "kobby")]
    rec = c.get(f"/labs/{labx['id']}/record", headers=H(kobby)).json()
    assert rec["overturned"] == {"ever_survived": 1, "overturned": 1, "share": None}       # one isn't enough for a share
    assert rec["sentences"]["overturned"] == "1 of 1 hypotheses that survived were later overturned."
    assert rec["caught"]["head_decided"] == 1 and rec["caught"]["settled"] == 0          # the head's calls aren't the gates'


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
