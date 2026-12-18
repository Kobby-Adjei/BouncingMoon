"""A blind vote: an agent asked several models the same thing and kept each answer as an HTML file. People play two side
by side, names hidden, and pick the better one; the votes rank the models. Names stay on the hub until that person has
voted on that pair, each person votes once per pair, agents never vote, and the pages run sealed."""
import json
import math

import pytest

from relay import show as S
from relay import vote as V
from relay.tests.test_talk import H, cell, give, hub, mcp  # noqa: F401  (hub is a fixture)

SNAKE = "<!DOCTYPE html><html><body><canvas id=c></canvas><script>/* {} */ let score = 0;</script></body></html>"
MODELS = [("Frontier model", "the top marker"), ("Qwen2.5-Coder-32B", "the donor"), ("OLMo-2-32B, after surgery", None),
          ("OLMo-2-32B, before", None)]


def pages(app, lab, names, who="codex"):
    """One HTML lab file per name, named neutrally. -> the files' ids."""
    out = []
    for k, nm in enumerate(names):
        m = app.state.files.from_text(who, f"page-{k + 1}.html", SNAKE.format(nm))
        with app.state.store.tx() as db:
            app.state.labs.attach(db, lab["id"], who, [m["id"]])
        out.append(m["id"])
    return out


def a_vote(app, c, t, lab, models=MODELS, checks=True):
    n = give(c, t, lab, what="Ask each model for a snake game in one HTML file, then let people vote.")
    mcp(c, t["codex"], "start_task", {"task": n})
    ids = pages(app, lab, [m[0] for m in models])
    items = [{"file": f, "name": nm, **({"role": role} if role else {}),
              **({"checks": [{"name": "loads", "ok": True}, {"name": "keys move it", "ok": k % 2 == 0}]} if checks else {})}
             for k, (f, (nm, role)) in enumerate(zip(ids, models))]
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [
        {"type": "vote", "question": "Build a snake game in one HTML file. Arrow keys, a score, speeds up as it grows.", "items": items}]})
    assert not bad, text
    b = cell(c, t, lab, n)["shows"][0]["blocks"][0]
    return n, b, text


# ------------------------------------------------------------------ the ranking
def test_bradley_terry_on_known_cases():
    # A beat B three times, B beat A once: A is 3 times as strong, 400·log10(3) = 190.8 apart, centred on 1500
    r = {x["name"]: x for x in V.ranking(["A", "B"], [(0, 1, 1.0)] * 3 + [(1, 0, 1.0)], prior=0, resamples=0)}
    assert math.isclose(r["A"]["rating"] - r["B"]["rating"], 400 * math.log10(3), abs_tol=0.2)
    assert math.isclose(r["A"]["rating"] + r["B"]["rating"], 3000, abs_tol=0.2)
    # a tie counts half to each: two ties alone leave them equal
    r = {x["name"]: x["rating"] for x in V.ranking(["A", "B"], [(0, 1, 0.5), (1, 0, 0.5)], prior=0, resamples=0)}
    assert math.isclose(r["A"], r["B"], abs_tol=0.01)
    # a chain A > B > C: the order holds, and the prior keeps a name that never won finite
    games = [(0, 1, 1.0)] * 4 + [(1, 2, 1.0)] * 4 + [(0, 2, 1.0)] * 2
    rows = V.ranking(["A", "B", "C"], games, seed=7)
    assert [x["name"] for x in rows] == ["A", "B", "C"] and all(math.isfinite(x["rating"]) for x in rows)
    assert all(x["lo"] <= x["rating"] <= x["hi"] for x in rows), rows          # the range holds the rating
    assert rows == V.ranking(["A", "B", "C"], games, seed=7)                    # the same votes, the same range
    assert [x["games"] for x in rows] == [6, 8, 6]
    # no votes yet: everyone at 1500, no range
    assert all(x["rating"] == 1500 and x["lo"] is None for x in V.ranking(["A", "B"], []))


