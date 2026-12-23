"""What a Lambda Labs machine runs when it boots (lambdacloud.py sends this file, as it is, in the launch's user_data).

Standard library only: it runs under the machine's own python3, before anything is installed. In order:

1. Docker, and NVIDIA's container toolkit for a GPU run. Lambda's default image (Lambda Stack) has both; any other image
   gets them here.
2. The run's bundle (its code, the lab's files) from the hub, with the run's one-run token. The hub may still be copying
   files in when the machine is up: a 409 means wait.
3. Packages: installed online into their own folder, in a container with nothing else mounted (as a connected runner
   does), so the code itself can run with no network at all.
4. The code, in a container: only its folder mounted, no network unless the run was approved with it, the GPUs when it
   is a GPU run, and the run's time limit. Every line it prints goes to the hub about once a second.
5. out/ back to the hub with the exit code. The hub then ends the machine: it never ends itself (an OS shutdown on Lambda
   keeps billing), and this script never sees the person's Lambda key.

On a person's own server (sshbox.py: the hub starts this over SSH, as the person's login user) BM_NO_INSTALL is set:
nothing is installed (that takes root), and a missing Docker or GPU toolkit is said plainly instead. BM_TAG names the
run's containers, so the hub can end this run alone on a server that has others.

A test runs this same file against a hub on its own machine, with BM_DOCKER pointing at a stand-in for docker.
"""
import getpass
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request

START_MARK = "[bm] running"
SITE_HOOK = "import site\nsite.addsitedir('/pkgs')\n"
FILES_MAX, FILE_MAX = 12, 20 * 2**20
POST_MAX = 64 * 1024                    # log text in one post
NVIDIA_SETUP = (
    "set -e; export DEBIAN_FRONTEND=noninteractive; "
    "curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg; "
    "curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list "
    "| sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' "
    "> /etc/apt/sources.list.d/nvidia-container-toolkit.list; "
    "apt-get update -q; apt-get install -y -q nvidia-container-toolkit; nvidia-ctk runtime configure --runtime=docker; systemctl restart docker")


def env_of(e) -> dict:
    return {"hub": e["BM_HUB"].rstrip("/"), "run": e["BM_RUN"], "seconds": int(e["BM_SECONDS"]),
            "gpu": e.get("BM_GPU") == "1", "network": e.get("BM_NETWORK") == "1", "image": e["BM_IMAGE"],
            "packages": [p for p in e.get("BM_PACKAGES", "").split("\n") if p.strip()],
            "code_env": json.loads(e.get("BM_ENV") or "{}"),
            "home": e.get("BM_HOME") or "/opt/bm", "docker": e.get("BM_DOCKER") or "docker",
            "no_install": e.get("BM_NO_INSTALL") == "1", "tag": e.get("BM_TAG") or "",
            "memory_mb": int(e["BM_MEMORY_MB"]) if (e.get("BM_MEMORY_MB") or "").isdigit() else None}


def hardened(x: dict) -> list:
    """A person's own server (BM_TAG): the login user, not root, with no capabilities, under a memory cap. What they
    write is then the user's to remove, and code can't act as root on someone's computer."""
    if not x.get("tag"):
        return []
    argv = ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp", "-e", "USER=bm", "-e", "LOGNAME=bm", "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
    return argv + (["--memory", f"{x['memory_mb']}m"] if x.get("memory_mb") else [])


def name_of(x: dict, what: str) -> str:
    """A container's name: bm-run, or bm-run-<tag> on a person's own server (the hub ends it by that name)."""
    return f"bm-{what}-{x['tag']}" if x.get("tag") else f"bm-{what}"


def install_argv(x: dict, pkgs: str) -> list:
    """Packages, online, into pkgs and nothing else: the run's code and data aren't mounted, so nothing it brings can
    stand in for pip (python -I ignores the folder it starts in)."""
    script = ("python -I -m pip install --quiet --disable-pip-version-check --no-input --root-user-action=ignore --target /pkgs "
              + " ".join(shlex.quote(p) for p in x["packages"]) + f" && printf %s {shlex.quote(SITE_HOOK)} > /pkgs/sitecustomize.py")
    return [x["docker"], "run", "--rm", "--name", name_of(x, "pkgs"), "--init", "-v", f"{pkgs}:/pkgs", "-w", "/tmp", "--pids-limit", "512",
            *hardened(x), x["image"], "sh", "-c", script]


