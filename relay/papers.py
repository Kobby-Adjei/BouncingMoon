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
import re
import threading
import unicodedata
import uuid
from urllib.parse import urlsplit
from typing import Optional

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
  state TEXT NOT NULL, says TEXT NOT NULL, by TEXT, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS paper_checks_by_paper ON paper_checks(paper, id);
CREATE UNIQUE INDEX IF NOT EXISTS paper_checks_once ON paper_checks(paper, ref, kind) WHERE kind != 'mark';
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
CITE = re.compile(r"\\(?:cite|citep|citet|citealp|citealt|parencite|textcite|autocite|footcite|citeauthor|citeyear)(?![a-zA-Z])\*?")
DOI = re.compile(r"\b(10\.\d{4,9}/[^\s},\\]+)")
ARXIV = re.compile(r"(?:arXiv[:\s]*|arxiv\.org/abs/|\\field\{eprint\}\{)\s*(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
YEAR = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")
SKIP_ENVS = ("figure", "table", "equation", "align", "algorithm", "tabular", "eqnarray", "lstlisting", "verbatim")
ABBREV = ("et al.", "e.g.", "i.e.", "cf.", "Fig.", "Figs.", "Eq.", "Eqs.", "Sec.", "Tab.", "vs.", "resp.", "approx.", "No.")
OPEN, CLOSE = "\u27e6", "\u27e7"  # a citation's place in a sentence, while the LaTeX around it is cleaned
DOT = "\u2024"                    # an abbreviation's dot, so it doesn't end a sentence


class PaperError(Exception):
    pass


class PaperIn(BaseModel):
    arxiv: str = Field(min_length=4, max_length=80)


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
            ax, yr = ARXIV.search(e), re.search(r"\\field\{year\}\{(\d{4})\}", e) or YEAR.search(e)
            out[km.group(1).strip()] = {"n": len(out) + 1, "text": clean(e)[:600], "title": title,
                                        "doi": (doi.group(1).rstrip(".") if doi else None), "arxiv": ax.group(1) if ax else None,
                                        "year": int(yr.group(1)) if yr else None}
        return out
    parts = re.split(r"\\bibitem(?:\[(?:[^\[\]]|\[[^\]]*\]){0,400}\])?\{([^}]{1,200})\}", bbl)
    for i in range(1, len(parts) - 1, 2):
        key, e = parts[i].strip(), parts[i + 1].split("\\end{thebibliography}")[0]
        blocks = [clean(b) for b in e.split("\\newblock")]
        quoted = re.search(r"``(.{1,600}?)(?:,|\.)?''", e, flags=re.S)       # IEEE style: ``Title,'' in Venue
        doi, ax, yr = DOI.search(e), ARXIV.search(e), YEAR.search(e)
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
                    "SELECT 1 FROM sqlite_master WHERE type='index' AND name='paper_checks_once'").fetchone():
                # checks from before they were written once (and before partial answers counted as unknown): they're
                # recomputed by the next dig, so they go, and the index that keeps them single can be built
                c.execute("DELETE FROM paper_checks WHERE kind!='mark'")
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
            for col, kind in (("year", "INTEGER"), ("found", "TEXT")):
                if col not in rcols:
                    c.execute(f"ALTER TABLE paper_refs ADD COLUMN {col} {kind}")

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
        aid = re.sub(r"^(arXiv:|arxiv:|https?://arxiv\.org/(abs|pdf|html)/)", "", arxiv.strip()).removesuffix(".pdf").strip("/")
        if not L.ARXIV_ID.match(aid):
            raise PaperError("Give an arXiv id, like 2401.00001 or 2401.00001v2.")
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
                c.execute("INSERT INTO paper_refs(paper,key,n,text,title,doi,arxiv,year) VALUES (?,?,?,?,?,?,?,?)",
                          (pid, key, r["n"], r["text"], r["title"], r["doi"], r["arxiv"], r["year"]))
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
                        if not (r.get("arxiv") and b.get("arxiv") and b["arxiv"] != r["arxiv"])   # conflicting ids never merge
                        and not (r.get("doi") and b.get("doi") and b["doi"].lower() != r["doi"].lower())
                        and (r.get("arxiv") and b.get("arxiv") == r["arxiv"]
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
        with self.hub.store.ro() as c:
            p = c.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
            if not p:
                raise PaperError(f"No paper {pid}.")
            self._lab(c, me, p["lab"])
            refs = {r["key"]: dict(r) for r in c.execute("SELECT * FROM paper_refs WHERE paper=? ORDER BY n", (pid,))}
            checks = [dict(k) for k in c.execute("SELECT * FROM paper_checks WHERE paper=? ORDER BY id", (pid,))]
            claims = []
            for cl in c.execute("SELECT * FROM paper_claims WHERE paper=? ORDER BY n", (pid,)):
                keys = json.loads(cl["keys"])
                on_src = [k for k in checks if k["kind"] != "mark" and k["claim"] is None and k["ref"] in keys]
                marks = {}
                for k in checks:                       # each person's latest mark on this claim
                    if k["kind"] == "mark" and k["claim"] == cl["id"]:
                        marks[k["by"]] = k
                claims.append({"id": cl["id"], "n": cl["n"], "section": cl["section"], "text": cl["text"],
                               "cites": [{"key": k, **({x: refs[k][x] for x in ("n", "title", "doi", "arxiv", "year")} if k in refs else {"missing": True})}
                                         for k in keys],
                               "checks": [{x: k[x] for x in ("kind", "state", "says", "ref", "created")} for k in on_src],
                               "marks": [{"by": m["by"], "agree": m["state"] == "holds", "says": m["says"], "created": m["created"]}
                                         for m in marks.values()]})
        for cl in claims:
            cl["state"] = self.state(cl)
        counts = {s: sum(1 for cl in claims if cl["state"] == s) for s in ("flagged", "checked", "partly", "unchecked", "unknown")}
        return {"id": p["id"], "lab": p["lab"], "arxiv": p["arxiv"], "title": p["title"], "by": p["by"], "created": p["created"],
                "source": p["source"], "version": p["version"], "source_note": p["source_note"],
                "source_sha256": p["source_sha256"], "digging": p["dig_until"] > self.hub.now(), "claims": claims,
                "refs": list(refs.values()), "counts": counts,
                "unfound": sum(1 for r in refs.values() if not r["doi"] and not r["arxiv"])}

    @staticmethod
    def state(cl: dict) -> str:
        """What was checked, and what was found, across every source the claim cites (marks aside)."""
        keys = [c["key"] for c in cl["cites"]]
        latest = {}
        for k in cl["checks"]:
            latest[(k["ref"], k["kind"])] = k
        if any(k["state"] == "fails" for k in latest.values()):
            return "flagged"
        per: dict = {}
        for (ref, _), k in latest.items():
            per.setdefault(ref, []).append(k["state"])
        done = {ref for ref, sts in per.items() if all(x == "holds" for x in sts)}   # every check on it came back clean
        tried = set(per)
        if keys and all(k in done for k in keys):
            return "checked"
        if done:
            return "partly"
        if tried:
            return "unknown"
        return "unchecked"

    # ------------------------------------------------------------ checks
    def _owns(self, c, pid: str, token: str) -> bool:
        return bool(c.execute("SELECT 1 FROM papers WHERE id=? AND dig_token=?", (pid, token)).fetchone())

    def dig(self, me: str, pid: str) -> dict:
        """Find each cited source, then check it for a retraction or correction. Runs in the background under a
        lease that runs out by itself, so a crash never leaves the paper stuck; a second dig picks up where the first
        stopped and never checks a source twice."""
        now = self.hub.now()
        with self.hub.store.tx() as c:
            p = c.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
            if not p:
                raise PaperError(f"No paper {pid}.")
            self._lab(c, me, p["lab"])
            if p["dig_until"] > now:
                return {"started": False, "said": "Already digging through this paper's references."}
            token = uuid.uuid4().hex
            c.execute("UPDATE papers SET dig_until=?, dig_token=? WHERE id=?", (now + DIG_LEASE, token, pid))
        if self.background:
            try:
                threading.Thread(target=self._dig, args=(pid, token), daemon=True, name="relay-paper-dig").start()
            except Exception:
                with self.hub.store.tx() as c:
                    c.execute("UPDATE papers SET dig_until=0 WHERE id=? AND dig_token=?", (pid, token))
                raise PaperError("Couldn't start digging. Try again in a minute.")
        else:
            self._dig(pid, token)
        return {"started": True, "said": "Finding each cited source, then checking it for a retraction or correction."}

    def _dig(self, pid: str, token: str) -> None:
        with self.lock:
            try:
                budget = [LOOKUPS_MAX]
                self._resolve(pid, budget, token)
                self._retractions(pid, budget, token)      # sources with a DOI first: the cheapest certain answers
                self._preprints(pid, budget, token)        # then arXiv-only ones; a published version found here...
                self._retractions(pid, budget, token)      # ...gets its DOI checked (nothing is checked twice)
            finally:
                with self.hub.store.tx() as c:            # only the dig that holds the lease frees it
                    c.execute("UPDATE papers SET dig_until=0, dig_token=NULL WHERE id=? AND dig_token=?", (pid, token))

    def _cited(self, c, pid: str) -> set:
        return {k for r in c.execute("SELECT keys FROM paper_claims WHERE paper=?", (pid,)) for k in json.loads(r["keys"])}

    @staticmethod
    def _fits(r: dict, want: str, cands: list, published: bool = False) -> list:
        """The candidates that are this reference: the same title, AND the year or first author agreeing, and nothing
        that disagrees. published: only a version with a journal or conference DOI (not arXiv's own)."""
        surname = first_surname(r["text"] or "")
        fits = []
        for p in cands:
            if not same_title(want, norm_title(p.get("title"))) or not (p.get("doi") or p.get("arxiv_id")):
                continue
            if published and (not p.get("doi") or p["doi"].lower().startswith("10.48550/")):
                continue
            py = p.get("year")
            if r["year"] is not None and py is not None and abs(int(py) - int(r["year"])) > 1:
                continue                           # a year that disagrees rules it out, whatever else matches
            year_ok = r["year"] is not None and py is not None
            names = [norm_title(a).split() for a in (p.get("authors") or [])]
            author_ok = surname is not None and any(n and n[-1] == surname for n in names)
            if surname is not None and names and not author_ok:
                continue                           # its first author isn't on that paper: a different paper
            if year_ok or author_ok:
                fits.append(p)
        return fits

    def _resolve(self, pid: str, budget: list, token: str = "") -> None:
        """A cited reference with no DOI or arXiv id is looked up by its title. It's taken only when the title matches
        closely AND the year or first author agrees (both for a near match) AND exactly one candidate fits, so a check
        never runs on the wrong paper; otherwise it says it wasn't found."""
        with self.hub.store.ro() as c:
            cited = self._cited(c, pid)
            todo = [dict(r) for r in c.execute("SELECT key, title, year, text FROM paper_refs WHERE paper=? AND doi IS NULL AND arxiv IS NULL "
                                               "AND found IS NULL AND title IS NOT NULL ORDER BY n", (pid,)) if r["key"] in cited]
        for r in todo:
            if budget[0] <= 0:
                return
            want = norm_title(r["title"])
            if len(want) < 8:
                continue
            budget[0] -= 1
            try:
                cands = self.find(r["title"]) or []
            except Exception:
                continue                               # no answer isn't "not found": the next dig tries again
            fits = self._fits(r, want, cands)
            ids = {(p.get("doi") or "").lower() or p.get("arxiv_id") for p in fits}
            with self.hub.store.tx() as c:
                if token and not self._owns(c, pid, token):
                    return                             # another dig took over: it does the rest
                if len(ids) == 1:
                    p = fits[0]
                    c.execute("UPDATE paper_refs SET doi=?, arxiv=?, found=? WHERE paper=? AND key=?",
                              (p.get("doi"), p.get("arxiv_id"), f"Found by its title, year and first author in {p.get('source') or 'OpenAlex'}: "
                               f"{p.get('title')} ({p.get('year')})", pid, r["key"]))
                else:
                    c.execute("UPDATE paper_refs SET found=? WHERE paper=? AND key=?",
                              ("Not found: more than one paper fits." if len(ids) > 1 else "Not found: no paper with this title, year and first author.",
                               pid, r["key"]))

    def _arxiv_status(self, aid: str) -> dict:
        """arXiv's own record of a preprint: its latest version, and whether that version is a withdrawal. Read from
        the abs page's submission history, the one place arXiv says so (OpenAlex doesn't mark withdrawals)."""
        _, _, data = self._get(f"https://arxiv.org/abs/{aid}", accept="text/html", max_bytes=4 * 2 ** 20)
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

    def _preprints(self, pid: str, budget: list, token: str = "") -> None:
        """A source cited only by its arXiv id: arXiv says whether it was withdrawn, and a published version found by
        its exact title, year and first author gets the DOI check like any other. One page from arXiv per source,
        spaced as arXiv asks, and each answer reused for a week within the lab."""
        import time
        with self.hub.store.ro() as c:
            cited = self._cited(c, pid)
            lab = c.execute("SELECT lab FROM papers WHERE id=?", (pid,)).fetchone()["lab"]
            done = {r["ref"] for r in c.execute("SELECT ref FROM paper_checks WHERE paper=? AND kind='withdrawal' AND state!='unknown'", (pid,))}
            refs = [dict(r) for r in c.execute("SELECT key, arxiv, doi, title, year, text, found FROM paper_refs WHERE paper=? AND arxiv IS NOT NULL "
                                               "AND (doi IS NULL OR found LIKE 'Published version%') ORDER BY n", (pid,)) if r["key"] in cited]
        asked = False
        for r in refs:
            aid = re.sub(r"v\d+$", "", r["arxiv"])
            if r["key"] not in done:
                with self.hub.store.ro() as c:
                    hit = c.execute("SELECT result FROM doi_checks WHERE lab=? AND doi=? AND at>?", (lab, "arxiv:" + aid, self.hub.now() - DOI_FRESH)).fetchone()
                x = json.loads(hit["result"]) if hit else None
                if x is None:
                    if budget[0] < 1:
                        return
                    budget[0] -= 1
                    if asked and self.arxiv_gap:
                        time.sleep(self.arxiv_gap)
                    asked = True
                    try:
                        x = self._arxiv_status(aid)
                        with self.hub.store.tx() as c:
                            if token and not self._owns(c, pid, token):
                                return
                            c.execute("INSERT OR REPLACE INTO doi_checks(lab,doi,result,at) VALUES (?,?,?,?)", (lab, "arxiv:" + aid, json.dumps(x), self.hub.now()))
                    except Exception as e:
                        x = {"failed": type(e).__name__ if not isinstance(e, PaperError) else str(e)}
                if x.get("failed"):
                    state, says = "unknown", f"Couldn't read arXiv's record of {aid} ({x['failed']}). Dig again to retry."
                elif x["withdrawn"]:
                    state, says = "fails", f"arXiv {aid} was withdrawn (v{x['latest']}" + (f", {x['when']}" if x.get("when") else "") + ")."
                else:
                    state, says = "holds", f"Not withdrawn on arXiv ({aid}, latest version v{x['latest']})."
                with self.hub.store.tx() as c:
                    if token and not self._owns(c, pid, token):
                        return
                    c.execute("DELETE FROM paper_checks WHERE paper=? AND ref=? AND kind='withdrawal' AND state='unknown'", (pid, r["key"]))
                    c.execute("INSERT OR IGNORE INTO paper_checks(paper,claim,ref,kind,state,says,by,created) VALUES (?,?,?,?,?,?,?,?)",
                              (pid, None, r["key"], "withdrawal", state, says, None, self.hub.now()))
            # its published version, if it has one: found only on an exact fit, then checked for a retraction
            if r["found"] is not None or not r["title"] or budget[0] < 1:
                continue
            want = norm_title(r["title"])
            if len(want) < 8:
                continue
            budget[0] -= 1
            try:
                cands = self.find(r["title"]) or []
            except Exception:
                continue                               # no answer: the next dig looks again
            fits = self._fits(r, want, cands, published=True)
            dois = {p["doi"].lower() for p in fits}
            with self.hub.store.tx() as c:
                if token and not self._owns(c, pid, token):
                    return
                if len(dois) == 1:
                    p = fits[0]
                    c.execute("UPDATE paper_refs SET doi=?, found=? WHERE paper=? AND key=? AND doi IS NULL",
                              (p["doi"], f"Published version found by its title, year and first author in {p.get('source') or 'OpenAlex'}: "
                               f"{p.get('title')} ({p.get('year')})", pid, r["key"]))
                else:
                    c.execute("UPDATE paper_refs SET found=? WHERE paper=? AND key=?",
                              ("No published version found: more than one paper fits." if len(dois) > 1
                               else "No published version found with this title, year and first author.", pid, r["key"]))

    def _retractions(self, pid: str, budget: list, token: str = "") -> None:
        import time
        asked = False
        with self.hub.store.ro() as c:
            cited = self._cited(c, pid)
            lab = c.execute("SELECT lab FROM papers WHERE id=?", (pid,)).fetchone()["lab"]
            done = {r["ref"] for r in c.execute("SELECT ref FROM paper_checks WHERE paper=? AND kind='retraction' AND state!='unknown'", (pid,))}
            refs = [dict(r) for r in c.execute("SELECT key, doi FROM paper_refs WHERE paper=? AND doi IS NOT NULL ORDER BY n", (pid,))
                    if r["key"] in cited and r["key"] not in done]
        for r in refs:
            doi = r["doi"].lower()
            with self.hub.store.ro() as c:                # this lab's own recent check: nothing about other labs shows
                hit = c.execute("SELECT result FROM doi_checks WHERE lab=? AND doi=? AND at>?", (lab, doi, self.hub.now() - DOI_FRESH)).fetchone()
            if hit:
                x = json.loads(hit["result"])
            elif budget[0] < 2:                         # a DOI check is two requests: never start one the budget can't pay for
                return
            else:
                budget[0] -= 2
                if asked and self.doi_gap:
                    time.sleep(self.doi_gap)
                asked = True
                try:
                    x = self.integrity(r["doi"])
                except Exception as e:
                    x = {"retracted": False, "notices": [], "checked": [], "failed": [str(e)[:80]]}
                if x.get("checked") and not x.get("failed"):   # only a complete answer is reused, written by the lease's owner
                    with self.hub.store.tx() as c:
                        if token and not self._owns(c, pid, token):
                            return
                        prior = c.execute("SELECT result FROM doi_checks WHERE lab=? AND doi=?", (lab, doi)).fetchone()
                        if not (prior and json.loads(prior["result"]).get("retracted") and not x.get("retracted")):
                            c.execute("INSERT OR REPLACE INTO doi_checks(lab,doi,result,at) VALUES (?,?,?,?)", (lab, doi, json.dumps(x), self.hub.now()))
            if x.get("retracted"):
                when = x["notices"][0].get("date") if x.get("notices") else None
                state, says = "fails", f"{r['doi']} was retracted" + (f" ({when})" if when else "") + "."
            elif x.get("failed"):                      # one source didn't answer: not a clean bill
                state, says = "unknown", (f"Only {', '.join(x.get('checked') or []) or 'no source'} answered for {r['doi']}; "
                                          f"{'; '.join(x['failed'])}. Dig again to retry.")
            elif x.get("notices"):
                state, says = "holds", f"{r['doi']} has a {x['notices'][0]['type']}, not a retraction: read it before relying on the source."
            elif x.get("checked"):
                state, says = "holds", f"No retraction or correction found for {r['doi']} ({', '.join(x['checked'])})."
            else:
                state, says = "unknown", f"Couldn't check {r['doi']}: no answer. Dig again to retry."
            with self.hub.store.tx() as c:
                if token and not self._owns(c, pid, token):
                    return
                c.execute("DELETE FROM paper_checks WHERE paper=? AND ref=? AND kind='retraction' AND state='unknown'", (pid, r["key"]))
                c.execute("INSERT OR IGNORE INTO paper_checks(paper,claim,ref,kind,state,says,by,created) VALUES (?,?,?,?,?,?,?,?)",
                          (pid, None, r["key"], "retraction", state, says, None, self.hub.now()))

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

    @app.post("/papers/{pid}/claims/{cid}/mark")
    def mark(pid: str, cid: str, body: MarkIn, me: dict = Depends(auth)):
        return guard(papers.mark, person(me)["handle"], pid, cid, body.agree, body.note)
