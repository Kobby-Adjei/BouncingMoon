"""Model weights that stay on Hugging Face: the hub keeps a pointer, not the bytes.

fetch_model records each big weights file (Git LFS, at least REMOTE_MIN bytes) as a pointer: its repo, the commit it was
fetched at, its path, its size and the sha256 Hugging Face lists for it. A commit never changes, so that address always
names the same bytes. The file is a lab file like any other (same row, id and name); only its bytes live elsewhere.
Small files (config.json, tokenizer files) are still stored, as before: they cost little, the hub reads some of them
(inspect_data, the text of a document) and a run gets them without a round trip.

Whenever something needs a pointer's bytes (a cloud run's data/models/, a runner's download, inspect_data), they're
streamed from https://huggingface.co/{repo}/resolve/{commit}/{path}, a chunk at a time, hashed on the way. The last chunk
is held back until the whole file's size and sha256 match the record, so a reader never gets wrong bytes: on a mismatch
the stream stops short and the hub logs it. Only public files: no key is ever sent, and a gated or private model is
refused when it's fetched (research.py), as before.

Files already stored before this (the models fetched earlier) are turned into pointers only when the hub's owner asks:
    python -m relay.remote evict-models --data /data            # what it would free (nothing changes)
    python -m relay.remote evict-models --data /data --really   # does it
or POST /admin/evict-models (the owner; {"really": true} to do it). A file is evicted only when Hugging Face still lists it
at its recorded commit with the recorded sha256 and size, and the stored bytes hash to that sha256.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import socket
import sys
import time
import urllib.parse
from typing import Callable, Iterator, Optional

from . import datasources as DS
from . import literature as L

KIND = "remote"                      # an artifacts row whose bytes stay at their source (its meta's "remote" says where)
REMOTE_MIN = int(float(os.environ.get("RELAY_REMOTE_MIN_MB") or 1) * 2 ** 20)   # smaller files are still stored
CHUNK = 1 << 20                      # bytes read and passed on at a time
READ_SECONDS = 60                    # one connection or one read: longer and Hugging Face is taken as not answering
MIN_RATE = 256 * 1024                # a whole file must come at least this fast (bytes a second), plus a minute
_now = time.monotonic
CACHE_MAX = int(float(os.environ.get("RELAY_MODEL_CACHE_MB") or 200) * 2 ** 20)  # small pointers read in the hub, kept
CACHE_FILE_MAX = 50 * 2 ** 20        # a pointer bigger than this is never cached: streamed to a temporary copy instead
HOSTS = DS.HOSTS["huggingface"]
DOWN = "Hugging Face didn't answer; the run waits and tries again."
LOG: Callable = lambda s: print(s, flush=True)


class RemoteError(Exception):
    """A pointer's bytes couldn't be had. `down`: Hugging Face didn't answer (worth trying again later)."""
    def __init__(self, msg: str, down: bool = False):
        super().__init__(msg)
        self.down = down


def resolve_url(repo: str, commit: str, path: str) -> str:
    return f"https://huggingface.co/{repo}/resolve/{commit}/{urllib.parse.quote(path, safe='/')}"


def make(repo: str, commit: str, path: str, size: int, sha256: str) -> dict:
    """A pointer, checked: a public model id, a full commit, a path BouncingMoon recreates, a size and a sha256."""
    ptr = {"source": "huggingface", "repo": repo, "commit": commit, "path": path, "size": size, "sha256": str(sha256).lower()}
    if not valid(ptr):
        raise RemoteError("That file can't be kept as a pointer: its model, commit, path, size or sha256 isn't known.")
    return ptr


def valid(ptr) -> bool:
    return (isinstance(ptr, dict) and ptr.get("source") == "huggingface" and bool(DS.REPO_RE.match(str(ptr.get("repo") or "")))
            and ".." not in str(ptr.get("repo")) and bool(re.fullmatch(r"[0-9a-f]{40}", str(ptr.get("commit") or "")))
            and DS.safe_path(str(ptr.get("path") or "")) and isinstance(ptr.get("size"), int) and ptr["size"] >= 0
            and bool(re.fullmatch(r"[0-9a-f]{64}", str(ptr.get("sha256") or ""))))


def of_meta(meta) -> Optional[dict]:
    """The pointer an artifacts row's meta holds, or None."""
    try:
        m = json.loads(meta or "{}") if isinstance(meta, (str, bytes)) else (meta or {})
    except ValueError:
        return None
    ptr = m.get("remote") if isinstance(m, dict) else None
    return ptr if valid(ptr) else None


def url_of(ptr: dict) -> str:
    return resolve_url(ptr["repo"], ptr["commit"], ptr["path"])


def _open_source(url: str):
    """The open response for a public Hugging Face address (redirects to its CDN followed, every hop on its servers)."""
    return L._open(url, False, socket.getaddrinfo, "*/*", READ_SECONDS, hosts=HOSTS)


SOURCE: Callable = _open_source      # tests replace it: no test reaches the network


