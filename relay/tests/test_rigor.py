"""Research rigour the hub enforces, from a real session ("can multimodal models hear running tap water?"):

- runs that make claims test an idea with a locked test; a run without one is a pilot, and the hub drafts the idea for
  the person to lock with the run as one approval;
- inspect_data checks a lab file (audio: length, loudness, silence, clipping, bands, a spectrogram; a table: its profile),
  safely, and an idea's verdict can't hold until its runs' data was checked and its source known;
- every lab file says where it came from (a dataset, its label, a run), and clips of one recording count as one (group=);
- "go ahead" on a proposed run means submit it; a reply on a check that can't act goes to an agent that can;
- finish_task reminds once about chores a public dataset could do and about results that only repeat the last one;
- helpers report their release, and one behind the signed release is named in Next step.
"""
import io
import json
import math
import os
import re
import struct
import time
import wave

import pytest
from fastapi.testclient import TestClient

from relay import datacheck as DC
from relay import hypotheses as HY
from relay import ideas as ID
from relay import literature as L
from relay.hub import create_app
from relay.tests.test_hosted import H, SCRIPT, lab, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_hypotheses import board, give  # noqa: F401  (board is a fixture)
from relay.tests.test_cloud_files import cloud_lab
from relay.tests.test_talk import hub, reply, cell  # noqa: F401  (hub is a fixture)


def wav_bytes(seconds=2.0, rate=16000, kind="noise", channels=1, amp=0.25):
    import random
    rnd = random.Random(7)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels); w.setsampwidth(2); w.setframerate(rate)
        frames = bytearray()
        for i in range(int(seconds * rate)):
            v = (rnd.uniform(-1, 1) if kind == "noise" else math.sin(2 * math.pi * 440 * i / rate) if kind == "tone" else 0.0) * amp
            frames += struct.pack("<h", int(max(-1, min(1, v)) * 32767)) * channels
        w.writeframes(bytes(frames))
    return buf.getvalue()


def upload(c, tok, labx, name, data, mime="audio/wav"):
    art = c.post("/artifacts", params={"name": name, "mime": mime}, content=data, headers=H(tok)).json()["id"]
    return c.post(f"/labs/{labx['id']}/files", headers=H(tok), json={"artifact": art}).json()["id"]


def lab_row(labx):
    return {"id": labx["id"], "thread": labx["thread"], "head": "kobby"}


# ---------------------------------------------------------------- inspect_data
def test_inspect_data_measures_audio_and_tables_and_keeps_a_spectrogram(board):
    c, app, kobby, labx = board
    clip = upload(c, kobby, labx, "tap.wav", wav_bytes(2.0, kind="noise"))
    quiet = upload(c, kobby, labx, "quiet.wav", wav_bytes(1.0, kind="silence"))
    table = upload(c, kobby, labx, "labels.csv", b"filename,category\ntap.wav,water tap\nquiet.wav,silence\n", "text/csv")
    n = give(app, labx["id"], "claude", "Check the clips.")
    said = app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"ids": [clip, quiet, table]}, n)
    assert "tap.wav: 2.00 s of audio" in said and "16000 Hz, 1 channel" in said and "dBFS" in said
    assert "Energy by band" in said and "Spectral centroid over time" in said and "noise-like" in said
    assert "quiet.wav" in said and "100% silent" in said and "mostly silence" in said
    assert "labels.csv: 2 rows" in said and "Source: uploaded by kobby" in said
    assert "describe a few clips in its own words" in said and re.search(r"Evidence ev_", said)
    files = c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"]
    spec = next(f for f in files if f["name"] == "tap.spectrogram.png")
    assert spec["origin_kind"] == "check" and next(f for f in files if f["id"] == clip)["checked"]
    with app.state.store.ro() as cx:
        png = open(app.state.files.blob(app.state.files.row(spec["id"])["artifact"]), "rb").read()
    assert png.startswith(b"\x89PNG")
    cells = [x for x in c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["cells"] if x["kind"] == "datacheck"]
    tap = next(x for x in cells if x["file"] == clip)
    assert tap["audio"] and tap["image"] == spec["id"] and tap["report"]["rate"] == 16000 and tap["report"]["bands"]
    assert "uploaded by kobby" in tap["origin"]


def test_inspect_data_is_safe_with_bad_files_and_limits(board, monkeypatch, tmp_path):
    c, app, kobby, labx = board
    bad = upload(c, kobby, labx, "broken.wav", b"RIFF\x10\x00\x00\x00WAVEjunkjunkjunk")
    n = give(app, labx["id"], "claude", "Check it.")
    said = app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"id": bad}, n)
    assert "broken.wav:" in said and ("couldn't" in said or "no audio" in said or "isn't a WAV" in said)
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT kind FROM data_checks WHERE file=?", (bad,)).fetchone()["kind"] == "error"
    p = tmp_path / "slow.wav"
    p.write_bytes(wav_bytes(1.0))
    assert "took over" in DC.inspect_audio(str(p), timeout=0.001)["error"]                 # its own process, with a time limit
    monkeypatch.setattr(DC, "SIZE_MAX", 100)
    assert "over" in DC.inspect_audio(str(p))["error"]
    big = upload(c, kobby, labx, "big.wav", wav_bytes(0.5))
    assert "more than inspect_data opens" in app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"id": big}, n)
    with pytest.raises(Exception, match="at most 12"):
        app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"ids": [f"m_{i:016x}" for i in range(13)]}, n)


