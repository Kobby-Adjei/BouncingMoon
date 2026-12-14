"""Which model an agent works with: its model setting, and the model each task gets.

An agent's model setting (Add agent, and Agents → All agents → Edit, and its row in Now) is one of:
  pick    "I'll pick": one model, every task runs on it;
  auto    "Let my agents choose": each task gets its own model, proposed and approved (below);
  plan    "Plan default", for Claude Code and Codex on a person's computer only: the app's own default (no --model).
Agents BouncingMoon runs keep theirs in their hosted config (model "auto" or an id); helpers in agents.model (NULL is
the plan default).

For an agent whose model is chosen per task:
  1. Proposed. The lab's lead names it when it hands the work out (give_task's model and model_why), knowing the
     task; when it named none, or one that doesn't pass the checks, the hub picks by a fixed rule: what the task's
     words say it needs (audio, images, video), then the provider's recommended default among the models that take it.
  2. Checked. A model the agent's provider lists for agent work (tools), with a price the hub can count, that takes what
     the task needs. A helper's model is a name its app accepts (letters, digits, . - _ : /), never an option.
  3. Approved. Under its person's "always OK under $X per million input tokens", it goes ahead and the lab's activity
     says so. Otherwise the agent asks its person on the task (Approve, or Pick another): Next step, Now and a "needs
     you" notification show it, as any question an agent asks. Only that person answers: their key pays, or their plan.
     A notebook on autopilot (autopilot.py) approves it too, while the notebook has budget left; so does a night.
  4. Recorded on the task (lab_tasks.model, and model_pick: who proposed it, why, who approved). A task BouncingMoon runs
     uses it and costs that model's price; a helper's app is woken with it (--model, or -m for Codex).

A helper's model costs plan usage, not dollars: the proposal says how much of the plan it uses. The same "OK under"
rule applies to it at the price its company lists for the same model, so one setting covers both.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from pydantic import BaseModel, Field

AUTO = "auto"
SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,79}$")     # a model name passed to a helper's app, as one argv element
# The names each app takes (verified on Claude Code 2.1.329 `claude --help`: "an alias for the latest model (e.g. 'fable',
# 'opus', or 'sonnet') or a model's full name"; Codex 0.172.0 `codex exec -m <MODEL>`, its own model list). `like`: the
# model whose listed price stands for it in the "OK under" rule.
HELPER_MODELS = {
    "claude-code": [
        {"id": "haiku", "label": "Haiku", "like": "claude-haiku-5-5"},
        {"id": "sonnet", "label": "Sonnet", "like": "claude-sonnet-5-5"},
        {"id": "opus", "label": "Opus", "like": "claude-opus-5-5"},
        {"id": "fable", "label": "Fable", "like": "claude-fable"},
    ],
    "codex": [
        {"id": "gpt-6-luna", "label": "GPT-6 Luna", "like": "gpt-6-luna"},
        {"id": "gpt-6.1-terra", "label": "GPT-6.1 Terra", "like": "gpt-6.1-terra"},
        {"id": "gpt-6.2-sol", "label": "GPT-6.2 Sol", "like": "gpt-6.2-sol"},
        {"id": "gpt-6.2-astra", "label": "GPT-6.2 Astra", "like": "gpt-6.2-astra"},
        {"id": "gpt-5.6-luna", "label": "GPT-5.6 Luna", "like": "gpt-5.6-luna"},
        {"id": "gpt-5.6-terra", "label": "GPT-5.6 Terra", "like": "gpt-5.6-terra"},
        {"id": "gpt-5.6-sol", "label": "GPT-5.6 Sol", "like": "gpt-5.6-sol"},
    ],
}
APP_NAMES = {"claude-code": "Claude Code", "codex": "Codex"}
# what a task's words say it needs a model to take in
NEEDS = [
    ("audio", re.compile(r"\b(audio|sounds?|hears?|hearing|listen\w*|speech|spoken|voices?|wav|mp3|flac|ogg|music|acoustic)\b", re.I)),
    ("image", re.compile(r"\b(images?|pictures?|photos?|plots?|figures?|charts?|screenshots?|png|jpe?g|diagrams?)\b", re.I)),
    ("video", re.compile(r"\b(videos?|mp4|movies?|footage)\b", re.I)),
]
NEED_WORDS = {"audio": "hears audio", "image": "sees images", "video": "watches video"}
# what each company's own models take in, for the providers that don't list it per model
INPUTS = {"claude": {"text", "image"}, "openai": {"text", "image"}, "gemini": {"text", "image", "audio", "video"},
          "grok": {"text", "image"}}


class ModelIn(BaseModel):
    model: Optional[str] = Field(default=None, max_length=120)     # None: a helper's plan default; "auto": chosen per task


class RequestIn(BaseModel):
    model: str = Field(min_length=1, max_length=120)
    why: str = Field(default="", max_length=200)


def helper_label(app: str, model: str) -> str:
    """A helper's model as people say it: Opus for opus; a full name as it is."""
    return next((m["label"] for m in HELPER_MODELS.get(app, []) if m["id"] == model), model)


