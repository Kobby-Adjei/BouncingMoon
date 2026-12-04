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


WITHDRAWN = set()


def ABS_PAGE(url):
    """arXiv's abs page for a cited preprint: v1, then a withdrawal for the ones in WITHDRAWN."""
    aid = url.rsplit("/", 1)[-1]
    gone = (f'<strong>[v2]</strong> Thu, 5 Nov 2026 18:35:02 UTC (1 KB) <em>(withdrawn)</em><br/>' if aid in WITHDRAWN else "")
    return (f'<div class="submission-history"><h2>Submission history</h2><strong><a href="/abs/{aid}v1">[v1]</a></strong> '
            f'Fri, 7 Aug 2023 07:58:29 UTC (14 KB)<br/>{gone}</div>').encode()


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    tar = tarball({"main.tex": TEX, "main.bbl": BBL})
    retracted = {"10.1145/2733373.2806390"}
    app.state.papers.fetch = lambda url, accept="*/*", max_bytes=None: (
        (url, "text/html", ABS_PAGE(url)) if "/abs/" in url and "2606.17160" not in url else (url, "application/gzip", tar))
    app.state.papers.arxiv_gap = app.state.papers.doi_gap = 0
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
    assert two["state"] == "checked"                                                   # the arXiv-only one: not withdrawn, on arXiv's own record
    assert any(k["kind"] == "withdrawal" and k["says"] == "Not withdrawn on arXiv (2206.04769, latest version v1)." for k in two["checks"])
    zan = next(cl for cl in p["claims"] if "Test-time" in cl["text"])
    assert zan["cites"][0]["doi"] == "10.9999/zanella.2024" and zan["state"] == "checked"   # found by title, year and author, then checked
    assert p["counts"] == {"flagged": 1, "checked": 3, "partly": 0, "somecant": 0, "unchecked": 0, "unknown": 0, "cant": 0} and p["unfound"] == 0
    assert p["sources"] == {"clean": 3, "bad": 1, "unsure": 0, "waiting": 0, "cant": 0, "total": 4, "partial": 0} and p["work"] == {"fresh": 0, "retry": 0}
    assert p["dig_note"] == "done"
    eliz = next(r for r in p["refs"] if r["key"] == "elizalde2023")
    assert eliz["doi"] is None and eliz["pub"] == "No published version found with this title, year and first author."
    ref = next(r for r in p["refs"] if r["key"] == "zanella2024")
    assert ref["found"].startswith("Found in OpenAlex by its exact title, year and first author")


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
    assert c.post(f"/labs/{x['id']}/papers", headers=H(ama), json={"arxiv": "2606.17160"}).status_code in (400, 404)
    assert c.get(f"/labs/{x['id']}/papers", headers=H(kobby)).json() == []


def test_malformed_citations_never_rescan():
    import time
    for bad in (r"\cite{" * 4000, r"\cite[" * 4000, "{" * 200000, "\\" * 200000):
        t = time.monotonic()
        PA.claims_of(r"\begin{document}" + bad + r" A real claim \cite{ok}.")
        assert time.monotonic() - t < 2, bad[:10]


def test_spaces_headings_and_verbatim():
    tex = r"""\begin{document}
\section{One} First claim \cite {a}. \section{Two} Second claim \cite{b}.
\begin{verbatim}\begin{figure} literal \end{verbatim}
Third claim after verbatim \cite{c}.
\end{document}"""
    cl = PA.claims_of(tex)
    assert [(c["section"], c["keys"]) for c in cl] == [("One", ["a"]), ("Two", ["b"]), ("Two", ["c"])]


def test_titles_must_be_the_same_and_authors_whole_words():
    assert PA.same_title(PA.norm_title("Pre-training for audio"), PA.norm_title("Pretraining for Audio"))
    assert not PA.same_title(PA.norm_title("Outcomes in cohort A"), PA.norm_title("Outcomes in cohort B"))
    assert PA.first_surname("J. Smith, A. Lee. Title.") == "smith" and PA.first_surname("Smith, J. and Lee, A.") == "smith"


def test_a_year_that_disagrees_or_an_author_inside_another_name_rules_a_match_out(lab):
    c, app, kobby, x = lab
    t = "On the test-time zero-shot generalization of vision-language models"
    app.state.papers.find = lambda title: [{"title": t, "year": 2015, "authors": ["William Zanellaro"], "doi": "10.9999/old", "source": "OpenAlex"}]
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    ref = next(r for r in c.get(f"/papers/{p['id']}", headers=H(kobby)).json()["refs"] if r["key"] == "zanella2024")
    assert ref["doi"] is None                                                          # exact title, wrong year: not this paper


def test_a_dig_owns_its_lease(lab):
    c, app, kobby, x = lab
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    pa = app.state.papers
    with app.state.store.tx() as cx:                                                  # dig A holds the paper, then its lease runs out
        cx.execute("UPDATE papers SET dig_until=?, dig_token='A' WHERE id=?", (pa.hub.now() - 1, p["id"]))
    assert c.post(f"/papers/{p['id']}/dig", headers=H(kobby)).json()["started"]       # dig B takes over and finishes
    with app.state.store.tx() as cx:
        cx.execute("UPDATE papers SET dig_until=?, dig_token='B' WHERE id=?", (pa.hub.now() + 999, p["id"]))
    pa._dig(p["id"], "A")                                                              # A wakes up late: it writes and frees nothing
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT dig_token FROM papers WHERE id=?", (p["id"],)).fetchone()
        n = cx.execute("SELECT COUNT(*) FROM paper_checks WHERE paper=? AND kind='retraction'", (p["id"],)).fetchone()[0]
        refs = cx.execute("SELECT COUNT(*) FROM paper_refs WHERE paper=? AND doi IS NOT NULL", (p["id"],)).fetchone()[0]
    assert row["dig_token"] == "B" and n == refs                                      # one check a source, B's lease intact