def test_an_audio_file_given_to_profile_data_gets_the_audio_check(board):
    c, app, kobby, labx = board
    clip = upload(c, kobby, labx, "tone.wav", wav_bytes(1.0, kind="tone"))
    n = give(app, labx["id"], "claude", "Profile it.")
    said = app.state.hosted.call("claude", lab_row(labx), "profile_data", {"id": clip}, n)
    assert "tone.wav: 1.00 s of audio" in said and "tonal" in said


# ---------------------------------------------------------------- where each file came from
def test_fetched_files_record_their_dataset_label_and_licence(board, monkeypatch):
    c, app, kobby, labx = board
    meta = b"filename,fold,target,category,esc10,src_file,take\n1-50625-A-17.wav,1,17,pouring_water,False,50625,A\n"
    clip = wav_bytes(0.5)
    def fetch(url, accept="*/*", max_bytes=0):
        if url.endswith("esc50.csv"):
            return url, "text/csv", meta
        if url.endswith("1-50625-A-17.wav"):
            return url, "audio/wav", clip
        raise L.FetchError(url)
    monkeypatch.setattr(app.state.research, "fetch", fetch)
    n = give(app, labx["id"], "claude", "Get ESC-50.")
    base = "https://raw.githubusercontent.com/karolpiczak/ESC-50/master/"
    app.state.hosted.call("claude", lab_row(labx), "fetch_dataset", {"source": "url", "id": base + "audio/1-50625-A-17.wav"}, n)
    said = app.state.hosted.call("claude", lab_row(labx), "fetch_dataset", {"source": "url", "id": base + "meta/esc50.csv"}, n)
    assert "from ESC-50" in said and "inspect_data" in said
    files = {f["name"]: f for f in c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"]}
    f = files["1-50625-A-17.wav"]
    assert f["friendly"] == "pouring water · ESC-50 1-50625-A-17" and f["origin_kind"] == "fetched"
    assert "ESC-50" in f["origin"] and "pouring water" in f["origin"] and f["license"] == "CC BY-NC 3.0" and f["origin_url"].endswith(".wav")
    listing = app.state.hosted.call("claude", lab_row(labx), "lab_files", {}, n)
    assert "“pouring water · ESC-50 1-50625-A-17”" in listing
    with app.state.store.ro() as cx:                       # its source recording: ESC-50's freesound clip
        assert app.state.datachecks.recording(cx, labx["id"], f["id"]) == "ESC-50:50625"


def test_a_files_list_for_agents_is_cut_short(board):
    c, app, kobby, labx = board
    for i in range(DC.LIST_MAX + 3):
        upload(c, kobby, labx, f"n{i}.csv", f"x\n{i}\n".encode(), "text/csv")
    n = give(app, labx["id"], "claude", "List.")
    said = app.state.hosted.call("claude", lab_row(labx), "lab_files", {}, n)
    assert said.count("\n- ") == DC.LIST_MAX - 1 and "…and 3 more." in said


# ---------------------------------------------------------------- independence: group=
def rows(arm, groups, seeds=5, base=0.0, spread=0.3):
    out = []
    for s in range(seeds):
        for g in groups:
            out.append({"arm": arm, "seed": s, "group": g, "value": base + (hash((arm, g, s)) % 100) / 100 * spread})
    return out


def test_clips_from_one_recording_count_as_one():
    one = rows("gemini", ["rec1"], base=1.0) + rows("chance", ["rec1"], base=0.0)
    d = HY.directed_test(one, "gemini", "chance", True, 5)
    j = HY.judge(d, "correct", planned=5)
    assert d["grouped"] and d["one_group"] and j["why"] == "one_group" and j["says"].startswith("n = 1 recording")
    many = rows("gemini", [f"r{i}" for i in range(8)], base=1.0) + rows("chance", [f"r{i}" for i in range(8)], base=0.0)
    d = HY.directed_test(many, "gemini", "chance", True, 5)
    j = HY.judge(d, "correct", planned=5)
    assert d["arms"]["gemini"]["n"] == 8 and j["why"] == "pass" and "8 and 8 recordings" in j["says"]
    few = rows("gemini", ["a", "b"], base=1.0) + rows("chance", ["a", "b"])
    assert HY.judge(HY.directed_test(few, "gemini", "chance", True, 5), "correct", planned=5)["why"] == "few_groups"
    plain = [{"arm": a, "seed": s, "value": v + s * 0.01} for s in range(5) for a, v in (("new", 1.0), ("old", 0.0))]
    assert "grouped" not in HY.directed_test(plain, "new", "old", True, 5)            # no group=: as before
    assert HY.parse_metrics("METRIC name=correct value=1 seed=2 arm=gemini group=rec42")[0]["group"] == "rec42"
    v = HY.verdict({"metric": "correct", "arm": "gemini", "baseline": "chance", "higher": True, "seeds": 5}, one)
    assert v["verdict"] == "one_group" and v["gates_version"] == 5


# ---------------------------------------------------------------- the data gate
def test_an_ideas_verdict_waits_for_its_data_to_be_checked(board):
    c, app, kobby, labx = board
    src = upload(c, kobby, labx, "1-1.WAV", wav_bytes(1.0))
    from relay.experiments import ExperimentIn
    x = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="Hear the tap", code="open('data/1-1.WAV','rb')\nprint('METRIC name=correct value=1 seed=1 arm=a')"))
    dc = app.state.datachecks
    with app.state.store.ro() as cx:
        assert dc.run_files(cx, labx["id"], x["id"]) == [src]
        g = dc.gate(cx, labx["id"], [x["id"]])
    assert g["state"] == "waiting" and g["says"].startswith("Data not checked: 1-1.WAV was never inspected")
    n = give(app, labx["id"], "claude", "Check it.")
    app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"id": src}, n)
    with app.state.store.ro() as cx:
        assert dc.gate(cx, labx["id"], [x["id"]])["state"] == "pass"
    clips = []                                             # clips a run cut from that one file: one recording
    for i in range(3):
        mid = upload(c, kobby, labx, f"clip_{i}.wav", wav_bytes(0.3 + i / 10))
        with app.state.store.tx() as cx:
            dc.made(cx, labx["id"], mid, "claude", "ex_cutter", [src])
        clips.append(mid)
    app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"ids": clips}, n)
    y = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="All clips", code="import os\nfor f in os.listdir('data'): pass"))
    with app.state.store.ro() as cx:
        g = dc.gate(cx, labx["id"], [y["id"]])
    assert g["why"] == "one_recording" and "n = 1 recording" in g["says"] and "1-1.WAV" in g["says"]


