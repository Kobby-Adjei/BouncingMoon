"""A whole hub in one thread, on a clock that only moves when told, with models that do what the test says. Every run of
the same actions gives the same result, so a failure found by chance can be replayed and shrunk (the way FoundationDB
tests itself: deterministic simulation).

- No worker threads, no overnight loop thread: `drain()` runs queued tasks one by one; a task that waits on a rest is looked at again when the
  clock passes its time (`advance`).
- The model: each agent searches the lab once, then finishes (a check with a verdict; a wrap-up moves the lab on).
  A key can be made to fail as a provider would (credit, auth, rate, outage), and a person's action can be made to
  happen in the middle of a task (`during`).
- While work runs it checks what only a run can show: a call is never made for a task that is closed, by an agent that
  can't work, or on a key no longer saved; and the hub settles (no endless loop of runs).
"""
from __future__ import annotations

import queue
import time
from typing import Callable, Optional

from fastapi.testclient import TestClient

from relay import hosted as HO
from relay import rules

ADMIN = "sim-admin"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self) -> float:
        return self.t


class _Timer:
    """threading.Timer's shape, on the simulated clock."""
    def __init__(self, sim, wait, fn, args):
        self.sim, self.due, self.fn, self.args, self.daemon = sim, sim.clock() + wait, fn, args, True

    def start(self):
        self.sim.timers.append(self)


def _error(name: str, msg: str, after: Optional[float] = None) -> Exception:
    e = type(name, (Exception,), {})(msg)
    if after is not None:
        e.response = type("R", (), {"headers": {"retry-after": str(after)}})()
    return e


FAULTS = {
    "credit": lambda: _error("APIStatusError", "Error code: 402 - {'error': {'message': 'Insufficient credits'}}"),
    "auth": lambda: _error("AuthenticationError", "Error code: 401 - invalid x-api-key"),
    "rate": lambda: _error("RateLimitError", "Error code: 429 - rate limit reached, try again in 20s", 20),
    "outage": lambda: _error("InternalServerError", "Error code: 529 - Overloaded"),
    "boom": lambda: _error("BadRequestError", "Error code: 400 - this one request was malformed"),
}


class SimChat:
    sim: "Sim" = None

    def __init__(self, key, model, system, user, web=True):
        self.me = next((n for n in self.sim.agents if f"You are {n}," in system), None)
        self.key, self.model, self.i = key, model, 0
        self.task = self.sim.current

    def step(self, on_text, stopping):
        sim = self.sim
        sim.on_call(self.me, self.key, self.task)
        fault = sim.fault.get(self.key)
        if fault:
            raise FAULTS[fault]()
        while sim.mid:                                 # a person acts while the model is thinking
            sim.mid.pop(0)()
        self.i += 1
        if self.me in sim.slow:                        # busy and never done: a new search every step, until its steps run out
            return HO.Turn("", [("s", "search_lab", {"query": f"what we know, try {self.i}"})], "tools", 100, 50)
        if self.i == 1:
            return HO.Turn("", [("s", "search_lab", {"query": "what we know"})], "tools", 100, 50)
        with sim.app.state.store.ro() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (self.task,)).fetchone()
        done = {"result": f"Done by {self.me}."}
        if t and t["kind"] == "check":
            done["verdict"] = "holds"
        calls = [("f", "finish_task", done)]
        if t and "purpose" in t.keys() and t["purpose"] == "wrapup":
            calls.insert(0, ("n", "next_step", {}))
        return HO.Turn("", calls, "tools", 100, 50)

    def results(self, outs, pics=None):
        pass

    @staticmethod
    def check_key(key):
        pass

    @staticmethod
    def models(key):
        return ["claude-opus-5-5"]


