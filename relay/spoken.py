"""Words for a voice: what a person's app (ChatGPT's or Claude's voice, person_mcp.py) reads aloud as it is.

Plain sentences only. No ids (ex_…, lab_…), no markdown, no links, and numbers rounded the way a person says them.
"""
from __future__ import annotations

import re
from typing import Optional

ID = re.compile(r"\b[a-z]{1,6}_[0-9a-f]{6,}\b|\b(?:rly|rc|roc|f)_[A-Za-z0-9_-]{8,}\b")
LINK = re.compile(r"https?://\S+")
MARKS = re.compile(r"[*_`#>|\[\]{}~]+")
DECIMAL = re.compile(r"(?<![\w.])(-?\d+\.\d+)(?![\w.])")


def round_number(m: re.Match) -> str:
    x = float(m.group(1))
    if abs(x) >= 10:
        return str(round(x))
    if abs(x) >= 1:
        return f"{x:.1f}".rstrip("0").rstrip(".")
    if x == 0:
        return "0"
    return format(float(f"{x:.2g}"), "f").rstrip("0").rstrip(".")      # two significant figures: 0.0123 -> 0.012


def plain(text: Optional[str]) -> str:
    """Text as it should be heard: ids, links and markdown gone, numbers rounded, one line."""
    s = LINK.sub("", str(text or ""))
    s = ID.sub("", s)
    s = MARKS.sub(" ", s)
    s = DECIMAL.sub(round_number, s)
    s = re.sub(r"\(\s*[,;:]?\s*\)", "", s)            # brackets an id was taken out of
    s = re.sub(r"\s+([,.;:!?])", r"\1", " ".join(s.split()))
    return s.strip()


def first_sentence(text: Optional[str], cap: int = 200) -> str:
    """The first whole sentence, at most `cap` characters (cut at a word, never mid-word)."""
    s = plain(text)
    m = re.match(r"(.+?[.!?])(\s|$)", s)
    s = m.group(1) if m else s
    if len(s) > cap:
        s = s[:cap].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return s


def join(items: list) -> str:
    """a, b and c."""
    items = [x for x in items if x]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def sentence(s: str) -> str:
    s = s.strip()
    if not s:
        return ""
    s = s[0].upper() + s[1:]
    return s if s.endswith((".", "!", "?", "…")) else s + "."


def lower_first(s: str) -> str:
    """A title-cased start lowered to sit inside a sentence ("Re-run the test" -> "re-run the test"); "GPU run" stays."""
    return s[0].lower() + s[1:] if len(s) > 1 and s[0].isupper() and s[1].islower() else s


def closed(s: str) -> str:
    """A sentence with its stop, and no second one after a quote that already ends in ?, ! or ."""
    return s if re.search(r"[.!?…]”?$", s) else s + "."


def quoted(s: str) -> str:
    """“A quote”, closed as a sentence."""
    return closed(f"“{s}”")
