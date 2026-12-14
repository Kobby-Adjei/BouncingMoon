"""Every page the hub serves draws BouncingMoon's real mark (a solid left half and a dotted right arc), never the old
two-half stand-in, and the shared read-only page never scrolls sideways as a whole: long words and links wrap."""
import pathlib

from relay import readonly

ROOT = pathlib.Path(__file__).resolve().parent.parent
LEFT = "M30 10a22 22 0 0 0 0 44z"
DOTTED_ARC = "M34 10.4a22 22 0 0 1 0 43.2"
STAND_IN = "M38 10a22 22 0 0 1 0 44z"


def test_every_surface_draws_the_real_mark():
    pages = {"readonly.py": readonly.MARK + readonly.example()}
    for name in ("web/app.js", "web/landing.html", "web/terms.html", "web/privacy.html", "web/mark.svg",
                 "web/icon.svg", "tools/og.html"):
        pages[name] = (ROOT / name).read_text()
    for name, text in pages.items():
        assert STAND_IN not in text, f"{name} still draws the stand-in mark"
        if LEFT in text:
            assert DOTTED_ARC in text, f"{name} draws the left half without the dotted arc"
    assert "stroke-dasharray" in readonly.MARK and "opacity" not in readonly.MARK


def test_the_shared_page_wraps_long_text_instead_of_scrolling_sideways():
    css = readonly.PAGE_CSS
    assert ".nb { overflow-wrap: anywhere; }" in css
    assert "grid-template-columns: minmax(0, 1fr)" in css.split(".activity .talk", 1)[1].split("}", 1)[0]
