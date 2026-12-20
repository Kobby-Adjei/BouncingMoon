"""Lineage: where each run came from, kept as plain edges between runs, so a lab's experiments read as a history.

A run is an experiment (ex_…) or a cell an agent ran in the lab's cloud machine (code_run:N). Four kinds of edge, each
from the newer run to the older one it came from:

    version    the same experiment, edited (experiments.replaces): the old run stays and still counts
    variant    a branch: a new experiment that starts from another run's code (experiments.from_run). It is its own
               experiment and counts toward an idea only when it is linked to that idea under the usual rules
    builds_on  an agent opened another's run inside its task (experiment_status, its output, a file it made), then ran
               code in that same task; or the agent said so itself (builds_on on run_code or run_experiment)
    check      the same, inside a check task, toward a run of the task it checks

Edges are recorded by the hub as the runs are made, never edited, and never decide a verdict: the gates count runs
exactly as before. A builds_on an agent names is checked first: a run in the same lab that the agent can see (in a blind
step, nobody else's work in that step).

    run_links(from_run, to_run, kind, lab, by, created)

This module also works out what the app shows with them: two runs side by side (a line diff of their code by the
longest common subsequence, and their METRIC values per arm and seed), and the chain a proof file carries.
"""
from __future__ import annotations

import hashlib
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS run_links(
  from_run TEXT NOT NULL, to_run TEXT NOT NULL, kind TEXT NOT NULL, lab TEXT NOT NULL, by TEXT, created REAL NOT NULL,
  PRIMARY KEY(from_run, to_run, kind));
CREATE INDEX IF NOT EXISTS run_links_by_lab ON run_links(lab);
CREATE INDEX IF NOT EXISTS run_links_to ON run_links(to_run)
"""
KINDS = ("version", "variant", "builds_on", "check")
NAMED_MAX = 5                 # runs one run may name as what it builds on
DIFF_CELLS = 4_000_000        # lines × lines the plain LCS table may hold; past that, difflib's matcher does it


class LineageError(Exception):
    pass


def setup(c) -> None:
    for stmt in SCHEMA.split(";"):
        if stmt.strip():
            c.execute(stmt)
    if has(c, "labs") and has(c, "experiments"):        # versions made before edges were kept: their edge, once
        c.execute("INSERT OR IGNORE INTO run_links(from_run, to_run, kind, lab, by, created) SELECT x.id, x.replaces, 'version', l.id, "
                  "x.proposed_by, x.created FROM experiments x JOIN labs l ON l.thread=x.thread WHERE x.replaces IS NOT NULL")


def has(c, name: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone())


def sha(text: Optional[str]) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()


# ---------------------------------------------------------------- a run, by its reference
def run(c, ref: str) -> Optional[dict]:
    """{ref, lab, task, by, code, created, kind, ok, output} of a run of any kind, or None."""
    ref = str(ref or "").strip()
    if ref.startswith("code_run:"):
        n = ref.split(":", 1)[1]
        x = c.execute("SELECT * FROM code_runs WHERE id=?", (int(n),)).fetchone() if n.isdigit() and has(c, "code_runs") else None
        if not x:
            return None
        return {"ref": ref, "lab": x["lab"], "task": x["task"], "by": x["by"], "code": x["code"], "created": x["created"], "kind": "run",
                "ok": x["exit_code"] == 0, "status": "done" if x["exit_code"] == 0 else "failed", "output": (x["stdout"] or "") + "\n" + (x["stderr"] or ""),
                "replaces": None, "from_run": None, "title": f"Code run {x['id']}"}
    if not ref.startswith("ex_") or not has(c, "experiments"):
        return None
    x = c.execute("SELECT x.*, l.id AS lab_id FROM experiments x JOIN labs l ON l.thread=x.thread WHERE x.id=?", (ref,)).fetchone()
    if not x:
        return None
    k = x.keys()
    return {"ref": ref, "lab": x["lab_id"], "task": x["task"] if "task" in k else None, "by": x["proposed_by"], "code": x["code"],
            "created": x["created"], "kind": "experiment", "ok": x["status"] == "done" and x["exit_code"] == 0, "status": x["status"],
            "output": (x["log"] or "") + (f"\n{x['error']}" if x["error"] else ""), "replaces": x["replaces"] if "replaces" in k else None,
            "from_run": x["from_run"] if "from_run" in k else None, "title": x["title"]}


def link(c, lab: str, frm: str, to: str, kind: str, by: Optional[str], now: float) -> None:
    if kind not in KINDS or not frm or not to or frm == to:
        return
    c.execute("INSERT OR IGNORE INTO run_links(from_run, to_run, kind, lab, by, created) VALUES (?,?,?,?,?,?)", (frm, to, kind, lab, by, now))


def edges(c, lab: str) -> list:
    if not has(c, "run_links"):
        return []
    return [dict(e) for e in c.execute("SELECT * FROM run_links WHERE lab=? ORDER BY created, rowid", (lab,))]


# ---------------------------------------------------------------- who may see a run (a blind step)
def hidden_tasks(c, labs, lab_row, me: str) -> set:
    """The tasks a blind step keeps from `me` (the head sees everything), as the notebook, the briefing and search do."""
    if lab_row["head"] == me:
        return set()
    from .labs import step_of
    return labs.blind_hidden(c, step_of(lab_row), me)["tasks"]


def visible(c, labs, lab_row, me: str, ref: str) -> Optional[dict]:
    """The run, when it is one of this lab's and `me` can see it now; else None."""
    x = run(c, ref)
    if not x or x["lab"] != lab_row["id"]:
        return None
    if x["task"] is not None and x["task"] in hidden_tasks(c, labs, lab_row, me):
        return None
    return x


