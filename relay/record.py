"""The record: what the lab's gates actually caught, counted from the database. No model writes a word of it.

Five numbers, each a question the head (and we) need answered honestly:
- Backed: of the finished work, how much is backed by a quote the hub found or a run's output, and how much has no claims at all.
- Caught: how often the gates said no. Quotes the hub refused (and whose), checks that didn't hold, hypotheses the gates
  stopped, counted by why: a loss, chance, too few seeds, seeds that changed nothing, a failed run. A gate that never says
  no isn't a gate.
- Rerun: of the hypotheses that survived on a run, how many gave the same numbers when every run was run again. That
  shows the code is repeatable, not that the effect is real: a lucky pass repeats perfectly on the same seeds.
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
    accepted_src = sum(1 for x in in_done if x["kind"] == "source")
    per_agent = [{"by": x["by"], "refused": x["n"], "times": x["times"]} for x in c.execute(
        "SELECT by, SUM(refused) AS n, COUNT(*) AS times FROM claim_refusals WHERE lab=? AND kind='quote' GROUP BY by ORDER BY n DESC, by", (lab,))]
    checks = c.execute("SELECT verdict FROM lab_tasks WHERE lab=? AND kind='check' AND status='done' AND verdict IS NOT NULL", (lab,)).fetchall()
    held_not = sum(1 for x in checks if x["verdict"] in ("fails", "partly"))
    hy = [dict(h) for h in c.execute("SELECT * FROM hypotheses WHERE lab=?", (lab,)).fetchall()] if _has(c, "hypotheses") else []
    last = {}                                       # each hypothesis's latest move, and who made it
    for e in c.execute("SELECT hypothesis, now, by FROM hypothesis_events WHERE lab=? ORDER BY id", (lab,)):
        last[e["hypothesis"]] = e
    by_gates = [h for h in hy if not h["decided_by"] and h["status"] in ("survived", "falsified", "inconclusive")
                and h["id"] in last and last[h["id"]]["by"] is None and last[h["id"]]["now"] == h["status"]]
    stopped = sum(1 for h in by_gates if h["status"] in ("falsified", "inconclusive"))
    why: dict = {}
    for h in by_gates:
        if h["status"] in ("falsified", "inconclusive"):
            k = _stop_reason(h)
            why[k] = why.get(k, 0) + 1
    judged = sum(1 for h in hy if (((json.loads(h["gates"] or "{}").get("code") or {}).get("test") or {}).get("p_win") is not None))
    out["caught"] = {"refused": ref["n"], "offered": ref["offered"], "refusals": ref["times"], "accepted": accepted,
                     "accepted_sources": accepted_src, "accepted_runs": accepted - accepted_src, "by_agent": per_agent,
                     "stopped_by": why, "judged": judged,
                     "refused_share": _share(ref["n"], ref["n"] + accepted),
                     "checks": len(checks), "not_held": held_not, "not_held_share": _share(held_not, len(checks)),
                     "unverdicted": c.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND kind='check' AND status='done' AND verdict IS NULL",
                                              (lab,)).fetchone()[0],
                     "settled": len(by_gates), "stopped": stopped, "stopped_share": _share(stopped, len(by_gates)),
                     "head_decided": sum(1 for h in hy if h["decided_by"])}
    # Rerun: survivors the gates passed on a declared test, every run whose numbers decided it run again with the same numbers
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
    out["rerun"] = {"on_runs": on_runs, "same": reproduced, "share": _share(reproduced, on_runs)}
    # Overturned: the gates passed it, and later the gates took it back. The head's calls and reopened work aren't reversals.
    ever = {e["hypothesis"] for e in c.execute("SELECT hypothesis FROM hypothesis_events WHERE lab=? AND by IS NULL AND now='survived'", (lab,))}
    left = {h["id"] for h in hy if h["id"] in ever and not h["decided_by"] and h["status"] in ("falsified", "inconclusive")}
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
                verdicts = sum(1 for x in snap if x.get("status") in ("survived", "falsified") and not x.get("decided_by"))   # a head's call isn't a gate's verdict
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


JUDGED = ("pass", "wrong_way", "noise", "replicate")      # declared tests that reached the p < 0.01 bar's question
STOP_WORDS = {"wrong_way": "went the wrong way", "noise": "could be chance", "few_seeds": "had too few seeds",
              "flat": "had seeds that changed nothing", "run_failed": "rested on a failed run", "source": "were refuted by a source",
              "retracted": "cited a retracted paper", "check_failed": "failed a check", "no_support": "found no support",
              "broken": "had numbers too extreme to compare", "ungrouped": "had clips that didn't say their recording",
              "declared_late": "had a test declared after a run", "pretend_bar": "counted rows for a made-up baseline arm"}


def _stop_reason(h) -> str:
    """Why the gates stopped a hypothesis: the reason kept when it was decided, else worked out from its gates."""
    if h.get("decided_why") in STOP_WORDS:
        return h["decided_why"]
    g = json.loads(h["gates"] or "{}")
    code = g.get("code") or {}
    if code.get("state") == "fail" and code.get("why") in STOP_WORDS:
        return code["why"]
    if h["status"] == "falsified":
        return "source"
    if (g.get("evidence") or {}).get("state") == "fail":
        return "retracted"
    if (g.get("rival") or {}).get("state") == "fail":
        return "check_failed"
    return "no_support"


def _reproduced(c, ref: str) -> bool:
    """A cited run, run again with the same result: a code run with a matching rerun, or an experiment whose run again
    printed the same numbers."""
    if ref.startswith("code_run:") and _has(c, "code_reruns"):
        last = c.execute("SELECT same FROM code_reruns WHERE run=? AND status!='running' ORDER BY id DESC LIMIT 1",
                         (int(ref.split(":", 1)[1]),)).fetchone()   # the latest replay decides: a later failed one undoes an earlier match
        return bool(last and last["same"] == 1)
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
        s["refused"] = (f"The hub refused {k['refused']} quote{'s' if k['refused'] != 1 else ''} it couldn't find in the source. It accepted "
                        f"{k['accepted_sources']} quoted from sources it opened and {k['accepted_runs']} from runs' own output.")
    if k["refused"] >= FEW and k["by_agent"]:
        s["by_agent"] = "Quotes refused, by agent: " + ", ".join(f"{a['by']} {a['refused']}" for a in k["by_agent"]) + "."
    if k["checks"] >= FEW:
        s["checks"] = f"{k['not_held']} of {k['checks']} checks with a verdict found something that didn't hold."
    if k["settled"] >= FEW:
        parts = [f"{n} {STOP_WORDS[w]}" for w, n in sorted(k["stopped_by"].items(), key=lambda x: (-x[1], x[0]))]
        s["stopped"] = (f"The gates stopped {k['stopped']} of {k['settled']} hypotheses they settled" + (": " + ", ".join(parts) if parts else "") + ".")
    if k["judged"] >= FEW:
        s["chance"] = (f"{k['judged']} hypotheses have a declared test judged on its planned seeds, at p < 0.01 each way. If none "
                       f"of them had a real effect, about {0.01 * k['judged']:.1f} would still clear that bar in each direction.")
    p = r["rerun"]
    if p["on_runs"] >= FEW:
        s["rerun"] = (f"{p['same']} of {p['on_runs']} survivors resting on runs gave the same numbers when run again. "
                      "That shows the code repeats, not that the effect is real.")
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
