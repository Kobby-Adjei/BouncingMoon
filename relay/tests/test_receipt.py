"""A verdict anyone can check without trusting the hub: the receipt is signed, its verdict recomputes from its own
numbers offline, a run's output can be checked against it, and changing any one number fails."""
import copy
import json

from relay import planted as P
from relay import receipt as RC
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board  # noqa: F401  (board is a fixture)
from relay.tests.test_planted import _cloud


def _survivor(c, app, kobby, labx):
    _cloud(c, app, kobby, labx)
    P.run(app, c, kobby, labx, H, checker="gpt")
    hs = c.get(f"/labs/{labx['id']}/hypotheses", headers=H(kobby)).json()["hypotheses"]
    acc = [h for h in hs if (h["test"] or {}).get("metric") == "acc"]           # the two-arm cases (the fixed-bar ones measure gap)
    return next(h for h in acc if h["status"] == "survived"), next(h for h in acc if h["status"] == "falsified")


def test_a_receipt_holds_offline_and_one_changed_number_breaks_it(board):
    c, app, kobby, labx = board
    won, lost = _survivor(c, app, kobby, labx)
    key = c.get("/v1/receipt-key").json()                                               # public: no key needed to read it
    r = c.get(f"/hypotheses/{won['id']}/receipt", headers=H(kobby)).json()
    assert r["status"] == "survived" and r["test"]["metric"] == "acc" and len(r["counted"]["rows"]) == 6
    assert r["runs"] and r["runs"][0]["witness"] == "hub" and len(r["runs"][0]["stdout_sha256"]) == 64
    assert any(k["verdict"] == "holds" and k["company"] != k["of"] for k in r["checks"])  # another company's check, named
    doc = json.loads(json.dumps(r))                                                      # only the file, nothing else
    assert RC.verify(doc, key["key"]) == []
    bad = copy.deepcopy(doc)
    bad["counted"]["rows"][0]["value"] += 1.0                                            # one number changed, everywhere it appears
    bad["counted"]["eligible"][0]["value"] += 1.0
    problems = RC.verify(bad, key["key"])
    assert any("signature" in x for x in problems) and any("recomputed" in x for x in problems)
    assert RC.verify(doc, "00" * 32) and "different key" in RC.verify(doc, "00" * 32)[0] + " ".join(RC.verify(doc, "00" * 32))
    # a loss's receipt says so, and recomputes too
    rl = c.get(f"/hypotheses/{lost['id']}/receipt", headers=H(kobby)).json()
    assert rl["status"] == "falsified" and rl["gates"]["code"]["why"] == "wrong_way" and RC.verify(rl, key["key"]) == []


def test_a_runs_output_is_checked_against_the_receipt(board):
    c, app, kobby, labx = board
    won, _ = _survivor(c, app, kobby, labx)
    r = c.get(f"/hypotheses/{won['id']}/receipt", headers=H(kobby)).json()
    ref = r["runs"][0]["id"]
    with app.state.store.ro() as cx:
        out = cx.execute("SELECT stdout FROM code_runs WHERE id=?", (int(ref.split(":")[1]),)).fetchone()["stdout"]
    key = c.get("/v1/receipt-key").json()["key"]
    assert RC.verify(r, key, outputs={ref: out}) == []                                    # every counted run's output: rebuilt from them
    import re
    forged = re.sub(r"value=(\d+)", lambda m: f"value={int(m.group(1)) + 10}", out, count=1)   # one printed number changed
    assert forged != out
    assert any("sha256" in x for x in RC.verify(r, key, outputs={ref: forged}))
    assert any("No trusted key" in x for x in RC.verify(r))                               # unpinned, a signature proves nothing


def test_only_the_labs_members_get_a_receipt(board):
    c, app, kobby, labx = board
    won, _ = _survivor(c, app, kobby, labx)
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    assert c.get(f"/hypotheses/{won['id']}/receipt", headers=H(ama)).status_code == 404
    assert c.get(f"/hypotheses/{won['id']}/receipt").status_code == 401


