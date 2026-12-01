"""Open a paper: the paper is the workspace.

A researcher gives an arXiv id. The hub reads the paper's LaTeX source itself and finds every sentence that cites
another paper, matched to its entry in the paper's own reference list (with the DOI or arXiv id when the entry has
one). Each such sentence is a claim. Checks run on claims and leave their result on them:

- retraction: was a cited source retracted or corrected? (Crossref and OpenAlex, literature.integrity: code, no model)
- source says this: does the cited source really say what the sentence cites it for? (an agent quotes the passage,
  the hub verifies the quote; a rival agent checks: a later step)
- the researcher's own mark: "I looked, and I agree" or "I looked, and I disagree", kept under their name.

Nothing here decides for the researcher: each check says what it found, and where.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, arxiv TEXT NOT NULL, title TEXT NOT NULL, by TEXT NOT NULL,
  source_sha256 TEXT NOT NULL, created REAL NOT NULL, digging INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS papers_by_lab ON papers(lab, created);
CREATE TABLE IF NOT EXISTS paper_refs(
  paper TEXT NOT NULL, key TEXT NOT NULL, n INTEGER NOT NULL, text TEXT NOT NULL, title TEXT, doi TEXT, arxiv TEXT,
  found TEXT, PRIMARY KEY(paper, key));
CREATE TABLE IF NOT EXISTS paper_claims(
  id TEXT PRIMARY KEY, paper TEXT NOT NULL, n INTEGER NOT NULL, section TEXT, text TEXT NOT NULL, keys TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS paper_claims_by_paper ON paper_claims(paper, n);
CREATE TABLE IF NOT EXISTS paper_checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, paper TEXT NOT NULL, claim TEXT, ref TEXT, kind TEXT NOT NULL,
  state TEXT NOT NULL, says TEXT NOT NULL, by TEXT, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS paper_checks_by_paper ON paper_checks(paper, id);
"""
CLAIMS_MAX = 2000
REFS_MAX = 1000
CITE = re.compile(r"\\(?:cite|citep|citet|citealp|citealt|parencite|textcite|autocite|footcite|citeauthor|citeyear)\*?"
                  r"(?:\[[^\]]*\]){0,2}\{([^}]*)\}")
