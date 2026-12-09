"""Email sign-in for people (Supabase magic links, relayed by the hub)."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app

ADMIN = "admin-test-token"


class FakeSupabase:
    """Stands in for Supabase Auth: records sent links, and knows which tokens are good."""
    def __init__(self):
        self.sent, self.tokens, self.codes, self.verified = [], {}, {}, []
        self.refuse = None          # (status, body) to answer /otp with instead of 200
    def __call__(self, method, url, headers, body):
        assert headers["apikey"] == "sb_publishable_test"
        if url.startswith("https://sb.example/auth/v1/otp"):
            if self.refuse:
                return self.refuse
            self.sent.append({"url": url, "body": json.loads(body)})
            return 200, b"{}"
        if url == "https://sb.example/auth/v1/verify":
            b = json.loads(body)
            self.verified.append(b)
            assert b["type"] == "email"
            key = b.get("token_hash") or (b.get("email"), b.get("token"))
            u = self.codes.pop(key, None)          # one use, like the real thing
            if not u:
                return 403, b'{"code":403,"error_code":"otp_expired","msg":"Token has expired or is invalid"}'
            return 200, json.dumps({"access_token": "jwt-x", "user": u}).encode()
        if url == "https://sb.example/auth/v1/user":
            tok = headers["Authorization"].removeprefix("Bearer ")
            u = self.tokens.get(tok)
            return (200, json.dumps(u).encode()) if u else (401, b'{"msg":"bad jwt"}')
        raise AssertionError(url)


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def setup(tmp_path):
    sb = FakeSupabase()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, supabase_url="https://sb.example",
                     supabase_key="sb_publishable_test", supabase_send=sb)
    c = TestClient(app, base_url="https://hub.example")
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    return c, sb, owner


def test_config_says_whether_email_sign_in_is_on(setup, tmp_path):
    c, _, _ = setup
    assert c.get("/auth/config").json() == {"email": True, "mail": False, "claimed": True, "home": None, "open": False}
    off = TestClient(create_app(data_dir=str(tmp_path / "x"), admin_token=ADMIN))
    # no owner yet: the sign-in page may ask for the admin key; once claimed it says invite-only
    assert off.get("/auth/config").json() == {"email": False, "mail": False, "claimed": False, "home": None, "open": False}
    assert off.post("/auth/email", json={"email": "a@b.co"}).status_code == 404


def test_links_go_only_to_emails_on_the_hub_and_the_answer_never_tells(setup):
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "Kobby@Example.com"})
    assert c.post("/auth/email", json={"email": "stranger@example.com"}).json() == {"sent": True}
    assert sb.sent == []                                   # nothing sent to strangers...
    assert c.post("/auth/email", json={"email": "kobby@example.com"}).json() == {"sent": True}
    assert len(sb.sent) == 1                               # ...same answer, but only now a link
    assert sb.sent[0]["body"]["email"] == "kobby@example.com"
    assert "redirect_to=https%3A%2F%2Fhub.example%2Fapp" in sb.sent[0]["url"]
    assert c.post("/auth/email", json={"email": "not-an-email"}).status_code == 400


def test_a_good_link_becomes_a_session_that_works_and_can_end(setup):
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    sb.tokens["jwt-good"] = {"email": "kobby@example.com", "email_confirmed_at": "2026-11-18T00:00:00Z"}
    sb.tokens["jwt-unconfirmed"] = {"email": "kobby@example.com"}
    sb.tokens["jwt-stranger"] = {"email": "x@example.com", "email_confirmed_at": "2026-11-18T00:00:00Z"}
    assert c.post("/auth/session", json={"access_token": "jwt-bad"}).status_code == 401
    assert c.post("/auth/session", json={"access_token": "jwt-unconfirmed"}).status_code == 401
    r = c.post("/auth/session", json={"access_token": "jwt-stranger"})
    assert r.status_code == 403 and "isn't on this hub" in r.json()["detail"]
    s = c.post("/auth/session", json={"access_token": "jwt-good"}).json()
    assert s["handle"] == "kobby" and s["owner"] is True and s["token"].startswith("rly_sess_")
    me = c.get("/agents/me", headers=H(s["token"])).json()
    assert me["handle"] == "kobby" and me["owner"] is True
    # the session can run the hub like the owner's key
    assert c.post("/people", headers=H(s["token"]), json={"handle": "ama", "email": "ama@example.com"}).status_code == 200
    c.post("/auth/signout", headers=H(s["token"]))
    assert c.get("/agents/me", headers=H(s["token"])).status_code == 401


def test_people_and_emails_are_owner_business(setup):
    c, sb, owner = setup
    agent = c.post("/agents", headers=H(owner), json={"handle": "codex"}).json()["token"]
    assert c.post("/people", headers=H(agent), json={"handle": "ama", "email": "ama@example.com"}).status_code == 403
    assert c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"}).json() == \
        {"handle": "ama", "email": "ama@example.com"}
    assert c.post("/people", headers=H(owner), json={"handle": "ama2", "email": "AMA@example.com"}).status_code == 409
    assert c.put("/people/codex/email", headers=H(owner), json={"email": "c@example.com"}).status_code == 409
    # emails are visible to the owner only
    seen_by_owner = {a["handle"]: a["email"] for a in c.get("/agents", headers=H(owner)).json()}
    seen_by_agent = {a["handle"]: a["email"] for a in c.get("/agents", headers=H(agent)).json()}
    assert seen_by_owner["ama"] == "ama@example.com" and seen_by_agent["ama"] is None
    # removing the person removes their email, so the link can't be sent any more
    c.delete("/agents/ama", headers=H(owner))
    c.post("/auth/email", json={"email": "ama@example.com"})
    assert sb.sent == []


CONFIRMED = "2026-11-18T00:00:00Z"


@pytest.mark.parametrize("refusal, status, words", [
    ((429, b'{"code":429,"error_code":"over_email_send_rate_limit","msg":"email rate limit exceeded"}'), 429, "Too many emails"),
    ((429, b'{"code":429,"error_code":"over_request_rate_limit","msg":"For security purposes, you can only request this after 41 seconds."}'), 429, "Too many emails"),
    ((429, b'{"code":429,"msg":"email rate limit exceeded"}'), 429, "Too many emails"),
    ((400, b'{"code":400,"error_code":"email_address_not_authorized","msg":"Email address \\"kobby@example.com\\" not authorized"}'), 503, "isn't set up for outside addresses"),
    ((500, b'{"code":500,"error_code":"unexpected_failure","msg":"Error sending magic link email to kobby@example.com"}'), 502, "couldn't be sent"),
    ((0, b'{"error_code":"unreachable","msg":"timed out"}'), 502, "couldn't be sent"),
])
def test_when_supabase_wont_send_the_hub_logs_why_and_says_so(setup, capsys, refusal, status, words):
    """The page gets the same answer as for an address that isn't here (the email goes after the answer); why it didn't
    go is in the hub's log, for whoever runs it."""
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    sb.refuse = refusal
    r = c.post("/auth/email", json={"email": "kobby@example.com"})
    assert r.status_code == 200 and r.json() == {"sent": True}
    out = capsys.readouterr().out
    assert "k***@example.com" in out and f"status={refusal[0]}" in out
    assert "kobby@example.com" not in out                  # never the whole address, even when Supabase echoes it
    # strangers still get the same quiet answer, and Supabase isn't asked
    assert c.post("/auth/email", json={"email": "stranger@example.com"}).json() == {"sent": True}
    assert "stranger" not in capsys.readouterr().out


