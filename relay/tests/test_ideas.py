"""An idea in plain words: one box, "What do you think is true?". The lead drafts its test when it works on its own, the
hub drafts it otherwise; the person approves ONE sentence that is made from the fields alone, asks for a change in their
own words, or edits the fields under details; Lock it proposes the idea with its test under the hypotheses' own rules."""
import pytest
from fastapi.testclient import TestClient

from relay import ideas as ID
from relay.hub import create_app
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board  # noqa: F401  (a lab whose lead, claude, BouncingMoon runs; the test plays it)

ADMIN = "ideas-admin"


@pytest.fixture
def chatlab(tmp_path):
    """A lab whose only agent is a chat app: it works only when its person asks it, so the hub drafts."""
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kobby), json={"handle": "codex"})
    lab = c.post("/labs", headers=H(kobby), json={"name": "Shift", "question": "Does smoothing help?",
                                                  "members": [{"handle": "codex", "role": "lead"}]}).json()
    return c, app, kobby, lab


def nb(c, tok, lab):
    return c.get(f"/labs/{lab['id']}/notebook", headers=H(tok)).json()


# ------------------------------------------------------------------ the sentence: from the fields, and only them
def test_the_sentence_says_exactly_what_the_fields_say():
    f = {"metric": "ece", "arm": "smooth-anneal", "baseline": "smooth", "higher": False, "seeds": 5, "predicted": None}
    assert ID.sentence(f) == "It counts as true if smooth-anneal gets a lower ece than smooth, over 5 runs."
    assert ID.sentence({**f, "higher": True, "seeds": 10, "metric": "accuracy"}) == \
        "It counts as true if smooth-anneal gets a higher accuracy than smooth, over 10 runs."
    assert ID.sentence({**f, "predicted": 0.02}) == "It counts as true if smooth-anneal gets a lower ece than smooth, over 5 runs, by about 0.02."
    assert ID.sentence({**f, "predicted": 3.0}).endswith("by about 3.")
    for missing in ("metric", "arm", "baseline"):
        assert ID.sentence({**f, missing: ""}) is None
    assert ID.sentence({**f, "higher": None}) is None and ID.sentence({**f, "baseline": "smooth-anneal"}) is None
    # every field appears, word for word, so the sentence can't say something other than what is locked
    for f2 in ({"metric": "f1", "arm": "a", "baseline": "b", "higher": True, "seeds": 3, "predicted": 1.5},
               {"metric": "loss", "arm": "x-new", "baseline": "x-old", "higher": False, "seeds": 7, "predicted": None}):
        s = ID.sentence(f2)
        assert f" {f2['arm']} " in s and f" {f2['baseline']}," in s and f" {f2['metric']} " in s and f"over {f2['seeds']} runs" in s
        assert ("higher" in s) == f2["higher"] and ("lower" in s) == (not f2["higher"])


def test_the_hub_reads_a_test_from_plain_words():
    f, found = ID.heuristic("Annealing epsilon to 0 over the last 20% of training lowers ECE under corruption")
    assert f["metric"] == "ece" and f["higher"] is False and f["arm"] == "annealing-epsilon-to" and f["baseline"] == "current"
    assert f["seeds"] == 5 and {"metric", "higher", "arm"} <= found
    f, _ = ID.heuristic("Short-first ordering beats random ordering on accuracy, over 10 runs")
    assert (f["arm"], f["baseline"], f["metric"], f["higher"], f["seeds"]) == ("short-first-ordering", "random-ordering", "accuracy", True, 10)
    f, _ = ID.heuristic("Mixup improves calibration error compared to plain training")
    assert f["higher"] is False and f["metric"] == "calibration_error"           # better calibration error is a lower one
    f, _ = ID.heuristic("LoRA gets higher F1 than full fine-tuning by about 2 points")
    assert (f["arm"], f["baseline"], f["metric"], f["higher"], f["predicted"]) == ("lora", "full-fine-tuning", "f1", True, 2.0)
    f, _ = ID.heuristic("cats are nice")
    assert ID.complete(f) and f["metric"] == "score"                            # always a whole draft, to check and change
    # a change in the person's words moves only what it says
    g = ID.from_note({"metric": "ece", "arm": "a", "baseline": "b", "higher": False, "seeds": 5, "predicted": None}, "use accuracy and 10 runs")
    assert (g["metric"], g["higher"], g["seeds"], g["arm"]) == ("accuracy", True, 10, "a")
    g = ID.from_note(g, "metric: top1\nbetter: higher\nexpect: 0.5")
    assert (g["metric"], g["higher"], g["predicted"]) == ("top1", True, 0.5)


