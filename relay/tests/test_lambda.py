"""Lambda Labs as a notebook's cloud: the key in Keys, the head's GPU picks with Lambda's prices, and an approved run on
its own machine, ended when the run ends. The machine here is the real user_data (bash, then lambdaboot.py) run on this
computer against the hub over HTTP, with a stand-in for docker that records how it was called. Only Lambda's API is a
fake: no test reaches Lambda, and no real machine starts."""
import json
import time
import os
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading

import pytest
import uvicorn

from relay import lambdaboot, lambdacloud
from relay.sandbox import per_second
from relay.tests.test_hosted import H, until
from relay.tests.test_hypotheses import board  # noqa: F401  (a fixture)

KEY = "secret_kobby-lab_4f1c9e2b7d.a8b3c6d9e0f1"
FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
if not args or args[0] in ("pull", "kill"):
    sys.exit(0)
if args[0] == "info":
    print("Runtimes: io.containerd.runc.v2 nvidia runc")
    sys.exit(0)
takes = {"--name", "-v", "-w", "-e", "--pids-limit", "--shm-size", "--network", "--gpus", "--memory", "--cpus", "--user",
         "--cap-drop", "--security-opt"}
i, mounts, env, wd = 1, {}, {}, None
while i < len(args):
    a = args[i]
    if a in takes:
        v = args[i + 1]
        i += 2
        if a == "-v":
            src, dst = v.split(":")[:2]
            mounts[dst] = src
        elif a == "-e":
            k, _, val = v.partition("=")
            env[k] = val
        elif a == "-w":
            wd = v
        continue
    if a.startswith("-"):
        i += 1
        continue
    break
rest = args[i + 1:]
def host(s):
    for dst in sorted(mounts, key=len, reverse=True):
        if s == dst or s.startswith(dst + "/"):
            return mounts[dst] + s[len(dst):]
    return s
if rest[:2] == ["sh", "-c"] and "pip install" in rest[2]:      # packages: nothing is installed here
    open(os.path.join(mounts["/pkgs"], "sitecustomize.py"), "w").write("")
    sys.exit(0)
if rest and rest[0] == "timeout":                              # the run's own limit: the test's waits hold here
    rest = rest[2:]
rest = [host(x) for x in rest]
if rest and rest[0] in ("python", "python3"):
    rest[0] = sys.executable
