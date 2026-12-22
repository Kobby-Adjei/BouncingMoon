"""Research tools every agent BouncingMoon runs gets, whatever its company: search the scholarly literature and open
any public page or PDF.

Claude searches the web on Anthropic's side; GPT, Gemini and Grok can't, so a fact-checker on one of them could
never open the source it was asked to check. These tools run on the hub instead: `search_papers` asks OpenAlex,
arXiv and Semantic Scholar (no keys needed) and returns each paper's DOI, venue, citations and whether it was
retracted; `fetch_url` reads a page or a PDF as text. Both only ever reach public addresses: every hop of every
redirect is resolved and checked, so an agent can't point the hub at itself or at a private network.
"""
from __future__ import annotations

import hashlib
import html
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from typing import Callable, Optional

UA = "BouncingMoon/1.0 (research lab)"
READ_MAX = 8 * 2 ** 20           # bytes of one page or PDF
TEXT_MAX = 20_000                # characters of a page one fetch_url returns, from `at`
HOPS = 5                         # redirects followed
PAPERS_MAX = 10


class FetchError(Exception):
    """A fetch that didn't work. Its words never carry the hub's OpenAlex key, whatever a server echoed back."""
    def __init__(self, msg: str = "", code: Optional[int] = None, retry_after: Optional[float] = None):
        key = os.environ.get("OPENALEX_API_KEY", "").strip()
        super().__init__(str(msg).replace(key, "[key]") if key else str(msg))
        self.code, self.retry_after = code, retry_after      # the site's status, and how long it asked us to wait (429, 503)


def public(host: str, resolve: Callable = socket.getaddrinfo) -> bool:
    """Every address the name resolves to is a public one (not this machine, not a private network)."""
    h = (host or "").strip("[]").lower()
    if not h or h == "localhost" or h.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        infos = resolve(h, None)
    except OSError:
        return False
    addrs = {i[4][0] for i in infos}
    return bool(addrs) and all(public_ip(a) for a in addrs)


def public_ip(a: str) -> bool:
    """One rule for every check: a global unicast address. Not private, loopback or link-local, not multicast, not
    IPv6 site-local (which Python can also call global), and an IPv4-mapped IPv6 address is judged as the IPv4."""
    try:
        ip = ipaddress.ip_address(str(a).split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast and not getattr(ip, "is_site_local", False)


class _Hop(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):          # each redirect is checked before it's followed (below)
        return None


def _peer_is_public(sock) -> None:
    """The name is looked up again when connecting, and could answer differently (DNS rebinding): what counts is the
    address the socket really reached. Checked before a single byte of the request is sent."""
    ip = sock.getpeername()[0]
    if not public_ip(ip):
        sock.close()
        raise FetchError("That address leads to a private network, so BouncingMoon won't open it.")


def _connect_public(conn) -> None:
    """Look the name up once, keep only public addresses, and connect to one of them: the socket never reaches a private
    address, not even to find out whether a port is open."""
    try:
        infos = socket.getaddrinfo(conn.host, conn.port, type=socket.SOCK_STREAM)
    except OSError as e:
        raise FetchError(f"Couldn't find {conn.host}: {e}") from None
    import time
    t = conn.timeout
    budget = t if isinstance(t, (int, float)) and t > 0 else None
    until = time.monotonic() + budget if budget else None
    ok = [i for i in infos if public_ip(i[4][0])]
    tried, last = False, None
    for k, (fam, kind, proto, _, addr) in enumerate(ok):  # each public answer in turn, as create_connection would
        left = None if until is None else until - time.monotonic()
        if left is not None and left <= 0:
            break
        tried = True
        try:
            sock = socket.socket(fam, kind, proto)
            if left is not None:                          # the last address gets what's left; the others an even share,
                n = len(ok) - k                           # but never under half of it (up to 10 s), so a slow address that
                sock.settimeout(left if n == 1 else max(left / n, min(10.0, left / 2)))   # does answer isn't cut off
            elif t is None or isinstance(t, (int, float)):
                sock.settimeout(t)                        # None blocks, 0 doesn't wait, as asked
            try:
                sock.connect(addr)
            except OSError:
                sock.close()
                raise
        except OSError as e:
            last = e
            continue
        if budget is not None:
            sock.settimeout(conn.timeout)
        conn.sock = sock
        _peer_is_public(conn.sock)
        return
    if tried:
        raise last or OSError(f"Couldn't connect to {conn.host}")
    raise FetchError("That address leads to a private network, so BouncingMoon won't open it.")


class _PublicHTTP(http.client.HTTPConnection):
    def connect(self):
        _connect_public(self)


class _PublicHTTPS(http.client.HTTPSConnection):
    def connect(self):
        _connect_public(self)                         # the plain connection first: checked before the TLS handshake
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


class _PublicHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PublicHTTP, req)


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PublicHTTPS, req, context=self._context)


