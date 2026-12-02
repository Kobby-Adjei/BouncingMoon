"""A paper's claims and references from arXiv's own HTML (LaTeXML), so the hub doesn't maintain a TeX reader.

arXiv converts most papers to HTML with LaTeXML (arxiv.org/html/<id>v<N>; ar5iv.labs.arxiv.org for older ones):
macros are expanded, verbatim is handled, and every citation is a <cite class="ltx_cite"> whose links point at the
paper's own reference list (<li id="bib.bibN" class="ltx_bibitem">). This module reads that structure with the
standard library's HTML parser and nothing else:

- paragraphs (<p class="ltx_p">) become text; inline math becomes its alttext (its LaTeX) wherever it sits (in a
  sentence, a citation or a heading); figures, tables and display equations are skipped; a footnote's words are
  kept in brackets;
- a <cite> keeps its visible words and the reference ids it links to, as one unit: a sentence is never split
  inside a citation, and the ids travel with their own sentence;
- section headings say which section each sentence is in, scoped to their own <section>;
- each bibliography entry's text, its blocks, its links (DOI and arXiv, read by host and path) and a title.

Every piece of state belongs to an element on the stack and ends when that element ends, including the closings
HTML leaves implicit (a new <p> ends an open one, a new <li> its sibling). It never trusts a conversion silently:
`quality` reports LaTeXML's error markers, citations that point nowhere, citations it saw but couldn't place in a
sentence, anything still open at the end of the page (which would mean the rest was skipped), and when a limit was
reached, so the caller can fall back to the LaTeX source and say why.
"""
from __future__ import annotations

import re
from collections import Counter
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import unquote, urlsplit

