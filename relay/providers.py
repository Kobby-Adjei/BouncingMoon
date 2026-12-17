"""The apps BouncingMoon knows, in one place: how each is named, how it is recognised, and its logo.

The connector reads the name an app gives itself when it connects (MCP clientInfo), the Allow page
reads the name it registered with (OAuth), and the web app shows names and logos: all of them use
this table (the web app fetches it from /providers), so an app is never Muse in one place and
ChatGPT in another.

Recognition is by whole words, most specific first: "OpenAI Codex" is Codex, "Claude via MetaMCP" is
Claude, and "museum-bot" is nobody. Display only: a provider picks a logo and a label, nothing else.
The logos are LobeHub Icons (MIT); see logos/NOTICE.md.
"""
from __future__ import annotations

import re
from typing import Optional

# id, label, the handle suggested for a new agent, whole words that identify it (checked in this order)
PROVIDERS = (
    ("codex", "Codex", "codex", ("codex",)),
    ("claude", "Claude", "claude", ("claude", "anthropic")),
    ("openai", "ChatGPT", "chatgpt", ("chatgpt", "openai")),
    ("grok", "Grok", "grok", ("grok", "xai", "x.ai")),
    ("gemini", "Gemini", "gemini", ("gemini",)),
    ("cursor", "Cursor", "cursor", ("cursor",)),
    ("copilot", "Copilot", "copilot", ("copilot", "visual studio code", "vscode")),
    ("muse", "Muse", "muse", ("muse", "meta ai", "meta")),
    ("openrouter", "OpenRouter", "openrouter", ("openrouter",)),
)
# The company behind each kind of agent: two agents from the same company share a model family, so one checking the
# other isn't a rival's check (Codex and GPT are both OpenAI; Claude Code and Claude are both Anthropic).
# Cursor and Copilot run models from several companies, so they say nothing about the model family: None. OpenRouter
# also runs models from many makers, but an agent BouncingMoon runs on it has one model, whose maker is its company
# (company_of with the model: anthropic/claude-… is Anthropic).
COMPANY = {"claude": "anthropic", "claude-code": "anthropic", "codex": "openai", "openai": "openai", "gemini": "google",
           "grok": "xai", "muse": "meta"}      # never "own" (a person's own model server): its maker is unknown
# how a company reads on screen (a maker not here shows by its OpenRouter prefix)
COMPANY_NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "google": "Google", "xai": "xAI", "meta": "Meta",
                 "mistral": "Mistral AI", "alibaba": "Alibaba (Qwen)", "deepseek": "DeepSeek", "cohere": "Cohere",
                 "microsoft": "Microsoft", "amazon": "Amazon", "nvidia": "NVIDIA", "moonshot": "Moonshot AI",
                 "zhipu": "Zhipu (Z.ai)", "minimax": "MiniMax", "perplexity": "Perplexity"}


def company(provider: Optional[str]) -> Optional[str]:
    return COMPANY.get(provider) if provider else None


def company_of(provider: Optional[str], model: Optional[str] = None) -> Optional[str]:
    """The company behind an agent on this provider running this model: for OpenRouter, the model's maker. A person's own
    model server (ownmodel.py) says nothing the hub can confirm: whatever its model's id says, the server could run
    anything, so its company is unknown (None) and its check never counts as another company's for the rival gate."""
    if provider == "own":
        return None
    if provider == "openrouter":
        from .openrouter import maker_company
        return maker_company(model)
    return company(provider)


def agent_company(c, handle: Optional[str]) -> Optional[str]:
    """The company an agent's row points to, whoever said it: the model an agent BouncingMoon runs, else its provider."""
    import json
    if not handle:
        return None
    r = c.execute("SELECT * FROM agents WHERE handle=?", (handle,)).fetchone()
    if not r:
        return None
    if "hosted" in r.keys() and r["hosted"]:
        cfg = json.loads(r["hosted"])
        return company_of(cfg.get("provider"), cfg.get("model"))
    return company(r["provider"])