def test_a_glob_reads_only_the_files_its_pattern_can_match(board):
    """Dec 18 (lab_beddd498f4): a run that globbed one parquet was held for 20 csv files it never read, because any
    glob counted as listing every file. A glob's pattern now names what it reads; a listing it can't narrow still counts all."""
    c, app, kobby, labx = board
    from relay.experiments import ExperimentIn
    pq = upload(c, kobby, labx, "wikitext-2-raw-v1_validation-00000-of-00001.parquet", b"PAR1 not really", "application/octet-stream")
    csv = upload(c, kobby, labx, "stitch_v6_gpt2_into_pythia160m.csv", b"a,b\n1,2\n", "text/csv")
    dc = app.state.datachecks

    def reads(code):
        x = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="Read", code=code))
        with app.state.store.ro() as cx:
            return set(dc.run_files(cx, labx["id"], x["id"]))
    assert reads("import glob\nf = glob.glob('data/**/*_validation-*parquet', recursive=True)[0]\n"
                 "ok = lambda p: glob.glob(p + '/*.safetensors') + glob.glob(p + '/*.bin')") == {pq}
    assert reads("import glob\nd = 'data'\nfor f in glob.glob(d + '/*.csv'): open(f)") == {csv}
    assert reads("from pathlib import Path\nfor f in Path('data').rglob('*.CSV'): open(f)") == {csv}   # either case
    # what can't be narrowed counts every file: a folder's listing, a pattern held in a variable, a lister under
    # another name or handed on, a pattern that matches data/ itself (code Python can't read never gets this far: propose
    # refuses it, test_experiments.py::test_code_python_cant_read_is_refused_before_anyone_approves)
    for code in ("import os\nfor f in os.listdir('data'): open('data/' + f)",
                 "import glob\nP = 'data/*.parquet'\nglob.glob(P)",
                 "from glob import glob as g\ng('data/*.parquet')",
                 "import glob\nfs = list(map(glob.glob, ['data/*.parquet']))",
                 "import glob\nglob.glob('data/*')",
                 "import glob\nglob.glob('data/**', recursive=True)",
                 "import glob\nexec(\"glob.glob('data/*.csv')\")\nglob.glob('data/*.parquet')",
                 "import glob\nx = 's'\nglob.glob(f'data/[{x}]*.parquet')",                       # a [class] the code opens at run time
                 "import glob, os\nfor f in glob.glob('data/*.parquet'): open(os.path.join(os.path.dirname(f), n))",
                 "from pathlib import Path\nfor p in Path('data').glob('*.parquet'): p.with_name(n).read_text()"):
        assert reads(code) == {pq, csv}, code
    for code in ("import glob\nglob.glob('data/*.parquet')", "import glob\nfor f in glob.iglob(f'{root}/data/*.parquet'): pass"):
        assert reads(code) == {pq}, code
    # a file named from the one a glob found (a clip's labels beside it) counts too
    assert reads("import glob\nfor f in glob.glob('data/*.parquet'): open(f.replace('.parquet', '.csv'))") == {pq, csv}
    assert reads("from pathlib import Path\nfor p in Path('data').glob('*.parquet'): p.with_suffix('.csv').read_text()") == {pq, csv}
    assert reads("import glob\nglob.glob('data/[!S]titch_v6*.csv')") == {csv}                  # [!S] on a lower-case name
    # and the gate: the csv it never read no longer holds the idea back; the parquet it did read still does
    x = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="Read", code="import glob\nglob.glob('data/*.parquet')"))
    with app.state.store.ro() as cx:
        g = dc.gate(cx, labx["id"], [x["id"]])
    assert g["state"] == "waiting" and "wikitext" in g["says"] and "stitch_v6" not in g["says"] and g["files"] == 1


