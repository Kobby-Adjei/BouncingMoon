"""A big notebook opens in one build, shared: reads under the same live state share it, a change builds it again, readers
asking at once wait for one build, and it goes packed with gzip. Source texts stay out of the read."""
import gzip
import threading
import time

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
    ts = [threading.Thread(target=lambda: got.append(reads.get(("lab", "kobby"), make))) for _ in range(6)]
    for t in ts:
        t.start()
    time.sleep(0.2)
    go.set()
    for t in ts:
        t.join(5)
    assert built == [1] and got == ["the read"] * 6
    # a build that fails fails for everyone waiting on it, and isn't kept
    boom, waiting = threading.Event(), []

    def bad():
        boom.wait(5)
        raise ValueError("no such lab")

    def wait_bad():
        try:
            reads.get(("lab", "gone"), bad)
        except ValueError as e:
            waiting.append(str(e))
    ts = [threading.Thread(target=wait_bad) for _ in range(3)]
    for t in ts:
        t.start()
    time.sleep(0.2)
    boom.set()
    for t in ts:
        t.join(5)
    assert waiting == ["no such lab"] * 3 and ("lab", "gone") not in reads.done


def test_kept_reads_are_few():
    reads = NB.Reads()
    for i in range(NB.Reads.KEEP + 5):
        reads.get(i, lambda: i)
    assert len(reads.done) == NB.Reads.KEEP and 0 not in reads.done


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
    seen = []
    real = app.state.provenance.of_task

    def of_task(cx, task, context=True):
        seen.append(context)
        return real(cx, task, context=context)
    monkeypatch.setattr(app.state.provenance, "of_task", of_task)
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
    assert cell["claims"] and cell["claims"][0]["source"]["title"] == "A paper" and seen and not any(seen)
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
