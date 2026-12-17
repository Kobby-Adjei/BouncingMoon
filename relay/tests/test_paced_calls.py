"""A run's code sends model calls from many threads: bm paces them to the hub's limits for one run, so none is refused
(TOP10 #10: about 3 refusals for every call that went through, and some calls lost after their retries)."""
import json
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from relay import modelcalls as MC


def bm_module():
    m = types.ModuleType("bm")
    exec(compile(MC.HELPER, "bm.py", "exec"), m.__dict__)
    return m


class Door:
    """The hub's door for one run, with its own limits: INFLIGHT_MAX open at once, RATE a second (BURST at once)."""
    def __init__(self):
        self.lock, self.open, self.ok, self.refused = threading.Lock(), 0, 0, 0
        self.bucket = [float(MC.BURST), time.monotonic()]

    def admit(self):
        with self.lock:
            now = time.monotonic()
            b = self.bucket
            b[0], b[1] = min(float(MC.BURST), b[0] + (now - b[1]) * MC.RATE), now
            if b[0] < 1 or self.open >= MC.INFLIGHT_MAX:
                self.refused += 1
                return False
            b[0] -= 1
            self.open += 1
            return True


def serve(door):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if not door.admit():
                body, code = {"error": {"message": "busy", "by": "BouncingMoon", "retry": True}}, 429
            else:
                time.sleep(0.05)                     # the provider answering
                with door.lock:
                    door.open -= 1
                    door.ok += 1
                body, code = {"choices": [{"message": {"content": "ok"}}]}, 200
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            if code == 429:
                self.send_header("X-BM-Refused", "1")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def test_many_threads_calling_models_are_paced_and_none_is_refused(monkeypatch):
    door = Door()
    s = serve(door)
    monkeypatch.setenv("BM_MODEL_URL", f"http://127.0.0.1:{s.server_address[1]}")
    monkeypatch.setenv("BM_MODEL_TOKEN", "bmm_test")
    bm = bm_module()
    got, errors = [], []

    def worker():
        for _ in range(2):
            try:
                got.append(bm.model("grok", "grok-4", [{"role": "user", "content": "hi"}])["text"])
            except Exception as e:
                errors.append(e)
    ts = [threading.Thread(target=worker) for _ in range(32)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    s.shutdown()
    assert not errors and got == ["ok"] * 64
    assert door.refused == 0 and door.ok == 64


def test_a_busy_hub_is_waited_out_not_given_up_on(monkeypatch):
    """Another process of the same run filled the door: the call waits its turn instead of failing after two tries."""
    door = Door()
    door.open = MC.INFLIGHT_MAX                      # full, for longer than two tries used to wait (2 s, then 4 s)
    threading.Timer(6.5, lambda: setattr(door, "open", 0)).start()
    s = serve(door)
    monkeypatch.setenv("BM_MODEL_URL", f"http://127.0.0.1:{s.server_address[1]}")
    monkeypatch.setenv("BM_MODEL_TOKEN", "bmm_test")
    try:
        assert bm_module().model("grok", "grok-4", [{"role": "user", "content": "hi"}])["text"] == "ok"
    finally:
        s.shutdown()
    assert door.refused >= 1 and door.ok == 1


def test_a_providers_own_429_is_never_sent_again_even_if_it_looks_like_the_hubs(monkeypatch):
    """The provider was reached: its 429, whatever its body says, ends the call (only the hub's own refusal, marked by its
    header, is sent again)."""
    hits = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(1)
            raw = json.dumps({"error": {"message": "slow down", "by": "BouncingMoon", "retry": True}}).encode()
            self.send_response(429)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setenv("BM_MODEL_URL", f"http://127.0.0.1:{s.server_address[1]}")
    monkeypatch.setenv("BM_MODEL_TOKEN", "bmm_test")
    bm = bm_module()
    try:
        import pytest
        with pytest.raises(bm.ModelError):
            bm.model("grok", "grok-4", [{"role": "user", "content": "hi"}])
    finally:
        s.shutdown()
    assert hits == [1]


def test_waiting_for_a_turn_counts_in_the_callers_timeout(monkeypatch):
    monkeypatch.setenv("BM_MODEL_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("BM_MODEL_TOKEN", "bmm_test")
    bm = bm_module()
    for _ in range(bm.INFLIGHT):                     # every turn taken by calls still open
        bm._open.acquire()
    t0 = time.monotonic()
    import pytest
    with pytest.raises(bm.ModelError) as e:
        bm.model("grok", "grok-4", [{"role": "user", "content": "hi"}], timeout=1)
    assert time.monotonic() - t0 < 3 and "Waited 1s for a turn" in str(e.value)


def test_a_forked_process_starts_with_its_own_turns():
    import os
    bm = bm_module()
    for _ in range(bm.INFLIGHT):
        bm._open.acquire()
    pid = os.fork()
    if pid == 0:
        os._exit(0 if bm._open.acquire(timeout=1) else 1)
    _, status = os.waitpid(pid, 0)
    assert os.WEXITSTATUS(status) == 0
