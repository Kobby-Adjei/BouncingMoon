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

DATASET_MAX = 50 * 2 ** 20           # bytes of one dataset file: what a run can have in data/ (sandbox STAGE_FILE_MAX)
DATASET_TOTAL = 200 * 2 ** 20        # all the files of one import together (sandbox STAGE_MAX)
DATASET_FILES = 4                    # files of one dataset fetched at once
PROFILE_ROWS = 500_000
PROFILE_UNIQUE = 10_000              # distinct values tracked per column before it's called "many"
PROFILE_COLUMNS = 500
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
    {"name": "profile_data", "description": "Check a lab file that's a table (CSV, TSV or JSON lines) before trusting it: rows, columns, missing values, duplicate rows, ID-like and constant columns. `against`: another file's id, to count shared rows (train/test leakage). `target`: the column you predict, to flag columns that give it away. The report is evidence you can cite as a run. An audio file gets inspect_data's check instead.",
     "schema": {"type": "object", "properties": {"id": {"type": "string"}, "against": {"type": "string"}, "target": {"type": "string"}},
                "required": ["id"], "additionalProperties": False}},
    {"name": "inspect_data", "description": "Check lab files before a run counts on them (an idea's runs count only once every data file they read was inspected and its source is known). Audio: duration, sample rate, channels, loudness (RMS and peak dBFS), how much is silent, clipping, energy by frequency band, the spectral centroid over time, and a spectrogram image kept in the lab's files. A table (CSV, TSV, JSON): its profile. Also says where each file came from. `ids`: up to 12 files at once.",
     "schema": {"type": "object", "properties": {"id": {"type": "string", "description": "A lab file's id (m_…)"},
                                                 "ids": {"type": "array", "items": {"type": "string"}, "description": "Several lab files' ids"}},
                "required": [], "additionalProperties": False}},
]
NAMES = {t["name"] for t in TOOLS}


class ResearchError(Exception):
    pass


# ---------------------------------------------------------------- datasets
def resolve(source: str, ident: str, file: Optional[str], fetch: Callable, meta: Optional[dict] = None) -> list:
    """[(name, url)] of the files to fetch for a dataset. `meta` gets what the source says about it (its licence)."""
    ident = ident.strip()
    meta = meta if meta is not None else {}
    if source == "url":
        if not re.match(r"^https?://", ident):
            raise ResearchError("id: a direct http(s) link to the file.")
        return [(os.path.basename(ident.split("?")[0]) or "data", ident)]
    if source == "huggingface":
        if not re.match(r"^[\w.-]+(/[\w.-]+)?$", ident):
            raise ResearchError("id: a HuggingFace dataset id, like stanfordnlp/imdb.")
        _, _, data = fetch(f"https://huggingface.co/api/datasets/{ident}", accept="application/json")
        info = json.loads(data)
        lic = (info.get("cardData") or {}).get("license")
        meta["license"] = (", ".join(lic) if isinstance(lic, list) else str(lic))[:80] if lic else None
        names = [s["rfilename"] for s in info.get("siblings", []) if s.get("rfilename", "").lower().endswith(DATA_EXT)]
        if file:
            names = [n for n in names if n == file or n.endswith("/" + file)]
        if not names:
            raise ResearchError("That dataset has no data files BouncingMoon can fetch" + (f" called {file}." if file else "."))
        return [(n.replace("/", "_"), f"https://huggingface.co/datasets/{ident}/resolve/main/{n}") for n in names[:DATASET_FILES]]
    if source == "zenodo":
        if not ident.isdigit():
            raise ResearchError("id: a Zenodo record number.")
        _, _, data = fetch(f"https://zenodo.org/api/records/{ident}", accept="application/json")
        info = json.loads(data)
        lic = (info.get("metadata") or {}).get("license")
        meta["license"] = (lic.get("id") if isinstance(lic, dict) else str(lic))[:80] if lic else None
        meta["title"] = str((info.get("metadata") or {}).get("title") or "")[:200] or None
        files = [(f.get("key"), (f.get("links") or {}).get("self")) for f in info.get("files", [])]
        files = [(n, u) for n, u in files if n and u and (not file or n == file)]
        if not files:
            raise ResearchError("That record has no files" + (f" called {file}." if file else "."))
        return files[:DATASET_FILES]
    if source == "openml":
        if not ident.isdigit():
            raise ResearchError("id: an OpenML dataset id (a number).")
        _, _, data = fetch(f"https://www.openml.org/api/v1/json/data/{ident}", accept="application/json")
        d = json.loads(data).get("data_set_description") or {}
        meta["license"] = str(d.get("licence") or "")[:80] or None
        if not d.get("url"):
            raise ResearchError("OpenML lists no file for that dataset.")
        return [(f"{d.get('name') or 'openml-' + ident}.arff", d["url"])]
    raise ResearchError("source: huggingface, zenodo, openml or url.")