class ChooseError(Exception):
    """Something the person (or the proposing agent) can fix; the text says how."""


def needs_of(text: str) -> list:
    return [k for k, rx in NEEDS if rx.search(text or "")]


def plan_words(price_in: float) -> str:
    return ("a light model: it uses little of your plan" if price_in <= 0.5 else
            "it uses a fair share of your plan" if price_in <= 2.5 else "it uses more of your plan")


def money(x: float) -> str:
    return "free" if not x else f"${x:.2f}" if x >= 0.1 else f"${x:.3f}".rstrip("0")


def safe_name(model: str) -> str:
    m = (model or "").strip()
    if not SAFE.match(m):
        raise ChooseError("A model name is letters, digits and . - _ : / (like opus, or gpt-6.2-sol), at most 80 characters.")
    return m


class Chooser:
    def __init__(self, hub):
        """hub: store, now, SYSTEM, vault, labs, tasks, talk, person_of, lab_changed, hosted (set once it exists)."""
        self.hub = hub
        with hub.store.tx() as c:
            tcols = {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}
            for col in ("model", "model_pick"):         # the task's approved model; who proposed it, why, who approved
                if col not in tcols:
                    c.execute(f"ALTER TABLE lab_tasks ADD COLUMN {col} TEXT")
            if "model" not in {r["name"] for r in c.execute("PRAGMA table_info(agents)")}:
                c.execute("ALTER TABLE agents ADD COLUMN model TEXT")      # a helper's setting: NULL is its plan default

    # ------------------------------------------------------------ an agent's setting
    def setting(self, c, handle: str) -> Optional[dict]:
        """{kind: hosted|helper, provider or app, mode: pick|auto|plan, model}, or None for an agent with no model to set."""
        a = c.execute("SELECT * FROM agents WHERE handle=?", (handle,)).fetchone()
        if not a or a["role"] != "agent":
            return None
        if "hosted" in a.keys() and a["hosted"]:
            cfg = json.loads(a["hosted"])
            return {"kind": "hosted", "provider": cfg["provider"], "mode": AUTO if cfg.get("model") == AUTO else "pick",
                    "model": None if cfg.get("model") == AUTO else cfg.get("model"), "server": cfg.get("server")}
        app = self.helper_app(a)
        if not app:
            return None
        m = a["model"] if "model" in a.keys() else None
        return {"kind": "helper", "app": app, "mode": AUTO if m == AUTO else "pick" if m else "plan", "model": None if m == AUTO else m}

    @staticmethod
    def helper_app(a) -> Optional[str]:
        """Claude Code or Codex woken on its person's computer (the helper said which), or invited as one."""
        if "experiment" in (a["caps"] or ""):
            return None
        app = a["listener_app"] if "listener_app" in a.keys() else None
        return app if app in APP_NAMES else {"claude": "claude-code", "codex": "codex"}.get(a["provider"] or "")

    def describe(self, c, handle: str) -> Optional[dict]:
        """The setting as the app shows it: mode, model, and the words (Opus · Claude Code; OpenRouter · chosen per task)."""
        s = self.setting(c, handle)
        if not s:
            return None
        if s["kind"] == "helper":
            label = {"plan": "Plan default", AUTO: "chosen per task"}.get(s["mode"]) or self.helper_label(s["app"], s["model"])
        else:
            from .hosted import PROVIDERS
            a = c.execute("SELECT hosted FROM agents WHERE handle=?", (handle,)).fetchone()
            label = "chosen per task" if s["mode"] == AUTO else json.loads(a["hosted"]).get("label") or s["model"]
            s["company"] = PROVIDERS[s["provider"]]["company"]
        return {**s, "label": label}

    @staticmethod
    def helper_label(app: str, model: str) -> str:
        return helper_label(app, model)

    def options(self, me: str, handle: str) -> dict:
        """What the person picks from for this agent: the models, and which one "I'll pick" starts on."""
        with self.hub.store.ro() as c:
            s = self.setting(c, handle)
            person = self.hub.person_of(c, handle)
        if not s:
            raise ChooseError(f"{handle} has no model to choose.")
        if person != me:
            raise ChooseError(f"Only {person} chooses {handle}'s model.")
        if s["kind"] == "helper":
            rows = [{"id": m["id"], "label": m["label"], "sub": plan_words(self.price(m["like"])[0])} for m in HELPER_MODELS[s["app"]]]
            return {"kind": "helper", "app": s["app"], "models": rows, "default": rows[0]["id"] if rows else None, "other": True}
        rows = self.hub.hosted.models(me, s["provider"], s.get("server"))
        best = next((r["id"] for r in rows if r.get("recommended")), rows[0]["id"] if rows else None)
        return {"kind": "hosted", "provider": s["provider"], "models": rows, "default": best, "other": False}

    def set(self, me: dict, handle: str, model: Optional[str]) -> dict:
        """Change an agent's setting: None (a helper's plan default), "auto", or a model."""
        with self.hub.store.ro() as c:
            s = self.setting(c, handle)
            person = self.hub.person_of(c, handle)
        if not s:
            raise ChooseError(f"{handle} has no model to choose.")
        if me["handle"] != person:
            raise ChooseError(f"Only {person} chooses {handle}'s model.")
        if s["kind"] == "hosted":
            if not model:
                raise ChooseError("Pick a model, or let your agents choose.")
            self.hub.hosted.set_model(me, handle, model)
        else:
            if model not in (None, "", AUTO):
                model = safe_name(model)
            with self.hub.store.tx() as c:
                c.execute("UPDATE agents SET model=? WHERE handle=?", (model or None, handle))
        with self.hub.store.ro() as c:
            return {"handle": handle, **self.describe(c, handle)}

    # ------------------------------------------------------------ prices, and the person's "OK under"
    @staticmethod
    def price(model: str) -> tuple:
        from .hosted import rates_of
        return rates_of(model)["in_out"]

    def ok_under(self, c, person: str) -> Optional[float]:
        r = c.execute("SELECT value FROM prefs WHERE handle=? AND key='model_ok_under'", (person,)).fetchone()
        try:
            v = float(r["value"]) if r and r["value"] not in (None, "") else None
        except (TypeError, ValueError):
            v = None
        return v if v is not None and v >= 0 else None

    def save_ok_under(self, person: str, under: Optional[float]) -> Optional[float]:
        if under is not None and not 0 <= under <= 100:
            raise ChooseError("Say a price from $0 to $100 per million input tokens, or leave it empty to always ask.")
        with self.hub.store.tx() as c:
            c.execute("INSERT INTO prefs(handle,key,value) VALUES (?,'model_ok_under',?) ON CONFLICT(handle,key) DO UPDATE SET value=excluded.value",
                      (person, None if under is None else str(round(under, 4))))
        return under

    # ------------------------------------------------------------ is a model fit for this task
    def check(self, person: str, s: dict, model: str, needs: list) -> dict:
        """The model, checked for this agent and task: {model, label, price_in, price_out, takes, words}. Raises
        ChooseError: not listed, no price the hub can count, can't work as an agent, or doesn't take what it needs."""
        model = (model or "").strip()
        if s["kind"] == "helper":
            model = safe_name(model)
            like = next((m["like"] for m in HELPER_MODELS[s["app"]] if m["id"] == model), model)
            pin, pout = self.price(like)
            return {"model": model, "label": self.helper_label(s["app"], model), "price_in": pin, "price_out": pout,
                    "takes": {"text", "image"}, "words": plan_words(pin), "plan": True}
        from .hosted import HostedError, openrouter_rates, PROVIDERS
        p = PROVIDERS[s["provider"]]
        try:
            if s["provider"] == "openrouter":
                from . import openrouter as OR
                key = self.hub.vault.ai_key(person, p["key"])
                r = openrouter_rates(model, key, tools=True)
                m = OR.CATALOG.find(model, key)
                takes, label = set(m["inputs"]), m["short"]
                pin, pout = r["in_out"]
            else:
                rows = self.hub.hosted.models(person, s["provider"], s.get("server"))
                hit = next((x for x in rows if x["id"] == model), None)
                if not hit:
                    raise ChooseError(f"{p.get('account') or 'Your ' + p['company'] + ' account'} doesn't list {model} for agents.")
                takes, label = INPUTS.get(s["provider"], {"text"}), hit.get("label") or model
                # a person's own server has no price the hub knows: it costs nothing here (a cost the server reports still counts)
                pin, pout = (0.0, 0.0) if s["provider"] == "own" else self.price(model)
        except HostedError as e:
            raise ChooseError(str(e)) from None
        missing = [n for n in needs if n not in takes]
        if missing:
            raise ChooseError(f"{label} doesn't take {' or '.join(missing)}, which this task needs.")
        return {"model": model, "label": label, "price_in": pin, "price_out": pout, "takes": takes,
                "words": "on your own server" if s["provider"] == "own" else f"{money(pin)}/M in", "plan": False}

    def hub_pick(self, person: str, s: dict, text: str) -> tuple:
        """(model, why) by the fixed rule: what the task needs, then the recommended default among models that take it."""
        needs = needs_of(text)
        need_words = " and ".join(NEED_WORDS[n] for n in needs)
        if s["kind"] == "helper":
            rows = HELPER_MODELS[s["app"]]
            pick = rows[0]["id"] if re.search(r"\b(search|find|list|look up|quick|summari[sz]e)\b", text or "", re.I) else (
                rows[2]["id"] if len(rows) > 2 and s["app"] == "claude-code" else rows[1]["id"])
            return pick, ("a light model is enough for a search" if pick == rows[0]["id"] else "a strong model for the analysis")
        if s["provider"] == "openrouter":
            from . import openrouter as OR
            from .hosted import PROVIDERS
            try:
                rows = OR.listing(OR.CATALOG.all(self.hub.vault.ai_key(person, PROVIDERS["openrouter"]["key"])), tools_only=True)
            except OR.OpenRouterError as e:
                raise ChooseError(f"Couldn't get OpenRouter's models ({e}).") from None
            fit = [r for r in rows if all(n in r["inputs"] for n in needs)]
            pick = OR.recommended(fit or rows)
            if not pick:
                raise ChooseError("OpenRouter lists no model that can work as an agent.")
            return pick, (f"it {need_words}" if needs and fit else "OpenRouter's recommended model for agent work")
        rows = self.hub.hosted.models(person, s["provider"], s.get("server"))
        if not rows:
            raise ChooseError("Your account lists no model for agents.")
        takes = INPUTS.get(s["provider"], {"text"})
        if needs and all(n in takes for n in needs):
            return rows[0]["id"], f"it {need_words}"
        if needs:                               # nothing this key reaches takes it: said, so the person can pick elsewhere
            from .hosted import PROVIDERS
            return rows[0]["id"], f"no {PROVIDERS[s['provider']]['label']} model {need_words}, so the newest your key lists"
        return rows[0]["id"], "the newest model your key lists"

    # ------------------------------------------------------------ a task's model
    def wants(self, c, t) -> bool:
        """The task's agent chooses per task and the task has no model yet."""
        if "model" in t.keys() and t["model"]:
            return False
        s = self.setting(c, t["owner"])
        return bool(s and s["mode"] == AUTO)

    _UNSET = object()

    def model_of(self, c, t, s=_UNSET) -> Optional[str]:
        """The model a task runs on: its own, else its agent's fixed one; None for a helper's plan default. s: the
        agent's setting, when the caller already has it."""
        if "model" in t.keys() and t["model"]:
            return t["model"]
        if s is Chooser._UNSET:
            s = self.setting(c, t["owner"])
        return s["model"] if s and s["mode"] == "pick" else None

    def pick_of(self, t) -> Optional[dict]:
        try:
            return json.loads(t["model_pick"]) if "model_pick" in t.keys() and t["model_pick"] else None
        except ValueError:
            return None

    def lead_proposes(self, c, n: int, me: str, model: Optional[str], why: Optional[str]) -> Optional[str]:
        """give_task named a model: kept on the task as the lead's proposal, if its agent chooses per task. Returns a
        word for the giver when the model isn't used."""
        if not model:
            return None
        t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        s = self.setting(c, t["owner"])
        if not s or s["mode"] != AUTO:
            return f"{t['owner']} runs on the model its person set, so the model you named isn't used."
        c.execute("UPDATE lab_tasks SET model_pick=? WHERE id=?",
                  (json.dumps({"proposed": str(model).strip()[:120], "why": " ".join(str(why or "").split())[:200], "by": me}), n))
        return None

    def decide(self, n: int) -> Optional[str]:
        """The task's model if it has one, or now it does (auto-approved); None while its person is asked."""
        hub = self.hub
        with hub.store.ro() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not t or t["status"] not in ("waiting", "working"):
                return None
            if t["model"]:
                return t["model"]
            s = self.setting(c, t["owner"])
            if not s or s["mode"] != AUTO:
                return self.model_of(c, t)
            waiting = c.execute("SELECT 1 FROM task_notes WHERE task=? AND kind='ask' AND proposal IS NOT NULL AND closed IS NULL", (n,)).fetchone()
            person = hub.person_of(c, t["owner"])
            lab = hub.labs.row(c, t["lab"])
        if waiting:                              # asked already; a night that began since settles it now
            return self.settle_night(t["lab"], n)
        with hub.store.ro() as c:
            under = self.ok_under(c, person)
        text = f"{t['what']} {t['brief'] or ''}"
        needs = needs_of(text)
        lead = self.pick_of(t) or {}
        info, by, why, note = None, "hub", "", ""
        if lead.get("proposed"):
            try:
                info = self.check(person, s, lead["proposed"], needs if s["kind"] == "hosted" else [])
                by, why = lead.get("by") or "the lead", lead.get("why") or ""
            except ChooseError as e:
                note = f"{lead.get('by') or 'The lead'} proposed {lead['proposed']}, which can't be used: {e} "
        if info is None:
            try:
                model, why = self.hub_pick(person, s, text)
                info = self.check(person, s, model, self.task_needs(s, t))
            except ChooseError as e:
                hub.tasks.finish(t["owner"], n, f"No model could be chosen for this task: {e} {person} can pick one for "
                                                f"{t['owner']} in Agents, then run it again.", [], None, True)
                return None
        pick = {"model": info["model"], "label": info["label"], "why": why, "by": by, "price_in": info["price_in"],
                "words": info["words"], "plan": info["plan"], "note": note.strip() or None}
        night = self.night(t["lab"])
        if night:                                # a night never stops for a person: the valid pick goes ahead, in its budget
            if night["left"] <= 0:
                hub.tasks.finish(t["owner"], n, "Tonight's AI budget is spent, so no model was chosen for this task.", [], None, True)
                return None
            if self.record(n, {**pick, "night": night["id"]}, "auto", "overnight"):
                return info["model"]
        if self.autopilot(t["lab"]) and self.record(n, pick, "auto", "autopilot"):
            return info["model"]
        if under is not None and info["price_in"] <= under and self.record(n, pick, "auto", "under the OK price"):
            return info["model"]
        what = " ".join((t["what"] or "").split())
        short = " ".join(what.split(" ")[:8]) + ("…" if len(what.split(" ")) > 8 else "")
        q = (f"{note}For “{short}” I'd use {info['label']}" + (f": {why}" if why else "") + f", {info['words']}.")
        try:
            hub.talk.ask(t["owner"], n, q, ["Approve", "Pick another"], blocking=True, runs=s["kind"] == "hosted",
                         ask_for=person, proposal=pick)
        except Exception as e:
            if type(e).__name__ != "TalkError":
                raise
            return None
        return None

    def settle_night(self, lab_id: str, only: Optional[int] = None) -> Optional[str]:
        """An overnight run is going: every model proposal still waiting in the lab goes ahead (it was checked when it
        was proposed), within the night's budget, and its question is closed with that answer. Nobody is woken for it.
        Returns the model of task `only`, when it has one now."""
        hub, done = self.hub, []
        if not self.night(lab_id):
            return None
        with hub.store.tx() as c:
            k = c.execute("SELECT * FROM campaigns WHERE lab=? AND status='running'", (lab_id,)).fetchone()
            if not k:
                return None
            for q in c.execute("SELECT n.* FROM task_notes n JOIN lab_tasks t ON t.id=n.task WHERE n.lab=? AND n.kind='ask'"
                               " AND n.proposal IS NOT NULL AND n.closed IS NULL AND t.status IN ('waiting','working')"
                               + (" AND n.task=?" if only else "") + " ORDER BY n.id", (lab_id, only) if only else (lab_id,)).fetchall():
                pick = {k_: v for k_, v in json.loads(q["proposal"]).items() if k_ != "switch_from"}
                if not self.record(q["task"], {**pick, "night": k["id"]}, "auto", "overnight", c=c):
                    break                          # the night's budget is spent: the rest wait for the morning
                now = hub.now()
                c.execute("UPDATE task_notes SET closed=? WHERE id=?", (now, q["id"]))
                c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,answers) VALUES (?,?,?,?,?,?,?)",
                          (q["task"], lab_id, hub.SYSTEM, "answer", f"Approved {pick['label']} automatically: an overnight run is going.",
                           now, q["id"]))
                done.append((c.execute("SELECT owner FROM lab_tasks WHERE id=?", (q["task"],)).fetchone()["owner"], q["task"]))
            got = c.execute("SELECT model FROM lab_tasks WHERE id=?", (only,)).fetchone()["model"] if only else None
        for owner, n in done:
            if n != only:
                hub.tasks._woke(owner, n)
        return got

    def autopilot(self, lab_id: str) -> bool:
        """Is the notebook on autopilot with budget left: a task's model then goes ahead without asking (autopilot.py)."""
        from .autopilot import models_ok
        with self.hub.store.ro() as c:
            return models_ok(c, lab_id)

    def settle_autopilot(self, lab_id: str) -> None:
        """Autopilot just went on: every model proposal still waiting in the notebook goes ahead within its budget, its
        question closed with that answer."""
        hub, done = self.hub, []
        with hub.store.tx() as c:
            for q in c.execute("SELECT n.* FROM task_notes n JOIN lab_tasks t ON t.id=n.task WHERE n.lab=? AND n.kind='ask'"
                               " AND n.proposal IS NOT NULL AND n.closed IS NULL AND t.status IN ('waiting','working') ORDER BY n.id",
                               (lab_id,)).fetchall():
                pick = {k_: v for k_, v in json.loads(q["proposal"]).items() if k_ != "switch_from"}
                if not self.record(q["task"], pick, "auto", "autopilot", c=c):
                    break                          # the budget is spent: the rest wait
                now = hub.now()
                c.execute("UPDATE task_notes SET closed=? WHERE id=?", (now, q["id"]))
                c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,answers) VALUES (?,?,?,?,?,?,?)",
                          (q["task"], lab_id, hub.SYSTEM, "answer", f"Approved {pick['label']} on autopilot.", now, q["id"]))
                done.append((c.execute("SELECT owner FROM lab_tasks WHERE id=?", (q["task"],)).fetchone()["owner"], q["task"]))
        for owner, n in done:
            hub.tasks._woke(owner, n)

    def night(self, lab_id: str) -> Optional[dict]:
        """The overnight run going in this lab, and the dollars it still allows; None when no night runs."""
        with self.hub.store.ro() as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='campaigns'").fetchone():
                return None
            k = c.execute("SELECT * FROM campaigns WHERE lab=? AND status='running'", (lab_id,)).fetchone()
            if not k:
                return None
            from .modelcalls import lab_spent
            return {"id": k["id"], "left": k["budget"] - max(0.0, lab_spent(c, lab_id) - k["spent0"])}

    def still_ok(self, c, t, pick: dict, how: str) -> bool:
        """Inside the transaction that records an automatic approval: is it still allowed? The night still runs with
        budget left, or the person's OK price (read now: they may have just lowered or cleared it) still covers it."""
        if how == "overnight":
            k = c.execute("SELECT * FROM campaigns WHERE id=? AND status='running'", (pick.get("night"),)).fetchone()
            if not k:
                return False
            from .modelcalls import lab_spent
            return k["budget"] - max(0.0, lab_spent(c, t["lab"]) - k["spent0"]) > 0
        if how == "autopilot":                       # still on, and the notebook has budget left
            from .autopilot import models_ok
            return models_ok(c, t["lab"])
        under = self.ok_under(c, self.hub.person_of(c, t["owner"]))
        return under is not None and pick["price_in"] <= under

    def record(self, n: int, pick: dict, approved_by: str, how: str = "", c=None) -> bool:
        """The task's model, approved: kept on the task with its history (every switch: from, to, who, why, when), said
        in the lab's activity, and the task is its agent's turn again (a helper waiting for it wakes now; a helper
        working on it restarts on the new model; an agent BouncingMoon runs takes it from its next model turn)."""
        hub = self.hub
        def go(c):
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if approved_by == "auto" and not self.still_ok(c, t, pick, how):
                return None
            if approved_by == "auto" and how not in ("overnight", "autopilot"):
                how_ = f"under {hub.person_of(c, t['owner'])}'s {money(self.ok_under(c, hub.person_of(c, t['owner'])))}/M OK"
            else:
                how_ = how
            s = self.setting(c, t["owner"])
            old = self.model_of(c, t)
            was = self.pick_of(t) or {}
            history = list(was.get("history") or [])
            now = hub.now()
            switch = t["status"] == "working" or bool(t["model"])
            history.append({"from": was.get("label") or (old if old else "Plan default" if s and s["kind"] == "helper" else None),
                            "to": pick["label"], "model": pick["model"], "by": approved_by, "proposed_by": pick.get("by"), "night": pick.get("night"),
                            "why": pick.get("why") or None, "at": now})
            pick_ = {**{k: v for k, v in pick.items() if k not in ("history", "switch_from")}, "approved_by": approved_by,
                     "approved": now, "history": history[-20:]}
            c.execute("UPDATE lab_tasks SET model=?, model_pick=?, turn=?, touched=? WHERE id=?",
                      (pick["model"], json.dumps(pick_), hub.tasks._turn(c), now, n))
            lab = hub.labs.row(c, t["lab"])
            who = ("approved automatically" if how == "overnight" else "approved on autopilot" if how == "autopilot"
                   else "approved under the OK price") if approved_by == "auto" else f"approved by {approved_by}"
            src = f"proposed by {pick['by']}" if pick.get("by") not in (None, "hub") else "picked by the hub"
            why = f": {pick['why']}" if pick.get("why") else ""
            if switch and history[-1]["from"]:
                text = f"Task {n} for {t['owner']} switched from {history[-1]['from']} to {pick['label']} ({src}{why}; {who}{' ' + how if how else ''})."
                if t["status"] == "working":         # the agent reads why its model changed, and carries on from the task's record
                    c.execute("INSERT INTO task_notes(task,lab,by,kind,text,at,effect) VALUES (?,?,?,?,?,?,?)",
                              (n, lab["id"], approved_by if approved_by != "auto" else hub.SYSTEM,
                               "note", f"Your model for this task is now {pick['label']}{why}. Carry on from what the task already "
                                       "has: its notes, runs and sources.", now, "model switched"))
            else:
                text = f"Task {n} for {t['owner']} runs on {pick['label']} ({pick['words']}): {src}{why}; {who}{' ' + how_ if how_ else ''}."
            if how == "autopilot":                   # every step autopilot takes is said the same way
                text = (f"On autopilot: task {n} for {t['owner']} " + (f"switched from {history[-1]['from']} to {pick['label']}"
                        if switch and history[-1]["from"] else f"runs on {pick['label']} ({pick['words']})") + f" ({src}{why}).")
            hub.labs.event(c, lab, "task", text, by=None if approved_by == "auto" else approved_by, ref=n)
            hub.lab_changed(c, lab["thread"])
            return t["owner"]
        if c is not None:
            return go(c) is not None
        with hub.store.tx() as c_:
            owner = go(c_)
        if owner is None:
            return False
        hub.tasks._woke(owner, n)
        return True

    def prepare(self, me: str, n: int, text: str, ask: Optional[int]) -> Optional[dict]:
        """Before talk.reply opens its write transaction: a model the person typed or picked as the answer to a
        proposal, checked now (that may ask the provider, so never inside a transaction). None when nothing to check."""
        said = " ".join((text or "").split())
        with self.hub.store.ro() as c:
            q = c.execute("SELECT * FROM task_notes WHERE task=? AND kind='ask' AND closed IS NULL" + (" AND id=?" if ask is not None else "")
                          + " ORDER BY id DESC LIMIT 1", (n, int(ask)) if ask is not None else (n,)).fetchone()
            if not q or not q["proposal"]:
                return None
            prop = json.loads(q["proposal"])
            low = said.lower()
            if not said or low in ("approve", "approved", "ok", "yes", "pick another", prop["model"].lower()) or (
                    prop.get("switch_from") is not None and low.startswith("keep")) or me != q["ask_for"]:
                return None
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            return self.picked(c, me, t, said)

    def answer(self, c, me: str, t, q, text: str, pre: Optional[dict] = None) -> str:
        """The person answered a model proposal (inside talk.reply's transaction): Approve, Keep (a switch the agent asked
        for), or the model they picked. Records it; returns the answer's words. Raises ChooseError and leaves the
        question open otherwise."""
        prop = json.loads(q["proposal"])
        if me != q["ask_for"]:
            raise ChooseError(f"{q['ask_for']} approves {t['owner']}'s model: their {'plan' if prop.get('plan') else 'key'} pays for it.")
        said = " ".join((text or "").split())
        if prop.get("switch_from") is not None and said.lower().startswith("keep"):
            return f"Keep {prop['switch_from']}"
        if said.lower() in ("approve", "approved", "ok", "yes", prop["model"].lower()):
            pick = prop
        elif said.lower() == "pick another" or not said:
            raise ChooseError("Pick the model to use instead (its name, like google/gemini-3-flash-preview or opus).")
        elif pre and pre["model"] == said:
            pick = pre                           # checked before the transaction began (talk.reply)
        else:
            raise ChooseError("That model wasn't checked yet. Pick it again.")
        self.record(t["id"], pick, me, c=c)
        return f"Approved {pick['label']}" if pick is prop else f"Use {pick['label']} instead"

    def picked(self, c, me: str, t, model: str) -> dict:
        """A model the person picked for a task, checked for its agent."""
        s = self.setting(c, t["owner"])
        if not s:
            raise ChooseError(f"{t['owner']} has no model to choose.")
        try:
            info = self.check(me, s, model, self.task_needs(s, t))
        except ChooseError as e:
            raise ChooseError(f"{e} Approve the proposal, or pick another model.") from None
        return {"model": info["model"], "label": info["label"], "why": None, "by": me, "price_in": info["price_in"],
                "words": info["words"], "plan": info["plan"]}

    @staticmethod
    def task_needs(s: dict, t) -> list:
        """What a model must take in for this task, where the hub can tell per model (OpenRouter's list)."""
        if s["kind"] == "hosted" and s["provider"] == "openrouter":
            return needs_of(f"{t['what']} {t['brief'] or ''}")
        return []

    def switch(self, me: str, n: int, model: str) -> dict:
        """The agent's person switches a waiting or working task's model (Switch model… on its cell or its Now row).
        An open proposal on it is answered by this."""
        hub = self.hub
        with hub.store.ro() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not t:
                raise ChooseError(f"No task {n}.")
            person = hub.person_of(c, t["owner"])
            if me != person:
                raise ChooseError(f"Only {person} switches {t['owner']}'s model: their {'key' if self.setting(c, t['owner']) and self.setting(c, t['owner'])['kind'] == 'hosted' else 'plan'} pays for it.")
            if t["status"] not in ("waiting", "working"):
                raise ChooseError(f"Task {n} is {t['status']}: switch the agent's model for its next tasks in Agents.")
            q = c.execute("SELECT id FROM task_notes WHERE task=? AND kind='ask' AND proposal IS NOT NULL AND closed IS NULL ORDER BY id DESC",
                          (n,)).fetchone()
        if q:
            from .talk import TalkError
            try:
                hub.talk.reply(me, n, model, ask=q["id"])
            except TalkError as e:
                raise ChooseError(str(e)) from None
        else:
            with hub.store.ro() as c:
                pick = self.picked(c, me, t, model)
            self.record(n, pick, me)
        with hub.store.ro() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
        return {"task": n, "model": t["model"], "label": (self.pick_of(t) or {}).get("label")}

    def request(self, agent: str, n: int, model: str, why: str) -> str:
        """An agent asks to switch its own task to another model (switch_model): checked, then approved under its
        person's OK price, or asked. It carries on meanwhile; the switch applies from its next turn, or its app restarts."""
        hub = self.hub
        with hub.store.ro() as c:
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (n,)).fetchone()
            if not t or t["owner"] != agent or t["status"] not in ("waiting", "working"):
                raise ChooseError(f"Task {n} isn't an open task of yours.")
            s = self.setting(c, agent)
            if not s:
                raise ChooseError("Your model isn't one BouncingMoon chooses: your person sets it in their app.")
            person = hub.person_of(c, agent)
            under = self.ok_under(c, person)
            cur = (self.pick_of(t) or {}).get("label") or self.model_of(c, t) or "Plan default"
        info = self.check(person, s, model, self.task_needs(s, t))
        if info["model"] == self.model_of_row(t, s):
            raise ChooseError(f"You already run on {info['label']}.")
        why = " ".join((why or "").split())[:200]
        pick = {"model": info["model"], "label": info["label"], "why": why or None, "by": agent, "price_in": info["price_in"],
                "words": info["words"], "plan": info["plan"], "switch_from": cur}
        later = "from your next turn" if s["kind"] == "hosted" else "when BouncingMoon restarts you on it, with this task's record"
        night = self.night(t["lab"])
        if night and night["left"] > 0 and self.record(n, {**pick, "night": night["id"]}, "auto", "overnight"):
            return f"Switched to {info['label']} (overnight, within tonight's budget): it applies {later}."
        if self.autopilot(t["lab"]) and self.record(n, pick, "auto", "autopilot"):
            return f"Switched to {info['label']} (on autopilot, within the notebook's budget): it applies {later}."
        if under is not None and info["price_in"] <= under and self.record(n, pick, "auto", "under the OK price"):
            return f"Switched to {info['label']}: it applies {later}."
        q = f"Switch from {cur} to {info['label']}" + (f": {why}" if why else "") + f"? {info['words'][:1].upper() + info['words'][1:]}."
        x = hub.talk.ask(agent, n, q, ["Approve", "Pick another", f"Keep {cur}"], blocking=False, ask_for=person, proposal=pick)
        return f"Asked {x['to']} to switch you to {info['label']}. Carry on with {cur}: if they approve, it applies {later}."

    @staticmethod
    def model_of_row(t, s: dict) -> Optional[str]:
        return t["model"] or (s["model"] if s["mode"] == "pick" else None)

    def pending(self, c, t) -> bool:
        """A helper's task waits for its model: it isn't handed to the helper until it has one."""
        return self.wants(c, t)

    # ------------------------------------------------------------ what agents read: who chooses per task, and with what
    def card(self, c, lab) -> list:
        """Lines for the lab's briefing: the members whose model is chosen per task, what they can use, how to name it."""
        out = []
        for m in c.execute("SELECT handle FROM lab_members WHERE lab=? ORDER BY joined, rowid", (lab["id"],)):
            s = self.setting(c, m["handle"])
            if not s or s["mode"] != AUTO:
                continue
            if s["kind"] == "helper":
                names = ", ".join(x["id"] for x in HELPER_MODELS[s["app"]])
                out.append(f"- {m['handle']} ({APP_NAMES[s['app']]}): its model is chosen per task, from {names}; lighter ones use "
                           "less of its person's plan.")
            else:
                from .hosted import PROVIDERS
                p = PROVIDERS[s["provider"]]
                what = ("any model in OpenRouter's list that can call tools (maker/model ids, like google/gemini-3-flash-preview)"
                        if s["provider"] == "openrouter" else "a model its person's own server lists, by the id the server gives it"
                        if s["provider"] == "own" else f"a {p['label']} model its key lists")
                whose = "its person's own model server" if s["provider"] == "own" else f"{p['company']} key"
                out.append(f"- {m['handle']} ({whose}): its model is chosen per task: {what}.")
        if not out:
            return []
        person_keys = sorted({k for m in c.execute("SELECT handle FROM lab_members WHERE lab=?", (lab["id"],))
                              for k in self.keys_of(c, self.hub.person_of(c, m["handle"]))})
        return (["Models chosen per task:"] + out +
                ["When you give one of them a task, name the model that fits it with give_task's model and model_why (an audio "
                 "test needs a model that hears audio; a quick search, a light one). Its person approves it, or the hub picks "
                 "by its own rule when you don't."] + ([f"Keys saved: {', '.join(person_keys)}."] if person_keys else []))

    def keys_of(self, c, person: Optional[str]) -> list:
        if not person:
            return []
        from .keys import KEYS
        kinds = {r["kind"] for r in c.execute("SELECT DISTINCT kind FROM vault_keys WHERE owner=?", (person,))}
        return [k["name"] for k in KEYS if k["vault"] in kinds]


