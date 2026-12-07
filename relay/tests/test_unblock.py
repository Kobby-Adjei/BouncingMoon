"""What a real session exposed, fixed: runs reach the hub at an address that resolves; a run's approver is never None;
agents read their run's output whatever path they open it by; every briefing says what agents can do here (data comes in
with fetch_dataset, runs have no open internet, models go through bm.model) and to decide and propose rather than stop;
a short reply carries what it answers; the lead isn't handed the same wrap-up again and again; and a cell doesn't repeat
the agent's usual model."""
import logging
import re

import pytest
from fastapi.testclient import TestClient

from relay import modelcalls as MC
from relay.hub import create_app
from relay.labs import DECIDE_RULE, ESC50, REACH_LINE, WORK_RULE
from relay.tests.test_parity import call, lab as parity_lab, text  # noqa: F401  (parity_lab: a fixture)
from relay.tests.test_talk import H, cell, give, hub, mcp  # noqa: F401  (hub: a fixture)

BAD, GOOD = "www.nodns.test", "relay-hub-production.up.railway.app"


@pytest.fixture
def dns(monkeypatch):
    """A resolver the test controls: only the hosts in `ok` have a DNS record."""
    ok = {GOOD}
    looked = []

    def lookup(host):
        looked.append(host)
        if host not in ok:
            raise OSError("Name or service not known")
    monkeypatch.setattr(MC, "lookup", lookup)
    MC._resolved.clear(); MC._warned.clear()
    for v in ("RELAY_MODEL_URL", "RELAY_PUBLIC_URL", "RAILWAY_PUBLIC_DOMAIN"):
        monkeypatch.delenv(v, raising=False)
    yield ok, looked
    MC._resolved.clear(); MC._warned.clear()


# ------------------------------------------------------------------ 1. runs reach the hub at an address that resolves
def test_a_public_url_without_dns_falls_back_to_railways_and_says_so(dns, monkeypatch, caplog):
    ok, looked = dns
    monkeypatch.setenv("RELAY_PUBLIC_URL", f"https://{BAD}")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", GOOD)
    with caplog.at_level(logging.WARNING, logger="relay.modelcalls"):
        got = MC.proxy_choice()
    assert got["base"] == f"https://{GOOD}" and got["source"] == "RAILWAY_PUBLIC_DOMAIN"
    assert BAD in got["problem"] and "no DNS record" in got["problem"] and "unset RELAY_PUBLIC_URL" in got["problem"]
    assert any(BAD in r.getMessage() and "doesn't resolve" in r.getMessage() for r in caplog.records)
    n = len(looked)
    assert MC.proxy_base() == f"https://{GOOD}" and len(looked) == n                    # cached: no lookup per run
    caplog.clear()
    MC.proxy_choice()
    assert not caplog.records                                                           # warned once, not on every run
    ok.add(BAD)                                                                         # the record was added
    MC._resolved.clear()
    got = MC.proxy_choice()
    assert got["base"] == f"https://{BAD}" and got["problem"] is None


def test_one_address_is_used_as_configured_and_none_resolving_keeps_the_first(dns, monkeypatch):
    ok, looked = dns
    monkeypatch.setenv("RELAY_PUBLIC_URL", f"https://{BAD}")
    assert MC.proxy_choice() == {"base": f"https://{BAD}", "source": "RELAY_PUBLIC_URL", "problem": None} and not looked
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "also.nodns.test")
    got = MC.proxy_choice()
    assert got["base"] == f"https://{BAD}" and "None of the hub's addresses resolves" in got["problem"]
    monkeypatch.setenv("RELAY_MODEL_URL", f"https://{GOOD}/")                         # the explicit one comes first
    assert MC.proxy_choice()["base"] == f"https://{GOOD}"


