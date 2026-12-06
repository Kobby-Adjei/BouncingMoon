"""A task's wake waits for the commit. The worker that picks it up is another thread: woken before COMMIT, it reads the
task as it was (done, say), does nothing, and the task then waits with nothing running until the hub restarts."""
import threading
import time

from relay.tests.test_hosted import H, SCRIPT, lab, setup, give  # noqa: F401


def _done_task(c, kobby):
    SCRIPT["claude"] = [{"text": "", "calls": [("f", "finish_task", {"result": "Done once."})]}]
    labx = setup(c, kobby)
    n = give(c, kobby, labx)["task"]["id"]
    end = time.time() + 6
    while c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] != "done" and time.time() < end:
        time.sleep(0.02)
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done"
    return n


def test_the_wake_reads_the_task_as_committed(lab):
    c, app, kobby = lab
    n = _done_task(c, kobby)
    seen, hub = [], app.state.tasks.hub
    orig = hub.on_turn

    def probe(owner, task_id):                        # the real worker's shape: another thread, its own connection
        def read():
            with app.state.store.ro() as cx:
                seen.append(cx.execute("SELECT status FROM lab_tasks WHERE id=?", (task_id,)).fetchone()["status"])
        th = threading.Thread(target=read)
        th.start()
        th.join()
    hub.on_turn = probe
    try:
        with app.state.store.tx() as cx:
            app.state.tasks.back_in(cx, "kobby", n, "Please redo with seed 4.")
            assert seen == []                          # nothing woken while the transaction is open
    finally:
        hub.on_turn = orig
    assert seen == ["waiting"], seen


def test_a_rolled_back_change_wakes_nobody(lab):
    c, app, kobby = lab
    n = _done_task(c, kobby)
    seen, hub = [], app.state.tasks.hub
    orig = hub.on_turn
    hub.on_turn = lambda owner, task_id: seen.append(task_id)
    try:
        try:
            with app.state.store.tx() as cx:
                app.state.tasks.back_in(cx, "kobby", n, "Please redo.")
                raise RuntimeError("boom")
        except RuntimeError:
            pass
    finally:
        hub.on_turn = orig
    assert seen == []
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "done"


def test_send_backs_are_never_lost_with_slow_work_in_the_transaction(lab, monkeypatch):
    """On master, 5 ms of work after the wake inside the transaction lost 33 of 40 send-backs."""
    c, app, kobby = lab
    n = _done_task(c, kobby)
    orig_event = app.state.labs.event
    monkeypatch.setattr(app.state.labs, "event", lambda *a, **k: (time.sleep(0.005), orig_event(*a, **k))[1])
    get = lambda: c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"]
    lost = 0
    for i in range(8):
        SCRIPT["claude"] = [{"text": "", "calls": [("f", "finish_task", {"result": f"Done {i}."})]}]
        assert c.post(f"/tasks/{n}/back", headers=H(kobby), json={"note": f"again {i}"}).status_code == 200
        end = time.time() + 4
        while get() != "done" and time.time() < end:
            time.sleep(0.02)
        if get() != "done":
            lost += 1
            with app.state.store.tx() as cx:          # put it back so the next round can go
                cx.execute("UPDATE lab_tasks SET status='done' WHERE id=?", (n,))
    assert lost == 0, f"{lost} of 8 send-backs never ran"


def test_a_failed_wake_keeps_the_saved_task_and_wakes_the_rest(lab):
    """After the commit, a wake that raises must not turn the saved change into an error or skip the next wake."""
    c, app, kobby = lab
    n = _done_task(c, kobby)
    seen, hub = [], app.state.tasks.hub
    orig = hub.on_turn

    def flaky(owner, task_id):
        seen.append(task_id)
        if len(seen) == 1:
            raise RuntimeError("can't start a thread")
    hub.on_turn = flaky
    try:
        with app.state.store.tx() as cx:
            app.state.tasks.back_in(cx, "kobby", n, "Please redo.")
            app.state.tasks._woke("kobby", n)
    finally:
        hub.on_turn = orig
    assert seen == [n, n]
    assert c.get(f"/tasks/{n}", headers=H(kobby)).json()["status"] == "waiting"