def _words(ptr: dict) -> str:
    return f"{ptr['path']} of {ptr['repo']} at commit {ptr['commit'][:12]}"


def open_stream(ptr: dict) -> Iterator[bytes]:
    """The pointer's bytes, a chunk at a time, once Hugging Face has answered (so a caller learns it's down before it
    starts a reply). Never more than the recorded size; the last chunk comes only after the size and sha256 match."""
    try:
        r = SOURCE(url_of(ptr))
    except L.FetchError as e:
        if e.code in (401, 403, 404, 410):
            raise RemoteError(f"Hugging Face no longer serves {_words(ptr)} (it answered {e.code}).") from None
        raise RemoteError(DOWN, down=True) from None
    except (OSError, http.client.HTTPException):
        raise RemoteError(DOWN, down=True) from None
    return _chunks(r, ptr)


def _chunks(r, ptr: dict) -> Iterator[bytes]:
    h, n, held = hashlib.sha256(), 0, None
    deadline = _now() + 60 + ptr["size"] / MIN_RATE     # a trickle can't hold a worker for ever
    try:
        read = getattr(r, "read1", None) or r.read
        while True:
            try:
                chunk = read(CHUNK)
            except (OSError, http.client.HTTPException, socket.timeout):
                raise RemoteError(f"Hugging Face stopped sending {_words(ptr)} part-way; the run waits and tries again.",
                                  down=True) from None
            if not chunk:
                break
            if _now() > deadline:
                raise RemoteError(f"Hugging Face is sending {_words(ptr)} too slowly; the run waits and tries again.",
                                  down=True)
            n += len(chunk)
            if n > ptr["size"]:
                LOG(f"[relay] remote: {_words(ptr)} is longer than the {ptr['size']:,} bytes recorded; stopped")
                raise RemoteError(f"{_words(ptr)} from Hugging Face isn't the file recorded (it's longer), so it wasn't used.")
            h.update(chunk)
            if held is not None:
                yield held
            held = chunk
        if n != ptr["size"] or h.hexdigest() != ptr["sha256"]:
            LOG(f"[relay] remote: {_words(ptr)} came in as {n:,} bytes, sha256 {h.hexdigest()[:16]}…, not the recorded "
                f"{ptr['size']:,} bytes, sha256 {ptr['sha256'][:16]}…; stopped before its last part")
            raise RemoteError(f"{_words(ptr)} from Hugging Face isn't the file recorded (its "
                              f"{'size' if n != ptr['size'] else 'sha256'} differs), so it wasn't used.")
        if held is not None:
            yield held
    finally:
        try:
            r.close()
        except Exception:
            pass


def to_file(ptr: dict, out) -> int:
    """The pointer's bytes into the open binary file `out`, checked. Bytes written."""
    n = 0
    for chunk in open_stream(ptr):
        out.write(chunk)
        n += len(chunk)
    return n


# ---------------------------------------------------------------- turning stored model files into pointers (the owner)
def _hf_listing(repo: str, commit: str, fetch: Callable) -> dict:
    """{path: (size, lfs sha256)} that Hugging Face lists for a model at a commit."""
    info = DS.model_info(repo, commit, fetch)
    if info["sha"] != commit:
        raise RemoteError(f"Hugging Face says {repo} at {commit[:12]} is commit {info['sha'][:12]}.")
    out = {}
    for s in info.get("siblings") or []:
        if isinstance(s, dict) and isinstance(s.get("rfilename"), str):
            lfs = s.get("lfs") or {}
            out[s["rfilename"]] = (s.get("size"), str(lfs.get("sha256") or "").lower())
    return out


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def stored_models(c) -> list:
    """Every stored file fetch_model brought in, with what's recorded about it: (artifact, repo, commit, path, sha256)."""
    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"file_sources", "media", "artifacts"} <= have:
        return []
    rows = c.execute("SELECT DISTINCT m.artifact, s.dataset, s.record, s.original, s.meta FROM file_sources s "
                     "JOIN media m ON m.id=s.file JOIN artifacts a ON a.id=m.artifact "
                     "WHERE s.source='huggingface-model' AND COALESCE(a.kind,'')!=?", (KIND,)).fetchall()
    out, seen = [], set()
    for r in rows:
        if r["artifact"] in seen:
            continue
        seen.add(r["artifact"])
        try:
            meta = json.loads(r["meta"] or "{}") or {}
        except ValueError:
            meta = {}
        out.append((r["artifact"], r["dataset"], r["record"], meta.get("path") or r["original"], str(meta.get("sha256") or "").lower()))
    return out


