"""Your own server as a notebook's cloud: the hub's key pasted on it, a Check that pins its identity and says what it
has, and approved runs that start there by themselves over SSH, one at a time, ended there when they end.

Only ssh is a stand-in: it checks the arguments as ssh would see them (nothing may come before `--` but options), the
pinned host key and the key let in, then runs the script it was sent on this computer, in a home folder of the test's.
From there everything is real: the start script, lambdaboot.py against the hub over HTTP, and a stand-in for docker
that records how it was called (test_lambda's)."""
import base64
import hashlib
import json
import os
import secrets
import signal
import socket
import stat
import subprocess
import sys
import threading
import time

import pytest
import uvicorn

from relay import lambdacloud, sshbox
from relay.tests.test_hosted import H, until
from relay.tests.test_hypotheses import board  # noqa: F401  (a fixture)
from relay.tests.test_lambda import FAKE_DOCKER
from relay.tests.test_locked_test_covers_run import lab  # noqa: F401  (a fixture)

HOST = "gpu.example.org"
FAKE_SSH = r'''#!PYTHON
import json, os, shlex, subprocess, sys
cfg = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake-ssh.json")))
args = sys.argv[1:]
with open(cfg["log"], "a") as f:
    f.write(json.dumps(args) + "\n")
takes, opts, flags, i, dest = {"-F", "-i", "-p", "-l", "-o"}, {}, {}, 0, None
while i < len(args):
    a = args[i]
    if a == "--":
        dest, cmd = args[i + 1], args[i + 2:]
        break
    if a in takes:
        if a == "-o":
            k, _, v = args[i + 1].partition("=")
            opts[k] = v
        else:
            flags[a] = args[i + 1]
        i += 2
        continue
    if a == "-T":
        i += 1
        continue
    print(f"fake ssh: {a!r} isn't an option it was meant to get", file=sys.stderr)     # an address taken as an option
    sys.exit(254)
if dest is None or len(cmd) != 1 or not cmd[0].startswith("env -i PATH=") or not cmd[0].endswith(" bash --noprofile --norc -s") \
        or flags.get("-F") != "/dev/null" or opts.get("BatchMode") != "yes":
    print("fake ssh: not called as the hub calls it", file=sys.stderr)
    sys.exit(254)
port = int(flags.get("-p", "22"))
alias = opts.get("HostKeyAlias")                           # the name the pin is under; dest is the address it resolved to
srv = cfg["servers"].get(alias)
if not srv or srv.get("down") or dest != srv["ip"]:
    print(f"ssh: connect to host {dest} port {port}: Operation timed out", file=sys.stderr)
    sys.exit(255)
if srv.get("refused"):
    print(f"ssh: connect to host {dest} port {port}: Connection refused", file=sys.stderr)
    sys.exit(255)
entry = alias
kh = opts["UserKnownHostsFile"]
known = [x.split() for x in open(kh).read().splitlines() if x.strip()]
mine = [x for x in known if x[0] == entry]
typ, blob = srv["hostkey"].split()[:2]
if mine and not any(x[1:3] == [typ, blob] for x in mine):
    print("@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
          "The fingerprint for the ED25519 key sent by the remote host is\n" + srv["fp"] + ".\nHost key verification failed.", file=sys.stderr)
    sys.exit(255)
if not mine:
    if opts.get("StrictHostKeyChecking") != "accept-new":
        print(f"No ED25519 host key is known for {dest} and you have requested strict checking.\nHost key verification failed.", file=sys.stderr)
        sys.exit(255)
    with open(kh, "a") as f:
        f.write(f"{entry} {typ} {blob}\n")
key = flags["-i"]
if os.stat(key).st_mode & 0o077:
    print("WARNING: UNPROTECTED PRIVATE KEY FILE!", file=sys.stderr)
    sys.exit(255)
from cryptography.hazmat.primitives import serialization
pub = serialization.load_ssh_private_key(open(key, "rb").read(), None).public_key().public_bytes(
    serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode().split()[:2]
ak = os.path.join(srv["home"], ".ssh", "authorized_keys")
lines = [x.split() for x in open(ak).read().splitlines()] if os.path.exists(ak) else []
let_in = [x for x in lines if x[:2] == pub or x[1:3] == pub]
if not let_in or flags.get("-l") != srv["user"]:
    print(f"{flags.get('-l')}@{dest}: Permission denied (publickey).", file=sys.stderr)
    sys.exit(255)
if let_in[0][:2] != pub and "no-pty" in let_in[0][0].split(",") and "-T" not in args:      # the key may never get a terminal
    print("PTY allocation request failed on channel 0", file=sys.stderr)
    sys.exit(1)
env = {"PATH": "/usr/bin:/bin", "HOME": srv["home"], "USER": srv["user"], "LOGNAME": srv["user"]}
plumbing = {"FAKE_DOCKER_LOG": cfg["docker_log"], **srv.get("env", {})}       # the stand-ins' own settings, through env -i
line = cmd[0].replace("env -i ", "env -i " + " ".join(f"{k}={shlex.quote(v)}" for k, v in plumbing.items()) + " ", 1)
sys.exit(subprocess.run(["bash", "-c", line], env=env, cwd=srv["home"]).returncode)
'''
DOCKER = '''#!/bin/sh
if [ "$1" = info ] && [ -n "$FAKE_DOCKER_DENY" ]; then
  echo "permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock" >&2; exit 1
fi
exec PYTHON DOCKERPY "$@"
'''
NVIDIA = '#!/bin/sh\n[ -n "$FAKE_GPUS" ] || exit 9\nprintf "%s\\n" "$FAKE_GPUS"\n'


def host_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    line = Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(base64.b64decode(line.split()[1])).digest()).decode().rstrip("=")
    return line, fp


class Fake:
    """The stand-in server (or servers): their homes, what ssh was called with, and how they answer."""
    def __init__(self, tmp):
        self.dir, self.cfg_path = str(tmp), os.path.join(str(tmp), "fake-ssh.json")
        os.makedirs(self.dir)
        self.ssh = os.path.join(self.dir, "ssh")
        open(self.ssh, "w").write(FAKE_SSH.replace("PYTHON", sys.executable))
        os.chmod(self.ssh, 0o755)
        self.bin = os.path.join(self.dir, "srvbin")
        os.makedirs(self.bin)
        dpy = os.path.join(self.dir, "docker.py")
        open(dpy, "w").write(FAKE_DOCKER.replace("#!/usr/bin/env python3", f"#!{sys.executable}"))
        for name, text in (("docker", DOCKER.replace("PYTHON", sys.executable).replace("DOCKERPY", dpy)), ("nvidia-smi", NVIDIA),
                           ("id", '#!/bin/sh\necho "$USER"\n')):           # the login user it plays
            p = os.path.join(self.bin, name)
            open(p, "w").write(text)
            os.chmod(p, 0o755)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.cfg = {"log": os.path.join(self.dir, "ssh.log"), "docker_log": os.path.join(self.dir, "docker.log"), "servers": {}}
        self.dns = {}
        self.add(HOST)

    def add(self, host, user="ubuntu", **env):
        home = os.path.join(self.dir, "home-" + host)
        os.makedirs(home, exist_ok=True)
        line, fp = host_key()
        ip = f"54.0.0.{len(self.cfg['servers']) + 7}"          # what the name resolves to (the fake's DNS): public
        self.dns[host] = [ip]
        self.cfg["servers"][host] = {"home": home, "bin": self.bin, "user": user, "hostkey": line, "fp": fp, "ip": ip,
                                     "env": {"FAKE_GPUS": "NVIDIA A10", **env}}
        self.save()
        return home

    def set(self, host=HOST, **kw):
        env = kw.pop("env", None)
        self.cfg["servers"][host].update(kw)
        if env is not None:
            self.cfg["servers"][host]["env"].update(env)
        self.save()

    def save(self):
        json.dump(self.cfg, open(self.cfg_path, "w"))

    def home(self, host=HOST):
        return self.cfg["servers"][host]["home"]

    def paste(self, line, host=HOST):
        """The line the app shows, run on the server as its user would."""
        subprocess.run(["bash", "-c", line], env={"HOME": self.home(host), "PATH": os.environ["PATH"]}, check=True)

    def getaddrinfo(self, host, port):
        if host not in self.dns:
            raise OSError("Name or service not known")
        return list(self.dns[host])

    def calls(self):
        return [json.loads(x) for x in open(self.cfg["log"])] if os.path.exists(self.cfg["log"]) else []

    def docker(self):
        p = self.cfg["docker_log"]
        return [json.loads(x) for x in open(p)] if os.path.exists(p) else []

    def runs(self, host=HOST):
        d = os.path.join(self.home(host), ".bm", "runs")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []


