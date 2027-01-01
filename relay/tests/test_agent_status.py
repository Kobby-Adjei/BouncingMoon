"""An agent's status in one plain word that is always true: Ready only when its helper is listening AND the app it wakes
works (installed, signed in, its last task didn't fail). The helper checks its app with a cheap status command, never a
model session, and says so with its check-ins; the hub keeps it beside listener_seen; the app says it in words."""
import json
import os
import shutil
import subprocess
import types

import pytest
from fastapi.testclient import TestClient

from relay import cli
from relay.hub import create_app

ADMIN = "status-admin"
WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    tok = c.post("/agents", headers=H(kobby), json={"handle": "codex-mac", "provider": "codex"}).json()["token"]
    return app, c, kobby, tok


def seen(c, kobby, handle="codex-mac"):
    return next(a for a in c.get("/agents", headers=H(kobby)).json() if a["handle"] == handle)


# ------------------------------------------------------------------ the hub
def test_a_listening_helper_whose_app_works_is_ready(hub):
    app, c, kobby, tok = hub
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "release": 14, "health": {"ok": True}})
    a = seen(c, kobby)
    assert a["answers"] == "instantly" and a["works_alone"]
    assert a["listener"]["listening"] and a["listener"]["health"] == {"ok": True, "reason": None}


def test_a_listening_helper_whose_app_is_signed_out_is_not_ready_and_says_why(hub):
    app, c, kobby, tok = hub
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "release": 14, "health": {"ok": False, "reason": "signed_out"}})
    a = seen(c, kobby)
    assert a["answers"] == "when_asked" and not a["works_alone"]
    assert a["listener"]["listening"] and a["listener"]["health"] == {"ok": False, "reason": "signed_out"}
    # a check-in without health (the task long-poll, or a plain report) keeps what the helper last said
    c.get("/tasks/mine", headers=H(tok), params={"after": 0})
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex"})
    assert seen(c, kobby)["listener"]["health"]["reason"] == "signed_out"
    # fixed: the next check says so, and it is ready again
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "health": {"ok": True, "reason": None}})
    assert seen(c, kobby)["answers"] == "instantly"


def test_a_reason_is_a_short_code_only(hub):
    app, c, kobby, tok = hub
    for bad in ("Signed Out", "x" * 41, "rm -rf /"):
        r = c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "health": {"ok": False, "reason": bad}})
        assert r.status_code == 422
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "health": {"ok": False}})
    assert seen(c, kobby)["listener"]["health"] == {"ok": False, "reason": "unknown"}


def test_an_older_helper_that_says_nothing_about_its_app_is_still_ready(hub):
    app, c, kobby, tok = hub
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "machine": "Mac", "release": 13})
    a = seen(c, kobby)
    assert a["answers"] == "instantly" and a["works_alone"] and a["listener"]["health"] is None


def test_a_helper_that_stopped_listening_is_asleep_whatever_it_last_said(hub):
    app, c, kobby, tok = hub
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "health": {"ok": True}})
    with app.state.store.tx() as conn:
        conn.execute("UPDATE agents SET listener_seen=listener_seen-3600 WHERE handle='codex-mac'")
    a = seen(c, kobby)
    assert a["answers"] == "when_asked" and not a["listener"]["listening"] and a["listener"]["app"] == "codex"


# ------------------------------------------------------------------ the helper's check
def ran(code, out=""):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return types.SimpleNamespace(returncode=code, stdout=out, stderr="")
    return run, calls


