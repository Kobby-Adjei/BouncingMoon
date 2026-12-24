"""Lambda Labs: a notebook's approved runs on GPU machines in its head's own Lambda Cloud account.

The head saves one Lambda API key in Keys (sealed in the vault, as Modal's and Hugging Face's are) and picks Lambda Labs
in Where code runs, with the GPUs a run may get, in order. An approved run then:

- gets a machine of the first of those GPUs Lambda has free (the next when one is sold out; Modal when all are, said in
  the run). Its price an hour is Lambda's own, read from the API when it starts, and shown before the OK (GET /cloud/lambda);
- boots with lambdaboot.py as its cloud-init user_data: the machine fetches the run's code and files from the hub with a
  one-run token, runs it sealed in Docker (no network unless approved with it, as a connected runner does), and sends
  its output and out/ back. The person's key never leaves the hub;
- is ended (terminated) by the hub when the run finishes, fails or is stopped, and in any case at its deadline: the run's
  minutes plus setup. Lambda has no lifetime limit of its own, and an OS shutdown keeps billing, so the hub holds the
  deadline. Every machine launched is recorded before the launch (lambda_machines), and a watchdog ends any machine
  with no live run: after a hub restart, after a launch whose answer was lost (found by its tag), past its deadline.

Three calls do it (instance types, launch, terminate), plus reading an instance and the account's SSH keys, through
urllib. SkyPilot does this and much more, but it is a heavy dependency (its own state, cloud SDKs, a controller) for a
hub that needs five REST calls; this file is the small part of it the hub uses. A test passes its own `api` (a fake
Lambda) so nothing here needs the network to be checked.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Optional

from fastapi import HTTPException, Request

from . import hfjobs

API = "https://cloud.lambda.ai/api/v1"
KEY_NAME, KEY_HOST = "cloud-lambda", "cloud.lambda.ai"
WHERE = "cloud.lambda.ai → API keys (Lambda bills your account by the minute while a machine is on)"
SSH_KEY = "bouncingmoon-hub"          # Lambda requires one on every launch: made by Lambda, its private half never kept
TAG = "bouncingmoon"                  # every machine carries its hub and record: <hub id>-<row>
SETUP_SECONDS = 900                   # booting, Docker if missing, the image, packages: on top of the run's own minutes
BOOT_SECONDS = 900                    # a machine that hasn't reached the hub by then is ended
LAUNCH_GRACE = 600                    # a launch with no answer: the watchdog looks for its machine this long
POLL = 5.0                            # seconds between reads of the machine while a run goes
WATCH_EVERY = 60.0                    # the watchdog's round
CACHE_SECONDS = 60                    # instance types and prices, per key
DEFAULT_TYPES = ("gpu_1x_a10",)
TYPES_MAX = 6
# the GPUs offered: one each of A10, A6000, A100 and H100 (Lambda's variants of them too, such as _sxm4 or _pcie)
TYPE_RE = re.compile(r"^gpu_1x_(a10|a6000|a100|h100)(_[a-z0-9_]{1,30})?$")
ALIVE = ("booting", "active", "unhealthy")
START_MARK = "[bm] running"
LOG_MAX = 4 * 2**20                   # log text waiting for the hub to read it, per run (past it: its end and its METRIC lines)


class LambdaError(Exception):
    def __init__(self, words: str, code: str = ""):
        super().__init__(words)
        self.code = code


class Refused(LambdaError):
    """The key itself: wrong, revoked, or its account inactive. Keys marks it."""


class SoldOut(LambdaError):
    def __init__(self, tried: list):
        super().__init__("GPUs sold out on Lambda: " + ", ".join(tried) + ".", "instance-operations/launch/insufficient-capacity")
        self.tried = tried


# ---------------------------------------------------------------- the calls
class Lambda:
    """Lambda Cloud's API (docs.lambda.ai/api/cloud), with one person's key."""
    def __init__(self, token: str):
        self.token = token

    def _call(self, method: str, path: str, body: Optional[dict] = None, timeout: float = 30):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                                              "Accept": "application/json", "User-Agent": "bouncingmoon-hub"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}").get("data")
        except urllib.error.HTTPError as e:
            err = {}
            try:
                err = json.loads(e.read().decode("utf-8", "replace")).get("error") or {}
            except Exception:
                pass
            raise said(e.code, str(err.get("code") or ""), str(err.get("message") or "")) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise LambdaError(f"Couldn't reach Lambda ({type(e).__name__}). Try again in a moment.", "unreachable") from None

    def types(self) -> dict:
        return self._call("GET", "/instance-types") or {}

    def launch(self, body: dict) -> str:
        return (self._call("POST", "/instance-operations/launch", body, timeout=60) or {})["instance_ids"][0]

    def instance(self, iid: str) -> dict:
        return self._call("GET", f"/instances/{iid}") or {}

    def instances(self) -> list:
        return self._call("GET", "/instances") or []

    def terminate(self, ids: list) -> None:
        self._call("POST", "/instance-operations/terminate", {"instance_ids": list(ids)})

    def ssh_keys(self) -> list:
        return [k.get("name") for k in self._call("GET", "/ssh-keys") or []]

    def add_ssh_key(self, name: str) -> None:
        self._call("POST", "/ssh-keys", {"name": name})     # Lambda makes the pair; its private half is dropped here


def said(status: int, code: str, message: str) -> LambdaError:
    """Lambda's error, in words (its codes, never its messages, decide: docs.lambda.ai/api/cloud#errors)."""
    if status == 401 or code == "global/invalid-api-key":
        return Refused("Lambda didn't accept the key. Make a new one at cloud.lambda.ai → API keys.", code)
    if code == "global/account-inactive":
        return Refused("Lambda says the account isn't active. Check billing at cloud.lambda.ai.", code)
    if code == "instance-operations/launch/insufficient-capacity":
        return SoldOut([])
    if code == "global/quota-exceeded":
        return LambdaError("Lambda says the account reached its limit of machines. Ask Lambda to raise it, or end one.", code)
    if status == 429 or code == "global/rate-limited":
        return LambdaError("Lambda asked BouncingMoon to slow down. Try again in a minute.", code)
    if status == 404 or code in ("global/object-does-not-exist", "global/not-found"):
        return LambdaError("Lambda has no such machine.", code or "global/not-found")
    if status == 403:
        return Refused("Lambda refused the key here. Check it at cloud.lambda.ai → API keys.", code)
    return LambdaError(f"Lambda said {status}" + (f" ({code})" if code else "") + ".", code)


