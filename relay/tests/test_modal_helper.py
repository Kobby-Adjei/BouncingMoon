"""The owner's Claude Code and Codex on the owner's own Modal account (modalhelper.py, modal_tick.py).

Modal is mocked entirely: no deploys and no network. The ticks run against the real hub through its test client, with a
stand-in for the app's process, so the command they start is the one cli.py builds."""
import json
import os
import sys
import types
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from relay import cli
from relay import modal_tick as mt
from relay.hub import create_app

ADMIN = "mh-admin"
H = lambda tok: {"Authorization": f"Bearer {tok}"}


class FakeOps:
    """Modal, as the hub sees it: secrets by name, a deployment, a volume."""
    inline = True

    def __init__(self):
        self.secrets, self.deploys, self.stops, self.volume_gone = {}, [], 0, False
        self.fail_deploy = None

    def has_secret(self, token, name):
        assert token == "ak-1:as-2"
        return name in self.secrets

    def put_secret(self, token, name, env):
        self.secrets[name] = dict(env)

    def delete_secret(self, token, name):
        self.secrets.pop(name, None)

    def deploy(self, token, hub_url, helpers, every, tick_seconds):
        if self.fail_deploy:
            raise RuntimeError(self.fail_deploy)
        self.deploys.append({"hub_url": hub_url, "helpers": helpers, "every": every, "tick_seconds": tick_seconds})

    def stop(self, token):
        self.stops += 1

    def delete_volume(self, token):
        self.volume_gone = True


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_PUBLIC_URL", "https://hub.example")
    monkeypatch.delenv("RELAY_MODAL_TOKEN", raising=False)
    ops = FakeOps()
    app = create_app(data_dir=str(tmp_path / "hub"), admin_token=ADMIN, file_threads=False, hosted_workers=False, modal_ops=ops)
    c = TestClient(app, base_url="https://hub.example")
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    ana = c.post("/agents", headers=H(ADMIN), json={"handle": "ana", "role": "human"}).json()["token"]
    return SimpleNamespace(c=c, app=app, ops=ops, kobby=kobby, ana=ana, tmp=tmp_path)


def modal_key(hub):
    hub.app.state.vault.save_ai_key("kobby", "cloud-modal", "api.modal.com", "ak-1:as-2")


def set_up(hub, apps=None, deploy=True):
    modal_key(hub)
    made = hub.c.post("/modal-helpers/agents", headers=H(hub.kobby), json=apps or {"claude-code": True, "codex": True})
    assert made.status_code == 200, made.text
    if deploy:
        hub.ops.secrets[mt.SIGNIN_SECRET] = {"(made on the owner's Mac)": "never seen by the hub"}
        r = hub.c.post("/modal-helpers/deploy", headers=H(hub.kobby))
        assert r.status_code == 200, r.text
    return made.json()["made"]


def key_of(hub, handle):
    app = "codex" if handle.startswith("codex") else "claude-code"
    return hub.ops.secrets[mt.key_secret(handle)][mt.KEY_ENV[app]]


# ---------------------------------------------------------------- owner only
ROUTES = [("GET", "/modal-helpers", None), ("POST", "/modal-helpers/agents", {"claude-code": True}),
          ("PUT", "/modal-helpers/settings", {"every": 10}), ("POST", "/modal-helpers/deploy", {}),
          ("POST", "/modal-helpers/pause", {}), ("POST", "/modal-helpers/resume", {}), ("DELETE", "/modal-helpers", None)]


def test_every_route_refuses_anyone_but_the_owner(hub):
    set_up(hub)
    other_agent = hub.c.post("/agents", headers=H(ADMIN), json={"handle": "bot"}).json()["token"]
    for tok in (hub.ana, ADMIN, other_agent, key_of(hub, "claude-code-modal")):
        for method, path, body in ROUTES:
            r = hub.c.request(method, path, headers=H(tok), json=body)
            assert r.status_code == 403, (tok[:6], method, path, r.status_code)
    # the tick is for the owner's helpers on Modal alone, never a person or another agent
    for tok in (hub.kobby, hub.ana, other_agent):
        assert hub.c.post("/modal-helpers/tick", headers=H(tok), json={"phase": "start"}).status_code == 403
    assert hub.c.get("/modal-helpers", headers=H(hub.kobby)).status_code == 200


