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
    assert first["claims"][0]["state"] == "unknown" and "Dig again" in first["claims"][0]["checks"][0]["says"]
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
            return url, "text/html", b"<a href='/abs/2606.17160v1'>v1</a> <a href='/abs/2606.17160v3'>v3</a> 2606.171601v9"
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
    assert p["source_sha256"] == hashlib.sha256(HTML.encode()).hexdigest()               # what was read, exactly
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
