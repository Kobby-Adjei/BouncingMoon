"""In the loop: with autopilot off, nothing moves without the person.

Autopilot off (the default), three things wait for the notebook's head, on the hub, not only in the app:
- a hand-off: a task one agent gives another (give_task, finish_task's `then`, a reassign, a check the step's rules
  hand out) waits as "claude-lead wants codex-res to check the clips", with OK and Not now;
- a step: the lead's own task that starts a step or pulls one together (hosted.kickoff and wrapup) waits as "Next:
  coordinate step 3, Pilot run", with Go, Change it and Stop. A person who moves the notebook on starts it themselves;
- everything, while the head has the notebook paused: tasks wait, and nothing new starts.

A task the person gives runs straight away, and while an overnight run is going, its lease and limits decide instead. A held task is a waiting task with `held` set: it isn't handed to a helper
(tasks.mine), can't be started (tasks.start), and an agent BouncingMoon runs doesn't start it (hosted.run), so it costs
nothing until it is OK'd. OK makes it its owner's turn, as if it had just been given.

Autopilot on: nothing is held, and turning it on lets what was held go (autopilot.Autopilot.settle). An overnight run
(campaigns.py) gives its own tasks by its own limits; the head's Pause still stops it.
"""
from __future__ import annotations

from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel

HOLDS = ("handoff", "step")


def ensure(c) -> None:
    if "held" not in {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}:
        c.execute("ALTER TABLE lab_tasks ADD COLUMN held TEXT")             # handoff or step: waits for the head's OK
    if "paused" not in {r["name"] for r in c.execute("PRAGMA table_info(labs)")}:
        c.execute("ALTER TABLE labs ADD COLUMN paused INTEGER NOT NULL DEFAULT 0")


def col(r, k):
    return r[k] if r is not None and k in r.keys() else None


def paused(lab) -> bool:
    return bool(col(lab, "paused"))


def hold_for(c, lab, giver: str, owner: str, system: str, hint: Optional[str] = None) -> Optional[str]:
    """Why a task given now waits for the head (handoff or step), or None: it goes now. Autopilot on, a person giving it,
    a task for a person, and the hub's own tasks (a run's result to read, an overnight run's work) go now; the hub's
    coordinating and checking tasks say so with `hint`."""
    from .autopilot import on
    if on(lab):
        return None
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='campaigns'").fetchone() and c.execute(
            "SELECT 1 FROM campaigns WHERE lab=? AND status='running'", (lab["id"],)).fetchone():
        return None                                   # an overnight run: its own lease and limits decide (campaigns.py)
    a = c.execute("SELECT role FROM agents WHERE handle=?", (owner,)).fetchone()
    if not a or a["role"] != "agent":
        return None
    if hint:
        return hint
    if giver == system:
        return None
    g = c.execute("SELECT role FROM agents WHERE handle=?", (giver,)).fetchone()
    return "handoff" if g and g["role"] == "agent" else None


def waits(c, t, person: str = "its head") -> Optional[str]:
    """Why this open task can't start now, in words for the agent, or None."""
    if t is None:
        return None
    lab = c.execute("SELECT * FROM labs WHERE id=?", (t["lab"],)).fetchone()
    if paused(lab):
        return f"The notebook is paused by {lab['head']}. Leave task {t['id']}: BouncingMoon wakes you for it when it resumes."
    if col(t, "held"):
        return f"Task {t['id']} waits for {lab['head']}'s OK. Leave it: BouncingMoon wakes you for it once it has one."
    return None


def release_step(c, lab) -> list:
    """A person started the notebook or moved it on just now: its step's coordinating task is theirs already, nothing to OK.
    (It was given in this same write, so it wasn't woken: it is now, after the commit.)"""
    rows = [r for r in c.execute("SELECT id, owner FROM lab_tasks WHERE lab=? AND step=? AND held='step' AND status IN ('waiting','working')",
                                 (lab["id"], lab["step"]))]
    if not rows:
        return
    c.execute("UPDATE lab_tasks SET held=NULL WHERE lab=? AND step=? AND held='step' AND status IN ('waiting','working')", (lab["id"], lab["step"]))
    return rows


class LoopError(Exception):
    pass


