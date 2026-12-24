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

import hashlib
import json
import mimetypes
import uuid
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from . import files as files_mod
from . import hfjobs, lambdacloud, modelcache, sshbox
from .autopilot import runs_code
from .remote import RemoteError

CLOUD = "cloud"                    # a lab's runtime when it runs in the cloud
KEY_NAME, KEY_HOST = "cloud-modal", "api.modal.com"
CALL_SECONDS = 600                 # one run_code call
START_TRIES, START_PAUSE = 3, 5.0     # a cloud run whose start hit a locked database tries again
TASK_SECONDS = 1200                # cloud time for one task
RERUN_SECONDS = TASK_SECONDS + 120  # the most a Run again's machine lives (Box: its seconds + 120)
OUT_MAX, FILES_MAX = 20 * 2**20, 12
STDOUT_MAX = 50_000            # characters of a code cell's output kept: its end and its METRIC lines (experiments.cut_log)


def kept_output(text: str) -> str:
    """A cell's output as the hub keeps it, counts it and pins it in a receipt: within STDOUT_MAX as it is, else cut as a
    run's log is. When its METRIC lines don't fit the cut's block, it's cut at a run log's size instead, whose block holds
    as many METRIC lines as the gate reads from a whole output, so the cut never changes a verdict."""
    from .experiments import LOG_MAX, cut_log
    from .hypotheses import cut_block
    out = cut_log(text or "", STDOUT_MAX)
    b = cut_block(out) if out is not text else None
    return cut_log(text, LOG_MAX) if b and b[1] else out
OUTPUT_CHARS = 12_000              # what an agent reads back from one call
LOG_EVERY = 1.0                    # a cloud run's live output is written to its log at most this often (seconds)
PACKAGES = ("numpy", "pandas", "scipy", "matplotlib", "seaborn", "scikit-learn", "statsmodels",
            # audio, images and video: read, cut, measure and write them (ffmpeg itself is in the image too)
            "librosa", "soundfile", "pillow", "opencv-python-headless", "imageio", "imageio-ffmpeg",
            # parquet, the format Hugging Face datasets come in: pandas reads it only through pyarrow, and code that calls
            # pd.read_parquet never imports it, so nothing could warn (Dec 22: a GPU run stopped at its parquet file)
            "pyarrow")
SYSTEM_PACKAGES = ("ffmpeg", "libsndfile1")
EXTRA_MAX = 20                     # extra pip packages a task's cloud machine may ask for
SPEC = {"cpus": 2, "memory_gb": 4, "packages": list(PACKAGES)}
GPU = "T4"                         # an approved pytorch-gpu run in the cloud, unless its notebook picked another
# the machine sizes a notebook's head picks from: physical cores (Modal's cpu=, 2 vCPUs each) and their memory in GiB
SIZES = {2: 4, 4: 16, 8: 32, 16: 64}
# the GPUs a GPU run may get, Modal's names (modal.com/docs/guide/gpu), with their memory in GB
GPUS = {"T4": 16, "L4": 24, "A10": 24, "L40S": 48, "A100-40GB": 40, "A100-80GB": 80, "H100": 80, "H200": 141, "B200": 192}
# Modal's list prices, per second, for estimates (the sheet, narrate.spend): a sandbox's CPU and memory are billed at 3x
# a Function's, and its GPU on top (modal.com/pricing, read Dec 10 2026). The exact figure is the head's Modal bill.
PRICE = {"core": 0.00003942, "gib": 0.00000667, "T4": 0.000150, "L4": 0.000206, "A10": 0.000275, "L40S": 0.000553,
         "A100-40GB": 0.000608, "A100-80GB": 0.000747, "H100": 0.001192, "H200": 0.001386, "B200": 0.002081}


def spec_of(lab=None) -> dict:
    """The cloud machine a notebook's head picked (labs.cloud_spec): its cores, memory and the GPU a GPU run gets.
    No pick, or one Modal no longer offers here: the default (2 cores, 4 GB, a T4)."""
    pick = {}
    if lab is not None and "cloud_spec" in lab.keys() and lab["cloud_spec"]:
        try:
            pick = json.loads(lab["cloud_spec"]) or {}
        except ValueError:
            pick = {}
    cores = pick.get("cores") if pick.get("cores") in SIZES else SPEC["cpus"]
    gpu = pick.get("gpu") if pick.get("gpu") in GPUS else GPU
    hf = hfjobs.FLAVORS
    hf_cpu = pick.get("hf_cpu") if pick.get("hf_cpu") in hf and not hf[pick["hf_cpu"]]["gpu"] else hfjobs.CPU_DEFAULT
    hf_gpu = pick.get("hf_gpu") if pick.get("hf_gpu") in hf and hf[pick["hf_gpu"]]["gpu"] else hfjobs.GPU_DEFAULT
    # Lambda Labs: the machine types an approved run may get, in the head's order (the next when one is sold out)
    lam = [t for t in pick.get("lambda_gpus") or [] if isinstance(t, str) and lambdacloud.TYPE_RE.match(t)][:lambdacloud.TYPES_MAX]
    # where approved runs go: Modal, the head's Hugging Face or Lambda account, or their own server over SSH (sshbox.py);
    # cells an agent runs itself are always Modal's
    provider = pick.get("provider") if pick.get("provider") in ("hf", "lambda", "ssh") else "modal"
    return {"cpus": cores, "memory_gb": SIZES[cores], "gpu": gpu, "provider": provider,
            "hf_cpu": hf_cpu, "hf_gpu": hf_gpu, "lambda_gpus": lam or list(lambdacloud.DEFAULT_TYPES),
            "modal_key": pick.get("modal_key") if isinstance(pick.get("modal_key"), str) else None}


def per_second(gpu: bool = False, spec: Optional[dict] = None) -> float:
    """Dollars a second of the cloud machine costs at list price, with the GPU when the run had one."""
    s = spec or {"cpus": SPEC["cpus"], "memory_gb": SPEC["memory_gb"], "gpu": GPU}
    if s.get("per_hour") is not None:             # a run on Lambda: its machine's price as Lambda's API gave it, GPU and all
        return s["per_hour"] / 3600
    if s.get("flavor"):                           # a run that went to Hugging Face: its machine's price, GPU and all
        return hfjobs.per_second(s["flavor"])
    return s["cpus"] * PRICE["core"] + s["memory_gb"] * PRICE["gib"] + (PRICE.get(s.get("gpu") or GPU, 0.0) if gpu else 0.0)


def options() -> dict:
    """What the sheet offers: each size and GPU with its price an hour (list price, an estimate)."""
    return {"sizes": [{"cores": k, "memory_gb": v, "per_hour": round((k * PRICE["core"] + v * PRICE["gib"]) * 3600, 2)} for k, v in SIZES.items()],
            "gpus": [{"id": g, "memory_gb": m, "per_hour": round(PRICE[g] * 3600, 2)} for g, m in GPUS.items()],
            "hf": hfjobs.options()}
LAB_MINUTES = 300                  # a lab's cloud time, all tasks and runs together, until its head changes it
DATA_DIR = "/work/data"            # the lab's files, in every run: data/<name>
# A run's manifest names its sandbox ("box") when Run again can replay it: the same test as bool(manifest.get("box")).
HAS_BOX = ("(CASE WHEN json_valid({m}) AND json_type({m}, '$.box') = 'text' AND json_extract({m}, '$.box') <> '' "
           "THEN 1 ELSE 0 END)")
STAGE_MAX, STAGE_FILE_MAX, STAGE_FILES = 200 * 2**20, 50 * 2**20, 500      # a run's own inputs go in first
MODELS_STAGE_MAX = 3 * 2**30       # models (fetch_model) one run gets in data/models/, all together

SCHEMA = """
CREATE TABLE IF NOT EXISTS code_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task INTEGER NOT NULL, lab TEXT NOT NULL, by TEXT NOT NULL, code TEXT NOT NULL,
  stdout TEXT NOT NULL DEFAULT '', stderr TEXT NOT NULL DEFAULT '', exit_code INTEGER, seconds REAL NOT NULL DEFAULT 0,
  created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS code_runs_by_task ON code_runs(task, id);
CREATE INDEX IF NOT EXISTS code_runs_by_lab ON code_runs(lab, id);
CREATE TABLE IF NOT EXISTS code_run_boxes(run INTEGER PRIMARY KEY);   -- runs Run again can replay (see HAS_BOX)
CREATE TABLE IF NOT EXISTS code_reruns(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run INTEGER NOT NULL, by TEXT NOT NULL, status TEXT NOT NULL,
  stdout TEXT NOT NULL DEFAULT '', stderr TEXT NOT NULL DEFAULT '', exit_code INTEGER, same INTEGER, seconds REAL,
  created REAL NOT NULL, finished REAL);
CREATE INDEX IF NOT EXISTS code_reruns_by_run ON code_reruns(run, id);
"""
# What a machine has installed: every package's version (as `pip freeze` lists them, for Run again to install), and a
# hash of the files pip put in for each (the sha256 lines of its RECORD, PEP 376), so Run again can tell when the same
# version came with different files: another build, a re-uploaded wheel, another platform. The files the installer
# writes itself (INSTALLER, REQUESTED, direct_url.json, RECORD) and those without a hash (bytecode) are left out.
FREEZE = """import csv, hashlib, json, re
from importlib import metadata
SKIP, OWN = {"pip", "setuptools", "wheel", "distribute"}, {"INSTALLER", "REQUESTED", "direct_url.json", "RECORD"}
seen, packages, hashes = set(), [], {}
for d in metadata.distributions():
    name = d.metadata["Name"]
    key = re.sub(r"[-_.]+", "-", name or "").lower()
    if not name or key in SKIP:
        continue
    shadowed = key in seen                     # another copy earlier on the path: imports find that one, but its files count
    seen.add(key)
    if not shadowed and d.read_text("direct_url.json") is None:
        packages.append(f"{name}=={d.version}")
    rows = sorted(f"{r[0]}:{r[1]}" for r in csv.reader((d.read_text("RECORD") or "").splitlines()) if len(r) > 1 and r[1]
                  and not (r[0].rsplit("/", 2)[-2:-1] and r[0].rsplit("/", 2)[-2].endswith(".dist-info")
                           and r[0].rsplit("/", 1)[-1] in OWN))
    if rows:
        label = f"{name}=={d.version}" + (" (shadowed)" if shadowed else "")
        while label in hashes:
            label += "+"
        hashes[label] = hashlib.sha256("\\n".join(rows).encode()).hexdigest()
print(json.dumps({"packages": sorted(packages, key=str.lower), "hashes": hashes}, sort_keys=True))
"""


def image_of(box) -> Optional[str]:
    """The exact image a new machine was made from (a stand-in machine in a test may not say)."""
    try:
        return box.image_ref() if hasattr(box, "image_ref") else None
    except Exception:
        return None


def read_frozen(stdout: str) -> tuple:
    """(packages, hashes) from what FREEZE printed; a machine that printed plain `pip freeze` lines has no hashes."""
    try:
        x = json.loads(stdout or "")
        return list(x.get("packages") or []), dict(x.get("hashes") or {})   # whole: a cut list would make Run again refuse
    except (ValueError, AttributeError):
        return [l for l in (stdout or "").splitlines() if "==" in l][:400], {}


def env_differs(first: dict, now: dict) -> list:
    """The packages whose installed files aren't the ones the first run had: changed, missing, or there only now."""
    return sorted({k for k, v in first.items() if now.get(k) != v} | (set(now) - set(first)))


class SandboxError(Exception):
    pass


class ImageGone(SandboxError):
    """The machine image a run first ran on can't be had any more (Modal keeps built images for a limited time)."""


GONE_WORDS = ("The machine image it first ran on is gone: the cloud keeps images for a limited time. It can run again on a "
              "rebuilt machine, which installs the same package versions and checks their files where the first run recorded them.")


def put_path(box, rel: str, path: str) -> None:
    """A file on the hub's disk into the box at data/<rel>: streamed when the box can, else read and put."""
    if hasattr(box, "put_file"):
        box.put_file(rel, path)
    else:
        with open(path, "rb") as f:
            box.put(rel, f.read())


def remove_path(box, rel: str) -> None:
    """data/<rel> out of the box (a model's folder, before another commit of it goes in)."""
    if hasattr(box, "remove_tree"):
        box.remove_tree(rel)


def box_said(box, text: str) -> None:
    """A word for the run's notes about how its models went in (the model cache), until the notes are written."""
    try:
        had = getattr(box, "cache_said", "") or ""
        box.cache_said = had if text in had else f"{had} {text}".strip()    # one model's word doesn't hide another's
    except AttributeError:
        pass


def said_of(box) -> str:
    """That word, once."""
    text = getattr(box, "cache_said", "") or ""
    if text:
        box.cache_said = ""
    return text


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class KeyIn(BaseModel):
    token_id: str = Field(min_length=4, max_length=200)
    token_secret: str = Field(min_length=4, max_length=400)