def test_a_second_owner_flag_is_still_not_the_first_owner(hub):
    other = hub.c.post("/owner", headers=H(ADMIN), json={"handle": "zed"}).json()["token"]
    assert hub.c.get("/modal-helpers", headers=H(other)).status_code == 403


def test_others_never_see_the_owners_modal_helpers_and_cant_add_them(hub):
    set_up(hub)
    seen = {a["handle"] for a in hub.c.get("/agents", headers=H(hub.ana)).json()}
    assert "claude-code-modal" not in seen and "codex-modal" not in seen
    lab = hub.c.post("/labs", headers=H(hub.ana), json={"name": "Ana's", "question": "q?"}).json()
    r = hub.c.post(f"/labs/{lab['id']}/members", headers=H(hub.ana), json={"handle": "codex-modal", "role": "researcher"})
    assert r.status_code == 400 and "only in notebooks kobby is in" in r.text
    r = hub.c.post("/labs", headers=H(hub.ana), json={"name": "x", "question": "q?",
                                                     "members": [{"handle": "claude-code-modal", "role": "lead"}]})
    assert r.status_code == 400


def test_they_join_only_notebooks_the_owner_is_in_and_leave_with_the_owner(hub):
    set_up(hub)
    lab = hub.c.post("/labs", headers=H(hub.ana), json={"name": "Ana's", "question": "q?",
                                                        "members": [{"handle": "kobby", "role": "researcher"}]}).json()
    r = hub.c.post(f"/labs/{lab['id']}/members", headers=H(hub.ana), json={"handle": "codex-modal", "role": "researcher"})
    assert r.status_code == 200, r.text                       # kobby is in it
    hub.c.delete(f"/labs/{lab['id']}/members/kobby", headers=H(hub.kobby))     # kobby leaves: the helper goes too
    with hub.app.state.store.ro() as cx:
        left = {r["handle"] for r in cx.execute("SELECT handle FROM lab_members WHERE lab=?", (lab["id"],))}
    assert left == {"ana"}
    own = hub.c.post("/labs", headers=H(hub.kobby), json={"name": "Mine", "question": "q?",
                                                          "members": [{"handle": "claude-code-modal", "role": "lead"}]})
    assert own.status_code == 200


# ---------------------------------------------------------------- the sign-ins and keys
def test_keys_go_to_modal_and_nowhere_else(hub):
    modal_key(hub)
    r = hub.c.post("/modal-helpers/agents", headers=H(hub.kobby), json={"claude-code": True, "codex": "codex-cloud"})
    assert r.status_code == 200 and r.json() == {"made": ["claude-code-modal", "codex-cloud"]}
    assert "rly_" not in r.text
    k1, k2 = key_of(hub, "claude-code-modal"), key_of(hub, "codex-cloud")
    assert k1.startswith("rly_") and k1 != k2
    assert hub.c.get("/agents/me", headers=H(k1)).json()["handle"] == "claude-code-modal"   # the key in Modal works
    st = hub.c.get("/modal-helpers", headers=H(hub.kobby))
    assert "rly_" not in st.text and k1 not in st.text
    for path in os.listdir(hub.tmp / "hub"):                  # not in the database or any file the hub keeps
        p = hub.tmp / "hub" / path
        if p.is_file():
            data = p.read_bytes()
            assert k1.encode() not in data and k2.encode() not in data, path
    with hub.app.state.store.ro() as cx:
        a = cx.execute("SELECT person, provider FROM agents WHERE handle='codex-cloud'").fetchone()
    assert a["person"] == "kobby" and a["provider"] == "codex"


