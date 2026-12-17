"""Open a paper: the paper is the workspace.

A researcher gives an arXiv id. The hub reads the paper itself and finds every sentence that cites another paper,
matched to its entry in the paper's own reference list (with the DOI or arXiv id when the entry has one).

Where it reads from (and the paper records which, the exact version, and the sha256 of what was read):
1. arXiv's own HTML of that version (LaTeXML: arxiv_html.py), or ar5iv's for older papers. A mature converter we
   don't maintain: macros, verbatim and the like are its job.
2. The LaTeX source, only when there's no usable HTML (missing, LaTeXML errors, no bibliography, or far fewer
   citations than the source has). The LaTeX reader below is FROZEN as that fallback: no more edge-case work on it.
   Its known limits: macros are not expanded; \verb and unusual verbatim variants are approximated; sentence
   splitting is heuristic; footnotes become separate claims when they follow a full stop.
The compiled .bbl from the source is still read either way, to cross-check DOIs and arXiv ids. Each such sentence is a claim. Checks run on the sources a claim cites and leave their result there:

- retraction: was a cited source retracted or corrected? (Crossref and OpenAlex, literature.integrity: code, no model)
- source says this: does the cited source really say what the sentence cites it for? (an agent quotes the passage,
  the hub verifies the quote; a rival agent checks: a later step)
- the researcher's own mark: "I looked, and I agree" or "I looked, and I disagree", kept under their name, shown
  beside the checks and never mixed into them.

Nothing here decides for the researcher. A claim's state says what was checked and what was found:
  flagged   at least one source it cites was found retracted (or, later, not to say this)
  checked   every source it cites was checked, and nothing was found against it
  partly    some of its sources were checked, others weren't (yet)
  unchecked nothing it cites has been checked
  unknown   the checks that ran couldn't get an answer
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import unicodedata
import uuid
from urllib.parse import urlsplit
from typing import Optional
log = logging.getLogger("relay")

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, arxiv TEXT NOT NULL, title TEXT NOT NULL, by TEXT NOT NULL,
  source_sha256 TEXT NOT NULL, created REAL NOT NULL, dig_until REAL NOT NULL DEFAULT 0, dig_token TEXT,
  source TEXT, version TEXT, source_note TEXT);
CREATE INDEX IF NOT EXISTS papers_by_lab ON papers(lab, created);
CREATE TABLE IF NOT EXISTS paper_refs(
  paper TEXT NOT NULL, key TEXT NOT NULL, n INTEGER NOT NULL, text TEXT NOT NULL, title TEXT, doi TEXT, arxiv TEXT,
  year INTEGER, found TEXT, PRIMARY KEY(paper, key));
CREATE TABLE IF NOT EXISTS paper_claims(
  id TEXT PRIMARY KEY, paper TEXT NOT NULL, n INTEGER NOT NULL, section TEXT, text TEXT NOT NULL, keys TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS paper_claims_by_paper ON paper_claims(paper, n);
CREATE TABLE IF NOT EXISTS paper_checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, paper TEXT NOT NULL, claim TEXT, ref TEXT, kind TEXT NOT NULL,
  state TEXT NOT NULL, says TEXT NOT NULL, by TEXT, created REAL NOT NULL, target TEXT);
CREATE INDEX IF NOT EXISTS paper_checks_by_paper ON paper_checks(paper, id);
CREATE UNIQUE INDEX IF NOT EXISTS paper_checks_once2 ON paper_checks(paper, ref, kind) WHERE kind NOT IN ('mark', 'says');
CREATE TABLE IF NOT EXISTS doi_checks(lab TEXT NOT NULL, doi TEXT NOT NULL, result TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(lab, doi));
"""
CLAIMS_MAX = 2000
REFS_MAX = 1000
LOOKUPS_MAX = 300                 # outside requests one dig may make (title lookups and DOI checks together)
OPENS_PER_DAY = 20                # papers one lab may open in a day
DIG_LEASE = 1800                  # seconds a dig holds its paper; a crashed one frees it when this runs out
DOI_FRESH = 7 * 86400             # a DOI's retraction check is reused for this long, within one lab
ARXIV_GAP = 3.0                   # seconds between requests to arXiv's own pages, as arXiv asks of automated readers
DOI_GAP = 1.0                     # seconds between DOI checks: Crossref's public pool answers 429 to back-to-back calls
# DOIs that preprint servers give: never a "published version" (arXiv, bioRxiv/medRxiv, Research Square, Preprints.org,
# SSRN, OSF/PsyArXiv/SocArXiv, TechRxiv, ChemRxiv, Authorea)
SAYS = {"says": "holds", "doesnt_say": "fails", "cant_tell": "unknown"}     # the only answers "does the source say this?" takes
SAYS_WORDS = {"holds": "says it", "fails": "doesn't say it", "unknown": "can't tell"}
PREPRINT_DOIS = ("10.48550/", "10.1101/", "10.21203/", "10.20944/", "10.2139/", "10.31219/", "10.31234/", "10.31235/",
                 "10.36227/", "10.26434/", "10.22541/")
_PACE_LOCK = threading.Lock()
_PACE_NEXT: dict = {}


def _pace(service: str, gap: float) -> None:
    """Requests to one outside service are spaced `gap` apart across every dig in this hub."""
    import time
    if not gap:
        return
    with _PACE_LOCK:
        now = time.monotonic()
        at = max(now, _PACE_NEXT.get(service, 0.0))
        _PACE_NEXT[service] = at + gap
    if at > now:
        time.sleep(at - now)


def ax_base(a: Optional[str]) -> Optional[str]:
    """An arXiv id without its version: the paper, whichever version was cited."""
    return re.sub(r"v\d+$", "", a) if a else None


OUTSIDE_TOOLS = ("search_papers", "prior_work", "fetch_url", "read_arxiv_source")


def mark_refused(store, lab_id: Optional[str], owner: str, task: Optional[int] = None) -> None:
    """An outside-sources refusal, kept on the agent's open task in that notebook: a stuck task answered while the rule
    still holds would only get stuck the same way (talk.reply asks for the switch instead)."""
    if not lab_id:
        return
    try:
        with store.tx(wait=0.25) as c:
            if task is not None:
                c.execute("UPDATE lab_tasks SET blocked_by='papers_only' WHERE id=? AND lab=? AND owner=?", (int(task), lab_id, owner))
            else:                                 # no task named: only when one task of theirs there is under way
                rows = c.execute("SELECT id FROM lab_tasks WHERE lab=? AND owner=? AND status='working'", (lab_id, owner)).fetchall()
                if len(rows) == 1:
                    c.execute("UPDATE lab_tasks SET blocked_by='papers_only' WHERE id=?", (rows[0]["id"],))
    except Exception:
        pass                                      # a note for later: never fails the refusal itself


def still_blocked(c, r) -> Optional[str]:
    """The rule a stuck task hit, if it still holds: what reopening would run into again. None when it's gone."""
    if "blocked_by" not in r.keys() or r["blocked_by"] != "papers_only":
        return None
    lab = c.execute("SELECT papers_only FROM labs WHERE id=?", (r["lab"],)).fetchone()
    return "papers_only" if lab and lab["papers_only"] else None


def outside_refusal(c, lab_id: Optional[str], name: str, args: dict) -> Optional[str]:
    """A notebook set to its own papers only (labs.papers_only): agents read those papers and nothing else from outside
    until its head opens it. The refusal for a call that would go further, else None."""
    if name not in OUTSIDE_TOOLS or not lab_id:
        return None
    lab = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
    if not lab or "papers_only" not in lab.keys() or not lab["papers_only"]:
        return None
    try:
        ids = [r["arxiv"] for r in c.execute("SELECT arxiv FROM papers WHERE lab=? ORDER BY created", (lab_id,))]
    except Exception:
        ids = []
    base = lambda x: re.sub(r"v\d+$", "", str(x or "").strip().lower())
    mine = {base(x) for x in ids if x}
    if name == "read_arxiv_source" and base(paper_id(str(args.get("arxiv_id") or ""))) in mine:
        return None
    if name == "fetch_url":                   # the paper's own page on arXiv, nothing that only mentions its id
        from urllib.parse import urlparse
        u = urlparse(str(args.get("url") or "").strip())
        host = (u.hostname or "").lower()
        m = re.match(r"^/(?:abs|pdf|html|src|e-print)/(.+?)(?:\.pdf)?/?$", u.path or "")
        if u.scheme in ("http", "https") and host in ("arxiv.org", "www.arxiv.org", "export.arxiv.org") and m \
                and base(paper_id(m.group(1))) in mine:
            return None
    listed = ", ".join(ids[:8]) or "none yet"
    return (f"This notebook reads only its own papers ({listed}) until {lab['head']} opens it to other sources. "
            "Work from them: source_says, read_arxiv_source with their ids, read_file. If you need more, say what and why "
            "with ask_person.")


def paper_id(text: Optional[str]) -> Optional[str]:
    """The arXiv id in what a person pasted, or None: a bare id or arXiv:id, a link with or without https:// or www.
    (abs, pdf, html, export.), or arXiv's own DOI (10.48550/arXiv.<id>, also as a doi.org link)."""
    from .literature import ARXIV_ID
    t = " ".join(str(text or "").split()).strip().strip("<>\"'")
    t = re.sub(r"^(?:https?://)?(?:dx\.)?doi\.org/", "", t, flags=re.I)
    t = re.sub(r"^doi:\s*", "", t, flags=re.I)
    d = arxiv_of_doi(t)
    if d:
        t = d
    t = re.sub(r"^(?:https?://)?(?:www\.|export\.)?arxiv\.org/(?:abs|pdf|html)/", "", t, flags=re.I)
    t = re.sub(r"^arxiv:\s*", "", t, flags=re.I).split("?")[0].split("#")[0].strip("/").removesuffix(".pdf")
    return t if ARXIV_ID.match(t) else None


