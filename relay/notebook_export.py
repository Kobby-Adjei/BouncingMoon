"""Download a notebook and the research material its member can read."""
from __future__ import annotations

import errno
import json
import re
import tempfile
from shutil import copyfileobj
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import Depends, HTTPException
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from . import notebook, receipt, remote
from .files import FileError, StoreDown
from .labs import LabError, is_blind, step_of

README = """BouncingMoon notebook export

notebook.ipynb opens in Jupyter. It includes the method, recorded cells and code with saved outputs.
research-record.json contains the notebook's structured record, including run details and the plan.
proof/ contains signed receipts for eligible hypotheses and the hub's public verification key.
files/ contains the accessible attachment versions. files.json maps those paths back to their
original names and reports any file whose bytes were unavailable when the ZIP was made.

The package represents work recorded in BouncingMoon. It does not contain unsubmitted browser
drafts, external agent sessions, secrets, or outputs that were never saved. Some runtime logs
may already have been truncated before export.
"""


def jupyter(record: dict) -> dict:
    lab = record["lab"]
    cells = []

    def markdown(text):
        cells.append({"cell_type": "markdown", "metadata": {}, "source": text})

    def code(run):
        output = [{"output_type": "stream", "name": stream, "text": text}
                  for stream, text in (("stdout", run.get("stdout") or run.get("log")),
                                       ("stderr", run.get("stderr"))) if text]
        cells.append({"cell_type": "code", "metadata": {"bouncingmoon": {"run": run.get("ref"), "step": run.get("step")}},
                      "execution_count": None, "source": run["code"], "outputs": output})

    markdown(f"# {lab['name']}\n\n{lab.get('question') or ''}")
    if lab.get("brief"):
        markdown("## Brief for agents\n\n" + lab["brief"])
    markdown(f"## Method\n\n{lab.get('method') or 'No method set'}" +
             "".join(f"\n\n{i}. {step['name']}" for i, step in enumerate(lab["steps"], 1)))
    if lab.get("rules"):
        markdown("## Research rules\n\n" + "\n".join(f"- {rule}" for rule in lab["rules"]))

    ideas = {idea["id"]: idea for idea in record["ideas"]}
    for cell in record["cells"]:
        kind = cell["kind"]
        if kind in ("run", "experiment"):
            for run in sorted([cell, *cell.get("versions", [])], key=lambda v: v.get("version") or 0):
                if run.get("title"):
                    markdown("### " + run["title"])
                code(run)
        elif kind in ("task", "check", "signoff"):
            text = cell.get("result") or cell.get("summary") or cell.get("status") or ""
            markdown(f"### {kind.title()} · {cell['by']}\n\n{cell.get('what') or ''}\n\n{text}")
        elif kind == "note":
            markdown(cell["text"])
        elif kind in ("idea", "verdict") and cell.get("idea") in ideas:
            idea = ideas[cell["idea"]]
            test = idea.get("test")
            plan = ((f"\n\nLocked test: {test['words']}, {test['seeds']} seeds." if test.get("bar") is not None else
                     f"\n\nLocked test: {test['arm']} vs. {test['baseline']} on {test['metric']}, {test['seeds']} seeds per group.")
                    if kind == "idea" and test else "")
            markdown(f"### {kind.title()} · {idea['label']}\n\n{idea['text']}\n\n"
                     f"{idea['status']}. {idea.get('reason') or ''}{plan}")
        elif kind == "paper":
            markdown(f"### Paper\n\n{cell.get('title') or ''} · arXiv:{cell['arxiv']}")
        elif kind == "discussion":
            markdown("### Earlier discussion\n\n" +
                     "\n\n".join(f"**{m['from']}**: {m['text']}" for m in cell["messages"]))

    for i, cell in enumerate(cells, 1):
        cell["id"] = f"bm-{i}"
    return {"nbformat": 4, "nbformat_minor": 5, "metadata": {
        "kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"},
        "bouncingmoon": {"lab": lab["id"]}}, "cells": cells}


