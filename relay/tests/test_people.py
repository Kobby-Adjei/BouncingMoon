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
    assert c.get("/auth/config").json() == {"email": True, "claimed": True, "home": None}
    off = TestClient(create_app(data_dir=str(tmp_path / "x"), admin_token=ADMIN))
    # no owner yet: the sign-in page may ask for the admin key; once claimed it says invite-only
    assert off.get("/auth/config").json() == {"email": False, "claimed": False, "home": None}
    assert off.post("/auth/email", json={"email": "a@b.co"}).status_code == 404


def test_links_go_only_to_emails_on_the_hub_and_the_answer_never_tells(setup):
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(owner), json={"email": "Kobby@Example.com"})
    assert c.post("/auth/email", json={"email": "stranger@example.com"}).json() == {"sent": True}
    assert sb.sent == []                                   # nothing sent to strangers...
    assert c.post("/auth/email", json={"email": "kobby@example.com"}).json() == {"sent": True}
    assert len(sb.sent) == 1                               # ...same answer, but only now a link
    assert sb.sent[0]["body"]["email"] == "kobby@example.com"
    assert "redirect_to=https%3A%2F%2Fhub.example%2Fapp" in sb.sent[0]["url"]
    assert c.post("/auth/email", json={"email": "not-an-email"}).status_code == 400


def test_a_good_link_becomes_a_session_that_works_and_can_end(setup):
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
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
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
    sb.refuse = refusal
    r = c.post("/auth/email", json={"email": "kobby@example.com"})
    assert r.status_code == status and words in r.json()["detail"]
    out = capsys.readouterr().out
    assert "k***@example.com" in out and f"status={refusal[0]}" in out
    assert "kobby@example.com" not in out                  # never the whole address, even when Supabase echoes it
    # strangers still get the same quiet answer, and Supabase isn't asked
    assert c.post("/auth/email", json={"email": "stranger@example.com"}).json() == {"sent": True}
    assert "stranger" not in capsys.readouterr().out


def test_a_code_from_the_email_signs_in_and_works_once(setup):
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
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
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
    for _ in range(5):
        assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": "000000"}).status_code == 401
    sb.codes[("kobby@example.com", "123456")] = {"email": "kobby@example.com", "email_confirmed_at": CONFIRMED}
    r = c.post("/auth/verify", json={"email": "kobby@example.com", "code": "123456"})
    assert r.status_code == 429 and len(sb.verified) == 5


def test_a_token_hash_link_signs_in_only_for_people_on_the_hub(setup):
    c, sb, owner = setup
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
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
    c.put("/people/kobby/email", headers=H(owner), json={"email": "Kobby@Example.com"})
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
    # one email a minute per address
    assert c.post("/auth/email", json={"email": "kobby@example.com"}).status_code == 429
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


def test_resend_refusals_say_what_to_do(rs):
    c, fake = rs
    fake.reply = (403, b'{"name":"validation_error","message":"You can only send testing emails to your own email address"}')
    r = c.post("/auth/email", json={"email": "kobby@example.com"})
    assert r.status_code == 503 and "set up email sending" in r.json()["detail"]
    # nothing went out, so there's no minute to wait before trying again
    fake.reply = (200, b'{"id":"e_2"}')
    assert c.post("/auth/email", json={"email": "kobby@example.com"}).status_code == 200


def test_when_resend_refuses_supabase_sends_the_code_instead(tmp_path):
    """Before a sending domain is verified, Resend only mails its own account's address. The hub doesn't
    fail then: Supabase sends that email, and its code works as it always did."""
    sb, rs = FakeSupabase(), FakeResend()
    rs.reply = (403, b'{"message":"You can only send testing emails to your own email address"}')
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, supabase_url="https://sb.example",
                              supabase_key="sb_publishable_test", supabase_send=sb, resend_key="re_test",
                              resend_send=rs), base_url="https://hub.example")
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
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
def test_the_daily_email_goes_only_when_something_waits_and_only_without_notifications(tmp_path, monkeypatch):
    import json as _json
    monkeypatch.setenv("RELAY_BACKUPS", "0")
    sent = []
    send = lambda m, u, h, b: (sent.append(_json.loads(b)), (200, b"{}"))[1]
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=send)
    c = TestClient(app)
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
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
    c.put("/me/prefs", headers=H(owner), json={"digest": True})
    with app.state.store.tx() as d:                                      # notifications on a device: no email
        d.execute("INSERT INTO push_subs(endpoint,handle,p256dh,auth,kinds,created,label) VALUES"
                  " ('https://fcm.googleapis.com/x','kobby','k','a','[\"approvals\"]',0,'Pixel')")
    assert app.state.send_digests() == 0
    p = c.get("/me/prefs", headers=H(owner)).json()
    assert p["paused_by"] == "Pixel" and p["address"].startswith("k") and p["address"].endswith("@example.com") and "kobby" not in p["address"]
    with app.state.store.tx() as d:                                      # a device with "needs you" switched off doesn't count
        d.execute("""UPDATE push_subs SET kinds='["answers"]'""")
    assert c.get("/me/prefs", headers=H(owner)).json()["paused_by"] is None
    assert app.state.send_digests() == 1


