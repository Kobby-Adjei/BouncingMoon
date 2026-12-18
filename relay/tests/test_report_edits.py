"""The report after it's written (Dec 18): a person asks the lead for changes, with notes on its sentences, and the
revision is the report's next version, the old one kept; and the report is read aloud with the person's own ElevenLabs
key, made once per version, tables, charts and code announced, never read. ElevenLabs is never called here."""
import base64
import json
import os
import time

import pytest

from relay import report as R
from relay.tests.test_cells import person
from relay.tests.test_persons_word import H, give, hub  # noqa: F401  (hub is a fixture)

REPORT = """# Short-first ordering on long documents

We asked whether **short-first** ordering helps a 1B model[^1]. See [the run](https://example.com/run/1) for numbers.

| arm | accuracy |
|-----|----------|
| short-first | 0.71 |

- It held at 1B.
- It didn't hold at 7B.

![Accuracy by arm](chart.png)

```python
print("hi")
```

> A quote to end on.
"""


def write_report(app, lab, text=REPORT, result="Report written.", n=None, c=None, t=None):
    """The lead writes report.md in a task of its own (a new task unless n is given)."""
    if n is None:
        n = give(c, t, lab, what="Write the final report.")
    app.state.tasks.start("lead", n)
    m = app.state.files.from_text("lead", "report.md", text)
    app.state.tasks.finish("lead", n, result, [m["id"]])
    return n, m["id"]


def qs(c, t, lab):
    return c.get(f"/labs/{lab['id']}/questions", headers=H(t["kobby"])).json()


# ---------------------------------------------------------------- ask for changes
def test_changes_go_to_the_lead_and_its_revision_is_version_2_with_version_1_kept(hub):
    app, c, t, lab = hub
    lid = lab["id"]
    n, v1 = write_report(app, lab, c=c, t=t)
    st = c.get(f"/labs/{lid}/report?file={v1}", headers=H(t["kobby"])).json()
    assert st["version"] == 1 and st["older"] == [] and st["changed"] is None and st["asking"] is None and st["lead"] == "lead"
    assert st["listen"] == {"status": "none", "key": False}
    r = c.post(f"/labs/{lid}/report/changes", headers=H(t["kobby"]), json={
        "file": v1, "text": "Make the summary shorter.",
        "notes": [{"quote": "We asked whether short-first ordering helps a 1B model.", "text": "Say which dataset."}]})
    assert r.status_code == 200, r.text
    m = r.json()["task"]
    assert r.json()["said"] == "Sent to lead. report.md becomes version 2, and version 1 stays."
    with app.state.store.ro() as db:
        x = db.execute("SELECT * FROM lab_tasks WHERE id=?", (m,)).fetchone()
    assert x["owner"] == "lead" and x["giver"] == "kobby" and x["purpose"] == "report" and x["from_task"] == n
    assert "Make the summary shorter." in x["what"] and "On “We asked whether short-first ordering helps a 1B model.”: Say which dataset." in x["what"]
    assert "under the same name, report.md, so it becomes version 2 (version 1 is kept)" in x["brief"]
    assert "Start your result with one short line that says what changed." in x["brief"]
    # Your questions: the request, its notes, and that the lead has it
    q = next(k for k in qs(c, t, lab)["items"] if k["kind"] == "report")
    assert q["text"] == "Make the summary shorter." and q["notes"][0]["text"] == "Say which dataset." and q["state"] == "queued"
    assert q["owner"] == "lead" and q["on"] == "the report"
    st = c.get(f"/labs/{lid}/report?file={v1}", headers=H(t["kobby"])).json()
    assert st["asking"]["task"] == m and st["asking"]["owner"] == "lead"
    # one request at a time
    again = c.post(f"/labs/{lid}/report/changes", headers=H(t["kobby"]), json={"file": v1, "text": "And the title."})
    assert again.status_code == 400 and "still making the changes" in again.json()["detail"]
    # the lead revises the same file: version 2, version 1 kept
    _, v2 = write_report(app, lab, REPORT.replace("We asked", "On the PG-19 dataset we asked"), "Shortened the summary and named PG-19.\nThe rest stays.", n=m)
    st = c.get(f"/labs/{lid}/report?file={v2}", headers=H(t["kobby"])).json()
    assert st["version"] == 2 and [o["id"] for o in st["older"]] == [v1] and st["older"][0]["version"] == 1
    assert st["changed"] == "Shortened the summary and named PG-19." and st["asking"] is None
    names = [f for f in c.get(f"/labs/{lid}/files", headers=H(t["kobby"])).json()["files"] if f["name"] == "report.md"]
    assert len(names) == 1 and names[0]["id"] == v2 and names[0]["versions"] == 2
    q = next(k for k in qs(c, t, lab)["items"] if k["kind"] == "report")
    assert q["state"] in ("new", "answered") and q["answer"]["text"].startswith("Shortened the summary")


