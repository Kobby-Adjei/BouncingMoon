"""Where a stored file's bytes live: on this server's disk, or in an R2 bucket (any S3-compatible storage).

A stored file is named by its id: the sha256 of its bytes, or imp_... for an import. On disk its bytes are at
blobs/<first two>/<id>, as always. With R2 set up, new bytes go to the bucket instead, under their sha256
(blobs/<first two>/<sha256>), and the table blob_where says which ids are there. Two ids with the same bytes share one
object, and the object goes only when the last id that uses it does. Reads look on disk first, then in R2, so files
from before keep working with nothing moved. `python -m relay.blobstore move-to-r2` moves them when the owner wants.

Set these as variables on the hub (on Railway: the service's Variables). With none set, files stay on disk.
  R2_ENDPOINT           https://<account>.r2.cloudflarestorage.com
  R2_BUCKET             the bucket's name
  R2_ACCESS_KEY_ID      an R2 API token's access key id (Object Read & Write on that bucket)
  R2_SECRET_ACCESS_KEY  that token's secret

The database stays on disk. A download of bytes kept in R2 streams through the hub in bounded chunks. Code that needs
a file on disk (reading a PDF, giving a run its inputs) gets a copy in a small cache here, trimmed as it fills.
An object counts as stored only once the whole of it is in the bucket, its sha256 matched while it was sent, and the
bucket says it has it at its full size: a big file goes in parts that stay invisible until the last one is in.
"""
from __future__ import annotations

import hashlib
import http.client
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from typing import Callable, Optional

from .s3 import Bucket, S3Error

R2_VARS = ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
CHUNK = 1 << 20                     # bytes read from the bucket at a time
PART = 16 << 20                     # a big file goes up in parts this size (S3 allows 10,000 parts: 160 GB)
SINGLE_MAX = 32 << 20               # up to this size a file goes up in one request
CACHE_MB = int(os.environ.get("RELAY_R2_CACHE_MB", 2048))   # copies of R2 files kept on disk, at most about this much
CACHE_FRESH = 600                   # a copy made or used this recently is never trimmed (someone may be reading it)
CHECK_PREFIX = "_hub_check/"
OPENER: Optional[Callable] = None   # how requests are sent (None: the network); tests set a fake bucket here

DOWN = "The file store didn't answer; try again in a minute."
REFUSED = "The file store refused the hub's key; the hub's owner can see why under Health."
NO_ROOM = "The hub has no room to open this file just now; try again in a minute."
SHA_RE = re.compile(r"^[0-9a-f]{64}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS blob_where(aid TEXT PRIMARY KEY, key TEXT NOT NULL, size INTEGER NOT NULL,
  sha256 TEXT NOT NULL, at REAL);
CREATE INDEX IF NOT EXISTS blob_where_key ON blob_where(key);
"""


class StoreDown(Exception):
    """The bucket didn't answer, or refused: something to try again later. The words are for people."""


class Mismatch(Exception):
    """The bytes aren't the ones they were meant to be. Nothing was stored."""


def file_sha(path: str) -> tuple:
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
            n += len(chunk)
    return h.hexdigest(), n


def key_for(sha: str) -> str:
    return f"blobs/{sha[:2]}/{sha}"


