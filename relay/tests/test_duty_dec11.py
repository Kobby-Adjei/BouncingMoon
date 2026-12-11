"""Passing duty when an agent can't call its model (Dec 11): the lead's account ran out of credit and its step stalled
for hours while every wrap-up it was given failed. Now one authority (hosted.health) says who can work; an agent that
can't makes no call at all; its work, step coordination included, goes to an agent that can; and a key out of credit
rests, then exactly one task tries it again."""
import threading
from collections import Counter

import pytest

from relay import hosted as HO
from relay.tests.test_hosted import H, SCRIPT, SEEN, FakeChat, until, lab  # noqa: F401  (fixture)

CALLS: Counter = Counter()
BROKE: set = set()


class Credit(Exception):
    pass


Credit.__name__ = "APIStatusError"


class Limited(Exception):
    def __init__(self, msg, after):
        super().__init__(msg)
        self.response = type("R", (), {"headers": {"retry-after": str(after)}})()


Limited.__name__ = "RateLimitError"


@pytest.fixture
def two_keys(lab):
    """kobby has two Claude keys: glm (the lead) runs on the first, kimi on the second."""
    c, app, kobby = lab
    CALLS.clear(); BROKE.clear()
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "claude", "key": "sk-ant-first-key-0001"}).json()["saved"]
    second = c.post("/me/keys/claude/add", headers=H(kobby), json={"key": "sk-ant-second-key-0002"}).json()["added"]
    first = next(k["key"] for k in app.state.hosted.hub.vault.pool("kobby", "ai-claude") if k["key"] != second)
    for name, key in (("glm", first), ("kimi", second)):
        assert c.post("/hosted/agents", headers=H(kobby), json={"provider": "claude", "name": name, "key": key}).status_code == 200
    SCRIPT["glm"], SCRIPT["kimi"] = [], []
    original = FakeChat.step

    def step(self, on_text, stopping):
        CALLS[self.key] += 1
        if self.key in BROKE:
            raise Credit("Error code: 402 - {'error': {'message': 'Insufficient credits. Add more at the console.', 'code': 402}}")
        if isinstance(BROKE, set) and ("rate", self.key) in BROKE:
            raise Limited("Error code: 429 - rate limit reached, try again in 1s", 1)
        return HO.Turn("", [("f", "finish_task", {"result": f"Done by {self.me}."})], "tools", 100, 50)
    FakeChat.step = step
    yield c, app, kobby, "sk-ant-first-key-0001"
    FakeChat.step = original


def make_lab(c, kobby, autopilot):
    labx = c.post("/labs", headers=H(kobby), json={"name": "Breaks", "question": "Where do models break?", "method": "ready_standard",
                                                   "members": [{"handle": "glm", "role": "lead"}, {"handle": "kimi", "role": "researcher"}]}).json()
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"autopilot": autopilot})
    return labx


def tasks(app, labx):
    with app.state.store.ro() as cx:
        return [dict(r) for r in cx.execute("SELECT * FROM lab_tasks WHERE lab=? ORDER BY id", (labx["id"],))]


def give(c, kobby, labx, to, what):
    return c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": to, "what": what}).json()["task"]["id"]


def quiet(app, labx):
    """Nothing BouncingMoon runs is still being worked on."""
    return all(t["status"] not in ("working",) for t in tasks(app, labx)) and not app.state.hosted.running


def key_row(app, secret_tail="0001"):
    with app.state.store.ro() as cx:
        return dict(cx.execute("SELECT * FROM vault_keys WHERE owner='kobby' AND hint=?", (secret_tail,)).fetchone())


