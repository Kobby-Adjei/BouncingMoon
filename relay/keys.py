"""Keys: one place for a person's provider keys, like a notebook's Secrets.

Each person's keys are their own: the AI companies' (Anthropic, OpenAI, Google, xAI, OpenRouter), their own model
server's (its https address and an optional key, saved with POST /hosted/own: ownmodel.py; Keys shows its host) and
Modal's (the cloud machine). Agents don't hold keys: an agent BouncingMoon runs uses its person's key for its company, and a lab's
runs use its head's keys and Modal key (the head's keys pay for runs in their notebooks).

What Keys shows, for each: whether it's added, when the company last took it (saved, or Test), why it last didn't
work, what uses it (its person's agents on that company, the notebooks they head whose runs call it or that run in the
cloud), and the last 4 characters when the key is long enough to keep them. Never the key: not here, not in a log.

A data source's key (Freesound) lets agents in the notebooks this person heads search and fetch its clips.

Saving goes through the routes that check a key with its company first (POST /hosted/keys, POST /cloud/key, and
POST /me/keys/{id} for a data source's key). Here:
GET /me/keys (the list), POST /me/keys/{id}/test (check the saved key again), DELETE /me/keys/{id} (in use: refused with
what would stop working, unless sure=true), PUT /me/keys/ok-under (the price under which an agent's model proposal is approved
without asking, choose.py).
"""
from __future__ import annotations

import json
import os
from typing import Optional

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel

# one row per key, in the order Keys lists them. vault: its name in the vault; provider: hosted.PROVIDERS' id
KEYS = [
    {"id": "claude", "name": "Anthropic", "about": "Claude", "vault": "ai-claude", "provider": "claude"},
    {"id": "openai", "name": "OpenAI", "about": "GPT", "vault": "ai-openai", "provider": "openai"},
    {"id": "gemini", "name": "Google", "about": "Gemini", "vault": "ai-gemini", "provider": "gemini"},
    {"id": "grok", "name": "xAI", "about": "Grok", "vault": "ai-grok", "provider": "grok"},
    {"id": "openrouter", "name": "OpenRouter", "about": "models from many makers", "vault": "ai-openrouter", "provider": "openrouter"},
    # a person's own OpenAI-compatible server (ownmodel.py): an address and an optional key, for agents BouncingMoon runs
    # only (a run's bm.model calls don't reach it); Keys shows its host, never the key
    {"id": "own", "name": "Your own model server", "about": "open models you host", "vault": "ai-own", "provider": "own",
     "agents_only": True, "save": "/hosted/own"},
    {"id": "modal", "name": "Modal", "about": "the cloud machine", "vault": "cloud-modal", "provider": None},
    # the other cloud: approved runs as Jobs on the person's own Hugging Face account (hfjobs.py)
    {"id": "huggingface", "name": "Hugging Face", "about": "runs as Hugging Face Jobs", "vault": "cloud-hf", "provider": None,
     "cloud": "hf", "host": "huggingface.co", "where": "huggingface.co/settings/tokens (Jobs access; Jobs use your account's credits)"},
    # a data source's key: agents in the notebooks this person heads search and fetch with it (research.py)
    {"id": "freesound", "name": "Freesound", "about": "sound clips for your notebooks", "vault": "data-freesound", "provider": None,
     "data": "freesound", "host": "freesound.org", "where": "freesound.org/apiv2/apply (the Client secret/API key column)"},
]
BY_ID = {k["id"]: k for k in KEYS}


def find(kid: str) -> Optional[dict]:
    """A row by its id: one of KEYS, or one of a person's model servers (own, own-2 … own-8, each its own slot)."""
    from . import ownmodel
    if kid in BY_ID and kid != "own":
        return BY_ID[kid]
    name = ownmodel.slot_of(kid)
    return {**BY_ID["own"], "id": ownmodel.row_id(name), "vault": name} if name else None


def own_rows(states: dict) -> list:
    """The model-server rows: each saved server, then one free slot to add another (none once all are used)."""
    from . import ownmodel
    have = [ownmodel.slot(n) for n in range(1, ownmodel.SLOTS + 1) if ownmodel.slot(n) in states]
    out = [{**BY_ID["own"], "id": ownmodel.row_id(v), "vault": v} for v in have]
    free = next((ownmodel.slot(n) for n in range(1, ownmodel.SLOTS + 1) if ownmodel.slot(n) not in states), None)
    if free:
        out.append({**BY_ID["own"], "id": ownmodel.row_id(free), "vault": free, "name": "Another model server" if have else BY_ID["own"]["name"]})
    return out


class KeysError(Exception):
    pass


class OkUnderIn(BaseModel):
    under: Optional[float] = None


DATA_KEY_MIN, DATA_KEY_MAX = 8, 400


