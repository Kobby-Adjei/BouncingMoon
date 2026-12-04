"""Codex's review of PR #93, each finding pinned: an email change needs both mailboxes; the offline copy can't outlive a
sign-out or its session, or reach another sign-in; asking for codes can't spam or tell who is here; sign-in and change
codes can't stand in for each other; a declined ask to join stays declined for a day."""
import json
import os
import shutil
import sqlite3
import subprocess

import pytest
from fastapi.testclient import TestClient

from relay.hub import create_app
from relay.tests.test_hosted import H
from relay.tests.test_hypotheses import board  # noqa: F401  (board is a fixture)
from relay.tests.test_people import ADMIN, FakeResend

WEB = os.path.join(os.path.dirname(__file__), "..", "web")


@pytest.fixture
def rs(tmp_path):
    fake = FakeResend()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", email_from="BouncingMoon <in@relay.test>",
                     resend_send=fake)
    c = TestClient(app, base_url="https://hub.example")
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
    return c, fake, owner


def session(c, fake, email):
    c.post("/auth/email", json={"email": email})
    return c.post("/auth/verify", json={"email": email, "code": fake.code()}).json()["token"]


def code_to(fake, email):
    import re
    m = [x for x in fake.sent if x["to"] == [email]][-1]
    return re.search(r"code is (\d{3}) (\d{3})", m["text"]).expand(r"\1\2")


def wrong(code):
    return "000000" if code != "000000" else "111111"


# ---------------------------------------------------------------- 1. a change needs a code from the address on file too
def test_changing_an_email_takes_a_code_from_both_addresses_and_the_old_one_hears_of_it(rs):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    r = c.post("/me/email", headers=H(tok), json={"email": "new@example.com"}).json()
    assert r == {"sent": True, "email": "new@example.com", "current": "kobby@example.com"}
    new, old = code_to(fake, "new@example.com"), code_to(fake, "kobby@example.com")
    to_old = [m for m in fake.sent if m["to"] == ["kobby@example.com"]][-1]
    assert "new@example.com" in to_old["text"] and "Didn't ask for this" in to_old["text"]      # the owner of the inbox sees what's asked
    # the new mailbox alone is not enough: the borrowed-session case
    r = c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": new})
    assert r.status_code == 400 and "kobby@example.com" in r.json()["detail"]
    r = c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": new, "old_code": wrong(old)})
    assert r.status_code == 401 and c.get("/me/email", headers=H(tok)).json()["email"] == "kobby@example.com"
    # a sign-in code for the old address doesn't stand in for the change's own code
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_codes SET sent=sent-120 WHERE purpose='signin'")
    assert c.post("/auth/email", json={"email": "kobby@example.com"}).status_code == 200
    signin = code_to(fake, "kobby@example.com")
    if signin != old:
        assert c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": new,
                                                                  "old_code": signin}).status_code == 401
    # both right (the new one wasn't used up by the wrong try): the change happens, and the old address is told
    before = len(fake.sent)
    r = c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": new, "old_code": old})
    assert r.status_code == 200 and c.get("/me/email", headers=H(tok)).json()["email"] == "new@example.com"
    notice = fake.sent[before:]
    assert [m["to"] for m in notice] == [["kobby@example.com"]] and "new@example.com" in notice[0]["text"]
    assert "changed" in notice[0]["subject"]
    # codes work once
    assert c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": new, "old_code": old}).status_code == 401


def test_the_old_addresss_code_confirms_only_the_change_it_was_sent_for(rs):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    c.post("/me/email", headers=H(tok), json={"email": "mine@example.com"})
    old = code_to(fake, "kobby@example.com")
    with c.app.state.store.tx() as db:                     # a second ask a minute later, for another address
        db.execute("UPDATE email_change_asks SET at=at-120")
        db.execute("UPDATE email_codes SET sent=sent-120")
    c.post("/me/email", headers=H(tok), json={"email": "thief@example.com"})
    thief = code_to(fake, "thief@example.com")
    assert c.post("/me/email/verify", headers=H(tok), json={"email": "thief@example.com", "code": thief,
                                                              "old_code": old}).status_code == 401


def test_a_first_email_still_takes_one_code(tmp_path):
    fake = FakeResend()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=fake),
                   base_url="https://hub.example")
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    r = c.post("/me/email", headers=H(owner), json={"email": "first@example.com"}).json()
    assert r == {"sent": True, "email": "first@example.com", "current": None} and len(fake.sent) == 1
    r = c.post("/me/email/verify", headers=H(owner), json={"email": "first@example.com", "code": fake.code()})
    assert r.status_code == 200 and c.get("/me/email", headers=H(owner)).json()["email"] == "first@example.com"
    assert len(fake.sent) == 1                                  # nobody to tell


