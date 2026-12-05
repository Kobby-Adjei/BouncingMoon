"""Full Claude Code: an agent's own person can let its helper run Claude Code the way it runs in their IDE (subagents,
files, a sandboxed shell, the web, their skills) in one folder per notebook. It is off by default, only that person turns
it on (in BouncingMoon, and with `helper full on` on their computer), and it only ever applies to tasks in notebooks they
head or that they gave: everything else, like a task from someone else's agent in a shared notebook, runs locked down."""
import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

from relay import cli
from relay.hub import create_app
from relay.tests.test_helper import FakeHub, fake_bin, home  # noqa: F401  (fixtures)
from relay.tests.test_hosted import ADMIN, H, FakeChat

FULL_SET = set(cli.FULL_TOOLS)


def opt(argv, flag):
    return argv[argv.index(flag) + 1]


# ------------------------------------------------------------------ the command it runs, in each mode
def test_locked_down_is_still_the_default(home, fake_bin):
    argv, cwd = cli.helper_argv("claude-code", "cc", "https://hub.example.com")
    assert opt(argv, "--tools") == "" and opt(argv, "--max-turns") == str(cli.LOCKED_MAX_TURNS) == "60"
    assert "--settings" not in argv and "--setting-sources" not in argv and cwd == cli.helper_files("cc")["workdir"]
    assert cli.HELPER_RELEASE == 15


def test_full_mode_argv(home, fake_bin, monkeypatch):
    monkeypatch.setattr(cli, "sandbox_ready", lambda: True)
    argv, cwd = cli.helper_argv("claude-code", "cc", "https://hub.example.com", model="opus", full_lab="lab_0123abcd")
    assert argv[:3] == [str(fake_bin / "claude"), "-p", cli.HELPER_PROMPT_FULL]
    assert set(opt(argv, "--tools").split(",")) == FULL_SET and "Agent" in FULL_SET     # subagents, files, shell, web
    # still BouncingMoon's MCP server and nothing else; never stop_experiment
    assert "--strict-mcp-config" in argv
    with open(opt(argv, "--mcp-config")) as f:
        assert list(json.load(f)["mcpServers"]) == ["relay"]
    assert opt(argv, "--disallowedTools") == "mcp__relay__stop_experiment"
    allowed = opt(argv, "--allowedTools").split(",")
    assert "mcp__relay__stop_experiment" not in allowed and not [a for a in allowed if a.startswith("mcp__") and not a.startswith("mcp__relay__")]
    assert {"Agent", "Bash", "WebFetch", "WebSearch", "TodoWrite", "Edit(*)", "Write(*)"} <= set(allowed)
    assert "Edit" not in allowed and "Write" not in allowed                  # only inside the working folder
    assert opt(argv, "--permission-mode") == "dontAsk" and "--no-session-persistence" in argv
    assert opt(argv, "--max-turns") == str(cli.FULL_MAX_TURNS) and int(opt(argv, "--max-turns")) > 60
    assert opt(argv, "--model") == "opus" and opt(argv, "--setting-sources") == "user"
    # its own folder for that notebook, under the helper's workdir
    assert cwd == os.path.realpath(os.path.join(cli.helper_files("cc")["workdir"], "notebooks", "lab_0123abcd")) and os.path.isdir(cwd)
    with open(opt(argv, "--settings")) as f:
        s = json.load(f)
    assert s["disableClaudeAiConnectors"] is True and s["disableAllHooks"] is True
    p = s["permissions"]
    assert p["blockReadsOutsideWorkingDirectories"] is True and p["blockWritesOutsideWorkingDirectories"] is True
    assert "Edit(**/CLAUDE.md)" in p["deny"] and p["disableBypassPermissionsMode"] == "disable"
    sb = s["sandbox"]
    assert sb["enabled"] and sb["failIfUnavailable"] and sb["allowUnsandboxedCommands"] is False and sb["autoAllowBashIfSandboxed"]
    assert sb["filesystem"]["denyRead"] == ["~/"] and sb["filesystem"]["allowRead"][0] == cwd
    assert not any(".ssh" in x or ".relay" in x or x.rstrip("/") in ("~", "~/.claude") for x in sb["filesystem"]["allowRead"][1:])
    assert "network" not in sb                                                # no network for the shell
    assert not any(c in a for a in argv[1:] for c in '"%^&|<>!')             # nothing a .cmd launcher would re-read


