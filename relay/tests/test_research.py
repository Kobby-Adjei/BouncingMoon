"""Research tools for every company's agents: papers from three sources merged into one list (retractions kept),
pages and PDFs read safely (never a private address, even through a redirect), plots and PDF pages shown as
pictures, and a lab's memory that finds "short-first ordering" when asked about "ordering short documents"."""
import io
import json
import shutil

import pytest

from relay import hosted as HO
from relay import literature as L
from relay.tests.test_hosted import H, SCRIPT, SEEN, lab, setup, until  # noqa: F401  (lab is a fixture)

OPENALEX = {"results": [
    {"title": "Curriculum by length", "publication_year": 2024, "doi": "https://doi.org/10.1000/len.2024", "cited_by_count": 41,
     "is_retracted": False, "authorships": [{"author": {"display_name": "A. Liu"}}], "ids": {},
     "primary_location": {"source": {"display_name": "ACL"}, "landing_page_url": "https://aclanthology.org/x"},
     "open_access": {"oa_url": None}, "abstract_inverted_index": {"Short": [0], "first": [1], "helps.": [2]}},
    {"title": "A retracted result", "publication_year": 2023, "doi": "https://doi.org/10.1000/bad.2023", "cited_by_count": 3,
     "is_retracted": True, "authorships": [], "ids": {}, "primary_location": {}, "open_access": {}}]}
ARXIV = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry><id>http://arxiv.org/abs/2401.00001v2</id><published>2024-01-02T00:00:00Z</published><title>Curriculum
 by length</title><summary>We test short-first ordering.</summary><author><name>A. Liu</name></author>