def api_for(token: str):
    return Lambda(token)                  # read at call time: a test swaps lambdacloud.Lambda for its fake


def check(token: str) -> None:
    """The key works (it can list machine types): a SandboxError says why not, never with the key in it."""
    from .sandbox import SandboxError
    from .vault import scrub
    try:
        api_for(token).types()
    except LambdaError as e:
        raise SandboxError(scrub(str(e), token)) from None


# ---------------------------------------------------------------- machine types and their prices, from the API
_cache: dict = {}
_cache_lock = threading.Lock()


def label_of(tid: str, desc: Optional[str] = None) -> str:
    """1× A100 (40 GB SXM4): Lambda's own description, else made from the type's name (gpu_1x_a100_sxm4)."""
    if desc:
        return re.sub(r"^(\d+)x ", lambda m: f"{m.group(1)}× ", desc)
    m = re.match(r"^gpu_(\d+)x_(.+)$", tid or "")
    return f"{m.group(1)}× {m.group(2).replace('_', ' ').upper()}" if m else str(tid)


def types_of(token: str, fresh: bool = False) -> list:
    """Lambda's machine types for this key, cheapest first: name, label, GPUs, price an hour, and where they are free
    now. Read from the API, kept a minute. Only x86 machines (the run images are x86) with GPUs."""
    k = hashlib.sha256(token.encode()).hexdigest()
    with _cache_lock:
        hit = _cache.get(k)
        if hit and not fresh and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
    raw = api_for(token).types()
    out = []
    for tid, v in raw.items():
        t = (v or {}).get("instance_type") or {}
        spec = t.get("specs") or {}
        if not spec.get("gpus") or t.get("architecture", "x86_64") != "x86_64" or not TYPE_RE.match(tid):
            continue
        out.append({"id": tid, "label": label_of(tid, t.get("description")), "gpu": t.get("gpu_description") or "", "gpus": spec.get("gpus"),
                    "vcpus": spec.get("vcpus"), "memory_gb": spec.get("memory_gib"), "storage_gb": spec.get("storage_gib"),
                    "per_hour": round((t.get("price_cents_per_hour") or 0) / 100, 2),
                    "regions": [r.get("name") for r in v.get("regions_with_capacity_available") or [] if r.get("name")]})
    out.sort(key=lambda t: (t["per_hour"], t["id"]))
    for t in out:
        t["available"] = bool(t["regions"])
    with _cache_lock:
        _cache[k] = (time.time(), out)
    return out