def test_the_old_put_route_changes_ones_own_email_only_the_first_time(rs):
    c, fake, owner = rs
    tok = session(c, fake, "kobby@example.com")
    r = c.put("/people/kobby/email", headers=H(tok), json={"email": "thief@example.com"})
    assert r.status_code == 409 and "Your email" in r.json()["detail"]
    assert c.put("/people/kobby/email", headers=H(owner), json={"email": "thief@example.com"}).status_code == 409   # the key too
    assert c.get("/me/email", headers=H(tok)).json()["email"] == "kobby@example.com"
    assert c.put("/people/kobby/email", headers=H(tok), json={"email": "kobby@example.com"}).status_code == 200    # unchanged is fine
    # the owner still sets someone else's email, and that person's old address hears of it
    c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"})
    before = len(fake.sent)
    assert c.put("/people/ama/email", headers=H(owner), json={"email": "ama2@example.com"}).status_code == 200
    assert [m["to"] for m in fake.sent[before:]] == [["ama@example.com"]]


# ---------------------------------------------------------------- 3. no spam path, no "who is here"
def test_asking_for_change_codes_is_limited_per_person(rs):
    c, fake, _ = rs
    tok = session(c, fake, "kobby@example.com")
    assert c.post("/me/email", headers=H(tok), json={"email": "a0@example.com"}).status_code == 200
    r = c.post("/me/email", headers=H(tok), json={"email": "a1@example.com"})
    assert r.status_code == 429                                        # one a minute
    for i in range(1, 5):
        with c.app.state.store.tx() as db:
            db.execute("UPDATE email_change_asks SET at=at-61")
            db.execute("UPDATE email_codes SET sent=sent-61")
        assert c.post("/me/email", headers=H(tok), json={"email": f"a{i}@example.com"}).status_code == 200
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_change_asks SET at=at-61")
        db.execute("UPDATE email_codes SET sent=sent-61")
    sent = len(fake.sent)
    r = c.post("/me/email", headers=H(tok), json={"email": "a9@example.com"})
    assert r.status_code == 429 and "hour" in r.json()["detail"] and len(fake.sent) == sent    # five an hour, then nothing goes out
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_change_asks SET at=at-3600")
        db.execute("UPDATE email_codes SET sent=sent-61")
    assert c.post("/me/email", headers=H(tok), json={"email": "a9@example.com"}).status_code == 200


def test_an_address_that_is_someone_elses_gets_the_same_answer_and_no_email(rs):
    c, fake, owner = rs
    c.post("/people", headers=H(owner), json={"handle": "ama", "email": "ama@example.com"})
    tok = session(c, fake, "kobby@example.com")
    r = c.post("/me/email", headers=H(tok), json={"email": "AMA@example.com"})
    assert r.status_code == 200 and r.json() == {"sent": True, "email": "ama@example.com", "current": "kobby@example.com"}
    assert not [m for m in fake.sent if m["to"] == ["ama@example.com"]]         # ama isn't mailed
    old = code_to(fake, "kobby@example.com")
    r = c.post("/me/email/verify", headers=H(tok), json={"email": "ama@example.com", "code": "123456", "old_code": old})
    assert r.status_code == 401 and c.get("/me/email", headers=H(tok)).json()["email"] == "kobby@example.com"


def test_confirming_still_refuses_an_address_someone_took_meanwhile(rs):
    c, fake, owner = rs
    tok = session(c, fake, "kobby@example.com")
    c.post("/me/email", headers=H(tok), json={"email": "new@example.com"})
    new, old = code_to(fake, "new@example.com"), code_to(fake, "kobby@example.com")
    c.post("/people", headers=H(owner), json={"handle": "ama", "email": "new@example.com"})
    r = c.post("/me/email/verify", headers=H(tok), json={"email": "new@example.com", "code": new, "old_code": old})
    assert r.status_code == 409 and c.get("/me/email", headers=H(tok)).json()["email"] == "kobby@example.com"


# ---------------------------------------------------------------- 4. a code is for one purpose
def test_a_change_code_never_signs_anyone_in(tmp_path):
    fake = FakeResend()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=fake),
                   base_url="https://hub.example")
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
    tok = session(c, fake, "kobby@example.com")
    c.post("/me/email", headers=H(tok), json={"email": "new@example.com"})
    old = code_to(fake, "kobby@example.com")
    assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": old}).status_code == 401
    # ...and a sign-in code waiting for the same address isn't overwritten by the change's code
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_codes SET sent=sent-120")
    c.post("/auth/email", json={"email": "kobby@example.com"})
    signin = code_to(fake, "kobby@example.com")
    with c.app.state.store.tx() as db:
        db.execute("UPDATE email_change_asks SET at=at-120")
        db.execute("UPDATE email_codes SET sent=sent-120")
    c.post("/me/email", headers=H(tok), json={"email": "new@example.com"})
    with c.app.state.store.ro() as db:
        purposes = sorted(r[0] for r in db.execute("SELECT purpose FROM email_codes WHERE email='kobby@example.com'"))
    assert purposes == ["change-old", "signin"]
    assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": signin}).status_code == 200