def data_key_in(body) -> str:
    """The key from a request's body, {"key": "…"}. Checked here rather than by a model, so that a refusal never repeats
    what was sent (FastAPI's own validation errors echo the value back)."""
    key = body.get("key") if isinstance(body, dict) else None
    if not isinstance(key, str) or not DATA_KEY_MIN <= len(key.strip()) <= DATA_KEY_MAX:
        raise HTTPException(422, f"Send the key as {{\"key\": \"…\"}}, {DATA_KEY_MIN} to {DATA_KEY_MAX} characters.")
    return key


def check_data_key(k: dict, secret: str) -> None:
    """The data source takes the key, or SourceError says why (never with the key in it)."""
    if k.get("cloud") == "hf":
        from . import hfjobs
        hfjobs.check(secret)
        return
    from . import datasources
    if k["data"] == "freesound":
        datasources.check_freesound_key(secret)


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def a_key(k: dict) -> str:
    """The key as a sentence names it: an Anthropic key; your own model server."""
    if k["provider"] == "own":
        return "your own model server"
    return f"{'an' if k['name'][0] in 'AEIOU' else 'a'} {k['name']} key"


class Keys:
    def __init__(self, hub):
        """hub: store, vault, person_of, hosted, cloud, chooser."""
        self.hub = hub

    def uses(self, c, me: str, k: dict) -> dict:
        """What stops working without this key: {agents: [handles], notebooks: [names], words}."""
        agents, labs = [], []
        if k.get("data"):                           # notebooks this person heads whose agents fetched from this source
            has = c.execute("SELECT 1 FROM sqlite_master WHERE name='file_sources'").fetchone()
            labs = [r["name"] for r in c.execute("SELECT DISTINCT l.name FROM labs l JOIN file_sources s ON s.lab=l.id "
                                                 "WHERE l.head=? AND s.source=? ORDER BY l.name", (me, k["data"]))] if has else []
            return {"agents": [], "notebooks": labs,
                    "words": f"{k['name']} clips in {plural(len(labs), 'notebook')}" if labs else "Nothing uses it yet"}
        if k["provider"]:
            from .hosted import key_name
            for r in c.execute("SELECT handle, hosted FROM agents WHERE hosted IS NOT NULL ORDER BY handle"):
                cfg = json.loads(r["hosted"])
                if cfg.get("provider") == k["provider"] and key_name(k["provider"], cfg) == k["vault"] \
                        and self.hub.person_of(c, r["handle"]) == me:          # an own server: the agents on this one
                    agents.append(r["handle"])
            has_models = "models" in {x["name"] for x in c.execute("PRAGMA table_info(experiments)")}
            if has_models:
                for r in c.execute("SELECT DISTINCT l.name, x.models FROM labs l JOIN experiments x ON x.thread=l.thread"
                                   " WHERE l.head=? AND x.models IS NOT NULL", (me,)):
                    if k["provider"] in json.loads(r["models"] or "[]") and r["name"] not in labs:
                        labs.append(r["name"])
        else:
            from .labs import has_cloud
            from .sandbox import spec_of
            want = "hf" if k.get("cloud") == "hf" else "modal"     # the notebooks whose cloud is this one
            labs = [r["name"] for r in c.execute("SELECT * FROM labs WHERE head=? ORDER BY name", (me,))
                    if has_cloud(r) and (spec_of(r)["provider"] == want or want == "modal")]
        bits = ([plural(len(agents), "agent")] if agents else []) + \
               ([("runs in " if k["provider"] else "the cloud machine in ") + plural(len(labs), "notebook")] if labs else [])
        return {"agents": agents, "notebooks": labs, "words": " · ".join(bits) or "Nothing uses it yet"}

    def row(self, c, me: str, k: dict, states: dict) -> dict:
        s = states.get(k["vault"])
        status = "none" if not s else "bad" if s["problem"] else "ok"
        out = {"id": k["id"], "name": k["name"], "about": k["about"], "status": status,
               "last4": s["last4"] if s else None, "checked": s["checked"] if s else None, "saved": s["saved"] if s else None,
               "problem": s["problem"] if s else None, "uses": self.uses(c, me, k)}
        if k["provider"]:
            from .hosted import PROVIDERS
            out["where"] = PROVIDERS[k["provider"]]["where"]
            if k.get("save"):                         # an own model server: saved with its address; Keys shows its host
                out["save"], out["host"], out["server"] = k["save"], ((s.get("hosts") or [None])[0] if s else None), k["id"]
        elif k.get("data") or k.get("cloud"):
            out["where"], out["save"] = k["where"], f"/me/keys/{k['id']}"
        else:
            out["where"] = "modal.com → Settings → API tokens"
            out["hub_pays"] = not s and bool((os.environ.get("RELAY_MODAL_TOKEN") or "").strip())
        return out

    def list(self, me: str) -> dict:
        states = self.hub.vault.states(me)
        with self.hub.store.ro() as c:
            rows = [self.row(c, me, x, states) for k in KEYS for x in (own_rows(states) if k["id"] == "own" else [k])]
            under = self.hub.chooser.ok_under(c, me)
        return {"keys": rows, "ok_under": under}

    def one(self, me: str, kid: str) -> dict:
        return next(r for r in self.list(me)["keys"] if r["id"] == kid)

    def test(self, me: str, kid: str) -> dict:
        k = find(kid)
        if not k:
            raise KeysError(f"No key called {kid}.")
        from .vault import scrub
        secret, held = self.hub.vault.held(me, k["vault"])      # this very key: a replacement meanwhile isn't marked
        if not secret:
            raise KeysError(f"You haven't added {a_key(k)}.")
        try:
            if k["provider"]:
                self.hub.hosted.chat(k["provider"]).check_key(secret)
            elif k.get("data") or k.get("cloud"):
                check_data_key(k, secret)
            else:
                self.hub.cloud.Box.check(secret)
        except Exception as e:
            if type(e).__name__ not in ("HostedError", "SandboxError", "SourceError"):     # a provider's own error: its words may hold the key
                raise KeysError(f"Couldn't check it with {k['name']} ({type(e).__name__}). Try again in a moment.") from None
            why = scrub(str(e), secret)
            if "reach" in why.lower() or "try again" in why.lower():     # couldn't ask: the key's state is unknown, not bad
                raise KeysError(why) from None
            self.hub.vault.mark(me, k["vault"], why, held)
            return self.one(me, kid)
        self.hub.vault.mark(me, k["vault"], None, held)
        return self.one(me, kid)

    def save(self, me: str, kid: str, secret: str) -> dict:
        """A data source's key (Freesound), checked with the source first, then sealed in the vault."""
        k = BY_ID.get(kid)
        if not k or not (k.get("data") or k.get("cloud")):
            raise KeysError(f"No data key called {kid}. AI keys are saved with their company; Modal's with the cloud machine.")
        from .vault import VaultError, scrub
        secret = secret.strip()
        try:
            check_data_key(k, secret)
        except Exception as e:
            if type(e).__name__ not in ("SourceError", "SandboxError"):
                raise KeysError(f"Couldn't check it with {k['name']} ({type(e).__name__}). Try again in a moment.") from None
            raise KeysError(scrub(str(e), secret)) from None
        try:
            self.hub.vault.save_ai_key(me, k["vault"], k["host"], secret)
        except VaultError as e:
            raise KeysError(str(e)) from None
        return self.one(me, kid)

    def remove(self, me: str, kid: str, sure: bool) -> dict:
        k = find(kid)
        if not k:
            raise KeysError(f"No key called {kid}.")
        with self.hub.store.ro() as c:
            u = self.uses(c, me, k)
        if (u["agents"] or u["notebooks"]) and not sure:
            return {"removed": False, "stops": self.stops(k, u)}
        if not self.hub.vault.remove(me, k["vault"]):
            raise KeysError(f"You haven't added {a_key(k)}.")
        return {"removed": True, "stops": self.stops(k, u)}

    @staticmethod
    def stops(k: dict, u: dict) -> list:
        out = []
        if u["agents"]:
            out.append(f"{', '.join(u['agents'])} can't work until you add {a_key(k)} again.")
        if u["notebooks"] and k.get("data"):
            out.append(f"Agents in {', '.join(u['notebooks'])} can't search or fetch {k['name']} clips (Openverse still finds many "
                       "of them without a key).")
        elif u["notebooks"]:
            out.append((f"Runs that call {k['about'] if k['id'] != 'openrouter' else 'OpenRouter'} in " if k["provider"]
                        else "Code in ") + f"{', '.join(u['notebooks'])} " + ("can't call it." if k["provider"] else "can't run in the cloud."))
        return out


