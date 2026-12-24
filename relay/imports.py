"""Import work done elsewhere into a notebook: a Hugging Face Space, a GitHub repo, or a ZIP of scripts, logs, results
and a README becomes cells anyone in the notebook can open and run again here, so the hub's checks can apply to it.

Two steps, and nothing is made before the person has seen what will be:

    POST /imports/read          {url} (JSON), or a ZIP as the raw body (?name=work.zip)   ->  the reading; nothing made yet
    GET  /imports/{id}                                                                 ->  the reading again
    POST /imports/{id}/make     {into: "new" | lab_…, rerun: "claim" | "all" | "none"}  ->  the notebook and its imported cells
                                (a new one may carry the New screen's name, question, method, members and start: false;
                                its agents start only once every file is in)
    POST /imports/{id}/lock                                     lock the README's drafted test, then rerun the runs it rests on
    POST /imports/{id}/rerun    {script, row}                                          run imported code again here
    PUT  /imports/{id}/licence  {licence}

Reading it:
- Untrusted, all of it. A link is fetched only from the source's own servers, at one pinned commit, through the hub's
  public-address fetch (literature.get and literature.download: no private addresses, every redirect checked). A ZIP is
  read entry by entry: no absolute paths, no "..", no links, nothing encrypted, each file and the whole capped while it
  streams (never trusting the sizes it claims). Nothing in it runs on import: only an explicit rerun runs it, as an
  ordinary experiment of the notebook, on the notebook's own machine.
- Keys and tokens are always taken out before any file is kept, and listed (file, line, kind): Yelp's detect-secrets
  (Apache-2.0) finds them, with the provider keys it doesn't know added here (Hugging Face, Anthropic, OpenAI project
  keys, Google, Modal, Replicate). A file that is only a private key (.pem, an SSH key) is refused whole.
- Its licence: a LICENSE file, the Space's or repo's own record, or the README's own words, and where it was read.
  With none, the notebook stays visible only to its owner, and Share is off until one is set (PUT licence).
- One cell per script (.py, and a Jupyter notebook's code cells, read with nbformat). A shell script is the order of the
  runs: each `python script.py args > logs/x.log` in it is one run of that script, its saved output that log. A log no
  shell script names goes to the script whose name it carries. Each run is a row inside its script's cell.
- The README's claim becomes an idea whose test is drafted (ideas.py) from the METRIC lines the imported logs printed,
  marked as the hub hasn't checked it.

What counts:
- Imported numbers never count: they are never written where the gates read (the metrics table).
- A rerun here is an experiment of the notebook, made after the test is locked; its METRIC lines are its own.
- The claim's reruns count toward its idea together or not at all: only once every run the claim rests on has run again
  here, each printing exactly the numbers its imported log did. If one differs, none counts. The receipt says the test was
  locked after the imported numbers were known, and that the counted runs are reruns here.
"""
from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import re
import shlex
import shutil
import stat
import tempfile
import threading
import time
import uuid
import zipfile
from typing import Callable, Optional
from urllib.parse import quote, unquote, urlsplit

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .datasources import size_words
from .labs import MemberIn

SCHEMA = """
CREATE TABLE IF NOT EXISTS imports(
  id TEXT PRIMARY KEY, by TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, commit_ TEXT, owner TEXT,
  licence TEXT, licence_from TEXT, lab TEXT, into_lab TEXT, status TEXT NOT NULL, reading TEXT NOT NULL DEFAULT '{}',
  draft TEXT, hypothesis TEXT, created REAL NOT NULL, made REAL);
CREATE INDEX IF NOT EXISTS imports_by_lab ON imports(lab);
CREATE TABLE IF NOT EXISTS imported_scripts(
  id TEXT PRIMARY KEY, import TEXT NOT NULL, lab TEXT NOT NULL, path TEXT NOT NULL, code TEXT NOT NULL,
  runs TEXT NOT NULL DEFAULT '[]', info TEXT NOT NULL DEFAULT '{}', at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS imported_scripts_by_lab ON imported_scripts(lab, at);
CREATE TABLE IF NOT EXISTS import_reruns(
  run TEXT PRIMARY KEY, script TEXT NOT NULL, row INTEGER NOT NULL, by TEXT NOT NULL, created REAL NOT NULL,
  verdict TEXT, diffs TEXT, counted INTEGER NOT NULL DEFAULT 0)
"""
FILE_MAX = 50 * 2 ** 20           # one file
TOTAL_MAX = 200 * 2 ** 20         # everything one import keeps
FILES_MAX = 2000                  # entries in one ZIP or repo
DIRECTORY_MAX = FILES_MAX * 1024   # a ZIP's list of entries, in bytes, read before it is opened
UPLOAD_MAX = 300 * 2 ** 20        # a ZIP as sent (or a GitHub archive as fetched)
READING_KEEP = 86400              # a reading never made into a notebook is forgotten after a day
CODE_MAX = 150_000                # one script's code (a rerun carries it whole: experiments.CODE_MAX is 200,000)
LOG_KEEP = 12_000                 # characters of a run's saved output the cell shows
MINUTES_DEFAULT = 30              # a rerun's limit when the imported log didn't say how long it took
TAKEN = "[taken out by BouncingMoon]"
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".ipynb_checkpoints", ".mypy_cache", ".pytest_cache",
             ".idea", ".vscode", ".tox", ".cache"}
SKIP_FILES = {".DS_Store", ".gitattributes", "Thumbs.db", ".gitignore"}
KEY_FILE = re.compile(r"(^|/)(id_(rsa|dsa|ecdsa|ed25519)|[^/]*\.(pem|key|p12|pfx|ppk|jks|keystore|der))$", re.I)
KEY_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
TEXT_EXT = {".py", ".ipynb", ".sh", ".bash", ".zsh", ".txt", ".md", ".rst", ".log", ".out", ".err", ".json", ".jsonl", ".csv",
            ".tsv", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".env", ".r", ".jl", ".js", ".ts", ".html", ".tex", ".bib", ""}
LOG_EXT = {".log", ".out", ".err", ".txt"}
HF_HOSTS = ("huggingface.co", ".huggingface.co", ".hf.co")
GH_HOSTS = ("api.github.com", "codeload.github.com", "github.com", "raw.githubusercontent.com")
REV_TRIES = 4                     # a branch named with slashes (feature/x/y): the longest one GitHub is asked about
NAME_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,95}$")
REV_RE = re.compile(r"^[\w.\-/]{1,100}$")

# detect-secrets' own detectors (each a provider's key format, plus keywords and private keys); the high-entropy and
# IP-address ones are left out on purpose: on a folder of results they match hashes, seeds and run ids, and taking those
# out would change the numbers being checked.
PLUGINS = ["ArtifactoryDetector", "AWSKeyDetector", "AzureStorageKeyDetector", "BasicAuthDetector", "CloudantDetector",
           "DiscordBotTokenDetector", "GitHubTokenDetector", "GitLabTokenDetector", "IbmCloudIamDetector", "IbmCosHmacDetector",
           "JwtTokenDetector", "KeywordDetector", "MailchimpDetector", "NpmDetector", "OpenAIDetector", "PrivateKeyDetector",
           "PypiTokenDetector", "SendGridDetector", "SlackDetector", "SoftlayerDetector", "SquareOAuthDetector",
           "StripeDetector", "TelegramBotTokenDetector", "TwilioKeyDetector"]
# the keys research code carries that detect-secrets 1.5 has no detector for (24 fake keys, one per format: 16 found
# by its detectors as set here, 24 with these)
EXTRA = [("Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
         ("Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
         ("OpenAI key", re.compile(r"\bsk-(?:proj|svcacct|admin)-[A-Za-z0-9_\-]{20,}")),
         ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
         ("Modal token", re.compile(r"\b(?:ak|as)-[A-Za-z0-9]{22}\b")),
         ("Replicate token", re.compile(r"\br8_[A-Za-z0-9]{37}\b")),
         ("npm token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"))]
KIND_WORDS = {"Secret Keyword": "Password or key", "Basic Auth Credentials": "Password in an address", "Private Key": "Private key"}
LICENCES = [("AGPL-3.0", r"\bAGPL|GNU AFFERO GENERAL PUBLIC"), ("LGPL-3.0", r"\bLGPL|GNU LESSER GENERAL PUBLIC"),
            ("GPL-3.0", r"\bGPL[- ]?(?:v?3|-3\.0)|GNU GENERAL PUBLIC LICENSE\s+Version 3"),
            ("GPL-2.0", r"\bGPL[- ]?(?:v?2|-2\.0)|GNU GENERAL PUBLIC LICENSE\s+Version 2"),
            ("Apache-2.0", r"\bApache(?:[- ]License)?[-, ]*(?:Version |v)?2(?:\.0)?\b"), ("MIT", r"\bMIT\b"),
            ("BSD-3-Clause", r"\bBSD[- ]3|3-Clause BSD|Redistribution and use in source and binary forms[\s\S]{0,900}endorse or promote"),
            ("BSD-2-Clause", r"\bBSD[- ]2|2-Clause BSD|Redistribution and use in source and binary forms"),
            ("MPL-2.0", r"\bMPL[- ]?2|Mozilla Public License"), ("CC-BY-4.0", r"\bCC[- ]BY[- ]4"), ("CC0-1.0", r"\bCC0\b"),
            ("Unlicense", r"\bUnlicense\b|This is free and unencumbered software")]
LICENCE_PICKS = ["MIT", "Apache-2.0", "BSD-3-Clause", "BSD-2-Clause", "GPL-3.0", "AGPL-3.0", "MPL-2.0", "CC-BY-4.0", "CC0-1.0", "Unlicense"]
NO_LICENCE = re.compile(r"\b(?:no|without a|without any|has no|not under a|missing a) licen[cs]e\b|\bunlicensed\b|\bnot licen[cs]ed\b", re.I)
_SCAN = threading.Lock()          # detect-secrets keeps its settings in one place per process: one scan at a time


class ImportFailed(Exception):
    """Something the person can act on, in plain words."""


class Private(ImportFailed):
    """The link is to something the hub can't open without the owner's access."""


# ---------------------------------------------------------------- where it comes from
def parse_url(url: str) -> dict:
    """A Hugging Face repo (a Space, a dataset or a model) or a GitHub repo, from the address someone pasted, with the
    branch, tag or commit it names (else its default). A GitHub link to one Jupyter notebook (/blob/…/x.ipynb), and a
    Colab notebook opened from GitHub, is that one notebook (`file`), not its whole repo. After /tree/ or /blob/, `tail`
    keeps the rest of the path: a branch may have slashes in its name, and only GitHub knows where it ends (_fetch_github)."""
    s = str(url or "").strip()
    if not re.match(r"^https?://", s, re.I):
        s = "https://" + s
    try:
        u = urlsplit(s)
    except ValueError:
        raise ImportFailed("Paste a GitHub, Hugging Face or Colab address, or drop a ZIP.") from None
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    if host == "colab.research.google.com" and parts[:1] == ["github"]:
        # a Colab notebook opened from GitHub: colab.research.google.com/github/<owner>/<repo>/blob/<branch>/<path> is
        # that file on GitHub, so it reads as github.com/<owner>/<repo>/blob/<branch>/<path> does
        host, parts = "github.com", parts[1:]
    elif host == "colab.research.google.com":
        where = {"drive": "The hub can't open a Colab notebook kept in Google Drive.",
                 "gist": "The hub can't open a Colab notebook kept in a gist."}.get(parts[0] if parts else "",
                                                                                   "That Colab address doesn't name a notebook on GitHub.")
        raise ImportFailed(where + " In Colab, choose File › Download › Download .ipynb, then drop the file here.")
    if host in ("huggingface.co", "www.huggingface.co", "hf.co"):
        kind = "models"
        if parts and parts[0] in ("spaces", "datasets"):
            kind, parts = parts[0], parts[1:]
        if len(parts) < 2 or not (NAME_RE.match(parts[0]) and NAME_RE.match(parts[1])):
            raise ImportFailed("That Hugging Face address doesn't name a repo: paste one like huggingface.co/spaces/owner/name.")
        rev = parts[3] if len(parts) > 3 and parts[2] in ("tree", "blob", "resolve") else None
        if rev and (not REV_RE.match(rev) or ".." in rev):
            rev = None
        prefix = {"spaces": "spaces/", "datasets": "datasets/", "models": ""}[kind]
        return {"kind": "hf", "repo_type": kind, "repo": f"{parts[0]}/{parts[1]}", "rev": rev, "owner": parts[0],
                "label": f"hf.co/{prefix}{parts[0]}/{parts[1]}"}
    if host in ("github.com", "www.github.com"):
        if len(parts) < 2 or not (NAME_RE.match(parts[0]) and NAME_RE.match(parts[1].removesuffix(".git"))):
            raise ImportFailed("That GitHub address doesn't name a repo: paste one like github.com/owner/name.")
        name = parts[1].removesuffix(".git")
        # a folder (/tree/<branch>/…) or one file (/blob/<branch>/…): the repo at that branch, tag or commit
        tail = [unquote(x) for x in parts[3:]] if len(parts) > 3 and parts[2] in ("tree", "blob") else []
        rev = tail[0] if tail and REV_RE.match(tail[0]) and ".." not in tail[0] else None
        one = bool(tail) and parts[2] == "blob" and len(tail) > 1 and tail[-1].lower().endswith(".ipynb")
        return {"kind": "github", "repo": f"{parts[0]}/{name}", "rev": rev, "owner": parts[0], "label": f"github.com/{parts[0]}/{name}",
                "tail": tail if rev else [], "file": one}
    raise ImportFailed("Paste a GitHub, Hugging Face or Colab address, or drop a ZIP.")


def clean_rel(name: str, root: str = "") -> Optional[str]:
    """A ZIP entry's path inside the import, or None when it isn't safe to recreate: absolute, a drive, "..", empty parts,
    control characters (a backslash counts as a separator, so "..\\x" is caught too)."""
    n = str(name or "").replace("\\", "/")
    if not n or n.startswith("/") or re.match(r"^[A-Za-z]:", n) or "\x00" in n or len(n) > 400:
        return None
    if root and n.startswith(root + "/"):
        n = n[len(root) + 1:]
    parts = n.split("/")
    if any(p in ("", ".", "..") or re.search(r"[\x00-\x1f]", p) for p in parts):
        return None
    return "/".join(parts)


def skipped(rel: str) -> bool:
    parts = rel.split("/")
    return any(p in SKIP_DIRS for p in parts[:-1]) or parts[-1] in SKIP_FILES or parts[-1].startswith("._")


def _write(dest: str, rel: str, chunks, cap: int) -> int:
    """Write one file under `dest` at `rel`, refusing to leave `dest` or to follow a link, and stopping past `cap` bytes."""
    path = os.path.join(dest, *rel.split("/"))
    real_dest = os.path.realpath(dest)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.realpath(os.path.dirname(path)).startswith(real_dest):
        raise ImportFailed("A path in it points outside the folder.")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    n = 0
    with os.fdopen(fd, "wb") as f:
        for chunk in chunks:
            n += len(chunk)
            if n > cap:
                raise OverflowError
            f.write(chunk)
    return n


def extract_zip(path: str, dest: str, notes: dict) -> None:
    """A ZIP's files into `dest`, safely (see clean_rel and _write). What was left out, and why, goes in notes["unplaced"]."""
    try:
        with open(path, "rb") as f:
            end = zipfile._EndRecData(f)  # the stdlib's own reader of the end record (ZIP64 too), before any list is built
        if end is None:
            raise zipfile.BadZipFile
        if end[zipfile._ECD_ENTRIES_TOTAL] > FILES_MAX or end[zipfile._ECD_SIZE] > DIRECTORY_MAX:
            raise ImportFailed(f"It has more than the {FILES_MAX:,} files an import takes. Drop the folder that matters.")
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise ImportFailed("That isn't a ZIP file BouncingMoon can open.") from None
    with z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if len(infos) > FILES_MAX:
            raise ImportFailed(f"It has {len(infos):,} files, more than the {FILES_MAX:,} an import takes. Drop the folder that matters.")
        tops = {i.filename.replace("\\", "/").split("/")[0] for i in infos}
        root = tops.pop() if len(tops) == 1 and all("/" in i.filename.replace("\\", "/") for i in infos) else ""
        total = 0
        for i in infos:
            rel = clean_rel(i.filename, root)
            shown = (rel or i.filename.replace("\\", "/"))[:200]
            if rel is None:
                notes["unplaced"].append({"path": shown, "why": "Its path points outside the folder, so it was left out."})
                continue
            if skipped(rel):
                continue
            if stat.S_ISLNK((i.external_attr >> 16) & 0o177777):
                notes["unplaced"].append({"path": shown, "why": "It's a link to another file, so it was left out."})
                continue
            if i.flag_bits & 0x1:
                notes["unplaced"].append({"path": shown, "why": "It's encrypted, so it was left out."})
                continue
            if i.file_size > FILE_MAX:
                notes["unplaced"].append({"path": shown, "why": f"{size_words(i.file_size)}, over the {FILE_MAX // 2 ** 20} MB limit.",
                                          "size": i.file_size})
                continue
            if total + i.file_size > TOTAL_MAX:
                notes["unplaced"].append({"path": shown, "why": f"Past the {TOTAL_MAX // 2 ** 20} MB one import takes in all."})
                continue
            try:
                with z.open(i) as src:
                    total += _write(dest, rel, iter(lambda: src.read(1 << 20), b""), min(FILE_MAX, TOTAL_MAX - total))
            except OverflowError:
                _drop(dest, rel)
                notes["unplaced"].append({"path": shown, "why": f"It unpacks to more than the {FILE_MAX // 2 ** 20} MB limit."})
            except FileExistsError:
                notes["unplaced"].append({"path": shown, "why": "Another entry has the same path, so this one was left out."})
            except (zipfile.BadZipFile, RuntimeError, OSError, EOFError):
                _drop(dest, rel)
                notes["unplaced"].append({"path": shown, "why": "It couldn't be unpacked."})


def _drop(dest: str, rel: str) -> None:
    try:
        os.remove(os.path.join(dest, *rel.split("/")))
    except OSError:
        pass


def tree(dest: str) -> list:
    """Every regular file under dest, as (relative path, size), links never followed."""
    out = []
    for at, dirs, files in os.walk(dest, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(at, d)))
        for f in sorted(files):
            p = os.path.join(at, f)
            st = os.lstat(p)
            if stat.S_ISREG(st.st_mode):
                out.append((os.path.relpath(p, dest).replace(os.sep, "/"), st.st_size))
    return out


