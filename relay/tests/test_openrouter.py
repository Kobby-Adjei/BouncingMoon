"""OpenRouter, the fifth provider: one key, models from many makers. Its own list prices every call (a model it prices
no way the hub can count is refused), the list is cached and kept when OpenRouter is down, agents BouncingMoon runs use
only models that can call tools, a run's calls go through the same strict proxy as the other providers, and the model's
maker is its company when a check must come from another company. No OpenRouter HTTP here is real."""
import json

import pytest

from relay import modelcalls as MC
from relay import openrouter as OR
from relay import providers as P
from relay.tests.test_hosted import SCRIPT, FakeChat, H, lab, until  # noqa: F401  (lab is a fixture)
from relay.tests.test_modelcalls import AUDIO, end, hub, start  # noqa: F401  (hub is a fixture)

OR_KEY = "sk-or-v1-secret-openrouter-0001"
SONNET, FLASH, SMALL, PRO = "anthropic/claude-sonnet-4.5", "google/gemini-2.5-flash", "mistralai/mistral-small", "openai/gpt-pro"
CHAT = "api/v1/chat/completions"


def entry(mid, name, prompt, completion, ins=("text",), outs=("text",), tools=True, **pricing):
    return {"id": mid, "name": name, "pricing": {"prompt": prompt, "completion": completion, **pricing}, "context_length": 200000,
            "architecture": {"input_modalities": list(ins), "output_modalities": list(outs)},
            "supported_parameters": ["max_tokens", "temperature"] + (["tools", "tool_choice"] if tools else []),
            "top_provider": {"max_completion_tokens": 64000}}


def models_doc():
    return {"data": [
        entry(SONNET, "Anthropic: Claude Sonnet 4.5", "0.000003", "0.000015", ins=("text", "image"), image="0.0048", request="0"),
        entry(FLASH, "Google: Gemini 2.5 Flash", "0.0000003", "0.0000025", ins=("text", "image", "audio"), audio="0.000001",
              overrides=[{"min_prompt_tokens": 200000, "prompt": "0.0000006", "completion": "0.000005"}]),
        entry(SMALL, "Mistral: Mistral Small", "0.0000001", "0.0000003", tools=False),
        entry(PRO, "OpenAI: GPT Pro", "0.00015", "0.0006"),
        entry("openrouter/auto", "Auto Router", "-1", "-1"),                                   # a router: no price
        {**entry("meta-llama/llama-x", "Meta: Llama X", "0.0000001", None)},                  # half a price
        entry("google/gemini-image", "Google: Gemini Image", "0.0000003", "0.0000025", outs=("image", "text"), image_output="0.00003"),
        entry("qwen/qwen-night", "Qwen: Night", "0.000001", "0.000002",
              overrides=[{"utc_start": 100, "utc_end": 600, "prompt": "0.000004"}]),           # dearer by the clock: the higher
    ]}


class FakeOpenRouter:
    """Stands in for openrouter.ai's GET endpoints: the model list and the key check."""
    def __init__(self):
        self.calls, self.fail, self.doc = [], False, models_doc()

    def __call__(self, url, hdrs, timeout=20):
        self.calls.append((url, dict(hdrs)))
        if self.fail:
            raise OSError("connection refused")
        if url == f"{OR.BASE}/key":
            ok = hdrs.get("Authorization") == f"Bearer {OR_KEY}"
            return (200, b'{"data": {"label": "k"}}') if ok else (401, json.dumps({"error": {"message": f"No auth: {hdrs.get('Authorization')}"}}).encode())
        if url.startswith(f"{OR.BASE}/models"):
            return 200, json.dumps(self.doc).encode()
        return 404, b"{}"

    def fetches(self):
        return [c for c in self.calls if "/models" in c[0]]


@pytest.fixture
def orx(monkeypatch):
    fake = FakeOpenRouter()
    OR.CATALOG.reset()
    monkeypatch.setattr(OR, "http_get", fake)
    monkeypatch.setenv("RELAY_PUBLIC_URL", "https://hub.example/app")
    yield fake
    OR.CATALOG.reset()


