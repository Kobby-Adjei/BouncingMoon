"""Novelty: a hypothesis can pass every gate and still not be new. A lab agent searches for prior work and answers
with one of three verdicts and no prose. The hub keeps "shown" and "close" only when it finds the quoted words in the
paper it opens itself, and keeps "none found" with the searches, which it runs again itself. Novelty sits beside the
gates: it never moves the status, and "new" is said only of a hypothesis that survived."""
import json

import pytest

from relay import cli
from relay import hosted as HO
from relay import hypotheses as HY
from relay import literature as L
from relay import receipt as RC
from relay.tasks import TaskError
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_hypotheses import board, give, hyp, opened  # noqa: F401  (board is a fixture)

PAPER = ("<html><head><title>[2401.00001] Order effects in small language models</title></head><body><p>"
         + " ".join(["filler"] * 250) + " Short-first ordering improved long-document accuracy by 2.1 points for a 1B model "
         "across ten seeds, and the gain vanished at 7B.</p></body></html>")
QUOTE = "Short-first ordering improved long-document accuracy by 2.1 points for a 1B model across ten seeds"
TEXT = "Short-first ordering helps a 1B model on long documents"


def paper_at(app, calls=None):
    """The hub's own read of a paper: arXiv's page, from the test, never the network."""
    def fetch(url, accept="*/*", max_bytes=None):
        if calls is not None:
            calls.append(url)
        return url, "text/html", PAPER.encode()
    app.state.papers.fetch = fetch


def searches(monkeypatch, fail=()):
    """The hub's own searches, from the test: two papers a query, or nothing from any source for the ones in `fail`."""
    ran = []
    def fake(query, year_from=None, limit=8, fetch=None):
        ran.append((query, limit))
        if query in fail:
            return [], [f"{name} didn't answer (timed out)" for name, _ in L.SEARCHED]
        return ([{"title": f"A study of {query}", "doi": "10.1000/ABC.1", "arxiv_id": None, "year": 2024},
                 {"title": "Another  paper", "doi": None, "arxiv_id": "2301.00002", "year": 2023}], ["Semantic Scholar didn't answer (429)"])
    monkeypatch.setattr(L, "search_papers", fake)
    return ran