def test_a_partial_answer_is_unknown_retried_and_never_cached(lab):
    c, app, kobby, x = lab
    calls = []
    def flaky(doi):
        calls.append(doi)
        return {"doi": doi, "retracted": False, "notices": [], "checked": ["Crossref"], "failed": ["OpenAlex (timed out)"]}
    app.state.papers.integrity = flaky
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    first = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    assert first["claims"][0]["state"] == "unknown" and "Check again" in first["claims"][0]["checks"][0]["says"]
    n = len(calls)
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    assert len(calls) == 2 * n                                                         # retried, not served from a cache


def test_the_budget_never_overshoots(lab):
    c, app, kobby, x = lab
    calls = []
    app.state.papers.integrity = lambda doi: calls.append(doi) or {"doi": doi, "retracted": False, "notices": [], "checked": ["Crossref", "OpenAlex"], "failed": []}
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    import relay.papers as PAm
    old = PAm.LOOKUPS_MAX
    PAm.LOOKUPS_MAX = 3                                                                # room for one title lookup and one DOI check
    try:
        c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    finally:
        PAm.LOOKUPS_MAX = old
    assert len(calls) == 1


def test_the_daily_cap_is_counted_at_the_write(lab):
    c, app, kobby, x = lab
    import relay.papers as PAm
    with app.state.store.tx() as cx:
        for i in range(PAm.OPENS_PER_DAY):
            cx.execute("INSERT INTO papers(id,lab,arxiv,title,by,source_sha256,created) VALUES (?,?,?,?,?,?,?)",
                       (f"pa_x{i}", x["id"], "1", "t", "kobby", "s", app.state.papers.hub.now()))
    r = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"})
    assert r.status_code == 400 and "20 papers today" in r.text


def test_the_third_reviews_edge_cases():
    import time
    assert PA.first_surname("J. Smith. Meaningful title. 2020.") == "smith"
    assert not PA.same_title(PA.norm_title("Now Here in Africa"), PA.norm_title("Nowhere in Africa"))
    assert PA.same_title(PA.norm_title("Pre-training audio"), PA.norm_title("Pretraining Audio"))
    t = time.monotonic()
    PA.claims_of(r"\begin{document}\begin{verbatim} x \end{verbatim" + " text" * 1000)        # never loops
    assert time.monotonic() - t < 1
    cl = PA.claims_of(r"\begin{document}\begin{verbatim}\cite{leak}\end{verbatimx} still literal\end{verbatim} Kept \cite{ok}.")
    assert [c["keys"] for c in cl] == [["ok"]]                                         # \end{verbatimx} doesn't close verbatim
    cl = PA.claims_of(r"""\begin{document}\section{Real}\begin{verbatim}\end{document}\end{verbatim}
After verbatim \cite{a}. Note.\footnote{\section{Fake} inside \cite{b}.}
\end{document}""")
    assert [(c["section"], c["keys"]) for c in cl] == [("Real", ["a"]), ("Real", ["b"])]


def test_an_author_who_isnt_on_the_paper_rules_it_out(lab):
    c, app, kobby, x = lab
    t = "On the test-time zero-shot generalization of vision-language models"
    app.state.papers.find = lambda title: [{"title": t, "year": 2024, "authors": ["William Jones"], "doi": "10.9999/wrong", "source": "OpenAlex"}]
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    ref = next(r for r in c.get(f"/papers/{p['id']}", headers=H(kobby)).json()["refs"] if r["key"] == "zanella2024")
    assert ref["doi"] is None                                                          # same title and year, but Zanella isn't an author


def test_a_lookup_that_failed_is_tried_again(lab):
    c, app, kobby, x = lab
    def down(title):
        raise TimeoutError("OpenAlex timed out")
    app.state.papers.find = down
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    ref = next(r for r in c.get(f"/papers/{p['id']}", headers=H(kobby)).json()["refs"] if r["key"] == "zanella2024")
    assert ref["found"] is None                                                        # no answer isn't "not found"


HTML = """<!doctype html><html><head><title>[2606.17160] Zero-shot audio classification</title></head><body>
<section class="ltx_section"><h2 class="ltx_title ltx_title_section"><span class="ltx_tag ltx_tag_section">1 </span>Introduction</h2>
<div class="ltx_para"><p class="ltx_p">Contrastive pretraining enables zero-shot audio classification <cite class="ltx_cite">[<a href="#bib.bib1" class="ltx_ref">1</a>]</cite>.
CLAP models reach state-of-the-art accuracy on every benchmark tested <cite class="ltx_cite">[<a href="#bib.bib1">1</a>, <a href="#bib.bib2">2</a>]</cite>.</p></div>
<table class="ltx_equation"><tr><td><math alttext="x=1"><mi>x</mi></math></td></tr></table>
<div class="ltx_para"><p class="ltx_p">Test-time adaptation helps by <math alttext="3" display="inline"><mn>3</mn></math> to 5 points, e.g. on images <cite class="ltx_cite">[<a href="#bib.bib3">3</a>]</cite>; we ask about audio.<span class="ltx_note ltx_role_footnote"><sup class="ltx_note_mark">1</sup><span class="ltx_note_outer">Also in <cite class="ltx_cite">[<a href="#bib.bib4">4</a>]</cite>.</span></span></p></div>
</section>
<section class="ltx_bibliography"><ul class="ltx_biblist">
<li id="bib.bib1" class="ltx_bibitem"><span class="ltx_tag ltx_tag_bibitem">[1]</span><span class="ltx_bibblock">Y. Wu, K. Chen. “Large-scale contrastive language-audio pretraining,” in ICASSP, 2023.</span></li>
<li id="bib.bib2" class="ltx_bibitem"><span class="ltx_tag ltx_tag_bibitem">[2]</span><span class="ltx_bibblock">B. Elizalde. “CLAP: learning audio concepts from natural language supervision,” <a href="https://arxiv.org/abs/2206.04769">arXiv:2206.04769</a>, 2023.</span></li>
<li id="bib.bib3" class="ltx_bibitem"><span class="ltx_tag ltx_tag_bibitem">[3]</span><span class="ltx_bibblock">M. Zanella. “On the test-time zero-shot generalization of vision-language models,” 2024.</span></li>
<li id="bib.bib4" class="ltx_bibitem"><span class="ltx_tag ltx_tag_bibitem">[4]</span><span class="ltx_bibblock">K. Piczak. “ESC: dataset for environmental sound classification,” ACM MM, 2015.</span></li>
</ul></section></body></html>"""
ATOM = '<feed><entry><id>http://arxiv.org/abs/2606.17160v2</id></entry></feed>'


