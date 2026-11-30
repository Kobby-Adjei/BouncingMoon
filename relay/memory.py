"""Lab memory: "what the lab already knows", as exact quotes that point back to where they came from.

Design taken from OpenCrawl's search pipeline (getopencrawl/opencrawl-core, Apache-2.0: src/search/check.mts and
passages.mts), rewritten for Python and SQLite:

1. Everything a lab produces is cut into passages of about 3,000 characters at paragraph boundaries (code blocks
   kept whole), each remembering exactly where in its source it starts: the lab's messages, the documents shared in
   its conversation (their text, as read by media.py), and its experiments (title, outcome, the end of the log).
2. A question becomes up to 3 searches (every word, any word, the exact phrase) over SQLite's FTS5 index.
3. Up to 24 candidates are shortlisted to 12 and ranked: passages that contain more of the question's words first,
   then by FTS5's BM25 score.
4. The top 5 come back as exact quotes (whole sentences, up to about 900 characters) with their source, author,
   time and position, so every claim the lab recalls can be checked. By default the asking chat's own messages are
   left out: it already knows what it said.

The planning and ranking steps are plain word matching here. They are the place to plug in a smarter judgment
(an AI model with the person's own key) later; the interface stays the same.
"""
from __future__ import annotations

import json
import re
from typing import Optional

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS lab_memory USING fts5(
  text, lab UNINDEXED, kind UNINDEXED, ref UNINDEXED, name UNINDEXED, author UNINDEXED, time UNINDEXED,
  start UNINDEXED, session UNINDEXED, tokenize='porter unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS lab_memory_done(lab TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL,
  PRIMARY KEY(lab, kind, ref));
"""
PASSAGE_TARGET, PASSAGE_MAX = 3000, 6000
SEARCHES, CANDIDATES, SHORTLIST, RESULTS = 3, 24, 12, 5
QUOTE_MAX = 900
STOP = set("a an and are as at be but by can did do does for from had has have how i if in into is it its of on or "
           "our so than that the their them then there these they this to was we were what when where which who why "
           "will with would you your".split())


def passages(text: str, target: int = PASSAGE_TARGET, maximum: int = PASSAGE_MAX) -> list:
    """[(start, end)] covering the text exactly, cut at paragraph or line breaks near `target`, never inside a
    ``` code block if it can be helped, never longer than `maximum`."""
    if len(text) <= target:
        return [(0, len(text))]
    lines, fence, pos = [], False, 0
    for m in re.finditer(r".*(?:\n|$)", text):
        if not m.group(0):
            continue
        if re.match(r"\s{0,3}(```|~~~)", m.group(0)):
            fence = not fence
        lines.append((m.end(), not m.group(0).strip(), fence))
    out, start, i = [], 0, 0
    while start < len(text):
        if len(text) - start <= target:
            out.append((start, len(text)))
            break
        best, cost = None, None
        for end, blank, in_fence in lines:
            if end <= start + target // 3:
                continue
            if end > start + maximum:
                break
            if in_fence:
                continue
            c = abs(end - (start + target)) + (0 if blank else target // 3)
            if cost is None or c < cost:
                best, cost = end, c
        if best is None:                                     # one huge line: cut at a space, else hard
            window = text[start:start + maximum]
            cut = window.rfind(" ", target // 3, target)
            best = start + (cut + 1 if cut > 0 else min(target, len(window)))
        out.append((start, best))
        start = best
    return out


def words(q: str) -> list:
    seen, out = set(), []
    for w in re.findall(r"[\w][\w'.-]*", q.lower()):
        w = w.strip(".'-")
        if len(w) > 1 and w not in STOP and w not in seen:
            seen.add(w)
            out.append(w)
    return out[:12]


def plan(question: str) -> list:
    """Up to 3 FTS5 searches: every word, any word, and the exact phrase when there are several words."""
    ws = words(question)
    if not ws:
        return []
    quoted = [f'"{w}"' for w in ws]
    out = [" AND ".join(quoted)]
    if len(ws) > 1:
        out.append(" OR ".join(quoted))
        phrase = " ".join(re.findall(r"[\w]+", question.lower()))
        if 2 <= len(phrase.split()) <= 8:
            out.append(f'"{phrase}"')
    return out[:SEARCHES]


def quote(text: str, ws: list) -> tuple:
    """(offset, quote): the run of whole sentences, at most QUOTE_MAX characters, holding the most question words."""
    bounds = [0] + [m.end() for m in re.finditer(r"\n\s*\n|(?<=[.!?])\s+(?=[A-Z0-9\"'(*\[])", text)] + [len(text)]
    sents = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1) if text[bounds[i]:bounds[i + 1]].strip()]
    if not sents:
        return 0, text[:QUOTE_MAX]
    hits = lambda s, e: sum(1 for w in ws if re.search(rf"(?<!\w){re.escape(w)}", text[s:e], re.I))
    best = None                                    # most question words, then the shortest: just what answers it
    for i, (s, e) in enumerate(sents):
        j = i
        while True:
            end = min(e, s + QUOTE_MAX)
            key = (hits(s, end), -(end - s))
            if best is None or key > best[0]:
                best = (key, s, end)
            if j + 1 >= len(sents) or sents[j + 1][1] - s > QUOTE_MAX:
                break
            j += 1
            e = sents[j][1]
    _, s, e = best
    raw = text[s:e]
    lead = len(raw) - len(raw.lstrip())
    return s + lead, raw.strip()