SKIP = {"figure", "table", "script", "style", "svg", "nav", "header", "footer", "noscript", "template"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
# a start tag that ends an open <p>, as HTML's parser would; scope stops at these
P_CLOSERS = {"address", "article", "aside", "blockquote", "details", "div", "dl", "fieldset", "figcaption", "figure",
             "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p",
             "pre", "section", "table", "ul"}
P_SCOPE = {"table", "td", "th", "caption", "button", "object", "svg", "math", "template"}
LI_STOP = {"ul", "ol", "table", "td", "th", "section", "article", "body"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
HEAD_CLASSES = {"ltx_title_section", "ltx_title_subsection", "ltx_title_subsubsection", "ltx_title_paragraph",
                "ltx_title_appendix", "ltx_title_chapter", "ltx_title_abstract"}
DESTS = ("title", "heading", "cite", "para", "bib")
MAX_DEPTH = 1500
RAW_BIBS = 4000                             # entries read before de-duplication (REFS_MAX applies to distinct ones)
SCAN = 200                                  # how far up an implied closing looks: real pages nest a few levels
CLAIMS_MAX = 2000
REFS_MAX = 1000
PAGE_MAX = 8_000_000
S, E = "", ""                   # a citation's place in a sentence: private-use characters, stripped from the page
_PUA = {ord(S): None, ord(E): None}


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list = []               # [tag, classes, role, payload]
        self.open = Counter()               # open elements by tag: a stray end tag is O(1) to dismiss
        self.roles = Counter()              # open elements by role
        self.dests: list = []               # entries whose text is being collected, innermost last
        self.sections: list = []            # open <section> entries, innermost last
        self.top_label: Optional[str] = None
        self.paras: list = []               # (section, [pieces])
        self.bibs: list = []
        self.title = ""
        self.errors = 0
        self.cites = 0                      # <cite> elements outside skipped parts
        self.cites_placed = 0               # ...that sat in a paragraph, so their sentence is known
        self.unlinked = 0                   # ...with no link to anything
        self.too_deep = 0
        self.swallowed = 0                  # figures or formulas whose end tag never came
        self.bibs_cut = False

    # -------------------------------------------------------------- state
    def _section(self) -> Optional[str]:
        for s in reversed(self.sections):
            if s[3]["label"]:
                return s[3]["label"]
        return self.top_label

    def _dest(self):
        return self.dests[-1] if self.dests else None

    def _emit(self, s: str) -> None:
        d = self._dest()
        if d is None:
            return
        role, p = d[2], d[3]
        if role == "para":
            p["pieces"].append(("text", s))
        elif role == "bib":
            p["blocks"][-1].append(s) if p["blocks"] else p["blocks"].append([s])
        else:
            p["words"].append(s)

    def _hidden(self) -> bool:
        return self.roles["skip"] > 0 or self.roles["math"] > 0

    def _innermost(self, role: str):
        for e in reversed(self.stack):
            if e[2] == role:
                return e
        return None

    # -------------------------------------------------------------- closing
    def _pop_to(self, n: int) -> None:
        """Close every element above stack position n (exclusive), innermost first."""
        while len(self.stack) > n:
            e = self.stack.pop()
            self.open[e[0]] -= 1
            if e[2]:
                self.roles[e[2]] -= 1
                self._finish(e)

    def _close_to(self, i: int) -> None:
        """Close stack[i] and everything above it. A figure or formula closed only because something around it
        closed never got its own end tag: what came after it was skipped, and that's counted."""
        self.swallowed += sum(1 for x in self.stack[i + 1:] if x[2] in ("skip", "math"))
        self._pop_to(i)

    def _finish(self, e) -> None:
        tag, cls, role, p = e
        if role in DESTS:
            self.dests = [x for x in self.dests if x is not e] if not (self.dests and self.dests[-1] is e) else self.dests[:-1]
        if role == "section":
            self.sections = [x for x in self.sections if x is not e]
        elif role == "heading":
            label = " ".join("".join(p["words"]).split())
            if label:
                own = self.sections[-1] if self.sections else None
                if own is not None:
                    own[3]["label"] = label
                else:
                    self.top_label = label
        elif role == "title":
            self.title = " ".join("".join(p["words"]).split())
        elif role == "note":
            self._emit(") ")
        elif role == "para":
            self.paras.append((p["section"], p["pieces"]))
        elif role == "cite":
            para = self._innermost("para")
            if para is not None:
                para[3]["pieces"].append(("cite", "".join(p["words"]), p["keys"]))
                self.cites_placed += 1
            if not p["keys"]:
                self.unlinked += 1
        elif role == "bibblock":
            p["blocks"].append([])          # what follows a block is its own block, never run into it
        elif role == "bib":
            if len(self.bibs) < RAW_BIBS:
                self.bibs.append(p)
            else:
                self.bibs_cut = True

    def _implied(self, tag: str, cls: set) -> None:
        if tag in P_CLOSERS and self.open["p"] and not self.roles["note"]:   # a footnote's own paragraphs stay inside it
            for i in range(len(self.stack) - 1, max(-1, len(self.stack) - 1 - SCAN), -1):
                t = self.stack[i][0]
                if t == "p":
                    self._close_to(i)
                    break
                if t in P_SCOPE:
                    break
        if tag == "li" and self.open["li"]:
            for i in range(len(self.stack) - 1, max(-1, len(self.stack) - 1 - SCAN), -1):
                t = self.stack[i][0]
                if t == "li":
                    self._close_to(i)
                    break
                if t in LI_STOP:
                    break

    # -------------------------------------------------------------- parsing
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = set((a.get("class") or "").split())
        if "ltx_ERROR" in cls:
            self.errors += 1
        if tag in VOID:
            if tag == "br" and not self._hidden():
                self._emit(" ")
            return
        self._implied(tag, cls)
        if len(self.stack) >= MAX_DEPTH:
            self.too_deep += 1
            return
        role, p = None, None
        hidden = self._hidden()
        if not hidden and tag == "a" and self.roles["bib"] and a.get("href"):
            self._innermost("bib")[3]["links"].append(a["href"])          # whatever else the link is
        if hidden:
            pass
        elif tag in SKIP or cls & {"ltx_equation", "ltx_equationgroup", "ltx_note_mark"} or (
                "ltx_tag" in cls and (self.roles["heading"] or self.roles["bib"] or self.roles["note"])):
            role = "skip"
        elif tag == "math":
            role = "math"
            if a.get("display") != "block":
                self._emit((a.get("alttext") or "").translate(_PUA))   # the page's own spaces sit around it
        elif tag == "title" and not self.roles["para"]:
            role, p = "title", {"words": []}
        elif tag in ("section", "article"):
            role, p = "section", {"label": None}
        elif tag in HEADINGS and cls & HEAD_CLASSES and not self.roles["heading"]:
            role, p = "heading", {"words": []}
        elif "ltx_note" in cls and "ltx_role_footnote" in cls and self.roles["para"]:
            role = "note"
            self._emit(" (")
        elif tag == "p" and "ltx_p" in cls and not self.roles["para"] and not self.roles["bib"]:
            role, p = "para", {"pieces": [], "section": self._section()}
        elif tag == "cite" and "ltx_cite" in cls and not self.roles["bib"] and not self.roles["cite"]:
            self.cites += 1                 # (a citation inside a citation adds its links to the outer one)
            if self.roles["para"]:
                role, p = "cite", {"words": [], "keys": []}
        elif tag == "a" and self.roles["cite"]:
            href = a.get("href") or ""
            if href.startswith("#bib"):     # a reference; a link to a figure or an equation isn't a citation
                cite = self._innermost("cite")
                cite[3]["keys"].append(href[1:])
        elif tag == "li" and "ltx_bibitem" in cls:
            outer = self._innermost("bib")
            if outer is not None:           # an entry never holds another: the outer one ends here
                self._close_to(next(i for i in range(len(self.stack) - 1, -1, -1) if self.stack[i] is outer))
            role, p = "bib", {"key": a.get("id") or "", "blocks": [], "links": []}
        elif self.roles["bib"] and "ltx_bibblock" in cls:
            role, p = "bibblock", self._innermost("bib")[3]
            p["blocks"].append([])
        e = [tag, cls, role, p]
        self.stack.append(e)
        self.open[tag] += 1
        if role:
            self.roles[role] += 1
            if role in DESTS:
                self.dests.append(e)
            elif role == "section":
                self.sections.append(e)

    def handle_endtag(self, tag):
        if tag in VOID or not self.open[tag]:
            return                          # a stray end tag: nothing it closes
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                self._close_to(i)
                return

    def handle_data(self, data):
        if self._hidden():
            return
        self._emit(data.translate(_PUA))

    def finish(self) -> dict:
        """Close the page. What was still open says whether anything was lost: a figure or formula never closed
        swallowed everything after it."""
        self.close()
        swallowed = self.swallowed + self.roles["skip"] + self.roles["math"]
        left = sum(self.roles[r] for r in ("para", "cite", "bib", "note", "heading"))
        self._pop_to(0)
        return {"swallowed": swallowed, "unclosed": left}


ABBREV = ("et al.", "e.g.", "i.e.", "cf.", "Fig.", "Figs.", "Eq.", "Eqs.", "Sec.", "Tab.", "vs.", "resp.", "approx.", "No.")
LABEL_ABBREV = ABBREV + ("Inc.", "Ltd.", "Co.", "Corp.", "Jr.", "Sr.", "Univ.", "Dept.", "St.")
DOT = "․"
_PLACE = re.compile(S + r"(\d+)" + E)
_GLUED = re.compile(r"([.!?][)\"”\]]?(?:" + S + r"\d+" + E + r")+)\s+(?=[A-Z" + S + r"(\"“\[Α-Ω])")
_LEAD = re.compile(r"((?:" + S + r"\d+" + E + r"[\s,;]*)+)")
_END = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][)\"”\]]))\s+(?=[A-Z" + S + r"(\"“\[Α-Ω])")