def test_a_code_from_the_email_signs_in_and_works_once(setup):
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    c.post("/auth/email", json={"email": "kobby@example.com"})          # Supabase sends the code
    sb.codes[("kobby@example.com", "123456")] = {"email": "kobby@example.com", "email_confirmed_at": CONFIRMED}
    assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": "12"}).status_code == 400
    r = c.post("/auth/verify", json={"email": "Kobby@Example.com", "code": " 123 456 "}).json()
    assert r["handle"] == "kobby" and r["owner"] is True and r["token"].startswith("rly_sess_")
    assert c.get("/agents/me", headers=H(r["token"])).json()["handle"] == "kobby"
    again = c.post("/auth/verify", json={"email": "kobby@example.com", "code": "123456"})
    assert again.status_code == 401 and "didn't work" in again.json()["detail"]


def test_codes_for_emails_not_on_the_hub_look_wrong_and_never_reach_supabase(setup):
    c, sb, _ = setup
    r = c.post("/auth/verify", json={"email": "stranger@example.com", "code": "123456"})
    assert r.status_code == 401 and "didn't work" in r.json()["detail"]
    assert sb.verified == []


def test_guessing_codes_is_cut_off(setup):
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    c.post("/auth/email", json={"email": "kobby@example.com"})
    for _ in range(5):
        assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": "000000"}).status_code == 401
    sb.codes[("kobby@example.com", "123456")] = {"email": "kobby@example.com", "email_confirmed_at": CONFIRMED}
    r = c.post("/auth/verify", json={"email": "kobby@example.com", "code": "123456"})
    assert r.status_code == 429 and len(sb.verified) == 5


def test_a_token_hash_link_signs_in_only_for_people_on_the_hub(setup):
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    sb.codes["hash-good"] = {"email": "kobby@example.com", "email_confirmed_at": CONFIRMED}
    sb.codes["hash-stranger"] = {"email": "x@example.com", "email_confirmed_at": CONFIRMED}
    assert c.post("/auth/verify", json={"token_hash": "hash-good"}).json()["handle"] == "kobby"
    used = c.post("/auth/verify", json={"token_hash": "hash-good"})
    assert used.status_code == 401 and "already used" in used.json()["detail"]
    assert c.post("/auth/verify", json={"token_hash": "hash-stranger"}).status_code == 403