def test_an_old_codes_table_is_migrated_with_its_waiting_codes(tmp_path):
    os.makedirs(tmp_path, exist_ok=True)
    db = sqlite3.connect(os.path.join(tmp_path, "relay.db"))
    db.execute("CREATE TABLE email_codes(email TEXT PRIMARY KEY, code_hash TEXT NOT NULL,"
               " sent REAL NOT NULL, expires REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0)")
    import hashlib, time
    h = hashlib.sha256(b"email-code:kobby@example.com:424242").hexdigest()
    db.execute("INSERT INTO email_codes VALUES ('kobby@example.com', ?, ?, ?, 0)", (h, time.time(), time.time() + 600))
    db.commit(); db.close()
    fake = FakeResend()
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=fake),
                   base_url="https://hub.example")
    with c.app.state.store.ro() as x:
        cols = {r["name"] for r in x.execute("PRAGMA table_info(email_codes)")}
        row = dict(x.execute("SELECT * FROM email_codes").fetchone())
    assert {"purpose", "handle"} <= cols and row["purpose"] == "signin" and row["handle"] == ""
    owner = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    c.put("/people/kobby/email", headers=H(owner), json={"email": "kobby@example.com"})
    assert c.post("/auth/verify", json={"email": "kobby@example.com", "code": "424242"}).status_code == 200
    create_app(data_dir=str(tmp_path), admin_token=ADMIN, resend_key="re_test", resend_send=fake)     # a second start is a no-op


# ---------------------------------------------------------------- 5. a declined ask stays declined for a day
def test_a_declined_ask_to_join_cant_be_made_again_for_a_day(board):
    from relay.tests.test_hypotheses import ADMIN as HADMIN
    c, app, kobby, labx = board
    code = c.post("/invites", headers=H(HADMIN), json={"handle": "zed", "role": "human"}).json()["code"]
    zed = c.post("/invites/claim", json={"code": code}).json()["token"]
    hub = app.state.labs.hub
    told, real = [], hub.lab_changed
    hub.lab_changed = lambda cx, n: (told.append(n), real(cx, n))[1]
    try:
        first = c.post(f"/labs/{labx['id']}/join-asks", headers=H(zed)).json()
        assert first == {"asked": True, "head": "kobby"} and len(told) == 1
        assert c.post(f"/labs/{labx['id']}/join-asks", headers=H(zed)).json() == first and len(told) == 1   # asked already: nobody told again
        assert c.delete(f"/labs/{labx['id']}/join-asks/zed", headers=H(kobby)).status_code == 200 and len(told) == 2
        again = c.post(f"/labs/{labx['id']}/join-asks", headers=H(zed))
        assert again.status_code == 200 and again.json() == first and len(told) == 2       # same answer, and the head hears nothing
        assert c.get(f"/labs/{labx['id']}/door", headers=H(zed)).json()["asked"] is True
        probs = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["lab"]["problems"]
        assert not any(p["kind"] == "join" for p in probs)
        with app.state.store.tx() as db:                                     # a day later they may ask again
            db.execute("UPDATE lab_join_declines SET at=at-86401")
        c.post(f"/labs/{labx['id']}/join-asks", headers=H(zed))
        assert len(told) == 3
        probs = c.get(f"/labs/{labx['id']}/notebook", headers=H(kobby)).json()["lab"]["problems"]
        assert any(p["kind"] == "join" and p["who"] == "zed" for p in probs)
    finally:
        hub.lab_changed = real


