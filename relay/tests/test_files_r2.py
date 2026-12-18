"""Files kept in R2: new bytes go to the bucket when it's set up, files from before stay readable on disk, downloads
stream through the hub at the same addresses, and the owner sees in plain words whether it works. All against an
S3 bucket faked in memory that checks every signature and body hash as R2 does: no network, no real keys."""
import datetime
import hashlib
import io
import os
import re
import threading
import time
import urllib.error
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from relay import blobstore as B
from relay import files as M
from relay import s3
from relay.hub import create_app

ADMIN = "admin-test-token"
KID, SECRET, BUCKET = "test-key-id", "test-secret-never-shown", "bm-files"
ENDPOINT = "https://acct.r2.cloudflarestorage.com"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


# --------------------------------------------------------------------------- a bucket in memory
class Answer(io.BytesIO):
    def __init__(self, body=b"", status=200, headers=None):
        super().__init__(body)
        self.status, self.headers = status, dict(headers or {})


class FakeR2:
    """S3's rules where they matter here: signed requests (SigV4, by the one key it knows), each body's sha256 checked
    against what was signed, parts invisible until the upload completes, Range. `down`: no answer at all."""

    def __init__(self, bucket=BUCKET, kid=KID, secret=SECRET):
        self.bucket, self.kid, self.secret = bucket, kid, secret
        self.objects, self.meta, self.uploads = {}, {}, {}
        self.down, self.garble, self.calls = False, None, []
        self.fail_get_after = None              # a number: GETs after that many fail (a connection lost partway)
        self.gets = 0
        self.lock = threading.Lock()

    def _err(self, req, code, s3code):
        raise urllib.error.HTTPError(req.full_url, code, s3code, {},
                                     io.BytesIO(f"<Error><Code>{s3code}</Code></Error>".encode()))

    def __call__(self, req, timeout=None):
        with self.lock:
            return self._handle(req)

    def _handle(self, req):
        if self.down:
            raise urllib.error.URLError("timed out")
        method = req.get_method()
        u = urllib.parse.urlsplit(req.full_url)
        q = dict(urllib.parse.parse_qsl(u.query, keep_blank_values=True))
        h = {k.lower(): v for k, v in req.header_items()}
        body = req.data or b""
        self.calls.append((method, urllib.parse.unquote(u.path), sorted(q)))
        auth = h.get("authorization", "")
        m = re.match(r"AWS4-HMAC-SHA256 Credential=([^/]+)/[^,]+, SignedHeaders=([^,]+), Signature=", auth)
        if not m or m.group(1) != self.kid:
            self._err(req, 403, "InvalidAccessKeyId")
        names = m.group(2).split(";")
        signed = {n: h[n] for n in names if n not in ("host", "x-amz-date", "x-amz-content-sha256")}
        when = datetime.datetime.strptime(h["x-amz-date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
        want = s3.sign(method, req.full_url, self.kid, self.secret, "auto", h["x-amz-content-sha256"], signed, now=when)
        if want["Authorization"] != auth:
            self._err(req, 403, "SignatureDoesNotMatch")
        if hashlib.sha256(body).hexdigest() != h["x-amz-content-sha256"]:
            self._err(req, 400, "XAmzContentSHA256Mismatch")
        parts = urllib.parse.unquote(u.path).lstrip("/").split("/", 1)
        if parts[0] != self.bucket:
            self._err(req, 404, "NoSuchBucket")
        key = parts[1] if len(parts) > 1 else ""
        if method == "POST" and "uploads" in q:
            uid = f"up{len(self.uploads) + 1}"
            self.uploads[uid] = {"key": key, "parts": {}, "meta": h.get("x-amz-meta-sha256")}
            return Answer(f"<InitiateMultipartUploadResult><UploadId>{uid}</UploadId></InitiateMultipartUploadResult>".encode())
        if method == "PUT" and "uploadId" in q:
            up = self.uploads.get(q["uploadId"]) or self._err(req, 404, "NoSuchUpload")
            up["parts"][int(q["partNumber"])] = body
            return Answer(b"", headers={"ETag": '"%s"' % hashlib.md5(body).hexdigest()})
        if method == "POST" and "uploadId" in q:
            up = self.uploads.pop(q["uploadId"], None) or self._err(req, 404, "NoSuchUpload")
            n = len(re.findall(rb"<PartNumber>", body))
            self.objects[up["key"]] = b"".join(up["parts"][i] for i in range(1, n + 1))
            self.meta[up["key"]] = up["meta"]
            return Answer(b"<CompleteMultipartUploadResult/>")
        if method == "DELETE" and "uploadId" in q:
            self.uploads.pop(q["uploadId"], None)
            return Answer(b"", 204)
        if method == "PUT":
            self.objects[key] = body
            self.meta[key] = h.get("x-amz-meta-sha256")
            return Answer(b"")
        if method == "HEAD":
            if key not in self.objects:
                self._err(req, 404, "NotFound")
            return Answer(b"", headers={"Content-Length": str(len(self.objects[key]))})
        if method == "GET":
            if key not in self.objects:
                self._err(req, 404, "NoSuchKey")
            self.gets += 1
            if self.fail_get_after is not None and self.gets > self.fail_get_after:
                raise urllib.error.URLError("connection reset")
            data = self.garble(key, self.objects[key]) if self.garble else self.objects[key]
            rng = re.fullmatch(r"bytes=(\d+)-(\d*)", h.get("range", ""))
            if rng:
                a = int(rng.group(1))
                b = int(rng.group(2)) if rng.group(2) else len(data) - 1
                return Answer(data[a:b + 1], 206)
            return Answer(data)
        if method == "DELETE":
            self.objects.pop(key, None)
            return Answer(b"", 204)
        self._err(req, 400, "NotImplemented")

    def blobs(self):
        return {k: v for k, v in self.objects.items() if k.startswith("blobs/")}


def r2_env(monkeypatch, fake, **over):
    env = {"R2_ENDPOINT": ENDPOINT, "R2_BUCKET": BUCKET, "R2_ACCESS_KEY_ID": KID, "R2_SECRET_ACCESS_KEY": SECRET, **over}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(B, "OPENER", fake)


def make_hub(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c = TestClient(app)
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(owner), json={"handle": "claude"}).json()["token"]
    return c, app, owner, claude


def upload(c, tok, data, name="data.bin"):
    r = c.post("/artifacts", headers=H(tok), params={"name": name}, content=data)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def forget_copies(app):
    bs = app.state.files.blobs
    for n in os.listdir(bs.cache):
        os.remove(os.path.join(bs.cache, n))


def health(c, owner):
    return {x["id"]: x for x in c.get("/me/health", headers=H(owner)).json()["checks"]}


# --------------------------------------------------------------------------- where new bytes go
def test_without_r2_files_stay_on_this_disk(tmp_path):
    c, app, owner, claude = make_hub(tmp_path)
    aid = upload(c, claude, b"plain bytes")
    assert os.path.exists(app.state.store.blob_path(aid))
    assert app.state.files.blobs.bucket is None and app.state.files.blobs.where(aid) == "disk"
    assert "files" not in health(c, owner)
    assert c.get(f"/artifacts/{aid}", headers=H(claude)).content == b"plain bytes"


def test_with_r2_new_files_go_to_the_bucket_and_download_the_same(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    data = os.urandom(5000)
    aid = upload(c, claude, data)
    assert aid == hashlib.sha256(data).hexdigest()
    assert not os.path.exists(app.state.store.blob_path(aid))                 # not on the volume
    assert fake.blobs() == {f"blobs/{aid[:2]}/{aid}": data} and fake.meta[f"blobs/{aid[:2]}/{aid}"] == aid
    forget_copies(app)
    r = c.get(f"/artifacts/{aid}", headers=H(claude))
    assert r.status_code == 200 and r.content == data and r.headers["content-length"] == "5000"
    assert 'filename="data.bin"' in r.headers["content-disposition"]
    # the same bytes again: stored once
    assert upload(c, claude, data, "again.bin") == aid and len(fake.blobs()) == 1


def test_a_runner_gets_a_files_bytes_by_the_same_signed_link(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    files = app.state.files
    data = b"\x00\x01binary input for a run\x00" * 300
    aid = upload(c, claude, data)
    m = files.from_artifact("claude", aid)
    forget_copies(app)
    assert files.run_once()                                       # the worker reads it from R2
    assert files.get(m["id"])["status"] == "ready"
    forget_copies(app)
    r = c.get(files.link(m["id"]) + "/original")
    assert r.status_code == 200 and r.content == data
    assert r.headers["digest"] == "sha-256=" + __import__("base64").b64encode(bytes.fromhex(aid)).decode()
    assert r.headers["content-length"] == str(len(data))
    r = c.get(f"/files/{m['id']}/original", headers=H(claude))
    assert r.content == data


def test_ranges_work_on_files_in_r2_as_on_disk(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    data = bytes(range(256)) * 4
    aid = upload(c, claude, data)
    forget_copies(app)
    r = c.get(f"/artifacts/{aid}", headers={**H(claude), "Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == data[10:20] and r.headers["content-range"] == f"bytes 10-19/{len(data)}"
    r = c.get(f"/artifacts/{aid}", headers={**H(claude), "Range": "bytes=-5"})
    assert r.status_code == 206 and r.content == data[-5:]
    r = c.get(f"/artifacts/{aid}", headers={**H(claude), "Range": "bytes=1000-"})
    assert r.status_code == 206 and r.content == data[1000:]
    assert c.get(f"/artifacts/{aid}", headers={**H(claude), "Range": "bytes=5000-"}).status_code == 416


def test_ranges_on_disk_are_what_r2_matches(tmp_path):
    c, app, owner, claude = make_hub(tmp_path)
    data = bytes(range(256)) * 4
    aid = upload(c, claude, data)
    r = c.get(f"/artifacts/{aid}", headers={**H(claude), "Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == data[10:20] and r.headers["content-range"] == f"bytes 10-19/{len(data)}"


def test_big_files_go_up_in_parts_that_count_only_when_whole(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    monkeypatch.setattr(B, "SINGLE_MAX", 1000)
    monkeypatch.setattr(B, "PART", 700)
    c, app, owner, claude = make_hub(tmp_path)
    data = os.urandom(3000)
    aid = upload(c, claude, data)
    assert sum(1 for m, _, q in fake.calls if m == "PUT" and "partNumber" in q) == 5
    assert fake.blobs() == {f"blobs/{aid[:2]}/{aid}": data} and not fake.uploads
    forget_copies(app)
    assert c.get(f"/artifacts/{aid}", headers=H(claude)).content == data


def test_bytes_that_dont_match_their_hash_are_refused_and_nothing_is_stored(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    bs = app.state.files.blobs
    src = tmp_path / "work.bin"
    src.write_bytes(b"what arrived")
    with pytest.raises(B.Mismatch):
        bs.put_file(hashlib.sha256(b"what was promised").hexdigest(), str(src))
    assert not src.exists() and not fake.blobs()
    monkeypatch.setattr(B, "SINGLE_MAX", 10)
    monkeypatch.setattr(B, "PART", 8)
    src.write_bytes(b"a longer body sent in parts")
    with pytest.raises(B.Mismatch):
        bs.put_file("imp_" + "0" * 32, str(src), sha=hashlib.sha256(b"something else").hexdigest())
    assert not fake.blobs() and not fake.uploads                    # the parts were thrown away
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM blob_where").fetchone()


# --------------------------------------------------------------------------- when R2 doesn't answer
def test_r2_down_reads_say_so_plainly(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    aid = upload(c, claude, b"kept far away")
    forget_copies(app)
    fake.down = True
    r = c.get(f"/artifacts/{aid}", headers=H(claude))
    assert r.status_code == 503 and r.json()["detail"] == "The file store didn't answer; try again in a minute."
    with pytest.raises(M.StoreDown):
        app.state.files.blob(aid)
    assert health(c, owner)["files"]["title"] == "R2 didn't answer"


def test_r2_down_on_upload_keeps_the_file_here_while_there_is_room(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    logged = []
    c, app, owner, claude = make_hub(tmp_path)
    app.state.files.blobs.log = logged.append
    fake.down = True
    aid = upload(c, claude, b"arrived while R2 was down")
    assert app.state.files.blobs.where(aid) == "disk"
    # a nearly full disk: room to pass bytes through, none to keep them, so the upload is refused in plain words
    monkeypatch.setattr(M, "disk", lambda path: (10 << 30, 100 << 30))
    r = c.post("/artifacts", headers=H(claude), params={"name": "b.bin"}, content=b"another one")
    assert r.status_code == 503 and "didn't answer" in r.json()["detail"]
    assert all(SECRET not in line and "Signature=" not in line for line in logged)


def test_a_full_volume_doesnt_stop_files_headed_to_r2(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "disk", lambda path: (10 << 30, 100 << 30))   # 10% free: under the 15% files keep free
    c, app, owner, claude = make_hub(tmp_path / "plain")
    assert c.post("/artifacts", headers=H(claude), params={"name": "a"}, content=b"x").status_code == 507
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path / "r2")
    aid = upload(c, claude, b"x")
    assert app.state.files.blobs.where(aid) == "r2"
    monkeypatch.setattr(M, "disk", lambda path: (2 << 30, 100 << 30))    # 2% free: no room even to pass through
    assert c.post("/artifacts", headers=H(claude), params={"name": "b"}, content=b"y").status_code == 507


# --------------------------------------------------------------------------- the owner's status line
@pytest.mark.parametrize("over,state,title", [
    ({}, "working", f"Files are kept in R2 ({BUCKET}) · working"),
    ({"R2_SECRET_ACCESS_KEY": "the-wrong-secret"}, "refused", "R2 is set but refuses the key"),
    ({"R2_ACCESS_KEY_ID": "someone-elses-key"}, "refused", "R2 is set but refuses the key"),
    ({"R2_BUCKET": "no-such-bucket"}, "no_bucket", "R2 has no bucket called no-such-bucket"),
])
def test_the_start_up_check_tells_the_owner_in_plain_words(tmp_path, monkeypatch, over, state, title):
    fake = FakeR2()
    r2_env(monkeypatch, fake, **over)
    c, app, owner, claude = make_hub(tmp_path)
    bs = app.state.files.blobs
    assert health(c, owner)["files"]["title"].endswith("· checking")
    assert bs.check()["state"] == state
    assert health(c, owner)["files"]["title"] == title
    assert not [k for k in fake.objects if k.startswith("_hub_check/")]        # the check leaves nothing behind


def test_the_check_runs_by_itself_at_start_up(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_R2_CHECK", "1")
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    for _ in range(100):
        if app.state.files.blobs.state["state"] != "checking":
            break
        time.sleep(0.02)
    assert app.state.files.blobs.state["state"] == "working"
    assert any(p.startswith(f"/{BUCKET}/_hub_check/") for m, p, _ in fake.calls if m == "PUT")


def test_half_set_r2_is_named_and_files_stay_here(tmp_path, monkeypatch):
    monkeypatch.setenv("R2_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("R2_BUCKET", BUCKET)
    c, app, owner, claude = make_hub(tmp_path)
    f = health(c, owner)["files"]
    assert f["ok"] is False and f["title"] == "R2 is half set"
    assert f["detail"] == "R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY are missing, so files stay on this server."
    aid = upload(c, claude, b"here")
    assert app.state.files.blobs.where(aid) == "disk"


def test_no_secret_is_ever_in_what_the_hub_says(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake, R2_SECRET_ACCESS_KEY="the-wrong-secret")
    logged = []
    c, app, owner, claude = make_hub(tmp_path)
    app.state.files.blobs.log = logged.append
    app.state.files.blobs.check()
    text = c.get("/me/health", headers=H(owner)).text + " ".join(logged) + repr(app.state.files.blobs.bucket)
    assert "the-wrong-secret" not in text and KID not in text and "Signature=" not in text


# --------------------------------------------------------------------------- reads: disk first, then R2
def test_files_from_before_stay_readable_with_nothing_moved(tmp_path, monkeypatch):
    c, app, owner, claude = make_hub(tmp_path)
    old = upload(c, claude, b"from before R2")
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    app2 = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c2 = TestClient(app2)
    new = upload(c2, claude, b"after R2")
    assert app2.state.files.blobs.where(old) == "disk" and app2.state.files.blobs.where(new) == "r2"
    forget_copies(app2)
    assert c2.get(f"/artifacts/{old}", headers=H(claude)).content == b"from before R2"
    assert c2.get(f"/artifacts/{new}", headers=H(claude)).content == b"after R2"
    assert list(fake.blobs()) == [f"blobs/{new[:2]}/{new}"]
    with open(app2.state.files.blob(new), "rb") as f:                   # code that needs a path gets a checked copy
        assert f.read() == b"after R2"


def test_a_copy_r2_sends_back_wrong_is_never_used(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    aid = upload(c, claude, b"the real bytes")
    forget_copies(app)
    fake.garble = lambda key, data: data[::-1]
    with pytest.raises(M.StoreDown):
        app.state.files.blob(aid)
    assert not os.listdir(app.state.files.blobs.cache)


def test_a_document_in_r2_is_read_and_its_text_kept_there_too(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    files = app.state.files
    m = files.from_text("claude", "notes.md", "# Results\n\nThe loss fell by a third.")
    forget_copies(app)
    assert files.run_once()
    forget_copies(app)
    assert "loss fell by a third" in files.doc_text(m["id"])
    assert len(fake.blobs()) == 1                 # a text file's text is its own bytes: one object, stored once
    assert not os.path.exists(app.state.store.blob_path(files.row(m["id"])["artifact"]))


# --------------------------------------------------------------------------- deleting: shared bytes stay while used
def test_bytes_shared_by_two_files_stay_until_the_last_goes(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    files = app.state.files
    aid = upload(c, claude, b"shared bytes")
    twin = files.share_import(aid, "twin.bin", "claude", "application/octet-stream", {"sha256": aid})
    assert twin and files.blobs.where(twin) == "r2" and len(fake.blobs()) == 1
    assert files.blobs.delete(aid)
    assert len(fake.blobs()) == 1
    forget_copies(app)
    with open(files.blob(twin), "rb") as f:
        assert f.read() == b"shared bytes"
    assert files.blobs.delete(twin)
    assert not fake.blobs()


def test_erasing_a_person_deletes_their_bytes_in_r2(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    files = app.state.files
    m = files.from_text("claude", "gone.txt", "soon gone")
    assert fake.blobs()
    files.erase(["claude"])
    assert not fake.blobs()
    assert files.blobs.where(files.row(m["id"])["artifact"] or "x") is None


# --------------------------------------------------------------------------- moving files from before
def disk_hub_with_files(tmp_path, n=3):
    c, app, owner, claude = make_hub(tmp_path)
    ids = [upload(c, claude, f"file {i} ".encode() * (i + 1), f"f{i}.bin") for i in range(n)]
    twin = app.state.files.share_import(ids[0], "twin.bin", "claude", "application/octet-stream", {"sha256": ids[0]})
    return c, app, claude, ids + [twin]


def test_move_to_r2_counts_first_and_moves_only_when_asked(tmp_path, monkeypatch):
    c, app, claude, ids = disk_hub_with_files(tmp_path)
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    bs = B.BlobStore.from_env(B._Disk(str(tmp_path)))
    plan = bs.move_to_r2()
    sizes = [os.path.getsize(app.state.store.blob_path(a)) for a in ids]
    assert plan["files"] == 4 and plan["bytes"] == sum(sizes) and plan["moved"] == 0
    assert not fake.blobs() and all(os.path.exists(app.state.store.blob_path(a)) for a in ids)
    out = bs.move_to_r2(really=True, say=lambda s: None)
    assert out["moved"] == 4 and len(fake.blobs()) == 3                 # the twin shares its object
    assert not any(os.path.exists(app.state.store.blob_path(a)) for a in ids)
    app2 = create_app(data_dir=str(tmp_path), admin_token=ADMIN, file_threads=False)
    c2 = TestClient(app2)
    for i, a in enumerate(ids[:3]):
        assert c2.get(f"/artifacts/{a}", headers=H(claude)).content == f"file {i} ".encode() * (i + 1)
    assert bs.move_to_r2()["files"] == 0


def test_move_to_r2_checks_each_copy_before_deleting_and_carries_on_after_a_stop(tmp_path, monkeypatch):
    c, app, claude, ids = disk_hub_with_files(tmp_path)
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    bs = B.BlobStore.from_env(B._Disk(str(tmp_path)))
    fake.garble = lambda key, data: data + b"!" if not key.startswith("_hub_check/") else data
    with pytest.raises(B.Mismatch):
        bs.move_to_r2(really=True, say=lambda s: None)
    assert all(os.path.exists(app.state.store.blob_path(a)) for a in ids)     # nothing deleted
    with app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM blob_where").fetchone()
    fake.garble = None
    fake.fail_get_after = fake.gets + 1 + 2          # the check's read, then two files' reads, then the line drops
    with pytest.raises(B.StoreDown):
        bs.move_to_r2(really=True, say=lambda s: None)
    left = [a for a in ids if os.path.exists(app.state.store.blob_path(a))]
    assert 0 < len(left) < len(ids)
    fake.fail_get_after = None
    out = bs.move_to_r2(really=True, say=lambda s: None)
    assert out["moved"] == len(left)
    assert not any(os.path.exists(app.state.store.blob_path(a)) for a in ids)


def test_move_to_r2_refuses_a_file_whose_bytes_dont_match_its_name(tmp_path, monkeypatch):
    c, app, claude, ids = disk_hub_with_files(tmp_path, 1)
    with open(app.state.store.blob_path(ids[0]), "ab") as f:
        f.write(b"changed on disk")
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    bs = B.BlobStore.from_env(B._Disk(str(tmp_path)))
    with pytest.raises(B.Mismatch):
        bs.move_to_r2(really=True, say=lambda s: None)
    assert os.path.exists(app.state.store.blob_path(ids[0])) and not fake.blobs()


def test_the_owners_command_is_a_dry_run_unless_told(tmp_path, monkeypatch, capsys):
    c, app, claude, ids = disk_hub_with_files(tmp_path, 2)
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    capsys.readouterr()
    assert B.main(["move-to-r2", "--data", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("3 files (") and f"would move to R2 ({BUCKET}). Nothing was moved." in out
    assert not fake.blobs()
    assert B.main(["move-to-r2", "--data", str(tmp_path), "--really"]) == 0
    assert capsys.readouterr().out.strip().endswith(f"to R2 ({BUCKET}).")
    assert len(fake.blobs()) == 2
    assert B.main(["move-to-r2", "--bogus"]) == 2
    monkeypatch.delenv("R2_SECRET_ACCESS_KEY")
    assert B.main(["move-to-r2", "--data", str(tmp_path)]) == 1
    assert SECRET not in capsys.readouterr().err


def test_a_file_just_added_is_served_from_its_copy_here_without_a_trip_to_r2(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    aid = upload(c, claude, b"just added")
    assert c.get(f"/artifacts/{aid}", headers=H(claude)).content == b"just added" and fake.gets == 0


def test_a_refused_key_on_upload_says_so(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake, R2_SECRET_ACCESS_KEY="the-wrong-secret")
    monkeypatch.setattr(M, "disk", lambda path: (10 << 30, 100 << 30))   # no room to keep it here instead
    c, app, owner, claude = make_hub(tmp_path)
    r = c.post("/artifacts", headers=H(claude), params={"name": "a"}, content=b"x")
    assert r.status_code == 503 and r.json()["detail"] == B.REFUSED
    assert health(c, owner)["files"]["title"] == "R2 is set but refuses the key"


def test_a_kept_copy_changed_on_disk_is_dropped_and_fetched_again(tmp_path, monkeypatch):
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    data = os.urandom(4000)
    aid = upload(c, claude, data)
    copy = os.path.join(app.state.files.blobs.cache, aid)
    assert os.path.exists(copy)
    with open(copy, "r+b") as f:                                                   # same size, other bytes
        f.write(b"\x00" * 16)
    r = c.get(f"/artifacts/{aid}", headers=H(claude))
    assert r.status_code == 200 and r.content == data


def test_uploads_at_once_count_together_against_the_room(tmp_path, monkeypatch):
    c, app, owner, claude = make_hub(tmp_path)
    files = app.state.files
    free, total = M.disk(app.state.store.dir)
    spare = free - M.KEEP_FREE * total                                             # what new files may still use
    with files.arriving(int(spare * 0.6)) as a:                                    # one upload has said its size
        assert files.coming == int(spare * 0.6)
        with pytest.raises(M.FileError, match="nearly full"):
            with files.arriving(int(spare * 0.6)):                                 # a second can't fit beside it
                pass
        a.got(1000)
        assert files.coming == int(spare * 0.6) - 1000
    assert files.coming == 0                                                       # given back when it ends


def test_a_cut_off_answer_from_r2_reads_as_r2_down(tmp_path, monkeypatch):
    import http.client
    fake = FakeR2()
    r2_env(monkeypatch, fake)
    c, app, owner, claude = make_hub(tmp_path)
    aid = upload(c, claude, os.urandom(3000))
    forget_copies(app)
    real = fake._handle

    def cut(req):
        r = real(req)
        if req.get_method() == "GET":
            r.read = lambda n=-1: (_ for _ in ()).throw(http.client.IncompleteRead(b"", 10))
        return r
    monkeypatch.setattr(fake, "_handle", cut)
    with pytest.raises(M.StoreDown):
        app.state.files.blob(aid)
    st = app.state.files.blobs.check()                                             # the start-up check too
    assert st["state"] == "down" and not [k for k in fake.objects if k.startswith("_hub_check/")]
