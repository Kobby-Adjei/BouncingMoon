"""An idea in plain words: a person says what they think is true, and its test is drafted for them to approve.

The person writes one sentence ("What do you think is true?"). The test the hub will judge it by (the metric, the new
way, the current way, which direction counts, how many runs, and the gain they expect) is then drafted for them:

- by the lab's lead, when it is an agent that works on its own (BouncingMoon runs it, or its helper is listening): it
  gets a small task whose answer is six `key: value` lines, read here when it finishes;
- by the hub itself otherwise (no lead, or a lead that is a chat app and only works when its person asks it), and
  whenever the lead's answer is missing or stuck: a deterministic reading of the sentence (`heuristic`), no model.

The draft is shown as ONE sentence, made from the fields by `sentence` and nothing else, so the words always say
exactly what will be locked: "It counts as true if <new> gets a higher <metric> than <current>, over 5 runs." The app
shows each part as a dropdown in plain words (`choices`: the run's own arms and metrics; `words`: what each name means,
from the drafter, the run's code, or the name humanised; `gloss`: what the metric measures). The current way may be a
fixed bar instead (`fixed`, hypotheses' bar). The person locks it as it is, changes a part, or asks for a change in their
own words, which goes back to whoever drafted it (or to the lead, asked by name). Locking proposes the hypothesis with its test through hypotheses.propose, so every rule
there (a test declared before any result, the gates, dead ends) holds unchanged. A draft is never evidence: nothing
counts toward anything until it is locked.
"""
from __future__ import annotations

import ast
import functools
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
# a metric whose name says lower is better, word by word ("damage", "swap_loss", "added error"), and the words that say
# higher is ("accuracy", or a reduction of something bad: "error_reduction"). The last such word decides, as the head of
# the name does in English ("accuracy_loss" is a loss, "loss_reduction" a reduction). A test that counts the other way is
# said on its draft and asked about before a person locks it.
LOWER_WORDS = {"loss", "losses", "error", "errors", "err", "damage", "harm", "perplexity", "ppl", "nll", "bpb", "bpc", "wer", "cer",
               "mse", "mae", "rmse", "ece", "latency", "runtime", "cost", "regret", "divergence", "kl", "distance", "degradation"}
HIGHER_WORDS = {"accuracy", "acc", "f1", "auroc", "auc", "bleu", "rouge", "reward", "recall", "precision", "match", "similarity",
                "agreement", "win", "wins", "pass", "success", "recovered", "closed", "reduction", "reductions", "reduced",
                "improvement", "gain", "gains", "saved", "savings", "score"}


def _name_words(metric: str) -> list:
    m = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(metric or ""))
    return [w for w in re.split(r"[^a-z0-9]+", m.lower()) if w]


def name_direction(metric: str) -> Optional[bool]:
    """What a metric's name says: True when higher is better, False when lower is, None when it says neither."""
    if str(metric or "").lower().replace("-", "_") in LOWER:
        return False
    for w in reversed(_name_words(metric)):
        if w in LOWER_WORDS:
            return False
        if w in HIGHER_WORDS:
            return True
    return None


def said_direction(metric: str, text: str = "") -> Optional[bool]:
    """True/False when the run's code or printout says which way is better right after this metric's own name
    ("damage, lower is better", "skill (higher is better)"); None when it doesn't say."""
    m = str(metric or "")
    if not m or not text:
        return None
    hit = re.search(r"(?<![\w.])" + re.escape(m) + r"(?![\w.])[\s:=,(\-\u2013\u2014]{0,4}"
                    r"(lower|smaller|less|higher|larger|bigger|more)\s+is\s+better", str(text), re.I)
    return None if not hit else hit.group(1).lower() in ("higher", "larger", "bigger", "more")


def lower_better(metric: str, text: str = "") -> bool:
    """Whether a smaller number is the better one for this metric: what the run says, else what its name says."""
    said = said_direction(metric, text)
    if said is not None:
        return not said
    return name_direction(metric) is False


def backwards(f: Optional[dict], text: str = "") -> Optional[str]:
    """Plain words when a test counts the unusual direction as the win (a higher damage, a lower accuracy), else None."""
    if not f or not f.get("metric") or f.get("higher") not in (True, False):
        return None
    if f.get("fixed") is not None or f.get("bar") is not None:
        return None                               # a fixed bar to clear: its direction is the bar's own
    metric = str(f["metric"])
    said = said_direction(metric, text)
    better_high = said if said is not None else name_direction(metric)
    if better_high is None or better_high == f["higher"]:
        return None
    name = humanise(metric)
    return (f"A {'higher' if f['higher'] else 'lower'} {name} counts as the win in this test, but {name} is usually better "
            f"{'higher' if better_high else 'lower'}.")


DOWN = r"lowers?|reduces?|decreases?|cuts?|shrinks?|lessens?|less|fewer|smaller|lower|drops?|hurts?|worsens?|slows?"
UP = r"raises?|increases?|boosts?|improves?|higher|more|greater|bigger|beats?|outperforms?|better|helps?|speeds? up|wins?"
VERBS = (r"\b(?:" + DOWN + "|" + UP + r"|gets?|gives?|yields?|leads? to|makes?|is|are|has|have|does|do|works?|scores?|"
         r"achieves?|produces?|matches?|reaches?)\b")
SKIP = set("a an the our my their its this that using use with adding add by when if we i you it".split())


class CountRunIn(BaseModel):
    run: str = Field(min_length=1, max_length=80)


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
    """Every field a test needs is there (the expected gain is optional): the arm against a baseline arm, or against a
    fixed bar (`fixed`, a number: hypotheses' bar, GATES_VERSION 4)."""
    against = f.get("fixed") is not None or (f.get("baseline") and f.get("arm") != f.get("baseline"))
    return bool(f.get("metric") and f.get("arm") and against and f.get("higher") in (True, False) and isinstance(f.get("seeds"), int))


def sentence(f: dict) -> Optional[str]:
    """The one sentence a person approves: worked out from the fields alone, so it can only say what will be locked.
    None while a field is missing."""
    if not complete(f):
        return None
    from .hypotheses import bar_words
    than = f"a fixed bar of {bar_words(f['fixed'])}" if f.get("fixed") is not None else f["baseline"]
    out = (f"It counts as true if {f['arm']} gets a {'higher' if f['higher'] else 'lower'} {f['metric']} than "
           f"{than}, over {f['seeds']} runs")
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
    low_better = lower_better(f["metric"])
    down = re.search(r"\b(?:" + DOWN + r")\b", low)
    up = re.search(r"\b(?:" + UP + r")\b", low)
    if down and (not up or down.start() < up.start()):
        f["higher"] = False                       # "lowers ECE", "fewer errors": the new way gets the lower number
        found.add("higher")
    elif up:
        word = up.group(0)
        # "improves ECE" or "beats it on loss": better, and for these metrics better is lower
        f["higher"] = not low_better if re.match(r"improv|better|beat|outperform|help|win", word) else True
        found.add("higher")
    else:
        f["higher"] = not low_better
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
        out["higher"] = not lower_better(f["metric"])   # a new metric brings its own direction, unless the note said one
    if out.get("arm") and out.get("arm") == out.get("baseline"):
        out["arm"] = fields.get("arm") or "new"
    return out


WORD_KEYS = {"new words": "arm", "current words": "baseline", "metric words": "metric"}   # optional: plain words for a name
KEYS = {"metric": "metric", "measure": "metric", "new": "arm", "arm": "arm", "new way": "arm", "current": "baseline",
        "baseline": "baseline", "current way": "baseline", "old": "baseline", "better": "higher", "direction": "higher",
        "higher": "higher", "runs": "seeds", "seeds": "seeds", "runs per arm": "seeds", "expect": "predicted",
        "expected": "predicted", "expected gain": "predicted", "predicted": "predicted", "gain": "predicted"}


def parse_reply(text: str) -> dict:
    """The drafter's answer: `key: value` lines (metric, new, current, better, runs, expect). Only what it said."""
    out, words = {}, {}
    for line in str(text or "").splitlines():
        m = re.match(r"^\s*[-*•]?\s*\**([A-Za-z][A-Za-z ]{1,20}?)\**\s*[:=]\s*(.+?)\s*$", line)
        key = m.group(1).lower().strip() if m else ""
        if key in WORD_KEYS or key == "metric means":
            words[key] = " ".join(m.group(2).strip("`'\"“”*").split())
            continue
        if not m or key not in KEYS:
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
    plain = {out[f]: w[:60] for k, w in words.items() if k in WORD_KEYS and out.get(f := WORD_KEYS[k]) and w}
    if plain:
        out["words"] = plain
    if words.get("metric means"):
        out["gloss"] = words["metric means"][:200]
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
    fx = f.get("fixed")
    if fx in (None, ""):
        out["fixed"] = None
    else:
        try:
            fx = float(fx)
        except (TypeError, ValueError):
            raise DraftError("fixed bar: the number the arm must clear, like 0.8.") from None
        if isinstance(f.get("fixed"), bool) or not math.isfinite(fx) or abs(fx) > 1e12:
            raise DraftError("fixed bar: a finite number.")
        out["fixed"] = fx
        out["baseline"] = ""                      # a bar or a baseline arm, never both (hypotheses.clean_test)
    words = f.get("words") if isinstance(f.get("words"), dict) else {}
    out["words"] = {str(k)[:80]: " ".join(str(v).split())[:60] for k, v in list(words.items())[:20] if str(v).strip()}
    out["gloss"] = " ".join(str(f.get("gloss") or "").split())[:200] or None
    return out


BASELINE_WORDS = re.compile(r"base|control|chance|random|silen|current|old|none|null|default|no[-_]?audio|empty", re.I)


FIELD_NAME = r"[A-Za-z0-9_][\w.\-]*"


