"""A person adds a file to a notebook: the agents hear of it. Work open now gets a note with its next tool result;
work that starts later lists what was added while the agent had nothing open there. A pointer, never the file."""
from relay.tests.test_talk import H, cell, give, hub, mcp  # noqa: F401  (hub: a fixture)


def add(c, t, lab, name, text, who="kobby"):
    r = c.post(f"/labs/{lab['id']}/files", headers=H(t[who]), json={"name": name, "text": text})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_open_work_hears_of_a_file_a_person_adds(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    w = give(c, t, lab, to="gemini", what="Attack the plan.")                       # not started yet
    fid = add(c, t, lab, "baseline.csv", "seed,acc\n1,0.71\n")
    text, bad = mcp(c, t["codex"], "search_lab", {"lab": lab["id"], "query": "epsilon"})
    assert not bad and f"Note from kobby on task {n}: Added a file: “baseline.csv” ({fid}, 1 KB)." in text
    assert "seed,acc" not in text                                                   # a pointer, not the file
    got = c.post(f"/tasks/{w}/start", headers=H(t["gemini"])).json()
    assert any(f"Added a file: “baseline.csv” ({fid}" in x for x in got["thread"])
    assert "files_added" not in got                                                 # it had it as a note already
    assert [m["text"][:13] for m in cell(c, t, lab, n)["thread"]] == ["Added a file:"]
    with app.state.store.ro() as db:                                                # the hub's words: nothing locked down
        assert not db.execute("SELECT full_off FROM lab_tasks WHERE id=?", (n,)).fetchone()["full_off"]


def test_work_that_starts_later_lists_what_was_added_meanwhile(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    mcp(c, t["codex"], "finish_task", {"task": n, "result": "Three papers."})
    fid = add(c, t, lab, "notes.md", "what we know so far")
    m = give(c, t, lab, what="Read the notes and plan the next run.")
    got = c.post(f"/tasks/{m}/start", headers=H(t["codex"])).json()
    assert [f for f in got["files_added"]["files"]] == [f"“notes.md” ({fid}, 1 KB)"]
    assert not any("Added a file" in x for x in got["thread"])
    k = give(c, t, lab, what="One more.")                                           # after that task: nothing new to list
    mcp(c, t["codex"], "finish_task", {"task": m, "result": "Planned."})
    assert "files_added" not in c.post(f"/tasks/{k}/start", headers=H(t["codex"])).json()


def test_an_agent_adding_a_file_pings_nobody(hub):
    app, c, t, lab = hub
    n = give(c, t, lab, to="gemini")
    c.post(f"/tasks/{n}/start", headers=H(t["gemini"]))
    add(c, t, lab, "mine.md", "an agent's own file", who="codex")
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM task_notes WHERE task=?", (n,)).fetchone()
