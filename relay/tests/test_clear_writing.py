"""Agents write for the person, and what slips through is tidied: every briefing (the lab tool, my_tasks, the hosted
agents' system context) and finish_task's description carry the writing rules; a step that waits for the head's OK
asks for its plan in four labelled parts, and the sign-off cell carries that plan whole; on the shared page references
like m_…, "task 31", ex_…, hy_… become the plain names they stand for (or go), long text folds and a plan reads as a
checklist."""
import re

from fastapi.testclient import TestClient

from relay import readonly as RO
from relay.connector import TOOLS
from relay.hosted import TOOLS as HOSTED_TOOLS
from relay.hub import create_app
from relay.labs import PLAN_SHAPE, WRITING
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)

EXAMPLE = ("Plan step done. Codex-pc's plan (m_b07658dcb971491d, task 31) fixes the model, endpoint, prompts, scoring and pass "
           "criteria before the test set is opened. Pass criterion: on a fresh, audio-only, balanced eight-class test, a fixed "
           "endpoint must beat 12.5% chance and paired no-audio and shuffled-audio controls… Confidence intervals are "
           "clustered by source recording…")
RULES = ("the answer first, in one plain sentence", "at most 3 short points", "no IDs or internal codes",
         "no jargon", "\"Next:\"", "\"Needs from you:\"")


def mcp(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return r.json()["result"]["content"][0]["text"]


def test_the_writing_rules_say_each_thing():
    for rule in RULES:
        assert rule in WRITING, rule
    for part in ("Testing:", "Pass if:", "Steps:", "Open questions:"):
        assert part in PLAN_SHAPE
    for tools in (TOOLS, HOSTED_TOOLS):
        fin = next(t for t in tools if t["name"] == "finish_task")
        assert "the answer first in one plain sentence" in fin["description"] and "no IDs" in fin["description"]
        assert "\"Next:\"" in fin["description"] and "\"Needs from you:\"" in fin["description"]
        nxt = next(t for t in tools if t["name"] == "next_step")
        assert "Testing:, Pass if:, Steps: and Open questions:" in nxt["description"]


def test_every_briefing_carries_the_writing_rules(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token="w-admin", file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H("w-admin"), json={"handle": "kobby"}).json()["token"]
    codex = c.post("/agents", headers=H(kobby), json={"handle": "codex"}).json()["token"]
    labx = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does order matter?",
                                                    "members": [{"handle": "codex", "role": "lead"}]}).json()
    c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "codex", "what": "Find the two best papers."})
    brief = mcp(c, codex, "lab", {"lab": labx["id"]})
    assert WRITING in brief
    assert PLAN_SHAPE in brief                     # step 1 (Plan) waits for the head's OK: its plan comes in four parts
    mine = mcp(c, codex, "my_tasks", {})
    assert "Find the two best papers." in mine and WRITING in mine


def test_a_hosted_agent_is_told_the_rules_and_a_plan_reaches_the_head_whole(lab):
    c, app, kobby = lab
    plan = ("Testing: whether short-first ordering helps a 1B model on long documents.\n"
            "Pass if: short-first beats random order on accuracy over 5 runs.\n"
            "Steps:\n- Fix the prompts\n- Run 5 seeds of each\n"
            "Open questions:\n- Which test set do we use?")
    SCRIPT["claude"] = [{"calls": [("n", "next_step", {})]}, {"calls": [("f", "finish_task", {"result": plan})]}]
    labx = setup(c, kobby)
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Write the plan."}).json()["task"]["id"]
    until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
    system = SEEN["claude"]["system"]
    assert WRITING in system and "Write your result by the writing rules in your briefing" in system
    assert any(PLAN_SHAPE in out for _, out, _ in SEEN["claude"]["results"])        # next_step at a sign-off step asks for the four parts
    nb = until(lambda: (lambda x: x if any(k["kind"] == "signoff" for k in x["cells"]) else None)(
        c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()))
    s = next(k for k in nb["cells"] if k["kind"] == "signoff")
    assert s["summary"] == plan                       # whole, with its lines: the task's own words are one line
    got = RO.plan_of(s["summary"])
    assert got["test"].startswith("whether short-first") and got["pass"].startswith("short-first beats random")
    assert got["steps"] == ["Fix the prompts", "Run 5 seeds of each"] and got["questions"] == ["Which test set do we use?"]