def routed(html_page=HTML, tar=True, atom=True):
    t = tarball({"main.tex": TEX, "main.bbl": BBL})
    def fetch(url, accept="*/*", max_bytes=None):
        if "export.arxiv.org" in url:
            if not atom:
                from relay.literature import FetchError
                raise FetchError("The site answered 403 Forbidden.")
            return url, "application/atom+xml", ATOM.encode()
        if "/abs/" in url:
            return url, "text/html", (b"<p>See 2606.17160v99 and /abs/12606.17160v9.</p><div class='submission-history'>"
                                       b'<a href="/abs/2606.17160v1" rel="nofollow">[v1]</a> <a href="/abs/2606.17160v2" rel="nofollow">[v2]</a>'
                                       b" <strong>[v3]</strong></div>")
        if "/html/" in url:
            if html_page is None:
                from relay.literature import FetchError
                raise FetchError("404")
            return url, "text/html; charset=utf-8", html_page.encode()
        if not tar:
            from relay.literature import FetchError
            raise FetchError("404")
        return url, "application/gzip", t
    return fetch


def test_arxivs_own_html_is_read_first_pinned_and_hashed(lab):
    import hashlib
    c, app, kobby, x = lab
    app.state.papers.fetch = routed()
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    assert p["source"] == "arXiv HTML" and p["version"] == "2606.17160v2" and p["arxiv"] == "2606.17160v2"
    assert p["source_sha256"] == hashlib.sha256(HTML.encode() + b"\n--bbl--\n" + BBL.encode()).hexdigest()   # what was read: the HTML and the .bbl it used
    assert "came from the paper's .bbl, matched by title" in p["source_note"]
    assert p["title"] == "Zero-shot audio classification"
    texts = [cl["text"] for cl in p["claims"]]
    assert texts[0] == "Contrastive pretraining enables zero-shot audio classification [1]."   # the cite's own words stay
    assert "Test-time adaptation helps by 3 to 5 points, e.g. on images [3]; we ask about audio." in texts[2]   # math as its LaTeX
    assert [cl["section"] for cl in p["claims"]][:2] == ["Introduction", "Introduction"]
    assert any("Also in [4]" in t for t in texts)                                        # the footnote's citation is kept
    ref1 = next(r for r in p["refs"] if r["key"] == "bib.bib1")
    assert ref1["title"] == "Large-scale contrastive language-audio pretraining" and ref1["doi"] == "10.1109/ICASSP49357.2023.10095969"   # from the .bbl, by order


def test_the_version_comes_from_the_abs_page_when_the_export_api_refuses(lab):
    c, app, kobby, x = lab
    app.state.papers.fetch = routed(atom=False)
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    assert p["version"] == "2606.17160v3" and p["source"] == "arXiv HTML"


def test_a_bad_conversion_falls_back_to_the_source_and_says_why(lab):
    c, app, kobby, x = lab
    app.state.papers.fetch = routed(html_page=HTML.replace('href="#bib.bib3"', 'href="#bib.bib99"'))   # a citation pointing nowhere
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    assert p["source"] == "LaTeX source" and "citations that point nowhere" in p["source_note"]
    app.state.papers.fetch = routed(html_page=None)
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    assert p["source"] == "LaTeX source" and "no HTML version" in p["source_note"]


def test_a_paper_with_neither_is_couldnt_read_never_nothing_to_check(lab):
    c, app, kobby, x = lab
    app.state.papers.fetch = routed(html_page=None, tar=False)
    r = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"})
    assert r.status_code == 400 and r.json()["detail"].startswith("Couldn't read this paper")


@pytest.mark.skipif(not __import__("os").environ.get("RELAY_LIVE"), reason="live arXiv check: RELAY_LIVE=1")
def test_live_arxiv_html_still_has_the_structure_we_read():
    """Outside the merge suite: the class names are arXiv's, and can change."""
    from relay import arxiv_html as AH, literature as L
    _, _, data = L.get("https://arxiv.org/html/2305.17719", accept="text/html")
    q = AH.read(data.decode("utf-8", "replace"))["quality"]
    assert q["errors"] == 0 and q["refs"] >= 20 and q["claims"] >= 15 and q["unresolved"] == 0


# ---- the HTML reader under malformed and unusual pages (each from a review repro)
from relay import arxiv_html as AH

BIB = ('<ul class="ltx_biblist"><li id="bib.a" class="ltx_bibitem"><span class="ltx_bibblock">A. Alpha.</span>'
       '<span class="ltx_bibblock">Alpha title here.</span><span class="ltx_bibblock">Venue, 2020.</span></li>'
       '<li id="bib.b" class="ltx_bibitem"><span class="ltx_bibblock">B. Beta.</span>'
       '<span class="ltx_bibblock">Beta title here.</span><span class="ltx_bibblock">Venue, 2021.</span></li></ul>')


def cite(*keys, words="[1]"):
    return '<cite class="ltx_cite">' + words.replace("]", "") + "".join(f'<a href="#{k}">x</a>' for k in keys) + "]</cite>"


def test_a_citation_is_one_unit_and_its_ids_stay_with_their_sentence():
    page = ('<p class="ltx_p">First claim here <cite class="ltx_cite">[Alpha. Beta]<a href="#bib.a"></a></cite>. '
            'Second claim <cite class="ltx_cite">Smith 2020.<a href="#bib.b"></a></cite> Third sentence has none.</p>'
            '<p class="ltx_p">Decorative \ue000 0 \ue001 text and ⟦bib.b⟧ here.</p>' + BIB)
    got = AH.read(page)
    texts = [(c["text"], c["keys"]) for c in got["claims"]]
    assert texts == [("First claim here [Alpha. Beta].", ["bib.a"]), ("Second claim Smith 2020.", ["bib.b"])]


