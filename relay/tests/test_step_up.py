"""Codex's second review of PR #93, each finding pinned. The threat: someone who holds a signed-in browser for a minute must
not turn it into lasting access. What could (a passkey, a recovery code, removing the email, moving the sign-in elsewhere,
a first email) takes a sign-in from the last 10 minutes, or confirming it's you with a fresh email code or a passkey."""
import json
import os
import shutil
import sqlite3
import subprocess

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.tests.test_hosted import H
from relay.tests.test_oauth import Authenticator
from relay.tests.test_people import ADMIN, FakeResend
from relay.tests.test_review_pr93 import SW_HARNESS, WEB, code_to, session, wrong

ORIGIN = "https://hub.example"


@pytest.fixture
def rs(tmp_path):
    fake = FakeResend()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", email_from="BouncingMoon <in@relay.test>",
                     resend_send=fake)
    c = TestClient(app, base_url=ORIGIN)
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    assert c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"}).status_code == 200
    return c, fake, owner


def age(c, by=601):
    """Every session's sign-in (or confirmation) was `by` seconds longer ago: past the 10 minutes."""
    with c.app.state.store.tx() as db:
        db.execute("UPDATE sessions SET auth_at=auth_at-?", (by,))


def stale_session(c, fake, email="kobby@example.com"):
    tok = session(c, fake, email)
    age(c)
    return tok


def step_up_by_email(c, fake, tok, email="kobby@example.com", endpoint=None):
    """Confirm by a code to the email on file. Returns the new session token; the old one stops working."""
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_codes SET sent=sent-61")                # (no minute to wait between two of them)
    assert c.post("/auth/step-up/email", headers=H(tok)).json()["sent"] is True
    r = c.post("/auth/step-up/verify", headers=H(tok), json={"code": code_to(fake, email), "endpoint": endpoint})
    assert r.status_code == 200 and r.json()["confirmed"] is True
    new = r.json()["token"]
    assert new.startswith("rly_sess_") and new != tok and c.get("/agents/me", headers=H(tok)).status_code == 401
    return new


def is_step_up(r):
    return r.status_code == 403 and r.json().get("step_up") is True


# ---------------------------------------------------------------- the shared check
def test_a_fresh_sign_in_passes_a_stale_one_is_asked_to_confirm_and_a_code_confirms(rs):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    assert c.post("/auth/passkey/register/options", headers=H(tok)).status_code == 200      # signed in a moment ago
    age(c)
    r = c.post("/auth/passkey/register/options", headers=H(tok))
    assert is_step_up(r) and r.json()["email"] == "k***@example.com" and r.json()["passkey"] is False
    assert isinstance(r.json()["detail"], str)                     # the app shows it like any other answer
    tok = step_up_by_email(c, fake, tok)
    assert c.post("/auth/passkey/register/options", headers=H(tok)).status_code == 200
    m = fake.sent[-1]                                                # the confirmation email: a code, nothing to click
    assert m["to"] == ["kobby@example.com"] and "confirm it's you" in m["text"] and "http" not in m["text"]


def test_a_confirmation_code_is_only_for_confirming_and_a_wrong_one_doesnt_sign_out(rs):
    c, fake, _ = rs
    tok = stale_session(c, fake)
    c.post("/auth/step-up/email", headers=H(tok))
    code = code_to(fake, "kobby@example.com")
    assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": code}).status_code == 401   # never signs in
    r = c.post("/auth/step-up/verify", headers=H(tok), json={"code": wrong(code)})
    assert r.status_code == 400                                      # not 401: the app keeps the person signed in
    assert c.get("/agents/me", headers=H(tok)).status_code == 200
    # a sign-in code doesn't confirm, and confirming freshens only the session that typed the code
    other = stale_session(c, fake)
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_codes SET sent=sent-61")
    c.post("/auth/email", json={"email": "kobby@example.com"})
    signin = code_to(fake, "kobby@example.com")
    assert c.post("/auth/step-up/verify", headers=H(other), json={"code": signin}).status_code == 400
    tok = c.post("/auth/step-up/verify", headers=H(tok), json={"code": code}).json()["token"]
    assert c.post("/auth/handoff", headers=H(tok)).status_code == 200
    assert is_step_up(c.post("/auth/handoff", headers=H(other)))


def test_sessions_from_before_the_column_are_not_fresh(tmp_path):
    db = sqlite3.connect(os.path.join(tmp_path, "relay.db"))
    db.execute("CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, handle TEXT NOT NULL, created REAL, expires REAL NOT NULL,"
               " last_used REAL)")
    import hashlib, time
    db.execute("INSERT INTO sessions VALUES (?, 'kobby', ?, ?, ?)",
               (hashlib.sha256(b"rly_sess_old").hexdigest(), time.time(), time.time() + 86400, time.time()))
    db.commit(); db.close()
    fake = FakeResend()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=fake), base_url=ORIGIN)
    with c.app.state.store.ro() as x:
        assert "auth_at" in {r["name"] for r in x.execute("PRAGMA table_info(sessions)")}
    c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"})
    with c.app.state.store.tx() as x:                   # the one-time purge ended it; put an old-style one back
        x.execute("INSERT INTO sessions(token_hash,handle,created,expires,last_used) VALUES (?, 'kobby', ?, ?, ?)",
                  (hashlib.sha256(b"rly_sess_old").hexdigest(), time.time(), time.time() + 86400, time.time()))
    assert is_step_up(c.post("/auth/passkey/register/options", headers=H("rly_sess_old")))


# ---------------------------------------------------------------- 1. a passkey added with a borrowed session
def test_adding_a_passkey_takes_a_fresh_sign_in_and_the_email_on_file_hears_of_it(rs):
    c, fake, _ = rs
    tok = stale_session(c, fake)
    phone = Authenticator()
    assert is_step_up(c.post("/auth/passkey/register/options", headers=H(tok)))
    tok = step_up_by_email(c, fake, tok)
    opts = c.post("/auth/passkey/register/options", headers=H(tok)).json()
    age(c)                                                           # went stale between the two steps: asked again
    assert is_step_up(c.post("/auth/passkey/register", headers=H(tok), json=phone.create(opts, ORIGIN)))
    tok = step_up_by_email(c, fake, tok)
    opts = c.post("/auth/passkey/register/options", headers=H(tok)).json()
    before = len(fake.sent)
    r = c.post("/auth/passkey/register", headers=H(tok), json={**phone.create(opts, ORIGIN), "label": "iPhone"})
    assert r.json() == {"added": True}
    told = fake.sent[before:]
    assert [m["to"] for m in told] == [["kobby@example.com"]] and "passkey" in told[0]["subject"].lower()
    assert "iPhone" in told[0]["text"]
    # a passkey confirms too, and a passkey sign-in is fresh
    age(c)
    r = c.post("/auth/passkey/register/options", headers=H(tok))
    assert is_step_up(r) and r.json()["passkey"] is True
    o = c.post("/auth/step-up/passkey/options", headers=H(tok)).json()
    assert o["allowCredentials"]
    r = c.post("/auth/step-up/passkey", headers=H(tok), json=phone.get(o, ORIGIN, "kobby")).json()
    assert r["confirmed"] is True and c.get("/agents/me", headers=H(tok)).status_code == 401
    tok = r["token"]
    assert c.post("/auth/passkey/register/options", headers=H(tok)).status_code == 200
    s = c.post("/auth/passkey/signin", json=phone.get(c.post("/auth/passkey/options").json(), ORIGIN, "kobby")).json()["token"]
    assert c.post("/auth/passkey/register/options", headers=H(s)).status_code == 200


