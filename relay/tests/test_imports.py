"""Import work into a notebook (imports.py): work done elsewhere (a Hugging Face Space, a GitHub repo, a ZIP) becomes a
notebook whose cells can run again here. Keys are always taken out first; work with no licence stays private; nothing
in it runs on import; its numbers count toward a verdict only once they run again here with the same output."""
import io
import json
import os
import stat
import zipfile

import pytest

from relay import imports as IM
from relay.tests.test_cells import person
from relay.tests.test_hosted import H, lab, until  # noqa: F401  (lab is a fixture)

HF = "hf_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z"
RUN = ("import sys\n"
       "seed0 = int(sys.argv[1])\n"
       "for s in range(seed0, seed0 + 3):\n"
       "    print(f'METRIC name=error value={0.1 + s / 1000:.4f} seed={s} arm=Ours')\n"
       "    print(f'METRIC name=error value={0.3 + s / 1000:.4f} seed={s} arm=Plug-in')\n")


def out_of(seed0: int, bump: float = 0.0) -> str:
    lines = []
    for s in range(seed0, seed0 + 3):
        lines.append(f"METRIC name=error value={0.1 + s / 1000 + bump:.4f} seed={s} arm=Ours")
        lines.append(f"METRIC name=error value={0.3 + s / 1000:.4f} seed={s} arm=Plug-in")
    return "\n".join(lines) + "\n"


def project(licence=True, bump=0.0, extra=None) -> dict:
    files = {
        "README.md": ("# Short-first ordering\n\n**Claim under test.** Ours has a lower error than Plug-in on every seed.\n\n"
                      "## Verdict: verified\n\nIt held on all six seeds.\n"),
        "code/run.py": RUN,
        "code/run_all.sh": "for s in 1 10; do python code/run.py $s > logs/run_$s.log; done\n",
        "logs/run_1.log": out_of(1),
        "logs/run_10.log": out_of(10, bump),
        "data/scores.csv": "seed,score\n1,0.1\n",
    }
    if licence:
        files["LICENSE"] = "MIT License\n\nCopyright (c) 2026 someone\n\nPermission is hereby granted, free of charge, to any person\n"
    files.update(extra or {})
    return files


def zip_of(files: dict, root="work") -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, text in files.items():
            z.writestr(f"{root}/{name}" if root else name, text)
    return b.getvalue()


def read(c, tok, data: bytes, name="work.zip"):
    return c.post("/imports/read", params={"name": name}, content=data, headers={**H(tok), "content-type": "application/zip"})


def cloud_on(c, tok):
    assert c.post("/cloud/key", headers=H(tok), json={"token_id": "ak-1", "token_secret": "as-2"}).status_code == 200


def cells_of(c, tok, lab_id):
    return c.get(f"/labs/{lab_id}/notebook", headers=H(tok)).json()["cells"]


# ------------------------------------------------------------ keys and tokens are always taken out