def arxiv_of_doi(doi: Optional[str]) -> Optional[str]:
    """arXiv's own DOI (10.48550/arXiv.<id>) is an arXiv id, not a publication."""
    m = re.match(r"10\.48550/arxiv\.(.+)$", (doi or "").strip(), flags=re.I)
    return m.group(1) if m else None
CITE = re.compile(r"\\(?:cite|citep|citet|citealp|citealt|parencite|textcite|autocite|footcite|citeauthor|citeyear)(?![a-zA-Z])\*?")
DOI = re.compile(r"\b(10\.\d{4,9}/[^\s},\\]+)")
ARXIV = re.compile(r"(?:arXiv[:\s]*|arxiv\.org/abs/|\\field\{eprint\}\{)\s*(\d{4}\.\d{4,5}(?!\d)(?:v\d+)?|[a-z][a-z\-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?)", re.I)
YEAR = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")
SKIP_ENVS = ("figure", "table", "equation", "align", "algorithm", "tabular", "eqnarray", "lstlisting", "verbatim")
ABBREV = ("et al.", "e.g.", "i.e.", "cf.", "Fig.", "Figs.", "Eq.", "Eqs.", "Sec.", "Tab.", "vs.", "resp.", "approx.", "No.")
OPEN, CLOSE = "\u27e6", "\u27e7"  # a citation's place in a sentence, while the LaTeX around it is cleaned
DOT = "\u2024"                    # an abbreviation's dot, so it doesn't end a sentence


class PaperError(Exception):
    pass


class PaperIn(BaseModel):
    arxiv: str = Field(min_length=4, max_length=80)


class AskIn(BaseModel):
    to: str = Field(min_length=1, max_length=80)


class MarkIn(BaseModel):
    agree: bool
    note: str = Field(default="", max_length=600)


# ------------------------------------------------------------ reading LaTeX, in single passes
class Pairs:
    """Every {…} and […] in a text matched once, in one linear pass with a stack: then the end of any group is a
    lookup, so malformed openers can't make anything rescan the rest of the text."""
    def __init__(self, s: str):
        self.close: dict = {}
        stacks = {"{": [], "[": []}
        pair = {"}": "{", "]": "["}
        esc = False
        for j, ch in enumerate(s):
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch in stacks:
                stacks[ch].append(j)
            elif ch in pair and stacks[pair[ch]]:
                self.close[stacks[pair[ch]].pop()] = j + 1

    def end(self, i: int) -> int:
        return self.close.get(i, -1)


def group_end(s: str, i: int, pairs: "Optional[Pairs]" = None) -> int:
    """The index after the balanced group that opens at s[i], or -1."""
    return (pairs or Pairs(s)).end(i)


def replace_cites(s: str) -> str:
    """Every \\cite-like command becomes ⟦key,key⟧, whatever optional arguments and spaces it has."""
    out, pos, pairs = [], 0, Pairs(s)
    ws = lambda j: j + len(s[j:j + 40]) - len(s[j:j + 40].lstrip(" \t\n"))
    for m in CITE.finditer(s):
        if m.start() < pos:
            continue
        j = ws(m.end())
        for _ in range(2):                           # up to two [optional] arguments, nested brackets allowed
            if j < len(s) and s[j] == "[":
                k = pairs.end(j)
                if k < 0:
                    break
                j = ws(k)
        if j >= len(s) or s[j] != "{":
            continue
        end = pairs.end(j)
        if end < 0:
            continue
        keys = [k.strip() for k in s[j + 1:end - 1].split(",") if k.strip()]
        out.append(s[pos:m.start()] + OPEN + ",".join(keys) + CLOSE)
        pos = end
    out.append(s[pos:])
    return "".join(out)


def drop_verbatim(s: str) -> str:
    """Verbatim text is taken literally by LaTeX, so whatever it contains (even \\begin{figure}) is cut first, by
    searching for its own end marker."""
    out, pos = [], 0
    opener = re.compile(r"\\begin\{(verbatim|lstlisting|minted)(\*?)\}")
    while pos < len(s):
        m = opener.search(s, pos)
        if not m:
            break
        out.append(s[pos:m.start()])
        marker = "\\end{" + m.group(1) + m.group(2) + "}"     # exactly its own end: \end{verbatimx} isn't one
        end = s.find(marker, m.end())
        pos = len(s) if end < 0 else end + len(marker)      # unclosed: it runs to the end, and the loop stops
    out.append(s[pos:])
    return " ".join(out)


def drop_envs(s: str) -> str:
    """Figures, tables, equations and the like aren't prose: cut them out in one pass over begin/end markers.
    An environment left open runs to the end of the text, which is cut too."""
    s = drop_verbatim(s)
    pat = re.compile(r"\\(begin|end)\{(" + "|".join(SKIP_ENVS) + r")\*?\}")
    out, depth, pos = [], 0, 0
    for m in pat.finditer(s):
        if m.group(1) == "begin":
            if depth == 0:
                out.append(s[pos:m.start()])
            depth += 1
        elif depth:
            depth -= 1
            if depth == 0:
                pos = m.end()
    if depth == 0:
        out.append(s[pos:])
    return " ".join(out)


def unwrap(s: str, cmd: str, keep: bool, around: tuple = ("", "")) -> str:
    """\\cmd{...} → its content (keep) or nothing, with balanced braces."""
    out, pos, pairs = [], 0, Pairs(s)
    for m in re.finditer(r"\\" + cmd + r"\*?(?:\[[^\]]{0,200}\])?(?=\{)", s):
        if m.start() < pos:
            continue
        end = pairs.end(m.end())
        if end < 0:
            continue
        out.append(s[pos:m.start()] + ((around[0] + s[m.end() + 1:end - 1] + around[1]) if keep else ""))
        pos = end
    out.append(s[pos:])
    return "".join(out)


def clean(tex: str) -> str:
    """LaTeX to plain reading text: commands that wrap words keep the words; the rest goes."""
    s = tex.replace("~", " ").replace("\\\\", " ").replace("\\%", "%").replace("\\&", "&").replace("\\_", "_").replace("\\$", "$")
    for cmd in ("label", "ref", "eqref", "cref", "Cref", "autoref", "url", "caption"):
        s = unwrap(s, cmd, keep=False)
    s = unwrap(s, "footnote", keep=True, around=(" (", ")"))   # a footnote's words, and the citations in it, are kept
    for _ in range(6):                                 # \emph{x} → x, from the inside out
        t = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\[\]]{0,200}\])?\{([^{}]{0,2000})\}", r"\1", s)
        if t == s:
            break
        s = t
    s = re.sub(r"\\[a-zA-Z]+\*?", "", s)
    s = s.replace("{", "").replace("}", "").replace("``", "“").replace("''", "”")
    return " ".join(s.split())


def body(tex: str) -> str:
    """The text a reader reads: after \\begin{document}, before the bibliography, without figures and equations."""
    i = tex.find("\\begin{document}")
    s = tex[i + len("\\begin{document}"):] if i >= 0 else tex   # the preamble (macros that mention verbatim) is never read
    s = re.sub(r"\\verb\*?([^\sa-zA-Z])[^\n]{0,500}?\1", " ", s)  # inline \verb|…|: literal
    s = drop_verbatim(s)                               # before looking for the end: a literal \end{document} in verbatim isn't it
    ends = [j for j in (s.find(x) for x in ("\\bibliography{", "\\printbibliography", "\\begin{thebibliography}", "\\end{document}")) if j >= 0]
    s = s[:min(ends)] if ends else s
    return drop_envs(s)


def split_sentences(text: str) -> list:
    t = text
    for a in ABBREV:                                   # "et al." and "e.g." don't end a sentence
        t = t.replace(a, a.replace(".", DOT))
    t = re.sub(r"\b([A-Z])\.(?=\s)", "\\1" + DOT, t)   # nor does an initial ("A. Smith")
    ends = r"(?:(?<=[.!?])|(?<=[.!?][)\"”]))"            # a full stop, or one closed by a bracket or quote
    return [x.replace(DOT, ".") for x in re.split(ends + r"\s+(?=[A-Z" + OPEN + r"(\"“\u0391-\u03a9])", t)]