def test_an_unclosed_figure_or_formula_is_reported_never_silently_dropped():
    for bad in ('<figure class="ltx_figure"><p class="ltx_p">caption', '<math alttext="x"><mi>x'):
        page = BIB + '<p class="ltx_p">One holds ' + cite("bib.a") + '.</p>' + bad + '<p class="ltx_p">Two holds ' + cite("bib.b") + '.</p>'
        assert AH.read(page)["quality"]["swallowed"] > 0
    page = BIB + '<p class="ltx_p">One holds ' + cite("bib.a") + '.<p class="ltx_p">Two holds ' + cite("bib.b") + '.'
    assert [c["keys"] for c in AH.read(page)["claims"]] == [["bib.a"], ["bib.b"]]       # implied </p> and EOF


def test_nested_citations_footnotes_and_math_keep_their_place():
    page = BIB + ('<section class="ltx_section"><h2 class="ltx_title ltx_title_section">Proof of <math alttext="x"><mi>x</mi></math></h2>'
                  '<p class="ltx_p">It holds <cite class="ltx_cite">[1<a href="#bib.a">a</a>'
                  '<cite class="ltx_cite"><a href="#bib.b">b</a></cite>]</cite>.</p>'
                  '<section class="ltx_subsection"><h3 class="ltx_title ltx_title_subsection">Child</h3></section>'
                  '<p class="ltx_p">After the child ' + cite("bib.a") + '.</p></section>')
    cl = AH.read(page)["claims"]
    assert cl[0]["keys"] == ["bib.a", "bib.b"] and cl[0]["section"] == "Proof of x"
    assert cl[1]["section"] == "Proof of x"                                              # the child section ended


def test_citations_to_nowhere_or_outside_sentences_are_counted():
    page = BIB + ('<p class="ltx_p">One ' + cite("bib.a") + '. Two ' + cite("bib.missing") + '. Three ' + cite("fig1") + '. Four '
                  + cite("bib.b", "fig1") + '.</p><div>' + cite("bib.b") + '</div>')
    got = AH.read(page)
    q = got["quality"]
    assert q["unresolved"] == 1 and q["outside"] == 1 and q["unlinked"] == 1 and q["citations"] == 5
    assert got["claims"][-1]["keys"] == ["bib.b"]                                       # a figure link isn't a citation


def test_bibliography_ids_and_titles_are_read_by_host_and_path():
    page = ('<p class="ltx_p">X ' + cite("bib.1", "bib.2", "bib.3", "bib.4") + '.</p><ul>'
            '<li id="bib.1" class="ltx_bibitem"><span class="ltx_bibblock">A. Smith.</span><span class="ltx_bibblock">One title.</span>'
            '<a href="https://doi.org/10.1234/example?utm_source=ref#top">doi</a></li>'
            '<li id="bib.2" class="ltx_bibitem">B. Jones. Two (doi:10.1234/ex(1)a);</li>'
            '<li id="bib.3" class="ltx_bibitem"><a href="https://arxiv.org/pdf/hep-th/9901001.pdf">pdf</a> arXiv:hep-th/9901001</li>'
            '<li id="bib.4" class="ltx_bibitem">A. Smith et al. (2024). Intended title. Venue.'
            '<li id="bib.5" class="ltx_bibitem">C. Late. Fifth one. 2020.</ul>')
    r = AH.read(page)["refs"]
    assert r["bib.1"]["doi"] == "10.1234/example" and r["bib.1"]["title"] == "One title"
    assert r["bib.2"]["doi"] == "10.1234/ex(1)a"
    assert r["bib.3"]["arxiv"] == "hep-th/9901001"
    assert r["bib.4"]["title"] == "Intended title" and "bib.5" in r                    # an omitted </li> ends the entry


def test_a_page_the_parser_rejects_or_a_bad_first_candidate_never_hides_a_good_one(lab):
    c, app, kobby, x = lab
    good = HTML
    def fetch(url, accept="*/*", max_bytes=None):
        if "export.arxiv.org" in url:
            return url, "application/atom+xml", ATOM.encode()
        if "arxiv.org/html/" in url and "ar5iv" not in url:
            return url, "text/html", b"<html><body><p class='ltx_p'>No bibliography here.</p></body></html>"
        if "ar5iv" in url:
            return url, "text/html", good.encode()
        from relay.literature import FetchError
        raise FetchError("404")
    app.state.papers.fetch = fetch
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    assert p["source"] == "ar5iv HTML" and p["version"] is None and p["arxiv"] == "2606.17160"
    assert "arXiv HTML had no reference list" in p["source_note"]


def test_equal_length_lists_in_another_order_never_swap_ids():
    from relay.papers import Papers
    html_page = ('<html><head><title>T</title></head><body><p class="ltx_p">X ' + cite("bib.bib1", "bib.bib2") + '.</p><ul>'
                 '<li id="bib.bib1" class="ltx_bibitem">B. Beta. “Beta paper title here,” 2021.</li>'
                 '<li id="bib.bib2" class="ltx_bibitem">A. Alpha. “Alpha paper title here,” 2020.</li></ul></body></html>')
    bbl = ("\\begin{thebibliography}{2}\n\\bibitem{a} A. Alpha. ``Alpha paper title here,'' 2020. doi:10.1000/alpha\n"
           "\\bibitem{b} B. Beta. ``Beta paper title here,'' 2021. doi:10.1000/beta\n\\end{thebibliography}")
    tex = "\\documentclass{article}\\begin{document}X \\cite{a,b}.\n" + bbl + "\\end{document}"
    tar = tarball({"main.tex": tex, "main.bbl": bbl})
    def fetch(url, accept="*/*", max_bytes=None):
        if "/html/" in url:
            return url + "v1" if "ar5iv" not in url else url, "text/html", html_page.encode()
        if "export.arxiv.org" in url:
            return url, "application/atom+xml", b"<feed><entry><id>http://arxiv.org/abs/2606.00001v1</id></entry></feed>"
        return url, "application/gzip", tar
    p = Papers.__new__(Papers); p.fetch = fetch
    got = p._read("2606.00001")
    assert got["refs"]["bib.bib1"]["doi"] == "10.1000/beta" and got["refs"]["bib.bib2"]["doi"] == "10.1000/alpha"