@pytest.fixture
def own(board, monkeypatch, tmp_path):
    c, app, kobby, labx = board
    fake = Fake(tmp_path / "srv")
    SERVERS[:] = [fake.dir]
    monkeypatch.setattr(sshbox, "SSH_BIN", fake.ssh)
    monkeypatch.setattr(sshbox, "getaddrinfo", fake.getaddrinfo)
    monkeypatch.setattr(sshbox, "WAIT_EVERY", 0.2)
    monkeypatch.setattr(sshbox, "SERVER_PATH", fake.bin + ":/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.setattr(lambdacloud, "POLL", 0.2)
    tokens = []
    real_open = lambdacloud.HANDOFF.open
    monkeypatch.setattr(lambdacloud.HANDOFF, "open", lambda *a, **k: tokens.append(real_open(*a, **k)) or tokens[-1])
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    until(lambda: server.started, 10)
    app.state.cloud.hf_hub_url = f"http://127.0.0.1:{port}"
    fake.tokens = tokens
    yield c, app, kobby, labx, fake
    server.should_exit = True
    for name in fake.cfg["servers"]:
        for tag in fake.runs(name):
            kill_run(os.path.join(fake.home(name), ".bm", "runs", tag))


def kill_run(d):
    try:
        os.killpg(int(open(os.path.join(d, "pid")).read()), signal.SIGKILL)
    except (OSError, ValueError):
        pass


def ready(c, kobby, fake, labx=None):
    """Add the server, paste the line on it, press Check; with a notebook, send its runs there."""
    st = c.get("/cloud/ssh", headers=H(kobby)).json()
    fake.paste(st["paste"])
    assert c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST, "port": 22}).status_code == 200
    r = c.post("/cloud/ssh/check", headers=H(kobby))
    assert r.status_code == 200, r.text
    if labx:
        lab = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runs_on": ["cloud"], "cloud_spec": {"provider": "ssh"}})
        assert lab.status_code == 200, lab.text
    return r.json()


def propose(c, kobby, labx, code, **kw):
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "On my server", "minutes": 2, "code": code, **kw}).json()
    assert c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={}).status_code == 200
    return x


SERVERS = []                    # the fake servers' folders: their boots' own logs, said when a wait times out


def seen(fn, wait, c=None, kobby=None, eid=None):
    """until(), and on a time-out what the server's boot wrote (boot.log) and the run's log, so CI says why."""
    try:
        return until(fn, wait)
    except AssertionError:
        import glob
        logs = "".join(f"\n--- {f}\n" + open(f, errors="replace").read()[-3000:]
                       for d in SERVERS for f in glob.glob(os.path.join(d, "**", "boot.log"), recursive=True))
        run = c.get(f"/experiments/{eid}", headers=H(kobby)).json() if c else {}
        raise AssertionError(f"timed out; run {run.get('status')}: {(run.get('log') or '')[-2000:]}{logs or ' (no boot.log)'}") from None


def ended(c, kobby, eid, wait=60):
    return seen(lambda: (lambda e: e if e["status"] not in ("approved", "running") else None)(
        c.get(f"/experiments/{eid}", headers=H(kobby)).json()), wait, c, kobby, eid)


def private(app):
    k = app.state.cloud.ssh.key("kobby")
    return [k] + [x for x in base64.b64decode(k).decode().splitlines() if len(x) >= 16 and not x.startswith("-----")]


def rows(app):
    with app.state.store.ro() as cx:
        return [dict(r) for r in cx.execute("SELECT * FROM ssh_runs ORDER BY id")]


# ---------------------------------------------------------------- adding the server
def test_the_key_is_made_once_and_a_check_pins_the_server_and_says_what_it_has(own):
    c, app, kobby, labx, fake = own
    st = c.get("/cloud/ssh", headers=H(kobby)).json()
    assert st["public_key"].startswith("ssh-ed25519 ") and st["server"] is None and not st["ready"]
    assert st["entry"] == f"no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty {st['public_key']} bouncingmoon"
    assert st["paste"] == f"mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo '{st['entry']}' >> ~/.ssh/authorized_keys"
    assert c.get("/cloud/ssh", headers=H(kobby)).json()["public_key"] == st["public_key"]          # made once
    no = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"cloud_spec": {"provider": "ssh"}})
    assert no.status_code == 400 and "press Check first" in no.text
    c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST})                   # the port is 22 unless said
    denied = c.post("/cloud/ssh/check", headers=H(kobby))
    assert denied.status_code == 400 and "didn't let BouncingMoon in as ubuntu" in denied.text      # the line isn't pasted yet
    fake.paste(st["paste"])
    got = c.post("/cloud/ssh/check", headers=H(kobby)).json()
    assert got["ready"] and got["fingerprint"] == fake.cfg["servers"][HOST]["fp"] and got["server"] == {"user": "ubuntu", "host": HOST, "port": 22}
    said = {r["name"]: r for r in got["rows"]}
    assert said["Python"]["state"] == "ok" and said["Python"]["value"].startswith("Python 3.")
    assert said["Docker"] == {"name": "Docker", "value": "Usable by ubuntu without sudo", "state": "ok"}
    assert said["GPUs"]["value"] == "NVIDIA A10" and said["GPUs"]["state"] == "ok"
    assert "GB in ubuntu's home folder" in said["Free space"]["value"]
    assert c.get("/cloud", headers=H(kobby)).json()["has_ssh_server"]
    lab = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runs_on": ["cloud"], "cloud_spec": {"provider": "ssh"}}).json()
    assert lab["cloud_spec"]["provider"] == "ssh"
    view = c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()
    assert view["runtime"]["provider"] == "Your server" and view["runtime"]["ready"] and view["runtime"]["gpu"] == "NVIDIA A10"
    with app.state.store.ro() as cx:
        card = app.state.labs.capabilities(cx, cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone())
    assert "the head's own server, over SSH (NVIDIA A10)" in card and "One run at a time" in card
    # an agent never sees it; the private half is in no answer
    bot = c.post("/agents", headers=H(kobby), json={"handle": "my-codex"}).json()["token"]
    for call in (c.get("/cloud/ssh", headers=H(bot)), c.post("/cloud/ssh/check", headers=H(bot)),
                 c.put("/cloud/ssh", headers=H(bot), json={"user": "ubuntu", "host": HOST})):
        assert call.status_code == 403
    whole = "".join(c.get(u, headers=H(kobby)).text for u in ("/cloud/ssh", "/cloud", "/me/keys", f"/labs/{labx['id']}"))
    assert not any(p in whole for p in private(app))


def test_the_address_user_and_port_cant_smuggle_an_ssh_option(own):
    c, app, kobby, labx, fake = own
    bad = [{"user": "ubuntu", "host": "-oProxyCommand=touch /tmp/pwned"}, {"user": "ubuntu", "host": "-oProxyCommand=sh"},
           {"user": "-oProxyCommand=sh", "host": HOST}, {"user": "ubuntu -o", "host": HOST}, {"user": "root;id", "host": HOST},
{"user": "ubuntu", "host": "gpu.example.org -oProxyCommand=sh"},
           {"user": "ubuntu", "host": "a b"}, {"user": "ubuntu", "host": "ssh://gpu.example.org"}, {"user": "ubuntu", "host": "127.0.0.1"},
           {"user": "ubuntu", "host": "169.254.169.254"}, {"user": "ubuntu", "host": "localhost"}, {"user": "ubuntu", "host": "::1"},
           {"user": "ubuntu", "host": "fe80::1%eth0"}, {"user": "ubuntu", "host": "1.2.3"}, {"user": "ubuntu", "host": ""},
           {"user": "ubuntu", "host": "10.0.0.5"}, {"user": "ubuntu", "host": "192.168.1.2"}, {"user": "ubuntu", "host": "100.64.0.1"},
           {"user": "ubuntu", "host": "203.0.113.7"}, {"user": "ubuntu", "host": "fd00:ec2::254"}, {"user": "ubuntu", "host": "::ffff:10.0.0.5"},
           {"user": "ubuntu", "host": HOST, "port": 0}, {"user": "ubuntu", "host": HOST, "port": 70000},
           {"user": "ubuntu", "host": HOST, "port": "22 -oProxyCommand=sh"}, {"user": "ubuntu", "host": HOST, "port": [22]}]
    for b in bad:
        r = c.put("/cloud/ssh", headers=H(kobby), json=b)
        assert r.status_code == 400, (b, r.text)
    for host in ("54.0.0.7", "2600:1f18::7", "[2600:1f18::7]", "gpu-1.lab.example.org", "Box.Example.Org."):
        assert c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": host, "port": "2222"}).status_code == 200, host
    # however it was stored, the address goes after "--" and the user after -l: never where ssh reads options
    argv = sshbox.argv_of({"user": "ubuntu", "host": HOST, "port": 22}, "/k", "/kh", False, "54.0.0.7")
    assert argv[argv.index("--") + 1] == "54.0.0.7" and argv[-1].endswith("bash --noprofile --norc -s") and argv[argv.index("-l") + 1] == "ubuntu"
    assert argv[-1].startswith("env -i PATH=")                                       # no rc file, no inherited environment
    assert f"HostKeyAlias={HOST}" in argv
    assert "StrictHostKeyChecking=yes" in argv and "IdentitiesOnly=yes" in argv and "-F" in argv
    with pytest.raises(sshbox.SSHError):
        sshbox.argv_of({"user": "ubuntu", "host": "-oProxyCommand=sh", "port": 22}, "/k", "/kh", False, "54.0.0.7")
    with pytest.raises(sshbox.SSHError):
        sshbox.argv_of({"user": "ubuntu", "host": HOST, "port": 22}, "/k", "/kh", False, "10.0.0.5")
    assert not any(a.startswith("-oProxy") for call in fake.calls() for a in call)


