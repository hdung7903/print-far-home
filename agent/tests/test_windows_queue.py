"""Windows backend: queue-wait message, per-job timing log, SumatraPDF sanity check; client message flow."""
import asyncio
import logging
import os
from datetime import datetime, timedelta

import pytest

from pfh_agent import client as cl
from pfh_agent.backends import windows as w
from pfh_agent.backends.base import BackendError
from test_state_client import FakeBackend, make_agent
from test_windows_truth import Proc, make


def J(jid, doc, pos, status=0, sub=None):
    d = {"JobId": jid, "pDocument": doc, "Status": status, "Position": pos}
    if sub is not None:
        d["Submitted"] = sub
    return d


def test_count_ahead_by_position_and_ignores_finished():
    jobs = [J(1, "a", 1), J(2, "b", 2, status=0x80), J(3, "c", 3, status=0x4), J(4, "pfh-j1.pdf", 4), J(5, "d", 5)]
    assert w.WindowsBackend.count_ahead(jobs, {4}) == 1   # only job 1: 2 printed, 3 deleting, 5 behind us


def test_count_ahead_falls_back_to_submit_time():
    t0 = datetime(2026, 1, 1, 10, 0, 0)
    jobs = [J(1, "a", 0, sub=t0), J(2, "pfh-j1.pdf", 0, sub=t0 + timedelta(seconds=5)),
            J(3, "b", 0, sub=t0 + timedelta(seconds=9))]
    assert w.WindowsBackend.count_ahead(jobs, {2}) == 1


def test_waiting_message_then_normal_and_no_foreign_names(monkeypatch, caplog):
    secret = "SECRET-payroll.xlsx"
    snaps = [[J(1, secret, 1), J(2, "other.doc", 2), J(9, "pfh-j1.pdf", 3)],
             [J(2, "other.doc", 1), J(9, "pfh-j1.pdf", 2)],
             [J(9, "pfh-j1.pdf", 1)],
             []]
    b, job = make(monkeypatch, snaps)
    job.before_ids = {1, 2}
    with caplog.at_level(logging.INFO, logger="pfh_agent.windows"):
        assert b.job_state(job) == "printing" and job.message == "Đang chờ 2 lệnh in khác trong hàng đợi Windows"
        assert b.job_state(job) == "printing" and job.message == "Đang chờ 1 lệnh in khác trong hàng đợi Windows"
        assert b.job_state(job) == "printing" and job.message == ""
        assert b.job_state(job) == "completed"
    assert secret not in caplog.text and "other.doc" not in caplog.text
    assert job.max_ahead == 2


def test_error_status_beats_waiting_message(monkeypatch):
    b, job = make(monkeypatch, [[J(1, "x", 1), J(9, "pfh-j1.pdf", 2, status=0x40)]])
    job.before_ids = {1}
    b.job_state(job)
    assert "hết giấy" in job.message


def test_timing_line_logged_once(monkeypatch, caplog):
    clock = [100.0]
    snaps = [[J(1, "x", 1), J(9, "pfh-j1.pdf", 2)], [J(9, "pfh-j1.pdf", 1)], []]
    b, job = make(monkeypatch, snaps)
    monkeypatch.setattr(w.time, "time", lambda: clock[0])
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    job.started = 100.0
    job.title = "report.pdf"
    job.before_ids = {1}
    with caplog.at_level(logging.INFO, logger="pfh_agent.windows"):
        b.job_state(job)
        clock[0] += 4.0
        b.job_state(job)
        clock[0] += 3.0
        assert b.job_state(job) == "completed"   # reported in the same call that sees the job gone
    lines = [r.getMessage() for r in caplog.records if "timing:" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].startswith("Job report.pdf timing: sumatra_start→exit 0.0s, spool_seen +0.0s, left_queue +7.0s, total 7.0s")
    assert "behind_others 4.0s (max 1)" in lines[0] and "result=completed" in lines[0]


