"""Model weights stay on Hugging Face: fetch_model keeps a pointer (repo, commit, path, size, sha256) for each big weights
file instead of its bytes, and whatever needs them (a person's download, a runner's signed link, a cloud run's
data/models/, inspect_data) gets them streamed from Hugging Face at that commit, checked against the sha256 on the way.
Wrong bytes never reach a reader; a Hugging Face that doesn't answer says so in words; the data gate is unchanged; and the
owner can turn model files stored before this into pointers, refusing any whose bytes can't be fetched and checked again.

Hugging Face is served from this machine (test_data_models.Net): no test reaches the network."""
import hashlib
import json
import os

import pytest

from relay import files as F
from relay import remote as RM
from relay.tests.test_data_models import (SHA, WEIGHTS, Status, cloud, manifest, model_routes, net, row, run,  # noqa: F401
                                          wait_files)
from relay.tests.test_hosted import ADMIN, H
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)

pytestmark = pytest.mark.real_downloads
CDN = f"https://cas-bridge.xethub.hf.co/xet/{SHA}?*"
RESOLVE = f"https://huggingface.co/acme/tiny-clap/resolve/{SHA}/"
NAME = "acme--tiny-clap--model.safetensors"


@pytest.fixture
def small(monkeypatch):
    """Weights of 1,000 bytes count as big here (they'd be gigabytes for real)."""
    monkeypatch.setattr(RM, "REMOTE_MIN", 500)


def pinned(**kw):
    """The model's routes, its listing asked for by branch (fetch_model) and by commit (eviction) alike."""
    return {**model_routes(**kw), **model_routes(rev=SHA, **kw)}