# ---------------------------------------------------------------- the list: cached, kept, priced
def test_the_model_list_is_cached_for_hours_and_kept_when_openrouter_fails(orx, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(OR.CATALOG, "clock", lambda: now[0])
    ms = OR.CATALOG.all()
    assert {SONNET, FLASH, SMALL, PRO} <= set(ms) and len(orx.fetches()) == 1
    url, hdrs = orx.fetches()[0]
    assert url == "https://openrouter.ai/api/v1/models" and "Authorization" not in hdrs        # the list is public
    assert hdrs["X-Title"] == "BouncingMoon" and hdrs["HTTP-Referer"] == "https://hub.example"   # the hub, never a person
    OR.CATALOG.all()
    now[0] += OR.CACHE_SECONDS - 5
    OR.CATALOG.all()
    assert len(orx.fetches()) == 1                                                             # within six hours: the cache

    now[0] += 10
    orx.fail = True
    assert OR.CATALOG.all() is ms and len(orx.fetches()) == 2                                 # OpenRouter down: the last list
    OR.CATALOG.all()
    assert len(orx.fetches()) == 2                                                             # and it isn't hammered
    now[0] += OR.RETRY_SECONDS + 1
    orx.fail = False
    orx.doc = {"data": [entry(SONNET, "Anthropic: Claude Sonnet 4.5", "0.000004", "0.00002")]}
    assert OR.CATALOG.all()[SONNET]["rates"]["in_out"] == (4.0, 20.0) and FLASH not in OR.CATALOG.all()

    OR.CATALOG.reset()
    orx.fail = True
    with pytest.raises(OR.OpenRouterError):                                                    # no list at all: it says so
        OR.CATALOG.all()
    orx.fail = False
    orx.doc = {"data": [entry("openrouter/auto", "Auto Router", "-1", "-1")]}
    with pytest.raises(OR.OpenRouterError):                                                    # a list with no prices isn't kept
        OR.CATALOG.all()


def test_prices_are_openrouters_own_and_a_model_it_doesnt_price_is_refused(orx):
    ms = OR.CATALOG.all()
    s = ms[SONNET]["rates"]
    assert s["in_out"] == (3.0, 15.0) and s["image"] == pytest.approx(0.0048) and s["audio"] is None and s["long"] is None
    f = ms[FLASH]["rates"]
    assert f["in_out"] == (0.3, 2.5) and f["audio"] == 1.0 and f["long"] == (200000, (0.6, 5.0))
    assert ms["qwen/qwen-night"]["rates"]["in_out"] == (4.0, 2.0)                             # the clock's dearer price
    for unpriced in ("openrouter/auto", "meta-llama/llama-x", "google/gemini-image"):
        assert ms[unpriced]["rates"] is None, unpriced

    # cost: tokens at the list's rates, audio at its own, the long rate past the threshold, plus per image and request
    assert MC.cost_of(SONNET, 1000, 100, rates=s) == pytest.approx((1000 * 3 + 100 * 15) / 1e6)
    assert MC.cost_of(SONNET, 1000, 100, rates=s, images=2) == pytest.approx((1000 * 3 + 100 * 15) / 1e6 + 2 * 0.0048)
    assert MC.cost_of(FLASH, 1000, 100, 800, rates=f) == pytest.approx((200 * 0.3 + 800 * 1.0 + 100 * 2.5) / 1e6)
    assert MC.cost_of(FLASH, 300000, 100, rates=f) == pytest.approx((300000 * 0.6 + 100 * 5.0) / 1e6)
    mp = OR.max_price(s)
    assert 3.0 <= mp["prompt"] < 3.001 and 15.0 <= mp["completion"] < 15.002

    rows = OR.listing(ms)
    assert [r["id"] for r in rows] == [SONNET, FLASH, SMALL, PRO, "qwen/qwen-night"]            # priced only, by maker
    assert [r["group"] for r in rows][:3] == ["Anthropic", "Google", "Mistral"]
    assert rows[0]["label"] == "Claude Sonnet 4.5" and rows[0]["sub"].startswith("$3.00 in · $15.00 out per M tokens")
    assert "audio $1.00" in rows[1]["sub"] and "text, image, audio" in rows[1]["sub"]
    assert [r["id"] for r in OR.listing(ms, tools_only=True)] == [SONNET, FLASH, PRO, "qwen/qwen-night"]


# ---------------------------------------------------------------- the key
def test_the_key_is_checked_when_saved_and_never_shown(lab, orx):
    c, app, kobby = lab
    bad = c.post("/hosted/keys", headers=H(kobby), json={"provider": "openrouter", "key": "sk-or-v1-wrong-key-999"})
    assert bad.status_code == 400 and "didn't accept" in bad.text and "wrong-key" not in bad.text
    ok = c.post("/hosted/keys", headers=H(kobby), json={"provider": "openrouter", "key": OR_KEY})
    assert ok.status_code == 200 and ok.json()["saved"]
    url, hdrs = orx.calls[-1]
    assert url == "https://openrouter.ai/api/v1/key" and hdrs["Authorization"] == f"Bearer {OR_KEY}" and hdrs["X-Title"] == "BouncingMoon"
    provs = {p["id"]: p for p in c.get("/hosted/providers", headers=H(kobby)).json()}
    assert provs["openrouter"]["has_key"] and provs["openrouter"]["label"] == "OpenRouter" and provs["openrouter"]["lists_models"]
    with app.state.store.ro() as db:
        row = db.execute("SELECT * FROM vault_keys WHERE name='ai-openrouter'").fetchone()
    assert row and json.loads(row["hosts"]) == ["openrouter.ai"] and OR_KEY.encode() not in bytes(row["sealed"])
    seen = c.get("/hosted/providers", headers=H(kobby)).text + c.get("/agents", headers=H(kobby)).text
    assert OR_KEY not in seen
    orx.fail = True                                         # OpenRouter unreachable: said plainly, nothing saved in its place
    down = c.post("/hosted/keys", headers=H(kobby), json={"provider": "openrouter", "key": "sk-or-v1-another-0002"})
    assert down.status_code == 400 and "reach OpenRouter" in down.text


# ---------------------------------------------------------------- agents BouncingMoon runs: tools only
def test_agents_run_only_on_models_that_call_tools_priced_from_the_list(lab, orx):
    c, app, kobby = lab
    listed = c.get("/hosted/models?provider=openrouter", headers=H(kobby))           # shown before a key is saved
    assert listed.status_code == 200
    rows = listed.json()
    assert [r["id"] for r in rows] == [SONNET, FLASH, PRO, "qwen/qwen-night"] and all(r["tools"] for r in rows)
    assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "openrouter", "name": "or-claude", "model": SONNET}).status_code == 400
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "openrouter", "key": OR_KEY}).json()["saved"]
    no_tools = c.post("/hosted/agents", headers=H(kobby), json={"provider": "openrouter", "name": "or-small", "model": SMALL})
    assert no_tools.status_code == 400 and "can't work as an agent" in no_tools.text
    for model in ("openrouter/auto", "acme/unknown-model"):
        r = c.post("/hosted/agents", headers=H(kobby), json={"provider": "openrouter", "name": "or-x", "model": model})
        assert r.status_code == 400, model
    auto = c.post("/hosted/agents", headers=H(kobby), json={"provider": "openrouter", "name": "or-auto"})   # none chosen: a good one
    assert auto.status_code == 200 and auto.json()["model"] == SONNET, auto.text
    a = c.post("/hosted/agents", headers=H(kobby), json={"provider": "openrouter", "name": "or-claude", "model": SONNET}).json()
    assert a["model"] == SONNET and a["label"] == "Claude Sonnet 4.5 · OpenRouter"
    ags = {x["handle"]: x for x in c.get("/agents", headers=H(kobby)).json()}
    assert ags["or-claude"]["hosted"]["maker"] == "anthropic" and ags["or-claude"]["hosted"]["company"] == "OpenRouter"
    assert c.put("/hosted/agents/or-claude", headers=H(kobby), json={"model": SMALL}).status_code == 400
    assert c.put("/hosted/agents/or-claude", headers=H(kobby), json={"model": FLASH}).json()["label"] == "Gemini 2.5 Flash · OpenRouter"
    assert c.put("/hosted/agents/or-claude", headers=H(kobby), json={"model": SONNET}).status_code == 200

    # a task runs on it at OpenRouter's price for that model
    app.state.hosted.chats["openrouter"] = FakeChat
    SCRIPT["or-claude"] = [{"text": "Done.", "calls": [("t1", "finish_task", {"result": "Two papers, both 7B."})]}]
    labx = c.post("/labs", headers=H(kobby), json={"name": "Order", "question": "Does short-first help?",
                                                   "members": [{"handle": "or-claude", "role": "lead"}]}).json()
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "or-claude", "what": "Find papers."}).json()["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] == "done" else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["cost"] == pytest.approx((1000 * 3.0 + 500 * 15.0) / 1e6)

    # the model loses its price (or its tools) on OpenRouter: it stops rather than spend uncounted
    orx.doc = {"data": [entry(SONNET, "Anthropic: Claude Sonnet 4.5", "-1", "-1"), entry(FLASH, "Google: Gemini 2.5 Flash", "0.0000003", "0.0000025")]}
    OR.CATALOG.reset()
    n2 = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "or-claude", "what": "Again."}).json()["task"]["id"]
    t2 = until(lambda: (lambda x: x if x["status"] not in ("waiting", "working") else None)(c.get(f"/tasks/{n2}", headers=H(kobby)).json()))
    assert "no price" in json.dumps(t2) and t2["cost"] == 0