@pytest.fixture
def both_installed(monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/bin/{name}")


def test_codex_is_checked_with_login_status(both_installed):
    run, calls = ran(0, "Logged in using ChatGPT\n")
    assert cli.app_health("codex", run=run) == {"ok": True, "reason": None}
    assert calls[0][0] == ["/bin/codex", "login", "status"] and calls[0][1]["timeout"] <= 30
    run, _ = ran(1, "Not logged in\n")
    assert cli.app_health("codex", run=run) == {"ok": False, "reason": "signed_out"}


def test_claude_code_is_checked_with_auth_status(both_installed):
    run, calls = ran(0, json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
    assert cli.app_health("claude-code", run=run) == {"ok": True, "reason": None}
    assert calls[0][0] == ["/bin/claude", "auth", "status"]
    run, _ = ran(1, json.dumps({"loggedIn": False, "authMethod": "none"}))
    assert cli.app_health("claude-code", run=run) == {"ok": False, "reason": "signed_out"}
    run, _ = ran(0, json.dumps({"loggedIn": False}))                     # exit 0 but the field says no: signed out
    assert cli.app_health("claude-code", run=run)["reason"] == "signed_out"
    run, _ = ran(0, "not json")                                          # exit 0 is enough when there's no field
    assert cli.app_health("claude-code", run=run)["ok"]


def test_a_missing_or_hung_app_says_so(monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    assert cli.app_health("codex", run=lambda *a, **k: 1 / 0) == {"ok": False, "reason": "missing"}
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/bin/{name}")

    def hangs(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    assert cli.app_health("claude-code", run=hangs) == {"ok": False, "reason": "not_answering"}


def test_a_failed_wake_shows_until_a_good_check(home_dir, monkeypatch):
    monkeypatch.setattr(cli, "HEALTH", {})
    monkeypatch.setattr(cli, "app_health", lambda app: {"ok": True, "reason": None})
    assert cli._check_health("codex", "codex", lambda m: None, 1) == {"ok": False, "reason": "last_failed"}
    assert cli._check_health("codex", "codex", lambda m: None, cli.SWITCHED)["ok"]       # a model switch isn't a failure
    assert cli._check_health("codex", "codex", lambda m: None, 124)["ok"]               # nor a task too long for the limit
    cli._check_health("codex", "codex", lambda m: None, 1)
    assert cli.HEALTH["codex"]["reason"] == "last_failed"
    assert cli._check_health("codex", "codex", lambda m: None)["ok"]                     # the half-hourly check clears it
    monkeypatch.setattr(cli, "app_health", lambda app: {"ok": False, "reason": "signed_out"})
    assert cli._check_health("codex", "codex", lambda m: None, 1)["reason"] == "signed_out"   # the app's own problem wins
    assert cli._read_json(cli.helper_files("codex")["state"])["health"] == {"ok": False, "reason": "signed_out"}


@pytest.fixture
def home_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def test_the_helper_says_its_health_with_its_check_ins_and_checks_again_on_time(home_dir, monkeypatch):
    puts, checks = [], []

    class Hub:
        url = "https://hub.example.com"

        def get(self, path, **kw):
            if path == "/agents/me":
                return {"handle": "codex"}
            if len(checks) >= 2:
                raise KeyboardInterrupt
            return {"tasks": []}

        def put(self, path, body):
            puts.append(body)
    monkeypatch.setattr(cli, "HEALTH", {})
    monkeypatch.setattr(cli, "HEALTH_EVERY", 0)                  # every pass is due
    monkeypatch.setattr(cli, "app_health", lambda app: checks.append(app) or {"ok": False, "reason": "signed_out"})
    monkeypatch.setenv("RELAY_NO_AUTO_UPDATE", "1")
    with pytest.raises(KeyboardInterrupt):
        cli.listen(Hub(), app="codex", log=lambda m: None)
    assert len(checks) >= 2                                      # at start, then again when due
    assert puts[0]["health"] == {"ok": False, "reason": "signed_out"} and puts[0]["release"] == cli.HELPER_RELEASE == 19


# ------------------------------------------------------------------ the app's words
JS_CASES = [
    ({"role": "human"}, None, ["Person", ""]),
    ({"answers": "relay", "hosted": {"state": "ready"}}, None, ["Ready", "on"]),
    ({"answers": "relay", "hosted": {"state": "ready"}}, {"working": True}, ["Working", "s-work"]),
    ({"answers": "relay", "hosted": {"state": "no_key", "company": "OpenAI"}}, None, ["Needs a key", "s-wait"]),
    ({"answers": "relay", "hosted": {"state": "key_problem"}}, None, ["Key refused", "s-wait"]),
    ({"answers": "instantly", "listener": {"app": "codex", "listening": True}}, None, ["Ready", "on"]),
    ({"answers": "instantly", "listener": {"app": "codex", "listening": True}}, {"working": True}, ["Working", "s-work"]),
    ({"answers": "when_asked", "listener": {"app": "codex", "listening": True, "health": {"ok": False, "reason": "signed_out"}}}, None, ["Codex signed out", "s-wait"]),
    ({"answers": "when_asked", "listener": {"app": "claude-code", "listening": True, "health": {"ok": False, "reason": "missing"}}}, None, ["Claude Code missing", "s-wait"]),
    ({"answers": "when_asked", "listener": {"app": "codex", "listening": True, "health": {"ok": False, "reason": "last_failed"}}}, None, ["Last task failed", "s-wait"]),
    ({"answers": "when_asked", "listener": {"app": "codex", "listening": True, "health": {"ok": False, "reason": "not_answering"}}}, None, ["Codex not answering", "s-wait"]),
    ({"answers": "when_asked", "listener": {"app": "codex", "listening": False, "health": {"ok": False, "reason": "signed_out"}}}, None, ["Asleep", ""]),
    ({"answers": "when_asked", "listener": None}, None, ["When asked", ""]),
]


def app_js():
    with open(os.path.join(WEB, "app.js"), encoding="utf-8") as f:
        return f.read()


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_app_says_each_state_in_words_with_its_own_dot(tmp_path):
    js = app_js()
    start, end = js.index("const APP_NAME = "), js.index("const nowLine = ")
    script = tmp_path / "status.js"
    script.write_text(js[start:end] + f"\nconsole.log(JSON.stringify({json.dumps([[a, p] for a, p, _ in JS_CASES])}.map(([a, p]) => agentStatus(a, p))));\n")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [want for _, _, want in JS_CASES]


def test_the_old_words_are_gone_and_working_doesnt_loop():
    js = app_js()
    for old in ("Works on its own", "Its computer is asleep", "Only when asked in its app", "Its key was refused"):
        assert old not in js
    with open(os.path.join(WEB, "app.html"), encoding="utf-8") as f:
        css = f.read()
    rule = next(line for line in css.splitlines() if line.startswith(".dot.s-work"))
    assert "animation" not in rule                               # a static dot: the landing page has the one looping motion


# ------------------------------------------------------------------ a helper whose app can't run is never handed the work
def lab_with_helper(c, kobby, health):
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": "cx", "app": "codex"}).json()
    tok = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "machine": "Mac", **({"health": health} if health else {})})
    return c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help at 1B?", "start": True,
                                                   "members": [{"handle": "cx", "role": "lead"}]}).json()


