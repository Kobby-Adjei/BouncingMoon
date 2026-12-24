"""Experiments: agents propose code, a person approves it, a machine the person controls runs it.

The flow, all inside a lab (`thread` is the lab's number):

    proposed ──approve──▶ approved ──claim──▶ running ──finish──▶ done | failed | stopped | timed_out
        └──decline──▶ declined          (a runner that goes quiet for LOST_AFTER: failed, "lost")

Rules that keep it safe to run other people's agents' code:
- Nothing runs without approval, and **only the person whose machine runs it can approve it**
  (the runner's person). Approving names the machine; a runner only ever claims experiments aimed at it.
- Every experiment has a time limit (minutes) the runner enforces, and a stop button anyone in the
  lab can press. The runner learns of a stop on its next log call.
- The hub never runs code. It stores the code, hands it to the named runner, and keeps the record:
  who proposed, who approved, which machine, how long, the log, the files that came back.

Runners are agents with the "experiment" capability (`cli.py runner` sets it). See docs/lab.md.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from .hypotheses import CUT_END, CUT_FULL, CUT_HEAD  # noqa: F401  (a cut log's markers; cut_log writes them)

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments(
  id TEXT PRIMARY KEY, thread INTEGER NOT NULL, msg INTEGER, proposed_by TEXT NOT NULL, title TEXT NOT NULL,
  why TEXT, filename TEXT NOT NULL, code TEXT NOT NULL, preset TEXT NOT NULL, requirements TEXT NOT NULL DEFAULT '[]',
  inputs TEXT NOT NULL DEFAULT '[]', minutes INTEGER NOT NULL, runner TEXT, status TEXT NOT NULL,
  approved_by TEXT, decided REAL, started REAL, finished REAL, last_beat REAL, stop_requested INTEGER NOT NULL DEFAULT 0,
  exit_code INTEGER, error TEXT, log TEXT NOT NULL DEFAULT '', outputs TEXT NOT NULL DEFAULT '[]',
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS experiments_by_runner ON experiments(runner, status, created);
CREATE INDEX IF NOT EXISTS experiments_by_thread ON experiments(thread, created);
CREATE TABLE IF NOT EXISTS runner_machines(handle TEXT PRIMARY KEY, info TEXT NOT NULL, updated REAL NOT NULL);
"""


def models_unnamed_words(unnamed: list) -> str:
    """Said to the agent that proposed a run whose code doesn't name some of the lab's models (Experiments.models_unnamed)."""
    return (" Careful: only the lab's models your code names are copied onto the machine (data/models/<folder>). It doesn't "
            f"name {', '.join(unnamed[:8])}{' and more' if len(unnamed) > 8 else ''}. If the run loads any of them, write its "
            f"folder in full in the code, like 'data/models/{unnamed[0]}', and propose it again.")


# ---------------------------------------------------------------- what a run will find on its machine, said at proposal
# an import's module and the pip names that bring it, where they differ (normalised: lower case, - for _ and .)
PIP_OF = {"sklearn": ("scikit-learn",), "cv2": ("opencv-python", "opencv-python-headless", "opencv-contrib-python"),
          "pil": ("pillow",), "yaml": ("pyyaml",), "bs4": ("beautifulsoup4",), "skimage": ("scikit-image",),
          "attr": ("attrs",), "dateutil": ("python-dateutil",), "crypto": ("pycryptodome",), "jwt": ("pyjwt",),
          "dotenv": ("python-dotenv",), "docx": ("python-docx",), "pptx": ("python-pptx",), "fitz": ("pymupdf",),
          "umap": ("umap-learn",), "faiss": ("faiss-cpu", "faiss-gpu"), "mpl-toolkits": ("matplotlib",),
          "pkg-resources": ("setuptools",), "levenshtein": ("levenshtein", "python-levenshtein"), "magic": ("python-magic",),
          "serial": ("pyserial",), "google": ("protobuf",), "sentencepiece": ("sentencepiece",), "torch": ("torch",)}
# what the lab's cloud machine has before its requirements (sandbox.PACKAGES, and what they bring with them)
CLOUD_HAS = ("numpy", "pandas", "scipy", "matplotlib", "seaborn", "sklearn", "statsmodels", "librosa", "soundfile", "PIL", "cv2",
             "imageio", "imageio_ffmpeg", "mpl_toolkits", "dateutil", "pytz", "tzdata", "six", "packaging", "joblib", "threadpoolctl",
             "patsy", "numba", "llvmlite", "audioread", "soxr", "lazy_loader", "pooch", "requests", "urllib3", "certifi",
             "charset_normalizer", "idna", "platformdirs", "msgpack", "decorator", "cffi", "pycparser", "kiwisolver", "cycler",
             "pyparsing", "fontTools", "contourpy", "typing_extensions", "pkg_resources", "setuptools", "pip", "wheel", "pyarrow")
TORCH_HAS = ("torch", "filelock", "sympy", "mpmath", "networkx", "jinja2", "markupsafe", "fsspec", "triton", "typing_extensions")
IMAGE_HAS = {"pytorch-gpu": TORCH_HAS + ("torchvision", "torchaudio", "numpy", "PIL", "yaml", "requests", "tqdm")}


def and_list(xs: list, most: int = 4) -> str:
    """a, b and c; past `most`, the first ones and how many more."""
    xs = [str(x) for x in xs]
    if len(xs) > most:
        return ", ".join(xs[:most]) + f" and {len(xs) - most} more"
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", (name or "").strip().lower())


def imports_of(code: str, filename: str = "main.py") -> list:
    """The top-level modules a run's code imports, in order, leaving out the ones it imports only to try (inside a
    try that catches ImportError) and its own relative imports. [] when it isn't Python the hub can read."""
    import ast
    if filename.endswith(".ipynb"):
        try:
            cells = json.loads(code).get("cells") or []
            code = "\n".join("".join(x.get("source") or "") if isinstance(x.get("source"), list) else str(x.get("source") or "")
                             for x in cells if isinstance(x, dict) and x.get("cell_type") == "code")
        except (ValueError, AttributeError):
            return []
        code = "\n".join(l for l in code.splitlines() if not l.lstrip().startswith(("!", "%")))
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    tried = set()                                  # inside try: … except ImportError: a module it can do without
    for n in ast.walk(tree):
        if isinstance(n, ast.Try) and any(h.type is None or any(isinstance(x, ast.Name) and x.id in ("ImportError", "ModuleNotFoundError", "Exception")
                                                                  for x in ([h.type] if not isinstance(h.type, ast.Tuple) else h.type.elts))
                                          for h in n.handlers):
            for b in n.body:
                tried |= {id(x) for x in ast.walk(b)}
    out = []
    for n in ast.walk(tree):
        if id(n) in tried:
            continue
        names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module] if isinstance(n, ast.ImportFrom) and n.module and not n.level else []
        for m in names:
            top = m.split(".")[0]
            if top and top not in out:
                out.append(top)
    return out


def _strip_bom(t: str) -> str:
    return t[1:] if t.startswith("\ufeff") else t


def notebook_cells(code: str) -> Optional[list]:
    """A notebook's code cells' source, in order, or None when it isn't a notebook's JSON."""
    try:
        raw = [x for x in (json.loads(code).get("cells") or []) if isinstance(x, dict) and x.get("cell_type") == "code"]
        return [_strip_bom("".join(map(str, x.get("source") or [])) if isinstance(x.get("source"), list) else str(x.get("source") or ""))
                for x in raw]
    except (ValueError, AttributeError, TypeError):
        return None


# IPython runs a cloud notebook's ! and % lines (BSD licence). 9.x needs Python 3.11 or later, as every run image has.
IPYTHON = "ipython>=9,<10"

NOTEBOOK_RUNNER = '''# The notebook's code cells, run in order in one namespace. Some cells use IPython's own syntax (! and % lines),
# so each cell goes through IPython's rewriter first, as Jupyter does, and then runs as Python.
import sys as _bm_sys, linecache as _bm_lines, ast as _bm_ast, inspect as _bm_inspect, traceback as _bm_traceback
import builtins as _bm_builtins, __future__ as _bm_future
import os as _bm_os
_bm_os.environ.setdefault("MPLBACKEND", "Agg")      # no screen on the machine: figures are drawn for savefig
from IPython.core.interactiveshell import InteractiveShell as _bm_Shell
from IPython.display import display
_bm_shell = _bm_Shell.instance(user_ns=globals(), user_module=_bm_sys.modules["__main__"], colors="nocolor")
# %matplotlib inline would show each figure as text and then throw it away: here figures stay, for savefig
_bm_shell.enable_matplotlib = lambda gui=None: (None, "agg")
exit = getattr(_bm_builtins, "exit", _bm_sys.exit)  # Python's own: IPython's ask an interactive shell to close
quit = getattr(_bm_builtins, "quit", _bm_sys.exit)
_bm_loop, _bm_flags = None, _bm_ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
for _bm_n, _bm_src in enumerate(_bm_cells, 1):
    _bm_name = f"cell {_bm_n}"
    _bm_py = _bm_shell.transform_cell(_bm_src)
    _bm_lines.cache[_bm_name] = (len(_bm_py), None, _bm_py.splitlines(True), _bm_name)
    try:
        _bm_code = compile(_bm_py, _bm_name, "exec", flags=_bm_flags, dont_inherit=True)
        for _bm_f in _bm_future.all_feature_names:   # a __future__ import holds for the cells after it, as in Jupyter
            _bm_flags |= _bm_code.co_flags & getattr(_bm_future, _bm_f).compiler_flag
        _bm_ran = eval(_bm_code, globals())
        if _bm_code.co_flags & _bm_inspect.CO_COROUTINE:   # a cell that awaits at its top level, as Jupyter allows
            if _bm_loop is None:
                import asyncio as _bm_asyncio
                _bm_loop = _bm_asyncio.new_event_loop()
            _bm_loop.run_until_complete(_bm_ran)
    except Exception as _bm_err:                     # as Python itself would say it, from the cell's line on
        _bm_tb = _bm_err.__traceback__
        while _bm_tb is not None and _bm_tb.tb_frame.f_code.co_filename != _bm_name and _bm_tb.tb_next is not None:
            _bm_tb = _bm_tb.tb_next
        _bm_traceback.print_exception(type(_bm_err), _bm_err, _bm_tb if not isinstance(_bm_err, SyntaxError) else None)
        _bm_sys.exit(1)
'''


def notebook_script(code: str) -> tuple:
    """A cloud machine runs one Python file, so a notebook's code cells become one: (the script, whether it needs
    IPython). Cells that are all plain Python are joined as they are. When a cell has IPython's own syntax (!ls,
    x = !cmd, %pip, %timeit, %%time, obj?), or the notebook uses IPython's display, every cell runs through IPython's
    rewriter first, as Jupyter does, so those lines run instead of stopping the run at its first one."""
    cells = notebook_cells(code)
    if cells is None:
        return code, False
    plain = "\n\n".join(cells)
    needs = any(_needs_ipython(c) for c in cells) or "IPython" in imports_of(plain) or re.search(r"(?<![\w.])display\(", plain)
    if not needs:
        return plain, False
    return "_bm_cells = " + repr(cells) + "\n" + NOTEBOOK_RUNNER, True


def _needs_ipython(src: str) -> bool:
    try:
        compile(src, "cell", "exec", dont_inherit=True)
        return False
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return True


def syntax_problem(code: str, filename: str = "main.py") -> Optional[str]:
    """Why Python can't read a run's code, in words for the agent that wrote it, or None when it reads. A run that
    can't be read would only fail on its machine after its packages install, and on a GPU that's paid minutes for
    nothing, so it is refused before anyone is asked to approve it.

    A .py is compiled whole (so "return outside function" is caught too). A notebook's code cells are compiled one by
    one, and a cell is refused only when it fails AND has none of IPython's own syntax (!, %, ? anywhere, or an indented
    first line): Jupyter rewrites those before Python sees them, so the hub lets them through rather than refuse code
    that runs. The hub reads with Python 3.12, which reads all the run images' Pythons do (3.11, 3.12); a connected
    machine running its own newer Python may read a little more."""
    if not filename.endswith(".ipynb"):
        cells, flags = [(None, _strip_bom(code))], 0
    else:
        got = notebook_cells(code)
        if got is None:
            return None                                  # not a notebook's JSON: propose says so itself
        cells = list(enumerate(got, 1))
        import ast
        flags = ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
    for n, src in cells:
        try:
            compile(src, filename, "exec", flags=flags, dont_inherit=True)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
            first = next((l for l in src.split("\n") if l.strip()), "")
            if n is not None and (any(ch in src for ch in "!%?") or first[:1].isspace()):
                continue                                 # IPython syntax Jupyter rewrites: not the hub's to judge
            where = f"code cell {n}, " if n is not None else ""
            if isinstance(e, SyntaxError):
                text = " ".join((e.text or "").split())[:120]
                return f"{where}line {e.lineno or '?'}: {e.msg}" + (f" (in “{text}”)" if text else "")
            return where + (str(e)[:160] or "it can't be read")
    return None


def packages_missing(code: str, filename: str, requirements: list, preset: str, cloud: bool, online: bool = True) -> list:
    """The modules a run imports that its machine won't have: not Python's own, not on the machine already (the
    cloud's packages, or its preset's image), and not in its requirements (Dec 18: v7b stopped at its first line
    because pyarrow and transformers weren't listed). A warning only: a name the hub doesn't know may still be there."""
    import sys
    std = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names) | {"__future__"}
    if not std:
        return []
    has = {_norm(x) for x in ((CLOUD_HAS + (TORCH_HAS if PRESETS.get(preset, {}).get("gpu") else ())) if cloud
                              else (tuple(PRESETS.get(preset, {}).get("packages") or ()) + IMAGE_HAS.get(preset, ())))}
    has |= {_norm(x) for x in PRESETS.get(preset, {}).get("packages") or ()}
    if filename.endswith(".ipynb"):              # a notebook always has IPython: the cloud's runner, Jupyter's kernel
        has.add("ipython")
    reqs = {_norm(re.split(r"[\[<>=!~ ;@]", r, maxsplit=1)[0]) for r in requirements or []}
    pips = (code or "").lower()
    out = []
    for m in imports_of(code, filename):
        k = _norm(m)
        if m in std or m == "bm" or k in has or k in reqs or any(p in reqs or p in has for p in PIP_OF.get(k, ())):
            continue
        if any(r.startswith(k + "-") for r in reqs):     # google-cloud-storage brings google; a plugin brings its base
            continue
        if online and re.search(r"pip[\w\s\"',\-\[\]]*install[^\n]*\b" + re.escape(m.lower()) + r"\b", pips):
            continue                                    # it installs that itself: only with the internet (a run without has none)
        out.append(m)
    return out


def packages_words(missing: list, cloud: bool, own_pip: bool = False) -> str:
    """Said to the agent that proposed the run, and on the run for its approver. own_pip: its code pip-installs
    packages itself, which a run without the internet can't."""
    many = len(missing) > 1
    named = [f"{m} (pip name {PIP_OF[_norm(m)][0]})" if _norm(m) in PIP_OF and PIP_OF[_norm(m)][0] != _norm(m) else m for m in missing]
    return (f"It imports {and_list(named, 6)}, which "
            f"{'are' if many else 'is'}n't in its requirements or already on the machine"
            + (" (the cloud has numpy, pandas, scipy, matplotlib, scikit-learn and the audio and image packages; a GPU run adds torch)"
               if cloud else "") + f". Add {'them' if many else 'it'} to requirements, or the run stops at the import."
            + (" Its own pip install won't work, since the run has no internet." if own_pip else ""))


def ended(hub, c, row, status: str, said: str) -> None:
    """Tell whoever listens (tasks.py) that a run is over, so its proposer gets to read the result."""
    hook = getattr(hub, "on_run_end", None)
    if hook:
        hook(c, row, status, said)
    auto = getattr(hub, "autopilot", None)
    if auto and row["preset"] == "pytorch-gpu" and status in FINISHED and hasattr(hub, "store"):
        # a GPU run is over, maybe early: GPU minutes it didn't use are free again, and a run waiting on them may go now
        lab = c.execute("SELECT id FROM labs WHERE thread=?", (row["thread"],)).fetchone() \
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='labs'").fetchone() else None
        if lab:
            hub.store.after_commit(lambda lab_id=lab["id"]: auto.waiting(lab_id))
    if "again_of" in row.keys() and row["again_of"]:     # a run again: say plainly whether it came out the same
        verdict = compare(c, c.execute("SELECT * FROM experiments WHERE id=?", (row["id"],)).fetchone())
        if verdict and verdict["verdict"] != "waiting":
            hub.labs.event_in(c, row["thread"], "run", f"Run again of “{row['title']}”: {verdict['words']}", ref=row["id"])


# a run's note or title that says it was approved: at proposal nothing has approved it, and the person reads it next to the
# Approve button ("Approved by kobby. … Waiting for approval."), so it reads as done when it waits for them
SAYS_APPROVED = re.compile(
    r"(?:^|[.;:!]\s+)approved\b"                                                   # "Approved by kobby." / "Approved: …"
    r"|\balready (?:been )?(?:approved|ok(?:ay)?ed|signed off)\b"
    r"|\b(?:this|the|it)(?: (?:re-?)?run| experiment)?\s+(?:is|was|has been|is now|got)\s+(?:already\s+)?"
    r"(?:approved|ok(?:ay)?ed|signed off)\b"
    r"|\bapproved (?:this|it|the (?:re-?)?run|the experiment)\b", re.I)


def approver_of(c, hub, r, head: str) -> Optional[str]:
    """Who presses Approve on a proposed run: the person whose computer it goes to, else the lab's head (its own machines
    and the cloud are the head's), as propose works it out."""
    runner = r["runner"] if "runner" in r.keys() else None
    if runner and runner != CLOUD_RUNNER:
        return hub.person_of(c, runner) or head
    return head


CUT_METRICS = 2000            # METRIC lines kept from the cut part: as many as parse_metrics reads
CUT_MID = "…"                 # starts a log's end that begins inside a line: never read as a METRIC line


def cut_log(log: str, cap: int) -> str:
    """A log past `cap` characters keeps its end, where errors are, and every METRIC line of the part cut, in the order
    printed, in a block at its head. The stored log is what the code gate counts and a receipt pins (verify rebuilds the
    numbers from it), so a number printed early isn't lost to the cut, and the first value per (arm, seed) is still the
    first one the run printed (when the block is full, only it counts: hypotheses.parse_metrics). A log within `cap` is
    left exactly as it is."""
    if len(log) <= cap:
        return log
    from .hypotheses import METRIC_LINE, cut_block, parse_metrics
    kept, body, full = [], log, False
    b = cut_block(log)                            # cut before: its block, then the rest of the log
    if b and len(b[0]) <= CUT_METRICS and sum(map(len, b[0])) <= cap // 2:
        kept, full, body = list(b[0]), b[1], log[b[3]:]
    size, start = sum(map(len, kept)), 0
    room = cap - len(CUT_HEAD) - len(CUT_FULL) - len(CUT_END) - len(CUT_MID)
    while size + len(body) - start > room:
        over = size + len(body) - start - room
        q = body.find("\n", start + over - 1)
        if q >= 0 and q + 1 - (start + over) <= room // 2:     # cut at a line's end
            cut, start = body[start:q + 1], q + 1
        else:                                     # a line too long to drop whole: cut inside it, and a part line isn't read
            nxt = start + over
            cut, start = body[start:body.rfind("\n", start, nxt) + 1], nxt
        for m in METRIC_LINE.finditer(cut):
            line = "METRIC " + m.group(1) + "\n"          # one line, and it reads back as the same numbers
            if not parse_metrics(line):
                continue
            if not full and len(kept) < CUT_METRICS and size + len(line) <= cap // 2:
                kept.append(line)
                size += len(line)
            else:
                full = True
    rest = body[start:]
    if start and body[start - 1] != "\n":       # it begins inside a line
        rest = CUT_MID + rest
    return CUT_HEAD + "".join(kept) + (CUT_FULL if full else "") + CUT_END + rest