def _sentences(text: str) -> list:
    t = text
    for a in ABBREV:
        t = t.replace(a, a.replace(".", DOT))
    t = re.sub(r"\b([A-Z])\.(?=\s)", "\\1" + DOT, t)
    t = _GLUED.sub("\\1\n", t)                    # "before.[3] Next": the citation ends the sentence it touches
    return [x.replace(DOT, ".") for part in t.split("\n") for x in _END.split(part)]


def _cite_unit(words: str):
    """(words shown, punctuation that belongs to the sentence): a label ending a sentence ("... Smith 2020.") gives
    its full stop back to the sentence, so the next sentence starts where it should."""
    w = " ".join(words.split())
    if w and w[-1] in ".!?" and not any(w.endswith(x) for x in LABEL_ABBREV) and not re.search(r"\b[A-Z]\.$", w):
        return w[:-1], w[-1]
    return w, ""


# -------------------------------------------------------------- references
_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
_DOI_TEXT = re.compile(r"(?:doi\.org/|\bdoi:?\s*)?\b(10\.\d{4,9}/[^\s\"'<>]+)", re.I)
_AX_NEW = r"\d{4}\.\d{4,5}(?![\d])"
_AX_OLD = r"[a-z][a-z\-]+(?:\.[A-Z]{2})?/\d{7}"
_AX_PATH = re.compile(r"^/(?:abs|pdf)/((?:" + _AX_NEW + "|" + _AX_OLD + r")(?:v\d+)?)(?:\.pdf)?/?$")   # the cited version is kept
_AX_TEXT = re.compile(r"\barXiv(?:\s+preprint)?\s*:?\s*(?:arXiv:)?\s*((?:" + _AX_NEW + "|" + _AX_OLD + r")(?:v\d+)?)", re.I)
_YEARISH = re.compile(r"^\(?\s*(?:19|20)\d\d[a-z]?\s*\)?$")


