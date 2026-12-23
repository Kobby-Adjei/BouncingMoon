"""The model cache (modelcache.py): each model file reaches the run owner's Modal account once, kept by its sha256 in a
Modal Volume that every machine mounts read-only; later runs link it into data/models/ and the hub's disk isn't touched.

Modal here is a stand-in module (FakeModal) that runs each machine in a folder of this computer and keeps the Volume in
another; Hugging Face is served from this machine (test_data_models.Net). No test reaches the network."""
import contextlib
import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import types

import pytest

from relay import modelcache as MC
from relay import remote as RM
from relay import sandbox as SB
from relay.tests import test_data_models as TDM
from relay.tests.test_data_models import SHA, WEIGHTS, cloud, manifest, model_routes, net, row, run  # noqa: F401
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)

pytestmark = pytest.mark.real_downloads
W_SHA = hashlib.sha256(WEIGHTS).hexdigest()


# ---------------------------------------------------------------- a stand-in for the modal package
class NotFoundError(Exception):
    pass


class InvalidError(Exception):
    pass


class FakeVolume:
    def __init__(self, fake, name):
        self.fake, self.name = fake, name
        self.dir = os.path.join(fake.root, f"volume-{name}")
        os.makedirs(self.dir, exist_ok=True)

    def hydrate(self):
        if self.fake.down:
            raise ConnectionError("Modal's volume service didn't answer")
        return self

    def with_mount_options(self, *, read_only=None, sub_path=None):
        return types.SimpleNamespace(volume=self, read_only=bool(read_only), sub_path=sub_path)

    def listdir(self, path, recursive=False):
        if self.fake.listing_down:
            raise ConnectionError("listing failed")
        return [types.SimpleNamespace(path=n, size=os.path.getsize(os.path.join(self.dir, n))) for n in os.listdir(self.dir)]

    @contextlib.contextmanager
    def batch_upload(self, force=False):
        if self.fake.put_down:
            raise ConnectionError("upload refused")
        batch = types.SimpleNamespace(files=[])
        batch.put_file = lambda local, remote: batch.files.append((local, remote))
        yield batch
        for local, remote in batch.files:                  # committed when the batch closes, as Modal's is
            dest = os.path.join(self.dir, remote.lstrip("/"))
            if os.path.exists(dest) and not force:
                raise FileExistsError(remote)
            shutil.copyfile(local, dest)
            self.fake.volume_puts.append((remote, os.path.getsize(dest)))


