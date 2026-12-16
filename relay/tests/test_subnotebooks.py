"""Subnotebooks: continue one finding of a parent notebook cleanly, with a <=5-line dated briefing,
live search_lab(in: "parent"), parent evidence/file provenance, and archived/deleted parent edge cases."""
import json
import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.tests.test_hosted import H

ADMIN = "sub-admin"


@pytest.fixture
def env(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(kobby), json={"handle": "claude"}).json()["token"]
    outsider = c.post("/agents", headers=H(kobby), json={"handle": "outsider"}).json()["token"]
    parent = c.post("/labs", headers=H(kobby), json={
        "name": "Surgical weights",
        "question": "Does shrinking one late layer help Qwen?",
        "members": [{"handle": "claude", "role": "lead"}],
    }).json()
    return c, app, kobby, claude, outsider, parent


def test_creation_copies_members_and_method_without_cells_or_evidence(env):
    c, app, kobby, claude, _, parent = env
    # Add a text cell and a task to parent
    c.post(f"/labs/{parent['id']}/notes", headers=H(kobby), json={"text": "Parent scratch note"})
    t = c.post(f"/labs/{parent['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Run layer 22 check"}).json()
    c.post(f"/tasks/{t['task']['id']}/start", headers=H(claude))
    c.post(f"/tasks/{t['task']['id']}/finish", headers=H(claude), json={"result": "Qwen layer 22 jumped 63.4% to 67.4%"})

    sub = c.post(f"/labs/{parent['id']}/subnotebooks", headers=H(kobby), json={
        "question": "Does the edit make Qwen a better agent?",
    }).json()
    assert sub["step"] == 0
    assert sub["method"] == parent["method"]
    assert {m["handle"] for m in sub["members"]} == {"kobby", "claude"}
    assert sub["parent"]["id"] == parent["id"]
    assert sub["parent"]["name"] == "Surgical weights"

    nb = c.get(f"/labs/{sub['id']}/notebook", headers=H(kobby)).json()
    assert not any(cell["kind"] == "note" for cell in nb["cells"])
    assert not any(cell["kind"] == "task" for cell in nb["cells"])


def test_briefing_within_five_lines_and_parent_search_obeys_membership(env):
    c, app, kobby, claude, outsider, parent = env
    t = c.post(f"/labs/{parent['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Measure Qwen layer 22"}).json()
    c.post(f"/tasks/{t['task']['id']}/start", headers=H(claude))
    c.post(f"/tasks/{t['task']['id']}/finish", headers=H(claude), json={"result": "Layer 22 rank reduction reached 67.4% accuracy on Qwen."})

    sub = c.post(f"/labs/{parent['id']}/subnotebooks", headers=H(kobby), json={
        "question": "Does the edit improve tool calling?",
    }).json()
    c.post(f"/labs/{sub['id']}/members", headers=H(kobby), json={"handle": "outsider", "role": "researcher"})

    # Briefing stays <= 5 lines
    with app.state.store.ro() as conn:
        row = app.state.labs.row(conn, sub["id"])
        brief_member = app.state.labs.parent_briefing(conn, row, me="claude")
        brief_outsider = app.state.labs.parent_briefing(conn, row, me="outsider")
    assert brief_member
    assert len(brief_member.splitlines()) <= 5
    assert "Surgical weights" in brief_member
    assert 'search_lab(in: "parent")' in brief_member
    assert "aren't a member of the parent" in brief_outsider

    # search_lab(in: "parent") returns parent hits for member, none for non-member
    res_ok = c.get(f"/labs/{sub['id']}/search", params={"q": "Qwen", "in": "parent"}, headers=H(claude)).json()
    assert res_ok["results"]
    res_no = c.get(f"/labs/{sub['id']}/search", params={"q": "Qwen", "in": "parent"}, headers=H(outsider)).json()
    assert res_no["results"] == []
    assert res_no.get("denied") is True

    # Grandchild supports in: "parent:2"
    sub2 = c.post(f"/labs/{sub['id']}/subnotebooks", headers=H(kobby), json={"question": "Third level check"}).json()
    res2 = c.get(f"/labs/{sub2['id']}/search", params={"q": "Qwen", "in": "parent:2"}, headers=H(claude)).json()
    assert res2["results"]