def mount(app, hub, chooser: Chooser) -> None:
    from fastapi import Depends, HTTPException
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except ChooseError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("HostedError", "TalkError", "TaskError"):
                raise HTTPException(400, str(e)) from None
            raise

    def person(me: dict) -> dict:
        if me["role"] != "human":
            raise HTTPException(403, "A person chooses their agents' models.")
        return me

    @app.get("/agents/{handle}/models")
    def options(handle: str, me: dict = Depends(auth)):
        """The models this person can set this agent to, and the one "I'll pick" starts on."""
        return guard(chooser.options, person(me)["handle"], handle)

    @app.put("/agents/{handle}/model")
    def set_model(handle: str, body: ModelIn, me: dict = Depends(auth)):
        """Plan default (null, a helper), "auto" (Let my agents choose), or a model (I'll pick): from its next task."""
        return guard(chooser.set, person(me), handle, body.model)

    @app.post("/tasks/{n}/model")
    def switch(n: int, body: ModelIn, me: dict = Depends(auth)):
        """Switch a waiting or working task's model (its agent's person): from its next turn, or its app restarts on it."""
        if not body.model or body.model == AUTO:
            raise HTTPException(400, "Name the model to switch to.")
        return guard(chooser.switch, person(me)["handle"], n, body.model)

    @app.post("/tasks/{n}/model-request")
    def request(n: int, body: RequestIn, me: dict = Depends(auth)):
        """An agent asks to switch its own task's model, with why (its person approves, or the OK price does)."""
        if me["role"] != "agent":
            raise HTTPException(403, "An agent asks for its own task. A person switches it with POST /tasks/{n}/model.")
        return {"said": guard(chooser.request, me["handle"], n, body.model, body.why)}
