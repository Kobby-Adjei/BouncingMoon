"""Model calls from a run: an approved experiment's code calls Claude, GPT, Gemini or Grok with the lab head's saved
key, through the hub. The key never enters the machine.

How it holds together:

- Asking. A run names the providers it calls (`models` on the experiment) and a cap in dollars (`model_cap`). Only a run
  in the lab's cloud machine can. The person who approves it (the lab's head: it runs on their cloud account and their
  keys) sees "This run calls Gemini with your keys, up to $2.00" and approves it. Agents can't approve anything, and an
  overnight run's lease never covers it: it waits for the head.
- The token. When the run starts, the hub mints a token for that run alone and passes it in as BM_MODEL_TOKEN, with
  BM_MODEL_URL, the hub's proxy for that run. The hub keeps only its sha256. It dies when the run ends (stopped,
  finished, failed), and in any case at the run's time limit plus two minutes.
- The machine. With models and no other internet asked for, the machine reaches the hub's own domain and nothing else
  (Modal's outbound_domain_allowlist). A run that also asked for the internet (a public dataset) has it, approved as
  such; the keys still never enter the machine.
- The proxy. POST {BM_MODEL_URL}/{provider}/{path}. Only each provider's one model endpoint, by host and path:
  OpenAI chat completions (input_audio), Gemini generateContent (inline audio), Anthropic messages (text and images),
  xAI chat completions (text and images, no audio). Only models of that provider's family. No streaming, no tools that
  spend on the provider's side (web search, code execution), no audio or image output: every cost comes back as
  tokens the hub can count. A request body is at most REQUEST_MAX bytes (16 MB: about 12 MB of audio once base64'd),
  a reply at most RESPONSE_MAX.
- Money. Each call is priced from the tokens the provider reports (hosted.price_of, and audio input at its own,
  higher rate) and counts against the lab's spending limit, the same one the agents BouncingMoon runs spend from. The
  run stops getting calls once its cap or the lab's limit is reached: both are checked before each call, so a call
  already on its way can carry a run past its cap by that one call's cost (at most INFLIGHT_MAX at once).
- The record. Every call the proxy takes from a valid token is logged on its run: provider, model, request and response
  sizes, tokens, cost, status, time, and the sha256 of the request and response bodies (never the bodies: no audio is
  kept). The run's cell shows "12 model calls · Gemini 2.5 Flash · $0.41", and its receipt carries the log.

The helper the machine gets is HELPER below, written to /work/bm.py: `import bm; bm.model("gemini", ...)`.
Provider HTTP sits behind `send`, so tests run with no network.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Optional

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from .hosted import PROVIDERS, price_of

PROXY = "/v1/model-proxy"           # + /{experiment}/{provider}/{path}
REQUEST_MAX = 16 * 2**20            # bytes of one request body: about 12 MB of audio, base64'd
RESPONSE_MAX = 4 * 2**20
CAP_DEFAULT, CAP_MAX = 2.0, 100.0   # dollars a run may spend on model calls
INFLIGHT_MAX = 4                    # calls one run has open at once
CALLS_MAX = 5000                    # calls in one run
GRACE = 120                         # seconds a token outlives the run's time limit, at most
TIMEOUT = 300                       # seconds the hub waits for a provider

# Each provider's one model endpoint: its host, the paths allowed on it, and whether it hears audio.
ENDPOINTS = {
    "openai": {"host": "api.openai.com", "paths": (r"v1/chat/completions",), "audio": True},
    "gemini": {"host": "generativelanguage.googleapis.com",
               "paths": (r"v1(?:beta)?/models/(?P<model>[A-Za-z0-9][A-Za-z0-9.\-]{0,80}):generateContent",), "audio": True},
    "claude": {"host": "api.anthropic.com", "paths": (r"v1/messages",), "audio": False},
    "grok": {"host": "api.x.ai", "paths": (r"v1/chat/completions",), "audio": False},
}
FAMILY = {"openai": r"^(gpt-|o\d)", "gemini": r"^gemini-", "claude": r"^claude-", "grok": r"^grok-"}
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-_]{0,80}$")
# Fields that make the provider spend in ways the reply's token counts don't show, or stream: refused.
FORBIDDEN = {"tools", "tool_choice", "functions", "function_call", "web_search_options", "mcp_servers", "container",
             "toolConfig", "tool_config", "cachedContent", "cached_content", "audio", "prediction", "background",
             "service_tier"}
# Dollars per million audio input tokens, where a provider charges audio above text (the first match counts).
AUDIO_PRICES = [(r"^gpt-", 40.0), (r"^gemini-.*(flash|lite)", 1.0), (r"^gemini-", 2.5)]

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_tokens(
  hash TEXT PRIMARY KEY, experiment TEXT NOT NULL, lab TEXT NOT NULL, owner TEXT NOT NULL, providers TEXT NOT NULL,
  cap REAL NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, revoked REAL);
CREATE INDEX IF NOT EXISTS model_tokens_by_run ON model_tokens(experiment);
CREATE TABLE IF NOT EXISTS model_calls(
  id INTEGER PRIMARY KEY AUTOINCREMENT, experiment TEXT NOT NULL, lab TEXT NOT NULL, provider TEXT NOT NULL,
  model TEXT, path TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0, status INTEGER NOT NULL,
  request_bytes INTEGER NOT NULL DEFAULT 0, response_bytes INTEGER NOT NULL DEFAULT 0,
  request_sha256 TEXT, response_sha256 TEXT, tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
  audio_tokens INTEGER NOT NULL DEFAULT 0, cost REAL NOT NULL DEFAULT 0, ms INTEGER NOT NULL DEFAULT 0,
  error TEXT, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS model_calls_by_run ON model_calls(experiment, id);
CREATE INDEX IF NOT EXISTS model_calls_by_lab ON model_calls(lab);
"""


