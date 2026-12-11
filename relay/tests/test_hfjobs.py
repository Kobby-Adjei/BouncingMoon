"""Hugging Face Jobs as a notebook's cloud: the token in Keys, the head's pick, and an approved run as a Job. The Job
here is the real bootstrap script run on this machine against the hub over HTTP; only Hugging Face's API is a fake."""
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest
import uvicorn

from relay import hfjobs
from relay.sandbox import per_second
from relay.tests.test_hosted import H, until
from relay.tests.test_hypotheses import board  # noqa: F401  (a fixture)
from relay.tests.test_notebook import metric_code


class FakeJobs:
    """Hugging Face's Jobs API, played here: a Job is BOOT in a subprocess, with its log read back line by line."""
    made: list = []

    def __init__(self, token):
        if "bad" in token:
            raise hfjobs.HFError("Hugging Face didn't accept the token.")
        self.token = token

    def can_run_jobs(self, ns):
        if "nojobs" in self.token:
            raise hfjobs.HFError("The token can't run Jobs: give it Jobs access at huggingface.co/settings/tokens.")

    def whoami(self):
        if "bad" in self.token:
            raise hfjobs.HFError("Hugging Face didn't accept the token. Make a new one.")
        return "kobby-hf"

    def create(self, ns, body):
        work = __import__("tempfile").mkdtemp(prefix="fake-job-")
        env = {**os.environ, **body["environment"], **body["secrets"], "BM_WORK": work, "BM_PACKAGES": ""}   # nothing to install here
        p = subprocess.Popen([sys.executable, "-c", body["command"][2]], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        job = {"ns": ns, "body": body, "p": p, "lines": [], "canceled": False}
        threading.Thread(target=lambda: [job["lines"].append(x.rstrip("\n")) for x in p.stdout], daemon=True).start()
        FakeJobs.made.append(job)
        return str(len(FakeJobs.made) - 1)

    def stage(self, ns, jid):
        j = FakeJobs.made[int(jid)]
        code = j["p"].poll()
        if code is None:
            return "RUNNING", None
        return ("CANCELED" if j["canceled"] else "COMPLETED" if code == 0 else "ERROR"), None if code == 0 else f"exit {code}"

    def cancel(self, ns, jid):
        j = FakeJobs.made[int(jid)]
        j["canceled"] = True
        j["p"].kill()

    def logs(self, ns, jid):
        j, i = FakeJobs.made[int(jid)], 0
        while True:
            while i < len(j["lines"]):
                yield j["lines"][i]
                i += 1
            if j["p"].poll() is not None:
                time.sleep(0.2)
                yield from j["lines"][i:]
                return
            time.sleep(0.05)


@pytest.fixture
def hf(board, monkeypatch):
    c, app, kobby, labx = board
    FakeJobs.made = []
    monkeypatch.setattr(hfjobs, "Jobs", FakeJobs)
    monkeypatch.setattr(hfjobs, "POLL", 0.2)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    until(lambda: server.started, 10)
    app.state.cloud.hf_hub_url = f"http://127.0.0.1:{port}"
    yield c, app, kobby, labx
    server.should_exit = True


def pick_hf(c, kobby, labx, **spec):
    assert c.post("/me/keys/huggingface", headers=H(kobby), json={"key": "hf_good_token_123"}).status_code == 200
    r = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runs_on": ["cloud"], "cloud_spec": {"provider": "hf", **spec}})
    assert r.status_code == 200, r.text
    return r.json()


def run(c, kobby, labx, code, **kw):
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "On a Job", "minutes": 2, "code": code, **kw}).json()
    r = c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    assert r.status_code == 200, r.text
    return until(lambda: (lambda e: e if e["status"] not in ("approved", "running") else None)(
        c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()), 40)