def run_argv(x: dict, work: str, pkgs: str) -> list:
    """The code: its folder the only thing mounted, the packages read-only, no network unless approved with it."""
    argv = [x["docker"], "run", "--rm", "--name", name_of(x, "run"), "--init", "-v", f"{work}:/work", "-w", "/work",
            "-e", "PYTHONUNBUFFERED=1", "-e", "MPLBACKEND=Agg", "--pids-limit", "512", "--shm-size", "8g", *hardened(x)]
    if not x["network"]:
        argv += ["--network", "none"]
    if x["packages"]:
        argv += ["-v", f"{pkgs}:/pkgs:ro", "-e", "PYTHONPATH=/pkgs"]
    for k, v in sorted(x["code_env"].items()):
        argv += ["-e", f"{k}={v}"]
    if x["gpu"]:
        argv += ["--gpus", "all"]
    return argv + [x["image"], "timeout", str(x["seconds"]), "python", "-u", "/work/cell.py"]


class Hub:
    """The hub's three addresses for this run, with its token in a header (never in a path)."""
    def __init__(self, base: str, run: str):
        self.base, self.run = base, run

    def ask(self, path: str, data=None, headers=None, timeout=60):
        req = urllib.request.Request(f"{self.base}/cloud/lambda/{path}", data=data, method="POST" if data is not None else "GET",
                                     headers={"X-BM-Run": self.run, "User-Agent": "bouncingmoon-lambda", **(headers or {})})
        return urllib.request.urlopen(req, timeout=timeout)


class Ship:
    """What the machine prints, to the hub about once a second, in order. Lines that can't go yet wait for the next try."""
    def __init__(self, hub: Hub):
        self.hub, self.buf, self.lock, self.done = hub, [], threading.Lock(), threading.Event()
        self.t = threading.Thread(target=self.loop, daemon=True)
        self.t.start()

    def say(self, text: str) -> None:
        print(text, end="" if text.endswith("\n") else "\n", flush=True)
        with self.lock:
            self.buf.append(text if text.endswith("\n") else text + "\n")

    def flush(self) -> None:
        with self.lock:
            text, self.buf = "".join(self.buf), []
        while text:
            part, text = text[:POST_MAX], text[POST_MAX:]
            try:
                self.hub.ask("log", data=part.encode("utf-8", "replace"), headers={"Content-Type": "text/plain"}, timeout=30).read()
            except Exception:
                with self.lock:
                    self.buf.insert(0, part + text)
                return

    def loop(self) -> None:
        while not self.done.wait(1.0):
            self.flush()

    def close(self) -> None:
        self.done.set()
        self.t.join(5)
        t0 = time.time()
        while time.time() - t0 < 180:             # the last lines, through a hub restart too
            self.flush()
            with self.lock:
                if not self.buf:
                    return
            time.sleep(2 if time.time() - t0 < 10 else 10)


def sh(argv, ship: Ship, timeout=None) -> int:
    """A setup step: its output goes to the machine's own log only (the hub hears what failed)."""
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        ship.say(f"[bm] {os.path.basename(str(argv[0]))} didn't finish: {type(e).__name__}")
        return 1
    if p.returncode:
        ship.say(f"[bm] setup step failed:\n{p.stdout[-1500:]}")
    return p.returncode