def test_only_people_in_the_notebook_may_ask_for_changes(hub):
    app, c, t, lab = hub
    lid = lab["id"]
    _, v1 = write_report(app, lab, c=c, t=t)
    body = {"file": v1, "text": "Shorter, please."}
    assert c.post(f"/labs/{lid}/report/changes", headers=H(t["doubter"]), json=body).status_code == 400   # an agent: no
    ama = person(c, t["kobby"], "ama")
    assert c.post(f"/labs/{lid}/report/changes", headers=H(ama), json=body).status_code == 400              # not in it: no
    c.post(f"/labs/{lid}/members", headers=H(t["kobby"]), json={"handle": "ama", "role": "researcher"})
    r = c.post(f"/labs/{lid}/report/changes", headers=H(ama), json=body)                                      # a member: yes
    assert r.status_code == 200, r.text
    assert c.post(f"/labs/{lid}/report/changes", headers=H(t["kobby"]), json={"file": v1}).status_code == 400  # nothing said
    other = app.state.files.from_text("kobby", "notes.md", "# Notes")
    with app.state.store.tx() as db:
        app.state.labs.attach(db, lid, "kobby", [other["id"]])
    bad = c.post(f"/labs/{lid}/report/changes", headers=H(t["kobby"]), json={"file": other["id"], "text": "x"})
    assert bad.status_code == 400 and "isn't one of this notebook's reports" in bad.json()["detail"]


# ---------------------------------------------------------------- the spoken text
def test_the_spoken_text_announces_tables_charts_and_code_and_strips_marks():
    parts = R.narration(REPORT)
    said = [(p["kind"], p["text"]) for p in parts]
    assert said == [
        ("heading", "Short-first ordering on long documents"),
        ("p", "We asked whether short-first ordering helps a 1B model. See the run for numbers."),
        ("table", "Read the table below."),
        ("item", "It held at 1B."), ("item", "It didn't hold at 7B."),
        ("chart", "See the chart below."),
        ("code", "See the code below."),
        ("quote", "A quote to end on.")]
    assert [p["b"] for p in parts] == [0, 1, 2, 3, 3, 4, 5, 6] and [p["i"] for p in parts][3:5] == [0, 1]
    assert R.narration("```vega\n{}\n```")[0]["text"] == "See the chart below."


def test_a_long_paragraph_is_cut_at_its_sentences_and_parts_go_together_in_requests():
    long = " ".join(f"Sentence number {k} says something." for k in range(400))
    parts = [{"text": "Title", "said": False}, {"text": long, "said": False}]
    ps = R.pieces(parts, 500)
    assert all(len(x[2]) <= 500 for x in ps) and ps[0] == (0, 0, "Title")
    assert " ".join(x[2] for x in ps if x[0] == 1) == long
    assert all(long[s:s + len(x)] == x for n, s, x in ps if n == 1)
    reqs = R.batches(ps, 500)
    assert all(len(text) <= 500 for text, _ in reqs)
    for text, spans in reqs:
        for n, s, off, ln in spans:
            assert text[off:off + ln] == parts[n]["text"][s:s + ln]


def frame_mp3(seconds):
    """A real MPEG-1 layer III stream of silence: 64 kbps, 44.1 kHz, 208-byte frames of 1152 samples."""
    frames = int(seconds * 44100 / 1152)
    return b"ID3\x03\x00\x00\x00\x00\x00\x0a" + b"\x00" * 10 + (b"\xff\xfb\x50\xc4" + b"\x00" * 204) * frames