def known_company(c, handle: str) -> Optional[str]:
    """The company behind an agent, only when the hub knows it, the same one the app shows:
    - an agent BouncingMoon runs: its own config (on OpenRouter, its model's maker);
    - a helper (Claude Code or Codex on someone's computer): the app the helper runs, Claude Code is Anthropic and Codex
      OpenAI, unless the agent's provider names another company: then nobody can tell which, and it's None;
    - anyone else (a chat app): the provider its person or the owner set.
    An app's own name for itself, sent when it connects, doesn't count. When unsure, None: two agents never count as
    different companies on a guess."""
    import json
    r = c.execute("SELECT * FROM agents WHERE handle=?", (handle,)).fetchone()
    if not r or r["role"] != "agent":
        return None
    keys = r.keys()
    if "hosted" in keys and r["hosted"]:
        cfg = json.loads(r["hosted"])
        return company_of(cfg.get("provider"), cfg.get("model"))
    app = r["listener_app"] if "listener_app" in keys else None
    if app:
        mine = COMPANY.get(app)
        return mine if mine and (not r["provider"] or company(r["provider"]) == mine) else None
    if "provider_source" in keys and r["provider_source"] == "owner":
        return company(r["provider"])
    return None


LOGOS = ("claude", "codex", "gemini", "copilot", "muse", "openai", "grok", "cursor", "openrouter")     # files in relay/logos
_RX = [(pid, re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(w) for w in words) + r")(?![a-z0-9])"))
       for pid, _label, _handle, words in PROVIDERS]


def detect(name: Optional[str]) -> Optional[str]:
    """The provider an app's own name points to, or None."""
    n = (name or "").lower()
    return next((pid for pid, rx in _RX if rx.search(n)), None)


def label(pid: Optional[str]) -> str:
    return next((lab for p, lab, _h, _w in PROVIDERS if p == pid), "Other")


def handle_for(pid: Optional[str]) -> str:
    """A name to suggest for an agent on this app."""
    return next((h for p, _l, h, _w in PROVIDERS if p == pid), "agent")


def table() -> list:
    """What the web app needs: ids, labels, the words, and which have a logo file."""
    return [{"id": p, "label": lab, "handle": h, "words": list(w), "logo": p in LOGOS} for p, lab, h, w in PROVIDERS]


HELPER_APPS = {"claude-code": "Claude Code", "codex": "Codex"}


MACHINE_LABELS = ("Mac", "Windows PC", "Linux")      # all a helper ever says about its computer: never its host name


def machine_name(v) -> Optional[str]:
    """The kind of computer a helper runs on, as one of a few plain labels. Anything else (a host name from an older or
    odd client) is dropped, so a computer's own name never reaches the hub or anyone's screen."""
    v = " ".join(str(v or "").split()).lower()
    return next((m for m in MACHINE_LABELS if m.lower() == v), None)


def helper_blocked(r) -> bool:
    """The helper said its app can't run a task (signed out, missing, not answering). A failed last task doesn't block:
    the helper tries again. A helper that says nothing (release 13 or older) never blocks."""
    keys = r.keys()
    ok = r["listener_ok"] if "listener_ok" in keys else None
    return ok is not None and not ok and (r["listener_why"] if "listener_why" in keys else None) != "last_failed"


CLEARED_FOR = 35 * 60   # a helper checks its app every 30 min: a "not answering" said after that is a fresh one


def clear_not_answering(c, handle: str, now: float) -> bool:
    """Its helper said the app wasn't answering, and since then the app answered (its agent started a task) or its
    person pressed Try again: the hub sets that aside, so one blip (a network drop during the check) doesn't make the
    agent look dead until the helper's next check, up to half an hour later. True if there was one to set aside."""
    return c.execute("UPDATE agents SET listener_ok=1, listener_why=NULL, listener_cleared=? WHERE handle=? AND listener_ok=0"
                     " AND listener_why='not_answering'", (now, handle)).rowcount > 0


WOKEN_GRACE = 180       # a woken app that answers starts its task well within this