# ---------------------------------------------------------------- keys and tokens, always taken out
def is_text(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
    except OSError:
        return False
    return b"\x00" not in head


def only_a_key(rel: str, path: str) -> bool:
    """A file that is a private key and nothing else: refused whole."""
    if KEY_FILE.search(rel):
        return True
    try:
        with open(path, "rb") as f:
            text = f.read(256 * 1024).decode("utf-8", "replace")
    except OSError:
        return False
    rest = KEY_BLOCK.sub("", text).strip()
    return (bool(KEY_BLOCK.search(text)) and not rest) or text.lstrip().startswith("PuTTY-User-Key-File")


def find_secrets(path: str, rel: str) -> list:
    """[(line, kind, the exact text to take out)] in one text file: detect-secrets' detectors, then EXTRA's."""
    from detect_secrets.core.plugins.util import get_mapping_from_secret_type_to_class
    from detect_secrets.core.scan import scan_file
    from detect_secrets.settings import transient_settings
    hits = []
    from detect_secrets.settings import get_settings
    keyed = [{"name": p} for p in PLUGINS if p != "KeywordDetector"]
    with _SCAN:
        with transient_settings({"plugins_used": [{"name": "KeywordDetector"}]}):
            found = list(scan_file(path))
        # a provider's key format is a key wherever it is: its detectors run without the "indirect reference" filter,
        # which drops every line shaped like `client = connect("…")` (bench: 0 of 24 keys passed to a call were found)
        with transient_settings({"plugins_used": keyed}):
            kept = [k for k in get_settings().filters if "is_indirect_reference" not in k]
        with transient_settings({"plugins_used": keyed, "filters_used": [{"path": k} for k in kept]}):
            found += list(scan_file(path))
        classes = get_mapping_from_secret_type_to_class()
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().split("\n")
    except OSError:
        return []
    for s in found:
        value = s.secret_value or ""
        line = lines[s.line_number - 1] if 0 < s.line_number <= len(lines) else ""
        full = None
        cls = classes.get(s.type)
        rx = getattr(cls, "denylist", None) if cls and s.type not in ("Secret Keyword", "Basic Auth Credentials") else None
        if rx and isinstance(rx, (list, tuple)):
            for r in rx:                              # a detector may report only a token's prefix (ghp): take the whole match
                for m in r.finditer(line):
                    g = re.sub(r"^[\s=:\"']+", "", m.group(0))
                    if value and value in m.group(0) and len(g) >= len(value):
                        full = g
                        break
                if full:
                    break
        text = full or value
        if text and len(text) >= 4:
            hits.append((s.line_number, KIND_WORDS.get(s.type, s.type), text))
    for n, line in enumerate(lines, 1):
        for kind, r in EXTRA:
            for m in r.finditer(line):
                if not any(m.group(0) in t or t in m.group(0) for ln, _, t in hits if ln == n):
                    hits.append((n, kind, m.group(0)))
    return hits


def take_out_secrets(dest: str, files: list) -> tuple:
    """Take every key and token out of the files, in place, before anything is kept. Files that are only a private key are
    deleted. Returns (what was taken out: [{file, line, kind}], what was refused: [{file, why}])."""
    taken, refused = [], []
    for rel, size in files:
        path = os.path.join(dest, *rel.split("/"))
        if only_a_key(rel, path):
            os.remove(path)
            refused.append({"file": rel, "why": "It's only a private key, so it was refused whole and isn't kept anywhere."})
            continue
        if not is_text(path):
            continue
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            text = f.read()
        changed = False
        for m in list(KEY_BLOCK.finditer(text)):      # a private key pasted inside another file: the block goes
            taken.append({"file": rel, "line": text.count("\n", 0, m.start()) + 1, "kind": "Private key"})
        if taken and taken[-1]["file"] == rel:
            text, changed = KEY_BLOCK.sub(TAKEN, text), True
            with open(path, "w", encoding="utf-8", errors="surrogateescape") as f:
                f.write(text)
        hits = find_secrets(path, rel)
        if hits:
            lines = text.split("\n")
            for n, kind, value in sorted(hits, key=lambda x: -len(x[2])):
                if len(value) >= 8:                   # long enough to be only itself: every copy of it goes, wherever it is
                    lines = [l.replace(value, TAKEN) for l in lines]
                elif 0 < n <= len(lines):
                    lines[n - 1] = lines[n - 1].replace(value, TAKEN)
            text, changed = "\n".join(lines), True
            seen = set()
            for n, kind, _ in sorted(hits):
                if (n, kind) not in seen:
                    seen.add((n, kind))
                    taken.append({"file": rel, "line": n, "kind": kind})
        if changed:
            with open(path, "w", encoding="utf-8", errors="surrogateescape") as f:
                f.write(text)
    return taken, refused


# ---------------------------------------------------------------- what it is
def licence_in(text: str) -> Optional[str]:
    for name, rx in LICENCES:
        if re.search(rx, text or "", re.I if name not in ("MIT",) else 0):
            return name
    return None


def front_matter(text: str) -> tuple:
    """(the README's YAML card as a dict of simple keys, the number of lines it takes)."""
    lines = (text or "").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, 0
    card = {}
    for i, l in enumerate(lines[1:], 1):
        if l.strip() == "---":
            return card, i + 1
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", l)
        if m:
            card[m.group(1).lower()] = m.group(2).strip().strip("'\"")
    return {}, 0


def spdx(name: str) -> str:
    """A licence id as SPDX spells it ("apache-2.0" on a Hugging Face card is Apache-2.0)."""
    n = " ".join(str(name).split())[:60]
    return next((p for p in LICENCE_PICKS + [x for x, _ in LICENCES] if p.lower() == n.lower()), n)


def licence_of(dest: str, files: list, readme: Optional[str], told: Optional[str] = None) -> Optional[dict]:
    """The work's licence and where it was read: a LICENSE file, then the repo's own record (`told`), then the README's
    card or its own words. None when nothing says one, or the README says there is none."""
    for rel, _ in files:
        if re.fullmatch(r"(LICEN[CS]E|COPYING)(\.(md|txt|rst))?", rel, re.I):
            try:
                with open(os.path.join(dest, *rel.split("/")), encoding="utf-8", errors="replace") as f:
                    text = f.read(200_000)
            except OSError:
                continue
            return {"name": licence_in(text) or "See its LICENSE file", "from": rel}
    if told and told.upper() not in ("NOASSERTION", "OTHER"):
        return {"name": spdx(told), "from": "the repo's own page"}
    if not readme:
        return None
    card, skip = front_matter(readme)
    if card.get("license"):
        return {"name": spdx(card["license"]), "from": "README.md, its card"}
    lines = readme.split("\n")
    if NO_LICENCE.search(readme):
        return None
    for n, l in enumerate(lines[skip:], skip + 1):
        if re.search(r"licen[cs]", l, re.I) or re.search(r"\((?:[^()]{0,30})\)", l):
            for name, rx in LICENCES:
                hit = re.search(r"\(\s*" + rx + r"[^()]*\)", l, 0 if name == "MIT" else re.I) or (
                    re.search(r"licen[cs]", l, re.I) and re.search(rx, l, 0 if name == "MIT" else re.I))
                if hit:
                    return {"name": name, "from": f"README.md, line {n}"}
    return None


def md_plain(s: str) -> str:
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"[*_`]{1,3}", "", s)
    return " ".join(s.split())


def claim_of(readme: Optional[str]) -> Optional[dict]:
    """The README's claim: what it says is true, where it says it, and the word it uses for it ("verified"), kept as its
    word. Read from a bold "Claim…" lead-in, a Claim/Result heading, or the first paragraph after the title."""
    if not readme:
        return None
    card, skip = front_matter(readme)
    lines = readme.split("\n")
    at, text = None, ""

    def para(i: int, first: str = "") -> str:
        out = [first] if first.strip() else []
        for l in lines[i:]:
            if not l.strip() or l.lstrip().startswith(("#", "|", "```", "- ", "* ", "1.")):
                if out:
                    break
                continue
            out.append(l)
        return " ".join(out)
    for i in range(skip, len(lines)):
        m = re.match(r"^\s*\*\*\s*(claims?\b[^*]*)\*\*\s*(.*)$", lines[i], re.I)
        if m:
            at, text = i + 1, para(i + 1, m.group(2))
            break
    if at is None:
        for i in range(skip, len(lines)):
            m = re.match(r"^\s*(?:#{1,4}\s*)?(claim|result|finding|conclusion)s?\b\s*[:.]?\s*(.*)$", lines[i], re.I)
            if m and not re.match(r"^\s*#{1,4}", lines[i]) and m.group(2).strip():
                at, text = i + 1, para(i + 1, m.group(2))
                break
            if m and re.match(r"^\s*#{1,4}", lines[i]):
                at, text = i + 2, para(i + 1)
                break
    text = md_plain(text)
    if not text:
        return None
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z(\"“])", text)
    text = " ".join(sentences[:2])[:600]
    word = None
    for n, l in enumerate(lines[skip:], skip + 1):
        w = re.search(r"\b(verified|reproduced|replicated|confirmed)\b", l, re.I)
        if w and re.search(r"verdict|result|status|claim|\*\*|^#", l, re.I):
            word = {"word": w.group(1).lower(), "line": n}
            break
    title = next((md_plain(l[2:]) for l in lines[skip:] if l.startswith("# ")), None) or card.get("title")
    return {"text": text, "file": "README.md", "line": at, "word": word, "title": title}


