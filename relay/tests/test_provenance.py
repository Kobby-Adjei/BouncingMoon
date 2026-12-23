"""Provenance: a finding leaves a trail back to where it came from, and the hub checks the trail is real. Quotes are
found in what was actually opened (allowing for what PDFs do to text), a changed number or a flipped "not" is caught,
a paywalled paper can be cited from its abstract (and says so), numbers point at the run that printed them, a check
only holds if the checker opened the sources itself, and a run can be run again exactly."""
import json

import pytest

from relay import literature as L
from relay import provenance as P
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_research import ARXIV, OPENALEX

PAGE = (b"<html><head><title>Liu 2024: Curriculum by length</title></head><body><p>We trained ten seeds. The curric-\n"
        b"ulum did not improve accuracy on long documents at 3B: the gain was 0.3 points, within the seed spread of 1.4.</p></body></html>")


def test_quotes_are_found_the_way_pdfs_mangle_them():
    pdf = "We find that the curric-\nulum eﬀect is small: the ﬁnal improvement (0.3 ± 0.1)\n  is within one standard\ndeviation."
    assert P.match("the curriculum effect is small", pdf)[0] == 1.0                      # hyphen split, ligature
    score, s, e = P.match("the final improvement (0.3 ± 0.1) is within one standard deviation", pdf)
    assert score == 1.0 and pdf[s:e].startswith("the ﬁnal") and pdf[s:e].endswith("deviation")
    assert P.match("the effect is huge at 1B", pdf)[0] < 0.9           # under version 4's 90% bar too
    assert P.match("0.3", pdf)[0] == 1.0 and P.match("0.4", pdf)[0] == 0.0                # short quotes match exactly
    src = "the curriculum did not improve accuracy on long documents; the gain was 0.3 points"
    assert P.faithful("the curriculum did improve accuracy on long documents; the gain was 0.3 points", src)   # "not" dropped
    assert P.faithful("the curriculum did not improve accuracy on long documents; the gain was 0.4 points", src)
    assert P.faithful(src, src) is None


def web(monkeypatch):
    def get(url, **kw):
        if "openalex" in url:
            return url, "application/json", json.dumps(OPENALEX).encode()
        if "arxiv.org/api" in url or "export.arxiv" in url:
            return url, "application/atom+xml", ARXIV
        if "semanticscholar" in url:
            return url, "application/json", b'{"data": []}'
        return url, "text/html", PAGE
    monkeypatch.setattr(L, "get", get)


def ev_of(text):
    import re
    return re.search(r"ev_[0-9a-f]{10}", text).group()


def done(c, kobby, n):
    return until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))


def test_a_researcher_backs_its_finding_and_a_bad_quote_is_sent_back(lab, monkeypatch):
    c, app, kobby = lab
    web(monkeypatch)
    labx = setup(c, kobby)
    good = "The curriculum did not improve accuracy on long documents at 3B: the gain was 0.3 points"
    SCRIPT["claude"] = [
        {"calls": [("u", "fetch_url", {"url": "https://doi.org/10.1000/len.2024"})]},
        {"calls": [("f", "finish_task", {"result": "No gain at 3B.", "claims": [   # filled in below once the evidence id is known
            {"text": "No gain at 3B", "kind": "source", "evidence": "EV", "quote": "the curriculum improved accuracy at 3B by 2 points"}]})]},
        {"calls": [("f2", "finish_task", {"result": "No gain at 3B.", "claims": [
            {"text": "Short-first gives no gain at 3B", "kind": "source", "evidence": "EV", "quote": good},
            {"text": "So it likely won't help at 1B either", "kind": "inference"}]})]}]
    from relay.tests import test_hosted as TH     # the scripted model cites the evidence id the hub just gave it
    real_results = TH.FakeChat.results
    def results(self, outs, pics=None):
        real_results(self, outs, pics)
        for _, text, _ in outs:
            if text.startswith("Evidence ev_"):
                eid = ev_of(text)
                for t in self.turns:
                    for _, name, args in t.get("calls", []):
                        for cl in args.get("claims", []):
                            if cl.get("evidence") == "EV":
                                cl["evidence"] = eid
    monkeypatch.setattr(TH.FakeChat, "results", results)
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Find the 3B result."}).json()["task"]["id"]
    t = done(c, kobby, n)
    assert t["status"] == "done", t["result"]
    refused = next(text for i, text, err in SEEN["claude"]["results"] if i == "f")
    assert "the quote isn't in ev_" in refused and "closest passage" in refused          # sent back, with the real words
    cs = c.get(f"/tasks/{n}/claims", headers=H(kobby)).json()
    assert [x["status"] for x in cs] == ["verified", "inference"]
    assert cs[0]["evidence"]["url"] == "https://doi.org/10.1000/len.2024" and "The curriculum did not" in cs[0]["context"]["match"]   # "curric-\nulum" in the page
    assert "claims in finish_task" in SEEN["claude"]["system"]