def docker_usable(x: dict, ship: Ship) -> bool:
    """A person's own server: Docker (and the GPU toolkit for a GPU run) must already work for this user. Nothing is
    installed; what's missing is said in words its admin can act on."""
    try:
        user = getpass.getuser()
    except Exception:
        user = "this user"
    if not shutil.which(x["docker"]):
        ship.say("[bm] Docker isn't installed on this server: ask its admin to install it. Nothing ran.")
        return False
    try:
        info = subprocess.run([x["docker"], "info"], capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        info = None
    if not info or info.returncode:
        ship.say(f"[bm] Docker isn't usable by {user} on this server: ask its admin to add you to the docker group. Nothing ran.")
        return False
    if x["gpu"] and "nvidia" not in info.stdout.lower():
        ship.say("[bm] Docker on this server can't reach the GPU: ask its admin to install NVIDIA's container toolkit. Nothing ran.")
        return False
    return True


def docker_ready(x: dict, ship: Ship) -> bool:
    if x.get("no_install"):
        return docker_usable(x, ship)
    if not shutil.which(x["docker"]):
        ship.say("[bm] installing Docker")
        if sh(["sh", "-c", "curl -fsSL https://get.docker.com | sh"], ship, 900):
            return False
    if x["gpu"]:
        info = subprocess.run([x["docker"], "info"], capture_output=True, text=True, errors="replace").stdout
        if "nvidia" not in info.lower():
            ship.say("[bm] installing NVIDIA's container toolkit")
            if sh(["sh", "-c", NVIDIA_SETUP], ship, 900):
                return False
    return True


def fetch(x: dict, hub: Hub, work: str, ship: Ship) -> None:
    """The bundle, once the hub has it all: 409 means it's still copying the lab's files in."""
    path, t0 = os.path.join(work, ".bundle.tar"), time.time()
    while True:
        try:
            with hub.ask("bundle", timeout=900) as r, open(path, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            break
        except urllib.error.HTTPError as e:      # 409: still copying; 404/5xx: the hub may be restarting (a deploy)
            if e.code not in (404, 409, 502, 503, 504) or time.time() - t0 > (1800 if e.code == 409 else 600):
                raise
            time.sleep(3 if e.code == 409 else 10)
        except (urllib.error.URLError, OSError):
            if time.time() - t0 > 600:
                raise
            time.sleep(10)
    with tarfile.open(path) as t:
        try:
            t.extractall(work, filter="data")
        except TypeError:
            t.extractall(work)
    os.remove(path)


def out_files(work: str, ship=None) -> list:
    """out/'s plain files at its top, as (name, bytes, mtime). The code was root in its container: no link is followed
    (out/ itself could point at ~/.ssh), and nothing but a regular file, opened with O_NOFOLLOW, is read."""
    out = os.path.join(work, "out")
    try:
        st = os.lstat(out)
    except OSError:
        return []
    if not stat.S_ISDIR(st.st_mode) or os.path.realpath(out) != os.path.join(os.path.realpath(work), "out"):
        if ship:
            ship.say("[bm] out/ wasn't a plain folder in the run's folder, so no files came back.")
        return []
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        dfd = os.open(out, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow)
    except OSError:
        return []
    files = []
    try:
        d = os.fstat(dfd)
        if (d.st_dev, d.st_ino) != (st.st_dev, st.st_ino):       # swapped since the lstat
            return []
        for n in sorted(os.listdir(dfd)):
            if len(files) >= FILES_MAX:
                break
            try:
                s = os.stat(n, dir_fd=dfd, follow_symlinks=False)
                if not stat.S_ISREG(s.st_mode) or s.st_size > FILE_MAX:
                    continue
                fd = os.open(n, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0), dir_fd=dfd)
            except OSError:
                continue
            with os.fdopen(fd, "rb") as f:
                s = os.fstat(f.fileno())
                if not stat.S_ISREG(s.st_mode) or s.st_size > FILE_MAX:
                    continue
                data = f.read(FILE_MAX + 1)
            if len(data) <= FILE_MAX:
                files.append((n, data, int(s.st_mtime)))
    finally:
        os.close(dfd)
    return files


def pack_out(work: str, ship=None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for n, data, mtime in out_files(work, ship):
            info = tarfile.TarInfo(n)
            info.size, info.mtime, info.mode = len(data), mtime, 0o644
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def send_out(hub: Hub, work: str, code: int, ship: Ship) -> None:
    body = pack_out(work, ship)
    for i in range(14):                           # through a hub restart too: about seven minutes in all
        try:
            hub.ask("out", data=body, headers={"X-BM-Exit": str(code), "Content-Type": "application/gzip"}, timeout=300).read()
            return
        except urllib.error.HTTPError as e:
            if e.code == 409 or e.code == 404 and i >= 6:   # it has the answer; or the run is over at the hub (a 404 for
                return                                        # a minute or two may be a restarting hub: asked again)
            ship.say(f"[bm] couldn't send the out/ files yet ({e.code})")
        except Exception as e:
            ship.say(f"[bm] couldn't send the out/ files yet ({type(e).__name__})")
        time.sleep(min(30, 5 * (i + 1)))


def main(environ=None) -> int:
    x = env_of(environ if environ is not None else os.environ)
    hub = Hub(x["hub"], x["run"])
    work, pkgs = os.path.join(x["home"], "work"), os.path.join(x["home"], "pkgs")
    for d in (work, pkgs):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
    ship = Ship(hub)
    code = 1
    try:
        ship.say("[bm] the machine is up")
        if not docker_ready(x, ship):
            if not x["no_install"]:               # a server's own words are said already
                ship.say("[bm] Docker isn't working on this machine, so the code can't run sealed. Nothing ran.")
            return 1
        fetch(x, hub, work, ship)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        ship.say("[bm] getting the image")
        if sh([x["docker"], "pull", "-q", x["image"]], ship, 1200):
            return 1
        if x["packages"]:
            t0 = time.time()
            ok = sh(install_argv(x, pkgs), ship, 1800) == 0
            ship.say(f"[bm] installed {len(x['packages'])} packages in {time.time() - t0:.0f}s" if ok else "[bm] some packages didn't install")
        ship.say(START_MARK)
        p = subprocess.Popen(run_argv(x, work, pkgs), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        for line in p.stdout:
            ship.say(line)
        code = p.wait()
    except Exception as e:
        ship.say(f"[bm] the machine couldn't run it: {type(e).__name__}: {str(e)[:300]}")
        code = 1
    finally:
        ship.close()
        send_out(hub, work, code, ship)
    return code


if __name__ == "__main__":
    sys.exit(main())