def test_pairs_never_set_a_model_against_itself():
    items = [{"name": "GPT"}, {"name": "gpt "}, {"name": "Qwen"}, {"name": "OLMo"}]
    assert V.pairs(items) == ["0-2", "0-3", "1-2", "1-3", "2-3"]          # two samples of one model never meet
    assert len(V.models(items)) == 3
    assert V._goal(0, 15, False) == 6 and V._goal(5, 15, False) == 6 and V._goal(6, 15, True) == 12 and V._goal(6, 4, False) == 4


# ------------------------------------------------------------------ the block's shape
def test_a_vote_block_is_checked_and_its_files_must_be_this_labs_html(hub):
    app, c, t, lab = hub
    ok = {"type": "vote", "question": "Which snake is better?", "items": [{"file": "page-1.html", "name": "A"}, {"file": "m_0123456789abcdef", "name": "B"}]}
    assert S.validate([ok])[0]["items"][0] == {"file": "page-1.html", "name": "A", "role": None, "checks": []}
    for change, says in ((dict(items=[{"file": "a.html", "name": "A"}, {"file": "b.html", "name": " a"}]), "at least two models"),
                         (dict(items=[{"file": "https://x.com/a.html", "name": "A"}, {"file": "b.html", "name": "B"}]), "never a URL"),
                         (dict(items=[{"file": "a.html", "name": "A", "checks": [{"name": "loads"}]}, {"file": "b.html", "name": "B"}]), "ok true or false"),
                         (dict(items=[{"file": "a.html", "name": "<b>A</b>"}, {"file": "b.html", "name": "B"}]), "plain text only"),
                         (dict(items=[{"file": "a.html", "name": "A"}]), "2 to 24"),
                         (dict(question=None), "plain text")):
        with pytest.raises(S.ShowError) as e:
            S.validate([{**ok, **change}])
        assert says in str(e.value), (change, str(e.value))
    with pytest.raises(S.ShowError, match="one vote per show"):
        S.validate([ok, ok])
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [ok]})
    assert bad and "no file 'page-1.html' in this lab" in text, text
    m = app.state.files.from_text("codex", "notes.txt", "just words")
    with app.state.store.tx() as db:
        app.state.labs.attach(db, lab["id"], "codex", [m["id"]])
    pages(app, lab, ["A"])
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{**ok, "items": [{"file": "page-1.html", "name": "A"}, {"file": m["id"], "name": "B"}]}]})
    assert bad and "isn't an HTML page" in text, text
    # a file named after its model: shown, with a warning that the files panel gives the name away
    f = app.state.files.from_text("codex", "snake-qwen.html", SNAKE.format("q"))
    with app.state.store.tx() as db:
        app.state.labs.attach(db, lab["id"], "codex", [f["id"]])
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{**ok, "items": [{"file": "page-1.html", "name": "A"}, {"file": f["id"], "name": "Qwen"}]}]})
    assert not bad and "snake-qwen.html names the model" in text, text
    tools = c.post("/mcp", headers=H(t["codex"]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
    assert V.LINE in next(x for x in tools if x["name"] == "show")["description"] and len(V.LINE) < 240


# ------------------------------------------------------------------ voting in the notebook
def test_names_stay_hidden_until_you_vote_and_each_person_votes_once_per_pair(hub):
    app, c, t, lab = hub
    n, b, said = a_vote(app, c, t, lab)
    assert "can now judge 6 pairs of your 4 pages, names hidden" in said and "Careful" not in said
    assert b == {"type": "vote", "vote": b["vote"], "question": b["question"], "pages": 4, "models": 4, "pairs": 6}
    nb = json.dumps(c.get(f"/labs/{lab['id']}/notebook", headers=H(t["kobby"])).json())
    assert not any(nm in nb for nm, _ in MODELS) and "the donor" not in nb          # the notebook carries a pointer only
    assert "Vote: Build a snake game" in app.state.show.text([b]) and "4 pages from 4 models, 6 pairs" in app.state.show.text([b])
    vid = b["vote"]
    st = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()
    assert st["mine"] == {"done": 0, "goal": 6, "left": 6} and st["mode"] == "members" and st["head"] and "results" not in st
    assert st["tally"] == {"votes": 0, "people": 0, "pairs": 6}
    raw = json.dumps(st)
    assert not any(nm in raw for nm, _ in MODELS) and "keys move it" not in raw and "m_" not in raw and "page-" not in raw
    tk = st["next"]["ticket"]
    assert st["next"]["a"]["src"] == f"/vp/{tk}/a" and st["next"]["b"]["src"] == f"/vp/{tk}/b"
    assert c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()["next"]["ticket"] == tk     # the same pair until voted: frames stay
    # the pages: the models' own documents, sealed as a drawing is
    pa, pb = c.get(f"/vp/{tk}/a"), c.get(f"/vp/{tk}/b")
    assert pa.status_code == pb.status_code == 200 and pa.text != pb.text and pa.text.startswith("<!DOCTYPE html>")
    csp = pa.headers["content-security-policy"]
    assert csp.startswith("sandbox allow-scripts;") and "allow-same-origin" not in csp and "default-src 'none'" in csp
    assert "connect-src" not in csp and "frame-ancestors 'self'" in csp and pa.headers["referrer-policy"] == "no-referrer"
    tab = c.get(f"/vp/{tk}/a", headers={"Sec-Fetch-Dest": "document"})                         # opened on its own: framed by the hub
    assert "<iframe sandbox=allow-scripts" in tab.text and "frame-src 'self'" in tab.headers["content-security-policy"] and "canvas" not in tab.text
    assert c.get(f"/vp/{tk}/c").status_code == 404 and c.get("/vp/" + "x" * 24 + "/a").status_code == 404
    # agents never vote, and never get a pair; someone outside the notebook neither
    for who in ("codex", "amabot"):
        r = c.get(f"/votes/{vid}", headers=H(t[who]))
        assert r.status_code == 403 and "Agents can't vote" in r.json()["detail"], r.text
        assert c.post(f"/votes/{vid}/ballot", headers=H(t[who]), json={"ticket": tk, "pick": "a"}).status_code == 403
    assert c.get(f"/votes/{vid}", headers=H(t["zed"])).status_code in (403, 404)
    assert c.post(f"/votes/{vid}/ballot", headers=H(t["ama"]), json={"ticket": tk, "pick": "a"}).status_code == 404     # not ama's ticket
    # the vote: names and checks come back with it, as the sides were shown
    r = c.post(f"/votes/{vid}/ballot", headers=H(t["kobby"]), json={"ticket": tk, "pick": "a"})
    assert r.status_code == 200, r.text
    got = r.json()
    a_name = next(nm for nm, _ in MODELS if nm in pa.text)
    assert got["pick"] == "a" and got["a"]["name"] == a_name and got["b"]["name"] in pb.text
    assert [x["name"] for x in got["a"]["checks"]] == ["loads", "keys move it"] and got["mine"]["done"] == 1
    assert got["tally"] == {"votes": 1, "people": 1, "pairs": 6}
    # once per pair: the database holds it
    again = c.post(f"/votes/{vid}/ballot", headers=H(t["kobby"]), json={"ticket": tk, "pick": "b"})
    assert again.status_code == 409 and "once per pair" in again.json()["detail"]
    assert c.post(f"/votes/{vid}/ballot", headers=H(t["kobby"]), json={"ticket": tk, "pick": "maybe"}).status_code == 400
    # the next pair is another; skipped pairs come after the rest
    st = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()
    assert st["next"]["ticket"] != tk and st["mine"]["done"] == 1
    first = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()["next"]["ticket"]
    def pair_of(ticket):
        with app.state.store.ro() as db:
            return db.execute("SELECT pair FROM vote_tickets WHERE id=?", (ticket,)).fetchone()["pair"]
    skipped = c.get(f"/votes/{vid}?skip={first}", headers=H(t["kobby"])).json()["next"]["ticket"]
    assert pair_of(skipped) != pair_of(first)
    # ama, a member, votes too; her pair comes with its own ticket
    st2 = c.get(f"/votes/{vid}", headers=H(t["ama"])).json()
    assert c.post(f"/votes/{vid}/ballot", headers=H(t["ama"]), json={"ticket": st2["next"]["ticket"], "pick": "tie"}).status_code == 200
    # every pair voted: the ranking comes with the state, best first, with names
    for _ in range(5):
        st = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()
        assert "results" not in st
        assert c.post(f"/votes/{vid}/ballot", headers=H(t["kobby"]), json={"ticket": st["next"]["ticket"], "pick": "neither" if _ == 0 else "a"}).status_code == 200
    st = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()
    assert st["next"] is None and st["mine"] == {"done": 6, "goal": 6, "left": 0}
    res = st["results"]
    assert res["votes"] == 7 and res["people"] == 2 and res["neither"] == 1 and res["ties"] == 1
    assert {x["name"] for x in res["rows"]} == {nm for nm, _ in MODELS}
    assert [x["rating"] for x in res["rows"]] == sorted((x["rating"] for x in res["rows"]), reverse=True)
    assert next(x for x in res["rows"] if x["name"] == "Qwen2.5-Coder-32B")["role"] == "the donor"
    assert "results" in c.get(f"/votes/{vid}?results=1", headers=H(t["ama"])).json()          # See results now


def test_who_can_vote_the_link_and_stopping(hub):
    app, c, t, lab = hub
    many = MODELS + [("Llama-3-70B", None), ("Mistral", None)]
    n, b, _ = a_vote(app, c, t, lab, models=many, checks=False)
    vid = b["vote"]
    st = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()
    assert st["mine"]["goal"] == 6 and st["tally"]["pairs"] == 15
    token = st["link"].split("/")[-1]
    voter = "v" * 22
    # only the head changes who can vote
    r = c.put(f"/votes/{vid}/mode", headers=H(t["ama"]), json={"mode": "link"})
    assert r.status_code == 403 and "Only the notebook's head" in r.json()["detail"]
    assert c.put(f"/votes/{vid}/mode", headers=H(t["codex"]), json={"mode": "link"}).status_code == 403
    assert c.put(f"/votes/{vid}/mode", headers=H(t["kobby"]), json={"mode": "everyone"}).status_code == 400
    # members only: the link's page opens, and says it takes no votes; nothing to vote on
    page = c.get(st["link"])
    assert page.status_code == 200 and "Build a snake game" in page.text and lab["name"] not in page.text
    pcsp = page.headers["content-security-policy"]
    assert "script-src 'self'" in pcsp and "frame-src 'self'" in pcsp and "frame-ancestors 'none'" in pcsp and "unsafe-inline" not in pcsp.split("style-src")[0]
    s0 = c.get(f"/v/{token}/state?voter={voter}").json()
    assert s0["open"] is False and "isn't taking votes from this link" in s0["say"] and "next" not in s0
    # anyone with the link: no sign-in, a voter id from the browser
    assert c.put(f"/votes/{vid}/mode", headers=H(t["kobby"]), json={"mode": "link"}).json() == {"mode": "link"}
    s1 = c.get(f"/v/{token}/state?voter={voter}").json()
    assert s1["open"] and s1["mine"]["goal"] == 6 and not any(nm in json.dumps(s1) for nm, _ in many)
    assert c.get(f"/v/{token}/state?voter=short").status_code == 400
    tk = s1["next"]["ticket"]
    assert c.get(f"/vp/{tk}/a").status_code == 200
    r = c.post(f"/v/{token}/ballot", json={"voter": voter, "ticket": tk, "pick": "b"})
    assert r.status_code == 200 and r.json()["b"]["name"] in {nm for nm, _ in many} and "results" not in r.json()
    assert c.post(f"/v/{token}/ballot", json={"voter": voter, "ticket": tk, "pick": "b"}).status_code == 409
    assert c.post(f"/v/{token}/ballot", json={"voter": "w" * 22, "ticket": tk, "pick": "a"}).status_code == 404    # another browser's ticket
    assert c.get("/v/nosuchvote1").status_code == 404
    # five more, then this browser's six are done; More gives six more
    for _ in range(5):
        s = c.get(f"/v/{token}/state?voter={voter}").json()
        c.post(f"/v/{token}/ballot", json={"voter": voter, "ticket": s["next"]["ticket"], "pick": "a"})
    s = c.get(f"/v/{token}/state?voter={voter}").json()
    assert s["next"] is None and s["mine"] == {"done": 6, "goal": 6, "left": 9} and "results" not in s
    s = c.get(f"/v/{token}/state?voter={voter}&more=true").json()
    assert s["next"] and s["mine"]["goal"] == 12
    tally = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()["tally"]
    assert tally["votes"] == 6 and tally["people"] == 1
    # members only again: the link's pages close too
    c.put(f"/votes/{vid}/mode", headers=H(t["kobby"]), json={"mode": "members"})
    assert c.get(f"/vp/{tk}/a").status_code == 404
    assert c.post(f"/v/{token}/ballot", json={"voter": voter, "ticket": s["next"]["ticket"], "pick": "a"}).status_code == 403
    # stopped: nobody votes, members see the ranking
    c.put(f"/votes/{vid}/mode", headers=H(t["kobby"]), json={"mode": "closed"})
    st = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()
    assert st["next"] is None and st["results"]["votes"] == 6 and st["mode"] == "closed"
    r = c.post(f"/votes/{vid}/ballot", headers=H(t["kobby"]), json={"ticket": st["link"][-12:] + "x" * 12, "pick": "a"})
    assert r.status_code == 403 and "isn't taking votes" in r.json()["detail"]
    assert "This vote is over" in c.get(f"/v/{token}/state?voter={voter}").json()["say"]


def test_a_link_voter_is_held_to_a_rate(hub):
    app, c, t, lab = hub
    votes = app.state.votes
    for _ in range(3):
        votes.limit("1.2.3.4", "ballot", 3)
    with pytest.raises(V.VoteError) as e:
        votes.limit("1.2.3.4", "ballot", 3)
    assert e.value.status == 429
    votes.limit("5.6.7.8", "ballot", 3)                      # another address is its own


def test_the_range_holds_the_rating_when_the_votes_all_agree():
    # every resample of 100 identical votes is the same set: its range is the rating itself, fitted the same way
    rows = V.ranking(["A", "B"], [(0, 1, 1.0)] * 100, seed=3)
    for x in rows:
        assert x["lo"] <= x["rating"] <= x["hi"] and math.isclose(x["lo"], x["rating"], abs_tol=0.2), rows


def test_a_link_voter_is_counted_by_the_address_the_proxy_saw(hub):
    app, c, t, lab = hub
    n, b, _ = a_vote(app, c, t, lab, checks=False)
    vid = b["vote"]
    token = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()["link"].split("/")[-1]
    c.put(f"/votes/{vid}/mode", headers=H(t["kobby"]), json={"mode": "link"})
    # one machine writing a new first X-Forwarded-For entry and a new browser id each time: the proxy's own entry (the
    # last) is the same, so it is one address, and only a few new voters a day come from it
    ok = 0
    for k in range(V.LINK_VOTERS + 5):
        r = c.get(f"/v/{token}/state?voter={'x' * 20}{k:04d}", headers={"X-Forwarded-For": f"10.0.{k}.1, 203.0.113.9"})
        ok += r.status_code == 200
        if r.status_code != 200:
            assert r.status_code == 429 and "from this address today" in r.json()["detail"]
    assert ok == V.LINK_VOTERS
    # a voter already seen goes on, and another address is its own
    assert c.get(f"/v/{token}/state?voter={'x' * 20}0000", headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 200
    assert c.get(f"/v/{token}/state?voter={'y' * 22}", headers={"X-Forwarded-For": "203.0.113.10"}).status_code == 200


def test_a_vote_closed_while_a_pick_is_on_its_way_takes_no_pick(hub):
    app, c, t, lab = hub
    n, b, _ = a_vote(app, c, t, lab, checks=False)
    vid, votes = b["vote"], app.state.votes
    st = c.get(f"/votes/{vid}", headers=H(t["kobby"])).json()
    with app.state.store.ro() as db:
        stale = db.execute("SELECT * FROM votes WHERE id=?", (vid,)).fetchone()        # read while it was open
    c.put(f"/votes/{vid}/mode", headers=H(t["kobby"]), json={"mode": "closed"})
    with pytest.raises(V.VoteError) as e:
        votes._ballot(stale, "kobby", st["next"]["ticket"], "a")
    assert e.value.status == 403
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM vote_ballots WHERE vote=?", (vid,)).fetchone()[0] == 0


def test_the_shared_page_leaves_a_vote_out(hub):
    assert "vote" in S.INTERACTIVE and S.public([{"type": "vote"}, {"type": "callout"}]) == [{"type": "callout"}]