def test_a_paywalled_paper_is_cited_from_its_abstract(lab, monkeypatch):
    c, app, kobby = lab
    web(monkeypatch)
    labx = setup(c, kobby)
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Search."}).json()["task"]["id"]
    lab_row = {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}
    out = app.state.hosted.call("claude", lab_row, "search_papers", {"query": "curriculum"}, n)
    eid = ev_of(out)
    with app.state.store.tx() as cx:
        got = app.state.provenance.check_claims(cx, labx["id"], [{"text": "Short-first helps", "evidence": eid, "quote": "Short first helps."}])
    assert got[0]["status"] == "abstract" and P.STATUS_WORDS["abstract"].startswith("Checked against the abstract")


def test_a_number_points_at_the_run_that_printed_it(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    # a connected agent: nothing runs it but this test (a hosted one raced it: its failed turn ended the task, and the
    # sweep closed the task's machine under the run, which then found no cell.py and exited with code 2)
    c.post("/agents", headers=H(kobby), json={"handle": "cc"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "researcher"})
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Compute."}).json()["task"]["id"]
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    out = app.state.hosted.call("cc", lab_row, "run_code", {"code": "print('mean', 41.2)"}, n)
    eid = ev_of(out)
    prov = app.state.provenance
    with app.state.store.tx() as cx:
        assert prov.check_claims(cx, labx["id"], [{"text": "The mean is 41.2", "kind": "run", "evidence": eid, "quote": "mean 41.2"}])[0]["status"] == "run"
        with pytest.raises(P.ClaimError, match="isn't in"):
            prov.check_claims(cx, labx["id"], [{"text": "The mean is 41.3", "kind": "run", "evidence": eid, "quote": "mean 41.3"}])
        with pytest.raises(P.ClaimError, match="isn't evidence in this lab"):
            prov.check_claims(cx, labx["id"], [{"text": "x", "kind": "source", "evidence": "ev_nope", "quote": "x y z"}])
    app.state.cloud.close(n)


def test_a_check_holds_only_on_sources_the_checker_opened(lab, monkeypatch):
    c, app, kobby = lab
    app.state.hosted.start_workers = False     # the test plays both agents: a hosted worker taking the check first marked it stuck
    web(monkeypatch)
    labx = setup(c, kobby)
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "openai", "key": "sk-openai-test-123"}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "gpt", "role": "fact-checker"})
    lid, lab_row = labx["id"], {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}
    hosted, tasks = app.state.hosted, app.state.tasks
    with app.state.store.tx() as cx:            # the test plays both agents (hosted workers are off above)
        n = tasks.give(cx, "kobby", lid, "claude", "Find it.")["task"]["id"]
    eid = ev_of(hosted.call("claude", lab_row, "fetch_url", {"url": "https://doi.org/10.1000/len.2024"}, n))
    tasks.finish("claude", n, "No gain at 3B.", [], claims=[{"text": "No gain at 3B", "evidence": eid, "quote": "did not improve accuracy on long documents at 3B: the gain was 0.3 points"}])
    with app.state.store.tx() as cx:
        k = tasks.give(cx, "kobby", lid, "gpt", "Check it.", checks=n)["task"]["id"]
    from relay.tasks import TaskError
    with pytest.raises(TaskError, match="Open each cited source and run in this task first"):
        tasks.finish("gpt", k, "Looks right.", [], "holds")                          # it didn't open anything
    hosted.call("gpt", lab_row, "fetch_url", {"url": "https://doi.org/10.1000/len.2024"}, k)
    tasks.finish("gpt", k, "Opened it: it says 0.3, within the spread.", [], "holds")
    cs = c.get(f"/tasks/{n}/claims", headers=H(kobby)).json()
    assert cs[0]["checks"] == [{"by": "gpt", "verdict": "holds", "task": k, "evidence": cs[0]["checks"][0]["evidence"]}]
    token = c.post(f"/labs/{lid}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text
    # the quote the hub found, marked as the app marks it, and the checker who opened the source too
    assert "<mark>The curriculum did not improve accuracy on long documents at 3B: the gain was 0.3 points" in page and "quotes found in the sources" in page and "gpt opened it too: holds" in page


def test_an_outside_agent_backs_its_finding_too(lab, monkeypatch):
    c, app, kobby = lab
    web(monkeypatch)
    labx = setup(c, kobby)
    codex = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "codex", "role": "researcher"})
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "codex", "what": "Find it."}).json()["task"]["id"]
    call = lambda name, args: c.post("/mcp", headers=H(codex), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                                    "params": {"name": name, "arguments": args}}).json()["result"]
    got = call("fetch_url", {"url": "https://doi.org/10.1000/len.2024", "task": n})
    eid = ev_of(got["content"][0]["text"])
    bad = call("finish_task", {"task": n, "result": "x", "claims": [{"text": "x", "evidence": eid, "quote": "a gain of 5 points"}]})
    assert bad.get("isError") and "isn't in" in bad["content"][0]["text"]
    # a part of a sentence that says "not" must keep the "not" (gates version 5): the gain alone reads as a finding
    part = call("finish_task", {"task": n, "result": "No gain.", "claims": [{"text": "No gain", "evidence": eid, "quote": "within the seed spread of 1.4"}]})
    assert part.get("isError") and "negation" in part["content"][0]["text"] and f"{eid}#s2" in part["content"][0]["text"]
    ok = call("finish_task", {"task": n, "result": "No gain.", "claims": [{"text": "No gain", "evidence": f"{eid}#s2"}]})
    assert not ok.get("isError")
    assert c.get(f"/tasks/{n}/claims", headers=H(kobby)).json()[0]["status"] == "verified"