def requirements_of(dest: str, files: list) -> list:
    """The packages the work pins: requirements.txt (at the top, or in env/), exact pins kept, the rest as written."""
    for want in ("requirements.txt", "env/requirements.txt", "requirements.lock.txt", "env/requirements.lock.txt"):
        rel = next((r for r, _ in files if r.lower() == want), None)
        if not rel:
            continue
        out = []
        with open(os.path.join(dest, *rel.split("/")), encoding="utf-8", errors="replace") as f:
            for l in f:
                l = l.split("#", 1)[0].strip()
                if l and not l.startswith("-") and re.match(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\],<>=!~ ]{0,100}$", l):
                    out.append(" ".join(l.split()))
        return out[:40]
    return []


def shell_runs(text: str) -> list:
    """Each Python run a shell script makes, in order: (script path, args, the log its output goes to). Simple loops
    (`for x in a b; do … $x … done`) are unrolled; a variable it doesn't set is left as written."""
    raw = text.replace("\\\n", " ").split("\n")
    out, env = [], {}

    def runs_in(line: str, bind: dict) -> None:
        for part in re.split(r"\s*(?:;|&&|\|\|)\s*|\s&\s*$|\s&\s+", line):
            part = part.strip()
            if not part or part.startswith("#"):
                continue
            for k, v in bind.items():
                part = re.sub(r"\$\{?" + re.escape(k) + r"\}?(?![\w])", v, part)
            try:
                toks = shlex.split(part, comments=True)
            except ValueError:
                continue
            i = next((j for j, t in enumerate(toks) if re.search(r"(^|/)(python3?|\$\{?PY\}?)$|^\$\{?PYTHON\}?$", t)), None)
            if i is None:
                continue
            j = i + 1
            while j < len(toks) and toks[j].startswith("-"):
                j += 2 if toks[j] in ("-W", "-X") else 1
            if j >= len(toks) or not toks[j].endswith(".py"):
                continue
            script, args, log = toks[j], [], None
            k = j + 1
            while k < len(toks):
                t = toks[k]
                if t in (">", "1>", ">>") and k + 1 < len(toks):
                    log = toks[k + 1]
                    k += 2
                    continue
                if t.startswith(">") and len(t) > 1 and not t.startswith(">&"):
                    log = t.lstrip(">")
                elif re.match(r"^(2>&1|2>|&>|\d?>&\d|<)", t) or t == "&":
                    pass
                else:
                    args.append(t)
                k += 1
            out.append({"script": os.path.normpath(script).replace(os.sep, "/"),
                        "args": args, "log": os.path.normpath(log).replace(os.sep, "/") if log else None})
    i = 0
    while i < len(raw):
        line = raw[i].strip()
        if re.match(r"^for\s+\w+\s+in\s+[^;]+;?$", line) and i + 1 < len(raw) and re.match(r"^\s*do\b", raw[i + 1]):
            line = line.rstrip(";") + "; do " + raw[i + 1].strip()[2:].strip()      # `do` on the next line
            i += 1
        m = re.match(r"^for\s+(\w+)\s+in\s+(.+?);\s*do\s*(.*)$", line)
        if m:
            words = shlex.split(m.group(2)) if "$" not in m.group(2) else []
            first, i = m.group(3), i + 1
            one_line = re.search(r"(?:^|[;&\s])done\s*$", first)       # for x in a b; do …; done, all on one line
            body = [re.sub(r"(?:^|[;&\s])done\s*$", "", first).strip()] if one_line else ([first] if first.strip() else [])
            if not one_line:
                while i < len(raw) and not re.match(r"^\s*done\b", raw[i]):
                    body.append(raw[i].strip())
                    i += 1
                i += 1
            for w in words:
                for b in body:
                    runs_in(b, {**env, m.group(1): w})
            continue
        a = re.match(r"^(?:export\s+)?(\w+)=([^\s;$`]+)$", line)
        if a:
            env[a.group(1)] = a.group(2).strip("'\"")
        else:
            runs_in(line, env)
        i += 1
    return out


SECONDS = [re.compile(r'"(?:seconds|elapsed|runtime|time)"\s*:\s*([0-9]+(?:\.[0-9]+)?)'),
           re.compile(r"\b(?:took|in|elapsed:?|runtime:?)\s+([0-9]+(?:\.[0-9]+)?)\s*(?:s|sec|seconds)\b", re.I),
           re.compile(r"\b(?:took|in|elapsed:?|runtime:?)\s+([0-9]+(?:\.[0-9]+)?)\s*(?:min|minutes)\b", re.I)]


def seconds_in(log: str) -> Optional[float]:
    for k, rx in enumerate(SECONDS):
        hits = [float(x) for x in rx.findall(log or "")]
        if hits:
            return round(max(hits) * (60 if k == 2 else 1), 1)
    return None


def needs_gpu(code: str) -> bool:
    return bool(re.search(r"\.cuda\(|torch\.cuda\.(?!is_available)|device\s*=\s*[\"']cuda|jax\.devices\([\"']gpu", code or ""))


def needs_net(code: str) -> bool:
    return bool(re.search(r"urllib\.request|urlopen\(|requests\.(?:get|post)\(|\bwget\b|\bcurl\b|hf_hub_download|snapshot_download|"
                          r"load_dataset\(|from_pretrained\(", code or ""))


def notebook_parts(text: str) -> tuple:
    """A Jupyter notebook's code (its code cells, in order) and its saved output, read with nbformat."""
    import nbformat
    nb = nbformat.reads(text, as_version=4)
    code, out = [], []
    for cell in nb.cells:
        if cell.cell_type != "code":
            continue
        src = cell.source if isinstance(cell.source, str) else "".join(cell.source)
        if src.strip():
            code.append(src)
        for o in cell.get("outputs", []) or []:
            if o.get("output_type") == "stream":
                out.append(o.get("text") if isinstance(o.get("text"), str) else "".join(o.get("text") or []))
            elif o.get("output_type") in ("execute_result", "display_data"):
                t = (o.get("data") or {}).get("text/plain")
                if t:
                    out.append(t if isinstance(t, str) else "".join(t))
    return "\n\n".join(code), "".join(x if x.endswith("\n") else x + "\n" for x in out)


def _read(dest: str, rel: str, n: int = 4 * 2 ** 20) -> str:
    with open(os.path.join(dest, *rel.split("/")), encoding="utf-8", errors="replace") as f:
        return f.read(n)


def table(log: str) -> dict:
    """Every METRIC value under its (name, seed, arm), in the order printed."""
    from .hypotheses import parse_metrics
    t = {}
    for m in parse_metrics(log or ""):
        t.setdefault((m["name"], m["seed"], m["arm"]), []).append(m["value"])
    return t


def means(log: str, metric: Optional[str]) -> dict:
    """Each arm's mean of one metric in a run's output (all its seeds)."""
    from .hypotheses import parse_metrics
    by = {}
    for m in parse_metrics(log or ""):
        if m["name"] == metric and m["arm"]:
            by.setdefault(m["arm"], []).append(m["value"])
    return {a: sum(v) / len(v) for a, v in by.items() if v}


def read_tree(dest: str, files: list, told_licence: Optional[str] = None) -> dict:
    """What the import holds, worked out from its files alone: scripts and their runs, the order of runs, outputs, data,
    packages, the README's claim, the licence. Nothing here runs anything."""
    rels = {r for r, _ in files}
    size = dict(files)
    readme_rel = next((r for r in sorted(rels, key=lambda r: (r.count("/"), r)) if re.fullmatch(r"readme(\.(md|txt|rst))?", r.split("/")[-1], re.I)), None)
    readme = _read(dest, readme_rel, 400_000) if readme_rel else None
    scripts, order, logs_used = {}, [], set()
    for rel in sorted(rels):
        low = rel.lower()
        if low.endswith(".py") and size[rel] <= CODE_MAX and not re.search(r"(^|/)(setup|conftest)\.py$|(^|/)tests?/", low):
            scripts[rel] = {"path": rel, "kind": "py", "code": _read(dest, rel, CODE_MAX), "runs": []}
        elif low.endswith(".ipynb") and size[rel] <= 20 * 2 ** 20:
            try:
                code, out = notebook_parts(_read(dest, rel, 20 * 2 ** 20))
            except Exception:
                continue
            s = {"path": rel, "kind": "ipynb", "code": code[:CODE_MAX], "runs": []}
            if out.strip():
                s["runs"].append({"label": "Saved in the notebook", "args": [], "log": out, "from": rel})
            scripts[rel] = s
    # shell scripts: the order of the runs, and which log each run wrote
    for rel in sorted(r for r in rels if r.lower().endswith((".sh", ".bash"))):
        calls = shell_runs(_read(dest, rel, 400_000))
        mine = []
        for call in calls:
            here = os.path.dirname(rel)
            target = call["script"] if call["script"] in scripts else os.path.normpath(os.path.join(here, call["script"])).replace(os.sep, "/")
            if target not in scripts:
                continue
            log_rel = call["log"]
            if log_rel and log_rel not in rels:
                alt = os.path.normpath(os.path.join(here, log_rel)).replace(os.sep, "/")
                log_rel = alt if alt in rels else log_rel
            run = {"label": " ".join(a for a in call["args"] if a) or os.path.basename(target), "args": call["args"],
                   "log": _read(dest, log_rel) if log_rel in rels else None, "from": log_rel if log_rel in rels else None}
            if log_rel in rels:
                logs_used.add(log_rel)
            scripts[target]["runs"].append(run)
            mine.append(target)
        if calls:
            order.append({"path": rel, "calls": len(calls), "scripts": list(dict.fromkeys(mine))})
    # logs no shell script named: to the script whose name they carry
    unplaced = []
    for rel in sorted(r for r in rels if os.path.splitext(r)[1].lower() in LOG_EXT and r not in logs_used):
        low = rel.lower()
        if not (low.startswith(("logs/", "log/", "output/", "outputs/")) or low.endswith((".log", ".out", ".err"))):
            continue
        stem = re.sub(r"\.(log|out|err|txt)$", "", os.path.basename(low))
        names = {s: re.sub(r"^(run|main|train|eval)_", "", os.path.splitext(os.path.basename(s))[0].lower()) for s in scripts}
        best = max((s for s, n in names.items() if len(n) >= 3 and stem.startswith(n)), key=lambda s: len(names[s]), default=None)
        if best:                                          # logs/harder_cloud.log is harder.py's
            label = stem[len(names[best]):].strip("_-") or stem
            scripts[best]["runs"].append({"label": label, "args": [], "log": _read(dest, rel), "from": rel})
            logs_used.add(rel)
        else:
            unplaced.append({"path": rel, "why": "A log no script names, so it stays a file."})
    for s in scripts.values():
        for r in s["runs"]:
            r["seconds"] = seconds_in(r["log"]) if r.get("log") else None
            r["metrics"] = len(table(r["log"] or "")) and sum(len(v) for v in table(r["log"] or "").values())
        s["gpu"], s["network"] = needs_gpu(s["code"]), needs_net(s["code"])
    return {"readme": readme, "readme_rel": readme_rel, "scripts": scripts, "order": order, "logs_used": sorted(logs_used),
            "unplaced": unplaced, "licence": licence_of(dest, files, readme, told_licence), "claim": claim_of(readme),
            "requirements": requirements_of(dest, files)}


def drafted_test(scripts: dict, claim: Optional[dict]) -> tuple:
    """(fields, guessed): the claim's test, drafted from the METRIC lines the imported runs printed. The metric the most
    runs printed; the arm the claim names (else the first); the baseline, the closest rival in the imported numbers;
    lower is better when the claim or the metric says so. Nothing here is checked: the person checks it before locking."""
    from .ideas import SEEDS, heuristic, name_direction
    count, arms_of = {}, {}
    for s in scripts.values():
        for r in s["runs"]:
            names = {}
            for (name, seed, arm), _ in table(r.get("log") or "").items():
                names.setdefault(name, set()).add(arm)
            for name, arms in names.items():
                count[name] = count.get(name, 0) + 1
                arms_of.setdefault(name, set()).update(a for a in arms if a)
    words = (claim or {}).get("text") or ""
    if not count:
        if not words:
            return None, []
        f, found = heuristic(words)
        return f, [k for k in ("metric", "arm", "baseline") if k not in found]
    said = claim_tokens(words)
    score = {n: len(said & set(re.split(r"[_\W]+", n.lower()))) for n in count}
    rank = sorted(count, key=lambda n: (-score[n], -count[n], -len(arms_of.get(n, ())), n))
    metric = rank[0]
    tied = len(rank) > 1 and score[rank[1]] == score[metric] and count[rank[1]] == count[metric]
    arms = sorted(arms_of.get(metric) or [])
    said = name_direction(metric)                 # the metric's own name first ("error_reduction" is better higher)
    lower = (said is False) if said is not None else bool(re.search(
        r"\b(lowest|lower|less|least|smaller|smallest|fewer|reduc\w*|error|loss|mise|mse|rmse|mae|wer|cer|perplexity)\b", words, re.I))
    at = {a: re.search(r"(?<![\w-])" + re.escape(a.replace("_", " ")) + r"(?![\w-])", words.replace("_", " "), re.I) for a in arms}
    named = sorted((a for a in arms if at[a]), key=lambda a: at[a].start())          # the arm the claim names first
    arm = named[0] if named else (arms[0] if arms else "new")
    total = {}
    for s in scripts.values():
        for r in s["runs"]:
            for a, v in means(r.get("log") or "", metric).items():
                total.setdefault(a, []).append(v)
    pool = [a for a in total if a != arm and a in named] or [a for a in total if a != arm]   # rivals the claim names, first
    rivals = sorted((sum(total[a]) / len(total[a]), a) for a in pool)
    base = (rivals[0][1] if lower else rivals[-1][1]) if rivals else "current"
    seeds = {seed for s in scripts.values() for r in s["runs"] for (name, seed, a) in table(r.get("log") or "") if name == metric and a == arm and seed}
    f = {"metric": metric, "arm": arm, "baseline": base, "higher": not lower, "seeds": min(200, max(3, len(seeds))) if seeds else SEEDS,
         "predicted": None}
    guessed = ["baseline"] + ([] if named else ["arm"]) + (["metric"] if tied else [])
    return f, guessed


