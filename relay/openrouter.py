"""OpenRouter: one key, hundreds of models from many makers, through OpenRouter's OpenAI-compatible API.

What the hub needs from it, in one place:

- The catalogue: GET /api/v1/models lists every model with its id (maker/model), its name, its prices per token, its
  context, the kinds of input it takes (text, image, audio) and the request parameters it supports (tools among them).
  It is fetched at most every CACHE_SECONDS and kept in memory; when a fetch fails the last good list stays in use.
- Prices: the list's own, per token, turned into dollars per million tokens. A model whose price can't be read
  (missing, negative like the routers' -1, not a number) has no price, and the hub refuses it everywhere: better than
  counting it as free. A price that changes with the prompt's length (`overrides` with min_prompt_tokens) is the
  model's long-prompt rate; one that changes with the time of day counts at whichever is higher.
- The maker: the id's prefix (anthropic/claude-…) says which company made the model, so an agent running anthropic/…
  through OpenRouter counts as Anthropic when the hub looks for a check from another company.
- The key check: GET /api/v1/key with the key (OpenRouter's own way to check a key; it costs nothing).
- The headers OpenRouter asks apps to send: HTTP-Referer with the hub's public address and X-Title "BouncingMoon".
  Nothing about a person.

HTTP sits behind `http_get`, so tests run with no network. Redirects are never followed: a key goes to openrouter.ai alone.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import re
import ssl
import threading
import time
from typing import Optional

HOST = "openrouter.ai"
BASE = f"https://{HOST}/api/v1"
CHAT_PATH = "api/v1/chat/completions"          # the one endpoint the hub calls, for agents and for runs
CACHE_SECONDS = 6 * 3600                       # how long a fetched list is used before it's fetched again
RETRY_SECONDS = 300                            # after a failed fetch, the cached list is used this long before trying again
LIST_MAX = 32 * 2**20                          # bytes of one page of the list
PAGES_MAX = 20
TIMEOUT = 20
TITLE = "BouncingMoon"
# an OpenRouter model id: maker/model, and maybe a variant (:free, :beta); a leading ~ marks an alias that tracks the latest
ID_RE = re.compile(r"^~?[a-z0-9][a-z0-9._\-]{0,60}/[A-Za-z0-9][A-Za-z0-9._\-]{0,120}(?::[a-z0-9\-]{1,20})?$")
# variants that change what a call does or where it goes: web search (billed per search), routing shortcuts
VARIANTS_REFUSED = ("online", "nitro", "floor")

# The company behind each maker prefix (a few makers publish under more than one name). A prefix not here is its own
# company: the maker is who made the model. openrouter/… are OpenRouter's routers and previews: the model behind them
# isn't known, so they say nothing about the company.
MAKERS = {"anthropic": "anthropic", "openai": "openai", "google": "google", "x-ai": "xai", "xai": "xai",
          "meta-llama": "meta", "meta": "meta", "mistralai": "mistral", "mistral": "mistral", "qwen": "alibaba",
          "alibaba": "alibaba", "deepseek": "deepseek", "cohere": "cohere", "microsoft": "microsoft", "amazon": "amazon",
          "nvidia": "nvidia", "moonshotai": "moonshot", "z-ai": "zhipu", "thudm": "zhipu", "minimax": "minimax",
          "perplexity": "perplexity", "ai21": "ai21", "baidu": "baidu", "tencent": "tencent", "bytedance": "bytedance",
          "bytedance-seed": "bytedance", "ibm-granite": "ibm", "inflection": "inflection", "liquid": "liquid",
          "nousresearch": "nous", "stepfun-ai": "stepfun", "inception": "inception", "arcee-ai": "arcee"}
UNKNOWN_MAKERS = ("openrouter",)


class OpenRouterError(Exception):
    """OpenRouter couldn't be reached, or said no; the text says so in plain words (never with a key in it)."""
    def __init__(self, why: str, status: int = 0):
        super().__init__(why)
        self.status = status


def maker(model_id: Optional[str]) -> Optional[str]:
    """The maker prefix of an OpenRouter model id: anthropic for anthropic/claude-sonnet-4.5."""
    if not model_id or "/" not in model_id:
        return None
    return model_id.lstrip("~").split("/", 1)[0].lower() or None


def maker_company(model_id: Optional[str]) -> Optional[str]:
    """The company that made an OpenRouter model, from its id's prefix, or None when it isn't known."""
    m = maker(model_id)
    if not m or m in UNKNOWN_MAKERS:
        return None
    return MAKERS.get(m, m)