# ---------------------------------------------------------------- profiling a table
def records(data: bytes, name: str):
    """Each row of a CSV, TSV or JSON-lines file as a dict, read one at a time (never the whole file parsed at once)."""
    text = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", errors="replace", newline="")
    if name.lower().endswith(".json"):
        try:                                      # one JSON document: a list of records (or one record); else JSON lines
            whole = json.loads(data.decode("utf-8-sig", "replace"))
        except ValueError:
            whole = None
        if isinstance(whole, (list, dict)):
            rows = whole if isinstance(whole, list) else [whole]
            return ({str(k): ("" if v is None else v if isinstance(v, str) else json.dumps(v)) for k, v in r.items()}
                    for r in rows if isinstance(r, dict))
    if name.lower().endswith((".jsonl", ".json")):
        def jl():
            for line in text:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    raise ResearchError(f"{name} isn't JSON lines (one JSON object per line).")
                if isinstance(r, dict):
                    yield {str(k): ("" if v is None else v if isinstance(v, str) else json.dumps(v)) for k, v in r.items()}
        return jl()
    sample = data[:20000].decode("utf-8-sig", "replace")
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel_tab if name.lower().endswith(".tsv") else csv.excel
    reader = csv.reader(text, dialect)
    header = next(reader, None)
    if not header:
        raise ResearchError(f"{name} is empty.")
    return ({h: (row[i] if i < len(row) else "") for i, h in enumerate(header)} for row in reader)


def row_key(rec: dict, cols: list) -> bytes:
    """A row's identity: its values by column, encoded so no value can blur into the next."""
    return hashlib.blake2b(json.dumps([rec.get(k, "") for k in cols], ensure_ascii=False).encode(), digest_size=12).digest()