def test_claim_citing_parent_run_passes_provenance_and_evidence_gate(env):
    c, app, kobby, claude, _, parent = env
    # Record a parent run evidence row directly
    with app.state.store.tx() as conn:
        ev_id = app.state.provenance.record(conn, parent["id"], None, "claude", "run", "code_run:99",
                                            "METRIC acc arm=qwen_edit seed=1 value=67.4", title="Qwen edit run")
        # Ensure code_runs has exit_code=0 so run_failed returns None
        conn.execute("INSERT INTO code_runs(id,task,lab,by,code,stdout,exit_code,seconds,created) VALUES (99,0,?,?,?, ?,0,1.0,1.0)",
                     (parent["id"], "claude", "print(67.4)", "METRIC acc arm=qwen_edit seed=1 value=67.4"))

    sub = c.post(f"/labs/{parent['id']}/subnotebooks", headers=H(kobby), json={"question": "Verify tool calls"}).json()
    hyp = c.post(f"/labs/{sub['id']}/hypotheses", headers=H(kobby), json={"text": "Edited Qwen keeps 67.4% accuracy"}).json()
    t = c.post(f"/labs/{sub['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Check parent run", "hypothesis": hyp["id"]}).json()
    c.post(f"/tasks/{t['task']['id']}/start", headers=H(claude))
    fin = c.post(f"/tasks/{t['task']['id']}/finish", headers=H(claude), json={
        "result": "Confirmed parent run reached 67.4.",
        "finding": "supports",
        "claims": [{
            "text": "Parent edit run reached 67.4.",
            "kind": "run",
            "evidence": ev_id,
            "quote": "METRIC acc arm=qwen_edit seed=1 value=67.4",
        }],
    })
    assert fin.status_code == 200, fin.text
    # Evidence gate passes
    with app.state.store.ro() as conn:
        hr = conn.execute("SELECT * FROM hypotheses WHERE id=?", (hyp["id"],)).fetchone()
        gates = app.state.hypotheses.gates(conn, hr)
    assert gates["evidence"]["state"] == "pass"

    # Notebook payload carries from_lab and from_lab_name on the claim's source
    nb = c.get(f"/labs/{sub['id']}/notebook", headers=H(kobby)).json()
    tcell = next(cell for cell in nb["cells"] if cell["kind"] == "task" and cell["task"] == t["task"]["id"])
    assert tcell["claims"][0]["source"]["from_lab"] == parent["id"]
    assert tcell["claims"][0]["source"]["from_lab_name"] == "Surgical weights"


def test_parent_file_data_gate_checks_content_hash(env):
    c, app, kobby, claude, _, parent = env
    sub = c.post(f"/labs/{parent['id']}/subnotebooks", headers=H(kobby), json={"question": "Reuse parent dataset"}).json()

    # Create parent file with known artifact hash and inspect it in parent
    with app.state.store.tx() as conn:
        conn.execute("INSERT INTO media(id,kind,name,mime,size,created_by,created,updated,status,artifact) VALUES "
                     "('m_p1','file','data.csv','text/csv',120,'kobby',1,1,'ready','sha_match')")
        conn.execute("INSERT INTO lab_files(lab,file,by,at) VALUES (?,?,?,1)", (parent["id"], "m_p1", "kobby"))
        conn.execute("INSERT INTO file_sources(file,dataset,record,original,meta,at) VALUES ('m_p1','openml','r1','data.csv','{}',1)")
        conn.execute("INSERT INTO data_checks(lab,file,by,kind,report,at) VALUES (?,'m_p1','claude','table','ok',1)", (parent["id"],))

        # Child brings in file with SAME hash (m_c1 -> sha_match)
        conn.execute("INSERT INTO media(id,kind,name,mime,size,created_by,created,updated,status,artifact) VALUES "
                     "('m_c1','file','data.csv','text/csv',120,'kobby',2,2,'ready','sha_match')")
        conn.execute("INSERT INTO lab_files(lab,file,by,at,from_lab) VALUES (?,?,?,2,?)", (sub["id"], "m_c1", "kobby", parent["id"]))
        conn.execute("INSERT INTO file_sources(file,dataset,record,original,meta,at) VALUES ('m_c1','openml','r1','data.csv','{}',2)")
        conn.execute("INSERT INTO code_runs(id,task,lab,by,code,stdout,exit_code,seconds,created) VALUES (201,0,?,'claude','open(\"data.csv\")','ok',0,1,2)", (sub["id"],))

        gate_same = app.state.datachecks.gate(conn, sub["id"], ["code_run:201"])
        assert gate_same and gate_same["state"] == "pass"

        # Now change the child file's hash -> must NOT pass data gate
        conn.execute("UPDATE media SET artifact='sha_changed' WHERE id='m_c1'")
        gate_diff = app.state.datachecks.gate(conn, sub["id"], ["code_run:201"])
        assert gate_diff and gate_diff["state"] == "waiting"
        assert gate_diff["why"] == "unchecked"