def test_email_sessions_from_before_the_scanner_fix_are_ended_once(tmp_path):
    from relay.hub import create_app as mk
    sb = FakeSupabase()
    kw = dict(data_dir=str(tmp_path), admin_token=ADMIN, supabase_url="https://sb.example",
              supabase_key="sb_publishable_test", supabase_send=sb)
    c = TestClient(mk(**kw), base_url="https://hub.example")
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    store = c.app.state.store
    with store.tx() as db:                      # a session left over from before the fix
        db.execute("DELETE FROM hub_flags")
        db.execute("INSERT INTO sessions(token_hash,handle,created,expires,last_used) VALUES ('h','kobby',1,9e12,1)")
    c2 = TestClient(mk(**kw), base_url="https://hub.example")      # the next start ends it, once
    with store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        db_flag = db.execute("SELECT COUNT(*) FROM hub_flags").fetchone()[0]
    assert db_flag == 1
    with store.tx() as db:                      # sessions made after the fix survive later restarts
        db.execute("INSERT INTO sessions(token_hash,handle,created,expires,last_used) VALUES ('h2','kobby',2,9e12,2)")
    mk(**kw)
    with store.ro() as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
    assert c2.get("/agents/me", headers=H(owner)).json()["handle"] == "kobby"   # keys untouched


# ---------------------------------------------------------------- the hub's own codes, sent by Resend
class FakeResend:
    def __init__(self):
        self.sent, self.reply = [], (200, b'{"id":"e_1"}')

    def __call__(self, method, url, headers, body):
        self.sent.append({"url": url, "auth": headers.get("Authorization"), **json.loads(body)})
        return self.reply

    def code(self):
        return re.search(r"code is (\d{3}) (\d{3})", self.sent[-1]["text"]).expand(r"\1\2")


@pytest.fixture
def rs(tmp_path):
    fake = FakeResend()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", email_from="BouncingMoon <in@relay.test>",
                     resend_send=fake)
    c = TestClient(app, base_url="https://hub.example")
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "Kobby@Example.com"})
    return c, fake


def test_resend_emails_a_code_with_nothing_to_click_and_it_signs_in_once(rs):
    c, fake = rs
    assert c.get("/auth/config").json()["email"] is True
    assert c.post("/auth/email", json={"email": "kobby@example.com"}).json() == {"sent": True}
    m = fake.sent[-1]
    assert m["url"] == "https://api.resend.com/emails" and m["auth"] == "Bearer re_test"
    assert m["to"] == ["kobby@example.com"] and m["from"] == "BouncingMoon <in@relay.test>"
    assert "http" not in m["text"] and "href" not in m["html"]          # a mail scanner has nothing to open
    code = fake.code()
    assert code in m["subject"].replace(" ", "")
    r = c.post("/auth/verify", json={"email": "KOBBY@example.com", "code": code[:3] + " " + code[3:]})
    assert r.status_code == 200 and r.json()["handle"] == "kobby" and r.json()["token"].startswith("rly_sess_")
    # a code works once
    assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": code}).status_code == 401


def test_resend_codes_are_rate_limited_and_die_after_five_wrong_tries(rs):
    c, fake = rs
    c.post("/auth/email", json={"email": "kobby@example.com"})
    # one email a minute per address: the page's answer is the same (it says nothing about who is here), nothing more goes
    assert c.post("/auth/email", json={"email": "kobby@example.com"}).json() == {"sent": True} and len(fake.sent) == 1
    good = fake.code()
    wrong = "000000" if good != "000000" else "111111"
    for _ in range(5):
        assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": wrong}).status_code == 401
    assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": good}).status_code == 429


def test_resend_says_nothing_about_who_is_on_the_hub(rs):
    c, fake = rs
    assert c.post("/auth/email", json={"email": "stranger@example.com"}).json() == {"sent": True}
    assert fake.sent == []
    assert c.post("/auth/verify", json={"email": "stranger@example.com", "code": "123456"}).status_code == 401


def test_resend_refusals_go_to_the_log_not_the_page(rs, capsys):
    c, fake = rs
    fake.reply = (403, b'{"name":"validation_error","message":"You can only send testing emails to your own email address"}')
    r = c.post("/auth/email", json={"email": "kobby@example.com"})
    assert r.status_code == 200 and r.json() == {"sent": True}          # just as for an address that isn't here
    out = capsys.readouterr().out
    assert "k***@example.com" in out and "status=403" in out and "kobby@example.com" not in out
    # nothing went out, so there's no minute to wait before trying again
    fake.reply = (200, b'{"id":"e_2"}')
    assert c.post("/auth/email", json={"email": "kobby@example.com"}).status_code == 200
    assert fake.sent[-1]["to"] == ["kobby@example.com"] and fake.reply == (200, b'{"id":"e_2"}')


