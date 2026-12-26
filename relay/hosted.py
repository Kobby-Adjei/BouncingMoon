"""Agents BouncingMoon runs itself: Claude, GPT, Gemini, Grok, any model on OpenRouter that can call tools, and any model
on a person's own OpenAI-compatible server (ownmodel.py), with the person's own AI keys.

This is what makes a lab work like a notebook on a runtime. A task given to a BouncingMoon-run agent starts at once:
BouncingMoon calls the model's API with the agent's role and the lab's briefing, gives it the lab's tools (search what
the lab knows, read its files, hand tasks on, propose experiments, finish the task), streams what it writes onto
the task as it goes, counts the tokens and the cost, and stops at the lab's spending limit or when someone
presses Stop. The person's key is kept sealed in the vault and used only here: no agent ever sees it.

The loop is BouncingMoon's own (the Messages API for Claude, Chat Completions for GPT), because one harness has to run
models from different companies the same way. Provider calls sit behind a small adapter so tests can run the
whole loop with a scripted model.
"""
from __future__ import annotations

import base64
import json
import logging
import math
import queue
import re
import threading
import time
from typing import Callable, Optional
log = logging.getLogger("relay")

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from . import openrouter as OR
from .research import NAMES as RESEARCH_NAMES, TOOLS as RESEARCH_TOOLS
from .talk import RETURNED

from . import show as SHOW
from .labs import PLAN_SHAPE, WRITING        # how agents write for the person; a plan's four parts (labs.py)
from .tasks import DONT_RUN_HANDED           # what a coordinating task is told about runs it handed off (tasks.handed_off)
from . import narrate as NARRATE              # each step's intent and outcome line (narrate.py)
from .experiments import RULES_DESCRIPTION    # a run's answer to each of the notebook's rules for every run
from . import chain as CHAIN                  # the question chain: digging with code, raising the next questions (chain.py)
STUCK_WORDS = ("Stuck is for a real blocker only: finish stuck with `ask`, the one question the person answers to unblock "
               "you, and `options`, 2 or 3 short answers they can tap, your recommendation first. A result with nothing to ask "
               "isn't stuck: finish it normally and say what's next. When something is merely unclear, pick a sensible default "
               "and propose it with an Approve button (ask_person, or show with choices) first. ")
REPLY_EXCEPT = " (A reply to the person's own message follows its task's words instead: it talks, without this template.)"     # tasks.PERSON_SAID: a reply to the person talks
RESULT_WORDS = ("Write `result` for the person: the answer first in one plain sentence, at most 3 short points, no IDs or "
                "internal codes, no unexplained jargon, and end with \"Next:\" or \"Needs from you:\"." + REPLY_EXCEPT + " "
                + SHOW.SHOW_RESULTS)

