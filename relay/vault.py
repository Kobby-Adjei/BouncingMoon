"""Keys BouncingMoon's own runtime uses on a person's behalf: their AI-provider keys (the agents the hub runs for them)
and their Modal token (the lab's cloud machine).

A person saves a key once. It is never shown again, to the person or to any agent: not in a tool result, not in the
web app, not in a log. No agent can use one: only the hub's runtime reads it, to call the model or start the machine.

  stored   encrypted (AES-GCM) with a key derived from RELAY_VAULT_KEY, or the hub's own secret when that isn't
           set; the database alone can't open it. Each key is bound to its id and its owner.
"""
from __future__ import annotations

import json
import secrets
from typing import Optional

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# The table also held keys for other websites once; those rows stay where they are, unread.
SCHEMA = """
CREATE TABLE IF NOT EXISTS vault_keys(
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, hosts TEXT NOT NULL, place TEXT NOT NULL,
  field TEXT, sealed BLOB NOT NULL, hint TEXT, ask TEXT NOT NULL, agents TEXT NOT NULL DEFAULT '[]',
  created REAL NOT NULL, updated REAL, last_used REAL, UNIQUE(owner, name));
"""
AI_ONLY = "-relay-runtime-"          # an agent name no one can have: these keys are for BouncingMoon's runtime alone


def scrub(text, secret: Optional[str]) -> str:
    """Text with a credential taken out: the whole of it, and each part of one made of parts (Modal's id:secret; an own
    model server's {"url", "key"}, whose key is the credential)."""
    text = str(text or "")
    if not secret:
        return text
    parts = {secret, *secret.split(":")}
    if secret.startswith("{"):
        try:
            inner = json.loads(secret).get("key") or ""
        except (ValueError, AttributeError):
            inner = None
        if inner is not None:
            parts = {secret} | ({inner, *inner.split(":")} if isinstance(inner, str) and inner else set())
    for part in sorted(parts, key=len, reverse=True):
        if len(part) >= 4:
            text = text.replace(part, "[key]")
    return text


class VaultError(Exception):
    """Something the person can fix; the text says how."""


def _aead(secret: str) -> AESGCM:
    return AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=b"relay-vault", info=b"keys v1").derive(secret.encode()))