def _values(e, scope: dict, depth: int = 0) -> Optional[list]:
    """The strings an expression can be, when the code spells them out: a literal, a list or tuple of them, a name
    bound to one (by an assignment or the for loop it sits in), lists added together. None when it can't be told."""
    if depth > 6:
        return None
    if isinstance(e, ast.Constant) and isinstance(e.value, (str, int)) and not isinstance(e.value, bool):
        return [str(e.value)]
    if isinstance(e, (ast.List, ast.Tuple, ast.Set)):
        out = []
        for x in e.elts:
            v = _values(x, scope, depth + 1)
            if v is None:
                return None
            out += v
        return out
    if isinstance(e, ast.Dict):                         # for k in {"a": …, "b": …}: its keys
        return _values(ast.List(elts=[k for k in e.keys if k is not None]), scope, depth + 1) if None not in e.keys else None
    if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
        ka, kb = _is_list(e.left, scope), _is_list(e.right, scope)
        a, b = _values(e.left, scope, depth + 1), _values(e.right, scope, depth + 1)
        if a is None or b is None or ka is None or ka != kb:
            return None
        if ka:
            return a + b                                # two lists put together: either's names
        return [x + y for x in a for y in b] if len(a) * len(b) <= 40 else None   # two strings joined: each pair
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id in ("list", "tuple", "sorted", "set") and len(e.args) == 1:
        return _values(e.args[0], scope, depth + 1)
    if isinstance(e, ast.Name) and e.id in scope:
        out = []
        for x in scope[e.id]:
            v = _values(x, scope, depth + 1)
            if v is None:
                return None
            out += v
        return out
    return None


EACH = "\0each"                                     # in a scope: the names a for loop binds to one item at a time


def _is_list(e, scope: dict, depth: int = 0) -> Optional[bool]:
    """True when an expression is a list of names, False when it is one string, None when that can't be told."""
    if depth > 6:
        return None
    if isinstance(e, (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.ListComp, ast.SetComp)):
        return True
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id in ("list", "tuple", "sorted", "set"):
        return True
    if isinstance(e, (ast.JoinedStr, ast.Constant)):
        return False if isinstance(e, ast.JoinedStr) or isinstance(e.value, (str, int)) else None
    if isinstance(e, ast.Name):
        if e.id in scope.get(EACH, ()):
            return False                                # a loop's item
        kinds = {_is_list(x, scope, depth + 1) for x in scope.get(e.id, ())}
        return kinds.pop() if len(kinds) == 1 else None
    if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
        ka = _is_list(e.left, scope, depth + 1)
        return ka if ka == _is_list(e.right, scope, depth + 1) else None
    return None


FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def metric_names(code: str) -> tuple:
    """_metric_names, kept for the last few codes read: one run's code is read for every locked test it may measure
    (ideas.covering, measures), and parsing it is most of that time. Fresh lists each call."""
    m, a, per = _metric_names_kept(code or "")
    return list(m), list(a), {k: list(v) for k, v in per.items()}


@functools.lru_cache(maxsize=64)
def _metric_names_kept(code: str) -> tuple:
    m, a, per = _metric_names(code)
    return tuple(m), tuple(a), {k: tuple(v) for k, v in per.items()}


def _metric_names(code: str) -> tuple:
    """(metrics, arms, arms by metric) the code's METRIC lines can print, read from its f-strings in the order they come:
    `arm={k}` inside `for k in ['own_tuned', 'real_stitched']` is those two arms, `arm={k}_stitched` their names with
    _stitched. A name takes its values from the loop it sits in, else from what it is assigned. Only names the code
    spells out: a part it works out at run time leaves that line's name out."""
    try:
        tree = ast.parse(code or "")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return [], [], {}
    parent = {}
    for n in ast.walk(tree):
        for ch in ast.iter_child_nodes(n):
            parent[ch] = n

    def home(n):                                        # the function a node sits in, or None at the module's level
        p = parent.get(n)
        while p is not None and not isinstance(p, FUNCS):
            p = parent.get(p)
        return p

    binds = {}                                          # (function, name): what it is assigned there
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    binds.setdefault((home(n), t.id), []).append(n.value)
    metrics, arms, per = [], [], {}
    strs = sorted((n for n in ast.walk(tree) if isinstance(n, ast.JoinedStr)), key=lambda n: (n.lineno, n.col_offset))
    for n in strs:
        text = "".join(v.value for v in n.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
        if "METRIC" not in text:
            continue
        scope, p = {EACH: set()}, parent.get(n)         # the loops it sits in, nearest first, inside its own function
        while p is not None and not isinstance(p, FUNCS):
            gens = [p] if isinstance(p, ast.For) else list(p.generators) if isinstance(p, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)) else []
            for g in gens:
                if isinstance(g.target, ast.Name) and g.target.id not in scope:
                    scope[g.target.id] = [g.iter]
                    scope[EACH].add(g.target.id)
            p = parent.get(p)
        f = home(n)
        for (fn, k), v in binds.items():                # its own function's names, else the module's
            if fn is f and k not in scope:
                scope[k] = v
        for (fn, k), v in binds.items():
            if fn is None and k not in scope:
                scope[k] = v
        ms, as_ = _field(n.values, "name", scope) or [], _field(n.values, "arm", scope) or []
        for m in ms:
            if m not in metrics:
                metrics.append(m)
            for a in as_:
                if a not in per.setdefault(m, []):
                    per[m].append(a)
        for a in as_:
            if a not in arms:
                arms.append(a)
    return metrics[:20], arms[:20], per


def metric_line_arms(code: str) -> list:
    """The arms the code's METRIC lines spell out: `arm=<name>` on a line that prints METRIC, never a keyword argument
    elsewhere (`dict(seed=seed, arm=arm)` names no arm called "arm")."""
    lines, out = (code or "").splitlines(), []
    for i, line in enumerate(lines):
        if "METRIC" in line:                          # a line printed in parts: its next two lines carry the rest
            out += re.findall(r"\barm=([A-Za-z0-9_][\w.\-]*)", line if "arm=" in line else "\n".join(lines[i:i + 3]))
    return out


def literal_arms(code: str, metric: str) -> list:
    """The arms a run's code prints for one metric as plain text: `METRIC name=<metric> … arm=<name>` on one line."""
    out = []
    for line in (code or "").splitlines():
        if "METRIC" in line and re.search(r"\bname=" + re.escape(metric) + r"(?![\w.\-])", line):
            for a in re.findall(r"\barm=([A-Za-z0-9_][\w.\-]*)", line):
                if a not in out:
                    out.append(a)
    return out


def _field(values: list, key: str, scope: dict) -> Optional[list]:
    """The values `key=` can take in an f-string's parts: text and {names} up to the next space."""
    opts, on = None, False
    for v in values:
        if isinstance(v, ast.Constant) and isinstance(v.value, str):
            t = v.value
            if not on:
                m = re.search(r"(?:^|\s)" + key + r"=(\S*)", t)
                if not m:
                    continue
                on, opts = True, [m.group(1)]
                if m.end() < len(t):                  # a space after it: the value ended in this text
                    break
                continue
            m = re.match(r"\S*", t)
            opts = [o + m.group(0) for o in opts]
            if m.end() < len(t):
                break
        elif on:
            vals = _values(v.value, scope) if isinstance(v, ast.FormattedValue) and v.format_spec is None and v.conversion in (-1, 115) else None
            if vals is None or len(opts) * len(vals) > 40:
                return None
            opts = [o + x for o in opts for x in vals]
    if not opts:
        return None
    return [o for o in opts if re.fullmatch(FIELD_NAME, o)]


_VS = re.compile(r"\s(?:vs\.?|versus|against)\s", re.I)


def _named(segment: str, arms: list) -> Optional[str]:
    """The one arm a piece of a title names: all its words are there ("own layers" names `own`, not `own_full`), the
    most specific when several are; None when none is, or two equally specific ones are."""
    words = set(re.findall(r"[a-z0-9]+", segment.lower()))
    hits = [(len(ws), a) for a in arms for ws in [[w for w in re.split(r"[^a-z0-9]+", a.lower()) if w]] if ws and set(ws) <= words]
    if not hits:
        return None
    best = max(n for n, _ in hits)
    top = [a for n, a in hits if n == best]
    return top[0] if len(top) == 1 else None


def stated(text: str, arms: list) -> tuple:
    """(arm, rival) a run's title says it compares: "4 Qwen-coder layers vs own layers vs never-trained" is qwen against
    own, its first rival. Either is None when the title doesn't name one of the run's arms."""
    parts = _VS.split(" " + " ".join(str(text or "").split()) + " ")
    if len(parts) < 2:
        return None, None
    win, rival = _named(parts[0].rsplit(":", 1)[-1], arms), _named(parts[1], arms)
    return (win, rival) if win != rival else (None, None)


