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
                                           "arm": "w2k", "baseline": "w500", "higher": True, "seeds": 3})
    assert not r.get("isError"), text(r)
    hid = re.search(r"hy_[0-9a-f]{10}", text(r)).group()
    r = call(c, cc, "hypothesis", {"id": hid})
    assert "Test: w2k beats w500 on acc, higher is better, over 3 seeds per arm." in text(r)
    # the head gives cc the test; cc runs it in the lab's cloud machine and finishes citing the run
    n = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "cc", "what": "Run it.", "hypothesis": hid}).json()["task"]["id"]
    code = "\n".join([f"print('METRIC name=acc value={v} seed={i} arm=w500')" for i, v in enumerate([61.0, 61.2, 60.8])]
                     + [f"print('METRIC name=acc value={v} seed={i} arm=w2k')" for i, v in enumerate([63.1, 63.4, 62.9])]
                     + ["open('/work/out/table.csv', 'w').write('arm,acc\\nw2k,63.1\\n') if __import__('os').path.isdir('/work/out') else None",
                        "print('done')"])
    r = call(c, cc, "run_code", {"task": n, "code": code})
    assert not r.get("isError"), text(r)
    ev = re.search(r"ev_[0-9a-f]{10}", text(r)).group()
    run = re.search(r"code_run:\d+", text(r)).group()
    r = call(c, cc, "finish_task", {"task": n, "result": "w2k wins on every seed.", "finding": "supports",
                                    "claims": [{"text": "w2k beat w500", "kind": "run", "evidence": ev, "quote": "done"}]})
    assert not r.get("isError"), text(r)
    r = call(c, cc, "hypothesis", {"id": hid})
    assert "code: pass" in text(r) and "rival: waiting" in text(r)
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