def test_an_unreachable_server_is_said_plainly_and_the_run_fails_there(own):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    fake.set(down=True)
    r = c.post("/cloud/ssh/check", headers=H(kobby))
    assert r.status_code == 400 and f"Couldn't reach {HOST} on port 22" in r.text
    e = ended(c, kobby, propose(c, kobby, labx, "print('hi')")["id"])
    assert e["status"] == "failed" and f"Couldn't reach {HOST} on port 22" in e["error"], e
    assert "Modal" not in (e.get("log") or "") and not [a for a in fake.docker() if a[0] != "info"]   # nowhere else: it never ran
    assert all(r["ended"] for r in rows(app)) and not app.state.cloud.ssh_watch.live


# ---------------------------------------------------------------- runs
def test_an_approved_run_starts_there_by_itself_comes_back_and_is_ended_there(own, capfd):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    with app.state.store.tx() as cx:                                                 # what Check reads from /proc/meminfo on Linux
        cx.execute("UPDATE ssh_servers SET facts=json_set(facts, '$.mem_mb', 16000) WHERE owner='kobby'")
    code = ("import os\nos.makedirs('out', exist_ok=True)\nopen('out/result.txt', 'w').write('hello from my server')\n"
            "print('METRIC name=ece value=0.5 seed=0 arm=x')\n")
    e = ended(c, kobby, propose(c, kobby, labx, code, preset="pytorch-gpu")["id"])
    assert e["status"] == "done", (e["error"], e["log"])
    assert "METRIC name=ece value=0.5" in e["log"] and "Your server: NVIDIA A10, no internet" in e["log"]
    assert "It was on your server for" in e["log"] and "It's ended there." in e["log"]
    files = [f for f in c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"] if f["name"] == "result.txt"]
    assert files                                                                    # out/ came back to the lab
    m = e["machine"]
    assert m["provider"] == "ssh" and m["cost"] == 0.0 and m["per_hour"] == 0.0 and m["ended"] and m["ready"]
    r = rows(app)[-1]
    tag = f"{app.state.cloud.ssh_watch.hub_id}-{r['id']}"
    assert r["ended"] and r["instance"] == tag and r["why"] == "Ended by its run." and not app.state.cloud.ssh_watch.live
    calls = fake.docker()
    code_run = next(a for a in calls if a[:1] == ["run"] and f"bm-run-{tag}" in a)
    assert code_run[code_run.index("--network") + 1] == "none" and "--gpus" in code_run
    pkgs_run = next(a for a in calls if a[:1] == ["run"] and f"bm-pkgs-{tag}" in a)
    for argv in (code_run, pkgs_run):                                               # not root, no capabilities, a memory cap
        assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}" and "HOME=/tmp" in argv and "USER=bm" in argv and "LOGNAME=bm" in argv
        assert argv[argv.index("--cap-drop") + 1] == "ALL" and argv[argv.index("--security-opt") + 1] == "no-new-privileges"
        assert argv[argv.index("--memory") + 1] == "14400m"
    assert ["kill", f"bm-run-{tag}", f"bm-pkgs-{tag}"] in calls                   # ended there by name
    assert tag not in fake.runs()                                                   # and its folder is gone
    # the run token went on stdin only: never in ssh's arguments; the private key is in no answer, log or output
    argv = " ".join(" ".join(a) for a in fake.calls())
    assert fake.tokens and not any(t in argv for t in fake.tokens) and "BM_RUN" not in argv
    for call in fake.calls():                                                       # to the address it resolved to, pinned by name
        assert call[call.index("--") + 1] == fake.dns[HOST][0] and f"HostKeyAlias={HOST}" in call and call[-1] == sshbox.remote_command()
        key_file = call[call.index("-i") + 1]
        assert key_file.startswith(app.state.cloud.ssh.tmp + os.sep) and not os.path.exists(key_file)     # the hub's folder, gone after
    assert os.listdir(app.state.cloud.ssh.tmp) == [] and stat.S_IMODE(os.stat(app.state.cloud.ssh.tmp).st_mode) == 0o700
    out, err = capfd.readouterr()
    whole = json.dumps(e) + out + err + open(fake.cfg["docker_log"]).read() + c.get("/cloud/ssh", headers=H(kobby)).text
    assert not any(p in whole for p in private(app))


def test_stop_ends_the_run_on_the_server(own):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    x = propose(c, kobby, labx, "import os, time\nprint('pid', os.getpid(), flush=True)\ntime.sleep(60)")
    got = until(lambda: (lambda l: l if "pid " in l else None)(c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["log"]), 40)
    pid = int(got.split("pid ")[1].split()[0])
    c.post(f"/experiments/{x['id']}/stop", headers=H(kobby))
    e = ended(c, kobby, x["id"], 30)
    assert e["status"] == "stopped", e

    def dead():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False
    until(dead, 10)
    assert not fake.runs() and all(r["ended"] for r in rows(app))
    rec = rows(app)[-1]
    sshbox.Remote(json.loads(rec["server"]), app.state.cloud.ssh.key("kobby"), app.state.cloud.ssh.tmp).terminate([rec["instance"]])   # again: nothing to do


def test_one_run_at_a_time_a_second_waits_and_says_so(own):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    a = propose(c, kobby, labx, "import time\nprint('first', flush=True)\ntime.sleep(3)\nprint('first done')")
    until(lambda: "first" in c.get(f"/experiments/{a['id']}", headers=H(kobby)).json()["log"], 40)
    b = propose(c, kobby, labx, "print('second')")
    waiting = until(lambda: (lambda e: e if "Waiting for your server: another run is on it." in e["log"] else None)(
        c.get(f"/experiments/{b['id']}", headers=H(kobby)).json()), 10)
    assert waiting["status"] == "approved"                                          # it hasn't started: no minutes go by
    ea, eb = ended(c, kobby, a["id"]), ended(c, kobby, b["id"])
    assert ea["status"] == "done" and eb["status"] == "done", (ea["error"], eb["error"])
    with app.state.store.ro() as cx:
        fa, sb = cx.execute("SELECT finished FROM experiments WHERE id=?", (a["id"],)).fetchone()[0], \
            cx.execute("SELECT started FROM experiments WHERE id=?", (b["id"],)).fetchone()[0]
    assert sb >= fa - 1 and "second" in eb["log"]
    rs = rows(app)
    assert len(rs) == 2 and rs[1]["launched"] >= rs[0]["ended"]                       # never two on it at once


def test_a_changed_host_key_is_refused_until_check_trusts_the_new_one(own):
    c, app, kobby, labx, fake = own
    first = ready(c, kobby, fake, labx)["fingerprint"]
    line, fp = host_key()
    fake.set(hostkey=line, fp=fp)                                                   # reinstalled, or not the same server
    e = ended(c, kobby, propose(c, kobby, labx, "print(1)")["id"])
    assert e["status"] == "failed" and sshbox.CHANGED in e["error"], e
    st = c.get("/cloud/ssh", headers=H(kobby)).json()
    assert st["changed"] and st["changed_to"] == fp and not st["ready"] and st["fingerprint"] == first
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Meanwhile", "minutes": 2, "code": "print(2)"}).json()
    no = c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    assert no.status_code == 400 and "Your server isn't ready: open Where code runs and press Check." in no.text   # nothing goes to it meanwhile
    got = c.post("/cloud/ssh/check", headers=H(kobby)).json()                         # Check again: the new one is trusted
    assert got["ready"] and got["fingerprint"] == fp and not got["changed"]
    e = ended(c, kobby, propose(c, kobby, labx, "print(3)")["id"])
    assert e["status"] == "done", e["error"]


