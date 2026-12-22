import asyncio
import hashlib
import time

from pfh_agent import __main__ as entry
from pfh_agent import selfupdate
from pfh_agent.client import JobRun

from test_state_client import FakeBackend, make_agent

DATA = b"fake tarball"
SHA = hashlib.sha256(DATA).hexdigest()


def msg(sha=SHA, **kw):
    return {"type": "update", "version": "9.9.9", "url": "http://hub/agent/pfh_agent.tar.gz", "sha256": sha, **kw}


def setup(tmp_path, monkeypatch, pip_error=None):
    a = make_agent(tmp_path, FakeBackend())
    a.backoff_path = str(tmp_path / "update.json")
    calls = []

    def fake_download(url, dest):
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


def test_apply_rejects_bad_hash_and_url():
    for url, sha in (("ftp://x", SHA), ("http://x", "zz")):
        try:
            selfupdate.apply(url, sha)
        except selfupdate.UpdateError:
            continue
        raise AssertionError("expected UpdateError")