# ---------------------------------------------------------------- builds_on: named, and seen
def named(c, labs, lab_row, me: str, refs) -> list:
    """The runs an agent says a new run builds on, checked: each a run in this lab it can see. Raises LineageError."""
    if refs in (None, "", []):
        return []
    if isinstance(refs, str):
        refs = [refs]
    if not isinstance(refs, (list, tuple)):
        raise LineageError("builds_on: a run id (ex_… or code_run:N), or a list of up to 5.")
    if len({str(r or "").strip() for r in refs} - {""}) > NAMED_MAX:
        raise LineageError(f"builds_on: at most {NAMED_MAX} runs.")
    out = []
    for r in refs:
        r = str(r or "").strip()
        if not r:
            continue
        if not visible(c, labs, lab_row, me, r):
            raise LineageError(f"builds_on: {r[:40]} isn't a run in this lab that you can see.")
        if r not in out:
            out.append(r)
    return out


def file_run(c, lab: str, mid: str) -> Optional[str]:
    """The run that made a lab file: an experiment's output names it; a cloud task's file is its task's last cell."""
    if not has(c, "lab_files"):
        return None
    f = c.execute("SELECT run, task, at FROM lab_files WHERE lab=? AND file=? ORDER BY id LIMIT 1", (lab, mid)).fetchone()
    if not f:
        return None
    if f["run"]:
        return f["run"]
    if f["task"] is not None and has(c, "code_runs"):
        r = c.execute("SELECT id FROM code_runs WHERE task=? AND created<=? ORDER BY id DESC LIMIT 1", (f["task"], f["at"])).fetchone()
        if r:
            return f"code_run:{r['id']}"
    return None


def opened(c, lab: str, task: int) -> list:
    """The runs opened inside a task, in order: a run's output (experiment_status, run_code's own), or a file a run made."""
    if not has(c, "evidence"):
        return []
    out = []
    for e in c.execute("SELECT kind, ref FROM evidence WHERE lab=? AND task=? AND kind IN ('run','file') ORDER BY created, rowid", (lab, task)):
        r = e["ref"] if e["kind"] == "run" else file_run(c, lab, e["ref"])
        if r and r not in out:
            out.append(r)
    return out


def task_runs(c, lab: str, task: int) -> list:
    out = []
    if has(c, "code_runs"):
        out += [(x["created"], f"code_run:{x['id']}") for x in c.execute("SELECT id, created FROM code_runs WHERE task=? AND lab=? AND exit_code=0", (task, lab))]
    if has(c, "experiments"):
        out += [(x["created"], x["id"]) for x in c.execute(
            "SELECT x.id, x.created FROM experiments x JOIN labs l ON l.thread=x.thread WHERE x.task=? AND l.id=? AND x.status='done'", (task, lab))]
    return [r for _, r in sorted(out)]


def record(c, lab_row, task: Optional[int], me: str, new: str, named_refs: list, now: float) -> list:
    """After a run is made in a task: an edge to each run it builds on. Named ones as named; the others an agent opened
    in this task (someone else's), and in a check task, the checked task's runs. Returns the edges made."""
    lab = lab_row["id"]
    t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (task,)).fetchone() if task is not None and has(c, "lab_tasks") else None
    checked = set(task_runs(c, lab, t["checks"])) if t and t["kind"] == "check" and t["checks"] else set()
    same = run(c, new) or {}
    chain = {same.get("replaces"), same.get("from_run")}        # its version or variant edge says it already
    made = []

    def add(to, why):
        if to == new or to in chain or any(m[0] == to for m in made):
            return
        made.append((to, "check" if to in checked else why))

    for r in named_refs:
        add(r, "builds_on")
    if t is not None:
        for r in opened(c, lab, t["id"]):
            x = run(c, r)
            if x and x["lab"] == lab and x["by"] != me and (x["task"] != t["id"]):
                add(r, "builds_on")
        if checked and not any(k == "check" for _, k in made):
            for r in sorted(checked):                          # a check that ran code without opening the run first
                add(r, "check")
    for to, kind in made:
        link(c, lab, new, to, kind, me, now)
    return made