def public_opener(redirects) -> urllib.request.OpenerDirector:
    """An opener that speaks only http and https, never through a proxy (a proxy would make the connection itself,
    past the address check), with every socket checked as it connects. `redirects` decides what a 3xx does."""
    o = urllib.request.OpenerDirector()
    for hd in (urllib.request.UnknownHandler(), urllib.request.HTTPDefaultErrorHandler(), redirects(),
               urllib.request.HTTPErrorProcessor(), _PublicHandler(), _PublicHTTPSHandler()):
        o.add_handler(hd)
    return o


def openalex_url(url: str) -> str:
    """OpenAlex with the hub's own key and contact, when they're set (OPENALEX_API_KEY, RELAY_CONTACT_EMAIL): without a
    key OpenAlex allows about 100 searches a day from one address, shared by everyone on this hub."""
    extra = {k: v for k, v in (("api_key", os.environ.get("OPENALEX_API_KEY", "").strip()),
                               ("mailto", os.environ.get("RELAY_CONTACT_EMAIL", "").strip())) if v}
    return url + ("&" if "?" in url else "?") + urllib.parse.urlencode(extra) if extra else url


def host_ok(host: str, hosts) -> bool:
    """Is `host` on the list? An entry like ".hf.co" allows any name under it; any other entry is one exact name."""
    h = (host or "").strip("[]").lower().rstrip(".")
    return any(h == e or (e.startswith(".") and h.endswith(e)) for e in (str(x).lower() for x in hosts))


def origin(u) -> tuple:
    """(scheme, host, port) of a parsed address: what a key is bound to."""
    return (u.scheme, (u.hostname or "").lower().rstrip("."), u.port or {"http": 80, "https": 443}.get(u.scheme))


def no_query(url: str) -> str:
    """An address as it may be recorded: without its query string or fragment (a signed link's signature lives there)
    and without any user name or password in it."""
    try:
        u = urllib.parse.urlparse(str(url or ""))
        host = (u.hostname or "") + (f":{u.port}" if u.port else "")
    except ValueError:
        return ""
    return urllib.parse.urlunparse((u.scheme, host, u.path, "", "", "")) if u.scheme and u.hostname else ""


def _left(deadline: Optional[float]) -> Optional[float]:
    """Seconds left before `deadline` (time.monotonic()), or FetchError once it has passed."""
    if deadline is None:
        return None
    import time
    left = deadline - time.monotonic()
    if left <= 0:
        raise FetchError("It took too long, so BouncingMoon stopped.")
    return left


