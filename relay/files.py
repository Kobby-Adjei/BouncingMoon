"""Files: what a lab keeps. The documents people add, what agents write, the datasets they bring in, what runs produce.

A file's bytes are stored once, by their sha256: on this disk, or in R2 when it's set up (blobstore.py, the one place
that reads, writes and deletes them). The hub reads each file once, when
it arrives, so no agent has to:
  document  a PDF, a Word or PowerPoint file, text, a table, code: its text is pulled out, so agents read it
            (lab_files, read_file) and the lab's search finds it
  image     location and other metadata are stripped (the original with it is not kept) and a preview an agent can
            look at is made. JPEG and PNG lose only the metadata blocks: the pixels stay bit-for-bit the same.
  other     kept as it is: something to download, or to give to a run

Which lab a file belongs to is the lab's business (labs.py, `lab_files`); this module only keeps and reads files.
One file at a time, in a background thread, from a queue in the table, so a restart picks up where it left off.
The table is still called `media` and ids still start with m_: older labs' files are the same rows.
"""
from __future__ import annotations

import base64
import hashlib
from contextlib import contextmanager
import hmac
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from typing import Callable, Optional

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from . import blobstore, remote

LINK_SECONDS = 7 * 86400          # a signed link to a file's bytes works this long (a runner fetching a run's inputs)
PREVIEW_PX = 1568                 # the longest side of an image an agent looks at
ID_RE = re.compile(r"^m_[0-9a-f]{16}$")
IMAGE_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"GIF87a", "image/gif"),
               (b"GIF89a", "image/gif"))
# types a download may say out loud; anything else (HTML, SVG, ...) is served as a plain download
EXACT_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif", "image/heic", "image/heif"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS media(
  id TEXT PRIMARY KEY, kind TEXT, name TEXT, mime TEXT, size INTEGER, created_by TEXT NOT NULL,
  created REAL, updated REAL, status TEXT NOT NULL, stage TEXT, error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
  source_url TEXT, artifact TEXT, playable TEXT, poster TEXT, sheet TEXT, preview TEXT,
  digest TEXT NOT NULL DEFAULT '{}', revoked REAL);
CREATE INDEX IF NOT EXISTS media_queue ON media(status, created);
"""


class FileError(Exception):
    """Something the person or agent can act on, in plain words."""


class StoreDown(FileError, blobstore.StoreDown):
    """The file store (R2) didn't answer: try again later."""


def size_text(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} bytes"


def safe_name(name: str, default: str = "file") -> str:
    name = os.path.basename(str(name or "")).strip().replace("\x00", "")
    name = re.sub(r"[\r\n\t\"\\/<>:|?*]", "_", name)[:120]
    return name if name.strip(".") else default      # never "." or "..": as a file in a run, those are folders


def _run(cmd: list, timeout: float, cwd: Optional[str] = None) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {(p.stderr or p.stdout or '').strip()[-400:]}")
    return p


LOCAL_ONLY = ("-protocol_whitelist", "file,pipe")   # an upload (a playlist, say) never makes ffmpeg reach out


def _ff(timeout: float, *args) -> subprocess.CompletedProcess:
    """ffmpeg on files here; every call's input comes first (`-i`), so LOCAL_ONLY applies to it."""
    return _run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *LOCAL_ONLY, *args], timeout)


# ---------------------------------------------------------------- lossless metadata removal
# A photo's location, camera and time live in labelled blocks beside the pixels. Cutting those blocks
# out (instead of re-saving the picture) keeps every pixel exactly as it was. Only what a picture needs
# to look right is kept: in a JPEG the JFIF header, the colour profile, Adobe's colour flag, and the
# orientation (rewritten as a one-entry EXIF block, so a phone photo isn't shown sideways); in a PNG
# everything but its text, time and EXIF chunks.
def _orientation(exif: bytes) -> int:
    """The EXIF orientation (1-8) from an APP1 'Exif' payload, or 0."""
    try:
        t = exif[6:]
        le = t[:2] == b"II"
        if not le and t[:2] != b"MM":
            return 0
        u16 = lambda b: int.from_bytes(b, "little" if le else "big")
        ifd = int.from_bytes(t[4:8], "little" if le else "big")
        for i in range(u16(t[ifd:ifd + 2])):
            e = t[ifd + 2 + 12 * i: ifd + 14 + 12 * i]
            if u16(e[0:2]) == 0x0112:
                v = u16(e[8:10])
                return v if 1 <= v <= 8 else 0
    except (IndexError, ValueError):
        return 0
    return 0


def _exif_orientation_block(v: int) -> bytes:
    body = (b"Exif\0\0" + b"MM\0\x2a" + (8).to_bytes(4, "big") + (1).to_bytes(2, "big")
            + (0x0112).to_bytes(2, "big") + (3).to_bytes(2, "big") + (1).to_bytes(4, "big")
            + v.to_bytes(2, "big") + b"\0\0" + (0).to_bytes(4, "big"))
    return b"\xff\xe1" + (len(body) + 2).to_bytes(2, "big") + body


def strip_jpeg(data: bytes) -> Optional[bytes]:
    """The same JPEG without its metadata blocks, or None if it isn't a JPEG this can walk."""
    if data[:2] != b"\xff\xd8":
        return None
    out, i, turn = [b"\xff\xd8"], 2, 0
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:                      # fill byte
            i += 1
            continue
        if marker == 0xDA:                      # start of scan: the picture itself, copied untouched
            if turn > 1:                        # after the JFIF header, which must come first
                out.insert(2 if len(out) > 1 and out[1][:2] == b"\xff\xe0" else 1, _exif_orientation_block(turn))
            out.append(data[i:])
            return b"".join(out)
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            out.append(data[i:i + 2]); i += 2
            continue
        n = int.from_bytes(data[i + 2:i + 4], "big")
        if n < 2 or i + 2 + n > len(data):
            return None
        seg, payload = data[i:i + 2 + n], data[i + 4:i + 2 + n]
        if marker == 0xE1 and payload.startswith(b"Exif\0\0"):
            turn = turn or _orientation(payload)
        keep = (marker < 0xE0 and marker != 0xFE) \
            or (marker == 0xE0 and payload.startswith(b"JFIF\0")) \
            or (marker == 0xE2 and payload.startswith(b"ICC_PROFILE\0")) \
            or (marker == 0xEE and payload.startswith(b"Adobe"))
        if keep:
            out.append(seg)
        i += 2 + n
    return None


PNG_DROP = {b"tEXt", b"iTXt", b"zTXt", b"tIME", b"eXIf"}