# ---------------------------------------------------------------- the bar: the night of Dec 11, replayed
def test_an_out_of_credit_lead_makes_one_call_and_its_work_and_its_step_go_on(two_keys):
    c, app, kobby, A = two_keys
    BROKE.add(A)
    labx = make_lab(c, kobby, autopilot=True)
    n = give(c, kobby, labx, "glm", "Find papers on where multimodal models break.")
    moved = until(lambda: next((t for t in tasks(app, labx) if t["what"].startswith("Find papers") and t["owner"] == "kimi"
                                and t["status"] == "done"), None), 10)
    assert CALLS[A] >= 1
    spent = CALLS[A]
    k = key_row(app)
    assert k["fault"] == "credit" and k["rest_until"] > app.state.hosted.hub.now() + 1000
    with app.state.store.ro() as cx:                   # the key, not one call, is out: the agent shows it, and its rest
        p = app.state.hosted.public(cx, cx.execute("SELECT * FROM agents WHERE handle='glm'").fetchone())
        assert (p["state"], p["fault"], p["health"]) == ("key_problem", "credit", "down")
        assert app.state.hosted.coordinator(cx, app.state.labs.row(cx, labx["id"])) == "kimi"     # kimi stands in
        assert app.state.hosted.health(cx, "kimi")["state"] == "ready"      # another key of the same company still works

    # a second task, and the step's own coordinating task: zero calls on the resting key, both go to kimi
    m = give(c, kobby, labx, "glm", "Look again.")
    with app.state.store.tx() as cx:
        lab_ = app.state.labs.row(cx, labx["id"])
        cx.execute("UPDATE lab_tasks SET status='dropped' WHERE lab=? AND purpose IN ('kickoff','wrapup')", (labx["id"],))
        w = app.state.hosted._coordinate(cx, lab_, "glm", "wrapup", "Wrap up step 1", "Pull it together.")
        assert app.state.hosted._coordinate(cx, lab_, "kimi", "wrapup", "Wrap up step 1", "Again.") is None   # one per step
    app.state.hosted.enqueue(w)
    until(lambda: next((t for t in tasks(app, labx) if t["what"] == "Look again." and t["owner"] == "kimi" and t["status"] == "done"), None), 10)
    wr = until(lambda: next((t for t in tasks(app, labx) if t["purpose"] == "wrapup" and t["owner"] == "kimi"), None), 10)
    assert wr["purpose"] == "wrapup"                    # it is still the step's wrap-up, whoever holds it
    until(lambda: quiet(app, labx), 10)
    assert CALLS[A] == spent                            # not one more call on the key out of credit
    assert next(t for t in tasks(app, labx) if t["id"] == m)["status"] == "dropped"

    # the rest ends, the account was topped up: exactly one task tries, it works, and the key is back
    BROKE.discard(A)
    with app.state.store.tx() as cx:
        cx.execute("UPDATE vault_keys SET rest_until=? WHERE hint='0001'", (app.state.hosted.hub.now() - 1,))
    a, b = give(c, kobby, labx, "glm", "First after top-up."), give(c, kobby, labx, "glm", "Second after top-up.")
    until(lambda: all(t["status"] == "done" and t["owner"] == "glm" for t in tasks(app, labx) if t["id"] in (a, b)), 15)
    k = key_row(app)
    assert (k["problem"], k["fault"], k["rest_until"]) == (None, None, None)


def test_a_try_after_the_rest_that_fails_again_doubles_the_rest_and_moves_on(two_keys):
    c, app, kobby, A = two_keys
    BROKE.add(A)
    labx = make_lab(c, kobby, autopilot=True)
    give(c, kobby, labx, "glm", "One.")
    until(lambda: key_row(app)["fault"] == "credit", 10)
    until(lambda: quiet(app, labx), 10)
    first = key_row(app)["rest_span"]
    with app.state.store.tx() as cx:
        cx.execute("UPDATE vault_keys SET rest_until=? WHERE hint='0001'", (app.state.hosted.hub.now() - 1,))
    before = CALLS[A]
    give(c, kobby, labx, "glm", "Two.")
    until(lambda: next((t for t in tasks(app, labx) if t["what"] == "Two." and t["owner"] == "kimi"), None), 10)
    assert CALLS[A] == before + 1                       # the one try
    from relay.vault import REST_CAP
    assert key_row(app)["rest_span"] == min(REST_CAP, first * 2)


def test_with_autopilot_off_it_stops_once_names_who_can_take_it_and_never_calls_again(two_keys):
    c, app, kobby, A = two_keys
    BROKE.add(A)
    labx = make_lab(c, kobby, autopilot=False)
    n = give(c, kobby, labx, "glm", "Find papers.")
    t = until(lambda: next((x for x in tasks(app, labx) if x["id"] == n and x["status"] == "stuck"), None), 10)
    assert "out of credit" in t["result"]
    spent = CALLS[A]
    m = give(c, kobby, labx, "glm", "And this.")
    until(lambda: next((x for x in tasks(app, labx) if x["id"] == m and x["status"] == "stuck"), None), 10)
    assert CALLS[A] == spent                            # the gate: no call on a key known to be out
    with app.state.store.ro() as cx:
        effects = [r["effect"] for r in cx.execute("SELECT effect FROM task_notes WHERE task=?", (m,))]
    assert "handto:kimi" in effects                     # one tap gives it to kimi
    assert not any(x["owner"] == "kimi" for x in tasks(app, labx) if x["what"] in ("Find papers.", "And this."))