def test_a_page_too_large_to_read_whole_is_refused():
    with pytest.raises(ValueError):
        AH.read("x" * (AH.PAGE_MAX + 1))


def test_fix_check_repros_stay_fixed():
    def q(page):
        return AH.read(page)
    # a citation after a full stop closes that sentence; one that starts a sentence as its subject stays
    cl = q(BIB + '<p class="ltx_p">Known before.' + cite("bib.a") + ' This is unrelated. ' + cite("bib.b") + ' showed it.</p>')["claims"]
    assert [(c["text"], c["keys"]) for c in cl] == [("Known before.[1x]", ["bib.a"]), ("[1x] showed it.", ["bib.b"])]
    # a label ending in an abbreviation doesn't end the sentence
    cl = q(BIB + '<p class="ltx_p">According to <cite class="ltx_cite">Acme Inc.<a href="#bib.a"></a></cite> GPU costs fell.</p>')["claims"]
    assert cl[0]["text"] == "According to Acme Inc. GPU costs fell."
    # an unclosed figure closed only by its ancestor still counts as swallowed
    page = BIB + '<article><p class="ltx_p">One ' + cite("bib.a") + '.</p><figure>caption<p class="ltx_p">Two ' + cite("bib.b") + '.</p></article>'
    assert q(page)["quality"]["swallowed"] == 1
    # a footnote's own paragraph stays inside the footnote and the sentence around it survives
    page = BIB + ('<p class="ltx_p">Body ' + cite("bib.a") + '<span class="ltx_note ltx_role_footnote"><span class="ltx_note_outer">'
                  '<p class="ltx_p">Note ' + cite("bib.b") + '.</p></span></span> tail.</p>')
    assert q(page)["claims"][0]["keys"] == ["bib.a", "bib.b"] and q(page)["claims"][0]["text"].endswith("tail.")
    # a second article doesn't inherit the first one's heading
    page = BIB + ('<article><h2 class="ltx_title ltx_title_section">First</h2></article><article><p class="ltx_p">X ' + cite("bib.a") + '.</p></article>')
    assert q(page)["claims"][0]["section"] is None
    # ids: a link styled as a block keeps its DOI; a malformed link is skipped; a too-long id isn't cut short
    page = ('<p class="ltx_p">X ' + cite("bib.1", "bib.2") + '.</p><ul><li id="bib.1" class="ltx_bibitem"><a href="http://[/">bad</a>'
            '<a class="ltx_bibblock" href="https://doi.org/10.1234/test;">T.</a></li>'
            '<li id="bib.2" class="ltx_bibitem">A. B. Title two. arXiv:2401.123456 <a href="https://doi.org/10.not-a-doi">x</a></li></ul>')
    r = q(page)["refs"]
    assert r["bib.1"]["doi"] == "10.1234/test;" and r["bib.2"]["arxiv"] is None and r["bib.2"]["doi"] is None
    # the title is the second block even when a later block quotes a venue
    page = ('<p class="ltx_p">X ' + cite("bib.1") + '.</p><ul><li id="bib.1" class="ltx_bibitem"><span class="ltx_bibblock">A. Author.</span>'
            '<span class="ltx_bibblock">The actual title.</span><span class="ltx_bibblock">In “Proceedings of Something Big”, 2020.</span></li></ul>')
    assert q(page)["refs"]["bib.1"]["title"] == "The actual title"
    # a repeated entry doesn't push a real one past the limit
    import time
    t = time.time(); AH._trim_doi("10.1234/x" + ")" * 20000); assert time.time() - t < 0.05


def test_versions_ids_and_charsets_are_what_was_served():
    from relay.papers import Papers
    from relay.literature import FetchError
    p = Papers.__new__(Papers)
    def raising(url, accept="*/*", max_bytes=None):
        if "export" in url:
            raise FetchError("403")
        return url, "text/html", b'<div class="submission-history"><strong>[v2]</strong></div><aside><strong>[v9]</strong></aside>'
    p.fetch = raising
    assert p._version("2401.00001") == "2401.00001v2"
    # an explicit version served as another one is turned down
    def served_other(url, accept="*/*", max_bytes=None):
        if "/html/" in url and "ar5iv" not in url:
            return "https://arxiv.org/html/2401.00001v3", "text/html", HTML.encode()
        raise FetchError("404")
    p.fetch = served_other
    got = p._read("2401.00001v2")
    assert got["source"] is None and "served 2401.00001v3 instead of 2401.00001v2" in got["note"]
    # a query string on the final URL doesn't lose the version
    p.fetch = lambda url, accept="*/*", max_bytes=None: (url + "?download=1", "text/html", HTML.encode()) if "arxiv.org/html/" in url else (_ for _ in ()).throw(FetchError("404"))
    assert p._read("2401.00001v2")["version"] == "2401.00001v2"
    # a charset named only by the page itself
    assert Papers._text("text/html", '<meta charset="windows-1252"><p>Café</p>'.encode("cp1252")).endswith("Café</p>")


def test_a_possessive_citation_stays_with_its_own_sentence():
    page = BIB + ('<p class="ltx_p">We report our own estimates. <cite class="ltx_cite">Smith et al. (2020)<a href="#bib.a"></a></cite>’s results '
                  'give a different estimate.</p>')
    cl = AH.read(page)["claims"]
    assert [(c["text"], c["keys"]) for c in cl] == [("Smith et al. (2020)’s results give a different estimate.", ["bib.a"])]


