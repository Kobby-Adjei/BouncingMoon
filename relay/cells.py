"""Changing a notebook's cells without rewriting its evidence (the referee principle).

Anything that isn't evidence yet can change; evidence never does. This module keeps the two things that are only the
notebook's and not the record's:

- Text cells: a member's own notes, in plain text with a little markdown. The author or the lab's head edits or deletes
  one; deleting is a real delete, and the lab's activity keeps a line saying a note was removed (not what it said).
- Hidden cells: any cell but the title can be hidden from the notebook view by its author or the head. Hiding never
  deletes or changes the record: the cell's rows stay where they are, proof files still carry everything (and name what
  was hidden, by whom), and anyone in the lab can show hidden cells again. Hide and unhide are lines in the activity.

A cell is named by the id the notebook gives it (notebook.py): t12 for a task, r3 for a code run, ex_… for an
experiment, hy_… for an idea, v_hy_… for its verdict, n_hy_… for its novelty, pa_… for a paper, nt_… for a night,
s12 for a sign-off, "discussion", and tx_… for a text cell.

    POST   /labs/{id}/notes            {text}       a text cell
    PUT    /labs/{id}/notes/{note}     {text}
    DELETE /labs/{id}/notes/{note}
    POST   /labs/{id}/hidden           {cell}       hide a cell
    DELETE /labs/{id}/hidden/{cell}                 show it again
"""
from __future__ import annotations