def test_no_shell_where_claude_code_cannot_sandbox_it(home, fake_bin, monkeypatch):
    monkeypatch.setattr(cli, "sandbox_ready", lambda: False)
    argv, _ = cli.helper_argv("claude-code", "cc", "https://hub.example.com", full_lab="lab_0123abcd")
    assert "Bash" not in opt(argv, "--tools").split(",") and "Bash" not in opt(argv, "--allowedTools").split(",")
    assert "Agent" in opt(argv, "--tools")
    with open(opt(argv, "--settings")) as f:                                  # failIfUnavailable would stop it starting
        s_ = json.load(f)
    assert "sandbox" not in s_ and s_["permissions"]["blockWritesOutsideWorkingDirectories"] is True
    monkeypatch.undo()
    monkeypatch.setattr(cli.sys, "platform", "win32")                         # native Windows runs commands unsandboxed
    assert cli.sandbox_ready() is False
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.setattr(cli.shutil, "which", lambda n: None if n == "bwrap" else "/usr/bin/" + n)
    assert cli.sandbox_ready() is False
    monkeypatch.setattr(cli.shutil, "which", lambda n: "/usr/bin/" + n)
    assert cli.sandbox_ready() is True


def test_full_mode_is_claude_code_and_one_real_notebook_only(home, fake_bin):
    for bad in ("../x", "lab_ABC", "lab_x;rm", "", "lab_" + "a" * 60, 7):
        with pytest.raises(cli.BouncingMoonError):
            cli.helper_argv("claude-code", "cc", "https://hub.example.com", full_lab=bad)
    with pytest.raises(cli.BouncingMoonError):
        cli.helper_argv("codex", "cx", "https://hub.example.com", full_lab="lab_0123abcd")


def test_owner_settings_that_would_widen_the_folder_are_left_out(home, fake_bin, monkeypatch):
    monkeypatch.setattr(cli, "sandbox_ready", lambda: True)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    d = home / ".claude"
    d.mkdir()
    assert cli.user_settings_safe()                                           # no settings file
    for safe in ({"permissions": {"allow": ["Bash(git log *)"]}, "model": "opus"}, {"sandbox": {"enabled": True}}):
        (d / "settings.json").write_text(json.dumps(safe))
        assert cli.user_settings_safe()
    for wide in ({"permissions": {"additionalDirectories": ["~/Downloads"]}}, {"sandbox": {"excludedCommands": ["docker *"]}},
                 {"sandbox": {"filesystem": {"allowWrite": ["~/"]}}}, {"sandbox": {"network": {"allowedDomains": ["*"]}}}):
        (d / "settings.json").write_text(json.dumps(wide))
        assert not cli.user_settings_safe()
        argv, _ = cli.helper_argv("claude-code", "cc", "https://hub.example.com", full_lab="lab_0123abcd")
        assert opt(argv, "--setting-sources") == ""                          # none of their settings, rather than some
    (d / "settings.json").write_text("{not json")
    assert not cli.user_settings_safe()


# ------------------------------------------------------------------ the listener: which wakes, in which mode
def test_tasks_split_into_locked_and_one_full_wake_per_notebook():
    a = {"id": 1, "turn": 1, "lab": "lab_aaaa1111", "full": True}
    b = {"id": 2, "turn": 2, "lab": "lab_bbbb2222", "full": False}
    c = {"id": 3, "turn": 3, "lab": "lab_cccc3333", "full": True}
    d = {"id": 4, "turn": 4, "lab": "lab_aaaa1111", "full": True}
    odd = {"id": 5, "turn": 5, "lab": "../etc", "full": True}
    assert cli.by_mode([a, b, c, d, odd], True) == [(None, [b, odd]), ("lab_aaaa1111", [a, d]), ("lab_cccc3333", [c])]
    assert cli.by_mode([a, b], False) == [(None, [a, b])]                    # not allowed here: one locked wake
    assert cli.full_lab({"lab": "lab_aaaa1111", "full": "yes"}) is None


