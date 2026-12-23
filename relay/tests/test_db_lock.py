"""The database's write lock (Dec 8 incident: 3.5 minutes of "database is locked"). A BEGIN that finds the database
locked says so (not "cannot rollback"), a hosted agent's task and the files worker wait out a busy moment instead of
failing, and a cloud run that prints fast writes its log about once a second, not once a line."""
import os
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from relay import hosted as HO
from relay import hub as HUB
from relay import sandbox as SB
from relay.hub import Store, create_app
from relay.tests.test_hosted import ADMIN, SCRIPT, FakeChat, H, give, setup, until


def hold_lock(path: str, seconds: float) -> threading.Event:
    """Another connection takes the write lock and keeps it `seconds`. Returns once it holds it."""
    held = threading.Event()

    def run():
        c = sqlite3.connect(path, isolation_level=None)
        c.execute("BEGIN IMMEDIATE")
        held.set()
        time.sleep(seconds)
        c.execute("ROLLBACK")
        c.close()
    threading.Thread(target=run, daemon=True).start()
    assert held.wait(5)
    return held


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = Store(str(tmp_path))
    s.busy = 0.2                                   # a busy database answers "locked" in 0.2 s here, not 30
    monkeypatch.setattr(HUB, "LOCK_PAUSE", 0.05)
    with s.tx() as c:
        c.execute("CREATE TABLE t (x INTEGER)")
    return s


def test_a_begin_that_finds_the_database_locked_says_so(store):
    hold_lock(store.db_path, 1.0)
    told = []
    store.on_news = told.append
    with pytest.raises(sqlite3.OperationalError) as e:
        with store.tx() as c:
            c.execute("INSERT INTO t VALUES (1)")
    assert "locked" in str(e.value) and "rollback" not in str(e.value)   # the real error, not "cannot rollback"
    assert store.local.depth == 0 and not told
    time.sleep(1.0)
    with store.tx() as c:                          # and the store works again once the lock is gone
        c.execute("INSERT INTO t VALUES (2)")
    with store.ro() as c:
        assert [r["x"] for r in c.execute("SELECT x FROM t")] == [2]


def test_an_error_inside_a_write_rolls_it_back_and_is_the_error_raised(store):
    with pytest.raises(ValueError):
        with store.tx() as c:
            c.execute("INSERT INTO t VALUES (1)")
            raise ValueError("mine")
    with store.ro() as c:
        assert c.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0


def test_a_patient_writer_waits_out_a_lock_and_others_do_not(store):
    hold_lock(store.db_path, 0.5)
    with pytest.raises(sqlite3.OperationalError):  # not patient: locked after the busy timeout
        with store.tx():
            pass
    hold_lock(store.db_path, 0.5)
    ran = []
    with store.patient():
        with store.tx() as c:                      # patient: BEGIN tries again until the lock is gone
            ran.append(1)
            c.execute("INSERT INTO t VALUES (3)")
    assert ran == [1]                              # the body ran once: only BEGIN is tried again
    assert getattr(store.local, "tries", 1) == 1   # patience ends with its block
    with store.ro() as c:
        assert c.execute("SELECT x FROM t").fetchone()["x"] == 3


def test_patience_gives_up_after_its_tries(store, monkeypatch):
    hold_lock(store.db_path, 5.0)
    t0 = time.monotonic()
    with pytest.raises(sqlite3.OperationalError):
        with store.patient(tries=2):
            with store.tx():
                pass
    assert time.monotonic() - t0 < 2.0            # two BEGINs of 0.2 s and one pause, not forever


# ---------------------------------------------------------------- a hosted agent's task
class HoldingChat(FakeChat):
    """A model turn during which another writer takes the database for a while (as the cloud run's log did)."""
    path = None

    def step(self, on_text, stopping):
        t = self.turns[0] if self.turns else {}
        if t.get("hold"):
            hold_lock(HoldingChat.path, t["hold"])
        return super().step(on_text, stopping)


@pytest.fixture
def holding(tmp_path, monkeypatch):
    SCRIPT.clear()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={"claude": HoldingChat, "openai": FakeChat, "gemini": FakeChat, "grok": FakeChat},
                     cloud_box=SB.LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    HoldingChat.path = app.state.store.db_path
    monkeypatch.setattr(HUB, "LOCK_PAUSE", 0.2)
    return c, app, kobby