PROVIDERS = {
    "claude": {"label": "Claude", "company": "Anthropic", "host": "api.anthropic.com", "key": "ai-claude",
               "default": "claude-opus-5-5",
               "models": [{"id": "claude-opus-5-5", "label": "Claude Opus 5.5"},
                          {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5"},
                          {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5"}]},
    "openai": {"label": "GPT", "company": "OpenAI", "host": "api.openai.com", "key": "ai-openai", "default": None, "models": [],
               "base_url": None, "pattern": r"^(gpt-|o\d)", "where": "platform.openai.com → API keys"},
    "gemini": {"label": "Gemini", "company": "Google", "host": "generativelanguage.googleapis.com", "key": "ai-gemini", "default": None,
               "models": [], "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "pattern": r"^gemini-",
               "where": "aistudio.google.com → Get API key"},
    "grok": {"label": "Grok", "company": "xAI", "host": "api.x.ai", "key": "ai-grok", "default": None, "models": [],
             "base_url": "https://api.x.ai/v1", "pattern": r"^grok-", "where": "console.x.ai → API keys"},
    # one key for models from many makers; the maker of the model an agent runs is its company (providers.company_of)
    "openrouter": {"label": "OpenRouter", "company": "OpenRouter", "host": OR.HOST, "key": "ai-openrouter", "default": None,
                   "models": [], "base_url": OR.BASE, "pattern": None, "where": "openrouter.ai/settings/keys"},
    # a person's own OpenAI-compatible server (ownmodel.py): its address and key are one secret; its host is the person's;
    # its models have no known price (tokens counted, cost 0 unless it says) and no known maker (company None)
    "own": {"label": "Own server", "company": "Your model server", "host": None, "key": "ai-own", "default": None,
            "models": [], "base_url": None, "pattern": None, "fix": "your server", "account": "Your server",
            "missing": "Add your own model server in Keys first",
            "where": "any OpenAI-compatible https address"},
}
PROVIDER_IDS = ", ".join(list(PROVIDERS)[:-1]) + " or " + list(PROVIDERS)[-1]
PROVIDERS["claude"]["where"] = "console.anthropic.com → API keys"
SEARCH_PRICE = 0.01           # dollars per web search Claude runs (Anthropic's price: $10 per 1,000)
# dollars per million tokens (input, output), for the cost shown on each task and the lab's limit
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}
# Every model a run may call through the hub (modelcalls.py), and the agents' models: the first pattern that matches a
# model's id is its price. Each row: (pattern, (input, output), audio input or None, (prompt tokens above which the
# whole call costs more, (input, output)) or None, verified).
# verified=True: the provider's own pricing page said so on 2026-12-02 (developers.openai.com/api/docs/pricing,
# aistudio.google.com/docs/pricing, platform.claude.com/docs/en/about-claude/pricing, docs.grok.com/docs/models).
# verified=False: a family's fallback, or a model those pages no longer list: priced at the highest rate known for its
# family, so a limit stops spend early rather than late.
MODEL_PRICES = [
    # OpenAI. Long prompts (over 272K tokens) cost 2x input, 1.5x output on the models that list it.
    (r"^gpt-6(\.\d+)?-astra", (10.0, 50.0), None, (272_000, (20.0, 75.0)), True),       # gpt-6.2-astra lists 8/40: 6-astra's is higher
    (r"^gpt-6(\.\d+)?-sol", (2.0, 10.0), None, (272_000, (4.0, 15.0)), True),
    (r"^gpt-6(\.\d+)?-terra", (1.0, 5.0), None, (272_000, (2.0, 7.5)), True),
    (r"^gpt-6(\.\d+)?-luna", (0.10, 0.50), None, (272_000, (0.20, 0.75)), True),
    (r"^gpt-5\.6-sol", (5.0, 30.0), None, (272_000, (10.0, 45.0)), True),
    (r"^gpt-5\.6-terra", (2.0, 12.0), None, (272_000, (4.0, 18.0)), True),
    (r"^gpt-5\.6-luna", (0.20, 1.20), None, (272_000, (0.40, 1.80)), True),
    (r"^gpt-5\.[45]-pro", (30.0, 180.0), None, (272_000, (60.0, 270.0)), True),
    (r"^gpt-5\.5", (5.0, 30.0), None, (272_000, (10.0, 45.0)), True),
    (r"^gpt-5\.4-mini", (0.75, 4.50), None, None, True),
    (r"^gpt-5\.4-nano", (0.20, 1.25), None, None, True),
    (r"^gpt-5\.4", (2.50, 15.0), None, (272_000, (5.0, 22.5)), True),
    (r"^gpt-5\.2-pro", (21.0, 168.0), None, None, True),
    (r"^gpt-5\.2", (1.75, 14.0), None, None, True),
    (r"^gpt-5-pro", (15.0, 120.0), None, None, True),
    (r"^gpt-5-mini", (0.25, 2.0), None, None, True),
    (r"^gpt-5-nano", (0.05, 0.40), None, None, True),
    (r"^gpt-5(\.1)?(-\d{4}-\d\d-\d\d)?$", (1.25, 10.0), None, None, True),
    (r"^gpt-4\.1-mini", (0.40, 1.60), None, None, True),
    (r"^gpt-4\.1-nano", (0.10, 0.40), None, None, False),                                 # shut down; its last price
    (r"^gpt-4\.1", (2.0, 8.0), None, None, True),
    (r"^gpt-audio-mini", (0.60, 2.40), 10.0, None, True),
    (r"^gpt-audio", (2.50, 10.0), 32.0, None, True),                                       # gpt-audio, gpt-audio-1.5
    (r"^gpt-4o-audio-preview", (2.50, 10.0), 40.0, None, False),                           # shut down; its last price
    (r"^gpt-4o-mini-audio", (0.60, 2.40), 10.0, None, False),                              # as gpt-audio-mini
    (r"^gpt-4o-mini", (0.15, 0.60), None, None, True),
    (r"^gpt-4o", (2.50, 10.0), None, None, True),
    (r"^o3-pro", (20.0, 80.0), None, None, True),
    (r"^o3(-\d{4}-\d\d-\d\d)?$", (2.0, 8.0), None, None, True),
    # OpenAI fallbacks: the highest rate the family lists (pro: gpt-5.5-pro; mini: gpt-5.4-mini; nano: gpt-5.4-nano)
    (r"^(gpt-.*|o\d.*)-pro", (150.0, 600.0), None, None, False),                           # o1-pro's, the highest pro
    (r"^gpt-.*audio.*mini", (0.60, 2.40), 10.0, None, False),
    (r"^gpt-.*audio", (2.50, 10.0), 40.0, None, False),
    (r"^gpt-.*nano", (0.20, 1.25), None, None, False),
    (r"^gpt-.*mini", (0.75, 4.50), 10.0, None, False),
    (r"^gpt-", (10.0, 50.0), 40.0, (272_000, (20.0, 75.0)), False),                        # gpt-6-astra's
    (r"^o\d.*mini", (1.10, 4.40), None, None, False),
    (r"^o\d", (15.0, 60.0), None, None, False),                                            # o1's
    # Google. Audio input where the page lists its own rate; else the highest audio rate it lists (3.50).
    (r"^gemini-4-(carbon|argon)", (4.0, 20.0), 4.0, None, True),
    (r"^gemini-4-neon", (3.0, 15.0), 3.5, None, True),
    (r"^gemini-4-hydrogen", (1.50, 7.50), 3.5, None, True),
    (r"^gemini-3\.[68]-flash", (1.50, 7.50), 3.5, None, True),     # 0.75/3.75 until 2027-01-01: the new price, on the high side
    (r"^gemini-3\.5-flash-lite", (0.30, 2.50), 0.30, None, True),
    (r"^gemini-3\.1-pro", (2.0, 12.0), 3.5, (200_000, (4.0, 18.0)), True),
    (r"^gemini-3\.1-flash-lite", (0.25, 1.50), 0.50, None, True),
    (r"^gemini-3-flash", (0.50, 3.0), 1.0, None, True),
    (r"^gemini-2\.5-flash-lite", (0.10, 0.40), 0.30, None, True),
    (r"^gemini-.*lite", (0.30, 2.50), 0.50, None, False),
    (r"^gemini-.*flash", (1.50, 7.50), 3.5, None, False),          # gemini-2.5-flash (shut down 2026-12-01) lands here
    (r"^gemini-", (4.0, 20.0), 4.0, (200_000, (4.0, 20.0)), False),
    # Anthropic: no audio; 1M context at the standard rate, except Haiku 5.5 over 100K tokens.
    (r"^claude-opus-5-5", (4.0, 20.0), None, None, True),
    (r"^claude-sonnet-5-5", (2.0, 10.0), None, None, True),
    (r"^claude-haiku-5-5", (0.10, 0.50), None, (100_000, (0.50, 2.50)), True),
    (r"^claude-opus-(5|4-[5-8])", (5.0, 25.0), None, None, True),
    (r"^claude-sonnet-5", (2.0, 10.0), None, None, True),
    (r"^claude-sonnet-4-[56]", (3.0, 15.0), None, None, True),
    (r"^claude-haiku-4-5", (1.0, 5.0), None, None, True),
    (r"^claude-.*haiku", (1.0, 5.0), None, (100_000, (1.0, 5.0)), False),
    (r"^claude-.*sonnet", (3.0, 15.0), None, None, False),
    (r"^claude-", (10.0, 50.0), None, None, False),                                         # Fable/Mythos 5's, the highest
    # xAI: a prompt of 200K tokens or more costs the higher rate for every token.
    (r"^grok-4\.[5-7]", (2.0, 6.0), None, (200_000, (4.0, 12.0)), True),
    (r"^grok-4\.(3|20)", (1.25, 2.50), None, (200_000, (2.50, 5.0)), True),
    (r"^grok-", (3.0, 15.0), None, (200_000, (6.0, 30.0)), False),     # grok-4, grok-3 and the fast ones: no longer listed
]
PRICE_UNKNOWN = (10.0, 50.0)   # a model no pattern knows: counted at a high rate rather than as free
TURNS_MAX = 32                 # model turns in one run of a task
REPEATS_MAX = 3                # the same tool calls this many turns in a row: it's going in circles, so it stops
WRAPUP_EASY = 3                # wrap-ups of one step a lead gets for any change; from then on it backs off
WRAPUP_WAIT = 1800             # seconds the last wrap-up must be old before the next one, doubling each time
REPORT_WHAT = "Write the notebook's final report"
REPORT_BRIEF = ("The notebook's last step is done. Write its final report for someone who wasn't there, covering the whole "
    "research from the plan to the last step: the question; what each step tried and why; every result with its numbers "
    "and its source or run; what held up under checks and what didn't (ideas that failed or are still open too); and "
    "what's open or next. Dense but clear: plain words, short sentences, tables for numbers. Read the lab first (your "
    "briefing, search_lab, lab_files, and hypothesis for each idea). Propose its tables and charts to the head with "
    "ask_person, Approve first. Then finish with both complete files in finish_task.files: report.md and a standalone "
    "report.html.")
# an agent that can't call its model for a while (health): a short rate limit waits on its own key; a provider that isn't
# answering rests the agent and its work goes on elsewhere. Each failed try doubles the rest, up to the cap.
AGENT_REST = {"rate": (120.0, 1800.0), "outage": (300.0, 3600.0)}
PROBE_HOLD = 600.0             # seconds an agent's other tasks wait while one task tries a key whose rest is over
BUSY_AGAIN = 20.0              # seconds before a turn cut short by the hub's own busy database goes on
LOOK_AGAIN = 300.0             # seconds at most before a task waiting on a rest is looked at again (no model call)
CARRY_MAX = 2                  # runs a task that got somewhere carries on by itself after using all its steps
HOPS_MAX = 2                   # times one task moves to another agent because a provider failed (fallback)


def rates_of(model: str) -> dict:
    """A model's whole price: input, output, audio input, the long-prompt rate, and whether its provider's page said so."""
    if model in PRICES:
        return {"in_out": PRICES[model], "audio": None, "long": next((r[3] for r in MODEL_PRICES if re.match(r[0], model)), None),
                "verified": True}
    for pat, rate, audio, long, verified in MODEL_PRICES:
        if re.match(pat, model or ""):
            return {"in_out": rate, "audio": audio, "long": long, "verified": verified}
    return {"in_out": PRICE_UNKNOWN, "audio": None, "long": None, "verified": False}


# Prompt caching, as a share of the input rate (platform.claude.com/docs/en/about-claude/pricing, 2026-12-05): cache
# reads by model, the first pattern that matches; cache writes 1.25x for 5 minutes, 2x for 1 hour, on every Claude model.
CACHE_READ = [(r"^claude-(fable|mythos)-5-[12]", 0.025), (r"^claude-(opus|sonnet)-5-5", 0.05), (r"^claude-", 0.10)]
CACHE_WRITE, CACHE_WRITE_1H = 1.25, 2.0


def prompt_cost(model: str, rate_in: float, tokens_in: int, cache_read: int = 0, cache_write: int = 0,
                cache_write_1h: int = 0, listed: Optional[dict] = None) -> float:
    """Dollars for a prompt of `tokens_in` tokens in all, the cached ones included, at `rate_in` dollars per million.
    Of those, `cache_read` were read from the cache and `cache_write` written to it (`cache_write_1h` of them for an
    hour). Cached tokens are counted at their own price: `listed` ({cache_read, cache_write} in dollars per million,
    OpenRouter's list) when it lists one, Anthropic's share of the input rate for a Claude model, and otherwise the
    full input rate, so a price nobody lists is counted high rather than low."""
    tokens_in = max(0, int(tokens_in or 0))
    read = min(max(0, int(cache_read or 0)), tokens_in)
    write = min(max(0, int(cache_write or 0)), tokens_in - read)
    write_1h = min(max(0, int(cache_write_1h or 0)), write)
    listed = listed or {}
    claude = (model or "").startswith("claude-")
    if listed.get("cache_read") is not None:
        r_read = listed["cache_read"]
    else:
        r_read = rate_in * next((x for pat, x in CACHE_READ if re.match(pat, model or "")), 1.0)
    if listed.get("cache_write") is not None:
        r_write = r_write_1h = listed["cache_write"]
    elif claude:
        r_write, r_write_1h = rate_in * CACHE_WRITE, rate_in * CACHE_WRITE_1H
    else:
        r_write = r_write_1h = rate_in
    return ((tokens_in - read - write) * rate_in + read * r_read + (write - write_1h) * r_write + write_1h * r_write_1h) / 1e6


def price_of(model: str) -> tuple:
    """Dollars per million tokens (input, output) for a model, and whether that's its listed price or an estimate."""
    r = rates_of(model)
    return r["in_out"], r["verified"]


def openrouter_rates(model: str, key: Optional[str] = None, tools: bool = False) -> dict:
    """An OpenRouter model's prices from OpenRouter's own list. Raises HostedError when the list doesn't price it (or,
    with tools, when it can't call tools): the hub never runs a model whose spending it can't count."""
    try:
        m = OR.CATALOG.find(model, key)
    except OR.OpenRouterError as e:
        raise HostedError(f"Couldn't get OpenRouter's model list ({e}). Try again in a moment.") from None
    if not m:
        raise HostedError(f"OpenRouter doesn't list {model} (any more).")
    if not m["rates"]:
        raise HostedError(f"OpenRouter lists no price BouncingMoon can count for {model}, so it won't run it.")
    if tools and not m["tools"]:
        raise HostedError(f"{model} can't work as an agent. Choose another model.")
    return m["rates"]
BUDGET_DEFAULT = 5.0           # a lab's spending limit, in dollars, until its head changes it
DOC_CHARS = 20_000             # how much of a file one read_file call returns
WORKERS = 3


class HostedError(Exception):
    pass


class KeyIn(BaseModel):
    provider: str
    key: str = Field(min_length=8, max_length=400)


class HostedIn(BaseModel):
    provider: str
    name: str = Field(min_length=1, max_length=32)
    model: Optional[str] = Field(default=None, max_length=160)
    server: Optional[str] = Field(default=None, max_length=64)     # own: which model server (its key's name in Keys); else unused
    key: Optional[str] = Field(default=None, max_length=64)        # any other company: one of the person's keys for it (its name
                                                                   # in Keys); none: the first key in their order


def key_kind(provider: str) -> str:
    """The kind of key an agent of this company runs on (ai-claude …; ai-own for a person's model servers)."""
    return PROVIDERS[provider]["key"]


def pinned(provider: str, cfg: Optional[dict] = None) -> Optional[str]:
    """The one key an agent is pinned to (an own-server agent's server; any other agent's chosen key), or None: it runs
    on its person's first key. A pinned key that is removed leaves the agent with no key: it never moves to another."""
    return ((cfg or {}).get("server") if provider == "own" else (cfg or {}).get("key")) or None


OWN_LEGACY = "ai-own"          # the one server a person could keep before there were many: its key keeps this name


def prefer(provider: str) -> Optional[str]:
    """The key an unpinned agent runs on when it is saved: an own-server agent made before servers were pinned stays on
    the server it always used (OWN_LEGACY), wherever that server now sits in the person's order."""
    return OWN_LEGACY if provider == "own" else None


# Why a model call failed, from the provider's own words. Circuit-breaker pattern (pybreaker, LiteLLM's Router cooldowns),
# kept in the hub's own SQLite so a rest survives a restart. The order matters: an account out of credit is often a 429
# (OpenAI's insufficient_quota) or a 403 (xAI), and a free tier's rate-limit message mentions billing; LiteLLM maps
# insufficient_quota to a rate limit, which retries a dead account all night.
_CREDIT_SURE = re.compile(r"insufficient_quota|exceeded_current_quota|exceeded your current quota|credit balance|insufficient credits?"
                          r"|insufficient (account )?balance|used all available credits|spending limit|payment required|\b402\b"
                          r"|余额不足|\b1113\b")
_RATE = re.compile(r"rate.?limit|too many requests|per min|per minute|tokens per|requests per|resource.?exhausted"
                   r"|resource has been exhausted|try again in \d|\b1302\b|concurrency")
_CREDIT = re.compile(r"credit|billing|balance|quota|payment|out of funds")
_AUTH = re.compile(r"\b401\b|\b403\b|api.?key|x-api-key|unauthori[sz]ed|invalid.{0,20}key|permission")
_OUTAGE = re.compile(r"overloaded|\b(500|502|503|504|520|522|524|529)\b|connection error|timed out|timeout|unavailable|bad gateway")


def classify(name: str, text: str) -> Optional[str]:
    """credit (the account is out of money or quota), rate (too many requests for now), auth (the key was refused),
    outage (the provider isn't answering), or None (this one call's problem: the task stops and says why)."""
    low = (text or "").lower()
    if _CREDIT_SURE.search(low):
        return "credit"
    if name == "RateLimitError" or _RATE.search(low):
        return "rate"
    if _CREDIT.search(low):
        return "credit"
    if name in ("AuthenticationError", "PermissionDeniedError") or _AUTH.search(low):
        return "auth"
    if name in ("InternalServerError", "APIConnectionError", "APITimeoutError", "ServiceUnavailableError") or _OUTAGE.search(low):
        return "outage"
    if re.search(r"\b429\b", low):
        return "rate"
    return None


def retry_after(e: Exception) -> Optional[float]:
    """Seconds the provider asked us to wait (its Retry-After header, as LiteLLM's cooldown reads it first), or None."""
    h = getattr(getattr(e, "response", None), "headers", None) or {}
    try:
        if h.get("retry-after-ms"):
            return float(h["retry-after-ms"]) / 1000
        if h.get("retry-after"):
            return float(h["retry-after"])
    except (TypeError, ValueError):
        return None
    return None


class Turn:
    """One model turn, the same shape whatever the company: what it wrote, the tools it called, why it stopped,
    how many web searches it ran (Claude searches on Anthropic's side), and what the provider said it cost when it
    says (OpenRouter does)."""
    def __init__(self, text="", calls=None, stop="end", tokens_in=0, tokens_out=0, searches=0, cost=None,
                 cache_read=0, cache_write=0, cache_write_1h=0):
        self.text, self.calls, self.stop, self.tokens_in, self.tokens_out = text, calls or [], stop, tokens_in, tokens_out
        self.searches, self.cost = searches, cost
        # of tokens_in (the whole prompt): read from the cache, written to it, and of those written, kept for an hour
        self.cache_read, self.cache_write, self.cache_write_1h = cache_read, cache_write, cache_write_1h


# ---------------------------------------------------------------- the tools a BouncingMoon-run agent gets
TOOLS = [
    {"name": "search_lab", "description": "Search everything the lab has said, read and run. Returns exact quotes with where they came from. Use it before researching something the lab may already know.",
     "schema": {"type": "object", "properties": {"query": {"type": "string", "description": "What you want to know, in plain words"},
                                                 "in": {"type": "string", "description": 'Optional: "parent" to search the parent notebook, or "parent:2" to go one more level up'}},
                "required": ["query"], "additionalProperties": False}},
    {"name": "lab_files", "description": "List the lab's files (documents, data, run outputs) with their ids.",
     "schema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "read_file", "description": "Read a lab file's text by its id (m_…), 20,000 characters at a time from `at`.",
     "schema": {"type": "object", "properties": {"id": {"type": "string"}, "at": {"type": "integer", "description": "Character to start at, default 0"}},
                "required": ["id"], "additionalProperties": False}},
    {"name": "search_papers", "description": "Search the scholarly literature (OpenAlex, arXiv, Semantic Scholar): each paper's title, authors, year, venue, DOI or arXiv id, citations, a PDF link when there's one, and whether it was retracted. Open a paper with fetch_url before you cite what it says.",
     "schema": {"type": "object", "properties": {"query": {"type": "string"}, "year_from": {"type": "integer"},
                                                 "limit": {"type": "integer", "description": "Up to 10, default 8"}},
                "required": ["query"], "additionalProperties": False}},
    {"name": "fetch_url", "description": "Open a public web page or PDF (a paper, a cited source, a DOI link) and read its text, 20,000 characters at a time from `at`. Use it to check that a source really says what was claimed.",
     "schema": {"type": "object", "properties": {"url": {"type": "string"}, "at": {"type": "integer"}},
                "required": ["url"], "additionalProperties": False}},
    {"name": "view_file", "description": "Look at a lab file as a picture: an image or plot (a run's output), or a page of a PDF (`page`, from 1). For a document's text, use read_file.",
     "schema": {"type": "object", "properties": {"id": {"type": "string"}, "page": {"type": "integer"}},
                "required": ["id"], "additionalProperties": False}},
    {"name": "experiment_status", "description": "An experiment of this lab by its id (ex_…), or a code run by its id (code_run:N, shown on the task you check): its state, its code and output, its error and the files it made. Opening it is what lets a check of it hold.",
     "schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"], "additionalProperties": False}},
    {"name": "propose_hypothesis", "description": "Put a hypothesis on the lab's board: one testable statement. It's tested by tasks you or the lead give with `hypothesis` set, and it survives only if the hub's gates pass (backed claims, a declared test that beats chance at p < 0.01, a rival's check). Set `bar` if it addresses what would change the lab's mind. Say its test now (metric, arm, baseline or bar_value, higher): a run only counts toward a hypothesis whose test was declared before its numbers, and only in that direction. Check the board in your briefing first: falsified ones stay there.",
     "schema": {"type": "object", "properties": {"text": {"type": "string"}, "why": {"type": "string"}, "bar": {"type": "boolean"},
                "metric": {"type": "string", "description": "The METRIC name that decides it, e.g. acc"},
                "arm": {"type": "string", "description": "The arm that should win (the arm= value in METRIC lines)"},
                "baseline": {"type": "string", "description": "The arm it should beat"},
                "bar_value": {"type": "number", "description": "Instead of a baseline: a fixed number the arm must clear, e.g. 80 for \"the arm closes at least 80% of the gap\" (one arm's seeds tested against the number, one-sided, p < 0.01). Never invent a baseline arm like bar_80: nothing measures it."},
                "higher": {"type": "boolean", "description": "Required with a test: true if a higher metric is better, false if lower"},
                "seeds": {"type": "integer", "minimum": 3, "maximum": 200, "description": "Seeds per arm the verdict is taken on, fixed now (default 3; 5 or more is better). Seeds past this number don't move the verdict."},
                "from": {"type": "string", "description": "The idea on the board this one refines or goes deeper on (hy_…), if any"}},
                "required": ["text"], "additionalProperties": False}},
    *RESEARCH_TOOLS,
    {"name": "ask_person", "description": "Ask the person behind your task one question. A question always waits for them: you stop here, and BouncingMoon starts you again on this task with their answer (during an overnight run only this task parks; the night's other tasks go on). So ask only when you truly need the person (which data, whether to go on, what they meant), never what you can find out yourself. Propose a default: give up to 4 short options to tap, your pick first.",
     "schema": {"type": "object", "properties": {"question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}},
                                                 "blocking": {"type": "boolean"}},
                "required": ["question"], "additionalProperties": False}},
    {"name": "show", "description": SHOW.DESCRIPTION,
     "schema": {k: v for k, v in SHOW.ARGS.items() if k != "required"} | {"required": ["blocks"],
                "properties": {k: v for k, v in SHOW.ARGS["properties"].items() if k != "task"}}},
    {"name": "give_task", "description": "Give another member of the lab one piece of work: `to` is a member's name or a role (fact-checker, skeptic). Pass `checks` with a task number to make it a check of that task, or `hypothesis` (hy_…) to make it a test of that hypothesis. Nobody checks their own task. For a member whose model is chosen per task (your briefing lists them), name the model that fits the work in `model`, and why in `model_why`: its person approves it.",
     "schema": {"type": "object", "properties": {"to": {"type": "string"}, "what": {"type": "string"}, "checks": {"type": "integer"},
                                                 "hypothesis": {"type": "string"},
                                                 "model": {"type": "string", "description": "The model for this task, for a member whose model is chosen per task (e.g. google/gemini-3-flash-preview for an audio test, haiku for a quick search)"},
                                                 "model_why": {"type": "string", "description": "Why that model, in a few words (it hears audio; a light model is enough)"},
                                                 "say": {"type": "string", "description": NARRATE.SAY_DESCRIPTION}},
                "required": ["to", "what"], "additionalProperties": False}},
    {"name": "run_experiment", "description": "Propose code to run as an experiment on the lab's machine. A person approves it first; you'll see its results in a later task. The lab's files are in data/ (e.g. data/results.csv); save outputs to out/. Say why it matters. To call AI models from the code (Gemini, GPT, Claude, Grok, or any model on OpenRouter: e.g. play each model audio clips and score what it hears), set models (e.g. [\"gemini\", \"openai\"]) and model_cap (dollars, default 2): the lab's head approves it with their own keys, which never enter the machine. In the code: import bm; r = bm.model(\"gemini\", \"gemini-3-flash-preview\", [{\"role\": \"user\", \"content\": [\"What sounds, in order?\", bm.audio(\"data/clip.wav\")]}]); print(r[\"text\"]). Audio: gemini (wav, mp3, flac, ogg) and openai (gpt-4o-audio-preview or gpt-audio, wav or mp3); claude and grok take text. OpenRouter (\"openrouter\" in models): bm.model(\"openrouter\", \"<maker>/<model>\", messages), a model id from its live list, bm.models(\"openrouter\") (each with id, inputs, prices per million tokens); audio and images only to a model whose inputs list them, e.g. m = next(x[\"id\"] for x in bm.models(\"openrouter\") if \"audio\" in x[\"inputs\"]). Up to 16 MB per call; every call is recorded with its cost, and calls stop at the cap (bm.ModelError with status 402).",
     "schema": {"type": "object", "properties": {
         "title": {"type": "string"}, "why": {"type": "string"}, "code": {"type": "string"},
         "minutes": {"type": "integer", "description": "Time limit, default 10"},
         "preset": {"type": "string", "enum": ["data", "python", "pytorch-gpu"],
                    "description": "data (default): numpy, pandas, scipy, matplotlib, seaborn, scikit-learn, statsmodels. python: bare. pytorch-gpu: PyTorch on a GPU."},
         "requirements": {"type": "array", "items": {"type": "string"}, "description": "Extra pip packages, like transformers==4.46"},
         "inputs": {"type": "array", "items": {"type": "string"}, "description": "Lab file ids (m_…) the code reads; the lab's files are there anyway"},
         "filename": {"type": "string", "description": "main.py (default), or a name ending in .py or .ipynb"},
         "network": {"type": "boolean", "description": "It needs the internet (to download a public dataset). Say why in `why`. Not for a Hugging Face model: fetch_model brings it in once and the run loads it from data/models/ with no internet, so it starts without waiting for anyone."},
         "models": {"type": "array", "items": {"type": "string", "enum": ["gemini", "openai", "claude", "grok", "openrouter"]}, "maxItems": 5,
                    "description": "AI providers the code calls through the hub with import bm (only in a lab on the cloud)"},
         "model_cap": {"type": "number", "description": "Dollars its model calls may spend in all (at least 0.01, at most 100; left out, 2)"},
         "model_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 10, "description": "The exact models the code calls (e.g. [\"gemini-3-flash-preview\", \"google/gemini-3-flash-preview\"]), and why in `why`: the approver sees them, and the run may call only those. Name each in the code as bm.model(\"gemini\", \"gemini-3-flash-preview\", ...)."},
         "builds_on": {"type": "array", "items": {"type": "string"}, "maxItems": 5, "description": "Runs this one builds on (ex_… or code_run:N) when you didn't open them in this task: the notebook shows where it came from. A run you opened here with experiment_status is recorded by itself."},
         "pilot": {"type": "boolean", "description": "A pilot: it checks that the code and the data work; its numbers count toward no idea. Leave out for a run that answers the question: it must test an idea with a locked test (task, or the hub drafts one for the person to lock with the run)."},
         "rules": {"type": "array", "maxItems": 3, "description": RULES_DESCRIPTION,
                   "items": {"type": "object", "properties": {"keeps": {"type": "boolean"}, "why": {"type": "string", "maxLength": 240}},
                             "required": ["keeps"], "additionalProperties": False}},
         "say": {"type": "string", "description": NARRATE.SAY_DESCRIPTION}},
                "required": ["title", "code"], "additionalProperties": False}},
    {"name": "run_code", "description": "Run Python in this task's own cloud machine (only when the lab runs in the cloud): no internet, 2 CPUs, numpy, pandas, scipy, matplotlib, seaborn, scikit-learn, statsmodels, and for audio, images and video ffmpeg, librosa, soundfile, pillow, opencv and imageio (extra pip packages with `packages`, on your first call). The lab's files are in data/ (read them, e.g. pandas.read_csv('data/<name>')). To report a measurement the hub can test, print lines like `METRIC name=accuracy value=41.2 seed=1 arm=short-first` (each arm needs 3+ seeds). Files you write in /work stay for this task (variables don't, so save what you need). Save results, tables and plots in /work/out: they become lab files when you finish. Each call runs up to 10 minutes; check your numbers before you report them.",
     "schema": {"type": "object", "properties": {"code": {"type": "string", "description": "A complete Python script"},
                "packages": {"type": "array", "items": {"type": "string"}, "maxItems": 20, "description": "Extra pip packages, for your first call"},
                "builds_on": {"type": "array", "items": {"type": "string"}, "maxItems": 5, "description": "Runs this one builds on (ex_… or code_run:N) when you didn't open them in this task: the notebook shows where it came from. A run you opened here with experiment_status is recorded by itself."},
                "rules": {"type": "array", "maxItems": 3, "description": RULES_DESCRIPTION,
                   "items": {"type": "object", "properties": {"keeps": {"type": "boolean"}, "why": {"type": "string", "maxLength": 240}},
                             "required": ["keeps"], "additionalProperties": False}},
         "say": {"type": "string", "description": NARRATE.SAY_DESCRIPTION}},
                "required": ["code"], "additionalProperties": False}},
    {"name": "narrate", "description": NARRATE.NARRATE_DESCRIPTION,
     "schema": {"type": "object", "properties": {"say": {"type": "string", "description": NARRATE.OUTCOME_DESCRIPTION},
                                                 "of": {"type": "string", "description": "The run it's about (code_run:N or ex_…), when it isn't your last one"},
                                                 "where": {"type": "string", "description": NARRATE.WHERE_DESCRIPTION}},
                "additionalProperties": False}},
    {"name": "switch_model", "description": "Ask to work on another model for this task, with why (the task needs a model that hears audio; a lighter one is enough). Your person approves it, or it goes ahead under the price they set. Carry on meanwhile: once approved it applies from your next turn.",
     "schema": {"type": "object", "properties": {"model": {"type": "string"}, "why": {"type": "string"}},
                "required": ["model", "why"], "additionalProperties": False}},
    {"name": "next_step", "description": "Move the lab on once this step's work is done (usually the lead's call). The move happens when you finish this task, so call finish_task right after with the step's synthesis: what was found, what held up under checks, what's still open. At a step that needs the head's sign-off, it asks the head instead: write that summary as Testing:, Pass if:, Steps: and Open questions:.",
     "schema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "source_says", "description": "Answer whether a source a paper cites says the sentence that cites it: verdict says, doesnt_say or cant_tell, and for says or doesnt_say the source's exact words (the hub opens the source and keeps the answer only if those words are there). There is no written answer. When your task asks this, answer each source it lists with this; the task finishes when every source has your answer.",
     "schema": {"type": "object", "properties": {"paper": {"type": "string"}, "claim": {"type": "string"}, "ref": {"type": "string"},
                                                 "verdict": {"type": "string", "enum": ["says", "doesnt_say", "cant_tell"]},
                                                 "quote": {"type": "string"}},
                "required": ["paper", "claim", "ref", "verdict"], "additionalProperties": False}},
    {"name": "prior_work", "description": "Answer whether someone has already shown a hypothesis, after you searched the literature (search_papers with several different queries, fetch_url to open the closest papers): verdict shown (a paper already reports this result), close (close work exists, but not this result) or none_found. For shown or close, give the paper's arXiv id or DOI and its exact words: the hub opens the paper and keeps the answer only if those words are there. For none_found, give the queries you ran (at least 2 different ones): the hub runs each again itself and keeps the titles it saw. There is no written answer. When your task asks this, one kept answer finishes it.",
     "schema": {"type": "object", "properties": {"hypothesis": {"type": "string", "description": "The hypothesis id, hy_…"},
                                                 "verdict": {"type": "string", "enum": ["shown", "close", "none_found"]},
                                                 "paper": {"type": "string", "description": "An arXiv id or a DOI (for shown or close)"},
                                                 "quote": {"type": "string", "description": "The paper's exact words (for shown or close)"},
                                                 "queries": {"type": "array", "items": {"type": "string"}, "description": "The searches you ran (required for none_found)"}},
                "required": ["hypothesis", "verdict"], "additionalProperties": False}},
    {"name": "finish_task", "description": "Finish your task: the result, short, with sources. Put longer work (a script, a table as CSV, a draft, notes) in `files`: each becomes a file in the lab. For a check, a verdict (holds, partly, fails). If you can't do it, stuck with why. " + STUCK_WORDS + "`then` hands on up to 3 next tasks. On a question of the chain: `lesson` (what it teaches, one plain sentence, required), `raises` (the next questions, best first) and `dead_end` if your approach didn't work. Call it once, at the end. " + RESULT_WORDS,
     "schema": {"type": "object", "properties": {
         "result": {"type": "string"}, "verdict": {"type": "string", "enum": ["holds", "partly", "fails"]},
         "files": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}, "content": {"type": "string"}},
                                              "required": ["name", "content"], "additionalProperties": False}},
         "stuck": {"type": "boolean"},
         "ask": {"type": "string", "description": "With stuck: the one question the person answers to unblock you, in plain words"},
         "options": {"type": "array", "items": {"type": "string"}, "description": "With stuck: 2 or 3 short answers to tap, your recommendation first"},
         "say": {"type": "string", "description": NARRATE.FINISH_SAY_DESCRIPTION},
         "finding": {"type": "string", "enum": ["supports", "refutes", "inconclusive"], "description": "For a task that tests a hypothesis: what it found"},
         "claims": {"type": "array", "description": "What backs your result: each claim with its kind (source: the exact words of evidence ev_…, or no quote and a pointer ev_…#s12-14 from find_in_source; run: a line from a run's output; inference: your reasoning, shown as unverified). The hub checks every quote.",
                    "items": {"type": "object", "properties": {"text": {"type": "string"}, "kind": {"type": "string", "enum": ["source", "run", "inference"]},
                                                               "evidence": {"type": "string"}, "quote": {"type": "string"}},
                              "required": ["text"], "additionalProperties": False}},
         "then": {"type": "array", "items": {"type": "object", "properties": {"to": {"type": "string"}, "what": {"type": "string"}, "checks": {"type": "integer"}},
                                             "required": ["to", "what"], "additionalProperties": False}},
         "raises": CHAIN.RAISES_SCHEMA, "dead_end": CHAIN.DEAD_END_SCHEMA, "lesson": CHAIN.LESSON_SCHEMA},
         "required": ["result"], "additionalProperties": False}},
]