def _rm(path: str) -> bool:
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def _sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class BlobStore:
    """`store`: the hub's Store (dir, blobs, tmp, tx, ro). `bucket`: an s3.Bucket, or None to keep everything on disk.
    `room(nbytes, keep)`: whether the disk has room for nbytes more (keep: the share that must stay free; None: the
    usual one)."""

    def __init__(self, store, bucket: Optional[Bucket] = None, room: Optional[Callable] = None, spool_keep: float = 0.05,
                 log=print, now: Callable[[], float] = time.time):
        self.store, self.bucket, self.log, self.now = store, bucket, log, now
        self.room = room or (lambda nbytes, keep=None: True)
        self.spool_keep = spool_keep
        self.dir = store.blobs
        self.cache = os.path.join(store.tmp, "blobcache")
        os.makedirs(self.cache, exist_ok=True)
        self.lock = threading.Lock()
        self.state: dict = {"state": "checking" if bucket else "off", "at": None}
        with store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    @classmethod
    def from_env(cls, store, env=None, opener: Optional[Callable] = None, **kw) -> "BlobStore":
        env = os.environ if env is None else env
        vals = {k: (env.get(k) or "").strip() for k in R2_VARS}
        if not any(vals.values()):
            return cls(store, None, **kw)
        missing = [k for k in R2_VARS if not vals[k]]
        if missing:
            bs = cls(store, None, **kw)
            bs.state = {"state": "half", "missing": missing, "at": None}
            return bs
        endpoint, name = vals["R2_ENDPOINT"].rstrip("/"), vals["R2_BUCKET"]
        if endpoint.endswith("/" + name):            # the bucket's own address pasted as the endpoint: the same thing
            endpoint = endpoint[:-len(name) - 1]
        try:
            bucket = Bucket(endpoint, name, vals["R2_ACCESS_KEY_ID"], vals["R2_SECRET_ACCESS_KEY"],
                            env.get("R2_REGION") or "auto", opener=opener or OPENER)
        except ValueError as e:
            bs = cls(store, None, **kw)
            bs.state = {"state": "bad", "words": str(e), "at": None}
            return bs
        return cls(store, bucket, **kw)

    # ------------------------------------------------------------ where
    def path(self, aid: str) -> str:
        """Where an id's bytes are, or would be, on this disk."""
        return os.path.join(self.dir, aid[:2], aid)

    def _where(self, aid: str):
        with self.store.ro() as c:
            return c.execute("SELECT * FROM blob_where WHERE aid=?", (aid,)).fetchone()

    def where(self, aid: Optional[str]) -> Optional[str]:
        """'disk', 'r2', or None when the hub has no bytes by that id."""
        if not aid:
            return None
        if os.path.exists(self.path(aid)):
            return "disk"
        return "r2" if self._where(aid) else None

    def exists(self, aid: Optional[str]) -> bool:
        return self.where(aid) is not None

    def size(self, aid: str) -> Optional[int]:
        p = self.path(aid)
        if os.path.exists(p):
            return os.path.getsize(p)
        r = self._where(aid)
        return r["size"] if r else None

    def _key_in_use(self, key: str) -> bool:
        with self.store.ro() as c:
            return bool(c.execute("SELECT 1 FROM blob_where WHERE key=? LIMIT 1", (key,)).fetchone())

    def _record(self, aid: str, key: str, size: int, sha: str) -> None:
        with self.store.tx() as c:
            c.execute("INSERT OR REPLACE INTO blob_where(aid,key,size,sha256,at) VALUES (?,?,?,?,?)",
                      (aid, key, size, sha, self.now()))

    # ------------------------------------------------------------ writing
    def _keep_here(self, aid: str, src: str) -> None:
        dest = self.path(aid)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.exists(dest):
            os.remove(src)                           # the same bytes are here already
        else:
            shutil.move(src, dest)

    def put_file(self, aid: str, src: str, sha: Optional[str] = None) -> None:
        """Take in the file at `src` (a work file of the hub's own: it's gone afterwards, whatever happens) as `aid`'s
        bytes. `sha`: what its sha256 must be (an id that is a sha256 must be its own). With R2 set up the bytes go to the
        bucket; when it doesn't answer they stay here if there's room, else StoreDown. Mismatch when the bytes aren't the
        ones expected: nothing is stored."""
        try:
            if self.exists(aid):
                os.remove(src)
                return
            if not self.bucket:
                self._keep_here(aid, src)
                return
            want = aid if SHA_RE.match(aid) else (sha if sha and SHA_RE.match(sha) else None)
            size = os.path.getsize(src)
            if want is None:
                want = file_sha(src)[0]
            try:
                self._send(aid, src, size, want)
            except S3Error as e:
                self.failed(e)
                if self.room(size, None):            # kept here meanwhile; move-to-r2 takes it later
                    self.log(f"[relay] R2 didn't take a file ({e.status or 'no answer'} {e.code}); kept on this disk")
                    self.state["kept_here"] = self.now()
                    self._keep_here(aid, src)
                    return
                raise StoreDown(REFUSED if e.refused_key else DOWN) from None
            self.worked()
            self._to_cache(aid, src)
        finally:
            _rm(src) if os.path.exists(src) else None

    def _send(self, aid: str, src: str, size: int, sha: str) -> None:
        key = key_for(sha)
        with self.lock:
            if self._key_in_use(key):                # another id has these bytes in the bucket already
                self._record(aid, key, size, sha)
                return
        self._upload(key, src, size, sha)
        with self.lock:                              # it counts once the bucket has all of it
            h = self.bucket.head(key)
            if not h or int(h.get("content-length", -1)) != size:
                raise S3Error(0, "NotKept", "The storage didn't keep the file")
            self._record(aid, key, size, sha)

    def _upload(self, key: str, src: str, size: int, sha: str) -> None:
        meta = {"x-amz-meta-sha256": sha}
        if size <= SINGLE_MAX:
            with open(src, "rb") as f:
                data = f.read()
            if hashlib.sha256(data).hexdigest() != sha:
                raise Mismatch("These bytes aren't the ones they were meant to be, so they weren't stored.")
            self.bucket.put(key, data, headers=meta)     # signed with its sha256: the bucket refuses changed bytes
            return
        upload = self.bucket.start_parts(key, headers=meta)
        done = False
        try:
            h, etags = hashlib.sha256(), []
            with open(src, "rb") as f:
                for n, part in enumerate(iter(lambda: f.read(PART), b""), 1):
                    h.update(part)
                    etags.append(self.bucket.put_part(key, upload, n, part))
            if h.hexdigest() != sha:                 # never completed: the parts are thrown away, nothing is visible
                raise Mismatch("These bytes aren't the ones they were meant to be, so they weren't stored.")
            self.bucket.finish_parts(key, upload, etags)
            done = True
        finally:
            if not done:
                self.bucket.abandon_parts(key, upload)

    def alias(self, new: str, aid: str) -> bool:
        """`new` becomes a second name for `aid`'s bytes (a hard link on disk, another row for the same object in R2), so
        each can be deleted on its own. False when `aid`'s bytes are gone."""
        src = self.path(aid)
        if os.path.exists(src):
            dest = self.path(new)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                os.link(src, dest)
            except OSError:                          # a disk without hard links: a copy
                try:
                    shutil.copyfile(src, dest)
                except OSError:
                    return False
            return True
        with self.lock:
            r = self._where(aid)
            if not r:
                return False
            self._record(new, r["key"], r["size"], r["sha256"])
        return True

    # ------------------------------------------------------------ reading
    def local(self, aid: Optional[str]) -> Optional[str]:
        """A path on this disk with `aid`'s bytes: its own file, or a checked copy of what R2 keeps. None when there are
        no such bytes. StoreDown when R2 has them but they can't be fetched now."""
        if not aid:
            return None
        p = self.path(aid)
        if os.path.exists(p):
            return p
        r = self._where(aid)
        if not r:
            return None
        copy = self.cached(aid)
        if copy:
            return copy
        copy = os.path.join(self.cache, aid)
        if not self.bucket:
            raise StoreDown(DOWN)
        self.trim(r["size"])
        if not self.room(r["size"], self.spool_keep):
            raise StoreDown(NO_ROOM)
        fd, tmp = tempfile.mkstemp(dir=self.cache, prefix=".part-")
        try:
            h, n = hashlib.sha256(), 0
            with os.fdopen(fd, "wb") as f:
                for chunk in self._chunks(r["key"]):
                    h.update(chunk)
                    n += len(chunk)
                    f.write(chunk)
            if n != r["size"] or h.hexdigest() != r["sha256"]:
                self.log(f"[relay] R2 sent different bytes for {aid[:16]}")
                raise StoreDown(DOWN)
            os.replace(tmp, copy)
        finally:
            _rm(tmp) if os.path.exists(tmp) else None
        return copy

    def cached(self, aid: str) -> Optional[str]:
        """The copy here of bytes R2 keeps, when there is one and it still hashes to what R2 keeps (marked as just used,
        so it isn't trimmed now). A copy that changed on disk is dropped, so the next read fetches it again."""
        copy = os.path.join(self.cache, aid)
        r = self._where(aid)
        try:
            if r is not None and (os.path.getsize(copy) != r["size"] or _sha256_of(copy) != r["sha256"]):
                self.log(f"[relay] R2 cache copy of {aid[:16]} changed on disk; dropped")
                _rm(copy)
                return None
            os.utime(copy)
            return copy
        except OSError:
            return None

    def _chunks(self, key: str, start: Optional[int] = None, end: Optional[int] = None):
        try:
            r = self.bucket.get(key, start, end)
        except S3Error as e:
            self.failed(e)
            raise StoreDown(REFUSED if e.refused_key else DOWN) from None
        self.worked()
        try:
            while True:
                try:
                    b = r.read(CHUNK)
                except (OSError, http.client.HTTPException) as e:      # IncompleteRead too: a cut-off answer
                    self.failed(S3Error(0, type(e).__name__))
                    raise StoreDown(DOWN) from None
                if not b:
                    return
                yield b
        finally:
            r.close()

    def reader(self, aid: str, start: Optional[int] = None, end: Optional[int] = None):
        """The bytes R2 keeps for `aid` (from `start` to `end`, inclusive), as chunks. The request is made now, so a
        bucket that doesn't answer is StoreDown here, before anything is sent on. None when R2 has no such id."""
        r = self._where(aid)
        if not r:
            return None
        if not self.bucket:
            raise StoreDown(DOWN)
        gen = self._chunks(r["key"], start, end)
        try:
            first = next(gen)
        except StopIteration:
            return iter(())

        def rest():
            yield first
            yield from gen
        return rest()

    # ------------------------------------------------------------ deleting
    def delete(self, aid: Optional[str]) -> bool:
        """`aid`'s bytes gone: its file here, its copy, and its object in R2 unless another id still uses the object."""
        if not aid:
            return False
        gone = _rm(self.path(aid))
        _rm(os.path.join(self.cache, aid))
        with self.lock:
            r = self._where(aid)
            if not r:
                return gone
            with self.store.tx() as c:
                c.execute("DELETE FROM blob_where WHERE aid=?", (aid,))
            if not self._key_in_use(r["key"]) and self.bucket:
                try:
                    self.bucket.delete(r["key"])
                except S3Error as e:                 # left behind: costs a little room, harms nothing
                    self.log(f"[relay] couldn't delete a file in R2 ({e.status or 'no answer'} {e.code})")
        return True

    # ------------------------------------------------------------ the cache of R2 files on disk
    def _to_cache(self, aid: str, src: str) -> None:
        """Bytes just sent to R2 stay here a while when there's room: what was just added is usually read at once."""
        try:
            size = os.path.getsize(src)
            if size <= CACHE_MB * 2**20 // 4 and self.room(size, None):
                self.trim(size)
                os.replace(src, os.path.join(self.cache, aid))
        except OSError:
            pass

    def trim(self, need: int = 0, older_than: float = 86400) -> int:
        """Copies used least lately go until the cache has room for `need` more within CACHE_MB; any older than
        `older_than` go too. Copies made or used in the last CACHE_FRESH seconds stay."""
        now, items = time.time(), []
        for name in os.listdir(self.cache) if os.path.isdir(self.cache) else []:
            p = os.path.join(self.cache, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            items.append((max(st.st_mtime, st.st_atime), st.st_size, p, name))
        items.sort()
        total, n = sum(s for _, s, _, _ in items), 0
        for t, s, p, name in items:
            if now - t < CACHE_FRESH:
                continue
            if total + need > CACHE_MB * 2**20 or now - t > older_than or name.startswith(".part-"):
                if _rm(p):
                    total -= s
                    n += 1
        return n

    # ------------------------------------------------------------ is it working
    def failed(self, e: S3Error) -> None:
        st = "refused" if e.refused_key else "no_bucket" if e.no_bucket else "down"
        self.state = {**self.state, "state": st, "at": self.now(), "code": e.code, "status": e.status}

    def worked(self) -> None:
        if self.state.get("state") != "working":
            self.state = {**self.state, "state": "working", "at": self.now(), "code": None, "status": None}

    def check(self) -> dict:
        """Put, read back and delete one tiny object under _hub_check/. The result is what the owner's status line says."""
        if not self.bucket:
            return self.state
        key = CHECK_PREFIX + secrets.token_hex(8)
        data = b"BouncingMoon checks that it can keep files here. " + secrets.token_hex(8).encode()
        put = False
        try:
            self.bucket.put(key, data)
            put = True
            got = self.bucket.get(key)
            with got:
                back = got.read()
            if back != data:
                raise S3Error(0, "Garbled", "The storage sent back different bytes")
        except S3Error as e:
            self.failed(e)
            self.log(f"[relay] R2 check failed: {e.status or 'no answer'} {e.code}".rstrip())
            return self.state
        except (OSError, http.client.HTTPException) as e:
            self.failed(S3Error(0, type(e).__name__))
            return self.state
        finally:
            if put:                                       # the check's object never stays behind
                try:
                    self.bucket.delete(key)
                except Exception:
                    pass
        self.state = {**self.state, "state": "working", "at": self.now(), "code": None, "status": None}
        return self.state

    def describe(self) -> Optional[dict]:
        """The owner's status line about where files live: {ok, title, detail}; None when R2 isn't set up at all."""
        st = self.state.get("state")
        name = self.bucket.name if self.bucket else ""
        meanwhile = "New files stay on this server meanwhile, while it has room."
        if st == "off":
            return None
        if st == "half":
            miss = self.state.get("missing") or []
            return {"ok": False, "title": "R2 is half set",
                    "detail": f"{', '.join(miss)} {'is' if len(miss) == 1 else 'are'} missing, so files stay on this server."}
        if st == "bad":
            return {"ok": False, "title": "R2 is set wrongly", "detail": f"{self.state.get('words')}. Files stay on this server."}
        if st == "checking":
            return {"ok": True, "title": f"Files go to R2 ({name}) · checking", "detail": "The hub is checking the bucket now."}
        if st == "working":
            kept = self.state.get("kept_here")
            return {"ok": True, "title": f"Files are kept in R2 ({name}) · working",
                    "detail": "New files go to R2. Files from before stay on this server until they're moved."
                    + (" R2 missed a file earlier, so that one stayed here." if kept else "")}
        if st == "refused":
            return {"ok": False, "title": "R2 is set but refuses the key",
                    "detail": f"Check R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY, and that the token may read and write "
                              f"{name}. {meanwhile}"}
        if st == "no_bucket":
            return {"ok": False, "title": f"R2 has no bucket called {name}", "detail": f"Check R2_BUCKET. {meanwhile}"}
        return {"ok": False, "title": "R2 didn't answer", "detail": f"The hub tries again every hour. {meanwhile}"}

    # ------------------------------------------------------------ moving files from before
    def on_disk(self) -> list:
        """(id, path, size) of every stored file whose bytes are on this disk."""
        out = []
        for d in sorted(os.listdir(self.dir)) if os.path.isdir(self.dir) else []:
            folder = os.path.join(self.dir, d)
            if not os.path.isdir(folder):
                continue
            for name in sorted(os.listdir(folder)):
                p = os.path.join(folder, name)
                if name.startswith(".") or name.endswith(".part") or not os.path.isfile(p):
                    continue
                out.append((name, p, os.path.getsize(p)))
        return out

    def _read_back(self, key: str) -> tuple:
        h, n = hashlib.sha256(), 0
        for chunk in self._chunks(key):
            h.update(chunk)
            n += len(chunk)
        return h.hexdigest(), n

    def move_to_r2(self, really: bool = False, say=print) -> dict:
        """Every file on this disk into R2. Without `really`, only counts. Each one is sent, read back from R2 and its
        sha256 checked before its copy here is deleted. A run that stops can be run again: it carries on. Any file whose
        bytes don't match stops the run, with nothing of that file deleted."""
        if not self.bucket:
            raise StoreDown("R2 isn't set up on this hub (R2_ENDPOINT, R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY).")
        items = self.on_disk()
        total = sum(s for _, _, s in items)
        out = {"files": len(items), "bytes": total, "moved": 0, "moved_bytes": 0, "really": really}
        if not really:
            return out
        if self.check().get("state") != "working":
            raise StoreDown((self.describe() or {}).get("title") or DOWN)
        for aid, p, size in items:
            r = self._where(aid)
            if r is None:
                sha = file_sha(p)[0]
                if SHA_RE.match(aid) and sha != aid:
                    raise Mismatch(f"{aid}: its bytes on this disk don't match its name, so it stays. Nothing after it moved.")
                key = key_for(sha)
                if not self._key_in_use(key):
                    try:
                        self._upload(key, p, size, sha)
                    except S3Error:
                        raise StoreDown(DOWN) from None
            else:                                    # sent by a run that stopped before deleting the copy here
                sha, key = r["sha256"], r["key"]
            got, n = self._read_back(key)
            if got != sha or n != size:
                raise Mismatch(f"{aid}: R2 sent back different bytes, so the copy here stays. Nothing after it moved.")
            with self.lock:
                self._record(aid, key, size, sha)
            os.remove(p)
            out["moved"] += 1
            out["moved_bytes"] += size
            say(f"moved {aid} ({size:,} bytes)")
        return out


# --------------------------------------------------------------------------- the owner's command
class _Disk:
    """Just the database and folders of a hub's data folder: the command runs beside a live hub without setting it up."""

    def __init__(self, data_dir: str):
        self.dir = data_dir
        self.blobs = os.path.join(data_dir, "blobs")
        self.tmp = os.path.join(data_dir, "tmp")
        self.db_path = os.path.join(data_dir, "relay.db")
        if not os.path.exists(self.db_path):
            raise SystemExit(f"No hub here: {self.db_path} doesn't exist. Set RELAY_DATA or pass --data.")
        os.makedirs(self.tmp, exist_ok=True)

    def _connect(self):
        c = sqlite3.connect(self.db_path, timeout=60)
        c.row_factory = sqlite3.Row
        return c

    @contextmanager
    def tx(self):
        c = self._connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    @contextmanager
    def ro(self):
        c = self._connect()
        try:
            yield c
        finally:
            c.close()


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} bytes"


