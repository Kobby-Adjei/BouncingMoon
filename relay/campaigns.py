"""Overnight runs: the lab tests hypotheses while its head sleeps, inside limits the head set, and the morning report
is counted from the record, not written by a model.

The hub owns the loop. Models only do bounded tasks inside it: propose hypotheses for a round, test one, check
another's. Everything else is code:

- The lease. Before bed the head sets: until when, the AI budget, cloud and GPU minutes, the longest single run, and
  how many rounds of how many hypotheses. On autopilot, GPU minutes and the longest run default to its limits (what's left
  of its GPU minutes: night and day share them). While it runs, a proposed experiment that fits (on the lab's own machine,
  no internet, short enough, within the minutes left) is approved under the lease; anything else waits for the head,
  as always.
- Rounds. Round N takes up to K untested hypotheses (or gives one agent a task to propose them, with every dead end
  listed), gives each a test, and waits until every one has settled. A test that supports its hypothesis gets a
  check by an agent from another company, given by the hub, not remembered by a prompt.
- The stopping rule. It ends when a hypothesis that would change the lab's mind survives, when two rounds in a row
  leave nothing standing, after the last round, at the end time, or at the budget. Whichever comes first.
- The report. Tested, survived, falsified, inconclusive, spent, minutes: counted from the database. Survivors with
  what got them through the gates; dead ends with the gate that stopped them. The head is notified only when
  something survived.
"""
from __future__ import annotations

import json
import logging
import threading
import weakref
import time
import uuid
from typing import Optional
log = logging.getLogger("relay")

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, head TEXT NOT NULL, status TEXT NOT NULL, started REAL NOT NULL, ends REAL NOT NULL,
  budget REAL NOT NULL, cloud_min REAL NOT NULL, gpu_min REAL NOT NULL, run_min INTEGER NOT NULL, rounds INTEGER NOT NULL,
  per_round INTEGER NOT NULL, round INTEGER NOT NULL DEFAULT 0, round_started REAL, idle INTEGER NOT NULL DEFAULT 0,
  proposing INTEGER, cloud0 REAL NOT NULL DEFAULT 0, spent0 REAL NOT NULL DEFAULT 0, stop_reason TEXT, finished REAL, report TEXT);
CREATE INDEX IF NOT EXISTS campaigns_by_lab ON campaigns(lab, status);
CREATE TABLE IF NOT EXISTS campaign_hyps(campaign TEXT NOT NULL, hypothesis TEXT NOT NULL, round INTEGER NOT NULL,
  PRIMARY KEY(campaign, hypothesis));
CREATE TABLE IF NOT EXISTS campaign_runs(campaign TEXT NOT NULL, experiment TEXT NOT NULL, gpu INTEGER NOT NULL, minutes INTEGER NOT NULL,
  cloud INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(campaign, experiment));
