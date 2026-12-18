"""Model calls from a run: an approved experiment's code calls Claude, GPT, Gemini, Grok or a model on OpenRouter with
the lab head's saved key, through the hub. The key never enters the machine.

How it holds together:

- Asking. A run names the providers it calls (`models` on the experiment) and a cap in dollars (`model_cap`, at least
  $0.01; left out, $2). Only a run in the lab's cloud machine can. The person who approves it (the lab's head: it runs
  on their cloud account and their keys) sees "This run calls Gemini with your keys, up to $2.00" and approves it.
  Agents can't approve anything, and an overnight run's lease never covers it: it waits for the head.
- The token. When the run starts, the hub mints a token for that run alone and passes it in as BM_MODEL_TOKEN, with
  BM_MODEL_URL, the hub's proxy for that run. The hub keeps only its sha256. It dies the moment the run's process
  exits (before its output and files are collected), when the run is stopped, and in any case at the run's time limit
  plus two minutes. Its value is blanked from the run's log and from the files it leaves.
- The machine. With models and no other internet asked for, the machine reaches the hub's own domain and nothing else
  (Modal's outbound_domain_allowlist). A run that also asked for the internet (a public dataset) has it, approved as
  such; the keys still never enter the machine.
- The door. A request is checked before its body is read: a Content-Length (no more than REQUEST_MAX), a live token
  for this run, the token's rate (RATE a second), and the run's open calls (INFLIGHT_MAX). Then the body is read up to
  its declared size and no further. A request that fails there costs the hub a hash and one read.
- The proxy. POST {BM_MODEL_URL}/{provider}/{path}. Only each provider's one model endpoint, by host and path:
  OpenAI chat completions, Gemini generateContent, Anthropic messages, xAI chat completions, OpenRouter chat
  completions. Only models of that provider's family; on OpenRouter, only a model its own list prices (openrouter.py),
  and audio or images only to one whose input modalities list them. Each body is checked against an allowlist: the
  fields a plain model call needs, and content parts that carry their own bytes (text; images as base64 or data: URLs;
  audio inline, to Gemini and OpenAI). Nothing the provider would fetch by address, no file ids, no tools, no
  streaming, no audio or image output: every cost comes back as tokens the hub can count. The hub talks to the
  provider itself and never follows a redirect. On OpenRouter, no web plugins, transforms, fallback model lists or
  routes, and only a safe part of provider routing; the hub adds provider.max_price at the listed price, so no call is
  routed to a dearer provider than it reserved for.
- Money. Before a call goes out, the hub reserves its worst case: its input estimated from its size (text, images,
  audio by length) and its output at its max tokens (OUT_DEFAULT when the body names none, at most OUT_MAX). The
  reservation, the run's call count and its open calls are checked and written in one transaction, against the run's
  cap, the lab's spending limit and tonight's budget, so concurrent calls and runs can't spend the same dollars. When
  the reply comes back the call is settled to what the provider reports. A call the provider may have taken but whose
  reply was lost (or unreadable) is kept at its reserved cost and marked uncertain. An OpenRouter call is priced from
  OpenRouter's list (per million tokens, audio, per image and per request), and settled at the higher of that and the
  cost OpenRouter reports; a model it lists no price for is refused.
- The record. Every call the proxy takes from a valid token is logged on its run: provider, model, request and response
  sizes, tokens, cost, state, status, time, and the sha256 of the request and response bodies (never the bodies: no
  audio is kept). Refused calls are logged up to REFUSALS_MAX; past that the run's token is refused at the door and the
  rest are only counted. The run's cell shows "12 model calls · Gemini 3 Flash · $0.41"; its receipt carries the totals,
  the first LOG_SHOWN calls and the sha256 of the whole log (GET /experiments/{id}/model-calls pages through it).

The helper the machine gets is HELPER below, written to /work/bm.py: `import bm; bm.model("gemini", ...)`.
Provider HTTP sits behind `send`, so tests run with no network.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import logging
import math
import os
import re
import secrets
import socket
import ssl
import threading
import time
from decimal import ROUND_HALF_UP, Decimal
from typing import Callable, Optional

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import openrouter as OR
from .hosted import PROVIDERS, prompt_cost, rates_of

PROXY = "/v1/model-proxy"           # + /{experiment}/{provider}/{path}
REQUEST_MAX = 16 * 2**20            # bytes of one request body: about 12 MB of audio, base64'd
RESPONSE_MAX = 4 * 2**20
CAP_DEFAULT, CAP_MIN, CAP_MAX = 2.0, 0.01, 100.0    # dollars a run may spend on model calls
INFLIGHT_MAX = 12                   # calls one run has open at once (4 starved audio runs: ~25 calls a minute)
CALLS_MAX = 5000                    # calls in one run
REFUSALS_MAX = 200                  # refused calls one run may make before the hub stops listening to its token
RATE, BURST = 10.0, 40              # requests a second one token may send, and how many at once
OUT_DEFAULT, OUT_MAX = 4096, 32768  # output tokens a call may ask for: when it names none, and at most
CONTEXT_MAX = 2_097_152             # input tokens a call is reserved for, at most (no model reads more)
IMAGE_TOKENS = 3000                 # input tokens an image is reserved for (every provider bills less)
AUDIO_TOKENS_PER_SECOND = 32        # input tokens a second of audio is reserved for (Gemini's rate, the highest)
LOG_SHOWN = 200                     # calls a run's detail and its receipt list; the rest by page, all by sha256
PAGE = 500                          # calls one page of GET /experiments/{id}/model-calls
SETTLE_WAIT = 10.0                  # seconds a finished run waits for its open calls to come back
GRACE = 120                         # seconds a token outlives the run's time limit, at most
TIMEOUT = 300                       # seconds the hub waits for a provider

# Each provider's one model endpoint: its host, the paths allowed on it, and whether it hears audio.
ENDPOINTS = {
    "openai": {"host": "api.openai.com", "paths": (r"v1/chat/completions",), "audio": True},
    "gemini": {"host": "generativelanguage.googleapis.com",
               "paths": (r"v1(?:beta)?/models/(?P<model>[A-Za-z0-9][A-Za-z0-9.\-]{0,80}):generateContent",), "audio": True},
    "claude": {"host": "api.anthropic.com", "paths": (r"v1/messages",), "audio": False},
    "grok": {"host": "api.x.ai", "paths": (r"v1/chat/completions",), "audio": False},
    # audio and images: by the model's own input modalities in OpenRouter's list
    "openrouter": {"host": OR.HOST, "paths": (re.escape(OR.CHAT_PATH),), "audio": True},
}
FAMILY = {"openai": r"^(gpt-|o\d)", "gemini": r"^gemini-", "claude": r"^claude-", "grok": r"^grok-", "openrouter": OR.ID_RE.pattern}
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-_]{0,80}$")
# Audio input for a model whose price lists no audio rate: the highest its family lists.
AUDIO_FALLBACK = [(r"^(gpt-|o\d)", 40.0), (r"^gemini-", 4.0)]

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
  error TEXT, created REAL NOT NULL, state TEXT NOT NULL DEFAULT 'done', reserved REAL NOT NULL DEFAULT 0,
  out_max INTEGER);
CREATE INDEX IF NOT EXISTS model_calls_by_run ON model_calls(experiment, id);
CREATE INDEX IF NOT EXISTS model_calls_by_lab ON model_calls(lab);
CREATE TABLE IF NOT EXISTS model_runs(
  experiment TEXT PRIMARY KEY, refused INTEGER NOT NULL DEFAULT 0, dropped INTEGER NOT NULL DEFAULT 0);
"""
# A call's state: pending (reserved, out to the provider), done (settled to the reply's tokens), failed (the provider
# said no: free), unsent (it never left the hub: free), uncertain (the provider may have taken it and the reply was
# lost or unreadable: kept at its reserved cost), refused (the hub didn't send it).


class Refused(Exception):
    """A call the proxy won't make: its HTTP status and why, in words the run's code can print. `retry`: nothing reached
    the provider and the same request may go through in a moment."""
    def __init__(self, status: int, why: str, retry: bool = False):
        super().__init__(why)
        self.status, self.why, self.retry = status, why, retry


class NotSent(Exception):
    """The request never reached the provider (no connection, or it broke while being written)."""


def has_table(c, name: str = "model_calls") -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def lab_spent(c, lab_id: str) -> float:
    """Everything a lab has spent on AI: its agents' tasks and its runs' model calls (open calls at their reservation).
    The lab's limit is against this."""
    tasks = c.execute("SELECT COALESCE(SUM(cost), 0) FROM lab_tasks WHERE lab=?", (lab_id,)).fetchone()[0]
    calls = c.execute("SELECT COALESCE(SUM(cost), 0) FROM model_calls WHERE lab=?", (lab_id,)).fetchone()[0] if has_table(c) else 0
    return tasks + calls