def test_mp3_length_comes_from_its_frames():
    assert abs(R.mp3_seconds(frame_mp3(2.0)) - 2.0) < 0.05 and R.mp3_seconds(b"not audio") == 0


# ---------------------------------------------------------------- read aloud
class FakeEleven:
    """ElevenLabs as the hub sees it: speech with a time for each character."""
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __call__(self, method, path, key, body=None, timeout=90):
        self.calls.append((method, path, key, body))
        if self.fail:
            raise R.said(*self.fail)
        if path == "/v1/user":
            return {"subscription": {}}
        text = body["text"]
        secs = len(text) * 0.05
        return {"audio_base64": base64.b64encode(frame_mp3(secs)).decode(),
                "alignment": {"characters": list(text), "character_start_times_seconds": [k * 0.05 for k in range(len(text))],
                              "character_end_times_seconds": [(k + 1) * 0.05 for k in range(len(text))]}}


def until_ready(c, tok, lid, fid, want=("ready", "failed")):
    for _ in range(100):
        x = c.get(f"/labs/{lid}/report/listen?file={fid}", headers=H(tok)).json()
        if x["status"] in want:
            return x
        time.sleep(0.05)
    raise AssertionError(x)


def test_listen_needs_your_own_key_and_makes_the_audio_once_per_version(hub, monkeypatch):
    app, c, t, lab = hub
    lid = lab["id"]
    fake = FakeEleven()
    monkeypatch.setattr(R, "_http", fake)
    _, v1 = write_report(app, lab, c=c, t=t)
    r = c.post(f"/labs/{lid}/report/listen", headers=H(t["kobby"]), json={"file": v1})
    assert r.status_code == 400 and r.json()["detail"] == "Add your ElevenLabs key to listen."
    assert c.post("/me/keys/elevenlabs", headers=H(t["kobby"]), json={"key": "sk_test_listen_123456"}).status_code == 200
    keys = c.get("/me/keys", headers=H(t["kobby"])).json()
    g = next(x for x in keys["groups"] if x["id"] == "elevenlabs")
    assert g["section"] == "voice" and g["keys"][0]["last4"] == "3456" and "sk_test" not in json.dumps(keys)
    assert fake.calls[-1][:3] == ("GET", "/v1/user", "sk_test_listen_123456")
    st = c.get(f"/labs/{lid}/report?file={v1}", headers=H(t["kobby"])).json()
    assert st["listen"] == {"status": "none", "key": True}
    first = c.post(f"/labs/{lid}/report/listen", headers=H(t["kobby"]), json={"file": v1}).json()
    assert first["status"] in ("making", "ready") and first["total"] == 8
    x = until_ready(c, t["kobby"], lid, v1)
    assert x["status"] == "ready", x
    speech = [k for k in fake.calls if k[0] == "POST"]
    assert len(speech) == 1 and speech[0][1] == f"/v1/text-to-speech/{R.VOICE}/with-timestamps?output_format={R.FORMAT}"
    assert speech[0][3]["model_id"] == R.MODEL and "Read the table below." in speech[0][3]["text"]
    assert "0.71" not in speech[0][3]["text"] and "print" not in speech[0][3]["text"] and "example.com" not in speech[0][3]["text"]
    parts = x["parts"]
    assert len(parts) == 8 and parts[0]["start"] == 0 and all(p["end"] > p["start"] for p in parts)
    assert all(a["start"] < b["start"] for a, b in zip(parts, parts[1:]))
    p = parts[1]
    assert [p["text"][w[2]:w[3]] for w in p["words"]][:3] == ["We", "asked", "whether"] and parts[2]["words"] == []
    # the audio is one of the notebook's files, and the person can download it
    f = next(f for f in c.get(f"/labs/{lid}/files", headers=H(t["kobby"])).json()["files"] if f["id"] == x["audio"])
    assert f["name"] == "report-read-aloud-v1.mp3"
    assert c.get(f"/files/{x['audio']}/original", headers=H(t["kobby"])).content[:3] == b"\xff\xfb\x50"
    # a replay, by anyone in the notebook, even without a key, costs nothing
    ama = person(c, t["kobby"], "ama")
    c.post(f"/labs/{lid}/members", headers=H(t["kobby"]), json={"handle": "ama", "role": "researcher"})
    again = c.post(f"/labs/{lid}/report/listen", headers=H(ama), json={"file": v1}).json()
    assert again["status"] == "ready" and again["audio"] == x["audio"] and len([k for k in fake.calls if k[0] == "POST"]) == 1
    assert c.post(f"/labs/{lid}/report/listen", headers=H(t["lead"]), json={"file": v1}).status_code == 400    # an agent: no