class Memory:
    def __init__(self, hub):
        """hub: store, now, media, SYSTEM."""
        self.hub = hub
        with hub.store.tx() as c:
            old = c.execute("SELECT sql FROM sqlite_master WHERE name='lab_memory'").fetchone()
            if old and "porter" not in (old["sql"] or ""):   # made before stemming: rebuilt, lab by lab, on its next search
                c.execute("DROP TABLE lab_memory")
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_memory_done'").fetchone():
                    c.execute("DELETE FROM lab_memory_done")
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    # ------------------------------------------------------------ keeping the index up to date
    def _add(self, c, lab: str, kind: str, ref: str, text: str, name: str, author: str, when: float,
             session: Optional[str] = None, base: int = 0) -> None:
        for s, e in passages(text):
            if text[s:e].strip():
                c.execute("INSERT INTO lab_memory(text,lab,kind,ref,name,author,time,start,session) VALUES (?,?,?,?,?,?,?,?,?)",
                          (text[s:e], lab, kind, ref, name, author, when, base + s, session or ""))
        c.execute("INSERT OR IGNORE INTO lab_memory_done(lab,kind,ref) VALUES (?,?,?)", (lab, kind, ref))

    def refresh(self, lab: dict) -> None:
        """Add what the lab produced since the last time: new messages, newly read documents, finished experiments."""
        hub, lid, thread = self.hub, lab["id"], lab["thread"]
        with hub.store.tx() as c:
            done = {(r["kind"], r["ref"]) for r in c.execute("SELECT kind, ref FROM lab_memory_done WHERE lab=?", (lid,))}
            for m in c.execute("SELECT id, sender, text, time, origin_session FROM messages WHERE thread=? AND sender!=?"
                               " ORDER BY id", (thread, hub.SYSTEM)).fetchall():
                if ("message", str(m["id"])) not in done and (m["text"] or "").strip():
                    self._add(c, lid, "message", str(m["id"]), m["text"], "", m["sender"], m["time"], m["origin_session"])
            files = c.execute("SELECT DISTINCT mm.media, x.sender, x.time FROM message_media mm JOIN messages x ON x.id=mm.msg"
                              " WHERE x.thread=?", (thread,)).fetchall()
            exps = c.execute("SELECT * FROM experiments WHERE thread=? AND status IN ('done','failed','stopped','timed_out')",
                             (thread,)).fetchall()
        for f in files:
            if ("document", f["media"]) in done:
                continue
            try:
                m = hub.media.get(f["media"])
            except Exception:
                continue
            if m["status"] != "ready":
                continue                                  # read later, once the hub has read it
            text = hub.media.doc_text(f["media"]) if m["kind"] == "document" else ""
            with hub.store.tx() as c:
                if text:
                    self._add(c, lid, "document", f["media"], text, m["name"] or f["media"], m["from"], f["time"])
                else:
                    c.execute("INSERT OR IGNORE INTO lab_memory_done(lab,kind,ref) VALUES (?,?,?)", (lid, "document", f["media"]))
        with hub.store.tx() as c:
            for x in exps:
                if ("experiment", x["id"]) in done:
                    continue
                said = {"done": "finished", "failed": "failed", "stopped": "was stopped", "timed_out": "hit its time limit"}
                head = (f"Experiment {x['id']}: {x['title']}. {x['why'] or ''} It {said[x['status']]}"
                        + (f" with exit code {x['exit_code']}" if x["exit_code"] is not None else "") + ".\n\n")
                log = x["log"][-20_000:]
                self._add(c, lid, "experiment", x["id"], head + "Log, the end:\n" + log, x["title"], x["proposed_by"],
                          x["finished"] or x["created"])

    # ------------------------------------------------------------ searching
    def search(self, lab: dict, question: str, session: Optional[str] = None, include_mine: bool = False) -> dict:
        self.refresh(lab)
        ws = words(question)
        queries = plan(question)
        if not queries:
            return {"question": question, "results": [], "searched": 0, "candidates": 0}
        seen, cands = set(), []
        with self.hub.store.ro() as c:
            for q in queries:
                try:
                    rows = c.execute("SELECT rowid, text, kind, ref, name, author, time, start, session, bm25(lab_memory) AS score"
                                     " FROM lab_memory WHERE lab_memory MATCH ? AND lab=? ORDER BY score LIMIT ?",
                                     (q, lab["id"], CANDIDATES)).fetchall()
                except Exception:
                    continue
                for r in rows:
                    if r["rowid"] in seen or (session and not include_mine and r["session"] == session):
                        continue
                    seen.add(r["rowid"])
                    cands.append(r)
                if len(cands) >= CANDIDATES:
                    break
            newer = {}                                  # a document with a later version: its quotes go last, marked
            for ref in {r["ref"] for r in cands if r["kind"] == "document"}:
                n = c.execute("SELECT id, version FROM media WHERE prev=? ORDER BY version DESC LIMIT 1", (ref,)).fetchone()
                if n:
                    newer[ref] = n["id"]
        cands = cands[:CANDIDATES]
        stem = lambda w: re.sub(r"(ing|ed|es|s)$", "", w) if len(w) > 4 else w
        cover = lambda r: sum(1 for w in ws if re.search(rf"(?<!\w){re.escape(stem(w))}", r["text"], re.I))
        short = sorted(cands, key=lambda r: (r["ref"] in newer, -cover(r), r["score"]))[:SHORTLIST]
        results = []
        for r in short:
            if len(results) >= RESULTS:
                break
            off, q = quote(r["text"], ws)
            if any(x["ref"] == r["ref"] and x["quote"] == q for x in results):
                continue
            results.append({"quote": q, "kind": r["kind"], "ref": r["ref"], "name": r["name"] or None,
                            "author": r["author"], "time": r["time"], "offset": int(r["start"]) + off,
                            "matched": cover(r), "of": len(ws), "superseded_by": newer.get(r["ref"])})
        return {"question": question, "results": results, "searched": len(queries), "candidates": len(cands)}


def said(found: dict, lab: dict, open_doc: str = "view_media") -> str:
    """Search results as an agent reads them: each quote with where it came from."""
    if not found["results"]:
        return (f"Nothing in lab {lab['id']} matches \"{found['question']}\". Try other words, or it isn't known yet.")
    lines = [f"What lab {lab['id']} already knows about \"{found['question']}\" (exact quotes, best first):"]
    for i, r in enumerate(found["results"], 1):
        where = {"message": f"message {r['ref']} by {r['author']}",
                 "document": f"{r['name']} ({r['ref']}), character {r['offset']:,}",
                 "experiment": f"experiment {r['ref']}, \"{r['name']}\""}.get(r["kind"], r["ref"])
        if r.get("superseded_by"):
            where += f" — an older version: {r['superseded_by']} replaces it, so check the newer one before citing this"
        lines.append(f"{i}. \"{r['quote']}\"\n   — {where}")
    lines.append(f"Cite these by where they came from. Open a document with {open_doc}, an experiment with experiment_status.")
    return "\n".join(lines)
