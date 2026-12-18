"""The notebook's report once it is written: asking its lead for changes, and hearing it read aloud.

Ask for changes. A person in the notebook writes what to change, and may add notes on sentences of the report (each note
keeps the sentence it is about). The lead gets it as a task (purpose 'report', given on from the task that wrote the
report) to revise the same file under the same name, so the revision is the next version and the old one stays
(labs.attach). Sending the report task itself back would not do: its brief asks the lead to propose tables and charts
to the person first, all over again. The request shows in Your questions (questions.py) until the new version lands. One
request at a time: a second waits until the first is answered, or goes on the lead's task as a reply.

Read aloud. The report becomes plain spoken text, part by part, in the order the reader shows it (a heading, a paragraph,
a list item, a quote). Tables, charts and code are announced, never read: "Read the table below." Markdown marks, link
addresses and footnote marks are left out. The hub asks ElevenLabs for the speech with a time for each character, using
the listener's own key from Keys (never the hub's, never another person's; the key never reaches the browser). It is
made once per version of the report: the audio is kept as one of the notebook's files and its timings here, so every
replay, by anyone in the notebook, costs nothing. A new version makes new audio.

Only for people in the notebook (its head and its members), and only for the notebook's own report files.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import urllib.error
import urllib.request
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
-- a person's request for changes to the report: the task it became, the report version it was about, their words and notes
CREATE TABLE IF NOT EXISTS report_asks(task INTEGER PRIMARY KEY, lab TEXT NOT NULL, file TEXT NOT NULL, by TEXT NOT NULL,
  at REAL NOT NULL, text TEXT, notes TEXT);
CREATE INDEX IF NOT EXISTS report_asks_by_lab ON report_asks(lab);
-- one report version read aloud: making (done of total parts), ready (the audio file and each part's timings) or failed
CREATE TABLE IF NOT EXISTS report_audio(file TEXT PRIMARY KEY, lab TEXT NOT NULL, by TEXT NOT NULL, voice TEXT NOT NULL,
  status TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, chars INTEGER NOT NULL DEFAULT 0,
  audio TEXT, parts TEXT, error TEXT, started REAL, made REAL);
"""
log = logging.getLogger("relay.report")

REPORT_RX = re.compile(r"^(final[-_ ]?)?(report|paper|write-?up)[^/]*\.md$", re.I)     # labs.REPORT_RX, the app's REPORT_RX
TEXT_MAX = 4000                # characters of what to change
NOTES_MAX = 30
QUOTE_MAX = 600
NOTE_MAX = 1000

# ---------------------------------------------------------------- ElevenLabs
KEY_KIND = "voice-elevenlabs"  # the person's key, in the vault (keys.KEYS)
API = "https://api.elevenlabs.io"
VOICE = "w1ovTGXs1yF9qRmr8AO9"   # the voice reports are read in (one for everyone, for now)
MODEL = "eleven_multilingual_v2"  # 10,000 characters a request (elevenlabs.io/docs/overview/models)
FORMAT = "mp3_44100_64"           # speech: 64 kbps is plenty, half the bytes of 128
REQUEST_CHARS = 2500              # parts go together up to this many characters a request (well under the model's limit)
MAKING_STALE = 30 * 60            # a "making" older than this was cut off (the hub restarted): it can be asked again

SAY_TABLE = "Read the table below."
SAY_CHART = "See the chart below."
SAY_CODE = "See the code below."
CHART_LANGS = {"show", "chart", "vega", "vega-lite", "vegalite", "mermaid", "plot", "plotly", "graph"}


class ReportError(Exception):
    pass


class VoiceError(Exception):
    """ElevenLabs said no, in plain words (never with the key). code: bad_key, quota, permission, busy, voice, unreachable."""
    def __init__(self, words: str, code: str = ""):
        super().__init__(words)
        self.code = code


