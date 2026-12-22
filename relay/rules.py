"""What must always be true of a notebook's work, whoever changes what and when: agents swapped mid-task, members taken
out, roles and models and keys changed, keys out of credit, tasks stopped. Each rule reads the database only and says
what breaks it, so the same rules run after every step of the chaos tests (tests/test_chaos.py) and can be read against
a live hub. A rule is never repaired here: a broken rule is a bug to fix where the state was written.

Rules about what happens while work runs (no call from an agent that can't work, a closed task stops spending, the hub
settles) need the simulated clock and model, so they live in the simulator (tests/sim.py).
"""
from __future__ import annotations

from typing import Optional

OPEN = ("waiting", "working")
COORDINATING = ("kickoff", "wrapup")


def _has(c, table: str, col: Optional[str] = None) -> bool:
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        return False
    return col is None or col in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}


def one_coordinator(c) -> list:
    """A step has at most one task that starts or wraps it up open at a time (two would hand the work out twice, or
    both move the lab on)."""
    if not _has(c, "lab_tasks", "purpose"):
        return []
    return [f"lab {r['lab']} step {r['step'] + 1}: {r['n']} open coordinating tasks ({r['ids']})" for r in c.execute(
        "SELECT lab, step, COUNT(*) n, GROUP_CONCAT(id) ids FROM lab_tasks WHERE purpose IN ('kickoff','wrapup')"
        " AND status IN ('waiting','working','stuck') GROUP BY lab, step HAVING n > 1")]


def owners_are_here(c) -> list:
    """Open work belongs to someone still in its notebook, and still on the hub."""
    out = []
    for r in c.execute("SELECT t.id, t.lab, t.owner, t.status FROM lab_tasks t WHERE t.status IN ('waiting','working')"
                       " AND NOT EXISTS (SELECT 1 FROM lab_members m WHERE m.lab=t.lab AND m.handle=t.owner)"):
        out.append(f"task {r['id']} is {r['status']} for {r['owner']}, who isn't in lab {r['lab']}")
    for r in c.execute("SELECT t.id, t.owner FROM lab_tasks t WHERE t.status IN ('waiting','working')"
                       " AND NOT EXISTS (SELECT 1 FROM agents a WHERE a.handle=t.owner)"):
        out.append(f"task {r['id']} is open for {r['owner']}, who no longer exists")
    return out


def moves_keep_everything(c) -> list:
    """A task taken back and given on keeps what it was: its words, its kind, what it checks, its idea, its purpose
    (starting or wrapping up a step), its lock and its fix rounds. The new owner gets a handover note when the old
    one had begun. It never goes to the one it was taken from."""
    if not _has(c, "lab_tasks", "moved_to"):
        return []
    out = []
    cols = {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}
    keep = [k for k in ("what", "kind", "checks", "hypothesis", "from_task") if k in cols]
    notes = _has(c, "task_notes")
    for a in c.execute("SELECT * FROM lab_tasks WHERE moved_to IS NOT NULL"):
        b = c.execute("SELECT * FROM lab_tasks WHERE id=?", (a["moved_to"],)).fetchone()
        if not b:
            out.append(f"task {a['id']} moved to task {a['moved_to']}, which doesn't exist")
            continue
        if a["status"] != "dropped":
            out.append(f"task {a['id']} moved on but is still {a['status']}")
        for k in keep:
            if a[k] != b[k]:
                out.append(f"task {a['id']} → {b['id']} lost its {k}: {a[k]!r} became {b[k]!r}")
        if "purpose" in cols and a["purpose"] in COORDINATING and b["purpose"] != a["purpose"]:
            out.append(f"task {a['id']} → {b['id']} lost its purpose ({a['purpose']})")
        if "full_off" in cols and a["full_off"] and not b["full_off"]:
            out.append(f"task {a['id']} → {b['id']} lost its lock (full_off)")
        if a["owner"] == b["owner"]:
            out.append(f"task {a['id']} → {b['id']} went back to the same owner, {a['owner']}")
        if "worklog" in cols and (a["worklog"] or "").strip() and notes:
            said = " ".join(x["text"] for x in c.execute("SELECT text FROM task_notes WHERE task=? AND effect=?",
                                                         (b["id"], f"handed over from task {a['id']}")))
            last = a["worklog"].splitlines()[-1][:40]
            if last not in said:
                out.append(f"task {a['id']} → {b['id']}: what {a['owner']} had looked up didn't go with it")
        if notes and a["started"] and not c.execute(
                "SELECT 1 FROM task_notes WHERE task=? AND effect=?", (b["id"], f"handed over from task {a['id']}")).fetchone() \
                and _said_anything(c, a):
            out.append(f"task {a['id']} → {b['id']}: {b['owner']} got no handover of what {a['owner']} had done")
    return out


def _said_anything(c, a) -> bool:
    """Whether the old owner had anything to hand over (what it was doing, progress, words so far, runs, notes)."""
    keys = a.keys()
    return any((a[k] or "").strip() for k in ("doing", "progress", "result", "worklog") if k in keys)


def checks_are_independent(c) -> list:
    """Nobody checks their own work."""
    return [f"check {r['id']} of task {r['checks']} is owned by its author, {r['owner']}" for r in c.execute(
        "SELECT k.id, k.checks, k.owner FROM lab_tasks k JOIN lab_tasks w ON w.id=k.checks"
        " WHERE k.kind='check' AND k.status!='dropped' AND k.owner=w.owner")]


