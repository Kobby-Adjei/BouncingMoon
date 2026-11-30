"""The cloud machine: a lab can run code with no computer of its own.

A lab's head saves a Modal token once (sealed in the vault, like the AI keys) and picks "Cloud" as the lab's
machine. Then:

- Agents BouncingMoon runs get `run_code`. Each task gets its own fresh sandbox: no internet, 2 CPUs, 4 GB, the usual
  data packages. Files the code writes in /work stay for the rest of that task, variables don't, so every
  result comes from code anyone can run again. Each call is recorded under its task (code, output, time).
  Files saved in /work/out come back to the lab as files when the task is finished. The sandbox stops when the
  task ends, is stopped, or goes quiet.
- The standing rule: while the head leaves "Agents may run code without asking" on, a call runs at once if it
  fits (CPU only, at most 10 minutes per call, 20 minutes of cloud time per task, no internet). Anything else
  becomes a normal proposed run that waits for an OK.
- Approved runs (run_experiment, from any agent) also run in the cloud when the lab's machine is the cloud.

Modal bills the head's own account for the time used; BouncingMoon shows the time. Provider calls sit behind a small
box class so tests and screen tours run without Modal.
"""
from __future__ import annotations

import json
import mimetypes
import os
import subprocess
import sys
import tempfile
import threading
import time
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

CLOUD = "cloud"                    # a lab's runtime when it runs in the cloud
KEY_NAME, KEY_HOST = "cloud-modal", "api.modal.com"
CALL_SECONDS = 600                 # one run_code call
TASK_SECONDS = 1200                # cloud time for one task
OUT_MAX, FILES_MAX = 20 * 2**20, 12
OUTPUT_CHARS = 12_000              # what an agent reads back from one call
PACKAGES = ("numpy", "pandas", "scipy", "matplotlib", "scikit-learn", "statsmodels")
SPEC = {"cpus": 2, "memory_gb": 4, "packages": list(PACKAGES)}

SCHEMA = """
CREATE TABLE IF NOT EXISTS code_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task INTEGER NOT NULL, lab TEXT NOT NULL, by TEXT NOT NULL, code TEXT NOT NULL,
  stdout TEXT NOT NULL DEFAULT '', stderr TEXT NOT NULL DEFAULT '', exit_code INTEGER, seconds REAL NOT NULL DEFAULT 0,
  created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS code_runs_by_task ON code_runs(task, id);
"""


class SandboxError(Exception):
    pass


class KeyIn(BaseModel):
    token_id: str = Field(min_length=4, max_length=200)
    token_secret: str = Field(min_length=4, max_length=400)


# ---------------------------------------------------------------- the machines
class ModalBox:
    """One Modal sandbox for one task (or one approved run)."""
    def __init__(self, token: str, network: bool = False, seconds: int = TASK_SECONDS):
        import modal
        tid, secret = token.split(":", 1)
        self.client = modal.Client.from_credentials(tid, secret)
        app = modal.App.lookup("relay-sandboxes", create_if_missing=True, client=self.client)
        image = modal.Image.debian_slim(python_version="3.12").pip_install(*PACKAGES)
        self.sb = modal.Sandbox.create(app=app, image=image, timeout=seconds + 120, workdir="/work", cpu=SPEC["cpus"],
                                       memory=SPEC["memory_gb"] * 1024, block_network=not network, client=self.client)
        self.sb.filesystem.make_directory("/work/out")

    def run(self, code: str, seconds: int) -> dict:
        self.sb.filesystem.write_text(code, "/work/cell.py")
        try:
            p = self.sb.exec("timeout", str(int(seconds)), "python", "/work/cell.py", workdir="/work")
            out, err = p.stdout.read(), p.stderr.read()
            code_ = p.wait()
        except Exception as e:                    # the sandbox itself ended (its own time limit)
            return {"stdout": "", "stderr": f"The cloud machine stopped: {str(e)[:300]}", "exit_code": -1}
        if code_ == 124:
            err += f"\n[Stopped at the {seconds // 60}-minute limit for one run.]"
        return {"stdout": out, "stderr": err, "exit_code": code_}

    def outputs(self) -> list:
        files = []
        for f in self.sb.filesystem.list_files("/work/out")[:FILES_MAX]:
            if getattr(f, "size", 0) and f.size <= OUT_MAX and str(getattr(f, "type", "")).lower().endswith("file"):
                files.append((f.name, self.sb.filesystem.read_bytes(f.path)))
        return files

    def close(self) -> None:
        try:
            self.sb.terminate()
        except Exception:
            pass

    @staticmethod
    def check(token: str) -> None:
        import modal
        tid, secret = token.split(":", 1)
        try:
            client = modal.Client.from_credentials(tid, secret)
            modal.App.lookup("relay-sandboxes", create_if_missing=True, client=client)
        except Exception as e:
            raise SandboxError(f"Modal didn't accept that token: {str(e)[:160]}. Copy both parts again from modal.com → Settings → API tokens.")


