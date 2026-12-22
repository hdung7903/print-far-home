import asyncio
import hashlib
import time

from pfh_agent import app as entry, bootstrap
from pfh_agent import selfupdate
from pfh_agent.client import JobRun

from test_state_client import FakeBackend, make_agent

DATA = b"fake tarball"
SHA = hashlib.sha256(DATA).hexdigest()


def msg(sha=SHA, **kw):
    return {"type": "update", "version": "9.9.9", "url": "http://evil/x.tar.gz", "sha256": sha, "wheel": "pfh_agent-9.9.9-py3-none-any.whl",
            "wheel_sha256": sha, **kw}


urls = []


def setup(tmp_path, monkeypatch, pip_error=None):
    a = make_agent(tmp_path, FakeBackend())
    a.backoff_path = str(tmp_path / "update.json")
    a.cfg.server = "https://hub.example.com"
    calls = []

    def fake_download(url, dest):
        urls.append(url)
        open(dest, "wb").write(DATA)
        return hashlib.sha256(DATA).hexdigest()

    def fake_pip(path):
        calls.append(path)
        if pip_error:
            raise selfupdate.UpdateError(pip_error)

    monkeypatch.setattr(selfupdate, "download", fake_download)
    monkeypatch.setattr(selfupdate, "pip_install", fake_pip)
    return a, calls


async def settle(a):
    while a._bg:
        await asyncio.gather(*list(a._bg))


def test_success_reports_and_requests_restart(tmp_path, monkeypatch):
    a, calls = setup(tmp_path, monkeypatch)

    async def go():
        await a._handle(msg())
        await settle(a)
    asyncio.run(go())
    assert len(calls) == 1
    res = [m for m in a.sent if m["type"] == "update_result"]
    assert res == [{"type": "update_result", "ok": True, "version": "9.9.9", "error": ""}]
    assert a.restart_requested
    assert entry.RESTART_EXIT_CODE == 75


def test_sha_mismatch_rejected(tmp_path, monkeypatch):
    a, calls = setup(tmp_path, monkeypatch)

    async def go():
        await a._handle(msg(sha="0" * 64))
        await settle(a)
    asyncio.run(go())
    assert calls == []
    r = [m for m in a.sent if m["type"] == "update_result"][0]
    assert r["ok"] is False and "SHA-256" in r["error"]
    assert not a.restart_requested
    assert selfupdate.backoff_active(a.backoff_path)


def test_busy_defers_until_idle(tmp_path, monkeypatch):
    a, calls = setup(tmp_path, monkeypatch)
    run = JobRun("j1")
    run.status = "printing"
    a.jobs["j1"] = run

    async def go():
        await a._handle(msg())
        await settle(a)
        assert calls == [] and a._pending_update is not None
        await a._status(run, "completed", "ok")
        await settle(a)
    asyncio.run(go())
    assert len(calls) == 1 and a.restart_requested


def test_pip_failure_keeps_old_version_and_backs_off(tmp_path, monkeypatch):
    a, calls = setup(tmp_path, monkeypatch, pip_error="pip lỗi")

    async def go():
        await a._handle(msg())
        await settle(a)
        await a._handle(msg())  # within 6 h: ignored
        await settle(a)
    asyncio.run(go())
    assert len(calls) == 1
    r = [m for m in a.sent if m["type"] == "update_result"]
    assert len(r) == 1 and r[0]["ok"] is False and "pip" in r[0]["error"]
    assert not a.restart_requested
    assert not selfupdate.backoff_active(a.backoff_path, time.time() + selfupdate.BACKOFF + 5)

    async def forced():
        await a._handle(msg(force=True))
        await settle(a)
    asyncio.run(forced())
    assert len(calls) == 2