# ---------------------------------------------------------------- runs that measure need an idea
CODE = ("import random\nfor s in range(5):\n    random.seed(s)\n"
        "    print(f'METRIC name=correct value={0.8 + random.random() / 10} seed={s} arm=gemini')\n"
        "    print(f'METRIC name=correct value={0.1 + random.random() / 10} seed={s} arm=chance')\n"
        "print('SUMMARY gemini 0.85, chance 0.15')\n")


def test_a_run_without_an_idea_gets_one_drafted_and_one_press_locks_it_and_runs_it(lab):
    c, app, kobby = lab
    labx = cloud_lab(c, kobby, app)
    from relay.experiments import ExperimentIn
    x = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="Can it hear the tap?", code=CODE))
    assert x["idea_draft"]
    d = c.get(f"/idea-drafts/{x['idea_draft']}", headers=H(kobby)).json()
    assert d["run"]["id"] == x["id"] and d["fields"]["metric"] == "correct" and d["fields"]["arm"] == "gemini" and d["fields"]["baseline"] == "chance"
    assert "Drafted by the hub" in d["said"]
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    assert next(k for k in nb["cells"] if k["kind"] == "experiment")["pilot"]          # until the idea is locked
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": True})          # autopilot waits for the lock too
    with app.state.store.ro() as cx:
        r = cx.execute("SELECT * FROM experiments WHERE id=?", (x["id"],)).fetchone()
        lab_r = cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone()
        assert "isn't locked yet" in app.state.autopilot.blocks(cx, lab_r, r)
    out = c.post(f"/idea-drafts/{x['idea_draft']}/lock", headers=H(kobby), json={}).json()
    hid = out["hypothesis"]["id"]
    assert out["run"]["status"] in ("approved", "running", "done")
    until(lambda: c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["status"] == "done", 20)
    h = until(lambda: (lambda y: y if (y["gates"].get("code") or {}).get("test", {}).get("arms", {}).get("gemini", {}).get("n") else None)(
        c.get(f"/hypotheses/{hid}", headers=H(kobby)).json()), 10)
    assert h["gates"]["code"]["why"] == "pass"                                    # it started after the lock: its numbers count
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    e = next(k for k in nb["cells"] if k["kind"] == "experiment")
    assert e["idea"] == hid and not e["pilot"]
    p = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="Pilot", code=CODE, pilot=True))
    assert not p["idea_draft"] and p["pilot"]


def test_the_test_is_read_from_the_runs_code_and_output():
    f = ID.from_code("print(f'METRIC name=accuracy value={a} seed={s} arm={m}')",
                     "METRIC name=accuracy value=0 seed=1 arm=gpt-audio\nMETRIC name=accuracy value=0 seed=1 arm=silence-control\n")
    assert f == {"metric": "accuracy", "baseline": "silence-control", "arm": "gpt-audio", "seeds": 3, "higher": True}
    assert ID.from_code("print('hello')") == {}


def test_the_capability_card_says_how_to_answer_and_where_data_is(board):
    c, app, kobby, labx = board
    text = app.state.labs.briefing("claude", labx["id"])
    assert "propose an idea with a locked test first" in text and "inspect_data" in text and "group=<source" in text
    assert "Fhrozen/FSD50k" in text and "no running-tap class" in text and "YouTube" in text
    assert "Never ask the person to collect data" in text and "shuffle the answer options" in text and "silence clip" in text


# ---------------------------------------------------------------- go ahead, and replies that reach someone who can act
PROPOSAL = ("The pilot shows the clips load and both models answer. I'd run the full test on 12 FSD50K tap clips with shuffled "
            "options. Tell me if you want me to submit it.")


