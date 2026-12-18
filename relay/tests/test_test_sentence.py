"""A test the hub drafted from a run reads as one sentence you change part by part, in the run's own words.

From lab_beddd498f4 (Dec 18): the hub drafted "idea L gets a higher aligned_weight_corr than current" from claudebob's
METRIC lines, then showed a form of raw fields (new L, current, metric, runs 5, expect…). Now the draft carries what each
part may be (the run's own arms and metrics), the words a person reads for each name (what the drafter said, else what
the run's code says, else the name humanised), a gloss of the metric, and a test may be against a fixed bar. The names
are still what gets locked, through the same PUT and the same rules (hypotheses.propose).
"""
import pytest
from fastapi.testclient import TestClient

from relay import ideas as ID
from relay.hub import create_app
from relay.tests.test_hosted import H

ADMIN = "sentence-admin"
CODE = '''# L: rotation, P: reordering only
ARMS = {"L": "rotation", "P": "reordering only"}
# aligned_weight_corr: how alike two layers' weights are after lining up. 1 is identical, 0 is chance.
print("METRIC name=aligned_weight_corr value=0.41 seed=0 arm=L")
print("METRIC name=aligned_weight_corr value=0.2 seed=0 arm=P")
'''


@pytest.fixture
def drafted(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do two copies share one structure?",
                                                "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    r = c.post("/experiments", headers=H(bob), json={"thread": lab["thread"], "title": "Rotation against reordering", "minutes": 5, "code": CODE})
    assert r.status_code == 200, r.text
    d = next(k for k in c.get(f"/labs/{lab['id']}/notebook", headers=H(kob)).json()["cells"] if k["kind"] == "draft")
    return c, app, kob, lab, d


def test_a_run_draft_carries_its_choices_in_the_runs_own_words(drafted):
    c, app, kob, lab, d = drafted
    assert d["fields"]["arm"] == "L" and d["fields"]["baseline"] == "P" and d["fields"]["metric"] == "aligned_weight_corr"
    assert d["choices"] == {"metrics": ["aligned_weight_corr"], "arms": ["L", "P"]}
    assert d["words"] == {"aligned_weight_corr": "aligned weight corr", "L": "rotation", "P": "reordering only"}
    assert d["gloss"] == "how alike two layers' weights are after lining up. 1 is identical, 0 is chance"
    assert d["text"].startswith("rotation gets a higher aligned weight corr than reordering only")     # never a bare "L"


def test_each_part_changes_through_the_same_put_and_a_fixed_bar_locks_as_one(drafted):
    c, app, kob, lab, d = drafted
    put = lambda body: c.put(f"/idea-drafts/{d['id']}", headers=H(kob), json=body)
    x = put({"higher": False, "seeds": 8}).json()
    assert x["fields"]["higher"] is False and x["fields"]["seeds"] == 8
    assert x["text"].startswith("rotation gets a lower aligned weight corr than reordering only")    # the hub's words follow
    assert put({"seeds": 2}).status_code == 422                                                       # the same checks as before
    x = put({"fixed": 0.3}).json()
    assert x["fields"]["fixed"] == 0.3 and x["fields"]["baseline"] == "" and x["complete"]
    assert x["sentence"] == "It counts as true if L gets a lower aligned_weight_corr than a fixed bar of 0.3, over 8 runs."
    assert "than a fixed bar of 0.3" in x["text"]
    x = put({"baseline": "P"}).json()                                                                  # an arm again: the bar goes
    assert x["fields"]["fixed"] is None and x["fields"]["baseline"] == "P"
    assert put({"fixed": None}).status_code == 200
    put({"fixed": 0.3})
    r = c.post(f"/idea-drafts/{d['id']}/lock", headers=H(kob), json={"with_run": False})
    assert r.status_code == 200, r.text
    t = r.json()["hypothesis"]["test"]
    assert t["bar"] == 0.3 and t["baseline"] is None and t["arm"] == "L" and t["higher"] is False and t["seeds"] == 8


def test_a_bar_and_nothing_to_beat_is_refused(drafted):
    c, app, kob, lab, d = drafted
    c.put(f"/idea-drafts/{d['id']}", headers=H(kob), json={"fixed": 0.5})
    r = c.put(f"/idea-drafts/{d['id']}", headers=H(kob), json={"fixed": None})
    assert r.status_code == 400 and "Pick the way it should beat" in r.text


def test_ask_the_lead_to_change_it_gives_the_lead_the_note_even_when_the_hub_drafted_it(drafted):
    c, app, kob, lab, d = drafted
    assert d["drafter"] is None
    x = c.post(f"/idea-drafts/{d['id']}/change", headers=H(kob), json={"note": "Call the metric weight match", "to_lead": True}).json()
    assert x["drafter"] == "claudebob" and x["status"] == "drafting" and x["task"]
    with app.state.store.ro() as db:
        t = db.execute("SELECT owner, purpose, brief FROM lab_tasks WHERE id=?", (x["task"],)).fetchone()
    assert t["owner"] == "claudebob" and t["purpose"] == "draft_test" and "metric words" in t["brief"]


def test_the_drafter_may_give_plain_words_and_a_gloss():
    said = ID.parse_reply("metric: aligned_weight_corr\nnew: L\ncurrent: P\nbetter: higher\nruns: 5\nexpect: none\n"
                          "new words: rotation\ncurrent words: reordering only\nmetric words: weight match\n"
                          "metric means: how alike two layers' weights are after lining up")
    assert said["words"] == {"L": "rotation", "P": "reordering only", "aligned_weight_corr": "weight match"}
    assert said["gloss"] == "how alike two layers' weights are after lining up"
    f = ID.clean({**said, "higher": True, "seeds": 5})
    assert f["words"]["L"] == "rotation" and f["gloss"].startswith("how alike")
    assert ID.plain_words("", ["L", "x_y"], f["words"]) == {"L": "rotation", "x_y": "x y"}



def test_a_writer_who_left_the_notebook_no_longer_changes_or_locks_its_test(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    bob = c.post("/agents", headers=H(kob), json={"handle": "claudebob"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Shared inner structure", "question": "Do two copies share one structure?",
                                                "members": [{"handle": "claudebob", "role": "lead"}]}).json()
    assert c.post("/experiments", headers=H(bob), json={"thread": lab["thread"], "title": "Rotation", "minutes": 5, "code": CODE}).status_code == 200
    d = next(k for k in c.get(f"/labs/{lab['id']}/notebook", headers=H(kob)).json()["cells"] if k["kind"] == "draft")
    with app.state.store.tx() as db:
        db.execute("UPDATE idea_drafts SET by='claudebob' WHERE id=?", (d["id"],))
    assert c.put(f"/idea-drafts/{d['id']}", headers=H(bob), json={"seeds": 6}).status_code == 200     # its writer, while in it
    with app.state.store.tx() as db:
        db.execute("DELETE FROM lab_members WHERE lab=? AND handle='claudebob'", (lab["id"],))
    assert c.put(f"/idea-drafts/{d['id']}", headers=H(bob), json={"seeds": 8}).status_code in (400, 403, 404)
    assert c.post(f"/idea-drafts/{d['id']}/lock", headers=H(bob), json={}).status_code in (400, 403, 404)
    assert c.put(f"/idea-drafts/{d['id']}", headers=H(kob), json={"seeds": 8}).status_code == 200      # the head still may
