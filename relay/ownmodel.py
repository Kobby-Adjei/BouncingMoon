"""Your own model server: any OpenAI-compatible chat endpoint a person runs or rents (vLLM, Ollama or LM Studio behind a
public tunnel, a llama.cpp server, Groq, Together, Fireworks…), so the agents BouncingMoon runs can work on open-weight
models the researcher hosts themselves, like they work on OpenAI's or OpenRouter's.

The person gives a base address (https://my-box.example.com/v1), a key when the server wants one, and picks a model
from what the server lists. Both are theirs, sealed in the vault as one secret, one slot per server (ai-own, then ai-own-2 … ai-own-8);
Keys shows each host, never the key. An agent on an own server names its slot (its config's "server").

The hub runs on someone else's network, so a person must never be able to point it at a private address. Every request
to an own server, the model list, a key check and each model turn alike, goes through PublicTransport:
  - https only, to the host the person saved: no userinfo, query or fragment in the address;
  - the name is looked up as it connects and the socket only ever reaches a public address, checked on the connected
    peer before a byte is sent (literature._connect_public, the guard fetch_url uses), so DNS rebinding can't reach a
    private one;
  - no proxy (the environment's proxies are ignored: a proxy would make the connection past the check), no redirects
    (a 3xx is refused, never followed), a cap on how much an answer may be, and short timeouts on listing.

An own server's model has no known price and no known maker: its turns record their tokens at no cost (unless the
server reports a cost itself, as OpenRouter does), and its company is unknown, so an own-server agent's check never
counts as another company's for the rival gate (providers.company_of).
"""
from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import threading
import time
import urllib.parse
from typing import Optional

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from . import literature

PROVIDER = "own"
VAULT = "ai-own"                 # the first server's slot; more servers get ai-own-2 … ai-own-8
SLOTS = 8                        # model servers one person can keep at once


def slot(n: int) -> str:
    return VAULT if n == 1 else f"{VAULT}-{n}"


def slot_of(x) -> Optional[str]:
    """The vault slot a name points to: its Keys row (own, own-2) or the slot itself (ai-own, ai-own-2); None for anything else."""
    if not isinstance(x, str):
        return None
    m = re.fullmatch(r"(?:ai-)?own(?:-([2-8]))?", x.strip())
    return slot(int(m.group(1) or 1)) if m else None


def row_id(name: str) -> str:
    """A slot's row in Keys: own, own-2 …"""
    return name.replace("ai-", "", 1)


def saved(vault, me: str) -> list:
    """[(slot, host)] of the person's saved model servers, in slot order."""
    st = vault.states(me)
    return [(slot(n), (st[slot(n)].get("hosts") or [None])[0]) for n in range(1, SLOTS + 1) if slot(n) in st]
URL_MAX = 300
KEY_MIN, KEY_MAX = 8, 400        # a key shorter than 8 couldn't be reliably taken out of what the server says back
BODY_MAX = 16 * 2 ** 20          # bytes of one answer from the server
CONNECT_TIMEOUT = 5.0            # seconds to connect and finish the TLS handshake (Stop can't cut these short)
LIST_TIMEOUT = 10.0             # seconds to list the server's models (also the key check)
STEP_TIMEOUT = 600.0             # seconds for one model turn: a model on a small box can be slow
MODELS_MAX = 300                 # model ids kept from one listing
PRIVATE = "That address leads to a private network, so BouncingMoon won't call it."


class OwnError(Exception):
    """Something the person can fix; the words never carry the key."""


# ---------------------------------------------------------------- the address and the secret
def _resolve(host, port):
    return socket.getaddrinfo(host, port)


def clean_url(raw) -> tuple:
    """(base url, host) of an address a person gave, or OwnError saying why it can't be used. https only, a public host,
    nothing that could carry a credential (user:pass@, ?query, #fragment)."""
    url = str(raw or "").strip()
    if not url:
        raise OwnError("Paste your server's address, like https://my-box.example.com/v1.")
    if len(url) > URL_MAX or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise OwnError(f"Paste the address on one line, up to {URL_MAX} characters.")
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        raise OwnError("That isn't an address BouncingMoon can read. Paste it like https://my-box.example.com/v1.") from None
    if u.scheme.lower() != "https":
        raise OwnError("Use an https address. For a server on your own computer, put it behind an https tunnel first.")
    if u.username is not None or u.password is not None or "@" in u.netloc:
        raise OwnError("Leave the name and password out of the address: put the key in the key field.")
    if u.query or u.fragment or "?" in url or "#" in url:
        raise OwnError("Leave the ? and # parts out of the address: put the key in the key field.")
    host = (u.hostname or "").lower().rstrip(".")
    if not host:
        raise OwnError("The address has no host name.")
    if not literature.public(host, _resolve):
        raise OwnError(PRIVATE + " Use the server's public https address.")
    netloc = f"[{host}]" if ":" in host else host
    if port and port != 443:
        netloc += f":{port}"
    path = (u.path or "").rstrip("/")
    return f"https://{netloc}{path}", host