def lab_files(c, kobby, labx):
    return {f["name"]: f for f in c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"]}


def artifact_of(app, mid):
    return app.state.files.row(mid)["artifact"]


def stored_anywhere(app, data: bytes, cache: bool = True) -> bool:
    return bool(where_stored(app, data, cache))


def where_stored(app, data: bytes, cache: bool = True) -> list:
    out = []
    for root, _, names in os.walk(app.state.store.dir):
        if not cache and os.path.relpath(root, app.state.store.dir).startswith("cache"):
            continue                                          # the small copies kept a while (remote.CACHE_MAX)
        for n in names:
            p = os.path.join(root, n)
            if os.path.getsize(p) == len(data) and open(p, "rb").read() == data:
                out.append(os.path.relpath(p, app.state.store.dir))
    return out


def fetch(app, labx, n, **args):
    return app.state.hosted.call("claude", row(labx), "fetch_model", {"id": "acme/tiny-clap", **args}, n)


def test_fetch_keeps_a_pointer_for_big_weights_and_stores_only_the_small_files(board, net, small):
    c, app, kobby, labx = board
    net.routes = model_routes()
    n = give(app, labx["id"], "claude", "Get CLAP.")
    said = fetch(app, labx, n)
    assert f"Model acme/tiny-clap at commit {SHA} (asked for main): 3 files" in said
    assert "1 weights file stays on Hugging Face at that commit" in said
    assert not net.hits("cas-bridge.xethub.hf.co") and not net.hits("/resolve/" + SHA + "/model.safetensors")   # no weights came in
    assert net.hits("config.json") and net.hits("preprocessor_config.json")                                # small files did
    wait_files(app)
    files = lab_files(c, kobby, labx)
    assert set(files) >= {NAME, "acme--tiny-clap--config.json", "acme--tiny-clap--preprocessor_config.json"}   # same names
    f = files[NAME]
    assert f["size"] == len(WEIGHTS) and f["status"] == "ready" and f["origin"].startswith(f"model acme/tiny-clap at commit {SHA[:12]}")
    aid = artifact_of(app, f["id"])
    assert app.state.files.blob(aid) is None and not stored_anywhere(app, WEIGHTS)
    ptr = app.state.files.pointer(aid)
    assert ptr == {"source": "huggingface", "repo": "acme/tiny-clap", "commit": SHA, "path": "model.safetensors",
                   "size": len(WEIGHTS), "sha256": hashlib.sha256(WEIGHTS).hexdigest()}
    assert app.state.files.sha(aid) == ptr["sha256"]                                  # the bytes it names, by hash, as before
    assert app.state.files.pointer(artifact_of(app, files["acme--tiny-clap--config.json"]["id"])) is None   # stored


def test_a_download_streams_the_exact_bytes_from_the_pinned_commit(board, net, small):
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    wait_files(app)
    mid = lab_files(c, kobby, labx)[NAME]["id"]
    net.calls.clear()
    r = c.get(f"/files/{mid}/original", headers=H(kobby))                             # a person's download
    assert r.status_code == 200 and r.content == WEIGHTS
    assert r.headers["content-length"] == str(len(WEIGHTS)) and r.headers["digest"].startswith("sha-256=")
    assert [x["url"] for x in net.calls][0] == RESOLVE + "model.safetensors"         # at the commit, never a branch
    assert all("authorization" not in {k.lower() for k in x["headers"]} for x in net.calls)   # public: no key goes with it
    link = app.state.files.link(mid).split("/m/", 1)[1]                              # a runner's signed link (cli.py)
    r = c.get(f"/m/{link}/original")
    assert r.status_code == 200 and r.content == WEIGHTS
    assert not stored_anywhere(app, WEIGHTS)                                          # nothing kept on the way
    r = c.get(f"/artifacts/{artifact_of(app, mid)}", headers=H(kobby))               # by its stored file's id, too
    assert r.status_code == 200 and r.content == WEIGHTS


def test_a_notebook_download_says_where_the_weights_are_instead_of_copying_them(board, net, small):
    import io
    import zipfile
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    wait_files(app)
    mid = lab_files(c, kobby, labx)[NAME]["id"]
    net.calls.clear()
    r = c.get(f"/labs/{labx['id']}/notebook.zip", headers=H(kobby))
    assert r.status_code == 200 and r.headers["x-relay-missing-files"] == "0"
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        files = {f["id"]: f for f in json.loads(z.read("files.json"))}
        assert all(z.read(n) != WEIGHTS for n in z.namelist())
    assert files[mid]["path"] is None and files[mid]["kept_at"] == {
        "url": RESOLVE + "model.safetensors", "sha256": hashlib.sha256(WEIGHTS).hexdigest(), "size": len(WEIGHTS)}
    assert not net.hits("model.safetensors")


def test_bytes_that_dont_hash_to_the_record_never_reach_the_reader(board, net, small, monkeypatch):
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    wait_files(app)
    mid = lab_files(c, kobby, labx)[NAME]["id"]
    ptr = app.state.files.pointer(artifact_of(app, mid))
    net.routes[CDN] = WEIGHTS[:-1] + b"\xff"                                          # same size, other bytes
    logged = []
    monkeypatch.setattr(RM, "LOG", logged.append)
    monkeypatch.setattr(RM, "CHUNK", 100)
    got = bytearray()
    with pytest.raises(RM.RemoteError, match="isn't the file recorded .its sha256 differs"):
        for chunk in RM.open_stream(ptr):
            got += chunk
    assert len(got) == len(WEIGHTS) - 100 and bytes(got) == WEIGHTS[:-100]           # the last part held back
    assert logged and "not the recorded" in logged[0]
    with pytest.raises(RM.RemoteError):                                               # a reply stops short, never completes
        c.get(f"/files/{mid}/original", headers=H(kobby))
    net.routes[CDN] = WEIGHTS + b"extra"                                              # longer than recorded
    with pytest.raises(RM.RemoteError, match="it's longer"):
        b"".join(RM.open_stream(ptr))
    with pytest.raises(RM.RemoteError):                                               # nor does a cloud run or inspect get them
        with app.state.files.local(artifact_of(app, mid)):
            pass
    assert not os.listdir(app.state.files.tmp) or not any(x.startswith("work_remote_") for x in os.listdir(app.state.files.tmp))


def test_hugging_face_not_answering_says_so_in_words(board, net, small):
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    wait_files(app)
    mid = lab_files(c, kobby, labx)[NAME]["id"]
    net.routes[RESOLVE + "model.safetensors"] = Status(503)
    r = c.get(f"/files/{mid}/original", headers=H(kobby))
    assert r.status_code == 503 and r.json()["detail"] == "Hugging Face didn't answer; the run waits and tries again."
    link = app.state.files.link(mid).split("/m/", 1)[1]
    assert c.get(f"/m/{link}/original").status_code == 409                          # the runner waits and asks again on 409
    net.routes[RESOLVE + "model.safetensors"] = Status(404)
    r = c.get(f"/files/{mid}/original", headers=H(kobby))
    assert r.status_code == 502 and "no longer serves model.safetensors of acme/tiny-clap at commit" in r.json()["detail"]
    def refused(url):
        raise OSError("connection refused")
    RM_SOURCE = RM.SOURCE
    try:
        RM.SOURCE = refused
        with pytest.raises(RM.RemoteError) as e:
            RM.open_stream(app.state.files.pointer(artifact_of(app, mid)))
        assert e.value.down and str(e.value) == RM.DOWN
    finally:
        RM.SOURCE = RM_SOURCE


def test_a_cloud_run_gets_the_weights_streamed_in_and_waits_when_hugging_face_is_down(board, net, small):
    c, app, kobby, labx = board
    net.routes = model_routes()
    cloud(c, kobby, labx)
    n = give(app, labx["id"], "claude", "Get CLAP.")
    fetch(app, labx, n)
    code = ("import hashlib, os\nd = 'data/models/acme--tiny-clap'\nprint(sorted(os.listdir(d)))\n"
            "print('sha', hashlib.sha256(open(os.path.join(d, 'model.safetensors'), 'rb').read()).hexdigest())")
    net.routes[RESOLVE + "model.safetensors"] = Status(503)
    r1 = run(app, labx, n, code)
    assert "acme--tiny-clap (Hugging Face didn't answer: the next cell that names it tries again)" in r1, r1
    net.routes = model_routes()
    r2 = run(app, labx, n, code)
    assert "['config.json', 'model.safetensors', 'preprocessor_config.json']" in r2 and f"sha {hashlib.sha256(WEIGHTS).hexdigest()}" in r2, r2
    _, m = manifest(app, r2)
    got = {x["name"]: x for x in m["files"] if x.get("model")}
    assert got["models/acme--tiny-clap/model.safetensors"]["sha256"] == hashlib.sha256(WEIGHTS).hexdigest()
    assert not any(x.startswith("work_remote_") for x in os.listdir(app.state.files.tmp))   # the copy it went through, gone
    assert not stored_anywhere(app, WEIGHTS, cache=False)                             # only the small copies' cache holds it


def test_run_again_checks_a_pointer_by_its_hash_and_streams_it_in_again(board, net, small):
    import time
    c, app, kobby, labx = board
    net.routes = model_routes()
    cloud(c, kobby, labx)
    n = give(app, labx["id"], "claude", "Get CLAP.")
    fetch(app, labx, n)
    r = run(app, labx, n, "import os\nprint('size', os.path.getsize('data/models/acme--tiny-clap/model.safetensors'))")
    assert f"size {len(WEIGHTS)}" in r
    rid, _ = manifest(app, r)

    def again():
        x = c.post(f"/code-runs/{rid}/rerun", headers=H(kobby)).json()
        for _ in range(200):
            with app.state.store.ro() as cx:
                row_ = cx.execute("SELECT * FROM code_reruns WHERE id=?", (x["rerun"],)).fetchone()
            if row_["status"] != "running":
                return row_
            time.sleep(0.05)
        raise AssertionError("still running")
    ok = again()
    assert ok["status"] == "done" and ok["same"] == 1, dict(ok)
    net.routes[RESOLVE + "model.safetensors"] = Status(503)
    folder = os.path.join(app.state.store.dir, "cache", "remote")                    # no small copy to fall back on
    for f in os.listdir(folder):
        os.remove(os.path.join(folder, f))
    down = again()
    assert down["status"] == "failed" and "Hugging Face didn't answer. Run it again in a few minutes." in down["stderr"]


def npy_routes():
    """A model with an LFS data file (embeddings.npy) inspect_data can read."""
    import io
    import numpy as np
    buf = io.BytesIO()
    np.save(buf, np.arange(300, dtype=np.float32))
    data = buf.getvalue()
    routes = model_routes(siblings_extra=[{"rfilename": "embeddings.npy", "size": len(data),
                                           "lfs": {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}}])
    routes[RESOLVE + "embeddings.npy"] = data
    return routes, data


def test_inspect_data_reads_a_pointer_and_the_data_gate_still_needs_its_check_and_source(board, net, small):
    c, app, kobby, labx = board
    routes, data = npy_routes()
    net.routes = routes
    n = give(app, labx["id"], "claude", "Get CLAP.")
    fetch(app, labx, n, files=["config.json", "embeddings.npy"])
    wait_files(app)
    mid = lab_files(c, kobby, labx)["acme--tiny-clap--embeddings.npy"]["id"]
    assert app.state.files.pointer(artifact_of(app, mid))
    from relay.experiments import ExperimentIn
    x = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="Use it", inputs=[mid],
                                                             code="print('METRIC name=acc value=1 seed=1 arm=a')"))
    dc = app.state.datachecks
    with app.state.store.ro() as cx:
        assert mid in dc.run_files(cx, labx["id"], x["id"])
        g = dc.gate(cx, labx["id"], [x["id"]])
    assert g["state"] == "waiting" and g["why"] == "unchecked"                        # not inspected: the gate waits
    said = app.state.hosted.call("claude", row(labx), "inspect_data", {"id": mid}, n)
    assert "Source: model acme/tiny-clap at commit" in said and "no content" not in said, said
    with app.state.store.ro() as cx:
        assert dc.checks_of(cx, labx["id"], mid)["kind"] == "file"
        assert dc.gate(cx, labx["id"], [x["id"]])["state"] == "pass"                  # checked, its source its repo@commit
    assert os.path.exists(os.path.join(app.state.store.dir, "cache", "remote", hashlib.sha256(data).hexdigest()))
    net.calls.clear()
    app.state.hosted.call("claude", row(labx), "inspect_data", {"id": mid}, n)
    assert not net.hits("embeddings.npy")                                             # the small copy kept a while, reused
    with app.state.store.tx() as cx:                                                  # its source forgotten: the gate waits
        cx.execute("DELETE FROM file_sources WHERE file=?", (mid,))
    with app.state.store.ro() as cx:
        g = dc.gate(cx, labx["id"], [x["id"]])
    assert g["state"] == "waiting" and g["why"] == "unknown_source"