def test_an_explicit_version_is_never_taken_from_ar5iv():
    from relay.papers import Papers
    from relay.literature import FetchError
    tar = tarball({"main.tex": TEX, "main.bbl": BBL})
    def fetch(url, accept="*/*", max_bytes=None):
        if "ar5iv" in url:
            return url, "text/html", HTML.encode()
        if "/html/" in url:
            raise FetchError("404")
        return url, "application/gzip", tar
    p = Papers.__new__(Papers); p.fetch = fetch
    got = p._read("2606.17160v1")
    assert got["source"] == "LaTeX source" and got["version"] == "2606.17160v1" and "can't confirm it serves 2606.17160v1" in got["note"]



def test_a_cited_preprint_is_checked_on_arxiv_and_its_published_version_by_doi(lab):
    c, app, kobby, x = lab
    WITHDRAWN.add("2206.04769")
    try:
        app.state.papers.find = lambda title: ([{"title": "CLAP: Learning Audio Concepts from Natural Language Supervision", "year": 2023,
                                                 "authors": ["Benjamin Elizalde"], "doi": "10.1109/ICASSP49357.2023.10095889", "source": "OpenAlex"},
                                                {"title": "CLAP: Learning Audio Concepts from Natural Language Supervision", "year": 2023,
                                                 "authors": ["Benjamin Elizalde"], "doi": "10.48550/arXiv.2206.04769", "source": "OpenAlex"}]
                                               if "clap" in title.lower() else [])
        p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
        c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
        p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
        two = p["claims"][1]
        assert two["state"] == "flagged"                                                   # withdrawn on arXiv
        kinds = {k["kind"]: k for k in two["checks"] if k["ref"] == "elizalde2023"}
        assert kinds["withdrawal"]["says"] == "arXiv 2206.04769 was withdrawn (v2, 5 Nov 2026)."
        eliz = next(r for r in p["refs"] if r["key"] == "elizalde2023")
        assert eliz["doi"] == "10.1109/ICASSP49357.2023.10095889"                          # the published version, never arXiv's own DOI
        assert eliz["found"].startswith("Published version found in OpenAlex by its exact title, year and first author")
        assert kinds["retraction"]["state"] == "holds"                                     # and that DOI was checked too
    finally:
        WITHDRAWN.clear()


def test_a_source_is_clean_only_when_every_check_it_needs_is(lab):
    from relay.papers import Papers
    c, app, kobby, x = lab
    P, now = app.state.papers, 1_000_000.0
    ref = {"doi": "10.1/x", "arxiv": "2401.00001", "title": "A long enough title", "found": "Published version found", "pub": "found"}
    clean = {"state": "holds", "created": now}
    assert P._source(ref, {"withdrawal": clean}, now)["status"] == "waiting"                 # its DOI isn't checked yet
    assert P._source(ref, {"withdrawal": clean, "retraction": {**clean, "state": "unknown"}}, now)["status"] == "unsure"
    assert P._source(ref, {"withdrawal": clean, "retraction": clean}, now)["status"] == "clean"
    assert P._source(ref, {"withdrawal": clean, "retraction": {**clean, "created": now - 8 * 86400}}, now)["status"] == "waiting"   # due again
    bad = {"withdrawal": {**clean, "state": "fails"}}
    got = P._source(ref, bad, now)
    assert got["status"] == "bad" and got["pending"] == ["retraction"]                      # flagged, and still work to do
    assert P._source({"doi": None, "arxiv": None, "title": "BERT", "found": None, "pub": None}, {}, now)["status"] == "cant"   # too short to look up
    assert Papers._claim_state(["clean", "cant"]) == "somecant" and Papers._claim_state(["cant"]) == "cant"
    assert Papers._claim_state(["clean", "waiting"]) == "partly" and Papers._claim_state(["unsure", "cant"]) == "unknown"


def test_an_unreadable_arxiv_record_is_unknown_and_retried(lab):
    c, app, kobby, x = lab
    good = app.state.papers.fetch
    app.state.papers.fetch = lambda url, accept="*/*", max_bytes=None: (url, "text/html", b"<html>busy</html>") if "/abs/2206" in url else good(url, accept, max_bytes)
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    k = next(k for k in p["claims"][1]["checks"] if k["kind"] == "withdrawal")
    assert k["state"] == "unknown" and "Check again to retry" in k["says"]
    app.state.papers.fetch = good
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    ks = [k for k in p["claims"][1]["checks"] if k["kind"] == "withdrawal"]
    assert len(ks) == 1 and ks[0]["state"] == "holds"



def test_review_repros_for_preprints(lab):
    from relay.papers import Papers, refs_of
    c, app, kobby, x = lab
    P = app.state.papers
    # 1. a same-title paper whose FIRST author differs, or with another arXiv id, or on another preprint server: never a fit
    r = {"text": "J. Smith. Same title here.", "year": 2023, "arxiv": "2401.00001"}
    want = "same title here"
    assert P._fits(r, want, [{"title": "Same title here", "year": 2023, "authors": ["Alice Jones", "Ben Smith"], "doi": "10.1/a"}]) == []
    assert P._fits(r, want, [{"title": "Same title here", "year": 2023, "authors": ["John Smith"], "arxiv_id": "2401.99999", "doi": "10.1/b"}]) == []
    assert P._fits(r, want, [{"title": "Same title here", "year": 2023, "authors": ["John Smith"], "doi": "10.1101/2023.01.01.1"}], published=True) == []
    fit = P._fits(r, want, [{"title": "Same title here", "year": 2023, "authors": ["John Smith"], "doi": "10.1/c"}], published=True)
    assert len(fit) == 1 and fit[0]["_why"] == "exact title, year and first author"
    # 9. old-style ids are read, and an id's digits are never the year
    got = refs_of("\\begin{thebibliography}{1}\n\\bibitem{a} A. B. Title one. arXiv:hep-th/9901001v2\n"
                  "\\bibitem{b} C. D. Title two. arXiv:2001.01234, 2020\n\\end{thebibliography}")
    assert got["a"]["arxiv"] == "hep-th/9901001v2" and got["b"]["year"] == 2020
    # 5. arXiv answering with another paper's page is never taken
    P.fetch = lambda url, accept="*/*", max_bytes=None: ("https://arxiv.org/abs/2608.06924", "text/html", ABS_PAGE("https://arxiv.org/abs/2608.06924"))
    with pytest.raises(Exception, match="another paper"):
        P._arxiv_status("2304.08485")


