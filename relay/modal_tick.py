"""The owner's Claude Code and Codex helpers on the owner's own Modal account: they keep working when the Mac is off.

This file is the part that runs on Modal (and the hub uses build_app() to deploy it there with the owner's Modal token).
Standard library and cli.py only, so the container needs nothing else.

Every few minutes Modal starts one container (never two at once). For each enabled helper it asks the hub whether to run
now (paused, over the daily cap or backing off after an error: skip), then asks for that agent's tasks (GET /tasks/mine)
with the agent's own BouncingMoon key. Only when there are tasks does it wake the app, exactly as the helper on a Mac does
(cli._wake and cli.helper_argv: the same prompt, the same BouncingMoon-only tools, the same flags), then reports how long it
ran and, when something went wrong, which kind of problem it was. It never reports the app's output or any sign-in.

Sign-ins come from the owner's own Modal secret (`bouncingmoon-helpers`), which the owner made on their Mac:
  CLAUDE_CODE_OAUTH_TOKEN   what `claude setup-token` prints (Claude Code reads this variable itself)
  CODEX_AUTH_JSON           a Codex auth.json made for Modal alone; copied once into CODEX_HOME on a Modal volume, where
                            Codex keeps refreshing it (a copy re-seeded every time would go stale: its refresh token rotates)
The hub never sees either. Each helper's BouncingMoon key is in its own Modal secret (BM_KEY_CLAUDE_CODE, BM_KEY_CODEX).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Optional

APP_NAME = "bouncingmoon-helpers"           # the Modal app
SIGNIN_SECRET = "bouncingmoon-helpers"      # the owner's sign-ins, made on their Mac; the hub only names it
STATE_VOLUME = "bouncingmoon-helpers-state" # Codex's own folder (its refreshed auth.json), in the owner's Modal account
KEY_ENV = {"claude-code": "BM_KEY_CLAUDE_CODE", "codex": "BM_KEY_CODEX"}
CLAUDE_CODE_VERSION = "2.1.329"             # pinned: the versions the helper's flags were checked against
CODEX_VERSION = "0.172.0"
NODE_IMAGE = "node:22-bookworm-slim"
TICK_SECONDS = 50 * 60                      # one tick, all helpers together
MARGIN = 60                                 # seconds kept free at the end of a tick to report
START_SECONDS = 5                           # a container's start, counted toward the daily cap
CODEX_HOME = "/state/codex"


def key_secret(handle: str) -> str:
    return f"bouncingmoon-key-{handle}"


# ---------------------------------------------------------------- what went wrong, as a kind (never the output itself)
_SIGNIN = re.compile(r"oauth token has expired|invalid api key|invalid bearer token|not logged in|please run /login|"
                     r"authentication_error|login expired|refresh_token_reused|refresh token|token_expired|token expired|"
                     r"log in again|sign in again|401 unauthorized|status 401|\b401\b", re.I)
_RATE = re.compile(r"rate.?limit|usage limit|too many requests|\b429\b|quota|limit reached|overloaded", re.I)


def classify(code: int, text: str) -> Optional[str]:
    """The kind of problem a wake had, from its exit code and output: None when it went fine."""
    if code == 0:
        return None
    if code == 124:
        return "timeout"
    if code == 127:
        return "not_installed"
    if _SIGNIN.search(text or ""):
        return "signin"
    if _RATE.search(text or ""):
        return "rate_limited"
    return "crashed"


def seed_codex(environ, home: str = CODEX_HOME) -> Optional[str]:
    """Put the owner's Codex sign-in where Codex reads it. Copied only when missing or when the owner ran the setup
    command again (a new seed): otherwise the copy Codex refreshed itself stays. Returns a problem kind or None."""
    seed = (environ.get("CODEX_AUTH_JSON") or "").strip()
    auth, marker = os.path.join(home, "auth.json"), os.path.join(home, ".seed")
    if not seed:
        return None if os.path.exists(auth) else "missing_signin"
    try:
        json.loads(seed)
    except ValueError:
        return "bad_signin"
    digest = hashlib.sha256(seed.encode()).hexdigest()
    os.makedirs(home, mode=0o700, exist_ok=True)
    try:
        with open(marker) as f:
            same = f.read().strip() == digest
    except OSError:
        same = False
    if same and os.path.exists(auth):
        return None
    fd = os.open(auth + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(seed)
    os.replace(auth + ".tmp", auth)
    with open(marker, "w") as f:
        f.write(digest)
    return None


def wake_env(app: str, environ, name: str, new: list) -> dict:
    """What the app's process gets: the container's environment without the other app's sign-in or any BouncingMoon key
    (the app's connector reads its key from the agent's file through cli.py's header helper, as on a Mac)."""
    drop = set(KEY_ENV.values()) | {"RELAY_TOKEN"}
    drop |= {"CODEX_AUTH_JSON"} if app == "claude-code" else {"CLAUDE_CODE_OAUTH_TOKEN"}
    env = {k: v for k, v in environ.items() if k not in drop}
    env.update(RELAY_AGENT=name, RELAY_NEW_TASKS=",".join(str(t["id"]) for t in new))
    if app == "codex":
        env["CODEX_HOME"] = environ.get("CODEX_HOME") or CODEX_HOME
    return env


def run_tick(hub_url: str, helpers: list, environ=None, limit: float = TICK_SECONDS, cli=None, log=print,
             clock=time.time, logdir: str = "/tmp") -> list:
    """One tick: each helper in turn. `helpers`: [{"app": "claude-code", "name": "claude-code-modal"}]. Returns what
    happened to each, as reported to the hub. `cli` is relay.cli (tests pass a stand-in)."""
    if cli is None:
        from relay import cli
    environ = dict(os.environ if environ is None else environ)
    t0 = last = clock()
    first = True
    done = []
    for hp in helpers:
        app, name = hp.get("app"), hp.get("name")
        key = environ.get(KEY_ENV.get(app, ""), "")
        if app not in KEY_ENV or not key or not cli.HANDLE_OK.match(name or ""):
            log(f"{name}: no BouncingMoon key for it in this container; skipped")
            continue
        cli.save_config(hub_url, name, key)              # where the app's connector reads its key, as on a Mac
        hub = cli.Hub(hub_url, key)
        out = {"app": app, "name": name, "ran": 0, "exit": None, "error": None, "cursor": None}

        def spent() -> float:
            nonlocal last, first
            now = clock()
            s = now - last + (START_SECONDS if first else 0)
            last, first = now, False
            return round(s, 1)
        try:
            plan = hub.post("/modal-helpers/tick", {"phase": "start", "app": app}) or {}
        except cli.BouncingMoonError as e:
            log(f"{name}: the hub didn't answer ({e}); skipped")
            continue
        if not plan.get("run"):
            log(f"{name}: skipped ({plan.get('why') or 'not now'})")
            out["skipped"] = plan.get("why")
            _end(hub, cli, out, spent(), log)
            done.append(out)
            continue
        problem = None
        if app == "claude-code" and not environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
            problem = "missing_signin"
        elif app == "codex":
            problem = seed_codex(environ, environ.get("CODEX_HOME") or CODEX_HOME)
        if problem:
            out["error"] = problem
            _end(hub, cli, out, spent(), log)
            done.append(out)
            continue
        after = int(plan.get("after") or 0)
        try:
            box = hub.get("/tasks/mine", after=after, wait=0)
        except cli.BouncingMoonError as e:
            log(f"{name}: couldn't read its tasks ({e})")
            out["error"] = "hub"
            _end(hub, cli, out, spent(), log)
            done.append(out)
            continue
        new = [t for t in box.get("tasks") or [] if (t.get("turn") or 0) > after]
        if not new:
            _end(hub, cli, out, spent(), log)
            done.append(out)
            continue
        left = min(limit - (clock() - t0) - MARGIN, float(plan.get("seconds_left") or 0))
        if left < 60:
            out["skipped"] = "time"
            _end(hub, cli, out, spent(), log)
            done.append(out)
            continue
        path = os.path.join(logdir, f"bm-{name}.log")
        with open(path, "w", buffering=1, encoding="utf-8", errors="replace") as f:
            code = cli._wake(None, app, hub, name, wake_env(app, environ, name, new), f, left, log)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                tail = f.read()[-20000:]
        except OSError:
            tail = ""
        log(f"{name}: woke {app} for {len(new)} task(s), exit {code}\n{tail[-4000:]}")    # to the owner's Modal logs only
        out.update(ran=len(new), exit=code, error=classify(code, tail))
        if code == 0:
            out["cursor"] = max(t["turn"] for t in new)
        _end(hub, cli, out, spent(), log)
        done.append(out)
    return done


def _end(hub, cli, out: dict, seconds: float, log) -> None:
    body = {"phase": "end", "app": out["app"], "seconds": seconds, "ran": out["ran"], "exit": out["exit"],
            "error": out["error"], "cursor": out["cursor"], "skipped": out.get("skipped")}
    out["seconds"] = seconds
    try:
        hub.post("/modal-helpers/tick", body)
    except cli.BouncingMoonError as e:
        log(f"{out['name']}: couldn't report to the hub ({e})")


def tick() -> None:
    """What Modal runs on the schedule. Its settings come from the deployment's environment."""
    helpers = json.loads(os.environ.get("BM_HELPERS") or "[]")
    run_tick(os.environ["BM_HUB_URL"], helpers, limit=float(os.environ.get("BM_TICK_SECONDS") or TICK_SECONDS))
    try:                                                     # keep what Codex refreshed for the next tick
        import modal
        modal.Volume.from_name(STATE_VOLUME).commit()
    except Exception:
        pass


# ---------------------------------------------------------------- the deployment (runs in the hub, with the owner's token)
def build_app(hub_url: str, helpers: list, every: int, tick_seconds: int = TICK_SECONDS):
    """The Modal app: `tick` every `every` minutes, one container at a time, with the sign-ins secret and each helper's key
    secret. Files: this module and cli.py, unmodified."""
    import modal
    here = os.path.dirname(os.path.abspath(__file__))
    image = (modal.Image.from_registry(NODE_IMAGE, add_python="3.12")
             .run_commands(f"npm install -g @anthropic-ai/claude-code@{CLAUDE_CODE_VERSION} @openai/codex@{CODEX_VERSION}"
                           " && claude --version && codex --version")
             .add_local_file(os.path.join(here, "__init__.py"), "/root/relay/__init__.py")
             .add_local_file(os.path.join(here, "cli.py"), "/root/relay/cli.py")
             .add_local_file(os.path.join(here, "modal_tick.py"), "/root/relay/modal_tick.py"))
    secrets = [modal.Secret.from_name(SIGNIN_SECRET)] + [modal.Secret.from_name(key_secret(h["name"])) for h in helpers]
    app = modal.App(APP_NAME, include_source=False)
    app.function(image=image, schedule=modal.Period(minutes=int(every)), secrets=secrets, timeout=int(tick_seconds),
                 max_containers=1, retries=0, cpu=1.0, memory=2048,
                 volumes={"/state": modal.Volume.from_name(STATE_VOLUME, create_if_missing=True)},
                 env={"BM_HUB_URL": hub_url, "BM_HELPERS": json.dumps(helpers), "BM_TICK_SECONDS": str(int(tick_seconds)),
                      "CODEX_HOME": CODEX_HOME},
                 name="tick")(tick)
    return app
