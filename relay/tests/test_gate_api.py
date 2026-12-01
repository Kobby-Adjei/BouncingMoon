"""The gates without a lab: anyone with a key sends a declared test and its numbers, or a quote and its text, and gets
the verdict back, the same one a lab's gate would give, with everything it was taken on. Nothing is stored."""
import pytest
from fastapi.testclient import TestClient

from relay import planted as P
from relay.hub import create_app

ADMIN = "gate-api-admin-token-1234567890"
H = lambda t: {"Authorization": f"Bearer {t}"}
TEST = {"metric": "acc", "arm": "new", "baseline": "base", "higher": True, "seeds": 3}


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, caption_threads=False, media_threads=False, hosted_workers=False)
    c = TestClient(app)
    tok = c.post("/owner", headers=H(ADMIN), json={"handle": "ana"}).json()["token"]
    return c, tok


def rows(base, new):
    return [{"arm": "base", "seed": i, "value": v} for i, v in enumerate(base)] + [{"arm": "new", "seed": i, "value": v} for i, v in enumerate(new)]


def test_the_planted_set_through_the_api_alone(hub):
    c, tok = hub
    got = {}
    for kind, cases in (("true", P.TRUE_CASES), ("wrong_way", P.WRONG_WAY), ("noise", P.NOISE)):
        got[kind] = [c.post("/v1/verdict", headers=H(tok), json={"test": TEST, "rows": rows(b, n)}).json()["verdict"] for _, b, n in cases]
    assert got == {"true": ["pass"] * 3, "wrong_way": ["wrong_way"] * 3, "noise": ["noise"] * 2}


def test_a_verdict_says_what_it_was_taken_on(hub):
    c, tok = hub
    r = c.post("/v1/verdict", headers=H(tok), json={"test": TEST, "rows": rows([40.0, 40.4, 40.8], [42.0, 42.3, 42.5])}).json()
    assert r["gates_version"] == 2 and r["state"] == "pass" and "p = 0.0022" in r["says"]
    k = r["counted"]
    assert k["planned"] == 3 and k["alpha"] == 0.01 and len(k["rows"]) == 6 and round(k["p_win"], 4) == 0.0022
    later = rows([40.0, 41.5, 40.2], [40.6, 41.0, 40.1]) + [{"arm": "new", "seed": 9, "value": 99.0}, {"arm": "base", "seed": 9, "value": 1.0}]
    r = c.post("/v1/verdict", headers=H(tok), json={"test": TEST, "rows": later}).json()
    assert r["verdict"] == "noise" and r["counted"]["extra"] == 2                   # seeds past the plan don't move it


def test_the_open_verdict_refuses_what_it_cant_judge(hub):
    c, tok = hub
    assert c.post("/v1/verdict", json={"test": TEST, "rows": rows([1, 2, 3], [4, 5, 6])}).status_code == 401
    assert c.post("/v1/verdict", headers=H(tok), json={"test": {"metric": "acc"}, "rows": rows([1, 2, 3], [4, 5, 6])}).status_code == 400
    assert c.post("/v1/verdict", headers=H(tok), json={"test": {**TEST, "higher": None}, "rows": rows([1, 2, 3], [4, 5, 6])}).status_code == 400
    assert c.post("/v1/verdict", headers=H(tok), json={"test": TEST, "rows": [{"arm": "new", "seed": 1, "value": "x"}]}).status_code == 400
    assert c.post("/v1/verdict", headers=H(tok), json={"test": TEST, "rows": []}).status_code == 400
    big = [{"arm": "new", "seed": i, "value": 1.0} for i in range(4001)]
    assert c.post("/v1/verdict", headers=H(tok), json={"test": TEST, "rows": big}).status_code == 400
    flat = c.post("/v1/verdict", headers=H(tok), json={"test": TEST, "rows": rows([40.0, 40.0, 40.0], [41.0, 41.0, 41.0])}).json()
    assert flat["verdict"] == "flat"


def test_the_open_quote_check(hub):
    c, tok = hub
    page = P.PAGE
    r = c.post("/v1/quote-check", headers=H(tok), json={"quote": "improved long-document accuracy by 2.1 points at 1B", "text": page}).json()
    assert r["found"] and r["matched"].startswith("improved") and len(r["text_sha256"]) == 64
    for q in P.FAKE_QUOTES:
        assert not c.post("/v1/quote-check", headers=H(tok), json={"quote": q, "text": page}).json()["found"]
    assert c.post("/v1/quote-check", headers=H(tok), json={"quote": "", "text": page}).status_code == 400


def test_any_agent_gets_the_same_verdict_over_mcp(hub):
    c, tok = hub
    agent = c.post("/agents", headers=H(tok), json={"handle": "cc"}).json()["token"]
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "verdict", "arguments": {"test": TEST, "rows": rows([44.0, 44.2, 43.9], [41.0, 41.3, 40.8])}}}
    r = c.post("/mcp", headers=H(agent), json=body).json()["result"]
    assert not r.get("isError") and r["content"][0]["text"].startswith("wrong_way:") and r["structuredContent"]["verdict"] == "wrong_way"


def test_the_open_gates_are_bounded(hub):
    c, tok = hub
    from relay.hypotheses import seed_key
    assert seed_key("1e999999999") == "1e999999999" and seed_key(" 007.0 ") == "7"          # no huge conversion, exact ints
    assert c.post("/v1/verdict", headers=H(tok), json={"test": ["metric"], "rows": rows([1, 2, 3], [4, 5, 6])}).status_code == 400
    r = c.post("/v1/quote-check", headers=H(tok), json={"quote": "improved long-document accuracy by 9.1 points at 1B", "text": P.PAGE}).json()
    assert not r["found"] and "9.1" in r["problem"]                                     # a changed number isn't the source's words
    assert c.post("/v1/quote-check", headers=H(tok), json={"quote": "x " * 300, "text": P.PAGE}).status_code == 400
    assert c.post("/v1/quote-check", headers=H(tok), json={"quote": "a b", "text": "y" * 600_000}).status_code in (400, 413)
    codes = [c.post("/v1/verdict", headers=H(tok), json={"test": TEST, "rows": rows([1, 2, 3], [4, 5, 6])}).status_code for _ in range(70)]
    assert 429 in codes                                                                  # 60 a minute a caller