<arxiv:doi>10.1000/len.2024</arxiv:doi><link title="pdf" href="https://arxiv.org/pdf/2401.00001v2"/></entry></feed>"""


def fake_fetch(fail=()):
    def fetch(url, accept="*/*"):
        if any(f in url for f in fail):
            raise L.FetchError("down")
        if "openalex" in url:
            return url, "application/json", json.dumps(OPENALEX).encode()
        if "arxiv" in url:
            return url, "application/atom+xml", ARXIV
        return url, "application/json", json.dumps({"data": []}).encode()
    return fetch


def test_papers_from_every_source_become_one_list():
    papers, notes = L.search_papers("short-first ordering", fetch=fake_fetch(fail=("semanticscholar",)))
    assert notes == ["Semantic Scholar didn't answer (down)"]
    first = papers[0]
    assert first["title"] == "Curriculum by length" and first["sources"] == ["OpenAlex", "arXiv"]   # one paper, two sources
    assert first["arxiv_id"] == "2401.00001v2" and first["pdf_url"] == "https://arxiv.org/pdf/2401.00001v2"   # filled from arXiv
    assert first["abstract"] == "Short first helps." and first["venue"] == "ACL"
    text = L.papers_text(papers, notes)
    assert "RETRACTED: don't cite it as evidence." in text and "doi:10.1000/len.2024" in text and "cited 41 times" in text


def test_pages_are_read_and_private_addresses_refused(monkeypatch):
    page = b"<html><head><title>Liu 2024</title><script>evil()</script></head><body><nav>menu</nav><p>Gain within noise at 3B.</p></body></html>"
    monkeypatch.setattr(L, "get", lambda url, **kw: (url, "text/html; charset=utf-8", page))
    out = L.read("https://example.org/liu")
    assert out.startswith("https://example.org/liu · Liu 2024") and "Gain within noise at 3B." in out
    assert "evil" not in out and "menu" not in out
    fake_dns = lambda host, port: [(0, 0, 0, "", ("10.0.0.7", 0))] if host == "inside.example" else [(0, 0, 0, "", ("93.184.216.34", 0))]
    assert not L.public("inside.example", fake_dns) and L.public("example.org", fake_dns)
    assert not L.public("localhost", fake_dns) and not L.public("metadata.internal", fake_dns)
    monkeypatch.undo()
    with pytest.raises(L.FetchError, match="isn't a public address"):
        L.get("http://inside.example/secret", resolve=fake_dns)
    with pytest.raises(L.FetchError, match="isn't a public address"):
        L.get("http://127.0.0.1:9/admin")
    with pytest.raises(L.FetchError, match="http"):
        L.get("file:///etc/passwd")


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="needs poppler")
def test_a_pdf_page_becomes_a_picture(tmp_path):
    from fpdf import FPDF
    pdf = FPDF(); pdf.add_page(); pdf.set_font("helvetica", size=20); pdf.cell(text="Page one"); pdf.add_page(); pdf.cell(text="Page two")
    path = tmp_path / "p.pdf"; pdf.output(str(path))
    pics = L.pdf_page(str(path), 2)
    assert len(pics) == 1 and pics[0][:3] == b"\xff\xd8\xff"            # a JPEG
    assert L.pdf_page(str(path), 9) == []
    assert "Page two" in L.pdf_text(path.read_bytes())


def test_a_gpt_fact_checker_opens_the_source_and_looks_at_the_plot(lab, monkeypatch):
    from PIL import Image
    c, app, kobby = lab
    labx = setup(c, kobby)
    buf = io.BytesIO(); Image.new("RGB", (64, 48), (200, 40, 40)).save(buf, "PNG")
    art = c.post("/artifacts", params={"name": "loss.png", "mime": "image/png"}, content=buf.getvalue(), headers=H(kobby)).json()["id"]
    mid = c.post("/media", headers=H(kobby), json={"artifact": art}).json()["id"]
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "The loss curve.", "media": [mid]})
    app.state.media.run_once()
    monkeypatch.setattr(L, "get", lambda url, **kw: (url, "text/html", b"<p>Table 4: the gain is 0.3, within the seed spread.</p>"))
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "openai", "key": "sk-openai-test-123"}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"})
    c.post(f"/labs/{labx['id']}/members", headers=H(kobby), json={"handle": "gpt", "role": "fact-checker"})
    SCRIPT["gpt"] = [{"calls": [("u", "fetch_url", {"url": "https://arxiv.org/abs/2401.00001"}), ("v", "view_file", {"id": mid}),
                                ("p", "view_file", {"id": "m_elsewhere"})]},
                     {"calls": [("f", "finish_task", {"result": "The source says 0.3, within noise; the plot is flat.", "verdict": "holds"})]}]
    n = c.post(f"/labs/{labx['id']}/tasks", headers=H(kobby), json={"to": "gpt", "what": "Check the claim and the plot."}).json()["task"]["id"]
    t = until(lambda: (lambda x: x if x["status"] in ("done", "stuck") else None)(c.get(f"/tasks/{n}", headers=H(kobby)).json()))
    assert t["status"] == "done", t["result"]
    res = {i: (text, err) for i, text, err in SEEN["gpt"]["results"]}
    assert "within the seed spread" in res["u"][0] and not res["u"][1]
    assert res["v"][0].startswith("Here is loss.png (image") and not res["v"][1]
    assert SEEN["gpt"]["pics"]["v"][0][:3] == b"\xff\xd8\xff"                    # the model got the plot itself, as a JPEG
    assert res["p"][1] and "isn't one of this lab's files" in res["p"][0]
    assert "search_papers" in SEEN["gpt"]["system"] and "fetch_url" in SEEN["gpt"]["system"]
    # the OpenAI-shaped adapter puts pictures in a message of their own, after the tool's answer
    chat = HO.OpenAIChat.__new__(HO.OpenAIChat); chat.messages = []
    chat.results([("v", "Here is loss.png", False)], {"v": [b"\xff\xd8\xffjpeg"]})
    assert chat.messages[0]["role"] == "tool" and chat.messages[1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    claude = HO.ClaudeChat.__new__(HO.ClaudeChat); claude.messages = []
    claude.results([("v", "Here is loss.png", False)], {"v": [b"\xff\xd8\xffjpeg"]})
    block = claude.messages[0]["content"][0]["content"]
    assert block[0]["type"] == "text" and block[1]["type"] == "image" and block[1]["source"]["media_type"] == "image/jpeg"


def test_lab_memory_finds_other_word_forms_and_marks_older_versions(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "We tested ordering of short documents and it helped."})
    labd = app.state.labs.get("kobby", labx["id"])
    found = app.state.memory.search(labd, "orders shorter document")
    assert found["results"] and "ordering of short documents" in found["results"][0]["quote"]     # stems: orders ~ ordering
    v1 = app.state.media.from_text("kobby", "plan.md", "Plan: run three seeds of the order test.")
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "v1", "media": [v1["id"]]})
    v2 = app.state.media.from_text("kobby", "plan.md", "Plan: run five seeds of the order test.")
    c.post("/messages", headers=H(kobby), json={"reply_to": labx["thread"], "text": "v2", "media": [v2["id"]]})
    app.state.media.run_once(); app.state.media.run_once()
    assert app.state.media.get(v2["id"])["prev"] == v1["id"]
    found = app.state.memory.search(labd, "seeds order test plan")
    docs = [r for r in found["results"] if r["kind"] == "document"]
    assert docs[0]["ref"] == v2["id"] and docs[-1]["superseded_by"] == v2["id"]           # the newest first, the old one marked
    from relay.memory import said
    assert f"an older version: {v2['id']} replaces it" in said(found, labd, open_doc="read_file")
