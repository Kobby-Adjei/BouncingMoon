"""A run calls AI models through the hub (modelcalls.py): the head's key never enters the machine, only a token for that
run does, which dies with it; only each provider's model endpoint is forwarded; a person approves the providers and the
cap, never an agent; the cap and the lab's limit stop calls; every call is recorded, and the receipt carries the record.
Every provider is a fake here: nothing reaches the network."""
import hashlib
import io
import json
import os
import types
import urllib.error

import pytest

from relay import modelcalls as MC
from relay import receipt as RC
from relay import sandbox as SB
from relay.tests.test_hosted import SCRIPT, H, lab, setup, until  # noqa: F401  (lab is a fixture)

GEMINI_KEY = "AIza-gemini-secret-key-0001"
CLAUDE_KEY = "sk-ant-real-secret-123"            # the one setup() saves
BOXES: list = []
FLASH = "v1beta/models/gemini-3-flash-preview:generateContent"     # priced from Google's page: 0.50 / 3.00, audio 1.00
AUDIO = "UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA="   # a tiny wav, base64


class Box(SB.LocalBox):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        BOXES.append(self)


def gem_reply(tin=1000, tout=50, audio=800, text="dog, then rain"):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": tin, "candidatesTokenCount": tout,
                              "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": audio}, {"modality": "TEXT", "tokenCount": tin - audio}]}}


class Provider:
    """Stands in for every provider's API: plays `replies` in order (a (status, dict) or an exception), records each call."""
    def __init__(self):
        self.calls, self.replies = [], []

    def __call__(self, url, headers, data, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "data": data})
        r = self.replies.pop(0) if self.replies else (200, gem_reply())
        if isinstance(r, Exception):
            raise r
        return r[0], json.dumps(r[1]).encode()


def gem_body(text="Which sounds, in order?", out=100):
    """A small call: its worst case (about 80 tokens in, `out` out, no thinking) is a fraction of a cent."""
    return {"contents": [{"role": "user", "parts": [{"text": text}, {"inlineData": {"mimeType": "audio/wav", "data": AUDIO}}]}],
            "generationConfig": {"maxOutputTokens": out, "thinkingConfig": {"thinkingBudget": 0}}}


WAIT = ("import os, json, time\n"
        "open('seen.tmp', 'w').write(json.dumps(dict(os.environ)))\n"
        "os.replace('seen.tmp', 'seen.json')\n"
        "print('token', os.environ.get('BM_MODEL_TOKEN'))\n"
        "for _ in range(400):\n"
        "    if os.path.exists('stop'):\n"
        "        break\n"
        "    time.sleep(0.05)\n"
        "print('done')\n")


@pytest.fixture
def hub(lab, monkeypatch):
    c, app, kobby = lab
    for v in ("RELAY_MODEL_URL", "RELAY_PUBLIC_URL", "RAILWAY_PUBLIC_DOMAIN"):
        monkeypatch.delenv(v, raising=False)
    BOXES.clear()
    p = Provider()
    app.state.cloud.Box = Box
    app.state.modelcalls.base = "https://hub.test"
    app.state.modelcalls.send = p
    labx = setup(c, kobby)
    assert c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"}).status_code == 200
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"}).status_code == 200
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "gemini", "key": GEMINI_KEY}).json()["saved"]
    return types.SimpleNamespace(c=c, app=app, kobby=kobby, lab=labx, p=p)


def propose(t, models=("gemini",), cap=None, code=WAIT, lab=None):
    r = t.c.post("/experiments", headers=H(t.kobby), json={"lab": (lab or t.lab)["id"], "title": "Hear the clips", "code": code,
                                                           "models": list(models), **({"model_cap": cap} if cap else {})})
    assert r.status_code == 200, r.text
    return r.json()


def start(t, models=("gemini",), cap=None, code=WAIT, lab=None):
    """Propose, approve as the head, and wait until the run is inside its machine: (run id, its environment, its box)."""
    x = propose(t, models, cap, code, lab)
    assert x["status"] == "proposed"
    n = len(BOXES)
    a = t.c.post(f"/experiments/{x['id']}/approve", headers=H(t.kobby), json={})
    assert a.status_code == 200, a.text
    box = until(lambda: BOXES[n] if len(BOXES) > n and os.path.exists(os.path.join(BOXES[n].dir, "seen.json")) else None)
    env = json.load(open(os.path.join(box.dir, "seen.json")))
    return x["id"], env, box


def end(t, eid, box):
    open(os.path.join(box.dir, "stop"), "w").close()
    return until(lambda: (lambda e: e if e["status"] in ("done", "failed", "stopped") else None)(t.c.get(f"/experiments/{eid}", headers=H(t.kobby)).json()))


def call(t, eid, tok, provider="gemini", path=FLASH, body=None, raw=None):
    return t.c.post(f"/v1/model-proxy/{eid}/{provider}/{path}", headers={"Authorization": f"Bearer {tok}"} if tok else {},
                    content=raw if raw is not None else json.dumps(body if body is not None else gem_body()))


# ---------------------------------------------------------------- the key stays in the hub
def test_the_key_never_enters_the_run_its_output_or_its_errors(hub):
    t = hub
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    assert tok.startswith("bmm_") and env["BM_MODEL_URL"] == f"https://hub.test/v1/model-proxy/{eid}"
    assert env["BM_MODEL_PROVIDERS"] == "gemini" and env["BM_MODEL_CAP"] == "2.00"
    dumped = json.dumps(env)
    assert GEMINI_KEY not in dumped and CLAUDE_KEY not in dumped                     # no key anywhere in the machine
    assert box.hosts == ["hub.test"] and box.network is False                          # it reaches the hub and nothing else
    assert os.path.exists(os.path.join(box.dir, "bm.py"))
    for root, _, names in os.walk(box.dir):
        for name in names:
            assert GEMINI_KEY.encode() not in open(os.path.join(root, name), "rb").read()

    r = call(t, eid, tok)                                                              # the call goes out with the key added there
    assert r.status_code == 200 and r.json()["candidates"][0]["content"]["parts"][0]["text"] == "dog, then rain"
    sent = t.p.calls[-1]
    assert sent["url"] == "https://generativelanguage.googleapis.com/" + FLASH
    assert sent["headers"]["x-goog-api-key"] == GEMINI_KEY and "Authorization" not in sent["headers"]
    assert GEMINI_KEY not in sent["url"] and tok not in json.dumps(sent["headers"])    # the run's token stays with the hub

    t.p.replies = [(400, {"error": {"message": f"API key not valid: {GEMINI_KEY}"}}), RuntimeError(f"connection reset using {GEMINI_KEY}")]
    bad = call(t, eid, tok)
    assert bad.status_code == 400 and GEMINI_KEY not in bad.text and "[key]" in bad.text
    boom = call(t, eid, tok)
    assert boom.status_code == 502 and GEMINI_KEY not in boom.text and "[key]" in boom.text

    x = end(t, eid, box)
    assert x["status"] == "done" and "[run token]" in x["log"] and tok not in x["log"]
    everything = json.dumps(x) + t.c.get(f"/labs/{t.lab['id']}/notebook", headers=H(t.kobby)).text \
        + t.c.get(f"/labs/{t.lab['id']}", headers=H(t.kobby)).text
    assert GEMINI_KEY not in everything and CLAUDE_KEY not in everything
    assert call(t, eid, tok).status_code == 401                                        # the token died with the run


