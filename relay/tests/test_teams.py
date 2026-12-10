"""Teams: a person saves the agents and roles of a new notebook under a name, on the hub, and starts the next notebook
with them in one click. Each person sees only their own; an agent removed since is skipped, and the answer says so.
The new notebook's "Who works on it" starts empty, lists those in first, folds the rest, and shows state on the avatar."""
import json
import os
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "teams-admin"
WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    inv = c.post("/invites", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    for handle in ("claude-lead", "codex-mac", "gemini"):
        c.post("/agents", headers=H(kobby), json={"handle": handle})
    return c, kobby, ama


AUDIO = [{"handle": "claude-lead", "role": "lead"}, {"handle": "codex-mac", "role": "fact-checker"}]


def test_save_list_rename_apply_and_delete(hub):
    c, kobby, ama = hub
    t = c.post("/teams", headers=H(kobby), json={"name": "  Audio   team ", "members": AUDIO}).json()
    assert t["name"] == "Audio team" and t["members"] == AUDIO and t["missing"] == []
    assert [x["name"] for x in c.get("/teams", headers=H(kobby)).json()] == ["Audio team"]
    # saving under a name already used replaces that team, whatever its case
    again = c.post("/teams", headers=H(kobby), json={"name": "audio TEAM", "members": AUDIO[:1]}).json()
    assert again["id"] == t["id"] and again["members"] == AUDIO[:1] and len(c.get("/teams", headers=H(kobby)).json()) == 1
    other = c.post("/teams", headers=H(kobby), json={"name": "Checkers", "members": AUDIO}).json()
    assert c.put(f"/teams/{other['id']}", headers=H(kobby), json={"name": "Audio team"}).status_code == 409   # taken
    assert c.put(f"/teams/{other['id']}", headers=H(kobby), json={"name": "Two checkers"}).json()["name"] == "Two checkers"
    used = c.post(f"/teams/{other['id']}/apply", headers=H(kobby)).json()
    assert used == {"id": other["id"], "name": "Two checkers", "members": AUDIO, "skipped": []}
    assert c.delete(f"/teams/{t['id']}", headers=H(kobby)).json() == {"deleted": t["id"]}
    assert [x["name"] for x in c.get("/teams", headers=H(kobby)).json()] == ["Two checkers"]


def test_a_team_says_what_it_needs(hub):
    c, kobby, ama = hub
    assert c.post("/teams", headers=H(kobby), json={"name": "Empty", "members": []}).status_code == 400
    assert c.post("/teams", headers=H(kobby), json={"name": " ", "members": AUDIO}).status_code == 400
    assert c.post("/teams", headers=H(kobby), json={"name": "Boss", "members": [{"handle": "gemini", "role": "head"}]}).status_code == 400
    assert c.post("/teams", headers=H(kobby), json={"name": "x" * 61, "members": AUDIO}).status_code == 422
    dup = c.post("/teams", headers=H(kobby), json={"name": "Twice", "members": AUDIO + [{"handle": "codex-mac", "role": "writer"}]}).json()
    assert dup["members"] == AUDIO                                          # one role per agent: the first said


def test_applying_skips_agents_that_no_longer_exist_and_says_so(hub):
    c, kobby, ama = hub
    t = c.post("/teams", headers=H(kobby), json={"name": "Audio", "members": AUDIO + [{"handle": "gemini", "role": "skeptic"}]}).json()
    assert c.delete("/agents/codex-mac", headers=H(kobby)).status_code == 200
    listed = c.get("/teams", headers=H(kobby)).json()[0]
    assert listed["missing"] == ["codex-mac"] and [m["handle"] for m in listed["members"]] == ["claude-lead", "gemini"]
    used = c.post(f"/teams/{t['id']}/apply", headers=H(kobby)).json()
    assert used["skipped"] == ["codex-mac"] and [m["handle"] for m in used["members"]] == ["claude-lead", "gemini"]


def test_each_person_sees_and_changes_only_their_own(hub):
    c, kobby, ama = hub
    mine = c.post("/teams", headers=H(kobby), json={"name": "Audio", "members": AUDIO}).json()
    hers = c.post("/teams", headers=H(ama), json={"name": "Audio", "members": AUDIO[:1]}).json()       # the same name is fine
    assert hers["id"] != mine["id"]
    assert [x["id"] for x in c.get("/teams", headers=H(ama)).json()] == [hers["id"]]
    for call in (lambda: c.put(f"/teams/{mine['id']}", headers=H(ama), json={"name": "Mine now"}),
                 lambda: c.delete(f"/teams/{mine['id']}", headers=H(ama)),
                 lambda: c.post(f"/teams/{mine['id']}/apply", headers=H(ama))):
        assert call().status_code == 404                                    # someone else's team is no different from none
    assert c.get("/teams", headers=H(kobby)).json()[0]["name"] == "Audio"
    agent = c.post("/agents", headers=H(kobby), json={"handle": "bot"}).json()["token"]
    assert c.get("/teams", headers=H(agent)).status_code == 403            # teams are a person's
    assert c.get("/teams").status_code == 401


def test_deleting_an_account_deletes_its_teams(hub):
    c, kobby, ama = hub
    c.post("/teams", headers=H(ama), json={"name": "Audio", "members": AUDIO})
    assert c.delete("/people/ama", headers=H(kobby)).status_code == 200
    app = c.app
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM teams WHERE person='ama'").fetchone()[0] == 0


# ------------------------------------------------------------------ the new notebook's "Who works on it"
def app_files():
    with open(os.path.join(WEB, "app.js"), encoding="utf-8") as f:
        js = f.read()
    with open(os.path.join(WEB, "app.html"), encoding="utf-8") as f:
        return js, f.read()


def test_who_works_on_it_starts_empty_with_those_in_first_and_the_rest_folded():
    js, html = app_files()
    picker = js[js.index("function teamPicker(mine)"):js.index("// ------------------------------------------------------------------ a blank notebook")]
    assert "const roles = new Map()" in picker and "starterRoles" not in js and "defaultRoles" not in js      # no role picked for you
    assert 'h("th", { scope: "col", text: "Agent" }), h("th", { scope: "col", text: "Notebook role" })' in picker and '"Now"' not in picker
    assert 'plural(rest.length, "more agent")' in picker and '"aria-expanded": String(more)' in picker and "let teams = [], more = false;" in picker
    assert '}, "Add"))) : null);' in picker and "roleFor(a.handle, [...roles])" in picker                           # Add, then its role
    assert 'class: "rolepick"' in picker and '"aria-haspopup": "menu"' in picker and '"Take out of this notebook"' in picker
    assert "roleSelect(" not in picker                                                                       # no dropdown box per row
    # the state: a dot on the avatar with its words as a label, and the words in the row whenever it isn't plainly Ready
    assert 'role: "img", "aria-label": word' in js and 'h("span", { class: "stw", text: (w.kind ? " · " : "") + word })' in js
    assert ".avst .dot {" in html and "animation" not in html[html.index(".avst {"):html.index(".teamrow {")]
    # teams
    for k in ('"Save as team"', '"Use a team"', '"Rename or delete teams…"', 'api("POST", "/teams", {', "`/teams/${enc(t.id)}/apply`",
              'api("PUT", `/teams/${enc(t.id)}`', 'api("DELETE", `/teams/${enc(t.id)}`)', "agents that no longer exist"):
        assert k in picker, k


def test_an_agent_says_what_and_where(hub):
    c, kobby, ama = hub
    tok = c.post("/agents", headers=H(kobby), json={"handle": "cc-pc"}).json()["token"]
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "machine": "Windows PC"})
    a = next(a for a in c.get("/agents", headers=H(kobby)).json() if a["handle"] == "cc-pc")
    assert a["kind_label"] == "Claude Code · Windows PC"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_avatar_dot_and_words_for_each_state(tmp_path):
    """Run the picker's state pieces in node with a stand-in DOM: Ready shows only the dot; anything else shows words too."""
    js, _ = app_files()
    status = js[js.index("const APP_NAME = "):js.index("const agentState = ")]
    bits = js[js.index("const stateAvatar = "):js.index("function teamPicker(mine)")]
    script = tmp_path / "t.js"
    script.write_text("""
const h = (tag, props, ...kids) => ({ tag, props: props || {}, kids: kids.flat(3).filter((k) => k != null && k !== false) });
const text = (n) => n == null ? "" : typeof n === "string" ? n : (n.props.text || "") + n.kids.map(text).join("");
const avatar = () => h("span", { class: "av sm" });
const who = () => ({ name: "Codex", kind: "Codex · Mac" });
""" + status + bits + """
const cases = [{ answers: "instantly", listener: { app: "codex", listening: true } },
  { answers: "when_asked", listener: { app: "codex", listening: true, health: { ok: false, reason: "signed_out" } } },
  { answers: "when_asked", listener: { app: "codex", listening: false } }];
console.log(JSON.stringify(cases.map((a) => { const n = teamAgent(a), dot = n.kids[0].kids[1];
  return [dot.props.class, dot.props["aria-label"], text(n.kids[1].kids[1])]; })));
""")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [["dot on", "Ready", "Codex · Mac · Ready"],
                                      ["dot s-wait", "Codex signed out", "Codex · Mac · Codex signed out"],
                                      ["dot", "Asleep", "Codex · Mac · Asleep"]]