# ---------------------------------------------------------------- comparing two runs
def lcs_diff(a: list, b: list) -> list:
    """A unified line diff: [(op, line in a or None, line in b or None, text)], op ' ', '-' or '+'. The plain longest
    common subsequence, after the lines both share at the start and end are set aside."""
    pre = 0
    while pre < len(a) and pre < len(b) and a[pre] == b[pre]:
        pre += 1
    suf = 0
    while suf < len(a) - pre and suf < len(b) - pre and a[len(a) - 1 - suf] == b[len(b) - 1 - suf]:
        suf += 1
    ma, mb = a[pre:len(a) - suf], b[pre:len(b) - suf]
    out = [(" ", i + 1, i + 1, a[i]) for i in range(pre)]
    if len(ma) * len(mb) <= DIFF_CELLS:
        n, m = len(ma), len(mb)
        L = [[0] * (m + 1) for _ in range(n + 1)]
        for i in range(n - 1, -1, -1):
            row, nxt = L[i], L[i + 1]
            for j in range(m - 1, -1, -1):
                row[j] = nxt[j + 1] + 1 if ma[i] == mb[j] else max(nxt[j], row[j + 1])
        i = j = 0
        while i < n or j < m:
            if i < n and j < m and ma[i] == mb[j]:
                out.append((" ", pre + i + 1, pre + j + 1, ma[i])); i += 1; j += 1
            elif i < n and (j == m or L[i + 1][j] >= L[i][j + 1]):       # what went first, then what came in its place
                out.append(("-", pre + i + 1, None, ma[i])); i += 1
            else:
                out.append(("+", None, pre + j + 1, mb[j])); j += 1
    else:                                                       # very long code: the same answer, the faster way
        import difflib
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ma, mb, autojunk=False).get_opcodes():
            if op == "equal":
                out += [(" ", pre + i1 + k + 1, pre + j1 + k + 1, ma[i1 + k]) for k in range(i2 - i1)]
            else:
                out += [("-", pre + i + 1, None, ma[i]) for i in range(i1, i2)]
                out += [("+", None, pre + j + 1, mb[j]) for j in range(j1, j2)]
    out += [(" ", len(a) - suf + k + 1, len(b) - suf + k + 1, a[len(a) - suf + k]) for k in range(suf)]
    return out


def metric_rows(output: str) -> list:
    """A run's METRIC lines as it printed them: the first value for each (name, arm, seed) stands, as in the gates."""
    from .hypotheses import parse_metrics, seed_key
    seen, out = set(), []
    for m in parse_metrics(output or ""):
        k = (m["name"], " ".join(str(m["arm"] or "").split()), seed_key(m["seed"]))
        if k in seen:
            continue
        seen.add(k)
        out.append({"name": k[0], "arm": k[1], "seed": k[2], "value": m["value"]})
    return out


def _seed_order(s):
    return (0, int(s), "") if s is not None and s.lstrip("-").isdigit() else (1, 0, str(s))


def compare(a: dict, b: dict, metric: Optional[str] = None) -> dict:
    """Two runs (from run()) side by side: their code's line diff, and one table of their METRIC values per arm and seed
    (the metric an idea of theirs tests first, then any other they printed)."""
    la, lb = (a["code"] or "").split("\n"), (b["code"] or "").split("\n")
    d = lcs_diff(la, lb)
    ra, rb = metric_rows(a["output"]), metric_rows(b["output"])
    names = list(dict.fromkeys([m["name"] for m in ra] + [m["name"] for m in rb]))
    if metric in names:
        names.remove(metric)
        names.insert(0, metric)
    rows = []
    for name in names:
        keys = list(dict.fromkeys([(m["arm"], m["seed"]) for m in ra + rb if m["name"] == name]))
        keys.sort(key=lambda k: (k[0], _seed_order(k[1])))
        va = {(m["arm"], m["seed"]): m["value"] for m in ra if m["name"] == name}
        vb = {(m["arm"], m["seed"]): m["value"] for m in rb if m["name"] == name}
        rows += [{"name": name, "arm": arm, "seed": seed, "a": va.get((arm, seed)), "b": vb.get((arm, seed))} for arm, seed in keys]
    return {"diff": [{"op": op, "a": i, "b": j, "text": t} for op, i, j, t in d],
            "added": sum(1 for x in d if x[0] == "+"), "removed": sum(1 for x in d if x[0] == "-"), "same_code": la == lb,
            "metrics": names, "metric": names[0] if names else None, "rows": rows}