class Refused(Exception):
    """A call the proxy won't make: its HTTP status and why, in words the run's code can print."""
    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status, self.why = status, why


def has_table(c) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='model_calls'").fetchone())


def lab_spent(c, lab_id: str) -> float:
    """Everything a lab has spent on AI: its agents' tasks and its runs' model calls. The lab's limit is against this."""
    tasks = c.execute("SELECT COALESCE(SUM(cost), 0) FROM lab_tasks WHERE lab=?", (lab_id,)).fetchone()[0]
    calls = c.execute("SELECT COALESCE(SUM(cost), 0) FROM model_calls WHERE lab=?", (lab_id,)).fetchone()[0] if has_table(c) else 0
    return tasks + calls


def run_spent(c, eid: str) -> float:
    return c.execute("SELECT COALESCE(SUM(cost), 0) FROM model_calls WHERE experiment=?", (eid,)).fetchone()[0] if has_table(c) else 0.0


def label(provider: str) -> str:
    return PROVIDERS[provider]["label"] if provider in PROVIDERS else provider


def pretty(model: str) -> str:
    """A model's id as people say it: gemini-2.5-flash is Gemini 2.5 Flash."""
    for p in PROVIDERS.values():
        for m in p.get("models") or []:
            if m["id"] == model:
                return m["label"]
    words = []
    for i, w in enumerate((model or "").split("-")):
        if i == 0 and w.lower() == "gpt":
            words.append("GPT")
        elif w.lower() in ("gpt", "tts"):
            words.append(w.upper())
        elif re.fullmatch(r"o\d+", w) or re.fullmatch(r"\d[\w.]*", w):
            words.append(w)
        else:
            words.append(w[:1].upper() + w[1:])
    out = " ".join(words)
    return re.sub(r"^GPT (\d)", r"GPT-\1", out)


def cost_of(model: str, tokens_in: int, tokens_out: int, audio_in: int = 0) -> float:
    (pin, pout), _ = price_of(model)
    pa = max(pin, next((r for p, r in AUDIO_PRICES if re.match(p, model or "")), pin))
    audio_in = max(0, min(audio_in, tokens_in))
    return ((tokens_in - audio_in) * pin + audio_in * pa + tokens_out * pout) / 1e6


