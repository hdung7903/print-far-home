import asyncio
import hashlib
import os
import subprocess
import sys

import pytest

from pfh_agent import bootstrap, selfupdate

from test_state_client import FakeBackend, make_agent


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(bootstrap, "default_state_path", lambda: str(tmp_path / "state.json"))
    return tmp_path


def make_wheel(state, version, data=b"wheel"):
    p = bootstrap.wheel_path(version)
    bootstrap.ensure_private_dir(os.path.dirname(p))
    open(p, "wb").write(data)
    os.chmod(p, 0o600)
    return p, hashlib.sha256(data).hexdigest()


def test_marker_lifecycle_and_attempt_counting(state):
    bootstrap.write_marker("1.0.0", "1.1.0")
    assert bootstrap._read(bootstrap.marker_path())["attempts"] == 0
    for n in (1, 2, 3):
        assert bootstrap.startup_check("1.1.0") is False
        assert bootstrap._read(bootstrap.marker_path())["attempts"] == n
    bootstrap.confirm_healthy()
    assert not os.path.exists(bootstrap.marker_path())
    assert bootstrap.startup_check("1.1.0") is False  # no marker: nothing happens


def test_stale_marker_for_other_version_is_dropped(state):
    bootstrap.write_marker("1.0.0", "1.1.0")
    assert bootstrap.startup_check("1.0.0") is False
    assert not os.path.exists(bootstrap.marker_path())


def test_rollback_after_three_failed_starts(state, monkeypatch):
    prev, sha = make_wheel(state, "1.0.0")
    bootstrap.write_marker("1.0.0", "1.1.0", prev, sha)
    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert [bootstrap.startup_check("1.1.0") for _ in range(3)] == [False, False, False]
    assert calls == []
    assert bootstrap.startup_check("1.1.0") is True
    assert len(calls) == 1 and calls[0][:-1] == selfupdate.pip_args(prev)[:-1] and calls[0][-1] != prev
    assert calls[0][-1].endswith(os.path.basename(prev))
    for flag in ("--no-deps", "--no-index"):
        assert flag in calls[0]
    assert not os.path.exists(bootstrap.marker_path())
    msg = "Bản 1.1.0 lỗi khi khởi động, đã quay về 1.0.0"
    assert bootstrap.blocked("1.1.0") == msg
    assert bootstrap.blocked("1.2.0") == ""
    assert bootstrap.blocked("1.1.0", now=bootstrap._read(bootstrap.block_path())["at"] + 25 * 3600) == ""
    assert bootstrap.take_report() == msg
    assert bootstrap.take_report() is None  # reported once


def test_no_rollback_without_cached_wheel_or_with_bad_sha(state, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("pip must not run"))
    bootstrap.write_marker("1.0.0", "1.1.0")  # no prev wheel
    for _ in range(3):
        bootstrap.startup_check("1.1.0")
    assert bootstrap.startup_check("1.1.0") is False
    assert not os.path.exists(bootstrap.marker_path()) and bootstrap.blocked("1.1.0")
    prev, _ = make_wheel(state, "1.0.0")
    bootstrap.write_marker("1.0.0", "1.1.0", prev, "0" * 64)  # tampered cache
    for _ in range(4):
        r = bootstrap.startup_check("1.1.0")
    assert r is False


def test_pip_failure_means_no_rollback(state, monkeypatch):
    prev, sha = make_wheel(state, "1.0.0")
    bootstrap.write_marker("1.0.0", "1.1.0", prev, sha)
    monkeypatch.setattr(subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 1, "", "boom"))
    for _ in range(3):
        bootstrap.startup_check("1.1.0")
    assert bootstrap.startup_check("1.1.0") is False