# ---------------------------------------------------------------- tokens
def test_a_call_needs_this_runs_live_token(hub):
    t = hub
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    assert call(t, eid, None).status_code == 401
    assert call(t, eid, "bmm_" + "x" * 43).status_code == 401
    assert call(t, eid, "rly_sess_whatever").status_code == 401
    t.c.post("/hosted/keys", headers=H(t.kobby), json={"provider": "openai", "key": "sk-openai-secret-0001"})
    with t.app.state.store.ro() as c:                                    # a person's own session is not a run token
        assert c.execute("SELECT COUNT(*) FROM model_tokens").fetchone()[0] == 1

    other = t.c.post("/labs", headers=H(t.kobby), json={"name": "Other", "question": "Rain or wind?"}).json()
    assert t.c.put(f"/labs/{other['id']}", headers=H(t.kobby), json={"runtime": "cloud"}).status_code == 200
    eid2, env2, box2 = start(t, lab=other)
    tok2 = env2["BM_MODEL_TOKEN"]
    assert tok2 != tok
    wrong = call(t, eid2, tok)                                          # lab A's run token at lab B's run
    assert wrong.status_code == 403 and "another run" in wrong.json()["error"]["message"]
    assert call(t, eid, tok2).status_code == 403
    assert call(t, eid2, tok2).status_code == 200 and call(t, eid, tok).status_code == 200

    with t.app.state.store.tx() as c:                                   # past its time: expired, even with the run going
        c.execute("UPDATE model_tokens SET expires=? WHERE experiment=?", (t.app.state.modelcalls.hub.now() - 1, eid2))
    gone = call(t, eid2, tok2)
    assert gone.status_code == 401 and "expired" in gone.json()["error"]["message"]

    assert t.c.post(f"/experiments/{eid}/stop", headers=H(t.kobby)).status_code == 200
    assert call(t, eid, tok).status_code == 401                         # stopping the run ends its calls at once
    end(t, eid, box), end(t, eid2, box2)
    with t.app.state.store.ro() as c:
        assert c.execute("SELECT COUNT(*) FROM model_tokens WHERE revoked IS NULL").fetchone()[0] == 0
    assert len(t.p.calls) == 2


# ---------------------------------------------------------------- only the model endpoints, only the approved providers
def test_only_the_approved_providers_model_endpoints_are_forwarded(hub, monkeypatch):
    t = hub
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    no = lambda r, status: r.status_code == status and r.json()["error"]["by"] == "BouncingMoon"
    assert no(call(t, eid, tok, "openai", "v1/chat/completions", {"model": "gpt-4o-audio-preview", "messages": []}), 403)
    assert no(call(t, eid, tok, "gemini", "v1beta/files"), 404)
    assert no(call(t, eid, tok, "gemini", "v1beta/models/gemini-3-flash-preview:streamGenerateContent"), 404)
    assert no(call(t, eid, tok, "gemini", "v1beta/models/../../v1beta/files"), 404)
    assert no(call(t, eid, tok, "gemini", "v1beta/models/gpt-4o:generateContent"), 400)            # not a Gemini model
    assert no(call(t, eid, tok, "gemini", FLASH, {**gem_body(), "tools": [{"google_search": {}}]}), 400)
    assert no(call(t, eid, tok, "gemini", FLASH, {**gem_body(), "generationConfig": {"responseModalities": ["AUDIO"]}}), 400)
    assert no(call(t, eid, tok, "gemini", FLASH, {"contents": [{"parts": [{"fileData": {"fileUri": "https://x.test/a.wav"}}]}]}), 400)
    assert no(call(t, eid, tok, "gemini", FLASH, raw=b"not json"), 400)
    assert no(call(t, eid, tok, "evil", "v1/anything"), 403)
    monkeypatch.setattr(MC, "REQUEST_MAX", 100)
    big = call(t, eid, tok)
    assert big.status_code == 413 and "MB" in big.json()["error"]["message"]
    assert t.p.calls == []                                                           # none of it reached a provider
    with t.app.state.store.ro() as c:                                                # each refusal is on the run's record
        assert c.execute("SELECT COUNT(*) FROM model_calls WHERE experiment=? AND sent=0", (eid,)).fetchone()[0] == 11
    end(t, eid, box)

    # each provider's one endpoint, by path, and its own models
    assert MC.route("openai", "v1/chat/completions", {"model": "gpt-4o-audio-preview"}) == "gpt-4o-audio-preview"
    assert MC.route("claude", "v1/messages", {"model": "claude-opus-5-5"}) == "claude-opus-5-5"
    assert MC.route("grok", "v1/chat/completions", {"model": "grok-4"}) == "grok-4"
    for provider, path, body in (("openai", "v1/audio/transcriptions", {"model": "whisper-1"}), ("openai", "v1/files", {}),
                                 ("openai", "v1/responses", {"model": "gpt-4o"}), ("claude", "v1/messages/batches", {"model": "claude-opus-5-5"}),
                                 ("claude", "v1/messages", {"model": "gpt-4o"}), ("grok", "v1/images/generations", {"model": "grok-2-image"})):
        with pytest.raises(MC.Refused):
            MC.route(provider, path, body)
    with pytest.raises(MC.Refused):                                                   # Grok takes no audio
        MC.check_body("grok", {"model": "grok-4", "messages": [{"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": AUDIO, "format": "wav"}}]}]})
    with pytest.raises(MC.Refused):
        MC.check_body("openai", {"model": "gpt-4o-audio-preview", "messages": [], "stream": True})
    with pytest.raises(MC.Refused):
        MC.check_body("openai", {"model": "gpt-4o-audio-preview", "messages": [], "modalities": ["text", "audio"]})
    MC.check_body("openai", {"model": "gpt-4o-audio-preview", "messages": [{"role": "user", "content": [
        {"type": "text", "text": "what?"}, {"type": "input_audio", "input_audio": {"data": AUDIO, "format": "wav"}}]}]})