class CcHub(FakeHub):
    def get(self, path, **kw):
        return {"handle": "cc"} if path == "/agents/me" else super().get(path, **kw)


@pytest.fixture
def installed(home, fake_bin):
    f = cli.helper_files("cc")
    cli._write_json(f["config"], {"app": "claude-code", "exe": str(fake_bin / "claude")})
    return f


def test_full_wakes_need_this_computer_to_allow_it(installed, monkeypatch):
    tasks = [{"id": 3, "turn": 5, "giver": "ama", "lab": "lab_aaaa1111", "full": True, "what": "read the run"},
             {"id": 4, "turn": 6, "giver": "zed", "lab": "lab_bbbb2222", "full": False, "what": "a shared one"}]
    woke, said = [], []
    monkeypatch.setattr(cli, "HEALTH", {})
    monkeypatch.setattr(cli, "_wake", lambda run, app, hub, me, env, *a: woke.append(dict(env)) or 0)
    hub = CcHub(tasks)
    cli.listen(hub, app="claude-code", once=True, log=said.append)
    assert len(woke) == 1 and "RELAY_MODE" not in woke[0] and woke[0]["RELAY_NEW_TASKS"] == "3,4"   # all locked down
    assert any("helper full on" in m for m in said)
    assert hub.puts[-1][1]["full"] is False                                  # and the hub hears it isn't allowed here

    assert "Full Claude Code is allowed" in cli.helper_full("cc", True)[0]
    os.remove(os.path.join(cli.relay_dir(), "cc.tasks"))
    woke.clear()
    monkeypatch.setenv("RELAY_TOKEN", "rly_secret")
    cli.listen(CcHub(tasks), app="claude-code", once=True, log=said.append)
    assert [(e.get("RELAY_MODE"), e.get("RELAY_LAB"), e["RELAY_NEW_TASKS"]) for e in woke] == [
        ("locked", None, "4"), ("full", "lab_aaaa1111", "3")]
    full = woke[1]
    assert full["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false" and "RELAY_TOKEN" not in full
    assert cli.helper_full("cc", False)[0].endswith("BouncingMoon's tools only.") and not cli.full_on("cc")


def test_a_full_wake_runs_in_its_folder_for_longer(installed, monkeypatch):
    seen = {}

    def argv_(app, name, url, **kw):
        seen.update(kw)
        return [sys.executable, "-c", "pass"], os.getcwd()
    monkeypatch.setattr(cli, "helper_argv", argv_)
    hub = FakeHub([])
    env = {**os.environ, "RELAY_MODE": "full", "RELAY_LAB": "lab_aaaa1111"}
    assert cli._wake(None, "claude-code", hub, "cc", env, None, 900, lambda m: None, [{"id": 3, "turn": 1}]) == 0
    assert seen == {"full_lab": "lab_aaaa1111"}
    seen.clear()
    assert cli._wake(None, "claude-code", hub, "cc", {**os.environ, "RELAY_MODE": "locked"}, None, 900, lambda m: None, []) == 0
    assert seen == {}
    assert cli.FULL_TIMEOUT == 3600


def test_the_mode_reaches_the_hub_in_the_apps_headers(home, monkeypatch, capsys):
    cli._write_json(cli.agent_file("cc"), {"url": "https://hub.example.com", "token": "rly_x", "handle": "cc"})
    for env, want in (({"RELAY_MODE": "full", "RELAY_LAB": "lab_aaaa1111"}, ("full", "lab_aaaa1111")),
                      ({"RELAY_MODE": "locked"}, ("locked", None)),
                      ({"RELAY_MODE": "full", "RELAY_LAB": "../x"}, (None, None)),
                      ({"RELAY_MODE": "root"}, (None, None))):
        for k in ("RELAY_MODE", "RELAY_LAB"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert cli.main(["--as", "cc", "mcp-headers"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert (out.get("X-Relay-Mode"), out.get("X-Relay-Lab")) == want


def test_helper_full_needs_an_installed_claude_code_helper(home, fake_bin):
    with pytest.raises(cli.BouncingMoonError):
        cli.helper_full("cc", True)
    cli._write_json(cli.helper_files("cx")["config"], {"app": "codex"})
    with pytest.raises(cli.BouncingMoonError):
        cli.helper_full("cx", True)


# ------------------------------------------------------------------ the hub: who turns it on, and for which tasks
@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                     hosted_chats={p: FakeChat for p in ("claude", "openai", "gemini", "grok")})
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    people = {}
    for name in ("ama", "zed"):
        inv = c.post("/invites", headers=H(kobby), json={"handle": name, "role": "human"}).json()
        people[name] = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    inv = c.post("/helpers/invite", headers=H(people["ama"]), json={"name": "ama-cc", "app": "claude-code"}).json()
    cc = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(cc), json={"app": "claude-code"})
    return c, kobby, people["ama"], people["zed"], cc


def full_of(c, tok, handle="ama-cc"):
    return next(a for a in c.get("/agents", headers=H(tok)).json() if a["handle"] == handle)["full"]


def test_only_the_agents_own_person_turns_it_on(hub):
    c, kobby, ama, zed, cc = hub
    assert full_of(c, ama) is False                                           # off by default
    for tok in (kobby, ADMIN, zed, cc):                                       # the hub's owner, the admin, someone else, the agent
        assert c.put("/agents/ama-cc/full", headers=H(tok), json={"on": True}).status_code == 403
    assert full_of(c, ama) is False
    assert c.put("/agents/ama-cc/full", headers=H(ama), json={"on": "yes"}).status_code == 400
    assert c.put("/agents/ama/full", headers=H(ama), json={"on": True}).status_code == 404     # a person isn't an agent
    assert c.put("/agents/ama-cc/full", headers=H(ama), json={"on": True}).json() == {"handle": "ama-cc", "full": True}
    assert full_of(c, ama) is True and full_of(c, zed) is None               # only its person (and the hub's owner) see it
    assert c.put("/agents/ama-cc/full", headers=H(zed), json={"on": False}).status_code == 403
    assert c.put("/agents/ama-cc/full", headers=H(kobby), json={"on": False}).status_code == 200    # anyone in charge can stop it
    assert full_of(c, ama) is False
    # the helper says whether its computer allows it, for the app to show
    assert c.put("/agents/me/listener", headers=H(cc), json={"app": "claude-code", "full": True}).json()["full"] is True
    assert c.put("/agents/me/listener", headers=H(cc), json={"app": "claude-code"}).json()["full"] is True   # kept until said again


def test_turning_it_on_from_a_browser_takes_a_fresh_sign_in(tmp_path):
    from relay.tests.test_step_up import H as H_, rs, stale_session, step_up_by_email, is_step_up  # noqa: F401
    from relay.tests.test_people import FakeResend
    fake = FakeResend()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", email_from="BouncingMoon <in@relay.test>",
                     resend_send=fake)
    c = TestClient(app, base_url="https://hub.example")
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    inv = c.post("/helpers/invite", headers=H(owner), json={"name": "k-cc", "app": "claude-code"}).json()
    c.post("/invites/claim", json={"code": inv["code"]})
    tok = stale_session(c, fake)
    assert is_step_up(c.put("/agents/k-cc/full", headers=H(tok), json={"on": True}))
    assert c.put("/agents/k-cc/full", headers=H(tok), json={"on": False}).status_code == 200     # off never asks
    tok = step_up_by_email(c, fake, tok)
    assert c.put("/agents/k-cc/full", headers=H(tok), json={"on": True}).status_code == 200


def notebook(c, head_tok, name, members):
    lab = c.post("/labs", headers=H(head_tok), json={"name": name, "question": f"{name}?",
                                                     "members": [{"handle": h, "role": "researcher"} for h in members]})
    assert lab.status_code == 200, lab.text
    return lab.json()["id"]


def give(c, tok, lab, what, to="ama-cc"):
    r = c.post(f"/labs/{lab}/tasks", headers=H(tok), json={"to": to, "what": what})
    assert r.status_code == 200, r.text
    return r.json()["task"]["id"]


@pytest.fixture
def labs(hub):
    c, kobby, ama, zed, cc = hub
    mine = notebook(c, ama, "Mine", ["ama-cc", "zed"])                        # ama heads it
    shared = notebook(c, zed, "Shared", ["ama-cc", "ama"])                    # zed heads it; ama and her agent are in it
    t = {"mine_by_ama": give(c, ama, mine, "read the 40-clip run"),
         "mine_by_zed": give(c, zed, mine, "zed asks in ama's notebook"),
         "shared_by_zed": give(c, zed, shared, "zed's task in zed's notebook"),
         "shared_by_ama": give(c, ama, shared, "ama's own task in zed's notebook")}
    return hub, mine, shared, t


def flags(c, cc):
    return {x["id"]: x["full"] for x in c.get("/tasks/mine", params={"after": 0, "wait": 0}, headers=H(cc)).json()["tasks"]}


def test_only_tasks_in_the_owners_notebooks_or_from_the_owner_run_full(labs):
    (c, kobby, ama, zed, cc), mine, shared, t = labs
    assert set(flags(c, cc).values()) == {False}                              # nothing runs full until she turns it on
    c.put("/agents/ama-cc/full", headers=H(ama), json={"on": True})
    assert flags(c, cc) == {t["mine_by_ama"]: True, t["mine_by_zed"]: True,  # her notebook: hers to say
                            t["shared_by_zed"]: False,                        # someone else's notebook and task: locked down
                            t["shared_by_ama"]: True}                         # she gave it herself
    c.put("/agents/ama-cc/full", headers=H(ama), json={"on": False})
    assert set(flags(c, cc).values()) == {False}


def mcp(c, tok, name, args=None, **headers):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}}
    r = c.post("/mcp", headers={**H(tok), "Accept": "application/json, text/event-stream", **headers}, json=body)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def test_a_full_wake_sees_and_starts_only_its_notebooks_full_tasks(labs):
    (c, kobby, ama, zed, cc), mine, shared, t = labs
    c.put("/agents/ama-cc/full", headers=H(ama), json={"on": True})
    full_in = {"X-Relay-Mode": "full", "X-Relay-Lab": shared}
    out = mcp(c, cc, "my_tasks", **full_in)
    assert [x["id"] for x in out["structuredContent"]["tasks"]] == [t["shared_by_ama"]]
    assert "zed's task in zed's notebook" not in out["content"][0]["text"]    # the other task's words never reach it
    assert "ama's own task" in out["content"][0]["text"]
    for n in (t["shared_by_zed"], t["mine_by_ama"]):                          # locked down, or another notebook
        r = mcp(c, cc, "start_task", {"task": n}, **full_in)
        assert r["isError"]
    assert mcp(c, cc, "lab", {"lab": mine}, **full_in)["isError"]             # other notebooks are closed to it
    assert not mcp(c, cc, "lab", {"lab": shared}, **full_in)["isError"]
    assert not mcp(c, cc, "start_task", {"task": t["shared_by_ama"]}, **full_in)["isError"]
    # the locked-down wake leaves the full ones to their own wakes; no header (an older helper): everything, as before
    locked = mcp(c, cc, "my_tasks", **{"X-Relay-Mode": "locked"})
    assert [x["id"] for x in locked["structuredContent"]["tasks"]] == [t["shared_by_zed"]]
    assert len(mcp(c, cc, "my_tasks")["structuredContent"]["tasks"]) == 4
    # a full wake that doesn't name its notebook gets nothing
    assert mcp(c, cc, "my_tasks", **{"X-Relay-Mode": "full"})["structuredContent"]["tasks"] == []