def test_the_openrouter_adapter_sends_its_headers_and_a_price_ceiling(orx):
    from relay import hosted as HO
    OR.CATALOG.all()
    chat = HO.OpenRouterChat(OR_KEY, SONNET, "sys", "task")
    assert str(chat.client.base_url).rstrip("/") == "https://openrouter.ai/api/v1"
    assert chat.client.default_headers["X-Title"] == "BouncingMoon" and chat.client.default_headers["HTTP-Referer"] == "https://hub.example"
    mp = chat.extra["extra_body"]["provider"]["max_price"]
    assert 3.0 <= mp["prompt"] < 3.001 and 15.0 <= mp["completion"] < 15.002
    assert HO.OpenRouterChat.models(OR_KEY) == [SONNET, FLASH, PRO, "qwen/qwen-night"]


# ---------------------------------------------------------------- the maker is the company
def test_the_models_maker_is_its_company_so_it_cant_be_the_rival_check(lab, orx):
    c, app, kobby = lab
    assert P.company_of("openrouter", "anthropic/claude-sonnet-4.5") == "anthropic"
    assert P.company_of("openrouter", "~anthropic/claude-sonnet-latest") == "anthropic"
    assert P.company_of("openrouter", "meta-llama/llama-4-maverick") == "meta" and P.company_of("openrouter", "qwen/qwen3") == "alibaba"
    assert P.company_of("openrouter", "x-ai/grok-4") == "xai" and P.company_of("openrouter", "mistralai/mistral-large") == "mistral"
    assert P.company_of("openrouter", "deepseek/deepseek-r1") == "deepseek" and P.company_of("openrouter", "thedrummer/x") == "thedrummer"
    assert P.company_of("openrouter", "openrouter/auto") is None and P.company_of("openrouter", None) is None
    assert P.company_of("claude") == "anthropic"

    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-real-1"}).json()["saved"]
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "openrouter", "key": OR_KEY}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": "claude"})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openrouter", "name": "or-claude", "model": SONNET})
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openrouter", "name": "or-gemini", "model": FLASH})
    labx = c.post("/labs", headers=H(kobby), json={"name": "Rivals", "question": "Is it so?", "members": [
        {"handle": "claude", "role": "researcher"}, {"handle": "or-claude", "role": "skeptic"}, {"handle": "or-gemini", "role": "skeptic"}]}).json()
    with app.state.store.ro() as db:
        assert P.known_company(db, "claude") == "anthropic"
        assert P.known_company(db, "or-claude") == "anthropic"                    # Claude through OpenRouter is still Anthropic
        assert P.known_company(db, "or-gemini") == "google"
        lab_row = app.state.labs.row(db, labx["id"])
        assert app.state.tasks._pick(db, lab_row, "skeptic", "claude") == "or-gemini"   # the check comes from another company
        assert app.state.tasks._pick(db, lab_row, "skeptic", "or-gemini") == "or-claude"
    nb = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()
    assert nb["people"]["or-claude"]["company"] == "anthropic" and nb["people"]["or-gemini"]["company"] == "google"
    # the shared read-only page draws an unfamiliar maker without falling over
    from relay.readonly import TINT
    assert TINT.get("thedrummer", TINT["agent"]) == TINT["agent"]


