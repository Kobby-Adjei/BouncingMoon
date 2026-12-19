"""Data checks, and where each lab file came from.

A run's numbers are only as good as the files it read. Two records make that checkable:

- Where a file came from (`file_sources`, one row per stored file): the dataset, record and link fetch_dataset brought it
  from, its licence when the source says one, its original name, the dataset's own label for it (an ESC-50 clip's
  category, read from the dataset's metadata table when the lab has it), and the source recording it was cut from, so
  clips from one recording count as one. A file a run wrote records that run and the files it read.
- What a file holds (`data_checks`): inspect_data opens a lab file and measures it. Audio: duration, sample rate,
  channels, loudness (RMS and peak, dBFS), how much is silent, clipped samples, energy by frequency band, the spectral
  centroid over time and how noise-like it is, and a small spectrogram kept as a lab file. A table: profile_data's
  report (research.profile).

An untrusted file is decoded in a separate process with a time limit and size caps: ffmpeg when the machine has it (the
hub's image does), else Python's own wave reader. The numbers are worked out in that process with the standard library
only (no numpy in the hub), so a malformed file can only fail that process.

The gates read both (hypotheses.gates): an idea's runs count only when every data file they read was checked and its
source is known, and clips that all come from one source recording are said to be n = 1.

Run as a script (`python -I datacheck.py --audio <path>`), this file is that separate process: it prints the report as
JSON and writes the spectrogram's PNG bytes, base64, in it.
"""
from __future__ import annotations

import array
import ast
import base64
import contextlib
import fnmatch
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import zlib
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS file_sources(
  file TEXT PRIMARY KEY, lab TEXT, source TEXT, dataset TEXT, record TEXT, url TEXT, license TEXT, original TEXT,
  label TEXT, recording TEXT, run TEXT, made_from TEXT, by TEXT, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS data_checks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, lab TEXT NOT NULL, file TEXT NOT NULL, by TEXT NOT NULL, task INTEGER,
  kind TEXT NOT NULL, report TEXT NOT NULL, image TEXT, words TEXT, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS data_checks_by_lab ON data_checks(lab, file);
"""
AUDIO_EXT = (".wav", ".wave", ".flac", ".mp3", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".aif", ".aiff", ".webm")
TABLE_EXT = (".csv", ".tsv", ".jsonl", ".json")
# every kind of file the hub treats as data: a run that reads one is held to the data gate. Besides audio and tables, the
# formats fetch_dataset brings in (research.DATA_EXT) and the common array and container files a run could load
OTHER_EXT = (".parquet", ".arff", ".npy", ".npz", ".txt", ".zip", ".gz", ".pkl", ".pickle", ".h5", ".hdf5", ".feather", ".mat")
DATA_EXT = AUDIO_EXT + TABLE_EXT + OTHER_EXT
SIZE_MAX = 50 * 2 ** 20            # bytes of one file inspect_data opens (a dataset file's cap)
SECONDS_MAX = 60                   # of audio analysed (the whole file's length is still said)
RATE = 16_000                      # the analysis rate: bands up to 8 kHz
TIMEOUT = 45                       # seconds for the whole check of one file, in its own process
FFT = 512
FRAMES_MAX = 240                   # spectrogram columns
SILENT_DB = -50.0                  # a 50 ms frame quieter than this (dBFS) is silent
BANDS = ((0, 250), (250, 500), (500, 1000), (1000, 2000), (2000, 4000), (4000, 8000))
IDS_MAX = 12                       # files one inspect_data call checks
LIST_MAX = 40                      # files an agent's file list names (the rest are counted)
# a run's code that lists data/ rather than naming files reads every data file there, or (a glob) every file its pattern
# can match: listed() works out which
LISTS_DIR = re.compile(r"(?:listdir|scandir|iterdir|glob|walk|glob0|glob1)\s*\(")
LISTERS = {"listdir", "scandir", "iterdir", "walk", "glob", "iglob", "rglob", "glob0", "glob1"}
GLOBS = {"glob", "iglob", "rglob"}


def _tail(e) -> Optional[str]:
    """The end of the path a glob's pattern expression makes, as a pattern: what its last piece of text says, with
    anything worked out at run time as *. None when nothing at its end is fixed text."""
    if isinstance(e, ast.Constant) and isinstance(e.value, str):
        return e.value
    if isinstance(e, ast.JoinedStr):                  # f"{d}/*.csv": the text after the last {…}
        t = ""
        for v in reversed(e.values):
            if not (isinstance(v, ast.Constant) and isinstance(v.value, str)):
                return _after_unknown(t)
            t = v.value + t
        return t
    if isinstance(e, ast.BinOp) and isinstance(e.op, (ast.Add, ast.Div)):   # d + "/*.csv", Path(d) / "*.csv"
        t = _tail(e.right)
        if t is None:
            return None
        return t if isinstance(e.op, ast.Div) else _after_unknown(t)
    if isinstance(e, ast.Call):                       # os.path.join(d, "*.csv"), Path(d, "*.csv")
        f = e.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        if name in ("join", "Path", "PurePath", "PosixPath") and e.args and not e.keywords:
            return _tail(e.args[-1])
    return None


def _after_unknown(t: str) -> Optional[str]:
    """Fixed text that follows a part worked out at run time, as a pattern: * then the text. None when that text has
    glob brackets in it, since the unknown part may have opened a [class] the text closes (f"data/[{x}]*.csv")."""
    if not t or "[" in t or "]" in t:
        return None
    return "*" + t


def listed(code: str):
    """What a run's code lists: None when it lists nothing, "all" when it lists a folder or anything that can't be
    worked out (every data file counts as read), else the patterns its globs match a file name by (the last part of
    each, and any text in the code ending in a data extension, for a file named from a found one). Code that isn't
    Python, a lister called by another name or handed on uncalled, a lister's name anywhere else in the text (a comment,
    a string), a found file's folder or a name put in its place (parent, dirname, with_name) all count as "all": a file
    the code may have read is never left out."""
    code = code or ""
    if not LISTS_DIR.search(code) and not re.search(r"\b(?:i|r)?glob\b|\blistdir\b|\bscandir\b|\biterdir\b|\bwalk\b", code):
        return None
    if "data" not in code:                            # as before: a listing that never names data/ isn't of the lab's files
        return None
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return "all"
    pats, calls, callees = [], 0, set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:                           # from glob import glob as g: g(...) is a lister by another name
                if a.asname and (a.name.split(".")[-1] in LISTERS or a.name in ("glob", "os", "pathlib", "os.path")):
                    return "all"
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
        if name not in LISTERS:
            continue
        calls += 1
        callees.add(id(f))
        if name not in GLOBS:
            return "all"                                # a folder's whole listing
        arg = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg in ("pathname", "pattern")), None)
        t = _tail(arg) if arg is not None else None
        if t is None:
            return "all"
        last = t.rstrip("/").rsplit("/", 1)[-1] if t.rstrip("/") else "*"
        pats.append(last or "*")
    for n in ast.walk(tree):                            # a found file's folder, or a name put in its place: anything beside it
        if isinstance(n, ast.Attribute) and n.attr in ("parent", "parents", "dirname", "with_name", "with_stem"):
            return "all"
        if isinstance(n, ast.Name) and n.id == "dirname":
            return "all"
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "with_suffix" and not (
                n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
            return "all"
    for n in ast.walk(tree):                            # a lister's name that isn't the function of a call: map(os.listdir, …)
        if isinstance(n, ast.Attribute) and n.attr in LISTERS and id(n) not in callees:
            return "all"
        if isinstance(n, ast.Name) and n.id in LISTERS and id(n) not in callees and not isinstance(n.ctx, ast.Store):
            if n.id not in ("glob",) or not _module_use(tree, n):
                return "all"
    if len(LISTS_DIR.findall(code)) > calls:            # "glob(" in a string, a comment or an exec'd snippet
        return "all"
    if any(fnmatch.fnmatchcase("data", p) or fnmatch.fnmatchcase("data", p.lower()) for p in pats):
        return "all"                                    # a pattern that matches data/ itself: what's under it is listed next
    if pats:
        # a name made from a matched one ("x.wav" -> "x.json", f.replace('.csv', '.parquet')): any text in the code that
        # ends in a data file's extension, or is one, counts as a pattern of its own, so a paired file isn't left out
        exts = tuple(e.lower() for e in DATA_EXT)
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.strip():
                last = n.value.strip().rstrip("/").rsplit("/", 1)[-1].lower()
                if last.endswith(exts):
                    pats.append("*" + last)
                elif "." + last in exts:                # 'json', 'wav': an extension written without its dot
                    pats.append("*." + last)
    return pats or None


def _module_use(tree, n) -> bool:
    """`glob` named as the module (glob.glob(…)), not as a function handed on."""
    for p in ast.walk(tree):
        if isinstance(p, ast.Attribute) and p.value is n:
            return True
    return False


def glob_reads(pats: list, name: str, mid: str) -> bool:
    """Whether a glob's pattern can match a lab file in data/: its name as staged there (sandbox.stage: the last part,
    / as _, or under its id when two share a name), and each part of its path, since a matched folder can be read next."""
    safe = os.path.basename(str(name)).replace("/", "_")
    names = {safe, f"{mid}-{safe}", str(name), mid, *str(name).split("/")}
    names = {x for x in names if x}
    # as the machine matches (case kept), and either case besides: a looser match only ever counts more files
    return any(fnmatch.fnmatchcase(x, p) or fnmatch.fnmatchcase(x.lower(), p.lower()) for p in pats for x in names)


# ================================================================ the separate process: decode and measure audio
LOCAL_ONLY = ("-protocol_whitelist", "file,pipe")   # an untrusted file (a playlist, say) never makes ffmpeg reach out
# Only real audio containers are opened. A concat or HLS playlist (even one named .wav) would otherwise make ffmpeg
# read other files beside it on disk, such as another lab's recording, through the allowed file protocol.
AUDIO_DEMUXERS = ("-format_whitelist", "wav,flac,mp3,ogg,mov,aac,aiff,matroska")


def _probe(path: str) -> dict:
    """The file's own sample rate, channels and length, from ffprobe (or the WAV header)."""
    if shutil.which("ffprobe"):
        try:
            r = subprocess.run(["ffprobe", "-v", "error", *LOCAL_ONLY, *AUDIO_DEMUXERS, "-show_entries",
                                "stream=codec_type,codec_name,sample_rate,channels:format=duration,format_name",
                                "-of", "json", path], capture_output=True, timeout=15)
            d = json.loads(r.stdout or b"{}")
            st = next((s for s in d.get("streams") or [] if s.get("codec_type") == "audio"), None)
            if st:
                dur = (d.get("format") or {}).get("duration")
                return {"rate": int(st.get("sample_rate") or 0) or None, "channels": int(st.get("channels") or 0) or None,
                        "codec": st.get("codec_name"), "format": (d.get("format") or {}).get("format_name"),
                        "duration": float(dur) if dur not in (None, "N/A") else None}
            return {"error": "no audio stream in it"}
        except (subprocess.TimeoutExpired, ValueError, OSError):
            return {"error": "it couldn't be read as audio"}
    import wave
    try:
        with wave.open(path, "rb") as w:
            return {"rate": w.getframerate(), "channels": w.getnchannels(), "codec": f"pcm_{8 * w.getsampwidth()}", "format": "wav",
                    "duration": w.getnframes() / float(w.getframerate() or 1)}
    except (wave.Error, EOFError, OSError, struct.error):
        return {"error": "it isn't a WAV file Python can read (and this machine has no ffmpeg for other formats)"}


