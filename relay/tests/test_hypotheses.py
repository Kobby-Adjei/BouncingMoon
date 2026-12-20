"""Hypotheses move through gates the hub works out from the record: backed claims (no retracted sources), runs whose
effect beats the seed spread, and a check by someone else (another company's agent when the lab has one). A refuted
hypothesis stays on the board with why, so nobody repeats it; the head can always overrule."""
import json

import pytest
from fastapi.testclient import TestClient

from relay import hypotheses as HY
from relay import literature as L
from relay.hub import create_app
from relay.tasks import TaskError
from relay.tests.test_hosted import ADMIN, H, SCRIPT, FakeChat, setup

PAGE = b"<html><body><p>Across ten seeds, short-first ordering improved long-document accuracy by 2.1 points at 1B.</p></body></html>"


@pytest.fixture
def board(tmp_path, monkeypatch):
    """A lab whose agents don't start by themselves (the test plays them), with Claude and GPT from two companies."""
    SCRIPT.clear()
    monkeypatch.setattr(L, "get", lambda url, **kw: (url, "text/html", PAGE))
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")},
                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    labx = setup(c, kobby)
    c.post("/hosted/keys", headers=H(kobby), json={"provider": "openai", "key": "sk-openai-test-123"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "gpt", "role": "fact-checker"})
    return c, app, kobby, labx


def give(app, lab_id, to, what, **kw):
    with app.state.store.tx() as cx:
        return app.state.tasks.give(cx, "kobby", lab_id, to, what, **kw)["task"]["id"]


def opened(app, labx, who, task, url="https://example.org/liu"):
    import re
    out = app.state.hosted.call(who, {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}, "fetch_url", {"url": url}, task)
    return re.search(r"ev_[0-9a-f]{10}", out).group()


def hyp(c, kobby, labx, text, bar=False):
    return c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": text, "bar": bar}).json()


def test_metrics_are_read_from_output_and_tested_against_the_seed_spread():
    out = "\n".join([f"METRIC name=acc value={v} seed={i} arm=base" for i, v in enumerate([40.0, 40.4, 40.8])]
                    + [f"METRIC name=acc value={v} seed={i} arm=short" for i, v in enumerate([42.0, 42.3, 42.5])] + ["noise line"])
    ms = HY.parse_metrics(out)
    assert len(ms) == 6 and ms[0] == {"name": "acc", "value": 40.0, "seed": "0", "arm": "base"}
    t = HY.seed_test(ms)
    assert t["best"] == "short" and round(t["effect"], 2) == 1.87 and round(t["spread"], 2) == 0.8 and t["beats_noise"] and t["p"] < 0.01
    close = HY.seed_test([{"arm": a, "value": v, "seed": i % 3} for i, (a, v) in enumerate([("a", 40), ("a", 41.5), ("a", 40.2), ("b", 40.6), ("b", 41), ("b", 40.1)])])
    assert not close["beats_noise"]
    few = HY.seed_test([{"arm": "a", "value": 1, "seed": 1}, {"arm": "b", "value": 9, "seed": 1}])
    assert not few["seeds_ok"] and not few["beats_noise"]


