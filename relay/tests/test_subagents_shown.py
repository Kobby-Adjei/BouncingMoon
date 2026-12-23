"""Subagents a Full Claude Code wake starts show on the task they worked for, read from Claude Code's own record of each
(helper release 18), and `helper full on` reaches the owner's Agents sheet within one poll (Dec 23: three subagents ran
for task 1644 and nothing showed them; the sheet said Full was off until the next wake)."""
import json
import os
import pathlib
import time

import pytest

from relay import cli
from relay.notebook import subagents_of, subagents_words
from relay.tests.test_full_claude_code import CcHub, give, hub, installed, notebook  # noqa: F401  (fixtures)
from relay.tests.test_helper import FakeHub, fake_bin, home  # noqa: F401  (fixtures)
from relay.tests.test_hosted import H
from relay.tests.test_web import _cut_js, _node, app_files

URL = "https://hub.example.com"


def meta(root, folder, session, name, mtime=None, **m):
    d = root / cli.re.sub(r"[^A-Za-z0-9]", "-", folder) / session / "subagents"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"agent-{name}.meta.json"
    p.write_text(json.dumps({"agentType": "general-purpose", "finished": True, "model": "claude-sonnet-5-5", **m}))
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


# ------------------------------------------------------------------ the helper reads Claude Code's own record
def test_the_helper_reads_the_subagents_claude_code_started_in_that_folder_since_the_wake(home, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    ws, root, now = "/Users/k/.relay/helper/cc/notebooks/lab_aaaa1111", home / ".claude" / "projects", time.time()
    assert cli.claude_projects_dir() == str(root)
    meta(root, ws, "s1", "a", now - 5, description="Noise  control\nmodule", toolUseId="toolu_2")
    meta(root, ws, "s1", "b", now - 9, description="Translator best-case module", toolUseId="toolu_1")
    meta(root, ws, "s2", "c", now - 3, description="Noise control module", toolUseId="toolu_2")       # the same call: once
    meta(root, ws, "s0", "old", now - 3600, description="last night's", toolUseId="toolu_0")         # an earlier wake
    meta(root, ws, "s1", "d", now - 1, description="", finished=False)                               # said nothing
    meta(root, ws + "x", "s9", "e", now, description="another notebook's", toolUseId="toolu_9")
    (root / "-Users-k--relay-helper-cc-notebooks-lab-aaaa1111" / "s1" / "subagents" / "agent-bad.meta.json").write_text("{no")
    got = cli.subagents_since(ws, now - 60)
    assert [(x["id"], x["what"], x["finished"]) for x in got] == [
        ("toolu_1", "Translator best-case module", True), ("toolu_2", "Noise control module", True),
        ("agent-d", "(no description)", False)]
    assert got[0]["model"] == "claude-sonnet-5-5"
    assert cli.subagents_since(ws, now + 60) == [] and cli.subagents_since("/nowhere", 0) == []
    other = home / "cfg"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))                    # Claude Code's own setting for where it keeps them
    meta(other / "projects", ws, "s1", "z", now, description="from the other folder", toolUseId="toolu_z")
    assert [x["what"] for x in cli.subagents_since(ws, now - 60)] == ["from the other folder"]
    assert [x["what"] for x in cli.subagents_since(ws, now - 60, {})] != ["from the other folder"]   # the wake's env decides