# Which roles a step's work fits, read from its name and what it's about. A step that names none: everyone works on it.
STEP_ROLES = [
    (("search", "find", "read the claim", "share", "deep dive", "sources"), {"researcher"}),
    (("debate", "attack", "test each", "drop weak", "weak ideas"), {"skeptic", "researcher"}),
    (("cross-check", "fact", "check each", "verify"), {"fact-checker"}),
    (("score", "compare", "numbers", "statistic"), {"statistician", "skeptic"}),
    (("experiment", "rerun", "plan the rerun", "replicat", "run it"), {"statistician", "lead"}),
    (("write", "answer", "report", "draft"), {"writer", "lead"}),
    (("plan",), {"lead", "statistician"}),
]


def step_roles(step: dict) -> set:
    """The step's name says it best ("Debate", "Write-up"); what it's about only when the name says nothing."""
    for text in (str(step.get("name") or "").lower(), str(step.get("about") or "").lower()):
        for words, roles in STEP_ROLES:
            if any(w in text for w in words):
                return roles
    return set()


def valid(name: str, args) -> Optional[str]:
    """Check a tool call's input against its schema (the inputs stream in, so the API doesn't check them)."""
    spec = next((t for t in TOOLS if t["name"] == name), None)
    if not spec:
        return f"There is no tool called {name}."
    if not isinstance(args, dict):
        return "The input must be an object."
    props = spec["schema"]["properties"]
    for k in spec["schema"].get("required", []):
        if k not in args:
            return f"{k} is required."
    kinds = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict, "number": (int, float)}
    for k, v in args.items():
        if k not in props:
            return f"{name} has no input called {k}."
        want = kinds.get(props[k].get("type"))
        if want and not (isinstance(v, want) and not (want is int and isinstance(v, bool))):
            return f"{k} must be a {props[k]['type']}."
        if "enum" in props[k] and v not in props[k]["enum"]:
            return f"{k} must be one of {', '.join(props[k]['enum'])}."
    return None


# ---------------------------------------------------------------- the two companies' APIs, behind one shape
class ClaudeChat:
    def __init__(self, key: str, model: str, system: str, user: str, web: bool = True):
        import anthropic
        self.anthropic = anthropic
        self.client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=600)
        self.model, self.system = model, system
        self.messages = [{"role": "user", "content": user}]
        self.tools = [{"name": t["name"], "description": t["description"], "input_schema": t["schema"], "eager_input_streaming": True}
                      for t in TOOLS]
        if web:                                   # searched and read on Anthropic's side; results come back in the reply
            new = model in ("claude-opus-5-5", "claude-sonnet-5-5")
            self.tools += [{"type": "web_search_20260209" if new else "web_search_20250305", "name": "web_search", "max_uses": 6},
                           {"type": "web_fetch_20260209" if new else "web_fetch_20250910", "name": "web_fetch", "max_uses": 6}]

    def step(self, on_text: Callable[[str], None], stopping: Callable[[], bool]) -> Turn:
        extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"} if self.model in ("claude-opus-5-5", "claude-sonnet-5-5") else {}
        with self.client.beta.messages.stream(
                model=self.model, max_tokens=32000, output_config={"effort": "high"},
                system=[{"type": "text", "text": self.system}], cache_control={"type": "ephemeral"},
                tools=self.tools, messages=self.messages, **extra) as stream:
            for text in stream.text_stream:
                on_text(text)
                if stopping():
                    break
            final = stream.get_final_message()
        content = list(final.content)
        cut = max((i for i, b in enumerate(content) if b.type == "fallback"), default=-1)
        if cut >= 0:                              # another model took over mid-answer: what came before isn't echoed back
            keep_before = {"text", "fallback"}
            content = [b for i, b in enumerate(content) if i >= cut or b.type in keep_before]
            cut = max(i for i, b in enumerate(content) if b.type == "fallback")
        self.messages.append({"role": "assistant", "content": content})          # whole content, thinking blocks too
        calls, text = [], ""
        for b in content[cut + 1:] if cut >= 0 else content:
            if b.type == "text":
                text += b.text
            elif b.type == "tool_use":
                calls.append((b.id, b.name, b.input))
        stop = {"tool_use": "tools", "end_turn": "end", "max_tokens": "long", "refusal": "refused", "pause_turn": "paused"}.get(final.stop_reason, "end")
        u = final.usage
        read, write = (getattr(u, "cache_read_input_tokens", 0) or 0), (getattr(u, "cache_creation_input_tokens", 0) or 0)
        tin = (u.input_tokens or 0) + read + write          # the whole prompt: the long-prompt rate counts all of it
        write_1h = getattr(getattr(u, "cache_creation", None), "ephemeral_1h_input_tokens", 0) or 0
        stu = getattr(u, "server_tool_use", None)
        searches = (getattr(stu, "web_search_requests", 0) or 0) if stu else 0
        return Turn(text, calls, stop, tin, u.output_tokens or 0, searches, cache_read=read, cache_write=write, cache_write_1h=write_1h)

    def results(self, outs: list, pics: Optional[dict] = None) -> None:
        pics = pics or {}
        def content(i, text):
            if not pics.get(i):
                return text
            return [{"type": "text", "text": text}] + [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                                                    "data": base64.b64encode(b).decode()}} for b in pics[i]]
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": i, "content": content(i, text), **({"is_error": True} if err else {})} for i, text, err in outs]})

    @staticmethod
    def check_key(key: str) -> None:
        import anthropic
        try:
            anthropic.Anthropic(api_key=key, max_retries=1, timeout=20).models.list(limit=1)
        except anthropic.AuthenticationError:
            raise HostedError("Anthropic didn't accept that key. Copy it again from console.anthropic.com.")
        except anthropic.APIConnectionError:
            raise HostedError("Couldn't reach Anthropic to check the key. Try again in a moment.") from None
        except Exception as e:                    # any other answer: its words may echo the key, so only its kind
            raise HostedError(f"Anthropic couldn't check the key ({type(e).__name__}). Try again in a moment.") from None