def test_the_small_copies_stay_within_their_cap_oldest_out_first(board, net, small, monkeypatch):
    c, app, kobby, labx = board
    routes, data = npy_routes()
    net.routes = routes
    n = give(app, labx["id"], "claude", "Get CLAP.")
    fetch(app, labx, n, files=["config.json", "embeddings.npy", "model.safetensors"])
    wait_files(app)
    files = lab_files(c, kobby, labx)
    monkeypatch.setattr(RM, "CACHE_MAX", len(data) + 10)                              # room for one of the two
    for name in ("acme--tiny-clap--embeddings.npy", NAME):
        with app.state.files.local(artifact_of(app, files[name]["id"])) as p:
            assert open(p, "rb").read() == (data if name.endswith(".npy") else WEIGHTS)
    folder = os.path.join(app.state.store.dir, "cache", "remote")
    assert os.listdir(folder) == [hashlib.sha256(WEIGHTS).hexdigest()]               # the older one made room
    monkeypatch.setattr(F, "room", lambda *a, **k: False)                             # a full disk: nothing new is kept
    for f in os.listdir(folder):
        os.remove(os.path.join(folder, f))
    with pytest.raises(F.FileError, match="nearly full"):
        with app.state.files.local(artifact_of(app, files[NAME]["id"])):
            pass