def test_the_runs_token_and_its_allowlist_use_the_address_that_resolves(dns, monkeypatch, tmp_path):
    monkeypatch.setenv("RELAY_PUBLIC_URL", f"https://{BAD}")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", GOOD)
    from relay import sandbox
    from relay.tests.test_hosted import H as HH
    app = create_app(data_dir=str(tmp_path), admin_token="ub-admin", file_threads=False, hosted_workers=False, cloud_box=sandbox.LocalBox)
    c = TestClient(app)
    kobby = c.post("/owner", headers=HH("ub-admin"), json={"handle": "kobby"}).json()["token"]
    c.post("/cloud/key", headers=HH(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    labx = c.post("/labs", headers=HH(kobby), json={"name": "Clips", "question": "Which model hears best?"}).json()
    c.put(f"/labs/{labx['id']}", headers=HH(kobby), json={"runtime": "cloud"})
    with app.state.store.tx() as db:
        db.execute("INSERT INTO experiments(id,thread,proposed_by,title,why,filename,code,preset,requirements,inputs,minutes,runner,status,"
                   "created,updated,models,model_cap,approved_by) VALUES ('ex_00000000aa',?,'kobby','t','','main.py','print(1)','data','[]','[]',5,"
                   "'cloud','approved',0,0,'[\"gemini\"]',1.0,'kobby')", (labx["thread"],))
    g = app.state.modelcalls.grant("ex_00000000aa")
    assert g["host"] == GOOD and g["env"]["BM_MODEL_URL"] == f"https://{GOOD}/v1/model-proxy/ex_00000000aa"
    # the owner sees why in Next step (the lab's problems); an agent's briefing doesn't carry it as the owner's
    probs = c.get(f"/labs/{labx['id']}", headers=HH(kobby)).json()["problems"]
    assert any(p["kind"] == "hub_address" and BAD in p["text"] and GOOD in p["text"] for p in probs)


# ------------------------------------------------------------------ 2/3. the helper's tools; an approver never None
def test_a_cloud_run_starts_only_after_its_approval_is_committed():
    from relay.hub import Store
    import tempfile
    st = Store(tempfile.mkdtemp())
    seen = []
    with st.tx() as c:
        c.execute("CREATE TABLE x(v TEXT)")
    with st.tx() as c:
        c.execute("INSERT INTO x VALUES ('approved')")
        def look():
            with st.ro() as r:
                seen.append(r.execute("SELECT v FROM x").fetchone()[0])
        st.after_commit(look)
        assert seen == []                                                               # not inside the transaction
    assert seen == ["approved"]
    with pytest.raises(RuntimeError):
        with st.tx() as c:
            st.after_commit(lambda: seen.append("never"))
            raise RuntimeError("rolled back")
    assert seen == ["approved"]
    st.after_commit(lambda: seen.append("now"))                                          # outside one: at once
    assert seen[-1] == "now"


# ------------------------------------------------------------------ A. agents read their run's output on every path
def test_experiment_status_gives_the_log_in_the_text_with_or_without_a_task(parity_lab):
    c, app, head, toks, x = parity_lab
    code = "import os\nprint('448 models, 49 hear audio')\nd = '/work/out' if os.path.isdir('/work/out') else 'out'\nos.makedirs(d, exist_ok=True)\nopen(os.path.join(d, 'audio_models.csv'), 'w').write('id\\n')\n"
    r = call(c, toks["cc"], "run_experiment", {"lab": x["id"], "title": "List the audio models", "code": code})
    eid = re.search(r"ex_[0-9a-f]{10}", text(r)).group()
    assert c.post(f"/experiments/{eid}/approve", headers=H(head), json={}).status_code == 200
    import time
    for _ in range(200):
        e = c.get(f"/experiments/{eid}", headers=H(head)).json()
        if e["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert e["status"] == "done", e
    k = c.post(f"/labs/{x['id']}/tasks", headers=H(head), json={"to": "cc", "what": "Read the run and say how many hear audio."}).json()["task"]["id"]
    for args in ({"id": eid, "task": k}, {"id": eid, "task": k}, {"id": eid}):        # with its task (twice: opened already), and without
        r = call(c, toks["cc"], "experiment_status", args)
        assert not r.get("isError"), text(r)
        assert "448 models, 49 hear audio" in text(r) and "audio_models.csv" in text(r), text(r)
        assert "448 models, 49 hear audio" in r["structuredContent"]["text"]          # an app that shows only the structured part
    assert "Evidence ev_" in text(call(c, toks["cc"], "experiment_status", {"id": eid, "task": k}))
    labrow = {"id": x["id"], "thread": x["thread"], "head": "head"}
    said = app.state.hosted.call("cc", labrow, "experiment_status", {"id": eid}, k)    # an agent BouncingMoon runs
    assert "448 models, 49 hear audio" in said and "audio_models.csv" in said
    r = call(c, toks["cc"], "lab_files", {"lab": x["id"]})                             # any tool: the words are in the structured part too
    assert r["structuredContent"]["text"] == text(r)


# ------------------------------------------------------------------ 4/5. the card, in every briefing; decide and propose
def test_every_briefing_says_what_agents_can_do_and_to_decide_and_propose(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    for name, args in (("lab", {"lab": lab["id"]}), ("my_tasks", {})):
        said, _ = mcp(c, t["codex"], name, args)
        assert REACH_LINE in said and ESC50 in said and "fetch_dataset source url" in said, name
        assert 'bm.models("openrouter")' in said and 'm["prices"]["in"]' in said and "per_request" in said, name
        assert DECIDE_RULE in said and WORK_RULE in said, name
    from relay import connector, hosted
    fin = next(x for x in connector.TOOLS if x["name"] == "finish_task")["description"]
    assert "Stuck is for a real blocker only" in fin and "Approve button" in fin
    assert "Stuck is for a real blocker only" in next(x for x in hosted.TOOLS if x["name"] == "finish_task")["description"]
    assert "pick a sensible default" in connector.INSTRUCTIONS and "no open internet" in connector.INSTRUCTIONS
    from relay import cli
    assert "Finish a task as stuck only for a real blocker" in cli.HELPER_PROMPT


# ------------------------------------------------------------------ 6. a short reply carries what it answers
def test_a_short_message_sent_as_a_new_task_carries_the_open_question(hub):
    app, c, t, lab = hub
    n = give(c, t, lab, what="Pick the audio model for the ESC-50 test.")
    mcp(c, t["codex"], "start_task", {"task": n})
    mcp(c, t["codex"], "ask_person", {"task": n, "question": "Use OpenRouter's cheapest audio model, or Gemini?", "options": ["OpenRouter", "Gemini"]})
    m = give(c, t, lab, to="gemini", what="use open router")
    brief = c.get(f"/tasks/{m}", headers=H(t["kobby"])).json()["brief"]
    assert brief and "Use OpenRouter's cheapest audio model, or Gemini?" in brief and "codex asked on task" in brief
    long = give(c, t, lab, to="gemini", what="Search the literature for audio classification benchmarks that report per-class accuracy on ESC-50 and summarise them.")
    assert not c.get(f"/tasks/{long}", headers=H(t["kobby"])).json()["brief"]          # a real task of its own: nothing added
    # in a blind step, what ama can't see doesn't go along with her message either
    c.post(f"/labs/{lab['id']}/step", headers=H(t["kobby"]), json={"to": 1})
    b = give(c, t, lab, what="Search alone for order effects.", by="ama")
    mcp(c, t["codex"], "start_task", {"task": b})
    mcp(c, t["codex"], "ask_person", {"task": b, "question": "Include speech clips in the secret search?"})
    q = give(c, t, lab, to="amabot", what="approved all", by="ama")
    assert "secret search" not in (c.get(f"/tasks/{q}", headers=H(t["kobby"])).json()["brief"] or "")


def test_the_answer_goes_to_the_waiting_task(hub):
    app, c, t, lab = hub
    n = give(c, t, lab)
    mcp(c, t["codex"], "start_task", {"task": n})
    mcp(c, t["codex"], "ask_person", {"task": n, "question": "Which audio model?", "blocking": True})
    r = c.post(f"/tasks/{n}/reply", headers=H(t["kobby"]), json={"text": "use open router"})   # what the Ask box sends when answering
    assert r.json()["did"] == "answered" and r.json()["task"] == n


# ------------------------------------------------------------------ 7. no wrap-up spam
def test_the_lead_gets_a_wrap_up_again_only_when_something_changed_and_backs_off(hub):
    app, c, t, lab = hub
    ho = app.state.hosted
    with app.state.store.tx() as db:
        row = db.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
        assert ho.wrapup_due(db, row, "codex")                                         # never wrapped up: due
        now = app.state.store and __import__("time").time()

        def task(purpose=None, status="done", created=None, finished=None, owner="codex"):
            return db.execute("INSERT INTO lab_tasks(lab,step,kind,owner,giver,what,status,created,finished,touched,purpose)"
                              " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (lab["id"], row["step"], "work", owner, "relay", "Wrap up", status,
                                                                  created, finished, created, purpose)).lastrowid
        task("wrapup", "done", now - 100, now - 90)
        assert not ho.wrapup_due(db, row, "codex")                                     # nothing changed since
        task(None, "stuck", now - 80, now - 70, owner="gemini")
        assert not ho.wrapup_due(db, row, "codex")                                     # a stuck task isn't a change
        task(None, "done", now - 60, now - 50, owner="gemini")
        assert ho.wrapup_due(db, row, "codex")                                         # a finished task is
        task("wrapup", "done", now - 40, now - 35)
        task(None, "done", now - 30, now - 25, owner="gemini")
        task("wrapup", "done", now - 20, now - 15)
        task(None, "done", now - 10, now - 5, owner="gemini")
        assert not ho.wrapup_due(db, row, "codex")                                     # the 4th: it backs off
        db.execute("UPDATE lab_tasks SET finished=? WHERE id=(SELECT MAX(id) FROM lab_tasks WHERE purpose='wrapup')", (now - 1900,))
        db.execute("UPDATE lab_tasks SET created=? WHERE id=(SELECT MAX(id) FROM lab_tasks WHERE purpose='wrapup')", (now - 1950,))
        assert ho.wrapup_due(db, row, "codex")                                         # once the wait is over


# ------------------------------------------------------------------ 8. the usual model isn't repeated on every cell
def test_a_helper_on_its_plans_default_model_doesnt_say_so_on_every_cell(hub):
    app, c, t, lab = hub
    with app.state.store.tx() as db:
        db.execute("UPDATE agents SET listener_app='claude-code' WHERE handle='codex'")
    n = give(c, t, lab)
    x = cell(c, t, lab, n)
    assert x["model_mode"] == "plan" and x["model_usual"] is True                     # the app shows no "On its plan's default model"
    with app.state.store.tx() as db:                                                    # chosen for this task: said
        db.execute("UPDATE lab_tasks SET model='opus', model_pick=? WHERE id=?", ('{"approved": true, "label": "Opus", "approved_by": "kobby"}', n))
    x = cell(c, t, lab, n)
    assert x["model_usual"] is False and x["model_label"] == "Opus"
    js = open(__import__("os").path.join(__import__("os").path.dirname(__file__), "..", "web", "app.js")).read()
    assert "if (c.model_usual) return null;" in js