def _open(url: str, allow_private: bool, resolve: Callable, accept: str, timeout: float, hosts=None, headers=None,
          deadline: Optional[float] = None, agent: Optional[str] = None):
    """The open response of a public http(s) address, after up to HOPS redirects, each checked before it's followed.
    With `hosts`, every hop must be on that list (a source's own servers). `headers` are a credential (a key): they go
    only over https and only to the first address's exact origin (scheme, host and port); a redirect anywhere else is
    refused, not followed. `deadline` (time.monotonic()) bounds every connection. `agent`: a User-Agent to send
    instead of BouncingMoon's own."""
    opener = urllib.request.build_opener(_Hop) if allow_private else public_opener(_Hop)
    home = origin(urllib.parse.urlparse(url))
    if headers and home[0] != "https":
        raise FetchError("A key is only ever sent over https, so BouncingMoon won't open that address with one.")
    for _ in range(HOPS + 1):
        u = urllib.parse.urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise FetchError("Give a full http:// or https:// address.")
        if hosts is not None and not host_ok(u.hostname, hosts):
            raise FetchError(f"{u.hostname} isn't one of the addresses BouncingMoon fetches this source from.")
        if headers and origin(u) != home:
            raise FetchError(f"{home[1]} sent BouncingMoon to another address, where its key doesn't go, so it stopped.")
        if not allow_private and not public(u.hostname, resolve):
            raise FetchError(f"{u.hostname} isn't a public address, so BouncingMoon won't open it.")
        left = _left(deadline)
        req = urllib.request.Request(url, headers={"User-Agent": agent or UA, "Accept": accept, **dict(headers or {})})
        try:
            return opener.open(req, timeout=timeout if left is None else max(0.05, min(timeout, left)))
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            wait = str(e.headers.get("Retry-After") or "").strip() if e.headers else ""
            raise FetchError(f"The site answered {e.code} {e.reason}.", code=e.code,
                             retry_after=float(wait) if wait.isdigit() else None) from None
        except (urllib.error.URLError, OSError) as e:
            raise FetchError(f"Couldn't reach {u.hostname}: {getattr(e, 'reason', e)}") from None
    raise FetchError("Too many redirects.")


CHUNK = 1 << 20                  # bytes read at a time when a download streams to disk


def _stream(r, write, max_bytes: int, deadline: Optional[float], timeout: float, over: Callable) -> tuple:
    """Read an open response a piece at a time into `write`: never past `max_bytes` (`over(n)` says why), never past
    `deadline` (each read gets only the time that's left, so a server that sends a byte now and then can't hold it
    open), and all of what the server promised (Content-Length), not part of it. (bytes, sha256 hex)."""
    said = (r.headers.get("Content-Length") or "").strip()
    if said.isdigit() and int(said) > max_bytes:
        raise FetchError(over(int(said)))
    sock = getattr(getattr(getattr(r, "fp", None), "raw", None), "_sock", None)
    read = getattr(r, "read1", None) or r.read
    h, n = hashlib.sha256(), 0
    while True:
        left = _left(deadline)
        if left is not None and sock is not None:
            try:
                sock.settimeout(max(0.05, min(timeout, left)))
            except OSError:
                pass
        try:
            chunk = read(CHUNK)
        except (TimeoutError, socket.timeout):
            _left(deadline)                           # the time it had ran out: say so
            raise
        if not chunk:
            break
        n += len(chunk)
        if n > max_bytes:
            raise FetchError(over(None))
        h.update(chunk)
        write(chunk)
    if said.isdigit() and n != int(said):
        raise FetchError(f"The download stopped early ({n:,} of the {int(said):,} bytes the server said), so it wasn't kept.")
    return n, h.hexdigest()


def get(url: str, allow_private: bool = False, resolve: Callable = socket.getaddrinfo, accept: str = "*/*",
        timeout: float = 25, max_bytes: int = READ_MAX, hosts=None, headers=None, deadline: Optional[float] = None,
        agent: Optional[str] = None) -> tuple:
    """(final url, content type, bytes) of a public http(s) address, following up to HOPS redirects."""
    r = _open(url, allow_private, resolve, accept, timeout, hosts, headers, deadline, agent)
    buf = bytearray()
    try:
        with r:
            _stream(r, buf.extend, max_bytes, deadline, timeout,
                    lambda n: f"It's over {max_bytes // 2 ** 20} MB, more than BouncingMoon fetches in one go.")
            return r.geturl(), r.headers.get("Content-Type", ""), bytes(buf)
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise FetchError(f"Couldn't read it: {getattr(e, 'reason', e)}") from None


