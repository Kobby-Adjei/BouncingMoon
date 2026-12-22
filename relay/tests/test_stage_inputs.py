"""A run's own inputs always reach data/, however many files the lab has: they go in first, and anything the caps keep
out is named in the run's notes. (Tap-water pilots lost their clips when only the lab's 40 newest files went in.)"""
import os
import types

from relay import sandbox as SB


class FakeBox:
    def __init__(self):
        self.files = {}

    def put(self, name, data):
        self.files[name] = data


def fake_hub(tmp_path, n, big=(), names=None):
    rows, blobs, asked = {}, {}, []
    for i in range(n):
        p = tmp_path / f"blob{i}"
        p.write_bytes(b"x" * (SB.STAGE_FILE_MAX + 1 if i in big else 10))
        rows[f"m{i}"] = {"artifact": f"a{i}", "revoked": 0}
        blobs[f"a{i}"] = str(p)
    name = names or (lambda i: f"clip{i}.wav")
    newest_first = [{"id": f"m{i}", "name": name(i)} for i in reversed(range(n))]
    return types.SimpleNamespace(
        asked=asked, rows=rows,
        labs=types.SimpleNamespace(files=lambda who, lid: asked.append(who) or {"files": newest_first}),
        files=types.SimpleNamespace(row=lambda mid: rows[mid], blob=lambda a: blobs[a], pointer=lambda a: None,
                                    blobs=types.SimpleNamespace(size=lambda a: os.path.getsize(blobs[a])),
                                    get=lambda mid: {"revoked": False, "name": f"clip{mid[1:]}.wav"}),
    )


def cloud_for(hub):
    c = SB.Cloud.__new__(SB.Cloud)          # stage() needs only the hub; no store, no schema
    c.hub = hub
    return c


def test_a_runs_inputs_go_in_first_even_when_the_lab_is_over_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(SB, "STAGE_FILES", 5)
    hub = fake_hub(tmp_path, 12)
    cloud = cloud_for(hub)
    box, st = FakeBox(), {}
    oldest = ("m0", "m1", "m2")                                     # the inputs are the lab's oldest files
    staged = cloud.stage(box, {"head": "h", "id": "L"}, oldest, state=st)
    names = [s["name"] for s in staged]
    assert names[:3] == ["clip0.wav", "clip1.wav", "clip2.wav"]
    assert len(names) == 5 and set(box.files) == set(names)
    assert st["left"].startswith("Left out of data/ (7 files")
    assert "clip0.wav" not in st["left"] and "clip11.wav" not in st["left"]   # newest of the rest made it in
    assert st["left"] in cloud.staged_note(staged, (), st["left"])


def test_a_file_over_the_size_cap_is_named_not_silently_dropped(tmp_path):
    hub = fake_hub(tmp_path, 3, big={1})
    cloud = cloud_for(hub)
    st = {}
    staged = cloud.stage(FakeBox(), {"head": "h", "id": "L"}, (), state=st)
    assert [s["name"] for s in staged] == ["clip2.wav", "clip0.wav"]
    assert st["left"].startswith("Left out of data/ (1 file,") and "clip1.wav" in st["left"]


def test_nothing_left_out_says_nothing(tmp_path):
    st = {}
    cloud_for(fake_hub(tmp_path, 3)).stage(FakeBox(), {"head": "h", "id": "L"}, ("m0",), state=st)
    assert st["left"] == ""


def test_the_files_are_listed_as_the_runs_owner_sees_them(tmp_path):
    hub = fake_hub(tmp_path, 2)
    cloud_for(hub).stage(FakeBox(), {"head": "h", "id": "L"}, (), state={}, who="codex-mac")
    cloud_for(hub).stage(FakeBox(), {"head": "h", "id": "L"}, (), state={})
    assert hub.asked == ["codex-mac", "h"]          # a blind step's hidden files never reach another's run