def test_a_hosted_task_is_not_failed_by_a_moment_of_locked_database(holding):
    c, app, kobby = holding
    labx = setup(c, kobby)
    app.state.store.busy = 0.3                     # the turn's writes find the database locked, at first
    SCRIPT["claude"] = [{"text": "Working on it.", "hold": 1.0, "calls": []}]
    n = give(c, kobby, labx)["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()),
              seconds=15)
    assert t["status"] == "done", t["result"]
    assert "Working on it." in t["result"] and "couldn't run this" not in (t["result"] or "")


# ---------------------------------------------------------------- a cloud run's live output
class ChattyBox(SB.LocalBox):
    """A cloud machine whose output comes a line at a time, as Modal's does, and fast."""
    def run(self, code, seconds, stop=None, out=None):
        if not out:
            return super().run(code, seconds, stop, out)
        lines = [f"step {i} loss {1 / (i + 1):.4f}\n" for i in range(3000)]
        for i, line in enumerate(lines):
            out(line)
            if i % 500 == 0:
                time.sleep(0.3)                    # it takes a little while: a write or two lands meanwhile
        out("no newline at the end")
        return {"stdout": "".join(lines) + "no newline at the end", "stderr": "", "exit_code": 0, "stopped": False,
                "streamed": True}


def test_a_cloud_run_that_prints_fast_writes_its_log_about_once_a_second(holding):
    c, app, kobby = holding
    labx = setup(c, kobby)
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"}).status_code == 200
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"}).status_code == 200
    app.state.cloud.Box = ChattyBox
    ex = app.state.cloud.hub.experiments
    writes, real = [], ex.cloud_log
    ex.cloud_log = lambda eid, text, **kw: (writes.append(text), real(eid, text, **kw))[1]
    x = c.post("/experiments", headers=H(kobby), json={"lab": labx["id"], "title": "Chatty", "code": "print(1)"}).json()
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={}).status_code == 200
    done = until(lambda: (lambda e: e if e["status"] in ("done", "failed") else None)(
        c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()), seconds=20)
    assert done["status"] == "done", done.get("error")
    streamed = [w for w in writes if "step " in w or "no newline" in w]
    assert 1 <= len(streamed) <= 8, len(streamed)  # 3000 lines in a few writes, not 3000
    assert all(w.endswith("\n") for w in streamed[:-1])           # whole lines only, until the very end
    log = "".join(streamed)
    assert log.count("\n") == 3000 and log.index("step 0 ") < log.index("step 2999 ") and log.endswith("no newline at the end")


def _cloud_lab(c, app, kobby):
    labx = setup(c, kobby)
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"}).status_code == 200
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"}).status_code == 200
    return labx


def _run(c, kobby, labx, title):
    x = c.post("/experiments", headers=H(kobby), json={"lab": labx["id"], "title": title, "code": "print('hello once')"}).json()
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={}).status_code == 200
    return until(lambda: (lambda e: e if e["status"] in ("done", "failed") else None)(
        c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()), seconds=20)


def test_a_cloud_run_whose_start_hits_a_locked_database_tries_again_or_says_it_failed(holding, monkeypatch):
    """Codex M7: the start's write failing left the run approved, with nothing to start it again."""
    c, app, kobby = holding
    labx = _cloud_lab(c, app, kobby)
    monkeypatch.setattr(SB, "START_PAUSE", 0.05)
    ex, real, calls = app.state.cloud.hub.experiments, app.state.cloud.hub.experiments.cloud_start, []

    def flaky(eid, payer=None):
        calls.append(eid)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(eid, payer)
    ex.cloud_start = flaky
    assert _run(c, kobby, labx, "Once locked")["status"] == "done" and len(calls) == 2

    def locked(eid, payer=None):
        raise sqlite3.OperationalError("database is locked")
    ex.cloud_start = locked
    e = _run(c, kobby, labx, "Always locked")
    assert e["status"] == "failed" and "Run it again" in e["error"]


def test_a_failed_wake_after_the_log_is_written_does_not_write_it_twice(holding):
    """Codex M8: the wake after the commit failing made the run's writer put the same lines back and write them again."""
    c, app, kobby = holding
    labx = _cloud_lab(c, app, kobby)
    ex = app.state.cloud.hub.experiments

    def broken(eid, thread):
        raise RuntimeError("no wake")
    ex._notify_log = broken
    e = _run(c, kobby, labx, "Wake fails")
    assert e["status"] == "done", e.get("error")
    assert (e.get("log") or "").count("hello once") == 1, e.get("log")


