"""Your own server: a notebook's approved runs on a computer its head reaches over SSH (one lent to them, say, with no
cloud account behind it).

It is lambdacloud.py with a different start and end. The head adds the server once in Where code runs (a login name,
an address, a port), pastes one line on it that lets the hub's key in, and presses Check. An approved run then:

- waits while another run is on that server (one at a time a server; its log says so), then
- starts: the hub runs `ssh … bash -s` and sends, on stdin, a short script that writes lambdaboot.py's user_data to the
  run's own folder (~/.bm/runs/<tag>) and starts it in the background, so ssh returns at once. The run token travels in
  stdin only (argv shows in `ps`). From there it is a Lambda run: the server fetches its bundle from the hub with that
  one-run token, runs it sealed in Docker, posts its log to /cloud/lambda/log and its out/ back. BM_NO_INSTALL keeps
  lambdaboot from installing anything (it isn't root here): a missing Docker or GPU toolkit is said plainly.
- ends: the hub SSHes in and kills that run alone (its containers by name, its boot process by the pid file), then
  removes its folder. A watchdog (Watch) does the same for any run of this hub's on the server with no live run here,
  after a hub restart for instance; a run still going when the hub restarts is reached again (Box.attach). A server
  it can't reach is tried again each round until SWEEP_GRACE past the run's deadline; then the row closes, saying to
  end it there, so no later run waits on it for ever (and a run waits WAIT_MAX at most).
- runs as the login user in its containers, never root: no capabilities, no way to gain any, at most 90% of the
  server's memory. What it leaves in its folder is the user's to remove (a throwaway container cleans up otherwise),
  and out/ comes back with no link followed (lambdaboot.out_files).

Nothing is billed: the server is the person's, so a run's price is 0. The notebook's cloud minutes count as for any
cloud run. The keys:

- The hub makes one ed25519 key pair per person, once. The private half is sealed in the vault (kind cloud-ssh) and
  never shown or returned; it is on disk only for one ssh call, in a 0600 file in a 0700 folder, deleted after.
- The server's host key is pinned on the first good Check (shown as its SHA256 fingerprint). A different one later is
  refused in words; the next Check trusts the new one.
- The user, address and port are checked strictly (no option injection: nothing starts with -, and `--` comes before
  the address), ssh reads no config file (-F /dev/null), and no agent or forwarding is used. The line pasted on the
  server lets the key in with no forwarding and no terminal (no-port-forwarding,…,no-pty), which the hub never needs.
- The name is resolved before every call, and every address it gives must be on the public internet (never this hub,
  a private network, or a cloud's metadata address). ssh is then given that very address, with HostKeyAlias set to the
  name so the pin still matches: a name that resolves somewhere else a moment later (DNS rebinding) changes nothing.
- The key's file for a call sits in one folder of the hub's own (0700), emptied when the hub starts.

The system ssh binary does the work (openssh-client in the Dockerfile): no SSH library in the hub. A test points SSH_BIN
at a stand-in that runs the script on this computer.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Optional

from fastapi import Body, Depends, HTTPException

from . import hfjobs, lambdacloud

SSH_BIN = "ssh"                       # read at call time: a test points it at its stand-in
KEY_NAME, KEY_HOST = "cloud-ssh", "ssh"
CONNECT_SECONDS = 15
CALL_SECONDS = 90                     # one ssh call (a check, a start, an end), all in
RUNS = ".bm/runs"                     # under the login user's home: each run's own folder, named by its tag
SERVER_PATH = "$HOME/.local/bin:$HOME/miniconda3/bin:$HOME/anaconda3/bin:$HOME/mambaforge/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/cuda/bin"   # a test adds its stand-ins
WAIT_EVERY = 2.0                      # a run waiting for the server looks again this often
WAIT_MAX = 12 * 3600                  # and gives up after this: said, and it ends without starting
USER_RE = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
LABEL_RE = re.compile(r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)$")
TAG_RE = re.compile(r"^[0-9a-z]{1,16}-[0-9]{1,12}$")
IMAGE_RE = re.compile(r"^[A-Za-z0-9._/:@-]{1,200}$")   # the run's image, written in its folder: bm_end cleans up with it
FP_RE = re.compile(r"SHA256:[A-Za-z0-9+/]{20,64}")
KEY_OPTIONS = "no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty"   # in front of the key on the server
METADATA = {"169.254.169.254", "169.254.170.2", "100.100.100.200", "fd00:ec2::254"}      # clouds' own metadata services
SWEEP_GRACE = 3600                   # past a run's deadline, a server the watchdog can't reach: its row closes after this
GAVE_UP = "Couldn't reach the server to end this run: end it there."
CHECKS_A_MINUTE = 10                 # Check, per person
CHANGED = ("This server's identity changed since you added it. Check with its admin, then press Check again to trust "
           "the new one.")


class SSHError(lambdacloud.LambdaError):
    """In words a person can act on. `code`: unreachable, timeout, changed, denied, private, busy, bad."""


# ---------------------------------------------------------------- the server's address, checked
def host_ok(host: str) -> bool:
    if not host or len(host) > 253 or host.startswith("-") or "%" in host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:                    # an address literal: on the public internet only (see public)
        return public(str(ip))
    labels = host.rstrip(".").split(".")
    if host.lower().rstrip(".") in ("localhost",) or host.lower().endswith(".localhost"):
        return False
    if all(x.isdigit() for x in labels):  # 10.1 or 1.2.3: ssh would read it as an address
        return False
    return all(LABEL_RE.match(x) for x in labels)


def public(addr: str) -> bool:
    """An address on the public internet: never loopback, private, shared (100.64/10), link-local, multicast, reserved,
    a documentation range, or a cloud's metadata address."""
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not ip.is_multicast and not ip.is_reserved and str(ip) not in METADATA)