def test_the_drafters_answer_is_read_line_by_line():
    said = ID.parse_reply("Here you go:\nmetric: `ece`\nnew: smooth_anneal\ncurrent: smooth\nbetter: lower\nruns: 10\nexpect: -0.01\n")
    assert said == {"metric": "ece", "arm": "smooth_anneal", "baseline": "smooth", "higher": False, "seeds": 10, "predicted": 0.01}
    assert ID.parse_reply("expect: none") == {} and ID.parse_reply("runs: 1") == {"seeds": 3}


# ------------------------------------------------------------------ the hub drafts when the lead can't
def test_with_a_chat_app_lead_the_hub_drafts_and_lock_it_proposes_the_idea(chatlab):
    c, app, kobby, lab = chatlab
    r = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Label smoothing beats plain training on accuracy"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["drafter"] is None and d["status"] == "ready" and d["task"] is None                 # no task waits on a chat app
    assert d["sentence"] == "It counts as true if label-smoothing gets a higher accuracy than plain-training, over 5 runs."
    assert d["sentence"] == ID.sentence(d["fields"])
    cell = next(x for x in nb(c, kobby, lab)["cells"] if x["kind"] == "draft")
    assert cell["id"] == d["id"] and cell["sentence"] == d["sentence"] and cell["by"] == "kobby"
    assert not nb(c, kobby, lab)["ideas"]                                                      # nothing is on the board yet
    # the details, edited by hand: the sentence follows them exactly
    e = c.put(f"/idea-drafts/{d['id']}", headers=H(kobby), json={"seeds": 8, "predicted": 1.5}).json()
    assert e["sentence"] == "It counts as true if label-smoothing gets a higher accuracy than plain-training, over 8 runs, by about 1.5."
    # Change…, in plain words: the hub revises it
    e = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "measure ECE instead"}).json()
    assert e["fields"]["metric"] == "ece" and e["fields"]["higher"] is False and e["notes"][-1]["text"] == "measure ECE instead"
    assert e["sentence"] == ID.sentence(e["fields"])
    # Lock it: the idea with that test, through the hypotheses' own rules
    x = c.post(f"/idea-drafts/{d['id']}/lock", headers=H(kobby), json={}).json()
    hy = x["hypothesis"]
    assert hy["text"] == "Label smoothing beats plain training on accuracy" and hy["status"] == "untested"
    assert hy["test"] == {"metric": "ece", "arm": "label-smoothing", "baseline": "plain-training", "higher": False, "seeds": 8, "predicted": 1.5,
                          "bar": None, "words": "label-smoothing beats plain-training on ece"}
    after = nb(c, kobby, lab)
    assert not [x for x in after["cells"] if x["kind"] == "draft"] and after["ideas"][0]["id"] == hy["id"]
    assert c.post(f"/idea-drafts/{d['id']}/lock", headers=H(kobby), json={}).status_code == 400     # once
    # the same idea again, still open on the board: the draft is that idea, put away, not a refusal pressed again and again
    d2 = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Label smoothing beats plain training on accuracy"}).json()
    r = c.post(f"/idea-drafts/{d2['id']}/lock", headers=H(kobby), json={})       # its own test (accuracy) isn't the saved one (ECE)
    assert r.status_code == 400 and "already" in r.json()["detail"]
    c.put(f"/idea-drafts/{d2['id']}", headers=H(kobby), json={"metric": "ece", "higher": False})
    r = c.post(f"/idea-drafts/{d2['id']}/lock", headers=H(kobby), json={})       # the same test too: a copy
    assert r.status_code == 200 and r.json()["hypothesis"]["id"] == hy["id"] and r.json()["said"].startswith("Already saved as an idea")
    assert [x["id"] for x in nb(c, kobby, lab)["cells"] if x["kind"] == "draft"] == [] and len(nb(c, kobby, lab)["ideas"]) == 1
    # one decided already: the rules answer, unchanged, and the draft stays for the person to drop
    with app.state.store.tx() as cx:
        cx.execute("UPDATE hypotheses SET status='falsified' WHERE id=?", (hy["id"],))
    d3 = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Label smoothing beats plain training on accuracy"}).json()
    r = c.post(f"/idea-drafts/{d3['id']}/lock", headers=H(kobby), json={})
    assert r.status_code == 400 and "already" in r.json()["detail"]


