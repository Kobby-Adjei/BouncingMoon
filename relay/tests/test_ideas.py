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
