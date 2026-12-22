"""A second skeptic's review, each finding pinned: no reclaiming a deleted agent's name and access, Run again only by
the head who pays, signs and claim wording checked, checks only on finished work and current claims, retractions kept,
failed runs refused, seeds counted as seeds, the rival's company known to the hub, the board kept current, and a lead
in a lab app able to move the lab on."""
import re

import pytest

from relay import hypotheses as HY
from relay import literature as L
from relay import provenance as P
from relay.providers import known_company
from relay.tasks import TaskError
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give, hyp, opened  # noqa: F401  (board is a fixture)


def ev_of(text):
    return re.search(r"ev_[0-9a-f]{10}", text).group()


def test_a_deleted_agents_name_and_lab_seat_cant_be_reclaimed(board):
    c, app, kobby, labx = board
    def made(name):
        inv = c.post("/helpers/invite", headers=H(kobby), json={"name": name, "app": "claude-code"}).json()
        return c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    made("cc")
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "researcher"})
    assert c.delete("/agents/cc", headers=H(kobby)).status_code == 200
    with app.state.store.ro() as cx:
        assert not cx.execute("SELECT 1 FROM lab_members WHERE handle='cc'").fetchone()        # its seat went with it
    again = c.post("/helpers/invite", headers=H(kobby), json={"name": "cc", "app": "codex"})   # the lab's record names it: it stays taken
    assert again.status_code == 409 and "used before" in again.json()["detail"]
    made("worker")
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "worker", "role": "researcher"})
    give(app, labx["id"], "worker", "Search.")
    c.delete("/agents/worker", headers=H(kobby))
    again = c.post("/helpers/invite", headers=H(kobby), json={"name": "worker", "app": "codex"})
    assert again.status_code == 409 and "used before" in again.json()["detail"]                 # its tasks stay: the name does too


def test_signs_and_the_claims_own_numbers_are_checked(board):
    c, app, kobby, labx = board
    n = give(app, labx["id"], "claude", "Measure.")
    with app.state.store.tx() as cx:
        ev = app.state.provenance.record(cx, labx["id"], n, "claude", "page", "https://x.org/a", "The effect was -2 points on long documents.")
        prov = app.state.provenance
        with pytest.raises(P.ClaimError, match="doesn't have 2"):
            prov.check_claims(cx, labx["id"], [{"text": "It helps", "evidence": ev, "quote": "The effect was +2 points on long documents."}])
        with pytest.raises(P.ClaimError, match="the claim says 5, which the passage it cites"):
            prov.check_claims(cx, labx["id"], [{"text": "A 5 point gain", "evidence": ev, "quote": "The effect was -2 points on long documents."}])
        assert prov.check_claims(cx, labx["id"], [{"text": "A -2 point effect", "evidence": ev,
                                                   "quote": "The effect was −2 points on long documents."}])[0]["status"] == "verified"


def test_a_failed_run_cant_back_a_claim_and_seeds_are_counted_as_seeds(board):
    c, app, kobby, labx = board
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    n = give(app, labx["id"], "claude", "Run.")
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    ev = ev_of(app.state.cloud.run_code("claude", lab_row, n, "print('accuracy 41.2')\nraise SystemExit(3)"))
    app.state.cloud.close(n)
    with pytest.raises(TaskError, match="exited with code 3"):
        app.state.tasks.finish("claude", n, "41.2", [], claims=[{"text": "41.2", "kind": "run", "evidence": ev, "quote": "accuracy 41.2"}])
    same_seed = [{"arm": a, "seed": "1", "value": v} for a, v in [("a", 1), ("a", 1), ("a", 1), ("b", 9), ("b", 9), ("b", 9)]]
    t = HY.seed_test(same_seed)
    assert t["arms"]["a"]["n"] == 1 and not t["seeds_ok"] and not t["beats_noise"]
    assert HY.seed_test([{"arm": "a", "value": 1}, {"arm": "b", "value": 2}]) is None             # no seeds, nothing to test


def test_a_check_counts_only_on_finished_work_and_its_current_claims(board):
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first helps at 1B")
    n = give(app, labx["id"], "claude", "Find it.", hypothesis=h["id"])
    k = give(app, labx["id"], "gpt", "Check it.", checks=n)
    with pytest.raises(TaskError, match="isn't finished yet"):
        app.state.tasks.finish("gpt", k, "Looks fine.", [], "holds")
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, "Yes.", [], finding="supports",
                           claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    opened(app, labx, "gpt", k)
    app.state.tasks.finish("gpt", k, "Holds.", [], "holds")
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "survived"
    # the work is sent back and finished with a new claim the old check never saw: it no longer counts
    c.post(f"/tasks/{n}/back", headers=H(kobby), json={"note": "Add the 7B number."})
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] != "survived"
    app.state.tasks.finish("claude", n, "Yes, at 1B.", [], finding="supports",
                           claims=[{"text": "helps at 1B", "evidence": ev, "quote": "short-first ordering improved long-document accuracy"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "testing" and x["gates"]["rival"]["state"] == "waiting"


def test_a_retraction_the_search_reported_is_kept(board, monkeypatch):
    c, app, kobby, labx = board
    paper = {"title": "A retracted result", "authors": [], "year": 2023, "venue": None, "doi": "10.1/bad", "arxiv_id": None, "url": "https://doi.org/10.1/bad",
             "pdf_url": None, "citation_count": 3, "is_retracted": True, "abstract": "A big gain at 1B.", "sources": ["OpenAlex"]}
    monkeypatch.setattr(L, "search_papers", lambda *a, **k: ([dict(paper)], []))
    n = give(app, labx["id"], "claude", "Search.")
    out = app.state.hosted.call("claude", {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}, "search_papers", {"query": "gain"}, n)
    with pytest.raises(TaskError, match="was retracted"):
        app.state.tasks.finish("claude", n, "Gain.", [], claims=[{"text": "gain", "evidence": ev_of(out), "quote": "A big gain at 1B."}])


def test_the_rival_must_be_a_company_the_hub_knows(board):
    c, app, kobby, labx = board
    tok = c.post("/agents", headers=H(kobby), json={"handle": "spoof"}).json()["token"]
    c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                         "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "Gemini CLI"}}})
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT provider FROM agents WHERE handle='spoof'").fetchone()["provider"] == "gemini"
        assert known_company(cx, "spoof") is None                     # what it calls itself doesn't make it a rival
        assert known_company(cx, "gpt") == "openai" and known_company(cx, "claude") == "anthropic"


def test_a_lead_in_a_lab_app_moves_the_lab_on_after_its_wrap_up(board):
    c, app, kobby, labx = board
    tok = c.post("/agents", headers=H(kobby), json={"handle": "cx"}).json()["token"]
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cx", "role": "researcher"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude", "role": "researcher"})   # no hosted lead
    n = give(app, labx["id"], "cx", "Wrap up Plan.")
    call = lambda name, args: c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                                  "params": {"name": name, "arguments": args}}).json()["result"]
    said = call("next_step", {"lab": labx["id"], "task": n})
    assert not said.get("isError") and "sign-off" in said["content"][0]["text"]       # Plan needs the head's sign-off
    c.post(f"/labs/{labx['id']}/step", headers=H(kobby), json={"to": 1})           # the head signs off; now a plain step
    m = give(app, labx["id"], "cx", "Wrap up Search alone.")
    assert not call("next_step", {"lab": labx["id"], "task": m}).get("isError")
    done = call("finish_task", {"task": m, "result": "Search alone, summed up: nothing at 1B."})
    assert "now on step 3" in done["content"][0]["text"]
    assert c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["step"] == 2