def test_of(c, x: dict) -> Optional[dict]:
    """The declared test of the idea a run tests (through its task, the task its check checks, or its own link), if any."""
    hid = None
    if x.get("task") is not None and has(c, "lab_tasks"):
        t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (x["task"],)).fetchone()
        if t and "hypothesis" in t.keys():
            hid = t["hypothesis"]
            if not hid and t["checks"]:
                k = c.execute("SELECT hypothesis FROM lab_tasks WHERE id=?", (t["checks"],)).fetchone()
                hid = k["hypothesis"] if k else None
    if not hid and has(c, "hypothesis_runs"):
        # a link made before it ran (no task): a run a task only cites counts toward nothing (hypotheses GATE_RULES 2)
        k = c.execute("SELECT hypothesis FROM hypothesis_runs WHERE run=? AND task IS NULL ORDER BY created LIMIT 1", (x["ref"],)).fetchone()
        hid = k["hypothesis"] if k else None
    h = c.execute("SELECT * FROM hypotheses WHERE id=?", (hid,)).fetchone() if hid and has(c, "hypotheses") else None
    if not h or "metric" not in h.keys() or not h["metric"]:
        return None
    return {"idea": h["id"], "metric": h["metric"], "arm": h["arm"], "baseline": h["baseline"], "higher": bool(h["higher"])}


# ---------------------------------------------------------------- the chain a proof file carries
def chain(c, ref: str, seen: Optional[set] = None) -> dict:
    """A run's history, oldest first: each version back to the first ({id, code_sha256, created}), the run it is a
    variant of (with its own chain), and the runs it builds on or checks."""
    seen = seen if seen is not None else set()
    x = run(c, ref)
    if not x:
        return {"run": ref}
    versions, at, guard = [], x, set()
    while at and at["ref"] not in guard:
        guard.add(at["ref"])
        versions.append({"id": at["ref"], "code_sha256": sha(at["code"]), "by": at["by"], "created": at["created"]})
        at = run(c, at["replaces"]) if at.get("replaces") else None
    versions.reverse()
    out = {"run": ref, "versions": versions}
    rows = [run(c, v["id"]) or {} for v in versions]
    root_from = next((r["from_run"] for r in rows if r.get("from_run")), None)
    if root_from and root_from not in seen:
        seen.add(root_from)
        out["variant_of"] = chain(c, root_from, seen)
    ids = [v["id"] for v in versions]
    if has(c, "run_links") and ids:
        q = ",".join("?" * len(ids))
        links = c.execute(f"SELECT from_run, to_run, kind, by, created FROM run_links WHERE from_run IN ({q}) AND kind IN ('builds_on','check') "
                          "ORDER BY created, rowid", ids).fetchall()
        for k in ("builds_on", "check"):
            got = [{"id": e["to_run"], "from": e["from_run"], "by": e["by"], "code_sha256": sha((run(c, e["to_run"]) or {}).get("code"))}
                   for e in links if e["kind"] == k]
            if got:
                out["builds_on" if k == "builds_on" else "checks"] = got
    return out


def receipt_part(c, refs: list) -> list:
    """The lineage of each counted run, for the signed proof file."""
    return [chain(c, r) for r in refs]


def seeds_of(c, lab: str) -> dict:
    """ref -> the set of seeds its METRIC lines used (as the gates read them)."""
    from .hypotheses import seed_key
    out = {}
    if has(c, "metrics"):
        for m in c.execute("SELECT run, seed FROM metrics WHERE lab=?", (lab,)):
            k = seed_key(m["seed"])
            if k is not None:
                out.setdefault(m["run"], set()).add(k)
    return out


def seed_words(seeds: list) -> str:
    """'seeds 1–5', 'seeds 1, 3 and 7', 'seed 2'."""
    if not seeds:
        return ""
    s = sorted(set(seeds), key=_seed_order)
    if len(s) == 1:
        return f"seed {s[0]}"
    if all(x.lstrip("-").isdigit() for x in s):
        n = [int(x) for x in s]
        if n == list(range(n[0], n[0] + len(n))):
            return f"seeds {n[0]}–{n[-1]}"
    if len(s) > 6:
        return f"{len(s)} seeds"
    return "seeds " + ", ".join(s[:-1]) + " and " + s[-1]