def test_the_owner_turns_stored_model_files_into_pointers_only_when_asked_and_only_checkable_ones(board, net, monkeypatch):
    c, app, kobby, labx = board
    net.routes = pinned()
    n = give(app, labx["id"], "claude", "Get CLAP.")
    fetch(app, labx, n)                                                               # before: 1,000 bytes are "small", stored
    wait_files(app)
    mid = lab_files(c, kobby, labx)[NAME]["id"]
    aid = artifact_of(app, mid)
    blob = app.state.files.blob(aid)
    assert blob and stored_anywhere(app, WEIGHTS)
    monkeypatch.setattr(RM, "REMOTE_MIN", 500)                                        # now they count as big
    assert c.post("/admin/evict-models", headers=H(kobby), json={}).status_code == 200      # the owner, a dry run
    r = c.post("/admin/evict-models", headers=H(ADMIN), json={}).json()
    assert r["files"] == 1 and r["bytes"] == len(WEIGHTS) and r["evicted"] == 0 and not r["refused"]
    assert "can become pointers to Hugging Face, freeing" in r["words"] and "Nothing changed" in r["words"]
    assert os.path.exists(blob)                                                       # a dry run changes nothing
    bot = c.post("/agents", headers=H(ADMIN), json={"handle": "someone"}).json()["token"]
    assert c.post("/admin/evict-models", headers=H(bot), json={"really": True}).status_code == 403      # only the owner
    r = c.post("/admin/evict-models", headers=H(ADMIN), json={"really": True}).json()
    assert r["evicted"] == 1 and "Turned 1 stored model file into a pointer to Hugging Face" in r["words"]
    # gone from the store (these test weights happen to be valid UTF-8, so the hub also kept them as a document's text
    # when they came in; real weights have zero bytes and never are)
    assert not os.path.exists(blob) and not [p for p in where_stored(app, WEIGHTS) if "/im/imp_" in p]
    assert app.state.files.pointer(aid)["sha256"] == hashlib.sha256(WEIGHTS).hexdigest()
    assert c.get(f"/files/{mid}/original", headers=H(kobby)).content == WEIGHTS       # the same file, from Hugging Face
    again = c.post("/admin/evict-models", headers=H(ADMIN), json={"really": True}).json()
    assert again["files"] == 0 and again["evicted"] == 0                              # done once


