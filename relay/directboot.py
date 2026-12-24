"""A run on a person's own server with no Docker ("Run without Docker" in sshbox.py): for a login user Docker isn't
open to, who can still run code on the server by hand.

It is the connected runner's --no-container (cli.py runner_command) on the server: the run's own folder (BM_HOME, under
~/.bm/runs/<tag>), a venv made with --system-site-packages so the server's own torch and CUDA are used, the run's
packages pip-installed there (no sudo), then its code. lambdaboot.py does the rest as for a sealed run: the bundle from
the hub, the log about once a second, out/ back with no link followed. cli.py isn't on the server, so the steps are
written again here, in the standard library only.

What it can't do outside Docker, said before each run's OK and in its log: the code runs as the login user, so it can
read their files, reach the internet, and change later runs on this server (the run is marked "ran outside Docker" for
that). The GPU is the server's, as it is (CUDA_VISIBLE_DEVICES left alone).

- The venv: one a server per set of packages (~/.bm/venvs/<hash>), made once under a lock; packages already there
  (the server's own) aren't installed again.
- The run token: read from a file in the run's folder that is deleted at once, so it is in no process's environment.
  Code of the same login user could still read this process's memory where the kernel lets a process trace its parent.
- Ending it: this process becomes a subreaper (orphans come back to it), the code runs with BM_TAG set, and at the time
  limit, a Stop or the memory cap every process of the run is ended: the code's descendants (walked by parent pid),
  every process of this user's with the run's BM_TAG, and their groups; SIGTERM, then SIGKILL after KILL_GRACE. The
  exit is then 124 (as `timeout` gives). The hub's end (sshbox.END_FN) finds them the same way; the pid files are only
  a hint, as the code can write them. The hub's Stop sends SIGTERM to this process alone first: it ends the run as
  above (its orphans included, which only it can find) and exits, and the hub then kills whatever is left. Code that both clears its environment and leaves its process tree (a cron job,
  say) isn't found: no more than a person's own login could be held.
- Memory: where `systemd-run --user --scope` works, the code runs in its own scope with MemoryMax at BM_MEMORY_MB
  (90% of the server's), and the scope is what ends. Always, too, its processes' proportional memory (PSS, from
  smaps_rollup) is read every second, and the run is stopped past the cap. No ulimit: ulimit -v breaks CUDA.
"""
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

try:
    import lambdaboot as boot                  # on the server: beside this file
except ImportError:                            # in the hub's tests
    from relay import lambdaboot as boot

KILL_GRACE = 5
LOOK_EVERY = 1.0
VENVS = os.path.join("~", ".bm", "venvs")


def outside() -> str:
    try:
        who = boot.getpass.getuser()
    except Exception:
        who = "the login user"
    return (f"[bm] This run goes straight on your server, outside Docker: it can read {who}'s files, reach the internet, and "
            "change later runs on this server.")


# ---------------------------------------------------------------- the venv
def name_of(spec: str) -> str:
    return re.split(r"[\[<>=!~ ;@]", spec.strip(), maxsplit=1)[0].lower().replace("_", "-")


def make_venv(v: str, ship) -> str:
    for extra in ([], ["--without-pip"]):      # without ensurepip (python3-venv not installed): the server's pip
        p = subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", *extra, v], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           errors="replace", timeout=300)
        if p.returncode == 0:
            return os.path.join(v, "bin", "python")
    ship.say("[bm] python3 couldn't make a venv on this server: ask its admin to install python3-venv. Nothing ran.")
    raise SystemExit(1)


