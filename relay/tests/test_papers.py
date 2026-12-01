"""Open a paper: the hub reads its LaTeX itself, finds every sentence that cites something and the reference each
cites, checks the cited sources for retractions, and keeps the researcher's own marks. Nothing here calls a model."""
import io
import tarfile

import pytest
from fastapi.testclient import TestClient

from relay import papers as PA
from relay.hub import create_app

ADMIN = "papers-admin-token-1234567890"
H = lambda t: {"Authorization": f"Bearer {t}"}

TEX = r"""\documentclass{article}
\title{Zero-shot \emph{audio} classification}
\begin{document}
\maketitle
\section{Introduction}
Contrastive pretraining enables zero-shot audio classification~\citep{wu2023clap}. CLAP models reach
state-of-the-art accuracy on every benchmark tested \cite{wu2023clap, elizalde2023}. We ask a new question.

% a comment that cites \cite{hidden} and must not count
Test-time adaptation helps vision-language models by 3 to 5 points \citet[p.~4]{zanella2024}; we ask whether it
holds for audio.
\begin{figure}\caption{Not prose \cite{figonly}}\end{figure}
\section{Data}
The ESC-50 benchmark has 2,000 clips in 50 classes~\cite{piczak2015}. Nothing is cited here.
\bibliographystyle{plain}
\begin{thebibliography}{9}
\bibitem[Wu et~al.(2023)]{wu2023clap} Y.~Wu, K.~Chen.
\newblock Large-scale contrastive language-audio pretraining.
\newblock In \emph{ICASSP}, 2023. doi:10.1109/ICASSP49357.2023.10095969
\bibitem{elizalde2023} B.~Elizalde.
\newblock CLAP: learning audio concepts from natural language supervision.
\newblock arXiv:2206.04769, 2023.
\bibitem{zanella2024} M.~Zanella.
\newblock On the test-time zero-shot generalization of vision-language models.
\newblock 2024.
\bibitem{piczak2015} K.~Piczak.
\newblock ESC: dataset for environmental sound classification.
\newblock In \emph{ACM MM}, 2015. \url{https://doi.org/10.1145/2733373.2806390}
\end{thebibliography}
\end{document}
"""
BBL = r"""\begin{thebibliography}{9}
\bibitem[Wu et~al.(2023)]{wu2023clap} Y.~Wu, K.~Chen.
\newblock Large-scale contrastive language-audio pretraining.
\newblock In \emph{ICASSP}, 2023. doi:10.1109/ICASSP49357.2023.10095969
\bibitem{elizalde2023} B.~Elizalde.
\newblock CLAP: learning audio concepts from natural language supervision.
\newblock arXiv:2206.04769, 2023.
\bibitem{zanella2024} M.~Zanella.
\newblock On the test-time zero-shot generalization of vision-language models.
\newblock 2024.
\bibitem{piczak2015} K.~Piczak.
\newblock ESC: dataset for environmental sound classification.
\newblock In \emph{ACM MM}, 2015. \url{https://doi.org/10.1145/2733373.2806390}
\end{thebibliography}
"""


