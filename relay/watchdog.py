"""The live watchdog: every few minutes the hub reads every notebook for work that stopped moving, mends what it knows
how to mend, and reports the rest. The same rules the chaos test checks after every step (rules.py) are read here
against the live database, so a new way of getting stuck is seen the day it happens, not when someone notices.

What it mends, each through the part of the hub that owns it, with a note saying what it did:
- checks that can never end, or that a newer check replaced (tasks.tidy);
- work an agent the hub doesn't run hasn't picked up in PICKUP_AFTER: on autopilot (or overnight) it goes to an agent
  BouncingMoon runs that can do it (hosted.fallback, the same choice as when a key fails), or in a notebook of connected
  agents only, to another one whose helper listens now; with autopilot off it stays,
  and its card already offers it to another agent in one tap;
- a task of an agent BouncingMoon runs that is open, ready to run, and hasn't moved in SILENT_AFTER while nothing runs
  it (a restart, a lost wake): it is started again, and hosted.run's own gates decide (paused, held, budget, keys);
- a question an agent asked that the work has since answered: a later task on the same idea finished, or the idea was
  settled. It is closed with the hub's own answer naming what settled it, and the agent carries on.
- stuck work the same agent has since done another way (a later finished task of theirs in the same step that carries
  it on, tests the same idea, or asks the same thing): it is taken back, with a note naming the task that did it
  (tasks.moot), so the step can wrap up and nobody is sent to a card that needs no answer.

Every rule that still breaks after that is reported: kept in watch_findings (first seen, last seen, how often) and
logged once, so it becomes the next rule to mend here and the next test.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

log = logging.getLogger("relay")

EVERY = 300                  # seconds between sweeps
PICKUP_AFTER = 3600          # an agent the hub doesn't run hasn't started its task in this long: it goes on (autopilot)
RESTARTS_MAX = 2                                  # starts of one step after its first, before a person must look
REPORT_WITHIN = 86400       # a notebook finished longer ago than this isn't given a report task by the sweep (old ones cost nothing)
SILENT_AFTER = 900           # an open task of an agent the hub runs, ready, not running and untouched this long

SCHEMA = ("CREATE TABLE IF NOT EXISTS watch_findings(text TEXT PRIMARY KEY, first REAL NOT NULL, last REAL NOT NULL,"
          " seen INTEGER NOT NULL DEFAULT 1, gone REAL)")


class Watchdog:
    def __init__(self, hub):
        """hub: store, now, SYSTEM, labs, tasks, hosted, talk (any of the last three may be missing)."""
        self.hub = hub
        with hub.store.tx() as c:
            c.execute(SCHEMA)

    def start(self) -> None:
        def loop():
            time.sleep(60)
            while True:
                try:
                    did = self.sweep()
                    if any(did.values()):
                        log.info("watchdog: %s", {k: v for k, v in did.items() if v})
                except Exception:
                    log.exception("the watchdog's sweep failed")
                time.sleep(EVERY)
        threading.Thread(target=loop, name="relay-watchdog", daemon=True).start()

    # ------------------------------------------------------------ one sweep
    def sweep(self) -> dict:
        tasks = getattr(self.hub, "tasks", None)
        ex = getattr(self.hub, "experiments", None)
        if ex:                                    # runs whose machine went quiet, or that nothing will start (experiments.rescue)
            with self.hub.store.tx() as c:
                ex.sweep(c)
        tidied = tasks.tidy() if tasks and hasattr(tasks, "tidy") else []
        mooted = tasks.moot() if tasks and hasattr(tasks, "moot") else []     # before stalled: a dead stuck task holds a step up
        out = {"tidied": tidied, "gpu_freed": self.gpu_freed(),
               "handed": self.unpicked(), "restarted": self.silent(), "closed": self.stale_asks(), "resumed": self.stalled(),
               "reported": self.unreported(), "mooted": mooted}
        out["found"] = self.report()
        return out

    def gpu_freed(self) -> list:
        """GPU runs waiting on autopilot's GPU minutes: the 24 hours roll on, and minutes free up with no run ending, so
        each sweep looks at them again (autopilot.waiting). The notebooks it looked at."""
        auto = getattr(self.hub, "autopilot", None)
        if not auto:
            return []
        from .autopilot import GPU_PRESET
        with self.hub.store.ro() as c:
            cols = {r["name"] for r in c.execute("PRAGMA table_info(labs)")}
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() or "autopilot" not in cols:
                return []
            ids = [r["id"] for r in c.execute("SELECT id FROM labs WHERE autopilot=1" + (" AND paused=0" if "paused" in cols else "") + " AND thread IN"
                                              " (SELECT thread FROM experiments WHERE status='proposed' AND preset=?)", (GPU_PRESET,))]
        for lab_id in ids:
            try:
                auto.waiting(lab_id)
            except Exception:
                log.exception("autopilot's look at waiting GPU runs failed in %s", lab_id)
        return []                                     # nothing to report: a run that starts says so in its notebook

    def _open(self, c, kind_sql: str, args: tuple = ()) -> list:
        return c.execute("SELECT * FROM lab_tasks WHERE status IN ('waiting','working') AND " + kind_sql, args).fetchall()

    def unpicked(self) -> list:
        """Work a connected agent hasn't started in PICKUP_AFTER goes, on autopilot, to an agent BouncingMoon runs, or
        when the notebook has none that can, to another connected agent whose helper listens now."""
        hub = self.hub
        hosted, tasks = getattr(hub, "hosted", None), hub.tasks
        if not hosted:
            return []
        from . import autopilot
        from .loop import waits
        from .tasks import TaskError
        talk = getattr(hub, "talk", None)
        moved = []
        with hub.store.tx() as c:
            now = hub.now()
            for t in self._open(c, "status='waiting' AND COALESCE(touched, created) < ?", (now - PICKUP_AFTER,)):
                if hosted.config(c, t["owner"]) or waits(c, t) or (talk and talk.blocked(c, t["id"])) or tasks.not_now(c, t):
                    continue                              # run here, or waiting for a reason of its own (a run it reads, say)
                if not c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (t["owner"],)).fetchone():
                    continue                              # a person's own task
                lab = hub.labs.row(c, t["lab"])
                if not (autopilot.on(lab) or ("purpose" in t.keys() and t["purpose"] == "night")):
                    continue                              # the person decides: the quiet card offers it on in one tap
                to = hosted.fallback(c, t, helpers=True)   # one BouncingMoon runs, else a connected one listening now
                if not to:
                    continue
                c.execute("SAVEPOINT pickup")
                try:
                    c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                              (t["id"], t["lab"], hub.SYSTEM, "fallback", f"{t['owner']} hadn't picked this up in an hour.", now,
                               f"fallback:quiet:{t['owner']}:quiet"))
                    m = tasks.move(c, hub.SYSTEM, t, to, lab)["task"]["id"]
                except TaskError:
                    c.execute("ROLLBACK TO pickup")
                    c.execute("RELEASE pickup")
                    continue
                c.execute("RELEASE pickup")
                hub.labs.event(c, lab, "task", f"{t['owner']} hadn't picked up task {t['id']} in an hour, so it went to {to}.", ref=m)
                hub.lab_changed(c, lab["thread"])
                moved.append((t["id"], m, to))
        return moved

    def silent(self) -> list:
        """An open task of an agent BouncingMoon runs, ready to run, that nothing runs and that hasn't moved in a while:
        start it again. hosted.run decides from there (it stops at once when the notebook is paused, held, out of budget,
        or the agent can't call its model)."""
        hub = self.hub
        hosted = getattr(hub, "hosted", None)
        if not hosted:
            return []
        from .loop import waits
        talk = getattr(hub, "talk", None)
        again = []
        with hub.store.ro() as c:
            now = hub.now()
            for t in self._open(c, "COALESCE(touched, created) < ?", (now - SILENT_AFTER,)):
                with hosted.lock:
                    running = t["id"] in hosted.running
                if running or not hosted.config(c, t["owner"]) or waits(c, t) or (talk and talk.blocked(c, t["id"])):
                    continue
                if hosted.health(c, t["owner"])["state"] != "ready":
                    continue                              # resting or out: its own timer or its person brings it back
                again.append(t["id"])
        for n in again:
            hosted.enqueue(n)
        return again

    def stalled(self) -> list:
        """A notebook on autopilot whose step has nothing open, nothing waiting for its person, and hasn't moved in
        SILENT_AFTER, though it isn't finished (its coordinator was taken back, or its wrap-up was backing off when the last
        task ended, so nothing asked for one again): its coordinator starts the step again
        (hosted.kickoff). With autopilot off the person decides: the notebook shows them what to do (labs.problems)."""
        hub = self.hub
        hosted = getattr(hub, "hosted", None)
        if not hosted:
            return []
        import json
        from . import autopilot
        from .loop import paused
        started = []
        with hub.store.tx() as c:
            now = hub.now()
            for lab in c.execute("SELECT * FROM labs").fetchall():
                if not autopilot.on(lab) or paused(lab) or ("waiting" in lab.keys() and lab["waiting"]):
                    continue
                steps = json.loads(lab["steps"] or "[]")
                if not 0 <= lab["step"] < len(steps):
                    continue
                last = c.execute("SELECT MAX(COALESCE(touched, created)) t, COUNT(*) n, SUM(step=? AND status IN ('waiting','working','stuck')) open_,"
                                 " SUM(step=? AND status='done') done FROM lab_tasks WHERE lab=?", (lab["step"], lab["step"], lab["id"])).fetchone()
                if not last["n"] or last["open_"] or now - (last["t"] or now) < SILENT_AFTER:
                    continue                              # never started, work open in this step, or something happened just now
                    # (a task left stuck in a step the notebook has moved on from doesn't hold this one up)
                if lab["step"] >= len(steps) - 1 and last["done"]:
                    continue                              # finished
                if c.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND step=? AND purpose='kickoff'",
                             (lab["id"], lab["step"])).fetchone()[0] > RESTARTS_MAX:
                    # started again already and stalled again: only a new result moves it on (a wrap-up its end didn't
                    # ask for, as wrap-ups were backing off); with none, the person is shown it (labs.idle_after)
                    n = hosted.wrapup_late(c, lab)
                    if n:
                        hub.labs.event(c, lab, "task", f"A result came in, but nobody was asked to pull step {lab['step'] + 1} "
                                                       "together, so BouncingMoon asked its lead.", ref=n)
                        hub.lab_changed(c, lab["thread"])
                        started.append((lab["id"], n))
                    continue
                n = hosted.kickoff(c, lab)
                if n:
                    hub.labs.event(c, lab, "task", f"Nothing was open in step {lab['step'] + 1}, so BouncingMoon started it again.", ref=n)
                    hub.lab_changed(c, lab["thread"])
                    started.append((lab["id"], n))
        return started

    def unreported(self) -> list:
        """A notebook on autopilot that finished its last step with no final report (its wrap-up was backing off, or it
        ended before the hub wrote reports by itself), quiet for SILENT_AFTER: its coordinator writes it (hosted.report).
        Only a notebook active in the last REPORT_WITHIN and not archived: one long finished never spends on it unasked."""
        hub = self.hub
        hosted = getattr(hub, "hosted", None)
        if not hosted:
            return []
        from . import autopilot
        from .loop import paused
        asked = []
        with hub.store.tx() as c:
            now = hub.now()
            for lab in c.execute("SELECT * FROM labs").fetchall():
                if not autopilot.on(lab) or paused(lab) or ("waiting" in lab.keys() and lab["waiting"]) or \
                        ("archived" in lab.keys() and lab["archived"]):
                    continue
                last = c.execute("SELECT MAX(COALESCE(touched, created)) t, SUM(status='done') done FROM lab_tasks WHERE lab=? AND step=?",
                                 (lab["id"], lab["step"])).fetchone()
                if not last["done"] or not SILENT_AFTER <= now - (last["t"] or now) <= REPORT_WITHIN:
                    continue                              # nothing done in the step yet, something happened just now, or long finished
                n = hosted.write_report(c, lab)
                if n:
                    hub.lab_changed(c, lab["thread"])
                    asked.append((lab["id"], n))
        return asked

    def stale_asks(self) -> list:
        """A question that the work has since answered is closed with the hub's answer, and its agent carries on."""
        hub = self.hub
        tasks = hub.tasks
        closed = []
        with hub.store.tx() as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='hypotheses'").fetchone():
                return []
            rows = c.execute("SELECT q.id q, q.at, q.blocking, q.proposal q_proposal, t.* FROM task_notes q JOIN lab_tasks t ON t.id=q.task WHERE q.kind='ask'"
                             " AND q.closed IS NULL AND t.status IN ('waiting','working') AND t.hypothesis IS NOT NULL").fetchall()
            for r in rows:
                why = self._settled(c, r)
                if not why:
                    continue
                now = hub.now()
                c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,answers) VALUES (?,?,?,?,?,?,?)",
                          (r["id"], r["lab"], hub.SYSTEM, "answer", f"{why} So this question is settled: nothing more is needed "
                           "for it. Finish the task with what you have, and say what that task found.", now, r["q"]))
                c.execute("UPDATE task_notes SET closed=? WHERE id=?", (now, r["q"]))
                lab = hub.labs.row(c, r["lab"])
                hub.labs.event(c, lab, "task", f"BouncingMoon closed {r['owner']}'s question on task {r['id']}: {why}", ref=r["id"])
                if r["blocking"] or not r["q_proposal"]:      # a question to a person always held the task (talk.waits)
                    c.execute("UPDATE lab_tasks SET turn=?, seen=NULL, unread_wakes=0, touched=? WHERE id=?", (tasks._turn(c), now, r["id"]))
                    tasks._woke(r["owner"], r["id"])
                hub.lab_changed(c, lab["thread"])
                closed.append((r["id"], r["q"]))
        return closed

    @staticmethod
    def _settled(c, r) -> Optional[str]:
        """Why the work has answered a question asked on task r (with q, at), or None."""
        h = c.execute("SELECT id, status, updated FROM hypotheses WHERE id=?", (r["hypothesis"],)).fetchone()
        if not h:
            return None
        if h["status"] in ("survived", "falsified", "inconclusive") and (h["updated"] or 0) > r["at"]:
            words = {"survived": "held up", "falsified": "didn't hold", "inconclusive": "was inconclusive"}[h["status"]]
            return f"The idea this task tests ({h['id']}) was settled since you asked: it {words}."
        later = c.execute("SELECT id, owner FROM lab_tasks WHERE hypothesis=? AND id!=? AND kind='work' AND status='done' AND finished>?"
                          " ORDER BY finished LIMIT 1", (r["hypothesis"], r["id"], r["at"])).fetchone()
        if later:
            return f"Task {later['id']} by {later['owner']} did this work on the same idea since you asked."
        return None

    # ------------------------------------------------------------ what it can't mend
    def report(self) -> list:
        """Every rule that still breaks: kept in watch_findings, and logged the first time it's seen."""
        from . import rules
        hub = self.hub
        with hub.store.ro() as c:
            broken = rules.check(c)
        now, new = hub.now(), []
        with hub.store.tx() as c:
            for text in broken:
                if c.execute("UPDATE watch_findings SET last=?, seen=seen+1, gone=NULL WHERE text=?", (now, text)).rowcount == 0:
                    c.execute("INSERT INTO watch_findings(text, first, last) VALUES (?,?,?)", (text, now, now))
                    new.append(text)
            c.execute(f"UPDATE watch_findings SET gone=? WHERE gone IS NULL AND text NOT IN ({','.join('?' * len(broken))})",
                      [now] + broken)
        for text in new:
            log.warning("watchdog found a broken rule it can't mend: %s", text)
        return broken

    def findings(self, all_: bool = False) -> list:
        with self.hub.store.ro() as c:
            q = "SELECT * FROM watch_findings" + ("" if all_ else " WHERE gone IS NULL") + " ORDER BY last DESC LIMIT 200"
            return [dict(r) for r in c.execute(q)]
