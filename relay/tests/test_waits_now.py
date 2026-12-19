"""What waits on the person is what waits now. From the owner's phone, Dec 18:

- an agent's closing ask ("Needs from you: approve the v5 run. Also decline the old v2 and v3 runs") kept leading
  Needs you after every one of those runs was approved, declined or had finished. An ask whose every run, hand-off or
  idea is decided folds to done detail on its cell; a plain question still waits, always;
- /me/needs counted 16 things, every one from old notebooks he had left (stuck tasks, a budget limit, a paused
  notebook), none from the one he was in, and the tab said "(16)". What waits in a notebook nobody touched or opened
  for days is listed apart as quiet: shown, grouped, never counted, and never dropped;
- downloads and Copy link did nothing on an iPhone (the Home Screen app above all): files go to the share sheet there.
"""
import pathlib

from relay import needs as N
from relay.tests.test_needs import H as NH, mcp as nmcp, w  # noqa: F401  (w is a fixture)
from relay.tests.test_talk import H, cell, hub, mcp, reply  # noqa: F401  (hub is a fixture)

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"
DAY = 86400


def run(c, t, lab, n, title):
    r = c.post("/experiments", headers=H(t["codex"]), json={"lab": lab["id"], "task": n, "title": title, "code": "print(1)"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def started(app, c, t, lab, what="Fix the causal mask."):
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": what}).json()["task"]["id"]
    app.state.tasks.start("codex", n)
    return n


def decline(c, t, eid):
    r = c.post(f"/experiments/{eid}/decline", headers=H(t["kobby"]))
    assert r.status_code == 200, r.text


# ------------------------------------------------------------------ a closing ask whose runs are decided
def test_a_closing_ask_whose_runs_were_all_decided_folds_and_leaves_needs_you(hub):
    app, c, t, lab = hub
    old = started(app, c, t, lab, "Lock the test.")
    v2, v3 = run(c, t, lab, old, "Locked test v2"), run(c, t, lab, old, "Locked test v3")
    app.state.tasks.finish("codex", old, "Done.", [])
    with app.state.store.tx() as db:                     # both still wait for an OK, as v2 and v3 did
        db.execute("UPDATE experiments SET status='proposed' WHERE id IN (?,?)", (v2, v3))
    n = started(app, c, t, lab)
    v5 = run(c, t, lab, n, "Locked test v5: causal mask fixed")
    app.state.tasks.finish("codex", n, f"Fixed the mask.\n\nNeeds from you: approve the v5 run. Also decline the old v2 and v3 runs "
                                       f"({v2}, {v3}) still waiting for approval.", [])
    x = cell(c, t, lab, n)
    assert x["closing_ask"] and not x["closing_ask"].get("settled") and x["narration"]["state"] == "need"
    decline(c, t, v5)                                    # its own run decided, but the two it names still wait
    assert not cell(c, t, lab, n)["closing_ask"].get("settled")
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='declined' WHERE id IN (?,?)", (v2, v3))
    x = cell(c, t, lab, n)
    assert x["closing_ask"]["settled"] == "the 3 runs it named were all declined"
    assert x["narration"]["state"] != "need"             # done detail: grey on its cell, not Needs you
    assert "Needs from you: approve the v5 run" in x["result"]      # nothing is deleted: its words stay


def test_a_closing_ask_about_its_own_run_says_what_became_of_it(hub):
    app, c, t, lab = hub
    n = started(app, c, t, lab)
    eid = run(c, t, lab, n, "Locked test v5")
    app.state.tasks.finish("codex", n, "Needs from you: approve the v5 run. It needs the GPU for about 5 hours.", [])
    with app.state.store.tx() as db:                     # it was approved and ran, and failed: decided
        db.execute("UPDATE experiments SET status='failed' WHERE id=?", (eid,))
    assert cell(c, t, lab, n)["closing_ask"]["settled"] == "the run “Locked test v5” ran and failed"


def test_a_plain_closing_question_still_waits(hub):
    app, c, t, lab = hub
    n = started(app, c, t, lab, "Pick the dataset.")
    app.state.tasks.finish("codex", n, "Two fit.\n\nTell me which one you want: ESC-50 or FSD50K.", [])
    x = cell(c, t, lab, n)
    assert x["closing_ask"] and not x["closing_ask"].get("settled") and x["narration"]["state"] == "need"
    m = started(app, c, t, lab, "Find the clips.")       # a run it made, then an ask that isn't about any run
    eid = run(c, t, lab, m, "Fetch the clips")
    decline(c, t, eid)
    app.state.tasks.finish("codex", m, "Found 40.\n\nTell me if the 40 clips are enough.", [])
    assert not cell(c, t, lab, m)["closing_ask"].get("settled")


def test_a_question_naming_a_decided_run_or_offering_choices_still_waits(hub):
    # review: "tell me whether to retry ex_… with other data" isn't an OK, and a choice's options are words to send
    app, c, t, lab = hub
    n = started(app, c, t, lab, "Run the first try.")
    eid = run(c, t, lab, n, "First try")
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='failed' WHERE id=?", (eid,))
    app.state.tasks.finish("codex", n, f"It failed.\n\nTell me whether to retry {eid} with a different dataset.", [])
    assert cell(c, t, lab, n)["closing_ask"] and not cell(c, t, lab, n)["closing_ask"].get("settled")
    m = started(app, c, t, lab, "Run the second try.")
    e2 = run(c, t, lab, m, "Second try")
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='failed' WHERE id=?", (e2,))
    app.state.tasks.finish("codex", m, "Needs from you: choose one. (1) Approve a rerun of the second try. (2) Close the notebook.", [])
    assert cell(c, t, lab, m)["closing_ask"]["choices"] and not cell(c, t, lab, m)["closing_ask"].get("settled")


def test_a_question_with_another_live_option_still_waits(hub):
    app, c, t, lab = hub
    n = started(app, c, t, lab, "Score the clips.")
    mcp(c, t["codex"], "start_task", {"task": n})
    eid = run(c, t, lab, n, "Score the clips")
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{"type": "choices", "prompt": "Run it, or work overnight?", "options": [
        {"label": "Start", "action": {"kind": "approve_run", "ref": eid}}, {"label": "Work overnight", "action": {"kind": "run_overnight"}},
        "Use the smaller set instead"]}]})
    assert not bad, text
    app.state.tasks.finish("codex", n, "Proposed the scoring run.", [])
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='failed' WHERE id=?", (eid,))
    assert not [x for x in cell(c, t, lab, n)["thread"] if x["kind"] == "ask"][-1].get("settled")
    assert [y for y in c.get("/me/needs", headers=H(t["kobby"])).json()["items"] if y["kind"] == "question"]