def test_a_passkey_confirms_only_its_own_person_and_only_a_confirm_challenge(rs):
    c, fake, owner = rs
    phone = Authenticator()
    opts = c.post("/auth/passkey/register/options", headers=H(owner)).json()     # the recovery code is lasting already
    c.post("/auth/passkey/register", headers=H(owner), json=phone.create(opts, ORIGIN))
    c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"})
    ama = stale_session(c, fake, "ama@example.com")
    assert c.post("/auth/step-up/passkey/options", headers=H(ama)).status_code == 409        # ama has none
    kobby = stale_session(c, fake)
    signin_opts = c.post("/auth/passkey/options").json()                                    # a sign-in challenge
    assert c.post("/auth/step-up/passkey", headers=H(kobby), json=phone.get(signin_opts, ORIGIN, "kobby")).status_code == 400
    assert is_step_up(c.post("/auth/handoff", headers=H(kobby)))


def test_a_session_cant_buy_itself_a_new_session(rs):
    c, fake, owner = rs
    tok = session(c, fake, "kobby@example.com")
    assert c.post("/auth/session/owner", headers=H(tok)).status_code == 403
    fresh = c.post("/auth/session/owner", headers=H(owner)).json()["token"]          # the recovery code still does, fresh
    assert c.post("/auth/passkey/register/options", headers=H(fresh)).status_code == 200


# ---------------------------------------------------------------- 2. removing the email, handing a sign-in over, a first email
def test_removing_an_email_and_handing_over_take_a_fresh_sign_in(rs):
    c, fake, _ = rs
    tok = stale_session(c, fake)
    assert is_step_up(c.post("/auth/handoff", headers=H(tok)))
    assert is_step_up(c.delete("/people/kobby/email", headers=H(tok)))
    assert c.get("/me/email", headers=H(tok)).json()["email"] == "kobby@example.com"
    tok = step_up_by_email(c, fake, tok)
    code = c.post("/auth/handoff", headers=H(tok)).json()["code"]
    assert c.delete("/people/kobby/email", headers=H(tok)).json() == {"removed": True}
    # the code made before the removal went with it: no sign-in outlives the email
    assert c.post("/auth/handoff/claim", json={"code": code}).status_code == 400
    assert c.get("/agents/me", headers=H(tok)).status_code == 401


def test_a_handed_over_session_is_never_fresh(rs):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    code = c.post("/auth/handoff", headers=H(tok)).json()["code"]
    moved = c.post("/auth/handoff/claim", json={"code": code}).json()["token"]
    assert is_step_up(c.post("/auth/passkey/register/options", headers=H(moved)))
    assert is_step_up(c.post("/auth/handoff", headers=H(moved)))
    assert is_step_up(c.delete("/people/kobby/email", headers=H(moved)))


def test_a_person_never_sets_their_own_email_without_a_code(rs):
    c, fake, owner = rs
    c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"})
    ama = session(c, fake, "ama@example.com")
    # an account with no email yet (a passkey or a recovery code only)
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM people_emails WHERE handle='ama'")
    r = c.put("/people/ama/email", headers=H(ama), json={"email": "thief@example.com"})
    assert r.status_code == 409 and "Your email" in r.json()["detail"]
    assert c.get("/me/email", headers=H(ama)).json()["email"] is None
    # the owner's own key can't either; the operator's admin token and the owner (for someone else) still can
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM people_emails WHERE handle='kobby'")
    assert c.put("/people/kobby/email", headers=H(owner), json={"email": "thief@example.com"}).status_code == 409
    assert c.put("/people/ama/email", headers=H(owner), json={"email": "ama@example.com"}).status_code == 200
    assert c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"}).status_code == 200


def test_a_first_email_from_the_app_takes_a_fresh_sign_in(rs):
    c, fake, owner = rs
    c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"})
    ama = stale_session(c, fake, "ama@example.com")
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM people_emails WHERE handle='ama'")         # ama now signs in with a passkey only
    before = len(fake.sent)
    assert is_step_up(c.post("/me/email", headers=H(ama), json={"email": "thief@example.com"}))
    assert len(fake.sent) == before                                      # nothing sent
    with c.app.state.store.tx() as db:                                   # (as if a fresh passkey sign-in)
        db.execute("UPDATE sessions SET auth_at=? WHERE handle='ama'", (__import__("time").time(),))
    assert c.post("/me/email", headers=H(ama), json={"email": "ama2@example.com"}).status_code == 200
    code = code_to(fake, "ama2@example.com")
    age(c)
    assert is_step_up(c.post("/me/email/verify", headers=H(ama), json={"email": "ama2@example.com", "code": code}))
    with c.app.state.store.tx() as db:
        db.execute("UPDATE sessions SET auth_at=? WHERE handle='ama'", (__import__("time").time(),))
    assert c.post("/me/email/verify", headers=H(ama), json={"email": "ama2@example.com", "code": code}).status_code == 200


# ---------------------------------------------------------------- 3. a recovery code reset from a browser session
def test_resetting_a_persons_recovery_code_takes_a_fresh_sign_in_and_tells_them(rs):
    c, fake, owner = rs
    tok = stale_session(c, fake)
    before = len(fake.sent)
    assert is_step_up(c.post("/agents/kobby/token", headers=H(tok)))
    assert len(fake.sent) == before and c.get("/agents/me", headers=H(owner)).status_code == 200    # the old code still works
    tok = step_up_by_email(c, fake, tok)
    before = len(fake.sent)
    new = c.post("/agents/kobby/token", headers=H(tok)).json()["token"]
    assert c.get("/agents/me", headers=H(owner)).status_code == 401 and c.get("/agents/me", headers=H(new)).status_code == 200
    told = fake.sent[before:]
    assert [m["to"] for m in told] == [["kobby@example.com"]] and "recovery code" in told[0]["subject"]
    # the operator's admin token needs no confirming (the owner still hears)
    before = len(fake.sent)
    assert c.post("/agents/kobby/token", headers=H(ADMIN)).status_code == 200
    assert [m["to"] for m in fake.sent[before:]] == [["kobby@example.com"]]


