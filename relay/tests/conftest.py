"""Shared for every test: the hub sees a disk with room to spare, whatever machine the tests run on (a nearly
full disk on the test machine would otherwise show up as a Health problem in unrelated tests). Tests about
storage set their own."""
import pytest

from relay import files


@pytest.fixture(autouse=True)
def roomy_disk(monkeypatch):
    monkeypatch.setattr(files, "disk", lambda path: (60 << 30, 100 << 30))


@pytest.fixture(autouse=True)
def quiet_background(monkeypatch):
    """Every test builds a hub, and every hub would start its nightly-backup and daily-email loops, which sleep 5 and 10
    minutes before doing anything a test could see and never end. Hundreds of hubs in one run add up to the process's
    thread limit, so tests run without them (the tests about backups and emails call those directly)."""
    monkeypatch.setenv("RELAY_BACKUPS", "0")
    monkeypatch.setenv("RELAY_DIGEST", "0")
    monkeypatch.setenv("RELAY_WATCH", "0")       # the live watchdog: tests call its sweep directly
    monkeypatch.setenv("RELAY_NEEDS", "0")      # "needs you" notifications: tests read a lab with needs.flush()
    monkeypatch.setenv("RELAY_QUICK", "0")      # quick answers call a model: tests/test_quick.py turns them on, with a fake one
    monkeypatch.setenv("RELAY_SHARE_CACHE", "0")  # a shared page drawn fresh each time (tests/test_shared_notebook.py turns it on)
    for k in ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(k, raising=False)    # files stay on the test's disk; tests/test_files_r2.py sets a fake bucket
    monkeypatch.setenv("RELAY_R2_CHECK", "0")   # the start-up check of R2: tests/test_files_r2.py calls it directly


def pytest_configure(config):
    config.addinivalue_line("markers", "real_downloads: the test's downloads go through the real streaming code "
                                       "(against a server on this machine), not through its faked fetch")


@pytest.fixture(autouse=True)
def downloads_through_fetch(monkeypatch, request):
    """A file a fetch streams to disk (research.Research.download) comes, in tests, from the same place as everything else
    the test's research reads: its `fetch`, which each test fakes. So no test reaches the network to download a file,
    and the size cap still holds as it would. Tests marked real_downloads use the real download instead (they serve
    the files from this machine: tests/test_data_models.py)."""
    import hashlib
    import urllib.parse

    from relay import literature, research

    if request.node.get_closest_marker("real_downloads"):
        return

    def download(self, url, out, max_bytes, hosts=None, headers=None, **kw):
        if hosts is not None and not literature.host_ok(urllib.parse.urlparse(url).hostname or "", hosts):
            raise literature.FetchError("not one of the addresses BouncingMoon fetches this source from")
        final, ctype, data = self.fetch(url, max_bytes=max_bytes)
        if len(data) > max_bytes:
            raise literature.FetchError(f"It's over {max_bytes / 2 ** 20:,.0f} MB, more than BouncingMoon fetches.")
        out.write(data)
        return final, ctype, len(data), hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(research.Research, "download", download)


@pytest.fixture(autouse=True)
def quick_yes(monkeypatch):
    """A yes to a read-back counts only from a later request at least person_mcp.YES_AFTER seconds on (a person can't
    say yes faster). Tests say theirs at once; tests/test_person_mcp.py puts the wait back to check it."""
    from relay import person_mcp
    monkeypatch.setattr(person_mcp, "YES_AFTER", 0.0)
