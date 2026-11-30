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
  offered INTEGER NOT NULL, problems TEXT NOT NULL, created REAL NOT NULL);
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


def refused(c, lab: str, task: int, by: str, offered: int, problems: str, now: float) -> None:
    """A finish the hub turned down because its quotes or runs didn't hold up. Kept: it's the best proof the gate works."""
    n = len(re.findall(r"^Claim \d+:", problems, re.M)) or 1
    c.execute("INSERT INTO claim_refusals(lab,task,by,refused,offered,problems,created) VALUES (?,?,?,?,?,?,?)",
              (lab, task, by, n, max(offered, n), problems[:4000], now))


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
    """The five numbers for one lab, with what each is counted from."""
    out: dict = {"lab": lab}
    # Backed: finished work tasks, and the claims they carry
    done = [r["id"] for r in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND kind='work' AND status='done'", (lab,))]
    claims = c.execute("SELECT task, status, kind FROM claims WHERE lab=?", (lab,)).fetchall() if _has(c, "claims") else []
    in_done = [x for x in claims if x["task"] in set(done)]
    backed = sum(1 for x in in_done if x["status"] in ("verified", "abstract", "run"))
    claimless = len(set(done) - {x["task"] for x in in_done})
    out["backed"] = {"tasks": len(done), "claims": len(in_done), "backed": backed, "claimless": claimless,
                     "share": _share(backed, len(in_done)), "claimless_share": _share(claimless, len(done))}
    # Caught: refused quotes, checks that didn't hold, hypotheses the gates stopped
    ref = c.execute("SELECT COALESCE(SUM(refused),0) AS n, COUNT(*) AS times FROM claim_refusals WHERE lab=?", (lab,)).fetchone()
    sourced = sum(1 for x in claims if x["kind"] in ("source", "run"))
    checks = c.execute("SELECT verdict FROM lab_tasks WHERE lab=? AND kind='check' AND status='done'", (lab,)).fetchall()
    held_not = sum(1 for x in checks if x["verdict"] in ("fails", "partly"))
    hy = c.execute("SELECT id, status, decided_by FROM hypotheses WHERE lab=?", (lab,)).fetchall() if _has(c, "hypotheses") else []
    settled = [h for h in hy if h["status"] in ("survived", "falsified", "inconclusive") and not h["decided_by"]]
    stopped = sum(1 for h in settled if h["status"] in ("falsified", "inconclusive"))
    out["caught"] = {"refused": ref["n"], "refusals": ref["times"], "accepted": sourced,
                     "refused_share": _share(ref["n"], ref["n"] + sourced),
                     "checks": len(checks), "not_held": held_not, "not_held_share": _share(held_not, len(checks)),
                     "settled": len(settled), "stopped": stopped, "stopped_share": _share(stopped, len(settled)),
                     "head_decided": sum(1 for h in hy if h["decided_by"])}
    # Reproduced: survivors resting on runs, and whether every cited run was run again with the same result
    survivors = [h["id"] for h in hy if h["status"] == "survived"]
    on_runs, reproduced = 0, 0
    for hid in survivors:
        refs = [r["ref"] for r in c.execute(
            "SELECT DISTINCT e.ref FROM claims cl JOIN evidence e ON e.id=cl.evidence JOIN lab_tasks t ON t.id=cl.task "
            "WHERE t.hypothesis=? AND cl.kind='run'", (hid,))] if _has(c, "evidence") else []
        if not refs:
            continue
        on_runs += 1
        if all(_reproduced(c, ref) for ref in refs):
            reproduced += 1
    out["reproduced"] = {"survivors": len(survivors), "on_runs": on_runs, "reproduced": reproduced, "share": _share(reproduced, on_runs)}
    # Overturned: once survived, later not
    ever = {r["hypothesis"] for r in c.execute("SELECT hypothesis FROM hypothesis_events WHERE lab=? AND now='survived'", (lab,))}
    left = {r["hypothesis"] for r in c.execute("SELECT hypothesis FROM hypothesis_events WHERE lab=? AND was='survived'", (lab,))}
    out["overturned"] = {"ever_survived": len(ever), "overturned": len(ever & left), "share": _share(len(ever & left), len(ever))}
    # Cost per verdict: finished overnight runs
    nights = []
    if _has(c, "campaigns"):
        for k in c.execute("SELECT id, report FROM campaigns WHERE lab=? AND report IS NOT NULL ORDER BY started DESC", (lab,)):
            rep = json.loads(k["report"])
            counts = rep.get("counts") or {}
            verdicts = (counts.get("survived") or 0) + (counts.get("falsified") or 0)
            tested = rep.get("tested") or 0
            nights.append({"id": k["id"], "tested": tested, "verdicts": verdicts, "spent": rep.get("spent") or 0,
                           "per_verdict": round((rep.get("spent") or 0) / verdicts, 2) if verdicts else None,
                           "inconclusive": counts.get("inconclusive") or 0})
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
    if k["refused"] or k["accepted"] >= FEW:
        s["refused"] = f"The hub refused {k['refused']} quote{'s' if k['refused'] != 1 else ''} it couldn't find in the source, and accepted {k['accepted']}."
    if k["checks"] >= FEW:
        s["checks"] = f"{k['not_held']} of {k['checks']} checks found something that didn't hold."
    if k["settled"] >= FEW:
        s["stopped"] = f"The gates stopped {k['stopped']} of {k['settled']} hypotheses they settled."
    p = r["reproduced"]
    if p["on_runs"]:
        s["reproduced"] = f"{p['reproduced']} of {p['on_runs']} survivors resting on runs were run again with the same result."
    o = r["overturned"]
    if o["ever_survived"]:
        s["overturned"] = f"{o['overturned']} of {o['ever_survived']} hypotheses that survived were later overturned."
    done = [n for n in r["nights"] if n["tested"]]
    if done:
        last = done[:3]
        tested = sum(n["tested"] for n in last); verdicts = sum(n["verdicts"] for n in last)
        spent = sum(n["spent"] for n in last); inc = sum(n["inconclusive"] for n in last)
        s["nights"] = (f"Last {len(last)} night{'s' if len(last) != 1 else ''}: {tested} tested, {verdicts} settled, {inc} inconclusive"
                       + (f", ${spent / verdicts:.2f} per settled hypothesis." if verdicts else f", ${spent:.2f} spent with nothing settled."))
    return s


def mount(app, hub) -> None:
    from fastapi import Depends, HTTPException
    auth = hub.auth

    @app.get("/labs/{lab_id}/record")
    def record(lab_id: str, me: dict = Depends(auth)):
        with hub.store.ro() as c:
            try:
                hub.labs.find(c, me["handle"], lab_id)
            except Exception as e:
                raise HTTPException(404, str(e)) from None
            return lab_record(c, lab_id)

    @app.get("/record")
    def all_labs(me: dict = Depends(auth)):
        """Every lab's record, for the hub's owner: is the product doing what it claims, across the hub."""
        if not me.get("owner") and me.get("role") != "admin":
            raise HTTPException(403, "Only the hub's owner sees every lab's record.")
        with hub.store.ro() as c:
            return [lab_record(c, r["id"]) for r in c.execute("SELECT id FROM labs ORDER BY created DESC")]
