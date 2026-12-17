"""A deploy stops the hub with SIGTERM. A helper waiting on /tasks/mine (up to 50 s) is answered at once with no new task,
never cut off with a 500 or a dropped connection, and the process exits within the grace the Dockerfile gives it."""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "x-admin"
H = lambda t: {"Authorization": f"Bearer {t}"}
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SERVE = r"""
import json, socket, sys
import uvicorn
from fastapi.testclient import TestClient
from relay.hub import create_app
app = create_app(data_dir=sys.argv[1], admin_token="x-admin")
c = TestClient(app)
kob = c.post("/owner", headers={"Authorization": "Bearer x-admin"}, json={"handle": "kobby"}).json()["token"]
tok = c.post("/agents", headers={"Authorization": "Bearer " + kob}, json={"handle": "my-codex"}).json()["token"]
with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
print("READY " + json.dumps({"port": port, "token": tok, "person": kob}), flush=True)
uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=10)
"""


def test_a_waiting_poll_is_answered_when_the_hub_is_told_to_stop():
    p = subprocess.Popen([sys.executable, "-c", SERVE, tempfile.mkdtemp()], cwd=ROOT, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": os.pathsep.join(
                             [ROOT] + [x for x in os.environ.get("PYTHONPATH", "").split(os.pathsep) if x])})
    try:
        info = {}
        for line in p.stdout:                            # the hub may say other things first
            if line.startswith("READY "):
                info = json.loads(line[6:])
                break
        assert info, p.stderr.read()
        base = f"http://127.0.0.1:{info['port']}"
        for _ in range(200):
            try:
                urllib.request.urlopen(base + "/health", timeout=1)
                break
            except Exception:
                time.sleep(0.05)
        got = {}

        def poll():
            req = urllib.request.Request(base + "/tasks/mine?after=0&wait=45", headers=H(info["token"]))
            t0 = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    got.update(status=r.status, body=json.loads(r.read()), took=time.monotonic() - t0)
            except urllib.error.HTTPError as e:
                got.update(status=e.code, took=time.monotonic() - t0)
            except Exception as e:
                got.update(error=repr(e), took=time.monotonic() - t0)

        state = json.loads(urllib.request.urlopen(urllib.request.Request(base + "/changes", headers=H(info["person"])),
                                                  timeout=5).read())["state"]
        app = {}

        def watch():                                     # the web app's own wait for news
            req = urllib.request.Request(base + f"/changes?since={state}&wait=25", headers=H(info["person"]))
            t0 = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    app.update(status=r.status, took=time.monotonic() - t0)
            except urllib.error.HTTPError as e:
                app.update(status=e.code, took=time.monotonic() - t0)
            except Exception as e:
                app.update(error=repr(e), took=time.monotonic() - t0)

        t, w = threading.Thread(target=poll), threading.Thread(target=watch)
        t.start()
        w.start()
        time.sleep(1.0)                                  # both are waiting now
        p.send_signal(signal.SIGTERM)
        t.join(15)
        w.join(15)
        assert got.get("status") == 200, got
        assert got["body"]["tasks"] == [] and got["took"] < 5, got
        assert app.get("status") == 200 and app["took"] < 5, app
        assert p.wait(10) is not None                    # and the process is gone well inside its grace
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()


def test_draining_answers_a_waiting_poll_in_process():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN)
    c = TestClient(app)
    kob = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.post("/agents", headers=H(kob), json={"handle": "my-codex"})
    tasks, store = app.state.tasks, app.state.store
    out = {}
    t = threading.Thread(target=lambda: out.update(r=tasks.mine("my-codex", after=0, wait=30), at=time.monotonic()))
    t.start()
    time.sleep(0.5)
    start = time.monotonic()
    store.drain()
    t.join(5)
    assert out["r"]["tasks"] == [] and out["at"] - start < 1.0
    t0 = time.monotonic()                                # once draining, a new poll doesn't wait either
    assert tasks.mine("my-codex", after=0, wait=30)["tasks"] == [] and time.monotonic() - t0 < 1.0


def test_an_app_started_again_listens_again():
    app = create_app(data_dir=tempfile.mkdtemp(), admin_token=ADMIN)
    with TestClient(app):
        pass                                             # its lifespan ended: the store drained
    assert app.state.store.draining.is_set()
    with TestClient(app):
        assert not app.state.store.draining.is_set()