def download(url: str, out, max_bytes: int, allow_private: bool = False, resolve: Callable = socket.getaddrinfo,
             timeout: float = 60, hosts=None, headers=None, seconds: Optional[float] = None, agent: Optional[str] = None) -> tuple:
    """Stream a public http(s) address into the open binary file `out` a chunk at a time (never all of it in memory),
    stopping as soon as it passes `max_bytes`, or `seconds` in all. (final url, content type, bytes written, sha256)."""
    import time
    deadline = time.monotonic() + seconds if seconds else None
    r = _open(url, allow_private, resolve, "*/*", timeout, hosts, headers, deadline, agent)
    over = lambda n: (f"It's {n / 2 ** 20:,.1f} MB, over the {max_bytes / 2 ** 20:,.1f} MB BouncingMoon fetches." if n
                      else f"It's over {max_bytes / 2 ** 20:,.1f} MB, more than BouncingMoon fetches.")
    try:
        with r:
            n, sha = _stream(r, out.write, max_bytes, deadline, timeout, over)
            return r.geturl(), r.headers.get("Content-Type", ""), n, sha
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise FetchError(f"Couldn't read it: {getattr(e, 'reason', e)}") from None


# ---------------------------------------------------------------- a page or a PDF as text
def html_text(raw: str) -> tuple:
    """(title, readable text) of an HTML page: scripts, styles and navigation dropped, paragraphs kept."""
    title = html.unescape((re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S) or [None, ""])[1]).strip()
    body = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header|form)[^>]*>.*?</\1>", " ", raw)
    body = re.sub(r"(?is)<!--.*?-->", " ", body)
    body = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr|section|article|blockquote|pre)>", "\n", body)
    body = re.sub(r"(?i)<li[^>]*>", "\n- ", body)
    body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    lines = [" ".join(l.split()) for l in body.splitlines()]
    text = "\n".join(l for l in lines if l)
    return " ".join(title.split()), re.sub(r"\n{3,}", "\n\n", text)


def pdf_text(data: bytes) -> str:
    """A PDF's text in reading order: plain pdftotext reads a two-column page one column after the other. (-layout, used
    before, keeps the page's look and runs the two columns' lines into each other, so a sentence copied from the paper
    was found in only 19-35% of cases.)"""
    if not shutil.which("pdftotext"):
        raise FetchError("This hub can't read PDFs (pdftotext isn't installed).")
    fd, path = tempfile.mkstemp(suffix=".pdf")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        out = subprocess.run(["pdftotext", "-q", "-enc", "UTF-8", path, "-"], capture_output=True, timeout=60)
        return out.stdout.decode("utf-8", "replace").replace("\f", "\n\n")
    finally:
        os.unlink(path)


def read(url: str, at: int = 0, **kw) -> str:
    """A page or PDF as an agent reads it: where it ended up, its title, and TEXT_MAX characters from `at`."""
    return page_part(*fetch_text(url, **kw), at)


def fetch_text(url: str, **kw) -> tuple:
    """(final url, title, the whole text) of a page or PDF: what the hub keeps as evidence."""
    return fetch_doc(url, **kw)[:3]


def fetch_doc(url: str, **kw) -> tuple:
    """(final url, title, the whole text, the PDF's own bytes or None). A PDF's bytes are kept beside its text, so anyone
    can open the very file a quote was checked against, not only what pdftotext made of it."""
    final, ctype, data = get(url, **kw)
    ctype = ctype.lower()
    if "pdf" in ctype or data[:5] == b"%PDF-":
        return final, "", pdf_text(data), data
    elif "html" in ctype or re.match(rb"\s*<(!doctype|html)", data[:200], re.I):
        title, text = html_text(data.decode("utf-8", "replace"))
    elif ctype.startswith(("text/", "application/json", "application/xml")) or not ctype:
        title, text = "", data.decode("utf-8", "replace")
    else:
        raise FetchError(f"That address is a {ctype.split(';')[0]} file, not a page or a PDF.")
    return final, title, text, None