def test_run_again_uses_the_exact_files_and_says_if_the_output_changed(lab):
    import time
    c, app, kobby = lab
    labx = setup(c, kobby)
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    def share(text):
        art = c.post("/artifacts", params={"name": "scores.csv", "mime": "text/csv"}, content=text.encode(), headers=H(kobby)).json()["id"]
        mid = c.post(f"/labs/{labx['id']}/files", headers=H(kobby), json={"artifact": art}).json()["id"]
        app.state.files.run_once()
    share("s\n40\n42\n")
    c.post("/agents", headers=H(kobby), json={"handle": "cc"})                       # a connected agent: nothing runs it but this test
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "member"})
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Average."}).json()["task"]["id"]
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    cloud = app.state.cloud
    cloud.run_code("cc", lab_row, n, "rows = open('data/scores.csv').read().split()[1:]\nopen('mean.txt','w').write(str(sum(map(int, rows)) / len(rows)))")
    cloud.run_code("cc", lab_row, n, "print('mean', open('mean.txt').read())")       # reads what the first call wrote
    cloud.close(n)
    share("s\n10\n10\n")                                                                   # a newer scores.csv: the rerun must not use it
    runs = c.get(f"/tasks/{n}/code", headers=H(kobby)).json()
    assert runs[1]["stdout"].strip() == "mean 41.0" and runs[1]["inputs"][0]["name"] == "scores.csv"
    assert c.post(f"/code-runs/{runs[1]['id']}/rerun", headers=H(kobby)).json()["status"] == "running"
    again = until(lambda: (lambda x: x if x and x["status"] != "running" else None)(c.get(f"/tasks/{n}/code", headers=H(kobby)).json()[1]["rerun"]), 30)
    assert again["status"] == "done" and again["same"] == 1 and again["stdout"].strip() == "mean 41.0"