"""
FINAL = ("survived", "falsified", "inconclusive")
TICK = 20                         # seconds between looks at running nights
HOURS_MAX, ROUNDS_MAX, PER_ROUND_MAX = 24, 6, 8
TESTER_ROLES = ("researcher", "statistician", "lead", "member", "writer")
RIVAL_ROLES = ("skeptic", "fact-checker")


class CampaignError(Exception):
    pass


class CampaignIn(BaseModel):
    hours: float = Field(default=9, gt=0, le=HOURS_MAX)        # until when, from now (or `ends`, the exact time)
    ends: Optional[float] = None                                # the moment it stops, as the person picked it
    budget: float = Field(default=8, gt=0, le=1000)            # dollars of AI spend for the night
    cloud_minutes: int = Field(default=60, ge=0, le=1440)
    gpu_minutes: Optional[int] = Field(default=None, ge=0, le=10_000)   # left out: autopilot's GPU minutes a day (autopilot.py)
    run_minutes: Optional[int] = Field(default=None, ge=1, le=360)      # the longest single run approved without the head; left
                                                                         # out: autopilot's longest run, so the two agree
    rounds: int = Field(default=3, ge=1, le=ROUNDS_MAX)
    per_round: int = Field(default=4, ge=1, le=PER_ROUND_MAX)


_LIVE: "weakref.WeakSet" = weakref.WeakSet()
_LOOP_LOCK = threading.Lock()
_LOOP_STARTED = False


def _start_loop() -> None:
    global _LOOP_STARTED
    with _LOOP_LOCK:
        if not _LOOP_STARTED:
            _LOOP_STARTED = True
            threading.Thread(target=Campaigns._loop, daemon=True, name="relay-nights").start()


class Campaigns:
    def __init__(self, hub, start: bool = True):
        """hub: store, now, SYSTEM, labs, tasks, hypotheses, hosted, experiments, cloud, lab_changed."""
        self.hub = hub
        self.lock = threading.Lock()
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            for t, col, kind in (("campaigns", "spent0", "REAL NOT NULL DEFAULT 0"), ("campaign_runs", "cloud", "INTEGER NOT NULL DEFAULT 0")):
                if col not in {r["name"] for r in c.execute(f"PRAGMA table_info({t})")}:
                    c.execute(f"ALTER TABLE {t} ADD COLUMN {col} {kind}")
        if start:
            _LIVE.add(self)
            _start_loop()

    @staticmethod
    def _loop() -> None:
        """One thread for the process ticks every hub, so hubs made and dropped (tests, reloads) never pile up threads."""
        while True:
            time.sleep(TICK)
            for nights in list(_LIVE):
                try:
                    nights.tick()
                except Exception:                 # a bad night never takes the loop down; the next tick tries again
                    log.exception("overnight tick failed")

    # ------------------------------------------------------------ reading
    def row(self, c, cid: str):
        r = c.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not r:
            raise CampaignError(f"No overnight run {cid}.")
        return r

    def running(self, c, lab_id: str):
        return c.execute("SELECT * FROM campaigns WHERE lab=? AND status='running'", (lab_id,)).fetchone()

    def run_cap(self, c, lab_id: str) -> Optional[float]:
        """For run_code: the longest one cell may run under tonight's lease (its per-run limit, and the time left)."""
        k = self.running(c, lab_id)
        return None if not k else max(0.0, min(k["run_min"] * 60, k["ends"] - self.hub.now()))

    def spent(self, c, k) -> float:
        """AI spend since the night began: everything the lab spent minus what it had spent before, so a task that
        started earlier and keeps working still counts."""
        from .modelcalls import lab_spent
        return max(0.0, lab_spent(c, k["lab"]) - k["spent0"])

    def budget_left(self, c, lab_id: str) -> Optional[float]:
        """For an agent's every turn: dollars the running night still allows (None when no night runs)."""
        k = self.running(c, lab_id)
        return None if not k else k["budget"] - self.spent(c, k)

    def cloud_left(self, c, lab_id: str) -> Optional[float]:
        """For run_code: seconds of cloud time the running night still allows, reservations included."""
        k = self.running(c, lab_id)
        return None if not k else (k["cloud_min"] - self.cloud_used(c, k) - self.reserved(c, k["id"], cloud=True)) * 60

    def reserved(self, c, cid: str, cloud: bool = False, gpu: bool = False) -> float:
        """Minutes held by runs approved under the lease that haven't finished (they count before they start)."""
        q = ("SELECT COALESCE(SUM(r.minutes), 0) FROM campaign_runs r JOIN experiments x ON x.id=r.experiment WHERE r.campaign=?"
             " AND x.status IN ('approved','running')" + (" AND r.cloud=1" if cloud else "") + (" AND r.gpu=1" if gpu else ""))
        return c.execute(q, (cid,)).fetchone()[0]

    def cloud_used(self, c, k) -> float:
        """Minutes of cloud time the lab used since the night began (calls, approved runs, reruns)."""
        cloud = getattr(self.hub, "cloud", None)
        if not cloud:
            return 0.0
        lab = self.hub.labs.row(c, k["lab"])
        used = (lab["cloud_limit"] if "cloud_limit" in lab.keys() else 0) * 60 - cloud.lab_left(c, lab)
        return max(0.0, (used - k["cloud0"]) / 60)

    def gpu_used(self, c, cid: str) -> int:
        """GPU minutes granted under the lease (held in full from approval: a GPU run's time is paid as asked)."""
        return c.execute("SELECT COALESCE(SUM(minutes), 0) FROM campaign_runs WHERE campaign=? AND gpu=1", (cid,)).fetchone()[0]

    def out(self, c, k) -> dict:
        hyps = [dict(h) | {"round": r["round"]} for r in c.execute("SELECT * FROM campaign_hyps WHERE campaign=? ORDER BY round", (k["id"],))
                for h in [c.execute("SELECT id, text, status, reason, bar, decided_by FROM hypotheses WHERE id=?", (r["hypothesis"],)).fetchone()] if h]
        counts = {s: sum(1 for h in hyps if h["status"] == s) for s in ("survived", "falsified", "inconclusive", "testing", "untested")}
        saved = json.loads(k["report"]) if k["report"] else None
        if saved:                                 # a finished night is what it was when it ended, not what the lab is now
            hyps, counts = saved.get("hypotheses", hyps), saved["counts"]
        models = saved.get("models", []) if saved else self.models_chosen(c, k)
        return {"id": k["id"], "lab": k["lab"], "head": k["head"], "status": k["status"], "started": k["started"], "ends": k["ends"],
                "models": models,
                "finished": k["finished"], "stop_reason": k["stop_reason"], "round": k["round"], "rounds": k["rounds"], "per_round": k["per_round"],
                "lease": {"budget": k["budget"], "cloud_minutes": k["cloud_min"], "gpu_minutes": k["gpu_min"], "run_minutes": k["run_min"]},
                "spent": saved["spent"] if saved else round(self.spent(c, k), 4),
                "cloud_used": saved["cloud_used"] if saved else round(self.cloud_used(c, k), 1),
                "gpu_used": saved["gpu_used"] if saved else self.gpu_used(c, k["id"]),
                "proposing": bool(k["proposing"]), "tested": saved["tested"] if saved else sum(1 for h in hyps if h["status"] not in ("untested", "withdrawn")),
                "counts": counts, "hypotheses": hyps,
                "report": json.loads(k["report"]) if k["report"] else None}

    def models_chosen(self, c, k) -> list:
        """The models this night chose for its tasks without asking anyone (choose.py), as the morning summary says them."""
        out = []
        cols = {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}
        if "model_pick" not in cols:
            return out
        for t in c.execute("SELECT id, what, model_pick FROM lab_tasks WHERE lab=? AND model_pick IS NOT NULL ORDER BY id", (k["lab"],)):
            try:
                hist = json.loads(t["model_pick"]).get("history") or []
            except ValueError:
                continue
            for x in hist:
                if x.get("by") == "auto" and x.get("night") == k["id"]:
                    w = " ".join((t["what"] or "").split()).split(" ")
                    out.append({"task": t["id"], "model": x.get("model"), "line": f"Chose {x['to']} for “{' '.join(w[:8])}{'…' if len(w) > 8 else ''}” (auto, overnight)"})
        return out

    def of_lab(self, me: str, lab_ref) -> list:
        with self.hub.store.ro() as c:
            lab = self.hub.labs.find(c, me, lab_ref)
            return [self.out(c, k) for k in c.execute("SELECT * FROM campaigns WHERE lab=? ORDER BY started DESC LIMIT 20", (lab["id"],))]

    def get(self, me: str, cid: str) -> dict:
        with self.hub.store.ro() as c:
            k = self.row(c, cid)
            self.hub.labs.find(c, me, k["lab"])
            return self.out(c, k)

    # ------------------------------------------------------------ who does the work
    def workers(self, c, lab_id: str) -> list:
        """Members that work on their own right now (run by BouncingMoon, or a listening helper), with their roles."""
        hosted = self.hub.hosted
        return [(m["handle"], m["role"]) for m in c.execute("SELECT handle, role FROM lab_members WHERE lab=? ORDER BY joined, rowid", (lab_id,))
                if m["role"] != "head" and hosted.works_alone(c, m["handle"])]

    def load(self, c, h: str) -> int:
        return c.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner=? AND status IN ('waiting','working')", (h,)).fetchone()[0]

    # ------------------------------------------------------------ starting and stopping
    def start(self, me: dict, lab_ref, body: CampaignIn) -> dict:
        hub = self.hub
        with hub.store.tx() as c:
            lab = hub.labs.find(c, me["handle"], lab_ref)
            if lab["head"] != me["handle"]:
                raise CampaignError(f"Only the lab's head ({lab['head']}) starts an overnight run: it spends their money.")
            if "paused" in lab.keys() and lab["paused"]:
                raise CampaignError("Everything is stopped in this notebook: nothing new starts. Resume it first.")
            if self.running(c, lab["id"]):
                raise CampaignError("An overnight run is already going in this lab.")
            if not self.workers(c, lab["id"]):
                raise CampaignError("No one in this lab works on their own yet. Add Claude, GPT, Gemini or Grok, or Claude Code or Codex.")
            from .autopilot import gpu_used, limits, on
            # what the head left out: on autopilot, its limits (GPU minutes: what's left of its 24 hours, one pool with the
            # day's runs, autopilot.gpu_used); autopilot off, no GPU and runs up to 15 min, as before
            lim = limits(lab)
            gpu0 = max(0, lim["gpu_day"] - gpu_used(c, lab["thread"], hub.now())) if on(lab) else 0
            body = body.model_copy(update={"gpu_minutes": gpu0 if body.gpu_minutes is None else body.gpu_minutes,
                                           "run_minutes": (lim["run_max"] if on(lab) else 15) if body.run_minutes is None else body.run_minutes})
            left = lab["budget"] - hub.hosted.spent(c, lab["id"])
            if body.budget > left + 1e-9:
                raise CampaignError(f"The lab has ${left:.2f} left of its ${lab['budget']:.2f} limit. Raise the lab's limit, or ask for less.")
            if (body.cloud_minutes or body.gpu_minutes) and getattr(hub, "cloud", None):
                lab_left = hub.cloud.lab_left(c, lab) / 60 if lab["runtime"] == "cloud" else None
                if lab_left is not None and body.cloud_minutes > lab_left + 1e-9:
                    raise CampaignError(f"The lab has {int(lab_left)} minutes of cloud time left. Raise its limit, or ask for less.")
            now = hub.now()
            cid = "nt_" + uuid.uuid4().hex[:10]
            used0 = 0.0
            if getattr(hub, "cloud", None):
                used0 = (lab["cloud_limit"] if "cloud_limit" in lab.keys() else 0) * 60 - hub.cloud.lab_left(c, lab)
            ends = body.ends if body.ends is not None else now + body.hours * 3600
            if not now < ends <= now + HOURS_MAX * 3600:
                raise CampaignError("Pick an end time within the next day.")
            from .modelcalls import lab_spent
            spent0 = lab_spent(c, lab["id"])
            c.execute("INSERT INTO campaigns(id,lab,head,status,started,ends,budget,cloud_min,gpu_min,run_min,rounds,per_round,cloud0,spent0)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (cid, lab["id"], me["handle"], "running", now, ends, body.budget, body.cloud_minutes,
                       body.gpu_minutes, body.run_minutes, body.rounds, body.per_round, used0, spent0))
            hub.labs.event(c, lab, "night", f"{me['handle']} started an overnight run: up to {body.rounds} rounds of {body.per_round} hypotheses, "
                                            f"${body.budget:.2f} of AI spend, runs up to {body.run_minutes} min approved without asking, no internet.",
                           by=me["handle"], ref=cid)
            hub.lab_changed(c, lab["thread"])
        self.tick()
        with hub.store.ro() as c:
            return self.out(c, self.row(c, cid))

    def stop(self, me: dict, cid: str) -> dict:
        with self.hub.store.tx() as c:
            k = self.row(c, cid)
            lab = self.hub.labs.find(c, me["handle"], k["lab"])
            if me["handle"] != lab["head"]:
                raise CampaignError("Only the lab's head stops an overnight run.")
            if k["status"] != "running":
                raise CampaignError("It isn't running.")
            self.finish(c, k, f"{me['handle']} stopped it.")
            return self.out(c, self.row(c, cid))

    def finish(self, c, k, why: str) -> None:
        """The night is over: the open work it gave is taken back, and the report is counted from the record."""
        hub, now = self.hub, self.hub.now()
        parked = [r["id"] for r in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND purpose='night' AND status IN ('waiting','working')",
                                             (k["lab"],)) if self.parked(c, r["id"])]       # kept: it waits for the person's answer
        c.execute("UPDATE lab_tasks SET status='dropped', stop_requested=1, touched=? WHERE lab=? AND purpose='night'"
                  f" AND status IN ('waiting','working') AND id NOT IN ({','.join('?' * len(parked))})",
                  (now, k["lab"], *parked))         # an agent mid-task stops at its next turn
        hub.hypotheses.refresh_lab(c, k["lab"])           # what was taken back no longer holds a verdict open
        for r in c.execute("SELECT x.id, x.status FROM campaign_runs r JOIN experiments x ON x.id=r.experiment WHERE r.campaign=?"
                           " AND x.status IN ('approved','running')", (k["id"],)).fetchall():
            if r["status"] == "approved":                 # approved under the lease but not started: it never will be now
                c.execute("UPDATE experiments SET status='declined', error=?, updated=? WHERE id=?",
                          ("The overnight run it was approved for ended first.", now, r["id"]))
            else:
                c.execute("UPDATE experiments SET stop_requested=1, updated=? WHERE id=?", (now, r["id"]))
        c.execute("UPDATE campaigns SET status='done', stop_reason=?, finished=? WHERE id=?", (why, now, k["id"]))
        x = self.out(c, self.row(c, k["id"]))
        survivors = [h for h in x["hypotheses"] if h["status"] == "survived"]
        report = {"tested": x["tested"], "counts": x["counts"], "spent": x["spent"], "cloud_used": x["cloud_used"], "gpu_used": x["gpu_used"],
                  "rounds": x["round"], "stop_reason": why, "hypotheses": x["hypotheses"],
                  "survivors": [{**h, "gates": json.loads(c.execute("SELECT gates FROM hypotheses WHERE id=?", (h["id"],)).fetchone()["gates"] or "{}")}
                                for h in survivors],
                  "dead_ends": [h for h in x["hypotheses"] if h["status"] in ("falsified", "inconclusive")],
                  "models": self.models_chosen(c, k)}
        c.execute("UPDATE campaigns SET report=? WHERE id=?", (json.dumps(report), k["id"]))
        lab = hub.labs.row(c, k["lab"])
        line = (f"Overnight run ended: {x['tested']} tested · {x['counts']['survived']} survived · {x['counts']['falsified']} falsified · "
                f"{x['counts']['inconclusive']} inconclusive · ${x['spent']:.2f} · {x['cloud_used']:.0f} cloud min. {why}"
                + "".join(f" {m['line']}." for m in report["models"][:5]))
        hub.labs.event(c, lab, "night", line, ref=k["id"])            # the summary; the full report is kept on the run itself
        hub.lab_changed(c, lab["thread"])

    # ------------------------------------------------------------ the loop
    def tick(self) -> None:
        chooser = getattr(self.hub, "chooser", None)
        if chooser:                                # a model waiting for a person's OK never holds a night up
            with self.hub.store.ro() as c:
                labs = [r["lab"] for r in c.execute("SELECT lab FROM campaigns WHERE status='running'")]
            for lab in labs:
                chooser.settle_night(lab)
        with self.lock:
            with self.hub.store.tx() as c:
                for k in c.execute("SELECT * FROM campaigns WHERE status='running'").fetchall():
                    c.execute("SAVEPOINT night")
                    try:
                        self._step(c, k)
                        c.execute("RELEASE night")
                    except Exception as e:            # this night only: rolled back, then ended with why
                        c.execute("ROLLBACK TO night")
                        c.execute("RELEASE night")
                        try:
                            self.finish(c, self.row(c, k["id"]), f"It stopped on a problem: {str(e)[:200]}")
                        except Exception:
                            pass
        cloud = getattr(self.hub, "cloud", None)
        if cloud:
            cloud.sweep()                          # sandboxes of tasks the night took back stop too

    def _step(self, c, k) -> None:
        hub = self.hub
        now = hub.now()
        if now >= k["ends"]:
            return self.finish(c, k, "It reached the time you set.")
        if self.spent(c, k) >= k["budget"]:
            return self.finish(c, k, "It used the night's AI budget.")
        if k["cloud_min"] and self.cloud_used(c, k) >= k["cloud_min"]:
            return self.finish(c, k, "It used the night's cloud minutes.")
        self._rivals(c, k)
        self._unstick(c, k)
        k = self.row(c, k["id"])                    # _unstick may have given the proposal to someone else
        if k["round"] == 0:
            return self._next_round(c, k)
        if k["proposing"]:
            t = c.execute("SELECT status FROM lab_tasks WHERE id=?", (k["proposing"],)).fetchone()
            if t and t["status"] in ("waiting", "working") and not self.parked(c, k["proposing"]):
                return                              # still proposing (parked on a person's answer: the night tests what's there)
            return self._assign(c, k, proposed=True)
        hyps = [r["hypothesis"] for r in c.execute("SELECT hypothesis FROM campaign_hyps WHERE campaign=? AND round=?", (k["id"], k["round"]))]
        if not all(self._settled(c, h) for h in hyps):
            return
        statuses = {h: c.execute("SELECT status, bar FROM hypotheses WHERE id=?", (h,)).fetchone() for h in hyps}
        if any(s["status"] == "survived" and s["bar"] for s in statuses.values()):
            return self.finish(c, k, "A hypothesis that would change your mind survived.")
        idle = 0 if any(s["status"] == "survived" for s in statuses.values()) else k["idle"] + 1
        c.execute("UPDATE campaigns SET idle=? WHERE id=?", (idle, k["id"]))
        if idle >= 2:
            return self.finish(c, k, "Two rounds in a row, nothing survived.")
        if k["round"] >= k["rounds"]:
            return self.finish(c, k, "It ran every round you allowed.")
        self._next_round(c, self.row(c, k["id"]))

    def _unstick(self, c, k) -> None:
        """Night work held by an agent that stopped working on its own (a helper whose computer slept) and that went
        quiet goes to another member who works on their own now, with a handover note (tasks.move): a test to a tester,
        a proposal to the lead first, a check by _rivals' rule (another company's agent than whoever made the work).
        With nobody to take it, it is taken back, so the round can settle instead of waiting until morning."""
        from .tasks import QUIET_AFTER
        now = self.hub.now()
        for t in c.execute("SELECT * FROM lab_tasks WHERE lab=? AND purpose='night' AND status IN ('waiting','working')", (k["lab"],)).fetchall():
            if self.parked(c, t["id"]) or (t["status"] == "waiting" and self.hub.tasks.not_now(c, t)):
                continue                            # it waits for a person's answer, or for a run to end: not quiet, kept
            if now - (t["touched"] or t["created"]) > QUIET_AFTER and not self.hub.hosted.works_alone(c, t["owner"]):
                proposing = bool(c.execute("SELECT 1 FROM campaigns WHERE id=? AND proposing=?", (k["id"], t["id"])).fetchone())
                if t["kind"] in ("work", "check") and self._regive(c, k, t, proposing):
                    continue
                c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (now, t["id"]))
                if proposing:
                    c.execute("UPDATE campaigns SET proposing=NULL WHERE id=?", (k["id"],))
                self.hub.hypotheses.on_finished(c, c.execute("SELECT * FROM lab_tasks WHERE id=?", (t["id"],)).fetchone())

    def parked(self, c, n: int) -> bool:
        """Task n waits for a person's answer (talk.ask): during a night only it waits; the night's other work goes on."""
        talk = getattr(self.hub, "talk", None)
        return bool(talk and talk.blocked(c, n))

    def _regive(self, c, k, t, proposing: bool) -> bool:
        """Night task t to another member who works on their own now. False when there's nobody, or it can't be given."""
        from .tasks import TaskError
        from .labs import is_blind
        lab = self.hub.labs.row(c, k["lab"])
        steps = json.loads(lab["steps"] or "[]")
        if 0 <= lab["step"] < len(steps) and is_blind(steps[lab["step"]]):
            return False                            # a blind step: the handover would show one agent's work to another
        if t["kind"] == "check":
            work = c.execute("SELECT * FROM lab_tasks WHERE id=?", (t["checks"],)).fetchone()
            if not work:
                return False
            more = {x["owner"] for x in c.execute("SELECT owner FROM lab_tasks WHERE checks=? AND kind='check' AND id!=? AND status IN "
                                                    "('waiting','working','done')", (work["id"], t["id"]))}
            who = self._checker(c, k, self._makers(c, work)[0], same_ok=not more, avoid={t["owner"]} | more)   # never a 2nd copy
        else:
            others = [w for w in self.workers(c, k["lab"]) if w[0] != t["owner"]]
            pool = ([w for w in others if w[1] == "lead"] if proposing else [w for w in others if w[1] in TESTER_ROLES]) or others
            who = min(pool, key=lambda w: self.load(c, w[0]))[0] if pool else None
        if not who:
            return False
        c.execute("SAVEPOINT regive")
        try:
            m = self.hub.tasks.move(c, self.hub.SYSTEM, t, who, lab)["task"]["id"]
        except TaskError:
            c.execute("ROLLBACK TO regive")
            c.execute("RELEASE regive")
            return False
        c.execute("RELEASE regive")
        c.execute("UPDATE lab_tasks SET purpose='night', brief=? WHERE id=?", (t["brief"], m))   # the night's own brief, word for word
        if proposing:
            c.execute("UPDATE campaigns SET proposing=? WHERE id=?", (m, k["id"]))
        return True

    def _settled(self, c, hid: str) -> bool:
        """Every test of it is over, every check of those tests, and every run they started: what the gates say now is
        what the night learned. A head's decision settles it whatever is still open."""
        h = c.execute("SELECT status, decided_by FROM hypotheses WHERE id=?", (hid,)).fetchone()
        if not h:
            return True
        if h["decided_by"]:
            gone = [r["id"] for r in c.execute("SELECT id FROM lab_tasks WHERE hypothesis=? AND purpose='night' AND status IN ('waiting','working')",
                                               (hid,))]
            c.execute("UPDATE lab_tasks SET status='dropped', stop_requested=1, touched=? WHERE hypothesis=? AND purpose='night'"
                      " AND status IN ('waiting','working')", (self.hub.now(), hid))
            talk = getattr(self.hub, "talk", None)
            for n in gone:                        # what they asked the person closes with why, never silently (talk.close_asks)
                if talk is not None:
                    talk.close_asks(c, n)
            return True
        open_ = [r["id"] for r in c.execute("SELECT id FROM lab_tasks t WHERE (t.hypothesis=? OR t.checks IN (SELECT id FROM lab_tasks"
                                            " WHERE hypothesis=?)) AND t.status IN ('waiting','working')", (hid, hid))]
        if [n for n in open_ if not self.parked(c, n)]:
            return False                          # a task parked on a person's answer doesn't hold the night's round up
        runs = c.execute("SELECT 1 FROM experiments WHERE task IN (SELECT id FROM lab_tasks WHERE hypothesis=?)"
                         " AND status IN ('proposed','approved','running')", (hid,)).fetchone()
        if runs:
            return False                          # a run it started will hand its result back as a task
        if h["status"] in FINAL or open_:         # parked: the round goes on, and the idea is settled when the answer comes
            return True
        return bool(c.execute("SELECT 1 FROM lab_tasks WHERE hypothesis=? AND status IN ('done','stuck','dropped','stopped')", (hid,)).fetchone())

    def _next_round(self, c, k) -> None:
        n = k["round"] + 1
        c.execute("UPDATE campaigns SET round=?, round_started=?, proposing=NULL WHERE id=?", (n, self.hub.now(), k["id"]))
        k = self.row(c, k["id"])
        if len(self._untested(c, k)) >= k["per_round"]:
            return self._assign(c, k)
        workers = self.workers(c, k["lab"])
        if not workers:
            return self.finish(c, k, "No one in the lab could work on it any more.")
        proposer = next((h for h, role in workers if role == "lead"), workers[0][0])
        board = c.execute("SELECT id, text, status, reason FROM hypotheses WHERE lab=? ORDER BY created", (k["lab"],)).fetchall()
        dead = [f"- {b['id']} [{b['status']}] {b['text']}" + (f" ({b['reason']})" if b["reason"] else "") for b in board if b["status"] in ("falsified", "inconclusive", "withdrawn")]
        alive = [f"- {b['id']} [{b['status']}] {b['text']}" for b in board if b["status"] not in ("falsified", "inconclusive", "withdrawn")]
        lab = self.hub.labs.row(c, k["lab"])
        brief = (f"Overnight run, round {n} of {k['rounds']}. Propose up to {k['per_round']} new hypotheses for the lab's question "
                 f"({lab['question'] or lab['name']}) with propose_hypothesis, each with its test (metric, arm, baseline, higher): each one testable tonight with code on the lab's data or with "
                 "sources, and genuinely different from what's been tried (near-copies of dead ends are refused). Go deeper on what held: when "
                 "one refines an idea on the board, name it in `from` (its hy_… id). Then finish this task, listing the ids you proposed."
                 + ("\nDead ends so far (don't repeat them):\n" + "\n".join(dead[-30:]) if dead else "")
                 + ("\nOn the board:\n" + "\n".join(alive[-30:]) if alive else ""))
        t = self.hub.tasks.give(c, self.hub.SYSTEM, k["lab"], proposer, f"Propose hypotheses for round {n} of the overnight run", brief=brief)["task"]["id"]
        c.execute("UPDATE lab_tasks SET purpose='night' WHERE id=?", (t,))
        c.execute("UPDATE campaigns SET proposing=? WHERE id=?", (t, k["id"]))

    def _untested(self, c, k) -> list:
        """Hypotheses on the board no night has taken yet, oldest first."""
        code = bool(self.hub.labs.row(c, k["lab"])["runtime"])
        return [r["id"] for r in c.execute("SELECT id FROM hypotheses WHERE lab=? AND status='untested' AND id NOT IN"
                                           " (SELECT hypothesis FROM campaign_hyps)" + (" AND metric IS NOT NULL" if code else "")
                                           + " ORDER BY created", (k["lab"],))]   # with code, only a declared test can be decided

    def _assign(self, c, k, proposed: bool = False) -> None:
        """Give each of this round's hypotheses one test, spread across whoever works on their own."""
        c.execute("UPDATE campaigns SET proposing=NULL WHERE id=?", (k["id"],))
        picks = self._untested(c, k)[:k["per_round"]]
        if not picks:
            return self.finish(c, k, "There were no new hypotheses to test." if proposed else "Nothing on the board to test.")
        workers = self.workers(c, k["lab"])
        testers = [w for w in workers if w[1] in TESTER_ROLES] or workers
        if not testers:
            return self.finish(c, k, "No one in the lab could work on it any more.")
        lab = self.hub.labs.row(c, k["lab"])
        code = bool(lab["runtime"])
        for hid in picks:
            h = c.execute("SELECT text FROM hypotheses WHERE id=?", (hid,)).fetchone()
            who = min(testers, key=lambda w: self.load(c, w[0]))[0]
            brief = (f"Overnight run, round {k['round']}. Test this as directly as you can tonight. "
                     + ("Prefer code on the lab's data: print METRIC lines (name, value, seed, arm), at least 5 seeds per arm (3 is the minimum; with 3 a real effect often can't be told from chance), and keep each "
                        f"run under {k['run_min']} minutes with no internet so it's approved without waking anyone. " if code else "")
                     + "Or settle it with sources: quote the papers you open. Finish with the finding and claims that back it.")
            from .tasks import TaskError
            try:
                n = self.hub.tasks.give(c, self.hub.SYSTEM, k["lab"], who, f"Test: {h['text']}", hypothesis=hid, brief=brief)["task"]["id"]
            except TaskError as e:
                return self.finish(c, k, f"It couldn't give out the next test: {e}")
            c.execute("UPDATE lab_tasks SET purpose='night' WHERE id=?", (n,))
            c.execute("INSERT OR IGNORE INTO campaign_hyps(campaign,hypothesis,round) VALUES (?,?,?)", (k["id"], hid, k["round"]))

    def _rivals(self, c, k) -> None:
        """Finished work with backed claims gets a check by another company's agent: given by the hub, every time. Work that
        supported its hypothesis needs it to survive; a declared test that went the other way needs it to be called
        falsified (Hypotheses.confirmed_loss), whatever the work said it found."""
        from .providers import known_company
        for t in c.execute("SELECT t.* FROM lab_tasks t JOIN campaign_hyps ch ON ch.hypothesis=t.hypothesis WHERE ch.campaign=?"
                           " AND t.kind IN ('work','check') AND t.status='done'", (k["id"],)).fetchall():
            makers, lost_runs = self._makers(c, t)
            if not lost_runs:
                if t["kind"] != "work" or t["finding"] != "supports":
                    continue
                if not c.execute("SELECT 1 FROM claims WHERE task=? AND kind IN ('source','run')", (t["id"],)).fetchone():
                    continue                        # nothing backs it: the evidence gate already says so, no check needed
            theirs = {known_company(c, p) for p in makers}
            rival = lambda h_: known_company(c, h_) is not None and None not in theirs and known_company(c, h_) not in theirs
            # what stands in for a new check: one still open, or one that held and is newer than the work. A 'partly', a
            # 'fails', or a check of an earlier version doesn't.
            def stands(x):                          # an open check, or a verdict on this version of the work
                if x["status"] != "done":
                    return True
                if (x["finished"] or 0) < (t["finished"] or 0):
                    return False                    # it checked an earlier version
                if x["verdict"] in ("fails", "partly"):
                    return True                     # a verdict: the round settles on it, it isn't asked again
                return not lost_runs or bool(c.execute(f"SELECT 1 FROM evidence WHERE task=? AND ref IN ({','.join('?' * len(lost_runs))})",
                                                       (x["id"], *lost_runs)).fetchone())
            every = c.execute("SELECT id, owner, status, verdict, finished FROM lab_tasks WHERE checks=? AND kind='check' "
                              "AND status IN ('waiting','working','done')", (t["id"],)).fetchall()
            if sum(1 for x in every if x["status"] == "done") >= 2:
                continue                            # two checks were enough asking: what they said stands
            checks = [x for x in every if stands(x)]
            if any(rival(x["owner"]) for x in checks):
                continue                            # a rival has it (or had it): the lab's own checkers don't stand in
            who = self._checker(c, k, makers, same_ok=not checks)
            if not who:
                continue
            if lost_runs:
                n = self.hub.tasks.give(c, self.hub.SYSTEM, k["lab"], who, f"Check the run behind task {t['id']}: it went against its hypothesis", t["id"],
                                        brief="Overnight run. The declared test went the other way. Before that counts as falsified, open "
                                              + ", ".join(lost_runs) + " yourself (experiment_status, with this task), check its numbers are what "
                                              "it printed and its arms are labelled the right way round, and give a verdict: holds, partly or fails.")["task"]["id"]
            else:
                n = self.hub.tasks.give(c, self.hub.SYSTEM, k["lab"], who, f"Try to break task {t['id']}'s finding", t["id"],
                                        brief="Overnight run. Open every source and run it cites yourself, look for what would make it wrong "
                                              "(leakage, a weak baseline, a misread table, noise), and give a verdict: holds, partly or fails.")["task"]["id"]
            c.execute("UPDATE lab_tasks SET purpose='night' WHERE id=?", (n,))

    def _makers(self, c, t) -> tuple:
        """Who made finished task t's work, for its check: its owner, and, when the declared test went the other way,
        whoever made or cited a counted run it rests on (those runs are returned too, to be opened by the check)."""
        g = c.execute("SELECT * FROM hypotheses WHERE id=?", (t["hypothesis"],)).fetchone() if t["hypothesis"] else None
        lost_runs, makers = [], {t["owner"]}
        code = (json.loads(g["gates"] or "{}").get("code") or {}) if g else {}
        if g and g["status"] != "falsified" and code.get("why") == "wrong_way":   # a loss: the task that made or cited a counted run
            d = code.get("test") or {}
            for run in sorted({u["run"] for u in d.get("rows") or [] if u.get("run")}):
                people, tasks = self.hub.hypotheses._producers(c, g["id"], run, d.get("rows") or [])
                if t["id"] in tasks:
                    lost_runs.append(run); makers |= people
        return makers, lost_runs

    def _checker(self, c, k, makers: set, same_ok: bool, avoid=()) -> Optional[str]:
        """Who checks work made by `makers` tonight: a member who works on their own now, from another company than
        every maker; from the same company only when the lab has no other company and `same_ok`. None: nobody."""
        from .providers import known_company
        theirs = {known_company(c, p) for p in makers}
        rival = lambda h_: known_company(c, h_) is not None and None not in theirs and known_company(c, h_) not in theirs
        others = [(h_, role) for h_, role in self.workers(c, k["lab"]) if h_ not in makers and h_ not in avoid]
        rivals = [w for w in others if rival(w[0])]
        companies = {known_company(c, m["handle"]) for m in c.execute("SELECT handle FROM lab_members WHERE lab=?", (k["lab"],))} - {None}
        pool = rivals or (others if len(companies) < 2 and same_ok else [])   # same company only when the lab has no other
        return sorted(pool, key=lambda w: (w[1] not in RIVAL_ROLES, self.load(c, w[0])))[0][0] if pool else None

    # ------------------------------------------------------------ the lease: runs approved without waking the head
    def on_proposed(self, eid: str) -> None:
        """A run was proposed: if it belongs to tonight's own work and fits the lease, it's approved for the head, in one
        step with the lease check, its machine fixed and its minutes reserved before it starts."""
        hub, cloud_run, note = self.hub, False, None
        with hub.store.tx() as c:
            x = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone() if x else None
            k = self.running(c, lab["id"]) if lab else None
            if not k or x["status"] != "proposed" or hub.now() >= k["ends"] or ("paused" in lab.keys() and lab["paused"]):
                return                                # (paused: it waits for the head, as any run does)
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (x["task"],)).fetchone() if "task" in x.keys() and x["task"] else None
            if not t or t["purpose"] != "night" or t["status"] not in ("waiting", "working") or t["owner"] != x["proposed_by"]:
                return                              # not tonight's work: it waits for the head as always
            why = self.outside_lease(c, k, lab, x)
            if why:
                note = f"“{x['title']}” waits for {lab['head']}: {why}"
            else:
                runtime = lab["runtime"]
                runner = "cloud" if runtime == "cloud" else runtime
                gpu = x["preset"] == "pytorch-gpu"
                c.execute("INSERT OR IGNORE INTO campaign_runs(campaign,experiment,gpu,minutes,cloud) VALUES (?,?,?,?,?)",
                          (k["id"], eid, int(gpu), x["minutes"], int(runner == "cloud")))
                now = hub.now()
                c.execute("UPDATE experiments SET status='approved', runner=?, approved_by=?, decided=?, updated=?, sealed_only=1"
                          " WHERE id=? AND status='proposed'", (runner, lab["head"], now, now, eid))   # only a runner that cuts the net claims it
                note = f"Ran on autopilot, inside tonight's limits: “{x['title']}”, up to {x['minutes']} min, no internet, on {runner}."
                cloud_run = runner == "cloud"
                hub.lab_changed(c, lab["thread"])
            hub.labs.event(c, lab, "run", note, ref=eid)
        if cloud_run:
            start = getattr(hub.experiments.hub, "on_cloud_run", None)
            if start:
                start(eid)

    def outside_lease(self, c, k, lab, x) -> Optional[str]:
        """Why a proposed run needs the head after all, or None when the night's lease covers it."""
        from .experiments import off_goal
        og = off_goal(x)
        if og:                                       # drift: a run that breaks the notebook's rules runs only when its approver says anyway
            return f"it's off-goal: it {og}."
        if bool(x["network"]) if "network" in x.keys() else False:
            return "it needs the internet, and tonight's runs don't get it."
        if "models" in x.keys() and json.loads(x["models"] or "[]"):
            return "it calls AI models with the head's keys, which only the head approves."
        if x["minutes"] > k["run_min"]:
            return f"it asks for {x['minutes']} minutes; tonight's runs get up to {k['run_min']}."
        runtime = lab["runtime"] or ""
        if not runtime:
            return "the lab has no machine chosen for it."
        if x["runner"] not in (None, "", runtime):
            return f"it's for {x['runner']}, not the lab's own machine."
        if runtime != "cloud":                    # the lease promises no internet: only a machine that can keep that promise
            if not self.hub.experiments.sealed(c, x):
                return f"{runtime} runs code without a container, so tonight's runs couldn't be kept off the internet."
        else:
            from .sandbox import spec_of
            if spec_of(lab)["provider"] == "hf":
                return "the notebook's cloud is Hugging Face, whose Jobs always have the internet, and tonight's runs don't get it."
        if x["preset"] == "pytorch-gpu" and self.gpu_used(c, k["id"]) + x["minutes"] > k["gpu_min"]:
            return f"it needs GPU time beyond tonight's {k['gpu_min']:.0f} GPU minutes."
        if runtime == "cloud" and self.cloud_used(c, k) + self.reserved(c, k["id"], cloud=True) + x["minutes"] > k["cloud_min"]:
            return f"it could run past tonight's {k['cloud_min']:.0f} cloud minutes."
        return None


def mount(app, hub, nights: Campaigns) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except CampaignError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("LabError", "TaskError"):
                raise HTTPException(400, str(e)) from None
            raise

    @app.get("/labs/{lab_id}/nights")
    def list_(lab_id: str, me: dict = Depends(auth)):
        return guard(nights.of_lab, me["handle"], lab_id)

    @app.post("/labs/{lab_id}/nights")
    def start(lab_id: str, body: CampaignIn, me: dict = Depends(auth)):
        return guard(nights.start, me, lab_id, body)

    @app.get("/nights/{cid}")
    def show(cid: str, me: dict = Depends(auth)):
        return guard(nights.get, me["handle"], cid)

    @app.post("/nights/{cid}/stop")
    def stop(cid: str, me: dict = Depends(auth)):
        return guard(nights.stop, me, cid)