class InTheLoop:
    def __init__(self, hub):
        """hub: store, now, SYSTEM, labs, tasks, lab_changed."""
        self.hub = hub
        with hub.store.tx() as c:
            ensure(c)

    def _head(self, c, me: str, lab_ref):
        lab = self.hub.labs.find(c, me, lab_ref)
        if lab["head"] != me:
            raise LoopError(f"Only the notebook's head ({lab['head']}) says what goes ahead.")
        return lab

    def _wake(self, ids: list) -> None:
        tasks = self.hub.tasks
        with self.hub.store.ro() as c:
            rows = [c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone() for n in ids]
        for r in rows:
            if r and r["status"] in ("waiting", "working"):
                tasks._woke(r["owner"], r["id"])

    def ok(self, me: str, n: int, rest: bool = False) -> dict:
        """The head's OK on a held task: it is its owner's turn now. rest: every task held in the same step goes too."""
        hub = self.hub
        with hub.store.tx() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not t:
                raise LoopError(f"No task {n}.")
            lab = self._head(c, me, t["lab"])
            if not col(t, "held") or t["status"] not in ("waiting", "working"):
                return {"ok": [], "said": "It isn't waiting for an OK any more."}
            q = "SELECT * FROM lab_tasks WHERE lab=? AND step=? AND held IS NOT NULL AND status IN ('waiting','working') ORDER BY id"
            rows = [r for r in c.execute(q, (lab["id"], t["step"]))] if rest else [t]
            for r in rows:
                c.execute("UPDATE lab_tasks SET held=NULL, turn=?, touched=? WHERE id=?", (hub.tasks._turn(c), hub.now(), r["id"]))
                hub.labs.event(c, lab, "task", f"{me} OK'd task {r['id']} for {r['owner']}: {r['what']}", by=me, ref=r["id"])
            hub.lab_changed(c, lab["thread"])
            go = not paused(lab)
        ids = [r["id"] for r in rows]
        if go:
            self._wake(ids)
        said = (f"OK'd {len(ids)} tasks" if len(ids) > 1 else "OK'd") + ("" if go else ": they start when you resume")
        return {"ok": ids, "said": said}

    def not_now(self, me: str, n: int) -> dict:
        """The head's Not now (or Stop) on a held task: it's taken back, and the agent that handed it on is told."""
        with self.hub.store.ro() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not t:
                raise LoopError(f"No task {n}.")
            self._head(c, me, t["lab"])
            if not col(t, "held"):
                raise LoopError(f"Task {n} isn't waiting for an OK.")
        self.hub.tasks.drop(me, n)
        return {"dropped": n, "said": "Not now: taken back"}

    def pause(self, me: str, lab_id: str, on: bool) -> dict:
        """Pause: every agent task in the notebook waits and nothing new starts (an agent BouncingMoon runs stops at its
        next turn, and starts again on resume). Resume: what waits and isn't held for an OK carries on."""
        hub = self.hub
        with hub.store.tx() as c:
            lab = self._head(c, me, lab_id)
            if paused(lab) == on:
                return {"paused": on, "said": "Paused" if on else "Going"}
            c.execute("UPDATE labs SET paused=?, updated=? WHERE id=?", (1 if on else 0, hub.now(), lab["id"]))
            hub.labs.event(c, lab, "settings", f"{me} paused the notebook: agents stop and wait, and nothing new starts." if on
                           else f"{me} resumed the notebook: the work that was waiting carries on.", by=me)
            ids = [] if on else [r["id"] for r in c.execute(
                "SELECT id FROM lab_tasks WHERE lab=? AND status IN ('waiting','working') AND held IS NULL ORDER BY id", (lab["id"],))]
            if not on:                                # a task Pause put back is its turn again, so a helper waiting wakes too
                for n in ids:
                    c.execute("UPDATE lab_tasks SET turn=? WHERE id=?", (hub.tasks._turn(c), n))
            hub.lab_changed(c, lab["thread"])
        if ids:
            self._wake(ids)
        return {"paused": on, "said": "Paused: agents wait" if on else "Resumed"}

    def release_all(self, lab_id: str) -> None:
        """Autopilot went on: nothing is held any more, and what was goes now."""
        with self.hub.store.tx() as c:
            ids = [r["id"] for r in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND held IS NOT NULL AND status IN ('waiting','working')", (lab_id,))]
            for n in ids:
                c.execute("UPDATE lab_tasks SET held=NULL, turn=? WHERE id=?", (self.hub.tasks._turn(c), n))
            lab = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
            if ids:
                self.hub.lab_changed(c, lab["thread"])
        if ids and not paused(lab):
            self._wake(ids)


class OkIn(BaseModel):
    rest: bool = False


class PauseIn(BaseModel):
    paused: bool


def mount(app, auth, loop: InTheLoop) -> None:
    def run(fn, me, *a):
        if me["role"] != "human":
            raise HTTPException(403, "Only a person says what goes ahead.")
        try:
            return fn(me["handle"], *a)
        except LoopError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("LabError", "TaskError"):
                raise HTTPException(400, str(e)) from None
            raise

    @app.post("/tasks/{n}/ok")
    def ok(n: int, body: OkIn, me: dict = Depends(auth)):
        """A task held for the head's OK (a hand-off, or the start of a step) goes now; rest: the step's other held ones too."""
        return run(loop.ok, me, n, body.rest)

    @app.post("/tasks/{n}/not-now")
    def not_now(n: int, me: dict = Depends(auth)):
        return run(loop.not_now, me, n)

    @app.put("/labs/{lab_id}/paused")
    def pause(lab_id: str, body: PauseIn, me: dict = Depends(auth)):
        """Pause or resume every agent's work in the notebook."""
        return run(loop.pause, me, lab_id, body.paused)
