"""A paper's claims and references from arXiv's own HTML (LaTeXML), so the hub doesn't maintain a TeX reader.

arXiv converts most papers to HTML with LaTeXML (arxiv.org/html/<id>v<N>; ar5iv.labs.arxiv.org for older ones):
macros are expanded, verbatim is handled, and every citation is a <cite class="ltx_cite"> whose links point at the
paper's own reference list (<li id="bib.bibN" class="ltx_bibitem">). This module reads that structure with the
standard library's HTML parser and nothing else:

- paragraphs (<p class="ltx_p">) become text; inline math becomes its alttext (its LaTeX); figures, tables and
  display equations are skipped; a footnote's words are kept in brackets, as the LaTeX path does;
- a <cite> keeps its visible words in the sentence ("[3, 4]" or "Smith et al.") and records the bib ids it links to;
- section headings (ltx_title_section and below) say which section each sentence is in;
- each bibliography entry's text, its links (DOI and arXiv) and a title guess.

It never trusts a conversion silently: `quality()` reports LaTeXML's error markers, a missing bibliography, and how
many citations it found, so the caller can fall back to the LaTeX source and say so.
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Optional

SKIP = {"figure", "table", "script", "style", "svg", "nav", "header", "footer"}
DOI = re.compile(r"(?:doi\.org/|doi:\s*)(10\.\d{4,9}/[^\s\"'<>]+)", re.I)
ARXIV = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})|arXiv[:\s]+(\d{4}\.\d{4,5})", re.I)


VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class _Reader(HTMLParser):
    """One pass. Skipping starts at an element (a figure, a table, an equation, a number tag) and ends exactly when
    that element closes: the skip remembers how deep it began."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list = []                 # (tag, classes) of open elements
        self.skip_at: Optional[int] = None    # stack depth at which skipping began
        self.section: Optional[str] = None
        self.heading: Optional[list] = None   # words of the heading being read
        self.para: Optional[list] = None      # pieces of the paragraph being read
        self.paras: list = []                 # (section, [pieces])
        self.cite: Optional[dict] = None      # the <cite> being read: its visible words and bib ids
        self.note = 0                         # depth inside a footnote
        self.bib: Optional[dict] = None       # the bibliography entry being read
        self.bibs: list = []
        self.math_at: Optional[int] = None    # stack depth of the <math> being passed over
        self.errors = 0

    def _skips(self, tag, cls) -> bool:
        return (tag in SKIP or "ltx_equation" in cls or "ltx_equationgroup" in cls or "ltx_note_mark" in cls
                or ("ltx_tag" in cls and (self.heading is not None or self.bib is not None or self.note > 0)))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = set((a.get("class") or "").split())
        if "ltx_ERROR" in cls:
            self.errors += 1
        if tag in VOID:
            return
        self.stack.append((tag, cls))
        if self.skip_at is not None or self.math_at is not None:
            return
        if self._skips(tag, cls):
            self.skip_at = len(self.stack)
            return
        if tag == "math":                     # inline math: its LaTeX, once; what's inside is passed over
            self.math_at = len(self.stack)
            if self.para is not None and a.get("display") != "block":
                self._put(" " + (a.get("alttext") or "") + " ")
            return
        if tag in ("h2", "h3", "h4", "h5") and cls & {"ltx_title_section", "ltx_title_subsection", "ltx_title_subsubsection", "ltx_title_paragraph"}:
            self.heading = []
        elif "ltx_note" in cls and "ltx_role_footnote" in cls and self.para is not None:
            self.note += 1
            self._put(" (")
        elif tag == "p" and "ltx_p" in cls and self.bib is None and not self.note:
            self.para = []
        elif tag == "cite" and "ltx_cite" in cls and self.para is not None:
            self.cite = {"words": [], "keys": []}
        elif tag == "a" and self.cite is not None:
            href = a.get("href") or ""
            if href.startswith("#bib."):
                self.cite["keys"].append(href[1:])
        elif tag == "li" and "ltx_bibitem" in cls:
            self.bib = {"key": a.get("id") or "", "words": [], "links": []}
        elif tag == "a" and self.bib is not None and a.get("href"):
            self.bib["links"].append(a["href"])

    def handle_endtag(self, tag):
        if tag in VOID or not any(t == tag for t, _ in self.stack):
            return                            # a stray end tag: nothing it closes
        while self.stack:
            t, cls = self.stack.pop()
            depth = len(self.stack) + 1       # the depth this element had
            if self.skip_at is not None:
                if depth <= self.skip_at:
                    self.skip_at = None       # the skipped element itself closed
            elif self.math_at is not None:
                if depth <= self.math_at:
                    self.math_at = None
            else:
                self._close(t, cls)
            if t == tag:
                return

    def _close(self, t, cls):
        if t in ("h2", "h3", "h4", "h5") and self.heading is not None:
            self.section = " ".join("".join(self.heading).split()) or self.section
            self.heading = None
        elif "ltx_note" in cls and "ltx_role_footnote" in cls and self.note:
            self.note -= 1
            self._put(") ")
        elif t == "p" and "ltx_p" in cls and self.para is not None and not self.note:
            self.paras.append((self.section, self.para))
            self.para = None
        elif t == "cite" and self.cite is not None:
            c, self.cite = self.cite, None
            if self.para is not None:
                self.para.append(("cite", "".join(c["words"]).strip(), c["keys"]))
        elif t == "li" and self.bib is not None and "ltx_bibitem" in cls:
            self.bibs.append(self.bib)
            self.bib = None

    def handle_data(self, data):
        if self.skip_at is not None or self.math_at is not None:
            return
        if self.heading is not None:
            self.heading.append(data)
        elif self.cite is not None:
            self.cite["words"].append(data)
        elif self.para is not None:
            self._put(data)
        elif self.bib is not None:
            self.bib["words"].append(data)

    def _put(self, s):
        if self.para is not None:
            self.para.append(("text", s))