def test_a_rate_limit_waits_on_the_same_agent_for_as_long_as_the_provider_asked(two_keys):
    c, app, kobby, A = two_keys
    BROKE.add(("rate", A))
    labx = make_lab(c, kobby, autopilot=True)
    n = give(c, kobby, labx, "glm", "Slow down.")
    until(lambda: app.state.hosted.hub.store and _rest(app, "glm"), 10)
    r = _rest(app, "glm")
    assert r["fault"] == "rate" and 4 <= r["until"] - app.state.hosted.hub.now() <= 6     # Retry-After 1s, floored at 5s
    with app.state.store.ro() as cx:
        assert app.state.hosted.health(cx, "glm")["state"] == "resting" and app.state.hosted.works_alone(cx, "glm")
    assert not any(t["owner"] == "kimi" for t in tasks(app, labx) if t["what"] == "Slow down.")   # it isn't handed on
    BROKE.discard(("rate", A))
    until(lambda: next((t for t in tasks(app, labx) if t["id"] == n and t["status"] == "done"), None), 12)
    assert _rest(app, "glm") is None                    # its first call that worked ends the rest


def test_a_rate_limit_that_lasts_its_longest_rest_hands_the_work_on(two_keys):
    c, app, kobby, A = two_keys
    labx = make_lab(c, kobby, autopilot=True)
    with app.state.store.tx() as cx:                    # it has been limited for a while: its rest already doubled to the cap
        cx.execute("INSERT INTO agent_rest(handle,fault,why,until,span,marked) VALUES ('glm','rate','429',?,?,?)",
                   (app.state.hosted.hub.now() + 1700, HO.AGENT_REST["rate"][1], app.state.hosted.hub.now()))
    give(c, kobby, labx, "glm", "Still limited.")
    until(lambda: next((t for t in tasks(app, labx) if t["what"] == "Still limited." and t["owner"] == "kimi" and t["status"] == "done"), None), 10)
    assert CALLS[A] == 0


def _rest(app, h):
    with app.state.store.ro() as cx:
        r = cx.execute("SELECT * FROM agent_rest WHERE handle=?", (h,)).fetchone()
    return dict(r) if r else None


