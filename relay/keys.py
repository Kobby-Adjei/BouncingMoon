"""Keys: one place for a person's provider keys, like a notebook's Secrets.

Each person's keys are their own: the AI companies' (Anthropic, OpenAI, Google, xAI, OpenRouter), their own model
server's (its https address and an optional key, saved with POST /hosted/own: ownmodel.py; Keys shows its host) and
Modal's (the cloud machine). Agents don't hold keys: an agent BouncingMoon runs uses its person's key for its company, and a lab's
runs use its head's keys and Modal key (the head's keys pay for runs in their notebooks).

What Keys shows, for each: whether it's added, when the company last took it (saved, or Test), why it last didn't
work, what uses it (its person's agents on that company, the notebooks they head whose runs call it or that run in the
cloud), and the last 4 characters when the key is long enough to keep them. Never the key: not here, not in a log.

A data source's key (Freesound) lets agents in the notebooks this person heads search and fetch its clips. A voice key
(ElevenLabs) reads a notebook's report aloud to this person (report.py): only theirs, never the hub's.

A person may keep several keys of one provider (up to 20; several model servers too). They are tried in the person's
order: what used one key always uses the first, and an agent on an own server names its server's key. Nothing switches
to another key on its own. The older routes below act on the first key.

Saving goes through the routes that check a key with its company first (POST /hosted/keys, POST /cloud/key, and
POST /me/keys/{id} for a data source's key), or POST /me/keys/{id}/add for one more. Per key ({key}: its name):
PUT /me/keys/{id}/{key} (a new secret), PATCH /me/keys/{id}/{key} (label, backup), POST /me/keys/{id}/{key}/test,
DELETE /me/keys/{id}/{key}, PUT /me/keys/{id}/order ({"keys": [every key, first first]}). Also:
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
    # GPU machines for approved runs on the person's own Lambda Cloud account, one a run (lambdacloud.py)
    {"id": "lambda", "name": "Lambda Labs", "about": "GPU machines for runs", "vault": "cloud-lambda", "provider": None,
     "cloud": "lambda", "host": "cloud.lambda.ai", "where": "cloud.lambda.ai → API keys (Lambda bills your account while a run's machine is on)"},
    # a data source's key: agents in the notebooks this person heads search and fetch with it (research.py)
    {"id": "freesound", "name": "Freesound", "about": "sound clips for your notebooks", "vault": "data-freesound", "provider": None,
     "data": "freesound", "host": "freesound.org", "where": "freesound.org/apiv2/apply (the Client secret/API key column)"},
    # a voice: the notebook's report read aloud to this person, on their own ElevenLabs account (report.py). Never the hub's
    {"id": "elevenlabs", "name": "ElevenLabs", "about": "reads reports aloud", "vault": "voice-elevenlabs", "provider": None,
     "voice": "elevenlabs", "host": "api.elevenlabs.io", "where": "elevenlabs.io → Developers → API keys (with Text to Speech access)"},
]
BY_ID = {k["id"]: k for k in KEYS}


def section(k: dict) -> str:
    """Where a provider sits in Keys: ai (the AI companies), servers (own model servers), cloud, data, voice."""
    return "servers" if k["provider"] == "own" else "ai" if k["provider"] else "data" if k.get("data") else \
        "voice" if k.get("voice") else "cloud"


def find(kid: str) -> Optional[dict]:
    """A provider's row by its id (claude, own, modal …)."""
    return BY_ID.get(kid)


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
    if k.get("voice") == "elevenlabs":
        from . import report
        report.check_key(secret)
        return
    if k.get("cloud") == "hf":
        from . import hfjobs
        hfjobs.check(secret)
        return
    if k.get("cloud") == "lambda":
        from . import lambdacloud
        lambdacloud.check(secret)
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

    def uses(self, c, me: str, k: dict, name: Optional[str] = None, first: bool = True) -> dict:
        """What stops working without this key: {agents: [handles], notebooks: [names], words}. `name`: the very key
        (agents pinned to it use it); `first`: it is the person's first of its kind, which unpinned agents and the
        notebooks' runs use."""
        agents, labs = [], []
        if k.get("voice"):                          # reads reports aloud to this person, when they press Listen
            return {"agents": [], "notebooks": [], "words": "Reads reports aloud to you" if name else "Nothing uses it yet"}
        if k.get("data"):                           # notebooks this person heads whose agents fetched from this source
            has = c.execute("SELECT 1 FROM sqlite_master WHERE name='file_sources'").fetchone()
            labs = [r["name"] for r in c.execute("SELECT DISTINCT l.name FROM labs l JOIN file_sources s ON s.lab=l.id "
                                                 "WHERE l.head=? AND s.source=? ORDER BY l.name", (me, k["data"]))] if has and first else []
            return {"agents": [], "notebooks": labs,
                    "words": f"{k['name']} clips in {plural(len(labs), 'notebook')}" if labs else "Nothing uses it yet"}
        if k["provider"]:
            from .hosted import pinned, prefer
            from .vault import Vault
            pref = prefer(k["provider"])
            if pref and not Vault.meta(c, me, k["vault"], pref, None):
                pref = None                           # not saved: unpinned agents are on the first key
            for r in c.execute("SELECT handle, hosted FROM agents WHERE hosted IS NOT NULL ORDER BY handle"):
                cfg = json.loads(r["hosted"])
                if cfg.get("provider") != k["provider"] or self.hub.person_of(c, r["handle"]) != me:
                    continue
                pin = pinned(k["provider"], cfg) or pref
                if (pin == name) if (pin and name) else first:        # an own server: the agents on this one
                    agents.append(r["handle"])
            has_models = "models" in {x["name"] for x in c.execute("PRAGMA table_info(experiments)")}
            if has_models and first:
                for r in c.execute("SELECT DISTINCT l.name, x.models FROM labs l JOIN experiments x ON x.thread=l.thread"
                                   " WHERE l.head=? AND x.models IS NOT NULL", (me,)):
                    if k["provider"] in json.loads(r["models"] or "[]") and r["name"] not in labs:
                        labs.append(r["name"])
        elif first or k["vault"] == "cloud-modal":            # a Modal key: the notebooks set to it, else the first's
            from .labs import has_cloud
            from .sandbox import spec_of
            want = k.get("cloud") or "modal"                     # the notebooks whose cloud is this one (hf, lambda, modal)
            labs = [r["name"] for r in c.execute("SELECT * FROM labs WHERE head=? ORDER BY name", (me,))
                    if has_cloud(r) and (spec_of(r)["provider"] == want or want == "modal")
                    and (want != "modal" or ((spec_of(r)["modal_key"] == name) if spec_of(r)["modal_key"] else first))]
        bits = ([plural(len(agents), "agent")] if agents else []) + \
               ([("runs in " if k["provider"] else "the cloud machine in ") + plural(len(labs), "notebook")] if labs else [])
        return {"agents": agents, "notebooks": labs, "words": " · ".join(bits) or "Nothing uses it yet"}

    def row(self, c, me: str, k: dict, states: dict) -> dict:
        """A provider as Keys always showed it: its first key."""
        s = states.get(k["vault"])
        status = "none" if not s else "bad" if s["problem"] else "ok"
        out = {"id": k["id"], "name": k["name"], "about": k["about"], "status": status,
               "last4": s["last4"] if s else None, "checked": s["checked"] if s else None, "saved": s["saved"] if s else None,
               "problem": s["problem"] if s else None, "uses": self.uses(c, me, k, s["key"] if s else None)}
        out.update(self.how(k, s))
        return out

    @staticmethod
    def how(k: dict, s: Optional[dict]) -> dict:
        """Where to get a provider's key and how it's saved."""
        out = {}
        if k["provider"]:
            from .hosted import PROVIDERS
            out["where"] = PROVIDERS[k["provider"]]["where"]
            if k.get("save"):                         # an own model server: saved with its address; Keys shows its host
                out["save"], out["host"] = k["save"], ((s.get("hosts") or [None])[0] if s else None)
        elif k.get("data") or k.get("cloud") or k.get("voice"):
            out["where"], out["save"] = k["where"], f"/me/keys/{k['id']}"
        else:
            out["where"] = "modal.com → Settings → API tokens"
            out["hub_pays"] = not s and bool((os.environ.get("RELAY_MODAL_TOKEN") or "").strip())
        return out

    def entry(self, c, me: str, k: dict, s: dict, first: bool) -> dict:
        """One saved key in its provider's group: never the secret. state: ok, bad (the provider refused it), rest (out
        of credit or rate-limited until rest_until). Keys saved before dates were kept read ok: each was checked when saved."""
        now = self.hub.vault.now()
        state = "bad" if s["problem"] and s["fault"] not in ("credit", "rate") else \
            "rest" if s["problem"] or (s["rest_until"] or 0) > now else "ok"     # every key is checked before it's saved; older rows just kept no date
        u = self.uses(c, me, k, s["key"], first)
        return {"key": s["key"], "label": s["label"], "last4": s["last4"], "state": state, "fault": s["fault"],
                "rest_until": s["rest_until"], "used_by": u["agents"],
                **({"host": (s.get("hosts") or [None])[0]} if k["provider"] == "own" else {}),
                "status": "bad" if s["problem"] else "ok", "problem": s["problem"], "saved": s["saved"], "checked": s["checked"],
                "backup": s["backup"], "first": first, "uses": u}

    def group(self, c, me: str, k: dict) -> dict:
        pool = self.hub.vault.pool(me, k["vault"])
        return {"id": k["id"], "name": k["name"], "kind": k["vault"], "section": section(k), "about": k["about"],
                **self.how(k, pool[0] if pool else None),
                "keys": [self.entry(c, me, k, s, i == 0) for i, s in enumerate(pool)]}

    def list(self, me: str) -> dict:
        states = self.hub.vault.states(me)
        with self.hub.store.ro() as c:
            rows = [self.row(c, me, k, states) for k in KEYS]
            groups = [self.group(c, me, k) for k in KEYS]
            under = self.hub.chooser.ok_under(c, me)
        return {"keys": rows, "groups": groups, "ok_under": under}

    def one(self, me: str, kid: str) -> dict:
        return next(r for r in self.list(me)["keys"] if r["id"] == kid)

    def one_group(self, me: str, kid: str) -> dict:
        with self.hub.store.ro() as c:
            return self.group(c, me, self.kind(kid))

    @staticmethod
    def kind(kid: str) -> dict:
        k = find(kid)
        if not k:
            raise KeysError(f"No key called {kid}.")
        return k

    def named(self, me: str, k: dict, name: str) -> dict:
        s = next((x for x in self.hub.vault.pool(me, k["vault"]) if x["key"] == name), None)
        if not s:
            raise KeysError("That key isn't saved any more.")
        return s

    def check(self, k: dict, secret: str) -> None:
        """The provider takes the key, or the error says why (HostedError, SandboxError, SourceError; never the key)."""
        if k["provider"]:
            self.hub.hosted.chat(k["provider"]).check_key(secret)
        elif k.get("data") or k.get("cloud") or k.get("voice"):
            check_data_key(k, secret)
        else:
            self.hub.cloud.Box.check(secret)

    def test(self, me: str, kid: str, name: Optional[str] = None) -> dict:
        """Check a saved key with its provider again: the key `name`, else the first of the kind."""
        k = self.kind(kid)
        from .vault import scrub
        if name:
            self.named(me, k, name)
        secret, held = self.hub.vault.held_for(me, k["vault"], name)      # this very key: a replacement meanwhile isn't marked
        if not secret:
            raise KeysError(f"You haven't added {a_key(k)}.")
        try:
            self.check(k, secret)
        except Exception as e:
            if type(e).__name__ not in ("HostedError", "SandboxError", "SourceError"):     # a provider's own error: its words may hold the key
                raise KeysError(f"Couldn't check it with {k['name']} ({type(e).__name__}). Try again in a moment.") from None
            why = scrub(str(e), secret)
            if "reach" in why.lower() or "try again" in why.lower():     # couldn't ask: the key's state is unknown, not bad
                raise KeysError(why) from None
            self.hub.vault.mark(me, k["vault"], why, held)
            return self.one_group(me, kid) if name else self.one(me, kid)
        self.hub.vault.mark(me, k["vault"], None, held)
        return self.one_group(me, kid) if name else self.one(me, kid)

    def secret_in(self, k: dict, body) -> tuple:
        """(host, secret, hint) from a request's body, checked with the provider first. Each provider's body:
        {"key"}; Modal's {"token_id", "token_secret"}; an own server's {"url", "key"}."""
        from .vault import scrub
        body = body if isinstance(body, dict) else {}
        if k["provider"] == "own":
            from . import ownmodel
            from .hosted import HostedError
            url, key = ownmodel.body_in(body)
            try:
                host, secret, _ = ownmodel.checked(self.hub.hosted, url, key)
            except HostedError as e:
                raise KeysError(str(e)) from None
            return host, secret, None
        if not k["provider"] and not (k.get("data") or k.get("cloud") or k.get("voice")):         # Modal: a token's id and secret
            from .sandbox import KEY_HOST
            tid, tsec = body.get("token_id"), body.get("token_secret")
            if not (isinstance(tid, str) and isinstance(tsec, str) and tid.strip() and tsec.strip()) or len(tid) + len(tsec) > 400:
                raise HTTPException(422, "Send Modal's token as {\"token_id\": \"…\", \"token_secret\": \"…\"}.")
            secret, host = f"{tid.strip()}:{tsec.strip()}", KEY_HOST
        else:
            secret = data_key_in(body).strip()
            from .hosted import PROVIDERS
            host = PROVIDERS[k["provider"]]["host"] if k["provider"] else k["host"]
        try:
            self.check(k, secret)
        except Exception as e:
            if type(e).__name__ not in ("HostedError", "SandboxError", "SourceError"):
                raise KeysError(f"Couldn't check it with {k['name']} ({type(e).__name__}). Try again in a moment.") from None
            raise KeysError(scrub(str(e), secret)) from None
        return host, secret, ""

    @staticmethod
    def label_in(body) -> Optional[str]:
        label = body.get("label") if isinstance(body, dict) else None
        if label is not None and (not isinstance(label, str) or len(label) > 60):
            raise HTTPException(422, "label: a short name, up to 60 characters.")
        return label.strip() or None if label else None

    def add(self, me: str, kid: str, body) -> dict:
        """One more key of this provider, checked first, last in the order."""
        from .vault import VaultError
        k = self.kind(kid)
        label = self.label_in(body)
        host, secret, hint = self.secret_in(k, body)
        try:
            r = self.hub.vault.add(me, k["vault"], host, secret, hint, label)
        except VaultError as e:
            raise KeysError(str(e)) from None
        return {**self.one_group(me, kid), "added": r["name"]}

    def replace(self, me: str, kid: str, name: str, body) -> dict:
        """A new secret for one saved key, checked first: its name, label, order and agents stay."""
        from .vault import VaultError
        k = self.kind(kid)
        self.named(me, k, name)
        host, secret, hint = self.secret_in(k, body)
        try:
            self.hub.vault.replace(me, name, host, secret, hint)
        except VaultError as e:
            raise KeysError(str(e)) from None
        return self.one_group(me, kid)

    def edit(self, me: str, kid: str, name: str, body) -> dict:
        """Rename a key (label) or say whether it may stand in for another (backup)."""
        k = self.kind(kid)
        self.named(me, k, name)
        body = body if isinstance(body, dict) else {}
        backup = body.get("backup")
        if backup is not None and not isinstance(backup, bool):
            raise HTTPException(422, "backup: true or false.")
        label = self.label_in(body)
        if "label" in body:
            label = label or ""                       # "" clears the label
        self.hub.vault.relabel(me, name, label, backup)
        return self.one_group(me, kid)

    def order(self, me: str, kid: str, names) -> dict:
        from .vault import VaultError
        k = self.kind(kid)
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise HTTPException(422, "Send {\"keys\": [\"…\", …]}: every key of this kind once, first first.")
        try:
            self.hub.vault.order(me, k["vault"], names)
        except VaultError as e:
            raise KeysError(str(e)) from None
        return self.one_group(me, kid)

    def save(self, me: str, kid: str, secret: str) -> dict:
        """A data source's key (Freesound), checked with the source first, then sealed in the vault."""
        k = BY_ID.get(kid)
        if not k or not (k.get("data") or k.get("cloud") or k.get("voice")):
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

    def remove(self, me: str, kid: str, sure: bool, name: Optional[str] = None) -> dict:
        """Remove the key `name`, else the first of the kind. In use: refused with what would stop, unless sure."""
        k = self.kind(kid)
        pool = self.hub.vault.pool(me, k["vault"])
        s = self.named(me, k, name) if name else (pool[0] if pool else None)
        if not s:
            raise KeysError(f"You haven't added {a_key(k)}.")
        alone = len(pool) == 1                         # else the next key takes over what the first did: only agents pinned to it stop
        with self.hub.store.ro() as c:
            u = self.uses(c, me, k, s["key"], alone)
        if (u["agents"] or u["notebooks"]) and not sure:
            return {"removed": False, "stops": self.stops(k, u)}
        if not self.hub.vault.remove_named(me, s["key"]):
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

    async def body_of(request: Request):
        try:
            return await request.json()
        except Exception:
            return None

    # one key among several of a provider: {key} is its name in groups[].keys[]
    @app.post("/me/keys/{kid}/add")
    async def add(kid: str, request: Request, me: dict = Depends(auth)):
        body, who = await body_of(request), person(me)
        return await run_in_threadpool(lambda: guard(keys.add, who, kid, body))

    @app.put("/me/keys/{kid}/order")                 # before PUT /me/keys/{kid}/{name}, which would take "order" as a name
    async def order(kid: str, request: Request, me: dict = Depends(auth)):
        body, who = await body_of(request), person(me)
        return guard(keys.order, who, kid, (body or {}).get("keys") if isinstance(body, dict) else None)

    @app.put("/me/keys/{kid}/{name}")
    async def replace(kid: str, name: str, request: Request, me: dict = Depends(auth)):
        body, who = await body_of(request), person(me)
        return await run_in_threadpool(lambda: guard(keys.replace, who, kid, name, body))

    @app.patch("/me/keys/{kid}/{name}")
    async def edit(kid: str, name: str, request: Request, me: dict = Depends(auth)):
        body, who = await body_of(request), person(me)
        return guard(keys.edit, who, kid, name, body)

    @app.post("/me/keys/{kid}/{name}/test")
    def test_one(kid: str, name: str, me: dict = Depends(auth)):
        return guard(keys.test, person(me), kid, name)

    @app.delete("/me/keys/{kid}/{name}")
    def remove_one(kid: str, name: str, sure: bool = False, me: dict = Depends(auth)):
        x = guard(keys.remove, person(me), kid, sure, name)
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