def test_bootstrap_main_exits_75_after_rollback(state, monkeypatch):
    prev, sha = make_wheel(state, "1.0.0")
    bootstrap.write_marker("1.0.0", "1.1.0", prev, sha)
    from pfh_agent import __version__
    m = bootstrap._read(bootstrap.marker_path())
    m.update(to_version=__version__, attempts=3)
    bootstrap._write(bootstrap.marker_path(), m)
    monkeypatch.setattr(subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    assert bootstrap.main(["--x"]) == 75


def test_bootstrap_import_error_of_real_main_counts_attempt(state, monkeypatch):
    from pfh_agent import __version__
    bootstrap.write_marker("0.0.1", __version__)
    monkeypatch.setitem(sys.modules, "pfh_agent.app", None)  # import raises ImportError
    assert bootstrap.main([]) == 1
    assert bootstrap._read(bootstrap.marker_path())["attempts"] == 1


def test_bootstrap_runs_real_main(state, monkeypatch):
    import pfh_agent.app as app
    monkeypatch.setattr(app, "main", lambda argv=None: 42)
    assert bootstrap.main([]) == 42


def test_wheel_cache_pruned_to_two(state):
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        p, _ = make_wheel(state, v)
        os.utime(p, (int(v.replace(".", "")), int(v.replace(".", ""))))
    bootstrap.prune_wheels(keep=("pfh_agent-1.0.0-py3-none-any.whl",))
    names = sorted(os.listdir(bootstrap.wheels_dir()))
    assert names == ["pfh_agent-1.0.0-py3-none-any.whl", "pfh_agent-1.2.0-py3-none-any.whl"]


def test_apply_caches_wheel_writes_marker_with_previous(state, monkeypatch):
    data = b"new wheel"
    sha = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(selfupdate, "download", lambda url, dest: (open(dest, "wb").write(data), sha)[1])
    monkeypatch.setattr(selfupdate, "pip_install", lambda p: None)
    selfupdate.apply("https://hub.example.com", "1.2.0", sha, "1.1.0")  # first update: no previous wheel
    m = bootstrap._read(bootstrap.marker_path())
    assert m["to_version"] == "1.2.0" and m["from_version"] == "1.1.0" and m["prev_wheel"] == ""
    assert os.path.isfile(bootstrap.wheel_path("1.2.0"))
    selfupdate.apply("https://hub.example.com", "1.3.0", sha, "1.2.0")  # now 1.2.0 is cached
    m = bootstrap._read(bootstrap.marker_path())
    assert m["prev_wheel"] == bootstrap.wheel_path("1.2.0") and m["prev_sha256"] == sha
    assert len([n for n in os.listdir(bootstrap.wheels_dir()) if n.endswith(".whl")]) == 2


def test_hello_clears_marker_and_reports_rollback(state):
    a = make_agent(state, FakeBackend())
    from pfh_agent import __version__
    bootstrap.write_marker("0.0.1", __version__)
    bootstrap._write(bootstrap.block_path(), {"version": "9.9.9", "at": 1e12, "message": "Bản 9.9.9 lỗi khi khởi động, đã quay về 1.1.0",
                                              "reported": False})
    asyncio.run(a._after_hello())
    assert not os.path.exists(bootstrap.marker_path())
    assert a.sent == [{"type": "update_result", "ok": False, "version": __version__,
                       "error": "Bản 9.9.9 lỗi khi khởi động, đã quay về 1.1.0"}]
    asyncio.run(a._after_hello())
    assert len(a.sent) == 1


def test_blocked_version_refused_with_update_result(state):
    a = make_agent(state, FakeBackend())
    a.cfg.server = "https://hub.example.com"
    import time
    bootstrap._write(bootstrap.block_path(), {"version": "9.9.9", "at": time.time(), "message": "Bản 9.9.9 lỗi khi khởi động, đã quay về 1.1.0"})
    asyncio.run(a._on_update({"type": "update", "version": "9.9.9", "wheel_sha256": "a" * 64}))
    assert a.sent[0]["ok"] is False and "đã quay về" in a.sent[0]["error"]
    assert a._pending_update is None


def test_untrusted_or_foreign_rollback_inputs_are_ignored(state, monkeypatch):
    calls = []
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda a, **k: calls.append(a) or type("P", (), {"returncode": 0})())
    prev, sha = make_wheel(state, "1.0.0")
    # world-writable marker: ignored entirely
    bootstrap.write_marker("1.0.0", "1.1.0", prev, sha)
    os.chmod(bootstrap.marker_path(), 0o666)
    assert bootstrap._read(bootstrap.marker_path()) is None
    # wheel outside the cache, or no recorded hash: not installed
    other = os.path.join(str(state), "evil.whl")
    open(other, "wb").write(b"x")
    os.chmod(other, 0o600)
    for m in ({"from_version": "1.0.0", "to_version": "1.1.0", "prev_wheel": other, "prev_sha256": sha},
              {"from_version": "1.0.0", "to_version": "1.1.0", "prev_wheel": prev, "prev_sha256": ""}):
        assert bootstrap._rollback(dict(m), "1.1.0") is False
    assert calls == []