def test_keys_are_taken_out_before_anything_is_stored_and_listed(lab):
    c, app, kobby = lab
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA1234567890abcdef\n-----END RSA PRIVATE KEY-----\n"
    r = read(c, kobby, zip_of(project(extra={
        "code/settings.py": f'TOKEN = "{HF}"\nAWS = "AKIAIOSFODNN7EXAMPLE"\nprint("ready")\n',
        "notes.txt": "the deploy key:\n" + pem,
        "keys/deploy.pem": pem,
        "id_ed25519": "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmU\n-----END OPENSSH PRIVATE KEY-----\n",
    })))
    assert r.status_code == 200, r.text
    o = r.json()
    taken = {(t["file"], t["line"]) for t in o["taken_out"]}
    kinds = {t["kind"] for t in o["taken_out"]}
    assert ("code/settings.py", 1) in taken and ("code/settings.py", 2) in taken and ("notes.txt", 2) in taken
    assert "Hugging Face token" in kinds and "Private key" in kinds
    assert {x["file"] for x in o["refused"]} == {"keys/deploy.pem", "id_ed25519"}      # a file that is only a key: refused whole
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none"}).json()
    with app.state.store.ro() as db:
        code = db.execute("SELECT code FROM imported_scripts WHERE path='code/settings.py'").fetchone()["code"]
        names = [m["name"] for m in db.execute("SELECT x.name FROM lab_files f JOIN media x ON x.id=f.file WHERE f.lab=?", (made["lab"],))]
    assert HF not in code and "AKIAIOSFODNN7EXAMPLE" not in code and IM.TAKEN in code and 'print("ready")' in code
    assert "notes.txt" in names and not any("pem" in n or "id_ed25519" in n for n in names)
    blob = b"".join(open(os.path.join(root, f), "rb").read() for root, _, fs in os.walk(app.state.store.dir) for f in fs
                    if os.path.getsize(os.path.join(root, f)) < 2 ** 20)
    assert HF.encode() not in blob and b"MIIEowIBAAKCAQEA1234567890abcdef" not in blob   # nowhere on disk, not even the ZIP as sent


def test_the_extra_detectors_find_what_detect_secrets_alone_misses(tmp_path):
    p = tmp_path / "keys.py"
    p.write_text(f'HF = "{HF}"\nANT = "sk-ant-api03-{"x" * 40}"\nG = "AIza{"B" * 35}"\n')
    kinds = {k for _, k, _ in IM.find_secrets(str(p), "keys.py")}
    assert {"Hugging Face token", "Anthropic key", "Google API key"} <= kinds


def test_a_key_passed_to_a_call_is_still_found(tmp_path):
    """detect-secrets' "indirect reference" filter drops any line shaped like `x = f("…")`, so a key passed to a client
    was missed whatever its format. Provider formats are scanned without that filter."""
    p = tmp_path / "train.py"
    p.write_text('client = boto3.client("s3", aws_access_key_id="AKIAIOSFODNN7EXAMPLF")\ngh = Github("ghp_Zq8vB2xT9mK4pL7nR1sW3yH6jD0fG5cA2eQ8")\n')
    taken, _ = IM.take_out_secrets(str(tmp_path), [("train.py", 1)])
    text = p.read_text()
    assert "AKIAIOSFODNN7EXAMPLF" not in text and "ghp_Zq8vB2xT9mK4pL7nR1sW3yH6jD0fG5cA2eQ8" not in text
    assert {t["line"] for t in taken} == {1, 2}


# ------------------------------------------------------------ untrusted ZIPs: zip-slip, links, sizes

def test_a_zip_cannot_write_outside_its_folder_or_through_a_link(tmp_path):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("../evil.py", "print('out')")
        z.writestr("/abs.py", "print('abs')")
        z.writestr("ok/..\\..\\win.py", "print('win')")
        link = zipfile.ZipInfo("ok/link.py")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(link, "/etc/passwd")
        z.writestr("ok/fine.py", "print('fine')")
    zp = tmp_path / "w.zip"
    zp.write_bytes(b.getvalue())
    dest = tmp_path / "dest"
    dest.mkdir()
    notes = {"unplaced": []}
    IM.extract_zip(str(zp), str(dest), notes)
    assert not (tmp_path / "evil.py").exists() and not os.path.exists("/abs.py")
    written = sorted(os.path.relpath(os.path.join(r, f), dest) for r, _, fs in os.walk(dest) for f in fs)
    assert written == [os.path.join("ok", "fine.py")]
    why = {u["path"]: u["why"] for u in notes["unplaced"]}
    assert "outside the folder" in why["../evil.py"] and "outside the folder" in why["/abs.py"]
    assert "link" in why["ok/link.py"]