def test_the_owners_example_reads_as_a_checklist():
    """The plan that started this: running text with ids in it. Read by sentence, it still makes a checklist."""
    assert RO.plan_of(EXAMPLE) is None
    p = RO.plan_guess(EXAMPLE)
    assert p["pass"].startswith("on a fresh, audio-only, balanced eight-class test") and "12.5% chance" in p["pass"]
    assert p["test"].startswith("Codex-pc's plan") and p["steps"] == ["Confidence intervals are clustered by source recording…"]
    assert p["questions"] == [] and p["guessed"]
    html = RO.plan_html(p)
    for label in ("The plan", "Pass rule", "Steps", "Open questions"):
        assert f"<dt>{label}</dt>" in html
    assert RO.plan_guess("Done in this step: task 3 (codex): two papers.") is None


def nb_for_tidy():
    cells = [{"kind": "task", "id": "t31", "task": 31, "by": "codex-pc", "what": "Write the evaluation plan for the audio test", "status": "done"},
             {"kind": "run", "id": "r3", "ref": "code_run:3", "by": "codex-pc", "run": 3},
             {"kind": "idea", "id": "hy_abcdef1234", "idea": "hy_abcdef1234", "by": "kobby"}]
    return {"cells": cells, "ideas": [{"id": "hy_abcdef1234", "label": "H1", "text": "Short-first ordering helps a 1B model", "novelty": {"answers": []}}],
            "people": {"codex-pc": {"handle": "codex-pc", "name": "Codex", "provider": "codex"}, "kobby": {"handle": "kobby", "person": True}},
            "lab": {"id": "lab_0123456789", "steps": [], "head": "kobby"}, "labels": {"code_run:3": "run 3"}}


def test_references_become_plain_names_or_go():
    pg = RO.Page(nb_for_tidy())
    t = pg.tidy("Codex-pc's plan (m_b07658dcb971491d, task 31) fixes it; see code_run:3 and hy_abcdef1234 (ev_0011223344).")
    seen = re.sub(r"<[^>]+>", "", t)                                                    # what a reader sees
    assert "m_b07658dcb971491d" not in seen and "task 31" not in t and "code_run:3" not in t and "hy_abcdef1234" not in seen and "ev_" not in t
    assert "<a class=ref href='#c-t31'" in t and "“Write the evaluation plan for…”" in t     # the task, by its own words
    assert "(<a class=ref" in t and "(, " not in t and "()" not in t                     # the file went; its comma too
    assert "<a href='#c-r3'>run 3</a>" in t and "H1 “Short-first ordering helps a 1B model”" in t
    assert t.endswith("H1 “Short-first ordering helps a 1B model”</a>.")                 # the evidence id went, with its brackets
    # a task whose owner isn't named right there says whose it is
    t = pg.tidy("As agreed in task 31, we go on.")
    assert "Codex" in t and "’s <a class=ref href='#c-t31'" in t
    nb = nb_for_tidy(); nb["files"] = {"m_ffffffffffff": {"name": "plan.md", "page": "/f/x/original"}}
    assert RO.Page(nb).tidy("see m_ffffffffffff.") == "see <a class=ref href='/f/x/original'>plan.md</a>."     # a file the page lists
    assert pg.tidy("task 99 and m_ffffffffffff").strip() == "and"                                    # unknown: left out
    # on the page, an agent's text is drawn with them named
    held = RO.PAGE.set(pg)
    try:
        assert "task 31" not in re.sub(r"<[^>]+>", "", RO.prose("Done (task 31).")) and "c-t31" in RO.prose("Done (task 31).")
        assert "`m_" not in RO.prose("See `m_b07658dcb971491d`.") and "<code>" not in RO.prose("See `m_b07658dcb971491d`.")
    finally:
        RO.PAGE.reset(held)


def test_long_agent_text_folds_after_about_five_lines():
    short = "One line.\nTwo lines."
    assert RO.fold_cut(short) is None and "<details" not in RO.prose_out(short)
    long = "\n".join(f"Point {i}: " + "words " * 30 for i in range(12))
    cut = RO.fold_cut(long)
    assert cut and len(cut) < len(long) and cut.startswith("Point 0:")
    out = RO.prose_out(long)
    assert "<div class=fold><div class=cut>" in out and "<summary><span class=mo>more</span><span class=le>less</span></summary>" in out
    assert "Point 11" in out                                                              # all of it is there, behind "more"
