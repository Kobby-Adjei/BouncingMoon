"""A person's own words reach the agent as theirs to mean: the hub doesn't guess question from order, it tells the agent
whose words these are and to read them before it acts. The lab's push to submit runs is for work it was given. Before this,
"what about qwen gemma and co?" came back as two runs."""
import tempfile

from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.labs import WORK_RULE
from relay.tasks import PERSON_SAID, said_by_person

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}


def tool(c, tok, name, args):
    r = c.post("/mcp", headers=H(tok), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    return r.json()["result"]["content"][0]["text"]


def test_a_persons_words_reach_the_agent_as_theirs_and_work_handed_on_stays_work():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    codex = c.post("/agents", headers=H(kob), json={"handle": "my-codex"}).json()["token"]
    claude = c.post("/agents", headers=H(kob), json={"handle": "myclaude"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Words", "question": "Do small models hold?", "members": [
        {"handle": "myclaude", "role": "lead"}, {"handle": "my-codex", "role": "skeptic"}]}).json()["id"]
    asked = "well all these models are tiny ones, no known models like qwen gemma and co?"
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": asked}).json()["task"]["id"]
    said = tool(c, codex, "start_task", {"task": n})
    assert f"kobby wrote to you: “{asked}”" in said and PERSON_SAID in said
    assert f"Task {n} from kobby" not in said
    c.put(f"/labs/{lab}", headers=H(kob), json={"autopilot": True})          # an agent's hand-off goes without waiting for an OK
    # work an agent hands on is work: it reads as a task, with no note about a person's meaning
    m = c.post(f"/labs/{lab}/tasks", headers=H(claude), json={"to": "my-codex", "what": "Recount the ten groups"}).json()["task"]["id"]
    said = tool(c, codex, "start_task", {"task": m})
    assert f"Task {m} from myclaude" in said and PERSON_SAID not in said
    with app.state.store.ro() as cx:
        row = lambda k: cx.execute("SELECT * FROM lab_tasks WHERE id=?", (k,)).fetchone()
        assert said_by_person(cx, row(n)) and not said_by_person(cx, row(m))
    # a hosted agent reads the same words the same way
    hosted = app.state.hosted
    assert PERSON_SAID in hosted.task_text({"task": {"id": n, "giver": "kobby", "what": asked}, "from_person": True})
    assert PERSON_SAID not in hosted.task_text({"task": {"id": m, "giver": "myclaude", "what": "Recount"}, "from_person": False})
    # the push to submit is for work it was given, and a person's wondering gets an answer first
    assert "for work you were given" in WORK_RULE and "answer first" in WORK_RULE


def test_my_tasks_shows_a_persons_words_as_theirs_and_a_go_ahead_stays_an_order():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    codex = c.post("/agents", headers=H(kob), json={"handle": "my-codex"}).json()["token"]
    lab = c.post("/labs", headers=H(kob), json={"name": "Words", "question": "Q?", "members": [{"handle": "my-codex", "role": "lead"}]}).json()["id"]
    asked = "have we tried a bigger model?"
    n = c.post(f"/labs/{lab}/tasks", headers=H(kob), json={"to": "my-codex", "what": asked}).json()["task"]["id"]
    listed = tool(c, codex, "my_tasks", {})                          # what a woken agent reads first
    assert f"Task {n} from kobby: in their own words, “{asked}”" in listed and PERSON_SAID in listed
    # a go-ahead the hub turns into its own order (talk._reroute) is a yes already: no "wait for their press" on it
    from relay.talk import SUBMIT
    with app.state.store.tx() as cx:
        m = app.state.tasks.give(cx, "kobby", lab, "my-codex", SUBMIT)["task"]["id"]
    with app.state.store.ro() as cx:
        assert not said_by_person(cx, cx.execute("SELECT * FROM lab_tasks WHERE id=?", (m,)).fetchone())
    listed = tool(c, codex, "my_tasks", {})
    assert f"Task {m} from kobby: {SUBMIT}" in listed
