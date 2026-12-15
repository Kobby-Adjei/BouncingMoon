"""An idea in plain words: a person says what they think is true, and its test is drafted for them to approve.

The person writes one sentence ("What do you think is true?"). The test the hub will judge it by (the metric, the new
way, the current way, which direction counts, how many runs, and the gain they expect) is then drafted for them:

- by the lab's lead, when it is an agent that works on its own (BouncingMoon runs it, or its helper is listening): it
  gets a small task whose answer is six `key: value` lines, read here when it finishes;
- by the hub itself otherwise (no lead, or a lead that is a chat app and only works when its person asks it), and
  whenever the lead's answer is missing or stuck: a deterministic reading of the sentence (`heuristic`), no model.

The draft is shown as ONE sentence, made from the fields by `sentence` and nothing else, so the words always say
exactly what will be locked: "It counts as true if <new> gets a higher <metric> than <current>, over 5 runs." The
person locks it as it is, edits the fields (folded under details) or asks for a change in their own words, which goes
back to whoever drafted it. Locking proposes the hypothesis with its test through hypotheses.propose, so every rule
there (a test declared before any result, the gates, dead ends) holds unchanged. A draft is never evidence: nothing
counts toward anything until it is locked.
"""
from __future__ import annotations

import json
import math
import re
import uuid
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS idea_drafts(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, by TEXT NOT NULL, text TEXT NOT NULL, bar INTEGER NOT NULL DEFAULT 0, refines TEXT,
  drafter TEXT, task INTEGER, status TEXT NOT NULL, fields TEXT NOT NULL DEFAULT '{}', notes TEXT NOT NULL DEFAULT '[]',
  said TEXT, hypothesis TEXT, created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idea_drafts_by_lab ON idea_drafts(lab, status);
CREATE INDEX IF NOT EXISTS idea_drafts_by_task ON idea_drafts(task);
"""
PURPOSE = "draft_test"               # the lead's task that drafts one
STATUSES = ("drafting", "ready", "locked", "dropped")
OPEN = ("drafting", "ready")
SEEDS = 5                            # runs per arm, unless the sentence or the drafter says otherwise
OPEN_MAX = 20                        # drafts open in one lab at once

# metrics people name, as the code would print them; the ones where lower is better
METRICS = ["exact match", "error rate", "win rate", "word error rate", "pass@1", "pass@k", "top-1 accuracy", "top-5 accuracy",
           "accuracy", "acc", "f1", "ece", "auroc", "auprc", "auc", "bleu", "rouge", "perplexity", "loss", "wer", "cer", "mse",
           "mae", "rmse", "r2", "precision", "recall", "latency", "throughput", "reward", "calibration error", "error",
           "score", "speed", "cost", "runtime", "memory"]
LOWER = {"ece", "loss", "perplexity", "error", "error_rate", "wer", "word_error_rate", "cer", "mse", "mae", "rmse", "latency",
         "calibration_error", "cost", "runtime", "memory"}
DOWN = r"lowers?|reduces?|decreases?|cuts?|shrinks?|lessens?|less|fewer|smaller|lower|drops?|hurts?|worsens?|slows?"
UP = r"raises?|increases?|boosts?|improves?|higher|more|greater|bigger|beats?|outperforms?|better|helps?|speeds? up|wins?"
VERBS = (r"\b(?:" + DOWN + "|" + UP + r"|gets?|gives?|yields?|leads? to|makes?|is|are|has|have|does|do|works?|scores?|"
         r"achieves?|produces?|matches?|reaches?)\b")
SKIP = set("a an the our my their its this that using use with adding add by when if we i you it".split())


class DraftError(Exception):
    pass


# ---------------------------------------------------------------- the sentence, from the fields and nothing else
def number(v) -> str:
    """A gain as people write it: 0.02, 3, -1.5 (no trailing zeros, no exponent for everyday sizes)."""
    v = float(v)
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return f"{v:.6f}".rstrip("0").rstrip(".") if 1e-6 <= abs(v) < 1e15 else f"{v:.6g}"


def complete(f: dict) -> bool:
    """Every field a test needs is there (the expected gain is optional)."""
    return bool(f.get("metric") and f.get("arm") and f.get("baseline") and f.get("higher") in (True, False)
                and isinstance(f.get("seeds"), int) and f["arm"] != f["baseline"])


def sentence(f: dict) -> Optional[str]:
    """The one sentence a person approves: worked out from the fields alone, so it can only say what will be locked.
    None while a field is missing."""
    if not complete(f):
        return None
    out = (f"It counts as true if {f['arm']} gets a {'higher' if f['higher'] else 'lower'} {f['metric']} than "
           f"{f['baseline']}, over {f['seeds']} runs")
    if f.get("predicted") is not None:
        out += f", by about {number(f['predicted'])}"
    return out + "."


# ---------------------------------------------------------------- the hub's own draft: a reading of the sentence
def _slug(words: str, keep: int = 3) -> str:
    """Words as a run's code would name an arm: lower case, joined by hyphens, a few words at most."""
    ws = [w for w in re.findall(r"[\w@.+]+", words.lower()) if w not in SKIP]
    return "-".join(ws[:keep]).strip("-.")[:40]


def _metric(text: str) -> Optional[str]:
    t = text.lower()
    hits = [(m.start(), -len(name), name) for name in METRICS for m in [re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", t)] if m]
    if not hits:
        return None
    return sorted(hits)[0][2].replace(" ", "_").replace("-", "_")


def heuristic(text: str) -> tuple:
    """(fields, found): a draft of the test read from a sentence, and which fields the sentence itself said.

    Deterministic, no model: the metric from the names people use (accuracy, ECE, loss, F1…), the direction from the verb
    ("lowers", "improves") and the metric (a lower loss is the better one), the new and current ways from "X beats Y",
    "X instead of Y", "X … than Y" or the sentence's subject, the runs from "N runs" or "N seeds", the gain from "by N"."""
    s = " ".join(str(text or "").split()).rstrip(".!")
    low = s.lower()
    found, f = set(), {}
    metric = _metric(s)
    if metric:
        found.add("metric")
    f["metric"] = metric or "score"
    lower_better = f["metric"] in LOWER
    down = re.search(r"\b(?:" + DOWN + r")\b", low)
    up = re.search(r"\b(?:" + UP + r")\b", low)
    if down and (not up or down.start() < up.start()):
        f["higher"] = False                       # "lowers ECE", "fewer errors": the new way gets the lower number
        found.add("higher")
    elif up:
        word = up.group(0)
        # "improves ECE" or "beats it on loss": better, and for these metrics better is lower
        f["higher"] = not lower_better if re.match(r"improv|better|beat|outperform|help|win", word) else True
        found.add("higher")
    else:
        f["higher"] = not lower_better
    arm = base = None
    m = (re.search(r"^(.+?)\s+(?:beats?|outperforms?|is better than|does better than|works better than|wins against)\s+(.+?)"
                   r"(?:\s+(?:on|at|in|for|by|over|across|when)\s+.*)?$", s, re.I)
         or re.search(r"^(.+?)\s+(?:instead of|rather than|in place of)\s+(.+?)(?:\s+" + VERBS + r".*)?$", s, re.I)
         or re.search(r"^(.+?)\s+(?:vs\.?|versus|compared (?:to|with))\s+(.+?)(?:[,:]|\s+" + VERBS + r".*)?$", s, re.I))
    if m:
        arm, base = m.group(1), m.group(2)
        v = re.search(VERBS, arm, re.I)            # "X instead of Y lowers ECE": X before the verb; "with X, …" too
        arm = arm[:v.start()] if v and v.start() > 0 else arm
    else:
        v = re.search(VERBS, s, re.I)
        if v and v.start() > 0:
            arm = s[:v.start()]
        t = re.search(r"\bthan\s+(?:with\s+|using\s+)?(.+?)(?:\s+(?:on|at|in|for|by|over|across|when)\s+.*|[,;].*)?$", s, re.I)
        if t:
            base = t.group(1)
    arm, base = _slug(arm or ""), _slug(base or "")
    if arm:
        found.add("arm")
    if base:
        found.add("baseline")
    f["arm"] = arm or "new"
    f["baseline"] = base if base and base != f["arm"] else "current"
    if f["arm"] == f["baseline"]:
        f["arm"] = "new"
    n = re.search(r"\b(\d{1,3})\s*(?:runs?|seeds?|repeats?|trials?)\b", low)
    f["seeds"] = min(200, max(3, int(n.group(1)))) if n else SEEDS
    if n:
        found.add("seeds")
    g = re.search(r"\bby\s+(?:about\s+|around\s+|at least\s+|~)?([+-]?\d+(?:\.\d+)?)\s*(%|percent|points?|pp)?", low)
    f["predicted"] = abs(float(g.group(1))) if g else None
    if g:
        found.add("predicted")
    return f, found


GUESSABLE = ("metric", "arm", "baseline")     # what a test is about: made up from weak signals, the person checks it before locking


def guessed_of(r) -> list:
    try:
        return [k for k in json.loads(r["guessed"] or "[]") if k in GUESSABLE] if "guessed" in r.keys() else []
    except ValueError:
        return []


def from_note(fields: dict, note: str) -> dict:
    """A person's change, in their own words, applied to a draft by the hub: `key: value` lines first, then only what
    the note itself says (a metric it names, a direction, a number of runs, a gain, "X vs Y")."""
    out = dict(fields)
    said = parse_reply(note)
    if said:
        out.update(said)
        return out
    f, found = heuristic(note)
    for k in found:
        out[k] = f[k]
    if "higher" not in found and "metric" in found and f["metric"] != fields.get("metric"):
        out["higher"] = f["metric"] not in LOWER   # a new metric brings its own direction, unless the note said one
    if out.get("arm") == out.get("baseline"):
        out["arm"] = fields.get("arm") or "new"
    return out


KEYS = {"metric": "metric", "measure": "metric", "new": "arm", "arm": "arm", "new way": "arm", "current": "baseline",
        "baseline": "baseline", "current way": "baseline", "old": "baseline", "better": "higher", "direction": "higher",
        "higher": "higher", "runs": "seeds", "seeds": "seeds", "runs per arm": "seeds", "expect": "predicted",
        "expected": "predicted", "expected gain": "predicted", "predicted": "predicted", "gain": "predicted"}


def parse_reply(text: str) -> dict:
    """The drafter's answer: `key: value` lines (metric, new, current, better, runs, expect). Only what it said."""
    out = {}
    for line in str(text or "").splitlines():
        m = re.match(r"^\s*[-*•]?\s*\**([A-Za-z][A-Za-z ]{1,20}?)\**\s*[:=]\s*(.+?)\s*$", line)
        if not m or m.group(1).lower().strip() not in KEYS:
            continue
        k, v = KEYS[m.group(1).lower().strip()], m.group(2).strip().strip("`'\"“”*").strip()
        if k in ("metric", "arm", "baseline"):
            v = v.split()[0] if k == "metric" and len(v.split()) > 1 and "_" in v.split()[0] else v
            v = re.sub(r"\s+", "_" if k == "metric" else "-", v.strip(".")).strip("-_")[:80]
            if v:
                out[k] = v.lower() if k == "metric" else v
        elif k == "higher":
            w = v.lower()
            if w.startswith(("higher", "high", "up", "more", "true", "yes")):
                out[k] = True
            elif w.startswith(("lower", "low", "down", "less", "false", "no")):
                out[k] = False
        elif k == "seeds":
            n = re.search(r"\d+", v)
            if n:
                out[k] = min(200, max(3, int(n.group(0))))
        elif k == "predicted":
            n = re.search(r"[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)?", v.replace(",", ""), re.I)
            if n and not re.match(r"^\s*(?:none|n/?a|-|—|unknown)\s*$", v, re.I):
                x = float(n.group(0))
                if math.isfinite(x):
                    out[k] = abs(x)
    return out


def clean(f: dict) -> dict:
    """Fields as they are kept: names trimmed, the direction a bool, runs a whole number in range, a finite gain or none."""
    out = {}
    for k in ("metric", "arm", "baseline"):
        v = " ".join(str(f.get(k) or "").split())[:80]
        out[k] = v
    out["higher"] = f.get("higher") if f.get("higher") in (True, False) else None
    try:
        out["seeds"] = min(200, max(3, int(f.get("seeds")))) if f.get("seeds") not in (None, "") else SEEDS
    except (TypeError, ValueError):
        raise DraftError("runs: a whole number, 3 or more.") from None
    pr = f.get("predicted")
    if pr in (None, ""):
        out["predicted"] = None
    else:
        try:
            pr = float(pr)
        except (TypeError, ValueError):
            raise DraftError("expected gain: a number in the metric's units, or leave it empty.") from None
        if not math.isfinite(pr) or abs(pr) > 1e12:
            raise DraftError("expected gain: a finite number.")
        out["predicted"] = pr
    return out


BASELINE_WORDS = re.compile(r"base|control|chance|random|silen|current|old|none|null|default|no[-_]?audio|empty", re.I)


def from_code(code: str, output: str = "") -> dict:
    """A test read from a run: the metric its METRIC lines name, the arms they print (from the code's literals, and the
    output when it already ran), which looks like the baseline, and how many seeds. Deterministic; only what it finds."""
    from .hypotheses import parse_metrics
    out, arms = {}, []
    ms = parse_metrics(output or "")
    names = [m["name"] for m in ms]
    lit = re.findall(r"METRIC[^\n\"']*?\bname=([A-Za-z_][\w.\-]*)", code or "")
    metric = (names[0] if names else None) or (lit[0] if lit else None)
    if not metric:
        return out
    out["metric"] = metric[:80]
    for m in ms:
        if m["name"] == metric and m.get("arm") and m["arm"] not in arms:
            arms.append(m["arm"])
    for a in re.findall(r"\barm=([A-Za-z0-9_][\w.\-]*)", code or ""):
        if a not in arms:
            arms.append(a)
    if len(arms) >= 2:
        base = next((a for a in arms if BASELINE_WORDS.search(a)), arms[-1])
        out["baseline"] = base[:80]
        out["arm"] = next(a for a in arms if a != base)[:80]
    elif arms:
        out["arm"] = arms[0][:80]
    seeds = {m.get("seed") for m in ms if m["name"] == metric and m.get("seed") not in (None, "")}
    n = re.search(r"\bseeds?\s*=\s*(?:range\(\s*)?(\d{1,3})", code or "")
    k = len(seeds) or (int(n.group(1)) if n else 0)
    if k:
        out["seeds"] = min(200, max(3, k))
    out["higher"] = metric.lower().replace("-", "_") not in LOWER
    return out


def ask_words(text: str, fields: Optional[dict] = None, note: str = "") -> tuple:
    """The drafter's task: what it asks, and the brief that says exactly how to answer."""
    what = f"Draft the test for this idea, before any result: “{' '.join(text.split())[:400]}”"
    brief = ("Answer in finish_task's result with exactly these six lines and nothing else:\n"
             "metric: <the METRIC name the code will print, e.g. accuracy>\n"
             "new: <the arm name for the new way, as the code will print it>\n"
             "current: <the arm name for the current way it should beat>\n"
             "better: higher or lower\n"
             "runs: <runs per arm, 3 to 200; 5 is a good default>\n"
             "expect: <the gain you expect in the metric's units, or none>\n"
             "Don't search or run anything: this only drafts the test, and the person approves it before it is locked.")
    if fields and note:
        brief += ("\nYour last draft: " + ", ".join(f"{k} {fields.get(k)}" for k in ("metric", "arm", "baseline", "higher", "seeds", "predicted"))
                  + f".\nThe person asks for this change: {note}")
    return what, brief


class Ideas:
    def __init__(self, hub):
        """hub: store, now, SYSTEM, labs, tasks, hypotheses, lab_changed (and experiments, to approve a run with its idea)."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(idea_drafts)")}
            if "run" not in cols:
                c.execute("ALTER TABLE idea_drafts ADD COLUMN run TEXT")     # drafted by the hub from a run that measures the question
            if "guessed" not in cols:      # the fields the hub made up because nobody said them: the person checks those first
                c.execute("ALTER TABLE idea_drafts ADD COLUMN guessed TEXT")

    # ------------------------------------------------------------ reading
    def row(self, c, did: str):
        r = c.execute("SELECT * FROM idea_drafts WHERE id=?", (did,)).fetchone()
        if not r:
            raise DraftError(f"No draft {did}.")
        return r

    def out(self, c, r) -> dict:
        f = json.loads(r["fields"] or "{}")
        task = None
        if r["task"]:
            t = c.execute("SELECT status FROM lab_tasks WHERE id=?", (r["task"],)).fetchone()
            task = t["status"] if t else None
        run = r["run"] if "run" in r.keys() else None
        run_out = None
        if run and not run.startswith("code_run:") and c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            x = c.execute("SELECT id, title, status FROM experiments WHERE id=?", (run,)).fetchone()
            run_out = {"id": x["id"], "title": x["title"], "status": x["status"]} if x else None
        elif run:
            run_out = {"id": run, "title": "code run", "status": "done"}
        return {"id": r["id"], "lab": r["lab"], "by": r["by"], "text": r["text"], "bar": bool(r["bar"]), "from": r["refines"],
                "drafter": r["drafter"], "status": r["status"], "fields": f, "sentence": sentence(f) if r["status"] != "drafting" else None,
                "complete": complete(f), "notes": json.loads(r["notes"] or "[]"), "said": r["said"], "hypothesis": r["hypothesis"],
                "task": r["task"], "task_status": task, "created": r["created"], "updated": r["updated"], "run": run_out,
                "guessed": guessed_of(r)}

    def of_lab(self, c, lab_id: str) -> list:
        """The open drafts of a lab, oldest first: each is a cell in the notebook until it is locked or dropped."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='idea_drafts'").fetchone():
            return []
        return [self.out(c, r) for r in c.execute("SELECT * FROM idea_drafts WHERE lab=? AND status IN ('drafting','ready') ORDER BY created",
                                                  (lab_id,))]

    def get(self, me: str, did: str) -> dict:
        with self.hub.store.ro() as c:
            r = self.row(c, did)
            self.hub.labs.find(c, me, r["lab"])
            return self.out(c, r)

    # ------------------------------------------------------------ who drafts it
    def lead(self, c, lab) -> Optional[str]:
        """The lab's lead, when it is an agent that works on its own (run by BouncingMoon, or a helper that is listening).
        A lead that is a chat app works only when its person asks it, so the hub drafts instead of waiting for it."""
        tk = self.hub.tasks
        for m in c.execute("SELECT handle FROM lab_members WHERE lab=? AND role='lead' ORDER BY joined, rowid", (lab["id"],)):
            if tk.reach(c, m["handle"])[0] in ("runs", "wakes"):
                return m["handle"]
        return None

    def _member(self, c, me: str, lab) -> None:
        if me != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
            raise DraftError("You're not a member of this notebook: its head adds members.")

    def _mine(self, c, me: str, did: str):
        r = self.row(c, did)
        lab = self.hub.labs.find(c, me, r["lab"])
        if me not in (r["by"], lab["head"]):
            raise DraftError("Only whoever wrote the idea, or the notebook's head, changes or locks its test.")
        if r["status"] not in OPEN:
            raise DraftError("That idea is already " + ("locked." if r["status"] == "locked" else "gone."))
        return r, lab

    def _by_hub(self, c, r, fields: Optional[dict] = None, said: Optional[str] = None, guessed: Optional[list] = None) -> None:
        if fields is None:
            fields, found = heuristic(r["text"])
            guessed = [k for k in GUESSABLE if k not in found]
        c.execute("UPDATE idea_drafts SET fields=?, status='ready', drafter=NULL, said=?, guessed=?, updated=? WHERE id=?",
                  (json.dumps(clean(fields)), said, json.dumps(guessed if guessed is not None else guessed_of(r)), self.hub.now(), r["id"]))

    def _ask(self, c, me: str, r, lab, lead: str, note: str = "") -> bool:
        """Give the lead the drafting task. False when it can't take one now (the hub drafts instead)."""
        what, brief = ask_words(r["text"], json.loads(r["fields"] or "{}") if note else None, note)
        try:
            n = self.hub.tasks.give(c, me, lab["id"], lead, what, brief=brief)["task"]["id"]
        except Exception:
            return False
        c.execute("UPDATE lab_tasks SET purpose=? WHERE id=?", (PURPOSE, n))
        c.execute("UPDATE idea_drafts SET drafter=?, task=?, status='drafting', said=NULL, updated=? WHERE id=?",
                  (lead, n, self.hub.now(), r["id"]))
        return True

    def _drop_task(self, c, r) -> None:
        if r["task"]:
            c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=? AND status IN ('waiting','working')",
                      (self.hub.now(), r["task"]))

    # ------------------------------------------------------------ the person's moves
    def start(self, me: str, lab_ref, text: str, bar: bool = False, refines: Optional[str] = None) -> dict:
        text = " ".join((text or "").split())[:600]
        if len(text) < 3:
            raise DraftError("Say what you think is true, in a sentence.")
        with self.hub.store.tx() as c:
            lab = self.hub.labs.find(c, me, lab_ref)
            self._member(c, me, lab)
            if c.execute("SELECT COUNT(*) FROM idea_drafts WHERE lab=? AND status IN ('drafting','ready')", (lab["id"],)).fetchone()[0] >= OPEN_MAX:
                raise DraftError(f"This notebook has {OPEN_MAX} ideas waiting for their test. Lock or delete some first.")
            refines = str(refines or "").strip() or None
            if refines and not c.execute("SELECT 1 FROM hypotheses WHERE id=? AND lab=?", (refines, lab["id"])).fetchone():
                raise DraftError("That isn't an idea in this notebook.")
            did, now = "id_" + uuid.uuid4().hex[:10], self.hub.now()
            c.execute("INSERT INTO idea_drafts(id,lab,by,text,bar,refines,status,fields,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (did, lab["id"], me, text, 1 if bar else 0, refines, "drafting", "{}", now, now))
            r = self.row(c, did)
            lead = self.lead(c, lab)
            if not (lead and lead != me and self._ask(c, me, r, lab, lead)):
                self._by_hub(c, r)
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    def edit(self, me: str, did: str, body: dict) -> dict:
        """The fields under details, edited by hand until it is locked: the sentence follows them."""
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            f = {**json.loads(r["fields"] or "{}"), **{k: v for k, v in body.items() if k in ("metric", "arm", "baseline", "higher", "seeds", "predicted")}}
            left = [k for k in guessed_of(r) if k not in body]            # what the person set is theirs, not a guess
            sets, args = ["fields=?", "updated=?", "guessed=?"], [json.dumps(clean(f)), self.hub.now(), json.dumps(left)]
            if body.get("text") is not None:
                t = " ".join(str(body["text"]).split())[:600]
                if len(t) < 3:
                    raise DraftError("Say what you think is true, in a sentence.")
                sets.append("text=?"); args.append(t)
            if body.get("bar") is not None:
                sets.append("bar=?"); args.append(1 if body["bar"] else 0)
            if "refines" in body:                   # the idea on the board this one goes deeper on, or none
                ref = str(body["refines"] or "").strip() or None
                if ref and not c.execute("SELECT 1 FROM hypotheses WHERE id=? AND lab=?", (ref, lab["id"])).fetchone():
                    raise DraftError("That isn't an idea in this notebook.")
                sets.append("refines=?"); args.append(ref)
            if r["status"] == "drafting":           # edited by hand: it's the person's draft now, not a drafting task's
                self._drop_task(c, r)
                sets += ["status='ready'", "drafter=NULL"]
            c.execute(f"UPDATE idea_drafts SET {', '.join(sets)} WHERE id=?", args + [did])
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    def change(self, me: str, did: str, note: str) -> dict:
        """Change…: the person's note goes to whoever drafted it, which revises it (the lead as a new task; the hub at once)."""
        note = " ".join((note or "").split())[:1000]
        if not note:
            raise DraftError("Say what to change.")
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            notes = json.loads(r["notes"] or "[]") + [{"by": me, "text": note, "at": self.hub.now()}]
            c.execute("UPDATE idea_drafts SET notes=? WHERE id=?", (json.dumps(notes[-20:]), did))
            self._drop_task(c, r)
            old = json.loads(r["fields"] or "{}") or heuristic(r["text"])[0]
            new = from_note(old, note)
            left = [k for k in guessed_of(r) if new.get(k) == old.get(k)]       # what the note changed is the person's now
            c.execute("UPDATE idea_drafts SET fields=?, guessed=? WHERE id=?", (json.dumps(clean(new)), json.dumps(left), did))
            r = self.row(c, did)
            lead = r["drafter"] or None
            if not (lead and lead != me and self.hub.tasks.reach(c, lead)[0] in ("runs", "wakes") and self._ask(c, me, r, lab, lead, note)):
                self._by_hub(c, r, new, guessed=left)
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    def ask_lead(self, me: str, did: str) -> dict:
        """Ask the lab's lead to draft the test (the hub's own reading of the sentence was a guess)."""
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            lead = self.lead(c, lab)
            if not lead or lead == me:
                raise DraftError("This notebook's lead doesn't work on its own: fix the test's details here instead.")
            self._drop_task(c, r)
            if not self._ask(c, me, self.row(c, did), lab, lead):
                raise DraftError(f"{lead} can't take a task now: fix the test's details here instead.")
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    def hub_now(self, me: str, did: str) -> dict:
        """Don't wait for the lead: the hub drafts it now."""
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            self._drop_task(c, r)
            self._by_hub(c, r)
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    def lock(self, me: str, did: str, untested: bool = False, with_run: bool = True) -> dict:
        """Lock it: the idea goes on the board with its test, through hypotheses.propose and all of its rules. A draft the
        hub made for a run waiting for its OK: the run is linked to the idea and approved with it, as one approval."""
        out = self._lock(me, did, untested)
        if out["hypothesis"].get("already"):
            out["said"] = "Already saved as an idea: this draft was a copy, so it's put away."
        run = out["draft"].get("run") or {}
        if with_run and not untested and run.get("status") == "proposed":
            ex = getattr(self.hub, "experiments", None)
            if ex:
                me_row = {"handle": me, "role": "human"}
                try:
                    out["run"] = ex.approve(me_row, run["id"], None)
                except Exception as e:                # someone else approves runs there: the idea is locked, the run waits for them
                    out["run_error"] = str(e)
        return out

    def _lock(self, me: str, did: str, untested: bool = False) -> dict:
        from .hypotheses import HypothesisError
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            f = json.loads(r["fields"] or "{}")
            if not untested and r["status"] == "drafting":
                raise DraftError("Its test is still being drafted. Wait a moment, or draft it here.")
            if not untested and not complete(f):
                raise DraftError("The test needs the metric, the new way, the current way and which way is better.")
            test = None if untested else {k: f.get(k) for k in ("metric", "arm", "baseline", "higher", "seeds", "predicted")}
            try:
                x = self.hub.hypotheses.propose(c, me, lab["id"], r["text"], None, bool(r["bar"]), test, refines=r["refines"])
            except HypothesisError as e:
                m = re.match(r"That's (hy_[0-9a-f]+) already", str(e))
                same = m and c.execute("SELECT * FROM hypotheses WHERE id=? AND lab=? AND status IN ('untested','testing')",
                                       (m.group(1), lab["id"])).fetchone()
                if same and test and (not same["metric"] or (same["metric"], same["arm"], same["baseline"], bool(same["higher"]))
                                      != (test["metric"], test["arm"], test["baseline"], bool(test["higher"]))):
                    same = None                       # the same words with another test: not a copy, the person decides
                if not same:                          # a decided idea says so, and the draft stays for the person to drop
                    raise DraftError(str(e)) from None
                # the idea is on the board already, still open (its agent locked it): the draft is that idea, and its
                # run counts toward it, instead of a refusal pressed again and again
                x = {**self.hub.hypotheses.out(c, same), "already": True}
            self._drop_task(c, r)
            c.execute("UPDATE idea_drafts SET status='locked', hypothesis=?, updated=? WHERE id=?", (x["id"], self.hub.now(), did))
            run = r["run"] if "run" in r.keys() else None
            if run and test and not run.startswith("code_run:"):   # the run it was drafted for counts toward it, if it hasn't run yet
                st = c.execute("SELECT status FROM experiments WHERE id=?", (run,)).fetchone()
                if st and st["status"] in ("proposed", "approved"):
                    try:
                        self.hub.hypotheses.link_run(c, lab["head"], lab, x["id"], run)
                    except HypothesisError:
                        pass
            self.hub.lab_changed(c, lab["thread"])
            return {"draft": self.out(c, self.row(c, did)), "hypothesis": x}

    def drop(self, me: str, did: str) -> dict:
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            self._drop_task(c, r)
            c.execute("UPDATE idea_drafts SET status='dropped', updated=? WHERE id=?", (self.hub.now(), did))
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    # ------------------------------------------------------------ a run that measures the question, with no idea
    def for_run(self, c, by: str, lab, run: str, code: str, title: str = "", output: str = "") -> Optional[str]:
        """An agent submitted a run that prints METRIC lines without testing an idea: the hub drafts the idea and its
        test from the run's own metric and arms (from its code, and its output when it already ran), for the person to
        lock with the run as one approval. One open draft per notebook and metric: a later run takes its place."""
        f = from_code(code, output)
        if not f.get("metric"):
            return None
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='hypothesis_runs'").fetchone() and \
                c.execute("SELECT 1 FROM hypothesis_runs WHERE run=?", (run,)).fetchone():
            return None                               # it counts toward an idea already: a second draft would be a copy
        q = " ".join(str(lab["question"] or "").split()) if "question" in lab.keys() else ""
        fields = {"metric": f["metric"], "arm": f.get("arm") or "new", "baseline": f.get("baseline") or "current",
                  "higher": f.get("higher") if f.get("higher") in (True, False) else f["metric"] not in LOWER,
                  "seeds": f.get("seeds") or SEEDS, "predicted": None}
        if fields["arm"] == fields["baseline"]:
            fields["arm"] = "new"
        guessed = [k for k in ("arm", "baseline") if not f.get(k) or fields[k] != f.get(k)]
        text = (f"{fields['arm']} gets a {'higher' if fields['higher'] else 'lower'} {fields['metric']} than {fields['baseline']}"
                + (f" ({q[:200]})" if q else "") )[:600]
        now = self.hub.now()
        old = c.execute("SELECT id FROM idea_drafts WHERE lab=? AND status IN ('drafting','ready') AND run IS NOT NULL", (lab["id"],)).fetchall()
        for o in old:
            r = self.row(c, o["id"])
            if json.loads(r["fields"] or "{}").get("metric") == fields["metric"]:
                c.execute("UPDATE idea_drafts SET run=?, fields=?, text=?, guessed=?, updated=? WHERE id=?",
                          (run, json.dumps(clean(fields)), text, json.dumps(guessed), now, o["id"]))
                return o["id"]
        if c.execute("SELECT COUNT(*) FROM idea_drafts WHERE lab=? AND status IN ('drafting','ready')", (lab["id"],)).fetchone()[0] >= OPEN_MAX:
            return None
        did = "id_" + uuid.uuid4().hex[:10]
        c.execute("INSERT INTO idea_drafts(id,lab,by,text,bar,status,fields,said,created,updated,run,guessed) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (did, lab["id"], by, text, 0, "ready", json.dumps(clean(fields)),
                   f"Drafted by the hub from {by}'s run: its numbers count only toward an idea with a locked test.", now, now, run, json.dumps(guessed)))
        return did

    # ------------------------------------------------------------ the lead's answer
    def on_finished(self, c, t) -> None:
        """A drafting task is over: its answer becomes the draft (anything it left out, read from the sentence by the
        hub); stuck, the hub drafts it."""
        if ("purpose" not in t.keys()) or t["purpose"] != PURPOSE:
            return
        r = c.execute("SELECT * FROM idea_drafts WHERE task=? AND status='drafting'", (t["id"],)).fetchone()
        if not r:
            return
        who = t["owner"]
        if t["status"] != "done":
            self._by_hub(c, r, said=f"{who} couldn't draft it, so the hub did.")
        else:
            said = parse_reply(t["result"] or "")
            base = json.loads(r["fields"] or "{}") or heuristic(r["text"])[0]
            f = {**base, **said}
            if f.get("arm") == f.get("baseline"):
                f["baseline"] = base.get("baseline") if base.get("baseline") != f.get("arm") else "current"
            missing = [k for k in ("metric", "arm", "baseline", "higher") if k not in said]
            found = heuristic(r["text"])[1]
            was = guessed_of(r) if r["guessed"] is not None else [k for k in GUESSABLE if k not in found]
            guessed = [k for k in GUESSABLE if k in missing and k in was]
            c.execute("UPDATE idea_drafts SET fields=?, status='ready', said=?, guessed=?, updated=? WHERE id=?",
                      (json.dumps(clean(f)), (f"{who} left out {', '.join(missing)}: the hub filled that in from your sentence." if missing else None),
                       json.dumps(guessed), self.hub.now(), r["id"]))
        lab = self.hub.labs.row(c, r["lab"])
        self.hub.lab_changed(c, lab["thread"])


class DraftIn(BaseModel):
    text: str = Field(min_length=3, max_length=600)
    bar: bool = False
    refines: Optional[str] = Field(default=None, max_length=40, alias="from")
    model_config = {"populate_by_name": True}


class DraftEdit(BaseModel):
    text: Optional[str] = Field(default=None, max_length=600)
    bar: Optional[bool] = None
    metric: Optional[str] = Field(default=None, max_length=80)
    arm: Optional[str] = Field(default=None, max_length=80)
    baseline: Optional[str] = Field(default=None, max_length=80)
    higher: Optional[bool] = None
    seeds: Optional[int] = Field(default=None, ge=3, le=200)
    predicted: Optional[float] = None
    refines: Optional[str] = Field(default=None, max_length=40, alias="from")
    model_config = {"populate_by_name": True}


class NoteIn(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


class LockIn(BaseModel):
    untested: bool = False
    with_run: bool = True          # a draft made for a run: approve that run with it


def mount(app, hub, ideas: Ideas) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except DraftError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("LabError", "TaskError", "HypothesisError"):
                raise HTTPException(400, str(e)) from None
            raise

    @app.post("/labs/{lab_id}/idea-drafts")
    def new(lab_id: str, body: DraftIn, me: dict = Depends(auth)):
        return guard(ideas.start, me["handle"], lab_id, body.text, body.bar, body.refines)

    @app.get("/idea-drafts/{did}")
    def show(did: str, me: dict = Depends(auth)):
        return guard(ideas.get, me["handle"], did)

    @app.put("/idea-drafts/{did}")
    def edit(did: str, body: DraftEdit, me: dict = Depends(auth)):
        return guard(ideas.edit, me["handle"], did, body.model_dump(exclude_unset=True))

    @app.post("/idea-drafts/{did}/change")
    def change(did: str, body: NoteIn, me: dict = Depends(auth)):
        return guard(ideas.change, me["handle"], did, body.note)

    @app.post("/idea-drafts/{did}/lead")
    def by_lead(did: str, me: dict = Depends(auth)):
        return guard(ideas.ask_lead, me["handle"], did)

    @app.post("/idea-drafts/{did}/hub")
    def by_hub(did: str, me: dict = Depends(auth)):
        return guard(ideas.hub_now, me["handle"], did)

    @app.post("/idea-drafts/{did}/lock")
    def lock(did: str, body: LockIn, me: dict = Depends(auth)):
        return guard(ideas.lock, me["handle"], did, body.untested, body.with_run)

    @app.delete("/idea-drafts/{did}")
    def drop(did: str, me: dict = Depends(auth)):
        return guard(ideas.drop, me["handle"], did)