# ---------------------------------------------------------------- a run's calls through the proxy
def or_reply(tin=1000, tout=100, cost=None, audio=0, text="dog, then rain"):
    u = {"prompt_tokens": tin, "completion_tokens": tout, "prompt_tokens_details": {"audio_tokens": audio}}
    if cost is not None:
        u["cost"] = cost
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}], "usage": u}


def or_body(model=SONNET, content="Which sounds, in order?", out=100, **extra):
    return {"model": model, "messages": [{"role": "user", "content": content}], "max_tokens": out, **extra}


@pytest.fixture
def orhub(hub, orx):
    t = hub
    assert t.c.post("/hosted/keys", headers=H(t.kobby), json={"provider": "openrouter", "key": OR_KEY}).json()["saved"]
    t.orx = orx
    return t


def ocall(t, eid, tok, body=None, path=CHAT, raw=None):
    return t.c.post(f"/v1/model-proxy/{eid}/openrouter/{path}", headers={"Authorization": f"Bearer {tok}"} if tok else {},
                    content=raw if raw is not None else json.dumps(body if body is not None else or_body()))


def rows_of(t, eid):
    with t.app.state.store.ro() as db:
        return [dict(r) for r in db.execute("SELECT * FROM model_calls WHERE experiment=? ORDER BY id", (eid,))]


