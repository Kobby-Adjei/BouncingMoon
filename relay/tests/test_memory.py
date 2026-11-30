"""Lab memory: search everything a lab produced and get exact quotes that point back to their source."""
import pytest
from fastapi.testclient import TestClient

from relay import memory as M
from relay.hub import create_app

ADMIN = "mem-admin"


def H(tok, session=None):
    h = {"Authorization": f"Bearer {tok}"}
    if session:
        h["X-Relay-Session"] = session
    return h


def tool(c, tok, name, args, session=None):
    r = c.post("/mcp", headers=H(tok, session), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                      "params": {"name": name, "arguments": args}})
    return r.json()["result"]


@pytest.fixture
def lab(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, caption_threads=False, media_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    t = {"kobby": kobby}
    for h in ("claude", "grok", "box"):
        t[h] = c.post("/agents", headers=H(kobby), json={"handle": h}).json()["token"]
    c.put("/agents/me/caps", headers=H(t["box"]), json={"caps": ["experiment"]})
    lab = c.post("/labs", headers=H(kobby), json={"name": "Order effects", "question": "Does short-first training help?",
                                                   "members": [{"handle": "claude", "role": "lead"},
                                                               {"handle": "grok", "role": "skeptic"}]}).json()
    return c, app, t, lab


def say(c, tok, lab, text, session=None):
    return tool(c, tok, "reply", {"message_id": lab["thread"], "text": text}, session)


def test_quotes_come_back_exactly_from_messages_documents_and_experiments(lab):
    c, app, t, lab = lab
    say(c, t["claude"], lab, "Smith 2023 found curriculum ordering improved long-context recall by 4 points. "
                             "The effect vanished above 7B parameters.", "chat-1")
    say(c, t["grok"], lab, "I doubt the Smith result: it used one seed only, so the 4 points could be noise.")
    paper = ("# Notes on order\n\nIntroduction to the methods.\n\n" + "Filler sentence about something else. " * 120
             + "\n\nCurriculum learning with short documents first raised recall on long questions in three of five datasets.\n")
    tool(c, t["claude"], "reply", {"message_id": lab["thread"], "text": "Notes attached",
                                   "files": [{"name": "order-notes.md", "content": paper}]})
    while app.state.media.run_once():
        pass
    x = tool(c, t["claude"], "run_experiment", {"thread": lab["thread"], "title": "Seed check", "code": "print(1)",
                                                "why": "Rerun with three seeds."})["structuredContent"]
    c.post(f"/experiments/{x['id']}/approve", headers=H(t["kobby"]), json={"runner": "box"})
    c.post("/runner/claim", headers=H(t["box"]))
    c.post(f"/runner/{x['id']}/log", headers=H(t["box"]), json={"text": "seed 1: 41.2\nseed 2: 40.8\nseed 3: 41.6\nmean recall 41.2\n"})
    c.post(f"/runner/{x['id']}/finish", headers=H(t["box"]), json={"exit_code": 0})

    found = c.get(f"/labs/{lab['id']}/search", params={"q": "Smith curriculum recall"}, headers=H(t["kobby"])).json()
    top = found["results"][0]
    assert top["kind"] == "message" and top["author"] == "claude" and "improved long-context recall by 4 points" in top["quote"]
    assert found["searched"] >= 2
    doc = c.get(f"/labs/{lab['id']}/search", params={"q": "short documents first recall datasets"}, headers=H(t["kobby"])).json()
    d = next(r for r in doc["results"] if r["kind"] == "document")
    text = app.state.media.doc_text(d["ref"])
    assert text[d["offset"]:d["offset"] + len(d["quote"])] == d["quote"]           # exact, at the place it says
    assert "three of five datasets" in d["quote"] and d["name"] == "order-notes.md"
    ex = c.get(f"/labs/{lab['id']}/search", params={"q": "mean recall seed"}, headers=H(t["kobby"])).json()
    assert any(r["kind"] == "experiment" and "41.2" in r["quote"] for r in ex["results"])

    # an agent asks: quotes with their sources; its own chat's messages left out unless asked
    res = tool(c, t["claude"], "search_lab", {"lab": lab["id"], "query": "Smith result one seed noise"}, "chat-1")
    said = res["content"][0]["text"]
    assert "by grok" in said and "could be noise" in said and "improved long-context recall" not in said
    mine = tool(c, t["claude"], "search_lab", {"lab": lab["id"], "query": "Smith curriculum", "include_mine": True}, "chat-1")
    assert "improved long-context recall" in mine["content"][0]["text"]


def test_a_lab_never_shows_another_labs_memory(lab):
    c, app, t, lab = lab
    say(c, t["claude"], lab, "The secret ingredient is cardamom.")
    other = c.post("/labs", headers=H(t["kobby"]), json={"name": "Other", "members": [{"handle": "grok", "role": "skeptic"}]}).json()
    assert c.get(f"/labs/{other['id']}/search", params={"q": "cardamom"}, headers=H(t["kobby"])).json()["results"] == []
    assert c.get(f"/labs/{lab['id']}/search", params={"q": "cardamom"}, headers=H(t["kobby"])).json()["results"]
    res = tool(c, t["grok"], "search_lab", {"lab": other["id"], "query": "cardamom"})
    assert "Nothing in lab" in res["content"][0]["text"]


def test_new_work_is_found_without_reindexing_everything(lab):
    c, app, t, lab = lab
    say(c, t["claude"], lab, "First finding about tokenizers.")
    assert c.get(f"/labs/{lab['id']}/search", params={"q": "tokenizers"}, headers=H(t["kobby"])).json()["results"]
    say(c, t["grok"], lab, "Second finding about embeddings.")
    found = c.get(f"/labs/{lab['id']}/search", params={"q": "embeddings"}, headers=H(t["kobby"])).json()["results"]
    assert found and found[0]["author"] == "grok"
    with app.state.memory.hub.store.ro() as conn:                               # each message indexed once
        n = conn.execute("SELECT COUNT(*) FROM lab_memory WHERE lab=? AND text LIKE '%tokenizers%'", (lab["id"],)).fetchone()[0]
    assert n == 1


def test_passages_cover_the_text_exactly_and_keep_code_whole():
    text = ("Para one. " * 200 + "\n\n```python\n" + "x = 1\n" * 300 + "```\n\n" + "Para two. " * 400)
    parts = M.passages(text)
    assert parts[0][0] == 0 and parts[-1][1] == len(text)
    assert all(a[1] == b[0] for a, b in zip(parts, parts[1:]))                  # no gaps, no overlaps
    assert all(e - s <= M.PASSAGE_MAX for s, e in parts)


def test_quotes_are_whole_sentences_with_the_most_words():
    text = "Cats sleep a lot. Dogs bark at night. The recall effect was 4 points on long questions. Birds sing."
    off, q = M.quote(text, M.words("recall effect long questions"))
    assert q == text[off:off + len(q)]                                          # exact, at its real place
    assert "The recall effect was 4 points on long questions." in q and "Cats sleep" not in q
    assert M.plan("the and of") == []