def _http(method: str, path: str, key: str, body: Optional[dict] = None, timeout: float = 90) -> dict:
    """One call to ElevenLabs with the person's key. Tests replace this: the hub's tests never call ElevenLabs."""
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "bouncingmoon-hub"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = {}
        try:
            detail = json.loads(e.read().decode("utf-8", "replace")).get("detail") or {}
        except Exception:
            pass
        raise said(e.code, detail if isinstance(detail, dict) else {}) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise VoiceError(f"Couldn't reach ElevenLabs ({type(e).__name__}). Press Listen again in a moment.", "unreachable") from None


def said(status: int, detail: dict) -> VoiceError:
    """ElevenLabs' error in words. Its status codes decide (detail.status), never its messages."""
    code = str(detail.get("status") or detail.get("code") or "")
    if code == "quota_exceeded":
        return VoiceError("Your ElevenLabs account has no characters left this month. Add more at elevenlabs.io, then press Listen again.", "quota")
    if code == "missing_permissions":
        return VoiceError("Your ElevenLabs key isn't allowed to make speech. Give it Text to Speech access at elevenlabs.io, "
                          "or add another key in Keys.", "permission")
    if code in ("voice_not_found", "voice_does_not_exist") or status == 404:
        return VoiceError("ElevenLabs doesn't have the voice reports are read in. Tell whoever runs this hub.", "voice")
    if status == 401 or code in ("invalid_api_key", "invalid_uid"):
        return VoiceError("ElevenLabs didn't accept your key. Check it in Keys, or add a new one.", "bad_key")
    if status == 402 or code in ("payment_required", "subscription_required"):
        return VoiceError("Your ElevenLabs plan doesn't cover this. Check your plan at elevenlabs.io.", "quota")
    if status == 429:
        return VoiceError("ElevenLabs is busy right now. Press Listen again in a minute.", "busy")
    if status == 422 or status == 400:
        return VoiceError("ElevenLabs couldn't read part of the report aloud. Tell whoever runs this hub.", "refused")
    return VoiceError(f"ElevenLabs had a problem (error {status}). Press Listen again in a moment.", "busy")


def check_key(key: str) -> None:
    """ElevenLabs knows the key (it reads its account). A key without the right to read the account still counts: it is a
    real key, and making speech is a different right. Raises datasources.SourceError with why, never with the key."""
    from .datasources import SourceError
    from .vault import scrub
    try:
        _http("GET", "/v1/user", key, timeout=20)
    except VoiceError as e:
        if e.code == "permission":
            return
        if e.code == "bad_key":
            raise SourceError("ElevenLabs didn't take that key. Copy it from elevenlabs.io → Developers → API keys.") from None
        raise SourceError(scrub(str(e), key).replace("Press Listen again", "Try again")) from None


def speak(key: str, text: str, voice: str = VOICE) -> tuple:
    """(mp3 bytes, alignment or None) for this text: the times each character starts and ends, in seconds."""
    got = _http("POST", f"/v1/text-to-speech/{voice}/with-timestamps?output_format={FORMAT}", key, {"text": text, "model_id": MODEL})
    try:
        audio = base64.b64decode(got.get("audio_base64") or "")
    except (ValueError, TypeError):
        audio = b""
    if not audio:
        raise VoiceError("ElevenLabs sent no audio. Press Listen again in a moment.", "busy")
    return audio, got.get("alignment") or got.get("normalized_alignment")


# ---------------------------------------------------------------- the report as spoken text
ITEM = re.compile(r"^\s*([-*]|\d+\.)\s+")
STARTS = re.compile(r"^(#{1,4}\s|```|>|\s*([-*]|\d+\.)\s|\s*\||\s*!\[[^\]]*\]\([^)\s]+\)\s*$)")
FIGURE = re.compile(r"^!\[([^\]]*)\]\(([^)\s]+)\)$")
HEADING = re.compile(r"^(#{1,4})\s+(.*)")