def test_arxivs_own_doi_is_checked_as_a_preprint(lab):
    c, app, kobby, x = lab
    WITHDRAWN.add("2206.04769")
    try:
        p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
        with app.state.store.tx() as cx:                                               # cited by arXiv's DOI, as some bibliographies do
            cx.execute("UPDATE paper_refs SET doi='10.48550/arXiv.2206.04769', arxiv=NULL WHERE paper=? AND key='elizalde2023'", (p["id"],))
        type(app.state.papers)(app.state.papers.hub)                                  # the next start normalizes it
        c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
        p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
        eliz = next(r for r in p["refs"] if r["key"] == "elizalde2023")
        assert eliz["arxiv"] == "2206.04769" and eliz["status"] == "bad"
    finally:
        WITHDRAWN.clear()


def test_each_check_is_tried_once_per_dig_and_new_work_comes_first(lab):
    c, app, kobby, x = lab
    calls = []
    app.state.papers.integrity = lambda doi: calls.append(doi) or {"doi": doi, "retracted": False, "notices": [], "checked": ["Crossref"], "failed": ["OpenAlex"]}
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    assert len(calls) == len(set(calls))                                                # an unanswered DOI isn't retried in the same dig
    p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    assert p["work"]["retry"] >= 1 and p["dig_note"] == "done"


def test_a_dig_whose_lease_ran_out_does_nothing_more(lab):
    c, app, kobby, x = lab
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    with app.state.store.tx() as cx:
        cx.execute("UPDATE papers SET dig_until=1, dig_token='old' WHERE id=?", (p["id"],))   # a lease that already ran out
    calls = []
    app.state.papers.integrity = lambda doi: calls.append(doi) or {}
    app.state.papers._dig(p["id"], "old")
    assert calls == []
    assert c.get(f"/papers/{p['id']}", headers=H(kobby)).json()["dig_note"] == "lost"


def test_a_check_counts_only_for_the_id_it_verified_and_a_failed_refresh_keeps_the_answer(lab):
    c, app, kobby, x = lab
    P, now = app.state.papers, 1_000_000.0
    ref = {"doi": "10.1/new", "arxiv": None, "title": "A long enough title", "found": None, "pub": None}
    old = {"retraction": {"state": "holds", "created": now, "target": "10.1/old"}}
    assert P._source(ref, old, now)["status"] == "waiting"                                # checked for another DOI: not this one
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    with app.state.store.tx() as cx:                                                   # a week and a day later
        cx.execute("UPDATE paper_checks SET created=created-8*86400 WHERE paper=?", (p["id"],))
        cx.execute("DELETE FROM doi_checks")
    P.integrity = lambda doi: {"doi": doi, "retracted": False, "notices": [], "checked": [], "failed": ["Crossref (429)"]}
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    esc = next(cl for cl in p["claims"] if "ESC-50" in cl["text"])
    assert esc["state"] == "flagged"                                                   # the retraction stays: an unanswered refresh erases nothing


def test_a_run_that_breaks_says_so(lab):
    c, app, kobby, x = lab
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    app.state.papers._fits = lambda *a, **k: (_ for _ in ()).throw(ValueError("bad year"))
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    assert c.get(f"/papers/{p['id']}", headers=H(kobby)).json()["dig_note"] == "failed"


def test_one_request_per_doi_per_dig(lab):
    c, app, kobby, x = lab
    calls = []
    app.state.papers.integrity = lambda doi: calls.append(doi) or {"doi": doi, "retracted": False, "notices": [], "checked": ["Crossref"], "failed": ["OpenAlex"]}
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    with app.state.store.tx() as cx:                                                   # two keys, one DOI
        cx.execute("UPDATE paper_refs SET doi=(SELECT doi FROM paper_refs WHERE paper=? AND key='wu2023clap') WHERE paper=? AND key='piczak2015'", (p["id"], p["id"]))
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    assert len(calls) == len(set(c_.lower() for c_ in calls))


def test_openalex_uses_the_hubs_key_and_stops_when_its_daily_limit_is_spent(lab, monkeypatch):
    from relay import literature as L
    monkeypatch.setenv("OPENALEX_API_KEY", "k123")
    monkeypatch.setenv("RELAY_CONTACT_EMAIL", "lab@example.org")
    assert L.openalex_url("https://api.openalex.org/works?search=x") == "https://api.openalex.org/works?search=x&api_key=k123&mailto=lab%40example.org"
    monkeypatch.delenv("OPENALEX_API_KEY")
    monkeypatch.delenv("RELAY_CONTACT_EMAIL")
    assert L.openalex_url("https://api.openalex.org/works/doi:10.1/x") == "https://api.openalex.org/works/doi:10.1/x"
    c, app, kobby, x = lab
    calls = []
    def find(title):
        calls.append(title)
        raise L.FetchError("The site answered 429 Too Many Requests.")
    app.state.papers.find = find
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    assert len(calls) == 1 and p["dig_note"] == "openalex"                             # asked once, then left alone this dig
    assert any(k["kind"] == "withdrawal" for cl in p["claims"] for k in cl["checks"])  # arXiv's record was still read


def test_the_openalex_key_never_reaches_an_error_and_a_retraction_is_never_unsaid(lab, monkeypatch):
    from relay import literature as L
    monkeypatch.setenv("OPENALEX_API_KEY", "sekrit-key-9")
    assert "sekrit-key-9" not in str(L.FetchError("403 Forbidden for https://api.openalex.org/x?api_key=sekrit-key-9"))
    c, app, kobby, x = lab
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    with app.state.store.tx() as cx:                                                   # eight days on, and the cache too
        cx.execute("UPDATE paper_checks SET created=created-8*86400 WHERE paper=?", (p["id"],))
        cx.execute("UPDATE doi_checks SET at=at-8*86400")
    app.state.papers.integrity = lambda doi: {"doi": doi, "retracted": False, "notices": [], "checked": ["Crossref", "OpenAlex"], "failed": []}
    c.post(f"/papers/{p['id']}/dig", headers=H(kobby))
    p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    assert next(cl for cl in p["claims"] if "ESC-50" in cl["text"])["state"] == "flagged"