def test_the_notebook_can_show_a_quote_in_its_source(lab, monkeypatch):
    """Each quote in the notebook carries its claim id and when the hub opened the source; the task's claims give the
    words around it, cut from the very text the hub opened, so the app shows where it says it in one press."""
    c, app, kobby = lab
    web(monkeypatch)
    labx = setup(c, kobby)
    codex = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "codex", "role": "researcher"})
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "codex", "what": "Find it."}).json()["task"]["id"]
    call = lambda name, args: c.post("/mcp", headers=H(codex), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                                    "params": {"name": name, "arguments": args}}).json()["result"]
    eid = ev_of(call("fetch_url", {"url": "https://doi.org/10.1000/len.2024", "task": n})["content"][0]["text"])
    assert not call("finish_task", {"task": n, "result": "No gain.", "claims": [{"text": "No gain", "evidence": eid, "quote": "not improve … within the seed spread of 1.4"}]}).get("isError")
    cell = next(k for k in c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["cells"] if k.get("id") == f"t{n}")
    q = cell["claims"][0]
    assert q["id"] and q["source"]["opened"] > 0
    full = {x["id"]: x for x in c.get(f"/tasks/{n}/claims", headers=H(kobby)).json()}[q["id"]]
    cx = full["context"]
    said = "The curriculum did not improve accuracy on long documents at 3B: the gain was 0.3 points, within the seed spread of 1.4."
    assert cx["match"] == said == q["quote"] and cx["before"] and full["evidence"]["opened"] == q["source"]["opened"]
    assert cx["after"] == "" and cx["cut_after"] is False         # the page ends there: nothing left out after it


def test_a_checks_own_quotes_show_with_its_verdict(lab, monkeypatch):
    c, app, kobby = lab
    app.state.hosted.start_workers = False     # the test plays both agents: a hosted worker taking the check first marked it stuck
    web(monkeypatch)
    labx = setup(c, kobby)
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "openai", "key": "sk-openai-test-123"}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "gpt", "role": "fact-checker"})
    lid, lab_row = labx["id"], {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}
    hosted, tasks = app.state.hosted, app.state.tasks
    with app.state.store.tx() as cx:
        n = tasks.give(cx, "kobby", lid, "claude", "Find it.")["task"]["id"]
    eid = ev_of(hosted.call("claude", lab_row, "fetch_url", {"url": "https://doi.org/10.1000/len.2024"}, n))
    tasks.finish("claude", n, "No gain at 3B.", [], claims=[{"text": "No gain at 3B", "evidence": eid, "quote": "did not improve accuracy on long documents at 3B: the gain was 0.3 points"}])
    with app.state.store.tx() as cx:
        k = tasks.give(cx, "kobby", lid, "gpt", "Check it.", checks=n)["task"]["id"]
    eid2 = ev_of(hosted.call("gpt", lab_row, "fetch_url", {"url": "https://doi.org/10.1000/len.2024"}, k))
    tasks.finish("gpt", k, "It holds: the spread is wider than the gain.", [], "holds",
                 claims=[{"text": "Inside the noise", "evidence": eid2, "quote": "did not improve … within the seed spread of 1.4"}])
    cell = next(x for x in c.get(f"/labs/{lid}/notebook", headers=H(kobby)).json()["cells"] if x.get("kind") == "check")
    said = "The curriculum did not improve accuracy on long documents at 3B: the gain was 0.3 points, within the seed spread of 1.4."
    assert [q["quote"] for q in cell["claims"]] == [said] and cell["claims"][0]["id"]      # the source's words, whole