def usage_of(provider: str, reply) -> Optional[tuple]:
    """(tokens in, tokens out, audio tokens in) from a provider's reply, or None when it doesn't say."""
    if not isinstance(reply, dict):
        return None
    if provider == "gemini":
        u = reply.get("usageMetadata")
        if not isinstance(u, dict):
            return None
        audio = sum(int(d.get("tokenCount") or 0) for d in u.get("promptTokensDetails") or []
                    if isinstance(d, dict) and str(d.get("modality", "")).upper() == "AUDIO")
        return (int(u.get("promptTokenCount") or 0), int(u.get("candidatesTokenCount") or 0) + int(u.get("thoughtsTokenCount") or 0), audio)
    u = reply.get("usage")
    if not isinstance(u, dict):
        return None
    if provider == "claude":
        tin = int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
        return (tin, int(u.get("output_tokens") or 0), 0)
    d = u.get("prompt_tokens_details") or {}
    return (int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0), int((d or {}).get("audio_tokens") or 0))


def _walk(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from _walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk(v)


def check_body(provider: str, body) -> None:
    """Refuse what would spend uncounted, stream, or isn't this provider's: tools, streaming, audio or image output,
    audio to a provider that doesn't hear it, files fetched by address."""
    if not isinstance(body, dict):
        raise Refused(400, "The request body must be a JSON object.")
    bad = sorted(k for k in body if k in FORBIDDEN)
    if bad:
        raise Refused(400, f"Not allowed through the hub: {', '.join(bad)}. Calls are plain requests (no tools, no audio output).")
    if body.get("stream") not in (None, False):
        raise Refused(400, "Streaming isn't allowed through the hub: send stream false (the hub counts each reply's tokens).")
    mods = body.get("modalities")
    if mods is not None and (not isinstance(mods, list) or any(str(m).lower() != "text" for m in mods)):
        raise Refused(400, "Only text comes back through the hub: modalities must be [\"text\"].")
    gen = body.get("generationConfig") or body.get("generation_config") or {}
    if isinstance(gen, dict):
        rm = gen.get("responseModalities") or gen.get("response_modalities")
        if rm is not None and (not isinstance(rm, list) or any(str(m).upper() != "TEXT" for m in rm)):
            raise Refused(400, "Only text comes back through the hub: responseModalities must be [\"TEXT\"].")
    for d in _walk(body):
        if "fileData" in d or "file_data" in d:
            raise Refused(400, "Send the audio itself (inlineData), not a file by address.")
        if not ENDPOINTS[provider]["audio"]:
            inline = d.get("inlineData") or d.get("inline_data")
            mime = str((inline.get("mimeType") or inline.get("mime_type") or "") if isinstance(inline, dict) else "")
            if str(d.get("type") or "") in ("input_audio", "audio") or "input_audio" in d or mime.startswith("audio/"):
                raise Refused(400, f"{label(provider)} doesn't take audio through the hub. Use gemini or openai for audio.")


def route(provider: str, path: str, body) -> str:
    """The model a request is for, once its endpoint and model are allowed. Raises Refused otherwise."""
    ep = ENDPOINTS.get(provider)
    if not ep:
        raise Refused(404, f"No provider {provider[:20]!r}. One of: {', '.join(ENDPOINTS)}.")
    m = next((re.fullmatch(p, path) for p in ep["paths"] if re.fullmatch(p, path)), None)
    if not m:
        raise Refused(404, f"Not an endpoint the hub forwards for {label(provider)}: {path[:120]!r}. "
                           f"Allowed: {', '.join('/' + p.split('(')[0] + ('{model}:generateContent' if provider == 'gemini' else '') for p in ep['paths'])}.")
    model = m.groupdict().get("model") if m.groupdict() else None
    if model is None:
        model = body.get("model") if isinstance(body, dict) else None
    if not isinstance(model, str) or not MODEL_RE.match(model) or not re.match(FAMILY[provider], model):
        raise Refused(400, f"Not a {PROVIDERS[provider]['company']} model: {str(model)[:80]!r}.")
    return model


def default_send(url: str, headers: dict, data: bytes, timeout: float) -> tuple:
    """POST to a provider: (status, body bytes). The one place the hub reaches a model's API for a run."""
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(RESPONSE_MAX + 1)
    except urllib.error.HTTPError as e:
        return e.code, e.read(RESPONSE_MAX + 1)


def proxy_base() -> Optional[str]:
    """The hub's own https address, where a run's machine reaches it: RELAY_MODEL_URL, RELAY_PUBLIC_URL, or the domain
    Railway gives it. Never one taken from a request."""
    for v in (os.environ.get("RELAY_MODEL_URL"), os.environ.get("RELAY_PUBLIC_URL")):
        if v and v.strip().startswith("https://"):
            return v.strip().rstrip("/")
    dom = (os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip().lower()
    return f"https://{dom}" if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", dom) else None


class ModelCalls:
    def __init__(self, hub, send: Optional[Callable] = None):
        """hub: store, now, vault, lab_changed."""
        self.hub = hub
        self.send = send or default_send
        self.base: Optional[str] = None             # set in tests; else proxy_base()
        self.inflight: dict = {}
        self.lock = threading.Lock()
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    def url(self) -> Optional[str]:
        return self.base or proxy_base()

    # ------------------------------------------------------------ before a run: may it, and with whose keys
    def ready(self, head: str, providers: list) -> None:
        """Raise Refused unless the run can call these providers: the hub has an address the machine can reach, and the
        head has each key saved."""
        if not self.url():
            raise Refused(503, "This hub has no public https address (RELAY_PUBLIC_URL), so a run's machine can't reach "
                               "it to call models.")
        missing = [p for p in providers if not self.hub.vault.ai_key(head, PROVIDERS[p]["key"])]
        if missing:
            raise Refused(403, f"Save your {', '.join(PROVIDERS[p]['company'] for p in missing)} key first (in BouncingMoon, "
                               "where you add an agent): this run calls it with your key.")

    # ------------------------------------------------------------ a run's token
    def grant(self, eid: str) -> dict:
        """Mint the run's token as it starts. Returns {env, host}: what goes into the machine, and the one domain it may
        reach. The hub keeps only the token's sha256."""
        hub = self.hub
        base = self.url()
        if not base:
            raise Refused(503, "This hub has no public https address, so the run can't call models.")
        with hub.store.tx() as c:
            x = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone()
            providers = json.loads(x["models"] or "[]")
            tok = "bmm_" + secrets.token_urlsafe(32)
            now = hub.now()
            c.execute("UPDATE model_tokens SET revoked=? WHERE experiment=? AND revoked IS NULL", (now, eid))
            c.execute("INSERT INTO model_tokens(hash,experiment,lab,owner,providers,cap,created,expires) VALUES (?,?,?,?,?,?,?,?)",
                      (hashlib.sha256(tok.encode()).hexdigest(), eid, lab["id"], x["approved_by"], json.dumps(providers),
                       float(x["model_cap"] or CAP_DEFAULT), now, now + x["minutes"] * 60 + GRACE))
        url = f"{base}{PROXY}/{eid}"
        return {"env": {"BM_MODEL_TOKEN": tok, "BM_MODEL_URL": url, "BM_MODEL_PROVIDERS": ",".join(providers),
                        "BM_MODEL_CAP": f"{float(x['model_cap'] or CAP_DEFAULT):.2f}"},
                "host": re.sub(r"^https://", "", base).split("/")[0].split(":")[0]}

    def revoke(self, eid: str) -> None:
        with self.hub.store.tx() as c:
            c.execute("UPDATE model_tokens SET revoked=? WHERE experiment=? AND revoked IS NULL", (self.hub.now(), eid))

    def _token(self, c, eid: str, tok: str):
        if not tok or not tok.startswith("bmm_"):
            raise Refused(401, "No run token. Code in a run sends BM_MODEL_TOKEN as its bearer token.")
        t = c.execute("SELECT * FROM model_tokens WHERE hash=?", (hashlib.sha256(tok.encode()).hexdigest(),)).fetchone()
        if not t:
            raise Refused(401, "Not a valid run token.")
        if t["experiment"] != eid:
            raise Refused(403, "This token belongs to another run.")
        x = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
        lab = c.execute("SELECT * FROM labs WHERE thread=?", (x["thread"],)).fetchone() if x else None
        if not x or not lab or lab["id"] != t["lab"]:
            raise Refused(403, "This token belongs to another lab.")
        if t["revoked"] or self.hub.now() > t["expires"] or x["status"] != "running" or x["stop_requested"]:
            raise Refused(401, "This run's token has expired: the run ended.")
        if lab["head"] != t["owner"]:
            raise Refused(403, f"{t['owner']} no longer heads this lab, so their keys aren't used for it.")
        return t, x, lab

    # ------------------------------------------------------------ one call
    def call(self, eid: str, provider: str, path: str, token: str, data: bytes) -> tuple:
        """Forward one call. Returns (status, body bytes). Raises Refused for a call the hub won't make."""
        hub, started = self.hub, time.monotonic()
        with hub.store.ro() as c:
            t, x, lab = self._token(c, eid, token)            # nothing is recorded for a call that can't name its run
        rec = {"experiment": eid, "lab": lab["id"], "provider": provider[:20], "path": path[:200], "model": None,
               "request_bytes": len(data), "request_sha256": hashlib.sha256(data).hexdigest()}
        key = None
        try:
            if provider not in json.loads(t["providers"]):
                raise Refused(403, f"This run wasn't approved to call {label(provider) if provider in PROVIDERS else provider[:20]}. "
                                   f"It may call: {', '.join(label(p) for p in json.loads(t['providers']))}.")
            if len(data) > REQUEST_MAX:
                raise Refused(413, f"The request is {len(data) / 2**20:.1f} MB; the hub forwards up to {REQUEST_MAX // 2**20} MB "
                                   "(send fewer or shorter clips per call).")
            try:
                body = json.loads(data)
            except ValueError:
                raise Refused(400, "The request body must be JSON.") from None
            rec["model"] = route(provider, path, body)
            check_body(provider, body)
            with hub.store.ro() as c:
                n = c.execute("SELECT COUNT(*) FROM model_calls WHERE experiment=? AND sent=1", (eid,)).fetchone()[0]
                spent, cap = run_spent(c, eid), t["cap"]
                total, budget = lab_spent(c, lab["id"]), lab["budget"]
                nights = getattr(hub, "nights", None)
                night_left = nights.budget_left(c, lab["id"]) if nights else None
            if n >= CALLS_MAX:
                raise Refused(429, f"This run made its {CALLS_MAX} model calls.")
            if spent >= cap:
                raise Refused(402, f"This run reached its model-call cap (${cap:.2f}). No more calls are made for it.")
            if total >= budget:
                raise Refused(402, f"The lab reached its spending limit (${budget:.2f}). Its head can raise it.")
            if night_left is not None and night_left <= 0:
                raise Refused(402, "Tonight's overnight run reached its AI budget.")
            key = hub.vault.ai_key(t["owner"], PROVIDERS[provider]["key"])
            if not key:
                raise Refused(403, f"{t['owner']} has no {PROVIDERS[provider]['company']} key saved any more.")
            with self.lock:
                if self.inflight.get(eid, 0) >= INFLIGHT_MAX:
                    raise Refused(429, f"At most {INFLIGHT_MAX} model calls at once from one run. Wait for one to come back.")
                self.inflight[eid] = self.inflight.get(eid, 0) + 1
            try:
                status, out = self._forward(provider, path, key, data)
            finally:
                with self.lock:
                    self.inflight[eid] = max(0, self.inflight.get(eid, 1) - 1)
        except Refused as e:
            self._log(rec, sent=0, status=e.status, error=scrub(e.why, key), ms=started)
            raise Refused(e.status, scrub(e.why, key)) from None
        out = scrub_bytes(out, key)
        try:
            reply = json.loads(out) if len(out) <= RESPONSE_MAX else None
        except ValueError:
            reply = None
        if len(out) > RESPONSE_MAX:
            status, out = 502, json.dumps({"error": {"message": f"The reply was over {RESPONSE_MAX // 2**20} MB, so the hub didn't pass it on."}}).encode()
        u = usage_of(provider, reply)
        if u is None:                  # a reply that doesn't say what it used: an answer counted on the high side, an error as free
            u = (len(data) // 4, len(out) // 4, 0) if 200 <= status < 300 else (0, 0, 0)
        cost = cost_of(rec["model"], u[0], u[1], u[2])
        err = None
        if not 200 <= status < 300:
            msg = (reply or {}).get("error") if isinstance(reply, dict) else None
            err = scrub(str((msg or {}).get("message") if isinstance(msg, dict) else msg or out[:300].decode("utf-8", "replace"))[:300], key)
        self._log(rec, sent=1, status=status, tokens=u, cost=cost, response=out, error=err, ms=started)
        return status, out

    def _forward(self, provider: str, path: str, key: str, data: bytes) -> tuple:
        ep = ENDPOINTS[provider]
        headers = {"Content-Type": "application/json", "User-Agent": "BouncingMoon-model-proxy"}
        if provider == "claude":
            headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        elif provider == "gemini":
            headers["x-goog-api-key"] = key                 # a header, never the address: addresses end up in logs
        else:
            headers["Authorization"] = f"Bearer {key}"
        try:
            return self.send(f"https://{ep['host']}/{path}", headers, data, TIMEOUT)
        except Exception as e:
            raise Refused(502, f"Couldn't reach {PROVIDERS[provider]['company']}: {type(e).__name__}: {scrub(str(e), key)[:200]}") from None

    def _log(self, rec: dict, sent: int, status: int, tokens=(0, 0, 0), cost: float = 0.0, response: bytes = b"",
             error: Optional[str] = None, ms: float = 0.0) -> None:
        with self.hub.store.tx() as c:
            c.execute("INSERT INTO model_calls(experiment,lab,provider,model,path,sent,status,request_bytes,response_bytes,"
                      "request_sha256,response_sha256,tokens_in,tokens_out,audio_tokens,cost,ms,error,created)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (rec["experiment"], rec["lab"], rec["provider"], rec["model"], rec["path"], sent, status,
                       rec["request_bytes"], len(response), rec["request_sha256"],
                       hashlib.sha256(response).hexdigest() if sent else None, tokens[0], tokens[1], tokens[2],
                       round(cost, 6), int((time.monotonic() - ms) * 1000) if ms else 0, error, self.hub.now()))
            lab = c.execute("SELECT thread FROM labs WHERE id=?", (rec["lab"],)).fetchone()
            if lab and sent:
                self.hub.lab_changed(c, lab["thread"])

    # ------------------------------------------------------------ reading the record
    def log_of(self, c, eid: str) -> list:
        return call_log(c, eid)


def call_log(c, eid: str) -> list:
    """A run's calls, oldest first: everything but the bodies (their sha256 only)."""
    if not has_table(c):
        return []
    return [{"n": i, "provider": r["provider"], "model": r["model"], "path": r["path"], "sent": bool(r["sent"]),
             "status": r["status"], "request_bytes": r["request_bytes"], "response_bytes": r["response_bytes"],
             "request_sha256": r["request_sha256"], "response_sha256": r["response_sha256"], "tokens_in": r["tokens_in"],
             "tokens_out": r["tokens_out"], "audio_tokens": r["audio_tokens"], "cost": r["cost"], "ms": r["ms"],
             "error": r["error"], "at": r["created"]}
            for i, r in enumerate(c.execute("SELECT * FROM model_calls WHERE experiment=? ORDER BY id", (eid,)), 1)]


def summary(c, eid: str) -> Optional[dict]:
    """What a run's cell says: how many calls went out, to which models, and what they cost."""
    if not has_table(c):
        return None
    rows = c.execute("SELECT model, sent, status, cost FROM model_calls WHERE experiment=?", (eid,)).fetchall()
    if not rows:
        return None
    sent = [r for r in rows if r["sent"]]
    counts: dict = {}
    for r in sent:
        counts[r["model"]] = counts.get(r["model"], 0) + 1
    models = [pretty(m) for m, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0] or ""))]
    cost = round(sum(r["cost"] for r in rows), 4)
    failed = sum(1 for r in sent if not 200 <= r["status"] < 300)
    refused = len(rows) - len(sent)
    words = (f"{len(sent)} model call{'s' if len(sent) != 1 else ''}" + (f" · {', '.join(models)}" if models else "")
             + f" · ${cost:.2f}" + (f" · {failed} failed" if failed else "") + (f" · {refused} refused" if refused else ""))
    return {"calls": len(sent), "failed": failed, "refused": refused, "models": models, "cost": cost, "words": words}