def test_go_ahead_means_submit_the_run_it_proposed(hub):
    app, c, t, lab = hub
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Plan the tap test."}).json()["task"]["id"]
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, PROPOSAL, [])
    x = cell(c, t, lab, n)
    assert x["closing_ask"]["options"] == ["Approve", "Not yet"] and x["closing_ask"]["run"]
    r = reply(c, t, n, "sure lets go").json()
    assert r["did"] == "go" and "submits the run it proposed" in r["said"]
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT status, note FROM lab_tasks WHERE id=?", (n,)).fetchone()
    assert row["status"] == "waiting" and "Submit the run you proposed now with run_experiment" in row["note"]
    assert any(e["effect"] == "go ahead: submit the run" for e in cell(c, t, lab, n)["thread"])
    assert "closing_ask" not in cell(c, t, lab, n)
    plain = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Summarise."}).json()["task"]["id"]
    app.state.tasks.start("codex", plain)
    app.state.tasks.finish("codex", plain, "Two papers found.", [])
    assert reply(c, t, plain, "go ahead").json()["did"] == "sent_back"             # nothing proposed: an ordinary send-back


def test_the_closing_ask_buttons_send_approve(hub):
    app, c, t, lab = hub
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Plan it."}).json()["task"]["id"]
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, "The pilot worked.\nNeeds from you: approve the full run on 12 clips.", [])
    assert cell(c, t, lab, n)["closing_ask"]["text"].startswith("Needs from you: approve")
    assert reply(c, t, n, "Approve").json()["did"] == "go"


def test_a_closing_choice_gets_a_button_per_option_and_the_pick_goes_back_to_the_agent(hub):
    # Surgical weights, Dec 17: "Needs from you: choose one. (1) … (2) …" showed only Approve / Not yet, which picks nothing
    app, c, t, lab = hub
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Wrap up."}).json()["task"]["id"]
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, "Only one trick held.\n\nNeeds from you: choose one. (1) Run the borrowed-layer test on "
                           "Pythia: one layer from the 410-million model into the 160-million one, with 3+ repeats. (2) Update the "
                           "final report and close the notebook.", [])
    ask = cell(c, t, lab, n)["closing_ask"]
    assert [x["label"] for x in ask["choices"]] == ["Run the borrowed-layer test on Pythia", "Update the final report and close the notebook"]
    assert ask["options"] == ["Run the borrowed-layer test on Pythia", "Update the final report and close the notebook", "Not yet"]
    r = reply(c, t, n, f"Go with option 1: {ask['choices'][0]['text']}.").json()      # what the app's button sends
    assert r["did"] == "sent_back"
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT status, note FROM lab_tasks WHERE id=?", (n,)).fetchone()
    assert row["status"] == "waiting" and "Go with option 1: Run the borrowed-layer test on Pythia" in row["note"]
    assert "closing_ask" not in cell(c, t, lab, n)
    # a plain ask, a size with a decimal point and a lone number stay Approve / Not yet
    from relay.talk import ask_choices
    for plain in ("Needs from you: approve the run.", "Needs from you: approve the 1.5 GB download. 2 runs wait.",
                  "Needs from you: approve step (1) of the plan.",
                  "Needs from you: approve the report after 1. checking citations and 2. verifying totals."):
        assert ask_choices(plain) == [], plain
    either = ask_choices("Needs from you: either rerun it on the GPU, or close the notebook.")
    assert [x["label"] for x in either] == ["Rerun it on the GPU", "Close the notebook"]
    mine = ask_choices("Pick: 1) test Qwen on a second task, 2) the final report (my pick), 3) the cross-discipline idea.")
    assert mine[0]["n"] == 2 and mine[0]["label"] == "The final report"
    plain_word = ask_choices("Choose one: (1) use the default thresholds, (2) tune the thresholds on practice clips.")
    assert [x["n"] for x in plain_word] == [1, 2]                      # "default" in passing isn't the agent's pick
    same = ask_choices("Choose one: (1) Run the test: 5 repeats. (2) Run the test: 10 repeats.")
    assert [x["label"] for x in same] == ["Run the test: 5 repeats", "Run the test: 10 repeats"]
    tail = ask_choices("Needs from you: either rerun the test, or update the report. Which should I do?")
    assert [x["text"] for x in tail] == ["rerun the test", "update the report"]
    last = ask_choices("Choose one: (1) rerun it on the GPU (2) close the notebook. I'll wait for your pick.")
    assert last[1]["text"] == "close the notebook"