def test_the_daily_email_comes_in_the_morning_says_what_and_where_and_stops_in_one_click(tmp_path, monkeypatch):
    import json as _json, socket as _socket
    from relay import hub as _hub, vault as _vault
    monkeypatch.setattr(_vault, "WAIT_SECONDS", 0.2)
    monkeypatch.setenv("RELAY_BACKUPS", "0")
    sent, clock = [], {"t": 1_800_000_000.0 - 1_800_000_000.0 % 86400 + 3 * 3600}     # 03:00 UTC
    monkeypatch.setattr(_hub, "_now", lambda: clock["t"])
    monkeypatch.setenv("RELAY_PUBLIC_URL", "https://relay.example")
    send = lambda m, u, h, b: (sent.append(_json.loads(b)), (200, b"{}"))[1]
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=send,
                     vault_send=lambda *a, **k: (200, {}, b"{}"),
                     vault_resolve=lambda host: [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
    c = TestClient(app)
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    codex = c.post("/agents", headers=H(owner), json={"handle": "codex"}).json()["token"]
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
    c.put("/me/prefs", headers=H(owner), json={"tz": 0})
    c.post("/keys", headers=H(owner), json={"name": "instagram", "hosts": ["graph.facebook.com"], "secret": "IGQV-x"})
    c.post("/mcp", headers=H(codex), json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "call_api", "arguments": {
        "key": "instagram", "method": "POST", "url": "https://graph.facebook.com/v21.0/me/media", "json": {"caption": "New drop"}, "why": "Post it"}}})
    assert app.state.send_digests() == 0                                  # 3 am where they are: not now
    clock["t"] += 6 * 3600                                                # 9 am
    assert app.state.send_digests() == 1
    m = sent[0]
    assert m["subject"] == "BouncingMoon: codex is waiting for your OK to post on Instagram"
    assert "graph.facebook.com" not in m["text"] and "“New drop”" in m["text"] and "Expires in" in m["text"]
    assert "https://relay.example/app#approve/" in m["html"] and "IGQV" not in _json.dumps(m)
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
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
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
    mine = c.post("/messages", headers=H(owner), json={"channel": "direct", "text": "@claude my plan", "mentions": ["claude"]}).json()
    c.post("/messages", headers=H(ama), json={"channel": "direct", "text": "ama's private note", "mentions": []})
    z = _zip.ZipFile(_io.BytesIO(c.get("/me/export", headers=H(owner)).content))
    names = z.namelist()
    assert {"README.txt", "me.json", "agents.json", "shortcuts.json", "keys.json", "approvals.json", "devices.json"} <= set(names)
    assert _json.loads(z.read("me.json"))["name"] == "kobby" and [a["name"] for a in _json.loads(z.read("agents.json"))] == ["claude"]
    convo = _json.loads(z.read(f"conversations/{mine['thread']}.json"))
    assert convo[0]["text"] == "@claude my plan"
    # readable without a developer: an index page, and each conversation as plain text with dates
    assert "my plan" in z.read("index.html").decode() and "ama's private note" not in z.read("index.html").decode()
    [txt] = [n for n in names if n.endswith(".txt") and n.startswith("conversations/")]
    assert "my plan" in txt and "(claude, kobby)" in txt and " UTC · kobby:" in z.read(txt).decode()
    assert convo[0]["when"].endswith("Z") and z.read("README.txt").decode().startswith("Your data from BouncingMoon.\n\nOpen index.html")
    assert not any("ama's private note" in z.read(n).decode() for n in names if n.startswith("conversations/"))
    assert c.get("/me/export", headers=H(claude)).status_code == 403
