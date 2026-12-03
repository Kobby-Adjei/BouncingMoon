"""The hub's owner runs their own Claude Code and Codex helpers on their own Modal account (modal_tick.py is what runs there).

Owner only. This is the owner's personal use of their own subscriptions: nobody else on the hub can see it, turn it on or
use it, and its agents can only be members of notebooks the owner is in (labs.py).

What the hub holds: which helpers there are, the schedule, the daily cap, and what each tick reported (when it ran, how
long, how many tasks, and the kind of problem if there was one). What it never holds: the owner's Claude or ChatGPT
sign-ins. The owner puts those into a Modal secret in their own Modal account with one command run on their Mac; the hub
only names that secret when it deploys. Each helper's BouncingMoon key goes straight from here into its own Modal secret
(through the Modal API, with the owner's saved Modal token) and is never stored, shown or returned.

  owner: Agents > Add agent > Claude Code or Codex on Modal
    1 the Modal token: the one the cloud machine already uses, or paste one
    2 pick Claude Code, Codex or both: the hub makes the agents and puts each key in Modal
    3 one Terminal paste on the Mac: the sign-ins go into the owner's Modal secret `bouncingmoon-helpers`
    4 Deploy: the hub deploys modal_tick.build_app() to the owner's Modal account
  Pause stops the schedule and revokes the keys in Modal (Resume makes new ones); Remove deletes the app, the secrets,
  Codex's state volume and the agents.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from typing import Optional

from fastapi import Depends, HTTPException, Request

from . import modal_tick as mt

SCHEMA = """
CREATE TABLE IF NOT EXISTS modal_setup(owner TEXT PRIMARY KEY, config TEXT NOT NULL, updated REAL);
CREATE TABLE IF NOT EXISTS modal_agents(
  handle TEXT PRIMARY KEY, app TEXT NOT NULL, created REAL NOT NULL, cursor INTEGER NOT NULL DEFAULT 0, running REAL,
  last_tick REAL, last_run REAL, last_ran INTEGER, error TEXT, error_at REAL, failures INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS modal_usage(day TEXT NOT NULL, handle TEXT NOT NULL, seconds REAL NOT NULL DEFAULT 0,
  PRIMARY KEY(day, handle));
"""
APPS = {"claude-code": ("Claude Code", "claude", "claude-code-modal"), "codex": ("Codex", "codex", "codex-modal")}
EVERY, EVERY_MIN, EVERY_MAX = 5, 2, 30            # minutes between checks
CAP, CAP_MIN, CAP_MAX = 120, 10, 1440             # Modal minutes a day, all helpers together
IDLE_SECONDS = 8                                  # a check with nothing to do: the container's start and two calls
PER_MINUTE = 0.001                                # dollars a minute for 1 CPU and 2 GB on Modal, roughly
BACKOFF_MAX = 2 * 3600
ERRORS = ("signin", "missing_signin", "bad_signin", "rate_limited", "timeout", "not_installed", "crashed", "hub")


class ModalHelperError(Exception):
    pass


def problem(code: Optional[str], app: str, every: int, limit_min: int) -> Optional[dict]:
    """A problem a tick reported, in plain words, with the fix."""
    if not code:
        return None
    name = APPS.get(app, (app,))[0]
    text = {
        "signin": (f"{name} sign-in expired or was refused.", "Run the setup command again (step 3)."),
        "missing_signin": (f"No {name} sign-in in your Modal secret {mt.SIGNIN_SECRET}.", "Run the setup command (step 3)."),
        "bad_signin": (f"The {name} sign-in in your Modal secret isn't readable.", "Run the setup command again (step 3)."),
        "rate_limited": (f"{name} hit your plan's usage limit.", f"Nothing to do: it tries again in about {every} min."),
        "timeout": (f"A run went past the {limit_min}-minute limit and was stopped.", "It tries again at the next check."),
        "not_installed": (f"{name} didn't start on Modal.", "Deploy again; if it keeps happening, the image failed to build."),
        "crashed": (f"{name} stopped with an error.", "The details are in your Modal logs (modal.com/apps, bouncingmoon-helpers)."),
        "hub": ("The check couldn't read its tasks from BouncingMoon.", "It tries again at the next check."),
    }.get(code, (f"{name} stopped with an error.", "The details are in your Modal logs."))
    return {"code": code, "text": text[0], "fix": text[1]}


def setup_command(apps: list) -> str:
    """The one Terminal paste on the owner's Mac. The sign-ins go from the Mac into the owner's own Modal account; nothing
    here passes through BouncingMoon. A subshell, so a failed step stops it without closing the terminal, and its
    variables and the temporary Codex folder are gone when it ends."""
    lines = ["(set -e",
             'python3 -m modal --version >/dev/null 2>&1 || python3 -m pip install -q --user "modal==1.6.4"',
             "python3 -m modal token info >/dev/null 2>&1 || python3 -m modal token new",
             'T="$(mktemp -d)"; trap \'rm -rf "$T"\' EXIT']
    pairs = []
    if "claude-code" in apps:
        lines += ["claude setup-token",
                  "printf 'Paste the token it printed (sk-ant-oat...): '; read -rs CC; echo"]
        pairs.append('CLAUDE_CODE_OAUTH_TOKEN="$CC"')
    if "codex" in apps:
        # its own sign-in, made for Modal alone: one auth.json used by two machines goes stale when either refreshes it
        lines += ['export CODEX_HOME="$T/codex"; mkdir -p "$CODEX_HOME"',
                  "codex login --device-auth -c cli_auth_credentials_store=file || codex login -c cli_auth_credentials_store=file"]
        pairs.append('CODEX_AUTH_JSON="$(cat "$CODEX_HOME/auth.json")"')
    lines += [f"python3 -m modal secret create --force {mt.SIGNIN_SECRET} " + " ".join(pairs) + " >/dev/null",
              f'echo "Done: your sign-ins are in your Modal account as {mt.SIGNIN_SECRET}. Back in BouncingMoon, press Deploy.")']
    return "\n".join(lines)


class ModalOps:
    """The calls to Modal, with the owner's Modal token ("id:secret"). Tests replace this whole class."""
    inline = False                                   # deploys run in a thread: building the image takes minutes

    @staticmethod
    def _client(token: str):
        import modal
        tid, sec = token.split(":", 1)
        return modal.Client.from_credentials(tid, sec)

    def has_secret(self, token: str, name: str) -> bool:
        import modal
        try:
            modal.Secret.from_name(name).hydrate(client=self._client(token))
            return True
        except modal.exception.NotFoundError:
            return False

    def put_secret(self, token: str, name: str, env: dict) -> None:
        import modal
        client = self._client(token)
        modal.Secret.objects.delete(name, allow_missing=True, client=client)
        modal.Secret.objects.create(name, env, client=client)

    def delete_secret(self, token: str, name: str) -> None:
        import modal
        modal.Secret.objects.delete(name, allow_missing=True, client=self._client(token))

    def deploy(self, token: str, hub_url: str, helpers: list, every: int, tick_seconds: int) -> None:
        mt.build_app(hub_url, helpers, every, tick_seconds).deploy(name=mt.APP_NAME, client=self._client(token))

    def stop(self, token: str) -> None:
        import modal
        client = self._client(token)
        try:
            modal.App.lookup(mt.APP_NAME, client=client).stop(client=client)
        except modal.exception.NotFoundError:
            pass

    def delete_volume(self, token: str) -> None:
        import modal
        modal.Volume.objects.delete(mt.STATE_VOLUME, allow_missing=True, client=self._client(token))


class ModalHelpers:
    def __init__(self, hub, ops=None):
        """hub: store, now, first_owner, modal_token(person), check_new_agent, name_free(c, h), drop_agent(c, h),
        public_host(url) -> bool."""
        self.hub, self.ops = hub, ops or ModalOps()
        self.lock = threading.Lock()
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    # ------------------------------------------------------------ who may
    def owner(self, c, me: dict) -> str:
        """The hub's owner, and only them: every route here refuses anyone else."""
        boss = self.hub.first_owner(c)
        if not boss or me.get("role") != "human" or me.get("handle") != boss:
            raise HTTPException(403, "Only the hub's owner can use this.")
        return boss

    def config(self, c, owner: str) -> dict:
        r = c.execute("SELECT config FROM modal_setup WHERE owner=?", (owner,)).fetchone()
        cfg = json.loads(r["config"]) if r else {}
        cfg.setdefault("every", EVERY)
        cfg.setdefault("cap", CAP)
        cfg.setdefault("state", "new")
        cfg.setdefault("tick_seconds", mt.TICK_SECONDS)
        return cfg

    def save(self, c, owner: str, cfg: dict) -> None:
        c.execute("INSERT INTO modal_setup(owner, config, updated) VALUES (?,?,?) ON CONFLICT(owner) DO UPDATE SET"
                  " config=excluded.config, updated=excluded.updated", (owner, json.dumps(cfg), self.hub.now()))
        self.sync(c, cfg)

    def sync(self, c, cfg: dict) -> None:
        """What the agents' rows say about them (providers.describe reads it): the app, how often, on or not."""
        for r in c.execute("SELECT handle, app FROM modal_agents").fetchall():
            c.execute("UPDATE agents SET modal=? WHERE handle=?",
                      (json.dumps({"app": r["app"], "every": cfg["every"], "state": cfg["state"]}), r["handle"]))

    def agents(self, c) -> list:
        return [r for r in c.execute("SELECT m.* FROM modal_agents m JOIN agents a ON a.handle=m.handle ORDER BY m.app")]

    def token(self, owner: str) -> str:
        t = self.hub.modal_token(owner)
        if not t:
            raise ModalHelperError("Save your Modal token first (step 1).")
        return t

    # ------------------------------------------------------------ what the owner sees
    def status(self, me: dict) -> dict:
        with self.hub.store.ro() as c:
            owner = self.owner(c, me)
            cfg = self.config(c, owner)
            rows = self.agents(c)
            today = time.strftime("%Y-%m-%d", time.gmtime(self.hub.now()))
            used = c.execute("SELECT COALESCE(SUM(seconds), 0) s FROM modal_usage WHERE day=?", (today,)).fetchone()["s"]
        every, limit_min = cfg["every"], cfg["tick_seconds"] // 60
        last = max([r["last_tick"] or 0 for r in rows] + [cfg.get("deployed") or 0])
        on = cfg["state"] == "on"
        idle_min = round(1440 / every * IDLE_SECONDS / 60)
        return {
            "has_key": bool(self.hub.modal_token(owner)), "state": cfg["state"], "every": every, "cap": cfg["cap"],
            "limits": {"every": [EVERY_MIN, EVERY_MAX], "cap": [CAP_MIN, CAP_MAX], "tick_minutes": limit_min},
            "used_today": round(used / 60, 1), "over_cap": used >= cfg["cap"] * 60 - 30,
            "error": cfg.get("error"), "fix": cfg.get("fix"), "deployed": cfg.get("deployed"),
            "next_tick": (last + every * 60) if on and last else None,
            "secret": mt.SIGNIN_SECRET, "app_name": mt.APP_NAME,
            "versions": {"claude-code": mt.CLAUDE_CODE_VERSION, "codex": mt.CODEX_VERSION},
            "setup_command": setup_command([r["app"] for r in rows]) if rows else None,
            "estimate": (f"Modal charges only while a check runs: about {idle_min} min a day when there's nothing to do "
                         f"(≈ ${idle_min * 30 * PER_MINUTE:.2f} a month at every {every} min), and about "
                         f"${PER_MINUTE * 60:.2f} for each hour a helper works. Checks stop for the day at {cfg['cap']} min."),
            "agents": [{"handle": r["handle"], "app": r["app"], "label": f"{APPS[r['app']][0]} · on Modal",
                        "last_tick": r["last_tick"], "last_run": r["last_run"], "last_ran": r["last_ran"],
                        "running": bool(r["running"]), "problem": problem(r["error"], r["app"], every, limit_min)}
                       for r in rows],
        }

    # ------------------------------------------------------------ step 2: the agents
    def add(self, me: dict, body: dict) -> dict:
        """Make the helper agents and put each one's BouncingMoon key into its own Modal secret. The key goes to Modal
        and nowhere else: not stored here (only its hash, like every agent's), not returned."""
        with self.hub.store.ro() as c:
            owner = self.owner(c, me)
            have = {r["app"]: r["handle"] for r in self.agents(c)}
        want = {}
        for app in APPS:
            v = (body or {}).get(app)
            if v in (None, False, ""):
                continue
            name = str(APPS[app][2] if v is True else v).strip().lower()
            if app in have:
                raise ModalHelperError(f"{APPS[app][0]} on Modal is already set up as {have[app]}.")
            if name == APPS[app][2]:                      # the default name, taken (set up and removed before): the next free one
                name = self._free_default(name)
            self.hub.check_new_agent(name, "agent")
            want[app] = name
        if not want:
            raise ModalHelperError("Pick Claude Code, Codex or both.")
        if len(set(want.values())) < len(want):
            raise ModalHelperError("Give each one its own name.")
        token = self.token(owner)
        made = []
        with self.lock:
            for app, name in want.items():
                key = "rly_" + secrets.token_urlsafe(32)
                now = self.hub.now()
                with self.hub.store.tx() as c:
                    said = self.hub.name_free(c, name)
                    if said:
                        raise ModalHelperError(said)
                    c.execute("INSERT INTO agents(handle,token_hash,caps,role,created,provider,provider_source,person,display_name)"
                              " VALUES (?,?,?,?,?,?,?,?,?)", (name, self.hub.hash(key), "[]", "agent", now, APPS[app][1],
                                                            "owner", owner, None))
                    c.execute("INSERT INTO modal_agents(handle, app, created) VALUES (?,?,?)", (name, app, now))
                    self.sync(c, self.config(c, owner))
                try:
                    self.ops.put_secret(token, mt.key_secret(name), {mt.KEY_ENV[app]: key})
                except Exception as e:                   # Modal refused: the agent never existed
                    with self.hub.store.tx() as c:
                        c.execute("DELETE FROM modal_agents WHERE handle=?", (name,))
                        c.execute("DELETE FROM agents WHERE handle=?", (name,))
                    raise ModalHelperError(f"Modal didn't take {name}'s key: {_short(e)}") from None
                finally:
                    key = None
                made.append(name)
        return {"made": made}

    def _free_default(self, base: str) -> str:
        for i in range(1, 50):
            name = base if i == 1 else f"{base}-{i}"
            try:
                self.hub.check_new_agent(name, "agent")
            except HTTPException:
                continue
            with self.hub.store.ro() as c:
                if not self.hub.name_free(c, name):
                    return name
        return base

    # ------------------------------------------------------------ step 4: deploy, pause, resume, remove
    def settings(self, me: dict, body: dict) -> dict:
        with self.hub.store.tx() as c:
            owner = self.owner(c, me)
            cfg = self.config(c, owner)
            if "every" in body:
                v = _int(body["every"])
                if v is None or not EVERY_MIN <= v <= EVERY_MAX:
                    raise ModalHelperError(f"Check every {EVERY_MIN} to {EVERY_MAX} minutes.")
                cfg["every"] = v
            if "cap" in body:
                v = _int(body["cap"])
                if v is None or not CAP_MIN <= v <= CAP_MAX:
                    raise ModalHelperError(f"The daily cap is {CAP_MIN} to {CAP_MAX} minutes.")
                cfg["cap"] = v
            self.save(c, owner, cfg)
            redeploy = cfg["state"] == "on" and "every" in body
        if redeploy:                                     # the schedule lives in the deployment
            return self.deploy(me, None)
        return self.status(me)

    def deploy(self, me: dict, hub_url: Optional[str], rotate: bool = False) -> dict:
        with self.hub.store.ro() as c:
            owner = self.owner(c, me)
            cfg = self.config(c, owner)
            rows = self.agents(c)
        if not rows:
            raise ModalHelperError("Add Claude Code or Codex first (step 2).")
        hub_url = (hub_url or cfg.get("hub_url") or "").rstrip("/")
        if not hub_url or not self.hub.public_host(hub_url):
            raise ModalHelperError("Modal has to reach this hub: open BouncingMoon at its public https address, then deploy.")
        token = self.token(owner)
        if cfg["state"] == "deploying" and self.hub.now() - (cfg.get("since") or 0) < 1800:
            raise ModalHelperError("A deploy is already running.")
        if not self.ops.has_secret(token, mt.SIGNIN_SECRET):
            with self.hub.store.tx() as c:
                cfg = self.config(c, owner)
                cfg.update(error=f"Modal has no secret called {mt.SIGNIN_SECRET} in the account your Modal token belongs to.",
                           fix="Run the setup command (step 3) on your Mac, signed in to Modal with that same account.")
                self.save(c, owner, cfg)
            raise ModalHelperError(cfg["error"] + " " + cfg["fix"])
        if rotate:                                       # Resume: the keys revoked at Pause get new ones, straight into Modal
            for r in rows:
                key = "rly_" + secrets.token_urlsafe(32)
                self.ops.put_secret(token, mt.key_secret(r["handle"]), {mt.KEY_ENV[r["app"]]: key})
                with self.hub.store.tx() as c:
                    c.execute("UPDATE agents SET token_hash=? WHERE handle=?", (self.hub.hash(key), r["handle"]))
                key = None
        helpers = [{"app": r["app"], "name": r["handle"]} for r in rows]
        with self.hub.store.tx() as c:
            cfg = self.config(c, owner)
            cfg.update(state="deploying", since=self.hub.now(), hub_url=hub_url, error=None, fix=None)
            self.save(c, owner, cfg)
            c.execute("UPDATE modal_agents SET running=NULL")

        def run():
            try:
                self.ops.deploy(token, hub_url, helpers, cfg["every"], cfg["tick_seconds"])
                done = {"state": "on", "deployed": self.hub.now(), "error": None, "fix": None}
            except Exception as e:
                done = {"state": "error", "error": f"Modal didn't deploy the helpers: {_short(e)}",
                        "fix": "Check your Modal token and the setup command (step 3), then deploy again."}
            with self.hub.store.tx() as c:
                now = self.config(c, owner)
                won = now["state"] == "deploying"
                if won:
                    now.update(done)
                    self.save(c, owner, now)
            if not won and done["state"] == "on":        # a Pause or Remove meanwhile wins: take the new deployment down
                try:
                    self.ops.stop(token)
                except Exception:
                    pass
        if getattr(self.ops, "inline", False):
            run()
        else:
            threading.Thread(target=run, daemon=True, name="modal-helpers-deploy").start()
        return self.status(me)

    def pause(self, me: dict) -> dict:
        """Stop the schedule and revoke the keys sitting in Modal: while paused they open nothing. The agents stay, in
        their notebooks. Resume makes new keys and deploys again."""
        with self.hub.store.ro() as c:
            owner = self.owner(c, me)
        token = self.token(owner)
        try:
            self.ops.stop(token)
        except Exception as e:
            raise ModalHelperError(f"Modal didn't stop the helpers: {_short(e)}") from None
        with self.hub.store.tx() as c:
            for r in self.agents(c):
                self._revoke(c, r["handle"])
            cfg = self.config(c, owner)
            cfg.update(state="paused", error=None, fix=None)
            self.save(c, owner, cfg)
            c.execute("UPDATE modal_agents SET running=NULL")
        return self.status(me)

    def _revoke(self, c, handle: str) -> None:
        c.execute("UPDATE agents SET token_hash=? WHERE handle=?", (self.hub.hash("revoked_" + secrets.token_urlsafe(32)), handle))
        have = {x["name"] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("agent_keys", "oauth_tokens"):
            if table in have:
                c.execute(f"DELETE FROM {table} WHERE handle=?", (handle,))

    def remove(self, me: dict) -> dict:
        """Everything goes: the Modal app, the keys' secrets, the sign-ins secret, Codex's state volume, and the agents
        (their keys stop at once; what they did stays in the notebooks)."""
        with self.hub.store.ro() as c:
            owner = self.owner(c, me)
            rows = [dict(r) for r in c.execute("SELECT * FROM modal_agents")]
        token = self.hub.modal_token(owner)
        left = []
        if token:
            for step, fn in [("the app", lambda: self.ops.stop(token))] + \
                    [(f"{r['handle']}'s key", lambda h=r["handle"]: self.ops.delete_secret(token, mt.key_secret(h))) for r in rows] + \
                    [("your sign-ins", lambda: self.ops.delete_secret(token, mt.SIGNIN_SECRET)),
                     ("Codex's state", lambda: self.ops.delete_volume(token))]:
                try:
                    fn()
                except Exception:
                    left.append(step)
        with self.hub.store.tx() as c:
            for r in rows:
                self.hub.drop_agent(c, r["handle"])
            c.execute("DELETE FROM modal_agents")
            c.execute("DELETE FROM modal_setup WHERE owner=?", (owner,))
        return {"removed": [r["handle"] for r in rows],
                "left_in_modal": left,
                "note": (f"Modal didn't let BouncingMoon delete {', '.join(left)}: remove them at modal.com." if left else None)}

    # ------------------------------------------------------------ a tick, from Modal (the helper agent's own key)
    def tick(self, me: dict, body: dict) -> dict:
        phase = (body or {}).get("phase")
        now = self.hub.now()
        with self.hub.store.tx() as c:
            r = c.execute("SELECT m.*, a.person FROM modal_agents m JOIN agents a ON a.handle=m.handle WHERE m.handle=?",
                          (me.get("handle"),)).fetchone()
            boss = self.hub.first_owner(c)
            if not r or me.get("role") != "agent" or not boss or r["person"] != boss:
                raise HTTPException(403, "Only the owner's helpers on Modal check in here.")
            cfg = self.config(c, boss)
            day = time.strftime("%Y-%m-%d", time.gmtime(now))
            if phase == "start":
                c.execute("UPDATE modal_agents SET last_tick=? WHERE handle=?", (now, r["handle"]))
                used = c.execute("SELECT COALESCE(SUM(seconds), 0) s FROM modal_usage WHERE day=?", (day,)).fetchone()["s"]
                left = cfg["cap"] * 60 - used
                wait = min(cfg["every"] * 60 * 2 ** max(0, (r["failures"] or 0) - 1), BACKOFF_MAX)
                why = ("paused" if cfg["state"] != "on" else
                       "busy" if r["running"] and now - r["running"] < cfg["tick_seconds"] + 120 else
                       "cap" if left < 30 else
                       "backoff" if r["failures"] and r["error"] != "rate_limited" and now < (r["error_at"] or 0) + wait - 30 else None)
                if why:
                    return {"run": False, "why": why}
                c.execute("UPDATE modal_agents SET running=? WHERE handle=?", (now, r["handle"]))
                return {"run": True, "after": r["cursor"], "seconds_left": int(left), "every": cfg["every"]}
            if phase != "end":
                raise HTTPException(400, "phase: start or end")
            seconds = min(max(float(body.get("seconds") or 0), 0.0), cfg["tick_seconds"] + 120.0)
            c.execute("INSERT INTO modal_usage(day, handle, seconds) VALUES (?,?,?) ON CONFLICT(day, handle) DO UPDATE"
                      " SET seconds=seconds+excluded.seconds", (day, r["handle"], seconds))
            ran = _int(body.get("ran")) or 0
            err = body.get("error")
            err = None if not err else err if err in ERRORS else "crashed"
            cursor = _int(body.get("cursor"))
            c.execute("UPDATE modal_agents SET running=NULL, cursor=MAX(cursor, ?) WHERE handle=?", (cursor or 0, r["handle"]))
            if ran:
                c.execute("UPDATE modal_agents SET last_run=?, last_ran=? WHERE handle=?", (now, ran, r["handle"]))
            if err:
                c.execute("UPDATE modal_agents SET error=?, error_at=?, failures=failures+1 WHERE handle=?", (err, now, r["handle"]))
            elif not body.get("skipped"):
                c.execute("UPDATE modal_agents SET error=NULL, error_at=NULL, failures=0 WHERE handle=?", (r["handle"],))
            return {"ok": True}

    # ------------------------------------------------------------ for the rest of the hub
    @staticmethod
    def on_modal(c, handle: str) -> Optional[dict]:
        """{app, every, state} for an owner's helper on Modal, else None."""
        r = c.execute("SELECT * FROM agents WHERE handle=?", (handle,)).fetchone()
        if not r or "modal" not in r.keys() or not r["modal"]:
            return None
        return json.loads(r["modal"])


def _int(v) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _short(e: Exception) -> str:
    """An error from Modal, short. Modal's messages carry no secrets; still never more than a line."""
    return " ".join(str(e).split())[:200] or type(e).__name__


def mount(app, hub, helpers: ModalHelpers) -> None:
    auth, origin = hub.auth, hub.origin

    def guard(fn, *a):
        try:
            return fn(*a)
        except ModalHelperError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/modal-helpers")
    def status(me: dict = Depends(auth)):
        return helpers.status(me)

    @app.post("/modal-helpers/agents")
    def add(body: dict, me: dict = Depends(auth)):
        return guard(helpers.add, me, body)

    @app.put("/modal-helpers/settings")
    def settings(body: dict, me: dict = Depends(auth)):
        return guard(helpers.settings, me, body if isinstance(body, dict) else {})

    @app.post("/modal-helpers/deploy")
    def deploy(request: Request, me: dict = Depends(auth)):
        return guard(helpers.deploy, me, origin(request))

    @app.post("/modal-helpers/pause")
    def pause(me: dict = Depends(auth)):
        return guard(helpers.pause, me)

    @app.post("/modal-helpers/resume")
    def resume(request: Request, me: dict = Depends(auth)):
        return guard(helpers.deploy, me, origin(request), True)

    @app.delete("/modal-helpers")
    def remove(me: dict = Depends(auth)):
        return guard(helpers.remove, me)

    @app.post("/modal-helpers/tick")
    def tick(body: dict, me: dict = Depends(auth)):
        return helpers.tick(me, body if isinstance(body, dict) else {})