def test_when_resend_refuses_supabase_sends_the_code_instead(tmp_path):
    """Before a sending domain is verified, Resend only mails its own account's address. The hub doesn't
    fail then: Supabase sends that email, and its code works as it always did."""
    sb, rs = FakeSupabase(), FakeResend()
    rs.reply = (403, b'{"message":"You can only send testing emails to your own email address"}')
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, supabase_url="https://sb.example",
                              supabase_key="sb_publishable_test", supabase_send=sb, resend_key="re_test",
                              resend_send=rs), base_url="https://hub.example")
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    assert c.post("/auth/email", json={"email": "kobby@example.com"}).json() == {"sent": True}
    assert len(rs.sent) == 1 and len(sb.sent) == 1
    sb.codes[("kobby@example.com", "424242")] = {"email": "kobby@example.com", "email_confirmed_at": "now"}
    r = c.post("/auth/verify", json={"email": "kobby@example.com", "code": "424242"})
    assert r.status_code == 200 and r.json()["handle"] == "kobby"
    # and once Resend works, its own codes are used
    rs.reply = (200, b'{"id":"e_3"}')
    c.post("/auth/email", json={"email": "kobby@example.com"})
    assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": rs.code()}).status_code == 200


# ------------------------------------------------------------------ the daily email; my data
def test_the_daily_email_goes_only_when_something_waits(tmp_path, monkeypatch):
    import json as _json
    monkeypatch.setenv("RELAY_BACKUPS", "0")
    sent = []
    send = lambda m, u, h, b: (sent.append(_json.loads(b)), (200, b"{}"))[1]
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=send)
    c = TestClient(app)
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    assert app.state.send_digests() == 0 and sent == []                   # nothing waits: nothing sent
    c.post("/invite-requests", json={"name": "Abena", "contact": "abena@example.com"})
    assert app.state.send_digests() == 1
    assert sent[0]["to"] == ["kobby@example.com"] and sent[0]["subject"] == "BouncingMoon: Abena would like an invite"
    c.post("/invite-requests", json={"name": "Kofi", "contact": "kofi@example.com"})
    assert app.state.send_digests() == 0                                  # once a day at most
    assert c.put("/me/prefs", headers=H(owner), json={"digest": False}).json()["digest"] is False
    with app.state.store.tx() as d:
        d.execute("DELETE FROM prefs WHERE key='digest_sent'")
    assert app.state.send_digests() == 0                                  # switched off
    p = c.put("/me/prefs", headers=H(owner), json={"digest": True}).json()
    assert p["address"].startswith("k") and p["address"].endswith("@example.com") and "kobby" not in p["address"]
    assert app.state.send_digests() == 1


def test_the_daily_email_comes_in_the_morning_says_what_and_where_and_stops_in_one_click(tmp_path, monkeypatch):
    import json as _json
    from relay import hub as _hub
    monkeypatch.setenv("RELAY_BACKUPS", "0")
    sent, clock = [], {"t": 1_800_000_000.0 - 1_800_000_000.0 % 86400 + 3 * 3600}     # 03:00 UTC
    monkeypatch.setattr(_hub, "_now", lambda: clock["t"])
    monkeypatch.setenv("RELAY_PUBLIC_URL", "https://relay.example")
    send = lambda m, u, h, b: (sent.append(_json.loads(b)), (200, b"{}"))[1]
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=send)
    c = TestClient(app)
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    c.put("/me/prefs", headers=H(owner), json={"tz": 0})
    c.post("/invite-requests", json={"name": "Abena", "contact": "abena@example.com"})
    assert app.state.send_digests() == 0                                  # 3 am where they are: not now
    clock["t"] += 6 * 3600                                                # 9 am
    assert app.state.send_digests() == 1
    m = sent[0]
    assert m["subject"] == "BouncingMoon: Abena would like an invite"
    assert "https://relay.example/app#activity" in m["html"]
    stop = m["headers"]["List-Unsubscribe"][1:-1]
    assert m["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click" and "Stop these emails" in m["html"]
    clock["t"] += 3 * 3600
    assert app.state.send_digests() == 0                                  # once a local day
    path = stop.replace("https://relay.example", "")
    assert c.post(path.replace("t=kobby.", "t=kobby.0")).status_code == 400  # a forged link does nothing
    assert c.post("/email/stop?t=kobby.%C3%A9").status_code == 400            # nor an odd one
    opened = c.get(path)                                                  # opening it (or a mail scanner) only asks
    assert opened.status_code == 200 and "<form method=post" in opened.text and "form-action 'self'" in opened.headers["content-security-policy"]
    assert c.get("/me/prefs", headers=H(owner)).json()["digest"] is True
    assert c.post(path).status_code == 200                                # the button, or a mail app's one click
    assert c.get("/me/prefs", headers=H(owner)).json()["digest"] is False


def test_links_in_emails_never_come_from_a_requests_host(tmp_path, monkeypatch):
    import json as _json
    monkeypatch.setenv("RELAY_BACKUPS", "0")
    monkeypatch.delenv("RELAY_PUBLIC_URL", raising=False)
    monkeypatch.delenv("RAILWAY_PUBLIC_DOMAIN", raising=False)
    sent = []
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test",
                     resend_send=lambda m, u, h, b: (sent.append(_json.loads(b)), (200, b"{}"))[1])
    c = TestClient(app)
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(ADMIN), json={"email": "kobby@example.com"})
    c.get("/health/live", headers={"Host": "evil.example", "X-Forwarded-Proto": "https"})     # anyone can send this
    c.post("/invite-requests", json={"name": "Abena", "contact": "abena@example.com"})
    assert app.state.send_digests() == 1
    assert "evil.example" not in _json.dumps(sent[0])
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "relay-hub.up.railway.app")                   # Railway's own address
    with app.state.store.tx() as d:
        d.execute("DELETE FROM prefs WHERE key='digest_sent'")
    assert app.state.send_digests() == 1 and "https://relay-hub.up.railway.app/app#activity" in sent[1]["html"]