def test_parent_status_lines_archived_and_deleted_edge_cases(env):
    c, app, kobby, claude, _, parent = env
    p_hyp = c.post(f"/labs/{parent['id']}/hypotheses", headers=H(kobby), json={"text": "Shrinking layer 22 helps Qwen"}).json()
    t = c.post(f"/labs/{parent['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Check layer 22"}).json()
    c.post(f"/tasks/{t['task']['id']}/start", headers=H(claude))
    c.post(f"/tasks/{t['task']['id']}/finish", headers=H(claude), json={"result": "Layer 22 held."})

    sub1 = c.post(f"/labs/{parent['id']}/subnotebooks", headers=H(kobby), json={
        "question": "Tool call benchmark", "from_idea": p_hyp["id"],
    }).json()
    sub2 = c.post(f"/labs/{parent['id']}/subnotebooks", headers=H(kobby), json={
        "question": "Code execution benchmark", "from_idea": p_hyp["id"],
    }).json()

    # Both subnotebooks appear under parent with Working status; parent hypothesis untouched
    p_out = c.get(f"/labs/{parent['id']}", headers=H(kobby)).json()
    assert len(p_out["subnotebooks"]) == 2
    assert all(s["from_idea"] == p_hyp["id"] and s["status"] == "Working" for s in p_out["subnotebooks"])

    # Mark sub1 hypothesis as survived -> parent status line becomes Held, parent's own hypothesis stays unchanged
    s_hyp = c.post(f"/labs/{sub1['id']}/hypotheses", headers=H(kobby), json={"text": "Tool calls improved"}).json()
    with app.state.store.tx() as conn:
        conn.execute("UPDATE hypotheses SET status='survived' WHERE id=?", (s_hyp["id"],))
        p_status = conn.execute("SELECT status FROM hypotheses WHERE id=?", (p_hyp["id"],)).fetchone()["status"]
    assert p_status != "survived"
    p_out2 = c.get(f"/labs/{parent['id']}", headers=H(kobby)).json()
    by_id = {s["id"]: s for s in p_out2["subnotebooks"]}
    assert by_id[sub1["id"]]["status"] == "Held"
    assert by_id[sub2["id"]]["status"] == "Working"

    # Parent archived: search still works
    c.post(f"/labs/{parent['id']}/archive", headers=H(kobby), json={"on": True})
    arch_res = c.get(f"/labs/{sub1['id']}/search", params={"q": "Layer 22", "in": "parent"}, headers=H(claude)).json()
    assert arch_res["results"]

    # Parent deleted: briefing lines stay, search answers "the parent was deleted"
    with app.state.store.tx() as conn:
        conn.execute("DELETE FROM labs WHERE id=?", (parent["id"],))
        row = app.state.labs.row(conn, sub1["id"])
        assert "Surgical weights" in app.state.labs.parent_briefing(conn, row, me="claude")
    del_res = c.get(f"/labs/{sub1['id']}/search", params={"q": "Layer 22", "in": "parent"}, headers=H(claude)).json()
    assert del_res["results"] == []
    assert del_res["message"] == "the parent was deleted"


def test_subnotebook_ui_hooks_present():
    from relay.tests.test_web import app_files
    js, html = app_files()
    assert "function startSubnotebookSheet(" in js
    assert "Start a subnotebook…" in js
    assert '"Subnotebook of "' in js
    assert 'label: "Subnotebooks"' in js
    assert "report-subnotebook" in js
    assert ".sub-crumb {" in html and ".sub-lines {" in html



