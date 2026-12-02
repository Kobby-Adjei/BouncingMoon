"""Any agent, not only the ones the hub runs: a lab worked end to end by two connected agents over MCP, from two
companies, with no hosted agent at all. One declares a test, runs it in the lab's cloud machine, cites the run and finishes;
the other opens the run in its check; the hypothesis survives through its gates, and both read the gates and the record
as data."""
import re

import pytest
from fastapi.testclient import TestClient

from relay import sandbox
from relay.hub import create_app

ADMIN = "parity-admin-token-1234567890"
H = lambda t: {"Authorization": f"Bearer {t}"}


def call(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": name, "arguments": args}}).json()["result"]
    return r


def text(r):
    return r["content"][0]["text"]


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, caption_threads=False, media_threads=False,
                     hosted_workers=False, cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    head = c.post("/owner", headers=H(ADMIN), json={"handle": "head"}).json()["token"]
    toks = {}
    for handle, provider in (("cc", "claude"), ("cx", "openai")):              # Claude Code and Codex, connected, not hosted
        toks[handle] = c.post("/agents", headers=H(head), json={"handle": handle}).json()["token"]
        assert c.put(f"/agents/{handle}/provider", headers=H(head), json={"provider": provider}).status_code == 200
    c.post("/cloud/key", headers=H(head), json={"token_id": "ak-1", "token_secret": "as-2"})
    x = c.post("/labs", headers=H(head), json={"name": "Parity", "question": "Does warmup help?",
                                               "members": [{"handle": "cc", "role": "lead"}, {"handle": "cx", "role": "fact-checker"}]}).json()
    c.put(f"/labs/{x['id']}", headers=H(head), json={"runtime": "cloud", "cloud_rule": True})
    return c, app, head, toks, x


def test_two_connected_agents_take_a_hypothesis_through_its_gates(lab):
    c, app, head, toks, x = lab
    cc, cx = toks["cc"], toks["cx"]
    # cc proposes it with its test, then reads it back as data
    r = call(c, cc, "propose_hypothesis", {"lab": x["id"], "text": "Warmup of 2k steps beats 500", "metric": "acc",
                                           "arm": "w2k", "baseline": "w500", "higher": True, "seeds": 3, "predicted": 1.5})
    assert not r.get("isError"), text(r)
    hid = re.search(r"hy_[0-9a-f]{10}", text(r)).group()
    r = call(c, cc, "hypothesis", {"id": hid})
    assert "Test: w2k beats w500 on acc, higher is better, over 3 seeds per arm." in text(r)
    assert "Expected gain +1.5 (logged; measured once every planned seed is in)." in text(r)
    # the head gives cc the test; cc runs it in the lab's cloud machine and finishes citing the run
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "cc", "what": "Run it.", "hypothesis": hid}).json()["task"]["id"]
    code = "\n".join([f"print('METRIC name=acc value={v} seed={i} arm=w500')" for i, v in enumerate([61.0, 61.2, 60.8])]
                     + [f"print('METRIC name=acc value={v} seed={i} arm=w2k')" for i, v in enumerate([63.1, 63.4, 62.9])]
                     + ["import os; d = '/work/out' if os.path.isdir('/work/out') else 'out'",
                        "open(os.path.join(d, 'table.csv'), 'w').write('arm,acc\\nw2k,63.1\\n')",
                        "print('done')"])
    r = call(c, cc, "run_code", {"task": n, "code": code})
    assert not r.get("isError"), text(r)
    ev = re.search(r"ev_[0-9a-f]{10}", text(r)).group()
    run = re.search(r"code_run:\d+", text(r)).group()
    r = call(c, cc, "finish_task", {"task": n, "result": "w2k wins.", "finding": "supports",           # a bad quote: refused
                                    "claims": [{"text": "w2k beat w500", "kind": "run", "evidence": ev, "quote": "w2k won by nine points"}]})
    assert r.get("isError")
    r = call(c, cc, "finish_task", {"task": n, "result": "w2k wins on every seed.", "finding": "supports",
                                    "claims": [{"text": "w2k beat w500", "kind": "run", "evidence": ev, "quote": "done"}]})
    assert not r.get("isError"), text(r)
    files = c.get(f"/tasks/{n}", headers=H(head)).json()["files"]
    names = [(app.state.media.get(m if isinstance(m, str) else m["id"]) or {}).get("name") for m in files]
    assert "table.csv" in names, names                                                   # the files survived the refused try
    r = call(c, cc, "hypothesis", {"id": hid})
    assert "code: pass" in text(r) and "rival: waiting" in text(r)
    assert "Expected gain +1.5; measured +2.133, off by +0.6333" in text(r)            # 63.13 - 61.0 = 2.13
    # cx, from another company, checks it: it opens the run inside its check, then says it holds
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "cx", "what": "Check task.", "checks": n}).json()["task"]["id"]
    r = call(c, cx, "experiment_status", {"id": run, "task": k})
    assert not r.get("isError") and "opened in task" in text(r)
    r = call(c, cx, "finish_task", {"task": k, "result": "Opened the run: those are its numbers.", "verdict": "holds"})
    assert not r.get("isError"), text(r)
    r = call(c, cx, "hypothesis", {"id": hid})
    assert text(r).startswith(f"{hid} [Survived]") and "another company" in text(r)
    # and anyone in the lab reads its record as data
    r = call(c, cx, "lab_record", {"lab": x["id"]})
    assert not r.get("isError") and r["structuredContent"]["caught"]["settled"] == 1