def test_interactive_root_skips_startup_check(monkeypatch):
    monkeypatch.setattr(bootstrap.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    assert bootstrap._interactive_root()
    monkeypatch.setenv("INVOCATION_ID", "abc")
    assert not bootstrap._interactive_root()


def test_remember_records_verified_sha(state, tmp_path):
    from pfh_agent import selfupdate
    import hashlib as _h
    old = tmp_path / "old.whl"
    old.write_bytes(b"old-wheel")
    selfupdate._remember(str(old), "1.0.0", "0.9.0", _h.sha256(b"old-wheel").hexdigest())
    new = tmp_path / "new.whl"
    new.write_bytes(b"new-wheel")
    selfupdate._remember(str(new), "1.1.0", "1.0.0", _h.sha256(b"new-wheel").hexdigest())
    m = bootstrap._read(bootstrap.marker_path())
    assert m["prev_wheel"] == bootstrap.wheel_path("1.0.0") and m["prev_sha256"] == _h.sha256(b"old-wheel").hexdigest()
    # cached wheel swapped after caching: its recorded sha no longer matches -> no rollback target
    with open(bootstrap.wheel_path("1.1.0"), "wb") as f:
        f.write(b"tampered")
    selfupdate._remember(str(new), "1.2.0", "1.1.0", _h.sha256(b"new-wheel").hexdigest())
    m = bootstrap._read(bootstrap.marker_path())
    assert m["prev_wheel"] == "" and m["prev_sha256"] == ""


def _fake_pip(monkeypatch):
    calls = []
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda a, **k: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    return calls


def test_rollback_installs_hashed_private_copy(state, monkeypatch):
    prev, sha = make_wheel(state, "1.0.0", b"good")
    seen = {}

    def run(a, **k):
        seen["path"] = a[-1]
        seen["data"] = open(a[-1], "rb").read()
        seen["mode"] = os.stat(os.path.dirname(a[-1])).st_mode & 0o777
        return subprocess.CompletedProcess(a, 0, "", "")
    monkeypatch.setattr(bootstrap.subprocess, "run", run)
    assert bootstrap._rollback({"from_version": "1.0.0", "to_version": "1.1.0", "prev_wheel": prev, "prev_sha256": sha}, "1.1.0")
    assert seen["data"] == b"good" and seen["mode"] == 0o700 and seen["path"] != prev
    assert not os.path.exists(os.path.dirname(seen["path"]))  # temp copy removed


def test_symlinked_state_dir_is_not_trusted(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    (real / "pending.json").write_text('{"to_version": "9"}')
    os.chmod(real / "pending.json", 0o600)
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setattr(bootstrap, "default_state_path", lambda: str(link / "state.json"))
    assert bootstrap.state_trusted() is False
    assert bootstrap._read(bootstrap.marker_path()) is None
    assert bootstrap.startup_check("9") is False


def test_group_writable_wheels_dir_or_state_dir_rejected(state, monkeypatch):
    calls = _fake_pip(monkeypatch)
    prev, sha = make_wheel(state, "1.0.0")
    m = {"from_version": "1.0.0", "to_version": "1.1.0", "prev_wheel": prev, "prev_sha256": sha}
    os.chmod(os.path.dirname(prev), 0o775)
    assert bootstrap._rollback(dict(m), "1.1.0") is False
    os.chmod(os.path.dirname(prev), 0o755)
    bootstrap.write_marker("1.0.0", "1.1.0", prev, sha)
    os.chmod(str(state), 0o770)
    assert bootstrap._read(bootstrap.marker_path()) is None
    assert bootstrap._rollback(dict(m), "1.1.0") is False
    assert calls == []
    os.chmod(str(state), 0o700)
    assert bootstrap._rollback(dict(m), "1.1.0") is True
    assert len(calls) == 1


def test_symlinked_state_file_is_not_opened(state):
    target = state / "elsewhere.json"
    target.write_text('{"to_version": "1.1.0"}')
    os.chmod(target, 0o600)
    os.symlink(target, bootstrap.marker_path())
    assert bootstrap._read(bootstrap.marker_path()) is None