# ---------------------------------------------------------------- the machines
class ModalBox:
    """One Modal sandbox for one task (or one approved run).

    `hosts`: the only domains it may reach (a run that calls models reaches the hub alone: Modal's outbound domain
    allowlist). `env`: variables for the run's code only (the run's model token and the hub's proxy address)."""
    def __init__(self, token: str, network: bool = False, seconds: int = TASK_SECONDS, packages: tuple = (), gpu: Optional[str] = None,
                 env: Optional[dict] = None, hosts: Optional[list] = None, cpus: Optional[int] = None, memory_gb: Optional[int] = None,
                 image_id: Optional[str] = None, models_volume: Optional[str] = None):
        """image_id: the exact image an earlier run had (Run again), instead of building one from the recipe.
        models_volume: the notebook's model cache (modelcache.volume_name), mounted read-only; none, no cache."""
        import modal
        tid, secret = token.split(":", 1)
        self.token = token                        # only to take it out of Modal's error words (scrub)
        self.client = modal.Client.from_credentials(tid, secret)
        self.env = dict(env or {})
        app = modal.App.lookup("relay-sandboxes", create_if_missing=True, client=self.client)
        # Modal caches each image by its packages, so a run with the same extras starts as fast as the plain one
        if image_id:                              # Modal's own "no such object": any other error is just a failure
            try:
                image = modal.Image.from_id(image_id, client=self.client)
            except modal.exception.NotFoundError:
                raise ImageGone(GONE_WORDS) from None
        else:
            image = modal.Image.debian_slim(python_version="3.12").apt_install(*SYSTEM_PACKAGES).pip_install(*PACKAGES, *packages)
        self.image = image
        net = ({"block_network": False} if network else {"block_network": False, "outbound_domain_allowlist": list(hosts)}
               if hosts else {"block_network": True})
        # the account's model cache (modelcache.py), mounted read-only: the run's code can read it, never write to it.
        # Out of reach, the machine starts without it and models are copied in as before
        self.cache, self.cache_note, mounts, vol = None, "", {}, None
        try:
            if models_volume:
                vol = modal.Volume.from_name(models_volume, create_if_missing=True, client=self.client)
                vol.hydrate()
                mounts = {modelcache.MOUNT: vol.with_mount_options(read_only=True)}
        except Exception as e:
            print(f"[relay] model cache unreachable: {type(e).__name__}", flush=True)
            self.cache_note = "The model cache couldn't be reached, so the models were copied in from the hub."

        def make(volumes: dict):
            return modal.Sandbox.create(app=app, image=image, timeout=seconds + 120, workdir="/work", cpu=cpus or SPEC["cpus"],
                                        memory=(memory_gb or SPEC["memory_gb"]) * 1024, client=self.client, **net,
                                        **({"gpu": gpu} if gpu else {}), **({"volumes": volumes} if volumes else {}))
        try:                                      # an image looked up by id may only be found missing here, when it's used
            try:
                self.sb = None
                self.sb = make(mounts)
                self.sb.filesystem.make_directory("/work/out")
            except Exception as e:                # the Volume itself, gone or refused: the machine is made without it
                if not mounts or "volume" not in str(e).lower():
                    raise
                print(f"[relay] model cache not mounted: {type(e).__name__}", flush=True)
                if self.sb is not None:           # made, then failed at its mount: ended, never billed on
                    try:
                        self.sb.terminate()
                    except Exception:
                        pass
                mounts, self.cache_note = {}, "The model cache couldn't be mounted, so the models were copied in from the hub."
                self.sb = make({})
                self.sb.filesystem.make_directory("/work/out")
        except modal.exception.NotFoundError:
            if image_id:
                raise ImageGone(GONE_WORDS) from None
            raise
        if mounts:
            self.cache = modelcache.Cache(vol, self.sb, DATA_DIR)

    def tool(self, name: str, text: str) -> None:
        """A helper module beside the code (bm.py), importable from it."""
        self.sb.filesystem.write_text(text, f"/work/{name}")

    def put(self, name: str, data: bytes) -> None:
        self.sb.filesystem.make_directory(DATA_DIR)
        self.sb.filesystem.write_bytes(data, f"{DATA_DIR}/{name}")

    def put_file(self, rel: str, path: str) -> None:
        """A file on the hub's disk into data/<rel> (folders made as needed), streamed rather than read into memory."""
        self.sb.filesystem.copy_from_local(path, f"{DATA_DIR}/{rel}")

    def remove_tree(self, rel: str) -> None:
        """data/<rel> and everything in it, gone (nothing there is fine)."""
        try:
            self.sb.filesystem.remove(f"{DATA_DIR}/{rel}", recursive=True)
        except Exception as e:
            if "NotFound" not in type(e).__name__:
                raise

    @classmethod
    def attach(cls, token: str, box_id: str) -> "ModalBox":
        """The machine a run started in, from a new hub process (the old one restarted while it ran)."""
        import modal
        self = cls.__new__(cls)
        tid, secret = token.split(":", 1)
        self.token, self.env = token, {}
        self.cache, self.cache_note = None, ""    # its mount was set when it was made; nothing is staged into it again
        self.client = modal.Client.from_credentials(tid, secret)
        self.sb = modal.Sandbox.from_id(box_id, client=self.client)
        if self.sb.poll() is not None:
            raise SandboxError("Its cloud machine has already ended.")
        return self

    def box_id(self) -> str:
        return self.sb.object_id

    def image_ref(self) -> Optional[str]:
        """The exact image this machine was made from, for Run again (None if the cloud didn't say)."""
        try:
            return getattr(self, "image", None) and self.image.object_id
        except Exception:
            return None

    def start(self, code: str, seconds: int) -> None:
        """The run's code, started on its own inside the machine: what it prints and how it exits go to files there, so
        it keeps running, and keeps its output, if the hub restarts meanwhile (attach, then follow, picks it up)."""
        import shlex
        self.sb.filesystem.write_text(code, "/work/cell.py")
        job = (f"timeout {int(seconds)} python -u /work/cell.py > /work/.out 2> /work/.err; "
               "echo $? > /work/.exit.tmp; mv /work/.exit.tmp /work/.exit")
        # the last run's files go first, before it starts, so follow never reads them as this one's
        p = self.sb.exec("bash", "-c", "rm -f /work/.out /work/.err /work/.exit /work/.exit.tmp; "
                         f"setsid nohup bash -c {shlex.quote(job)} > /dev/null 2>&1 &", workdir="/work",
                         **({"env": self.env} if self.env else {}))
        p.wait()

    def follow(self, seconds: int, stop=None, out=None, sent: int = 0) -> dict:
        """What a started run prints from byte `sent` on, passed to `out` as it comes, until it exits; Stop terminates the
        machine. Returns as run does, with `sent`: the bytes of its output passed on in all."""
        stopped = threading.Event()
        def watch():
            while not stopped.is_set():
                if stop and stop():
                    stopped.set()
                    try:
                        self.sb.terminate()
                    except Exception:
                        pass
                    return
                time.sleep(2)
        done, said = [sent], []
        def give(t: str) -> None:
            done[0] += len(t.encode("utf-8"))
            said.append(t)
            if out:
                out(t)
        try:
            w = threading.Thread(target=watch, daemon=True) if stop else None
            if w:
                w.start()
            p = self.sb.exec("bash", "-c", f"tail -c +{int(sent) + 1} -F /work/.out 2>/dev/null & t=$!; "
                             "while [ ! -f /work/.exit ]; do sleep 1; done; sleep 1; kill $t", workdir="/work")
            for line in p.stdout:
                give(line)
            p.wait()
            rest = self.sb.exec("tail", "-c", f"+{done[0] + 1}", "/work/.out", workdir="/work")   # what tail hadn't sent yet
            more = rest.stdout.read()
            rest.wait()
            if more:
                give(more)
            err = self._text("/work/.err")
            code_ = int(self._text("/work/.exit").strip())
        except Exception as e:                    # the sandbox itself ended (its own time limit, or Stop)
            if stopped.is_set():
                return {"stdout": "", "stderr": "[Stopped.]", "exit_code": -15, "stopped": True, "streamed": True, "sent": done[0]}
            from .vault import scrub
            return {"stdout": "", "stderr": f"The cloud machine stopped: {scrub(str(e), self.token)[:300]}", "exit_code": -1,
                    "streamed": True, "sent": done[0]}
        finally:
            was = stopped.is_set()
            stopped.set()
        if code_ == 124:
            err += f"\n[Stopped at the {seconds // 60}-minute limit for one run.]"
        return {"stdout": "".join(said), "stderr": err, "exit_code": code_, "stopped": was, "streamed": True, "sent": done[0]}

    def _text(self, path: str) -> str:
        try:
            return self.sb.filesystem.read_text(path)
        except Exception as e:
            if "NotFound" in type(e).__name__ or "FileNotFound" in type(e).__name__:
                return ""
            raise

    def run(self, code: str, seconds: int, stop=None, out=None) -> dict:
        """With `out`, what it prints is passed on as it comes (a cell's output, live), and the run is started on its own
        in the machine, so a hub restart doesn't lose it (on_start, when set, gets the machine's id first); with `stop`,
        a press of Stop ends the process: the sandbox is terminated, and the run says it was stopped."""
        if out:
            try:
                self.start(code, seconds)
            except Exception as e:
                from .vault import scrub
                return {"stdout": "", "stderr": f"The cloud machine stopped: {scrub(str(e), self.token)[:300]}", "exit_code": -1}
            told = getattr(self, "on_start", None)
            if told:
                try:
                    told(self.box_id())
                except Exception as e:            # not recorded: it still runs, it just can't be picked up after a restart
                    print(f"[relay] cloud machine id not recorded: {type(e).__name__}", flush=True)
            return self.follow(seconds, stop, out)
        stopped = threading.Event()
        def watch():                              # Stop: checked every 2 s while it runs
            while not stopped.is_set():
                if stop and stop():
                    stopped.set()
                    try:
                        self.sb.terminate()
                    except Exception:
                        pass
                    return
                time.sleep(2)
        try:
            self.sb.filesystem.write_text(code, "/work/cell.py")    # inside: its error words are scrubbed too
            p = self.sb.exec("timeout", str(int(seconds)), "python", "-u", "/work/cell.py", workdir="/work",
                             **({"env": self.env} if self.env else {}))
            w = threading.Thread(target=watch, daemon=True) if stop else None
            if w:
                w.start()
            text = p.stdout.read()
            err = p.stderr.read()
            code_ = p.wait()
        except Exception as e:                    # the sandbox itself ended (its own time limit, or Stop)
            if stopped.is_set():
                return {"stdout": "", "stderr": "[Stopped.]", "exit_code": -15, "stopped": True, "streamed": bool(out)}
            from .vault import scrub
            return {"stdout": "", "stderr": f"The cloud machine stopped: {scrub(str(e), self.token)[:300]}", "exit_code": -1}
        finally:
            was = stopped.is_set()
            stopped.set()
        if code_ == 124:
            err += f"\n[Stopped at the {seconds // 60}-minute limit for one run.]"
        return {"stdout": text, "stderr": err, "exit_code": code_, "stopped": was, "streamed": bool(out)}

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
            from .vault import scrub
            raise SandboxError(f"Modal didn't accept that key: {scrub(str(e), token)[:160]}. Copy both parts again from "
                               "modal.com → Settings → API tokens.") from None


