"""Hypotheses and gates: research as branches that must pass checks, not a conveyor belt of steps.

Anyone in a lab (a person or an agent) proposes a hypothesis. Work that tests it is a task linked to it. Nothing is
ever deleted: a falsified hypothesis stays, with why, so nobody runs the same dead end twice.

    untested → testing → survived | falsified | inconclusive

A hypothesis survives only when the hub's three gates pass, worked out from the record, not from anyone's say-so:

- Evidence gate: a task that tested it finished "supports" with backed claims (verified quotes or run output, see
  provenance.py), and none of its sources is a retracted paper. From gates version 5 a quote must be the source's
  words exactly (or a pointer to its sentences), and what's kept and shown is the source's own text.
- Code gate (a declared test: metric, the arm that should win, the baseline, which way is better): every METRIC line
  of that metric recorded after the test was declared, from any task linked to the hypothesis whatever it concluded,
  with the first value for each (arm, seed) standing. Each arm needs at least 3 seeds that differ; the win must clear a
  one-sided Welch t-test at p < 0.01. Or, instead of a baseline, a fixed bar (a number the arm must clear, gates version 4):
  the arm's per-seed values against it, a one-sided one-sample t-test at p < 0.01, under the same seed rules. Runs report metrics by printing lines like
  `METRIC name=accuracy value=41.2 seed=1 arm=short-first`; the hub reads them, so the numbers are the run's own.
- Rival gate: someone other than the author checked the supporting task and it held, from a different company when
  the lab has one. With only one company's agents in the lab, a same-company check passes, and the page says so.

A task that finishes "refutes" quoting a source falsifies it. Runs falsify only through the declared test: when it goes
the other way at p < 0.01 and another agent (another company's, when the lab has one) opened that run and its check
held. Until then a loss is inconclusive, because swapped arm labels or a mis-declared direction look exactly the same.
With no declared test, runs can't falsify. The lab's head can always overrule (survived,
falsified, reopen), and the record says the head did. A hypothesis marked as addressing what would change the lab's
mind tells the head the moment it survives.

Novelty sits beside the gates and never moves the status: a hypothesis can survive and still not be new. A lab agent
searches the literature and answers with prior_work, one of three verdicts and no prose. "shown" or "close" must quote a
paper, and the hub opens that paper and keeps the answer only if the words are there. "none_found" must name the searches;
the hub runs each one itself and keeps the titles it saw, so anyone can see what was searched. A hypothesis is called
new only when it survived and a search found nothing.
"""
from __future__ import annotations

import json
import math
import re
import statistics
import uuid
from typing import Optional