def missing(py: str, packages: list) -> list:
    """The packages not there yet: a plain name already installed (the server's torch, say) is skipped; one with a
    version goes to pip, which skips it when it's met."""
    names = {p: name_of(p) for p in packages}
    probe = ("import importlib.metadata as m, json, sys\nout = []\nfor n in json.loads(sys.argv[1]):\n    try:\n"
             "        m.distribution(n)\n    except Exception:\n        out.append(n)\nprint(json.dumps(out))\n")
    try:
        got = subprocess.run([py, "-c", probe, json.dumps(sorted(set(names.values())))], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        absent = set(json.loads(got.stdout.strip().splitlines()[-1]))
    except Exception:
        return list(packages)
    return [p for p in packages if names[p] in absent or p.strip().lower().replace("_", "-") != names[p]]


def venv_for(packages: list, ship) -> str:
    """The server's venv for this set of packages, made (and filled) once, under a lock, and shared by later runs."""
    key = hashlib.sha256((json.dumps(sorted(packages)) + sys.version).encode()).hexdigest()[:16]
    root = os.path.expanduser(VENVS)
    os.makedirs(root, mode=0o700, exist_ok=True)
    v = os.path.join(root, key)
    with open(os.path.join(root, key + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        py = os.path.join(v, "bin", "python")
        if os.path.exists(os.path.join(v, ".ready")) and os.path.exists(py):
            ship.say("[bm] its packages are ready on this server")
            return py
        shutil.rmtree(v, ignore_errors=True)
        py = make_venv(v, ship)
        todo = missing(py, packages)
        ok = True
        if todo:
            ship.say(f"[bm] installing {', '.join(todo)[:300]} on this server (once for this set of packages)")
            t0 = time.time()
            p = subprocess.run([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-input", *todo], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=1800)
            ok = p.returncode == 0
            ship.say(f"[bm] installed {len(todo)} packages in {time.time() - t0:.0f}s" if ok
                     else "[bm] some packages didn't install:\n" + p.stdout[-1500:])
        if ok:                                  # a set that didn't install is tried again by the next run
            open(os.path.join(v, ".ready"), "w").close()
        return py


# ---------------------------------------------------------------- every process of the run
def subreaper() -> str:
    """Orphans of the code come back to this process instead of init (Linux), so the tree can't be left."""
    try:
        import ctypes
        if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0:     # PR_SET_CHILD_SUBREAPER
            return "orphans come back to the boot"
    except Exception:
        pass
    return "no subreaper here"


def parents() -> dict:
    out = {}
    if os.path.isdir("/proc/self"):
        for n in os.listdir("/proc"):
            if n.isdigit():
                try:
                    st = open(f"/proc/{n}/stat").read()
                    out[int(n)] = int(st[st.rindex(")") + 2:].split()[1])
                except (OSError, ValueError, IndexError):
                    pass
        return out
    try:
        for line in subprocess.run(["ps", "-A", "-o", "pid=,ppid="], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30).stdout.splitlines():
            a = line.split()
            if len(a) == 2 and a[0].isdigit() and a[1].isdigit():
                out[int(a[0])] = int(a[1])
    except Exception:
        pass
    return out


def tagged(tag: str) -> set:
    """This user's processes with BM_TAG=<tag> in their environment."""
    if not tag:
        return set()
    want, out = f"BM_TAG={tag}", set()
    if os.path.isdir("/proc/self"):
        for n in os.listdir("/proc"):
            if n.isdigit():
                try:
                    if want.encode() in open(f"/proc/{n}/environ", "rb").read().split(b"\0"):
                        out.add(int(n))
                except OSError:
                    pass
        return out
    try:                                        # macOS (the tests): ps shows the environment after the arguments
        for line in subprocess.run(["ps", "-E", "-ww", "-A", "-o", "pid=,command="], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   errors="replace", timeout=30).stdout.splitlines():
            a = line.split()
            if a and a[0].isdigit() and want in a[1:]:
                out.add(int(a[0]))
    except Exception:
        pass
    return out


def run_pids(root: int, tag: str) -> set:
    """The code and everything under it, and what came back to this subreaper, and every process with the run's tag."""
    kids, tree = parents(), {root, os.getpid()}
    grew = True
    while grew:
        grew = False
        for p, pp in kids.items():
            if pp in tree and p not in tree:
                tree.add(p)
                grew = True
    return {p for p in tree | tagged(tag) if p > 1} - {os.getpid(), os.getppid()}


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def end_all(root: int, tag: str, unit=None) -> None:
    """Every process of the run: SIGTERM, then SIGKILL after KILL_GRACE (its scope too, where there is one)."""
    if unit:
        quick(["systemctl", "--user", "kill", "--signal=TERM", unit + ".scope"], 10)
    pids = run_pids(root, tag)
    for p in pids:
        for kill in (lambda: os.killpg(p, signal.SIGTERM), lambda: os.kill(p, signal.SIGTERM)):
            try:
                kill()
            except OSError:
                pass
    t0 = time.time()
    while time.time() - t0 < KILL_GRACE and any(alive(p) for p in pids):
        time.sleep(0.2)
    if unit:
        quick(["systemctl", "--user", "kill", "--signal=KILL", unit + ".scope"], 10)
    for p in pids | run_pids(root, tag):
        for kill in (lambda: os.killpg(p, signal.SIGKILL), lambda: os.kill(p, signal.SIGKILL)):
            try:
                kill()
            except OSError:
                pass


def pss_kb(pids: set) -> int:
    """The run's memory, each shared page counted once among those sharing it (PSS); RSS where there's no smaps_rollup."""
    total = 0
    for p in pids:
        try:
            for line in open(f"/proc/{p}/smaps_rollup"):
                if line.startswith("Pss:"):
                    total += int(line.split()[1])
                    break
        except OSError:
            try:
                total += int(open(f"/proc/{p}/statm").read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
            except (OSError, ValueError, IndexError):
                pass
    return total


def quick(argv: list, seconds: float):
    """A short call that can't hold the boot: no stdin, a time limit; None when it didn't answer."""
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=seconds)
    except Exception:
        return None


def scope_of(tag: str, memory_mb) -> tuple:
    """(the argv prefix, the unit, what was found) for a systemd user scope with MemoryMax, where one can be made here
    (the user's systemd answers, and a test scope with the same settings starts in seconds); else ([], None, why)."""
    if not tag or not shutil.which("systemd-run") or not shutil.which("systemctl"):
        return [], None, "no systemd"
    if not os.environ.get("XDG_RUNTIME_DIR") and os.path.isdir(f"/run/user/{os.getuid()}"):
        os.environ["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    up = quick(["systemctl", "--user", "is-system-running"], 3)
    if up is None or up.stdout.strip() not in ("running", "degraded"):
        return [], None, "no user systemd"
    props = ["-p", f"MemoryMax={memory_mb}M"] if memory_mb else []
    t = quick(["systemd-run", "--user", "--scope", "--quiet", f"--unit=bm-probe-{tag}", *props, "--", "true"], 5)
    if t is None or t.returncode:
        return [], None, "systemd made no scope"
    unit = f"bm-run-{tag}"
    return ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}", *props, "--"], unit, "a systemd scope with MemoryMax"


def started(p, began: str, seconds: float = 10) -> bool:
    """A scope's systemd-run becomes the code, which first leaves a mark (began): False if systemd-run ended, or is still
    waiting after seconds, with no mark, so the code never ran and can start without the scope (never twice)."""
    t0 = time.time()
    while time.time() - t0 < seconds:
        if os.path.exists(began):
            return True
        if p.poll() is not None:
            return os.path.exists(began)
        time.sleep(0.1)
    return os.path.exists(began)


NOW = {}                                            # the code's pid, tag and scope while it runs: for a Stop


def stopped(signum=None, frame=None) -> None:
    """The hub's Stop (SIGTERM to this process alone): the whole run first, orphans that came back here included, then
    out. Before the code starts, what this process started (pip, say) is walked from here."""
    try:
        end_all(NOW.get("root") or os.getpid(), NOW.get("tag") or os.environ.get("BM_TAG") or "", NOW.get("unit"))
    finally:
        os._exit(143)


def run(x: dict, work: str, py: str, ship) -> int:
    pre, unit, how = scope_of(x.get("tag") or "", x.get("memory_mb"))      # first: it may set XDG_RUNTIME_DIR
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "MPLBACKEND": "Agg", "VIRTUAL_ENV": os.path.dirname(os.path.dirname(py)),
           "PATH": os.path.dirname(py) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
           **{k: str(v) for k, v in x["code_env"].items()}, "BM_TAG": x.get("tag") or ""}
    for k in ("BM_RUN", "BM_HUB"):
        env.pop(k, None)
    began = os.path.join(x["home"], ".began")
    mark = ["/bin/sh", "-c", ': > "$0"; shift; exec "$@"', began, "--"]        # in the scope: the code is about to run
    start = lambda pre: subprocess.Popen((pre + mark if pre else []) + [py, "-u", "cell.py"], cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
    p = start(pre)
    if pre and not started(p, began):
        end_all(p.pid, "", None)
        p.wait()
        if os.path.exists(began):               # it began just as it was ended: never run the code twice
            ship.say("[bm] systemd started the run's scope too late, so it was ended there. Run it again.")
            return 1
        said = (p.stdout.read() or "").strip().splitlines()
        pre, unit, how = [], None, "systemd's scope didn't start" + (f": {said[-1][:200]}" if said else "")
        p = start(pre)
    ship.say(f"[bm] ending it: {NOW.get('reaper', 'no subreaper here')}, its processes from "
             f"{'/proc' if os.path.isdir('/proc/self') else 'ps'}, memory by "
             f"{'PSS' if os.path.exists(f'/proc/{p.pid}/smaps_rollup') else 'RSS where it can be read'}, {how if pre else 'no scope (' + how + ')'}")
    NOW.update(root=p.pid, tag=x.get("tag") or "", unit=unit)
    with open(os.path.join(x["home"], "code.pid"), "w") as f:   # a hint for the hub's end: the code can write it too
        f.write(str(p.pid))
    why = []
    deadline = time.time() + x["seconds"]
    cap = (x.get("memory_mb") or 0) * 1024

    def watch():
        while p.poll() is None:
            if time.time() > deadline:
                why.append(124)
                end_all(p.pid, x.get("tag") or "", unit)
                return
            if cap and pss_kb(run_pids(p.pid, x.get("tag") or "")) > cap:
                ship.say(f"[bm] The run used more than {x['memory_mb'] // 1024} GB of memory (90% of the server's), so it was stopped.")
                why.append(137)
                end_all(p.pid, x.get("tag") or "", unit)
                return
            time.sleep(LOOK_EVERY)
    threading.Thread(target=watch, daemon=True).start()
    for line in p.stdout:
        ship.say(line)
    code = p.wait()
    end_all(p.pid, x.get("tag") or "", unit)              # anything it left running
    if unit and code in (-9, 137) and not why:
        ship.say("[bm] The run was ended by the server, most likely for using more memory than its cap.")
    return why[0] if why else code


def token_of(environ) -> dict:
    """The settings, with the run token from its file (deleted now), never from an environment."""
    e = dict(environ)
    if not e.get("BM_RUN"):
        f = os.path.join(e.get("BM_HOME") or ".", ".run")
        try:
            e["BM_RUN"] = open(f).read().strip()
        finally:
            try:
                os.remove(f)
            except OSError:
                pass
    return e


def main(environ=None) -> int:
    NOW["reaper"] = subreaper()
    signal.signal(signal.SIGTERM, stopped)
    x = boot.env_of(token_of(environ if environ is not None else os.environ))
    os.environ.pop("BM_RUN", None)
    hub = boot.Hub(x["hub"], x["run"])
    work = os.path.join(x["home"], "work")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    ship = boot.Ship(hub)
    code = 1
    try:
        ship.say("[bm] the server is up")
        ship.say(outside())
        py = venv_for(x["packages"], ship)
        boot.fetch(x, hub, work, ship)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        ship.say(boot.START_MARK)
        code = run(x, work, py, ship)
    except SystemExit as e:
        code = int(e.code or 1)
    except Exception as e:
        ship.say(f"[bm] the server couldn't run it: {type(e).__name__}: {str(e)[:300]}")
        code = 1
    finally:
        ship.close()
        boot.send_out(hub, work, code, ship)
    return code


if __name__ == "__main__":
    sys.exit(main())