def compare(c, r) -> Optional[dict]:
    """Did running the same code on the same inputs again give the same numbers? Read from both runs' METRIC lines,
    never from what anyone says about them."""
    if not r or "again_of" not in r.keys() or not r["again_of"]:
        return None
    o = c.execute("SELECT * FROM experiments WHERE id=?", (r["again_of"],)).fetchone()
    if not o:
        return None
    base = {"of": o["id"]}
    if r["status"] in ("proposed", "approved", "running"):
        return {**base, "verdict": "waiting", "words": "still running."}
    if r["status"] != "done" or o["status"] != "done":
        bad = r if r["status"] != "done" else o
        return {**base, "verdict": "unclear", "words": f"can't compare: {'this run' if bad is r else 'the first run'} {bad['status'].replace('_', ' ')}."}
    staged = [json.loads(x["staged"]) if x["staged"] else None for x in (o, r)]
    if staged[0] is not None and staged[1] is not None and staged[0] != staged[1]:
        changed = sorted({f.split(":", 1)[0] for f in set(staged[0]) ^ set(staged[1])})
        return {**base, "verdict": "unclear", "words": f"can't compare: the files it was given changed between runs ({', '.join(changed[:4])})."}
    from .hypotheses import parse_metrics
    def table(log):                               # every value under its name, seed and arm, in the order printed
        t = {}
        for m in parse_metrics(log):
            t.setdefault((m["name"], m["seed"], m["arm"]), []).append(m["value"])
        return t
    a, b = table(o["log"]), table(r["log"])
    if not a and not b:
        return {**base, "verdict": "unclear", "words": "both finished, but neither printed METRIC lines, so there are no numbers to compare."}
    diffs = []
    for k in sorted(set(a) | set(b), key=str):
        x, y = a.get(k), b.get(k)
        if x != y:                                # exactly the numbers printed, each time they were printed
            diffs.append({"name": k[0], "seed": k[1], "arm": k[2], "first": x[-1] if x else None, "again": y[-1] if y else None})
    n = sum(len(v) for v in a.values())
    if not diffs:
        return {**base, "verdict": "same", "words": f"the same {n} number{'s' if n != 1 else ''}, exactly.", "diffs": []}
    d = diffs[0]
    first = "missing" if d["first"] is None else f"{d['first']:g}"
    again = "missing" if d["again"] is None else f"{d['again']:g}"
    loose = [q for q in json.loads(r["requirements"] or "[]") if "==" not in q]
    return {**base, "verdict": "different", "diffs": diffs[:20],
            "words": f"{len(diffs)} of {len(set(a) | set(b))} numbers differ (first: {d['name']}" + (f" seed {d['seed']}" if d["seed"] else "")
                     + f", {first} then {again})." + (f" Its packages aren't pinned ({', '.join(loose[:3])}), so their versions may differ too." if loose else "")}

# What an experiment runs in. Each is an existing, public environment, not one we build: the runner pulls it.
PRESETS = {
    "python": {"label": "Python", "image": "python:3.12-slim", "gpu": False, "packages": []},
    "data": {"label": "Data analysis", "image": "python:3.12-slim", "gpu": False,
             "packages": ["numpy", "pandas", "scipy", "matplotlib", "seaborn", "scikit-learn", "statsmodels"]},
    "pytorch-gpu": {"label": "PyTorch on a GPU", "image": "pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime", "gpu": True,
                    "packages": ["numpy", "pandas", "matplotlib"]},
}
CAPABILITY = "experiment"
CODE_MAX = 200_000            # characters of code or notebook JSON
LOG_MAX = 300_000             # characters of log kept (the end of it, and its METRIC lines: cut_log)
CLOUD_LOG_MAX = 200_000       # the same, for a run in the cloud
MINUTES_MAX = 360
OUTPUTS_MAX = 20
ONLINE_FOR = 60               # seconds: a runner asks for work every few seconds, so a minute of quiet means it's off
SEALED_RELEASE = 6            # the first helper that runs containers with no network unless a run needs it (cli.py)
CLOUD_RUNNER = "cloud"        # the runner name of runs BouncingMoon sends to a lab's cloud machine (sandbox.py)
LOST_AFTER = 600              # seconds without a word from a running experiment's machine
MOVE_AFTER = 300              # seconds a lab's computer is off before a run waiting on it moves to another of the lab's machines
FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,80}\.(py|ipynb)$")
PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\],<>=!~ ]{0,100}$")
# a title's version mark at its end: "v8", "(v2)", "version 3", "attempt 2", "retry", "#4"
VERSION_TAIL = re.compile(r"[\s\-–—_:,(\[]*(?:\b(?:v|ver|version|attempt|try|take)\s*\.?\s*#?\d+|\bre-?(?:try|run)(?:\s*#?\d+)?|#\d+)[)\]]?\s*$", re.I)


def version_stem(title: str) -> str:
    """A run's title without its version mark: "Caption test v8" and "Caption test (v7)" are one run's versions."""
    s = " ".join((title or "").split())
    for _ in range(3):
        t = VERSION_TAIL.sub("", s).strip()
        if t == s:
            break
        s = t
    return (s or " ".join((title or "").split())).lower()


def version_key(c, r) -> tuple:
    """What makes two waiting runs versions of one run: the same proposer, lab, task and machine (so the same person
    approves both), the same ideas they count toward, and the same title once its version mark is off."""
    ideas = frozenset(x[0] for x in c.execute("SELECT hypothesis FROM hypothesis_runs WHERE run=?", (r["id"],))) if c.execute(
        "SELECT 1 FROM sqlite_master WHERE name='hypothesis_runs'").fetchone() else frozenset()
    col = lambda k: r[k] if k in r.keys() else None
    return (r["thread"], r["proposed_by"], col("task"), r["runner"], col("from_run"), bool(col("pilot")), ideas, version_stem(r["title"]))


def still_waiting_words(c, thread: int, me: str, eid: str) -> str:
    """The proposer's other runs in this lab still waiting for an OK, said when it proposes one more: a reworded new
    version isn't matched as a version (earlier_versions), and on Dec 18 the old one sat in the person's queue because its
    agent didn't know it could withdraw it."""
    rows = c.execute("SELECT id, title FROM experiments WHERE thread=? AND proposed_by=? AND status='proposed' AND id!=? "
                     "ORDER BY created DESC, rowid DESC", (thread, me, eid)).fetchall()
    if not rows:
        return ""
    return (" Your other runs still waiting for an OK: " + "; ".join(f"{r['id']} “{r['title']}”" for r in rows[:5])
            + (f" (and {len(rows) - 5} more)" if len(rows) > 5 else "")
            + ". If this one replaces one of them, withdraw the old one with stop_experiment: it never runs.")


# a run that says it is a new version of a waiting one, in its title or its why: "v2", "replaces the first submission"
SAYS_VERSION = re.compile(r"\b(?:v\d+[a-z]?|version\s*\d+|new\s+version|attempt\s*\d+|re-?submi(?:t\w*|ssion)"
                          r"|(?:replac|supersed)(?:es|ing)\s+(?:the\s+|my\s+|this\s+|that\s+|an?\s+)?(?:(?:first|earlier|previous|last|old|waiting|other)\s+)?"
                          r"(?:run|submission|version|proposal|one|ex_[0-9a-f]+)"
                          r"|instead\s+of\s+(?:the|my)\s+(?:first|earlier|previous|last|old)|(?:first|earlier|previous|last|old)\s+(?:submission|version|proposal))\b", re.I)
VERSION_MARK = re.compile(r"\(?\b(?:v|ver|version|attempt|take)\s*\.?\s*#?\d+[a-z]?\b\)?", re.I)


def title_core(title: str, head: bool = False) -> str:
    """A run's title with its version marks and its (asides) taken out: "Fit control v2: same maps (paths in full)" and
    "Fit control: same maps (5 hosts)" are one run's. head: only the part before its first ':' or ' - '."""
    t = re.sub(r"\([^)]*\)", " ", VERSION_MARK.sub(" ", " ".join((title or "").split())))
    if head:
        t = re.split(r":|\s[-–—]\s", t, maxsplit=1)[0]
    return " ".join(re.sub(r"[^\w\s'-]", " ", t).split()).lower()


def earlier_versions(c, r) -> list:
    """The runs still waiting for an OK that this one is a newer version of (version_key). An agent that proposes v8
    without saying it replaces v7 leaves one run to decide on, not three. A run for a task that says it is a new version
    ("v2 … replaces the first submission", Dec 18) under a reworded title replaces its proposer's waiting run for that task
    with the same title but for its version mark and asides, else the only one whose title starts the same (title_core);
    never one that is approved, running or over."""
    key = version_key(c, r)
    waiting = c.execute("SELECT * FROM experiments WHERE thread=? AND proposed_by=? AND status='proposed' AND id!=? "
                        "AND (created < ? OR (created = ? AND rowid < (SELECT rowid FROM experiments WHERE id=?))) "
                        "ORDER BY created, rowid", (r["thread"], r["proposed_by"], r["id"], r["created"], r["created"], r["id"])).fetchall()
    keys = {o["id"]: version_key(c, o) for o in waiting}
    same = [o for o in waiting if keys[o["id"]] == key]
    task = r["task"] if "task" in r.keys() else None
    if same or task is None or not SAYS_VERSION.search(f"{r['title'] or ''} {r['why'] or ''}"):
        return same
    loose = [o for o in waiting if keys[o["id"]][:-1] == key[:-1]]    # all but the title the same: proposer, task, machine, ideas
    core = title_core(r["title"])
    full = [o for o in loose if core and title_core(o["title"]) == core]
    if full:
        return full if len(full) == 1 else []         # two waiting under that title: never a guess between them
    head = title_core(r["title"], head=True)          # else the one waiting run whose title starts the same, never a guess between two
    heads = [o for o in loose if head and title_core(o["title"], head=True) == head]
    return heads if len(heads) == 1 else []


def twin_paid_run(c, proposer: str, thread: int, task: Optional[int], code: str, inputs: list, models: list,
                  model_ids: Optional[list], not_id: Optional[str] = None):
    """The proposer's run in this lab that calls the same models and is approved or running, for the same task or with
    the same code and inputs, or mostly the same input files: a second one would pay again for the same answer. In Dec 2026 an agent started a second
    live 1,020-call run of one test while the first still ran; the second was cut off after 138 paid calls. Only an
    agent's runs: a person who starts the same run twice means to."""
    if not models:
        return None
    who = c.execute("SELECT role FROM agents WHERE handle=?", (proposer,)).fetchone()
    if not who or who["role"] == "human":
        return None
    want = sorted(model_ids or models)
    for o in c.execute("SELECT * FROM experiments WHERE thread=? AND proposed_by=? AND status IN ('approved','running') "
                       "AND id IS NOT ? ORDER BY created", (thread, proposer, not_id)):
        theirs = sorted(json.loads(o["model_ids"] or "null") or json.loads(o["models"] or "[]"))
        if theirs != want:
            continue
        theirs_in = set(json.loads(o["inputs"] or "[]"))
        if (task is not None and o["task"] == task) or (o["code"] == code and theirs_in == set(inputs)) or \
                shares_most_inputs(theirs_in, set(inputs)):
            return o
    return None


def shares_most_inputs(a: set, b: set) -> bool:
    """Two runs that read mostly the same lab files: at least half of the smaller run's inputs are the other's too. On
    Dec 13 an agent started a second paid rerun of the same 120 calls under another task, through another launcher: 3
    of its 5 input files were the first run's. A run that only shares a guide file with another doesn't count."""
    if not a or not b:
        return False
    return 2 * len(a & b) >= min(len(a), len(b))


def twin_of(c, r):
    """twin_paid_run for a run already proposed (approving it, by hand or on autopilot)."""
    return twin_paid_run(c, r["proposed_by"], r["thread"], r["task"], r["code"], json.loads(r["inputs"] or "[]"),
                         json.loads(r["models"] or "[]"), json.loads(r["model_ids"] or "null"), not_id=r["id"])


def twin_words(o, at_approve: bool = False) -> str:
    whose = f"{o['proposed_by']}'s run" if at_approve else "Your run"
    then = "approve this one" if at_approve else f"propose this again (stop_experiment {o['id']})"
    return (f"{whose} “{o['title']}” ({o['id']}) is still {o['status']} with the same models for the same work"
            f"{' (task ' + str(o['task']) + ')' if o['task'] is not None else ''}: a second one would pay again for the same answer. "
            f"Wait for it to finish, or stop it first and {then}.")


FINISHED = ("done", "failed", "stopped", "timed_out", "declined")
STAGE_MAX, STAGE_FILE_MAX, STAGE_FILES = 200 * 2**20, 50 * 2**20, 40     # a lab's files in one run (as in sandbox.py)



OUTSIDE_NOTICE = "Ran outside Docker on the head's server: its numbers can't be held to a sealed machine."
NO_SERVER_GPU = ("This server has no GPU Docker can use. Its admin can install NVIDIA's container toolkit; then press Check "
                 "in Where code runs.")


def own_server(lab) -> bool:
    """The notebook's cloud is its head's own server (sshbox.py)."""
    from .labs import machines_of
    from .sandbox import spec_of
    return spec_of(lab)["provider"] == "ssh" and "cloud" in machines_of(lab)


MACHINE_KEYS = ("provider", "label", "gpu", "per_hour", "ready", "ended", "machine_seconds", "cost", "fallback", "tried", "why", "outside")


def machine_of(r, seconds) -> Optional[dict]:
    """Where a run from a Lambda notebook went, for its line in the notebook: the Lambda machine (GPU, price an hour,
    ready, minutes on and cost once ended), or Modal when no GPU was needed or Lambda was sold out. Never a key or id."""
    spec = json.loads(r["spec"]) if "spec" in r.keys() and r["spec"] else None
    if not spec or not (spec.get("provider") in ("lambda", "ssh") or spec.get("fallback") or spec.get("why")):
        return None
    m = {k: spec[k] for k in MACHINE_KEYS if spec.get(k) is not None}
    if m.get("provider") not in ("lambda", "ssh"):     # ssh: the head's own server (sshbox.py), at no price             # it ran on Modal instead: Modal's list price for the time it took
        m["provider"] = "modal"
        if r["finished"] and seconds:
            from .sandbox import per_second
            m["cost"] = round(seconds * per_second(bool(spec.get("gpu")), spec), 2)
    return m


RUN_WITH_FLOOR = 5            # minutes: below this a cloud run spends most of its time starting its machine


