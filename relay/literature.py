"""Research tools every agent BouncingMoon runs gets, whatever its company: search the scholarly literature and open
any public page or PDF.

Claude searches the web on Anthropic's side; GPT, Gemini and Grok can't, so a fact-checker on one of them could
never open the source it was asked to check. These tools run on the hub instead: `search_papers` asks OpenAlex,
arXiv and Semantic Scholar (no keys needed) and returns each paper's DOI, venue, citations and whether it was
retracted; `fetch_url` reads a page or a PDF as text. Both only ever reach public addresses: every hop of every
redirect is resolved and checked, so an agent can't point the hub at itself or at a private network.
"""
from __future__ import annotations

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
from typing import Callable, Optional

UA = "BouncingMoon/1.0 (research lab)"
READ_MAX = 8 * 2 ** 20           # bytes of one page or PDF
TEXT_MAX = 20_000                # characters of a page one fetch_url returns, from `at`
HOPS = 5                         # redirects followed
PAPERS_MAX = 10


class FetchError(Exception):
    pass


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
    return bool(addrs) and all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)


class _Hop(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):          # each redirect is checked before it's followed (below)
        return None


def _peer_is_public(sock) -> None:
    """The name is looked up again when connecting, and could answer differently (DNS rebinding): what counts is the
    address the socket really reached. Checked before a single byte of the request is sent."""
    ip = sock.getpeername()[0]
    if not ipaddress.ip_address(ip.split("%")[0]).is_global:
        sock.close()
        raise FetchError("That address leads to a private network, so BouncingMoon won't open it.")


class _PublicHTTP(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        _peer_is_public(self.sock)


class _PublicHTTPS(http.client.HTTPSConnection):
    def connect(self):
        http.client.HTTPConnection.connect(self)      # the plain connection first: checked before the TLS handshake
        _peer_is_public(self.sock)
        host = self._tunnel_host or self.host
        self.sock = self._context.wrap_socket(self.sock, server_hostname=host)


class _PublicHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PublicHTTP, req)


class _PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PublicHTTPS, req, context=self._context)


def get(url: str, allow_private: bool = False, resolve: Callable = socket.getaddrinfo, accept: str = "*/*",
        timeout: float = 25) -> tuple:
    """(final url, content type, bytes) of a public http(s) address, following up to HOPS redirects."""
    opener = urllib.request.build_opener(_Hop) if allow_private else urllib.request.build_opener(_Hop, _PublicHandler, _PublicHTTPSHandler)
    for _ in range(HOPS + 1):
        u = urllib.parse.urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise FetchError("Give a full http:// or https:// address.")
        if not allow_private and not public(u.hostname, resolve):
            raise FetchError(f"{u.hostname} isn't a public address, so BouncingMoon won't open it.")
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
        try:
            with opener.open(req, timeout=timeout) as r:
                return r.geturl(), r.headers.get("Content-Type", ""), r.read(READ_MAX)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            raise FetchError(f"The site answered {e.code} {e.reason}.") from None
        except (urllib.error.URLError, OSError) as e:
            raise FetchError(f"Couldn't reach {u.hostname}: {getattr(e, 'reason', e)}") from None
    raise FetchError("Too many redirects.")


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
    if not shutil.which("pdftotext"):
        raise FetchError("This hub can't read PDFs (pdftotext isn't installed).")
    fd, path = tempfile.mkstemp(suffix=".pdf")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        out = subprocess.run(["pdftotext", "-layout", "-q", path, "-"], capture_output=True, timeout=60)
        return out.stdout.decode("utf-8", "replace").replace("\f", "\n\n")
    finally:
        os.unlink(path)


def read(url: str, at: int = 0, **kw) -> str:
    """A page or PDF as an agent reads it: where it ended up, its title, and TEXT_MAX characters from `at`."""
    return page_part(*fetch_text(url, **kw), at)


def fetch_text(url: str, **kw) -> tuple:
    """(final url, title, the whole text) of a page or PDF: what the hub keeps as evidence."""
    final, ctype, data = get(url, **kw)
    ctype = ctype.lower()
    if "pdf" in ctype or data[:5] == b"%PDF-":
        title, text = "", pdf_text(data)
    elif "html" in ctype or re.match(rb"\s*<(!doctype|html)", data[:200], re.I):
        title, text = html_text(data.decode("utf-8", "replace"))
    elif ctype.startswith(("text/", "application/json", "application/xml")) or not ctype:
        title, text = "", data.decode("utf-8", "replace")
    else:
        raise FetchError(f"That address is a {ctype.split(';')[0]} file, not a page or a PDF.")
    return final, title, text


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
    _, _, data = fetch("https://api.openalex.org/works?" + urllib.parse.urlencode(q), accept="application/json")
    out = []
    for w in json.loads(data).get("results", []):
        inv = w.get("abstract_inverted_index") or {}
        words = sorted(((i, word) for word, idx in inv.items() for i in idx))
        loc = w.get("primary_location") or {}
        ids = w.get("ids") or {}
        arxiv = next((v.rsplit("/", 1)[-1] for k, v in ids.items() if "arxiv" in k.lower()), None)
        out.append({"title": w.get("title") or w.get("display_name"), "year": w.get("publication_year"),
                    "authors": [a["author"]["display_name"] for a in (w.get("authorships") or [])[:6] if a.get("author")],
                    "venue": ((loc.get("source") or {}).get("display_name")), "doi": (w.get("doi") or "").replace("https://doi.org/", "") or None,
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


def _key(p: dict) -> str:
    if p.get("doi"):
        return "doi:" + p["doi"].lower()
    if p.get("arxiv_id"):
        return "arxiv:" + re.sub(r"v\d+$", "", p["arxiv_id"].lower())
    return "t:" + re.sub(r"\W+", "", (p.get("title") or "").lower())[:80]


def search_papers(query: str, year_from: Optional[int] = None, limit: int = 8, fetch: Optional[Callable] = None) -> tuple:
    """(papers, notes): merged from every source that answered, one entry per paper (by DOI, arXiv id or title),
    a retraction from any source kept. `notes` says which sources failed."""
    fetch = fetch or (lambda u, accept="*/*": get(u, accept=accept))
    n = max(1, min(int(limit or 8), PAPERS_MAX))
    merged, notes = {}, []
    for name, fn in (("OpenAlex", _openalex), ("arXiv", _arxiv), ("Semantic Scholar", _semantic)):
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
