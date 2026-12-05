"""The notebook's top (docs: the redundancy audit): the needs count is per notebook and counts decisions, not records;
Where it stands is kept current by the hub, with one sentence the lab's lead writes through finish_task."""
from types import SimpleNamespace

import pytest

from relay import narrate
from relay import needs as N
from relay.tests.test_needs import H, World, mcp

NOW = 1_000_000.0


def _needs():
    x = N.Needs.__new__(N.Needs)                  # fold and line read nothing from the hub
    x.hub = SimpleNamespace(now=lambda: NOW)
    return x


def item(kind, key, **kw):
    return {"kind": kind, "key": key, "lab": "lab_a", "cell": None, "fix": None, "at": NOW - 60, "actor": None, **kw}


def test_a_stuck_task_at_a_limit_is_the_limit_once():
    x = _needs()
    fresh, old = x.fold([item("limit", "limit:a", limit="budget", cap=5),
                         item("stuck", "stuck:7", task=7, step=1, why="Stopped: the notebook's budget is used up"),
                         item("stuck", "stuck:8", task=8, step=1, why="The dataset link is dead")], {"step": 1}, NOW)
    assert [i["key"] for i in fresh] == ["limit:a", "stuck:8"] and old == []          # stuck for another reason still counts


def test_a_question_and_the_run_it_asks_about_are_one_yes():
    x = _needs()
    fresh, _ = x.fold([item("question", "question:3", task=5, step=0), item("approval", "approval:e1", task=5, step=0),
                       item("approval", "approval:e2", task=6, step=0)], {"step": 0}, NOW)
    assert [i["key"] for i in fresh] == ["question:3", "approval:e2"] and fresh[0]["also"] == 1


def test_one_steps_hand_offs_are_one_ok():
    x = _needs()
    hand = lambda n, step: item("approval", f"held:{n}", held="handoff", who="claude", to="codex", what=f"job {n}", task=n, step=step)
    fresh, _ = x.fold([hand(1, 2), hand(2, 2), hand(3, 2), hand(4, 3), item("approval", "held:9", held="step", to="codex", what="go", task=9, step=3)],
                      {"step": 2}, NOW)
    assert [(i["key"], i.get("n")) for i in fresh] == [("held:1", 3), ("held:4", 1), ("held:9", None)]
    assert x.line(fresh[0], {}).endswith(", and 2 more hand-offs")


def test_what_has_waited_or_was_left_behind_is_older_and_not_counted():
    x = _needs()
    fresh, old = x.fold([item("task", "task:1", task=1, step=2, at=NOW - 4 * 86400),          # waited four days
                         item("question", "question:2", task=2, step=1),                       # a step the notebook left
                         item("stuck", "stuck:3", task=3, step=0, at=NOW - 9 * 86400, why="x"),  # stuck never ages out
                         item("task", "task:4", task=4, step=2)], {"step": 2}, NOW)
    assert [i["key"] for i in fresh] == ["stuck:3", "task:4"] and [i["key"] for i in old] == ["task:1", "question:2"]


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def test_the_count_is_per_notebook_and_the_app_gets_each(w):
    c, t = w.c, w.t
    other = c.post("/labs", headers=H(t["kobby"]), json={"method": "ready_standard", "name": "Other", "question": "Q?",
                                                           "members": [{"handle": "claude", "role": "lead"}]}).json()
    w.give("claude", "kobby", "Pick the clips")
    c.post(f"/labs/{other['id']}/tasks", headers=H(t["claude"]), json={"to": "kobby", "what": "Read this"})
    c.post(f"/labs/{other['id']}/tasks", headers=H(t["claude"]), json={"to": "kobby", "what": "And this"})
    got = c.get("/me/needs", headers=H(t["kobby"])).json()
    assert got["count"] == 3 and got["labs"] == {w.lab["id"]: 1, other["id"]: 2} and got["older"] == []
    assert c.get("/me/needs", headers=H(t["claude"])).json() == {"count": 0, "items": []}       # an agent: nothing, as before


