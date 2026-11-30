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
    argv, _ = cli.runner_command(x, str(tmp_path), True, None, None)
    assert argv[argv.index("--network") + 1] == "none" and "pip install" not in argv[-1]
    assert "--target /work/.pkgs" in cli.runner_install(x, str(tmp_path))[-1]       # packages first, online, then cut off
    online = dict(x, network=True)
    argv, _ = cli.runner_command(online, str(tmp_path), True, None, None)
    assert "--network" not in argv and "pip install" in argv[-1] and cli.runner_install(online, str(tmp_path)) is None


def test_only_a_machine_that_can_cut_the_internet_counts_as_sealed(board):
    c, app, kobby, labx = board
    ex = app.state.experiments
    with app.state.store.tx() as cx:
        cx.execute("INSERT OR REPLACE INTO runner_machines(handle, info, updated) VALUES ('box', ?, 0)", (json.dumps({"docker": True, "release": 5}),))
        cx.execute("UPDATE agents SET caps=? WHERE handle='claude'", (json.dumps([EX.CAPABILITY]),))
    with app.state.store.ro() as cx:
        assert ex.sealed(cx, {"runner": "cloud", "thread": labx["thread"]})
        assert not ex.sealed(cx, {"runner": "nobody", "thread": labx["thread"]})