def modal_gpu(gpu_desc: str) -> Optional[str]:
    """The Modal GPU nearest a Lambda one, for a run that falls back to Modal when Lambda is sold out."""
    d = (gpu_desc or "").upper()
    for want, modal in (("B200", "B200"), ("H200", "H200"), ("H100", "H100"), ("A100", None), ("L40S", "L40S"),
                        ("A6000", "L40S"), ("RTX 6000", "L40S"), ("A10", "A10"), ("V100", "T4")):
        if want in d:
            return modal or ("A100-80GB" if "80" in d else "A100-40GB")
    return None


# ---------------------------------------------------------------- the hand-off: the run's files out, its log and out/ back
class Handoff(hfjobs.Handoff):
    """hfjobs' hand-off, plus the machine's log (Lambda has no log API: the machine posts it) and when it first
    reached the hub. A run's bundle can be packed after its machine is asked for, so the two overlap."""
    def open(self, bundle: Optional[str] = None, keep: Optional[str] = None) -> str:
        tok = super().open(bundle, keep)
        with self.lock:
            self.runs[tok].update({"log": [], "log_bytes": 0, "log_base": 0, "seen": None})
        return tok

    def reopen(self, digest: str, bundle: Optional[str], keep: Optional[str] = None, seen: Optional[float] = None) -> str:
        key = super().reopen(digest, bundle, keep)
        with self.lock:
            self.runs[key].update({"log": [], "log_bytes": 0, "log_base": 0, "seen": seen})
        return key

    def packed(self, tok: str, bundle: str) -> None:
        with self.lock:
            if self._key(tok) in self.runs:
                self.runs[self._key(tok)]["bundle"] = bundle

    def add_log(self, tok: str, text: str) -> bool:
        """A part of the machine's log, kept until the hub reads it (log_since). A backlog past LOG_MAX (nobody read it
        for a long while) keeps its end and every METRIC line of the part cut, so no number is lost on the way in."""
        with self.lock:
            h = self.runs.get(self._key(tok))
            if not h:
                return False
            h["seen"] = h["seen"] or time.time()
            h["log"].append(text)
            h["log_bytes"] += len(text)
            if h["log_bytes"] > LOG_MAX:
                from .experiments import cut_log
                kept = cut_log("".join(h["log"]), LOG_MAX)
                h["log_base"] += len(h["log"]) - 1       # one part now stands for them all
                h["log"], h["log_bytes"] = [kept], len(kept)
            return True

    def log_since(self, tok: str, i: int) -> tuple:
        """The parts from the i-th on, and where the next read starts. What's read is let go: one reader follows a run."""
        with self.lock:
            h = self.runs.get(self._key(tok))
            if not h:
                return [], i
            start = max(0, i - h["log_base"])
            got, end = h["log"][start:], h["log_base"] + len(h["log"])
            h["log_base"], h["log"], h["log_bytes"] = end, [], 0
            return got, end


HANDOFF = Handoff()


def mount(app, handoff: Handoff = HANDOFF) -> None:
    """The machine's three addresses: its bundle and out/ (hfjobs' own, under /cloud/lambda), and its log."""
    hfjobs.mount(app, handoff, prefix="/cloud/lambda")

    @app.post("/cloud/lambda/log")
    async def log(request: Request):
        tok = hfjobs.run_token(request)
        if not handoff.get(tok):
            raise HTTPException(404, "No such run.")
        body = await request.body()
        if len(body) > 256 * 1024:
            raise HTTPException(413, "Send the log in smaller parts.")
        handoff.add_log(tok, body.decode("utf-8", "replace"))
        return {"ok": True}