def test_docker_the_user_cant_use_is_said_in_words_its_admin_can_act_on(own):
    c, app, kobby, labx, fake = own
    fake.set(env={"FAKE_DOCKER_DENY": "1"})
    st = ready(c, kobby, fake)
    said = {r["name"]: r for r in st["rows"]}
    assert said["Docker"]["state"] == "bad" and said["Docker"]["value"] == ("Docker isn't open to ubuntu. Ask the server's admin to add "
                                                                             "you to the docker group, or run without Docker.")
    assert not st["ready"] and c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"cloud_spec": {"provider": "ssh"}}).status_code == 400
    fake.set(env={"FAKE_DOCKER_DENY": ""})
    ready(c, kobby, fake, labx)
    fake.set(env={"FAKE_DOCKER_DENY": "1"})                                         # taken away after the Check
    e = ended(c, kobby, propose(c, kobby, labx, "print(1)")["id"])
    assert e["status"] == "failed" and "Docker isn't usable by ubuntu on this server: ask its admin to add you to the docker group" in e["error"], e
    assert not any(a[:1] == ["run"] for a in fake.docker()) and not fake.runs()       # nothing installed, nothing ran
    # no Docker at all, or one that can't reach the GPU: said too, and nothing is installed
    from relay import lambdaboot
    words = []
    ship = type("Ship", (), {"say": lambda self, t: words.append(t)})()
    x = lambdaboot.env_of({"BM_HUB": "h", "BM_RUN": "t", "BM_SECONDS": "1", "BM_IMAGE": "i", "BM_GPU": "1", "BM_NO_INSTALL": "1"})
    assert not lambdaboot.docker_ready({**x, "docker": os.path.join(fake.dir, "no-docker-here")}, ship)
    assert "Docker isn't installed on this server: ask its admin to install it." in words[-1]
    nogpu = os.path.join(fake.dir, "docker-nogpu")
    open(nogpu, "w").write("#!/bin/sh\necho 'Runtimes: runc'\n")
    os.chmod(nogpu, 0o755)
    assert not lambdaboot.docker_ready({**x, "docker": nogpu}, ship)
    assert "can't reach the GPU: ask its admin to install NVIDIA's container toolkit" in words[-1]
    assert lambdaboot.docker_ready({**x, "docker": nogpu, "gpu": False}, ship)
    assert not any("install" in w and "ing" in w.split()[1] for w in words)        # never "installing Docker"


def test_a_run_going_when_the_hub_restarts_is_reached_again_and_comes_back(own, monkeypatch):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    cloud, watch = app.state.cloud, app.state.cloud.ssh_watch
    hub = app.state.experiments.hub
    real_hook = hub.on_cloud_run
    hub.on_cloud_run = lambda eid: None                          # the old process: set up by hand below
    code = ("import os, time\nprint('one', flush=True)\ntime.sleep(4)\nprint('two', flush=True)\n"
            "os.makedirs('out', exist_ok=True)\nopen('out/r.txt', 'w').write('kept')\n")
    x = propose(c, kobby, labx, code)
    box = cloud.SSHBox(cloud.ssh.key("kobby"), seconds=120, server=cloud.ssh.server("kobby"), hub_url=cloud.hf_hub_url, watch=watch,
                       owner="kobby", experiment=x["id"], workdir=cloud.hf_dir())
    box.handoff.packed(box.tok, box._pack(code))
    rec = box.record()
    spec = {"provider": "ssh", "label": box.t["label"], "per_hour": 0.0, "ready": False, **rec}
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET status='running', runner='cloud', started=?, spec=? WHERE id=?",
                   (time.time(), json.dumps(spec), x["id"]))
    lambdacloud.HANDOFF.runs.clear()                            # the old process's memory
    watch.live.clear()
    monkeypatch.setattr(lambdacloud, "WATCH_EVERY", 0.2)
    hub.on_cloud_run = real_hook
    cloud.restarted()
    e = ended(c, kobby, x["id"])
    assert e["status"] == "done", (e["error"], e["log"])
    assert "reached your server again" in e["log"] and "two" in e["log"] and len(e["outputs"]) == 1
    r = next(r for r in rows(app) if r["id"] == box.row)
    assert r["ended"] and r["why"] == "Ended by its run." and not watch.live and not fake.runs()


def test_the_watchdog_ends_what_no_live_run_holds_on_the_server_and_leaves_other_hubs_alone(own):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    cloud, watch = app.state.cloud, app.state.cloud.ssh_watch
    server, key = cloud.ssh.server("kobby"), cloud.ssh.key("kobby")
    remote = sshbox.Remote(server, key, cloud.ssh.tmp)

    def start(tag):                                               # a run's folder and its process, as the start script leaves them
        remote.call(f'd="$HOME/{sshbox.RUNS}/{tag}"; mkdir -p "$d"\n'
                    f'nohup python3 -c \'import os, time; os.setsid(); time.sleep(120)\' </dev/null >/dev/null 2>&1 &\necho $! > "$d/pid"\n')
        return int(open(os.path.join(fake.home(), sshbox.RUNS, tag, "pid")).read())

    def alive(pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
    live_row = watch.begin("kobby", server, None, 3600)            # a run going now in this process: left alone
    watch.launched(live_row, watch.tag(live_row), {"id": "ssh", "label": "x", "per_hour": 0.0}, None)
    old_row = watch.begin("kobby", server, None, 3600)             # one the old process left (a restart): ended
    watch.launched(old_row, watch.tag(old_row), {"id": "ssh", "label": "x", "per_hour": 0.0}, None)
    watch.release(old_row)
    late_row = watch.begin("kobby", server, None, -1)              # past its deadline: ended though its run is live
    watch.launched(late_row, watch.tag(late_row), {"id": "ssh", "label": "x", "per_hour": 0.0}, None)
    pids = {t: start(t) for t in (watch.tag(live_row), watch.tag(old_row), watch.tag(late_row), f"{watch.hub_id}-9999", "otherhub-1")}
    assert watch.sweep() == 2
    until(lambda: not alive(pids[watch.tag(old_row)]) and not alive(pids[watch.tag(late_row)]) and not alive(pids[f"{watch.hub_id}-9999"]), 10)
    assert alive(pids[watch.tag(live_row)]) and alive(pids["otherhub-1"])
    assert fake.runs() == sorted([watch.tag(live_row), "otherhub-1"])
    by = {r["id"]: r for r in rows(app)}
    assert by[old_row]["why"] == "Ended by the watchdog: no live run." and by[late_row]["why"] == "Ended by the watchdog: past its deadline."
    assert not by[live_row]["ended"]
    # a waiting run waits while the server has a run on it
    assert watch.busy(sshbox.skey(server))
    watch.release(live_row)
    watch.sweep()
    assert not watch.busy(sshbox.skey(server)) and fake.runs() == ["otherhub-1"]
    kill_run(os.path.join(fake.home(), sshbox.RUNS, "otherhub-1"))


def test_the_start_script_carries_the_token_on_stdin_and_installs_nothing():
    s = sshbox.start_script("ab12cd34-7", {"BM_HUB": "https://hub.example", "BM_RUN": "tok-123", "BM_IMAGE": "img:1"})
    assert "BM_NO_INSTALL=1" in s and "BM_TAG=ab12cd34-7" in s and "export BM_RUN='tok-123'" in s
    assert "/opt/bm" in s and '$HOME/.bm/runs/ab12cd34-7' in s                    # the default stays Lambda's; this run's is set first
    assert "get.docker.com" not in s and "apt-get" not in s
    with pytest.raises(AssertionError):
        sshbox.start_script("x; rm -rf ~", {"BM_IMAGE": "img"})
    with pytest.raises(AssertionError):
        sshbox.start_script("ab12cd34-7", {"BM_IMAGE": "img; rm -rf ~"})        # written in the run's folder for bm_end
    from relay import lambdaboot
    x = lambdaboot.env_of({"BM_HUB": "h", "BM_RUN": "t", "BM_SECONDS": "5", "BM_IMAGE": "img", "BM_TAG": "ab12cd34-7", "BM_NO_INSTALL": "1"})
    assert x["no_install"] and "bm-run-ab12cd34-7" in lambdaboot.run_argv(x, "/w", "/p")
    assert "bm-run" in lambdaboot.run_argv({**x, "tag": ""}, "/w", "/p")             # Lambda's machines keep their names
    k, pub = sshbox.make_key()
    assert pub.startswith("ssh-ed25519 ") and "PRIVATE KEY" in base64.b64decode(k).decode()
    assert sshbox.clean(f"oops {base64.b64decode(k).decode()} and {k}", sshbox.hidden(k)).count("[key]") >= 2
    assert k not in sshbox.clean(f"x {k}", sshbox.hidden(k))


def test_a_name_that_points_inside_a_network_is_refused_before_ssh_and_a_rebind_changes_nothing(own):
    c, app, kobby, labx, fake = own
    st = c.get("/cloud/ssh", headers=H(kobby)).json()
    fake.paste(st["paste"])
    c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST})
    for inside in (["10.0.0.5"], ["127.0.0.1"], ["169.254.169.254"], ["54.0.0.7", "192.168.1.9"], ["fd00:ec2::254"]):
        fake.dns[HOST] = inside
        n = len(fake.calls())
        r = c.post("/cloud/ssh/check", headers=H(kobby))
        bad = next(a for a in inside if not sshbox.public(a))
        assert r.status_code == 400 and f"{HOST} points to {bad}, which isn't an address on the public internet" in r.text, (inside, r.text)
        assert len(fake.calls()) == n                                               # ssh was never called
    fake.dns[HOST] = [fake.cfg["servers"][HOST]["ip"]]
    nowhere = c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": "nowhere.example.org"})
    assert nowhere.status_code == 200 and "Couldn't reach nowhere.example.org on port 22 over SSH" in c.post("/cloud/ssh/check", headers=H(kobby)).text
    c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST})
    assert c.post("/cloud/ssh/check", headers=H(kobby)).json()["ready"]
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runs_on": ["cloud"], "cloud_spec": {"provider": "ssh"}})
    fake.dns[HOST] = ["10.1.2.3"]                                                  # the name moves inside after the Check
    e = ended(c, kobby, propose(c, kobby, labx, "print(1)")["id"])
    assert e["status"] == "failed" and f"{HOST} points to 10.1.2.3" in e["error"], e
    assert not any("10.1.2.3" in a for call in fake.calls() for a in call)