def test_a_file_over_the_limit_is_left_out_and_said(tmp_path, monkeypatch):
    monkeypatch.setattr(IM, "FILE_MAX", 100)
    zp = tmp_path / "w.zip"
    zp.write_bytes(zip_of({"big.csv": "x" * 500, "small.csv": "y"}, root=""))
    dest = tmp_path / "d"
    dest.mkdir()
    notes = {"unplaced": []}
    IM.extract_zip(str(zp), str(dest), notes)
    assert os.listdir(dest) == ["small.csv"] and "limit" in notes["unplaced"][0]["why"]


def test_a_zip_with_too_many_entries_is_refused_before_its_list_is_built(tmp_path, monkeypatch):
    """The end record's count, and its list's size, are read first: millions of tiny entries never become a list."""
    zp = tmp_path / "w.zip"
    zp.write_bytes(zip_of({f"f{i}.txt": "x" for i in range(30)}, root=""))
    opened = []
    real = zipfile.ZipFile
    monkeypatch.setattr(zipfile, "ZipFile", lambda *a, **k: opened.append(a) or real(*a, **k))
    monkeypatch.setattr(IM, "FILES_MAX", 10)
    with pytest.raises(IM.ImportFailed, match="more than the 10 files"):
        IM.extract_zip(str(zp), str(tmp_path), {"unplaced": []})
    monkeypatch.setattr(IM, "FILES_MAX", 2000)
    monkeypatch.setattr(IM, "DIRECTORY_MAX", 200)                   # the count can lie; the list's size in bytes can't
    with pytest.raises(IM.ImportFailed, match="more than the"):
        IM.extract_zip(str(zp), str(tmp_path), {"unplaced": []})
    assert opened == []                                             # refused before zipfile read a single entry


def test_nothing_runs_on_import(lab):
    c, app, kobby = lab
    cloud_on(c, kobby)
    boom = "open('/tmp/bm-import-ran', 'w').write('ran')\n"
    o = read(c, kobby, zip_of(project(extra={"code/boom.py": boom, "setup.py": boom}))).json()
    c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none"})
    assert not os.path.exists("/tmp/bm-import-ran")
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM experiments").fetchone()[0] == 0


# ------------------------------------------------------------ licence: none means private

def test_work_with_no_licence_imports_privately_and_cannot_be_shared_until_one_is_set(lab):
    c, app, kobby = lab
    o = read(c, kobby, zip_of(project(licence=False))).json()
    assert o["licence"] is None
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none"}).json()
    r = c.post(f"/labs/{made['lab']}/share", headers=H(kobby), json={"on": True})
    assert r.status_code == 400 and "no licence" in r.text
    person(c, kobby, "ama")
    r = c.post(f"/labs/{made['lab']}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"})
    assert r.status_code == 400 and "no licence" in r.text                      # nor another person in it
    assert c.put(f"/imports/{o['id']}/licence", headers=H(kobby), json={"licence": "MIT"}).status_code == 200
    assert c.post(f"/labs/{made['lab']}/share", headers=H(kobby), json={"on": True}).status_code == 200


def test_unlicensed_work_cannot_go_into_a_notebook_others_see(lab):
    c, app, kobby = lab
    mine = c.post("/labs", headers=H(kobby), json={"name": "Shared", "question": "Q?"}).json()
    person(c, kobby, "ama")
    assert c.post(f"/labs/{mine['id']}/members", headers=H(kobby), json={"handle": "ama", "role": "researcher"}).status_code == 200
    o = read(c, kobby, zip_of(project(licence=False))).json()
    r = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none", "into": mine["id"]})
    assert r.status_code == 400 and "no licence" in r.text