def user_data(env: dict) -> str:
    """The launch's cloud-init user data: the run's settings, then lambdaboot.py as it is (gzipped: cloud user data is
    often capped at 16 KB, and the script alone is near that in base64), run once by root."""
    import gzip
    src = gzip.compress(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "lambdaboot.py"), "rb").read(), mtime=0)
    q = lambda v: "'" + str(v).replace("'", "'\"'\"'") + "'"
    lines = ["#!/bin/bash", "# BouncingMoon: one approved run on this machine. The hub ends the machine when the run ends.",
             'export BM_HOME="${BM_HOME:-/opt/bm}"', 'export BM_DOCKER="${BM_DOCKER:-docker}"']
    lines += [f"export {k}={q(v)}" for k, v in env.items()]
    lines += ['mkdir -p "$BM_HOME" && chmod 700 "$BM_HOME"',
              f'echo {base64.b64encode(src).decode()} | base64 -d | gunzip > "$BM_HOME/boot.py"',
              'exec python3 "$BM_HOME/boot.py" > "$BM_HOME/boot.log" 2>&1']
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- every machine launched, and the watchdog
SCHEMA = """
CREATE TABLE IF NOT EXISTS lambda_machines(
  id INTEGER PRIMARY KEY AUTOINCREMENT, experiment TEXT, owner TEXT NOT NULL, key TEXT, instance TEXT, type TEXT, label TEXT,
  region TEXT, per_hour REAL, created REAL NOT NULL, launched REAL, deadline REAL NOT NULL, ended REAL, why TEXT);
CREATE INDEX IF NOT EXISTS lambda_machines_open ON lambda_machines(ended);
CREATE TABLE IF NOT EXISTS lambda_hub(id TEXT NOT NULL);
"""