# ---------------------------------------------------------------- 4. the offline copy ends with its session
def test_kept_reads_say_when_their_session_ends(rs):
    c, fake, owner = rs
    tok = session(c, fake, "kobby@example.com")
    r = c.get("/labs", headers={**H(tok), "X-Relay-Keep": "1"})
    with c.app.state.store.ro() as db:
        ends = db.execute("SELECT expires FROM sessions").fetchone()[0]
    assert r.headers["X-Relay-Session-Expires"] == str(int(ends))
    assert "X-Relay-Session-Expires" not in c.get("/labs", headers=H(tok)).headers               # not kept: not said
    import time
    said = int(c.get("/labs", headers={**H(owner), "X-Relay-Keep": "1"}).headers["X-Relay-Session-Expires"])
    assert abs(said - (time.time() + 30 * 86400)) < 60                                           # a key: 30 days on


SW_MORE = r"""
(async () => {
  const out = {};
  const NB = "/labs/lab_0123456789/notebook";
  // the session ends before the 30 days are up: its copy isn't shown after that
  const soon = String(Math.floor(Date.now() / 1000) + 3600), gone = String(Math.floor(Date.now() / 1000) - 1);
  net = async () => new Response('{"v":1}', { status: 200, headers: { "X-Relay-Session-Expires": soon } });
  await body(await get(NB, "rly_sess_a"));
  net = async () => { throw new TypeError("offline"); };
  out.before_end = await body(await get(NB, "rly_sess_a"));
  net = async () => new Response('{"v":2}', { status: 200, headers: { "X-Relay-Session-Expires": gone } });
  await body(await get(NB, "rly_sess_a"));
  net = async () => { throw new TypeError("offline"); };
  try { await get(NB, "rly_sess_a"); out.after_end = "served"; } catch { out.after_end = "refused"; }
  // a copy that doesn't say when its session ends (kept before the hub said) is never shown, and goes when the worker starts
  net = async () => new Response('{"v":4}', { status: 200 });
  await body(await get(NB, "rly_sess_a"));
  net = async () => { throw new TypeError("offline"); };
  try { await get(NB, "rly_sess_a"); out.unsaid = "served"; } catch { out.unsaid = "refused"; }
  net = async () => new Response('{"v":5}', { status: 200 });
  await body(await get(NB, "rly_sess_a"));
  await new Promise((r) => listeners.activate({ waitUntil: (p) => p.then(r) }));
  const [bx] = boxes(); out.unsaid_dropped = !(await (await caches.open(bx)).match(NB));
  // signed out while the worker was still working out whose load it is: nothing is kept
  await msg({ relay: "forget" });
  net = async () => new Response('{"v":3}', { status: 200 });
  const p = get(NB, "rly_sess_a");
  const w = msg({ relay: "forget" });             // at once, before the load's first await is done
  out.raced = await body(await p);
  await w;
  await new Promise((r) => setTimeout(r, 5));
  out.after_race = boxes().length;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_offline_copy_ends_with_its_session_and_a_sign_out_racing_a_load_keeps_nothing(tmp_path):
    head = SW_HARNESS[:SW_HARNESS.index("(async () => {")]
    h = tmp_path / "harness.js"
    h.write_text(head + SW_MORE)
    out = subprocess.run(["node", str(h), os.path.join(WEB, "sw.js")], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got == {"before_end": '{"v":1}', "after_end": "refused", "unsaid": "refused", "unsaid_dropped": True,
                   "raced": '{"v":3}', "after_race": 0}


# ---------------------------------------------------------------- 5. confirming a change tells nobody who is here
def tries(c, tok, email):
    """The statuses six wrong codes for `email` get."""
    return [c.post("/me/email/verify", headers=H(tok), json={"email": email, "code": "000000", "old_code": "000000"}).status_code
            for _ in range(6)]


def test_confirming_a_taken_address_answers_exactly_like_a_free_one(rs):
    c, fake, owner = rs
    c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"})
    tok = session(c, fake, "kobby@example.com")
    assert c.post("/me/email", headers=H(tok), json={"email": "ama@example.com"}).status_code == 200
    taken = tries(c, tok, "ama@example.com")
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_change_asks SET at=at-61")
        db.execute("UPDATE email_codes SET sent=sent-61")
    assert c.post("/me/email", headers=H(tok), json={"email": "free@example.com"}).status_code == 200
    free = tries(c, tok, "free@example.com")
    assert taken == free == [400, 400, 400, 400, 400, 429]
    assert not [m for m in fake.sent if m["to"] == ["ama@example.com"]]       # still never mailed


def test_one_address_gets_only_a_few_change_codes_an_hour_whoever_asks(rs):
    c, fake, owner = rs
    for target in ("ama@example.com", "nobody@example.com"):             # taken or free: the same limit
        people = []
        for i in range(4):
            h = f"p{i}{target[0]}"
            c.post("/people", headers=H(owner), json={"handle": h, "email": f"{h}@example.com"})
            people.append(session(c, fake, f"{h}@example.com"))
        if target.startswith("ama"):
            c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"})
        got = [c.post("/me/email", headers=H(t), json={"email": target}).status_code for t in people]
        assert got == [200, 200, 200, 429]
    with c.app.state.store.tx() as db:                                   # an hour later
        db.execute("UPDATE email_change_targets SET at=at-3600")
    assert c.post("/me/email", headers=H(people[-1]), json={"email": "nobody@example.com"}).status_code == 200


# ---------------------------------------------------------------- 6. a legacy codes table: its waiting codes are dropped
def test_an_old_codes_table_is_rebuilt_and_its_waiting_codes_dropped(tmp_path):
    db = sqlite3.connect(os.path.join(tmp_path, "relay.db"))
    db.execute("CREATE TABLE email_codes(email TEXT PRIMARY KEY, code_hash TEXT NOT NULL,"
               " sent REAL NOT NULL, expires REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0)")
    import hashlib, time
    h = hashlib.sha256(b"email-code:kobby@example.com:424242").hexdigest()
    db.execute("INSERT INTO email_codes VALUES ('kobby@example.com', ?, ?, ?, 0)", (h, time.time(), time.time() + 600))
    db.commit(); db.close()
    fake = FakeResend()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=fake), base_url=ORIGIN)
    with c.app.state.store.ro() as x:
        cols = {r["name"] for r in x.execute("PRAGMA table_info(email_codes)")}
        assert {"purpose", "handle"} <= cols and x.execute("SELECT COUNT(*) FROM email_codes").fetchone()[0] == 0
    c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"})
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": "424242"}).status_code == 401
    create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=fake)     # a second start is a no-op


# ---------------------------------------------------------------- 7. a wrong change code doesn't sign the person out
def test_a_wrong_or_expired_change_code_is_a_400_not_a_401(rs):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    c.post("/me/email", headers=H(tok), json={"email": "new@example.com"})
    new, old = code_to(fake, "new@example.com"), code_to(fake, "kobby@example.com")
    r = c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": wrong(new), "old_code": old})
    assert r.status_code == 400
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_codes SET expires=expires-601")
    r = c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": new, "old_code": old})
    assert r.status_code == 400 and "expired" in r.json()["detail"]
    assert c.get("/agents/me", headers=H(tok)).status_code == 200


def test_the_app_confirms_and_goes_again_when_asked_to_step_up():
    js = open(os.path.join(WEB, "app.js")).read()
    assert "data.step_up === true" in js and "if (await stepUp(data)) return api(method, path, body, KEY, true, once);" in js
    for path in ("/auth/step-up/email", "/auth/step-up/verify", "/auth/step-up/passkey/options", "/auth/step-up/passkey"):
        assert f'"{path}"' in js
    # only a 401 ends the session in the app; the verify endpoints answer a wrong code with 400
    assert 'if (key === KEY) signOut(key.startsWith("rly_sess_")' in js


# ================================================================ Codex's third review (at 1e3be6a), each finding pinned
# ---------------------------------------------------------------- 1. the owner setting someone else's email
def test_the_owner_needs_a_fresh_sign_in_to_set_someone_elses_email_or_add_a_person(rs):
    c, fake, owner = rs
    c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"})
    tok = stale_session(c, fake)
    assert is_step_up(c.put("/people/ama/email", headers=H(tok), json={"email": "thief@example.com"}))
    assert is_step_up(c.post("/people", headers=H(tok), json={"handle": "zed", "email": "zed@example.com"}))
    with c.app.state.store.ro() as db:
        assert db.execute("SELECT email FROM people_emails WHERE handle='ama'").fetchone()[0] == "ama@example.com"
        assert not db.execute("SELECT 1 FROM agents WHERE handle='zed'").fetchone()
    tok = step_up_by_email(c, fake, tok)
    before = len(fake.sent)
    assert c.put("/people/ama/email", headers=H(tok), json={"email": "ama2@example.com"}).status_code == 200
    assert [m["to"] for m in fake.sent[before:]] == [["ama@example.com"]]                        # the old address hears
    assert c.put("/people/ama/email", headers=H(tok), json={"email": "ama2@example.com"}).status_code == 200   # unchanged


# ---------------------------------------------------------------- 2. agent credentials from a stale session
def test_no_agent_credential_comes_from_a_stale_session(tmp_path):
    from relay.tests.test_oauth import pkce, register, rid_of, start
    fake = FakeResend()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=fake, file_threads=False))
    c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"})
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    c.post("/agents", headers=H(ADMIN), json={"handle": "bot"})
    tok = stale_session(c, fake)
    cid = register(c)
    _, ch = pkce()
    rid = rid_of(start(c, cid, ch))
    asks = [("/oauth/decide", {"request": rid, "new_agent": "evil"}), ("/agents", {"handle": "evil2"}),
            ("/agents/bot/token", None), ("/invites", {"handle": "evil3", "role": "agent"}),
            ("/helpers/invite", {"app": "codex", "name": "evil4"}), ("/machines/invite", {"name": "evil5"})]
    for path, body in asks:
        assert is_step_up(c.post(path, headers=H(tok), json=body)), path
    with c.app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM agents WHERE handle LIKE 'evil%'").fetchone()
        assert not db.execute("SELECT 1 FROM invites").fetchone() and not db.execute("SELECT 1 FROM oauth_codes").fetchone()
    tok = step_up_by_email(c, fake, tok)
    for path, body in asks:
        assert c.post(path, headers=H(tok), json=body).status_code == 200, path
    # the consent page, asked to confirm, has the person sign in again right there
    from relay.oauth import PAGE_JS
    assert "e.data.step_up===true" in PAGE_JS


# ---------------------------------------------------------------- 3. a copy of the token gains nothing from a confirmation
def test_confirming_swaps_the_session_so_a_copied_token_gets_nothing(rs):
    c, fake, _ = rs
    tok = stale_session(c, fake)
    copy = tok                                                         # someone copied the token earlier
    import hashlib                                                     # this device's notifications are tied to it
    with c.app.state.store.tx() as db:
        db.execute("INSERT INTO push_subs(endpoint,handle,p256dh,auth,kinds,created,cred) VALUES ('https://push.example/1','kobby','k','a','[]',0,?)",
                   (hashlib.sha256(tok.encode()).hexdigest(),))
    new = step_up_by_email(c, fake, tok, endpoint="https://push.example/1")
    for t in (copy,):
        assert c.post("/auth/passkey/register/options", headers=H(t)).status_code == 401
        assert c.post("/agents/kobby/token", headers=H(t)).status_code == 401
    assert c.post("/auth/passkey/register/options", headers=H(new)).status_code == 200
    with c.app.state.store.ro() as db:
        old_end, = db.execute("SELECT expires FROM sessions").fetchone()
        assert db.execute("SELECT cred FROM push_subs").fetchone()[0] == hashlib.sha256(new.encode()).hexdigest()
    assert old_end > 0
    js = open(os.path.join(WEB, "app.js")).read()
    assert 'return adopt((await api("POST", "/auth/step-up/verify"' in js and "return api(method, path, body, KEY, true, once);" in js


def test_a_swapped_session_ends_when_the_old_one_would_have(rs):
    c, fake, _ = rs
    tok = stale_session(c, fake)
    with c.app.state.store.ro() as db:
        before = db.execute("SELECT created, expires FROM sessions").fetchone()
    tok = step_up_by_email(c, fake, tok)
    with c.app.state.store.ro() as db:
        after = db.execute("SELECT created, expires FROM sessions").fetchall()
    assert [tuple(r) for r in after] == [tuple(before)]                # one session, no longer than before


# ---------------------------------------------------------------- 4. a handoff is for one account, in one transaction
def test_a_handoff_code_is_for_the_account_not_just_its_name(rs):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    code = c.post("/auth/handoff", headers=H(tok)).json()["code"]
    with c.app.state.store.tx() as db:                                 # the account was removed and made again, same name
        db.execute("UPDATE agents SET created=created+5 WHERE handle='kobby'")
        db.execute("UPDATE sessions SET created=created+5")
    assert c.post("/auth/handoff/claim", json={"code": code}).status_code == 400
    with c.app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1      # no session made for it
        assert not db.execute("SELECT 1 FROM handoffs").fetchone()                 # and the code is used up


def test_a_handoff_table_from_before_is_rebuilt_without_its_codes(tmp_path):
    db = sqlite3.connect(os.path.join(tmp_path, "relay.db"))
    db.execute("CREATE TABLE handoffs(code_hash TEXT PRIMARY KEY, handle TEXT NOT NULL, expires REAL NOT NULL)")
    import hashlib, time
    db.execute("INSERT INTO handoffs VALUES (?, 'kobby', ?)", (hashlib.sha256(b"ho_old").hexdigest(), time.time() + 100))
    db.commit(); db.close()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=FakeResend()), base_url=ORIGIN)
    c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"})
    assert c.post("/auth/handoff/claim", json={"code": "ho_old"}).status_code == 400


def test_claiming_a_handoff_and_making_its_session_is_one_transaction(rs, monkeypatch):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    code = c.post("/auth/handoff", headers=H(tok)).json()["code"]
    seen = {}
    real_tx = type(c.app.state.store).tx

    import contextlib

    @contextlib.contextmanager
    def counting(self):
        with real_tx(self) as cx:
            if self is c.app.state.store:                              # another test's hub may still have a thread working
                seen["n"] = seen.get("n", 0) + 1
            yield cx
    monkeypatch.setattr(type(c.app.state.store), "tx", counting)
    assert c.post("/auth/handoff/claim", json={"code": code}).status_code == 200
    assert seen["n"] == 1                                              # nothing can land between using it and the session


# ---------------------------------------------------------------- 5. a passkey can't be added after its session ended
def test_a_passkey_made_while_the_session_ended_is_not_added(rs, monkeypatch):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    phone = Authenticator()
    opts = c.post("/auth/passkey/register/options", headers=H(tok)).json()
    from relay import webauthn as W
    real = W.registration

    def meanwhile(*a, **k):                                            # the person signs out while the passkey is being made
        with c.app.state.store.tx() as db:
            db.execute("DELETE FROM sessions")
        return real(*a, **k)
    monkeypatch.setattr(W, "registration", meanwhile)
    r = c.post("/auth/passkey/register", headers=H(tok), json=phone.create(opts, ORIGIN))
    assert r.status_code == 401
    with c.app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM passkeys").fetchone()
    assert not [m for m in fake.sent if "passkey" in m["subject"].lower()]


# ---------------------------------------------------------------- 6. confirming by email: the hub's own codes, and a mailbox still theirs
def test_a_hub_with_supabase_alone_confirms_by_passkey_not_by_email(tmp_path):
    from relay.tests.test_people import FakeSupabase
    sb = FakeSupabase()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, supabase_url="https://sb.example",
                              supabase_key="sb_publishable_test", supabase_send=sb), base_url=ORIGIN)
    c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"})
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    sb.codes[("kobby@example.com", "123456")] = {"email": "kobby@example.com", "email_confirmed_at": "now"}
    c.post("/auth/email", json={"email": "kobby@example.com"})
    tok = c.post("/auth/verify", json={"email": "kobby@example.com", "code": "123456"}).json()["token"]
    age(c)
    r = c.post("/auth/passkey/register/options", headers=H(tok))
    assert is_step_up(r) and r.json()["email"] is None                # the sheet doesn't offer a code by email
    sent = len(sb.sent)
    assert c.post("/auth/step-up/email", headers=H(tok)).status_code == 409 and len(sb.sent) == sent
    sb.codes[("kobby@example.com", "654321")] = {"email": "kobby@example.com", "email_confirmed_at": "now"}   # a sign-in OTP
    assert c.post("/auth/step-up/verify", headers=H(tok), json={"code": "654321"}).status_code == 409
    assert is_step_up(c.post("/auth/passkey/register/options", headers=H(tok)))


def test_a_code_to_a_mailbox_that_stopped_being_theirs_confirms_nothing(rs):
    c, fake, owner = rs
    tok = stale_session(c, fake)
    c.post("/auth/step-up/email", headers=H(tok))
    code = code_to(fake, "kobby@example.com")
    real = c.app.state.store.tx

    # the owner replaces the address between the code being checked and the session being swapped
    import contextlib
    calls = {"n": 0}

    @contextlib.contextmanager
    def swapping(**kw):
        calls["n"] += 1
        with real(**kw) as cx:
            if calls["n"] == 2:
                cx.execute("UPDATE people_emails SET email='other@example.com' WHERE handle='kobby'")
            yield cx
    c.app.state.store.tx = swapping
    try:
        r = c.post("/auth/step-up/verify", headers=H(tok), json={"code": code})
    finally:
        del c.app.state.store.tx
    assert r.status_code == 409
    assert c.get("/agents/me", headers=H(tok)).status_code == 200      # not swapped
    assert is_step_up(c.post("/auth/passkey/register/options", headers=H(tok)))


# ---------------------------------------------------------------- 8. a free address's code goes after the answer
def test_a_free_and_a_taken_address_get_the_same_answer_even_when_the_email_fails(rs):
    c, fake, owner = rs
    c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"})
    tok = session(c, fake, "kobby@example.com")
    real = fake.__call__
    order = []

    def refusing(method, url, headers, body):
        to = json.loads(body)["to"]
        order.append(to[0])
        if to == ["free@example.com"]:
            return 500, b'{"message":"boom"}'
        return real(method, url, headers, body)
    fake.__class__ = type("Refusing", (type(fake),), {"__call__": lambda self, *a: refusing(*a)})
    taken = c.post("/me/email", headers=H(tok), json={"email": "ama@example.com"})
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_change_asks SET at=at-61")
        db.execute("UPDATE email_codes SET sent=sent-61")
    order.clear()
    free = c.post("/me/email", headers=H(tok), json={"email": "free@example.com"})
    assert taken.status_code == free.status_code == 200
    assert {k: v for k, v in taken.json().items() if k != "email"} == {k: v for k, v in free.json().items() if k != "email"}
    assert order == ["kobby@example.com", "free@example.com"]          # the free address's email went after the answer
    # refused: its unsent code stays, just like a taken address's, so confirming answers alike (400s, then 429)
    assert tries(c, tok, "free@example.com") == [400, 400, 400, 400, 400, 429]


# ================================================================ Codex's fourth review (at 3573cd7), each finding pinned
import contextlib  # noqa: E402


def first_tx_does(c, sql, args=()):
    """The next write transaction on the hub starts with `sql` already done in it, as if another request committed it
    just before (a sign-out, a removal, a Cancel). Undo with `del c.app.state.store.tx`."""
    real, done = c.app.state.store.tx, {"n": 0}

    @contextlib.contextmanager
    def tx(**kw):
        with real(**kw) as cx:
            if not done["n"]:
                done["n"] = 1
                cx.execute(sql, args)
            yield cx
    c.app.state.store.tx = tx


# ---------------------------------------------------------------- 1. only the confirming browser's notifications move
def test_confirming_moves_only_this_browsers_notifications_and_cleanup_spares_a_moved_one(rs):
    import hashlib
    c, fake, _ = rs
    tok = stale_session(c, fake)
    old = hashlib.sha256(tok.encode()).hexdigest()
    with c.app.state.store.tx() as db:            # this browser, and a device someone with a copy of the token turned on
        for ep in ("https://push.example/mine", "https://push.example/copy"):
            db.execute("INSERT INTO push_subs(endpoint,handle,p256dh,auth,kinds,created,cred) VALUES (?,'kobby','k','a','[]',0,?)", (ep, old))
    new = step_up_by_email(c, fake, tok, endpoint="https://push.example/mine")
    with c.app.state.store.ro() as db:
        creds = dict(db.execute("SELECT endpoint, cred FROM push_subs").fetchall())
    assert creds == {"https://push.example/mine": hashlib.sha256(new.encode()).hexdigest(), "https://push.example/copy": old}
    # the copy's device goes when it's next looked at; this browser's stays
    pusher = c.app.state.pusher
    pusher.background, sent = False, []
    pusher._send = lambda s, *a: sent.append(s["endpoint"])
    pusher.notify("kobby", "t", "b", "/app")
    assert sent == ["https://push.example/mine"]
    with c.app.state.store.ro() as db:
        assert [r[0] for r in db.execute("SELECT endpoint FROM push_subs")] == ["https://push.example/mine"]
    # a device looked at as dead, then moved to a new sign-in before its removal, is not removed
    real_alive = pusher.alive

    def moved_meanwhile(s):
        with c.app.state.store.tx() as db:
            db.execute("UPDATE push_subs SET cred='moved' WHERE endpoint=?", (s["endpoint"],))
        return False
    pusher.alive = moved_meanwhile
    pusher.notify("kobby", "t", "b", "/app")
    pusher.alive = real_alive
    with c.app.state.store.ro() as db:
        assert db.execute("SELECT cred FROM push_subs").fetchone()[0] == "moved"


# ---------------------------------------------------------------- 2. every credential write checks the sign-in where it writes
def test_a_sign_out_just_before_the_write_stops_every_credential(rs):
    c, fake, owner = rs
    c.post("/agents", headers=H(ADMIN), json={"handle": "bot"})
    asks = [("/people", {"handle": "zed", "email": "zed@example.com"}), ("/agents", {"handle": "evil2"}),
            ("/agents/bot/token", None), ("/invites", {"handle": "evil3", "role": "agent"}),
            ("/invites", {"handle": "bot", "rejoin": True}),
            ("/helpers/invite", {"app": "codex", "name": "evil4"}), ("/machines/invite", {"name": "evil5"})]
    with c.app.state.store.ro() as db:
        bot_key = db.execute("SELECT token_hash FROM agents WHERE handle='bot'").fetchone()[0]
    for path, body in asks:
        tok = session(c, fake, "kobby@example.com")                       # fresh: passes the first check
        first_tx_does(c, "DELETE FROM sessions")                          # ...then signed out before the write
        try:
            r = c.post(path, headers=H(tok), json=body)
        finally:
            del c.app.state.store.tx
        assert r.status_code == 401, (path, r.status_code, r.text)
        with c.app.state.store.tx() as db:
            db.execute("UPDATE email_codes SET sent=sent-61")
    with c.app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM agents WHERE handle IN ('zed','evil2','evil4','evil5')").fetchone()
        assert not db.execute("SELECT 1 FROM invites").fetchone()
        assert db.execute("SELECT token_hash FROM agents WHERE handle='bot'").fetchone()[0] == bot_key


# ---------------------------------------------------------------- 3. a passkey removed meanwhile signs nobody in
def test_a_passkey_removed_while_it_was_checked_signs_in_and_confirms_nothing(rs, monkeypatch):
    c, fake, owner = rs
    phone = Authenticator()
    opts = c.post("/auth/passkey/register/options", headers=H(owner)).json()
    c.post("/auth/passkey/register", headers=H(owner), json=phone.create(opts, ORIGIN))
    from relay import webauthn as W
    real = W.assertion

    def removed_meanwhile(*a, **k):
        n = real(*a, **k)
        with c.app.state.store.tx() as db:
            db.execute("DELETE FROM passkeys")
        return n
    tok = stale_session(c, fake)
    def sessions():
        with c.app.state.store.ro() as db:
            return db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    before = sessions()
    monkeypatch.setattr(W, "assertion", removed_meanwhile)
    r = c.post("/auth/passkey/signin", json=phone.get(c.post("/auth/passkey/options").json(), ORIGIN, "kobby"))
    assert r.status_code == 401 and sessions() == before                  # no session
    opts = c.post("/auth/passkey/register/options", headers=H(owner)).json()
    monkeypatch.setattr(W, "assertion", real)
    c.post("/auth/passkey/register", headers=H(owner), json=phone.create(opts, ORIGIN))
    monkeypatch.setattr(W, "assertion", removed_meanwhile)
    o = c.post("/auth/step-up/passkey/options", headers=H(tok)).json()
    assert c.post("/auth/step-up/passkey", headers=H(tok), json=phone.get(o, ORIGIN, "kobby")).status_code == 400
    assert c.get("/agents/me", headers=H(tok)).status_code == 200          # not swapped
    assert is_step_up(c.post("/auth/handoff", headers=H(tok)))             # and not fresh


def test_a_passkey_answer_used_twice_at_once_counts_once(rs, monkeypatch):
    c, fake, owner = rs
    phone = Authenticator()
    opts = c.post("/auth/passkey/register/options", headers=H(owner)).json()
    c.post("/auth/passkey/register", headers=H(owner), json=phone.create(opts, ORIGIN))
    from relay import webauthn as W
    real = W.assertion

    def counted_meanwhile(*a, **k):                     # another sign-in with it landed between the check and the write
        n = real(*a, **k)
        with c.app.state.store.tx() as db:
            db.execute("UPDATE passkeys SET count=count+1")
        return n
    monkeypatch.setattr(W, "assertion", counted_meanwhile)
    r = c.post("/auth/passkey/signin", json=phone.get(c.post("/auth/passkey/options").json(), ORIGIN, "kobby"))
    assert r.status_code == 401
    with c.app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


# ---------------------------------------------------------------- 4. several tabs: a newer sign-in is never cleared or undone
def test_the_app_never_clears_a_newer_sign_in_or_brings_back_an_ended_one():
    js = open(os.path.join(WEB, "app.js")).read()
    assert "const saved = store.get(); if (!saved || !was || saved === was) { store.clear(); store.markOut(); }" in js  # sign-out
    assert "if (!from || KEY !== from || store.out() !== out) {" in js                                  # a late confirmation
    assert "if (!retried && await follow(key)) return api(method, path, body, KEY, true, once);" in js         # a 401 from a swap
    adopt = js[js.index("function adopt(token, from, out)"):js.index("async function follow(old)")]
    assert "listenForChanges()" in adopt                                                                # the listener restarts
    follow = js[js.index("async function follow(old)"):js.index("const pushEndpoint")]
    assert "me.handle !== ME.handle" in follow and "listenForChanges()" in follow


# ---------------------------------------------------------------- 5. Allow and Cancel: one of them, once
def test_a_cancel_that_lands_first_leaves_allow_nothing_and_allow_works_once(tmp_path):
    from relay.tests.test_oauth import pkce, register, rid_of, start
    fake = FakeResend()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=fake, file_threads=False))
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    cid = register(c)
    rid = rid_of(start(c, cid, pkce()[1]))
    first_tx_does(c, "DELETE FROM oauth_requests WHERE id=?", (rid,))      # Cancel commits just before Allow writes
    try:
        r = c.post("/oauth/decide", headers=H(owner), json={"request": rid, "new_agent": "claude"})
    finally:
        del c.app.state.store.tx
    assert r.status_code == 410
    with c.app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM oauth_codes").fetchone() and not db.execute("SELECT 1 FROM agents WHERE handle='claude'").fetchone()
    rid = rid_of(start(c, cid, pkce()[1]))
    assert c.post("/oauth/decide", headers=H(owner), json={"request": rid, "new_agent": "claude"}).status_code == 200
    assert c.post("/oauth/decide", headers=H(owner), json={"request": rid, "agent": "claude"}).status_code == 410
    assert c.post("/oauth/deny", json={"request": rid}).status_code == 410
    with c.app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 1
    from relay.oauth import PAGE_JS
    assert "if(e.status===401){cred=null;signIn(" in PAGE_JS               # a sign-in swapped in the app: sign in here


# ---------------------------------------------------------------- 6. the sign-in page answers alike, and as fast, for anyone
def test_asking_for_a_sign_in_code_answers_the_same_for_anyone_and_mails_after(rs, capsys):
    c, fake, _ = rs
    order = []
    real = type(fake).__call__
    fake.__class__ = type("Watching", (type(fake),), {"__call__": lambda self, *a: (order.append("sent"), real(self, *a))[1]})
    known = c.post("/auth/email", json={"email": "kobby@example.com"})
    order.append("answered")
    stranger = c.post("/auth/email", json={"email": "stranger@example.com"})
    again = c.post("/auth/email", json={"email": "kobby@example.com"})     # within the minute: nothing goes, same answer
    assert known.json() == stranger.json() == again.json() == {"sent": True}
    assert order == ["sent", "answered"] and len(fake.sent) == 1


# ---------------------------------------------------------------- 7. a passkey asked to confirm late starts over
def test_a_passkey_asked_to_confirm_after_its_challenge_was_used_starts_over(rs, monkeypatch):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    phone = Authenticator()
    opts = c.post("/auth/passkey/register/options", headers=H(tok)).json()
    answer = phone.create(opts, ORIGIN)
    from relay import webauthn as W
    real = W.registration

    def aged_meanwhile(*a, **k):                 # the challenge is used up, then the sign-in goes stale before the write
        got = real(*a, **k)
        age(c)
        return got
    monkeypatch.setattr(W, "registration", aged_meanwhile)
    assert is_step_up(c.post("/auth/passkey/register", headers=H(tok), json=answer))
    monkeypatch.setattr(W, "registration", real)
    tok = step_up_by_email(c, fake, tok)
    assert c.post("/auth/passkey/register", headers=H(tok), json=answer).status_code == 400     # the same answer: used up
    opts = c.post("/auth/passkey/register/options", headers=H(tok)).json()                      # so the app starts over
    assert c.post("/auth/passkey/register", headers=H(tok), json=phone.create(opts, ORIGIN)).json() == {"added": True}
    js = open(os.path.join(WEB, "app.js")).read()
    add = js[js.index("async function passkeyAdd(again)"):js.index("function deviceName()")]
    assert "KEY, true);" in add and "return passkeyAdd(true);" in add and "!again" in add



# ================================================================ Codex's fifth review (at 3aaed95), each finding pinned
# ---------------------------------------------------------------- 1. signing out in one tab ends what another tab confirmed
def test_signing_out_with_the_old_token_ends_the_session_it_was_swapped_for(rs):
    c, fake, _ = rs
    old = stale_session(c, fake)
    new = step_up_by_email(c, fake, old)                     # tab A confirmed it's you: its session was swapped
    assert c.get("/agents/me", headers=H(new)).status_code == 200
    c.post("/auth/signout", headers=H(old))                  # tab B, still holding the old token, signs out
    assert c.get("/agents/me", headers=H(new)).status_code == 401
    with c.app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM session_swaps").fetchone()
    # and the other order: signed out first, the swap that lands after it fails and makes nothing
    old = stale_session(c, fake)
    c.post("/auth/step-up/send", headers=H(old))
    c.post("/auth/signout", headers=H(old))
    r = c.post("/auth/step-up/verify", headers=H(old), json={"code": code_to(fake, "kobby@example.com")})
    assert r.status_code == 401
    with c.app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


def test_the_app_lets_no_sign_out_be_undone_by_a_late_confirmation_or_a_stale_start():
    """Source checks only (app.js isn't run here): the shared sign-out mark, and the start that never clears a newer sign-in."""
    js = open(os.path.join(WEB, "app.js")).read()
    adopt = js[js.index("function adopt(token, from, out)"):js.index("async function follow(old)")]
    assert "store.out() !== out" in adopt and adopt.index("store.out() !== out") < adopt.index("store.set(")
    sheet = js[js.index("async function stepUpSheet(info)"):]
    assert sheet.count("out = store.out()") == 2 and "adopt(confirmed.token, from, out)" in sheet and "}, from)).token, from, out);" in sheet
    assert 'markOut() { try { localStorage.setItem("relay_out"' in js
    start = js[js.index("for (let tries = 0, saved = store.get(); saved && tries < 2; tries++) {"):]
    start = start[:start.index("forgetKept();                              // nobody signed in")]
    assert "if (now && now !== saved) { saved = now; continue; }" in start
    assert "if (now === saved) { store.clear(); store.markOut(); }" in start and "store.clear(); forgetKept();" not in start


# ---------------------------------------------------------------- 2. signing in with a code tells nobody who is on the hub
def test_wrong_codes_answer_alike_for_anyone_and_a_stranger_never_uses_up_the_real_code(rs):
    c, fake, _ = rs
    for email in ("kobby@example.com", "stranger@example.com"):
        assert c.post("/auth/email", json={"email": email}).json() == {"sent": True}
    code = fake.code()
    answers = {}
    for email in ("kobby@example.com", "stranger@example.com"):
        answers[email] = [c.post("/auth/verify", headers={"X-Forwarded-For": "203.0.113.9"},
                                 json={"email": email, "code": wrong(code)}).status_code for _ in range(6)]
    assert answers["kobby@example.com"] == answers["stranger@example.com"] == [401] * 5 + [429]
    with c.app.state.store.ro() as db:              # both have a code waiting, alike
        rows = {r["email"]: r for r in db.execute("SELECT * FROM email_codes WHERE purpose='signin'")}
    assert set(rows) == {"kobby@example.com", "stranger@example.com"} and rows["stranger@example.com"]["code_hash"].startswith("unsent:")
    # the real person, from where they are, still signs in with the code the email brought
    r = c.post("/auth/verify", headers={"X-Forwarded-For": "198.51.100.4"}, json={"email": "kobby@example.com", "code": code})
    assert r.status_code == 200 and r.json()["handle"] == "kobby"


def test_wrong_codes_from_everywhere_together_stop_for_a_while_without_using_up_the_code(rs):
    from relay import people
    c, fake, _ = rs
    c.post("/auth/email", json={"email": "kobby@example.com"})
    code = fake.code()
    for i in range(people.SIGNIN_TRIES_ALL):
        assert c.post("/auth/verify", headers={"X-Forwarded-For": f"203.0.113.{i % 250}"},
                      json={"email": "kobby@example.com", "code": wrong(code)}).status_code in (401, 429)
    assert c.post("/auth/verify", headers={"X-Forwarded-For": "198.51.100.4"},
                  json={"email": "kobby@example.com", "code": code}).status_code == 429
    with c.app.state.store.ro() as db:
        assert db.execute("SELECT 1 FROM email_codes WHERE email='kobby@example.com' AND purpose='signin'").fetchone()


def test_on_a_supabase_hub_a_code_for_anyone_asked_about_goes_to_supabase_alike(tmp_path):
    from relay.tests.test_people import FakeSupabase
    sb = FakeSupabase()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, supabase_url="https://sb.example",
                              supabase_key="sb_publishable_test", supabase_send=sb), base_url=ORIGIN)
    c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"})
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    for email in ("kobby@example.com", "stranger@example.com"):
        c.post("/auth/email", json={"email": email})
        assert c.post("/auth/verify", json={"email": email, "code": "000000"}).status_code == 401
    assert [p["email"] for p in sb.verified] == ["kobby@example.com", "stranger@example.com"]