# ------------------------------------------------------------------ review fixes: the parent stays the parent's
def test_a_child_only_member_sees_no_parent_verdicts_and_cant_cite_its_evidence(env):
    c, app, kobby, claude, outsider, parent = env
    with app.state.store.tx() as conn:
        ev_id = app.state.provenance.record(conn, parent["id"], None, "claude", "run", "code_run:98",
                                            "METRIC acc arm=qwen_edit seed=1 value=67.4", title="Qwen edit run")
        conn.execute("INSERT INTO code_runs(id,task,lab,by,code,stdout,exit_code,seconds,created) VALUES (98,0,?,?,?,?,0,1.0,1.0)",
                     (parent["id"], "claude", "print(67.4)", "METRIC acc arm=qwen_edit seed=1 value=67.4"))
        conn.execute("UPDATE labs SET brief_parent=NULL WHERE id=?", (parent["id"],))
    sub = c.post(f"/labs/{parent['id']}/subnotebooks", headers=H(kobby), json={"question": "Verify tool calls"}).json()
    with app.state.store.tx() as conn:                   # a snapshot with a verdict line in it
        conn.execute("UPDATE labs SET brief_parent=? WHERE id=?", ("This notebook is a subnotebook of Surgical weights, which settled: Qwen: held.", sub["id"]))
    c.post(f"/labs/{sub['id']}/members", headers=H(kobby), json={"handle": "outsider", "role": "researcher"})
    assert c.get(f"/labs/{sub['id']}", headers=H(kobby)).json()["brief_parent"]
    assert c.get(f"/labs/{sub['id']}", headers=H(outsider)).json()["brief_parent"] is None
    card = app.state.labs.briefing("outsider", sub["id"])
    assert "settled" not in card and "can't open or search it" in card
    assert "settled" in app.state.labs.briefing("claude", sub["id"])
    claim = [{"text": "Parent edit run reached 67.4.", "kind": "run", "evidence": ev_id, "quote": "METRIC acc arm=qwen_edit seed=1 value=67.4"}]
    from relay.provenance import ClaimError
    with app.state.store.ro() as conn:
        with pytest.raises(ClaimError):
            app.state.provenance.check_claims(conn, sub["id"], claim, "outsider")
        with pytest.raises(ClaimError):
            app.state.provenance.check_claims(conn, sub["id"], claim)           # nobody named: no ancestors
        assert app.state.provenance.check_claims(conn, sub["id"], claim, "claude")


def test_from_lab_must_be_an_ancestor_you_are_in_holding_the_same_content(env):
    c, app, kobby, claude, outsider, parent = env
    sub = c.post(f"/labs/{parent['id']}/subnotebooks", headers=H(kobby), json={"question": "Reuse parent dataset"}).json()
    other = c.post("/labs", headers=H(kobby), json={"name": "Elsewhere", "question": "Unrelated?"}).json()
    c.post(f"/labs/{parent['id']}/files", headers=H(kobby), json={"name": "data.csv", "text": "a,b\n1,2\n"})
    bad = c.post(f"/labs/{sub['id']}/files", headers=H(kobby), json={"name": "data.csv", "text": "a,b\n1,2\n", "from_lab": other["id"]})
    assert bad.status_code == 400 and "parent notebook" in bad.text
    diff = c.post(f"/labs/{sub['id']}/files", headers=H(kobby), json={"name": "x.csv", "text": "different\n", "from_lab": parent["id"]})
    assert diff.status_code == 400 and "same content" in diff.text
    ok = c.post(f"/labs/{sub['id']}/files", headers=H(kobby), json={"name": "data.csv", "text": "a,b\n1,2\n", "from_lab": parent["id"]})
    assert ok.status_code == 200, ok.text
    # an unrelated lab written straight into the row still never counts for the data check
    with app.state.store.tx() as conn:
        conn.execute("UPDATE lab_files SET from_lab=? WHERE lab=? AND from_lab IS NOT NULL", (other["id"], sub["id"]))
        f = conn.execute("SELECT file FROM lab_files WHERE lab=? AND from_lab IS NOT NULL", (sub["id"],)).fetchone()["file"]
        conn.execute("INSERT INTO code_runs(id,task,lab,by,code,stdout,exit_code,seconds,created) VALUES (301,0,?,'claude','open(\"data.csv\")','ok',0,1,2)", (sub["id"],))
        g = app.state.datachecks.gate(conn, sub["id"], ["code_run:301"])
        assert g is None or g["state"] != "pass"