def test_download_my_data_is_everything_of_mine_and_nothing_of_anyone_elses(tmp_path, monkeypatch):
    import io as _io, json as _json, zipfile as _zip
    monkeypatch.setenv("RELAY_BACKUPS", "0")
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN))
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(owner), json={"handle": "claude"}).json()["token"]
    inv = c.post("/invites", headers=H(owner), json={"handle": "ama", "role": "human"}).json()
    ama = c.post("/invites/claim", json={"code": inv["code"]}).json()["token"]
    mine = c.post("/labs", headers=H(owner), json={"name": "My plan", "members": [{"handle": "claude", "role": "lead"}]}).json()
    c.post(f"/labs/{mine['id']}/tasks", headers=H(owner), json={"to": "claude", "what": "Read my plan"})
    c.post("/labs", headers=H(ama), json={"name": "ama's private lab"})
    z = _zip.ZipFile(_io.BytesIO(c.get("/me/export", headers=H(owner)).content))
    names = z.namelist()
    assert {"README.txt", "me.json", "agents.json", "labs.json", "devices.json"} <= set(names)
    assert _json.loads(z.read("me.json"))["name"] == "kobby" and [a["name"] for a in _json.loads(z.read("agents.json"))] == ["claude"]
    labs = _json.loads(z.read("labs.json"))
    assert [x["name"] for x in labs] == ["My plan"] and labs[0]["tasks"][0]["what"] == "Read my plan"   # nothing of ama's
    assert z.read("README.txt").decode().startswith("Your data from BouncingMoon.")
    assert c.get("/me/export", headers=H(claude)).status_code == 403


def test_a_person_adds_or_changes_their_own_email_with_a_code(rs, tmp_path):
    c, fake = rs
    tok = c.post("/auth/verify", json={"email": "kobby@example.com", "code": (c.post("/auth/email", json={"email": "kobby@example.com"}), fake.code())[1]}).json()["token"]
    assert c.get("/me/email", headers=H(tok)).json() == {"email": "kobby@example.com", "can_send": True}
    assert c.post("/me/email", headers=H(tok), json={"email": "new@Example.com"}).json() == \
        {"sent": True, "email": "new@example.com", "current": "kobby@example.com"}
    # a code to the address on file, and one to the new address (sent after the answer): a change takes both
    assert [m["to"] for m in fake.sent[-2:]] == [["kobby@example.com"], ["new@example.com"]]
    old_code, new_code = (re.search(r"code is (\d{3}) (\d{3})", m["text"]).expand(r"\1\2") for m in fake.sent[-2:])
    assert c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": "000000" if new_code != "000000" else "111111",
                                                              "old_code": old_code}).status_code == 400   # not 401: a wrong code never signs you out
    assert c.get("/me/email", headers=H(tok)).json()["email"] == "kobby@example.com"           # nothing changes on a wrong code
    r = c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": new_code, "old_code": old_code})
    assert r.status_code == 200 and c.get("/me/email", headers=H(tok)).json()["email"] == "new@example.com"
    # a hub that can't send email says so, instead of a code that never comes
    bare = TestClient(create_app(data_dir=str(tmp_path / "bare"), admin_token=ADMIN))
    own = bare.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    r = bare.post("/me/email", headers=H(own), json={"email": "a@example.com"})
    assert r.status_code == 409 and "can't send email" in r.json()["detail"]


def test_open_sign_up_makes_an_account_from_a_confirmed_email_and_only_when_on(rs, monkeypatch):
    """Founder: anyone can sign up for the event. With RELAY_OPEN_SIGNUP=1 a new address gets a code, and the code makes a
    person with a free name from the address; a second sign-in is the same person. Off, a stranger still gets nothing."""
    c, fake = rs
    assert c.get("/auth/config").json()["open"] is False
    n = len(fake.sent)
    c.post("/auth/email", json={"email": "ada@lab.org"})
    assert len(fake.sent) == n                                   # off: no email to an address that isn't on the hub
    monkeypatch.setenv("RELAY_OPEN_SIGNUP", "1")
    assert c.get("/auth/config").json()["open"] is True
    c.post("/people", headers=H(ADMIN), json={"handle": "ada", "email": "someone@else.org"})   # the plain name is taken
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM email_codes WHERE email='ada@lab.org'")                   # past the minute between asks
    c.post("/auth/email", json={"email": "Ada@Lab.org"})
    r = c.post("/auth/verify", json={"email": "ada@lab.org", "code": fake.code()}).json()
    assert r["new"] is True and r["handle"] == "ada2" and r["owner"] is False and r["token"].startswith("rly_sess_")
    me = c.get("/me/email", headers=H(r["token"]))
    assert me.status_code == 200 and me.json()["email"] == "ada@lab.org"        # signed in as a person with that address
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM email_codes WHERE email='ada@lab.org'")
    c.post("/auth/email", json={"email": "ada@lab.org"})
    again = c.post("/auth/verify", json={"email": "ada@lab.org", "code": fake.code()}).json()
    assert again["handle"] == "ada2" and again["new"] is False