def test_timing_line_on_failure(monkeypatch, caplog):
    b, job = make(monkeypatch, [[]])
    job.proc = Proc(3)
    job.errfile = None
    with caplog.at_level(logging.INFO, logger="pfh_agent.windows"):
        assert b.job_state(job) == "failed"
    assert any("timing:" in r.getMessage() and "result=failed" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------- client message flow
def _run_monitor(tmp_path, monkeypatch, seq, step=1.0):
    """seq: list of (state, message) per poll; clock advances `step` per poll."""
    monkeypatch.setattr(cl, "JOB_POLL", 0.0)
    clock = [1000.0]
    monkeypatch.setattr(cl.time, "time", lambda: clock[0])
    b = FakeBackend()
    a = make_agent(tmp_path, b)
    run = cl.JobRun("j1")
    run.handle = "H"
    a.jobs["j1"] = run
    i = {"n": 0}

    def js(h):
        clock[0] += step
        return seq[min(i["n"], len(seq) - 1)][0]

    def jm(h):
        m = seq[min(i["n"], len(seq) - 1)][1]
        i["n"] += 1
        return m
    b.job_state, b.job_message = js, jm
    asyncio.run(a._monitor(run))
    return [(m["status"], m["message"]) for m in a.sent]


def W(n):
    return "Đang chờ %d lệnh in khác trong hàng đợi Windows" % n


def test_wait_message_sent_at_once_count_change_throttled_and_back_at_once(tmp_path, monkeypatch):
    seq = [("printing", "lỗi cũ"), ("printing", W(3)), ("printing", W(2)), ("printing", W(1)),
           ("printing", ""), ("completed", "")]
    out = _run_monitor(tmp_path, monkeypatch, seq)
    # the switch to waiting is immediate even <10 s after another message, N 3->2->1 is throttled,
    # switching back is immediate
    # (entering needs two consecutive polls, so W(3) is never shown on its own)
    assert out == [("printing", "lỗi cũ"), ("printing", W(2)), ("printing", "Đang in"), ("completed", "Đã in xong")]


def test_wait_count_refreshed_after_throttle_window(tmp_path, monkeypatch):
    seq = [("printing", W(3)), ("printing", W(2)), ("printing", W(1)), ("completed", "")]
    out = _run_monitor(tmp_path, monkeypatch, seq, step=6.0)
    assert out == [("printing", W(2)), ("completed", "Đã in xong")]   # W(1) is within 10 s of W(2): throttled


def test_first_poll_is_immediate(tmp_path, monkeypatch):
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)
    monkeypatch.setattr(cl.asyncio, "sleep", fake_sleep)
    out = _run_monitor(tmp_path, monkeypatch, [("completed", "")])
    assert out == [("completed", "Đã in xong")] and sleeps == []   # no poll delay before reporting a finished job


# ---------------------------------------------------------------- SumatraPDF sanity check
class FakeWin32api:
    def __init__(self, product="SumatraPDF", desc="SumatraPDF", missing=False):
        self.vals = {"ProductName": product, "FileDescription": desc}
        self.missing = missing
        self.calls = 0

    def GetFileVersionInfo(self, path, sub):
        self.calls += 1
        if self.missing:
            raise OSError("no version resource")
        if sub.endswith("Translation"):
            return [(0x409, 0x4B0)]
        return self.vals[sub.rsplit("\\", 1)[1]]


def exe(tmp_path, name="SumatraPDF.exe", size=2 * 1024 * 1024):
    p = tmp_path / name
    p.write_bytes(b"MZ" + b"\0" * size)
    return str(p)


def test_sumatra_ok_and_cached_per_path_mtime(monkeypatch, tmp_path):
    api = FakeWin32api()
    monkeypatch.setattr(w, "win32api", api)
    p = exe(tmp_path)
    b = w.WindowsBackend(sumatra=p)
    assert b.check_sumatra(p) == ""
    first = api.calls
    assert first > 0
    b.check_sumatra(p)
    assert api.calls == first                       # cached
    os.utime(p, (1, 1))                             # replaced file: checked again
    b.check_sumatra(p)
    assert api.calls > first


@pytest.mark.parametrize("api,size,word", [
    (FakeWin32api(product="Foo", desc="Bar"), 2 << 20, "không phải SumatraPDF"),
    (FakeWin32api(desc="SumatraPDF installer"), 2 << 20, "bộ cài đặt"),
    (FakeWin32api(missing=True), 2 << 20, "thông tin phiên bản"),
    (FakeWin32api(), 1000, "quá nhỏ"),
])
def test_sumatra_bad_copies_rejected(monkeypatch, tmp_path, api, size, word):
    monkeypatch.setattr(w, "win32api", api)
    p = exe(tmp_path, size=size)
    assert word in w.WindowsBackend(sumatra=p).check_sumatra(p)


def test_print_pdf_fails_clearly_on_bad_sumatra(monkeypatch, tmp_path):
    monkeypatch.setattr(w, "win32api", FakeWin32api(desc="SumatraPDF installer"))
    p = exe(tmp_path)
    b = w.WindowsBackend(sumatra=p)
    monkeypatch.setattr(b, "_sumatra_candidates", lambda: [p])
    with pytest.raises(BackendError) as e:
        b.print_pdf("P", str(tmp_path / "x.pdf"), {}, "t", "j1")
    assert "sumatrapdfreader.org" in str(e.value) and "install.ps1" in str(e.value)