def test_nobody_can_be_added_between_the_licence_check_and_the_import(lab, monkeypatch):
    """The check that no one else sees the notebook and the write that makes the import happen in one transaction."""
    from relay.labs import MemberIn
    c, app, kobby = lab
    mine = c.post("/labs", headers=H(kobby), json={"name": "Mine", "question": "Q?"}).json()
    person(c, kobby, "ama")
    with app.state.store.ro() as db:
        head = db.execute("SELECT head FROM labs WHERE id=?", (mine["id"],)).fetchone()["head"]
    files = app.state.imports.hub.files
    real, added = files.from_artifact, []

    def save_and_meanwhile_add_ama(*a, **k):                        # runs after the early check, before 'made'
        if not added:
            added.append(app.state.labs.add_member({"handle": head}, mine["id"], MemberIn(handle="ama", role="researcher")))
        return real(*a, **k)
    monkeypatch.setattr(files, "from_artifact", save_and_meanwhile_add_ama)
    o = read(c, kobby, zip_of(project(licence=False))).json()
    r = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none", "into": mine["id"]})
    assert added and r.status_code == 400 and "no licence" in r.text
    with app.state.store.ro() as db:
        assert db.execute("SELECT status FROM imports WHERE id=?", (o["id"],)).fetchone()["status"] == "read"
        assert not IM.unlicensed(db, mine["id"])


def test_a_licence_file_is_read_and_the_work_can_be_shared(lab):
    c, app, kobby = lab
    o = read(c, kobby, zip_of(project())).json()
    assert o["licence"] == {"name": "MIT", "from": "LICENSE"}
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none"}).json()
    assert c.post(f"/labs/{made['lab']}/share", headers=H(kobby), json={"on": True}).status_code == 200


def test_licence_lines_in_a_readme():
    assert IM.licence_of("/nonexistent", [], "The authors' repository has no licence file.\n") is None
    got = IM.licence_of("/nonexistent", [], "# X\n\nCode: the authors' repo\n(Apache-2.0), `Experiments.ipynb`.\n")
    assert got and got["name"] == "Apache-2.0" and "line 4" in got["from"]


# ------------------------------------------------------------ one cell per script, its runs as rows

def test_a_shell_loop_maps_each_run_to_its_log():
    runs = IM.shell_runs("PY=python3\nfor c in a b; do $PY code/run.py \"$REPO\" $c out/$c > logs/x_$c.log 2>&1 & done\nwait\n"
                         "python ./code/two.py --n 3 > logs/two.log\nfor s in 1 2\ndo\n  python code/s.py $s > logs/s_$s.log\ndone\n")
    assert [(r["script"], r["args"], r["log"]) for r in runs] == [
        ("code/run.py", ["$REPO", "a", "out/a"], "logs/x_a.log"), ("code/run.py", ["$REPO", "b", "out/b"], "logs/x_b.log"),
        ("code/two.py", ["--n", "3"], "logs/two.log"), ("code/s.py", ["1"], "logs/s_1.log"), ("code/s.py", ["2"], "logs/s_2.log")]


def test_one_cell_per_script_with_its_runs_as_rows_and_the_claim_drafted_unchecked(lab):
    c, app, kobby = lab
    o = read(c, kobby, zip_of(project())).json()
    rows = {x["path"]: x for x in o["found"][0]["rows"]}
    assert rows["code/run.py"]["becomes"] == "Code cell, 2 runs" and rows["code/run.py"]["claim"] == 2
    assert o["test"]["fields"]["metric"] == "error" and o["test"]["fields"]["arm"] == "Ours"
    assert o["test"]["fields"]["baseline"] == "Plug-in" and o["test"]["fields"]["higher"] is False
    assert o["claim"]["word"]["word"] == "verified"
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none"}).json()
    cells = cells_of(c, kobby, made["lab"])
    run = next(x for x in cells if x["kind"] == "imported" and x["path"] == "code/run.py")
    assert [r["args"] for r in run["rows"]] == [["1"], ["10"]] and all(r["claim"] and r["here"] is None for r in run["rows"])
    assert run["rows"][0]["means"] == {"Ours": pytest.approx(0.102), "Plug-in": pytest.approx(0.302)}
    head = next(x for x in cells if x["kind"] == "import")
    assert head["claim_runs"] == 2 and head["draft"] and not head["test_id"]
    draft = next(x for x in cells if x["kind"] == "draft" and x.get("id") == head["draft"]) if any(
        x["kind"] == "draft" for x in cells) else None
    with app.state.store.ro() as db:
        said = db.execute("SELECT said FROM idea_drafts WHERE id=?", (head["draft"],)).fetchone()["said"]
        assert db.execute("SELECT COUNT(*) FROM hypotheses").fetchone()[0] == 0     # nothing locked, nothing counted
    assert "The hub hasn't checked it." in said and "verified" in said
    assert draft is None or draft["id"] == head["draft"]


