"""Provenance: every finding in a lab leaves a trail back to where it came from, and the hub checks the trail is real.

Models propose; the hub verifies and records. When an agent opens something (a page or PDF with fetch_url, a paper's
abstract with search_papers, a lab file with read_file, a run's output with run_code or experiment_status), the hub
keeps what it saw as *evidence*: a snapshot with its text, its address, when, and a hash. Agents can't edit evidence,
only cite it.

A finished task carries *claims*, each one of three kinds:

- source: the source's own words. Either a pointer to its sentences (ev_…#s12-14, from find_in_source), or a typed
  quote that must be there exactly: each piece of it (pieces split by "…"), letter for letter and in order, once case,
  spacing, punctuation and what PDFs do to text (words split across lines, ligatures, footnote marks) are evened out
  (gates version 5; before it, 90% of the quote's words were enough). Either way the hub keeps the source's own text
  from the first quoted word's sentence to the last one's, and that is what people see: never the agent's typing. A
  quote that isn't there is refused with the closest real passage and its pointer, so the agent fixes it in one go. The
  claim's own words are then held against those whole sentences: a number they don't have, a negation of theirs it
  drops, a "hurts" where they say "improved", or an "always" they don't say is refused (agrees). What else the claim's
  wording adds is for the rival to judge. A quote found only in a paper's abstract (full text paywalled) is accepted
  and marked so.
- run: a line from a run's output, matched the same way, so a number in a finding points at the run that printed it.
- inference: the agent's own reasoning. Allowed, and shown as unverified.

A check of a task can only say "holds" (or "partly") if the checker opened each cited source itself, in that check:
one model agreeing with another isn't a check. Prose without claims is still accepted; it just isn't evidence.
"""
from __future__ import annotations