def test_only_the_lead_words_what_the_notebook_has_found_so_far(w):
    c, t, lab = w.c, w.t, w.lab["id"]
    nb = lambda: c.get(f"/labs/{lab}/notebook", headers=H(t["kobby"])).json()
    assert nb()["stands"]["so_far"] is None and nb()["stands"]["step"]["n"] == 1
    n = w.give("kobby", "codex", "Check the clips")
    mcp(c, t["codex"], "finish_task", {"task": n, "result": "Checked.", "so_far": "Order is decided by onset."})
    assert nb()["stands"]["so_far"] is None                                       # the skeptic's isn't kept
    n = w.give("kobby", "claude", "Pull it together")
    mcp(c, t["claude"], "finish_task", {"task": n, "result": "Summary.", "so_far": "  Models  order sounds by onset, not loudness. "})
    s = nb()["stands"]["so_far"]
    assert s["text"] == "Models order sounds by onset, not loudness." and s["by"] == "claude" and s["at"]
    n = w.give("kobby", "claude", "Again")
    out = mcp(c, t["claude"], "finish_task", {"task": n, "result": "x", "so_far": "y" * 400})
    assert "so_far not kept" in out["text"] and nb()["stands"]["so_far"]["by"] == "claude"


def test_how_sure_is_the_checks_each_idea_passed():
    nb = {"lab": {"steps": [{"name": "Search"}, {"name": "Test"}], "step": 0},
          "plan": {"steps": [{"state": "current", "items": [
              {"kind": "task", "text": "Fetch the set", "state": "fail", "why": "the link is dead"},
              {"kind": "datacheck", "text": "Checked 40 files", "state": "ok", "why": "3 to look at"},
              {"kind": "experiment", "text": "Pilot", "state": "work", "why": "Running · 2 min"},
              {"kind": "task", "text": "Read", "state": "ok", "why": None},
              {"kind": "task", "cell": "t9", "text": "Check the counts", "state": "fail", "why": "Stuck: a scanned PDF"}]}]},
          "ideas": [{"id": "hy_1", "label": "H1", "status": "testing", "created": 2, "gates": {
              "evidence": {"state": "pass"}, "code": {"state": "waiting"}, "data": {"state": "waiting", "says": "Two clips are silent."},
              "rival": {"state": "n/a"}}},
              {"id": "hy_2", "label": "H2", "status": "falsified", "created": 1, "gates": {"evidence": {"state": "fail"}}},
              {"id": "hy_3", "label": "H3", "status": "withdrawn", "created": 3, "gates": {}},
              {"id": "hy_4", "label": "H4", "status": "untested", "created": 0, "gates": {}}],
          "cells": [{"id": "t9", "status": "stuck"}]}
    s = narrate.stands(nb, None)
    assert s["step"] == {"n": 1, "of": 2, "name": "Search", "next": "Test"}
    assert s["sure"] == [{"idea": "hy_1", "label": "H1", "passed": 1, "of": 3, "missing": ["the test", "the data"], "word": None},
                         {"idea": "hy_4", "label": "H4", "passed": 0, "of": 0, "missing": [], "word": "no checks yet"},
                         {"idea": "hy_2", "label": "H2", "passed": 0, "of": 1, "missing": ["sources"], "word": "didn't hold"}]
    assert s["caveats"] == ["Fetch the set: the link is dead", "Checked 40 files: 3 to look at", "H1: Two clips are silent."]
    assert s["open"] == ["Pilot: Running · 2 min"]


def test_in_a_blind_step_the_sentence_waits_in_activity_too(w):
    c, t, lab = w.c, w.t, w.lab["id"]
    assert c.post(f"/labs/{lab}/step", headers=H(t["kobby"]), json={"to": 1}).status_code == 200     # Search alone
    n = w.give("kobby", "claude", "Search on your own")
    mcp(c, t["claude"], "finish_task", {"task": n, "result": "Found it.", "so_far": "Onset decides order."})
    seen = lambda who: str(c.get(f"/labs/{lab}/events", headers=H(t[who])).json())
    assert "Onset decides order." not in seen("ama") and "The lead updated the finding so far." in seen("ama")
    assert c.get(f"/labs/{lab}/notebook", headers=H(t["ama"])).json()["stands"]["so_far"] is None
    assert c.get(f"/labs/{lab}/notebook", headers=H(t["kobby"])).json()["stands"]["so_far"]["text"] == "Onset decides order."