def test_the_token_goes_in_keys_and_the_head_picks_hugging_face(hf):
    c, app, kobby, labx = hf
    bad = c.post("/me/keys/huggingface", headers=H(kobby), json={"key": "hf_bad_token_999"})
    assert bad.status_code == 400 and "hf_bad_token_999" not in bad.text and "didn't accept" in bad.text
    nojobs = c.post("/me/keys/huggingface", headers=H(kobby), json={"key": "hf_nojobs_token_1"})
    assert nojobs.status_code == 400 and "Jobs access" in nojobs.text
    no = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"cloud_spec": {"provider": "hf"}})
    assert no.status_code == 400 and "Hugging Face token in Keys" in no.text
    lab = pick_hf(c, kobby, labx, hf_cpu="cpu-xl", hf_gpu="l40sx1")
    assert lab["cloud_spec"]["provider"] == "hf" and lab["cloud_spec"]["hf_cpu"] == "cpu-xl"
    row = next(k for k in c.get("/me/keys", headers=H(kobby)).json()["keys"] if k["id"] == "huggingface")
    assert row["status"] == "ok" and len(row["uses"]["notebooks"]) == 1
    for bad_spec in ({"hf_cpu": "l40sx1"}, {"hf_gpu": "cpu-basic"}, {"provider": "aws"}):
        assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"cloud_spec": bad_spec}).status_code == 400
    got = c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()
    m = got["runtime"]
    assert m["provider"] == "Hugging Face" and m["ready"] and m["cpus"] == 16 and m["gpu"] == "L40S"
    assert not [p for p in got["problems"] if p["kind"] == "machine"]
    opts = c.get("/cloud", headers=H(kobby)).json()
    assert opts["has_hf_key"] and {f["id"] for f in opts["hf"]["gpus"]} >= {"t4-small", "a100-large", "h200"}
    assert all(not f["gpu"] for f in opts["hf"]["cpus"])
    with app.state.store.ro() as cx:
        events = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert any("Approved runs now go to Hugging Face Jobs: CPU XL" in t for t in events)


def test_an_approved_run_is_a_job_its_log_and_files_come_back(hf):
    c, app, kobby, labx = hf
    pick_hf(c, kobby, labx)
    code = ("import os\nopen('out/result.txt', 'w').write('hello from the job')\n"
            "print(open('data/hello.txt').read() if os.path.exists('data/hello.txt') else 'no data')\n" + metric_code([0.2], [0.1]))
    e = run(c, kobby, labx, code)
    assert e["status"] == "done", e
    job = FakeJobs.made[-1]["body"]
    assert job["flavor"] == "cpu-upgrade" and job["dockerImage"] == hfjobs.IMAGE
    assert "BM_RUN" in job["secrets"] and "BM_RUN" not in job["environment"]          # the run's address is a secret
    assert job["timeoutSeconds"] == 120 + hfjobs.SETUP_SECONDS
    log = e["log"]
    assert "Hugging Face Job: CPU Upgrade" in log and "METRIC name=ece value=0.1" in log and "[bm] running" not in log
    assert len(e["outputs"]) == 1, e
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT spec, network FROM experiments WHERE id=?", (e["id"],)).fetchone()
    assert json.loads(row["spec"])["flavor"] == "cpu-upgrade" and row["network"] == 1          # Jobs always have the internet
    assert per_second(False, json.loads(row["spec"])) == pytest.approx(hfjobs.FLAVORS["cpu-upgrade"]["per_minute"] / 60)
    assert not hfjobs.HANDOFF.runs                                                              # its address works no more


def test_a_gpu_run_gets_the_gpu_machine_and_image(hf):
    c, app, kobby, labx = hf
    pick_hf(c, kobby, labx, hf_gpu="a10g-small")
    e = run(c, kobby, labx, "print('METRIC name=ece value=0.5 seed=0 arm=x')", preset="pytorch-gpu")
    job = FakeJobs.made[-1]["body"]
    assert job["flavor"] == "a10g-small" and job["dockerImage"] == hfjobs.GPU_IMAGE
    assert "torch" not in job["environment"]["BM_PACKAGES"].split("\n")                        # the image has it
    assert e["status"] == "done", e


