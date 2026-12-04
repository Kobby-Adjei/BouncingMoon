"""Notifications on a person's phone or computer when something needs them (needs.py says what, and to whom).
Only that: no messages, nothing for agents.

Standard Web Push with no outside service. The hub signs every send with its own key (VAPID, RFC 8292),
made once and kept in the data folder like hub_secret, and encrypts each message for the one device it
goes to (RFC 8291, aes128gcm), so the push service in between (Apple, Google, Mozilla) carries it without
being able to read it. Sends happen on a background thread; a device the push service says is gone
(404/410) is forgotten.
"""
import base64
import hashlib
import hmac
import json
import os
import queue
import struct
import threading
import time
import urllib.parse
import urllib.request
from typing import Callable, Optional

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand

TTL = 24 * 3600            # a run waits a day for its OK; a notice older than that isn't worth showing
TIMEOUT = 10
FAILS_BEFORE_FORGET = 10   # a device that keeps failing (not 404/410) is dropped after this many in a row
DEVICE_KINDS = '["needs"]' # which kinds a person gets is theirs to choose (needs.py, /me/prefs), not each device's
# Only real push services: a subscription is a URL the hub will POST to, so it can't be just any address.
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "push.services.mozilla.com", "push.apple.com",
              "notify.windows.com")

SCHEMA = """
CREATE TABLE IF NOT EXISTS push_subs(
  endpoint TEXT PRIMARY KEY, handle TEXT NOT NULL, p256dh TEXT NOT NULL, auth TEXT NOT NULL,
  kinds TEXT NOT NULL, created REAL NOT NULL, last_ok REAL, fails INTEGER NOT NULL DEFAULT 0, label TEXT, cred TEXT);
CREATE INDEX IF NOT EXISTS push_subs_handle ON push_subs(handle);
"""


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def _expand(prk: bytes, info: bytes, n: int) -> bytes:
    return HKDFExpand(hashes.SHA256(), n, info).derive(prk)


def encrypt(payload: bytes, p256dh: str, auth: str, salt: Optional[bytes] = None,
            server_key: Optional[ec.EllipticCurvePrivateKey] = None) -> bytes:
    """RFC 8291: the message, readable only by the device that made this subscription."""
    ua_pub = unb64u(p256dh)
    as_priv = server_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = as_priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = as_priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    ikm = _expand(_extract(unb64u(auth), shared), b"WebPush: info\x00" + ua_pub + as_pub, 32)
    salt = salt or os.urandom(16)
    prk = _extract(salt, ikm)
    cek = _expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _expand(prk, b"Content-Encoding: nonce\x00", 12)
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)          # one record, so it is the last
    return salt + struct.pack(">I", 4096) + bytes([len(as_pub)]) + as_pub + body


def push_host_ok(endpoint: str) -> bool:
    u = urllib.parse.urlsplit(endpoint)
    host = (u.hostname or "").lower()
    return u.scheme == "https" and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)