def main(argv: list) -> int:
    usage = "usage: python -m relay.blobstore move-to-r2 [--really] [--data /data]"
    args, really, data = list(argv), False, os.environ.get("RELAY_DATA", "./relay-data")
    if not args or args.pop(0) != "move-to-r2":
        print(usage, file=sys.stderr)
        return 2
    while args:
        a = args.pop(0)
        if a == "--really":
            really = True
        elif a == "--data" and args:
            data = args.pop(0)
        else:
            print(usage, file=sys.stderr)
            return 2
    from . import files as files_mod
    disk = _Disk(data)
    bs = BlobStore.from_env(disk, room=lambda n, keep=None: files_mod.room(disk.dir, n, keep))
    if not bs.bucket:
        why = (bs.describe() or {}).get("detail") or "Set R2_ENDPOINT, R2_BUCKET, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY."
        print(f"R2 isn't set up on this hub. {why}", file=sys.stderr)
        return 1
    try:
        out = bs.move_to_r2(really=really)
    except (StoreDown, Mismatch) as e:
        print(str(e), file=sys.stderr)
        return 1
    if not really:
        print(f"{out['files']} files ({_size(out['bytes'])}) on this server would move to R2 ({bs.bucket.name}). "
              "Nothing was moved. Run it again with --really to move them.")
    else:
        print(f"Moved {out['moved']} files ({_size(out['moved_bytes'])}) to R2 ({bs.bucket.name}).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
