"""The record: what the lab's gates actually caught, counted from the database. No model writes a word of it.

Five numbers, each a question the head (and we) need answered honestly:
- Backed: of the finished work, how much is backed by a quote the hub found or a run's output, and how much has no claims at all.
- Caught: how often the gates said no. Quotes the hub refused, checks that didn't hold, hypotheses the gates stopped.
  A gate that never says no isn't a gate.
- Reproduced: of the hypotheses that survived on a run, how many had every run they cite run again with the same result.
- Overturned: of the hypotheses that once survived, how many later left survived.
- Cost per verdict: for each finished overnight run, what it spent per survived or falsified hypothesis, and how much ended
  inconclusive.

Each comes with the counts behind it, so the sentence it becomes can be checked against raw SQL. Where a number has too little
behind it to mean anything, it says so instead of showing a percentage.
"""
from __future__ import annotations

import json
import re
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS claim_refusals(
  id INTEGER PRIMARY KEY AUTOINCREMENT, lab TEXT NOT NULL, task INTEGER NOT NULL, by TEXT NOT NULL, refused INTEGER NOT NULL,
  offered INTEGER NOT NULL, problems TEXT NOT NULL, created REAL NOT NULL, kind TEXT NOT NULL DEFAULT 'quote');
CREATE INDEX IF NOT EXISTS claim_refusals_by_lab ON claim_refusals(lab);
CREATE TABLE IF NOT EXISTS hypothesis_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, hypothesis TEXT NOT NULL, lab TEXT NOT NULL, was TEXT, now TEXT NOT NULL,
  by TEXT, reason TEXT, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS hypothesis_events_by_lab ON hypothesis_events(lab, at);