def test_only_its_author_or_the_head_changes_it_and_an_idea_only_sources_settle(chatlab):
    c, app, kobby, lab = chatlab
    d = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Older papers overstate the effect"}).json()
    assert c.post(f"/idea-drafts/{d['id']}/lock", headers=H(c.post("/agents", headers=H(kobby), json={"handle": "x"}).json()["token"]),
                  json={}).status_code == 400
    x = c.post(f"/idea-drafts/{d['id']}/lock", headers=H(kobby), json={"untested": True}).json()["hypothesis"]
    assert x["test"] is None and x["text"] == "Older papers overstate the effect"
    d = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Something else entirely"}).json()
    assert c.delete(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()["status"] == "dropped"
    assert not [x for x in nb(c, kobby, lab)["cells"] if x["kind"] == "draft"]


# ------------------------------------------------------------------ the lead drafts when it works on its own
def test_a_lead_that_works_on_its_own_drafts_it_and_a_change_goes_back_to_it(board):
    c, app, kobby, labx = board
    d = c.post(f"/labs/{labx['id']}/idea-drafts", headers=H(kobby), json={"text": "Annealing epsilon lowers ECE"}).json()
    assert d["drafter"] == "claude" and d["status"] == "drafting" and d["sentence"] is None and d["task"]
    t = c.get(f"/tasks/{d['task']}", headers=H(kobby)).json()
    assert t["owner"] == "claude" and "Annealing epsilon lowers ECE" in t["what"] and "metric:" in t["brief"]
    assert not [x for x in nb(c, kobby, labx)["cells"] if x.get("task") == d["task"]]        # its task shows on the idea, not as an Ask
    assert c.post(f"/idea-drafts/{d['id']}/lock", headers=H(kobby), json={}).status_code == 400   # nothing to lock yet
    app.state.tasks.finish("claude", d["task"], "metric: ece\nnew: smooth_anneal\ncurrent: smooth\nbetter: lower\nruns: 6\nexpect: 0.01", [])
    x = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()
    assert x["status"] == "ready" and x["drafter"] == "claude" and x["said"] is None
    assert x["sentence"] == "It counts as true if smooth_anneal gets a lower ece than smooth, over 6 runs, by about 0.01."
    # Change…: the note goes to the lead as a new drafting task, with its last draft
    y = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "Use 10 runs."}).json()
    assert y["status"] == "drafting" and y["task"] != d["task"] and y["drafter"] == "claude"
    assert "Use 10 runs." in c.get(f"/tasks/{y['task']}", headers=H(kobby)).json()["brief"]
    # stuck: the hub drafts it, and says so
    app.state.tasks.finish("claude", y["task"], "Can't.", [], stuck=True)
    z = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()
    assert z["status"] == "ready" and z["drafter"] is None and "couldn't draft it" in z["said"] and z["sentence"]
    # don't wait: the hub drafts it now, and the lead's task is taken back
    d2 = c.post(f"/labs/{labx['id']}/idea-drafts", headers=H(kobby), json={"text": "Warmup beats no warmup on accuracy"}).json()
    w = c.post(f"/idea-drafts/{d2['id']}/hub", headers=H(kobby)).json()
    assert w["status"] == "ready" and w["drafter"] is None and c.get(f"/tasks/{d2['task']}", headers=H(kobby)).json()["status"] == "dropped"
    h = c.post(f"/idea-drafts/{d2['id']}/lock", headers=H(kobby), json={}).json()["hypothesis"]
    assert h["test"]["arm"] == "warmup" and h["test"]["baseline"] == "no-warmup" and h["status"] == "untested"