class Pusher:
    def __init__(self, store, data_dir: str, contact: Callable[[], str], opener: Optional[Callable] = None,
                 background: bool = True):
        self.store = store
        self.contact = contact                   # who runs this hub, for the push services: a URL or mailto:
        self.badge_for: Optional[Callable[[str], int]] = None   # how many things wait for a person (the icon's number)
        # Is the sign-in that turned this device on still good? A device whose sign-in ended (signed out,
        # revoked, expired) gets nothing more: it might not be in its person's hands any more.
        self.alive: Optional[Callable[[dict], bool]] = None
        self.alive_in: Optional[Callable] = None     # (c, handle, cred) -> bool, inside a transaction: set by the hub
        self.open = opener or (lambda req: urllib.request.urlopen(req, timeout=TIMEOUT))
        path = os.path.join(data_dir, "push_key.pem")
        if os.path.exists(path):
            with open(path, "rb") as f:
                self.key = serialization.load_pem_private_key(f.read(), password=None)
        else:
            self.key = ec.generate_private_key(ec.SECP256R1())
            pem = self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption())
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(pem)
        self.public = b64u(self.key.public_key().public_bytes(serialization.Encoding.X962,
                                                              serialization.PublicFormat.UncompressedPoint))
        with store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            if "cred" not in {r["name"] for r in c.execute("PRAGMA table_info(push_subs)")}:
                c.execute("ALTER TABLE push_subs ADD COLUMN cred TEXT")      # the sign-in that turned it on
            # Devices from when notifications carried messages and approvals go, once: everyone turns "needs you" on
            # afresh. Nothing else is touched; the marker keeps it from running again (a restored database has it too).
            if not c.execute("SELECT 1 FROM meta WHERE key='push_needs_only'").fetchone():
                c.execute("DELETE FROM push_subs")
                c.execute("INSERT INTO meta(key,value) VALUES ('push_needs_only', ?)", (str(time.time()),))
        self.q: "queue.Queue" = queue.Queue()
        self.background = background
        self.started = False
        self.lock = threading.Lock()

    def _start(self) -> None:
        """The sending thread, started with the first notification (a hub nobody turned notifications on for has none)."""
        with self.lock:
            if not self.started:
                self.started = True
                threading.Thread(target=self._run, name="relay-push", daemon=True).start()

    # ------------------------------------------------------------ devices
    def subscribe(self, handle: str, endpoint: str, p256dh: str, auth: str, label: Optional[str] = None,
                  cred: Optional[str] = None) -> dict:
        """Add or refresh a device, tied to the sign-in that turned it on."""
        if not push_host_ok(endpoint):
            raise ValueError("This browser's notifications go through a service BouncingMoon can't send to. Try Chrome, Edge, Firefox or Safari.")
        try:
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(p256dh))
            if len(unb64u(auth)) != 16:
                raise ValueError
        except Exception:
            raise ValueError("This browser didn't set up notifications properly. Turn them off and on again.") from None
        with self.store.tx() as c:
            # the sign-in it's tied to, still good here where it's written: a request that started before that sign-in was
            # swapped or ended never puts the old one back over the device's new binding
            if self.alive_in and not self.alive_in(c, handle, cred):
                raise PermissionError("Your session ended. Sign in again.")
            had = c.execute("SELECT handle, label FROM push_subs WHERE endpoint=?", (endpoint,)).fetchone()
            label = (label or "")[:60] or (had["label"] if had and had["handle"] == handle else None)
            c.execute("INSERT INTO push_subs(endpoint,handle,p256dh,auth,kinds,created,label,cred) VALUES (?,?,?,?,?,?,?,?)"
                      " ON CONFLICT(endpoint) DO UPDATE SET handle=excluded.handle, p256dh=excluded.p256dh,"
                      " auth=excluded.auth, kinds=excluded.kinds, fails=0, label=excluded.label, cred=excluded.cred",
                      (endpoint, handle, p256dh, auth, DEVICE_KINDS, time.time(), label, cred))
        return {"endpoint": endpoint}

    def device(self, handle: str, endpoint: str) -> Optional[dict]:
        with self.store.ro() as c:
            r = c.execute("SELECT * FROM push_subs WHERE endpoint=? AND handle=?", (endpoint, handle)).fetchone()
        return {"endpoint": r["endpoint"], "last_ok": r["last_ok"]} if r else None

    def has_device(self, c, handle: str) -> bool:
        return bool(c.execute("SELECT 1 FROM push_subs WHERE handle=? LIMIT 1", (handle,)).fetchone())

    def unsubscribe(self, handle: str, endpoint: str) -> bool:
        with self.store.tx() as c:
            return c.execute("DELETE FROM push_subs WHERE endpoint=? AND handle=?", (endpoint, handle)).rowcount > 0

    def forget_person(self, handle: str) -> None:
        with self.store.tx() as c:
            c.execute("DELETE FROM push_subs WHERE handle=?", (handle,))

    # ------------------------------------------------------------ sending
    def notify(self, handle: str, title: str, body: str, url: str, tag: Optional[str] = None, urgent: bool = False) -> int:
        """Queue a notification to every device of `handle`. Returns how many."""
        with self.store.ro() as c:
            subs = [dict(r) for r in c.execute("SELECT * FROM push_subs WHERE handle=?", (handle,))]
        if self.alive:                           # a device whose sign-in ended is forgotten, not told
            gone = [s for s in subs if not s.get("cred") or not self.alive(s)]
            if gone:
                with self.store.tx() as c:
                    for s in gone:                   # only as it was looked at: a device moved to a new sign-in meanwhile stays
                        c.execute("DELETE FROM push_subs WHERE endpoint=? AND handle=? AND cred IS ?", (s["endpoint"], s["handle"], s.get("cred")))
                subs = [s for s in subs if s not in gone]
        note = {"title": title[:120], "body": body[:240], "url": url, "tag": tag or "needs"}
        if self.badge_for:                       # the number for the app icon
            try:
                note["badge"] = int(self.badge_for(handle))
            except Exception:
                pass
        payload = json.dumps(note).encode()
        for s in subs:
            item = (s, payload, tag, urgent)
            if self.background:
                self._start()
                self.q.put(item)
            else:
                self._send(*item)
        return len(subs)

    def _jwt(self, aud: str) -> str:
        head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        claims = b64u(json.dumps({"aud": aud, "exp": int(time.time()) + 12 * 3600, "sub": self.contact()},
                                 separators=(",", ":")).encode())
        r, s = decode_dss_signature(self.key.sign(f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256())))
        return f"{head}.{claims}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"

    def _send(self, sub: dict, payload: bytes, tag: Optional[str], urgent: bool) -> Optional[int]:
        u = urllib.parse.urlsplit(sub["endpoint"])
        headers = {"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(TTL),
                   "Urgency": "high" if urgent else "normal",
                   "Authorization": f"vapid t={self._jwt(f'{u.scheme}://{u.netloc}')}, k={self.public}"}
        if tag:      # a newer one for the same thing replaces one still waiting to be delivered
            headers["Topic"] = "".join(ch for ch in tag if ch.isalnum() or ch in "-_")[:32] or "relay"
        req = urllib.request.Request(sub["endpoint"], data=encrypt(payload, sub["p256dh"], sub["auth"]),
                                     method="POST", headers=headers)
        try:
            with self.open(req) as resp:
                status = getattr(resp, "status", 201)
        except urllib.error.HTTPError as e:
            status = e.code
        except Exception:
            status = None
        # what the send found is about the device as it was sent to: one tied anew meanwhile (another sign-in, new keys) is left be
        same = "endpoint=? AND handle=? AND cred IS ? AND p256dh=? AND auth=?"
        key = (sub["endpoint"], sub["handle"], sub.get("cred"), sub["p256dh"], sub["auth"])
        with self.store.tx() as c:
            if status in (404, 410):             # the person turned it off on that device, or it's gone
                c.execute(f"DELETE FROM push_subs WHERE {same}", key)
            elif status and status < 300:
                c.execute(f"UPDATE push_subs SET last_ok=?, fails=0 WHERE {same}", (time.time(), *key))
            else:
                c.execute(f"UPDATE push_subs SET fails=fails+1 WHERE {same}", key)
                c.execute(f"DELETE FROM push_subs WHERE {same} AND fails>=?", (*key, FAILS_BEFORE_FORGET))
        return status

    def _run(self) -> None:
        while True:
            item = self.q.get()
            try:
                self._send(*item)
            except Exception as e:           # one bad send never stops the next
                print(f"[relay] push failed: {e}")
            finally:
                self.q.task_done()

    def drain(self) -> None:
        """Wait until everything queued has been sent (tests, and a clean shutdown)."""
        self.q.join()