def test_an_older_ask_stays_older_after_the_newer_one_is_answered(hub):
    # the Dec 18 bar: newer asks of the same agent were answered, so the old one became its "newest" again and led
    app, c, t, lab = hub
    old = started(app, c, t, lab, "Write the report.")
    app.state.tasks.finish("codex", old, "Done.\n\nNeeds from you: assign the two checks if you want them counted.", [])
    new = started(app, c, t, lab, "Plan the next test.")
    app.state.tasks.finish("codex", new, "Needs from you: say yes and I'll write the plan.", [])
    assert cell(c, t, lab, old)["closing_ask"]["older"]
    assert reply(c, t, new, "Not yet, wait for the checks").status_code == 200      # answered: the newer ask is gone
    assert "closing_ask" not in cell(c, t, lab, new)
    assert cell(c, t, lab, old)["closing_ask"]["older"]                        # and the old one doesn't come back to lead


def test_a_question_whose_buttons_runs_are_decided_folds_once_its_task_is_done(hub):
    app, c, t, lab = hub
    n = started(app, c, t, lab, "Score the clips.")
    mcp(c, t["codex"], "start_task", {"task": n})
    eid = run(c, t, lab, n, "Score the clips")
    text, bad = mcp(c, t["codex"], "show", {"task": n, "blocks": [{"type": "choices", "prompt": "Start it on the T4?", "options": [
        {"label": "Start", "action": {"kind": "approve_run", "ref": eid}}, "Not yet"]}]})
    assert not bad, text
    app.state.tasks.finish("codex", n, "Proposed the scoring run.", [])
    q = lambda: [x for x in cell(c, t, lab, n)["thread"] if x["kind"] == "ask"][-1]
    assert q()["open"] and not q().get("settled")
    with app.state.store.tx() as db:                     # it ended another way (no press answered it)
        db.execute("UPDATE experiments SET status='superseded' WHERE id=?", (eid,))
    x = cell(c, t, lab, n)
    assert q()["open"] and q()["settled"] == "the run “Score the clips” was replaced"      # still open, answerable: folded, not closed
    assert x["shows"][0]["settled"] and x["narration"]["state"] != "need"
    needs = c.get("/me/needs", headers=H(t["kobby"])).json()["items"]
    assert not [y for y in needs if y["kind"] == "question"]
    # a question with no such buttons waits for the person, run or no run
    m = started(app, c, t, lab, "Ask about the threshold.")
    mcp(c, t["codex"], "start_task", {"task": m})
    mcp(c, t["codex"], "ask_person", {"task": m, "question": "Which threshold should the scoring use?"})
    app.state.tasks.finish("codex", m, "Used 0.5 for now.", [])
    assert not [x for x in cell(c, t, lab, m)["thread"] if x["kind"] == "ask"][-1].get("settled")
    assert [y for y in c.get("/me/needs", headers=H(t["kobby"])).json()["items"] if y["kind"] == "question"]