def test_the_key_folder_is_the_hubs_own_and_emptied_when_the_hub_starts(own):
    c, app, kobby, labx, fake = own
    d = app.state.cloud.ssh.tmp
    assert d.startswith(app.state.store.dir) and stat.S_IMODE(os.stat(d).st_mode) == 0o700
    open(os.path.join(d, "left-by-a-crash"), "w").write("x")
    again = sshbox.Servers(app.state.store, time.time, app.state.cloud.ssh.vault)          # the hub starting again
    assert again.tmp == d and os.listdir(d) == []


def test_a_server_is_removed_only_when_no_run_is_on_it_and_the_line_to_delete_is_given(own):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    entry = c.get("/cloud/ssh", headers=H(kobby)).json()["entry"]
    x = propose(c, kobby, labx, "import time\nprint('going', flush=True)\ntime.sleep(30)")
    until(lambda: "going" in c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["log"], 40)
    no = c.delete("/cloud/ssh", headers=H(kobby))
    assert no.status_code == 400 and "A run is going on this server. Stop it or let it end, then remove the server." in no.text
    c.post(f"/experiments/{x['id']}/stop", headers=H(kobby))
    ended(c, kobby, x["id"], 30)
    gone = c.delete("/cloud/ssh", headers=H(kobby))
    assert gone.status_code == 200, gone.text
    got = gone.json()
    assert got["server"] is None and got["fingerprint"] is None and not got["rows"] and not got["ready"]
    assert got["removed"] == {"host": HOST, "user": "ubuntu", "entry": entry, "notice": None}
    assert not c.get("/cloud", headers=H(kobby)).json()["has_ssh_server"]
    assert not c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["runtime"]["ready"]
    assert c.delete("/cloud/ssh", headers=H(kobby)).status_code == 400              # nothing left to remove
    bot = c.post("/agents", headers=H(kobby), json={"handle": "my-codex"}).json()["token"]
    assert c.delete("/cloud/ssh", headers=H(bot)).status_code == 403
    # added again: the same key (the line on the server still works) and a fresh pin
    assert c.get("/cloud/ssh", headers=H(kobby)).json()["entry"] == entry
    c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST})
    assert c.post("/cloud/ssh/check", headers=H(kobby)).json()["ready"]


# ---------------------------------------------------------------- what the review found
def test_a_run_folder_a_run_left_unremovable_is_cleaned_by_a_throwaway_container(own):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    remote = sshbox.Remote(app.state.cloud.ssh.server("kobby"), app.state.cloud.ssh.key("kobby"), app.state.cloud.ssh.tmp)
    tag = f"{app.state.cloud.ssh_watch.hub_id}-77"
    d = os.path.join(fake.home(), sshbox.RUNS, tag)
    os.makedirs(os.path.join(d, "work", "stuck"))
    open(os.path.join(d, "work", "stuck", "f"), "w").write("x")
    open(os.path.join(d, "image"), "w").write("python:3.12-slim\n")
    os.chmod(os.path.join(d, "work", "stuck"), 0o500)                # as a root-owned folder is to the login user
    try:
        remote.terminate([tag])
        assert ["run", "--rm", "--network", "none", "-v", f"{d}:/d", "python:3.12-slim", "rm", "-rf", "/d/work", "/d/pkgs"] in fake.docker()
    finally:
        os.chmod(os.path.join(d, "work", "stuck"), 0o700)
    remote.terminate([tag])
    assert tag not in fake.runs()
    assert sshbox.facts_of("mem_kb=16384000\n")["mem_mb"] == 16000 and sshbox.facts_of("mem_kb=\n")["mem_mb"] is None


def test_a_server_gone_for_good_closes_its_runs_after_a_grace_and_nothing_waits_for_ever(own, monkeypatch):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    cloud, watch = app.state.cloud, app.state.cloud.ssh_watch
    server = cloud.ssh.server("kobby")
    k = sshbox.skey(server)
    late = watch.begin("kobby", server, None, -1)                   # past its deadline, on a server that's gone
    watch.release(late)
    fake.set(down=True)
    watch.sweep()
    assert watch.busy(k) and not rows(app)[-1]["ended"]              # tried again next round, for a while
    # meanwhile a run waits for the server, up to WAIT_MAX, then ends in words
    monkeypatch.setattr(sshbox, "WAIT_MAX", 1)
    fake.set(down=False)
    e = ended(c, kobby, propose(c, kobby, labx, "print(1)")["id"], 30)
    assert e["status"] == "failed" and "It waited 1 minute for your server and another run was still on it" in e["error"], e
    # Remove goes ahead when all that's left is past its deadline, and says so
    gone = c.delete("/cloud/ssh", headers=H(kobby))
    assert gone.status_code == 200 and "may still be on this server" in gone.json()["removed"]["notice"], gone.text
    ready(c, kobby, fake, labx)
    fake.set(down=True)
    monkeypatch.setattr(sshbox, "SWEEP_GRACE", 0)
    watch.sweep()
    r = next(r for r in rows(app) if r["id"] == late)
    assert r["ended"] and r["why"] == "Couldn't reach the server to end this run: end it there." and not watch.busy(k)
    # a row whose key is gone closes the same way
    keyless = watch.begin("nobody", server, None, -1)
    watch.release(keyless)
    watch.sweep()
    assert next(r for r in rows(app) if r["id"] == keyless)["why"] == sshbox.GAVE_UP


def test_one_computer_under_two_server_entries_keeps_the_other_ones_live_run(own):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    cloud, watch = app.state.cloud, app.state.cloud.ssh_watch
    by_22 = cloud.ssh.server("kobby")
    by_2222 = {**by_22, "port": 2222}                                # the same computer, another entry (the fake ignores the port)
    remote = sshbox.Remote(by_22, cloud.ssh.key("kobby"), cloud.ssh.tmp)

    def start(tag):
        remote.call(f'd="$HOME/{sshbox.RUNS}/{tag}"; mkdir -p "$d"\n'
                    f'nohup python3 -c \'import os, time; os.setsid(); time.sleep(120)\' </dev/null >/dev/null 2>&1 &\necho $! > "$d/pid"\n')
        return int(open(os.path.join(fake.home(), sshbox.RUNS, tag, "pid")).read())
    live = watch.begin("kobby", by_2222, None, 3600)                  # going now, under the other entry
    old = watch.begin("kobby", by_22, None, 3600)
    watch.release(old)
    pid_live, pid_old = start(watch.tag(live)), start(watch.tag(old))
    assert watch.sweep() == 1
    assert fake.runs() == [watch.tag(live)]
    os.kill(pid_live, 0)                                             # still going
    # and the server can't be changed under a run going on it
    no = c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST, "port": 2222})
    assert no.status_code == 200                                     # the run is on the 2222 entry, not this one
    no = c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST, "port": 22})
    assert no.status_code == 400 and "A run is going on this server. Stop it or let it end, then change the server." in no.text
    assert c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST, "port": 2222}).status_code == 200   # the same: fine
    watch.release(live)
    watch.sweep()
    assert not fake.runs()
    del pid_old


def test_a_gpu_run_is_refused_at_approval_on_a_server_with_no_gpu_docker_can_use(own):
    c, app, kobby, labx, fake = own
    fake.set(env={"FAKE_GPUS": ""})
    ready(c, kobby, fake, labx)
    view = c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()
    assert view["runtime"]["provider"] == "Your server" and view["runtime"]["gpu"] is None
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Needs a GPU", "minutes": 2,
                                                         "code": "print(1)", "preset": "pytorch-gpu"}).json()
    no = c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    assert no.status_code == 400 and "This server has no GPU Docker can use." in no.text, no.text
    with app.state.store.tx() as cx:                                 # GPUs there, but Docker can't reach them: the same
        cx.execute("UPDATE ssh_servers SET facts=json_set(facts, '$.gpus', json('[\"NVIDIA A10\"]'), '$.gpu_docker', json('false'))")
    no = c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    assert no.status_code == 400 and "This server has no GPU Docker can use." in no.text, no.text
    assert c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["runtime"]["gpu"] is None
    with app.state.store.ro() as cx:                                 # and agents aren't told to ask for one
        card = app.state.labs.capabilities(cx, cx.execute("SELECT * FROM labs WHERE id=?", (labx["id"],)).fetchone())
    assert "the head's own server, over SSH." in card and "Use preset pytorch-gpu" not in card and "No GPU is available now" in card
    e = ended(c, kobby, propose(c, kobby, labx, "print('cpu is fine')")["id"])
    assert e["status"] == "done", e["error"]