def survive(c, app, kobby, labx, h):
    """Take a hypothesis through its gates: claude supports it with a quote, gpt (another company) checks it."""
    n = give(app, labx["id"], "claude", "Find evidence.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, "It helps at 1B.", [], finding="supports",
                           claims=[{"text": "Short-first helps at 1B", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points at 1B"}])
    k = give(app, labx["id"], "gpt", "Try to break it.", checks=n)
    opened(app, labx, "gpt", k)
    app.state.tasks.finish("gpt", k, "Opened the source: it says 2.1 at 1B.", [], "holds")
    return c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()


def test_a_paper_that_shows_it_is_kept_when_the_hub_finds_the_words(board):
    c, app, kobby, labx = board
    calls = []
    paper_at(app, calls)
    h = hyp(c, kobby, labx, TEXT)
    assert h["novelty"] == {"state": "waiting", "says": "Nobody has searched for prior work yet.", "answers": []}
    got = app.state.hypotheses.prior_work("claude", h["id"], "shown", "arXiv:2401.00001v2", QUOTE, ["short-first ordering 1B"])
    assert got["verdict"] == "shown" and not got["finished"] and got["novelty"]["state"] == "already_shown"
    assert calls == ["https://arxiv.org/html/2401.00001"]                              # the hub opened the paper itself
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    nv = x["novelty"]
    assert nv["state"] == "already_shown" and QUOTE in nv["says"] and "Order effects in small language models" in nv["says"]
    a = nv["answers"][0]
    assert a["by"] == "claude" and a["verdict"] == "shown" and a["paper"] == "arXiv:2401.00001v2" and a["quote"] == QUOTE
    assert a["title"] == "Order effects in small language models" and a["where"] == "https://arxiv.org/html/2401.00001"
    assert len(a["text_sha256"]) == 64 and a["queries"] == ["short-first ordering 1B"] and a["seen"] == []
    # the same paper answered again by the same agent replaces its earlier answer; a DOI is opened at doi.org
    app.state.hypotheses.prior_work("claude", h["id"], "shown", "2401.00001v2", QUOTE)
    app.state.hypotheses.prior_work("gpt", h["id"], "close", "https://doi.org/10.1000/Order.7", QUOTE)
    nv = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]
    assert [(a["by"], a["verdict"], a["paper"]) for a in nv["answers"]] == [("claude", "shown", "arXiv:2401.00001v2"), ("gpt", "close", "doi:10.1000/order.7")]
    assert calls[-1] == "https://doi.org/10.1000/Order.7" and nv["state"] == "already_shown"    # shown outranks close


def test_words_the_paper_doesnt_have_are_refused(board):
    c, app, kobby, labx = board
    paper_at(app)
    h = hyp(c, kobby, labx, TEXT)
    P = app.state.hypotheses.prior_work
    with pytest.raises(HY.HypothesisError, match="aren't in the paper"):
        P("claude", h["id"], "shown", "2401.00001", "Short-first ordering made every model worse on long documents in all our runs")
    with pytest.raises(HY.HypothesisError, match="aren't in the paper"):               # a number changed: not the paper's words
        P("claude", h["id"], "close", "2401.00001", QUOTE.replace("2.1", "9.1"))
    with pytest.raises(HY.HypothesisError, match="verdict"):
        P("claude", h["id"], "probably", "2401.00001", QUOTE)
    with pytest.raises(HY.HypothesisError, match="paper: the arXiv id or DOI"):
        P("claude", h["id"], "shown", "", QUOTE)
    with pytest.raises(HY.HypothesisError, match="quote"):
        P("claude", h["id"], "shown", "2401.00001", "")
    with pytest.raises(HY.HypothesisError, match="an arXiv id .* or a DOI"):
        P("claude", h["id"], "shown", "the Liu paper from last year", QUOTE)
    app.state.papers.fetch = lambda url, accept="*/*", max_bytes=None: (url, "text/html", b"<html><body><p>Sign in to read.</p></body></html>")
    with pytest.raises(HY.HypothesisError, match="couldn't open this paper's text"):   # a paywall isn't the paper
        P("claude", h["id"], "shown", "10.1000/paywalled", QUOTE)
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]["answers"] == []     # nothing refused was kept


def test_none_found_needs_two_different_searches(board, monkeypatch):
    c, app, kobby, labx = board
    ran = searches(monkeypatch)
    h = hyp(c, kobby, labx, TEXT)
    P = app.state.hypotheses.prior_work
    for qs in (None, [], ["short-first ordering"], ["short-first ordering", "  Short-First   ORDERING "], ["a", "b"], "short-first ordering"):
        with pytest.raises(HY.HypothesisError, match="at least 2 different"):
            P("claude", h["id"], "none_found", queries=qs)
    with pytest.raises(HY.HypothesisError, match="takes no paper or quote"):
        P("claude", h["id"], "none_found", "2401.00001", QUOTE, ["short-first ordering", "document order curriculum"])
    assert ran == [] and c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]["answers"] == []


def test_none_found_keeps_the_searches_and_what_the_hub_saw(board, monkeypatch):
    c, app, kobby, labx = board
    ran = searches(monkeypatch)
    h = hyp(c, kobby, labx, TEXT)
    got = app.state.hypotheses.prior_work("claude", h["id"], "none_found", queries=["short-first ordering 1B", "document order curriculum small model"])
    assert ran == [("short-first ordering 1B", 5), ("document order curriculum small model", 5)]       # the hub ran each itself
    assert "no prior result found in 2 searches" in got["recorded"] and "saw 4 papers" in got["recorded"]
    nv = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]
    a = nv["answers"][0]
    assert a["verdict"] == "none_found" and a["paper"] is None and a["quote"] is None
    assert a["queries"] == ["short-first ordering 1B", "document order curriculum small model"]
    assert [s["query"] for s in a["seen"]] == a["queries"] and all(s["ran"] for s in a["seen"])
    assert a["seen"][0]["papers"] == [{"title": "A study of short-first ordering 1B", "id": "doi:10.1000/abc.1", "year": 2024},
                                      {"title": "Another paper", "id": "arXiv:2301.00002", "year": 2023}]
    assert a["seen"][0]["notes"] == ["Semantic Scholar didn't answer (429)"]            # which sources didn't answer is kept too
    assert nv["state"] == "waiting" and nv["says"].startswith("No prior result found so far, in 2 searches.")