# ------------------------------------------------------------------ a redraft says what it changed, or why it kept it
DRAFT = "claim: A fine-tune moved with the word-list lineup recalls more made-up facts than one added as-is.\n" \
        "metric: facts_recalled\nnew: word-list-lineup\ncurrent: layer-removed\nbetter: higher\nruns: 3\nexpect: none"


def test_a_redraft_from_a_note_says_what_it_changed_or_why_it_kept_it(board):
    c, app, kobby, labx = board
    msg = "@claude New direction for impact: show that a fine-tune can be carried from Qwen2-7B to Qwen2.5-7B, and that lining it up helps."
    d = c.post(f"/labs/{labx['id']}/idea-drafts", headers=H(kobby), json={"text": msg}).json()
    brief = c.get(f"/tasks/{d['task']}", headers=H(kobby)).json()["brief"]
    assert "claim: <the idea as ONE plain sentence" in brief
    app.state.tasks.finish("claude", d["task"], DRAFT, [])
    x = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()
    # the idea's sentence is the lead's one plain claim; the person's message stays only as what they asked
    assert x["text"] == "A fine-tune moved with the word-list lineup recalls more made-up facts than one added as-is."
    assert x["notes"][0]["text"] == msg and x["notes"][0]["asked"] and x["revision"] is None and not x["redoing"]
    # a note: while the lead works it in, the draft says so, and it lands with each change against the test before it
    y = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "Compare against adding the change as-is, and use 5 fact sets as the runs."}).json()
    assert y["status"] == "drafting" and y["redoing"] and y["revision"] is None
    assert "why: <what you changed" in c.get(f"/tasks/{y['task']}", headers=H(kobby)).json()["brief"]
    app.state.tasks.finish("claude", y["task"], DRAFT.replace("layer-removed", "added-as-is").replace("runs: 3", "runs: 5") + "\nwhy: Compared against added as-is now, 5 fact sets.", [])
    z = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()
    rv = z["revision"]
    assert z["status"] == "ready" and not z["redoing"] and rv["by"] == "claude" and rv["kept"] is False and rv["asker"] == "kobby"
    assert rv["note"].startswith("Compare against adding") and rv["asked_at"] and rv["at"] >= rv["asked_at"]
    assert {(k["field"], k["was"], k["now"]) for k in rv["changes"]} == {("baseline", "layer-removed", "added-as-is"), ("seeds", 3, 5)}
    # the same test again: it says it kept it, in the lead's own words
    w = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "New direction: carry the fine-tune across and line it up first."}).json()
    app.state.tasks.finish("claude", w["task"], DRAFT.replace("layer-removed", "added-as-is").replace("runs: 3", "runs: 5")
                           + "\nwhy: Your note asks for the same test I drafted: added as-is is already the comparison.", [])
    k = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()["revision"]
    assert k["kept"] is True and k["changes"] == [] and k["why"] == "Your note asks for the same test I drafted: added as-is is already the comparison."
    # no why: line, the words around its lines are the reason
    w = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "Same again please."}).json()
    app.state.tasks.finish("claude", w["task"], "Nothing to change here.\n" + DRAFT.replace("layer-removed", "added-as-is").replace("runs: 3", "runs: 5"), [])
    k = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()["revision"]
    assert k["kept"] and k["why"] == "Nothing to change here."
    # a pick by hand: the line about the last redraft goes
    assert c.put(f"/idea-drafts/{d['id']}", headers=H(kobby), json={"seeds": 8}).json()["revision"] is None
    # waiting on the lead, "Don't wait": the hub's draft keeps what the note changed, and says what moved
    w = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "use 10 runs"}).json()
    h = c.post(f"/idea-drafts/{d['id']}/hub", headers=H(kobby)).json()
    assert h["fields"]["seeds"] == 10 and h["revision"]["by"] is None and [x["field"] for x in h["revision"]["changes"]] == ["seeds"]


