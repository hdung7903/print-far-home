"""Windows supervisor: after any number of self-update restarts (exit 75) there is one supervisor and one worker."""
import os
import sys

from pfh_agent import app, bootstrap


def simulate(monkeypatch, worker_codes):
    """Run bootstrap.main as the scheduled task would on Windows. Every subprocess.call 'spawns' a process that
    runs bootstrap.main again with the env the supervisor gave it (like the real child), recording the process tree."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("PFH_SUPERVISED", raising=False)
    monkeypatch.setattr(bootstrap.time, "sleep", lambda s: None)
    rec = {"supervisors": 0, "sup_depth": 0, "max_sup_depth": 0, "workers": 0, "live_workers": 0,
           "max_live_workers": 0, "envs": [], "argv": []}
    codes = list(worker_codes)

    real_supervise = bootstrap._supervise

    def counting_supervise(argv):
        rec["supervisors"] += 1
        rec["sup_depth"] += 1
        rec["max_sup_depth"] = max(rec["max_sup_depth"], rec["sup_depth"])
        try:
            return real_supervise(argv)
        finally:
            rec["sup_depth"] -= 1
    monkeypatch.setattr(bootstrap, "_supervise", counting_supervise)

    def worker_main(argv=None):
        rec["workers"] += 1
        rec["live_workers"] += 1
        rec["max_live_workers"] = max(rec["max_live_workers"], rec["live_workers"])
        try:
            return codes.pop(0)
        finally:
            rec["live_workers"] -= 1
    monkeypatch.setattr(app, "main", worker_main)

    def fake_call(args, env=None, **kw):
        rec["envs"].append(env.get("PFH_SUPERVISED"))
        rec["argv"].append(list(args[1:]))
        old = dict(os.environ)
        os.environ.update(env)
        try:
            return bootstrap.main(args[3:])      # the child process: python -m pfh_agent <argv>
        finally:
            os.environ.clear()
            os.environ.update(old)
            lk = bootstrap._worker_lock   # the child process exits: the OS drops its worker.lock
            if lk:
                lk.close()
            bootstrap._worker_lock = None
    monkeypatch.setattr(bootstrap.subprocess, "call", fake_call)
    rc = bootstrap.main(["--config", "c.json"])
    return rc, rec


def test_two_consecutive_update_restarts_keep_one_supervisor_and_one_worker(monkeypatch):
    rc, rec = simulate(monkeypatch, [75, 75, 0])   # worker updates itself twice, then exits normally
    assert rc == 0
    assert rec["supervisors"] == 1 and rec["max_sup_depth"] == 1
    assert rec["workers"] == 3 and rec["max_live_workers"] == 1     # restarted in turn, never nested
    assert rec["envs"] == ["1", "1", "1"]
    assert all(a == ["-m", "pfh_agent", "--config", "c.json"] for a in rec["argv"])


def test_crash_then_update_still_single_chain(monkeypatch):
    rc, rec = simulate(monkeypatch, [1, 75, 0])
    assert rc == 0 and rec["supervisors"] == 1 and rec["max_live_workers"] == 1 and rec["workers"] == 3


def test_second_supervisor_does_not_stack(monkeypatch):
    monkeypatch.setattr(bootstrap, "LOCK_WAIT", 0.0)
    held = bootstrap._lock_supervisor()
    assert held not in (None, False)
    try:
        rc, rec = simulate(monkeypatch, [0])
    finally:
        held.close()
    assert rc == 0 and rec["workers"] == 0       # refused to start a second supervisor / worker pair
    rc, rec = simulate(monkeypatch, [0])         # lock released again: starts normally
    assert rec["workers"] == 1


def test_worker_with_supervised_env_never_supervises(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PFH_SUPERVISED", "1")
    called = []
    monkeypatch.setattr(bootstrap, "_supervise", lambda a: called.append(a) or 0)
    monkeypatch.setattr(app, "main", lambda argv=None: 0)
    assert bootstrap.main([]) == 0 and called == []


def test_lock_wait_then_exit_zero_with_warning(monkeypatch, tmp_path, capsys):
    held = bootstrap._lock_supervisor()
    assert held and open(os.path.join(bootstrap.state_dir(), "supervisor.lock")).read() == str(os.getpid())
    clock = [0.0]
    monkeypatch.setattr(bootstrap.time, "time", lambda: clock[0])
    monkeypatch.setattr(bootstrap.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    try:
        rc, rec = simulate_with_clock(monkeypatch)
    finally:
        held.close()
    assert rc == 0 and rec == 0
    assert clock[0] >= bootstrap.LOCK_WAIT - 0.5       # waited for the old holder
    assert "pid %d" % os.getpid() in capsys.readouterr().err


def simulate_with_clock(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("PFH_SUPERVISED", raising=False)
    calls = []
    monkeypatch.setattr(bootstrap.subprocess, "call", lambda *a, **k: calls.append(1) or 0)
    return bootstrap.main([]), len(calls)


def test_windows_lock_byte_is_past_the_pid(monkeypatch):
    import types
    seen = []
    fake = types.SimpleNamespace(LK_NBLCK=2)

    def locking(fd, mode, n):
        seen.append((os.lseek(fd, 0, os.SEEK_CUR), mode, n))
    fake.locking = locking
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(bootstrap, "_USE_MSVCRT", True)
    f = bootstrap.acquire_lock("t.lock")
    try:
        assert seen == [(bootstrap.LOCK_OFFSET, 2, 1)]
        assert open(f.name, "rb").read() == str(os.getpid()).encode()   # pid readable at offset 0
    finally:
        f.close()


def test_lock_unavailable_still_supervises(monkeypatch):
    monkeypatch.setattr(bootstrap, "_lock_supervisor", lambda: False)
    rc, rec = simulate(monkeypatch, [75, 0])
    assert rc == 0 and rec["workers"] == 2


def test_worker_lock_held_returns_retry_code_before_startup_check(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PFH_SUPERVISED", "1")
    monkeypatch.setattr(bootstrap, "LOCK_WAIT", 0.2)
    monkeypatch.setattr(bootstrap, "startup_check", lambda v: (_ for _ in ()).throw(AssertionError("must not run")))
    held = bootstrap.acquire_lock("worker.lock")
    try:
        assert bootstrap.main([]) == bootstrap.WORKER_LOCK_EXIT
    finally:
        held.close()


def test_supervisor_retries_on_worker_lock_exit(monkeypatch):
    rc, rec = simulate(monkeypatch, [bootstrap.WORKER_LOCK_EXIT, bootstrap.WORKER_LOCK_EXIT, 0])
    assert rc == 0 and rec["workers"] == 3
