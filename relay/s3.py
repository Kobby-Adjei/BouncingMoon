"""Talking to S3-compatible storage (Cloudflare R2, Backblaze B2, AWS S3) with the standard library only.

Requests are signed with AWS Signature Version 4, as AWS documents it (tests check the worked examples). Each body is
signed with its own sha256, so the storage refuses a body that changed on the way. Used by the off-site backups
(offsite.py) and by the file store (blobstore.py).

Nothing here prints or logs a key, a secret or a signed request: errors carry the status and the storage's error
code only.
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional
from xml.sax.saxutils import escape

EMPTY = hashlib.sha256(b"").hexdigest()
TIMEOUT = 60                     # seconds any one read or write on the connection may wait


def _q(s: str, safe: str = "-_.~") -> str:
    return urllib.parse.quote(s, safe=safe)


def sign(method: str, url: str, key_id: str, secret: str, region: str, payload_hash: str = EMPTY,
         headers: Optional[dict] = None, now: Optional[datetime.datetime] = None) -> dict:
    """The headers that make a request to S3 (or R2, B2) authentic: SigV4, as AWS documents it."""
    u = urllib.parse.urlsplit(url)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    hs = {k.lower(): str(v).strip() for k, v in (headers or {}).items()}
    hs.update({"host": u.netloc, "x-amz-date": stamp, "x-amz-content-sha256": payload_hash})
    names = sorted(hs)
    query = "&".join(f"{_q(k)}={_q(v)}" for k, v in sorted(urllib.parse.parse_qsl(u.query, keep_blank_values=True)))
    request = "\n".join([method, _q(urllib.parse.unquote(u.path or "/"), "/-_.~"), query,
                         "".join(f"{k}:{hs[k]}\n" for k in names), ";".join(names), payload_hash])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(request.encode()).hexdigest()])
    k = ("AWS4" + secret).encode()
    for part in (day, region, "s3", "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    out = {k_: v for k_, v in hs.items() if k_ != "host"}
    out["Authorization"] = f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={';'.join(names)}, Signature={sig}"
    return out


class S3Error(Exception):
    """The storage said no, or didn't answer. `status` is its HTTP status (0: no answer); `code` its own error code."""

    def __init__(self, status: int, code: str = "", words: str = ""):
        self.status, self.code = status, code
        super().__init__(words or (f"The storage answered {status} {code}".strip() if status else "The storage didn't answer"))

    @property
    def refused_key(self) -> bool:
        return self.status in (401, 403) or self.code in ("InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied")

    @property
    def no_bucket(self) -> bool:
        return self.code == "NoSuchBucket"


def _code(body: bytes) -> str:
    m = re.search(rb"<Code>([^<]{1,80})</Code>", body or b"")
    return m.group(1).decode("ascii", "replace") if m else ""