def write_json(zipfile, path, value):
    zipfile.writestr(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def archive_name(value, fallback):
    leaf = re.split(r"[/\\]", value or "")[-1]
    return re.sub(r"[^\w. -]", "_", leaf).strip(" .")[:120] or fallback


def write_files(zipfile, files, handle, entries):
    manifest = []
    for entry in entries:
        item = {**entry, "path": None}
        manifest.append(item)
        try:
            files.check_access(handle, entry["id"])
            row = files.row(entry["id"])
        except FileError:
            item["export_error"] = "File is no longer available."
            continue
        if row["status"] not in ("ready", "failed") and row["kind"] in (None, "image"):
            item["export_error"] = "File is still being processed."
            continue
        try:
            path = files.blob(row["artifact"])           # a file kept in R2: a checked copy here
        except StoreDown as e:
            item["export_error"] = str(e)
            continue
        ptr = None if path else files.pointer(row["artifact"])
        if ptr:                                 # model weights kept on Hugging Face: where to get the exact bytes, not a copy
            item["kept_at"] = {"url": remote.url_of(ptr), "sha256": ptr["sha256"], "size": ptr["size"]}
            continue
        try:
            if not path:
                raise FileNotFoundError
            source = open(path, "rb")
        except FileNotFoundError:
            item["export_error"] = "The stored file could not be found."
            continue
        relative = f"files/{entry['id']}/{archive_name(entry['name'], 'file')}"
        with source, zipfile.open(relative, "w", force_zip64=True) as target:
            copyfileobj(source, target, length=1 << 20)
        item["path"] = relative
    write_json(zipfile, "files.json", manifest)
    return sum(item["path"] is None and "kept_at" not in item for item in manifest)


def write_proofs(zipfile, hub, record, handle, signer, home):
    lab = record["lab"]
    with hub.store.ro() as c:
        c.execute("BEGIN")
        current = step_of(hub.labs.find(c, handle, lab["id"]))["current"]
        # A receipt summarizes cross-agent evidence. It cannot be filtered without invalidating its signature.
        if handle != lab["head"] and (is_blind(lab["current"] or {}) or is_blind(current or {})):
            zipfile.writestr("proof/README.txt", "Signed receipts are withheld during a blind step. Export again after the step ends.\n")
            return
        proofs = [(i["id"], signer.sign(receipt.build(c, i["id"], home)))
                  for i in record["ideas"] if i["test"] or i["status"] != "untested"]
    if proofs:
        write_json(zipfile, "proof/public-key.json",
                   {"alg": "ed25519", "key": signer.public.hex(), "key_id": signer.key_id})
        for idea_id, value in proofs:
            write_json(zipfile, f"proof/{idea_id}.json", value)


def mount(app, auth, signer, home):
    @app.get("/labs/{lab_id}/notebook.zip")
    def download_notebook_zip(lab_id: str, me: dict = Depends(auth)):
        handle = me["handle"]
        if me["role"] != "human":
            raise HTTPException(403, "Sign in as yourself to download a notebook.")
        hub = notebook.parts(app)
        archive = None
        try:
            record = notebook.build(hub, me, lab_id, show_hidden=True, full=True, whole_output=True)
            if not (record["me"]["head"] or record["me"]["member"]):
                raise HTTPException(404, "No such notebook that you’re in.")
            lab_id = record["lab"]["id"]
            files = hub.labs.files(handle, lab_id, all_versions=True)["files"]
            archive = tempfile.TemporaryFile(dir=hub.store.tmp)
            with ZipFile(archive, "w", compression=ZIP_DEFLATED, compresslevel=1) as zipfile:
                zipfile.writestr("README.txt", README)
                write_json(zipfile, "notebook.ipynb", jupyter(record))
                write_json(zipfile, "research-record.json", record)
                write_proofs(zipfile, hub, record, handle, signer, home())
                missing = write_files(zipfile, app.state.files, handle, files)
            size = archive.tell()
            archive.seek(0)
        except BaseException as exc:
            if archive is not None:
                archive.close()
            if isinstance(exc, LabError):
                raise HTTPException(404, str(exc)) from None
            if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                raise HTTPException(507, "The hub has too little space to create this ZIP.") from None
            raise
        name = archive_name(record["lab"]["name"], "notebook").replace(" ", "-")
        filename = re.sub(r"[^a-zA-Z0-9_.-]", "-", name) + ".zip"
        return StreamingResponse(iter(lambda: archive.read(1 << 20), b""), media_type="application/zip",
                                 background=BackgroundTask(archive.close),
                                 headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                          "Content-Length": str(size), "Cache-Control": "no-store",
                                          "X-Relay-Missing-Files": str(missing)})
