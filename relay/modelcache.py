"""Model weights for cloud runs, kept once per Modal account in a Modal Volume and named by their sha256.

Before this, every GPU run copied each model it named from the hub: weights kept on Hugging Face were streamed to a
temporary copy on the hub's disk, checked, uploaded into the machine and deleted (about 1.3 GB written and 1.3 GB
uploaded for Pythia-160m and Qwen2.5-Coder-0.5B, run after run). Now each file goes up once, into the Volume
`relay-models-<notebook>` in the run owner's own Modal account, at /<sha256>; later runs find it there and the hub's disk isn't
touched.

Modal's own Volume does the keeping (reuse before building): the hub puts files in with `batch_upload`, and every
machine mounts the Volume read-only (`with_mount_options(read_only=True)`, which Modal enforces in the mount itself), so
a run's code can't write into, or poison, what later runs read. Inside the machine data/models/<folder>/<path> is a
symlink to /models-cache/<sha256>, made only after the machine hashes the file and it matches: what a run reads is the
file its manifest names, as when the hub checked every byte on the way in.

Machines that aren't Modal's (LocalBox in tests, Lambda, Hugging Face Jobs) have no `cache` and copy as before. A
Volume that can't be reached, or a file that isn't in it or doesn't match, is copied as before too, and the run's notes
say so: the cache never fails a run."""
import json
import re
from typing import Callable, Optional

NAME = "relay-models"                 # the Volumes' names begin so: one per notebook, in the account that runs it
MOUNT = "/models-cache"               # where every Modal machine has it, read-only
SHA_RE = re.compile(r"[0-9a-f]{64}\Z")
LINK_BATCH = 200                      # files linked per command in the machine (keeps its arguments short)
LINK_SECONDS = 600                    # one batch's hashing and linking, at most
READ_ONLY = ("The models in data/models/ are read-only (they come from the model cache): save changed weights elsewhere, "
             "such as /work/out.")


def volume_name(lab_id: str) -> str:
    """The notebook's own Volume. One per notebook, not one per account: a machine sees every file in the Volume it
    mounts, and a notebook's runs may see only that notebook's models, as before."""
    return f"{NAME}-{re.sub(r'[^A-Za-z0-9_-]', '-', str(lab_id))}"[:63]

# Run inside the machine: each (data path, sha256) is linked to the cached file only if the file hashes to it. Prints
# {path: why} for those that weren't (missing, bad, or an error's name).
LINK = r"""import hashlib, json, os, sys
from concurrent.futures import ThreadPoolExecutor
pairs, root, data = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3]
def one(p):
    rel, sha = p
    src = os.path.join(root, sha)
    try:
        h = hashlib.sha256()
        with open(src, "rb") as f:
            for b in iter(lambda: f.read(1 << 22), b""):
                h.update(b)
        if h.hexdigest() != sha:
            return rel, "bad"
        dst = os.path.join(data, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.lexists(dst):
            os.remove(dst)
        os.symlink(src, dst)
        return rel, None
    except FileNotFoundError:
        return rel, "missing"
    except Exception as e:
        return rel, type(e).__name__
with ThreadPoolExecutor(8) as ex:
    out = {rel: why for rel, why in ex.map(one, pairs) if why}
print(json.dumps(out))
"""


class Cache:
    """The Volume as one Modal machine has it: the hub's own (writable) handle to put files in, and the machine that
    mounts it read-only to link them from."""
    def __init__(self, volume, sb, data_dir: str):
        self.volume, self.sb, self.data_dir = volume, sb, data_dir

    def held(self) -> set:
        """The sha256 of every file in the Volume."""
        return {e.path.strip("/") for e in self.volume.listdir("/") if SHA_RE.match(e.path.strip("/"))}

    def put(self, path: str, sha: str, force: bool = False) -> None:
        """A checked file on the hub's disk into the Volume at /<sha>. One another run put there meanwhile is the same
        bytes (it's named by them): left as it is, unless `force` (one found not to match)."""
        try:
            with self.volume.batch_upload(force=force) as batch:
                batch.put_file(path, f"/{sha}")
        except FileExistsError:
            pass

    def refresh(self) -> None:
        """The machine sees what was put in since it started (a mount shows the Volume as it was until reloaded)."""
        self.sb.reload_volumes()

    def link(self, pairs: list) -> dict:
        """data/<rel> -> /models-cache/<sha> for each (rel, sha) whose cached file hashes right; {rel: why} for the rest."""
        out = {}
        for i in range(0, len(pairs), LINK_BATCH):
            part = pairs[i:i + LINK_BATCH]
            # -I, from /: nothing an earlier cell left in /work (a json.py, say) is imported in its place
            p = self.sb.exec("python", "-I", "-c", LINK, json.dumps(part), MOUNT, self.data_dir, workdir="/", timeout=LINK_SECONDS)
            text = p.stdout.read()
            if p.wait() != 0:
                raise RuntimeError(f"linking failed: {(p.stderr.read() or '')[-200:]}")
            out.update(json.loads(text.strip().splitlines()[-1]))
        return out