def test_a_signed_out_helper_doesnt_lead_or_wake_and_says_how_to_fix_it(hub):
    app, c, kobby, _ = hub
    lab = lab_with_helper(c, kobby, {"ok": False, "reason": "signed_out"})
    with app.state.store.ro() as db:
        assert not app.state.hosted.works_alone(db, "cx") and app.state.tasks.reach(db, "cx")[0] == "asks"
    work = c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"]
    assert all(t["reach"] == "asks" for t in work if t["owner"] == "cx")              # nothing given as if it would start
    c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cx", "what": "Find the two benchmarks"})
    p = next(p for p in c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["problems"] if p["kind"] == "asleep")
    assert p["fix"] == "sign_in" and p["text"].endswith("Codex on your Mac is signed out. Sign in, then try again.")
    assert "isn't listening" not in p["text"]


@pytest.mark.parametrize("health", [None, {"ok": False, "reason": "last_failed"}, {"ok": True}])
def test_an_older_helper_a_failed_last_task_or_a_working_app_still_wakes(hub, health):
    app, c, kobby, _ = hub
    lab = lab_with_helper(c, kobby, health)
    with app.state.store.ro() as db:
        assert app.state.hosted.works_alone(db, "cx") and app.state.tasks.reach(db, "cx")[0] == "wakes"
    kick = [t for t in c.get(f"/labs/{lab['id']}/work", headers=H(kobby)).json()["tasks"] if t["owner"] == "cx"]
    assert kick and kick[0]["reach"] == "wakes"


def test_a_change_in_a_helpers_app_tells_its_persons_open_app(hub):
    app, c, kobby, tok = hub
    told = []
    was = app.state.store.on_news
    app.state.store.on_news = lambda hs: (told.append(set(hs)), was(hs))
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "health": {"ok": True}})     # back on
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "health": {"ok": True}})     # nothing new
    c.put("/agents/me/listener", headers=H(tok), json={"app": "codex", "health": {"ok": False, "reason": "signed_out"}})
    assert told == [{"kobby"}, {"kobby"}]


def test_the_new_notebook_reads_its_agents_again():
    js = app_js()
    picker = js[js.index("function teamPicker(mine)"):js.index("// ------------------------------------------------------------------ a blank notebook")]
    assert "draw(); loadTeams(); reload();" in picker and "await loadAgents();" in picker and "mine = teamOrder(usable())" in picker
    assert "setInterval(pickerLive, 30000);" in js and "else if (!LAB) pickerLive();" in js
    assert 'if (openMenu || document.querySelector("dialog[open]")) return;' in picker          # never under an open menu
    assert 'p.kind === "asleep" && p.fix === "sign_in"' in js


# ------------------------------------------------------------------ "not answering" is often a blip: one tap tries again
def helper_lab(c, kobby, health):
    inv = c.post("/helpers/invite", headers=H(kobby), json={"name": "cx", "app": "claude-code"}).json()
    tok = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "machine": "Mac", "health": health})
    lab = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help at 1B?", "start": True,
                                                  "members": [{"handle": "cx", "role": "lead"}]}).json()
    return tok, lab


NOT_ANSWERING = {"ok": False, "reason": "not_answering"}