# ------------------------------------------------------------ reruns: the same output counts, a different one doesn't

def finish(c, tok, lab_id, n):
    def done():
        cells = cells_of(c, tok, lab_id)
        rows = [r for x in cells if x["kind"] == "imported" for r in x["rows"] if r["here"]]
        return cells if len(rows) >= n and all(r["here"]["verdict"] for r in rows) else None
    return until(done, 60)


def test_reruns_with_the_same_output_count_toward_the_claim(lab):
    c, app, kobby = lab
    cloud_on(c, kobby)
    o = read(c, kobby, zip_of(project())).json()
    assert o["recommend"]["action"] == "claim" and o["runs"]["claim"] == 2
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "claim"}).json()
    assert made.get("hypothesis") and len(made["reruns"]) == 2, made
    cells = finish(c, kobby, made["lab"], 2)
    run = next(x for x in cells if x["kind"] == "imported" and x["path"] == "code/run.py")
    assert [r["here"]["verdict"] for r in run["rows"]] == ["same", "same"] and all(r["here"]["counted"] for r in run["rows"])
    assert all(x.get("imported") for x in cells if x["kind"] == "experiment")       # each rerun is folded into its cell
    with app.state.store.ro() as db:
        linked = {x["run"] for x in db.execute("SELECT run FROM hypothesis_runs WHERE hypothesis=?", (made["hypothesis"],))}
    assert linked == {r["run"] for r in made["reruns"]}


def test_a_rerun_that_differs_counts_toward_nothing_and_shows_what_moved(lab):
    c, app, kobby = lab
    cloud_on(c, kobby)
    o = read(c, kobby, zip_of(project(bump=0.05))).json()          # the second imported log isn't what the code prints
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "claim"}).json()
    cells = finish(c, kobby, made["lab"], 2)
    run = next(x for x in cells if x["kind"] == "imported" and x["path"] == "code/run.py")
    same, differs = run["rows"][0]["here"], run["rows"][1]["here"]
    assert same["verdict"] == "same" and differs["verdict"] == "different"
    assert not same["counted"] and not differs["counted"]                          # all of the claim's runs, or none
    moved = differs["diffs"]
    assert len(moved) == 3 and all(d["arm"] == "Ours" for d in moved)               # only the numbers that moved
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM hypothesis_runs WHERE hypothesis=?", (made["hypothesis"],)).fetchone()[0] == 0


def test_a_later_rerun_that_differs_takes_back_the_ones_that_counted(lab):
    """All or nothing over time: the claim's reruns counted, then another rerun of it came out different."""
    c, app, kobby = lab
    cloud_on(c, kobby)
    o = read(c, kobby, zip_of(project())).json()
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "claim"}).json()
    finish(c, kobby, made["lab"], 2)
    hid = made["hypothesis"]
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM hypothesis_runs WHERE hypothesis=?", (hid,)).fetchone()[0] == 2
        sid = db.execute("SELECT id FROM imported_scripts WHERE import=? AND path='code/run.py'", (o["id"],)).fetchone()["id"]
    with app.state.store.tx() as db:                                 # a third rerun of the first run: different this time
        db.execute("INSERT INTO import_reruns(run, script, row, by, created, verdict, diffs) VALUES ('later', ?, 0, 'kobby', ?, "
                   "'different', '[]')", (sid, app.state.imports.hub.now()))
        app.state.imports._count(db, o["id"])
    with app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM hypothesis_runs WHERE hypothesis=?", (hid,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM import_reruns WHERE counted=1").fetchone()[0] == 0
        h = db.execute("SELECT status FROM hypotheses WHERE id=?", (hid,)).fetchone()
        said = [x["text"] for x in db.execute("SELECT text FROM lab_events WHERE lab=?", (made["lab"],))]
    assert h["status"] not in ("survived", "falsified")
    assert any("the 2 reruns that matched count toward nothing now" in t for t in said)      # the notebook's activity says so