def bring(box, files, items: list, put_path: Callable, remove_path: Optional[Callable] = None, log: Callable = print) -> tuple:
    """Each (rel, artifact, sha256) into the box at data/<rel>: from the Volume when the box has one, else (and for
    anything the Volume can't give) copied from the hub as before. Returns ({rel: the error that kept it out}, a note for
    the run, or "")."""
    errors: dict = {}

    def copy(rel: str, artifact: str, clear: bool = False) -> None:
        try:
            if clear and remove_path:                # a link a half-done linking left: a copy would write through it
                remove_path(box, rel)
            with files.local(artifact) as path:
                put_path(box, rel, path)
        except Exception as e:
            errors[rel] = e

    cache: Optional[Cache] = getattr(box, "cache", None)
    if cache is None:
        for rel, artifact, _ in items:
            copy(rel, artifact)
        return errors, getattr(box, "cache_note", "") or ""
    usable = [(rel, a, sha) for rel, a, sha in items if SHA_RE.match(sha or "")]
    for rel, a, sha in items:
        if not SHA_RE.match(sha or ""):
            copy(rel, a)
    try:
        have = cache.held()
    except Exception as e:
        log(f"[relay] model cache unreachable: {type(e).__name__}: {str(e)[:160]}")
        for rel, a, _ in usable:
            copy(rel, a)
        return errors, "The model cache couldn't be reached, so the models were copied in from the hub."
    added, done, broke = set(), set(), None
    for rel, a, sha in usable:                       # each file not yet kept: fetched (and checked) once, put in once
        if sha in have or sha in added:
            continue
        if broke:
            copy(rel, a)
            done.add(rel)
            continue
        try:
            with files.local(a) as path:
                try:
                    cache.put(path, sha)
                    added.add(sha)
                except Exception as e:               # the Volume refused it: this file goes in as before, from this copy
                    broke = e
                    log(f"[relay] couldn't put {rel} in the model cache: {type(e).__name__}: {str(e)[:160]}")
                    put_path(box, rel, path)
                    done.add(rel)
        except Exception as e:
            errors[rel] = e
            done.add(rel)

    def refresh() -> bool:
        try:
            cache.refresh()
            return True
        except Exception as e:                       # the machine can't see them yet: they're copied, below
            log(f"[relay] model cache not reloaded in the machine: {type(e).__name__}: {str(e)[:160]}")
            return False

    def link(pairs: list) -> dict:
        try:
            return cache.link(pairs)
        except Exception as e:
            log(f"[relay] couldn't link the model cache in the machine: {type(e).__name__}: {str(e)[:160]}")
            return {rel: "error" for rel, _ in pairs}
    fresh = refresh() if added else False
    pairs = [(rel, sha) for rel, _, sha in usable if rel not in done and (sha in have or sha in added)]
    missed = link(pairs)
    late = [(rel, sha) for rel, sha in pairs if missed.get(rel) == "missing"]
    if late and not fresh and refresh():             # a machine made before another run put them in: it looks again
        again = link(late)
        missed = {**{r: w for r, w in missed.items() if w != "missing"}, **again}
    of = {rel: (a, sha) for rel, a, sha in usable}
    for rel, why in missed.items():
        a, sha = of[rel]
        if why == "bad":                             # in the Volume but not those bytes: copied in, and put right
            try:
                if remove_path:
                    remove_path(box, rel)
                with files.local(a) as path:
                    put_path(box, rel, path)
                    try:
                        cache.put(path, sha, force=True)
                    except Exception:
                        pass
            except Exception as e:
                errors[rel] = e
        else:
            copy(rel, a, clear=True)
    linked = any(rel not in missed for rel, _ in pairs)
    note = " ".join(x for x in ("The model cache couldn't give every file, so those were copied in from the hub."
                                if broke or missed else "", READ_ONLY if linked else "") if x)
    return errors, note