def _decode(path: str, rate: Optional[int], channels: Optional[int]) -> tuple:
    """(original-rate interleaved s16 samples, 16 kHz mono s16 samples), the first SECONDS_MAX seconds."""
    if shutil.which("ffmpeg"):
        base = ["ffmpeg", "-nostdin", "-v", "error", *LOCAL_ONLY, *AUDIO_DEMUXERS, "-t", str(SECONDS_MAX), "-i", path, "-map", "0:a:0", "-f", "s16le",
                "-acodec", "pcm_s16le"]
        raw = subprocess.run(base + ["-"], capture_output=True, timeout=25)
        mono = subprocess.run(base + ["-ac", "1", "-ar", str(RATE), "-"], capture_output=True, timeout=25)
        if raw.returncode != 0 or mono.returncode != 0:
            raise ValueError((raw.stderr or mono.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or ["it couldn't be decoded"])
        a, m = array.array("h"), array.array("h")
        a.frombytes(raw.stdout[:len(raw.stdout) // 2 * 2])
        m.frombytes(mono.stdout[:len(mono.stdout) // 2 * 2])
        if sys.byteorder == "big":
            a.byteswap(); m.byteswap()
        return a, m
    import wave
    with wave.open(path, "rb") as w:
        width, ch, sr = w.getsampwidth(), w.getnchannels(), w.getframerate()
        data = w.readframes(int(min(w.getnframes(), sr * SECONDS_MAX)))
    if width == 2:
        a = array.array("h")
        a.frombytes(data[:len(data) // 2 * 2])
        if sys.byteorder == "big":
            a.byteswap()
    elif width == 1:                                  # unsigned 8-bit
        a = array.array("h", ((b - 128) << 8 for b in data))
    elif width in (3, 4):                             # keep the top 16 bits
        a = array.array("h", (int.from_bytes(data[i + width - 2:i + width], "little", signed=True) for i in range(0, len(data) - width + 1, width)))
    else:
        raise ValueError(f"{8 * width}-bit samples")
    mono = [sum(a[i:i + ch]) / ch for i in range(0, len(a) - ch + 1, ch)] if ch > 1 else list(a)
    step = max(1, sr // RATE)                         # a boxcar down to about 16 kHz: enough for coarse bands
    m = array.array("h", (int(sum(mono[i:i + step]) / step) for i in range(0, len(mono) - step + 1, step)))
    return a, m


def _fft(re_: list, im: list) -> None:
    """In-place radix-2 FFT (len a power of two)."""
    n = len(re_)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            re_[i], re_[j] = re_[j], re_[i]
            im[i], im[j] = im[j], im[i]
    size = 2
    while size <= n:
        half, ang = size // 2, -2 * math.pi / size
        wr = [math.cos(ang * k) for k in range(half)]
        wi = [math.sin(ang * k) for k in range(half)]
        for start in range(0, n, size):
            for k in range(half):
                a, b = start + k, start + k + half
                tr = wr[k] * re_[b] - wi[k] * im[b]
                ti = wr[k] * im[b] + wi[k] * re_[b]
                re_[b], im[b] = re_[a] - tr, im[a] - ti
                re_[a] += tr
                im[a] += ti
        size *= 2


def _png(rows: list, width: int) -> bytes:
    """A greyscale-on-paper PNG (RGB): each row a list of 0..1 intensities, top row first."""
    paper, ink = (255, 255, 255), (28, 30, 34)
    raw = bytearray()
    for row in rows:
        raw.append(0)
        for v in row:
            v = min(1.0, max(0.0, v))
            raw += bytes(int(round(p + (q - p) * v)) for p, q in zip(paper, ink))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, len(rows), 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def _db(x: float) -> Optional[float]:
    return round(20 * math.log10(x), 1) if x > 0 else None


def measure(path: str) -> dict:
    """The audio report and the spectrogram's PNG (base64), for one file. Runs in the separate process."""
    info = _probe(path)
    if info.get("error"):
        return {"error": info["error"]}
    try:
        a, m = _decode(path, info.get("rate"), info.get("channels"))
    except (ValueError, OSError, struct.error, EOFError) as e:
        return {"error": f"it couldn't be decoded ({str(e)[:160]})"}
    except subprocess.TimeoutExpired:
        return {"error": "decoding it took too long"}
    if not len(a) or not len(m):
        return {"error": "it holds no audio samples"}
    full = 32768.0
    peak = max(abs(max(a)), abs(min(a))) / full
    rms = math.sqrt(math.fsum(x * x for x in a) / len(a)) / full
    clipped = a.count(32767) + a.count(-32768)
    frame = RATE // 20                                     # 50 ms
    silent = total = 0
    for i in range(0, len(m) - frame + 1, frame):
        seg = m[i:i + frame]
        r = math.sqrt(math.fsum(x * x for x in seg) / frame) / full
        total += 1
        silent += (r <= 0 or 20 * math.log10(r) < SILENT_DB)
    # the spectrum: Hann-windowed frames spread across the analysed span
    n_frames = max(1, min(FRAMES_MAX, (len(m) - FFT) // (FFT // 2) + 1)) if len(m) >= FFT else 1
    hop = (len(m) - FFT) / (n_frames - 1) if n_frames > 1 and len(m) > FFT else 0
    win = [0.5 - 0.5 * math.cos(2 * math.pi * k / (FFT - 1)) for k in range(FFT)]
    hz = RATE / FFT
    bands = [0.0] * len(BANDS)
    cents, flats, cols = [], [], []
    for f in range(n_frames):
        s = int(round(f * hop))
        seg = list(m[s:s + FFT]) + [0] * max(0, FFT - len(m[s:s + FFT]))
        re_ = [seg[k] / full * win[k] for k in range(FFT)]
        im = [0.0] * FFT
        _fft(re_, im)
        p = [re_[k] * re_[k] + im[k] * im[k] for k in range(FFT // 2)]
        tot = math.fsum(p)
        for b, (lo, hi) in enumerate(BANDS):
            bands[b] += math.fsum(p[int(lo / hz):int(hi / hz)])
        if tot > 1e-12:
            cents.append(math.fsum(k * hz * p[k] for k in range(len(p))) / tot)
            pos = [x for x in p[1:] if x > 0]
            if pos:
                flats.append(math.exp(math.fsum(math.log(x) for x in pos) / len(pos)) / (math.fsum(pos) / len(pos)))
        cols.append([10 * math.log10(p[2 * k] + p[2 * k + 1] + 1e-12) for k in range(FFT // 4)])
    btot = math.fsum(bands) or 1.0
    seg_n = min(10, len(cents)) or 1
    over = [cents[int(i * len(cents) / seg_n):int((i + 1) * len(cents) / seg_n)] for i in range(seg_n)] if cents else []
    top = max((max(c) for c in cols), default=0.0)
    rows = [[(cols[x][y] - (top - 80)) / 80 for x in range(len(cols))] for y in range(FFT // 4 - 1, -1, -1)]
    png = _png(rows, len(cols))
    analysed = len(m) / RATE
    return {"kind": "audio", "codec": info.get("codec"), "format": info.get("format"),
            "duration": round(info["duration"], 3) if info.get("duration") else round(len(a) / max(1, (info.get("rate") or RATE) * (info.get("channels") or 1)), 3),
            "analysed": round(analysed, 3), "rate": info.get("rate"), "channels": info.get("channels"),
            "rms_dbfs": _db(rms), "peak_dbfs": _db(peak), "silent": round(silent / total, 3) if total else None,
            "clipped": clipped, "clipped_share": round(clipped / len(a), 5),
            "bands": [{"from": lo, "to": hi, "share": round(b / btot, 3)} for (lo, hi), b in zip(BANDS, bands)],
            "centroid": [round(math.fsum(o) / len(o)) for o in over if o], "centroid_mean": round(math.fsum(cents) / len(cents)) if cents else None,
            "flatness": round(math.fsum(flats) / len(flats), 3) if flats else None,
            "png": base64.b64encode(png).decode()}


def _limit_self() -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (1 << 31, 1 << 31))     # 2 GB: a hostile file can't eat the machine
    except Exception:
        pass


if __name__ == "__main__":                              # the separate process
    _limit_self()
    if len(sys.argv) == 3 and sys.argv[1] == "--audio":
        try:
            out = measure(sys.argv[2])
        except Exception as e:                          # never a traceback: one line the hub passes on
            out = {"error": f"it couldn't be measured ({type(e).__name__})"}
        sys.stdout.write(json.dumps(out))
        sys.exit(0)
    sys.exit(2)


# ================================================================ the hub's side
class DataCheckError(Exception):
    pass


def is_audio(name: str) -> bool:
    return os.path.splitext(name or "")[1].lower() in AUDIO_EXT


def is_table(name: str) -> bool:
    return os.path.splitext(name or "")[1].lower() in TABLE_EXT


def is_data(name: str) -> bool:
    return os.path.splitext(name or "")[1].lower() in DATA_EXT


def inspect_audio(path: str, timeout: float = TIMEOUT) -> dict:
    """Measure an audio file in its own process. The report, with `png` (bytes) or `error`."""
    if os.path.getsize(path) > SIZE_MAX:
        return {"error": f"it's over {SIZE_MAX // 2 ** 20} MB"}
    try:
        r = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), "--audio", path], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"error": f"checking it took over {int(timeout)} seconds"}
    try:
        out = json.loads(r.stdout or b"{}")
    except ValueError:
        out = {}
    if not out:
        return {"error": "it couldn't be measured"}
    if out.get("png"):
        try:
            out["png"] = base64.b64decode(out["png"])
        except ValueError:
            out.pop("png")
    return out


def khz(v) -> str:
    return "–" if v is None else f"{v / 1000:.1f} kHz" if v >= 1000 else f"{int(v)} Hz"


def audio_words(name: str, r: dict) -> str:
    """The report in a few lines, for an agent and the notebook."""
    if r.get("error"):
        return f"{name}: {r['error']}."
    dur = r.get("duration") or 0
    lines = [f"{name}: {dur:.2f} s of audio" + (f" (the first {r['analysed']:.0f} s measured)" if r.get("analysed") and r["analysed"] + 0.5 < dur else "")
             + f", {r.get('rate') or '?'} Hz, {r.get('channels') or '?'} channel{'s' if (r.get('channels') or 0) != 1 else ''}"
             + (f", {r['codec']}" if r.get("codec") else "") + "."]
    lines.append(f"Loudness: RMS {r['rms_dbfs'] if r.get('rms_dbfs') is not None else '-inf'} dBFS, peak {r['peak_dbfs'] if r.get('peak_dbfs') is not None else '-inf'} dBFS; "
                 f"{round(100 * (r.get('silent') or 0))}% silent (50 ms frames under {SILENT_DB:g} dBFS); "
                 f"{r.get('clipped', 0):,} clipped sample{'s' if r.get('clipped') != 1 else ''}.")
    if r.get("bands"):
        lines.append("Energy by band: " + ", ".join(f"{khz(b['from'])}–{khz(b['to'])} {round(100 * b['share'])}%" for b in r["bands"]) + ".")
    if r.get("centroid"):
        flat = r.get("flatness")
        lines.append(f"Spectral centroid over time: {', '.join(khz(x) for x in r['centroid'])} (mean {khz(r['centroid_mean'])})"
                     + (f"; flatness {flat:.2f} ({'noise-like, broadband' if flat >= 0.3 else 'tonal or structured' if flat < 0.1 else 'mixed'})" if flat is not None else "") + ".")
    warn = []
    if (r.get("silent") or 0) > 0.5:
        warn.append("mostly silence")
    if (r.get("clipped_share") or 0) > 0.001:
        warn.append("clipped")
    if r.get("rms_dbfs") is not None and r["rms_dbfs"] < -45:
        warn.append("very quiet")
    if dur and dur < 0.5:
        warn.append("under half a second")
    if warn:
        lines.append("Watch out: " + ", ".join(warn) + ".")
    return "\n".join(lines)


# ---------------------------------------------------------------- other data files: what format, how big, what shape
MAGIC = {".parquet": (b"PAR1", "Parquet"), ".h5": (b"\x89HDF\r\n\x1a\n", "HDF5"), ".hdf5": (b"\x89HDF\r\n\x1a\n", "HDF5"),
         ".feather": (b"ARROW1", "Feather (Arrow)"), ".gz": (b"\x1f\x8b", "gzip")}


def _npy_header(head: bytes) -> dict:
    """A .npy file's own header (dtype, shape, order), read without loading the array or running anything in it."""
    import ast
    if head[:6] != b"\x93NUMPY" or len(head) < 10:
        raise ValueError("it isn't a NumPy .npy file")
    major = head[6]
    n, at = (int.from_bytes(head[8:10], "little"), 10) if major == 1 else (int.from_bytes(head[8:12], "little"), 12)
    text = head[at:at + n]
    if len(text) < n or n > 65536:
        raise ValueError("its .npy header is cut short")
    h = ast.literal_eval(text.decode("latin-1"))
    if not isinstance(h, dict) or "descr" not in h or not isinstance(h.get("shape"), tuple):
        raise ValueError("its .npy header isn't one NumPy wrote")
    return {"dtype": str(h["descr"]), "shape": [int(x) for x in h["shape"]], "fortran_order": bool(h.get("fortran_order"))}


def inspect_other(path: str, name: str) -> dict:
    """A data file that isn't audio or a table, opened only as far as its own header says what it holds: its format,
    size and sha256, and for arrays their dtype and shape, for archives their members. Nothing in it is run or unpickled."""
    import hashlib
    import zipfile
    ext = os.path.splitext(name or "")[1].lower()
    size = os.path.getsize(path)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        head = f.read(70000)
        h.update(head)
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    out = {"format": ext.strip("."), "size": size, "sha256": h.hexdigest()}
    try:
        if ext == ".npy":
            out.update(_npy_header(head))
        elif ext in (".npz", ".zip"):
            with zipfile.ZipFile(path) as z:
                infos = z.infolist()
                out["members"] = len(infos)
                out["unpacked"] = sum(i.file_size for i in infos)
                arrays = []
                for i in infos[:20]:
                    item = {"name": i.filename[:120], "size": i.file_size}
                    if i.filename.endswith(".npy"):
                        with z.open(i) as m:
                            item.update(_npy_header(m.read(4096)))
                    arrays.append(item)
                out["items"] = arrays
        elif ext in MAGIC:
            magic, fmt = MAGIC[ext]
            if not head.startswith(magic):
                raise ValueError(f"it doesn't start the way a {fmt} file does")
            if ext == ".parquet":
                with open(path, "rb") as f:
                    f.seek(max(0, size - 4))
                    if f.read(4) != b"PAR1":
                        raise ValueError("it doesn't end the way a Parquet file does")
        elif ext in (".pkl", ".pickle"):                  # never unpickled: protocol 2+ says its version, 0 and 1 don't
            if not head:
                raise ValueError("it's empty")
            out["protocol"] = head[1] if head[:1] == b"\x80" and len(head) > 1 else None
        elif ext == ".mat":
            out["header"] = head[:116].decode("latin-1", "replace").strip("\x00 ")[:116] if head[:6] == b"MATLAB" else None
        elif ext in (".txt", ".arff"):
            with open(path, "rb") as f:
                data = f.read(SIZE_MAX)
            text = data.decode("utf-8", "replace")
            out["lines"] = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
            if ext == ".arff":
                low = [x.strip().lower() for x in text.splitlines()]
                out["attributes"] = sum(1 for x in low if x.startswith("@attribute"))
                at = next((i for i, x in enumerate(low) if x.startswith("@data")), None)
                out["rows"] = sum(1 for x in low[at + 1:] if x and not x.startswith("%")) if at is not None else 0
    except (ValueError, SyntaxError, zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError) as e:
        return {**out, "error": str(e) or "it couldn't be read"}
    return out


def other_words(name: str, r: dict) -> str:
    size = r.get("size") or 0
    head = f"{name}: {r.get('format') or 'data'} file, {size:,} bytes, sha256 {str(r.get('sha256') or '')[:12]}"
    if r.get("error"):
        return f"{head}. {r['error'][:1].upper() + r['error'][1:]}."
    more = []
    if r.get("shape") is not None:
        more.append(f"an array of {r['dtype']}, shape ({', '.join(str(x) for x in r['shape'])}{',' if len(r['shape']) == 1 else ''})")
    if r.get("members") is not None:
        more.append(f"{r['members']} member{'s' if r['members'] != 1 else ''}, {r['unpacked']:,} bytes unpacked")
        arrays = [f"{i['name']} {i['dtype']} ({', '.join(str(x) for x in i['shape'])})" for i in r.get("items") or [] if "shape" in i]
        if arrays:
            more.append("arrays " + "; ".join(arrays[:6]))
    if r.get("lines") is not None:
        more.append(f"{r['lines']:,} line{'s' if r['lines'] != 1 else ''}")
    if r.get("attributes") is not None:
        more.append(f"{r['attributes']} attributes, {r['rows']:,} data rows")
    if r.get("protocol") is not None:
        more.append(f"pickle protocol {r['protocol']} (never unpickled here)")
    return head + (": " + "; ".join(more) if more else "") + "."


# ---------------------------------------------------------------- known datasets: their name, record, licence, recordings
KNOWN = [
    # (pattern on the source link or id, dataset, licence, how a clip's name gives its source recording)
    (re.compile(r"karolpiczak/ESC-50", re.I), "ESC-50", "CC BY-NC 3.0", re.compile(r"^\d+-(\w+)-[A-Z]-\d+\.\w+$")),
    (re.compile(r"zenodo\.org/(?:api/)?records?/4060432|^zenodo:4060432$|Fhrozen/FSD50k", re.I), "FSD50K", "CC BY 4.0", re.compile(r"^(\d+)\.\w+$")),
    (re.compile(r"zenodo\.org/(?:api/)?records?/1203745|^zenodo:1203745$|urbansound8k", re.I), "UrbanSound8K", "CC BY-NC 3.0",
     re.compile(r"^(\d+)-\d+-\d+-\d+\.\w+$")),
]
MEDIA = ("freesound", "openverse", "wikimedia")     # fetch_dataset's media sources: each file keeps its author, tags and page
LABEL_COLS = ("category", "label", "labels", "class", "class_name", "classname", "tag")
NAME_COLS = ("filename", "fname", "file", "file_name", "slice_file_name", "path", "audio", "clip")


def known(where: str) -> Optional[tuple]:
    for rx, name, lic, rec in KNOWN:
        if rx.search(where or ""):
            return name, lic, rec
    return None


class DataChecks:
    def __init__(self, hub):
        """hub: store, now, labs, files, save_bytes, research, provenance, lab_changed."""
        self.hub = hub
        with hub.store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            if "meta" not in {r["name"] for r in c.execute("PRAGMA table_info(file_sources)")}:
                c.execute("ALTER TABLE file_sources ADD COLUMN meta TEXT")   # a clip's author, tags and page; a model file's path

    # ------------------------------------------------------------ where a file came from
    def fetched(self, c, lab_id: str, mid: str, by: str, source: str, ident: str, url: str, name: str,
                license: Optional[str] = None, record: Optional[str] = None, dataset: Optional[str] = None,
                recording: Optional[str] = None, meta: Optional[dict] = None) -> None:
        """fetch_dataset or fetch_model brought this file in: its dataset (or model), record, link, licence and original
        name; for media, its author, tags and page (`meta`); for a model, its commit (`record`) and path in it."""
        k = known(url) or known(ident) or known(f"{source}:{ident}")
        dataset = dataset or (k[0] if k else (ident if source == "huggingface" else f"{source} {ident}" if source in ("zenodo", "openml") else None))
        rec = recording
        if not rec and k and k[2]:
            m = k[2].match(name)
            rec = f"{k[0]}:{m.group(1)}" if m else None
        c.execute("INSERT OR REPLACE INTO file_sources(file,lab,source,dataset,record,url,license,original,label,recording,run,made_from,by,at,meta)"
                  " VALUES (?,?,?,?,?,?,?,?,NULL,?,NULL,NULL,?,?,?)",
                  (mid, lab_id, source, dataset, record or (None if source == "url" else ident), url, license or (k[1] if k else None),
                   name, rec, by, self.hub.now(), json.dumps(meta)[:20000] if meta else None))
        self.label_lab(c, lab_id)

    def models(self, c, lab_id: str) -> dict:
        """The models fetch_model brought into this lab: {repo: {"commit", "files": [(file id, path in the repo,
        artifact, size, sha256)]}}, the latest commit fetched of each only (a model fetched again at a new commit
        replaces the older one in runs)."""
        rows = c.execute("SELECT s.file, s.dataset, s.record, s.original, s.meta, m.artifact, m.size FROM lab_files f "
                         "JOIN file_sources s ON s.file=f.file JOIN media m ON m.id=f.file "
                         "WHERE f.lab=? AND s.source='huggingface-model' AND m.revoked IS NULL ORDER BY f.id", (lab_id,)).fetchall()
        latest = {r["dataset"]: r["record"] for r in rows}
        out: dict = {}
        for r in rows:
            if r["record"] == latest[r["dataset"]] and r["artifact"]:
                parts = out.setdefault(r["dataset"], {"commit": r["record"], "files": []})["files"]
                if all(p[1] != r["original"] for p in parts):
                    sha = str((json.loads(r["meta"] or "{}") if r["meta"] else {}).get("sha256") or "")
                    parts.append((r["file"], r["original"], r["artifact"], r["size"] or 0, sha))
        return out

    def model_file_ids(self, c, lab_id: str) -> set:
        return {r["file"] for r in c.execute("SELECT s.file FROM file_sources s JOIN lab_files f ON f.file=s.file AND f.lab=? "
                                             "WHERE s.source='huggingface-model'", (lab_id,))}

    def made(self, c, lab_id: str, mid: str, by: str, run: Optional[str], made_from: list, what: str = "run",
             recs: Optional[list] = None) -> None:
        """A file a run (or a data check) wrote: which run, and the files it read. Clips cut from one recording keep it.
        recs: the recordings of made_from (sources_of), worked out before the write when many files share them."""
        recs = self.sources_of(c, lab_id, made_from) if recs is None else recs
        c.execute("INSERT OR REPLACE INTO file_sources(file,lab,source,dataset,record,url,license,original,label,recording,run,made_from,by,at)"
                  " VALUES (?,?,?,NULL,NULL,NULL,NULL,NULL,NULL,?,?,?,?,?)",
                  (mid, lab_id, what, recs[0] if len(recs) == 1 else None, run, json.dumps(list(made_from)[:40]), by, self.hub.now()))

    def sources_of(self, c, lab_id: str, made_from: list) -> list:
        """The source recordings these files are, or were cut from, each worked out once."""
        seen = {}
        return sorted({x for f in made_from for x in [self.recording(c, lab_id, f, seen=seen)] if x})

    def source(self, c, mid: str):
        return c.execute("SELECT * FROM file_sources WHERE file=?", (mid,)).fetchone()

    def recording(self, c, lab_id: str, mid: str, depth: int = 0, seen: Optional[dict] = None) -> Optional[str]:
        """The source recording a file is (or was cut from): a dataset's own recording id, else the file itself.
        seen: what's already worked out in this pass (a file several others were cut from is looked up once)."""
        if seen is not None and (mid, depth) in seen:
            return seen[(mid, depth)]
        s = self.source(c, mid)
        out = f"file:{mid}"
        if s and s["recording"]:
            out = s["recording"]
        elif s and s["made_from"] and depth < 4:
            recs = {self.recording(c, lab_id, f, depth + 1, seen) for f in json.loads(s["made_from"] or "[]")}
            recs.discard(None)
            if len(recs) == 1:
                out = recs.pop()
        if seen is not None:
            seen[(mid, depth)] = out
        return out

    def label_lab(self, c, lab_id: str) -> int:
        """Labels from a dataset's own metadata table in the lab (ESC-50's esc50.csv, FSD50K's dev.csv…), for its clips."""
        from .research import ResearchError, records
        rows = c.execute("SELECT s.file, s.original FROM file_sources s JOIN lab_files f ON f.file=s.file AND f.lab=? "
                         "WHERE s.label IS NULL AND s.original IS NOT NULL", (lab_id,)).fetchall()
        clips = {}
        for r in rows:
            if is_audio(r["original"]):
                clips.setdefault(r["original"], []).append(r["file"])
                clips.setdefault(os.path.splitext(r["original"])[0], []).append(r["file"])
        if not clips:
            return 0
        tables = c.execute("SELECT s.file, s.original FROM file_sources s JOIN lab_files f ON f.file=s.file AND f.lab=? "
                           "WHERE s.source IN ('url','zenodo','huggingface','openml')", (lab_id,)).fetchall()
        n = 0
        for t in tables:
            if not is_table(t["original"] or ""):
                continue
            try:
                aid = self.hub.files.row(t["file"])["artifact"]
                if (self.hub.files.blobs.size(aid) or 0) > SIZE_MAX:   # never fetched from R2 only to be skipped
                    continue
                path = self.hub.files.blob(aid)
                if not path or os.path.getsize(path) > SIZE_MAX:
                    continue
                with open(path, "rb") as f:
                    data = f.read()
                for rec in records(data, t["original"]):
                    low = {k.lower(): v for k, v in rec.items()}
                    key = next((str(low[k]).strip() for k in NAME_COLS if k in low and str(low[k]).strip()), None)
                    lab = next((str(low[k]).strip() for k in LABEL_COLS if k in low and str(low[k]).strip()), None)
                    if not key or not lab:
                        continue
                    for mid in clips.get(os.path.basename(key), []) + clips.get(os.path.splitext(os.path.basename(key))[0], []):
                        first = lab.split(",")[0].strip().replace("_", " ")      # FSD50K lists the most specific label first
                        c.execute("UPDATE file_sources SET label=? WHERE file=? AND label IS NULL", (first[:120], mid))
                        n += 1
            except (ResearchError, OSError, ValueError, Exception):
                continue
        return n

    def origin(self, c, lab_id: str, mid: str, name: str, by: Optional[str] = None, run: Optional[str] = None,
               task: Optional[int] = None) -> dict:
        """Where a lab file came from, for a list: kind (fetched | run | check | uploaded | written), a friendly name,
        and the plain words."""
        s = self.source(c, mid)
        stem = os.path.splitext(name or "")[0]
        if s and s["source"] == "huggingface-model":
            words = f"model {s['dataset']} at commit {(s['record'] or '')[:12]}" + (f", licence {s['license']}" if s["license"] else ", licence not said")
            return {"kind": "fetched", "friendly": f"{s['dataset']} · {s['original']}", "words": words, "url": s["url"], "dataset": s["dataset"],
                    "label": None, "license": s["license"], "record": s["record"], "recording": None, "known": True, "model": True}
        if s and s["source"] in MEDIA:
            meta = json.loads(s["meta"] or "{}") if "meta" in s.keys() else {}
            title = meta.get("title") or stem
            words = (f"a table of {meta['listing']} file{'s' if meta['listing'] != 1 else ''} fetched from {s['dataset'] or s['source']}, "
                     "with each one's licence, author and page" if meta.get("listing") else
                     f"from {s['dataset'] or s['source']}" + (f" by {meta['author']}" if meta.get("author") else "")
                     + (f", licence {s['license']}" if s["license"] else ", licence not said") + (f", page {s['url']}" if s["url"] else ""))
            return {"kind": "fetched", "friendly": f"{title} · {s['dataset'] or s['source']}", "words": words, "url": s["url"],
                    "dataset": s["dataset"], "label": None, "license": s["license"], "record": s["record"], "recording": s["recording"],
                    "known": True, "author": meta.get("author"), "tags": meta.get("tags")}
        if s and s["source"] in ("url", "zenodo", "huggingface", "openml"):
            ds = s["dataset"] or s["source"]
            friendly = " · ".join(x for x in (s["label"], f"{ds} {stem}" if ds else stem) if x)
            words = (f"from {ds}" + (f" (record {s['record']})" if s["record"] and s["record"] not in (ds or "") else "")
                     + (f", labelled “{s['label']}”" if s["label"] else "") + (f", licence {s['license']}" if s["license"] else ""))
            return {"kind": "fetched", "friendly": friendly, "words": words, "url": s["url"], "dataset": ds, "label": s["label"],
                    "license": s["license"], "record": s["record"], "recording": s["recording"], "known": True}
        made_run = (s["run"] if s and s["run"] else None) or run
        if s and s["source"] == "check":
            src = json.loads(s["made_from"] or "[]")
            return {"kind": "check", "friendly": name, "words": "made by a data check", "from_files": src, "known": True}
        if made_run or (s and s["source"] == "run"):
            title = None
            if made_run and not made_run.startswith("code_run:") and c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
                x = c.execute("SELECT title FROM experiments WHERE id=?", (made_run,)).fetchone()
                title = x["title"] if x else None
            src = json.loads(s["made_from"] or "[]") if s else []
            names = [r["name"] for f in src[:3] for r in [c.execute("SELECT name FROM media WHERE id=?", (f,)).fetchone()] if r and r["name"]]
            words = (f"made by run “{title}”" if title else "made by a run's code") + (f" from {', '.join(names)}" if names else "")
            return {"kind": "run", "friendly": name, "words": words, "run": made_run, "from_files": src, "known": True}
        who = by
        person = bool(who and c.execute("SELECT 1 FROM agents WHERE handle=? AND role='human'", (who,)).fetchone())
        if person:
            media = os.path.splitext(name or "")[1].lower() in AUDIO_EXT + (".mp4", ".mov", ".mkv")     # a recording: where it was made matters
            return {"kind": "uploaded", "friendly": name, "known": True,
                    "words": f"uploaded by {who}" + ("; where it was recorded isn't said" if media else "; where it came from isn't said")}
        return {"kind": "written", "friendly": name, "words": f"added by {who}" + (" with a task" if task else "") + "; its source isn't recorded",
                "known": False}

    # ------------------------------------------------------------ inspect_data
    def checks_of(self, c, lab_id: str, mid: str):
        return c.execute("SELECT * FROM data_checks WHERE lab=? AND file=? ORDER BY id DESC LIMIT 1", (lab_id, mid)).fetchone()

    def inspect(self, me: str, lab: dict, task: Optional[int], ids: list) -> str:
        """inspect_data: each file measured, the report kept (with a spectrogram for audio) and evidence for claims."""
        hub = self.hub
        ids = [str(i).strip() for i in ids if str(i).strip()]
        if not ids:
            raise DataCheckError("id: a lab file's id (from lab_files), or ids: up to 12 of them.")
        if len(ids) > IDS_MAX:
            raise DataCheckError(f"ids: at most {IDS_MAX} files in one call.")
        out = []
        for mid in dict.fromkeys(ids):
            with hub.store.ro() as c:
                f = hub.labs.has_file(c, lab["id"], mid)
            if not f or f["revoked"]:
                raise DataCheckError(f"{mid} isn't one of this lab's files. Its files are listed by lab_files.")
            name = f["name"] or mid
            art = hub.files.row(mid)["artifact"]
            size = hub.files.blobs.size(art) if art else None   # known before any copy is fetched from R2
            ptr = hub.files.pointer(art) if size is None else None   # a model file kept on Hugging Face
            if ptr:
                size = ptr["size"]
            path = hub.files.blob(art) if not ptr and size is not None and size <= SIZE_MAX else None
            if size is None or (not ptr and size <= SIZE_MAX and not path):
                out.append(f"{name}: it has no content BouncingMoon can read.")
                continue
            if size > SIZE_MAX:
                out.append(f"{name}: it's over {SIZE_MAX // 2 ** 20} MB, more than inspect_data opens. Measure it with run_code.")
                continue
            with contextlib.ExitStack() as held:
                if ptr:                                          # fetched from its commit and checked, for this look only
                    from .files import FileError
                    from .remote import RemoteError
                    try:
                        path = held.enter_context(hub.files.local(art, SIZE_MAX))
                    except (RemoteError, FileError) as e:
                        out.append(f"{name}: " + ("Hugging Face didn't answer, so it couldn't be opened. Try again in a few minutes."
                                                  if getattr(e, "down", False) else str(e)))
                        continue
                words = self._inspect_one(me, lab, task, mid, name, path)
            with hub.store.ro() as c:
                o = self.origin(c, lab["id"], mid, name, f["created_by"], *self._lab_row(c, lab["id"], mid))
            out.append(words + f"\nSource: {o['words']}.")
        return self._inspected(me, lab, task, ids, out)

    def _inspect_one(self, me, lab, task, mid, name, path) -> str:
        """One file measured and its check recorded: the words said about it."""
        if is_audio(name) or (not is_table(name) and self._sniff_audio(path)):
            r = inspect_audio(path)
            png = r.pop("png", None)
            words = audio_words(name, r)
            image = None
            if png and not r.get("error"):
                image = self._keep_image(me, lab, task, mid, name, png)
                if image:
                    words += f"\nSpectrogram: {os.path.splitext(name)[0]}.spectrogram.png ({image}), in the lab's files."
            self._record(me, lab, task, mid, "audio" if not r.get("error") else "error", r, image, words)
        elif is_table(name):
            from .research import ResearchError, profile, profile_text
            with open(path, "rb") as fh:
                data = fh.read(SIZE_MAX)
            try:
                p = profile(data, name)
                words = profile_text(p)
                self._record(me, lab, task, mid, "table", {k: p[k] for k in ("rows", "columns", "duplicates", "truncated")}, None, words)
            except ResearchError as e:
                words = f"{name}: {e}"
                self._record(me, lab, task, mid, "error", {"error": str(e)}, None, words)
            except Exception:
                words = f"{name}: it couldn't be read as a table."
                self._record(me, lab, task, mid, "error", {"error": "unreadable"}, None, words)
        elif is_data(name):
            r = inspect_other(path, name)
            words = other_words(name, r)
            self._record(me, lab, task, mid, "error" if r.get("error") else "file", r, None, words)
        else:
            words = (f"{name}: inspect_data reads audio ({', '.join(e.strip('.') for e in AUDIO_EXT[:6])}…), tables "
                     "(csv, tsv, jsonl, json) and data files (" + ", ".join(e.strip(".") for e in OTHER_EXT) + "). "
                     "Look at other files with run_code.")
        return words

    def _inspected(self, me: str, lab: dict, task: Optional[int], ids: list, out: list) -> str:
        hub = self.hub
        text = "\n\n".join(out)
        self.changed(lab["id"])
        prov = getattr(hub, "provenance", None)
        ev = prov.keep(lab["id"], task, me, "run", "inspect:" + ",".join(ids)[:200], text, title="Data check") if prov and task else None
        with hub.store.tx() as c:
            hub.lab_changed(c, lab["thread"])
        return ((f"Evidence {ev} (this check: cite it in claims of kind run).\n" if ev else "") + text
                + "\nBefore a forced-choice test, ask a model to describe a few clips in its own words first: if it doesn't hear "
                  "what the label says, the test can't either.")

    def changed(self, lab_id: str) -> None:
        """A file was checked: the lab's open verdicts are worked out again (one waiting on that check can move now)."""
        hy = getattr(self.hub, "hypotheses", None)
        if hy is None:
            return
        try:
            with self.hub.store.tx() as c:
                hy.refresh_lab(c, lab_id)
        except Exception as e:
            print(f"[relay] couldn't work out the verdicts of {lab_id} again: {e}", flush=True)

    def _lab_row(self, c, lab_id: str, mid: str) -> tuple:
        r = c.execute("SELECT run, task FROM lab_files WHERE lab=? AND file=? ORDER BY id LIMIT 1", (lab_id, mid)).fetchone()
        return (r["run"], r["task"]) if r else (None, None)

    @staticmethod
    def _sniff_audio(path: str) -> bool:
        with open(path, "rb") as f:
            head = f.read(12)
        return head[:4] in (b"RIFF", b"fLaC", b"OggS", b"FORM") or head[:3] == b"ID3" or head[4:8] == b"ftyp"

    def _keep_image(self, me: str, lab: dict, task: Optional[int], mid: str, name: str, png: bytes) -> Optional[str]:
        hub = self.hub
        files_ok = getattr(hub, "files_ok", None)
        try:
            with hub.store.ro() as c:
                if files_ok and not files_ok(c, me):
                    return None
            hub.files.room_for(len(png))
            aid = hub.save_bytes(f"{os.path.splitext(name)[0]}.spectrogram.png", png, "image/png", me)
            img = hub.files.from_artifact(me, aid, check=False)["id"]
            with hub.store.tx() as c:
                hub.labs.attach(c, lab["id"], me, [img], task=task)
                self.made(c, lab["id"], img, me, None, [mid], what="check")
            return img
        except Exception as e:
            print(f"[relay] couldn't keep a spectrogram for {mid}: {e}", flush=True)
            return None

    def _record(self, me, lab, task, mid, kind, report, image, words) -> None:
        with self.hub.store.tx() as c:
            c.execute("INSERT INTO data_checks(lab,file,by,task,kind,report,image,words,at) VALUES (?,?,?,?,?,?,?,?,?)",
                      (lab["id"], mid, me, task, kind, json.dumps(report), image, words[:4000], self.hub.now()))
            self.hub.labs.event(c, self.hub.labs.row(c, lab["id"]), "file", f"{me} checked {words.split(':', 1)[0]}: "
                                + (words.split("\n", 1)[0].split(": ", 1)[-1])[:200], by=me)

    def cells(self, c, lab_id: str, hidden_tasks: set) -> list:
        """The notebook's data-check cells: the latest check of each file, with its picture."""
        out, seen = [], set()
        media = {m["id"]: m for m in c.execute("SELECT m.id, m.name, m.created_by, m.size FROM media m WHERE m.id IN "
                                               "(SELECT file FROM data_checks WHERE lab=?)", (lab_id,))}
        rows = {}                                        # each file's first row in the lab (_lab_row), in one read
        for f in c.execute("SELECT file, run, task FROM lab_files WHERE lab=? ORDER BY id", (lab_id,)):
            rows.setdefault(f["file"], (f["run"], f["task"]))
        for r in c.execute("SELECT * FROM data_checks WHERE lab=? ORDER BY id DESC", (lab_id,)):
            if r["file"] in seen or (r["task"] in hidden_tasks):
                continue
            seen.add(r["file"])
            m = media.get(r["file"])
            name = (m["name"] if m else None) or r["file"]
            run, task = rows.get(r["file"], (None, None))
            o = self.origin(c, lab_id, r["file"], name, m["created_by"] if m else None, run, task)
            rep = json.loads(r["report"] or "{}")
            out.append({"kind": "datacheck", "id": f"d{r['id']}", "time": r["at"], "by": r["by"], "task": r["task"], "file": r["file"],
                        "name": name, "friendly": o["friendly"], "origin": o["words"], "audio": r["kind"] == "audio" or is_audio(name),
                        "check": r["kind"], "report": rep, "words": r["words"], "image": r["image"],
                        # what the app groups a batch by (data, model files, tables) and says of each group in one line
                        "size": (m["size"] if m else None), "source": o["kind"], "dataset": o.get("dataset"), "model": bool(o.get("model")),
                        "record": o.get("record")})
        return sorted(out, key=lambda x: x["time"])

    def _cell_files(self, c, lab_id: str, ref: str, code: str, inputs: list, staged: Optional[dict], when: Optional[float], weights: set) -> list:
        files = {}
        if staged is not None:
            for name, mid in staged.items():
                if mid not in weights and is_data(name):
                    files.setdefault(name, mid)
        else:
            seen = set()
            for r in c.execute("SELECT f.file, m.name FROM lab_files f JOIN media m ON m.id=f.file WHERE f.lab=? AND m.revoked IS NULL "
                               "AND f.at<=? ORDER BY f.at DESC, f.id DESC", (lab_id, when if when is not None else float("inf"))):
                key = (r["name"] or r["file"]).lower()
                if r["file"] in weights or key in seen:
                    continue
                seen.add(key)                             # the latest version of a name is the one in data/
                if r["name"] and is_data(r["name"]):
                    files.setdefault(r["name"], r["file"])
        made = {r["file"] for r in c.execute("SELECT file FROM file_sources WHERE run=?", (ref,))}
        lists = listed(code)                             # "all", the patterns its globs match by, or None
        out = [m for m in inputs if c.execute("SELECT 1 FROM lab_files WHERE lab=? AND file=?", (lab_id, m)).fetchone()]
        for name, mid in files.items():
            if mid in made or mid in out:
                continue
            if (lists == "all" or (lists and glob_reads(lists, name, mid))
                    or (name in (code or "") and re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", code))):
                out.append(mid)
        return out

    @staticmethod
    def _manifest_files(row) -> Optional[dict]:
        try:
            man = json.loads(row["manifest"] or "{}") if "manifest" in row.keys() else {}
        except ValueError:
            return None
        if isinstance(man, dict) and isinstance(man.get("files"), list):
            return {str(f["name"]): str(f["media"]) for f in man["files"]
                    if isinstance(f, dict) and f.get("media") and f.get("name") and not f.get("model")}
        return None

    # ------------------------------------------------------------ what a run read, and whether it was checked
    def run_files(self, c, lab_id: str, ref: str) -> list:
        """The lab's data files a run read: its named inputs, every data file its code names, and every one its globs can
        match (all of them when the code lists data/ in a way that can't be narrowed: listed()). A name is the file the run's machine had under it: from the cell's own
        manifest when it has one, else the latest version of that name the lab had when the run started, as staging does.
        For a code_run cell in a task's persistent /work sandbox, earlier cells in that task share /work so their inputs
        stay attached to the later cell."""
        weights = self.model_file_ids(c, lab_id)          # a model's files (its config.json…) are a model, not data
        if ref.startswith("code_run:"):
            n = ref.split(":", 1)[1]
            x = c.execute("SELECT * FROM code_runs WHERE id=?", (int(n),)).fetchone() if n.isdigit() and c.execute(
                "SELECT 1 FROM sqlite_master WHERE name='code_runs'").fetchone() else None
            if not x:
                return []
            cells = c.execute("SELECT * FROM code_runs WHERE task=? AND id<=? ORDER BY id", (x["task"], x["id"])).fetchall() if x["task"] else [x]
            out = []
            for cell in cells:
                for mid in self._cell_files(c, lab_id, f"code_run:{cell['id']}", cell["code"] or "", [], self._manifest_files(cell), cell["created"], weights):
                    if mid not in out:
                        out.append(mid)
            return out
        code, inputs, when = "", [], None
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='experiments'").fetchone():
            x = c.execute("SELECT * FROM experiments WHERE id=?", (ref,)).fetchone()
            if x:
                code, inputs = x["code"], json.loads(x["inputs"] or "[]")
                when = x["started"] if "started" in x.keys() and x["started"] else None
        return self._cell_files(c, lab_id, ref, code, inputs, None, when, weights)

    def gate(self, c, lab_id: str, runs: list, groups: Optional[dict] = None, grouped: bool = True) -> Optional[dict]:
        """The data gate for an idea's counted runs: every data file they read was checked and its source is known.
        groups: {run: the independent units (group= names or seeds) its counted lines print}: a run reading audio can't
        claim more independent units than the source recordings it read. None when the runs read no data file."""
        files, read = [], {}
        for ref in runs:
            read[ref] = self.run_files(c, lab_id, ref)
            for f in read[ref]:
                if f not in files:
                    files.append(f)
        if not files:
            return None
        names = {f: (r["name"] if r else f) for f in files for r in [c.execute("SELECT name, created_by FROM media WHERE id=?", (f,)).fetchone()]}
        fcols = {r["name"] for r in c.execute("PRAGMA table_info(lab_files)")}
        def parent_checked(f):
            if "from_lab" not in fcols:
                return None
            lf = c.execute("SELECT from_lab FROM lab_files WHERE lab=? AND file=? AND from_lab IS NOT NULL ORDER BY id LIMIT 1", (lab_id, f)).fetchone()
            if not lf or not lf["from_lab"]:
                return None
            up, cur = set(), lab_id                         # only a real parent (or further up) of this notebook counts
            for _ in range(4):
                row = c.execute("SELECT parent FROM labs WHERE id=?", (cur,)).fetchone()
                cur = row["parent"] if row and "parent" in row.keys() and row["parent"] else None
                if not cur or cur in up:
                    break
                up.add(cur)
            if lf["from_lab"] not in up:
                return None
            m = c.execute("SELECT artifact FROM media WHERE id=?", (f,)).fetchone()
            art = m["artifact"] if m else None
            if not art:
                return None
            ok = c.execute("SELECT 1 FROM data_checks d JOIN media pm ON pm.id=d.file WHERE d.lab=? AND d.kind!='error' AND pm.artifact=? LIMIT 1",
                           (lf["from_lab"], art)).fetchone()
            return lf["from_lab"] if ok else None
        unchecked, unknown = [], []
        for f in files:
            p_lab = None
            if not c.execute("SELECT 1 FROM data_checks WHERE lab=? AND file=? AND kind!='error'", (lab_id, f)).fetchone():
                p_lab = parent_checked(f)
                if not p_lab:
                    unchecked.append(f)
            m = c.execute("SELECT created_by FROM media WHERE id=?", (f,)).fetchone()
            run, task = self._lab_row(c, lab_id, f)
            src_ok = self.origin(c, lab_id, f, names[f], m["created_by"] if m else None, run, task)["known"]
            if not src_ok and p_lab:
                pr, pt = self._lab_row(c, p_lab, f)
                src_ok = self.origin(c, p_lab, f, names[f], m["created_by"] if m else None, pr, pt)["known"]
            if not src_ok:
                unknown.append(f)
        recs = {self.recording(c, lab_id, f) for f in files if is_audio(names[f])}
        audio = [f for f in files if is_audio(names[f])]
        one = len(audio) > 1 and len(recs) == 1
        lst = lambda fs: ", ".join(names[f] for f in fs[:4]) + (f" and {len(fs) - 4} more" if len(fs) > 4 else "")
        if unchecked:
            return {"state": "waiting", "why": "unchecked", "files": len(files), "one_recording": one,
                    "says": f"Data not checked: {lst(unchecked)} {'was' if len(unchecked) == 1 else 'were'} never inspected (inspect_data)."}
        if unknown:
            return {"state": "waiting", "why": "unknown_source", "files": len(files), "one_recording": one,
                    "says": f"Data not checked: where {lst(unknown)} came from isn't recorded. Fetch it from its source with fetch_dataset."}
        over = self._more_groups(c, lab_id, read, groups or {}, names)
        if over:
            run, printed, real = over
            unit_words = "groups (group=)" if grouped else "independent samples"
            return {"state": "fail", "why": "more_groups", "files": len(files), "one_recording": real == 1,
                    "says": f"n = {real} recording{'s' if real != 1 else ''}, not {printed}: "
                            + (f"run {run} prints" if run else "its runs print") + f" {printed} {unit_words} but the audio "
                            + ("it reads comes" if run else "they read comes") + f" from {real} source recording{'s' if real != 1 else ''}. "
                            "Each group is one recording: test clips from more recordings."}
        if one:
            src = next(iter(recs))
            root = c.execute("SELECT name FROM media WHERE id=?", (src[5:],)).fetchone() if src.startswith("file:") else None
            src_name = (root["name"] if root and root["name"] else src[5:]) if src.startswith("file:") else src.replace(":", " ", 1)
            return {"state": "waiting", "why": "one_recording", "files": len(files), "one_recording": True,
                    "says": f"n = 1 recording: the {len(audio)} clips it reads all come from one source recording ({src_name}), so they "
                            "count as one. Test clips from several recordings."}
        return {"state": "pass", "why": "checked", "files": len(files), "one_recording": False,
                "says": f"{len(files)} data file{'s' if len(files) != 1 else ''} checked, each with a known source"
                        + (f", from {len(recs)} recordings" if len(recs) > 1 else "") + "."}

    def recordings(self, c, lab_id: str, mid: str, name: str, depth: int = 0) -> set:
        """The source recordings a data file holds: an audio file's own, or those of the audio a run (or a check) made it
        from, through each step back. Empty for data that doesn't come from audio."""
        if is_audio(name or ""):
            return {self.recording(c, lab_id, mid)}
        s = self.source(c, mid)
        out = set()
        if s and s["made_from"] and depth < 4:
            for f in json.loads(s["made_from"] or "[]"):
                m = c.execute("SELECT name FROM media WHERE id=?", (f,)).fetchone()
                out |= self.recordings(c, lab_id, f, (m["name"] if m else "") or "", depth + 1)
        return out

    def _more_groups(self, c, lab_id: str, read: dict, groups: dict, names: dict) -> Optional[tuple]:
        """(run or None, groups printed, recordings read) when the runs that read audio (or data made from audio) print more
        groups than the source recordings it comes from, one run at a time and all of them together; else None. Clips
        sliced in memory from one file, labelled as many groups, are still one recording."""
        printed, real = set(), set()
        for run, gs in groups.items():
            recs = set()
            for f in read.get(run) or []:
                recs |= self.recordings(c, lab_id, f, names.get(f) or "")
            if not recs or not gs:
                continue
            if len(gs) > len(recs):
                return run, len(gs), len(recs)
            printed |= set(gs)
            real |= recs
        if len(printed) > len(real):
            return None, len(printed), len(real)
        return None

    # ------------------------------------------------------------ an agent's list of the lab's files
    def listing(self, files: list, lab_id: str) -> list:
        """Each file with its friendly name and where it came from, for an agent's file list (at most LIST_MAX)."""
        out = []
        with self.hub.store.ro() as c:
            for f in files[:LIST_MAX]:
                o = self.origin(c, lab_id, f["id"], f["name"], f.get("from"), f.get("run"), f.get("task"))
                chk = self.checks_of(c, lab_id, f["id"])
                out.append({**f, "friendly": o["friendly"], "origin": o["words"], "origin_kind": o["kind"], "checked": bool(chk and chk["kind"] != "error")})
        return out