# ---------------------------------------------------------------- Dec 12: who holds the lock, and what a busy lock may fail
def test_a_busy_begin_names_the_write_holding_the_database_and_a_long_write_is_logged(store, caplog):
    store.long_tx = 0.1
    held = threading.Event()

    def slow_writer():
        with store.tx() as c:
            c.execute("INSERT INTO t VALUES (1)")
            held.set()
            time.sleep(0.8)
    th = threading.Thread(target=slow_writer)
    th.start()
    assert held.wait(5)
    with caplog.at_level("WARNING", logger="relay"):
        with pytest.raises(sqlite3.OperationalError):
            with store.patient(tries=2):
                with store.tx():
                    pass
        th.join()
    said = caplog.text
    assert "it's held by test_db_lock.py:" in said and "slow_writer for" in said
    assert "a write held the database for" in said and "slow_writer" in said.split("a write held the database for")[1]
    assert store.holding == {}


def test_signing_in_never_waits_on_a_busy_database_for_its_last_seen_time(holding):
    c, app, kobby = holding
    app.state.store.busy = 3.0
    with app.state.store.tx() as cx:                       # long enough ago that this request would write it
        cx.execute("UPDATE agents SET last_seen=0 WHERE handle='kobby'")
    hold_lock(app.state.store.db_path, 2.0)
    t0 = time.monotonic()
    assert c.get("/labs", headers=H(kobby)).status_code == 200
    assert time.monotonic() - t0 < 1.5


def test_a_last_seen_write_neither_waits_for_the_disk_nor_does_the_checkpoint(store):
    """Dec 23: sign-ins held the database 8 to 18 s while the disk was busy, though each wrote one row: the time went
    on flushing its commit to disk and, now and then, on copying the whole WAL into the database. A write that may be
    skipped (tx(wait=...)) commits without a flush and leaves checkpoints to ordinary writes."""
    reader = sqlite3.connect(store.db_path, isolation_level=None)
    page = reader.execute("PRAGMA page_size").fetchone()[0]
    usual = reader.execute("PRAGMA synchronous").fetchone()[0]
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM t").fetchone()   # an open read: nothing written after it can be checkpointed yet
    for _ in range(4):                                    # well past the 1000 pages that start a checkpoint
        with store.tx() as c:
            c.execute("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<?)"
                      " INSERT INTO t SELECT randomblob(?) FROM n", (2000, page // 2))
    reader.execute("COMMIT")                              # done reading, still open: as the hub's own watcher is (Reads)
    size = os.path.getsize(store.db_path)
    with store.tx(wait=0.25) as c:
        assert c.execute("PRAGMA synchronous").fetchone()[0] == 1          # NORMAL: no flush on commit
        c.execute("INSERT INTO t VALUES (-1)")
    assert os.path.getsize(store.db_path) == size        # it didn't copy the WAL into the database
    with store.tx() as c:
        assert c.execute("PRAGMA synchronous").fetchone()[0] == usual      # as before, for everything else
        c.execute("INSERT INTO t VALUES (-2)")
    assert os.path.getsize(store.db_path) > size         # the next ordinary write did
    with store.ro() as c:
        assert c.execute("SELECT COUNT(*) FROM t WHERE x<0").fetchone()[0] == 2
    reader.close()


class LockedChat(FakeChat):
    """A model turn cut short by the hub's own database (its live progress write found it locked)."""
    cuts = 1                                               # turns cut short in all (each new run replays the script)

    def step(self, on_text, stopping):
        if LockedChat.cuts:
            LockedChat.cuts -= 1
            raise sqlite3.OperationalError("database is locked")
        return super().step(on_text, stopping)


def test_a_hosted_turn_cut_short_by_the_hubs_busy_database_goes_on_and_blames_no_company(tmp_path, monkeypatch):
    SCRIPT.clear()
    monkeypatch.setattr(HO, "BUSY_AGAIN", 0.3)
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False,
                     hosted_chats={"claude": LockedChat, "openai": FakeChat, "gemini": FakeChat, "grok": FakeChat},
                     cloud_box=SB.LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    labx = setup(c, kobby)
    LockedChat.cuts = 1
    SCRIPT["claude"] = [{"text": "Done after the wait."}]
    n = give(c, kobby, labx)["task"]["id"]
    seen = set()

    def over():
        x = c.get(f"/tasks/{n}", headers=H(kobby)).json()
        seen.add(x["status"])
        return x if x["status"] in ("done", "stuck") else None
    t = until(over, seconds=15)
    assert t["status"] == "done" and "Done after the wait." in t["result"]
    assert "stuck" not in seen and "API said" not in (t["result"] or "")
