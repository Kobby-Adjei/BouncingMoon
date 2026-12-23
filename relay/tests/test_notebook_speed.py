"""A big notebook opens in one build, shared: reads under the same live state share it, a change builds it again, readers
asking at once wait for one build, writes during a build queue one more build (never one per ask), and it goes packed
with gzip. Source texts stay out of the read."""
import gzip
import json
import os
import threading
import time
import traceback

from relay import notebook as NB
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_hypotheses import board, give, opened  # noqa: F401  (board is a fixture)


def counting(monkeypatch):
    calls = []
    real = NB.build

    def build(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(NB, "build", build)
    return calls


def test_reads_under_the_same_state_share_one_build_and_a_change_builds_again(board, monkeypatch):
    c, app, kobby, labx = board
    calls = counting(monkeypatch)
    url = f"/labs/{labx['id']}/notebook"
    a = c.get(url, headers=H(kobby))
    b = c.get(url, headers=H(kobby))
    assert a.status_code == b.status_code == 200 and a.json() == b.json() and len(calls) == 1
    assert a.headers["X-Relay-State"] == b.headers["X-Relay-State"]
    assert "tasks;dur=" in a.headers["Server-Timing"] and "narrate;dur=" in a.headers["Server-Timing"]
    # each way of reading it is its own read
    assert c.get(url + "?hidden=1", headers=H(kobby)).status_code == 200 and len(calls) == 2
    # something changes in the notebook: the next read is new, and has it
    n = give(app, labx["id"], "claude", "Read the second paper.")
    d = c.get(url, headers=H(kobby))
    assert len(calls) == 3 and d.headers["X-Relay-State"] != a.headers["X-Relay-State"]
    assert any(x.get("task") == n for x in d.json()["cells"])
    # a kept read lasts TTL seconds at most: what depends on the clock stays near now
    monkeypatch.setattr(NB.Reads, "TTL", 0.0)
    c.get(url, headers=H(kobby))
    assert len(calls) == 4


def test_readers_asking_at_once_wait_for_one_build():
    reads, built, go = NB.Reads(), [], threading.Event()

    def make():
        built.append(1)
        go.wait(5)
        return "the read"
    got = []
    ts = [threading.Thread(target=lambda: got.append(reads.get(("lab", "kobby"), lambda: "s1", make))) for _ in range(6)]
    for t in ts:
        t.start()
    time.sleep(0.2)
    go.set()
    for t in ts:
        t.join(5)
    assert built == [1] and got == [("s1", "the read")] * 6
    # a build that fails fails for everyone waiting on it, and isn't kept
    boom, waiting = threading.Event(), []

    def bad():
        boom.wait(5)
        raise ValueError("no such lab")

    def wait_bad():
        try:
            reads.get(("lab", "gone"), lambda: "s1", bad)
        except ValueError as e:
            waiting.append(str(e))
    ts = [threading.Thread(target=wait_bad) for _ in range(3)]
    for t in ts:
        t.start()
    time.sleep(0.2)
    boom.set()
    for t in ts:
        t.join(5)
    assert waiting == ["no such lab"] * 3 and reads.lanes[("lab", "gone")]["last"] is None


def test_writes_during_a_slow_build_queue_one_more_build_not_one_each():
    """The Dec 2026 pile-up: a build takes longer than the gap between an agent's writes, and every wake, tab and retry
    started its own build. Now a lane runs one build; every reader who asks under a newer state while it runs waits
    for one next build, stamped when it starts, so each gets a read at least as new as what it asked under."""
    reads, lock = NB.Reads(), threading.Lock()
    state = {"v": 0}
    running, most, built, gates = [0], [0], [], [threading.Event(), threading.Event()]

    def stamp():
        return ("live", state["v"])

    def make():
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
            n = len(built)
            built.append(stamp())
        gates[min(n, 1)].wait(5)
        with lock:
            running[0] -= 1
        return f"read {n}"
    got = {}

    def ask(i):
        got[i] = reads.get(("lab", "kobby"), stamp, make)
    first = threading.Thread(target=ask, args=(0,))
    first.start()
    time.sleep(0.1)
    ts = []
    for i in range(1, 9):                                # an agent writes, a wake and a tab ask, again and again
        state["v"] = i
        ts.append(threading.Thread(target=ask, args=(i,)))
        ts[-1].start()
        time.sleep(0.02)
    time.sleep(0.2)
    assert len(built) == 1                               # nothing else started while the first build runs
    gates[0].set()
    gates[1].set()
    for t in [first, *ts]:
        t.join(5)
    assert len(built) == 2 and most[0] == 1
    assert got[0] == (("live", 0), "read 0")
    assert all(got[i] == (("live", 8), "read 1") for i in range(1, 9))
    # nothing new since: the kept read is served without a build
    assert reads.get(("lab", "kobby"), stamp, make) == (("live", 8), "read 1") and len(built) == 2
    # another person's read is a lane of its own
    gates[1].set()
    assert reads.get(("lab", "amara"), stamp, make)[1] == "read 2" and len(built) == 3


def test_a_failed_build_still_lets_the_queued_one_run():
    reads, go, built = NB.Reads(), threading.Event(), []
    state = {"v": 0}

    def make():
        built.append(state["v"])
        if len(built) == 1:
            go.wait(5)
            raise RuntimeError("the database was busy")
        return "fresh"
    out = {}

    def ask(i):
        try:
            out[i] = reads.get("lane", lambda: state["v"], make)
        except RuntimeError as e:
            out[i] = str(e)
    a = threading.Thread(target=ask, args=(0,))
    a.start()
    time.sleep(0.1)
    state["v"] = 1
    b = threading.Thread(target=ask, args=(1,))
    b.start()
    time.sleep(0.1)
    go.set()
    a.join(5)
    b.join(5)
    assert out == {0: "the database was busy", 1: (1, "fresh")} and built == [0, 1]


def test_kept_reads_are_few():
    reads = NB.Reads()
    for i in range(NB.Reads.KEEP + 5):
        reads.get(i, lambda: "s", lambda: i)
    assert len(reads.lanes) == NB.Reads.KEEP and 0 not in reads.lanes


def test_a_kept_read_past_its_time_is_let_go(monkeypatch):
    """A read past TTL is never served again, so nothing holds it: a big notebook's read is megabytes per lane."""
    reads, clock = NB.Reads(), [100.0]
    monkeypatch.setattr(NB.time, "monotonic", lambda: clock[0])
    reads.get("a", lambda: "s", lambda: "big")
    assert reads.lanes["a"]["last"] is not None
    clock[0] += NB.Reads.TTL + 1
    reads.get("b", lambda: "s", lambda: "other")
    assert reads.lanes["a"]["last"] is None and reads.lanes["b"]["last"] is not None


def test_the_read_goes_packed_and_unpacks_to_the_same_notebook(board):
    c, app, kobby, labx = board
    give(app, labx["id"], "claude", "Read the paper. " * 200)
    url = f"/labs/{labx['id']}/notebook"
    plain = c.get(url, headers={**H(kobby), "Accept-Encoding": "identity"})
    assert plain.headers.get("content-encoding") is None and plain.headers["Vary"] == "Accept-Encoding"
    raw = c.get(url, headers={**H(kobby), "Accept-Encoding": "gzip"})
    assert raw.headers["content-encoding"] == "gzip" and raw.json() == plain.json()
    assert len(gzip.compress(plain.content)) < len(plain.content)
    # an error is still an error
    assert c.get("/labs/lab_nope/notebook", headers=H(kobby)).status_code == 400


def test_the_notebook_reads_no_source_text(board, monkeypatch):
    c, app, kobby, labx = board
    seen, asked = [], []
    real, real_lab = app.state.provenance.of_task, app.state.provenance.of_lab

    def of_task(cx, task, context=True):
        seen.append(context)
        return real(cx, task, context=context)

    def of_lab(cx, lab_id):
        asked.append(lab_id)
        return real_lab(cx, lab_id)
    monkeypatch.setattr(app.state.provenance, "of_task", of_task)
    monkeypatch.setattr(app.state.provenance, "of_lab", of_lab)
    n = give(app, labx["id"], "claude", "Read the paper.")
    app.state.tasks.finish("claude", n, "Read it.", [])
    with app.state.store.tx() as cx:
        cx.execute("INSERT INTO evidence(id,lab,task,by,kind,ref,title,url,text,sha256,created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   ("ev_0000000001", labx["id"], n, "claude", "paper", "arxiv:1", "A paper", "https://x", "word " * 1000, "0", 1.0))
        cx.execute("INSERT INTO claims(id,lab,task,step,by,text,kind,evidence,quote,start,end,score,status,created) VALUES "
                   "(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ("cl_1", labx["id"], n, 0, "claude", "It says so", "source", "ev_0000000001",
                                                    "word word", 0, 9, 1.0, "verified", 1.0))
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    cell = next(x for x in nb["cells"] if x.get("task") == n)
    # every task's claims in one read of the lab (provenance.of_lab), which takes no source text
    assert cell["claims"] and cell["claims"][0]["source"]["title"] == "A paper" and asked == [labx["id"]] and not seen
    with app.state.store.ro() as cx:
        assert real_lab(cx, labx["id"])[n][0]["context"] is None
        assert real_lab(cx, labx["id"])[n] == [{**x, "evidence": {**x["evidence"], "retracted": False}} for x in real(cx, n, context=False)]
    # elsewhere the words around a quote are still there
    with app.state.store.ro() as cx:
        assert real(cx, n)[0]["context"]["match"] == "word word"
        assert real(cx, n, context=False)[0]["context"] is None


def test_any_write_builds_it_again_even_one_that_wakes_nobody(board, monkeypatch):
    c, app, kobby, labx = board
    calls = counting(monkeypatch)
    url = f"/labs/{labx['id']}/notebook"
    a = c.get(url, headers=H(kobby))
    with app.state.store.tx() as cx:                    # a write with no lab_changed: the live state doesn't move
        cx.execute("UPDATE labs SET budget=42 WHERE id=?", (labx["id"],))
    b = c.get(url, headers=H(kobby))
    assert a.headers["X-Relay-State"] == b.headers["X-Relay-State"] and len(calls) == 2
    assert b.json()["lab"]["budget"] == 42


RUNS = 40


def test_a_read_finds_each_tasks_files_by_index_and_opens_no_connection_per_run(board, monkeypatch):
    """What made a 2,000-cell notebook's read take 25 s: each run opened the database again (only to say whether it has
    the lab's files, which the notebook doesn't show), and each task's files were found by reading all the lab's files."""
    c, app, kobby, labx = board
    with app.state.store.ro() as cx:
        plan = " ".join(r[3] for r in cx.execute("EXPLAIN QUERY PLAN SELECT file FROM lab_files WHERE lab=? AND task=? ORDER BY id",
                                                 (labx["id"], 1)))
    assert "lab_files_by_task" in plan
    with app.state.store.tx() as db:
        for i in range(RUNS):
            db.execute("INSERT INTO experiments(id,thread,proposed_by,title,why,filename,code,preset,requirements,inputs,minutes,runner,"
                       "status,created,updated,approved_by,log) VALUES (?,?,'claude','t','','main.py','print(1)','data','[]','[]',5,"
                       "'cloud','done',?,?,'kobby','')", (f"ex_{i:010d}", labx["thread"], i, i))
    opened = []
    real = type(app.state.store).ro

    def ro(self):
        # only the notebook's own reads count: sign-in and other threads' reads don't grow with runs, and on a slow
        # machine they came to 9 and failed the old "fewer than 5" with only 5 runs
        if any(f.filename.endswith(os.path.join("relay", "notebook.py")) for f in traceback.extract_stack()):
            opened.append(1)
        return real(self)
    monkeypatch.setattr(type(app.state.store), "ro", ro)
    r = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby))
    assert r.status_code == 200 and sum(x["kind"] == "experiment" for x in r.json()["cells"]) == RUNS
    assert len(opened) < RUNS // 4          # a few reads for the whole notebook, never one a run
    # a run read on its own still says whether it has the lab's files
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT * FROM experiments WHERE id='ex_0000000000'").fetchone()
    assert "lab_files" in app.state.experiments.out(row) and "lab_files" not in app.state.experiments.out(row, files=False)