def profile(data: bytes, name: str, against: Optional[tuple] = None, target: Optional[str] = None) -> dict:
    n, seen, dup, order = 0, set(), 0, []
    cols, agree = {}, {}
    for rec in records(data, name):
        if n >= PROFILE_ROWS:
            break
        for k in rec:                              # a column first seen late counts as missing in the rows before it
            if k not in cols and len(cols) < PROFILE_COLUMNS:
                cols[k] = {"name": k, "missing": n, "numeric": 0, "values": set(), "many": False}
                agree[k] = 0
                order.append(k)
        n += 1
        key = row_key(rec, order)
        dup += key in seen
        if len(seen) < PROFILE_ROWS:
            seen.add(key)
        tv = str(rec.get(target, "")).strip() if target else None
        for k, c in cols.items():
            v = str(rec.get(k, "")).strip()
            if v == "" or v.lower() in ("na", "nan", "null", "none"):
                c["missing"] += 1
                continue
            if re.match(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$", v):
                c["numeric"] += 1
            if not c["many"]:
                c["values"].add(v)
                if len(c["values"]) > PROFILE_UNIQUE:
                    c["many"], c["values"] = True, set()
            if target and k != target and v == tv:
                agree[k] += 1
    header = order
    ti = target if target in cols else None
    shared, compared = None, False
    if against:
        orecs = records(*against)
        first = next(orecs, None)
        if first is not None and set(first) == set(header):     # the same columns, in any order: rows are compared by column
            compared = True
            shared = (row_key(first, header) in seen) + sum(1 for r in orecs if row_key(r, header) in seen)
    out_cols = []
    for i, c in enumerate(cols.values()):
        filled = n - c["missing"]
        distinct = None if c["many"] else len(c["values"])
        flags = []
        if n and c["missing"] / n > 0.2:
            flags.append("mostly missing" if c["missing"] / n > 0.5 else "many missing")
        if filled and distinct == 1:
            flags.append("constant")
        if filled > 20 and (c["many"] or distinct == filled) and not c["numeric"] == filled:
            flags.append("unique per row (an ID?)")
        if ti is not None and c["name"] != ti and n and agree[c["name"]] / n > 0.95:
            flags.append(f"equals the target in {agree[c['name']] / n:.0%} of rows: it gives the target away")
        out_cols.append({"name": c["name"], "missing": c["missing"], "distinct": distinct, "numeric": bool(filled) and c["numeric"] == filled,
                         "flags": flags})
    return {"name": name, "rows": n, "columns": len(header), "duplicates": dup, "shared": shared, "compared": compared,
            "truncated": n >= PROFILE_ROWS, "cols": out_cols, "target": ti}


def profile_text(p: dict, against_name: Optional[str] = None) -> str:
    lines = [f"{p['name']}: {p['rows']:,} rows" + (" (the first ones: it's longer)" if p["truncated"] else "") + f", {p['columns']} columns, "
             f"{p['duplicates']:,} duplicate row{'s' if p['duplicates'] != 1 else ''}."]
    if p["shared"] is not None:
        lines.append(f"Rows also in {against_name}: {p['shared']:,}" + (" (leakage between the two files)." if p["shared"] else "."))
    elif against_name:
        lines.append(f"{against_name} has different columns, so shared rows weren't counted: compare them with run_code.")
    for c in p["cols"]:
        kind = "numeric" if c["numeric"] else "text"
        lines.append(f"- {c['name']}: {kind}, {c['missing']:,} missing, " + (f"{c['distinct']:,} distinct" if c["distinct"] is not None else "many distinct")
                     + (f" — {'; '.join(c['flags'])}" if c["flags"] else ""))
    warn = [f"{c['name']}: {f}" for c in p["cols"] for f in c["flags"] if "target" in f or "ID" in f]
    if p["duplicates"]:
        warn.insert(0, f"{p['duplicates']:,} duplicate row{'s' if p['duplicates'] != 1 else ''}")
    if p["shared"]:
        warn.insert(0, f"{p['shared']:,} row{'s' if p['shared'] != 1 else ''} shared with {against_name}")
    if against_name and not p["compared"]:
        warn.append(f"rows shared with {against_name} not checked")
    lines.append("Watch out for: " + "; ".join(warn) + "." if warn else "No leakage signs found in what this check looks at.")
    return "\n".join(lines)


# ---------------------------------------------------------------- the tools, for every kind of agent
class Research:
    def __init__(self, hub):
        """hub: store, now, labs, files, provenance, save_bytes, allow_private, files_ok."""
        self.hub = hub

    def fetch(self, url: str, accept: str = "*/*", max_bytes: int = L.READ_MAX):
        return L.get(url, allow_private=bool(getattr(self.hub, "allow_private", False)), accept=accept, max_bytes=max_bytes)

    def evidence(self, lab: dict, task: Optional[int], me: str, kind: str, ref: str, text: str, **kw) -> Optional[str]:
        prov = getattr(self.hub, "provenance", None)
        return prov.keep(lab["id"], task, me, kind, ref, text, **kw) if prov and task and (text or "").strip() else None

    def lab_file(self, lab: dict, mid: str):
        with self.hub.store.ro() as c:
            ok = self.hub.labs.has_file(c, lab["id"], mid)
        if not ok or ok["revoked"]:
            raise ResearchError(f"{mid} isn't one of this lab's files. Its files are listed by lab_files.")
        m = self.hub.files.get(mid)
        path = self.hub.files.blob(self.hub.files.row(mid)["artifact"])
        if not path:
            raise ResearchError(f"{m['name']} has no content BouncingMoon can read.")
        with open(path, "rb") as f:
            return m["name"] or mid, f.read(DATASET_MAX + 1)[:DATASET_MAX]

    def _name_of(self, lab: dict, mid: str) -> str:
        with self.hub.store.ro() as c:
            ok = self.hub.labs.has_file(c, lab["id"], mid)
        return (ok["name"] or "") if ok else ""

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
        if r["retracted"] and getattr(self.hub, "provenance", None):   # the lab's evidence from it can't back anything, now or later
            with self.hub.store.tx() as c:
                self.hub.provenance.retract(c, lab["id"], r["doi"])
                hy = getattr(self.hub, "hypotheses", None)
                if hy:
                    hy.refresh_lab(c, lab["id"])
        notes = "; ".join(f"{n['type']}" + (f" ({n['date']})" if n.get("date") else "") + (f", notice {n['notice']}" if n.get("notice") else "")
                          for n in r["notices"])
        head = (f"RETRACTED: {r['doi']} can't back any claim; the lab's evidence from it is marked retracted." if r["retracted"]
                else f"{r['doi']}: no retraction found" + (f" ({notes})" if notes else "") + ".")
        return head + (f" Notices: {notes}." if r["retracted"] and notes else "") + f" Checked {', '.join(r['checked']) or 'nothing'}" + (
            f"; couldn't reach {', '.join(r['failed'])}" if r["failed"] else "") + "."

    def _fetch_dataset(self, me, lab, task, args) -> str:
        hub = self.hub
        files_ok = getattr(hub, "files_ok", None)
        if files_ok:
            with hub.store.ro() as c:
                if not files_ok(c, me):
                    raise ResearchError("Your person switched off files for you, so you can't bring a dataset in.")
        meta: dict = {}
        files = resolve(str(args["source"]), str(args["id"]), args.get("file"), fetch=self.fetch, meta=meta)
        got, total = [], 0
        for name, url in files:
            try:
                hub.files.room_for(DATASET_MAX)       # never fill the disk the lab's records live on
            except Exception as e:
                raise ResearchError(str(e)) from None
            final, ctype, data = self.fetch(url, max_bytes=DATASET_MAX)
            if total + len(data) > DATASET_TOTAL:
                raise ResearchError(f"Together these files are over {DATASET_TOTAL // 2 ** 20} MB, more than a run can have in data/. "
                                    "Pick one with `file`.")
            total += len(data)
            name = re.sub(r"[^\w.\-]", "_", name)[:120] or "data"
            sha = hashlib.sha256(data).hexdigest()
            aid = hub.save_bytes(name, data, ctype.split(";")[0] or "application/octet-stream", me)
            mid = hub.files.from_artifact(me, aid, check=False)["id"]
            got.append((name, mid, sha, final, len(data)))
        with hub.store.tx() as c:
            hub.labs.attach(c, lab["id"], me, [m for _, m, _, _, _ in got], task=task)
            dc = getattr(hub, "datachecks", None)
            for (n, m, _, u, _), (orig, _) in zip(got, files):      # where each came from, with its dataset's label when known
                if dc:
                    dc.fetched(c, lab["id"], m, me, str(args["source"]), str(args["id"]), u, os.path.basename(orig) or n, meta.get("license"))
            hub.labs.event(c, lab, "file", f"{me} brought in dataset {args['source']}:{args['id']}: " + "; ".join(
                f"{n} from {u} (sha256 {s[:16]}…, {b:,} bytes)" for n, _, s, u, b in got), by=me)
            hub.lab_changed(c, lab["thread"])
        labels = {}
        dc = getattr(hub, "datachecks", None)
        if dc:
            with hub.store.ro() as c:
                labels = {m: dc.origin(c, lab["id"], m, n, me)["words"] for n, m, _, _, _ in got}
        return ("In the lab's files now (runs read them from data/<name>, up to 200 MB of the lab's files per run):\n" + "\n".join(
            f"- {n} ({m}), {b:,} bytes, sha256 {s[:16]}…, from {u}" + (f"; {labels[m]}" if labels.get(m) else "") for n, m, s, u, b in got)
            + "\nCheck each file with inspect_data before a run counts on it (audio: what it holds; a table: its profile).")

    def _inspect_data(self, me, lab, task, args) -> str:
        dc = getattr(self.hub, "datachecks", None)
        if not dc:
            raise ResearchError("This hub can't check data files.")
        from .datacheck import DataCheckError
        ids = list(args.get("ids") or []) + ([args["id"]] if args.get("id") else [])
        try:
            return dc.inspect(me, lab, task, ids)
        except DataCheckError as e:
            raise ResearchError(str(e)) from None

    def _profile_data(self, me, lab, task, args) -> str:
        from .datacheck import is_audio
        if is_audio(self._name_of(lab, str(args["id"]))) and getattr(self.hub, "datachecks", None):
            return self._inspect_data(me, lab, task, {"id": args["id"]})     # audio: what inspect_data measures
        name, data = self.lab_file(lab, str(args["id"]))
        if name.lower().endswith((".parquet", ".arff", ".zip", ".gz")):
            raise ResearchError(f"{name} isn't plain text: profile it with run_code (pandas reads it).")
        against = self.lab_file(lab, str(args["against"])) if args.get("against") else None
        p = profile(data, name, (against[1], against[0]) if against else None, args.get("target"))
        text = profile_text(p, against[0] if against else None)
        ev = self.evidence(lab, task, me, "run", f"profile:{args['id']}" + (f":{args['against']}" if args.get("against") else ""), text,
                           title=f"Profile of {name}")
        dc = getattr(self.hub, "datachecks", None)
        if dc:                                    # a profiled table counts as checked, as inspect_data's would
            dc._record(me, lab, task, str(args["id"]), "table", {k: p[k] for k in ("rows", "columns", "duplicates", "truncated")}, None, text)
        return (f"Evidence {ev} (this report: cite it in claims of kind run).\n" if ev else "") + text