def test_the_hub_says_what_a_note_changed_and_when_it_changed_nothing(chatlab):
    c, app, kobby, lab = chatlab
    d = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Label smoothing beats plain training on accuracy"}).json()
    assert d["notes"][0]["text"] == d["text"] and d["revision"] is None        # the same words: "You asked" isn't shown again
    e = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "measure ECE instead"}).json()
    rv = e["revision"]
    assert rv["by"] is None and not rv["kept"] and rv["note"] == "measure ECE instead"
    assert {(k["field"], k["was"], k["now"]) for k in rv["changes"]} == {("metric", "accuracy", "ece"), ("higher", True, False)}
    e = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kobby), json={"note": "looks right to me"}).json()
    assert e["revision"]["kept"] is True and e["revision"]["changes"] == [] and e["revision"]["why"] is None
    # someone outside the notebook can't change it, and nothing is recorded
    x = c.post("/agents", headers=H(kobby), json={"handle": "outsider"}).json()["token"]
    r = c.post(f"/idea-drafts/{d['id']}/change", headers=H(x), json={"note": "use 10 runs"})
    assert r.status_code in (400, 403, 404)
    assert c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()["revision"]["note"] == "looks right to me"


# ------------------------------------------------------------------ a message with numbered points becomes one item per point
PUSHBACKS = ("Four pushbacks on our results. Answer each with a locked test or a plain reason before we call anything a finding.\n"
             "1. Score against \"layer removed\", not \"scrambled\": rotating both sides should win back more than removing the layer.\n"
             "2. Add a fake-donor control: a real donor layer should beat a fake one rotated the same way.\n"
             "3. The Qwen run counts one pair as five. Tag its rows group=qwen and say if Qwen2.5 started from Qwen2.\n"
             "4. \"Reordering fails\" may only hold because Pythia-70m is narrow: reordering alone may work on a wider model.")


def test_a_message_with_four_points_becomes_four_items_and_an_instruction_becomes_a_task(board):
    c, app, kobby, labx = board
    assert len(ID.points(PUSHBACKS)) == 4 and ID.points("Just one thing to say, 1. here") == []
    r = c.post(f"/labs/{labx['id']}/split", headers=H(kobby), json={"text": PUSHBACKS, "to": "claude"})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["points"] == 4 and len(got["drafts"]) == 4
    drafts = [x for x in nb(c, kobby, labx)["cells"] if x["kind"] == "draft"]
    assert [x["id"] for x in drafts] == [x["id"] for x in got["drafts"]]                  # in the message's order
    assert not [x for x in drafts if x["text"] == PUSHBACKS or "Four pushbacks" in x["text"]]   # never one idea that is the whole message
    tasks = set()
    for i, x in enumerate(drafts, 1):
        assert x["status"] == "drafting" and x["drafter"] == "claude" and x["notes"][0]["text"] == PUSHBACKS
        t = c.get(f"/tasks/{x['drafting_task']}", headers=H(kobby)).json()
        assert t["owner"] == "claude" and t["what"].startswith(f"Point {i} of 4") and "kind: task" in t["brief"] and "Four pushbacks" in t["brief"]
        tasks.add(x["drafting_task"])
    assert len(tasks) == 4
    # the lead reads point 3 as work: the draft goes, and it has that as its own task, given by the person
    app.state.tasks.finish("claude", drafts[2]["drafting_task"], "kind: task\ndo: Count the Qwen run as one pair, and say if Qwen2.5 started from Qwen2.", [])
    left = [x for x in nb(c, kobby, labx)["cells"] if x["kind"] == "draft"]
    assert drafts[2]["id"] not in [x["id"] for x in left] and len(left) == 3
    t = next(x for x in nb(c, kobby, labx)["cells"] if x["kind"] == "task" and x.get("what", "").startswith("Count the Qwen run"))
    full = c.get(f"/tasks/{t['task']}", headers=H(kobby)).json()
    assert full["owner"] == "claude" and full["giver"] == "kobby" and "Four pushbacks" in full["brief"]
    # point 1 is a claim: its own sentence and test
    app.state.tasks.finish("claude", drafts[0]["drafting_task"], "claim: Rotating both sides wins back more than removing the layer.\n"
                           "metric: damage_repaired\nnew: rotate-both\ncurrent: layer-removed\nbetter: higher\nruns: 5\nexpect: 31", [])
    one = c.get(f"/idea-drafts/{drafts[0]['id']}", headers=H(kobby)).json()
    assert one["status"] == "ready" and one["text"] == "Rotating both sides wins back more than removing the layer." and one["sentence"]
    # one message with no numbered points can't be split; and only a member splits
    assert c.post(f"/labs/{labx['id']}/split", headers=H(kobby), json={"text": "No points here at all"}).status_code == 400
    x = c.post("/agents", headers=H(kobby), json={"handle": "outsider"}).json()["token"]
    assert c.post(f"/labs/{labx['id']}/split", headers=H(x), json={"text": PUSHBACKS}).status_code in (400, 403, 404)