def test_elevenlabs_errors_are_said_plainly_and_a_refused_key_is_marked(hub, monkeypatch):
    app, c, t, lab = hub
    lid = lab["id"]
    monkeypatch.setattr(R, "_http", FakeEleven())
    _, v1 = write_report(app, lab, c=c, t=t)
    assert c.post("/me/keys/elevenlabs", headers=H(t["kobby"]), json={"key": "sk_test_listen_123456"}).status_code == 200
    monkeypatch.setattr(R, "_http", FakeEleven(fail=(401, {"status": "quota_exceeded", "message": "sk_test_listen_123456 over"})))
    c.post(f"/labs/{lid}/report/listen", headers=H(t["kobby"]), json={"file": v1})
    x = until_ready(c, t["kobby"], lid, v1)
    assert x["status"] == "failed" and x["error"].startswith("Your ElevenLabs account has no characters left this month.")
    monkeypatch.setattr(R, "_http", FakeEleven(fail=(401, {"status": "invalid_api_key"})))
    c.post(f"/labs/{lid}/report/listen", headers=H(t["kobby"]), json={"file": v1})
    x = until_ready(c, t["kobby"], lid, v1)
    assert x["error"] == "ElevenLabs didn't accept your key. Check it in Keys, or add a new one."
    g = next(x for x in c.get("/me/keys", headers=H(t["kobby"])).json()["groups"] if x["id"] == "elevenlabs")
    assert g["keys"][0]["status"] == "bad"
    bad = c.post("/me/keys/elevenlabs/add", headers=H(t["kobby"]), json={"key": "sk_wrong_key_99999"})
    assert bad.status_code == 400 and "didn't take that key" in bad.json()["detail"] and "sk_wrong" not in bad.text


def test_a_new_version_makes_new_audio(hub, monkeypatch):
    app, c, t, lab = hub
    lid = lab["id"]
    fake = FakeEleven()
    monkeypatch.setattr(R, "_http", fake)
    n, v1 = write_report(app, lab, c=c, t=t)
    app.state.vault.add("kobby", R.KEY_KIND, "api.elevenlabs.io", "sk_test_listen_123456")
    c.post(f"/labs/{lid}/report/listen", headers=H(t["kobby"]), json={"file": v1})
    a1 = until_ready(c, t["kobby"], lid, v1)["audio"]
    m = c.post(f"/labs/{lid}/report/changes", headers=H(t["kobby"]), json={"file": v1, "text": "Shorter."}).json()["task"]
    _, v2 = write_report(app, lab, "# Shorter\n\nOne line.", "Cut it to one line.", n=m)
    c.post(f"/labs/{lid}/report/listen", headers=H(t["kobby"]), json={"file": v2})
    x = until_ready(c, t["kobby"], lid, v2)
    assert x["audio"] != a1 and [p["text"] for p in x["parts"]] == ["Shorter", "One line."]
    assert len([k for k in fake.calls if k[0] == "POST"]) == 2


@pytest.mark.parametrize("status,detail,words", [
    (401, {"status": "missing_permissions"}, "isn't allowed to make speech"),
    (429, {"status": "too_many_concurrent_requests"}, "busy"),
    (404, {"status": "voice_not_found"}, "doesn't have the voice")])
def test_elevenlabs_codes_in_words(status, detail, words):
    assert words in str(R.said(status, detail))