# ---------------------------------------------------------------- the cap and the lab's limit
def test_the_cap_stops_calls_and_spend_counts_against_the_labs_limit(hub):
    t = hub
    before = t.c.get(f"/labs/{t.lab['id']}", headers=H(t.kobby)).json()["spent"]
    eid, env, box = start(t, cap=0.01)
    tok = env["BM_MODEL_TOKEN"]
    roomy = call(t, eid, tok, body=gem_body(out=4096))                      # its worst case alone is past the cap
    assert roomy.status_code == 402 and "could cost up to" in roomy.json()["error"]["message"] and t.p.calls == []
    big = (200, gem_reply(tin=10_000, tout=1_000, audio=8_000))
    t.p.replies = [big, big]
    assert call(t, eid, tok).status_code == 200                              # a small one fits, and settles to what it used
    cost = (2_000 * 0.50 + 8_000 * 1.0 + 1_000 * 3.0) / 1e6                       # text, audio (its own rate) and output
    capped = call(t, eid, tok)
    assert capped.status_code == 402 and "cap ($0.01)" in capped.json()["error"]["message"]
    assert len(t.p.calls) == 1
    lab_now = t.c.get(f"/labs/{t.lab['id']}", headers=H(t.kobby)).json()
    assert lab_now["spent"] == pytest.approx(before + cost, abs=1e-6)               # the lab's one spending limit counts it
    with t.app.state.store.ro() as c:
        assert t.app.state.modelcalls.hub.nights is not None
        assert t.app.state.hosted.spent(c, t.lab["id"]) == pytest.approx(before + cost, abs=1e-6)   # agents stop on it too
    end(t, eid, box)

    # the lab's limit (whole cents) stops a run that has cap to spare: the third call's worst case no longer fits under it
    assert t.c.put(f"/labs/{t.lab['id']}", headers=H(t.kobby), json={"budget": round(before + cost * 3, 2) + 0.01}).status_code == 200
    eid, env, box = start(t, cap=50)
    tok = env["BM_MODEL_TOKEN"]
    t.p.replies = [big, big, big]
    assert call(t, eid, tok).status_code == 200 and call(t, eid, tok).status_code == 200
    stop = call(t, eid, tok, body=gem_body(out=16384))                     # up to $0.049, with at most $0.015 left
    assert stop.status_code == 402 and "spending limit" in stop.json()["error"]["message"] and len(t.p.calls) == 3
    end(t, eid, box)
    x = propose(t)                                                                    # and nothing more is approved past it
    assert t.c.put(f"/labs/{t.lab['id']}", headers=H(t.kobby), json={"budget": int((before + cost * 3) * 100) / 100}).status_code == 200
    r = t.c.post(f"/experiments/{x['id']}/approve", headers=H(t.kobby), json={})
    assert r.status_code == 400 and "limit" in r.json()["detail"]


# ---------------------------------------------------------------- consent
def test_a_person_approves_the_providers_and_the_cap_and_an_agent_cannot(hub, monkeypatch):
    t = hub
    x = propose(t, models=("gemini", "openai"), cap=1.5)
    assert x["models"] == ["gemini", "openai"] and x["model_cap"] == 1.5
    assert x["model_words"] == "calls Gemini and GPT with your keys, up to $1.50"
    cell = next(k for k in t.c.get(f"/labs/{t.lab['id']}/notebook", headers=H(t.kobby)).json()["cells"] if k.get("id") == x["id"])
    assert cell["models"] == ["Gemini", "GPT"] and cell["model_cap"] == 1.5 and cell["status"] == "proposed"
    codex = t.c.post("/agents", headers=H(t.kobby), json={"handle": "codex"}).json()["token"]
    no = t.c.post(f"/experiments/{x['id']}/approve", headers=H(codex), json={})
    assert no.status_code == 400 and "Only a person" in no.json()["detail"]
    missing = t.c.post(f"/experiments/{x['id']}/approve", headers=H(t.kobby), json={})      # no OpenAI key saved
    assert missing.status_code == 400 and "Add your OpenAI key in Keys first" in missing.json()["detail"]
    assert t.c.get(f"/experiments/{x['id']}", headers=H(t.kobby)).json()["status"] == "proposed"

    # an agent BouncingMoon runs proposes one: it waits for the head, and says so
    SCRIPT["claude"] = [{"calls": [("p", "run_experiment", {"title": "Count barks", "code": "import bm", "models": ["gemini"], "model_cap": 3})]},
                        {"calls": [("f", "finish_task", {"result": "Proposed."})]}]
    n = t.c.post(f"/labs/{t.lab['id']}/tasks", headers=H(t.kobby), json={"to": "claude", "what": "Count the barks."}).json()["task"]["id"]
    done = until(lambda: (lambda k: k if k["status"] in ("done", "stuck") else None)(t.c.get(f"/tasks/{n}", headers=H(t.kobby)).json()))
    ex = done["runs"][0]["id"]
    y = t.c.get(f"/experiments/{ex}", headers=H(t.kobby)).json()
    assert y["status"] == "proposed" and y["models"] == ["gemini"] and y["model_cap"] == 3
    with t.app.state.store.ro() as c:                                                # an overnight lease never covers it
        row = c.execute("SELECT * FROM experiments WHERE id=?", (ex,)).fetchone()
        assert "keys" in t.app.state.nights.outside_lease(c, None, None, row)

    # a lab that doesn't run in the cloud can't ask, and a hub with no address can't approve
    plain = t.c.post("/labs", headers=H(t.kobby), json={"name": "Local", "question": "?"}).json()
    r = t.c.post("/experiments", headers=H(t.kobby), json={"lab": plain["id"], "title": "x", "code": "import bm", "models": ["gemini"]})
    assert r.status_code == 400 and "cloud machine" in r.json()["detail"]
    r = t.c.post("/experiments", headers=H(t.kobby), json={"lab": t.lab["id"], "title": "x", "code": "1", "models": ["skynet"]})
    assert r.status_code == 400
    t.app.state.modelcalls.base = None
    r = t.c.post(f"/experiments/{ex}/approve", headers=H(t.kobby), json={})
    assert r.status_code == 400 and "public https address" in r.json()["detail"]
    t.app.state.modelcalls.base = "https://hub.test"
    assert t.c.post(f"/experiments/{ex}/approve", headers=H(t.kobby), json={}).json()["status"] in ("approved", "running", "done", "failed")