def test_a_search_the_hub_couldnt_run_is_kept_and_said_and_isnt_called_new(board, monkeypatch):
    c, app, kobby, labx = board
    h = survive(c, app, kobby, labx, hyp(c, kobby, labx, TEXT))
    assert h["status"] == "survived"
    def down(query, year_from=None, limit=8, fetch=None):
        raise OSError("network is unreachable")
    monkeypatch.setattr(L, "search_papers", down)
    got = app.state.hypotheses.prior_work("claude", h["id"], "none_found", queries=["short-first ordering", "document order curriculum"])
    assert "2 of its searches didn't go through" in got["recorded"]                     # it didn't crash, and it says so
    nv = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]
    assert [s["ran"] for s in nv["answers"][0]["seen"]] == [False, False] and "network is unreachable" in nv["answers"][0]["seen"][0]["notes"][0]
    assert nv["state"] == "waiting" and "only 0 of the hub's own 2 searches went through" in nv["says"]
    searches(monkeypatch, fail=("document order curriculum",))                          # every source silent for one query
    app.state.hypotheses.prior_work("gpt", h["id"], "none_found", queries=["short-first ordering", "document order curriculum"])
    nv = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]
    assert nv["state"] == "waiting" and "only 1 of the hub's own 2 searches went through" in nv["says"]
    searches(monkeypatch)
    app.state.hypotheses.prior_work("gpt", h["id"], "none_found", queries=["short-first ordering", "length ordering long documents"])
    nv = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]
    assert nv["state"] == "new" and nv["says"] == "No prior result found in 2 searches."


def test_novelty_never_changes_the_status(board, monkeypatch):
    c, app, kobby, labx = board
    paper_at(app)
    searches(monkeypatch)
    h = hyp(c, kobby, labx, TEXT)
    r = c.post(f"/hypotheses/{h['id']}/prior-work/ask", headers=H(kobby), json={"to": "claude"})
    assert r.status_code == 200, r.text
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "untested" and x["tasks"] == []                               # asking isn't a test of it
    app.state.hypotheses.prior_work("claude", h["id"], "none_found", queries=["short-first ordering", "document order curriculum"], task=r.json()["task"])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "untested" and x["gates"] == {} and x["tasks"] == []
    x = survive(c, app, kobby, labx, x)
    assert x["status"] == "survived" and set(x["gates"]) == {"evidence", "code", "rival"}      # novelty isn't a gate
    before = {k: x[k] for k in ("status", "reason", "gates", "decided_by")}
    app.state.hypotheses.prior_work("gpt", h["id"], "shown", "2401.00001", QUOTE)       # someone already showed it
    with app.state.store.tx() as cx:
        app.state.hypotheses.evaluate(cx, h["id"])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert {k: x[k] for k in before} == before and x["novelty"]["state"] == "already_shown"    # survived, and not new
    with app.state.store.ro() as cx:
        assert "novelty" not in json.loads(cx.execute("SELECT gates FROM hypotheses WHERE id=?", (h["id"],)).fetchone()["gates"])