class FakeSandbox:
    def __init__(self, fake, n, volumes):
        self.fake, self.object_id = fake, f"sb-{n}"
        self.root = os.path.join(fake.root, f"box-{n}")
        self.work = os.path.join(self.root, "work")
        os.makedirs(self.work)
        self.mounts = {path: (os.path.join(self.root, "mnt" + path.replace("/", "_")), m) for path, m in volumes.items()}
        self.reload_volumes()
        fs = types.SimpleNamespace()
        fs.make_directory = lambda p: os.makedirs(self.at(p), exist_ok=True)
        fs.write_text = lambda text, p: self._write(p, self.at(text).encode())    # a cell's own paths, as here too
        fs.write_bytes = lambda data, p: self._write(p, data)
        fs.copy_from_local = self._copy_from_local
        fs.read_text = lambda p: open(self.at(p)).read()
        fs.read_bytes = lambda p: open(self.at(p), "rb").read()
        fs.list_files = lambda p: [types.SimpleNamespace(name=n, path=f"{p}/{n}", size=os.path.getsize(os.path.join(self.at(p), n)),
                                                         type="FileType.FILE") for n in os.listdir(self.at(p))
                                   if os.path.isfile(os.path.join(self.at(p), n))]
        fs.remove = lambda p, recursive=False: shutil.rmtree(self.at(p)) if os.path.isdir(self.at(p)) else os.remove(self.at(p))
        self.filesystem = fs

    def at(self, path: str) -> str:
        """A path in the machine, as a path in its folder here."""
        def one(m):
            if m.group(0) == "/work":
                return self.work
            return self.mounts[m.group(0)][0]
        return re.sub("|".join(re.escape(p) for p in [*self.mounts, "/work"]), one, path)

    def _write(self, p, data):
        os.makedirs(os.path.dirname(self.at(p)), exist_ok=True)
        with open(self.at(p), "wb") as f:
            f.write(data)

    def _copy_from_local(self, local, p):
        os.makedirs(os.path.dirname(self.at(p)), exist_ok=True)
        shutil.copyfile(local, self.at(p))
        self.fake.box_puts.append((p, os.path.getsize(local)))

    def reload_volumes(self, timeout=55):
        """The machine's view of each Volume: as it is now, read-only when mounted so."""
        for here, m in self.mounts.values():
            if os.path.isdir(here):
                os.chmod(here, 0o755)
                shutil.rmtree(here)
            shutil.copytree(m.volume.dir, here)
            if m.read_only:
                for n in os.listdir(here):
                    os.chmod(os.path.join(here, n), stat.S_IRUSR | stat.S_IRGRP)
                os.chmod(here, stat.S_IRUSR | stat.S_IXUSR)

    def exec(self, *args, workdir="/work", env=None, timeout=None):
        args = list(args)
        if args[0] == "timeout":
            args = args[2:]
        if args[0] == "python":
            args[0] = sys.executable
        args = [self.at(a) for a in args]
        if args[-1].endswith("cell.py") and open(args[-1]).read() == SB.FREEZE:
            r = SB.LocalBox.run(object.__new__(SB.LocalBox), SB.FREEZE, 120)       # this interpreter's packages, once
            return types.SimpleNamespace(stdout=io.StringIO(r["stdout"]), stderr=io.StringIO(""), wait=lambda: 0)
        p = subprocess.run(args, cwd=self.at(workdir), capture_output=True, text=True, env={**os.environ, **(env or {})})
        return types.SimpleNamespace(stdout=io.StringIO(p.stdout), stderr=io.StringIO(p.stderr), wait=lambda: p.returncode)

    def terminate(self):
        pass

    def poll(self):
        return None


class FakeModal(types.ModuleType):
    def __init__(self, root):
        super().__init__("modal")
        self.root = root
        self.down = self.listing_down = self.put_down = self.mount_refused = False
        self.volumes, self.created, self.boxes = {}, [], []
        self.volume_puts, self.box_puts = [], []           # (path, bytes) uploaded to the Volume, and into machines
        self.exception = types.SimpleNamespace(NotFoundError=NotFoundError, InvalidError=InvalidError)
        self.Client = types.SimpleNamespace(from_credentials=lambda tid, secret: object())
        self.App = types.SimpleNamespace(lookup=lambda *a, **kw: object())
        image = types.SimpleNamespace(object_id="im-fake")
        image.apt_install = lambda *a: image
        image.pip_install = lambda *a: image
        self.Image = types.SimpleNamespace(debian_slim=lambda **kw: image, from_id=lambda i, client=None: image)
        self.Sandbox = types.SimpleNamespace(create=self._create, from_id=lambda i, client=None: next(b for b in self.boxes if b.object_id == i))
        self.Volume = types.SimpleNamespace(from_name=self._volume)

    def _volume(self, name, create_if_missing=False, client=None, **kw):
        if name not in self.volumes:
            assert create_if_missing
            self.volumes[name] = FakeVolume(self, name)
        return self.volumes[name]

    def _create(self, **kw):
        if kw.get("volumes") and self.mount_refused:
            raise NotFoundError("Volume not found")
        self.created.append(kw)
        sb = FakeSandbox(self, len(self.created), kw.get("volumes") or {})
        self.boxes.append(sb)
        return sb

    def cache_dir(self):
        (v,) = self.volumes.values()                       # the test's one notebook
        return v.dir

    def tidy(self):
        for b in self.boxes:
            for here, _ in b.mounts.values():
                if os.path.isdir(here):
                    os.chmod(here, 0o755)
                    for n in os.listdir(here):
                        os.chmod(os.path.join(here, n), 0o644)


@pytest.fixture
def modal(monkeypatch, tmp_path):
    fake = FakeModal(str(tmp_path / "modal"))
    os.makedirs(fake.root)
    monkeypatch.setitem(sys.modules, "modal", fake)
    yield fake
    fake.tidy()