def test_listing_a_labs_runs_holds_no_write_while_it_builds_the_list(board, monkeypatch):
    """Listing a lab's runs (GET /experiments, MCP experiment_status with lab) built every run's entry inside the write
    lock: on a lab of hundreds of runs it held the database for over a minute and every agent's task poll failed."""
    c, app, kobby, labx = board
    with app.state.store.tx() as db:
        for i in range(5):
            db.execute("INSERT INTO experiments(id,thread,proposed_by,title,why,filename,code,preset,requirements,inputs,minutes,runner,"
                       "status,created,updated,approved_by,log) VALUES (?,?,'claude','t','','main.py','print(1)','data','[]','[]',5,"
                       "'cloud','done',?,?,'kobby','')", (f"ex_{i:010d}", labx["thread"], i, i))
    ex, store = app.state.experiments, app.state.store
    depths, real = [], type(ex).out

    def out(self, r, *a, **k):
        depths.append(getattr(store.local, "depth", 0))
        return real(self, r, *a, **k)
    monkeypatch.setattr(type(ex), "out", out)
    r = c.get(f"/experiments?lab={labx['id']}", headers=H(kobby))
    assert r.status_code == 200 and [x["id"] for x in r.json()] == [f"ex_{i:010d}" for i in range(5)]
    assert depths == [0] * 5
    assert all("code" not in x and "lab_files" not in x for x in r.json())


