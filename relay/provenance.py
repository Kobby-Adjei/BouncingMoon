"""Provenance: every finding in a lab leaves a trail back to where it came from, and the hub checks the trail is real.

Models propose; the hub verifies and records. When an agent opens something (a page or PDF with fetch_url, a paper's
abstract with search_papers, a lab file with read_file, a run's output with run_code or experiment_status), the hub
keeps what it saw as *evidence*: a snapshot with its text, its address, when, and a hash. Agents can't edit evidence,
only cite it.

A finished task carries *claims*, each one of three kinds:

- source: a quote from a piece of evidence. The hub finds the quote in the evidence's text, allowing for what PDFs do
  to text (words split across lines, ligatures, spacing), and keeps where it matched. A quote that isn't there is
  refused, so the agent fixes it. A quote found only in a paper's abstract (full text paywalled) is accepted and
  marked so.
- run: a line from a run's output, matched the same way, so a number in a finding points at the run that printed it.
- inference: the agent's own reasoning. Allowed, and shown as unverified.

A check of a task can only say "holds" (or "partly") if the checker opened each cited source itself, in that check:
one model agreeing with another isn't a check. Prose without claims is still accepted; it just isn't evidence.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import tempfile
import unicodedata
import uuid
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
MATCH_MIN = 0.9                # share of the quote's words found in order in the evidence
SHORT = 4                      # a quote this short (a number, a name) must match exactly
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
NUMBER = re.compile(r"(?<![\w.])[-+]?\d+(?:[.,]\d+)*")          # with its sign: −2 isn't +2


def numbers_in(x: str) -> set:
    return {n.replace(",", "").lstrip("+") for n in NUMBER.findall(unicodedata.normalize("NFKC", x or "").replace("\u2212", "-"))}


def faithful(quote: str, passage: str) -> Optional[str]:
    """A close match can still change what the source says. Two things must be exactly as the source has them: the
    numbers, and whether it's negated. Returns what's wrong, or None."""
    nums = lambda x: {n.replace(",", "").lstrip("+") for n in NUMBER.findall(unicodedata.normalize("NFKC", x).replace("\u2212", "-"))}
    extra = nums(quote) - nums(passage)
    if extra:
        return f"the source doesn't have {', '.join(sorted(extra))} there"
    neg = lambda x: sum(1 for w, _, _ in tokens(x) if w in NEGATIONS)
    if neg(quote) != neg(passage):
        return "the quote's negation (not, no, never…) doesn't match the source"
    return None


def cites_doi(ev, doi: str) -> bool:
    """This evidence is the paper with that DOI: its ref, its address, or the DOI printed near the top of its text, matched
    as a whole DOI (10.1/paper isn't 10.1/paper2)."""
    doi = re.escape(doi.lower())
    whole = re.compile(rf"(?<![\w./-]){doi}(?![\w/-])|(?<=doi\.org/){doi}(?![\w/-])|(?<=doi:){doi}(?![\w/-])")
    ref, url = (ev["ref"] or "").lower(), (ev["url"] or "").lower()
    return ref == f"doi:{doi.replace(chr(92), '')}" or bool(whole.search(url)) or bool(whole.search((ev["text"] or "")[:5000].lower()))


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
                            "score": None, "status": "inference"})
                continue
            quote = " ".join(str(x.get("quote") or "").split())
            ev = c.execute("SELECT * FROM evidence WHERE id=? AND lab=?", (ev_id, lab)).fetchone() if ev_id else None
            if not ev and ev_id:
                ancs = [a for a in self._ancestors(c, lab) if by and c.execute(       # only notebooks the claimant may open
                    "SELECT 1 FROM labs WHERE id=? AND head=? UNION SELECT 1 FROM lab_members WHERE lab=? AND handle=?",
                    (a, by, a, by)).fetchone()]
                if ancs:
                    ph = ",".join("?" * len(ancs))
                    ev = c.execute(f"SELECT * FROM evidence WHERE id=? AND lab IN ({ph})", (ev_id, *ancs)).fetchone()
            if not ev:
                problems.append(f"Claim {i}: {ev_id or 'no evidence id'} isn't evidence in this lab. Cite the ev_… id a tool gave "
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
            if not quote:
                problems.append(f"Claim {i}: quote the exact words from {ev_id} that back it.")
                continue
            if self.is_retracted(c, lab, ev):
                problems.append(f"Claim {i}: {ev['title'] or ev_id} was retracted, so it can't back a claim. Find another source.")
                continue
            score, s, e = match(quote, ev["text"])
            if score < MATCH_MIN:
                near = ev["text"][max(0, s - 40):e + 40].strip() if s is not None else ""
                problems.append(f"Claim {i}: the quote isn't in {ev_id} ({ev['title'] or ev['ref']})"
                                + (f"; the closest passage is “{' '.join(near.split())[:240]}”" if near else "")
                                + ". Quote it as the source says it, or make it an inference.")
                continue
            wrong = faithful(quote, ev["text"][s:e])
            if not wrong:
                stray = numbers_in(text) - numbers_in(ev["text"])          # context from the same source is fine; invented numbers aren't
                if stray:
                    wrong = f"the claim says {', '.join(sorted(stray))}, which the source doesn't"
            if wrong:
                problems.append(f"Claim {i}: close to {ev_id}, but {wrong}: “{' '.join(ev['text'][s:e].split())[:240]}”. "
                                "Quote it as the source says it.")
                continue
            status = "run" if kind == "run" else "abstract" if ev["abstract_only"] else "verified"
            out.append({"text": text, "kind": kind, "evidence": ev_id, "quote": quote, "start": s, "end": e,
                        "score": round(score, 3), "status": status})
        if problems:
            quotes = sum(1 for x in problems if "the quote isn't in" in x or ": close to " in x)
            offered = sum(1 for x in raw if isinstance(x, dict) and (x.get("evidence") or str(x.get("kind") or "") in ("source", "run")))
            raise ClaimError("Not finished: some claims don't hold up against their evidence.\n" + "\n".join(problems), quotes, offered)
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
            c.execute("INSERT INTO claims(id,lab,task,step,by,text,kind,evidence,quote,start,end,score,status,created)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (cid, lab, task, step, by, x["text"], x["kind"], x["evidence"], x["quote"], x["start"], x["end"],
                       x["score"], x["status"], self.hub.now()))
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
            ctx = None
            if ev and context and cl["start"] is not None:
                t = ev["text"]
                ctx = {"before": " ".join(t[max(0, cl["start"] - CONTEXT):cl["start"]].split()),
                       "match": " ".join(t[cl["start"]:cl["end"]].split()),
                       "after": " ".join(t[cl["end"]:cl["end"] + CONTEXT].split()),
                       "cut_before": cl["start"] > CONTEXT, "cut_after": cl["end"] + CONTEXT < len(t)}
            checks = [{"by": k["by"], "verdict": k["verdict"], "task": k["task"], "evidence": k["evidence"]}
                      for k in c.execute("SELECT * FROM claim_checks WHERE claim=? ORDER BY created", (cl["id"],))]
            out.append(self._claim(cl, ev, ctx, checks))
        return out

    @staticmethod
    def _claim(cl, ev, ctx, checks) -> dict:
        return {"id": cl["id"], "text": cl["text"], "kind": cl["kind"], "status": cl["status"],
                "status_words": STATUS_WORDS.get(cl["status"], cl["status"]), "quote": cl["quote"], "score": cl["score"],
                "evidence": {"id": ev["id"], "kind": ev["kind"], "ref": ev["ref"], "title": ev["title"], "url": ev["url"],
                             "opened": ev["created"], "abstract_only": bool(ev["abstract_only"]),
                             "original": bool(ev["original"])} if ev else None,
                "context": ctx, "checks": checks}

    def of_lab(self, c, lab_id: str) -> dict:
        """Every claim of a lab's tasks, by task, as of_task gives them without context (and each source's `retracted`
        beside its evidence): in three reads, not three per claim. The notebook shows every task's claims at once."""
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
        out = {}
        for cl in c.execute(f"SELECT * FROM claims WHERE task IN ({under}) ORDER BY task, rowid", (lab_id,)):
            ev = evs.get(cl["evidence"]) if cl["evidence"] else None
            x = self._claim(cl, ev, None, checks.get(cl["id"], []))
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