def test_a_full_wake_tells_the_hub_its_subagents(installed, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(cli, "HEALTH", {})
    monkeypatch.setattr(cli, "FULL", {})
    cli.helper_full("cc", True, URL)
    tasks = [{"id": 3, "turn": 5, "giver": "ama", "lab": "lab_aaaa1111", "full": True, "what": "why chain"},
             {"id": 4, "turn": 6, "giver": "zed", "lab": "lab_bbbb2222", "full": False, "what": "a shared one"}]

    def wake(run, app, hub, me, env, *a):
        if env.get("RELAY_MODE") == "full":
            meta(pathlib.Path(os.environ["HOME"]) / ".claude" / "projects", cli.full_workspace("cc", "lab_aaaa1111"), "s1", "a", description="Noise control module", toolUseId="toolu_1")
        return 0
    monkeypatch.setattr(cli, "_wake", wake)
    hub, said = CcHub(tasks), []
    cli.listen(hub, app="claude-code", once=True, log=said.append)
    sent = [b for p, b in hub.puts if p == "/agents/me/subagents"]
    assert len(sent) == 1 and sent[0]["lab"] == "lab_aaaa1111" and sent[0]["tasks"] == [3]       # the full wake only
    assert [x["what"] for x in sent[0]["subagents"]] == ["Noise control module"]
    assert sent[0]["since"] <= sent[0]["now"] <= time.time()                       # its clock now too: the hub reads since by its own
    assert any("started 1 subagent: Noise control module" in m for m in said)


class Stop(Exception):
    pass


def test_helper_full_on_reaches_the_hub_within_one_poll(installed, monkeypatch):
    monkeypatch.setattr(cli, "HEALTH", {})
    monkeypatch.setattr(cli, "FULL", {})
    polls = []

    class Hub(CcHub):
        def get(self, path, **kw):
            if path == "/tasks/mine":
                polls.append(1)
                if len(polls) == 1:
                    cli.helper_full("cc", True, URL)                       # the owner turns it on while it waits
                    return {"tasks": [], "cursor": 0}
                raise Stop
            return super().get(path, **kw)
    hub = Hub([])
    with pytest.raises(Stop):
        cli.listen(hub, app="claude-code", log=lambda m: None)
    full = [b.get("full") for p, b in hub.puts if p == "/agents/me/listener"]
    assert full[0] is False and full[-1] is True and len(polls) == 2     # said before the second poll, not at the next check


# ------------------------------------------------------------------ the hub keeps them on the task they worked for
def test_the_hub_keeps_subagents_on_the_tasks_the_wake_worked_on(hub, monkeypatch):
    c, kobby, ama, zed, cc = hub
    lab = notebook(c, ama, "Mine", ["ama-cc", "zed"])
    a = give(c, ama, lab, "an older task")
    with c.app.state.store.tx() as db:                                                # last touched well before the wake
        db.execute("UPDATE lab_tasks SET touched=touched-600, created=created-600 WHERE id=?", (a,))
    since = time.time()
    b = give(c, ama, lab, "the why chain")
    theirs = give(c, ama, lab, "zed's own", to="zed")
    sub = lambda i, what, done=True: {"id": f"toolu_{i}", "what": what, "model": "claude-sonnet-5-5", "finished": done}
    put = lambda body: c.put("/agents/me/subagents", headers=H(cc), json=body)

    news = []
    store = c.app.state.store
    real = store.news
    monkeypatch.setattr(store, "news", lambda *hs: news.append(hs) or real(*hs))
    r = put({"lab": lab, "tasks": [a, b], "since": since, "subagents": [sub(1, "Noise control module", False)]})
    assert r.status_code == 200 and r.json() == {"tasks": [b], "subagents": 1}       # the one it touched during the wake
    assert ("ama",) in news and any("zed" in hs for hs in news)                       # every open view of the notebook looks again
    put({"lab": lab, "tasks": [a, b], "since": since, "subagents": [sub(1, "Noise control module"), sub(2, "Confidence module")]})
    cells = {x["task"]: x for x in c.get(f"/labs/{lab}/notebook", headers=H(ama)).json()["cells"] if x["kind"] == "task"}
    assert cells[b]["subagents"] == [{"what": "Noise control module", "model": "claude-sonnet-5-5", "finished": True},
                                     {"what": "Confidence module", "model": "claude-sonnet-5-5", "finished": True}]   # merged by id
    assert "subagents" not in cells[a]
    with c.app.state.store.tx() as db:                                                # neither touched since this wake began
        db.execute("UPDATE lab_tasks SET touched=touched-600 WHERE id=?", (b,))
    assert put({"lab": lab, "tasks": [a, b], "since": time.time(), "now": time.time(), "subagents": [sub(3, "x")]}).json()["tasks"] == [a]   # else its first
    assert put({"lab": lab, "tasks": [theirs], "since": since, "subagents": [sub(4, "x")]}).status_code == 404   # never another's task
    assert put({"lab": "lab_other", "tasks": [b], "since": since, "subagents": [sub(5, "x")]}).status_code == 404
    assert c.put("/agents/me/subagents", headers=H(ama), json={"lab": lab, "tasks": [b], "since": since,
                                                                 "subagents": [sub(6, "x")]}).status_code == 404         # her agent's task isn't hers to label
    for k in range(2):
        put({"lab": lab, "tasks": [b], "since": since, "subagents": [sub(100 + k * 40 + i, f"m{k * 40 + i}") for i in range(40)]})
    kept = [x for x in c.get(f"/labs/{lab}/notebook", headers=H(ama)).json()["cells"] if x.get("task") == b][0]["subagents"]
    assert len(kept) == 50 and kept[-1]["what"] == "m79"                             # the newest 50
    put({"lab": lab, "tasks": [b], "since": since, "subagents": [sub(79 + 100, " \n ")]})   # only spaces: not a blank line
    kept = [x for x in c.get(f"/labs/{lab}/notebook", headers=H(ama)).json()["cells"] if x.get("task") == b][0]["subagents"]
    assert len(kept) == 50 and kept[-1]["what"] == "(no description)"


def test_a_mac_clock_ahead_or_behind_still_finds_the_task_the_wake_worked_on(hub):
    c, kobby, ama, zed, cc = hub
    lab = notebook(c, ama, "Mine", ["ama-cc"])
    a = give(c, ama, lab, "an older task")
    with c.app.state.store.tx() as db:
        db.execute("UPDATE lab_tasks SET touched=touched-600, created=created-600 WHERE id=?", (a,))
    began = time.time() - 30                                                          # the wake began 30 s ago (hub clock)
    b = give(c, ama, lab, "the why chain")
    with c.app.state.store.tx() as db:                                                # worked on 5 s into the wake
        db.execute("UPDATE lab_tasks SET touched=? WHERE id=?", (began + 5, b))
    put = lambda body: c.put("/agents/me/subagents", headers=H(cc), json=body).json()["tasks"]
    sub = [{"id": "toolu_1", "what": "Noise control module", "finished": True}]
    for off in (-3600, -120, -5, 0, 5, 120, 3600):                                   # the Mac's clock, off by this much
        helper_now = time.time() + off
        assert put({"lab": lab, "tasks": [a, b], "since": began + off, "now": helper_now, "subagents": sub}) == [b], off
    assert put({"lab": lab, "tasks": [a, b], "since": began + 3600, "subagents": sub}) == [a]     # no `now`: as before, its first
    assert put({"lab": lab, "tasks": [a, b], "since": began, "now": began - 50, "subagents": sub}) == [a]   # a wake in the future: now
    assert put({"lab": lab, "tasks": [a, b], "since": 0, "now": time.time(), "subagents": sub}) == [a, b]   # longer than a wake: two hours
    nan = '{"lab": "%s", "tasks": [%d], "since": NaN, "subagents": [{"id": "x", "what": "y"}]}' % (lab, b)
    assert c.put("/agents/me/subagents", headers={**H(cc), "Content-Type": "application/json"}, content=nan).status_code == 422


def test_turning_full_on_or_off_makes_the_owners_app_look_again(hub, monkeypatch):
    c, kobby, ama, zed, cc = hub
    news = []
    store = c.app.state.store
    real = store.news
    monkeypatch.setattr(store, "news", lambda *hs: news.append(hs) or real(*hs))
    say = lambda full: c.put("/agents/me/listener", headers=H(cc), json={"app": "claude-code", "full": full})
    say(True)
    assert ("ama",) in news
    news.clear()
    say(True)
    assert news == []                                                                 # the same again: nothing new to see
    say(False)
    assert ("ama",) in news


# ------------------------------------------------------------------ the line under the task, in the app and on the shared page
def test_the_line_says_how_many_and_what_each_did():
    subs = subagents_of(json.dumps([{"id": "1", "what": "Noise control module", "finished": True},
                                    {"id": "2", "what": "Confidence module", "finished": False}, {"id": "3"}, "junk"]))
    assert subagents_words(subs) == "Used 2 subagents: Noise control module · Confidence module (didn't finish)"
    assert subagents_words(subs[:1]) == "Used 1 subagent: Noise control module"
    assert subagents_words([]) is None and subagents_of("{bad") == [] and subagents_of('{"a": 1}') == []
    js, _ = app_files()
    assert "modelLine(c), subagentsLine(c)," in js
    got = _node("const h = (tag, props, ...ch) => ({ tag, props: props || {}, ch });\n" + _cut_js(js, "function subagentsWords") + _cut_js(js, "function subagentsLine") + r"""
const one = subagentsLine({ id: "t7", subagents: [{ what: "Noise control module", finished: true }, { what: "Confidence module", finished: false }] });
console.log(JSON.stringify({ text: one.ch[0].props.text, cls: one.props.class, dim: one.ch[0].props.class,
  none: subagentsLine({ id: "t8" }), single: subagentsWords([{ what: "A", finished: true }]) }));""")
    assert got == {"text": subagents_words(subs), "cls": "checks", "dim": "dim", "none": None, "single": "Used 1 subagent: A"}


def test_the_shared_page_shows_the_same_line():
    from relay import readonly
    src = open(readonly.__file__).read()
    assert "subagents_words(c.get(\"subagents\"))" in src