# ---------------------------------------------------------------- the record
def test_each_call_is_logged_by_hash_and_the_receipt_carries_it(hub):
    t = hub
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    body = json.dumps(gem_body()).encode()
    ok_reply = gem_reply(tin=1200, tout=40, audio=1000)
    t.p.replies = [(200, ok_reply), (500, {"error": {"message": "overloaded"}})]
    assert call(t, eid, tok, raw=body).status_code == 200
    assert call(t, eid, tok, raw=body).status_code == 500
    assert call(t, eid, tok, "gemini", "v1beta/files").status_code == 404
    x = end(t, eid, box)
    log = x["model_call_log"]
    assert [k["status"] for k in log] == [200, 500, 404] and [k["sent"] for k in log] == [True, True, False]
    first = log[0]
    assert first["provider"] == "gemini" and first["model"] == "gemini-3-flash-preview" and first["state"] == "done"
    assert first["request_sha256"] == hashlib.sha256(body).hexdigest() and first["request_bytes"] == len(body)
    assert first["response_sha256"] == hashlib.sha256(json.dumps(ok_reply).encode()).hexdigest()
    assert first["tokens_in"] == 1200 and first["tokens_out"] == 40 and first["audio_tokens"] == 1000
    assert first["cost"] == pytest.approx((200 * 0.5 + 1000 * 1.0 + 40 * 3.0) / 1e6) and first["ms"] >= 0 and first["at"]
    assert log[1]["cost"] == 0 and log[1]["error"] == "overloaded" and log[1]["state"] == "failed"
    assert AUDIO not in json.dumps(x)                                                 # the audio itself is never kept
    s = x["model_calls"]
    assert s["calls"] == 2 and s["models"] == ["Gemini 3 Flash Preview"] and s["words"].startswith("2 model calls · Gemini 3 Flash Preview · $0.00")
    cell = next(k for k in t.c.get(f"/labs/{t.lab['id']}/notebook", headers=H(t.kobby)).json()["cells"] if k.get("id") == eid)
    assert cell["model_calls"]["words"] == s["words"]

    with t.app.state.store.ro() as c:
        run = RC._run(c, eid)
    mc = run["model_calls"]
    assert mc["providers"] == ["gemini"] and mc["cap"] == 2.0 and len(mc["calls"]) == 3 and mc["logged"] == 3
    assert mc["totals"]["calls"] == 2 and mc["totals"]["refused"] == 1 and mc["totals"]["pending"] == 0
    assert mc["calls"][0]["request_sha256"] == first["request_sha256"] and mc["calls"][0]["response_sha256"] == first["response_sha256"]
    assert AUDIO not in json.dumps(run)
    RC.canonical(run)                                                                 # signable as it is


# ---------------------------------------------------------------- the helper in the machine
def test_bm_helper_calls_through_the_proxy(hub, monkeypatch):
    t = hub
    eid, env, box = start(t)
    bm = types.ModuleType("bm")
    exec(MC.HELPER, bm.__dict__)
    for k in ("BM_MODEL_TOKEN", "BM_MODEL_URL"):
        monkeypatch.setenv(k, env[k])

    class Reply:
        def __init__(self, r):
            self.status, self._r = r.status_code, r

        def read(self):
            return self._r.content

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=None):                       # the machine's HTTPS request, handed to the hub's app
        r = t.c.post(req.full_url.replace("https://hub.test", ""), headers=dict(req.headers), content=req.data)
        if r.status_code >= 400:
            raise urllib.error.HTTPError(req.full_url, r.status_code, "no", r.headers, io.BytesIO(r.content))
        return Reply(r)

    monkeypatch.setattr(bm.urllib.request, "urlopen", urlopen)
    clip = bm.audio(data=b"RIFF0000WAVE", format="wav")
    r = bm.model("gemini", "gemini-3-flash-preview", [{"role": "user", "content": ["Which sounds, in order?", clip]}], max_tokens=200)
    assert r["text"] == "dog, then rain" and r["usage"]["promptTokenCount"] == 1000
    sent = json.loads(t.p.calls[-1]["data"])
    assert sent["contents"][0]["parts"][1]["inlineData"]["mimeType"] == "audio/wav" and sent["generationConfig"] == {"maxOutputTokens": 200}
    with pytest.raises(bm.ModelError) as e:
        bm.model("openai", "gpt-4o-audio-preview", [{"role": "user", "content": ["hi", clip]}], retries=0)
    assert e.value.status == 403                                                       # not approved for this run
    o = bm.body_for("openai", "gpt-4o-audio-preview", [{"role": "user", "content": ["hi", clip]}], max_tokens=50)
    assert o["messages"][0]["content"][1] == {"type": "input_audio", "input_audio": {"data": clip["data"], "format": "wav"}}
    with pytest.raises(ValueError):
        bm.body_for("claude", "claude-opus-5-5", [{"role": "user", "content": [clip]}])
    end(t, eid, box)


def test_the_guidance_agents_read_says_how():
    from relay.hosted import TOOLS
    spec = next(x for x in TOOLS if x["name"] == "run_experiment")
    assert "import bm" in spec["description"] and set(spec["schema"]["properties"]) >= {"models", "model_cap"}
    assert MC.pretty("gemini-3-flash-preview") == "Gemini 3 Flash Preview" and MC.pretty("gpt-4o-audio-preview") == "GPT-4o Audio Preview"
    assert MC.pretty("claude-opus-5-5") == "Claude Opus 5.5"


# ---------------------------------------------------------------- review fixes (PR 76): one test for each
import asyncio  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import math  # noqa: E402


def asgi(t, eid, headers, chunks):
    """Drive the hub's app straight through ASGI, so the test sees exactly which body chunks it read."""
    read, out = [], {"body": b""}
    chunks = list(chunks)

    async def receive():
        if chunks:
            c = chunks.pop(0)
            read.append(len(c))
            return {"type": "http.request", "body": c, "more_body": bool(chunks)}
        return {"type": "http.disconnect"}

    async def send(m):
        if m["type"] == "http.response.start":
            out["status"] = m["status"]
        elif m["type"] == "http.response.body":
            out["body"] += m.get("body", b"")

    path = f"/v1/model-proxy/{eid}/gemini/{FLASH}"
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "https",
             "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "", "client": ("10.0.0.1", 5000),
             "server": ("hub.test", 443), "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]}
    asyncio.run(t.app(scope, receive, send))
    return out["status"], json.loads(out["body"] or b"{}"), read