def test_opening_one_run_holds_no_write_while_it_reads_the_run(board, monkeypatch):
    """Opening one run (GET /experiments/{id}, and an agent's experiment_status with its task) read the run, its long log
    and its model calls inside the write lock: on Dec 13 a 1,020-call run held it for 15 s and every request waited. Now
    only the sweep and the evidence row are written; the evidence is kept only while the task is still open."""
    from relay import modelcalls as MC
    c, app, kobby, labx = board
    cc = c.post("/agents", headers=H(kobby), json={"handle": "cc"}).json()["token"]
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "skeptic"})
    n = give(app, labx["id"], "cc", "Check the run")
    store, ex = app.state.store, app.state.experiments
    with store.tx() as db:
        db.execute("INSERT INTO experiments(id,thread,proposed_by,title,why,filename,code,preset,requirements,inputs,minutes,runner,"
                   "status,created,updated,approved_by,log,models,model_ids) VALUES ('ex_big0000001',?,'kobby','Live test','',"
                   "'main.py','print(1)','data','[]','[]',30,'cloud','done',1,1,'kobby',?,'[\"openrouter\"]','[\"qwen/q\"]')",
                   (labx["thread"], "METRIC name=open_correct value=100 seed=1 arm=neutral group=rec1\n" * 2000))
        for i in range(50):
            db.execute("INSERT INTO model_calls(experiment,lab,provider,model,path,sent,status,cost,created) VALUES "
                       "('ex_big0000001',?,'openrouter','qwen/q','chat/completions',1,200,0.0001,?)", (labx["id"], i))
    depths, real_out, real_summary = [], type(ex).out, MC.summary

    def out(self, r, *a, **k):
        depths.append(("out", getattr(store.local, "depth", 0)))
        return real_out(self, r, *a, **k)

    def summary(cx, eid):
        depths.append(("calls", getattr(store.local, "depth", 0)))
        return real_summary(cx, eid)
    monkeypatch.setattr(type(ex), "out", out)
    monkeypatch.setattr(MC, "summary", summary)
    r = c.get("/experiments/ex_big0000001", headers=H(kobby))
    assert r.status_code == 200 and r.json()["model_calls"]["calls"] == 50
    assert depths == [("out", 0), ("calls", 0)]

    def mcp(args):
        return c.post("/mcp", headers=H(cc), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                   "params": {"name": "experiment_status", "arguments": args}}).json()
    depths.clear()
    got = mcp({"id": "ex_big0000001", "task": n})
    assert "Evidence ev_" in json.dumps(got) and depths == [("calls", 0)]
    # the check's verdict lands while the run is being read: the run is not kept in a finished task
    with store.ro() as db:
        kept = db.execute("SELECT COUNT(*) FROM evidence WHERE task=?", (n,)).fetchone()[0]

    def closes(cx, eid):
        with store.tx() as w:
            w.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (n,))
        return real_summary(cx, eid)
    monkeypatch.setattr(MC, "summary", closes)
    with store.tx() as db:                       # new words, so it would be new evidence
        db.execute("UPDATE experiments SET log=log || 'one more line' WHERE id='ex_big0000001'")
    got = mcp({"id": "ex_big0000001", "task": n})
    assert "isn't an open task of yours" in json.dumps(got)
    with store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM evidence WHERE task=?", (n,)).fetchone()[0] == kept


