"""Research tools that strengthen evidence: an arXiv paper's LaTeX as evidence, retractions that mark the lab's
evidence, Europe PMC in paper search, public datasets into the lab's files, and a data check before trusting a table."""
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


def tar_of(files: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name); info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def ev_of(text):
    return re.search(r"ev_[0-9a-f]{10}", text).group()


def test_an_arxiv_papers_latex_is_read_whole():
    src = tar_of({"paper/main.tex": "\\documentclass{article}\\title{Curriculum by length}\\begin{document}\\input{sec}\\end{document}",
                  "paper/sec.tex": "% a note to ourselves\nThe gain was $0.3 \\pm 0.1$ points at 1B, 50\\% of runs."})
    title, text = L.arxiv_source("2401.00001v2", fetch=lambda u, **k: (u, "application/x-gzip", src))
    assert title == "Curriculum by length" and "The gain was $0.3 \\pm 0.1$ points at 1B, 50\\% of runs." in text
    assert "a note to ourselves" not in text                                       # comments dropped, \% kept
    one = gzip.compress(b"\\documentclass{article}\\title{Solo}\\begin{document}Hi.\\end{document}")
    assert L.arxiv_source("2401.00002", fetch=lambda u, **k: (u, "application/x-gzip", one))[0] == "Solo"
    with pytest.raises(L.FetchError, match="only a PDF"):
        L.arxiv_source("2401.00003", fetch=lambda u, **k: (u, "application/pdf", b"%PDF-1.4 ..."))
    with pytest.raises(L.FetchError, match="arXiv id"):
        L.arxiv_source("not an id")


def test_a_retraction_marks_the_labs_evidence(board, monkeypatch):
    c, app, kobby, labx = board
    doi = "10.1000/bad.2023"
    crossref = {"message": {"items": [{"DOI": "10.1000/notice", "update-to": [{"DOI": doi, "type": "retraction",
                                                                                 "updated": {"date-parts": [[2024, 5, 1]]}}]}]}}
    def fetch(url, accept="*/*", max_bytes=0):
        if "crossref" in url:
            return url, "application/json", json.dumps(crossref).encode()
        if "openalex" in url:
            return url, "application/json", b'{"is_retracted": false}'
        return url, "text/html", b"<p>A big gain of 9 points at 1B.</p>"
    monkeypatch.setattr(app.state.research, "fetch", fetch)
    monkeypatch.setattr(L, "get", lambda url, **kw: fetch(url))
    n = give(app, labx["id"], "claude", "Find it.")
    lab_row = {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}
    ev = ev_of(app.state.hosted.call("claude", lab_row, "fetch_url", {"url": f"https://doi.org/{doi}"}, n))
    said = app.state.hosted.call("claude", lab_row, "check_integrity", {"doi": f"https://doi.org/{doi}"}, n)
    assert said.startswith(f"RETRACTED: {doi}") and "retraction (2024-5-1)" in said
    with pytest.raises(TaskError, match="was retracted"):
        app.state.tasks.finish("claude", n, "Big gain.", [], claims=[{"text": "gain of 9", "evidence": ev, "quote": "A big gain of 9 points at 1B."}])
    clean = L.integrity("10.1000/fine", fetch=lambda u, accept="*/*": (u, "application/json", b'{"message": {"items": []}, "is_retracted": false}'))
    assert not clean["retracted"] and clean["checked"] == ["Crossref", "OpenAlex"]


def test_europe_pmc_joins_the_paper_search():
    epmc = {"resultList": {"result": [{"title": "Order effects in clinical NLP.", "pubYear": "2023", "doi": "10.1/epmc", "pmid": "123",
                                       "authorList": {"author": [{"fullName": "Ade B"}]}, "journalInfo": {"journal": {"title": "JAMIA"}},
                                       "abstractText": "<h4>Results</h4>Short-first helps.", "citedByCount": 4}]}}
    def fetch(url, accept="*/*"):
        if "europepmc" in url:
            return url, "application/json", json.dumps(epmc).encode()
        raise L.FetchError("down")
    papers, notes = L.search_papers("order effects", fetch=fetch)
    p = papers[0]
    assert p["title"] == "Order effects in clinical NLP" and p["venue"] == "JAMIA" and p["abstract"] == "ResultsShort-first helps."
    assert p["sources"] == ["Europe PMC"] and len(notes) == 3


def test_a_public_dataset_comes_into_the_lab_and_is_checked(board, monkeypatch):
    c, app, kobby, labx = board
    train = b"id,text,label,label_copy\n1,a,1,1\n2,b,0,0\n3,c,1,1\n3,c,1,1\n"
    def fetch(url, accept="*/*", max_bytes=0, **kw):
        if url == "https://huggingface.co/api/datasets/acme/toy?blobs=true":
            return url, "application/json", json.dumps({"siblings": [{"rfilename": "data/train.csv"}, {"rfilename": "README.md"}]}).encode()
        if url.endswith("/resolve/main/data/train.csv"):
            return url, "text/csv", train
        raise L.FetchError(f"unexpected {url}")
    monkeypatch.setattr(app.state.research, "fetch", fetch)
    n = give(app, labx["id"], "claude", "Get the data.")
    lab_row = {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}
    said = app.state.hosted.call("claude", lab_row, "fetch_dataset", {"source": "huggingface", "id": "acme/toy"}, n)
    mid = re.search(r"\((m_[0-9a-f]+)\)", said).group(1)
    assert "data_train.csv" in said and "sha256" in said
    files = c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"]
    assert any(f["id"] == mid for f in files)                                       # a lab file: every run has it in data/
    report = app.state.hosted.call("claude", lab_row, "profile_data", {"id": mid, "target": "label"}, n)
    assert "1 duplicate row" in report and "label_copy" in report and "gives the target away" in report
    ev = ev_of(report)
    app.state.tasks.finish("claude", n, "Leaky.", [], claims=[{"text": "label_copy leaks the label", "kind": "run", "evidence": ev,
                                                               "quote": "label_copy: numeric, 0 missing"}])
    assert c.get(f"/tasks/{n}/claims", headers=H(kobby)).json()[0]["status"] == "run"
    with pytest.raises(R.ResearchError, match="Zenodo record number"):
        R.resolve("zenodo", "abc", None, fetch)


def test_an_outside_agent_names_its_task_for_research_tools(board, monkeypatch):
    c, app, kobby, labx = board
    tok = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "codex", "role": "researcher"})
    monkeypatch.setattr(app.state.research, "fetch", lambda u, accept="*/*", max_bytes=0: (u, "application/json", b'{"message": {"items": []}}'))
    call = lambda args: c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                            "params": {"name": "check_integrity", "arguments": args}}).json()["result"]
    assert call({"doi": "10.1000/x"}).get("isError")                                # which lab? it must say its task
    n = give(app, labx["id"], "codex", "Check it.")
    ok = call({"doi": "10.1000/x", "task": n})
    assert not ok.get("isError") and "no retraction found" in ok["content"][0]["text"]