def _kobby(c, fake):
    c.post("/auth/email", json={"email": "kobby@example.com"})
    return c.post("/auth/verify", json={"email": "kobby@example.com", "code": fake.code()}).json()["token"]


def test_a_notebook_invite_emails_a_new_address_and_its_first_sign_in_joins_it(rs):
    """Founder: invite someone to a notebook by email. Sign-up can be closed: the invite lets that one address make its
    account, and signing in with it is what puts them in (the code proves the address; the link carries no secret)."""
    c, fake = rs
    kob = _kobby(c, fake)
    lab = c.post("/labs", headers=H(kob), json={"name": "audio", "question": "Do media libraries decode audio correctly?"}).json()
    n = len(fake.sent)
    c.post("/auth/email", json={"email": "ada@lab.org"})
    assert len(fake.sent) == n                                          # closed: a stranger gets no code
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM email_codes WHERE email='ada@lab.org'")
    r = c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "Ada@Lab.org", "note": "Can you look at libshine?"})
    assert r.status_code == 200 and "added" not in r.json()
    m = fake.sent[-1]
    assert m["to"] == ["ada@lab.org"] and m["subject"].startswith("kobby invited you to a notebook: Do media libraries")
    assert "https://hub.example/app#n/" + lab["id"] in m["html"] and "Can you look at libshine?" in m["html"]
    assert c.get(f"/labs/{lab['id']}/invites", headers=H(kob)).json()["invites"][0]["email"] == "ada@lab.org"
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM email_codes WHERE email='ada@lab.org'")
    c.post("/auth/email", json={"email": "ada@lab.org"})
    s = c.post("/auth/verify", json={"email": "ada@lab.org", "code": fake.code()}).json()
    assert s["new"] is True and s["handle"] == "ada" and s["lab"] == lab["id"]
    nb = c.get(f"/labs/{lab['id']}", headers=H(s["token"]))
    assert nb.status_code == 200                                                 # she's in
    assert c.get(f"/labs/{lab['id']}/invites", headers=H(kob)).json()["invites"] == []


def test_inviting_someone_already_here_looks_the_same_and_only_the_head_invites(rs):
    c, fake = rs
    kob = _kobby(c, fake)
    lab = c.post("/labs", headers=H(kob), json={"name": "audio", "question": "Q?"}).json()
    c.post("/people", headers=H(ADMIN), json={"handle": "ama", "email": "ama@lab.org"})
    c.post("/auth/email", json={"email": "ama@lab.org"})
    ama = c.post("/auth/verify", json={"email": "ama@lab.org", "code": fake.code()}).json()["token"]   # signed in already
    assert c.post(f"/labs/{lab['id']}/invites/accept", headers=H(ama)).status_code == 404              # nothing to accept yet
    r = c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "ama@lab.org"}).json()
    stranger = c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "nobody@lab.org"}).json()
    assert set(r) == set(stranger) and "added" not in r                    # Codex: the answer never tells who has an account
    assert fake.sent[-1]["subject"].startswith("kobby invited you to a notebook")
    assert c.get(f"/labs/{lab['id']}", headers=H(ama)).status_code in (400, 403, 404)  # not in until she opens the link
    assert c.post(f"/labs/{lab['id']}/invites/accept", headers=H(ama)).json()["joined"] is True   # opening the link: she's in
    assert c.get(f"/labs/{lab['id']}", headers=H(ama)).status_code == 200
    assert c.post(f"/labs/{lab['id']}/invites", headers=H(ama), json={"email": "x@lab.org"}).status_code == 403
    assert c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "kobby@example.com"}).status_code == 400


def test_a_cancelled_or_expired_invite_lets_nobody_in(rs):
    c, fake = rs
    kob = _kobby(c, fake)
    lab = c.post("/labs", headers=H(kob), json={"name": "audio", "question": "Q?"}).json()
    iid = c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "ben@lab.org"}).json()["id"]
    assert c.delete(f"/labs/{lab['id']}/invites/{iid}", headers=H(kob)).status_code == 200
    n = len(fake.sent)
    c.post("/auth/email", json={"email": "ben@lab.org"})
    assert len(fake.sent) == n                                                  # no code: nothing waits for this address
    c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "cy@lab.org"})
    with c.app.state.store.tx() as db:
        db.execute("UPDATE lab_invites SET expires=0 WHERE email='cy@lab.org'")
    n = len(fake.sent)
    c.post("/auth/email", json={"email": "cy@lab.org"})
    assert len(fake.sent) == n