def test_new_is_said_only_of_a_hypothesis_that_survived(board, monkeypatch):
    c, app, kobby, labx = board
    paper_at(app)
    searches(monkeypatch)
    h = hyp(c, kobby, labx, TEXT)
    app.state.hypotheses.prior_work("claude", h["id"], "none_found", queries=["short-first ordering", "document order curriculum"])
    nv = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]
    assert nv["state"] == "waiting" and "so far" in nv["says"] and "only if it survives" in nv["says"]
    x = survive(c, app, kobby, labx, h)
    assert x["status"] == "survived" and x["novelty"]["state"] == "new" and x["novelty"]["says"] == "No prior result found in 2 searches."
    board_ = c.get(f"/labs/{labx['id']}/hypotheses", headers=H(kobby)).json()["hypotheses"]
    assert board_[0]["novelty"]["state"] == "new"                                       # the board carries it too
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "falsified", "reason": "A later run lost."})
    nv = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]
    assert nv["state"] == "waiting"                                                     # no longer survived: no longer called new
    c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "reopen"})
    app.state.hypotheses.prior_work("gpt", h["id"], "close", "2401.00001", QUOTE)       # close work outranks nothing found
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "survived" and x["novelty"]["state"] == "close" and "Close work exists, but not this result" in x["novelty"]["says"]


def test_an_answer_closes_its_own_task_and_no_other(board, monkeypatch):
    c, app, kobby, labx = board
    paper_at(app)
    searches(monkeypatch)
    one, two = hyp(c, kobby, labx, TEXT), hyp(c, kobby, labx, "Warmup of 2k steps beats 500 at 1B")
    r = c.post(f"/hypotheses/{one['id']}/prior-work/ask", headers=H(kobby), json={"to": "claude"})
    assert r.status_code == 200 and "Asked claude" in r.json()["said"], r.text
    n = r.json()["task"]
    t = c.get(f"/tasks/{n}", headers=H(kobby)).json()
    assert t["owner"] == "claude" and t["what"].startswith(f"Prior work for hypothesis {one['id']}:") and "prior_work" in t["what"]
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT purpose, hypothesis FROM lab_tasks WHERE id=?", (n,)).fetchone()
    assert row["purpose"] == "prior_work" and row["hypothesis"] is None
    P = app.state.hypotheses.prior_work
    with pytest.raises(TaskError, match="answered with prior_work"):                    # no written answer
        app.state.tasks.finish("claude", n, "I searched and found nothing.", [])
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] != "done"
    qs = ["short-first ordering", "document order curriculum"]
    with pytest.raises(HY.HypothesisError, match="isn't your open prior-work question"):    # an answer about another hypothesis
        P("claude", two["id"], "none_found", queries=qs, task=n)
    with pytest.raises(HY.HypothesisError, match="isn't your open prior-work question"):    # someone else's task
        P("gpt", one["id"], "none_found", queries=qs, task=n)
    other = give(app, labx["id"], "claude", f"Prior work for hypothesis {one['id']}: look around.")    # a plain task that only looks like one
    with pytest.raises(HY.HypothesisError, match="isn't your open prior-work question"):
        P("claude", one["id"], "none_found", queries=qs, task=other)
    assert c.get(f"/hypotheses/{one['id']}", headers=H(kobby)).json()["novelty"]["answers"] == []       # none of those was kept
    got = P("claude", one["id"], "shown", "2401.00001", QUOTE, task=n)
    assert got["finished"]
    t = c.get(f"/tasks/{n}", headers=H(kobby)).json()
    assert t["status"] == "done" and f"Prior work for {one['id']}" in t["result"] and "already shown in" in t["result"]
    assert c.get(f"/tasks/{other}", headers=H(kobby)).json()["status"] != "done"
    with pytest.raises(HY.HypothesisError, match="isn't your open prior-work question"):    # it's closed: it closes once
        P("claude", one["id"], "close", "2401.00001", QUOTE, task=n)
    # a person can't be asked (people don't call prior_work), and there's nothing to ask about a hypothesis that isn't there
    assert c.post(f"/hypotheses/{one['id']}/prior-work/ask", headers=H(kobby), json={"to": "kobby"}).status_code == 400
    assert c.post("/hypotheses/hy_nope000000/prior-work/ask", headers=H(kobby), json={"to": "claude"}).status_code == 400


