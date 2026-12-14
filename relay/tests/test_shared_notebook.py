"""A shared lab reads like a research notebook: each step's findings with their checks and the code they ran,
where code really runs, and the lab's activity folded away at the bottom. The app opens on Labs, and a hub's
owner can give every lab cloud compute without anyone making a Modal account."""
import pathlib

from relay.tests.test_hosted import H, SCRIPT, lab, setup, until  # noqa: F401  (lab is a fixture)

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"


def test_a_shared_lab_shows_its_findings_checks_and_code(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    lid = labx["id"]
    c.post("/cloud/key", headers=H(kobby), json={"token_id": "ak-1", "token_secret": "as-2"})
    c.put(f"/labs/{lid}", headers=H(kobby), json={"runtime": "cloud"})
    assert c.post("/hosted/keys", headers=H(kobby), json={"provider": "openai", "key": "sk-openai-test-123"}).json()["saved"]
    c.post("/hosted/agents", headers=H(kobby), json={"provider": "openai", "name": "gpt"})
    c.post(f"/labs/{lid}/members", headers=H(kobby), json={"handle": "gpt", "role": "fact-checker"})
    SCRIPT["claude"] = [{"calls": [("r", "run_code", {"code": "print('spread', round(42.0 - 40.6, 1))"})]},
                        {"calls": [("f", "finish_task", {"result": "No gain at 1B: the gain (0.3) is inside the seed spread (1.4)."})]}]
    n = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "claude", "what": "Measure the seed spread."}).json()["task"]["id"]
    until(lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done")
    SCRIPT["gpt"] = [{"calls": [("v", "finish_task", {"result": "The numbers match the run.", "verdict": "holds"})]}]
    k = c.post(f"/labs/{lid}/tasks", headers=H(kobby), json={"to": "fact-checker", "what": "Check it.", "checks": n}).json()["task"]["id"]
    until(lambda: c.get(f"/tasks/{k}", headers=H(kobby)).json()["status"] == "done")
    token = c.post(f"/labs/{lid}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    snap = c.get(f"/l/{token}.json").json()
    plan = snap["findings"][0]
    assert plan["name"] == "Plan" and plan["tasks"][0]["owner"] == "claude"
    assert plan["tasks"][0]["checks"] == [{"by": "gpt", "verdict": "holds"}]
    assert "spread 1.4" in plan["tasks"][0]["code"][0]["output"]
    assert snap["runtime"]["cloud"] is True
    page = c.get(f"/l/{token}").text
    assert "No gain at 1B: the gain (0.3) is inside the seed spread (1.4)." in page and "gpt: holds" in page
    assert "Code runs on fresh cloud machines (Modal)" in page and "own machine" not in page      # where code really runs
    assert "<details><summary><h2>Activity" in page                                              # findings first, the activity folded
    assert page.index("Measure the seed spread") < page.index("<h2>Activity")


def test_report_shares_only_the_current_standalone_report_and_can_be_revoked(lab):
    c, app, kobby = lab
    labx = setup(c, kobby)
    lid = labx["id"]

    def attach_pair(task, md, page):
        ids = []
        for name, text in (("report.md", md), ("report.html", page)):
            f = app.state.files.from_text("kobby", name, text)
            with app.state.store.tx() as cx:
                app.state.labs.attach(cx, lid, "kobby", [f["id"]], task=task)
            ids.append(f["id"])
        while app.state.files.run_once():
            pass
        return ids

    md, page = attach_pair(235, "# Pilot report\n\nSupported result.", "<!doctype html><h1>Old report</h1>")
    private = c.post(f"/labs/{lid}/files", headers=H(kobby), json={"name": "private.csv", "text": "secret dataset"}).json()["id"]
    assert c.post(f"/labs/{lid}/report-share", headers=H(kobby), json={"markdown": md, "html": private}).status_code == 400
    response = c.post(f"/labs/{lid}/report-share", headers=H(kobby), json={"markdown": md, "html": page})
    assert response.status_code == 200
    old_url = response.json()["url"]
    old_token = old_url.rsplit("/", 1)[1]
    served = c.get(f"/r/{old_token}")
    assert served.status_code == 200 and "Old report" in served.text
    assert "secret dataset" not in served.text
    assert "script-src 'none'" in served.headers["content-security-policy"]

    md2, page2 = attach_pair(236, "# Pilot report\n\nUpdated result.", "<!doctype html><h1>Updated report</h1>")
    assert c.get(f"/r/{old_token}").status_code == 404
    current = c.get(f"/labs/{lid}/report-share?markdown={md2}&html={page2}", headers=H(kobby)).json()
    assert current == {"on": False, "url": None}
    new = c.post(f"/labs/{lid}/report-share", headers=H(kobby), json={"markdown": md2, "html": page2})
    new_token = new.json()["url"].rsplit("/", 1)[1]
    assert new_token != old_token and "Updated report" in c.get(f"/r/{new_token}").text
    assert c.delete(f"/labs/{lid}/report-share", headers=H(kobby)).status_code == 200
    assert c.get(f"/r/{new_token}").status_code == 404


def test_the_app_opens_on_a_notebook():
    js = (WEB / "app.js").read_text()
    # no notebook named: the one last open, else the newest, else a blank one with the question first
    assert "LABS.find((l) => l.id === last) || LABS[0]" in js and 'go(pick ? `n/${pick.id}` : "new", true)' in js
    assert 'text: "What do you want to find out?"' in js and 'placeholder: "e.g. Can frontier models tell which of two sounds came first?"' in js
    assert '"data-k": "reader-share"' in js and "/report-share" in js and "only this report" in js


def test_a_hub_owner_can_give_every_lab_cloud_time(lab, monkeypatch):
    c, app, kobby = lab
    cloud = app.state.cloud
    assert not cloud.has_key("kobby")
    monkeypatch.setenv("RELAY_MODAL_TOKEN", "ak-hub:as-hub")
    assert cloud.has_key("kobby") and cloud.token("kobby") == "ak-hub:as-hub"
    labx = setup(c, kobby)
    assert c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runtime": "cloud"}).json()["runtime"]["ready"]


def test_reports_lists_every_notebooks_reports_newest_first_with_title_page_and_share(lab):
    """GET /reports: one row per report per notebook (its latest version), across the notebooks you're in, newest first,
    each with its title, its HTML page and whether its link is shared; nothing from a notebook you aren't in."""
    c, app, kobby = lab
    one = setup(c, kobby)["id"]
    two = c.post("/labs", headers=H(kobby), json={"name": "second", "question": "Does it hold at 7B?"}).json()["id"]

    def attach(lid, task, name, text):
        f = app.state.files.from_text("kobby", name, text)
        with app.state.store.tx() as cx:
            app.state.labs.attach(cx, lid, "kobby", [f["id"]], task=task)
        while app.state.files.run_once():
            pass
        return f["id"]

    attach(one, 300, "report.md", "# First draft\n\nOld.")
    md = attach(one, 301, "report.md", "# Pilot report\n\nSupported result.")
    page = attach(one, 301, "report.html", "<!doctype html><h1>Pilot report</h1>")
    attach(one, 301, "notes.md", "# Not a report")
    other = attach(two, 302, "final-paper.md", "Intro without a heading.")
    assert c.post(f"/labs/{one}/report-share", headers=H(kobby), json={"markdown": md, "html": page}).status_code == 200
    rows = c.get("/reports", headers=H(kobby)).json()
    assert [r["id"] for r in rows] == [other, md]                        # newest first; the older report.md is a version
    first = rows[1]
    assert first["title"] == "Pilot report" and first["notebook"] and first["lab"] == one and first["html"] == page
    assert first["shared"] is True and first["version"] == 2 and first["from"] == "kobby"
    assert rows[0]["title"] is None and rows[0]["html"] is None and rows[0]["shared"] is False and rows[0]["question"] == "Does it hold at 7B?"
    stranger = c.post("/agents", headers=H(kobby), json={"handle": "outsider"}).json()["token"]
    assert c.get("/reports", headers=H(stranger)).json() == []


def _counted_draws(app, monkeypatch):
    """Turn the shared page's kept drawing on (tests run without it) and count each fresh drawing."""
    sharing = app.state.sharing
    sharing.cache = True
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(sharing.hub, "now", lambda: clock["t"])
    drawn = []
    real = sharing.snapshot
    monkeypatch.setattr(sharing, "snapshot", lambda token: drawn.append(token) or real(token))
    return sharing, clock, drawn


def test_a_shared_page_is_served_from_its_kept_drawing_and_redrawn_behind_readers(lab, monkeypatch):
    c, app, kobby = lab
    lid = setup(c, kobby)["id"]
    sharing, clock, drawn = _counted_draws(app, monkeypatch)
    c.post(f"/labs/{lid}/notes", headers=H(kobby), json={"text": "First note, for readers."})
    token = c.post(f"/labs/{lid}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    until(lambda: token in sharing.views and not sharing.drawing)        # drawn when the link is turned on, before any reader
    n = len(drawn)
    first = c.get(f"/l/{token}").text
    assert "First note, for readers." in first and len(drawn) == n         # the first reader didn't wait for a drawing
    assert c.get(f"/l/{token}.json").json()["lab"]["question"] == "Does short-first help?" and len(drawn) == n

    c.post(f"/labs/{lid}/notes", headers=H(kobby), json={"text": "A later note."})
    assert "A later note." not in c.get(f"/l/{token}").text                # still fresh: the kept drawing
    clock["t"] += 301
    assert "A later note." not in c.get(f"/l/{token}").text                # old: served at once, redrawn behind it
    until(lambda: not sharing.drawing and len(drawn) == n + 1)
    assert "A later note." in c.get(f"/l/{token}").text and len(drawn) == n + 1


def test_hiding_a_cell_or_turning_the_link_off_never_reads_an_old_drawing(lab, monkeypatch):
    c, app, kobby = lab
    lid = setup(c, kobby)["id"]
    sharing, clock, drawn = _counted_draws(app, monkeypatch)
    nid = c.post(f"/labs/{lid}/notes", headers=H(kobby), json={"text": "A private aside."}).json()["id"]
    token = c.post(f"/labs/{lid}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    assert "A private aside." in c.get(f"/l/{token}").text
    assert c.post(f"/labs/{lid}/hidden", headers=H(kobby), json={"cell": nid}).status_code == 200
    assert "A private aside." not in c.get(f"/l/{token}").text            # drawn again at once, not served from the kept one
    assert "A private aside." not in c.get(f"/l/{token}.json").text
    c.delete(f"/labs/{lid}/share", headers=H(kobby))
    assert c.get(f"/l/{token}").status_code == 404 and c.get(f"/l/{token}.json").status_code == 404
    assert token not in sharing.views


def test_a_shared_notebook_links_the_report_it_published(lab, monkeypatch):
    c, app, kobby = lab
    lid = setup(c, kobby)["id"]
    sharing, clock, drawn = _counted_draws(app, monkeypatch)
    ids = []
    for name, text in (("paper.md", "# Reading is believing\n\nA wrong caption misleads audio models."),
                       ("paper.html", "<!doctype html><h1>Reading is believing</h1>")):
        f = app.state.files.from_text("kobby", name, text)
        with app.state.store.tx() as cx:
            app.state.labs.attach(cx, lid, "kobby", [f["id"]], task=None)
        ids.append(f["id"])
    while app.state.files.run_once():
        pass
    token = c.post(f"/labs/{lid}/share", headers=H(kobby)).json()["url"].rsplit("/l/", 1)[1]
    assert "Published from this notebook" not in c.get(f"/l/{token}").text
    report = c.post(f"/labs/{lid}/report-share", headers=H(kobby), json={"markdown": ids[0], "html": ids[1]}).json()["url"]
    rtoken = report.rsplit("/r/", 1)[1]
    page = c.get(f"/l/{token}").text                                       # a new report link is never read from the kept drawing
    assert f"<a href='/r/{rtoken}'>Reading is believing</a>" in page and "Published from this notebook" in page
    assert c.get(f"/l/{token}.json").json()["report"] == f"/r/{rtoken}"
    assert "Reading is believing" in c.get(f"/r/{rtoken}").text
    c.delete(f"/labs/{lid}/report-share", headers=H(kobby))
    assert "Published from this notebook" not in c.get(f"/l/{token}").text