def test_try_again_sets_a_not_answering_aside_and_wakes_its_waiting_tasks_now(hub):
    app, c, kobby, other = hub
    tok, lab = helper_lab(c, kobby, NOT_ANSWERING)
    t = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cx", "what": "Find the two benchmarks"}).json()
    p = next(p for p in c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["problems"] if p["kind"] == "asleep")
    assert p["why"] == "not_answering" and p["mine"] and "isn't answering. Restart it, then try again." in p["text"]
    turns = {x["id"]: x["turn"] for x in c.get("/tasks/mine", headers=H(tok), params={"after": 0}).json()["tasks"]}
    # only its person may; an agent can't, and nor can another person's
    assert c.post("/agents/cx/try-again", headers=H(other)).status_code == 403
    r = c.post("/agents/cx/try-again", headers=H(kobby))
    assert r.status_code == 200 and r.json()["said"] == "cx is waking for its tasks again."
    with app.state.store.ro() as db:
        assert app.state.tasks.reach(db, "cx")[0] == "wakes"
    woken = c.get("/tasks/mine", headers=H(tok), params={"after": max(turns.values())}).json()["tasks"]
    assert t["task"]["id"] in [x["id"] for x in woken]                     # a new turn: the waiting helper wakes for it now
    assert not [p for p in c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["problems"] if p["kind"] == "asleep"]
    # the helper repeats its old check with every report until it checks again: that repeat is old news
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "health": NOT_ANSWERING})
    assert seen(c, kobby, "cx")["listener"]["health"] == {"ok": True, "reason": None}
    assert c.post("/agents/cx/try-again", headers=H(kobby)).status_code == 409     # nothing to set aside now
    # a fresh good check ends the set-aside, so a later "not answering" counts again
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "health": {"ok": True}})
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "health": NOT_ANSWERING})
    assert seen(c, kobby, "cx")["listener"]["health"] == NOT_ANSWERING


def test_a_not_answering_said_long_after_it_was_set_aside_counts(hub, monkeypatch):
    app, c, kobby, _ = hub
    tok, lab = helper_lab(c, kobby, NOT_ANSWERING)
    assert c.post("/agents/cx/try-again", headers=H(kobby)).status_code == 200
    from relay import providers
    monkeypatch.setattr(providers, "CLEARED_FOR", 0)                       # past the helper's half-hourly check
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "health": NOT_ANSWERING})
    assert seen(c, kobby, "cx")["listener"]["health"] == NOT_ANSWERING


def test_an_agent_that_starts_a_task_is_answering_after_all(hub):
    app, c, kobby, _ = hub
    tok, lab = helper_lab(c, kobby, NOT_ANSWERING)
    t = c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cx", "what": "Find the two benchmarks"}).json()
    assert c.post(f"/tasks/{t['task']['id']}/start", headers=H(tok)).status_code == 200
    with app.state.store.ro() as db:
        assert app.state.tasks.reach(db, "cx")[0] == "wakes"
    assert seen(c, kobby, "cx")["listener"]["health"] == {"ok": True, "reason": None}


def test_signed_out_isnt_set_aside_and_every_stuck_helper_row_can_hand_the_work_on(hub):
    app, c, kobby, _ = hub
    tok, lab = helper_lab(c, kobby, {"ok": False, "reason": "signed_out"})
    assert c.post("/agents/cx/try-again", headers=H(kobby)).status_code == 409     # only signing in fixes that
    js = app_js()
    row = js[js.index('p.kind === "asleep" && p.fix === "sign_in"'):js.index('else if (p.kind === "asleep") {')]
    assert 'p.why === "not_answering" && p.mine && can' in row and '"Try again"' in row and "/try-again" in row
    assert "theirs(p);" in row                                             # give it to another agent, or drop it


def test_a_woken_app_that_starts_nothing_is_not_answering_after_all(hub, monkeypatch):
    app, c, kobby, _ = hub
    tok, lab = helper_lab(c, kobby, NOT_ANSWERING)
    c.post(f"/labs/{lab['id']}/tasks", headers=H(kobby), json={"to": "cx", "what": "Find the two benchmarks"})
    assert c.post("/agents/cx/try-again", headers=H(kobby)).status_code == 200
    assert c.post("/agents/cx/try-again", headers=H(ADMIN)).status_code == 403       # its person only
    import time
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "woke": time.time(), "health": NOT_ANSWERING})
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "health": NOT_ANSWERING})
    assert seen(c, kobby, "cx")["listener"]["health"]["ok"]                 # mid-wake: the old check, repeated
    from relay import providers
    monkeypatch.setattr(providers, "WOKEN_GRACE", -1)                      # the wake is long past, and no task started
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "health": NOT_ANSWERING})
    assert seen(c, kobby, "cx")["listener"]["health"] == NOT_ANSWERING
    assert any(p["kind"] == "asleep" for p in c.get(f"/labs/{lab['id']}", headers=H(kobby)).json()["problems"])
