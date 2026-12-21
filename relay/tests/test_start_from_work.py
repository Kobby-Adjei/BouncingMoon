"""Start from your work (the New screen): a notebook made from a person's own work waits until all of it is in, and
every agent's briefing points at what the person brought (ids, names, sizes, types; never a file's contents), in at most
labs.BROUGHT_LINES lines. Links to a Colab notebook kept on GitHub, and GitHub links to one file, read the repo at the
branch they name."""
import pytest

from relay import imports as IM
from relay import labs as LABS
from relay.tests.test_hosted import H, lab  # noqa: F401  (lab is a fixture)
from relay.tests.test_imports import project, read, zip_of


def brought_of(app, who, lab_id):
    lines = app.state.labs.briefing(who, lab_id).split("\n")
    at = next((i for i, x in enumerate(lines) if x.startswith("What the person brought")), None)
    if at is None:
        return []
    out = [lines[at]]
    for x in lines[at + 1:]:
        if not x.startswith("- "):
            break
        out.append(x)
    return out


def upload(c, tok, lab_id, name, data: bytes):
    art = c.post("/artifacts", params={"name": name, "mime": "text/csv"}, content=data, headers=H(tok)).json()["id"]
    r = c.post(f"/labs/{lab_id}/files", headers=H(tok), json={"artifact": art, "name": name})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------ the pointers in the briefing

def test_the_briefing_points_at_what_the_person_brought_and_never_says_what_is_in_it(lab):
    c, app, kobby = lab
    c.post("/agents", headers=H(kobby), json={"handle": "my-codex"})
    o = read(c, kobby, zip_of(project())).json()
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none", "start": False,
                                                                     "members": [{"handle": "my-codex", "role": "lead"}]}).json()
    upload(c, kobby, made["lab"], "listener-scores.csv", b"id,score\n" + b"1,0.5\n" * 50)
    lines = brought_of(app, "my-codex", made["lab"])
    text = "\n".join(lines)
    assert lines and len(lines) - 1 <= LABS.BROUGHT_LINES
    assert "listener-scores.csv" in text and "csv" in text                       # the file: its id, name, size and type
    assert f"drafted test {made['draft']}" in text                                # the README's claim, as its drafted test
    assert "script code/run.py" in text and "2 saved runs" in text                # the imported script, with its runs
    assert "1,0.5" not in text and "METRIC" not in text and "seed0" not in text   # pointers only, never contents
    assert text.count("code--run.py") == 0                                        # a script is one line, not two
    assert len(text) < 1200                                                       # a few hundred tokens at most


def test_the_list_of_what_the_person_brought_stops_at_its_cap_and_says_how_many_more(lab):
    c, app, kobby = lab
    lab_id = c.post("/labs", headers=H(kobby), json={"name": "Many files", "question": "Do the many files agree?"}).json()["id"]
    for i in range(15):
        upload(c, kobby, lab_id, f"part-{i:02d}.csv", f"x\n{i}\n".encode())
    lines = brought_of(app, "kobby", lab_id)
    assert len(lines) - 1 == LABS.BROUGHT_LINES                      # the heading, then exactly the cap
    assert lines[-1] == f"- +{15 - LABS.BROUGHT_LINES + 1} more: lab_files lists every file"
    assert "part-00.csv" in lines[1]                                 # oldest first: what the notebook started from


def test_a_notebook_with_nothing_brought_has_no_such_lines(lab):
    c, app, kobby = lab
    lab_id = c.post("/labs", headers=H(kobby), json={"name": "Bare", "question": "Is it bare?"}).json()["id"]
    assert brought_of(app, "kobby", lab_id) == []


# ------------------------------------------------------------ the notebook waits until its work is in

def test_from_the_new_screen_the_notebook_waits_for_the_rest_of_the_work(lab):
    c, app, kobby = lab
    o = read(c, kobby, zip_of(project())).json()
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby),
                  json={"rerun": "none", "start": False, "name": "Sound order", "question": "Can models tell which sound came first?"}).json()
    got = c.get(f"/labs/{made['lab']}", headers=H(kobby)).json()
    assert made["started"] is False and got["name"] == "Sound order" and got["question"] == "Can models tell which sound came first?"
    with app.state.store.ro() as db:
        assert db.execute("SELECT waiting FROM labs WHERE id=?", (made["lab"],)).fetchone()["waiting"] == 1
    assert c.post(f"/labs/{made['lab']}/begin", headers=H(kobby)).status_code == 200
    with app.state.store.ro() as db:
        assert db.execute("SELECT waiting FROM labs WHERE id=?", (made["lab"],)).fetchone()["waiting"] == 0


def test_import_work_still_starts_its_notebook_but_only_once_its_files_are_in(lab, monkeypatch):
    c, app, kobby = lab
    seen = {}
    begin = app.state.labs.begin

    def counted(me, lab_id):                       # at the moment it starts: every file and script is already there
        with app.state.store.ro() as db:
            seen["files"] = db.execute("SELECT COUNT(*) FROM lab_files WHERE lab=?", (lab_id,)).fetchone()[0]
            seen["scripts"] = db.execute("SELECT COUNT(*) FROM imported_scripts WHERE lab=?", (lab_id,)).fetchone()[0]
        return begin(me, lab_id)
    monkeypatch.setattr(app.state.labs, "begin", counted)
    o = read(c, kobby, zip_of(project())).json()
    made = c.post(f"/imports/{o['id']}/make", headers=H(kobby), json={"rerun": "none"}).json()
    assert made["started"] is True and seen["files"] >= 6 and seen["scripts"] == 1


# ------------------------------------------------------------ links

@pytest.mark.parametrize("url, rev", [
    ("https://colab.research.google.com/github/someone/work/blob/main/notebooks/run.ipynb", "main"),
    ("colab.research.google.com/github/someone/work/blob/v2.1/run.ipynb", "v2.1"),
    ("https://github.com/someone/work/blob/dev/code/run.py", "dev"),
    ("https://github.com/someone/work/tree/exp", "exp"),
    ("https://github.com/someone/work", None),
])
def test_colab_and_github_file_links_read_the_repo_at_their_branch(url, rev):
    src = IM.parse_url(url)
    assert src["kind"] == "github" and src["repo"] == "someone/work" and src["rev"] == rev
    assert src["label"] == "github.com/someone/work"


def test_a_colab_notebook_kept_in_drive_says_to_download_it():
    with pytest.raises(IM.ImportFailed, match="Download .ipynb"):
        IM.parse_url("https://colab.research.google.com/drive/1AbCdEf")