def scrub(text: Optional[str], key: Optional[str]) -> str:
    text = text or ""
    return text.replace(key, "[key]") if key else text


def scrub_bytes(data: bytes, key: Optional[str]) -> bytes:
    return data.replace(key.encode(), b"[key]") if key else data


def mount(app, mc: ModelCalls) -> None:

    @app.post(PROXY + "/{eid}/{provider}/{path:path}")
    async def proxy(eid: str, provider: str, path: str, request: Request):
        """A run's model call. Its bearer token is the run's own (BM_MODEL_TOKEN); never a person's or an agent's."""
        h = request.headers
        tok = (h.get("authorization") or "").removeprefix("Bearer ").strip() or (h.get("x-api-key") or "").strip() \
            or (h.get("x-goog-api-key") or "").strip()
        size = h.get("content-length")
        if size and size.isdigit() and int(size) > REQUEST_MAX + 1024:
            return JSONResponse({"error": {"message": f"The request is over {REQUEST_MAX // 2**20} MB."}}, status_code=413)
        data = await request.body()
        try:
            status, out = await run_in_threadpool(mc.call, eid, provider, path.strip("/"), tok, data[:REQUEST_MAX + 1])
        except Refused as e:
            return JSONResponse({"error": {"message": e.why, "by": "BouncingMoon"}}, status_code=e.status)
        return Response(content=out, status_code=status, media_type="application/json")


