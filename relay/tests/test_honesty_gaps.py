"""Honesty gaps, closed: a PDF's own file is kept beside its text, a person backs their work the way an agent does,
a run can be run again and the numbers compared from both outputs, and a run promised no internet gets none."""
import json

import pytest

from relay import cli
from relay import experiments as EX
from relay import literature as L
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give, opened  # noqa: F401  (board is a fixture)

PDF = b"%PDF-1.4 fake bytes of the paper itself"


def test_a_pdfs_own_file_is_kept_and_opens_for_the_lab_only(board, monkeypatch):
    c, app, kobby, labx = board
    monkeypatch.setattr(L, "get", lambda url, **kw: (url, "application/pdf", PDF))
    monkeypatch.setattr(L, "pdf_text", lambda data: "We find a 9 point gain on the held-out set.")
    n = give(app, labx["id"], "claude", "Read it.")
    ev = opened(app, labx, "claude", n, "https://publisher.org/paper.pdf")
    got = c.get(f"/evidence/{ev}/original", headers=H(kobby))
    assert got.status_code == 200 and got.content == PDF and got.headers["content-type"] == "application/pdf"
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    stranger = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]          # a person not in the lab
    assert c.get(f"/evidence/{ev}/original", headers=H(stranger)).status_code == 404
    app.state.tasks.finish("claude", n, "A 9 point gain.", [], claims=[{"text": "gain", "evidence": ev, "quote": "a 9 point gain"}])
    assert c.get(f"/tasks/{n}/claims", headers=H(kobby)).json()[0]["evidence"]["original"] is True



def test_a_person_backs_their_own_task_with_a_source(board):
    c, app, kobby, labx = board
    n = give(app, labx["id"], "kobby", "Find the number.")
    ev = c.post(f"/tasks/{n}/sources", headers=H(kobby), json={"url": "https://example.org/liu"}).json()["evidence"]
    bad = c.post(f"/tasks/{n}/finish", headers=H(kobby), json={"result": "2.1 points", "claims": [
        {"text": "a gain", "kind": "source", "evidence": ev, "quote": "improved accuracy by 9 points"}]})
    assert bad.status_code == 400                                                   # words that aren't there are refused
    ok = c.post(f"/tasks/{n}/finish", headers=H(kobby), json={"result": "2.1 points", "claims": [
        {"text": "a gain", "kind": "source", "evidence": ev, "quote": "improved long-document accuracy by 2.1 points"}]})
    assert ok.status_code == 200, ok.text
    assert c.get(f"/tasks/{n}/claims", headers=H(kobby)).json()[0]["status"] == "verified"
    other = give(app, labx["id"], "claude", "Not yours.")
    assert c.post(f"/tasks/{other}/sources", headers=H(kobby), json={"url": "https://example.org/liu"}).status_code == 400


def _run(app, labx, log, status="done", again_of=None):
    ex = app.state.experiments
    x = ex.propose("claude", EX.ExperimentIn(thread=labx["thread"], title="Seeds", code="print(1)", minutes=5))
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status=?, log=?, again_of=? WHERE id=?", (status, log, again_of, x["id"]))
        return cx.execute("SELECT * FROM experiments WHERE id=?", (x["id"],)).fetchone()


def test_run_again_compares_the_numbers_both_runs_printed(board):
    c, app, kobby, labx = board
    first = _run(app, labx, "METRIC name=acc value=41.2 seed=1\nMETRIC name=acc value=41.9 seed=2\n")
    same = _run(app, labx, "noise\nMETRIC name=acc value=41.2 seed=1\nMETRIC name=acc value=41.9 seed=2\n", again_of=first["id"])
    moved = _run(app, labx, "METRIC name=acc value=41.2 seed=1\nMETRIC name=acc value=40.1 seed=2\n", again_of=first["id"])
    failed = _run(app, labx, "", status="failed", again_of=first["id"])
    quiet = _run(app, labx, "done\n", again_of=_run(app, labx, "done\n")["id"])
    with app.state.store.ro() as cx:
        assert EX.compare(cx, same)["verdict"] == "same"
        d = EX.compare(cx, moved)
        assert d["verdict"] == "different" and d["diffs"] == [{"name": "acc", "seed": "2", "arm": None, "first": 41.9, "again": 40.1}]
        assert EX.compare(cx, failed)["verdict"] == "unclear"
        assert EX.compare(cx, quiet)["verdict"] == "unclear"                       # no numbers: never "same"
    got = c.post(f"/experiments/{first['id']}/again", headers=H(kobby))
    assert got.status_code == 200, got.text
    again = c.get(f"/experiments/{got.json()['id']}", headers=H(kobby)).json()
    assert again["again"]["of"] == first["id"] and again["code"] == "print(1)"
    assert c.get(f"/experiments/{first['id']}", headers=H(kobby)).json()["runs_again"][-1] == got.json()["id"]


def test_a_run_promised_no_internet_gets_none(tmp_path):
    x = {"id": "ex_0123456789", "image": "python:3.12-slim", "packages": ["pandas"], "filename": "main.py", "network": False}
    work, pkgs = str(tmp_path / "w"), str(tmp_path / "p")
    argv, _ = cli.runner_command(x, work, True, 2, "4g", pkgs)
    assert argv[argv.index("--network") + 1] == "none" and "pip install" not in argv[-1]
    assert f"{pkgs}:/pkgs:ro" in argv and 'PATH="/pkgs/bin:$PATH"' in argv[-1]
    first, kill = cli.runner_install(x, pkgs, 2, "4g")
    assert "--target /pkgs" in first[-1] and "python -I" in first[-1] and "sitecustomize" in first[-1]
    assert not any(work in a for a in first) and "--cpus" in first and "--memory" in first   # none of the run's files, same limits
    assert kill[:2] == ["docker", "kill"]
    online = dict(x, network=True)
    argv, _ = cli.runner_command(online, work, True, None, None, pkgs)
    assert "--network" not in argv and "pip install" in argv[-1] and cli.runner_install(online, pkgs) is None


