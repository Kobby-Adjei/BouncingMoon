"""Keys BouncingMoon's own runtime uses on a person's behalf: their AI-provider keys (the agents the hub runs for them)
and their Modal token (the lab's cloud machine).

A person saves a key once. It is never shown again, to the person or to any agent: not in a tool result, not in the
web app, not in a log. No agent can use one: only the hub's runtime reads it, to call the model or start the machine.

  stored   encrypted (AES-GCM) with a key derived from RELAY_VAULT_KEY, or the hub's own secret when that isn't
           set; the database alone can't open it. Each key is bound to its id and its owner.
  many     a person can keep several keys of one kind (two Anthropic keys, three model servers): each is its own row,
           with the kind it is (ai-claude, ai-own, cloud-modal…), a label of the person's, and a rank (its order).
           `name` stays unique per owner and is the key's handle: a key saved before this keeps its name (the kind
           itself); a key added after is named <kind>~<6 hex>. A replace keeps name, kind, label and rank; only the
           id (and so the seal) is new. Callers that ask by kind get the first key by rank, so one key works as before.
           No caller switches to another key by itself: when one fails, the person decides (PR 2: ask first).
"""
from __future__ import annotations

import json
import re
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
REST_BASE, REST_CAP = 1800.0, 6 * 3600.0   # an account out of credit: its first rest, and the longest (vault.rest)
KEEP = "fault='credit' AND marked IS NOT NULL"     # what a Keys test leaves marked: credit the runtime found (mark)
AI_ONLY = "-relay-runtime-"          # an agent name no one can have: these keys are for BouncingMoon's runtime alone
PER_KIND = 20                        # keys of one kind a person can keep (a soft bound, so a list stays readable)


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