def page_part(final: str, title: str, text: str, at: int = 0) -> str:
    at = max(0, int(at or 0))
    part = text[at:at + TEXT_MAX]
    more = len(text) - at - len(part)
    head = f"{final}" + (f" · {title}" if title else "") + f" · {len(text):,} characters"
    return head + "\n\n" + (part or "(no text on this page)") + (f"\n\n[{more:,} more characters: fetch_url with at={at + len(part)}]" if more > 0 else "")


def pdf_page(path: str, page: int, width: int = 1100) -> list:
    """One page of a PDF as JPEG bytes (empty if the page doesn't exist or the hub can't render PDFs)."""
    if not shutil.which("pdftoppm") or page < 1:
        return []
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "p")
        subprocess.run(["pdftoppm", "-q", "-jpeg", "-f", str(page), "-l", str(page), "-scale-to", str(width), "-singlefile", path, out],
                       capture_output=True, timeout=60)
        p = out + ".jpg"
        return [open(p, "rb").read()] if os.path.exists(p) else []


# ---------------------------------------------------------------- papers
def _openalex(query: str, year_from: Optional[int], n: int, fetch: Callable) -> list:
    q = {"search": query, "per_page": str(n)}
    if year_from:
        q["filter"] = f"from_publication_date:{int(year_from)}-01-01"
    _, _, data = fetch(openalex_url("https://api.openalex.org/works?" + urllib.parse.urlencode(q)), accept="application/json")
    out = []
    for w in json.loads(data).get("results", []):
        inv = w.get("abstract_inverted_index") or {}
        words = sorted(((i, word) for word, idx in inv.items() for i in idx))
        loc = w.get("primary_location") or {}
        ids = w.get("ids") or {}
        arxiv = next((v.rsplit("/", 1)[-1] for k, v in ids.items() if "arxiv" in k.lower()), None)
        out.append({"title": w.get("title") or w.get("display_name"), "year": w.get("publication_year"),
                    "authors": [a["author"]["display_name"] for a in (w.get("authorships") or [])[:6] if a.get("author")],
                    "type": w.get("type"), "venue": ((loc.get("source") or {}).get("display_name")), "doi": (w.get("doi") or "").replace("https://doi.org/", "") or None,
                    "arxiv_id": arxiv, "url": w.get("doi") or loc.get("landing_page_url") or w.get("id"),
                    "pdf_url": (w.get("open_access") or {}).get("oa_url") or loc.get("pdf_url"),
                    "citation_count": w.get("cited_by_count"), "is_retracted": bool(w.get("is_retracted")),
                    "abstract": " ".join(word for _, word in words)[:1500] or None, "source": "OpenAlex"})
    return out


def _arxiv(query: str, year_from: Optional[int], n: int, fetch: Callable) -> list:
    q = urllib.parse.urlencode({"search_query": f"all:{query}", "max_results": str(n), "sortBy": "relevance"})
    _, _, data = fetch("https://export.arxiv.org/api/query?" + q, accept="application/atom+xml")
    ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
    out = []
    for e in ET.fromstring(data).findall("a:entry", ns):
        year = int((e.findtext("a:published", "", ns) or "0")[:4] or 0) or None
        if year_from and year and year < year_from:
            continue
        aid = (e.findtext("a:id", "", ns) or "").rsplit("/abs/", 1)[-1]
        pdf = next((l.get("href") for l in e.findall("a:link", ns) if l.get("title") == "pdf"), None)
        out.append({"title": " ".join((e.findtext("a:title", "", ns) or "").split()), "year": year,
                    "authors": [a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)][:6],
                    "venue": "arXiv", "doi": e.findtext("x:doi", None, ns), "arxiv_id": aid or None,
                    "url": f"https://arxiv.org/abs/{aid}" if aid else None, "pdf_url": pdf, "citation_count": None,
                    "is_retracted": False, "abstract": " ".join((e.findtext("a:summary", "", ns) or "").split())[:1500] or None,
                    "source": "arXiv"})
    return out