class Watch:
    """The record of every Lambda machine this hub launched, and the watchdog that ends any with no live run.

    A row is written before the launch (so a launch whose answer is lost is still looked for) and closed when Lambda
    says the machine is gone. `live`: rows whose run is going in this process; after a restart there are none, so the
    first round ends every machine the old process left on."""
    TABLE, SCHEMA, NAME = "lambda_machines", SCHEMA, "lambda"    # sshbox.Watch keeps its own runs the same way

    def __init__(self, store, now, vault):
        self.store, self.now, self.vault = store, now, vault
        self.live: set = set()
        self.lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None
        with store.tx() as c:
            for stmt in self.SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            row = c.execute("SELECT id FROM lambda_hub").fetchone()
            if not row:
                c.execute("INSERT INTO lambda_hub(id) VALUES (?)", (secrets.token_hex(4),))
                row = c.execute("SELECT id FROM lambda_hub").fetchone()
            self.hub_id = row["id"]

    def tag(self, row: int) -> str:
        return f"{self.hub_id}-{row}"

    def begin(self, owner: str, key: Optional[str], experiment: Optional[str], lives: float) -> int:
        now = self.now()
        with self.store.tx() as c:
            row = c.execute(f"INSERT INTO {self.TABLE}(experiment, owner, key, created, deadline) VALUES (?,?,?,?,?)",
                            (experiment, owner, key, now, now + lives)).lastrowid
        with self.lock:
            self.live.add(row)
        self.ensure()
        return row

    def launched(self, row: int, instance: str, t: dict, region: str) -> None:
        with self.store.tx() as c:
            c.execute(f"UPDATE {self.TABLE} SET instance=?, type=?, label=?, region=?, per_hour=?, launched=? WHERE id=?",
                      (instance, t["id"], t["label"], region, t["per_hour"], self.now(), row))

    def ended(self, row: int, why: str) -> None:
        with self.store.tx() as c:
            c.execute(f"UPDATE {self.TABLE} SET ended=?, why=? WHERE id=? AND ended IS NULL", (self.now(), why, row))

    def adopt(self, row: int) -> None:
        """A machine the old hub process launched whose run goes on here (after a restart): not the watchdog's."""
        with self.lock:
            self.live.add(row)

    def release(self, row: int) -> None:
        """Its run is over in this process: a machine still on is the watchdog's from here."""
        with self.lock:
            self.live.discard(row)

    def row(self, row: int):
        with self.store.ro() as c:
            return c.execute(f"SELECT * FROM {self.TABLE} WHERE id=?", (row,)).fetchone()

    def open_rows(self) -> list:
        with self.store.ro() as c:
            return c.execute(f"SELECT * FROM {self.TABLE} WHERE ended IS NULL ORDER BY id").fetchall()

    def secret(self, r) -> Optional[str]:
        if r["key"]:
            s = self.vault.held_named(r["owner"], r["key"])[0]
            if s:
                return s
        return self.vault.ai_key(r["owner"], KEY_NAME)

    def sweep(self) -> int:
        """One round: every machine of this hub's with no live run, or past its deadline, is terminated. Returns how many."""
        rows = self.open_rows()
        if not rows:
            return 0
        now, ended = self.now(), 0
        with self.lock:
            live = set(self.live)
        by_key: dict = {}
        for r in rows:
            by_key.setdefault((r["owner"], r["key"]), []).append(r)
        for (owner, _), group in by_key.items():
            token = self.secret(group[0])
            if not token:
                for r in group:
                    if r["id"] not in live and r["why"] is None:
                        with self.store.tx() as c:
                            c.execute("UPDATE lambda_machines SET why=? WHERE id=?", (
                                "The Lambda key was removed, so BouncingMoon can't end this machine: end it at cloud.lambda.ai.", r["id"]))
                continue
            api = api_for(token)
            try:
                listing = api.instances()
            except LambdaError:
                continue                              # next round
            on = {i.get("id"): i for i in listing if i.get("status") in ALIVE}
            mine = {}                                 # row -> machines on with its tag (or name)
            for i in on.values():
                t = tag_of(i)
                if t and t.startswith(self.hub_id + "-") and t[len(self.hub_id) + 1:].isdigit():
                    mine.setdefault(int(t[len(self.hub_id) + 1:]), set()).add(i["id"])
            for r in group:
                if r["id"] in live and now < r["deadline"]:
                    continue
                ids = set(mine.pop(r["id"], set())) | ({r["instance"]} if r["instance"] in on else set())
                why = "past its deadline" if now >= r["deadline"] else "no live run"
                if ids:
                    try:
                        api.terminate(sorted(ids))
                    except LambdaError as e:
                        if e.code not in ("global/object-does-not-exist", "global/not-found"):
                            continue
                    self.ended(r["id"], f"Ended by the watchdog: {why}.")
                    ended += 1
                elif r["instance"] or now - r["created"] > LAUNCH_GRACE:
                    self.ended(r["id"], f"Gone at Lambda ({why}).")
            # machines of this hub's whose rows are closed or unknown, still on: ended too, unless their run is live
            stray = sorted(i for row, ids in mine.items() if row not in live for i in ids)
            if stray:
                try:
                    api.terminate(stray)
                    ended += len(stray)
                except LambdaError:
                    pass
        return ended

    def ensure(self) -> None:
        """The watchdog runs while any machine is on or being started, and stops by itself after."""
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self._loop, daemon=True, name=f"relay-{self.NAME}-watch")
            self.thread.start()

    def _loop(self) -> None:
        first = True
        while True:
            time.sleep(min(5.0, WATCH_EVERY) if first else WATCH_EVERY)
            first = False
            try:
                self.sweep()
            except Exception as e:
                print(f"[relay] {self.NAME} watchdog: {type(e).__name__}", flush=True)
            with self.lock:
                busy = bool(self.live)
            try:
                if not busy and not self.open_rows():
                    with self.lock:
                        self.thread = None
                    return
            except Exception:
                pass


def tag_of(i: dict) -> Optional[str]:
    for t in i.get("tags") or []:
        if t.get("key") == TAG:
            return str(t.get("value") or "")
    name = i.get("name") or ""
    return name[3:] if name.startswith("bm-") else None