def strip_png(data: bytes) -> Optional[bytes]:
    """The same PNG without its text, time and EXIF chunks, or None if it isn't a PNG this can walk."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    out, i = [data[:8]], 8
    while i + 12 <= len(data):
        n = int.from_bytes(data[i:i + 4], "big")
        kind = data[i + 4:i + 8]
        end = i + 12 + n
        if end > len(data):
            return None
        if kind not in PNG_DROP:
            out.append(data[i:end])
        i = end
        if kind == b"IEND":
            return b"".join(out)
    return None


# --------------------------------------------------------------------------- reading files
def sniff(path: str) -> dict:
    """What is this file? kind (image | file) and its type, from its first bytes."""
    with open(path, "rb") as f:
        head = f.read(64)
    for magic, mime in IMAGE_MAGIC:
        if head.startswith(magic):
            return {"kind": "image", "mime": mime}
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return {"kind": "image", "mime": "image/webp"}
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"heim", b"heis"):
        return {"kind": "image", "mime": "image/heic"}
    if head.startswith(b"%PDF"):
        return {"kind": "file", "mime": "application/pdf"}
    return {"kind": "file", "mime": "application/octet-stream"}


# A document is read once: its text is pulled out, so an agent reads it instead of getting a file name it can't open.
DOC_TEXT_MAX = 400_000           # characters of a document's text kept
DOC_PAGES_MAX = 300              # pages of a PDF read
TEXT_TYPES = {".txt": "text/plain", ".md": "text/markdown", ".markdown": "text/markdown", ".csv": "text/csv",
              ".tsv": "text/tab-separated-values", ".json": "application/json", ".yaml": "application/yaml",
              ".yml": "application/yaml", ".log": "text/plain", ".xml": "application/xml", ".html": "text/html",
              ".htm": "text/html", ".rtf": "application/rtf", ".tex": "text/plain", ".py": "text/plain",
              ".js": "text/plain", ".ts": "text/plain", ".sql": "text/plain", ".ini": "text/plain", ".toml": "text/plain"}
OFFICE = {".docx": ("word", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
          ".pptx": ("slides", "application/vnd.openxmlformats-officedocument.presentationml.presentation")}
VERSIONED = set(TEXT_TYPES) | set(OFFICE) | {".pdf"}     # added again under the same name: a new version, never a replacement
_XML_PART_MAX = 60 * 2**20      # an unpacked part bigger than this is a zip bomb, not a document


def _xml_text(xml: str, para: str, run: str) -> str:
    """The words in an Office XML part: one line per paragraph. Regex, not an XML parser: nothing
    in the file can make it expand entities or reach out anywhere."""
    xml = re.sub(r"<w:tab/>|<a:tab/>", "\t", xml)
    xml = re.sub(r"<w:br/>|<a:br/>", "\n", xml)
    out = []
    for p in re.split(rf"</{para}>", xml):
        words = "".join(re.findall(rf"<{run}(?:\s[^>]*)?>([^<]*)</{run}>", p))
        if words.strip():
            out.append(html.unescape(words))
    return "\n".join(out)


def read_document(src: str, name: str, work: str) -> Optional[dict]:
    """{doc, mime, text, pages?, poster?} for a PDF, a Word or PowerPoint file, or plain text; None otherwise."""
    import zipfile
    ext = os.path.splitext(name or "")[1].lower()
    with open(src, "rb") as f:
        head = f.read(8)
    if head.startswith(b"%PDF"):
        out = os.path.join(work, "doc.txt")
        try:
            _run(["pdftotext", "-q", "-enc", "UTF-8", "-l", str(DOC_PAGES_MAX), src, out], 120)
            text = open(out, encoding="utf-8", errors="replace").read()
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            text = ""
        pages = None
        try:
            m = re.search(r"^Pages:\s+(\d+)", _run(["pdfinfo", src], 30).stdout, re.M)
            pages = int(m.group(1)) if m else None
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            pass
        poster = os.path.join(work, "page1")
        try:
            _run(["pdftoppm", "-q", "-jpeg", "-f", "1", "-l", "1", "-scale-to", "800", "-singlefile", src, poster], 60)
            poster += ".jpg"
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            poster = None
        return {"doc": "pdf", "mime": "application/pdf", "text": text.replace("\f", "\n\n"), "pages": pages,
                "poster": poster if poster and os.path.exists(poster) else None}
    if head.startswith(b"PK\x03\x04") and ext in OFFICE:
        doc, mime = OFFICE[ext]
        try:
            with zipfile.ZipFile(src) as z:
                def part(n):
                    i = z.getinfo(n)
                    if i.file_size > _XML_PART_MAX:
                        raise ValueError("too big")
                    return z.read(n).decode("utf-8", "replace")
                if doc == "word":
                    text, pages = _xml_text(part("word/document.xml"), "w:p", "w:t"), None
                else:
                    slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                                    key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[1]).group(1)))
                    text = "\n\n".join(f"Slide {i}\n" + _xml_text(part(n), "a:p", "a:t") for i, n in enumerate(slides, 1))
                    pages = len(slides)
        except (zipfile.BadZipFile, KeyError, ValueError, OSError):
            return None
        return {"doc": doc, "mime": mime, "text": text, "pages": pages}
    with open(src, "rb") as f:
        raw = f.read(DOC_TEXT_MAX * 4 + 1)
    if b"\x00" in raw[:65536]:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:               # cut mid-character at the end is still text
        if e.start < len(raw) - 4:
            return None
        text = raw[:e.start].decode("utf-8")
    if ext not in TEXT_TYPES and not text.strip():
        return None
    return {"doc": "text", "mime": TEXT_TYPES.get(ext, "text/plain"), "text": text}


def excerpt(text: str, n: int = 300) -> str:
    """The start of a document on one line."""
    one = " ".join(text.split())
    return one if len(one) <= n else one[:n - 1].rstrip() + "…"


KEEP_FREE = float(os.environ.get("RELAY_KEEP_FREE", 0.15))     # new files stop when less than this share is free
SPOOL_FREE = float(os.environ.get("RELAY_SPOOL_FREE", 0.05))   # with R2: files only pass through this disk, down to this


def disk(path: str) -> tuple:
    """(free bytes, total bytes) of the disk `path` is on."""
    u = shutil.disk_usage(path)
    return u.free, u.total


def room(path: str, nbytes: int, keep: float = None) -> bool:
    free, total = disk(path)
    return free - max(nbytes, 0) >= (KEEP_FREE if keep is None else keep) * total


def _sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class Files:
    def __init__(self, store, secret: str, threads: bool = True, public_url: Optional[str] = None,
                 now: Callable[[], float] = time.time, log=print, idle_seconds: float = 300,
                 blobs: Optional[blobstore.BlobStore] = None):
        self.store, self.threads = store, threads
        self.coming, self._coming_mu = 0, threading.Lock()      # upload bytes promised, not yet on disk
        # where the bytes live (this disk, or R2 when it's set up): every read, write and delete of them goes through it
        self.blobs = blobs or blobstore.BlobStore.from_env(store, room=lambda n, keep=None: room(store.dir, n, keep),
                                                           spool_keep=SPOOL_FREE, log=log)
        self.key = hashlib.sha256(b"relay-media-links:" + secret.encode()).digest()
        self.old_keys: list = []
        self.now, self.log, self.idle = now, log, idle_seconds
        self.public_url = (public_url or os.environ.get("RELAY_PUBLIC_URL") or
                           ("https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"] if os.environ.get("RAILWAY_PUBLIC_DOMAIN") else "")
                           ).rstrip("/") or None
        self.may_use: Optional[Callable] = None      # (db, who, stored file id) -> may `who` make a lab file of those bytes?
        self.in_a_lab: Optional[Callable] = None     # (db, who, file id) -> is it in a lab `who` can see?
        self.scope_live: Optional[Callable] = None   # (scope) -> is the shared page that issued a link still shared? (share.py)
        self.lock = threading.Lock()
        self._cache_mu = threading.Lock()            # the small pointers' copies (local)
        self._writing = 0                            # bytes of pointer copies being written now (local)
        self.thread: Optional[threading.Thread] = None
        self.wake = threading.Event()
        self.tmp = os.path.join(store.tmp, "media")
        os.makedirs(self.tmp, exist_ok=True)
        with store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(media)")}
            if "origin_artifact" not in cols:
                c.execute("ALTER TABLE media ADD COLUMN origin_artifact TEXT")   # the stored file it was made from
            if "version" not in cols:          # a document added again under the same name in a lab: v2, v3…
                c.execute("ALTER TABLE media ADD COLUMN version INTEGER")
                c.execute("ALTER TABLE media ADD COLUMN prev TEXT")

    def also_accept(self, secret: str) -> None:
        """Keep honouring links signed with an older secret (they expire within days anyway)."""
        self.old_keys.append(hashlib.sha256(b"relay-media-links:" + secret.encode()).digest())

    # ------------------------------------------------------------ making files
    def _new(self, c, by: str, name: Optional[str], **cols) -> str:
        mid = "m_" + uuid.uuid4().hex[:16]
        now = self.now()
        c.execute("INSERT INTO media(id,name,created_by,created,updated,status,stage) VALUES (?,?,?,?,?,?,?)",
                  (mid, safe_name(name) if name else None, by, now, now, "queued", "queued"))
        for k, v in cols.items():
            c.execute(f"UPDATE media SET {k}=? WHERE id=?", (v, mid))
        return mid

    def from_artifact(self, by: str, artifact: str, check: bool = True, name: Optional[str] = None) -> dict:
        """A file from bytes already stored on the hub (an upload, a run's output). Always a file of its own (who added
        it, to which lab); the worker reuses what was already worked out for the same bytes."""
        with self.store.tx() as c:
            a = c.execute("SELECT * FROM artifacts WHERE id=?", (artifact,)).fetchone()
            if not a or (check and self.may_use and not self.may_use(c, by, artifact)):
                raise FileError(f"No file {artifact} on the hub.")
            mid = self._new(c, by, name or a["name"], artifact=artifact, size=a["size"], origin_artifact=artifact)
        self._ensure_thread()
        return self.get(mid)

    def from_text(self, by: str, name: str, text: str) -> dict:
        """A document an agent wrote (a name and its text) becomes a real file: people download it, agents read it."""
        name = safe_name(name, "note.txt")
        root, ext = os.path.splitext(name)
        if not ext:
            name += ".txt"
        elif ext.lower() == ".pdf":              # what was written is text (Markdown), so it's kept as what it is
            name = root + ".md"
        fd, tmp = tempfile.mkstemp(dir=self.tmp)
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
        aid, size = self._store(tmp, name, by, None, "upload", "application/octet-stream")
        with self.store.tx() as c:
            mid = self._new(c, by, name, artifact=aid, size=size, origin_artifact=aid)
        self._ensure_thread()
        return self.get(mid)

    def from_bytes(self, by: str, name: str, data: bytes, mime: str = "application/octet-stream") -> dict:
        """Bytes the hub made for someone (a report read aloud: report.py) become a real file, kept as a download. The hub
        knows what they are, so there is nothing to read first: ready at once."""
        fd, tmp = tempfile.mkstemp(dir=self.tmp)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        name = safe_name(name, "file")
        aid, size = self._store(tmp, name, by, None, "upload", mime)
        with self.store.tx() as c:
            mid = self._new(c, by, name, artifact=aid, size=size, origin_artifact=aid, status="ready", stage=None, kind="file",
                            mime=mime, digest=json.dumps({"note": "kept as a download"}))
        return self.get(mid)

    IMPORTED = "fetched"           # the kind of a stored file one import made its own (keep_import, share_import)

    def _import_row(self, aid: str, name: str, by: str, mime: str, size: int, meta: dict,
                    kind: Optional[str] = None, parent: Optional[str] = None) -> None:
        with self.store.tx() as c:
            c.execute("INSERT INTO artifacts(id,name,mime,size,created_by,created,meta,parent,kind) VALUES (?,?,?,?,?,?,?,?,?)",
                      (aid, safe_name(name), mime, size, by, self.now(), json.dumps(meta or {}), parent, kind or self.IMPORTED))

    def keep_import(self, path: str, name: str, by: str, mime: str, meta: Optional[dict] = None) -> tuple:
        """Bytes a fetch streamed to a file on this disk, moved in (never read into memory) as a stored file of this
        import's own: its own id, name, maker and record, whatever else holds the same bytes. So a lab that imports bytes
        someone else also has (an upload of theirs, another lab's import) never sees their name, maker or record.
        `meta`: what to keep with it (its sha256). (artifact id, size)."""
        aid = "imp_" + uuid.uuid4().hex
        size = os.path.getsize(path)
        self.keep_file(aid, path, (meta or {}).get("sha256"))
        self._import_row(aid, name, by, mime, size, meta or {})
        return aid, size

    def share_import(self, artifact: str, name: str, by: str, mime: str, meta: Optional[dict] = None,
                     kind: Optional[str] = None, parent: Optional[str] = None) -> Optional[str]:
        """Another import of bytes already on this disk (`artifact`'s), as a stored file of this import's own, like
        keep_import. The bytes aren't copied: the new file is a second name for them on disk (a hard link), so each
        import can be forgotten on its own and the bytes go only when the last does. None when they're gone.
        Also an upload of bytes someone else uploaded first (`kind`, `parent`: the upload's own)."""
        aid = "imp_" + uuid.uuid4().hex
        if not artifact or not self.blobs.alias(aid, artifact):   # on disk a hard link; in R2 one more name for the object
            return None
        self._import_row(aid, name, by, mime, self.blobs.size(aid) or 0, meta or {}, kind, parent)
        return aid

    def keep_pointer(self, name: str, by: str, mime: str, ptr: dict) -> tuple:
        """A file whose bytes stay at their source (remote.py): a stored file of this import's own, like keep_import,
        with its size and sha256, but no bytes on this disk. (artifact id, size)."""
        ptr = remote.make(ptr["repo"], ptr["commit"], ptr["path"], ptr["size"], ptr["sha256"])
        aid = "imp_" + uuid.uuid4().hex
        self._import_row(aid, name, by, mime, ptr["size"], {"sha256": ptr["sha256"], "from": remote.url_of(ptr), "remote": ptr},
                         kind=remote.KIND)
        return aid, ptr["size"]

    def keep_file(self, aid: str, path: str, sha: Optional[str] = None) -> None:
        """The bytes at `path` (a work file: gone afterwards) kept as `aid`'s, here or in R2 (blobstore.py)."""
        try:
            self.blobs.put_file(aid, path, sha)
        except blobstore.Mismatch as e:
            raise FileError(str(e)) from None
        except blobstore.StoreDown as e:
            raise StoreDown(str(e)) from None

    def _store(self, path: str, name: str, by: str, parent: Optional[str], kind: str, mime: str) -> tuple:
        h, size = hashlib.sha256(), 0
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
                size += len(chunk)
        aid = h.hexdigest()
        self.keep_file(aid, path, aid)
        with self.store.tx() as c:
            c.execute("INSERT OR IGNORE INTO artifacts(id,name,mime,size,created_by,created,meta,parent,kind)"
                      " VALUES (?,?,?,?,?,?,?,?,?)", (aid, safe_name(name), mime, size, by, self.now(), "{}", parent, kind))
        return aid, size

    # ------------------------------------------------------------ reading
    def row(self, mid: str):
        if not ID_RE.match(mid or ""):
            raise FileError(f"No file {mid}. File ids look like m_ followed by 16 letters and digits.")
        with self.store.ro() as c:
            r = c.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
        if not r:
            raise FileError(f"No file {mid}.")
        return r

    def get(self, mid: str) -> dict:
        r = self.row(mid)
        d = json.loads(r["digest"] or "{}")
        return {"id": r["id"], "kind": r["kind"], "name": r["name"], "size": r["size"], "status": r["status"],
                "stage": r["stage"], "error": r["error"], "from": r["created_by"], "created": r["created"],
                "revoked": bool(r["revoked"]), "digest": d, "version": r["version"] or 1, "prev": r["prev"],
                "has": {k: bool(r[k]) for k in ("poster", "preview")}}

    def brief(self, mid: str) -> dict:
        """A file in a few fields, for a list: what it is, how big, whether its text was read."""
        m = self.get(mid)
        d = m["digest"]
        out = {"id": mid, "kind": m["kind"] or "file", "name": m["name"], "status": m["status"], "size": m["size"],
               "width": d.get("width"), "height": d.get("height"), "doc": d.get("doc"), "pages": d.get("pages"),
               "words": d.get("words"), "read": bool(d.get("text")), "version": m["version"]}
        return {**out, "status": "removed"} if m["revoked"] else out

    def can_see(self, c, handle: str, mid: str) -> bool:
        """Whoever added it, and anyone in a lab it's in."""
        r = c.execute("SELECT created_by FROM media WHERE id=?", (mid,)).fetchone()
        if not r:
            return False
        return r["created_by"] == handle or bool(self.in_a_lab and self.in_a_lab(c, handle, mid))

    def check_access(self, handle: str, mid: str) -> dict:
        m = self.get(mid)
        with self.store.ro() as c:
            if not self.can_see(c, handle, mid):
                raise FileError(f"File {mid} isn't in a lab of yours.")
        if m["revoked"]:
            raise FileError(f"File {mid} was removed.")
        return m

    # ------------------------------------------------------------ signed links to a file's bytes (stateless)
    def link(self, mid: str, seconds: float = LINK_SECONDS, scope: Optional[str] = None, until: Optional[int] = None) -> str:
        """A signed link to a file's bytes. With `scope` (a shared page's: share.scope_of), the link works only while
        that page is still shared: turning the sharing off, or making a new link, stops it at once. `until`: the moment it
        stops, instead of `seconds` from now (a link that stays the same across reads)."""
        exp = int(until) if until is not None else int(self.now() + seconds)
        body = f"{mid}.{exp}" + (f".{scope}" if scope else "")
        mac = base64.urlsafe_b64encode(hmac.new(self.key, body.encode(), hashlib.sha256).digest()[:18]).decode()
        return (self.public_url or "") + f"/m/{mid[2:]}.{exp}.{mac}" + (f".{scope}" if scope else "")

    def open_link(self, token: str):
        """token -> the file's row, or LookupError / TimeoutError. Checked by signature: nothing is stored. A link a
        shared page issued also needs that page to be shared still."""
        parts = (token or "").split(".")
        if len(parts) not in (3, 4) or not re.fullmatch(r"[0-9a-f]{16}", parts[0]) or not parts[1].isdigit():
            raise LookupError("not found")
        scope = parts[3] if len(parts) == 4 else None
        if scope is not None and not re.fullmatch(r"[0-9a-f]{16}", scope):
            raise LookupError("not found")
        mid, exp = "m_" + parts[0], int(parts[1])
        body = f"{mid}.{exp}" + (f".{scope}" if scope else "")
        good = False
        for key in [self.key, *self.old_keys]:       # links signed before the hub had its own secret still work
            want = base64.urlsafe_b64encode(hmac.new(key, body.encode(), hashlib.sha256).digest()[:18]).decode()
            good = hmac.compare_digest(want, parts[2]) or good
        if not good:
            raise LookupError("not found")
        if exp < self.now():
            raise TimeoutError("expired")
        if scope is not None and not (self.scope_live and self.scope_live(scope)):
            raise LookupError("not found")           # the page that gave it out isn't shared any more
        r = self.row(mid)
        if r["revoked"]:
            raise LookupError("not found")
        return r

    def revoke(self, handle: str, mid: str) -> None:
        with self.store.tx() as c:
            n = c.execute("UPDATE media SET revoked=? WHERE id=? AND created_by=?", (self.now(), mid, handle)).rowcount
        if not n:
            raise FileError("Only the one who added it can remove it.")

    def blob(self, artifact: Optional[str]) -> Optional[str]:
        """A path on this disk with a stored file's bytes (for one kept in R2: a checked copy), or None. StoreDown when
        R2 keeps them but doesn't answer."""
        try:
            return self.blobs.local(artifact)
        except blobstore.StoreDown as e:
            raise StoreDown(str(e)) from None

    def pointer(self, artifact: Optional[str]) -> Optional[dict]:
        """Where a stored file's bytes are when they aren't on this disk (a model's weights on Hugging Face), or None."""
        if not artifact:
            return None
        with self.store.ro() as c:
            a = c.execute("SELECT kind, meta FROM artifacts WHERE id=?", (artifact,)).fetchone()
        return remote.of_meta(a["meta"]) if a and a["kind"] == remote.KIND else None

    @contextmanager
    def local(self, artifact: Optional[str], max_bytes: Optional[int] = None):
        """A path to a stored file's bytes on this disk while the block runs: its own copy, or for a file kept at its
        source (a pointer) a copy streamed from there and checked against its sha256, then gone again. A small pointer's
        copy is kept a while (remote.CACHE_MAX in all, oldest used first out), so reading it again doesn't fetch it.
        `max_bytes`: a pointer bigger than this isn't fetched (FileError). remote.RemoteError when its source fails."""
        path = self.blob(artifact)
        if path:
            os.makedirs(self.tmp, exist_ok=True)
            mine = os.path.join(self.tmp, f"work_local_{uuid.uuid4().hex}")
            try:
                os.link(path, mine)                       # its own name: an eviction meanwhile can't take the bytes away
            except FileNotFoundError:
                path = None                               # just turned into a pointer: streamed below instead
            except OSError:
                yield path                                # another disk: as before
                return
            if path:
                try:
                    yield mine
                finally:
                    if os.path.exists(mine):
                        os.remove(mine)
                return
        ptr = self.pointer(artifact)
        if not ptr:
            raise FileError("This file has no content on the hub.")
        if max_bytes is not None and ptr["size"] > max_bytes:
            raise FileError(f"It's {size_text(ptr['size'])} on Hugging Face, over the {size_text(max_bytes)} the hub "
                            "fetches to read here.")
        os.makedirs(self.tmp, exist_ok=True)
        mine = os.path.join(self.tmp, f"work_remote_{uuid.uuid4().hex}")      # work_: a restart clears it (resume, tidy)
        try:
            held = 0
            try:
                if not self._from_cache(ptr, mine):       # this reader's own name for a kept copy, else fetched now
                    with self._cache_mu:                  # copies being written now count together against the room
                        self.room_for(ptr["size"] + self._writing)
                        self._writing += ptr["size"]
                        held = ptr["size"]
                    with open(mine, "wb") as f:
                        remote.to_file(ptr, f)
                    self._cache(ptr, mine)
            finally:
                if held:
                    with self._cache_mu:
                        self._writing -= held
            yield mine
        finally:
            if os.path.exists(mine):
                os.remove(mine)

    def _cache_dir(self) -> str:
        return os.path.join(self.store.dir, "cache", "remote")

    def _from_cache(self, ptr: dict, dest: str) -> bool:
        """A kept copy of the pointer's bytes, given the name `dest` too (so the cache may drop its own name meanwhile)."""
        p = os.path.join(self._cache_dir(), ptr["sha256"])
        with self._cache_mu:
            try:
                if os.path.getsize(p) != ptr["size"] or _sha256_of(p) != ptr["sha256"]:
                    try:
                        os.remove(p)                      # changed on disk since it was kept: fetched again
                    except OSError:
                        pass
                    return False
                os.utime(p)                               # used now: the last to go
                try:
                    os.link(p, dest)
                except OSError:
                    shutil.copyfile(p, dest)
                return True
            except OSError:
                return False

    def _cache(self, ptr: dict, path: str) -> None:
        """Keep a checked copy of a small pointer's bytes, within remote.CACHE_MAX and the disk's room."""
        if ptr["size"] > min(remote.CACHE_FILE_MAX, remote.CACHE_MAX):
            return
        folder = self._cache_dir()
        with self._cache_mu:
            os.makedirs(folder, exist_ok=True)
            have = []
            for n in os.listdir(folder):
                q = os.path.join(folder, n)
                try:
                    st = os.stat(q)
                except OSError:
                    continue
                have.append((st.st_mtime, st.st_size, q))
            total = sum(x[1] for x in have)
            for _, size, q in sorted(have):               # oldest used first, until the new one fits
                if total + ptr["size"] <= remote.CACHE_MAX:
                    break
                try:
                    os.remove(q)
                    total -= size
                except OSError:
                    pass
            if total + ptr["size"] > remote.CACHE_MAX or not room(self.store.dir, ptr["size"]):
                return
            dest = os.path.join(folder, ptr["sha256"])
            try:
                os.link(path, dest)
            except FileExistsError:
                pass
            except OSError:
                shutil.copyfile(path, dest)

    def cache_bytes(self) -> int:
        folder = self._cache_dir()
        try:
            return sum(os.path.getsize(os.path.join(folder, n)) for n in os.listdir(folder))
        except OSError:
            return 0

    def pictures(self, mid: str) -> list:
        """JPEG bytes an agent can look at: the image itself (a plot, a photo), or a document's first page."""
        r = self.row(mid)
        if r["status"] != "ready":
            return []
        p = self.blob(r["preview"] or (r["poster"] if r["kind"] == "document" else None))
        return [open(p, "rb").read()] if p else []

    def doc_text(self, mid: str) -> str:
        """A document's text as read, or ''."""
        p = self.blob((self.get(mid)["digest"] or {}).get("text"))
        return open(p, encoding="utf-8", errors="replace").read() if p else ""

    def has_room(self, nbytes: int) -> bool:
        """Whether new files of `nbytes` fit without leaving the disk under KEEP_FREE free: the database lives on the
        same disk, and a full one stops everything. With R2 the bytes only pass through here, so down to SPOOL_FREE."""
        return room(self.store.dir, nbytes + self.coming, SPOOL_FREE if self.blobs.bucket else None)

    @contextmanager
    def arriving(self, nbytes: int):
        """Bytes an upload says it will send, held against the room until they've been written (see has_room), so
        uploads at the same time can't each pass the check and fill the disk together. `.got(n)` as they land."""
        with self._coming_mu:
            if not room(self.store.dir, nbytes + self.coming, SPOOL_FREE if self.blobs.bucket else None):
                raise FileError("The hub is nearly full. Ask its owner to make room, then try again.")
            self.coming += nbytes
        left = [nbytes]

        class _Got:
            def got(_, n: int) -> None:
                take = min(n, left[0])
                if take:
                    with self._coming_mu:
                        self.coming -= take
                    left[0] -= take
        try:
            yield _Got()
        finally:
            with self._coming_mu:
                self.coming -= left[0]

    def room_for(self, nbytes: int) -> None:
        if not self.has_room(nbytes):
            raise FileError("The hub is nearly full. Ask its owner to make room, then try again.")

    # ------------------------------------------------------------ forgetting
    BLOBS = ("artifact", "playable", "poster", "sheet", "preview")

    def _in_use(self, c, aid: str) -> bool:
        if c.execute("SELECT 1 FROM artifacts WHERE id=?", (aid,)).fetchone():
            return True
        if any(c.execute(f"SELECT 1 FROM media WHERE {col}=? LIMIT 1", (aid,)).fetchone() for col in self.BLOBS):
            return True
        # a document's text is kept once for the same text, and another file's digest may still name it
        return bool(c.execute("SELECT 1 FROM media WHERE CASE WHEN json_valid(digest) THEN json_extract(digest, '$.text')"
                              " END = ? LIMIT 1", (aid,)).fetchone())

    def sha(self, artifact: Optional[str]) -> Optional[str]:
        """The sha256 of a stored file's bytes: its id, or for an import (imp_...) the one kept in its record."""
        if not artifact or len(artifact) == 64:
            return artifact
        with self.store.ro() as c:
            a = c.execute("SELECT meta FROM artifacts WHERE id=?", (artifact,)).fetchone()
        try:
            sha = str((json.loads(a["meta"] or "{}") or {}).get("sha256") or "") if a else ""
        except (ValueError, TypeError, AttributeError):
            sha = ""
        return sha if len(sha) == 64 else artifact

    def drop_blobs(self, aids) -> int:
        """Delete stored bytes nothing refers to any more (the same bytes may be shared: they're stored once)."""
        with self.store.ro() as c:
            gone = [a for a in set(aids) if a and not self._in_use(c, a)]
        return sum(1 for a in gone if self.blobs.delete(a))

    def erase(self, handles: list) -> int:
        """Everything these handles added, gone: each file keeps only a 'removed' stub (no name, no text, no
        pictures) so what pointed at it still makes sense, and its bytes are deleted."""
        if not handles:
            return 0
        q = ",".join("?" * len(handles))
        with self.store.tx() as c:
            rows = c.execute(f"SELECT * FROM media WHERE created_by IN ({q})", handles).fetchall()
            aids = [r[col] for r in rows for col in self.BLOBS]
            aids += [r["id"] for r in c.execute(f"SELECT id FROM artifacts WHERE created_by IN ({q})", handles)]
            c.execute(f"UPDATE media SET revoked=COALESCE(revoked, ?), name=NULL, source_url=NULL, digest='{{}}', error=NULL,"
                      f" artifact=NULL, playable=NULL, poster=NULL, sheet=NULL, preview=NULL, origin_artifact=NULL"
                      f" WHERE created_by IN ({q})", [self.now(), *handles])
            c.execute(f"DELETE FROM artifacts WHERE created_by IN ({q})", handles)
        return self.drop_blobs(aids)

    def tidy(self, older_than: float = 2 * 86400) -> int:
        """Housekeeping: work files left behind by a restart. Never touches anything someone added."""
        n, cutoff = 0, self.now() - older_than
        try:
            n += self.blobs.trim()                 # copies of R2 files not used lately
        except OSError:
            pass
        for name in os.listdir(self.tmp) if os.path.isdir(self.tmp) else []:
            p = os.path.join(self.tmp, name)
            if name.startswith("work_") and os.path.getmtime(p) < cutoff:
                shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
                n += 1
        return n

    # ------------------------------------------------------------ the worker
    def _queued(self) -> bool:
        with self.store.ro() as c:
            return bool(c.execute("SELECT 1 FROM media WHERE status='queued' LIMIT 1").fetchone())

    def _ensure_thread(self) -> None:
        if not self.threads:
            return
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                self.wake.set()
                return
            self.thread = threading.Thread(target=self._loop, name="relay-files", daemon=True)
            self.thread.start()

    def resume(self) -> None:
        with self.store.tx() as c:
            for r in c.execute("SELECT id, attempts FROM media WHERE status='working'").fetchall():
                if r["attempts"] >= 2:
                    c.execute("UPDATE media SET status='failed', stage=NULL, error=?, updated=? WHERE id=?",
                              ("The hub restarted twice while reading this. Add it again.", self.now(), r["id"]))
                else:
                    c.execute("UPDATE media SET status='queued', stage='queued', updated=? WHERE id=?", (self.now(), r["id"]))
        for name in os.listdir(self.tmp):
            if name.startswith("work_"):
                shutil.rmtree(os.path.join(self.tmp, name), ignore_errors=True)
        if self._queued():
            self._ensure_thread()

    def _loop(self) -> None:
        idle_since = None
        while True:
            try:
                with self.store.patient():           # another writer holding the database a while doesn't fail the file
                    did = self.run_once()
            except Exception as e:
                self.log(f"[relay] files: {type(e).__name__}: {str(e)[:200]}")
                did = False
            if did:
                idle_since = None
                continue
            idle_since = idle_since or time.monotonic()
            with self.lock:
                try:
                    waiting = self._queued()
                except Exception:
                    waiting = False
                if not waiting and time.monotonic() - idle_since >= self.idle:
                    self.thread = None
                    return
            if not waiting:
                self.wake.wait(min(5.0, max(self.idle, 0.05)))
                self.wake.clear()

    def run_once(self) -> bool:
        with self.store.tx() as c:
            r = c.execute("SELECT * FROM media WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if not r:
                return False
            c.execute("UPDATE media SET status='working', stage='starting', attempts=attempts+1, updated=? WHERE id=?",
                      (self.now(), r["id"]))
        self._process(self.row(r["id"]))
        return True

    def _set(self, mid: str, **cols) -> None:
        cols["updated"] = self.now()
        with self.store.tx() as c:
            c.execute(f"UPDATE media SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), mid))

    def _process(self, r) -> None:
        mid = r["id"]
        work = os.path.join(self.tmp, "work_" + mid)
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        try:
            self._make(r, work)
        except FileError as e:
            self._set(mid, status="failed", stage=None, error=str(e)[:600])
        except subprocess.TimeoutExpired:
            self._set(mid, status="failed", stage=None, error="Reading it took too long.")
        except Exception as e:
            self.log(f"[relay] file {mid}: {type(e).__name__}: {str(e)[:300]}")
            self._set(mid, status="failed", stage=None, error="Something went wrong reading this file.")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _make(self, r, work: str) -> None:
        mid, by, artifact = r["id"], r["created_by"], r["artifact"]
        if not artifact:
            raise FileError("This file has no content on the hub.")
        with self.store.ro() as c:                       # the same bytes were read already: reuse that
            twin = c.execute("SELECT * FROM media WHERE artifact=? AND status='ready' AND id!=? ORDER BY created LIMIT 1",
                             (artifact, mid)).fetchone()
        if twin:
            self._set(mid, status="ready", stage=None, kind=twin["kind"], mime=twin["mime"], digest=twin["digest"],
                      poster=twin["poster"], preview=twin["preview"], artifact=twin["artifact"])
            return
        ptr = self.pointer(artifact)
        if ptr:                                          # its bytes stay at their source: a download, never read here
            with self.store.ro() as c:
                a = c.execute("SELECT mime FROM artifacts WHERE id=?", (artifact,)).fetchone()
            self._set(mid, status="ready", stage=None, kind="file", mime=(a and a["mime"]) or "application/octet-stream",
                      size=ptr["size"], digest=json.dumps({"note": "kept as a download"}))
            return
        src = self.blob(artifact)
        if not src:
            raise FileError("This file has no content on the hub.")
        self._set(mid, stage="checking")
        info = sniff(src)
        self._set(mid, kind=info["kind"], mime=info["mime"], size=os.path.getsize(src))
        (self._image if info["kind"] == "image" else self._other)(mid, by, src, work, artifact)

    def _keep(self, path: str, name: str, by: str, parent: Optional[str], kind: str, mime: str) -> str:
        return self._store(path, name, by, parent, kind, mime)[0]

    def _image(self, mid, by, src, work, artifact) -> None:
        """Without its metadata: location, camera and time never stay on the hub. Only the clean copy is kept."""
        self._set(mid, stage="removing location data")
        with open(src, "rb") as f:
            raw = f.read() if os.path.getsize(src) <= 200 * 2 ** 20 else f.read(8)
        png = raw.startswith(b"\x89PNG")
        clean = os.path.join(work, "clean.png" if png else "clean.jpg")
        exact = (strip_png(raw) if png else strip_jpeg(raw)) if len(raw) > 8 else None
        if exact is not None:                   # pixels untouched: only the metadata blocks are gone
            with open(clean, "wb") as f:
                f.write(exact)
        else:
            try:
                _ff(120, "-i", src, "-map_metadata", "-1", "-frames:v", "1", *([] if png else ["-q:v", "2"]), clean)
            except (RuntimeError, OSError):
                raise FileError("The hub can't read this image format. Add it as JPEG or PNG.") from None
        dims = _run(["ffprobe", "-v", "error", *LOCAL_ONLY, "-select_streams", "v:0", "-show_entries", "stream=width,height",
                     "-of", "json", clean], 60)
        st = (json.loads(dims.stdout).get("streams") or [{}])[0]
        w, h = int(st.get("width") or 0), int(st.get("height") or 0)
        prev = os.path.join(work, "preview.jpg")
        scale = f"scale='if(gt(iw,ih),min({PREVIEW_PX},iw),-2)':'if(gt(iw,ih),-2,min({PREVIEW_PX},ih))'"
        _ff(120, "-i", clean, "-frames:v", "1", "-vf", scale, "-q:v", "3", prev)
        name = (self.row(mid)["name"] or "image")
        with self.store.ro() as c:
            orig = c.execute("SELECT kind, meta FROM artifacts WHERE id=?", (artifact,)).fetchone()
        clean_name, clean_mime = os.path.splitext(name)[0] + (".png" if png else ".jpg"), "image/png" if png else "image/jpeg"
        if orig and orig["kind"] == self.IMPORTED:   # an import's picture stays its own (keep_import), cleaned copy too
            clean_id = self.keep_import(clean, clean_name, by, clean_mime, {"cleaned_from": artifact})[0]
        else:
            clean_id = self._keep(clean, clean_name, by, None, "image", clean_mime)
        d = {"width": w, "height": h, "stripped": True, "exact_pixels": exact is not None}
        self._set(mid, status="ready", stage=None, digest=json.dumps(d), artifact=clean_id,
                  mime="image/png" if png else "image/jpeg", size=self.blobs.size(clean_id),
                  preview=self._keep(prev, "preview.jpg", by, clean_id, "preview", "image/jpeg"))
        if clean_id != artifact:
            self._forget_original(artifact)

    def _forget_original(self, artifact: str) -> None:
        """Drop an uploaded image's original (with its location data) unless something else uses it."""
        with self.store.tx() as c:
            a = c.execute("SELECT kind FROM artifacts WHERE id=?", (artifact,)).fetchone()
            used = c.execute("SELECT 1 FROM media WHERE artifact=? AND status!='failed' LIMIT 1", (artifact,)).fetchone()
            if not a or a["kind"] != "upload" or used:
                return
            c.execute("DELETE FROM artifacts WHERE id=?", (artifact,))
        self.blobs.delete(artifact)

    def _other(self, mid, by, src, work, artifact) -> None:
        self._set(mid, stage="reading")
        doc = read_document(src, self.row(mid)["name"] or "", work)
        if not doc:
            self._set(mid, status="ready", stage=None, digest=json.dumps({"note": "kept as a download"}))
            return
        text = doc["text"][:DOC_TEXT_MAX]
        d = {"doc": doc["doc"], "pages": doc.get("pages"), "words": len(text.split()), "chars": len(text),
             "excerpt": excerpt(text), "text_cut": len(doc["text"]) > DOC_TEXT_MAX}
        if text.strip():
            path = os.path.join(work, "text.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            d["text"] = self._keep(path, "text.txt", by, artifact, "text", "text/plain; charset=utf-8")
        poster = doc.get("poster")
        self._set(mid, status="ready", stage=None, kind="document", mime=doc["mime"], digest=json.dumps(d),
                  poster=self._keep(poster, "page1.jpg", by, artifact, "poster", "image/jpeg") if poster else None)


# --------------------------------------------------------------------------- routes
HEADERS = {"Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'", "X-Content-Type-Options": "nosniff",
           "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer", "Cache-Control": "private, max-age=3600"}


def _range(header: Optional[str], size: int):
    """(start, end) inclusive from a Range header asking for one range; None for the whole file; 'bad' when it can't
    be met. Several ranges at once get the whole file, as HTTP allows."""
    m = re.fullmatch(r"\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*", header or "")
    if not m or (not m.group(1) and not m.group(2)):
        return None
    if not m.group(1):                                  # the last n bytes
        n = int(m.group(2))
        return (max(0, size - n), size - 1) if n and size else "bad"
    start = int(m.group(1))
    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
    return (start, end) if start <= end and start < size else "bad"


def serve_blob(files: Files, aid: Optional[str], request: Optional[Request], media_type: str,
               filename: Optional[str] = None, disposition: str = "attachment", headers: Optional[dict] = None):
    """A stored file's bytes as an answer: from this disk as it always was, or streamed from R2 in bounded chunks with
    the same headers (and Range, as a file here gets). 404 when there are none; 503 in plain words when R2 doesn't answer."""
    if not aid:
        raise HTTPException(404, "not found")
    where = files.blobs.where(aid)
    if where == "disk":
        return FileResponse(files.blobs.path(aid), media_type=media_type, filename=filename,
                            content_disposition_type=disposition, headers=headers)
    if where is None:
        raise HTTPException(404, "not found")
    copy = files.blobs.cached(aid)                   # kept in R2, with a copy here from a moment ago: no trip to R2
    if copy:
        return FileResponse(copy, media_type=media_type, filename=filename, content_disposition_type=disposition,
                            headers=headers)
    size = files.blobs.size(aid) or 0
    h = {**(headers or {}), "Accept-Ranges": "bytes"}
    if filename is not None:
        q = urllib.parse.quote(filename)
        h["Content-Disposition"] = (f"{disposition}; filename*=utf-8''{q}" if q != filename
                                    else f'{disposition}; filename="{filename}"')
    want = _range(request.headers.get("range") if request is not None else None, size)
    if want == "bad":
        return Response(status_code=416, headers={**h, "Content-Range": f"bytes */{size}"})
    start, end = want or (None, None)
    try:
        chunks = files.blobs.reader(aid, start, end)
    except blobstore.StoreDown as e:
        raise HTTPException(503, str(e)) from None
    if chunks is None:
        raise HTTPException(404, "not found")
    if want:
        h.update({"Content-Range": f"bytes {start}-{end}/{size}", "Content-Length": str(end - start + 1)})
        return StreamingResponse(chunks, status_code=206, media_type=media_type, headers=h)
    h["Content-Length"] = str(size)
    return StreamingResponse(chunks, media_type=media_type, headers=h)


def send(files: Files, r, inline: bool = False, request: Optional[Request] = None, busy: int = 503):
    """A file's own bytes (a photo: the copy without location data). Pictures carry their real type; anything
    else is a plain download, never shown inline: a file could be a web page. A file kept at its source (a model's
    weights on Hugging Face) is streamed from there and checked on the way (send_remote); `busy`: the status when its
    source doesn't answer (a runner waits and asks again on 409)."""
    if r["status"] not in ("ready", "failed") and r["kind"] in (None, "image"):
        raise HTTPException(409, "Still being read. Try again in a moment.")
    if not files.blobs.exists(r["artifact"]):
        ptr = files.pointer(r["artifact"])
        if ptr:
            return send_remote(ptr, r["name"] or "file", busy)
        raise HTTPException(404, "not found")
    with files.store.ro() as c:
        a = c.execute("SELECT mime, meta FROM artifacts WHERE id=?", (r["artifact"],)).fetchone()
    mime = (a and a["mime"]) or r["mime"] or ""
    shown = inline and mime in EXACT_TYPES
    return serve_blob(files, r["artifact"], request, mime if mime in EXACT_TYPES else "application/octet-stream",
                      filename=r["name"] or "file", disposition="inline" if shown else "attachment",
                      headers={**HEADERS, **digest_header(r["artifact"], a["meta"] if a else None)})


def send_remote(ptr: dict, name: str, busy: int = 503) -> StreamingResponse:
    """A pointer's bytes, streamed from its source with no copy kept here. Its length is said up front and its last part
    is sent only once the whole file hashed to the sha256 recorded: on a mismatch (or a source that stops part-way) the
    reply stops short, so the reader sees a failed download, never wrong bytes."""
    try:
        body = remote.open_stream(ptr)
    except remote.RemoteError as e:
        raise HTTPException(busy if e.down else 502, str(e), headers={"Retry-After": "30"} if e.down else None) from None
    quoted = urllib.parse.quote(name)
    disp = f"attachment; filename*=utf-8''{quoted}" if quoted != name else f'attachment; filename="{name}"'
    return StreamingResponse(body, media_type="application/octet-stream", headers={
        **HEADERS, "Content-Length": str(ptr["size"]), "Content-Disposition": disp,
        "Digest": "sha-256=" + base64.b64encode(bytes.fromhex(ptr["sha256"])).decode()})


def digest_header(aid: str, meta=None) -> dict:
    """The bytes' sha-256: a stored file's id is it; an imported file (imp_...) keeps it in its record. None known: none."""
    try:
        sha = aid if len(aid or "") == 64 else str((json.loads(meta or "{}") or {}).get("sha256") or "")
        return {"Digest": "sha-256=" + base64.b64encode(bytes.fromhex(sha)).decode()} if len(sha) == 64 else {}
    except (ValueError, TypeError, AttributeError):
        return {}


def mount(app, hub, files: Files) -> None:
    auth = hub.auth
    headers = HEADERS

    def member(me) -> str:
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        return me["handle"]

    def guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except FileError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/files/{mid}")
    def get_file(mid: str, text: bool = False, at: int = 0, me: dict = Depends(auth)):
        """A file in a lab of yours: what it is and, with text=true, its text from `at` (20,000 characters at a time)."""
        m = guard(files.check_access, member(me), mid)
        if text:
            whole = files.doc_text(mid)
            at = max(0, at)
            m = {**m, "text": whole[at:at + 20_000], "at": at, "chars": len(whole)}
        return m

    @app.get("/files/{mid}/original")
    def get_original(mid: str, request: Request, inline: bool = False, me: dict = Depends(auth)):
        guard(files.check_access, member(me), mid)
        return send(files, files.row(mid), inline, request)

    @app.get("/files/{mid}/preview")
    def get_preview(mid: str, me: dict = Depends(auth)):
        """The picture an agent looks at, for a person: an image scaled down, or a document's first page."""
        guard(files.check_access, member(me), mid)
        r = files.row(mid)
        return serve_blob(files, (r["preview"] or r["poster"]) if r["status"] == "ready" else None, None, "image/jpeg",
                          headers=headers)

    @app.delete("/files/{mid}")
    def remove_file(mid: str, me: dict = Depends(auth)):
        guard(files.revoke, member(me), mid)
        return {"removed": mid}

    @app.get("/m/{token}/original", include_in_schema=False)
    @app.get("/m/{token}/original/{filename}", include_in_schema=False)
    def signed_original(token: str, request: Request, filename: Optional[str] = None):
        """A file's bytes by a signed link, no key: how a runner on someone's own machine fetches a run's inputs."""
        try:
            r = files.open_link(token)
        except (LookupError, FileError):
            raise HTTPException(404, "not found") from None
        except TimeoutError:
            raise HTTPException(410, "This link has expired.") from None
        return send(files, r, request=request, busy=409)   # a runner waits and asks again on 409 (cli.py)
