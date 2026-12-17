"""Hugging Face Jobs: a notebook's cloud on its head's own Hugging Face account, for approved runs.

The head saves a Hugging Face token once (sealed in the vault, as Modal's is) and picks Hugging Face as the cloud. An
approved run then becomes one Job (huggingface.co/docs/huggingface_hub/guides/jobs), the size the head picked:

- The hub packs the run's code and files (the same staging a Modal run gets) and gives the Job a one-run address to
  fetch them from and to send its out/ files back to. Nothing goes through a Hugging Face repo.
- The Job installs the usual data packages and the run's own, runs the code under the run's time limit, and sends
  out/ back. Its log comes back live.
- Stop cancels the Job. Hugging Face bills the head's account by the minute; BouncingMoon shows an estimate.

Jobs always have the internet (Hugging Face can't turn it off), so a run there is recorded as one with internet, and
runs that call models (bm.model) stay on Modal, where the hub can hold the machine to itself.

The REST calls go through urllib: the huggingface_hub package is heavier than the four calls this needs. A test passes
its own `api` (FakeJobs in the tests) so nothing here needs the network to be checked.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Optional

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse

API = "https://huggingface.co"
KEY_NAME, KEY_HOST = "cloud-hf", "huggingface.co"
WHERE = "huggingface.co/settings/tokens (a fine-grained token with Jobs access; Jobs bill your account's credits)"
IMAGE = "python:3.12"                                            # CPU runs: build tools included, for any wheel that needs them
GPU_IMAGE = "pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime"      # GPU runs: CUDA and torch already in
SETUP_SECONDS = 900                     # the Job's own limit is the run's minutes plus this, for fetching and installing
POLL = 3.0                              # seconds between status reads
OUT_BYTES = 12 * 20 * 2**20 + 2**20     # what a Job may send back: FILES_MAX files of OUT_MAX each, and the tar's own bytes
DONE = ("COMPLETED", "CANCELED", "ERROR", "DELETED")
START_MARK = "[bm] running"             # what the Job prints before the code starts: the log before it is setup

# the machines a notebook's head picks from: Hugging Face's flavors (GET /api/jobs/hardware, read Dec 10 2026), with list
# prices a minute. One machine each; the multi-GPU flavors are left out until a run can use them.
FLAVORS = {
    "cpu-basic": {"label": "CPU Basic", "cpus": 2, "memory_gb": 16, "gpu": None, "vram": None, "per_minute": 0.000167},
    "cpu-upgrade": {"label": "CPU Upgrade", "cpus": 8, "memory_gb": 32, "gpu": None, "vram": None, "per_minute": 0.0005},
    "cpu-xl": {"label": "CPU XL", "cpus": 16, "memory_gb": 124, "gpu": None, "vram": None, "per_minute": 0.016667},
    "cpu-performance": {"label": "CPU Performance", "cpus": 32, "memory_gb": 256, "gpu": None, "vram": None, "per_minute": 0.031667},
    "t4-small": {"label": "T4 small", "cpus": 4, "memory_gb": 15, "gpu": "T4", "vram": 16, "per_minute": 0.006667},
    "t4-medium": {"label": "T4 medium", "cpus": 8, "memory_gb": 30, "gpu": "T4", "vram": 16, "per_minute": 0.01},
    "l4x1": {"label": "L4", "cpus": 8, "memory_gb": 30, "gpu": "L4", "vram": 24, "per_minute": 0.013333},
    "a10g-small": {"label": "A10G small", "cpus": 4, "memory_gb": 15, "gpu": "A10G", "vram": 24, "per_minute": 0.016667},
    "a10g-large": {"label": "A10G large", "cpus": 12, "memory_gb": 46, "gpu": "A10G", "vram": 24, "per_minute": 0.025},
    "l40sx1": {"label": "L40S", "cpus": 8, "memory_gb": 62, "gpu": "L40S", "vram": 48, "per_minute": 0.03},
    "a100-large": {"label": "A100", "cpus": 12, "memory_gb": 142, "gpu": "A100", "vram": 80, "per_minute": 0.041667},
    "rtx-pro-6000": {"label": "RTX PRO 6000", "cpus": 23, "memory_gb": 256, "gpu": "RTX PRO 6000", "vram": 96, "per_minute": 0.045833},
    "h200": {"label": "H200", "cpus": 23, "memory_gb": 256, "gpu": "H200", "vram": 141, "per_minute": 0.083333},
}
CPU_DEFAULT, GPU_DEFAULT = "cpu-upgrade", "t4-small"


def per_second(flavor: str) -> float:
    return FLAVORS.get(flavor, FLAVORS[CPU_DEFAULT])["per_minute"] / 60


def options() -> dict:
    """What the sheet offers for Hugging Face: its CPU machines and its GPU machines, each with its price an hour."""
    row = lambda k, f: {"id": k, "label": f["label"], "cpus": f["cpus"], "memory_gb": f["memory_gb"], "gpu": f["gpu"],
                        "vram": f["vram"], "per_hour": round(f["per_minute"] * 60, 2)}
    return {"cpus": [row(k, f) for k, f in FLAVORS.items() if not f["gpu"]],
            "gpus": [row(k, f) for k, f in FLAVORS.items() if f["gpu"]]}


# ---------------------------------------------------------------- the four calls
class HFError(Exception):
    pass


class Jobs:
    """Hugging Face's Jobs API, with one person's token."""
    def __init__(self, token: str):
        self.token = token

    def _call(self, method: str, path: str, body: Optional[dict] = None, timeout: float = 30):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                                              "User-Agent": "bouncingmoon-hub"})
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            words = ""
            try:
                words = json.loads(e.read().decode("utf-8", "replace")).get("error", "")
            except Exception:
                pass
            if e.code == 401:
                raise HFError("Hugging Face didn't accept the token. Make a new one at " + WHERE + ".") from None
            if e.code == 402:
                raise HFError("Hugging Face Jobs need credits on the account (huggingface.co/settings/billing).") from None
            if e.code == 403:
                raise HFError("The token can't run Jobs: give it Jobs access at huggingface.co/settings/tokens.") from None
            raise HFError(f"Hugging Face said {e.code}" + (f": {str(words)[:200]}" if words else ".")) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise HFError(f"Couldn't reach Hugging Face ({type(e).__name__}). Try again in a moment.") from None

    def whoami(self) -> str:
        with self._call("GET", "/api/whoami-v2") as r:
            return json.loads(r.read())["name"]

    def can_run_jobs(self, ns: str) -> None:
        """Lists the account's Jobs: a token without Jobs access is refused here (HFError), not at the first run."""
        with self._call("GET", f"/api/jobs/{ns}"):
            pass

    def create(self, ns: str, body: dict) -> str:
        with self._call("POST", f"/api/jobs/{ns}", body) as r:
            return json.loads(r.read())["id"]

    def stage(self, ns: str, job: str) -> tuple:
        """(stage, message): SCHEDULING, RUNNING, COMPLETED, CANCELED, ERROR or DELETED."""
        with self._call("GET", f"/api/jobs/{ns}/{job}") as r:
            s = json.loads(r.read()).get("status") or {}
        return s.get("stage") or "SCHEDULING", s.get("message")

    def cancel(self, ns: str, job: str) -> None:
        with self._call("POST", f"/api/jobs/{ns}/{job}/cancel", {}):
            pass

    def logs(self, ns: str, job: str):
        """Its log lines, as they come (server-sent events). Ends when the Job ends or the stream drops."""
        with self._call("GET", f"/api/jobs/{ns}/{job}/logs", timeout=60) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").rstrip("\n")
                if not line.startswith("data:"):
                    continue
                try:
                    text = json.loads(line[5:].strip()).get("data", "")
                except ValueError:
                    continue
                if text.startswith("===== Job started"):
                    continue
                yield text