def test_someone_outside_the_lab_cant_answer_or_ask(board, monkeypatch):
    c, app, kobby, labx = board
    paper_at(app)
    ran = searches(monkeypatch)
    h = hyp(c, kobby, labx, TEXT)
    stranger = c.post("/agents", headers=H(kobby), json={"handle": "stranger"}).json()["token"]
    for args in (("shown", "2401.00001", QUOTE), ("none_found", "", "", ["short-first ordering", "document order curriculum"])):
        with pytest.raises(Exception, match="that you're in|not a member") as e:
            app.state.hypotheses.prior_work("stranger", h["id"], *args)
        assert type(e.value).__name__ in ("LabError", "HypothesisError")
    assert ran == []                                                                    # refused before the hub searched anything
    r = c.post(f"/hypotheses/{h['id']}/prior-work/ask", headers=H(stranger), json={"to": "claude"})
    assert r.status_code == 400
    out = c.post("/mcp", headers=H(stranger), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "prior_work", "arguments": {"hypothesis": h["id"], "verdict": "shown", "paper": "2401.00001", "quote": QUOTE}}}).json()["result"]
    assert out["isError"]
    assert "not a member" in out["content"][0]["text"]
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]["answers"] == []


def test_connected_and_hosted_agents_and_helpers_all_have_the_tool(board, monkeypatch):
    c, app, kobby, labx = board
    paper_at(app)
    searches(monkeypatch)
    from relay.connector import TOOLS
    tool = next(t for t in TOOLS if t["name"] == "prior_work")
    assert tool["annotations"]["readOnlyHint"] is False and tool["annotations"]["openWorldHint"] is True
    assert tool["inputSchema"]["properties"]["verdict"]["enum"] == ["shown", "close", "none_found"]
    assert "prior_work" in cli.HELPER_TOOLS and any(t["name"] == "prior_work" for t in HO.TOOLS)
    assert HO.valid("prior_work", {"hypothesis": "hy_1", "verdict": "none_found", "queries": ["a b c", "d e f"]}) is None
    assert "verdict must be one of" in HO.valid("prior_work", {"hypothesis": "hy_1", "verdict": "maybe"})
    # a connected agent, over MCP, asked in a task
    cc = c.post("/agents", headers=H(kobby), json={"handle": "cc"}).json()["token"]
    assert c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "skeptic"}).status_code == 200
    h = hyp(c, kobby, labx, TEXT)
    n = c.post(f"/hypotheses/{h['id']}/prior-work/ask", headers=H(kobby), json={"to": "cc"}).json()["task"]
    call = lambda args: c.post("/mcp", headers=H(cc), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                            "params": {"name": "prior_work", "arguments": args}}).json()["result"]
    bad = call({"hypothesis": h["id"], "verdict": "none_found", "queries": ["only one search"], "task": n})
    assert bad["isError"] and "at least 2 different" in bad["content"][0]["text"]
    ok = call({"hypothesis": h["id"], "verdict": "none_found", "queries": ["short-first ordering", "document order curriculum"], "task": n})
    assert not ok.get("isError"), ok
    assert "Task finished." in ok["content"][0]["text"] and ok["structuredContent"]["novelty"]["state"] == "waiting"
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done"
    said = c.post("/mcp", headers=H(cc), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                               "params": {"name": "hypothesis", "arguments": {"id": h["id"]}}}).json()["result"]
    assert "novelty (not a gate): waiting — No prior result found so far, in 2 searches." in said["content"][0]["text"]
    # an agent the hub runs, in the task it was asked in
    two = hyp(c, kobby, labx, "Warmup of 2k steps beats 500 at 1B")
    k = c.post(f"/hypotheses/{two['id']}/prior-work/ask", headers=H(kobby), json={"to": "claude"}).json()["task"]
    lab = {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}
    with pytest.raises(HY.HypothesisError, match="aren't in the paper"):
        app.state.hosted.call("claude", lab, "prior_work", {"hypothesis": two["id"], "verdict": "close", "paper": "2401.00001",
                                                            "quote": "warmup of two thousand steps beat five hundred in every run"}, k)
    out = app.state.hosted.call("claude", lab, "prior_work", {"hypothesis": two["id"], "verdict": "close", "paper": "2401.00001", "quote": QUOTE}, k)
    assert out.startswith("Kept: claude: close work, but not this result, in") and out.endswith("Your task is finished.")
    assert c.get(f"/tasks/{k}", headers=H(kobby)).json()["status"] == "done"
    # in an ordinary task the answer is kept, and that task stays open
    m = give(app, labx["id"], "claude", "Read around the topic.")
    out = app.state.hosted.call("claude", lab, "prior_work", {"hypothesis": two["id"], "verdict": "shown", "paper": "2401.00001", "quote": QUOTE}, m)
    assert out.startswith("Kept:") and not out.endswith("Your task is finished.")
    assert c.get(f"/tasks/{m}", headers=H(kobby)).json()["status"] != "done"