def getaddrinfo(host: str, port: int) -> list:
    """Every address the name resolves to now (a test plays DNS by replacing this)."""
    import socket
    return [i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def resolve(host: str, port: int) -> str:
    """The one address this call goes to: the name resolved now, every address it gives checked, or SSHError."""
    try:
        ipaddress.ip_address(host)
        found = [host]
    except ValueError:
        try:
            found = list(dict.fromkeys(getaddrinfo(host, port)))
        except OSError:
            found = []
    if not found:
        raise unreached({"host": host, "port": port})
    bad = [a for a in found if not public(a)]
    if bad:
        raise SSHError(f"{host} points to {bad[0]}, which isn't an address on the public internet, so BouncingMoon won't "
                       "connect to it. Use the server's public address.", "private")
    return found[0]


def server_in(user, host, port) -> dict:
    """A server's login name, address and port, or SSHError saying which is wrong. Forgiving where it's safe: the
    user box may hold all of `kobby@150.136.165.164` (split, when the address box is empty or says the same), and a
    login name typed with capitals is lowercased."""
    user = (user if isinstance(user, str) else "").strip()
    host = (host if isinstance(host, str) else "").strip()
    if "@" in user:
        u, _, h = user.rpartition("@")
        if h and (not host or host.lower() == h.lower()):
            user, host = u.strip(), host or h.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    raw, user = user, user.lower()
    if not USER_RE.match(user):
        shown = "".join(ch for ch in raw if ch.isprintable())[:40]
        raise SSHError((f"“{shown}” isn't a login name: " if shown else "") + "the user is the login name on the server: "
                       "lowercase letters, numbers, _ . or -, starting with a letter or _ (for example ubuntu).", "bad")
    if not host_ok(host):
        raise SSHError("The address is the server's name or IP address, such as gpu.example.org or 203.0.113.7.", "bad")
    try:
        port = int(str(port if port not in (None, "") else 22).strip())
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise SSHError("The port is a number from 1 to 65535: 22 unless the server's admin said otherwise.", "bad")
    return {"user": user, "host": host, "port": port}


def skey(server: dict) -> str:
    """One server, as runs queue for it: login, address and port."""
    return f"{server['user']}@{server['host']}:{server['port']}"


# ---------------------------------------------------------------- the key pair
def make_key() -> tuple:
    """(the private half as the vault keeps it, the public line): ed25519, made here once per person."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    k = Ed25519PrivateKey.generate()
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption())
    pub = k.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
    return base64.b64encode(pem).decode(), pub


def pem_of(key: str) -> str:
    return base64.b64decode(key).decode()


def hidden(key: Optional[str]) -> list:
    """Every form of a private key that could show in text: as the vault keeps it, whole, and each line of it."""
    if not key:
        return []
    out = [key]
    try:
        pem = pem_of(key)
    except Exception:
        return out
    return out + [pem.strip()] + [x for x in pem.splitlines() if len(x) >= 16 and not x.startswith("-----")]


def clean(text, secrets_: list) -> str:
    from .vault import scrub
    text = str(text or "")
    for s in sorted({s for s in secrets_ if s}, key=len, reverse=True):
        text = scrub(text, s) if len(s) >= 4 else text
    return text


def fingerprint(known: str) -> Optional[str]:
    """SHA256:… of the first host key in a known_hosts text, as ssh-keygen -l shows it."""
    for line in (known or "").splitlines():
        parts = line.split()
        if len(parts) >= 3 and not line.startswith("#"):
            try:
                blob = base64.b64decode(parts[2])
            except Exception:
                continue
            return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    return None


# ---------------------------------------------------------------- one ssh call
def argv_of(server: dict, key_file: str, known_file: str, trust_new: bool, ip: str) -> list:
    """ssh to `ip` (the name resolved and checked just now), the host key looked up under the name it was pinned as."""
    s = server_in(server.get("user"), server.get("host"), server.get("port"))      # checked again: never trusted as stored
    ip = str(ipaddress.ip_address(ip))
    if not public(ip):
        raise SSHError("That address isn't on the public internet.", "private")
    return [SSH_BIN, "-F", "/dev/null", "-T", "-i", key_file, "-p", str(s["port"]), "-l", s["user"],
            "-o", f"HostKeyAlias={s['host'].lower().rstrip('.')}",
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", f"ConnectTimeout={CONNECT_SECONDS}",
            "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=4",
            "-o", f"StrictHostKeyChecking={'accept-new' if trust_new else 'yes'}", "-o", f"UserKnownHostsFile={known_file}",
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "HashKnownHosts=no", "-o", "CheckHostIP=no", "-o", "UpdateHostKeys=no",
            "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes", "-o", "PermitLocalCommand=no",
            "-o", "LogLevel=ERROR", "--", ip, remote_command()]


def remote_command() -> str:
    """What sshd runs: a bash that reads no profile or rc file, in an environment of only these, so nothing a run left
    in the login user's shell files (a .bashrc hook) or environment runs in the hub's later calls. The login shell
    that sshd starts first may still read its own files: the server is the person's, and that is theirs to keep clean."""
    return (f"env -i PATH=\"{SERVER_PATH}\" HOME=\"$HOME\" USER=\"$USER\" LOGNAME=\"$LOGNAME\" LANG=C.UTF-8 "
            "${DOCKER_HOST:+DOCKER_HOST=\"$DOCKER_HOST\"} bash --noprofile --norc -s")


def said(server: dict, rc: int, err: str, hide: list) -> SSHError:
    """ssh's own failure, in words: its exit 255 is ssh's, any other is the script's."""
    e = err or ""
    if rc != 255:                             # the script's own failure: its words, else its last line
        for line in e.splitlines():
            if line.startswith("BM-SAY "):
                return SSHError(line[7:].strip(), "bad")
        last = clean((e.strip().splitlines() or [""])[-1], hide)[:200]
        return SSHError("The server couldn't do it" + (f": {last}" if last else f" (exit {rc})") + ".", "bad")
    if "IDENTIFICATION HAS CHANGED" in e or "Host key verification failed" in e:
        err_ = SSHError(CHANGED, "changed")
        m = FP_RE.search(e)
        err_.new = m.group() if m else None
        return err_
    if "Permission denied" in e:
        return SSHError(f"The server didn't let BouncingMoon in as {server['user']}. Paste the line below on it as "
                        f"{server['user']}, then press Check again.", "denied")
    return unreached(server)


def unreached(server: dict) -> SSHError:
    """Every way of not getting through (no such name, refused, no answer, cut off) in the same words: a Check never
    tells one port from another, so it can't be used to map someone's network."""
    return SSHError(f"Couldn't reach {server['host']} on port {server['port']} over SSH. Check that the server is on, and "
                    "that the address and port are right.", "unreachable")


def key_dir(base: Optional[str]) -> str:
    """The hub's one folder for keys on disk during a call (0700), emptied now: the hub is starting."""
    d = os.path.join(base, "ssh-keys") if base else os.path.join(tempfile.gettempdir(), f"bm-ssh-keys-{os.getpid()}-{secrets.token_hex(3)}")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def call(server: dict, key: str, script: str, timeout: float = CALL_SECONDS, trust_new: bool = False, hide: tuple = (),
         tmp: Optional[str] = None) -> tuple:
    """Run `script` on the server (bash -s, the script on stdin): (its stdout, the known_hosts text after a first
    contact). The name is resolved and checked first. The key is on disk only for the call, in `tmp` (the hub's 0700
    folder). SSHError says what went wrong, with no secret in it."""
    hide = hidden(key) + list(hide)
    ip = resolve(server["host"], int(server["port"]))
    if tmp:
        os.makedirs(tmp, mode=0o700, exist_ok=True)
    d = tempfile.mkdtemp(prefix="call-", dir=tmp)
    try:
        kf, kh = os.path.join(d, "id"), os.path.join(d, "known_hosts")
        fd = os.open(kf, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            pem = pem_of(key)
            f.write(pem if pem.endswith("\n") else pem + "\n")
        fd = os.open(kh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("" if trust_new else (server.get("known_hosts") or ""))
        env = {"PATH": os.environ.get("PATH") or "/usr/bin:/bin", "HOME": d, "LC_ALL": "C"}
        try:
            p = subprocess.run(argv_of(server, kf, kh, trust_new, ip), input=script.encode(), capture_output=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            e = unreached(server)
            e.code = "timeout"                    # the same words; the code tells a start that may have begun
            raise e from None
        except OSError:
            raise SSHError("This hub can't run ssh: openssh-client isn't installed here.", "bad") from None
        out, err = p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
        if p.returncode != 0:
            raise said(server, p.returncode, err, hide)
        known = open(kh).read() if trust_new else None
        return clean(out, hide), known
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- what runs on the server
END_FN = r'''bm_tagged() {
  if [ -d /proc/self ]; then
    grep -lzxF "BM_TAG=$1" /proc/[0-9]*/environ 2>/dev/null | sed 's#^/proc/##; s#/environ$##'
  else
    ps -E -ww -A -o pid=,command= 2>/dev/null | awk -v t="BM_TAG=$1" '{for (i = 2; i <= NF; i++) if ($i == t) { print $1; break }}'
  fi
}
bm_kill() {
  ps_=$(for x in "$@"; do [ "$x" != "$$" ] && echo "$x"; done | grep -E '^[1-9][0-9]+$' | sort -u)     # never -1 (every process)
  [ -n "$ps_" ] || return 0
  if [ -z "$BM_HARD" ]; then
  for p in $ps_; do kill -TERM -- "-$p" 2>/dev/null; kill -TERM "$p" 2>/dev/null; done
  n=0
  while [ $n -lt 25 ]; do a=; for p in $ps_; do kill -0 "$p" 2>/dev/null && a=1; done; [ -n "$a" ] || break; sleep 0.2; n=$((n+1)); done
  fi
  for p in $ps_; do kill -KILL -- "-$p" 2>/dev/null; kill -KILL "$p" 2>/dev/null; done
  return 0
}
bm_boot() {
  b=$(cat "$1" 2>/dev/null)
  case "$b" in ''|*[!0-9]*|0|1) return 0 ;; esac
  [ "$b" != "$$" ] || return 0
  kill -TERM "$b" 2>/dev/null || return 0
  n=0
  while [ $n -lt BOOT_WAIT ] && kill -0 "$b" 2>/dev/null; do sleep 0.2; n=$((n+1)); done
  return 0
}
bm_end() {
  d="$HOME/RUNS/$1"
  i=$(cat "$d/image" 2>/dev/null)
  case "$i" in ''|*[!A-Za-z0-9._/:@-]*) i= ;; esac
  docker kill "bm-run-$1" "bm-pkgs-$1" >/dev/null 2>&1
  [ -d "/run/user/$(id -u)" ] && export XDG_RUNTIME_DIR="/run/user/$(id -u)"
  systemctl --user kill --signal=KILL "bm-run-$1.scope" >/dev/null 2>&1
  bm_boot "$d/pid"                       # the boot alone first: it ends the run, orphans included, and exits
  BM_HARD=1 bm_kill $(bm_tagged "$1") "$(cat "$d/code.pid" 2>/dev/null)" "$(cat "$d/pid" 2>/dev/null)"
  BM_HARD=1 bm_kill $(bm_tagged "$1")
  docker kill "bm-run-$1" "bm-pkgs-$1" >/dev/null 2>&1
  rm -rf "$d" 2>/dev/null
  if [ -d "$d" ] && [ -n "$i" ]; then
    docker run --rm --network none -v "$d:/d" "$i" rm -rf /d/work /d/pkgs >/dev/null 2>&1
    rm -rf "$d" 2>/dev/null
  fi
}
'''.replace("RUNS", RUNS).replace("BOOT_WAIT", str((5 + 3) * 5))   # directboot.KILL_GRACE and a margin, in 0.2 s steps
PROBE = r'''echo "python3=$(python3 -c 'import sys; print(sys.version.split()[0])' 2>/dev/null)"
if ! command -v docker >/dev/null 2>&1; then echo docker=missing
elif docker info >/dev/null 2>&1; then echo docker=yes; else echo docker=no; fi
if docker info 2>/dev/null | grep -qi nvidia; then echo gpu_docker=yes; else echo gpu_docker=no; fi
echo "gpus=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | tr '\n' '|')"
echo "disk_kb=$(df -Pk "$HOME" 2>/dev/null | awk 'NR==2{print $4}')"
echo "user=$(id -un)"
echo "mem_kb=$(awk '/^MemTotal:/{print $2}' /proc/meminfo 2>/dev/null)"
t=$(mktemp -d 2>/dev/null) && {
  if python3 -m pip --version >/dev/null 2>&1 && python3 -m venv --system-site-packages --without-pip "$t/v" >/dev/null 2>&1; then echo venv=yes
  elif python3 -m venv --system-site-packages "$t/v" >/dev/null 2>&1; then echo venv=yes
  else echo venv=no; fi
  rm -rf "$t"; }
echo "torch=$(python3 -c 'import torch; print("cuda" if torch.cuda.is_available() else "cpu")' 2>/dev/null | tail -1)"
'''


def direct_data(env: dict) -> str:
    """lambdacloud.user_data's shape for a run without Docker: the settings, then lambdaboot.py and directboot.py
    beside each other in the run's folder, and directboot runs it (as the login user, in the run's own venv)."""
    import gzip
    here = os.path.dirname(os.path.abspath(__file__))
    q = lambda v: "'" + str(v).replace("'", "'\"'\"'") + "'"
    lines = ["#!/bin/bash", "# BouncingMoon: one approved run on this server, outside Docker. The hub ends it when it ends.",
             ': "${BM_HOME:?}"'] + [f"export {k}={q(v)}" for k, v in env.items() if k != "BM_RUN"]
    lines.append(f'( umask 077; printf %s {q(env.get("BM_RUN", ""))} > "$BM_HOME/.run" )')     # in no environment: a file, deleted on read
    for name in ("lambdaboot.py", "directboot.py"):
        src = gzip.compress(open(os.path.join(here, name), "rb").read(), mtime=0)
        lines.append(f'echo {base64.b64encode(src).decode()} | base64 -d | gunzip > "$BM_HOME/{name}"')
    lines.append('exec python3 "$BM_HOME/directboot.py" > "$BM_HOME/boot.log" 2>&1')
    return "\n".join(lines) + "\n"


def start_script(tag: str, env: dict) -> str:
    """Writes the run's user_data to its folder and starts it in its own session, in the background, so ssh returns at
    once. The run token is in this text only (stdin), never in an argument; the file deletes itself as it starts."""
    assert TAG_RE.match(tag) and IMAGE_RE.match(env.get("BM_IMAGE", ""))
    ud = (direct_data(env) if env.get("BM_DIRECT") == "1" else lambdacloud.user_data(env)).replace(
        "#!/bin/bash\n", '#!/bin/bash\nrm -f "$0"\n', 1)
    eof = "BM_EOF_" + secrets.token_hex(8)
    return (f'''set -e
umask 077
command -v python3 >/dev/null 2>&1 || {{ echo "BM-SAY python3 isn't installed on this server, so the run can't start there." >&2; exit 3; }}
mkdir -p "$HOME/{RUNS}" && chmod 700 "$HOME/.bm" "$HOME/{RUNS}"
export BM_HOME="$HOME/{RUNS}/{tag}" BM_NO_INSTALL=1 BM_TAG={tag}
rm -rf "$BM_HOME" && mkdir -m 700 "$BM_HOME"
echo {env["BM_IMAGE"]} > "$BM_HOME/image"
cat > "$BM_HOME/start.sh" <<'{eof}'
{ud}{eof}
nohup python3 -c 'import os, sys; os.setsid(); os.execvp("bash", ["bash", sys.argv[1]])' "$BM_HOME/start.sh" </dev/null >/dev/null 2>&1 &
echo $! > "$BM_HOME/pid"
echo started
''')


class Remote:
    """One server, with one person's key: what LambdaBox asks of Lambda's API (instance, terminate), over SSH."""
    def __init__(self, server: dict, key: str, tmp: Optional[str] = None):
        self.server, self.key, self.hide, self.tmp = server, key, [], tmp

    def call(self, script: str, timeout: float = CALL_SECONDS) -> str:
        return call(self.server, self.key, script, timeout, hide=tuple(self.hide), tmp=self.tmp)[0]

    def launch(self, tag: str, env: dict) -> None:
        out = self.call(start_script(tag, env))
        if "started" not in out:
            raise SSHError("The server didn't start the run.", "bad")

    def instance(self, tag: str) -> dict:
        assert TAG_RE.match(tag)
        out = self.call(f'p=$(cat "$HOME/{RUNS}/{tag}/pid" 2>/dev/null)\ncase "$p" in \'\'|*[!0-9]*) echo gone; exit 0;; esac\n'
                        'if kill -0 "$p" 2>/dev/null; then echo alive; else echo gone; fi\n', timeout=45)
        return {"id": tag, "status": "active" if out.strip() == "alive" else "terminated"}

    def terminate(self, tags: list) -> None:
        tags = [t for t in tags if TAG_RE.match(t)]
        self.call(END_FN + "".join(f"bm_end {t}\n" for t in tags) + "echo ended\n")

    def sweep(self, hub_id: str, keep: set) -> list:
        """Every run of this hub's on the server but those in `keep`, ended. Returns their tags."""
        assert re.match(r"^[0-9a-z]{1,16}$", hub_id) and all(TAG_RE.match(t) for t in keep)
        out = self.call(END_FN + f'for d in "$HOME/{RUNS}/{hub_id}-"*; do [ -d "$d" ] || continue; t="${{d##*/}}"\n'
                        f'  case " {" ".join(sorted(keep))} " in *" $t "*) continue;; esac\n  bm_end "$t"; echo "ended $t"\ndone\necho swept\n')
        if "swept" not in out:
            raise SSHError("The server didn't answer the sweep.", "bad")
        return [x[6:] for x in out.splitlines() if x.startswith("ended ")]


# ---------------------------------------------------------------- each person's server, and its Check
SCHEMA = """
CREATE TABLE IF NOT EXISTS ssh_servers(
  owner TEXT PRIMARY KEY, user TEXT, host TEXT, port INTEGER, public_key TEXT, known_hosts TEXT, fingerprint TEXT,
  changed_to TEXT, changed INTEGER NOT NULL DEFAULT 0, facts TEXT, checked REAL, updated REAL, direct INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ssh_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, experiment TEXT, owner TEXT NOT NULL, key TEXT, server TEXT, skey TEXT, instance TEXT,
  type TEXT, label TEXT, region TEXT, per_hour REAL, created REAL NOT NULL, launched REAL, deadline REAL NOT NULL, ended REAL, why TEXT);
CREATE INDEX IF NOT EXISTS ssh_runs_open ON ssh_runs(ended);
CREATE TABLE IF NOT EXISTS lambda_hub(id TEXT NOT NULL);
"""


def entry_of(pub: str) -> str:
    """The line on the server that lets the hub's key in: no forwarding of any kind, no terminal."""
    return f"{KEY_OPTIONS} {pub} bouncingmoon"


def facts_of(out: str) -> dict:
    kv = dict(x.split("=", 1) for x in out.splitlines() if "=" in x)
    py = kv.get("python3", "").strip()
    gpus = [g.strip()[:80] for g in kv.get("gpus", "").split("|") if g.strip() and g.strip().isprintable()][:8]
    try:
        disk = int(kv.get("disk_kb", "").strip())
    except ValueError:
        disk = None
    user = kv.get("user", "").strip()
    mem = kv.get("mem_kb", "").strip()
    f = {"python": py if re.match(r"^\d+\.\d+(\.\d+)?\S{0,20}$", py) else None,
         "docker": kv.get("docker", "").strip() if kv.get("docker", "").strip() in ("yes", "no", "missing") else "missing",
         "gpu_docker": kv.get("gpu_docker", "").strip() == "yes", "gpus": gpus,
         "disk_gb": round(disk / 2**20) if disk is not None else None, "user": user if USER_RE.match(user) else None,
         "mem_mb": int(mem) // 1024 if mem.isdigit() and int(mem) >= 1024 else None,
         "venv": kv.get("venv", "").strip() == "yes",
         "torch": kv.get("torch", "").strip() if kv.get("torch", "").strip() in ("cuda", "cpu") else None}
    f["ok"] = bool(f["python"] and f["docker"] == "yes")
    return f


def usable(f: Optional[dict], direct: bool) -> bool:
    """Runs can go there: python3 and Docker this user can use; or, run without Docker, python3 and a venv."""
    f = f or {}
    return bool(f.get("python") and (f.get("docker") == "yes" or direct and f.get("venv")))


def outside_words(user: str) -> str:
    return (f"This run goes straight on your server, outside Docker: it can read {user}'s files, reach the internet, and change "
            "later runs on this server.")


def rows_of(f: Optional[dict], user: str, direct: bool = False) -> list:
    """What a Check found, one row each, in words: its state (ok, bad, warn) always comes with words that say it. A row
    with `offer: direct` says the switch is the way out (Docker isn't open to this user)."""
    if not f:
        return []
    who = f.get("user") or user
    gpus = f.get("gpus") or []
    if direct:
        docker = {"name": "Docker", "value": f"Not used: runs go straight on the server as {who}.", "state": None}
    elif f.get("docker") == "yes":
        docker = {"name": "Docker", "value": f"Usable by {who} without sudo", "state": "ok"}
    else:
        docker = {"name": "Docker", "value": (f"Docker isn't open to {who}. Ask the server's admin to add you to the docker group, or "
                                              "run without Docker.") if f.get("docker") == "no" else
                  "Not installed. Ask the server's admin to install it, or run without Docker.", "state": "bad", "offer": "direct"}
    out = [{"name": "Python", "value": f"Python {f['python']}" if f.get("python") else "Not found. Runs need python3 on the server.",
            "state": "ok" if f.get("python") else "bad"}, docker]
    if direct:
        out.append({"name": "Python venv", "value": "Works: each run gets its own, with the server's packages" if f.get("venv")
                    else "Can't make one. Ask the server's admin to install python3-venv.", "state": "ok" if f.get("venv") else "bad"})
        t = f.get("torch")
        out.append({"name": "PyTorch", "value": "Installed, and it sees the GPU" if t == "cuda" else "Installed, but it can't see a GPU"
                    if t == "cpu" else "Not installed. A run that needs it installs it.", "state": "ok" if t == "cuda" else "warn" if t == "cpu" and gpus else None})
        out.append({"name": "GPUs", "value": ", ".join(gpus) if gpus else "None found. Runs use the CPU.", "state": "ok" if gpus else None})
    else:
        out.append({"name": "GPUs", "value": (", ".join(gpus) + ("" if f.get("gpu_docker") else ". Docker can't reach them yet: ask its admin to "
                                                                  "install NVIDIA's container toolkit.")) if gpus else "None found. Runs use the CPU.",
                    "state": ("ok" if f.get("gpu_docker") else "warn") if gpus else None})
    out.append({"name": "Free space", "value": f"{f['disk_gb']} GB in {who}'s home folder" if f.get("disk_gb") is not None else "Unknown",
                "state": "warn" if f.get("disk_gb") is not None and f["disk_gb"] < 20 else None})
    return out


class Servers:
    """Each person's server: where it is, its pinned host key, what the last Check found, and the person's key pair."""
    def __init__(self, store, now, vault):
        self.store, self.now, self.vault = store, now, vault
        self.lock = threading.Lock()
        self.tmp = key_dir(getattr(store, "dir", None))   # keys on disk during a call: one folder, emptied at start
        with store.tx() as c:
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    c.execute(stmt)
            if "direct" not in [x[1] for x in c.execute("PRAGMA table_info(ssh_servers)")]:     # added Dec 23: Run without Docker
                c.execute("ALTER TABLE ssh_servers ADD COLUMN direct INTEGER NOT NULL DEFAULT 0")

    def key(self, owner: str) -> Optional[str]:
        return self.vault.ai_key(owner, KEY_NAME)

    def public_key(self, owner: str) -> str:
        """The person's public key, made with its private half the first time it's asked for."""
        with self.lock:
            r = self.row(owner)
            if r and r["public_key"] and self.key(owner):
                return r["public_key"]
            priv, pub = make_key()
            self.vault.save_ai_key(owner, KEY_NAME, KEY_HOST, priv, hint=None)
            with self.store.tx() as c:
                c.execute("INSERT INTO ssh_servers(owner, public_key, updated) VALUES (?,?,?) ON CONFLICT(owner) DO UPDATE SET "
                          "public_key=excluded.public_key, facts=NULL, checked=NULL, updated=excluded.updated",   # paste it again, then Check
                          (owner, pub, self.now()))
            return pub

    def row(self, owner: str):
        with self.store.ro() as c:
            return c.execute("SELECT * FROM ssh_servers WHERE owner=?", (owner,)).fetchone()

    def server(self, owner: str) -> Optional[dict]:
        """Where runs go, with its pinned host key: None until it's added and checked."""
        r = self.row(owner)
        if not r or not r["host"] or not r["known_hosts"]:
            return None
        return {"user": r["user"], "host": r["host"], "port": r["port"], "known_hosts": r["known_hosts"],
                "fingerprint": r["fingerprint"], "facts": json.loads(r["facts"] or "{}"), "direct": bool(r["direct"])}

    def ready(self, owner: str) -> bool:
        r = self.row(owner)
        if not r or not r["known_hosts"] or r["changed"] or not self.key(owner):
            return False
        return usable(json.loads(r["facts"] or "{}"), bool(r["direct"]))

    def gpu(self, owner: str) -> Optional[str]:
        """The GPU a run can use there: the server's first, when Docker can reach it (the last Check said so); run
        without Docker, the server's own GPU as nvidia-smi showed it."""
        s = self.server(owner)
        f = (s or {}).get("facts") or {}
        return (f.get("gpus") or [None])[0] if f.get("gpu_docker") or (s or {}).get("direct") else None

    def state(self, owner: str) -> dict:
        pub = self.public_key(owner)
        r = self.row(owner)
        facts = json.loads(r["facts"] or "null") if r["facts"] else None
        return {"public_key": pub, "entry": entry_of(pub),
                "paste": f"mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo '{entry_of(pub)}' >> ~/.ssh/authorized_keys",
                "server": {"user": r["user"], "host": r["host"], "port": r["port"]} if r["host"] else None,
                "fingerprint": r["fingerprint"], "changed": bool(r["changed"]), "changed_to": r["changed_to"],
                "checked": r["checked"], "facts": facts, "rows": rows_of(facts, r["user"] or "", bool(r["direct"])),
                "direct": bool(r["direct"]), "ready": self.ready(owner)}

    def save(self, owner: str, user, host, port, busy=lambda key: False, direct=None) -> dict:
        """Where the server is, and whether runs go there without Docker (`direct`: None leaves it as it is). A change of
        server is refused while a run is going on the one there now (`busy(skey)`): its end goes to where it started.
        The switch counts from the next run."""
        s = server_in(user, host, port)
        self.public_key(owner)
        with self.store.tx() as c:
            r = c.execute("SELECT * FROM ssh_servers WHERE owner=?", (owner,)).fetchone()
            same = r and (r["user"], r["host"], r["port"]) == (s["user"], s["host"], s["port"])
            if not same and r and r["host"] and busy(skey({"user": r["user"], "host": r["host"], "port": r["port"]})):
                raise SSHError("A run is going on this server. Stop it or let it end, then change the server.", "busy")
            if not same:                          # another server: nothing known about it yet
                c.execute("UPDATE ssh_servers SET user=?, host=?, port=?, known_hosts=NULL, fingerprint=NULL, changed_to=NULL, "
                          "changed=0, facts=NULL, checked=NULL, updated=? WHERE owner=?", (s["user"], s["host"], s["port"], self.now(), owner))
            if isinstance(direct, bool):
                c.execute("UPDATE ssh_servers SET direct=?, updated=? WHERE owner=?", (int(direct), self.now(), owner))
        return self.state(owner)

    def remove(self, owner: str, busy, overdue=lambda key: False) -> dict:
        """Forget the server: where it is, its pinned host key, what Check found. Refused while a run is going there
        (`busy(skey)`), unless every run still recorded there is past its deadline (`overdue(skey)`): the watchdog goes
        on trying to end those, and the answer says so. The key pair stays (adding a server again needs no new line);
        the answer says which line to delete on the server so the key can't get in there any more."""
        r = self.row(owner)
        if not r or not r["host"]:
            raise SSHError("There's no server to remove.", "bad")
        k, notice = skey({"user": r["user"], "host": r["host"], "port": r["port"]}), None
        if busy(k):
            if not overdue(k):
                raise SSHError("A run is going on this server. Stop it or let it end, then remove the server.", "busy")
            notice = ("A run that went past its time limit may still be on this server. BouncingMoon keeps trying to end it "
                      "for up to an hour; if it can't, end it on the server.")
        with self.store.tx() as c:
            c.execute("UPDATE ssh_servers SET user=NULL, host=NULL, port=NULL, known_hosts=NULL, fingerprint=NULL, changed_to=NULL, "
                      "changed=0, facts=NULL, checked=NULL, direct=0, updated=? WHERE owner=?", (self.now(), owner))
        return {**self.state(owner), "removed": {"host": r["host"], "user": r["user"], "entry": entry_of(r["public_key"]),
                                                 "notice": notice}}

    def changed(self, owner: str, new: Optional[str]) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE ssh_servers SET changed=1, changed_to=?, updated=? WHERE owner=?", (new, self.now(), owner))

    def check(self, owner: str) -> dict:
        """SSH in and look: python3, Docker without sudo, the GPUs, free space. The first good one pins the server's host
        key; after a change was refused, the next one trusts the new key."""
        self.public_key(owner)
        r = self.row(owner)
        if not r or not r["host"]:
            raise SSHError("Add the server's user and address first.", "bad")
        srv = {"user": r["user"], "host": r["host"], "port": r["port"], "known_hosts": r["known_hosts"]}
        trust_new = not r["known_hosts"] or bool(r["changed"])
        try:
            out, known = call(srv, self.key(owner), PROBE, timeout=60, trust_new=trust_new, tmp=self.tmp)
        except SSHError as e:
            if e.code == "changed":
                self.changed(owner, getattr(e, "new", None))
            raise
        facts = facts_of(out)
        with self.store.tx() as c:
            if trust_new:
                c.execute("UPDATE ssh_servers SET known_hosts=?, fingerprint=?, changed=0, changed_to=NULL WHERE owner=?",
                          (known or "", fingerprint(known or ""), owner))
            c.execute("UPDATE ssh_servers SET facts=?, checked=?, updated=? WHERE owner=?", (json.dumps(facts), self.now(), self.now(), owner))
        return self.state(owner)


# ---------------------------------------------------------------- every run started on a server, and the watchdog
class Watch(lambdacloud.Watch):
    """lambdacloud.Watch, for runs on people's servers: a row before each start, closed when its run is ended there.
    The sweep goes to each server with a row open and no live run here, and ends every run of this hub's on it but the
    live ones (after a restart, all the old process left)."""
    TABLE, SCHEMA, NAME = "ssh_runs", SCHEMA, "ssh"
    tmp: Optional[str] = None                  # the hub's folder for keys during a call (Servers.tmp)

    def begin(self, owner: str, server: dict, experiment: Optional[str], lives: float) -> int:
        now = self.now()
        with self.store.tx() as c:
            row = c.execute("INSERT INTO ssh_runs(experiment, owner, server, skey, created, deadline) VALUES (?,?,?,?,?,?)",
                            (experiment, owner, json.dumps({k: server[k] for k in ("user", "host", "port", "known_hosts")}),
                             skey(server), now, now + lives)).lastrowid
        with self.lock:
            self.live.add(row)
        self.ensure()
        return row

    def busy(self, key: str) -> bool:
        """A run of this hub's is on the server, or may be (its row is open)."""
        with self.store.ro() as c:
            return bool(c.execute("SELECT 1 FROM ssh_runs WHERE skey=? AND ended IS NULL LIMIT 1", (key,)).fetchone())

    def secret(self, r) -> Optional[str]:
        return self.vault.ai_key(r["owner"], KEY_NAME)

    def overdue(self, key: str) -> bool:
        """Runs are recorded on the server, and every one is past its deadline: what's left is the watchdog's to end."""
        now = self.now()
        with self.store.ro() as c:
            rows = c.execute("SELECT deadline FROM ssh_runs WHERE skey=? AND ended IS NULL", (key,)).fetchall()
        return bool(rows) and all(now >= r["deadline"] for r in rows)

    def sweep(self) -> int:
        """One round. For each server with a row open and no live run here, every run of this hub's on it is ended but
        the live ones, of every server row: one computer can be under two (its name and its IP, two people sharing one
        login), and a sweep for one must never end the other's run. A server it can't reach (or whose key is gone) is
        tried again next round, until the run is SWEEP_GRACE past its deadline: then its row closes, in words that say
        to end it there, so nothing waits on it for ever."""
        rows = self.open_rows()
        if not rows:
            return 0
        now, ended = self.now(), 0
        with self.lock:
            live = set(self.live)
        going = lambda r: r["id"] in live and now < r["deadline"]
        keep = {self.tag(r["id"]) for r in rows if going(r)}
        by: dict = {}
        for r in rows:
            by.setdefault(r["skey"], []).append(r)
        for key_, group in by.items():
            todo = [r for r in group if not going(r)]
            if not todo:
                continue
            secret = next((s for s in (self.secret(r) for r in todo) if s), None)
            swept = False
            if secret:
                try:
                    Remote(json.loads(todo[0]["server"]), secret, self.tmp).sweep(self.hub_id, keep)
                    swept = True
                except SSHError:
                    pass                          # next round
            for r in todo:
                if swept:
                    self.ended(r["id"], "Ended by the watchdog: " + ("past its deadline." if now >= r["deadline"] else "no live run."))
                    ended += 1
                elif now >= r["deadline"] + SWEEP_GRACE:
                    self.ended(r["id"], GAVE_UP)
                    ended += 1
                elif not secret and r["why"] is None:
                    with self.store.tx() as c:
                        c.execute("UPDATE ssh_runs SET why=? WHERE id=?", ("The key for this server is gone, so BouncingMoon "
                                                                           "can't end the run there: end it on the server.", r["id"]))
        return ended


# ---------------------------------------------------------------- one run on the server
class Box(lambdacloud.LambdaBox):
    """One approved run on the person's server, in LambdaBox's shape: started when made (it boots while the lab's files
    go into a folder here), run() packs them and follows its log, close() ends it there. The caller holds the server
    first (one run at a time a server: sandbox.Cloud.ssh_wait)."""
    def __init__(self, key: str, network: bool = False, seconds: int = 600, packages: tuple = (), gpu: Optional[str] = None,
                 env: Optional[dict] = None, hosts: Optional[list] = None, cpus: Optional[int] = None, memory_gb: Optional[int] = None, *,
                 server: dict, hub_url: Optional[str] = None, watch: Optional[Watch] = None, owner: str = "",
                 experiment: Optional[str] = None, handoff: lambdacloud.Handoff = lambdacloud.HANDOFF, workdir: Optional[str] = None):
        from .sandbox import PACKAGES, SandboxError
        if hosts:
            raise SandboxError("Your server can't be held to the hub alone: runs that call models run on Modal.")
        if not hub_url:
            raise SandboxError("This hub has no public https address (RELAY_PUBLIC_URL), so your server can't fetch the run's files.")
        if watch is None:
            raise SandboxError("This hub can't keep track of runs on your server.")
        self.token, self.network, self.seconds, self.gpu = key, network, int(seconds), bool(gpu)
        self.direct = bool(server.get("direct"))          # straight on the server (directboot.py): its own torch, else pip's
        self.packages = tuple(p for p in PACKAGES + tuple(packages) if self.direct or not (self.gpu and p.lower() == "torch"))   # the GPU image has torch
        self.env, self.hub_url, self.watch, self.handoff = dict(env or {}), hub_url.rstrip("/"), watch, handoff
        self.server, self.api = server, Remote(server, key, watch.tmp)
        if workdir:
            os.makedirs(workdir, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="relay-ssh-", dir=workdir)
        os.makedirs(os.path.join(self.dir, "out"), exist_ok=True)
        self.tok = handoff.open(None, keep=self.dir + ".out")
        self.api.hide.append(self.tok)
        gpus = (server.get("facts") or {}).get("gpus") or []
        self.t = {"id": "ssh", "label": gpus[0] if gpus else "your server", "gpu": gpus[0] if gpus else "", "gpus": len(gpus),
                  "vcpus": None, "memory_gb": None, "per_hour": 0.0}
        self.iid: Optional[str] = None
        self.gone = self.ready = self.resumed = self.unsure = False
        self.on_ready = self.on_packed = None
        self.launched_at = self.ended_at = None
        self.row = watch.begin(owner, server, experiment, self.seconds + lambdacloud.SETUP_SECONDS + lambdacloud.BOOT_SECONDS)
        try:
            self._launch()
        except BaseException:
            self.close()
            raise

    def _launch(self, want: tuple = ()) -> None:
        tag = self.watch.tag(self.row)
        image = hfjobs.GPU_IMAGE if self.gpu else hfjobs.IMAGE
        env = {"BM_HUB": self.hub_url, "BM_RUN": self.tok, "BM_SECONDS": str(self.seconds), "BM_GPU": "1" if self.gpu else "0",
               "BM_NETWORK": "1" if self.network else "0", "BM_IMAGE": image, "BM_PACKAGES": "\n".join(self.packages),
               "BM_ENV": json.dumps(self.env), **({"BM_DIRECT": "1"} if self.direct else {})}
        mem = (self.server.get("facts") or {}).get("mem_mb")
        if isinstance(mem, int) and mem > 0:          # its containers may take 90% of the server's memory, no more
            env["BM_MEMORY_MB"] = str(max(256, mem * 9 // 10))
        try:
            self.api.launch(tag, env)
        except SSHError as e:
            self.unsure = e.code == "timeout"     # the script may have started: the watchdog ends it by its tag
            raise
        self.iid, self.launched_at = tag, time.time()
        self.watch.launched(self.row, tag, self.t, None)

    @classmethod
    def attach(cls, key: str, rec: dict, watch: Watch, seconds: int, handoff: lambdacloud.Handoff = lambdacloud.HANDOFF) -> "Box":
        """A run the old hub process started, from its record: still going on the server, its token works here again."""
        r = watch.row(int(rec["machine"])) if rec.get("machine") and rec.get("handoff") else None
        keep = (rec["dir"] + ".out") if rec.get("dir") else None
        answered = bool(keep and os.path.exists(keep))
        if not r or not r["instance"] or r["ended"] and not answered:
            raise SSHError("No run recorded.", "bad")
        box = cls.__new__(cls)
        box.server = json.loads(r["server"])
        box.token, box.seconds, box.network, box.gpu = key, int(seconds), False, False
        box.watch, box.handoff, box.api = watch, handoff, Remote(box.server, key, watch.tmp)
        box.iid, box.row, box.dir = r["instance"], r["id"], rec.get("dir") or ""
        box.t = {"id": "ssh", "label": r["label"] or "your server", "per_hour": 0.0}
        box.gone, box.unsure, box.resumed = bool(r["ended"]), False, True
        box.on_ready, box.on_packed, box.ready = None, None, bool(rec.get("ready"))
        box.launched_at, box.ended_at, box.deadline = r["launched"] or r["created"], r["ended"], r["deadline"]
        if not answered and box.api.instance(box.iid)["status"] != "active":
            raise SSHError("The run isn't going on the server any more.", "bad")
        watch.adopt(box.row)
        bundle = box.dir + ".tar" if box.dir and os.path.exists(box.dir + ".tar") else None
        booted = box.ready or time.time() - box.launched_at > lambdacloud.BOOT_SECONDS / 2
        box.tok = handoff.reopen(rec["handoff"], bundle, keep=keep, seen=time.time() if booted else None)
        return box

    def run(self, code: str, seconds: int, stop=None, out=None) -> dict:
        say = out or (lambda _t: None)
        self.handoff.packed(self.tok, self._pack(code))
        if self.on_packed:
            try:
                self.on_packed()
            except Exception:
                pass
        say(f"Starting it on your server ({self.t['label']}).\n")
        t0 = self.launched_at or time.time()
        return self._told(lambda tee: self._follow(seconds, t0 + int(seconds) + lambdacloud.SETUP_SECONDS + lambdacloud.BOOT_SECONDS,
                                                    stop, tee, False), out)

    def follow(self, left: int, stop=None, out=None, sent: int = 0) -> dict:
        return self._told(lambda tee: self._follow(self.seconds, self.deadline, stop, tee, self.ready), out)

    def _told(self, go, out) -> dict:
        """A run that failed before its code started: the server's own last word ("Docker isn't usable by …") is its error."""
        said_, say = [], out or (lambda _t: None)

        def tee(t: str) -> None:
            if t.startswith("[bm] ") and not self.ready:
                said_.append(t[5:].strip())
            say(t)
        r = go(tee)
        r["streamed"] = bool(out)
        if r["exit_code"] not in (0, -15) and not self.ready and not (r.get("stderr") or "").strip() and said_:
            r["stderr"] = clean(said_[-1], hidden(self.token) + [getattr(self, "tok", "")])
        return r

    def said_no_boot(self) -> str:
        return f"Your server didn't start the run in {lambdacloud.BOOT_SECONDS // 60} minutes, so the hub ended it there."

    def said_gone(self, status: str) -> str:
        return "The run stopped on your server before it sent its result back. The server may have restarted."

    def cost(self) -> float:
        return 0.0


# ---------------------------------------------------------------- the addresses the app uses
def mount(app, hub, servers: Servers, busy=lambda key: False, overdue=lambda key: False, now=time.monotonic) -> None:
    """`busy(skey)`: a run is going on that server now (sandbox.Cloud: its watch's open rows, or a run holding it).
    `overdue(skey)`: every run still recorded there is past its deadline, and none holds it."""
    auth = hub.auth
    checks: dict = {}                          # person -> when their last Checks were (one minute's worth)
    lock = threading.Lock()

    def person(me: dict) -> str:
        if me["role"] != "human":
            raise HTTPException(403, "A person's server is theirs: agents never see it.")
        return me["handle"]

    def guard(fn, *a):
        try:
            return fn(*a)
        except SSHError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/cloud/ssh")
    def ssh_state(me: dict = Depends(auth)):
        """Your server: where it is, the public key to paste on it, and what the last Check found. Never the private key."""
        return servers.state(person(me))

    @app.put("/cloud/ssh")
    def ssh_save(body: dict = Body(...), me: dict = Depends(auth)):
        b = body if isinstance(body, dict) else {}
        return guard(servers.save, person(me), b.get("user"), b.get("host"), b.get("port"), busy,
                     b.get("direct") if isinstance(b.get("direct"), bool) else None)

    @app.post("/cloud/ssh/check")
    def ssh_check(me: dict = Depends(auth)):
        """At most CHECKS_A_MINUTE a person: a Check opens a connection from this hub, and mustn't become a port scanner."""
        who, t = person(me), now()
        with lock:
            seen = [x for x in checks.get(who, []) if t - x < 60]
            if len(seen) >= CHECKS_A_MINUTE:
                checks[who] = seen
                raise HTTPException(429, "That's a lot of Checks in a minute. Wait a minute, then press Check again.")
            checks[who] = seen + [t]
        return guard(servers.check, who)

    @app.delete("/cloud/ssh")
    def ssh_remove(me: dict = Depends(auth)):
        """Forget your server (not while a run is going there): the answer has the line to delete on it."""
        return guard(servers.remove, person(me), busy, overdue)