def test_a_failing_run_and_a_stopped_one(hf):
    c, app, kobby, labx = hf
    pick_hf(c, kobby, labx)
    e = run(c, kobby, labx, "raise SystemExit(3)")
    assert e["status"] == "failed", e
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Long", "minutes": 2,
                                                       "code": "import time\nprint('started', flush=True)\ntime.sleep(60)"}).json()
    c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    until(lambda: FakeJobs.made and len(FakeJobs.made) == 2 and any("started" in t for t in FakeJobs.made[-1]["lines"]), 20)
    c.post(f"/experiments/{x['id']}/stop", headers=H(kobby))
    until(lambda: c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["status"] not in ("approved", "running"), 20)
    assert FakeJobs.made[-1]["canceled"]


def test_cells_need_modal_and_overnight_runs_ask_first(hf):
    c, app, kobby, labx = hf
    pick_hf(c, kobby, labx)
    with app.state.store.ro() as cx:
        lab = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
    from relay.sandbox import SandboxError
    with pytest.raises(SandboxError, match="Hugging Face, which runs approved runs only"):
        app.state.cloud._run_code("gpt", lab, 1, "print(1)")
    with app.state.store.ro() as cx:
        card = app.state.labs.capabilities(cx, lab)
    assert "the cloud (Hugging Face Jobs)" in card and "with internet" in card


def test_the_handoff_takes_one_answer_from_a_known_run(hf):
    c, app, kobby, labx = hf
    assert c.get("/cloud/hf/bundle", headers={"X-BM-Run": "nope"}).status_code == 404
    assert c.post("/cloud/hf/out", content=b"x").status_code == 404
    tok = hfjobs.HANDOFF.open("/nonexistent")
    try:
        assert c.get("/cloud/hf/bundle", headers={"X-BM-Run": tok}).status_code == 404
        assert c.post("/cloud/hf/out", content=b"x", headers={"X-BM-Exit": "0", "X-BM-Run": tok}).status_code == 200
        assert c.post("/cloud/hf/out", content=b"y", headers={"X-BM-Run": tok}).status_code == 409
    finally:
        hfjobs.HANDOFF.close(tok)


def test_the_modal_machine_size_and_gpu(board):
    c, app, kobby, labx = board
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runs_on": ["cloud"], "cloud_spec": {"cores": 8, "gpu": "H100"}}).status_code == 200
    for bad in ({"cores": 3}, {"gpu": "A10G"}):
        assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"cloud_spec": bad}).status_code == 400
    got = c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()
    assert got["cloud_spec"]["cpus"] == 8 and got["cloud_spec"]["memory_gb"] == 32 and got["cloud_spec"]["gpu"] == "H100"
    assert got["cloud_spec"]["provider"] == "modal" and got["runtime"]["provider"] == "Modal"
    with app.state.store.ro() as cx:
        assert any("8 cores and 32 GB on Modal; a GPU run gets an H100" in r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],)))
    opts = c.get("/cloud", headers=H(kobby)).json()
    assert [z["cores"] for z in opts["sizes"]] == [2, 4, 8, 16] and "B200" in [g["id"] for g in opts["gpus"]]
    e = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Big", "minutes": 2, "code": "print('ok')"}).json()
    c.post(f"/experiments/{e['id']}/approve", headers=H(kobby), json={})
    until(lambda: c.get(f"/experiments/{e['id']}", headers=H(kobby)).json()["status"] == "done", 20)
    with app.state.store.ro() as cx:
        spec = json.loads(cx.execute("SELECT spec FROM experiments WHERE id=?", (e["id"],)).fetchone()["spec"])
    assert {k: spec[k] for k in ("cpus", "memory_gb", "gpu")} == {"cpus": 8, "memory_gb": 32, "gpu": None}
    assert spec["box"] and spec["sent"] == 3          # its machine, for a restart to reach again, and how much it printed


def test_a_run_approved_to_stay_sealed_never_becomes_a_job(hf):
    c, app, kobby, labx = hf
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    pick_hf(c, kobby, labx)
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Sealed", "minutes": 2, "code": "print('in modal')"}).json()
    with app.state.store.tx() as cx:                    # what autopilot and overnight approvals carry
        cx.execute("UPDATE experiments SET sealed_only=1 WHERE id=?", (x["id"],))
    c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    e = until(lambda: (lambda e: e if e["status"] not in ("approved", "running") else None)(c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()), 20)
    assert e["status"] == "done" and not FakeJobs.made and "Cloud machine:" in e["log"]