def checks_can_end(c) -> list:
    """No open check waits on work that was taken back or on another check: it could never give a verdict that counts."""
    return [f"check {r['id']} is {r['status']} on task {r['checks']}, which is {'a check' if r['kind'] == 'check' else 'taken back'}"
            for r in c.execute("SELECT k.id, k.status, k.checks, w.kind, w.status ws FROM lab_tasks k JOIN lab_tasks w ON w.id=k.checks"
                               " WHERE k.kind='check' AND k.status IN ('waiting','working','stuck') AND (w.status='dropped' OR w.kind='check')")]


def approvals_make_no_work(c) -> list:
    """An OK ("Approve", "go ahead") replied on a task never becomes a task of its own: it approves something, or it is
    a note. (A person may still write "go ahead" to an agent in the notebook's box: that is their own ask.)"""
    from .talk import go_ahead
    return [f"task {r['id']} for {r['owner']} asks only “{r['what']}”" for r in c.execute(
        "SELECT id, owner, what FROM lab_tasks WHERE status!='dropped' AND length(what) < 60 AND brief LIKE '%which can''t act on it%'")
        if go_ahead(r["what"])]


def spend_within_budget(c, slack: float = 0.05) -> list:
    """A lab never spends past its limit by more than one call's worth."""
    if not _has(c, "labs", "budget"):
        return []
    from .modelcalls import lab_spent
    out = []
    for r in c.execute("SELECT id, budget FROM labs"):
        spent = lab_spent(c, r["id"])
        if spent > r["budget"] + slack:
            out.append(f"lab {r['id']} spent ${spent:.2f} of ${r['budget']:.2f}")
    return out


def unlicensed_stays_private(c) -> list:
    """Imported work with no licence is seen by whoever imported it alone: its notebook has no read-only link, no report
    link, and no other person in it (imports.py)."""
    if not _has(c, "imports"):
        return []
    out = []
    for r in c.execute("SELECT DISTINCT i.lab, l.share FROM imports i JOIN labs l ON l.id=i.lab WHERE i.status='made' AND i.licence IS NULL"):
        if r["share"]:
            out.append(f"lab {r['lab']} holds unlicensed imported work and has a read-only link")
        if _has(c, "report_shares") and c.execute("SELECT 1 FROM report_shares WHERE lab=?", (r["lab"],)).fetchone():
            out.append(f"lab {r['lab']} holds unlicensed imported work and has a report link")
        for m in c.execute("SELECT m.handle FROM lab_members m JOIN agents a ON a.handle=m.handle JOIN imports i ON i.lab=m.lab"
                           " WHERE m.lab=? AND a.role='human' AND m.handle!=i.by AND i.licence IS NULL", (r["lab"],)):
            out.append(f"lab {r['lab']} holds unlicensed imported work and {m['handle']} is in it")
    return out


def imported_numbers_need_a_same_rerun(c) -> list:
    """Imported numbers count toward an idea only through reruns here: every counted rerun came out the same as the
    imported run, was made after the test was locked, and none of the claim's reruns ever differed."""
    if not _has(c, "import_reruns"):
        return []
    out = []
    for r in c.execute("SELECT x.run, x.verdict, x.script, i.id imp FROM import_reruns x JOIN imported_scripts s ON s.id=x.script"
                       " JOIN imports i ON i.id=s.import WHERE x.counted=1"):
        if r["verdict"] != "same":
            out.append(f"rerun {r['run']} counts but came out {r['verdict']}")
        if c.execute("SELECT 1 FROM import_reruns x JOIN imported_scripts s ON s.id=x.script WHERE s.import=? AND x.verdict='different'",
                     (r["imp"],)).fetchone():
            out.append(f"rerun {r['run']} counts though a rerun of the same import differed")
    return out


def autopilot_within_its_limits(c) -> list:
    """Every run autopilot started fit the limits it started under (autopilot.py, kept on the run): no longer than the
    longest run, online only when runs could use the internet (or the head let its task download once), and its GPU
    minutes, with every other GPU run autopilot started in the 24 hours before it, within the GPU minutes a day."""
    if not _has(c, "experiments", "auto"):
        return []
    import json
    from .autopilot import GPU_PRESET, gpu_used
    out = []
    for r in c.execute("SELECT rowid, id, thread, minutes, preset, network, sealed_only, decided, auto FROM experiments WHERE auto IS NOT NULL"):
        try:
            lim = json.loads(r["auto"])
        except ValueError:
            out.append(f"run {r['id']} was started on autopilot with no limits kept")
            continue
        if r["minutes"] > lim.get("run_max", 0):
            out.append(f"run {r['id']} asks for {r['minutes']} minutes, past autopilot's {lim.get('run_max')}")
        if (r["network"] or not r["sealed_only"]) and not (lim.get("internet") or lim.get("grant")):
            out.append(f"run {r['id']} was let online on autopilot, which kept runs offline")
        if r["preset"] == GPU_PRESET and r["decided"] is not None:
            used = gpu_used(c, r["thread"], r["decided"], upto=r["rowid"])
            if used > lim.get("gpu_day", 0):
                out.append(f"run {r['id']} took autopilot to {used} GPU minutes in a day, past its {lim.get('gpu_day')}")
    return out


ALL = (one_coordinator, owners_are_here, moves_keep_everything, checks_are_independent, checks_can_end, approvals_make_no_work,
       spend_within_budget, unlicensed_stays_private, imported_numbers_need_a_same_rerun, autopilot_within_its_limits)


def check(c) -> list:
    """Every rule, every break: [] when all hold."""
    out = []
    for rule in ALL:
        out += [f"{rule.__name__}: {x}" for x in rule(c)]
    return out
