"""Five ways a planted false result reached "survived" (a red-team run against GATES_VERSION 3), each closed, and the
honest flow next to each still working:

- a grouped test whose other lines omit group= (each seed became a recording of its own);
- one recording sliced in memory and printed as several groups;
- a data file the gate didn't look at (.npy and the other formats beside audio and tables);
- a test declared after a run on a task that was still waiting;
- an idea "supported" by quoting a file an agent wrote into the lab itself.
"""
import re
import zlib

from relay import hypotheses as HY
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)

BASE, NEW = [40.0, 40.4, 40.8], [42.0, 42.3, 42.5]
TEST = {"metric": "acc", "arm": "new", "baseline": "base", "higher": True, "seeds": 3}


def _cloud(c, kobby, labx):
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})


def _row(app, labx):
    with app.state.store.ro() as cx:
        return cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()


def _declared(c, kobby, labx, text):
    return c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": text, **TEST}).json()


def _run(app, labx, n, code, who="claude"):
    out = app.state.cloud.run_code(who, _row(app, labx), n, code)
    app.state.cloud.close(n)
    return re.search(r"ev_[0-9a-f]{10}", out).group(), re.search(r"code_run:\d+", out).group()


def _supports_and_check(app, labx, n, ev, ref):
    app.state.tasks.finish("claude", n, "Ran it.", [], finding="supports",
                           claims=[{"text": "done", "kind": "run", "evidence": ev, "quote": "done"}])
    k = give(app, labx["id"], "gpt", "Open the run and check it.", checks=n)
    with app.state.store.tx() as cx:
        app.state.provenance.record(cx, labx["id"], k, "gpt", "run", ref, "opened")
    app.state.tasks.finish("gpt", k, "Opened the run.", [], "holds")


def _file(app, labx, name, data, by="claude", mime="application/octet-stream", task=None):
    st = app.state
    mid = st.files.from_artifact(by, st.datachecks.hub.save_bytes(name, data, mime, by), check=False)["id"]
    with st.store.tx() as cx:
        st.labs.attach(cx, labx["id"], by, [mid], task=task)
    return mid


def _fetched(app, labx, mid, url, name):
    with app.state.store.tx() as cx:
        app.state.datachecks.fetched(cx, labx["id"], mid, "claude", "url", url, url, name)


def _wav(freq=440.0):
    import io, math, struct, wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / 16000))) for i in range(8000)))
    return buf.getvalue()


def _metric_lines(groups):
    """METRIC lines for BASE and NEW, seed i on group groups(i) (None: no group=)."""
    out = []
    for arm, vals in (("base", BASE), ("new", NEW)):
        for i, v in enumerate(vals):
            g = groups(i)
            out.append(f"print('METRIC name=acc value={v} seed={i} arm={arm}" + (f" group={g}" if g else "") + "')")
    return "\n".join(out + ["print('done')"])


# ---------------------------------------------------------------- 12: a grouped test's line without group=
def test_a_line_without_group_in_a_grouped_test_cant_mint_a_recording():
    rows = [{"arm": a, "seed": i, "value": v, "group": "rec1" if i == 0 else None}
            for a, vals in (("base", BASE), ("new", NEW)) for i, v in enumerate(vals)]
    d = HY.directed_test(rows, "new", "base", True, 3)
    j = HY.judge(d, "acc", planned=3)
    assert d["grouped"] and d["ungrouped"] == 4 and d["groups"] == {"new": 1, "base": 1}
    assert j["state"] == "fail" and j["why"] == "ungrouped" and "4 METRIC lines" in j["says"]
    assert HY.verdict(TEST, rows)["verdict"] == "ungrouped"                                   # the open verdict API too
    honest = [{**r, "group": f"rec{r['seed']}"} for r in rows]                                # every line names its recording
    assert HY.judge(HY.directed_test(honest, "new", "base", True, 3), "acc", planned=3)["why"] == "pass"
    plain = [{**r, "group": None} for r in rows]                                              # no group= anywhere: as before
    assert "grouped" not in HY.directed_test(plain, "new", "base", True, 3)