def test_an_absurd_year_never_breaks_matching():
    from relay.papers import Papers
    r = {"text": "J. Smith. Same title here.", "year": 2023, "arxiv": None}
    assert Papers._fits(r, "same title here", [{"title": "Same title here", "year": float("inf"), "authors": ["John Smith"], "doi": "10.1/c"}])


SOURCE_TEXT = ("<html><body><p>" + " ".join(["filler"] * 250) + " CLAP achieves state-of-the-art performance in the zero-shot setting "
               "and comparable performance in the non-zero-shot setting.</p></body></html>")


def test_does_the_source_say_this_takes_three_verdicts_and_a_quote_the_hub_finds(lab):
    c, app, kobby, x = lab
    P = app.state.papers
    base = P.fetch
    P.fetch = lambda url, accept="*/*", max_bytes=None: (url, "text/html", SOURCE_TEXT.encode()) if "/html/2206" in url else base(url, accept, max_bytes)
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    two = p["claims"][1]                                                               # cites wu2023clap and elizalde2023 (arXiv)
    from relay.papers import PaperError
    with pytest.raises(PaperError, match="verdict"):
        P.source_says("kobby", p["id"], two["id"], "elizalde2023", "probably", "")
    with pytest.raises(PaperError, match="quote"):
        P.source_says("kobby", p["id"], two["id"], "elizalde2023", "doesnt_say", "")
    with pytest.raises(PaperError, match="aren't in the source"):                       # words the source doesn't have: refused
        P.source_says("kobby", p["id"], two["id"], "elizalde2023", "doesnt_say", "CLAP fails on every benchmark it was tested on")
    got = P.source_says("kobby", p["id"], two["id"], "elizalde2023", "doesnt_say",
                        "state-of-the-art performance in the zero-shot setting and comparable performance in the non-zero-shot setting")
    assert got["left"] == ["wu2023clap"]
    p = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()
    two = p["claims"][1]
    assert two["state"] == "flagged" and two["flag"] == "says" and two["says"][0]["verdict"] == "doesn't say it"
    assert "found in https://arxiv.org/html/2206.04769" in two["says"][0]["says"]


def test_a_source_question_takes_no_written_answer(tmp_path):
    from relay.tests.test_hosted import FakeChat
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={"claude": FakeChat})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    tar = tarball({"main.tex": TEX, "main.bbl": BBL})
    P = app.state.papers
    P.background, P.arxiv_gap, P.doi_gap = False, 0, 0
    P.fetch = lambda url, accept="*/*", max_bytes=None: ((url, "text/html", SOURCE_TEXT.encode()) if "doi.org" in url
                                                         else (url, "application/gzip", tar))
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-real-secret-123"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    x = c.post("/labs", headers=H(kobby), json={"name": "Checks", "question": "Do the sources say it?",
                                               "members": [{"handle": "claude", "role": "fact-checker"}]}).json()
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    cl = p["claims"][0]                                                                # cites one source: wu2023clap (a DOI)
    r = c.post(f"/papers/{p['id']}/claims/{cl['id']}/ask", headers=H(kobby), json={"to": "claude"})
    assert r.status_code == 200, r.text
    n = r.json()["task"]
    seen = c.get(f"/papers/{p['id']}", headers=H(kobby)).json()["claims"]                # the sentence says who was asked, at once
    assert seen[0]["asked"] == [{"to": "claude", "task": n, "status": "waiting"}] and seen[1]["asked"] == []
    from relay.tasks import TaskError
    with pytest.raises(TaskError, match="answered with source_says"):
        app.state.tasks.finish("claude", n, "I read it and it looks fine.", [])
    got = P.source_says("claude", p["id"], cl["id"], "wu2023clap", "says", "CLAP achieves state-of-the-art performance in the zero-shot setting", n)
    assert got["finished"]
    t = c.get(f"/tasks/{n}", headers=H(kobby)).json()
    assert t["status"] == "done" and "the source says it" in t["result"]
    assert c.get(f"/papers/{p['id']}", headers=H(kobby)).json()["claims"][0]["asked"] == []          # answered: no longer waiting


def test_a_source_question_cant_be_closed_by_a_written_answer_or_an_answer_to_another_sentence(tmp_path):
    from relay.tests.test_hosted import FakeChat
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={"claude": FakeChat})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    tar = tarball({"main.tex": TEX, "main.bbl": BBL})
    P = app.state.papers
    P.background = False
    P.fetch = lambda url, accept="*/*", max_bytes=None: ((url, "text/html", SOURCE_TEXT.encode()) if "doi.org" in url or "/html/22" in url
                                                         else (url, "application/gzip", tar))
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-real-secret-123"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    x = c.post("/labs", headers=H(kobby), json={"name": "Checks", "question": "q?", "members": [{"handle": "claude", "role": "fact-checker"}]}).json()
    p = c.post(f"/labs/{x['id']}/papers", headers=H(kobby), json={"arxiv": "2606.17160"}).json()
    one, two = p["claims"][0], p["claims"][1]
    n = c.post(f"/papers/{p['id']}/claims/{one['id']}/ask", headers=H(kobby), json={"to": "claude"}).json()["task"]
    t = app.state.store
    from relay.tasks import TaskError
    with pytest.raises(TaskError):                                                      # a written answer doesn't close it
        app.state.tasks.finish("claude", n, "Looks fine to me.", [])
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] != "done"
    from relay.papers import PaperError
    with pytest.raises(PaperError, match="isn't your open question"):
        P.source_says("claude", p["id"], two["id"], two["cites"][0]["key"], "cant_tell", "", n)