def run_with(short: Optional[int], asked) -> Optional[int]:
    """The minutes a run that asks for more cloud time than the notebook has left can start with instead, in one tap: what's
    left, when that is at least 5 minutes and at least half of what it asked. Dec 23: a run asked for 60 with 58 left and
    nothing could start it until its agent proposed it again with a lower cap. Far less than its ask (28 of 310), it would
    most likely stop at the limit with nothing to show, so then only the raise is offered."""
    if short is None or not asked:
        return None
    return short if short >= max(RUN_WITH_FLOOR, -(-int(asked) // 2)) else None


def asked_of(r) -> int:
    """The minutes a run asked for: its first ask when its approver lowered its time limit (asked_minutes)."""
    return (r["asked_minutes"] if "asked_minutes" in r.keys() else None) or r["minutes"]


def short_words(short: int, minutes, head: str) -> str:
    fit = run_with(short, minutes)
    if fit:
        return (f"The notebook has {short} cloud minute{'' if short == 1 else 's'} left and this asks for {minutes}. "
                f"It can run with {fit} minutes now, or with all {minutes} once {head} raises the limit.")
    return (f"The notebook has {short} cloud minute{'' if short == 1 else 's'} left and this asks for {minutes}: "
            f"it can't start until {head} raises the limit.")


def plural_min(n: int) -> str:
    return f"{n} minute{'' if n == 1 else 's'}"


RULES_DESCRIPTION = ("This notebook's rules for every run, in order (lab shows them): say for each whether this run keeps it and "
                     "why, in one line. A run that breaks one, or doesn't answer one, is off-goal: it waits for the head's review.")
RULE_WHY_MAX = 240             # an agent's one line on why its run keeps (or breaks) one of the notebook's rules for every run


def answers_of(r) -> list:
    """A run's answers to its notebook's rules for every run: [{rule, keeps: True | False | None, why}], in the rules'
    order; [] when the notebook had none when it was proposed (or a person proposed it and said nothing)."""
    raw = r.get("rule_answers") if isinstance(r, dict) else (r["rule_answers"] if r is not None and "rule_answers" in r.keys() else None)
    if not raw:
        return []
    try:
        got = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return [a for a in got if isinstance(a, dict) and a.get("rule")] if isinstance(got, list) else []


def _nums(xs: list) -> str:
    return f"rule{'s' if len(xs) > 1 else ''} {and_list(xs, 3)}"


def off_goal(r) -> Optional[str]:
    """Why a run is off-goal, in a few plain words ("breaks rule 1", "doesn't say on rule 2", "breaks rules 1 and 3 and
    doesn't say on rule 2"), or None when it keeps every rule (or its notebook has none). An off-goal run is never approved
    in one tap or on autopilot: its approver reviews it, and approving it needs an explicit anyway."""
    answers = answers_of(r)
    broke = [i for i, a in enumerate(answers, 1) if a.get("keeps") is False]
    silent = [i for i, a in enumerate(answers, 1) if a.get("keeps") is None]
    said = ([f"breaks {_nums(broke)}"] if broke else []) + ([f"doesn't say on {_nums(silent)}"] if silent else [])
    return " and ".join(said) or None


def rule_line(r) -> Optional[str]:
    """The one line under an off-goal run's title in Needs you: its first broken rule and the agent's why, else the first
    rule it doesn't answer."""
    answers = answers_of(r)
    for i, a in enumerate(answers, 1):
        if a.get("keeps") is False:
            return f"Breaks rule {i}: " + (a.get("why") or a["rule"])
    for i, a in enumerate(answers, 1):
        if a.get("keeps") is None:
            return f"Doesn't say if it keeps rule {i}"
    return None


def off_goal_words(r) -> Optional[str]:
    """An Approve refused for an off-goal run: what it breaks, in the proposer's words, and how to run it anyway."""
    if not off_goal(r):
        return None
    by = r["proposed_by"]
    parts = []
    for i, a in enumerate(answers_of(r), 1):
        if a.get("keeps") is False:
            parts.append(f"breaks rule {i} ({a['rule']})" + (f": {by} says “{a['why']}”" if a.get("why") else ""))
        elif a.get("keeps") is None:
            parts.append(f"doesn't say if it keeps rule {i} ({a['rule']})")
    return "This run " + "; it also ".join(parts) + ". Approve it anyway to run it off-goal."


def align_answers(rules: list, given: Optional[list] = None, before: Optional[list] = None) -> list:
    """Answers stored with a run, one per rule now, in order: what the proposer gave (by place), else for a run again,
    a new version or a variant, what its first run said about the same rule. Anything not answered is keeps None."""
    old = {a["rule"]: a for a in before or []}
    out = []
    for i, rule in enumerate(rules):
        a = given[i] if given is not None and i < len(given) else None
        if a is not None:
            out.append({"rule": rule, "keeps": bool(a.keeps), "why": a.why})
        elif given is None and rule in old:
            out.append({"rule": rule, "keeps": old[rule].get("keeps"), "why": old[rule].get("why") or ""})
        else:
            out.append({"rule": rule, "keeps": None, "why": ""})
    return out


def rules_said(answers: list, head: str) -> str:
    """What the proposer reads about its answers: nothing when it keeps every rule."""
    og = off_goal({"rule_answers": answers})
    if not og:
        return ""
    silent = [f"{i} ({a['rule']})" for i, a in enumerate(answers, 1) if a.get("keeps") is None]
    return (f" It's off-goal: it {og}, so {head} reviews it before it runs, and autopilot won't start it."
            + (f" Answer rule{'s' if len(silent) > 1 else ''} {and_list(silent, 3)} (rules: one {{keeps, why}} per rule, in order) "
               "when you propose a run: a run that keeps every rule doesn't wait on this." if silent else ""))


def code_refusal(lab, raw) -> Optional[str]:
    """A quick cloud cell (run_code) runs without asking, so in a notebook with rules for every run it runs only when it
    keeps each one: one that breaks a rule is proposed with run_experiment for the head's review, and one that doesn't
    answer is told which rules to answer. None: it may run."""
    from .labs import run_rules_of
    rules = run_rules_of(lab)
    if not rules:
        return None
    answers = align_answers(rules, rules_in(raw))
    og = off_goal({"rule_answers": answers})
    if not og:
        return None
    silent = [f"{i} ({a['rule']})" for i, a in enumerate(answers, 1) if a["keeps"] is None]
    broke = [i for i, a in enumerate(answers, 1) if a["keeps"] is False]
    return (f"This cell is off-goal: it {og} of the rules every run in this notebook must keep, so it doesn't run without "
            f"{lab['head']}'s review. Nothing ran. "
            + (f"Answer rule{'s' if len(silent) > 1 else ''} {and_list(silent, 3)} in rules (one {{keeps, why}} per rule, in order), then run it again."
               if silent and not broke else
               "Propose it with run_experiment, with your answers in rules: the head reviews it before it runs, or change it so it keeps every rule."))


class ExperimentError(Exception):
    pass


class RuleAnswerIn(BaseModel):
    """A run's answer to one of its notebook's rules for every run: does it keep it, and why, in one line."""
    keeps: bool
    why: str = ""

    @field_validator("why", mode="before")
    @classmethod
    def _one_line(cls, v):
        return " ".join(str(v or "").split())[:RULE_WHY_MAX]


def rules_in(raw) -> Optional[list]:
    """An agent's rules argument, read leniently (a tool call's JSON): [{keeps, why}] in order, a bare true or false for
    one; None when it gave none. An answer that isn't readable is no answer (keeps None, so it shows as not said)."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raw = [raw]
    out = []
    for a in raw[:3]:
        if isinstance(a, bool):
            a = {"keeps": a}
        if not isinstance(a, dict) or not isinstance(a.get("keeps"), bool):
            break
        out.append(RuleAnswerIn(keeps=a["keeps"], why=a.get("why") or ""))
    return out


class ExperimentIn(BaseModel):
    lab: Optional[str] = None                  # the lab it is for: its id (lab_…)
    thread: Optional[int] = None               # ...or its number
    title: str = Field(min_length=1, max_length=120)
    code: str = Field(min_length=1)
    filename: str = "main.py"
    preset: str = "python"
    requirements: list[str] = Field(default_factory=list, max_length=40)
    inputs: list[str] = Field(default_factory=list, max_length=10)
    minutes: int = 10
    runner: Optional[str] = None
    why: Optional[str] = Field(default=None, max_length=1000)
    task: Optional[int] = None                 # the lab task it was proposed for: its result goes back there
    hypothesis: Optional[str] = Field(default=None, max_length=40)   # an idea of the lab's with a locked test: its METRIC lines count
    network: bool = False                      # it needs the internet (to download a public dataset): the approver sees why
    replaces: Optional[str] = Field(default=None, max_length=40)     # a code cell edited: the run it is a new version of
    from_run: Optional[str] = Field(default=None, max_length=40)     # a variant: the run whose code it starts from (lineage.py)
    builds_on: Optional[list[str] | str] = None                      # runs it builds on, named by the agent (checked: lineage.py)
    models: list[str] = Field(default_factory=list, max_length=5)    # AI providers it calls through the hub (modelcalls.py)
    model_cap: Optional[float] = Field(default=None, ge=0.01, le=100)  # dollars its model calls may spend (left out: $2)
    model_ids: list[str] = Field(default_factory=list, max_length=10)  # the exact models it calls: only those (see model_ids_of)
    pilot: bool = False                        # a pilot: it checks the code and data work; its numbers count toward nothing
    rules: Optional[list[RuleAnswerIn]] = Field(default=None, max_length=3)  # its answer to each of the notebook's rules for every run


class SwitchIn(BaseModel):
    """A run's tested models, changed: a new version of it with these instead (old id → new id)."""
    to: dict[str, str] = Field(min_length=1, max_length=10)


class MachineIn(BaseModel):
    """What a runner says about the machine it runs on, when it starts. All of it is the runner's own report."""
    os: str = Field(default="", max_length=60)
    arch: str = Field(default="", max_length=30)
    cpus: Optional[int] = Field(default=None, ge=0, le=100_000)
    memory_gb: Optional[float] = Field(default=None, ge=0, le=1_000_000)
    gpus: list[str] = Field(default_factory=list, max_length=16)
    docker: bool = False                 # runs each experiment in a fresh container
    release: Optional[int] = Field(default=None, ge=0, le=100_000)


class ApproveIn(BaseModel):
    runner: Optional[str] = None
    minutes: Optional[int] = Field(default=None, ge=1, le=100_000)   # a lower time limit than it asked for (never higher)
    anyway: bool = False             # an off-goal run (it breaks a rule for every run, or doesn't say): run it all the same


class ClaimIn(BaseModel):
    """What the claiming runner can do, said at the moment it claims (not what some earlier process said)."""
    docker: bool = False
    release: Optional[int] = Field(default=None, ge=0, le=100_000)


class LogIn(BaseModel):
    text: str = Field(default="", max_length=200_000)
    at: Optional[int] = Field(default=None, ge=0)   # helper release 17 on: where this part starts in what the run printed


class FinishIn(BaseModel):
    exit_code: Optional[int] = None
    error: Optional[str] = Field(default=None, max_length=2000)
    outputs: list[str] = Field(default_factory=list, max_length=OUTPUTS_MAX)


def clock(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}h {s % 3600 // 60}m" if s >= 3600 else f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"


# a model call the code names in its own words: bm.model("gemini", "gemini-3-flash-preview", ...)
# A run that asks for the internet only to download Hugging Face models (hub_models): the hub brings them into the lab
# instead, so the run needs no internet and starts on autopilot. Anything else it might reach keeps it as it asked.
HF_LOAD = re.compile(r"\b(from_pretrained|snapshot_download|hf_hub_download|pipeline)\s*\(")
HF_ID = re.compile(r"^[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}$")
STR = r"""["']([^"'\n]{1,200})["']"""
ASSIGN = re.compile(r"^\s*([A-Za-z_]\w*)\s*=\s*" + STR + r"\s*(?:#.*)?$", re.M)
NOT_A_MODEL = re.compile(r"\.(?:json|jsonl|csv|tsv|parquet|arrow|txt|py|ipynb|pt|pth|bin|safetensors|h5|onnx|wav|mp3|flac|png|jpe?g|"
                         r"npy|npz|pkl|gz|zip|tar|md|ya?ml)$", re.I)
LOCAL_DIRS = {"data", "out", "outputs", "models", "results", "tmp", "checkpoints", "logs"}
OTHER_NET = re.compile(r"https?://(?!(?:www\.)?huggingface\.co/)|\bload_dataset\s*\(|\brequests\b|\burllib\b|\burlopen\b|"
                       r"\bhttpx\b|\baiohttp\b|\bsocket\b|\bwget\b|\bcurl\b|git\s+clone|pip\s+install|\bgdown\b|\bkaggle\b|"
                       r"subprocess|os\.system", re.I)
HUB_MODELS_MAX = 3            # models one proposal may have the hub check and bring in; more, and it goes in as it asked


def call_args(code: str, start: int) -> str:
    """The text inside a call's parentheses, from just after its "(" (nested ones kept), at most 600 characters."""
    depth, i = 1, start
    while i < len(code) and i - start < 600:
        ch = code[i]
        depth += ch == "("
        depth -= ch == ")"
        if not depth:
            return code[start:i]
        i += 1
    return code[start:i]


def hub_models(code: str) -> list:
    """The (Hugging Face model id, revision or None) pairs a run's code loads by name, when that is the only internet it
    could need: [] when it loads none by a name the hub can read (a literal, or a name set once to one), when one model is
    asked at two revisions, or when it might reach anything else (another site, a dataset, a package, a shell)."""
    if not code or OTHER_NET.search(code):
        return []
    names: dict = {}
    for m in ASSIGN.finditer(code):                   # MODEL = "org/name": set once only, or the hub can't say which
        names[m.group(1)] = None if m.group(1) in names else m.group(2)

    def value(arg: str):
        arg = arg.strip()
        lit = re.fullmatch(STR, arg)
        return lit.group(1) if lit else names.get(arg) if re.fullmatch(r"[A-Za-z_]\w*", arg) else None

    out: dict = {}
    for m in HF_LOAD.finditer(code):
        inner = call_args(code, m.end())
        first = re.match(r"\s*([^,()]+?)\s*(?:,|$)", inner)
        kw = dict(re.findall(r"\b(repo_id|model|pretrained_model_name_or_path|revision)\s*=\s*([^,()]+)", inner))
        repo = value(kw.get("model") or "") if m.group(1) == "pipeline" else \
            value(kw.get("repo_id") or kw.get("pretrained_model_name_or_path") or (first.group(1) if first and "=" not in first.group(1) else ""))
        if not repo or not HF_ID.match(repo) or ".." in repo or "--" in repo or NOT_A_MODEL.search(repo) \
                or repo.split("/")[0].lower() in LOCAL_DIRS:
            continue
        rev = value(kw["revision"]) if "revision" in kw else None
        if "revision" in kw and not (rev and re.fullmatch(r"[\w.-]{1,100}", rev)):
            return []                                   # a revision the hub can't read: it can't know which copy to bring
        if out.setdefault(repo, rev) != rev:
            return []
    return list(out.items())


LITERAL_CALL = re.compile(r"""\bbm\.model\(\s*["']([a-z]+)["']\s*,\s*["']([^"'\s]{1,160})["']""")
ANY_CALL = re.compile(r"\bbm\.model\(")


# OpenRouter's maker prefix for each company the hub calls directly: its copy of gpt-4o-mini is openai/gpt-4o-mini
OR_MAKER = {"openai": "openai", "gemini": "google", "claude": "anthropic", "grok": "x-ai"}


def openrouter_copy(provider: str, model: str) -> Optional[str]:
    """The OpenRouter id of a model a run calls directly (Claude's ids are spelt a little differently there, so the
    agent checks it against bm.models("openrouter"))."""
    return f"{OR_MAKER[provider]}/{model}" if provider in OR_MAKER and model and "/" not in model else None


def provider_of_id(model: str) -> Optional[str]:
    """The provider a model id belongs to: maker/model is OpenRouter's; else the company its name starts with."""
    from .modelcalls import FAMILY
    if "/" in model:
        return "openrouter"
    return next((p for p, rx in FAMILY.items() if p != "openrouter" and re.match(rx, model)), None)


def rewrite_models(code: str, to: dict, filename: str = "main.py") -> str:
    """The code with each bm.model call's model argument changed, all at once (a swap of A to B and B to C stays a
    swap), and nothing else: a label or a comment that happens to say the same name is left alone. Only Python the
    hub can read, where every call to a changed model names it in its own words; otherwise it refuses, rather than
    guess."""
    import ast
    if not filename.endswith(".py"):
        raise ExperimentError("Only a .py run's models can be switched here: edit the notebook's code to call the new model.")
    try:
        tree = ast.parse(code)
    except SyntaxError:
        raise ExperimentError("The hub can't read this code as Python, so it won't rewrite it: edit it to call the new model.") from None
    lines = code.splitlines(keepends=True)
    starts, at = [], 0
    for ln in lines:
        starts.append(at)
        at += len(ln)
    def offset(row, col):                          # ast's columns count UTF-8 bytes
        return starts[row - 1] + len(lines[row - 1].encode()[:col].decode(errors="ignore"))
    edits, seen = [], set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "model"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "bm"):
            continue
        arg = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "model"), None)
        if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
            continue
        if arg.value in to:
            if arg.lineno != arg.end_lineno:
                raise ExperimentError(f"The call to {arg.value} spans lines: edit it to call the new model.")
            a, b = offset(arg.lineno, arg.col_offset), offset(arg.end_lineno, arg.end_col_offset)
            src = code[a:b]
            if len(src) < 2 or src[0] not in "\"'" or src[-1] != src[0] or src[1:-1] != arg.value:
                raise ExperimentError(f"The call to {arg.value} isn't a plain string: edit it to call the new model.")
            edits.append((a, b, src[0] + to[arg.value] + src[0]))
            seen.add(arg.value)
            # a model of another company (gpt-4o-mini to OpenRouter's openai/gpt-4o-mini): the call goes there too
            who = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "provider"), None)
            goes = provider_of_id(to[arg.value])
            plain = isinstance(who, ast.Constant) and isinstance(who.value, str)
            if goes and not plain:
                raise ExperimentError(f"The call to {arg.value} doesn't name its company as a plain string: edit it to call the new model.")
            if goes and who.value.lower() != goes:
                if who.lineno != who.end_lineno:
                    raise ExperimentError(f"The call to {arg.value} spans lines: edit it to call the new model.")
                a2, b2 = offset(who.lineno, who.col_offset), offset(who.end_lineno, who.end_col_offset)
                src2 = code[a2:b2]
                if len(src2) < 2 or src2[0] not in "\"'" or src2[-1] != src2[0] or src2[1:-1] != who.value:
                    raise ExperimentError(f"The call to {arg.value} doesn't name its company as a plain string: edit it to call the new model.")
                edits.append((a2, b2, src2[0] + goes + src2[0]))
    missing = [m for m in to if m not in seen]
    if missing:
        raise ExperimentError(f"No bm.model call names {', '.join(missing)} in its own words, so the hub can't switch it: edit the code.")
    for a, b, new in sorted(edits, reverse=True):
        code = code[:a] + new + code[b:]
    return code


def models_words(models: list, cap, whose: str = "your", ids: Optional[list] = None) -> str:
    """What the approver reads: "calls Gemini (gemini-3-flash-preview) and GPT with your keys, up to $2.00"."""
    from .modelcalls import cap_of, label
    by = {}
    for m in ids or []:
        by.setdefault(provider_of_id(m), []).append(m)
    names = [label(p) + (f" ({', '.join(by[p])})" if by.get(p) else "") for p in models]
    said = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    owner = whose if whose in ("your", "their") else f"{whose}'s"
    return f"calls {said} with {owner} key{'s' if len(names) > 1 else ''}, up to ${cap_of(cap):.2f}"