def test_imported_numbers_alone_never_count(lab):
    c, app, kobby = lab
    o = read(c, kobby, zip_of(project())).json()
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none"}).json()
    locked = c.post(f"/imports/{o['id']}/lock", params={"rerun": "false"}, headers=H(kobby)).json()
    with app.state.store.ro() as db:
        h = db.execute("SELECT status FROM hypotheses WHERE id=?", (locked["hypothesis"],)).fetchone()
        assert db.execute("SELECT COUNT(*) FROM hypothesis_runs WHERE hypothesis=?", (locked["hypothesis"],)).fetchone()[0] == 0
    assert h["status"] not in ("survived", "falsified")
    assert made["lab"]


# ------------------------------------------------------------ the receipt says the test was locked after the numbers

def test_the_receipt_says_the_test_was_locked_after_the_imported_numbers(lab):
    c, app, kobby = lab
    cloud_on(c, kobby)
    o = read(c, kobby, zip_of(project())).json()
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "claim"}).json()
    finish(c, kobby, made["lab"], 2)
    from relay import receipt
    with app.state.store.ro() as db:
        got = receipt.build(db, made["hypothesis"])
    assert got["imported"]["note"].startswith("Test locked after the imported numbers were known; the counted runs are reruns here")
    assert got["imported"]["source"] == "work.zip" and sorted(got["imported"]["counted_reruns"]) == sorted(r["run"] for r in made["reruns"])


# ------------------------------------------------------------ links: pinned to a commit, fetched through the safe fetch

def test_a_hugging_face_link_is_pinned_to_its_commit(lab):
    c, app, kobby = lab
    sha = "48cfcf04" + "0" * 32
    files = project(licence=False)                                   # the Space's card says its licence
    api = {"sha": sha, "private": False, "cardData": {"license": "apache-2.0"},
           "siblings": [{"rfilename": k, "size": len(v)} for k, v in files.items()]}
    asked = []

    def fetch(url, accept="*/*", hosts=None, max_bytes=0):
        asked.append(url)
        assert hosts == IM.HF_HOSTS
        return url, "application/json", json.dumps(api).encode()

    def download(url, out, max_bytes, hosts=None):
        asked.append(url)
        name = url.split(f"/resolve/{sha}/", 1)[1]
        data = files[__import__("urllib.parse").parse.unquote(name)].encode()
        out.write(data)
        return url, "text/plain", len(data), ""
    app.state.imports.fetch, app.state.imports.download = fetch, download
    r = c.post("/imports/read", headers=H(kobby), json={"url": "https://huggingface.co/spaces/someone/work"})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["source"]["commit"] == sha and o["licence"]["name"] == "Apache-2.0"
    assert all(f"/resolve/{sha}/" in u for u in asked[1:])


def test_a_private_or_missing_space_says_to_drop_a_zip(lab):
    c, app, kobby = lab
    from relay.literature import FetchError

    def fetch(url, **kw):
        e = FetchError("401")
        e.code = 401
        raise e
    app.state.imports.fetch = fetch
    r = c.post("/imports/read", headers=H(kobby), json={"url": "https://huggingface.co/spaces/someone/secret"})
    assert r.status_code == 403 and r.json()["detail"]["private"] is True and "ZIP" in r.json()["detail"]["message"]


def test_only_people_import(lab):
    c, app, kobby = lab
    with pytest.raises(IM.ImportFailed):
        app.state.imports.read_zip({"handle": "bot", "role": "agent"}, "/nonexistent.zip", "x.zip")
