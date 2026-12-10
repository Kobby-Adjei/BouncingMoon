"""The lab's files are in every run: code reads data/<name> instead of numbers pasted into it. An agent BouncingMoon
runs proposes the full experiment (preset, packages, inputs, internet), and the cloud installs and provides it."""
from relay import sandbox as SB
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)

BOXES: list = []


class Recording(SB.LocalBox):
    def __init__(self, token, network=False, seconds=SB.TASK_SECONDS, packages=(), gpu=None, **kw):
        super().__init__(token, network, seconds, packages, gpu, **kw)
        BOXES.append(self)


def share_csv(c, kobby, labx, name="scores.csv", text="seed,score\n1,40.6\n2,41.0\n3,42.0\n"):
    art = c.post("/artifacts", params={"name": name, "mime": "text/csv"}, content=text.encode(), headers=H(kobby)).json()["id"]
    return c.post(f"/labs/{labx['id']}/files", headers=H(kobby), json={"artifact": art}).json()["id"]


def cloud_lab(c, kobby, app):
    BOXES.clear()
    app.state.cloud.Box = Recording
    labx = setup(c, kobby)
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"})
    return labx


def test_run_code_reads_the_labs_csv_from_disk(lab):
    c, app, kobby = lab
    labx = cloud_lab(c, kobby, app)
    share_csv(c, kobby, labx)
    code = "import csv\nrows = list(csv.DictReader(open('data/scores.csv')))\nprint('mean', round(sum(float(r['score']) for r in rows) / len(rows), 2))"
    SCRIPT["claude"] = [{"calls": [("r", "run_code", {"code": code})]},
                        {"calls": [("f", "finish_task", {"result": "The mean of the three seeds is 41.2."})]}]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Average the seed scores."}).json()["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["status"] == "done", t["result"]
    out = dict((i, text) for i, text, _ in SEEN["claude"]["results"])["r"]
    assert "The lab's files are in data/: scores.csv" in out and "mean 41.2" in out and "Exit code 0" in out


def test_an_experiment_carries_its_preset_packages_inputs_and_internet(lab):
    c, app, kobby = lab
    labx = cloud_lab(c, kobby, app)
    mid = share_csv(c, kobby, labx, "big.csv", "x\n1\n2\n")
    SCRIPT["claude"] = [{"calls": [("p", "run_experiment", {
        "title": "Fine-tune", "why": "Needs the public dataset from the hub.", "preset": "pytorch-gpu", "requirements": ["tqdm==4.66.0"],
        "inputs": [mid], "network": True,
        "code": "import os\nprint(sorted(os.listdir('data')))\nopen('out/done.txt','w').write('ok')"})]},
        {"calls": [("f", "finish_task", {"result": "Proposed the fine-tune."})]}]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Fine-tune it."}).json()["task"]["id"]
    first = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert first["runs"], SEEN["claude"]["results"]
    ex = first["runs"][0]["id"]
    x = c.get(f"/experiments/{ex}", headers=H(kobby)).json()
    assert x["preset"] == "pytorch-gpu" and x["gpu"] and x["requirements"] == ["tqdm==4.66.0"] and x["inputs"] == [mid]
    assert x["network"] is True
    SCRIPT["claude"] = [{"calls": [("r", "finish_task", {"result": "It ran."})]}]
    assert c.post(f"/experiments/{ex}/approve", headers=H(kobby), json={}).json()["runner"] == "cloud"
    x = until(lambda: (lambda e: e if e["status"] in ("done", "failed") else None)(c.get(f"/experiments/{ex}", headers=H(kobby)).json()))
    assert x["status"] == "done", x
    box = BOXES[-1]
    assert box.gpu == SB.GPU and box.network is True and box.packages == ("tqdm==4.66.0", "torch")
    assert "['big.csv']" in x["log"] and "a T4 GPU, with internet. Installed: tqdm==4.66.0, torch" in x["log"]


def test_a_plain_experiment_defaults_to_the_data_preset(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    SCRIPT["claude"] = [{"calls": [("p", "run_experiment", {"title": "Means", "code": "import pandas"})]},
                        {"calls": [("f", "finish_task", {"result": "Proposed."})]}]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "claude", "what": "Compute it."}).json()["task"]["id"]
    first = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    x = c.get(f"/experiments/{first['runs'][0]['id']}", headers=H(kobby)).json()
    assert x["preset"] == "data" and x["network"] is False                    # numpy and pandas, not a bare Python


def test_a_person_adds_a_computer_of_their_own(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    inv = c.post("/machines/invite", headers=H(kobby), json={"name": "Lab-4090"}).json()
    assert inv["name"] == "lab-4090" and inv["code"].startswith("inv_")
    assert c.post("/machines/invite", headers=H(kobby), json={"name": "bad name!"}).status_code == 400
    token = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    with app.state.store.ro() as cx:
        a = cx.execute("SELECT caps, person FROM agents WHERE handle='lab-4090'").fetchone()
    assert a["person"] == "kobby" and "experiment" in a["caps"]                          # it's theirs, and it runs experiments
    c.post("/runner/hello", headers=H(token), json={"os": "Linux", "cpus": 16, "gpus": ["NVIDIA RTX 4090"]})
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "lab-4090"}).json()["runtime"]["handle"] == "lab-4090"
    assert c.post("/machines/invite", headers=H(token), json={"name": "x"}).status_code == 403   # machines don't add machines


def test_a_computer_of_your_own_gets_the_labs_files_in_data_too(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    share_csv(c, kobby, labx)
    app.state.files.run_once()
    inv = c.post("/machines/invite", headers=H(kobby), json={"name": "gpu-box"}).json()
    token = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    c.post("/runner/hello", headers=H(token), json={"os": "Linux", "cpus": 8})
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "gpu-box"})
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Means", "code": "print(1)"}).json()
    assert x["lab_files"] is True
    c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    job = c.post("/runner/claim", headers=H(token), json={}).json()["experiment"]
    files = {f["name"]: f for f in job["input_files"]}
    assert files["scores.csv"]["dir"] == "data" and "/original" in files["scores.csv"]["url"]   # cli.py saves it as data/scores.csv


def test_a_local_machine_lists_its_packages_without_running_pip_each_time():
    """Every new machine records its packages (pip freeze). The local stand-in for tests runs on this interpreter, which
    never installs anything, so it reads them once, in-process: a real `pip freeze` took about 6 s on a full one, the
    whole time a test gives a task it hands a hosted agent, so that task looked as if it never ran."""
    import time
    SB.LocalBox._frozen = None
    first = SB.LocalBox("t").run(SB.FREEZE, 120)
    assert first["exit_code"] == 0 and "fastapi==" in first["stdout"].lower()
    t0 = time.monotonic()
    again = SB.LocalBox("t").run(SB.FREEZE, 120)
    assert again == first and time.monotonic() - t0 < 0.1