def from_code(code: str, output: str = "", title: str = "") -> dict:
    """A test read from a run: the metric its METRIC lines name, the arms they print (from the code's literals, and the
    output when it already ran), which looks like the baseline, and how many seeds. Deterministic; only what it finds.
    With more than two arms, what it should beat is the rival the run's title names ("A vs B vs C": B), else it is left
    for the person to pick: never the weakest-looking arm guessed in silence (Dec 19: qwen against `random`, when
    the run's own title compared qwen with own layers)."""
    from .hypotheses import parse_metrics
    out, arms = {}, []
    ms = parse_metrics(output or "")
    names = [m["name"] for m in ms]
    lit = re.findall(r"METRIC[^\n\"']*?\bname=([A-Za-z_][\w.\-]*)", code or "")
    f_metrics, f_arms, f_per = metric_names(code)
    metric = (names[0] if names else None) or (lit[0] if lit else None) or (f_metrics[0] if f_metrics else None)
    if not metric:
        return out
    out["metric"] = metric[:80]
    for m in ms:
        if m["name"] == metric and m.get("arm") and m["arm"] not in arms:
            arms.append(m["arm"])
    # and the ones its code prints for that metric (all it prints, when no line ties an arm to a metric)
    in_code = literal_arms(code, metric) + f_per.get(metric, [])
    for a in in_code or (metric_line_arms(code) + f_arms):
        if a not in arms:
            arms.append(a)
    win, rival = stated(title, arms) if len(arms) >= 2 else (None, None)
    if len(arms) > 2:
        if rival:                                     # the run's title says what it's against
            out["baseline"] = rival[:80]
        if win:
            out["arm"] = win[:80]
        else:                                         # which one should win is a guess the person checks first
            out["picked"] = False
            out["arm"] = next((a for a in arms if a != rival and not BASELINE_WORDS.search(a)), next(a for a in arms if a != rival))[:80]
    elif len(arms) == 2:
        base = rival or (next((a for a in arms if a != win), None) if win else None) or next((a for a in arms if BASELINE_WORDS.search(a)), None)
        if base is None:                              # no name says it's the baseline: which one wins is a guess
            out["picked"] = False
        base = base or arms[-1]
        out["baseline"] = base[:80]
        out["arm"] = next(a for a in arms if a != base)[:80]
    elif arms:
        out["arm"] = arms[0][:80]
    seeds = {m.get("seed") for m in ms if m["name"] == metric and m.get("seed") not in (None, "")}
    n = re.search(r"\bseeds?\s*=\s*(?:range\(\s*)?(\d{1,3})", code or "")
    k = len(seeds) or (int(n.group(1)) if n else 0)
    if k:
        out["seeds"] = min(200, max(3, k))
    out["higher"] = not lower_better(metric, (code or "") + "\n" + (output or ""))
    return out


GLOSS = {"accuracy": "the share of answers that are right", "acc": "the share of answers that are right",
         "loss": "the training objective; lower is better", "perplexity": "how surprised the model is by the text; lower is better",
         "ece": "how far the model's confidence is from how often it is right", "f1": "the balance of precision and recall",
         "wer": "the share of words heard wrong", "auroc": "how well it ranks the right answers above the wrong ones, 0.5 is chance",
         "mse": "the mean squared error; lower is better", "mae": "the mean absolute error; lower is better"}


def humanise(name: str) -> str:
    """A code name as words: aligned_weight_corr -> aligned weight corr, short-first -> short first."""
    return " ".join(re.sub(r"[_\-.]+", " ", str(name or "")).split())


def superseded(c, lab_id: str, run: str, metric: Optional[str]) -> Optional[str]:
    """A test the hub drafted from a run that already ran, and the work moved on since: a later version or variant of the
    run, a later run in the same task, its task closed, or a test locked since on the same metric. Then "lock the drafted
    test, then run it again" is yesterday's advice: the draft stays a cell, and leaves Needs you. What moved on, in
    words, or None (a run that hasn't started is never moot: locking its draft is how its numbers count)."""
    def has(t):
        return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())
    if run.startswith("code_run:"):
        n = run.split(":", 1)[1]
        x = c.execute("SELECT id, task, created FROM code_runs WHERE id=?", (int(n),)).fetchone() if n.isdigit() and has("code_runs") else None
        if not x:
            return None
        status, task, created = "done", x["task"], x["created"]
        later = c.execute("SELECT 1 FROM code_runs WHERE task=? AND id>?", (task, x["id"])).fetchone() if task is not None else None
    else:
        x = c.execute("SELECT * FROM experiments WHERE id=?", (run,)).fetchone() if has("experiments") else None
        if not x:
            return None
        status, task, created = x["status"], x["task"], x["created"]
        if status in ("declined", "superseded"):
            return "That run was declined" if status == "declined" else "A newer version of that run took its place"
        if status in ("proposed", "approved"):
            return None                               # it hasn't started: approved, it still runs, its draft locked first
        k = x.keys()
        newer = c.execute("SELECT 1 FROM experiments WHERE replaces=? OR from_run=?" if "from_run" in k else "SELECT 1 FROM experiments WHERE replaces=?",
                          (run, run) if "from_run" in k else (run,)).fetchone() if "replaces" in k else None
        if newer:
            return "A newer version of that run took its place"
        later = c.execute("SELECT 1 FROM experiments WHERE task=? AND created>? AND id!=?", (task, created, run)).fetchone() if task is not None else None
    if later:
        return "A later run in the same task took its place"
    if task is not None and has("lab_tasks"):
        t = c.execute("SELECT status FROM lab_tasks WHERE id=?", (task,)).fetchone()
        if t and t["status"] not in ("waiting", "working"):
            return "Its task is closed"
    if metric and has("hypotheses") and c.execute(
            "SELECT 1 FROM hypotheses WHERE lab=? AND metric=? AND declared_at>? AND status!='withdrawn'", (lab_id, metric, created)).fetchone():
        return f"A test locked since measures {metric}"
    return None


def measures(h, code: str, output: str = "", rows: Optional[list] = None) -> bool:
    """Whether a run measures locked test h (Ideas.covering, and the one-time backfill of cited runs): its metric is one
    the run prints, and both its arm and its baseline (or its fixed bar) are among the arms printed on that metric. `rows`:
    what the run recorded ({name, arm}, the metrics table), read in place of parsing its output (a log can be megabytes)."""
    metrics, _ = names_in(code, output, rows)
    if not h["metric"] or h["metric"] not in metrics:
        return False
    from .hypotheses import parse_metrics
    printed = rows if rows is not None else parse_metrics(output or "")
    _, f_arms, f_per = metric_names(code)
    metric = h["metric"]                              # only the arms printed on that metric: a run comparing qwen with
    seen = {m["arm"] for m in printed if m["name"] == metric and m.get("arm")}     # random that prints `own` on
    seen |= set(literal_arms(code, metric)) | set(f_per.get(metric, []))           # another metric doesn't test qwen
    if len(metrics) == 1:                             # against own. One metric only: every arm it prints is on that one
        seen |= set(metric_line_arms(code)) | set(f_arms)
    fixed = "pass_bar" in h.keys() and h["pass_bar"] is not None
    return bool(h["arm"] and h["arm"] in seen and (fixed or (h["baseline"] and h["baseline"] in seen)))


def names_in(code: str, output: str = "", rows: Optional[list] = None) -> tuple:
    """(metrics, arms) a run's METRIC lines name, from its output when it ran (or the rows it recorded) and its code's
    literals, in order."""
    from .hypotheses import parse_metrics
    ms = rows if rows is not None else parse_metrics(output or "")
    metrics, arms = [], []
    for m in ms:
        if m["name"] not in metrics:
            metrics.append(m["name"])
        if m.get("arm") and m["arm"] not in arms:
            arms.append(m["arm"])
    f_metrics, f_arms, _ = metric_names(code)
    for n in re.findall(r"METRIC[^\n\"']*?\bname=([A-Za-z_][\w.\-]*)", code or "") + f_metrics:
        if n not in metrics:
            metrics.append(n)
    for a in metric_line_arms(code) + f_arms:
        if a not in arms:
            arms.append(a)
    return metrics[:20], arms[:20]


@functools.lru_cache(maxsize=32)
def _comments(code: str) -> str:
    """The code's comments, one per line, each starting with `#`: only what a person wrote about the code, never the code
    itself (a keyword argument `code_loss=v` is no description of code_loss: Dec 19, lab_beddd498f4). Kept for the last
    few codes: a draft asks it once for each name its run prints, and tokenizing a long run's code each time was half of
    a notebook read's drafts (Dec 21)."""
    import io
    import tokenize
    try:
        return "\n".join(t.string for t in tokenize.generate_tokens(io.StringIO(code or "").readline) if t.type == tokenize.COMMENT)
    except (tokenize.TokenError, IndentationError, SyntaxError, ValueError):
        return "\n".join("#" + ln.split("#", 1)[1] for ln in (code or "").splitlines() if "#" in ln)


def described(code: str, name: str) -> Optional[str]:
    """What the run's code says a name means: a comment `# L: rotation of both sides` or a mapping `"L": "rotation"`.
    Words, not another code name: `"L": "v"` or a comment `# loss = v` says nothing a person can read."""
    q = re.escape(name)
    for rx, text in ((r"[\"']" + q + r"[\"']\s*:\s*[\"']([^\"'\n]{3,120})[\"']", code or ""),
                     (r"(?:#|,|;)\s*\(?" + q + r"\)?\s*[:=\-–—]\s*([^\n#]{3,200})", _comments(code))):
        for m in re.finditer(rx, text):
            # "# L: rotation, P: reordering only": up to the next name's own entry
            said = " ".join(re.split(r"[,;]\s*\(?[A-Za-z0-9_.\-]{1,30}\)?\s*[:=]", m.group(1))[0].strip(" .,;").split())[:120]
            if len(said) >= 3 and re.search(r"[A-Za-z]{2}", said) and not (" " not in said and re.search(r"[_\[\](){}=]", said)):
                return said              # a code word ("v", "x[0]", "loss_fn") is no description: look further, else none
    return None


def plain_words(code: str, names: list, given: Optional[dict] = None) -> dict:
    """name -> the words a person reads for it: what the drafter said, else what the run's code says it is (short), else
    the name humanised. A name that is still a code word (one or two characters) keeps no label: the app says so."""
    out = {}
    for n in names:
        if not n:
            continue
        w = (given or {}).get(n) or described(code, n)
        w = w if w and len(w) <= 60 else humanise(n)
        out[n] = w
    return out