class Experiments:
    def __init__(self, hub):
        """hub: store, now, SYSTEM, can_see, person_of, lab_changed, files, and labs (set once it exists)."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):            # one statement at a time: executescript would end the transaction
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(experiments)")}
            if "task" not in cols:
                c.execute("ALTER TABLE experiments ADD COLUMN task INTEGER")
            c.execute("CREATE INDEX IF NOT EXISTS experiments_by_task ON experiments(task, created)")
            if "network" not in cols:
                c.execute("ALTER TABLE experiments ADD COLUMN network INTEGER NOT NULL DEFAULT 0")
            if "cloud_by" not in cols:                # sent to a member's own cloud (labs.lab_machines): their Modal pays
                c.execute("ALTER TABLE experiments ADD COLUMN cloud_by TEXT")
            if "again_of" not in cols:                # a run of the same code and inputs, to see the result hold
                c.execute("ALTER TABLE experiments ADD COLUMN again_of TEXT")
            if "sealed_only" not in cols:             # approved on the promise of no internet: only a runner that keeps it
                c.execute("ALTER TABLE experiments ADD COLUMN sealed_only INTEGER NOT NULL DEFAULT 0")
            if "direct" not in cols:                  # a person approved it to run outside Docker on the head's server, seeing so
                c.execute("ALTER TABLE experiments ADD COLUMN direct INTEGER NOT NULL DEFAULT 0")
            if "outside" not in cols:                 # it ran outside Docker there: its numbers can't be held to a sealed machine
                c.execute("ALTER TABLE experiments ADD COLUMN outside INTEGER NOT NULL DEFAULT 0")
            if "spec" not in cols:                    # the cloud machine it ran on: cores, memory, GPU (sandbox.spec_of)
                c.execute("ALTER TABLE experiments ADD COLUMN spec TEXT")
            if "staged" not in cols:                  # the files it was given, by content: what a run again must match
                c.execute("ALTER TABLE experiments ADD COLUMN staged TEXT")
            if "replaces" not in cols:                # an edited code cell: the run (ex_… or code_run:N) this is a new version of
                c.execute("ALTER TABLE experiments ADD COLUMN replaces TEXT")
            if "models" not in cols:                  # the AI providers it calls with its approver's keys, through the hub
                c.execute("ALTER TABLE experiments ADD COLUMN models TEXT")
            if "model_cap" not in cols:               # and the dollars those calls may spend
                c.execute("ALTER TABLE experiments ADD COLUMN model_cap REAL")
            if "from_run" not in cols:                # a variant: a branch from another run, not a new version of it
                c.execute("ALTER TABLE experiments ADD COLUMN from_run TEXT")
            if "model_ids" not in cols:               # the exact models its calls may use (NULL: any of its providers')
                c.execute("ALTER TABLE experiments ADD COLUMN model_ids TEXT")
            if "pilot" not in cols:                   # said to be a pilot by its proposer: it never counts toward an idea
                c.execute("ALTER TABLE experiments ADD COLUMN pilot INTEGER NOT NULL DEFAULT 0")
            if "warnings" not in cols:                # what it will miss on its machine, said when proposed: packages, models
                c.execute("ALTER TABLE experiments ADD COLUMN warnings TEXT")
            if "asked_minutes" not in cols:           # what it asked for, when its approver lowered its time limit
                c.execute("ALTER TABLE experiments ADD COLUMN asked_minutes INTEGER")
            if "rule_answers" not in cols:            # its answer to each rule for every run (NULL: the notebook had none)
                c.execute("ALTER TABLE experiments ADD COLUMN rule_answers TEXT")
            from . import lineage
            lineage.setup(c)                          # where each run came from: versions, variants, builds-on, checks
        self._last_news: dict = {}
        self._news_timers: dict = {}
        self._news_lock = threading.Lock()

    def _notify_log(self, eid: str, thread: int) -> None:
        """Tell open apps about new run output (called after the log write commits): right away if >1.5 s since the last
        wake, else once after the 1.5 s window so the tail of a burst never goes dark until the next line or the 60 s fallback."""
        now_m = time.monotonic()
        with self._news_lock:
            wait = 1.5 - (now_m - self._last_news.get(eid, 0))
            if wait <= 0:
                t = self._news_timers.pop(eid, None)
                self._last_news[eid] = now_m
                immediate = True
            else:
                t = None
                immediate = False
                if eid not in self._news_timers:
                    holder = [None]
                    def flush():
                        with self._news_lock:
                            if self._news_timers.get(eid) is not holder[0]:
                                return
                            self._news_timers.pop(eid, None)
                            self._last_news[eid] = time.monotonic()
                        try:
                            with self.hub.store.ro() as rc:
                                self.hub.lab_changed(rc, thread)
                        except Exception:
                            pass
                    timer = threading.Timer(wait, flush)
                    timer.daemon = True
                    holder[0] = timer
                    self._news_timers[eid] = timer
                    timer.start()
        if t:
            t.cancel()
        if immediate:
            with self.hub.store.ro() as rc:
                self.hub.lab_changed(rc, thread)

    def _clear_news(self, eid: str) -> None:
        with self._news_lock:
            t = self._news_timers.pop(eid, None)
            self._last_news.pop(eid, None)
        if t:
            t.cancel()

    # ------------------------------------------------------------ reading
    def in_lab(self, thread: int, runner: Optional[str], cloud_by: Optional[str] = None) -> bool:
        """The run has its lab's files in data/: in the lab's cloud, on the machine its head chose for the lab, or on a
        machine a member offered it and the head took (a member's cloud, or their computer)."""
        with self.hub.store.ro() as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='labs'").fetchone():
                return False
            if runner == CLOUD_RUNNER and cloud_by:
                return True
            offered = bool(runner) and self.offered(c, thread, runner)
            pool = self.lab_pool(c, thread)
        return bool(runner and (offered or runner in pool))

    def offered(self, c, thread: int, machine: str):
        """A member's machine the head took for this notebook (labs.lab_machines), else None."""
        labs = getattr(self.hub, "labs", None)
        return labs.accepted_machine(c, thread, machine) if labs else None

    def row(self, c, eid: str):
        r = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
        if not r:
            raise ExperimentError(f"No experiment {eid}.")
        return r

    def out(self, r, full: bool = True, files: bool = True) -> dict:
        """files: whether the run has its lab's files (lab_files), which opens the database again: a notebook read,
        which shows hundreds of runs and doesn't say it, leaves it out."""
        p = PRESETS.get(r["preset"], {})
        d = {"id": r["id"], "thread": r["thread"], "title": r["title"], "why": r["why"],
             "proposed_by": r["proposed_by"], "filename": r["filename"], "preset": r["preset"],
             "preset_label": p.get("label", r["preset"]), "gpu": bool(p.get("gpu")),
             "requirements": json.loads(r["requirements"]), "inputs": json.loads(r["inputs"]), "minutes": r["minutes"],
             "runner": r["runner"], "status": r["status"], "approved_by": r["approved_by"],
             "started": r["started"], "finished": r["finished"], "exit_code": r["exit_code"], "error": r["error"],
             "stop_requested": bool(r["stop_requested"]), "outputs": json.loads(r["outputs"]),
             "seconds": round((r["finished"] or self.hub.now()) - r["started"], 1) if r["started"] else None,
             "created": r["created"], "task": r["task"] if "task" in r.keys() else None,
             "network": bool(r["network"]) if "network" in r.keys() else False,
             "replaces": r["replaces"] if "replaces" in r.keys() else None,
             "from_run": r["from_run"] if "from_run" in r.keys() else None,
             "models": json.loads(r["models"] or "[]") if "models" in r.keys() else [],
             "model_cap": r["model_cap"] if "model_cap" in r.keys() else None,
             "model_ids": json.loads(r["model_ids"]) if "model_ids" in r.keys() and r["model_ids"] else None,
             "cloud_by": r["cloud_by"] if "cloud_by" in r.keys() else None,
             "pilot": bool(r["pilot"]) if "pilot" in r.keys() else False,
             "warnings": json.loads(r["warnings"]) if "warnings" in r.keys() and r["warnings"] else [],
             "asked_minutes": r["asked_minutes"] if "asked_minutes" in r.keys() else None,
             "rules": answers_of(r), "off_goal": off_goal(r),
             # a running run: seconds since its last output (or its start), so a run that went silent can say so
             "quiet": round(self.hub.now() - r["last_beat"]) if r["status"] == "running" and r["last_beat"] else None}
        if "outside" in r.keys() and r["outside"]:   # informs, never blocks: said on its cell, in the gates and to a rival check
            d["ran_outside"], d["notice"] = True, OUTSIDE_NOTICE
        if r["status"] == "proposed":
            w = self.outside_words_of(r)
            if w:
                d["outside_words"] = w                 # said before its OK, wherever the OK is given
        if files:
            d["lab_files"] = self.in_lab(r["thread"], r["runner"], d["cloud_by"])
        m = machine_of(r, d["seconds"])
        if m:
            d["machine"] = m
        if d["models"]:
            from .modelcalls import label
            d["model_words"] = models_words(d["models"], d["model_cap"], ids=d["model_ids"])
            d["model_labels"] = [label(p) for p in d["models"]]
        if full:
            d["code"] = r["code"]
            d["log"] = r["log"]
        return d

    def outside_words_of(self, r) -> Optional[str]:
        """What a run waiting for its OK would do on the head's own server run without Docker, or None (it goes elsewhere,
        or calls models: those run on Modal)."""
        cloud = getattr(self.hub, "cloud", None)
        if not cloud or (r["runner"] and r["runner"] != CLOUD_RUNNER) or ("models" in r.keys() and json.loads(r["models"] or "[]")):
            return None
        with self.hub.store.ro() as c:
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (r["thread"],)).fetchone()
        return cloud.outside(lab).get("outside") if lab and own_server(lab) else None

    def may_see(self, c, me: dict, r) -> bool:
        return r["runner"] == me["handle"] or (self.hub.can_see(c, me["handle"], r["thread"]) and not self.blind(c, me, r))

    def may_decide(self, c, me: dict, r) -> bool:
        """Approve, decline or stop a run: whoever may see it, and the person whose machine runs this lab's runs (they
        decide what runs on it, blind step or not)."""
        if self.may_see(c, me, r):
            return True
        if not self.hub.can_see(c, me["handle"], r["thread"]):
            return False
        rn = r["runner"] or self.lab_runtime(c, r["thread"])
        return bool(rn) and rn != CLOUD_RUNNER and self.is_runner(c, rn) and self.hub.person_of(c, rn) == me["handle"]

    def blind(self, c, me: dict, r, task: Optional[int] = None) -> bool:
        """A blind step: another member's run in it waits until the step ends, as in the notebook (labs.run_hidden)."""
        labs = getattr(self.hub, "labs", None)
        return bool(labs) and labs.run_hidden(c, r["thread"], r["task"] if "task" in r.keys() else None, me["handle"], task)

    def get(self, me: dict, eid: str) -> dict:
        """One run, in full. Only the sweep writes; the run is read outside the write lock: a run with a long log and
        hundreds of model calls once held it for seconds on every look, and every agent's request waited behind it."""
        with self.hub.store.tx() as c:
            self.sweep(c)
        with self.hub.store.ro() as c:
            r = self.row(c, eid)
            if not self.may_see(c, me, r):
                raise ExperimentError(f"No experiment {eid}.")
            d = self.out(r)
            d["sealed"] = self.sealed(c, r)
            d["again"] = compare(c, r)
            d["runs_again"] = [x["id"] for x in c.execute("SELECT id FROM experiments WHERE again_of=? ORDER BY created", (eid,))]
            if d["models"]:                           # its model calls: the record of each, never the bodies
                from .modelcalls import LOG_SHOWN, call_log, has_table, log_sha256, summary
                d["model_calls"] = summary(c, eid)
                d["model_call_log"] = call_log(c, eid, 0, LOG_SHOWN)       # the first ones; the rest by page
                d["model_call_log_total"] = (c.execute("SELECT COUNT(*) FROM model_calls WHERE experiment=?", (eid,)).fetchone()[0]
                                             if has_table(c) else 0)
                d["model_call_log_sha256"] = log_sha256(c, eid)
            return d

    def model_calls(self, me: dict, eid: str, start: int = 0) -> dict:
        """A page of a run's model-call log (PAGE calls from `start`), with the total and the whole log's sha256."""
        from .modelcalls import PAGE, call_log, has_table, log_sha256
        with self.hub.store.ro() as c:
            r = self.row(c, eid)
            if not self.may_see(c, me, r):
                raise ExperimentError(f"No experiment {eid}.")
            total = c.execute("SELECT COUNT(*) FROM model_calls WHERE experiment=?", (eid,)).fetchone()[0] if has_table(c) else 0
            return {"start": max(0, start), "total": total, "calls": call_log(c, eid, max(0, start), PAGE),
                    "sha256": log_sha256(c, eid)}

    def sealed(self, c, r) -> bool:
        """Can this run be kept off the internet where it runs? The cloud machine: always. Someone's own computer: only
        when its runner uses containers (then the code runs with no network once its packages are in)."""
        return self.runner_sealed(c, r["runner"] or self.lab_runtime(c, r["thread"]))

    def runner_sealed(self, c, rn) -> bool:
        if rn == CLOUD_RUNNER:
            return True
        m = self.machine(c, rn) if rn else None
        return bool(m and m.get("docker") and (m.get("release") or 0) >= SEALED_RELEASE)

    def again(self, me: dict, eid: str) -> dict:
        """Run a finished experiment again: the same code, packages, inputs, limits and machine. It's proposed like any
        run, and approved at once when the person asking is the one who approves runs there."""
        if me["role"] != "human":
            raise ExperimentError("A person asks for a run again.")
        with self.hub.store.ro() as c:
            r = self.row(c, eid)
            if not self.may_see(c, me, r):
                raise ExperimentError(f"No experiment {eid}.")
            if r["status"] in ("proposed", "approved", "running"):
                raise ExperimentError("It hasn't finished yet.")
            if r["again_of"]:
                eid = r["again_of"]                   # again of an again: compare with the first run
                r = self.row(c, eid)
            now_on = self.lab_runtime(c, r["thread"])
            payer = r["cloud_by"]
            if payer and not self.offered(c, r["thread"], f"cloud:{payer}"):
                raise ExperimentError(f"The first run was on {payer}'s cloud, which this notebook no longer has, "
                                      "so it wouldn't be the same run.")
            if r["runner"] == CLOUD_RUNNER and not payer and CLOUD_RUNNER not in self.lab_pool(c, r["thread"]):
                raise ExperimentError(f"The first run was on the cloud machine; this lab now runs on {now_on or 'no machine'}, "
                                      "so it wouldn't be the same run. Switch the lab back to the cloud to run it again.")
        body = ExperimentIn(thread=r["thread"], title=r["title"], code=r["code"], filename=r["filename"], preset=r["preset"],
                            requirements=json.loads(r["requirements"]), inputs=json.loads(r["inputs"]), minutes=r["minutes"],
                            runner=CLOUD_RUNNER if r["runner"] == CLOUD_RUNNER and not payer else None if r["runner"] in (None, CLOUD_RUNNER) else r["runner"],
                            network=bool(r["network"]),
                            models=json.loads(r["models"] or "[]"), model_cap=r["model_cap"],
                            why=f"Again: the same code and inputs as {eid}, to see whether the numbers hold.")
        x = self.propose(me["handle"], body, again_of=eid)
        try:
            return self.approve(me, x["id"], f"cloud:{payer}" if payer else None)   # the same cloud account, or it waits
        except ExperimentError:
            return self.get(me, x["id"])           # someone else approves where it runs: it waits for them

    def runners_of(self, c, person: str) -> list:
        """The machines a person's runners run on: agents with the experiment capability that work for them."""
        rows = c.execute("SELECT handle, caps, last_seen FROM agents WHERE role='agent' ORDER BY last_seen DESC").fetchall()
        return [r["handle"] for r in rows if CAPABILITY in json.loads(r["caps"] or "[]") and self.hub.person_of(c, r["handle"]) == person]

    def machine(self, c, handle: str) -> Optional[dict]:
        """A runner as a place code runs: on or off, busy with what, and what it said about its machine."""
        a = c.execute("SELECT handle, last_seen, caps, role FROM agents WHERE handle=?", (handle,)).fetchone()
        if not a or a["role"] != "agent" or CAPABILITY not in json.loads(a["caps"] or "[]"):
            return None
        m = c.execute("SELECT info, updated FROM runner_machines WHERE handle=?", (handle,)).fetchone()
        info = json.loads(m["info"]) if m else {}
        busy = c.execute("SELECT id, title FROM experiments WHERE runner=? AND status='running' ORDER BY started LIMIT 1",
                         (handle,)).fetchone()
        queued = c.execute("SELECT COUNT(*) FROM experiments WHERE runner=? AND status='approved'", (handle,)).fetchone()[0]
        return {"handle": handle, "online": bool(a["last_seen"]) and self.hub.now() - a["last_seen"] < ONLINE_FOR,
                "last_seen": a["last_seen"], "busy": {"id": busy["id"], "title": busy["title"]} if busy else None,
                "queued": queued, "os": info.get("os") or None, "arch": info.get("arch") or None, "cpus": info.get("cpus"),
                "memory_gb": info.get("memory_gb"), "gpus": info.get("gpus") or [], "docker": info.get("docker"),
                "release": info.get("release"), "reported": m["updated"] if m else None}

    def machines(self, person: str) -> list:
        with self.hub.store.ro() as c:
            return [x for x in (self.machine(c, h) for h in self.runners_of(c, person)) if x]

    def hello(self, me: dict, body: MachineIn) -> dict:
        with self.hub.store.tx() as c:
            if not self.is_runner(c, me["handle"]):
                raise ExperimentError("Only a BouncingMoon runner reports its machine (cli.py runner).")
            info = body.model_dump()
            info["gpus"] = [" ".join(g.split())[:80] for g in body.gpus if g.strip()]
            c.execute("INSERT INTO runner_machines(handle, info, updated) VALUES (?,?,?) ON CONFLICT(handle) DO UPDATE"
                      " SET info=excluded.info, updated=excluded.updated", (me["handle"], json.dumps(info), self.hub.now()))
            return self.machine(c, me["handle"])

    def lab_runtime(self, c, thread: int) -> Optional[str]:
        """The machine a lab runs its experiments on, if its head chose one."""
        try:
            r = c.execute("SELECT runtime FROM labs WHERE thread=?", (thread,)).fetchone()
        except Exception:
            return None
        return (r["runtime"] or None) if r else None

    def lab_pool(self, c, thread: int) -> list:
        """Every machine a lab may run on, its default first (labs.machines_of): "cloud" and its head's computers."""
        try:
            r = c.execute("SELECT * FROM labs WHERE thread=?", (thread,)).fetchone()
        except Exception:
            return []
        from .labs import machines_of
        return machines_of(r) if r else []

    def place(self, c, lab, r, skip: tuple = (), now_only: bool = False, sealed: bool = False) -> Optional[str]:
        """Where a run that names no machine goes, among its lab's machines: one that calls models, or loads one of the
        lab's (data/models/), only in the cloud (the hub keeps the keys there, and copies models in there), a GPU run only where there is a GPU (the cloud has one); of the rest, a connected
        computer with nothing to do, then the cloud, then the connected computer with the shortest queue, and last one
        that isn't connected (the run waits for it). None: none of the lab's machines can take it."""
        from .labs import machines_of
        models = "models" in r.keys() and bool(json.loads(r["models"] or "[]"))
        lab_model = self.loads_lab_model(c, lab, r)
        gpu = bool(PRESETS.get(r["preset"], {}).get("gpu"))
        cloud = getattr(self.hub, "cloud", None)
        best = None
        for i, h in enumerate(machines_of(lab)):
            if h in skip:
                continue
            if h == CLOUD_RUNNER:
                if not (cloud and cloud.runs_ready(lab, models)) or cloud.lab_left(c, lab) < max(60, (r["minutes"] or 0) * 60):
                    continue
                if gpu and not models and own_server(lab) and not cloud.ssh.gpu(lab["head"]):
                    continue                    # the head's own server, with no GPU Docker can reach
                rank = (1, 0)
            else:
                if models or lab_model or self.hub.person_of(c, h) != lab["head"]:
                    continue
                m = self.machine(c, h)
                if not m or (gpu and not m["gpus"]) or (sealed and not self.runner_sealed(c, h)):
                    continue
                load = m["queued"] + (1 if m["busy"] else 0)
                rank = (0, 0) if m["online"] and not load else (2, load) if m["online"] else (3, load)
                if now_only and not m["online"]:
                    continue
            if best is None or (rank, i) < best[0]:
                best = ((rank, i), h)
        return best[1] if best else None

    def loads_lab_model(self, c, lab, r) -> bool:
        """The run's code names one of the lab's models (fetch_model) by its folder: only the cloud copies those in."""
        dc = getattr(self.hub, "datachecks", None)
        code = (r["code"] or "") if "code" in r.keys() else ""
        if not dc or "data/models/" not in code:
            return False
        from .datasources import model_folder
        return any(f"data/models/{model_folder(repo)}" in code for repo in dc.models(c, lab["id"]))

    def is_runner(self, c, h: str) -> bool:
        r = c.execute("SELECT role, caps FROM agents WHERE handle=?", (h,)).fetchone()
        return bool(r) and r["role"] == "agent" and CAPABILITY in json.loads(r["caps"] or "[]")

    # ------------------------------------------------------------ proposing
    def models_unnamed(self, c, lab, code: str) -> list:
        """Code that loads models from data/models/ but doesn't name some of the lab's models (sandbox.stage_models copies
        only the ones it names): their folders, so the agent hears it at proposal, not from a run that fails at loading."""
        dc = getattr(self.hub, "datachecks", None)
        if not dc or not lab or not code or "data/models" not in code:
            return []
        from .datasources import code_names_model, model_folder
        try:
            have = dc.models(c, lab["id"])
        except Exception:
            return []
        return [model_folder(repo) for repo in have if not code_names_model(code, repo)]

    def models_over_cap(self, c, lab, code: str) -> tuple:
        """(the lab's models the code names that won't fit on a cloud machine, GB they come to): sandbox.stage_models
        copies them in the lab's order until the 3 GB one machine gets, and leaves the rest out (Dec 18: v7b's two hosts)."""
        dc = getattr(self.hub, "datachecks", None)
        if not dc or not lab or not code:
            return [], 0.0
        from .datasources import code_names_model, model_folder
        from .sandbox import MODELS_STAGE_MAX
        try:
            have = dc.models(c, lab["id"])
        except Exception:
            return [], 0.0
        used, total, over = 0, 0, []
        for repo, mdl in have.items():
            if not code_names_model(code, repo):
                continue
            size = sum(p[3] for p in mdl["files"])
            total += size
            if used + size > MODELS_STAGE_MAX:
                over.append(model_folder(repo))
            else:
                used += size
        return over, total / 2 ** 30

    def propose(self, me: str, body: ExperimentIn, again_of: Optional[str] = None) -> dict:
        title = " ".join(body.title.split())
        if len(body.code) > CODE_MAX:
            raise ExperimentError(f"The code is too long (over {CODE_MAX:,} characters). Split it, or put data in an input file.")
        if not FILENAME_RE.match(body.filename or ""):
            raise ExperimentError("filename must be a plain name ending in .py or .ipynb, like main.py or analysis.ipynb.")
        if body.filename.endswith(".ipynb"):
            try:
                nb = json.loads(body.code)
                assert isinstance(nb, dict) and isinstance(nb.get("cells"), list)
            except (ValueError, AssertionError):
                raise ExperimentError("A .ipynb must be a notebook's JSON (with its cells). For plain code, use main.py.")
        broken = syntax_problem(body.code, body.filename)
        if broken:
            nb = body.filename.endswith(".ipynb")
            raise ExperimentError(f"Python can't read this code, so it would fail on the machine "
                                  + ("when that cell runs" if nb else "before doing anything") + f": {broken}. "
                                  "Nothing was sent for approval. Fix it and submit the run again. Before you do, check "
                                  + ("every code cell reads, not just the one you changed." if nb else
                                     "the whole script compiles (python -m py_compile), not just the part you changed."))
        if body.preset not in PRESETS:
            raise ExperimentError(f"preset must be one of: {', '.join(PRESETS)}.")
        if not 1 <= body.minutes <= MINUTES_MAX:
            raise ExperimentError(f"minutes must be 1 to {MINUTES_MAX}.")
        reqs = [" ".join(x.split()) for x in body.requirements if x.strip()]
        bad = [x for x in reqs if not PACKAGE_RE.match(x) or x.startswith("-")]
        if bad:
            raise ExperimentError(f"Not a package name: {bad[0][:60]}. List packages like pandas or numpy==2.1.")
        if body.runner and body.runner.strip().lower() == CLOUD_RUNNER and body.runner != CLOUD_RUNNER:
            body = body.model_copy(update={"runner": CLOUD_RUNNER})     # "Cloud", as the notebook's machines list shows it
        models = self.models_of(body)
        self.fetch_listing(body)                       # any network first: the transaction below holds the hub's writes
        if body.network and again_of is None and not body.replaces:
            self.models_instead(me, body)
        if body.replaces and body.from_run:
            raise ExperimentError("A run is a new version of one run (replaces) or a variant of one (from_run), not both.")
        hub = self.hub
        from . import lineage
        with hub.store.tx() as c:
            lab = (c.execute("SELECT * FROM labs WHERE id=?", (body.lab,)).fetchone() if body.lab else
                   c.execute("SELECT * FROM labs WHERE thread=?", (body.thread,)).fetchone() if body.thread is not None else None)
            if not lab or not hub.can_see(c, me, lab["thread"]):
                raise ExperimentError(f"No lab {body.lab or body.thread} that you're in. Pass lab: the lab's id (lab_…).")
            thread = lab["thread"]
            try:                                                    # what it says it comes from: runs in this lab it can see
                named = lineage.named(c, hub.labs, lab, me, body.builds_on)
                parent = lineage.visible(c, hub.labs, lab, me, body.from_run) if body.from_run else None
            except lineage.LineageError as e:
                raise ExperimentError(str(e)) from None
            if body.from_run and not parent:
                raise ExperimentError(f"from_run: {body.from_run[:40]} isn't a run in this lab that you can see.")
            lab_machine = self.lab_runtime(c, thread)               # the lab's default machine, unless the agent named one
            pool = self.lab_pool(c, thread)
            # several machines: left unnamed, it goes to whichever is free when it's approved (place); one: that one
            runner = body.runner or (lab_machine if len(pool) == 1 and lab_machine and self.is_runner(c, lab_machine) else None)
            own_machine = bool(pool) and (runner is None or runner in pool)
            for mid in body.inputs:
                # a lab's file goes to the machine its head chose for the lab, never to someone else's
                f = hub.labs.has_file(c, lab["id"], mid)
                if f and not f["revoked"] and own_machine:
                    continue
                if f and lab_machine and f["created_by"] != me:
                    raise ExperimentError(f"Input {mid[:40]} is one of the lab's files: it goes only to the lab's machines "
                                          f"({', '.join(pool)}), the ones its head chose. Leave runner out, or name one of those.")
                try:
                    if hub.files.check_access(me, mid)["revoked"]:
                        raise ExperimentError("removed")
                except Exception:
                    raise ExperimentError(f"Input {mid[:40]} isn't a file in a lab of yours (use a file id from lab_files, m_…).")
            if runner == CLOUD_RUNNER and CLOUD_RUNNER not in pool:
                raise ExperimentError("This lab doesn't run in the cloud. Leave runner out, or name one of its machines: " + (", ".join(pool) or "it has none yet") + ".")
            if runner and runner != CLOUD_RUNNER and not self.is_runner(c, runner):
                raise ExperimentError(f"{runner} isn't a BouncingMoon runner. Leave runner out to let the approver pick a machine.")
            approver = hub.person_of(c, runner) if runner and runner != CLOUD_RUNNER else hub.person_of(c, me)
            if (not runner and pool) or runner == CLOUD_RUNNER:  # the lab's own machines are its head's: its head approves
                approver = lab["head"]
            said_ok = next((t for t in (title, body.why or "") if SAYS_APPROVED.search(t)), None)
            if said_ok and c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (me,)).fetchone():
                raise ExperimentError(f"Don't say this run is approved: nothing has approved it yet. It waits for {approver or lab['head']}'s "
                                      "OK, and they read your words next to the Approve button. Say what the run does and why it's "
                                      "worth their OK, then submit it again.")
            cloud_ok = CLOUD_RUNNER in pool and runner in (None, CLOUD_RUNNER)
            models, model_ids = self.model_ids_of(body, models, cloud_ok, lab["head"])
            if body.model_cap is not None and not models:
                raise ExperimentError("model_cap is for a run that calls models: name them in models, or call bm.model in the code.")
            self.through_openrouter(c, lab["head"], models, model_ids, body.code)
            sole = self._sole_test_task(c, me, lab) if (body.task is None and not body.pilot and not body.hypothesis
                                                        and not again_of and not body.replaces and not body.from_run) else None
            if sole:                                  # its one open task tests an idea: the run is that task's, and counts
                body = body.model_copy(update={"task": sole["id"]})
            mine = body.task if body.task is not None and c.execute(
                "SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone() and c.execute(
                "SELECT 1 FROM lab_tasks WHERE id=? AND owner=?", (body.task, me)).fetchone() else None
            twin = twin_paid_run(c, me, thread, mine, body.code, body.inputs, models, model_ids)
            if twin:
                raise ExperimentError(twin_words(twin))
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone():
                from .tasks import handed_off
                dup = handed_off(c, mine, me)
                if mine is None and c.execute("SELECT 1 FROM agents WHERE handle=? AND role='agent'", (me,)).fetchone():
                    # an agent that named no task: any open coordinating task of its in this lab whose handed-out work is
                    # still open holds the run (it could be that task's), and it is told to name the task it is for
                    for o in c.execute("SELECT id FROM lab_tasks WHERE lab=? AND owner=? AND status IN ('waiting','working') ORDER BY id",
                                       (lab["id"], me)).fetchall():
                        dup = handed_off(c, o["id"], me)
                        if dup:
                            dup += f" (This run named no task, and task {o['id']} is one of yours: name the task a run is for.)"
                            break
                if dup:
                    raise ExperimentError(dup)
            if models and not cloud_ok:
                raise ExperimentError("Model calls run only in the lab's cloud machine, where the hub keeps the keys out of the "
                                      "machine. " + ("Leave runner out: it goes to the cloud." if CLOUD_RUNNER in pool else
                                                     "The cloud isn't one of this lab's machines: its head can add it, or leave models out."))
            answers = self._answers(c, me, lab, body, again_of)
            eid = "ex_" + uuid.uuid4().hex[:10]
            now = hub.now()
            c.execute("INSERT INTO experiments(id,thread,proposed_by,title,why,filename,code,preset,requirements,inputs,"
                      "minutes,runner,status,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (eid, thread, me, title, body.why, body.filename, body.code, body.preset, json.dumps(reqs),
                       json.dumps(body.inputs), body.minutes, runner, "proposed", now, now))
            if body.network:
                c.execute("UPDATE experiments SET network=1 WHERE id=?", (eid,))
            if answers is not None:
                c.execute("UPDATE experiments SET rule_answers=? WHERE id=?", (json.dumps(answers), eid))
            cap = None
            if models:                                # in whole cents, rounded half up; left out, the default
                from .modelcalls import CAP_DEFAULT, cap_cents
                cap = cap_cents(CAP_DEFAULT if body.model_cap is None else body.model_cap) / 100
                c.execute("UPDATE experiments SET models=?, model_cap=?, model_ids=? WHERE id=?",
                          (json.dumps(models), cap, json.dumps(model_ids) if model_ids else None, eid))
            if again_of:
                c.execute("UPDATE experiments SET again_of=? WHERE id=?", (again_of, eid))
            old_title = None
            if body.replaces:                         # a new version of a cell's code: the old run stays, and still counts
                old_title = self._replaces(c, me, lab, body.replaces, eid)
            task = None
            if body.task is not None:                 # only a task of the proposer's, in this lab
                t = c.execute("SELECT t.status FROM lab_tasks t JOIN labs l ON l.id=t.lab WHERE t.id=? AND t.owner=? AND l.thread=?",
                              (body.task, me, thread)).fetchone() if c.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone() else None
                if t and t["status"] == "dropped":      # taken back: nothing of it waits for an OK (a new version included)
                    raise ExperimentError(f"Task {body.task} was taken back, so it gets no new runs. If this run is still worth "
                                          + ("doing, give it a new task." if me == lab["head"] else
                                             f"doing, ask {lab['head']} for a task to run it under."))
                if t and t["status"] == "stopped":
                    raise ExperimentError(f"Task {body.task} is stopped, so it gets no new runs until a person resumes it.")
                if t:
                    c.execute("UPDATE experiments SET task=? WHERE id=?", (body.task, eid))
                    task = body.task
            # what a run counts toward is fixed here, when it is proposed (GATE_RULES 2): a pilot counts toward no idea, so
            # never one under a task that tests an idea, nor one naming an idea; a chain question's run explores, so it
            # names no idea either (unless its task was itself given to test that idea)
            t_row = c.execute("SELECT * FROM lab_tasks WHERE id=?", (task,)).fetchone() if task is not None else None
            t_tests = t_row["hypothesis"] if t_row is not None and "hypothesis" in t_row.keys() else None
            if body.pilot and (t_tests or body.hypothesis):
                raise ExperimentError(f"A pilot's numbers count toward no idea, and task {task} tests {t_tests}: every run proposed "
                                      "for it counts toward that test. Leave out pilot to count it, or propose the pilot under "
                                      "a task that tests no idea." if t_tests else
                                      f"A pilot's numbers count toward no idea, so it can't name one: leave out pilot to count it "
                                      f"toward {body.hypothesis}, or leave out hypothesis.")
            if body.hypothesis and t_row is not None and body.hypothesis != t_tests and self._explores(c, lab, t_row):
                raise ExperimentError(f"Task {task} works on a question of the chain: its runs explore, and count toward no "
                                      f"verdict. Leave out hypothesis to explore, or ask {lab['head']} for a task that tests "
                                      f"{body.hypothesis}.")
            if parent:                                # a variant: its own experiment, branching from that run
                c.execute("UPDATE experiments SET from_run=? WHERE id=?", (parent["ref"], eid))
                lineage.link(c, lab["id"], eid, parent["ref"], "variant", me, now)
            if task is not None or named:             # what it builds on: named, or another's run opened in this task
                lineage.record(c, lab, task, me, eid, named, now)
            if body.hypothesis:                       # a run done to test an idea counts toward it, as a task's run does
                hy = getattr(hub, "hypotheses", None)
                if not hy:
                    raise ExperimentError("This hub can't link a run to an idea.")
                try:
                    hy.link_run(c, me, lab, body.hypothesis, eid)
                except Exception as e:
                    if type(e).__name__ != "HypothesisError":
                        raise
                    raise ExperimentError(str(e)) from None
            if body.pilot:
                c.execute("UPDATE experiments SET pilot=1 WHERE id=?", (eid,))
                self.one_pilot_each(c, lab, keep=eid)
            olds = [] if body.replaces or parent or again_of else earlier_versions(c, self.row(c, eid))
            if olds:                                  # v8 proposed while v6 and v7 still wait: v8 takes their place
                old_title = self._replaces(c, me, lab, olds[-1]["id"], eid)
                body = body.model_copy(update={"replaces": olds[-1]["id"]})
                self.supersede(c, olds[:-1], eid)
            drafted, counts_for = None, []
            tested = body.hypothesis or (task is not None and (c.execute("SELECT hypothesis FROM lab_tasks WHERE id=?", (task,)).fetchone() or {"hypothesis": None})["hypothesis"])
            if "METRIC" in body.code and not tested and not body.pilot and not again_of:
                ideas = getattr(hub, "ideas", None)       # it measures the question with no idea: the hub drafts one to lock with it
                hy = getattr(hub, "hypotheses", None)
                # unless a locked test already measures what it prints: then it counts toward that test, and no copy is
                # drafted. Only an agent's run of its own work: a person's code cell says itself which idea it tests (or
                # none), a variant counts only when linked (lineage.py), and a check's or a chain question's runs never count
                for hid in (ideas.covering(c, lab, body.code) if ideas and hy and not parent and self._covered_ok(c, me, lab, task) else []):
                    try:
                        hy.link_run(c, me, lab, hid, eid, how="covering")
                        counts_for.append(hid)
                    except Exception as e:
                        if type(e).__name__ != "HypothesisError":
                            raise
                if ideas and not counts_for:
                    drafted = ideas.for_run(c, me, lab, eid, body.code, title, replaces=body.replaces)
            where = f" on {runner}" if runner else ""
            text = ((f"New version of “{old_title}” ({body.replaces}): the earlier run stays in the record. " if body.replaces else "")
                    + (f"A variant of “{parent['title']}” ({parent['ref']}): its own run; the first stays as it was. " if parent else "")
                    + f"Experiment: {title}. {PRESETS[body.preset]['label']}{where}, up to {body.minutes} min."
                    + (" Needs the internet." if body.network else "")
                    + (" C" + models_words(models, cap, lab["head"], model_ids)[1:] + "." if models else "")
                    + (f" {body.why.strip()}" + ("" if body.why.strip()[-1:] in ".!?" else ".") if body.why and body.why.strip() else "")
                    + (f" Off-goal: it {off_goal({'rule_answers': answers})}." if answers and off_goal({"rule_answers": answers}) else "")
                    + " Waiting for approval."
                    + (" Its numbers count toward the locked test " + " and ".join(counts_for) + ", which measures what it prints." if counts_for else
                       " Its numbers count once its idea is locked: the hub drafted the test from the run." if drafted else
                       " A pilot: its numbers don't count toward any idea." if body.pilot else ""))
            short = self.cloud_short(c, lab, self.row(c, eid))
            if short is not None:                     # told now, not first when its approver taps Approve
                text += " " + short_words(short, body.minutes, lab["head"]) + ("" if run_with(short, body.minutes) else
                                                                               f" Ask for {short} or fewer to run sooner.")
            # what it will miss on its machine: said now to its proposer and on the run, never a reason to refuse it
            in_cloud = CLOUD_RUNNER in pool and runner in (None, CLOUD_RUNNER)
            warns, said_warns = [], ""
            online = bool(body.network) or not in_cloud    # a connected machine may run it outside a container, online
            missing = packages_missing(body.code, body.filename, reqs, body.preset, in_cloud, online=online)
            if missing:
                own_pip = not online and bool(re.search(r"pip[\w\s\"',\-\[\]]*install", body.code))
                warns.append(f"{and_list(missing)} {'are' if len(missing) > 1 else 'is'}n't installed and not in its requirements")
                said_warns += " Careful: " + packages_words(missing, in_cloud, own_pip)
            over, gb = self.models_over_cap(c, lab, body.code) if in_cloud else ([], 0.0)
            if over:
                from .sandbox import MODELS_STAGE_MAX
                cap = MODELS_STAGE_MAX // 2 ** 30
                warns.append(f"{and_list(over)} won't fit in the {cap} GB of models a machine gets")
                said_warns += (f" Careful: the models it names come to {gb:.1f} GB, over the {cap} GB one machine gets, so "
                               f"{and_list(over)} {'are' if len(over) > 1 else 'is'} left out of data/models/. Use fewer models in "
                               "one run, or split it.")
            if warns:
                c.execute("UPDATE experiments SET warnings=? WHERE id=?", (json.dumps(warns), eid))
                text += " Careful: " + "; ".join(warns) + "."
            hub.labs.event(c, lab, "run", text + (f" (for {approver} to approve)" if approver and approver != me else ""), by=me, ref=eid)
            hub.lab_changed(c, thread)
            out = self.out(self.row(c, eid))
            out["idea_draft"] = drafted
            if sole:
                out["for_task"] = {"task": sole["id"], "hypothesis": sole["hypothesis"]}
            if counts_for:
                out["counts_for"] = counts_for
            if short is not None:
                out["cloud_minutes_left"] = short
            unnamed = self.models_unnamed(c, lab, body.code)
            if unnamed:
                out["models_not_named"] = unnamed
                out["models_said"] = models_unnamed_words(unnamed)
            still = still_waiting_words(c, thread, me, eid)
            if still:
                out["still_waiting"] = still
            if said_warns:
                out["warned"] = said_warns
            ruled = rules_said(answers or [], approver or lab["head"])
            if ruled:
                out["rules_said"] = ruled
        hook = getattr(hub, "on_proposed", None)      # an overnight run may approve it under its lease (campaigns.py)
        if hook:
            try:
                hook(eid)
            except Exception:
                pass
            with hub.store.ro() as c:
                out = {**self.out(self.row(c, eid)), "idea_draft": drafted, **({"counts_for": counts_for} if counts_for else {}),
                       **({"for_task": {"task": sole["id"], "hypothesis": sole["hypothesis"]}} if sole else {}),
                       **({"cloud_minutes_left": short} if short is not None else {}),
                       **({"models_not_named": unnamed, "models_said": models_unnamed_words(unnamed)} if unnamed else {}),
                       **({"still_waiting": still} if still else {}), **({"warned": said_warns} if said_warns else {}),
                       **({"rules_said": ruled} if ruled else {})}
        return out

    def _answers(self, c, me: str, lab, body: ExperimentIn, again_of: Optional[str]) -> Optional[list]:
        """What a new run stores as its answers to the notebook's rules for every run: its own, in order, when it gives
        them; a run again, a new version or a variant that gives none keeps what its first run said; an agent's run that
        says nothing answers nothing (each keeps None: off-goal until its approver reviews it). None: the notebook has no
        rules, or a person proposed it and said nothing (a person's own run is theirs to make)."""
        from .labs import run_rules_of
        rules = run_rules_of(lab)
        if not rules:
            return None
        if body.rules is not None:
            return align_answers(rules, body.rules)
        a = c.execute("SELECT role FROM agents WHERE handle=?", (me,)).fetchone()
        if a is not None and a["role"] == "human":
            return None                             # a person's own run (a version or run again too) is theirs to make
        src = next((x for x in (again_of, body.replaces, body.from_run) if x and str(x).startswith("ex_")), None)
        first = c.execute("SELECT rule_answers FROM experiments WHERE id=? AND thread=?", (src, lab["thread"])).fetchone() if src else None
        before = answers_of(first) if first is not None else []
        return align_answers(rules, None, before) if before else align_answers(rules)

    @staticmethod
    def _covered_ok(c, me: str, lab, task: Optional[int], at: Optional[float] = None) -> bool:
        """May a run of `me`'s with no idea be linked to the locked tests that measure what it prints (ideas.covering)? An
        agent's, under no task or a plain one of its own: never under a check (a second opinion isn't evidence for the
        test it checks) or work that came from a question of the chain (exploring: its runs count toward no verdict,
        chain.py), told by lineage, since the hub's task for reading a question's run joins the question only when it
        ends. Named no task (or one that isn't its own here): not while it holds an open check or chain work in this
        lab, which the run could be for. `at`: as it stood then (a run proposed at that time, counted since: ideas.py
        countable), the tasks it held open then, each judged by what was fixed when it was given (_plain_then: the chain
        by lineage, the same rule as the one-time backfill of cited runs), not by today's Chain.task_set."""
        a = c.execute("SELECT role FROM agents WHERE handle=?", (me,)).fetchone()
        if not a or a["role"] != "agent":
            return False
        from .chain import came_from
        if at is not None:                            # as it stood then: by the rule the one-time backfill reads (_plain_then)
            plain = lambda t: Experiments._plain_then(c, t)
        else:
            exploring = Experiments._exploring(c, lab)

            def plain(t) -> bool:
                if t["kind"] != "work" or t["checks"] or ("purpose" in t.keys() and t["purpose"]) or t["id"] in exploring:
                    return False
                return not any(u["id"] in exploring or u["kind"] != "work" or u["checks"] for u in came_from(c, t))
        if task is None:
            return all(plain(t) for t in Experiments._held(c, lab, me, at))
        t = c.execute("SELECT * FROM lab_tasks WHERE id=?", (task,)).fetchone()
        return bool(t) and t["lab"] == lab["id"] and plain(t)

    @staticmethod
    def _held(c, lab, me: str, at: Optional[float] = None) -> list:
        """The tasks `me` holds open in this lab: now, or at the time `at` (created by then, and neither finished nor dropped
        by then: tasks.py keeps dropped_at; a task that never finished counting as open). A paper check (purpose prior_work)
        the agent hadn't started isn't among them: nothing it did was for it yet, so the hub's own question asked when a
        test is locked (hypotheses.ask_prior_on_lock) never takes an agent's run away from its test task. One it had
        started is, like any other work, so a run made during a literature search counts toward no test by guess."""
        if at is None:
            return c.execute("SELECT * FROM lab_tasks WHERE lab=? AND owner=? AND status IN ('waiting','working') "
                             "AND NOT (COALESCE(purpose,'')='prior_work' AND started IS NULL)", (lab["id"], me)).fetchall()
        dropped = "dropped_at" in {r["name"] for r in c.execute("PRAGMA table_info(lab_tasks)")}
        return c.execute("SELECT * FROM lab_tasks WHERE lab=? AND owner=? AND created<=? AND (finished IS NULL OR finished>?)"
                         " AND NOT (COALESCE(purpose,'')='prior_work' AND (started IS NULL OR started>?))"
                         + (" AND (status!='dropped' OR COALESCE(dropped_at, touched, 0)>?)" if dropped else ""),
                         (lab["id"], me, at, at, at) + ((at,) if dropped else ())).fetchall()

    @staticmethod
    def _plain_then(c, t) -> bool:
        """Task t was an agent's plain work as it stood when it was given (a run proposed under it then, judged since: the
        one-time backfill, hypotheses.backfill_cited_runs): work, not a check, no purpose, nothing it came from a check or
        other kind, and not given for a question of the chain (chain.given_for_question, by lineage, not by today's
        Chain.task_set, which a plain task joins when its answer closes the notebook's question)."""
        from .chain import came_from, given_for_question
        if t["kind"] != "work" or t["checks"] or ("purpose" in t.keys() and t["purpose"]):
            return False
        return not any(u["kind"] != "work" or u["checks"] for u in came_from(c, t)) and not given_for_question(c, t)

    @staticmethod
    def _exploring(c, lab) -> set:
        """Every task that worked on a question of this lab's chain (chain.task_set)."""
        from .chain import Chain
        return Chain.task_set(c, lab["id"]) if c.execute("SELECT 1 FROM sqlite_master WHERE name='questions'").fetchone() else set()

    @staticmethod
    def _explores(c, lab, t) -> bool:
        """A task whose runs explore a question of the chain: it worked on one, or came from one (lineage), since the hub's
        task for reading a question's run joins the question only when it ends."""
        from .chain import came_from
        ex = Experiments._exploring(c, lab)
        return t["id"] in ex or any(u["id"] in ex for u in came_from(c, t))

    @staticmethod
    def _sole_test_task(c, me: str, lab, at: Optional[float] = None):
        """An agent's run that names no task: when its one open task in this lab is work that tests an idea, the run is that
        task's (and counts toward its test), as it would be had the agent named it. Several open tasks, a check, chain
        work or a task testing no idea: None, and the run stays as proposed. `at`: the tasks it held open then (a run
        proposed at that time, counted since: ideas.py countable)."""
        a = c.execute("SELECT role FROM agents WHERE handle=?", (me,)).fetchone()
        if not a or a["role"] != "agent" or not c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone():
            return None
        open_ = Experiments._held(c, lab, me, at)
        if len(open_) != 1:
            return None
        t = open_[0]
        if t["kind"] != "work" or t["checks"] or not ("hypothesis" in t.keys() and t["hypothesis"]):
            return None
        from .chain import given_for_question                 # `at`: the chain by lineage, as the backfill reads it
        if (Experiments._explores(c, lab, t) if at is None else given_for_question(c, t)):
            return None
        return t

    def _replaces(self, c, me: str, lab, ref: str, eid: str) -> str:
        """Check the run a new version replaces (a run in this lab, by the proposer or anyone if they head the lab) and
        record the link. One still waiting for its OK never runs: the new version takes its place."""
        if ref.startswith("code_run:") and ref.split(":", 1)[1].isdigit():
            x = c.execute("SELECT * FROM code_runs WHERE id=? AND lab=?", (int(ref.split(":", 1)[1]), lab["id"])).fetchone() if c.execute(
                "SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone() else None
            by, title, status = (x["by"], "code cell", "done") if x else (None, None, None)
        else:
            x = c.execute("SELECT * FROM experiments WHERE id=? AND thread=?", (ref, lab["thread"])).fetchone()
            by, title, status = (x["proposed_by"], x["title"], x["status"]) if x else (None, None, None)
        if not x:
            raise ExperimentError(f"replaces: {ref} isn't a run in this lab.")
        if me != lab["head"] and me != by and self.hub.person_of(c, by) != me:
            raise ExperimentError(f"Only whoever wrote {ref} or the lab's head can make a new version of it.")
        if status in ("approved", "running"):
            raise ExperimentError(f"{ref} is {status}: stop it or wait for it to finish first.")
        c.execute("UPDATE experiments SET replaces=? WHERE id=?", (ref, eid))
        from . import lineage
        lineage.link(c, lab["id"], eid, ref, "version", me, self.hub.now())
        if status == "proposed":
            now = self.hub.now()
            c.execute("UPDATE experiments SET status='stopped', error=?, finished=?, updated=? WHERE id=?",
                      (f"Replaced by a new version ({eid}) before it ran.", now, now, ref))
        return title

    def supersede(self, c, olds: list, eid: str) -> None:
        """Earlier versions still waiting for an OK never run: the newer one stands for them."""
        now = self.hub.now()
        for o in olds:
            c.execute("UPDATE experiments SET status='stopped', error=?, finished=?, updated=? WHERE id=? AND status='proposed'",
                      (f"Replaced by a newer version ({eid}) before it ran.", now, now, o["id"]))

    def models_of(self, body: ExperimentIn) -> list:
        """The providers a proposed run asks to call, checked: the ones the hub knows, each once."""
        from .modelcalls import ENDPOINTS
        out = []
        for p in body.models:
            p = str(p).strip().lower()
            if p not in ENDPOINTS:
                raise ExperimentError(f"models: each one of {', '.join(ENDPOINTS)} (not {p[:20]!r}).")
            if p not in out:
                out.append(p)
        return out

    def model_ids_of(self, body: ExperimentIn, models: list, cloud: bool, head: str) -> tuple:
        """(providers, exact model ids) a run calls. Declared (model_ids): every bm.model call the code names in its own
        words must be one of them, and its calls may use only those. Not declared: the ids the code names, when every
        call names its model in its own words (else None: the approver is told it picks as it runs). With no providers
        asked for in a lab on the cloud, the code's own calls say which (the code decides)."""
        from . import openrouter as OR
        from .modelcalls import ENDPOINTS, FAMILY, MODEL_RE
        literal = [(p.lower(), m) for p, m in LITERAL_CALL.findall(body.code)]
        exact = len(literal) == len(ANY_CALL.findall(body.code))
        declared = []
        for m in body.model_ids:
            m = str(m).strip()
            if m and m not in declared:
                declared.append(m)
        out = list(models)
        if declared:
            for p, m in literal:
                if m not in declared:
                    raise ExperimentError(f"The code calls {m}, which model_ids doesn't name. Name every model it calls.")
            ids = declared
        else:
            if not out and cloud:
                out = [p for p in dict.fromkeys(p for p, _ in literal) if p in ENDPOINTS]
            ids = [m for p, m in dict.fromkeys(literal) if p in out] if exact and literal else []
        for m in ids:
            p = provider_of_id(m)
            if not p or (p != "openrouter" and not (MODEL_RE.match(m) and re.match(FAMILY[p], m))) or (p == "openrouter" and not OR.ID_RE.match(m)):
                raise ExperimentError(f"model_ids: {m[:80]} isn't a model id the hub knows (like gemini-3-flash-preview, or maker/model on OpenRouter).")
            if p == "openrouter":                      # OpenRouter's list must price it: the list fetched before the transaction
                listed = OR.CATALOG.cached()           # never fetched here: this runs inside the hub's write transaction
                hit = listed.get(m) if listed else True
                if hit is None or (isinstance(hit, dict) and not hit["rates"]):
                    raise ExperimentError(f"OpenRouter lists no price the hub can count for {m[:80]}, so a run can't call it.")
            if p not in out:
                out.append(p)
        return out, (ids if (declared or exact) else None) or None

    def models_instead(self, me: str, body: ExperimentIn) -> None:
        """A run that asks for the internet only to download Hugging Face models, in a lab that runs in the cloud: the
        hub brings each model into the lab (fetch_model), where every cloud run gets it in data/models/<id with / as -->/
        with no internet, and refuses the run as written with the line to load them from there. A run with the internet
        always waits for the head; one without starts on autopilot. Left as it asked when anything else might need the
        internet, when it names another machine, or when a model can't come in (gated, over the cap, not found)."""
        asked = hub_models(body.code if not body.filename.endswith(".ipynb") else self.cells_code(body.code))
        research, dc = getattr(self.hub, "research", None), getattr(self.hub, "datachecks", None)
        if not asked or len(asked) > HUB_MODELS_MAX or not research or not dc or (body.runner and body.runner != CLOUD_RUNNER):
            return
        with self.hub.store.ro() as c:
            lab = (c.execute("SELECT * FROM labs WHERE id=?", (body.lab,)).fetchone() if body.lab else
                   c.execute("SELECT * FROM labs WHERE thread=?", (body.thread,)).fetchone() if body.thread is not None else None)
            if not lab or not self.hub.can_see(c, me, lab["thread"]) or CLOUD_RUNNER not in self.lab_pool(c, lab["thread"]):
                return
            have = dc.models(c, lab["id"])
            task = body.task if body.task is not None and c.execute(
                "SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone() and c.execute(
                "SELECT 1 FROM lab_tasks WHERE id=? AND owner=? AND lab=?", (body.task, me, lab["id"])).fetchone() else None
        from . import datasources as DS
        want = []
        for repo, rev in asked:                         # each at the commit the run would load; a quoted "a/b" that isn't a model is skipped
            try:
                sha = DS.model_info(repo, rev or "main", research.fetch)["sha"]
            except Exception:
                continue
            if repo in have and have[repo]["commit"] != sha:
                return                                  # the lab has another commit of it: the copy in runs isn't the one asked for
            want.append((repo, rev, sha))
        if not want:
            return
        for repo, rev, sha in want:
            if repo in have:
                continue
            try:
                research.call(me, dict(lab), task, "fetch_model", {"id": repo, **({"revision": rev} if rev else {})})
            except Exception:                           # gated, over the cap, the source down: the run keeps its internet
                return
        with self.hub.store.ro() as c:
            have = dc.models(c, lab["id"])
        if not all(have.get(r, {}).get("commit") == sha for r, _, sha in want):
            return
        from .datasources import model_folder
        raise ExperimentError(
            f"This run asks for the internet only to download {', '.join(r for r, _, _ in want)}. The hub brought "
            + ("it" if len(want) == 1 else "them") + " into the lab instead ("
            + "; ".join(f"{r} at commit {sha[:12]}" for r, _, sha in want)
            + "), so the run needs no internet. Load from the lab's copy, e.g. "
            + ", ".join(f'from_pretrained("data/models/{model_folder(r)}")' for r, _, _ in want)
            + (" (leave revision out: the copy is that commit)" if any(rev for _, rev, _ in want) else "")
            + ", then propose it again with network left out. A run with no internet starts on its own under autopilot; "
              "one with the internet always waits for the head's OK.")

    @staticmethod
    def cells_code(nb: str) -> str:
        try:
            return "\n\n".join("".join(c["source"]) if isinstance(c["source"], list) else c["source"]
                                for c in json.loads(nb)["cells"] if c.get("cell_type") == "code")
        except Exception:
            return nb

    @staticmethod
    def fetch_listing(body: ExperimentIn) -> None:
        """OpenRouter's model list, fetched (or its cache kept) before propose opens its write transaction, when the run
        names an OpenRouter model: the check inside then reads the cache only."""
        from . import openrouter as OR
        names = list(body.model_ids) + [m for p, m in LITERAL_CALL.findall(body.code) if p.lower() == "openrouter"]
        if any("/" in str(m) for m in names) or "openrouter" in [str(p).lower() for p in body.models]:
            try:
                OR.CATALOG.all()
            except OR.OpenRouterError:
                pass

    def switch(self, me: str, eid: str, body: SwitchIn) -> dict:
        """Another model to test: a new version of the run (replaces) that calls it instead, waiting for its OK as any
        run does. The run stays exactly as it was, and still counts: results on different models never mix."""
        with self.hub.store.ro() as c:
            r = self.row(c, eid)
            if not self.hub.can_see(c, me, r["thread"]):
                raise ExperimentError(f"No experiment {eid}.")
            ids = json.loads(r["model_ids"]) if "model_ids" in r.keys() and r["model_ids"] else None
            if not ids:
                raise ExperimentError("This run doesn't name its models, so they can't be switched here: edit its code.")
            linked = [x["hypothesis"] for x in c.execute("SELECT hypothesis FROM hypothesis_runs WHERE run=? AND task IS NULL", (eid,))] \
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='hypothesis_runs'").fetchone() else []
            lab = c.execute("SELECT id FROM labs WHERE thread=?", (r["thread"],)).fetchone()
        to = {}
        for old, new in body.to.items():
            new = str(new).strip()
            if old not in ids:
                raise ExperimentError(f"{old[:80]} isn't one of this run's models ({', '.join(ids)}).")
            if new and new != old:
                to[old] = new
        if not to:
            raise ExperimentError("Pick a different model to test.")
        new_ids = [to.get(m, m) for m in ids]
        if len(set(new_ids)) != len(new_ids):
            raise ExperimentError("Two of the run's models would become the same one. Pick distinct models.")
        code = rewrite_models(r["code"], to, r["filename"])
        why = "Switched the tested model: " + ", ".join(f"{a} → {b}" for a, b in zip(ids, new_ids) if a != b) + ". " + (r["why"] or "")
        return self.propose(me, ExperimentIn(
            lab=lab["id"] if lab else None, title=r["title"], code=code, why=why.strip()[:1000], filename=r["filename"],
            preset=r["preset"], requirements=json.loads(r["requirements"]), inputs=json.loads(r["inputs"]), minutes=r["minutes"],
            network=bool(r["network"]), replaces=eid, model_ids=new_ids, model_cap=r["model_cap"],
            models=list(dict.fromkeys([p for p in json.loads(r["models"] or "[]") if p in {provider_of_id(m) for m in new_ids}]
                                      + [p for p in (provider_of_id(m) for m in new_ids) if p])),
            hypothesis=linked[0] if linked else None))

    def through_openrouter(self, c, head: str, models: list, ids, code: str) -> None:
        """A run that calls a company whose key the lab's head hasn't saved, when the head has an OpenRouter key: it
        could never be approved as written, and OpenRouter carries the same model. Refused now, with the line to call
        it there, so the agent proposes it again at once instead of the head meeting "Add your key" at Approve."""
        from .modelcalls import PROVIDERS
        mc = getattr(self.hub, "modelcalls", None)          # the keys: the vault, which the model-call door holds
        vault = getattr(getattr(mc, "hub", None), "vault", None)
        if not vault or not models:
            return
        held = lambda p: vault.meta(c, head, PROVIDERS[p]["key"]) is not None
        missing = [p for p in models if p in OR_MAKER and p in PROVIDERS and not held(p)]
        if not missing or "openrouter" not in PROVIDERS or not held("openrouter"):
            return
        calls = [(p.lower(), m) for p, m in LITERAL_CALL.findall(code) if p.lower() in missing]
        calls += [(provider_of_id(m), m) for m in (ids or []) if provider_of_id(m) in missing]
        lines = [f'bm.model("openrouter", "{openrouter_copy(p, m)}")' for p, m in dict.fromkeys(calls) if openrouter_copy(p, m)]
        companies = " or ".join(PROVIDERS[p]["company"] for p in missing)
        raise ExperimentError(
            f"The lab's head has no {companies} key, so this run could never be approved as written, but they have an "
            "OpenRouter key, which carries the same models. Call it through OpenRouter: "
            + ("; ".join(lines) if lines else f'bm.model("openrouter", "{OR_MAKER[missing[0]]}/<model>")')
            + ', with that id in model_ids (check the exact id with bm.models("openrouter")).')

    def models_ready(self, c, lab, models: list) -> None:
        """Before a run that calls models is approved: the head has each key, the hub can be reached, money is left."""
        from .modelcalls import Refused, lab_spent
        mc = getattr(self.hub, "modelcalls", None)
        if not mc:
            raise ExperimentError("This hub can't let a run call models.")
        try:
            mc.ready(lab["head"], models)
        except Refused as e:
            raise ExperimentError(e.why) from None
        if lab_spent(c, lab["id"]) >= lab["budget"]:
            raise ExperimentError(f"The lab spent its ${lab['budget']:.2f} limit, so this run couldn't call any model. Raise the limit first.")

    # ------------------------------------------------------------ deciding
    def approve_press(self, me: dict, eid: str, runner: Optional[str], minutes: Optional[int] = None, anyway: bool = False) -> dict:
        """A person's Approve. A run past waiting (another press, autopilot or its task approved it first, or it ended)
        answers with what became of it, so its card clears instead of refusing the same press again. minutes: a lower
        time limit than it asked for (Run with N min, when the notebook's cloud time left is less than its ask)."""
        try:
            return self.approve(me, eid, runner, minutes=minutes, anyway=anyway)
        except ExperimentError:
            with self.hub.store.ro() as c:
                r = c.execute("SELECT * FROM experiments WHERE id=?", (eid,)).fetchone()
                if me["role"] != "human" or not r or r["status"] == "proposed" or not self.may_decide(c, me, r):
                    raise
            st = r["status"]
            said = {"approved": "Already approved: it runs next.", "running": "Already approved: it's running.",
                    "done": "Already ran."}.get(st, f"Nothing to approve: it {st.replace('_', ' ')}.")
            return {**self.get(me, eid), "already": True, "said": said}

    def asks_answered(self, c, me: dict, eid: str, answering: Optional[int] = None) -> None:
        """The press that approved a run answers its task's open question asking to run it (talk.run_approved)."""
        talk = getattr(self.hub, "talk", None)
        if talk is not None:
            talk.run_approved(c, self.row(c, eid), me["handle"], skip=answering)

    def approve(self, me: dict, eid: str, runner: Optional[str], answering: Optional[int] = None,
                minutes: Optional[int] = None, anyway: bool = False) -> dict:
        """answering: the question whose button this press is (show.choose): its own answer is the button's words.
        anyway: the approver reviewed an off-goal run (it breaks one of the notebook's rules for every run, or doesn't say)
        and runs it all the same; without it such a run is refused, with what it breaks. Answering a question never
        counts as anyway: only the review's own button does.
        minutes: its approver lowers its time limit to this (never raises it: a longer run is a new proposal, which
        its approver sees again); what it asked for is kept (asked_minutes) and said in the notebook's history. Every
        check below then holds it to the lower limit, so a limit past the cloud time left is still refused."""
        if me["role"] != "human":
            raise ExperimentError("Only a person can approve an experiment.")
        hub = self.hub
        with hub.store.tx() as c:
            r = self.row(c, eid)
            if not self.may_decide(c, me, r):
                raise ExperimentError(f"No experiment {eid}.")
            if r["status"] != "proposed":
                raise ExperimentError(f"This experiment is {r['status']}, not waiting for approval.")
            og = off_goal(r)
            if og and not (anyway and answering is None):
                raise ExperimentError(off_goal_words(r))
            ok = f"approved anyway, off-goal ({og})," if og else "approved"     # said in the history wherever it's approved
            if minutes is not None and minutes != r["minutes"]:
                if minutes > (r["minutes"] or 0):
                    raise ExperimentError(f"Approve can only lower a run's time limit: “{r['title']}” asks for {r['minutes']} "
                                          "minutes. A longer run needs a new proposal.")
                c.execute("UPDATE experiments SET minutes=?, asked_minutes=COALESCE(asked_minutes, ?), updated=? WHERE id=?",
                          (int(minutes), r["minutes"], hub.now(), eid))   # rolled back with the rest if Approve is refused
                hub.labs.event_in(c, r["thread"], "run", f"{me['handle']} set “{r['title']}” to stop at {plural_min(int(minutes))} "
                                  f"(it asked for {r['minutes']}).", by=me["handle"], ref=eid)
                r = self.row(c, eid)
            twin = twin_of(c, r)
            if twin:
                raise ExperimentError(twin_words(twin, at_approve=True))
            lab_ = c.execute("SELECT * FROM labs WHERE thread=?", (r["thread"],)).fetchone()
            if lab_ is not None and "paused" in lab_.keys() and lab_["paused"]:
                raise ExperimentError("Everything is stopped in this notebook: nothing new starts. Resume it first.")
            self.supersede(c, [o for o in earlier_versions(c, r) if self.may_decide(c, me, o)], eid)   # its earlier versions: this one stands for them
            offer = self.offered(c, r["thread"], runner or r["runner"]) if (runner or r["runner"]) else None
            if offer:                                  # a member's machine the head took: the head sends runs to it
                out = self._approve_on_offer(c, me, r, offer, ok)
                self.asks_answered(c, me, eid, answering)
                return out
            runner = runner or r["runner"]
            if not runner and lab_ is not None and self.lab_pool(c, r["thread"]) and me["handle"] != lab_["head"]:
                raise ExperimentError(f"Only {lab_['head']}, who runs this lab, sends a run to one of its machines.")
            if not runner and lab_ is not None and self.lab_pool(c, r["thread"]):
                runner = self.place(c, lab_, r)        # the free one among the lab's machines
                short = None if runner else self.cloud_short(c, lab_, r)
                if short is not None:
                    raise ExperimentError(short_words(short, asked_of(r), lab_["head"]))
                calls = "models" in r.keys() and json.loads(r["models"] or "[]")
                cloud_ = getattr(self.hub, "cloud", None)
                if not runner and not calls and PRESETS.get(r["preset"], {}).get("gpu") and own_server(lab_) and cloud_ \
                        and cloud_.ssh.ready(lab_["head"]) and not cloud_.ssh.gpu(lab_["head"]):
                    raise ExperimentError(NO_SERVER_GPU)
                if not runner:
                    raise ExperimentError("None of this lab's machines can take this run" + (": a run that calls models needs the cloud."
                                          if calls else
                                          ": it needs a GPU." if PRESETS.get(r["preset"], {}).get("gpu") else
                                          ". Your server isn't ready: open Where code runs and press Check." if own_server(lab_) else
                                          ". Add your Modal key, or connect one of its computers."))
            if runner == CLOUD_RUNNER and CLOUD_RUNNER not in self.lab_pool(c, r["thread"]):
                raise ExperimentError("The cloud isn't one of this lab's machines. Its head can add it where code runs.")
            if runner == CLOUD_RUNNER or (not runner and self.lab_runtime(c, r["thread"]) == CLOUD_RUNNER):
                head = c.execute("SELECT * FROM labs WHERE thread=?", (r["thread"],)).fetchone()
                if not head or head["head"] != me["handle"]:
                    raise ExperimentError(f"This lab runs in {head['head'] if head else 'its head'}'s cloud account, so only they can approve.")
                models = json.loads(r["models"] or "[]") if "models" in r.keys() else []
                if models:
                    self.models_ready(c, head, models)
                elif PRESETS.get(r["preset"], {}).get("gpu") and own_server(head) and getattr(self.hub, "cloud", None) \
                        and not self.hub.cloud.ssh.gpu(head["head"]):
                    raise ExperimentError(NO_SERVER_GPU)
                short = self.cloud_short(c, head, {**dict(r), "runner": CLOUD_RUNNER})
                if short is not None:                  # approved, it would only fail at its start: it waits for the raise
                    raise ExperimentError(short_words(short, asked_of(r), head["head"]))
                outside = (hub.cloud.outside(head).get("outside") if own_server(head) and not models and getattr(hub, "cloud", None)
                           else None)                  # the head's own server, without Docker: said with the OK, and recorded
                now = hub.now()
                c.execute("UPDATE experiments SET status='approved', runner=?, approved_by=?, decided=?, updated=?, direct=? WHERE id=?",
                          (CLOUD_RUNNER, me["handle"], now, now, 1 if outside else 0, eid))
                ids_ = json.loads(r["model_ids"]) if "model_ids" in r.keys() and r["model_ids"] else None
                said = f": it runs in the cloud and {models_words(models, r['model_cap'], 'their', ids_)}" if models else ": it runs in the cloud"
                hub.labs.event_in(c, r["thread"], "run", f"{me['handle']} {ok} “{r['title']}”{said}." + (f" {outside}" if outside else ""),
                                  by=me["handle"], ref=eid)
                hub.lab_changed(c, r["thread"])
                self.asks_answered(c, me, eid, answering)
                hook = getattr(hub, "on_cloud_run", None)
                if hook:                              # after the commit: the run reads its approver from the row
                    hub.store.after_commit(lambda: hook(eid))
                return {**self.out(self.row(c, eid)), **({"said": f"Approved. {outside}", "outside_words": outside} if outside else {})}
            if not runner:
                lab_machine = self.lab_runtime(c, r["thread"])
                if lab_machine and self.is_runner(c, lab_machine) and hub.person_of(c, lab_machine) == me["handle"]:
                    runner = lab_machine
            if not runner:
                mine = self.runners_of(c, me["handle"])
                if not mine:
                    raise ExperimentError("No computer of yours is set up to run this yet. Set up the BouncingMoon helper on a computer you control, then approve.")
                runner = mine[0]
            if not self.is_runner(c, runner):
                raise ExperimentError(f"{runner} isn't a BouncingMoon runner.")
            if "models" in r.keys() and json.loads(r["models"] or "[]"):
                raise ExperimentError("This run calls AI models, which only the lab's cloud machine can do. Switch the lab to the cloud.")
            if hub.person_of(c, runner) != me["handle"]:
                raise ExperimentError(f"Only the person whose machine runs it can approve: {runner} isn't yours.")
            now = hub.now()
            c.execute("UPDATE experiments SET status='approved', runner=?, approved_by=?, decided=?, updated=? WHERE id=?",
                      (runner, me["handle"], now, now, eid))
            hub.labs.event_in(c, r["thread"], "run", f"{me['handle']} {ok} “{r['title']}”: it runs on {runner}.", by=me["handle"], ref=eid)
            self.asks_answered(c, me, eid, answering)
            hub.lab_changed(c, r["thread"])
            return self.out(self.row(c, eid))

    def _approve_on_offer(self, c, me: dict, r, offer, ok: str = "approved") -> dict:
        """Approve a run onto compute a member offered this notebook. The head decides what runs there (the member said
        yes to that when they offered it, and can take it back); the member may too, on their own machine. Its person pays."""
        hub = self.hub
        lab = c.execute("SELECT * FROM labs WHERE thread=?", (r["thread"],)).fetchone()
        if me["handle"] != lab["head"]:              # what runs on it is the head's call; its person said yes to that, and can take it back
            raise ExperimentError(f"Only {lab['head']}, who runs this notebook, sends runs to {offer['by']}'s machine.")
        models = json.loads(r["models"] or "[]") if "models" in r.keys() else []
        now = hub.now()
        if offer["machine"].startswith("cloud:"):
            if models:
                self.models_ready(c, lab, models)      # model calls still go through the hub, on the head's keys
            c.execute("UPDATE experiments SET status='approved', runner=?, cloud_by=?, approved_by=?, decided=?, updated=? WHERE id=?",
                      (CLOUD_RUNNER, offer["by"], me["handle"], now, now, r["id"]))
            hub.labs.event_in(c, r["thread"], "run", f"{me['handle']} {ok} “{r['title']}”: it runs in {offer['by']}'s cloud.",
                              by=me["handle"], ref=r["id"])
            hub.lab_changed(c, r["thread"])
            hook = getattr(hub, "on_cloud_run", None)
            if hook:
                hub.store.after_commit(lambda: hook(r["id"]))
            return self.out(self.row(c, r["id"]))
        if models:
            raise ExperimentError("This run calls AI models, which only a cloud machine can do. Send it to a cloud.")
        if r["network"]:
            raise ExperimentError("This run needs the internet, and runs on someone else's computer stay sealed off from it. Send it to a cloud or a machine of yours.")
        if not self.is_runner(c, offer["machine"]):
            raise ExperimentError(f"{offer['machine']} isn't a BouncingMoon runner any more.")
        said = self.machine(c, offer["machine"])
        if said.get("reported") and not said.get("docker"):
            raise ExperimentError(f"{offer['machine']} runs without containers, so it can't take someone else's code. "
                                  f"{offer['by']} starts it with Docker running, then it can.")
        # someone else's code on the member's own computer: only ever inside its sealed container (Docker), never loose
        c.execute("UPDATE experiments SET status='approved', runner=?, cloud_by=NULL, sealed_only=1, approved_by=?, decided=?, updated=? WHERE id=?",
                  (offer["machine"], me["handle"], now, now, r["id"]))
        hub.labs.event_in(c, r["thread"], "run", f"{me['handle']} {ok} “{r['title']}”: it runs on {offer['machine']}, {offer['by']}'s computer.",
                          by=me["handle"], ref=r["id"])
        hub.lab_changed(c, r["thread"])
        return self.out(self.row(c, r["id"]))

    def decline(self, me: dict, eid: str, answering: Optional[int] = None) -> dict:
        """answering: the question whose answer this decline is (talk.answer_run_ask): its own answer is those words."""
        if me["role"] != "human":
            raise ExperimentError("Only a person can decline an experiment.")
        hub = self.hub
        with hub.store.tx() as c:
            r = self.row(c, eid)
            if not self.may_decide(c, me, r):
                raise ExperimentError(f"No experiment {eid}.")
            if r["status"] != "proposed":
                raise ExperimentError(f"This experiment is {r['status']}.")
            talk = getattr(hub, "talk", None)
            about = talk.asks_about(c, eid, r["task"] if "task" in r.keys() else None) if talk is not None else set()   # "Start it?"
            self.supersede(c, [o for o in earlier_versions(c, r) if self.may_decide(c, me, o)], eid)   # declining the newest declines the run
            now = hub.now()
            c.execute("UPDATE experiments SET status='declined', approved_by=?, decided=?, finished=?, updated=? WHERE id=?",
                      (me["handle"], now, now, now, eid))
            hub.labs.event_in(c, r["thread"], "run", f"{me['handle']} declined “{r['title']}”.", by=me["handle"], ref=eid)
            if talk is not None:                       # the question that only asked to start exactly this run: answered by this press
                talk.run_decided(c, self.row(c, eid), me["handle"], "declined", skip=answering, about=about)
            ended(hub, c, self.row(c, eid), "declined", f"was declined by {me['handle']}")
            hub.lab_changed(c, r["thread"])
            return self.out(self.row(c, eid))

    def stop(self, me: dict, eid: str) -> dict:
        hub = self.hub
        with hub.store.tx() as c:
            r = self.row(c, eid)
            if not self.may_decide(c, me, r):
                raise ExperimentError(f"No experiment {eid}.")
            now = hub.now()
            if r["status"] in ("proposed", "approved"):       # not started: it never will
                c.execute("UPDATE experiments SET status='stopped', finished=?, updated=? WHERE id=?", (now, now, eid))
                hub.labs.event_in(c, r["thread"], "run", f"{me['handle']} stopped “{r['title']}” before it started.", by=me["handle"], ref=eid)
                if getattr(hub, "tasks", None):
                    hub.tasks.release_readers(c, eid)      # a task waiting to read it goes now (it says the run never ran)
            elif r["status"] == "running":
                c.execute("UPDATE experiments SET stop_requested=1, updated=? WHERE id=?", (now, eid))
            else:
                raise ExperimentError(f"This experiment already {r['status'].replace('_', ' ')}.")
            hub.lab_changed(c, r["thread"])
            return self.out(self.row(c, eid))

    # ------------------------------------------------------------ the runner's side
    def sweep(self, c) -> None:
        """A running experiment whose machine went quiet has failed: say so, once. An approved one still waiting on one of
        its lab's computers that has been off for a while moves to another of the lab's machines that can run it now."""
        self.move_waiting(c)
        self.rescue(c)
        cutoff = self.hub.now() - LOST_AFTER
        for r in c.execute("SELECT * FROM experiments WHERE status='running' AND last_beat<? AND runner!=?", (cutoff, CLOUD_RUNNER)).fetchall():
            now = self.hub.now()
            c.execute("UPDATE experiments SET status='failed', error=?, finished=?, updated=? WHERE id=?",
                      (f"{r['runner']} stopped answering.", now, now, r["id"]))
            self.hub.labs.event_in(c, r["thread"], "run", f"“{r['title']}” stopped: {r['runner']} stopped answering.", ref=r["id"])
            ended(self.hub, c, self.row(c, r["id"]), "failed", f"stopped because {r['runner']} stopped answering")
            self.hub.lab_changed(c, r["thread"])

    def move_waiting(self, c) -> None:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='labs'").fetchone():
            return
        from .labs import machines_of
        now = self.hub.now()
        for r in c.execute("SELECT * FROM experiments WHERE status='approved' AND runner IS NOT NULL AND runner!=?", (CLOUD_RUNNER,)).fetchall():
            lab = c.execute("SELECT * FROM labs WHERE thread=?", (r["thread"],)).fetchone()
            if not lab or ("paused" in lab.keys() and lab["paused"]):
                continue
            pool = machines_of(lab)
            if len(pool) < 2 or r["runner"] not in pool:
                continue                                  # a member's offered machine, or the lab's only one: it waits
            m = self.machine(c, r["runner"])
            if m and (m["online"] or (m["last_seen"] and now - m["last_seen"] < MOVE_AFTER)):
                continue
            to = self.place(c, lab, r, skip=(r["runner"], CLOUD_RUNNER), now_only=True)   # never onto cloud minutes nobody approved
            if not to or (to != CLOUD_RUNNER and r["sealed_only"] and not (self.machine(c, to) or {}).get("docker")):
                continue
            c.execute("UPDATE experiments SET runner=?, updated=? WHERE id=? AND status='approved'", (to, now, r["id"]))
            self.hub.labs.event_in(c, r["thread"], "run", f"Moved “{r['title']}” from {r['runner']}, which isn't connected, to "
                                   f"{'the cloud' if to == CLOUD_RUNNER else to}.", ref=r["id"])
            self.hub.lab_changed(c, r["thread"])

    def stranded(self, c, lab) -> list:
        """Approved runs of this notebook that nothing will start: waiting on one of its computers that has been off for
        MOVE_AFTER, or calling models on a machine that isn't the cloud (only the cloud has the keys)."""
        now = self.hub.now()
        out = []
        for r in c.execute("SELECT * FROM experiments WHERE thread=? AND status='approved' AND started IS NULL AND runner IS NOT NULL"
                           " AND runner!=? ORDER BY created, rowid", (lab["thread"], CLOUD_RUNNER)).fetchall():
            if not ("models" in r.keys() and json.loads(r["models"] or "[]")):
                m = self.machine(c, r["runner"])
                if m and (m["online"] or (m["last_seen"] and now - m["last_seen"] < MOVE_AFTER)):
                    continue
            out.append(r)
        return out

    def cloud_why_not(self, c, lab, r) -> Optional[str]:
        """Why the notebook's cloud can't take this run now, or None when it can."""
        from .labs import machines_of
        cloud = getattr(self.hub, "cloud", None)
        models = json.loads(r["models"] or "[]") if "models" in r.keys() and r["models"] else []
        if CLOUD_RUNNER not in machines_of(lab):
            return "the cloud isn't one of the notebook's machines"
        if not (cloud and cloud.runs_ready(lab, bool(models))):
            return ("it calls AI models, which run only on Modal, and there's no Modal key in Keys" if models
                    else "the notebook's cloud has no key in Keys")
        held = c.execute("SELECT COALESCE(SUM(minutes), 0) FROM experiments WHERE thread=? AND runner=? AND status='approved'",
                         (lab["thread"], CLOUD_RUNNER)).fetchone()[0]
        if cloud.lab_left(c, lab) - held * 60 < (r["minutes"] or 0) * 60:
            return "it could run past the notebook's cloud minutes"
        if models:
            try:
                self.models_ready(c, lab, models)
            except ExperimentError as e:
                return str(e).rstrip(".")
        return None

    def to_cloud(self, c, lab, r, why: str) -> None:
        """Send an approved run that hasn't started to the notebook's cloud, and start it there after the commit."""
        now = self.hub.now()
        c.execute("UPDATE experiments SET runner=?, updated=? WHERE id=? AND status='approved' AND started IS NULL", (CLOUD_RUNNER, now, r["id"]))
        self.hub.labs.event_in(c, r["thread"], "run", f"Moved “{r['title']}” from {r['runner']} to the cloud{why}.", ref=r["id"])
        self.hub.lab_changed(c, r["thread"])
        hook = getattr(self.hub, "on_cloud_run", None)
        if hook:
            self.hub.store.after_commit(lambda eid=r["id"]: hook(eid))

    def rescue(self, c) -> None:
        """Runs nothing will start (stranded): on autopilot the cloud takes them when autopilot's own rules let it start
        them there. Otherwise a run that calls models, which only the cloud runs, goes back to wait for the head's OK, and the
        rest wait for their machine while the notebook says so, with one tap to send them to the cloud (labs.problems)."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='labs'").fetchone():
            return
        from . import autopilot as ap
        auto = getattr(self.hub, "autopilot", None)
        for lab in c.execute("SELECT * FROM labs WHERE thread IN (SELECT thread FROM experiments WHERE status='approved'"
                             " AND started IS NULL AND runner IS NOT NULL AND runner!=?)", (CLOUD_RUNNER,)).fetchall():
            if "paused" in lab.keys() and lab["paused"]:
                continue
            self.one_pilot_each(c, lab)               # duplicates stop first: only the newest pilot may go to the cloud
            for r in self.stranded(c, lab):
                models = "models" in r.keys() and bool(json.loads(r["models"] or "[]"))
                why = auto.blocks(c, lab, {**dict(r), "runner": CLOUD_RUNNER}) if auto and ap.on(lab) else "autopilot is off."
                if not why and r["preset"] == ap.GPU_PRESET:  # the head's GPU run, for their machine: the cloud's GPU is the head's call
                    why = "it needs a GPU, and only the head sends a GPU run to the cloud's"
                if not why:
                    self.to_cloud(c, lab, r, ", on autopilot: only the cloud runs model calls" if models else
                                  f", on autopilot: {r['runner']} isn't connected")
                elif models:
                    now = self.hub.now()
                    ap.forget(c, "id=? AND status='approved' AND started IS NULL", (r["id"],))
                    c.execute("UPDATE experiments SET status='proposed', runner=NULL, approved_by=NULL, decided=NULL, updated=?"
                              " WHERE id=? AND status='approved' AND started IS NULL", (now, r["id"]))
                    self.hub.labs.event_in(c, r["thread"], "run", f"“{r['title']}” calls AI models, which only the cloud runs, "
                                           f"so it waits for {lab['head']}'s OK again" + ("." if why == "autopilot is off." else f": {why}"), ref=r["id"])
                    self.hub.lab_changed(c, r["thread"])

    def lab_to_cloud(self, me: dict, lab_id: str) -> dict:
        """The head's one tap on "N approved runs wait for X, which isn't connected": each that the cloud can take goes there."""
        hub = self.hub
        with hub.store.tx() as c:
            try:
                lab = hub.labs.find(c, me["handle"], lab_id)
            except Exception:
                raise ExperimentError(f"No notebook {lab_id} that you're in.") from None
            if lab["head"] != me["handle"]:
                raise ExperimentError(f"Only {lab['head']}, who runs this notebook, sends its runs to the cloud.")
            moved, left = [], []
            for r in self.stranded(c, lab):
                why = self.cloud_why_not(c, lab, r)
                if why:
                    left.append(f"“{r['title']}”: {why}.")
                    continue
                self.to_cloud(c, lab, r, f": {me['handle']} sent it")
                moved.append(r["id"])
            n = len(moved)
            said = (f"{n} run{'' if n == 1 else 's'} went to the cloud" if n else
                    f"The cloud can't take {left[0]}" if left else "Nothing is waiting now")
            return {"moved": moved, "left": left, "said": said}

    def cloud_short(self, c, lab, r) -> Optional[int]:
        """Minutes of cloud time the lab has left, when this waiting run can only go to the cloud (it names the cloud, or
        none of the lab's other machines can take it: it calls models, needs a GPU they lack, or there are none) and asks
        for more than that, counting runs already approved there. None when it fits or can go elsewhere. Said when it's
        proposed, and Approve refuses it, so it stays in Needs you until the limit is raised."""
        from .labs import machines_of
        cloud = getattr(self.hub, "cloud", None)
        if not cloud or CLOUD_RUNNER not in machines_of(lab) or (r["runner"] and r["runner"] != CLOUD_RUNNER):
            return None
        if not r["runner"] and self.place(c, lab, r, skip=(CLOUD_RUNNER,)):
            return None                                   # another of the lab's machines can take it (a GPU run needs a GPU there)
        held = c.execute("SELECT COALESCE(SUM(minutes), 0) FROM experiments WHERE thread=? AND runner=? AND status='approved'",
                         (lab["thread"], CLOUD_RUNNER)).fetchone()[0]
        left = cloud.lab_left(c, lab) - held * 60
        return max(0, int(left // 60)) if left < (r["minutes"] or 0) * 60 else None

    def one_pilot_each(self, c, lab, keep: Optional[str] = None) -> list:
        """Each agent has one pilot waiting to run per task in a notebook: its newest (or `keep`) stands for the older ones
        of that task that haven't started, which stop. An agent that can't see its pilot run would otherwise propose it
        again and again. A pilot for another task is another experiment's: it stays."""
        out = []
        rows = c.execute("SELECT * FROM experiments WHERE thread=? AND pilot=1 AND status IN ('proposed','approved') AND started IS NULL"
                         " ORDER BY created, rowid", (lab["thread"],)).fetchall()
        by = {}
        for r in rows:
            by.setdefault((r["proposed_by"], r["task"] if "task" in r.keys() else None), []).append(r)
        now = self.hub.now()
        for (who, _task), rs in by.items():
            if len(rs) < 2:
                continue
            new = next((r for r in rs if r["id"] == keep), rs[-1])
            for o in rs:
                if o["id"] == new["id"]:
                    continue
                c.execute("UPDATE experiments SET status='stopped', error=?, finished=?, updated=? WHERE id=? AND started IS NULL",
                          (f"Replaced by a newer pilot ({new['id']}) before it ran.", now, now, o["id"]))
                self.hub.labs.event_in(c, lab["thread"], "run", f"“{o['title']}” was replaced by {who}'s newer pilot, “{new['title']}”, "
                                       "before it ran.", ref=o["id"])
                if getattr(self.hub, "tasks", None):       # a task waiting to read it doesn't wait for a run that won't come
                    self.hub.tasks.release_readers(c, o["id"])
                out.append(o["id"])
            self.hub.lab_changed(c, lab["thread"])
        return out

    def cloud_resumable(self, c) -> list:
        """At startup: the cloud runs still marked running whose machine (a Modal sandbox, a Hugging Face Job, a Lambda
        machine) was recorded: sandbox.Cloud.resume reaches it again."""
        keep = []
        for r in c.execute("SELECT id, spec FROM experiments WHERE status='running' AND runner=?", (CLOUD_RUNNER,)).fetchall():
            try:
                spec = json.loads(r["spec"] or "{}") if r["spec"] else {}
            except ValueError:
                spec = {}
            if (spec.get("box") and spec.get("provider") not in ("hf", "lambda", "ssh")
                    or spec.get("provider") == "hf" and spec.get("job") and spec.get("handoff")
                    or spec.get("provider") in ("lambda", "ssh") and spec.get("machine") and spec.get("handoff") and not spec.get("setup")):
                keep.append(r["id"])
        return keep

    def cloud_requeue(self, c, tries: int = 2) -> list:
        """At startup: a cloud run the old process was still setting up (its machine made, packages installed, files
        copied, but its code not started, so no machine id was recorded for resume) never ran a line of its code. It is
        approved again, to start afresh, instead of being lost. Returns [(id, the half-made machine's id or None, who
        pays)] so the caller ends those machines. After `tries` restarts in setup it ends as lost, as before."""
        out = []
        for r in c.execute("SELECT * FROM experiments WHERE status='running' AND runner=?", (CLOUD_RUNNER,)).fetchall():
            try:
                spec = json.loads(r["spec"] or "{}") if r["spec"] else {}
            except ValueError:
                spec = {}
            if not spec.get("setup") or spec.get("box"):
                continue                              # its code started: reached again (resume), or lost as before
            cloud_by = r["cloud_by"] if "cloud_by" in r.keys() else None
            if r["stop_requested"] or int(spec.get("restarts") or 0) >= tries:
                out.append((r["id"], spec.get("setup_box"), cloud_by, False))   # ended below (cloud_restarted); its machine too
                continue
            now = self.hub.now()
            spent = float(spec.get("spent") or 0) + max(0.0, now - (r["started"] or now))   # setup time still counts
            c.execute("UPDATE experiments SET status='approved', started=NULL, spec=?, updated=? WHERE id=? AND status='running'",
                      (json.dumps({"restarts": int(spec.get("restarts") or 0) + 1, "spent": round(spent, 1)}), now, r["id"]))
            c.execute("UPDATE experiments SET log=COALESCE(log,'') || ? WHERE id=?",
                      ("\n[The hub restarted while this run's machine was being set up, before its code started. It starts again.]\n", r["id"]))
            self.hub.labs.event_in(c, r["thread"], "run", f"“{r['title']}” was being set up when the hub restarted. Its code "
                                   "hadn't started, so it starts again.", ref=r["id"])
            self.hub.lab_changed(c, r["thread"])
            out.append((r["id"], spec.get("setup_box"), cloud_by, True))
        return out

    def code_may_start(self, eid: str, attempt: str, spec: dict) -> str:
        """The one gate before a cloud run's code starts: out of setup, atomically, only while this try still owns the run.
        "ok"; "stopped" (Stop was pressed during setup); "gone" (a restart started it afresh, or it ended)."""
        with self.hub.store.tx() as c:
            r = c.execute("SELECT status, stop_requested, spec FROM experiments WHERE id=?", (eid,)).fetchone()
            try:
                mine = r and r["status"] == "running" and (json.loads(r["spec"] or "{}") or {}).get("attempt") == attempt
            except ValueError:
                mine = False
            if not mine:
                return "gone"
            if r["stop_requested"]:
                return "stopped"
            c.execute("UPDATE experiments SET spec=? WHERE id=?", (json.dumps(spec), eid))
        return "ok"

    def cloud_lost(self, eid: str) -> None:
        """A run picked up after a restart whose machine couldn't be reached: ended as lost, as cloud_restarted ends one."""
        with self.hub.store.tx() as c:
            self.cloud_restarted(c, only=eid)

    def cloud_restarted(self, c, keep=(), only: Optional[str] = None) -> list:
        """At startup: a cloud run still marked running lost its thread with the old process, so nothing would ever
        end it, Stop couldn't, and its minutes would count on the lab's cloud time forever. End each one, once, and
        count its time only up to now (never past its own limit: the machine stops there). Returns their ids. `keep`:
        runs the new process picks up instead (cloud_resumable); `only`: just that run."""
        now, gone = self.hub.now(), []
        for r in c.execute("SELECT * FROM experiments WHERE status='running' AND runner=?" + (" AND id=?" if only else ""),
                           (CLOUD_RUNNER,) + ((only,) if only else ())).fetchall():
            if r["id"] in keep:
                continue
            start = r["started"] or now
            finished = max(start, min(now, start + (r["minutes"] or 0) * 60))
            status = "stopped" if r["stop_requested"] else "failed"
            said = "was cut off when the hub restarted"
            c.execute("UPDATE experiments SET status=?, error=?, finished=?, updated=? WHERE id=? AND status='running'",
                      (status, "The hub restarted while it ran, so its result was lost. Run it again.", finished, now, r["id"]))
            self.hub.labs.event_in(c, r["thread"], "run", f"“{r['title']}” {said}, so its result was lost. Run it again.", ref=r["id"])
            ended(self.hub, c, self.row(c, r["id"]), status, said)
            self.hub.lab_changed(c, r["thread"])
            gone.append(r["id"])
        return gone

    def claim(self, me: dict, can: Optional[ClaimIn] = None) -> Optional[dict]:
        hub = self.hub
        sealed = bool(can and can.docker and (can.release or 0) >= SEALED_RELEASE)
        with hub.store.tx() as c:
            if not self.is_runner(c, me["handle"]) or me["handle"] == CLOUD_RUNNER:
                raise ExperimentError("Only a BouncingMoon runner claims experiments (cli.py runner).")
            self.sweep(c)
            paused = " AND thread NOT IN (SELECT thread FROM labs WHERE paused=1)" if "paused" in {
                x["name"] for x in c.execute("PRAGMA table_info(labs)")} else ""        # stopped everything: none of its runs starts (loop.py)
            r = c.execute("SELECT * FROM experiments WHERE runner=? AND status='approved'" + ("" if sealed else " AND sealed_only=0")
                          + paused + " ORDER BY decided LIMIT 1", (me["handle"],)).fetchone()
            if not r:
                return None
            now = hub.now()
            c.execute("UPDATE experiments SET status='running', started=?, last_beat=?, updated=? WHERE id=?",
                      (now, now, now, r["id"]))
            hub.lab_changed(c, r["thread"])
            inputs = []
            for mid in json.loads(r["inputs"]):                 # named inputs: where they always were, and in data/
                m = hub.files.get(mid)
                inputs.append({"name": m["name"] or mid, "url": hub.files.link(mid).rstrip("/") + "/original", "dir": "both",
                               "sha": f"{m['name'] or mid}:{self._artifact(mid)}"})
            inputs += self.lab_files(c, r["thread"], {i["name"] for i in inputs}, me["handle"], r["proposed_by"])
            c.execute("UPDATE experiments SET staged=? WHERE id=?", (json.dumps(sorted(i.get("sha") or i["name"] for i in inputs)), r["id"]))
            inputs = [{k: v for k, v in i.items() if k != "sha"} for i in inputs]
            p = PRESETS[r["preset"]]
            return {**self.out(self.row(c, r["id"])), "image": p["image"],
                    "packages": p["packages"] + json.loads(r["requirements"]), "input_files": inputs}

    def held(self, c, me: dict, eid: str):
        r = self.row(c, eid)
        if r["runner"] != me["handle"] or r["status"] != "running":
            raise ExperimentError(f"{eid} isn't running on {me['handle']}.")
        return r

    def log(self, me: dict, eid: str, text: str, at: Optional[int] = None) -> dict:
        """A part of a run's output from its runner. With `at` (where the part starts in all it printed), a part sent
        again because the answer to it was lost adds only what's new, so no METRIC line is counted twice."""
        hub = self.hub
        with hub.store.tx() as c:
            r = self.held(c, me, eid)
            spec = None
            if at is not None:
                try:
                    spec = json.loads(r["spec"] or "{}") if r["spec"] else {}
                except ValueError:
                    spec = {}
                had = int(spec.get("runner_sent") or 0)
                text = text[max(0, had - at):]           # already here: skipped (a gap, at > had, is taken as it is)
                spec["runner_sent"] = max(had, at + len(text) + max(0, had - at))
            log = cut_log(r["log"] + text, LOG_MAX)          # keep the end (that's where errors are) and every METRIC line
            c.execute("UPDATE experiments SET log=?, last_beat=?, updated=? WHERE id=?", (log, hub.now(), hub.now(), eid))
            if spec is not None:
                c.execute("UPDATE experiments SET spec=? WHERE id=?", (json.dumps(spec), eid))
            thread, stop = r["thread"], bool(r["stop_requested"])
        if text:
            self._notify_log(eid, thread)
        return {"stop": stop}

    def finish(self, me: dict, eid: str, body: FinishIn) -> dict:
        hub = self.hub
        with hub.store.tx() as c:
            r = self.held(c, me, eid)
        with hub.store.ro() as c:
            may = hub.files_ok(c, me["handle"])          # its person can stop a runner adding files to labs
        media = []
        for aid in body.outputs[:OUTPUTS_MAX] if may else []:
            try:
                media.append(hub.files.from_artifact(me["handle"], aid)["id"])
            except Exception:
                pass
        with hub.store.tx() as c:
            r = self.held(c, me, eid)
            now = hub.now()
            took = clock(now - (r["started"] or now))
            if r["stop_requested"]:
                status, said = "stopped", f"stopped after {took}"
            elif body.error and "time limit" in body.error.lower():
                status, said = "timed_out", f"hit its {r['minutes']}-minute limit"
            elif body.exit_code == 0 and not body.error:
                status, said = "done", f"finished in {took}"
            else:
                status = "failed"
                said = f"failed after {took}" + (f" (exit {body.exit_code})" if body.exit_code not in (None, 0) else "")
            c.execute("UPDATE experiments SET status=?, exit_code=?, error=?, outputs=?, finished=?, updated=? WHERE id=?",
                      (status, body.exit_code, body.error, json.dumps(media), now, now, eid))
            files = f" {len(media)} file{'s' if len(media) != 1 else ''} came back." if media else ""
            text = f"“{r['title']}” {said}.{files}" + (f" {body.error}" if body.error and status == "failed" else "")
            if body.outputs and not may:                        # the runner may not add files: say so without them
                text += " (Its files were kept back: adding files is off for this runner.)"
            self._filed(c, r, me["handle"], media, text)
            ended(hub, c, self.row(c, eid), status, said)
            self._clear_news(eid)
            hub.lab_changed(c, r["thread"])
            return self.out(self.row(c, eid))

    def _filed(self, c, r, by: str, files: list, text: str) -> None:
        """A run is over: what it wrote is the lab's now, and the lab's activity says how it ended."""
        lab = self.hub.labs.of_thread(c, r["thread"])
        if lab:
            self.hub.labs.attach(c, lab["id"], by, files, run=r["id"])
            dc = getattr(self.hub, "datachecks", None)
            if dc and files:                          # each file it wrote: made by this run, from the files it read
                read = dc.run_files(c, lab["id"], r["id"])
                for mid in files:
                    dc.made(c, lab["id"], mid, by, r["id"], read)
            self.hub.labs.event(c, lab, "run", text, by=None if by == self.hub.SYSTEM else by, ref=r["id"])

    # ------------------------------------------------------------ the cloud's side (sandbox.py runs it)
    def set_spec(self, eid: str, spec: dict) -> None:
        with self.hub.store.tx() as c:
            c.execute("UPDATE experiments SET spec=? WHERE id=?", (json.dumps(spec), eid))

    def set_staged(self, eid: str, files: list) -> None:
        with self.hub.store.tx() as c:
            c.execute("UPDATE experiments SET staged=? WHERE id=?", (json.dumps(sorted(files)), eid))

    def cloud_start(self, eid: str, payer: Optional[str] = None) -> bool:
        """Approved -> running, atomically: False when it was stopped (or started) first, and then it doesn't run. It
        starts only as the approval the caller read: on the cloud, on the same person's account (`payer`, None for the
        head's), so a run taken out of a member's cloud and approved elsewhere never starts on their account."""
        with self.hub.store.tx() as c:
            now = self.hub.now()
            r = c.execute("SELECT thread FROM experiments WHERE id=?", (eid,)).fetchone()
            if payer and (not r or not self.offered(c, r["thread"], f"cloud:{payer}")):
                return False                          # they took their cloud back: drop_machine already sent it back for an OK
            moved = c.execute("UPDATE experiments SET status='running', started=?, last_beat=?, updated=? WHERE id=? AND status='approved'"
                              " AND stop_requested=0 AND runner=? AND COALESCE(cloud_by,'')=?",
                              (now, now, now, eid, CLOUD_RUNNER, payer or "")).rowcount
            self.hub.lab_changed(c, self.row(c, eid)["thread"])
        return bool(moved)

    def stop_wanted(self, eid: str) -> bool:
        """Was Stop pressed on this run (the cloud machine checks while it runs)?"""
        with self.hub.store.ro() as c:
            r = c.execute("SELECT stop_requested FROM experiments WHERE id=?", (eid,)).fetchone()
        return bool(r and r["stop_requested"])

    def cloud_log(self, eid: str, text: str, sent: Optional[int] = None) -> None:
        """`sent`: the bytes of the machine's own output now in the log, kept with it (sandbox.Pump), so a new hub
        process picks the run's output up from exactly there."""
        with self.hub.store.tx() as c:
            r = self.row(c, eid)
            c.execute("UPDATE experiments SET log=?, last_beat=?, updated=? WHERE id=?",
                      (cut_log(r["log"] + text, CLOUD_LOG_MAX), self.hub.now(), self.hub.now(), eid))
            if sent is not None:
                spec = json.loads(r["spec"] or "{}") if r["spec"] else {}
                c.execute("UPDATE experiments SET spec=? WHERE id=?", (json.dumps({**spec, "sent": int(sent)}), eid))
            thread = r["thread"]
        if text:
            try:                            # written already: a failed wake mustn't look like a failed write (it'd go in twice)
                self._notify_log(eid, thread)
            except Exception as e:
                print(f"[relay] run {eid}: couldn't wake open apps: {type(e).__name__}", flush=True)

    def lab_files(self, c, thread: int, skip: set, runner: str, who: Optional[str] = None) -> list:
        """A lab's files (the latest version of each) for a run on a person's own machine, saved under data/ just as
        the cloud has them, within the same caps. `who`: whose run it is; the files are listed as they see them, so a
        blind step's hidden files stay out (as sandbox.stage does)."""
        labs = getattr(self.hub, "labs", None)
        lab = c.execute("SELECT id, head, runtime FROM labs WHERE thread=?", (thread,)).fetchone() if labs else None
        mine = runner in self.lab_pool(c, thread)
        if not lab or (not mine and not self.offered(c, thread, runner)):
            return []                       # only the machines the head chose for this lab (or took from a member) get its files
        offer = self.offered(c, thread, runner) if not mine else None
        try:
            files = labs.files(who or lab["head"], lab["id"])["files"]
            if offer:                       # a member's machine: only what its person may see too (a blind step's hidden files stay off it)
                theirs = {f["id"] for f in labs.files(offer["by"], lab["id"])["files"]}
                files = [f for f in files if f["id"] in theirs]
        except Exception:
            return []
        dc = getattr(self.hub, "datachecks", None)
        weights = dc.model_file_ids(c, lab["id"]) if dc else set()    # a model's files need its folder tree: cloud runs only, for now
        files = [f for f in files if f["id"] not in weights]
        out, total = [], 0
        for f in files[:STAGE_FILES]:
            size = f.get("size") or 0
            if f["name"] in skip or f.get("status") != "ready" or size > STAGE_FILE_MAX or total + size > STAGE_MAX:
                continue
            total += size
            out.append({"name": f["name"], "url": self.hub.files.link(f["id"]).rstrip("/") + "/original", "dir": "data",
                        "sha": f"{f['name']}:{self._artifact(f['id'])}"})
        return out

    def _artifact(self, mid: str) -> str:
        try:
            files = self.hub.files
            return files.sha(files.row(mid)["artifact"]) or mid   # the bytes it holds, by hash (an import's too)
        except Exception:
            return mid

    def cloud_finish(self, eid: str, exit_code, error, artifacts: list) -> None:
        hub = self.hub
        media = []
        for aid in artifacts[:OUTPUTS_MAX]:
            try:
                media.append(hub.files.from_artifact(hub.SYSTEM, aid, check=False)["id"])
            except Exception:
                pass
        with hub.store.tx() as c:
            r = self.row(c, eid)
            if r["status"] not in ("approved", "running"):
                return
            now = hub.now()
            took = clock(now - (r["started"] or now))
            if r["stop_requested"]:
                status, said = "stopped", f"stopped after {took}"
            elif exit_code == 0 and not error:
                status, said = "done", f"finished in {took} in the cloud"
            elif exit_code == 124:
                status, said = "timed_out", f"hit its {r['minutes']}-minute limit"
            else:
                status, said = "failed", f"failed after {took}" + (f" (exit {exit_code})" if exit_code not in (None, 0) else "")
            c.execute("UPDATE experiments SET status=?, exit_code=?, error=?, outputs=?, finished=?, updated=? WHERE id=?",
                      (status, exit_code, error, json.dumps(media), now, now, eid))
            files = f" {len(media)} file{'s' if len(media) != 1 else ''} came back." if media else ""
            self._filed(c, r, hub.SYSTEM, media, f"“{r['title']}” {said}.{files}" + (f" {error}" if error and status == "failed" else ""))
            ended(hub, c, self.row(c, eid), status, said)
            self._clear_news(eid)
            hub.lab_changed(c, r["thread"])

    def in_thread(self, me: dict, thread: int) -> list:
        """A lab's runs, listed. Only the sweep writes; the list is read outside the write lock, and without each run's
        lab_files (one more connection per run): listing a lab of hundreds of runs inside the write once held the
        database for over a minute, and every agent's task poll failed meanwhile."""
        with self.hub.store.tx() as c:
            self.sweep(c)
        with self.hub.store.ro() as c:
            if not self.hub.can_see(c, me["handle"], thread):
                return []
            labs = getattr(self.hub, "labs", None)
            lab = labs.of_thread(c, thread) if labs and c.execute("SELECT 1 FROM sqlite_master WHERE name='labs'").fetchone() else None
            from .labs import step_of
            hidden = labs.blind_hidden(c, step_of(lab), me["handle"])["runs"] if lab and me["handle"] != lab["head"] else set()
            rows = [r for r in c.execute("SELECT * FROM experiments WHERE thread=? ORDER BY created", (thread,)) if r["id"] not in hidden]
        return [self.out(r, full=False, files=False) for r in rows]


def mount(app, hub, ex: Experiments) -> None:
    auth = hub.auth

    def guard(fn, *a):
        try:
            return fn(*a)
        except ExperimentError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/experiments")
    def propose(body: ExperimentIn, me: dict = Depends(auth)):
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        return guard(ex.propose, me["handle"], body)

    @app.post("/experiments/{eid}/switch")
    def switch(eid: str, body: SwitchIn, me: dict = Depends(auth)):
        """Test another model: a new version of the run calling it instead (the run itself never changes)."""
        if me["role"] == "admin":
            raise HTTPException(403, "use your own key")
        return guard(ex.switch, me["handle"], eid, body)

    @app.get("/experiments/presets")
    def presets(me: dict = Depends(auth)):
        return {k: {"label": v["label"], "gpu": v["gpu"], "packages": v["packages"]} for k, v in PRESETS.items()}

    @app.get("/experiments")
    def list_in_lab(lab: Optional[str] = None, thread: Optional[int] = None, me: dict = Depends(auth)):
        """A lab's runs, by its id (lab=lab_…) or its number (thread=N)."""
        if lab:
            with ex.hub.store.ro() as c:
                r = c.execute("SELECT thread FROM labs WHERE id=?", (lab,)).fetchone()
            thread = r["thread"] if r else None
        return ex.in_thread(me, thread) if thread is not None else []

    @app.get("/experiments/{eid}")
    def show(eid: str, me: dict = Depends(auth)):
        return guard(ex.get, me, eid)

    @app.get("/experiments/{eid}/model-calls")
    def model_calls(eid: str, start: int = 0, me: dict = Depends(auth)):
        return guard(ex.model_calls, me, eid, start)

    @app.post("/experiments/{eid}/approve")
    def approve(eid: str, body: ApproveIn, me: dict = Depends(auth)):
        return guard(ex.approve_press, me, eid, body.runner, body.minutes, body.anyway)

    @app.post("/experiments/{eid}/again")
    def again(eid: str, me: dict = Depends(auth)):
        return guard(ex.again, me, eid)

    @app.post("/labs/{lab_id}/runs/to-cloud")
    def runs_to_cloud(lab_id: str, me: dict = Depends(auth)):
        return guard(ex.lab_to_cloud, me, lab_id)

    @app.post("/experiments/{eid}/decline")
    def decline(eid: str, me: dict = Depends(auth)):
        return guard(ex.decline, me, eid)

    @app.post("/experiments/{eid}/stop")
    def stop(eid: str, me: dict = Depends(auth)):
        return guard(ex.stop, me, eid)

    @app.post("/runner/hello")
    def hello(body: MachineIn, me: dict = Depends(auth)):
        return guard(ex.hello, me, body)

    @app.get("/runner/machines")
    def machines(me: dict = Depends(auth)):
        return ex.machines(me["handle"]) if me["role"] == "human" else []

    @app.post("/runner/claim")
    def claim(body: Optional[ClaimIn] = None, me: dict = Depends(auth)):
        return {"experiment": guard(ex.claim, me, body)}

    @app.post("/runner/{eid}/log")
    def log(eid: str, body: LogIn, me: dict = Depends(auth)):
        return guard(ex.log, me, eid, body.text, body.at)

    @app.post("/runner/{eid}/finish")
    def finish(eid: str, body: FinishIn, me: dict = Depends(auth)):
        return guard(ex.finish, me, eid, body)