def claim_tokens(words: str) -> set:
    """The claim's words as a metric's name would spell them: "d = 10" is d10, "n = 2,000" is n2000."""
    w = re.sub(r"(?<=\d),(?=\d{3})", "", words.lower())
    w = re.sub(r"\b([a-z])\s*=\s*(\d+)", r"\1\2", w)
    return set(re.split(r"[_\W]+", w)) - {""}


def flat_name(rel: str) -> str:
    """A file's name among the notebook's files: its path, folders joined with --, short enough to keep."""
    name = rel.replace("/", "--")
    if len(name) <= 120:
        return name
    tag = hashlib.sha1(rel.encode()).hexdigest()[:8]
    return f"{tag}--{os.path.basename(rel)[-100:]}"


def launcher(path: str, code: str, args: list, files: dict) -> str:
    """The code a rerun runs: the imported folder rebuilt from the notebook's files (data/<name>), the script itself as it
    was imported, then run from that folder with its arguments, as the imported run ran it."""
    return ("# Run again here: " + path + (" " + " ".join(args) if args else "") + ", as the imported run ran it.\n"
            "import glob, os, runpy, shutil, sys\n"
            f"FILES = {json.dumps(files, indent=0, sort_keys=True)}\n"
            f"SCRIPT, ARGS, CODE = {json.dumps(path)}, {json.dumps(args)}, {json.dumps(code)}\n"
            "home = os.path.abspath('data')\n"
            "root = os.path.abspath('imported')\n"
            "for name, rel in FILES.items():\n"
            "    src = os.path.join(home, name)\n"
            "    if not os.path.exists(src):\n"
            "        src = next(iter(glob.glob(os.path.join(home, '*-' + name))), src)\n"
            "    if os.path.exists(src):\n"
            "        dst = os.path.join(root, *rel.split('/'))\n"
            "        os.makedirs(os.path.dirname(dst), exist_ok=True)\n"
            "        shutil.copyfile(src, dst)\n"
            "dst = os.path.join(root, *SCRIPT.split('/'))\n"
            "os.makedirs(os.path.dirname(dst), exist_ok=True)\n"
            "open(dst, 'w').write(CODE)\n"
            "os.chdir(root)\n"
            "sys.argv = [SCRIPT, *ARGS]\n"
            "sys.path.insert(0, os.path.dirname(dst))\n"
            "runpy.run_path(dst, run_name='__main__')\n")


def compare(imported_log: str, here_log: str) -> dict:
    """Did the run here print exactly the numbers the imported run did? Read from both outputs' METRIC lines, or, when the
    imported output has none, from the numbers in it (compare_numbers)."""
    a, b = table(imported_log), table(here_log)
    if not a:
        return compare_numbers(imported_log, here_log)
    diffs = []
    for k in sorted(set(a) | set(b), key=str):
        x, y = a.get(k), b.get(k)
        if x != y:
            diffs.append({"name": k[0], "seed": k[1], "arm": k[2], "was": x[-1] if x else None, "now": y[-1] if y else None})
    return {"verdict": "same" if not diffs else "different", "diffs": diffs[:40], "n": sum(len(v) for v in a.values()),
            "moved": len(diffs)}


# ------------------------------------------------------------ outputs without METRIC lines: their numbers, by where they sit
# A rerun of a run whose saved output has no METRIC lines is compared by the numbers in it: each number keyed by its line
# (the line with its numbers taken out) and its place on the line, or by its path in a JSON output. What changes from one
# run to the next on its own is left out: progress bars (tqdm), clock times and dates, durations and timings, process ids,
# ports, memory addresses and hashes, version numbers, and digits inside names (blue_share_steps_45000). Numbers the
# rerun prints that the imported output didn't (a new warning) don't count against it. None of this is METRIC: these
# numbers count toward no verdict.
NUM = re.compile(r"(?<![\w.])[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?(?![\w.])")
NOISE_TEXT = [re.compile(x) for x in (
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?",   # dates, timestamps
    r"\b\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?\b",                                                 # clock times, 00:15<02:20
    r"\b0x[0-9a-fA-F]+\b", r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",   # addresses, uuids
    r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,}\b",                                          # hashes, commits
    r"\bv?\d+(?:\.\d+){2,}\b",                                                                     # versions, addresses
    r"[-+]?\d+(?:\.\d+)?\s*(?:ms|µs|us|ns|s|sec|secs|seconds?|mins?|minutes?|h|hrs?|hours?)\b(?!\s*[=:])",  # durations
    r"[-+]?\d+(?:\.\d+)?\s*(?:it/s|s/it|steps/s|samples/s|tok/s|tokens/s)",                          # rates
)]
NOISE_WORD = re.compile(r"(?:^|[\s_.\-\"'{,(\[])(?P<w>time|times|timestamp|took|elapsed|duration|runtime|wall|walltime|seconds?|secs?|"
                        r"ms|minutes?|mins?|hours?|pid|ppid|port|date|eta|speed|throughput|mem|memory|rss|gpu_mem|uptime|"
                        r"started|finished|start_time|end_time|created|updated)[\s\"':=]*$", re.I)
MACHINE = {"pid", "ppid", "port", "speed", "throughput", "mem", "memory", "rss", "gpu_mem"}


def aside_of(label: str) -> Optional[str]:
    """A bare number under a timing or machine label (time: 0.81, "seconds": 166.2, pid 4242) is kept but set apart:
    "timing" or "machine". It may be noise, or a result (a survival time), so a move is shown, never hidden."""
    m = NOISE_WORD.search(label)
    return None if not m else "machine" if m.group("w").lower() in MACHINE else "timing"
PROGRESS = re.compile(r"\d+%\|.*\||\|[█▏▎▍▌▋▊▉ #=>-]{3,}\||\b\d+/\d+\s*\[\d|it/s\]|s/it\]|^\s*(?:epoch|step|batch)?\s*\d+/\d+\s*$", re.I)


def _flat(v, path: str, out: list) -> None:
    if isinstance(v, dict):
        for k, x in v.items():
            _flat(x, f"{path}.{k}" if path else str(k), out)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _flat(x, f"{path}[{i}]", out)
    elif isinstance(v, (int, float)) and not isinstance(v, bool):
        out.append((path, path, float(v), aside_of(path.rsplit(".", 1)[-1].split("[")[0])))


def numbers_of(log: str, raw: bool = False) -> list:
    """[(key, name, value, aside)]: the numbers an output printed, in order, each with where it sits (see above), and
    "timing" or "machine" for one set apart (aside_of). `raw`: every number on every line, noise and all (what a plain
    number diff would compare; kept to measure the noise rules)."""
    text = (log or "")[:4 * 2 ** 20]
    out = []
    if not raw:
        try:                                              # an output that is one JSON document
            _flat(json.loads(text), "", out)
            return out
        except Exception:                                 # not JSON, or JSON too deep to walk: read as text
            out = []
    seen, header = {}, None
    for line in re.split(r"[\r\n]+", text):
        if not line.strip() or line.lstrip().startswith("METRIC"):
            continue
        cols, numeric = header, bool(NUM.search(line))   # a line of words is a table's header for the rows under it
        names = line.split()
        header = (cols if numeric and cols and len(names) == len(cols) else None if numeric
                  else names if len(names) >= 2 and all(re.fullmatch(r"[A-Za-z_][\w.%/()-]{0,40}", w) for w in names) else None)
        if not raw:
            if PROGRESS.search(line):
                continue
            st = line.strip()
            if st.startswith(("{", "[")):
                k0 = len(out)
                try:                                      # a JSON line
                    _flat(json.loads(st), "", out)
                    n = seen["{json}"] = seen.get("{json}", 0) + 1
                    out[k0:] = [(f"{k}#{n}", name, v, a) for k, name, v, a in out[k0:]]
                    continue
                except Exception:
                    del out[k0:]
            for rx in NOISE_TEXT:
                line = rx.sub(" ~ ", line)
        hits = list(NUM.finditer(line))
        if not hits:
            continue
        shape = NUM.sub("#", line).strip()
        n = seen[shape] = seen.get(shape, 0) + 1
        words = line.split()
        for j, m in enumerate(hits):
            before = line[:m.start()]
            name = " ".join(before.replace("~", " ").split()).rstrip(" :=,;([{") or f"number {j + 1} of “{shape[:40]}”"
            if cols and len(cols) == len(words):          # a row of a table under its header: the row's name and the column's
                name = f"{words[0]} {cols[len(before.split())]}" if len(before.split()) < len(cols) else name
            try:
                out.append((f"{shape}|{j}|{n}", name[-80:], float(m.group(0)), None if raw else aside_of(before)))
            except ValueError:
                continue
    return out


def compare_numbers(imported_log: str, here_log: str, raw: bool = False) -> dict:
    """The same comparison as compare's, for outputs without METRIC lines: every number the imported output printed,
    against the number in the same place here."""
    a = numbers_of(imported_log, raw)
    if not a:                                             # no numbers at all: its words, line by line
        lines = lambda t: [" ".join(l.split()) for l in re.split(r"[\r\n]+", t or "") if l.strip() and not PROGRESS.search(l)]
        was, now = lines(imported_log), lines(here_log)
        if not was:
            return {"verdict": "nothing", "diffs": [], "by": "numbers"}
        k = next((i for i, l in enumerate(was) if i >= len(now) or now[i] != l), None)
        return ({"verdict": "same", "diffs": [], "n": 0, "moved": 0, "by": "text"} if k is None else
                {"verdict": "different", "diffs": [{"name": f"line {k + 1}", "seed": None, "arm": None, "was": was[k][:200],
                                                    "now": now[k][:200] if k < len(now) else None}], "n": 0, "moved": 1, "by": "text"})
    b = {k: v for k, _, v, _ in numbers_of(here_log, raw)}
    moved = [{"name": name, "seed": None, "arm": None, "was": v, "now": b.get(k), **({"aside": side} if side else {})}
             for k, name, v, side in a if b.get(k) != v]
    diffs = [d for d in moved if "aside" not in d]
    aside = [d for d in moved if "aside" in d]            # timing or machine numbers that moved: shown, set apart
    verdict = "different" if diffs else "apart" if aside else "same"
    return {"verdict": verdict, "diffs": (diffs[:40] + aside[:10]), "n": len(a), "moved": len(diffs), "aside": len(aside), "by": "numbers"}


def stated_numbers(readme: Optional[str], claim: Optional[dict]) -> list:
    """The results a README states: numbers with decimals in its claim and in its tables (0.878, −0.789), with their
    precision. Settings (50 runs, step 50,000) have none, so they aren't taken for results."""
    if not readme:
        return []
    text = (claim or {}).get("text") or ""
    text += "\n" + "\n".join(l for l in readme.split("\n") if l.lstrip().startswith("|"))
    out = []
    for m in re.finditer(r"(?<![\w.])([-−–]?)(\d+)\.(\d+)(?![\w.])", text):
        v = float(f"{'-' if m.group(1) else ''}{m.group(2)}.{m.group(3)}")
        if (v, len(m.group(3))) not in out:
            out.append((v, len(m.group(3))))
    return out


def rests_on(scripts: dict, stated: list) -> dict:
    """{script path: [row]}: the runs whose saved output holds at least two of the README's stated results (one, when it
    states one), as printed or rounded to the README's precision. Read from outputs without METRIC lines."""
    if not stated:
        return {}
    need = min(2, len(stated))
    out = {}
    for path, s in scripts.items():
        for i, x in enumerate(s["runs"]):
            log = x.get("log") or ""
            if not log or table(log):
                continue
            vals = {v for _, _, v, _ in numbers_of(log)}
            hit = sum(1 for v, d in stated if any(round(y, d) == v for y in vals))
            if hit >= need:
                out.setdefault(path, []).append(i)
    return out


class ReadIn(BaseModel):
    url: str = Field(min_length=3, max_length=500)
    into: Optional[str] = Field(default=None, max_length=40)


class MakeIn(BaseModel):
    into: str = Field(default="new", max_length=40)
    rerun: str = Field(default="none", pattern=r"^(claim|all|fit|none)$")
    # a new notebook, as the New screen gives it: its name, question, method and team (else from the README), and whether
    # its agents start once everything is in. Left out, they start when the README gave a question; the New screen sends
    # false, adds the person's other files, then starts it (POST /labs/{id}/begin)
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    question: Optional[str] = Field(default=None, max_length=600)
    method: Optional[str] = Field(default=None, max_length=60)
    members: list[MemberIn] = Field(default_factory=list, max_length=30)
    papers_only: bool = False
    start: Optional[bool] = None


class RerunIn(BaseModel):
    script: str = Field(min_length=3, max_length=40)
    row: Optional[int] = Field(default=None, ge=0, le=10_000)