def hold(c, nights, lab, experiment: str, provider: str, model: str, path: str, size: int, digest: str, worst: float,
         out_max: int, now: float) -> int:
    """Inside the caller's transaction: the lab's limit and tonight's budget each hold this call's worst case on top of
    everything already spent or reserved (Refused if not); then the call is written down, pending, at that worst case.
    A pending call is settled by _settle, or kept at its reservation when the hub restarts before it comes back.
    Runs' calls (ModelCalls._reserve) and quick answers (quick.py) reserve the same way."""
    total, budget = lab_spent(c, lab["id"]), lab["budget"]
    if total + worst > budget + 1e-9:
        raise Refused(402, f"This call could cost up to ${worst:.4f}, past the lab's spending limit (${budget:.2f}, "
                           f"${max(0.0, budget - total):.4f} left). Its head can raise it.")
    night_left = nights.budget_left(c, lab["id"]) if nights else None
    if night_left is not None and worst > night_left + 1e-9:
        raise Refused(402, f"This call could cost up to ${worst:.4f}, past what tonight's overnight run has left for AI.")
    cur = c.execute("INSERT INTO model_calls(experiment,lab,provider,model,path,sent,status,request_bytes,request_sha256,"
                    "cost,reserved,out_max,created,state) VALUES (?,?,?,?,?,1,0,?,?,?,?,?,?,'pending')",
                    (experiment, lab["id"], provider[:20], model, path[:200], size, digest, round(worst, 6), round(worst, 6),
                     out_max, now))
    return cur.lastrowid


def run_spent(c, eid: str) -> float:
    return c.execute("SELECT COALESCE(SUM(cost), 0) FROM model_calls WHERE experiment=?", (eid,)).fetchone()[0] if has_table(c) else 0.0