def blocks(text: str) -> list:
    """The report's blocks exactly as the reader draws them (the app's mdNodes): one per node of the page, in order.
    Each is (kind, payload): heading, p, quote (text), list (its items), table, figure, code (its language)."""
    L, out, i = text.replace("\r", "").split("\n"), [], 0
    while i < len(L):
        line = L[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("```"):
            lang = line[3:].strip().lower()
            i += 1
            while i < len(L) and not L[i].startswith("```"):
                i += 1
            i += 1
            out.append(("code", lang))
            continue
        if FIGURE.match(line.strip()):
            out.append(("figure", None))
            i += 1
            continue
        m = HEADING.match(line)
        if m:
            out.append(("heading", m.group(2)))
            i += 1
            continue
        if re.match(r"^\s*\|", line):
            while i < len(L) and re.match(r"^\s*\|", L[i]):
                i += 1
            out.append(("table", None))
            continue
        if ITEM.match(line):
            its = []
            while i < len(L) and ITEM.match(L[i]):
                its.append(ITEM.sub("", L[i], count=1))
                i += 1
            out.append(("list", its))
            continue
        if line.startswith(">"):
            b = []
            while i < len(L) and L[i].startswith(">"):
                b.append(re.sub(r"^>\s?", "", L[i]))
                i += 1
            out.append(("quote", " ".join(b)))
            continue
        b = []
        while i < len(L) and L[i].strip() and (not b or not STARTS.match(L[i])):
            b.append(L[i])
            i += 1
        out.append(("p", " ".join(b)))
    return out


def spoken(s: str) -> str:
    """A line of the report as it is said: its words without Markdown's marks, link addresses or footnote marks."""
    s = re.sub(r"\[\^[^\]]*\]", "", s or "")                       # footnote marks [^1]
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)                 # a link: its words, never its address
    s = re.sub(r"<https?://[^>]+>", "", s)
    s = re.sub(r"\bhttps?://\S+", "", s)
    s = re.sub(r"<[^>]+>", "", s)                                  # any HTML
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"__([^_]+)__", r"\1", s)
    s = re.sub(r"\*([^*\s][^*]*)\*", r"\1", s)
    s = re.sub(r"(?<!\w)_([^_\s][^_]*)_(?!\w)", r"\1", s)
    s = re.sub(r"~~([^~]+)~~", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = s.replace("\\", "")
    return " ".join(s.split())


def narration(text: str) -> list:
    """The parts read aloud, in order: {b: the block's place on the page, i: the list item (or None), kind, text, said}.
    `said`: an announcement in the place of a table, a chart or code (its words aren't on the page)."""
    parts = []
    for b, (kind, x) in enumerate(blocks(text)):
        if kind == "table":
            parts.append({"b": b, "i": None, "kind": "table", "text": SAY_TABLE, "said": True})
        elif kind == "figure":
            parts.append({"b": b, "i": None, "kind": "chart", "text": SAY_CHART, "said": True})
        elif kind == "code":
            chart = x in CHART_LANGS
            parts.append({"b": b, "i": None, "kind": "chart" if chart else "code", "text": SAY_CHART if chart else SAY_CODE, "said": True})
        elif kind == "list":
            for i, item in enumerate(x):
                t = spoken(item)
                if t:
                    parts.append({"b": b, "i": i, "kind": "item", "text": t, "said": False})
        else:
            t = spoken(x)
            if t:
                parts.append({"b": b, "i": None, "kind": kind, "text": t, "said": False})
    # announcements in a row (two tables side by side) are said once each, but never the same words twice running
    out = []
    for p in parts:
        if p["said"] and out and out[-1]["said"] and out[-1]["text"] == p["text"]:
            continue
        out.append(p)
    return out


def pieces(parts: list, limit: int = REQUEST_CHARS) -> list:
    """Each part's text cut into pieces no longer than `limit` (a long paragraph at its sentences): (part, start, text)."""
    out = []
    for n, p in enumerate(parts):
        t = p["text"]
        if len(t) <= limit:
            out.append((n, 0, t))
            continue
        at = 0
        while at < len(t):
            end = min(len(t), at + limit)
            if end < len(t):
                cut = max(t.rfind(". ", at, end), t.rfind("? ", at, end), t.rfind("! ", at, end), t.rfind("; ", at, end))
                end = cut + 2 if cut > at else (t.rfind(" ", at, end) + 1 if t.rfind(" ", at, end) > at else end)
            chunk = t[at:end]
            lead = len(chunk) - len(chunk.lstrip())
            if chunk.strip():
                out.append((n, at + lead, chunk.strip()))
            at = end
    return out


def batches(ps: list, limit: int = REQUEST_CHARS) -> list:
    """Pieces gathered into requests of up to `limit` characters, a blank line between: [(text, [(part, start, offset, len)])]."""
    out, cur, spans = [], "", []
    for n, start, t in ps:
        if cur and len(cur) + 2 + len(t) > limit:
            out.append((cur, spans))
            cur, spans = "", []
        off = len(cur) + (2 if cur else 0)
        cur = (cur + "\n\n" + t) if cur else t
        spans.append((n, start, off, len(t)))
    if cur:
        out.append((cur, spans))
    return out


# MPEG audio: how long an mp3 plays, from its frames (each frame says its own size and holds a fixed number of samples)
_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
_KBPS = {3: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
         2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}


def id3_end(b: bytes) -> int:
    """Where the audio starts: after an ID3v2 tag, if there is one."""
    if len(b) >= 10 and b[:3] == b"ID3":
        return 10 + ((b[6] & 0x7F) << 21 | (b[7] & 0x7F) << 14 | (b[8] & 0x7F) << 7 | (b[9] & 0x7F))
    return 0


def mp3_seconds(b: bytes) -> float:
    """How long an mp3 (layer III) plays, counting its frames; 0 when it has none."""
    i, secs = id3_end(b), 0.0
    while i + 4 <= len(b):
        if b[i] == 0xFF and (b[i + 1] & 0xE0) == 0xE0:
            ver, layer, br, sr, pad = (b[i + 1] >> 3) & 3, (b[i + 1] >> 1) & 3, b[i + 2] >> 4, (b[i + 2] >> 2) & 3, (b[i + 2] >> 1) & 1
            if ver != 1 and layer == 1 and 0 < br < 15 and sr < 3:
                rate, kbps = _RATES[ver][sr], _KBPS[3 if ver == 3 else 2][br]
                size = (144 if ver == 3 else 72) * kbps * 1000 // rate + pad
                if size > 4:
                    secs += (1152 if ver == 3 else 576) / rate
                    i += size
                    continue
        i += 1
    return secs


def timings(text: str, alignment: Optional[dict], seconds: float) -> tuple:
    """(start, end) of each character of `text`, in seconds: ElevenLabs' own times when they line up with the text, else
    spread evenly over how long it plays (the paragraph is still marked; its words may run a little ahead or behind)."""
    a = alignment or {}
    chars, st, en = a.get("characters") or [], a.get("character_start_times_seconds") or [], a.get("character_end_times_seconds") or []
    if len(chars) == len(text) == len(st) == len(en) and text:
        return [float(x) for x in st], [float(x) for x in en]
    n = max(1, len(text))
    step = (seconds or n * 0.06) / n
    return [k * step for k in range(len(text))], [(k + 1) * step for k in range(len(text))]


# ---------------------------------------------------------------- requests
class NoteIn(BaseModel):
    quote: str = Field(min_length=1, max_length=QUOTE_MAX)
    text: str = Field(default="", max_length=NOTE_MAX)


class ChangesIn(BaseModel):
    file: str = Field(min_length=3, max_length=40)
    text: str = Field(default="", max_length=TEXT_MAX)
    notes: list[NoteIn] = Field(default_factory=list, max_length=NOTES_MAX)


class ListenIn(BaseModel):
    file: str = Field(min_length=3, max_length=40)


def _clip(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


class Report:
    def __init__(self, hub):
        """hub: store, now, labs, tasks, files, vault, lab_changed."""
        self.hub = hub
        self._going: set = set()
        self._lock = threading.Lock()
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            # audio that was being made when the hub stopped: nothing is making it now
            c.execute("UPDATE report_audio SET status='failed', error=? WHERE status='making'",
                      ("Making the audio stopped when the hub restarted. Press Listen to make it again.",))

    # ------------------------------------------------------------ who and what
    def _lab(self, c, me: dict, ref):
        if me.get("role") != "human":
            raise ReportError("The report's changes and its reading aloud are for the people in the notebook.")
        lab = self.hub.labs.find(c, me["handle"], ref)
        if me["handle"] != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?",
                                                         (lab["id"], me["handle"])).fetchone():
            raise ReportError("Only people in this notebook can do that: its head adds members.")
        return lab

    def _report(self, c, lab, fid: str):
        r = self.hub.labs.has_file(c, lab["id"], fid)
        if not r or r["revoked"] or not REPORT_RX.match(r["name"] or ""):
            raise ReportError("That isn't one of this notebook's reports.")
        return r

    @staticmethod
    def _made_by(c, lab_id: str, fid: str) -> Optional[int]:
        r = c.execute("SELECT task FROM lab_files WHERE lab=? AND file=? AND task IS NOT NULL ORDER BY id LIMIT 1", (lab_id, fid)).fetchone()
        return r["task"] if r else None

    @staticmethod
    def _lead(c, lab, made_by: Optional[int]) -> Optional[str]:
        """Who revises the report: the notebook's lead, else the agent that wrote it, if still in the notebook."""
        for m in c.execute("SELECT m.handle FROM lab_members m JOIN agents a ON a.handle=m.handle WHERE m.lab=? AND m.role='lead'"
                           " AND a.role!='human' ORDER BY m.joined, m.rowid", (lab["id"],)):
            return m["handle"]
        if made_by:
            t = c.execute("SELECT owner FROM lab_tasks WHERE id=?", (made_by,)).fetchone()
            if t and c.execute("SELECT 1 FROM lab_members m JOIN agents a ON a.handle=m.handle WHERE m.lab=? AND m.handle=? AND a.role!='human'",
                               (lab["id"], t["owner"])).fetchone():
                return t["owner"]
        return None

    def _open_ask(self, c, lab_id: str):
        """The change request still being worked on in this notebook, followed to where its work went (tasks.move)."""
        for a in c.execute("SELECT * FROM report_asks WHERE lab=? ORDER BY task DESC LIMIT 5", (lab_id,)).fetchall():
            t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (a["task"],)).fetchone()
            for _ in range(10):
                if not t or t["status"] != "dropped" or not t["moved_to"]:
                    break
                t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (t["moved_to"],)).fetchone()
            if t and t["status"] in ("waiting", "working", "stuck"):
                return a, t
        return None

    # ------------------------------------------------------------ ask for changes
    def ask_changes(self, me: dict, ref, body: ChangesIn) -> dict:
        hub = self.hub
        words = (body.text or "").strip()
        notes = [{"quote": _clip(n.quote, QUOTE_MAX), "text": " ".join(n.text.split())} for n in body.notes if n.quote.strip()]
        if not words and not notes:
            raise ReportError("Write what to change, or add a note on a sentence of the report.")
        with hub.store.tx() as c:
            lab = self._lab(c, me, ref)
            r = self._report(c, lab, body.file)
            made_by = self._made_by(c, lab["id"], r["id"])
            lead = self._lead(c, lab, made_by)
            if not lead:
                raise ReportError("This notebook has no lead to make the changes. Add an agent as its lead first.")
            going = self._open_ask(c, lab["id"])
            if going:
                raise ReportError(f"{going[1]['owner']} is still making the changes asked for earlier (task {going[1]['id']}). "
                                  "Reply on that task to add to them.")
            name, version = r["name"], r["version"] or 1
            html = re.sub(r"\.md$", ".html", name, flags=re.I)
            has_html = made_by is not None and c.execute(
                "SELECT 1 FROM lab_files f JOIN media m ON m.id=f.file WHERE f.lab=? AND f.task=? AND lower(m.name)=lower(?) AND m.revoked IS NULL",
                (lab["id"], made_by, html)).fetchone()
            said = [words] if words else []
            said += [f"On “{n['quote']}”: {n['text'] or 'change this.'}" for n in notes]
            what = "Changes to the report. " + " ".join(said)
            brief = (f"{me['handle']} asked for changes to the notebook's report, {name} (file {r['id']}, version {version}). Open it "
                     "with read_file. Make exactly these changes and keep the rest as it is. Then finish with the complete revised "
                     f"report in finish_task.files under the same name, {name}, so it becomes version {version + 1} (version {version} "
                     "is kept)" + (f", and the matching {html} too" if has_html else "") + ". Start your result with one short line "
                     "that says what changed.")
            from .tasks import TaskError
            try:
                got = hub.tasks.give(c, me["handle"], lab["id"], lead, what, brief=brief, from_task=made_by)
            except TaskError as e:
                raise ReportError(str(e)) from None
            n = got["task"]["id"]
            c.execute("UPDATE lab_tasks SET purpose='report' WHERE id=?", (n,))
            c.execute("INSERT INTO report_asks(task,lab,file,by,at,text,notes) VALUES (?,?,?,?,?,?,?)",
                      (n, lab["id"], r["id"], me["handle"], hub.now(), words or None, json.dumps(notes) if notes else None))
            hub.lab_changed(c, lab["thread"])
            return {"task": n, "to": lead, "said": f"Sent to {lead}. {name} becomes version {version + 1}, and version {version} stays."}

    # ------------------------------------------------------------ what the report cell shows
    def state(self, me: dict, ref, fid: str) -> dict:
        hub = self.hub
        with hub.store.ro() as c:
            lab = self._lab(c, me, ref)
            r = self._report(c, lab, fid)
            made_by = self._made_by(c, lab["id"], r["id"])
            older, prev, seen = [], r["prev"], {r["id"]}
            while prev and prev not in seen and len(older) < 50:
                seen.add(prev)
                m = c.execute("SELECT m.id, m.name, m.version, m.prev, m.revoked, f.at FROM media m JOIN lab_files f ON f.file=m.id AND f.lab=?"
                              " WHERE m.id=? ORDER BY f.id LIMIT 1", (lab["id"], prev)).fetchone()
                if not m:
                    break
                if not m["revoked"]:
                    older.append({"id": m["id"], "name": m["name"], "version": m["version"] or 1, "time": m["at"]})
                prev = m["prev"]
            changed = None
            if (r["version"] or 1) > 1 and made_by:
                t = c.execute("SELECT summary, result FROM lab_tasks WHERE id=?", (made_by,)).fetchone()
                if t:
                    from .tasks import first_line
                    changed = _clip(t["summary"] or first_line(t["result"] or ""), 240) or None
            going = self._open_ask(c, lab["id"])
            asking = {"task": going[1]["id"], "owner": going[1]["owner"], "status": going[1]["status"], "by": going[0]["by"],
                      "at": going[0]["at"]} if going else None
            a = c.execute("SELECT * FROM report_audio WHERE file=?", (r["id"],)).fetchone()
            lead = self._lead(c, lab, made_by)
        return {"file": r["id"], "name": r["name"], "version": r["version"] or 1, "older": older, "changed": changed,
                "asking": asking, "lead": lead, "listen": self._audio_out(a, me["handle"])}

    def _audio_out(self, a, who: str, parts: bool = False) -> dict:
        has_key = bool(self.hub.vault.held_for(who, KEY_KIND)[0]) if self.hub.vault else False
        if not a:
            return {"status": "none", "key": has_key}
        status = a["status"]
        if status == "making" and self.hub.now() - (a["started"] or 0) > MAKING_STALE:
            status = "failed"
        out = {"status": status, "done": a["done"], "total": a["total"], "chars": a["chars"], "key": has_key,
               "error": a["error"] if status == "failed" else None, "audio": a["audio"] if status == "ready" else None}
        if parts and status == "ready":
            out["parts"] = json.loads(a["parts"] or "[]")
        return out

    # ------------------------------------------------------------ read aloud
    def _text(self, fid: str) -> str:
        r = self.hub.files.row(fid)
        path = self.hub.files.blob(r["artifact"])
        if not path:
            raise ReportError("The report's text isn't on the hub any more.")
        with open(path, "rb") as f:
            return f.read(2_000_000).decode("utf-8", "replace")

    def listen(self, me: dict, ref, fid: str) -> dict:
        """The audio for this version of the report: made already (any member's press made it), being made, or started
        now with this person's own ElevenLabs key."""
        hub = self.hub
        with hub.store.ro() as c:
            lab = self._lab(c, me, ref)
            r = self._report(c, lab, fid)
            a = c.execute("SELECT * FROM report_audio WHERE file=?", (r["id"],)).fetchone()
        if a and (a["status"] == "ready" or (a["status"] == "making" and hub.now() - (a["started"] or 0) <= MAKING_STALE)):
            return self._audio_out(a, me["handle"], parts=True)
        secret, kid = hub.vault.held_for(me["handle"], KEY_KIND)
        if not secret:
            raise ReportError("Add your ElevenLabs key to listen.")
        parts = narration(self._text(r["id"]))
        if not parts:
            raise ReportError("The report has nothing to read aloud.")
        chars = sum(len(t) for _, _, t in pieces(parts))
        with hub.store.tx() as c:
            a = c.execute("SELECT * FROM report_audio WHERE file=?", (r["id"],)).fetchone()
            if a and (a["status"] == "ready" or (a["status"] == "making" and hub.now() - (a["started"] or 0) <= MAKING_STALE)):
                return self._audio_out(a, me["handle"], parts=True)            # someone else's press got there first
            c.execute("INSERT INTO report_audio(file,lab,by,voice,status,done,total,chars,started) VALUES (?,?,?,?,'making',0,?,?,?)"
                      " ON CONFLICT(file) DO UPDATE SET by=excluded.by, voice=excluded.voice, status='making', done=0, total=excluded.total,"
                      " chars=excluded.chars, audio=NULL, parts=NULL, error=NULL, started=excluded.started, made=NULL",
                      (r["id"], lab["id"], me["handle"], VOICE, len(parts), chars, hub.now()))
            a = c.execute("SELECT * FROM report_audio WHERE file=?", (r["id"],)).fetchone()
        threading.Thread(target=self._make, args=(lab["id"], r["id"], r["name"], r["version"] or 1, me["handle"], kid, parts,
                                                  lab["head"]),
                         name="report-audio", daemon=True).start()
        return self._audio_out(a, me["handle"])

    def listen_state(self, me: dict, ref, fid: str) -> dict:
        with self.hub.store.ro() as c:
            lab = self._lab(c, me, ref)
            r = self._report(c, lab, fid)
            a = c.execute("SELECT * FROM report_audio WHERE file=?", (r["id"],)).fetchone()
        return self._audio_out(a, me["handle"], parts=True)

    def _parts_dir(self, fid: str) -> str:
        return os.path.join(self.hub.store.dir, "tts-parts", re.sub(r"[^A-Za-z0-9_-]", "_", fid))

    def _said(self, fid: str, text: str, secret: str):
        """One batch read aloud. A batch ElevenLabs already read for this version (before a later one failed) is kept here
        by its text's hash and used again, so pressing Listen after a failure never pays twice for the same words."""
        folder = self._parts_dir(fid)
        path = os.path.join(folder, hashlib.sha256((VOICE + "\n" + text).encode()).hexdigest() + ".json")
        try:
            with open(path) as f:
                kept = json.load(f)
            return base64.b64decode(kept["mp3"]), kept["alignment"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        mp3, alignment = speak(secret, text)
        try:
            os.makedirs(folder, exist_ok=True)
            with open(path + ".part", "w") as f:
                json.dump({"mp3": base64.b64encode(mp3).decode(), "alignment": alignment}, f)
            os.replace(path + ".part", path)
        except OSError:
            pass                                      # not kept: a retry reads it again, nothing else changes
        return mp3, alignment

    def _make(self, lab_id: str, fid: str, name: str, version: int, who: str, kid: Optional[str], parts: list,
              owner: Optional[str] = None) -> None:
        """`owner`: the notebook's head keeps the audio file, so it stays the notebook's: someone who pressed Listen and
        later left the notebook can't still fetch it as their own file."""
        hub = self.hub
        from .vault import scrub
        secret = None
        owner = owner or who
        try:
            secret, _ = hub.vault.held_for(who, KEY_KIND)
            if not secret:
                raise VoiceError("Your ElevenLabs key was removed. Add it in Keys to listen.", "bad_key")
            audio, at = bytearray(), 0.0
            words: list = [[] for _ in parts]
            for text, spans in batches(pieces(parts)):
                mp3, alignment = self._said(fid, text, secret)
                body = mp3[id3_end(mp3):]                 # one file: each piece's tag would play as noise in the middle
                st, en = timings(text, alignment, mp3_seconds(body))
                secs = mp3_seconds(body) or (max(en) if en else 0.0)
                for n, start, off, ln in spans:
                    for m in re.finditer(r"\S+", text[off:off + ln]):
                        a_, b_ = off + m.start(), off + m.end() - 1
                        words[n].append([round(at + st[a_], 3), round(at + en[b_], 3), start + m.start(), start + m.end()])
                audio += body
                at += secs
                with hub.store.tx() as c:
                    c.execute("UPDATE report_audio SET done=? WHERE file=? AND status='making'", (spans[-1][0] + 1, fid))
            out = []
            for p, w in zip(parts, words):
                out.append({**p, "start": w[0][0] if w else None, "end": w[-1][1] if w else None, "words": [] if p["said"] else w})
            root = re.sub(r"\.md$", "", name, flags=re.I)
            m = hub.files.from_bytes(owner, f"{root}-read-aloud-v{version}.mp3", bytes(audio), "audio/mpeg")
            with hub.store.tx() as c:
                hub.labs.attach(c, lab_id, owner, [m["id"]])
                c.execute("UPDATE report_audio SET status='ready', done=total, audio=?, parts=?, made=?, error=NULL WHERE file=?",
                          (m["id"], json.dumps(out, separators=(",", ":")), hub.now(), fid))
                lab = hub.labs.row(c, lab_id)
                if lab:
                    hub.lab_changed(c, lab["thread"])
            shutil.rmtree(self._parts_dir(fid), ignore_errors=True)   # made: the kept batches aren't needed again
        except VoiceError as e:
            why = scrub(str(e), secret)
            if e.code == "bad_key" and kid:
                try:
                    hub.vault.mark(who, KEY_KIND, why, kid)
                except Exception:
                    pass
            self._failed(fid, why)
        except Exception as e:
            log.exception("making a report's audio failed: %s", type(e).__name__)
            self._failed(fid, "Something went wrong making the audio. Press Listen to try again.")

    def _failed(self, fid: str, why: str) -> None:
        with self.hub.store.tx() as c:
            c.execute("UPDATE report_audio SET status='failed', error=? WHERE file=?", (why[:400], fid))


def mount(app, auth, rep: Report) -> None:
    def run(fn, *a):
        try:
            return fn(*a)
        except ReportError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            if type(e).__name__ in ("LabError", "TaskError", "FileError"):
                raise HTTPException(400, str(e)) from None
            raise

    @app.get("/labs/{lab_id}/report")
    def report_state(lab_id: str, file: str, me: dict = Depends(auth)):
        """The notebook's report, one version: its older versions, what changed in it, changes being made, its audio."""
        return run(rep.state, me, lab_id, file)

    @app.post("/labs/{lab_id}/report/changes")
    def report_changes(lab_id: str, body: ChangesIn, me: dict = Depends(auth)):
        """Ask the lead for changes to the report: your words and notes on its sentences. The revision is its next version."""
        return run(rep.ask_changes, me, lab_id, body)

    @app.post("/labs/{lab_id}/report/listen")
    def report_listen(lab_id: str, body: ListenIn, me: dict = Depends(auth)):
        """Hear this version read aloud: its audio and timings, made once with your own ElevenLabs key."""
        return run(rep.listen, me, lab_id, body.file)

    @app.get("/labs/{lab_id}/report/listen")
    def report_listen_state(lab_id: str, file: str, me: dict = Depends(auth)):
        return run(rep.listen_state, me, lab_id, file)