def _semantic(query: str, year_from: Optional[int], n: int, fetch: Callable) -> list:
    q = {"query": query, "limit": str(n), "fields": "title,authors,year,venue,externalIds,url,openAccessPdf,citationCount,abstract"}
    if year_from:
        q["year"] = f"{int(year_from)}-"
    _, _, data = fetch("https://api.semanticscholar.org/graph/v1/paper/search?" + urllib.parse.urlencode(q), accept="application/json")
    out = []
    for p in json.loads(data).get("data", []) or []:
        ext = p.get("externalIds") or {}
        out.append({"title": p.get("title"), "year": p.get("year"), "authors": [a.get("name") for a in (p.get("authors") or [])[:6]],
                    "venue": p.get("venue") or None, "doi": ext.get("DOI"), "arxiv_id": ext.get("ArXiv"), "url": p.get("url"),
                    "pdf_url": (p.get("openAccessPdf") or {}).get("url"), "citation_count": p.get("citationCount"),
                    "is_retracted": False, "abstract": (p.get("abstract") or "")[:1500] or None, "source": "Semantic Scholar"})
    return out


def _europepmc(query: str, year_from: Optional[int], n: int, fetch: Callable) -> list:
    """Europe PMC: PubMed and the life-sciences literature, with abstracts and open-access full text links."""
    q = query + (f" AND PUB_YEAR:[{int(year_from)} TO 3000]" if year_from else "")
    _, _, data = fetch("https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urllib.parse.urlencode(
        {"query": q, "format": "json", "resultType": "core", "pageSize": str(n)}), accept="application/json")
    out = []
    for p in (json.loads(data).get("resultList") or {}).get("result", []):
        urls = [u.get("url") for u in ((p.get("fullTextUrlList") or {}).get("fullTextUrl") or []) if u.get("url")]
        pdf = next((u.get("url") for u in ((p.get("fullTextUrlList") or {}).get("fullTextUrl") or []) if u.get("documentStyle") == "pdf"), None)
        out.append({"title": (p.get("title") or "").rstrip("."), "year": int(p["pubYear"]) if str(p.get("pubYear", "")).isdigit() else None,
                    "authors": [a.get("fullName") for a in ((p.get("authorList") or {}).get("author") or [])[:6] if a.get("fullName")],
                    "venue": (p.get("journalInfo") or {}).get("journal", {}).get("title") or p.get("journalTitle"),
                    "doi": p.get("doi"), "arxiv_id": None, "pmid": p.get("pmid"),
                    "url": f"https://doi.org/{p['doi']}" if p.get("doi") else (urls[0] if urls else None), "pdf_url": pdf,
                    "citation_count": p.get("citedByCount"),
                    "is_retracted": "retracted publication" in [str(t).lower() for t in ((p.get("pubTypeList") or {}).get("pubType") or [])],
                    "abstract": re.sub(r"<[^>]+>", "", p.get("abstractText") or "")[:1500] or None, "source": "Europe PMC"})
    return out


def _key(p: dict) -> str:
    if p.get("doi"):
        return "doi:" + p["doi"].lower()
    if p.get("arxiv_id"):
        return "arxiv:" + re.sub(r"v\d+$", "", p["arxiv_id"].lower())
    return "t:" + re.sub(r"\W+", "", (p.get("title") or "").lower())[:80]


SEARCHED = (("OpenAlex", _openalex), ("arXiv", _arxiv), ("Semantic Scholar", _semantic), ("Europe PMC", _europepmc))   # every source a search asks


def search_papers(query: str, year_from: Optional[int] = None, limit: int = 8, fetch: Optional[Callable] = None) -> tuple:
    """(papers, notes): merged from every source that answered, one entry per paper (by DOI, arXiv id or title),
    a retraction from any source kept. `notes` says which sources failed."""
    fetch = fetch or (lambda u, accept="*/*": get(u, accept=accept))
    n = max(1, min(int(limit or 8), PAPERS_MAX))
    merged, notes = {}, []
    for name, fn in SEARCHED:
        try:
            found = fn(query, year_from, n, fetch)
        except Exception as e:                   # one source down never stops the others
            notes.append(f"{name} didn't answer ({str(e)[:80]})")
            continue
        for p in found:
            k = _key(p)
            if k in merged:
                old = merged[k]
                for f, v in p.items():
                    if old.get(f) in (None, "", []) and v not in (None, "", []):
                        old[f] = v
                old["is_retracted"] = old["is_retracted"] or p["is_retracted"]
                old["sources"] = sorted(set(old["sources"]) | {p["source"]})
            else:
                merged[k] = {**p, "sources": [p["source"]]}
    papers = sorted(merged.values(), key=lambda p: (-len(p["sources"]), -(p.get("citation_count") or 0)))[:n]
    return papers, notes