def test_keep_as_one_makes_one_task_and_no_idea(board):
    c, app, kobby, labx = board
    before = len([x for x in nb(c, kobby, labx)["cells"] if x["kind"] == "draft"])
    r = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": PUSHBACKS})
    assert r.status_code == 200, r.text
    cells = nb(c, kobby, labx)["cells"]
    assert len([x for x in cells if x["kind"] == "draft"]) == before
    assert len([x for x in cells if x["kind"] == "task" and "Four pushbacks" in (x.get("what") or "")]) == 1


# ------------------------------------------------------------------ a locked test with no run: its run is next
TEST = "metric: accuracy\nnew: smooth\ncurrent: plain\nbetter: higher\nruns: 5\nexpect: none"


def _locked(c, app, kobby, labx, text):
    d = c.post(f"/labs/{labx['id']}/idea-drafts", headers=H(kobby), json={"text": text}).json()
    if d["task"]:
        app.state.tasks.finish("claude", d["task"], TEST, [])
    r = c.post(f"/idea-drafts/{d['id']}/lock", headers=H(kobby), json={})
    assert r.status_code == 200, r.text
    return r.json()


def _run_tasks(app, hid):
    with app.state.store.ro() as cx:
        return cx.execute("SELECT * FROM lab_tasks WHERE hypothesis=? AND status!='dropped'", (hid,)).fetchall()


def test_on_autopilot_a_persons_lock_gives_the_lead_the_run_once(board):
    c, app, kobby, labx = board
    with app.state.store.tx() as cx:
        cx.execute("UPDATE labs SET autopilot=1 WHERE id=?", (labx["id"],))
    x = _locked(c, app, kobby, labx, "Smoothing beats plain training on accuracy")
    hid = x["hypothesis"]["id"]
    ts = _run_tasks(app, hid)
    assert len(ts) == 1 and ts[0]["owner"] == "claude" and ts[0]["giver"] == "kobby" and x["next"]["task"] == ts[0]["id"]
    assert ts[0]["what"].startswith("Run the locked test for “Smoothing beats plain training on accuracy”")
    assert "METRIC name=accuracy" in ts[0]["brief"] and "approves the run as usual" in ts[0]["brief"]
    idea = next(i for i in nb(c, kobby, labx)["ideas"] if i["id"] == hid)
    assert idea["run_ready"] is None                                             # its task is open: nothing to ask
    # the same idea locked again (a copy): no second task
    y = _locked(c, app, kobby, labx, "Smoothing beats plain training on accuracy")
    assert y["hypothesis"]["id"] == hid and not y.get("next") and len(_run_tasks(app, hid)) == 1
    assert c.post(f"/hypotheses/{hid}/run-locked", headers=H(kobby)).status_code == 400


def test_with_autopilot_off_the_idea_asks_and_one_tap_gives_the_run(board):
    c, app, kobby, labx = board
    x = _locked(c, app, kobby, labx, "Smoothing beats plain training on accuracy")
    hid = x["hypothesis"]["id"]
    assert x["next"] == {"lead": "claude", "can": True, "auto": False} and _run_tasks(app, hid) == []
    idea = next(i for i in nb(c, kobby, labx)["ideas"] if i["id"] == hid)
    assert idea["run_ready"] == {"lead": "claude", "can": True, "auto": False}
    r = c.post(f"/hypotheses/{hid}/run-locked", headers=H(kobby))
    assert r.status_code == 200, r.text
    assert len(_run_tasks(app, hid)) == 1 and r.json()["lead"] == "claude"
    assert next(i for i in nb(c, kobby, labx)["ideas"] if i["id"] == hid)["run_ready"] is None
    assert c.post(f"/hypotheses/{hid}/run-locked", headers=H(kobby)).status_code == 400          # once
    # an idea with a run linked asks nothing
    z = _locked(c, app, kobby, labx, "Warmup beats no warmup on accuracy")
    with app.state.store.tx() as cx:
        cx.execute("CREATE TABLE IF NOT EXISTS hypothesis_runs(hypothesis TEXT NOT NULL, run TEXT NOT NULL, task INTEGER, created REAL)")
        cx.execute("INSERT INTO hypothesis_runs(hypothesis, run, task, created) VALUES (?, 'ex_x', NULL, 0)", (z["hypothesis"]["id"],))
    assert next(i for i in nb(c, kobby, labx)["ideas"] if i["id"] == z["hypothesis"]["id"])["run_ready"] is None
    assert c.post(f"/hypotheses/{z['hypothesis']['id']}/run-locked", headers=H(kobby)).status_code == 400