def test_a_slow_read_says_in_the_log_how_long_it_took_and_where_its_build_went(board, monkeypatch, capsys):
    """Dec 21: a notebook read on the hub took 4.9 s while the same build took 0.27 s on a copy; the hub's log has to say
    whether a slow read built (and on what) or waited. Only reads over SLOW_READ_MS say anything; no cell text goes."""
    c, app, kobby, labx = board
    url = f"/labs/{labx['id']}/notebook"
    assert c.get(url, headers=H(kobby)).status_code == 200
    assert "slow read" not in capsys.readouterr().out                # a quick read stays quiet
    monkeypatch.setattr(NB, "SLOW_READ_MS", 0)
    give(app, labx["id"], "claude", "Read the second paper.")
    assert c.get(url, headers=H(kobby)).status_code == 200
    line = [x for x in capsys.readouterr().out.splitlines() if x.startswith("slow read:")]
    assert len(line) == 1 and f"notebook {labx['id']} " in line[0] and "built here: " in line[0] and "tasks;dur=" in line[0]
    assert "Read the second paper" not in line[0]
    assert c.get(url, headers=H(kobby)).status_code == 200            # the same state: kept, not built
    assert "kept or another request's build" in capsys.readouterr().out
    assert c.get(f"/labs/{labx['id']}/notebook/cells?ids=x", headers=H(kobby)).status_code == 200
    assert f"slow read: cells {labx['id']} " in capsys.readouterr().out