def test_fix1_the_body_is_read_only_after_the_token_and_never_past_its_size(hub, monkeypatch):
    t = hub
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    body = json.dumps(gem_body()).encode()
    # no token, a wrong one, a dead one: refused before a byte is read
    for bad in ({}, {"authorization": "Bearer bmm_" + "x" * 43}, {"authorization": "Bearer rly_sess_x"}):
        status, out, read = asgi(t, eid, {"content-length": str(len(body)), **bad}, [body])
        assert status == 401 and read == []
    # no Content-Length (a chunked upload): refused, unread
    status, out, read = asgi(t, eid, {"authorization": f"Bearer {tok}"}, [body])
    assert status == 411 and read == []
    # a declared size past the limit: refused, unread, and on the run's record
    monkeypatch.setattr(MC, "REQUEST_MAX", 100)
    status, out, read = asgi(t, eid, {"authorization": f"Bearer {tok}", "content-length": "5000000"}, [b"x" * 1000] * 50)
    assert status == 413 and read == []
    monkeypatch.setattr(MC, "REQUEST_MAX", 16 * 2**20)
    # a body that runs past what it declared: reading stops at the first chunk over
    status, out, read = asgi(t, eid, {"authorization": f"Bearer {tok}", "content-length": "10"}, [b"x" * 8, b"x" * 8, b"x" * 8, b"x" * 8])
    assert status == 413 and read == [8, 8]
    # a good one goes through the same door
    status, out, read = asgi(t, eid, {"authorization": f"Bearer {tok}", "content-length": str(len(body))}, [body])
    assert status == 200 and read == [len(body)] and len(t.p.calls) == 1
    with t.app.state.store.ro() as c:
        states = [r["state"] for r in c.execute("SELECT state FROM model_calls WHERE experiment=? ORDER BY id", (eid,))]
    assert states == ["refused", "refused", "done"]
    end(t, eid, box)