def raises(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except selfupdate.UpdateError as e:
        return str(e)
    raise AssertionError("expected UpdateError")


def test_apply_rejects_bad_hash():
    assert "sha256" in raises(selfupdate.apply, "https://hub", "9.9.9", "zz", "1.0.0")


def test_url_from_own_server_not_hub_message(tmp_path, monkeypatch):
    urls.clear()
    a, calls = setup(tmp_path, monkeypatch)

    async def go():
        await a._handle(msg())
        await settle(a)
    asyncio.run(go())
    assert urls == ["https://hub.example.com/agent/pfh_agent-9.9.9-py3-none-any.whl"]


def test_refuses_insecure_server_and_lan_http(tmp_path, monkeypatch):
    for server in ("http://hub.lan:8000", "http://192.168.1.5"):
        a, calls = setup(tmp_path, monkeypatch)
        a.cfg.server = server

        async def go():
            await a._handle(msg(force=True))
            await settle(a)
        asyncio.run(go())
        r = [m for m in a.sent if m["type"] == "update_result"]
        assert calls == [] and r[0]["ok"] is False and r[0]["error"] == "Từ chối cập nhật qua kết nối không mã hoá"
    for ok in ("https://x.example.com", "http://100.100.1.2:8000", "http://[fd7a:115c:a1e0::1]", "http://127.0.0.1:8000", "http://localhost"):
        assert selfupdate.secure_server(ok), ok
    assert not selfupdate.secure_server("http://100.128.0.1")


def test_refuses_downgrade_and_same_even_forced(tmp_path, monkeypatch):
    from pfh_agent import __version__
    a, calls = setup(tmp_path, monkeypatch)

    async def go():
        await a._handle(msg(version="0.0.1", force=True))
        await settle(a)
    asyncio.run(go())
    r = [m for m in a.sent if m["type"] == "update_result"]
    assert calls == [] and r and r[0]["ok"] is False and "mới hơn" in r[0]["error"]
    assert selfupdate.is_newer("1.10.0", "1.9.9") and not selfupdate.is_newer("1.9.9", "1.10.0")
    assert not selfupdate.is_newer("1.1", "1.1.0") and not selfupdate.is_newer("garbage", "1.0.0")


def test_opt_out_refuses_forced_and_unforced(tmp_path, monkeypatch):
    for kw in ({}, {"force": True}):
        a, calls = setup(tmp_path, monkeypatch)
        a.cfg.auto_update = False

        async def go():
            await a._handle(msg(**kw))
            await settle(a)
        asyncio.run(go())
        r = [m for m in a.sent if m["type"] == "update_result"]
        assert calls == [] and r[0]["ok"] is False and "auto_update" in r[0]["error"]


def test_config_opt_out(tmp_path):
    from pfh_agent.config import load_config
    base = ["--server", "https://h", "--token", "t", "--config", str(tmp_path / "none.json")]
    assert load_config(base, {}).auto_update is True
    assert load_config(base + ["--no-auto-update"], {}).auto_update is False
    assert load_config(base, {"PFH_NO_AUTO_UPDATE": "1"}).auto_update is False
    f = tmp_path / "c.json"
    f.write_text('{"auto_update": false}')
    assert load_config(["--server", "https://h", "--token", "t", "--config", str(f)], {}).auto_update is False


def test_pip_args_no_deps_no_index_no_build(monkeypatch):
    args = selfupdate.pip_args("/tmp/x.whl")
    assert args[1:3] == ["-m", "pip"] and "--no-deps" in args and "--no-index" in args and args[-1] == "/tmp/x.whl"
    seen = []

    class P:
        returncode, stdout, stderr = 0, "", ""
    monkeypatch.setattr(selfupdate.subprocess, "run", lambda a, **k: seen.append(a) or P())
    monkeypatch.setattr(selfupdate, "check_deps", lambda p: None)
    selfupdate.pip_install("/tmp/x.whl")
    assert seen == [args]


def test_new_dependency_fails_clearly(tmp_path):
    import zipfile
    w = tmp_path / "pfh_agent-9.9.9-py3-none-any.whl"
    with zipfile.ZipFile(w, "w") as z:
        z.writestr("pfh_agent-9.9.9.dist-info/METADATA",
                   "Name: pfh-agent\nRequires-Dist: httpx\nRequires-Dist: some-brand-new-lib-xyz>=1\n"
                   "Requires-Dist: pywin32; sys_platform == 'win32'\n")
    msg_ = raises(selfupdate.check_deps, str(w))
    assert "some-brand-new-lib-xyz" in msg_ and "httpx" not in msg_ and "pywin32" not in msg_


def test_ts_net_name_needs_https_for_updates():
    from pfh_agent import selfupdate
    assert not selfupdate.secure_server("http://hub.tail1234.ts.net:8000")
    assert selfupdate.secure_server("https://hub.tail1234.ts.net")
    assert selfupdate.secure_server("http://100.101.102.103:8000")


def test_windows_supervisor_logs_child_output_to_state_dir(tmp_path, monkeypatch):
    import subprocess
    monkeypatch.setattr(bootstrap, "default_state_path", lambda: str(tmp_path / "state.json"))
    seen = []

    def fake_call(args, env=None, stdin=None, stdout=None, stderr=None):
        seen.append((stdout, stderr))
        stdout.write(b"child says hi\n")
        return 0
    monkeypatch.setattr(subprocess, "call", fake_call)
    assert bootstrap._supervise([]) == 0
    assert seen[0][0] is not subprocess.DEVNULL and seen[0][1] == subprocess.STDOUT
    assert (tmp_path / "agent-console.log").read_bytes() == b"child says hi\n"