from fastapi import Depends, HTTPException, Request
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
CREATE TABLE IF NOT EXISTS prior_work(
  id TEXT PRIMARY KEY, hypothesis TEXT NOT NULL, by TEXT NOT NULL, verdict TEXT NOT NULL, paper TEXT, title TEXT, quote TEXT,
  found_in TEXT, text_sha256 TEXT, queries TEXT NOT NULL DEFAULT '[]', seen TEXT NOT NULL DEFAULT '[]', task INTEGER,
  created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS prior_work_by_hypothesis ON prior_work(hypothesis, created);
"""
# withdrawn: its proposer (or the head) took it back while undecided, before its test was locked. Out of play: no gate
# works it out, no task, check, prior-work answer or run can work on it, a night never picks it. It stays in the record
# and its proof file, like every other idea.
STATUSES = ("untested", "testing", "survived", "falsified", "inconclusive", "withdrawn")
DECIDED = ("survived", "falsified", "inconclusive")
FINDINGS = ("supports", "refutes", "inconclusive")
SEEDS_MIN = 3
ALPHA = 0.01                 # one-sided, each way: a win or a loss must be this unlikely by chance alone
GATES_VERSION = 5            # bump when the rules change: stored verdicts are worked out again on start
# 4: a test may be a fixed bar instead of a baseline arm (bar: one arm's per-seed values against a number, a one-sided
# one-sample t-test at ALPHA, the same seed rules); a baseline arm named like a bar (bar_80) is never a measured arm.
# 5: the evidence gate's quotes are exact. A claim cites a source's sentences by pointer (ev_…#s12-14) or quotes it word
# for word (pieces split by …), once case, spacing, punctuation and what PDFs do to text are evened out; the 90% fuzzy
# match is gone. Numbers and negation are checked against the whole sentences the quote sits in, and a source claim's
# numbers must be in those sentences. Claims keep and show the source's own words. The code gate is version 4's.
# Receipts name their version, and the verifier recomputes each by the rules of its own version (VERIFIABLE).
VERIFIABLE = (3, 4, 5)
# a baseline that was a made-up arm standing for a fixed number (bar_80, bar-0.8): before version 4 a lab had no other
# way to say "above 80", and nothing measures such an arm. Rows printed for it are a number someone typed, never a baseline.
PRETEND_BAR = re.compile(r"(?i)bar(?:[\s_]+|-)?([+-]?\d+(?:\.\d+)?)%?")    # bar_80, bar-0.8, bar_-3 (a sign after the separator)
# fixes inside GATES_VERSION 3, each worked out again once on start (meta 'gate_rules'), without a new version: a signed
# receipt names its version, and a new one would make every receipt already issued fail to verify. 1: a grouped test's line
# without group= can't count; no run prints more groups than recordings it read; every data format goes through the data
# gate; a test declared after a linked task saw a result can't pass; a file written in the lab can't back an idea as a source
# 2: a run counts only when it was linked before it ran (proposed for a task testing the idea, or linked to it: named at
# proposal, measured by its locked test, counted by the head); citing a run in a claim adds no numbers. 3: a locked test
# isn't judged while a run it measures, proposed after it was locked, doesn't count yet (the head counts every such run at
# once, ideas.py count_run)
GATE_RULES = "3"
RIVAL_RULE = "5"             # the rival gate's rule alone: 2 = every counted run needs a rival who opened it (or, on the
                             # own-server branch, every task that backs it needs its own check); 3 = and each replication
                             # the test needs, a runner is a producer, a citation isn't, checks are listed; 4 = both 2s;
                             # 5 = a failing check of a counted run's task blocks survival, unverified-company passes carry
                             # a soft notice, and confirmed losses record their confirming checks
ROWS_MAX = 4000              # measurements one open verdict call takes
METRIC_LINE = re.compile(r"^[^\S\n]*METRIC\s+(.+)$", re.M)    # reads as ^\s*METRIC would, without its slow retries over blank lines
# a log experiments.cut_log cut: this head, the METRIC lines of the part it cut, then (if some didn't fit) CUT_FULL, then CUT_END
CUT_HEAD = "[earlier lines cut; their METRIC lines are kept here, as printed]\n"
CUT_FULL = "[more METRIC lines were cut than fit here, so only the ones above count]\n"
CUT_END = "[the end of the log]\n"
PAIR = re.compile(r"(\w+)=(\"[^\"]*\"|\S+)")
OPEN_MAX = 60
STATUS_WORDS = {"untested": "Not tested yet", "testing": "Testing", "survived": "Survived", "falsified": "Falsified",
                "inconclusive": "Inconclusive", "withdrawn": "Withdrawn"}
NOT_TESTED = "Not tested yet"     # an idea nothing has counted toward yet: untested, or stopped as inconclusive before any result
REPLACED = "Replaced"
PRIOR = ("shown", "close", "none_found")      # the only answers "has this been shown already?" takes
QUERIES_MIN = 2              # different searches behind a none_found
QUERIES_MAX = 6              # searches the hub runs again itself for one answer
SEEN_MAX = 5                 # papers the hub keeps from each of its own searches
SEARCH_TIMEOUT = 8           # seconds the hub waits on one source for one of its own searches
SEARCH_BUDGET = 45           # seconds for all of one answer's searches: any left after that are kept as not run
PRIOR_MAX = 40               # answers kept for one hypothesis
PRIOR_ROOM = 5               # open-task slots a lock's own paper check leaves free (ask_prior_on_lock)
PRIOR_TASK = "Prior work for hypothesis {}:"   # how a prior-work task starts: the answer that closes it names the same one


class HypothesisError(Exception):
    pass


class HypothesisIn(BaseModel):
    text: str = Field(min_length=3, max_length=600)
    why: Optional[str] = Field(default=None, max_length=1000)
    bar: bool = False                            # it addresses what would change the lab's mind
    # the test, said before any result: which METRIC, which arm should win, against which, and whether higher is better
    metric: Optional[str] = Field(default=None, max_length=80)
    arm: Optional[str] = Field(default=None, max_length=80)
    baseline: Optional[str] = Field(default=None, max_length=80)
    higher: Optional[bool] = None                # said outright with a test: never assumed
    seeds: Optional[int] = Field(default=None, ge=3, le=200)    # seeds per arm the verdict is taken on, fixed in advance
    predicted: Optional[float] = None            # the gain the proposer expects (arm over baseline, in the good direction)
    # a fixed bar the arm must clear instead of a baseline arm (`bar` above is the "would change the lab's mind" mark)
    bar_value: Optional[float] = None
    refines: Optional[str] = Field(default=None, max_length=40, alias="from")   # the idea on the board this one refines (hy_…)
    model_config = {"populate_by_name": True}


class TestIn(BaseModel):
    metric: str = Field(min_length=1, max_length=80)
    arm: str = Field(min_length=1, max_length=80)
    baseline: Optional[str] = Field(default=None, max_length=80)
    bar: Optional[float] = None                  # a fixed bar instead of a baseline arm: the arm must clear this number
    higher: bool
    seeds: Optional[int] = Field(default=None, ge=3, le=200)
    predicted: Optional[float] = None


class DecideIn(BaseModel):
    status: str
    reason: str = Field(default="", max_length=600)


class AskIn(BaseModel):
    to: str = Field(min_length=1, max_length=80)


class IdeaEdit(BaseModel):
    text: str = Field(min_length=3, max_length=600)
    why: Optional[str] = Field(default=None, max_length=1000)


WORDS_SKIP = set("a an the of on in at to for with and or is are be by from that this it its as than more less".split())


def _stem(w: str) -> str:
    return re.sub(r"(ings|ing|ed|es|s)$", "", w) if len(w) > 4 else w


DIRECTION = ("help", "improv", "increas", "rais", "beat", "gain", "boost", "outperform", "speed",
             "hurt", "worsen", "decreas", "reduc", "lose", "loss", "drop", "harm", "degrad", "slow", "underperform",
             "not", "no", "never", "without", "doesn", "don", "isn", "aren", "fail")


def _direction(words: list) -> frozenset:
    """The words that say which way a claim goes, in simple forms: two claims are the same only with the same ones."""
    return frozenset(d for w in words for d in DIRECTION if w == d or (len(d) > 3 and w.startswith(d)))


def same_words(a: str, b: str) -> bool:
    """The same sentence, whatever its capitals, spacing or closing full stop. Nothing else is dropped: a sign, an
    operator or a letter of another alphabet can change the claim ("> 80%" against "< 80%", "n!" against "n")."""
    w = lambda x: " ".join((x or "").casefold().split()).rstrip(" .")
    return w(a) == w(b)


def similar(a: str, b: str) -> bool:
    """Two hypotheses say much the same thing, in the same order: most of their words (in simple forms) in common and
    nearly the same sentence. The same words in another order ("A beats B" against "B beats A") is a different claim.
    A rewording with other words (synonyms) isn't caught here: the proposer is handed every dead end to avoid that."""
    import difflib
    wa_, wb_ = re.findall(r"[a-z0-9]+", a.lower()), re.findall(r"[a-z0-9]+", b.lower())
    if _direction(wa_) != _direction(wb_):
        return False                              # "improves" against "worsens", or one says "not": a different claim
    sa = [_stem(w) for w in wa_ if w not in WORDS_SKIP]
    sb = [_stem(w) for w in wb_ if w not in WORDS_SKIP]
    if not sa or not sb:
        return False
    if sorted(sa) == sorted(sb) and sa != sb:
        return False                              # the same words, rearranged: likely the opposite claim
    wa, wb = set(sa), set(sb)
    overlap = len(wa & wb) / len(wa | wb)
    ordered = difflib.SequenceMatcher(None, sa, sb).ratio()
    return overlap >= 0.75 and ordered >= 0.75 or ordered >= 0.9


def cut_block(log: str):
    """The block at the head of a cut log: (its METRIC lines, whether some didn't fit, where it ends, where the rest of
    the log starts), or None when the log wasn't cut."""
    if not (log or "").startswith(CUT_HEAD):
        return None
    i, kept = len(CUT_HEAD), []
    while log.startswith("METRIC ", i):
        j = log.find("\n", i) + 1
        if not j:
            break
        kept.append(log[i:j])
        i = j
    full = log.startswith(CUT_FULL, i)
    e = i + (len(CUT_FULL) if full else 0)
    if not log.startswith(CUT_END, e):
        return None
    return kept, full, i, e + len(CUT_END)


def parse_metrics(text: str) -> list:
    """`METRIC name=accuracy value=41.2 seed=1 arm=short-first` lines from a run's output, as data. A cut log whose block
    ran out of room counts its block only: a line after it could repeat an (arm, seed) whose first value was dropped."""
    out, b = [], cut_block(text)
    if b and b[1]:
        text = text[:b[2]]
    for m in METRIC_LINE.finditer(text or ""):
        kv = {k.lower(): v.strip('"') for k, v in PAIR.findall(m.group(1))}
        try:
            value = float(kv.get("value", ""))
        except ValueError:
            continue
        if not math.isfinite(value):              # nan and inf aren't measurements, and can't be compared or sent
            continue
        if kv.get("name"):
            out.append({"name": kv["name"][:80], "value": value, "seed": (kv.get("seed") or None), "arm": (kv.get("arm") or None),
                        **({"group": kv["group"]} if kv.get("group") else {})})
    return out[:2000]


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta (Lentz's method)."""
    tiny, qab, qap, qam = 1e-300, a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d; d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c; c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d; d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c; c = c if abs(c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    return h


def _betai(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def t_upper(t: float, df: float) -> float:
    """P(T > t) for Student's t with df degrees of freedom (df need not be whole)."""
    tt = min(abs(t), 1e150)                 # past this the tail is 0 to double precision for any df a test can have
    tail = 0.5 * _betai(df / 2.0, 0.5, df / (df + tt * tt))
    return tail if t > 0 else 1.0 - tail


def welch(a: list, b: list) -> Optional[dict]:
    """Welch's t for mean(a) - mean(b): t, its degrees of freedom, and the one-sided chance of a gap this big or bigger
    each way. None when there's too little to say (under 2 values an arm), and flat when an arm didn't vary at all."""
    if len(a) < 2 or len(b) < 2:
        return None
    if len(set(a)) == 1 or len(set(b)) == 1:
        return {"flat": True}
    try:                                       # t doesn't change with shift or scale: work where floats behave
        big = max(abs(x) for x in a + b)
        if not math.isfinite(big) or big == 0:
            return None
        a, b = [x / big for x in a], [x / big for x in b]
        centre = statistics.fmean(a + b)
        scale = max(abs(x - centre) for x in a + b)
        if not math.isfinite(scale) or scale == 0:
            return None
        a = [(x - centre) / scale for x in a]
        b = [(x - centre) / scale for x in b]
    except (OverflowError, ValueError, ZeroDivisionError):
        return None
    try:
        va, vb = statistics.variance(a), statistics.variance(b)
    except (OverflowError, ValueError):
        return None
    if va == 0 or vb == 0:
        return {"flat": True}
    wa, wb = va / len(a), vb / len(b)
    se2 = wa + wb
    t = (statistics.fmean(a) - statistics.fmean(b)) / math.sqrt(se2)
    df = 1.0 / ((wa / se2) ** 2 / (len(a) - 1) + (wb / se2) ** 2 / (len(b) - 1))
    if not (math.isfinite(t) and math.isfinite(df) and df > 0):
        return None
    pa, pb = t_upper(t, df), t_upper(-t, df)
    if not (math.isfinite(pa) and math.isfinite(pb)):
        return None
    return {"flat": False, "t": t, "df": df, "p_above": pa, "p_below": pb}


def one_sample(a: list, bar: float) -> Optional[dict]:
    """One-sample t for mean(a) - bar, shaped as welch()'s answer: t, df = n - 1, and the one-sided chance of a gap this
    big or bigger each way. None under 2 values, flat when the values didn't vary at all."""
    if len(a) < 2:
        return None
    if len(set(a)) == 1:
        return {"flat": True}
    try:                                       # t doesn't change with shift or scale: centre on the bar, then scale
        x = [v - bar for v in a]
        big = max(abs(v) for v in x)
        if not math.isfinite(big) or big == 0:
            return None
        x = [v / big for v in x]
        sd = statistics.stdev(x)
    except (OverflowError, ValueError, ZeroDivisionError):
        return None
    if not math.isfinite(sd) or sd == 0:
        return {"flat": True}
    t = statistics.fmean(x) / (sd / math.sqrt(len(x)))
    df = float(len(x) - 1)
    if not math.isfinite(t):
        return None
    pa, pb = t_upper(t, df), t_upper(-t, df)
    if not (math.isfinite(pa) and math.isfinite(pb)):
        return None
    return {"flat": False, "t": t, "df": df, "p_above": pa, "p_below": pb}


def bar_words(v) -> str:
    """A fixed bar as it was declared: 80, 0.75, -3 (no padding zeros)."""
    try:
        return format(float(v), ".10g")
    except (TypeError, ValueError):
        return str(v)


def pretend_bar(baseline) -> Optional[float]:
    """The number a baseline named like a fixed bar stands for (bar_80 → 80), or None for a real arm's name."""
    m = PRETEND_BAR.fullmatch(" ".join(str(baseline or "").split()))
    return float(m.group(1)) if m else None


def backwards_words(r) -> Optional[str]:
    """A locked test that counts the unusual way round (a higher damage, a lower accuracy): said on the idea's card and to
    the agent that locked it (ideas.backwards). Nothing is changed: a locked test stays as it was locked."""
    if "metric" not in r.keys() or not r["metric"] or fixed_bar(r) is not None:
        return None
    if "direction_seen" in r.keys() and r["direction_seen"]:
        return None                               # locked from a draft that checked it against its run's own words
    from .ideas import backwards
    return backwards({"metric": r["metric"], "higher": bool(r["higher"])})


def fixed_bar(r) -> Optional[float]:
    """A stored idea's fixed bar (hypotheses.pass_bar), or None: a two-arm test, or a row from before version 4."""
    try:
        v = r["pass_bar"] if "pass_bar" in r.keys() else None
    except (AttributeError, KeyError, IndexError):
        v = r.get("pass_bar") if isinstance(r, dict) else None
    return float(v) if v is not None else None


def test_words(t: Optional[dict]) -> str:
    """A declared test in a few words, the same everywhere it's shown: "matched_swap above 80 on gap_closed_pct" for a
    fixed bar, "short-first beats base on acc" for two arms."""
    if not t:
        return ""
    if t.get("bar") is not None:
        return f"{t['arm']} {'above' if t.get('higher', True) else 'below'} {bar_words(t['bar'])} on {t['metric']}"
    return f"{t['arm']} beats {t['baseline']} on {t['metric']}"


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
    w = welch(arms[ranked[0]], arms[ranked[1]]) if enough else None
    p = min(1.0, 2 * w["p_above"]) if w and not w["flat"] else None     # two-sided: which arm is best was picked after the fact
    return {"arms": stats, "best": ranked[0], "effect": effect, "spread": spread, "seeds_ok": enough, "flat": bool(w and w["flat"]),
            "p": p, "beats_noise": bool(p is not None and p < ALPHA)}


def clean_test(t: Optional[dict]) -> Optional[dict]:
    """A declared test, or None. Half a test is refused: a metric without arms can't be judged. A test is the arm against
    a baseline arm, or against a fixed bar (a number, `bar`), never both."""
    if not t or not any(t.get(k) not in (None, "") for k in ("metric", "arm", "baseline", "bar")):
        return None
    m, a, b = (" ".join(str(t.get(k) or "").split())[:80] for k in ("metric", "arm", "baseline"))
    bar = t.get("bar")
    if bar in (None, ""):
        bar = None
    else:
        if isinstance(bar, bool):
            raise HypothesisError("bar: the fixed number the arm must clear, like 80.")
        try:
            bar = float(bar)
        except (TypeError, ValueError):
            raise HypothesisError("bar: the fixed number the arm must clear, like 80.") from None
        if not math.isfinite(bar) or abs(bar) > 1e12:
            raise HypothesisError("bar: a finite number.")
        if b:
            raise HypothesisError("Give a baseline arm to beat or a fixed bar to clear, not both.")
    if bar is not None:
        if not (m and a):
            raise HypothesisError("A test against a fixed bar needs the metric and the arm that should clear it.")
        b = None
    elif not (m and a and b):
        raise HypothesisError("A test needs all three: the metric, the arm that should win, and the baseline it should beat "
                              "(or, instead of a baseline, a fixed bar: bar 80).")
    elif a == b:
        raise HypothesisError("The arm and the baseline must be different.")
    elif pretend_bar(b) is not None:
        raise HypothesisError(f"{b} reads as a fixed number, not an arm a run measures. To test against a fixed bar, leave "
                              f"baseline out and give bar: {bar_words(pretend_bar(b))}. If {b} is a real arm your runs measure, "
                              "give it a name that isn't a bar (say, the setting it stands for).")
    if t.get("higher") not in (True, False):
        raise HypothesisError("Say which way is better: higher true if a higher metric is better, false if lower is.")
    n = t.get("seeds")
    if n in (None, ""):
        n = SEEDS_MIN
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise HypothesisError("seeds: how many seeds per arm the verdict is taken on, a whole number.") from None
    if not SEEDS_MIN <= n <= 200:
        raise HypothesisError(f"seeds: at least {SEEDS_MIN} per arm (5 or more is better), at most 200.")
    # the gain expected, said with the test: logged beside the verdict and never part of it (the gates don't read it)
    pr = t.get("predicted")
    if pr in (None, ""):
        pr = None
    else:
        try:
            pr = float(pr)
        except (TypeError, ValueError):
            raise HypothesisError("predicted: the gain you expect, as a number in the metric's units (arm minus baseline, "
                                  "positive when the arm is better).") from None
        if not math.isfinite(pr) or abs(pr) > 1e12:
            raise HypothesisError("predicted: a finite number.")
    return {"metric": m, "arm": a, "baseline": b, "bar": bar, "higher": bool(t["higher"]), "seeds": n, "predicted": pr}


def seed_key(seed) -> Optional[str]:
    """One seed, however it was printed: ` 1`, `1` and `1.0` are the same seed; blank is no seed."""
    s = " ".join(str(seed if seed is not None else "")[:200].split()).lower()[:80]
    if not s:
        return None
    m = re.fullmatch(r"([+-]?)0*(\d{1,40})(?:\.0*)?", s)  # a whole number, however written: exact, never through a float
    if m:
        n = m.group(2).lstrip("0") or "0"
        return ("-" if m.group(1) == "-" and n != "0" else "") + n
    return s


def group_key(group) -> Optional[str]:
    """A METRIC line's group (its source recording), as one name: blank is no group."""
    g = " ".join(str(group if group is not None else "")[:200].split())[:80]
    return g or None


def directed_test(rows: list, arm: str, baseline: Optional[str], higher: bool, seeds: Optional[int] = SEEDS_MIN,
                  bar: Optional[float] = None) -> dict:
    """The declared test: does `arm` beat `baseline` on this metric, in the declared direction, beyond chance (a one-sided
    Welch t-test at p < ALPHA, each arm at least SEEDS_MIN seeds that differ)? A win the other way is a loss, not a pass. The first value reported for each (arm, seed) is the one that
    counts, a rule fixed before any run: reporting a seed again (a retry, a relabel) can't replace it, and how many
    repeats there were is said. The rows used and the runs they came from are returned, so a run again can be judged
    on exactly them.

    With `bar` (a fixed number declared with the test, version 4) there is no baseline arm: the arm's values (one per
    seed, or per recording) are tested against the bar with a one-sided one-sample t-test at the same ALPHA, under the same
    seed rules. Only the arm's own rows are read: a row for any other arm, one named like the bar included, can't count."""
    sides = (arm,) if bar is not None else (arm, baseline)
    # rows with a group (METRIC … group=<source recording>): clips of one recording aren't independent, so each group
    # is one unit, its values averaged, and n is the number of groups. A value counts once per (arm, seed, group).
    grouped = any(group_key(r.get("group")) for r in rows if " ".join(str(r.get("arm") or "").split()) in sides)
    # A line without group= in a test whose lines have one (group None below) is never a unit of its own: clips of one
    # recording would pass as many. It's kept with the rows (a receipt carries it), and if its seed is among the planned
    # ones the test can't pass (judge: ungrouped); a later seed's doesn't move the verdict.
    by, reported, seen = {}, {}, []
    for r in rows:
        a_ = " ".join(str(r.get("arm") or "").split())
        sk = seed_key(r.get("seed"))
        if a_ in sides and sk is not None:
            g = group_key(r.get("group")) if grouped else None
            k = (a_, sk, g) if grouped else (a_, sk)
            if k not in by:
                by[k] = r["value"]
                u = {"arm": a_, "seed": sk, "value": r["value"], "run": r.get("run"), "task": r.get("task")}
                if grouped:
                    u["group"] = g
                seen.append(u)
            if not grouped or g:
                reported[k] = reported.get(k, 0) + 1
    ungrouped = 0
    if grouped:
        order = {a: [] for a in sides}
        for u in seen:
            if u["seed"] not in order[u["arm"]]:
                order[u["arm"]].append(u["seed"])
        ungrouped = sum(1 for u in seen if u["group"] is None and (seeds is None or u["seed"] in order[u["arm"]][:seeds]))
    # the verdict is taken on the first `seeds` seeds of each arm, a number fixed with the test: no looking again after
    # every new seed until it passes. Later seeds are kept (a replication can use them) but don't move the verdict.
    used, count, firsts = [], {a: 0 for a in sides}, {a: [] for a in sides}
    for u in seen:
        if grouped:                               # the first `seeds` distinct seeds of the arm, every group in them
            if u["group"] is None:
                continue
            if u["seed"] not in firsts[u["arm"]] and (seeds is None or len(firsts[u["arm"]]) < seeds):
                firsts[u["arm"]].append(u["seed"])
            if u["seed"] in firsts[u["arm"]]:
                used.append(u)
            continue
        if seeds is None or count[u["arm"]] < seeds:
            count[u["arm"]] += 1
            used.append(u)
    groups = {}
    if grouped:                                   # one value per group: the mean of its clips, in the order groups first came
        vals = {}
        for a in sides:
            means = {}
            for u in used:
                if u["arm"] == a:
                    means.setdefault(u["group"], []).append(u["value"])
            try:
                vals[a] = [statistics.fmean(v) for v in means.values()]
            except (OverflowError, ValueError):
                vals[a] = []
            groups[a] = list(means)
        seeds_in = {a: len(firsts[a]) for a in sides}
    else:
        vals = {a: [u["value"] for u in used if u["arm"] == a] for a in sides}
    def _mean(v):
        try:
            m = statistics.fmean(v)
            return m if math.isfinite(m) else None
        except (OverflowError, ValueError):
            return None
    def _spread(v):
        try:
            d = max(v) - min(v)
            return d if math.isfinite(d) else None
        except OverflowError:
            return None
    stats = {a: {"n": len(v), "mean": _mean(v) if v else None, "spread": _spread(v) if len(v) > 1 else None} for a, v in vals.items()}
    if grouped:                                   # every planned seed in, and enough independent recordings to compare
        enough = all(seeds_in[a] >= (seeds or SEEDS_MIN) and stats[a]["n"] >= SEEDS_MIN for a in sides)
    else:
        enough = all(stats[a]["n"] >= (seeds or SEEDS_MIN) for a in sides)
    spreads = [stats[a]["spread"] for a in sides if stats[a]["spread"] is not None]
    spread = max(spreads) if spreads else None
    effect = None
    other = bar if bar is not None else stats[baseline]["mean"]
    if stats[arm]["mean"] is not None and other is not None:
        try:
            effect = (stats[arm]["mean"] - other) * (1 if higher else -1)
        except OverflowError:
            effect = None
        if effect is not None and not math.isfinite(effect):
            effect = None
    w = (one_sample(vals[arm], bar) if bar is not None else welch(vals[arm], vals[baseline])) if enough else None
    flat = bool(w and w["flat"])
    broken = bool(enough and (w is None or effect is None))   # numbers the arithmetic can't hold: never a verdict
    p_win = p_loss = None
    if w and not flat:
        p_win, p_loss = (w["p_above"], w["p_below"]) if higher else (w["p_below"], w["p_above"])
    return {"arms": stats, "arm": arm, "baseline": baseline if bar is None else None, **({"bar": bar} if bar is not None else {}), "higher": higher, "effect": effect, "spread": spread, "seeds_ok": enough,
            "flat": flat, "broken": broken, "p_win": p_win, "p_loss": p_loss, "alpha": ALPHA, "planned": seeds,
            "extra": sum(1 for u in seen if not grouped or u["group"] is not None) - len(used), "repeats": sum(n - 1 for n in reported.values()), "rows": used, "all_rows": seen,
            "runs": sorted({u["run"] for u in used if u["run"]}),
            "beats_noise": bool(p_win is not None and p_win < ALPHA),
            "wrong_way": bool(p_loss is not None and p_loss < ALPHA),
            **({"grouped": True, "groups": {a: len(groups[a]) for a in sides}, "ungrouped": ungrouped,
                "seeds_in": seeds_in, "one_group": len(set().union(*(groups[a] for a in sides))) == 1} if grouped else {})}


def _p(x: float) -> str:
    return "p < 0.0001" if x < 0.0001 else f"p = {x:.2g}"


# ---------------------------------------------------------------- the effect, said one way everywhere
# Δ is always the new arm's mean minus the current one's (arm minus baseline), with its own sign. When lower is better
# the sign is never flipped: the words beside it say "lower is better", so a negative Δ is then the predicted direction.
# The verdict's sentence, the app's table, the shared page, the proof file and the overnight report all print this Δ,
# with num() below (the app's num(), digit for digit), so two numbers side by side can't disagree.
def num(v, digits: int = 4) -> str:
    """A measured number at a results table's precision: the app's num() (app.js), the same digits and rounding."""
    from decimal import ROUND_HALF_UP, Decimal
    if v is None or not math.isfinite(v):
        return "–"
    v = float(v) or 0.0                              # -0.0 prints as 0, as in the app
    a = abs(v)
    if a < 0.001 or a >= 1e6:
        if a == 0:
            return "0." + "0" * digits
        d = Decimal(v)
        e = d.adjusted()
        m = d.scaleb(-e).quantize(Decimal("0.01"), ROUND_HALF_UP)
        if abs(m) >= 10:
            e += 1
            m = d.scaleb(-e).quantize(Decimal("0.01"), ROUND_HALF_UP)
        return f"{m}e{'+' if e >= 0 else '-'}{abs(e)}"
    places = 1 if a >= 100 else 2 if a >= 10 else digits
    return str(Decimal(v).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP))


def signed(v, digits: int = 4) -> str:
    """num() with a + on a positive number (the app's signed())."""
    return "–" if v is None else ("+" if v > 0 else "") + num(v, digits)


def delta(d: dict) -> Optional[float]:
    """Δ: the new arm's mean minus the current one's (or minus the fixed bar), from directed_test's result. None before
    both have a number."""
    try:
        a = d["arms"][d["arm"]]["mean"]
        b = d["bar"] if d.get("bar") is not None else d["arms"][d["baseline"]]["mean"]
    except (KeyError, TypeError):
        return None
    if a is None or b is None:
        return None
    try:
        x = a - b
    except OverflowError:
        return None
    return x if math.isfinite(x) else None


def delta_words(d: dict, metric: str) -> str:
    """Δ as the verdict's sentence says it: "Δ = -0.0032 ece (lower is better)"; against a fixed bar, "mean 83.10, Δ = +3.10
    gap_closed_pct from the bar of 80 (higher is better)"."""
    if d.get("bar") is not None:
        return (f"mean {num((d['arms'].get(d['arm']) or {}).get('mean'))}, Δ = {signed(delta(d))} {metric} from the bar of "
                f"{bar_words(d['bar'])} ({'higher' if d['higher'] else 'lower'} is better)")
    return f"Δ = {signed(delta(d))} {metric} ({'higher' if d['higher'] else 'lower'} is better)"


def replications(d: dict) -> int:
    """How many single runs, each on seeds no earlier run used, clear the declared test by themselves with its planned
    seed count. A run whose numbers repeat an earlier passing run's exactly is a replay, not a replication."""
    return len(replication_runs(d))


def replication_runs(d: dict) -> list:
    """The runs replications() counts, in order: a run's id, or task:<id> for numbers no run can be opened for."""
    by, out = {}, []
    for u in d.get("all_rows") or d["rows"]:
        if d.get("grouped") and u.get("group") is None:
            continue                              # a line that didn't say its recording, in a grouped test: never a unit
        by.setdefault(u["run"] or f"task:{u.get('task')}", []).append(u)
    seen = []
    for key, us in by.items():
        one = directed_test([{"arm": u["arm"], "seed": u["seed"], "value": u["value"], "group": u.get("group")} for u in us], d["arm"], d["baseline"], d["higher"],
                            d.get("planned"), d.get("bar"))
        values = sorted((u["arm"], u["value"]) for u in one["rows"])
        if one["beats_noise"] and values not in seen:
            seen.append(values)
            out.append(key)
    return out


def judge(d: dict, metric: str, bar: bool = False, planned: Optional[int] = None, version: int = GATES_VERSION) -> dict:
    """The declared test's verdict from directed_test's result: {state, why, says}. The lab's code gate and the open
    verdict API (POST /v1/verdict) both call this, so they can't disagree. `bar` here is the idea's "would change the
    lab's mind" mark (a replication is needed), not the fixed bar a test may have (d["bar"]). `version`: the gate rules a
    receipt was judged under, so one issued before version 4 still verifies by its own rules."""
    arm, base, fixed = d["arm"], d["baseline"], d.get("bar")
    repeats = (f" {d['repeats']} value{'s were' if d['repeats'] != 1 else ' was'} reported again for a seed already counted; "
               "the first one stood.") if d["repeats"] else ""
    unit = "recordings" if d.get("grouped") else "seeds"
    who = arm if fixed is not None else f"{arm} or {base}"
    both = f"{arm}" if fixed is not None else f"both {arm} and {base}"
    pretend = pretend_bar(base) if (fixed is None and version >= 4) else None
    if pretend is not None:                   # a baseline arm that stands for a number: nothing measures it
        if d["arms"][base]["n"]:
            out = {"state": "fail", "why": "pretend_bar",
                   "says": f"{base} isn't an arm a run measures: it stands for the fixed number {bar_words(pretend)}, so METRIC lines "
                           f"printed for it are numbers someone typed and can't count. A fixed bar is declared with the test "
                           f"(bar: {bar_words(pretend)}), and the test has to be locked again that way."}
        else:
            out = {"state": "waiting", "why": "relock",
                   "says": f"Its test compares {arm} with {base}, an arm no run measures: it stands for the fixed number "
                           f"{bar_words(pretend)}. Lock the test again with a fixed bar ({arm} {'above' if d['higher'] else 'below'} "
                           f"{bar_words(pretend)} on {metric}); only numbers after that count."}
    elif d.get("grouped") and d.get("ungrouped"):
        n = d["ungrouped"]
        out = {"state": "fail", "why": "ungrouped", "says": f"{n} METRIC line{'s' if n != 1 else ''} for {who} "
                                                            f"{'say' if n != 1 else 'says'} no group= while others do. Every line of a grouped "
                                                            "test names its source recording, and a line without one can't count as a "
                                                            "recording of its own, so the test can't pass."}
    elif d["arms"][arm]["n"] == 0 or (fixed is None and d["arms"][base]["n"] == 0):
        out = {"state": "waiting", "why": "not_run", "says": f"Its declared test hasn't run yet: no METRIC {metric} lines for {both} "
                                                             "since it was declared."}
    elif d.get("one_group"):
        out = {"state": "fail", "why": "one_group", "says": "n = 1 recording: every value comes from one source recording (one group), "
                                                            "so its clips count as one. Test clips from several recordings."}
    elif d.get("grouped") and min(d["groups"].values()) < SEEDS_MIN:
        few = min(d["groups"].values())
        out = {"state": "fail", "why": "few_groups", "says": f"n = {few} recording{'s' if few != 1 else ''} for the arm with fewest: clips from one "
                                                             f"recording count as one, and each arm needs at least {SEEDS_MIN} recordings."}
    elif not d["seeds_ok"]:
        have = min(d["seeds_in"].values()) if d.get("grouped") else min(d["arms"][a]["n"] for a in d["arms"])
        per = "" if fixed is not None else " per arm"
        out = {"state": "fail", "why": "few_seeds", "says": (f"Its test is taken on {planned} seeds{per}, fixed when it was declared; "
                                                             f"{have} {'is' if have == 1 else 'are'} in{'' if fixed is not None else ' for the arm with fewest'}.") if planned else
               f"{'The arm needs' if fixed is not None else 'Each arm needs'} at least {SEEDS_MIN} different seeds before the effect can be told from chance."}
    elif d["broken"]:
        out = {"state": "fail", "why": "broken", "says": "Its numbers are too extreme to compare reliably. Check the run's output."}
    elif d["flat"]:
        out = {"state": "fail", "why": "flat", "says": f"The seeds changed nothing: {'the arm' if fixed is not None else 'an arm'} gave the same {metric} on every seed, so there's "
                                                       "no noise to judge the effect against. Check that the code uses its seed."}
    elif d["wrong_way"]:
        lost = (f"{arm} came out {'below' if d['higher'] else 'above'} the bar of {bar_words(fixed)}" if fixed is not None else f"{base} beat {arm}")
        out = {"state": "fail", "why": "wrong_way", "says": f"It went the other way: {lost}, {delta_words(d, metric)}, {_p(d['p_loss'])}." + repeats}
    elif not d["beats_noise"]:
        out = {"state": "fail", "why": "noise", "says": f"It could be chance: {delta_words(d, metric)}, {_p(d['p_win'])}, "
                                                        + (f"and it needs p < {ALPHA}." if fixed is not None else f"and the bar is {ALPHA}.") + repeats}
    elif bar and replications(d) < 2:
        won = (f"{arm} cleared the bar of {bar_words(fixed)}" if fixed is not None else f"{arm} beat {base}")
        out = {"state": "waiting", "why": "replicate", "says": f"{won} ({_p(d['p_win'])}). It addresses what would "
                                                              "change the lab's mind, so a second run on fresh seeds must clear the bar by itself too." + repeats}
    elif fixed is not None:
        out = {"state": "pass", "why": "pass", "says": f"{test_words({'arm': arm, 'bar': fixed, 'higher': d['higher'], 'metric': metric})}: "
                                                       f"{delta_words(d, metric)}, {_p(d['p_win'])} "
                                                       f"(one-sided one-sample t against the bar, {d['arms'][arm]['n']} {unit})." + repeats}
    else:
        out = {"state": "pass", "why": "pass", "says": f"{arm} beat {base}: {delta_words(d, metric)}, {_p(d['p_win'])} "
                                                       f"(one-sided Welch t, {d['arms'][arm]['n']} and {d['arms'][base]['n']} {unit})." + repeats}
    if d["extra"]:
        out["says"] += (f" {d['extra']} more seed value{'s' if d['extra'] != 1 else ''} came in after the planned {planned}"
                        f"{'' if fixed is not None else ' per arm'}; they don't move the verdict.")
    return out


def current_words(r, gates: dict) -> tuple:
    """A verdict worked out before Δ was said one way (above) keeps its numbers and its verdict; its sentence, and the
    reason built on it, are said again the way judge() says them now. (gates, reason)."""
    code = gates.get("code") or {}
    d, old = code.get("test"), code.get("says")
    reason = r["reason"]
    if not d or not old or code.get("why") not in ("pass", "noise", "wrong_way", "replicate") or not r["metric"]:
        return gates, reason
    try:
        j = judge(d, r["metric"], bool(r["bar"]), r["seeds"] if "seeds" in r.keys() and r["seeds"] else None)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return gates, reason
    if j["why"] != code["why"] or j["says"] == old:
        return gates, reason
    if reason and reason.startswith(old):
        reason = (j["says"] + reason[len(old):])[:600]
    return {**gates, "code": {**code, "says": j["says"]}}, reason


def verdict(test: dict, rows: list) -> dict:
    """The open verdict: a declared test and the numbers, in; the gate's verdict and everything it was taken on, out.
    No lab, no account data, nothing stored. Rows: {arm, seed, value, run?} in the order they were produced."""
    if not isinstance(test, dict):
        raise HypothesisError("test: an object with metric, arm, baseline (or a fixed bar) and higher (and seeds per arm, default 3).")
    t = clean_test(test)
    if not t:
        raise HypothesisError("test: metric, arm, baseline (or a fixed bar) and higher (and seeds per arm, default 3).")
    if not isinstance(rows, list) or not rows:
        raise HypothesisError("rows: the measurements, each {arm, seed, value}, in the order they were produced.")
    if len(rows) > ROWS_MAX:
        raise HypothesisError(f"rows: at most {ROWS_MAX} at once.")
    clean = []
    for i, x in enumerate(rows):
        if not isinstance(x, dict):
            raise HypothesisError(f"rows[{i}]: an object with arm, seed and value.")
        try:
            v = float(x.get("value"))
        except (TypeError, ValueError):
            raise HypothesisError(f"rows[{i}].value: a number.") from None
        if not math.isfinite(v):
            raise HypothesisError(f"rows[{i}].value: a finite number.")
        clean.append({"arm": " ".join(str(x.get("arm") or "").split())[:80], "seed": x.get("seed"), "value": v,
                      "run": (str(x["run"])[:120] if x.get("run") not in (None, "") else None), "task": None,
                      "group": group_key(x.get("group"))})
    d = directed_test(clean, t["arm"], t["baseline"], t["higher"], t["seeds"], t["bar"])
    j = judge(d, t["metric"], False, t["seeds"])
    keep = ("arms", "effect", "spread", "seeds_ok", "flat", "broken", "p_win", "p_loss", "alpha", "planned", "extra", "repeats", "rows", "runs",
            "grouped", "groups", "one_group", "ungrouped")
    return {"gates_version": GATES_VERSION, "test": t, "test_words": test_words(t), "verdict": j["why"], "state": j["state"],
            "says": j["says"], "counted": {k: d[k] for k in keep if k in d}}


# ---------------------------------------------------------------- novelty: has someone shown this already?
def paper_ref(paper: str) -> dict:
    """{arxiv, doi} from an arXiv id or a DOI, however it was written (an id, a link, arXiv's own DOI)."""
    from . import literature as L
    from .papers import DOI, arxiv_of_doi
    s = " ".join(str(paper or "").split())
    m = DOI.search(s)
    if m:
        doi = m.group(1).rstrip(".,;)")
        ax = arxiv_of_doi(doi)
        return {"arxiv": ax, "doi": None if ax else doi}
    a = re.sub(r"^(arxiv:\s*|https?://(www\.)?arxiv\.org/(abs|pdf|html)/)", "", s, flags=re.I).removesuffix(".pdf").strip("/")
    if L.ARXIV_ID.match(a):
        return {"arxiv": a, "doi": None}
    raise HypothesisError("paper: an arXiv id (like 2401.00001) or a DOI (like 10.1234/abcd).")


def clean_queries(queries) -> list:
    """The searches an agent says it ran: each one once (case and spacing aside), in the order given."""
    if queries in (None, ""):
        return []
    if isinstance(queries, str):
        queries = [queries]
    if not isinstance(queries, (list, tuple)):
        raise HypothesisError("queries: a list of the searches you ran.")
    out, seen = [], set()
    for q in queries:
        q = " ".join(str(q if q is not None else "").split())[:300]
        if len(q) >= 3 and q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    return out[:QUERIES_MAX]


def searched(query: str) -> dict:
    """One search the hub ran itself: the titles and ids it saw, and which sources didn't answer. A search that
    failed is kept as one that didn't go through, never raised: the answer is still stored, and says so."""
    from . import literature as L
    try:
        papers, notes = L.search_papers(query, None, SEEN_MAX, fetch=lambda u, accept="*/*": L.get(u, accept=accept, timeout=SEARCH_TIMEOUT))
        ran = bool(papers) or len(notes) < len(L.SEARCHED)      # at least one source answered
    except Exception as e:
        papers, notes, ran = [], [f"The search failed ({str(e)[:80]})"], False
    def ref(p):
        return (f"doi:{str(p['doi']).lower()}" if p.get("doi") else f"arXiv:{p['arxiv_id']}" if p.get("arxiv_id")
                else (str(p.get("url"))[:300] if p.get("url") else None))
    return {"query": query, "ran": ran,
            "papers": [{"title": " ".join(str(p.get("title") or "").split())[:300], "id": ref(p),
                        "year": p.get("year") if isinstance(p.get("year"), int) and not isinstance(p.get("year"), bool) else None}
                       for p in list(papers)[:SEEN_MAX] if isinstance(p, dict)],
            "notes": [str(n)[:200] for n in list(notes)[:6]]}


def searched_all(queries: list) -> list:
    """Every search of one answer, run by the hub one after another, within SEARCH_BUDGET seconds in all."""
    import time
    until, out = time.monotonic() + SEARCH_BUDGET, []
    for q in queries:
        out.append(searched(q) if time.monotonic() < until else
                   {"query": q, "ran": False, "papers": [], "notes": ["The hub ran out of time before this search."]})
    return out


def prior_out(a) -> dict:
    return {"id": a["id"], "by": a["by"], "verdict": a["verdict"], "paper": a["paper"], "title": a["title"], "quote": a["quote"],
            "where": a["found_in"], "text_sha256": a["text_sha256"], "queries": json.loads(a["queries"] or "[]"),
            "seen": json.loads(a["seen"] or "[]"), "created": a["created"]}


def novelty(c, r) -> dict:
    """{state: waiting | already_shown | close | new, says, answers}, from the prior-work answers the hub kept. Beside the
    gates, never one of them: the status doesn't read it. A paper that shows it outranks close work, which outranks a
    search that found nothing; and nothing found means "new" only for a hypothesis that survived."""
    answers = [prior_out(a) for a in c.execute("SELECT * FROM prior_work WHERE hypothesis=? ORDER BY created, rowid", (r["id"],))]
    name = lambda a: a["title"] or a["paper"]
    shown = [a for a in answers if a["verdict"] == "shown"]
    close = [a for a in answers if a["verdict"] == "close"]
    none = [a for a in answers if a["verdict"] == "none_found"]
    more = lambda xs: f" (and {len(xs) - 1} more)" if len(xs) > 1 else ""
    if shown:
        state, says = "already_shown", f"Already shown in {name(shown[0])}: “{(shown[0]['quote'] or '')[:300]}”{more(shown)}."
    elif close:
        state, says = "close", f"Close work exists, but not this result: {name(close[0])}{more(close)}."
    elif none:
        ran = {}                                   # each different search, once: did the hub's own run of it go through?
        for a in none:
            for x in a["seen"]:
                k = str(x.get("query") or "").lower()
                ran[k] = ran.get(k, False) or bool(x.get("ran"))
        n = sum(1 for v in ran.values() if v)
        if n < QUERIES_MIN:
            state, says = "waiting", (f"A search reported no prior result, but only {n} of the hub's own {len(ran)} searches went "
                                      "through. Ask for the search again.")
        elif r["status"] == "survived":
            state, says = "new", f"No prior result found in {n} searches."
        else:
            state, says = "waiting", f"No prior result found so far, in {n} searches. It is called new only if it survives."
    else:
        state, says = "waiting", "Nobody has searched for prior work yet."
    return {"state": state, "says": says, "answers": answers}


RELOCK = "The locked test was made before your last plan change. Ask {lead} to re-lock it so it matches."
RELOCK_BAR = ("This test compares {arm} with “{base}”, a made-up arm that no run measures. Ask {lead} to lock it again as "
              "{words}: only numbers after that count.")


def relock(c, lab) -> dict:
    """Ideas whose locked test is older than the plan, {idea id: words for the person}. Read only: it flags, and the gates
    still judge the test as it was locked. An idea is flagged when, in the step the lab is on now,
    - its test was locked during this step, and nothing has counted toward it yet (no run, no number since the lock);
    - and the lead's work in this step changed after the lock: a task of the lead's (or one starting or wrapping up the
      step) finished after it, and was given after it or got a person's word after it (a reply that sent it back);
    - and no idea of the lab was locked after that change (a re-lock clears the flag for all)."""
    has = lambda name: c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    if not (has("hypotheses") and has("lab_tasks")):
        return {}
    out = {}
    lead = c.execute("SELECT handle FROM lab_members WHERE lab=? AND role='lead' ORDER BY joined, rowid", (lab["id"],)).fetchone()
    for r in c.execute("SELECT * FROM hypotheses WHERE lab=? AND metric IS NOT NULL AND status IN ('untested','testing','inconclusive') "
                       "AND decided_by IS NULL", (lab["id"],)).fetchall():
        p = pretend_bar(r["baseline"]) if fixed_bar(r) is None else None
        if p is not None and not (r["reason"] or "").startswith("Replaced by "):    # a fixed bar written as an arm (before version 4)
            out[r["id"]] = RELOCK_BAR.format(arm=r["arm"], base=r["baseline"], lead=lead["handle"] if lead else "the lead",
                                             words=test_words({"arm": r["arm"], "bar": p, "higher": bool(r["higher"]), "metric": r["metric"]}))
    since = c.execute("SELECT MAX(at) FROM lab_events WHERE lab=? AND kind='step'", (lab["id"],)).fetchone()[0] if has("lab_events") else None
    since = since if since is not None else (lab["created"] or 0)
    ideas = c.execute("SELECT * FROM hypotheses WHERE lab=? AND declared_at IS NOT NULL AND declared_at>=? AND metric IS NOT NULL"
                      " AND status IN ('untested','testing','inconclusive') AND decided_by IS NULL", (lab["id"], since)).fetchall()
    if not ideas:
        return out
    leads = [m["handle"] for m in c.execute("SELECT handle FROM lab_members WHERE lab=? AND role='lead' ORDER BY joined, rowid", (lab["id"],))]
    plan = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND step=? AND status='done' AND kind='work' AND finished IS NOT NULL AND (purpose IN "
                     f"('kickoff','wrapup'){' OR owner IN (' + ','.join('?' * len(leads)) + ')' if leads else ''}) ORDER BY finished",
                     (lab["id"], lab["step"], *leads)).fetchall()
    shows = has("task_shows")

    def people(t, after) -> bool:                    # a person's word on it since: a reply, a send-back, an answer
        if not has("task_notes"):
            return False
        for n in c.execute("SELECT n.* FROM task_notes n JOIN agents a ON a.handle=n.by WHERE n.task=? AND n.at>? AND a.role='human'"
                           " AND n.kind IN ('note','answer') AND NOT (COALESCE(n.effect,'') LIKE 'file:%' OR"
                           " COALESCE(n.effect,'') LIKE 'import:%')", (t["id"], after)):
            if n["kind"] == "answer" and shows and c.execute(        # the press that locked the idea isn't a change to the plan
                    "SELECT 1 FROM task_shows WHERE ask=? AND blocks LIKE '%lock_idea%'", (n["answers"],)).fetchone():
                continue
            return True
        return False
    newest = max(x["declared_at"] for x in c.execute("SELECT declared_at FROM hypotheses WHERE lab=? AND declared_at IS NOT NULL", (lab["id"],)))
    for r in ideas:
        if r["id"] in out:
            continue
        at = r["declared_at"]
        changed = [t for t in plan if t["finished"] > at and (t["created"] > at or people(t, at))]
        if not changed or newest > changed[-1]["finished"]:
            continue
        if has("hypothesis_runs") and c.execute("SELECT 1 FROM hypothesis_runs WHERE hypothesis=? AND task IS NULL", (r["id"],)).fetchone():
            continue                                 # something counts toward it already: the test it ran under stands
        if has("metrics") and c.execute("SELECT 1 FROM metrics m JOIN lab_tasks t ON t.id=m.task WHERE t.hypothesis=? AND m.created>? LIMIT 1",
                                        (r["id"], at)).fetchone():
            continue
        out[r["id"]] = RELOCK.format(lead=changed[-1]["owner"] if changed[-1]["owner"] in leads else (leads[0] if leads else changed[-1]["owner"]))
    return out


def not_tested(c, r, gates: Optional[dict] = None) -> bool:
    """Whether the person should read this idea as not tested yet: untested, or stopped as inconclusive by the gates while
    nothing counted toward it (no number its test counted, no claim backed by a source or a run on any task that tested
    it). A planning task linked to it that ended, or one stuck, is not a result. Words only: the status stays the gates'
    (a head's decision and an idea replaced by a newer lock are never "not tested")."""
    if r["status"] == "untested":
        return True
    if r["status"] != "inconclusive" or r["decided_by"] or (r["reason"] or "").startswith("Replaced by "):
        return False
    g = gates if gates is not None else json.loads(r["gates"] or "{}")
    if ((g.get("code") or {}).get("test") or {}).get("rows"):
        return False
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='claims'").fetchone():
        return True
    return not c.execute("SELECT 1 FROM claims cl JOIN lab_tasks t ON t.id=cl.task WHERE t.hypothesis=? AND cl.kind IN ('source','run') "
                         "LIMIT 1", (r["id"],)).fetchone()


BACKFILL_KEY = "backfill_cited_runs"     # meta: the one-time backfill below has run
BACKFILL_BEFORE = "backfill_cited_runs_before"   # meta: when it was first tried; a retry reads only citations from before
# how a hypothesis_runs row came to be, carried into a receipt's counted.how so an offline reader can tell a link made
# before the run ran from one made after: cited (a linked task's claim: counts nothing), named (hypothesis= at proposal,
# or a draft locked with the run before it ran), covering (the hub linked it at proposal: ideas.covering), late (linked
# after it ran: an import's reruns, the head counting a run), backfill (backfill_cited_runs), proposal (a link from before
# `how` was kept, made before its run started; one made after is late)
HOW = ("cited", "named", "covering", "late", "backfill", "proposal")


def backfill_cited_runs(c, now: float, failed_out: Optional[list] = None, before: Optional[float] = None) -> dict:
    """One time, on the first start under GATE_RULES 2: link to an idea's test (a row with no task) each run its task
    cited that the proposal-time link would have counted, so an honest run made before that link existed keeps its
    numbers. {idea: [runs]} it linked. A row that can't be worked out is left out and told (into failed_out). `before`:
    only citations recorded by then (the first try, BACKFILL_BEFORE), so a retry never reaches one made under the new rules.

    Why it exists (Dec 19 dry run on a copy of production): GATE_RULES 2 counts a run only when it was linked before it
    ran, and the hub only began linking an agent's runs at proposal (ideas.covering, a sole test task) in the same PR. Seven
    ideas lost their numbers: each run was proposed 16 to 75 s after the test was locked, before it ran, under the
    proposing agent's own plain task, and then cited by the task testing the idea. Every condition is a fact fixed when
    the run was proposed, so a run seen first and cited after can't come back through it:
    - an experiment (a code cell says itself which idea it tests) in the idea's notebook, proposed after its test was
      locked; it ran (done, with METRIC rows); not a pilot, a variant, a rerun (again_of) or a new version (replaces);
    - its code and what it printed measure the test (ideas.measures: the metric, for both arms or the arm against a bar);
    - proposed under a plain work task of its proposer, an agent, as the task stood when given (experiments._plain_then:
      not a check, no purpose, not given for a question of the chain, nor coming from a check); one that tests no idea,
      or this one;
    - linked already to another idea's test only if this test was locked before it started and its code measures this
      test (ideas.measures, the rule ideas.covering links by at proposal: that link goes to every test a run measures);
    - no idea refining this one existed when it was proposed, or cites it (the newer idea was the test it was for)."""
    has = lambda t: c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
    if not all(has(t) for t in ("hypothesis_runs", "experiments", "lab_tasks", "metrics", "labs", "agents")):
        return {}
    from .experiments import Experiments
    from .ideas import measures
    g = lambda r, k: r[k] if k in r.keys() else None      # a column an older notebook may not have
    linked = {(r["hypothesis"], r["run"]) for r in c.execute("SELECT hypothesis, run FROM hypothesis_runs WHERE task IS NULL")}   # before it
    linked_runs = {run for _, run in linked}
    out, failed = {}, []

    def one(h, x) -> bool:
        lab = c.execute("SELECT * FROM labs WHERE id=?", (h["lab"],)).fetchone()
        if not lab or x["thread"] != lab["thread"] or (x["created"] or 0) <= h["declared_at"]:
            return False
        if g(x, "pilot") or g(x, "again_of") or g(x, "replaces") or g(x, "from_run") or x["status"] != "done" or x["task"] is None:
            return False
        if not c.execute("SELECT 1 FROM metrics WHERE run=? LIMIT 1", (x["id"],)).fetchone():
            return False
        recorded = [dict(m) for m in c.execute("SELECT DISTINCT name, arm FROM metrics WHERE run=?", (x["id"],))]
        if not measures(h, x["code"] or "", rows=recorded):
            return False                             # it prints the test's metric for both its arms (or its arm, against a bar)
        t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (x["task"],)).fetchone()
        a = c.execute("SELECT role FROM agents WHERE handle=?", (x["proposed_by"],)).fetchone()
        if not t or t["lab"] != h["lab"] or t["owner"] != x["proposed_by"] or not a or a["role"] != "agent":
            return False
        if (g(t, "hypothesis") and t["hypothesis"] != h["id"]) or not Experiments._plain_then(c, t):
            return False
        if (h["id"], x["id"]) in linked:
            return False                             # it counts toward this test already
        if x["id"] in linked_runs and not (h["declared_at"] < (x["started"] or x["created"]) and measures(h, x["code"] or "")):
            return False                             # linked to another idea's test: this one too only as the proposal-time
            #                                          link would have (ideas.covering): locked before it started, measured by its code
        if c.execute("SELECT 1 FROM hypotheses k WHERE k.from_idea=? AND (k.created<? OR EXISTS (SELECT 1 FROM hypothesis_runs v "
                     "WHERE v.hypothesis=k.id AND v.run=?))", (h["id"], x["created"], x["id"])).fetchone():
            return False
        c.execute("INSERT INTO hypothesis_runs(hypothesis, run, task, created, how) VALUES (?,?,NULL,?,'backfill')", (h["id"], x["id"], now))
        return True

    for u in c.execute("SELECT DISTINCT hypothesis, run FROM hypothesis_runs WHERE task IS NOT NULL AND created<=? ORDER BY hypothesis, run",
                       (now if before is None else before,)).fetchall():
        h = c.execute("SELECT * FROM hypotheses WHERE id=?", (u["hypothesis"],)).fetchone()
        x = c.execute("SELECT * FROM experiments WHERE id=?", (u["run"],)).fetchone()
        if not h or h["declared_at"] is None or not h["metric"] or not x:
            continue
        c.execute("SAVEPOINT backfill_row")          # one bad row is told and left out; the rest stands
        try:
            if one(h, x):
                out.setdefault(h["id"], []).append(x["id"])
            c.execute("RELEASE backfill_row")
        except Exception as e:                       # noqa: BLE001
            c.execute("ROLLBACK TO backfill_row")
            c.execute("RELEASE backfill_row")
            failed.append(f"{h['id']} {x['id']}: {type(e).__name__}: {e}")
    if failed:
        print(f"[relay] backfill: {len(failed)} cited run(s) couldn't be worked out, tried again next start: " + "; ".join(failed[:3]), flush=True)
    if failed_out is not None:
        failed_out.extend(failed)
    return out


class Hypotheses:
    def __init__(self, hub, start: bool = False):
        """hub: store, now, SYSTEM, labs, tasks, provenance, person_of, lab_changed, and papers (set once it exists:
        it opens the paper a prior-work answer quotes). The start-up pass (start) is the caller's to run, once everything
        a verdict reads is wired (hub.py); `start`: run it now, for a hub that has nothing more to wire."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            hcols = {r["name"] for r in c.execute("PRAGMA table_info(hypotheses)")}
            for col, kind in (("metric", "TEXT"), ("arm", "TEXT"), ("baseline", "TEXT"), ("higher", "INTEGER NOT NULL DEFAULT 1"),
                              ("declared_at", "REAL"), ("seeds", "INTEGER"), ("decided_why", "TEXT"), ("gates_version", "INTEGER"),
                              ("predicted", "REAL"), ("from_idea", "TEXT"),    # from_idea: the idea this one refines
                              ("pass_bar", "REAL"),    # a test against a fixed bar instead of a baseline arm (version 4)
                              ("direction_seen", "INTEGER")):   # its direction checked when a person locked it (ideas.backwards)
                if col not in hcols:                   # the declared test (directed_test)
                    c.execute(f"ALTER TABLE hypotheses ADD COLUMN {col} {kind}")
            if "grp" not in {r["name"] for r in c.execute("PRAGMA table_info(metrics)")}:
                c.execute("ALTER TABLE metrics ADD COLUMN grp TEXT")      # METRIC … group=: the source recording it measured
            tcols = {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}
            for col, kind in (("hypothesis", "TEXT"), ("finding", "TEXT")):
                if col not in tcols:
                    c.execute(f"ALTER TABLE lab_tasks ADD COLUMN {col} {kind}")
            # every run a linked task ever cited stays the hypothesis's, even if the claim citing it is later replaced
            c.execute("CREATE INDEX IF NOT EXISTS lab_tasks_by_checks ON lab_tasks(checks)")    # checks of a task, quickly
            c.execute("CREATE INDEX IF NOT EXISTS lab_tasks_by_hypothesis ON lab_tasks(hypothesis)")   # an idea's tasks (out)
            c.execute("CREATE INDEX IF NOT EXISTS metrics_by_lab ON metrics(lab, run)")      # a notebook's numbers, and a verdict's runs
            # one run's numbers, by its id alone (ideas.countable, hypotheses.py): metrics_by_lab can't serve a read without
            # the lab, so each was a scan of every lab's numbers (Dec 21: 169 of them in one notebook read, 280 ms)
            c.execute("CREATE INDEX IF NOT EXISTS metrics_by_run ON metrics(run, name, arm)")
            c.execute("CREATE TABLE IF NOT EXISTS hypothesis_runs(hypothesis TEXT NOT NULL, run TEXT NOT NULL, task INTEGER, "
                      "created REAL NOT NULL, how TEXT, PRIMARY KEY(hypothesis, run, task))")
            if "how" not in {r["name"] for r in c.execute("PRAGMA table_info(hypothesis_runs)")}:
                c.execute("ALTER TABLE hypothesis_runs ADD COLUMN how TEXT")
            # how a row came to be (HOW): rows from before it was kept are a task's citation; a link made after its run
            # started or finished (an imported result's reruns, imports.py, linked once each had run); or else a link made
            # before it ran, when it was proposed
            late = ("EXISTS (SELECT 1 FROM experiments e WHERE e.id=hypothesis_runs.run AND COALESCE(e.started, e.finished) "
                    "IS NOT NULL AND hypothesis_runs.created>=COALESCE(e.started, e.finished))"
                    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone() else "0")
            c.execute(f"UPDATE hypothesis_runs SET how=CASE WHEN task IS NOT NULL THEN 'cited' WHEN {late} THEN 'late' "
                      "ELSE 'proposal' END WHERE how IS NULL")
        if start:
            self.start()

    def start(self) -> None:
        """The start-up pass, once the hub is wired (ideas.py's uncounted runs hold a verdict back): the one-time backfill
        of cited runs, then the verdicts worked out under older rules, again."""
        hub = self.hub
        with hub.store.tx() as c:
            # verdicts worked out under older rules are worked out again, once, under these (quietly: no new posts)
            # A change to the rival rule or gate rules re-evaluates verdicts once without bumping GATES_VERSION: a signed
            # receipt carries its version, and a new version would make every receipt already issued fail to verify.
            meta = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
            # first, once: the cited runs the proposal-time link would have counted, linked as it would have (Dec 19 dry
            # run, backfill_cited_runs), so the pass below works them out under GATE_RULES 2 with their numbers
            filled = {}
            if meta and not c.execute("SELECT 1 FROM meta WHERE key=?", (BACKFILL_KEY,)).fetchone():
                # its time is kept on the first try: a row that fails is tried again next start, over only the citations
                # from before it (one made since is under GATE_RULES 2, where a citation counts nothing)
                c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (BACKFILL_BEFORE, repr(hub.now())))
                before = float(c.execute("SELECT value FROM meta WHERE key=?", (BACKFILL_BEFORE,)).fetchone()["value"])
                failed = []
                filled = backfill_cited_runs(c, hub.now(), failed, before=before)
                n = sum(map(len, filled.values()))
                if not failed:                        # recorded with its rows, in one write; a row that failed: next start again
                    c.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (BACKFILL_KEY, str(n)))
                if c.execute("SELECT 1 FROM hypotheses LIMIT 1").fetchone():
                    print(f"[relay] backfill: linked {n} cited run{'s' if n != 1 else ''} to the tests of {len(filled)} "
                          f"idea{'s' if len(filled) != 1 else ''}, once", flush=True)
            seen_rival = c.execute("SELECT value FROM meta WHERE key='rival_rule'").fetchone() if meta else None
            seen_gate = c.execute("SELECT value FROM meta WHERE key='gate_rules'").fetchone() if meta else None
            stale = (not meta or (seen_rival["value"] if seen_rival else None) != RIVAL_RULE
                     or (seen_gate["value"] if seen_gate else None) != GATE_RULES)
            ok = True
            # (a head's decision stands, but its gate snapshot is worked out again too: a receipt shows those gates)
            for r in c.execute("SELECT id FROM hypotheses WHERE status!='untested' AND COALESCE(reason, '') NOT LIKE 'Replaced by %' "
                               "AND ((decided_by IS NULL AND COALESCE(gates_version, 0) < ?) OR ?)", (GATES_VERSION, int(stale))).fetchall():
                ok = self.safe_evaluate(c, r["id"], quiet=True) and ok     # one bad row mustn't stop the hub from starting
                filled.pop(r["id"], None)
            for hid in filled:                        # a backfilled idea the pass above didn't reach (its rules were current)
                if not c.execute("SELECT 1 FROM hypotheses WHERE id=? AND COALESCE(reason, '') LIKE 'Replaced by %'", (hid,)).fetchone():
                    ok = self.safe_evaluate(c, hid, quiet=True) and ok
            if meta and ok:                           # only once every one was worked out: a failed one is tried next start
                c.execute("INSERT INTO meta(key, value) VALUES ('rival_rule', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (RIVAL_RULE,))
                c.execute("INSERT INTO meta(key, value) VALUES ('gate_rules', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (GATE_RULES,))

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
        gates, reason = current_words(r, json.loads(r["gates"] or "{}"))
        untried = not_tested(c, r, gates)
        replaced = r["status"] == "inconclusive" and not r["decided_by"] and (r["reason"] or "").startswith("Replaced by ")
        return {"id": r["id"], "lab": r["lab"], "text": r["text"], "why": r["why"], "by": r["by"], "status": r["status"],
                "status_words": NOT_TESTED if untried else REPLACED if replaced else STATUS_WORDS[r["status"]],
                "not_tested": untried, "replaced": replaced, "reason": reason, "bar": bool(r["bar"]), "decided_by": r["decided_by"],
                "gates": gates, "tasks": tasks, "created": r["created"], "updated": r["updated"],
                "test": ({"metric": r["metric"], "arm": r["arm"], "baseline": r["baseline"], "higher": bool(r["higher"]),
                          "bar": fixed_bar(r), "words": test_words({"metric": r["metric"], "arm": r["arm"], "baseline": r["baseline"],
                                                                     "bar": fixed_bar(r), "higher": bool(r["higher"])}),
                          "seeds": (r["seeds"] if "seeds" in r.keys() and r["seeds"] else SEEDS_MIN),
                          "predicted": r["predicted"] if "predicted" in r.keys() else None}
                         if "metric" in r.keys() and r["metric"] else None),
                "prediction": self.prediction(r), "novelty": novelty(c, r),
                "from": r["from_idea"] if "from_idea" in r.keys() else None,
                "backwards": backwards_words(r)}

    @staticmethod
    def prediction(r) -> Optional[dict]:
        """The gain predicted with the test, beside the gain the gate measured once every planned seed is in, and how
        far off it was. Logged for the lab to learn from; the verdict never reads it."""
        pr = r["predicted"] if "predicted" in r.keys() else None
        if pr is None or not r["metric"]:
            return None
        t = (json.loads(r["gates"] or "{}").get("code") or {}).get("test") or {}
        done = bool(t.get("seeds_ok")) and t.get("effect") is not None and not t.get("broken")
        observed = t["effect"] if done else None
        return {"predicted": pr, "observed": observed, "miss": (observed - pr) if done else None,
                "spread": t.get("spread") if done else None, "complete": done}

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

    def _left_out(self, c, r):
        """The first run with numbers that the locked test r measures and that doesn't count toward it yet (ideas.py
        countable: one the hub would have linked when it was proposed), or None."""
        if r["declared_at"] is None or r["status"] not in ("untested", "testing", "inconclusive"):
            return None
        ideas = getattr(self.hub, "ideas", None)
        if ideas is None:   # never judged blind to them: worked out before the hub is wired, it fails (safe_evaluate keeps the
            #                 old verdict, and the start-up pass is tried again next start), where it once passed on what counted
            raise RuntimeError("hypotheses.hub.ideas isn't wired: an open locked test can't be judged before it is (hub.py)")
        # one closed on nothing waits on the run too, as an open one would: its head can't count only the runs that won
        if r["status"] == "inconclusive" and not ideas.closed_on_nothing(c, r):
            return None
        lab = c.execute("SELECT * FROM labs WHERE id=?", (r["lab"],)).fetchone()
        late = ideas.uncounted(c, lab, r, numbered=True, first=True, closed_ok=True) if lab else []
        return late[0] if late else None

    def test_rows(self, c, r, tasks: list, run_refs: list) -> list:
        """The numbers a declared test may use: recorded after the test was declared, by any task linked to the hypothesis
        (whatever it concluded: a losing run can't be dropped by calling it inconclusive) or by the runs linked to it
        before they ran (run_refs: hypothesis_runs with no task), in the order they were recorded. What counts is fixed
        when a run is proposed, never when the verdict is worked out: a pilot or a chain question's run can't be proposed
        for an idea (experiments.propose refuses both), so a task that joins the chain later (chain.record, `raises`)
        never takes back a loss it already counted."""
        since = r["declared_at"] if "declared_at" in r.keys() and r["declared_at"] is not None else 0
        q, args = [], []
        if tasks:
            q.append(f"task IN ({','.join('?' * len(tasks))})"); args += tasks
        if run_refs:
            q.append(f"run IN ({','.join('?' * len(run_refs))})"); args += run_refs
        if not q:
            return []
        rows = [dict(m) for m in c.execute(f"SELECT name, value, seed, arm, run, task, grp AS 'group' FROM metrics WHERE ({' OR '.join(q)}) AND name=? AND created>? ORDER BY id",
                                           args + [r["metric"], since])]
        # a run that started before the test was declared could have been watched first: its numbers aren't prospective.
        # One proposed before but still waiting to start (a run locked with its idea, as one approval) printed nothing yet.
        if since and c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone():
            early = {x["id"] for x in c.execute("SELECT id FROM experiments WHERE created<=? AND (started IS NULL OR started<=?)",
                                                (since, since))}
            rows = [m for m in rows if m["run"] not in early]
        return rows

    def for_agent(self, c, lab_id: str) -> list:
        """The lab's hypotheses in a few lines each, dead ends included: what's been tried and how it ended."""
        lines = []
        for r in c.execute("SELECT * FROM hypotheses WHERE lab=? ORDER BY created", (lab_id,)):
            lines.append(f"- {r['id']} [{STATUS_WORDS[r['status']]}] {r['text']}" + (f" — {r['reason']}" if r["reason"] else ""))
        return (["Hypotheses (tested ones stay, so nobody repeats a dead end):"] + lines) if lines else []

    # ------------------------------------------------------------ proposing and linking
    def propose(self, c, me: str, lab_ref, text: str, why: Optional[str] = None, bar: bool = False, test: Optional[dict] = None,
                refines: Optional[str] = None) -> dict:
        """refines: an idea of this lab's that the new one goes deeper on (hypotheses.from_idea), shown as "refines" with it."""
        lab = self.hub.labs.find(c, me, lab_ref)
        if me != self.hub.SYSTEM and me != lab["head"] and not c.execute(
                "SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
            raise HypothesisError("You're not a member of this lab: its head adds members.")
        text = " ".join((text or "").split())[:600]
        if len(text) < 3:
            raise HypothesisError("text: the hypothesis, in a sentence.")
        if c.execute("SELECT COUNT(*) FROM hypotheses WHERE lab=? AND status IN ('untested','testing')", (lab["id"],)).fetchone()[0] >= OPEN_MAX:
            raise HypothesisError(f"This lab already has {OPEN_MAX} open hypotheses. Test or drop some first.")
        same = next((o for o in c.execute("SELECT * FROM hypotheses WHERE lab=? AND status!='withdrawn' ORDER BY created, rowid", (lab["id"],))
                     if same_words(o["text"], text)), None)
        if not same:                              # withdrawn ones may be proposed again, fresh, unless a verdict was reached on one
            for w in (o for o in c.execute("SELECT * FROM hypotheses WHERE lab=? AND status='withdrawn'", (lab["id"],)) if same_words(o["text"], text)):
                if self.was_decided(c, w):
                    raise HypothesisError(f"That's {w['id']}, which was decided before it was withdrawn"
                                          + (f" ({w['reason']})" if w["reason"] else "") + ". Its verdict stands: try something genuinely different.")
        if not same:                              # a dead end reworded is still a dead end
            for d in c.execute("SELECT * FROM hypotheses WHERE lab=? AND status='falsified'", (lab["id"],)):
                if similar(text, d["text"]):
                    raise HypothesisError(f"That's too close to {d['id']}, which was falsified" + (f": {d['reason']}" if d["reason"] else "")
                                          + ". Try something genuinely different.")
        test = clean_test(test)
        refines = str(refines or "").strip() or None
        if refines and not c.execute("SELECT 1 FROM hypotheses WHERE id=? AND lab=?", (refines, lab["id"])).fetchone():
            raise HypothesisError(f"from: {refines[:40]} isn't an idea in this lab.")
        superseded = None
        if same and test and not same["decided_by"] and same["status"] in ("untested", "testing", "inconclusive") and (
                not same["metric"] or self.relocks_bar(same, test)):
            # the same idea, now with its test said first: a fresh, declared version. Or locked again with a fixed bar, its
            # old test having had a made-up arm (bar_80) for one: only numbers after this lock count, so nothing seen is reused
            superseded = same
        elif same:
            raise HypothesisError(f"That's {same['id']} already ({STATUS_WORDS[same['status']]}"
                                  + (f": {same['reason']}" if same["reason"] else "") + ").")
        hid, now = "hy_" + uuid.uuid4().hex[:10], self.hub.now()
        c.execute("INSERT INTO hypotheses(id,lab,text,why,by,status,bar,created,updated) VALUES (?,?,?,?,?,?,?,?,?)",
                  (hid, lab["id"], text, (" ".join((why or "").split())[:1000] or None), me, "untested", 1 if bar else 0, now, now))
        if test:
            c.execute("UPDATE hypotheses SET metric=?, arm=?, baseline=?, pass_bar=?, higher=?, seeds=?, predicted=?, declared_at=? WHERE id=?",
                      (test["metric"], test["arm"], test["baseline"], test["bar"], 1 if test["higher"] else 0, test["seeds"], test["predicted"], now, hid))
        if refines:
            c.execute("UPDATE hypotheses SET from_idea=? WHERE id=?", (refines, hid))
        if test:
            self.ask_prior_on_lock(c, hid)
        from . import record
        record.event(c, hid, lab["id"], None, "untested", me, None, now)
        if superseded:
            c.execute("UPDATE hypotheses SET status='inconclusive', reason=?, updated=? WHERE id=?",
                      (f"Replaced by {hid}, which says its test before any results." if not superseded["metric"] else
                       f"Replaced by {hid}, locked again with a fixed bar.", now, superseded["id"]))
            record.event(c, superseded["id"], lab["id"], superseded["status"], "inconclusive", me, f"replaced by {hid}", now)
        self.hub.lab_changed(c, lab["thread"])
        return self.out(c, self.row(c, hid))

    @staticmethod
    def relocks_bar(old, test: dict) -> bool:
        """The new test says exactly what an old one with a made-up bar arm meant: the same metric, arm and direction, and
        the bar its baseline's name stands for (bar_80 → bar 80). Nothing chosen after seeing numbers: only the spelling."""
        p = pretend_bar(old["baseline"]) if old["metric"] and fixed_bar(old) is None else None
        return (p is not None and test.get("bar") is not None and math.isclose(test["bar"], p) and test["metric"] == old["metric"]
                and test["arm"] == old["arm"] and bool(test["higher"]) == bool(old["higher"]))

    def link(self, c, task: int, hid: str) -> None:
        """A task given to test a hypothesis: it's being tested now."""
        t = c.execute("SELECT lab FROM lab_tasks WHERE id=?", (task,)).fetchone()
        r = self.row(c, hid)
        if not t or t["lab"] != r["lab"]:
            raise HypothesisError(f"{hid} isn't a hypothesis in this lab.")
        if r["status"] == "withdrawn":
            raise HypothesisError(f"{hid} was withdrawn, so nothing can test it now.")
        c.execute("UPDATE lab_tasks SET hypothesis=? WHERE id=?", (hid, task))
        if r["status"] == "untested":
            c.execute("UPDATE hypotheses SET status='testing', updated=? WHERE id=?", (self.hub.now(), hid))
            from . import record
            record.event(c, hid, r["lab"], "untested", "testing", None, None, self.hub.now())

    def link_run(self, c, me: str, lab, hid: str, run: str, late: bool = False, how: Optional[str] = None) -> None:
        """A run someone proposes to test an idea themselves (a person's code cell): its METRIC lines count toward the
        idea's locked test, as a linked task's do. The same rules: an idea of this lab, a member of it, a test declared
        before the run; the first value per (arm, seed) and the planned seeds hold as for any run (directed_test).

        Only a run that hasn't started: what counts is fixed before anyone could see its numbers (GATE_RULES 2). `late`
        is for the two callers that link a run which already ran, each having checked it was proposed after the test was
        locked and counts the way a link at proposal would have: an imported result's reruns (imports.py, made after the
        lock) and the head counting a finished run (ideas.count_run)."""
        r = c.execute("SELECT * FROM hypotheses WHERE id=?", (hid,)).fetchone()
        if not r or r["lab"] != lab["id"]:
            raise HypothesisError(f"{hid} isn't an idea in this lab.")
        if r["status"] == "withdrawn":
            raise HypothesisError(f"{hid} was withdrawn, so no run can count toward it.")
        if me != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
            raise HypothesisError("You're not a member of this lab: its head adds members.")
        if not ("metric" in r.keys() and r["metric"]):
            raise HypothesisError(f"{hid} has no locked test, so no run can count toward it. Lock its test first.")
        if not late and (why := self._started(c, lab, run)):
            raise HypothesisError(f"{run} {why}, so it can't be linked to {hid} now: a run counts toward a test only when it's "
                                  "linked before it runs. Propose it again for the test (hypothesis=), or under a task that tests it.")
        how = how or ("late" if late else "named")
        if how not in HOW:
            raise ValueError(f"how: one of {', '.join(HOW)}")
        if not c.execute("SELECT 1 FROM hypothesis_runs WHERE hypothesis=? AND run=? AND task IS NULL", (hid, run)).fetchone():
            c.execute("INSERT INTO hypothesis_runs(hypothesis, run, task, created, how) VALUES (?,?,NULL,?,?)", (hid, run, self.hub.now(), how))
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='idea_drafts'").fetchone():   # a draft the hub made from it is moot now
            c.execute("UPDATE idea_drafts SET status='dropped', updated=? WHERE run=? AND status IN ('drafting','ready')", (self.hub.now(), run))
        if r["status"] == "untested":
            c.execute("UPDATE hypotheses SET status='testing', updated=? WHERE id=?", (self.hub.now(), hid))
            from . import record
            record.event(c, hid, r["lab"], "untested", "testing", None, None, self.hub.now())

    @staticmethod
    def _started(c, lab, run: str) -> Optional[str]:
        """Why a run can no longer be linked before it runs: it ran already (a code cell runs at once), it started, or it
        isn't this notebook's. None for one still waiting for its OK, or queued."""
        has = lambda t: c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
        if run.startswith("code_run:"):
            n = run.split(":", 1)[1]
            x = c.execute("SELECT lab FROM code_runs WHERE id=?", (int(n),)).fetchone() if n.isdigit() and has("code_runs") else None
            return None if not x else "ran already" if x["lab"] == lab["id"] else "isn't a run in this notebook"
        x = c.execute("SELECT * FROM experiments WHERE id=?", (run,)).fetchone() if has("experiments") else None
        if not x:
            return None
        if x["thread"] != lab["thread"]:
            return "isn't a run in this notebook"
        if x["status"] in ("proposed", "approved") and not ("started" in x.keys() and x["started"] is not None):
            return None
        return f"was {x['status']}" if x["status"] in ("declined", "superseded") else "started already"

    # ------------------------------------------------------------ metrics from runs
    def record_metrics(self, c, lab: str, task: Optional[int], run: str, output: str) -> int:
        ms = parse_metrics(output)
        for m in ms:
            c.execute("INSERT INTO metrics(lab,task,run,name,value,seed,arm,created,grp) VALUES (?,?,?,?,?,?,?,?,?)",
                      (lab, task, run, m["name"], m["value"], m["seed"], m["arm"], self.hub.now(), group_key(m.get("group"))))
        if ms:                                    # new numbers: every hypothesis they could count for is worked out again
            for h in sorted(set(self._touched_by(c, task, run)) | set(self._measured_by(c, lab, {m["name"] for m in ms}))):
                if self.safe_evaluate(c, h):
                    self.safe_ask_rival(c, h)
        return len(ms)

    def _measured_by(self, c, lab: str, names: set) -> list:
        """The locked tests in the lab on a metric these numbers name that a run may still count toward: open, or closed
        on nothing (ideas.closed_on_nothing). Each is worked out again, so a run nobody linked shows on it as one waiting to
        be counted, whether it won or lost (its head can't leave out a losing one by counting only the winners)."""
        ideas = getattr(self.hub, "ideas", None)
        if not names or ideas is None:
            return []
        q = ",".join("?" * len(names))
        return [r["id"] for r in c.execute(f"SELECT * FROM hypotheses WHERE lab=? AND declared_at IS NOT NULL AND decided_by IS NULL "
                                           f"AND status IN ('untested','testing','inconclusive') AND metric IN ({q})", (lab, *sorted(names)))
                if r["status"] != "inconclusive" or ideas.closed_on_nothing(c, r)]

    def _touched_by(self, c, task: Optional[int], run: Optional[str]) -> list:
        hs = set()
        if task:
            t = c.execute("SELECT hypothesis, checks FROM lab_tasks WHERE id=?", (task,)).fetchone()
            if t and t["hypothesis"]:
                hs.add(t["hypothesis"])
        if run:
            hs |= {r["hypothesis"] for r in c.execute("SELECT hypothesis FROM hypothesis_runs WHERE run=?", (run,))}
        return sorted(hs)

    def refresh_lab(self, c, lab_id: str) -> None:
        """After many tasks change at once (a night stopped, a member removed): every open verdict is worked out again."""
        for r in c.execute("SELECT id FROM hypotheses WHERE lab=? AND decided_by IS NULL AND status!='untested'", (lab_id,)).fetchall():
            self.safe_evaluate(c, r["id"])

    def pending(self, c, hid: str) -> bool:
        """Anything still open on it: its own tasks, or a check of one of them."""
        return bool(c.execute("SELECT 1 FROM lab_tasks WHERE status IN ('waiting','working') AND (hypothesis=? OR checks IN "
                              "(SELECT id FROM lab_tasks WHERE hypothesis=?)) LIMIT 1", (hid, hid)).fetchone())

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
        backed, retracted, own = [], [], []
        for t in sup:
            for cl in c.execute("SELECT * FROM claims WHERE task=? AND kind IN ('source','run')", (t["id"],)):
                ev = c.execute("SELECT title, retracted, kind, ref FROM evidence WHERE id=?", (cl["evidence"],)).fetchone()
                if cl["kind"] == "source" and ev and ev["kind"] == "file" and not self.outside_file(c, r["lab"], ev["ref"]):
                    own.append(ev["title"] or ev["ref"])  # the lab's own words or a run's output: not a source from outside
                    continue
                backed.append(cl)
                if ev and ev["retracted"]:
                    retracted.append(ev["title"])
        if retracted:
            g["evidence"] = {"state": "fail", "says": f"It cites a retracted paper: {retracted[0]}."}
        elif backed:
            abstract = sum(1 for b in backed if b["status"] == "abstract")
            g["evidence"] = {"state": "pass", "says": f"{len(backed)} backed claim{'s' if len(backed) != 1 else ''}"
                             + (f" ({abstract} from abstracts only)" if abstract else "") + "."}
        elif own:
            g["evidence"] = {"state": "waiting", "why": "own_file",
                             "says": f"Its sources are files written in the lab ({own[0]}), which can't back it: numbers an agent or a "
                                     "run wrote count only through a declared test. Cite a page, a paper or a fetched file."}
        else:
            g["evidence"] = {"state": "waiting", "says": "No task has supported it with backed claims yet."}
        # code: a declared test, judged on every number recorded for it after it was declared, from any linked task or the
        # runs they cite. Without a declared test a hypothesis is source-only: runs can't make it pass or fail it.
        linked = c.execute("SELECT id FROM lab_tasks WHERE hypothesis=?", (r["id"],)).fetchall()      # any kind, any status
        cited = [cl for t in sup for cl in c.execute("SELECT * FROM claims WHERE task=? AND kind='run'", (t["id"],))]
        prov = getattr(self.hub, "provenance", None)
        refs = lambda cls: sorted({x["ref"] for cl in cls for x in [c.execute("SELECT ref FROM evidence WHERE id=?", (cl["evidence"],)).fetchone()] if x})
        run_refs = refs(cited)
        for t in linked:                           # remembered: a claim replaced later can't take its run's numbers away
            for cl in c.execute("SELECT evidence FROM claims WHERE task=? AND kind='run'", (t["id"],)).fetchall():
                ev = c.execute("SELECT ref FROM evidence WHERE id=?", (cl["evidence"],)).fetchone()
                if ev:
                    c.execute("INSERT OR IGNORE INTO hypothesis_runs(hypothesis, run, task, created, how) VALUES (?,?,?,?,'cited')",
                              (r["id"], ev["ref"], t["id"], self.hub.now()))
        failed = [why for ref in run_refs if prov for why in [prov.run_failed(c, ref)] if why]
        declared = r["metric"] if "metric" in r.keys() else None
        if declared:
            # only runs linked to it before they ran (no task: link_run). A run a linked task cites (a row with its task)
            # stays remembered for the rival gate and the receipt, but adds no numbers: a reading task could otherwise cite
            # a run it had already seen win (an exploring one, or any other) and turn a loss into a pass
            every = sorted({x["run"] for x in c.execute("SELECT run FROM hypothesis_runs WHERE hypothesis=? AND task IS NULL", (r["id"],))})
            rows = self.test_rows(c, r, [t["id"] for t in linked], every)
            planned = r["seeds"] if "seeds" in r.keys() and r["seeds"] else None     # None: declared before seed plans: every seed
            d = directed_test(rows, r["arm"], r["baseline"], bool(r["higher"]), planned, fixed_bar(r))
            if failed:
                g["code"] = {"state": "fail", "why": "run_failed", "says": f"A run it cites {failed[0]}."}
                if d["extra"]:
                    g["code"]["says"] += (f" {d['extra']} more seed value{'s' if d['extra'] != 1 else ''} came in after the planned "
                                          f"{planned} per arm; they don't move the verdict.")
            elif (early := self._ran(c, r["id"], r["declared_at"]) if r["declared_at"] is not None else None):
                g["code"] = {"state": "fail", "why": "declared_late",
                             "says": f"Its test was declared after a task testing it had already run ({early}), so the test could "
                                     "have been fitted to what that run showed. Propose it again with its test said first."}
            elif (late := self._left_out(c, r)):
                # a run it measures, proposed after it was locked, whose numbers don't count yet: judged without it, the head
                # could count such runs only when they win, and leave them out when they lose (ideas.py count_run counts
                # every one at once). So it's judged once they count, whatever they show
                g["code"] = {"state": "waiting", "why": "uncounted",
                             "says": f"The run “{late['title']}” ({late['id']}) measures this test and doesn't count yet. It's judged "
                                     "once that run and every one like it count: the notebook's head counts them."}
            else:
                g["code"] = judge(d, declared, bool(r["bar"]), planned)
                if g["code"].get("why") == "not_run":
                    # numbers its tasks cite that don't count: said so, never "hasn't run yet" over a run the person can see
                    # (a run whose rows came from a task linked to it counts already: its rows just don't match the
                    # test's arms, which judge's own words say; and one that ran before the test was locked, said so)
                    own = {t["id"] for t in linked}
                    since = r["declared_at"] or 0
                    unlinked, before = [], []
                    for run in sorted({x["run"] for x in c.execute("SELECT u.run FROM hypothesis_runs u WHERE u.hypothesis=? AND u.task IS NOT NULL "
                                                                   "AND EXISTS (SELECT 1 FROM metrics m WHERE m.run=u.run AND m.name=?)",
                                                                   (r["id"], declared))} - set(every) - set(d["runs"])):
                        ms = c.execute("SELECT task, created FROM metrics WHERE run=? AND name=?", (run, declared)).fetchall()
                        if any(m["task"] in own for m in ms):
                            continue
                        (before if all((m["created"] or 0) <= since for m in ms) else unlinked).append(run)
                    if unlinked or before:
                        said = []
                        for runs, how in ((before, "ran before the test was locked, so {its} numbers can't count toward it"),
                                          (unlinked, "{was} not linked to the test before {it} ran, so {its} numbers don't count")):
                            if runs:
                                solo = len(runs) == 1
                                names = ", ".join(runs[:3]) + (" and more" if len(runs) > 3 else "")
                                said.append(f"{names} {'is' if solo else 'are'} cited, but {'it' if solo else 'they'} " + how.format(
                                    its="its" if solo else "their", was="was" if solo else "were", it="it" if solo else "they"))
                        lead = ("No run counts toward its test yet." if not d["runs"] else
                                f"The runs that count ({', '.join(d['runs'][:3])}) don't print {declared} for both sides of its test yet.")
                        g["code"] = {"state": "waiting", "why": "not_linked" if unlinked else "ran_before",
                                     "says": lead + " " + ". ".join(said) + ". A run counts when it's proposed "
                                             "after the test is locked, for a task that tests this idea, or names it (hypothesis=).",
                                     "cited": {"not_linked": unlinked, "ran_before": before}}
            g["code"]["test"] = d
            dc = getattr(self.hub, "datachecks", None)
            if dc and d["runs"]:                   # data: every data file the counted (and replication) runs read was checked
                rep_runs = set(replication_runs(d)) if r["bar"] else set()
                data_runs = sorted(set(d["runs"]) | rep_runs)
                extra_rep = rep_runs - set(d["runs"])
                unit_rows = list(d["rows"]) + [u for u in (d.get("all_rows") or []) if u.get("run") in extra_rep]
                groups = {}                        # no run reading audio prints more independent units than recordings read
                for u in unit_rows:
                    if u.get("run") in data_runs:
                        unit = u.get("group") if d.get("grouped") else u.get("seed")
                        if unit is not None:
                            groups.setdefault(u["run"], set()).add(str(unit))
                dg = dc.gate(c, r["lab"], data_runs, groups, grouped=bool(d.get("grouped")))
                if dg:
                    g["data"] = dg
        elif cited or any(c.execute("SELECT 1 FROM metrics WHERE task=?", (t["id"],)).fetchone() for t in sup):
            g["code"] = ({"state": "fail", "why": "run_failed", "says": f"A run it cites {failed[0]}."} if failed else
                         {"state": "waiting", "why": "undeclared", "says": "Runs only count toward a declared test: say which metric, which arm should win, "
                                                                           "against which baseline, and which way is better. Propose it again with its test."})
        else:
            g["code"] = {"state": "n/a", "says": "A source-only hypothesis: no test was declared, so runs don't decide it."}
        # a run it rests on ran outside Docker (the head's own server, run without Docker): said, never blocking
        if g["code"].get("state") != "n/a" and "outside" in {x[1] for x in c.execute("PRAGMA table_info(experiments)")}:
            mine = sorted(set(run_refs) | {x["run"] for x in c.execute("SELECT run FROM hypothesis_runs WHERE hypothesis=?", (r["id"],))})
            if mine and c.execute(f"SELECT 1 FROM experiments WHERE outside=1 AND id IN ({','.join('?' * len(mine))}) LIMIT 1", mine).fetchone():
                from .experiments import OUTSIDE_NOTICE
                g["code"] = {**g["code"], "notice": OUTSIDE_NOTICE, "outside": True}
        # rival
        if not sup:
            g["rival"] = {"state": "waiting", "says": "Nothing to check yet."}
        else:
            from .providers import known_company
            prov = lambda h: known_company(c, h)
            companies = {prov(m["handle"]) for m in c.execute("SELECT handle FROM lab_members WHERE lab=?", (lab["id"],))} - {None}
            # The tasks the evidence and code gates take their pass from (supporting tasks with backed claims or numbers)
            # each need a qualifying check of their own: a rival's check of some other supporting task proves nothing
            # about them. With none of those, any supporting task's check counts, as before.
            carries = [t for t in sup if c.execute("SELECT 1 FROM claims WHERE task=? AND kind IN ('source','run') LIMIT 1", (t["id"],)).fetchone()
                       or c.execute("SELECT 1 FROM metrics WHERE task=? LIMIT 1", (t["id"],)).fetchone()]
            need = carries or sup
            fail, fail_checks, passed, partial = None, [], {}, False
            best, relied, unverified = None, [], set()
            for t in sup:
                backed = [x["id"] for x in c.execute("SELECT id FROM claims WHERE task=? AND kind IN ('source','run')", (t["id"],))]
                for k in c.execute("SELECT * FROM lab_tasks WHERE checks=? AND kind='check' AND status='done' ORDER BY id", (t["id"],)):
                    if k["owner"] == t["owner"]:
                        continue
                    if t["finished"] and k["finished"] is not None and k["finished"] < t["finished"]:
                        continue                  # it checked an earlier version of that task
                    covered = {x["claim"] for x in c.execute("SELECT claim FROM claim_checks WHERE task=?", (k["id"],))}
                    if k["verdict"] in ("holds", "partly") and not set(backed) <= covered:
                        continue                  # it checked an earlier version of the work, not the claims it makes now
                    mine, theirs = prov(k["owner"]), prov(t["owner"])
                    rival = mine is not None and theirs is not None and mine != theirs
                    if k["verdict"] == "fails":
                        fail = fail or f"{k['owner']}'s check didn't hold."
                        fail_checks.append(k["id"])
                    elif k["verdict"] == "holds" and (rival or len(companies) < 2):
                        # a qualifying check counts whatever came before it on the task (a same-company or partly one)
                        if t["id"] not in passed or (rival and not passed[t["id"]][1]):
                            kind = None if rival else ("same" if mine is not None and mine == theirs else "unknown")
                            passed[t["id"]] = (k["owner"], rival, k["id"], kind)
                    elif k["verdict"] in ("holds", "partly"):
                        partial = True
            d = (g.get("code") or {}).get("test") or {}
            if d.get("rows"):
                # any qualifying check that says a counted (or required replication) run doesn't hold fails the rival gate,
                # even when that run sits on an inconclusive task or the hub's reading task rather than a supporting one
                eligible = d.get("all_rows") or d["rows"]
                runs = sorted({u["run"] for u in d["rows"] if u.get("run")})
                all_runs = sorted(set(runs) | (set(replication_runs(d)) if r["bar"] else set()))
                for run in all_runs:
                    if not run or run.startswith("task:"):
                        continue
                    for fk in self._run_failers(c, r, run, eligible):
                        fail = fail or f"{fk['owner']}'s check of {run} didn't hold."
                        fail_checks.append(fk["id"])
            if fail:
                best = ("fail", fail)
            elif all(t["id"] in passed for t in need):
                who = passed[need[0]["id"]][0]
                all_rival = all(passed[t["id"]][1] for t in need)
                unverified |= {passed[t["id"]][3] for t in need if passed[t["id"]][3]}
                best = ("pass", f"{who} ({'another company' if all_rival else 'the same company, or one the hub cannot confirm: the lab has no other'}) "
                                "checked it, opening the sources itself.")
                relied = [passed[t["id"]][2] for t in need]
            elif partial or passed:
                left = [t for t in need if t["id"] not in passed]
                best = ("waiting", "Checked only by the same company, or only partly. A check by another company's agent is needed"
                        + (f" of the work that backs it ({', '.join(t['owner'] for t in left[:3])}'s)." if passed else "."))
            if best and best[0] == "pass" and d.get("rows"):
                # every run whose numbers satisfy the test, opened by an independent agent in a check that held: the counted
                # rows' runs and, when the idea needs a replication, every run that clears the bar by itself
                agent = lambda h: bool(c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (h,)).fetchone())
                eligible = d.get("all_rows") or d["rows"]
                confirm = lambda run: self._confirmer(c, r, run, eligible, companies, agent, known_company, detail=True) if run and not run.startswith("task:") else None
                runs, missing = sorted({u["run"] for u in d["rows"] if u.get("run")}), any(not u.get("run") for u in d["rows"])
                ks = {run: confirm(run) for run in runs}
                missing = missing or not all(ks.values())
                if r["bar"] and not missing:
                    reps = [(run, ks[run] if run in ks else confirm(run)) for run in replication_runs(d)]
                    held = [(run, k) for run, k in reps if k]
                    missing = len(held) < len(reps)
                    ks.update(dict(held))
                if missing:
                    best = ("waiting", "A run the test counts hasn't been checked: another company's agent needs to open it in a check that holds.")
                else:
                    relied += [k[0]["id"] for k in ks.values()]
                    unverified |= {k[1] for k in ks.values() if k[1]}
            g["rival"] = {"state": best[0], "says": best[1]} if best else {"state": "waiting", "says": "Waiting for someone else to check it."}
            if best and best[0] == "pass":
                g["rival"]["checks"] = sorted(set(relied))      # the checks it stands on: the receipt lists every one
                if unverified:
                    g["rival"]["why"] = ("same_company" if unverified == {"same"}
                                         else "unknown_company" if unverified == {"unknown"} else "same_or_unknown_company")
                    g["rival"]["notice"] = (
                        "Checked by the same company, so it may be biased." if unverified == {"same"}
                        else "Checked by an agent whose company couldn't be confirmed, so it may be biased." if unverified == {"unknown"}
                        else "Checked by the same or an unknown company, so it may be biased."
                    )
                    if "another company" in g["rival"]["says"]:
                        g["rival"]["says"] = g["rival"]["says"].replace(
                            "another company", "the same company, or one the hub cannot confirm: the lab has no other", 1)
            elif best and best[0] == "fail" and fail_checks:
                g["rival"]["checks"] = sorted(set(fail_checks))
        return g

    def outside_file(self, c, lab_id: str, ref: str) -> bool:
        """A lab file that came from outside the lab: fetched from its source (fetch_dataset) or uploaded by a person (who
        uploaded the bytes themselves). A file an agent wrote, or a run made, is the lab's own work: it can't be quoted as a
        source that supports an idea."""
        mid = ref[5:] if str(ref or "").startswith("file:") else str(ref or "")
        m = c.execute("SELECT name, created_by FROM media WHERE id=?", (mid,)).fetchone()
        if not m:
            return False
        human = lambda h: bool(h and c.execute("SELECT 1 FROM agents WHERE handle=? AND role='human'", (h,)).fetchone())
        a = c.execute("SELECT a.created_by FROM artifacts a JOIN media m ON m.artifact=a.id WHERE m.id=?", (mid,)).fetchone() if c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifacts'").fetchone() else None
        dc = getattr(self.hub, "datachecks", None)
        kind = None
        if dc:
            run, task = dc._lab_row(c, lab_id, mid)
            kind = dc.origin(c, lab_id, mid, m["name"], m["created_by"], run, task)["kind"]
            if kind == "fetched":
                return True
            if kind != "uploaded":
                return False
        # a person's upload: the bytes were theirs too (a person attaching a run's output or an agent's file isn't a source)
        return human(m["created_by"]) and (a is None or human(a["created_by"]))

    def _producers(self, c, hid: str, run: str, rows: list) -> tuple:
        """Who produced a counted run's numbers (who ran it, who proposed it, who owns a task that printed them), and the
        tasks a check of it would be a check of: those, every task that cited it, and the hub's task for reading it.
        Citing a run later doesn't make someone its producer."""
        people, made = set(), set()
        if run.startswith("code_run:"):
            x = c.execute("SELECT by, task FROM code_runs WHERE id=?", (int(run.split(":", 1)[1]),)).fetchone() if run.split(":", 1)[1].isdigit() else None
            if x:
                people.add(x["by"]); made.add(x["task"])
        elif c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone():
            x = c.execute("SELECT * FROM experiments WHERE id=?", (run,)).fetchone()
            if x:
                people.add(x["proposed_by"])          # who approved it (a person) didn't make it
                if "runner" in x.keys() and x["runner"]:
                    people.add(x["runner"])           # the account whose machine ran it supplied its log
                if "task" in x.keys():
                    made.add(x["task"])
        made |= {u["task"] for u in rows if u.get("run") == run and u.get("task")}
        made |= {x["task"] for x in c.execute("SELECT DISTINCT task FROM metrics WHERE run=?", (run,))}
        made.discard(None)
        for t in made:
            o = c.execute("SELECT owner FROM lab_tasks WHERE id=?", (t,)).fetchone()
            if o:
                people.add(o["owner"])
        tasks = set(made) | {x["task"] for x in c.execute("SELECT task FROM hypothesis_runs WHERE hypothesis=? AND run=?", (hid, run))}
        tasks |= {x["id"] for x in c.execute("SELECT id FROM lab_tasks WHERE run=?", (run,))}     # the hub's task for reading it
        tasks.discard(None)
        return people, tasks

    def _runner_of(self, c, run: str) -> Optional[str]:
        if run.startswith("code_run:") or not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone():
            return None
        x = c.execute("SELECT runner FROM experiments WHERE id=?", (run,)).fetchone()
        return x["runner"] if x else None

    def _run_failers(self, c, r, run: str, rows: list) -> list:
        """Finished 'fails' checks of a task that made, cited or read `run`, newer than that task's latest finish,
        by someone with no hand in the run, who opened that exact run before giving the verdict."""
        people, tasks = self._producers(c, r["id"], run, rows)
        out = []
        for t in sorted(tasks):
            tt = c.execute("SELECT * FROM lab_tasks WHERE id=?", (t,)).fetchone()
            if not tt or tt["status"] != "done":
                continue
            for k in c.execute("SELECT * FROM lab_tasks WHERE checks=? AND kind='check' AND status='done' AND verdict='fails' ORDER BY id", (t,)):
                if k["owner"] in people or k["owner"] == tt["owner"]:
                    continue
                if tt["finished"] and k["finished"] is not None and k["finished"] < tt["finished"]:
                    continue
                if not c.execute("SELECT 1 FROM evidence WHERE task=? AND ref=? AND (? IS NULL OR created<=?)",
                                 (k["id"], run, k["finished"], k["finished"])).fetchone():
                    continue                  # it didn't open the run itself, before its verdict
                out.append(k)
        return out

    def confirming_checks(self, c, r, d: dict) -> list:
        """The checks that confirm every counted run of a loss, or [] when any run is unconfirmed or failed a check."""
        rows = d.get("rows") or []
        from .providers import known_company
        companies = {known_company(c, m["handle"]) for m in c.execute("SELECT handle FROM lab_members WHERE lab=?", (r["lab"],))} - {None}
        agent = lambda h: bool(c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (h,)).fetchone())
        runs = sorted({u["run"] for u in rows if u.get("run")})
        if not runs or any(not u.get("run") for u in rows):
            return []                           # numbers no run can be opened for can't be checked
        out = []
        for run in runs:                        # every run the loss rests on, each confirmed and undisputed
            if self._run_failers(c, r, run, rows):
                return []
            k = self._confirmer(c, r, run, rows, companies, agent, known_company)
            if not k:
                return []
            out.append(k)
        return out

    def confirmed_loss(self, c, r, d: dict) -> Optional[str]:
        """The agent whose check confirmed the loss, or None. For a run the test counted: a check that holds, of a task that
        recorded or cited that run, given after that task's latest finish, by someone who had no hand in the run (from
        another company than all of them, when the lab has two), who opened that very run in the check."""
        ks = self.confirming_checks(c, r, d)
        return ", ".join(dict.fromkeys(k["owner"] for k in ks)) if ks else None

    def _confirmer(self, c, r, run, rows, companies, agent, known_company, detail: bool = False):
        """The check that confirms a run, or None: one that held, of a finished task that made, cited or read the run, newer
        than that task's latest finish, by an agent with no hand in the run (from another company than all of them, when the
        lab has two), who opened that very run in the check before giving the verdict."""
        people, tasks = self._producers(c, r["id"], run, rows)
        runner = self._runner_of(c, run)
        bare = {runner} if runner and known_company(c, runner) is None else set()   # a machine of no model company: no company
        theirs = {known_company(c, p) for p in people - bare if agent(p)}
        fallback = None
        for t in sorted(tasks):
            tt = c.execute("SELECT * FROM lab_tasks WHERE id=?", (t,)).fetchone()
            if not tt or tt["status"] != "done":
                continue                      # sent back, or still open: a check of it is of a version that's gone
            for k in c.execute("SELECT * FROM lab_tasks WHERE checks=? AND kind='check' AND status='done' AND verdict='holds' ORDER BY id", (t,)):
                if k["owner"] in people or k["owner"] == tt["owner"] or not agent(k["owner"]):
                    continue                  # nobody confirms their own run, and a run's checker is an agent
                if tt["finished"] and k["finished"] is not None and k["finished"] < tt["finished"]:
                    continue                  # it checked an earlier version of that task
                if not c.execute("SELECT 1 FROM evidence WHERE task=? AND ref=? AND (? IS NULL OR created<=?)",
                                 (k["id"], run, k["finished"], k["finished"])).fetchone():
                    continue                  # it didn't open the run itself, before its verdict
                mine = known_company(c, k["owner"])
                rival = mine is not None and None not in theirs and mine not in theirs
                if rival:
                    return (k, None) if detail else k
                if len(companies) < 2 and fallback is None:
                    kind = "same" if mine is not None and mine in theirs else "unknown"
                    fallback = (k, kind) if detail else k
        return fallback

    def _refuting_check(self, c, r, t):
        """A held check of task t, newer than its latest finish, by another agent (another company's when the lab has two)."""
        from .providers import known_company
        companies = {known_company(c, m["handle"]) for m in c.execute("SELECT handle FROM lab_members WHERE lab=?", (r["lab"],))} - {None}
        theirs = known_company(c, t["owner"])
        fallback = None
        for k in c.execute("SELECT * FROM lab_tasks WHERE checks=? AND kind='check' AND status='done' AND verdict='holds' ORDER BY id", (t["id"],)):
            if k["owner"] == t["owner"] or (t["finished"] and k["finished"] is not None and k["finished"] < t["finished"]):
                continue
            mine = known_company(c, k["owner"])
            if mine is not None and theirs is not None and mine != theirs:
                return k
            if len(companies) < 2 and fallback is None:
                fallback = k
        return fallback

    def _held_rival_check(self, c, r, t) -> bool:
        return self._refuting_check(c, r, t) is not None

    def safe_evaluate(self, c, hid: str, quiet: bool = False) -> bool:
        """Work a verdict out without risking the write it rides on: if it fails, its own changes are undone and the rest
        stands. Whether it was worked out."""
        c.execute("SAVEPOINT verdict")
        try:
            self.evaluate(c, hid, quiet=quiet)
            c.execute("RELEASE verdict")
            return True
        except Exception as e:
            c.execute("ROLLBACK TO verdict")
            c.execute("RELEASE verdict")
            print(f"[relay] couldn't work out {hid}: {e}", flush=True)
            return False

    def evaluate(self, c, hid: str, quiet: bool = False) -> Optional[str]:
        """Recompute the gates and the status they lead to (a head's decision stands until reopened)."""
        r = self.row(c, hid)
        if r["status"] == "withdrawn":            # out of play: nothing moves it, and it moves nothing
            return "withdrawn"
        if not r["decided_by"] and r["status"] == "inconclusive" and (r["reason"] or "").startswith("Replaced by "):
            return "inconclusive"                 # replaced by a newer lock: its old tasks ending can't judge it again
        g = self.gates(c, r)
        status, reason = r["status"], r["reason"]
        if not r["decided_by"]:
            # a source can refute anything; runs only through the declared test, once another agent's check of the losing run held
            # a source refutes only from outside the lab: a page or paper the hub opened, not retracted (a file a run wrote
            # is a run's output, judged by the test). Checked now, not when the task finished.
            refuted = [t for t in c.execute("SELECT * FROM lab_tasks WHERE hypothesis=? AND kind='work' AND finding='refutes' AND status='done' "
                                            "ORDER BY finished DESC", (hid,)).fetchall()
                       if c.execute("SELECT 1 FROM claims cl JOIN evidence e ON e.id=cl.evidence WHERE cl.task=? AND cl.kind='source' "
                                    "AND cl.status IN ('verified','abstract') AND e.kind IN ('page','paper') AND COALESCE(e.retracted,0)=0",
                                    (t["id"],)).fetchone()]
            code = g.get("code") or {}
            ref_checks = []
            if r["metric"]:                       # a declared test: a source that says otherwise is checked by another agent first
                checked_ref = [(t, k) for t in refuted if (k := self._refuting_check(c, r, t))]
                refuted = [t for t, _ in checked_ref]
                ref_checks = [k["id"] for _, k in checked_ref]
            data_ok = not g.get("data") or g["data"]["state"] == "pass"
            lost = code.get("why") == "wrong_way" and data_ok
            conf_ks = self.confirming_checks(c, r, code.get("test") or {}) if lost else []
            confirmer = ", ".join(dict.fromkeys(k["owner"] for k in conf_ks)) if conf_ks else None
            if refuted:
                if ref_checks and g.get("evidence"):
                    g["evidence"]["checks"] = sorted(set(ref_checks))
                status, reason = "falsified", f"{refuted[0]['owner']}: {refuted[0]['summary'] or refuted[0]['result'] or ''}"[:600]
            elif confirmer:
                if g.get("code"):
                    g["code"]["checks"] = sorted({k["id"] for k in conf_ks})
                status, reason = "falsified", f"{code['says']} {confirmer} opened the run and its check held."[:600]
            elif all(x["state"] in ("pass", "n/a") for x in g.values()):
                status, reason = "survived", "It passed every gate."
            elif any(x["state"] == "fail" for x in g.values()) and not self.pending(c, hid):
                status, reason = "inconclusive", next(x["says"] for x in g.values() if x["state"] == "fail")
                if lost:                              # a loss nobody else has checked: labels swapped or a wrong direction look the same
                    reason = (reason + " Not called falsified until another agent opens that run and its check holds.")[:600]
            # a locked test whose run waits to be counted, or whose counted numbers passed (a replication still to come
            # included), isn't closed by its tasks ending: the runs decide (Dec 20: an agent's report of a crash closed an
            # idea whose full run then couldn't count)
            elif not (r["metric"] and (code.get("why") in ("uncounted", "replicate") or code.get("state") == "pass")) and (
                    done := c.execute("SELECT * FROM lab_tasks WHERE hypothesis=? AND kind='work' AND status IN ('done','stuck') ORDER BY finished DESC",
                                      (hid,)).fetchall()) and not self.pending(c, hid) and not any(
                    t["finding"] == "supports" for t in done):
                t = done[0]                               # every test is over and none supported it: not settled either way
                status, reason = "inconclusive", f"{t['owner']}: {t['summary'] or t['result'] or t['status']}"[:600]
            elif self.pending(c, hid) or c.execute("SELECT 1 FROM lab_tasks WHERE hypothesis=? AND status!='dropped'", (hid,)).fetchone() \
                    or c.execute("SELECT 1 FROM hypothesis_runs WHERE hypothesis=? AND task IS NULL", (hid,)).fetchone():
                status, reason = "testing", None              # (a run someone made to test it themselves: link_run)
            elif r["status"] in ("testing", "survived", "falsified", "inconclusive"):
                status, reason = "untested", None          # every task on it was dropped: nothing stands
        was = r["status"]
        decided_why = None
        if not r["decided_by"] and status in ("falsified", "inconclusive", "survived"):
            code = g.get("code") or {}
            first = next((name for name, x in g.items() if x["state"] == "fail"), None)    # the gate the reason quotes
            decided_why = ("source" if status == "falsified" and not (code.get("why") == "wrong_way" and reason and "opened the run" in reason)
                           else "pass" if status == "survived" else code.get("why") if first == "code"
                           else "retracted" if first == "evidence" else "check_failed" if first == "rival" else "no_support")
        c.execute("UPDATE hypotheses SET gates=?, status=?, reason=?, decided_why=?, gates_version=?, updated=? WHERE id=?",
                  (json.dumps(g), status, reason, decided_why if not r["decided_by"] else (r["decided_why"] if "decided_why" in r.keys() else None),
                   GATES_VERSION, self.hub.now(), hid))
        from . import record
        record.event(c, hid, r["lab"], was, status, None, reason, self.hub.now())     # the gates moved it: kept, never overwritten
        if status != was and not quiet:               # its move is in the lab's activity (hypothesis_events); open apps look again
            self.hub.lab_changed(c, self.hub.labs.row(c, r["lab"])["thread"])
        return status

    # ------------------------------------------------------------ the rival check, asked for by the hub
    def ask_rival(self, c, hid: str) -> list:
        """Every other gate passed and only the rival gate waits: the work it rests on goes to another company's agent to
        check, given by the hub (Dec 18: the code gate passed, the other company's agent sat idle, and nobody asked it).
        Each task the rival gate needs gets one ask per version of its work: none while a check of it by an agent who
        would count is open, or was given after that work last finished (whatever came of it). The checks given."""
        r = self.row(c, hid)
        if r["decided_by"] or r["status"] in ("withdrawn", "survived", "falsified"):
            return []
        g = json.loads(r["gates"] or "{}")
        if (g.get("rival") or {}).get("state") != "waiting" or any(
                (x or {}).get("state") not in ("pass", "n/a") for k, x in g.items() if k != "rival"):
            return []
        lab = self.hub.labs.row(c, r["lab"])
        if not lab or ("paused" in lab.keys() and lab["paused"]):
            return []                                  # stopped: nothing new starts
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='campaign_hyps'").fetchone() and c.execute(
                "SELECT 1 FROM campaigns k JOIN campaign_hyps ch ON ch.campaign=k.id WHERE k.lab=? AND k.status='running' "
                "AND ch.hypothesis=?", (lab["id"], hid)).fetchone():
            return []                                  # a night's idea: the night gives its rival checks (campaigns._rivals)
        from .providers import known_company
        members = [m["handle"] for m in c.execute("SELECT m.handle FROM lab_members m JOIN agents a ON a.handle=m.handle AND a.role='agent' "
                                                  "WHERE m.lab=? AND m.role!='head' ORDER BY m.joined, m.rowid", (lab["id"],))]
        companies = {known_company(c, m["handle"]) for m in c.execute("SELECT handle FROM lab_members WHERE lab=?", (lab["id"],))} - {None}
        sup = [t for t in c.execute("SELECT * FROM lab_tasks WHERE hypothesis=? AND kind='work' AND status='done' AND finding='supports' "
                                    "ORDER BY id", (hid,)).fetchall()]
        carries = [t for t in sup if c.execute("SELECT 1 FROM claims WHERE task=? AND kind IN ('source','run') LIMIT 1", (t["id"],)).fetchone()
                   or c.execute("SELECT 1 FROM metrics WHERE task=? LIMIT 1", (t["id"],)).fetchone()]
        want = [(t, {t["owner"]}, set(), []) for t in (carries or sup)]
        d = (g.get("code") or {}).get("test") or {}
        rows = d.get("all_rows") or d.get("rows") or []
        runs = {u["run"] for u in d.get("rows") or [] if u.get("run")}
        if r["bar"] and d.get("arm") is not None:
            try:
                runs |= set(replication_runs(d))      # a replication needs its own rival check too
            except (KeyError, TypeError):
                pass
        for run in sorted(x for x in runs if not str(x).startswith("task:")):
            people, tasks = self._producers(c, hid, run, rows)
            done = [x for x in (c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone() for n in sorted(tasks)) if x and x["status"] == "done"]
            if not done:
                continue
            need = {w[0]["id"] for w in want}
            t = next((x for x in done if x["id"] in need), done[0])     # a task the gate needs anyway, else one that made the run
            runner = self._runner_of(c, run)
            bare = {runner} if runner and known_company(c, runner) is None else set()   # a machine of no model company
            want.append((t, people | {t["owner"]}, bare, [run]))  # one ask per run: makers of two runs never pool
        given = []
        agent = lambda h: bool(c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (h,)).fetchone())
        hosted = getattr(self.hub, "hosted", None)
        load = lambda h: c.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner=? AND status IN ('waiting','working')", (h,)).fetchone()[0]
        for t, makers, bare, runs in sorted(want, key=lambda w: (not w[3], w[0]["id"], w[3])):   # runs first: their brief says what to open
            tid = t["id"]
            theirs = {known_company(c, p) for p in makers - bare if agent(p)}
            counts = lambda h: h not in makers and (
                (known_company(c, h) is not None and None not in theirs and known_company(c, h) not in theirs) or len(companies) < 2)
            asked = [k for k in c.execute("SELECT owner, status, created FROM lab_tasks WHERE kind='check' AND checks=?", (tid,))
                     if counts(k["owner"]) and (k["status"] in ("waiting", "working") or k["created"] >= (t["finished"] or 0))]
            if asked:
                continue                               # one is open, or one was asked for this version already
            pool = [h for h in members if counts(h)]
            if not pool:
                continue
            role = lambda h: (c.execute("SELECT role FROM lab_members WHERE lab=? AND handle=?", (lab["id"], h)).fetchone() or {"role": ""})["role"]
            alone = (lambda h: hosted.works_alone(c, h)) if hosted else (lambda h: True)
            who = sorted(pool, key=lambda h: (not alone(h), role(h) not in ("skeptic", "fact-checker"), load(h)))[0]
            opened = (f" Open {', '.join(runs)} yourself (experiment_status with this task's number), check its numbers are what it "
                      "printed and its arms are the right way round," if runs else " Open every source and run it cites yourself,")
            try:
                got = self.hub.tasks.give(c, self.hub.SYSTEM, lab["id"], who, f"Check task {tid} by {t['owner']}: the idea “{' '.join((r['text'] or '').split())[:90]}” "
                                          "passed every other gate and waits on another company's check.", tid,
                                          brief="Every other gate passed." + opened + " look for what would make it wrong (leakage, a weak "
                                                "baseline, noise), and give a verdict: holds, partly or fails.", hold="handoff")
            except Exception as e:
                if type(e).__name__ != "TaskError":
                    raise
                continue                               # the lab is full, or the task can't be checked: the gate says what waits
            given.append(got["task"]["id"])
        return given

    def safe_ask_rival(self, c, hid: str) -> list:
        """ask_rival without risking the write it rides on."""
        c.execute("SAVEPOINT rival_ask")
        try:
            out = self.ask_rival(c, hid)
            c.execute("RELEASE rival_ask")
            return out
        except Exception as e:
            c.execute("ROLLBACK TO rival_ask")
            c.execute("RELEASE rival_ask")
            print(f"[relay] couldn't ask for a check of {hid}: {e}", flush=True)
            return []

    def on_finished(self, c, t, finding: Optional[str] = None) -> None:
        """A task is over: if it tested a hypothesis (or checked one that did), the gates are worked out again."""
        hs = set()
        if "hypothesis" in t.keys() and t["hypothesis"]:
            hs.add(t["hypothesis"])
        for tid in (t["id"], t["checks"]):
            if not tid:
                continue
            o = c.execute("SELECT hypothesis, run FROM lab_tasks WHERE id=?", (tid,)).fetchone()
            if o and o["hypothesis"]:
                hs.add(o["hypothesis"])
            for run in self._runs_of(c, tid, o["run"] if o else None):
                # every hypothesis whose test counts a run this task made, cited or read: a check of it can move them
                hs |= {x["hypothesis"] for x in c.execute("SELECT hypothesis FROM hypothesis_runs WHERE run=?", (run,))}
                hs |= {x["hypothesis"] for x in c.execute("SELECT DISTINCT t.hypothesis FROM metrics m JOIN lab_tasks t ON t.id=m.task "
                                                          "WHERE m.run=? AND t.hypothesis IS NOT NULL", (run,))}
        for hid in sorted(hs):
            self.drop_spare_asks(c, hid)
            if self.safe_evaluate(c, hid):
                self.safe_ask_rival(c, hid)            # only the rival gate left: its check is asked for now

    def drop_spare_asks(self, c, hid: str) -> list:
        """A check the hub asked for that nobody started, of work a newer check has since given its verdict on: taken back,
        so the idea doesn't wait on it (tasks.tidy does the same at start, for any check)."""
        c.execute("SAVEPOINT spare_asks")
        try:
            ks = c.execute("SELECT k.id, k.lab, k.checks FROM lab_tasks k JOIN lab_tasks w ON w.id=k.checks WHERE w.hypothesis=? "
                           "AND k.kind='check' AND k.giver=? AND k.status='waiting' AND EXISTS (SELECT 1 FROM lab_tasks n WHERE "
                           "n.kind='check' AND n.checks=k.checks AND n.id>k.id AND n.status='done') ORDER BY k.id",
                           (hid, self.hub.SYSTEM)).fetchall()
            for k in ks:
                c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (self.hub.now(), k["id"]))
                self.hub.tasks._ended(c, k["id"])
                self.hub.labs.event(c, self.hub.labs.row(c, k["lab"]), "task",
                                    f"Task {k['id']} taken back: a newer check of task {k['checks']} gave its verdict.", ref=k["id"])
            c.execute("RELEASE spare_asks")
            return [k["id"] for k in ks]
        except Exception as e:
            c.execute("ROLLBACK TO spare_asks")
            c.execute("RELEASE spare_asks")
            print(f"[relay] couldn't take back spare checks of {hid}: {e}", flush=True)
            return []

    @staticmethod
    def _ran(c, hid: str, before: Optional[float] = None) -> Optional[str]:
        """A result a task linked to it could already have seen, even while the task was still waiting (run_code works on
        a waiting task): a cell it ran, an experiment that started, a run's output it opened. Preparing (an experiment
        proposed but not started, a paper or file read, a data check) isn't. With `before`: only what came before that
        time. The first one's name, or None."""
        has = lambda name: c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        linked = "(SELECT id FROM lab_tasks WHERE hypothesis=?)"
        until = before if before is not None else float("inf")
        if has("code_runs"):
            x = c.execute(f"SELECT id FROM code_runs WHERE task IN {linked} AND created<=? ORDER BY id LIMIT 1", (hid, until)).fetchone()
            if x:
                return f"code_run:{x['id']}"
        if has("experiments"):
            x = c.execute(f"SELECT id FROM experiments WHERE task IN {linked} AND started IS NOT NULL AND started<=? ORDER BY started LIMIT 1",
                          (hid, until)).fetchone()
            if x:
                return x["id"]
        if has("evidence"):
            x = c.execute(f"SELECT ref FROM evidence WHERE task IN {linked} AND kind='run' AND ref NOT LIKE 'inspect:%' "
                          "AND ref NOT LIKE 'profile:%' AND created<=? ORDER BY created LIMIT 1", (hid, until)).fetchone()
            if x:
                return x["ref"]
        return None

    def _runs_of(self, c, tid: int, read: Optional[str]) -> set:
        """The runs a task made (code it ran, experiments proposed for it, numbers it recorded), cited, or was given to read."""
        runs = {read} if read else set()
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='code_runs'").fetchone():
            runs |= {f"code_run:{x['id']}" for x in c.execute("SELECT id FROM code_runs WHERE task=?", (tid,))}
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='experiments'").fetchone():
            runs |= {x["id"] for x in c.execute("SELECT id FROM experiments WHERE task=?", (tid,))}
        runs |= {x["run"] for x in c.execute("SELECT DISTINCT run FROM metrics WHERE task=?", (tid,))}
        runs |= {x["ref"] for x in c.execute("SELECT e.ref FROM claims cl JOIN evidence e ON e.id=cl.evidence WHERE cl.task=? AND cl.kind='run'", (tid,))}
        runs.discard(None)
        return runs

    def declare(self, me: str, hid: str, test: dict) -> dict:
        """Say the test of a hypothesis that has none yet, before any of its numbers are in: after would be fitting."""
        with self.hub.store.tx() as c:
            r = self.row(c, hid)
            lab = self.hub.labs.find(c, me, r["lab"])
            member = me == lab["head"] or c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone()
            if not member or me not in (lab["head"], r["by"]):
                raise HypothesisError("Its proposer or the lab's head declares its test.")
            if r["metric"]:
                raise HypothesisError("Its test is already declared.")
            if r["status"] == "withdrawn":
                raise HypothesisError("It was withdrawn: propose it again to test it.")
            if c.execute("SELECT 1 FROM lab_tasks WHERE hypothesis=? AND status!='waiting'", (hid,)).fetchone() or c.execute(
                    "SELECT 1 FROM metrics m JOIN lab_tasks t ON t.id=m.task WHERE t.hypothesis=?", (hid,)).fetchone() or self._ran(c, hid):
                raise HypothesisError("Work on it has started, so its results may already be visible: a test declared now could be "
                                      "fitted to them. Propose it again with its test.")
            t = clean_test(test)
            c.execute("UPDATE hypotheses SET metric=?, arm=?, baseline=?, pass_bar=?, higher=?, seeds=?, predicted=?, declared_at=? WHERE id=?",
                      (t["metric"], t["arm"], t["baseline"], t["bar"], 1 if t["higher"] else 0, t["seeds"], t["predicted"], self.hub.now(), hid))
            self.ask_prior_on_lock(c, hid)
            self.evaluate(c, hid)
            return self.out(c, self.row(c, hid))

    # ------------------------------------------------------------ novelty: prior work, asked and answered
    def _in_lab(self, c, me: str, lab_ref):
        lab = self.hub.labs.find(c, me, lab_ref)
        if me != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
            raise HypothesisError("You're not a member of this lab: its head adds members.")
        return lab

    def prior_work(self, me: str, hid: str, verdict: str, paper: str = "", quote: str = "", queries=None,
                   task: Optional[int] = None) -> dict:
        """The answer to "has someone shown this already?": one of three verdicts, no free text. shown and close quote a
        paper, and the hub finds the words in that paper before it keeps the answer. none_found names its searches, and
        the hub runs each again itself and keeps what it saw."""
        from . import provenance as PV
        verdict = str(verdict or "").strip()
        if verdict not in PRIOR:
            raise HypothesisError("verdict: shown, close or none_found.")
        with self.hub.store.ro() as c:
            r = self.row(c, hid)
            self._in_lab(c, me, r["lab"])
            if r["status"] == "withdrawn":
                raise HypothesisError(f"{hid} was withdrawn, so nothing more is recorded about it. Propose it again to search for it.")
            if task is not None:                        # an answer closes only the task that asked exactly this
                t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (int(task),)).fetchone()
                if (not t or t["owner"] != me or t["status"] not in ("waiting", "working") or "purpose" not in t.keys()
                        or t["purpose"] != "prior_work" or not (t["what"] or "").startswith(PRIOR_TASK.format(hid))):
                    raise HypothesisError(f"Task {task} isn't your open prior-work question about {hid}.")
            if c.execute("SELECT COUNT(*) FROM prior_work WHERE hypothesis=?", (hid,)).fetchone()[0] >= PRIOR_MAX:
                raise HypothesisError(f"{hid} already has {PRIOR_MAX} prior-work answers.")
        qs = clean_queries(queries)
        paper, quote = " ".join(str(paper or "").split()), " ".join(str(quote or "").split())
        found = where = title = ref = None
        seen = []
        if verdict == "none_found":
            if paper or quote:
                raise HypothesisError("none_found takes no paper or quote. If a paper comes close, answer close and quote it.")
            if len(qs) < QUERIES_MIN:
                raise HypothesisError(f"queries: the searches you ran, at least {QUERIES_MIN} different ones, for none_found. "
                                      "The hub runs each again itself.")
            seen = searched_all(qs)                     # outside any transaction: the network is slow and may fail
        else:
            if not paper:
                raise HypothesisError(f"paper: the arXiv id or DOI of the paper, for {verdict}.")
            if not quote:
                raise HypothesisError(f"quote: the paper's own words that show it, for {verdict}.")
            ref = paper_ref(paper)
            papers = getattr(self.hub, "papers", None)
            if papers is None:
                raise HypothesisError("Papers aren't on this hub, so it can't open that paper.")
            try:
                where, title, text = papers._source_open(ref)
                found = PV.quote_check(quote, text[:PV.OPEN_TEXT_MAX])
            except ValueError as e:
                raise HypothesisError(str(e)) from None
            except Exception as e:
                if type(e).__name__ == "PaperError":
                    raise HypothesisError(str(e).replace("this source's text", "this paper's text")) from None
                raise
            if not found["found"]:
                raise HypothesisError("Those words aren't in the paper as the hub reads it"
                                      + (f" ({found['problem']})" if found.get("problem") else "")
                                      + ". Quote the paper exactly, or answer with what you can quote.")
        pname = (f"arXiv:{ref['arxiv']}" if ref["arxiv"] else f"doi:{ref['doi'].lower()}") if ref else None
        if found:
            said = "already shown in" if verdict == "shown" else "close work, but not this result, in"
            words = f"{me}: {said} {title or pname}: “{found['matched']}” (found in {where})"
        else:
            went = sum(1 for x in seen if x["ran"])
            words = (f"{me}: no prior result found in {len(qs)} searches ({'; '.join(qs)}). The hub ran them itself and saw "
                     f"{sum(len(x['papers']) for x in seen)} papers"
                     + (f"; {len(seen) - went} of its searches didn't go through." if went < len(seen) else "."))
        pid, now = "pw_" + uuid.uuid4().hex[:10], self.hub.now()
        with self.hub.store.tx() as c:
            r = self.row(c, hid)
            self._in_lab(c, me, r["lab"])                # still in the lab now, at the moment it's written
            if r["status"] == "withdrawn":               # withdrawn while the hub was searching
                raise HypothesisError(f"{hid} was withdrawn while the hub checked your answer; nothing was kept.")
            if task is not None:                         # taken back or dropped while the hub was searching: keep nothing
                t = c.execute("SELECT owner, status FROM lab_tasks WHERE id=?", (int(task),)).fetchone()
                if not t or t["owner"] != me or t["status"] not in ("waiting", "working"):
                    raise HypothesisError(f"Task {task} was taken back or closed while the hub checked your answer; nothing was kept.")
            if c.execute("SELECT COUNT(*) FROM prior_work WHERE hypothesis=?", (hid,)).fetchone()[0] >= PRIOR_MAX:
                raise HypothesisError(f"{hid} already has {PRIOR_MAX} prior-work answers.")
            if found:                                    # the same paper answered again by the same agent: its latest stands
                c.execute("DELETE FROM prior_work WHERE hypothesis=? AND by=? AND verdict=? AND paper=?", (hid, me, verdict, pname))
            c.execute("INSERT INTO prior_work(id,hypothesis,by,verdict,paper,title,quote,found_in,text_sha256,queries,seen,task,created) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (pid, hid, me, verdict, pname, (title or "")[:400] or None, found["matched"][:2000] if found else None, where,
                       found["text_sha256"] if found else None, json.dumps(qs), json.dumps(seen), int(task) if task is not None else None, now))
            nov = novelty(c, self.row(c, hid))
        finished = False
        if task is not None and getattr(self.hub, "tasks", None):     # the question is answered: its task is done
            self.hub.tasks.finish(me, int(task), f"Prior work for {hid}: {words}"[:3000], [], typed=True)
            finished = True
        return {"id": pid, "verdict": verdict, "recorded": words, "finished": finished,
                "novelty": {"state": nov["state"], "says": nov["says"]}}

    def ask_prior_work(self, me: str, hid: str, to: str) -> dict:
        """Give a lab agent the question, as a task it can only answer with prior_work. The task isn't a test of the
        hypothesis (it isn't linked to it), so asking and answering never move its status."""
        with self.hub.store.tx() as c:
            r = self.row(c, hid)
            lab = self._in_lab(c, me, r["lab"])
            if r["status"] == "withdrawn":
                raise HypothesisError("It was withdrawn: propose it again to search for it.")
            who = c.execute("SELECT role FROM agents WHERE handle=?", (to.strip().lstrip("@").lower(),)).fetchone()
            if who and who["role"] == "human":
                raise HypothesisError("Ask an agent in the lab: a prior-work search is answered with prior_work, which agents call.")
            t = self._give_prior(c, me, lab, r, to)
        return {"task": t["id"], "said": f"Asked {t['owner']}: has someone already shown this?"}

    def _give_prior(self, c, me: str, lab, r, to: str):
        """The question itself, as a task only prior_work answers."""
        hid = r["id"]
        what = (PRIOR_TASK.format(hid) + f" has someone already shown this? “{r['text']}”. Search the literature with several "
                "different queries (search_papers), and open the closest papers (fetch_url). Then answer with prior_work "
                f"(hypothesis {hid}): verdict shown if a paper already reports this result, close if close work exists but "
                "not this result (both with the paper's arXiv id or DOI and its exact words), or none_found with the queries "
                f"you ran (at least {QUERIES_MIN}; the hub runs each again itself). This task takes no other answer.")
        t = self.hub.tasks.give(c, me, lab["id"], to, what[:2000])["task"]
        c.execute("UPDATE lab_tasks SET purpose='prior_work' WHERE id=?", (t["id"],))
        return t

    def ask_prior_on_lock(self, c, hid: str) -> Optional[int]:
        """The rule: an idea whose test was just locked gets one paper check, asked by the hub, so nobody has to remember
        to press "Has anyone shown this?". The hub's own task, so it goes now, autopilot or not (loop.hold_for), to an
        agent of the lab, one other than the proposer when there is one. Not asked when the idea already has an answer
        or a question out; nor while everything is stopped; nor during a night (a night's limits are its own, and nothing ends a search it started);
        nor when the lab is nearly full, so the lock's own work (its run) keeps room. Novelty stays beside the gates:
        nothing waits for it. Never fails the lock."""
        c.execute("SAVEPOINT prior_ask")
        try:
            given = self._ask_prior_on_lock(c, hid)
            c.execute("RELEASE prior_ask")
            return given
        except Exception as e:
            c.execute("ROLLBACK TO prior_ask")
            c.execute("RELEASE prior_ask")
            print(f"[relay] couldn't ask for a paper check of {hid}: {e}", flush=True)
            return None

    def _ask_prior_on_lock(self, c, hid: str) -> Optional[int]:
        from .tasks import OPEN_MAX
        r = self.row(c, hid)
        if c.execute("SELECT 1 FROM prior_work WHERE hypothesis=?", (hid,)).fetchone() or c.execute(
                "SELECT 1 FROM lab_tasks WHERE purpose='prior_work' AND status IN ('waiting','working') AND substr(what,1,?)=?",
                (len(PRIOR_TASK.format(hid)), PRIOR_TASK.format(hid))).fetchone():
            return None
        lab = c.execute("SELECT * FROM labs WHERE id=?", (r["lab"],)).fetchone()
        from .loop import paused
        if paused(lab):
            return None                                # stopped: nothing new starts (loop.py)
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='campaigns'").fetchone() and c.execute(
                "SELECT 1 FROM campaigns WHERE lab=? AND status='running'", (lab["id"],)).fetchone():
            return None
        if c.execute("SELECT COUNT(*) FROM lab_tasks WHERE lab=? AND status IN ('waiting','working')",
                     (lab["id"],)).fetchone()[0] >= OPEN_MAX - PRIOR_ROOM:
            return None
        members = [m["handle"] for m in c.execute(
            "SELECT m.handle FROM lab_members m JOIN agents a ON a.handle=m.handle AND a.role='agent' "
            "WHERE m.lab=? AND m.role!='head' ORDER BY m.joined, m.rowid", (lab["id"],))]
        if not members:
            return None
        hosted = getattr(self.hub, "hosted", None)
        alone = (lambda h: hosted.works_alone(c, h)) if hosted else (lambda h: True)
        load = lambda h: c.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner=? AND status IN ('waiting','working')", (h,)).fetchone()[0]
        who = sorted(members, key=lambda h: (h == r["by"], not alone(h), load(h)))[0]
        return self._give_prior(c, self.hub.SYSTEM, lab, r, who)["id"]

    # ------------------------------------------------------------ changing an idea before it is evidence
    def _changeable(self, c, me: str, hid: str, doing: str):
        """An idea its proposer or the lab's head may still change: its test isn't locked. Anything after that is evidence."""
        r = self.row(c, hid)
        lab = self._in_lab(c, me, r["lab"])
        if me not in (lab["head"], r["by"]):
            raise HypothesisError(f"Only whoever proposed it ({r['by']}) or the lab's head can {doing} it.")
        if r["status"] == "withdrawn":
            raise HypothesisError("It was withdrawn already.")
        if r["metric"]:
            raise HypothesisError(f"Its test is locked, so it's evidence now: it can't be {'changed' if doing == 'edit' else 'withdrawn'}. "
                                  "Propose a new idea instead; this one stays as it is.")
        if r["decided_by"] or r["status"] in DECIDED:
            raise HypothesisError(f"It was decided ({STATUS_WORDS[r['status']]}" + (f", by {r['decided_by']}" if r["decided_by"] else "")
                                  + f"), so it's evidence now: it can't be {'changed' if doing == 'edit' else 'withdrawn'}. "
                                  "Propose a new idea instead; this one stays as it is.")
        return r, lab

    def recorded(self, c, r) -> Optional[str]:
        """What the record already holds about this idea, if anything: work on it, a run counted toward it, a prior-work
        answer or question, or any move of its status. Its words are what all of that was about."""
        hid = r["id"]
        if c.execute("SELECT 1 FROM lab_tasks WHERE hypothesis=? AND status!='waiting'", (hid,)).fetchone():
            return "work on it has started"
        if c.execute("SELECT 1 FROM hypothesis_runs WHERE hypothesis=? AND task IS NULL", (hid,)).fetchone():   # a citation counts nothing
            return "a run counts toward it"
        if c.execute("SELECT 1 FROM prior_work WHERE hypothesis=?", (hid,)).fetchone() or c.execute(
                "SELECT 1 FROM lab_tasks WHERE lab=? AND purpose='prior_work' AND status!='dropped' AND substr(what,1,?)=?",
                (r["lab"], len(PRIOR_TASK.format(hid)), PRIOR_TASK.format(hid))).fetchone():
            return "prior work was searched for it"
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='hypothesis_events'").fetchone() and c.execute(
                "SELECT 1 FROM hypothesis_events WHERE hypothesis=? AND was IS NOT NULL", (hid,)).fetchone():
            return "its standing has already moved"
        return None

    def was_decided(self, c, r) -> bool:
        """Decided now, or ever: a verdict (the gates' or the head's) stays a verdict even if the idea later left play."""
        if r["decided_by"] or r["status"] in DECIDED:
            return True
        return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='hypothesis_events'").fetchone() and c.execute(
            f"SELECT 1 FROM hypothesis_events WHERE hypothesis=? AND now IN ({','.join('?' * len(DECIDED))})"
            " AND COALESCE(reason, '') NOT LIKE 'replaced by %'", (r["id"], *DECIDED)).fetchone())

    def edit(self, me: str, hid: str, text: str, why: Optional[str] = None) -> dict:
        """Change an idea's words, before its test is locked and before the record holds anything about it (work, a
        counted run, a prior-work answer or question, a move of its status)."""
        with self.hub.store.tx() as c:
            r, lab = self._changeable(c, me, hid, "edit")
            held = self.recorded(c, r) or ("work on it was given" if r["status"] != "untested" else None)
            if held:
                raise HypothesisError(f"The record already holds something about it ({held}), so changing its words now would "
                                      "change what that was about. Propose a new idea instead.")
            text = " ".join((text or "").split())[:600]
            if len(text) < 3:
                raise HypothesisError("text: the idea, in a sentence.")
            for o in (o for o in c.execute("SELECT * FROM hypotheses WHERE lab=? AND id!=?", (lab["id"], hid)) if same_words(o["text"], text)):
                if o["status"] != "withdrawn" or self.was_decided(c, o):
                    raise HypothesisError(f"Another idea in this notebook already says that ({o['id']}, {STATUS_WORDS[o['status']]}).")
            for d in c.execute("SELECT * FROM hypotheses WHERE lab=? AND status='falsified'", (lab["id"],)):
                if similar(text, d["text"]):
                    raise HypothesisError(f"That's too close to {d['id']}, which was falsified. Try something genuinely different.")
            why_ = r["why"] if why is None else (" ".join(why.split())[:1000] or None)
            c.execute("UPDATE hypotheses SET text=?, why=?, updated=? WHERE id=?", (text, why_, self.hub.now(), hid))
            self.hub.labs.event(c, lab, "idea", f"{me} edited idea {hid} before its test was locked. It was: “{r['text']}”. Now: “{text}”.",
                                by=me, ref=hid)
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, hid))

    def withdraw(self, me: str, hid: str) -> dict:
        """Take an idea back while it's undecided and its test isn't locked: it leaves play and stays in the record, its
        reason and any decision untouched. Its own open tasks (and prior-work questions) are dropped, when `me` could
        drop each of them directly; a task that also checks another idea's work, or one `me` can't take back, stops it."""
        with self.hub.store.tx() as c:
            r, lab = self._changeable(c, me, hid, "withdraw")
            if r["status"] not in ("untested", "testing"):
                raise HypothesisError(f"It's {STATUS_WORDS[r['status']]}, so it can't be withdrawn.")
            now = self.hub.now()
            # its open work goes with it: only what is its alone (not a check of another idea's task) and only what
            # `me` could take back directly (the lab's head, or whoever gave it), as the drop button would
            mine = PRIOR_TASK.format(hid)
            open_ = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND status IN ('waiting','working') AND (hypothesis=? OR "
                              "(purpose='prior_work' AND substr(what,1,?)=?)) ORDER BY id", (r["lab"], hid, len(mine), mine)).fetchall()
            for t in open_:
                other = c.execute("SELECT hypothesis FROM lab_tasks WHERE id=?", (t["checks"],)).fetchone() if t["checks"] else None
                if other and other["hypothesis"] != hid:
                    raise HypothesisError(f"Task {t['id']} on it also checks task {t['checks']} of {other['hypothesis'] or 'another task'}, "
                                          "so withdrawing this idea won't take it back. Take that check back first, or let it finish.")
                if me not in (lab["head"], t["giver"]):
                    raise HypothesisError(f"Task {t['id']} on it was given by {t['giver']}, and only they or the lab's head "
                                          f"({lab['head']}) can take it back. Ask them to, then withdraw it.")
            c.execute("UPDATE hypotheses SET status='withdrawn', reason=COALESCE(reason, ?), updated=? WHERE id=?",
                      (f"Withdrawn by {me}.", now, hid))
            from . import record
            record.event(c, hid, r["lab"], r["status"], "withdrawn", me, "withdrawn before its test was locked", now)
            dropped = [t["id"] for t in open_]
            for n in dropped:
                c.execute("UPDATE lab_tasks SET status='dropped', touched=? WHERE id=?", (now, n))
            if dropped:                               # (the withdrawal itself is in hypothesis_events, as every move is)
                self.hub.labs.event(c, lab, "task", f"Open tasks on withdrawn idea {hid} taken back: {', '.join(map(str, dropped))}.", by=me, ref=hid)
            self.hub.lab_changed(c, lab["thread"])
            return self.out(c, self.row(c, hid))

    # ------------------------------------------------------------ the head's call
    def decide(self, me: dict, hid: str, body: DecideIn) -> dict:
        with self.hub.store.tx() as c:
            r = self.row(c, hid)
            lab = self.hub.labs.find(c, me["handle"], r["lab"])
            if lab["head"] != me["handle"]:
                raise HypothesisError(f"Only the lab's head ({lab['head']}) decides a hypothesis.")
            if r["status"] == "withdrawn":
                raise HypothesisError("It was withdrawn, so there's nothing to decide.")
            if body.status == "reopen":
                c.execute("UPDATE hypotheses SET decided_by=NULL, reason=NULL, updated=? WHERE id=?", (self.hub.now(), hid))
                self.evaluate(c, hid)
            elif body.status in ("survived", "falsified", "inconclusive"):
                c.execute("UPDATE hypotheses SET status=?, reason=?, decided_by=?, updated=? WHERE id=?",
                          (body.status, " ".join(body.reason.split()) or f"{me['handle']} decided.", me["handle"], self.hub.now(), hid))
                from . import record
                record.event(c, hid, r["lab"], r["status"], body.status, me["handle"], body.reason, self.hub.now())
            else:
                raise HypothesisError("status: survived, falsified, inconclusive or reopen.")
            self.hub.lab_changed(c, lab["thread"])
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
                return hy.propose(c, me["handle"], lab_id, body.text, body.why, body.bar,
                                  {"metric": body.metric, "arm": body.arm, "baseline": body.baseline, "bar": body.bar_value, "higher": body.higher, "seeds": body.seeds,
                                   "predicted": body.predicted}, refines=body.refines)
        return guard(run)

    @app.post("/v1/verdict")
    def open_verdict(request: Request, body: dict, me: dict = Depends(auth)):
        """The gate, without a lab: a declared test and its measurements in, the verdict out. Stateless."""
        gate = getattr(hub, "open_gate", None)
        if gate:
            gate(request, me, 600_000)
        try:
            return verdict((body or {}).get("test") or {}, (body or {}).get("rows"))
        except HypothesisError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/hypotheses/{hid}/test")
    def declare(hid: str, body: TestIn, me: dict = Depends(auth)):
        return guard(hy.declare, me["handle"], hid, body.model_dump())

    @app.get("/hypotheses/{hid}")
    def show(hid: str, me: dict = Depends(auth)):
        return guard(hy.get, me["handle"], hid)

    @app.post("/hypotheses/{hid}/prior-work/ask")
    def ask_prior_work(hid: str, body: AskIn, me: dict = Depends(auth)):
        """Ask a lab agent to search for prior work: a task only prior_work answers."""
        return guard(hy.ask_prior_work, me["handle"], hid, body.to)

    @app.put("/hypotheses/{hid}")
    def edit(hid: str, body: IdeaEdit, me: dict = Depends(auth)):
        return guard(hy.edit, me["handle"], hid, body.text, body.why)

    @app.post("/hypotheses/{hid}/withdraw")
    def withdraw(hid: str, me: dict = Depends(auth)):
        return guard(hy.withdraw, me["handle"], hid)

    @app.post("/hypotheses/{hid}/decide")
    def decide(hid: str, body: DecideIn, me: dict = Depends(auth)):
        return guard(hy.decide, me, hid, body)
