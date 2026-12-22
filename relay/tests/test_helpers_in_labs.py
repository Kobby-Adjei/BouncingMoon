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


# Hub tools newer than the signed helper (cli.py carries the owner's release signature, so its list changes only with a
# new release): the helper's app can't call them yet. find_in_source (gates version 5) is never needed: a quote the hub
# refuses comes back with the closest passage's pointer, which the helper can cite. Each waits for the next release.
NEWER_THAN_THE_HELPER = {"find_in_source"}


def test_every_tool_the_hub_offers_is_on_the_helpers_list_or_denied_on_purpose():
    from relay import connector
    offered = {t["name"] for t in connector.TOOLS}
    waiting = NEWER_THAN_THE_HELPER - set(cli.HELPER_TOOLS)      # once a release lists one, it's checked like the rest
    assert offered - set(cli.HELPER_DENIED) - waiting <= set(cli.HELPER_TOOLS), "a hub tool the helper would block: allow or deny it"
    assert not set(cli.HELPER_DENIED) & set(cli.HELPER_TOOLS) and set(cli.HELPER_TOOLS) <= offered
    for name in ("narrate", "search_data", "fetch_model", "receipt", "verdict"):    # named in what the hub tells agents
        assert name in cli.HELPER_TOOLS


def test_an_app_at_its_usage_limit_is_said_plainly_and_isnt_given_new_work():
    from relay import providers
    r = {"listener_app": "codex", "listener_machine": "Mac", "listener_why": "limited", "listener_ok": 0}
    words = providers.helper_trouble(r, "your")
    assert words.startswith("Codex on your Mac reached its plan's usage limit.") and "another agent" in words
    assert providers.helper_blocked(r)
