"""The BouncingMoon runner, end to end against a live hub: an approved experiment runs, its log streams,
its out/ files come back, a stop and a time limit end it. In a real container where Docker runs."""
import json
import os
import shutil
import socket
import subprocess
import threading
import time

import pytest
import uvicorn

from relay import cli
from relay.hub import create_app

ADMIN = "runner-admin"


def docker_ok() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0 \
        and subprocess.run(["docker", "image", "inspect", "python:3.12-slim"], capture_output=True).returncode == 0


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


@pytest.fixture
def lab(tmp_path):
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    app = create_app(data_dir=str(tmp_path / "hub"), admin_token=ADMIN, caption_threads=False, media_threads=True,
                     caption_public_url=url, allow_private_fetch=True)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    admin = cli.Hub(url, ADMIN)
    kobby = admin.post("/owner", {"handle": "kobby"})["token"]
    K = cli.Hub(url, kobby)
    claude = cli.Hub(url, K.post("/agents", {"handle": "claude"})["token"])
    box = cli.Hub(url, K.post("/agents", {"handle": "gpu-box"})["token"])
    box.put("/agents/me/caps", {"caps": ["experiment"]})                      # what `cli.py runner` does first
    thread = K.post("/messages", {"channel": "direct", "text": "@claude try it", "mentions": ["claude"]})["id"]
    yield {"K": K, "claude": claude, "box": box, "thread": thread, "work": str(tmp_path / "runs"), "app": app}
    srv.should_exit = True; t.join(5)


def approved(lab, **body):
    x = lab["claude"].post("/experiments", {"thread": lab["thread"], "title": "t", **body})
    lab["K"].post(f"/experiments/{x['id']}/approve", {"runner": "gpu-box"})
    return x


def quiet(*a, **k):
    pass


def run_one(lab, container):
    lab["box"].put("/agents/me/caps", {"caps": ["experiment"]})
    x = lab["box"].post("/runner/claim")["experiment"]
    return cli.run_experiment_here(lab["box"], x, lab["work"], container, log=quiet, flush_every=0.2)


CODE = """import json, os, sys
print("rows:", len(open("data.csv").read().splitlines()))
os.makedirs("out/charts", exist_ok=True)
json.dump({"mean": 5.5}, open("out/result.json", "w"))
open("out/charts/plot.txt", "w").write("a chart")
print("done")
"""


def give_input(lab):
    p = os.path.join(lab["work"] + "-in", "data.csv"); os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write("a\n1\n2\n")
    aid = lab["claude"].upload(p)["id"]
    return lab["claude"].post("/media", {"artifact": aid})["id"]


@pytest.mark.parametrize("container", [False, pytest.param(True, marks=pytest.mark.skipif(not docker_ok(), reason="needs Docker and python:3.12-slim"))])
def test_an_approved_experiment_runs_and_its_files_come_back(lab, container):
    mid = give_input(lab)
    x = approved(lab, code=CODE, inputs=[mid])
    out = run_one(lab, container)
    assert out["status"] == "done", lab["K"].get(f"/experiments/{x['id']}")["log"][-3000:]
    seen = lab["K"].get(f"/experiments/{x['id']}")
    assert "rows: 3" in seen["log"] and "done" in seen["log"]
    assert len(seen["outputs"]) == 2                                          # out/ files, folders flattened
    names = sorted(lab["app"].state.media.get(m)["name"] for m in seen["outputs"])
    assert names == ["charts_plot.txt", "result.json"]
    msgs = lab["K"].get("/messages", thread=lab["thread"])
    assert any("finished in" in m["text"] and m["from"] == "gpu-box" for m in msgs)


def test_a_failing_experiment_reports_its_error(lab):
    approved(lab, code="print('starting')\nraise SystemExit(3)\n")
    out = run_one(lab, False)
    assert out["status"] == "failed" and out["exit_code"] == 3


def test_stop_and_time_limit_end_a_run(lab):
    x = approved(lab, code="import time\nprint('working', flush=True)\ntime.sleep(60)\n")
    lab["box"].put("/agents/me/caps", {"caps": ["experiment"]})
    claimed = lab["box"].post("/runner/claim")["experiment"]
    threading.Timer(1.0, lambda: lab["K"].post(f"/experiments/{x['id']}/stop")).start()
    t0 = time.monotonic()
    out = cli.run_experiment_here(lab["box"], claimed, lab["work"], False, log=quiet, flush_every=0.2)
    assert out["status"] == "stopped" and time.monotonic() - t0 < 20

    y = approved(lab, code="import time\ntime.sleep(120)\n", minutes=1)
    claimed = lab["box"].post("/runner/claim")["experiment"]
    claimed["minutes"] = 0.02                                                  # ~1 second, for the test
    out = cli.run_experiment_here(lab["box"], claimed, lab["work"], False, log=quiet, flush_every=0.2)
    assert out["status"] == "timed_out", out


def test_a_notebook_runs_and_comes_back_with_its_outputs(lab):
    pytest.importorskip("nbclient"); pytest.importorskip("ipykernel")
    nb = {"cells": [{"cell_type": "code", "metadata": {}, "outputs": [], "execution_count": None,
                     "source": "x = 6 * 7\nprint(x)"}], "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3"}},
          "nbformat": 4, "nbformat_minor": 5}
    x = approved(lab, code=json.dumps(nb), filename="analysis.ipynb")
    out = run_one(lab, False)
    assert out["status"] == "done", lab["K"].get(f"/experiments/{x['id']}")["log"][-2000:]
    media = lab["app"].state.media
    (mid,) = out["outputs"]
    assert media.get(mid)["name"] == "analysis.executed.ipynb"
    with open(media.blob(media.row(mid)["artifact"])) as f:
        ran = json.load(f)
    assert "42" in json.dumps(ran["cells"][0]["outputs"])


def test_the_runner_says_what_to_do_without_docker(lab, monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    with pytest.raises(cli.BouncingMoonError, match="--no-container"):
        cli.run_runner(lab["box"], container=True, once=True, log=quiet)