def test_a_member_sees_where_runs_go_in_one_line_not_the_setup_form():
    src = open(os.path.join(os.path.dirname(__file__), "..", "web", "app.js")).read()
    part = src[src.index("const sshDetail = () => {"):]
    part = part[:part.index("const q = sshq || {}")]
    assert "if (!head)" in part and "Runs go to ${nm(now.head)}'s server${g ? `: ${g}` : \"\"}." in part and "input(" not in part


def test_waiting_runs_start_again_in_the_order_they_were_approved(own, monkeypatch):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)
    hub, cloud = app.state.experiments.hub, app.state.cloud
    hub.on_cloud_run = lambda eid: None
    a, b = propose(c, kobby, labx, "print('a')"), propose(c, kobby, labx, "print('b')")
    with app.state.store.tx() as cx:                                 # b was approved first
        cx.execute("UPDATE experiments SET decided=? WHERE id=?", (100.0, b["id"]))
        cx.execute("UPDATE experiments SET decided=? WHERE id=?", (200.0, a["id"]))
    order = []
    monkeypatch.setattr(cloud, "run_experiment", lambda eid: order.append(eid))
    cloud.restarted()
    assert [e for e in order if e in (a["id"], b["id"])] == [b["id"], a["id"]]


def test_check_is_limited_a_minute_and_every_way_of_not_getting_through_reads_the_same(own):
    c, app, kobby, labx, fake = own
    st = c.get("/cloud/ssh", headers=H(kobby)).json()
    fake.paste(st["paste"])
    c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST})
    said = set()
    for how in ({"down": True}, {"down": False, "refused": True}):
        fake.set(**how)
        r = c.post("/cloud/ssh/check", headers=H(kobby))
        assert r.status_code == 400
        said.add(r.json()["detail"].replace(HOST, "X"))
    fake.set(refused=False)
    c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": "nowhere.example.org"})
    said.add(c.post("/cloud/ssh/check", headers=H(kobby)).json()["detail"].replace("nowhere.example.org", "X"))
    assert said == {"Couldn't reach X on port 22 over SSH. Check that the server is on, and that the address and port are right."}
    assert sshbox.said({"user": "u", "host": "X", "port": 22}, 255, "kex_exchange_identification: read: Connection reset", []).args[0] in said
    assert sshbox.said({"user": "u", "host": "X", "port": 22}, 255, "Host key verification failed.", []).code == "changed"   # kept apart
    c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST})
    for _ in range(sshbox.CHECKS_A_MINUTE - 3):
        assert c.post("/cloud/ssh/check", headers=H(kobby)).status_code == 200
    many = c.post("/cloud/ssh/check", headers=H(kobby))
    assert many.status_code == 429 and "Wait a minute, then press Check again." in many.text


# ---------------------------------------------------------------- run without Docker
def direct_on(c, kobby, on=True):
    r = c.put("/cloud/ssh", headers=H(kobby), json={"user": "ubuntu", "host": HOST, "port": 22, "direct": on})
    assert r.status_code == 200, r.text
    return r.json()


def test_without_docker_check_counts_a_server_ready_on_python_and_a_venv(own):
    c, app, kobby, labx, fake = own
    assert c.get("/cloud/ssh", headers=H(kobby)).json()["direct"] is False              # off unless the head turns it on
    fake.set(env={"FAKE_DOCKER_DENY": "1"})
    st = ready(c, kobby, fake)
    said = {r["name"]: r for r in st["rows"]}
    assert not st["ready"] and said["Docker"]["offer"] == "direct"
    assert said["Docker"]["value"] == ("Docker isn't open to ubuntu. Ask the server's admin to add you to the docker group, or run "
                                       "without Docker.")
    assert st["facts"]["venv"] is True and "Python venv" not in said
    on = direct_on(c, kobby)
    said = {r["name"]: r for r in on["rows"]}
    assert on["ready"] and on["direct"] and on["fingerprint"] == st["fingerprint"]       # the switch keeps the pin and the Check
    assert said["Docker"] == {"name": "Docker", "value": "Not used: runs go straight on the server as ubuntu.", "state": None}
    assert said["Python venv"]["state"] == "ok" and said["GPUs"] == {"name": "GPUs", "value": "NVIDIA A10", "state": "ok"}
    assert said["PyTorch"]["value"] in ("Not installed. A run that needs it installs it.", "Installed, but it can't see a GPU",
                                        "Installed, and it sees the GPU")
    assert app.state.cloud.ssh.gpu("kobby") == "NVIDIA A10"                              # the server's own GPU, used directly
    assert not sshbox.usable({"python": "3.12", "docker": "no", "venv": False}, True)  # no venv: not ready either way
    assert not direct_on(c, kobby, False)["ready"]
    bot = c.post("/agents", headers=H(kobby), json={"handle": "my-codex"}).json()["token"]
    assert c.put("/cloud/ssh", headers=H(bot), json={"user": "ubuntu", "host": HOST, "direct": True}).status_code == 403
    assert sshbox.facts_of("torch=cuda\nvenv=yes\n")["torch"] == "cuda" and sshbox.facts_of("torch=weird\n")["torch"] is None


def test_a_run_without_docker_goes_straight_on_the_server_says_so_and_comes_back(own, monkeypatch):
    c, app, kobby, labx, fake = own
    from relay import sandbox
    monkeypatch.setattr(sandbox, "PACKAGES", ())                                         # nothing to pip-install here
    fake.set(env={"FAKE_DOCKER_DENY": "1", "PIP_NO_INDEX": "1"})        # torch where the host has it, else pip fails at once
    ready(c, kobby, fake)
    direct_on(c, kobby)
    lab = c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runs_on": ["cloud"], "cloud_spec": {"provider": "ssh"}})
    assert lab.status_code == 200, lab.text
    words = ("This run goes straight on your server, outside Docker: it can read ubuntu's files, reach the internet, and change later "
             "runs on this server.")
    cloud_m = next(m for m in c.get(f"/labs/{labx['id']}", headers=H(kobby)).json()["runs_on"] if m.get("cloud"))
    assert cloud_m["outside"] == words and cloud_m["direct"]                          # said on the run's line before its OK
    code = ("import os, sys\nos.makedirs('out', exist_ok=True)\nopen('out/result.txt', 'w').write('no docker')\n"
            "print('venv', sys.prefix != sys.base_prefix, 'token' if os.environ.get('BM_RUN') else 'no token')\n")
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Straight on it", "minutes": 2, "code": code,
                                                         "preset": "pytorch-gpu"}).json()
    ok = c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    assert ok.status_code == 200 and words in ok.json()["said"], ok.text
    e = ended(c, kobby, x["id"])
    assert e["status"] == "done", (e["error"], e["log"])
    assert f"Your server: NVIDIA A10. {words}" in e["log"] and "venv True no token" in e["log"]
    assert "outside Docker: it can read ubuntu's files" in e["log"].split("venv True")[0]     # the boot says it too
    assert "[bm] ending it: " in e["log"].split("venv True")[0]                         # which of the Linux-only steps it had
    assert e["ran_outside"] and e["notice"] == "Ran outside Docker on the head's server: its numbers can't be held to a sealed machine."
    assert e["machine"]["outside"]
    assert any(f["name"] == "result.txt" for f in c.get(f"/labs/{labx['id']}/files", headers=H(kobby)).json()["files"])
    assert not [a for a in fake.docker() if a[0] not in ("info", "kill")]              # Docker never ran anything
    assert not fake.runs() and all(r["ended"] for r in rows(app))
    with app.state.store.ro() as cx:
        ev = cx.execute("SELECT text FROM lab_events WHERE ref=? AND kind='run'", (x["id"],)).fetchall()
    assert any(words in r[0] for r in ev)


