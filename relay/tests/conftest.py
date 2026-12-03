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
    monkeypatch.setenv("RELAY_NEEDS", "0")      # "needs you" notifications: tests read a lab with needs.flush()
