"""Backups that need no paid plan.

- Every night the hub writes a copy of its database to <data>/backups (the last 7 are kept). That
  undoes a bad deploy or a damaged database.
- The owner can download a fresh copy at any time (GET /backup, "Download a backup" in Me) and keep it
  off the server. That one survives losing the volume itself.

A backup is a zip: relay.db (people, agents, passkeys, labs and their record, sealed keys),
hub_secret (what unseals them) and push_key.pem (the key notifications are signed with: devices that
turned them on keep getting them after a restore). The labs' files themselves are not in it; they are too big.
To restore: stop the hub, delete relay.db-wal and relay.db-shm from the data folder (/data on Railway) if they are
there, put the files in it, start it again. A WAL left by a hub that didn't stop cleanly belongs to the old database:
replayed onto the restored one, it damages it.
The zip opens everything on the hub, so keep it as private as a password.
"""
from __future__ import annotations

import os
import sqlite3
import time
import zipfile

KEEP = 7
NOTE = ("BouncingMoon backup.\n\nrelay.db, hub_secret and push_key.pem go in the hub's data folder (/data on Railway).\n"
        "Stop the hub. In that folder, delete relay.db-wal and relay.db-shm if you see them,\n"
        "then put the files in and start the hub again.\n"
        "Media files are not included.\n\nKeep this file as private as a password.\n")


def copy_db(db_path: str, dest: str) -> None:
    """A consistent, compacted copy while the hub keeps running: VACUUM INTO writes only live pages, so superseded
    bytes (such as pre-rekey vault ciphertexts) never leak into a backup."""
    if os.path.exists(dest):
        os.remove(dest)
    src = sqlite3.connect(db_path)
    try:
        src.execute("VACUUM INTO ?", (dest,))
    finally:
        src.close()


def make_zip(data_dir: str, out_path: str) -> str:
    tmp = os.path.join(data_dir, "tmp", f"backup-{os.getpid()}-{time.monotonic_ns()}.db")
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    try:
        copy_db(os.path.join(data_dir, "relay.db"), tmp)
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmp, "relay.db")
            for name in ("hub_secret", "push_key.pem"):   # what unseals the keys; what signs notifications
                path = os.path.join(data_dir, name)
                if os.path.exists(path):
                    z.write(path, name)
            z.writestr("README.txt", NOTE)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    os.chmod(out_path, 0o600)
    return out_path


def nightly(data_dir: str, keep: int = KEEP, room=None, now=time.time) -> str | None:
    """Today's copy, once a day; older ones beyond `keep` are removed. None when there was nothing to do."""
    folder = os.path.join(data_dir, "backups")
    os.makedirs(folder, exist_ok=True)
    name = time.strftime("relay-%Y-%m-%d.zip", time.gmtime(now()))
    path = os.path.join(folder, name)
    made = None
    if not os.path.exists(path):
        size = os.path.getsize(os.path.join(data_dir, "relay.db"))
        if room is None or room(size):
            made = make_zip(data_dir, path)
    old = sorted(f for f in os.listdir(folder) if f.startswith("relay-") and f.endswith(".zip"))
    for f in old[:-keep] if keep else old:
        os.remove(os.path.join(folder, f))
    return made
