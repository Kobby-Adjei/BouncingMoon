"""Regression tests for verified UX/UI walkthrough fixes."""
import re
from pathlib import Path
from fastapi.testclient import TestClient

from relay.hub import create_app

WEB = Path(__file__).resolve().parent.parent / "web"
ADMIN = "admin-test-token"


def test_readonly_shared_page_contrast_spacing_and_no_duplicate_plan(tmp_path):
    c = TestClient(create_app(data_dir=str(tmp_path), admin_token=ADMIN))
    me = c.post("/owner", json={"handle": "neon"}, headers={"Authorization": f"Bearer {ADMIN}"}).json()
    h = {"Authorization": f"Bearer {me['token']}"}
    lab = c.post("/labs", json={"name": "Walkthrough Audit", "question": "Does it hold?", "brief": "Use 5 seeds."}, headers=h).json()
    token = c.post(f"/labs/{lab['id']}/share", headers=h).json()["url"].rsplit("/l/", 1)[1]
    page = c.get(f"/l/{token}").text

    assert "Brief for agents</span> <span class=dim>Every agent in this notebook reads this before it works.</span>" in page
    assert "color:#fff' title='neon'" in page
    assert "<h2>Plan · step" not in page
    assert "Table of contents <span class=s>· step 1 of" in page


def test_app_ux_walkthrough_fixes_stay():
    js = (WEB / "app.js").read_text()
    html = (WEB / "app.html").read_text()

    # Labeled Save/Submit buttons on + Text and + Idea drafts
    assert 'draft-save-text-' in js and '"Add this text"' in js
    assert 'draft-save-idea-' in js

    # No phantom UI references
    assert "Add agent, top right" not in js
    assert "+ Paper opens an arXiv paper" not in js
    assert "Insert › Paper opens an arXiv paper" in js

    # Hosted key sheet: single primary CTA + auto-save inline key
    assert 'class: "btn small", type: "button", "data-k": "inline-key-save"' in js
    assert "if (!p.has_key && inlineKey && inlineKey.value.trim())" in js

    # Confirm it's you has Sign out button when no email/passkey
    assert 'data-k": "stepup-signout"' in js

    # Notifications pinned + daily email disabled without address
    assert 'sheet({ title: "Notifications", yes: null, no: "Done", pinned: true, body })' in js
    assert "const hasAddr = !!prefs.address" in js

    # Delete account disables CTA until handle matches + inline download button
    assert '"Download my data first"' in js
    assert "b.disabled = typed.value.trim().toLowerCase() !== ME.handle" in js

    # Start a subnotebook no duplicate error assignment
    assert 'err.textContent = "Write a question for this subnotebook."' not in js

    # Command palette scrim + scroll lock
    assert 'class: "cmdscrim"' in js
    assert 'document.documentElement.classList.add("cmd-open")' in js
    assert "html.cmd-open { overflow: hidden;" in html and "html.cmd-open body { overflow: clip; }" in html     # held still, sidebar still stuck

    # Where code runs wording & full-width single column
    assert "A run goes to whichever is idle" in js and "A run goes to whichever is free" not in js
    assert ".rtcols:not(:has(.rtdetail)) { grid-template-columns: 1fr; }" in html

    # Costs grammar, Feedback in Help + seg width, Colours label, mobile askfoot
    assert "No code cells or runs yet" in js
    assert 'feedbackSheet("help")' in js
    assert "justify-self: start; width: fit-content;" in html
    assert '["ink", "Text", "Everything else."]' in js
    assert ".askhead > .askfoot { flex: 1 1 100%; max-width: 100%;" in html


def test_a_narrow_window_never_shrinks_a_touch_target_below_44px():
    """Review of #317: sizes set for narrow windows came after the touch block and won on phones (44px became 36px)."""
    html = (Path(__file__).resolve().parents[1] / "web" / "app.html").read_text()
    narrow = html[html.index("@media (max-width: 760px)"):]
    narrow = narrow[:narrow.index("\n}\n")]
    assert not re.search(r"\.menubar button \{[^}]*min-height: (?:[0-3]\d|4[0-3])px", narrow)
    assert not re.search(r"(?m)^\s*\.x \{[^}]*min-(?:height|width): (?:[0-3]\d|4[0-3])px", narrow)