# ---------------------------------------------------------------- what a run's machine gets, as /work/bm.py
HELPER = r'''"""bm: call AI models from this BouncingMoon run, through the hub. Your keys stay in the hub: this machine holds only
a token for this run, which dies when the run ends. Every call is recorded on the run (sizes, tokens, cost, the sha256 of
what went and came back), and calls stop once the run reaches the cap its approver set.

    import bm
    clip = bm.audio("data/clip.wav")                  # a part holding the audio
    r = bm.model("gemini", "gemini-2.5-flash", [{"role": "user", "content": ["Which sounds, in order?", clip]}])
    print(r["text"])                                  # the answer; r["raw"] is the provider's whole reply, r["usage"] its tokens

Providers: gemini (generateContent, hears audio), openai (chat completions; audio with gpt-4o-audio-preview or
gpt-audio: wav or mp3), claude (messages: text), grok (chat completions: text). Requests up to 16 MB.
For the provider's own request shape, use bm.post(provider, path, body) with path v1/chat/completions,
v1/messages or v1beta/models/<model>:generateContent.
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request

PATHS = {"openai": "v1/chat/completions", "grok": "v1/chat/completions", "claude": "v1/messages",
         "gemini": "v1beta/models/{model}:generateContent"}
MIME = {"wav": "audio/wav", "mp3": "audio/mp3", "flac": "audio/flac", "ogg": "audio/ogg", "aac": "audio/aac",
        "aiff": "audio/aiff", "m4a": "audio/mp4"}


class ModelError(Exception):
    def __init__(self, status, message):
        super().__init__(f"{status}: {message}")
        self.status, self.message = status, message


def audio(path=None, data=None, format=None):
    """A message part holding audio: from a file (data/clip.wav) or bytes with their format (wav, mp3, flac, ogg)."""
    if path is not None:
        with open(path, "rb") as f:
            data = f.read()
        format = format or os.path.splitext(path)[1].lstrip(".").lower()
    if not data or not format:
        raise ValueError("audio(path) or audio(data=..., format='wav')")
    return {"type": "audio", "format": format.lower(), "data": base64.b64encode(data).decode()}


def _parts(content):
    return [{"type": "text", "text": content}] if isinstance(content, str) else [
        {"type": "text", "text": p} if isinstance(p, str) else p for p in content]


def body_for(provider, model, messages, system=None, max_tokens=None, temperature=None):
    """The provider's own request for these messages (each {role, content}: a string, or a list of strings and audio parts)."""
    if provider == "gemini":
        contents = []
        for m in messages:
            parts = []
            for p in _parts(m["content"]):
                if p["type"] == "text":
                    parts.append({"text": p["text"]})
                elif p["type"] == "audio":
                    parts.append({"inlineData": {"mimeType": MIME.get(p["format"], "audio/" + p["format"]), "data": p["data"]}})
                else:
                    parts.append(p)
            contents.append({"role": "model" if m["role"] == "assistant" else "user", "parts": parts})
        body = {"contents": contents}
        gen = {k: v for k, v in (("maxOutputTokens", max_tokens), ("temperature", temperature)) if v is not None}
        if gen:
            body["generationConfig"] = gen
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        return body
    if provider == "claude":
        msgs = []
        for m in messages:
            parts = []
            for p in _parts(m["content"]):
                if p["type"] == "audio":
                    raise ValueError("Claude doesn't take audio: use gemini or openai")
                parts.append(p)
            msgs.append({"role": m["role"], "content": parts})
        body = {"model": model, "max_tokens": max_tokens or 1024, "messages": msgs}
        if system:
            body["system"] = system
        if temperature is not None:
            body["temperature"] = temperature
        return body
    msgs = [{"role": "system", "content": system}] if system else []
    for m in messages:
        parts = []
        for p in _parts(m["content"]):
            if p["type"] == "audio":
                parts.append({"type": "input_audio", "input_audio": {"data": p["data"], "format": p["format"]}})
            else:
                parts.append(p)
        msgs.append({"role": m["role"], "content": parts})
    body = {"model": model, "messages": msgs}
    if max_tokens is not None:
        body["max_completion_tokens" if provider == "openai" else "max_tokens"] = max_tokens
    if temperature is not None:
        body["temperature"] = temperature
    return body


def text_of(provider, reply):
    try:
        if provider == "gemini":
            parts = reply["candidates"][0]["content"].get("parts") or []
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if provider == "claude":
            return "".join(b.get("text", "") for b in reply.get("content") or [] if b.get("type") == "text")
        return reply["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""


def post(provider, path, body, timeout=300, retries=2):
    """POST the provider's own request to an allowed path, through the hub. Returns the provider's reply (a dict)."""
    url, token = os.environ.get("BM_MODEL_URL"), os.environ.get("BM_MODEL_TOKEN")
    if not url or not token:
        raise ModelError(0, "This run wasn't approved to call models (no BM_MODEL_URL). Propose it with models.")
    data = json.dumps(body).encode()
    for attempt in range(retries + 1):
        req = urllib.request.Request(f"{url}/{provider}/{path}", data=data, method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                msg = (json.loads(raw).get("error") or {}).get("message") or raw[:300].decode("utf-8", "replace")
            except Exception:
                msg = raw[:300].decode("utf-8", "replace")
            again = e.code >= 500 or (e.code == 429 and "made its" not in msg)
            if again and attempt < retries:
                time.sleep(2 ** attempt * 2)
                continue
            raise ModelError(e.code, msg) from None


def model(provider, model, messages, system=None, max_tokens=None, temperature=None, timeout=300, retries=2):
    """Call one model. Returns {"text", "raw", "usage"}. Raises ModelError (with .status) when the hub or the provider
    says no: 402 once the run's cap or the lab's limit is reached."""
    body = body_for(provider, model, messages, system, max_tokens, temperature)
    reply = post(provider, PATHS[provider].format(model=model), body, timeout, retries)
    return {"text": text_of(provider, reply), "raw": reply,
            "usage": reply.get("usageMetadata") if provider == "gemini" else reply.get("usage")}
'''
