"""The evidence gate, gates version 5: a claim cites a source's sentences by pointer (ev_…#s12-14, from find_in_source)
or quotes it word for word, and the page shows the source's own words, never the agent's typing. Each way version 4's
90% match let changed words through is refused, with the closest real passage and its pointer; what PDFs do to text
still reads the same; and a two-column PDF is read in reading order."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from relay import literature as L
from relay import planted as PL
from relay import provenance as P
from relay.hub import create_app

ADMIN = "evidence-pointers-admin-token-123456"
H = lambda t: {"Authorization": f"Bearer {t}"}
PAGE = PL.PAGE                       # two sentences: the 1B gain, then "within noise at 3B"


@pytest.fixture
def env(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    head = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    cc = c.post("/agents", headers=H(head), json={"handle": "cc", "provider": "claude"}).json()["token"]
    lab = c.post("/labs", headers=H(head), json={"name": "Pointers", "question": "Does short-first help?",
                                                 "members": [{"handle": "cc", "role": "lead"}]}).json()
    return c, app, head, cc, lab


def task_with(app, lab, page=PAGE, kind="page", ref="https://example.org/paper"):
    st = app.state
    with st.store.tx() as c:
        row = c.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
        n = st.tasks.give(c, row["head"], lab["id"], "cc", "Find it.")["task"]["id"]
        ev = st.provenance.record(c, lab["id"], n, "cc", kind, ref, page, title="Short-first ordering")
    return n, ev


def check(app, lab, claims):
    with app.state.store.ro() as c:
        return app.state.provenance.check_claims(c, lab["id"], claims, "cc")


def refused(app, lab, claims) -> str:
    with pytest.raises(P.ClaimError) as e:
        check(app, lab, claims)
    return str(e.value)


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}}).json()["result"]
    return r["content"][0]["text"], r


# ------------------------------------------------------------------ sentences and pointers
def test_sentences_are_numbered_the_same_way_every_time():
    text = ("We trained ten seeds (Lo et al., 2020). Fig. 2 shows the gain, e.g. BERT gains 2.1 points. "
            "The effect is small.\n\nA new paragraph starts here")
    ss = P.sentences(text)
    said = [text[a:b] for a, b in ss]
    assert said == ["We trained ten seeds (Lo et al., 2020).", "Fig. 2 shows the gain, e.g. BERT gains 2.1 points.",
                    "The effect is small.", "A new paragraph starts here"]
    assert P.sentences(text) == ss and P.span_of(text, text.index("BERT"), text.index("small")) == (2, 3)
    assert P.passage(text, 2, 3) == (ss[1][0], ss[2][1]) and P.passage(text, 3, 9) is None
    log = "step 1\nMETRIC name=acc value=41.2 seed=1 arm=new\ndone"
    assert [log[a:b] for a, b in P.sentences(log, lines=True)] == ["step 1", "METRIC name=acc value=41.2 seed=1 arm=new", "done"]
    table = "x " * 700                                     # no full stop anywhere: cut, never one huge sentence
    assert all(b - a <= P.SENT_MAX for a, b in P.sentences(table))


def test_a_pointer_needs_no_quote_and_keeps_the_sources_words(env):
    c, app, head, cc, lab = env
    n, ev = task_with(app, lab)
    [x] = check(app, lab, [{"text": "Short-first ordering helps long documents at 1B", "evidence": f"{ev}#s1"}])
    assert x["quote"] == PAGE.split(" Gains")[0] and x["span"] == "s1" and x["status"] == "verified" and x["kind"] == "source"
    [y] = check(app, lab, [{"text": "It fades with size", "evidence": f"{ev}#s1-2", "quote": "anything the agent typed"}])
    assert y["quote"] == PAGE and y["span"] == "s1-2"           # the pointer stands; the typing is never kept
    assert "isn't there" in refused(app, lab, [{"text": "x", "evidence": f"{ev}#s3"}])
    assert "isn't a pointer" in refused(app, lab, [{"text": "x", "evidence": f"{ev}#p1"}])
    assert "the claim says 3" in refused(app, lab, [{"text": "It helps at 3B", "evidence": f"{ev}#s1"}])
    assert check(app, lab, [{"text": "Within noise at 3B", "evidence": f"{ev}#s2"}])     # 3 is in that sentence
    with app.state.store.tx() as conn:
        conn.execute("UPDATE evidence SET retracted=1 WHERE id=?", (ev,))
    assert "retracted" in refused(app, lab, [{"text": "x", "evidence": f"{ev}#s1"}])


def test_a_pointer_to_a_failed_run_still_cant_back_a_claim(env):
    c, app, head, cc, lab = env
    with app.state.store.tx() as conn:
        conn.execute("INSERT INTO code_runs(id,task,lab,by,code,stdout,exit_code,seconds,created) VALUES (77,0,?,?,?,?,1,1.0,1.0)",
                     (lab["id"], "cc", "print(1)", "METRIC acc value=1 seed=1 arm=new"))
    n, ev = task_with(app, lab, page="METRIC acc value=1 seed=1 arm=new\nTraceback", kind="run", ref="code_run:77")
    assert "exited with code 1" in refused(app, lab, [{"text": "ran", "kind": "run", "evidence": f"{ev}#s1"}])


# ------------------------------------------------------------------ typed quotes are exact
@pytest.mark.parametrize("kind,claim,quote,page", PL.ALTERED, ids=[a[0] for a in PL.ALTERED])
def test_each_change_version_4_let_through_is_refused(env, kind, claim, quote, page):
    c, app, head, cc, lab = env
    n, ev = task_with(app, lab, page=page)
    why = refused(app, lab, [{"text": claim, "evidence": ev, "quote": quote}])
    assert f"{ev}#s" in why                                 # the real passage's pointer, for one more try
    if kind == "word_swap":
        assert "the source says “improved” where the quote says “hurt”" in why
    if kind == "word_added":
        assert "“always”" in why
    if kind == "words_dropped":
        assert "leaves out “only”" in why
    if kind == "negated_fragment":
        assert "negation" in why and "We do not find that dropout helps." in why
    if kind == "number_elsewhere":
        assert "the claim says 3" in why
    r = P.quote_check(quote, page)                          # the open gate gives the same answer
    assert not r["found"] if kind != "number_elsewhere" else r["found"]    # (that one is about the claim, not the quote)


# ------------------------------------------------------------------ a pointer's claim is checked against its sentences
@pytest.mark.parametrize("kind,claim,span,page", PL.POINTED, ids=[a[0] for a in PL.POINTED])
def test_each_change_made_in_the_claims_own_words_is_refused_by_pointer(env, kind, claim, span, page):
    c, app, head, cc, lab = env
    n, ev = task_with(app, lab, page=page)
    why = refused(app, lab, [{"text": claim, "evidence": f"{ev}#{span}"}])
    assert f"{ev}#s" in why
    want = {"word_swap": "the claim says the opposite of what they say (they say “improved”)",
            "word_added": "the claim says “always”, and they don't",
            "words_dropped": "they say “We do not find that dropout helps”, with a negation",
            "negated_fragment": "they say “We do not find that dropout helps”, with a negation",
            "number_elsewhere": "the claim says 3"}[kind]
    assert want in why, why


def test_honest_claims_by_pointer_still_pass(env):
    c, app, head, cc, lab = env
    n, ev = task_with(app, lab)
    m, neg = task_with(app, lab, page=PL.NEGATED, ref="https://example.org/dropout")
    for text, cite in (("Short-first ordering improves long-document accuracy at 1B", f"{ev}#s1"),
                       ("Short-first ordering helps at 1B, by 2.1 points", f"{ev}#s1"),
                       ("The gain is within noise at 3B", f"{ev}#s2"),
                       ("Short-first ordering doesn't help at 3B", f"{ev}#s2"),          # a negation of its own, said its way
                       ("Dropout hurts accuracy in larger models", f"{neg}#s2"),
                       ("The authors do not find that dropout helps", f"{neg}#s1"),
                       ("Dropout does not help, except calibration in the smallest model", f"{neg}#s1-2")):
        assert check(app, lab, [{"text": text, "evidence": cite}]), text
    t = "The model is robust and cannot be attributed to chance. It is not only faster but also better."
    assert P.agrees("The model is robust", t) is None                       # the negation is another part's
    assert P.agrees("It is faster", t) is None                              # "not only X" says X
    assert P.agrees("It does not hurt accuracy", "It hurts accuracy.")      # the claim negates what they say
    assert P.agrees("Ordering reduces the error", "Ordering improves accuracy.") is None   # a quantity's direction isn't a reversal


def test_a_typed_quote_that_is_right_still_cant_carry_a_reversed_claim(env):
    c, app, head, cc, lab = env
    n, ev = task_with(app, lab)
    why = refused(app, lab, [{"text": "Short-first ordering hurts at 1B", "evidence": ev,
                              "quote": "short-first ordering improved long-document accuracy by 2.1 points at 1B"}])
    assert "the claim says the opposite" in why


def test_a_pointer_with_a_huge_number_is_refused_plainly(env):
    c, app, head, cc, lab = env
    n, ev = task_with(app, lab)
    why = refused(app, lab, [{"text": "x", "evidence": f"{ev}#s" + "9" * 5000}])
    assert "isn't a pointer the hub knows" in why and len(why) < 600
    assert "isn't there" in refused(app, lab, [{"text": "x", "evidence": f"{ev}#s9999999"}])


def test_signs_symbols_and_negating_words_count():
    t = ("The difference was significant (p < 0.05) on every task. Here x ≠ y. Results: a ≥ 3 for all runs. "
         "The learning rate was 1e-5 and the change −2.1 points, or − 0.4 on the second. We saw a non-significant gain. "
         "Plots of 10 m² gave results³ that held.")
    for q in ("significant (p > 0.05) on every task", "Here x = y", "a ≤ 3 for all runs", "a 3 for all runs",
              "The learning rate was 1e+5", "The learning rate was 1e5", "the change 2.1 points", "or 0.4 on the second",
              "We saw a significant gain", "Plots of 10 m gave"):
        assert not P.quote_check(q, t)["found"], q
    for q in ("significant (p<0.05) on every task", "Here x != y", "a >= 3 for all runs", "The learning rate was 1e−5",
              "the change -2.1 points", "We saw a non-significant gain", "Plots of 10 m2 gave results that held"):
        assert P.quote_check(q, t)["found"], (q, P.quote_check(q, t)["problem"])
    assert P.numbers_in("1e-5 1e+5 1e-05 2.1e3") == {"1e-5", "1e5", "2.1e3"} and P.numbers_in("by − 2.1") == {"-2.1"}
    assert P.negations("non-significant, insignificant, ineffective, not only, non-rationale") == 3


def test_only_citations_shaped_like_names_and_years_are_left_out():
    t = ("Method X beats Y (Except on ImageNet, where it lost in 2021) on all benchmarks. "
         "Prior work (Lo et al., 2020; Wiesler & Ney, 2011a) and (see Hyva\u0308rinen and Oja, 2000) agree.")
    assert not P.quote_check("Method X beats Y on all benchmarks", t)["found"]       # a parenthetical that says something
    assert P.quote_check("Prior work and agree", t)["found"]
    assert P.quote_check("Prior work (Lo et al., 2020; Wiesler & Ney, 2011a) and", t)["found"]
    assert P.quote_check("al., 2020; Wiesler & Ney, 2011a) and", t)["found"]          # starts inside one: as printed


def test_each_part_between_dots_needs_two_words(env):
    c, app, head, cc, lab = env
    t = "Method A wins on task one. Filler sentence number words here. Method B loses everywhere."
    r = P.quote_check("Method A wins … everywhere", t)
    assert not r["found"] and "one word between" in r["problem"]
    assert P.quote_check("Method A wins … loses everywhere", t)["found"]
    assert P.quote_check("by B = {x1...m }", "We want to preserve it, by B = {x1...m }. Next.")["found"]   # the source's own dots
    n, ev = task_with(app, lab, page=t)
    why = refused(app, lab, [{"text": "A wins", "evidence": ev, "quote": "Method A wins … everywhere"}])
    assert "one word between" in why and f"{ev}#s1-3" in why


def test_every_refused_quote_hands_back_a_pointer(env):
    c, app, head, cc, lab = env
    long = " ".join(f"Sentence {i} is about nothing much." for i in range(30)) + " " + PAGE
    n, ev = task_with(app, lab, page=long)
    why = refused(app, lab, [{"text": "x", "evidence": ev, "quote": "the zebra herd crossed long-document rivers at dawn"}])
    assert "nothing in it comes close" in why and f"{ev}#s31" in why
    why = refused(app, lab, [{"text": "x", "evidence": ev, "quote": "zebra quokka"}])
    assert "none of its words are" in why


def test_the_word_cache_holds_under_many_threads():
    import threading
    texts = [f"Text {i} says the gain was {i}.1 points. " * 50 for i in range(20)]
    errors = []

    def work(k):
        try:
            for j in range(40):
                t = texts[(k + j) % len(texts)]
                assert P.find_exact(f"the gain was {(k + j) % len(texts)}.1 points", t) is not None
                P.sentences(t)
        except Exception as e:                                  # noqa: BLE001 - any error is the failure
            errors.append(repr(e))
    threads = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for x in threads:
        x.start()
    for x in threads:
        x.join()
    assert errors == [] and len(P._CACHE) <= P.CACHE_MAX
    assert all(isinstance(k[1], bytes) and len(k[1]) == 32 for k in P._CACHE)    # keyed by sha256, not by the text
    assert P.letters(texts[0])[1].typecode == "i"


def test_honest_quotes_read_the_same_however_the_pdf_mangled_them():
    pdf = ("We find that the curric-\nulum eﬀect is small: the ﬁnal improvement (0.3 ± 0.1)\n  is within one standard\n"
           "deviation. This S UP PORTS the claim[12] made earlier¹. Prior work (Lo et al., 2020; Wang, 2019a) used α = 0.5 "
           "and reported a 2.1% gain. It’s “robust” across seeds – mostly.")
    for q in ("the curriculum effect is small", "The final improvement (0.3 ± 0.1) is within one standard deviation",
              "This SUPPORTS the claim made earlier", "this supports the claim [12] made earlier",
              "Prior work used alpha = 0.5 and reported a 2.1 percent gain", "It's \"robust\" across seeds - mostly",
              "We find that … the final improvement (0.3 ± 0.1) is within one standard deviation"):
        r = P.quote_check(q, pdf)
        assert r["found"], (q, r["problem"])
        assert r["passage"].startswith(r["matched"].split()[0][:3]) or r["passage"].startswith("We")
    assert not P.quote_check("the curriculum effect is large", pdf)["found"]
    assert not P.quote_check("rriculum effect", pdf)["found"]          # a quote starts where a word does
    assert P.quote_check("模型准确率提高", "我们的模型准确率提高了2个百分点")["found"]   # a part of a CJK run


def test_the_open_quote_check_follows_the_same_rule(env):
    c, app, head, cc, lab = env
    r = c.post("/v1/quote-check", headers=H(head), json={"quote": "short-first ordering improved … at 1B", "text": PAGE}).json()
    assert r["found"] and r["sentences"] == "s1" and r["passage"] == PAGE.split(" Gains")[0] and "gates version 5" in r["rule"]
    r = c.post("/v1/quote-check", headers=H(head), json={"quote": PL.ALTERED[0][2], "text": PAGE}).json()
    assert not r["found"] and "“hurt”" in r["problem"] and r["closest"]["sentences"] == "s1"


# ------------------------------------------------------------------ find_in_source, over MCP, then cite what it found
def test_find_in_source_gives_pointers_an_agent_can_cite(env):
    c, app, head, cc, lab = env
    long = " ".join(f"Sentence {i} is about nothing much." for i in range(40)) + " " + PAGE + " The end."
    n, ev = task_with(app, lab, page=long)
    tools = {t["name"]: t for t in c.post("/mcp", headers=H(cc), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]}
    assert "find_in_source" in tools and tools["find_in_source"]["annotations"]["readOnlyHint"]
    text, r = mcp(c, cc, "find_in_source", {"task": n, "evidence": ev, "query": "short-first long-document accuracy"})
    assert not r.get("isError"), text
    found = re.findall(rf"{ev}#s\d+(?:-\d+)?", text)
    assert found and found[0] == f"{ev}#s41" and "improved long-document accuracy" in text
    assert len(text) < 1500                                  # pointers and short text, not the source
    text, r = mcp(c, cc, "find_in_source", {"task": n, "evidence": "ev_0000000000", "query": "x"})
    assert r.get("isError") and "isn't evidence in this lab" in text
    text, r = mcp(c, cc, "find_in_source", {"task": n, "evidence": ev, "query": "zebra"})
    assert "Nothing in it matches" in text
    mcp(c, cc, "start_task", {"task": n})
    text, r = mcp(c, cc, "finish_task", {"task": n, "result": "It helps at 1B.", "claims": [
        {"text": "Short-first ordering helps at 1B", "evidence": found[0]}]})
    assert not r.get("isError"), text
    shown = c.get(f"/tasks/{n}/claims", headers=H(head)).json()
    assert shown[0]["quote"] == PAGE.split(" Gains")[0] and shown[0]["pointer"] == found[0]
    assert shown[0]["context"]["match"] == shown[0]["quote"]
    nb = json.dumps(c.get(f"/labs/{lab['id']}/notebook", headers=H(head)).json())
    assert PAGE.split(" Gains")[0] in nb


def test_find_in_source_is_on_the_hosted_agents_tool_list():
    from relay import hosted
    t = next(x for x in hosted.TOOLS if x["name"] == "find_in_source")
    assert t["schema"]["required"] == ["evidence", "query"] and len(t["description"]) < 300


# ------------------------------------------------------------------ the page shows the source's words
def test_a_claim_made_before_version_5_shows_the_sources_words(env):
    c, app, head, cc, lab = env
    n, ev = task_with(app, lab)
    start, end = 0, PAGE.index(" Gains") - 1
    with app.state.store.tx() as conn:                    # stored as version 4 kept it: the agent's own typing
        conn.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (n,))
        conn.execute("INSERT INTO claims(id,lab,task,step,by,text,kind,evidence,quote,start,end,score,status,created) "
                     "VALUES ('cl_old',?,?,0,'cc','It hurts','source',?,?,?,?,0.94,'verified',1.0)",
                     (lab["id"], n, ev, "Across ten seeds, short-first ordering hurt long-document accuracy by 2.1 points at 1B", start, end))
    with app.state.store.ro() as conn:
        lab_view = app.state.provenance.of_lab(conn, lab["id"])[n][0]
        bare = app.state.provenance.of_task(conn, n, context=False)[0]
    for x in (lab_view, bare, c.get(f"/tasks/{n}/claims", headers=H(head)).json()[0]):
        assert "improved" in x["quote"] and "hurt" not in x["quote"] and x["pointer"] is None


# ------------------------------------------------------------------ receipts, and the version
def test_version_5_receipts_verify_and_older_ones_still_do(tmp_path):
    from relay import hypotheses as HY
    from relay import receipt as RC
    assert HY.GATES_VERSION == 5 and HY.VERIFIABLE == (3, 4, 5)
    signer = RC.Signer(str(tmp_path))
    eligible = [{"arm": a, "seed": i, "value": v, "run": "code_run:1"} for a, vs in (("base", [40.0, 40.4, 40.8]), ("new", [42.0, 42.3, 42.5]))
                for i, v in enumerate(vs)]
    d = HY.directed_test([dict(u, task=None) for u in eligible], "new", "base", True, 3)
    body = {"kind": RC.KIND, "v": 1, "hypothesis": {"id": "hy_x", "bar": False},
            "test": {"metric": "acc", "arm": "new", "baseline": "base", "higher": True, "seeds": 3},
            "gates": {"code": {"state": "pass", "why": "pass"}},
            "counted": {"eligible": eligible, "rows": [{k: u[k] for k in ("arm", "seed", "value", "run")} for u in d["rows"]],
                        "p_win": d["p_win"], "p_loss": d["p_loss"]},
            "evidence": [{"task": 1, "claim": "It helps at 1B", "kind": "source", "status": "verified", "span": "s1",
                          "quote": PAGE.split(" Gains")[0], "start": 0, "end": 91}]}
    for v in (3, 4, 5):
        assert RC.verify(json.loads(json.dumps(signer.sign({**body, "gates_version": v}))), signer.public.hex()) == []


def test_a_receipt_says_which_rule_each_quote_was_matched_under(env, tmp_path, capsys):
    from relay import receipt as RC
    c, app, head, cc, lab = env
    h = c.post(f"/labs/{lab['id']}/hypotheses", headers=H(head), json={"text": "Short-first ordering helps at 1B"}).json()
    st = app.state
    with st.store.tx() as conn:
        row = conn.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
        a = st.tasks.give(conn, row["head"], lab["id"], "cc", "Find it.", hypothesis=h["id"])["task"]["id"]
        b = st.tasks.give(conn, row["head"], lab["id"], "cc", "Find more.", hypothesis=h["id"])["task"]["id"]
        ev = st.provenance.record(conn, lab["id"], a, "cc", "page", "https://example.org/paper", PAGE)
    st.tasks.finish("cc", a, "Found it.", [], finding="supports", claims=[{"text": "It helps at 1B", "evidence": f"{ev}#s1"}])
    with st.store.tx() as conn:                       # a claim matched under version 4, in an idea judged again since
        conn.execute("UPDATE lab_tasks SET status='done', finding='supports' WHERE id=?", (b,))
        conn.execute("INSERT INTO claims(id,lab,task,step,by,text,kind,evidence,quote,start,end,score,status,created) "
                     "VALUES ('cl_v4',?,?,0,'cc','It helps','source',?,'short-first ordering improved accuracy',0,90,0.92,'verified',1.0)",
                     (lab["id"], b, ev))
    r = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(head)).json()
    rules = {e["claim"]: e.get("quote_rule") for e in r["evidence"]}
    assert rules == {"It helps at 1B": 5, "It helps": 4}, rules
    key = c.get("/v1/receipt-key").json()["key"]
    assert RC.verify(r, key) == []
    f = tmp_path / "r.json"
    f.write_text(json.dumps(r, ensure_ascii=False))
    assert RC.main(["verify", str(f), "--key", key]) == 0
    assert "1 of its quotes was matched before gates version 5" in capsys.readouterr().out


def test_a_checker_and_the_notebook_see_a_long_passage_cut(env):
    from relay import tasks as T
    long = "word " * 900
    text = T.checking_text({"id": 1, "owner": "cc", "what": "x", "result": "r", "claims": [
        {"text": "t", "status_words": "Verified", "kind": "source", "quote": long, "pointer": "ev_0123456789#s1-4",
         "evidence": {"title": "P", "url": "u"}}]})
    line = next(x for x in text.splitlines() if "ev_0123456789#s1-4" in x)
    assert len(line) < T.QUOTE_SHOWN + 200 and line.endswith("…”")


# ------------------------------------------------------------------ PDFs in reading order
def test_a_two_column_pdf_is_read_one_column_after_the_other():
    pytest.importorskip("fpdf")
    import shutil
    if not shutil.which("pdftotext"):
        pytest.skip("pdftotext isn't installed")
    from fpdf import FPDF
    words = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu".split()
    left = [f"Left line {i} says {w} and goes on a little" for i, w in enumerate(words)]
    right = [f"Right line {i} tells {w} its own story too" for i, w in enumerate(words)]
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=10)
    for i, (a, b) in enumerate(zip(left, right)):
        pdf.text(15, 30 + i * 5, a)
        pdf.text(110, 30 + i * 5, b)
    text = L.pdf_text(bytes(pdf.output()))
    assert P.quote_check(" ".join(left), text)["found"] and P.quote_check(" ".join(right), text)["found"]