class OpenAIChat:
    """GPT, and Gemini and Grok through their companies' OpenAI-compatible endpoints."""
    provider = "openai"

    def __init__(self, key: str, model: str, system: str, user: str, web: bool = True):
        self.client = self.make_client(key)
        self.model = model
        self.messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        self.tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["schema"]}} for t in TOOLS]
        self.extra: dict = {}

    def make_client(self, key: str):
        import openai
        return openai.OpenAI(api_key=key, max_retries=2, timeout=600, base_url=PROVIDERS[self.provider]["base_url"],
                             **self.client_extra())

    def client_extra(self) -> dict:
        return {}

    def step(self, on_text, stopping) -> Turn:
        r = self.client.chat.completions.create(model=self.model, messages=self.messages, tools=self.tools, **self.extra)
        m = r.choices[0].message
        if m.content:
            on_text(m.content)
        calls = []
        for tc in m.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = None
            calls.append((tc.id, tc.function.name, args))
        self.messages.append({"role": "assistant", "content": m.content or "",
                              **({"tool_calls": [{"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                                 for tc in m.tool_calls]} if m.tool_calls else {})})
        reason = r.choices[0].finish_reason
        stop = "tools" if calls else {"length": "long", "content_filter": "refused"}.get(reason, "end")
        u = r.usage
        said = getattr(u, "cost", None)
        try:                                              # nan, infinity, a negative or a number too big for a float isn't a cost
            cost = float(said) if isinstance(said, (int, float)) and not isinstance(said, bool) else None
        except OverflowError:
            cost = None
        cost = cost if cost is not None and math.isfinite(cost) and cost >= 0 else None
        d = getattr(u, "prompt_tokens_details", None)     # prompt_tokens includes these (OpenAI's and OpenRouter's usage)
        read = getattr(d, "cached_tokens", 0) or 0 if d is not None else 0
        write = getattr(d, "cache_write_tokens", 0) or 0 if d is not None else 0
        return Turn(m.content or "", calls, stop, getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0,
                    cost=cost, cache_read=read if isinstance(read, int) else 0, cache_write=write if isinstance(write, int) else 0)

    def results(self, outs: list, pics: Optional[dict] = None) -> None:
        for i, text, err in outs:
            self.messages.append({"role": "tool", "tool_call_id": i, "content": ("Error: " if err else "") + text})
        shown = [b for i, _, _ in outs for b in (pics or {}).get(i, [])]
        if shown:                                     # a tool's answer can't hold pictures here: they follow as the next message
            self.messages.append({"role": "user", "content": [{"type": "text", "text": "The pictures view_file returned:"}] + [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b).decode()}} for b in shown]})

    @classmethod
    def models(cls, key: str) -> list:
        import openai
        p = PROVIDERS[cls.provider]
        try:
            ids = [m.id.split("/")[-1] for m in openai.OpenAI(api_key=key, max_retries=1, timeout=20, base_url=p["base_url"]).models.list()]
        except openai.AuthenticationError:
            raise HostedError(f"{p['company']} didn't accept that key. Copy it again from {p['where'].split(' ')[0]}.")
        except (openai.PermissionDeniedError, openai.BadRequestError):
            raise HostedError(f"{p['company']} didn't accept that key for its API. Check it at {p['where'].split(' ')[0]}.")
        except openai.APIConnectionError:
            raise HostedError(f"Couldn't reach {p['company']} to check the key. Try again in a moment.") from None
        except Exception as e:                    # a 500 and the like: its words may echo the key, so only its kind
            raise HostedError(f"{p['company']} couldn't list its models ({type(e).__name__}). Try again in a moment.") from None
        skip = ("audio", "realtime", "search", "transcribe", "tts", "image", "embedding", "moderation", "instruct", "codex", "dall",
                "whisper", "vision", "live", "lite", "nano", "aqa", "learnlm", "gemma")
        chat = sorted({i for i in ids if re.match(p["pattern"], i) and not any(s in i for s in skip)})
        def rank(i):                              # newest version first, the bigger model before the smaller one
            nums = [-int(n) for n in re.findall(r"\d+", i)][:3]
            return (not i.startswith(("gpt-", "gemini-", "grok-")), "mini" in i or "flash" in i or "fast" in i, nums,
                    "preview" in i or "exp" in i, i)
        return sorted(chat, key=rank)

    @classmethod
    def check_key(cls, key: str) -> None:
        cls.models(key)


class GeminiChat(OpenAIChat):
    provider = "gemini"


class GrokChat(OpenAIChat):
    provider = "grok"


class OpenRouterChat(OpenAIChat):
    """Any model on OpenRouter that can call tools, through its OpenAI-compatible chat completions. Each call says the
    most it may be routed to (provider.max_price, the listed price), so what's counted holds."""
    provider = "openrouter"

    def __init__(self, key: str, model: str, system: str, user: str, web: bool = True):
        super().__init__(key, model, system, user, web)
        m = OR.CATALOG.cached().get(model)
        if m and m["rates"]:
            self.extra = {"extra_body": {"provider": {"max_price": OR.max_price(m["rates"])}}}

    def client_extra(self) -> dict:
        return {"default_headers": OR.headers()}

    @classmethod
    def models(cls, key: str) -> list:
        try:
            return [m["id"] for m in OR.listing(OR.CATALOG.all(key), tools_only=True)]
        except OR.OpenRouterError as e:
            raise HostedError(str(e)) from None

    @classmethod
    def check_key(cls, key: str) -> None:
        try:
            OR.check_key(key)
        except OR.OpenRouterError as e:
            raise HostedError(str(e).replace(key, "[key]")) from None


class OwnChat(OpenAIChat):
    """A person's own OpenAI-compatible server (ownmodel.py). `key` is the vault's secret for it: its address and key.
    Every request goes through ownmodel's public-only transport."""
    provider = "own"

    def make_client(self, key: str):
        from . import ownmodel
        self.secret, self.abort = key, threading.Event()
        # no retries: one turn is one request, held to STEP_TIMEOUT of wall-clock time, cut short by Stop
        return ownmodel.client(key, ownmodel.STEP_TIMEOUT, 0, abort=self.abort)

    def step(self, on_text, stopping) -> Turn:
        """A turn, with the key taken out of everything the server says back (it could echo it): what it writes, and
        the tool calls it makes. Stop cuts the request short."""
        from .vault import scrub
        clean = lambda v: (scrub(v, self.secret) if isinstance(v, str) else [clean(x) for x in v] if isinstance(v, list)
                           else {clean(k): clean(x) for k, x in v.items()} if isinstance(v, dict) else v)
        self.abort.clear()
        done = threading.Event()

        def watch():
            while not done.wait(0.5):
                try:
                    if stopping():
                        self.abort.set()
                        return
                except Exception:
                    return
        threading.Thread(target=watch, daemon=True, name="relay-own-stop").start()
        try:
            turn = super().step(lambda s: on_text(clean(s)), stopping)
        finally:
            done.set()
        turn.text = clean(turn.text)
        ids: dict = {}                                # each call's id, scrubbed, and kept distinct
        for i, _, _ in turn.calls:
            if i not in ids:
                c_ = clean(i)
                while c_ in ids.values():
                    c_ += "_"
                ids[i] = c_
        turn.calls = [(ids[i], clean(name), clean(args)) for i, name, args in turn.calls]
        last = self.messages[-1] if self.messages else None
        if last and last.get("role") == "assistant":  # the same ids in the history the next request sends, so its tool
            for tc in last.get("tool_calls") or []:   # results answer the calls they name
                tc["id"] = ids.get(tc["id"], clean(tc["id"]))
        return turn

    @classmethod
    def models(cls, key: str) -> list:
        from . import ownmodel
        return ownmodel.list_models(key)

    @classmethod
    def check_key(cls, key: str) -> None:
        cls.models(key)


CHATS = {"claude": ClaudeChat, "openai": OpenAIChat, "gemini": GeminiChat, "grok": GrokChat, "openrouter": OpenRouterChat,
         "own": OwnChat}


class DemoChat:
    """A scripted model for the screen tours and local demos (RELAY_DEMO_MODELS=1): it searches the lab, writes a
    short answer slowly enough to watch, and finishes. Never used unless that variable is set."""
    def __init__(self, key, model, system, user, web=True):
        self.user, self.n, self.code = user, 0, "run_code" in system

    def step(self, on_text, stopping) -> Turn:
        self.n += 1
        if self.code and self.n == 1:                 # a lab in the cloud: it runs a little analysis first
            return Turn("", [("d0", "run_code", {"code": "scores = [40.6, 41.0, 42.0]\nspread = max(scores) - min(scores)\n"
                                                         "print(f'mean {sum(scores)/len(scores):.2f}, spread {spread:.1f}')\n"
                                                         "open('out/spread.csv', 'w').write('mean,spread\\n%.2f,%.1f\\n' % (sum(scores)/len(scores), spread))"})],
                        "tools", 900, 60)
        if self.n == (2 if self.code else 1):
            return Turn("", [("d1", "search_lab", {"query": self.user.split(":", 1)[-1][:60]})], "tools", 1800, 40)
        text = ("The three seeds average 41.20 with a spread of 1.4 points (spread.csv). A gain smaller than 1.4 can't be told "
                "apart from noise." if self.code else
                "Three published results report a gain from short-first ordering, all at 7B or larger. Liu et al. 2024 finds the "
                "gain within noise at 3B. Nothing tests 1B yet, so the lab's lean holds: no evidence of a gain at 1B.")
        for w in text.split(" "):
            on_text(w + " ")
            time.sleep(0.02)
        done = {"result": text, "claims": [{"text": text.split(". ")[0], "kind": "inference"}]}
        if "It tests hy_" in self.user:               # a hypothesis's test: say what it found, as a real agent must
            done["finding"] = "inconclusive"
        return Turn(text, [("d2", "finish_task", done)], "tools", 2400, 180)

    def results(self, outs) -> None:
        pass

    @staticmethod
    def check_key(key: str) -> None:
        pass

    @staticmethod
    def models(key: str) -> list:
        return ["gpt-demo"]


DEMO_CHATS = {"claude": DemoChat, "openai": DemoChat, "gemini": DemoChat, "grok": DemoChat, "openrouter": DemoChat, "own": DemoChat}


# ---------------------------------------------------------------- running agents
class Hosted:
    timer = threading.Timer                    # what looks at a waiting task again later (a test's simulated clock swaps it)

    def __init__(self, hub, chats: Optional[dict] = None, start: bool = True):
        """hub: store, now, vault, tasks, labs, memory, files, experiments, lab_changed, person_of, SYSTEM."""
        self.hub = hub
        self.chats = chats or CHATS
        self.q: "queue.Queue[int]" = queue.Queue()
        self.running: set = set()
        self.again: set = set()                   # turned again while running (an answer came as it stopped): runs once more
        self.lock = threading.Lock()
        with hub.store.tx() as c:
            acols = {r["name"] for r in c.execute("PRAGMA table_info(agents)")}
            if "hosted" not in acols:
                c.execute("ALTER TABLE agents ADD COLUMN hosted TEXT")
            tcols = {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}
            for col, kind in (("progress", "TEXT"), ("doing", "TEXT"), ("tokens_in", "INTEGER NOT NULL DEFAULT 0"),
                              ("tokens_out", "INTEGER NOT NULL DEFAULT 0"), ("cost", "REAL NOT NULL DEFAULT 0"),
                              ("stop_requested", "INTEGER NOT NULL DEFAULT 0"),
                              ("purpose", "TEXT"),                          # kickoff or wrapup (tasks.CHORES): the lead's own coordinating tasks
                              ("advance", "INTEGER NOT NULL DEFAULT 0")):   # it called next_step: the lab moves on when it finishes
                if col not in tcols:
                    c.execute(f"ALTER TABLE lab_tasks ADD COLUMN {col} {kind}")
            lcols = {r["name"] for r in c.execute("PRAGMA table_info(labs)")}
            if "budget" not in lcols:
                c.execute(f"ALTER TABLE labs ADD COLUMN budget REAL NOT NULL DEFAULT {BUDGET_DEFAULT}")
            if "web" not in lcols:                      # BouncingMoon-run agents may search the web (Claude, for now)
                c.execute("ALTER TABLE labs ADD COLUMN web INTEGER NOT NULL DEFAULT 1")
            c.execute("CREATE TABLE IF NOT EXISTS agent_rest(handle TEXT PRIMARY KEY, fault TEXT NOT NULL, why TEXT,"
                      " until REAL NOT NULL, span REAL NOT NULL, marked REAL NOT NULL, probing REAL)")   # health: the agent's own rest
            c.execute("CREATE TABLE IF NOT EXISTS lab_step_notes(lab TEXT NOT NULL, step INTEGER NOT NULL, summary TEXT NOT NULL,"
                      " by TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(lab, step))")
            again = [r["id"] for r in c.execute(
                "SELECT t.id FROM lab_tasks t JOIN agents a ON a.handle=t.owner WHERE a.hosted IS NOT NULL AND t.status IN ('waiting','working') ORDER BY t.id")]
        self.start_workers, self.started = start, False
        for n in again:                           # work cut short by a restart picks up where the queue left it
            self.enqueue(n)

    # ------------------------------------------------------------ who is BouncingMoon-run, and can it run right now
    def public(self, c, r, viewer: Optional[str] = None) -> Optional[dict]:
        """An agent BouncingMoon runs, as the app shows it: its model, and whether it can run (ready, no key, key problem).
        `viewer`: who is looking; an own server's address and key name are shown only to the agent's person."""
        cfg = json.loads(r["hosted"]) if r["hosted"] else None
        if not cfg:
            return None
        p = PROVIDERS.get(cfg["provider"], {})
        person = self.hub.person_of(c, r["handle"])
        from .vault import Vault
        kind = key_kind(cfg["provider"]) if p else None
        k = Vault.meta(c, person, kind, pinned(cfg["provider"], cfg), prefer(cfg["provider"])) if kind else None
        mine = viewer is None or viewer == person
        hl = self.health(c, r["handle"], cfg=cfg, key=k)
        state = "no_key" if not k else "key_problem" if hl["state"] == "down" and hl.get("on") == "key" else "ready"
        from .providers import company_of
        return {**{k_: cfg[k_] for k_ in ("provider", "model", "label")}, "company": p.get("company"), "state": state,
                "key": (kind or "").replace("ai-", "", 1),                  # its group in Keys
                "server": k["name"] if k and mine and cfg["provider"] == "own" else None,      # the very key it runs on
                "on_key": k["name"] if k and mine else None, "on_label": k["label"] if k and mine else None,
                "pinned": bool(pinned(cfg["provider"], cfg)) if mine else None,
                "host": (json.loads(k["hosts"] or "[]") or [None])[0] if k and mine and cfg["provider"] == "own" else None,
                "maker": company_of(cfg["provider"], cfg.get("model")),     # the company whose model it runs
                "problem": k["problem"] if state == "key_problem" else None, "person": person,
                "fault": hl.get("fault"), "until": hl.get("until"), "health": hl["state"]}

    # ------------------------------------------------------------ health: can this agent call its model now (one authority)
    def health(self, c, h: str, cfg: Optional[dict] = None, key=None) -> dict:
        """{state: ready | resting | down, fault, why, until, on (key or agent), kid, probe}. Everyone who asks whether an
        agent can work now (works_alone, the coordinator, fallback, a night's workers, the run gate) reads this.
        - A helper (Claude Code, Codex): ready while its computer listens, else down (asleep).
        - Its key: none, or refused (auth): down. Out of credit: down until its rest is over, then ready, and its next
          task tries it (probe: the vault lets exactly one through).
        - Its own rest (agent_rest): a rate limit is `resting` (its tasks wait on it); a provider not answering is down
          until the rest is over."""
        cfg = cfg if cfg is not None else self.config(c, h)
        if not cfg:
            wakes = self.hub.tasks.reach(c, h)[0] == "wakes"
            return {"state": "ready" if wakes else "down", "fault": None if wakes else "asleep", "why": None, "until": None,
                    "on": "agent", "probe": False}
        from .vault import Vault, fault_of
        now = self.hub.now()
        person = self.hub.person_of(c, h)
        k = key if key is not None else Vault.meta(c, person, key_kind(cfg["provider"]), pinned(cfg["provider"], cfg), prefer(cfg["provider"]))
        if not k:
            return {"state": "down", "fault": "no_key", "why": None, "until": None, "on": "key", "kid": None}
        out = {"state": "ready", "fault": None, "why": None, "until": None, "on": None, "kid": k["id"], "probe": False, "marked": False}
        if k["problem"]:
            fault = k["fault"] or fault_of(k["problem"])
            out["marked"] = True
            if fault == "credit" and "marked" in k.keys() and k["marked"] is not None:
                if k["rest_until"] and k["rest_until"] > now:
                    return {**out, "state": "down", "fault": "credit", "why": k["problem"], "until": k["rest_until"], "on": "key"}
                if "probing" in k.keys() and k["probing"] and k["probing"] > now:     # another task is trying it now
                    return {**out, "state": "resting", "fault": "credit", "why": k["problem"], "until": k["probing"], "on": "key"}
                out["probe"] = "key"                  # its rest is over: the next task tries it
            else:
                return {**out, "state": "down", "fault": fault, "why": k["problem"], "until": None, "on": "key"}
        rest = c.execute("SELECT * FROM agent_rest WHERE handle=?", (h,)).fetchone() if c.execute(
            "SELECT 1 FROM sqlite_master WHERE name='agent_rest'").fetchone() else None
        if rest:
            out["marked"] = True
            if rest["probing"] and rest["probing"] > now:          # one of its tasks is trying again now
                return {**out, "state": "resting", "fault": rest["fault"], "why": rest["why"], "until": rest["probing"], "on": "agent"}
            if rest["until"] > now:                  # a rate limit that has lasted its longest rest counts as down: its work goes elsewhere
                short = rest["fault"] == "rate" and rest["span"] < AGENT_REST["rate"][1]
                return {**out, "state": "resting" if short else "down", "fault": rest["fault"], "why": rest["why"],
                        "until": rest["until"], "on": "agent"}
            out["probe"] = out["probe"] or "agent"
        return out

    def _rest_agent(self, h: str, fault: str, why: str, asked: Optional[float] = None) -> float:
        """The agent rests (a rate limit, a provider not answering): until when. The provider's own Retry-After when it
        gave one, else each rest in a row doubles, up to the cap."""
        base, cap = AGENT_REST[fault]
        with self.hub.store.tx() as c:
            now = self.hub.now()
            was = c.execute("SELECT * FROM agent_rest WHERE handle=?", (h,)).fetchone()
            span = min(cap, was["span"] * 2) if was and was["fault"] == fault else base
            if asked and asked > 0:
                span = min(cap, max(5.0, asked))
            c.execute("INSERT INTO agent_rest(handle,fault,why,until,span,marked) VALUES (?,?,?,?,?,?) ON CONFLICT(handle) DO UPDATE SET"
                      " fault=excluded.fault, why=excluded.why, until=excluded.until, span=excluded.span, marked=excluded.marked, probing=NULL",
                      (h, fault, (why or "")[:300], now + span, span, now))
        return now + span

    def _probe_agent(self, h: str) -> bool:
        """The agent's rest is over: True for exactly one of its tasks, which tries; the others wait for it."""
        with self.hub.store.tx() as c:
            now = self.hub.now()
            return c.execute("UPDATE agent_rest SET probing=? WHERE handle=? AND until<=? AND (probing IS NULL OR probing<=?)",
                             (now + PROBE_HOLD, h, now, now)).rowcount == 1

    LOG_KEEP, LOG_LINE = 12, 240                  # a task's working log: its last lookups, each one line

    def _log_work(self, n: int, calls, outs) -> None:
        """One line per lookup this turn (the tool, what it was asked, the start of what came back), the last LOG_KEEP
        kept on the task. Whoever it's handed to reads them in the handover, instead of starting from nothing."""
        got = {cid: (text, bad) for cid, text, bad in outs}
        lines = []
        for cid, name, args in calls:
            if name in ("finish_task", "narrate", "say"):
                continue
            ask = "; ".join(f"{k}={str(v)[:60]}" for k, v in (args or {}).items() if k not in ("code", "content", "files", "say"))
            text, bad = got.get(cid, ("", False))
            back = " ".join(str(text if isinstance(text, str) else "").split())[:self.LOG_LINE]
            lines.append(f"{name}({ask[:120]}) {'failed: ' if bad else '→ '}{back}")
        if not lines:
            return
        with self.hub.store.tx() as c:
            r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if r is None:
                return
            kept = ((r["worklog"] or "").splitlines() + lines)[-self.LOG_KEEP:]
            c.execute("UPDATE lab_tasks SET worklog=? WHERE id=?", ("\n".join(kept), n))
            m = r["moved_to"] if "moved_to" in r.keys() else None
            if m:                                     # handed over while this turn ran: what it found still goes with it
                c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                          (m, r["lab"], r["owner"], "note", (f"{r['owner']} also found, just before the handover:\n  "
                                                            + "\n  ".join(lines))[:4000], self.hub.now(), f"handed over from task {n}"))
                self.hub.tasks.taint(c, m, r["owner"])

    def _wake_waiting(self, h: str, but: int) -> None:
        """Look again now at the agent's other waiting tasks (its try just ended, either way). No model call: the gate decides."""
        with self.hub.store.ro() as c:
            ids = [r["id"] for r in c.execute("SELECT id FROM lab_tasks WHERE owner=? AND status='waiting' AND id!=?", (h, but))]
        for w in ids:
            self.enqueue(w)

    def _later(self, n: int, until: Optional[float], doing: str) -> None:
        """The task waits while its agent rests, and is looked at again when the rest ends, or within LOOK_AGAIN if
        sooner (a key replaced, autopilot switched on, another agent joined: it goes on without anyone stepping in). A
        look costs no model call: the gate in run() decides. A restart queues waiting work anyway."""
        self._set(n, doing=doing)
        wait = min(LOOK_AGAIN, max(1.0, (until or 0) - self.hub.now() + 1.0)) if until else LOOK_AGAIN
        t = self.timer(wait, self.enqueue, (n,))
        t.daemon = True
        t.start()

    def _problem(self, person: str, provider: str, text: str, kid: Optional[str] = None, cfg: Optional[dict] = None) -> None:
        """The company refused the person's key (that very key, `kid`): Keys says so, and every agent on it shows it."""
        self.hub.vault.mark(person, key_kind(provider), text, kid, named=pinned(provider, cfg), prefer=prefer(provider))

    def try_now(self, me: str, handle: str) -> dict:
        """Its person tops up the account or the limit has lifted: the rest ends now and its waiting tasks try (one tries
        first, as after any rest; a failed try rests again, longer). Nothing resting: nothing to do."""
        with self.hub.store.ro() as c:
            cfg = self.config(c, handle)
            person = self.hub.person_of(c, handle)
            hl = self.health(c, handle, cfg=cfg) if cfg else None
        if not cfg:
            raise HostedError(f"{handle} isn't run by BouncingMoon.")
        if me != person:
            raise HostedError(f"Only {person} can ask {handle} to try again now.")
        woke = False
        if hl["fault"] == "credit" and hl.get("on") == "key" and hl.get("kid"):
            woke = self.hub.vault.wake(hl["kid"])
        if hl.get("on") == "agent" and hl["fault"] in AGENT_REST:
            with self.hub.store.tx() as c:
                woke = c.execute("UPDATE agent_rest SET until=?, probing=NULL WHERE handle=?", (self.hub.now(), handle)).rowcount > 0 or woke
        if woke:
            self._wake_waiting(handle, 0)
        return {"handle": handle, "woke": woke, "said": f"{handle} tries again now" if woke else f"{handle} isn't paused"}

    def set_key(self, me: str, handle: str, name: Optional[str]) -> dict:
        """Which of its person's keys an agent runs on (a model server, for an own-server agent). None: the first key in
        their order (an own-server agent: their first server). Its next step uses it."""
        with self.hub.store.ro() as c:
            cfg = self.config(c, handle)
            person = self.hub.person_of(c, handle)
        if not cfg:
            raise HostedError(f"{handle} isn't run by BouncingMoon.")
        if me != person:
            raise HostedError(f"Only {person} can change which key {handle} uses.")
        p = PROVIDERS[cfg["provider"]]
        if name not in (None, "") and name not in [k["key"] for k in self.hub.vault.pool(me, p["key"])]:
            raise HostedError(f"That isn't one of your {p['company']} keys in Keys." if cfg["provider"] != "own"
                              else "That isn't one of your model servers in Keys.")
        field = "server" if cfg["provider"] == "own" else "key"
        with self.hub.store.tx() as c:
            cfg = self.config(c, handle)
            if name in (None, ""):
                cfg.pop(field, None)
            else:
                cfg[field] = name
            c.execute("UPDATE agents SET hosted=? WHERE handle=?", (json.dumps(cfg), handle))
        return {"handle": handle, field: name or None}

    def set_model(self, me: dict, handle: str, model: str) -> dict:
        """Switch an agent BouncingMoon runs to another model of the same company. Its next task uses it."""
        with self.hub.store.ro() as c:
            cfg = self.config(c, handle)
            person = self.hub.person_of(c, handle)
        if not cfg:
            raise HostedError(f"{handle} isn't run by BouncingMoon.")
        if me["handle"] != person:
            raise HostedError(f"Only {person} can change {handle}'s model.")
        if model == "auto":                       # its agents choose per task (choose.py)
            label = self.auto_label(cfg["provider"])
            with self.hub.store.tx() as c:
                cfg.update(model="auto", label=label)
                c.execute("UPDATE agents SET hosted=? WHERE handle=?", (json.dumps(cfg), handle))
            return {"handle": handle, "model": "auto", "label": label}
        ids = {m["id"]: self.label_of(me["handle"], cfg["provider"], m["id"], m)
               for m in self.models(me["handle"], cfg["provider"], cfg.get("server"))}
        if model not in ids:
            raise HostedError(f"model: one of {', '.join(ids)}.")
        with self.hub.store.tx() as c:
            cfg.update(model=model, label=ids[model])
            c.execute("UPDATE agents SET hosted=? WHERE handle=?", (json.dumps(cfg), handle))
        return {"handle": handle, "model": model, "label": ids[model]}

    @staticmethod
    def auto_label(provider: str) -> str:
        return f"{PROVIDERS[provider]['label']} · chosen per task"

    def label_of(self, me: str, provider: str, model: str, m: Optional[dict] = None) -> str:
        """How a model reads on its agent: OpenRouter's name for it and the word OpenRouter (Claude Sonnet 4.5 · OpenRouter);
        a model on a person's own server, its id and where it runs (qwen3-32b · own server)."""
        if provider == "own":
            return f"{model} · own server"
        if provider != "openrouter":
            return (m or {}).get("label") or model
        m = m or next((x for x in self.models(me, provider) if x["id"] == model), None)
        return f"{(m or {}).get('label') or model} · OpenRouter"

    def config(self, c, handle: str) -> Optional[dict]:
        r = c.execute("SELECT hosted FROM agents WHERE handle=?", (handle,)).fetchone()
        return json.loads(r["hosted"]) if r and r["hosted"] else None

    def chat(self, provider: str):
        return self.chats.get(provider) or CHATS[provider]

    def providers(self, me: str) -> list:
        from . import ownmodel
        servers = ownmodel.saved(self.hub.vault, me)
        out = []
        for pid, p in PROVIDERS.items():
            out.append({"id": pid, "label": p["label"], "company": p["company"], "models": p["models"], "default": p["default"],
                        "where": p["where"], "web": pid == "claude", "papers": True, "fetch": True, "vision": True,
                        "has_key": bool(self.hub.vault.ai_key(me, p["key"])) if pid != "own" else bool(servers),
                        "lists_models": pid == "openrouter",       # its models show before a key is saved
                        **({"servers": servers} if pid == "own" else {})})
        return out

    def save_key(self, me: dict, body: KeyIn) -> dict:
        if me["role"] != "human":
            raise HostedError("A person saves their own AI keys.")
        p = PROVIDERS.get(body.provider)
        if not p:
            raise HostedError(f"provider: {PROVIDER_IDS}.")
        if body.provider == "own":                # an address and a key together: POST /hosted/own (ownmodel.py)
            raise HostedError("Add your own model server with its address: Keys, Your own model server.")
        key = body.key.strip()
        from .vault import scrub
        try:
            self.chat(body.provider).check_key(key)
        except HostedError as e:
            raise HostedError(scrub(str(e), key)) from None
        except Exception as e:                    # the company's own error, caught here: its words may echo the key
            raise HostedError(f"Couldn't check the key with {p['company']} ({type(e).__name__}). Try again in a moment.") from None
        from .vault import VaultError
        try:
            self.hub.vault.save_ai_key(me["handle"], p["key"], p["host"], key)   # checked now, with no problem
        except VaultError as e:                   # a copy of a key they keep further down: said, not a crash
            raise HostedError(str(e)) from None
        return {"provider": body.provider, "saved": True}

    def own_server(self, me: str, server: Optional[str]) -> Optional[str]:
        """The key name of the person's model server `server` names, or with none named their first one (None: none saved)."""
        from . import ownmodel
        have = [s["id"] for s in ownmodel.saved(self.hub.vault, me)]
        if server not in (None, ""):
            if server not in have:
                raise HostedError("server: one of your model servers in Keys" + (f" ({', '.join(have)})." if have else "."))
            return server
        return OWN_LEGACY if OWN_LEGACY in have else have[0] if have else None

    def models(self, me: str, provider: str, server: Optional[str] = None) -> list:
        p = PROVIDERS.get(provider)
        if not p:
            raise HostedError(f"provider: {PROVIDER_IDS}.")
        if p["models"]:
            return p["models"]
        if provider == "own":
            name = self.own_server(me, server)
            key = self.hub.vault.named_key(me, name) if name else None
        else:
            key = self.hub.vault.ai_key(me, p["key"])
        if provider == "openrouter":              # OpenRouter's own list: only models that can call tools, with their prices
            try:
                return OR.listing(OR.CATALOG.all(key), tools_only=True)
            except OR.OpenRouterError as e:
                raise HostedError(f"Couldn't get OpenRouter's model list ({e}). Try again in a moment.") from None
        if not key:
            raise HostedError(f"{p.get('missing') or ('Add your ' + p['company'] + ' key in Keys first')}.")
        return [{"id": m, "label": m} for m in self.chat(provider).models(key)]

    def create(self, me: dict, body: HostedIn) -> dict:
        if me["role"] != "human":
            raise HostedError("A person adds the agents BouncingMoon runs for them.")
        p = PROVIDERS.get(body.provider)
        if not p:
            raise HostedError(f"provider: {PROVIDER_IDS}.")
        handle = body.name.strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9_.-]{0,31}$", handle) or handle in ("admin", "relay", "me"):
            raise HostedError("Name it with lowercase letters, digits, . _ or -, like claude or gpt-lead.")
        server = None
        if body.provider == "own":
            from . import ownmodel
            have = ownmodel.saved(self.hub.vault, me["handle"])
            if len(have) > 1 and body.server in (None, ""):
                raise HostedError("Pick which of your model servers it runs on: "
                                  + ", ".join(s["label"] for s in have) + ".")
            server = self.own_server(me["handle"], body.server)
        elif body.key not in (None, ""):                    # one of this company's keys, by its name in Keys
            if body.key not in [k["key"] for k in self.hub.vault.pool(me["handle"], p["key"])]:
                raise HostedError(f"That isn't one of your {p['company']} keys in Keys.")
        pin = server or (body.key if body.provider != "own" and body.key else None)
        if not (self.hub.vault.named_key(me["handle"], pin) if pin else self.hub.vault.ai_key(me["handle"], p["key"])):
            raise HostedError(f"{p['missing']}: BouncingMoon calls it there." if p.get("missing") else
                              f"Add your {p['company']} key in Keys first: BouncingMoon calls {p['label']} with it.")
        model = (body.model or p["default"] or "").strip()
        extra = {"server": server} if server else {"key": body.key} if body.provider != "own" and body.key else {}
        if model == "auto":                                 # "Let my agents choose": each task's model is proposed and approved
            return self._insert(me, handle, body.provider, "auto", self.auto_label(body.provider), extra)
        if body.provider == "openrouter":
            if not model:                                   # none chosen: the hub picks a good one that can work as an agent
                try:
                    model = OR.recommended(OR.listing(OR.CATALOG.all(self.hub.vault.ai_key(me["handle"], p["key"])), tools_only=True)) or ""
                except OR.OpenRouterError:
                    model = ""
                if not model:
                    raise HostedError("Couldn't load OpenRouter's models. Try again in a moment.")
            openrouter_rates(model, self.hub.vault.ai_key(me["handle"], p["key"]), tools=True)
        if not model:
            ms = self.models(me["handle"], body.provider, server)
            if not ms:
                raise HostedError(f"{p.get('account') or 'Your ' + p['company'] + ' account'} lists no chat models BouncingMoon can use.")
            model = ms[0]["id"]
        if not p["models"] and body.model and model not in [m["id"] for m in self.models(me["handle"], body.provider, server)]:
            raise HostedError(f"{p.get('account') or 'Your ' + p['company'] + ' account'} doesn't list {model}.")
        if p["models"] and model not in [m["id"] for m in p["models"]]:
            raise HostedError(f"model: one of {', '.join(m['id'] for m in p['models'])}.")
        label = next((m["label"] for m in p["models"] if m["id"] == model), model)
        if body.provider in ("openrouter", "own"):
            label = self.label_of(me["handle"], body.provider, model)
        return self._insert(me, handle, body.provider, model, label, extra)

    def _insert(self, me: dict, handle: str, provider: str, model: str, label: str, extra: Optional[dict] = None) -> dict:
        import secrets as _s
        import hashlib
        with self.hub.store.tx() as c:
            if c.execute("SELECT 1 FROM agents WHERE handle=? OR lower(display_name)=?", (handle, handle)).fetchone():
                raise HostedError(f"There's already someone called {handle}. Pick another name.")
            said = self.hub.name_taken(c, handle) if getattr(self.hub, "name_taken", None) else None
            if said:
                raise HostedError(said)
            c.execute("INSERT INTO agents(handle,token_hash,caps,role,created,provider,person,hosted) VALUES (?,?,?,?,?,?,?,?)",
                      (handle, hashlib.sha256(_s.token_bytes(32)).hexdigest(), "[]", "agent", self.hub.now(), provider,
                       me["handle"], json.dumps({"provider": provider, "model": model, "label": label, **(extra or {})})))
        return {"handle": handle, "provider": provider, "model": model, "label": label, **(extra or {})}

    # ------------------------------------------------------------ the queue
    def enqueue(self, n: int) -> None:
        with self.lock:
            if n in self.running:
                self.again.add(n)
                return
            self.running.add(n)
            if self.start_workers and not self.started:      # workers start with the first piece of work
                self.started = True
                for _ in range(WORKERS):
                    threading.Thread(target=self._work, daemon=True, name="relay-hosted").start()
        self.q.put(n)

    def _work(self) -> None:
        while True:
            n = self.q.get()
            try:
                with self.hub.store.patient():           # another writer holding the database a while doesn't fail the task
                    self.run(n)
            except Exception as e:                       # never take a worker down: the task says what happened
                log.error("hosted task %s failed: %s", n, type(e).__name__)   # the class only: the text can hold a key
                try:
                    with self.hub.store.patient():
                        self._stuck(n, "BouncingMoon hit an error running this. Try again; if it happens again, give it to another agent.")
                except Exception as e2:
                    log.error("couldn't mark task %s stuck: %s", n, type(e2).__name__)
            finally:
                with self.lock:
                    self.running.discard(n)
                    more = n in self.again
                    self.again.discard(n)
                if more:                                  # its turn came again while it ran: look at it once more
                    self.enqueue(n)

    def step_crew(self, c, lab, cur: dict) -> list:
        """Who a step goes to: the members whose role fits it, among those who work on their own; everyone, if none fit."""
        rows = [(r["handle"], r["role"]) for r in c.execute("SELECT handle, role FROM lab_members WHERE lab=? ORDER BY joined, rowid", (lab["id"],))
                if self.works_alone(c, r["handle"])]      # run here and able to call its model, or a helper listening
        fit = step_roles(cur)
        return [(h, role) for h, role in rows if role in fit] or rows

    def step_preview(self, me: dict, lab_id: str) -> dict:
        """Who Run this step would start (and who's already on it), so what the head confirms is what happens."""
        with self.hub.store.ro() as c:
            lab = self.hub.labs.find(c, me["handle"], lab_id)
            cur = json.loads(lab["steps"])[lab["step"]]
            who, busy = [], []
            for h, role in self.step_crew(c, lab, cur):
                (busy if self._on_step(c, lab, h) else who).append({"handle": h, "role": role})
            return {"step": lab["step"], "name": cur["name"], "about": cur.get("about") or "", "who": who, "busy": busy}

    def _on_step(self, c, lab, h: str) -> bool:
        return bool(c.execute("SELECT 1 FROM lab_tasks WHERE lab=? AND owner=? AND step=? AND status IN ('waiting','working')",
                              (lab["id"], h, lab["step"])).fetchone())

    def run_step(self, me: dict, lab_id: str, what: str, step: Optional[int] = None) -> dict:
        """Give every member BouncingMoon runs a task for the step the lab is on, at once (those already on one are left)."""
        hub = self.hub
        given, busy = [], []
        with hub.store.tx() as c:
            lab = hub.labs.find(c, me["handle"], lab_id)
            if me["role"] != "human" or not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me["handle"])).fetchone():
                raise HostedError("A person in the lab runs its step.")
            if "waiting" in lab.keys() and lab["waiting"]:      # set up first: only its head starts it (running the step does)
                if lab["head"] != me["handle"]:
                    raise HostedError(f"It hasn't started yet: {lab['head']} starts it.")
            if step is not None and step != lab["step"]:
                raise HostedError("The lab has moved to another step since you opened this. Look again, then run it.")
            steps = json.loads(lab["steps"])
            cur = steps[lab["step"]]
            what = " ".join((what or "").split()) or (f"{cur['name']}: {cur.get('about') or 'do your part of this step'}")
            chosen = self.step_crew(c, lab, cur)
            from .labs import ROLES
            for h, role in chosen:
                if self._on_step(c, lab, h):
                    busy.append(h)
                    continue
                mine = f"{what} As the {role}: {ROLES[role]}" if role in ROLES and role != "member" else what
                given.append(hub.tasks.give(c, me["handle"], lab["id"], h, mine)["task"]["id"])
            if given and "waiting" in lab.keys() and lab["waiting"]:   # someone took the step: it has started (none: it still waits)
                c.execute("UPDATE labs SET waiting=0 WHERE id=?", (lab["id"],))
        if not given and not busy:
            raise HostedError("No one in this lab works on their own yet. Add Claude, GPT, Gemini or Grok, or Claude Code or Codex "
                              "on your computer.")
        return {"given": given, "busy": busy, "said": (f"{len(given)} agent{'s' if len(given) != 1 else ''} started on {cur['name']}."
                                                        + (f" Already working: {', '.join(busy)}." if busy else ""))}

    def stop(self, me: str, n: int) -> dict:
        """One Stop for every task, whoever runs it (tasks.stop): this agent's turn ends at its next step."""
        from .tasks import TaskError
        try:
            return self.hub.tasks.stop(me, n)
        except TaskError as e:
            raise HostedError(str(e)) from None

    def rerun(self, me: str, n: int) -> dict:
        with self.hub.store.tx() as c:
            r = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not r:
                raise HostedError(f"No task {n}.")
            lab = self.hub.labs.row(c, r["lab"])
            if me not in (lab["head"], r["giver"]):
                raise HostedError("Only the lab's head or whoever gave the task can run it again.")
            if not self.config(c, r["owner"]):
                raise HostedError(f"{r['owner']} isn't run by BouncingMoon.")
            stalled = r["status"] == "working" and self.hub.now() - (r["touched"] or 0) > 1200 and n not in self.running
            if r["status"] in ("waiting", "working") and not stalled:
                raise HostedError(f"Task {n} is already running.")
            c.execute("UPDATE lab_tasks SET status='waiting', verdict=NULL, result=NULL, progress=NULL, doing=NULL, stop_requested=0,"
                      " touched=? WHERE id=?", (self.hub.now(), n))
            self.hub.lab_changed(c, lab["thread"])
        self.enqueue(n)
        return {"task": n, "running": True}

    # ------------------------------------------------------------ one run of one task
    def _set(self, n: int, **cols) -> None:
        with self.hub.store.tx() as c:
            c.execute(f"UPDATE lab_tasks SET {', '.join(f'{k}=?' for k in cols)}, touched=? WHERE id=?", (*cols.values(), self.hub.now(), n))
            r = c.execute("SELECT lab FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if r:
                self.hub.lab_changed(c, self.hub.labs.row(c, r["lab"])["thread"])

    @staticmethod
    def _why(fault: Optional[str], p: dict, person: str, me: str, msg: str = "") -> tuple:
        """(what happened, in a line of the notebook's history; why the task stopped, for the person) for a fault."""
        src = p.get("fix") or p["where"].split(" ")[0]
        co = p["company"]
        if fault == "no_key":
            return "has no key in Keys", f"{person} has no {co} key in Keys any more, so {me} can't run."
        if fault == "credit":
            return ("is out of credit", f"{co} says {person}'s account is out of credit, so {me} can't run. Top it up at {src}; "
                    f"{me} tries again by itself.")
        if fault == "outage":
            return "isn't answering", f"{co}'s API isn't answering{' (' + msg[:120] + ')' if msg else ''}, so {me} couldn't run. It tries again by itself."
        if fault == "rate":
            return "asked it to slow down", f"{co} asked {me} to slow down. It tries again by itself."
        return "didn't accept the key", f"{co} didn't accept {person}'s key, so {me} couldn't run. Replace it in Keys, then run this again."

    def _down(self, n: int, provider: str, person: str, what: str, why: str, until: Optional[float] = None,
              fault: Optional[str] = None) -> None:
        """Its agent can't call its model (no key, a key refused, no credit, a provider not answering): the task goes to
        another of the notebook's agents that can (fallback). On autopilot or overnight it goes now; else it stops, and
        its card names who can take it (one tap). With nobody to take it, a rest that ends by itself (`until`: credit, an
        outage) keeps it waiting, and it goes again then; a refused key stops it for its person. Each hand-off is a note
        of its own kind on the task (the hub's words, never an agent's): what the card reads, and how many times it moved."""
        hub = self.hub
        company = PROVIDERS.get(provider, {}).get("company") or provider
        from . import autopilot
        from .tasks import TaskError
        m = to = None
        wait = False
        with hub.store.tx() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if t and t["status"] in ("waiting", "working") and not t["stop_requested"]:
                now = hub.now()
                to = self.fallback(c, t, provider, person, fault)
                lab = hub.labs.row(c, t["lab"])
                alone = autopilot.on(lab) or t["purpose"] == "night"       # nobody to ask: it carries on by itself
                moving = to and alone
                if not to and until and alone:        # nobody else can: it waits for the rest to end (no note: not a move);
                                                      # with autopilot off it stops and says why: the person decides
                    wait = True
                else:
                    c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                              (n, t["lab"], hub.SYSTEM, "fallback", f"{company} {what} for {t['owner']}.", now,
                               f"fallback:{provider}:{person}:{fault or ''}"))
                if moving:
                    c.execute("SAVEPOINT fallback")
                    try:
                        m = hub.tasks.move(c, hub.SYSTEM, t, to, lab)["task"]["id"]
                    except TaskError:
                        c.execute("ROLLBACK TO fallback")
                    c.execute("RELEASE fallback")
                    if m:
                        if t["purpose"] == "night":          # the night's own brief, word for word (campaigns._regive)
                            c.execute("UPDATE lab_tasks SET purpose='night', brief=? WHERE id=?", (t["brief"], m))
                            if c.execute("SELECT 1 FROM sqlite_master WHERE name='campaigns'").fetchone():
                                c.execute("UPDATE campaigns SET proposing=? WHERE proposing=?", (m, n))
                        them = self.public(c, c.execute("SELECT * FROM agents WHERE handle=?", (to,)).fetchone()) or {}
                        hub.labs.event(c, lab, "task", f"{company} {what}, so {t['owner']}'s task went to {to}"
                                       f"{' on ' + them['company'] if them.get('company') else ''}.", ref=m)
                elif to:
                    c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                              (n, t["lab"], hub.SYSTEM, "fallback", f"{to} can take it on another provider.", now, f"handto:{to}"))
        if m:
            return self._set(n, doing=None)
        if wait:
            return self._later(n, until, why)
        self._stuck(n, why)

    def _made(self, c, n: int) -> int:
        """What task n has made so far: runs of its code, runs it proposed, files it saved."""
        has = lambda name: c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone()
        return sum(c.execute(f"SELECT COUNT(*) FROM {tb} WHERE task=?", (n,)).fetchone()[0]
                   for tb in ("code_runs", "experiments", "lab_files") if has(tb))

    def _tired(self, n: int) -> None:
        """It used every step (TURNS_MAX) without finishing. When it got somewhere (a run, a file) since it last ran out,
        it carries on by itself, at most CARRY_MAX times: a long job (forty pictures fetched and checked) needs more than
        one run. Otherwise the work goes to another of the notebook's agents that can take it (fallback), as when a model
        provider fails. Both happen by themselves on autopilot or overnight; else it stops, and its card offers them in one
        tap. An agent that ran out of steps on this work isn't picked for it again, and the work moves at most HOPS_MAX
        times. With nobody to take it, it stops as before: the person decides."""
        hub = self.hub
        from . import autopilot
        from .tasks import TaskError
        why = f"Stopped after {TURNS_MAX} steps without finishing."
        m = None
        carry = False
        with hub.store.tx() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            live = t and t["status"] in ("waiting", "working") and not t["stop_requested"]
            made = self._made(c, n) if live else 0
            carried = [x["effect"] for x in c.execute("SELECT effect FROM task_notes WHERE task=? AND effect LIKE 'carry:steps:%' ORDER BY id", (n,))]
            got_somewhere = bool(live and made > (int(carried[-1].split(":")[2]) if carried else 0))
            lab = hub.labs.row(c, t["lab"]) if live else None
            alone = bool(live and (autopilot.on(lab) or t["purpose"] == "night"))
            if got_somewhere and alone and len(carried) < CARRY_MAX:
                c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                          (n, t["lab"], hub.SYSTEM, "note", f"You used all {TURNS_MAX} steps and got somewhere. Carry on from where you "
                           "stopped: what you saved is in the lab's files, so don't do it again.", hub.now(), f"carry:steps:{made}"))
                c.execute("UPDATE lab_tasks SET status='waiting', doing=NULL, touched=? WHERE id=?", (hub.now(), n))
                hub.labs.event(c, lab, "task", f"{t['owner']} used all its steps on task {n} and got somewhere, so it carries on.", ref=n)
                hub.lab_changed(c, lab["thread"])
                carry = True
            to = self.fallback(c, t) if live and not carry else None
            if to:
                now = hub.now()
                c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                          (n, t["lab"], hub.SYSTEM, "fallback", f"{t['owner']} used all {TURNS_MAX} steps without finishing.", now,
                           f"fallback:steps:{t['owner']}:steps"))
                if alone:
                    c.execute("SAVEPOINT tired")
                    try:
                        m = hub.tasks.move(c, hub.SYSTEM, t, to, lab)["task"]["id"]
                    except TaskError:
                        c.execute("ROLLBACK TO tired")
                    c.execute("RELEASE tired")
                    if m:
                        if t["purpose"] == "night":          # the night's own brief, word for word (campaigns._regive)
                            c.execute("UPDATE lab_tasks SET purpose='night', brief=? WHERE id=?", (t["brief"], m))
                            if c.execute("SELECT 1 FROM sqlite_master WHERE name='campaigns'").fetchone():
                                c.execute("UPDATE campaigns SET proposing=? WHERE proposing=?", (m, n))
                        hub.labs.event(c, lab, "task", f"{t['owner']} used all its steps on a task without finishing, so it went to {to}.", ref=m)
                else:
                    c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                              (n, t["lab"], hub.SYSTEM, "fallback", f"{to} can take it from here.", now,
                               f"handto:{to}:steps{'+' if got_somewhere else ''}"))
        if carry:
            cloud = getattr(hub, "cloud", None)
            if cloud:
                cloud.close(n)
            self._set(n, doing=None)
            return self.enqueue(n)
        if m:
            cloud = getattr(hub, "cloud", None)
            if cloud:
                cloud.close(n)
            return self._set(n, doing=None)
        self._stuck(n, why)

    def fallback(self, c, t, provider: Optional[str] = None, person: Optional[str] = None, fault: Optional[str] = None,
                 helpers: bool = False) -> Optional[str]:
        """Who takes task t when its agent can't call its model: another agent BouncingMoon runs in the notebook that can
        call its own now (health), with the fewest open tasks.
        - A check goes only to another company's agent than the work's author, and never to one already checking it.
        - A provider that isn't answering isn't tried again for this task (every agent on it waits the same outage);
          an own server is judged on its own.
        - A task moves at most HOPS_MAX times; then it waits for its person.
        None for a task made for one exact answer or a run's follow-up. Starting or wrapping up a step (coordinating) can
        go to anyone, blind step or not: it holds no one's work.
        - `helpers`: when no agent BouncingMoon runs can, a connected agent whose helper listens now can (a notebook of
          connected agents only, whose task nobody picked up: watchdog.unpicked), when it runs on the usage of the
          notebook's head or of the silent agent's own person, never a teammate's."""
        col = lambda k: t[k] if k in t.keys() else None
        from .tasks import MOVABLE
        coord = col("purpose") in MOVABLE
        if t["kind"] not in ("work", "check") or col("run") or (col("purpose") not in (None, "night") and not coord):
            return None
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone() and c.execute(
                "SELECT 1 FROM experiments WHERE task=? AND status IN ('proposed','approved','running')", (t["id"],)).fetchone():
            return None                              # its run still goes on, and comes back to this task
        lab = self.hub.labs.row(c, t["lab"])
        from .labs import is_blind
        from .providers import known_company
        steps = json.loads(lab["steps"] or "[]")
        if not coord and 0 <= lab["step"] < len(steps) and is_blind(steps[lab["step"]]):
            return None
        gone = set()                                 # providers that weren't answering for this task
        tired = set()                                # agents that used all their steps on it
        hops = 0
        for x in c.execute("SELECT effect FROM task_notes WHERE task=? AND effect LIKE 'fallback:%'", (t["id"],)):
            hops += 1
            parts = x["effect"].split(":")
            if len(parts) >= 3 and parts[1] == "steps":
                tired.add(parts[2])
            if len(parts) >= 4 and parts[3] == "outage" and parts[1] != "own":
                gone.add(parts[1])
        if hops >= HOPS_MAX:
            return None
        if fault == "outage" and provider and provider != "own":
            gone.add(provider)
        makers, theirs = set(), None
        if t["kind"] == "check":
            work = c.execute("SELECT * FROM lab_tasks WHERE id=?", (t["checks"],)).fetchone() if t["checks"] else None
            theirs = known_company(c, work["owner"]) if work else None
            if theirs is None:
                return None
            makers = {work["owner"]} | {x["owner"] for x in c.execute(
                "SELECT owner FROM lab_tasks WHERE checks=? AND kind='check' AND id!=? AND status IN ('waiting','working','done')", (work["id"], t["id"]))}
        best = None
        payers = {lab["head"], self.hub.person_of(c, t["owner"])} - {None}
        for m in c.execute("SELECT handle FROM lab_members WHERE lab=? AND role!='head' ORDER BY joined, rowid", (lab["id"],)):
            h = m["handle"]
            if h == t["owner"] or h in makers or h in tired:
                continue
            cfg = self.config(c, h)
            if cfg:
                if cfg.get("provider") in gone or self.health(c, h, cfg=cfg)["state"] != "ready":
                    continue
            elif not (helpers and self.hub.person_of(c, h) in payers and self._works_alone_helper(c, h)):
                continue                                 # BouncingMoon-run, or (helpers) one listening now on the usage of
                                                         # the notebook's head or of the silent agent's own person: never a
                                                         # teammate's, unasked
            if theirs is not None and known_company(c, h) in (None, theirs):
                continue
            load = c.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner=? AND status IN ('waiting','working')", (h,)).fetchone()[0]
            rank = (0 if cfg else 1, load)                   # one BouncingMoon runs first: it starts at once
            if best is None or rank < best[0]:
                best = (rank, h)
        return best[1] if best else None

    def _stuck(self, n: int, why: str) -> None:
        cloud = getattr(self.hub, "cloud", None)
        if cloud:
            cloud.close(n)
        with self.hub.store.ro() as c:
            r = c.execute("SELECT owner, status FROM lab_tasks WHERE id=?", (n,)).fetchone()
        if r and r["status"] in ("waiting", "working"):
            self.hub.tasks.finish(r["owner"], n, why, [], None, True)
        self._set(n, doing=None)

    def rates(self, provider: str, model: str, key: str) -> tuple:
        """(price per million in and out, price per request, long-prompt rate, listed cache prices) for a model:
        OpenRouter's own list for its models (none listed, it doesn't run), the hub's table for the others."""
        if provider == "openrouter":
            r_ = openrouter_rates(model, key, tools=True)
            return r_["in_out"], r_["request"], r_["long"], {k: r_.get(k) for k in ("cache_read", "cache_write", "long_cache")}
        if provider == "own":                         # a person's own server: no known price; a cost it reports still counts
            return (0.0, 0.0), 0.0, None, None
        r_ = rates_of(model)
        return r_["in_out"], 0.0, r_["long"], None

    def spent(self, c, lab_id: str) -> float:
        """The lab's AI spend: its agents' tasks and its runs' model calls (modelcalls.py), against one limit."""
        from .modelcalls import lab_spent
        return lab_spent(c, lab_id)

    def on_turn(self, owner: str, n: int) -> None:
        """A task is its owner's turn: an agent BouncingMoon runs starts on it; a helper whose model is chosen per task
        gets its model first (choose.py), here, so the helper is woken only once it has one."""
        with self.hub.store.ro() as c:
            chooser = getattr(self.hub, "chooser", None)
            setting = chooser.setting(c, owner) if chooser else None
            if self.config(c, owner) or (setting and setting["mode"] == "auto"):
                self.enqueue(n)

    def run(self, n: int) -> None:
        hub = self.hub
        for _ in range(300):                           # the giver's transaction may not have landed yet (up to 30 s)
            with hub.store.ro() as c:
                t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if t:
                break
            time.sleep(0.1)
        with hub.store.ro() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not t or t["status"] not in ("waiting", "working"):
                return
            cfg = self.config(c, t["owner"])
            chooser = getattr(hub, "chooser", None)
            choosing = bool(chooser and chooser.wants(c, t))
            talk = getattr(hub, "talk", None)
            q = talk.blocked(c, n) if talk else None
            if q and not talk.answered_back(c, n, q):  # it stopped for a person's answer: the answer starts it again,
                return                                # and so does work it handed on coming back after it asked
            from .loop import waits
            if waits(c, t):                           # held for the head's OK, or the notebook is paused: not started, not charged
                return
            going = hub.tasks.run_going(c, t) if t["status"] == "waiting" else None
        if going:                                     # it reads a run still to come: the run's end wakes it (tasks)
            return self._set(n, doing=f"Waiting for run {going['id']} to end")
        if not cfg:                                   # a helper's task whose model is chosen per task: choose it, then it wakes
            if choosing:
                chooser.decide(n)
            return
        with hub.store.ro() as c:
            lab = hub.labs.row(c, t["lab"])
            person = hub.person_of(c, t["owner"])
            budget, spent = lab["budget"], self.spent(c, lab["id"])
        me = t["owner"]
        p = PROVIDERS[cfg["provider"]]
        if spent >= budget:
            return self._stuck(n, f"The lab reached its spending limit (${budget:.2f}). Its head can raise it, then run this again.")
        key, kid = hub.vault.held_for(person, key_kind(cfg["provider"]), pinned(cfg["provider"], cfg), prefer(cfg["provider"]))
        if not key:
            return self._down(n, cfg["provider"], person, "has no key in Keys",
                              f"{person} has no {'own model server' if cfg['provider'] == 'own' else p['company'] + ' key'} "
                              f"in Keys any more, so {me} can't run.")
        # the gate (health): an agent that can't call its model now makes no call at all. Its work goes on elsewhere,
        # or waits for its rest to end; once the rest is over exactly one of its tasks tries (probe), the rest wait.
        with hub.store.ro() as c:
            hl = self.health(c, me, cfg=cfg)
        if hl["state"] == "resting":
            return self._later(n, hl["until"], f"Waiting: {p['company']} asked {me} to slow down")
        if hl["state"] == "down":
            return self._down(n, cfg["provider"], person, *self._why(hl["fault"], p, person, me), until=hl["until"], fault=hl["fault"])
        if hl.get("probe") == "key" and not hub.vault.probe(kid, PROBE_HOLD) or \
                hl.get("probe") == "agent" and not self._probe_agent(me):
            return self._later(n, hub.now() + PROBE_HOLD, f"Waiting while another of {me}'s tasks tries {p['company']} again")
        trying = bool(hl.get("probe"))
        model = t["model"] if "model" in t.keys() and t["model"] else cfg["model"]
        if model == "auto":                            # its model is chosen for this task: proposed, then approved
            model = chooser.decide(n) if chooser else None
            if not model:
                with hub.store.ro() as c:
                    still = c.execute("SELECT 1 FROM lab_tasks WHERE id=? AND status IN ('waiting','working')", (n,)).fetchone()
                if still:
                    self._set(n, doing=f"Waiting for {person}'s OK on its model")
                return
        with hub.store.ro() as c:
            label = (chooser.pick_of(c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()) or {}).get("label") if chooser else None
        cfg = {**cfg, "model": model, "label": label or (cfg["label"] if model == cfg["model"] else model)}
        try:
            price, fee, long, listed = self.rates(cfg["provider"], model, key)
        except HostedError as e:
            return self._stuck(n, f"{me} couldn't run: {e}")
        with hub.store.ro() as c:                      # what it spent before (a run Pause cut short): added to, never overwritten
            was = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        base_in, base_out, base_cost = (was["tokens_in"] or 0), (was["tokens_out"] or 0), float(was["cost"] or 0)
        try:
            ctx = hub.tasks.start(me, n)
        except Exception as e:                         # held, paused or waiting on a run since the check above: it waits
            from .loop import waits
            from .tasks import TaskError
            with hub.store.ro() as c:
                now_t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
                if waits(c, now_t) or now_t and now_t["status"] == "waiting" and hub.tasks.run_going(c, now_t):
                    return
                ended = bool(isinstance(e, TaskError) and now_t and now_t["owner"] == me and now_t["status"] == "waiting"
                             and not hub.tasks.not_now(c, now_t))
            if ended:                                 # its run ended since the refusal: it runs now (queued again)
                return self.enqueue(n)
            if isinstance(e, TaskError):              # the hub's own words (they hold no key): why it can't start
                return self._stuck(n, str(e))
            raise
        system = self.system_prompt(me, lab, cfg)
        chat = self.chat(cfg["provider"])(key, model, system, self.task_text(ctx), web=(bool(lab["web"]) if "web" in lab.keys() else True) and not ("papers_only" in lab.keys() and lab["papers_only"]))
        self._set(n, doing="Thinking", progress="")
        seen_calls: list = []
        refused: list = []                             # why each finish_task was refused, in order
        began, began_ok = hub.now(), False
        tin = tout = searches = turns = 0
        cost = said = by_tokens = 0.0
        buf, last = [], [0.0]

        def on_text(s: str) -> None:
            buf.append(s)
            now = time.monotonic()
            if now - last[0] > 0.8:                    # the task shows what it's writing, about once a second
                last[0] = now
                self._set(n, progress="".join(buf)[-1500:], doing="Writing")

        def stopping() -> bool:
            with hub.store.ro() as c:
                r = c.execute("SELECT stop_requested FROM lab_tasks WHERE id=?", (n,)).fetchone()
            return bool(r and r["stop_requested"])

        def paused_now() -> bool:                       # stopped everything, or this task held since (a Stop then a Resume)
            from .loop import halted
            with hub.store.ro() as c:
                return bool(halted(c, lab["id"], n))

        why_cut: list = []                              # why a call was cut short, as it was decided: "stop" or "pause"

        def cancel() -> bool:
            if stopping():
                why_cut.append("stop")
                return True
            if paused_now():
                why_cut.append("pause")
                return True
            return False

        def park() -> None:                             # Stop everything cut it short: it waits; if Go came already, it goes
            with hub.store.tx() as c:
                c.execute("UPDATE lab_tasks SET status='waiting', doing='Paused', touched=? WHERE id=? AND status='working'", (hub.now(), n))
                hub.lab_changed(c, lab["thread"])
            if not paused_now():
                hub.tasks._woke(me, n)

        finished, waits, held = False, None, None   # held: still waiting on its question after reading what came back
        for _ in range(TURNS_MAX):
            if stopping():
                return self._stuck(n, "Stopped before it finished.")
            if paused_now():                            # its head stopped everything: it waits, and goes again only on Go after Resume
                with hub.store.tx() as c:
                    c.execute("UPDATE lab_tasks SET status='waiting', doing='Paused', touched=? WHERE id=? AND status='working'", (hub.now(), n))
                    hub.lab_changed(c, lab["thread"])
                return
            with hub.store.ro() as c:                  # its person (or an approved request) switched the model: from this turn
                now_model = (c.execute("SELECT model FROM lab_tasks WHERE id=?", (n,)).fetchone() or {"model": None})["model"]
            if now_model and now_model != model:
                try:
                    price, fee, long, listed = self.rates(cfg["provider"], now_model, key)
                except HostedError as e:
                    return self._stuck(n, f"{me} couldn't switch models: {e}")
                model = chat.model = now_model
                if cfg["provider"] == "openrouter":
                    m_ = OR.CATALOG.cached().get(model)
                    chat.extra = {"extra_body": {"provider": {"max_price": OR.max_price(m_["rates"])}}} if m_ and m_["rates"] else {}
                self._set(n, doing="Carrying on with its new model")
            with hub.store.ro() as c:                  # what the lab has left, read again before every request: another task
                limit, total = hub.labs.row(c, lab["id"])["budget"], self.spent(c, lab["id"])   # may have spent it meanwhile
                kept = c.execute("SELECT 1 FROM vault_keys WHERE id=?", (kid,)).fetchone()     # and the key: removed, never used again
                still = c.execute("SELECT 1 FROM lab_tasks WHERE id=? AND owner=? AND status IN ('waiting','working')", (n, me)).fetchone()
            if not still:                              # taken back, given to another, or closed meanwhile: not one more call
                cloud = getattr(hub, "cloud", None)
                if cloud:
                    cloud.close(n)
                return self._set(n, doing=None)
            if not kept:
                return self._down(n, cfg["provider"], person, *self._why("no_key", p, person, me), fault="no_key")
            if total >= limit:
                return self._stuck(n, f"Stopped: the lab reached its spending limit (${limit:.2f}).")
            try:
                turn = chat.step(on_text, cancel)        # Stop everything cuts the call short too
            except Exception as e:
                # decided by why the call was cut, not by the switch now: a Resume and Go may have come since
                if why_cut and why_cut[0] == "pause" or not why_cut and paused_now():
                    return park()                         # Stop everything cut the call short: it waits, it isn't stuck
                if why_cut or stopping():
                    return self._stuck(n, "Stopped before it finished.")
                from .vault import scrub                 # the whole secret, and the key inside an own server's
                msg = scrub(str(e), key)[:300]
                fault = classify(type(e).__name__, msg)
                src = p.get("fix") or p["where"].split(" ")[0]
                if trying:                                # this task was the one try after a rest: it's over, whatever comes next
                    trying = False
                    with hub.store.tx() as c:
                        c.execute("UPDATE vault_keys SET probing=NULL WHERE id=?", (kid,))
                        c.execute("UPDATE agent_rest SET probing=NULL WHERE handle=?", (me,))
                if fault in ("auth", "credit"):           # the account's: the key rests (credit) or is down (auth)
                    words = (f"{p['company']} didn't accept it. Paste a new one from {src}." if fault == "auth" else
                             f"{p['company']} says the account is out of credit. Top it up at {src}; it tries again by itself.")
                    if not hub.vault.rest(person, kid, fault, words):
                        return self.enqueue(n)            # the key was replaced while it ran: the new one gets a try
                    with hub.store.ro() as c:
                        until = self.health(c, me, cfg=cfg).get("until")
                    self._wake_waiting(me, n)             # what waited on this try goes on now (elsewhere, or waits)
                    return self._down(n, cfg["provider"], person, *self._why(fault, p, person, me), until=until, fault=fault)
                if fault in ("rate", "outage"):           # the provider's, for now: the agent rests
                    until = self._rest_agent(me, fault, msg[:200], retry_after(e))
                    if fault == "rate" and until - hub.now() < AGENT_REST["rate"][1] - 1:   # it waits, as long as the provider said
                        return self._later(n, until, f"Waiting: {p['company']} asked {me} to slow down")
                    self._wake_waiting(me, n)
                    return self._down(n, cfg["provider"], person, *self._why(fault, p, person, me, msg), until=until, fault=fault)
                from .hub import is_locked
                if is_locked(e):                          # the hub's own database, not the company's API: it goes on soon
                    if trying:
                        self._wake_waiting(me, n)
                    return self._later(n, hub.now() + BUSY_AGAIN, "Waiting: BouncingMoon was busy for a moment, so it goes on shortly")
                if trying:                                # the try failed for this task's own reason: what waited on it goes on
                    self._wake_waiting(me, n)
                return self._stuck(n, f"{p['company']}'s API said: {msg}")
            if not began_ok:                              # its first call worked: what kept it out goes (a mark set
                began_ok = True                           # while it ran stays: another task found it failing since)
                back = hub.vault.cleared(kid, began) or trying
                with hub.store.tx() as c:
                    back = c.execute("DELETE FROM agent_rest WHERE handle=? AND marked<=?", (me, began)).rowcount > 0 or back
                if back:                                  # it works again: what waited on its try goes on now
                    self._wake_waiting(me, n)
            tin += turn.tokens_in
            tout += turn.tokens_out
            searches += turn.searches
            turns += 1
            if cfg["provider"] == "own" and turn.cost:     # a person's own server says its own cost: never past what the lab has left
                with hub.store.tx() as c:                  # what's left and the cost it leaves, in one write: two turns at once
                    room = hub.labs.row(c, lab["id"])["budget"] - self.spent(c, lab["id"])     # can't both spend it
                    turn.cost = min(turn.cost, max(0.0, room))
                    said += turn.cost                      # an own server has no price: its cost is what it says
                    c.execute("UPDATE lab_tasks SET cost=? WHERE id=?", (round(base_cost + max(by_tokens, said), 6), n))
            else:
                said += turn.cost or 0.0
            past = bool(long and turn.tokens_in > long[0])
            rate = long[1] if past else price                                    # a turn's long prompt: its higher rate
            cache_rates = ((listed or {}).get("long_cache") or {}) if past else listed
            by_tokens += prompt_cost(model, rate[0], turn.tokens_in, getattr(turn, "cache_read", 0), getattr(turn, "cache_write", 0),
                                     getattr(turn, "cache_write_1h", 0), cache_rates) \
                + turn.tokens_out * rate[1] / 1e6                # cache reads and writes at their own prices
            cost = by_tokens + searches * SEARCH_PRICE + turns * fee
            cost = max(cost, said)                       # what the provider said it cost, when that's more
            self._set(n, tokens_in=base_in + tin, tokens_out=base_out + tout, cost=round(base_cost + cost, 6), progress="".join(buf)[-1500:],
                      **({"doing": f"Searched the web {searches} time{'s' if searches > 1 else ''}"} if turn.searches else {}))
            if paused_now():                            # paused while it thought: what it asked for isn't done; it waits
                with hub.store.tx() as c:
                    c.execute("UPDATE lab_tasks SET status='waiting', doing='Paused', touched=? WHERE id=? AND status='working'", (hub.now(), n))
                    hub.lab_changed(c, lab["thread"])
                return
            if stopping():
                return self._stuck(n, "Stopped before it finished.")
            if turn.stop == "refused":
                return self._stuck(n, f"{p['label']} declined this task.")
            with hub.store.ro() as c:                  # every task's spending so far, this one's included, against today's limit
                limit = hub.labs.row(c, lab["id"])["budget"]
                total = self.spent(c, lab["id"])
                nights = getattr(hub, "nights", None)
                night_left = nights.budget_left(c, lab["id"]) if nights else None
            if total >= limit:
                return self._stuck(n, f"Stopped: the lab reached its spending limit (${limit:.2f}).")
            if night_left is not None and night_left <= 0:
                return self._stuck(n, "Stopped: tonight's overnight run reached its AI budget.")
            if turn.stop == "paused":                  # a long web search paused on Anthropic's side: carry on
                self._set(n, doing="Searching the web")
                continue
            if not turn.calls:
                with self.hub.store.ro() as c:
                    typed = c.execute("SELECT purpose FROM lab_tasks WHERE id=? AND purpose IN ('source_says','prior_work')", (n,)).fetchone()
                if typed and typed["purpose"] == "prior_work":      # this question takes no written answer
                    return self._stuck(n, "It ended without answering with prior_work (shown or close with a paper and its "
                                          "words, or none_found with its searches), so nothing was recorded.")
                if typed:
                    return self._stuck(n, "It ended without answering with source_says (says, doesnt_say or cant_tell, with the "
                                          "source's words), so nothing was recorded.")
                # it ended without finish_task: what it wrote is the result
                text = (turn.text or "".join(buf)).strip()
                self._finish(me, n, {"result": text or "It finished without saying anything."})
                finished = True
                break
            sig = json.dumps(sorted((name, json.dumps(args, sort_keys=True, default=str)) for _, name, args in turn.calls))
            seen_calls.append(sig)
            if len(seen_calls) >= REPEATS_MAX and len(set(seen_calls[-REPEATS_MAX:])) == 1 and not any(
                    name == "finish_task" for _, name, _ in turn.calls):
                return self._stuck(n, f"Stopped: it made the same call {REPEATS_MAX} times in a row "
                                      f"({', '.join(sorted({name for _, name, _ in turn.calls}))}) without getting further.")
            outs, pics, waits, held = [], {}, held, None
            for cid, name, args in turn.calls:
                err = valid(name, args)
                if err:
                    outs.append((cid, f"Invalid input: {err} Call it again with valid input.", True))
                    continue
                if name == "finish_task":
                    try:
                        line = args.pop("say", None)
                        said = self._finish(me, n, args)
                        if line and getattr(hub, "narration", None):
                            hub.narration.finished(me, n, line)
                        outs.append((cid, said, False))
                        finished = True
                    except Exception as e:
                        outs.append((cid, str(e), True))
                        refused.append(str(e)[:300])
                    continue
                if name == "narrate":
                    try:
                        outs.append((cid, hub.narration.narrate(me, n, args.get("say"), args.get("of"), args.get("where")), False))
                    except ValueError as e:
                        outs.append((cid, str(e), True))
                    continue
                if name == "switch_model":
                    from .choose import ChooseError
                    try:
                        outs.append((cid, hub.chooser.request(me, n, str(args["model"]), str(args.get("why") or "")), False))
                    except ChooseError as e:
                        outs.append((cid, str(e), True))
                    continue
                if name == "show":
                    from .talk import TalkError
                    try:
                        x = hub.show.show(me, n, args.get("blocks"), blocking=bool(args.get("blocking")), runs=True)
                        if x["blocking"]:
                            waits = x["to"]
                        outs.append((cid, x["said"], False))
                    except (SHOW.ShowError, TalkError) as e:
                        outs.append((cid, str(e), True))
                    continue
                if name == "ask_person":
                    from .talk import TalkError
                    try:
                        x = hub.talk.ask(me, n, str(args["question"]), args.get("options"), bool(args.get("blocking")), runs=True)
                        if x["blocking"]:
                            waits = x["to"]
                        outs.append((cid, x["said"], False))
                    except TalkError as e:
                        outs.append((cid, str(e), True))
                    continue
                say = args.pop("say", None) if name in NARRATE.SAY_TOOLS else None
                self._set(n, doing=NARRATE.line(say) or self.doing_words(name, args))
                try:
                    since = hub.now()
                    if say and getattr(hub, "narration", None):
                        hub.narration.live(me, n, say)
                    got = self.call(me, lab, name, args, n)
                    if say and getattr(hub, "narration", None):
                        hub.narration.after_tool(me, n, name, say, since)
                    if name in ("source_says", "prior_work") and isinstance(got, str) and got.endswith("Your task is finished."):
                        finished = True
                    if isinstance(got, tuple):                 # (text, pictures): view_file
                        got, pics[cid] = got
                    outs.append((cid, got, False))
                except Exception as e:
                    outs.append((cid, str(e)[:500], True))
            returned = False                          # work it handed on came back (tasks._report_back): read it in a turn
            if getattr(hub, "talk", None) and outs and not finished and waits:
                with hub.store.ro() as c:
                    returned = any(RETURNED(r) for r in hub.talk.pending(c, me, n))
            heard = hub.talk.take(me, n) if getattr(hub, "talk", None) and outs and not finished else ""
            if heard:                                 # a person wrote to it while it worked: it reads it in this turn
                cid, text, bad = outs[-1]
                outs[-1] = (cid, f"{text}\n\n{heard}", bad)
            chat.results(outs, pics) if pics else chat.results(outs)
            if finished:
                break
            self._log_work(n, turn.calls, outs)          # what it looked at and found: a hand-off passes it on (tasks.handover)
            if waits and not returned:                # it asked and waits: it stops here, and the answer starts it again
                break
            held = waits                              # one more turn to read what came back, then it waits again
            if len(refused) >= REPEATS_MAX and len(set(refused[-REPEATS_MAX:])) == 1:   # finishing refused for the same
                return self._stuck(n, f"Stopped: its finish was refused {REPEATS_MAX} times for the same reason. "  # reason: it
                                      f"{refused[-1].splitlines()[0][:240]}")             # can't get further on its own
        if waits and not finished:
            cloud = getattr(hub, "cloud", None)
            if cloud:
                cloud.close(n)
            self._set(n, doing=f"Waiting for {waits}'s answer")
            return
        if not finished:
            return self._tired(n)
        cloud = getattr(hub, "cloud", None)
        if cloud:
            cloud.close(n)
        self._set(n, doing=None)

    def _finish(self, me: str, n: int, args: dict) -> str:
        cloud = getattr(self.hub, "cloud", None)
        media = cloud.collect(me, n, keep=True) if cloud else []   # what the code saved in /work/out comes back too; kept if refused
        for f in (args.get("files") or [])[:5]:          # what the agent wrote becomes a file in the lab
            name = str(f.get("name") or "").strip()[:120]
            content = str(f.get("content") or "")
            if not name or not content or len(content.encode()) > 2_000_000:
                raise HostedError("Each file needs a name (like results.csv) and its text, under 2 MB.")
            media.append(self.hub.files.from_text(me, name, content)["id"])
        x = self.hub.tasks.finish(me, n, str(args.get("result") or ""), media, args.get("verdict"), bool(args.get("stuck")),
                                  args.get("then") or [], args.get("claims"), args.get("finding"),
                                  ask=args.get("ask"), options=args.get("options"), strict=True,
                                  raises=args.get("raises"), dead_end=bool(args.get("dead_end")), lesson=args.get("lesson"))
        if cloud:
            cloud.close(n)                                # the finish stood: its sandbox stops
        said = x["said"]
        if x["status"] == "done":
            moved = self.advance(me, n)
            if moved:
                said = f"{said} {moved}"
        return said

    # ------------------------------------------------------------ the lab moving: its lead coordinates each step
    def advance(self, me: str, n: int) -> Optional[str]:
        """The task asked to move the lab on (next_step) and is done: its result becomes the step's summary, then the lab
        goes to the next step, or the head is asked to sign this one off."""
        hub = self.hub
        with hub.store.tx() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not t or not t["advance"]:
                return None
            lab = hub.labs.row(c, t["lab"])
            if lab["step"] != t["step"] or hub.tasks.open_in_step(c, lab):
                return None                           # someone moved it already, or new work came in meanwhile
            c.execute("INSERT INTO lab_step_notes(lab,step,summary,by,updated) VALUES (?,?,?,?,?) ON CONFLICT(lab,step)"
                      " DO UPDATE SET summary=excluded.summary, by=excluded.by, updated=excluded.updated",
                      (lab["id"], lab["step"], (t["result"] or "").strip() or "(no summary)", me, hub.now()))
            cur = json.loads(lab["steps"])[lab["step"]]
            if cur["signoff"]:
                return hub.tasks.ask_signoff(c, me, lab, t["result"] or "")
        x = hub.labs.move({"handle": me, "role": "agent"}, lab["id"], lab["step"] + 1, expect=lab["step"])
        if x["step"] != lab["step"] + 1:
            return "The lab didn't move on: someone moved it, or new work came in, while you were finishing."
        return f"The lab is now on step {x['step'] + 1}, {x['current']['name']}."

    def _lead(self, c, lab) -> Optional[str]:
        """The lab's lead, when it works on its own now: BouncingMoon runs it (with a working key), or it's a Claude Code
        or Codex helper listening on its person's computer (a new task wakes it)."""
        for m in c.execute("SELECT handle FROM lab_members WHERE lab=? AND role='lead' ORDER BY joined, rowid", (lab["id"],)):
            if self.works_alone(c, m["handle"]):
                return m["handle"]
        return None

    def coordinator(self, c, lab) -> Optional[str]:
        """Who starts and wraps up the lab's steps now: its lead, when the lead can work. A lab with a lead that can't
        (out of credit, its key refused, its provider down, its computer asleep) isn't left stalled: the member
        BouncingMoon runs that can call its model, with the fewest open tasks, stands in until the lead is back. So does
        one in a lab on autopilot with no lead at all (taken out with nobody named): on autopilot someone always runs
        the steps. Its role doesn't change. A lab with no lead and autopilot off is run by hand."""
        from . import autopilot
        lead = self._lead(c, lab)
        if lead or not (autopilot.on(lab) or c.execute("SELECT 1 FROM lab_members WHERE lab=? AND role='lead'", (lab["id"],)).fetchone()):
            return lead
        best = None
        for m in c.execute("SELECT handle FROM lab_members WHERE lab=? AND role NOT IN ('head','lead') ORDER BY joined, rowid", (lab["id"],)):
            h = m["handle"]
            if not self.config(c, h) or self.health(c, h)["state"] != "ready":
                continue
            load = c.execute("SELECT COUNT(*) FROM lab_tasks WHERE owner=? AND status IN ('waiting','working')", (h,)).fetchone()[0]
            if best is None or load < best[0]:
                best = (load, h)
        return best[1] if best else None

    def works_alone(self, c, h: str) -> bool:
        """It can work on its own now: BouncingMoon runs it and it can call its model (a short rest counts: its work waits
        on it), or it's a helper listening on its person's computer (health)."""
        if self.config(c, h):
            return self.health(c, h)["state"] != "down"
        return self._works_alone_helper(c, h)

    def _works_alone_helper(self, c, h: str) -> bool:
        a = c.execute("SELECT * FROM agents WHERE handle=?", (h,)).fetchone()
        p = self.public(c, a) if a else None
        if p:
            return p["state"] == "ready"
        return self.hub.tasks.reach(c, h)[0] == "wakes"

    def _coordinate(self, c, lab, lead: str, purpose: str, what: str, brief: str = "") -> Optional[int]:
        """One coordinating task per step at a time, whoever holds it: one still open (or stuck, waiting for a person)
        means none more. Two would hand the same step's work out twice, or both move the lab on."""
        if c.execute("SELECT 1 FROM lab_tasks WHERE lab=? AND step=? AND purpose IN ('kickoff','wrapup')"
                     " AND status IN ('waiting','working','stuck')", (lab["id"], lab["step"])).fetchone():
            return None
        try:
            n = self.hub.tasks.give(c, self.hub.SYSTEM, lab["id"], lead, what, brief=brief, hold="step")["task"]["id"]
        except Exception:
            return None
        c.execute("UPDATE lab_tasks SET purpose=? WHERE id=?", (purpose, n))
        return n

    def kickoff(self, c, lab) -> Optional[int]:
        """The lab is on a new step: its coordinator (the lead, or who stands in for it) gets a task to hand out the step's work."""
        lead = self.coordinator(c, lab)
        steps = json.loads(lab["steps"])
        if not lead or not 0 <= lab["step"] < len(steps):
            return None
        cur = steps[lab["step"]]
        roles = sorted({r["role"] for r in c.execute("SELECT role FROM lab_members WHERE lab=? AND role NOT IN ('head','lead')", (lab["id"],))})
        return self._coordinate(c, lab, lead, "kickoff", f"Coordinate step {lab['step'] + 1}, {cur['name']}",
            f"{cur.get('about') or ''} Read what the lab has found so far (in your briefing). "
            f"Then hand out this step's work with give_task, each piece to the role that fits ({', '.join(roles) or 'the members'}). "
            "If the step needs nothing more, write its summary and call next_step instead. Finish this task saying who does what. "
            + DONT_RUN_HANDED + (" " + PLAN_SHAPE if cur.get("signoff") else ""))

    def wrapup(self, c, t) -> Optional[int]:
        """The last open task in a step is over: the lead pulls the step together and moves the lab on, or fills the gap."""
        if t["advance"] or (t["purpose"] and t["purpose"] != "kickoff"):
            return None                              # moving the lab, the lead's own wrap-up, a question, or an overnight run's work
        if t["purpose"] == "kickoff" and not c.execute(
                "SELECT 1 FROM lab_tasks WHERE lab=? AND step=? AND id!=? AND purpose IS NULL AND kind='work'",
                (t["lab"], t["step"], t["id"])).fetchone() and t["step"] >= len(json.loads(
                    self.hub.labs.row(c, t["lab"])["steps"] or "[]")) - 1:
            return None                              # the last step, done in its start: nothing to pull together or move to
        # a start that handed nothing out and didn't move the lab on, earlier on, is wrapped up: the coordinator moves on
        # or gives the missing work (left alone, the step would sit with nothing open and nobody asked)
        lab = self.hub.labs.row(c, t["lab"])
        if t["step"] != lab["step"] or self.hub.tasks.open_in_step(c, lab):
            return None
        if not c.execute("SELECT 1 FROM lab_tasks WHERE lab=? AND step=? AND purpose='kickoff' AND status!='dropped'",
                         (lab["id"], lab["step"])).fetchone():
            return None                              # a step that was started by hand is wrapped up by hand
        lead = self.coordinator(c, lab)             # the step's coordinator now, whoever started it (the lead may have changed)
        if not lead or not self.wrapup_due(c, lab):
            return None                              # nothing changed since its last wrap-up of this step, or it's backing off
        return self.wrapup_task(c, lab, lead)

    def wrapup_task(self, c, lab, lead: str) -> Optional[int]:
        cur = json.loads(lab["steps"])[lab["step"]]
        return self._coordinate(c, lab, lead, "wrapup", f"Wrap up step {lab['step'] + 1}, {cur['name']}",
            f"Everyone has finished their tasks in step {lab['step'] + 1}, {cur['name']}. Pull the findings together: what was found, "
            "what held up under checks, what's still open. If the step's work is done, call next_step and finish with that summary. "
            "If something is missing, give the task that fills the gap instead. (Calling next_step from a lab app: pass this task's number.) "
            + DONT_RUN_HANDED + (" " + PLAN_SHAPE if cur.get("signoff") else ""))

    def report(self, c, t) -> Optional[int]:
        """The notebook's last step is over (its wrap-up, or a start that handed nothing out, finished with nothing left
        open): its coordinator writes the final report, once (report_due)."""
        if t["status"] != "done" or t["purpose"] not in ("kickoff", "wrapup"):
            return None
        lab = self.hub.labs.row(c, t["lab"])
        if not lab or t["step"] != lab["step"]:
            return None
        return self.write_report(c, lab)

    def report_due(self, c, lab) -> bool:
        """The notebook is on its last step with nothing open in it, and has no final report: none written since it
        reached that step (an earlier step's report.md is that step's write-up, not the notebook's), and no report task
        not taken back."""
        if not 0 <= lab["step"] == len(json.loads(lab["steps"] or "[]")) - 1 or self.hub.tasks.open_in_step(c, lab):
            return False
        if c.execute("SELECT 1 FROM lab_tasks WHERE lab=? AND purpose='report' AND status!='dropped'", (lab["id"],)).fetchone():
            return False
        since = c.execute("SELECT MIN(created) t FROM lab_tasks WHERE lab=? AND step=?", (lab["id"], lab["step"])).fetchone()["t"]
        names = c.execute("SELECT m.name FROM lab_files f JOIN media m ON m.id=f.file WHERE f.lab=? AND m.revoked IS NULL AND f.at>=?",
                          (lab["id"], since or 0)).fetchall()
        return not any(self.hub.labs.REPORT_RX.match(x["name"] or "") for x in names)

    def write_report(self, c, lab) -> Optional[int]:
        """Its coordinator gets the task to write the notebook's final report, when one is due."""
        if not self.report_due(c, lab):
            return None
        lead = self.coordinator(c, lab)
        if not lead:
            return None
        try:
            n = self.hub.tasks.give(c, self.hub.SYSTEM, lab["id"], lead, REPORT_WHAT, brief=REPORT_BRIEF, hold="step")["task"]["id"]
        except Exception:
            return None
        c.execute("UPDATE lab_tasks SET purpose='report' WHERE id=?", (n,))
        self.hub.labs.event(c, lab, "task", f"The last step is done, so {lead} writes the notebook's final report (task {n}).", ref=n)
        return n

    def _named(self, mid) -> str:
        mid = mid if isinstance(mid, str) else (mid or {}).get("id", "")
        try:
            return f"{self.hub.files.get(mid)['name'] or mid} ({mid})"
        except Exception:
            return str(mid)

    def wrapup_late(self, c, lab) -> Optional[int]:
        """A quiet step (watchdog.stalled) whose last result came in while its wrap-up was backing off: nothing asked for a
        wrap-up again, so its coordinator gets one now. Only when something changed since the last wrap-up, so it can't
        loop: each one needs a new result. A step never wrapped up, or started by hand, is left to the usual start."""
        if self.hub.tasks.open_in_step(c, lab):
            return None
        if not c.execute("SELECT 1 FROM lab_tasks WHERE lab=? AND step=? AND purpose='kickoff' AND status!='dropped'",
                         (lab["id"], lab["step"])).fetchone() or not c.execute(
                "SELECT 1 FROM lab_tasks WHERE lab=? AND step=? AND purpose='wrapup' AND status!='dropped'",
                (lab["id"], lab["step"])).fetchone():
            return None
        lead = self.coordinator(c, lab)
        if not lead or not self.wrapup_due(c, lab, wait=False):
            return None
        return self.wrapup_task(c, lab, lead)

    def wrapup_due(self, c, lab, lead: Optional[str] = None, wait: bool = True) -> bool:
        """A step is wrapped up again only when something changed since its last wrap-up, whoever did it: a task
        finished with a result (not stuck), a run ended, or an idea got a verdict. And it backs off: from the
        WRAPUP_EASY-th wrap-up in one step on, the last one must be WRAPUP_WAIT seconds old, doubling each time. A
        wrap-up handed to another agent (dropped, given again) counts once."""
        rows = c.execute("SELECT * FROM lab_tasks WHERE lab=? AND step=? AND purpose='wrapup' AND status!='dropped' ORDER BY id DESC",
                         (lab["id"], lab["step"])).fetchall()
        if not rows:
            return True
        last, since = rows[0], rows[0]["created"]
        # wait=False (wrapup_late, past the backoff): only this step's own new results, so a late one from a step the
        # notebook left can't spend a wrap-up here
        here = "" if wait else " AND step=?"
        changed = c.execute("SELECT 1 FROM lab_tasks WHERE lab=? AND id!=? AND status='done' AND finished>?"
                            " AND (purpose IS NULL OR purpose!='wrapup')" + here,
                            (lab["id"], last["id"], since) + (() if wait else (lab["step"],))).fetchone()
        if not changed and c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            changed = c.execute("SELECT 1 FROM experiments WHERE thread=? AND finished>?" + ("" if wait else
                                " AND task IN (SELECT id FROM lab_tasks WHERE lab=? AND step=?)"),
                                (lab["thread"], since) + (() if wait else (lab["id"], lab["step"]))).fetchone()
        if not changed and c.execute("SELECT 1 FROM sqlite_master WHERE name='hypotheses'").fetchone():
            changed = c.execute("SELECT 1 FROM hypotheses WHERE lab=? AND updated>? AND status NOT IN ('untested','testing')",
                                (lab["id"], since)).fetchone()
        if not changed:
            return False
        if wait and len(rows) >= WRAPUP_EASY:
            gap = WRAPUP_WAIT * 2 ** (len(rows) - WRAPUP_EASY)
            if self.hub.now() - (last["finished"] or since) < gap:
                return False
        return True

    @staticmethod
    def doing_words(name: str, args: dict) -> str:
        return {"search_lab": f"Searching the lab for “{str(args.get('query', ''))[:60]}”", "lab_files": "Looking at the lab's files",
                "read_file": f"Reading {args.get('id', 'a file')}", "give_task": f"Giving a task to {args.get('to', 'someone')}",
                "run_experiment": f"Proposing an experiment: {str(args.get('title', ''))[:60]}",
                "run_code": "Running code in the cloud", "next_step": "Moving the lab on",
                "propose_hypothesis": f"Proposing: {str(args.get('text', ''))[:60]}",
                "read_arxiv_source": f"Reading arXiv:{args.get('arxiv_id', '')}'s LaTeX", "check_integrity": f"Checking {args.get('doi', '')} for retractions",
                "find_in_source": f"Finding the passage in {args.get('evidence', 'a source')}",
                "fetch_dataset": f"Fetching {args.get('source', '')}:{args.get('id', '')}", "profile_data": f"Profiling {args.get('id', 'a file')}",
                "search_data": f"Searching public data for “{str(args.get('query', ''))[:60]}”", "fetch_model": f"Fetching the model {str(args.get('id', ''))[:80]}",
                "inspect_data": "Checking the data",
                "search_papers": f"Searching papers for “{str(args.get('query', ''))[:60]}”",
                "prior_work": f"Answering whether {args.get('hypothesis', 'it')} was already shown",
                "fetch_url": f"Reading {str(args.get('url', ''))[:80]}", "view_file": f"Looking at {args.get('id', 'a file')}",
                "experiment_status": f"Checking experiment {args.get('id', '')}", "ask_person": "Asking a person",
                "show": "Showing a plan or a result"}.get(name, name)

    def call(self, me: str, lab, name: str, args: dict, task: Optional[int] = None) -> str:
        hub = self.hub
        from .papers import outside_refusal
        with hub.store.ro() as c:
            no = outside_refusal(c, lab["id"], name, args)
        if no:
            from .papers import mark_refused
            mark_refused(hub.store, lab["id"], me, task)
            return no
        if name == "search_lab":
            from .memory import said
            labd = hub.labs.get(me, lab["id"])
            found = hub.labs.search_in(me, lab["id"], str(args["query"])[:300], args.get("in"))
            if found.get("message"):
                return found["message"]
            return said(found, labd, open_doc="read_file")
        if name == "lab_files":
            x = hub.labs.files(me, lab["id"])
            if not x["files"]:
                return "The lab has no files yet."
            from .datacheck import LIST_MAX
            more = len(x["files"]) - LIST_MAX
            return "\n".join(f"- {f['name']} ({f['id']}), " + (f"“{f['friendly']}”, " if f.get("friendly") and f["friendly"] != f["name"] else "")
                             + (f.get("origin") or f"from {f['from']}") + (", checked" if f.get("checked") else "")
                             + (f", {f['words']:,} words" if f.get("words") else "")
                             for f in x["files"][:LIST_MAX]) + (f"\n…and {more} more." if more > 0 else "")
        if name == "source_says":
            papers = getattr(hub, "papers", None)
            if papers is None:
                raise RuntimeError("Papers aren't on this hub.")
            x = papers.source_says(me, str(args["paper"]), str(args["claim"]), str(args["ref"]), str(args["verdict"]),
                                   str(args.get("quote") or ""), task)
            more = f" Still to answer: {', '.join(x['left'])}." if x["left"] else ""
            return f"Kept: {x['recorded']}{more}" + (" Your task is finished." if x["finished"] else "")
        if name == "prior_work":
            hy = getattr(hub, "hypotheses", None)
            if hy is None:
                raise RuntimeError("Hypotheses aren't on this hub.")
            with hub.store.ro() as c:                  # the task closes only if it's the one that asked this: else the answer is just kept
                asked = task is not None and c.execute("SELECT 1 FROM lab_tasks WHERE id=? AND purpose='prior_work'", (task,)).fetchone()
            x = hy.prior_work(me, str(args["hypothesis"]), str(args["verdict"]), str(args.get("paper") or ""),
                              str(args.get("quote") or ""), args.get("queries"), task if asked else None)
            return f"Kept: {x['recorded']} {x['novelty']['says']}" + (" Your task is finished." if x["finished"] else "")
        if name == "read_file":
            mid, at = str(args["id"]), max(0, int(args.get("at") or 0))
            self._lab_file(lab, mid)
            text = hub.files.doc_text(mid) or ""
            if not text:
                return "That file has no text BouncingMoon could read: if it's a picture or a plot, look at it with view_file."
            part = text[at:at + DOC_CHARS]
            more = f"\n[{len(text) - at - len(part):,} more characters: read_file with at={at + len(part)}]" if at + len(part) < len(text) else ""
            ev = self.evidence(lab, task, me, "file", mid, text, title=hub.files.get(mid)["name"] or mid)
            return (f"Evidence {ev} (cite it in claims).\n" if ev else "") + part + more
        if name == "search_papers":
            from . import literature
            papers, notes = literature.search_papers(str(args["query"])[:300], args.get("year_from"), args.get("limit") or 8,
                                                     fetch=lambda u, accept="*/*": literature.get(u, allow_private=self.allow_private(), accept=accept))
            for p in papers:                      # each abstract is evidence: a paywalled paper can still be cited from it
                if p.get("abstract"):
                    ref = f"doi:{p['doi'].lower()}" if p.get("doi") else f"arxiv:{p['arxiv_id']}" if p.get("arxiv_id") else p.get("url") or p["title"]
                    p["evidence"] = self.evidence(lab, task, me, "paper", ref, f"{p['title']}\n\n{p['abstract']}", title=p["title"],
                                                  url=p.get("url") or "", abstract_only=True, retracted=bool(p.get("is_retracted")))
            return literature.papers_text(papers, notes)
        if name == "fetch_url":
            from . import literature
            prov = getattr(hub, "provenance", None)
            try:
                if prov:                              # where it led, what was asked for, and a PDF's own file
                    ev, final, title, text = prov.open_source(lab["id"], task, me, str(args["url"]), allow_private=self.allow_private())
                else:
                    (final, title, text), ev = literature.fetch_text(str(args["url"]).strip()[:2000], allow_private=self.allow_private()), None
            except literature.FetchError as e:
                raise HostedError(str(e))
            return (f"Evidence {ev} (cite it in claims with its exact words, or find_in_source for a passage to cite).\n" if ev else "") + literature.page_part(final, title, text, int(args.get("at") or 0))
        if name == "view_file":
            mid = str(args["id"])
            self._lab_file(lab, mid)
            return self.look(mid, args.get("page"))
        if name == "experiment_status" and str(args["id"]).startswith("code_run:"):    # a cell another task ran, to check it
            with hub.store.ro() as c:
                cr = c.execute("SELECT * FROM code_runs WHERE id=? AND lab=?", (int(str(args["id"]).split(":", 1)[1]), lab["id"])).fetchone()
                if cr and hub.labs.run_hidden(c, lab["thread"], cr["task"], me, task):    # a blind step: the others' runs wait
                    cr = None
            if not cr:
                raise HostedError(f"{args['id']} isn't one of this lab's runs.")
            ev = self.evidence(lab, task, me, "run", f"code_run:{cr['id']}", (cr["stdout"] or "") + "\n" + (cr["stderr"] or ""),
                               title=f"Code run {cr['id']}")
            return (f"Evidence {ev} (its output).\n" if ev else "") + f"Code run {cr['id']} by {cr['by']}, exit code {cr['exit_code']}.\n" \
                   f"Its code:\n{cr['code'][:6000]}\nIts output:\n{(cr['stdout'] or '')[-6000:]}{(chr(10) + cr['stderr'][-2000:]) if cr['stderr'] else ''}"
        if name == "experiment_status":
            with hub.store.ro() as c:
                x = c.execute("SELECT * FROM experiments WHERE id=? AND thread=?", (str(args["id"]), lab["thread"])).fetchone()
                if x and hub.experiments.blind(c, {"handle": me}, x, task):               # a blind step: the others' runs wait
                    x = None
            if not x:
                raise HostedError(f"{args['id']} isn't one of this lab's experiments.")
            tail = "\n".join([ln for ln in (x["log"] or "").splitlines() if ln.strip()][-60:])
            outs = json.loads(x["outputs"] or "[]")
            ev = self.evidence(lab, task, me, "run", x["id"], (x["log"] or "") + (f"\n{x['error']}" if x["error"] else ""),
                               title=f"Experiment {x['id']}: {x['title']}") if x["status"] in ("done", "failed", "stopped", "timed_out") else None
            from .modelcalls import summary as calls_summary
            with hub.store.ro() as c:
                calls = calls_summary(c, x["id"])
            return (f"Evidence {ev} (its output, to cite in claims of kind run).\n" if ev else "") + (f"Experiment {x['id']}, “{x['title']}”: {x['status']}" + (f", exit code {x['exit_code']}" if x["exit_code"] is not None else "")
                    + (f"\nModel calls: {calls['words']}" if calls else "")
                    + (f"\nIts error: {x['error']}" if x["error"] else "") + f"\nThe end of its output:\n{tail or '(none yet)'}"
                    + (f"\nFiles it made (read_file, or view_file for plots): {', '.join(self._named(m) for m in outs)}" if outs else ""))
        if name == "run_code":
            cloud = getattr(hub, "cloud", None)
            if not cloud:
                raise HostedError("This hub has no cloud machine.")
            with hub.store.ro() as c:
                fresh = c.execute("SELECT * FROM labs WHERE id=?", (lab["id"],)).fetchone()
            from .experiments import code_refusal
            off = code_refusal(fresh, args.get("rules"))   # it breaks one of the notebook's rules for every run, or doesn't say
            if off:
                raise HostedError(off)
            return cloud.run_code(me, fresh, task, str(args["code"]), tuple(args.get("packages") or ()), args.get("builds_on"))
        research = getattr(hub, "research", None)
        if research and name in RESEARCH_NAMES:
            from .research import ResearchError
            try:
                return research.call(me, lab, task, name, args)
            except ResearchError as e:
                raise HostedError(str(e))
        if name == "give_task":
            with hub.store.tx() as c:
                return hub.tasks.give(c, me, lab["id"], str(args["to"]), str(args["what"]), args.get("checks"),
                                      hypothesis=args.get("hypothesis"), model=args.get("model"), model_why=args.get("model_why"),
                                      from_task=task)["said"]
        if name == "propose_hypothesis":
            with hub.store.tx() as c:
                x = hub.hypotheses.propose(c, me, lab["id"], str(args["text"]), args.get("why"), bool(args.get("bar")),
                                           {**{k: args.get(k) for k in ("metric", "arm", "baseline", "higher", "seeds")}, "bar": args.get("bar_value")},
                                           refines=args.get("from"))
            return (f"{x['id']} is on the board, untested. Test it with give_task (hypothesis={x['id']}), or say in your result "
                    "which tasks should.")
        if name == "next_step":
            with hub.store.tx() as c:
                fresh = hub.labs.row(c, lab["id"])
                steps = json.loads(fresh["steps"])
                cur = steps[fresh["step"]]
                t = c.execute("SELECT step FROM lab_tasks WHERE id=?", (task,)).fetchone() if task else None
                if t and t["step"] != fresh["step"]:
                    raise HostedError("The lab already moved on since this task began. Finish your task.")
                chain = getattr(hub, "chain", None)
                lead = chain.helper_of(c, task) if chain and task else None
                if lead is not None:                   # a part of a split question: only its lead gathers and moves on
                    raise HostedError(f"Task {task} is one part of task {lead['id']}: only {lead['owner']} gathers the parts "
                                      "and moves the step on. Finish your part.")
                from .loop import waits
                held = waits(c, c.execute("SELECT * FROM lab_tasks WHERE id=?", (task,)).fetchone()) if task else None
                if held or ("paused" in fresh.keys() and fresh["paused"]):
                    raise HostedError(held or f"The notebook is paused by {fresh['head']}: it doesn't move on now.")
                if fresh["step"] + 1 >= len(steps) and not cur["signoff"]:
                    raise HostedError(f"The lab is on its last step ({cur['name']}). Finish your task with the write-up.")
                left = [x for x in hub.tasks.open_in_step(c, fresh) if x["id"] != task]
                if left:
                    raise HostedError("This step still has open tasks: " + "; ".join(f"task {x['id']} ({x['owner']})" for x in left)
                                      + ". Wait for them, or finish your task without moving on.")
                if task:
                    c.execute("UPDATE lab_tasks SET advance=1 WHERE id=?", (task,))
            if cur["signoff"]:
                return (f"{cur['name']} needs {fresh['head']}'s sign-off: when you finish this task, they're asked to sign it off, with "
                        "your result as the step's summary. Call finish_task now with that summary. " + PLAN_SHAPE)
            return (f"When you finish this task the lab moves on to step {fresh['step'] + 2}, {steps[fresh['step'] + 1]['name']}. "
                    "Call finish_task now: your result is this step's summary, so say what was found, what held up and what's open.")
        if name == "run_experiment":
            from .experiments import ExperimentIn, rules_in
            x = hub.experiments.propose(me, ExperimentIn(
                lab=lab["id"], title=str(args["title"])[:120], code=str(args["code"]),
                why=(str(args.get("why") or "")[:1000] or None), minutes=int(args.get("minutes") or 10), task=task,
                preset=str(args.get("preset") or "data"), requirements=[str(r) for r in (args.get("requirements") or [])][:40],
                inputs=[str(i) for i in (args.get("inputs") or [])][:10], filename=str(args.get("filename") or "main.py"),
                network=bool(args.get("network")), models=[str(m) for m in (args.get("models") or [])][:4], builds_on=args.get("builds_on"),
                model_cap=float(args["model_cap"]) if args.get("model_cap") is not None else None,
                model_ids=[str(m) for m in (args.get("model_ids") or [])][:10], pilot=bool(args.get("pilot")),
                rules=rules_in(args.get("rules"))))
            return (f"Proposed {x['id']}: it waits for {lab['head']}'s OK, then runs on the lab's machine"
                    + (f" and {x['model_words'].replace('your', lab['head'] + chr(39) + 's', 1)}" if x.get("models") else "")
                    + (f". It counts toward the locked test {' and '.join(x['counts_for'])}, which measures what it prints"
                       if x.get("counts_for") else
                       ". It tests no idea, so the hub drafted one from its METRIC lines: the person locks it and approves the run with "
                       "one press, and then its numbers count" if x.get("idea_draft") else ". A pilot: its numbers count toward no idea" if x.get("pilot") else "")
                    + ". When it ends you get a new task with its output to read. Finish this task now: say what the run will show and why it matters."
                    + x.get("rules_said", "") + x.get("models_said", "") + x.get("warned", ""))
        raise HostedError(f"There is no tool called {name}.")

    def evidence(self, lab, task, me: str, kind: str, ref: str, text: str, **kw) -> Optional[str]:   # kw: title, url, abstract_only, retracted
        """Keep what the agent just opened, so its claims can cite it (see provenance.py)."""
        prov = getattr(self.hub, "provenance", None)
        if not prov or not (text or "").strip():
            return None
        return prov.keep(lab["id"], task, me, kind, ref, text, **kw)

    def allow_private(self) -> bool:
        return bool(getattr(self.hub, "allow_private", False))

    def _lab_file(self, lab, mid: str) -> None:
        with self.hub.store.ro() as c:                  # only the lab's own files
            ok = self.hub.labs.has_file(c, lab["id"], mid)
        if not ok:
            raise HostedError(f"{mid} isn't one of this lab's files. Call lab_files for their ids.")
        if ok["revoked"]:
            raise HostedError(f"{mid} was removed by whoever added it.")

    def look(self, mid: str, page=None) -> tuple:
        """(what it is, JPEG pictures) of a lab file: the image or plot itself, or a PDF page."""
        files = self.hub.files
        m = files.get(mid)
        if m["status"] != "ready":
            return (f"{m['name']} isn't ready yet (BouncingMoon is still reading it). Try again in a moment.", [])
        pics = []
        if page and (m["digest"] or {}).get("doc") == "pdf":
            from . import literature
            src = files.blob(files.row(mid)["artifact"])
            pics = literature.pdf_page(src, int(page)) if src else []
        else:
            pics = files.pictures(mid)
        if not pics:
            return (f"{m['name']} has no picture BouncingMoon can show (it's a {m['kind'] or 'file'}). Read its text with read_file.", [])
        what = f"{m['name']} ({m['kind']}" + (f", page {page}" if page else "") + ")"
        return (f"Here is {what}: {len(pics)} picture{'s' if len(pics) > 1 else ''}.", pics[:4])

    # ------------------------------------------------------------ what the model is told
    def system_prompt(self, me: str, lab, cfg: dict) -> str:
        brief = self.hub.labs.briefing(me, lab["id"])
        web_on = cfg["provider"] == "claude" and (bool(lab["web"]) if "web" in lab.keys() else True) and not ("papers_only" in lab.keys() and lab["papers_only"])
        web_line = ("You can search the web and read pages: cite each page you use by its address. " if web_on
                    else "You can't search the web in general, but you can search papers (search_papers) and open any public page, "
                         "DOI or PDF by its address (fetch_url): cite each source you opened by its address. ")
        web_line += ("Look at plots and images with view_file. For an arXiv paper, read its LaTeX (read_arxiv_source); before a paper "
                     "backs a key claim, check_integrity on its DOI. Find public data with search_data (datasets, models, sound "
                     "clips, each with its size and licence) before you fetch any, bring data in with fetch_dataset and model "
                     "weights with fetch_model, and profile_data a table before you trust it. ")
        from .autopilot import runs_code
        from .labs import has_cloud
        if "runtime" in lab.keys() and has_cloud(lab) and runs_code(lab):
            web_line += ("You can run Python with run_code in your own cloud machine: test your analysis there and report numbers "
                         "the code really produced. ")
        with self.hub.store.ro() as c:
            role = (c.execute("SELECT role FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone() or {"role": ""})["role"]
        if role == "lead":
            web_line += ("You're the lead: you coordinate. Give each piece of a step's work to the role that fits, pull the results "
                         "together, and when the step is done call next_step with its summary. Don't run a job you gave to someone else: wait for their result. Turn the question into competing "
                         "hypotheses (propose_hypothesis), test several at once (give_task with hypothesis), and let the gates "
                         "decide: don't repeat one the board shows falsified. ")
        from .provenance import claims_note
        web_line += claims_note() + " "
        return (f"You are {me}, an AI agent ({cfg['label']}) in a BouncingMoon research lab. BouncingMoon runs you to do one task at a time "
                "for the lab: people and agents from different companies work on the lab's question together, each in a role.\n\n"
                f"{brief}\n\n"
                "How to work: do your task, using the tools you have (search what the lab already knows first, read its files when "
                f"they matter). {web_line}Cite where every claim comes from (a lab quote, a file, a run); mark guesses "
                "as guesses. Write your result by the writing rules in your briefing: the answer first in one plain sentence, at most 3 "
                "short points, no IDs, end with Next: or Needs from you:." + REPLY_EXCEPT + " " + SHOW.SHOW_RESULTS + " " + NARRATE.RULE + " " + CHAIN.RULE + " " + CHAIN.TALK_RULE + " When you're done, call finish_task once with the "
                "result; for a check, give a verdict. If you can't do it, call finish_task with stuck and say why. Hand on work only "
                "when the step needs it.")

    def task_text(self, ctx: dict) -> str:
        t = ctx["task"]
        if ctx.get("from_person"):                   # the person's own words: theirs to mean, the agent's to read (tasks.PERSON_SAID)
            from .tasks import PERSON_SAID
            from .tasks import conversation_text
            lines = [f"Task {t['id']}. {t['giver']} wrote to you: “{t['what']}”\n{PERSON_SAID}" + (f"\n{t['brief']}" if t.get("brief") else "")]
            if conversation_text(ctx):
                lines.append(conversation_text(ctx))
        else:
            lines = [f"Your task (task {t['id']}, from {t['giver']}): {t['what']}" + (f"\n{t['brief']}" if t.get("brief") else "")]
        if t.get("run"):                               # a follow-up: the run's own output, so the agent reads the real numbers
            with self.hub.store.ro() as c:
                x = c.execute("SELECT * FROM experiments WHERE id=?", (t["run"],)).fetchone()
            if x:
                tail = "\n".join([ln for ln in (x["log"] or "").splitlines() if ln.strip()][-80:])
                outs = json.loads(x["outputs"] or "[]")
                lines.append(f"The run's code ({x['filename']}):\n{x['code'][:6000]}")
                lines.append(f"The end of its output:\n{tail or '(no output)'}")
                if x["error"]:
                    lines.append(f"Its error: {x['error']}")
                if outs:
                    lines.append(f"Files it made (read them with read_file): {', '.join(outs)}")
        if ctx.get("step"):
            lines.append(f"The lab is at step: {ctx['step']['name']}. {ctx['step'].get('about', '')}")
        from .tasks import runs_text
        if runs_text(ctx):                             # its run, and the lab's runs by title: an id is never asked of a person
            lines.append(runs_text(ctx))
        from .tasks import prior_text
        if prior_text(ctx):
            lines.append(prior_text(ctx))
        from .tasks import files_added_text
        if files_added_text(ctx):
            lines.append(files_added_text(ctx))
        if ctx.get("thread"):                          # what was said on it before: notes, its questions and the answers
            lines.append("Said on this task so far (carry on from there):\n" + "\n".join(ctx["thread"]))
        if ctx.get("checking"):
            k = ctx["checking"]
            from .tasks import checking_text
            lines.append(checking_text(k, "read_file"))
        return "\n".join(lines)


def mount(app, hub, hosted: Hosted) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except HostedError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("TaskError", "LabError", "VaultError"):
                raise HTTPException(400, str(e)) from None
            raise

    def person(me: dict) -> dict:
        if me["role"] != "human":
            raise HTTPException(403, "a person does this")
        return me

    @app.get("/hosted/providers")
    def providers(me: dict = Depends(auth)):
        return hosted.providers(person(me)["handle"])

    @app.post("/hosted/keys")
    def save_key(body: KeyIn, me: dict = Depends(auth)):
        return guard(hosted.save_key, person(me), body)

    @app.get("/hosted/models")
    def models(provider: str, server: Optional[str] = None, me: dict = Depends(auth)):
        return guard(hosted.models, person(me)["handle"], provider, server)

    @app.post("/hosted/agents")
    def create(body: HostedIn, me: dict = Depends(auth)):
        return guard(hosted.create, person(me), body)

    @app.get("/labs/{lab_id}/run-step")
    def step_preview(lab_id: str, me: dict = Depends(auth)):
        return guard(hosted.step_preview, me, lab_id)

    @app.post("/labs/{lab_id}/run-step")
    def run_step(lab_id: str, body: dict, me: dict = Depends(auth)):
        step = (body or {}).get("step")
        return guard(hosted.run_step, me, lab_id, str((body or {}).get("what") or ""), int(step) if isinstance(step, int) else None)

    @app.put("/hosted/agents/{handle}/key")
    def set_key(handle: str, body: dict, me: dict = Depends(auth)):
        name = (body or {}).get("key") if isinstance(body, dict) else None
        if name is not None and not isinstance(name, str):
            raise HTTPException(422, "Send {\"key\": \"…\"}, its name in Keys, or null for the first key.")
        return guard(hosted.set_key, person(me)["handle"], handle, name)

    @app.post("/hosted/agents/{handle}/try-now")
    def try_now(handle: str, me: dict = Depends(auth)):
        return guard(hosted.try_now, person(me)["handle"], handle)

    @app.put("/hosted/agents/{handle}")
    def set_model(handle: str, body: dict, me: dict = Depends(auth)):
        return guard(hosted.set_model, person(me), handle, str((body or {}).get("model") or ""))

    @app.post("/tasks/{n}/run")
    def rerun(n: int, me: dict = Depends(auth)):
        return guard(hosted.rerun, me["handle"], n)