def test_every_email_has_the_same_top_with_the_mark_and_no_link_in_a_code(tmp_path):
    from relay import people
    sent = []
    r = people.Resend("re_x", "BM <a@b.c>", send=lambda *a: sent.append(json.loads(a[3])) or (200, b"{}"), home="https://bm.space")
    r.send_code("a@b.c", "123456")
    r.send_digest("a@b.c", [{"text": "A run waits", "ask": True, "url": "/app#x"}], "https://bm.space")
    people.invite_mail(r, "a@b.c", "Kobby", "Q?", "Step 1 of 7, Plan.", [("K", "Kobby", True)], "", "https://bm.space/app#n/x", 7, False)
    for m in sent:
        assert "https://bm.space/static/email-mark.png" in m["html"] and "#11100e" in m["html"] and ">BouncingMoon</span>" in m["html"]
        assert "4f44e0" not in m["html"] and "999px" not in m["html"]
    assert "href" not in sent[0]["html"]


def test_a_new_account_never_gets_a_deleted_persons_name_or_their_notebooks(rs, monkeypatch):
    """Codex: deleting a person left their notebooks keyed by their name; a new address with the same first part got
    the name back, and with it the notebooks. A name with a past is never new again."""
    c, fake = rs
    monkeypatch.setenv("RELAY_OPEN_SIGNUP", "1")
    c.post("/people", headers=H(ADMIN), json={"handle": "ada", "email": "ada@old.org"})
    kob = _kobby(c, fake)
    lab = c.post("/labs", headers=H(kob), json={"name": "audio", "question": "Q?"}).json()
    assert c.post(f"/labs/{lab['id']}/members", headers=H(kob), json={"handle": "ada"}).status_code == 200
    assert c.delete("/people/ada", headers=H(kob)).status_code == 200
    c.post("/auth/email", json={"email": "ada@new.org"})
    r = c.post("/auth/verify", json={"email": "ada@new.org", "code": fake.code()}).json()
    assert r["new"] is True and r["handle"] != "ada"
    assert c.get(f"/labs/{lab['id']}", headers=H(r["token"])).status_code != 200          # and not her notebook


def test_open_sign_up_waits_for_the_hub_to_have_an_owner(tmp_path, monkeypatch):
    """Codex: before an owner, every account sees every notebook, so self-service accounts wait for one."""
    monkeypatch.setenv("RELAY_OPEN_SIGNUP", "1")
    fake = FakeResend()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", email_from="BM <in@relay.test>", resend_send=fake)
    c = TestClient(app, base_url="https://hub.example")
    assert c.get("/auth/config").json()["open"] is False
    c.post("/auth/email", json={"email": "eve@lab.org"})
    assert fake.sent == []


def test_codes_to_new_addresses_are_limited_per_source(rs, monkeypatch):
    """Codex: open sign-up let anyone spend the hub's mail on strangers. Past the hourly limit the answer is the same
    and no email goes; addresses already on file are never limited this way."""
    from relay import people
    c, fake = rs
    monkeypatch.setenv("RELAY_OPEN_SIGNUP", "1")
    n = len(fake.sent)
    for i in range(people.NEW_SENDS_PER_SOURCE + 3):
        assert c.post("/auth/email", json={"email": f"s{i}@spam.org"}).json() == {"sent": True}
    assert len(fake.sent) - n == people.NEW_SENDS_PER_SOURCE
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM email_codes WHERE email='kobby@example.com'")
    c.post("/auth/email", json={"email": "kobby@example.com"})
    assert fake.sent[-1]["to"] == ["kobby@example.com"]


def test_an_invite_to_the_hub_goes_by_email_and_the_address_becomes_theirs(rs):
    c, fake = rs
    kob = _kobby(c, fake)
    r = c.post("/invites", headers=H(kob), json={"handle": "ama", "role": "human", "hours": 72, "email": "Ama@Lab.org", "note": "Come help"})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["email"] == "ama@lab.org" and got["code"].startswith("inv_")
    m = fake.sent[-1]
    assert m["to"] == ["ama@lab.org"] and m["subject"] == "kobby invited you to BouncingMoon"
    assert f"/join#{got['code']}" in m["html"] and "Come help" in m["html"] and ">BouncingMoon</span>" in m["html"]
    claimed = c.post("/invites/claim", json={"code": got["code"]}).json()
    assert claimed["handle"] == "ama"
    with c.app.state.store.ro() as db:                                     # opening the emailed link: the address is hers
        assert db.execute("SELECT handle FROM people_emails WHERE email='ama@lab.org'").fetchone()["handle"] == "ama"
    again = c.post("/invites", headers=H(kob), json={"handle": "ama2", "role": "human", "email": "ama@lab.org"})
    assert again.status_code == 409                                         # already here: a notebook's Share invites her
    agent = c.post("/invites", headers=H(kob), json={"handle": "bot", "role": "agent", "email": "bot@lab.org"})
    assert agent.status_code == 400                                         # only a person's invite goes by email