def test_an_agent_gets_the_receipt_over_mcp(board):
    c, app, kobby, labx = board
    won, _ = _survivor(c, app, kobby, labx)
    cc = c.post("/agents", headers=H(kobby), json={"handle": "cc"}).json()["token"]
    call = lambda tok: c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                             "params": {"name": "receipt", "arguments": {"id": won["id"]}}}).json()["result"]
    assert call(cc).get("isError")                                                      # not in the lab
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "member"})
    r = call(cc)
    assert not r.get("isError") and RC.verify(r["structuredContent"], c.get("/v1/receipt-key").json()["key"]) == []


def test_the_key_is_made_once_whole_and_private(tmp_path):
    import os, stat
    a, b = RC.Signer(str(tmp_path)), RC.Signer(str(tmp_path))
    assert a.public == b.public and len(a.seed) == 32                                     # a second start reads the same key
    assert stat.S_IMODE(os.stat(tmp_path / "receipt-key").st_mode) == 0o600
    assert not [f for f in os.listdir(tmp_path) if f.startswith("receipt-key.")]           # no temporary file left behind
    (tmp_path / "receipt-key").write_text("")
    import pytest
    with pytest.raises(RuntimeError):
        RC.Signer(str(tmp_path))                                                           # half a key is refused, never used


def test_signing_uses_a_vetted_library_and_matches_the_plain_python_verifier(tmp_path):
    """The hub signs with the cryptography library (constant-time). Ed25519 is deterministic, so its signatures are
    byte-identical to the plain-Python signer's: every receipt issued before still verifies, and anyone can still
    check one with nothing installed. RFC 8032 section 7.1, test 1, pins both."""
    from relay import cli
    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    pub = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
    assert cli.ed25519_public(seed) == pub and cli.ed25519_sign(seed, b"") == sig and cli.ed25519_verify(pub, b"", sig)
    (tmp_path / "receipt-key").write_text(seed.hex())
    s = RC.Signer(str(tmp_path))
    assert s.public == pub
    r = s.sign({"kind": RC.KIND, "v": 1, "x": "y"})
    import base64
    assert base64.b64decode(r["signature"]["value"]) == cli.ed25519_sign(seed, RC.canonical({"kind": RC.KIND, "v": 1, "x": "y"}))


def test_a_falsified_receipt_includes_the_check_that_falsified_it(board):
    """A losing run confirmed on an unlinked hub reading task (hypothesis IS NULL) still appears in the falsified receipt's checks."""
    from relay.tests.test_hypotheses import give
    from relay.tests.test_planted import _declared, _open_and_hold, _runner_run
    c, app, kobby, labx = board
    h = _declared(c, kobby, labx, "Packing hurts at 8B").json()
    loss = ([80.0, 80.4, 79.8], [76.0, 76.3, 75.9])
    xid, log = _runner_run(app, labx, None, "claude", values=loss)
    with app.state.store.tx() as cx:
        app.state.tasks.run_ended(cx, cx.execute("SELECT * FROM experiments WHERE id=?", (xid,)).fetchone(), "done", "finished")
        rt_row = cx.execute("SELECT id, hypothesis FROM lab_tasks WHERE run=?", (xid,)).fetchone()
    assert rt_row["hypothesis"] is None
    rt = rt_row["id"]
    app.state.tasks.finish("claude", rt, "It hurt.", [], finding="inconclusive")
    with app.state.store.tx() as cx:                 # the head counts the finished run toward h (a late link, as ideas.count_run
        # makes it): a citation counts nothing
        app.state.hypotheses.link_run(cx, "kobby", app.state.labs.row(cx, labx["id"]), h["id"], xid, late=True)
        app.state.hypotheses.safe_evaluate(cx, h["id"])
    s = give(app, labx["id"], "claude", "Cite run.", hypothesis=h["id"])
    with app.state.store.tx() as cx:
        er = app.state.provenance.record(cx, labx["id"], s, "claude", "run", xid, log)
    app.state.tasks.finish("claude", s, "It hurt.", [], finding="refutes", claims=[{"text": "ran", "kind": "run", "evidence": er, "quote": "done"}])
    k = _open_and_hold(app, labx, rt, xid, "gpt")
    r = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert r["status"] == "falsified"
    assert any(x["task"] == k and x["by"] == "gpt" and x["verdict"] == "holds" and x["company"] == "openai" for x in r["checks"]), r["checks"]
    assert RC.verify(r, c.get("/v1/receipt-key").json()["key"]) == []