def test_only_one_task_ever_tries_a_key_whose_rest_is_over(two_keys):
    c, app, kobby, A = two_keys
    vault, now = app.state.hosted.hub.vault, app.state.hosted.hub.now
    kid = key_row(app)["id"]
    vault.rest("kobby", kid, "credit", "out of credit")
    for _ in range(50):
        with app.state.store.tx() as cx:
            cx.execute("UPDATE vault_keys SET rest_until=?, probing=NULL WHERE id=?", (now() - 1, kid))   # a new rest ended
        wins, go = [], threading.Barrier(3)

        def race():
            go.wait()
            wins.append(vault.probe(kid, HO.PROBE_HOLD))
        ts = [threading.Thread(target=race) for _ in range(3)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert sum(wins) == 1


def test_a_keys_test_leaves_a_credit_mark_and_lets_the_next_task_try(two_keys):
    """Listing models works with no credit left: a passing Keys test doesn't clear what the runtime found, it ends the
    rest so the next task tries (and clears it, if the account was topped up)."""
    c, app, kobby, A = two_keys
    vault = app.state.hosted.hub.vault
    k = key_row(app)
    vault.rest("kobby", k["id"], "credit", "out of credit")
    vault.mark("kobby", "ai-claude", None, k["id"])
    k2 = key_row(app)
    assert k2["fault"] == "credit" and k2["rest_until"] <= app.state.hosted.hub.now()
    with app.state.store.ro() as cx:
        assert app.state.hosted.health(cx, "glm")["probe"] == "key"
    vault.rest("kobby", k["id"], "auth", "refused")
    vault.mark("kobby", "ai-claude", None, k["id"])
    assert key_row(app)["problem"] is None              # a refused key that now passes is simply fine


# ---------------------------------------------------------------- the classifier, against what providers really say
REAL = [
    ("RateLimitError", "Error code: 429 - {'error': {'message': 'You exceeded your current quota, please check your plan and billing "
                       "details.', 'type': 'insufficient_quota', 'code': 'insufficient_quota'}}", "credit"),                   # OpenAI
    ("RateLimitError", "Error code: 429 - {'error': {'message': 'Rate limit reached for gpt-4o in organization org-x on tokens per min "
                       "(TPM): Limit 30000, Used 29000, Requested 2000. Please try again in 2s. You can increase your rate limit by "
                       "adding a payment method to your account at https://platform.openai.com/account/billing.'}}", "rate"),
    ("BadRequestError", "Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': 'Your credit "
                        "balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or purchase credits.'}}", "credit"),
    ("RateLimitError", "Error code: 429 - {'type': 'error', 'error': {'type': 'rate_limit_error', 'message': 'This request would "
                       "exceed the rate limit for your organization of 50,000 input tokens per minute.'}}", "rate"),        # Anthropic
    ("InternalServerError", "Error code: 529 - {'type': 'error', 'error': {'type': 'overloaded_error', 'message': 'Overloaded'}}", "outage"),
    ("AuthenticationError", "Error code: 401 - {'type': 'error', 'error': {'type': 'authentication_error', 'message': 'invalid x-api-key'}}", "auth"),
    ("PermissionDeniedError", "Error code: 403 - {'error': 'Your team has either used all available credits or reached its monthly "
                              "spending limit. To continue making API requests, please purchase more credits.'}", "credit"),          # xAI
    ("APIStatusError", "Error code: 402 - {'error': {'message': 'Insufficient credits. Add more using "
                       "https://openrouter.ai/settings/credits', 'code': 402}}", "credit"),                                     # OpenRouter
    ("RateLimitError", "Error code: 429 - {'error': {'message': 'Provider returned error', 'code': 429, 'metadata': {'raw': "
                       "'google/gemini is temporarily rate-limited upstream. Please retry shortly.'}}}", "rate"),
    ("RateLimitError", "Error code: 429 - [{'error': {'code': 429, 'message': 'Resource has been exhausted (e.g. check quota).', "
                       "'status': 'RESOURCE_EXHAUSTED'}}]", "rate"),                                                            # Gemini
    ("APIStatusError", "Error code: 402 - {'error': {'message': 'Insufficient Balance', 'type': 'unknown_error'}}", "credit"),  # DeepSeek
    ("RateLimitError", "Error code: 429 - {'error': {'message': 'Your account org-x is suspended, please check your plan and billing "
                       "details', 'type': 'exceeded_current_quota_error'}}", "credit"),                                          # Moonshot
    ("RateLimitError", "Error code: 429 - {'error': {'message': 'Your account org-x request reached organization max RPM: 3, please "
                       "try again after 1 seconds', 'type': 'rate_limit_reached_error'}}", "rate"),
    ("RateLimitError", "Error code: 429 - {'error': {'code': '1113', 'message': '余额不足或无可用资源包,请充值。'}}", "credit"),       # Zhipu GLM
    ("RateLimitError", "Error code: 429 - {'error': {'code': '1302', 'message': '您当前使用该API的并发数过高,请降低并发,或联系客服增加限额。'}}", "rate"),
    ("APIConnectionError", "Connection error.", "outage"),
    ("APITimeoutError", "Request timed out.", "outage"),
    ("InternalServerError", "Error code: 503 - {'error': {'message': 'Service Unavailable'}}", "outage"),
    ("NotFoundError", "Error code: 404 - {'error': {'message': 'The model `gpt-9` does not exist or you do not have access to it.'}}", None),
    ("BadRequestError", "Error code: 400 - {'error': {'message': \"This model's maximum context length is 128000 tokens.\"}}", None),
    ("AuthenticationError", "Error code: 401 - {'error': {'message': 'Incorrect API key provided: sk-...abcd.'}}", "auth"),
    ("RateLimitError", "Error code: 429 - Too Many Requests", "rate"),
]


def old_classify(name, msg):
    """What hosted.run decided before (one bucket for credit and rate limits, read as out of credit)."""
    import re
    low = msg.lower()
    if name in ("AuthenticationError", "PermissionDeniedError") or "401" in low or "api key" in low or "api_key" in low:
        return "auth"
    if name == "RateLimitError" or "429" in low or "credit" in low or "billing" in low or "quota" in low:
        return "credit"
    if name in ("InternalServerError", "APIConnectionError", "APITimeoutError") or "overloaded" in low \
            or re.search(r"\b(500|502|503|504|529)\b", low):
        return "outage"
    return None


def test_provider_errors_are_read_right():
    wrong = [(n, m[:60], want, HO.classify(n, m)) for n, m, want in REAL if HO.classify(n, m) != want]
    assert not wrong
    old = sum(old_classify(n, m) == want for n, m, want in REAL)
    assert old == 13 and len(REAL) == 22                # the number for the PR: 13 of 22 read right before, 22 now