@pytest.fixture
def written(monkeypatch):
    """Bytes the hub writes to its own disk to bring weights from Hugging Face (Files.local's streamed copies)."""
    seen = []
    real = RM.to_file

    def counting(ptr, out):
        n = real(ptr, out)
        seen.append(n)
        return n
    monkeypatch.setattr(RM, "to_file", counting)
    return seen


@pytest.fixture
def big(monkeypatch):
    """The test's 1,000-byte weights act as big ones: kept on Hugging Face, and never in the hub's small-copy cache."""
    monkeypatch.setattr(RM, "REMOTE_MIN", 500)
    monkeypatch.setattr(RM, "CACHE_FILE_MAX", 100)


READ = ("import hashlib, os\nd = 'data/models/acme--tiny-clap'\nprint(sorted(os.listdir(d)))\n"
        "w = os.path.join(d, 'model.safetensors')\n"
        "print('sha', hashlib.sha256(open(w, 'rb').read()).hexdigest(), 'link', os.path.islink(w))\n"
        "print('config', open(os.path.join(d, 'config.json')).read())")


def ready(c, app, kobby, labx, modal_box=True):
    cloud(c, kobby, labx)
    n = give(app, labx["id"], "claude", "Get CLAP.")
    app.state.hosted.call("claude", row(labx), "fetch_model", {"id": "acme/tiny-clap"}, n)
    if modal_box:
        app.state.cloud.Box = SB.ModalBox
    return n


def fresh_task(app, labx, what="Run it again."):
    return give(app, labx["id"], "claude", what)


def model_files(m):
    return [x for x in m["files"] if x.get("model")]


# ---------------------------------------------------------------- the first run puts each file in once; the next, nothing
def test_the_first_run_uploads_each_model_file_once_and_the_next_writes_and_uploads_nothing(board, net, big, modal, written):
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = ready(c, app, kobby, labx)
    r1 = run(app, labx, n, READ)
    assert "['config.json', 'model.safetensors', 'preprocessor_config.json']" in r1, r1
    assert f"sha {W_SHA} link True" in r1 and 'config {"model_type": "clap"}' in r1, r1
    assert sorted(p for p, _ in modal.volume_puts) == sorted(f"/{x['sha256']}" for x in model_files(manifest(app, r1)[1]))
    assert len(modal.volume_puts) == 3 and not [p for p, _ in modal.box_puts if "/models/" in p]   # in the Volume, not each machine
    assert sum(written) == len(WEIGHTS)                          # the weights crossed the hub's disk once, on their way up
    puts, writes = len(modal.volume_puts), len(written)
    for i in range(2):                                           # new tasks, new machines: the same models
        r = run(app, labx, fresh_task(app, labx), READ)
        assert f"sha {W_SHA} link True" in r, r
    assert len(modal.volume_puts) == puts and len(written) == writes      # nothing uploaded, nothing written on the hub
    assert not [p for p, _ in modal.box_puts if "/models/" in p]
    assert not any(x.startswith("work_remote_") for x in os.listdir(app.state.files.tmp))
    assert MC.READ_ONLY in r and "copied in from the hub" not in r, r     # only that the models are read-only


def test_the_cache_is_mounted_read_only_and_a_runs_code_cant_change_it(board, net, big, modal):
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = ready(c, app, kobby, labx)
    tamper = ("import os\nw = 'data/models/acme--tiny-clap/model.safetensors'\n"
              "for p, how in ((w, 'r+b'), ('/models-cache/" + W_SHA + "', 'r+b'), ('/models-cache/new', 'wb')):\n"
              "    try:\n        open(p, how).write(b'poison'); print('WROTE', p)\n"
              "    except OSError as e:\n        print('refused', type(e).__name__)\n")
    r = run(app, labx, n, tamper)
    mount = modal.created[-1]["volumes"][MC.MOUNT]
    assert mount.read_only is True and mount.volume.name == MC.volume_name(labx["id"])   # Modal holds it read-only in the mount
    if os.geteuid() != 0:                                        # the stand-in's read-only is file modes, which root ignores
        assert "WROTE" not in r and r.count("refused") == 3, r
    assert set(os.listdir(modal.cache_dir())) == {x["sha256"] for x in model_files(manifest(app, run(app, labx, n, READ))[1])}
    assert open(os.path.join(modal.cache_dir(), W_SHA), "rb").read() == WEIGHTS
    r2 = run(app, labx, fresh_task(app, labx), READ)             # the next run still reads the true bytes
    assert f"sha {W_SHA} link True" in r2, r2


