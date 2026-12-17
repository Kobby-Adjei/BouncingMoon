"""Lab memory: "what the lab already knows", as exact quotes that point back to where they came from.

Design taken from OpenCrawl's search pipeline (getopencrawl/opencrawl-core, Apache-2.0: src/search/check.mts and
passages.mts), rewritten for Python and SQLite:

1. Everything a lab produces is cut into passages of about 3,000 characters at paragraph boundaries (code blocks
   kept whole), each remembering exactly where in its source it starts: its finished tasks (what each member found),
   its files' text (as read by files.py), and its experiments (title, outcome, the end of the log). On a hub from
   when labs had a conversation, what was already indexed from it stays searchable.
2. A question becomes up to 3 searches (every word, any word, the exact phrase) over SQLite's FTS5 index.
3. Up to 24 candidates are shortlisted to 12 and ranked: passages that contain more of the question's words first,
   then by FTS5's BM25 score.
4. The top 5 come back as exact quotes (whole sentences, up to about 900 characters) with their source, author,
   time and position, so every claim the lab recalls can be checked.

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
        """hub: store, now, files."""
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
             done: Optional[str] = None) -> None:
        for s, e in passages(text):
            if text[s:e].strip():
                c.execute("INSERT INTO lab_memory(text,lab,kind,ref,name,author,time,start,session) VALUES (?,?,?,?,?,?,?,?,?)",
                          (text[s:e], lab, kind, ref, name, author, when, s, ""))
        c.execute("INSERT OR IGNORE INTO lab_memory_done(lab,kind,ref) VALUES (?,?,?)", (lab, kind, done or ref))

    def refresh(self, lab: dict) -> None:
        """Add what the lab produced since the last time: newly finished tasks, newly read files, finished experiments."""
        hub, lid, thread = self.hub, lab["id"], lab["thread"]
        # each item is indexed in a write of its own, so a lab's first search never holds every other write for seconds
        with hub.store.ro() as c:
            done = {(r["kind"], r["ref"]) for r in c.execute("SELECT kind, ref FROM lab_memory_done WHERE lab=?", (lid,))}
            has_tasks = c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone()
            tasks = c.execute("SELECT id, owner, what, result, finished FROM lab_tasks WHERE lab=? AND status IN ('done','stuck')"
                              " AND result IS NOT NULL ORDER BY id", (lid,)).fetchall() if has_tasks else []
            files = c.execute("SELECT file, by, MIN(at) AS at FROM lab_files WHERE lab=? GROUP BY file", (lid,)).fetchall()
            exps = c.execute("SELECT id FROM experiments WHERE thread=? AND status IN ('done','failed','stopped','timed_out')",
                             (thread,)).fetchall()

        def fresh(c, kind, ref) -> bool:                  # another search may have indexed it meanwhile
            return not c.execute("SELECT 1 FROM lab_memory_done WHERE lab=? AND kind=? AND ref=?", (lid, kind, ref)).fetchone()

        for t in tasks:
            mark = f"{t['id']}@{t['finished']}"          # a task sent back and finished again: its new result replaces the old
            if ("task", mark) in done or not (t["result"] or "").strip():
                continue
            with hub.store.tx() as c:                     # read again inside the write: never index a result already replaced
                t = c.execute("SELECT id, owner, what, result, finished FROM lab_tasks WHERE id=? AND status IN ('done','stuck')",
                              (t["id"],)).fetchone()
                if not t or not (t["result"] or "").strip():
                    continue
                mark = f"{t['id']}@{t['finished']}"
                if fresh(c, "task", mark):
                    c.execute("DELETE FROM lab_memory WHERE lab=? AND kind='task' AND ref=?", (lid, str(t["id"])))
                    self._add(c, lid, "task", str(t["id"]), t["result"], " ".join((t["what"] or "").split())[:120], t["owner"],
                              t["finished"], done=mark)
        for f in files:
            if ("document", f["file"]) in done:
                continue
            try:
                m = hub.files.get(f["file"])
            except Exception:
                continue
            if m["status"] != "ready":
                continue                                  # read later, once the hub has read it
            text = hub.files.doc_text(f["file"]) if m["kind"] == "document" and not m["revoked"] else ""
            with hub.store.tx() as c:
                if not fresh(c, "document", f["file"]):
                    continue
                if text:
                    self._add(c, lid, "document", f["file"], text, m["name"] or f["file"], m["from"], f["at"])
                else:
                    c.execute("INSERT OR IGNORE INTO lab_memory_done(lab,kind,ref) VALUES (?,?,?)", (lid, "document", f["file"]))
        said = {"done": "finished", "failed": "failed", "stopped": "was stopped", "timed_out": "hit its time limit"}
        for e in exps:
            if ("experiment", e["id"]) in done:
                continue
            with hub.store.tx() as c:
                x = c.execute("SELECT * FROM experiments WHERE id=?", (e["id"],)).fetchone()
                if not x or not fresh(c, "experiment", x["id"]):
                    continue
                head = (f"Experiment {x['id']}: {x['title']}. {x['why'] or ''} It {said[x['status']]}"
                        + (f" with exit code {x['exit_code']}" if x["exit_code"] is not None else "") + ".\n\n")
                log = x["log"][-20_000:]
                self._add(c, lid, "experiment", x["id"], head + "Log, the end:\n" + log, x["title"], x["proposed_by"],
                          x["finished"] or x["created"])

    # ------------------------------------------------------------ searching
    def search(self, lab: dict, question: str) -> dict:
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
                    if r["rowid"] in seen:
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


def said(found: dict, lab: dict, open_doc: str = "read_file") -> str:
    """Search results as an agent reads them: each quote with where it came from."""
    if not found["results"]:
        return (f"Nothing in lab {lab['id']} matches \"{found['question']}\". Try other words, or it isn't known yet.")
    lines = [f"What lab {lab['id']} already knows about \"{found['question']}\" (exact quotes, best first):"]
    for i, r in enumerate(found["results"], 1):
        where = {"task": f"task {r['ref']} by {r['author']}" + (f" ({r['name']})" if r.get("name") else ""),
                 "message": f"message {r['ref']} by {r['author']}",
                 "document": f"{r['name']} ({r['ref']}), character {r['offset']:,}",
                 "experiment": f"experiment {r['ref']}, \"{r['name']}\""}.get(r["kind"], r["ref"])
        if r.get("superseded_by"):
            where += f" — an older version: {r['superseded_by']} replaces it, so check the newer one before citing this"
        lines.append(f"{i}. \"{r['quote']}\"\n   — {where}")
    lines.append(f"Cite these by where they came from. Open a document with {open_doc}, an experiment with experiment_status.")
    return "\n".join(lines)