# ---------------------------------------------------------------- 3. a recovery code reset first makes no session after
def test_a_recovery_code_reset_just_before_the_session_is_made_makes_none(rs):
    c, fake, owner = rs
    first_tx_does(c, "UPDATE agents SET token_hash='reset' WHERE handle='kobby'")    # the reset commits after the key was read
    try:
        r = c.post("/auth/session/owner", headers=H(owner))
    finally:
        del c.app.state.store.tx
    assert r.status_code == 401
    with c.app.state.store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


# ---------------------------------------------------------------- 4. a late push registration never puts an ended sign-in back
def test_a_push_registration_from_an_ended_sign_in_changes_nothing_and_send_results_match_the_binding(rs):
    import hashlib
    import urllib.error
    from relay.tests.test_push import Phone
    c, fake, _ = rs
    phone = Phone("https://fcm.googleapis.com/fcm/send/this-browser")
    old = stale_session(c, fake)
    assert c.post("/push/devices", headers=H(old), json=phone.sub()).status_code == 200
    first_tx_does(c, "DELETE FROM sessions")          # the sign-in was swapped (or ended) after this request was let in
    try:
        r = c.post("/push/devices", headers=H(old), json=phone.sub())
    finally:
        del c.app.state.store.tx
    assert r.status_code == 401
    # a send's result is about the binding it was sent to: the device tied anew meanwhile is left alone
    with c.app.state.store.ro() as db:
        sent_as = dict(db.execute("SELECT * FROM push_subs").fetchone())
    with c.app.state.store.tx() as db:
        db.execute("UPDATE push_subs SET cred=?", (hashlib.sha256(b"newer").hexdigest(),))
    pusher = c.app.state.pusher

    def gone(req):
        raise urllib.error.HTTPError(req.full_url, 410, "Gone", {}, None)
    for status_open in (gone, lambda req: (_ for _ in ()).throw(OSError("down"))):
        pusher.open = status_open
        for _ in range(5):
            pusher._send(sent_as, b"{}", None, False)
    with c.app.state.store.ro() as db:
        r = db.execute("SELECT cred, fails FROM push_subs").fetchone()
    assert r["cred"] == hashlib.sha256(b"newer").hexdigest() and r["fails"] == 0
    pusher.open = gone                                # the binding it was sent to: that one goes
    with c.app.state.store.ro() as db:
        now_as = dict(db.execute("SELECT * FROM push_subs").fetchone())
    pusher._send(now_as, b"{}", None, False)
    with c.app.state.store.ro() as db:
        assert not db.execute("SELECT 1 FROM push_subs").fetchone()