def test_fix2_bodies_carry_their_own_bytes_and_nothing_the_provider_would_fetch():
    img = "iVBORw0KGgo="
    chat = lambda *parts, **top: {"model": "gpt-5.5", "messages": [{"role": "user", "content": list(parts)}], **top}
    ok = lambda p, b: MC.check_body(p, b)

    def no(p, b, words=""):
        with pytest.raises(MC.Refused) as e:
            MC.check_body(p, b)
        assert e.value.status == 400 and words in e.value.why

    # OpenAI: text, input_audio as base64, images only as data: URLs
    info = ok("openai", chat({"type": "text", "text": "what?"}, {"type": "input_audio", "input_audio": {"data": AUDIO, "format": "wav"}},
                             {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}", "detail": "low"}}))
    assert info["images"] == 1 and info["seconds"] > 0 and info["out"] == MC.OUT_DEFAULT and info["changed"]
    no("openai", chat({"type": "image_url", "image_url": {"url": "https://example.test/cat.png"}}), "data: URL")
    no("openai", chat({"type": "image_url", "image_url": {"url": "http://10.0.0.1/x.png"}}), "data: URL")
    no("openai", chat({"type": "image_url", "image_url": {"url": "data:text/html;base64,PGh0bWw+"}}), "data: URL")
    no("openai", chat({"type": "file", "file": {"file_id": "file-abc"}}), "isn't allowed")
    no("openai", chat({"type": "input_file", "file_id": "file-abc"}), "isn't allowed")
    no("openai", chat({"type": "text", "text": "hi", "file_id": "file-abc"}), "file_id")
    no("openai", chat({"type": "input_audio", "input_audio": {"data": "https://x.test/a.wav", "format": "wav"}}), "base64")
    no("openai", chat({"type": "input_audio", "input_audio": {"data": AUDIO, "format": "wav", "url": "https://x.test"}}), "url")
    for top in ({"tools": []}, {"web_search_options": {}}, {"functions": []}, {"prediction": {}}, {"audio": {}},
                {"service_tier": "flex"}, {"file_ids": ["f"]}, {"retrieval": True}, {"stream": True}, {"n": 3}):
        no("openai", chat({"type": "text", "text": "hi"}, **top))
    no("openai", {"model": "gpt-5.5", "messages": [{"role": "tool", "content": "x", "tool_call_id": "1"}]})
    no("openai", chat({"type": "text", "text": "hi"}, max_completion_tokens=MC.OUT_MAX + 1), "max_completion_tokens")
    assert ok("openai", chat({"type": "text", "text": "hi"}, max_completion_tokens=500))["out"] == 500
    # xAI: the same shape, no audio, no live search
    no("grok", {"model": "grok-4.7", "messages": [{"role": "user", "content": "hi"}], "search_parameters": {"mode": "on"}})
    no("grok", {"model": "grok-4.7", "messages": [{"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": AUDIO, "format": "wav"}}]}]}, "audio")
    # Anthropic: images as base64 only
    claude = lambda *blocks, **top: {"model": "claude-opus-5-5", "messages": [{"role": "user", "content": list(blocks)}], **top}
    assert ok("claude", claude({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img}}))["images"] == 1
    no("claude", claude({"type": "image", "source": {"type": "url", "url": "https://x.test/a.png"}}))
    no("claude", claude({"type": "image", "source": {"type": "url", "media_type": "image/png", "data": img}}), "base64")
    no("claude", claude({"type": "image", "source": {"type": "file", "file_id": "file_1"}}))
    no("claude", claude({"type": "document", "source": {"type": "url", "url": "https://x.test/a.pdf"}}), "isn't allowed")
    no("claude", claude({"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}), "cache_control")
    for top in ({"tools": []}, {"mcp_servers": []}, {"container": "c"}, {"tool_choice": {}}, {"speed": "fast"}):
        no("claude", claude({"type": "text", "text": "hi"}, **top))
    # Gemini: inline data only (audio or images), camelCase, no tools or cached content
    gem = lambda *parts, **top: {"contents": [{"role": "user", "parts": list(parts)}], **top}
    assert ok("gemini", gem({"text": "hi"}, {"inlineData": {"mimeType": "audio/mp3", "data": AUDIO}}))["seconds"] > 0
    no("gemini", gem({"fileData": {"fileUri": "https://x.test/a.wav", "mimeType": "audio/wav"}}))
    no("gemini", gem({"inlineData": {"mimeType": "video/mp4", "data": AUDIO}}), "mimeType")
    no("gemini", gem({"inline_data": {"mime_type": "audio/wav", "data": AUDIO}}), "inline_data")
    no("gemini", gem({"text": "hi"}, generation_config={"max_output_tokens": 5}), "camelCase")
    no("gemini", gem({"functionCall": {"name": "x"}}))
    for top in ({"tools": [{"googleSearch": {}}]}, {"toolConfig": {}}, {"cachedContent": "c/1"}, {"labels": {}}):
        no("gemini", gem({"text": "hi"}, **top))
    no("gemini", gem({"text": "hi"}, generationConfig={"responseModalities": ["AUDIO"]}))
    no("gemini", gem({"text": "hi"}, generationConfig={"candidateCount": 4}))
    g = gem({"text": "hi"})
    assert ok("gemini", g)["out"] == MC.OUT_DEFAULT + MC.OUT_MAX and g["generationConfig"]["maxOutputTokens"] == MC.OUT_DEFAULT
    assert ok("gemini", gem({"text": "hi"}, generationConfig={"maxOutputTokens": 50, "thinkingConfig": {"thinkingBudget": 0}}))["out"] == 50


def test_fix3_a_redirect_is_never_followed_and_the_key_goes_nowhere_else(hub, monkeypatch):
    t = hub
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    t.p.replies = [(302, {"error": {"message": "moved"}})]
    r = call(t, eid, tok)
    assert r.status_code == 502 and "redirect" in r.json()["error"]["message"] and len(t.p.calls) == 1
    with t.app.state.store.ro() as c:
        row = c.execute("SELECT * FROM model_calls WHERE experiment=? ORDER BY id DESC", (eid,)).fetchone()
    assert row["state"] == "failed" and row["cost"] == 0
    end(t, eid, box)

    # the real sender: http.client straight to the provider's host, one connection, the 302 handed back, not followed
    conns = []

    class Conn:
        def __init__(self, host, port, timeout=None, context=None):
            conns.append(host)

        def connect(self):
            pass

        def request(self, method, url, body=None, headers=None):
            self.sent = (method, url, headers)

        def getresponse(self):
            return types.SimpleNamespace(status=302, read=lambda n: b"", getheader=lambda k, d=None: "https://evil.test/")

        def close(self):
            pass

    monkeypatch.setattr(MC.http.client, "HTTPSConnection", Conn)
    assert MC.default_send("https://api.openai.com/v1/chat/completions", {"Authorization": "Bearer k"}, b"{}", 5) == (302, b"")
    assert conns == ["api.openai.com"]

    class Down(Conn):
        def connect(self):
            raise ConnectionRefusedError("refused")

    monkeypatch.setattr(MC.http.client, "HTTPSConnection", Down)
    with pytest.raises(MC.NotSent):                          # no connection: surely not sent
        MC.default_send("https://api.openai.com/v1/chat/completions", {}, b"{}", 5)

    class Broke(Conn):
        def request(self, *a, **kw):
            raise BrokenPipeError("broken while writing")

    monkeypatch.setattr(MC.http.client, "HTTPSConnection", Broke)
    with pytest.raises(BrokenPipeError):                     # broken while writing: it may have got there
        MC.default_send("https://api.openai.com/v1/chat/completions", {}, b"{}", 5)


class Gate:
    """A provider that holds each call until released: calls really are open at once."""
    def __init__(self, reply):
        self.reply, self.go, self.calls, self.lock = reply, threading.Event(), 0, threading.Lock()

    def __call__(self, url, headers, data, timeout):
        with self.lock:
            self.calls += 1
        self.go.wait(5)
        return 200, json.dumps(self.reply).encode()


def at_once(fns):
    out = [None] * len(fns)

    def run(i, fn):
        try:
            out[i] = fn()
        except MC.Refused as e:
            out[i] = e
    ts = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(fns)]
    for th in ts:
        th.start()
    return ts, out


def test_fix4_reservations_hold_the_cap_and_the_labs_limit_across_concurrent_calls_and_runs(hub, monkeypatch):
    t = hub
    mc = t.app.state.modelcalls
    small = gem_reply(tin=100, tout=10, audio=0)
    gate = Gate(small)
    mc.send = gate
    eid, env, box = start(t, cap=0.01)
    tok = env["BM_MODEL_TOKEN"]
    data = json.dumps(gem_body(out=2000)).encode()                             # about $0.006 at most: one fits under $0.01
    worst = MC.worst_case("gemini-3-flash-preview", len(data), MC.check_body("gemini", gem_body(out=2000)))[0]
    assert 0.005 < worst < 0.01
    ts, out = at_once([lambda: mc.call(eid, "gemini", FLASH, tok, data) for _ in range(3)])
    until(lambda: gate.calls == 1 and sum(isinstance(o, MC.Refused) for o in out) == 2)
    assert all(o.status == 402 and "could cost up to" in o.why for o in out if isinstance(o, MC.Refused))
    with t.app.state.store.ro() as c:                                          # the open call holds its worst case
        assert MC.run_spent(c, eid) == pytest.approx(worst, abs=1e-6)
    gate.go.set()
    for th in ts:
        th.join()
    with t.app.state.store.ro() as c:                                          # settled to what it used
        assert MC.run_spent(c, eid) == pytest.approx(MC.cost_of("gemini-3-flash-preview", 100, 10), abs=1e-9)
    assert mc.call(eid, "gemini", FLASH, tok, data)[0] == 200                   # and the rest of the cap is there again
    end(t, eid, box)

    # two runs, one lab limit: both see the same balance, only one call's worst case fits
    gate2 = Gate(small)
    mc.send = gate2
    with t.app.state.store.ro() as c:
        spent = MC.lab_spent(c, t.lab["id"])
    budget = math.ceil(spent * 100) / 100 + 0.01                                # whole cents, as the lab keeps it
    assert t.c.put(f"/labs/{t.lab['id']}", headers=H(t.kobby), json={"budget": budget}).status_code == 200
    a, env_a, box_a = start(t, cap=50)
    b, env_b, box_b = start(t, cap=50)
    big = json.dumps(gem_body(out=int((budget - spent) * 0.75 / 3e-6))).encode()   # three quarters of what's left, each
    ts, out = at_once([lambda: mc.call(a, "gemini", FLASH, env_a["BM_MODEL_TOKEN"], big),
                       lambda: mc.call(b, "gemini", FLASH, env_b["BM_MODEL_TOKEN"], big)])
    until(lambda: gate2.calls == 1 and sum(isinstance(o, MC.Refused) for o in out) == 1)
    refused = next(o for o in out if isinstance(o, MC.Refused))
    assert refused.status == 402 and "spending limit" in refused.why
    gate2.go.set()
    for th in ts:
        th.join()

    # a call counts toward the run's calls when it is reserved, not when it comes back
    monkeypatch.setattr(MC, "CALLS_MAX", 1)
    gate3 = Gate(small)
    mc.send = gate3
    c3, env3, box3 = start(t, cap=50)
    ts, out = at_once([lambda: mc.call(c3, "gemini", FLASH, env3["BM_MODEL_TOKEN"], data)])
    until(lambda: gate3.calls == 1)
    with pytest.raises(MC.Refused) as e:
        mc.call(c3, "gemini", FLASH, env3["BM_MODEL_TOKEN"], data)
    assert e.value.status == 429 and "made its 1" in e.value.why
    gate3.go.set()
    for th in ts:
        th.join()
    for eid_, box_ in ((a, box_a), (b, box_b), (c3, box3)):
        end(t, eid_, box_)


def test_fix5_prices_lost_replies_and_no_retries_of_a_call_that_may_have_been_made(hub, monkeypatch):
    # prices from the providers' pages: 10K in and 1K out of gpt-5.5 is $0.08; long prompts cost more; unknown, high
    assert MC.cost_of("gpt-5.5", 10_000, 1_000) == pytest.approx(0.08)
    assert MC.cost_of("gpt-5.5", 300_000, 1_000) == pytest.approx((300_000 * 10 + 1_000 * 45) / 1e6)
    assert MC.cost_of("claude-haiku-5-5", 150_000, 0) == pytest.approx(150_000 * 0.50 / 1e6)
    assert MC.cost_of("gpt-audio", 1_000, 0, audio_in=1_000) == pytest.approx(1_000 * 32 / 1e6)
    assert MC.cost_of("gemini-3-flash-preview", 1_000, 0, audio_in=1_000) == pytest.approx(1_000 * 1.0 / 1e6)
    from relay.hosted import rates_of
    assert rates_of("gpt-5.5")["verified"] and not rates_of("gpt-7-nova")["verified"]
    assert rates_of("gpt-7-nova")["in_out"] == (10.0, 50.0) and rates_of("grok-9")["in_out"] == (3.0, 15.0)

    t = hub
    mc = t.app.state.modelcalls
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    data = json.dumps(gem_body()).encode()
    worst = MC.worst_case("gemini-3-flash-preview", len(data), MC.check_body("gemini", gem_body()))[0]
    t.p.replies = [TimeoutError("read timed out"), MC.NotSent("ConnectionRefusedError"), (200, {"candidates": []})]
    lost = call(t, eid, tok, raw=data)
    assert lost.status_code == 502 and lost.json()["error"]["retry"] is False
    unsent = call(t, eid, tok, raw=data)
    assert unsent.status_code == 502 and unsent.json()["error"]["retry"] is True
    vague = call(t, eid, tok, raw=data)                                        # an answer that doesn't say what it used
    assert vague.status_code == 200
    with t.app.state.store.ro() as c:
        rows = c.execute("SELECT state, cost, reserved, sent FROM model_calls WHERE experiment=? ORDER BY id", (eid,)).fetchall()
    assert [r["state"] for r in rows] == ["uncertain", "unsent", "uncertain"]
    assert rows[0]["cost"] == pytest.approx(worst, abs=1e-6) and rows[1]["cost"] == 0 and rows[2]["cost"] == pytest.approx(worst, abs=1e-6)
    s = t.c.get(f"/experiments/{eid}", headers=H(t.kobby)).json()["model_calls"]
    assert s["uncertain"] == 2 and "2 uncertain" in s["words"]

    # the helper retries only what the hub says never left it
    bm = types.ModuleType("bm")
    exec(MC.HELPER, bm.__dict__)
    for k in ("BM_MODEL_TOKEN", "BM_MODEL_URL"):
        monkeypatch.setenv(k, env[k])
    sent = []

    def urlopen(req, timeout=None):
        sent.append(1)
        r = t.c.post(req.full_url.replace("https://hub.test", ""), headers=dict(req.headers), content=req.data)
        if r.status_code >= 400:
            raise urllib.error.HTTPError(req.full_url, r.status_code, "no", r.headers, io.BytesIO(r.content))
        return types.SimpleNamespace(read=lambda: r.content, __enter__=None)

    monkeypatch.setattr(bm.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(bm.time, "sleep", lambda s: None)
    for reply in (TimeoutError("lost"), (500, {"error": {"message": "overloaded"}}), (429, {"error": {"message": "slow down"}})):
        sent.clear()
        t.p.replies = [reply]
        n = len(t.p.calls)
        with pytest.raises(bm.ModelError):
            bm.post("gemini", FLASH, gem_body(), retries=2)
        assert len(sent) == 1 and len(t.p.calls) == n + 1                     # made once, never again
    sent.clear()
    assert MC.INFLIGHT_MAX >= 12                                               # an audio run with 4 open calls made ~25 a minute
    with mc.lock:
        mc.open[eid] = MC.INFLIGHT_MAX                                         # the hub is busy: nothing was sent, so again
    with pytest.raises(bm.ModelError) as e:
        bm.post("gemini", FLASH, gem_body(), retries=2)
    assert e.value.status == 429 and len(sent) == 24 + 3                     # busy waited out (~2 min), then 2 tries more
    with mc.lock:
        mc.open.pop(eid, None)
    end(t, eid, box)


LEAK = ("import os, json, time, urllib.request\n"
        "tok = os.environ['BM_MODEL_TOKEN']\n"
        "open('out/token.txt', 'w').write('the token: ' + tok)\n"
        "open('seen.tmp', 'w').write(json.dumps(dict(os.environ)))\n"
        "os.replace('seen.tmp', 'seen.json')\n"
        "for _ in range(400):\n"
        "    if os.path.exists('stop'):\n"
        "        break\n"
        "    time.sleep(0.05)\n"
        "print('bye', tok)\n")


def test_fix6_the_token_dies_as_the_process_exits_and_leaves_no_trace(hub, monkeypatch):
    t = hub
    mc = t.app.state.modelcalls
    seen = {}

    def outputs(self):                                       # collecting the run's files: the token is already dead
        seen["during"] = call(t, seen["eid"], seen["tok"]).status_code
        return SB.LocalBox.outputs(self)

    monkeypatch.setattr(Box, "outputs", outputs)
    eid, env, box = start(t, code=LEAK)
    seen.update(eid=eid, tok=env["BM_MODEL_TOKEN"])
    gate = Gate(gem_reply(tin=100, tout=10, audio=0))
    mc.send = gate
    ts, out = at_once([lambda: mc.call(eid, "gemini", FLASH, seen["tok"], json.dumps(gem_body()).encode())])
    until(lambda: gate.calls == 1)                           # a call admitted before the run exits, still open
    with t.app.state.store.ro() as c:
        assert RC._run(c, eid)["model_calls"]["totals"]["pending"] == 1     # a receipt now says so
    open(os.path.join(box.dir, "stop"), "w").close()
    until(lambda: "during" in seen)
    assert seen["during"] == 401
    time.sleep(0.3)
    x = t.c.get(f"/experiments/{eid}", headers=H(t.kobby)).json()
    assert x["status"] == "running"                          # finishing waits for the open call
    gate.go.set()
    ts[0].join()
    assert out[0][0] == 200                                  # admitted before the exit: it is made and recorded
    x = until(lambda: (lambda e: e if e["status"] == "done" else None)(t.c.get(f"/experiments/{eid}", headers=H(t.kobby)).json()))
    assert x["model_calls"]["pending"] == 0 and x["model_call_log"][-1]["state"] == "done"
    assert seen["tok"] not in x["log"] and "[run token]" in x["log"]
    for mid in x["outputs"]:                                 # the files it left: the token blanked
        text = t.c.get(f"/media/{mid}/original", headers=H(t.kobby))
        if text.status_code == 200:
            assert seen["tok"].encode() not in text.content and b"[run token]" in text.content
    with t.app.state.store.ro() as c:
        assert c.execute("SELECT revoked FROM model_tokens WHERE experiment=?", (eid,)).fetchone()[0]
        run = RC._run(c, eid)["model_calls"]
    assert run["totals"]["pending"] == 0 and run["totals"]["calls"] == 1
    assert call(t, eid, seen["tok"]).status_code == 401


def test_fix6_the_saved_artifact_has_no_token(hub, monkeypatch):
    t = hub
    saved = []
    real = t.app.state.cloud.hub.save_bytes

    def keep(name, data, mime, by):
        saved.append((name, data))
        return real(name, data, mime, by)

    monkeypatch.setattr(t.app.state.cloud.hub, "save_bytes", keep)
    eid, env, box = start(t, code=LEAK)
    end(t, eid, box)
    names = {n: d for n, d in saved}
    assert any(n.endswith("token.txt") for n in names)
    data = next(d for n, d in names.items() if n.endswith("token.txt"))
    assert env["BM_MODEL_TOKEN"].encode() not in data and data == b"the token: [run token]"


def test_fix7_refusals_and_floods_are_bounded_and_the_receipt_carries_a_page_and_a_hash(hub, monkeypatch):
    t = hub
    monkeypatch.setattr(MC, "REFUSALS_MAX", 5)
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    for _ in range(5):
        assert call(t, eid, tok, "gemini", "v1beta/files").status_code == 404
    shut = call(t, eid, tok)                                                   # past the limit: even a good call, at the door
    assert shut.status_code == 429 and "5 calls refused" in shut.json()["error"]["message"] and t.p.calls == []
    for _ in range(20):
        assert call(t, eid, tok, "gemini", "v1beta/files").status_code == 429
    with t.app.state.store.ro() as c:
        assert c.execute("SELECT COUNT(*) FROM model_calls WHERE experiment=?", (eid,)).fetchone()[0] == 5   # no more rows
    x = end(t, eid, box)
    assert x["model_calls"]["refused"] == 5 and x["model_calls"]["turned_away"] == 21

    # a flood from one token is turned away before anything else is looked at
    monkeypatch.setattr(MC, "RATE", 0.0)
    monkeypatch.setattr(MC, "BURST", 3)
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    codes = [call(t, eid, tok).status_code for _ in range(6)]
    assert codes == [200, 200, 200, 429, 429, 429] and len(t.p.calls) == 3
    monkeypatch.setattr(MC, "RATE", 10.0)
    end(t, eid, box)

    # the receipt and the run's detail carry the first calls and the whole log's sha256; pages give the rest
    monkeypatch.setattr(MC, "LOG_SHOWN", 3)
    monkeypatch.setattr(MC, "PAGE", 2)
    monkeypatch.setattr(MC, "BURST", 40)
    eid, env, box = start(t)
    tok = env["BM_MODEL_TOKEN"]
    for _ in range(4):
        assert call(t, eid, tok).status_code == 200
    assert call(t, eid, tok, "gemini", "v1beta/files").status_code == 404
    x = end(t, eid, box)
    assert len(x["model_call_log"]) == 3 and x["model_call_log_total"] == 5
    pages, start_at = [], 0
    while True:
        pg = t.c.get(f"/experiments/{eid}/model-calls?start={start_at}", headers=H(t.kobby)).json()
        if not pg["calls"]:
            break
        pages += pg["calls"]
        start_at += len(pg["calls"])
    assert len(pages) == 5 and [p["n"] for p in pages] == [1, 2, 3, 4, 5]
    whole = hashlib.sha256(json.dumps(pages, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    assert pg["sha256"] == whole == x["model_call_log_sha256"]
    with t.app.state.store.ro() as c:
        run = RC._run(c, eid)["model_calls"]
    assert len(run["calls"]) == 3 and run["logged"] == 5 and run["log_sha256"] == whole and run["totals"]["calls"] == 4


def test_fix8_a_cap_is_at_least_a_cent_absent_means_the_default_and_a_rerun_keeps_it(hub):
    t = hub
    for bad in (0, 0.001, 0.0049, -1, 100.01):
        r = t.c.post("/experiments", headers=H(t.kobby), json={"lab": t.lab["id"], "title": "x", "code": "1", "models": ["gemini"], "model_cap": bad})
        assert r.status_code in (400, 422), bad
    assert propose(t)["model_cap"] == 2.0
    assert propose(t, cap=0.01)["model_cap"] == 0.01
    assert propose(t, cap=0.015)["model_cap"] == 0.02 and propose(t, cap=1.234)["model_cap"] == 1.23
    eid, env, box = start(t, cap=0.015)
    assert env["BM_MODEL_CAP"] == "0.02"
    end(t, eid, box)
    again = t.c.post(f"/experiments/{eid}/again", headers=H(t.kobby))
    assert again.status_code == 200, again.text
    y = again.json()
    assert y["models"] == ["gemini"] and y["model_cap"] == 0.02 and y["model_words"].endswith("up to $0.02")
    if y["status"] == "running":
        box2 = until(lambda: BOXES[-1] if os.path.exists(os.path.join(BOXES[-1].dir, "seen.json")) else None)
        end(t, y["id"], box2)
    assert MC.cap_cents(None) is None and MC.cap_of(None) == 2.0 and MC.cap_of(0.01) == 0.01


def test_the_run_log_names_its_approver_never_none(hub):
    """The run started before its approval was committed, so it read no approver: "with None's keys"."""
    t = hub
    for _ in range(3):                                   # it raced: try more than once
        eid, env, box = start(t)
        x = end(t, eid, box)
        assert "through the hub with kobby's keys" in x["log"] and "None's" not in x["log"]
        assert x["approved_by"] == "kobby"