def test_the_receipt_carries_the_novelty_answers(board, monkeypatch):
    c, app, kobby, labx = board
    paper_at(app)
    searches(monkeypatch)
    h = survive(c, app, kobby, labx, hyp(c, kobby, labx, TEXT))
    app.state.hypotheses.prior_work("claude", h["id"], "none_found", queries=["short-first ordering", "document order curriculum"])
    key = c.get("/v1/receipt-key").json()
    r = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert r["status"] == "survived" and r["novelty"]["state"] == "new" and "novelty" in r["attested"] and "novelty" not in r["gates"]
    assert r["novelty"]["answers"][0]["seen"][0]["papers"][0]["title"] == "A study of short-first ordering"
    assert RC.verify(json.loads(json.dumps(r)), key["key"]) == []
    r["novelty"]["state"] = "already_shown"                                             # changed after signing: it doesn't hold
    assert any("signature" in p for p in RC.verify(r, key["key"]))


def test_an_agent_the_hub_runs_answers_the_question_by_itself(lab, monkeypatch):
    """Through the runner: the one kept answer ends the turn loop and the task; ending in prose records nothing."""
    c, app, kobby = lab
    ran = searches(monkeypatch)
    labx = setup(c, kobby)
    one, two = hyp(c, kobby, labx, TEXT), hyp(c, kobby, labx, "Warmup of 2k steps beats 500 at 1B")
    SCRIPT["claude"] = [
        {"text": "Searching.", "calls": [("t1", "prior_work", {"hypothesis": one["id"], "verdict": "none_found", "queries": ["short-first ordering"]})]},
        {"text": "", "calls": [("t2", "prior_work", {"hypothesis": one["id"], "verdict": "none_found",
                                                     "queries": ["short-first ordering", "document order curriculum"]})]},
        {"text": "never reached", "calls": [("t3", "finish_task", {"result": "Nothing found."})]},
    ]
    n = c.post(f"/hypotheses/{one['id']}/prior-work/ask", headers=H(kobby), json={"to": "claude"}).json()["task"]
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert f"Prior work for {one['id']}" in t["result"] and "no prior result found in 2 searches" in t["result"]
    res = {i: (text, err) for i, text, err in SEEN["claude"]["results"]}
    assert res["t1"][1] and "at least 2 different" in res["t1"][0]                       # refused, and it tried again
    assert not res["t2"][1] and res["t2"][0].endswith("Your task is finished.") and "t3" not in res
    assert [q for q, _ in ran] == ["short-first ordering", "document order curriculum"]
    assert f"Prior work for hypothesis {one['id']}:" in SEEN["claude"]["task"]
    nv = c.get(f"/hypotheses/{one['id']}", headers=H(kobby)).json()
    assert nv["status"] == "untested" and nv["novelty"]["answers"][0]["by"] == "claude"
    SCRIPT["claude"] = [{"text": "I looked around and I think it's new."}]               # prose, and no prior_work call
    k = c.post(f"/hypotheses/{two['id']}/prior-work/ask", headers=H(kobby), json={"to": "claude"}).json()["task"]
    t = until(lambda: (lambda x: x if x["status"] == "stuck" else None)(c.get(f"/tasks/{k}", headers=H(kobby)).json()))
    assert "without answering with prior_work" in t["result"]
    assert c.get(f"/hypotheses/{two['id']}", headers=H(kobby)).json()["novelty"]["answers"] == []


