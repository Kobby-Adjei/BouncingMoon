"""Notifications: the hub signs (VAPID) and encrypts (RFC 8291) each one for the device it goes to. Decrypted here,
independently, the way a phone's browser would. What is sent, and to whom, is in test_needs.py."""
import base64
import hashlib
import hmac
import json
import re
import struct

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand
from fastapi.testclient import TestClient

from relay import push as P
from relay.hub import create_app

ADMIN = "push-admin"
EP = "https://fcm.googleapis.com/fcm/send/device-1"


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def u64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def d64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Phone:
    """A browser's side of a subscription: its key pair and auth secret, and it can read what arrives."""
    def __init__(self, endpoint=EP):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.pub = self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.auth = b"0123456789abcdef"
        self.endpoint = endpoint

    def sub(self):
        return {"endpoint": self.endpoint, "keys": {"p256dh": u64(self.pub), "auth": u64(self.auth)}}

    def read(self, body: bytes) -> dict:
        """RFC 8188 header, RFC 8291 keys: written from the RFCs, not from relay/push.py."""
        salt, rs, idlen = body[:16], struct.unpack(">I", body[16:20])[0], body[20]
        as_pub, ct = body[21:21 + idlen], body[21 + idlen:]
        assert rs == 4096 and idlen == 65
        shared = self.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
        prk_key = hmac.new(self.auth, shared, hashlib.sha256).digest()
        ikm = HKDFExpand(hashes.SHA256(), 32, b"WebPush: info\x00" + self.pub + as_pub).derive(prk_key)
        prk = hmac.new(salt, ikm, hashlib.sha256).digest()
        cek = HKDFExpand(hashes.SHA256(), 16, b"Content-Encoding: aes128gcm\x00").derive(prk)
        nonce = HKDFExpand(hashes.SHA256(), 12, b"Content-Encoding: nonce\x00").derive(prk)
        plain = AESGCM(cek).decrypt(nonce, ct, None)
        assert plain.endswith(b"\x02")                  # the last (and only) record
        return json.loads(plain[:-1])


class PushService:
    """Stands in for Apple/Google/Mozilla: records what it was sent, answers with `status`."""
    def __init__(self):
        self.sent, self.status = [], 201

    def __call__(self, req):
        self.sent.append({"url": req.full_url, "headers": dict(req.header_items()), "body": req.data})
        status = self.status

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        r = R(); r.status = status
        if status >= 400:
            import urllib.error
            raise urllib.error.HTTPError(req.full_url, status, "gone", {}, None)
        return r


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_LEGAL_EMAIL", "hello@relay.example")
    svc = PushService()
    app = create_app(data_dir=str(tmp_path), admin_token=ADMIN, push_opener=svc, file_threads=False)
    c = TestClient(app)
    kobby = c.post("/owner", headers=H(ADMIN), json={"handle": "kobby"}).json()["token"]
    claude = c.post("/agents", headers=H(kobby), json={"handle": "claude"}).json()["token"]
    return c, app, svc, {"kobby": kobby, "claude": claude}


def sent(app, svc):
    app.state.pusher.drain()
    return svc.sent


def test_what_arrives_is_readable_only_by_that_device_and_signed_by_the_hub(hub):
    c, app, svc, t = hub
    phone = Phone()
    assert c.post("/push/devices", headers=H(t["kobby"]), json=phone.sub()).status_code == 200
    assert c.post("/push/test", headers=H(t["kobby"])).json() == {"sent": 1}
    [got] = sent(app, svc)
    assert got["url"] == EP
    h = {k.lower(): v for k, v in got["headers"].items()}
    assert h["content-encoding"] == "aes128gcm" and int(h["ttl"]) > 0
    msg = phone.read(got["body"])
    assert msg["title"] == "BouncingMoon" and msg["url"] == "/app" and "need you" in msg["body"]
    assert Phone().key and pytest.raises(Exception, Phone().read, got["body"])     # another device can't read it
    # VAPID: a JWT for the push service's origin, signed with the key /push/key publishes
    t_, k_ = [p.split("=", 1)[1] for p in h["authorization"][len("vapid "):].split(", ")]
    assert k_ == c.get("/push/key").json()["key"]
    head, claims, sig = t_.split(".")
    assert json.loads(d64(claims))["aud"] == "https://fcm.googleapis.com"
    assert json.loads(d64(claims))["sub"] == "mailto:hello@relay.example"
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), d64(k_))
    raw = d64(sig)
    pub.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
               f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


def test_only_real_push_services_and_only_people(hub):
    c, app, svc, t = hub
    bad = Phone("https://169.254.169.254/latest/meta-data")         # the hub won't POST to any address
    assert c.post("/push/devices", headers=H(t["kobby"]), json=bad.sub()).status_code == 400
    assert c.post("/push/devices", headers=H(t["kobby"]), json={**Phone().sub(), "keys": {"p256dh": "x", "auth": "y"}}).status_code == 400
    assert c.post("/push/devices", headers=H(t["claude"]), json=Phone().sub()).status_code == 403
    for ok in ("https://web.push.apple.com/QGuQ", "https://updates.push.services.mozilla.com/wpush/v2/x"):
        assert c.post("/push/devices", headers=H(t["kobby"]), json=Phone(ok).sub()).status_code == 200


def test_the_service_worker_is_served_from_the_root(hub):
    c, *_ = hub
    r = c.get("/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"] and "notificationclick" in r.text and "showNotification" in r.text
    assert "worker-src 'self'" in c.get("/app").headers["content-security-policy"]
    # stamped with the app's version, so a deploy that changes the app replaces the copy kept on phones
    assert "__SHELL_VERSION__" not in r.text and re.search(r'VERSION = "[0-9a-f]{16}"', r.text)
    # what it may keep for offline: never keys, approvals' details or files
    keep = re.search(r"const KEEP = (/.*/);", r.text).group(1)
    assert "keys" not in keep and "media" not in keep and "artifacts" not in keep and "approvals" not in keep
    # kept apart per person, and only when they chose to stay signed in
    assert "X-Relay-Keep" in r.text and "crypto.subtle.digest" in r.text