def check(token: str) -> None:
    """The token works and its account can be named: a SandboxError says why not (never with the token in it)."""
    from .sandbox import SandboxError
    from .vault import scrub
    try:
        api = Jobs(token)
        api.can_run_jobs(api.whoami())
    except HFError as e:
        raise SandboxError(scrub(str(e), token)) from None


# ---------------------------------------------------------------- the hand-off: a run's files out to the Job, and back
def token_hash(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


class Handoff:
    """One run's bundle and what its Job sent back, under a random address that works only while the run does. After a
    hub restart the run is found again by its token's hash (the token itself is kept only by the Job): see reopen."""
    def __init__(self):
        self.runs: dict = {}
        self.lock = threading.Lock()

    def open(self, bundle: str, keep: Optional[str] = None) -> str:
        """keep: a file the Job's answer is also written to, so a new hub process still has it (see reopen)."""
        tok = secrets.token_urlsafe(32)
        with self.lock:
            self.runs[tok] = {"bundle": bundle, "out": None, "exit": None, "sent": threading.Event(), "taking": False,
                              "keep": keep}
        return tok

    def reopen(self, digest: str, bundle: Optional[str], keep: Optional[str] = None) -> str:
        """A run the old hub process opened: its Job's token works again, and an answer that reached the old process
        is read back from `keep`. Returns the key it is held under here."""
        key = "#" + digest
        h = {"bundle": bundle, "out": None, "exit": None, "sent": threading.Event(), "taking": False, "keep": keep}
        if keep and os.path.exists(keep):
            try:
                with open(keep, "rb") as f:
                    head, _, body = f.read().partition(b"\n")
                h["exit"] = int(head) if head.strip().lstrip(b"-").isdigit() else None
                h["out"] = body
                h["sent"].set()
            except OSError:
                pass
        with self.lock:
            self.runs[key] = h
        return key

    @staticmethod
    def kept(h: dict) -> None:
        """The answer, to disk before the run hears it arrived: written whole, then put in place."""
        if not h.get("keep"):
            return
        tmp = h["keep"] + ".part"
        with open(tmp, "wb") as f:
            f.write(("" if h["exit"] is None else str(h["exit"])).encode() + b"\n" + (h["out"] or b""))
        os.replace(tmp, h["keep"])

    def _key(self, tok: str) -> str:
        return tok if tok in self.runs or tok.startswith("#") else "#" + token_hash(tok)

    def get(self, tok: str) -> Optional[dict]:
        with self.lock:
            return self.runs.get(self._key(tok))

    def take(self, tok: str) -> Optional[dict]:
        """The one answer a run gets: the first upload holds it while it streams, a second is refused."""
        with self.lock:
            h = self.runs.get(self._key(tok))
            if not h or h["taking"] or h["sent"].is_set():
                return None
            h["taking"] = True
            return h

    def close(self, tok: str) -> None:
        with self.lock:
            self.runs.pop(self._key(tok), None)


HANDOFF = Handoff()

# what the Job runs: fetch the bundle, install, run the code under its limit, send out/ back. Standard library only, so
# it works in any Python image. BM_WORK is /work in a Job (a test points it at a temporary folder).
BOOT = r'''
import io, os, subprocess, sys, tarfile, time, urllib.error, urllib.request
hub, run, work = os.environ["BM_HUB"], os.environ["BM_RUN"], os.environ.get("BM_WORK", "/work")
os.makedirs(os.path.join(work, "out"), exist_ok=True)
ask = lambda path, **kw: urllib.request.Request(f"{hub}/cloud/hf/{path}", headers={"X-BM-Run": run, **kw.pop("headers", {})}, **kw)
for i in range(12):                     # the hub may be restarting (a deploy): it comes back within minutes
    try:
        with urllib.request.urlopen(ask("bundle"), timeout=900) as r, open(os.path.join(work, ".bundle.tar"), "wb") as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
        break
    except Exception as e:
        if i == 11:
            raise
        print(f"[bm] couldn't fetch the run's files yet ({type(e).__name__})", file=sys.stderr, flush=True)
        time.sleep(min(30, 5 * (i + 1)))
with tarfile.open(os.path.join(work, ".bundle.tar")) as t:
    try:
        t.extractall(work, filter="data")
    except TypeError:
        t.extractall(work)
os.remove(os.path.join(work, ".bundle.tar"))
pk = [p for p in os.environ.get("BM_PACKAGES", "").split("\n") if p.strip()]
if pk:
    t0 = time.time()
    p = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "--root-user-action=ignore", *pk],
                       capture_output=True, text=True)
    print(f"[bm] installed {len(pk)} packages in {time.time() - t0:.0f}s" if p.returncode == 0 else
          "[bm] some packages didn't install:\n" + p.stderr[-2000:], flush=True)
print("[bm] running", flush=True)
try:
    code = subprocess.run([sys.executable, "-u", os.path.join(work, "cell.py")], cwd=work, timeout=int(os.environ["BM_SECONDS"])).returncode
except subprocess.TimeoutExpired:
    code = 124
except Exception as e:
    print(f"[bm] couldn't start the code: {e}", file=sys.stderr, flush=True)
    code = 1
buf, out = io.BytesIO(), os.path.join(work, "out")
with tarfile.open(fileobj=buf, mode="w:gz") as t:
    for n in sorted(os.listdir(out))[:12]:
        p = os.path.join(out, n)
        if os.path.isfile(p) and os.path.getsize(p) <= 20 * 2**20:
            t.add(p, arcname=n)
req = ask("out", data=buf.getvalue(), method="POST", headers={"X-BM-Exit": str(code), "Content-Type": "application/gzip"})
for i in range(14):                      # through a hub restart too: about seven minutes in all
    try:
        urllib.request.urlopen(req, timeout=300).read()
        break
    except urllib.error.HTTPError as e:
        if e.code == 409:                    # it arrived already (the answer to an earlier try was lost)
            break
        print(f"[bm] couldn't send the out/ files yet ({e.code})", file=sys.stderr, flush=True)
        time.sleep(min(30, 5 * (i + 1)))
    except Exception as e:
        print(f"[bm] couldn't send the out/ files yet ({type(e).__name__})", file=sys.stderr, flush=True)
        time.sleep(min(30, 5 * (i + 1)))
else:
    print("[bm] the out/ files never reached the hub", file=sys.stderr, flush=True)
    sys.exit(code or 1)
sys.exit(code)
'''


def unpack(blob) -> list:
    """out/ as a machine sent it back (a .tar.gz): [(name, bytes)], within the cloud's limits (Jobs and Lambda alike)."""
    from .sandbox import FILES_MAX, OUT_MAX
    if not blob:
        return []
    files, seen, total = [], 0, 0
    try:                                          # a stream, member by member: never more than one file in memory,
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r|gz") as t:      # and it stops at the limits
            for m in t:
                seen += 1
                total += max(0, m.size)
                if seen > FILES_MAX * 2 or total > FILES_MAX * OUT_MAX or len(files) >= FILES_MAX:
                    break
                name = os.path.basename(m.name)
                if m.isfile() and name and name == m.name and 0 < m.size <= OUT_MAX:
                    f = t.extractfile(m)
                    files.append((name, f.read(OUT_MAX + 1)[:OUT_MAX]))
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return files
    return files


class HFBox:
    """One Hugging Face Job for one approved run, in the shape sandbox.ModalBox has: files go into a folder here, the
    code runs as a Job, out/ comes back. `api`: Jobs (a test passes its own); `hub_url`: where the Job reaches the hub."""
    def __init__(self, token: str, flavor: str = CPU_DEFAULT, gpu: bool = False, packages: tuple = (), seconds: int = 600,
                 hub_url: Optional[str] = None, api=None, handoff: Handoff = HANDOFF, workdir: Optional[str] = None):
        from .sandbox import PACKAGES, SandboxError
        if not hub_url:
            raise SandboxError("This hub has no public https address (RELAY_PUBLIC_URL), so Hugging Face can't fetch the run's files.")
        self.token, self.flavor, self.gpu, self.seconds = token, flavor, gpu, seconds
        self.packages = tuple(p for p in PACKAGES + tuple(packages) if not (gpu and p.lower() == "torch"))   # the GPU image has torch
        self.hub_url, self.api, self.handoff = hub_url.rstrip("/"), api or Jobs(token), handoff
        if workdir:                                 # the hub's volume: a new hub process can still hand the Job its files
            os.makedirs(workdir, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="relay-hf-", dir=workdir)
        os.makedirs(os.path.join(self.dir, "out"), exist_ok=True)
        self.tok: Optional[str] = None
        self.ns = self.job = None
        self.on_start = None                        # called with the Job's record once it exists: a restart reaches it again

    @classmethod
    def attach(cls, token: str, rec: dict, seconds: int, api=None, handoff: Handoff = HANDOFF) -> "HFBox":
        """The Job of a run the old hub process started, from its record (on_start's): its token works here again, and
        its bundle is still on the volume if the Job hasn't fetched it yet. Raises when the record is incomplete or
        Hugging Face doesn't know the Job."""
        if not (rec.get("job") and rec.get("ns") and rec.get("handoff")):
            raise HFError("No Job recorded.")
        box = cls.__new__(cls)
        box.token, box.seconds, box.gpu = token, seconds, False
        box.api, box.handoff = api or Jobs(token), handoff
        box.ns, box.job, box.on_start = rec["ns"], rec["job"], None
        box.dir = rec.get("dir") or ""
        box.api.stage(box.ns, box.job)              # it exists, and the token still reaches it
        bundle = rec.get("bundle") if rec.get("bundle") and os.path.exists(rec["bundle"]) else None
        box.tok = handoff.reopen(rec["handoff"], bundle, keep=(box.dir + ".out") if box.dir else None)
        return box

    def tool(self, name: str, text: str) -> None:
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)

    def put(self, name: str, data: bytes) -> None:
        os.makedirs(os.path.join(self.dir, "data"), exist_ok=True)
        with open(os.path.join(self.dir, "data", name), "wb") as f:
            f.write(data)

    def put_file(self, rel: str, path: str) -> None:
        dest = os.path.join(self.dir, "data", *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            os.link(path, dest)                     # the same disk: no copy of a large file
        except OSError:
            import shutil
            shutil.copyfile(path, dest)

    def remove_tree(self, rel: str) -> None:
        import shutil
        shutil.rmtree(os.path.join(self.dir, "data", *rel.split("/")), ignore_errors=True)

    def _bundle(self, code: str) -> str:
        with open(os.path.join(self.dir, "cell.py"), "w") as f:
            f.write(code)
        path = self.dir + ".tar"
        with tarfile.open(path, "w") as t:
            for n in sorted(os.listdir(self.dir)):
                t.add(os.path.join(self.dir, n), arcname=n)
        return path

    def run(self, code: str, seconds: int, stop=None, out=None) -> dict:
        from .vault import scrub
        try:
            bundle = self._bundle(code)
            self.tok = self.handoff.open(bundle, keep=self.dir + ".out")
            self.ns = self.api.whoami()
            self.job = self.api.create(self.ns, {
                "dockerImage": GPU_IMAGE if self.gpu else IMAGE, "flavor": self.flavor,
                "command": ["python", "-c", BOOT], "arguments": [],
                "environment": {"BM_HUB": self.hub_url, "BM_SECONDS": str(int(seconds)), "BM_PACKAGES": "\n".join(self.packages),
                                "PYTHONUNBUFFERED": "1"},
                "secrets": {"BM_RUN": self.tok},
                "timeoutSeconds": int(seconds) + SETUP_SECONDS})
        except Exception as e:
            return {"stdout": "", "stderr": f"Hugging Face couldn't start the Job: {scrub(str(e), self.token)[:300]}", "exit_code": -1}
        if self.on_start:
            try:
                self.on_start({"job": self.job, "ns": self.ns, "handoff": token_hash(self.tok), "bundle": bundle, "dir": self.dir})
            except Exception as e:                  # a Job no record names: a restart couldn't reach it, so it never runs
                try:
                    self.api.cancel(self.ns, self.job)
                except Exception:
                    pass
                return {"stdout": "", "stderr": f"The hub couldn't record the Job, so it was cancelled: {scrub(str(e), self.token)[:200]}",
                        "exit_code": -1}
        return self._follow(seconds, seconds + SETUP_SECONDS + 600, stop, out, 0)

    def follow(self, left: int, stop=None, out=None, sent: int = 0) -> dict:
        """A Job picked up after a hub restart: its log from where the run's log stopped (`sent` bytes of its output
        already there), then its out/ files, as run would have."""
        return self._follow(self.seconds, left + SETUP_SECONDS + 600, stop, out, sent)

    def _follow(self, seconds: int, within: float, stop, out, skip: int) -> dict:
        from .vault import scrub
        lines, seen, stopped, started = [], [0], False, [False]
        gone = [skip]                               # bytes of the code's output already in the run's log
        reading = threading.Event()
        def read_logs():                            # the log, live; a dropped stream is read again, past what came before
            while not reading.is_set():
                n = 0
                try:
                    for text in self.api.logs(self.ns, self.job):
                        n += 1
                        if n <= seen[0]:
                            continue
                        seen[0] = n
                        if not started[0] and text.strip() == START_MARK:
                            started[0] = True
                            continue
                        if not started[0] and not text.startswith("[bm]"):
                            continue                # setup (fetching, installing): only its own [bm] lines are shown
                        size = len((text + "\n").encode("utf-8"))
                        if gone[0] >= size:         # in the log already, before the hub restarted
                            gone[0] -= size
                            continue
                        gone[0] = 0
                        if not started[0]:
                            (out or (lambda _t: None))(text + "\n")
                            continue
                        lines.append(text)
                        if out:
                            out(text + "\n")
                except Exception:
                    pass
                if reading.wait(POLL):
                    return
        t = threading.Thread(target=read_logs, daemon=True, name="relay-hf-logs")
        t.start()
        stage, msg = "SCHEDULING", None
        deadline, lost = time.time() + within, False    # past its own timeout and then some
        try:
            while True:
                if stop and stop():
                    stopped = True
                if stopped or time.time() > deadline:
                    try:                              # again each time round, until Hugging Face has it
                        self.api.cancel(self.ns, self.job)
                    except Exception:
                        pass
                try:
                    stage, msg = self.api.stage(self.ns, self.job)
                except Exception:
                    pass
                if stage in DONE:
                    break
                if time.time() > deadline + 120:      # Hugging Face stopped answering: the run ends here, said plainly
                    lost = True
                    break
                time.sleep(POLL)
            h = self.handoff.get(self.tok) or {}
            if stage == "COMPLETED" or h.get("exit") is not None:
                h.get("sent") and h["sent"].wait(30)   # its out/ files arrive just before it ends
        finally:
            time.sleep(min(POLL, 1.0))
            reading.set()
            t.join(5)
        h = self.handoff.get(self.tok) or {}
        code_ = h.get("exit")
        err = ""
        if stopped:
            code_, err = -15, "[Stopped.]"
        elif lost:
            code_, err = -1, "Hugging Face stopped answering about the Job, so the hub ended the run (and asked Hugging Face to cancel it)."
        elif code_ is None:                           # no answer from the Job: its out/ files and exit code never came back
            code_ = -1
            err = ("The Job finished, but its out/ files never reached the hub." if stage == "COMPLETED"
                   else f"The Job ended {stage.lower()}" + (f": {scrub(str(msg), self.token)[:300]}" if msg else "."))
        if code_ == 124:
            err += f"\n[Stopped at the {seconds // 60}-minute limit for one run.]"
        return {"stdout": "\n".join(lines) + ("\n" if lines else ""), "stderr": err, "exit_code": code_, "stopped": stopped,
                "streamed": bool(out)}

    def outputs(self) -> list:
        h = self.handoff.get(self.tok) if self.tok else None
        return unpack(h.get("out") if h else None)

    def close(self) -> None:
        import shutil
        if self.job and self.ns:
            try:
                if self.api.stage(self.ns, self.job)[0] not in DONE:
                    self.api.cancel(self.ns, self.job)
            except Exception:
                pass
        if self.tok:
            self.handoff.close(self.tok)
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
            for end in (".tar", ".out", ".out.part"):
                try:
                    os.remove(self.dir + end)
                except OSError:
                    pass


def run_token(request: Request) -> str:
    """The run's token from its header. A key a reopened run is held under (#...) is the hub's own, never a token."""
    tok = request.headers.get("x-bm-run", "")
    return "" if not tok or tok.startswith("#") else tok


def mount(app, handoff: Handoff = HANDOFF, prefix: str = "/cloud/hf") -> None:
    """The two addresses a Job uses: its bundle, and its out/ files back. The run's random token, in a header (never in
    the path, which access logs keep), is the only key, and it works only while its run does. `prefix`: a Lambda Labs
    machine uses the same two under /cloud/lambda (lambdacloud.py); its bundle may not be packed yet (409: ask again)."""
    @app.get(f"{prefix}/bundle")
    def bundle(request: Request):
        h = handoff.get(run_token(request))
        if not h:
            raise HTTPException(404, "No such run.")
        h["seen"] = h.get("seen") or time.time()     # the machine reached the hub: it booted
        if not h["bundle"]:
            raise HTTPException(409, "Not packed yet: ask again in a moment.")
        if not os.path.exists(h["bundle"]):
            raise HTTPException(404, "No such run.")
        return FileResponse(h["bundle"], media_type="application/x-tar")

    @app.post(f"{prefix}/out")
    async def sent(request: Request):
        tok = run_token(request)
        known = handoff.get(tok)
        if not known:
            raise HTTPException(404, "No such run.")
        h = handoff.take(tok)
        if not h:                                     # 409: it has it, so stop; 503: one is arriving now, so ask again
            if known["sent"].is_set():
                raise HTTPException(409, "Already sent.")
            raise HTTPException(503, "Another upload of it is arriving: try again in a moment.")
        body, n = bytearray(), 0
        try:
            async for chunk in request.stream():
                n += len(chunk)
                if n > OUT_BYTES:
                    raise HTTPException(413, "Too much: out/ holds at most 12 files of 20 MB.")
                body += chunk
        except BaseException:
            h["taking"] = False                       # it never arrived: the Job may try again
            raise
        try:
            code = int(request.headers.get("x-bm-exit", ""))
        except ValueError:
            code = None
        h["out"], h["exit"] = bytes(body), code
        try:
            handoff.kept(h)
        except OSError:
            h["taking"], h["out"], h["exit"] = False, None, None
            raise HTTPException(503, "The hub couldn't keep it: try again in a moment.") from None
        h["sent"].set()
        return {"ok": True}