def claims_of(tex: str) -> list:
    """Every sentence that cites something: [{section, text, keys}], in reading order."""
    src = re.sub(r"(?<!\\)%[^\n]*", "", tex[:4_000_000])  # comments aren't text, even when they cite
    s = body(src)
    head_pat = r"\\(?:sub){0,2}section\*?(?:\[[^\]]{0,200}\])?(?=\{)"
    s = re.sub(head_pat, lambda m: "\n\n" + m.group(0), s)      # a heading starts a paragraph of its own
    heads, pairs = [], Pairs(s)                        # section changes, by position
    found = list(re.finditer(head_pat, s))
    depth_at, depth, k, esc = {}, 0, 0, False          # brace depth at each heading, in one pass
    wanted = [m.start() for m in found]
    for j, ch in enumerate(s):
        while k < len(wanted) and wanted[k] == j:
            depth_at[j] = depth
            k += 1
        if k >= len(wanted):
            break
        if esc:
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
    for m in found:
        if depth_at.get(m.start(), 0) > 0:
            continue                                   # a heading inside a footnote or a group isn't a section change
        end = pairs.end(m.end())
        if end > 0:
            heads.append((m.start(), end, clean(s[m.end() + 1:end - 1])))
    out = []
    for para_m in re.finditer(r"(?:(?!\n[ \t]*\n).)+", s, flags=re.S):
        para = para_m.group(0)
        first = CITE.search(para)
        if not first:
            continue
        at = para_m.start() + first.start()           # the heading in force where the paragraph first cites
        section = next((h[2] for h in reversed(heads) if h[0] <= at), None)
        local = para
        for h in reversed(heads):                      # a heading inside the paragraph isn't part of a sentence
            a, b = h[0] - para_m.start(), h[1] - para_m.start()
            if 0 <= a < len(local):
                local = local[:a] + " " + local[b:]
        text = clean(replace_cites(local))
        for sent in split_sentences(text):
            keys = [k for grp in re.findall(OPEN + "([^" + CLOSE + "]*)" + CLOSE, sent) for k in grp.split(",") if k]
            if not keys:
                continue
            shown = re.sub(r"\s*" + OPEN + "([^" + CLOSE + "]*)" + CLOSE, lambda m: " [" + ", ".join(m.group(1).split(",")) + "]", sent).strip()
            out.append({"section": section, "text": shown[:2000], "keys": list(dict.fromkeys(keys))})
            if len(out) >= CLAIMS_MAX:
                return out
    return out


def refs_of(bbl: str) -> dict:
    """The paper's own reference list, from its compiled .bbl (natbib's \\bibitem or biblatex's \\entry), or from an
    inline thebibliography: {key: {n, text, title, doi, arxiv, year}}."""
    out = {}
    bbl = bbl[:4_000_000]
    if "\\entry{" in bbl:                               # biblatex, one pass: each \entry to the next \endentry
        pos = 0
        while len(out) < REFS_MAX:
            i = bbl.find("\\entry{", pos)
            if i < 0:
                break
            j = bbl.find("\\endentry", i)
            e = bbl[i:j if j >= 0 else len(bbl)]
            pos = (j + 9) if j >= 0 else len(bbl)
            km = re.match(r"\\entry\{([^}]{1,200})\}", e)
            if not km:
                continue
            ti = e.find("\\field{title}")
            title = None
            if ti >= 0 and e[ti + 13:ti + 14] == "{":
                end = group_end(e, ti + 13)
                title = clean(e[ti + 14:end - 1]) if end > 0 else None
            doi = re.search(r"\\verb\{doi\}\s*\\verb\s*(\S+)", e) or DOI.search(e)
            ax, yr = ARXIV.search(e), re.search(r"\\field\{year\}\{(\d{4})\}", e) or YEAR.search(re.sub(r"https?://\S+", " ", ARXIV.sub(" ", DOI.sub(" ", e))))
            out[km.group(1).strip()] = {"n": len(out) + 1, "text": clean(e)[:600], "title": title,
                                        "doi": (doi.group(1).rstrip(".") if doi else None), "arxiv": ax.group(1) if ax else None,
                                        "year": int(yr.group(1)) if yr else None}
        return out
    parts = re.split(r"\\bibitem(?:\[(?:[^\[\]]|\[[^\]]*\]){0,400}\])?\{([^}]{1,200})\}", bbl)
    for i in range(1, len(parts) - 1, 2):
        key, e = parts[i].strip(), parts[i + 1].split("\\end{thebibliography}")[0]
        blocks = [clean(b) for b in e.split("\\newblock")]
        quoted = re.search(r"``(.{1,600}?)(?:,|\.)?''", e, flags=re.S)       # IEEE style: ``Title,'' in Venue
        doi, ax, yr = DOI.search(e), ARXIV.search(e), YEAR.search(re.sub(r"https?://\S+", " ", ARXIV.sub(" ", DOI.sub(" ", e))))
        out[key] = {"n": len(out) + 1, "text": " ".join(b for b in blocks if b)[:600],
                    "title": clean(quoted.group(1)) if quoted else
                             ((re.sub(r"^[`'\"“]+|[`'\"”,.]+$", "", blocks[1]).strip() or None) if len(blocks) > 1 and blocks[1] else None),
                    "doi": doi.group(1).rstrip(".") if doi else None, "arxiv": ax.group(1) if ax else None,
                    "year": int(yr.group(1)) if yr else None}
        if len(out) >= REFS_MAX:
            break
    return out


def html_title(t: str) -> str:
    """A page's <title> as a paper title: arXiv adds an id prefix and a site suffix."""
    t = " ".join((t or "").split())
    t = re.sub(r"^\[[^\]]*\]\s*", "", t)
    return re.sub(r"\s*[-|–]\s*(arXiv|ar5iv).*$", "", t, flags=re.I).strip()


def norm_title(t: Optional[str]) -> str:
    """For comparing titles: letters and digits in any script, lower case, accents folded; Greek stays Greek; a
    hyphen joins its words ("pre-training" = "pretraining"), a space never disappears."""
    t = "".join(ch for ch in unicodedata.normalize("NFKD", t or "") if not unicodedata.combining(ch))
    t = re.sub(r"(?<=\w)[-\u2010\u2011](?=\w)", "", t)
    return " ".join(re.findall(r"\w+", t.lower()))


def first_surname(text: str) -> Optional[str]:
    """The reference's first author's surname, as best the plain text says (for corroborating a title match):
    "J. Smith, A. Lee" and "Smith, J." both give smith."""
    head = re.split(r",|;| and | et al|\(|(?<=[^\W\d_]{2})\.\s", text or "", maxsplit=1)[0]
    words = [w for w in re.findall(r"[^\W\d_]{2,}", head)]
    return norm_title(words[-1]) if words else None


def same_title(a: str, b: str) -> bool:
    """The same title word for word (case, accents, punctuation and hyphens aside): a letter, a number or a space
    that differs ("cohort A" / "cohort B", "Now Here" / "Nowhere") is a different paper."""
    return bool(a) and a == b


# ------------------------------------------------------------ the service
class _Run:
    """One dig: its lease, its budget, what it already tried, and why it stopped."""
    def __init__(self, papers: "Papers", pid: str, token: str):
        self.p, self.pid, self.token = papers, pid, token
        self.budget = LOOKUPS_MAX
        self.tried: set = set()                     # (kind, ref) tried in this dig: each at most once
        self.asked: dict = {}                       # DOI -> (answer, when): one request per DOI per dig, whatever cites it
        self.stopped: Optional[str] = None          # "budget", "lost", "failed" or "openalex"; None when it finished its work
        self.openalex_out = False                   # OpenAlex said its daily limit is reached: not asked again this dig

    def alive(self) -> bool:
        if self.stopped == "lost":
            return False
        with self.p.hub.store.ro() as c:
            ok = self.p._owns(c, self.pid, self.token)
        if not ok:
            self.stopped = "lost"
        return ok

    def spend(self, n: int) -> bool:
        if self.budget < n:
            self.stopped = self.stopped or "budget"
            return False
        self.budget -= n
        return True


