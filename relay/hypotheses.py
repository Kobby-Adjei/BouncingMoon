"""Hypotheses and gates: research as branches that must pass checks, not a conveyor belt of steps.

Anyone in a lab (a person or an agent) proposes a hypothesis. Work that tests it is a task linked to it. Nothing is
ever deleted: a falsified hypothesis stays, with why, so nobody runs the same dead end twice.

    untested → testing → survived | falsified | inconclusive

A hypothesis survives only when the hub's three gates pass, worked out from the record, not from anyone's say-so:

- Evidence gate: a task that tested it finished "supports" with backed claims (verified quotes or run output, see
  provenance.py), and none of its sources is a retracted paper.
- Code gate (when it was tested with runs): the runs exited cleanly, and if they reported metrics by arm, each arm
  has at least 3 seeds and the effect is bigger than the spread between seeds. Runs report metrics by printing lines
  like `METRIC name=accuracy value=41.2 seed=1 arm=short-first`; the hub reads them, so the numbers are the run's own.
- Rival gate: someone other than the author checked the supporting task and it held, from a different company when
  the lab has one. With only one company's agents in the lab, a same-company check passes, and the page says so.

A task that finishes "refutes" with backed claims falsifies it. The lab's head can always overrule (survived,
falsified, reopen), and the record says the head did. A hypothesis marked as addressing what would change the lab's
mind tells the head the moment it survives.
"""
from __future__ import annotations