def auto_text(f: dict, question: str = "", words: Optional[dict] = None) -> str:
    """The idea the hub words for a run's draft, in the words a person reads: "rotation gets a higher weight match than
    reordering only (the lab's question)". Worked out again whenever its parts change, until a person rewrites it."""
    w = lambda n: (words or {}).get(n) or humanise(n)
    from .hypotheses import bar_words
    than = f"a fixed bar of {bar_words(f['fixed'])}" if f.get("fixed") is not None else w(f.get("baseline") or "")
    if not f.get("arm") or not than:                  # the run names no arms, or not what to beat: the person picks
        return (f"The run's {w(f.get('metric') or '')}: "
                + (f"pick what {w(f['arm'])} should beat" if f.get("arm") else "pick the way that should win and what it should beat")
                + (f" ({question[:200]})" if question else ""))[:600]
    return (f"{w(f.get('arm') or '')} gets a {'higher' if f.get('higher', True) else 'lower'} {w(f.get('metric') or '')} than {than}"
            + (f" ({question[:200]})" if question else ""))[:600]


# ---------------------------------------------------------------- a message with numbered points: one item per point
POINTS_MAX = 12
_NUM = re.compile(r"(?:(?m:^)[ \t]*|(?<=[.:;!?)\"\u201d] ))(\d{1,2})[.)](?=\s)")   # starts a line or a sentence: "version 1." is no point


def points(text: str) -> list:
    """The numbered points of a message ("1. … 2. …", "1) …" lines, or inline), in order: [] unless there are two or more,
    numbered 1, 2, 3… Text before the first is the message's opening and belongs to none; a blank line after the last
    point ends it. Read in code, no model (app.js splitPoints reads it the same way)."""
    t = str(text or "")
    chain = []
    for m in _NUM.finditer(t):
        k = int(m.group(1))
        if k == len(chain) + 1:
            chain.append(m)
        elif k == 1 and len(chain) == 1:              # "Table 1. … 1. first": the list starts at the later one
            chain = [m]
    if len(chain) < 2:
        return []
    out = []
    for i, m in enumerate(chain):
        end = chain[i + 1].start() if i + 1 < len(chain) else len(t)
        body = t[m.end():end]
        if i + 1 == len(chain):
            body = re.split(r"\n\s*\n", body, maxsplit=1)[0]
        out.append(" ".join(body.split()))
    return out if all(out) else []


def one_sentence(t: str, words: int = 40) -> bool:
    """A lead's claim: one plain sentence of at most `words` words, no second sentence or list after it."""
    t = " ".join(str(t or "").split())
    return (3 <= len(t) and len(t.split()) <= words and not re.search(r"[.!?;]\s+\S", t)
            and not re.search(r"(?:^|\s)(?:\d{1,2}[.)]|[-*•])\s", t))


# ---------------------------------------------------------------- what a redraft changed
TRACKED = ("metric", "arm", "baseline", "higher", "seeds", "predicted", "fixed")


def changes(before: dict, before_text: str, after: dict, after_text: str) -> list:
    """[{field, was, now}]: each part of the test, and the idea's sentence, that a redraft changed."""
    a, b = clean(before or {}), clean(after or {})
    out = [{"field": k, "was": a.get(k), "now": b.get(k)} for k in TRACKED if a.get(k) != b.get(k) and not (k == "baseline" and b.get("fixed") is not None and a.get("fixed") is not None)]
    if " ".join(str(before_text or "").split()) != " ".join(str(after_text or "").split()):
        out.append({"field": "sentence", "was": before_text, "now": after_text})
    return out


EXTRA = {"claim": "claim", "idea": "claim", "why": "why", "reason": "why", "kind": "kind", "do": "do", "task": "do"}


def parse_extra(text: str) -> dict:
    """The rest of the drafter's answer: `claim:` (the idea as one plain sentence), `why:` (what it changed, or why it kept
    the test as it was), and, for one point of a longer message, `kind: task` with `do:` (it asks for work, not a test)."""
    out, rest = {}, []
    for line in str(text or "").splitlines():
        m = re.match(r"^\s*[-*•]?\s*\**([A-Za-z]+)\**\s*[:=]\s*(.+?)\s*$", line)
        k = EXTRA.get(m.group(1).lower()) if m else None
        if k and k not in out:
            v = " ".join(m.group(2).strip("`'\"“”*").split())
            if k == "kind":
                v = "task" if v.lower().startswith(("task", "instruction", "work", "do")) else "idea"
            out[k] = v[:300]
        elif not (m and (m.group(1).lower() in KEYS or m.group(1).lower() in ("new", "current", "metric", "better", "runs", "expect"))) \
                and not re.match(r"^\s*[-*•]?\s*\**(new|current|metric) words|metric means", line, re.I) and line.strip():
            rest.append(line.strip())
    if "why" not in out and rest:                     # no why: line, its own words around the six lines are the reason
        out["why"] = " ".join(" ".join(rest).split())[:300]
    return out


def ask_words(text: str, fields: Optional[dict] = None, note: str = "", point: Optional[tuple] = None) -> tuple:
    """The drafter's task: what it asks, and the brief that says exactly how to answer. point: (i, n, the whole message)
    when this is one numbered point of a longer message, which may ask for work instead of a test."""
    words = ' '.join(text.split())[:400]
    what = (f"Point {point[0]} of {point[1]}: draft its test, or say it is a task: “{words}”" if point
            else f"Draft the test for this idea, before any result: “{words}”")
    brief = ""
    if point:
        brief = ("This is one numbered point of a longer message from the person (the whole message is below). If it asks you to "
                 "do something rather than saying what is true (a fix, a check, a change to a run), answer with two lines and "
                 "nothing else:\nkind: task\ndo: <what you will do, as one sentence>\nThe hub then gives it to you as its own task.\n"
                 "Otherwise it is an idea: ")
    brief += ("Answer in finish_task's result with these lines:\n"
             "claim: <the idea as ONE plain sentence a person reads, 30 words at most; keep their words when they already said it in one sentence>\n"
             "metric: <the METRIC name the code will print, e.g. accuracy>\n"
             "new: <the arm name for the new way, as the code will print it>\n"
             "current: <the arm name for the current way it should beat>\n"
             "better: higher or lower\n"
             "runs: <runs per arm, 3 to 200; 5 is a good default>\n"
             "expect: <the gain you expect in the metric's units, or none>\n"
             "Then, if the names are code words, up to four more lines a person reads: new words: <the new way in a few "
             "plain words>, current words: <the same for the current way>, metric words: <the metric in two or three "
             "words>, metric means: <what the metric measures, one short sentence>.\n"
             "Don't search or run anything: this only drafts the test, and the person approves it before it is locked.")
    if fields and note:
        brief += ("\nYour last draft: " + ", ".join(f"{k} {fields.get(k)}" for k in ("metric", "arm", "baseline", "higher", "seeds", "predicted"))
                  + f".\nThe person asks for this change: {note}\n"
                  "Add one more line, why: <what you changed and why in one short sentence, or, if the note asks for the test "
                  "as it already is, why you kept it as it was>. The person sees it next to the test.")
    if point:
        brief += f"\nThe whole message, point {point[0]} of {point[1]}: “{' '.join(str(point[2]).split())[:1500]}”"
    return what, brief


def _rev(r) -> Optional[dict]:
    try:
        return json.loads(r["revision"]) if "revision" in r.keys() and r["revision"] else None
    except ValueError:
        return None