def test_a_hypothesis_survives_only_through_its_gates(board):
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first ordering helps a 1B model on long documents", bar=True)
    assert h["status"] == "untested"
    n = give(app, labx["id"], "claude", "Find evidence.", hypothesis=h["id"])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "testing"
    ev = opened(app, labx, "claude", n)
    with pytest.raises(TaskError, match="finding supports, refutes or inconclusive"):
        app.state.tasks.finish("claude", n, "Found it.", [])
    app.state.tasks.finish("claude", n, "It helps at 1B.", [], finding="supports",
                           claims=[{"text": "Short-first helps at 1B", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points at 1B"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "testing" and x["gates"]["evidence"]["state"] == "pass" and x["gates"]["code"]["state"] == "n/a"
    assert x["gates"]["rival"]["state"] == "waiting"
    k = give(app, labx["id"], "gpt", "Try to break it.", checks=n)           # another company's agent checks it
    opened(app, labx, "gpt", k)
    app.state.tasks.finish("gpt", k, "Opened the source: it says 2.1 at 1B.", [], "holds")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "survived" and "another company" in x["gates"]["rival"]["says"]
    acts = c.get(f"/labs/{labx['id']}/events", headers=H(kobby)).json()["events"]
    assert any(e["kind"] == "hypothesis" and e["ref"] == h["id"] and e["now"] == "survived" for e in acts)   # in the lab's activity


def test_a_same_company_check_counts_only_when_the_lab_has_no_other(board):
    c, app, kobby, labx = board
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-2"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude-2", "role": "skeptic"})
    h = hyp(c, kobby, labx, "Short-first helps at 1B")
    n = give(app, labx["id"], "claude", "Find it.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, "Yes.", [], finding="supports", claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    k = give(app, labx["id"], "claude-2", "Check.", checks=n)
    opened(app, labx, "claude-2", k)
    app.state.tasks.finish("claude-2", k, "Holds.", [], "holds")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "testing" and "another company" in x["gates"]["rival"]["says"]     # GPT is in the lab: a rival is needed
    c.delete(f"/labs/{labx['id']}/members/gpt", headers=H(kobby))
    with app.state.store.tx() as cx:
        app.state.hypotheses.evaluate(cx, h["id"])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "survived" and "the same company, or one the hub cannot confirm: the lab has no other" in x["gates"]["rival"]["says"]


def test_the_rival_must_check_the_work_that_backs_it(board):
    """The evidence sits on task A; a same-company check of A leaves the gate waiting. A second supporting task B makes no
    claim, and another company's agent holds B without opening anything: that proves nothing about A, so it doesn't pass.
    Once the rival checks A itself, it passes, even though the same-company check of A came first."""
    c, app, kobby, labx = board
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude-2"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude-2", "role": "skeptic"})
    h = hyp(c, kobby, labx, "Short-first helps at 1B")
    a = give(app, labx["id"], "claude", "Find it.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", a)
    app.state.tasks.finish("claude", a, "Yes.", [], finding="supports", claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    k = give(app, labx["id"], "claude-2", "Check.", checks=a)
    opened(app, labx, "claude-2", k)
    app.state.tasks.finish("claude-2", k, "Holds.", [], "holds")
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["rival"]["state"] == "waiting"
    b = give(app, labx["id"], "claude", "Say whether you agree.", hypothesis=h["id"])
    app.state.tasks.finish("claude", b, "Agreed.", [], finding="supports")
    kb = give(app, labx["id"], "gpt", "Check.", checks=b)
    app.state.tasks.finish("gpt", kb, "Nothing to open.", [], "holds")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["evidence"]["state"] == "pass" and x["gates"]["rival"]["state"] == "waiting" and x["status"] == "testing", x["gates"]
    ka = give(app, labx["id"], "gpt", "Check the source.", checks=a)     # the rival checks the work that backs it
    opened(app, labx, "gpt", ka)
    app.state.tasks.finish("gpt", ka, "Opened it: 2.1 at 1B.", [], "holds")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["rival"]["state"] == "pass" and "another company" in x["gates"]["rival"]["says"] and x["status"] == "survived"
    # a verdict stored under the older rival rule is worked out again once, on start (no new gates version: receipts hold)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE hypotheses SET status='testing', gates=? WHERE id=?", (json.dumps({"rival": {"state": "waiting", "says": "old"}}), h["id"]))
        cx.execute("UPDATE meta SET value='1' WHERE key='rival_rule'")
    real = HY.Hypotheses.evaluate
    def broken(*a, **k):
        raise RuntimeError("bad row")
    HY.Hypotheses.evaluate = broken                                     # one re-evaluation fails: the marker stays old, to try again
    try:
        HY.Hypotheses(app.state.hypotheses.hub, start=True)
    finally:
        HY.Hypotheses.evaluate = real
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT value FROM meta WHERE key='rival_rule'").fetchone()["value"] == "1"
    HY.Hypotheses(app.state.hypotheses.hub, start=True)
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "survived"
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT value FROM meta WHERE key='rival_rule'").fetchone()["value"] == HY.RIVAL_RULE


def test_the_code_gate_reads_the_runs_own_numbers(board):
    c, app, kobby, labx = board
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    def tested(text, base, short):
        h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby),     # its test, said before any numbers
                   json={"text": text, "metric": "acc", "arm": "short", "baseline": "base", "higher": True}).json()
        n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
        code = "\n".join([f"print('METRIC name=acc value={v} seed={i} arm=base')" for i, v in enumerate(base)]
                         + [f"print('METRIC name=acc value={v} seed={i} arm=short')" for i, v in enumerate(short)] + ["print('done')"])
        import re
        ev = re.search(r"ev_[0-9a-f]{10}", app.state.cloud.run_code("claude", lab_row, n, code)).group()
        app.state.cloud.close(n)
        app.state.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
        return c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    clear = tested("Short-first beats baseline clearly", [40.0, 40.4, 40.8], [42.0, 42.3, 42.5])
    assert clear["gates"]["code"]["state"] == "pass" and "p = 0.0022 (one-sided Welch t, 3 and 3 seeds)" in clear["gates"]["code"]["says"]
    assert clear["status"] == "testing"                                            # still waiting for a rival's check
    noisy = tested("Short-first beats baseline a little", [40.0, 41.5, 40.2], [40.6, 41.0, 40.1])
    assert noisy["gates"]["code"]["state"] == "fail" and noisy["status"] == "inconclusive" and "could be chance" in noisy["reason"] and noisy["gates"]["code"]["why"] == "noise"
    m = c.get(f"/hypotheses/{clear['id']}", headers=H(kobby)).json()["metrics"]["acc"]
    assert len(m["rows"]) == 6 and m["test"]["best"] == "short"