SECTION = re.compile(r"\\(?:sub){0,2}section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}")
DOI = re.compile(r"\b(10\.\d{4,9}/[^\s},\\]+)")
ARXIV = re.compile(r"(?:arXiv[:\s]*|arxiv\.org/abs/|\\field\{eprint\}\{)\s*(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
MARK = "\u27e6{}\u27e7"                            # a citation's place in a sentence, while the LaTeX around it is cleaned


class PaperError(Exception):
    pass


class PaperIn(BaseModel):
    arxiv: str = Field(min_length=4, max_length=80)


class MarkIn(BaseModel):
    agree: bool
    note: str = Field(default="", max_length=600)


# ------------------------------------------------------------ reading LaTeX
def clean(tex: str) -> str:
    """LaTeX to plain reading text: commands that wrap words keep the words; the rest goes."""
    s = tex.replace("~", " ").replace("\\\\", " ").replace("\\%", "%").replace("\\&", "&").replace("\\_", "_")
    s = re.sub(r"\\(?:label|ref|eqref|cref|Cref|autoref|footnote|url|href)\{[^{}]*\}(?:\{[^{}]*\})?", "", s)
    for _ in range(6):                                 # \emph{x} → x, from the inside out
        t = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?\{([^{}]*)\}", r"\1", s)
        if t == s:
            break
        s = t
    s = re.sub(r"\\[a-zA-Z]+\*?", "", s)
    s = s.replace("{", "").replace("}", "")
    return " ".join(s.split())


def body(tex: str) -> str:
    """The text a reader reads: after \\begin{document}, before the bibliography."""
    m = re.search(r"\\begin\{document\}", tex)
    s = tex[m.end():] if m else tex
    m = re.search(r"\\(?:bibliography|printbibliography|begin\{thebibliography\})|\\end\{document\}", s)
    s = s[:m.start()] if m else s
    s = re.sub(r"\\begin\{(figure|table|equation|align|algorithm)\*?\}.*?\\end\{\1\*?\}", " ", s, flags=re.S)
    return s


def claims_of(tex: str) -> list:
    """Every sentence that cites something: [{section, text, keys}], in reading order."""
    s = body(re.sub(r"(?<!\\)%.*", "", tex))           # comments aren't text, even when they cite
    marks = []                                         # section changes, by position
    for m in SECTION.finditer(s):
        marks.append((m.start(), clean(m.group(1))))
    out = []
    for para_m in re.finditer(r"(?:(?!\n\s*\n).)+", s, flags=re.S):
        para = para_m.group(0)
        if not CITE.search(para):
            continue
        at = para_m.start() + CITE.search(para).start()   # the heading in force where the paragraph first cites
        section = next((name for pos, name in reversed(marks) if pos <= at), None)
        keyed = CITE.sub(lambda m: MARK.format(",".join(k.strip() for k in m.group(1).split(",") if k.strip())), SECTION.sub(" ", para))
        text = clean(keyed)
        for sent in re.split(r"(?<=[.!?])\s+(?=[A-Z\u27e6(\"“])", text):
            keys = [k for grp in re.findall("\u27e6([^\u27e7]*)\u27e7", sent) for k in grp.split(",") if k]
            if not keys:
                continue
            shown = re.sub("\\s*\u27e6([^\u27e7]*)\u27e7", lambda m: " [" + ", ".join(m.group(1).split(",")) + "]", sent).strip()
            out.append({"section": section, "text": shown[:2000], "keys": list(dict.fromkeys(keys))})
            if len(out) >= CLAIMS_MAX:
                return out
    return out


def refs_of(bbl: str) -> dict:
    """The paper's own reference list, from its compiled .bbl (natbib's \\bibitem or biblatex's \\entry):
    {key: {n, text, title, doi, arxiv}}."""
    out = {}
    if "\\entry{" in bbl:                               # biblatex
        for m in re.finditer(r"\\entry\{([^}]+)\}\{[^}]*\}\{[^}]*\}(.*?)\\endentry", bbl, flags=re.S):
            key, e = m.group(1).strip(), m.group(2)
            title = re.search(r"\\field\{title\}\{((?:[^{}]|\{[^{}]*\})*)\}", e)
            doi = re.search(r"\\verb\{doi\}\s*\\verb\s*(\S+)", e) or DOI.search(e)
            ax = ARXIV.search(e)
            out[key] = {"n": len(out) + 1, "text": clean(e)[:600], "title": clean(title.group(1)) if title else None,
                        "doi": (doi.group(1).rstrip(".") if doi else None), "arxiv": ax.group(1) if ax else None}
            if len(out) >= REFS_MAX:
                break
        return out
    parts = re.split(r"\\bibitem(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?\{([^}]+)\}", bbl)
    for i in range(1, len(parts) - 1, 2):
        key, e = parts[i].strip(), parts[i + 1].split("\\end{thebibliography}")[0]
        blocks = [clean(b) for b in re.split(r"\\newblock", e)]
        quoted = re.search(r"``(.+?)(?:,|\.)?''", e, flags=re.S)           # IEEE style: ``Title,'' in Venue
        doi, ax = DOI.search(e), ARXIV.search(e)
        out[key] = {"n": len(out) + 1, "text": " ".join(b for b in blocks if b)[:600],
                    "title": clean(quoted.group(1)) if quoted else
                             ((re.sub(r"^[`'\"]+|[`'\",.]+$", "", blocks[1]).strip() or None) if len(blocks) > 1 and blocks[1] else None),
                    "doi": doi.group(1).rstrip(".") if doi else None, "arxiv": ax.group(1) if ax else None}
        if len(out) >= REFS_MAX:
            break
    return out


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
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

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
        try:
            title, tex, bbl = L.arxiv_source(arxiv, fetch=self.fetch, with_refs=True)
        except L.FetchError as e:
            raise PaperError(str(e)) from None
        aid = re.sub(r"^(arXiv:|arxiv:|https?://arxiv\.org/(abs|pdf)/)", "", arxiv.strip()).removesuffix(".pdf")
        claims, refs = claims_of(tex), refs_of(bbl)
        if not claims:
            raise PaperError("No sentence in this paper's source cites anything the hub could find.")
        pid, now = "pa_" + uuid.uuid4().hex[:10], self.hub.now()
        with self.hub.store.tx() as c:
            c.execute("INSERT INTO papers(id,lab,arxiv,title,by,source_sha256,created) VALUES (?,?,?,?,?,?,?)",
                      (pid, lab["id"], aid, clean(title)[:400], me, hashlib.sha256((tex + bbl).encode()).hexdigest(), now))
            for key, r in refs.items():
                c.execute("INSERT INTO paper_refs(paper,key,n,text,title,doi,arxiv) VALUES (?,?,?,?,?,?,?)",
                          (pid, key, r["n"], r["text"], r["title"], r["doi"], r["arxiv"]))
            for i, cl in enumerate(claims):
                c.execute("INSERT INTO paper_claims(id,paper,n,section,text,keys) VALUES (?,?,?,?,?,?)",
                          ("pc_" + uuid.uuid4().hex[:10], pid, i + 1, cl["section"], cl["text"], json.dumps(cl["keys"])))
        return self.get(me, pid)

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
                mine = [k for k in checks if k["claim"] == cl["id"] or (k["ref"] in keys and k["claim"] is None)]
                claims.append({"id": cl["id"], "n": cl["n"], "section": cl["section"], "text": cl["text"],
                               "cites": [{"key": k, **({x: refs[k][x] for x in ("n", "title", "doi", "arxiv")} if k in refs else {"missing": True})}
                                         for k in keys],
                               "checks": [{x: k[x] for x in ("kind", "state", "says", "by", "created", "ref")} for k in mine]})
        counts = {s: sum(1 for cl in claims if self.state(cl) == s) for s in ("holds", "doesnt", "checking", "unchecked")}
        return {"id": p["id"], "lab": p["lab"], "arxiv": p["arxiv"], "title": p["title"], "by": p["by"], "created": p["created"],
                "source_sha256": p["source_sha256"], "digging": bool(p["digging"]), "claims": claims,
                "refs": list(refs.values()), "counts": counts,
                "unopened": sum(1 for r in refs.values() if not r["doi"] and not r["arxiv"])}

    @staticmethod
    def state(cl: dict) -> str:
        """A claim's state, from its checks: a failing one decides; then all holding; else still being checked."""
        ks = cl["checks"]
        if any(k["state"] == "fails" for k in ks):
            return "doesnt"
        if ks and all(k["state"] == "holds" for k in ks):
            return "holds"
        return "checking" if ks else "unchecked"

    # ------------------------------------------------------------ checks
    def dig(self, me: str, pid: str) -> dict:
        """Start the checks that need no model: each cited source with a DOI is looked up for a retraction or a
        correction. Runs in the background; each result lands on the claims citing that source."""
        with self.hub.store.tx() as c:
            p = c.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
            if not p:
                raise PaperError(f"No paper {pid}.")
            self._lab(c, me, p["lab"])
            if p["digging"]:
                return {"started": False, "said": "Already digging through this paper's references."}
            c.execute("UPDATE papers SET digging=1 WHERE id=?", (pid,))
        if self.background:
            threading.Thread(target=self._retractions, args=(pid,), daemon=True, name="relay-paper-dig").start()
        else:
            self._retractions(pid)
        return {"started": True, "said": "Finding each cited source, then checking it for a retraction or correction."}

    def _resolve(self, pid: str) -> None:
        """A reference with no DOI or arXiv id in the paper's list is looked up by its title, and taken only on a
        near-exact title match, so a check never runs on the wrong paper."""
        import difflib
        norm = lambda t: " ".join(re.findall(r"[a-z0-9]+", (t or "").lower()))
        with self.hub.store.ro() as c:
            todo = [dict(r) for r in c.execute("SELECT key, title FROM paper_refs WHERE paper=? AND doi IS NULL AND arxiv IS NULL "
                                               "AND found IS NULL AND title IS NOT NULL ORDER BY n", (pid,))]
        for r in todo:
            if len(norm(r["title"])) < 12:
                continue
            try:
                cands = self.find(r["title"]) or []
            except Exception:
                cands = []
            best, score = None, 0.0
            for p in cands:
                sc = difflib.SequenceMatcher(None, norm(r["title"]), norm(p.get("title"))).ratio()
                if sc > score:
                    best, score = p, sc
            with self.hub.store.tx() as c:
                if best and score >= 0.92 and (best.get("doi") or best.get("arxiv_id")):
                    c.execute("UPDATE paper_refs SET doi=?, arxiv=?, found=? WHERE paper=? AND key=?",
                              (best.get("doi"), best.get("arxiv_id"), f"Found by its title in {best.get('source') or 'OpenAlex'} "
                               f"(match {score:.2f}): {best.get('title')}", pid, r["key"]))
                else:
                    c.execute("UPDATE paper_refs SET found=? WHERE paper=? AND key=?",
                              ("Not found by its title: no near-exact match.", pid, r["key"]))

    def _retractions(self, pid: str) -> None:
        try:
            self._resolve(pid)
            with self.hub.store.ro() as c:
                refs = [dict(r) for r in c.execute("SELECT key, doi FROM paper_refs WHERE paper=? AND doi IS NOT NULL ORDER BY n", (pid,))]
            for r in refs:
                try:
                    x = self.integrity(r["doi"])
                except Exception as e:
                    x = {"retracted": False, "notices": [], "checked": [], "failed": [str(e)[:80]]}
                if x.get("retracted"):
                    state, says = "fails", f"{r['doi']} was retracted" + (f" ({x['notices'][0].get('date')})" if x.get("notices") and x["notices"][0].get("date") else "") + "."
                elif x.get("notices"):
                    state, says = "holds", f"{r['doi']} has a {x['notices'][0]['type']}, not a retraction: read it before relying on the source."
                elif x.get("checked"):
                    state, says = "holds", f"No retraction or correction found for {r['doi']} ({', '.join(x['checked'])})."
                else:
                    state, says = "unknown", f"Couldn't check {r['doi']}: {'; '.join(x.get('failed') or []) or 'no answer'}."
                with self.hub.store.tx() as c:
                    c.execute("INSERT INTO paper_checks(paper,claim,ref,kind,state,says,by,created) VALUES (?,?,?,?,?,?,?,?)",
                              (pid, None, r["key"], "retraction", state, says, None, self.hub.now()))
        finally:
            with self.hub.store.tx() as c:
                c.execute("UPDATE papers SET digging=0 WHERE id=?", (pid,))

    def mark(self, me: str, pid: str, cid: str, agree: bool, note: str) -> dict:
        """The researcher's own look at a claim, kept under their name. It never overwrites a check."""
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