def test_the_manifest_is_the_same_with_the_cache_as_without(board, net, big, modal):
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = ready(c, app, kobby, labx, modal_box=False)
    plain = manifest(app, run(app, labx, n, READ))[1]           # today's copy (LocalBox: no cache)
    app.state.cloud.Box = SB.ModalBox
    first = manifest(app, run(app, labx, fresh_task(app, labx), READ))[1]
    again = manifest(app, run(app, labx, fresh_task(app, labx), READ))[1]
    for m in (first, again):
        assert m["files"] == plain["files"] and m["models"] == plain["models"] and m["model_bytes"] == plain["model_bytes"]
        assert m.get("short") == plain.get("short") and m.get("left") == plain.get("left")
        assert set(m) == set(plain)


def test_run_again_takes_the_models_from_the_cache_by_their_hash(board, net, big, modal, written):
    import time
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = ready(c, app, kobby, labx)
    rid, _ = manifest(app, run(app, labx, n, READ))
    puts, writes = len(modal.volume_puts), len(written)
    x = c.post(f"/code-runs/{rid}/rerun", headers=H(kobby)).json()
    for _ in range(400):
        with app.state.store.ro() as cx:
            r = cx.execute("SELECT * FROM code_reruns WHERE id=?", (x["rerun"],)).fetchone()
        if r["status"] != "running":
            break
        time.sleep(0.05)
    assert r["status"] == "done" and r["same"] == 1, dict(r)
    assert len(modal.volume_puts) == puts and len(written) == writes


# ---------------------------------------------------------------- the cache down never fails a run
@pytest.mark.parametrize("how", ["down", "listing_down", "put_down", "mount_refused"])
def test_a_cache_that_errors_falls_back_to_the_copy_and_says_so(board, net, big, modal, written, how):
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = ready(c, app, kobby, labx)
    setattr(modal, how, True)
    r = run(app, labx, n, READ)
    assert "['config.json', 'model.safetensors', 'preprocessor_config.json']" in r and f"sha {W_SHA}" in r, r
    assert "copied in from the hub" in r, r
    assert sorted(p for p, _ in modal.box_puts if "/models/" in p) == [
        "/work/data/models/acme--tiny-clap/" + f for f in ("config.json", "model.safetensors", "preprocessor_config.json")]
    assert sum(written) == len(WEIGHTS) and not modal.volume_puts
    assert "Not in data/models/" not in r
    setattr(modal, how, False)                                   # back: the next run fills it, and the one after uses it
    run(app, labx, fresh_task(app, labx), READ)
    assert len(modal.volume_puts) == 3


def test_a_cached_file_that_doesnt_hash_right_is_never_used_and_is_put_right(board, net, big, modal):
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = ready(c, app, kobby, labx)
    run(app, labx, n, READ)
    with open(os.path.join(modal.cache_dir(), W_SHA), "wb") as f:    # changed in the Volume by something else in the account
        f.write(b"\x00" * len(WEIGHTS))
    r = run(app, labx, fresh_task(app, labx), READ)
    assert f"sha {W_SHA} link False" in r and "copied in from the hub" in r, r      # the hub's checked copy went in instead
    assert open(os.path.join(modal.cache_dir(), W_SHA), "rb").read() == WEIGHTS      # and the cache holds the right bytes again
    r2 = run(app, labx, fresh_task(app, labx), READ)
    assert f"sha {W_SHA} link True" in r2, r2