class Sim:
    def __init__(self, tmp_path, monkeypatch):
        import relay.hub as hubmod
        self.clock = Clock()
        monkeypatch.setattr(hubmod, "_now", self.clock)
        self.timers: list = []
        self.agents: list = []
        self.fault: dict = {}                          # key secret -> how its provider fails
        self.slow: set = set()                         # agents that use all their steps without finishing
        self.mid: list = []                            # person actions to do during the next model call
        self.broken: list = []                         # what a run showed that must never happen
        self.calls = 0
        self.current: Optional[int] = None
        self.dir = tmp_path
        self._open()
        self.tok = self.c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]

    def _open(self) -> None:
        import relay.hub as hubmod
        chat = type("Chat", (SimChat,), {"sim": self})
        self.app = hubmod.create_app(data_dir=str(self.dir), admin_token=ADMIN, file_threads=False, hosted_workers=False,
                                     hosted_chats={"claude": chat, "grok": chat, "openai": chat, "gemini": chat},
                                     cloud_box=__import__("relay.sandbox", fromlist=["LocalBox"]).LocalBox)
        from relay import campaigns as CM            # the overnight loop ticks on the simulated clock, here, not in a thread
        CM._LIVE.discard(self.app.state.nights)
        self.hosted = self.app.state.hosted
        self.hosted.start_workers = False
        self.hosted.timer = lambda wait, fn, args: _Timer(self, wait, fn, args)
        self.c = TestClient(self.app)

    def restart(self, gap: float = 0) -> None:
        """A deploy: the process stops (its queue, timers and any call in flight go with it), `gap` seconds pass with no
        hub, and a new process opens the same database. What was open must go on from what the database holds."""
        self.mid.clear()
        self.timers = []
        self.app.state.store.drain()                   # SIGTERM first, as Railway sends it
        self.clock.t += gap
        self._open()

    # ---------------------------------------------------------------- setting up
    def key(self, provider: str, secret: str, label: Optional[str] = None) -> str:
        if not any(k["key"] for k in self.hosted.hub.vault.pool("kobby", HO.key_kind(provider))):
            assert self.c.post("/hosted/keys", headers=H(self.tok), json={"provider": provider, "key": secret}).json()["saved"]
            return next(k["key"] for k in self.hosted.hub.vault.pool("kobby", HO.key_kind(provider)))
        r = self.c.post(f"/me/keys/{provider}/add", headers=H(self.tok), json={"key": secret, "label": label})
        assert r.status_code == 200, r.text
        return r.json()["added"]

    def agent(self, name: str, provider: str, key: str):
        r = self.c.post("/hosted/agents", headers=H(self.tok), json={"provider": provider, "name": name, "key": key})
        assert r.status_code == 200, r.text
        self.agents.append(name)

    def lab(self, members: list, autopilot: bool = True) -> dict:
        labx = self.c.post("/labs", headers=H(self.tok), json={"name": "Sim", "question": "Where do models break?",
                                                               "method": "ready_standard", "members": members}).json()
        self.c.put(f"/labs/{labx['id']}", headers=H(self.tok), json={"autopilot": autopilot})
        r = self.c.post(f"/labs/{labx['id']}/begin", headers=H(self.tok))
        assert r.status_code == 200, r.text
        self.labx = labx
        return labx

    # ---------------------------------------------------------------- running
    def on_call(self, me, key, n):
        """A model call is about to be made: what must hold for it."""
        self.calls += 1
        with self.app.state.store.ro() as c:
            t = c.execute("SELECT status, owner FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not t or t["status"] not in ("waiting", "working"):
                self.broken.append(f"a call for task {n}, which is {t and t['status']}")
            elif t["owner"] != me:
                self.broken.append(f"{me} made a call for task {n}, which is {t['owner']}'s")
            if not c.execute("SELECT 1 FROM vault_keys WHERE owner='kobby' AND sealed IS NOT NULL AND hint=?",
                             (key[-4:],)).fetchone():
                self.broken.append(f"{me} called on a key that is no longer saved (task {n})")

    def run_one(self) -> bool:
        """Run the next queued task, as a worker would. False when nothing is queued."""
        h = self.hosted
        try:
            n = h.q.get_nowait()
        except queue.Empty:
            return False
        self.current = n
        try:
            h.run(n)
        except Exception as e:                         # a worker never dies: the task says what happened
            self.broken.append(f"task {n} crashed its worker: {type(e).__name__}: {e}")
            try:
                h._stuck(n, "crashed")
            except Exception:
                pass
        finally:
            self.current = None
            with h.lock:
                h.running.discard(n)
                more = n in h.again
                h.again.discard(n)
            if more:
                h.enqueue(n)
        return True

    def drain(self, limit: int = 400) -> None:
        for _ in range(limit):
            if not self.run_one():
                return
        self.broken.append(f"the hub never settled: still running after {limit} runs")
        while not self.hosted.q.empty():               # leave it clean for the next check
            self.hosted.q.get_nowait()
        with self.hosted.lock:
            self.hosted.running.clear()

    def advance(self, seconds: float) -> None:
        """The clock moves on; what was waiting for that time is looked at again."""
        self.clock.t += seconds
        due = [t for t in self.timers if t.due <= self.clock.t]
        self.timers = [t for t in self.timers if t.due > self.clock.t]
        for t in due:
            t.fn(*t.args)
        self.app.state.nights.tick()
        self.app.state.watchdog.sweep()                # the live watchdog's sweep, on the simulated clock
        self.drain()

    def during(self, action: Callable) -> None:
        self.mid.append(action)

    # ---------------------------------------------------------------- reading
    def tasks(self) -> list:
        with self.app.state.store.ro() as c:
            return [dict(r) for r in c.execute("SELECT * FROM lab_tasks WHERE lab=? ORDER BY id", (self.labx["id"],))]

    def violations(self) -> list:
        with self.app.state.store.ro() as c:
            return rules.check(c) + self.broken