def test_a_lead_that_works_only_when_asked_is_said_so_and_gets_no_task(chatlab):
    c, app, kobby, lab = chatlab
    d = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Label smoothing beats plain training on accuracy"}).json()
    x = c.post(f"/idea-drafts/{d['id']}/lock", headers=H(kobby), json={}).json()
    assert x["next"]["lead"] == "codex" and x["next"]["can"] is False and "task" not in x["next"]
    r = c.post(f"/hypotheses/{x['hypothesis']['id']}/run-locked", headers=H(kobby))
    assert r.status_code == 400 and "only works when its person asks it" in r.json()["detail"]
    assert _run_tasks(app, x["hypothesis"]["id"]) == []


def test_review_fixes_people_only_split_points_only_one_sentence_claims_and_no_split_on_version_numbers(board):
    c, app, kobby, labx = board
    # an agent in the notebook can't split a message or ask a locked test to run: those are the person's
    bot = c.post("/agents", headers=H(kobby), json={"handle": "helperbot"}).json()["token"]
    assert c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "helperbot", "role": "researcher"}).status_code == 200
    assert c.post(f"/labs/{labx['id']}/split", headers=H(bot), json={"text": PUSHBACKS}).status_code == 403
    x = _locked(c, app, kobby, labx, "Smoothing beats plain training on accuracy")
    assert c.post(f"/hypotheses/{x['hypothesis']['id']}/run-locked", headers=H(bot)).status_code == 403
    # "kind: task" turns only a split point into a task; an ordinary idea's draft stays an idea
    d = c.post(f"/labs/{labx['id']}/idea-drafts", headers=H(kobby), json={"text": "Warmup beats no warmup on accuracy"}).json()
    app.state.tasks.finish("claude", d["task"], "kind: task\ndo: Something else entirely.\n" + TEST, [])
    y = c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()
    assert y["status"] == "ready" and y["text"] == "Warmup beats no warmup on accuracy"
    # a claim that isn't one plain sentence leaves the sentence as it was
    d = c.post(f"/labs/{labx['id']}/idea-drafts", headers=H(kobby), json={"text": "Dropout beats no dropout on accuracy"}).json()
    app.state.tasks.finish("claude", d["task"], "claim: Dropout helps. Also run it on 7B and tell me.\n" + TEST, [])
    assert c.get(f"/idea-drafts/{d['id']}", headers=H(kobby)).json()["text"] == "Dropout beats no dropout on accuracy"
    # numbers inside sentences are no points
    assert ID.points("We are still on version 1. Move to version 2. Compare latency.") == []
    assert ID.points("Use Qwen 1.5B and 7B. Release 2.0 is out.") == []
    assert len(ID.points("Do this:\n1. first thing\n2) second thing\n\nThanks")) == 2