def test_a_new_commit_with_new_weights_brings_the_new_file(board, net, big, modal, written, monkeypatch):
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = ready(c, app, kobby, labx)
    run(app, labx, n, READ)
    new, NEW = "b" * 40, b"\x07\x08" * 500
    monkeypatch.setattr(TDM, "WEIGHTS", NEW)
    net.routes = model_routes(sha=new, config=b'{"model_type": "clap2"}')
    app.state.hosted.call("claude", row(labx), "fetch_model", {"id": "acme/tiny-clap"}, n)
    puts = len(modal.volume_puts)
    r = run(app, labx, fresh_task(app, labx), READ)
    assert f"sha {hashlib.sha256(NEW).hexdigest()} link True" in r and "clap2" in r, r
    assert {p for p, _ in modal.volume_puts[puts:]} == {"/" + hashlib.sha256(NEW).hexdigest(),
                                                       "/" + hashlib.sha256(b'{"model_type": "clap2"}').hexdigest()}
    _, m = manifest(app, r)
    assert m["models"]["acme--tiny-clap"]["commit"] == new
    r2 = run(app, labx, n, READ)                                 # the first machine, mid-task, gets the new commit too
    assert "clap2" in r2 and f"sha {hashlib.sha256(NEW).hexdigest()} link True" in r2, r2


def test_machines_that_arent_modals_copy_as_before(board, net, big, written):
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = ready(c, app, kobby, labx, modal_box=False)              # LocalBox: no cache, the copy it always made
    for task in (n, fresh_task(app, labx)):
        r = run(app, labx, task, READ)
        assert f"sha {W_SHA} link False" in r and "model cache" not in r, r
    assert sum(written) == 2 * len(WEIGHTS)                      # every run streams the weights through the hub's disk


# ---------------------------------------------------------------- the PR's numbers
def test_the_numbers_hub_disk_bytes_and_uploads_per_run(board, net, big, modal, written):
    """Per run, for the same models: before (today's copy, the cache unreachable) and after (the cache)."""
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = ready(c, app, kobby, labx)
    total = len(WEIGHTS)                                         # the weights the hub streams (its own small files aren't written)
    model_bytes = None

    def one(task):
        w, v, b = len(written), len(modal.volume_puts), len(modal.box_puts)
        out = run(app, labx, task, READ)
        nonlocal model_bytes
        model_bytes = manifest(app, out)[1]["model_bytes"]
        return sum(written[w:]), len(modal.volume_puts) - v + len([p for p, _ in modal.box_puts[b:] if "/models/" in p])
    modal.down = True
    before = [one(t) for t in (n, fresh_task(app, labx))]
    modal.down = False
    first = one(fresh_task(app, labx))
    after = [one(fresh_task(app, labx)) for _ in range(2)]
    assert before == [(total, 3), (total, 3)]                    # every run: the weights through the disk, every file uploaded
    assert first == (total, 3)                                   # the first with the cache: the same, once, into the Volume
    assert after == [(0, 0), (0, 0)]                             # every run after: nothing written, nothing uploaded
    print(f"\nmodel set {model_bytes} B: before {before}, first {first}, after {after}")


def test_each_notebook_has_its_own_volume_so_a_run_sees_only_its_notebooks_models():
    a, b = MC.volume_name("lab_0123456789"), MC.volume_name("lab_abcdefabcd")
    assert a != b and a.startswith(MC.NAME + "-") and re.fullmatch(r"[A-Za-z0-9_-]{1,63}", a)
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,63}", MC.volume_name("x/" * 80))


def test_a_half_done_link_is_cleared_before_the_copy_writes_through_it(tmp_path):
    """Linking that fails part-way: each file it gives up on is removed first, so the copy never writes into the mount."""
    calls = []

    class Box:
        cache = types.SimpleNamespace(held=lambda: {W_SHA}, refresh=lambda: None,
                                      link=lambda pairs: (_ for _ in ()).throw(RuntimeError("exec died")),
                                      put=lambda *a, **kw: None)
    src = tmp_path / "w"
    src.write_bytes(WEIGHTS)
    files = types.SimpleNamespace(local=lambda a: contextlib.nullcontext(str(src)))
    errors, note = MC.bring(Box(), files, [("models/m/w", "art", W_SHA)], lambda box, rel, p: calls.append(("put", rel)),
                            lambda box, rel: calls.append(("remove", rel)), log=lambda t: None)
    assert not errors and calls == [("remove", "models/m/w"), ("put", "models/m/w")]
    assert "copied in from the hub" in note and MC.READ_ONLY not in note
