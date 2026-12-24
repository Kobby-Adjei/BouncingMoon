"""A run on a person's own server with no Docker ("Run without Docker" in sshbox.py): for a login user Docker isn't
open to, who can still run code on the server by hand.

It is the connected runner's --no-container (cli.py runner_command) on the server: the run's own folder (BM_HOME, under
~/.bm/runs/<tag>), its own venv made with --system-site-packages so the server's own torch and CUDA are used, the
run's packages pip-installed there (no sudo), then its code. lambdaboot.py does the rest as for a sealed run: the bundle
from the hub, the log about once a second, out/ back with no link followed. cli.py isn't on the server, so the steps
are written again here, in the standard library only.

What it can't do outside Docker, said in every run's log: the code runs as the login user, so it can read their files
and reach the internet. The GPU is the server's, as it is (CUDA_VISIBLE_DEVICES left alone).

- The time limit: the code is in its own session (its pid in code.pid, beside the boot's pid); past the limit its whole
  process group gets SIGTERM, then SIGKILL after KILL_GRACE, and the exit is 124 (as `timeout` gives). The hub's end
  (sshbox.END_FN) kills both groups the same way.
- Memory: no ulimit (ulimit -v breaks CUDA, which maps far more than it uses). Instead the code's process group is read
  from /proc every few seconds, and stopped past BM_MEMORY_MB, which the hub sets to 90% of the server's memory.
"""
import os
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
LOOK_EVERY = 2.0


def outside() -> str:
    try:
        who = boot.getpass.getuser()
    except Exception:
        who = "the login user"
    return f"[bm] This run goes straight on your server, outside Docker: it can read {who}'s files and reach the internet."


def venv_of(home: str, ship) -> str:
    """The run's own Python: a venv that sees the server's packages (its torch, its CUDA). Without ensurepip (Ubuntu's
    python3-venv not installed) it is made without pip, and the server's pip installs into it."""
    v = os.path.join(home, "venv")
    for extra in ([], ["--without-pip"]):
        p = subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", *extra, v], capture_output=True, text=True,
                           errors="replace", timeout=300)
        if p.returncode == 0:
            return os.path.join(v, "bin", "python")
    ship.say("[bm] python3 couldn't make a venv on this server: ask its admin to install python3-venv. Nothing ran.")
    raise SystemExit(1)


def install(py: str, packages: list, ship) -> bool:
    if not packages:
        return True
    t0 = time.time()
    p = subprocess.run([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-input", *packages],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=1800)
    ship.say(f"[bm] installed {len(packages)} packages in {time.time() - t0:.0f}s" if p.returncode == 0
             else "[bm] some packages didn't install:\n" + p.stdout[-1500:])
    return p.returncode == 0


def group_kb(pgid: int) -> int:
    """Resident memory of every process in the group, from /proc (0 where there is no /proc)."""
    total = 0
    try:
        names = os.listdir("/proc")
    except OSError:
        return 0
    for n in names:
        if not n.isdigit():
            continue
        try:
            stat = open(f"/proc/{n}/stat").read()
            fields = stat[stat.rindex(")") + 2:].split()
            if int(fields[2]) == pgid:                      # pgrp
                total += int(open(f"/proc/{n}/statm").read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
        except (OSError, ValueError, IndexError):
            continue
    return total


def end_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        return
    t0 = time.time()
    while time.time() - t0 < KILL_GRACE:
        try:
            os.killpg(pgid, 0)
        except OSError:
            return
        time.sleep(0.2)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass


def run(x: dict, work: str, py: str, ship) -> int:
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "MPLBACKEND": "Agg", "VIRTUAL_ENV": os.path.dirname(os.path.dirname(py)),
           "PATH": os.path.dirname(py) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
           **{k: str(v) for k, v in x["code_env"].items()}}
    for k in ("BM_RUN", "BM_HUB"):                          # the run's token stays with the boot, never the code
        env.pop(k, None)
    p = subprocess.Popen([py, "-u", "cell.py"], cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", start_new_session=True)
    with open(os.path.join(x["home"], "code.pid"), "w") as f:
        f.write(str(p.pid))
    why = []
    deadline = time.time() + x["seconds"]
    cap = (x.get("memory_mb") or 0) * 1024

    def watch():
        while p.poll() is None:
            if time.time() > deadline:
                why.append(124)
                end_group(p.pid)
                return
            if cap and group_kb(p.pid) > cap:
                ship.say(f"[bm] The run used more than {x['memory_mb'] // 1024} GB of memory (90% of the server's), so it was stopped.")
                why.append(137)
                end_group(p.pid)
                return
            time.sleep(LOOK_EVERY)
    threading.Thread(target=watch, daemon=True).start()
    for line in p.stdout:
        ship.say(line)
    code = p.wait()
    end_group(p.pid)                                        # anything it left running in its group
    return why[0] if why else code


def main(environ=None) -> int:
    x = boot.env_of(environ if environ is not None else os.environ)
    hub = boot.Hub(x["hub"], x["run"])
    work = os.path.join(x["home"], "work")
    boot.shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    ship = boot.Ship(hub)
    code = 1
    try:
        ship.say("[bm] the server is up")
        ship.say(outside())
        py = venv_of(x["home"], ship)
        boot.fetch(x, hub, work, ship)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        install(py, x["packages"], ship)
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