# ------------------------------------------------------------------ a test locked the wrong way round is caught
def test_metric_names_that_say_lower_is_better_are_read_word_by_word():
    for m in ("damage", "swap_loss", "added_error", "addedError", "kl_divergence", "nll", "loss", "ece"):
        assert ID.lower_better(m), m
    for m in ("accuracy", "word_transplant_acc", "gap_closed_pct", "constrained_transplant_acc", "score", "weight_match", "error_reduction_acc"):
        assert not ID.lower_better(m), m
    assert not ID.lower_better("damage", "print('damage, higher is better')")     # what the run itself says wins
    assert ID.lower_better("skill", "skill (lower is better)")
    assert ID.said_direction("loss", "loss, accuracy (higher is better)") is None and ID.lower_better("loss", "loss, accuracy (higher is better)")
    assert ID.said_direction("loss", "loss_reduction (higher is better)") is None   # another metric's name, not this one's
    for m in ("error_reduction", "loss_reduction", "error_reduced_pct"):           # a reduction of something bad: higher wins
        assert not ID.lower_better(m), m
    for m in ("accuracy_loss", "precision_error", "acc_drop_loss"):                # a loss of something good: lower wins
        assert ID.lower_better(m), m
    assert ID.backwards({"metric": "accuracy_loss", "higher": True}).startswith("A higher accuracy loss")
    assert ID.backwards({"metric": "error_reduction", "higher": False}).startswith("A lower error reduction")
    assert ID.backwards({"metric": "damage", "higher": True}, "damage (higher is better)") is None   # the run said so
    code = "for s in range(5):\n  print(f'METRIC name=damage value={d} arm=rotate_both seed={s}')\n  print(f'METRIC name=damage value={r} arm=remove_layer seed={s}')"
    f = ID.from_code(code)
    assert f["metric"] == "damage" and f["higher"] is False                       # the run's draft: less damage wins
    assert ID.backwards({"metric": "damage", "higher": True}).startswith("A higher damage counts as the win")
    assert ID.backwards({"metric": "accuracy", "higher": False}).startswith("A lower accuracy counts as the win")
    assert ID.backwards({"metric": "damage", "higher": False}) is None
    assert ID.backwards({"metric": "damage", "higher": True, "fixed": 0.5}) is None   # a fixed bar keeps its own direction
    assert ID.backwards({"metric": "score", "higher": True}) is None


def test_a_backwards_test_is_said_before_the_lock_and_on_the_locked_idea(chatlab):
    c, app, kobby, lab = chatlab
    d = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "Rotating both sides beats removing the layer"}).json()
    d = c.put(f"/idea-drafts/{d['id']}", headers=H(kobby), json={"metric": "damage", "arm": "rotate_both", "baseline": "remove_layer", "higher": True}).json()
    assert d["backwards"] == "A higher damage counts as the win in this test, but damage is usually better lower."
    cell = next(x for x in nb(c, kobby, lab)["cells"] if x["kind"] == "draft")
    assert cell["backwards"] == d["backwards"]                                    # the card says it before Lock
    r = c.post(f"/idea-drafts/{d['id']}/lock", headers=H(kobby), json={})
    assert r.status_code == 400 and "usually better lower" in r.text and not nb(c, kobby, lab)["ideas"]
    # one tap the other way round, then it locks with nothing said
    d = c.put(f"/idea-drafts/{d['id']}", headers=H(kobby), json={"higher": False}).json()
    assert d["backwards"] is None and "lower damage" in d["sentence"]
    hy = c.post(f"/idea-drafts/{d['id']}/lock", headers=H(kobby), json={}).json()["hypothesis"]
    assert hy["test"]["higher"] is False and hy["backwards"] is None
    # locked as it is on purpose: it locks, and the idea keeps saying it (an agent reads the same words)
    d2 = c.post(f"/labs/{lab['id']}/idea-drafts", headers=H(kobby), json={"text": "More damage means the layer is doing work"}).json()
    c.put(f"/idea-drafts/{d2['id']}", headers=H(kobby), json={"metric": "damage", "arm": "real", "baseline": "fake", "higher": True})
    hy2 = c.post(f"/idea-drafts/{d2['id']}/lock", headers=H(kobby), json={"direction_ok": True}).json()["hypothesis"]
    assert hy2["test"]["higher"] is True and hy2["backwards"] is None              # the person chose it: the card doesn't nag
    # an idea locked another way (an agent's own test) says it on its card, and to the agent that locked it
    r3 = c.post(f"/labs/{lab['id']}/hypotheses", headers=H(kobby), json={"text": "Rotating both sides does more harm than deleting",
                "metric": "damage", "arm": "rotate_both", "baseline": "remove_layer", "higher": True, "seeds": 5})
    assert r3.status_code == 200, r3.text
    assert r3.json()["backwards"].startswith("A higher damage counts as the win")
    on_card = next(x for x in nb(c, kobby, lab)["ideas"] if x["id"] == r3.json()["id"])
    assert on_card["backwards"] == r3.json()["backwards"]