class Ideas:
    def __init__(self, hub):
        """hub: store, now, SYSTEM, labs, tasks, hypotheses, lab_changed (and experiments, to approve a run with its idea)."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='metrics'").fetchone():
                c.execute("CREATE INDEX IF NOT EXISTS metrics_by_name ON metrics(lab, name, run)")   # the runs that recorded a metric (uncounted)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(idea_drafts)")}
            if "run" not in cols:
                c.execute("ALTER TABLE idea_drafts ADD COLUMN run TEXT")     # drafted by the hub from a run that measures the question
            if "guessed" not in cols:      # the fields the hub made up because nobody said them: the person checks those first
                c.execute("ALTER TABLE idea_drafts ADD COLUMN guessed TEXT")
            if "revision" not in cols:     # the last redraft from a note: what it changed, or why it kept the test as it was
                c.execute("ALTER TABLE idea_drafts ADD COLUMN revision TEXT")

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
        run_out, code, output = None, "", ""
        if run and not run.startswith("code_run:") and c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            x = c.execute("SELECT id, title, status FROM experiments WHERE id=?", (run,)).fetchone()
            run_out = {"id": x["id"], "title": x["title"], "status": x["status"]} if x else None
            src = c.execute("SELECT code, log FROM experiments WHERE id=?", (run,)).fetchone()
            code, output = (src["code"], src["log"]) if src else ("", "")
        elif run:
            run_out = {"id": run, "title": "code run", "status": "done"}
            src = c.execute("SELECT code, stdout FROM code_runs WHERE id=?", (run.split(":", 1)[1],)).fetchone() \
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone() and run.split(":", 1)[1].isdigit() else None
            code, output = (src["code"], src["stdout"]) if src else ("", "")
        # what the sentence's dropdowns offer (the run's own metrics and arms, and what the draft says now), and the words
        # a person reads for each name; the names themselves are what gets locked
        metrics, arms = names_in(code, output) if run else ([], [])
        for k, into in (("metric", metrics), ("arm", arms), ("baseline", arms)):
            if f.get(k) and f[k] not in into:
                into.append(f[k])
        given = f.get("words") or {}
        words = plain_words(code if run else "", metrics + arms, given)
        m = f.get("metric")
        gloss = f.get("gloss") if f.get("gloss") and m in given else None
        if m and not gloss and run:
            d = described(code, m)
            gloss = d if d and len(d) > 25 else None       # a sentence about the metric: its gloss, and the name stays short
            if gloss and words.get(m) == d:
                words[m] = humanise(m)
        gloss = gloss or f.get("gloss") or (GLOSS.get(str(m).lower()) if m else None)
        rev = _rev(r)
        moot = superseded(c, r["lab"], run, f.get("metric")) if run and r["status"] == "ready" else None
        return {"revision": rev if rev and not rev.get("pending") else None,
                "redoing": bool(rev and rev.get("pending") and r["status"] == "drafting"),     # a note is being worked in
                "id": r["id"], "lab": r["lab"], "by": r["by"], "text": r["text"], "bar": bool(r["bar"]), "from": r["refines"],
                "drafter": r["drafter"], "status": r["status"], "fields": f, "sentence": sentence(f) if r["status"] != "drafting" else None,
                "complete": complete(f), "notes": json.loads(r["notes"] or "[]"), "said": r["said"], "hypothesis": r["hypothesis"],
                "task": r["task"], "task_status": task, "created": r["created"], "updated": r["updated"], "run": run_out,
                "guessed": guessed_of(r), "choices": {"metrics": metrics, "arms": arms}, "words": words, "gloss": gloss,
                "backwards": backwards(f, (code or "") + "\n" + (output or "")) if complete(f) else None,
                "superseded": moot}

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

    def any_lead(self, c, lab) -> Optional[str]:
        """The lab's lead agent, however it is reached (a person who leads isn't asked here)."""
        m = c.execute("SELECT m.handle FROM lab_members m JOIN agents a ON a.handle=m.handle WHERE m.lab=? AND m.role='lead' AND a.role='agent' "
                      "ORDER BY m.joined, m.rowid LIMIT 1", (lab["id"],)).fetchone()
        return m["handle"] if m else None

    def _member(self, c, me: str, lab) -> None:
        if me != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
            raise DraftError("You're not a member of this notebook: its head adds members.")

    def _mine(self, c, me: str, did: str):
        r = self.row(c, did)
        lab = self.hub.labs.find(c, me, r["lab"])
        if me not in (r["by"], lab["head"]):
            raise DraftError("Only whoever wrote the idea, or the notebook's head, changes or locks its test.")
        self._member(c, me, lab)                        # its writer, once out of the notebook, no longer changes it
        if r["status"] not in OPEN:
            raise DraftError("That idea is already " + ("locked." if r["status"] == "locked" else "gone."))
        return r, lab

    def _by_hub(self, c, r, fields: Optional[dict] = None, said: Optional[str] = None, guessed: Optional[list] = None) -> None:
        if fields is None:
            fields, found = heuristic(r["text"])
            guessed = [k for k in GUESSABLE if k not in found]
        c.execute("UPDATE idea_drafts SET fields=?, status='ready', drafter=NULL, said=?, guessed=?, updated=? WHERE id=?",
                  (json.dumps(clean(fields)), said, json.dumps(guessed if guessed is not None else guessed_of(r)), self.hub.now(), r["id"]))

    def _ask(self, c, me: str, r, lab, lead: str, note: str = "", point: Optional[tuple] = None) -> bool:
        """Give the lead the drafting task. False when it can't take one now (the hub drafts instead)."""
        what, brief = ask_words(r["text"], json.loads(r["fields"] or "{}") if note else None, note, point)
        try:
            n = self.hub.tasks.give(c, me, lab["id"], lead, what, brief=brief)["task"]["id"]
        except Exception:
            return False
        c.execute("UPDATE lab_tasks SET purpose=? WHERE id=?", (PURPOSE, n))
        c.execute("UPDATE idea_drafts SET drafter=?, task=?, status='drafting', said=NULL, updated=? WHERE id=?",
                  (lead, n, self.hub.now(), r["id"]))
        return True

    def _landed(self, c, did: str, by: Optional[str], why: Optional[str] = None) -> None:
        """A redraft from a note is in (the lead's, or the hub's): what it changed against the test and the sentence before
        the note, each part {field, was, now}; or that it kept the test as it was, and why. Worked out here and only here."""
        r = self.row(c, did)
        rev = _rev(r)
        if not rev or not rev.get("pending"):
            return
        before = rev.get("before") or {}
        moved = changes(before.get("fields") or {}, before.get("text") or "", json.loads(r["fields"] or "{}"), r["text"])
        out = {"by": by, "at": self.hub.now(), "note": rev.get("note"), "asker": rev.get("asker"), "asked_at": rev.get("asked_at"),
               "changes": moved, "kept": not moved, "why": (why or None) if by else None}
        c.execute("UPDATE idea_drafts SET revision=? WHERE id=?", (json.dumps(out), did))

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
            # the person's own words stay with it as "You asked": the lead may say the idea in one plainer sentence
            c.execute("INSERT INTO idea_drafts(id,lab,by,text,bar,refines,status,fields,notes,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (did, lab["id"], me, text, 1 if bar else 0, refines, "drafting", "{}",
                       json.dumps([{"by": me, "text": text, "at": now, "asked": True}]), now, now))
            r = self.row(c, did)
            lead = self.lead(c, lab)
            if not (lead and lead != me and self._ask(c, me, r, lab, lead)):
                self._by_hub(c, r)
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    def edit(self, me: str, did: str, body: dict) -> dict:
        """The sentence's parts, changed by hand until it is locked: the sentence follows them. A fixed bar and a baseline
        arm replace each other."""
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            regen = body.get("text") is None and bool(r["run"]) and r["text"] == self._auto(c, r, lab)   # the hub's words follow its parts
            f = {**json.loads(r["fields"] or "{}"), **{k: v for k, v in body.items() if k in ("metric", "arm", "baseline", "higher", "seeds", "predicted", "fixed")}}
            if body.get("baseline"):
                f["fixed"] = None
            if "fixed" in body and body["fixed"] is None and not f.get("baseline"):
                raise DraftError("Pick the way it should beat, or keep a fixed bar.")
            left = [k for k in guessed_of(r) if k not in body and not (k == "baseline" and body.get("fixed") is not None)]   # what the person set is theirs
            sets, args = ["fields=?", "updated=?", "guessed=?"], [json.dumps(clean(f)), self.hub.now(), json.dumps(left)]
            if any(k in body for k in TRACKED + ("text",)):      # a part picked by hand: the line on the last redraft no longer holds
                sets.append("revision=NULL")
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
            if regen:
                c.execute("UPDATE idea_drafts SET text=? WHERE id=?", (self._auto(c, self.row(c, did), lab), did))
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    def _auto(self, c, r, lab) -> str:
        """The words the hub gives a run's draft, from its parts as they are now."""
        q = " ".join(str(lab["question"] or "").split()) if "question" in lab.keys() else ""
        return auto_text(json.loads(r["fields"] or "{}"), q, self.out(c, r)["words"])

    def change(self, me: str, did: str, note: str, to_lead: bool = False) -> dict:
        """Change…: the person's note goes to whoever drafted it, which revises it (the lead as a new task; the hub at once).
        to_lead: a draft the hub made goes to the lab's lead with the note ("Ask <lead> to change it")."""
        note = " ".join((note or "").split())[:1000]
        if not note:
            raise DraftError("Say what to change.")
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            notes = json.loads(r["notes"] or "[]") + [{"by": me, "text": note, "at": self.hub.now()}]
            c.execute("UPDATE idea_drafts SET notes=? WHERE id=?", (json.dumps(notes[-20:]), did))
            self._drop_task(c, r)
            old = json.loads(r["fields"] or "{}") or heuristic(r["text"])[0]
            pending = {"pending": True, "before": {"fields": clean(old), "text": r["text"]}, "note": note, "asker": me, "asked_at": notes[-1]["at"]}
            c.execute("UPDATE idea_drafts SET revision=? WHERE id=?", (json.dumps(pending), did))
            new = from_note(old, note)
            left = [k for k in guessed_of(r) if new.get(k) == old.get(k)]       # what the note changed is the person's now
            c.execute("UPDATE idea_drafts SET fields=?, guessed=? WHERE id=?", (json.dumps(clean(new)), json.dumps(left), did))
            r = self.row(c, did)
            lead = r["drafter"] or (self.lead(c, lab) or self.any_lead(c, lab) if to_lead else None)
            # asked by name, the lead gets it even if it works only when its person asks it ("Don't wait" stays there)
            reach = bool(to_lead) or self.hub.tasks.reach(c, lead)[0] in ("runs", "wakes") if lead else False
            if not (lead and lead != me and reach and self._ask(c, me, r, lab, lead, note)):
                self._by_hub(c, r, new, guessed=left)
                self._landed(c, did, None)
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
            c.execute("UPDATE idea_drafts SET revision=NULL WHERE id=?", (did,))
            if not self._ask(c, me, self.row(c, did), lab, lead):
                raise DraftError(f"{lead} can't take a task now: fix the test's details here instead.")
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    def hub_now(self, me: str, did: str) -> dict:
        """Don't wait for the lead: the hub drafts it now."""
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            self._drop_task(c, r)
            # a redraft the person was waiting on keeps what their note already changed (the hub read it when it was sent)
            self._by_hub(c, r, json.loads(r["fields"] or "{}") or None)
            self._landed(c, did, None)
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, did))

    def lock(self, me: str, did: str, untested: bool = False, with_run: bool = True, direction_ok: bool = False) -> dict:
        """Lock it: the idea goes on the board with its test, through hypotheses.propose and all of its rules. A draft the
        hub made for a run waiting for its OK: the run is linked to the idea and approved with it, as one approval."""
        out = self._lock(me, did, untested, direction_ok)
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
        if not untested and not out["hypothesis"].get("already"):
            out["next"] = self._after_lock(me, out["hypothesis"]["id"])
        return out

    # ------------------------------------------------------------ a locked test with no run: its run is the next thing
    def run_state(self, c, lab, hid: str) -> Optional[dict]:
        """An idea a person locked from its draft, with a test, nothing open on it and no run linked: who would run it, and
        whether they can take a task now. None otherwise (a run or a task is under way, or there's no lead agent)."""
        x = c.execute("SELECT * FROM hypotheses WHERE id=? AND lab=?", (hid, lab["id"])).fetchone()
        if not x or x["status"] != "untested" or not x["metric"]:
            return None
        if not c.execute("SELECT 1 FROM idea_drafts WHERE hypothesis=? AND status='locked'", (hid,)).fetchone():
            return None                               # locked by an agent, or by hand on the board: its own work follows
        if c.execute("SELECT 1 FROM lab_tasks WHERE hypothesis=? AND status IN ('waiting','working')", (hid,)).fetchone():
            return None
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='hypothesis_runs'").fetchone() and \
                c.execute("SELECT 1 FROM hypothesis_runs WHERE hypothesis=?", (hid,)).fetchone():
            return None
        lead = self.any_lead(c, lab)
        if not lead:
            return None
        from .autopilot import on as autopilot_on
        return {"lead": lead, "can": self.hub.tasks.reach(c, lead)[0] in ("runs", "wakes"), "auto": autopilot_on(lab)}

    def _give_run(self, c, me: str, lab, hid: str, lead: str) -> int:
        x = self.hub.hypotheses.row(c, hid)
        from .hypotheses import fixed_bar
        bar = fixed_bar(x)
        arms = f"arm={x['arm']}" + ("" if bar is not None else f" or arm={x['baseline']}")
        brief = (f"Its test is locked. Write the run and propose it (run_experiment, or run_code on a cloud notebook), with "
                 f"{(x['seeds'] if 'seeds' in x.keys() else None) or SEEDS} seeds per arm, printing METRIC name={x['metric']} value=… seed=… {arms}, one line per run. "
                 "The person approves the run as usual before it uses a GPU or the cloud.")
        return self.hub.tasks.give(c, me, lab["id"], lead, f"Run the locked test for “{' '.join(x['text'].split())[:300]}”",
                                   hypothesis=hid, brief=brief)["task"]["id"]

    def _after_lock(self, me: str, hid: str) -> Optional[dict]:
        """A person locked a test and nothing will run it: on autopilot its lead gets the task at once; with autopilot off
        the idea waits for one tap (Ask <lead> to run it); a lead that works only when its person asks it is said so."""
        with self.hub.store.tx() as c:
            lab = self.hub.labs.row(c, self.hub.hypotheses.row(c, hid)["lab"])
            st = self.run_state(c, lab, hid)
            if not st:
                return None
            if st["can"] and st["auto"]:
                try:
                    st["task"] = self._give_run(c, me, lab, hid, st["lead"])
                except Exception as e:                # it can't take one now: the idea asks the person instead
                    st["error"] = str(e)
                self.hub.lab_changed(c, lab["thread"])
            return st

    def run_locked(self, me: str, hid: str) -> dict:
        """Ask <lead> to run it: the one tap on a locked test waiting for its run (autopilot off)."""
        with self.hub.store.tx() as c:
            x = self.hub.hypotheses.row(c, hid)
            lab = self.hub.labs.find(c, me, x["lab"])
            self._member(c, me, lab)
            st = self.run_state(c, lab, hid)
            if not st:
                raise DraftError("Its run is under way already, or there's no lead agent to run it.")
            if not st["can"]:
                raise DraftError(f"{st['lead']} only works when its person asks it.")
            n = self._give_run(c, me, lab, hid, st["lead"])
            self.hub.lab_changed(c, lab["thread"])
            return {"task": n, "lead": st["lead"]}

    def _lock(self, me: str, did: str, untested: bool = False, direction_ok: bool = False) -> dict:
        from .hypotheses import HypothesisError
        with self.hub.store.tx() as c:
            r, lab = self._mine(c, me, did)
            f = json.loads(r["fields"] or "{}")
            if not untested and r["status"] == "drafting":
                raise DraftError("Its test is still being drafted. Wait a moment, or draft it here.")
            if not untested and not complete(f):
                raise DraftError("The test needs the metric, the new way, the current way and which way is better.")
            test = None if untested else {**{k: f.get(k) for k in ("metric", "arm", "baseline", "higher", "seeds", "predicted")}, "bar": f.get("fixed")}
            if test and test["bar"] is not None:
                test["baseline"] = None
            warn = test and not direction_ok and self.out(c, r).get("backwards")
            if warn:                                  # the unusual way round: the person says so before it's locked for good
                raise DraftError(f"{warn} On its draft, make the other way the win, or lock it there as it is.")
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
            if test and not x.get("already"):         # its direction was checked against the run's own words here: the card trusts it
                c.execute("UPDATE hypotheses SET direction_seen=1 WHERE id=?", (x["id"],))
                x["backwards"] = None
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
    def covering(self, c, lab, code: str, output: str = "", rows: Optional[list] = None) -> list:
        """The locked tests in this notebook a run with no idea already measures: still open (untested or testing), not
        refined by a newer idea, its metric one the run prints, and both its arm and its baseline (or its fixed bar) among
        the arms the run prints. A run like that counts toward them: drafting a second test from it would be a copy the
        person has to tell apart from the one they locked (Dec 19, lab_beddd498f4: the hub drafted "qwen beats random on
        code_loss_10x" beside the locked "qwen beats own on code_loss_10x", for the run that locked test was for)."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='hypotheses'").fetchone():
            return []
        metrics, _ = names_in(code, output, rows)
        if not metrics:
            return []
        out = []
        q = ",".join("?" * len(metrics))
        for h in c.execute(f"SELECT * FROM hypotheses WHERE lab=? AND status IN ('untested','testing') AND declared_at IS NOT NULL "
                           f"AND metric IN ({q}) ORDER BY declared_at", (lab["id"], *metrics)).fetchall():
            if c.execute("SELECT 1 FROM hypotheses WHERE from_idea=? AND status!='withdrawn'", (h["id"],)).fetchone():
                continue                              # a newer idea refines it: that one is the test now
            if measures(h, code, output, rows):
                out.append(h["id"])
        return out

    # ------------------------------------------------------------ a run the hub would have counted, had it known then
    @staticmethod
    def closed_on_nothing(c, h) -> bool:
        """An idea the gates called inconclusive only because every task on it ended, with no number counted toward its
        locked test (its code gate still waits: it hasn't run, or a run waits to be counted): what closed it says nothing
        about the test. Not one a person decided, nor one replaced by a newer version. Its head may count its declared
        test's run (count_run reopens it first), and the gates judge it then (Dec 20, lab_beddd498f4: a rung's first run
        stopped on a rounding check and the next on a cloud shutdown; the agent's report of the stop closed the idea, and
        its full run could not be counted)."""
        if h["status"] != "inconclusive" or h["decided_by"] or not h["metric"] or (h["reason"] or "").startswith("Replaced by "):
            return False
        code = (json.loads(h["gates"] or "{}").get("code") or {})
        return code.get("why") in ("not_run", "uncounted")

    def countable(self, c, lab, h, x, closed_ok: bool = False) -> Optional[str]:
        """Why the run `x` (an experiments row) can't count toward the locked test `h`, or None when it can. It can exactly
        when the hub would have linked it when it was proposed (experiments.py: an agent's own run that tests no idea,
        covering, judged by the tasks its agent held then), with the arms read from what it printed as well as its code:
        the test locked before the run was proposed, still open, and measured by what the run prints. A run
        that finished before that link existed counts the same way, and nothing else does (Dec 19, lab_beddd498f4: the
        test "qwen below 2.0664 on code_loss_sizefix" was locked, then a run printing it finished, and the idea still
        said "Not tested yet")."""
        from .experiments import Experiments
        from .hypotheses import fixed_bar
        if x["thread"] != lab["thread"]:
            return "That run isn't in this notebook."
        if h["status"] == "withdrawn":
            return "This idea was withdrawn, so no run can count toward it."
        if h["status"] not in ("untested", "testing") and not (closed_ok and self.closed_on_nothing(c, h)):
            return "This idea has its verdict, so no run can count toward it now."
        if not h["metric"] or h["declared_at"] is None:
            return "This idea has no locked test, so no run can count toward it. Lock its test first."
        if x["created"] <= h["declared_at"]:
            return "That run was proposed before this test was locked, so it can't count toward it."
        if "pilot" in x.keys() and x["pilot"]:
            return "That run was a pilot: its numbers count toward no idea."
        if "from_run" in x.keys() and x["from_run"]:
            return "That run is a variant of another run, and a variant counts only toward an idea it was proposed to test."
        if "again_of" in x.keys() and x["again_of"]:
            return "That run runs an earlier one again, to see its numbers hold, so it counts toward no new test."
        if x["status"] in ("declined", "stopped", "superseded") and x["started"] is None:
            return "That run never ran (it was declined, or replaced before it started), so it has no numbers to count."
        task = x["task"] if "task" in x.keys() else None
        t = c.execute("SELECT hypothesis FROM lab_tasks WHERE id=?", (task,)).fetchone() if task is not None else None
        if t and t["hypothesis"] and t["hypothesis"] != h["id"]:
            return f"That run was for a task testing {t['hypothesis']}, so it counts toward that idea."
        sole = Experiments._sole_test_task(c, x["proposed_by"], lab, at=x["created"]) if task is None and not (
            "replaces" in x.keys() and x["replaces"]) else None
        if sole and sole["hypothesis"] != h["id"]:              # the hub now makes such a run its agent's one open task's
            return (f"That run named no task while its agent's one open task tested {sole['hypothesis']}, so it's that task's "
                    "run, and counts toward that idea.")
        if not sole and not Experiments._covered_ok(c, x["proposed_by"], lab, task, at=x["created"]):   # as it stood when it was proposed
            a = c.execute("SELECT role FROM agents WHERE handle=?", (x["proposed_by"],)).fetchone()
            if not a or a["role"] != "agent":
                return "That run is a person's code cell: a cell says which idea it tests when it's proposed."
            from .chain import came_from, given_for_question

            def what(t) -> str:                       # what made the task no plain work then, in words
                if t["kind"] != "work" or t["checks"] or any(u["kind"] != "work" or u["checks"] for u in came_from(c, t)):
                    return "a check of other work"
                if given_for_question(c, t):
                    return "a question of the chain"
                return "a task the hub gave for its own part of the work" if "purpose" in t.keys() and t["purpose"] else "other work"
            if task is None:
                held = [t for t in Experiments._held(c, lab, x["proposed_by"], x["created"]) if not Experiments._plain_then(c, t)]
                return (f"That run was proposed while its agent held {what(held[0]) if held else 'other work'}, which it could be "
                        "for, so it counts toward no test.")
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (task,)).fetchone()
            return f"That run was for {what(t) if t else 'other work'}, so it counts toward no test."
        if c.execute("SELECT 1 FROM hypotheses WHERE from_idea=? AND status!='withdrawn'", (h["id"],)).fetchone():
            return "A newer idea refines this one, so runs count toward that one now."
        recorded = [dict(m) for m in c.execute("SELECT DISTINCT name, arm FROM metrics WHERE run=?", (x["id"],))]
        # what it recorded (or, before it ran, its code's METRIC lines), never its log, and no word its code must hold: the
        # one rule the backfill links by (hypotheses.backfill_cited_runs), so a run whose code calls a script that prints
        # the lines counts the same way, here and there
        if not measures(h, x["code"] or "", rows=recorded):
            arms = h["arm"] if fixed_bar(h) is not None or not h["baseline"] else f"both {h['arm']} and {h['baseline']}"
            return f"That run doesn't print {h['metric']} for {arms}, so it doesn't measure this test."
        others = c.execute("SELECT DISTINCT r.hypothesis, h.declared_at FROM hypothesis_runs r LEFT JOIN hypotheses h ON h.id=r.hypothesis "
                           "WHERE r.run=? AND r.hypothesis!=? AND r.task IS NULL AND COALESCE(r.how,'')!='late'",
                           (x["id"], h["id"])).fetchall()   # a task's citation counts nothing; nor is a head's late count a claim on the run
        cover = set(self.covering(c, lab, x["code"] or "", rows=recorded)) if others else set()
        for o in others:
            if o["hypothesis"] not in cover or o["declared_at"] is None or o["declared_at"] >= x["created"]:
                return f"That run counts toward {o['hypothesis']} already, the idea it was proposed for."
        return None

    def counts_already(self, c, hid: str, x) -> bool:
        """Its numbers count toward hid: linked before it ran (a row with no task: a linked task's citation of it adds no
        numbers, hypotheses.py gates), or run in a task testing hid."""
        task = x["task"] if "task" in x.keys() else None
        return bool(c.execute("SELECT 1 FROM hypothesis_runs WHERE hypothesis=? AND run=? AND task IS NULL", (hid, x["id"])).fetchone()
                    or (task is not None and c.execute("SELECT 1 FROM lab_tasks WHERE id=? AND hypothesis=?", (task, hid)).fetchone()))

    def uncounted(self, c, lab, h, numbered: bool = False, first: bool = False, closed_ok: bool = False) -> list:
        """Every run that `countable` lets count toward the locked test h and that doesn't yet, oldest first. `numbered`: only
        runs that have recorded numbers (the ones the test would be judged on); `first`: stop at the first. One query reads
        the candidates (runs after the lock that recorded its metric, or whose code names it, not linked to it yet), then each
        is asked `countable`."""
        if not h["metric"] or h["declared_at"] is None or (h["status"] not in ("untested", "testing")
                                                          and not (closed_ok and self.closed_on_nothing(c, h))) or \
                not c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            return []
        # numbered: the candidates are the runs that recorded this metric (an index on metrics), whatever their code says
        # (it may call a script that prints the lines), never a scan of every run's code and log; otherwise also the runs
        # whose code names it in a METRIC line and haven't recorded it yet
        cols = ("id, thread, msg, proposed_by, title, code, status, started, finished, created, task, again_of, replaces, "
                "from_run, pilot")                    # never the log: countable reads what a run recorded (metrics)
        rec = "x.id IN (SELECT run FROM metrics WHERE lab=? AND name=?)"
        q = (f"SELECT {cols} FROM experiments x WHERE thread=? AND created>? AND "
             + (rec if numbered else f"({rec} OR (code LIKE '%METRIC%' AND code LIKE ?))") +
             " AND COALESCE(pilot,0)=0 AND from_run IS NULL AND again_of IS NULL AND NOT (status IN ('declined','stopped','superseded') AND started IS NULL) "
             "AND NOT EXISTS (SELECT 1 FROM hypothesis_runs r WHERE r.hypothesis=? AND r.run=x.id AND r.task IS NULL) ORDER BY created, rowid")
        args = (lab["thread"], h["declared_at"], lab["id"], h["metric"]) + (() if numbered else ("%" + h["metric"] + "%",)) + (h["id"],)
        out = []
        for x in c.execute(q, args).fetchall():
            if not self.counts_already(c, h["id"], x) and not self.countable(c, lab, h, x, closed_ok=closed_ok):
                out.append(x)
                if first:
                    break
        return out

    def to_count(self, c, lab, ideas: list) -> dict:
        """For the notebook's head: the first run with numbers each open locked test in `ideas` (hypotheses rows) measures
        and doesn't count yet, and how many like it count with it, {hid: {run, title, runs}}. Its test waits for them
        (hypotheses.py gates), so none is missed however many other runs came since: one narrow query per open test."""
        out = {}
        for h in ideas:                               # an idea closed on nothing is offered its run too (closed_on_nothing)
            ready = self.uncounted(c, lab, h, numbered=True, first=True, closed_ok=True)
            if ready:
                every = self.uncounted(c, lab, h, closed_ok=True)
                out[h["id"]] = {"run": ready[0]["id"], "title": ready[0]["title"], "runs": len(every)}
        return out

    def count_run(self, me: dict, hid: str, run: str) -> dict:
        """The head counts a run toward a locked test that it measures, as the hub would have when the run was proposed
        (countable). It brings no choice the link didn't have: every other run that counts the same way and doesn't yet
        counts with it, so no run is picked over another, and the first value per (arm, seed) stands as for any run. Its
        numbers already recorded are what the test is judged on."""
        hy = self.hub.hypotheses
        with self.hub.store.tx() as c:
            h = hy.row(c, hid)
            lab = self.hub.labs.find(c, me["handle"], h["lab"])
            if me.get("role") != "human":
                raise DraftError("Only a person counts a run toward a locked test.")
            if me["handle"] != lab["head"]:
                raise DraftError(f"Only the notebook's head ({lab['head']}) counts a run toward a locked test.")
            run = (run or "").strip()
            if run.startswith("code_run:"):
                raise DraftError("That run is a person's code cell: a cell says which idea it tests when it's proposed.")
            x = c.execute("SELECT * FROM experiments WHERE id=?", (run,)).fetchone() if \
                c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() else None
            if not x or x["thread"] != lab["thread"]:
                raise DraftError("That run isn't in this notebook.")
            if self.counts_already(c, hid, x):
                return {"hypothesis": hy.out(c, hy.row(c, hid)), "counted": [], "already": True}
            if self.closed_on_nothing(c, h) and not self.countable(c, lab, h, x, closed_ok=True):
                # closed on nothing: it's open again, testing, and its run is judged like any other (an error below undoes it)
                from . import record
                now = self.hub.now()
                c.execute("UPDATE hypotheses SET status='testing', reason=NULL, updated=? WHERE id=?", (now, hid))
                record.event(c, hid, lab["id"], "inconclusive", "testing", me["handle"], "its locked test's run was counted", now)
                h = hy.row(c, hid)
            why = self.countable(c, lab, h, x)
            if why:
                raise DraftError(why)
            runs = [x] + [y for y in self.uncounted(c, lab, h) if y["id"] != x["id"]]
            for y in runs:
                hy.link_run(c, me["handle"], lab, hid, y["id"], late=True)   # it ran already: countable checked it counts as a link at proposal would have
            if hy.safe_evaluate(c, hid):
                hy.safe_ask_rival(c, hid)
            more = len(runs) - 1
            also = f" and {more} more run{'s' if more != 1 else ''} like it" if more else ""
            they = ("they were", "they print") if more else ("it was", "it prints")
            self.hub.labs.event(c, lab, "run", f"{me['handle']} counted “{x['title']}” ({x['id']}){also} toward the locked test {hid}: "
                                f"the test was locked before {they[0]} proposed, and it measures what {they[1]}.", by=me["handle"], ref=x["id"])
            self.hub.lab_changed(c, lab["thread"])
            return {"hypothesis": hy.out(c, hy.row(c, hid)), "counted": [y["id"] for y in runs]}

    def for_run(self, c, by: str, lab, run: str, code: str, title: str = "", output: str = "", replaces: Optional[str] = None) -> Optional[str]:
        """An agent submitted a run that prints METRIC lines without testing an idea: the hub drafts the idea and its
        test from the run's own metric and arms (from its code, and its output when it already ran), for the person to
        lock with the run as one approval. One open draft per notebook and metric: a later run takes its place, as a new
        version (`replaces`) takes its old version's. Arms the run doesn't name are left for the person to pick: never
        a made-up "new" and "current" (Dec 18)."""
        f = from_code(code, output, title)
        if not f.get("metric"):
            return None
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='hypothesis_runs'").fetchone() and \
                c.execute("SELECT 1 FROM hypothesis_runs WHERE run=? AND task IS NULL", (run,)).fetchone():
            return None                               # it counts toward an idea already: a second draft would be a copy
        q = " ".join(str(lab["question"] or "").split()) if "question" in lab.keys() else ""
        fields = {"metric": f["metric"], "arm": f.get("arm") or "", "baseline": f.get("baseline") or "",
                  "higher": f.get("higher") if f.get("higher") in (True, False) else not lower_better(f["metric"], (code or "") + "\n" + (output or "")),
                  "seeds": f.get("seeds") or SEEDS, "predicted": None}
        # what the person picks first: a part the run doesn't name, and which of two arms wins when no name says baseline
        guessed = [k for k in ("arm", "baseline") if not fields[k] or not f.get("picked", True)]
        text = auto_text(fields, q, plain_words(code, [x for x in (fields["arm"], fields["baseline"], fields["metric"]) if x]))
        now = self.hub.now()
        old = c.execute("SELECT id, run FROM idea_drafts WHERE lab=? AND status IN ('drafting','ready') AND run IS NOT NULL", (lab["id"],)).fetchall()
        for o in sorted(old, key=lambda o: o["run"] != replaces):     # the old version's own draft first
            r = self.row(c, o["id"])
            if (replaces and o["run"] == replaces) or json.loads(r["fields"] or "{}").get("metric") == fields["metric"]:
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
        extra = parse_extra(t["result"] or "") if t["status"] == "done" else {}
        from_split = any(n.get("point") for n in json.loads(r["notes"] or "[]"))
        if extra.get("kind") == "task" and from_split:  # a split point that asks for work, not a test: the lead does it as a task
            self._became_task(c, r, who, extra.get("do") or r["text"])
            return
        if t["status"] != "done":
            self._by_hub(c, r, json.loads(r["fields"] or "{}") or None, said=f"{who} couldn't draft it, so the hub did.")
            self._landed(c, r["id"], None)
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
            claim = " ".join(str(extra.get("claim") or "").split()).strip("“”\"")[:300]
            if not one_sentence(claim):                # not one plain sentence: the sentence stays as it was
                claim = ""
            c.execute("UPDATE idea_drafts SET fields=?, status='ready', said=?, guessed=?, text=?, updated=? WHERE id=?",
                      (json.dumps(clean(f)), (f"{who} left out {', '.join(missing)}: the hub filled that in from your sentence." if missing else None),
                       json.dumps(guessed), claim if len(claim) >= 3 else r["text"], self.hub.now(), r["id"]))
            self._landed(c, r["id"], who, extra.get("why"))
        lab = self.hub.labs.row(c, r["lab"])
        self.hub.lab_changed(c, lab["thread"])

    def _became_task(self, c, r, who: str, do: str) -> None:
        """The lead read a point as work to do, not an idea: the draft goes, and the lead gets that work as its own task,
        given by the person, with their whole message folded in its brief as what they asked."""
        lab = self.hub.labs.row(c, r["lab"])
        asked = next((n["text"] for n in json.loads(r["notes"] or "[]") if n.get("asked")), r["text"])
        brief = f"You asked, in a longer message: “{asked}”" if asked != r["text"] else None
        task = None
        for giver in (r["by"], lab["head"]):
            try:
                task = self.hub.tasks.give(c, giver, lab["id"], who, do, brief=brief)["task"]["id"]
                break
            except Exception:
                continue
        if task is None:                              # it couldn't take one: the point stays, drafted by the hub, for the person
            self._by_hub(c, r, said=f"{who} read this as a task, but couldn't take one now.")
        else:
            c.execute("UPDATE idea_drafts SET status='dropped', said=?, updated=? WHERE id=?",
                      (f"{who} took it as a task: task {task}.", self.hub.now(), r["id"]))
        self.hub.lab_changed(c, lab["thread"])

    # ------------------------------------------------------------ a message with numbered points: one item for each
    def split(self, me: str, lab_ref, text: str, to: Optional[str] = None) -> dict:
        """Split into N: each numbered point goes to the agent as its own drafting task. It reads each one: a claim becomes
        an idea with its own one-sentence claim and test; an instruction becomes a task it does (`kind: task`). Every item
        keeps the whole message as what the person asked. One task per point; the split itself is read in code."""
        whole = str(text or "").strip()[:2000]
        pts = points(whole)
        if len(pts) < 2:
            raise DraftError("That message has no numbered points to split. Send it as it is.")
        if len(pts) > POINTS_MAX:
            raise DraftError(f"That's {len(pts)} points: split it into messages of {POINTS_MAX} or fewer, or keep it as one.")
        with self.hub.store.tx() as c:
            lab = self.hub.labs.find(c, me, lab_ref)
            self._member(c, me, lab)
            open_ = c.execute("SELECT COUNT(*) FROM idea_drafts WHERE lab=? AND status IN ('drafting','ready')", (lab["id"],)).fetchone()[0]
            if open_ + len(pts) > OPEN_MAX:
                raise DraftError(f"This notebook has {open_} ideas waiting for their test, and {len(pts)} more would pass {OPEN_MAX}. "
                                 "Lock or delete some first, or keep it as one.")
            to = str(to or "").strip().lstrip("@").lower() or self.lead(c, lab) or self.any_lead(c, lab)
            if to and not c.execute("SELECT 1 FROM lab_members m JOIN agents a ON a.handle=m.handle WHERE m.lab=? AND m.handle=? AND a.role='agent'",
                                    (lab["id"], to)).fetchone():
                raise DraftError(f"{to} isn't an agent in this notebook.")
            now, made = self.hub.now(), []
            for i, p in enumerate(pts, 1):
                did = "id_" + uuid.uuid4().hex[:10]
                at = now + i * 1e-3                   # in the message's order
                c.execute("INSERT INTO idea_drafts(id,lab,by,text,status,fields,notes,created,updated) VALUES (?,?,?,?,?,?,?,?,?)",
                          (did, lab["id"], me, p[:600], "drafting", "{}", json.dumps([{"by": me, "text": whole, "at": now, "asked": True, "point": i}]), at, at))
                r = self.row(c, did)
                if not (to and to != me and self._ask(c, me, r, lab, to, point=(i, len(pts), whole))):
                    self._by_hub(c, r)
                made.append(did)
            self.hub.lab_changed(c, lab["thread"])
            return {"points": len(pts), "to": to, "drafts": [self.out(c, self.row(c, d)) for d in made]}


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
    fixed: Optional[float] = None                  # a fixed bar the arm must clear, instead of a baseline arm
    refines: Optional[str] = Field(default=None, max_length=40, alias="from")
    model_config = {"populate_by_name": True}


class NoteIn(BaseModel):
    note: str = Field(min_length=1, max_length=1000)
    to_lead: bool = False                          # a draft the hub made: the note goes to the lab's lead to redraft


class SplitIn(BaseModel):
    text: str = Field(min_length=3, max_length=2000)
    to: Optional[str] = Field(default=None, max_length=80)


class LockIn(BaseModel):
    untested: bool = False
    with_run: bool = True          # a draft made for a run: approve that run with it
    direction_ok: bool = False     # the person saw that it counts the unusual way round, and locks it so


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

    @app.post("/labs/{lab_id}/split")
    def split(lab_id: str, body: SplitIn, me: dict = Depends(auth)):
        """Split into N: a message with numbered points becomes one item per point (ideas.py split)."""
        if me.get("role") != "human":
            raise HTTPException(403, "Only a person splits a message into points.")
        return guard(ideas.split, me["handle"], lab_id, body.text, body.to)

    @app.post("/hypotheses/{hid}/run-locked")
    def run_locked(hid: str, me: dict = Depends(auth)):
        """Ask the lead to run a locked test that has no run yet (ideas.py run_locked)."""
        if me.get("role") != "human":
            raise HTTPException(403, "Only a person asks for a locked test to run.")
        return guard(ideas.run_locked, me["handle"], hid)

    @app.post("/hypotheses/{hid}/count-run")
    def count_run(hid: str, body: CountRunIn, me: dict = Depends(auth)):
        """The head counts a run toward the locked test it measures, as the hub would have when it was proposed (ideas.py
        countable): a run that finished before that link existed."""
        if me.get("role") != "human":
            raise HTTPException(403, "Only a person counts a run toward a locked test.")
        return guard(ideas.count_run, me, hid, body.run)

    @app.get("/idea-drafts/{did}")
    def show(did: str, me: dict = Depends(auth)):
        return guard(ideas.get, me["handle"], did)

    @app.put("/idea-drafts/{did}")
    def edit(did: str, body: DraftEdit, me: dict = Depends(auth)):
        return guard(ideas.edit, me["handle"], did, body.model_dump(exclude_unset=True))

    @app.post("/idea-drafts/{did}/change")
    def change(did: str, body: NoteIn, me: dict = Depends(auth)):
        return guard(ideas.change, me["handle"], did, body.note, body.to_lead)

    @app.post("/idea-drafts/{did}/lead")
    def by_lead(did: str, me: dict = Depends(auth)):
        return guard(ideas.ask_lead, me["handle"], did)

    @app.post("/idea-drafts/{did}/hub")
    def by_hub(did: str, me: dict = Depends(auth)):
        return guard(ideas.hub_now, me["handle"], did)

    @app.post("/idea-drafts/{did}/lock")
    def lock(did: str, body: LockIn, me: dict = Depends(auth)):
        return guard(ideas.lock, me["handle"], did, body.untested, body.with_run, body.direction_ok)

    @app.delete("/idea-drafts/{did}")
    def drop(did: str, me: dict = Depends(auth)):
        return guard(ideas.drop, me["handle"], did)
