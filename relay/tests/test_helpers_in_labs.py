"""Claude Code and Codex on a person's own computer work in labs like any agent: a listening helper can lead a lab
(its task's message wakes it), takes part when a step is run, and doesn't count as "only works when someone opens
its chat". Any person gets a one-time code for their own, and a check by Codex of GPT's work isn't a rival's check:
same company."""
import pytest
from fastapi.testclient import TestClient

from relay import cli
from relay.hub import create_app
from relay.providers import company
from relay.tests.test_hosted import ADMIN, H, FakeChat


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    return c, app, kobby


def helper(c, kobby, name, app_):
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": name, "app": app_}).json()
    token = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(token), json={"app": app_})              # the helper on that computer is listening
    return token


def test_any_person_gets_a_code_for_their_own_claude_code_or_codex(hub):
    c, app, kobby = hub
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": "kobby-cc", "app": "claude"}).json()
    assert inv["app"] == "claude-code" and inv["code"].startswith("inv_")
    assert c.post("/helpers/invite", headers=H(kobby), json={"name": "x", "app": "cursor"}).status_code == 400
    token = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    with app.state.store.ro() as cx:
        a = cx.execute("SELECT provider, person FROM agents WHERE handle='kobby-cc'").fetchone()
    assert a["provider"] == "claude" and a["person"] == "kobby"
    assert c.post("/helpers/invite", headers=H(token), json={"name": "y", "app": "codex"}).status_code == 403


def test_a_listening_helper_leads_a_lab_and_works_a_step(hub):
    c, app, kobby = hub
    cc = helper(c, kobby, "cc", "claude-code")
    helper(c, kobby, "cx", "codex")
    lab = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help at 1B?", "start": True,
                                                  "members": [{"handle": "cc", "role": "lead"}, {"handle": "cx", "role": "researcher"}]}).json()
    assert not any(p["kind"] == "nobody_runs" for p in lab["problems"])                 # they work on their own
    assert all(m["listening"] and m["active"] for m in lab["members"] if not m["person"])
    work = c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"]
    kick = [t for t in work if t["owner"] == "cc"]
    assert kick and kick[0]["giver"] == "relay" and kick[0]["what"].startswith("Coordinate step 1, Plan") and kick[0]["reach"] == "wakes"
    woke = c.get("/tasks/mine", params={"after": 0, "wait": 0}, headers=H(cc)).json()  # what its helper is waiting for
    assert [x["id"] for x in woke["tasks"]] == [kick[0]["id"]] and woke["cursor"] == woke["tasks"][0]["turn"]
    assert c.get("/tasks/mine", params={"after": woke["cursor"], "wait": 0}, headers=H(cc)).json()["tasks"] == []   # once
    c.post(f"/labs/{lab['id']}/step", headers=H(kobby), json={"to": 1})                  # Search alone: the researcher's part
    out = c.post(f"/labs/{lab['id']}/run-step", headers=H(kobby), json={}).json()
    given = [t for t in c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"] if t["id"] in out["given"]]
    assert [t["owner"] for t in given] == ["cx"]


def test_codex_checking_gpt_isnt_a_rivals_check():
    assert company("codex") == company("openai") == "openai" and company("claude-code") == company("claude") == "anthropic"
    assert company("gemini") != company("claude")


def test_the_helper_may_do_lab_work_but_nothing_else():
    tools = set(cli.HELPER_TOOLS)
    assert {"start_task", "finish_task", "give_task", "next_step", "search_papers", "fetch_url", "propose_hypothesis"} <= tools
    assert not tools & {"ask", "save_contact", "call_api", "saved_keys", "request_upload", "stop_experiment"}
    assert "finish_task with your result and claims" in cli.HELPER_PROMPT and cli.HELPER_RELEASE >= 5