def tarball(files: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_the_citing_sentences_and_their_references_are_read_from_the_latex():
    claims = PA.claims_of(TEX)
    texts = [c["text"] for c in claims]
    assert texts == [
        "Contrastive pretraining enables zero-shot audio classification [wu2023clap].",
        "CLAP models reach state-of-the-art accuracy on every benchmark tested [wu2023clap, elizalde2023].",
        "Test-time adaptation helps vision-language models by 3 to 5 points [zanella2024]; we ask whether it holds for audio.",
        "The ESC-50 benchmark has 2,000 clips in 50 classes [piczak2015].",
    ], texts                                                                           # comments and figures don't count
    assert [c["section"] for c in claims] == ["Introduction", "Introduction", "Introduction", "Data"]
    assert claims[1]["keys"] == ["wu2023clap", "elizalde2023"]
    refs = PA.refs_of(BBL)
    assert refs["wu2023clap"]["doi"] == "10.1109/ICASSP49357.2023.10095969"
    assert refs["elizalde2023"]["arxiv"] == "2206.04769" and refs["zanella2024"]["doi"] is None
    assert refs["piczak2015"]["doi"] == "10.1145/2733373.2806390"
    assert refs["zanella2024"]["title"].startswith("On the test-time zero-shot generalization")


def test_biblatex_references_are_read_too():
    bbl = r"""\entry{wu2023clap}{inproceedings}{}
  \field{title}{Large-scale contrastive language-audio pretraining}
  \verb{doi}
  \verb 10.1109/ICASSP49357.2023.10095969
  \endverb
\endentry
\entry{elizalde2023}{article}{}
  \field{eprint}{2206.04769}
  \field{title}{CLAP: learning audio concepts}
\endentry"""
    refs = PA.refs_of(bbl)
    assert refs["wu2023clap"]["doi"] == "10.1109/ICASSP49357.2023.10095969" and refs["wu2023clap"]["title"].startswith("Large-scale")
    assert refs["elizalde2023"]["arxiv"] == "2206.04769"


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, caption_threads=False, media_threads=False, hosted_workers=False)
    tar = tarball({"main.tex": TEX, "main.bbl": BBL})
    retracted = {"10.1145/2733373.2806390"}
    app.state.papers.fetch = lambda url, accept="*/*", max_bytes=None: (url, "application/gzip", tar)
    app.state.papers.integrity = lambda doi: {"doi": doi, "retracted": doi.lower() in retracted, "checked": ["Crossref", "OpenAlex"],
                                              "notices": [{"type": "retraction", "date": "2024-05-01"}] if doi.lower() in retracted else [],
                                              "failed": []}
    app.state.papers.find = lambda title: ([{"title": "On the Test-Time Zero-Shot Generalization of Vision-Language Models", "year": 2024,
                                              "authors": ["Maxime Zanella"], "doi": "10.9999/zanella.2024", "arxiv_id": None, "source": "OpenAlex"}]
                                            if "zero-shot generalization" in title.lower() else
                                            [{"title": "Something else entirely", "doi": "10.9999/other", "source": "OpenAlex"}])
    app.state.papers.background = False
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    x = c.post("/labs", headers=H(kobby), json={"name": "Audio", "question": "Do models hear non-speech sounds?"}).json()
    return c, app, kobby, x


def test_open_a_paper_then_dig_through_its_references(lab):
    c, app, kobby, x = lab
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    assert p["title"] == "Zero-shot audio classification" and len(p["claims"]) == 4 and len(p["source_sha256"]) == 64
    assert p["counts"]["unchecked"] == 4 and p["unfound"] == 1                         # zanella2024 has no DOI or arXiv id
    assert p["claims"][1]["cites"][1] == {"key": "elizalde2023", "n": 2, "title": "CLAP: learning audio concepts from natural language supervision",
                                          "doi": None, "arxiv": "2206.04769", "year": 2023}
    r = c.post(f"/papers/{p['id']}/dig", headers=H(kobby)).json()
    assert r["started"]
    p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    esc = next(cl for cl in p["claims"] if "ESC-50" in cl["text"])
    assert esc["state"] == "flagged" and "retracted (2024-05-01)" in esc["checks"][0]["says"]   # its source was retracted
    first = p["claims"][0]
    assert first["state"] == "checked" and "No retraction" in first["checks"][0]["says"]
    two = p["claims"][1]                                                               # cites wu2023clap (checked) and elizalde2023 (arXiv only)
    assert two["state"] == "partly"                                                    # one source checked, not both
    zan = next(cl for cl in p["claims"] if "Test-time" in cl["text"])
    assert zan["cites"][0]["doi"] == "10.9999/zanella.2024" and zan["state"] == "checked"   # found by title, year and author, then checked
    assert p["counts"] == {"flagged": 1, "checked": 2, "partly": 1, "unchecked": 0, "unknown": 0} and p["unfound"] == 0
    ref = next(r for r in p["refs"] if r["key"] == "zanella2024")
    assert ref["found"].startswith("Found by its title, year and first author in OpenAlex")


def test_a_reference_is_never_matched_to_a_paper_with_another_title(lab):
    c, app, kobby, x = lab
    app.state.papers.find = lambda title: [                                            # the same title, the wrong year and author
        {"title": "On the test-time zero-shot generalization of vision-language models", "year": 2015, "authors": ["Someone Else"],
         "doi": "10.9999/old", "source": "OpenAlex"}]
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    ref = next(r for r in p["refs"] if r["key"] == "zanella2024")
    assert ref["doi"] is None and ref["found"] == "Not found: no paper with this title, year and first author."


def test_the_researchers_mark_is_kept_under_their_name(lab):
    c, app, kobby, x = lab
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    cid = p["claims"][1]["id"]
    p = c.post(f"/papers/{p['id']}/claims/{cid}/mark", headers=H(kobby), json={"agree": False, "note": "Wu et al. say zero-shot only."}).json()
    cl = next(x for x in p["claims"] if x["id"] == cid)
    assert cl["marks"] == [{**cl["marks"][0], "by": "kobby", "agree": False}] and "Wu et al. say zero-shot only." in cl["marks"][0]["says"]
    assert cl["state"] == "unchecked"                                                  # a mark sits beside the checks, never in them
    p = c.post(f"/papers/{p['id']}/claims/{cid}/mark", headers=H(kobby), json={"agree": True}).json()
    cl = next(x for x in p["claims"] if x["id"] == cid)
    assert len(cl["marks"]) == 1 and cl["marks"][0]["agree"]                           # their latest mark is the one shown