def test_eviction_refuses_files_it_cant_fetch_and_check_again_and_counts_shared_bytes_once(board, net, monkeypatch):
    c, app, kobby, labx = board
    net.routes = pinned()
    n = give(app, labx["id"], "claude", "Get CLAP.")
    fetch(app, labx, n)
    fetch(app, labx, n)                                                               # a second import of the same bytes (cache)
    wait_files(app)
    monkeypatch.setattr(RM, "REMOTE_MIN", 500)
    store, f = app.state.store, app.state.research.fetch
    r = RM.evict(store, f)
    assert r["files"] == 2 and r["bytes"] == len(WEIGHTS)                             # one set of bytes, two names for it
    # Hugging Face lists other bytes at that commit now: kept
    other = pinned(sha256="c" * 64)
    net.routes = other
    r = RM.evict(store, f)
    assert r["files"] == 0 and len(r["refused"]) == 2 and all("differs" in x["why"] for x in r["refused"])
    # Hugging Face doesn't answer: kept
    net.routes = {}
    r = RM.evict(store, f, really=True)
    assert r["evicted"] == 0 and all("couldn't confirm" in x["why"] for x in r["refused"])
    net.routes = pinned()
    with store.tx() as cx:                                                            # one has no commit recorded: kept
        first = cx.execute("SELECT s.file FROM file_sources s WHERE s.original='model.safetensors' ORDER BY s.at LIMIT 1").fetchone()[0]
        cx.execute("UPDATE file_sources SET record=NULL WHERE file=?", (first,))
    r = RM.evict(store, f, really=True)
    assert r["evicted"] == 1 and r["bytes"] == 0 and [x["why"] for x in r["refused"]] == ["its model or commit isn't recorded"]
    kept = app.state.files.blob(artifact_of(app, first))
    assert kept and open(kept, "rb").read() == WEIGHTS                                # the kept one still holds the bytes
    # stored bytes that don't hash to the record: kept
    with store.tx() as cx:
        cx.execute("UPDATE file_sources SET record=? WHERE file=?", (SHA, first))
    path = app.state.files.blob(artifact_of(app, first))
    os.chmod(path, 0o644)
    open(path, "wb").write(WEIGHTS[:-1] + b"\x00")
    r = RM.evict(store, f, really=True)
    assert r["evicted"] == 0 and [x["why"] for x in r["refused"]] == ["the stored bytes don't hash to the recorded sha256"]


def test_the_owners_storage_line_says_how_much_is_model_weights(board, net, small):
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    checks = {x["id"]: x for x in c.get("/me/health", headers=H(kobby)).json()["checks"]}
    assert "1000 bytes of weights stay on Hugging Face" in checks["storage"]["detail"]
    assert "model weights stored here" in checks["storage"]["detail"]                 # the small files are still stored


def test_backups_hold_no_model_bytes(board, net, small):
    import zipfile
    from relay import backup
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    out = os.path.join(app.state.store.tmp, "b.zip")
    backup.make_zip(app.state.store.dir, out)
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        assert "relay.db" in names and all(not n.startswith(("blobs/", "cache/")) for n in names)
        assert all(z.read(n) != WEIGHTS for n in names)


def test_a_pointer_needs_a_full_commit_a_safe_path_and_a_sha256():
    good = dict(repo="acme/tiny-clap", commit=SHA, path="model.safetensors", size=3, sha256="a" * 64)
    assert RM.make(**good)["sha256"] == "a" * 64
    for bad in ({"commit": "main"}, {"path": "../x"}, {"sha256": "nope"}, {"repo": "a/b/c"}, {"size": -1}):
        with pytest.raises(RM.RemoteError):
            RM.make(**{**good, **bad})
    assert RM.of_meta(json.dumps({"remote": {**good, "source": "huggingface"}})) and not RM.of_meta("{}")
    assert RM.url_of({**good, "path": "sub dir/m.bin"}) == f"https://huggingface.co/acme/tiny-clap/resolve/{SHA}/sub%20dir/m.bin"