# ---------------------------------------------------------------- a paper's LaTeX, and its retraction status
TEX_MAX = 8 * 2 ** 20          # characters of LaTeX read from one paper's source, all files together
TAR_MEMBERS = 2000             # entries looked at in one paper's source archive
ARXIV_ID = re.compile(r"^(\d{4}\.\d{4,5}|[a-z\-]+(\.[A-Z]{2})?/\d{7})(v\d+)?$")


def arxiv_source(arxiv_id: str, fetch: Optional[Callable] = None, with_refs: bool = False) -> tuple:
    """(title, text) of an arXiv paper's LaTeX source: the main .tex with its \\input files inlined and comments
    dropped. Lossless where a PDF isn't: equations, tables and numbers as the authors typed them. With `with_refs`,
    (title, text, bbl): the compiled reference list too (the .bbl files), where the paper's citations resolve.""" 
    import gzip, io, tarfile
    aid = arxiv_id.strip().removeprefix("arXiv:").removeprefix("arxiv:")
    aid = re.sub(r"^https?://arxiv\.org/(abs|pdf|e-print)/", "", aid).removesuffix(".pdf")
    if not ARXIV_ID.match(aid):
        raise FetchError("Give an arXiv id, like 2401.00001 or 2401.00001v2.")
    fetch = fetch or (lambda u, accept="*/*", max_bytes=READ_MAX: get(u, accept=accept, max_bytes=max_bytes))
    _, ctype, data = fetch(f"https://arxiv.org/e-print/{aid}", accept="*/*", max_bytes=40 * 2 ** 20)
    files, total, seen = {}, 0, 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
            for m in tar:                              # one member at a time: never the whole list of a huge archive
                seen += 1
                if seen > TAR_MEMBERS:
                    break
                if m.isfile() and m.name.endswith((".tex", ".bbl")) and m.size < 5 * 2 ** 20 and total + m.size <= TEX_MAX:
                    files[m.name] = tar.extractfile(m).read(m.size).decode("utf-8", "replace")
                    total += m.size
    except (tarfile.TarError, EOFError, OSError, zlib.error):
        raw = data
        if data[:2] == b"\x1f\x8b":                  # one gzipped file: unpacked only up to the limit
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            raw = d.decompress(data, TEX_MAX)
        if raw[:5] == b"%PDF-":
            raise FetchError("arXiv has only a PDF for this paper, no LaTeX source: read it with fetch_url.")
        files["main.tex"] = raw[:TEX_MAX].decode("utf-8", "replace")
    main = next((n for n, t in files.items() if "\\documentclass" in t), None) or next(iter(files), None)
    if not main:
        raise FetchError("No LaTeX in this paper's source.")
    strip = lambda t: re.sub(r"(?<!\\)%.*", "", t)
    budget = [TEX_MAX]                                 # what inlining may add in all: repeated \input can't multiply it
    def inline(text: str, depth: int = 0) -> str:
        def sub(m):
            name = m.group(2).strip()
            for cand in (name, name + ".tex"):
                hit = next((n for n in files if n == cand or n.endswith("/" + cand)), None)
                if hit and depth < 8 and budget[0] > len(files[hit]):
                    budget[0] -= len(files[hit])
                    return inline(strip(files[hit]), depth + 1)
            return ""
        return re.sub(r"\\(input|include)\{([^}]+)\}", sub, text)
    text = inline(strip(files[main]))
    title = re.search(r"\\title(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}", text)   # one level of braces inside: \emph{…}
    text = re.sub(r"\n{3,}", "\n\n", text)
    name = " ".join(title.group(1).split()) if title else aid
    if with_refs:
        bbl = "\n".join(t for n, t in files.items() if n.endswith(".bbl"))
        return name, text[:2_000_000], bbl[:2_000_000]
    return name, text[:2_000_000]