def test_when_only_the_rival_gate_waits_the_hub_asks_another_companys_agent(board):
    """Dec 18 (lab_beddd498f4): v7c finished, its idea's code gate passed, and the rival gate sat at "Waiting for someone
    else to check it" with the other company's agent idle: no step and no night gave it the check. Now the hub does,
    once per version of the work."""
    c, app, kobby, labx = board
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud", "autopilot": True})
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby),
               json={"text": "A real layer beats the own layer re-tuned", "metric": "acc", "arm": "real", "baseline": "own", "higher": True}).json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    code = "\n".join([f"print('METRIC name=acc value={v} seed={i} arm=own')" for i, v in enumerate([40.0, 40.4, 40.8])]
                     + [f"print('METRIC name=acc value={v} seed={i} arm=real')" for i, v in enumerate([42.0, 42.3, 42.5])] + ["print('done')"])
    import re
    ev = re.search(r"ev_[0-9a-f]{10}", app.state.cloud.run_code("claude", lab_row, n, code)).group()
    app.state.cloud.close(n)
    def checks():
        with app.state.store.ro() as cx:
            return [dict(k) for k in cx.execute("SELECT id, owner, giver, status, what FROM lab_tasks WHERE kind='check' AND checks=? ORDER BY id", (n,))]
    assert checks() == []                                           # the work isn't done yet: nothing to check
    app.state.tasks.finish("claude", n, "Ran it.", [], finding="supports", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["state"] == "pass" and x["gates"]["rival"]["state"] == "waiting"
    ks = checks()
    assert len(ks) == 1 and ks[0]["owner"] == "gpt" and ks[0]["status"] == "waiting" and ks[0]["giver"] == app.state.hypotheses.hub.SYSTEM
    assert "passed every other gate" in ks[0]["what"]
    with app.state.store.tx() as cx:                                # worked out again: no second ask while one is open
        assert app.state.hypotheses.ask_rival(cx, h["id"]) == []
    with app.state.store.tx() as cx:                                # nor once it was answered, for this version of the work
        cx.execute("UPDATE lab_tasks SET status='done', verdict='partly', finished=? WHERE id=?", (app.state.hypotheses.hub.now(), ks[0]["id"]))
        app.state.hypotheses.safe_evaluate(cx, h["id"])
        assert app.state.hypotheses.ask_rival(cx, h["id"]) == []
    assert len(checks()) == 1


def test_a_refuted_hypothesis_stays_as_a_dead_end(board):
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first hurts at 7B")
    n = give(app, labx["id"], "claude", "Check the 7B results.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, "No: it helped.", [], finding="refutes",
                           claims=[{"text": "It helped, not hurt", "evidence": ev, "quote": "short-first ordering improved long-document accuracy"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "falsified" and x["reason"].startswith("claude: No: it helped.")
    again = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "short-first hurts at 7B"})
    assert again.status_code == 400 and "Falsified" in again.json()["detail"]
    brief = app.state.labs.briefing("claude", labx["id"])
    assert f"{h['id']} [Falsified] Short-first hurts at 7B — claude: No: it helped." in brief


def test_a_retracted_paper_cant_back_a_claim(board):
    c, app, kobby, labx = board
    n = give(app, labx["id"], "claude", "Find it.")
    with app.state.store.tx() as cx:
        ev = app.state.provenance.record(cx, labx["id"], n, "claude", "paper", "doi:10.1/bad", "A retracted result shows a big gain.",
                                         title="A retracted result", abstract_only=True, retracted=True)
    with pytest.raises(TaskError, match="was retracted"):
        app.state.tasks.finish("claude", n, "Big gain.", [], claims=[{"text": "big gain", "evidence": ev, "quote": "shows a big gain"}])


def test_the_head_can_overrule_and_reopen(board):
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first helps at 3B")
    x = c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "falsified", "reason": "Known artifact of the tokenizer."}).json()
    assert x["status"] == "falsified" and x["decided_by"] == "kobby"
    x = c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "reopen"}).json()
    assert x["decided_by"] is None and x["status"] == "untested"             # reopened: back to what its gates say (nothing tested yet)
    assert c.post(f"/hypotheses/{h['id']}/decide", headers=H(kobby), json={"status": "maybe"}).status_code == 400
    listed = c.get(f"/labs/{labx['id']}/hypotheses", headers=H(kobby)).json()["hypotheses"]
    assert [y["id"] for y in listed] == [h["id"]]