def test_stop_ends_a_run_without_docker_and_everything_it_started(own, monkeypatch):
    c, app, kobby, labx, fake = own
    from relay import sandbox
    monkeypatch.setattr(sandbox, "PACKAGES", ())
    ready(c, kobby, fake)
    direct_on(c, kobby)
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runs_on": ["cloud"], "cloud_spec": {"provider": "ssh"}})
    code = ("import os, subprocess, time\nchild = subprocess.Popen(['sleep', '120'])\n"
            "print('pids', os.getpid(), child.pid, flush=True)\ntime.sleep(120)\n")
    x = propose(c, kobby, labx, code)
    got = seen(lambda: (lambda l: l if "pids " in l else None)(c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["log"]), 60,
               c, kobby, x["id"])
    pids = [int(p) for p in got.split("pids ")[1].split()[:2]]
    c.post(f"/experiments/{x['id']}/stop", headers=H(kobby))
    assert ended(c, kobby, x["id"], 40)["status"] == "stopped"

    def dead(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False
    until(lambda: all(dead(p) for p in pids), 15)                                    # its whole group, the child too
    assert not fake.runs()


def test_the_time_limit_without_docker_ends_the_whole_group(tmp_path):
    from relay import directboot
    work = tmp_path / "work"
    work.mkdir()
    (work / "cell.py").write_text("import subprocess, time\nsubprocess.Popen(['sleep', '60'])\nprint('up', flush=True)\ntime.sleep(60)\n")
    said = []
    ship = type("Ship", (), {"say": lambda self, t: said.append(t)})()
    x = {"seconds": 1, "code_env": {"A": "1"}, "home": str(tmp_path), "memory_mb": None}
    t0 = time.time()
    assert directboot.run(x, str(work), sys.executable, ship) == 124 and time.time() - t0 < 20
    pgid = int(open(tmp_path / "code.pid").read())
    with pytest.raises(OSError):
        os.killpg(pgid, 0)                                                           # nothing of it is left
    assert any("up" in s for s in said)
    assert directboot.pss_kb({os.getpid()}) >= 0


def test_lambda_runs_are_untouched_by_the_switch():
    ud = lambdacloud.user_data({"BM_HUB": "https://hub.example", "BM_RUN": "t"})
    assert "directboot" not in ud and len(ud) < 8000
    s = sshbox.start_script("ab12cd34-7", {"BM_HUB": "h", "BM_RUN": "t", "BM_IMAGE": "img"})
    assert "directboot" not in s and 'exec python3 "$BM_HOME/boot.py"' in s
    d = sshbox.start_script("ab12cd34-7", {"BM_HUB": "h", "BM_RUN": "t", "BM_IMAGE": "img", "BM_DIRECT": "1"})
    assert 'directboot.py" > "$BM_HOME/boot.log"' in d and "BM_NO_INSTALL=1" in d
    assert 'bm_kill $(bm_tagged "$1") "$(cat "$d/code.pid"' in sshbox.END_FN and "^[1-9][0-9]+$" in sshbox.END_FN


def test_the_user_box_forgives_user_at_host_and_capitals_and_says_what_it_got():
    assert sshbox.server_in("kobby@150.136.165.164", "", 22) == {"user": "kobby", "host": "150.136.165.164", "port": 22}
    assert sshbox.server_in("kobby@150.136.165.164", "150.136.165.164", "22")["user"] == "kobby"
    assert sshbox.server_in("Kobby", "150.136.165.164", 22)["user"] == "kobby"
    with pytest.raises(sshbox.SSHError) as e:
        sshbox.server_in("kobby@150.136.165.164", "gpu.example.org", 22)         # two addresses: never guessed between
    assert "“kobby@150.136.165.164” isn't a login name: " in str(e.value)
    with pytest.raises(sshbox.SSHError) as e:
        sshbox.server_in("Kobby Adjei", "150.136.165.164", 22)
    assert str(e.value).startswith("“Kobby Adjei” isn't a login name: the user is the login name on the server")
    assert sshbox.server_in("kobby", "150-136-165-164", 22)["host"] == "150-136-165-164"     # a name, as typed: never read as an IP


def test_an_older_hub_database_gets_the_switch_off(tmp_path):
    from relay.hub import Store
    st = Store(str(tmp_path / "db"))
    with st.tx() as cx:
        cx.execute("CREATE TABLE ssh_servers(owner TEXT PRIMARY KEY, user TEXT, host TEXT, port INTEGER, public_key TEXT, known_hosts TEXT, "
                   "fingerprint TEXT, changed_to TEXT, changed INTEGER NOT NULL DEFAULT 0, facts TEXT, checked REAL, updated REAL)")
        cx.execute("INSERT INTO ssh_servers(owner, user, host, port) VALUES ('kobby', 'ubuntu', 'gpu.example.org', 22)")
    sshbox.Servers(st, time.time, None)
    with st.ro() as cx:
        assert cx.execute("SELECT direct FROM ssh_servers WHERE owner='kobby'").fetchone()[0] == 0


def test_the_switch_and_its_offer_are_in_the_head_panel_only():
    src = open(os.path.join(os.path.dirname(__file__), "..", "web", "app.js")).read()
    part = src[src.index("const sshDetail = () => {"):]
    member, part = part[:part.index("const q = sshq || {}")], part[:part.index("const limit = (label, value, key, hint)")]
    assert "ssh-direct" not in member and '"data-k": "ssh-direct"' in part and "Run without Docker" in part
    assert "Runs go straight on the server as ${who}. Use it when Docker isn't open to you. A run can read ${who}'s files and reach the internet." in part
    assert 'r.offer === "direct" && !direct' in part


# ---------------------------------------------------------------- what the review of Run without Docker found
def direct_lab(c, kobby, fake, labx, monkeypatch):
    from relay import sandbox
    monkeypatch.setattr(sandbox, "PACKAGES", ())
    ready(c, kobby, fake)
    direct_on(c, kobby)
    c.put(f"/labs/{labx['id']}", headers=H(kobby), json={"runs_on": ["cloud"], "cloud_spec": {"provider": "ssh"}})


def test_outside_docker_needs_a_persons_ok_in_the_mode_the_server_is_in(own, monkeypatch):
    c, app, kobby, labx, fake = own
    ready(c, kobby, fake, labx)                                      # Docker, switch off
    hub, cloud = app.state.experiments.hub, app.state.cloud
    hub.on_cloud_run = lambda eid: None                              # approved now, started below
    x = propose(c, kobby, labx, "print('approved in Docker')")
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT direct FROM experiments WHERE id=?", (x["id"],)).fetchone()[0] == 0
    direct_on(c, kobby)                                              # the mode changes before it starts
    cloud._experiment(x["id"])
    back = c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()
    words = "Your server's mode changed since you approved this run: approve it again."
    assert back["status"] == "proposed" and words in back["log"] and not fake.runs()
    with app.state.store.ro() as cx:
        assert any(words in r[0] for r in cx.execute("SELECT text FROM lab_events WHERE ref=?", (x["id"],)))
    assert "outside Docker" in back["outside_words"]                 # what the next OK says first
    ok = c.post(f"/experiments/{x['id']}/approve", headers=H(kobby), json={})
    with app.state.store.ro() as cx:
        assert cx.execute("SELECT direct FROM experiments WHERE id=?", (x["id"],)).fetchone()[0] == 1    # recorded with the OK
    assert "outside Docker" in ok.json()["said"]
    # approved with no person (autopilot, overnight): never outside Docker; with no Modal key, said and not run
    y = propose(c, kobby, labx, "print('autopilot')")
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET auto='{}', direct=0 WHERE id=?", (y["id"],))
    cloud._experiment(y["id"])
    e = c.get(f"/experiments/{y['id']}", headers=H(kobby)).json()
    assert e["status"] == "failed" and "approved without a person, and your server runs outside Docker" in e["error"], e
    z = propose(c, kobby, labx, "print('sealed')")
    with app.state.store.tx() as cx:
        cx.execute("UPDATE experiments SET sealed_only=1, direct=1 WHERE id=?", (z["id"],))
    cloud._experiment(z["id"])
    assert c.get(f"/experiments/{z['id']}", headers=H(kobby)).json()["status"] == "failed"
    assert not fake.runs()


def test_a_run_that_double_forks_and_rewrites_its_pid_file_is_still_ended(own, monkeypatch):
    c, app, kobby, labx, fake = own
    direct_lab(c, kobby, fake, labx, monkeypatch)
    code = ("import os, sys, time\n"
            "if os.fork() == 0:\n    os.setsid()\n    if os.fork() == 0:\n        time.sleep(120)\n        os._exit(0)\n    os._exit(0)\n"
            "time.sleep(0.5)\nopen('../code.pid', 'w').write('999999')\n"
            "print('escaped', flush=True)\ntime.sleep(120)\n")
    x = propose(c, kobby, labx, code)
    seen(lambda: "escaped" in c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["log"], 60, c, kobby, x["id"])
    tag = rows(app)[-1]["instance"]
    from relay import directboot
    before = directboot.tagged(tag)
    assert len(before) >= 3                                          # the boot, the code, the double-forked one
    c.post(f"/experiments/{x['id']}/stop", headers=H(kobby))
    assert ended(c, kobby, x["id"], 40)["status"] == "stopped"
    until(lambda: not directboot.tagged(tag), 20)
    assert not fake.runs()


def test_shared_venv_is_made_once_a_package_set_and_the_token_is_in_no_environment(tmp_path, monkeypatch):
    from relay import directboot
    monkeypatch.setenv("HOME", str(tmp_path))
    said = []
    ship = type("Ship", (), {"say": lambda self, t: said.append(t)})()
    calls = []
    real = directboot.make_venv
    monkeypatch.setattr(directboot, "make_venv", lambda v, s: calls.append(v) or real(v, s))
    a = directboot.venv_for(["pip"], ship)                           # already there: nothing to install
    b = directboot.venv_for(["pip"], ship)
    assert a == b and len(calls) == 1 and a.startswith(str(tmp_path / ".bm" / "venvs"))
    assert "its packages are ready on this server" in said[-1] and not any("installed" in s for s in said)
    assert directboot.missing(a, ["pip", "surely-not-a-real-package-xyz", "pip>=1"]) == ["surely-not-a-real-package-xyz", "pip>=1"]
    home = tmp_path / "run"
    home.mkdir()
    (home / ".run").write_text("tok-secret")
    e = directboot.token_of({"BM_HOME": str(home)})
    assert e["BM_RUN"] == "tok-secret" and not (home / ".run").exists()
    d = sshbox.direct_data({"BM_HUB": "h", "BM_RUN": "tok-secret", "BM_IMAGE": "img", "BM_DIRECT": "1"})
    assert "export BM_RUN" not in d and "printf %s 'tok-secret' > \"$BM_HOME/.run\"" in d


def test_runs_outside_docker_are_marked_in_the_gates_never_blocked(lab):        # noqa: F811
    from relay.tests.test_locked_test_covers_run import lock as lock_, propose as propose_
    from relay.tests.test_run_counts_prospective import GOOD, code_gate, run_end
    c, app, kob, bob, x, task = lab
    hid = lock_(c, bob, x, "qwen", "own")
    run = propose_(c, bob, x, task)
    run_end(app, run["id"], GOOD)
    g, _ = code_gate(app, hid)
    assert "notice" not in g
    with app.state.store.tx() as db:
        db.execute("UPDATE experiments SET outside=1 WHERE id=?", (run["id"],))
    g2, _ = code_gate(app, hid)
    assert g2["state"] == g["state"] and g2["outside"]               # the same verdict: it informs
    assert g2["notice"] == "Ran outside Docker on the head's server: its numbers can't be held to a sealed machine."
    seen = c.get(f"/experiments/{run['id']}", headers=H(bob)).json()  # what a rival check opens
    assert seen["ran_outside"] and seen["notice"] == g2["notice"]


def test_every_way_to_say_yes_says_outside_docker_first(own, monkeypatch):
    c, app, kobby, labx, fake = own
    direct_lab(c, kobby, fake, labx, monkeypatch)
    hub = app.state.experiments.hub
    hub.on_cloud_run = lambda eid: None
    x = c.post("/experiments", headers=H(kobby), json={"thread": labx["thread"], "title": "Asked by voice", "minutes": 2, "code": "print(1)"}).json()
    from relay import person_mcp
    src = open(person_mcp.__file__).read()
    assert 'x.get("outside_words")' in src.split("def ask_approve_run")[1].split("def ask_decline_run")[0]
    assert c.get(f"/experiments/{x['id']}", headers=H(kobby)).json()["outside_words"].startswith("This run goes straight on your server")
    talk = app.state.talk if hasattr(app.state, "talk") else None
    from relay import talk as talk_mod
    t = talk_mod.Talk(hub) if talk is None else talk
    said = t._decide_run("kobby", (x["id"], "approve", None))
    assert said.startswith(f"Approved “Asked by voice”: it runs now. This run goes straight on your server, outside Docker"), said


BOOT = r'''import os, signal, subprocess, sys, time
sys.path.insert(0, sys.argv[4])
from relay import directboot
sib, rec = int(sys.argv[1]), sys.argv[2]
def stop(*a):
    time.sleep(0.3)
    open(rec, "w").write("alive" if directboot.alive(sib) else "dead")    # the hub's kill waits for this process
    directboot.stopped()
signal.signal(signal.SIGTERM, stop)
env = {k: v for k, v in os.environ.items() if k != "BM_TAG"}               # the code cleared its tag, in its own session
code = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], env=env, start_new_session=True)
directboot.NOW.update(root=code.pid, tag=os.environ["BM_TAG"])
open(sys.argv[3], "w").write(str(code.pid))
time.sleep(60)
'''


def test_a_stop_ends_the_boot_first_so_it_can_end_code_that_left_its_tag(tmp_path):
    from relay import directboot
    tag = f"t{secrets.token_hex(4)}-1"
    d = tmp_path / sshbox.RUNS / tag
    d.mkdir(parents=True)
    sib = int(subprocess.run(["sh", "-c", f"BM_TAG={tag} '{sys.executable}' -c 'import time; time.sleep(60)' >/dev/null 2>&1 & echo $!"],
                             capture_output=True, text=True).stdout)    # a tagged process the hub finds itself (macOS hides /bin's environments)
    rec, cpid = tmp_path / "rec", tmp_path / "code"
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(sshbox.__file__))))
    boot = subprocess.Popen([sys.executable, "-c", BOOT, str(sib), str(rec), str(cpid), root], env={**os.environ, "BM_TAG": tag})
    until(lambda: cpid.exists() and cpid.read_text(), 20)
    code = int(cpid.read_text())
    (d / "pid").write_text(str(boot.pid))
    end = subprocess.Popen(["bash", "-c", sshbox.END_FN + f"bm_end {tag}\n"], env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    assert boot.wait(timeout=30) == 143                              # its SIGTERM ran end_all, then out
    end.wait(timeout=30)
    assert rec.read_text() == "alive"                                # the boot was signalled alone, before the rest
    until(lambda: not directboot.alive(code) and not directboot.alive(sib), 20)
    assert not d.exists()


def test_the_hubs_shell_finds_the_servers_own_python_and_keeps_docker_host():
    c = sshbox.remote_command()
    for p in ("$HOME/.local/bin", "$HOME/miniconda3/bin", "$HOME/anaconda3/bin", "$HOME/mambaforge/bin"):
        assert p in sshbox.SERVER_PATH and sshbox.SERVER_PATH.index(p) < sshbox.SERVER_PATH.index("/usr/bin")
    for there, want in (({"DOCKER_HOST": "unix:///run/user/1000/docker.sock"}, "unix:///run/user/1000/docker.sock"), ({}, "unset")):
        cmd = c.replace("bash --noprofile --norc -s", 'sh -c \'echo "${DOCKER_HOST-unset}|$PATH"\'')
        out = subprocess.run(["sh", "-c", cmd], env={"HOME": "/home/k", "USER": "k", "LOGNAME": "k", "PATH": "/usr/bin:/bin", **there},
                             capture_output=True, text=True).stdout.strip()
        assert out.startswith(want + "|/home/k/.local/bin:/home/k/miniconda3/bin:"), out


def test_a_scope_is_used_only_when_the_users_systemd_answers_and_makes_one_quickly(monkeypatch, tmp_path):
    from relay import directboot
    monkeypatch.setattr(directboot.shutil, "which", lambda n: "/usr/bin/" + n)
    calls = []
    answers = {}
    monkeypatch.setattr(directboot, "quick", lambda argv, t: calls.append((argv, t)) or answers.get(argv[1] if argv[0] == "systemctl" else "run"))
    ok = lambda out="", rc=0: type("P", (), {"stdout": out, "returncode": rc})()
    assert directboot.scope_of("t1-1", 900) == ([], None, "no user systemd") and calls[-1][1] <= 3      # no answer: never tried
    answers["--user"] = ok("offline", 1)
    assert directboot.scope_of("t1-1", 900)[2] == "no user systemd"
    answers["--user"] = ok("degraded", 1)
    assert directboot.scope_of("t1-1", 900)[2] == "systemd made no scope" and calls[-1][1] <= 5           # tried, short
    assert "MemoryMax=900M" in calls[-1][0] and "--unit=bm-probe-t1-1" in calls[-1][0]
    answers["run"] = ok()
    pre, unit, how = directboot.scope_of("t1-1", 900)
    assert unit == "bm-run-t1-1" and pre[-1] == "--" and "MemoryMax=900M" in pre and how == "a systemd scope with MemoryMax"
    hung = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert not directboot.started(hung, str(tmp_path / ".began"), 0.3)     # still waiting, no mark: not started
        (tmp_path / ".began").touch()
        assert directboot.started(hung, str(tmp_path / ".began"), 0.3)
    finally:
        hung.kill()
        hung.wait()


def test_a_scope_that_cant_start_falls_back_and_the_code_runs_once(tmp_path, monkeypatch):
    from relay import directboot
    said = []
    ship = type("Ship", (), {"say": lambda self, t: said.append(t)})()
    broken = tmp_path / "systemd-run"
    broken.write_text("#!/bin/sh\necho 'Failed to connect to user scope bus via local transport' >&2\nexit 1\n")
    broken.chmod(0o755)
    for pre, want in (([str(broken)], "systemd's scope didn't start: Failed to connect to user scope bus"),
                      (["/usr/bin/env"], "a systemd scope with MemoryMax")):
        home = tmp_path / ("h" + str(len(said)))
        work = home / "work"
        work.mkdir(parents=True)
        (work / "cell.py").write_text("open('ran', 'a').write('x')\nprint('hello', flush=True)\n")
        monkeypatch.setattr(directboot, "scope_of", lambda tag, mb, pre=pre: (pre, "bm-run-t1-1", "a systemd scope with MemoryMax"))
        x = {"code_env": {}, "tag": "t1-1", "home": str(home), "seconds": 30, "memory_mb": None}
        assert directboot.run(x, str(work), sys.executable, ship) == 0
        assert (work / "ran").read_text() == "x"                     # once, never twice
        assert any(want in t for t in said if t.startswith("[bm] ending it")), said
        assert "hello\n" in said