def evict(store, fetch: Callable, really: bool = False, log: Callable = LOG) -> dict:
    """Stored model files turned into pointers, their bytes freed: only with `really`; otherwise what it would do.
    A file is refused (kept) unless its repo and commit are recorded, Hugging Face still lists it at that commit with
    the same size and sha256, and the stored bytes hash to that sha256. Bytes shared by several imports (hard links)
    are freed only when every import of them is evicted. {files, bytes, refused: [{artifact, name, why}], evicted}."""
    with store.ro() as c:
        rows = stored_models(c)
        arts = {r["id"]: r for r in c.execute("SELECT id, name, size, meta, kind FROM artifacts WHERE id IN (%s)"
                                                % ",".join("?" * len(rows)), [x[0] for x in rows])} if rows else {}
    listings, ok, refused = {}, [], []
    for aid, repo, commit, path, sha in rows:
        a = arts.get(aid)
        name = (a["name"] if a else None) or aid
        blob = store.blob_path(aid)
        def no(why):
            refused.append({"artifact": aid, "name": name, "why": why})
        if not a or not os.path.exists(blob):
            continue                                             # nothing stored to free
        size = os.path.getsize(blob)
        if size < REMOTE_MIN:
            continue                                             # small files stay stored, as fetch_model keeps them
        if not repo or not re.fullmatch(r"[0-9a-f]{40}", str(commit or "")) or not path or not DS.safe_path(path):
            no("its model or commit isn't recorded")
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            no("no sha256 is recorded for it")
            continue
        key = (repo, commit)
        if key not in listings:
            try:
                listings[key] = _hf_listing(repo, commit, fetch)
            except (RemoteError, DS.SourceError, L.FetchError, ValueError, KeyError) as e:
                listings[key] = str(e)[:200] or "Hugging Face didn't answer"
        listing = listings[key]
        if isinstance(listing, str):
            no(f"Hugging Face couldn't confirm it ({listing})")
            continue
        hf = listing.get(path)
        if not hf:
            no(f"Hugging Face no longer lists {path} at commit {commit[:12]}")
            continue
        if hf[1] != sha or hf[0] != size:
            no("Hugging Face's size or sha256 for it differs from what's stored")
            continue
        if _file_sha256(blob) != sha:
            no("the stored bytes don't hash to the recorded sha256")
            continue
        try:
            ptr = make(repo, commit, path, size, sha)
        except RemoteError as e:
            no(str(e))
            continue
        ok.append((aid, ptr, blob))
    # bytes freed: a file's bytes go only when every name for them (hard links) goes
    inodes: dict = {}
    for aid, ptr, blob in ok:
        st = os.stat(blob)
        x = inodes.setdefault((st.st_dev, st.st_ino), [st.st_nlink, 0, st.st_size])
        x[1] += 1
    freed = sum(size for links, ours, size in inodes.values() if ours >= links)
    out = {"files": len(ok), "bytes": freed, "refused": refused, "evicted": 0, "really": bool(really)}
    if not really:
        return out
    for aid, ptr, blob in ok:
        with store.tx() as c:
            a = c.execute("SELECT meta, kind FROM artifacts WHERE id=?", (aid,)).fetchone()
            if not a or (a["kind"] or "") == KIND:
                continue
            try:
                meta = json.loads(a["meta"] or "{}") or {}
            except ValueError:
                meta = {}
            meta.update({"sha256": ptr["sha256"], "remote": ptr})
            c.execute("UPDATE artifacts SET kind=?, meta=? WHERE id=?", (KIND, json.dumps(meta), aid))
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='fetch_cache'").fetchone():
                c.execute("DELETE FROM fetch_cache WHERE artifact=?", (aid,))     # the shared cache no longer has the bytes
        try:                                                     # the record says pointer first: then the bytes go
            os.remove(blob)
        except OSError:
            pass
        out["evicted"] += 1
        log(f"[relay] remote: {aid} ({ptr['repo']}@{ptr['commit'][:12]} {ptr['path']}) is a pointer now")
    return out


def report_words(r: dict, how: str = "--really") -> str:
    """What an eviction did, or would do (`how`: what makes it real, where it was asked)."""
    size = DS.size_words(r["bytes"])
    one = r["evicted"] == 1
    head = (f"Turned {r['evicted']} stored model file{'' if one else 's'} into {'a pointer' if one else 'pointers'} to Hugging Face; "
            f"{size} freed." if r["really"] else
            f"{r['files']} stored model file{'s' if r['files'] != 1 else ''} can become pointers to Hugging Face, freeing {size}. "
            f"Nothing changed: ask again with {how} to do it.")
    if r["refused"]:
        head += f"\nKept {len(r['refused'])}:" + "".join(f"\n- {x['name']}: {x['why']}" for x in r["refused"][:40])
    return head


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m relay.remote")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("evict-models", help="turn stored Hugging Face model files into pointers (a dry run unless --really)")
    e.add_argument("--data", default=os.environ.get("RELAY_DATA", "/data"), help="the hub's data folder (/data on Railway)")
    e.add_argument("--really", action="store_true", help="do it: without this, only say what it would do")
    a = p.parse_args(argv)
    from .hub import Store
    store = Store(a.data)
    fetch = lambda url, accept="*/*", hosts=None, **kw: L.get(url, accept=accept, hosts=hosts, timeout=READ_SECONDS)
    print(report_words(evict(store, fetch, really=a.really)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