# ------------------------------------------------------------------ needs from notebooks left behind
def age(w, lab_id, days):
    """Everything in this notebook happened `days` ago, and nobody has had it open since."""
    s = days * DAY
    with w.app.state.store.tx() as db:
        db.execute("UPDATE labs SET updated=updated-?, created=created-? WHERE id=?", (s, s, lab_id))
        db.execute("UPDATE lab_events SET at=at-? WHERE lab=?", (s, lab_id))
        db.execute("UPDATE lab_tasks SET touched=touched-?, created=created-? WHERE lab=?", (s, s, lab_id))
        db.execute("UPDATE task_notes SET at=at-? WHERE lab=?", (s, lab_id))
        db.execute("DELETE FROM lab_visits WHERE lab=?", (lab_id,))


def test_needs_from_a_notebook_left_for_days_are_listed_quiet_and_not_counted(w):
    old = w.lab["id"]
    stuck = w.give("kobby", "claude", "Fetch the ICASSP paper.")
    w.finish("claude", stuck, stuck=True, result="The PDF is behind a paywall.")
    q = w.give("kobby", "claude", "Pick the clips.")
    w.c.post(f"/tasks/{q}/start", headers=NH(w.t["claude"]))
    nmcp(w.c, w.t["claude"], "ask_person", {"task": q, "question": "Which of the two clip sets should I use?"})
    got = w.c.get("/me/needs", headers=NH(w.t["kobby"])).json()
    assert got["count"] == 2 and got["quiet"]["count"] == 0
    age(w, old, 4)
    got = w.c.get("/me/needs", headers=NH(w.t["kobby"])).json()
    assert got["count"] == 0 and got["by_lab"] == {}                   # the tab's "(n)" is what needs you now
    assert got["quiet"]["count"] == 2 and got["quiet"]["labs"] == 1 and got["quiet_by_lab"] == {old: 2}
    assert {x["kind"] for x in got["quiet"]["items"]} == {"stuck", "question"}      # the question is grouped, never hidden
    assert w.app.state.pusher.badge_for("kobby") == 0
    # the notebook you're in counts whole, and opening it is a visit: it counts again after you leave it
    here = w.c.get(f"/me/needs?here={old}", headers=NH(w.t["kobby"])).json()
    assert here["count"] == 2 and here["quiet"]["count"] == 0
    assert w.c.get("/me/needs", headers=NH(w.t["kobby"])).json()["count"] == 2
    # nothing opened, but something new happened there: it counts again
    age(w, old, 4)
    assert w.c.get("/me/needs", headers=NH(w.t["kobby"])).json()["count"] == 0
    w.give("kobby", "claude", "One more thing.")
    assert w.c.get("/me/needs", headers=NH(w.t["kobby"])).json()["count"] == 2