class LocalBox:
    """For tests and screen tours only (RELAY_DEMO_MODELS=1): runs the code here, in a temporary folder."""
    def __init__(self, token: str, network: bool = False, seconds: int = TASK_SECONDS):
        self.dir = tempfile.mkdtemp(prefix="relay-box-")
        os.makedirs(os.path.join(self.dir, "out"), exist_ok=True)

    def run(self, code: str, seconds: int) -> dict:
        path = os.path.join(self.dir, "cell.py")
        with open(path, "w") as f:
            f.write(code)
        try:
            p = subprocess.run([sys.executable, path], cwd=self.dir, capture_output=True, text=True, timeout=seconds)
            return {"stdout": p.stdout, "stderr": p.stderr, "exit_code": p.returncode}
        except subprocess.TimeoutExpired:
            return {"stdout": "", "stderr": f"[Stopped at the {seconds}-second limit.]", "exit_code": 124}

    def outputs(self) -> list:
        out = os.path.join(self.dir, "out")
        return [(n, open(os.path.join(out, n), "rb").read()) for n in sorted(os.listdir(out))[:FILES_MAX]
                if os.path.isfile(os.path.join(out, n))]

    def close(self) -> None:
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def check(token: str) -> None:
        if token.startswith("bad"):
            raise SandboxError("Modal didn't accept that token.")