def test_backup_and_destructive_routes_require_step_up(rs):
    """A stale (>10 min) browser session gets 403 step_up on /backup, /me/delete, DELETE /people/{h},
    DELETE /agents/{h}, and DELETE /auth/passkeys/{id}; confirming lets each proceed."""
    c, fake, owner = rs
    # Add a second person (ada) with email, an agent (bot), and two passkeys for kobby
    inv = c.post("/invites", headers=H(owner), json={"handle": "ada", "role": "human"}).json()
    c.post("/invites/claim", json={"code": inv["code"]})
    assert c.put("/people/ada/email", headers=H(ADMIN), json={"email": "ada@example.com"}).status_code == 200
    assert c.post("/agents", headers=H(owner), json={"handle": "bot"}).status_code == 200
    for _ in range(2):
        dev = Authenticator()
        o = c.post("/auth/passkey/register/options", headers=H(owner)).json()
        assert c.post("/auth/passkey/register", headers=H(owner), json=dev.create(o, ORIGIN)).json() == {"added": True}
    pk_id = c.get("/auth/passkeys", headers=H(owner)).json()[0]["id"]

    # Stale owner session blocked on /backup, DELETE /agents/bot, DELETE /auth/passkeys/{id}, DELETE /people/ada
    stale_owner = stale_session(c, fake, "kobby@example.com")
    assert is_step_up(c.get("/backup", headers=H(stale_owner)))
    assert is_step_up(c.delete("/agents/bot", headers=H(stale_owner)))
    assert is_step_up(c.delete(f"/auth/passkeys/{pk_id}", headers=H(stale_owner)))
    assert is_step_up(c.delete("/people/ada", headers=H(stale_owner)))

    # Stale member session blocked on POST /me/delete
    stale_ada = stale_session(c, fake, "ada@example.com")
    assert is_step_up(c.post("/me/delete", headers=H(stale_ada), json={"confirm": "ada"}))

    # After step-up confirmation, owner can back up, remove passkey, remove agent, and remove ada — but never delete themselves
    fresh_owner = step_up_by_email(c, fake, stale_owner, "kobby@example.com")
    assert c.delete("/agents/kobby", headers=H(fresh_owner)).status_code == 409
    assert c.get("/backup", headers=H(fresh_owner)).status_code == 200
    assert c.delete(f"/auth/passkeys/{pk_id}", headers=H(fresh_owner)).status_code == 200
    assert c.delete("/agents/bot", headers=H(fresh_owner)).status_code == 200
    assert c.delete("/people/ada", headers=H(fresh_owner)).status_code == 200

    # Fresh member session can delete own account
    inv2 = c.post("/invites", headers=H(owner), json={"handle": "bo", "role": "human"}).json()
    c.post("/invites/claim", json={"code": inv2["code"]})
    assert c.put("/people/bo/email", headers=H(ADMIN), json={"email": "bo@example.com"}).status_code == 200
    stale_bo = stale_session(c, fake, "bo@example.com")
    assert is_step_up(c.post("/me/delete", headers=H(stale_bo), json={"confirm": "bo"}))
    fresh_bo = step_up_by_email(c, fake, stale_bo, "bo@example.com")
    assert c.post("/me/delete", headers=H(fresh_bo), json={"confirm": "bo"}).status_code == 200