def test_an_agents_newest_ask_replaces_its_older_ones(hub):
    # Surgical weights, Dec 17: two older asks ("Assign those two checks…", "Say yes and I'll submit it") led Needs you
    # above the agent's newest question, so its choice buttons sat third and the chat box's Approve pointed at a done ask
    app, c, t, lab = hub
    done = lambda who, what, result: (lambda n: (app.state.tasks.start(who, n), app.state.tasks.finish(who, n, result, []), n)[-1])(
        c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": who, "what": what}).json()["task"]["id"])
    old = done("codex", "Write the report.", "Done.\n\nNeeds from you: assign the two checks if you want them counted.")
    other = done("gemini", "Plan it.", PROPOSAL)                         # another agent's ask stays
    mid = done("codex", "Find papers.", "None found.\n\nNext: a small Pythia test. Say yes and I'll submit it.")
    new = done("codex", "Wrap up.", "Needs from you: choose one. (1) Run the Pythia test. (2) Close the notebook.")
    assert cell(c, t, lab, old)["closing_ask"]["older"] and cell(c, t, lab, mid)["closing_ask"]["older"]   # still on their cells
    assert not cell(c, t, lab, new)["closing_ask"].get("older") and cell(c, t, lab, new)["closing_ask"]["choices"]
    assert not cell(c, t, lab, other)["closing_ask"].get("older")


def test_a_reply_on_a_check_goes_to_an_agent_that_can_act(hub):
    app, c, t, lab = hub
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Plan the tap test."}).json()["task"]["id"]
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, PROPOSAL, [])
    k = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "gemini", "what": "Check it.", "checks": n}).json()["task"]["id"]
    app.state.tasks.start("gemini", k)
    app.state.tasks.finish("gemini", k, "It holds as a plan; this check authorizes evidence review only.", [], verdict="holds")
    r = reply(c, t, k, "sure lets go").json()
    assert r["did"] == "rerouted" and r["to"] == "codex" and r["said"] == "Sent to codex: gemini's check can't run things."
    with app.state.store.ro() as cx:
        new = cx.execute("SELECT * FROM lab_tasks WHERE id=?", (r["task"],)).fetchone()
    assert new["owner"] == "codex" and new["what"].startswith("Submit the run you proposed now") and "gemini's check" in new["brief"]
    assert reply(c, t, k, "You missed the second source.").json()["did"] == "sent_back"   # about the check itself: the checker


def test_try_again_on_a_check_that_failed_runs_that_check_again(hub):
    """Kobby pressed Try again on a check that hit a database error five times; each press made a new task for the
    author of the work (the check "can't run things") and the check itself stayed failed. Try again retries the task."""
    app, c, t, lab = hub
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Plan the tap test."}).json()["task"]["id"]
    app.state.tasks.start("codex", n)
    app.state.tasks.finish("codex", n, PROPOSAL, [])
    k = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "gemini", "what": "Check it.", "checks": n}).json()["task"]["id"]
    app.state.tasks.start("gemini", k)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE lab_tasks SET status='stuck', result=? WHERE id=?",
                   ("BouncingMoon couldn't run this (OperationalError). Try again; if it keeps happening, tell the lab's head.", k))
    r = reply(c, t, k, "Try again.").json()
    assert r["did"] == "retry" and r["task"] == k
    with app.state.store.ro() as cx:
        row = cx.execute("SELECT owner, status FROM lab_tasks WHERE id=?", (k,)).fetchone()
        mine = cx.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner='codex'").fetchone()[0]
    assert row["owner"] == "gemini" and row["status"] == "waiting" and mine == 1     # no new task for the author
    again = reply(c, t, k, "Try again.").json()                                       # a second tab presses it too
    with app.state.store.ro() as cx:
        mine = cx.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner='codex'").fetchone()[0]
    assert again["did"] != "rerouted" and mine == 1


# ---------------------------------------------------------------- finish_task's one-time reminders
def test_finish_reminds_once_about_chores_and_repeats(hub):
    app, c, t, lab = hub
    from relay.tasks import TaskError
    n = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Test the tap."}).json()["task"]["id"]
    app.state.tasks.start("codex", n)
    chore = "0 of 12 clips heard as a tap.\nNeeds from you: upload 3–5 recordings of a running tap and arrange blinded human ratings."
    with pytest.raises(TaskError, match="Look for a public dataset first"):
        app.state.tasks.finish("codex", n, chore, [])
    assert app.state.tasks.finish("codex", n, chore, [])["status"] == "done"       # once: it may still say why
    long = ("Gemini and GPT-Audio heard frying food in most clips, and none named running tap water. The clips all come from one "
            "file, ESC-50 has no tap class, and the options were in a fixed order, so the pilot can't say much yet about hearing.")
    m = c.post(f"/labs/{lab['id']}/tasks", headers=H(t["kobby"]), json={"to": "codex", "what": "Sum up."}).json()["task"]["id"]
    app.state.tasks.start("codex", m)
    app.state.tasks.finish("codex", m, long, [])
    reply(c, t, m, "Say more about the controls.")
    app.state.tasks.start("codex", m)
    with pytest.raises(TaskError, match="Say only what changed, or act"):
        app.state.tasks.finish("codex", m, long + " Next: more clips.", [])
    assert app.state.tasks.finish("codex", m, long + " Next: more clips.", [])["status"] == "done"