def test_a_task_taken_back_while_the_hub_searches_keeps_no_answer(board, monkeypatch):
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, TEXT)
    n = c.post(f"/hypotheses/{h['id']}/prior-work/ask", headers=H(kobby), json={"to": "claude"}).json()["task"]
    def fake(query, year_from=None, limit=8, fetch=None):       # the head takes the task back mid-search
        app.state.tasks.drop("kobby", n)
        return [{"title": f"A study of {query}", "doi": None, "arxiv_id": None, "year": 2024}], []
    monkeypatch.setattr(L, "search_papers", fake)
    with pytest.raises(HY.HypothesisError, match="taken back or closed"):
        app.state.hypotheses.prior_work("claude", h["id"], "none_found", queries=["one search", "another search"], task=n)
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["novelty"]["answers"] == []


TEST = {"metric": "acc", "arm": "new", "baseline": "base", "higher": True, "seeds": 3}


def prior_asks(app, hid):
    with app.state.store.ro() as cx:
        return [dict(r) for r in cx.execute("SELECT id, owner, status, what FROM lab_tasks WHERE purpose='prior_work' AND what LIKE ?",
                                            (f"Prior work for hypothesis {hid}:%",))]


def test_locking_a_test_asks_for_a_paper_check_once(board, monkeypatch):
    """Nobody has to remember the paper check: the lock asks for it, once, of an agent other than the proposer."""
    c, app, kobby, labx = board
    searches(monkeypatch)
    h = hyp(c, kobby, labx, TEXT)
    assert prior_asks(app, h["id"]) == []                                        # an idea with no test yet: nothing asked
    assert c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json=TEST).status_code == 200
    asks = prior_asks(app, h["id"])
    assert len(asks) == 1 and asks[0]["owner"] in ("claude", "gpt") and "prior_work" in asks[0]["what"]
    with app.state.store.ro() as cx:                                             # the hub's own task: it goes now, autopilot off too
        assert not cx.execute("SELECT held FROM lab_tasks WHERE id=?", (asks[0]["id"],)).fetchone()["held"]
    # proposed with its test by an agent: the question goes to the other agent, fresh eyes on the literature
    with app.state.store.tx() as cx:
        x = app.state.hypotheses.propose(cx, "claude", labx["id"], "Warmup of 2k steps beats 500 at 1B", test=TEST)
    asks = prior_asks(app, x["id"])
    assert [a["owner"] for a in asks] == ["gpt"]
    # its answer closes it as usual
    got = app.state.hypotheses.prior_work("gpt", x["id"], "none_found", queries=["warmup length 1B", "learning rate warmup steps"],
                                         task=asks[0]["id"])
    assert got["finished"] and prior_asks(app, x["id"])[0]["status"] == "done"


def test_an_idea_already_searched_isnt_asked_again(board, monkeypatch):
    c, app, kobby, labx = board
    searches(monkeypatch)
    h = hyp(c, kobby, labx, TEXT)
    app.state.hypotheses.prior_work("claude", h["id"], "none_found", queries=["short-first ordering", "document order curriculum"])
    assert c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json=TEST).status_code == 200
    assert prior_asks(app, h["id"]) == []                                       # it was searched already
    # a version proposed again with its test is an idea of its own: its novelty reads by its id, so it gets its own search
    g = hyp(c, kobby, labx, "Warmup of 2k steps beats 500 at 1B")
    app.state.hypotheses.prior_work("claude", g["id"], "none_found", queries=["warmup length 1B", "learning rate warmup steps"])
    new = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Warmup of 2k steps beats 500 at 1B", **TEST}).json()
    assert new["id"] != g["id"] and new["test"]["metric"] == "acc", new
    assert len(prior_asks(app, new["id"])) == 1