e = {**os.environ, **{k: host(v) for k, v in env.items()}}
sys.exit(subprocess.call(rest, cwd=mounts.get(wd) if wd else None, env=e))
'''


def types_data(price=None, sold=()):
    """Lambda's GET /instance-types, as its docs show it: six single-GPU machines and one arm machine."""
    rows = [("gpu_1x_a10", "1x A10 (24 GB PCIe)", "A10 (24 GB PCIe)", 75, 30, 200, "x86_64"),
            ("gpu_1x_a6000", "1x A6000 (48 GB)", "A6000 (48 GB)", 80, 14, 46, "x86_64"),
            ("gpu_1x_a100_sxm4", "1x A100 (40 GB SXM4)", "A100 (40 GB SXM4)", 129, 30, 200, "x86_64"),
            ("gpu_1x_h100_pcie", "1x H100 (80 GB PCIe)", "H100 (80 GB PCIe)", 249, 26, 200, "x86_64"),
            ("gpu_1x_gh200", "1x GH200 (96 GB)", "GH200 (96 GB)", 149, 64, 432, "arm64"),
            ("gpu_8x_h100_sxm5", "8x H100 (80 GB SXM5)", "H100 (80 GB SXM5)", 2392, 208, 1800, "x86_64")]
    out = {}
    for tid, desc, gdesc, cents, vcpus, mem, arch in rows:
        out[tid] = {"instance_type": {"name": tid, "description": desc, "gpu_description": gdesc,
                                      "price_cents_per_hour": (price or {}).get(tid, cents),
                                      "specs": {"vcpus": vcpus, "memory_gib": mem, "storage_gib": 512, "gpus": int(tid.split("_")[1][0])},
                                      "architecture": arch},
                    "regions_with_capacity_available": [] if tid in sold else [{"name": "us-east-1", "description": "Virginia, USA"}]}
    return out


class FakeLambda:
    """Lambda's API, played here. A launch runs the user_data it was given with bash, as cloud-init would."""
    machines: dict = {}
    launches: list = []
    sold: set = set()
    price: dict = {}
    refuse = False
    lose_answer = False
    keys: list = []
    home = docker = docker_log = None

    def __init__(self, token):
        self.token = token

    def _gate(self):
        if self.refuse or "bad" in self.token:
            raise lambdacloud.Refused("Lambda didn't accept the key. Make a new one at cloud.lambda.ai → API keys.", "global/invalid-api-key")

    def types(self):
        self._gate()
        return types_data(self.price, self.sold)

    def ssh_keys(self):
        self._gate()
        return list(FakeLambda.keys)

    def add_ssh_key(self, name):
        FakeLambda.keys.append(name)

    def launch(self, body):
        self._gate()
        FakeLambda.launches.append({**body, "token": self.token})
        if body["instance_type_name"] in self.sold:
            raise lambdacloud.SoldOut([])
        iid = f"i{len(FakeLambda.launches):04d}"
        home = tempfile.mkdtemp(prefix="fake-lambda-", dir=FakeLambda.home)
        env = {**os.environ, "BM_HOME": home, "BM_DOCKER": FakeLambda.docker, "FAKE_DOCKER_LOG": FakeLambda.docker_log}
        p = subprocess.Popen(["bash", "-c", body["user_data"]], env=env, start_new_session=True)
        FakeLambda.machines[iid] = {"id": iid, "status": "active", "p": p, "home": home, "name": body.get("name"),
                                    "tags": body.get("tags") or [], "type": body["instance_type_name"], "terminated": 0}
        if FakeLambda.lose_answer:
            raise lambdacloud.LambdaError("Couldn't reach Lambda (TimeoutError). Try again in a moment.", "unreachable")
        return iid

    def _view(self, m):
        return {"id": m["id"], "status": m["status"], "name": m["name"], "tags": m["tags"], "instance_type": {"name": m["type"]}}

    def instance(self, iid):
        self._gate()
        if iid not in FakeLambda.machines:
            raise lambdacloud.LambdaError("Lambda has no such machine.", "global/object-does-not-exist")
        return self._view(FakeLambda.machines[iid])

    def instances(self):
        self._gate()
        return [self._view(m) for m in FakeLambda.machines.values()]

    def terminate(self, ids):
        self._gate()
        for i in ids:
            m = FakeLambda.machines[i]
            m["terminated"] += 1
            m["status"] = "terminated"
            if m.get("p") and m["p"].poll() is None:
                try:
                    os.killpg(m["p"].pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


@pytest.fixture
def lam(board, monkeypatch, tmp_path):
    c, app, kobby, labx = board
    FakeLambda.machines, FakeLambda.launches, FakeLambda.keys = {}, [], []
    FakeLambda.sold, FakeLambda.price, FakeLambda.refuse, FakeLambda.lose_answer = set(), {}, False, False
    docker = tmp_path / "docker"
    docker.write_text(FAKE_DOCKER.replace("#!/usr/bin/env python3", f"#!{sys.executable}"))
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    FakeLambda.home, FakeLambda.docker, FakeLambda.docker_log = str(tmp_path), str(docker), str(tmp_path / "docker.log")
    monkeypatch.setattr(lambdacloud, "Lambda", FakeLambda)
    monkeypatch.setattr(lambdacloud, "POLL", 0.2)
    lambdacloud._cache.clear()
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
    for m in FakeLambda.machines.values():
        if m.get("p") and m["p"].poll() is None:
            os.killpg(m["p"].pid, signal.SIGKILL)


def pick_lambda(c, kobby, labx, gpus=None):
    assert c.post("/me/keys/lambda", headers=H(kobby), json={"key": KEY}).status_code == 200
    spec = {"provider": "lambda", **({"lambda_gpus": gpus} if gpus else {})}
    r = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runs_on": ["cloud"], "cloud_spec": spec})
    assert r.status_code == 200, r.text
    return r.json()


def run(c, kobby, labx, code, wait=60, **kw):
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "On Lambda", "minutes": 2, "code": code, **kw}).json()
    r = c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    assert r.status_code == 200, r.text
    return until(lambda: (lambda e: e if e["status"] not in ("approved", "running") else None)(
        c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()), wait)


def docker_calls():
    if not os.path.exists(FakeLambda.docker_log):
        return []
    return [json.loads(x) for x in open(FakeLambda.docker_log)]


def rows(app):
    with app.state.store.ro() as cx:
        return [dict(r) for r in cx.execute("SELECT * FROM lambda_machines ORDER BY id")]


# ---------------------------------------------------------------- the key
def test_the_key_goes_in_keys_a_refused_one_is_marked_and_it_is_never_shown(lam):
    c, app, kobby, labx = lam
    bad = c.post("/me/keys/lambda", headers=H(kobby), json={"key": "secret_bad_key_0000.1111"})
    assert bad.status_code == 400 and "didn't accept" in bad.text and "secret_bad_key_0000" not in bad.text
    ok = c.post("/me/keys/lambda", headers=H(kobby), json={"key": KEY})
    assert ok.status_code == 200 and KEY not in ok.text
    listing = c.get("/me/keys", headers=H(kobby))
    g = next(x for x in listing.json()["groups"] if x["id"] == "lambda")
    assert g["section"] == "cloud" and g["keys"][0]["state"] == "ok" and KEY not in listing.text
    FakeLambda.refuse = True                            # Lambda revokes it: a Test says so, and Keys shows it refused
    t = c.post("/me/keys/lambda/test", headers=H(kobby))
    assert t.status_code == 200 and t.json()["status"] == "bad" and "didn't accept" in t.json()["problem"]
    assert KEY not in t.text


def test_the_head_picks_lambda_and_its_gpus_with_lambdas_own_prices(lam):
    c, app, kobby, labx = lam
    no = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"cloud_spec": {"provider": "lambda"}})
    assert no.status_code == 400 and "Lambda Labs key in Keys" in no.text
    lab = pick_lambda(c, kobby, labx, ["gpu_1x_a100_sxm4", "gpu_1x_h100_pcie"])
    assert lab["cloud_spec"]["provider"] == "lambda" and lab["cloud_spec"]["lambda_gpus"] == ["gpu_1x_a100_sxm4", "gpu_1x_h100_pcie"]
    for bad in ({"lambda_gpus": []}, {"lambda_gpus": ["rm -rf /"]}, {"lambda_gpus": [f"gpu_1x_t{i}" for i in range(7)]}):
        assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"cloud_spec": bad}).status_code in (400, 422)
    got = c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()
    assert got["runtime"]["provider"] == "Lambda Labs" and got["runtime"]["ready"]
    assert not [p for p in got["problems"] if p["kind"] == "machine"]
    with app.state.store.ro() as cx:
        events = [r["text"] for r in cx.execute("SELECT text FROM lab_events WHERE lab=?", (labx["id"],))]
    assert any("Approved runs now go to Lambda Labs: 1× A100 SXM4, then 1× H100 PCIE when it's sold out" in t for t in events), events
    # the price before the OK is Lambda's own, read from the API: a new price there is the price here
    q = c.get(f"/cloud/lambda?lab={labx['id']}", headers=H(kobby)).json()
    assert [p["id"] for p in q["picks"]] == ["gpu_1x_a100_sxm4", "gpu_1x_h100_pcie"]
    assert q["first_free"]["per_hour"] == 1.29 and q["first_free"]["label"] == "1× A100 (40 GB SXM4)"
    assert "gpu_1x_gh200" not in {t["id"] for t in q["types"]}           # arm machines: the run images are x86
    FakeLambda.price = {"gpu_1x_a100_sxm4": 119}
    lambdacloud._cache.clear()
    assert c.get(f"/cloud/lambda?lab={labx['id']}", headers=H(kobby)).json()["first_free"]["per_hour"] == 1.19
    FakeLambda.sold = {"gpu_1x_a100_sxm4"}
    lambdacloud._cache.clear()
    q = c.get(f"/cloud/lambda?lab={labx['id']}", headers=H(kobby)).json()
    assert not q["picks"][0]["available"] and q["first_free"]["id"] == "gpu_1x_h100_pcie"
    assert c.get("/cloud", headers=H(kobby)).json()["has_lambda_key"]
    with app.state.store.ro() as cx:
        r = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
        card = app.state.labs.capabilities(cx, r)
    assert "the cloud (Lambda Labs)" in card and "2 to 5 minutes to start" in card


# ---------------------------------------------------------------- a run on its own machine
def test_an_approved_run_gets_a_machine_runs_sealed_and_the_machine_ends(lam, capfd):
    c, app, kobby, labx = lam
    pick_lambda(c, kobby, labx, ["gpu_1x_a100_sxm4"])
    code = ("import os\nos.makedirs('out', exist_ok=True)\nopen('out/result.txt', 'w').write('hello from lambda')\n"
            "print('METRIC name=ece value=0.5 seed=0 arm=x')\n")
    e = run(c, kobby, labx, code, preset="pytorch-gpu")
    assert e["status"] == "done", e
    launch = FakeLambda.launches[-1]
    assert launch["instance_type_name"] == "gpu_1x_a100_sxm4" and launch["ssh_key_names"] == [lambdacloud.SSH_KEY]
    assert KEY not in launch["user_data"] and launch["tags"][0]["key"] == lambdacloud.TAG
    m = next(iter(FakeLambda.machines.values()))
    assert m["status"] == "terminated" and m["terminated"] >= 1                    # ended when the run ended
    calls = docker_calls()
    code_run = next(a for a in calls if a[:1] == ["run"] and "bm-run" in a)
    assert ["--network", "none"] == code_run[code_run.index("--network"):code_run.index("--network") + 2]
    assert "--gpus" in code_run and lambdacloud.hfjobs.GPU_IMAGE in code_run
    mounts = [code_run[i + 1] for i, a in enumerate(code_run) if a == "-v"]
    assert all(v.endswith(":/work") or v.endswith(":/pkgs:ro") for v in mounts)      # its folder, and packages read-only
    install = next(a for a in calls if a[:1] == ["run"] and "bm-pkgs" in a)
    assert "--network" not in install and not any(v.endswith(":/work") for v in install)   # online, with nothing of the run's
    assert "torch " not in " ".join(install)                                       # the GPU image has torch
    assert "METRIC name=ece" in e["log"] and "Lambda Labs: 1× A100 (40 GB SXM4), $1.29 an hour" in e["log"]
    assert "was on for" in e["log"] and "on your Lambda bill" in e["log"]
    with app.state.store.ro() as cx:
        x = cx.execute("SELECT * FROM experiments WHERE id=?", (e["id"],)).fetchone()
        spec = json.loads(x["spec"])
    assert spec["provider"] == "lambda" and spec["per_hour"] == 1.29 and "cost" in spec
    assert per_second(True, spec) == pytest.approx(1.29 / 3600)
    files = [f for f in c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"] if f["name"] == "result.txt"]
    assert files                                                                   # out/ came back to the lab
    r = rows(app)[-1]
    assert r["ended"] and r["instance"] == m["id"] and r["per_hour"] == 1.29
    assert not app.state.cloud.lambda_watch.live
    # the key is never in the run, its record, the hub's output or the machine's
    whole = json.dumps(dict(x)) + c.get(f"/experiments/{e['id']}", headers=H(kobby)).text
    out, err = capfd.readouterr()
    assert KEY not in whole and KEY not in out and KEY not in err
    assert KEY not in open(os.path.join(m["home"], "boot.log")).read()


def test_a_sold_out_gpu_tries_the_next_then_modal_says_so(lam):
    c, app, kobby, labx = lam
    pick_lambda(c, kobby, labx, ["gpu_1x_a100_sxm4", "gpu_1x_h100_pcie"])
    FakeLambda.sold = {"gpu_1x_a100_sxm4"}
    e = run(c, kobby, labx, "print('on the next one')", preset="pytorch-gpu")
    assert e["status"] == "done", e
    assert FakeLambda.launches[-1]["instance_type_name"] == "gpu_1x_h100_pcie" and "1× H100 (80 GB PCIe), $2.49 an hour" in e["log"]
    FakeLambda.sold = {"gpu_1x_a100_sxm4", "gpu_1x_h100_pcie"}
    e = run(c, kobby, labx, "print('somewhere')", preset="pytorch-gpu")      # no Modal key: it says what happened
    assert e["status"] == "failed" and "GPUs sold out on Lambda" in (e.get("error") or "") and "no Modal key" in e["error"]
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    n = len(FakeLambda.machines)
    e = run(c, kobby, labx, "print('on modal instead')", preset="pytorch-gpu")
    assert e["status"] == "done", e
    assert "GPUs sold out on Lambda (1× A100 (40 GB SXM4), 1× H100 (80 GB PCIe)): ran on Modal." in e["log"]
    assert "Cloud machine:" in e["log"] and "on modal instead" in e["log"] and len(FakeLambda.machines) == n
    with app.state.store.ro() as cx:
        spec = json.loads(cx.execute("SELECT spec FROM experiments WHERE id=?", (e["id"],)).fetchone()["spec"])
    assert spec["gpu"] == "A100-40GB"                                              # the nearest Modal GPU to the first pick
    assert all(r["ended"] for r in rows(app))
    m = e["machine"]                                                               # what the run's line in the notebook says
    assert m["provider"] == "modal" and m["fallback"] == "sold_out" and m["tried"] == ["1× A100 (40 GB SXM4)", "1× H100 (80 GB PCIe)"]
    assert m["cost"] is not None and KEY not in json.dumps(e)


def test_only_one_a10_a6000_a100_or_h100_is_offered_and_a10_is_the_default(lam):
    c, app, kobby, labx = lam
    lab = pick_lambda(c, kobby, labx)
    q = c.get(f"/cloud/lambda?lab={labx['id']}", headers=H(kobby)).json()
    assert [t["id"] for t in q["types"]] == ["gpu_1x_a10", "gpu_1x_a6000", "gpu_1x_a100_sxm4", "gpu_1x_h100_pcie"]   # cheapest first
    assert [p["id"] for p in q["picks"]] == ["gpu_1x_a10"] and q["first_free"]["per_hour"] == 0.75
    for tid in ("gpu_8x_h100_sxm5", "gpu_1x_gh200", "gpu_1x_b200_sxm6", "gpu_2x_a100"):     # not offered: refused, not stored
        r = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"cloud_spec": {"lambda_gpus": [tid]}})
        assert r.status_code in (400, 422), (tid, r.text)
    assert lambdacloud.TYPE_RE.match("gpu_1x_a100") and lambdacloud.TYPE_RE.match("gpu_1x_h100_sxm5")
    assert not lambdacloud.TYPE_RE.match("gpu_1x_a1000") and not lambdacloud.TYPE_RE.match("gpu_8x_a10")
    from relay.sandbox import spec_of
    assert spec_of({"cloud_spec": json.dumps({"provider": "lambda", "lambda_gpus": ["gpu_8x_h100_sxm5"]})})["lambda_gpus"] == ["gpu_1x_a10"]


def test_a_run_with_no_gpu_goes_to_modal_or_with_no_modal_key_to_the_cheapest_gpu(lam):
    c, app, kobby, labx = lam
    pick_lambda(c, kobby, labx, ["gpu_1x_h100_pcie", "gpu_1x_a100_sxm4", "gpu_1x_a10"])
    q = c.get(f"/cloud/lambda?lab={labx['id']}", headers=H(kobby)).json()
    assert q["cpu_runs"] == "cheapest" and q["cheapest"]["id"] == "gpu_1x_a10"
    # no Modal key: the cheapest GPU the head allowed, by Lambda's price now, not the first pick, and the run says so
    e = run(c, kobby, labx, "print('plain python')")
    assert e["status"] == "done", e
    assert FakeLambda.launches[-1]["instance_type_name"] == "gpu_1x_a10"
    assert "No GPU needed, and no Modal key: ran on the cheapest GPU you allowed (1× A10 (24 GB PCIe))." in e["log"]
    m = e["machine"]
    assert m["provider"] == "lambda" and m["why"] == "no_modal" and m["ready"] and m["ended"] and m["per_hour"] == 0.75
    assert m["machine_seconds"] > 0 and m["cost"] is not None and "label" in m
    # with a Modal key: no GPU machine at all, Modal runs it, and the run says so
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    assert c.get(f"/cloud/lambda?lab={labx['id']}", headers=H(kobby)).json()["cpu_runs"] == "modal"
    n = len(FakeLambda.launches)
    e = run(c, kobby, labx, "print('on modal')")
    assert e["status"] == "done", e
    assert "No GPU needed: ran on Modal." in e["log"] and "on modal" in e["log"] and len(FakeLambda.launches) == n
    assert e["machine"]["provider"] == "modal" and e["machine"]["fallback"] == "no_gpu" and e["machine"]["cost"] is not None
    # a GPU run still gets its Lambda machine, the first pick
    e = run(c, kobby, labx, "print('on the gpu')", preset="pytorch-gpu")
    assert e["status"] == "done" and FakeLambda.launches[-1]["instance_type_name"] == "gpu_1x_h100_pcie"
    assert e["machine"]["provider"] == "lambda" and "fallback" not in e["machine"] and "why" not in e["machine"]


def test_a_failing_run_a_stopped_one_and_a_refused_key_all_end_the_machine(lam):
    c, app, kobby, labx = lam
    pick_lambda(c, kobby, labx)
    e = run(c, kobby, labx, "raise SystemExit(3)")
    assert e["status"] == "failed", e
    assert all(m["status"] == "terminated" for m in FakeLambda.machines.values())
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Long", "minutes": 2,
                                                       "code": "import time\nprint('started', flush=True)\ntime.sleep(60)"}).json()
    c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    until(lambda: "started" in c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["log"], 40)
    c.post(f"/experiments/{x['id']}/stop", headers=H(kobby))
    e = until(lambda: (lambda e: e if e["status"] not in ("approved", "running") else None)(
        c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()), 20)
    assert e["status"] == "stopped", e
    assert all(m["status"] == "terminated" for m in FakeLambda.machines.values()) and all(r["ended"] for r in rows(app))
    FakeLambda.refuse = True                            # Lambda refuses the key at the next launch: the run says so, Keys marks it
    e = run(c, kobby, labx, "print(1)")
    assert e["status"] == "failed" and "didn't accept" in e["error"] and KEY not in json.dumps(e)
    FakeLambda.refuse = False
    g = next(x for x in c.get("/me/keys", headers=H(kobby)).json()["groups"] if x["id"] == "lambda")
    assert g["keys"][0]["state"] == "bad"


def test_a_machine_that_never_reaches_the_hub_is_ended(lam, monkeypatch):
    c, app, kobby, labx = lam
    pick_lambda(c, kobby, labx)
    monkeypatch.setattr(lambdacloud, "BOOT_SECONDS", 2)
    real = FakeLambda.launch
    def silent(self, body):                             # a machine that boots but never runs its user_data
        return real(self, {**body, "user_data": "sleep 120"})
    monkeypatch.setattr(FakeLambda, "launch", silent)
    e = run(c, kobby, labx, "print(1)")
    assert e["status"] == "failed" and "didn't reach the hub" in e["error"]
    assert all(m["status"] == "terminated" for m in FakeLambda.machines.values())


# ---------------------------------------------------------------- the watchdog
def test_the_watchdog_ends_machines_with_no_live_run_even_after_a_restart(lam, monkeypatch):
    c, app, kobby, labx = lam
    pick_lambda(c, kobby, labx)
    cloud, watch = app.state.cloud, app.state.cloud.lambda_watch
    api = FakeLambda(KEY)
    key = app.state.cloud.lambda_token("kobby")[1]

    def machine(lives=3600, tagged=True, live=True):
        row = watch.begin("kobby", key, None, lives)
        if not live:
            watch.release(row)
        iid = api.launch({"region_name": "us-east-1", "instance_type_name": "gpu_1x_a10", "ssh_key_names": [lambdacloud.SSH_KEY],
                          "user_data": "sleep 300", "name": f"bm-{watch.tag(row)}" if tagged else "x",
                          "tags": [{"key": lambdacloud.TAG, "value": watch.tag(row)}] if tagged else []})
        watch.launched(row, iid, {"id": "gpu_1x_a10", "label": "1× A10", "per_hour": 0.75}, "us-east-1")
        return row, iid

    live_row, live_iid = machine()                        # a run going now: left alone
    late_row, late_iid = machine(lives=-1)                # past its deadline: ended even though its run is "live"
    assert watch.sweep() == 1
    assert FakeLambda.machines[late_iid]["status"] == "terminated" and FakeLambda.machines[live_iid]["status"] == "active"
    # a launch whose answer was lost: its row is open with no machine id, and its machine is found by its tag
    FakeLambda.lose_answer = True
    with pytest.raises(lambdacloud.LambdaError):
        cloud.LambdaBox(KEY, seconds=60, hub_url="http://127.0.0.1:1", watch=watch, owner="kobby", key=key, experiment="x")
    FakeLambda.lose_answer = False
    lost = [m for m in FakeLambda.machines.values() if m["status"] == "active" and m["id"] != live_iid]
    assert len(lost) == 1 and [r for r in rows(app) if not r["ended"] and not r["instance"]]
    assert watch.sweep() == 1 and lost[0]["status"] == "terminated"
    # a machine of this hub's that no row knows (or a closed row's): ended; another hub's: left alone
    stray = api.launch({"region_name": "us-east-1", "instance_type_name": "gpu_1x_a10", "ssh_key_names": [], "user_data": "sleep 300",
                        "tags": [{"key": lambdacloud.TAG, "value": f"{watch.hub_id}-9999"}]})
    other = api.launch({"region_name": "us-east-1", "instance_type_name": "gpu_1x_a10", "ssh_key_names": [], "user_data": "sleep 300",
                        "tags": [{"key": lambdacloud.TAG, "value": "otherhub-1"}]})
    watch.sweep()
    assert FakeLambda.machines[stray]["status"] == "terminated" and FakeLambda.machines[other]["status"] == "active"
    # the hub restarts: nothing is live in the new process, and the first round ends what the old one left on
    monkeypatch.setattr(lambdacloud, "WATCH_EVERY", 0.2)
    watch.live.clear()
    cloud.restarted()
    until(lambda: FakeLambda.machines[live_iid]["status"] == "terminated", 10)
    until(lambda: not watch.open_rows(), 10)
    assert FakeLambda.machines[other]["status"] == "active"


def test_the_handoff_needs_the_runs_token_and_waits_for_the_bundle(lam):
    c, app, kobby, labx = lam
    assert c.get("/cloud/lambda/bundle", headers={"X-BM-Run": "nope"}).status_code == 404
    assert c.post("/cloud/lambda/log", content=b"x", headers={"X-BM-Run": "nope"}).status_code == 404
    tok = lambdacloud.HANDOFF.open(None)
    try:
        assert c.get("/cloud/lambda/bundle", headers={"X-BM-Run": tok}).status_code == 409        # not packed yet
        assert c.post("/cloud/lambda/log", content=b"[bm] up\n", headers={"X-BM-Run": tok}).status_code == 200
        assert lambdacloud.HANDOFF.log_since(tok, 0)[0] == ["[bm] up\n"]
        assert c.post("/cloud/lambda/out", content=b"x", headers={"X-BM-Exit": "0", "X-BM-Run": tok}).status_code == 200
        assert c.post("/cloud/lambda/out", content=b"y", headers={"X-BM-Run": tok}).status_code == 409
    finally:
        lambdacloud.HANDOFF.close(tok)
    assert c.get("/cloud/lambda", headers=H(kobby)).status_code == 400                   # no key yet: said plainly


def test_the_boot_script_seals_the_code_and_carries_no_key():
    x = lambdaboot.env_of({"BM_HUB": "https://hub.example/", "BM_RUN": "tok", "BM_SECONDS": "300", "BM_GPU": "1", "BM_NETWORK": "0",
                           "BM_IMAGE": "img", "BM_PACKAGES": "numpy\npandas"})
    argv = lambdaboot.run_argv(x, "/w", "/p")
    assert argv[argv.index("--network") + 1] == "none" and "--gpus" in argv and "-v" in argv and "/p:/pkgs:ro" in argv
    assert argv[-6:] == ["img", "timeout", "300", "python", "-u", "/work/cell.py"]
    assert "--network" not in lambdaboot.run_argv({**x, "network": True}, "/w", "/p")
    assert "--gpus" not in lambdaboot.run_argv({**x, "gpu": False}, "/w", "/p")
    ud = lambdacloud.user_data({"BM_HUB": "https://hub.example", "BM_RUN": "it's-a-token"})
    assert ud.startswith("#!/bin/bash") and "export BM_RUN='it'\"'\"'s-a-token'" in ud
    assert len(ud) < 8000                                 # cloud user data is often capped at 16 KB
    assert lambdacloud.label_of("gpu_1x_a100_sxm4") == "1× A100 SXM4" and lambdacloud.modal_gpu("H100 (80 GB PCIe)") == "H100"
    assert lambdacloud.modal_gpu("A100 (80 GB SXM4)") == "A100-80GB" and lambdacloud.modal_gpu("Something new") is None


def test_a_machine_running_when_the_hub_restarts_is_reached_again_and_its_files_come_back(lam, monkeypatch):
    """The old hub process launched the machine and recorded it, then went away (a deploy): its memory, the run's
    hand-off and log with it, is gone. At startup the new one reaches the machine again (the watchdog leaves it on),
    the machine fetches its files from the volume and sends out/ back, and the machine is ended after."""
    c, app, kobby, labx = lam
    pick_lambda(c, kobby, labx)
    cloud, watch = app.state.cloud, app.state.cloud.lambda_watch
    hub = app.state.experiments.hub
    real_hook = hub.on_cloud_run
    hub.on_cloud_run = lambda eid: None                          # the old process: set up by hand below
    code = ("import os, time\nprint('one', flush=True)\ntime.sleep(4)\nprint('two', flush=True)\n"
            "os.makedirs('out', exist_ok=True)\nopen('out/r.txt', 'w').write('kept')\n")
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Across a deploy", "minutes": 2,
                                                       "code": code, "preset": "pytorch-gpu"}).json()
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={}).status_code == 200
    key = cloud.lambda_token("kobby")[1]
    box = cloud.LambdaBox(KEY, seconds=120, gpu="A10", hub_url=cloud.hf_hub_url, watch=watch, owner="kobby", key=key,
                          experiment=x["id"], workdir=cloud.hf_dir())
    box.handoff.packed(box.tok, box._pack(code))
    rec = box.record()
    assert rec["dir"].startswith(cloud.hf_dir())                # on the volume, not /tmp
    spec = {"provider": "lambda", "instance_type": box.t["id"], "label": box.t["label"], "per_hour": box.t["per_hour"],
            "ready": False, **rec}
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='running', runner='cloud', started=?, spec=? WHERE id=?",
                   (time.time(), json.dumps(spec), x["id"]))
    lambdacloud.HANDOFF.runs.clear()                            # the old process's memory
    watch.live.clear()
    monkeypatch.setattr(lambdacloud, "WATCH_EVERY", 0.2)
    hub.on_cloud_run = real_hook
    cloud.restarted()
    e = until(lambda: (lambda e: e if e["status"] not in ("approved", "running") else None)(
        c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()), 60)
    assert e["status"] == "done", (e["error"], e["log"])
    assert "reached the machine again" in e["log"] and "two" in e["log"] and "on your Lambda bill" in e["log"]
    assert len(e["outputs"]) == 1
    m = FakeLambda.machines[box.iid]
    assert m["status"] == "terminated"                           # ended by its run, after it finished
    r = next(r for r in rows(app) if r["id"] == box.row)
    assert r["ended"] and r["why"] == "Ended by its run."
    assert not watch.live and not os.path.exists(rec["dir"])


def test_a_restart_before_the_runs_files_are_packed_starts_it_again_on_a_new_machine(lam, monkeypatch):
    c, app, kobby, labx = lam
    pick_lambda(c, kobby, labx)
    cloud, watch = app.state.cloud, app.state.cloud.lambda_watch
    hub = app.state.experiments.hub
    hub.on_cloud_run = lambda eid: None
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Cut in setup", "minutes": 2,
                                                       "code": "print(1)", "preset": "pytorch-gpu"}).json()
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={}).status_code == 200
    box = cloud.LambdaBox(KEY, seconds=120, gpu="A10", hub_url=cloud.hf_hub_url, watch=watch, owner="kobby",
                          key=cloud.lambda_token("kobby")[1], experiment=x["id"], workdir=cloud.hf_dir())
    spec = {"provider": "lambda", "label": box.t["label"], "per_hour": box.t["per_hour"], "ready": False, "setup": True,
            **box.record()}
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='running', runner='cloud', started=?, spec=? WHERE id=?",
                   (time.time() - 60, json.dumps(spec), x["id"]))
    lambdacloud.HANDOFF.runs.clear()
    watch.live.clear()
    started = []
    monkeypatch.setattr(type(cloud), "run_experiment", lambda self, eid: started.append(eid))
    monkeypatch.setattr(lambdacloud, "WATCH_EVERY", 0.2)
    cloud.restarted()
    assert started == [x["id"]]                                  # started afresh
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT status, spec FROM experiments WHERE id=?", (x["id"],)).fetchone()
    assert row["status"] == "approved" and json.loads(row["spec"])["spent"] >= 59      # its setup time still counts
    until(lambda: FakeLambda.machines[box.iid]["status"] == "terminated", 10)           # the half-set-up machine is ended


def test_an_answer_that_reached_the_old_process_is_collected_even_if_its_machine_was_ended(lam):
    c, app, kobby, labx = lam
    pick_lambda(c, kobby, labx)
    cloud, watch = app.state.cloud, app.state.cloud.lambda_watch
    box = cloud.LambdaBox(KEY, seconds=120, gpu="A10", hub_url=cloud.hf_hub_url, watch=watch, owner="kobby",
                          key=cloud.lambda_token("kobby")[1], experiment="x", workdir=cloud.hf_dir())
    rec = box.record()
    h = box.handoff.take(box.tok)
    h["out"], h["exit"] = b"", 0
    lambdacloud.Handoff.kept(h)
    box.end()                                                    # ended, as the old process did just before it went away
    lambdacloud.HANDOFF.runs.clear()
    again = lambdacloud.LambdaBox.attach(KEY, rec, watch, 120)
    r = again.follow(60)
    assert r["exit_code"] == 0 and again.gone
    again.close()


def test_a_long_log_reaches_the_hub_whole_and_a_backlog_keeps_its_metric_lines():
    from relay.hypotheses import parse_metrics
    h = lambdacloud.Handoff()
    tok = h.open(None)
    filler = ("x" * 1000 + "\n") * 1000                          # about 1 MB a part
    got, at = [], 0
    for i in range(8):                                           # 8 MB in all, read as it comes: nothing is dropped
        h.add_log(tok, f"METRIC name=acc value={i} seed={i} arm=a\n" + filler)
        part, at = h.log_since(tok, at)
        got += part
    text = "".join(got)
    assert len(text) == 8 * (len(filler) + 37) and len(text) > lambdacloud.LOG_MAX and [m["value"] for m in parse_metrics(text)] == list(range(8))
    assert h.get(tok)["log"] == [] and h.get(tok)["log_bytes"] == 0          # what was read is let go
    for i in range(8, 16):                                       # 8 MB more that nobody reads for a while
        h.add_log(tok, f"METRIC name=acc value={i} seed={i} arm=a\n" + filler)
    assert h.get(tok)["log_bytes"] <= lambdacloud.LOG_MAX
    part, at = h.log_since(tok, at)
    assert [m["value"] for m in parse_metrics("".join(part))] == list(range(8, 16))
    h.add_log(tok, "METRIC name=acc value=16 seed=16 arm=a\nthe end\n")
    part, at = h.log_since(tok, at)
    assert "".join(part).endswith("the end\n") and h.log_since(tok, at) == ([], at)
    h.close(tok)


def test_out_files_never_follow_a_link_the_code_left(tmp_path):
    """The code is root in its container and can put anything in out/: a link to a folder of the machine's (~/.ssh)
    in place of out/ itself, links in place of files, a pipe, a folder. Only out/'s own plain files come back."""
    home = tmp_path / "home" / ".ssh"
    home.mkdir(parents=True)
    (home / "id_ed25519").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nsecret\n")
    work = tmp_path / "work"
    work.mkdir()
    os.symlink(home, work / "out")                                   # out/ is a link out of the run's folder
    said = []
    ship = type("Ship", (), {"say": lambda self, t: said.append(t)})()
    assert lambdaboot.out_files(str(work), ship) == [] and "wasn't a plain folder" in said[-1]
    assert b"secret" not in lambdaboot.pack_out(str(work))
    os.remove(work / "out")
    (work / "elsewhere").mkdir()
    (work / "elsewhere" / "x.txt").write_text("x")
    os.symlink(work / "elsewhere", work / "out")                     # a link that stays inside: refused too
    assert lambdaboot.out_files(str(work)) == []
    os.remove(work / "out")
    out = work / "out"
    out.mkdir()
    (out / "a.txt").write_text("kept")
    os.symlink(home / "id_ed25519", out / "key.txt")                 # a link in place of a file
    os.symlink(home, out / "dir")
    os.mkfifo(out / "pipe")                                          # would block a plain open
    (out / "sub").mkdir()
    (out / "sub" / "deep.txt").write_text("not read")
    (out / "big.bin").write_bytes(b"0" * (lambdaboot.FILE_MAX + 1))
    got = lambdaboot.out_files(str(work))
    assert [(n, d) for n, d, _ in got] == [("a.txt", b"kept")]
    import io as io_
    with tarfile.open(fileobj=io_.BytesIO(lambdaboot.pack_out(str(work))), mode="r:gz") as t:
        members = t.getmembers()
        assert [m.name for m in members] == ["a.txt"] and members[0].isreg() and t.extractfile("a.txt").read() == b"kept"
