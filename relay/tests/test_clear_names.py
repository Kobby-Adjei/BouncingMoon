"""Agent names stand out: wherever an agent's handle or display name appears in running text it is drawn in the agent's
own colour (else its company's), darkened or lightened per theme to 4.5:1, with its small mark, linked to its latest cell.
People's names are bold, in the ink. The app (app.js) and the shared page (readonly.py) work it out the same way."""
import os
import re

from relay import readonly as RO

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


def test_every_agent_colour_reads_at_4_5_to_1_in_both_themes():
    for name, hexc in {**RO.AGENT_COLORS, **RO.TINT}.items():
        for theme, grounds in RO.GROUNDS.items():
            ink = RO.ink_for(hexc, theme)
            for g in grounds:
                assert RO.contrast(ink, g) >= 4.5, (name, theme, ink, g)
    assert RO.ink_for("#1E4F90", "light") == "#1E4F90"                    # dark enough already: left as chosen
    assert RO.ink_for("#1E4F90", "dark") != "#1E4F90"                     # lightened for the dark page
    # the grounds are the page's own: the page, a code cell and a hover, light and dark
    html = open(os.path.join(WEB, "app.html")).read()
    for theme, grounds in RO.GROUNDS.items():
        for g in grounds:
            assert g.lower() in html.lower(), (theme, g)
    js = open(os.path.join(WEB, "app.js")).read()
    assert 'const GROUNDS = { light: ["#FFFFFF", "#F6F7F8", "#F0F3F8"], dark: ["#0F1114", "#171A1F", "#1C2027"] };' in js
    assert 'rgb = rgb.map((v) => theme === "dark" ? v + (255 - v) * 0.08 : v * 0.92);' in js          # the same steps as ink_for


def page():
    nb = {"cells": [{"kind": "task", "id": "t4", "task": 4, "by": "codex-pc", "what": "Plan it", "status": "done"},
                    {"kind": "task", "id": "t9", "task": 9, "by": "codex-pc", "what": "Check it", "status": "done"}],
          "ideas": [], "labels": {}, "lab": {"id": "lab_1", "steps": [], "head": "kobby"},
          "people": {"codex-pc": {"handle": "codex-pc", "name": "Codex", "provider": "codex", "color": "plum"},
                     "claude": {"handle": "claude", "name": "claude", "provider": "claude"},
                     "kobby": {"handle": "kobby", "person": True}}}
    return RO.Page(nb)


def test_names_in_running_text_are_marked():
    pg = page()
    out = pg.names("Codex-pc's plan, checked by Codex and @claude, waits for Kobby. Claude Opus wrote the summary.")
    marks = re.findall(r"<a class=an style='--al:(#[0-9A-F]{6});--ad:(#[0-9A-F]{6})' title='[^']*' href='#c-(\w+)'>(<span[^>]*>.*?</span>)?([^<]+)</a>", out)
    assert [(m[2], m[4]) for m in marks] == [("t9", "Codex-pc"), ("t9", "Codex")]          # any case for a handle with a hyphen; linked to its latest cell
    assert marks[0][0] == RO.ink_for(RO.AGENT_COLORS["plum"], "light") and marks[0][1] == RO.ink_for(RO.AGENT_COLORS["plum"], "dark")
    assert "<span class=an" in out and "@claude</span>" in out                            # no cell yet: marked, not linked
    assert "<b class=pn>Kobby</b>" in out                                                   # a person: bold, in the ink
    assert "Claude Opus" in out and "an'>Claude" not in out                                 # a model's name isn't the agent "claude"
    assert pg.names("the codex-pcs and x.codex-pc.py") == RO.esc("the codex-pcs and x.codex-pc.py")    # never inside a word or a file name