# ---------------------------------------------------------------- one machine for one approved run
class LambdaBox:
    """One Lambda machine for one approved run, in the shape sandbox.ModalBox has. Asked for when the box is made, so it
    boots while the lab's files go into a folder here; run() packs them, the machine fetches them, runs the code, and
    sends back its log and out/; close() ends the machine. Raises SoldOut when none of `types` is free (the caller
    falls back to Modal) and Refused when Lambda refuses the key."""
    def __init__(self, token: str, network: bool = False, seconds: int = 600, packages: tuple = (), gpu: Optional[str] = None,
                 env: Optional[dict] = None, hosts: Optional[list] = None, cpus: Optional[int] = None, memory_gb: Optional[int] = None, *,
                 types: tuple = DEFAULT_TYPES, hub_url: Optional[str] = None, watch: Optional[Watch] = None, owner: str = "",
                 key: Optional[str] = None, experiment: Optional[str] = None, handoff: Handoff = HANDOFF,
                 workdir: Optional[str] = None):
        from .sandbox import PACKAGES, SandboxError
        if hosts:
            raise SandboxError("A Lambda machine can't be held to the hub alone: runs that call models run on Modal.")
        if not hub_url:
            raise SandboxError("This hub has no public https address (RELAY_PUBLIC_URL), so a Lambda machine can't fetch the run's files.")
        if watch is None:
            raise SandboxError("This hub can't keep track of Lambda machines.")
        self.token, self.network, self.seconds, self.gpu = token, network, int(seconds), bool(gpu)
        self.packages = tuple(p for p in PACKAGES + tuple(packages) if not (self.gpu and p.lower() == "torch"))   # the GPU image has torch
        self.env, self.hub_url, self.watch, self.handoff = dict(env or {}), hub_url.rstrip("/"), watch, handoff
        self.api = api_for(token)
        if workdir:                               # the hub's volume: a new hub process can still hand the machine its files
            os.makedirs(workdir, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="relay-lambda-", dir=workdir)
        os.makedirs(os.path.join(self.dir, "out"), exist_ok=True)
        self.tok = handoff.open(None, keep=self.dir + ".out")
        self.iid: Optional[str] = None
        self.t: Optional[dict] = None
        self.gone = False
        self.ready = False                        # the code is running on the machine (setup is over)
        self.on_ready = None                      # called once then: the run's record says so
        self.on_packed = None                     # called once its files are packed: a restart from then reaches it again
        self.resumed = False
        self.unsure = False                       # a launch whose answer never came: the watchdog looks for its machine
        self.launched_at = self.ended_at = None
        self.row = watch.begin(owner, key, experiment, self.seconds + SETUP_SECONDS + BOOT_SECONDS)
        try:
            self._launch(tuple(types) or DEFAULT_TYPES)
        except BaseException:
            self.close()
            raise

    def record(self) -> dict:
        """What a new hub process needs to reach this run's machine again (attach)."""
        return {"machine": self.row, "handoff": hfjobs.token_hash(self.tok), "dir": self.dir}

    @classmethod
    def attach(cls, token: str, rec: dict, watch: Watch, seconds: int, handoff: Handoff = HANDOFF) -> "LambdaBox":
        """The machine of a run the old hub process launched, from its record: still on at Lambda, its token works here
        again, and its files (if it hasn't fetched them yet) and its answer (if one arrived) are read from the volume.
        Raises when there is nothing to reach."""
        r = watch.row(int(rec["machine"])) if rec.get("machine") and rec.get("handoff") else None
        keep = (rec["dir"] + ".out") if rec.get("dir") else None
        answered = bool(keep and os.path.exists(keep))  # its answer reached the old process: collected even if it's ended
        if not r or not r["instance"] or r["ended"] and not answered:
            raise LambdaError("No machine recorded.")
        box = cls.__new__(cls)
        box.token, box.seconds, box.network, box.gpu = token, int(seconds), False, False
        box.watch, box.handoff, box.api = watch, handoff, api_for(token)
        box.iid, box.row, box.dir = r["instance"], r["id"], rec.get("dir") or ""
        box.t = {"id": r["type"], "label": r["label"] or r["type"], "per_hour": r["per_hour"] or 0.0}
        box.gone, box.unsure, box.resumed = bool(r["ended"]), False, True
        box.on_ready, box.on_packed, box.ready = None, None, bool(rec.get("ready"))
        box.launched_at, box.ended_at, box.deadline = r["launched"] or r["created"], r["ended"], r["deadline"]
        if not answered:
            status = (box.api.instance(box.iid) or {}).get("status")
            if status not in ALIVE:
                raise LambdaError(f"The machine is {status or 'gone'}.")
        watch.adopt(box.row)
        bundle = box.dir + ".tar" if box.dir and os.path.exists(box.dir + ".tar") else None
        booted = box.ready or time.time() - box.launched_at > BOOT_SECONDS / 2     # it reached the old process, surely
        box.tok = handoff.reopen(rec["handoff"], bundle, keep=keep, seen=time.time() if booted else None)
        return box

    # the machine
    def _launch(self, want: tuple) -> None:
        from .lambdaboot import START_MARK as MARK
        assert MARK == START_MARK
        known = {t["id"]: t for t in types_of(self.token, fresh=True)}
        names = self.api.ssh_keys()
        if SSH_KEY not in names:
            try:
                self.api.add_ssh_key(SSH_KEY)
            except LambdaError as e:
                if isinstance(e, Refused):
                    raise
        tried = []
        image = hfjobs.GPU_IMAGE if self.gpu else hfjobs.IMAGE
        env = {"BM_HUB": self.hub_url, "BM_RUN": self.tok, "BM_SECONDS": str(self.seconds), "BM_GPU": "1" if self.gpu else "0",
               "BM_NETWORK": "1" if self.network else "0", "BM_IMAGE": image, "BM_PACKAGES": "\n".join(self.packages),
               "BM_ENV": json.dumps(self.env)}
        for tid in want:
            t = known.get(tid)
            if not t:
                continue
            tried.append(t["label"])
            for region in t["regions"]:
                try:
                    iid = self.api.launch({"region_name": region, "instance_type_name": tid, "ssh_key_names": [SSH_KEY],
                                           "name": f"bm-{self.watch.tag(self.row)}", "user_data": user_data(env),
                                           "tags": [{"key": TAG, "value": self.watch.tag(self.row)}]})
                except SoldOut:
                    continue
                except LambdaError as e:
                    self.unsure = e.code == "unreachable"
                    raise
                except Exception:
                    self.unsure = True
                    raise
                self.iid, self.t, self.launched_at = iid, t, time.time()
                self.watch.launched(self.row, iid, t, region)
                return
        raise SoldOut(tried or [label_of(t) for t in want])

    def end(self) -> bool:
        """Terminate the machine (again until Lambda has it): True once it is ending or gone."""
        if self.gone or not self.iid:
            return True
        for i in range(3):
            try:
                self.api.terminate([self.iid])
                self.gone = True
            except LambdaError as e:
                self.gone = e.code in ("global/object-does-not-exist", "global/not-found")
            if self.gone:
                self.ended_at = time.time()
                self.watch.ended(self.row, "Ended by its run.")
                return True
            time.sleep(min(2.0, POLL) * (i + 1))
        return False

    # its files, here until run() packs them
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
            os.link(path, dest)
        except OSError:
            import shutil
            shutil.copyfile(path, dest)

    def remove_tree(self, rel: str) -> None:
        import shutil
        shutil.rmtree(os.path.join(self.dir, "data", *rel.split("/")), ignore_errors=True)

    def _pack(self, code: str) -> str:
        with open(os.path.join(self.dir, "cell.py"), "w") as f:
            f.write(code)
        path = self.dir + ".tar"
        with tarfile.open(path, "w") as t:
            for n in sorted(os.listdir(self.dir)):
                t.add(os.path.join(self.dir, n), arcname=n)
        return path

    def run(self, code: str, seconds: int, stop=None, out=None) -> dict:
        say = out or (lambda _t: None)
        self.handoff.packed(self.tok, self._pack(code))
        if self.on_packed:
            try:
                self.on_packed()
            except Exception:
                pass
        say(f"Starting a GPU machine on Lambda: {self.t['label']}, ${self.t['per_hour']:.2f} an hour. It takes 2 to 5 minutes.\n")
        t0 = self.launched_at or time.time()
        return self._follow(seconds, t0 + int(seconds) + SETUP_SECONDS + BOOT_SECONDS, stop, out, False)

    def follow(self, left: int, stop=None, out=None, sent: int = 0) -> dict:
        """A machine picked up after a hub restart: what it prints from now on (it keeps what the hub missed and sends it
        again), then its out/, as run would have."""
        return self._follow(self.seconds, self.deadline, stop, out, self.ready)

    def _follow(self, seconds: int, deadline: float, stop, out, started: bool) -> dict:
        from .vault import scrub
        say = out or (lambda _t: None)
        lines, at, stopped, why = [], 0, False, None
        t0 = self.launched_at or time.time()
        last_read, status = 0.0, "booting"

        def drain():
            nonlocal at, started
            got, at = self.handoff.log_since(self.tok, at)
            for text in got:
                for line in text.splitlines(keepends=True):
                    if not started and self.resumed and line.strip() and not line.startswith("[bm]"):
                        started = self.ready = True   # picked up again: its start mark may have gone to the old process
                    if not started:               # setup: only its own [bm] lines are shown
                        if line.strip() == START_MARK:
                            started = self.ready = True
                            say("The machine is ready: the code is running.\n")
                            if self.on_ready:
                                try:
                                    self.on_ready()
                                except Exception:
                                    pass
                        elif line.startswith("[bm]"):
                            say(line)
                        continue
                    lines.append(line)
                    say(line)
        while True:
            drain()
            h = self.handoff.get(self.tok) or {}
            if h.get("sent") and h["sent"].is_set():
                break
            if stop and stop():
                stopped = True
                break
            now = time.time()
            if now > deadline:
                why = f"It reached its deadline ({int(seconds) // 60} minutes and setup), so the hub ended the machine."
                break
            if not h.get("seen") and now - t0 > BOOT_SECONDS:
                why = self.said_no_boot()
                break
            if now - last_read >= POLL * 6:       # now and then: Lambda may have ended it (preempted, or ended at Lambda)
                last_read = now
                try:
                    status = self.api.instance(self.iid).get("status") or status
                except LambdaError as e:
                    status = "terminated" if e.code in ("global/object-does-not-exist", "global/not-found") else status
                if status in ("terminated", "terminating", "preempted"):
                    why = self.said_gone(status)
                    break
            time.sleep(min(POLL, 1.0))
        h = self.handoff.get(self.tok) or {}
        if h.get("sent") and h["sent"].is_set():
            time.sleep(0.2)
        drain()
        self.end()                                # first thing: billing stops when the machine ends
        code_ = h.get("exit")
        err = ""
        if stopped:
            code_, err = -15, "[Stopped.]"
        elif code_ is None:
            code_, err = -1, scrub(why or "The machine ended without sending its result back.", self.token)
        if code_ == 124:
            err += f"\n[Stopped at the {int(seconds) // 60}-minute limit for one run.]"
        return {"stdout": "".join(lines), "stderr": err, "exit_code": code_, "stopped": stopped, "streamed": bool(out),
                "machine_seconds": self.machine_seconds()}

    def said_no_boot(self) -> str:
        return f"The Lambda machine didn't reach the hub in {BOOT_SECONDS // 60} minutes, so the hub ended it."

    def said_gone(self, status: str) -> str:
        return f"Lambda ended the machine ({status}) before the run finished."

    def machine_seconds(self) -> float:
        if not self.launched_at:
            return 0.0
        return max(0.0, (self.ended_at or time.time()) - self.launched_at)

    def cost(self) -> float:
        return round(self.machine_seconds() / 3600 * (self.t["per_hour"] if self.t else 0.0), 2)

    def outputs(self) -> list:
        h = self.handoff.get(self.tok)
        return hfjobs.unpack(h.get("out") if h else None)

    def close(self) -> None:
        import shutil
        try:
            self.end()
        finally:
            if not self.iid and not self.unsure:  # never launched: nothing to end
                self.watch.ended(self.row, "Never launched.")
            self.watch.release(self.row)
            self.handoff.close(self.tok)
            if self.dir:
                shutil.rmtree(self.dir, ignore_errors=True)
                for end in (".tar", ".out", ".out.part"):
                    try:
                        os.remove(self.dir + end)
                    except OSError:
                        pass

    @staticmethod
    def check(token: str) -> None:
        check(token)