_PAIRS = {")": "(", "]": "[", "}": "{"}


def _trim_doi(d: str) -> str:
    """Punctuation the sentence put after a DOI goes; a bracket the DOI itself opened stays. One pass."""
    bal = {c: d.count(o) - d.count(c) for c, o in _PAIRS.items()}
    end = len(d)
    while end:
        ch = d[end - 1]
        if ch in ".,;:'\"":
            end -= 1
        elif ch in _PAIRS and bal[ch] < 0:
            bal[ch] += 1
            end -= 1
        else:
            break
    return d[:end]


_DOI_OK = re.compile(r"^10\.\d{4,9}/\S+$")


def _doi_of(links: list, words: str) -> Optional[str]:
    for link in links:
        try:
            u = urlsplit(link)
            host = u.hostname
        except ValueError:
            continue
        if host in _DOI_HOSTS:
            d = unquote(u.path.lstrip("/"))
            if _DOI_OK.match(d):
                return d                         # a resolver link is exact: nothing to trim
    m = _DOI_TEXT.search(words)
    return _trim_doi(m.group(1)) if m else None


def _arxiv_of(links: list, words: str) -> Optional[str]:
    for link in links:
        try:
            u = urlsplit(link)
            host = u.hostname
        except ValueError:
            continue
        if host in ("arxiv.org", "www.arxiv.org", "export.arxiv.org"):
            m = _AX_PATH.match(u.path)
            if m:
                return m.group(1)
    m = _AX_TEXT.search(words)
    return m.group(1) if m else None


_QUOTED = re.compile(r"[“\"]([^”\"]{8,400}?)[,.]?[”\"]")