def stale_health(was, ok: bool, reason, now: float) -> bool:
    """The helper says "not answering" again, but only from what it found before the hub set that aside: it repeats
    its last check with every report until it checks again (after a wake, or each half hour), so the repeat is old news.
    Not once the helper has woken the app since, and the app hasn't started a task in WOKEN_GRACE: then it's dead after
    all, and the report counts. (An app that answers starts its task, which sets it aside again, after the wake.)"""
    keys = was.keys() if was is not None else ()
    cleared = was["listener_cleared"] if "listener_cleared" in keys else None
    if not (not ok and reason == "not_answering" and cleared and now - cleared < CLEARED_FOR):
        return False
    woke = was["listener_woke"] if "listener_woke" in keys else None
    return not (woke and woke > cleared and now - woke > WOKEN_GRACE)


def helper_trouble(r, whose: str) -> str:
    """What's wrong with a helper's app and how to fix it, in plain words: "Codex on your Mac is signed out. Sign in,
    then try again." `whose` is "your" or "kobby's"."""
    app = HELPER_APPS.get(r["listener_app"] or "", "Its app")
    where = f"{whose} {machine_name(r['listener_machine'] if 'listener_machine' in r.keys() else None) or 'computer'}"
    why = r["listener_why"] if "listener_why" in r.keys() else None
    if why == "signed_out":
        return f"{app} on {where} is signed out. Sign in, then try again."
    if why == "missing":
        return f"{app} isn't installed on {where} any more. Install it, then try again."
    if why == "not_answering":
        return f"{app} on {where} isn't answering. Restart it, then try again."
    if why == "limited":
        return f"{app} on {where} reached its plan's usage limit. It starts again by itself when the limit resets, or give the task to another agent."
    return f"{app} on {where} isn't working. Check it, then try again."


def twins(rows, person_of) -> set:
    """Helpers of one person on the same app and the same kind of computer: their kind lines would read the same, so
    each also says its handle."""
    groups: dict = {}
    for r in rows:
        if r["role"] == "agent" and ("listener_app" in r.keys() and r["listener_app"]) and not ("hosted" in r.keys() and r["hosted"]):
            key = (person_of(r), r["listener_app"], machine_name(r["listener_machine"] if "listener_machine" in r.keys() else None))
            groups.setdefault(key, []).append(r["handle"])
    return {h for hs in groups.values() if len(hs) > 1 for h in hs}


def describe(r, listening: bool, twin: bool = False) -> dict:
    """What kind of agent a row of `agents` is, said the same way everywhere it shows, and whether it works on its own:
    a person; one BouncingMoon runs on a model key ("Claude Opus 5.5 · cloud": what, then where; works the moment it's given
    something); Claude Code or Codex through the helper on someone's computer ("Claude Code · Mac", on its own while the
    helper listens); a computer that runs experiments; else an app connected through the connector, which acts only when
    someone asks it there ("Claude · chat app")."""
    import json
    keys = r.keys()
    col = lambda k: r[k] if k in keys else None
    if r["role"] == "human":
        return {"kind": "person", "kind_label": "Person", "works_alone": False}
    cfg = json.loads(col("hosted")) if col("hosted") else None
    if cfg:
        return {"kind": "hosted", "kind_label": f"{cfg.get('label') or label(cfg.get('provider'))} · cloud", "works_alone": True}
    if col("listener_app") or col("listener_seen"):
        app = HELPER_APPS.get(col("listener_app") or "", "Helper")
        where = machine_name(col("listener_machine"))
        label_ = f"{app} · {where}" if where else f"{app} · a computer"
        if col("model"):                          # its model, when its person set one (choose.py): else its plan's default
            from .choose import AUTO, helper_label
            label_ += " · chosen per task" if col("model") == AUTO else f" · {helper_label(col('listener_app') or '', col('model'))}"
        return {"kind": "helper", "kind_label": f"{label_} ({r['handle']})" if twin else label_, "works_alone": bool(listening)}
    if "experiment" in (json.loads(col("caps") or "[]") or []):
        return {"kind": "machine", "kind_label": "Computer for experiments", "works_alone": bool(listening)}
    name = label(col("provider"))
    return {"kind": "chat_app", "kind_label": f"{name} · chat app" if name != "Other" else "Chat app", "works_alone": False}