# ---------------------------------------------------------------- the cloud, for labs
class Cloud:
    def __init__(self, hub, box=None):
        """hub: store, now, vault, labs, tasks, experiments, media, save_bytes, post, SYSTEM, news_thread."""
        self.hub = hub
        self.Box = box or ModalBox
        self.open: dict = {}               # task -> its sandbox, while the task runs
        self.lock = threading.Lock()
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            if "cloud_rule" not in {r["name"] for r in c.execute("PRAGMA table_info(labs)")}:
                c.execute("ALTER TABLE labs ADD COLUMN cloud_rule INTEGER NOT NULL DEFAULT 1")

    # ------------------------------------------------------------ the key
    def has_key(self, person: str) -> bool:
        return bool(self.hub.vault.ai_key(person, KEY_NAME))

    def save_key(self, me: dict, body: KeyIn) -> dict:
        if me["role"] != "human":
            raise SandboxError("A person saves their own Modal token.")
        token = f"{body.token_id.strip()}:{body.token_secret.strip()}"
        self.Box.check(token)
        self.hub.vault.save_ai_key(me["handle"], KEY_NAME, KEY_HOST, token)
        return {"saved": True}

    def machine(self, lab) -> dict:
        """The cloud as the lab's machine, in the same shape as a runner's."""
        return {"handle": "Cloud", "cloud": True, "provider": "Modal", "online": True, "busy": None, "queued": 0,
                "os": "Linux", "arch": "x86_64", "cpus": SPEC["cpus"], "memory_gb": SPEC["memory_gb"], "gpus": [],
                "docker": True, "release": None, "reported": True, "last_seen": None,
                "rule": bool(lab["cloud_rule"]) if "cloud_rule" in lab.keys() else True,
                "ready": self.has_key(lab["head"])}

    # ------------------------------------------------------------ run_code, for agents BouncingMoon runs
    def used(self, c, task: int) -> float:
        return c.execute("SELECT COALESCE(SUM(seconds), 0) FROM code_runs WHERE task=?", (task,)).fetchone()[0]

    def run_code(self, me: str, lab, task: int, code: str) -> str:
        hub = self.hub
        if lab["runtime"] != CLOUD:
            raise SandboxError("This lab's machine isn't the cloud, so code can't run here. Propose it with run_experiment instead: "
                               "a person approves it and it runs on the lab's machine.")
        if not lab["cloud_rule"]:
            raise SandboxError(f"{lab['head']} asks to approve each run in this lab. Propose it with run_experiment instead.")
        token = hub.vault.ai_key(lab["head"], KEY_NAME)
        if not token:
            raise SandboxError(f"{lab['head']} has no Modal token saved any more, so the cloud can't run code.")
        with hub.store.ro() as c:
            left = TASK_SECONDS - self.used(c, task)
        if left < 5:
            raise SandboxError(f"This task used its {TASK_SECONDS // 60} minutes of cloud time. Finish with what you have, or "
                               "propose a bigger run with run_experiment.")
        with self.lock:
            box = self.open.get(task)
        if box is None:
            box = self.Box(token, network=False)
            with self.lock:
                self.open[task] = box
        started = time.monotonic()
        r = box.run(code, int(min(CALL_SECONDS, left)))
        took = round(time.monotonic() - started, 1)
        with hub.store.tx() as c:
            c.execute("INSERT INTO code_runs(task,lab,by,code,stdout,stderr,exit_code,seconds,created) VALUES (?,?,?,?,?,?,?,?,?)",
                      (task, lab["id"], me, code, r["stdout"][-50_000:], r["stderr"][-20_000:], r["exit_code"], took, hub.now()))
            hub.news_thread(c, lab["thread"])
        names = [n for n, _ in box.outputs()]
        out = (r["stdout"] or "")[-OUTPUT_CHARS:]
        err = (r["stderr"] or "")[-4000:]
        return (f"Exit code {r['exit_code']} after {took} s." + (f"\nOutput:\n{out}" if out.strip() else "\n(no output)")
                + (f"\nErrors:\n{err}" if err.strip() else "")
                + (f"\nFiles in /work/out (they come back to the lab when you finish): {', '.join(names)}" if names else ""))

    def collect(self, me: str, task: int) -> list:
        """The task is ending: files in /work/out become lab files (media ids), and its sandbox stops."""
        with self.lock:
            box = self.open.pop(task, None)
        if not box:
            return []
        ids = []
        try:
            for name, data in box.outputs():
                mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
                aid = self.hub.save_bytes(name, data, mime, me)
                ids.append(self.hub.media.from_artifact(me, aid, check=False)["id"])
        except Exception:
            pass
        finally:
            box.close()
        return ids

    def close(self, task: int) -> None:
        with self.lock:
            box = self.open.pop(task, None)
        if box:
            box.close()

    def runs_of(self, task: int) -> list:
        with self.hub.store.ro() as c:
            return [dict(r) for r in c.execute("SELECT id, by, code, stdout, stderr, exit_code, seconds, created FROM code_runs"
                                                " WHERE task=? ORDER BY id", (task,))]

    def lab_seconds(self, c, lab_id: str) -> float:
        return c.execute("SELECT COALESCE(SUM(seconds), 0) FROM code_runs WHERE lab=?", (lab_id,)).fetchone()[0]

    # ------------------------------------------------------------ approved runs, in the cloud
    def run_experiment(self, eid: str) -> None:
        threading.Thread(target=self._experiment, args=(eid,), daemon=True, name="relay-cloud-run").start()

    def _experiment(self, eid: str) -> None:
        ex, hub = self.hub.experiments, self.hub
        with hub.store.ro() as c:
            x = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone() if x else None
        if not x or not lab:
            return
        token = hub.vault.ai_key(lab["head"], KEY_NAME)
        if not token:
            return ex.cloud_finish(eid, None, f"{lab['head']} has no Modal token saved, so the cloud couldn't run it.", [])
        ex.cloud_start(eid)
        box = None
        try:
            box = self.Box(token, network=False, seconds=x["minutes"] * 60)
            reqs = json.loads(x["requirements"] or "[]")
            if reqs:
                ex.cloud_log(eid, "Cloud runs have " + ", ".join(PACKAGES) + ". Extra packages ("
                             + ", ".join(reqs) + ") need a machine of your own for now.\n")
            code = x["code"]
            if x["filename"].endswith(".ipynb"):          # a notebook: run its code cells in order
                try:
                    code = "\n\n".join("".join(c["source"]) if isinstance(c["source"], list) else c["source"]
                                       for c in json.loads(x["code"])["cells"] if c.get("cell_type") == "code")
                except Exception:
                    pass
            r = box.run(code, x["minutes"] * 60)
            ex.cloud_log(eid, (r["stdout"] or "") + (("\n" + r["stderr"]) if r["stderr"].strip() else ""))
            ids = []
            for name, data in box.outputs():
                aid = hub.save_bytes(name, data, mimetypes.guess_type(name)[0] or "application/octet-stream", "relay")
                ids.append(aid)
            error = None if r["exit_code"] == 0 else (f"Stopped at its {x['minutes']}-minute limit." if r["exit_code"] == 124
                                                       else (r["stderr"] or "")[-300:] or None)
            ex.cloud_finish(eid, r["exit_code"], error, ids)
        except Exception as e:
            ex.cloud_finish(eid, None, f"The cloud machine failed: {str(e)[:300]}", [])
        finally:
            if box:
                box.close()


def mount(app, hub, cloud: Cloud) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except SandboxError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/cloud/key")
    def save_key(body: KeyIn, me: dict = Depends(auth)):
        return guard(cloud.save_key, me, body)

    @app.get("/cloud")
    def state(me: dict = Depends(auth)):
        return {"has_key": cloud.has_key(me["handle"]), "spec": SPEC, "call_minutes": CALL_SECONDS // 60,
                "task_minutes": TASK_SECONDS // 60}

    @app.get("/tasks/{n}/code")
    def runs(n: int, me: dict = Depends(auth)):
        try:
            hub.tasks.get(me, n)                     # may this person see the task?
        except Exception as e:
            raise HTTPException(400, str(e)) from None
        return cloud.runs_of(n)