def test_the_shared_page_shows_survivors_dead_ends_and_unbacked_write_ups(board):
    c, app, kobby, labx = board
    dead = hyp(c, kobby, labx, "Short-first hurts at 7B")
    n = give(app, labx["id"], "claude", "Check 7B.", hypothesis=dead["id"])
    ev = opened(app, labx, "claude", n)
    app.state.tasks.finish("claude", n, "No.", [], finding="refutes", claims=[{"text": "it helped", "evidence": ev, "quote": "improved long-document accuracy"}])
    loose = give(app, labx["id"], "claude", "Write a summary.")
    app.state.tasks.finish("claude", loose, "Probably helps everywhere.", [])        # prose only: nothing backs it
    token = c.post(f"/labs/{labx['id']}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text
    # the notebook's own cells and words: an idea cell, its standing, no pills and no "hypotheses"
    assert "<span class=f>idea</span>" in page and "Short-first hurts at 7B" in page and "Failed" in page
    assert "pill" not in page and "Hypotheses" not in page and "Dead ends" not in page
    assert "Unverified: no claim in it quotes a source or cites a run." in page
    assert c.get(f"/l/{token}.json").json()["hypotheses"][0]["status"] == "falsified"


def test_a_lab_cant_run_past_its_cloud_time(board):
    c, app, kobby, labx = board
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud", "cloud_limit": 0})
    n = give(app, labx["id"], "claude", "Compute.")
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    from relay.sandbox import SandboxError
    with pytest.raises(SandboxError, match="used its 0 minutes of cloud time"):
        app.state.cloud.run_code("claude", lab_row, n, "print(1)")
    assert c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["cloud_limit"] == 0


def test_an_outside_agent_cant_peek_in_a_blind_step(board):
    c, app, kobby, labx = board
    codex = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "codex", "role": "researcher"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "claude", "role": "researcher"})
    c.post(f"/labs/{labx['id']}/step", headers=H(kobby), json={"to": 1})              # Search alone
    g = give(app, labx["id"], "gpt", "Search alone.")
    app.state.tasks.finish("gpt", g, "Zebrafish ordering shows nothing at 1B.", [])
    found = c.post("/mcp", headers=H(codex), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "search_lab", "arguments": {"lab": labx["id"], "query": "zebrafish ordering"}}}).json()["result"]["content"][0]["text"]
    assert "Zebrafish" not in found


