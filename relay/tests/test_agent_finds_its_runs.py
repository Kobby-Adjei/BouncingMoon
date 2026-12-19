"""From a real night (lab_beddd498f4, Dec 18): the lead couldn't open its own waiting run (listing the lab's 60 runs was
too big to load, and search skips runs that haven't run), so it asked the person to "paste the v2 id"; and it told the
person to reject its old version, not knowing stop_experiment withdraws a waiting run. Now the list is one line a run,
waiting ones first; that question is refused with the runs; and proposing again names the runs still waiting."""
from relay.talk import asks_run_id
from relay.tests.test_labs import hub, new_lab, tool  # noqa: F401  (hub is a fixture)

V1 = "Locked test: stitched GPT-2 layer inside Pythia-160m, real vs never-trained vs maps-only (5 pairs, 12 layers)"
V2 = "Locked test v2: stitched GPT-2 layer in Pythia-160m, equal-size maps, real vs never-trained vs maps-only"


def propose(c, t, lab, title, who="claude"):
    r = tool(c, t[who], "run_experiment", {"lab": lab["id"], "title": title, "code": "print(1)"})
    assert not r["isError"], r
    return r


def test_proposing_again_names_the_runs_still_waiting_and_how_to_withdraw_one(hub):
    c, t = hub
    lab = new_lab(c, t)
    propose(c, t, lab, V1)
    v1 = c.get("/experiments", params={"lab": lab["id"]}, headers=H(t["kobby"])).json()[0]["id"]
    said = propose(c, t, lab, V2)["content"][0]["text"]
    assert f"Your other runs still waiting for an OK: {v1} “{V1}”." in said and "withdraw the old one with stop_experiment" in said
    stopped = tool(c, t["claude"], "stop_experiment", {"id": v1})
    assert not stopped["isError"] and "stopped" in stopped["content"][0]["text"]
    said = propose(c, t, lab, "Something else entirely")["content"][0]["text"]
    assert V1 not in said and V2 in said                     # the withdrawn one isn't waiting any more


def test_the_lab_list_is_one_line_a_run_waiting_first_and_capped(hub):
    c, t = hub
    lab = new_lab(c, t)
    app = c.app
    with app.state.store.tx() as db:
        thread = db.execute("SELECT thread FROM labs WHERE id=?", (lab["id"],)).fetchone()[0]
        for i in range(40):
            db.execute("INSERT INTO experiments(id,thread,proposed_by,title,why,filename,code,preset,requirements,inputs,minutes,runner,"
                       "status,created,updated,approved_by,log) VALUES (?,?,'claude',?,'','main.py','print(1)','data','[]','[]',5,"
                       "'cloud','done',?,?,'kobby',?)", (f"ex_{i:010d}", thread, f"Old run {i}", i, i, "x" * 5000))
    propose(c, t, lab, V2)
    r = tool(c, t["claude"], "experiment_status", {"lab": lab["id"]})
    text = r["content"][0]["text"]
    lines = text.splitlines()
    assert V2 in lines[0] and "waiting for approval" in lines[0]          # the waiting run first
    assert "xxxxx" not in text and len(lines) == 1 + 25 + 1               # no logs; 25 finished; a line for the rest
    assert lines[-1] == "15 older runs not listed. Open any run with experiment_status and its id."
    assert "Old run 39" in lines[1]                                        # newest finished next


def test_asking_the_person_for_a_runs_id_in_other_words_is_refused_with_the_runs(hub):
    c, t = hub
    lab = new_lab(c, t)
    propose(c, t, lab, V2)
    assert asks_run_id("I can't open the v2 stitching run: the list is too big. Can you paste the v2 id?")
    assert asks_run_id("Could you give me the run's id?")
    assert not asks_run_id("Can you paste the dataset id you want me to use?")
    assert not asks_run_id("For this experiment, can you provide the dataset ID you want me to use?")
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Fix the stitching run."}).json()["task"]["id"]
    tool(c, t["claude"], "start_task", {"task": n})
    r = tool(c, t["claude"], "ask_person", {"task": n, "question": "I can't open the v2 stitching run. Can you paste the v2 id?",
                                            "options": ["I'll paste it"]})
    assert r["isError"] and "Don't ask a person for a run id" in r["content"][0]["text"] and V2 in r["content"][0]["text"]


def test_a_new_version_for_the_same_task_under_another_title_replaces_the_waiting_one(hub):
    """Dec 18: the lead proposed "Wikitext-fit control: …", found a bug, and proposed "Wikitext-fit control v2: …",
    "Replaces the first submission". Nothing linked them, so both waited for the person. Now the second replaces the first."""
    c, t = hub
    lab = new_lab(c, t)
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "claude", "what": "Run the control."}).json()["task"]["id"]
    tool(c, t["claude"], "start_task", {"task": n})

    def run(title, why=""):
        r = tool(c, t["claude"], "run_experiment", {"lab": lab["id"], "title": title, "code": "print(1)", "task": n, "why": why})
        assert not r["isError"], r
        return r["content"][0]["text"].split()[1]
    get = lambda x: c.get(f"/experiments/{x}", headers=H(t["kobby"])).json()
    v1 = run("Wikitext-fit control: same maps around the own layer vs real GPT-2 layer (5 hosts x 12 layers)")
    other = run("Shuffled-text check of the same maps")             # another run for the task, no word of a version: both wait
    assert get(v1)["status"] == "proposed" and get(other)["status"] == "proposed"
    v2 = run("Wikitext-fit control v2: same maps around the own layer vs real GPT-2 layer (model paths written in full)",
             "Replaces the first submission, whose model folders were built in code.")
    assert get(v2)["replaces"] == v1 and get(v2)["status"] == "proposed"
    assert get(v1)["status"] == "stopped" and get(v1)["error"] == f"Replaced by a new version ({v2}) before it ran."
    assert get(other)["status"] == "proposed"                       # of two waiting, only the one whose title starts the same
    # an approved run is never replaced, whatever the new one says
    with c.app.state.store.tx() as db:
        db.execute("UPDATE experiments SET status='approved', approved_by='kobby' WHERE id=?", (other,))
    v3 = run("Shuffled-text check v2", "Replaces the earlier run.")
    assert get(other)["status"] == "approved" and get(v3)["replaces"] is None
    assert get(v2)["status"] == "proposed"                          # and a waiting run whose title starts otherwise stays
    # two waiting runs whose titles only start the same: the hub doesn't guess which one a new version is of
    a, b = run("Locked test: real layer vs removed"), run("Locked test: real layer vs shuffled")
    c3 = run("Locked test v2: real layer vs never-trained", "Replaces the first submission.")
    assert get(a)["status"] == get(b)["status"] == "proposed" and get(c3)["replaces"] is None
    # nor between two waiting under the very same title
    d, e = run("Seed sweep (more seeds)"), run("Seed sweep (fewer seeds)")
    f = run("Seed sweep v2 (all seeds)", "Replaces the first submission.")
    assert get(d)["status"] == get(e)["status"] == "proposed" and get(f)["replaces"] is None


from relay.tests.test_labs import H  # noqa: E402
