"""A person's private note on a notebook cell (any kind: task, run, idea, verdict, paper, data check...).

Private means only the person who wrote it ever reads it. It is not in the notebook read, the activity, a shared
read-only page, a report or a notebook download, and no agent, MCP tool or prompt is given it: nothing but the three
routes below touches the table, and those answer only a signed-in person (an agent's key, an app connected with Allow
and the admin token get 403). Someone who leaves a notebook keeps their notes, but they are not shown there. A person's
own "Download my data" includes them (hub.py), and deleting the account or the notebook deletes them.

    GET    /labs/{id}/cell-notes            {notes: {cell: {text, created, updated}}}   the caller's, one read per notebook
    PUT    /labs/{id}/cell-notes/{cell}     {text}    saves; empty text deletes
    DELETE /labs/{id}/cell-notes/{cell}

A pin is the same kind of thing with no words: a cell the person wants to find again. The same rules hold (theirs alone,
never in any other read, kept but not shown after they leave, gone with the account or the notebook), and it follows them
to any device they sign in on. Deleting a text cell drops every pin on it (cells.py). Pins are in their own download.

    GET    /labs/{id}/pins                  {pins: [cell, ...]}   the caller's, oldest first
    PUT    /labs/{id}/pins/{cell}           pins it (pinning twice is one pin)
    DELETE /labs/{id}/pins/{cell}           unpins it
    POST   /labs/{id}/pins/unpin            {cells: [...]}   unpins those (the app's Unpin all: the pins it lists, no more)
    DELETE /labs/{id}/pins                  unpins all of the caller's pins in the notebook
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS cell_notes(
  person TEXT NOT NULL, lab TEXT NOT NULL, cell TEXT NOT NULL, kind TEXT, text TEXT NOT NULL,
  created REAL NOT NULL, updated REAL NOT NULL, PRIMARY KEY(person, lab, cell));
CREATE TABLE IF NOT EXISTS cell_pins(
  person TEXT NOT NULL, lab TEXT NOT NULL, cell TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(person, lab, cell));
CREATE INDEX IF NOT EXISTS cell_pins_cell ON cell_pins(lab, cell);
"""
TEXT_MAX = 2000
PER_NOTEBOOK_MAX = 1000          # one person's notes in one notebook: the read stays under about 2 MB
PINS_MAX = 500                   # one person's pins in one notebook
CELL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")


class NoteIn(BaseModel):
    text: str = Field(max_length=TEXT_MAX * 2)      # cut and checked below, so the answer says why
    kind: Optional[str] = Field(default=None, max_length=24)


class UnpinIn(BaseModel):
    cells: list[str] = Field(max_length=PINS_MAX)