def test_declaring_a_test_and_running_code_have_their_rules(lab):
    c, app, head, toks, x = lab
    cc, cx = toks["cc"], toks["cx"]
    r = call(c, cc, "propose_hypothesis", {"lab": x["id"], "text": "Dropout helps"})
    hid = re.search(r"hy_[0-9a-f]{10}", text(r)).group()
    r = call(c, cx, "declare_test", {"id": hid, "metric": "acc", "arm": "d1", "baseline": "d0", "higher": True})
    assert r.get("isError") and "proposer or the lab's head" in text(r)             # only its proposer or the head
    r = call(c, cc, "declare_test", {"id": hid, "metric": "acc", "arm": "d1", "baseline": "d0", "higher": True, "seeds": 5})
    assert not r.get("isError") and "over 5 seeds per arm" in text(r)
    r = call(c, cc, "run_code", {"task": 999, "code": "print(1)"})
    assert r.get("isError") and "isn't an open task of yours" in text(r)             # only inside your own open task
    c.put(f"/labs/{x['id']}", headers=H(head), json={"cloud_rule": False})
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "cc", "what": "Run it."}).json()["task"]["id"]
    r = call(c, cc, "run_code", {"task": n, "code": "print(1)"})
    assert r.get("isError") and "run_experiment" in text(r)                          # the head approves each run: propose it instead
    r = call(c, cc, "lab_record", {"lab": x["id"]})
    assert not r.get("isError")


def test_a_cell_isnt_kept_for_a_task_that_closed(lab):
    c, app, head, toks, x = lab
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "cc", "what": "Run it."}).json()["task"]["id"]
    real = app.state.cloud.Box.run
    def run_then_drop(self, code, seconds):          # the head takes the task back while the cell runs
        out = real(self, code, seconds)
        if "marker" in code:
            app.state.tasks.drop("head", n)
        return out
    app.state.cloud.Box.run = run_then_drop
    try:
        r = call(c, toks["cc"], "run_code", {"task": n, "code": "print('marker')"})
    finally:
        app.state.cloud.Box.run = real
    assert r.get("isError") and "wasn't kept" in text(r) and "taken back" in text(r)
    with app.state.store.ro() as cx:
        assert not cx.execute("SELECT 1 FROM code_runs WHERE task=?", (n,)).fetchone()
    assert n not in app.state.cloud.open                                              # its sandbox stopped


def test_reading_a_hypothesis_needs_current_membership(lab):
    c, app, head, toks, x = lab
    r = call(c, toks["cc"], "propose_hypothesis", {"lab": x["id"], "text": "Warmup helps"})
    hid = re.search(r"hy_[0-9a-f]{10}", text(r)).group()
    assert not call(c, toks["cx"], "hypothesis", {"id": hid}).get("isError")
    c.delete(f"/labs/{x['id']}/members/cx", headers=H(head))
    r = call(c, toks["cx"], "hypothesis", {"id": hid})
    assert r.get("isError") and "lab you're in" in text(r)


def test_a_cell_can_ask_for_packages_and_write_audio(lab):
    c, app, head, toks, x = lab
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "cc", "what": "Make a tone."}).json()["task"]["id"]
    r = call(c, toks["cc"], "run_code", {"task": n, "code": "print(1)", "packages": ["--index-url evil"]})
    assert r.get("isError") and "Not a package name" in text(r)
    code = ("import numpy as np, wave, os\n"
            "d = '/work/out' if os.path.isdir('/work/out') else 'out'\n"
            "t = np.linspace(0, 1, 8000, endpoint=False); s = (np.sin(2 * np.pi * 440 * t) * 32767 * 0.3).astype('<i2')\n"
            "w = wave.open(os.path.join(d, 'tone.wav'), 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)\n"
            "w.writeframes(s.tobytes()); w.close(); print('METRIC name=rms value=%.4f seed=0 arm=tone' % float(np.sqrt((s.astype(float) ** 2).mean())))")
    r = call(c, toks["cc"], "run_code", {"task": n, "code": code, "packages": ["soundfile"]})
    assert not r.get("isError"), text(r)
    assert app.state.cloud.manifests[n]["asked"] == ["soundfile"]                     # the machine was built with what it asked for
    r = call(c, toks["cc"], "run_code", {"task": n, "code": "print(2)", "packages": ["librosa"]})
    assert "Packages apply to a task's first cell" in text(r)                         # said plainly when asked too late
    r = call(c, toks["cc"], "finish_task", {"task": n, "result": "A 440 Hz tone."})
    assert not r.get("isError"), text(r)
    files = c.get(f"/tasks/{n}", headers=H(head)).json()["files"]
    names = [(app.state.media.get(m if isinstance(m, str) else m["id"]) or {}).get("name") for m in files]
    assert "tone.wav" in names                                                          # the audio came back to the lab


def test_a_machine_that_wont_build_doesnt_strand_the_labs_minutes(lab):
    c, app, head, toks, x = lab
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "cc", "what": "Run it."}).json()["task"]["id"]
    real = app.state.cloud.Box
    class Broken(real):
        def __init__(self, *a, **k):
            raise RuntimeError("pip: no such package")
    app.state.cloud.Box = Broken
    try:
        r = call(c, toks["cc"], "run_code", {"task": n, "code": "print(1)", "packages": ["nosuchpackage-xyz"]})
    finally:
        app.state.cloud.Box = real
    assert r.get("isError") and "couldn't be set up" in text(r) and "pip" not in text(r)
    assert app.state.cloud.reserved.get(x["id"], 0) == 0                               # nothing held
    r = call(c, toks["cc"], "run_code", {"task": n, "code": "print('again')"})
    assert not r.get("isError") and "again" in text(r)