def test_a_passing_receipt_lists_only_the_relied_on_checks(board):
    """Earlier partly checks and dropped checks aren't mixed into a passing receipt's checks."""
    from relay.tests.test_hypotheses import give, hyp, opened
    c, app, kobby, labx = board
    h = hyp(c, kobby, labx, "Short-first ordering helps a 3B model on long documents")
    a = give(app, labx["id"], "claude", "Find it.", hypothesis=h["id"])
    ev = opened(app, labx, "claude", a)
    app.state.tasks.finish("claude", a, "Yes.", [], finding="supports",
                           claims=[{"text": "helps", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}])
    k_part = give(app, labx["id"], "gpt", "Check partly.", checks=a)
    opened(app, labx, "gpt", k_part)
    app.state.tasks.finish("gpt", k_part, "Partly.", [], "partly")
    k_drop = give(app, labx["id"], "gpt", "Check dropped.", checks=a)
    app.state.tasks.drop("kobby", k_drop)
    k_hold = give(app, labx["id"], "gpt", "Check holds.", checks=a)
    opened(app, labx, "gpt", k_hold)
    app.state.tasks.finish("gpt", k_hold, "Holds.", [], "holds")
    r = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert r["status"] == "survived"
    assert [x["task"] for x in r["checks"]] == [k_hold], r["checks"]
    assert RC.verify(r, c.get("/v1/receipt-key").json()["key"]) == []


def test_a_long_cell_output_keeps_its_metric_lines_and_its_receipt_checks_offline(board, monkeypatch):
    """Dec 14: a code cell's output was stored as its last 50,000 characters, while the gate counted the whole output and
    the receipt pinned the whole output's hash. METRIC lines printed early were gone from the stored output, so nobody
    could check the receipt from what the hub keeps. Now it's cut as a run's log is (its end, and every METRIC line):
    the gate counts that text and the receipt pins it."""
    from relay import experiments as EX, sandbox as SB
    monkeypatch.setattr(SB, "STDOUT_MAX", 3000)
    code = P._code
    monkeypatch.setattr(P, "_code", lambda *a: code(*a) + "\nprint('a long training log line ' * 400)")   # METRIC lines, then a long tail
    c, app, kobby, labx = board
    won, lost = _survivor(c, app, kobby, labx)                    # the same verdicts as with the whole output
    r = c.get(f"/hypotheses/{won['id']}/receipt", headers=H(kobby)).json()
    key = c.get("/v1/receipt-key").json()["key"]
    outs = {}
    with app.state.store.ro() as cx:
        for x in r["runs"]:
            outs[x["id"]] = cx.execute("SELECT stdout FROM code_runs WHERE id=?", (int(x["id"].split(":")[1]),)).fetchone()["stdout"]
    assert any(o.startswith(EX.CUT_HEAD) for o in outs.values()), "no output was cut: the test proves nothing"
    assert all(len(o) <= 3000 and "METRIC name=acc" in o for o in outs.values())
    assert RC.verify(r, key, outputs=outs) == []                  # the counted numbers rebuild from what the hub stored
    assert all(x["stdout_whole"] is False for x in r["runs"] if outs[x["id"]].startswith(EX.CUT_HEAD))   # hashed as stored


def test_a_cell_whose_metric_lines_overflow_the_cut_keeps_every_one_the_gate_reads():
    """Codex on #214: past the cut's METRIC room the block is full and only it counts, which could change a verdict.
    Such an output is kept at a run log's size instead, whose block holds every METRIC line the gate reads."""
    from relay import sandbox as SB
    from relay.hypotheses import parse_metrics
    lines = [f"METRIC name=acc value={i / 1000:.3f} seed={i} arm=new note=padding-for-a-wide-line-{'x' * 20}" for i in range(1500)]
    text = "\n".join(lines) + "\n" + "a long training log line\n" * 4000
    assert len(text) > SB.STDOUT_MAX and sum(map(len, lines)) > SB.STDOUT_MAX // 2
    kept = SB.kept_output(text)
    assert parse_metrics(kept) == parse_metrics(text) and len(parse_metrics(kept)) == 1500
    short = "METRIC name=acc value=1 seed=0 arm=new\ndone\n"
    assert SB.kept_output(short) == short                        # within the limit: kept exactly as printed
