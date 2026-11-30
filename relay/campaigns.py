"""Overnight runs: the lab tests hypotheses while its head sleeps, inside limits the head set, and the morning report
is counted from the record, not written by a model.

The hub owns the loop. Models only do bounded tasks inside it: propose hypotheses for a round, test one, check
another's. Everything else is code:

- The lease. Before bed the head sets: until when, the AI budget, cloud and GPU minutes, the longest single run, and
  how many rounds of how many hypotheses. While it runs, a proposed experiment that fits (on the lab's own machine,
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
import threading
import time
import uuid
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, head TEXT NOT NULL, status TEXT NOT NULL, started REAL NOT NULL, ends REAL NOT NULL,
  budget REAL NOT NULL, cloud_min REAL NOT NULL, gpu_min REAL NOT NULL, run_min INTEGER NOT NULL, rounds INTEGER NOT NULL,
  per_round INTEGER NOT NULL, round INTEGER NOT NULL DEFAULT 0, round_started REAL, idle INTEGER NOT NULL DEFAULT 0,
  proposing INTEGER, cloud0 REAL NOT NULL DEFAULT 0, stop_reason TEXT, finished REAL, report TEXT);
CREATE INDEX IF NOT EXISTS campaigns_by_lab ON campaigns(lab, status);
CREATE TABLE IF NOT EXISTS campaign_hyps(campaign TEXT NOT NULL, hypothesis TEXT NOT NULL, round INTEGER NOT NULL,
  PRIMARY KEY(campaign, hypothesis));
CREATE TABLE IF NOT EXISTS campaign_runs(campaign TEXT NOT NULL, experiment TEXT NOT NULL, gpu INTEGER NOT NULL, minutes INTEGER NOT NULL,
  PRIMARY KEY(campaign, experiment));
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
    gpu_minutes: int = Field(default=0, ge=0, le=1440)
    run_minutes: int = Field(default=15, ge=1, le=120)         # the longest single run approved without the head
    rounds: int = Field(default=3, ge=1, le=ROUNDS_MAX)
    per_round: int = Field(default=4, ge=1, le=PER_ROUND_MAX)


class Campaigns:
    def __init__(self, hub, start: bool = True):
        """hub: store, now, post, SYSTEM, labs, tasks, hypotheses, hosted, experiments, cloud, pusher, news_thread."""
        self.hub = hub
        self.lock = threading.Lock()
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
        if start:
            threading.Thread(target=self._loop, daemon=True, name="relay-nights").start()

    def _loop(self) -> None:
        while True:
            time.sleep(TICK)
            try:
                self.tick()
            except Exception:
                pass                              # a bad night never takes the loop down; the next tick tries again

    # ------------------------------------------------------------ reading
    def row(self, c, cid: str):
        r = c.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not r:
            raise CampaignError(f"No overnight run {cid}.")
        return r

    def running(self, c, lab_id: str):
        return c.execute("SELECT * FROM campaigns WHERE lab=? AND status='running'", (lab_id,)).fetchone()

    def spent(self, c, k) -> float:
        return c.execute("SELECT COALESCE(SUM(cost), 0) FROM lab_tasks WHERE lab=? AND created>=?", (k["lab"], k["started"])).fetchone()[0]

    def cloud_used(self, c, k) -> float:
        """Minutes of cloud time the lab used since the night began (calls, approved runs, reruns)."""
        cloud = getattr(self.hub, "cloud", None)
        if not cloud:
            return 0.0
        lab = self.hub.labs.row(c, k["lab"])
        used = (lab["cloud_limit"] if "cloud_limit" in lab.keys() else 0) * 60 - cloud.lab_left(c, lab)
        return max(0.0, (used - k["cloud0"]) / 60)

    def gpu_used(self, c, cid: str) -> int:
        return c.execute("SELECT COALESCE(SUM(minutes), 0) FROM campaign_runs WHERE campaign=? AND gpu=1", (cid,)).fetchone()[0]

    def out(self, c, k) -> dict:
        hyps = [dict(h) | {"round": r["round"]} for r in c.execute("SELECT * FROM campaign_hyps WHERE campaign=? ORDER BY round", (k["id"],))
                for h in [c.execute("SELECT id, text, status, reason, bar FROM hypotheses WHERE id=?", (r["hypothesis"],)).fetchone()] if h]
        counts = {s: sum(1 for h in hyps if h["status"] == s) for s in ("survived", "falsified", "inconclusive", "testing", "untested")}
        return {"id": k["id"], "lab": k["lab"], "head": k["head"], "status": k["status"], "started": k["started"], "ends": k["ends"],
                "finished": k["finished"], "stop_reason": k["stop_reason"], "round": k["round"], "rounds": k["rounds"], "per_round": k["per_round"],
                "lease": {"budget": k["budget"], "cloud_minutes": k["cloud_min"], "gpu_minutes": k["gpu_min"], "run_minutes": k["run_min"]},
                "spent": round(self.spent(c, k), 4), "cloud_used": round(self.cloud_used(c, k), 1), "gpu_used": self.gpu_used(c, k["id"]),
                "proposing": bool(k["proposing"]), "tested": len(hyps), "counts": counts, "hypotheses": hyps,
                "report": json.loads(k["report"]) if k["report"] else None}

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
            if self.running(c, lab["id"]):
                raise CampaignError("An overnight run is already going in this lab.")
            if not self.workers(c, lab["id"]):
                raise CampaignError("No one in this lab works on their own yet. Add Claude, GPT, Gemini or Grok, or Claude Code or Codex.")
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
            c.execute("INSERT INTO campaigns(id,lab,head,status,started,ends,budget,cloud_min,gpu_min,run_min,rounds,per_round,cloud0)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (cid, lab["id"], me["handle"], "running", now, ends, body.budget, body.cloud_minutes,
                       body.gpu_minutes, body.run_minutes, body.rounds, body.per_round, used0))
            hub.post(c, hub.SYSTEM, f"{me['handle']} started an overnight run: up to {body.rounds} rounds of {body.per_round} hypotheses, "
                                    f"${body.budget:.2f} of AI spend, runs up to {body.run_minutes} min approved without asking, no internet.",
                     reply_to=lab["thread"])
            hub.news_thread(c, lab["thread"])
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
        c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE lab=? AND purpose='night' AND status IN ('waiting','working')",
                  (now, k["lab"]))
        c.execute("UPDATE campaigns SET status='done', stop_reason=?, finished=? WHERE id=?", (why, now, k["id"]))
        x = self.out(c, self.row(c, k["id"]))
        survivors = [h for h in x["hypotheses"] if h["status"] == "survived"]
        report = {"tested": x["tested"], "counts": x["counts"], "spent": x["spent"], "cloud_used": x["cloud_used"], "gpu_used": x["gpu_used"],
                  "rounds": x["round"], "stop_reason": why,
                  "survivors": [{**h, "gates": json.loads(c.execute("SELECT gates FROM hypotheses WHERE id=?", (h["id"],)).fetchone()["gates"] or "{}")}
                                for h in survivors],
                  "dead_ends": [h for h in x["hypotheses"] if h["status"] in ("falsified", "inconclusive")]}
        c.execute("UPDATE campaigns SET report=? WHERE id=?", (json.dumps(report), k["id"]))
        lab = hub.labs.row(c, k["lab"])
        line = (f"Overnight run ended: {x['tested']} tested · {x['counts']['survived']} survived · {x['counts']['falsified']} falsified · "
                f"{x['counts']['inconclusive']} inconclusive · ${x['spent']:.2f} · {x['cloud_used']:.0f} cloud min. {why}")
        hub.post(c, hub.SYSTEM, line, reply_to=lab["thread"], mentions=[k["head"]] if survivors else [])
        hub.news_thread(c, lab["thread"])
        pusher = getattr(hub, "pusher", None)
        if survivors and pusher:                   # one notification, and only for a real event: something survived
            bar = [h for h in survivors if h["bar"]]
            title = "A hypothesis that would change your mind survived" if bar else f"{len(survivors)} survived the night"
            try:
                pusher.notify(k["head"], "night", title, (bar or survivors)[0]["text"][:200], f"/app#labs/{k['lab']}/night/{k['id']}",
                              tag=f"n{k['id']}")
            except Exception:
                pass

    # ------------------------------------------------------------ the loop
    def tick(self) -> None:
        with self.lock:
            with self.hub.store.tx() as c:
                for k in c.execute("SELECT * FROM campaigns WHERE status='running'").fetchall():
                    self._step(c, k)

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
        if k["round"] == 0:
            return self._next_round(c, k)
        if k["proposing"]:
            t = c.execute("SELECT status FROM lab_tasks WHERE id=?", (k["proposing"],)).fetchone()
            if t and t["status"] in ("waiting", "working"):
                return                              # still proposing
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

    def _settled(self, c, hid: str) -> bool:
        """Every test of it is over, and every check of those tests: what the gates say now is what the night learned."""
        h = c.execute("SELECT status FROM hypotheses WHERE id=?", (hid,)).fetchone()
        if not h:
            return True
        open_ = c.execute("SELECT 1 FROM lab_tasks t WHERE (t.hypothesis=? OR t.checks IN (SELECT id FROM lab_tasks WHERE hypothesis=?))"
                          " AND t.status IN ('waiting','working')", (hid, hid)).fetchone()
        if open_:
            return False
        if h["status"] in FINAL:
            return True
        return bool(c.execute("SELECT 1 FROM lab_tasks WHERE hypothesis=? AND status IN ('done','stuck','dropped')", (hid,)).fetchone())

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
        dead = [f"- {b['id']} [{b['status']}] {b['text']}" + (f" ({b['reason']})" if b["reason"] else "") for b in board if b["status"] in ("falsified", "inconclusive")]
        alive = [f"- {b['id']} [{b['status']}] {b['text']}" for b in board if b["status"] not in ("falsified", "inconclusive")]
        lab = self.hub.labs.row(c, k["lab"])
        brief = (f"Overnight run, round {n} of {k['rounds']}. Propose up to {k['per_round']} new hypotheses for the lab's question "
                 f"({lab['question'] or lab['name']}) with propose_hypothesis: each one testable tonight with code on the lab's data or with "
                 "sources, and genuinely different from what's been tried (near-copies of dead ends are refused). Then finish this task, "
                 "listing the ids you proposed."
                 + ("\nDead ends so far (don't repeat them):\n" + "\n".join(dead[-30:]) if dead else "")
                 + ("\nOn the board:\n" + "\n".join(alive[-30:]) if alive else ""))
        t = self.hub.tasks.give(c, self.hub.SYSTEM, k["lab"], proposer, f"Propose hypotheses for round {n} of the overnight run", brief=brief)["task"]["id"]
        c.execute("UPDATE lab_tasks SET purpose='night' WHERE id=?", (t,))
        c.execute("UPDATE campaigns SET proposing=? WHERE id=?", (t, k["id"]))

    def _untested(self, c, k) -> list:
        """Hypotheses on the board no night has taken yet, oldest first."""
        return [r["id"] for r in c.execute("SELECT id FROM hypotheses WHERE lab=? AND status='untested' AND id NOT IN"
                                           " (SELECT hypothesis FROM campaign_hyps) ORDER BY created", (k["lab"],))]

    def _assign(self, c, k, proposed: bool = False) -> None:
        """Give each of this round's hypotheses one test, spread across whoever works on their own."""
        c.execute("UPDATE campaigns SET proposing=NULL WHERE id=?", (k["id"],))
        picks = self._untested(c, k)[:k["per_round"]]
        if not picks:
            return self.finish(c, k, "There were no new hypotheses to test." if proposed else "Nothing on the board to test.")
        workers = self.workers(c, k["lab"])
        testers = [w for w in workers if w[1] in TESTER_ROLES] or workers
        lab = self.hub.labs.row(c, k["lab"])
        code = bool(lab["runtime"])
        for hid in picks:
            h = c.execute("SELECT text FROM hypotheses WHERE id=?", (hid,)).fetchone()
            who = min(testers, key=lambda w: self.load(c, w[0]))[0]
            brief = (f"Overnight run, round {k['round']}. Test this as directly as you can tonight. "
                     + ("Prefer code on the lab's data: print METRIC lines (name, value, seed, arm), at least 3 seeds per arm, and keep each "
                        f"run under {k['run_min']} minutes with no internet so it's approved without waking anyone. " if code else "")
                     + "Or settle it with sources: quote the papers you open. Finish with the finding and claims that back it.")
            n = self.hub.tasks.give(c, self.hub.SYSTEM, k["lab"], who, f"Test: {h['text']}", hypothesis=hid, brief=brief)["task"]["id"]
            c.execute("UPDATE lab_tasks SET purpose='night' WHERE id=?", (n,))
            c.execute("INSERT OR IGNORE INTO campaign_hyps(campaign,hypothesis,round) VALUES (?,?,?)", (k["id"], hid, k["round"]))

    def _rivals(self, c, k) -> None:
        """A test that supported its hypothesis gets a check by another company's agent: given by the hub, every time."""
        from .providers import known_company
        for t in c.execute("SELECT t.* FROM lab_tasks t JOIN campaign_hyps ch ON ch.hypothesis=t.hypothesis WHERE ch.campaign=?"
                           " AND t.kind='work' AND t.status='done' AND t.finding='supports'", (k["id"],)).fetchall():
            if c.execute("SELECT 1 FROM lab_tasks WHERE checks=? AND status!='dropped'", (t["id"],)).fetchone():
                continue
            if not c.execute("SELECT 1 FROM claims WHERE task=? AND kind IN ('source','run')", (t["id"],)).fetchone():
                continue                            # nothing backs it: the evidence gate already says so, no check needed
            mine = known_company(c, t["owner"])
            others = [(h, role) for h, role in self.workers(c, k["lab"]) if h != t["owner"]]
            if not others:
                continue
            ranked = sorted(others, key=lambda w: (not (known_company(c, w[0]) and known_company(c, w[0]) != mine),
                                                   w[1] not in RIVAL_ROLES, self.load(c, w[0])))
            who = ranked[0][0]
            n = self.hub.tasks.give(c, self.hub.SYSTEM, k["lab"], who, f"Try to break task {t['id']}'s finding", t["id"],
                                    brief="Overnight run. Open every source and run it cites yourself, look for what would make it wrong "
                                          "(leakage, a weak baseline, a misread table, noise), and give a verdict: holds, partly or fails.")["task"]["id"]
            c.execute("UPDATE lab_tasks SET purpose='night' WHERE id=?", (n,))

    # ------------------------------------------------------------ the lease: runs approved without waking the head
    def on_proposed(self, eid: str) -> None:
        hub = self.hub
        with hub.store.ro() as c:
            x = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone() if x else None
            k = self.running(c, lab["id"]) if lab else None
            if not k or x["status"] != "proposed":
                return
            why = self.outside_lease(c, k, lab, x)
        if why:
            with hub.store.tx() as c:
                hub.post(c, hub.SYSTEM, f"“{x['title']}” waits for {lab['head']}: {why}", reply_to=lab["thread"])
            return
        gpu = x["preset"] == "pytorch-gpu"
        try:
            hub.experiments.approve({"handle": lab["head"], "role": "human"}, eid, None)
        except Exception as e:
            with hub.store.tx() as c:
                hub.post(c, hub.SYSTEM, f"“{x['title']}” couldn't be approved under tonight's limits: {str(e)[:200]}", reply_to=lab["thread"])
            return
        with hub.store.tx() as c:
            c.execute("INSERT OR IGNORE INTO campaign_runs(campaign,experiment,gpu,minutes) VALUES (?,?,?,?)", (k["id"], eid, int(gpu), x["minutes"]))
            hub.post(c, hub.SYSTEM, f"Approved under tonight's limits: “{x['title']}”, up to {x['minutes']} min, no internet.", reply_to=lab["thread"])

    def outside_lease(self, c, k, lab, x) -> Optional[str]:
        """Why a proposed run needs the head after all, or None when the night's lease covers it."""
        network = bool(x["network"]) if "network" in x.keys() else False
        if network:
            return "it needs the internet, and tonight's runs don't get it."
        if x["minutes"] > k["run_min"]:
            return f"it asks for {x['minutes']} minutes; tonight's runs get up to {k['run_min']}."
        runtime = lab["runtime"] or ""
        if not runtime:
            return "the lab has no machine chosen for it."
        if x["runner"] not in (None, "", runtime):
            return f"it's for {x['runner']}, not the lab's own machine."
        if x["preset"] == "pytorch-gpu":
            if self.gpu_used(c, k["id"]) + x["minutes"] > k["gpu_min"]:
                return f"it needs GPU time beyond tonight's {k['gpu_min']:.0f} GPU minutes."
        elif runtime == "cloud" and self.cloud_used(c, k) + x["minutes"] > k["cloud_min"]:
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