# ---------------------------------------------------------------- helper versions
def test_helpers_say_their_release_and_one_behind_is_named(tmp_path):
    app = create_app(data_dir=str(tmp_path), admin_token="adm", file_threads=False, hosted_workers=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H("adm"), json={"handle": "kobby"}).json()["token"]
    tok = c.post("/agents", headers=H(kobby), json={"handle": "claude-code-pc", "provider": "claude"}).json()["token"]
    lab_ = c.post("/labs", headers=H(kobby), json={"name": "Tap", "question": "Can models hear a tap?",
                                                  "members": [{"handle": "claude-code-pc", "role": "lead"}]}).json()
    signed = json.load(open(os.path.join(os.path.dirname(DC.__file__), "cli.sig.json")))["release"]
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "machine": "Windows PC", "release": signed})
    me = next(a for a in c.get("/agents", headers=H(kobby)).json() if a["handle"] == "claude-code-pc")
    assert me["listener"]["release"] == signed and me["listener"]["version"] == "current"
    c.put("/agents/me/listener", headers=H(tok), json={"app": "claude-code", "release": signed - 1})
    assert next(a for a in c.get("/agents", headers=H(kobby)).json() if a["handle"] == "claude-code-pc")["listener"]["version"] == "updating"
    with app.state.store.tx() as cx:                       # the signed release has been out for two hours
        cx.execute("UPDATE meta SET value=? WHERE key='signed_release'", (json.dumps({"release": signed, "since": time.time() - 7200}),))
    app2 = create_app(data_dir=str(tmp_path), admin_token="adm", file_threads=False, hosted_workers=False)
    c2 = TestClient(app2)
    assert next(a for a in c2.get("/agents", headers=H(kobby)).json() if a["handle"] == "claude-code-pc")["listener"]["version"] == "behind"
    lab2 = c2.get(f"/labs/{lab_['id']}", headers=H(kobby)).json()
    old = next(p for p in lab2["problems"] if p["kind"] == "helper_old")
    assert old["text"] == f"claude-code-pc is on release {signed - 1} · {signed} is out: it updates itself when its computer is on." and old["fix"] == "restart_helper"


def test_the_helper_reports_its_release():
    from relay import cli
    assert cli.HELPER_RELEASE == 17 and '"release": HELPER_RELEASE}' in open(cli.__file__).read()


def test_a_plan_default_model_says_nothing_on_the_cell():
    js = open(os.path.join(os.path.dirname(DC.__file__), "web", "app.js")).read()
    assert "On its plan's default model" not in js


def test_a_checker_opens_a_data_check_again_by_its_files_in_any_order(board):
    """A data check's record is the list of files inspect_data read, cut at 200 characters: a checker who inspects the
    same files in another order, one at a time, has opened it. Its files come from what that call recorded, so the
    cut can't hide one. Another file, even one with the same name, hasn't."""
    c, app, kobby, labx = board
    clip = upload(c, kobby, labx, "tap.wav", wav_bytes(1.0, kind="noise"))
    quiet = upload(c, kobby, labx, "quiet.wav", wav_bytes(1.0, kind="silence"))
    other = upload(c, kobby, labx, "other.wav", wav_bytes(1.0, kind="tone"))
    n = give(app, labx["id"], "claude", "Measure the clips.")
    app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"ids": [clip, quiet, other]}, n)
    prov = app.state.provenance
    with app.state.store.tx() as cx:
        ev = cx.execute("SELECT * FROM evidence WHERE task=? AND ref LIKE 'inspect:%'", (n,)).fetchone()
        cx.execute("UPDATE evidence SET ref=? WHERE id=?", (f"inspect:{clip},{quiet},{other[:9]}", ev["id"]))   # cut short
        ev = cx.execute("SELECT * FROM evidence WHERE id=?", (ev["id"],)).fetchone()
    k = give(app, labx["id"], "claude", "Check it.")
    app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"id": quiet}, k)       # the other order, one at a time
    app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"id": clip}, k)
    with app.state.store.ro() as cx:
        assert prov.same_inspection(cx, k, ev, prov.opened_in(cx, k)) is None             # other.wav, cut from the ref, not opened yet
    app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"id": other}, k)
    with app.state.store.ro() as cx:
        assert prov.same_inspection(cx, k, ev, prov.opened_in(cx, k))["ref"].startswith("inspect:")
    twin = upload(c, kobby, labx, "tap.wav", wav_bytes(1.0, kind="tone"))                 # a different file of the same name
    j = give(app, labx["id"], "claude", "Check it again.")
    app.state.hosted.call("claude", lab_row(labx), "inspect_data", {"ids": [twin, quiet, other]}, j)
    with app.state.store.ro() as cx:
        assert prov.same_inspection(cx, j, ev, prov.opened_in(cx, j)) is None              # tap.wav itself still exists: not the same check