class LocalBox:
    """For tests and screen tours only (RELAY_DEMO_MODELS=1): runs the code here, in a temporary folder."""
    _frozen: Optional[dict] = None                # this interpreter's `pip freeze`: it never installs, so one look is enough
    _freezing = threading.Lock()
    GONE: set = set()                             # images a test says the cloud no longer has
    IMAGE = f"local-py{sys.version_info.major}.{sys.version_info.minor}"
    def __init__(self, token: str, network: bool = False, seconds: int = TASK_SECONDS, packages: tuple = (), gpu: Optional[str] = None,
                 env: Optional[dict] = None, hosts: Optional[list] = None, cpus: Optional[int] = None, memory_gb: Optional[int] = None,
                 image_id: Optional[str] = None):
        if image_id and image_id in LocalBox.GONE:
            raise ImageGone(GONE_WORDS)
        self.dir = tempfile.mkdtemp(prefix="relay-box-")
        self.packages, self.gpu, self.network = tuple(packages), gpu, network
        self.env, self.hosts = dict(env or {}), list(hosts) if hosts is not None else None
        os.makedirs(os.path.join(self.dir, "out"), exist_ok=True)

    def image_ref(self) -> str:
        return LocalBox.IMAGE

    def tool(self, name: str, text: str) -> None:
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)

    def put(self, name: str, data: bytes) -> None:
        os.makedirs(os.path.join(self.dir, "data"), exist_ok=True)
        with open(os.path.join(self.dir, "data", name), "wb") as f:
            f.write(data)

    def put_file(self, rel: str, path: str) -> None:
        import shutil
        dest = os.path.join(self.dir, "data", *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(path, dest)

    def remove_tree(self, rel: str) -> None:
        import shutil
        shutil.rmtree(os.path.join(self.dir, "data", *rel.split("/")), ignore_errors=True)

    def run(self, code: str, seconds: int, stop=None, out=None) -> dict:
        if code == FREEZE and not stop and not out:   # every new machine records its packages: here it is this interpreter,
            with LocalBox._freezing:                  # which never installs any, and reading every RECORD takes seconds
                if LocalBox._frozen is None:
                    import contextlib, io
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        exec(FREEZE, {})
                    LocalBox._frozen = {"stdout": buf.getvalue(), "stderr": "", "exit_code": 0}
                return dict(LocalBox._frozen)
        return self._run(code, seconds, stop, out)

    def _run(self, code: str, seconds: int, stop=None, out=None) -> dict:
        path = os.path.join(self.dir, "cell.py")
        if not stop and not out:
            with open(path, "w") as f:
                f.write(code)
            try:
                p = subprocess.run([sys.executable, path], cwd=self.dir, capture_output=True, text=True, timeout=seconds, env=self._env())
                return {"stdout": p.stdout, "stderr": p.stderr, "exit_code": p.returncode}
            except subprocess.TimeoutExpired:
                return {"stdout": "", "stderr": f"[Stopped at the {seconds}-second limit.]", "exit_code": 124}
        # live: started on its own (as on Modal), its output passed on as it comes, and Stop ends the process
        self.start(code, seconds)
        told = getattr(self, "on_start", None)
        if told:
            try:
                told(self.box_id())
            except Exception as e:
                print(f"[relay] box id not recorded: {type(e).__name__}", flush=True)
        return self.follow(seconds, stop, out)

    def _env(self) -> dict:
        env = {**os.environ, **self.env} if self.env else dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"                 # its lines come as they're printed
        return env

    # the run's own keeper: it holds the time limit and writes how the code exited, whoever (if anyone) is watching
    KEEPER = ("import os, subprocess, sys\n"
              "cell, secs = sys.argv[1], float(sys.argv[2]); d = os.path.dirname(cell)\n"
              "with open(os.path.join(d, '.stdout'), 'wb') as o, open(os.path.join(d, '.stderr'), 'wb') as e:\n"
              "    p = subprocess.Popen([sys.executable, cell], cwd=d, stdout=o, stderr=e)\n"
              "    try:\n        code = p.wait(timeout=secs)\n"
              "    except subprocess.TimeoutExpired:\n        p.kill(); p.wait(); code = 124\n"
              "open(os.path.join(d, '.exit.tmp'), 'w').write(str(code)); os.replace(os.path.join(d, '.exit.tmp'), os.path.join(d, '.exit'))\n")

    @classmethod
    def attach(cls, token: str, box_id: str) -> "LocalBox":
        if not os.path.isfile(os.path.join(box_id, "cell.py")) or not os.path.isfile(os.path.join(box_id, ".pid")):
            raise SandboxError("Its machine has already ended.")
        self = cls.__new__(cls)
        self.dir, self.env, self.packages, self.gpu, self.network, self.hosts = box_id, {}, (), None, False, None
        return self

    def box_id(self) -> str:
        return self.dir

    def start(self, code: str, seconds: int) -> None:
        path = os.path.join(self.dir, "cell.py")
        for name in (".stdout", ".stderr", ".exit", ".exit.tmp"):    # a box used again: none of the last run's left
            try:
                os.remove(os.path.join(self.dir, name))
            except FileNotFoundError:
                pass
        with open(path, "w") as f:
            f.write(code)
        p = subprocess.Popen([sys.executable, "-c", self.KEEPER, path, str(seconds)], cwd=self.dir, env=self._env(),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self._keeper = p
        with open(os.path.join(self.dir, ".pid"), "w") as f:
            f.write(str(p.pid))

    def _alive(self) -> bool:
        p = getattr(self, "_keeper", None)
        if p is not None:
            return p.poll() is None
        try:
            pid = int(open(os.path.join(self.dir, ".pid")).read())
            os.kill(pid, 0)
            return True
        except (OSError, ValueError):
            return False

    def _kill(self) -> None:
        try:
            os.killpg(int(open(os.path.join(self.dir, ".pid")).read()), 9)
        except (OSError, ValueError):
            pass
        p = getattr(self, "_keeper", None)
        if p is not None:
            p.wait()

    def follow(self, seconds: int, stop=None, out=None, sent: int = 0) -> dict:
        o_path, e_path, x_path = (os.path.join(self.dir, n) for n in (".stdout", ".stderr", ".exit"))
        t0, stopped, code_, gone, said = time.time(), False, None, 0, []
        def read() -> None:
            nonlocal sent
            try:
                with open(o_path, "rb") as r:
                    r.seek(sent)
                    new = r.read()
            except FileNotFoundError:
                return
            if new:
                sent += len(new)
                said.append(new.decode("utf-8", "replace"))
                if out:
                    out(said[-1])
        while True:
            done = os.path.exists(x_path)
            read()
            if done:
                code_ = int(open(x_path).read().strip() or -1)
                break
            if stop and stop():
                self._kill(); stopped, code_ = True, -15
                break
            if time.time() - t0 > seconds + 30:       # its keeper holds the limit; this is only if the keeper itself hung
                self._kill(); code_ = 124
                break
            if not self._alive():
                gone += 1
                if gone > 3:                          # the keeper died without saying how the code exited
                    code_ = -1
                    break
            time.sleep(0.3)
        err = open(e_path, encoding="utf-8", errors="replace").read() if os.path.exists(e_path) else ""
        if code_ == 124:
            err += f"\n[Stopped at the {seconds}-second limit.]"
        if stopped:
            err += "\n[Stopped.]"
        if code_ == -1 and not stopped:
            err += "\nThe cloud machine stopped."
        return {"stdout": "".join(said), "stderr": err, "exit_code": code_, "stopped": stopped, "streamed": True, "sent": sent}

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
        """hub: store, now, vault, labs, tasks, experiments, files, save_bytes, SYSTEM, lab_changed."""
        self.hub = hub
        self.Box = box or ModalBox
        self.HFBox = hfjobs.HFBox          # approved runs on a Hugging Face notebook
        self.hf_hub_url = None             # where a Job (or a Lambda machine) reaches the hub: the public address (a test sets its own)
        self.LambdaBox = lambdacloud.LambdaBox     # approved runs on a Lambda Labs notebook
        self.lambda_watch = lambdacloud.Watch(hub.store, hub.now, hub.vault)   # every Lambda machine launched, and its watchdog
        self.SSHBox = sshbox.Box                   # approved runs on the head's own server, over SSH
        self.ssh = sshbox.Servers(hub.store, hub.now, hub.vault)            # each person's server and its Check
        self.ssh_watch = sshbox.Watch(hub.store, hub.now, hub.vault)       # every run started on a server, and its watchdog
        self.ssh_watch.tmp = self.ssh.tmp
        self.ssh_queue: dict = {}                  # server -> runs waiting for it, in order (one run at a time a server)
        self.ssh_holder: dict = {}                 # server -> the run on it now, from this process
        self.ssh_cv = threading.Condition()
        self.open: dict = {}              # task -> its sandbox, while the task runs
        self.manifests: dict = {}          # task -> the exact files and packages its sandbox has (for Run again)
        self.running: set = set()          # tasks with a cell running now: one at a time a task
        self.reserved: dict = {}           # lab -> seconds held by cells running now, so two can't spend the same minutes
        self.lock = threading.Lock()
        with hub.store.tx() as c:
            first_boxes = not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='code_run_boxes'").fetchone()
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            if "cloud_limit" not in {r["name"] for r in c.execute("PRAGMA table_info(labs)")}:   # minutes of cloud time a lab may use
                c.execute(f"ALTER TABLE labs ADD COLUMN cloud_limit INTEGER NOT NULL DEFAULT {LAB_MINUTES}")
            if "cloud_rule" not in {r["name"] for r in c.execute("PRAGMA table_info(labs)")}:
                c.execute("ALTER TABLE labs ADD COLUMN cloud_rule INTEGER NOT NULL DEFAULT 1")
            if "manifest" not in {r["name"] for r in c.execute("PRAGMA table_info(code_runs)")}:
                c.execute("ALTER TABLE code_runs ADD COLUMN manifest TEXT")   # exact inputs (by content) and packages
            if "stdout_sha256" not in {r["name"] for r in c.execute("PRAGMA table_info(code_runs)")}:
                c.execute("ALTER TABLE code_runs ADD COLUMN stdout_sha256 TEXT")   # of the whole output the gates read (receipt.py)
            if "machine" not in {r["name"] for r in c.execute("PRAGMA table_info(code_reruns)")}:
                # which machine Run again had: 'same' (the first run's very image), 'rebuilt' (from the recipe, the same
                # package versions), 'gone' (the first image is gone, so it didn't run: the person can choose rebuilt)
                c.execute("ALTER TABLE code_reruns ADD COLUMN machine TEXT")
                c.execute("UPDATE code_reruns SET machine='rebuilt'")   # before this, every Run again built its machine anew
            # The runs Run again can replay, kept apart from code_runs: a run's manifest lists every file and package its
            # sandbox held (tens of KB each), and the notebook needs only this one fact for every run on every read
            # (notebook.py). Triggers keep it right whoever writes a run; filled once from the manifests when first made.
            if first_boxes:
                c.execute(f"INSERT OR IGNORE INTO code_run_boxes(run) SELECT id FROM code_runs WHERE {HAS_BOX.format(m='manifest')}")
            c.execute(f"CREATE TRIGGER IF NOT EXISTS code_run_boxes_insert AFTER INSERT ON code_runs WHEN {HAS_BOX.format(m='NEW.manifest')} "
                      "BEGIN INSERT OR IGNORE INTO code_run_boxes(run) VALUES (NEW.id); END")
            c.execute("CREATE TRIGGER IF NOT EXISTS code_run_boxes_update AFTER UPDATE OF manifest ON code_runs BEGIN "
                      f"DELETE FROM code_run_boxes WHERE run = NEW.id AND NOT {HAS_BOX.format(m='NEW.manifest')}; "
                      f"INSERT OR IGNORE INTO code_run_boxes(run) SELECT NEW.id WHERE {HAS_BOX.format(m='NEW.manifest')}; END")
            c.execute("CREATE TRIGGER IF NOT EXISTS code_run_boxes_delete AFTER DELETE ON code_runs "
                      "BEGIN DELETE FROM code_run_boxes WHERE run = OLD.id; END")

    def cache_of(self, lab_id: str) -> dict:
        """The notebook's model cache, for a Modal machine (others take no such argument, and copy as before)."""
        ok = isinstance(self.Box, type) and issubclass(self.Box, ModalBox)
        return {"models_volume": modelcache.volume_name(lab_id)} if ok else {}

    # ------------------------------------------------------------ the key
    def has_key(self, person: str) -> bool:
        return bool(self.token(person))

    def token(self, person: str, lab=None) -> Optional[str]:
        """The person's own Modal token, else the hub's (RELAY_MODAL_TOKEN, "id:secret"): an owner who sets it pays
        for every lab's cloud time, so nobody they invite needs a Modal account to run a pandas script. A notebook whose
        head picked one of their Modal keys runs on that one; if it was removed, on none (never another account)."""
        pick = spec_of(lab)["modal_key"] if lab is not None else None
        if pick:
            return self.hub.vault.held_for(person, KEY_NAME, pick)[0]
        return self.hub.vault.ai_key(person, KEY_NAME) or (os.environ.get("RELAY_MODAL_TOKEN") or "").strip() or None

    def key_names(self, person: str) -> list:
        """The names of the person's Modal keys, in their order (a notebook may be set to one)."""
        return [x["key"] for x in self.hub.vault.pool(person, KEY_NAME)]

    def hf_token(self, person: str) -> Optional[str]:
        """The person's own Hugging Face token: Jobs bill their account. The hub never pays for these."""
        return self.hub.vault.ai_key(person, hfjobs.KEY_NAME) or None

    def lambda_token(self, person: str) -> tuple:
        """(the person's first Lambda key, its name in Keys), or (None, None): Lambda bills their account, never the hub's."""
        pool = self.hub.vault.pool(person, lambdacloud.KEY_NAME)
        if not pool:
            return None, None
        return self.hub.vault.held_named(person, pool[0]["key"])[0], pool[0]["key"]

    def can_run(self, person: str, provider: str = "modal") -> bool:
        if provider == "lambda":
            return bool(self.lambda_token(person)[0])
        if provider == "ssh":                     # their server is added, its key let in, and a Check found it ready
            return self.ssh.ready(person)
        return bool(self.hf_token(person) if provider == "hf" else self.token(person))

    def runs_ready(self, lab, models: bool = False) -> bool:
        """The notebook's cloud can take an approved run: Hugging Face's token, Lambda's key, or Modal's (a run that
        calls models is always Modal's)."""
        if spec_of(lab)["provider"] in ("hf", "lambda", "ssh") and not models:
            return self.can_run(lab["head"], spec_of(lab)["provider"])
        return bool(self.token(lab["head"], lab)) if spec_of(lab)["modal_key"] else self.can_run(lab["head"], "modal")

    def own_token(self, person: str) -> Optional[str]:
        """The person's own Modal token only: the cloud a member offers a notebook bills that member, never the hub."""
        return self.hub.vault.ai_key(person, KEY_NAME) or None

    def save_key(self, me: dict, body: KeyIn) -> dict:
        if me["role"] != "human":
            raise SandboxError("A person adds their own Modal key.")
        token = f"{body.token_id.strip()}:{body.token_secret.strip()}"
        from .vault import scrub
        try:
            self.Box.check(token)
        except SandboxError as e:
            raise SandboxError(scrub(str(e), token)) from None
        except Exception as e:                    # Modal's own error, caught here: its words may echo a part of the key
            raise SandboxError(f"Couldn't check the key with Modal ({type(e).__name__}). Try again in a moment.") from None
        from .vault import VaultError
        try:
            self.hub.vault.save_ai_key(me["handle"], KEY_NAME, KEY_HOST, token)
        except VaultError as e:                   # this token is already one of theirs, further down: said, not a crash
            raise SandboxError(str(e)) from None
        return {"saved": True}

    def machine(self, lab) -> dict:
        """The cloud as the lab's machine, in the same shape as a runner's."""
        s = spec_of(lab)
        hf, lam, own = s["provider"] == "hf", s["provider"] == "lambda", s["provider"] == "ssh"
        return {"handle": "Cloud", "cloud": True, "provider": "Hugging Face" if hf else "Lambda Labs" if lam else "Your server" if own else "Modal",
                "online": True, "busy": None, "queued": 0, "os": "Linux", "arch": "x86_64",
                "cpus": hfjobs.FLAVORS[s["hf_cpu"]]["cpus"] if hf else None if lam or own else s["cpus"],
                "memory_gb": hfjobs.FLAVORS[s["hf_cpu"]]["memory_gb"] if hf else None if lam or own else s["memory_gb"], "gpus": [],
                "gpu": hfjobs.FLAVORS[s["hf_gpu"]]["gpu"] if hf else lambdacloud.label_of(s["lambda_gpus"][0]) if lam
                else self.ssh.gpu(lab["head"]) if own else s["gpu"], "spec": s,
                "docker": True, "release": None, "reported": True, "last_seen": None,
                "rule": runs_code(lab),
                "ready": self.can_run(lab["head"], s["provider"]), **self.outside(lab)}

    def outside(self, lab) -> dict:
        """The head's own server, run without Docker: what every run there can do, said before its OK (the app's run
        line, the approval) and in its log. {} anywhere else."""
        if spec_of(lab)["provider"] != "ssh":
            return {}
        srv = self.ssh.server(lab["head"])
        return {"direct": True, "outside": sshbox.outside_words(srv["user"])} if srv and srv.get("direct") else {}

    # ------------------------------------------------------------ the lab's files, in every run
    def stage(self, box, lab, extra: tuple = (), code: str = "", state: Optional[dict] = None, who: Optional[str] = None) -> list:
        """Copy the lab's files (the latest version of each) and any run inputs into the box, under data/, and the models
        the code names under data/models/<repo>/ (stage_models; `state` keeps what this box holds of them). Returns what
        went in: [{media, name, sha256}]. Big files and anything past the caps stay out. `who`: whose run it is; the lab's files
        are listed as they see them, so a blind step's hidden files stay out (the head when not given)."""
        hub, names, total, staged = self.hub, [], 0, []
        try:
            files = hub.labs.files(who or lab["head"], lab["id"])["files"]
        except Exception:
            files = []
        dc = getattr(hub, "datachecks", None)
        weights = set()
        if dc:
            with hub.store.ro() as c:
                weights = dc.model_file_ids(c, lab["id"])
        # the files a run names as its inputs come first, so the caps never squeeze out what the code asked for; then
        # the rest of the lab's files, newest first
        named = {f["id"]: f["name"] for f in files}
        want, seen = [], set()
        for mid in extra:
            if mid in seen:
                continue
            seen.add(mid)
            if mid in named:
                want.append((mid, named[mid]))
                continue
            try:
                m = hub.files.get(mid)
            except Exception:
                continue
            if not m["revoked"]:                           # a file its sharer removed stays out
                want.append((mid, m["name"] or mid))
        want += [(f["id"], f["name"]) for f in files if f["id"] not in weights and f["id"] not in seen]  # a model's files go in its own folder
        left = list(want[STAGE_FILES:])               # (id, name) of each file that stays out
        for mid, name in want[:STAGE_FILES]:
            try:
                row = hub.files.row(mid)
                if row["revoked"]:                         # removed since it was listed
                    continue
                size = hub.files.blobs.size(row["artifact"]) if row["artifact"] else None
                if size is None:                       # a file kept on Hugging Face: its size from its pointer
                    size = (hub.files.pointer(row["artifact"]) or {}).get("size")
                big = size is not None and (size > STAGE_FILE_MAX or total + size > STAGE_MAX)
                try:
                    path = None if big else hub.files.blob(row["artifact"])   # never fetched from R2 only to be left out
                except files_mod.StoreDown:            # R2 didn't answer: said among the files left out, not dropped
                    left.append((mid, row["name"] or mid))
                    continue
            except Exception:
                left.append((mid, name))                         # couldn't be read: named among those left out, never dropped silently
                continue
            if size is None or size > STAGE_FILE_MAX or total + size > STAGE_MAX:
                left.append((mid, name))
                continue
            safe = os.path.basename(str(name)).replace("/", "_")
            if not safe.strip(".") or safe == "models":     # never ".", ".." or the models' folder: those aren't a file's name
                safe = mid
            if safe in names:                              # two files, one name: keep both, the second under its id
                safe = f"{mid}-{safe}"
            try:
                if path:
                    with open(path, "rb") as f:
                        data = f.read()
                else:                                      # a file kept on Hugging Face: fetched and checked first
                    with hub.files.local(row["artifact"], STAGE_FILE_MAX) as there:
                        with open(there, "rb") as f:
                            data = f.read()
            except Exception:
                left.append((mid, name))
                continue
            box.put(safe, data)
            total += len(data)
            names.append(safe)
            staged.append({"media": mid, "name": safe, "sha256": hashlib.sha256(data).hexdigest()})
        state = state if state is not None else {}
        out = staged + self.stage_models(box, lab, code, state, 0)
        # said in the run's notes, so nobody wonders why a file is missing. A model's own file named as an input isn't
        # missing when its model went into data/models/ (Dec 22: "Left out" beside the weights the run then loaded), and
        # when the model didn't go in, the note says how it does: the code names the model, it isn't an input
        held = state.get("models") or {}
        of_model = {}
        if weights and any(mid in weights for mid, _ in left):
            with hub.store.ro() as c:
                for repo, mdl in dc.models(c, lab["id"]).items():
                    for f in mdl["files"]:
                        of_model[f[0]] = repo
        from .datasources import model_folder
        in_models = {mid for mid, _ in left if mid in of_model and (held.get(model_folder(of_model[mid])) or {}).get("complete")}
        not_named = sorted({of_model[mid] for mid, _ in left if mid in of_model and mid not in in_models})
        left = [n for mid, n in left if mid not in of_model]
        state["left"] = ((f"Left out of data/ ({len(left)} file{'s' if len(left) != 1 else ''}, over {STAGE_FILES} files, "
                          f"{STAGE_MAX // 2**20} MB in all or {STAGE_FILE_MAX // 2**20} MB each): "
                          + ", ".join(str(n) for n in left[:8]) + (f" and {len(left) - 8} more" if len(left) > 8 else "") + ".")
                         if left else "") + (("\n" if left else "") + "Not copied: " + "; ".join(
                             f"{repo}'s files go only into data/models/{model_folder(repo)}/, and only when the code names the "
                             f"model ('{model_folder(repo)}' or '{repo}'). Naming its files as inputs doesn't bring them"
                             for repo in not_named) + "." if not_named else "")
        return out

    def stage_models(self, box, lab, code: str, state: dict, cell: int) -> list:
        """The lab's models (fetch_model) that the code names, by their folder (laion--clap-htsat-unfused) or their id
        (laion/clap-htsat-unfused), copied into data/models/<folder>/ with their own file tree, streamed from disk. Only
        models the code names, so a run that uses none doesn't wait for gigabytes.

        `state` is what this box holds (its manifest): each model's commit, bytes and whether all of it went in, and the
        bytes of every model in it together, held to MODELS_STAGE_MAX for the box's whole life. A model the box has at an
        older commit, or only part of, is cleared and copied in again. `cell`: how many cells the box ran before this
        one, kept with each file and each clearing, so Run again does the same at the same point. Returns the files
        that went in; state["short"] names the models that didn't, or not all of them."""
        from .datasources import code_names_model, model_folder, safe_path
        dc = getattr(self.hub, "datachecks", None)
        state["short"] = []
        if not dc or not code or not lab:
            return []
        with self.hub.store.ro() as c:
            models = dc.models(c, lab["id"])
        held = state.setdefault("models", {})
        out = []
        for repo, mdl in models.items():
            folder = model_folder(repo)
            if not code_names_model(code, repo):
                continue
            have = held.get(folder)
            if have and have["commit"] == mdl["commit"] and have["complete"]:
                continue
            size = sum(p[3] for p in mdl["files"])
            used = state.get("model_bytes", 0) - (have["bytes"] if have else 0)
            if used + size > MODELS_STAGE_MAX:
                state["short"].append(f"{folder} (over the {MODELS_STAGE_MAX // 2 ** 30} GB of models one machine gets)")
                continue
            if have:                                  # another commit, or part of it: cleared first, so nothing old is left
                remove_path(box, f"models/{folder}")
                state.setdefault("removed", []).append({"name": f"models/{folder}", "cell": cell})
                state["model_bytes"] = used
                held.pop(folder, None)
            copied, complete, down, wanted = 0, True, False, []
            for mid, path, artifact, fsize, sha in mdl["files"]:
                if not safe_path(path) or not sha:
                    complete = False
                    continue
                wanted.append((mid, f"models/{folder}/{path}", artifact, fsize, sha))
            # from the account's model cache when the machine has it (each file uploaded once, ever); else, and for any
            # file it can't give, as before: weights kept on Hugging Face streamed, checked, then put in
            errors, said = modelcache.bring(box, self.hub.files, [(rel, a, sha) for _, rel, a, _, sha in wanted], put_path,
                                            remove_path, log=lambda t: print(t, flush=True))
            if said:
                box_said(box, said)
            for mid, rel, artifact, fsize, sha in wanted:
                e = errors.get(rel)
                if e is not None:
                    down = down or bool(getattr(e, "down", False))
                    print(f"[relay] couldn't copy {rel} into a cloud machine: {type(e).__name__}: {str(e)[:160]}", flush=True)
                    complete = False
                    continue
                out.append({"media": mid, "name": rel, "sha256": sha, "model": True, "commit": mdl["commit"], "cell": cell})
                copied += fsize
            held[folder] = {"commit": mdl["commit"], "bytes": copied, "complete": complete}
            state["model_bytes"] = used + copied
            if not complete:
                state["short"].append(f"{folder} (" + ("Hugging Face didn't answer" if down else "not all its files")
                                      + ": the next cell that names it tries again)")
        return out

    def staged_note(self, staged: list, short=(), left: str = "", said: str = "") -> str:
        names = [x["name"] if isinstance(x, dict) else x for x in staged if not (isinstance(x, dict) and x.get("model"))]
        models = sorted({x["name"].split("/")[1] for x in staged if isinstance(x, dict) and x.get("model")})
        return ((f"The lab's files are in data/: {', '.join(names[:12])}" + (f" and {len(names) - 12} more" if len(names) > 12 else "")
                 + ". Read them from there (e.g. pandas.read_csv('data/<name>')).\n") if names else "") + (
                f"Models in data/models/: {', '.join(models)} (e.g. from_pretrained('data/models/{models[0]}')).\n" if models else "") + (
                f"Not in data/models/: {'; '.join(short)}.\n" if short else "") + (left + "\n" if left else "") + (said + "\n" if said else "")

    # ------------------------------------------------------------ run_code, for agents BouncingMoon runs
    def used(self, c, task: int) -> float:
        return c.execute("SELECT COALESCE(SUM(seconds), 0) FROM code_runs WHERE task=?", (task,)).fetchone()[0]

    def task_open(self, c, me: str, task: int, lab_id: str, ended_ok: bool = False) -> bool:
        """The task is still the caller's, open (or, with ended_ok, ended by its owner rather than taken back), in a lab
        the caller is still in."""
        t = c.execute("SELECT owner, status, lab FROM lab_tasks WHERE id=?", (task,)).fetchone()
        ok = ("waiting", "working") + (("done", "stuck") if ended_ok else ())
        if not t or t["owner"] != me or t["status"] not in ok or t["lab"] != lab_id:
            return False
        return bool(c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab_id, me)).fetchone()
                    or c.execute("SELECT 1 FROM labs WHERE id=? AND head=?", (lab_id, me)).fetchone())

    def sweep(self) -> None:
        """Stop every sandbox whose task is no longer open (finished, dropped, stuck, taken back): nothing runs on for it."""
        with self.lock:
            tasks = [t for t in self.open if t not in self.running]
        if not tasks:
            return
        with self.hub.store.ro() as c:
            gone = [t for t in tasks if not c.execute("SELECT 1 FROM lab_tasks WHERE id=? AND status IN ('waiting','working')", (t,)).fetchone()]
        for t in gone:
            self.close(t)

    def run_code(self, me: str, lab, task: int, code: str, packages: tuple = (), builds_on=None) -> str:
        """One cell, one at a time a task; its minutes held while it runs; kept only if the task is still the caller's when
        it ends. `packages`: extra pip packages, for the task's first cell (its machine is built with them). `builds_on`:
        runs the agent says this one builds on, checked before it runs (lineage.py)."""
        from .experiments import PACKAGE_RE
        packages = tuple(" ".join(str(x).split()) for x in (packages or ()) if str(x).strip())
        bad = [x for x in packages if not PACKAGE_RE.match(x) or x.startswith("-")]
        if bad:
            raise SandboxError(f"Not a package name: {bad[0][:60]}. List packages like transformers or torchaudio==2.5.1.")
        if len(packages) > EXTRA_MAX:
            raise SandboxError(f"At most {EXTRA_MAX} extra packages.")
        from . import lineage
        with self.hub.store.ro() as c:                # a run it names must be one of this lab's that it can see, before it runs
            try:
                named = lineage.named(c, self.hub.labs, lab, me, builds_on)
            except lineage.LineageError as e:
                raise SandboxError(str(e)) from None
        with self.lock:
            if task in self.running:
                raise SandboxError("A cell is already running for this task. Wait for it to finish, then run the next.")
            self.running.add(task)
        try:
            return self._run_code(me, lab, task, code, packages, named)
        except SandboxError:
            raise
        except Exception as e:                         # Modal's own words (a file it couldn't copy or clear, say) lose the key
            from .vault import scrub
            try:
                token = self.token(lab["head"], lab)
            except Exception:
                token = None
            raise RuntimeError(scrub(str(e), token)[:500]) from None
        finally:
            with self.lock:
                self.running.discard(task)

    def _run_code(self, me: str, lab, task: int, code: str, packages: tuple = (), named: tuple = ()) -> str:
        hub = self.hub
        self.sweep()
        from .labs import has_cloud
        if not has_cloud(lab):
            raise SandboxError("The cloud isn't one of this lab's machines, so code can't run here. Propose it with run_experiment instead: "
                               "a person approves it and it runs on the lab's machine.")
        if "paused" in lab.keys() and lab["paused"]:
            raise SandboxError(f"{lab['head']} stopped everything in this notebook: nothing new runs. Stop here; you're woken when they say Go.")
        if not runs_code(lab):
            raise SandboxError(f"{lab['head']} asks to approve each run in this lab. Propose it with run_experiment instead.")
        token = self.token(lab["head"], lab)
        if not token and spec_of(lab)["provider"] in ("hf", "lambda", "ssh"):
            raise SandboxError(f"This notebook's cloud is {({'hf': 'Hugging Face', 'lambda': 'Lambda Labs'}).get(spec_of(lab)['provider'], 'its head’s own server')}, "
                               "which runs approved runs only. Propose it with run_experiment instead.")
        if not token:
            raise SandboxError(f"{lab['head']} has no Modal key in Keys any more, so the cloud can't run code.")
        with hub.store.ro() as c:
            if not self.task_open(c, me, task, lab["id"]):
                raise SandboxError(f"Task {task} isn't an open task of yours in this lab.")
            from .loop import halted
            why = halted(c, lab["id"], task)          # read now: Stop everything may have come since the lab was read
            if why:
                raise SandboxError(why)
            from .tasks import handed_off             # a coordinating task doesn't run the job it handed to another member
            why = handed_off(c, task, me)
            if why:
                raise SandboxError(why)
            left = TASK_SECONDS - self.used(c, task)
            lab_left = self.lab_left(c, lab)
            nights = getattr(hub, "nights", None)
            night_left = nights.cloud_left(c, lab["id"]) if nights else None
            night_cap = nights.run_cap(c, lab["id"]) if nights else None
        if night_left is not None:                   # an overnight run's lease: its cloud minutes bound every call too
            if night_left < 5:
                raise SandboxError("Tonight's overnight run used its cloud minutes. Finish with what you have.")
            lab_left = min(lab_left, night_left)
        if lab_left < 5:
            raise SandboxError(f"The lab used its {lab['cloud_limit']} minutes of cloud time. Its head can raise the limit.")
        left = min(left, lab_left)
        if left < 5:
            raise SandboxError(f"This task used its {TASK_SECONDS // 60} minutes of cloud time. Finish with what you have, or "
                               "propose a bigger run with run_experiment.")
        secs = int(min(CALL_SECONDS, left, night_cap if night_cap is not None else CALL_SECONDS))
        with self.lock:                              # hold this cell's minutes: cells running at once can't spend the same ones
            held = self.reserved.get(lab["id"], 0)
            secs = int(min(secs, lab_left - held))
            if secs < 5:
                raise SandboxError("Other cells in this lab are using the cloud minutes it has left. Try again when they finish.")
            self.reserved[lab["id"]] = held + secs
        with self.lock:
            box = self.open.get(task)
        staged = None
        late = bool(box is not None and packages and tuple(packages) != tuple((self.manifests.get(task) or {}).get("asked") or ()))
        try:
            if box is None:
                fresh = None
                try:
                    size = spec_of(lab)
                    fresh = self.Box(token, network=False, packages=packages, cpus=size["cpus"], memory_gb=size["memory_gb"],
                                     **self.cache_of(lab["id"]))
                    state: dict = {}
                    staged = self.stage(fresh, lab, code=code, state=state, who=me)
                    frozen = fresh.run(FREEZE, 120)
                except Exception as e:                 # the machine couldn't be built (a package that won't install, say)
                    if fresh is not None:
                        try:
                            fresh.close()
                        except Exception:
                            pass
                    from .vault import scrub
                    print(f"[relay] cloud machine for task {task} failed to start: {scrub(str(e), token)}", flush=True)
                    raise SandboxError("The cloud machine couldn't be set up" + (f" with {', '.join(packages)}" if packages else "")
                                       + ". Check the package names and versions, or try again in a minute.") from None
                box = fresh
                with self.lock:
                    self.open[task] = box
                    self.manifests[task] = {**state, "box": uuid.uuid4().hex[:12], "files": staged, "asked": list(packages), "spec": size,   # which sandbox: Run again replays only its cells
                                            "packages": read_frozen(frozen.get("stdout") or "")[0],
                                            "hashes": read_frozen(frozen.get("stdout") or "")[1],
                                            "image": image_of(fresh),
                                            "cells": 0}
            else:                                    # a later cell that names a model the box lacks (or has at another commit, or in part)
                with self.lock:
                    m = self.manifests.setdefault(task, {})
                more = self.stage_models(box, lab, code, m, m.get("cells", 0))
                if more or m.get("short"):
                    m["files"] = list(m.get("files") or []) + more
                    staged = more
            short = list((self.manifests.get(task) or {}).get("short") or [])
            from .loop import halted
            with hub.store.ro() as c:                # Stop everything while the machine was built: it closes, nothing runs
                why = halted(c, lab["id"], task)
            if why:
                self.close(task)
                raise SandboxError(why)
            started = time.monotonic()
            r = box.run(code, secs)
            took = round(time.monotonic() - started, 1)
            with self.lock:                          # cells this box has run: where Run again puts each model's files
                m = self.manifests.get(task)
                if m is not None:
                    m["cells"] = m.get("cells", 0) + 1
        finally:
            with self.lock:
                self.reserved[lab["id"]] = max(0, self.reserved.get(lab["id"], 0) - secs)
        with hub.store.tx() as c:
            if not self.task_open(c, me, task, lab["id"], ended_ok=True):   # taken back, or its owner left, while it ran: nothing kept
                kept = False
            else:
                kept = True
        if not kept:
            self.close(task)
            raise SandboxError(f"Task {task} was taken back (or you left the lab) while the cell ran, so its result wasn't kept.")
        out = kept_output(r["stdout"] or "")       # its end, and every METRIC line of the part cut (as a run's log is)
        with hub.store.tx() as c:                     # what's stored is what the gate counts and the receipt pins: one text
            cur = c.execute("INSERT INTO code_runs(task,lab,by,code,stdout,stderr,exit_code,seconds,created,manifest,stdout_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (task, lab["id"], me, code, out, r["stderr"][-20_000:], r["exit_code"], took, hub.now(),
                             json.dumps(self.manifests.get(task) or {}), hashlib.sha256(out.encode()).hexdigest()))
            prov = getattr(hub, "provenance", None)
            ev = prov.record(c, lab["id"], task, me, "run", f"code_run:{cur.lastrowid}", (r["stdout"] or "") + "\n" + (r["stderr"] or ""),
                             title=f"Code run {cur.lastrowid}") if prov else None
            from . import lineage                    # what it built on: named, or another's run this task opened first
            lineage.record(c, lab, task, me, f"code_run:{cur.lastrowid}", list(named), hub.now())
            hy = getattr(hub, "hypotheses", None)
            if hy and r["exit_code"] == 0:
                hy.record_metrics(c, lab["id"], task, f"code_run:{cur.lastrowid}", out)
            drafted = None
            ideas = getattr(hub, "ideas", None)
            t_hy = c.execute("SELECT hypothesis FROM lab_tasks WHERE id=?", (task,)).fetchone()
            if ideas and r["exit_code"] == 0 and "METRIC" in (r["stdout"] or "") and not (t_hy and t_hy["hypothesis"]):
                drafted = ideas.for_run(c, me, c.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone(),
                                        f"code_run:{cur.lastrowid}", code, output=out)
            hub.lab_changed(c, lab["thread"])
        try:
            names = [n for n, _ in box.outputs()]
        except Exception:                            # the run is kept either way: a listing that fails doesn't undo it
            names = []
        out = (r["stdout"] or "")[-OUTPUT_CHARS:]
        err = (r["stderr"] or "")[-4000:]
        return ((f"Packages apply to a task's first cell, when its machine is built; this one already runs without {', '.join(packages)}.\n" if late else "")
                + (self.staged_note(staged or [], short, (self.manifests.get(task) or {}).get("left", "") if staged is not None else "",
                                    said_of(box)) if staged or short else "")
                + (f"Evidence {ev} (this run's output, to cite in claims of kind run).\n" if ev else "")
                + f"Run code_run:{cur.lastrowid} (a checker opens it by that id). Exit code {r['exit_code']} after {took} s."
                + (f"\nOutput:\n{out}" if out.strip() else "\n(no output)")
                + (f"\nErrors:\n{err}" if err.strip() else "")
                + (f"\nFiles in /work/out (they come back to the lab when you finish): {', '.join(names)}" if names else "")
                + ("\nThis run printed METRIC lines but tests no idea, so it's a pilot: its numbers count toward nothing. The hub "
                   "drafted an idea with a test from it for the person to lock; once it's locked, run it again for the numbers to count."
                   if drafted else ""))

    def collect(self, me: str, task: int, keep: bool = False) -> list:
        """Files in /work/out become lab files (file ids, m_…). The task is ending: its sandbox stops, unless `keep` (a finish
        that might still be refused: the files stay there for the next try, and close() stops it once it's done)."""
        with self.lock:
            box = self.open.get(task) if keep else self.open.pop(task, None)
            if not keep:
                self.manifests.pop(task, None)
        if not box:
            return []
        ids = []
        try:
            for name, data in box.outputs():
                mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
                aid = self.hub.save_bytes(name, data, mime, me)
                ids.append(self.hub.files.from_artifact(me, aid, check=False)["id"])
        except Exception as e:
            from .vault import scrub
            print(f"[relay] couldn't gather task {task}'s files: {scrub(str(e), getattr(box, 'token', None))}", flush=True)
        finally:
            if not keep:
                box.close()
        dc = getattr(self.hub, "datachecks", None)
        if dc and ids:                                 # made by this task's code, from the data files its cells read
            try:
                # what its cells read is worked out before the write, not inside it: in a lab with hundreds of files and
                # dozens of cells it takes a while, and the database's write lock is everyone's (Dec 12: held 205 s here).
                # The last cell's files are every cell's: a cell's run_files takes in the task's earlier cells too.
                with self.hub.store.ro() as c:
                    t = c.execute("SELECT lab FROM lab_tasks WHERE id=?", (task,)).fetchone()
                    last = c.execute("SELECT MAX(id) n FROM code_runs WHERE task=?", (task,)).fetchone()["n"]
                    read = dc.run_files(c, t["lab"], f"code_run:{last}") if t and last else None
                    recs = dc.sources_of(c, t["lab"], read) if read is not None else None   # the same for every file: once, here
                if read is not None:
                    with self.hub.store.tx() as c:      # (Dec 12: worked out per file inside the write, it held it 165 s)
                        for mid in ids:
                            dc.made(c, t["lab"], mid, me, f"code_run:{last}", read, recs=recs)
            except Exception as e:
                print(f"[relay] couldn't record where task {task}'s files came from: {e}", flush=True)
        return ids

    def close(self, task: int) -> None:
        with self.lock:
            box = self.open.pop(task, None)
            self.manifests.pop(task, None)
        if box:
            box.close()

    def runs_of(self, task: int) -> list:
        with self.hub.store.ro() as c:
            out = []
            for r in c.execute("SELECT id, by, code, stdout, stderr, exit_code, seconds, created, manifest FROM code_runs"
                               " WHERE task=? ORDER BY id", (task,)):
                x = dict(r)
                m = json.loads(x.pop("manifest") or "{}")
                x["inputs"] = m.get("files") or []
                x["packages"] = len(m.get("packages") or [])
                last = c.execute("SELECT * FROM code_reruns WHERE run=? ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
                x["rerun"] = {k: last[k] for k in ("id", "status", "same", "exit_code", "stdout", "stderr", "seconds", "by", "machine")} if last else None
                out.append(x)
            return out

    # ------------------------------------------------------------ Run again: the same code, the same files, the same packages
    def rerun(self, me: dict, run_id: int, rebuild: bool = False) -> dict:
        """A person in the lab runs a recorded run again exactly as it was: every earlier call of its task replayed in
        order (files written in /work carry over), the very file versions it read (by content, even if the lab has
        newer ones), and the package versions it had. Then whether the output came out the same."""
        hub = self.hub
        with hub.store.tx() as c:
            r = c.execute("SELECT * FROM code_runs WHERE id=?", (run_id,)).fetchone()
            if not r:
                raise SandboxError(f"No run {run_id}.")
            lab = hub.labs.find(c, me["handle"], r["lab"])
            if me["handle"] != lab["head"]:              # it runs on the head's Modal account: the head decides
                raise SandboxError(f"Only the lab's head ({lab['head']}) can run it again: it uses their cloud account.")
            m = json.loads(r["manifest"] or "{}")
            if not m.get("box"):
                raise SandboxError("This run was recorded before BouncingMoon kept what each run used, so it can't be run again exactly.")
            if c.execute("SELECT 1 FROM code_reruns WHERE run=? AND status='running'", (run_id,)).fetchone():
                raise SandboxError("It's already running again.")
            if "paused" in lab.keys() and lab["paused"]:
                raise SandboxError("Everything is stopped in this notebook: nothing new runs. Resume it first.")
            if self.lab_left(c, lab) < 5:
                raise SandboxError(f"The lab used its {lab['cloud_limit']} minutes of cloud time. Its head can raise the limit.")
            cells = [(x["code"], x["exit_code"]) for x in c.execute("SELECT code, exit_code, manifest FROM code_runs WHERE task=? AND id<=?"
                                                                    " ORDER BY id", (r["task"], run_id))
                     if json.loads(x["manifest"] or "{}").get("box") == m["box"]]          # only what ran in the same sandbox
            rid = c.execute("INSERT INTO code_reruns(run,by,status,created) VALUES (?,?,?,?)", (run_id, me["handle"], "running", hub.now())).lastrowid
        token = self.token(lab["head"], lab)
        if not token:
            with hub.store.tx() as c:
                c.execute("UPDATE code_reruns SET status='failed', stderr=?, seconds=0, finished=? WHERE id=?",
                          ("No Modal key in Keys.", hub.now(), rid))     # it never ran: no cloud time
            raise SandboxError(f"{lab['head']} has no Modal key in Keys, so the cloud can't run it again.")
        threading.Thread(target=self._rerun, args=(rid, r, cells, m, token, rebuild), daemon=True, name="relay-rerun").start()
        return {"rerun": rid, "status": "running"}

    def _rerun(self, rid: int, r, cells: list, m: dict, token: str, rebuild: bool = False) -> None:
        hub, box, started = self.hub, None, time.monotonic()
        result = {"stdout": "", "stderr": "", "exit_code": None}
        image = None if rebuild else m.get("image")
        machine = "same" if image else "rebuilt"
        try:
            pinned = tuple(m.get("packages") or ())        # every version it had, its dependencies included
            size = m.get("spec") or {}                     # the same machine it had
            try:                                           # the very image it ran on, else one built from the recipe
                box = self.Box(token, network=False, packages=pinned, cpus=size.get("cpus"), memory_gb=size.get("memory_gb"),
                               **({"image_id": image} if image else {}), **self.cache_of(r["lab"]))
            except ImageGone:
                machine = "gone"                           # nothing ran: the person chooses a rebuilt machine, or not
                raise
            if m.get("hashes"):                      # the same versions, but are they the same files? Checked before anything runs
                differ = env_differs(m["hashes"], read_frozen(box.run(FREEZE, 120).get("stdout") or "")[1])
                if differ:
                    raise SandboxError(f"{len(differ)} package{'s' if len(differ) != 1 else ''} didn't install the same files as the first "
                                       f"run ({', '.join(differ[:3])}{', …' if len(differ) > 3 else ''}), so it can't be run again exactly.")
            files, removed = m.get("files") or [], m.get("removed") or []
            for f in files:                          # every file it read is checked by content before anything runs
                art = hub.files.row(f["media"])["artifact"]
                path = hub.files.blob(art)
                ptr = None if path else hub.files.pointer(art)
                if ptr:                              # kept on Hugging Face at a commit: checked by its sha256 as it goes in
                    if ptr["sha256"] != f["sha256"]:
                        raise SandboxError(f"{f['name']} isn't the file it read any more (its content changed), so it can't be run again exactly.")
                elif not path or file_sha256(path) != f["sha256"]:
                    raise SandboxError(f"{f['name']} isn't the file it read any more (its content changed), so it can't be run again exactly.")
            diverged = False                         # an earlier cell that ended differently from its first run
            for i, (code, first_exit) in enumerate(cells):   # each file goes in where it first did: before the cell that named it
                with hub.store.ro() as c:            # Stop everything: no further cell
                    lab_now = c.execute("SELECT * FROM labs WHERE id=?", (r["lab"],)).fetchone()
                if lab_now is not None and "paused" in lab_now.keys() and lab_now["paused"]:
                    raise SandboxError("Stopped with everything else in the notebook.")
                for x in removed:
                    if x.get("cell", 0) == i:
                        remove_path(box, x["name"])
                def refused(f, e):                   # a model file kept on Hugging Face that didn't come, or wasn't the same
                    return SandboxError(f"{f['name']} couldn't go in: " + ("Hugging Face didn't answer. Run it again in a few minutes."
                                                                          if getattr(e, "down", False) else str(e)))
                here = [f for f in files if f.get("cell", 0) == i]
                for f in here:
                    if f.get("model"):
                        continue
                    try:
                        with hub.files.local(hub.files.row(f["media"])["artifact"]) as path:
                            with open(path, "rb") as fh:
                                box.put(f["name"], fh.read())
                    except RemoteError as e:
                        raise refused(f, e) from None
                models_here = [f for f in here if f.get("model")]
                if models_here:                      # by their hash: from the model cache when the machine has it
                    errors, _ = modelcache.bring(box, hub.files, [(f["name"], hub.files.row(f["media"])["artifact"], f["sha256"])
                                                                  for f in models_here], put_path, remove_path,
                                                   log=lambda t: print(t, flush=True))
                    for f in models_here:
                        e = errors.get(f["name"])
                        if isinstance(e, RemoteError):
                            raise refused(f, e) from None
                        if e is not None:
                            raise e
                result = box.run(code, CALL_SECONDS)
                if result["exit_code"] == -1:         # the machine failed under a cell (even if it did the first time too):
                    raise SandboxError(f"Cell {i + 1} of {len(cells)} didn't finish: "      # the replay didn't happen
                                       f"{result['stderr'] or 'the cloud machine stopped'}")
                if i < len(cells) - 1 and result["exit_code"] != first_exit:
                    diverged = True                   # a different path to the same last cell is not the same run
            new, stored = result["stdout"] or "", r["stdout"] or ""
            whole = r["stdout_sha256"] if "stdout_sha256" in r.keys() else None
            if whole and hashlib.sha256(stored.encode()).hexdigest() != whole:
                same_out = hashlib.sha256(new.encode()).hexdigest() == whole    # kept before kept_output: its tail, and the
            else:                                                               # whole output's hash, which says it all
                same_out = kept_output(new).strip() == stored.strip()           # kept as the rerun's is: compare those
            same = not diverged and result["exit_code"] == r["exit_code"] and same_out
            status = "done"
        except Exception as e:
            from .vault import scrub
            same, status = None, "failed"
            result = {"stdout": "", "stderr": scrub(str(e), token)[:500], "exit_code": None}
        finally:
            if box:
                box.close()
        with hub.store.tx() as c:
            c.execute("UPDATE code_reruns SET status=?, stdout=?, stderr=?, exit_code=?, same=?, seconds=?, finished=?, machine=? WHERE id=?",
                      (status, kept_output(result["stdout"] or ""), (result["stderr"] or "")[-20_000:], result["exit_code"],
                       None if same is None else int(same), 0 if machine == "gone" else round(time.monotonic() - started, 1),
                       hub.now(), machine, rid))
            lab = c.execute("SELECT thread FROM labs WHERE id=?", (r["lab"],)).fetchone()
            if lab:
                hub.lab_changed(c, lab["thread"])

    def restarted(self) -> None:
        """At startup nothing runs in the cloud for this process yet: a run whose machine was recorded is reached again
        and goes on (resume); anything else the old process left running is ended (runs and Run again alike), so Stop isn't stuck and the lab's cloud time stops counting, and every run token
        still live is revoked. A cloud run approved but not yet started is started now: its thread died before it
        could."""
        hub = self.hub
        with hub.store.tx() as c:
            resume = hub.experiments.cloud_resumable(c)          # its machine was recorded: reached again, and it goes on
            hf_keep, lam_rows, ssh_rows = set(), [], []            # the files a Job or machine picked up again may still fetch
            for eid in resume:
                try:
                    sp = json.loads(c.execute("SELECT spec FROM experiments WHERE id=?", (eid,)).fetchone()[0] or "{}")
                except (ValueError, TypeError):
                    sp = {}
                if sp.get("provider") in ("hf", "lambda", "ssh") and sp.get("dir"):
                    hf_keep.add(sp["dir"])
                if sp.get("provider") == "lambda" and sp.get("machine"):
                    lam_rows.append(int(sp["machine"]))
                if sp.get("provider") == "ssh" and sp.get("machine"):
                    ssh_rows.append(int(sp["machine"]))
            again = hub.experiments.cloud_requeue(c)              # still being set up, its code not started: starts afresh
            hub.experiments.cloud_restarted(c, keep=resume)
            now = hub.now()
            for x in c.execute("SELECT x.id, x.created, r.lab FROM code_reruns x JOIN code_runs r ON r.id=x.run"
                               " WHERE x.status='running'").fetchall():
                ran = min(max(0.0, now - x["created"]), RERUN_SECONDS)       # its machine stops at its own limit
                c.execute("UPDATE code_reruns SET status='failed', stderr=?, seconds=?, finished=? WHERE id=? AND status='running'",
                          ("The hub restarted while it ran again, so its result was lost. Run it again.",
                           round(ran, 1), now, x["id"]))
                lab = c.execute("SELECT thread FROM labs WHERE id=?", (x["lab"],)).fetchone()
                if lab:
                    hub.lab_changed(c, lab["thread"])
            # ended without a time (Run again with no Modal key, before it was recorded as 0): it never ran
            c.execute("UPDATE code_reruns SET seconds=0, finished=COALESCE(finished, created) WHERE status!='running' AND seconds IS NULL")
            waiting = [r[0] for r in c.execute("SELECT id FROM experiments WHERE status='approved' AND runner=? AND stop_requested=0"
                                               " ORDER BY decided, rowid", (CLOUD,))]
            live = [r[0] for r in c.execute("SELECT DISTINCT t.experiment FROM model_tokens t JOIN experiments e ON e.id=t.experiment"
                                            " WHERE t.revoked IS NULL AND e.status!='running'")] if c.execute(
                "SELECT 1 FROM sqlite_master WHERE name='model_tokens'").fetchone() else []
        mc = getattr(hub, "modelcalls", None)
        for eid in live if mc else ():
            mc.revoke(eid)
        try:
            self._clear_hf_dirs(hf_keep)
        except OSError:
            pass
        for row in lam_rows:                            # their runs go on here: not the watchdog's to end
            self.lambda_watch.adopt(row)
        if self.lambda_watch.open_rows():             # Lambda machines the old process left on: the watchdog ends them now
            self.lambda_watch.ensure()
        for row in ssh_rows:                            # the same for runs on people's servers
            self.ssh_watch.adopt(row)
        if self.ssh_watch.open_rows():
            self.ssh_watch.ensure()
        for eid, setup_box, payer, _ in again:         # the half-made machine the old process left: ended, never billed on
            threading.Thread(target=self._end_box, args=(eid, setup_box, payer), daemon=True, name="relay-cloud-end").start()
        for eid in waiting:
            self.run_experiment(eid)
        for eid in resume:
            self.resume(eid)

    def lambda_options(self, person: str, lab=None) -> dict:
        """Lambda's machine types for this person's key, with Lambda's prices an hour and what is free now, read from
        the API (kept a minute); with a lab, its picks in order. What the sheet and an approval show before the OK.
        A key Lambda refuses is marked in Keys."""
        token, name = self.lambda_token(person)
        if not token:
            raise SandboxError("Add your Lambda Labs key in Keys first.")
        from .vault import scrub
        try:
            types = lambdacloud.types_of(token)
        except lambdacloud.Refused as e:
            self.hub.vault.mark(person, lambdacloud.KEY_NAME, scrub(str(e), token), named=name)
            raise SandboxError(scrub(str(e), token)) from None
        except lambdacloud.LambdaError as e:
            raise SandboxError(scrub(str(e), token)) from None
        out = {"types": types, "read": self.hub.now()}
        if lab is not None:
            by = {t["id"]: t for t in types}
            picks = spec_of(lab)["lambda_gpus"]
            out["picks"] = [by.get(t) or {"id": t, "label": lambdacloud.label_of(t), "per_hour": None, "available": False, "gone": True}
                            for t in picks]
            out["first_free"] = next((p for p in out["picks"] if p.get("available")), None)
            # a run with no GPU: Modal runs it, or with no Modal key the cheapest pick (what its approval says)
            cheap = sorted((p for p in out["picks"] if p.get("available") and p.get("per_hour") is not None), key=lambda p: p["per_hour"])
            out["cpu_runs"] = "modal" if self.token(lab["head"], lab) else "cheapest"
            out["cheapest"] = cheap[0] if cheap else None
        return out

    def lab_left(self, c, lab) -> float:
        """Seconds of cloud time the lab has left: its limit minus every task's calls and every cloud run so far."""
        limit = (lab["cloud_limit"] if "cloud_limit" in lab.keys() else LAB_MINUTES) * 60
        runs = c.execute("SELECT COALESCE(SUM(COALESCE(finished, ?) - started), 0) FROM experiments WHERE thread=? AND runner='cloud'"
                         " AND started IS NOT NULL", (self.hub.now(), lab["thread"])).fetchone()[0]
        runs += c.execute("SELECT COALESCE(SUM(json_extract(spec, '$.spent')), 0) FROM experiments WHERE thread=? AND runner='cloud'"
                          " AND json_valid(spec)", (lab["thread"],)).fetchone()[0] or 0   # setup a restart cut short
        again = c.execute("SELECT COALESCE(SUM(COALESCE(x.seconds, ? - x.created)), 0) FROM code_reruns x JOIN code_runs r ON r.id=x.run"
                          " WHERE r.lab=?", (self.hub.now(), lab["id"])).fetchone()[0]
        return limit - self.lab_seconds(c, lab["id"]) - runs - again

    def lab_seconds(self, c, lab_id: str) -> float:
        return c.execute("SELECT COALESCE(SUM(seconds), 0) FROM code_runs WHERE lab=?", (lab_id,)).fetchone()[0]

    # ------------------------------------------------------------ approved runs, in the cloud
    def run_experiment(self, eid: str) -> None:
        threading.Thread(target=self._patiently, args=(eid,), daemon=True, name="relay-cloud-run").start()

    def _patiently(self, eid: str) -> None:
        """Nobody waits on this thread, so nothing above it sees an error: a run whose start failed (the database stayed
        locked past patience) would sit approved, or running, forever. One that never started tries again; any other
        ends as failed, with the reason, so Run it again works."""
        err: Optional[Exception] = None
        for tries in range(START_TRIES):
            try:
                with self.hub.store.patient():        # a busy moment doesn't fail the run
                    return self._experiment(eid)
            except Exception as e:
                err = e
                print(f"[relay] cloud run {eid}: {type(e).__name__} before it finished", flush=True)
                try:
                    with self.hub.store.ro() as c:
                        r = c.execute("SELECT status FROM experiments WHERE id=?", (eid,)).fetchone()
                except Exception:
                    r = None
                if not (r and r["status"] == "approved") or tries == START_TRIES - 1:
                    break
                time.sleep(START_PAUSE * (tries + 1))
        try:
            with self.hub.store.patient():
                self.hub.experiments.cloud_finish(eid, None, f"BouncingMoon couldn't run this ({type(err).__name__}). Run it again.", [])
        except Exception as e:                        # still locked: the restart sweep ends a running one
            print(f"[relay] cloud run {eid}: couldn't mark it failed: {type(e).__name__}", flush=True)

    def _experiment(self, eid: str) -> None:
        try:
            return self._experiment_in(eid)
        finally:
            self._ssh_release(eid)

    # ------------------------------------------------------------ one run at a time on a person's server
    def ssh_wait(self, eid: str, key: str) -> bool:
        """Hold the server for this run, after any run on it now and any approved before it: True once held, False when
        the run was stopped (or taken elsewhere) while it waited. Its log says it waits."""
        ex, told, t0 = self.hub.experiments, False, time.monotonic()
        with self.ssh_cv:
            q = self.ssh_queue.setdefault(key, [])
            if eid not in q:
                q.append(eid)
        while True:
            with self.ssh_cv:
                q = self.ssh_queue.setdefault(key, [])
                first = q and q[0] == eid
                if first and self.ssh_holder.get(key) in (None, eid) and not self.ssh_watch.busy(key):
                    q.pop(0)
                    self.ssh_holder[key] = eid
                    return True
            if not told:
                ex.cloud_log(eid, "Waiting for your server: another run is on it.\n")
                told = True
            with self.hub.store.ro() as c:
                r = c.execute("SELECT status, stop_requested FROM experiments WHERE id=?", (eid,)).fetchone()
            late = time.monotonic() - t0 > sshbox.WAIT_MAX
            if not r or r["status"] != "approved" or r["stop_requested"] or late:
                with self.ssh_cv:
                    if eid in self.ssh_queue.get(key, []):
                        self.ssh_queue[key].remove(eid)
                    self.ssh_cv.notify_all()
                if late and r and r["status"] == "approved" and not r["stop_requested"]:
                    w = sshbox.WAIT_MAX
                    n, unit = (round(w / 3600), "hour") if w >= 3600 else (max(1, round(w / 60)), "minute")
                    ex.cloud_finish(eid, None, f"It waited {n} {unit}{'' if n == 1 else 's'} for your server and another run was "
                                               "still on it, so it didn't start. Run it again once the server is free.", [])
                return False
            with self.ssh_cv:
                self.ssh_cv.wait(sshbox.WAIT_EVERY)

    def approve_again(self, eid: str, why: str) -> None:
        """Back to waiting for the person's OK, with why: what it was approved for isn't what would run now."""
        from .autopilot import forget
        hub = self.hub
        with hub.store.tx() as c:
            x = c.execute("SELECT thread, title FROM experiments WHERE id=?", (eid,)).fetchone()
            forget(c, "id=? AND status='approved'", (eid,))
            n = c.execute("UPDATE experiments SET status='proposed', runner=NULL, cloud_by=NULL, sealed_only=0, approved_by=NULL, "
                          "decided=NULL, direct=0, updated=? WHERE id=? AND status='approved'", (hub.now(), eid)).rowcount
            if n and x:
                hub.labs.event_in(c, x["thread"], "run", f"“{x['title']}” waits for your OK again. {why}", ref=eid)
                hub.lab_changed(c, x["thread"])
        self.hub.experiments.cloud_log(eid, why + "\n")

    def _ssh_release(self, eid: str) -> None:
        with self.ssh_cv:
            for k in [k for k, v in self.ssh_holder.items() if v == eid]:
                del self.ssh_holder[k]
            for q in self.ssh_queue.values():
                if eid in q:
                    q.remove(eid)
            self.ssh_cv.notify_all()

    def _experiment_in(self, eid: str) -> None:
        ex, hub = self.hub.experiments, self.hub
        with hub.store.ro() as c:
            x = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone() if x else None
        if not x or not lab:
            return
        if "paused" in lab.keys() and lab["paused"]:  # stopped everything: it never starts (loop.py stops what was approved)
            return
        payer = x["cloud_by"] if "cloud_by" in x.keys() and x["cloud_by"] else None    # a member's cloud the head sent it to
        size = spec_of(lab)
        models = json.loads(x["models"] or "[]") if "models" in x.keys() else []
        # a Hugging Face notebook: its approved runs are Jobs on the head's account, except one that calls models (only
        # Modal can hold a machine to the hub alone) or one a member's own cloud takes
        # one approved to run sealed (autopilot, overnight) stays sealed: never a Job, whatever the notebook picked since
        sealed = bool("sealed_only" in x.keys() and x["sealed_only"])
        hf = size["provider"] == "hf" and not payer and not models and not sealed
        # a Lambda notebook: a GPU machine on the head's Lambda account, sealed in Docker; one that calls models stays on Modal
        lam, lam_key = size["provider"] == "lambda" and not payer and not models, None
        # the head's own server: every run goes there (it costs nothing), one at a time; one that calls models stays on Modal
        ssh = size["provider"] == "ssh" and not payer and not models
        # a run with no GPU needs no GPU machine: Modal runs it; with no Modal key, the cheapest GPU the head allowed does
        note, cheapest = {}, False                   # note: where it went instead, and why (the run's line says it)
        if lam and x["preset"] != "pytorch-gpu":
            if self.token(lab["head"], lab):
                lam, note = False, {"fallback": "no_gpu"}
            else:
                cheapest = True
        if lam:
            token, lam_key = self.lambda_token(lab["head"])
        elif ssh:
            token = self.ssh.key(lab["head"]) if self.ssh.ready(lab["head"]) else None
        else:
            token = self.hf_token(lab["head"]) if hf else self.own_token(payer) if payer else self.token(lab["head"], lab)
        if not token:
            return ex.cloud_finish(eid, None, f"{lab['head']} has no Lambda Labs key in Keys, so the cloud couldn't run it." if lam
                                   else f"{lab['head']}'s server isn't ready: open Where code runs and press Check." if ssh
                                   else f"{lab['head']} has no Hugging Face token in Keys, so the cloud couldn't run it." if hf
                                   else f"Runs that call models run on Modal, and {lab['head']} has no Modal key in Keys."
                                   if models and size["provider"] in ("hf", "lambda", "ssh")
                                   else f"It was approved to run without the internet, which Hugging Face Jobs can't do, and {lab['head']} has no Modal key in Keys."
                                   if sealed and size["provider"] == "hf" and not payer
                                   else f"{payer or lab['head']} has no Modal key in Keys, so the cloud couldn't run it.", [])
        server = None
        if ssh:                                      # one run at a time on it: this one waits, its log says so
            server = self.ssh.server(lab["head"])
            if not server:
                return ex.cloud_finish(eid, None, f"{lab['head']}'s server isn't ready: open Where code runs and press Check.", [])
            if not self.ssh_wait(eid, sshbox.skey(server)):
                return
            now_ = self.ssh.server(lab["head"]) if self.ssh.ready(lab["head"]) else None      # edited, or changed, while it waited
            if not now_ or sshbox.skey(now_) != sshbox.skey(server):
                return ex.cloud_finish(eid, None, f"{lab['head']}'s server changed while this run waited, so it didn't start. "
                                                  "Run it again.", [])
            server = now_
            # outside Docker only with a person's OK that said so, given in the mode the server is in now
            person = not sealed and not ("auto" in x.keys() and x["auto"])
            asked = bool("direct" in x.keys() and x["direct"])
            if server.get("direct") and not person:      # autopilot, overnight, sealed: never outside Docker
                modal = self.token(lab["head"], lab)
                if not modal:
                    return ex.cloud_finish(eid, None, "It was approved without a person, and your server runs outside Docker, so it "
                                                      "didn't start there. Approve it yourself, or add a Modal key to run such runs "
                                                      "sealed on Modal.", [])
                ex.cloud_log(eid, "Approved without a person, and your server runs outside Docker: ran sealed on Modal instead.\n")
                self._ssh_release(eid)
                ssh, token, server = False, modal, None
            elif bool(server.get("direct")) != asked:
                return self.approve_again(eid, "Your server's mode changed since you approved this run: approve it again.")
        with hub.store.ro() as c:
            lab_left = self.lab_left(c, lab)
        if lab_left < x["minutes"] * 60:
            return ex.cloud_finish(eid, None, f"It could run past the lab's cloud time ({lab['cloud_limit']} min, "
                                               f"{max(0, int(lab_left // 60))} left). The head can raise the limit, then run it again.", [])
        if not ex.cloud_start(eid, payer):           # stopped (Stop everything, or its own Stop) before it began: it never runs
            return
        box, owned = None, True
        mc = getattr(hub, "modelcalls", None)
        try:
            reqs = json.loads(x["requirements"] or "[]")
            gpu = size["gpu"] if x["preset"] == "pytorch-gpu" else None
            extra = tuple(reqs) + (("torch",) if gpu and not any(r.lower().startswith("torch") for r in reqs) else ())
            code, ipy = x["code"], False
            if x["filename"].endswith(".ipynb"):          # a notebook: its code cells, in order, as one script
                from .experiments import IPYTHON, notebook_script
                code, ipy = notebook_script(x["code"])
                if ipy and not any(re.split(r"[\[<>=!~ ;@]", r.strip(), maxsplit=1)[0].lower() == "ipython" for r in reqs):
                    extra += (IPYTHON,)
            network = bool(x["network"]) if "network" in x.keys() else False
            calls = {}
            if models:                                # its model token and the hub's address: never a key
                if not mc:
                    raise SandboxError("This hub can't let a run call models.")
                grant = mc.grant(eid)
                calls = {"env": grant["env"], "hosts": None if network else [grant["host"]]}
            if note.get("fallback") == "no_gpu":
                ex.cloud_log(eid, "No GPU needed: ran on Modal.\n")
            if lam:
                from .modelcalls import proxy_base
                order = tuple(size["lambda_gpus"])
                if cheapest:                          # no GPU needed and no Modal key: the cheapest allowed, by Lambda's price now
                    try:
                        price = {t["id"]: t["per_hour"] for t in lambdacloud.types_of(token)}
                    except lambdacloud.LambdaError:
                        price = {}
                    order = tuple(sorted(order, key=lambda t: price.get(t, float("inf"))))
                try:
                    box = self.LambdaBox(token, network=network, seconds=x["minutes"] * 60, packages=extra, gpu=gpu,
                                         types=order, hub_url=self.hf_hub_url or proxy_base(),
                                         watch=self.lambda_watch, owner=lab["head"], key=lam_key, experiment=eid,
                                         workdir=self.hf_dir())
                    if cheapest:
                        note = {"why": "no_modal"}
                        ex.cloud_log(eid, f"No GPU needed, and no Modal key: ran on the cheapest GPU you allowed ({box.t['label']}).\n")
                except lambdacloud.SoldOut as e:      # every GPU the head allowed is taken: Modal runs it, and the run says so
                    modal = self.token(lab["head"], lab)
                    tried = ", ".join(e.tried)
                    if not modal:
                        return ex.cloud_finish(eid, None, f"GPUs sold out on Lambda ({tried}), and {lab['head']} has no Modal key "
                                                          "to run it on instead. Run it again later.", [])
                    ex.cloud_log(eid, f"GPUs sold out on Lambda ({tried}): ran on Modal.\n")
                    lam, token, note = False, modal, {"fallback": "sold_out", "tried": list(e.tried)}
                    gpu = (lambdacloud.modal_gpu(e.tried[0]) if e.tried else None) or gpu if gpu else None
                except lambdacloud.Refused as e:      # the key itself: Keys shows it, as with any key a provider refused
                    from .vault import scrub
                    why = scrub(str(e), token)
                    self.hub.vault.mark(lab["head"], lambdacloud.KEY_NAME, why, named=lam_key)
                    raise SandboxError(why) from None
            if ssh:
                from .modelcalls import proxy_base
                try:
                    box = self.SSHBox(token, network=network, seconds=x["minutes"] * 60, packages=extra, gpu=gpu, server=server,
                                      hub_url=self.hf_hub_url or proxy_base(), watch=self.ssh_watch, owner=lab["head"],
                                      experiment=eid, workdir=self.hf_dir())
                except sshbox.SSHError as e:          # unreachable, refused, its identity changed: said, and the run ends
                    if e.code == "changed":
                        self.ssh.changed(lab["head"], getattr(e, "new", None))
                    return ex.cloud_finish(eid, None, sshbox.clean(str(e), sshbox.hidden(token)), [])
                t = box.t
                try:
                    was = json.loads(x["spec"] or "{}") if x["spec"] else {}
                    carry = {"restarts": int(was.get("restarts") or 0), "spent": float(was.get("spent") or 0)}
                except (ValueError, AttributeError, TypeError):
                    carry = {"restarts": 0, "spent": 0.0}
                ssh_spec = {"provider": "ssh", "label": t["label"], "gpu": t["gpu"] or None, "gpus": t["gpus"], "per_hour": 0.0,
                            "ready": False, **carry, **box.record(), **({"outside": True} if box.direct else {})}
                if box.direct:                        # informs, never blocks: on its cell, in the gates, to a rival check
                    with hub.store.tx() as c:
                        c.execute("UPDATE experiments SET outside=1 WHERE id=?", (eid,))
                ex.set_spec(eid, {**ssh_spec, "setup": True})    # until its files are packed, a restart starts it afresh
                box.on_packed = lambda: ex.set_spec(eid, ssh_spec)
                box.on_ready = lambda: ex.set_spec(eid, {**ssh_spec, "ready": True})
                if box.direct:                        # outside Docker: nothing seals it, and the log says so first
                    ex.cloud_log(eid, f"Your server: {t['label']}. {sshbox.outside_words(server['user'])}"
                                 + (f" Installs: {', '.join(extra)}." if extra else "") + "\n")
                else:
                    ex.cloud_log(eid, f"Your server: {t['label']}, " + ("with internet" if network else "no internet")
                                 + (f". Installs: {', '.join(extra)}" if extra else "") + ".\n")
            elif lam:
                t = box.t
                try:                                  # restarts in setup so far, and the cloud time they took: kept
                    was = json.loads(x["spec"] or "{}") if x["spec"] else {}
                    carry = {"restarts": int(was.get("restarts") or 0), "spent": float(was.get("spent") or 0)}
                except (ValueError, AttributeError, TypeError):
                    carry = {"restarts": 0, "spent": 0.0}
                lam_spec = {"provider": "lambda", "instance_type": t["id"], "label": t["label"], "gpu": t["gpu"], "gpus": t["gpus"],
                            "cpus": t["vcpus"], "memory_gb": t["memory_gb"], "per_hour": t["per_hour"], "ready": False, **note,
                            **carry, **box.record()}         # its machine: a new hub process reaches it again
                ex.set_spec(eid, {**lam_spec, "setup": True})    # until its files are packed, a restart starts it afresh

                def packed():                         # from here a new hub process can hand the machine its files
                    ex.set_spec(eid, lam_spec)
                box.on_packed = packed
                box.on_ready = lambda: ex.set_spec(eid, {**lam_spec, "ready": True})     # the code runs now: the app says so
                ex.cloud_log(eid, f"Lambda Labs: {t['label']}, ${t['per_hour']:.2f} an hour (Lambda's price now), "
                             + ("with internet" if network else "no internet") + (f". Installs: {', '.join(extra)}" if extra else "") + ".\n")
            elif hf:
                flavor = size["hf_gpu"] if gpu else size["hf_cpu"]
                f = hfjobs.FLAVORS[flavor]
                from .modelcalls import proxy_base
                box = self.HFBox(token, flavor=flavor, gpu=bool(gpu), packages=extra, seconds=x["minutes"] * 60,
                                 hub_url=self.hf_hub_url or proxy_base(), workdir=self.hf_dir())
                hf_spec = {"provider": "hf", "flavor": flavor, "cpus": f["cpus"], "memory_gb": f["memory_gb"], "gpu": f["gpu"]}
                ex.set_spec(eid, hf_spec)
                box.on_start = lambda rec: ex.set_spec(eid, {**hf_spec, **rec})    # its Job: a new hub process reaches it again
                with hub.store.tx() as c:            # the record says what it had: Jobs can't be kept off the internet
                    c.execute("UPDATE experiments SET network=1 WHERE id=?", (eid,))
                ex.cloud_log(eid, f"Hugging Face Job: {f['label']}, {f['cpus']} CPUs, {f['memory_gb']} GB"
                             + (f", {'an' if f['gpu'][0] in 'AEHL' else 'a'} {f['gpu']} GPU" if f["gpu"] else "")
                             + ", with internet (Jobs always have it)" + (f". Installs: {', '.join(extra)}" if extra else "") + ".\n")
            else:
                try:                                  # restarts in setup so far, and the cloud time they took: kept
                    was = json.loads(x["spec"] or "{}") if x["spec"] else {}
                    carry = {"restarts": int(was.get("restarts") or 0), "spent": float(was.get("spent") or 0)}
                except (ValueError, AttributeError, TypeError):
                    carry = {"restarts": 0, "spent": 0.0}
                attempt = uuid.uuid4().hex[:12]       # this process's try: only it may start the code (code_may_start)
                ex.set_spec(eid, {"setup": True, "attempt": attempt, **carry})     # its machine is being made: a restart starts it afresh
                box = self.Box(token, network=network, seconds=x["minutes"] * 60, packages=extra, gpu=gpu, cpus=size["cpus"],
                               memory_gb=size["memory_gb"], **calls, **self.cache_of(lab["id"]))
                setup = {"cpus": size["cpus"], "memory_gb": size["memory_gb"], "gpu": gpu, **note, "setup": True, "attempt": attempt, **carry}
                try:                                  # the machine, before its code starts: a restart ends it and starts again
                    setup["setup_box"] = box.box_id()
                except Exception:
                    pass
                ex.set_spec(eid, setup)
            if models:
                from .modelcalls import HELPER, cap_of, label
                box.tool("bm.py", HELPER)
            reach = (", with internet" if network else f", reaching only the hub ({calls['hosts'][0]})" if models else ", no internet")
            if not hf and not lam and not ssh:
                ex.cloud_log(eid, f"Cloud machine: {size['cpus']} cores, {size['memory_gb']} GB" + (f", a {gpu} GPU" if gpu else "")
                         + reach + (f". Installed: {', '.join(extra)}" if extra else "") + ".\n"
                         + (f"Model calls: {', '.join(label(p) for p in models)} through the hub with {x['approved_by'] or lab['head']}'s keys, "
                            f"up to ${cap_of(x['model_cap']):.2f} (import bm).\n" if models else ""))
            st: dict = {}
            staged = self.stage(box, lab, tuple(json.loads(x["inputs"] or "[]")), code=x["code"], state=st, who=x["proposed_by"])
            ex.set_staged(eid, [f"{f['name']}:{f['sha256']}" for f in staged])     # what a run again has to match
            ex.cloud_log(eid, self.staged_note(staged, st.get("short") or (), st.get("left") or "", said_of(box)))
            if ipy:
                ex.cloud_log(eid, "Every cell runs through IPython first, as in Jupyter, because this notebook uses what only "
                                  "IPython runs (! or % lines, display, or await outside a function).\n")
            # its output goes to the cell as it comes, whole lines only and with the run's model token taken out (a token
            # cut across two chunks would otherwise slip past the scrub)
            secret = calls["env"]["BM_MODEL_TOKEN"] if models else None
            if not hf and not lam and not ssh:        # its machine's id: a new hub process picks the run up (resume)
                spec_now = {"cpus": size["cpus"], "memory_gb": size["memory_gb"], "gpu": gpu, **note, "spent": carry["spent"]}
                # out of setup before a line of its code runs, and only if this try still owns the run (a restart may have
                # started it afresh) and Stop wasn't pressed: from here a restart never starts it again
                may = ex.code_may_start(eid, attempt, spec_now)
                if may != "ok":
                    owned = may == "stopped"          # gone: another try owns the run now, and its model token with it
                    if may == "stopped":
                        ex.cloud_finish(eid, None, "Stopped before its code started.", [])
                    return
                box.on_start = lambda bid: ex.set_spec(eid, {**spec_now, "box": bid})
            pump = Pump(ex, eid, secret)
            try:
                r = box.run(code, x["minutes"] * 60, stop=lambda: ex.stop_wanted(eid), out=pump.live)
            finally:
                try:
                    pump.close()
                finally:
                    if models and mc:
                        mc.revoke(eid)                 # the process is gone: its token with it, before anything is collected
            ids, error = self._collect(eid, x, box, r, models)
            if lam:
                self._lambda_ended(eid, box, lam_spec)
            elif ssh:
                self._ssh_ended(eid, box, ssh_spec)
            ex.cloud_finish(eid, r["exit_code"], error, ids)
        except Exception as e:
            from .vault import scrub
            ex.cloud_finish(eid, None, f"The cloud machine failed: {scrub(str(e), token)[:300]}", [])
        finally:
            if models and mc and owned:
                mc.revoke(eid)                         # the run is over: its token with it
            if box:
                box.close()

    def _collect(self, eid: str, x, box, r: dict, models) -> tuple:
        """After the run's process ended: its errors into the log, its out/ files saved, its open model calls given a
        moment to come back. Returns (file ids, the run's error or None). The run token is taken out of everything."""
        ex, hub, mc = self.hub.experiments, self.hub, getattr(self.hub, "modelcalls", None)
        clean = scrub_tokens if models else (lambda t: t)
        r = {**r, "stdout": clean(r.get("stdout") or ""), "stderr": clean(r.get("stderr") or "")}
        ex.cloud_log(eid, ("" if r.get("streamed") else r["stdout"]) + (("\n" + r["stderr"]) if r["stderr"].strip() else ""))
        ids = []
        for name, data in box.outputs():
            if models:
                data = TOKEN_BYTES.sub(b"[run token]", data)
            ids.append(hub.save_bytes(name, data, mimetypes.guess_type(name)[0] or "application/octet-stream", "relay"))
        if models and mc:
            left = mc.wait_settled(eid)            # calls it made before it exited come back before it's called done
            if left:
                ex.cloud_log(eid, f"\n[{left} model call{'s' if left != 1 else ''} still open when the run ended: "
                                  "each settles when its reply comes back, and its record says so.]\n")
        error = None if r["exit_code"] == 0 else (f"Stopped at its {x['minutes']}-minute limit." if r["exit_code"] == 124
                                                   else (r["stderr"] or "")[-300:] or None)
        return ids, error

    def _end_box(self, eid: str, box_id: Optional[str], payer: Optional[str]) -> None:
        if not box_id:
            return
        try:
            with self.hub.store.ro() as c:
                x = c.execute("SELECT thread FROM experiments WHERE id=?", (eid,)).fetchone()
                lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone() if x else None
            token = self.own_token(payer) if payer else (self.token(lab["head"], lab) if lab else None)
            if token:
                self.Box.attach(token, box_id).close()
        except Exception:
            pass                                  # gone already, or unreachable: its own timeout ends it

    def resume(self, eid: str) -> None:
        threading.Thread(target=self._resume, args=(eid,), daemon=True, name="relay-cloud-resume").start()

    def _lambda_ended(self, eid: str, box, spec: dict) -> None:
        """The machine is ended: what it was on for, and what that cost on Lambda."""
        ex = self.hub.experiments
        box.end()
        t, secs = box.t, box.machine_seconds()
        ex.set_spec(eid, {**spec, "ready": bool(box.ready), "ended": True, "machine_seconds": round(secs, 1), "cost": box.cost()})
        ex.cloud_log(eid, f"\nThe Lambda machine ({t['label']}) was on for {max(1, round(secs / 60))} min at ${t['per_hour']:.2f} "
                          f"an hour: about ${box.cost():.2f} on your Lambda bill. It's ended.\n")

    def _ssh_ended(self, eid: str, box, spec: dict) -> None:
        """The run is ended on the server: how long it took there (nothing is billed)."""
        box.end()
        secs = box.machine_seconds()
        self.hub.experiments.set_spec(eid, {**spec, "ready": bool(box.ready), "ended": True, "machine_seconds": round(secs, 1), "cost": 0.0})
        self.hub.experiments.cloud_log(eid, f"\nIt was on your server for {max(1, round(secs / 60))} min. "
                                            + ("It's ended there." if box.gone else "Ending it there didn't work yet: the hub tries again.") + "\n")

    def hf_dir(self) -> Optional[str]:
        """Where a Hugging Face run's files wait for its Job: on the hub's volume, so they outlive a restart."""
        base = getattr(getattr(self.hub, "store", None), "dir", None)
        return os.path.join(base, "cloud-runs") if base else None

    def _clear_hf_dirs(self, keep: set) -> None:
        """At startup: files of runs the old process left that no run picked up again are deleted."""
        d = self.hf_dir()
        if not d or not os.path.isdir(d):
            return
        import shutil
        for n in os.listdir(d):
            p = os.path.join(d, n)
            if p in keep or any(p == k + end for k in keep for end in (".tar", ".out")):
                continue
            shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)

    def _resume(self, eid: str) -> None:
        """A cloud run the old hub process left running: its machine is reached again and the run goes on, its output
        from where the log stopped, then collected as any run's is. When the machine can't be reached (gone, or no key
        now), the run ends as it always did at a restart: lost, and Run it again."""
        ex, hub = self.hub.experiments, self.hub
        mc = getattr(hub, "modelcalls", None)
        with hub.store.ro() as c:
            x = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone() if x else None
        if not x or x["status"] != "running" or not lab:
            return
        models = json.loads(x["models"] or "[]") if "models" in x.keys() else []
        spec = json.loads(x["spec"] or "{}") if x["spec"] else {}
        payer = x["cloud_by"] if "cloud_by" in x.keys() and x["cloud_by"] else None
        hf, lam, ssh = spec.get("provider") == "hf", spec.get("provider") == "lambda", spec.get("provider") == "ssh"
        if lam:                                         # the key that launched it
            row = self.lambda_watch.row(int(spec["machine"])) if spec.get("machine") else None
            token = self.lambda_watch.secret(row) if row else None
        elif ssh:
            row = self.ssh_watch.row(int(spec["machine"])) if spec.get("machine") else None
            token = self.ssh_watch.secret(row) if row else None
        else:
            token = self.hf_token(lab["head"]) if hf else self.own_token(payer) if payer else self.token(lab["head"], lab)
        box = None
        try:
            if not token or not (spec.get("job") if hf else spec.get("machine") if lam or ssh else spec.get("box")):
                raise SandboxError("nothing to reach")
            box = (self.HFBox.attach(token, spec, seconds=x["minutes"] * 60) if hf
                   else self.LambdaBox.attach(token, spec, self.lambda_watch, x["minutes"] * 60) if lam
                   else self.SSHBox.attach(token, spec, self.ssh_watch, x["minutes"] * 60) if ssh
                   else self.Box.attach(token, spec["box"]))
        except Exception as e:
            print(f"[relay] cloud run {eid}: couldn't reach its machine after the restart ({type(e).__name__})", flush=True)
            if lam and spec.get("machine"):
                self.lambda_watch.release(int(spec["machine"]))    # the watchdog's again: it ends the machine if it's on
            if ssh and spec.get("machine"):
                self.ssh_watch.release(int(spec["machine"]))
            with hub.store.patient():
                ex.cloud_lost(eid)
            if models and mc:
                mc.revoke(eid)
            return
        try:
            ex.cloud_log(eid, "\n[The hub restarted while this ran. It reached " + ("the Job" if hf else "your server" if ssh else "the machine")
                         + " again, and the run went on.]\n")
            if (lam or ssh) and box.on_ready is None:
                box.on_ready = lambda: ex.set_spec(eid, {**spec, "ready": True})
            sent = int(spec.get("sent") or 0)
            left = max(60, int((x["started"] or hub.now()) + x["minutes"] * 60 - hub.now()))
            pump = Pump(ex, eid, None, sent=sent, scrub=scrub_tokens if models else None)
            try:
                r = box.follow(left, stop=lambda: ex.stop_wanted(eid), out=pump.live, sent=sent)
            finally:
                try:
                    pump.close()
                finally:
                    if models and mc:
                        mc.revoke(eid)
            ids, error = self._collect(eid, x, box, r, models)
            if lam:
                self._lambda_ended(eid, box, spec)
            elif ssh:
                self._ssh_ended(eid, box, spec)
            ex.cloud_finish(eid, r["exit_code"], error, ids)
        except Exception as e:
            from .vault import scrub
            ex.cloud_finish(eid, None, f"The cloud machine failed: {scrub(str(e), token)[:300]}", [])
        finally:
            if models and mc:
                mc.revoke(eid)
            box.close()