class Vault:
    def __init__(self, store, now, secret: str):
        self.store, self.now = store, now
        self.aead = _aead(secret)
        with store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(vault_keys)")}
            if "checked" not in cols:                 # when the provider last took the key (saved, or Test in Keys)
                c.execute("ALTER TABLE vault_keys ADD COLUMN checked REAL")
            if "problem" not in cols:                 # why it last didn't work, in the provider's plain words
                c.execute("ALTER TABLE vault_keys ADD COLUMN problem TEXT")

    def rekey(self, old_secret: str) -> int:
        """Re-seal saved keys an older secret sealed (the admin token, before the hub had its own).
        Safe on every start: keys the current secret opens are left alone."""
        old = Vault.__new__(Vault)
        old.aead = _aead(old_secret)
        moved = 0
        with self.store.tx() as c:
            c.execute("PRAGMA secure_delete = ON")
            for r in c.execute("SELECT * FROM vault_keys").fetchall():
                try:
                    self._open(r)
                    continue
                except VaultError:
                    pass
                try:
                    secret = old._open(r)
                except VaultError:
                    continue
                c.execute("UPDATE vault_keys SET sealed=? WHERE id=?", (self._seal(r["id"], r["owner"], secret), r["id"]))
                moved += 1
        return moved

    def _seal(self, kid: str, owner: str, secret: str) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + self.aead.encrypt(nonce, secret.encode(), f"{kid}|{owner}".encode())

    def _open(self, row) -> str:
        sealed = bytes(row["sealed"])
        try:
            return self.aead.decrypt(sealed[:12], sealed[12:], f"{row['id']}|{row['owner']}".encode()).decode()
        except Exception:
            raise VaultError(f"The hub can't open the key '{row['name']}' any more (its vault key changed). "
                             f"Ask {row['owner']} to save it again.") from None

    def held(self, owner: str, name: str) -> tuple:
        """(secret, its id) of the owner's key called `name`, or (None, None): the id names this very key, so what is
        learned about it (a refusal) is never pinned on a key saved in its place meanwhile."""
        with self.store.ro() as c:
            r = c.execute("SELECT * FROM vault_keys WHERE owner=? AND name=?", (owner, name)).fetchone()
        return (self._open(r), r["id"]) if r else (None, None)

    def ai_key(self, owner: str, name: str) -> Optional[str]:
        """The secret of the owner's key called `name` (ai-claude, ai-openai, modal), for the hub's runtime."""
        with self.store.ro() as c:
            r = c.execute("SELECT * FROM vault_keys WHERE owner=? AND name=?", (owner, name)).fetchone()
        return self._open(r) if r else None

    def save_ai_key(self, owner: str, name: str, host: str, secret: str, hint: Optional[str] = "") -> dict:
        """Save (or replace) the owner's key called `name`, for the one website `host`. `hint` is what Keys shows of it:
        by default its last 4 characters when it's long enough; None shows nothing (a secret made of parts)."""
        secret = secret.strip()
        if not 4 <= len(secret) <= 8192 or any(ch in secret for ch in "\r\n"):
            raise VaultError("Paste the key itself (one line).")
        kid, now = "k_" + secrets.token_hex(6), self.now()
        with self.store.tx() as c:
            c.execute("DELETE FROM vault_keys WHERE owner=? AND name=?", (owner, name))
            c.execute("INSERT INTO vault_keys(id,owner,name,hosts,place,field,sealed,hint,ask,agents,created,checked)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (kid, owner, name, json.dumps([host]), "bearer", None, self._seal(kid, owner, secret),
                       (secret[-4:] if len(secret) >= 12 else None) if hint == "" else hint, "always", json.dumps([AI_ONLY]), now, now))
        return {"id": kid, "name": name, "hosts": [host], "created": now}

    def states(self, owner: str) -> dict:
        """The owner's saved keys by name, as Keys shows them: when saved and last checked, why it last failed, and the
        last 4 characters when the key is long enough to keep them. Never the key."""
        with self.store.ro() as c:
            rows = c.execute("SELECT name, hint, hosts, created, checked, problem FROM vault_keys WHERE owner=?", (owner,)).fetchall()
        return {r["name"]: {"last4": r["hint"], "saved": r["created"], "checked": r["checked"], "problem": r["problem"],
                            "hosts": json.loads(r["hosts"] or "[]")} for r in rows}

    def mark(self, owner: str, name: str, problem: Optional[str], kid: Optional[str] = None) -> bool:
        """The provider took the key just now (problem None), or didn't, and why. With `kid`, only that very key:
        if it was replaced meanwhile, nothing is marked (returns False)."""
        only, args = (" AND id=?", (kid,)) if kid else ("", ())
        with self.store.tx() as c:
            if problem is None:
                n = c.execute("UPDATE vault_keys SET checked=?, problem=NULL WHERE owner=? AND name=?" + only, (self.now(), owner, name, *args)).rowcount
            else:
                n = c.execute("UPDATE vault_keys SET problem=? WHERE owner=? AND name=?" + only, (problem[:300], owner, name, *args)).rowcount
        return n > 0

    def remove(self, owner: str, name: str) -> bool:
        with self.store.tx() as c:
            return c.execute("DELETE FROM vault_keys WHERE owner=? AND name=?", (owner, name)).rowcount > 0

    def forget(self, owner: str) -> None:
        """Every key this person saved, gone (they deleted their account)."""
        with self.store.tx() as c:
            c.execute("DELETE FROM vault_keys WHERE owner=?", (owner,))