ABBREV = ("et al.", "e.g.", "i.e.", "cf.", "Fig.", "Figs.", "Eq.", "Eqs.", "Sec.", "Tab.", "vs.", "resp.", "approx.", "No.")
OPEN, CLOSE, DOT = "⟦", "⟧", "․"


def _sentences(text: str) -> list:
    t = text
    for a in ABBREV:
        t = t.replace(a, a.replace(".", DOT))
    t = re.sub(r"\b([A-Z])\.(?=\s)", "\\1" + DOT, t)
    ends = r"(?:(?<=[.!?])|(?<=[.!?][)\"”\]]))"
    return [x.replace(DOT, ".") for x in re.split(ends + r"\s+(?=[A-Z" + OPEN + r"(\"“\[Α-Ω])", t)]


def read(page: str) -> dict:
    """{claims: [{section, text, keys}], refs: {key: {n, text, title, doi, arxiv, year}}, quality: {...}}."""
    r = _Reader()
    r.feed(page[:8_000_000])
    r.close()
    claims = []
    for section, pieces in r.paras:
        text = ""
        for p in pieces:
            if p[0] == "text":
                text += p[1]
            else:                              # the cite's own words stay; its ids ride along unseen
                _, words, keys = p
                text += (words or "") + (OPEN + ",".join(keys) + CLOSE if keys else "")
        text = " ".join(html.unescape(text).split())
        for sent in _sentences(text):
            keys = [k for grp in re.findall(OPEN + "([^" + CLOSE + "]*)" + CLOSE, sent) for k in grp.split(",") if k]
            if not keys:
                continue
            shown = " ".join(re.sub(OPEN + "[^" + CLOSE + "]*" + CLOSE, "", sent).split())
            claims.append({"section": section, "text": shown[:2000], "keys": list(dict.fromkeys(keys))})
    refs = {}
    for i, b in enumerate(r.bibs):
        words = " ".join("".join(b["words"]).split())
        doi = next((m.group(1) for link in b["links"] for m in [DOI.search(link)] if m), None) or (DOI.search(words).group(1) if DOI.search(words) else None)
        ax = next((m.group(1) or m.group(2) for link in b["links"] + [words] for m in [ARXIV.search(link)] if m), None)
        quoted = re.search(r"[“\"]([^”\"]{8,400}?)[,.]?[”\"]", words)
        parts = [p.strip() for p in re.split(r"(?<=[a-z0-9\)])\.\s+", words) if p.strip()]
        title = quoted.group(1).strip() if quoted else (parts[1].rstrip(".") if len(parts) > 1 else None)
        year = re.search(r"\b(19[5-9]\d|20[0-4]\d)\b", words)
        refs[b["key"]] = {"n": i + 1, "text": words[:600], "title": title, "doi": doi.rstrip(".,") if doi else None,
                          "arxiv": ax, "year": int(year.group(1)) if year else None}
    cites = sum(len(c["keys"]) for c in claims)
    return {"claims": claims, "refs": refs,
            "quality": {"errors": r.errors, "refs": len(refs), "claims": len(claims), "cites": cites,
                        "unresolved": sum(1 for c in claims for k in c["keys"] if k not in refs)}}