"""
FEW = 5                     # under this many behind a share, it's a count, not a percentage


def setup(store) -> None:
    with store.tx() as c:
        for stmt in SCHEMA.split(";"):
            if stmt.strip():
                c.execute(stmt)
        if "kind" not in {r["name"] for r in c.execute("PRAGMA table_info(claim_refusals)")}:
            c.execute("ALTER TABLE claim_refusals ADD COLUMN kind TEXT NOT NULL DEFAULT 'quote'")


def refused(c, lab: str, task: int, by: str, err, now: float) -> None:
    """A finish the hub turned down. Kept: it's the best proof the gate works. Only quotes the hub couldn't find (or found
    changed) count as refused quotes; a refused check verdict or a malformed claim is kept under its own kind. The same
    refusal sent again is kept once."""
    kind = "check" if getattr(err, "check", False) else ("quote" if getattr(err, "quotes", 0) else "other")
    problems = str(err)[:4000]
    last = c.execute("SELECT problems FROM claim_refusals WHERE task=? AND by=? ORDER BY id DESC LIMIT 1", (task, by)).fetchone()
    if last and last["problems"] == problems:
        return
    c.execute("INSERT INTO claim_refusals(lab,task,by,refused,offered,problems,created,kind) VALUES (?,?,?,?,?,?,?,?)",
              (lab, task, by, getattr(err, "quotes", 0), getattr(err, "offered", 0), problems, now, kind))


def event(c, hid: str, lab: str, was: Optional[str], now: str, by: Optional[str], reason: Optional[str], at: float) -> None:
    """A hypothesis changed state: by the gates (by is None) or by the head."""
    if was == now:
        return
    c.execute("INSERT INTO hypothesis_events(hypothesis,lab,was,now,by,reason,at) VALUES (?,?,?,?,?,?,?)",
              (hid, lab, was, now, by, (reason or "")[:600] or None, at))


def _share(part: int, whole: int) -> Optional[float]:
    return round(part / whole, 3) if whole >= FEW else None


def _has(c, table: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def lab_record(c, lab: str) -> dict:
    """The five numbers for one lab, with what each is counted from. Call it inside one transaction, so every count is
    taken from the same moment."""
    out: dict = {"lab": lab}
    # Backed: finished work tasks, and the claims they carry
    done = {r["id"] for r in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND kind='work' AND status='done'", (lab,))}
    claims = c.execute("SELECT task, status, kind FROM claims WHERE lab=?", (lab,)).fetchall() if _has(c, "claims") else []
    in_done = [x for x in claims if x["task"] in done]
    backed = sum(1 for x in in_done if x["status"] in ("verified", "abstract", "run"))
    claimless = len(done - {x["task"] for x in in_done})
    out["backed"] = {"tasks": len(done), "claims": len(in_done), "backed": backed, "claimless": claimless,
                     "share": _share(backed, len(in_done)), "claimless_share": _share(claimless, len(done))}
    # Caught: quotes refused out of quotes offered; explicit check verdicts; hypotheses the gates (not the head) stopped
    ref = c.execute("SELECT COALESCE(SUM(refused),0) AS n, COALESCE(SUM(offered),0) AS offered, COUNT(*) AS times "
                    "FROM claim_refusals WHERE lab=? AND kind='quote'", (lab,)).fetchone()
    accepted = sum(1 for x in in_done if x["kind"] in ("source", "run"))
    checks = c.execute("SELECT verdict FROM lab_tasks WHERE lab=? AND kind='check' AND status='done' AND verdict IS NOT NULL", (lab,)).fetchall()
    held_not = sum(1 for x in checks if x["verdict"] in ("fails", "partly"))
    hy = c.execute("SELECT id, status, decided_by FROM hypotheses WHERE lab=?", (lab,)).fetchall() if _has(c, "hypotheses") else []
    last = {}                                       # each hypothesis's latest move, and who made it
    for e in c.execute("SELECT hypothesis, now, by FROM hypothesis_events WHERE lab=? ORDER BY id", (lab,)):
        last[e["hypothesis"]] = e
    by_gates = [h for h in hy if not h["decided_by"] and h["status"] in ("survived", "falsified", "inconclusive")
                and h["id"] in last and last[h["id"]]["by"] is None and last[h["id"]]["now"] == h["status"]]
    stopped = sum(1 for h in by_gates if h["status"] in ("falsified", "inconclusive"))
    out["caught"] = {"refused": ref["n"], "offered": ref["offered"], "refusals": ref["times"], "accepted": accepted,
                     "refused_share": _share(ref["n"], ref["n"] + accepted),
                     "checks": len(checks), "not_held": held_not, "not_held_share": _share(held_not, len(checks)),
                     "unverdicted": c.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND kind='check' AND status='done' AND verdict IS NULL",
                                              (lab,)).fetchone()[0],
                     "settled": len(by_gates), "stopped": stopped, "stopped_share": _share(stopped, len(by_gates)),
                     "head_decided": sum(1 for h in hy if h["decided_by"])}
    # Reproduced: survivors the gates passed on a declared test, judged on the exact runs whose numbers decided it
    on_runs, reproduced = 0, 0
    for h in hy:
        if h["status"] != "survived" or h["decided_by"]:
            continue
        g = json.loads((c.execute("SELECT gates FROM hypotheses WHERE id=?", (h["id"],)).fetchone() or {"gates": "{}"})["gates"] or "{}")
        runs = ((g.get("code") or {}).get("test") or {}).get("runs") or []
        if not runs:
            continue
        on_runs += 1
        if all(_reproduced(c, ref) for ref in runs):
            reproduced += 1
    out["reproduced"] = {"on_runs": on_runs, "reproduced": reproduced, "share": _share(reproduced, on_runs)}
    # Overturned: the gates passed it, and later the gates took it back. The head's calls and reopened work aren't reversals.
    ever, left = set(), set()
    for e in c.execute("SELECT hypothesis, was, now, by FROM hypothesis_events WHERE lab=? ORDER BY id", (lab,)):
        if e["by"] is None and e["now"] == "survived":
            ever.add(e["hypothesis"])
        elif e["by"] is None and e["was"] == "survived" and e["now"] in ("falsified", "inconclusive") and e["hypothesis"] in ever:
            left.add(e["hypothesis"])
    out["overturned"] = {"ever_survived": len(ever), "overturned": len(left), "share": _share(len(left), len(ever))}
    # Cost per verdict: every finished overnight run, tested or not; the head's own calls don't count as verdicts
    nights = []
    if _has(c, "campaigns"):
        for k in c.execute("SELECT id, report, status FROM campaigns WHERE lab=? AND status!='running' ORDER BY started DESC", (lab,)):
            rep = json.loads(k["report"]) if k["report"] else None
            if rep is None:
                nights.append({"id": k["id"], "tested": None, "verdicts": 0, "spent": None, "per_verdict": None, "inconclusive": 0, "no_report": True})
                continue
            snap = rep.get("hypotheses") or []
            if snap:
                verdicts = sum(1 for x in snap if x.get("status") in ("survived", "falsified") and not x.get("decided_by"))
                inconclusive = sum(1 for x in snap if x.get("status") == "inconclusive")
            else:
                counts = rep.get("counts") or {}
                verdicts = (counts.get("survived") or 0) + (counts.get("falsified") or 0)
                inconclusive = counts.get("inconclusive") or 0
            spent = rep.get("spent") or 0
            nights.append({"id": k["id"], "tested": rep.get("tested") or 0, "verdicts": verdicts, "spent": spent,
                           "per_verdict": round(spent / verdicts, 2) if verdicts else None, "inconclusive": inconclusive})
    out["nights"] = nights
    out["sentences"] = sentences(out)
    return out


def _reproduced(c, ref: str) -> bool:
    """A cited run, run again with the same result: a code run with a matching rerun, or an experiment whose run again
    printed the same numbers."""
    if ref.startswith("code_run:") and _has(c, "code_reruns"):
        return bool(c.execute("SELECT 1 FROM code_reruns WHERE run=? AND same=1", (int(ref.split(":", 1)[1]),)).fetchone())
    if ref.startswith("ex_") and _has(c, "experiments"):
        from .experiments import compare
        for again in c.execute("SELECT * FROM experiments WHERE again_of=?", (ref,)).fetchall():
            v = compare(c, again)
            if v and v["verdict"] == "same":
                return True
    return False


def sentences(r: dict) -> dict:
    """The record as plain sentences, each one only when there's enough behind it to say."""
    s = {}
    b = r["backed"]
    if b["claims"] >= FEW:
        s["backed"] = (f"{b['backed']} of {b['claims']} claims in finished work are backed by a quote the hub found or a run's output"
                       + (f"; {b['claimless']} of {b['tasks']} finished tasks carry no claims at all." if b["claimless"] else "."))
    k = r["caught"]
    if k["refused"] + k["accepted"] >= FEW:
        s["refused"] = f"The hub refused {k['refused']} quote{'s' if k['refused'] != 1 else ''} it couldn't find in the source, and accepted {k['accepted']}."
    if k["checks"] >= FEW:
        s["checks"] = f"{k['not_held']} of {k['checks']} checks with a verdict found something that didn't hold."
    if k["settled"] >= FEW:
        s["stopped"] = f"The gates stopped {k['stopped']} of {k['settled']} hypotheses they settled."
    p = r["reproduced"]
    if p["on_runs"] >= FEW:
        s["reproduced"] = f"{p['reproduced']} of {p['on_runs']} survivors resting on runs were run again with the same result."
    o = r["overturned"]
    if o["ever_survived"] >= FEW:
        s["overturned"] = f"{o['overturned']} of {o['ever_survived']} hypotheses that survived were later overturned."
    nights = [n for n in r["nights"] if not n.get("no_report")][:3]
    if nights:
        tested = sum(n["tested"] for n in nights); verdicts = sum(n["verdicts"] for n in nights)
        spent = sum(n["spent"] for n in nights); inc = sum(n["inconclusive"] for n in nights)
        s["nights"] = (f"Last {len(nights)} night{'s' if len(nights) != 1 else ''}: {tested} tested, {verdicts} settled by the gates, "
                       f"{inc} inconclusive, ${spent:.2f} of AI spend" + (f" (${spent / verdicts:.2f} per settled hypothesis)." if verdicts else "."))
    return s


def mount(app, hub) -> None:
    from fastapi import Depends, HTTPException
    auth = hub.auth

    @app.get("/labs/{lab_id}/record")
    def record(lab_id: str, me: dict = Depends(auth)):
        with hub.store.tx() as c:                    # one consistent moment for every count
            try:
                lab = hub.labs.find(c, me["handle"], lab_id)
            except Exception as e:
                raise HTTPException(404, str(e)) from None
            if me["handle"] != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?",
                                                             (lab["id"], me["handle"])).fetchone():
                raise HTTPException(404, "Only the lab's current members see its record.")
            return lab_record(c, lab["id"])

    @app.get("/record")
    def all_labs(me: dict = Depends(auth)):
        """Every lab's record, for the hub's owner (or its admin key): is the product doing what it claims, across the hub."""
        if not me.get("owner") and me.get("role") != "admin":
            raise HTTPException(403, "Only the hub's owner sees every lab's record.")
        with hub.store.tx() as c:
            return [lab_record(c, r["id"]) for r in c.execute("SELECT id FROM labs ORDER BY created DESC").fetchall()]