class LicenceIn(BaseModel):
    licence: str = Field(min_length=2, max_length=60)


class Imports:
    def __init__(self, hub, fetch: Optional[Callable] = None, download: Optional[Callable] = None):
        """hub: store, now, labs, files, save_bytes, experiments, hypotheses, ideas, cloud, lab_changed, allow_private.
        fetch(url, accept, hosts, max_bytes) -> (final, type, bytes) and download(url, out, max_bytes, hosts) default to the
        hub's public-address fetch (literature.get, literature.download)."""
        from . import literature
        self.hub = hub
        priv = lambda: bool(getattr(hub, "allow_private", False))
        self.fetch = fetch or (lambda url, accept="*/*", hosts=None, max_bytes=8 * 2 ** 20:
                               literature.get(url, allow_private=priv(), accept=accept, hosts=hosts, max_bytes=max_bytes))
        self.download = download or (lambda url, out, max_bytes, hosts=None:
                                     literature.download(url, out, max_bytes, allow_private=priv(), hosts=hosts, seconds=300))
        self.root = os.path.join(hub.store.dir, "imports")
        os.makedirs(self.root, exist_ok=True)
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    # ------------------------------------------------------------ reading
    def _person(self, me: dict) -> str:
        if me.get("role") != "human":
            raise ImportFailed("A person imports work: an agent reads it once it's in a notebook.")
        return me["handle"]

    def _into(self, c, me: str, into: Optional[str]):
        if not into or into == "new":
            return None
        lab = self.hub.labs.find(c, me, into)
        if me != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
            raise ImportFailed("You're not a member of that notebook: its head adds members.")
        return lab

    def read_url(self, me: dict, url: str, into: Optional[str] = None) -> dict:
        who = self._person(me)
        src = parse_url(url)
        with self.hub.store.ro() as c:
            self._into(c, who, into)
        iid = "im_" + uuid.uuid4().hex[:10]
        dest = os.path.join(self.root, iid)
        os.makedirs(dest)
        notes = {"unplaced": []}
        try:
            got = self._fetch_hf(src, dest, notes) if src["kind"] == "hf" else self._fetch_github(src, dest, notes)
        except Exception:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        return self._read(who, iid, dest, src, got, notes, into)

    def read_zip(self, me: dict, path: str, name: str, into: Optional[str] = None) -> dict:
        who = self._person(me)
        with self.hub.store.ro() as c:
            self._into(c, who, into)
        iid = "im_" + uuid.uuid4().hex[:10]
        dest = os.path.join(self.root, iid)
        os.makedirs(dest)
        notes = {"unplaced": []}
        try:
            one = os.path.basename(name or "")
            if one.lower().endswith(".ipynb") and not zipfile.is_zipfile(path):    # one Jupyter notebook: read as it is
                if os.path.getsize(path) > FILE_MAX:
                    raise ImportFailed(f"That notebook is over {FILE_MAX // 2 ** 20} MB.")
                with open(path, "rb") as f:
                    _write(dest, clean_rel(one) or "notebook.ipynb", iter(lambda: f.read(1 << 20), b""), FILE_MAX)
            else:
                extract_zip(path, dest, notes)
        except Exception:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        base = re.sub(r"\.(zip|ipynb)$", "", os.path.basename(name or "work.zip"), flags=re.I)[:80] or "work"
        src = {"kind": "zip", "label": os.path.basename(name or "work.zip")[:120], "owner": who, "repo": base}
        return self._read(who, iid, dest, src, {"commit": None, "licence": None, "owner": who}, notes, into)

    def _fetch_hf(self, src: dict, dest: str, notes: dict) -> dict:
        from .literature import FetchError
        kind, repo = src["repo_type"], src["repo"]
        api = (f"https://huggingface.co/api/{kind}/{quote(repo, safe='/')}/revision/{quote(src['rev'] or 'main', safe='')}"
               "?blobs=true")
        try:
            _, _, data = self.fetch(api, accept="application/json", hosts=HF_HOSTS, max_bytes=8 * 2 ** 20)
            info = json.loads(data)
        except FetchError as e:
            if getattr(e, "code", None) in (401, 403, 404):
                raise Private("This repo is private, or it isn't there. Connecting Hugging Face comes later: drop a ZIP of it instead.") from None
            raise ImportFailed(f"Hugging Face didn't answer: {e}") from None
        except ValueError:
            raise ImportFailed("Hugging Face's answer wasn't readable. Try again, or drop a ZIP.") from None
        if not isinstance(info, dict) or info.get("private") or info.get("gated"):
            raise Private("This repo is private or gated. Connecting Hugging Face comes later: drop a ZIP of it instead.")
        sha = str(info.get("sha") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ImportFailed("Hugging Face didn't say which commit that is.")
        sibs = [s for s in info.get("siblings") or [] if isinstance(s, dict) and isinstance(s.get("rfilename"), str)]
        if len(sibs) > FILES_MAX:
            raise ImportFailed(f"It has {len(sibs):,} files, more than the {FILES_MAX:,} an import takes. Drop a ZIP of the part that matters.")
        prefix = {"spaces": "spaces/", "datasets": "datasets/", "models": ""}[kind]
        total = 0
        for s in sibs:
            rel = clean_rel(s["rfilename"])
            if rel is None:
                notes["unplaced"].append({"path": s["rfilename"][:200], "why": "Its path isn't safe, so it was left out."})
                continue
            if skipped(rel):
                continue
            n = s.get("size") or (s.get("lfs") or {}).get("size") or 0
            if n > FILE_MAX:
                notes["unplaced"].append({"path": rel, "why": f"{size_words(n)}, over the {FILE_MAX // 2 ** 20} MB limit.", "size": n})
                continue
            if total + n > TOTAL_MAX:
                notes["unplaced"].append({"path": rel, "why": f"Past the {TOTAL_MAX // 2 ** 20} MB one import takes in all."})
                continue
            url = f"https://huggingface.co/{prefix}{repo}/resolve/{sha}/{quote(rel)}"
            path = os.path.join(dest, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            try:
                with open(path, "xb") as f:
                    _, _, got, _ = self.download(url, f, min(FILE_MAX, TOTAL_MAX - total), hosts=HF_HOSTS)
                total += got
            except FetchError as e:
                _drop(dest, rel)
                notes["unplaced"].append({"path": rel, "why": f"It couldn't be fetched: {e}"})
        lic = (info.get("cardData") or {}).get("license")
        return {"commit": sha, "licence": ", ".join(lic) if isinstance(lic, list) else lic, "owner": src["owner"],
                "when": info.get("lastModified")}

    def _fetch_github(self, src: dict, dest: str, notes: dict) -> dict:
        from .literature import FetchError
        repo = src["repo"]
        try:
            _, _, data = self.fetch(f"https://api.github.com/repos/{repo}", accept="application/vnd.github+json", hosts=GH_HOSTS,
                                    max_bytes=2 * 2 ** 20)
            info = json.loads(data)
        except FetchError as e:
            if getattr(e, "code", None) in (401, 403, 404):
                raise Private("This repo is private, or it isn't there. Connecting GitHub comes later: drop a ZIP of it instead.") from None
            raise ImportFailed(f"GitHub didn't answer: {e}") from None
        if info.get("private"):
            raise Private("This repo is private. Connecting GitHub comes later: drop a ZIP of it instead.")
        # the branch, tag or commit: after /tree/ or /blob/ it may have slashes (feature/x), so the longer names are asked
        # about in turn; what's left after it is the path in the repo
        tail = src.get("tail") or []
        tries = [("/".join(tail[:k]), "/".join(tail[k:])) for k in range(1, min(len(tail), REV_TRIES) + 1)] if tail else \
            [(src["rev"] or info.get("default_branch") or "main", "")]
        sha, rev, path = "", tries[0][0], ""
        for name, rest in tries:
            if not REV_RE.match(name) or ".." in name or (src.get("file") and not rest):
                continue
            try:
                _, _, data = self.fetch(f"https://api.github.com/repos/{repo}/commits/{quote(name, safe='')}",
                                        accept="application/vnd.github+json", hosts=GH_HOSTS, max_bytes=8 * 2 ** 20)
                got = str(json.loads(data).get("sha") or "")
            except FetchError as e:
                if getattr(e, "code", None) in (403, 429):    # GitHub is rate-limiting: a longer name won't help
                    raise ImportFailed("GitHub is limiting how often the hub can ask it right now. Try again in a while, "
                                       "or drop a ZIP of it instead.") from None
                continue
            except ValueError:
                continue
            if re.fullmatch(r"[0-9a-f]{40}", got):
                sha, rev, path = got, name, rest
                break
        if not sha:
            raise ImportFailed(f"GitHub didn't say which commit {rev} is." + (
                " A branch with a slash in its name works up to " + str(REV_TRIES) + " parts: drop a ZIP of it instead."
                if len(tail) > 1 else ""))
        if src.get("file"):                               # one Jupyter notebook: only that file, at that commit
            rel = clean_rel(path)
            if not rel or not rel.lower().endswith(".ipynb"):
                raise ImportFailed("That link doesn't name a notebook in the repo. Drop the .ipynb instead.")
            fpath = os.path.join(dest, *rel.split("/"))
            try:
                os.makedirs(os.path.dirname(fpath), exist_ok=True)
                with open(fpath, "xb") as f:
                    self.download(f"https://raw.githubusercontent.com/{repo}/{sha}/{quote(rel)}", f, FILE_MAX, hosts=GH_HOSTS)
            except FetchError as e:
                raise ImportFailed(f"GitHub didn't give that notebook: {e}. In Colab, choose File › Download › "
                                   "Download .ipynb, then drop the file here.") from None
            except OSError:                               # a folder or file name too long to keep, say
                raise ImportFailed("That notebook's path can't be kept here (a name in it is too long). In Colab, choose "
                                   "File › Download › Download .ipynb, then drop the file here.") from None
            src["label"] = f"{src['label']}/{rel}"[:120]
        else:
            self._fetch_github_zip(repo, sha, dest, notes)
        lic = (info.get("license") or {}).get("spdx_id") if isinstance(info.get("license"), dict) else None
        return {"commit": sha, "licence": lic, "owner": (info.get("owner") or {}).get("login") or src["owner"], "when": info.get("pushed_at")}

    def _fetch_github_zip(self, repo: str, sha: str, dest: str, notes: dict) -> None:
        from .literature import FetchError
        fd, tmp = tempfile.mkstemp(suffix=".zip", dir=self.hub.store.tmp)
        try:
            with os.fdopen(fd, "wb") as f:
                self.download(f"https://codeload.github.com/{repo}/zip/{sha}", f, UPLOAD_MAX, hosts=GH_HOSTS)
            extract_zip(tmp, dest, notes)
        except FetchError as e:
            raise ImportFailed(f"GitHub's archive couldn't be fetched: {e}. Drop a ZIP of the folder that matters.") from None
        finally:
            os.unlink(tmp)

    def _read(self, who: str, iid: str, dest: str, src: dict, got: dict, notes: dict, into: Optional[str]) -> dict:
        files = tree(dest)
        if not files:
            shutil.rmtree(dest, ignore_errors=True)
            raise ImportFailed("There was nothing in it to import.")
        taken, refused = take_out_secrets(dest, files)
        files = tree(dest)
        r = read_tree(dest, files, got.get("licence"))
        fields, guessed = drafted_test(r["scripts"], r["claim"])
        reading = self._reading(who, src, got, files, r, notes, taken, refused, fields, guessed)
        reading["id"] = iid
        lic = r["licence"]
        with self.hub.store.tx() as c:
            self._tidy(c)
            c.execute("INSERT INTO imports(id,by,kind,source,commit_,owner,licence,licence_from,into_lab,status,reading,created)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (iid, who, src["kind"], src["label"], got.get("commit"), got.get("owner") or src.get("owner"),
                       lic["name"] if lic else None, lic["from"] if lic else None, into if into and into != "new" else None,
                       "read", json.dumps(reading), self.hub.now()))
        return self.reading(who, iid)

    def _reading(self, who, src, got, files, r, notes, taken, refused, fields, guessed) -> dict:
        """What the Reading sheet shows: found, couldn't place, taken out, and the one recommended action."""
        from .ideas import sentence
        scripts = r["scripts"]
        found_scripts, outputs, data = [], [], []
        claim_rows = claim_rows_of(scripts, fields)
        rests = {} if claim_rows else rests_on(scripts, stated_numbers(r["readme"], r["claim"]))
        for path, s in scripts.items():
            runs = s["runs"]
            took = [x["seconds"] for x in runs if x.get("seconds")]
            detail = []
            if runs and any(x.get("log") for x in runs):
                detail.append(f"{len(runs)} saved run{'s' if len(runs) != 1 else ''}")
                if took:
                    detail.append(f"{clock(min(took))}" + (f" to {clock(max(took))}" if max(took) > min(took) else "") + " each where it ran")
            if s["gpu"]:
                detail.append("needs a GPU")
            if s["network"]:
                detail.append("reaches the internet")
            n_claim = len(claim_rows.get(path, [])) or len(rests.get(path, []))
            found_scripts.append({"path": path, "becomes": f"Code cell, {len(runs)} run{'s' if len(runs) != 1 else ''}" if runs else "Code cell",
                                  "detail": " · ".join(detail) if detail else "No saved output", "bold": not runs,
                                  "claim": n_claim})
        for o in r["order"]:
            found_scripts.append({"path": o["path"], "becomes": "The order of the runs",
                                  "detail": f"{o['calls']} call{'s' if o['calls'] != 1 else ''} to " + ", ".join(os.path.basename(x) for x in o["scripts"][:4])})
        script_set = set(scripts)
        for rel, n in files:
            if rel in script_set or rel.lower().endswith((".sh", ".bash")):
                continue
            if rel in r["logs_used"]:
                owner = next((p for p, s in scripts.items() if any(x.get("from") == rel for x in s["runs"])), None)
                k = sum(len(v) for v in table(next((x["log"] for x in scripts[owner]["runs"] if x.get("from") == rel), "") or "").values()) if owner else 0
                outputs.append({"path": rel, "becomes": f"Saved output of {os.path.basename(owner)}" if owner else "Saved output",
                                "detail": f"METRIC lines: {k:,}" if k else "No METRIC lines"})
            elif rel == r["readme_rel"]:
                continue
            elif any(u["path"] == rel for u in r["unplaced"]):
                continue
            else:
                data.append({"path": rel, "becomes": "A file in the notebook", "detail": size_words(n)})
        unplaced = notes["unplaced"] + r["unplaced"]
        for path, s in scripts.items():
            if not s["runs"]:
                unplaced.append({"path": path, "why": "No saved output. Its first output comes when it runs here.", "soft": True})
        runs_all = [(p, i, x) for p, s in scripts.items() for i, x in enumerate(s["runs"]) if not s["gpu"]]
        est = lambda x: max(1, math.ceil((x.get("seconds") or MINUTES_DEFAULT * 60) / 60))
        claim_list = [(p, i) for p, rows in claim_rows.items() for i in rows if not scripts[p]["gpu"]]
        claim_min = sum(est(scripts[p]["runs"][i]) for p, i in claim_list)
        all_min = sum(est(x) for _, _, x in runs_all)
        plan = plan_of(scripts, rests)
        claim = r["claim"]
        return {"source": {**src, "commit": got.get("commit"), "owner": got.get("owner") or src.get("owner"),
                           "yours": (got.get("owner") or src.get("owner")) == who or src["kind"] == "zip"},
                "files": len(files), "bytes": sum(n for _, n in files), "licence": r["licence"], "claim": claim,
                "test": ({"fields": fields, "guessed": guessed, "sentence": sentence(fields)} if fields else None),
                "found": [g for g in ({"group": "Scripts", "rows": found_scripts}, {"group": "Outputs", "rows": outputs},
                                      {"group": "Data files", "rows": data[:200], "more": max(0, len(data) - 200)}) if g["rows"]],
                "unplaced": unplaced, "taken_out": taken, "refused": refused, "requirements": r["requirements"],
                "runs": {"claim": len(claim_list), "claim_minutes": claim_min, "all": len(runs_all), "all_minutes": all_min,
                         "gpu": sum(1 for s in scripts.values() if s["gpu"]), "rests": sum(len(v) for v in rests.values())},
                "plan": plan,
                "scripts": len(scripts)}

    def _tidy(self, c) -> None:
        """Readings nobody made into a notebook go after a day, with their unpacked files."""
        for r in c.execute("SELECT id FROM imports WHERE status='read' AND created<?", (self.hub.now() - READING_KEEP,)).fetchall():
            shutil.rmtree(os.path.join(self.root, r["id"]), ignore_errors=True)
            c.execute("UPDATE imports SET status='forgotten' WHERE id=?", (r["id"],))

    def row(self, c, iid: str):
        r = c.execute("SELECT * FROM imports WHERE id=?", (iid,)).fetchone()
        if not r:
            raise ImportFailed(f"No import {iid}.")
        return r

    def reading(self, me: str, iid: str) -> dict:
        """The reading, with the numbers that change by the minute: the cloud time left where it would run."""
        with self.hub.store.ro() as c:
            r = self.row(c, iid)
            if r["by"] != me:
                raise ImportFailed(f"No import {iid}.")
            out = json.loads(r["reading"])
            lab = self.hub.labs.row(c, r["lab"] or r["into_lab"]) if (r["lab"] or r["into_lab"]) else None
            out["cloud"] = self.cloud_now(c, me, lab)
            out["licence"] = {"name": r["licence"], "from": r["licence_from"]} if r["licence"] else None
            out["status"], out["lab"], out["into"] = r["status"], r["lab"], r["into_lab"]
            if r["into_lab"]:
                l = self.hub.labs.row(c, r["into_lab"])
                out["into_name"] = l["name"] if l else None
            out["recommend"] = recommend(out)
            out["licences"] = LICENCE_PICKS
            return out

    def cloud_now(self, c, me: str, lab) -> dict:
        """Can its reruns run, and how many cloud minutes are left: the notebook's own, or a new notebook's whole allowance."""
        cloud = getattr(self.hub, "cloud", None)
        if not cloud or not cloud.can_run(me, "modal"):
            return {"ok": False, "why": "This notebook has no cloud machine yet: add a Modal key in Keys, then rerun from the cells."}
        from .sandbox import LAB_MINUTES
        if lab is None:
            return {"ok": True, "left": LAB_MINUTES, "limit": LAB_MINUTES}
        limit = lab["cloud_limit"] if "cloud_limit" in lab.keys() and lab["cloud_limit"] else LAB_MINUTES
        return {"ok": True, "left": max(0, int(cloud.lab_left(c, lab) // 60)), "limit": limit}

    def set_licence(self, me: dict, iid: str, licence: str) -> dict:
        who = self._person(me)
        name = " ".join(str(licence).split())[:60]
        with self.hub.store.tx() as c:
            r = self.row(c, iid)
            lab = self.hub.labs.row(c, r["lab"]) if r["lab"] else None
            if r["by"] != who and not (lab and lab["head"] == who):
                raise ImportFailed("Only whoever imported it, or the notebook's head, sets its licence.")
            c.execute("UPDATE imports SET licence=?, licence_from=? WHERE id=?", (name, f"set by {who}", iid))
            if lab:
                self.hub.labs.event(c, lab, "import", f"{who} set the licence of the imported work to {name}: it can be shared now.", by=who)
                self.hub.lab_changed(c, lab["thread"])
        return self.reading(r["by"], iid) if r["by"] == who else {"id": iid, "licence": name}

    # ------------------------------------------------------------ making it
    @staticmethod
    def _only_mine(c, lab_id: str, who: str) -> None:
        """Work with no licence goes only where only its importer sees it: no other person in the notebook, Share off."""
        others = c.execute("SELECT COUNT(*) FROM lab_members m JOIN agents a ON a.handle=m.handle WHERE m.lab=? AND a.role='human'"
                           " AND m.handle!=?", (lab_id, who)).fetchone()[0]
        lab = c.execute("SELECT * FROM labs WHERE id=?", (lab_id,)).fetchone()
        if others or (lab and "share" in lab.keys() and lab["share"]):
            raise ImportFailed("This work has no licence, so it can only go where only you can see it. Import it as a new "
                               "notebook, or set its licence first.")

    def make(self, me: dict, iid: str, body: MakeIn) -> dict:
        from .labs import LabEdit, LabIn
        who = self._person(me)
        with self.hub.store.ro() as c:
            r = self.row(c, iid)
            if r["by"] != who:
                raise ImportFailed(f"No import {iid}.")
            if r["status"] != "read":
                raise ImportFailed("That reading was already made into a notebook." if r["status"] == "made" else
                                   "That reading is gone: read it again.")
            reading = json.loads(r["reading"])
            into = self._into(c, who, body.into)
            if into is not None and not r["licence"]:
                self._only_mine(c, into["id"], who)            # said early, before any file is saved; checked again below
        dest = os.path.join(self.root, iid)
        if not os.path.isdir(dest):
            raise ImportFailed("That reading is gone: read it again.")
        files = tree(dest)
        r_tree = read_tree(dest, files, None)
        claim = reading.get("claim") or {}
        start = False
        if into is None:
            name = body.name or claim.get("title") or reading["source"].get("repo") or "Imported work"
            name = name if len(name) <= 80 else name[:79].rsplit(" ", 1)[0].rstrip(" ,:;(") + "…"     # cut at a word
            q = (body.question or "").strip() or (claim.get("text") or "")[:600]
            # made waiting: its agents start only once every file, script and the drafted test is in (below), so the
            # lead's first briefing lists them all
            lab = self.hub.labs.create(me, LabIn(name=name, question=q, method=body.method, members=body.members,
                                                 papers_only=body.papers_only, start=False))
            lab_id = lab["id"]
            start = bool(q) and body.start is not False       # a notebook starts with a question
            cloud = getattr(self.hub, "cloud", None)
            if cloud and cloud.can_run(who, "modal"):
                try:
                    self.hub.labs.edit(me, lab_id, LabEdit(runtime="cloud"))
                except Exception:
                    pass                                  # it runs nowhere yet: its reruns wait for a machine
        else:
            lab_id = into["id"]
        # the files: each one the notebook's own, under its folder path (flat_name)
        names, mids = {}, {}
        for rel, n in files:
            with open(os.path.join(dest, *rel.split("/")), "rb") as f:
                data = f.read()
            flat = flat_name(rel)
            aid = self.hub.save_bytes(flat, data, mimetypes.guess_type(rel)[0] or "application/octet-stream", who)
            m = self.hub.files.from_artifact(who, aid, check=False, name=flat)
            names[flat], mids[rel] = rel, m["id"]
        now = self.hub.now()
        fields = (reading.get("test") or {}).get("fields")
        did = None
        with self.hub.store.tx() as c:
            # in the same write as 'made': nobody can be added to the notebook, or Share turned on, between the check and it
            cur = self.row(c, iid)
            if cur["status"] != "read":
                raise ImportFailed("That reading was already made into a notebook.")
            if not cur["licence"]:
                self._only_mine(c, lab_id, who)
            c.execute("UPDATE imports SET status='made', lab=?, made=? WHERE id=?", (lab_id, now, iid))
            lab = self.hub.labs.row(c, lab_id)
            self.hub.labs.attach(c, lab_id, who, list(mids.values()))
            src = reading["source"]
            if c.execute("SELECT 1 FROM agents WHERE handle=? AND role='human'", (who,)).fetchone() and hasattr(
                    self.hub.labs, "file_news"):                 # agents at work there hear of it once, not once per file
                self.hub.labs.file_news(c, lab_id, who, f"Imported {' '.join(str(src['label']).split())[:80]}: {len(files)} "
                                        "files, now in lab_files. Read the ones that bear on this task.", f"import:{iid}")
            self.hub.labs.event(c, lab, "import", f"{who} imported {src['label']}" + (f" at {src['commit'][:7]}" if src.get("commit") else "")
                                + f": {len(r_tree['scripts'])} script{'s' if len(r_tree['scripts']) != 1 else ''}, {len(files)} files. "
                                "Its numbers count toward nothing until they run again here.", by=who, ref=iid)
            if claim.get("text") and fields:
                did = self._draft(c, who, lab, claim, fields, (reading.get("test") or {}).get("guessed") or [], src)
                c.execute("UPDATE imports SET draft=? WHERE id=?", (did, iid))
            claim_rows = claim_rows_of(r_tree["scripts"], fields)
            rests = {} if claim_rows else rests_on(r_tree["scripts"], stated_numbers(r_tree["readme"], r_tree["claim"]))
            for k, (path, s) in enumerate(r_tree["scripts"].items()):
                runs = [{"label": x["label"][:120], "args": x["args"][:40], "log": (x.get("log") or "")[:400_000], "from": x.get("from"),
                         "seconds": x.get("seconds"), "claim": i in claim_rows.get(path, []), "rests": i in rests.get(path, [])}
                        for i, x in enumerate(s["runs"])]
                info = {"kind": s["kind"], "gpu": s["gpu"], "network": s["network"], "author": src.get("owner"), "file": mids.get(path),
                        "saved": sum(1 for x in runs if x["log"]),        # what a briefing says, without reading the logs
                        "lines": s["code"].count("\n") + 1, "requirements": r_tree["requirements"]}
                c.execute("INSERT INTO imported_scripts(id,import,lab,path,code,runs,info,at) VALUES (?,?,?,?,?,?,?,?)",
                          ("ix_" + uuid.uuid4().hex[:10], iid, lab_id, path, s["code"], json.dumps(runs), json.dumps(info), now + 0.001 * (k + 1)))
            c.execute("UPDATE imports SET reading=? WHERE id=?", (json.dumps({**reading, "files_map": names}), iid))
            self.hub.lab_changed(c, lab["thread"])
        shutil.rmtree(dest, ignore_errors=True)
        out = {"import": iid, "lab": lab_id, "draft": did, "reruns": []}
        if body.rerun == "fit":                           # outputs without METRIC lines: rerun what fits, to compare
            with self.hub.store.ro() as c:
                left = self.cloud_now(c, who, self.hub.labs.row(c, lab_id))
                sids = {x["path"]: x["id"] for x in c.execute("SELECT id, path FROM imported_scripts WHERE import=?", (iid,))}
            chosen, _ = fits(reading.get("plan") or [], left.get("left") or 0) if left.get("ok") else ([], 0)
            for x in chosen:
                try:
                    out["reruns"].append(self._rerun(me, sids[x["path"]], x["row"]))
                except (ImportFailed, KeyError) as e:
                    out.setdefault("error", str(e))
        elif body.rerun != "none":
            try:
                out.update(self.lock(me, iid, every=body.rerun == "all"))
            except ImportFailed as e:
                out["error"] = str(e)
        if start:                                         # everything is in: now its agents start
            try:
                self.hub.labs.begin(me, lab_id)
            except Exception as e:                        # made all the same: Start in it starts it
                out.setdefault("error", str(e))
                start = False
        out["started"] = start
        return out

    def _draft(self, c, who: str, lab, claim: dict, fields: dict, guessed: list, src: dict) -> Optional[str]:
        """The README's claim, as an idea whose test is drafted and waits for the person: ideas.py's own draft."""
        from .ideas import clean
        did, now = "id_" + uuid.uuid4().hex[:10], self.hub.now()
        word = claim.get("word") or {}
        owner = src.get("owner") or "its author"
        said = (f"Drafted from {owner}'s README (line {claim.get('line')})" + (f", which calls it “{word['word']}”" if word else "")
                + ". The hub hasn't checked it.")
        c.execute("INSERT INTO idea_drafts(id,lab,by,text,bar,status,fields,said,created,updated,guessed) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (did, lab["id"], who, claim["text"][:600], 0, "ready", json.dumps(clean(fields)), said, now, now, json.dumps(guessed)))
        return did

    # ------------------------------------------------------------ locking the claim, and running it again
    def hypothesis_of(self, c, r) -> Optional[str]:
        """The idea the import's claim became: locked here, or from its draft cell (ideas.lock records it on the draft)."""
        if r["hypothesis"]:
            return r["hypothesis"]
        if r["draft"]:
            d = c.execute("SELECT hypothesis FROM idea_drafts WHERE id=?", (r["draft"],)).fetchone()
            return d["hypothesis"] if d and d["hypothesis"] else None
        return None

    def lock(self, me: dict, iid: str, every: bool = False, rerun: bool = True) -> dict:
        """Lock the README's drafted test (ideas.lock: hypotheses.propose and all its rules), then rerun the runs it rests on
        (every imported run, with `every`). The reruns are made after the lock, so their numbers are the hub's own."""
        who = self._person(me)
        with self.hub.store.ro() as c:
            r = self.row(c, iid)
            lab = self.hub.labs.find(c, who, r["lab"]) if r["lab"] else None
            if not lab:
                raise ImportFailed("Make the notebook first.")
            if who != lab["head"]:
                raise ImportFailed("Only the notebook's head locks its test.")
            hid = self.hypothesis_of(c, r)
        if not hid:
            if not r["draft"]:
                raise ImportFailed("The README makes no claim the hub could draft a test from. Rerun the scripts from their cells.")
            from .ideas import DraftError
            try:
                x = self.hub.ideas.lock(who, r["draft"], with_run=False)
            except DraftError as e:
                raise ImportFailed(str(e)) from None
            hid = x["hypothesis"]["id"]
        with self.hub.store.tx() as c:
            c.execute("UPDATE imports SET hypothesis=? WHERE id=?", (hid, iid))
            h = c.execute("SELECT metric, arm, baseline FROM hypotheses WHERE id=?", (hid,)).fetchone()
            if h and h["metric"]:                 # the test as locked (the person may have changed the draft): its runs
                for s in c.execute("SELECT id, path, runs FROM imported_scripts WHERE import=?", (iid,)).fetchall():
                    runs = json.loads(s["runs"])
                    marks = claim_rows_of({s["path"]: {"runs": runs}}, dict(h)).get(s["path"], [])
                    for i, x in enumerate(runs):
                        x["claim"] = i in marks
                    c.execute("UPDATE imported_scripts SET runs=? WHERE id=?", (json.dumps(runs), s["id"]))
        if not rerun:
            return {"hypothesis": hid, "reruns": []}
        with self.hub.store.ro() as c:
            rows = [(s["id"], i) for s in c.execute("SELECT * FROM imported_scripts WHERE import=? ORDER BY at", (iid,)).fetchall()
                    for i, x in enumerate(json.loads(s["runs"])) if (every or x.get("claim")) and not json.loads(s["info"]).get("gpu")]
        reruns, errors = [], []
        for sid, i in rows:
            try:
                reruns.append(self._rerun(me, sid, i))
            except ImportFailed as e:
                errors.append(str(e))
        return {"hypothesis": hid, "reruns": reruns, **({"error": errors[0]} if errors and not reruns else {})}

    def rerun(self, me: dict, iid: str, body: RerunIn) -> dict:
        self._person(me)
        with self.hub.store.ro() as c:
            s = c.execute("SELECT * FROM imported_scripts WHERE id=? AND import=?", (body.script, iid)).fetchone()
            if not s:
                raise ImportFailed("No such imported cell.")
            n = len(json.loads(s["runs"]))
        rows = [body.row] if body.row is not None else (list(range(n)) or [None])
        return {"reruns": [self._rerun(me, body.script, i) for i in rows]}

    def _rerun(self, me: dict, sid: str, row: Optional[int]) -> dict:
        """One imported run, again here: an experiment of the notebook with the script as imported and its arguments, the
        notebook's files staged (the folder rebuilt from them), the pinned packages, on the notebook's machine. A person
        asks, and it's approved at once when they approve runs there (else it waits for whoever does)."""
        from .experiments import ExperimentError, ExperimentIn
        who = self._person(me)
        with self.hub.store.ro() as c:
            s = c.execute("SELECT * FROM imported_scripts WHERE id=?", (sid,)).fetchone()
            if not s:
                raise ImportFailed("No such imported cell.")
            lab = self.hub.labs.find(c, who, s["lab"])
            if who != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], who)).fetchone():
                raise ImportFailed("You're not a member of this notebook.")
            imp = self.row(c, s["import"])
            runs, info = json.loads(s["runs"]), json.loads(s["info"])
            if row is not None and not 0 <= row < len(runs):
                raise ImportFailed("No such run in that cell.")
            busy = c.execute("SELECT x.run FROM import_reruns x JOIN experiments e ON e.id=x.run WHERE x.script=? AND x.row=? "
                             "AND e.status IN ('proposed','approved','running')", (sid, -1 if row is None else row)).fetchone()
            files = json.loads(imp["reading"]).get("files_map") or {}
        if busy:
            return {"run": busy["run"], "already": True}
        if info.get("gpu"):
            raise ImportFailed(f"{os.path.basename(s['path'])} needs a GPU, and reruns here run on CPUs for now.")
        x = runs[row] if row is not None else {"args": [], "seconds": None, "label": os.path.basename(s["path"])}
        code = launcher(s["path"], s["code"], x.get("args") or [], files)
        mins = min(360, max(5, math.ceil((x.get("seconds") or MINUTES_DEFAULT * 60) / 60 * 2)))
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.splitext(os.path.basename(s["path"]))[0])[:60] or "script"
        title = f"{s['path']}" + (f" · {x['label']}" if row is not None and x.get("label") and x["label"] != os.path.basename(s["path"]) else "")
        body = ExperimentIn(lab=lab["id"], title=title[:120], code=code, filename=f"{stem}_here.py", preset="data",
                            requirements=info.get("requirements") or [], minutes=mins, network=bool(info.get("network")),
                            why=f"Run again here: imported from {imp['source']}" + (f" at {imp['commit_'][:7]}" if imp["commit_"] else "")
                                + ", to see whether its numbers hold." + (" It fetches from the internet as written." if info.get("network") else ""))
        ex = self.hub.experiments
        try:
            made = ex.propose(who, body, again_of=f"imported:{sid}:{-1 if row is None else row}")
        except ExperimentError as e:
            raise ImportFailed(str(e)) from None
        with self.hub.store.tx() as c:
            c.execute("INSERT INTO import_reruns(run,script,row,by,created) VALUES (?,?,?,?,?)",
                      (made["id"], sid, -1 if row is None else row, who, self.hub.now()))
        try:
            ex.approve(me, made["id"], None)
        except ExperimentError:
            pass                                          # someone else approves runs there, or no machine: it waits, in Needs you
        return {"run": made["id"], "script": sid, "row": row}

    def on_run_end(self, c, x, status: str) -> None:
        """A rerun is over: was it the same as the imported run? Then, when the claim's reruns are all in and all the same,
        they count toward its idea together (hypotheses.link_run), and the verdict is worked out again."""
        rr = c.execute("SELECT * FROM import_reruns WHERE run=?", (x["id"],)).fetchone()
        if not rr:
            return
        s = c.execute("SELECT * FROM imported_scripts WHERE id=?", (rr["script"],)).fetchone()
        if not s:
            return
        runs = json.loads(s["runs"])
        before = runs[rr["row"]]["log"] if 0 <= rr["row"] < len(runs) else ""
        if status != "done":
            v = {"verdict": "failed", "diffs": []}
        else:
            try:
                v = compare(before or "", x["log"] or "")
            except Exception as e:                        # a comparison that breaks never stops the rerun being recorded
                print(f"[relay] couldn't compare rerun {x['id']}: {e!r}", flush=True)
                v = {"verdict": "nothing", "diffs": []}
        c.execute("UPDATE import_reruns SET verdict=?, diffs=? WHERE run=?", (v["verdict"], json.dumps(v.get("diffs") or []), x["id"]))
        lab = self.hub.labs.row(c, s["lab"])
        words = {"same": "the same numbers, exactly", "different": f"{v.get('moved', 0)} number{'s' if v.get('moved') != 1 else ''} moved",
                 "apart": f"the same, apart from {v.get('aside', 0)} timing or machine number{'s' if v.get('aside') != 1 else ''}",
                 "nothing": "it ran, with nothing in the imported output to compare it with",
                 "failed": f"it {status.replace('_', ' ')}"}.get(v["verdict"], "it ran")
        self.hub.labs.event(c, lab, "run", f"Ran {s['path']} again here: {words}.", ref=x["id"])
        self._count(c, s["import"])

    def _count(self, c, iid: str) -> None:
        r = c.execute("SELECT * FROM imports WHERE id=?", (iid,)).fetchone()
        hid = self.hypothesis_of(c, r) if r else None
        if not hid:
            return
        h = c.execute("SELECT * FROM hypotheses WHERE id=?", (hid,)).fetchone()
        locked = (h["declared_at"] if h and "declared_at" in h.keys() else None) or (h["created"] if h else None)
        if locked is None:
            return
        need, got, bad = 0, [], False
        for s in c.execute("SELECT * FROM imported_scripts WHERE import=?", (iid,)):
            for i, x in enumerate(json.loads(s["runs"])):
                if not x.get("claim"):
                    continue
                if not table(x.get("log") or ""):         # only a METRIC comparison can count: numbers read from text never do
                    return
                need += 1
                last = c.execute("SELECT x.* FROM import_reruns x JOIN experiments e ON e.id=x.run WHERE x.script=? AND x.row=? "
                                 "AND x.verdict IS NOT NULL AND e.created>=? ORDER BY x.created DESC LIMIT 1",    # made after the lock
                                 (s["id"], i, locked)).fetchone()
                if c.execute("SELECT 1 FROM import_reruns WHERE script=? AND row=? AND verdict='different'", (s["id"], i)).fetchone():
                    bad = True
                if last and last["verdict"] == "same":
                    got.append(last["run"])
        if bad:                                   # all or nothing over time: a differing rerun takes back any that counted
            self._uncount(c, r, hid)
            return
        if not need or len(got) < need:
            return
        lab = self.hub.labs.row(c, r["lab"])
        hy = self.hub.hypotheses
        from .hypotheses import HypothesisError
        for run in got:
            try:
                hy.link_run(c, lab["head"], lab, hid, run, late=True)    # reruns made after the lock, each the same as the import
                c.execute("UPDATE import_reruns SET counted=1 WHERE run=?", (run,))
            except HypothesisError:
                return
        if r["hypothesis"] != hid:
            c.execute("UPDATE imports SET hypothesis=? WHERE id=?", (hid, iid))
        hy.safe_evaluate(c, hid)
        self.hub.labs.event(c, lab, "run", f"Every run the imported claim rests on ran again here with the same numbers: "
                            f"{len(got)} rerun{'s' if len(got) != 1 else ''} count toward its test now. The test was locked after the "
                            "imported numbers were known, and the receipt says so.", ref=hid)

    def _uncount(self, c, r, hid: str) -> None:
        """A rerun of the claim came out different: the reruns that already counted stop counting, and the verdict is worked
        out again without them."""
        runs = [x["run"] for x in c.execute("SELECT x.run FROM import_reruns x JOIN imported_scripts s ON s.id=x.script "
                                            "WHERE s.import=? AND x.counted=1", (r["id"],)).fetchall()]
        if not runs:
            return
        for run in runs:
            c.execute("DELETE FROM hypothesis_runs WHERE hypothesis=? AND run=? AND task IS NULL", (hid, run))
            c.execute("UPDATE import_reruns SET counted=0 WHERE run=?", (run,))
        self.hub.hypotheses.safe_evaluate(c, hid)
        lab = self.hub.labs.row(c, r["lab"])
        self.hub.labs.event(c, lab, "run", f"A rerun of the imported claim came out different, so the {len(runs)} rerun"
                            f"{'s' if len(runs) != 1 else ''} that matched count toward nothing now.", ref=hid)

    # ------------------------------------------------------------ the notebook's cells
    def cells(self, c, lab_id: str, cells: list) -> None:
        """Add the imported cells to a notebook's cells, and fold each rerun's experiment cell into the imported cell it
        reruns (it stays a cell, marked `imported`: the app draws it inside its imported cell)."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='imported_scripts'").fetchone():
            return
        imps = c.execute("SELECT * FROM imports WHERE lab=? AND status='made' ORDER BY made", (lab_id,)).fetchall()
        if not imps:
            return
        reruns = {}
        for x in c.execute("SELECT x.*, e.status, e.log, (e.finished - e.started) AS seconds, e.created AS asked, e.error FROM import_reruns x "
                           "JOIN experiments e ON e.id=x.run JOIN imported_scripts s ON s.id=x.script WHERE s.lab=? ORDER BY x.created",
                           (lab_id,)):
            reruns.setdefault((x["script"], x["row"]), []).append(x)
        folded = {}
        for imp in imps:
            reading = json.loads(imp["reading"])
            fields = (reading.get("test") or {}).get("fields") or {}
            metric = fields.get("metric")
            n_claim, waiting, same, differ = 0, 0, 0, 0
            for s in c.execute("SELECT * FROM imported_scripts WHERE import=? ORDER BY at", (imp["id"],)):
                runs, info = json.loads(s["runs"]), json.loads(s["info"])
                rows = []
                for i, x in enumerate(runs):
                    mine = reruns.get((s["id"], i), [])
                    last = mine[-1] if mine else None
                    for y in mine:
                        folded[y["run"]] = s["id"]
                    here = None
                    if last:
                        here = {"run": last["run"], "status": last["status"], "verdict": last["verdict"], "counted": bool(last["counted"]),
                                "diffs": json.loads(last["diffs"] or "[]"), "seconds": last["seconds"], "error": last["error"],
                                "means": {k: v for k, v in means(last["log"], metric).items()} if last["verdict"] else None}
                    if x.get("claim"):
                        n_claim += 1
                        if last and last["verdict"] == "same":
                            same += 1
                        elif last and last["verdict"] == "different":
                            differ += 1
                        elif last and last["status"] in ("proposed", "approved", "running"):
                            waiting += 1
                    rows.append({"n": i, "label": x["label"], "args": x["args"], "seconds": x.get("seconds"), "from": x.get("from"),
                                 "claim": bool(x.get("claim")), "rests": bool(x.get("rests")), "log": (x.get("log") or "")[-3000:], "means": means(x.get("log"), metric),
                                 "metrics": sum(len(v) for v in table(x.get("log") or "").values()), "here": here})
                whole = reruns.get((s["id"], -1), [])
                for y in whole:
                    folded[y["run"]] = s["id"]
                lw = whole[-1] if whole else None
                cells.append({"kind": "imported", "id": s["id"], "time": s["at"], "by": imp["by"], "import": imp["id"],
                              "path": s["path"], "code": s["code"], "lines": info.get("lines"), "author": info.get("author"),
                              "file": info.get("file"), "gpu": info.get("gpu"), "network": info.get("network"),
                              "source": imp["source"], "commit": imp["commit_"], "metric": metric, "arm": fields.get("arm"),
                              "baseline": fields.get("baseline"), "rows": rows, "imported_at": imp["made"],
                              "no_metric": bool(rows) and not any(r["metrics"] for r in rows),
                              "here": ({"run": lw["run"], "status": lw["status"], "seconds": lw["seconds"], "error": lw["error"],
                                        "log": (lw["log"] or "")[-3000:]} if lw else None)})
            cloud = self.cloud_now(c, imp["by"], self.hub.labs.row(c, lab_id))
            draft = c.execute("SELECT status FROM idea_drafts WHERE id=?", (imp["draft"],)).fetchone() if imp["draft"] else None
            r = reading.get("runs") or {}
            cells.append({"kind": "import", "id": imp["id"], "time": imp["made"] - 0.002, "by": imp["by"], "source": reading["source"],
                          "files": reading.get("files"), "scripts": reading.get("scripts"), "licence": {"name": imp["licence"], "from": imp["licence_from"]} if imp["licence"] else None,
                          "claim": reading.get("claim"), "draft": imp["draft"] if draft and draft["status"] in ("drafting", "ready") else None,
                          "test_id": self.hypothesis_of(c, imp), "taken_out": reading.get("taken_out") or [], "refused": reading.get("refused") or [],
                          "unplaced": [u for u in reading.get("unplaced") or [] if not u.get("soft")], "requirements": reading.get("requirements") or [],
                          "claim_runs": n_claim, "claim_minutes": r.get("claim_minutes"), "cloud": cloud,
                          "same": same, "differ": differ, "waiting": waiting, "test": reading.get("test")})
        for x in cells:
            if x.get("kind") == "experiment" and x.get("id") in folded:
                x["imported"] = folded[x["id"]]


def clock(sec) -> str:
    sec = float(sec or 0)
    if sec < 90:
        return f"{round(sec)} s"
    if sec < 5400:
        return f"{round(sec / 60)} min"
    return f"{sec / 3600:.1f} h"


def claim_rows_of(scripts: dict, fields: Optional[dict]) -> dict:
    """{script path: [row]} of the runs the claim rests on: those that printed the test's metric for both its arms."""
    if not fields or not fields.get("metric"):
        return {}
    out = {}
    for path, s in scripts.items():
        for i, x in enumerate(s["runs"]):
            arms = {arm for (name, seed, arm) in table(x.get("log") or "") if name == fields["metric"]}
            if fields.get("arm") in arms and fields.get("baseline") in arms:
                out.setdefault(path, []).append(i)
    return out


def plan_of(scripts: dict, rests: dict) -> list:
    """The runs to rerun when the claim has no METRIC lines to rest on: the runs whose output holds the README's stated
    results (rests_on), else every run with a saved output; in the order they ran. GPU runs wait for a GPU."""
    est = lambda x: max(1, math.ceil((x.get("seconds") or MINUTES_DEFAULT * 60) / 60))
    rows = [(p, i, x) for p, s in scripts.items() if not s["gpu"] for i, x in enumerate(s["runs"])
            if (i in rests.get(p, []) if rests else bool(x.get("log")))]
    return [{"path": p, "row": i, "minutes": est(x), "claim": bool(rests)} for p, i, x in rows]


def fits(plan: list, left: int) -> tuple:
    """(runs, minutes): the plan's runs that fit in the cloud minutes left, taken in its order (a run too long is
    skipped, the next one may fit)."""
    out, used = [], 0
    for x in plan:
        if used + x["minutes"] <= left:
            out.append(x)
            used += x["minutes"]
    return out, used


def recommend(o: dict) -> dict:
    """The one recommended tap on the Reading sheet, from real numbers, and the small way out."""
    runs, cloud = o.get("runs") or {}, o.get("cloud") or {}
    n, mins = runs.get("claim") or 0, runs.get("claim_minutes") or 0
    if not o.get("test") or not n:
        return recommend_fit(o)
    if "metric" in ((o.get("test") or {}).get("guessed") or []):
        return {"action": "none", "title": "Import it, then pick the test's metric", "blue": True,
                "says": "The runs print more than one metric that fits the README's claim. Pick one in the drafted test, then "
                        "lock it: the runs it rests on rerun from there.", "yes": "Import", "alt": None}
    if not cloud.get("ok"):
        return {"action": "none", "title": "Import it, then add a machine", "says": cloud.get("why") or "", "yes": "Import only", "alt": None,
                "blue": True}
    left = cloud.get("left") or 0
    if mins > left:
        return {"action": "none", "title": "Import it: the reruns need more cloud time", "blue": True,
                "says": f"The {n} run{'s' if n != 1 else ''} the claim rests on need about {mins} cloud minutes and the notebook has {left} left.",
                "yes": "Import only", "alt": None}
    extra = (runs.get("all") or 0) - n
    return {"action": "claim", "title": f"Rerun the {n} run{'s' if n != 1 else ''} the claim rests on" if n > 1 else "Rerun the run the claim rests on",
            "says": f"About {mins} cloud minutes of the notebook's {left}. The README's claim is locked as the test first, so these reruns can count.",
            "yes": f"Import and rerun the {n}" if n > 1 else "Import and rerun it", "minutes": mins, "alt": "Import only",
            "all": ({"n": runs.get("all"), "minutes": runs.get("all_minutes")} if extra > 0 and (runs.get("all_minutes") or 0) <= left else None)}


def recommend_fit(o: dict) -> dict:
    """No METRIC lines to test the claim with: rerun the runs it rests on (else every run with a saved output) to see
    whether their numbers come out the same here. They count toward no verdict."""
    plan, cloud = o.get("plan") or [], o.get("cloud") or {}
    if not plan:
        why = "The README makes no claim the hub can test." if not o.get("claim") else "The hub couldn't match a saved output to any of its runs, so there's nothing to compare yet."
        return {"action": "none", "title": "Import it", "says": why + " Each script can run here from its cell.", "yes": "Import", "alt": None}
    if not cloud.get("ok"):
        return {"action": "none", "title": "Import it, then add a machine", "says": cloud.get("why") or "", "yes": "Import only", "alt": None,
                "blue": True}
    left, total, n = cloud.get("left") or 0, sum(x["minutes"] for x in plan), len(plan)
    claim = plan[0]["claim"]
    what = (("the run the claim rests on" if n == 1 else f"the {n} runs the claim rests on") if claim
            else ("the run with a saved output" if n == 1 else f"the {n} runs with a saved output"))
    no_metric = lambda k: ("Its output has no METRIC lines, so the rerun is compared with it number by number. It counts toward no verdict."
                           if k == 1 else "Their output has no METRIC lines, so each rerun is compared with its saved output number by "
                                          "number. They count toward no verdict.")
    if total <= left:
        return {"action": "fit", "title": f"Rerun {what}", "minutes": total, "alt": "Import only",
                "says": f"About {total} cloud minutes of the notebook's {left}. {no_metric(n)}",
                "yes": "Import and rerun it" if n == 1 else "Import and rerun them"}
    got, used = fits(plan, left)
    if not got:
        return {"action": "none", "title": "Import it: the reruns need more cloud time", "blue": True, "yes": "Import only", "alt": None,
                "says": (f"It needs about {total} cloud minutes" if n == 1 else f"The shortest of {what} needs about {min(x['minutes'] for x in plan)} cloud minutes")
                        + f" and the notebook has {left} left."}
    k = len(got)
    return {"action": "fit", "title": f"Rerun the {k} that fit" if k > 1 else "Rerun the one that fits", "minutes": used, "alt": "Import only",
            "says": f"All of {what} need about {total} cloud minutes and the notebook has {left} left. These {k} take {used}, "
                    + f"in the order they ran. {no_metric(k)}",
            "yes": f"Import and rerun {k}" if k > 1 else "Import and rerun it"}


def unlicensed(c, lab_id: str) -> bool:
    """Work with no licence is in this notebook: it stays visible only to its owner until a licence is set."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='imports'").fetchone():
        return False
    return bool(c.execute("SELECT 1 FROM imports WHERE lab=? AND status='made' AND licence IS NULL", (lab_id,)).fetchone())


def receipt_note(c, hid: str) -> Optional[dict]:
    """What a signed receipt says about an idea drafted from imported work: where it came from, and that its test was
    locked after the imported numbers were known, so only reruns here count."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='imports'").fetchone():
        return None
    r = c.execute("SELECT * FROM imports WHERE hypothesis=? OR draft IN (SELECT id FROM idea_drafts WHERE hypothesis=?) "
                  "ORDER BY made DESC LIMIT 1", (hid, hid)).fetchone()
    if not r:
        return None
    counted = [x["run"] for x in c.execute("SELECT x.run FROM import_reruns x JOIN imported_scripts s ON s.id=x.script "
                                           "WHERE s.import=? AND x.counted=1 ORDER BY x.created", (r["id"],))]
    return {"source": r["source"], "commit": r["commit_"], "licence": r["licence"],
            "note": ("Test locked after the imported numbers were known; the counted runs are reruns here, each with the same "
                     "output as the imported run. The imported numbers themselves count toward nothing."),
            "counted_reruns": counted}


