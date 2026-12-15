"""Run again uses the very machine image the first run had; when the cloud no longer has it, nothing runs and the
person gets one way on: a rebuilt machine, with the same package versions and their files still checked."""
import json

from relay import receipt as R
from relay import sandbox as SB
from relay.tests.test_hosted import H, lab, setup, until  # noqa: F401  (lab is a fixture)


def one_run(c, app, kobby):
    labx = setup(c, kobby)
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    c.post("/agents", headers=H(kobby), json={"handle": "cc"})                       # a connected agent: nothing runs it but this test
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "cc", "role": "member"})
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "cc", "what": "Count."}).json()["task"]["id"]
    with app.state.store.ro() as cx:
        lab_row = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    app.state.cloud.run_code("cc", lab_row, n, "print('METRIC n=1')")
    app.state.cloud.close(n)
    return labx, n, c.get(f"/tasks/{n}/code", headers=H(kobby)).json()[0]


def finished(c, kobby, n, after=None):
    return until(lambda: (lambda x: x if x and x["status"] != "running" and x["id"] != after else None)(
        c.get(f"/tasks/{n}/code", headers=H(kobby)).json()[0]["rerun"]), 30)


def test_run_again_uses_the_first_runs_image_and_the_receipt_names_it(lab):
    c, app, kobby = lab
    labx, n, run = one_run(c, app, kobby)
    with app.state.store.ro() as cx:
        m = json.loads(cx.execute("SELECT manifest FROM code_runs WHERE id=?", (run["id"],)).fetchone()["manifest"])
        rec = R._run(cx, f"code_run:{run['id']}")
    assert m["image"] == SB.LocalBox.IMAGE and rec["image"] == SB.LocalBox.IMAGE
    c.post(f"/code-runs/{run['id']}/rerun", headers=H(kobby))
    x = finished(c, kobby, n)
    assert x["status"] == "done" and x["same"] == 1 and x["machine"] == "same"


def test_a_gone_image_runs_nothing_and_offers_a_rebuilt_machine(lab, monkeypatch):
    c, app, kobby = lab
    labx, n, run = one_run(c, app, kobby)
    monkeypatch.setattr(SB.LocalBox, "GONE", {SB.LocalBox.IMAGE})
    c.post(f"/code-runs/{run['id']}/rerun", headers=H(kobby))
    gone = finished(c, kobby, n)
    assert gone["status"] == "failed" and gone["machine"] == "gone" and gone["same"] is None and gone["seconds"] == 0
    assert "image it first ran on is gone" in gone["stderr"] and gone["stdout"] == ""
    cell = next(x for x in c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["cells"] if x.get("run") == run["id"])
    assert cell["rerun"]["machine"] == "gone" and cell["can_rerun"]               # the cell offers the way on
    c.post(f"/code-runs/{run['id']}/rerun?rebuild=true", headers=H(kobby))
    rebuilt = finished(c, kobby, n, after=gone["id"])
    assert rebuilt["status"] == "done" and rebuilt["same"] == 1 and rebuilt["machine"] == "rebuilt"


def test_a_run_from_before_images_were_kept_reruns_on_a_rebuilt_machine(lab):
    c, app, kobby = lab
    labx, n, run = one_run(c, app, kobby)
    with app.state.store.tx() as cx:
        m = json.loads(cx.execute("SELECT manifest FROM code_runs WHERE id=?", (run["id"],)).fetchone()["manifest"])
        m.pop("image")
        cx.execute("UPDATE code_runs SET manifest=? WHERE id=?", (json.dumps(m), run["id"]))
    c.post(f"/code-runs/{run['id']}/rerun", headers=H(kobby))
    x = finished(c, kobby, n)
    assert x["status"] == "done" and x["same"] == 1 and x["machine"] == "rebuilt"


def test_only_the_head_can_run_it_again_on_a_rebuilt_machine(lab, monkeypatch):
    """A rebuild runs on the head's cloud account and the lab's minutes: a member can't start one."""
    c, app, kobby = lab
    labx, n, run = one_run(c, app, kobby)
    ama = c.post("/agents", headers=H(kobby), json={"handle": "ama", "role": "human"}).json()
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "ama", "role": "member"})
    key = ama.get("key") or ama.get("token")
    r = c.post(f"/code-runs/{run['id']}/rerun?rebuild=true", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 400 and "Only the lab's head" in r.json()["detail"], r.text


def test_a_folded_run_cell_says_its_image_is_gone_and_how_a_rerun_went():
    from relay.narrate import fallback
    run = {"kind": "run", "exit_code": 0, "seconds": 1}
    assert fallback({**run, "rerun": {"status": "failed", "machine": "gone"}}).startswith("Its machine image is gone")
    assert fallback({**run, "rerun": {"status": "done", "same": 1, "machine": "rebuilt"}}) == "Done in 1 s · ran again on a rebuilt machine: the same output"
    assert fallback({**run, "rerun": {"status": "done", "same": 0, "machine": "same"}}) == "Done in 1 s · ran again: the output differs"
    assert fallback(run) == "Done in 1 s"