import json
import math
import re
import statistics
import uuid
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS hypotheses(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, text TEXT NOT NULL, why TEXT, by TEXT NOT NULL, status TEXT NOT NULL,
  reason TEXT, bar INTEGER NOT NULL DEFAULT 0, decided_by TEXT, gates TEXT NOT NULL DEFAULT '{}',
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS hypotheses_by_lab ON hypotheses(lab, status);
CREATE TABLE IF NOT EXISTS metrics(
  id INTEGER PRIMARY KEY AUTOINCREMENT, lab TEXT NOT NULL, task INTEGER, run TEXT NOT NULL, name TEXT NOT NULL,
  value REAL NOT NULL, seed TEXT, arm TEXT, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS metrics_by_task ON metrics(task);
"""
STATUSES = ("untested", "testing", "survived", "falsified", "inconclusive")
FINDINGS = ("supports", "refutes", "inconclusive")
SEEDS_MIN = 3
METRIC_LINE = re.compile(r"^\s*METRIC\s+(.+)$", re.M)
PAIR = re.compile(r"(\w+)=(\"[^\"]*\"|\S+)")
OPEN_MAX = 60
STATUS_WORDS = {"untested": "Untested", "testing": "Testing", "survived": "Survived", "falsified": "Falsified",
                "inconclusive": "Inconclusive"}


class HypothesisError(Exception):
    pass


class HypothesisIn(BaseModel):
    text: str = Field(min_length=3, max_length=600)
    why: Optional[str] = Field(default=None, max_length=1000)
    bar: bool = False                            # it addresses what would change the lab's mind


class DecideIn(BaseModel):
    status: str
    reason: str = Field(default="", max_length=600)


WORDS_SKIP = set("a an the of on in at to for with and or is are be by from that this it its as than more less".split())


def _stem(w: str) -> str:
    return re.sub(r"(ings|ing|ed|es|s)$", "", w) if len(w) > 4 else w


def similar(a: str, b: str) -> bool:
    """Two hypotheses say much the same thing, in the same order: most of their words (in simple forms) in common and
    nearly the same sentence. The same words in another order ("A beats B" against "B beats A") is a different claim.
    A rewording with other words (synonyms) isn't caught here: the proposer is handed every dead end to avoid that."""
    import difflib
    sa = [_stem(w) for w in re.findall(r"[a-z0-9]+", a.lower()) if w not in WORDS_SKIP]
    sb = [_stem(w) for w in re.findall(r"[a-z0-9]+", b.lower()) if w not in WORDS_SKIP]
    if not sa or not sb:
        return False
    if sorted(sa) == sorted(sb) and sa != sb:
        return False                              # the same words, rearranged: likely the opposite claim
    wa, wb = set(sa), set(sb)
    overlap = len(wa & wb) / len(wa | wb)
    ordered = difflib.SequenceMatcher(None, sa, sb).ratio()
    return overlap >= 0.75 and ordered >= 0.75 or ordered >= 0.9


def parse_metrics(text: str) -> list:
    """`METRIC name=accuracy value=41.2 seed=1 arm=short-first` lines from a run's output, as data."""
    out = []
    for m in METRIC_LINE.finditer(text or ""):
        kv = {k.lower(): v.strip('"') for k, v in PAIR.findall(m.group(1))}
        try:
            value = float(kv.get("value", ""))
        except ValueError:
            continue
        if not math.isfinite(value):              # nan and inf aren't measurements, and can't be compared or sent
            continue
        if kv.get("name"):
            out.append({"name": kv["name"][:80], "value": value, "seed": (kv.get("seed") or None), "arm": (kv.get("arm") or None)})
    return out[:500]


def seed_test(rows: list) -> Optional[dict]:
    """For one metric with two or more arms: each arm's mean and seed spread, the effect (best arm minus the other
    arms' best), and whether the effect is bigger than the spread with enough seeds. None if there's nothing to test."""
    by = {}                                       # one value per (arm, seed): the last one reported; no seed, no count
    for r in rows:
        if r["arm"] and r.get("seed") not in (None, ""):
            by[(r["arm"], str(r["seed"]))] = r["value"]
    arms = {}
    for (arm, _), v in by.items():
        arms.setdefault(arm, []).append(v)
    if len(arms) < 2:
        return None
    stats = {a: {"n": len(v), "mean": statistics.fmean(v), "spread": (max(v) - min(v)) if len(v) > 1 else None} for a, v in arms.items()}
    ranked = sorted(stats, key=lambda a: stats[a]["mean"], reverse=True)
    effect = stats[ranked[0]]["mean"] - stats[ranked[1]]["mean"]
    spreads = [s["spread"] for s in stats.values() if s["spread"] is not None]
    spread = max(spreads) if spreads else None
    enough = all(s["n"] >= SEEDS_MIN for s in stats.values())
    return {"arms": stats, "best": ranked[0], "effect": effect, "spread": spread, "seeds_ok": enough,
            "beats_noise": bool(enough and spread is not None and abs(effect) > spread)}


class Hypotheses:
    def __init__(self, hub):
        """hub: store, now, post, SYSTEM, labs, tasks, provenance, person_of, news_thread."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            tcols = {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}
            for col, kind in (("hypothesis", "TEXT"), ("finding", "TEXT")):
                if col not in tcols:
                    c.execute(f"ALTER TABLE lab_tasks ADD COLUMN {col} {kind}")

    # ------------------------------------------------------------ reading
    def row(self, c, hid: str):
        r = c.execute("SELECT * FROM hypotheses WHERE id=?", (hid,)).fetchone()
        if not r:
            raise HypothesisError(f"No hypothesis {hid}.")
        return r

    def out(self, c, r) -> dict:
        tasks = [{"id": t["id"], "owner": t["owner"], "status": t["status"], "finding": t["finding"], "what": t["what"],
                  "summary": t["summary"] if "summary" in t.keys() else None}
                 for t in c.execute("SELECT * FROM lab_tasks WHERE hypothesis=? AND status!='dropped' ORDER BY id", (r["id"],))]
        return {"id": r["id"], "lab": r["lab"], "text": r["text"], "why": r["why"], "by": r["by"], "status": r["status"],
                "status_words": STATUS_WORDS[r["status"]], "reason": r["reason"], "bar": bool(r["bar"]), "decided_by": r["decided_by"],
                "gates": json.loads(r["gates"] or "{}"), "tasks": tasks, "created": r["created"], "updated": r["updated"]}

    def of_lab(self, me: str, lab_ref) -> dict:
        with self.hub.store.ro() as c:
            lab = self.hub.labs.find(c, me, lab_ref)
            order = "CASE status WHEN 'survived' THEN 0 WHEN 'testing' THEN 1 WHEN 'untested' THEN 2 WHEN 'inconclusive' THEN 3 ELSE 4 END"
            rows = c.execute(f"SELECT * FROM hypotheses WHERE lab=? ORDER BY {order}, updated DESC", (lab["id"],)).fetchall()
            return {"lab": lab["id"], "hypotheses": [self.out(c, r) for r in rows]}

    def get(self, me: str, hid: str) -> dict:
        with self.hub.store.ro() as c:
            r = self.row(c, hid)
            self.hub.labs.find(c, me, r["lab"])
            x = self.out(c, r)
            x["metrics"] = self.metrics_of(c, hid)
            return x

    def metrics_of(self, c, hid: str, supporting: bool = False) -> dict:
        """Its metrics, from the tasks that tested it (only those that support it, for the code gate)."""
        rows = [dict(m) for m in c.execute("SELECT m.name, m.value, m.seed, m.arm, m.run FROM metrics m JOIN lab_tasks t ON t.id=m.task"
                                          " WHERE t.hypothesis=?" + (" AND t.finding='supports' AND t.status='done'" if supporting else "")
                                          + " ORDER BY m.id", (hid,))]
        by = {}
        for m in rows:
            by.setdefault(m["name"], []).append(m)
        return {name: {"rows": ms, "test": seed_test(ms)} for name, ms in by.items()}

    def for_agent(self, c, lab_id: str) -> list:
        """The lab's hypotheses in a few lines each, dead ends included: what's been tried and how it ended."""
        lines = []
        for r in c.execute("SELECT * FROM hypotheses WHERE lab=? ORDER BY created", (lab_id,)):
            lines.append(f"- {r['id']} [{STATUS_WORDS[r['status']]}] {r['text']}" + (f" — {r['reason']}" if r["reason"] else ""))
        return (["Hypotheses (tested ones stay, so nobody repeats a dead end):"] + lines) if lines else []

    # ------------------------------------------------------------ proposing and linking
    def propose(self, c, me: str, lab_ref, text: str, why: Optional[str] = None, bar: bool = False) -> dict:
        lab = self.hub.labs.find(c, me, lab_ref)
        if me != self.hub.SYSTEM and me != lab["head"] and not c.execute(
                "SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
            raise HypothesisError("You're not a member of this lab: its head adds members.")
        text = " ".join((text or "").split())[:600]
        if len(text) < 3:
            raise HypothesisError("text: the hypothesis, in a sentence.")
        if c.execute("SELECT COUNT(*) FROM hypotheses WHERE lab=? AND status IN ('untested','testing')", (lab["id"],)).fetchone()[0] >= OPEN_MAX:
            raise HypothesisError(f"This lab already has {OPEN_MAX} open hypotheses. Test or drop some first.")
        same = c.execute("SELECT * FROM hypotheses WHERE lab=? AND lower(text)=lower(?)", (lab["id"], text)).fetchone()
        if not same:                              # a dead end reworded is still a dead end
            for d in c.execute("SELECT * FROM hypotheses WHERE lab=? AND status='falsified'", (lab["id"],)):
                if similar(text, d["text"]):
                    raise HypothesisError(f"That's too close to {d['id']}, which was falsified" + (f": {d['reason']}" if d["reason"] else "")
                                          + ". Try something genuinely different.")
        if same:
            raise HypothesisError(f"That's {same['id']} already ({STATUS_WORDS[same['status']]}"
                                  + (f": {same['reason']}" if same["reason"] else "") + ").")
        hid, now = "hy_" + uuid.uuid4().hex[:10], self.hub.now()
        c.execute("INSERT INTO hypotheses(id,lab,text,why,by,status,bar,created,updated) VALUES (?,?,?,?,?,?,?,?,?)",
                  (hid, lab["id"], text, (" ".join((why or "").split())[:1000] or None), me, "untested", 1 if bar else 0, now, now))
        self.hub.post(c, me, f"Hypothesis {hid}: {text}" + (" (it addresses what would change the lab's mind)" if bar else ""),
                      reply_to=lab["thread"])
        self.hub.news_thread(c, lab["thread"])
        return self.out(c, self.row(c, hid))

    def link(self, c, task: int, hid: str) -> None:
        """A task given to test a hypothesis: it's being tested now."""
        t = c.execute("SELECT lab FROM lab_tasks WHERE id=?", (task,)).fetchone()
        r = self.row(c, hid)
        if not t or t["lab"] != r["lab"]:
            raise HypothesisError(f"{hid} isn't a hypothesis in this lab.")
        c.execute("UPDATE lab_tasks SET hypothesis=? WHERE id=?", (hid, task))
        if r["status"] == "untested":
            c.execute("UPDATE hypotheses SET status='testing', updated=? WHERE id=?", (self.hub.now(), hid))

    # ------------------------------------------------------------ metrics from runs
    def record_metrics(self, c, lab: str, task: Optional[int], run: str, output: str) -> int:
        ms = parse_metrics(output)
        for m in ms:
            c.execute("INSERT INTO metrics(lab,task,run,name,value,seed,arm,created) VALUES (?,?,?,?,?,?,?,?)",
                      (lab, task, run, m["name"], m["value"], m["seed"], m["arm"], self.hub.now()))
        return len(ms)

    def on_run_end(self, c, x, status: str, said: str) -> None:
        """An experiment is over: its METRIC lines count for the task (and so the hypothesis) it was proposed for."""
        lab = c.execute("SELECT id FROM labs WHERE thread=?", (x["thread"],)).fetchone()
        task = x["task"] if "task" in x.keys() else None
        if lab and status == "done":
            self.record_metrics(c, lab["id"], task, x["id"], x["log"] or "")
        if task:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (task,)).fetchone()
            if t:
                self.on_finished(c, t)

    # ------------------------------------------------------------ the gates
    def gates(self, c, r) -> dict:
        """Each gate: {state: pass | fail | waiting | n/a, says}. Worked out from the record."""
        lab = self.hub.labs.row(c, r["lab"])
        tasks = c.execute("SELECT * FROM lab_tasks WHERE hypothesis=? AND kind='work' AND status='done'", (r["id"],)).fetchall()
        sup = [t for t in tasks if t["finding"] == "supports"]
        g = {}
        # evidence
        backed, retracted = [], []
        for t in sup:
            for cl in c.execute("SELECT * FROM claims WHERE task=? AND kind IN ('source','run')", (t["id"],)):
                backed.append(cl)
                ev = c.execute("SELECT title, retracted FROM evidence WHERE id=?", (cl["evidence"],)).fetchone()
                if ev and ev["retracted"]:
                    retracted.append(ev["title"])
        if retracted:
            g["evidence"] = {"state": "fail", "says": f"It cites a retracted paper: {retracted[0]}."}
        elif backed:
            abstract = sum(1 for b in backed if b["status"] == "abstract")
            g["evidence"] = {"state": "pass", "says": f"{len(backed)} backed claim{'s' if len(backed) != 1 else ''}"
                             + (f" ({abstract} from abstracts only)" if abstract else "") + "."}
        else:
            g["evidence"] = {"state": "waiting", "says": "No task has supported it with backed claims yet."}
        # code
        cited = [cl for t in sup for cl in c.execute("SELECT * FROM claims WHERE task=? AND kind='run'", (t["id"],))]
        has_metrics = any(c.execute("SELECT 1 FROM metrics WHERE task=?", (t["id"],)).fetchone() for t in sup)
        if not cited and not has_metrics:
            g["code"] = {"state": "n/a", "says": "Not tested with code."}
        else:
            prov = getattr(self.hub, "provenance", None)
            refs = [c.execute("SELECT ref FROM evidence WHERE id=?", (cl["evidence"],)).fetchone() for cl in cited]
            failed = [why for x in refs if x and prov for why in [prov.run_failed(c, x["ref"])] if why]
            bad = 0
            tests = [m["test"] for m in self.metrics_of(c, r["id"], supporting=True).values() if m["test"]]
            if failed:
                g["code"] = {"state": "fail", "says": f"A run it cites {failed[0]}."}
            elif tests and not all(t["seeds_ok"] for t in tests):
                g["code"] = {"state": "fail", "says": f"Each arm needs at least {SEEDS_MIN} different seeds before the effect can be told from noise."}
            elif tests and not all(t["beats_noise"] for t in tests):
                t = next(t for t in tests if not t["beats_noise"])
                g["code"] = {"state": "fail", "says": f"The effect ({t['effect']:+.3g}) is within the seed spread ({t['spread']:.3g})."}
            elif tests:
                t = tests[0]
                g["code"] = {"state": "pass", "says": f"The effect ({t['effect']:+.3g}) is bigger than the seed spread ({t['spread']:.3g})"
                                                      + (f"; {bad} run{'s' if bad != 1 else ''} failed along the way." if bad else ".")}
            else:
                g["code"] = {"state": "pass", "says": "Backed by run output" + (f"; {bad} run{'s' if bad != 1 else ''} failed along the way." if bad else ".")}
        # rival
        if not sup:
            g["rival"] = {"state": "waiting", "says": "Nothing to check yet."}
        else:
            from .providers import known_company
            prov = lambda h: known_company(c, h)
            companies = {prov(m["handle"]) for m in c.execute("SELECT handle FROM lab_members WHERE lab=?", (lab["id"],))} - {None}
            best = None
            for t in sup:
                backed = [x["id"] for x in c.execute("SELECT id FROM claims WHERE task=? AND kind IN ('source','run')", (t["id"],))]
                for k in c.execute("SELECT * FROM lab_tasks WHERE checks=? AND kind='check' AND status='done'", (t["id"],)):
                    if k["owner"] == t["owner"]:
                        continue
                    covered = {x["claim"] for x in c.execute("SELECT claim FROM claim_checks WHERE task=?", (k["id"],))}
                    if k["verdict"] in ("holds", "partly") and not set(backed) <= covered:
                        continue                  # it checked an earlier version of the work, not the claims it makes now
                    mine, theirs = prov(k["owner"]), prov(t["owner"])
                    rival = mine is not None and theirs is not None and mine != theirs
                    if k["verdict"] == "fails":
                        best = ("fail", f"{k['owner']}'s check didn't hold.")
                        break
                    if k["verdict"] == "holds" and (rival or len(companies) < 2):
                        best = best or ("pass", f"{k['owner']} ({'another company' if rival else 'the same company, or one the hub cannot confirm: the lab has no other'}) "
                                                "checked it, opening the sources itself.")
                    elif k["verdict"] in ("holds", "partly") and not best:
                        best = ("waiting", "Checked only by the same company, or only partly. A check by another company's agent is needed.")
                if best and best[0] == "fail":
                    break
            g["rival"] = {"state": best[0], "says": best[1]} if best else {"state": "waiting", "says": "Waiting for someone else to check it."}
        return g

    def evaluate(self, c, hid: str) -> Optional[str]:
        """Recompute the gates and the status they lead to (a head's decision stands until reopened)."""
        r = self.row(c, hid)
        g = self.gates(c, r)
        status, reason = r["status"], r["reason"]
        if not r["decided_by"]:
            refuted = c.execute("SELECT * FROM lab_tasks WHERE hypothesis=? AND finding='refutes' AND status='done' ORDER BY finished DESC",
                                (hid,)).fetchall()
            refuted = [t for t in refuted if c.execute("SELECT 1 FROM claims WHERE task=? AND kind IN ('source','run')", (t["id"],)).fetchone()]
            if refuted:
                status, reason = "falsified", f"{refuted[0]['owner']}: {refuted[0]['summary'] or refuted[0]['result'] or ''}"[:600]
            elif all(x["state"] in ("pass", "n/a") for x in g.values()):
                status, reason = "survived", "It passed every gate."
            elif any(x["state"] == "fail" for x in g.values()) and not c.execute(
                    "SELECT 1 FROM lab_tasks WHERE hypothesis=? AND status IN ('waiting','working')", (hid,)).fetchone():
                status, reason = "inconclusive", next(x["says"] for x in g.values() if x["state"] == "fail")
            elif (done := c.execute("SELECT * FROM lab_tasks WHERE hypothesis=? AND kind='work' AND status IN ('done','stuck') ORDER BY finished DESC",
                                    (hid,)).fetchall()) and not c.execute(
                    "SELECT 1 FROM lab_tasks WHERE hypothesis=? AND status IN ('waiting','working')", (hid,)).fetchone() and not any(
                    t["finding"] == "supports" for t in done):
                t = done[0]                               # every test is over and none supported it: not settled either way
                status, reason = "inconclusive", f"{t['owner']}: {t['summary'] or t['result'] or t['status']}"[:600]
            elif c.execute("SELECT 1 FROM lab_tasks WHERE hypothesis=?", (hid,)).fetchone():
                status, reason = "testing", None
        was = r["status"]
        c.execute("UPDATE hypotheses SET gates=?, status=?, reason=?, updated=? WHERE id=?", (json.dumps(g), status, reason, self.hub.now(), hid))
        from . import record
        record.event(c, hid, r["lab"], was, status, None, reason, self.hub.now())     # the gates moved it: kept, never overwritten
        if status != was and status in ("survived", "falsified"):
            lab = self.hub.labs.row(c, r["lab"])
            bar = status == "survived" and r["bar"]
            self.hub.post(c, self.hub.SYSTEM, f"Hypothesis {hid} {status}: {r['text']}" + (f" ({reason})" if reason else "")
                          + (" It addresses what would change the lab's mind: worth a look." if bar else ""),
                          reply_to=lab["thread"], mentions=[lab["head"]] if bar else [])
            self.hub.news_thread(c, lab["thread"])
        return status

    def on_finished(self, c, t, finding: Optional[str] = None) -> None:
        """A task is over: if it tested a hypothesis (or checked one that did), the gates are worked out again."""
        hid = t["hypothesis"] if "hypothesis" in t.keys() else None
        if not hid and t["checks"]:
            o = c.execute("SELECT hypothesis FROM lab_tasks WHERE id=?", (t["checks"],)).fetchone()
            hid = o["hypothesis"] if o else None
        if hid:
            self.evaluate(c, hid)

    # ------------------------------------------------------------ the head's call
    def decide(self, me: dict, hid: str, body: DecideIn) -> dict:
        with self.hub.store.tx() as c:
            r = self.row(c, hid)
            lab = self.hub.labs.find(c, me["handle"], r["lab"])
            if lab["head"] != me["handle"]:
                raise HypothesisError(f"Only the lab's head ({lab['head']}) decides a hypothesis.")
            if body.status == "reopen":
                c.execute("UPDATE hypotheses SET decided_by=NULL, reason=NULL, updated=? WHERE id=?", (self.hub.now(), hid))
                self.evaluate(c, hid)
            elif body.status in ("survived", "falsified", "inconclusive"):
                c.execute("UPDATE hypotheses SET status=?, reason=?, decided_by=?, updated=? WHERE id=?",
                          (body.status, " ".join(body.reason.split()) or f"{me['handle']} decided.", me["handle"], self.hub.now(), hid))
                from . import record
                record.event(c, hid, r["lab"], r["status"], body.status, me["handle"], body.reason, self.hub.now())
                self.hub.post(c, me["handle"], f"Hypothesis {hid} marked {body.status} by the head" + (f": {body.reason}" if body.reason else "."),
                              reply_to=lab["thread"])
            else:
                raise HypothesisError("status: survived, falsified, inconclusive or reopen.")
            self.hub.news_thread(c, lab["thread"])
            return self.out(c, self.row(c, hid))


def mount(app, hub, hy: Hypotheses) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except HypothesisError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("LabError", "TaskError"):
                raise HTTPException(400, str(e)) from None
            raise

    @app.get("/labs/{lab_id}/hypotheses")
    def list_(lab_id: str, me: dict = Depends(auth)):
        return guard(hy.of_lab, me["handle"], lab_id)

    @app.post("/labs/{lab_id}/hypotheses")
    def new(lab_id: str, body: HypothesisIn, me: dict = Depends(auth)):
        def run():
            with hub.store.tx() as c:
                return hy.propose(c, me["handle"], lab_id, body.text, body.why, body.bar)
        return guard(run)

    @app.get("/hypotheses/{hid}")
    def show(hid: str, me: dict = Depends(auth)):
        return guard(hy.get, me["handle"], hid)

    @app.post("/hypotheses/{hid}/decide")
    def decide(hid: str, body: DecideIn, me: dict = Depends(auth)):
        return guard(hy.decide, me, hid, body)
