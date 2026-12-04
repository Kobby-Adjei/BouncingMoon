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


def step_up_by_email(c, fake, tok, email="kobby@example.com"):
    assert c.post("/auth/step-up/email", headers=H(tok)).json()["sent"] is True
    r = c.post("/auth/step-up/verify", headers=H(tok), json={"code": code_to(fake, email)})
    assert r.status_code == 200 and r.json() == {"confirmed": True}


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
    step_up_by_email(c, fake, tok)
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
    assert c.post("/auth/step-up/verify", headers=H(tok), json={"code": code}).status_code == 200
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
    step_up_by_email(c, fake, tok)
    opts = c.post("/auth/passkey/register/options", headers=H(tok)).json()
    age(c)                                                           # went stale between the two steps: asked again
    assert is_step_up(c.post("/auth/passkey/register", headers=H(tok), json=phone.create(opts, ORIGIN)))
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_codes SET sent=sent-61")
    step_up_by_email(c, fake, tok)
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
    assert c.post("/auth/step-up/passkey", headers=H(tok), json=phone.get(o, ORIGIN, "kobby")).json() == {"confirmed": True}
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
    step_up_by_email(c, fake, tok)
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
    step_up_by_email(c, fake, tok)
    before = len(fake.sent)
    new = c.post("/agents/kobby/token", headers=H(tok)).json()["token"]
    assert c.get("/agents/me", headers=H(owner)).status_code == 401 and c.get("/agents/me", headers=H(new)).status_code == 200
    told = fake.sent[before:]
    assert [m["to"] for m in told] == [["kobby@example.com"]] and "recovery code" in told[0]["subject"]
    # the operator's admin token needs no confirming (the owner still hears); an agent's key isn't a person's
    before = len(fake.sent)
    assert c.post("/agents/kobby/token", headers=H(ADMIN)).status_code == 200
    assert [m["to"] for m in fake.sent[before:]] == [["kobby@example.com"]]
    c.post("/agents", headers=H(ADMIN), json={"handle": "bot"})
    age(c)
    assert c.post("/agents/bot/token", headers=H(tok)).status_code == 200


# ---------------------------------------------------------------- 4. the offline copy ends with its session
def test_kept_reads_say_when_their_session_ends(rs):
    c, fake, owner = rs
    tok = session(c, fake, "kobby@example.com")
    r = c.get("/labs", headers={**H(tok), "X-Relay-Keep": "1"})
    with c.app.state.store.ro() as db:
        ends = db.execute("SELECT expires FROM sessions").fetchone()[0]
    assert r.headers["X-Relay-Session-Expires"] == str(int(ends))
    assert "X-Relay-Session-Expires" not in c.get("/labs", headers=H(tok)).headers               # not kept: not said
    assert "X-Relay-Session-Expires" not in c.get("/labs", headers={**H(owner), "X-Relay-Keep": "1"}).headers   # a key: no end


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
    assert got == {"before_end": '{"v":1}', "after_end": "refused", "raced": '{"v":3}', "after_race": 0}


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
    assert "data.step_up === true" in js and "if (await stepUp(data)) return api(method, path, body, key);" in js
    for path in ("/auth/step-up/email", "/auth/step-up/verify", "/auth/step-up/passkey/options", "/auth/step-up/passkey"):
        assert f'"{path}"' in js
    # only a 401 ends the session in the app; the verify endpoints answer a wrong code with 400
    assert 'if (r.status === 401 && key && key === KEY) signOut(' in js