def test_a_file_revoked_after_listing_stays_out(tmp_path):
    hub = fake_hub(tmp_path, 3)
    hub.rows["m1"]["revoked"] = 1
    staged = cloud_for(hub).stage(FakeBox(), {"head": "h", "id": "L"}, (), state={})
    assert [s["name"] for s in staged] == ["clip2.wav", "clip0.wav"]


def test_two_inputs_with_one_name_both_go_in_the_first_keeps_it(tmp_path):
    hub = fake_hub(tmp_path, 2, names=lambda i: "samples.csv")
    box = FakeBox()
    staged = cloud_for(hub).stage(box, {"head": "h", "id": "L"}, ("m0", "m1"), state={})
    assert [s["name"] for s in staged] == ["samples.csv", "m1-samples.csv"]
    assert [s["media"] for s in staged] == ["m0", "m1"]


def test_an_imported_file_downloads_with_its_own_digest():
    """Imported files (fetch_dataset, Freesound) have imp_ ids, not hashes: opening one crashed the download with a 500."""
    import base64, hashlib, json
    from relay.files import digest_header
    sha = hashlib.sha256(b"clip").hexdigest()
    assert digest_header(sha) == {"Digest": "sha-256=" + base64.b64encode(bytes.fromhex(sha)).decode()}
    assert digest_header("imp_" + "a" * 32, json.dumps({"sha256": sha})) == digest_header(sha)
    assert digest_header("imp_" + "a" * 32, "{}") == {}
    assert digest_header("imp_" + "a" * 32, None) == {}
    assert digest_header("imp_" + "a" * 32, json.dumps({"sha256": "zz"})) == {}


def test_a_models_weights_named_as_an_input_are_never_called_left_out(tmp_path):
    """Dec 22 (David): runs named the model's weight file as an input; it was too big for data/, so the notes said
    "Left out of data/: …model.safetensors" while the same weights sat in data/models/ and loaded. When the model is
    in data/models/ nothing is said; when it isn't, the note says how it gets there."""
    import contextlib
    hub = fake_hub(tmp_path, 3, big={1}, names=lambda i: "Qwen--Qwen2.5-Coder-0.5B-Instruct--model.safetensors" if i == 1 else f"c{i}.csv")
    repo = "Qwen/Qwen2.5-Coder-0.5B-Instruct"
    hub.store = types.SimpleNamespace(ro=contextlib.nullcontext)
    hub.datachecks = types.SimpleNamespace(model_file_ids=lambda c, lab: {"m1"},
                                           models=lambda c, lab: {repo: {"commit": "abc", "files": [("m1", "model.safetensors", "a1", 9, "s")]}})
    cloud = cloud_for(hub)
    for in_box in (True, False):
        def stage_models(box, lab, code, state, cell, in_box=in_box):
            state["short"] = []
            if in_box:
                state["models"] = {"Qwen--Qwen2.5-Coder-0.5B-Instruct": {"commit": "abc", "bytes": 9, "complete": True}}
            return []
        cloud.stage_models = stage_models
        st = {}
        cloud.stage(FakeBox(), {"head": "h", "id": "L"}, ("m1",), state=st)
        assert "Left out" not in st["left"] and "safetensors" not in st["left"]
        if in_box:
            assert st["left"] == ""
        else:
            assert st["left"].startswith("Not copied: Qwen/Qwen2.5-Coder-0.5B-Instruct's files go only into "
                                         "data/models/Qwen--Qwen2.5-Coder-0.5B-Instruct/, and only when the code names")
    hub.rows["m2"] = dict(hub.rows["m1"])                             # a plain big file beside it is still named
    st = {}
    cloud.stage(FakeBox(), {"head": "h", "id": "L"}, ("m1", "m2"), state=st)
    assert st["left"].startswith("Left out of data/ (1 file,") and "c2.csv" in st["left"] and "\nNot copied: Qwen/" in st["left"]