# ---------------------------------------------------------------- 2. the offline copy
SW_HARNESS = r"""
// runs sw.js in a stand-in service worker: caches in memory, fetch answered by the test
const fs = require("fs"), vm = require("vm");
const src = fs.readFileSync(process.argv[2], "utf8");
const stores = new Map();
class Cache { constructor() { this.m = new Map(); }
  async match(k) { return this.m.get(typeof k === "string" ? k : new URL(k.url).pathname) || undefined; }
  async put(k, res) { this.m.set(k, res); }
  async delete(k) { return this.m.delete(k); }
  async keys() { return [...this.m.keys()].map((k) => new Request("https://hub.example" + k)); } }
const caches = { async open(n) { if (!stores.has(n)) stores.set(n, new Cache()); return stores.get(n); },
  async keys() { return [...stores.keys()]; }, async delete(n) { return stores.delete(n); }, async has(n) { return stores.has(n); } };
const listeners = {};
let net = null;
const self = { location: { origin: "https://hub.example" }, addEventListener: (t, f) => { listeners[t] = f; },
  skipWaiting: async () => {}, clients: { claim: async () => {} }, registration: {} };
const ctx = vm.createContext({ self, caches, fetch: (r) => net(r), crypto: globalThis.crypto, TextEncoder, URL, Request, Response,
  Headers, Uint8Array, Date, console, Promise, setTimeout });
vm.runInContext(src, ctx);
function get(path, tok) {
  const req = new Request("https://hub.example" + path, { headers: { Authorization: "Bearer " + tok, "X-Relay-Keep": "1" } });
  let p = null;
  listeners.fetch({ request: req, respondWith: (x) => { p = x; } });
  return p;
}
const msg = (data) => { let w = null; listeners.message({ data, waitUntil: (x) => { w = x; } }); return w; };
const body = async (r) => (await r.text());
const boxes = () => [...stores.keys()].filter((k) => k.startsWith("relay-data"));
(async () => {
  const out = {};
  const NB = "/labs/lab_0123456789/notebook";
  // online: kept
  net = async () => new Response('{"v":1}', { status: 200 });
  await body(await get(NB, "rly_sess_a"));
  out.kept = boxes().length;
  // offline, same sign-in: the kept copy
  net = async () => { throw new TypeError("offline"); };
  out.offline_same = await body(await get(NB, "rly_sess_a"));
  // offline, another sign-in: nothing
  try { await get(NB, "rly_sess_b"); out.offline_other = "served"; } catch { out.offline_other = "refused"; }
  // a copy put under one box but stamped for another sign-in is never served
  const [box] = boxes(); const c = await caches.open(box); const kept = await c.match(NB);
  const h = new Headers(kept.headers); h.set("X-Relay-Who", "someone-else");
  await c.put(NB, new Response('{"v":"x"}', { headers: h }));
  try { await get(NB, "rly_sess_a"); out.stamped_other = "served"; } catch { out.stamped_other = "refused"; }
  // older than a session lasts: dropped, not served
  net = async () => new Response('{"v":2}', { status: 200 });
  await body(await get(NB, "rly_sess_a"));
  const k2 = await c.match(NB); const h2 = new Headers(k2.headers); h2.set("X-Relay-Kept", String(Date.now() - 31 * 86400 * 1000));
  await c.put(NB, new Response('{"v":2}', { headers: h2 }));
  net = async () => { throw new TypeError("offline"); };
  try { await get(NB, "rly_sess_a"); out.stale = "served"; } catch { out.stale = "refused"; }
  out.stale_gone = !(await c.match(NB));
  // a fetch in flight when the person signs out never lands in the cache
  let release; net = () => new Promise((ok) => { release = () => ok(new Response('{"v":3}', { status: 200 })); });
  const pending = get(NB, "rly_sess_a");
  await new Promise((r) => setTimeout(r, 5));
  await msg({ relay: "forget" });
  release();
  out.inflight_answered = await body(await pending);
  await new Promise((r) => setTimeout(r, 5));
  out.after_signout = boxes().length;
  // without "keep me signed in" (no X-Relay-Keep) nothing is answered by the worker
  let answered = false;
  listeners.fetch({ request: new Request("https://hub.example" + NB, { headers: { Authorization: "Bearer x" } }), respondWith: () => { answered = true; } });
  out.no_keep = answered;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_offline_copy_is_per_sign_in_bounded_by_a_session_and_gone_after_sign_out(tmp_path):
    h = tmp_path / "harness.js"
    h.write_text(SW_HARNESS)
    out = subprocess.run(["node", str(h), os.path.join(WEB, "sw.js")], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got == {"kept": 1, "offline_same": '{"v":1}', "offline_other": "refused", "stamped_other": "refused",
                   "stale": "refused", "stale_gone": True, "inflight_answered": '{"v":3}', "after_signout": 0,
                   "no_keep": False}


def test_signing_out_asks_the_worker_to_forget_and_the_worker_counts_purges():
    js = open(os.path.join(WEB, "app.js")).read()
    sw = open(os.path.join(WEB, "sw.js")).read()
    assert 'postMessage({ relay: "forget" })' in js
    assert "SESSION_MS = 30 * 86400 * 1000" in sw          # the hub's session lifetime (people.SESSION_DAYS)
    from relay.people import SESSION_DAYS
    assert SESSION_DAYS == 30