def _title_of(blocks: list, words: str) -> Optional[str]:
    if len(blocks) > 1 and blocks[1]:                 # LaTeXML's \newblock: authors, then the title, then the venue
        q = _QUOTED.search(blocks[1])
        t = (q.group(1) if q else blocks[1]).strip().rstrip(".,").strip()
        if t and not _YEARISH.match(t):
            return t
    quoted = _QUOTED.search(words)
    if quoted:
        return quoted.group(1).strip()
    parts = [p.strip() for p in re.split(r"(?<=[a-z0-9\)])\.\s+", words) if p.strip()]
    rest = [p for p in parts[1:] if not _YEARISH.match(p)]
    return rest[0].rstrip(".") if rest else None


def read(page: str) -> dict:
    """{title, claims: [{section, text, keys}], refs: {key: {n, text, title, doi, arxiv, year}}, quality: {...}}."""
    if len(page) > PAGE_MAX:
        raise ValueError(f"the page is larger than {PAGE_MAX:,} characters")
    r = _Reader()
    r.feed(page)
    end = r.finish()
    claims, limited = [], False
    for section, pieces in r.paras:
        text, units = "", []
        for p in pieces:
            if p[0] == "text":
                text += p[1]
            else:
                shown, stop = _cite_unit(p[1])
                units.append((shown, p[2]))
                text += f"{S}{len(units) - 1}{E}{stop}"
        text = " ".join(text.split())              # (the parser already turned &amp; and the like into characters)
        sents = _sentences(text)
        for i in range(1, len(sents)):           # "...as shown.[3] Next" and "known. [3] Next": the citation closes the
            m = _LEAD.match(sents[i])             # sentence before; "[3] showed that" is its own sentence's subject
            if not m:
                continue
            owner = re.match(r"['’]s\b", sents[i][len(m.group(1).rstrip()):])     # "Smith et al. (2020)'s results": its own
            if not owner and not re.match(r"[a-z]", sents[i][m.end():]):
                sents[i - 1] += " " + m.group(1).strip()
                sents[i] = sents[i][m.end():]
        for sent in sents:
            idx = [int(i) for i in _PLACE.findall(sent)]
            keys = [k for i in idx for k in units[i][1]]
            if not idx:
                continue
            shown = " ".join(_PLACE.sub(lambda m: units[int(m.group(1))][0], sent).split())
            if not keys:
                continue
            if len(claims) >= CLAIMS_MAX:
                limited = True
                break
            claims.append({"section": section, "text": shown[:2000], "keys": list(dict.fromkeys(keys))})
    refs = {}
    limited = limited or r.bibs_cut
    for b in r.bibs:
        if b["key"] in refs:                     # the same entry twice: the first one counts
            continue
        if len(refs) >= REFS_MAX:
            limited = True
            break
        blocks = [t for t in (" ".join("".join(x).split()) for x in b["blocks"]) if t]
        words = " ".join(x for x in blocks if x)
        year = re.search(r"\b(19[5-9]\d|20[0-4]\d)\b", re.sub(r"https?://\S+", " ", _AX_TEXT.sub(" ", _DOI_TEXT.sub(" ", words))))   # never an id's digits
        title = _title_of(blocks, words)
        refs[b["key"]] = {"n": len(refs) + 1, "text": words[:600], "title": title[:400] if title else None,
                          "doi": _doi_of(b["links"], words), "arxiv": _arxiv_of(b["links"], words),
                          "year": int(year.group(1)) if year else None}
    links = sum(len(c["keys"]) for c in claims)
    return {"title": r.title, "claims": claims, "refs": refs,
            "quality": {"errors": r.errors, "refs": len(refs), "claims": len(claims), "cites": links,
                        "unresolved": sum(1 for c in claims for k in c["keys"] if k not in refs),
                        "outside": r.cites - r.cites_placed,       # citations not in any paragraph: not read
                        "unlinked": r.unlinked,                    # citations linking to nothing
                        "swallowed": end["swallowed"], "unclosed": end["unclosed"],
                        "too_deep": r.too_deep, "limited": limited, "citations": r.cites}}