def test_the_hub_only_names_the_sign_in_secret_and_the_command_carries_no_secret(hub):
    set_up(hub, deploy=False)
    st = hub.c.get("/modal-helpers", headers=H(hub.kobby)).json()
    cmd = st["setup_command"]
    assert st["secret"] == "bouncingmoon-helpers" and "modal secret create --force bouncingmoon-helpers CLAUDE_CODE_OAUTH_TOKEN=" in cmd
    assert "claude setup-token" in cmd and "codex login --device-auth" in cmd and "cli_auth_credentials_store=file" in cmd
    assert "rly_" not in cmd and "hub.example" not in cmd       # it never talks to BouncingMoon
    r = hub.c.post("/modal-helpers/deploy", headers=H(hub.kobby))          # no secret in Modal yet: the fix, plainly
    assert r.status_code == 400 and "Run the setup command (step 3)" in r.json()["detail"]
    hub.ops.secrets[mt.SIGNIN_SECRET] = {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-secret"}
    assert hub.c.post("/modal-helpers/deploy", headers=H(hub.kobby)).status_code == 200
    d = hub.ops.deploys[-1]
    assert d == {"hub_url": "https://hub.example", "every": 5, "tick_seconds": 3000,
                 "helpers": [{"app": "claude-code", "name": "claude-code-modal"}, {"app": "codex", "name": "codex-modal"}]}
    assert "sk-ant-oat01-secret" not in hub.c.get("/modal-helpers", headers=H(hub.kobby)).text


def test_only_one_app_gets_only_its_own_lines():
    from relay.modalhelper import setup_command
    assert "codex" not in setup_command(["claude-code"]) and "claude" not in setup_command(["codex"])


class FakeModal:
    """The Modal SDK, recording what build_app asks for."""
    def __init__(self):
        self.calls = {}
        fm = self

        class Image:
            def __init__(self, steps):
                self.steps = steps

            @staticmethod
            def from_registry(ref, add_python=None):
                return Image([("from", ref, add_python)])

            def run_commands(self, *cmds):
                return Image(self.steps + [("run", cmds)])

            def add_local_file(self, local, remote, copy=False):
                assert os.path.exists(local)
                return Image(self.steps + [("file", os.path.basename(local), remote)])

        class Secret:
            @staticmethod
            def from_name(name):
                return ("secret", name)

        class Volume:
            @staticmethod
            def from_name(name, create_if_missing=False):
                return ("volume", name)

        class App:
            def __init__(self, name, include_source=True):
                fm.calls["app"] = (name, include_source)

            def function(self, **kw):
                fm.calls["function"] = kw
                return lambda f: f

        self.Image, self.Secret, self.Volume, self.App = Image, Secret, Volume, App
        self.Period = lambda minutes: ("every", minutes)


def test_the_modal_app_runs_on_a_schedule_one_at_a_time_with_pinned_apps(monkeypatch):
    fm = FakeModal()
    monkeypatch.setitem(sys.modules, "modal", fm)
    mt.build_app("https://hub.example", [{"app": "claude-code", "name": "cc-m"}, {"app": "codex", "name": "cx-m"}], 7)
    kw = fm.calls["function"]
    assert fm.calls["app"] == ("bouncingmoon-helpers", False)
    assert kw["schedule"] == ("every", 7) and kw["max_containers"] == 1 and kw["timeout"] == 3000
    assert kw["secrets"] == [("secret", "bouncingmoon-helpers"), ("secret", "bouncingmoon-key-cc-m"), ("secret", "bouncingmoon-key-cx-m")]
    assert kw["volumes"] == {"/state": ("volume", "bouncingmoon-helpers-state")}
    assert not any("rly_" in v or "sk-" in v for v in kw["env"].values())     # only names and settings
    steps = kw["image"].steps
    npm = " ".join(steps[1][1])
    assert f"@anthropic-ai/claude-code@{mt.CLAUDE_CODE_VERSION}" in npm and f"@openai/codex@{mt.CODEX_VERSION}" in npm
    assert ("file", "cli.py", "/root/relay/cli.py") in steps                 # cli.py itself, unmodified


# ---------------------------------------------------------------- a tick, against the real hub, with a stand-in app
class HubOverClient:
    """cli.Hub, but over the test client."""
    def __init__(self, c, url, token):
        self.c, self.url, self.token = c, url, token

    def _go(self, method, path, body=None, params=None):
        r = self.c.request(method, path, headers=H(self.token), json=body, params=params)
        if r.status_code >= 400:
            raise cli.BouncingMoonError(f"{method} {path} -> {r.status_code}: {r.text}")
        return r.json()

    def get(self, path, **params):
        return self._go("GET", path, params=params)

    def post(self, path, body=None):
        return self._go("POST", path, body or {})

    def put(self, path, body):
        return self._go("PUT", path, body)


class Proc:
    def __init__(self, code, said, out):
        self.pid, self.code = 4242, code
        if out:
            out.write(said)

    def wait(self, timeout=None):
        return self.code


@pytest.fixture
def ticking(hub, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("RELAY_CONFIG", raising=False)
    monkeypatch.setattr(cli.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    monkeypatch.setattr(cli.os.path, "exists", lambda p, _e=os.path.exists: True if p.startswith("/usr/bin/") else _e(p))
    woke = []
    plan = {"code": 0, "said": ""}

    def popen(argv, **kw):
        woke.append({"argv": argv, "env": kw["env"], "cwd": kw.get("cwd")})
        return Proc(plan["code"], plan["said"], kw.get("stdout"))
    monkeypatch.setattr(cli.subprocess, "Popen", popen)
    fake = SimpleNamespace(HANDLE_OK=cli.HANDLE_OK, save_config=cli.save_config, BouncingMoonError=cli.BouncingMoonError,
                           _wake=cli._wake, Hub=lambda url, token: HubOverClient(hub.c, url, token))
    set_up(hub)
    env = {"BM_KEY_CLAUDE_CODE": key_of(hub, "claude-code-modal"), "BM_KEY_CODEX": key_of(hub, "codex-modal"),
           "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-owner", "CODEX_AUTH_JSON": json.dumps({"auth_mode": "chatgpt", "tokens": {}}),
           "CODEX_HOME": str(tmp_path / "state" / "codex"), "PATH": "/usr/bin"}
    helpers = [{"app": "claude-code", "name": "claude-code-modal"}, {"app": "codex", "name": "codex-modal"}]
    run = lambda **kw: mt.run_tick("https://hub.example", helpers, env, cli=fake, log=lambda m: None, logdir=str(tmp_path), **kw)
    return SimpleNamespace(run=run, woke=woke, plan=plan, env=env)


def give(hub, to):
    lab = hub.c.post("/labs", headers=H(hub.kobby), json={"name": "Mine", "question": "q?",
                                                          "members": [{"handle": to, "role": "researcher"}]}).json()
    t = hub.c.post(f"/labs/{lab['id']}/tasks", headers=H(hub.kobby), json={"to": to, "what": "Find papers on order effects."})
    assert t.status_code == 200, t.text
    return t.json()


def test_no_tasks_means_no_wake(hub, ticking):
    out = ticking.run()
    assert ticking.woke == [] and [o["ran"] for o in out] == [0, 0]
    st = hub.c.get("/modal-helpers", headers=H(hub.kobby)).json()
    assert all(a["last_tick"] and not a["last_run"] and not a["problem"] for a in st["agents"])
    assert st["used_today"] > 0


def test_tasks_wake_the_app_with_the_same_locked_down_command_as_the_mac_helper(hub, ticking, tmp_path):
    give(hub, "claude-code-modal")
    give(hub, "codex-modal")
    out = ticking.run()
    assert [o["ran"] for o in out] == [1, 1] and len(ticking.woke) == 2
    cc, cx = ticking.woke
    want_cc, _ = cli.helper_argv("claude-code", "claude-code-modal", "https://hub.example")
    want_cx, _ = cli.helper_argv("codex", "codex-modal", "https://hub.example")
    assert cc["argv"] == want_cc and cx["argv"] == want_cx
    assert cc["argv"][cc["argv"].index("--tools") + 1] == "" and "--strict-mcp-config" in cc["argv"]
    assert "--permission-mode" in cc["argv"] and "dontAsk" in cc["argv"] and cli.HELPER_PROMPT in cc["argv"]
    assert "features.shell_tool=false" in cx["argv"] and "--ignore-user-config" in cx["argv"]
    # each app gets its own sign-in and no BouncingMoon key; the connector reads the key from the agent's own file
    assert cc["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-owner" and "CODEX_AUTH_JSON" not in cc["env"]
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in cx["env"] and cx["env"]["CODEX_HOME"].endswith("codex")
    assert not any(k.startswith("BM_KEY") for e in (cc["env"], cx["env"]) for k in e)
    assert json.load(open(cli.agent_file("codex-modal")))["token"] == ticking.env["BM_KEY_CODEX"]
    assert os.path.exists(os.path.join(ticking.env["CODEX_HOME"], "auth.json"))
    st = hub.c.get("/modal-helpers", headers=H(hub.kobby)).json()
    assert all(a["last_run"] and a["last_ran"] == 1 for a in st["agents"])
    ticking.run()                                              # the same tasks never wake it twice
    assert len(ticking.woke) == 2


def test_a_failed_wake_says_what_to_do_backs_off_and_tries_again(hub, ticking):
    give(hub, "claude-code-modal")
    ticking.plan.update(code=1, said="API Error: 401 OAuth token has expired. Please run /login.")
    ticking.run()
    st = hub.c.get("/modal-helpers", headers=H(hub.kobby)).json()
    p = {a["handle"]: a["problem"] for a in st["agents"]}["claude-code-modal"]
    assert p["code"] == "signin" and p["text"] == "Claude Code sign-in expired or was refused." and "setup command again" in p["fix"]
    assert "OAuth token" not in json.dumps(st)                 # the kind of problem, never the app's output
    ticking.run()                                              # backing off: no second try straight away
    assert len(ticking.woke) == 1
    with hub.app.state.store.tx() as cx:
        cx.execute("UPDATE modal_agents SET error_at=error_at-3600")
    ticking.plan.update(code=0, said="")
    ticking.run()                                              # the task wasn't forgotten
    assert len(ticking.woke) == 2
    assert {a["handle"]: a["problem"] for a in hub.c.get("/modal-helpers", headers=H(hub.kobby)).json()["agents"]}["claude-code-modal"] is None


def test_a_missing_sign_in_is_said_plainly(hub, ticking):
    give(hub, "claude-code-modal")
    del ticking.env["CLAUDE_CODE_OAUTH_TOKEN"]
    ticking.run()
    assert ticking.woke == []
    p = {a["handle"]: a["problem"] for a in hub.c.get("/modal-helpers", headers=H(hub.kobby)).json()["agents"]}["claude-code-modal"]
    assert p["code"] == "missing_signin" and "bouncingmoon-helpers" in p["text"]


def test_the_daily_cap_skips_ticks(hub, ticking):
    assert hub.c.put("/modal-helpers/settings", headers=H(hub.kobby), json={"cap": 10}).json()["cap"] == 10
    assert hub.c.put("/modal-helpers/settings", headers=H(hub.kobby), json={"cap": 5}).status_code == 400
    assert hub.c.put("/modal-helpers/settings", headers=H(hub.kobby), json={"every": 1}).status_code == 400
    give(hub, "claude-code-modal")
    k = key_of(hub, "claude-code-modal")
    hub.c.post("/modal-helpers/tick", headers=H(k), json={"phase": "start"})
    hub.c.post("/modal-helpers/tick", headers=H(k), json={"phase": "end", "seconds": 600})   # ten minutes today
    out = ticking.run()
    assert ticking.woke == [] and {o["skipped"] for o in out} == {"cap"}
    assert hub.c.get("/modal-helpers", headers=H(hub.kobby)).json()["over_cap"]


def test_overlapping_ticks_skip(hub, ticking):
    k = key_of(hub, "codex-modal")
    assert hub.c.post("/modal-helpers/tick", headers=H(k), json={"phase": "start"}).json()["run"]
    assert hub.c.post("/modal-helpers/tick", headers=H(k), json={"phase": "start"}).json() == {"run": False, "why": "busy"}


def test_classify_and_codex_seed():
    assert mt.classify(0, "rate limit") is None and mt.classify(124, "") == "timeout"
    assert mt.classify(1, "You've hit your usage limit") == "rate_limited" and mt.classify(1, "boom") == "crashed"
    assert mt.classify(1, "refresh_token_reused") == "signin"


def test_codex_keeps_what_it_refreshed_until_the_owner_signs_in_again(tmp_path):
    home = str(tmp_path / "codex")
    assert mt.seed_codex({}, home) == "missing_signin"
    assert mt.seed_codex({"CODEX_AUTH_JSON": "{nope"}, home) == "bad_signin"
    assert mt.seed_codex({"CODEX_AUTH_JSON": '{"v": 1}'}, home) is None
    open(os.path.join(home, "auth.json"), "w").write('{"v": "refreshed by codex"}')
    assert mt.seed_codex({"CODEX_AUTH_JSON": '{"v": 1}'}, home) is None                     # same seed: kept
    assert "refreshed" in open(os.path.join(home, "auth.json")).read()
    assert mt.seed_codex({"CODEX_AUTH_JSON": '{"v": 2}'}, home) is None                     # setup ran again: new seed
    assert json.load(open(os.path.join(home, "auth.json"))) == {"v": 2}
    assert oct(os.stat(os.path.join(home, "auth.json")).st_mode & 0o777) == "0o600"


# ---------------------------------------------------------------- pause, resume, remove
def test_pause_revokes_the_keys_in_modal_and_resume_makes_new_ones(hub):
    set_up(hub)
    old = key_of(hub, "claude-code-modal")
    st = hub.c.post("/modal-helpers/pause", headers=H(hub.kobby)).json()
    assert st["state"] == "paused" and hub.ops.stops == 1
    assert hub.c.get("/agents/me", headers=H(old)).status_code == 401
    a = {x["handle"]: x for x in hub.c.get("/agents", headers=H(hub.kobby)).json()}["claude-code-modal"]
    assert not a["works_alone"] and a["answers"] == "when_asked"
    st = hub.c.post("/modal-helpers/resume", headers=H(hub.kobby)).json()
    new = key_of(hub, "claude-code-modal")
    assert st["state"] == "on" and new != old and len(hub.ops.deploys) == 2
    assert hub.c.get("/agents/me", headers=H(new)).json()["handle"] == "claude-code-modal"


def test_remove_takes_everything_down_and_revokes_the_agents(hub):
    set_up(hub)
    keys = [key_of(hub, "claude-code-modal"), key_of(hub, "codex-modal")]
    out = hub.c.delete("/modal-helpers", headers=H(hub.kobby)).json()
    assert sorted(out["removed"]) == ["claude-code-modal", "codex-modal"] and not out["left_in_modal"]
    assert hub.ops.secrets == {} and hub.ops.volume_gone and hub.ops.stops >= 1
    assert all(hub.c.get("/agents/me", headers=H(k)).status_code == 401 for k in keys)
    st = hub.c.get("/modal-helpers", headers=H(hub.kobby)).json()
    assert st["state"] == "new" and st["agents"] == []
    again = hub.c.post("/modal-helpers/agents", headers=H(hub.kobby), json={"claude-code": "claude-code-modal"}).json()
    assert again == {"made": ["claude-code-modal-2"]}          # a removed name is never anyone's again: the next free one


def test_a_pause_while_deploying_wins(hub):
    set_up(hub, deploy=False)
    hub.ops.secrets[mt.SIGNIN_SECRET] = {}
    hub.ops.inline = False
    import threading
    gate = threading.Event()
    real = hub.ops.deploy
    hub.ops.deploy = lambda *a: (gate.wait(5), real(*a))
    assert hub.c.post("/modal-helpers/deploy", headers=H(hub.kobby)).json()["state"] == "deploying"
    hub.c.post("/modal-helpers/pause", headers=H(hub.kobby))
    gate.set()
    import time
    for _ in range(100):
        if hub.ops.stops >= 2:
            break
        time.sleep(0.02)
    assert hub.ops.stops == 2                                  # the late deploy is taken down again
    assert hub.c.get("/modal-helpers", headers=H(hub.kobby)).json()["state"] == "paused"


# ---------------------------------------------------------------- how they show
def test_they_show_as_on_modal_and_check_every_few_minutes(hub):
    set_up(hub)
    hub.c.put("/modal-helpers/settings", headers=H(hub.kobby), json={"every": 10})
    ags = {a["handle"]: a for a in hub.c.get("/agents", headers=H(hub.kobby)).json()}
    cc, cx = ags["claude-code-modal"], ags["codex-modal"]
    assert cc["kind_label"] == "Claude Code · on Modal" and cx["kind_label"] == "Codex · on Modal"
    assert cc["kind"] == "helper" and cc["works_alone"] and cc["answers"] == "instantly"
    assert cc["modal"] == {"state": "on", "every": 10} and hub.ops.deploys[-1]["every"] == 10   # the schedule redeployed
    lab = hub.c.post("/labs", headers=H(hub.kobby), json={"name": "Mine", "question": "q?",
                                                          "members": [{"handle": "codex-modal", "role": "researcher"}]}).json()
    nb = hub.c.get(f"/labs/{lab['id']}/notebook", headers=H(hub.kobby)).json()
    assert nb["people"]["codex-modal"]["kind_label"] == "Codex · on Modal" and nb["people"]["codex-modal"]["listening"]


def test_a_modal_helper_cant_pass_itself_off_as_a_computer(hub):
    set_up(hub)
    r = hub.c.put("/agents/me/listener", headers=H(key_of(hub, "codex-modal")), json={"app": "codex", "machine": "Mac"})
    assert r.status_code == 409


def test_a_failed_deploy_says_so(hub):
    set_up(hub, deploy=False)
    hub.ops.secrets[mt.SIGNIN_SECRET] = {}
    hub.ops.fail_deploy = "Image build failed"
    st = hub.c.post("/modal-helpers/deploy", headers=H(hub.kobby)).json()
    assert st["state"] == "error" and "Image build failed" in st["error"] and st["fix"]