class CellNotes:
    def __init__(self, hub):
        """hub: store, now, labs."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)

    def _lab(self, c, me: dict, lab_ref) -> dict:
        """The notebook, only for a person who is in it now (its head or a member)."""
        from .labs import LabError
        if me["role"] != "human":
            raise HTTPException(403, "Private notes and pins are for the person who made them.")
        try:
            lab = self.hub.labs.find(c, me["handle"], lab_ref)
        except LabError as e:
            raise HTTPException(400, str(e)) from None
        if me["handle"] != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?",
                                                           (lab["id"], me["handle"])).fetchone():
            raise HTTPException(400, "You're not a member of this notebook.")
        return lab

    def mine(self, me: dict, lab_ref) -> dict:
        with self.hub.store.ro() as c:
            lab = self._lab(c, me, lab_ref)
            rows = c.execute("SELECT cell, text, created, updated FROM cell_notes WHERE person=? AND lab=?",
                             (me["handle"], lab["id"])).fetchall()
        return {"notes": {r["cell"]: {"text": r["text"], "created": r["created"], "updated": r["updated"]} for r in rows}}

    def save(self, me: dict, lab_ref, cell: str, text: str, kind: Optional[str]) -> dict:
        if not CELL_RE.match(cell or ""):
            raise HTTPException(400, "That isn't a cell of the notebook.")
        text = (text or "").replace("\r", "").strip()
        if len(text) > TEXT_MAX:
            raise HTTPException(400, f"A note holds up to {TEXT_MAX} characters. This one has {len(text)}.")
        with self.hub.store.tx() as c:
            lab = self._lab(c, me, lab_ref)
            if not text:                                  # clearing the words deletes the note
                c.execute("DELETE FROM cell_notes WHERE person=? AND lab=? AND cell=?", (me["handle"], lab["id"], cell))
                return {"cell": cell, "note": None}
            now = self.hub.now()
            have = c.execute("SELECT created FROM cell_notes WHERE person=? AND lab=? AND cell=?",
                             (me["handle"], lab["id"], cell)).fetchone()
            if not have and c.execute("SELECT COUNT(*) FROM cell_notes WHERE person=? AND lab=?",
                                      (me["handle"], lab["id"])).fetchone()[0] >= PER_NOTEBOOK_MAX:
                raise HTTPException(400, f"You have {PER_NOTEBOOK_MAX} private notes in this notebook already.")
            created = have["created"] if have else now
            c.execute("INSERT INTO cell_notes(person,lab,cell,kind,text,created,updated) VALUES (?,?,?,?,?,?,?)"
                      " ON CONFLICT(person,lab,cell) DO UPDATE SET text=excluded.text, updated=excluded.updated",
                      (me["handle"], lab["id"], cell, (kind or "")[:24] or None, text, created, now))
            return {"cell": cell, "note": {"text": text, "created": created, "updated": now}}

    def delete(self, me: dict, lab_ref, cell: str) -> dict:
        return self.save(me, lab_ref, cell, "", None)

    # ------------------------------------------------------------ pins
    def pins(self, me: dict, lab_ref) -> dict:
        with self.hub.store.ro() as c:
            lab = self._lab(c, me, lab_ref)
            return {"pins": [r["cell"] for r in c.execute("SELECT cell FROM cell_pins WHERE person=? AND lab=? ORDER BY created, cell",
                                                          (me["handle"], lab["id"]))]}

    def pin(self, me: dict, lab_ref, cell: str, on: bool) -> dict:
        if not CELL_RE.match(cell or ""):
            raise HTTPException(400, "That isn't a cell of the notebook.")
        with self.hub.store.tx() as c:
            lab = self._lab(c, me, lab_ref)
            if not on:
                c.execute("DELETE FROM cell_pins WHERE person=? AND lab=? AND cell=?", (me["handle"], lab["id"], cell))
            elif not c.execute("SELECT 1 FROM cell_pins WHERE person=? AND lab=? AND cell=?", (me["handle"], lab["id"], cell)).fetchone():
                if c.execute("SELECT COUNT(*) FROM cell_pins WHERE person=? AND lab=?", (me["handle"], lab["id"])).fetchone()[0] >= PINS_MAX:
                    raise HTTPException(400, f"You have {PINS_MAX} pins in this notebook already. Unpin one first.")
                c.execute("INSERT INTO cell_pins(person,lab,cell,created) VALUES (?,?,?,?)", (me["handle"], lab["id"], cell, self.hub.now()))
            return {"cell": cell, "pinned": on}

    def unpin(self, me: dict, lab_ref, cells: list) -> dict:
        if any(not CELL_RE.match(x or "") for x in cells):
            raise HTTPException(400, "That isn't a cell of the notebook.")
        with self.hub.store.tx() as c:
            lab = self._lab(c, me, lab_ref)
            n = sum(c.execute("DELETE FROM cell_pins WHERE person=? AND lab=? AND cell=?", (me["handle"], lab["id"], x)).rowcount for x in set(cells))
            return {"unpinned": n}

    def unpin_all(self, me: dict, lab_ref) -> dict:
        with self.hub.store.tx() as c:
            lab = self._lab(c, me, lab_ref)
            n = c.execute("DELETE FROM cell_pins WHERE person=? AND lab=?", (me["handle"], lab["id"])).rowcount
            return {"unpinned": n}


def drop_pins(c, lab_id: str, cell: str) -> None:
    """A deleted cell takes everyone's pins on it with it."""
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='cell_pins'").fetchone():
        c.execute("DELETE FROM cell_pins WHERE lab=? AND cell=?", (lab_id, cell))


def mount(app, auth, notes: CellNotes) -> None:
    @app.get("/labs/{lab_id}/cell-notes")
    def get_notes(lab_id: str, response: Response, me: dict = Depends(auth)):
        response.headers["Cache-Control"] = "private, no-store"
        return notes.mine(me, lab_id)

    @app.put("/labs/{lab_id}/cell-notes/{cell}")
    def put_note(lab_id: str, cell: str, body: NoteIn, response: Response, me: dict = Depends(auth)):
        response.headers["Cache-Control"] = "private, no-store"
        return notes.save(me, lab_id, cell, body.text, body.kind)

    @app.delete("/labs/{lab_id}/cell-notes/{cell}")
    def delete_note(lab_id: str, cell: str, response: Response, me: dict = Depends(auth)):
        response.headers["Cache-Control"] = "private, no-store"
        return notes.delete(me, lab_id, cell)

    @app.get("/labs/{lab_id}/pins")
    def get_pins(lab_id: str, response: Response, me: dict = Depends(auth)):
        response.headers["Cache-Control"] = "private, no-store"
        return notes.pins(me, lab_id)

    @app.put("/labs/{lab_id}/pins/{cell}")
    def put_pin(lab_id: str, cell: str, response: Response, me: dict = Depends(auth)):
        response.headers["Cache-Control"] = "private, no-store"
        return notes.pin(me, lab_id, cell, True)

    @app.delete("/labs/{lab_id}/pins/{cell}")
    def delete_pin(lab_id: str, cell: str, response: Response, me: dict = Depends(auth)):
        response.headers["Cache-Control"] = "private, no-store"
        return notes.pin(me, lab_id, cell, False)

    @app.post("/labs/{lab_id}/pins/unpin")
    def unpin_some(lab_id: str, body: UnpinIn, response: Response, me: dict = Depends(auth)):
        response.headers["Cache-Control"] = "private, no-store"
        return notes.unpin(me, lab_id, body.cells)

    @app.delete("/labs/{lab_id}/pins")
    def delete_pins(lab_id: str, response: Response, me: dict = Depends(auth)):
        response.headers["Cache-Control"] = "private, no-store"
        return notes.unpin_all(me, lab_id)
