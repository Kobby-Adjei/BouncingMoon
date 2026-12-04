"""A third skeptic's review, of the research tools, each finding pinned: bounded arXiv extraction, retractions matched
exactly and remembered for the lab, a removed member's open work taken back, an honest data profile, datasets that
fit what runs can have and the disk can hold, and a retraction notice that isn't itself a retracted paper."""
import gzip
import io
import json
import re
import tarfile

import pytest

from relay import literature as L
from relay import research as R
from relay.tasks import TaskError
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)


def test_an_arxiv_source_cant_blow_up_the_hub(monkeypatch):
    monkeypatch.setattr(L, "TEX_MAX", 50_000)
    bomb = gzip.compress(b"\\documentclass{article}" + b"x" * 5_000_000)            # a small download, a huge unpack
    _, text = L.arxiv_source("2401.00004", fetch=lambda u, **k: (u, "application/x-gzip", bomb))
    assert len(text) <= 50_000
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add(name, text):
            data = text.encode(); info = tarfile.TarInfo(name); info.size = len(data); tar.addfile(info, io.BytesIO(data))
        add("main.tex", "\\documentclass{article}" + "\\input{a}" * 50)            # the same input, fifty times
        add("a.tex", "y" * 20_000)
    _, text = L.arxiv_source("2401.00005", fetch=lambda u, **k: (u, "application/x-gzip", buf.getvalue()))
    assert len(text) <= 50_000 + 2_000                                                # inlining stops at the budget


def test_a_retraction_is_matched_exactly_and_remembered(board):
    c, app, kobby, labx = board
    prov, lid = app.state.provenance, labx["id"]
    n = give(app, lid, "claude", "Find it.")
    with app.state.store.tx() as cx:
        other = prov.record(cx, lid, n, "claude", "page", "https://doi.org/10.1000/paper2", "Paper two: a 3 point gain.", url="https://doi.org/10.1000/paper2")
        pdf = prov.record(cx, lid, n, "claude", "page", "https://publisher.org/pdf/77", "doi:10.1000/paper. We find a 9 point gain.")
        prov.retract(cx, lid, "10.1000/paper")
        later = prov.record(cx, lid, n, "claude", "page", "https://doi.org/10.1000/paper", "A 9 point gain.", url="https://doi.org/10.1000/paper")
    with pytest.raises(TaskError, match="was retracted"):                              # the publisher's PDF, found by the DOI in its text
        app.state.tasks.finish("claude", n, "x", [], claims=[{"text": "gain", "evidence": pdf, "quote": "We find a 9 point gain."}])
    with pytest.raises(TaskError, match="was retracted"):                              # opened after the check: still retracted
        app.state.tasks.finish("claude", n, "x", [], claims=[{"text": "gain", "evidence": later, "quote": "A 9 point gain."}])
    app.state.tasks.finish("claude", n, "Paper two holds.", [], claims=[{"text": "a 3 point gain", "evidence": other, "quote": "a 3 point gain"}])


def test_leaving_a_lab_takes_your_open_work_and_your_tools_there(board):
    c, app, kobby, labx = board
    tok = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "codex", "role": "researcher"})
    n = give(app, labx["id"], "codex", "Fetch the data.")
    c.delete(f"/labs/{labx['id']}/members/codex", headers=H(kobby))
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "dropped"
    got = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                               "params": {"name": "check_integrity", "arguments": {"doi": "10.1/x", "task": n}}}).json()["result"]
    assert got.get("isError")


def test_the_profile_doesnt_mislead():
    assert R.profile(b'x,y\n"a,b",c\n"a","b,c"\n', "a.csv")["duplicates"] == 0          # a comma inside a cell isn't a duplicate
    p = R.profile(b"id,label,copy\n1,1,1\n2,0,0\n", "t.csv", (b"copy,label,id\n1,1,1\n", "test.csv"), "label")
    assert p["shared"] == 1                                                            # same columns, another order: still compared
    late = R.profile(b'{"a": 1}\n' * 1500 + b'{"a": 2, "target": 5}\n', "d.jsonl", target="target")
    assert late["target"] == "target" and [c["name"] for c in late["cols"]] == ["a", "target"]
    odd = R.profile_text(R.profile(b"a,b\n1,2\n", "t.csv", (b"z\n1\n", "other.csv")), "other.csv")
    assert "not checked" in odd and "No leakage signs found" not in odd                 # never "fine" when it didn't look


def test_a_dataset_fits_what_runs_can_have_and_what_the_disk_can_hold(board, monkeypatch):
    c, app, kobby, labx = board
    research = app.state.research
    monkeypatch.setattr(R, "DATASET_TOTAL", 10)
    def fetch(url, accept="*/*", max_bytes=0, **kw):
        if "zenodo.org/api/records/123" == url.split("//", 1)[1]:
            return url, "application/json", json.dumps({"files": [{"key": "a.csv", "links": {"self": "https://zenodo.org/a"}},
                                                                  {"key": "b.csv", "links": {"self": "https://zenodo.org/b"}}]}).encode()
        return url, "text/csv", b"x,y\n1,2\n"
    monkeypatch.setattr(research, "fetch", fetch)
    n = give(app, labx["id"], "claude", "Get it.")
    lab_row = {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}
    with pytest.raises(Exception, match="more than a run can have"):
        app.state.hosted.call("claude", lab_row, "fetch_dataset", {"source": "zenodo", "id": "123"}, n)
    def full(nbytes):
        raise RuntimeError("The hub is nearly full. Ask its owner to make room, then try again.")
    monkeypatch.setattr(app.state.files, "room_for", full)
    with pytest.raises(Exception, match="nearly full"):
        app.state.hosted.call("claude", lab_row, "fetch_dataset", {"source": "url", "id": "https://z.org/a.csv"}, n)
    assert R.DATASET_MAX <= 50 * 2 ** 20                                               # never more than a run stages


def test_a_retraction_notice_isnt_a_retracted_paper():
    def epmc(types):
        return json.dumps({"resultList": {"result": [{"title": "T", "pubTypeList": {"pubType": types}, "doi": "10.1/x"}]}}).encode()
    notice = L._europepmc("q", None, 5, lambda u, accept="*/*": (u, "", epmc(["Retraction of Publication"])))
    paper = L._europepmc("q", None, 5, lambda u, accept="*/*": (u, "", epmc(["Journal Article", "Retracted Publication"])))
    assert notice[0]["is_retracted"] is False and paper[0]["is_retracted"] is True