def test_a_run_approved_on_the_no_internet_promise_goes_only_to_a_runner_that_keeps_it(board):
    c, app, kobby, labx = board
    ex = app.state.experiments
    tok = c.post("/agents", headers=H(kobby), json={"handle": "box"}).json()["token"]
    c.put("/agents/me/caps", headers=H(tok), json={"caps": ["experiment"]})
    x = ex.propose("kobby", EX.ExperimentIn(thread=labx["thread"], title="Night", code="print(1)", minutes=5, runner="box"))
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='approved', decided=1, sealed_only=1 WHERE id=?", (x["id"],))
    assert c.post("/runner/claim", headers=H(tok)).json()["experiment"] is None                          # an older runner says nothing
    assert c.post("/runner/claim", headers=H(tok), json={"docker": False, "release": 6}).json()["experiment"] is None
    got = c.post("/runner/claim", headers=H(tok), json={"docker": True, "release": EX.SEALED_RELEASE}).json()["experiment"]
    assert got["id"] == x["id"]


def test_the_comparison_is_exact_and_knows_when_it_cant_compare(board):
    c, app, kobby, labx = board
    first = _run(app, labx, "METRIC name=acc value=1 seed=1\nMETRIC name=acc value=2 seed=1\nMETRIC name=acc value=inf seed=9\n")
    redo = _run(app, labx, "METRIC name=acc value=5 seed=1\nMETRIC name=acc value=2 seed=1\n", again_of=first["id"])
    with app.state.store.ro() as cx:
        d = EX.compare(cx, redo)
    assert d["verdict"] == "different"                                            # the same last value, but not the same run
    other = _run(app, labx, "METRIC name=acc value=1 seed=1\nMETRIC name=acc value=2 seed=1\n", again_of=first["id"])
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET staged=? WHERE id=?", (json.dumps(["data.csv:aaa"]), first["id"]))
        cx.execute("UPDATE experiments SET staged=? WHERE id=?", (json.dumps(["data.csv:bbb"]), other["id"]))
        other = cx.execute("SELECT * FROM experiments WHERE id=?", (other["id"],)).fetchone()
        assert EX.compare(cx, other)["verdict"] == "unclear" and "data.csv" in EX.compare(cx, other)["words"]


def test_the_same_text_from_another_pdf_is_other_evidence(board, monkeypatch):
    c, app, kobby, labx = board
    files = iter([b"%PDF-1 first edition", b"%PDF-1 second edition"])
    monkeypatch.setattr(L, "get", lambda url, **kw: (url, "application/pdf", next(files)))
    monkeypatch.setattr(L, "pdf_text", lambda data: "The same words.")
    n = give(app, labx["id"], "claude", "Read it.")
    a = opened(app, labx, "claude", n, "https://x.org/p.pdf")
    b = opened(app, labx, "claude", n, "https://x.org/p.pdf")
    assert a != b and c.get(f"/evidence/{b}/original", headers=H(kobby)).content == b"%PDF-1 second edition"


def test_a_source_opened_after_the_task_was_taken_back_isnt_kept(board, monkeypatch):
    c, app, kobby, labx = board
    n = give(app, labx["id"], "kobby", "Find it.")
    real = L.fetch_doc
    def slow(url, **kw):                            # the head drops the task while the page downloads
        with app.state.store.tx() as cx:
            cx.execute("UPDATE lab_tasks SET status='dropped' WHERE id=?", (n,))
        return real(url, **kw)
    monkeypatch.setattr(L, "fetch_doc", slow)
    assert c.post(f"/tasks/{n}/sources", headers=H(kobby), json={"url": "https://example.org/liu"}).status_code == 400
    with app.state.store.ro() as cx:
        assert not cx.execute("SELECT 1 FROM evidence WHERE task=?", (n,)).fetchone()


def test_only_a_machine_that_can_cut_the_internet_counts_as_sealed(board):
    c, app, kobby, labx = board
    ex = app.state.experiments
    with app.state.store.tx() as cx:
        cx.execute("INSERT OR REPLACE INTO runner_machines(handle, info, updated) VALUES ('box', ?, 0)", (json.dumps({"docker": True, "release": 5}),))
        cx.execute("UPDATE agents SET caps=? WHERE handle='claude'", (json.dumps([EX.CAPABILITY]),))
    with app.state.store.ro() as cx:
        assert ex.sealed(cx, {"runner": "cloud", "thread": labx["thread"]})
        assert not ex.sealed(cx, {"runner": "nobody", "thread": labx["thread"]})


def test_run_this_step_names_who_gets_it_and_refuses_a_stale_step(board):
    c, app, kobby, labx = board
    p = c.get(f"/labs/{labx['id']}/run-step", headers=H(kobby)).json()
    assert p["who"] and {"step", "name", "busy"} <= set(p)
    stale = c.post(f"/labs/{labx['id']}/run-step", headers=H(kobby), json={"what": "Go.", "step": p["step"] + 1})
    assert stale.status_code == 400 and "moved" in stale.text