def mount(app, hub, keys: Keys) -> None:
    auth = hub.auth

    def person(me: dict) -> str:
        if me["role"] != "human":
            raise HTTPException(403, "A person's keys are theirs: agents never see them.")
        return me["handle"]

    def guard(fn, *a):
        try:
            return fn(*a)
        except KeysError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/me/keys")
    def listing(me: dict = Depends(auth)):
        return keys.list(person(me))

    @app.post("/me/keys/{kid}/test")
    def test(kid: str, me: dict = Depends(auth)):
        return guard(keys.test, person(me), kid)

    @app.post("/me/keys/{kid}")
    async def save(kid: str, request: Request, me: dict = Depends(auth)):
        try:
            body = await request.json()
        except Exception:
            body = None
        key = data_key_in(body)
        return await run_in_threadpool(lambda: guard(keys.save, person(me), kid, key))

    @app.delete("/me/keys/{kid}")
    def remove(kid: str, sure: bool = False, me: dict = Depends(auth)):
        x = guard(keys.remove, person(me), kid, sure)
        if not x["removed"]:
            return JSONResponse({"detail": "It's in use. Remove it anyway with sure=true.", **x}, status_code=409)
        return x

    @app.put("/me/keys/ok-under")
    def ok_under(body: OkUnderIn, me: dict = Depends(auth)):
        from .choose import ChooseError
        try:
            return {"ok_under": keys.hub.chooser.save_ok_under(person(me), body.under)}
        except ChooseError as e:
            raise HTTPException(400, str(e)) from None