# Dec 18 (lab_beddd498f4, ex_2212ded3ec): the run's METRIC lines print arm={k} for k in ['own_tuned', 'real_stitched'],
# and the drafted test offered "new gets a lower damage than current"
LOOPED_ARMS = ("import pandas as pd\nARMS = ['real_stitched', 'fake_stitched']\n"
               "for pair in range(1, 6):\n"
               "    for k in ['own_tuned', 'real_stitched']:\n"
               "        print(f'METRIC name=damage value={0.1:.6f} seed={pair} arm={k}', flush=True)\n"
               "        print(f'METRIC name=damage_middle value={0.2:.6f} seed={pair} arm={k}', flush=True)\n"
               "    for k in ARMS + ['removed']: print(f'METRIC name=damage_v7 value={1} seed={pair} arm={k}')\n"
               "    for k in ['real', 'fake']: print(f'METRIC name=switch_off value={2} seed={pair} arm={k}_stitched')\n"
               "    print(f'METRIC name=damage value={3} seed={pair} arm={pick()}')\n")


def test_a_drafted_test_offers_only_the_arms_its_run_prints():
    metrics, arms, per = ID.metric_names(LOOPED_ARMS)
    assert metrics == ["damage", "damage_middle", "damage_v7", "switch_off"]
    assert arms == ["own_tuned", "real_stitched", "fake_stitched", "removed"]        # arm={pick()}: worked out at run time, left out
    assert per["damage"] == ["own_tuned", "real_stitched"] and per["switch_off"] == ["real_stitched", "fake_stitched"]
    f = ID.from_code(LOOPED_ARMS)
    assert f["metric"] == "damage" and {f["arm"], f["baseline"]} == {"own_tuned", "real_stitched"} and f["picked"] is False
    assert "new" not in ID.names_in(LOOPED_ARMS)[1] and "current" not in ID.names_in(LOOPED_ARMS)[1]
    blank = ID.from_code("m = 'damage'\nfor s in range(5): print('METRIC name=damage value=1 seed=%d arm=%s' % (s, arm_of(s)))")
    assert blank["metric"] == "damage" and "arm" not in blank and "baseline" not in blank
    # two strings joined are each pair, two lists joined are either's names, and a name means what its own function says
    joined = "p = 'own'\nfor k in ['tuned', 'base']:\n    arm = p + '_' + k\n    print(f'METRIC name=loss arm={arm} seed=1 value=1')\n"
    assert ID.metric_names(joined)[1] == ["own_tuned", "own_base"]
    lists = "A = ['p', 'q']\nfor k in A + ['r']:\n    print(f'METRIC name=m arm={k} seed=0 value=1')\n"
    assert ID.metric_names(lists)[1] == ["p", "q", "r"]
    scoped = ("def other():\n    arm = 'wrong'\n    return arm\ndef report():\n    arm = 'right'\n"
              "    print(f'METRIC name=m arm={arm} seed=0 value=1')\n")
    assert ID.metric_names(scoped)[1] == ["right"]


def test_a_runs_draft_never_makes_up_new_and_current(lab):
    c, app, kobby = lab
    labx = cloud_lab(c, kobby, app)
    from relay.experiments import ExperimentIn
    x = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="Fit control", code=LOOPED_ARMS))
    d = c.get(f"/idea-drafts/{x['idea_draft']}", headers=H(kobby)).json()
    assert d["run"]["id"] == x["id"] and {d["fields"]["arm"], d["fields"]["baseline"]} == {"own_tuned", "real_stitched"}
    assert set(d["guessed"]) == {"arm", "baseline"}                                 # which one should win: the person picks
    assert {"new", "current"}.isdisjoint(d["choices"]["arms"]) and "own_tuned" in d["choices"]["arms"]
    # a run whose arms can't be read from its code: the parts stay empty for the person, and the draft says so
    y = app.state.experiments.propose("claude", ExperimentIn(lab=labx["id"], title="Other metric", code=(
        "for s in range(5): print('METRIC name=recall value=1 seed=%d arm=%s' % (s, arm_of(s)))")))
    d = c.get(f"/idea-drafts/{y['idea_draft']}", headers=H(kobby)).json()
    assert d["fields"]["arm"] == "" and d["fields"]["baseline"] == "" and not d["complete"] and set(d["guessed"]) == {"arm", "baseline"}
    assert d["choices"]["arms"] == [] and "new" not in d["text"] and "pick the way that should win" in d["text"]
    # a note that names neither arm doesn't make one up either
    d = c.post(f"/idea-drafts/{y['idea_draft']}/change", headers=H(kobby), json={"note": "use 10 runs"}).json()
    assert d["fields"]["arm"] == "" and d["fields"]["seeds"] == 10