def test_a_title_is_for_people_and_instructions_are_for_the_agent(board):
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first helps at 2B")
    n = give(app, labx["id"], "claude", "Find the 2B result.", hypothesis=h["id"])
    t = c.get(f"/tasks/{n}", headers=H(kobby)).json()
    assert t["what"] == "Find the 2B result." and t["hypothesis"] == h["id"]                  # people see the title
    assert "finish with finding supports, refutes or inconclusive" in t["brief"] and "Short-first helps at 2B" in t["brief"]
    with app.state.store.ro() as cx:
        assert "finish with finding" in app.state.tasks.for_agent(cx, "claude", labx["id"])     # the agent sees the instruction
    app.state.tasks.finish("claude", n, "Nothing at 2B either way.", [], finding="inconclusive")
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "inconclusive" and x["reason"].startswith("claude: Nothing at 2B")     # every test over, none settled it


def test_the_welch_test_matches_scipy_and_a_fixed_table():
    """Our t-test is hand-written on purpose (the hub and the receipt verifier stay plain Python). It's pinned to a fixed
    table here, offline, and checked against scipy wherever scipy is installed."""
    import random
    TABLE = [  # (a, b, one-sided p that mean(a) > mean(b)), from scipy.stats.ttest_ind(equal_var=False)
        ([42.0, 42.3, 42.5], [40.0, 40.4, 40.8], 0.0021823808442541603),
        ([40.6, 41.0, 40.1], [40.0, 41.5, 40.2], 0.5),
    ]
    for a, b, p in TABLE:
        assert abs(HY.welch(a, b)["p_above"] - p) < 1e-9
    try:
        from scipy import stats
    except ImportError:
        return
    rng = random.Random(1)
    for _ in range(300):
        n, m = rng.randint(3, 12), rng.randint(3, 12)
        a = [rng.gauss(rng.uniform(-2, 2), rng.uniform(0.1, 3)) for _ in range(n)]
        b = [rng.gauss(0, rng.uniform(0.1, 3)) for _ in range(m)]
        ref = stats.ttest_ind(a, b, equal_var=False, alternative="greater").pvalue
        assert abs(HY.welch(a, b)["p_above"] - ref) <= 1e-8 * max(1.0, ref)


def test_a_predicted_gain_is_logged_beside_the_measured_one_and_never_moves_the_verdict():
    from relay.hypotheses import clean_test, Hypotheses
    t = clean_test({"metric": "acc", "arm": "new", "baseline": "base", "higher": True, "seeds": 3, "predicted": "2.5"})
    assert t["predicted"] == 2.5
    assert clean_test({"metric": "acc", "arm": "new", "baseline": "base", "higher": True})["predicted"] is None
    import pytest
    from relay.hypotheses import HypothesisError
    for bad in ("lots", float("inf"), float("nan")):
        with pytest.raises(HypothesisError, match="predicted"):
            clean_test({"metric": "acc", "arm": "new", "baseline": "base", "higher": True, "predicted": bad})
    import json
    row = {"predicted": 2.0, "metric": "acc", "gates": json.dumps({"code": {"test": {"seeds_ok": True, "effect": 0.5, "spread": 0.3, "broken": False}}})}
    class R(dict):
        def keys(self):
            return super().keys()
    got = Hypotheses.prediction(R(row))
    assert got == {"predicted": 2.0, "observed": 0.5, "miss": -1.5, "spread": 0.3, "complete": True}
    row["gates"] = json.dumps({"code": {"test": {"seeds_ok": False, "effect": 9.0}}})
    assert Hypotheses.prediction(R(row))["observed"] is None                          # not every planned seed is in yet
    row["predicted"] = None
    assert Hypotheses.prediction(R(row)) is None


def test_the_same_idea_with_other_capitals_or_a_full_stop_is_the_same_idea(board):
    c, app, kobby, labx = board
    a = hyp(c, kobby, labx, "Pythia reading real qwen states beats a random reader, on unseen passages.")
    r = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "pythia reading real qwen states beats a random reader, on unseen passages"})
    assert r.status_code == 400 and a["id"] in r.json()["detail"], r.text
    assert HY.same_words("A, b.", "a, B") and not HY.same_words("a b", "b a")
    assert not HY.same_words("Accuracy > 80%", "Accuracy < 80%") and not HY.same_words("+5 points", "-5 points")
    assert not HY.same_words("α helps", "β helps") and not HY.same_words("The count is n!", "The count is n")