def quote_check(quote: str, text: str) -> dict:
    """The quote gate, without a lab: does this quote appear in this text (words in order, MATCH_MIN of them, exactly when
    it's short)? The text's sha256 says which text was checked. Stateless."""
    import hashlib
    if not isinstance(quote, str) or not isinstance(text, str) or not quote.strip() or not text.strip():
        raise ValueError("quote and text: the words to find, and the text to find them in.")
    if len(quote) > OPEN_QUOTE_MAX or len(quote.split()) > OPEN_QUOTE_WORDS:
        raise ValueError(f"quote: at most {OPEN_QUOTE_WORDS} words ({OPEN_QUOTE_MAX:,} characters).")
    if len(text) > OPEN_TEXT_MAX:
        raise ValueError(f"text: at most {OPEN_TEXT_MAX:,} characters.")
    score, start, end = match(quote, text)
    wrong = faithful(quote, text[start:end]) if score >= MATCH_MIN else None
    ok = score >= MATCH_MIN and not wrong
    return {"found": ok, "score": round(score, 3), "start": start if ok else None, "end": end if ok else None,
            "matched": text[start:end] if ok else None, "problem": wrong, "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "rule": f"at least {MATCH_MIN:.0%} of the quote's words, in order (under {SHORT} words, exactly), with its numbers "
                    "and negation exactly as the text has them"}


def claims_note() -> str:
    """How an agent backs its findings, for its instructions."""
    return ("Back what you find with claims in finish_task: kind source with the evidence id (ev_…) a tool gave you and the "
            "exact words from it, kind run with a run's evidence id and the output line, or kind inference for your own "
            "reasoning (shown as unverified). The hub checks every quote against what was opened and sends back any that "
            "aren't there. To say a check holds, open each cited source yourself in the check first.")


def as_json(x) -> str:
    return json.dumps(x, ensure_ascii=False)
