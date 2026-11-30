"""Research tools that make the evidence stronger, the same for every kind of agent in a lab (agents BouncingMoon runs,
apps connected over MCP, and Claude Code or Codex helpers).

- read_arxiv_source: a paper's LaTeX as evidence, so quotes and numbers come from what the authors typed, not from a
  PDF's mangled text.
- check_integrity: retraction, correction and expression-of-concern notices for a DOI (Crossref, OpenAlex). A
  retraction marks the lab's evidence from that paper retracted, so it can no longer back a claim or a hypothesis.
- fetch_dataset: a public dataset (HuggingFace, Zenodo, OpenML or a direct link) into the lab's files, with where it
  came from and its hash, so every run reads it from data/.
- profile_data: a fixed check of a table before anyone trusts it: size, missing values, duplicate rows, ID-like and
  constant columns, rows it shares with another file (train/test leakage), and columns that give the target away.
  Its report is evidence a claim can cite as a run.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
from typing import Callable, Optional

from . import literature as L

DATASET_MAX = 100 * 2 ** 20          # bytes of one dataset file fetched
DATASET_FILES = 4                    # files of one dataset fetched at once
PROFILE_ROWS = 2_000_000
PROFILE_UNIQUE = 50_000              # distinct values tracked per column before it's called "many"
DATA_EXT = (".csv", ".tsv", ".jsonl", ".json", ".parquet", ".txt", ".arff", ".zip", ".gz")

TOOLS = [
    {"name": "read_arxiv_source", "description": "Read an arXiv paper's LaTeX source (by its id, like 2401.00001): equations, tables and numbers exactly as the authors typed them. Kept as evidence you can quote in claims; prefer it to a PDF when a paper is on arXiv.",
     "schema": {"type": "object", "properties": {"arxiv_id": {"type": "string"}, "at": {"type": "integer", "description": "Character to start at"}},
                "required": ["arxiv_id"], "additionalProperties": False}},
    {"name": "check_integrity", "description": "Check a paper by its DOI for retraction, correction or an expression of concern (Crossref, OpenAlex). Do it before a paper backs a key claim: a retracted paper can't back any claim, and the lab's evidence from it is marked so.",
     "schema": {"type": "object", "properties": {"doi": {"type": "string"}}, "required": ["doi"], "additionalProperties": False}},
    {"name": "fetch_dataset", "description": "Bring a public dataset into the lab's files, so runs read it from data/<name>: source huggingface (id like stanfordnlp/imdb), zenodo (record number), openml (dataset id) or url (a direct file link). `file` picks one file when there are several.",
     "schema": {"type": "object", "properties": {"source": {"type": "string", "enum": ["huggingface", "zenodo", "openml", "url"]},
                                                 "id": {"type": "string"}, "file": {"type": "string"}},
                "required": ["source", "id"], "additionalProperties": False}},
    {"name": "profile_data", "description": "Check a lab file that's a table (CSV, TSV or JSON lines) before trusting it: rows, columns, missing values, duplicate rows, ID-like and constant columns. `against`: another file's id, to count shared rows (train/test leakage). `target`: the column you predict, to flag columns that give it away. The report is evidence you can cite as a run.",
     "schema": {"type": "object", "properties": {"id": {"type": "string"}, "against": {"type": "string"}, "target": {"type": "string"}},
                "required": ["id"], "additionalProperties": False}},
]
NAMES = {t["name"] for t in TOOLS}


class ResearchError(Exception):
    pass


# ---------------------------------------------------------------- datasets
def resolve(source: str, ident: str, file: Optional[str], fetch: Callable) -> list:
    """[(name, url)] of the files to fetch for a dataset."""
    ident = ident.strip()
    if source == "url":
        if not re.match(r"^https?://", ident):
            raise ResearchError("id: a direct http(s) link to the file.")
        return [(os.path.basename(ident.split("?")[0]) or "data", ident)]
    if source == "huggingface":
        if not re.match(r"^[\w.-]+(/[\w.-]+)?$", ident):
            raise ResearchError("id: a HuggingFace dataset id, like stanfordnlp/imdb.")
        _, _, data = fetch(f"https://huggingface.co/api/datasets/{ident}", accept="application/json")
        names = [s["rfilename"] for s in json.loads(data).get("siblings", []) if s.get("rfilename", "").lower().endswith(DATA_EXT)]
        if file:
            names = [n for n in names if n == file or n.endswith("/" + file)]
        if not names:
            raise ResearchError("That dataset has no data files BouncingMoon can fetch" + (f" called {file}." if file else "."))
        return [(n.replace("/", "_"), f"https://huggingface.co/datasets/{ident}/resolve/main/{n}") for n in names[:DATASET_FILES]]
    if source == "zenodo":
        if not ident.isdigit():
            raise ResearchError("id: a Zenodo record number.")
        _, _, data = fetch(f"https://zenodo.org/api/records/{ident}", accept="application/json")
        files = [(f.get("key"), (f.get("links") or {}).get("self")) for f in json.loads(data).get("files", [])]
        files = [(n, u) for n, u in files if n and u and (not file or n == file)]
        if not files:
            raise ResearchError("That record has no files" + (f" called {file}." if file else "."))
        return files[:DATASET_FILES]
    if source == "openml":
        if not ident.isdigit():
            raise ResearchError("id: an OpenML dataset id (a number).")
        _, _, data = fetch(f"https://www.openml.org/api/v1/json/data/{ident}", accept="application/json")
        d = json.loads(data).get("data_set_description") or {}
        if not d.get("url"):
            raise ResearchError("OpenML lists no file for that dataset.")
        return [(f"{d.get('name') or 'openml-' + ident}.arff", d["url"])]
    raise ResearchError("source: huggingface, zenodo, openml or url.")


# ---------------------------------------------------------------- profiling a table
def rows_of(data: bytes, name: str):
    """(header, iterator of rows) of a CSV, TSV or JSON-lines file."""
    text = data.decode("utf-8-sig", "replace")
    if name.lower().endswith((".jsonl", ".json")):
        recs = []
        for line in text.splitlines():
            line = line.strip()
            if line:
                try:
                    r = json.loads(line)
                except ValueError:
                    raise ResearchError(f"{name} isn't JSON lines (one JSON object per line).")
                if isinstance(r, dict):
                    recs.append(r)
        header = list(dict.fromkeys(k for r in recs[:1000] for k in r))
        return header, ([("" if r.get(k) is None else str(r.get(k))) for k in header] for r in recs)
    try:
        dialect = csv.Sniffer().sniff(text[:20000], delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel_tab if name.lower().endswith(".tsv") else csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    header = next(reader, None)
    if not header:
        raise ResearchError(f"{name} is empty.")
    return header, reader


def profile(data: bytes, name: str, against: Optional[tuple] = None, target: Optional[str] = None) -> dict:
    header, rows = rows_of(data, name)
    n, seen, dup = 0, set(), 0
    cols = [{"name": h, "missing": 0, "numeric": 0, "values": set(), "many": False} for h in header]
    tvals = []
    ti = header.index(target) if target in header else None
    agree = [0] * len(header)
    for row in rows:
        if n >= PROFILE_ROWS:
            break
        n += 1
        row = (row + [""] * len(header))[:len(header)]
        key = hashlib.blake2b("\x1f".join(row).encode(), digest_size=12).digest()
        dup += key in seen
        seen.add(key)
        for i, v in enumerate(row):
            c = cols[i]
            v = v.strip()
            if v == "" or v.lower() in ("na", "nan", "null", "none"):
                c["missing"] += 1
                continue
            if re.match(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$", v):
                c["numeric"] += 1
            if not c["many"]:
                c["values"].add(v)
                if len(c["values"]) > PROFILE_UNIQUE:
                    c["many"] = True
            if ti is not None and i != ti and v == row[ti].strip():
                agree[i] += 1
    shared = None
    if against:
        oh, orows = rows_of(*against)
        if oh == header:
            shared = sum(1 for r in orows if hashlib.blake2b("\x1f".join((r + [""] * len(header))[:len(header)]).encode(),
                                                             digest_size=12).digest() in seen)
    out_cols = []
    for i, c in enumerate(cols):
        filled = n - c["missing"]
        distinct = None if c["many"] else len(c["values"])
        flags = []
        if n and c["missing"] / n > 0.2:
            flags.append("mostly missing" if c["missing"] / n > 0.5 else "many missing")
        if filled and distinct == 1:
            flags.append("constant")
        if filled > 20 and (c["many"] or distinct == filled) and not c["numeric"] == filled:
            flags.append("unique per row (an ID?)")
        if ti is not None and i != ti and n and agree[i] / n > 0.95:
            flags.append(f"equals the target in {agree[i] / n:.0%} of rows: it gives the target away")
        out_cols.append({"name": c["name"], "missing": c["missing"], "distinct": distinct, "numeric": bool(filled) and c["numeric"] == filled,
                         "flags": flags})
    return {"name": name, "rows": n, "columns": len(header), "duplicates": dup, "shared": shared,
            "truncated": n >= PROFILE_ROWS, "cols": out_cols, "target": target if ti is not None else None}


def profile_text(p: dict, against_name: Optional[str] = None) -> str:
    lines = [f"{p['name']}: {p['rows']:,} rows" + (" (the first ones: it's longer)" if p["truncated"] else "") + f", {p['columns']} columns, "
             f"{p['duplicates']:,} duplicate row{'s' if p['duplicates'] != 1 else ''}."]
    if p["shared"] is not None:
        lines.append(f"Rows also in {against_name}: {p['shared']:,}" + (" (leakage between the two files)." if p["shared"] else "."))
    elif against_name:
        lines.append(f"{against_name} has different columns, so shared rows weren't counted.")
    for c in p["cols"]:
        kind = "numeric" if c["numeric"] else "text"
        lines.append(f"- {c['name']}: {kind}, {c['missing']:,} missing, " + (f"{c['distinct']:,} distinct" if c["distinct"] is not None else "many distinct")
                     + (f" — {'; '.join(c['flags'])}" if c["flags"] else ""))
    warn = [f"{c['name']}: {f}" for c in p["cols"] for f in c["flags"] if "target" in f or "ID" in f]
    if p["duplicates"]:
        warn.insert(0, f"{p['duplicates']:,} duplicate row{'s' if p['duplicates'] != 1 else ''}")
    if p["shared"]:
        warn.insert(0, f"{p['shared']:,} row{'s' if p['shared'] != 1 else ''} shared with {against_name}")
    lines.append("Watch out for: " + "; ".join(warn) + "." if warn else "No leakage signs found in what this check looks at.")
    return "\n".join(lines)


# ---------------------------------------------------------------- the tools, for every kind of agent
class Research:
    def __init__(self, hub):
        """hub: store, now, media, post, provenance, save_bytes, allow_private."""
        self.hub = hub

    def fetch(self, url: str, accept: str = "*/*", max_bytes: int = L.READ_MAX):
        return L.get(url, allow_private=bool(getattr(self.hub, "allow_private", False)), accept=accept, max_bytes=max_bytes)

    def evidence(self, lab: dict, task: Optional[int], me: str, kind: str, ref: str, text: str, **kw) -> Optional[str]:
        prov = getattr(self.hub, "provenance", None)
        return prov.keep(lab["id"], task, me, kind, ref, text, **kw) if prov and task and (text or "").strip() else None

    def lab_file(self, lab: dict, mid: str):
        with self.hub.store.ro() as c:
            ok = c.execute("SELECT m.revoked FROM message_media mm JOIN messages x ON x.id=mm.msg JOIN media m ON m.id=mm.media"
                           " WHERE x.thread=? AND mm.media=?", (lab["thread"], mid)).fetchone()
        if not ok or ok["revoked"]:
            raise ResearchError(f"{mid} isn't one of this lab's files. Its files are listed by lab_files.")
        m = self.hub.media.get(mid)
        path = self.hub.media.blob(self.hub.media.row(mid)["artifact"])
        if not path:
            raise ResearchError(f"{m['name']} has no content BouncingMoon can read.")
        with open(path, "rb") as f:
            return m["name"] or mid, f.read(DATASET_MAX + 1)[:DATASET_MAX]

    def call(self, me: str, lab: dict, task: Optional[int], name: str, args: dict) -> str:
        try:
            return getattr(self, "_" + name)(me, lab, task, args)
        except (L.FetchError, ResearchError) as e:
            raise ResearchError(str(e)) from None

    def _read_arxiv_source(self, me, lab, task, args) -> str:
        title, text = L.arxiv_source(str(args["arxiv_id"]), fetch=self.fetch)
        aid = re.sub(r"v\d+$", "", str(args["arxiv_id"]).strip().split("/")[-1].removeprefix("arXiv:").removeprefix("arxiv:"))
        ev = self.evidence(lab, task, me, "paper", f"arxiv:{aid}", text, title=title, url=f"https://arxiv.org/abs/{aid}")
        at = max(0, int(args.get("at") or 0))
        part = text[at:at + L.TEXT_MAX]
        more = len(text) - at - len(part)
        return ((f"Evidence {ev} (the LaTeX source: quote it in claims).\n" if ev else "") + f"{title} · arXiv:{aid} · {len(text):,} characters\n\n"
                + part + (f"\n\n[{more:,} more characters: read_arxiv_source with at={at + len(part)}]" if more > 0 else ""))

    def _check_integrity(self, me, lab, task, args) -> str:
        r = L.integrity(str(args["doi"]), fetch=lambda u, accept="*/*": self.fetch(u, accept=accept))
        if r["retracted"]:                         # the lab's evidence from this paper can't back anything now
            with self.hub.store.tx() as c:
                c.execute("UPDATE evidence SET retracted=1 WHERE lab=? AND (lower(ref)=? OR lower(url) LIKE ?)",
                          (lab["id"], f"doi:{r['doi']}", f"%{r['doi']}%"))
        notes = "; ".join(f"{n['type']}" + (f" ({n['date']})" if n.get("date") else "") + (f", notice {n['notice']}" if n.get("notice") else "")
                          for n in r["notices"])
        head = (f"RETRACTED: {r['doi']} can't back any claim; the lab's evidence from it is marked retracted." if r["retracted"]
                else f"{r['doi']}: no retraction found" + (f" ({notes})" if notes else "") + ".")
        return head + (f" Notices: {notes}." if r["retracted"] and notes else "") + f" Checked {', '.join(r['checked']) or 'nothing'}" + (
            f"; couldn't reach {', '.join(r['failed'])}" if r["failed"] else "") + "."

    def _fetch_dataset(self, me, lab, task, args) -> str:
        files = resolve(str(args["source"]), str(args["id"]), args.get("file"), fetch=self.fetch)
        hub, got = self.hub, []
        for name, url in files:
            final, ctype, data = self.fetch(url, max_bytes=DATASET_MAX)
            name = re.sub(r"[^\w.\-]", "_", name)[:120] or "data"
            sha = hashlib.sha256(data).hexdigest()
            aid = hub.save_bytes(name, data, ctype.split(";")[0] or "application/octet-stream", me)
            mid = hub.media.from_artifact(me, aid, check=False)["id"]
            got.append((name, mid, sha, final, len(data)))
        with hub.store.tx() as c:
            hub.post(c, me, f"Dataset {args['source']}:{args['id']}: " + "; ".join(f"{n} from {u} (sha256 {s[:16]}…, {b:,} bytes)"
                                                                                for n, _, s, u, b in got),
                     reply_to=lab["thread"], media=[m for _, m, _, _, _ in got])
        return ("In the lab's files now (runs read them from data/<name>):\n" + "\n".join(
            f"- {n} ({m}), {b:,} bytes, sha256 {s[:16]}…, from {u}" for n, m, s, u, b in got)
            + "\nCheck a table with profile_data before you trust it.")

    def _profile_data(self, me, lab, task, args) -> str:
        name, data = self.lab_file(lab, str(args["id"]))
        if name.lower().endswith((".parquet", ".arff", ".zip", ".gz")):
            raise ResearchError(f"{name} isn't plain text: profile it with run_code (pandas reads it).")
        against = self.lab_file(lab, str(args["against"])) if args.get("against") else None
        p = profile(data, name, (against[1], against[0]) if against else None, args.get("target"))
        text = profile_text(p, against[0] if against else None)
        ev = self.evidence(lab, task, me, "run", f"profile:{args['id']}" + (f":{args['against']}" if args.get("against") else ""), text,
                           title=f"Profile of {name}")
        return (f"Evidence {ev} (this report: cite it in claims of kind run).\n" if ev else "") + text