TOKEN_TEXT = re.compile(r"bmm_[A-Za-z0-9_\-]{20,}")
TOKEN_BYTES = re.compile(rb"bmm_[A-Za-z0-9_\-]{20,}")


def scrub_tokens(text: str) -> str:
    """Any run token (bmm_...) taken out: the plain token isn't kept anywhere, so after a restart it's found by its shape."""
    return TOKEN_TEXT.sub("[run token]", text)


class Pump:
    """A cloud run's output into its log as it comes: whole lines only, one write a second at most (each write rewrites
    the whole log, and a run printing thousands of lines a second would otherwise hold the database's write lock nearly
    all the time), the run token taken out. Each write also records `sent`, the bytes of the machine's output now in the
    log, so a new hub process goes on from exactly there."""
    def __init__(self, ex, eid: str, secret: Optional[str], sent: int = 0, scrub=None):
        self.ex, self.eid, self.sent = ex, eid, sent
        self.clean = scrub or ((lambda t: scrub_tokens(t.replace(secret, "[run token]"))) if secret else (lambda t: t))
        self.pending, self.held, self.writing = "", threading.Lock(), threading.Lock()
        self.ticking = threading.Event()
        self.ticker = threading.Thread(target=self._tick, daemon=True, name="relay-cloud-log")
        self.ticker.start()

    def live(self, t: str) -> None:
        with self.held:
            self.pending += t

    def flush(self, last: bool = False) -> None:
        with self.writing:                        # in order, and never two at once; what it prints meanwhile waits in pending
            with self.held:                       # whole lines only (the token is taken out of whole lines), all at the end
                cut = len(self.pending) if last else self.pending.rfind("\n") + 1
                done_, self.pending = self.pending[:cut], self.pending[cut:]
            if done_:
                sent = self.sent + len(done_.encode("utf-8"))
                try:
                    self.ex.cloud_log(self.eid, self.clean(done_), sent=sent)
                except Exception:
                    with self.held:               # not written: it goes first next time
                        self.pending = done_ + self.pending
                    raise
                self.sent = sent

    def _tick(self) -> None:
        while not self.ticking.wait(LOG_EVERY):
            try:
                self.flush()
            except Exception as e:                # a busy moment: the lines stay, and go with the next write
                print(f"[relay] cloud run {self.eid}: couldn't write its output yet: {type(e).__name__}", flush=True)

    def close(self) -> None:
        self.ticking.set()
        self.ticker.join()
        self.flush(last=True)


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

    hfjobs.mount(app)

    @app.get("/cloud")
    def state(me: dict = Depends(auth)):
        return {"has_key": cloud.has_key(me["handle"]), "has_hf_key": bool(cloud.hf_token(me["handle"])),
                "has_lambda_key": cloud.can_run(me["handle"], "lambda"), "has_ssh_server": cloud.can_run(me["handle"], "ssh"), "spec": SPEC, "gpu": GPU, **options(), "call_minutes": CALL_SECONDS // 60,
                "task_minutes": TASK_SECONDS // 60}

    lambdacloud.mount(app)
    sshbox.mount(app, hub, cloud.ssh, busy=lambda key: cloud.ssh_watch.busy(key) or key in cloud.ssh_holder,
                 overdue=lambda key: key not in cloud.ssh_holder and cloud.ssh_watch.overdue(key))

    @app.get("/cloud/lambda")
    def lambda_types(lab: Optional[str] = None, me: dict = Depends(auth)):
        """Lambda's machines for your key: each with Lambda's price an hour and whether it's free now; with ?lab=, that
        notebook's picks in order and the first one free (what an approved run would get, and its price)."""
        if me["role"] != "human":
            raise HTTPException(403, "A person's keys are theirs: agents never see them.")
        row = None
        if lab:
            with cloud.hub.store.ro() as c:
                row = c.execute("SELECT * FROM labs WHERE id=?", (lab,)).fetchone()
            if not row or row["head"] != me["handle"]:
                raise HTTPException(404, "No notebook of yours with that id.")
        return guard(cloud.lambda_options, me["handle"], row)

    @app.post("/code-runs/{run_id}/rerun")
    def rerun(run_id: int, rebuild: bool = False, me: dict = Depends(auth)):
        try:
            return cloud.rerun(me, run_id, rebuild)
        except SandboxError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ == "LabError":
                raise HTTPException(400, str(e)) from None
            raise

    @app.get("/tasks/{n}/code")
    def runs(n: int, me: dict = Depends(auth)):
        try:
            hub.tasks.get(me, n)                     # may this person see the task?
        except Exception as e:
            raise HTTPException(400, str(e)) from None
        return cloud.runs_of(n)