class Papers:
    def __init__(self, hub, fetch=None, integrity=None, find=None, background: bool = True):
        """hub: store, now, labs. fetch: for literature (tests pass a stub); integrity: literature.integrity;
        find: a reference's title → candidate papers (OpenAlex)."""
        from . import literature as L
        self.hub, self.fetch = hub, fetch
        self.integrity = integrity or (lambda doi: L.integrity(doi, fetch=self.fetch))
        self.find = find or (lambda title: L._openalex(title, None, 3, self.fetch or (lambda u, accept="*/*": L.get(u, accept=accept))))
        self.background = background
        self.arxiv_gap = ARXIV_GAP
        self.doi_gap = DOI_GAP
        self.lock = threading.Semaphore(2)            # digs running at once, across the hub
        with hub.store.tx() as c:
            old = {r["name"] for r in c.execute("PRAGMA table_info(doi_checks)")}
            if old and "lab" not in old:
                c.execute("DROP TABLE doi_checks")      # a cache from before it was kept per lab: rebuilt empty
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_checks'").fetchone() and not c.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='index' AND name IN ('paper_checks_once', 'paper_checks_once2')").fetchone():
                # checks from before they were written once (and before partial answers counted as unknown): they're
                # recomputed by the next dig, so they go, and the index that keeps them single can be built
                c.execute("DELETE FROM paper_checks WHERE kind!='mark'")
            # "does the source say this?" answers are per sentence, so they sit outside the one-per-source index
            c.execute("DROP INDEX IF EXISTS paper_checks_once")
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(papers)")}
            if "dig_until" not in cols:
                c.execute("ALTER TABLE papers ADD COLUMN dig_until REAL NOT NULL DEFAULT 0")
            if "dig_token" not in cols:
                c.execute("ALTER TABLE papers ADD COLUMN dig_token TEXT")
            for col in ("source", "version", "source_note"):
                if col not in cols:
                    c.execute(f"ALTER TABLE papers ADD COLUMN {col} TEXT")
            rcols = {r["name"] for r in c.execute("PRAGMA table_info(paper_refs)")}
            for col, kind in (("year", "INTEGER"), ("found", "TEXT"), ("pub", "TEXT")):
                if col not in rcols:
                    c.execute(f"ALTER TABLE paper_refs ADD COLUMN {col} {kind}")
            if "dig_note" not in cols:
                c.execute("ALTER TABLE papers ADD COLUMN dig_note TEXT")
            if "target" not in {r["name"] for r in c.execute("PRAGMA table_info(paper_checks)")}:
                c.execute("ALTER TABLE paper_checks ADD COLUMN target TEXT")   # the DOI or arXiv id a check actually verified
            # arXiv's own DOI is an arXiv id: such a source is checked on arXiv's record, not as a publication, and the
            # retraction checks made against that DOI go with it
            c.execute("DELETE FROM paper_checks WHERE kind='retraction' AND EXISTS (SELECT 1 FROM paper_refs r WHERE r.paper=paper_checks.paper "
                      "AND r.key=paper_checks.ref AND lower(r.doi) LIKE '10.48550/arxiv.%')")
            c.execute("UPDATE paper_refs SET arxiv=COALESCE(arxiv, substr(doi, 16)), doi=NULL WHERE lower(doi) LIKE '10.48550/arxiv.%'")

    def _lab(self, c, me: str, lab_ref):
        lab = self.hub.labs.find(c, me, lab_ref)
        if me != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
            raise PaperError("Only the lab's members open papers in it.")
        return lab

    def open(self, me: str, lab_ref, arxiv: str) -> dict:
        """Read the paper's source, find its citing sentences and its references, and keep them. One read of arXiv."""
        from . import literature as L
        with self.hub.store.ro() as c:
            lab = self._lab(c, me, lab_ref)
            if c.execute("SELECT COUNT(*) FROM papers WHERE lab=? AND created>?", (lab["id"], self.hub.now() - 86400)).fetchone()[0] >= OPENS_PER_DAY:
                raise PaperError(f"This lab opened {OPENS_PER_DAY} papers today. Try again tomorrow.")
        aid = paper_id(arxiv)
        if not aid:
            raise PaperError("Give an arXiv id or link, like 2401.00001, arxiv.org/abs/2401.00001 or its arXiv DOI." if not re.search(r"\b10\.\d{4,9}/", arxiv or "")
                             else "That DOI isn't an arXiv paper: only arXiv papers open here. Give its arXiv id or link.")
        read = self._read(aid)
        title, claims, refs = read["title"], read["claims"], read["refs"]
        if not claims:
            raise PaperError("Couldn't read this paper: " + (read["note"] or "no sentence in it cites anything the hub could find") + ".")
        pid, now = "pa_" + uuid.uuid4().hex[:10], self.hub.now()
        with self.hub.store.tx() as c:
            self._lab(c, me, lab["id"])               # still in the lab now, at the moment it's written
            if c.execute("SELECT COUNT(*) FROM papers WHERE lab=? AND created>?", (lab["id"], self.hub.now() - 86400)).fetchone()[0] >= OPENS_PER_DAY:
                raise PaperError(f"This lab opened {OPENS_PER_DAY} papers today. Try again tomorrow.")
            c.execute("INSERT INTO papers(id,lab,arxiv,title,by,source_sha256,created,source,version,source_note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (pid, lab["id"], read["id"], clean(title)[:400], me, read["sha256"], now, read["source"], read["version"], read["note"]))
            for key, r in refs.items():
                ax = arxiv_of_doi(r["doi"])
                c.execute("INSERT INTO paper_refs(paper,key,n,text,title,doi,arxiv,year) VALUES (?,?,?,?,?,?,?,?)",
                          (pid, key, r["n"], r["text"], r["title"], None if ax else r["doi"], r["arxiv"] or ax, r["year"]))
            for i, cl in enumerate(claims):
                c.execute("INSERT INTO paper_claims(id,paper,n,section,text,keys) VALUES (?,?,?,?,?,?)",
                          ("pc_" + uuid.uuid4().hex[:10], pid, i + 1, cl["section"], cl["text"], json.dumps(cl["keys"])))
        return self.get(me, pid)

    def _get(self, url: str, accept: str = "*/*", max_bytes: int = 12 * 2 ** 20):
        from . import literature as L
        if self.fetch:
            return self.fetch(url, accept=accept, max_bytes=max_bytes)
        return L.get(url, accept=accept, max_bytes=max_bytes)

    def _version(self, aid: str) -> str:
        """The exact version to read: the one given, else the latest arXiv lists for this id (its Atom entry, else
        the abs page's own submission history). Unknown stays unpinned."""
        if re.search(r"v\d+$", aid):
            return aid
        own = re.escape(aid)
        try:
            _, _, data = self._get(f"https://export.arxiv.org/api/query?id_list={aid}", accept="application/atom+xml", max_bytes=2 ** 20)
            got = re.search(r"<id>\s*https?://arxiv\.org/abs/(" + own + r"v\d+)\s*</id>", data.decode("utf-8", "replace"))
            if got:
                return got.group(1)
        except Exception:
            pass
        try:                                          # the export API refuses some callers
            _, _, data = self._get(f"https://arxiv.org/abs/{aid}", accept="text/html", max_bytes=4 * 2 ** 20)
            page = data.decode("utf-8", "replace")
            at = page.find("submission-history")
            hist = page[at:page.find("</div>", at)] if at >= 0 else ""          # this paper's own history, nothing after it
            vs = [int(v) for v in re.findall(r'href="/abs/' + own + r'v(\d+)"', hist)]          # earlier versions are links
            vs += [int(v) for v in re.findall(r"<strong>\s*\[v(\d+)\]\s*</strong>", hist)]       # the current one is bold
            return f"{aid}v{max(vs)}" if vs else aid
        except Exception:
            return aid

    @staticmethod
    def _text(ctype: str, data: bytes) -> str:
        """The page as text, in the charset the server named, else the one the page names, else UTF-8."""
        m = re.search(r"charset=[\"']?([\w.:-]+)", ctype or "", flags=re.I)
        name = m.group(1) if m else None
        if not name:
            mm = re.search(rb"<meta[^>]{0,200}?charset=[\"']?([\w.:-]+)", data[:4096], flags=re.I)
            name = mm.group(1).decode("ascii", "replace") if mm else None
        try:
            return data.decode(name or "utf-8", "replace")
        except LookupError:
            return data.decode("utf-8", "replace")

    def _read(self, aid: str) -> dict:
        """The paper's claims and references, from arXiv's HTML where it's usable, else its LaTeX source. Says which,
        which version was served, the sha256 of exactly what was read, and why it fell back or what it tolerated."""
        from . import arxiv_html as AH
        from . import literature as L
        vid = self._version(aid)
        tex = bbl = None
        title = vid
        try:
            title, tex, bbl = L.arxiv_source(vid, fetch=self.fetch, with_refs=True)
        except Exception:
            pass
        latex_claims = claims_of(tex) if tex else []
        latex_cites = sum(len(c["keys"]) for c in latex_claims)
        bib_text = bbl if bbl and refs_of(bbl) else (tex[tex.find("\\begin{thebibliography}"):] if tex and "\\begin{thebibliography}" in tex else "")
        bib_from = ".bbl" if bib_text and bib_text is bbl else "inline bibliography"
        bbl_refs = refs_of(bib_text) if bib_text else {}
        failed = []                                   # why each HTML candidate was turned down
        for url, src in ((f"https://arxiv.org/html/{vid}", "arXiv HTML"), (f"https://ar5iv.labs.arxiv.org/html/{aid}", "ar5iv HTML")):
            try:
                final, ctype, data = self._get(url, accept="text/html")
            except Exception:
                continue
            if "html" not in (ctype or "").lower():
                continue
            try:
                got = AH.read(self._text(ctype, data))
            except Exception as e:                    # a page the parser can't take is a rejection, never a crash
                failed.append(f"{src} couldn't be parsed ({type(e).__name__}: {str(e)[:80]})")
                continue
            q, why = got["quality"], None
            lost = q["outside"] + q["unlinked"]
            if q["swallowed"] or q["too_deep"]:
                why = f"{src} has an element that never closes, so part of it would be skipped"
            elif q["errors"] > 3:
                why = f"{src} had {q['errors']} conversion errors"
            elif not q["refs"]:
                why = f"{src} had no reference list"
            elif q["unresolved"]:
                why = f"{src} had {q['unresolved']} citations that point nowhere"
            elif lost > max(2, q["citations"] // 10):
                why = f"{src} had {lost} of {q['citations']} citations outside any sentence or linking nowhere"
            elif latex_cites and q["cites"] < 0.6 * latex_cites:
                why = f"{src} found {q['cites']} citations where the source has {latex_cites}"
            elif not got["claims"]:
                why = f"{src} had no citing sentences"
            if why:
                failed.append(why)
                continue
            # which version was served: the one asked for, unless arXiv answered with another
            served = None
            base = re.sub(r"v\d+$", "", aid)
            if src == "ar5iv HTML" and re.search(r"v\d+$", aid):
                failed.append(f"{src} can't confirm it serves {aid}")       # it serves one version, unnumbered
                continue
            if src == "arXiv HTML":
                try:
                    path = urlsplit(final or url).path.rstrip("/")
                except ValueError:
                    path = ""
                m = re.fullmatch(r"/html/(" + re.escape(base) + r")(v\d+)?", path)
                if not m:
                    failed.append(f"{src} answered for another paper")
                    continue
                served = base + m.group(2) if m.group(2) else (vid if re.search(r"v\d+$", vid) and path.endswith("/" + vid) else None)
                if re.search(r"v\d+$", aid) and served != aid:
                    failed.append(f"{src} served {served or 'an unnumbered version'} instead of {aid}")
                    continue
            refs, filled = got["refs"], 0
            for r in refs.values():                   # ids the HTML lacks, from the .bbl, only where one entry fits exactly
                if r.get("doi") and r.get("arxiv"):
                    continue
                fits = [b for b in bbl_refs.values()
                        if not (r.get("arxiv") and b.get("arxiv") and ax_base(b["arxiv"]) != ax_base(r["arxiv"]))   # conflicting ids never merge
                        and not (r.get("doi") and b.get("doi") and b["doi"].lower() != r["doi"].lower())
                        and (r.get("arxiv") and ax_base(b.get("arxiv")) == ax_base(r["arxiv"])
                        or (r.get("title") and b.get("title") and same_title(r["title"], b["title"])
                            and (not r.get("year") or not b.get("year") or r["year"] == b["year"])))]
                if len(fits) == 1:
                    for f in ("doi", "arxiv"):
                        if not r.get(f) and fits[0].get(f):
                            r[f] = fits[0][f]
                            filled += 1
            notes = []
            if q["errors"]:
                notes.append(f"{src} had {q['errors']} conversion error{'s' if q['errors'] > 1 else ''}")
            if lost:
                notes.append(f"{lost} citation{'s were' if lost > 1 else ' was'} outside any sentence and not read")
            if q["limited"]:
                notes.append(f"only the first {AH.CLAIMS_MAX} claims and {AH.REFS_MAX} references were kept")
            if not tex:
                notes.append("no LaTeX source to cross-check the citation count against")
            if failed:
                notes.append("; ".join(failed))
            digest = hashlib.sha256(data)
            if filled:                                # the record depends on the bibliography too: the digest covers both
                digest.update(b"\n--bbl--\n" + bib_text.encode())
                notes.append(f"{filled} DOI or arXiv id{'s' if filled > 1 else ''} came from the paper's {bib_from}, matched by title; the sha256 covers both")
            return {"id": served or base, "version": served, "source": src,
                    "title": html_title(got["title"]) or title, "claims": got["claims"], "refs": refs,
                    "sha256": digest.hexdigest(), "note": "; ".join(notes) or None}
        why = "; ".join(failed) if failed else None
        if tex:
            return {"id": vid, "version": vid if re.search(r"v\d+$", vid) else None, "source": "LaTeX source", "title": title,
                    "claims": latex_claims, "refs": bbl_refs, "sha256": hashlib.sha256(((tex or "") + (bbl or "")).encode()).hexdigest(),
                    "note": (why + "; read from the LaTeX source instead") if why else "no HTML version; read from the LaTeX source"}
        return {"id": vid, "version": None, "source": None, "title": title, "claims": [], "refs": {}, "sha256": "",
                "note": why or "arXiv has neither an HTML version nor LaTeX source for it"}

    def get(self, me: str, pid: str) -> dict:
        now = self.hub.now()
        with self.hub.store.ro() as c:
            c.execute("BEGIN")                          # one snapshot: refs, checks and claims agree with each other
            p = c.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
            if not p:
                raise PaperError(f"No paper {pid}.")
            self._lab(c, me, p["lab"])
            refs = {r["key"]: dict(r) for r in c.execute("SELECT * FROM paper_refs WHERE paper=? ORDER BY n", (pid,))}
            rows = self._rows(c, pid)
            marks_all = [dict(k) for k in c.execute("SELECT * FROM paper_checks WHERE paper=? AND kind='mark' ORDER BY id", (pid,))]
            says_all = [dict(k) for k in c.execute("SELECT * FROM paper_checks WHERE paper=? AND kind='says' ORDER BY id", (pid,))]
            claim_rows = [dict(cl) for cl in c.execute("SELECT * FROM paper_claims WHERE paper=? ORDER BY n", (pid,))]
            asked_by: dict = {}                          # "does the source say this?" asked of an agent, still open
            for t in c.execute("SELECT id, owner, status, what FROM lab_tasks WHERE lab=? AND purpose='source_says' AND status IN ('waiting','working')",
                               (p["lab"],)):
                m = re.match(r"Does the cited source say this\? Paper (\S+), sentence (\S+?):", t["what"] or "")
                if m and m.group(1) == pid:
                    asked_by.setdefault(m.group(2), []).append({"to": t["owner"], "task": t["id"], "status": t["status"]})
        src = {k: self._source(r, rows.get(k, {}), now) for k, r in refs.items()}
        for k, r in refs.items():
            r["status"], r["pending"], r["unsure"] = src[k]["status"], src[k]["pending"], src[k]["unsure"]
        marks_by: dict = {}
        for m in marks_all:                              # each person's latest mark on each claim
            marks_by.setdefault(m["claim"], {})[m["by"]] = m
        says_by: dict = {}
        for k in says_all:                               # each agent's latest answer on each source of each sentence
            says_by.setdefault(k["claim"], {})[(k["ref"], k["by"])] = k
        claims, cited = [], set()
        for cl in claim_rows:
            keys = json.loads(cl["keys"])
            cited.update(keys)
            checks = [{**{x: k[x] for x in ("kind", "state", "says", "created")}, "ref": ref} for ref in dict.fromkeys(keys) for k in rows.get(ref, {}).values()]
            claims.append({"id": cl["id"], "n": cl["n"], "section": cl["section"], "text": cl["text"],
                           "cites": [{"key": k, **({x: refs[k][x] for x in ("n", "title", "doi", "arxiv", "year")} if k in refs else {"missing": True})}
                                     for k in keys],
                           "checks": checks,
                           "marks": [{"by": m["by"], "agree": m["state"] == "holds", "says": m["says"], "created": m["created"]}
                                     for m in marks_by.get(cl["id"], {}).values()],
                           "says": [{"ref": k["ref"], "by": k["by"], "verdict": SAYS_WORDS.get(k["state"], k["state"]), "state": k["state"],
                                     "says": k["says"], "created": k["created"]} for k in says_by.get(cl["id"], {}).values()],
                           "asked": asked_by.get(cl["id"], []),
                           "state": self._claim_state([refs[k]["status"] if k in refs else "cant" for k in keys])})
            # a cited source that doesn't say the sentence (with its words checked in the source) flags it too
            if any(k["state"] == "fails" for k in says_by.get(cl["id"], {}).values()) and claims[-1]["state"] != "flagged":
                claims[-1]["state"] = "flagged"
            claims[-1]["flag"] = ("says" if any(k["state"] == "fails" for k in says_by.get(cl["id"], {}).values()) else None) or \
                                 ("source" if claims[-1]["state"] == "flagged" else None)
        counts = {s_: sum(1 for cl in claims if cl["state"] == s_) for s_ in ("flagged", "checked", "partly", "somecant", "unknown", "unchecked", "cant")}
        sources = {s_: 0 for s_ in ("clean", "bad", "unsure", "waiting", "cant")}
        for k in cited:
            sources[refs[k]["status"] if k in refs else "cant"] += 1
        sources["total"] = len(cited)
        # waiting, but with at least one clean answer already (e.g. arXiv says not withdrawn; its published version is next)
        sources["partial"] = sum(1 for k in cited if k in refs and refs[k]["status"] == "waiting"
                                 and any(x["state"] == "holds" for x in rows.get(k, {}).values()))
        work = {"fresh": sum(1 for k in cited if k in refs and refs[k]["pending"]),
                "retry": sum(1 for k in cited if k in refs and refs[k]["unsure"] and not refs[k]["pending"])}
        return {"id": p["id"], "lab": p["lab"], "arxiv": p["arxiv"], "title": p["title"], "by": p["by"], "created": p["created"],
                "source": p["source"], "version": p["version"], "source_note": p["source_note"],
                "source_sha256": p["source_sha256"], "digging": p["dig_until"] > now,
                "dig_note": p["dig_note"] or ("lost" if p["dig_token"] and p["dig_until"] <= now else None), "claims": claims,
                "refs": list(refs.values()), "counts": counts, "sources": sources, "work": work,
                "unfound": sum(1 for r in refs.values() if not r["doi"] and not r["arxiv"])}

    # ------------------------------------------------------------ what each source needs, and where it stands
    # One place decides, from one snapshot, for the API, the screen and the dig alike:
    #   a source with a DOI needs a retraction check; one with an arXiv id needs arXiv's withdrawal record, and (with
    #   no DOI) a search for its published version; one with neither needs a title lookup. A check older than a week
    #   is due again. A source is bad if any check found a retraction or withdrawal, waiting if anything it needs
    #   hasn't run, unsure if a database didn't answer, clean if every check it needs came back clean, and cant if
    #   there's nothing to check it with.
    @staticmethod
    def _target(r: dict, kind: str) -> Optional[str]:
        return (r["doi"] or "").lower() or None if kind == "retraction" else ax_base(r["arxiv"])

    def _source(self, r: Optional[dict], rows: dict, now: float) -> dict:
        if r is None:
            return {"status": "cant", "pending": [], "unsure": []}
        needs = (["retraction"] if r["doi"] else []) + (["withdrawal"] if r["arxiv"] else [])
        # a check counts only for the id it verified: one made for another DOI or arXiv id is as good as none
        rows = {kind: k for kind, k in rows.items() if not k.get("target") or k["target"] == self._target(r, kind)}
        pending, unsure = [], []
        for kind in needs:
            k = rows.get(kind)
            if k is None or (k["state"] != "unknown" and k["created"] < now - DOI_FRESH):
                pending.append(kind)
            elif k["state"] == "unknown":
                unsure.append(kind)
        long_title = bool(r["title"]) and len(norm_title(r["title"])) >= 8
        if not r["doi"] and not r["arxiv"] and r["found"] is None and long_title:
            pending.append("title")
        if r["arxiv"] and not r["doi"] and r["pub"] is None and long_title:
            pending.append("published")
        if any(k["state"] == "fails" for k in rows.values()):
            status = "bad"
        elif pending:
            status = "waiting"
        elif unsure:
            status = "unsure"
        elif needs:
            status = "clean"
        else:
            status = "cant"
        return {"status": status, "pending": pending, "unsure": unsure}

    @staticmethod
    def _claim_state(statuses: list) -> str:
        if any(s == "bad" for s in statuses):
            return "flagged"
        if statuses and all(s == "clean" for s in statuses):
            return "checked"
        rest = [s for s in statuses if s != "clean"]
        if len(rest) < len(statuses):
            return "somecant" if all(s == "cant" for s in rest) else "partly"
        if any(s == "unsure" for s in statuses):
            return "unknown"
        if statuses and all(s == "cant" for s in statuses):
            return "cant"
        return "unchecked"

    # ------------------------------------------------------------ checks
    def _owns(self, c, pid: str, token: str) -> bool:
        """The dig still holds its lease: its token, and the lease not run out."""
        return bool(c.execute("SELECT 1 FROM papers WHERE id=? AND dig_token=? AND dig_until>?", (pid, token, self.hub.now())).fetchone())

    def dig(self, me: str, pid: str) -> dict:
        """Find each cited source, then check it. Runs in the background under a lease that runs out by itself, so a
        crash never leaves the paper stuck; a second dig picks up where the first stopped, and nothing is checked
        twice in one dig."""
        now = self.hub.now()
        with self.hub.store.tx() as c:
            p = c.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
            if not p:
                raise PaperError(f"No paper {pid}.")
            self._lab(c, me, p["lab"])
            if p["dig_until"] > now:
                return {"started": False, "said": "Already checking this paper's sources."}
            token = uuid.uuid4().hex
            c.execute("UPDATE papers SET dig_until=?, dig_token=?, dig_note=NULL WHERE id=?", (now + DIG_LEASE, token, pid))
        if self.background:
            try:
                threading.Thread(target=self._dig, args=(pid, token), daemon=True, name="relay-paper-dig").start()
            except Exception:
                with self.hub.store.tx() as c:
                    c.execute("UPDATE papers SET dig_until=0 WHERE id=? AND dig_token=?", (pid, token))
                raise PaperError("Couldn't start checking. Try again in a minute.")
        else:
            self._dig(pid, token)
        return {"started": True, "said": "Checking each cited source: retractions, corrections and arXiv withdrawals."}

    def _dig(self, pid: str, token: str) -> None:
        run = _Run(self, pid, token)
        with self.lock:
            try:
                if not run.alive():                      # the lease ran out while it waited for a slot
                    return
                self._resolve(run)
                self._retractions(run)                   # sources with a DOI first: the cheapest certain answers
                self._preprints(run)                     # then arXiv's record; a published version found here...
                self._retractions(run)                   # ...gets its DOI checked (nothing is tried twice in one dig)
            except Exception:
                run.stopped = "failed"
                log.exception("paper dig %s failed", pid)
            finally:
                with self.hub.store.tx() as c:          # only the dig that holds the lease frees it, and says why it stopped
                    c.execute("UPDATE papers SET dig_until=0, dig_token=NULL, dig_note=? WHERE id=? AND dig_token=?",
                              (run.stopped or ("openalex" if run.openalex_out else "done"), pid, token))

    def _cited(self, c, pid: str) -> set:
        return {k for r in c.execute("SELECT keys FROM paper_claims WHERE paper=?", (pid,)) for k in json.loads(r["keys"])}

    def _rows(self, c, pid: str) -> dict:
        """The checks on each source: {ref: {kind: row}}."""
        out: dict = {}
        for k in c.execute("SELECT ref, kind, state, says, created, target FROM paper_checks WHERE paper=? AND kind NOT IN ('mark', 'says') ORDER BY id", (pid,)):
            out.setdefault(k["ref"], {})[k["kind"]] = dict(k)
        return out

    def _write_check(self, run: "_Run", key: str, kind: str, state: str, says: str, target: str, seen: Optional[float] = None) -> bool:
        """One check's latest answer replaces the one before, written only while the dig owns its lease. seen: when
        the answer was observed (a reused answer keeps its own date). An unanswered refresh never erases a definitive
        answer for the same id: the source just stays due."""
        with self.hub.store.tx() as c:
            if not self._owns(c, run.pid, run.token):
                run.stopped = "lost"
                return False
            old = c.execute("SELECT state, target FROM paper_checks WHERE paper=? AND ref=? AND kind=?", (run.pid, key, kind)).fetchone()
            if state == "unknown" and old and old["state"] != "unknown" and (old["target"] or target) == target:
                return True
            c.execute("DELETE FROM paper_checks WHERE paper=? AND ref=? AND kind=?", (run.pid, key, kind))
            c.execute("INSERT INTO paper_checks(paper,claim,ref,kind,state,says,by,created,target) VALUES (?,?,?,?,?,?,?,?,?)",
                      (run.pid, None, key, kind, state, says, None, seen or self.hub.now(), target))
        return True

    def _todo(self, run: "_Run", kind: str, want) -> list:
        """The cited sources this dig still has to try for one kind of check: never-checked first, then due again,
        then the ones a database didn't answer; each once per dig."""
        now = self.hub.now()
        with self.hub.store.ro() as c:
            cited = self._cited(c, run.pid)
            rows = self._rows(c, run.pid)
            refs = [dict(r) for r in c.execute("SELECT * FROM paper_refs WHERE paper=? ORDER BY n", (run.pid,))]
        order = []
        for r in refs:
            if r["key"] not in cited or (kind, r["key"]) in run.tried or not want(r):
                continue
            k = rows.get(r["key"], {}).get(kind)
            if k is not None and k.get("target") and kind in ("retraction", "withdrawal") and k["target"] != self._target(r, kind):
                k = None                                # checked for another id: not checked for this one
            if k is None:
                rank, at = 0, 0.0
            elif k["state"] == "unknown":
                rank, at = 2, k["created"]              # unanswered ones again, the longest-waiting first
            elif k["created"] < now - DOI_FRESH:
                rank, at = 1, k["created"]
            else:
                continue
            order.append((rank, at, r["n"], r))
        return [x[3] for x in sorted(order, key=lambda x: (x[0], x[1], x[2]))]

    @staticmethod
    def _fits(r: dict, want: str, cands: list, published: bool = False) -> list:
        """The candidates that are this reference: the same title, AND the year or the first author agreeing, and
        nothing that disagrees (a year more than one off, a different first author, a different arXiv id).
        published: only a journal or conference version, never a preprint server's DOI. Each fit says what matched."""
        surname = first_surname(r.get("text") or "")
        mine = ax_base(r.get("arxiv"))
        out = []
        for p in cands:
            if not same_title(want, norm_title(p.get("title"))) or not (p.get("doi") or p.get("arxiv_id")):
                continue
            if mine and p.get("arxiv_id") and ax_base(p["arxiv_id"]) != mine:
                continue                               # another preprint with the same title
            if published and (not p.get("doi") or p["doi"].lower().startswith(PREPRINT_DOIS)):
                continue
            if published and (p.get("type") or "") in ("preprint", "posted-content"):
                continue                               # OpenAlex calls it a preprint: not a published version
            try:
                py = int(p["year"]) if p.get("year") is not None else None
            except (TypeError, ValueError, OverflowError):
                py = None
            if r.get("year") is not None and py is not None and abs(py - int(r["year"])) > 1:
                continue                               # a year that disagrees rules it out, whatever else matches
            year_ok = r.get("year") is not None and py is not None
            names = [norm_title(a).split() for a in (p.get("authors") or [])]
            first_ok = surname is not None and bool(names) and bool(names[0]) and names[0][-1] == surname
            if surname is not None and names and not first_ok:
                continue                               # its first author isn't this paper's first author
            if year_ok or first_ok:
                why = "exact title, year and first author" if year_ok and first_ok else "exact title and year" if year_ok else "exact title and first author"
                out.append({**p, "_why": why})
        return out

    def _resolve(self, run: "_Run") -> None:
        """A cited reference with no DOI or arXiv id is looked up by its title, and taken only on exactly one fit
        (see _fits); otherwise it says it wasn't found. A title too short to match safely isn't looked up."""
        for r in self._todo(run, "title", lambda r: not r["doi"] and not r["arxiv"] and r["found"] is None and r["title"]):
            run.tried.add(("title", r["key"]))
            want = norm_title(r["title"])
            if len(want) < 8:
                self._write_ref(run, r["key"], found="Not looked up: its title is too short to match safely.")
                continue
            if run.openalex_out:
                continue
            if not run.alive() or not run.spend(1):
                return
            try:
                cands = self.find(r["title"]) or []
            except Exception as e:
                self._limited(run, e)
                continue                               # no answer isn't "not found": the next dig tries again
            fits = self._fits(r, want, cands)
            ids = {(p.get("doi") or "").lower() or ax_base(p.get("arxiv_id")) for p in fits}
            if len(ids) == 1:
                p = fits[0]
                ax = arxiv_of_doi(p.get("doi")) or p.get("arxiv_id")
                doi = None if arxiv_of_doi(p.get("doi")) else p.get("doi")
                self._write_ref(run, r["key"], doi=doi, arxiv=ax,
                                found=f"Found in {p.get('source') or 'OpenAlex'} by its {p['_why']}: {p.get('title')} ({p.get('year')})")
            else:
                self._write_ref(run, r["key"], found="Not found: more than one paper fits." if len(ids) > 1
                                else "Not found: no paper with this title, year and first author.")

    @staticmethod
    def _limited(run: "_Run", e: Exception) -> None:
        """OpenAlex's 429 means its daily allowance is spent (it says retry in hours): stop asking it this dig."""
        if "429" in str(e):
            run.openalex_out = True                  # said apart from why the run stopped: both can be true

    def _write_ref(self, run: "_Run", key: str, **cols) -> bool:
        with self.hub.store.tx() as c:
            if not self._owns(c, run.pid, run.token):
                run.stopped = "lost"
                return False
            sets = ", ".join(f"{k}=?" for k in cols)
            c.execute(f"UPDATE paper_refs SET {sets} WHERE paper=? AND key=?", (*cols.values(), run.pid, key))
        return True

    def _arxiv_status(self, aid: str) -> dict:
        """arXiv's own record of a preprint: its latest version, and whether that version is a withdrawal. Read from
        the abs page's submission history, the one place arXiv says so (OpenAlex doesn't mark withdrawals). The page
        that answers must be this paper's."""
        final, _, data = self._get(f"https://arxiv.org/abs/{aid}", accept="text/html", max_bytes=4 * 2 ** 20)
        try:
            u = urlsplit(final or "")
        except ValueError:
            raise PaperError("arXiv answered from an address that isn't a page") from None
        if (u.hostname or "arxiv.org") not in ("arxiv.org", "www.arxiv.org") or not re.fullmatch(r"/abs/" + re.escape(aid) + r"(v\d+)?/?", u.path or ""):
            raise PaperError("arXiv answered with another paper's page")
        page = data.decode("utf-8", "replace")
        at = page.find('class="submission-history"')
        if at < 0:
            raise PaperError("arXiv's page has no submission history")
        hist = page[at:page.find("</div>", at)]
        parts = re.split(r"\[v(\d+)\]", hist)[1:]          # [n, text after it, n, text, ...]
        versions = [(int(parts[k]), parts[k + 1]) for k in range(0, len(parts) - 1, 2)]
        if not versions:
            raise PaperError("arXiv's page lists no versions")
        n, text = max(versions, key=lambda v: v[0])
        when = re.search(r"(\d{1,2} [A-Z][a-z]{2} \d{4})", text)
        return {"latest": n, "withdrawn": "(withdrawn)" in text, "when": when.group(1) if when else None}

    def _preprints(self, run: "_Run") -> None:
        """A source with an arXiv id: arXiv's record says whether it was withdrawn (one page per source, spaced as
        arXiv asks, reused for a week within the lab). One cited only by its arXiv id then gets a search for its
        published version, taken only on exactly one fit, whose DOI gets the usual retraction check."""
        with self.hub.store.ro() as c:
            lab = c.execute("SELECT lab FROM papers WHERE id=?", (run.pid,)).fetchone()["lab"]
        for r in self._todo(run, "withdrawal", lambda r: bool(r["arxiv"])):
            run.tried.add(("withdrawal", r["key"]))
            aid = ax_base(r["arxiv"])
            key = "arxiv:" + aid
            with self.hub.store.ro() as c:
                hit = c.execute("SELECT result, at FROM doi_checks WHERE lab=? AND doi=? AND at>?", (lab, key, self.hub.now() - DOI_FRESH)).fetchone()
            x = json.loads(hit["result"]) if hit else None
            seen = hit["at"] if hit else None
            if x is None:
                if not run.alive() or not run.spend(1):
                    return
                _pace("arxiv", self.arxiv_gap)
                if not run.alive():                      # the lease may have run out while it waited its turn
                    return
                try:
                    x = self._arxiv_status(aid)
                except PaperError as e:
                    x = {"failed": str(e)}
                except Exception as e:
                    x = {"failed": type(e).__name__}
                if not x.get("failed"):
                    with self.hub.store.tx() as c:      # never replace a newer version's answer with an older one
                        if not self._owns(c, run.pid, run.token):
                            run.stopped = "lost"
                            return
                        prior = c.execute("SELECT result, at FROM doi_checks WHERE lab=? AND doi=?", (lab, key)).fetchone()
                        older = prior and json.loads(prior["result"]).get("latest", 0) > x["latest"]
                        if older:                        # arXiv answered with an older version than one already seen: keep the newer
                            x, seen = json.loads(prior["result"]), prior["at"]
                        else:
                            c.execute("INSERT OR REPLACE INTO doi_checks(lab,doi,result,at) VALUES (?,?,?,?)", (lab, key, json.dumps(x), self.hub.now()))
            if x.get("failed"):
                state, says = "unknown", f"Couldn't read arXiv's record of {aid}: {x['failed']}. Check again to retry."
            elif x["withdrawn"]:
                state, says = "fails", f"arXiv {aid} was withdrawn (v{x['latest']}" + (f", {x['when']}" if x.get("when") else "") + ")."
            else:
                state, says = "holds", f"Not withdrawn on arXiv ({aid}, latest version v{x['latest']})."
            if not self._write_check(run, r["key"], "withdrawal", state, says, aid, seen):
                return
        # published versions: a source cited only by its arXiv id, never searched before
        with self.hub.store.ro() as c:
            cited = self._cited(c, run.pid)
            refs = [dict(r) for r in c.execute("SELECT * FROM paper_refs WHERE paper=? AND arxiv IS NOT NULL AND doi IS NULL AND pub IS NULL ORDER BY n", (run.pid,))
                    if r["key"] in cited and ("published", r["key"]) not in run.tried]
        for r in refs:
            run.tried.add(("published", r["key"]))
            want = norm_title(r["title"] or "")
            if len(want) < 8:
                self._write_ref(run, r["key"], pub="Not searched: its title is too short to match safely.")
                continue
            if run.openalex_out:
                continue
            if not run.alive() or not run.spend(1):
                return
            try:
                cands = self.find(r["title"]) or []
            except Exception as e:
                self._limited(run, e)
                continue                               # no answer: the next dig looks again
            fits = self._fits(r, want, cands, published=True)
            dois = {p["doi"].lower() for p in fits}
            if len(dois) == 1:
                p = fits[0]
                self._write_ref(run, r["key"], doi=p["doi"], pub="found",
                                found=f"Published version found in {p.get('source') or 'OpenAlex'} by its {p['_why']}: {p.get('title')} ({p.get('year')})")
            else:
                self._write_ref(run, r["key"], pub="No published version found: more than one paper fits." if len(dois) > 1
                                else "No published version found with this title, year and first author.")

    def _retractions(self, run: "_Run") -> None:
        with self.hub.store.ro() as c:
            lab = c.execute("SELECT lab FROM papers WHERE id=?", (run.pid,)).fetchone()["lab"]
        for r in self._todo(run, "retraction", lambda r: bool(r["doi"])):
            run.tried.add(("retraction", r["key"]))
            doi = r["doi"].lower()
            with self.hub.store.ro() as c:                # this lab's own recent check: nothing about other labs shows
                hit = c.execute("SELECT result, at FROM doi_checks WHERE lab=? AND doi=? AND at>?", (lab, doi, self.hub.now() - DOI_FRESH)).fetchone()
            seen = hit["at"] if hit else None
            if hit:
                x = json.loads(hit["result"])
            elif doi in run.asked:                       # the same DOI under another key, already asked in this dig
                x, seen = run.asked[doi]
            else:
                if not run.alive() or not run.spend(2):  # a DOI check is two requests: never start one the budget can't pay for
                    return
                _pace("doi", self.doi_gap)
                if not run.alive():
                    return
                try:
                    x = self.integrity(r["doi"])
                except Exception as e:
                    x = {"retracted": False, "notices": [], "checked": [], "failed": [str(e)[:80]]}
                run.asked[doi] = (x, self.hub.now())
                if x.get("checked") and not x.get("failed"):   # only a complete answer is reused, written by the lease's owner
                    with self.hub.store.tx() as c:
                        if not self._owns(c, run.pid, run.token):
                            run.stopped = "lost"
                            return
                        prior = c.execute("SELECT result, at FROM doi_checks WHERE lab=? AND doi=?", (lab, doi)).fetchone()
                        if prior and json.loads(prior["result"]).get("retracted") and not x.get("retracted"):
                            x, seen = json.loads(prior["result"]), prior["at"]   # a retraction is never un-said by a later answer
                        else:
                            c.execute("INSERT OR REPLACE INTO doi_checks(lab,doi,result,at) VALUES (?,?,?,?)", (lab, doi, json.dumps(x), self.hub.now()))
            if x.get("retracted"):
                when = x["notices"][0].get("date") if x.get("notices") else None
                state, says = "fails", f"{r['doi']} was retracted" + (f" ({when})" if when else "") + "."
            elif x.get("failed"):                      # one source didn't answer: not a clean bill
                state, says = "unknown", (f"Only {', '.join(x.get('checked') or []) or 'no source'} answered for {r['doi']}; "
                                          f"{'; '.join(x['failed'])}. Check again to retry.")
            elif x.get("notices"):
                state, says = "holds", f"{r['doi']} has a {x['notices'][0]['type']}, not a retraction: read it before relying on the source."
            elif x.get("checked"):
                state, says = "holds", f"No retraction or correction found for {r['doi']} ({', '.join(x['checked'])})."
            else:
                state, says = "unknown", f"Couldn't check {r['doi']}: no answer. Check again to retry."
            if not self._write_check(run, r["key"], "retraction", state, says, doi, seen):
                return

    # ------------------------------------------------------------ does the source say this?
    def _source_text(self, r: dict) -> tuple:
        """(where, text) of a cited source as the hub reads it: arXiv's HTML or PDF for a preprint, else the DOI's page."""
        where, _, text = self._source_open(r)
        return where, text

    def _source_open(self, r: dict) -> tuple:
        """(where, title, text) of a source from its arXiv id or DOI. The title is the page's own, None when it's a PDF."""
        from . import literature as L
        tries = []
        if r["arxiv"]:
            a = ax_base(r["arxiv"])
            tries += [f"https://arxiv.org/html/{a}", f"https://arxiv.org/pdf/{a}"]
        if r["doi"]:
            tries.append(f"https://doi.org/{r['doi']}")
        why = "it has no DOI or arXiv id"
        for url in tries:
            try:
                final, ctype, data = self._get(url, accept="*/*", max_bytes=20 * 2 ** 20)
                ctype = (ctype or "").lower()
                title = None
                if "pdf" in ctype or data[:5] == b"%PDF-":
                    text = L.pdf_text(data)
                elif "html" in ctype or re.match(rb"\s*<(!doctype|html)", data[:200], re.I):
                    title, text = L.html_text(data.decode("utf-8", "replace"))
                else:
                    text = data.decode("utf-8", "replace") if ctype.startswith("text/") else ""
            except Exception as e:
                why = str(e)[:120]
                continue
            if text and len(text.split()) > 200:     # an abstract page or a paywall isn't the source
                return final, (html_title(title) or None) if title else None, text
            why = "only a short page (an abstract or a paywall) could be opened"
        raise PaperError(f"The hub couldn't open this source's text: {why}.")

    def source_says(self, me: str, pid: str, cid: str, key: str, verdict: str, quote: str = "", task: Optional[int] = None) -> dict:
        """The answer to "does the cited source say this sentence?": one of three verdicts, and for says / doesn't say, the
        source's own words, which the hub finds in the source before it keeps the answer. No free text."""
        from . import provenance as PV
        if verdict not in SAYS:
            raise PaperError("verdict: says, doesnt_say or cant_tell.")
        if task is not None:                            # an answer closes only the task that asked exactly this
            with self.hub.store.ro() as c:
                t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (int(task),)).fetchone()
            if (not t or t["owner"] != me or t["status"] not in ("waiting", "working") or ("purpose" in t.keys() and t["purpose"] != "source_says")
                    or f"Paper {pid}, sentence {cid}:" not in (t["what"] or "")):
                raise PaperError(f"Task {task} isn't your open question about sentence {cid} of {pid}.")
        quote = " ".join((quote or "").split())
        if verdict != "cant_tell" and not quote:
            raise PaperError("quote: the source's own words that show it (for says or doesnt_say).")
        with self.hub.store.ro() as c:
            p = c.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
            if not p:
                raise PaperError(f"No paper {pid}.")
            self._lab(c, me, p["lab"])
            cl = c.execute("SELECT * FROM paper_claims WHERE id=? AND paper=?", (cid, pid)).fetchone()
            if not cl:
                raise PaperError("No such sentence in that paper.")
            if key not in json.loads(cl["keys"]):
                raise PaperError(f"That sentence doesn't cite {key}.")
            r = c.execute("SELECT * FROM paper_refs WHERE paper=? AND key=?", (pid, key)).fetchone()
            if not r:
                raise PaperError("That source isn't in the paper's reference list.")
            r = dict(r)
        found, where = None, None
        if quote:
            where, text = self._source_text(r)
            try:
                found = PV.quote_check(quote, text[:PV.OPEN_TEXT_MAX])
            except ValueError as e:
                raise PaperError(str(e)) from None
            if not found["found"]:
                raise PaperError("Those words aren't in the source as the hub reads it"
                                 + (f" ({found['problem']})" if found.get("problem") else "")
                                 + ". Quote the source exactly, or answer cant_tell.")
        name = r["title"] or r["key"]
        said = {"says": "says it", "doesnt_say": "doesn't say it", "cant_tell": "can't tell"}[verdict]
        words = f"{me}: the source {said}" + (f": “{found['matched']}” (found in {where})" if found else ".")
        now = self.hub.now()
        with self.hub.store.tx() as c:
            p = c.execute("SELECT lab FROM papers WHERE id=?", (pid,)).fetchone()
            self._lab(c, me, p["lab"])
            c.execute("DELETE FROM paper_checks WHERE paper=? AND claim=? AND ref=? AND kind='says' AND by=?", (pid, cid, key, me))
            c.execute("INSERT INTO paper_checks(paper,claim,ref,kind,state,says,by,created,target) VALUES (?,?,?,?,?,?,?,?,?)",
                      (pid, cid, key, "says", SAYS[verdict], words[:1500], me, now, found["text_sha256"] if found else None))
        keys = json.loads(cl["keys"])
        with self.hub.store.ro() as c:
            answered = {k["ref"]: k for k in c.execute("SELECT ref, says FROM paper_checks WHERE paper=? AND claim=? AND kind='says' AND by=?", (pid, cid, me))}
        left = [k for k in dict.fromkeys(keys) if k not in answered]
        finished = False
        if task is not None and not left and getattr(self.hub, "tasks", None):   # every source it cites answered: the task is done
            self.hub.tasks.finish(me, int(task), f"On “{cl['text'][:200]}”: " + " ".join(answered[k]["says"] for k in dict.fromkeys(keys))[:3000],
                                  [], typed=True)
            finished = True
        return {"verdict": verdict, "recorded": words, "left": left, "finished": finished}

    def ask(self, me: str, pid: str, cid: str, to: str) -> dict:
        """Give a lab agent the question, as a task it can only answer with source_says."""
        with self.hub.store.tx() as c:
            p = c.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
            if not p:
                raise PaperError(f"No paper {pid}.")
            self._lab(c, me, p["lab"])
            cl = c.execute("SELECT * FROM paper_claims WHERE id=? AND paper=?", (cid, pid)).fetchone()
            if not cl:
                raise PaperError("No such sentence in that paper.")
            keys = json.loads(cl["keys"])
            refs = {r["key"]: dict(r) for r in c.execute("SELECT * FROM paper_refs WHERE paper=?", (pid,))}
            srcs = "; ".join(f"{k} ({(refs.get(k) or {}).get('title') or 'untitled'}"
                             + (f", arXiv {refs[k]['arxiv']}" if refs.get(k, {}).get("arxiv") else "")
                             + (f", doi {refs[k]['doi']}" if refs.get(k, {}).get("doi") else "") + ")" for k in keys)
            what = (f"Does the cited source say this? Paper {pid}, sentence {cid}: “{cl['text'][:600]}”. It cites: {srcs}. "
                    f"Read each source and answer each with source_says (paper {pid}, claim {cid}, ref, verdict says / doesnt_say / "
                    f"cant_tell, and the source's exact words for says or doesnt_say). This task takes no other answer.")
            t = self.hub.tasks.give(c, me, p["lab"], to, what[:2000])["task"]
            c.execute("UPDATE lab_tasks SET purpose='source_says' WHERE id=?", (t["id"],))
        return {"task": t["id"], "said": f"Asked {to}: does the cited source say this?"}

    def mark(self, me: str, pid: str, cid: str, agree: bool, note: str) -> dict:
        """The researcher's own look at a claim, kept under their name. Their latest mark is the one shown; it sits
        beside the checks and never changes them."""
        with self.hub.store.tx() as c:
            p = c.execute("SELECT lab FROM papers WHERE id=?", (pid,)).fetchone()
            if not p or not c.execute("SELECT 1 FROM paper_claims WHERE id=? AND paper=?", (cid, pid)).fetchone():
                raise PaperError("No such claim in that paper.")
            self._lab(c, me, p["lab"])
            c.execute("INSERT INTO paper_checks(paper,claim,ref,kind,state,says,by,created) VALUES (?,?,?,?,?,?,?,?)",
                      (pid, cid, None, "mark", "holds" if agree else "fails",
                       ("I looked, and I agree." if agree else "I looked, and I disagree.") + (f" {' '.join(note.split())}" if note.strip() else ""),
                       me, self.hub.now()))
        return self.get(me, pid)


def mount(app, hub, papers: Papers) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except PaperError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ == "LabError":
                raise HTTPException(404, str(e)) from None
            raise

    def person(me: dict) -> dict:
        if me.get("role") != "human":
            raise HTTPException(403, "A person in the lab opens a paper.")
        return me

    @app.post("/labs/{lab_id}/papers")
    def open_paper(lab_id: str, body: PaperIn, me: dict = Depends(auth)):
        return guard(papers.open, person(me)["handle"], lab_id, body.arxiv)

    @app.get("/labs/{lab_id}/papers")
    def lab_papers(lab_id: str, me: dict = Depends(auth)):
        def run():
            with hub.store.ro() as c:
                lab = papers._lab(c, me["handle"], lab_id)
                return [dict(r) for r in c.execute("SELECT id, arxiv, title, by, created FROM papers WHERE lab=? ORDER BY created DESC", (lab["id"],))]
        return guard(run)

    @app.get("/papers/{pid}")
    def get_paper(pid: str, me: dict = Depends(auth)):
        return guard(papers.get, me["handle"], pid)

    @app.post("/papers/{pid}/dig")
    def dig(pid: str, me: dict = Depends(auth)):
        return guard(papers.dig, person(me)["handle"], pid)

    @app.post("/papers/{pid}/claims/{cid}/ask")
    def ask(pid: str, cid: str, body: AskIn, me: dict = Depends(auth)):
        def run():
            try:
                return papers.ask(person(me)["handle"], pid, cid, body.to)
            except Exception as e:
                if type(e).__name__ == "TaskError":
                    raise PaperError(str(e)) from None
                raise
        return guard(run)

    @app.post("/papers/{pid}/claims/{cid}/mark")
    def mark(pid: str, cid: str, body: MarkIn, me: dict = Depends(auth)):
        return guard(papers.mark, person(me)["handle"], pid, cid, body.agree, body.note)