def test_only_the_labs_people_open_and_read_its_papers(lab):
    c, app, kobby, x = lab
    agent = c.post("/agents", headers=H(kobby), json={"handle": "cc"}).json()["token"]
    assert c.post(f"/labs/{x['id']}/papers", headers=H(agent), json={"arxiv": "2606.17160"}).status_code == 403   # a person opens it
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    assert c.get(f"/papers/{p['id']}", headers=H(ama)).status_code in (400, 404)       # not in the lab
    assert c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "not an id"}).status_code == 400


def test_hostile_latex_is_read_in_one_pass():
    import time
    hostile = r"\begin{document}" + r"\begin{figure}" * 20000 + "x" * 200000 + r"\entry{" * 20000
    t = time.monotonic()
    PA.claims_of(hostile)
    PA.refs_of(r"\entry{a}{b}{}" * 20000)
    assert time.monotonic() - t < 3                                                    # unterminated openers don't rescan the rest


def test_footnotes_abbreviations_and_nesting_keep_their_citations():
    tex = r"""\begin{document}
Prior work, e.g. the study by Smith et al. on audio, found gains~\citep[see][p.~3]{smith2020}.\footnote{As also argued in \cite{doe2021}.}
A second claim \cite{wu2023}. Greek $\alpha$-tests differ.
\end{document}"""
    cl = PA.claims_of(tex)
    assert cl[0]["text"] == "Prior work, e.g. the study by Smith et al. on audio, found gains [smith2020]." and cl[0]["keys"] == ["smith2020"]
    assert cl[1]["text"] == "(As also argued in [doe2021].)"                         # the footnote's citation is kept, as its own claim
    assert cl[2]["text"] == "A second claim [wu2023]."
    assert PA.norm_title("α-tests") != PA.norm_title("β-tests")                         # Greek letters stay apart


def test_an_ambiguous_title_is_not_matched(lab):
    c, app, kobby, x = lab
    twin = {"title": "On the test-time zero-shot generalization of vision-language models", "year": 2024, "authors": ["Maxime Zanella"], "source": "OpenAlex"}
    app.state.papers.find = lambda title: [dict(twin, doi="10.9999/a"), dict(twin, doi="10.9999/b")]
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    ref = next(r for r in c.get(f"/papers/{p['id']}", headers=H(kobby)).json()["refs"] if r["key"] == "zanella2024")
    assert ref["doi"] is None and ref["found"] == "Not found: more than one paper fits."


def test_a_dig_never_sticks_and_never_checks_twice(lab):
    c, app, kobby, x = lab
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    with app.state.store.tx() as cx:                                                   # a dig that crashed long ago
        cx.execute("UPDATE papers SET dig_until=? WHERE id=?", (app.state.papers.hub.now() - 1, p["id"]))
    calls = []
    real = app.state.papers.integrity
    app.state.papers.integrity = lambda doi: calls.append(doi) or real(doi)
    assert c.post(f"/papers/{p['id']}/dig", headers=H(kobby)).json()["started"]
    n = len(calls)
    assert c.post(f"/papers/{p['id']}/dig", headers=H(kobby)).json()["started"]       # again: nothing left to check
    assert len(calls) == n
    q = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{q['id']}/dig", headers=H(kobby))
    assert len(calls) == n                                                             # the same DOIs, from the cache
    checks = [k for cl in c.get(f"/papers/{p['id']}", headers=H(kobby)).json()["claims"] for k in cl["checks"]]
    assert len({(k["ref"], k["kind"]) for k in checks}) == len({(k["ref"], k["kind"], k["created"]) for k in checks})


def test_leaving_the_lab_while_a_paper_is_read_stops_the_write(lab):
    c, app, kobby, x = lab
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.post(f"/labs/{x['id']}/members", headers=H(kobby), json={"handle": "ama", "role": "member"})
    real = app.state.papers.fetch
    def slow(url, accept="*/*", max_bytes=None):
        c.delete(f"/labs/{x['id']}/members/ama", headers=H(kobby))                      # removed while arXiv answers
        return real(url, accept, max_bytes)
    app.state.papers.fetch = slow
    assert c.post(f"/labs/{x['id']}/papers", headers=H(ama), json={"arxiv": "2606.17160"}).status_code == 400
    assert c.get(f"/labs/{x['id']}/papers", headers=H(kobby)).json() == []