def cap_cents(cap) -> Optional[int]:
    """A cap in whole cents, rounded half up (None stays None: the default)."""
    if cap is None:
        return None
    return int((Decimal(str(cap)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def cap_of(stored) -> float:
    """The dollars a stored cap allows: the default only when none was set (zero is never stored)."""
    return CAP_DEFAULT if stored is None else float(stored)


def label(provider: str) -> str:
    return PROVIDERS[provider]["label"] if provider in PROVIDERS else provider


def pretty(model: str) -> str:
    """A model's id as people say it: gemini-3-flash-preview is Gemini 3 Flash Preview; an OpenRouter id, by
    OpenRouter's own name for it."""
    if "/" in (model or ""):
        m = OR.CATALOG.cached().get(model)
        return m["short"] if m else model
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


def cost_of(model: str, tokens_in: int, tokens_out: int, audio_in: int = 0, rates: Optional[dict] = None, images: int = 0,
            cached: tuple = (0, 0, 0)) -> float:
    """Dollars for a call: its text and image input, its audio input at the model's audio rate, and its output; the
    whole call at the long-prompt rate when its prompt is past the model's threshold. `rates`: the model's prices when
    they come from elsewhere (OpenRouter's list), with its price per image and per request. `cached`: (read, written,
    written for an hour) of the prompt's tokens, at prompt caching's own prices (hosted.prompt_cost)."""
    r = rates or rates_of(model)
    pin, pout = r["in_out"]
    listed = r
    if r["long"] and tokens_in > r["long"][0]:
        pin, pout = r["long"][1]
        listed = r.get("long_cache") or {}           # cache prices past the threshold; none listed: the long rate's share
    if r["audio"] is not None:
        audio_rate = r["audio"]
    else:
        audio_rate = pin if rates else next((x for p, x in AUDIO_FALLBACK if re.match(p, model or "")), pin)
    pa = max(pin, audio_rate)
    audio_in = max(0, min(audio_in, tokens_in))
    text = prompt_cost(model, pin, tokens_in - audio_in, *cached, listed=listed) if any(cached) else (tokens_in - audio_in) * pin / 1e6
    return text + (audio_in * pa + tokens_out * pout) / 1e6 + max(0, images) * r.get("image", 0.0) + r.get("request", 0.0)


def reported_cost(reply) -> Optional[float]:
    """What OpenRouter said a call cost (usage.cost, in its credits: dollars), when it says."""
    u = reply.get("usage") if isinstance(reply, dict) else None
    v = u.get("cost") if isinstance(u, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0 else None


def cached_of(provider: str, reply) -> tuple:
    """(prompt tokens read from the cache, written to it, written to it for an hour) from a provider's reply: Claude's
    usage, and the chat completions usage OpenAI and OpenRouter send. (0, 0, 0) when it doesn't say."""
    u = reply.get("usage") if isinstance(reply, dict) else None
    if not isinstance(u, dict) or provider == "gemini":
        return (0, 0, 0)
    n = lambda v: v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
    if provider == "claude":
        made = u.get("cache_creation")
        return (n(u.get("cache_read_input_tokens")), n(u.get("cache_creation_input_tokens")),
                n(made.get("ephemeral_1h_input_tokens")) if isinstance(made, dict) else 0)
    d = u.get("prompt_tokens_details")
    return (n(d.get("cached_tokens")), n(d.get("cache_write_tokens")), 0) if isinstance(d, dict) else (0, 0, 0)


def usage_of(provider: str, reply) -> Optional[tuple]:
    """(tokens in, tokens out, audio tokens in) from a provider's reply, or None when it doesn't say."""
    if not isinstance(reply, dict):
        return None
    try:
        if provider == "gemini":
            u = reply.get("usageMetadata")
            if not isinstance(u, dict):
                return None
            audio = sum(int(d.get("tokenCount") or 0) for d in u.get("promptTokensDetails") or []
                        if isinstance(d, dict) and str(d.get("modality", "")).upper() == "AUDIO")
            return (int(u.get("promptTokenCount") or 0),
                    int(u.get("candidatesTokenCount") or 0) + int(u.get("thoughtsTokenCount") or 0), audio)
        u = reply.get("usage")
        if not isinstance(u, dict):
            return None
        if provider == "claude":
            tin = int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
            return (tin, int(u.get("output_tokens") or 0), 0)
        d = u.get("prompt_tokens_details") or {}
        return (int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0), int((d or {}).get("audio_tokens") or 0))
    except (TypeError, ValueError, AttributeError):
        return None


# ---------------------------------------------------------------- what a body may hold: allowlists, per provider
B64 = re.compile(r"[A-Za-z0-9+/]*={0,2}")
FORMAT = re.compile(r"[a-z0-9]{2,10}")
IMAGE_MIME = re.compile(r"image/(png|jpeg|jpg|gif|webp|heic|heif)")
AUDIO_MIME = re.compile(r"audio/[a-z0-9.+\-]{2,30}")
CHAT_TOP = {"model", "messages", "max_completion_tokens", "max_tokens", "temperature", "top_p", "n", "stop",
            "presence_penalty", "frequency_penalty", "seed", "response_format", "logprobs", "top_logprobs", "logit_bias",
            "reasoning_effort", "verbosity", "stream", "modalities", "user", "store"}
CLAUDE_TOP = {"model", "messages", "max_tokens", "system", "temperature", "top_p", "top_k", "stop_sequences", "metadata",
              "stream", "thinking"}
# OpenRouter: OpenAI's fields, its own sampling ones, `reasoning`, and `provider` routing within PROVIDER_OK. Never
# tools, plugins (web search, files), transforms, models (fallbacks to other models), route, prediction or streaming.
ROUTER_TOP = (CHAT_TOP - {"store", "verbosity", "reasoning_effort"}) | {"provider", "reasoning", "top_k", "repetition_penalty",
                                                                       "min_p", "top_a"}
PROVIDER_OK = {"order", "only", "ignore", "allow_fallbacks", "require_parameters", "data_collection", "zdr", "quantizations", "sort"}
GEMINI_TOP = {"contents", "systemInstruction", "generationConfig", "safetySettings"}
GEMINI_GEN = {"maxOutputTokens", "temperature", "topP", "topK", "candidateCount", "stopSequences", "responseMimeType",
              "responseSchema", "responseJsonSchema", "presencePenalty", "frequencyPenalty", "seed", "responseModalities",
              "thinkingConfig", "responseLogprobs", "logprobs", "mediaResolution"}


class Media:
    """What a body carries besides text, for its worst-case cost: base64 characters, images, seconds of audio."""
    def __init__(self):
        self.chars, self.images, self.seconds = 0, 0, 0.0

    def b64(self, data, where: str) -> int:
        if not isinstance(data, str) or not data or not B64.fullmatch(data):
            raise Refused(400, f"{where} must be the bytes themselves, base64-encoded.")
        self.chars += len(data)
        return len(data) * 3 // 4

    def image(self, data, where: str) -> None:
        self.b64(data, where)
        self.images += 1

    def audio(self, data, fmt: str, where: str) -> None:
        n = self.b64(data, where)
        f = fmt.lower().split("/")[-1]
        floor = (8000 if f in ("wav", "x-wav", "wave", "aiff", "x-aiff", "pcm", "pcm16", "l16")      # bytes a second, at least
                 else 4000 if f in ("flac", "x-flac") else 1000)
        self.seconds += n / floor


def _no(why: str):
    raise Refused(400, why)


def _only(d, allowed: set, where: str) -> dict:
    if not isinstance(d, dict):
        _no(f"{where} must be a JSON object.")
    bad = sorted(str(k) for k in d if k not in allowed)
    if bad:
        _no(f"Not allowed through the hub in {where}: {', '.join(bad)[:200]}. Calls are plain model requests: no tools, "
            "no files or addresses for the provider to fetch, no streaming.")
    return d


def _count(v, where: str, hi: int) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= hi:
        _no(f"{where} must be a whole number from 1 to {hi}.")
    return v


def _one(v, where: str) -> None:
    if v is not None and v != 1:
        _no(f"{where} must be 1 through the hub (one answer per call).")


def _text(v, where: str) -> None:
    if not isinstance(v, str):
        _no(f"{where} must be text.")


def _routing(body: dict) -> int:
    """OpenRouter's own fields: provider routing (a safe part: which providers, never a price above the list's) and
    reasoning. Returns the reasoning tokens it asks for on top of its answer."""
    pr = body.get("provider")
    if pr is not None:
        _only(pr, PROVIDER_OK, "provider")
        for k in ("order", "only", "ignore", "quantizations"):
            v = pr.get(k)
            if v is not None and (not isinstance(v, list) or len(v) > 20 or any(not isinstance(x, str) or not re.fullmatch(r"[A-Za-z0-9._/\-]{1,60}", x) for x in v)):
                _no(f"provider.{k} must be a list of provider names.")
        for k in ("allow_fallbacks", "require_parameters", "zdr"):
            if pr.get(k) is not None and not isinstance(pr.get(k), bool):
                _no(f"provider.{k} must be true or false.")
        if pr.get("data_collection") not in (None, "allow", "deny"):
            _no("provider.data_collection: allow or deny.")
        if pr.get("sort") not in (None, "price", "throughput", "latency"):
            _no("provider.sort: price, throughput or latency.")
    rs = body.get("reasoning")
    if rs is None:
        return 0
    _only(rs, {"effort", "max_tokens", "exclude", "enabled"}, "reasoning")
    if rs.get("effort") is not None and rs.get("effort") not in ("none", "minimal", "low", "medium", "high", "xhigh"):
        _no("reasoning.effort: none, minimal, low, medium, high or xhigh.")
    for k in ("exclude", "enabled"):
        if rs.get(k) is not None and not isinstance(rs.get(k), bool):
            _no(f"reasoning.{k} must be true or false.")
    return _count(rs["max_tokens"], "reasoning.max_tokens", OUT_MAX) if rs.get("max_tokens") is not None else 0


def _chat(provider: str, body: dict, media: Media, om: Optional[dict] = None) -> int:
    """OpenAI, xAI and OpenRouter chat completions. Returns the output tokens it may use; sets the default when it
    names none. `om`: the OpenRouter model, whose inputs say whether it takes audio and images."""
    router = provider == "openrouter"
    _only(body, ROUTER_TOP if router else CHAT_TOP, "the request")
    thinking = _routing(body) if router else 0
    hears = ("audio" in om["inputs"]) if router else ENDPOINTS[provider]["audio"]
    sees = ("image" in om["inputs"]) if router else True
    if body.get("stream") not in (None, False):
        _no("Streaming isn't allowed through the hub: send stream false (the hub counts each reply's tokens).")
    mods = body.get("modalities")
    if mods is not None and (not isinstance(mods, list) or any(str(m).lower() != "text" for m in mods)):
        _no("Only text comes back through the hub: modalities must be [\"text\"].")
    _one(body.get("n"), "n")
    if body.get("store") not in (None, False, True):
        _no("store must be true or false.")
    rf = body.get("response_format")
    if rf is not None and (not isinstance(rf, dict) or rf.get("type") not in ("text", "json_object", "json_schema")):
        _no("response_format: text, json_object or json_schema.")
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        _no("messages must be a non-empty list.")
    for i, m in enumerate(msgs):
        _only(m, {"role", "content", "name"}, f"messages[{i}]")
        if m.get("role") not in ("system", "developer", "user", "assistant"):
            _no(f"messages[{i}].role: system, developer, user or assistant (no tool messages through the hub).")
        content = m.get("content")
        if isinstance(content, str):
            continue
        if not isinstance(content, list):
            _no(f"messages[{i}].content must be text or a list of parts.")
        for j, part in enumerate(content):
            where = f"messages[{i}].content[{j}]"
            kind = part.get("type") if isinstance(part, dict) else None
            if kind == "text":
                _only(part, {"type", "text"}, where)
                _text(part.get("text"), where + ".text")
            elif kind == "refusal" and m.get("role") == "assistant":
                _only(part, {"type", "refusal"}, where)
            elif kind == "image_url" and not sees:
                _no(f"{om['id']} doesn't take images (OpenRouter lists its inputs as {', '.join(om['inputs'])}).")
            elif kind == "image_url":
                _only(part, {"type", "image_url"}, where)
                img = _only(part.get("image_url"), {"url", "detail"}, where + ".image_url")
                url = img.get("url")
                head, _, data = url.partition(",") if isinstance(url, str) else ("", "", "")
                if not (head.startswith("data:") and head.endswith(";base64") and IMAGE_MIME.fullmatch(head[5:-7].lower())):
                    _no(f"{where}: an image goes as a data: URL (data:image/png;base64,...), never an address the "
                        "provider would fetch.")
                media.image(data, where + ".image_url.url")
            elif kind == "input_audio" and hears:
                _only(part, {"type", "input_audio"}, where)
                a = _only(part.get("input_audio"), {"data", "format"}, where + ".input_audio")
                fmt = a.get("format")
                if not isinstance(fmt, str) or not FORMAT.fullmatch(fmt):
                    _no(f"{where}.input_audio.format: wav or mp3.")
                media.audio(a.get("data"), fmt, where + ".input_audio.data")
            elif kind in ("input_audio", "audio") and router:
                _no(f"{om['id']} doesn't take audio (OpenRouter lists its inputs as {', '.join(om['inputs'])}). Pick one whose "
                    "inputs list audio: bm.models(\"openrouter\").")
            elif kind in ("input_audio", "audio"):
                _no(f"{label(provider)} doesn't take audio through the hub. Use gemini or openai for audio.")
            else:
                _no(f"{where}: part type {str(kind)[:30]!r} isn't allowed through the hub (text, image_url as a data: URL"
                    + (", input_audio" if hears else "") + ").")
    outs = [_count(body[k], k, OUT_MAX) for k in ("max_completion_tokens", "max_tokens") if body.get(k) is not None]
    if not outs:
        body["max_completion_tokens" if provider == "openai" else "max_tokens"] = OUT_DEFAULT
        return OUT_DEFAULT + thinking
    return max(outs) + thinking


def _claude(body: dict, media: Media) -> int:
    _only(body, CLAUDE_TOP, "the request")
    if body.get("stream") not in (None, False):
        _no("Streaming isn't allowed through the hub: send stream false (the hub counts each reply's tokens).")
    if body.get("metadata") is not None:
        _only(body["metadata"], {"user_id"}, "metadata")
    th = body.get("thinking")
    if th is not None:
        _only(th, {"type", "budget_tokens"}, "thinking")
        if th.get("type") not in ("enabled", "disabled", "adaptive"):
            _no("thinking.type: enabled, disabled or adaptive.")
    system = body.get("system")
    if isinstance(system, list):
        for j, b in enumerate(system):
            _only(b, {"type", "text"}, f"system[{j}]")
            if b.get("type") != "text":
                _no(f"system[{j}] must be a text block.")
    elif system is not None:
        _text(system, "system")
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        _no("messages must be a non-empty list.")
    for i, m in enumerate(msgs):
        _only(m, {"role", "content"}, f"messages[{i}]")
        if m.get("role") not in ("user", "assistant"):
            _no(f"messages[{i}].role: user or assistant.")
        content = m.get("content")
        if isinstance(content, str):
            continue
        if not isinstance(content, list):
            _no(f"messages[{i}].content must be text or a list of blocks.")
        for j, b in enumerate(content):
            where = f"messages[{i}].content[{j}]"
            kind = b.get("type") if isinstance(b, dict) else None
            if kind == "text":
                _only(b, {"type", "text"}, where)
                _text(b.get("text"), where + ".text")
            elif kind == "image":
                _only(b, {"type", "source"}, where)
                src = _only(b.get("source"), {"type", "media_type", "data"}, where + ".source")
                if src.get("type") != "base64" or not IMAGE_MIME.fullmatch(str(src.get("media_type") or "").lower()):
                    _no(f"{where}: an image goes as base64 (source.type \"base64\"), never a URL or a file id.")
                media.image(src.get("data"), where + ".source.data")
            elif kind == "thinking" and m.get("role") == "assistant":
                _only(b, {"type", "thinking", "signature"}, where)
            elif kind == "redacted_thinking" and m.get("role") == "assistant":
                _only(b, {"type", "data"}, where)
            elif kind in ("audio", "input_audio"):
                _no("Claude doesn't take audio through the hub. Use gemini or openai for audio.")
            else:
                _no(f"{where}: block type {str(kind)[:30]!r} isn't allowed through the hub (text, or an image as base64).")
    if body.get("max_tokens") is None:
        body["max_tokens"] = OUT_DEFAULT
        return OUT_DEFAULT
    return _count(body["max_tokens"], "max_tokens", OUT_MAX)


def _gemini(body: dict, media: Media) -> int:
    snake = sorted(k for k in body if "_" in str(k))
    if snake:
        _no(f"Write Gemini's fields in camelCase through the hub (generationConfig, not generation_config): {', '.join(snake)[:120]}.")
    _only(body, GEMINI_TOP, "the request")
    for j, s in enumerate(body.get("safetySettings") or []):
        _only(s, {"category", "threshold"}, f"safetySettings[{j}]")
    si = body.get("systemInstruction")
    if si is not None:
        _only(si, {"parts", "role"}, "systemInstruction")
        for j, p in enumerate(si.get("parts") or []):
            _only(p, {"text"}, f"systemInstruction.parts[{j}]")
            _text(p.get("text"), f"systemInstruction.parts[{j}].text")
    gen = body.get("generationConfig")
    if gen is None:
        gen = body["generationConfig"] = {}
    _only(gen, GEMINI_GEN, "generationConfig")
    _one(gen.get("candidateCount"), "generationConfig.candidateCount")
    rm = gen.get("responseModalities")
    if rm is not None and (not isinstance(rm, list) or any(str(m).upper() != "TEXT" for m in rm)):
        _no("Only text comes back through the hub: responseModalities must be [\"TEXT\"].")
    tc = gen.get("thinkingConfig")
    budget = OUT_MAX                                  # thinking the model may do on top of its answer, at most
    if tc is not None:
        _only(tc, {"thinkingBudget", "includeThoughts", "thinkingLevel"}, "generationConfig.thinkingConfig")
        b = tc.get("thinkingBudget")
        if isinstance(b, int) and not isinstance(b, bool) and 0 <= b <= OUT_MAX and "thinkingLevel" not in tc:
            budget = b
    contents = body.get("contents")
    if not isinstance(contents, list) or not contents:
        _no("contents must be a non-empty list.")
    for i, m in enumerate(contents):
        _only(m, {"role", "parts"}, f"contents[{i}]")
        if m.get("role") not in (None, "user", "model"):
            _no(f"contents[{i}].role: user or model.")
        parts = m.get("parts")
        if not isinstance(parts, list) or not parts:
            _no(f"contents[{i}].parts must be a non-empty list.")
        for j, p in enumerate(parts):
            where = f"contents[{i}].parts[{j}]"
            _only(p, {"text", "inlineData", "thought", "thoughtSignature"}, where)
            if ("text" in p) == ("inlineData" in p):
                _no(f"{where}: one of text or inlineData (the bytes themselves, never a file by address).")
            if "text" in p:
                _text(p["text"], where + ".text")
                continue
            inline = _only(p["inlineData"], {"mimeType", "data"}, where + ".inlineData")
            mime = str(inline.get("mimeType") or "").lower()
            if AUDIO_MIME.fullmatch(mime):
                media.audio(inline.get("data"), mime, where + ".inlineData.data")
            elif IMAGE_MIME.fullmatch(mime):
                media.image(inline.get("data"), where + ".inlineData.data")
            else:
                _no(f"{where}.inlineData.mimeType: audio/... or image/... through the hub (not {mime[:40]!r}).")
    if gen.get("maxOutputTokens") is None:
        gen["maxOutputTokens"] = OUT_DEFAULT
    return _count(gen["maxOutputTokens"], "generationConfig.maxOutputTokens", OUT_MAX) + budget


def check_body(provider: str, body, m: Optional[dict] = None) -> dict:
    """Refuse anything a body holds beyond a plain model call: tools, streaming, audio or image output, files or
    addresses the provider would fetch, audio to a provider that doesn't hear it, unknown fields. Returns what the
    call's worst case is made of: {out (max output tokens), chars, images, seconds}. Fills in a max output when the
    body names none (`changed`). `m`: an OpenRouter model from its list (else the cached list is read); its call gets
    provider.max_price at the listed price."""
    if not isinstance(body, dict):
        raise Refused(400, "The request body must be a JSON object.")
    before = json.dumps(body, sort_keys=True)
    media = Media()
    if provider == "openrouter":
        m = m or OR.CATALOG.cached().get(body.get("model"))
        if not m or not m["rates"]:
            raise Refused(400, f"OpenRouter lists no price the hub can count for {str(body.get('model'))[:80]!r}, so it won't call it.")
        out = _chat(provider, body, media, m)
        body["provider"] = {**(body.get("provider") or {}), "max_price": OR.max_price(m["rates"])}
    elif provider in ("openai", "grok"):
        out = _chat(provider, body, media)
    elif provider == "claude":
        out = _claude(body, media)
    else:
        out = _gemini(body, media)
    return {"out": out, "chars": media.chars, "images": media.images, "seconds": media.seconds,
            "changed": json.dumps(body, sort_keys=True) != before}


def worst_case(model: str, size: int, info: dict, rates: Optional[dict] = None) -> tuple:
    """(dollars, input tokens, audio tokens, output tokens) a call could cost at most: text at one token for every two
    bytes, each image at IMAGE_TOKENS, audio at AUDIO_TOKENS_PER_SECOND of its length (at the lowest bitrate its format
    allows), and the output at its max."""
    audio = math.ceil(info["seconds"] * AUDIO_TOKENS_PER_SECOND)
    tin = min(CONTEXT_MAX, max(0, size - info["chars"]) // 2 + 1 + info["images"] * IMAGE_TOKENS + audio)
    audio = min(audio, tin)
    plain = cost_of(model, tin, info["out"], audio, rates, info["images"])
    text = tin - audio               # the call may write its whole prompt to the cache, for an hour, at the higher price
    written = cost_of(model, tin, info["out"], audio, rates, info["images"], cached=(0, text, text)) if text else plain
    return max(plain, written), tin, audio, info["out"]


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
    if provider == "openrouter":
        if not isinstance(model, str) or not OR.ID_RE.match(model):
            raise Refused(400, f"Not an OpenRouter model id (maker/model): {str(model)[:80]!r}.")
        if model.rpartition(":")[2] in OR.VARIANTS_REFUSED and ":" in model:
            raise Refused(400, f"{model[:80]}: the :online, :nitro and :floor variants search the web or route on their own: "
                               "call the model itself.")
        return model
    if not isinstance(model, str) or not MODEL_RE.match(model) or not re.match(FAMILY[provider], model):
        raise Refused(400, f"Not a {PROVIDERS[provider]['company']} model: {str(model)[:80]!r}.")
    return model


def openrouter_model(model: str, key: Optional[str] = None) -> dict:
    """An OpenRouter model from its list, only when the list prices it. Raises Refused otherwise."""
    try:
        m = OR.CATALOG.find(model, key)
    except OR.OpenRouterError as e:
        raise Refused(503, f"Couldn't get OpenRouter's model list ({scrub(str(e), key)}), so the hub can't price the call.",
                      retry=True) from None
    if not m:
        raise Refused(400, f"OpenRouter doesn't list {model[:80]}. Pick one from bm.models(\"openrouter\").")
    if not m["rates"]:
        raise Refused(400, f"OpenRouter lists no price the hub can count for {model[:80]}, so it won't call it.")
    return m


def default_send(url: str, headers: dict, data: bytes, timeout: float) -> tuple:
    """POST to a provider: (status, body bytes). The one place the hub reaches a model's API for a run. http.client
    straight: a redirect is a reply like any other (the caller refuses it), never followed, so the key goes to the
    provider's own host and nowhere else. NotSent only when no connection was made (no request reached it); any error
    once the request is being written means the provider may have taken it."""
    m = re.fullmatch(r"https://([a-z0-9.\-]+)(/.*)", url)
    if not m:
        raise NotSent("not an https address")
    conn = http.client.HTTPSConnection(m.group(1), 443, timeout=timeout, context=ssl.create_default_context())
    try:
        try:
            conn.connect()
        except (OSError, http.client.HTTPException) as e:
            raise NotSent(f"{type(e).__name__}: {e}") from None
        conn.request("POST", m.group(2), body=data, headers=headers)
        r = conn.getresponse()
        return r.status, r.read(RESPONSE_MAX + 1)
    finally:
        conn.close()


LOG = logging.getLogger("relay.modelcalls")
RESOLVE_OK_FOR = 600          # seconds a host that resolved is trusted before it's looked up again
RESOLVE_BAD_FOR = 60          # and one that didn't, before it's tried again
_resolved: dict = {}          # host -> (resolves, when looked up)
_warned: set = set()
_lock = threading.Lock()


def lookup(host: str) -> None:
    """Raise OSError when the host has no address (replaced in tests)."""
    socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)


def resolves(host: str) -> bool:
    """Whether a host has a DNS record, cached: a run's machine can only reach the hub at an address that resolves."""
    now = time.monotonic()
    with _lock:
        hit = _resolved.get(host)
    if hit and now - hit[1] < (RESOLVE_OK_FOR if hit[0] else RESOLVE_BAD_FOR):
        return hit[0]
    try:
        lookup(host)
        ok = True
    except (OSError, UnicodeError):
        ok = False
    with _lock:
        _resolved[host] = (ok, now)
    return ok


def _host(base: str) -> str:
    return re.sub(r"^https://", "", base).split("/")[0].split(":")[0].lower()


def proxy_choice() -> dict:
    """Where a run's machine reaches the hub: {base, source, problem}. In order RELAY_MODEL_URL, RELAY_PUBLIC_URL, then
    the domain Railway gives it; never one taken from a request. An address whose host doesn't resolve is passed over
    for the next one that does (with a warning in the log, and a problem the owner sees in Next step), so one missing
    DNS record doesn't break every run's model calls. When none resolves, the first is kept as it was."""
    cands = []
    for var in ("RELAY_MODEL_URL", "RELAY_PUBLIC_URL"):
        v = (os.environ.get(var) or "").strip()
        if v.startswith("https://"):
            cands.append((var, v.rstrip("/")))
    dom = (os.environ.get("RAILWAY_PUBLIC_DOMAIN") or "").strip().lower()
    if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", dom):
        cands.append(("RAILWAY_PUBLIC_DOMAIN", f"https://{dom}"))
    if not cands:
        return {"base": None, "source": None, "problem": None}
    if len(cands) == 1:                          # nothing to fall back to: use it as configured
        return {"base": cands[0][1], "source": cands[0][0], "problem": None}
    bad = []
    for var, base in cands:
        if resolves(_host(base)):
            problem = None
            if bad:
                problem = (f"{bad[0][0]} is {_host(bad[0][1])}, which has no DNS record, so runs reach the hub at "
                           f"{_host(base)} instead. Add the DNS record, or unset {bad[0][0]}.")
                if bad[0][1] not in _warned:
                    _warned.add(bad[0][1])
                    LOG.warning("model calls: %s (%s) doesn't resolve; runs use %s (%s) instead", bad[0][0], _host(bad[0][1]), var, _host(base))
            return {"base": base, "source": var, "problem": problem}
        bad.append((var, base))
    return {"base": cands[0][1], "source": cands[0][0],
            "problem": f"None of the hub's addresses resolves ({', '.join(_host(b) for _, b in cands)}): runs can't call models."}


def proxy_base() -> Optional[str]:
    """The hub's own https address, where a run's machine reaches it (proxy_choice)."""
    return proxy_choice()["base"]


def warm(every: float = RESOLVE_OK_FOR) -> None:
    """Look the addresses up at startup and then now and then, off the request path."""
    def loop():
        while True:
            try:
                proxy_choice()
            except Exception:
                pass
            time.sleep(every)
    threading.Thread(target=loop, daemon=True, name="relay-hub-address").start()


MODEL_FIELDS = ("id", "name", "maker", "inputs", "context", "tools", "prices")   # bm.models(): each model's fields, stable


def model_fields(row: dict, raw: Optional[dict] = None) -> dict:
    """One model as bm.models() gives it: id, name, maker, inputs, context, tools and prices {in, out, audio (dollars
    per million tokens; audio None when it takes none), per_request (dollars per call)}; group, company and the flat
    price_in, price_out and price_audio too, as before."""
    rates = (raw or {}).get("rates") or {}
    prices = {"in": row.get("price_in"), "out": row.get("price_out"), "audio": row.get("price_audio"),
              "per_request": round(rates.get("request") or 0.0, 9)}
    return {"id": row["id"], "name": row.get("name"), "maker": row.get("maker"), "inputs": list(row.get("inputs") or []),
            "context": row.get("context"), "tools": bool(row.get("tools")), "prices": prices,
            "group": row.get("group"), "company": row.get("company"),
            "price_in": prices["in"], "price_out": prices["out"], "price_audio": prices["audio"]}


def token_hash(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


class ModelCalls:
    def __init__(self, hub, send: Optional[Callable] = None):
        """hub: store, now, vault, lab_changed, nights."""
        self.hub = hub
        self.send = send or default_send
        self.base: Optional[str] = None             # set in tests; else proxy_base()
        if sum(bool((os.environ.get(v) or "").strip()) for v in ("RELAY_MODEL_URL", "RELAY_PUBLIC_URL", "RAILWAY_PUBLIC_DOMAIN")) > 1:
            warm()                                  # more than one address: which one resolves is known before a run asks
        self.open: dict = {}                        # run -> requests past the door (body being read, or call open)
        self.buckets: dict = {}                     # token hash -> [allowance, when]
        self.dropped: dict = {}                     # token hash -> requests turned away at the door, not yet counted
        self.lock = threading.Lock()
        with hub.store.tx() as c:
            had = has_table(c)
            cols = {r[1] for r in c.execute("PRAGMA table_info(model_calls)")} if had else set()
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            for col, ddl in (("state", "TEXT NOT NULL DEFAULT 'done'"), ("reserved", "REAL NOT NULL DEFAULT 0"), ("out_max", "INTEGER")):
                if had and col not in cols:
                    c.execute(f"ALTER TABLE model_calls ADD COLUMN {col} {ddl}")
            if had and "state" not in cols:
                c.execute("UPDATE model_calls SET state='refused' WHERE sent=0")
            # calls open when the hub last stopped: whatever happened to them, they stay at their reserved cost
            c.execute("UPDATE model_calls SET state='uncertain', error=COALESCE(error, 'The hub restarted before the reply came back.')"
                      " WHERE state='pending'")

    def url(self) -> Optional[str]:
        return self.base or proxy_base()

    def address_problem(self) -> Optional[str]:
        """Why runs may not reach the hub at its configured address, for the owner (None when all is well)."""
        return None if self.base else proxy_choice()["problem"]

    # ------------------------------------------------------------ before a run: may it, and with whose keys
    def ready(self, head: str, providers: list) -> None:
        """Raise Refused unless the run can call these providers: the hub has an address the machine can reach, and the
        head has each key saved."""
        if not self.url():
            raise Refused(503, "This hub has no public https address (RELAY_PUBLIC_URL), so a run's machine can't reach "
                               "it to call models.")
        missing = [p for p in providers if not self.hub.vault.ai_key(head, PROVIDERS[p]["key"])]
        if missing:
            router = "openrouter" not in missing and self.hub.vault.ai_key(head, PROVIDERS["openrouter"]["key"])
            raise Refused(403, f"Add your {', '.join(PROVIDERS[p]['company'] for p in missing)} key in Keys first: this run calls it "
                               "with your key." + (" Or use the OpenRouter key you have: ⋯ → Test another model, and give the "
                                                   "model's OpenRouter id (openai/gpt-4o-mini for gpt-4o-mini)." if router else ""))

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
            cap = cap_of(x["model_cap"])
            tok = "bmm_" + secrets.token_urlsafe(32)
            now = hub.now()
            c.execute("UPDATE model_tokens SET revoked=? WHERE experiment=? AND revoked IS NULL", (now, eid))
            c.execute("INSERT INTO model_tokens(hash,experiment,lab,owner,providers,cap,created,expires) VALUES (?,?,?,?,?,?,?,?)",
                      (token_hash(tok), eid, lab["id"], x["approved_by"], json.dumps(providers), cap, now,
                       now + x["minutes"] * 60 + GRACE))
            c.execute("INSERT OR IGNORE INTO model_runs(experiment) VALUES (?)", (eid,))
        url = f"{base}{PROXY}/{eid}"
        return {"env": {"BM_MODEL_TOKEN": tok, "BM_MODEL_URL": url, "BM_MODEL_PROVIDERS": ",".join(providers),
                        "BM_MODEL_CAP": f"{cap:.2f}"},
                "host": re.sub(r"^https://", "", base).split("/")[0].split(":")[0]}

    def revoke(self, eid: str) -> None:
        """The run's process is gone (or the run ended): its token stops working now. Calls already admitted settle."""
        with self.hub.store.tx() as c:
            hashes = [r["hash"] for r in c.execute("SELECT hash FROM model_tokens WHERE experiment=?", (eid,))]
            c.execute("UPDATE model_tokens SET revoked=? WHERE experiment=? AND revoked IS NULL", (self.hub.now(), eid))
            self._flush(c, eid, hashes)

    def wait_settled(self, eid: str, seconds: float = SETTLE_WAIT) -> int:
        """Wait, briefly, for a finished run's open calls to come back. Returns how many are still open (they settle
        later, and the record says so)."""
        until = time.monotonic() + seconds
        while True:
            with self.hub.store.ro() as c:
                n = c.execute("SELECT COUNT(*) FROM model_calls WHERE experiment=? AND state='pending'", (eid,)).fetchone()[0]
            if not n or time.monotonic() >= until:
                return n
            time.sleep(0.05)

    def _token(self, c, eid: str, h: str):
        t = c.execute("SELECT * FROM model_tokens WHERE hash=?", (h,)).fetchone()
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

    # ------------------------------------------------------------ the door: before the body is read
    def _bucket(self, h: str) -> bool:
        now = time.monotonic()
        with self.lock:
            b = self.buckets.get(h)
            if b is None:
                if len(self.buckets) >= 4096:          # many tokens, most of them junk: forget the quiet ones
                    for k in [k for k, v in self.buckets.items() if now - v[1] > 60]:
                        del self.buckets[k]
                    if len(self.buckets) >= 4096:
                        self.buckets.clear()
                b = self.buckets[h] = [float(BURST), now]
            b[0], b[1] = min(float(BURST), b[0] + (now - b[1]) * RATE), now
            if b[0] < 1:
                return False
            b[0] -= 1
            return True

    def _drop(self, h: str) -> None:
        with self.lock:
            if h not in self.dropped and len(self.dropped) >= 4096:
                self.dropped.clear()
            self.dropped[h] = self.dropped.get(h, 0) + 1

    def _flush(self, c, eid: str, hashes: list) -> None:
        with self.lock:
            n = sum(self.dropped.pop(h, 0) for h in hashes)
        if n:
            c.execute("INSERT OR IGNORE INTO model_runs(experiment) VALUES (?)", (eid,))
            c.execute("UPDATE model_runs SET dropped=dropped+? WHERE experiment=?", (n, eid))

    def admit(self, eid: str, tok: str) -> dict:
        """Before the body is read: a live token for this run, within its rate and its open calls, and a run that hasn't
        run out of refusals. Raises Refused; costs a hash and one read."""
        if not tok or not tok.startswith("bmm_") or len(tok) > 100:
            raise Refused(401, "No run token. Code in a run sends BM_MODEL_TOKEN as its bearer token.")
        h = token_hash(tok)
        if not self._bucket(h):
            self._drop(h)
            raise Refused(429, f"Too many requests from this run: at most {RATE:.0f} a second.", retry=True)
        with self.hub.store.ro() as c:
            t, x, lab = self._token(c, eid, h)
            run = c.execute("SELECT refused FROM model_runs WHERE experiment=?", (eid,)).fetchone()
        if run and run["refused"] >= REFUSALS_MAX:
            self._drop(h)
            raise Refused(429, f"This run had {REFUSALS_MAX} calls refused, so the hub takes no more calls from it.")
        with self.lock:
            if self.open.get(eid, 0) >= INFLIGHT_MAX:
                busy = True
            else:
                busy = False
                self.open[eid] = self.open.get(eid, 0) + 1
        if busy:
            self._drop(h)
            raise Refused(429, f"At most {INFLIGHT_MAX} model calls at once from one run. Wait for one to come back.", retry=True)
        if self.dropped.get(h):
            with self.hub.store.tx() as c:
                self._flush(c, eid, [h])
        ids = json.loads(x["model_ids"]) if "model_ids" in x.keys() and x["model_ids"] else None
        return {"eid": eid, "hash": h, "t": t, "lab": lab["id"], "thread": lab["thread"], "ids": ids}

    def release(self, ctx: dict) -> None:
        with self.lock:
            n = self.open.get(ctx["eid"], 1) - 1
            if n > 0:
                self.open[ctx["eid"]] = n
            else:
                self.open.pop(ctx["eid"], None)

    # ------------------------------------------------------------ one call
    def call(self, eid: str, provider: str, path: str, token: str, data: bytes, ctx: Optional[dict] = None) -> tuple:
        """Forward one call. Returns (status, body bytes). Raises Refused for a call the hub won't make. `ctx`: the
        door's admission (the proxy's route admits before it reads the body); without one, the call is admitted here."""
        own = ctx is None
        ctx = ctx or self.admit(eid, token)
        try:
            return self._call(ctx, provider, path, data)
        finally:
            if own:
                self.release(ctx)

    def refuse(self, ctx: dict, provider: str, path: str, e: Refused, size: int = 0, digest: Optional[str] = None,
               model: Optional[str] = None, key: Optional[str] = None) -> Refused:
        """Record a refused call on its run (the first REFUSALS_MAX of them one by one, then only the count) and
        return the refusal to raise, with the key scrubbed from its words."""
        why = scrub(e.why, key)
        with self.hub.store.tx() as c:
            c.execute("INSERT OR IGNORE INTO model_runs(experiment) VALUES (?)", (ctx["eid"],))
            c.execute("UPDATE model_runs SET refused=refused+1 WHERE experiment=?", (ctx["eid"],))
            n = c.execute("SELECT refused FROM model_runs WHERE experiment=?", (ctx["eid"],)).fetchone()[0]
            if n <= REFUSALS_MAX:
                c.execute("INSERT INTO model_calls(experiment,lab,provider,model,path,sent,status,request_bytes,request_sha256,"
                          "error,created,state) VALUES (?,?,?,?,?,0,?,?,?,?,?,'refused')",
                          (ctx["eid"], ctx["lab"], provider[:20], model, path[:200], e.status, size, digest, why[:300], self.hub.now()))
        return Refused(e.status, why, e.retry)

    def _call(self, ctx: dict, provider: str, path: str, data: bytes) -> tuple:
        hub, started, t = self.hub, time.monotonic(), ctx["t"]
        digest = hashlib.sha256(data).hexdigest()
        model, key = None, None
        try:
            if provider not in json.loads(t["providers"]):
                raise Refused(403, f"This run wasn't approved to call {label(provider) if provider in PROVIDERS else provider[:20]}. "
                                   f"It may call: {', '.join(label(p) for p in json.loads(t['providers']))}.")
            if len(data) > REQUEST_MAX:
                raise Refused(413, f"The request is over {REQUEST_MAX / 2**20:.0f} MB; the hub forwards up to that "
                                   "(send fewer or shorter clips per call).")
            try:
                body = json.loads(data)
            except ValueError:
                raise Refused(400, "The request body must be JSON.") from None
            model = route(provider, path, body)
            if ctx.get("ids") and model not in ctx["ids"]:     # approved for these exact models, and only these
                raise Refused(403, f"This run was approved to call only {', '.join(ctx['ids'])}, not {model[:80]}. "
                                   "Testing another model is a new version of the run, approved on its own.")
            orm = None
            if provider == "openrouter":                # its price, from OpenRouter's own list, or no call
                key = hub.vault.ai_key(t["owner"], PROVIDERS[provider]["key"])
                orm = openrouter_model(model, key)
            info = check_body(provider, body, orm)
            rates = orm["rates"] if orm else None
            worst, _, _, _ = worst_case(model, len(data), info, rates)
            key = key or hub.vault.ai_key(t["owner"], PROVIDERS[provider]["key"])
            if not key:
                raise Refused(403, f"{t['owner']} has no {PROVIDERS[provider]['company']} key saved any more.")
            row = self._reserve(ctx, provider, path, model, len(data), digest, worst, info["out"])
        except Refused as e:
            raise self.refuse(ctx, provider, path, e, len(data), digest, model, key) from None
        out_data = json.dumps(body).encode() if info["changed"] else data
        try:
            status, out = self._forward(provider, path, key, out_data)
        except NotSent as e:
            why = f"Couldn't reach {PROVIDERS[provider]['company']}: {scrub(str(e), key)[:200]}"
            self._settle(ctx, row, "unsent", 502, 0.0, error=why, started=started)
            raise Refused(502, why, retry=True) from None
        except Exception as e:                       # it may have got there: kept at its reserved cost
            why = (f"Lost the reply from {PROVIDERS[provider]['company']}: {type(e).__name__}: {scrub(str(e), key)[:200]}. "
                   f"It may have been made, so it counts at its most (${worst:.4f}).")
            self._settle(ctx, row, "uncertain", 502, worst, error=why, started=started)
            raise Refused(502, why) from None
        if 300 <= status < 400:                      # never followed: the key goes to the provider's own host alone
            why = f"{PROVIDERS[provider]['company']} answered with a redirect ({status}); the hub doesn't follow those."
            self._settle(ctx, row, "failed", 502, 0.0, response=out, error=why, started=started)
            raise Refused(502, why)
        out = scrub_bytes(out, key)
        if len(out) > RESPONSE_MAX:
            why = f"The reply was over {RESPONSE_MAX // 2**20} MB, so the hub didn't pass it on. It counts at its most (${worst:.4f})."
            self._settle(ctx, row, "uncertain", 502, worst, response=out, error=why, started=started)
            raise Refused(502, why)
        try:
            reply = json.loads(out)
        except ValueError:
            reply = None
        if 200 <= status < 300:
            u = usage_of(provider, reply)
            if u is None:                            # an answer that doesn't say what it used: at its most
                self._settle(ctx, row, "uncertain", status, worst, response=out, started=started,
                             error="The reply didn't say what it used, so it counts at its most.")
            else:
                cost = cost_of(model, *u, rates=rates, images=info["images"], cached=cached_of(provider, reply))
                said = reported_cost(reply) if provider == "openrouter" else None
                self._settle(ctx, row, "done", status, max(cost, said or 0.0), tokens=u, response=out, started=started)
            return status, out
        msg = (reply or {}).get("error") if isinstance(reply, dict) else None
        err = scrub(str((msg or {}).get("message") if isinstance(msg, dict) else msg or out[:300].decode("utf-8", "replace"))[:300], key)
        self._settle(ctx, row, "failed", status, 0.0, response=out, error=err, started=started)   # providers don't bill a refusal
        return status, out

    def _reserve(self, ctx: dict, provider: str, path: str, model: str, size: int, digest: str, worst: float, out_max: int) -> int:
        """In one transaction: the run is still live, it has calls and open slots left, and its cap, the lab's limit
        and tonight's budget each hold this call's worst case on top of everything already spent or reserved. Then the
        call is written down, pending, at that worst case."""
        eid = ctx["eid"]
        with self.hub.store.tx() as c:
            t, x, lab = self._token(c, eid, ctx["hash"])
            n, open_, spent = c.execute("SELECT COALESCE(SUM(sent), 0), COALESCE(SUM(state='pending'), 0), COALESCE(SUM(cost), 0) "
                                        "FROM model_calls WHERE experiment=?", (eid,)).fetchone()
            if n >= CALLS_MAX:
                raise Refused(429, f"This run made its {CALLS_MAX} model calls.")
            if open_ >= INFLIGHT_MAX:
                raise Refused(429, f"At most {INFLIGHT_MAX} model calls at once from one run. Wait for one to come back.", retry=True)
            cap = t["cap"]
            if spent + worst > cap + 1e-9:
                raise Refused(402, f"This call could cost up to ${worst:.4f} and the run has ${max(0.0, cap - spent):.4f} left "
                                   f"of its model-call cap (${cap:.2f}). Ask for fewer output tokens or send less to use the rest.")
            return hold(c, getattr(self.hub, "nights", None), lab, eid, provider, model, path, size, digest, worst, out_max,
                        self.hub.now())

    def _settle(self, ctx: dict, row: int, state: str, status: int, cost: float, tokens=(0, 0, 0), response: bytes = b"",
                error: Optional[str] = None, started: float = 0.0) -> None:
        with self.hub.store.tx() as c:
            c.execute("UPDATE model_calls SET state=?, status=?, cost=?, tokens_in=?, tokens_out=?, audio_tokens=?, response_bytes=?,"
                      " response_sha256=?, ms=?, error=? WHERE id=?",
                      (state, status, round(cost, 6), tokens[0], tokens[1], tokens[2], len(response),
                       hashlib.sha256(response).hexdigest() if response else None,
                       int((time.monotonic() - started) * 1000) if started else 0, error, row))
            self.hub.lab_changed(c, ctx["thread"])

    def _forward(self, provider: str, path: str, key: str, data: bytes) -> tuple:
        ep = ENDPOINTS[provider]
        headers = {"Content-Type": "application/json", "User-Agent": "BouncingMoon-model-proxy"}
        if provider == "claude":
            headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        elif provider == "gemini":
            headers["x-goog-api-key"] = key                 # a header, never the address: addresses end up in logs
        elif provider == "openrouter":
            headers.update(OR.headers(key))                 # the key, and the app's attribution: nothing about a person
        else:
            headers["Authorization"] = f"Bearer {key}"
        return self.send(f"https://{ep['host']}/{path}", headers, data, TIMEOUT)

    def openrouter_models(self, ctx: dict) -> dict:
        """OpenRouter's priced models, for a run approved to call it (bm.models): id, name, maker, inputs, prices per
        million tokens, tools, context. Nothing is sent to a model and nothing is spent."""
        t = ctx["t"]
        if "openrouter" not in json.loads(t["providers"]):
            raise Refused(403, "This run wasn't approved to call OpenRouter.")
        key = self.hub.vault.ai_key(t["owner"], PROVIDERS["openrouter"]["key"])
        try:
            models = OR.CATALOG.all(key)
        except OR.OpenRouterError as e:
            raise Refused(503, f"Couldn't get OpenRouter's model list ({scrub(str(e), key)}).", retry=True) from None
        return {"data": [model_fields(x, models.get(x["id"])) for x in OR.listing(models)]}

    # ------------------------------------------------------------ reading the record
    def log_of(self, c, eid: str) -> list:
        return call_log(c, eid, 0, LOG_SHOWN)


def _entry(i: int, r) -> dict:
    return {"n": i, "provider": r["provider"], "model": r["model"], "path": r["path"], "sent": bool(r["sent"]),
            "state": r["state"], "status": r["status"], "request_bytes": r["request_bytes"], "response_bytes": r["response_bytes"],
            "request_sha256": r["request_sha256"], "response_sha256": r["response_sha256"], "tokens_in": r["tokens_in"],
            "tokens_out": r["tokens_out"], "audio_tokens": r["audio_tokens"], "out_max": r["out_max"], "cost": r["cost"],
            "reserved": r["reserved"], "ms": r["ms"], "error": r["error"], "at": r["created"]}


def call_log(c, eid: str, start: int = 0, limit: Optional[int] = None) -> list:
    """A run's calls, oldest first, from the start-th (0-based): everything but the bodies (their sha256 only)."""
    if not has_table(c):
        return []
    rows = c.execute("SELECT * FROM model_calls WHERE experiment=? ORDER BY id LIMIT ? OFFSET ?",
                     (eid, -1 if limit is None else int(limit), max(0, int(start))))
    return [_entry(i, r) for i, r in enumerate(rows, max(0, int(start)) + 1)]


def log_sha256(c, eid: str) -> str:
    """The sha256 of a run's whole call log: every entry as call_log gives it, as one JSON list with keys sorted, no
    spaces, UTF-8. Fetch every page of GET /experiments/{id}/model-calls, join their calls, and it hashes to this."""
    h = hashlib.sha256()
    h.update(b"[")
    for i, e in enumerate(call_log(c, eid)):
        h.update((b"," if i else b"") + json.dumps(e, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                                    allow_nan=False).encode())
    h.update(b"]")
    return h.hexdigest()


def summary(c, eid: str) -> Optional[dict]:
    """What a run's cell says: how many calls went out, to which models, and what they cost."""
    if not has_table(c):
        return None
    counts_row = c.execute("SELECT COUNT(*) AS n, COALESCE(SUM(sent), 0) AS sent, COALESCE(SUM(cost), 0) AS cost, "
                           "COALESCE(SUM(sent=1 AND state='failed'), 0) AS failed, COALESCE(SUM(state='pending'), 0) AS pending, "
                           "COALESCE(SUM(state='uncertain'), 0) AS uncertain FROM model_calls WHERE experiment=?", (eid,)).fetchone()
    run = c.execute("SELECT refused, dropped FROM model_runs WHERE experiment=?", (eid,)).fetchone() if has_table(c, "model_runs") else None
    refused = run["refused"] if run else counts_row["n"] - counts_row["sent"]
    dropped = run["dropped"] if run else 0
    if not counts_row["n"] and not refused and not dropped:
        return None
    sent, cost = counts_row["sent"], round(counts_row["cost"], 4)
    by_model = c.execute("SELECT model, COUNT(*) AS k FROM model_calls WHERE experiment=? AND sent=1 GROUP BY model", (eid,)).fetchall()
    models = [pretty(r["model"]) for r in sorted(by_model, key=lambda r: (-r["k"], r["model"] or ""))]
    failed, pending, uncertain = counts_row["failed"], counts_row["pending"], counts_row["uncertain"]
    words = (f"{sent} model call{'s' if sent != 1 else ''}" + (f" · {', '.join(models)}" if models else "")
             + f" · ${cost:.2f}" + (f" · {failed} failed" if failed else "") + (f" · {uncertain} uncertain" if uncertain else "")
             + (f" · {pending} still open" if pending else "") + (f" · {refused} refused" if refused else ""))
    return {"calls": sent, "failed": failed, "uncertain": uncertain, "pending": pending, "refused": refused,
            "turned_away": dropped, "models": models, "cost": cost, "words": words}


def receipt_part(c, eid: str, x) -> dict:
    """A run's model calls as its receipt carries them: the totals, the first LOG_SHOWN calls, and the sha256 of the
    whole log (open calls at the time are counted in `pending`: they settle after, and the log's hash with them)."""
    s = summary(c, eid) or {"calls": 0, "failed": 0, "uncertain": 0, "pending": 0, "refused": 0, "turned_away": 0, "cost": 0.0}
    total = c.execute("SELECT COUNT(*) FROM model_calls WHERE experiment=?", (eid,)).fetchone()[0] if has_table(c) else 0
    return {"providers": json.loads(x["models"]), "cap": cap_of(x["model_cap"]),
            "approved_models": json.loads(x["model_ids"]) if "model_ids" in x.keys() and x["model_ids"] else None,
            "totals": {k: s[k] for k in ("calls", "failed", "uncertain", "pending", "refused", "turned_away", "cost")},
            "logged": total, "calls": call_log(c, eid, 0, LOG_SHOWN), "log_sha256": log_sha256(c, eid)}


def scrub(text: Optional[str], key: Optional[str]) -> str:
    text = text or ""
    return text.replace(key, "[key]") if key else text


def scrub_bytes(data: bytes, key: Optional[str]) -> bytes:
    return data.replace(key.encode(), b"[key]") if key else data


def mount(app, mc: ModelCalls) -> None:

    def no(e: Refused) -> JSONResponse:
        # the header says the hub itself refused (a provider's reply never has it): only then may bm send again
        return JSONResponse({"error": {"message": e.why, "by": "BouncingMoon", "retry": e.retry}}, status_code=e.status,
                            headers={"X-BM-Refused": "1"})

    @app.get(PROXY + "/{eid}/openrouter/models")
    async def openrouter_models(eid: str, request: Request):
        """OpenRouter's priced models, for a run approved to call it: the run's own token, as for a call."""
        h = request.headers
        tok = (h.get("authorization") or "").removeprefix("Bearer ").strip()
        try:
            ctx = await run_in_threadpool(mc.admit, eid, tok)
        except Refused as e:
            return no(e)
        try:
            return JSONResponse(await run_in_threadpool(mc.openrouter_models, ctx))
        except Refused as e:
            return no(e)
        finally:
            mc.release(ctx)

    @app.post(PROXY + "/{eid}/{provider}/{path:path}")
    async def proxy(eid: str, provider: str, path: str, request: Request):
        """A run's model call. Its bearer token is the run's own (BM_MODEL_TOKEN); never a person's or an agent's. The
        token, the run and the declared size are checked before a byte of the body is read."""
        h = request.headers
        tok = (h.get("authorization") or "").removeprefix("Bearer ").strip() or (h.get("x-api-key") or "").strip() \
            or (h.get("x-goog-api-key") or "").strip()
        size = (h.get("content-length") or "").strip()
        if not size.isdigit():
            return no(Refused(411, "Send the request with its Content-Length (the hub doesn't take chunked bodies)."))
        try:
            ctx = await run_in_threadpool(mc.admit, eid, tok)
        except Refused as e:
            return no(e)
        try:
            path = path.strip("/")
            big = Refused(413, f"The request is over {REQUEST_MAX / 2**20:.0f} MB; the hub forwards up to that "
                               "(send fewer or shorter clips per call).")
            if int(size) > REQUEST_MAX:
                return no(await run_in_threadpool(mc.refuse, ctx, provider, path, big, int(size)))
            buf = bytearray()
            async for chunk in request.stream():
                buf += chunk
                if len(buf) > int(size):              # more than it said: stop reading
                    return no(await run_in_threadpool(mc.refuse, ctx, provider, path, big, len(buf)))
            try:
                status, out = await run_in_threadpool(mc.call, eid, provider, path, tok, bytes(buf), ctx)
            except Refused as e:
                return no(e)
            return Response(content=out, status_code=status, media_type="application/json")
        finally:
            mc.release(ctx)


# ---------------------------------------------------------------- what a run's machine gets, as /work/bm.py
HELPER = r'''"""bm: call AI models from this BouncingMoon run, through the hub. Your keys stay in the hub: this machine holds only
a token for this run, which dies when the run ends. Every call is recorded on the run (sizes, tokens, cost, the sha256 of
what went and came back), and calls stop once the run reaches the cap its approver set.

    import bm
    clip = bm.audio("data/clip.wav")                  # a part holding the audio
    r = bm.model("gemini", "gemini-3-flash-preview", [{"role": "user", "content": ["Which sounds, in order?", clip]}])
    print(r["text"])                                  # the answer; r["raw"] is the provider's whole reply, r["usage"] its tokens

Providers: gemini (generateContent, hears audio), openai (chat completions; audio with gpt-4o-audio-preview or
gpt-audio: wav or mp3), claude (messages: text), grok (chat completions: text), openrouter (chat completions, any model
in OpenRouter's list by its id, maker/model). Requests up to 16 MB.

OpenRouter's models change: pick one from the live list, never from memory.

    ms = bm.models("openrouter")                      # a list of dicts, each with the fields below
    hears = [m for m in ms if "audio" in m["inputs"]]                # the ones that take audio
    cheap = min(hears, key=lambda m: m["prices"]["in"] + m["prices"]["out"])
    r = bm.model("openrouter", cheap["id"], [{"role": "user", "content": ["Which sounds, in order?", clip]}])

Each model from bm.models has these fields, always:
    id       "maker/model", what bm.model takes          name     its name, for people
    maker    who makes it (google, openai, ...)          inputs   what it takes: ["text", "image", "audio", ...]
    context  its context window, in tokens (or None)     tools    True when it can call tools
    prices   {"in": $ per million input tokens, "out": $ per million output tokens,
              "audio": $ per million audio tokens (None when it takes no audio), "per_request": $ per call}
Audio and images go only to a model whose inputs list them.
For the provider's own request shape, use bm.post(provider, path, body) with path v1/chat/completions,
v1/messages, v1beta/models/<model>:generateContent or (openrouter) api/v1/chat/completions.
Before each call the hub sets aside its most it could cost (its size and its max output tokens: max_tokens, 1024 by
default here, 4096 when a raw body names none), so ask for fewer output tokens to use the last of the cap. A call that
reached the provider is never sent again by this module: only one the hub turned away before sending is retried.
Calls are paced here to the hub's limits for one run (__INFLIGHT__ open at once, __RATE__ a second), so threads can send
as many as they like: the extra ones wait their turn instead of being refused.
"""
import base64
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request

INFLIGHT, RATE, BURST = __INFLIGHT__, __RATE__ * 0.9, __BURST__ // 2    # the hub's limits, with room for the network
_open = threading.BoundedSemaphore(INFLIGHT)
_lock = threading.Lock()
_bucket = [float(BURST), time.monotonic()]


def _fresh():
    """A forked process starts with its own, empty pacing (a copy of a lock held mid-call would never be let go)."""
    global _open, _lock
    _open, _lock = threading.BoundedSemaphore(INFLIGHT), threading.Lock()
    _bucket[:] = [float(BURST), time.monotonic()]


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_fresh)


def _turn(until):
    """Wait until one more request fits the run's rate. False when that would be past `until`."""
    while True:
        with _lock:
            now = time.monotonic()
            _bucket[0] = min(float(BURST), _bucket[0] + (now - _bucket[1]) * RATE)
            _bucket[1] = now
            if _bucket[0] >= 1:
                _bucket[0] -= 1
                return True
            wait = (1 - _bucket[0]) / RATE
        if time.monotonic() + wait > until:
            return False
        time.sleep(wait)

PATHS = {"openai": "v1/chat/completions", "grok": "v1/chat/completions", "claude": "v1/messages",
         "gemini": "v1beta/models/{model}:generateContent", "openrouter": "api/v1/chat/completions"}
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
        gen = {k: v for k, v in (("maxOutputTokens", max_tokens or 1024), ("temperature", temperature)) if v is not None}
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
    body["max_completion_tokens" if provider == "openai" else "max_tokens"] = max_tokens or 1024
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
    """POST the provider's own request to an allowed path, through the hub. Returns the provider's reply (a dict).
    Retried only when the hub says nothing reached the provider (it was busy or turned the request away at its door):
    a model call isn't idempotent, so one that may have been made is never made again here. Busy refusals (another
    process of this run sending too) are waited out, for up to about two minutes, past `retries`."""
    url, token = os.environ.get("BM_MODEL_URL"), os.environ.get("BM_MODEL_TOKEN")
    if not url or not token:
        raise ModelError(0, "This run wasn't approved to call models (no BM_MODEL_URL). Propose it with models.")
    data = json.dumps(body).encode()
    attempt, busy = 0, 0
    while True:
        req = urllib.request.Request(f"{url}/{provider}/{path}", data=data, method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        until = time.monotonic() + timeout           # the caller's timeout covers its wait for a turn too
        if not _open.acquire(timeout=timeout):
            raise ModelError(0, f"Waited {timeout}s for a turn: this run already has {INFLIGHT} model calls open.")
        try:                                         # its turn is given back before any wait to send again
            if not _turn(until):
                raise ModelError(0, f"Waited {timeout}s for a turn: this run sends at most __RATE__ calls a second.")
            with urllib.request.urlopen(req, timeout=max(1.0, until - time.monotonic())) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as err_:
            e = err_
        finally:
            _open.release()
        if True:
            raw = e.read()
            err = {}
            try:
                err = json.loads(raw).get("error") or {}
                msg = (err.get("message") if isinstance(err, dict) else None) or raw[:300].decode("utf-8", "replace")
            except Exception:
                msg = raw[:300].decode("utf-8", "replace")
            again = (e.headers is not None and e.headers.get("X-BM-Refused") == "1"
                     and isinstance(err, dict) and err.get("retry") is True)
            if again and e.code == 429 and busy < 24:     # busy or too fast: nothing was sent, so wait and send again
                busy += 1
                time.sleep(min(8.0, 0.5 * 2 ** min(busy, 4)) * (0.5 + random.random()))
                continue
            if again and attempt < retries:
                attempt += 1
                time.sleep(2 ** attempt)
                continue
            raise ModelError(e.code, msg) from None


def models(provider="openrouter", timeout=60):
    """OpenRouter's models this run may call, from its live list: each {"id", "name", "maker", "inputs", "context",
    "tools", "prices": {"in", "out", "audio" (dollars per million tokens), "per_request" (dollars per call)}}.
    Costs nothing."""
    url, token = os.environ.get("BM_MODEL_URL"), os.environ.get("BM_MODEL_TOKEN")
    if provider != "openrouter":
        raise ValueError("bm.models lists OpenRouter's models: bm.models(\"openrouter\")")
    if not url or not token:
        raise ModelError(0, "This run wasn't approved to call models (no BM_MODEL_URL). Propose it with models.")
    req = urllib.request.Request(f"{url}/openrouter/models", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())["data"]
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            msg = json.loads(raw)["error"]["message"]
        except Exception:
            msg = raw[:300].decode("utf-8", "replace")
        raise ModelError(e.code, msg) from None


def model(provider, model, messages, system=None, max_tokens=None, temperature=None, timeout=300, retries=2):
    """Call one model. Returns {"text", "raw", "usage"}. Raises ModelError (with .status) when the hub or the provider
    says no: 402 once the run's cap or the lab's limit is reached."""
    body = body_for(provider, model, messages, system, max_tokens, temperature)
    reply = post(provider, PATHS[provider].format(model=model), body, timeout, retries)
    return {"text": text_of(provider, reply), "raw": reply,
            "usage": reply.get("usageMetadata") if provider == "gemini" else reply.get("usage")}
'''
HELPER = (HELPER.replace("__INFLIGHT__", str(INFLIGHT_MAX)).replace("__RATE__", repr(float(RATE)))
          .replace("__BURST__", str(BURST)))
