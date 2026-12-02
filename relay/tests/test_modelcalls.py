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
FLASH = "v1beta/models/gemini-2.5-flash:generateContent"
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


def gem_body(text="Which sounds, in order?"):
    return {"contents": [{"role": "user", "parts": [{"text": text}, {"inlineData": {"mimeType": "audio/wav", "data": AUDIO}}]}]}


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
    assert no(call(t, eid, tok, "gemini", "v1beta/models/gemini-2.5-flash:streamGenerateContent"), 404)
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
    big = (200, gem_reply(tin=10_000, tout=1_000, audio=8_000))
    t.p.replies = [big, big]
    assert call(t, eid, tok).status_code == 200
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

    # the lab's limit stops a run that has cap to spare
    assert t.c.put(f"/labs/{t.lab['id']}", headers=H(t.kobby), json={"budget": round(before + cost * 2.5, 4)}).status_code == 200
    eid, env, box = start(t, cap=50)
    tok = env["BM_MODEL_TOKEN"]
    t.p.replies = [big, big, big]
    assert call(t, eid, tok).status_code == 200 and call(t, eid, tok).status_code == 200
    stop = call(t, eid, tok)
    assert stop.status_code == 402 and "spending limit" in stop.json()["error"]["message"]
    end(t, eid, box)
    x = propose(t)                                                                    # and nothing more is approved past it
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
    assert missing.status_code == 400 and "Save your OpenAI key first" in missing.json()["detail"]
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
    assert first["provider"] == "gemini" and first["model"] == "gemini-2.5-flash"
    assert first["request_sha256"] == hashlib.sha256(body).hexdigest() and first["request_bytes"] == len(body)
    assert first["response_sha256"] == hashlib.sha256(json.dumps(ok_reply).encode()).hexdigest()
    assert first["tokens_in"] == 1200 and first["tokens_out"] == 40 and first["audio_tokens"] == 1000
    assert first["cost"] == pytest.approx((200 * 0.5 + 1000 * 1.0 + 40 * 3.0) / 1e6) and first["ms"] >= 0 and first["at"]
    assert log[1]["cost"] == 0 and log[1]["error"] == "overloaded"
    assert AUDIO not in json.dumps(x)                                                 # the audio itself is never kept
    s = x["model_calls"]
    assert s["calls"] == 2 and s["models"] == ["Gemini 2.5 Flash"] and s["words"].startswith("2 model calls · Gemini 2.5 Flash · $0.00")
    cell = next(k for k in t.c.get(f"/labs/{t.lab['id']}/notebook", headers=H(t.kobby)).json()["cells"] if k.get("id") == eid)
    assert cell["model_calls"]["words"] == s["words"]

    with t.app.state.store.ro() as c:
        run = RC._run(c, eid)
    mc = run["model_calls"]
    assert mc["providers"] == ["gemini"] and mc["cap"] == 2.0 and len(mc["calls"]) == 3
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
            raise urllib.error.HTTPError(req.full_url, r.status_code, "no", {}, io.BytesIO(r.content))
        return Reply(r)

    monkeypatch.setattr(bm.urllib.request, "urlopen", urlopen)
    clip = bm.audio(data=b"RIFF0000WAVE", format="wav")
    r = bm.model("gemini", "gemini-2.5-flash", [{"role": "user", "content": ["Which sounds, in order?", clip]}], max_tokens=200)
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
    assert MC.pretty("gemini-2.5-flash") == "Gemini 2.5 Flash" and MC.pretty("gpt-4o-audio-preview") == "GPT-4o Audio Preview"
    assert MC.pretty("claude-opus-5-5") == "Claude Opus 5.5"
