"""An idea nothing has counted toward reads "Not tested yet" everywhere the person sees it (Dec 2026: one idea read "Not
settled" before anything ran while its sibling read "Not tested"). The gates stop an idea as inconclusive when every task
linked to it ended and none supported it, a planning task included; that status stands, and only the words change: no
counted number and no claim backed by a source or a run means it hasn't been tested yet."""
import json
import re

from relay.hypotheses import not_tested
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_planted import _cloud, _run
from relay.tests.test_web import _cut, _node, app_files

TEST = {"metric": "acc", "arm": "new", "baseline": "base", "higher": True}


def two_ideas(c, app, kobby, labx):
    a = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Short-first helps at 1B", **TEST}).json()
    b = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Short-first helps at 3B", **TEST}).json()
    n = give(app, labx["id"], "claude", "Plan the pilot for this idea.", hypothesis=a["id"])     # planning, linked to it
    app.state.tasks.finish("claude", n, "The pilot is planned: 3 seeds per arm.", [], finding="inconclusive")
    return a, b


def test_an_idea_stopped_before_any_result_reads_not_tested_yet(board):
    c, app, kobby, labx = board
    a, b = two_ideas(c, app, kobby, labx)
    x, y = (c.get(f"/hypotheses/{i['id']}", headers=H(kobby)).json() for i in (a, b))
    assert x["status"] == "inconclusive"                              # what the gates decide is unchanged
    assert x["status_words"] == y["status_words"] == "Not tested yet" and x["not_tested"] and y["not_tested"]
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    assert {i["id"]: i["not_tested"] for i in nb["ideas"]} == {a["id"]: True, b["id"]: True}
    # the shared page
    token = c.post(f"/labs/{labx['id']}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text
    assert "Not tested yet" in page and "Not settled" not in page
    # no "verdict is in" notification or digest line for it
    items = app.state.needs.open_for("kobby") if hasattr(app.state, "needs") else []
    assert not any(i.get("kind") == "verdict" for i in items)
    with app.state.store.ro() as cx:
        r = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
        if hasattr(app.state, "needs"):
            assert not any(i.get("kind") == "verdict" for i in app.state.needs.collect(cx, r, "kobby"))


def test_a_real_result_is_still_not_settled(board):
    c, app, kobby, labx = board
    _cloud(c, app, kobby, labx)
    h = c.post(f"/labs/{labx['id']}/hypotheses", headers=H(kobby), json={"text": "Cosine beats linear", **TEST}).json()
    n = give(app, labx["id"], "claude", "Run it.", hypothesis=h["id"])
    ev = _run(app, labx, n, [40.0, 41.5, 40.2], [40.6, 41.0, 40.1])                         # inside the noise
    app.state.tasks.finish("claude", n, "Ran it.", [], finding="inconclusive", claims=[{"text": "ran", "kind": "run", "evidence": ev, "quote": "done"}])
    x = c.get(f"/hypotheses/{h['id']}", headers=H(kobby)).json()
    assert x["status"] == "inconclusive" and x["status_words"] == "Inconclusive" and not x["not_tested"]
    with app.state.store.ro() as cx:
        assert not not_tested(cx, cx.execute("SELECT * FROM hypotheses WHERE id=?", (h["id"],)).fetchone())


def test_the_app_says_not_tested_yet():
    js, _ = app_files()
    fn = _cut(js, "function standing(x) {", "function standing(x) {")
    got = _node(fn + """
console.log(JSON.stringify([
  standing({ status: "inconclusive", not_tested: true, gates: {}, novelty: {} }),
  standing({ status: "untested", not_tested: true, gates: {}, novelty: {} }),
  standing({ status: "inconclusive", gates: {}, novelty: {} }),
  standing({ status: "inconclusive", replaced: true, gates: {}, novelty: {} }),
]));""")
    assert got == [["Not tested yet", "dim"], ["Not tested yet", "dim"], ["Not settled", "dim"], ["Replaced", "dim"]]
    assert '"Not tested yet"' in _cut(js, "function ideaLine() {", "function ideaLine() {")
    assert 'untested: "Not tested yet"' in js and 'x.status !== "inconclusive" || x.not_tested' in js