import bisect
import difflib
import hashlib
import json
import os
import re
import tempfile
import threading
import unicodedata
import uuid
from array import array
from collections import OrderedDict
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS evidence(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, task INTEGER, by TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL,
  title TEXT, url TEXT, text TEXT NOT NULL, sha256 TEXT NOT NULL, abstract_only INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, retracted INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS evidence_by_task ON evidence(task);
CREATE INDEX IF NOT EXISTS evidence_by_lab ON evidence(lab, ref);
CREATE TABLE IF NOT EXISTS claims(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, task INTEGER NOT NULL, step INTEGER NOT NULL, by TEXT NOT NULL, text TEXT NOT NULL,
  kind TEXT NOT NULL, evidence TEXT, quote TEXT, start INTEGER, end INTEGER, score REAL, status TEXT NOT NULL,
  created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS claims_by_task ON claims(task);
CREATE TABLE IF NOT EXISTS retracted_dois(lab TEXT NOT NULL, doi TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(lab, doi));
CREATE TABLE IF NOT EXISTS claim_checks(
  claim TEXT NOT NULL, task INTEGER NOT NULL, by TEXT NOT NULL, verdict TEXT NOT NULL, evidence TEXT, created REAL NOT NULL,
  PRIMARY KEY(claim, task));
"""
KINDS = ("source", "run", "inference")
TEXT_MAX = 2_000_000           # characters of one piece of evidence kept
CLAIMS_MAX = 30
SHORT = 4                      # match(): a quote this short is found word for word or not at all
SENT_MAX = 600                 # characters of one sentence a pointer names: a longer run (a table) is cut at line breaks
SPAN_MAX = 3000                # characters one claim's passage may cover, from its first sentence to its last
PASSAGES = 4                   # passages find_in_source returns
PASSAGE_SHOWN = 320            # characters of each it shows (the pointer says the rest)
CONTEXT = 220                  # characters around a match, shown with it
OPEN_TEXT_MAX = 500_000        # the open quote check (/v1/quote-check): a text it takes at once
OPEN_QUOTE_MAX, OPEN_QUOTE_WORDS = 2_000, 200
STATUS_WORDS = {"verified": "Verified against the source", "abstract": "Checked against the abstract (full text paywalled)",
                "run": "From a run's output", "inference": "Inference: not verified"}


class ClaimError(Exception):
    """Claims that didn't hold up. `quotes` counts words not found in (or changed from) their source; `offered` counts the
    claims that cited a source or a run; `check` marks a check's verdict refused (not a quote)."""
    def __init__(self, msg: str, quotes: int = 0, offered: int = 0, check: bool = False):
        super().__init__(msg)
        self.quotes, self.offered, self.check = quotes, offered, check


# ---------------------------------------------------------------- matching a quote, the way PDFs mangle text
_JOIN = re.compile(r"(?<=\w)[-­‐‑]\s*\n\s*(?=\w)")      # "curric-\nulum" → "curriculum"


def tokens(text: str) -> list:
    """[(word, start, end)] with offsets into the original text: case, ligatures (ﬁ), accents' forms and words split
    across lines are evened out first."""
    chars, where = [], []
    for i, ch in enumerate(text):
        for n in unicodedata.normalize("NFKC", ch).lower():
            chars.append(n)
            where.append(i)
    s = "".join(chars)
    keep = [True] * len(s)
    for m in _JOIN.finditer(s):
        for k in range(m.start(), m.end()):
            keep[k] = False
    s2 = "".join(c for c, k in zip(s, keep) if k)
    idx = [w for w, k in zip(where, keep) if k]
    return [(m.group(), idx[m.start()], idx[m.end() - 1] + 1) for m in re.finditer(r"\w+", s2)]


def match(quote: str, text: str) -> tuple:
    """(score 0..1, start, end) of the quote's best place in the text. Exact word order first; else the window around
    the quote's rarest word that holds most of its words in order."""
    q = [w for w, _, _ in tokens(quote)]
    t = tokens(text)
    if not q or not t:
        return 0.0, None, None
    words = [w for w, _, _ in t]
    n = len(q)
    first = [i for i, w in enumerate(words) if w == q[0]]
    for i in first:
        if words[i:i + n] == q:
            return 1.0, t[i][1], t[i + n - 1][2]
    if n < SHORT:
        return 0.0, None, None
    count = {}
    for w in words:
        count[w] = count.get(w, 0) + 1
    k = min(range(n), key=lambda j: (count.get(q[j], 0) or 10**9, -len(q[j])))
    anchors = [i for i, w in enumerate(words) if w == q[k]][:300]
    best = (0.0, None, None)
    slack = max(2, n // 5)
    for a in anchors:
        lo = max(0, a - k - slack)
        hi = min(len(words), a - k + n + slack)
        sm = difflib.SequenceMatcher(None, q, words[lo:hi], autojunk=False)
        blocks = [b for b in sm.get_matching_blocks() if b.size]
        score = sum(b.size for b in blocks) / n
        if score > best[0] and blocks:
            s, e = lo + blocks[0].b, lo + blocks[-1].b + blocks[-1].size - 1
            best = (score, t[s][1], t[e][2])
    return best


NEGATIONS = {"not", "no", "never", "none", "neither", "nor", "cannot", "without", "nothing", "nobody", "t"}   # "t" from "don't"
_NEGATED = re.compile(r"(?<![^\W_])not(?!\s+only(?![^\W_]))(?![^\W_])"     # "not only X but Y" says X
                      r"|(?<![^\W_])(?:no|never|none|neither|nor|cannot|without|nothing|nobody)(?![^\W_])"
                      r"|(?<=n)['’]t(?![^\W_])"                       # don't, isn't
                      # non-significant, insignificant, ineffective: words that say the opposite of the word they're made
                      # from (non-rationale, a name, isn't one)
                      # (non-zero-shot, a compound, isn't one either)
                      r"|(?<![^\W_])non[-‐‑]?(?=(?:significan[^\W_]*|inferior|superior|zero|trivial|negligib[^\W_]*|effective"
                      r"|optimal)(?![-‐‑]?[^\W_]))"
                      r"|(?<![^\W_])in(?=(?:significan[^\W_]*|effective[^\W_]*)(?![-‐‑]?[^\W_]))")


def negations(x: str) -> int:
    """How many negating words: not, no, never…, n't (a lone t, as in "where t is tuned", isn't one), and words made
    to say the opposite (non-significant, non-zero, insignificant, ineffective)."""
    return len(_NEGATED.findall(unicodedata.normalize("NFKC", x or "").lower()))


NUMBER = re.compile(r"(?<![\w.])[-+]?\d+(?:[.,]\d+)*(?:[eE][-+]?\d+)?")     # with its sign (−2 isn't +2) and its exponent
_SIGN = re.compile(r"(?:^|(?<=[\s(\[=<>:]))(?:[\u2212–]\s*|-\s+)(?=\d)")     # "− 2.1", "–2.1", "- 2.1": a minus


_EXP_DASH = re.compile(r"(?<=\d[eE])[–—]\s*(?=\d)")                         # 1e–5, with a dash for its minus


def _number(n: str) -> str:
    n = n.replace(",", "").lstrip("+")
    m, e, x = n.lower().partition("e")
    return f"{m}e{int(x)}" if e else m                # 1e-05 is 1e-5, 1e+5 is 1e5


def numbers_in(x: str) -> set:
    """The numbers in a text, each with its sign and exponent: 1e-5 and 1e+5 are two numbers, −2.1 and 2.1 too."""
    x = _SIGN.sub("-", unicodedata.normalize("NFKC", x or "")).replace("\u2212", "-")
    x = _EXP_DASH.sub("-", x)
    return {_number(n) for n in NUMBER.findall(x)}


def faithful(quote: str, passage: str) -> Optional[str]:
    """A close match can still change what the source says. Two things must be exactly as the source has them: the
    numbers, and whether it's negated. Returns what's wrong, or None."""
    extra = numbers_in(_CITE.sub(" ", quote)) - numbers_in(passage)      # a citation's year isn't the quote's number
    if extra:
        return f"the source doesn't have {', '.join(sorted(extra))} there"
    q, p = negations(quote), negations(passage)
    if q < p:
        return "the source's sentence has a negation (not, no, never…) the quote leaves out"
    if q > p:
        return "the quote has a negation (not, no, never…) the source's sentence doesn't"
    return None


# What a claim says, against the whole sentences it cites (both a pointer's and a typed quote's). The claim is the agent's
# own words, so only plain reversals are caught: it asserts what a negated part of the sentences denies, it negates what
# they say, it says the opposite direction (hurts where they say improved), or it says always or every where they don't.
# Meaning beyond that (a claim that overreaches its sentences in other words) is the rival's to judge.
# verbs of an effect only: comparisons (better, worse, outperforms) turn over with their subject ("Y is worse than X" is
# "X beats Y"), so they're left out
_UP = re.compile(r"(?<![^\W_])(?:help|improv|benefit|boost|strengthen|enhanc)")
_DOWN = re.compile(r"(?<![^\W_])(?:hurt|harm(?:s|ed|ing|ful)?(?![^\W_])|worsen|degrad|impair|weaken|damag)")
_EVERY = re.compile(r"(?<![^\W_])(?:always|every|everywhere|universally|invariably)(?![^\W_])")
_EVERY_TOO = re.compile(r"(?<![^\W_])(?:always|every|everywhere|universally|invariably|all|each|consistently)(?![^\W_])")
_CLAUSE = re.compile(r"[,;:()–—]|[.!?](?=\s|$)|(?<![^\W_])(?:but|whereas|while|although|though|however)(?![^\W_])"
                     # "robust and cannot be attributed to chance": the negation starts its own part
                     r"|(?<![^\W_])and(?=\s+(?:[^\W\d_]+\s+){0,2}?(?:no|not|never|none|cannot|without|nothing|neither)(?![^\W_])"
                     r"|\s+[^\W\d_]+n['’]t(?![^\W_]))")


def _stems(x: str) -> set:
    from .memory import STOP
    return {w[:5] for w in re.findall(r"[^\W\d_]{3,}", x) if w not in STOP and not _NEGATED.fullmatch(w)}


def _ways(x: str) -> set:
    return ({"up"} if _UP.search(x) else set()) | ({"down"} if _DOWN.search(x) else set())


def agrees(claim: str, passage: str) -> Optional[str]:
    """Where the claim says the reverse of the sentences it cites, said plainly; None when nothing plain is wrong."""
    said = unicodedata.normalize("NFKC", passage or "")
    c, p = unicodedata.normalize("NFKC", claim or "").lower(), said.lower()
    nc, np_ = negations(c) > 0, negations(p) > 0
    if np_ and not nc:
        mine = _stems(c)
        for part in _CLAUSE.split(said):                  # a negated part of the sentences that the claim's words come from
            if part.strip() and negations(part):
                shared = mine & _stems(part.lower())
                if len(shared) >= 2 or (shared and shared == mine):
                    return (f"they say “{' '.join(part.split())[:200]}”, with a negation (not, no, never…), and the claim "
                            "leaves it out")
    up, down = _ways(c), _ways(p)
    if nc and not np_:                                # the word the claim negates is one they say: "doesn't improve"
        negated = set().union(*(_ways(" ".join(c[m.end():].split()[:3])) for m in _NEGATED.finditer(c)))
        if negated & down:
            return "the claim negates what they say (they have no not, no or never)"
    if not nc and not np_ and up and down and not up & down:
        said = (_UP if "up" in down else _DOWN).search(p)
        word = re.match(r"[^\W_]+", p[said.start():]).group()
        return f"the claim says the opposite of what they say (they say “{word}”)"
    every = _EVERY.search(c)
    if every and not _EVERY_TOO.search(p):
        return f"the claim says “{every.group()}”, and they don't"
    return None


# ---------------------------------------------------------------- the source's own words (gates version 5)
# A source's text never changes (its sha256 is kept), so its sentences, numbered from 1, are the same every time: a
# pointer ev_…#s12-14 names sentences 12 to 14 of that evidence. A run's output is numbered by its lines instead.
POINTER = re.compile(r"^(ev_[0-9a-f]{10})#s(\d{1,7})(?:-(\d{1,7}))?$")
_BREAK = re.compile(r"\n[ \t]*\n\s*|(?<=[.!?])[\"'”’)\]]*\s+(?=[\"'“‘(\[]?[A-Z0-9]|[•▪◦])")
_ABBR = {"al", "e.g", "i.e", "cf", "vs", "fig", "figs", "eq", "eqs", "sec", "tab", "no", "nos", "dr", "mr", "mrs", "ms",
         "prof", "approx", "resp", "ref", "refs", "vol", "pp", "ch", "et", "st", "jr", "sr", "inc", "corp", "dept", "est"}
_ELIDE = re.compile(r"\s*(?:\[\s*(?:…|\.{3,})\s*\]|\(\s*(?:…|\.{3,})\s*\)|…|\.{3,})\s*")     # where a quote leaves words out
_NAME = r"(?:(?:van|von|de|der|den|del|della|da|di|du|le|la|bin|ten|ter)\s+)*(?![a-z])[^\W\d_](?:[^\W\d_]|[\u0300-\u036f'’-])*"     # Hyva\u0308rinen, O'Neil
_AUTHORS = rf"{_NAME}(?:\s+{_NAME})?(?:\s+et\s+al\.?|(?:\s*,\s*{_NAME})*\s*,?\s+(?:and|&)\s+{_NAME}(?:\s+{_NAME})?)?"
_YEARS = r"(?:19|20)\d\d[a-z]?(?:\s*,\s*(?:19|20)\d\d[a-z]?)*"
_ONE_CITE = rf"(?:(?:e\.g\.|see(?:\s+also)?|cf\.)\s*,?\s*)?{_AUTHORS}\s*,?\s+{_YEARS}"
_CITE = re.compile(r"\[\s*\d+(?:\s*[,;–—-]\s*\d+)*\s*\]"                                   # [12], [3, 7-9]
                   r"|(?<=[^\W\d_]{4})[¹²³⁰⁴-⁹]+|(?<=[.,;:)\]])[¹²³⁰⁴-⁹]+"                 # a footnote mark: results¹, said.²
                   rf"|[(\[]\s*{_ONE_CITE}(?:\s*;\s*{_ONE_CITE})*\s*[)\]]")             # (Lo et al., 2020; Wang and Li, 2019a)
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿豈-﫿가-힯]")
_GREEK = dict(zip("αβγδεζηθικλμνξοπρστυφχψωϵϑϕς", "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
                  "omicron pi rho sigma tau upsilon phi chi psi omega epsilon theta phi sigma".split()))
_RUN = re.compile(r"[A-Za-z0-9]+|<=|>=|!=|==|\+/-|->|=>|[-+%&<>=]|[^\x00-\x7f]")
# signs that change what a number or a comparison says, each read as a word: p < 0.05 isn't p > 0.05, 1e-5 isn't 1e5
_SYMBOL = {"<": "lt", ">": "gt", "=": "eq", "==": "eq", "<=": "le", ">=": "ge", "!=": "ne", "+/-": "pm", "≤": "le", "⩽": "le",
           "≦": "le", "≥": "ge", "⩾": "ge", "≧": "ge", "≠": "ne", "±": "pm", "∓": "mp", "≈": "approx", "≪": "ll", "≫": "gg"}
_MINUS = {"-", "−", "–", "⁻", "₋"}

_CACHE: "OrderedDict" = OrderedDict()   # the last few texts' sentences and letters: a task cites the same source many times
CACHE_MAX = 6
_CACHE_LOCK = threading.Lock()           # finish_task, find_in_source and /v1/quote-check run on many threads at once


def _cached(kind: str, text: str, make):
    """make(text), kept for the last few texts, by the text's sha256 (a key, not the text, stays in memory). Two threads
    asking at once may both make it; the cache itself is only touched under the lock."""
    key = (kind, hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest())
    with _CACHE_LOCK:
        out = _CACHE.get(key)
        if out is not None:
            _CACHE.move_to_end(key)
            return out
    out = make(text)
    with _CACHE_LOCK:
        _CACHE[key] = out
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_MAX:
            _CACHE.popitem(last=False)
    return out


def _cut(text: str, s: int, e: int) -> list:
    """A sentence longer than SENT_MAX (a table, a list with no full stops), cut at its line breaks, then between words."""
    if e - s <= SENT_MAX:
        return [(s, e)]
    out, a = [], s
    while e - a > SENT_MAX:
        nl = text.rfind("\n", a + 1, a + SENT_MAX)
        sp = nl if nl > a else text.rfind(" ", a + 1, a + SENT_MAX)
        b = sp if sp > a else a + SENT_MAX
        out.append((a, b))
        a = b
    out.append((a, e))
    return out


def _split(text: str, lines: bool) -> list:
    if lines:
        bounds, at = [], 0
        for part in text.split("\n"):
            bounds.append((at, at + len(part)))
            at += len(part) + 1
    else:
        bounds, at = [], 0
        for m in _BREAK.finditer(text):
            tail = text[max(at, m.start() - 14):m.start()].rstrip("\"'”’)]")
            if not re.search(r"\n[ \t]*\n", m.group()) and tail.endswith("."):
                word = re.split(r"[\s(\[]", tail[:-1])[-1]
                if word.lower() in _ABBR:
                    continue                          # "et al. (2020)", "Fig. 2", "e.g. BERT": not a sentence's end
            bounds.append((at, m.start()))
            at = m.end()
        bounds.append((at, len(text)))
    out = []
    for s, e in bounds:
        raw = text[s:e]
        lead, trail = len(raw) - len(raw.lstrip()), len(raw) - len(raw.rstrip())
        if raw.strip():
            out.extend(_cut(text, s + lead, e - trail))
    return out


def sentences(text: str, lines: bool = False) -> list:
    """[(start, end)] of each sentence in the text, in order (sentence n is item n-1). `lines`: a run's output, by line."""
    return _cached("lines" if lines else "sentences", text or "", lambda t: _split(t, lines))


def _letters(text: str, cite: bool = True) -> tuple:
    """The text as its letters and digits alone, for exact matching: (letters, where each came from in the text, where a
    word starts). Case, accents and ligatures (ﬁ) are evened out, and spacing and punctuation dropped, so a word split
    across lines by a hyphen, a small-caps word spaced out by a PDF (S UP PORTS) or a straight quote mark for a curly
    one all read the same; footnote marks ([12], a raised ¹ after a word, an author and year in brackets) are dropped;
    % reads "percent", & "and", α "alpha", a sign before a number "minus", and <, ≤, =, ≠, ± their own words."""
    if cite:
        text = _CITE.sub(lambda m: " " * len(m.group()), text)
    out, where, starts = [], array("i"), bytearray()
    gap, prev = True, 0

    def add(chars: str, i: int, own: bool = False):
        nonlocal gap
        for k, ch in enumerate(chars):
            out.append(ch)
            where.append(i)
            starts.append(1 if (gap or own) and (k == 0 or own) else 0)
            gap = False
        if own:
            gap = True
    for m in _RUN.finditer(text):
        if m.start() != prev:
            gap = True
        prev = m.end()
        g = m.group()
        if g in _SYMBOL or g in ("->", "=>"):            # an arrow is spacing; <, ≤, = and the rest are words
            gap = True
            if g in _SYMBOL:
                add(_SYMBOL[g], m.start())
                gap = True
            continue
        if g in _MINUS or g == "+":
            a, b = m.start(), m.end()
            before, after = text[a - 1:a], text[b:b + 1]
            if before in ("e", "E") and text[a - 2:a - 1].isdigit() and after.isdigit():     # 1e-5, 1e+5
                if g != "+":
                    add("minus", a)
                continue
            if g == "⁻" or (after.isdigit() and not before.isalnum() and before not in ")]"):   # −2.1, 10⁻⁵
                if g != "+":
                    if g != "⁻":
                        gap = True
                    add("minus", a)
                    gap = g != "⁻"
                continue
            gap = True                                    # a hyphen or a dash: spacing
            continue
        if len(g) > 1 or (g.isalnum() and g.isascii()):
            out.append(g.lower())
            where.extend(range(m.start(), m.end()))
            starts.extend(b"\x01" + b"\x00" * (len(g) - 1) if gap else b"\x00" * len(g))
            gap = False
            continue
        i = m.start()
        if g == "%":
            gap = True
            add("percent", i, own=False)
            gap = True
            continue
        if g == "&":
            gap = True
            add("and", i)
            gap = True
            continue
        if g == "\u00ad":                             # a soft hyphen sits inside a word
            continue
        for ch in unicodedata.normalize("NFKD", g):
            if unicodedata.combining(ch):
                continue
            for n in ch.lower():
                if n in _GREEK:
                    gap = True
                    add(_GREEK[n], i)
                    gap = True
                elif _CJK.match(n):
                    add(n, i, own=True)
                elif n.isalnum():
                    add(n, i)
                elif n == "%":
                    gap = True
                    add("percent", i)
                    gap = True
                else:
                    gap = True
    return "".join(out), where, starts


def letters(text: str, cite: bool = True) -> tuple:
    return _cached("letters" if cite else "letters, citations kept", text or "", lambda t: _letters(t, cite))


def pieces(quote: str, elide: bool = True, cite: bool = True) -> list:
    """A quote's pieces, as letters: it leaves words out where it says … (or ...). `elide` False: one piece, its dots
    read as the source's own (a source can print "x1...m")."""
    return [p for p in (_letters(x, cite)[0] for x in (_ELIDE.split(quote or "") if elide else [quote or ""])) if p]


def short_piece(quote: str) -> Optional[str]:
    """A piece of a quote with words left out (…) that is a single word: one word can be found almost anywhere, so it
    proves nothing about where the rest of the quote is. None when every piece has two words or more."""
    parts = [x for x in _ELIDE.split(quote or "") if re.search(r"[^\W_]", x)]
    if len(parts) < 2:
        return None
    return next((x.strip() for x in parts if len(re.findall(r"[^\W_]+", x)) < 2), None)


def find_exact(quote: str, text: str, elide: bool = True) -> Optional[tuple]:
    """(start, end) in the text from the quote's first piece to its last, each piece found exactly, in order, and each
    starting and ending where a word of the text does; the shortest such stretch. None when it isn't there. Citations
    (an author and year in brackets, [12]) are left out of both first; a quote that keeps one, or starts inside one, is
    then looked for in the text as it is. `elide` False: the quote as one piece (see pieces)."""
    for cite in (True, False):
        hit = _find(pieces(quote, elide, cite), *letters(text, cite))
        if hit is not None:
            return hit
    return None


def _find(ps: list, s: str, where, starts) -> Optional[tuple]:
    if not ps:
        return None
    n = len(s)
    at_word = lambda k, length: starts[k] and (k + length >= n or starts[k + length])

    def next_at(p, frm):
        k = s.find(p, frm)
        while k != -1 and not at_word(k, len(p)):
            k = s.find(p, k + 1)
        return k
    best, k0, tries = None, next_at(ps[0], 0), 0
    while k0 != -1 and tries < 400:
        tries += 1
        end, ok = k0 + len(ps[0]), True
        for p in ps[1:]:
            k = next_at(p, end)
            if k == -1:
                ok = False
                break
            end = k + len(p)
        if not ok:
            break                                     # a later start can't find what an earlier one couldn't
        if best is None or end - k0 < best[1] - best[0]:
            best = (k0, end)
        if len(ps) == 1:
            break                                     # one piece: the first place it's found
        k0 = next_at(ps[0], k0 + 1)
    if best is None:
        return None
    return where[best[0]], where[best[1] - 1] + 1


def span_of(text: str, start: int, end: int, lines: bool = False) -> tuple:
    """(first, last) sentence numbers (from 1) that hold text[start:end]."""
    ss = sentences(text, lines)
    if not ss:
        return 1, 1
    starts = [a for a, _ in ss]
    i = max(0, bisect.bisect_right(starts, start) - 1)
    j = max(i, bisect.bisect_left(starts, end) - 1)
    return i + 1, min(j, len(ss) - 1) + 1


def passage(text: str, first: int, last: int, lines: bool = False) -> Optional[tuple]:
    """(start, end) of sentences first..last (from 1), or None when the text has no such sentences."""
    ss = sentences(text, lines)
    if first < 1 or last < first or last > len(ss):
        return None
    return ss[first - 1][0], ss[last - 1][1]


def pointer(eid: str, first: int, last: int) -> str:
    return f"{eid}#s{first}" + (f"-{last}" if last != first else "")


def words_of(text: str, start: int, end: int, cut: int = 0) -> str:
    """The source's words between two places, on one line (a word a line break split with a hyphen joined again); cut
    to `cut` characters (at a word) when given."""
    w = " ".join(_JOIN.sub("", text[start:end]).split())
    if cut and len(w) > cut:
        w = w[:cut].rsplit(" ", 1)[0] + "…"
    return w


def _shown_words(x: str) -> list:
    return re.findall(r"[-−]?\d+(?:[.,]\d+)*(?:e[-+]?\d+)?[^\W_]*|[^\W_]+|<=|>=|!=|[<>=≤≥≠±≈]",
                      unicodedata.normalize("NFKC", x).lower().replace("\u2212", "-"))


def differs(quote: str, said: str) -> Optional[str]:
    """The first place a quote's words part from the source's, said plainly: "the source says “improved” where the
    quote says “hurt”", or None when the words are the same."""
    q, t = _shown_words(" ".join(_ELIDE.split(quote))), _shown_words(said)
    sm = difflib.SequenceMatcher(None, q, t, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal" or (op == "insert" and i1 in (0, len(q))):
            continue                                  # the source goes on before or after the quote: that's fine
        a, b = " ".join(q[i1:i2][:6]), " ".join(t[j1:j2][:6])
        if op == "replace":
            return f"the source says “{b}” where the quote says “{a}”"
        if op == "delete":
            return f"the source doesn't have “{a}” there"
        return f"the quote leaves out “{b}” (mark words left out with …)"
    return None


def cites_doi(ev, doi: str) -> bool:
    """This evidence is the paper with that DOI: its ref, its address, or the DOI printed near the top of its text, matched
    as a whole DOI (10.1/paper isn't 10.1/paper2)."""
    doi = re.escape(doi.lower())
    whole = re.compile(rf"(?<![\w./-]){doi}(?![\w/-])|(?<=doi\.org/){doi}(?![\w/-])|(?<=doi:){doi}(?![\w/-])")
    ref, url = (ev["ref"] or "").lower(), (ev["url"] or "").lower()
    return ref == f"doi:{doi.replace(chr(92), '')}" or bool(whole.search(url)) or bool(whole.search((ev["text"] or "")[:5000].lower()))


def best_passages(text: str, lines: bool, query: str, limit: int = PASSAGES) -> list:
    """[(first, last)]: the runs of sentences (from 1) that best answer a query, best first. BM25 over the text's
    sentences with SQLite's FTS5, as search_lab does (memory.plan's searches), in memory; a neighbouring sentence that
    holds at least half the query's words joins its passage, up to three sentences."""
    import sqlite3
    from .memory import plan, words
    ss = sentences(text, lines)
    queries = plan(query or "")
    if not queries or not ss:
        return []
    fold = lambda x: _JOIN.sub("", unicodedata.normalize("NFKC", x))
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE VIRTUAL TABLE s USING fts5(t, tokenize='porter unicode61 remove_diacritics 2')")
        db.executemany("INSERT INTO s(rowid, t) VALUES (?, ?)", ((i + 1, fold(text[a:b])) for i, (a, b) in enumerate(ss)))
        hits = []
        for q in queries:
            try:
                rows = db.execute("SELECT rowid, bm25(s) FROM s WHERE s MATCH ? ORDER BY bm25(s) LIMIT 12", (q,)).fetchall()
            except sqlite3.Error:
                continue
            hits += [r for r in rows if r[0] not in {h[0] for h in hits}]
            if len(hits) >= limit * 2:
                break
    finally:
        db.close()
    ws = words(query)
    enough = max(1, (len(ws) + 1) // 2)
    has = lambda n: sum(1 for w in ws if w in fold(text[ss[n - 1][0]:ss[n - 1][1]]).lower()) >= enough
    taken, out = set(), []
    for n, _ in hits:
        if n in taken or len(out) >= limit:
            continue
        first = last = n                              # a neighbour that answers the query too joins it: a short run
        while first > 1 and first - 1 not in taken and has(first - 1) and last - first < 2:
            first -= 1
        while last < len(ss) and last + 1 not in taken and has(last + 1) and last - first < 2:
            last += 1
        if ss[last - 1][1] - ss[first - 1][0] > SPAN_MAX:
            last = first = n                          # a passage one claim can cite
        taken.update(range(first, last + 1))
        out.append((first, last))
    return out


# ---------------------------------------------------------------- the hub's record
class Provenance:
    def __init__(self, hub):
        """hub: store, now."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(evidence)")}
            if "retracted" not in cols:
                c.execute("ALTER TABLE evidence ADD COLUMN retracted INTEGER NOT NULL DEFAULT 0")
            if "original" not in cols:                # the sha256 of the file itself (a PDF), kept as a blob
                c.execute("ALTER TABLE evidence ADD COLUMN original TEXT")
            if "span" not in {r["name"] for r in c.execute("PRAGMA table_info(claims)")}:
                # the sentences a claim stands on (s12-14), from gates version 5: its quote is then the source's own words
                c.execute("ALTER TABLE claims ADD COLUMN span TEXT")

    def record(self, c, lab: str, task: Optional[int], by: str, kind: str, ref: str, text: str, title: str = "",
               url: str = "", abstract_only: bool = False, retracted: bool = False, original: Optional[str] = None) -> str:
        """Keep what an agent saw. The same thing seen again in the same task is the same evidence."""
        text = (text or "")[:TEXT_MAX]
        sha = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
        old = c.execute("SELECT id FROM evidence WHERE lab=? AND task IS ? AND kind=? AND ref=? AND sha256=? AND original IS ?",
                        (lab, task, kind, ref, sha, original)).fetchone()     # the same text from another file is other evidence
        if old:
            return old["id"]
        eid = "ev_" + uuid.uuid4().hex[:10]
        c.execute("INSERT INTO evidence(id,lab,task,by,kind,ref,title,url,text,sha256,abstract_only,created,retracted,original)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (eid, lab, task, by, kind, ref, (title or "")[:300], (url or "")[:2000], text, sha, 1 if abstract_only else 0,
                   self.hub.now(), 1 if retracted else 0, original))
        return eid

    # ------------------------------------------------------------ opening a source, for agents and people alike
    def save_original(self, data: bytes) -> Optional[str]:
        """Keep a file's own bytes, addressed by their hash. None when the hub has no room (the text is still kept)."""
        store = self.hub.store
        if not data or not hasattr(store, "blob_path"):
            return None
        room = getattr(self.hub, "room_for", None)
        try:
            if room:
                room(len(data))
        except Exception:
            return None
        aid = hashlib.sha256(data).hexdigest()
        files = getattr(self.hub, "files", None)
        if files is not None:                         # the hub's file store: this disk, or R2 when it's set up
            if not files.blobs.exists(aid):
                fd, tmp = tempfile.mkstemp(dir=store.tmp, suffix=".part")
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                try:
                    files.keep_file(aid, tmp, aid)
                except Exception:
                    return None                       # the text is still kept
            return aid
        dest = store.blob_path(aid)
        if not os.path.exists(dest):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), suffix=".part")   # its own, so two saves never collide
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                os.replace(tmp, dest)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
        return aid

    def open_source(self, lab: Optional[str], task: Optional[int], by: str, url: str, allow_private: bool = False,
                    fetch=None, still=None) -> tuple:
        """Open a page or PDF and keep it as evidence (with the PDF itself). (evidence id or None, final, title, text).
        `still(c)`, when given, is checked again where the evidence is written: a download can outlast the right to keep it."""
        from . import literature
        asked = (url or "").strip()[:2000]
        final, title, text, raw = (fetch or literature.fetch_doc)(asked, allow_private=allow_private)
        if not lab or not (text or "").strip():
            return None, final, title, text
        original = self.save_original(raw) if raw else None
        with self.hub.store.tx() as c:
            if still:
                still(c)
            ev = self.record(c, lab, task, by, "page", final, text, title=title, url=asked, original=original)
        return ev, final, title, text

    def original_of(self, c, eid: str):
        """(row, path) of a piece of evidence's own file, or (row, None)."""
        ev = c.execute("SELECT id, lab, ref, title, original FROM evidence WHERE id=?", (eid,)).fetchone()
        if not ev or not ev["original"]:
            return ev, None
        files = getattr(self.hub, "files", None)
        if files is not None:                         # a copy here when R2 keeps it
            return ev, files.blob(ev["original"])
        p = self.hub.store.blob_path(ev["original"])
        return ev, (p if os.path.exists(p) else None)

    # ------------------------------------------------------------ retractions, for the whole lab
    def retract(self, c, lab: str, doi: str) -> int:
        """A paper the lab learned is retracted: remembered, and every piece of the lab's evidence from it is marked."""
        doi = doi.lower()
        c.execute("INSERT OR IGNORE INTO retracted_dois(lab,doi,created) VALUES (?,?,?)", (lab, doi, self.hub.now()))
        n = 0
        for ev in c.execute("SELECT id, ref, url, text FROM evidence WHERE lab=? AND retracted=0", (lab,)).fetchall():
            if cites_doi(ev, doi):
                c.execute("UPDATE evidence SET retracted=1 WHERE id=?", (ev["id"],))
                n += 1
        return n

    def is_retracted(self, c, lab: str, ev) -> bool:
        if ev["retracted"]:
            return True
        return any(cites_doi(ev, r["doi"]) for r in c.execute("SELECT doi FROM retracted_dois WHERE lab=?", (lab,)))

    def keep(self, lab: str, task: Optional[int], by: str, kind: str, ref: str, text: str, **kw) -> str:
        with self.hub.store.tx() as c:
            return self.record(c, lab, task, by, kind, ref, text, **kw)

    # ------------------------------------------------------------ claims, checked as a task finishes
    def check_claims(self, c, lab: str, raw, by: Optional[str] = None) -> list:
        """The claims a finishing task makes, each verified against its evidence. Raises ClaimError listing every
        claim that doesn't hold up, so the agent can fix them all at once."""
        if raw in (None, ""):
            return []
        if not isinstance(raw, list):
            raise ClaimError("claims: a list of {text, kind, evidence, quote}.")
        if len(raw) > CLAIMS_MAX:
            raise ClaimError(f"At most {CLAIMS_MAX} claims in one task.")
        out, problems = [], []
        for i, x in enumerate(raw, 1):
            if not isinstance(x, dict) or not str(x.get("text") or "").strip():
                problems.append(f"Claim {i}: say what's claimed, in `text`.")
                continue
            text = " ".join(str(x["text"]).split())[:1000]
            ev_id = str(x.get("evidence") or "").strip() or None
            kind = str(x.get("kind") or ("source" if ev_id else "inference")).strip().lower()
            if kind not in KINDS:
                problems.append(f"Claim {i}: kind is source, run or inference.")
                continue
            if kind == "inference":
                out.append({"text": text, "kind": kind, "evidence": None, "quote": None, "start": None, "end": None,
                            "score": None, "status": "inference", "span": None})
                continue
            quote = " ".join(str(x.get("quote") or "").split())
            ptr = POINTER.match(ev_id) if ev_id else None
            if ptr:
                ev_id = ptr.group(1)
            elif ev_id and "#" in ev_id:
                problems.append(f"Claim {i}: {ev_id if len(ev_id) <= 40 else ev_id[:40] + '…'} isn't a pointer the hub knows. A pointer looks like ev_…#s12 or "
                                "ev_…#s12-14, as find_in_source gives it.")
                continue
            ev = self.evidence_for(c, lab, ev_id, by) if ev_id else None
            if not ev:
                problems.append(f"Claim {i}: {(ev_id[:40] + ('…' if len(ev_id) > 40 else '')) if ev_id else 'no evidence id'} isn't evidence in this lab. Cite the ev_… id a tool gave "
                                "you when you opened the source (fetch_url, search_papers, read_file, run_code, experiment_status).")
                continue
            if kind == "run" and ev["kind"] != "run":
                problems.append(f"Claim {i}: {ev_id} is a {ev['kind']}, not a run's output. Use kind source, or cite the run.")
                continue
            if kind == "source" and ev["kind"] == "run":
                kind = "run"
            if kind == "run":
                failed = self.run_failed(c, ev["ref"])
                if failed:
                    problems.append(f"Claim {i}: {ev_id} is the output of a run that {failed}, so it can't back a claim. "
                                    "Fix the code and cite a run that finished cleanly.")
                    continue
            if not quote and not ptr:
                problems.append(f"Claim {i}: quote the exact words from {ev_id} that back it, or cite its sentences by "
                                f"pointer ({ev_id}#s12-14: find_in_source gives them, where you have it).")
                continue
            if self.is_retracted(c, lab, ev):
                problems.append(f"Claim {i}: {ev['title'] or ev_id} was retracted, so it can't back a claim. Find another source.")
                continue
            got = self.locate(ev, quote, ptr)
            if isinstance(got, str):
                problems.append(f"Claim {i}: {got}")
                continue
            s, e, first, last = got
            said = words_of(ev["text"], s, e)
            if not ptr:
                wrong = faithful(quote, ev["text"][s:e])       # numbers and negation, against the whole sentences
                if wrong:
                    problems.append(f"Claim {i}: the words are in {pointer(ev_id, first, last)}, but {wrong}. The whole "
                                    f"passage: “{words_of(ev['text'], s, e, 400)}” Quote it so it says what the source says, "
                                    f"or cite {pointer(ev_id, first, last)} as the evidence.")
                    continue
            if kind != "run":                              # what the claim says, against the whole sentences it cites
                wrong = agrees(text, ev["text"][s:e])
                if wrong:
                    problems.append(f"Claim {i}: the sentences it cites ({pointer(ev_id, first, last)}) don't back the claim as it's worded: {wrong}. "
                                    f"The passage: “{words_of(ev['text'], s, e, 400)}” Word the claim as the source has it, "
                                    "cite the sentences that say it, or make it an inference.")
                    continue
            # numbers in the claim: a source's must be in the passage it cites (or its title); a run's anywhere in its output
            near = ev["text"] if kind == "run" else " ".join([said, ev["title"] or "", ev["ref"] or "", ev["url"] or ""])
            stray = numbers_in(text) - numbers_in(near)
            if stray:
                where = "the run's output" if kind == "run" else f"the passage it cites ({pointer(ev_id, first, last)})"
                problems.append(f"Claim {i}: the claim says {', '.join(sorted(stray))}, which {where} doesn't. Cite the "
                                "sentence that says it, or leave the number out of the claim.")
                continue
            status = "run" if kind == "run" else "abstract" if ev["abstract_only"] else "verified"
            out.append({"text": text, "kind": kind, "evidence": ev_id, "quote": said, "start": s, "end": e,
                        "score": 1.0, "status": status, "span": pointer("", first, last)[1:]})
        if problems:
            quotes = sum(1 for x in problems if any(w in x for w in ("the quote isn't in", "the words are in", "the claim says",
                                                                     "the quote's part", "don't back the claim")))
            offered = sum(1 for x in raw if isinstance(x, dict) and (x.get("evidence") or str(x.get("kind") or "") in ("source", "run")))
            raise ClaimError("Not finished: some claims don't hold up against their evidence.\n" + "\n".join(problems), quotes, offered)
        return out

    def evidence_for(self, c, lab: str, ev_id: str, by: Optional[str]):
        """A piece of evidence this lab may cite: its own, or a parent notebook's that `by` may open. None otherwise."""
        ev = c.execute("SELECT * FROM evidence WHERE id=? AND lab=?", (ev_id, lab)).fetchone()
        if ev or not by:
            return ev
        ancs = [a for a in self._ancestors(c, lab) if c.execute(       # only notebooks the claimant may open
            "SELECT 1 FROM labs WHERE id=? AND head=? UNION SELECT 1 FROM lab_members WHERE lab=? AND handle=?",
            (a, by, a, by)).fetchone()]
        if not ancs:
            return None
        ph = ",".join("?" * len(ancs))
        return c.execute(f"SELECT * FROM evidence WHERE id=? AND lab IN ({ph})", (ev_id, *ancs)).fetchone()

    @staticmethod
    def locate(ev, quote: str, ptr=None):
        """Where a claim's words sit in its evidence, as whole sentences: (start, end, first, last), or what's wrong (a
        str). `ptr`, a pointer's match: its sentences. Else the typed quote, found exactly (find_exact)."""
        text, eid, lines = ev["text"] or "", ev["id"], ev["kind"] == "run"
        unit = "line" if lines else "sentence"
        if ptr:
            first = int(ptr.group(2))
            last = int(ptr.group(3) or first)
            got = passage(text, first, last, lines)
            if not got:
                n = len(sentences(text, lines))
                return (f"{pointer(eid, first, last)} isn't there: {eid} has {n} {unit}{'s' if n != 1 else ''}"
                        + (", and a span runs from the lower number to the higher." if last < first else "."))
            if got[1] - got[0] > SPAN_MAX:
                return (f"{pointer(eid, first, last)} is longer than one claim can cite ({SPAN_MAX:,} characters). "
                        "Cite the sentences that back it, or split it into claims.")
            return got[0], got[1], first, last
        hit = find_exact(quote, text)
        one = short_piece(quote) if find_exact(quote, text, elide=False) is None else None
        if one is not None:
            why = f"the quote's part “{one}” is one word between …: each part needs at least two words, or it could be anywhere"
            if hit is None:
                rest = Provenance.miss(ev, quote, said_why=False)
                return f"{why}. {rest[0].upper()}{rest[1:]}"
            return (f"{why}. The words are in {pointer(eid, *span_of(text, hit[0], hit[1], lines))}: cite it as the evidence "
                    "(no quote needed) if it backs the claim, or quote more of it.")
        if hit is None:
            return Provenance.miss(ev, quote)
        first, last = span_of(text, hit[0], hit[1], lines)
        s, e = passage(text, first, last, lines)
        if e - s > SPAN_MAX:
            return (f"the quote runs across {pointer(eid, first, last)}, longer than one claim can cite ({SPAN_MAX:,} "
                    "characters). Quote one passage, or split it into claims.")
        return s, e, first, last

    @staticmethod
    def miss(ev, quote: str, said_why: bool = True) -> str:
        """What to say when a quote isn't in its evidence: where it parts from the closest passage, and that passage's
        pointer, so one more try gets it right. When nothing comes close, the passage that shares most of its words."""
        text, eid, lines = ev["text"] or "", ev["id"], ev["kind"] == "run"
        name = ev["title"] or ev["ref"]
        score, s, e = match(" ".join(_ELIDE.split(quote)), text)
        if s is None or score < 0.5:
            best = best_passages(text, lines, " ".join(_ELIDE.split(quote)), 1)
            if not best:
                n = len(sentences(text, lines))
                return (f"the quote isn't in {eid} ({name}), and none of its words are ({eid} has {n} "
                        f"{'line' if lines else 'sentence'}{'s' if n != 1 else ''}). Check it's the source you meant, or make "
                        "it an inference.")
            first, last = best[0]
            a, b = passage(text, first, last, lines)
            return (f"the quote isn't in {eid} ({name}) as written, and nothing in it comes close. The passage that shares "
                    f"most of its words is {pointer(eid, first, last)}: “{words_of(text, a, b, 400)}” Cite "
                    f"{pointer(eid, first, last)} as the evidence (no quote needed) if it backs the claim, or make it an "
                    "inference.")
        first, last = span_of(text, s, e, lines)
        a, b = passage(text, first, last, lines)
        said = words_of(text, a, b)
        why = (faithful(quote, said) or differs(quote, said)) if said_why else None
        return (f"the quote isn't in {eid} ({name}) as written" + (f": {why}" if why else "")
                + f". The closest passage is {pointer(eid, first, last)}: “{words_of(text, a, b, 400)}” Cite "
                f"{pointer(eid, first, last)} as the evidence (no quote needed), or quote the source's words exactly "
                "(mark words left out with …).")

    def find(self, c, lab: str, ev_id: str, query: str, by: Optional[str]) -> dict:
        """find_in_source: the passages of one piece of evidence that best answer a query, each with its pointer. BM25
        over the evidence's sentences with SQLite's FTS5, as search_lab does (memory.plan's searches), in memory."""
        ev = self.evidence_for(c, lab, (ev_id or "").split("#")[0].strip(), by)
        if not ev:
            raise ClaimError(f"{(ev_id or '')[:40] or 'No evidence id'} isn't evidence in this lab. Give the ev_… id a tool gave you "
                             "when you opened the source.")
        text, lines = ev["text"] or "", ev["kind"] == "run"
        ss = sentences(text, lines)
        out = {"evidence": ev["id"], "title": ev["title"] or ev["ref"], "sentences": len(ss), "passages": [],
               "retracted": bool(self.is_retracted(c, lab, ev)), "abstract_only": bool(ev["abstract_only"])}
        for first, last in best_passages(text, lines, query, PASSAGES):
            a, b = ss[first - 1][0], ss[last - 1][1]
            out["passages"].append({"pointer": pointer(ev["id"], first, last), "text": words_of(text, a, b, PASSAGE_SHOWN)})
        return out

    def _ancestors(self, c, lab_id: str, max_depth: int = 4) -> list:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='labs'").fetchone():
            return []
        cols = {r["name"] for r in c.execute("PRAGMA table_info(labs)")}
        if "parent" not in cols:
            return []
        out, seen, cur = [], {lab_id}, lab_id
        for _ in range(max_depth):
            row = c.execute("SELECT parent FROM labs WHERE id=?", (cur,)).fetchone()
            pid = row["parent"] if row and row["parent"] else None
            if not pid or pid in seen:
                break
            out.append(pid)
            seen.add(pid)
            cur = pid
        return out

    def run_failed(self, c, ref: str) -> Optional[str]:
        """Why a run's output can't count (it failed, or hasn't finished), or None."""
        if ref.startswith("code_run:"):
            r = c.execute("SELECT exit_code FROM code_runs WHERE id=?", (int(ref.split(":", 1)[1]),)).fetchone() \
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone() else None
            return None if r and r["exit_code"] == 0 else f"exited with code {r['exit_code']}" if r else "isn't recorded"
        x = c.execute("SELECT status, exit_code FROM experiments WHERE id=?", (ref,)).fetchone() \
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() else None
        if not x:
            return None
        return None if x["status"] == "done" and x["exit_code"] == 0 else f"ended {x['status']}" + (
            f" with code {x['exit_code']}" if x["exit_code"] not in (None, 0) else "")

    def save_claims(self, c, lab: str, task: int, step: int, by: str, claims: list) -> list:
        c.execute("DELETE FROM claims WHERE task=?", (task,))           # sent back and finished again: the new claims stand
        ids = []
        for x in claims:
            cid = "cl_" + uuid.uuid4().hex[:10]
            c.execute("INSERT INTO claims(id,lab,task,step,by,text,kind,evidence,quote,start,end,score,status,created,span)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (cid, lab, task, step, by, x["text"], x["kind"], x["evidence"], x["quote"], x["start"], x["end"],
                       x["score"], x["status"], self.hub.now(), x.get("span")))
            ids.append(cid)
        return ids

    # ------------------------------------------------------------ a check stands on what the checker opened
    def opened_in(self, c, task: int) -> list:
        return c.execute("SELECT * FROM evidence WHERE task=?", (task,)).fetchall()

    def check_verdict(self, c, check_task: int, checked_task: int, checker: str, verdict: str) -> None:
        """A check that says the work holds (or partly holds) must stand on sources the checker opened itself, in this
        check: for each source the checked task cites, the same page, paper or file. Records which claims it checked."""
        target = c.execute("SELECT status FROM lab_tasks WHERE id=?", (checked_task,)).fetchone()
        if verdict in ("holds", "partly") and (not target or target["status"] != "done"):
            raise ClaimError(f"Task {checked_task} isn't finished yet: check it once it is.", check=True)
        claims = c.execute("SELECT * FROM claims WHERE task=? AND kind IN ('source','run')", (checked_task,)).fetchall()
        mine = self.opened_in(c, check_task)
        missing, checked = [], []
        for cl in claims:
            ev = c.execute("SELECT * FROM evidence WHERE id=?", (cl["evidence"],)).fetchone()
            same = next((m for m in mine if ev and ({m["ref"], m["url"]} - {"", None}) & ({ev["ref"], ev["url"]} - {"", None})), None)
            if same is None and ev and (ev["ref"] or "").startswith("inspect:"):
                same = self.same_inspection(c, check_task, ev, mine)
            if same is None:
                if ev and (ev["ref"] or "").startswith("inspect:"):   # a data check: the files to inspect_data, by name and id
                    files = [i for i in ev["ref"][len("inspect:"):].split(",") if re.fullmatch(r"m_[a-z0-9]{16}", i)]
                    said = ", ".join(f"{(c.execute('SELECT name FROM media WHERE id=?', (f,)).fetchone() or {'name': f})['name']} ({f})" for f in files)
                    missing.append(f"the data check of {said or 'its files'}: inspect_data those files (any order, one call or several)")
                else:
                    missing.append(f"{ev['title'] or ev['ref']} ({cl['evidence']})" if ev else cl["evidence"])
            else:
                checked.append((cl["id"], same["id"]))
        if verdict in ("holds", "partly") and missing:
            raise ClaimError("A check stands on what you opened yourself. Open each cited source and run in this task first "
                             "(fetch_url, search_papers, read_file, or experiment_status for a run), then give the verdict. Not opened yet: "
                             + "; ".join(dict.fromkeys(missing)) + ".", check=True)
        for cid, eid in checked:
            c.execute("INSERT OR REPLACE INTO claim_checks(claim,task,by,verdict,evidence,created) VALUES (?,?,?,?,?,?)",
                      (cid, check_task, checker, verdict, eid, self.hub.now()))

    def same_inspection(self, c, check_task: int, ev, mine: list):
        """A data check (inspect_data) is opened again when the checker inspected the same files in this check, in any
        order, in one call or several. Its ref lists the files cut at 200 characters, so the files come from the data
        checks that call recorded: the original task's, since its previous data check. A file that no longer exists
        counts when the checker inspected the lab's file of the same name without an error. Returns the checker's own
        data-check evidence, or None."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='data_checks'").fetchone():
            return None
        listed = [i for i in ev["ref"][len("inspect:"):].split(",") if re.fullmatch(r"m_[a-z0-9]{16}", i)]
        files = set(listed)
        if ev["task"] is not None:
            before = c.execute("SELECT MAX(created) FROM evidence WHERE task=? AND by=? AND ref LIKE 'inspect:%' AND created<?",
                               (ev["task"], ev["by"], ev["created"])).fetchone()[0] or 0
            files |= {r["file"] for r in c.execute("SELECT file FROM data_checks WHERE task=? AND by=? AND at>? AND at<=?",
                                                   (ev["task"], ev["by"], before, ev["created"]))}
        rows = c.execute("SELECT file, kind FROM data_checks WHERE task=?", (check_task,)).fetchall()
        opened = {r["file"] for r in rows}
        if not files or not opened:
            return None
        name = lambda mid: (c.execute("SELECT name FROM media WHERE id=?", (mid,)).fetchone() or {"name": None})["name"]
        clean = {(name(r["file"]) or "").lower() for r in rows if r["kind"] != "error"} - {""}
        for mid in files:
            if mid in opened:
                continue
            old = c.execute("SELECT words FROM data_checks WHERE file=? ORDER BY at DESC LIMIT 1", (mid,)).fetchone()
            was = (old["words"] or "").split(":", 1)[0].strip().lower() if old else ""
            if name(mid) is None and was and was in clean:
                continue                                  # the file was replaced: its namesake was inspected cleanly
            return None
        return next((m for m in reversed(mine) if (m["ref"] or "").startswith("inspect:")), None)

    # ------------------------------------------------------------ what people and pages see
    def of_task(self, c, task: int, context: bool = True) -> list:
        """A task's claims, each with its source and checks. context: the words around each quote, cut from the source's
        text (up to TEXT_MAX characters each); the notebook doesn't show them, so it leaves them out and reads no text."""
        out = []
        cols = "id, kind, ref, title, url, abstract_only, created, original" + (", text" if context else "")
        for cl in c.execute("SELECT * FROM claims WHERE task=? ORDER BY rowid", (task,)):
            ev = c.execute(f"SELECT {cols} FROM evidence WHERE id=?", (cl["evidence"],)).fetchone() if cl["evidence"] else None
            ctx, said = None, None
            if ev and context and cl["start"] is not None:
                t = ev["text"]
                ctx = {"before": words_of(t, max(0, cl["start"] - CONTEXT), cl["start"]),
                       "match": words_of(t, cl["start"], cl["end"]),
                       "after": words_of(t, cl["end"], cl["end"] + CONTEXT),
                       "cut_before": cl["start"] > CONTEXT, "cut_after": cl["end"] + CONTEXT < len(t)}
                said = ctx["match"]
            elif ev and cl["start"] is not None and not _span(cl):
                said = self._said(c, [cl["id"]]).get(cl["id"])
            checks = [{"by": k["by"], "verdict": k["verdict"], "task": k["task"], "evidence": k["evidence"]}
                      for k in c.execute("SELECT * FROM claim_checks WHERE claim=? ORDER BY created", (cl["id"],))]
            out.append(self._claim(cl, ev, ctx, checks, said))
        return out

    @staticmethod
    def _said(c, ids: list) -> dict:
        """{claim id: the source's own words where the claim matched}, for claims made before gates version 5, whose
        quote is the agent's typing: the page shows the source's words instead. Cut in SQL, so no source's text is read."""
        out = {}
        for k in range(0, len(ids), 400):
            part = ids[k:k + 400]
            ph = ",".join("?" * len(part))
            for r in c.execute(f"SELECT cl.id, substr(e.text, cl.start + 1, min(cl.end - cl.start, 3000)) AS said FROM claims cl "
                               f"JOIN evidence e ON e.id=cl.evidence WHERE cl.id IN ({ph}) AND cl.start IS NOT NULL "
                               f"AND cl.end > cl.start", part):
                if (r["said"] or "").strip():
                    out[r["id"]] = " ".join(r["said"].split())
        return out

    @staticmethod
    def _claim(cl, ev, ctx, checks, said: Optional[str] = None) -> dict:
        span = _span(cl)
        return {"id": cl["id"], "text": cl["text"], "kind": cl["kind"], "status": cl["status"],
                "status_words": STATUS_WORDS.get(cl["status"], cl["status"]),
                # the source's own words, never the agent's typing: kept that way from gates version 5, cut from the
                # source for claims made before it (said)
                "quote": cl["quote"] if span or not said else said, "score": cl["score"],
                "pointer": f"{cl['evidence']}#{span}" if span and cl["evidence"] else None,
                "evidence": {"id": ev["id"], "kind": ev["kind"], "ref": ev["ref"], "title": ev["title"], "url": ev["url"],
                             "opened": ev["created"], "abstract_only": bool(ev["abstract_only"]),
                             "original": bool(ev["original"])} if ev else None,
                "context": ctx, "checks": checks}

    def of_lab(self, c, lab_id: str) -> dict:
        """Every claim of a lab's tasks, by task, as of_task gives them without context (and each source's `retracted`
        beside its evidence): in four reads, not three per claim. The notebook shows every task's claims at once."""
        under = "SELECT id FROM lab_tasks WHERE lab=?"
        checks = {}
        for k in c.execute(f"SELECT k.claim, k.by, k.verdict, k.task, k.evidence FROM claim_checks k JOIN claims cl ON cl.id=k.claim "
                           f"WHERE cl.task IN ({under}) ORDER BY k.claim, k.created", (lab_id,)):
            checks.setdefault(k["claim"], []).append({"by": k["by"], "verdict": k["verdict"], "task": k["task"], "evidence": k["evidence"]})
        evs = {}
        for e in c.execute(f"SELECT DISTINCT e.id, e.lab, e.kind, e.ref, e.title, e.url, e.abstract_only, e.created, e.original, e.retracted "
                           f"FROM claims cl JOIN evidence e ON e.id=cl.evidence WHERE cl.task IN ({under})", (lab_id,)):
            evs[e["id"]] = e
        lab_names = {}
        has_labs = bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='labs'").fetchone())
        rows = c.execute(f"SELECT * FROM claims WHERE task IN ({under}) ORDER BY task, rowid", (lab_id,)).fetchall()
        said = self._said(c, [cl["id"] for cl in rows if cl["start"] is not None and not _span(cl)])
        out = {}
        for cl in rows:
            ev = evs.get(cl["evidence"]) if cl["evidence"] else None
            x = self._claim(cl, ev, None, checks.get(cl["id"], []), said.get(cl["id"]))
            if ev:
                x["evidence"]["retracted"] = bool(ev["retracted"])
                if ev["lab"] and ev["lab"] != lab_id:
                    if ev["lab"] not in lab_names and has_labs:
                        lr = c.execute("SELECT name FROM labs WHERE id=?", (ev["lab"],)).fetchone()
                        lab_names[ev["lab"]] = lr["name"] if lr else None
                    x["evidence"]["from_lab"] = ev["lab"]
                    x["evidence"]["from_lab_name"] = lab_names.get(ev["lab"])
            out.setdefault(cl["task"], []).append(x)
        return out


def _span(cl) -> Optional[str]:
    return cl["span"] if "span" in cl.keys() else None


RULE = ("each piece of the quote (pieces split by …, each two words or more) letter for letter and in order, once case, "
        "spacing, punctuation, ligatures, line-end hyphens, footnote marks and author-year citations are evened out (signs, "
        "exponents and <, ≤, =, ≠, ± count); its numbers and negation as the whole sentences it sits in have them (gates "
        "version 5)")


def quote_check(quote: str, text: str) -> dict:
    """The quote gate, without a lab: is this quote in this text, by the rule a lab's claims follow (RULE)? Where it was
    found, the source's own words from its first piece to its last (matched) and the whole sentences around them
    (passage, sentences s3-4); else the closest passage and how the quote parts from it. The text's sha256 says which
    text was checked. Stateless."""
    if not isinstance(quote, str) or not isinstance(text, str) or not quote.strip() or not text.strip():
        raise ValueError("quote and text: the words to find, and the text to find them in.")
    if len(quote) > OPEN_QUOTE_MAX or len(quote.split()) > OPEN_QUOTE_WORDS:
        raise ValueError(f"quote: at most {OPEN_QUOTE_WORDS} words ({OPEN_QUOTE_MAX:,} characters).")
    if len(text) > OPEN_TEXT_MAX:
        raise ValueError(f"text: at most {OPEN_TEXT_MAX:,} characters.")
    out = {"found": False, "score": 0.0, "start": None, "end": None, "matched": None, "passage": None, "sentences": None,
           "problem": None, "closest": None, "text_sha256": hashlib.sha256(text.encode()).hexdigest(), "rule": RULE}
    hit = find_exact(quote, text)
    if hit is not None:
        first, last = span_of(text, hit[0], hit[1])
        a, b = passage(text, first, last)
        one = short_piece(quote) if find_exact(quote, text, elide=False) is None else None
        wrong = (f"the quote's part “{one}” is one word between …: each part needs at least two words" if one is not None
                 else faithful(quote, text[a:b]))
        if b - a > SPAN_MAX:
            wrong = f"the quote runs across more than {SPAN_MAX:,} characters of the text"
        if not wrong:
            return {**out, "found": True, "score": 1.0, "start": hit[0], "end": hit[1], "matched": text[hit[0]:hit[1]],
                    "passage": words_of(text, a, b), "sentences": pointer("", first, last)[1:]}
        return {**out, "problem": wrong, "closest": {"sentences": pointer("", first, last)[1:], "text": words_of(text, a, b, 400)}}
    score, s, e = match(" ".join(_ELIDE.split(quote)), text)
    if s is None or score < 0.5:
        best = best_passages(text, False, " ".join(_ELIDE.split(quote)), 1)
        near = {"sentences": pointer("", *best[0])[1:], "text": words_of(text, *passage(text, *best[0]), 400)} if best else None
        return {**out, "score": round(score, 3), "closest": near,
                "problem": "the quote isn't in the text, and nothing in it comes close" + (
                    "; the passage that shares most of its words is given" if near else "; none of its words are in it")}
    first, last = span_of(text, s, e)
    a, b = passage(text, first, last)
    said = words_of(text, a, b)
    why = faithful(quote, said) or differs(quote, said) or "the quote isn't in the text as written"
    return {**out, "score": round(score, 3), "problem": why,
            "closest": {"sentences": pointer("", first, last)[1:], "text": words_of(text, a, b, 400)}}


def claims_note() -> str:
    """How an agent backs its findings, for its instructions."""
    return ("Back what you find with claims in finish_task: kind source with the evidence id (ev_…) a tool gave you and the "
            "source's words exactly as it has them (mark words left out with …), or no quote and a passage's pointer "
            "(ev_…#s12-14: find_in_source gives them, and a refused quote comes back with one); kind run with a run's "
            "evidence id and the output line; or kind inference for your own reasoning (shown as unverified). The hub checks "
            "every quote against what was opened, and sends back any that aren't there with the closest passage. It also "
            "refuses a claim that plainly reverses its sentences (drops their not, says hurts where they say improved, "
            "adds always, or has a number they don't); whether a claim's other words go beyond its sentences is for the "
            "checker to judge. To say a check holds, open each cited source yourself in the check first.")


def as_json(x) -> str:
    return json.dumps(x, ensure_ascii=False)