def test_a_kept_copy_changed_on_disk_is_fetched_again_not_used(board, net, small):
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    wait_files(app)
    art = artifact_of(app, lab_files(c, kobby, labx)[NAME]["id"])
    with app.state.files.local(art) as p:
        assert open(p, "rb").read() == WEIGHTS
    kept = os.path.join(app.state.store.dir, "cache", "remote", hashlib.sha256(WEIGHTS).hexdigest())
    with open(kept, "r+b") as f:                                                      # same size, other bytes
        f.write(b"\x00" * 8)
    with app.state.files.local(art) as p:
        assert open(p, "rb").read() == WEIGHTS                                        # checked, dropped, fetched again


def test_copies_written_at_once_count_together_against_the_room(board, net, small, monkeypatch):
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    wait_files(app)
    art = artifact_of(app, lab_files(c, kobby, labx)[NAME]["id"])
    asked = []
    monkeypatch.setattr(F, "room", lambda path, n, keep=None: asked.append(n) or True)
    app.state.files._writing = 10 ** 6                                                # another copy is being written
    with app.state.files.local(art):
        pass
    assert asked and asked[0] >= len(WEIGHTS) + 10 ** 6
    assert app.state.files._writing == 10 ** 6                                        # this one's share given back


def test_a_trickle_is_cut_off_by_a_whole_file_deadline(board, net, small, monkeypatch):
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    wait_files(app)
    ptr = app.state.files.pointer(artifact_of(app, lab_files(c, kobby, labx)[NAME]["id"]))
    monkeypatch.setattr(RM, "CHUNK", 100)
    clock = iter(range(0, 10 ** 6, 1000))                                             # each read seems 1000 s later
    monkeypatch.setattr(RM, "_now", lambda: next(clock))
    with pytest.raises(RM.RemoteError, match="too slowly"):
        b"".join(RM.open_stream(ptr))


def test_a_stored_file_being_read_survives_an_eviction_meanwhile(board, net, small):
    c, app, kobby, labx = board
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    wait_files(app)
    files = lab_files(c, kobby, labx)
    small_one = next(n for n in files if n != NAME)                                   # stored on the hub
    art = artifact_of(app, files[small_one]["id"])
    path = app.state.files.blob(art)
    want = open(path, "rb").read()
    with app.state.files.local(art) as p:
        assert p != path
        os.remove(path)                                                               # evicted while the run copies it
        assert open(p, "rb").read() == want


@pytest.fixture
def r2(monkeypatch):
    """Files kept in R2 (test_files_r2.FakeR2), set before the hub starts."""
    from relay.tests.test_files_r2 import FakeR2, r2_env
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    return fake


def test_with_r2_the_small_files_go_to_the_bucket_and_the_weights_stay_on_hugging_face(r2, board, net, small):
    c, app, kobby, labx = board
    assert app.state.files.blobs.bucket                                              # R2 is on for this hub
    net.routes = model_routes()
    fetch(app, labx, give(app, labx["id"], "claude", "Get CLAP."))
    wait_files(app)
    files = lab_files(c, kobby, labx)
    weights, config = files[NAME], files["acme--tiny-clap--config.json"]
    assert app.state.files.blobs.where(artifact_of(app, config["id"])) == "r2"        # a small file: in the bucket
    assert app.state.files.pointer(artifact_of(app, weights["id"]))                   # the weights: a pointer
    assert all(v != WEIGHTS for v in r2.objects.values()) and not stored_anywhere(app, WEIGHTS)
    r = c.get(f"/files/{weights['id']}/original", headers=H(kobby))                   # streamed from Hugging Face
    assert r.status_code == 200 and r.content == WEIGHTS
    r = c.get(f"/artifacts/{artifact_of(app, weights['id'])}", headers=H(kobby))
    assert r.status_code == 200 and r.content == WEIGHTS
    link = app.state.files.link(weights["id"]).split("/m/", 1)[1]
    assert c.get(f"/m/{link}/original").content == WEIGHTS
    r = c.get(f"/files/{config['id']}/original", headers=H(kobby))                    # streamed from R2
    assert r.status_code == 200 and len(r.content) == config["size"] and r.content in r2.objects.values()