def test_find_sumatra_skips_bad_and_uses_next_valid(monkeypatch, tmp_path):
    bad, good = exe(tmp_path, "bad.exe"), exe(tmp_path, "good.exe")

    class Api(FakeWin32api):
        def GetFileVersionInfo(self, path, sub):
            self.vals["FileDescription"] = "SumatraPDF installer" if path == bad else "SumatraPDF"
            return super().GetFileVersionInfo(path, sub)
    monkeypatch.setattr(w, "win32api", Api())
    b = w.WindowsBackend()
    monkeypatch.setattr(b, "_sumatra_candidates", lambda: [bad, good])
    assert b.find_sumatra() == good
    assert b.sumatra_rejected and b.sumatra_rejected[0][0] == bad


def test_no_pywin32_only_size_check(monkeypatch, tmp_path):
    monkeypatch.setattr(w, "win32api", None)
    p = exe(tmp_path)
    assert w.WindowsBackend().check_sumatra(p) == ""


def test_install_ps1_validates_sumatra():
    src = open(os.path.join(os.path.dirname(__file__), "..", "install.ps1"), encoding="utf-8").read()
    assert "function Test-SumatraExe" in src and "VersionInfo" in src
    head = src[src.index("$sumatra = Find-Sumatra"):].split("$dir = Join-Path")[0]
    assert "Install-SumatraPortable" in head


def test_sumatra_installer_filename_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(w, "win32api", FakeWin32api())
    p = exe(tmp_path, "SumatraPDF-3.6.1-install.exe")
    assert "install" in w.WindowsBackend().check_sumatra(p)


def test_no_spool_message_mentions_reinstall():
    assert "sumatrapdfreader.org" in w.NO_SPOOL_MSG and "install.ps1" in w.NO_SPOOL_MSG


def test_persist_writes_only_on_change(tmp_path):
    b = FakeBackend()
    handle = {"ids": [1]}
    b.export_handle = lambda h: dict(handle)
    a = make_agent(tmp_path, b)
    writes = []
    orig = a.store._write
    a.store._write = lambda: (writes.append(1), orig())[1]
    run = cl.JobRun("j1")
    run.handle = "H"
    for _ in range(5):
        a._persist(run)
    assert len(writes) == 1
    handle["ids"] = [1, 2]
    a._persist(run)
    a._persist(run)
    assert len(writes) == 2


def test_wait_flapping_sends_few_updates(tmp_path, monkeypatch):
    seq = [("printing", W(1) if i % 2 == 0 else "") for i in range(20)] + [("completed", "")]
    out = _run_monitor(tmp_path, monkeypatch, seq)
    assert [m for s_, m in out if s_ == "printing"] == []      # never two waiting polls in a row: nothing shown
    seq = [("printing", W(1) if i % 4 < 2 else "") for i in range(40)] + [("completed", "")]
    out = _run_monitor(tmp_path, monkeypatch, seq)
    assert len([1 for s_, m in out if s_ == "printing"]) <= 20     # at most one enter + one leave per 4 polls


def test_count_ahead_paused_retained_and_printing():
    jobs = [J(1, "a", 1, status=0x1), J(2, "b", 2, status=0x2000), J(3, "c", 3), J(4, "pfh-j1.pdf", 4)]
    assert w.WindowsBackend.count_ahead(jobs, {4}) == 1                  # paused and retained do not hold the queue
    jobs[3]["Status"] = 0x10
    assert w.WindowsBackend.count_ahead(jobs, {4}) == 0                  # ours is printing
    jobs = [J(1, "x", 1), J(2, "pfh-j1.pdf", 2), J(3, "pfh-j1-2.pdf", 3), J(4, "y", 4)]
    assert w.WindowsBackend.count_ahead(jobs, {2, 3}) == 1               # two spool ids of ours, one stranger ahead


def test_immediate_completion_after_sumatra_exit(monkeypatch):
    b, job = make(monkeypatch, [[]])
    cur = {"jobs": [J(5, "pfh-j1.pdf", 1)]}
    monkeypatch.setattr(b, "_enum_jobs", lambda p: cur["jobs"])
    job.proc = Proc(None)
    assert b.job_state(job) == "printing" and job.seen_spool       # seen while Sumatra runs
    job.proc = Proc(0)
    assert b.job_state(job) == "printing"                           # exited 0, still queued
    cur["jobs"] = []
    assert b.job_state(job) == "completed"                          # gone on the next poll: no grace wait