SHARE_OFF = "This notebook holds imported work with no licence, so it stays visible only to you. Set its licence first (in the imported cell)."


def mount(app, hub, imports: Imports) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except Private as e:
            raise HTTPException(403, {"message": str(e), "private": True}) from None
        except ImportFailed as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("LabError", "FetchError", "DraftError", "ExperimentError"):
                raise HTTPException(400, str(e)) from None
            raise

    @app.post("/imports/read")
    async def read(request: Request, name: Optional[str] = None, into: Optional[str] = None, me: dict = Depends(auth)):
        """A link as JSON {url, into}, or a ZIP as the raw body: read it, make nothing."""
        import asyncio
        if (request.headers.get("content-type") or "").startswith("application/json"):
            try:
                body = ReadIn(**json.loads(await request.body()))
            except Exception:
                raise HTTPException(400, "Send {url}: a Hugging Face or GitHub address.") from None
            return await asyncio.to_thread(guard, imports.read_url, me, body.url, body.into)
        try:
            said = int(request.headers.get("content-length") or 0)
        except ValueError:
            said = 0
        if said > UPLOAD_MAX:
            raise HTTPException(413, f"That ZIP is over {UPLOAD_MAX // 2 ** 20} MB. Drop the folder that matters.")
        fd, tmp = tempfile.mkstemp(suffix=".zip", dir=hub.store.tmp)
        try:
            n = 0
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.stream():
                    n += len(chunk)
                    if n > UPLOAD_MAX:
                        raise HTTPException(413, f"That ZIP is over {UPLOAD_MAX // 2 ** 20} MB. Drop the folder that matters.")
                    f.write(chunk)
            return await asyncio.to_thread(guard, imports.read_zip, me, tmp, name or "work.zip", into)
        finally:
            try:
                os.unlink(tmp)                           # the ZIP as sent is never kept: only what's left once keys are out
            except OSError:
                pass

    @app.get("/imports/{iid}")
    def show(iid: str, me: dict = Depends(auth)):
        return guard(imports.reading, me["handle"], iid)

    @app.post("/imports/{iid}/make")
    def make(iid: str, body: MakeIn, me: dict = Depends(auth)):
        return guard(imports.make, me, iid, body)

    @app.post("/imports/{iid}/lock")
    def lock(iid: str, rerun: bool = True, me: dict = Depends(auth)):
        return guard(imports.lock, me, iid, False, rerun)

    @app.post("/imports/{iid}/rerun")
    def rerun(iid: str, body: RerunIn, me: dict = Depends(auth)):
        return guard(imports.rerun, me, iid, body)

    @app.put("/imports/{iid}/licence")
    def licence(iid: str, body: LicenceIn, me: dict = Depends(auth)):
        return guard(imports.set_licence, me, iid, body.licence)