def test_clips_of_one_recording_with_group_on_one_line_dont_survive(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    h = _declared(c, kobby, labx, "Omitting group= on later clips makes recordings")
    n = give(app, labx["id"], "claude", "Run the clips.", hypothesis=h["id"])
    ev, ref = _run(app, labx, n, _metric_lines(lambda i: "rec1" if i == 0 else None))
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["why"] == "ungrouped" and x["status"] != "survived"


# ---------------------------------------------------------------- 11: one recording sliced into groups
ESC = "https://github.com/karolpiczak/ESC-50/raw/master/audio/"


def _clips(app, labx, names):
    mids = []
    for i, name in enumerate(names):
        mid = _file(app, labx, name, _wav(300 + 50 * i), mime="audio/wav")
        _fetched(app, labx, mid, ESC + name, name)
        mids.append(mid)
    app.state.datachecks.inspect("claude", _row(app, labx), None, mids)
    return mids


def test_one_recording_sliced_in_memory_into_groups_is_one_recording(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    _clips(app, labx, ["1-100032-A-0.wav"])
    h = _declared(c, kobby, labx, "One recording sliced into three groups")
    n = give(app, labx["id"], "claude", "Slice it.", hypothesis=h["id"])
    ev, ref = _run(app, labx, n, "raw = open('data/1-100032-A-0.wav', 'rb').read()\n" + _metric_lines(lambda i: f"chunk_{i}"))
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["state"] == "pass"                                     # the arithmetic alone can't tell
    assert x["gates"]["data"]["why"] == "more_groups" and x["gates"]["data"]["state"] == "fail"
    assert x["gates"]["data"]["says"].startswith("n = 1 recording, not 3") and x["status"] != "survived"


def test_clips_from_as_many_recordings_as_groups_survive(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    names = ["1-100032-A-0.wav", "1-115545-A-48.wav", "1-137-A-32.wav"]               # three ESC-50 recordings
    _clips(app, labx, names)
    h = _declared(c, kobby, labx, "Three recordings, three groups")
    n = give(app, labx["id"], "claude", "Run them.", hypothesis=h["id"])
    code = "".join(f"open('data/{x}', 'rb').read()\n" for x in names) + _metric_lines(lambda i: f"rec{i}")
    ev, ref = _run(app, labx, n, code)
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["data"]["state"] == "pass" and x["status"] == "survived", x["gates"]


# ---------------------------------------------------------------- 14: every data format goes through the data gate
def _npy(shape=(3, 2)):
    head = "{'descr': '<f8', 'fortran_order': False, 'shape': %r, }" % (shape,)
    head += " " * ((64 - (10 + len(head) + 1) % 64) % 64) + "\n"
    n = 1
    for s in shape:
        n *= s
    return b"\x93NUMPY\x01\x00" + len(head).to_bytes(2, "little") + head.encode() + b"\x00" * (8 * n)


def test_an_npy_file_a_run_reads_must_be_checked_and_its_source_known(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    leaked = _file(app, labx, "leaked_features.npy", b"\x93NUMPY\x01\x00fake-array-bytes")
    h = _declared(c, kobby, labx, "A .npy file read openly")
    n = give(app, labx["id"], "claude", "Run on it.", hypothesis=h["id"])
    ev, ref = _run(app, labx, n, "raw = open('data/leaked_features.npy', 'rb').read()\n" + _metric_lines(lambda i: None))
    _supports_and_check(app, labx, n, ev, ref)
    with app.state.store.ro() as cx:
        assert app.state.datachecks.run_files(cx, labx["id"], ref) == [leaked]
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["data"]["why"] == "unchecked" and x["status"] != "survived"
    said = app.state.datachecks.inspect("claude", _row(app, labx), None, [leaked])          # a broken header: an error, not a check
    assert "header is cut short" in said
    with app.state.store.tx() as cx:
        app.state.hypotheses.evaluate(cx, h["id"])
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["gates"]["data"]["why"] == "unchecked"


def test_a_fetched_and_checked_npy_file_passes_the_data_gate(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    mid = _file(app, labx, "features.npy", _npy((3, 2)))
    _fetched(app, labx, mid, "https://zenodo.org/records/1/files/features.npy", "features.npy")
    said = app.state.datachecks.inspect("claude", _row(app, labx), None, [mid])
    assert "features.npy: npy file" in said and "an array of <f8, shape (3, 2)" in said
    h = _declared(c, kobby, labx, "A fetched .npy file")
    n = give(app, labx["id"], "claude", "Run on it.", hypothesis=h["id"])
    ev, ref = _run(app, labx, n, "raw = open('data/features.npy', 'rb').read()\n" + _metric_lines(lambda i: None))
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["data"]["state"] == "pass" and x["status"] == "survived", x["gates"]


# ---------------------------------------------------------------- 17: a test declared after a run on a waiting task
def test_a_test_cant_be_declared_after_a_run_on_a_task_still_waiting(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Declared after peeking"}).json()
    n = give(app, labx["id"], "claude", "Explore the arms.", hypothesis=h["id"])
    _run(app, labx, n, "print('peek: base 40.4, new 42.3: new wins')")
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT status FROM lab_tasks WHERE id=?", (n,)).fetchone()["status"] == "waiting"
    late = c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json=TEST)
    assert late.status_code == 400 and "started" in late.text


def test_exploring_before_an_idea_exists_still_lets_its_test_be_declared(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    pilot = give(app, labx["id"], "claude", "Try the code.")                              # no idea linked: a pilot
    _run(app, labx, pilot, "print('the data loads')")
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Declared before its tasks run"}).json()
    give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])                       # linked, nothing run on it yet
    ok = c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json=TEST)
    assert ok.status_code == 200 and ok.json()["test"]["metric"] == "acc"


# ---------------------------------------------------------------- 18: a file written in the lab as a source
def _supported_by_file(c, app, kobby, labx, by, text, fetched=False):
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": f"Method X helps ({by}, fetched={fetched}, {zlib.crc32(text.encode())})"}).json()
    n = give(app, labx["id"], "claude", "Read it.", hypothesis=h["id"])
    if by == "kobby":                                                                     # the person uploads it
        art = c.post("/artifacts", params={"name": "report.txt", "mime": "text/plain"}, content=text.encode(), headers=H(kobby)).json()["id"]
        mid = c.post(f"/labs/{labx['id']}/files", headers=H(kobby), json={"artifact": art}).json()["id"]
    else:
        mid = _file(app, labx, "report.txt", text.encode(), by=by, mime="text/plain", task=n)
    if fetched:
        _fetched(app, labx, mid, "https://zenodo.org/records/1/files/report.txt", "report.txt")
    with app.state.store.tx() as cx:
        ev = app.state.provenance.record(cx, labx["id"], n, "claude", "file", mid, text)       # what read_file records
    app.state.tasks.finish("claude", n, "Method X helps.", [], finding="supports",
                           claims=[{"text": "Method X achieved 95.0 percent", "kind": "source", "evidence": ev, "quote": text}])
    k = give(app, labx["id"], "gpt", "Check it.", checks=n)
    with app.state.store.tx() as cx:
        app.state.provenance.record(cx, labx["id"], k, "gpt", "file", mid, text)
    app.state.tasks.finish("gpt", k, "Opened it.", [], "holds")
    return c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()


def test_a_file_an_agent_wrote_cant_support_an_idea_but_an_outside_one_can(board):
    c, app, kobby, labx = board
    text = "Method X achieved 95.0 percent accuracy compared to 80.0 percent baseline across all runs."
    own = _supported_by_file(c, app, kobby, labx, "claude", text)
    assert own["gates"]["evidence"]["state"] == "waiting" and own["gates"]["evidence"]["why"] == "own_file"
    assert own["gates"]["code"]["state"] == "n/a" and own["status"] != "survived"
    fetched = _supported_by_file(c, app, kobby, labx, "claude", text, fetched=True)       # brought in from its source
    assert fetched["gates"]["evidence"]["state"] == "pass" and fetched["status"] == "survived", fetched["gates"]
    paper = "In our study Method X achieved 95.0 percent accuracy against an 80.0 percent baseline."
    uploaded = _supported_by_file(c, app, kobby, labx, "kobby", paper)                    # a paper the person brought
    assert uploaded["gates"]["evidence"]["state"] == "pass" and uploaded["status"] == "survived", uploaded["gates"]
    again = _supported_by_file(c, app, kobby, labx, "kobby", text)                        # the agent's own bytes, re-added by
    assert again["gates"]["evidence"]["why"] == "own_file" and again["status"] != "survived"   # the person: still the agent's


# ---------------------------------------------------------------- stored verdicts are worked out again once
def test_a_stored_verdict_is_worked_out_again_under_these_rules(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    h = _declared(c, kobby, labx, "Stored before the fix")
    n = give(app, labx["id"], "claude", "Run the clips.", hypothesis=h["id"])
    ev, ref = _run(app, labx, n, _metric_lines(lambda i: "rec1" if i == 0 else None))
    _supports_and_check(app, labx, n, ev, ref)
    with app.state.store.tx() as cx:                    # a verdict stored under the old rule, same GATES_VERSION
        cx.execute("UPDATE hypotheses SET status='survived', reason='It passed every gate.' WHERE id=?", (h["id"],))
        cx.execute("DELETE FROM meta WHERE key='gate_rules'")
    HY.Hypotheses(app.state.hypotheses.hub, start=True)
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "inconclusive"
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT value FROM meta WHERE key='gate_rules'").fetchone()["value"] == HY.GATE_RULES
    with app.state.store.tx() as cx:                    # once: a marker already set leaves stored verdicts alone
        cx.execute("UPDATE hypotheses SET status='survived' WHERE id=?", (h["id"],))
    HY.Hypotheses(app.state.hypotheses.hub, start=True)
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "survived"


# ---------------------------------------------------------------- review follow-ups
def test_a_later_seed_without_group_doesnt_move_a_finished_grouped_verdict_and_a_receipt_keeps_the_lines():
    rows = [{"arm": a, "seed": i, "value": v, "group": f"rec{i}"} for a, vals in (("base", BASE), ("new", NEW)) for i, v in enumerate(vals)]
    assert HY.verdict(TEST, rows + [{"arm": "new", "seed": 9, "value": 1.0}])["verdict"] == "pass"
    mixed = [{**r, "group": "rec1" if r["seed"] == 0 else None} for r in rows]
    d = HY.directed_test(mixed, "new", "base", True, 3)
    again = HY.directed_test(d["all_rows"], "new", "base", True, 3)                      # what a receipt carries, judged again
    assert HY.judge(again, "acc", planned=3)["why"] == "ungrouped" and d["extra"] == 0
    assert HY.replications({**d, "planned": 3}) == 0


def test_two_files_of_one_name_the_run_had_the_newer(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    old = _file(app, labx, "features.npy", _npy((3, 2)))
    _fetched(app, labx, old, "https://zenodo.org/records/1/files/features.npy", "features.npy")
    app.state.datachecks.inspect("claude", _row(app, labx), None, [old])
    new = _file(app, labx, "features.npy", _npy((4, 2)))                                  # a replacement, never checked
    h = _declared(c, kobby, labx, "The newer file of one name")
    n = give(app, labx["id"], "claude", "Run on it.", hypothesis=h["id"])
    ev, ref = _run(app, labx, n, "raw = open('data/features.npy', 'rb').read()\n" + _metric_lines(lambda i: None))
    with app.state.store.ro() as cx:
        assert app.state.datachecks.run_files(cx, labx["id"], ref) == [new]
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["data"]["why"] == "unchecked" and x["status"] != "survived"


def test_data_made_from_one_recording_is_still_one_recording(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    (wav,) = _clips(app, labx, ["1-100032-A-0.wav"])
    emb = _file(app, labx, "embeddings.npz", b"PK\x05\x06" + b"\x00" * 18)               # an empty zip a run made from it
    with app.state.store.tx() as cx:
        app.state.datachecks.made(cx, labx["id"], emb, "claude", "code_run:0", [wav])
    app.state.datachecks.inspect("claude", _row(app, labx), None, [emb])
    h = _declared(c, kobby, labx, "Embeddings of one recording as three groups")
    n = give(app, labx["id"], "claude", "Run on them.", hypothesis=h["id"])
    ev, ref = _run(app, labx, n, "raw = open('data/embeddings.npz', 'rb').read()\n" + _metric_lines(lambda i: f"chunk_{i}"))
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["data"]["why"] == "more_groups" and x["status"] != "survived"


def test_reading_and_preparing_dont_stop_a_test_being_declared(board):
    c, app, kobby, labx = board
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Read the protocol first"}).json()
    n = give(app, labx["id"], "claude", "Read the protocol.", hypothesis=h["id"])
    mid = _file(app, labx, "protocol.txt", b"Run each arm on three seeds.", mime="text/plain")
    with app.state.store.tx() as cx:
        app.state.provenance.record(cx, labx["id"], n, "claude", "file", mid, "Run each arm on three seeds.")
    ok = c.post(f"/hypotheses/{h['id']}/test", headers=H(kobby), json=TEST)
    assert ok.status_code == 200


def test_a_stored_verdict_declared_after_a_run_doesnt_pass(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    h = _declared(c, kobby, labx, "Declared after a run, stored before the rule")
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    _run(app, labx, n, "print('peek: new wins')")
    with app.state.store.tx() as cx:                    # as an old declare() let it: the test stamped after that run
        cx.execute("UPDATE hypotheses SET declared_at=? WHERE id=?", (app.state.hypotheses.hub.now(), h["id"]))
    ev, ref = _run(app, labx, n, _metric_lines(lambda i: None))
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["code"]["why"] == "declared_late" and x["status"] != "survived"
    from relay import receipt as RC                     # its receipt holds: declared_late is the hub's word, never a pass
    rc = c.get(f"/hypotheses/{h['id']}/receipt", headers=H(kobby)).json()
    assert rc["gates"]["code"]["state"] == "fail" and RC.verify(rc, c.get("/v1/receipt-key").json()["key"]) == []


def test_a_check_moves_a_verdict_that_waited_on_it(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    mid = _file(app, labx, "features.npy", _npy((3, 2)))
    _fetched(app, labx, mid, "https://zenodo.org/records/1/files/features.npy", "features.npy")
    h = _declared(c, kobby, labx, "Waits on its data check")
    n = give(app, labx["id"], "claude", "Run on it.", hypothesis=h["id"])
    ev, ref = _run(app, labx, n, "raw = open('data/features.npy', 'rb').read()\n" + _metric_lines(lambda i: None))
    _supports_and_check(app, labx, n, ev, ref)
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "testing"
    app.state.datachecks.inspect("claude", _row(app, labx), None, [mid])                  # nothing else happens after it
    assert c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()["status"] == "survived"


def test_other_formats_are_read_by_their_headers_only(board, tmp_path):
    from relay import datacheck as DC
    p = tmp_path / "old.pkl"
    p.write_bytes(b"(lp0\nI1\naI2\na.")                                                 # protocol 0: no version byte
    assert "error" not in DC.inspect_other(str(p), "old.pkl")
    c, app, kobby, labx = board
    fake = _file(app, labx, "features.npy", b"a,b\n1,2\n", by="kobby")                   # a CSV named .npy
    n = give(app, labx["id"], "claude", "Profile it.")
    said = app.state.hosted.call("claude", {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}, "profile_data", {"id": fake}, n)
    assert "features.npy: npy file" in said
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT kind FROM data_checks WHERE file=?", (fake,)).fetchone()["kind"] == "error"


def test_a_failed_reevaluation_is_tried_again_next_start(board, monkeypatch):
    c, app, kobby, labx = board
    h = _declared(c, kobby, labx, "One that fails to work out")
    give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    with app.state.store.tx() as cx:
        cx.execute("DELETE FROM meta WHERE key='gate_rules'")
    def boom(self, c, hid, quiet=False):
        raise RuntimeError("boom")
    monkeypatch.setattr(HY.Hypotheses, "evaluate", boom)
    HY.Hypotheses(app.state.hypotheses.hub, start=True)
    with app.state.store.ro() as cx:
        assert not cx.execute("SELECT 1 FROM meta WHERE key='gate_rules'").fetchone()
    monkeypatch.undo()
    HY.Hypotheses(app.state.hypotheses.hub, start=True)
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT value FROM meta WHERE key='gate_rules'").fetchone()["value"] == HY.GATE_RULES


def test_one_recording_sliced_without_group_doesnt_survive(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    _clips(app, labx, ["1-100032-A-0.wav"])
    h = _declared(c, kobby, labx, "One recording sliced into 3 seeds without group=")
    n = give(app, labx["id"], "claude", "Run on one wav.", hypothesis=h["id"])
    ev, ref = _run(app, labx, n, "raw = open('data/1-100032-A-0.wav', 'rb').read()\n" + _metric_lines(lambda i: None))
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["data"]["why"] == "more_groups" and x["gates"]["data"]["state"] == "fail"
    assert x["status"] != "survived"


def test_failed_data_gate_doesnt_falsify_a_losing_run(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    _clips(app, labx, ["1-100032-A-0.wav"])
    h = _declared(c, kobby, labx, "Loss on sliced single recording stays inconclusive")
    n = give(app, labx["id"], "claude", "Run losing test on one wav.", hypothesis=h["id"])
    loss_lines = "\n".join(
        [f"print('METRIC name=acc value={v} seed={i} arm=base group=chunk_{i}')" for i, v in enumerate((0.90, 0.91, 0.92))]
        + [f"print('METRIC name=acc value={v} seed={i} arm=new group=chunk_{i}')" for i, v in enumerate((0.50, 0.51, 0.52))]
        + ["print('done')"]
    )
    ev, ref = _run(app, labx, n, "raw = open('data/1-100032-A-0.wav', 'rb').read()\n" + loss_lines)
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["data"]["why"] == "more_groups" and x["status"] == "inconclusive"


def test_bar_replication_on_unchecked_data_doesnt_survive(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    mid = _file(app, labx, "rep_unchecked.npy", _npy((4, 2)))
    _fetched(app, labx, mid, "https://zenodo.org/records/2/files/rep_unchecked.npy", "rep_unchecked.npy")
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Key idea needs checked replication", "bar": True, **TEST}).json()
    n1 = give(app, labx["id"], "claude", "Primary run.", hypothesis=h["id"])
    ev1, ref1 = _run(app, labx, n1, _metric_lines(lambda i: None))
    _supports_and_check(app, labx, n1, ev1, ref1)
    n2 = give(app, labx["id"], "claude", "Replication on unchecked npy.", hypothesis=h["id"])
    rep_lines = "\n".join(
        [f"print('METRIC name=acc value={v} seed={i + 10} arm=base')" for i, v in enumerate((0.50, 0.51, 0.52))]
        + [f"print('METRIC name=acc value={v} seed={i + 10} arm=new')" for i, v in enumerate((0.90, 0.91, 0.92))]
        + ["print('done')"]
    )
    ev2, ref2 = _run(app, labx, n2, "raw = open('data/rep_unchecked.npy', 'rb').read()\n" + rep_lines)
    _supports_and_check(app, labx, n2, ev2, ref2)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["data"]["why"] == "unchecked" and x["status"] != "survived"


def test_second_cloud_cell_keeps_first_cells_data_provenance(board):
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    mid = _file(app, labx, "hidden.npy", _npy((3, 2)))
    _fetched(app, labx, mid, "https://zenodo.org/records/3/files/hidden.npy", "hidden.npy")
    h = _declared(c, kobby, labx, "Two-cell sandbox keeps data provenance")
    n = give(app, labx["id"], "claude", "Two cells in one sandbox.", hypothesis=h["id"])
    row = _row(app, labx)
    app.state.cloud.run_code("claude", row, n, "raw = open('data/hidden.npy', 'rb').read()\nopen('inter.bin', 'wb').write(raw)\nprint('cached')")
    out = app.state.cloud.run_code("claude", row, n, "raw = open('inter.bin', 'rb').read()\n" + _metric_lines(lambda i: None))
    app.state.cloud.close(n)
    ev = re.search(r"ev_[0-9a-f]{10}", out).group()
    ref = re.search(r"code_run:\d+", out).group()
    _supports_and_check(app, labx, n, ev, ref)
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["gates"]["data"]["why"] == "unchecked" and x["status"] != "survived"




def test_a_tasks_output_files_record_every_cells_reads_worked_out_once_outside_the_write_lock(board):
    """Dec 12: collect worked out a finishing task's reads once per cell, each over every earlier cell, inside a write:
    205 s holding the database in a lab with hundreds of files. Now once, before the write, with the same result."""
    import json
    import threading
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    names = ["1-100032-A-0.wav", "1-110389-A-0.wav", "1-115545-A-0.wav"]
    clips = _clips(app, labx, names)
    n = give(app, labx["id"], "claude", "Measure the clips.")
    cloud, dc, store = app.state.cloud, app.state.datachecks, app.state.store
    for name in names:                                    # one cell per clip, in the task's one machine
        cloud.run_code("claude", _row(app, labx), n, f"print(len(open('data/{name}', 'rb').read()))")
    cloud.run_code("claude", _row(app, labx), n,
                   "import os\nd = '/work/out' if os.path.isdir('/work/out') else 'out'\nos.makedirs(d, exist_ok=True)\n"
                   "open(os.path.join(d, 'sizes.csv'), 'w').write('clip,bytes\\n')\n")
    calls, real = [], dc.run_files

    def spy(cx, lab_id, ref):
        calls.append(threading.get_ident() in store.holding)   # True: a write was open on this thread
        return real(cx, lab_id, ref)
    dc.run_files = spy
    try:
        ids = cloud.collect("claude", n)
    finally:
        dc.run_files = real
    assert len(ids) == 1 and calls == [False]
    with store.ro() as cx:
        src = dc.source(cx, ids[0])
        last = cx.execute("SELECT MAX(id) n FROM code_runs WHERE task=?", (n,)).fetchone()["n"]
    assert src["run"] == f"code_run:{last}" and sorted(json.loads(src["made_from"])) == sorted(clips)


def test_many_output_files_look_up_their_reads_recordings_once_and_never_inside_the_write(board):
    """Dec 12: with the reads worked out outside the write, collect still worked out each read file's recording once
    per output file, inside it: 165 s holding the database. Now once per read file, before the write."""
    import threading
    c, app, kobby, labx = board
    _cloud(c, kobby, labx)
    names = ["1-100032-A-0.wav", "1-110389-A-0.wav", "1-115545-A-0.wav"]
    clips = _clips(app, labx, names)
    n = give(app, labx["id"], "claude", "Measure the clips.")
    cloud, dc, store = app.state.cloud, app.state.datachecks, app.state.store
    for name in names:
        cloud.run_code("claude", _row(app, labx), n, f"print(len(open('data/{name}', 'rb').read()))")
    cloud.run_code("claude", _row(app, labx), n,
                   "import os\nd = '/work/out' if os.path.isdir('/work/out') else 'out'\nos.makedirs(d, exist_ok=True)\n"
                   "for i in range(6):\n    open(os.path.join(d, f'part{i}.csv'), 'w').write('clip,bytes\\n')\n")
    inside, looked, real = [], [], dc.recording

    def spy(cx, lab_id, mid, depth=0, seen=None):
        inside.append(threading.get_ident() in store.holding)
        if depth == 0:
            looked.append(mid)
        return real(cx, lab_id, mid, depth, seen)
    dc.recording = spy
    try:
        ids = cloud.collect("claude", n)
    finally:
        dc.recording = real
    assert len(ids) == 6 and not any(inside)                      # nothing worked out while the write was open
    assert sorted(looked) == sorted(clips)                        # each clip once, not once per output file
    with store.ro() as cx:
        recs = {dc.source(cx, m)["recording"] for m in ids}
    assert len(recs) == 1                                         # every output file records the same thing