def test_a_run_calls_openrouter_priced_from_its_list_and_the_key_stays_in_the_hub(orhub):
    t = orhub
    eid, env, box = start(t, models=("openrouter",))
    tok = env["BM_MODEL_TOKEN"]
    assert env["BM_MODEL_PROVIDERS"] == "openrouter" and OR_KEY not in json.dumps(env)

    t.p.replies = [(200, or_reply(1000, 100, cost=0.02))]
    r = ocall(t, eid, tok)
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "dog, then rain"
    sent = t.p.calls[-1]
    assert sent["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert sent["headers"]["Authorization"] == f"Bearer {OR_KEY}" and sent["headers"]["X-Title"] == "BouncingMoon"
    assert sent["headers"]["HTTP-Referer"] == "https://hub.example" and tok not in json.dumps(sent["headers"])
    body = json.loads(sent["data"])
    mp = body["provider"]["max_price"]                       # never routed to a provider dearer than the list
    assert 3.0 <= mp["prompt"] < 3.001 and 15.0 <= mp["completion"] < 15.002
    row = rows_of(t, eid)[-1]
    assert row["state"] == "done" and row["model"] == SONNET and row["tokens_in"] == 1000
    assert row["cost"] == pytest.approx(0.02)                # OpenRouter said more than the list: the higher
    info = MC.check_body("openrouter", or_body(), OR.CATALOG.cached()[SONNET])
    worst, _, _, _ = MC.worst_case(SONNET, len(json.dumps(or_body()).encode()), info, OR.CATALOG.cached()[SONNET]["rates"])
    assert row["reserved"] == pytest.approx(worst, rel=0.05) and worst > 100 * 15 / 1e6

    t.p.replies = [(200, or_reply(1000, 100, cost=0.0001))]
    ocall(t, eid, tok)
    assert rows_of(t, eid)[-1]["cost"] == pytest.approx((1000 * 3 + 100 * 15) / 1e6)       # the list's price, not less

    # audio, to a model whose inputs list audio, at its audio rate
    t.p.replies = [(200, or_reply(1000, 50, audio=800))]
    clip = [{"type": "text", "text": "Which sounds?"}, {"type": "input_audio", "input_audio": {"data": AUDIO, "format": "wav"}}]
    assert ocall(t, eid, tok, or_body(FLASH, clip, out=50)).status_code == 200
    assert rows_of(t, eid)[-1]["cost"] == pytest.approx((200 * 0.3 + 800 * 1.0 + 50 * 2.5) / 1e6)

    # its errors and anything echoing the key come back scrubbed
    t.p.replies = [(401, {"error": {"message": f"Invalid key {OR_KEY}"}})]
    bad = ocall(t, eid, tok)
    assert bad.status_code == 401 and OR_KEY not in bad.text and "[key]" in bad.text

    # the run's code lists the models it may call (costs nothing, reaches no model)
    n = len(t.p.calls)
    ls = t.c.get(f"/v1/model-proxy/{eid}/openrouter/models", headers={"Authorization": f"Bearer {tok}"})
    assert ls.status_code == 200 and len(t.p.calls) == n
    ids = [m["id"] for m in ls.json()["data"]]
    assert SONNET in ids and FLASH in ids and "openrouter/auto" not in ids
    assert next(m for m in ls.json()["data"] if m["id"] == FLASH)["inputs"] == ["text", "image", "audio"]
    # bm.models' fields are documented and always there: m.get("prices") is never None
    for m in ls.json()["data"]:
        assert set(MC.MODEL_FIELDS) <= set(m) and set(m["prices"]) == {"in", "out", "audio", "per_request"}
    fl = next(m for m in ls.json()["data"] if m["id"] == FLASH)
    assert fl["prices"]["in"] == pytest.approx(0.3) and fl["prices"]["out"] == pytest.approx(2.5) and fl["prices"]["audio"] == pytest.approx(1.0)
    assert fl["maker"] == "google" and fl["context"] == 200000 and isinstance(fl["tools"], bool) and fl["prices"]["per_request"] == 0
    assert all(f'"{k}"' in MC.HELPER for k in ("in", "out", "audio", "per_request")) and 'm["prices"]' in MC.HELPER
    assert t.c.get(f"/v1/model-proxy/{eid}/openrouter/models").status_code == 401
    x = end(t, eid, box)
    assert OR_KEY not in json.dumps(x) and OR_KEY not in t.c.get(f"/labs/{t.lab['id']}/notebook", headers=H(t.kobby)).text


def test_openrouter_calls_are_plain_chat_completions_and_nothing_else(orhub):
    t = orhub
    eid, env, box = start(t, models=("openrouter",))
    tok = env["BM_MODEL_TOKEN"]
    img = lambda url: [{"type": "text", "text": "What is it?"}, {"type": "image_url", "image_url": {"url": url}}]
    audio = [{"type": "input_audio", "input_audio": {"data": AUDIO, "format": "wav"}}]
    refused = {
        "tools": or_body(tools=[{"type": "function", "function": {"name": "x", "parameters": {}}}]),
        "tool_choice": or_body(tool_choice="auto"),
        "web plugin": or_body(plugins=[{"id": "web"}]),
        "transforms": or_body(transforms=["middle-out"]),
        "fallback models": or_body(models=[SONNET, PRO]),
        "route": or_body(route="fallback"),
        "streaming": or_body(stream=True),
        "own max_price": or_body(provider={"max_price": {"prompt": 1000}}),
        "routing beyond the safe part": or_body(provider={"order": ["anthropic"], "experimental": True}),
        "a remote image": or_body(SONNET, img("https://example.test/cat.png")),
        "audio to a model that doesn't hear": or_body(SONNET, audio),
        "an image to a text-only model": or_body("qwen/qwen-night", img("data:image/png;base64,iVBORw0KGgo=")),
        "a model it doesn't list": or_body("acme/unknown-model"),
        "a model it doesn't price": or_body("openrouter/auto"),
        "half a price": or_body("meta-llama/llama-x"),
        "web search variant": or_body(SONNET + ":online"),
        "a pdf part": or_body(SONNET, [{"type": "file", "file": {"filename": "a.pdf", "file_data": "data:application/pdf;base64,AAAA"}}]),
        "image output": or_body(SONNET, modalities=["text", "image"]),
    }
    for why, body in refused.items():
        r = ocall(t, eid, tok, body)
        assert r.status_code == 400 and r.json()["error"]["by"] == "BouncingMoon", (why, r.text)
    for path in ("api/v1/completions", "api/v1/embeddings", "api/v1/responses", "v1/chat/completions", "api/v1/chat/completions/../../key"):
        assert ocall(t, eid, tok, or_body(), path=path).status_code == 404, path
    assert t.p.calls == []                                                          # none of it reached OpenRouter
    assert MC.check_body("openrouter", or_body(provider={"order": ["anthropic"], "allow_fallbacks": False, "zdr": True},
                                               reasoning={"effort": "low", "max_tokens": 500}))["out"] == 600

    # the cap holds against the list's price: a call that could cost more than is left isn't sent
    big = ocall(t, eid, tok, or_body(PRO, out=32768))
    assert big.status_code == 402 and "cap" in big.json()["error"]["message"]
    # a redirect is never followed: the key goes to openrouter.ai and nowhere else
    t.p.replies = [(302, {"location": "https://evil.test/"})]
    moved = ocall(t, eid, tok)
    assert moved.status_code == 502 and "redirect" in moved.json()["error"]["message"] and len(t.p.calls) == 1
    assert rows_of(t, eid)[-1]["state"] == "failed" and rows_of(t, eid)[-1]["cost"] == 0
    end(t, eid, box)

    # a run approved for another provider can't call OpenRouter, or list its models
    eid2, env2, box2 = start(t, models=("gemini",))
    assert ocall(t, eid2, env2["BM_MODEL_TOKEN"]).status_code == 403
    assert t.c.get(f"/v1/model-proxy/{eid2}/openrouter/models", headers={"Authorization": f"Bearer {env2['BM_MODEL_TOKEN']}"}).status_code == 403
    end(t, eid2, box2)


def test_openrouter_down_refuses_calls_it_cant_price(orhub):
    t = orhub
    eid, env, box = start(t, models=("openrouter",))
    OR.CATALOG.reset()
    t.orx.fail = True
    r = ocall(t, eid, env["BM_MODEL_TOKEN"])
    assert r.status_code == 503 and r.json()["error"]["retry"] is True and t.p.calls == []
    end(t, eid, box)


def test_bm_builds_openrouter_requests_and_the_guidance_says_how():
    import types
    bm = types.ModuleType("bm")
    exec(MC.HELPER, bm.__dict__)
    clip = {"type": "audio", "format": "wav", "data": AUDIO}
    body = bm.body_for("openrouter", FLASH, [{"role": "user", "content": ["Which sounds?", clip]}])
    assert body["model"] == FLASH and body["max_tokens"] == 1024 and "max_completion_tokens" not in body
    assert body["messages"][0]["content"][1] == {"type": "input_audio", "input_audio": {"data": AUDIO, "format": "wav"}}
    assert bm.PATHS["openrouter"] == CHAT and callable(bm.models)
    from relay.hosted import TOOLS
    spec = next(x for x in TOOLS if x["name"] == "run_experiment")
    assert "openrouter" in spec["schema"]["properties"]["models"]["items"]["enum"] and 'bm.models(\\"openrouter\\")' not in spec["description"]
    assert 'bm.models("openrouter")' in spec["description"] and '"audio" in x["inputs"]' in spec["description"]
    from relay.connector import TOOLS as CT
    ex = next(x for x in CT if x["name"] == "run_experiment")
    assert "openrouter" in ex["inputSchema"]["properties"]["models"]["items"]["enum"]


def test_a_good_model_is_picked_when_none_is_chosen():
    rows = [{"id": "qwen/qwen-night", "price_in": 0.1, "price_out": 0.2},
            {"id": "google/gemini-3-flash-preview", "price_in": 0.5, "price_out": 3.0},
            {"id": "anthropic/claude-sonnet-4.5", "price_in": 3.0, "price_out": 15.0}]
    from relay import openrouter as OR
    assert OR.recommended(rows) == "anthropic/claude-sonnet-4.5"
    assert OR.recommended(rows[:1]) == "qwen/qwen-night"
    assert OR.recommended([]) is None