def pack(url: str, key: str) -> str:
    """The one secret the vault keeps for an own server: its address and its key together."""
    return json.dumps({"url": url, "key": key or ""}, separators=(",", ":"))


def unpack(secret: Optional[str]) -> tuple:
    try:
        d = json.loads(secret or "")
        return str(d["url"]), str(d.get("key") or "")
    except (ValueError, TypeError, KeyError):
        raise OwnError("Your own model server's saved details can't be read. Add it again in Keys.") from None


def host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


# ---------------------------------------------------------------- the transport: public peers only, no redirects
def hx():
    """The HTTP library the installed openai SDK takes: httpx2 from openai 3 on, httpx before."""
    import openai
    if hasattr(openai, "DefaultHttpx2Client"):
        import httpx2
        return httpx2
    import httpx
    return httpx


def ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


DROP = {b"content-length", b"transfer-encoding", b"content-encoding", b"connection", b"keep-alive"}


def _lookup(host: str, port: int, deadline: float, abort) -> list:
    """getaddrinfo, given until `deadline` and stopped by `abort`: a resolver that hangs can't hold a turn past either."""
    box, done = {}, threading.Event()

    def run():
        try:
            box["infos"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as e:
            box["err"] = e
        finally:
            done.set()
    threading.Thread(target=run, daemon=True, name="relay-own-dns").start()
    while not done.wait(0.05):
        if abort.is_set() or time.monotonic() >= deadline:
            raise socket.timeout("Looking the name up took too long.")
    if "err" in box:
        raise literature.FetchError(f"Couldn't find {host}: {box['err']}")
    return box["infos"]


class _OwnHTTPS(http.client.HTTPSConnection):
    """The name looked up, TCP and TLS, all within one allowance ending at `deadline`; only public peers (checked on the
    socket itself, so a second answer from DNS can't lead elsewhere); nothing at all once `abort` is set."""

    def __init__(self, host, port, *, deadline: float, abort, context):
        super().__init__(host, port, timeout=max(0.05, deadline - time.monotonic()), context=context)
        self._deadline, self._abort = deadline, abort

    def _left(self) -> float:
        left = self._deadline - time.monotonic()
        if left <= 0 or self._abort.is_set():
            raise socket.timeout("Connecting took too long.")
        return left

    def connect(self):
        ok = [i for i in _lookup(self.host, self.port, self._deadline, self._abort) if literature.public_ip(i[4][0])]
        if not ok:
            raise literature.FetchError("That address leads to a private network, so BouncingMoon won't open it.")
        last = None
        for fam, _, proto, _, addr in ok:
            sock = socket.socket(fam, socket.SOCK_STREAM, proto)
            try:
                sock.settimeout(self._left())
                sock.connect(addr)
                literature._peer_is_public(sock)
                sock.settimeout(self._left())         # the TLS handshake within what's left
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except literature.FetchError:
                sock.close()
                raise
            except OSError as e:
                sock.close()
                last = e
                if isinstance(e, socket.timeout):
                    break
        raise last or socket.timeout("Connecting took too long.")


def _make_transport_class(h):
    class PublicTransport(h.BaseTransport):
        """One request, one connection, made by http.client on a socket literature._connect_public opened: the peer is
        public or nothing is sent. No pool, no proxy, no redirects, at most BODY_MAX bytes back. The request's read timeout
        is a wall-clock deadline for the whole exchange, not only for silence: a server that trickles bytes is cut off
        when it passes, and so is one whose task was stopped (`abort`, set by OwnChat while its turn runs)."""

        def __init__(self):
            self.abort = threading.Event()

        def handle_request(self, request):
            u = request.url
            if u.scheme != "https":
                raise h.ConnectError("BouncingMoon calls your server over https only.", request=request)
            host = u.host
            t = (request.extensions or {}).get("timeout") or {}
            timeout = t.get("read") or t.get("connect") or LIST_TIMEOUT
            # the name, connecting and the TLS handshake get their own short allowance (Stop ends it too): the watchdog has
            # no socket to shut until then
            conn = _OwnHTTPS(host, u.port or 443, deadline=time.monotonic() + min(CONNECT_TIMEOUT, timeout), abort=self.abort,
                             context=ssl_context())
            finished, cut, held = threading.Event(), [], []    # held: the socket (http.client lets go of it mid-answer)

            def watch():                              # the deadline and Stop: shut the socket, so a blocked read ends now
                end = time.monotonic() + timeout
                while not finished.is_set():
                    left = end - time.monotonic()
                    if left <= 0 or self.abort.is_set():
                        cut.append("stopped" if self.abort.is_set() else "late")
                        for s in held or ([conn.sock] if conn.sock is not None else []):
                            try:
                                s.shutdown(socket.SHUT_RDWR)
                            except (OSError, ValueError):
                                pass
                        return
                    finished.wait(min(left, 0.25))
            threading.Thread(target=watch, daemon=True, name="relay-own-deadline").start()
            try:
                out = self._exchange(h, request, conn, u, held, self.abort)
                if cut:                               # the socket was shut mid-answer: what came is cut short, not an answer
                    raise TimeoutError()
                return out
            except Exception as e:
                if cut or self.abort.is_set():
                    why = "The task was stopped." if self.abort.is_set() or cut[0] == "stopped" else \
                        f"Your server didn't finish within {timeout:.0f} seconds."
                    raise h.ReadTimeout(why, request=request) from None
                if isinstance(e, (socket.timeout, TimeoutError)):
                    raise h.ReadTimeout("Your server didn't answer in time.", request=request) from None
                if isinstance(e, literature.FetchError):      # a private peer, or a name that isn't found
                    why = PRIVATE if "private network" in str(e) else "Couldn't find your server's name."
                    raise h.ConnectError(why, request=request) from None
                if isinstance(e, (OSError, http.client.HTTPException)):
                    raise h.ConnectError(f"Couldn't reach your server ({type(e).__name__}).", request=request) from None
                raise
            finally:
                finished.set()
                conn.close()

        @staticmethod
        def _exchange(h, request, conn, u, held, abort):
            body = request.read()
            conn.connect()                            # name, TCP and TLS, within CONNECT_TIMEOUT
            held.append(conn.sock)
            if abort.is_set():                        # stopped while connecting: nothing is sent
                raise TimeoutError()
            remaining = (request.extensions or {}).get("timeout", {}).get("read") or LIST_TIMEOUT
            conn.sock.settimeout(remaining)           # then the request's own allowance (the watchdog holds the total)
            path = u.raw_path.decode("ascii") if isinstance(u.raw_path, bytes) else str(u.raw_path)
            conn.putrequest(request.method, path or "/", skip_host=True, skip_accept_encoding=True)
            for k, v in request.headers.raw:
                if k.lower() in (b"accept-encoding", b"connection"):
                    continue
                conn.putheader(k.decode("latin-1"), v.decode("latin-1"))
            conn.putheader("Accept-Encoding", "identity")
            conn.putheader("Connection", "close")
            conn.endheaders(body or None)
            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise h.ConnectError(f"Your server answered with a redirect ({resp.status}); BouncingMoon doesn't "
                                     "follow those. Save the address it points to instead.", request=request)
            data = resp.read(BODY_MAX + 1)
            if len(data) > BODY_MAX:
                raise h.ReadError(f"Your server's answer was over {BODY_MAX // 2 ** 20} MB.", request=request)
            headers = [(k, v) for k, v in resp.getheaders() if k.lower().encode("latin-1") not in DROP]
            return h.Response(resp.status, headers=headers, content=data, request=request)

    return PublicTransport


_CLASSES: dict = {}


def transport():
    """A fresh transport for one client. Tests swap this for a fake server; nothing else does."""
    h = hx()
    if h not in _CLASSES:
        _CLASSES[h] = _make_transport_class(h)
    return _CLASSES[h]()


def client(secret: str, timeout: float, retries: int, abort: Optional[threading.Event] = None):
    """An openai SDK client for the own server in `secret`, every request through the public-only transport. `timeout`
    is each request's whole wall-clock allowance; `abort`, when set, cuts the request short (Stop)."""
    import openai
    url, key = unpack(secret)
    h = hx()
    tr = transport()
    if abort is not None:
        tr.abort = abort
    http = h.Client(transport=tr, trust_env=False, follow_redirects=False,
                    timeout=h.Timeout(timeout, connect=min(10.0, timeout)))
    return openai.OpenAI(api_key=key or "none", base_url=url, max_retries=retries, timeout=timeout, http_client=http)


def list_models(secret: str) -> list:
    """The model ids the server lists, or HostedError in plain words (never the key)."""
    import openai
    from .hosted import HostedError
    from .vault import scrub
    try:
        url, _ = unpack(secret)
        clean_url(url)                                # checked again: a name can point somewhere else since it was saved
        host = host_of(url)
    except OwnError as e:
        raise HostedError(str(e)) from None
    try:
        ids = [getattr(m, "id", None) for m in client(secret, LIST_TIMEOUT, 0).models.list()]
    except openai.AuthenticationError:
        raise HostedError(f"{host} didn't accept that key.") from None
    except openai.PermissionDeniedError:
        raise HostedError(f"{host} refused the key for its model list.") from None
    except openai.NotFoundError:
        raise HostedError(f"{host} has no model list at that address. Use the address that ends in /v1.") from None
    except openai.APITimeoutError:
        raise HostedError(f"{host} didn't answer within {LIST_TIMEOUT:.0f} seconds. Try again in a moment.") from None
    except openai.APIConnectionError as e:
        why = str(e.__cause__ or "")
        if PRIVATE in why:
            raise HostedError(PRIVATE) from None
        if "redirect" in why:
            raise HostedError(f"{host} answered with a redirect. Save the address it points to instead.") from None
        raise HostedError(f"Couldn't reach {host}. Check the address and that the server is on, then try again.") from None
    except Exception as e:                            # its own words may echo the key: only their kind
        raise HostedError(scrub(f"{host} couldn't list its models ({type(e).__name__}). Is it OpenAI-compatible?", secret)) from None
    out = []
    for i in ids:
        if isinstance(i, str) and 0 < len(i) <= 160 and i.isprintable() and not any(ch.isspace() for ch in i) and i not in out \
                and scrub(i, secret) == i:            # an id that repeats the key is never kept, shown or used
            out.append(i)
    if not out:
        raise HostedError(f"{host} lists no models.")
    return out[:MODELS_MAX]


# ---------------------------------------------------------------- saving it
def body_in(body) -> tuple:
    """(url, key) from {"url": "…", "key": "…"}. Checked here rather than by a model, so that a refusal never repeats
    what was sent (FastAPI's own validation errors echo the value back)."""
    if not isinstance(body, dict):
        raise HTTPException(422, "Send {\"url\": \"https://…/v1\", \"key\": \"…\"}; the key is optional.")
    url, key = body.get("url"), body.get("key")
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(422, "Send the server's address as url.")
    if key is None:
        key = ""
    if not isinstance(key, str) or any(ch in key for ch in "\r\n") or not (len(key.strip()) == 0 or KEY_MIN <= len(key.strip()) <= KEY_MAX):
        raise HTTPException(422, f"Send the key on one line, {KEY_MIN} to {KEY_MAX} characters, or leave it out.")
    key = key.strip()
    if key and (not any(ch.isalpha() for ch in key) or _number(key)):
        # a key that reads as a number (digits, 1e10, inf) could come back as one, which no text scrub catches
        raise HTTPException(422, "A key needs letters, not a number. Make a new one on your server, or leave it out.")
    if key and json.dumps(key)[1:-1] != key:
        # a quote, a backslash, a control or non-ASCII character comes back escaped in JSON, a form the scrub can't see
        raise HTTPException(422, "A key can't contain quotes, backslashes or non-ASCII characters. Make a new one on your server, "
                                 "or leave it out.")
    return url, key


def _number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def save(hosted, me: str, raw_url: str, key: str, server: Optional[str] = None) -> dict:
    """Check the address and the key by listing the server's models, then seal both in the vault: in the slot `server`
    names (replacing what's there), else the slot already holding this host, else the first free one."""
    from .hosted import HostedError
    from .vault import VaultError, scrub
    try:
        url, host = clean_url(raw_url)
    except OwnError as e:
        raise HostedError(str(e)) from None
    have = saved(hosted.hub.vault, me)
    if server is not None:
        name = slot_of(server)
        if not name:
            raise HostedError("server: own, or own-2 to own-8.")
    else:
        name = next((n for n, h in have if h == host), None) or next(
            (slot(i) for i in range(1, SLOTS + 1) if slot(i) not in {n for n, _ in have}), None)
        if not name:
            raise HostedError(f"You have {SLOTS} model servers. Remove one in Keys to add another.")
    secret = pack(url, key)
    try:
        models = hosted.chat(PROVIDER).models(secret)
    except HostedError as e:
        raise HostedError(scrub(str(e), secret)) from None
    except Exception as e:
        raise HostedError(f"Couldn't check {host} ({type(e).__name__}). Try again in a moment.") from None
    try:
        hosted.hub.vault.save_ai_key(me, name, host, secret, hint=None)
    except VaultError as e:
        raise HostedError(str(e)) from None
    return {"provider": PROVIDER, "saved": True, "host": host, "server": row_id(name), "models": list(models)[:MODELS_MAX]}


def mount(app, hub, hosted) -> None:
    auth = hub.auth

    @app.post("/hosted/own")
    async def save_own(request: Request, me: dict = Depends(auth)):
        if me["role"] != "human":
            raise HTTPException(403, "A person adds their own model server.")
        try:
            body = await request.json()
        except Exception:
            body = None
        url, key = body_in(body)
        server = body.get("server")
        from .hosted import HostedError

        def go():
            try:
                return save(hosted, me["handle"], url, key, server if server not in (None, "") else None)
            except HostedError as e:
                raise HTTPException(400, str(e)) from None
        return await run_in_threadpool(go)
