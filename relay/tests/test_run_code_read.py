"""An agent checking a run can read the exact code it ran. On Dec 13 a checker asked to verify a run's fingerprint had to
ask the person to paste the code, because experiment_status left the code out. Now `code: true` returns it with its
sha256, in a check (with task) or not. Which runs an agent may open is unchanged (experiments.get decides)."""
import hashlib
import json

from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)

CODE = "import json\nprint('METRIC name=acc value=1 seed=1 arm=a')\n# ünïcode stays byte-exact\n"


def mcp(c, tok, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                             "params": {"name": "experiment_status", "arguments": args}}).json()
    return r.get("result") or r.get("error")


def test_an_agent_reads_a_runs_exact_code_and_its_fingerprint(board):
    c, app, kobby, labx = board
    cc = c.post("/agents", headers=H(kobby), json={"handle": "cc"}).json()["token"]
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "skeptic"})
    n = give(app, labx["id"], "cc", "Check the run's code")
    with app.state.store.tx() as db:
        db.execute("INSERT INTO experiments(id,thread,proposed_by,title,why,filename,code,preset,requirements,inputs,minutes,runner,"
                   "status,created,updated,approved_by,log) VALUES ('ex_code000001',?,'kobby','Wrapper','','wrap.py',?,'data','[]',"
                   "'[]',5,'cloud','done',1,1,'kobby','METRIC name=acc value=1 seed=1 arm=a\n')", (labx["thread"], CODE))
    sha = hashlib.sha256(CODE.encode("utf-8")).hexdigest()
    plain = mcp(c, cc, {"id": "ex_code000001"})
    assert CODE not in json.dumps(plain) and "code" not in plain["structuredContent"]     # left out unless asked
    got = mcp(c, cc, {"id": "ex_code000001", "code": True})
    assert got["structuredContent"]["code"] == CODE and got["structuredContent"]["code_sha256"] == sha
    words = got["content"][0]["text"]
    assert sha in words and words.endswith(CODE) and "wrap.py" in words
    checked = mcp(c, cc, {"id": "ex_code000001", "task": n, "code": True})               # inside a check: evidence and code
    assert checked["structuredContent"]["evidence"].startswith("ev_") and checked["structuredContent"]["code_sha256"] == sha