def public_url() -> Optional[str]:
    """The hub's own public address (scheme and host), for HTTP-Referer: never one taken from a request."""
    for v in (os.environ.get("RELAY_PUBLIC_URL"), os.environ.get("RELAY_MODEL_URL")):
        m = re.match(r"^(https://[A-Za-z0-9.\-]+(?::\d+)?)", (v or "").strip())
        if m:
            return m.group(1)
    dom = (os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip().lower()
    return f"https://{dom}" if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", dom) else None


def headers(key: Optional[str] = None) -> dict:
    """The headers every request to OpenRouter carries: the app's attribution, and the key when there is one."""
    out = {"X-Title": TITLE, "X-OpenRouter-Title": TITLE}
    url = public_url()
    if url:
        out["HTTP-Referer"] = url
    if key:
        out["Authorization"] = f"Bearer {key}"
    return out


def http_get(url: str, hdrs: dict, timeout: float = TIMEOUT) -> tuple:
    """GET from openrouter.ai: (status, body bytes). http.client straight: a redirect is a reply like any other, never
    followed. Raises OSError (or http.client's errors) when it can't connect."""
    m = re.fullmatch(r"https://" + re.escape(HOST) + r"(/[^\s#]*)", url)
    if not m:
        raise OpenRouterError("Not an openrouter.ai address.")
    conn = http.client.HTTPSConnection(HOST, 443, timeout=timeout, context=ssl.create_default_context())
    try:
        conn.request("GET", m.group(1), headers={"Accept": "application/json", "User-Agent": "BouncingMoon", **hdrs})
        r = conn.getresponse()
        return r.status, r.read(LIST_MAX + 1)
    finally:
        conn.close()


def _get(url: str, key: Optional[str] = None) -> tuple:
    try:
        status, body = http_get(url, headers(key), TIMEOUT)
    except OpenRouterError:
        raise
    except Exception as e:
        raise OpenRouterError(f"Couldn't reach OpenRouter ({type(e).__name__}).") from None
    if key:
        body = body.replace(key.encode(), b"[key]")
    return status, body


def check_key(key: str) -> None:
    """Raise OpenRouterError unless OpenRouter takes this key (GET /api/v1/key)."""
    status, _ = _get(f"{BASE}/key", key)
    if status in (401, 403):
        raise OpenRouterError("OpenRouter didn't accept that key. Copy it again from openrouter.ai/settings/keys.", status)
    if not 200 <= status < 300:
        raise OpenRouterError(f"Couldn't check the key with OpenRouter (it answered {status}). Try again in a moment.", status)


# ---------------------------------------------------------------- prices
def _usd(v) -> Optional[float]:
    """A price from the list (a string of dollars), or None when it isn't a price the hub can count."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x >= 0 else None


def _per_million(x: float) -> float:
    return round(x * 1e6, 6)


def rates(raw: dict) -> Optional[dict]:
    """A listed model's prices, in the shape the hub's cost code reads: {in_out: ($/M in, $/M out), audio: $/M audio in
    or None, long: (prompt tokens above which, ($/M in, $/M out)) or None, image: $ per image, request: $ per request,
    cache_read and cache_write: $/M or None when not listed, verified: True}. None when any price it lists can't be read."""
    p = raw.get("pricing") if isinstance(raw, dict) else None
    if not isinstance(p, dict):
        return None
    got = {}
    for k in ("prompt", "completion"):
        v = _usd(p.get(k))
        if v is None:
            return None
        got[k] = v
    for k in ("audio", "internal_reasoning", "image", "request"):
        if p.get(k) not in (None, ""):
            v = _usd(p.get(k))
            if v is None:
                return None
            got[k] = v
    long_at, long = None, {}
    for o in p.get("overrides") or []:
        if not isinstance(o, dict):
            return None
        vals = {}
        for k in ("prompt", "completion", "audio", "input_cache_read", "input_cache_write"):
            if o.get(k) not in (None, ""):
                v = _usd(o.get(k))
                if v is None:
                    return None
                vals[k] = v
        at = o.get("min_prompt_tokens")
        timed = any(o.get(k) is not None for k in ("utc_start", "utc_end", "utc_days"))
        if isinstance(at, (int, float)) and not isinstance(at, bool) and at >= 0 and not timed:
            long_at = int(at) if long_at is None else min(long_at, int(at))
            for k, v in vals.items():
                long[k] = max(long.get(k, 0.0), v)
        else:                                  # by the clock, or unconditional: whichever price is higher
            for k, v in vals.items():
                got[k] = max(got.get(k, 0.0), v)
    pin, pout = got["prompt"], max(got["completion"], got.get("internal_reasoning", 0.0))
    audio = got.get("audio")
    if long_at is not None:
        lin, lout = max(pin, long.get("prompt", pin)), max(pout, long.get("completion", pout))
        if "audio" in long:
            audio = max(audio or 0.0, long["audio"])
        long_rate = (long_at, (_per_million(lin), _per_million(lout)))
    else:
        long_rate = None
    # prompt caching's own prices, when listed; one it lists but can't be read counts at the full input rate. Past the
    # long-prompt threshold: the override's cache price, or the base one scaled as the input rate is
    cache = {}
    for k in ("cache_read", "cache_write"):
        listed, said = p.get(f"input_{k}"), got.get(f"input_{k}")         # said: a by-the-clock or unconditional override
        v = _usd(listed)
        cache[k] = None if v is None and listed not in (None, "") else \
            (max(v or 0.0, said or 0.0) if v is not None or said is not None else None)
    long_cache = None
    if long_at is not None:
        lin = max(pin, long.get("prompt", pin))
        long_cache = {k: max(v, long.get(f"input_{k}", 0.0)) if f"input_{k}" in long or not pin else v * lin / pin
                      for k, v in cache.items() if v is not None}
        long_cache = {k: _per_million(long_cache[k]) if k in long_cache else None for k in cache}
    return {"in_out": (_per_million(pin), _per_million(pout)), "audio": None if audio is None else _per_million(audio),
            "long": long_rate, "image": got.get("image", 0.0), "request": got.get("request", 0.0), "verified": True,
            **{k: None if v is None else _per_million(v) for k, v in cache.items()}, "long_cache": long_cache}


def max_price(r: dict) -> dict:
    """The most OpenRouter may route a call to, for `provider.max_price` ($ per million tokens, $ per image and per
    request): the listed price, with a hair of room for rounding. A provider dearer than the list isn't used, so what
    the hub reserves holds."""
    up = lambda x: round(x * 1.0001 + 1e-9, 9)
    pin, pout = r["in_out"]
    return {"prompt": up(pin), "completion": up(pout), "image": up(r["image"]), "request": up(r["request"])}


def _model(raw: dict) -> Optional[dict]:
    mid = raw.get("id") if isinstance(raw, dict) else None
    if not isinstance(mid, str) or not ID_RE.match(mid):
        return None
    arch = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
    ins = [str(x).lower() for x in arch.get("input_modalities") or [] if isinstance(x, str)] or ["text"]
    outs = [str(x).lower() for x in arch.get("output_modalities") or [] if isinstance(x, str)] or ["text"]
    params = [str(x) for x in raw.get("supported_parameters") or [] if isinstance(x, str)]
    top = raw.get("top_provider") if isinstance(raw.get("top_provider"), dict) else {}
    r = rates(raw)
    # a model that makes pictures or video bills for them by its own rates: the hub counts text out only
    if r is not None and ("text" not in outs or any(o in ("image", "video") for o in outs)):
        r = None
    name = str(raw.get("name") or mid)[:120]
    who, _, short = name.partition(": ")
    ctx = raw.get("context_length")
    mo = top.get("max_completion_tokens")
    return {"id": mid, "name": name, "short": short if short else name, "maker": maker(mid),
            "maker_name": who if short else (maker(mid) or ""), "company": maker_company(mid), "rates": r,
            "inputs": ins, "outputs": outs, "tools": "tools" in params, "params": params,
            "context": ctx if isinstance(ctx, int) and not isinstance(ctx, bool) else None,
            "max_out": mo if isinstance(mo, int) and not isinstance(mo, bool) else None}


def fetch_models(key: Optional[str] = None) -> dict:
    """The whole list from OpenRouter: {id: model}. Follows the list's own next page on openrouter.ai, at most PAGES_MAX."""
    url, out = f"{BASE}/models", {}
    for _ in range(PAGES_MAX):
        status, body = _get(url, key)
        if status in (401, 403) and not key:
            raise OpenRouterError("OpenRouter wants a key to list its models.", status)
        if not 200 <= status < 300:
            raise OpenRouterError(f"OpenRouter's model list answered {status}.", status)
        if len(body) > LIST_MAX:
            raise OpenRouterError("OpenRouter's model list was too big to read.")
        try:
            doc = json.loads(body)
        except ValueError:
            raise OpenRouterError("OpenRouter's model list wasn't JSON.") from None
        data = doc.get("data") if isinstance(doc, dict) else None
        if not isinstance(data, list):
            raise OpenRouterError("OpenRouter's model list had no models in it.")
        for raw in data:
            m = _model(raw)
            if m:
                out[m["id"]] = m
        nxt = (doc.get("links") or {}).get("next") if isinstance(doc.get("links"), dict) else None
        if not nxt or not isinstance(nxt, str) or not nxt.startswith(f"https://{HOST}/api/v1/models"):
            break
        url = nxt
    if not any(m["rates"] for m in out.values()):
        raise OpenRouterError("OpenRouter's model list had no model with a price the hub can read.")
    return out


class Catalog:
    """The list, kept: fetched at most every CACHE_SECONDS, and the last good one used when a fetch fails."""
    def __init__(self, clock=time.time):
        self.clock = clock
        self.models: Optional[dict] = None
        self.fetched = self.failed = 0.0
        self.lock = threading.Lock()                 # one fetch at a time

    def reset(self) -> None:
        with self.lock:
            self.models, self.fetched, self.failed = None, 0.0, 0.0

    def cached(self) -> dict:
        return self.models or {}

    def all(self, key: Optional[str] = None) -> dict:
        """{id: model}. Raises OpenRouterError only when there is no list at all."""
        with self.lock:
            now = self.clock()
            if self.models is not None and (now - self.fetched < CACHE_SECONDS or now - self.failed < RETRY_SECONDS):
                return self.models
            try:
                try:
                    got = fetch_models()                   # the list is public: fetched without a key first
                except OpenRouterError as e:
                    if not key or e.status not in (401, 403):
                        raise
                    got = fetch_models(key)
            except OpenRouterError:
                self.failed = now
                if self.models is not None:
                    return self.models
                raise
            self.models, self.fetched = got, now
            return got

    def find(self, model_id: str, key: Optional[str] = None) -> Optional[dict]:
        return self.all(key).get(model_id)


CATALOG = Catalog()


# ---------------------------------------------------------------- what the app shows
def _money(x: float) -> str:
    return "free" if x == 0 else f"${x:.2f}" if x >= 0.1 else f"${x:.3f}".rstrip("0")


# the model picked for you when you don't choose one: a strong, well-known agent model first, else the cheapest that works
PREFERRED = ("anthropic/claude-sonnet", "openai/gpt-5", "google/gemini-3-flash", "google/gemini-3", "anthropic/claude", "openai/gpt")


def recommended(rows: list) -> Optional[str]:
    """The default model in a listing: the first preferred family present (its newest-looking id), else the cheapest."""
    # the standard model only: never a variant (":batch", ":free", ":thinking", ":online", "-preview", dated snapshots)
    std = lambda i: ":" not in i and not re.search(r"(-preview|-exp|-beta|-batch|-\d{4}-?\d{2}-?\d{2}|-\d{6,8})$", i)
    for pre in PREFERRED:
        hits = [r for r in rows if r["id"].startswith(pre) and std(r["id"])]
        if hits:
            return sorted(hits, key=lambda r: r["id"], reverse=True)[0]["id"]
    priced = [r for r in rows if r.get("price_in") is not None and std(r["id"])] or [r for r in rows if r.get("price_in") is not None]
    return min(priced, key=lambda r: (r["price_in"] or 0) + (r["price_out"] or 0))["id"] if priced else None


def listing(models: dict, tools_only: bool = False) -> list:
    """The models people pick from: priced ones only, grouped by maker (then by name), each with its price per million
    tokens, what it takes in, and whether it can call tools."""
    rows = []
    for m in models.values():
        r = m["rates"]
        if not r or (tools_only and not m["tools"]):
            continue
        pin, pout = r["in_out"]
        price = f"{_money(pin)} in · {_money(pout)} out per M tokens" if (pin or pout) else "free"
        if r["audio"] is not None and "audio" in m["inputs"]:
            price += f" · audio {_money(r['audio'])}"
        ins = ", ".join(i for i in m["inputs"] if i in ("text", "image", "audio", "video", "file"))
        ctx = f"{m['context'] // 1000}K context" if m["context"] else None
        sub = " · ".join(x for x in (price, ins, ctx, "tools" if m["tools"] else None) if x)
        rows.append({"id": m["id"], "label": m["short"], "name": m["name"], "group": m["maker_name"] or m["maker"] or "Other",
                     "sub": sub, "maker": m["maker"], "company": m["company"], "inputs": m["inputs"], "tools": m["tools"],
                     "price_in": pin, "price_out": pout, "price_audio": r["audio"], "context": m["context"]})
    rows.sort(key=lambda x: (x["group"].lower(), x["label"].lower()))
    best = recommended(rows)
    for r in rows:
        r["recommended"] = r["id"] == best
    return rows