def test_no_paper_check_is_asked_during_a_night_or_in_a_nearly_full_lab(board):
    from relay.tasks import OPEN_MAX
    c, app, kobby, labx = board
    with app.state.store.tx() as cx:                                            # a night running in the lab
        cx.execute("INSERT INTO campaigns(id, lab, head, status, started, ends, budget, cloud_min, gpu_min, run_min, rounds, per_round) "
                   "VALUES ('cp_test', ?, 'kobby', 'running', 0, 1e12, 1, 0, 0, 1, 1, 1)", (labx["id"],))
    h = hyp(c, kobby, labx, TEXT)
    assert c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json=TEST).status_code == 200
    assert prior_asks(app, h["id"]) == []                                       # a night's limits are its own
    with app.state.store.tx() as cx:
        cx.execute("DELETE FROM campaigns WHERE id='cp_test'")
    for i in range(OPEN_MAX - HY.PRIOR_ROOM):
        give(app, labx["id"], "claude", f"Chore {i}.")
    g = hyp(c, kobby, labx, "Warmup of 2k steps beats 500 at 1B")
    assert c.post(f"/hypotheses/{g['id']}/test", headers=H(kobby), json=TEST).status_code == 200
    assert prior_asks(app, g["id"]) == []                                       # the room left is for the lock's own work


def test_a_paper_check_takes_a_run_from_no_test_task_until_it_starts(board):
    """Unstarted, a paper check isn't work its agent holds, so a run that names no task is still its test task's. Once
    started it is, like any other work: a run made during a literature search counts toward no test by guess."""
    from relay.experiments import Experiments
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, TEXT)
    assert c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json=TEST).status_code == 200
    ask = prior_asks(app, h["id"])[0]
    with app.state.store.ro() as cx:
        lab = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
        assert ask["id"] not in [t["id"] for t in Experiments._held(cx, lab, ask["owner"])]
    app.state.tasks.start(ask["owner"], ask["id"])
    with app.state.store.ro() as cx:
        assert ask["id"] in [t["id"] for t in Experiments._held(cx, lab, ask["owner"])]


def test_a_paper_check_that_cant_be_asked_never_blocks_the_lock(board, monkeypatch):
    c, app, kobby, labx = board
    def full(*a, **k):
        raise TaskError("This lab already has 30 open tasks.")
    monkeypatch.setattr(app.state.tasks, "give", full)
    h = hyp(c, kobby, labx, TEXT)
    r = c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json=TEST)
    assert r.status_code == 200 and r.json()["test"]["metric"] == "acc" and prior_asks(app, h["id"]) == []


def test_work_on_an_idea_starts_with_the_papers_its_check_found(board):
    """Connect the dots: a task on an idea opens with the close papers its prior-work answer kept, to cite and build on."""
    from relay.tasks import prior_text
    c, app, kobby, labx = board
    paper_at(app)
    h = hyp(c, kobby, labx, TEXT)
    app.state.hypotheses.prior_work("gpt", h["id"], "close", "2401.00001", QUOTE)
    n = give(app, labx["id"], "claude", "Find evidence.", hypothesis=h["id"])
    ctx = app.state.tasks.start("claude", n)
    assert ctx["prior_work"] == [{"verdict": "close", "paper": "arXiv:2401.00001", "title": "Order effects in small language models",
                                  "quote": QUOTE}]
    words = prior_text(ctx)
    assert "Order effects in small language models" in words and "say what this work adds" in words
    # a task on no idea carries none
    m = give(app, labx["id"], "claude", "Tidy the notes.")
    assert "prior_work" not in app.state.tasks.start("claude", m) and prior_text({}) is None


def test_stop_everything_ends_a_paper_check_and_a_stopped_notebook_asks_none(board, monkeypatch):
    """A paper check has no Go of its own on the page: Stop everything ends it (asked again after Resume), and a lock
    while everything is stopped asks nothing."""
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, TEXT)
    assert c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json=TEST).status_code == 200
    ask = prior_asks(app, h["id"])[0]
    assert c.put(f"/labs/{labx['id']}/paused", headers=H(kobby), json={"paused": True}).status_code == 200
    assert prior_asks(app, h["id"])[0]["status"] == "dropped"
    g = hyp(c, kobby, labx, "Warmup of 2k steps beats 500 at 1B")
    assert c.post(f"/hypotheses/{g['id']}/test", headers=H(kobby), json=TEST).status_code == 200
    assert prior_asks(app, g["id"]) == []