def test_the_spoken_parts_point_at_the_same_blocks_the_reader_draws():
    """The hub cuts the report into blocks as the app's mdNodes does, so a part's place (b) is the reader's node there."""
    from relay.tests.test_web import _cut_js, _node, app_files
    js, _ = app_files()
    texts = [REPORT, "Plain words.\n- one\n- two\nmore words\n\n> q1\n> q2\n\n#####  not a heading\n## a heading\n|a|b|\n|-|-|\n|1|2|\n\n```\nx\n```\n![c](c.png)"]
    got = _node(r"""
const h = (tag, props, ...kids) => ({ tag, props: props || {}, kids: kids.flat(3).filter((k) => k != null && k !== false) });
const ui = { data: [] }, KEY = "k", enc = encodeURIComponent, fetch = () => new Promise(() => {});
const tableKit = undefined, cellState = () => "", hashText = (s) => s;
""" + js[js.index("function mdInline(s)"):js.index("// a chart in the report: one of the notebook's files")] + _cut_js(js, "function mdFigure(") + _cut_js(js, "function fileImage(") + r"""
console.log(JSON.stringify(%s.map((t) => mdNodes(t).map((n) => n.tag))));
""" % json.dumps(texts))
    kinds = {"heading": "h", "p": "p", "quote": "blockquote", "list": "ul|ol", "table": "table", "figure": "figure", "code": "pre"}
    for t, tags in zip(texts, got):
        mine = R.blocks(t)
        assert len(mine) == len(tags), (mine, tags)
        for (k, _), tag in zip(mine, tags):
            assert any(tag.startswith(x) for x in kinds[k].split("|")), (k, tag)


def test_listen_after_a_failure_never_pays_twice_for_words_already_read(hub, monkeypatch):
    app, c, t, lab = hub
    lid = lab["id"]
    monkeypatch.setattr(R, "_http", FakeEleven())
    long = REPORT + "\n\n" + "\n\n".join(f"Paragraph {k} says something plain about the result in a full sentence. " * 6
                                         for k in range(12))
    _, v1 = write_report(app, lab, text=long, c=c, t=t)
    assert c.post("/me/keys/elevenlabs", headers=H(t["kobby"]), json={"key": "sk_test_listen_123456"}).status_code == 200
    first = FakeEleven()
    n = {"k": 0}

    def flaky(method, path, key, body=None, timeout=90):
        if method == "POST":
            n["k"] += 1
            if n["k"] == 2:                                   # the second request fails, after the first was read (and paid)
                raise R.said(500, {"status": "server_error"})
        return first(method, path, key, body, timeout)
    monkeypatch.setattr(R, "_http", flaky)
    c.post(f"/labs/{lid}/report/listen", headers=H(t["kobby"]), json={"file": v1})
    assert until_ready(c, t["kobby"], lid, v1)["status"] == "failed"
    read = [k[3]["text"] for k in first.calls if k[0] == "POST"]
    assert len(read) == 1
    again = FakeEleven()
    monkeypatch.setattr(R, "_http", again)
    c.post(f"/labs/{lid}/report/listen", headers=H(t["kobby"]), json={"file": v1})
    x = until_ready(c, t["kobby"], lid, v1)
    assert x["status"] == "ready", x
    sent = [k[3]["text"] for k in again.calls if k[0] == "POST"]
    assert sent and read[0] not in sent                        # the batch already read wasn't sent again
    assert not os.path.exists(app.state.report._parts_dir(v1))   # made: the kept batches are gone


def test_audio_stays_the_notebooks_after_the_person_who_pressed_listen_leaves(hub, monkeypatch):
    app, c, t, lab = hub
    lid = lab["id"]
    monkeypatch.setattr(R, "_http", FakeEleven())
    _, v1 = write_report(app, lab, c=c, t=t)
    ama = person(c, t["kobby"], "ama")
    c.post(f"/labs/{lid}/members", headers=H(t["kobby"]), json={"handle": "ama", "role": "researcher"})
    assert c.post("/me/keys/elevenlabs", headers=H(ama), json={"key": "sk_test_listen_654321"}).status_code == 200
    c.post(f"/labs/{lid}/report/listen", headers=H(ama), json={"file": v1})
    x = until_ready(c, ama, lid, v1)
    assert x["status"] == "ready"
    assert c.get(f"/files/{x['audio']}/original", headers=H(ama)).status_code == 200
    assert c.delete(f"/labs/{lid}/members/ama", headers=H(t["kobby"])).status_code == 200
    assert c.get(f"/files/{x['audio']}/original", headers=H(ama)).status_code in (400, 403, 404)   # refused, as any file not theirs
    assert c.get(f"/files/{x['audio']}/original", headers=H(t["kobby"])).status_code == 200