import uuid
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS lab_notes(
  id TEXT PRIMARY KEY, lab TEXT NOT NULL, by TEXT NOT NULL, text TEXT NOT NULL, step INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS lab_notes_by_lab ON lab_notes(lab, created);
CREATE TABLE IF NOT EXISTS lab_hidden(
  lab TEXT NOT NULL, cell TEXT NOT NULL, by TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(lab, cell));
"""
NOTE_MAX = 20_000
NOTES_MAX = 500              # text cells in one notebook
QUOTE_MAX = 600              # the words a note points at


def seen_by(labd: dict, me: str) -> tuple:
    """The text cells of a notebook `me` sees, as SQL on lab_notes (where, params). A note for one person is between the
    two of them; in a blind step the others' notes from it wait (the head sees all). notes_of and the Notebooks list's
    last-active time both read through this, so neither gives a hidden note away."""
    from .labs import is_blind
    where, args = "lab=? AND (COALESCE(to_, '')='' OR by=? OR to_=?)", [labd["id"], me, me]
    if labd["head"] != me and labd.get("current") and is_blind(labd["current"]):
        where += " AND NOT (COALESCE(step, -1)=? AND by!=?)"
        args += [labd["step"], me]
    return where, args


class CellError(Exception):
    pass


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=NOTE_MAX)
    to: Optional[str] = Field(default=None, max_length=40)            # a person in the notebook it is for: it waits in their Needs you
    about: Optional[str] = Field(default=None, max_length=80)         # the cell it is about
    quote: Optional[str] = Field(default=None, max_length=QUOTE_MAX)  # the words in that cell it points at, highlighted there
    was: Optional[str] = Field(default=None, max_length=NOTE_MAX)     # the text it was when editing began: a later change isn't overwritten


class Conflict(Exception):
    """Saved over a newer version: someone (or another tab) changed it since this edit began."""
    def __init__(self, current: str):
        super().__init__("It changed since you opened it.")
        self.current = current


class HideIn(BaseModel):
    cell: str = Field(min_length=1, max_length=80)


class Cells:
    def __init__(self, hub):
        """hub: store, now, labs, person_of, lab_changed, and notebook (gives what notebook.build reads)."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(lab_notes)")}
            for col in ("to_", "about", "quote"):        # a note for a person, on a cell, pointing at its words
                if col not in cols:
                    c.execute(f"ALTER TABLE lab_notes ADD COLUMN {col} TEXT")
            if "seen" not in cols:                      # when the person it is for said they saw it
                c.execute("ALTER TABLE lab_notes ADD COLUMN seen REAL")

    # ------------------------------------------------------------ who may
    def _member(self, c, me: str, lab_ref):
        lab = self.hub.labs.find(c, me, lab_ref)
        if me != lab["head"] and not c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me)).fetchone():
            raise CellError("You're not a member of this notebook: its head adds members.")
        return lab

    def mine(self, c, me: str, by: Optional[str]) -> bool:
        """`me` wrote it, or an agent of theirs did."""
        return bool(by) and (by == me or self.hub.person_of(c, by) == me)

    # ------------------------------------------------------------ text cells
    def notes_of(self, c, labd: dict, me: str) -> list:
        """A notebook's text cells, oldest first. In a blind step the others' notes from it wait, like their tasks (the
        head sees all). A note for one person is between the two of them: no one else, no agent and no shared page sees it."""
        where, args = seen_by(labd, me)
        return [{"id": n["id"], "by": n["by"], "text": n["text"], "created": n["created"], "updated": n["updated"],
                 "to": n["to_"], "about": n["about"], "quote": n["quote"], "seen": n["seen"]}
                for n in c.execute(f"SELECT * FROM lab_notes WHERE {where} ORDER BY created, rowid", args)]

    def _note(self, c, lab, nid: str):
        n = c.execute("SELECT * FROM lab_notes WHERE id=? AND lab=?", (nid, lab["id"])).fetchone()
        if not n:
            raise CellError(f"No text cell {nid} in this notebook.")
        return n

    def add_note(self, me: str, lab_ref, text: str, to: Optional[str] = None, about: Optional[str] = None,
                 quote: Optional[str] = None) -> dict:
        with self.hub.store.tx() as c:
            lab = self._member(c, me, lab_ref)
            text = (text or "").replace("\r", "").strip()
            if not text:
                raise CellError("Write something first.")
            to = (to or "").strip().lstrip("@").lower() or None
            if to:                                       # from a person, for a person in this notebook, not an agent, not yourself
                sender = c.execute("SELECT role FROM agents WHERE handle=?", (me,)).fetchone()
                if not (sender and sender["role"] == "human"):
                    raise CellError("Notes for a person come from a person. An agent asks in its task.")
                person = c.execute("SELECT role FROM agents WHERE handle=?", (to,)).fetchone()
                inside = to == lab["head"] or c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], to)).fetchone()
                if not (person and person["role"] == "human" and inside) or to == me:
                    raise CellError(f"{to} isn't another person in this notebook. A note goes to a person; ask an agent in the box instead.")
            quote = " ".join((quote or "").split())[:QUOTE_MAX] or None
            about = (about or "").strip() or None
            if c.execute("SELECT COUNT(*) FROM lab_notes WHERE lab=?", (lab["id"],)).fetchone()[0] >= NOTES_MAX:
                raise CellError(f"This notebook already has {NOTES_MAX} text cells.")
            nid, now = "tx_" + uuid.uuid4().hex[:10], self.hub.now()
            c.execute("INSERT INTO lab_notes(id,lab,by,text,step,created,updated,to_,about,quote) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (nid, lab["id"], me, text[:NOTE_MAX], lab["step"], now, now, to, about, quote))
            if not to:                                   # a note for one person stays between them: not in the activity anyone reads
                self.hub.labs.event(c, lab, "note", f"{me} added a text cell.", by=me, ref=nid)
            self.hub.lab_changed(c, lab["thread"])
            return dict(self._note(c, lab, nid))

    def saw_note(self, me: str, lab_ref, nid: str) -> dict:
        """The person a note is for says they saw it: it leaves their Needs you."""
        with self.hub.store.tx() as c:
            lab = self._member(c, me, lab_ref)
            n = self._note(c, lab, nid)
            if n["to_"] != me:
                raise CellError("Only the person it's for marks it seen.")
            if not n["seen"]:
                c.execute("UPDATE lab_notes SET seen=? WHERE id=?", (self.hub.now(), nid))
                self.hub.lab_changed(c, lab["thread"])
            return dict(self._note(c, lab, nid))

    def edit_note(self, me: str, lab_ref, nid: str, text: str, was: Optional[str] = None) -> dict:
        """Only its author changes a text cell: its words stay theirs, under their name (the head can hide or delete it).
        With `was`, a version saved since the edit began is never overwritten: the save is refused with it."""
        with self.hub.store.tx() as c:
            lab = self._member(c, me, lab_ref)
            n = self._note(c, lab, nid)
            if me != n["by"]:
                raise CellError(f"Only {n['by']} changes this text cell: it's theirs. You can hide it, or as the head delete it.")
            if was is not None and was.replace("\r", "").strip() != (n["text"] or "").strip():
                raise Conflict(n["text"])
            text = (text or "").replace("\r", "").strip()
            if not text:
                raise CellError("A text cell can't be empty: delete it instead.")
            if text != n["text"]:
                c.execute("UPDATE lab_notes SET text=?, updated=? WHERE id=?", (text[:NOTE_MAX], self.hub.now(), nid))
                self.hub.labs.event(c, lab, "note", f"{me} edited a text cell.", by=me, ref=nid)
                self.hub.lab_changed(c, lab["thread"])
            return dict(self._note(c, lab, nid))

    def delete_note(self, me: str, lab_ref, nid: str) -> dict:
        """A real delete: the words are gone. The activity says a text cell was removed, and by whom."""
        with self.hub.store.tx() as c:
            lab = self._member(c, me, lab_ref)
            n = self._note(c, lab, nid)
            if me not in (n["by"], lab["head"]):
                raise CellError(f"Only {n['by']} or the notebook's head can delete this text cell.")
            c.execute("DELETE FROM lab_notes WHERE id=?", (nid,))
            c.execute("DELETE FROM lab_hidden WHERE lab=? AND cell=?", (lab["id"], nid))
            from .cellnotes import drop_pins
            drop_pins(c, lab["id"], nid)                  # anyone's pin on it goes quietly with it
            if not n["to_"]:                             # its time goes with it, so the notebook keeps when it last changed
                c.execute("UPDATE labs SET updated=? WHERE id=?", (self.hub.now(), lab["id"]))   # (a note for one person: not shown)
            self.hub.labs.event(c, lab, "note", f"{me} removed a text cell" + (f" by {n['by']}." if n["by"] != me else "."), by=me, ref=nid)
            self.hub.lab_changed(c, lab["thread"])
            return {"deleted": nid}

    # ------------------------------------------------------------ hiding
    def hidden_of(self, c, lab_id: str) -> dict:
        return {h["cell"]: {"by": h["by"], "at": h["at"]} for h in c.execute("SELECT * FROM lab_hidden WHERE lab=? ORDER BY at", (lab_id,))}

    def _cell(self, me: dict, lab_id: str, cell: str) -> dict:
        """The cell as `me` sees it in the notebook (so a cell they can't see can't be hidden or shown by them)."""
        from . import notebook
        nb = notebook.build(self.hub.notebook(), me, lab_id, show_hidden=True)
        x = next((x for x in notebook.every(nb["cells"]) if x["id"] == cell), None)
        if not x:
            raise CellError("title" == cell and "The title can't be hidden." or f"No cell {cell} in this notebook.")
        return x

    def hide(self, me: dict, lab_ref, cell: str) -> dict:
        with self.hub.store.ro() as c:
            lab = self._member(c, me["handle"], lab_ref)
        x = self._cell(me, lab["id"], cell)
        with self.hub.store.tx() as c:
            lab = self._member(c, me["handle"], lab["id"])
            if me["handle"] != lab["head"] and not x.get("mine"):
                raise CellError("Only whoever made this cell or the notebook's head can hide it.")
            if not c.execute("SELECT 1 FROM lab_hidden WHERE lab=? AND cell=?", (lab["id"], cell)).fetchone():
                c.execute("INSERT INTO lab_hidden(lab,cell,by,at) VALUES (?,?,?,?)", (lab["id"], cell, me["handle"], self.hub.now()))
                self.hub.labs.event(c, lab, "hide", f"{me['handle']} hid a {WORD.get(x['kind'], 'cell')} cell ({cell}) from the notebook view. "
                                    "Nothing in it was changed or removed.", by=me["handle"], ref=cell)
                self.hub.lab_changed(c, lab["thread"])
            return {"cell": cell, "hidden": True}

    def unhide(self, me: dict, lab_ref, cell: str) -> dict:
        with self.hub.store.tx() as c:
            lab = self._member(c, me["handle"], lab_ref)
            h = c.execute("SELECT * FROM lab_hidden WHERE lab=? AND cell=?", (lab["id"], cell)).fetchone()
            if not h:
                return {"cell": cell, "hidden": False}
        x = self._cell(me, lab["id"], cell)
        with self.hub.store.tx() as c:
            if me["handle"] not in (lab["head"], h["by"]) and not x.get("mine"):
                raise CellError("Only whoever made this cell, whoever hid it, or the notebook's head can show it again.")
            c.execute("DELETE FROM lab_hidden WHERE lab=? AND cell=?", (lab["id"], cell))
            self.hub.labs.event(c, lab, "hide", f"{me['handle']} showed a hidden {WORD.get(x['kind'], 'cell')} cell ({cell}) again.",
                                by=me["handle"], ref=cell)
            self.hub.lab_changed(c, lab["thread"])
            return {"cell": cell, "hidden": False}


WORD = {"task": "task", "check": "second-opinion", "idea": "idea", "run": "code", "experiment": "code", "verdict": "verdict",
        "novelty": "prior-work", "paper": "paper", "night": "overnight", "signoff": "sign-off", "discussion": "discussion", "note": "text"}


def mount(app, auth, cells: Cells) -> None:
    def guard(fn, *a):
        try:
            return fn(*a)
        except CellError as e:
            raise HTTPException(400, str(e)) from None
        except Conflict as e:
            raise HTTPException(409, {"message": str(e), "current": e.current}) from None
        except Exception as e:
            if type(e).__name__ == "LabError":
                raise HTTPException(400, str(e)) from None
            raise

    def who(me: dict) -> dict:
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        return me

    @app.post("/labs/{lab_id}/notes")
    def add_note(lab_id: str, body: NoteIn, me: dict = Depends(auth)):
        return guard(cells.add_note, who(me)["handle"], lab_id, body.text, body.to, body.about, body.quote)

    @app.post("/labs/{lab_id}/notes/{nid}/seen")
    def saw_note(lab_id: str, nid: str, me: dict = Depends(auth)):
        return guard(cells.saw_note, who(me)["handle"], lab_id, nid)

    @app.put("/labs/{lab_id}/notes/{nid}")
    def edit_note(lab_id: str, nid: str, body: NoteIn, me: dict = Depends(auth)):
        return guard(cells.edit_note, who(me)["handle"], lab_id, nid, body.text, body.was)

    @app.delete("/labs/{lab_id}/notes/{nid}")
    def delete_note(lab_id: str, nid: str, me: dict = Depends(auth)):
        return guard(cells.delete_note, who(me)["handle"], lab_id, nid)

    @app.post("/labs/{lab_id}/hidden")
    def hide(lab_id: str, body: HideIn, me: dict = Depends(auth)):
        return guard(cells.hide, who(me), lab_id, body.cell)

    @app.delete("/labs/{lab_id}/hidden/{cell}")
    def unhide(lab_id: str, cell: str, me: dict = Depends(auth)):
        return guard(cells.unhide, who(me), lab_id, cell)