def integrity(doi: str, fetch: Optional[Callable] = None) -> dict:
    """Is the paper retracted, corrected, or under an expression of concern? From Crossref's update notices (which
    include Retraction Watch's) and OpenAlex's retraction flag. Sources that don't answer are named, not guessed."""
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi.strip(), flags=re.I).lower()
    if not re.match(r"^10\.\d{4,9}/\S+$", doi):
        raise FetchError("Give a DOI, like 10.1000/xyz123.")
    fetch = fetch or (lambda u, accept="*/*": get(u, accept=accept))
    out = {"doi": doi, "retracted": False, "notices": [], "checked": [], "failed": []}
    try:
        _, _, data = fetch("https://api.crossref.org/works?" + urllib.parse.urlencode({"filter": f"updates:{doi}", "rows": "20"}),
                           accept="application/json")
        for item in (json.loads(data).get("message") or {}).get("items", []):
            for u in item.get("update-to") or []:
                if (u.get("DOI") or "").lower() == doi:
                    kind = (u.get("type") or "update").lower()
                    out["notices"].append({"type": kind, "notice": item.get("DOI"),
                                           "date": "-".join(str(x) for x in ((u.get("updated") or {}).get("date-parts") or [[None]])[0] if x)})
                    out["retracted"] |= "retract" in kind
        out["checked"].append("Crossref")
    except Exception as e:
        out["failed"].append(f"Crossref ({str(e)[:60]})")
    try:
        _, _, data = fetch(openalex_url(f"https://api.openalex.org/works/doi:{urllib.parse.quote(doi)}"), accept="application/json")
        if json.loads(data).get("is_retracted"):
            out["retracted"] = True
            if not any(n["type"].startswith("retract") for n in out["notices"]):
                out["notices"].append({"type": "retraction", "notice": None, "date": None})
        out["checked"].append("OpenAlex")
    except Exception as e:
        out["failed"].append(f"OpenAlex ({str(e)[:60]})")
    return out


def papers_text(papers: list, notes: list) -> str:
    if not papers:
        return "No papers found." + (f" ({'; '.join(notes)})" if notes else "")
    out = []
    for i, p in enumerate(papers, 1):
        who = ", ".join(p["authors"][:3]) + (" et al." if len(p["authors"]) > 3 else "")
        ids = " · ".join(x for x in (f"doi:{p['doi']}" if p.get("doi") else None,
                                      f"arXiv:{p['arxiv_id']}" if p.get("arxiv_id") else None) if x)
        line = [f"{i}. {p['title']} ({p.get('year') or 'n.d.'}). {who}." + (f" {p['venue']}." if p.get("venue") else "")]
        if p["is_retracted"]:
            line.append("   RETRACTED: don't cite it as evidence.")
        line.append(f"   {ids}" + (f" · cited {p['citation_count']:,} times" if p.get("citation_count") is not None else "")
                    + f" · found in {', '.join(p['sources'])}")
        if p.get("url") or p.get("pdf_url"):
            line.append("   " + " · ".join(x for x in (p.get("url"), f"PDF: {p['pdf_url']}" if p.get("pdf_url") else None) if x))
        if p.get("abstract"):
            line.append(f"   Abstract: {p['abstract'][:600]}" + ("…" if len(p["abstract"]) > 600 else ""))
        if p.get("evidence"):
            line.append(f"   Evidence {p['evidence']}: its abstract, to quote in claims (open the full text with fetch_url when you can)")
        out.append("\n".join(line))
    tail = "\n\nOpen a paper with fetch_url (its PDF link when there is one) before you cite what it says."
    return "\n\n".join(out) + (f"\n\n({'; '.join(notes)})" if notes else "") + tail