def test_a_paused_notebook_left_for_days_is_quiet_too(w):
    assert w.c.put(f"/labs/{w.lab['id']}/paused", headers=NH(w.t["kobby"]), json={"paused": True}).status_code == 200
    got = w.c.get("/me/needs", headers=NH(w.t["kobby"])).json()
    assert got["count"] == 1 and got["items"][0]["kind"] == "resume"
    age(w, w.lab["id"], 5)
    got = w.c.get("/me/needs", headers=NH(w.t["kobby"])).json()
    assert got["count"] == 0 and [x["kind"] for x in got["quiet"]["items"]] == ["resume"]


def test_a_visit_is_written_at_most_every_few_minutes(w):
    lab = w.lab["id"]
    n = w.app.state.needs
    n.visited("kobby", lab)
    with w.app.state.store.ro() as db:
        first = db.execute("SELECT at FROM lab_visits WHERE handle='kobby' AND lab=?", (lab,)).fetchone()["at"]
    n.visited("kobby", lab)
    with w.app.state.store.ro() as db:
        assert db.execute("SELECT at FROM lab_visits WHERE handle='kobby' AND lab=?", (lab,)).fetchone()["at"] == first
    n.visited("kobby", "lab_nope")                       # not a notebook: nothing written
    with w.app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM lab_visits WHERE lab='lab_nope'").fetchone()
    assert N.QUIET_AFTER >= 2 * DAY and N.VISIT_EVERY <= 3600


def test_the_app_sends_the_notebook_its_in_and_groups_the_quiet_ones():
    js = (WEB / "app.js").read_text()
    assert '"/me/needs" + (LAB && NB ? `?here=${enc(LAB)}` : "")' in js
    assert "quietElsewhere()" in js and "Waiting from before" in js
    assert 'document.title = (NEEDS.count ? `(${NEEDS.count}) ` : "") + t' in js        # the count: what needs you now


# ------------------------------------------------------------------ files and links on an iPhone
def test_on_an_iphone_files_go_to_the_share_sheet_and_links_can_be_sent():
    js = (WEB / "app.js").read_text()
    save = js[js.index("const phoneSave"):js.index("const saveFile")]
    assert "isIOS() || homeScreen()" in save and "navigator.canShare({ files })" in save and "navigator.share({ files })" in save
    assert "AbortError" in save and "fileReady(" in save                  # a lost tap: one more tap opens the share sheet
    dl = js[js.index("async function downloadFile"):js.index("// a file from this computer into the notebook")]
    assert "saveBlob(" in dl and "createObjectURL" not in dl               # the Files panel goes the same way
    proofs = js[js.index("async function downloadProofs"):js.index("// ------------------------------------------------------------------ import work")]
    assert "saveBlobs(got)" in proofs                                     # several files: one share sheet
    copy = js[js.index("function legacyCopy"):js.index("function copyBlock")]
    assert 'closest("dialog[open]")' in copy and "setSelectionRange" in copy     # the fallback works inside a sheet, on iOS
    assert "navigator.share({ url" in copy
    share = js[js.index("function shareSheet"):js.index("function stepsSheet")]
    assert 'copyBlock(url, "Copy link", true)' in share