class Bucket:
    """One bucket, by its endpoint (https://<account>.r2.cloudflarestorage.com) and name, path-style.
    `opener(request, timeout)` sends a urllib Request; tests pass a fake one."""

    def __init__(self, endpoint: str, bucket: str, key_id: str, secret: str, region: str = "auto",
                 opener: Optional[Callable] = None, timeout: float = TIMEOUT):
        endpoint = (endpoint or "").strip().rstrip("/")
        if not endpoint.startswith("https://"):
            raise ValueError("the storage's address must start with https://")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,62}", bucket or ""):
            raise ValueError("the bucket's name isn't one S3 accepts")
        self.endpoint, self.name = endpoint, bucket
        self.key_id, self.secret, self.region = key_id, secret, region or "auto"
        self.timeout = timeout
        self._open = opener or (lambda req, timeout: urllib.request.urlopen(req, timeout=timeout))

    def __repr__(self) -> str:                    # never the key or the secret
        return f"Bucket({self.name})"

    def url(self, key: str = "", query: str = "") -> str:
        return f"{self.endpoint}/{self.name}" + (("/" + _q(key, "/-_.~")) if key else "") + (("?" + query) if query else "")

    def request(self, method: str, key: str = "", body: bytes = b"", query: str = "", headers: Optional[dict] = None,
                payload_hash: Optional[str] = None, stream: bool = False):
        """Send one signed request. The answer's bytes, or with `stream` the open answer (the caller closes it).
        Raises S3Error on any refusal or when the storage doesn't answer."""
        url = self.url(key, query)
        h = sign(method, url, self.key_id, self.secret, self.region,
                 payload_hash or hashlib.sha256(body).hexdigest(), headers)
        req = urllib.request.Request(url, data=body if method in ("PUT", "POST") else None, method=method, headers=h)
        try:
            r = self._open(req, self.timeout)
        except urllib.error.HTTPError as e:
            try:
                raw = e.read() if method != "HEAD" else b""
            except Exception:
                raw = b""
            raise S3Error(e.code, _code(raw)) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise S3Error(0, type(e).__name__) from None
        if stream:
            return r
        try:
            with r:
                return r.read() if method != "HEAD" else dict(r.headers.items())
        except OSError as e:
            raise S3Error(0, type(e).__name__) from None

    # ------------------------------------------------------------ objects
    def put(self, key: str, data: bytes, headers: Optional[dict] = None) -> None:
        self.request("PUT", key, data, headers=headers)

    def head(self, key: str) -> Optional[dict]:
        """The object's headers (lower-cased names), or None when there's no such object."""
        try:
            got = self.request("HEAD", key)
        except S3Error as e:
            if e.status == 404:
                return None
            raise
        return {k.lower(): v for k, v in got.items()}

    def get(self, key: str, start: Optional[int] = None, end: Optional[int] = None):
        """The object's bytes from `start` to `end` (inclusive), as an open answer to read in chunks and close."""
        headers = {"Range": f"bytes={start or 0}-{'' if end is None else end}"} if start is not None or end is not None else None
        return self.request("GET", key, headers=headers, stream=True)

    def delete(self, key: str) -> None:
        self.request("DELETE", key)

    def names(self, prefix: str = "") -> list:
        xml = self.request("GET", query=f"list-type=2&prefix={_q(prefix)}").decode("utf-8", "replace")
        return sorted(re.findall(r"<Key>([^<]+)</Key>", xml))

    # ------------------------------------------------------------ big objects, in parts
    def start_parts(self, key: str, headers: Optional[dict] = None) -> str:
        xml = self.request("POST", key, query="uploads=", headers=headers)
        m = re.search(rb"<UploadId>([^<]+)</UploadId>", xml)
        if not m:
            raise S3Error(0, "NoUploadId", "The storage didn't start the upload")
        return m.group(1).decode()

    def put_part(self, key: str, upload: str, n: int, data: bytes) -> str:
        """One part; returns its ETag. The part is signed with its own sha256, so the storage refuses it if it changed."""
        r = self.request("PUT", key, data, query=f"partNumber={n}&uploadId={_q(upload)}", stream=True)
        with r:
            r.read()
            etag = r.headers.get("ETag") or r.headers.get("etag") or ""
        if not etag:
            raise S3Error(0, "NoETag", "The storage didn't confirm a part")
        return etag

    def finish_parts(self, key: str, upload: str, etags: list) -> None:
        body = ("<CompleteMultipartUpload>" + "".join(
            f"<Part><PartNumber>{i}</PartNumber><ETag>{escape(e)}</ETag></Part>" for i, e in enumerate(etags, 1))
            + "</CompleteMultipartUpload>").encode()
        xml = self.request("POST", key, body, query=f"uploadId={_q(upload)}")
        if b"<Error>" in xml:                       # S3 may answer 200 and put the error in the body
            raise S3Error(500, _code(xml))

    def abandon_parts(self, key: str, upload: str) -> None:
        try:
            self.request("DELETE", key, query=f"uploadId={_q(upload)}")
        except S3Error:
            pass