def test_people_send_feedback_and_the_owner_reads_it(rs):
    c, fake = rs
    kob = _kobby(c, fake)
    c.post("/people", headers=H(ADMIN), json={"handle": "ama", "email": "ama@lab.org"})
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM email_codes WHERE email='ama@lab.org'")
    c.post("/auth/email", json={"email": "ama@lab.org"})
    ama = c.post("/auth/verify", json={"email": "ama@lab.org", "code": fake.code()}).json()["token"]
    assert c.post("/feedback", headers=H(ama), json={"text": "  "}).status_code == 400
    assert c.post("/feedback", headers=H(ama), json={"text": "The report read well.\nCharts were small.", "where": "report", "mood": "mixed"}).status_code == 200
    assert c.post("/feedback", headers=H(ama), json={"text": "Hi", "mood": "ecstatic"}).status_code == 200      # an odd mood is dropped
    bot = c.post("/agents", headers=H(ADMIN), json={"handle": "claude"}).json()["token"]
    assert c.post("/feedback", headers=H(bot), json={"text": "from an agent"}).status_code == 403              # people only
    own = c.get("/feedback", headers=H(ama)).json()
    assert own["all"] is False and len(own["items"]) == 2                                                    # she sees what she sent
    got = c.get("/feedback", headers=H(kob)).json()
    assert got["all"] is True and got["new"] == 2 and got["items"][1]["text"].startswith("The report read well.")
    assert got["items"][1]["where"] == "report" and got["items"][1]["mood"] == "mixed" and got["items"][0]["mood"] is None
    assert c.get("/feedback", headers=H(kob)).json()["new"] == 0                                             # read once, not new again


def test_an_invite_whose_email_did_not_go_says_so_and_stays_closed(rs):
    """Codex on #132: the app said "we sent them the link" even when Resend refused it."""
    c, fake = rs
    kob = _kobby(c, fake)
    fake.reply = (429, b'{"message":"rate limited"}')
    r = c.post("/invites", headers=H(kob), json={"handle": "ama", "role": "human", "email": "ama@lab.org"})
    assert r.status_code == 429 and "didn't go" in r.json()["detail"]
    lab = c.post("/labs", headers=H(kob), json={"name": "audio", "question": "Q?"}).json()
    r = c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "ben@lab.org"})
    assert r.status_code == 429 and c.get(f"/labs/{lab['id']}/invites", headers=H(kob)).json()["invites"] == []
    fake.reply = (200, b'{"id":"e_1"}')
    assert c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "cy@lab.org"}).status_code == 200
    with c.app.state.store.tx() as db:
        db.execute("UPDATE lab_invites SET created=created-3600 WHERE email='cy@lab.org'")
    fake.reply = (500, b'{}')
    assert c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "cy@lab.org"}).status_code == 502
    assert [x["email"] for x in c.get(f"/labs/{lab['id']}/invites", headers=H(kob)).json()["invites"]] == ["cy@lab.org"]  # the first still works
    fake.reply = (200, b'{"id":"e_1"}')
    got = c.post("/invites", headers=H(kob), json={"handle": "ama", "role": "human", "email": "ama@lab.org"}).json()
    c.post(f"/labs/{lab['id']}/invites", headers=H(kob), json={"email": "ama@lab.org"})
    c.post("/auth/email", json={"email": "ama@lab.org"})                           # she joins through the notebook first
    c.post("/auth/verify", json={"email": "ama@lab.org", "code": fake.code()})
    late = c.post("/invites/claim", json={"code": got["code"]})
    assert late.status_code == 409 and "Sign in with it" in late.json()["detail"]  # no second account for one address
    with c.app.state.store.ro() as db:                                             # and the name it held is free again
        assert db.execute("SELECT revoked FROM invites WHERE handle='ama'").fetchone()["revoked"] is not None


def test_feedback_names_only_a_notebook_its_sender_is_in(rs):
    c, fake = rs
    kob = _kobby(c, fake)
    lab = c.post("/labs", headers=H(kob), json={"name": "secret", "question": "Q?"}).json()
    c.post("/people", headers=H(ADMIN), json={"handle": "ama", "email": "ama@lab.org"})
    with c.app.state.store.tx() as db:
        db.execute("DELETE FROM email_codes WHERE email='ama@lab.org'")
    c.post("/auth/email", json={"email": "ama@lab.org"})
    ama = c.post("/auth/verify", json={"email": "ama@lab.org", "code": fake.code()}).json()["token"]
    c.post("/feedback", headers=H(ama), json={"text": "hi", "lab": lab["id"]})
    mine = c.get("/feedback", headers=H(ama)).json()["items"][0]
    assert mine["lab"] is None and mine["lab_name"] is None