def fault_of(problem: Optional[str]) -> Optional[str]:
    """What kind of refusal a provider's words describe: credit (out of money or quota), rate (too many requests for
    now), else auth (the key itself was refused)."""
    if not problem:
        return None
    t = problem.lower()
    if re.search(r"\b402\b|credit|billing|balance|quota|insufficient|payment|out of funds", t):
        return "credit"
    if re.search(r"\b429\b|rate.?limit|too many requests|overloaded", t):
        return "rate"
    return "auth"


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
            # many keys of one kind: added columns only (never a rebuild), so an older hub still reads every row
            for col, decl in (("kind", "TEXT"), ("label", "TEXT"), ("rank", "REAL"), ("fault", "TEXT"),
                              ("rest_until", "REAL"), ("backup", "INTEGER NOT NULL DEFAULT 1"),
                              ("rest_span", "REAL"),            # how long its last rest was: the next one doubles (rest)
                              ("marked", "REAL"),               # when the runtime last marked it: a call begun before can't clear a newer mark
                              ("probing", "REAL")):             # one task is trying it after its rest, until then (probe)
                if col not in cols:
                    c.execute(f"ALTER TABLE vault_keys ADD COLUMN {col} {decl}")
            c.execute("UPDATE vault_keys SET kind=name WHERE kind IS NULL")          # a key saved before: its name is its kind
            c.execute("UPDATE vault_keys SET rank=created WHERE rank IS NULL")
            c.execute("CREATE INDEX IF NOT EXISTS vault_keys_kind ON vault_keys(owner, kind, rank)")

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

    # ------------------------------------------------------------ one kind's keys, in the person's order
    @staticmethod
    def _first(c, owner: str, kind: str):
        return c.execute("SELECT * FROM vault_keys WHERE owner=? AND kind=? ORDER BY rank, created, id LIMIT 1", (owner, kind)).fetchone()

    @staticmethod
    def _named(c, owner: str, name: str):
        return c.execute("SELECT * FROM vault_keys WHERE owner=? AND name=?", (owner, name)).fetchone()

    def held(self, owner: str, kind: str) -> tuple:
        """(secret, its id) of the owner's first key of `kind` (ai-claude, cloud-modal…), or (None, None): the id names
        this very key, so what is learned about it (a refusal) is never pinned on a key saved in its place meanwhile."""
        with self.store.ro() as c:
            r = self._first(c, owner, kind)
        return (self._open(r), r["id"]) if r else (None, None)

    def held_named(self, owner: str, name: str) -> tuple:
        """(secret, its id) of the owner's key with this handle (an agent pinned to one model server), or (None, None)."""
        with self.store.ro() as c:
            r = self._named(c, owner, name)
        return (self._open(r), r["id"]) if r else (None, None)

    def held_for(self, owner: str, kind: str, name: Optional[str] = None, prefer: Optional[str] = None) -> tuple:
        """The key `name` when one is pinned (it must be of `kind`), else the key `prefer` if it is saved, else the
        owner's first key of `kind`."""
        with self.store.ro() as c:
            r = self.meta(c, owner, kind, name, prefer)
        return (self._open(r), r["id"]) if r else (None, None)

    @classmethod
    def meta(cls, c, owner: str, kind: str, name: Optional[str] = None, prefer: Optional[str] = None):
        """The row (never opened) of the key `name` of `kind`; with no name, the key `prefer` when it is saved, else the
        owner's first of `kind`. None if missing."""
        if name:
            r = cls._named(c, owner, name)
            return r if r and r["kind"] == kind else None
        if prefer:
            r = cls._named(c, owner, prefer)
            if r and r["kind"] == kind:
                return r
        return cls._first(c, owner, kind)

    def ai_key(self, owner: str, kind: str) -> Optional[str]:
        """The secret of the owner's first key of `kind` (ai-claude, ai-openai, cloud-modal), for the hub's runtime."""
        return self.held(owner, kind)[0]

    def named_key(self, owner: str, name: str) -> Optional[str]:
        return self.held_named(owner, name)[0]

    @staticmethod
    def _state(r) -> dict:
        return {"key": r["name"], "id": r["id"], "kind": r["kind"], "label": r["label"], "rank": r["rank"],
                "last4": r["hint"], "saved": r["created"], "checked": r["checked"], "problem": r["problem"],
                "fault": r["fault"] or fault_of(r["problem"]), "rest_until": r["rest_until"], "backup": bool(r["backup"]),
                "hosts": json.loads(r["hosts"] or "[]")}

    def pool(self, owner: str, kind: str) -> list:
        """The owner's keys of `kind`, in their order, as Keys shows them: never the secret."""
        with self.store.ro() as c:
            rows = c.execute("SELECT * FROM vault_keys WHERE owner=? AND kind=? ORDER BY rank, created, id", (owner, kind)).fetchall()
        return [self._state(r) for r in rows]

    def kinds(self, owner: str) -> set:
        """The kinds the owner has at least one key of."""
        with self.store.ro() as c:
            return {r["kind"] for r in c.execute("SELECT DISTINCT kind FROM vault_keys WHERE owner=?", (owner,))}

    def _check(self, c, owner: str, kind: str, secret: str, skip: Optional[str] = None) -> None:
        """Refuse a second copy of a key the person already has in this kind (`skip`: the key being replaced)."""
        for r in c.execute("SELECT * FROM vault_keys WHERE owner=? AND kind=?", (owner, kind)).fetchall():
            if r["name"] == skip:
                continue
            try:
                same = self._open(r) == secret
            except VaultError:
                continue
            if same:
                raise VaultError(f"You already have this as '{self.title(r)}'.")

    @staticmethod
    def title(r) -> str:
        """How a key reads when no label was given: its label, else its host (a model server), else its last 4."""
        if r["label"]:
            return r["label"]
        hosts = json.loads(r["hosts"] or "[]")
        if r["kind"] == "ai-own" and hosts:
            return hosts[0]
        return f"…{r['hint']}" if r["hint"] else "your key"

    @staticmethod
    def _clean(secret: str) -> str:
        secret = secret.strip()
        if not 4 <= len(secret) <= 8192 or any(ch in secret for ch in "\r\n"):
            raise VaultError("Paste the key itself (one line).")
        return secret

    def _write(self, c, owner, name, kind, host, secret, hint, label, rank, backup=1) -> dict:
        kid, now = "k_" + secrets.token_hex(6), self.now()
        c.execute("INSERT INTO vault_keys(id,owner,name,hosts,place,field,sealed,hint,ask,agents,created,checked,kind,label,rank,backup)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (kid, owner, name, json.dumps([host]), "bearer", None, self._seal(kid, owner, secret),
                   (secret[-4:] if len(secret) >= 12 else None) if hint == "" else hint, "always", json.dumps([AI_ONLY]), now, now,
                   kind, label, rank, backup))
        return {"id": kid, "name": name, "key": name, "kind": kind, "hosts": [host], "created": now}

    def add(self, owner: str, kind: str, host: str, secret: str, hint: Optional[str] = "", label: Optional[str] = None) -> dict:
        """One more key of `kind`, last in the order. A copy of one the person has is refused."""
        secret = self._clean(secret)
        with self.store.tx() as c:
            self._check(c, owner, kind, secret)
            have = c.execute("SELECT COUNT(*) n, MAX(rank) top FROM vault_keys WHERE owner=? AND kind=?", (owner, kind)).fetchone()
            if have["n"] >= PER_KIND:
                raise VaultError(f"You have {PER_KIND} of these. Remove one to add another.")
            return self._write(c, owner, f"{kind}~{secrets.token_hex(3)}", kind, host, secret, hint, label,
                               (have["top"] or 0) + 1)

    def replace(self, owner: str, name: str, host: str, secret: str, hint: Optional[str] = "") -> dict:
        """A new secret for the key `name`: its name, kind, label, order and backup stay; the seal and id are new."""
        secret = self._clean(secret)
        with self.store.tx() as c:
            r = self._named(c, owner, name)
            if not r:
                raise VaultError("That key isn't saved any more.")
            self._check(c, owner, r["kind"], secret, skip=name)
            c.execute("DELETE FROM vault_keys WHERE id=?", (r["id"],))
            return self._write(c, owner, name, r["kind"], host, secret, hint, r["label"], r["rank"], r["backup"])

    def save_ai_key(self, owner: str, name: str, host: str, secret: str, hint: Optional[str] = "") -> dict:
        """Save the owner's key of kind `name` the way one key always was: replace their first key of it, or add it.
        `hint` is what Keys shows of it: by default its last 4 characters when it's long enough; None shows nothing
        (a secret made of parts)."""
        secret = self._clean(secret)
        with self.store.ro() as c:
            r = self._first(c, owner, name)
            free = not self._named(c, owner, name)
        if r:
            return self.replace(owner, r["name"], host, secret, hint)
        if not free:
            return self.add(owner, name, host, secret, hint)
        with self.store.tx() as c:                 # a person's only key of a kind keeps the kind as its handle, as it always had
            return self._write(c, owner, name, name, host, secret, hint, None, 1.0)

    def relabel(self, owner: str, name: str, label: Optional[str] = None, backup: Optional[bool] = None) -> bool:
        sets, args = [], []
        if label is not None:
            sets.append("label=?"); args.append(label.strip()[:60] or None)
        if backup is not None:
            sets.append("backup=?"); args.append(1 if backup else 0)
        if not sets:
            return False
        with self.store.tx() as c:
            return c.execute(f"UPDATE vault_keys SET {', '.join(sets)} WHERE owner=? AND name=?", (*args, owner, name)).rowcount > 0

    def order(self, owner: str, kind: str, names: list) -> list:
        """Put the owner's keys of `kind` in this order: every one of them, each once."""
        with self.store.tx() as c:
            have = [r["name"] for r in c.execute("SELECT name FROM vault_keys WHERE owner=? AND kind=?", (owner, kind))]
            if sorted(have) != sorted(names) or len(set(names)) != len(names):
                raise VaultError("Send every key of this kind once, in the order you want.")
            for i, n in enumerate(names, 1):
                c.execute("UPDATE vault_keys SET rank=? WHERE owner=? AND name=?", (float(i), owner, n))
        return names

    def states(self, owner: str) -> dict:
        """The owner's first key of each kind, by kind, as Keys shows it: when saved and last checked, why it last
        failed, and the last 4 characters when the key is long enough to keep them. Never the key."""
        with self.store.ro() as c:
            rows = c.execute("SELECT * FROM vault_keys WHERE owner=? ORDER BY rank DESC, created DESC, id DESC", (owner,)).fetchall()
        return {r["kind"]: self._state(r) for r in rows}           # the last written per kind wins: the first by rank

    def mark(self, owner: str, name: str, problem: Optional[str], kid: Optional[str] = None, named: Optional[str] = None,
             prefer: Optional[str] = None) -> bool:
        """The provider took the key just now (problem None), or didn't, and why. With `kid`, only that very key:
        if it was replaced meanwhile, nothing is marked (returns False). Without, the key `named` of kind `name`,
        else the owner's first key of kind `name`."""
        with self.store.tx() as c:
            if kid:
                where, args = "owner=? AND id=?", (owner, kid)
            else:
                r = self.meta(c, owner, name, named, prefer)
                if not r:
                    return False
                where, args = "id=?", (r["id"],)
            if problem is None:                       # a Keys test lists models, which works with no credit left: an account the
                now = self.now()                      # runtime found out of credit stays marked, and its next task tries it (probe)
                n = c.execute(f"UPDATE vault_keys SET checked=?, problem=CASE WHEN {KEEP} THEN problem END, fault=CASE WHEN {KEEP} THEN fault END,"
                              f" rest_until=CASE WHEN {KEEP} THEN ? END, rest_span=CASE WHEN {KEEP} THEN rest_span END WHERE {where}",
                              (now, now, *args)).rowcount
            else:
                n = c.execute(f"UPDATE vault_keys SET problem=?, fault=? WHERE {where}", (problem[:300], fault_of(problem), *args)).rowcount
        return n > 0

    def rest(self, owner: str, kid: str, fault: str, problem: str) -> bool:
        """A call on this very key failed in a way that is the account's, not one call's: `auth` (refused: down until a
        Keys test passes or it's replaced) or `credit` (out of credit or quota: it rests, then one task tries it, and each
        failed try doubles the rest, up to REST_CAP). False if the key was replaced or removed meanwhile."""
        with self.store.tx() as c:
            r = c.execute("SELECT * FROM vault_keys WHERE owner=? AND id=?", (owner, kid)).fetchone()
            if not r:
                return False
            now = self.now()
            if fault == "credit":
                span = min(REST_CAP, (r["rest_span"] or REST_BASE / 2) * 2) if r["fault"] == "credit" else REST_BASE
                c.execute("UPDATE vault_keys SET problem=?, fault='credit', rest_until=?, rest_span=?, marked=?, probing=NULL WHERE id=?",
                          (problem[:300], now + span, span, now, kid))
            else:
                c.execute("UPDATE vault_keys SET problem=?, fault=?, rest_until=NULL, rest_span=NULL, marked=?, probing=NULL WHERE id=?",
                          (problem[:300], fault, now, kid))
        return True

    def probe(self, kid: str, hold: float) -> bool:
        """The key's rest is over: True for exactly one caller, who tries it; the key's other tasks wait for that try
        (at most `hold` seconds: a try that never reports back doesn't hold them for good)."""
        with self.store.tx() as c:
            now = self.now()
            return c.execute("UPDATE vault_keys SET probing=? WHERE id=? AND fault='credit' AND (rest_until IS NULL OR rest_until<=?)"
                             " AND (probing IS NULL OR probing<=?)", (now + hold, kid, now, now)).rowcount == 1

    def wake(self, kid: str) -> bool:
        """Its person asked it to try now: an out-of-credit key's rest ends, so its next task tries it (one, as after any rest)."""
        with self.store.tx() as c:
            return c.execute("UPDATE vault_keys SET rest_until=?, probing=NULL WHERE id=? AND fault='credit'", (self.now(), kid)).rowcount > 0

    def cleared(self, kid: str, since: float) -> bool:
        """A call on this very key just worked: a mark set before that call began goes (one set while it ran stays)."""
        with self.store.tx() as c:
            return c.execute("UPDATE vault_keys SET problem=NULL, fault=NULL, rest_until=NULL, rest_span=NULL, probing=NULL, checked=?"
                             " WHERE id=? AND problem IS NOT NULL AND COALESCE(marked, 0)<=?", (self.now(), kid, since)).rowcount > 0

    def remove(self, owner: str, name: str) -> bool:
        """Remove the owner's first key of kind `name` (one key, as before)."""
        with self.store.tx() as c:
            r = self._first(c, owner, name)
            return bool(r) and c.execute("DELETE FROM vault_keys WHERE id=?", (r["id"],)).rowcount > 0

    def remove_named(self, owner: str, name: str) -> bool:
        with self.store.tx() as c:
            return c.execute("DELETE FROM vault_keys WHERE owner=? AND name=?", (owner, name)).rowcount > 0

    def forget(self, owner: str) -> None:
        """Every key this person saved, gone (they deleted their account)."""
        with self.store.tx() as c:
            c.execute("DELETE FROM vault_keys WHERE owner=?", (owner,))
