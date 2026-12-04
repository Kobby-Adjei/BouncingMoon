"""Fixes from a 100-case QA pass, each pinned: a second opinion from another company passes the rival gate for helpers
whose company comes from the app they run (as the app shows it), never for two agents of one company."""
import pytest

from relay.providers import known_company
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give, hyp, opened  # noqa: F401  (board is a fixture)


def helper(c, kobby, handle, provider, app):
    """A helper registered the way the QA seed did: the owner's POST /agents (provider_source stays NULL), then its listener."""
    tok = c.post("/agents", headers=H(kobby), json={"handle": handle, "provider": provider}).json()["token"]
    assert c.put("/agents/me/listener", headers=H(tok), json={"app": app, "machine": "Mac", "release": 13}).status_code == 200
    return tok


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}}).json()["result"]
    assert not r.get("isError"), r["content"][0]["text"]
    return r["content"][0]["text"]


def test_a_helpers_company_is_the_app_it_runs_as_the_app_shows_it(board):
    c, app, kobby, labx = board
    helper(c, kobby, "claude-code-pc", "claude", "claude-code")
    helper(c, kobby, "codex-pc", "codex", "codex")
    helper(c, kobby, "bare-codex", None, "codex")
    helper(c, kobby, "mixed", "gemini", "claude-code")           # its provider says Google, its helper runs Claude Code
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT provider_source FROM agents WHERE handle='codex-pc'").fetchone()[0] is None
        assert known_company(cx, "claude-code-pc") == "anthropic" and known_company(cx, "codex-pc") == "openai"
        assert known_company(cx, "bare-codex") == "openai"
        assert known_company(cx, "mixed") is None                 # two answers: nobody can tell, so no rival on a guess
    seen = {a["handle"]: a for a in c.get("/agents", headers=H(kobby)).json()}
    assert seen["codex-pc"]["company"] == "openai" and seen["claude-code-pc"]["company"] == "anthropic"
    assert seen["mixed"]["company"] is None and seen["kobby"]["company"] is None
    people = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["people"]
    assert people["gpt"]["company"] == "openai" and people["claude"]["company"] == "anthropic"


def _work(c, app, kobby, labx):
    h = hyp(c, kobby, labx, "Short-first helps a 1B model on long documents")
    n = give(app, labx["id"], "claude", "Find evidence.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, "It helps at 1B.", [], finding="supports",
                           claims=[{"text": "Short-first helps at 1B", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points at 1B"}])
    return h, n


def _check(c, app, labx, handle, tok, n):
    k = give(app, labx["id"], handle, "Try to break it.", checks=n)
    mcp(c, tok, "start_task", {"task": k})
    mcp(c, tok, "fetch_url", {"url": "https://example.org/liu", "task": k})
    mcp(c, tok, "finish_task", {"task": k, "verdict": "holds", "result": "Opened the source: it says 2.1 at 1B."})


def test_another_companys_helper_passes_the_rival_gate(board):
    c, app, kobby, labx = board
    tok = helper(c, kobby, "codex-pc", "codex", "codex")
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "codex-pc", "role": "skeptic"})
    h, n = _work(c, app, kobby, labx)
    _check(c, app, labx, "codex-pc", tok, n)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["rival"]["state"] == "pass" and "another company" in x["gates"]["rival"]["says"]


def test_a_same_company_helper_never_counts_as_another_company(board):
    c, app, kobby, labx = board
    tok = helper(c, kobby, "claude-code-pc", "claude", "claude-code")
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude-code-pc", "role": "skeptic"})
    h, n = _work(c, app, kobby, labx)                            # claude (Anthropic) did the work; gpt (OpenAI) is in the lab
    _check(c, app, labx, "claude-code-pc", tok, n)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["rival"]["state"] == "waiting" and x["status"] == "testing"


def test_a_helper_cant_make_itself_a_rival_by_renaming_its_app(board):
    c, app, kobby, labx = board
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": "cc", "app": "claude-code"}).json()
    tok = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex"})                  # says it's Codex now
    c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                         "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "OpenAI Codex"}}})
    with app.state.store.ro() as cx:
        assert known_company(cx, "cc") is None                   # its person said Claude Code: no rival on its own word


# ------------------------------------------------------------------ a drafted test the hub made up is checked before it's locked
from relay.tests.test_ideas import chatlab  # noqa: E402,F401  (a lab whose lead is a chat app: the hub drafts)


def test_a_test_the_hub_guessed_says_which_fields_were_guesses(chatlab):
    c, app, kobby, lab = chatlab
    d = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Gemini hears a running tap better than a dripping one"}).json()
    assert d["status"] == "ready" and d["drafter"] is None and d["guessed"] == ["metric"]       # no metric was named: "score" is a guess
    sure = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Short-first ordering beats random ordering on accuracy"}).json()
    assert sure["guessed"] == []
    e = c.put(f"/idea-drafts/{d['id']}", headers=H(kobby), json={"metric": "correct"}).json()
    assert e["guessed"] == [] and e["fields"]["metric"] == "correct"                            # the person said it: no longer a guess
    # a change in the person's words lands even when nobody else revises it
    x = c.post(f"/idea-drafts/{sure['id']}/change", headers=H(kobby), json={"note": "Use 8 seeds"}).json()
    assert x["fields"]["seeds"] == 8


def test_a_change_the_lead_leaves_out_isnt_lost_and_the_lead_can_be_asked(board):
    c, app, kobby, labx = board
    d = c.post(f"/labs/{labx['id']}/idea-drafts", headers=H(kobby), json={"text": "Gemini hears a running tap better than a dripping one"}).json()
    assert d["status"] == "drafting" and d["drafter"] == "claude"
    app.state.tasks.finish("claude", d["task"], "I'd test it on tap clips.", [])               # an answer with no fields
    x = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()
    assert x["status"] == "ready" and x["guessed"] == ["metric"]
    y = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "Use 8 seeds, and compare against a silence clip."}).json()
    assert y["status"] == "drafting"
    app.state.tasks.finish("claude", y["task"], "Sure.", [])
    z = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()
    assert z["fields"]["seeds"] == 8                                                            # the person's change stands
    w = c.post(f"/idea-drafts/{d['id']}/lead", headers=H(kobby)).json()
    assert w["status"] == "drafting" and w["drafter"] == "claude"
