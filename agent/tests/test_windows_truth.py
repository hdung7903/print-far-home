"""Windows backend honesty: job_state never says 'completed' without proof of a spool job; logging; driver flag."""
import io
import os
import logging
import sys

from pfh_agent.backends import windows as w
from pfh_agent.diagnostics.common import generic_driver_flag


class Proc:
    def __init__(self, rc=0):
        self.rc = rc

    def poll(self):
        return self.rc

    def kill(self):
        self.rc = -9


def make(monkeypatch, snapshots, tag="pfh-j1"):
    """snapshots: list of EnumJobs results, consumed per call (the last one repeats)."""
    b = w.WindowsBackend()
    calls = {"n": 0}

    def enum(printer):
        i = min(calls["n"], len(snapshots) - 1)
        calls["n"] += 1
        return snapshots[i]
    monkeypatch.setattr(b, "_enum_jobs", enum)
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    job = w.WinJob("P", "t", Proc(0), set(), tag=tag)
    return b, job


def test_no_spool_job_ever_fails_after_grace(monkeypatch):
    b, job = make(monkeypatch, [[]])
    clock = [1000.0]
    monkeypatch.setattr(w.time, "time", lambda: clock[0])
    job.started = clock[0]
    # FAST_WINDOW loop uses the (frozen) clock, make sleep advance it
    monkeypatch.setattr(w.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    assert b.job_state(job) == "printing"            # fast window exhausted, still within the grace
    clock[0] += w.NO_JOB_GRACE - 5
    assert b.job_state(job) == "printing"
    clock[0] += 10
    assert b.job_state(job) == "failed"
    assert job.message == w.NO_SPOOL_MSG
    assert "SumatraPDF không gửi được trang nào" in b.job_message(job)


def test_fast_poll_catches_short_lived_job(monkeypatch):
    # empty on the first enumeration, our job appears during the fast window, then drains
    b, job = make(monkeypatch, [[], [{"JobId": 5, "pDocument": "pfh-j1.pdf", "Status": 0}], []])
    assert b.job_state(job) == "printing"            # job seen and still queued
    assert job.seen_spool and job.spool_ids == {5}
    assert b.job_state(job) == "completed"


def test_normal_flow_completes_when_spool_drains(monkeypatch):
    b, job = make(monkeypatch, [[{"JobId": 9, "pDocument": "pfh-j1.pdf", "Status": 0}], []])
    assert b.job_state(job) == "printing"
    assert b.job_state(job) == "completed"


def test_jobs_seen_while_sumatra_runs_count(monkeypatch):
    b, job = make(monkeypatch, [[{"JobId": 3, "pDocument": "pfh-j1.pdf", "Status": 0}], []])
    job.proc = Proc(None)
    clock = [0.0]
    monkeypatch.setattr(w.time, "time", lambda: clock[0])
    monkeypatch.setattr(w.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    assert b.job_state(job) == "printing" and job.seen_spool
    assert clock[0] <= w.RUN_SAMPLE_WINDOW + w.FAST_STEP   # bounded sampling
    job.proc = Proc(0)
    assert b.job_state(job) == "completed"


def test_foreign_job_is_not_ours(monkeypatch):
    b, job = make(monkeypatch, [[{"JobId": 4, "pDocument": "other.doc", "Status": 0}]])
    job.before_ids = {4}
    b.job_state(job)
    assert not job.seen_spool and job.spool_ids == set()


def test_resumed_job_with_drained_spool_completes(monkeypatch):
    b = w.WindowsBackend()
    monkeypatch.setattr(b, "_enum_jobs", lambda p: [{"JobId": 7, "pDocument": "pfh-abc.pdf", "Status": 0}])
    job = b.import_handle({"printer": "P", "spool_ids": [7], "tag": "pfh-abc"})
    assert job.seen_spool
    monkeypatch.setattr(b, "_enum_jobs", lambda p: [])
    assert b.job_state(job) == "completed"


def test_error_status_surfaces_as_message(monkeypatch):
    b, job = make(monkeypatch, [[{"JobId": 5, "pDocument": "pfh-j1.pdf", "Status": 0x40 | 0x2}]])
    assert b.job_state(job) == "printing"            # still queued: keep the timeout behaviour
    assert "hết giấy" in job.message and "lỗi" in job.message
    assert b.job_problem(0) == ""
    assert "offline" in b.job_problem(0x20) and "người dùng" in b.job_problem(0x400)


def test_nonzero_exit_fails(monkeypatch):
    b, job = make(monkeypatch, [[]])
    job.proc = Proc(3)
    job.errfile = io.BytesIO(b"boom")
    assert b.job_state(job) == "failed" and "boom" in job.message


def test_generic_driver_flag():
    f = generic_driver_flag("Brother HL-L2360D series", "Brother Laser Type1 Class Driver")
    assert f["driver_generic"] is True
    assert "HL-L2360D" in f["driver_hint"] and "support.brother.com" in f["driver_hint"]
    assert generic_driver_flag("Brother HL-L2360D series", "Brother HL-L2360D series") == {}
    assert generic_driver_flag("X", "") == {}


def test_logging_file_and_redaction(monkeypatch, tmp_path):
    from pfh_agent import app
    monkeypatch.setattr(app.sys, "platform", "win32")
    monkeypatch.setattr(app, "log_file_path", lambda: str(tmp_path / "agent.log"))
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        redact = app.setup_logging()
        redact.secrets.append("SECRET-TOKEN-123")
        logging.getLogger("pfh_agent.t").info("hello %s", "SECRET-TOKEN-123")
        for h in root.handlers:
            h.flush()
        text = (tmp_path / "agent.log").read_text(encoding="utf-8")
        assert "hello ***" in text and "SECRET" not in text
    finally:
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)
                h.close()


def test_logging_without_stderr(monkeypatch, tmp_path):
    from pfh_agent import app
    monkeypatch.setattr(app.sys, "stderr", None)
    monkeypatch.setattr(app.sys, "platform", "linux")
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        app.setup_logging()                          # pythonw: no stderr, must not blow up
        logging.getLogger("x").info("fine")
    finally:
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)


def test_redaction_covers_tracebacks():
    import logging
    from pfh_agent import app
    redact = app._Redact()
    redact.secrets.append("SEKRET-TOKEN")
    fmt = app._RedactFormatter("%(message)s", redact)
    try:
        raise RuntimeError("boom SEKRET-TOKEN")
    except RuntimeError:
        import sys
        rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    out = fmt.format(rec)
    assert "SEKRET-TOKEN" not in out and "***" in out


def test_foreign_job_after_exit_cannot_fake_success_and_is_not_cancelled(monkeypatch):
    stranger = {"JobId": 77, "pDocument": "someone-else.docx", "Status": 0}
    b, job = make(monkeypatch, [[stranger]])
    clock = [0.0]
    monkeypatch.setattr(w.time, "time", lambda: clock[0])
    monkeypatch.setattr(w.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    assert b.job_state(job) == "printing"
    assert job.spool_ids == set() and not job.seen_spool
    deleted = []
    class FW:
        JOB_CONTROL_DELETE = 5
        @staticmethod
        def OpenPrinter(n): return 1
        @staticmethod
        def ClosePrinter(h): pass
        @staticmethod
        def SetJob(h, jid, *a): deleted.append(jid)
    monkeypatch.setattr(w, "win32print", FW)
    b._enum_jobs = lambda p: [stranger]
    b.cancel(job)
    assert deleted == []
    clock[0] += w.NO_JOB_GRACE + 1
    job2 = w.WinJob("P", "t", Proc(0), set(), tag="pfh-j1")
    b._enum_jobs = lambda p: [stranger]
    job2.exited_at = clock[0] - w.NO_JOB_GRACE - 1
    assert b.job_state(job2) == "failed" and job2.message == w.NO_SPOOL_MSG


def test_untagged_new_job_adopted_only_while_running(monkeypatch):
    j = {"JobId": 3, "pDocument": "weird name", "Status": 0}
    b, job = make(monkeypatch, [[j]])
    job.proc = Proc(None)
    b._observe(job)
    assert job.spool_ids == {3}


def test_cancel_deletes_only_ours(monkeypatch):
    ours = {"JobId": 5, "pDocument": "pfh-j1.pdf", "Status": 0}
    other = {"JobId": 6, "pDocument": "other.pdf", "Status": 0}
    b, job = make(monkeypatch, [[ours, other]])
    job.proc = Proc(0)
    deleted = []
    class FW:
        JOB_CONTROL_DELETE = 5
        @staticmethod
        def OpenPrinter(n): return 1
        @staticmethod
        def ClosePrinter(h): pass
        @staticmethod
        def SetJob(h, jid, *a): deleted.append(jid)
    monkeypatch.setattr(w, "win32print", FW)
    b.cancel(job)
    assert deleted == [5]


def test_job_vanishing_after_error_or_delete_fails(monkeypatch):
    for st in (0x4, 0x100, 0x2, 0x40 | 0x4):
        b, job = make(monkeypatch, [[{"JobId": 5, "pDocument": "pfh-j1.pdf", "Status": st}], []])
        assert b.job_state(job) == "printing"
        assert b.job_state(job) == "failed", st
        assert job.message
    # printed + deleting (normal teardown) is fine
    b, job = make(monkeypatch, [[{"JobId": 5, "pDocument": "pfh-j1.pdf", "Status": 0x80 | 0x4}], []])
    b.job_state(job)
    assert b.job_state(job) == "completed"


def test_paused_bit_message():
    assert "tạm dừng" in w.WindowsBackend.job_problem(0x1)


def test_supervised_win32_skips_stderr_handler(monkeypatch, tmp_path):
    from pfh_agent import app
    monkeypatch.setattr(app.sys, "platform", "win32")
    monkeypatch.setenv("PFH_SUPERVISED", "1")
    monkeypatch.setattr(app, "log_file_path", lambda: str(tmp_path / "agent.log"))
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        app.setup_logging()
        new = [h for h in root.handlers if h not in before]
        assert new and all(not (type(h) is logging.StreamHandler) for h in new)
        assert any(isinstance(h, app._SafeRotatingFileHandler) for h in new)
    finally:
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)
                h.close()


def test_rotation_failure_falls_back_once(monkeypatch, tmp_path):
    from pfh_agent import app
    h = app._SafeRotatingFileHandler(str(tmp_path / "agent.log"), maxBytes=50, backupCount=3, encoding="utf-8")
    def deny(*a, **k):
        raise PermissionError("held by old supervisor")
    monkeypatch.setattr(os, "rename", deny)
    monkeypatch.setattr(os, "replace", deny, raising=False)
    lg = logging.Logger("t")
    lg.addHandler(h)
    for i in range(10):
        lg.warning("line %d %s", i, "x" * 40)         # must not raise / print tracebacks
    h.close()
    assert (tmp_path / ("agent.%d.log" % os.getpid())).exists()


def test_transient_problem_then_vanish_counts_as_printed(monkeypatch):
    # paper out, user refills, the page prints between two polls: not a failure (no duplicate reprint)
    b, job = make(monkeypatch, [[{"JobId": 5, "pDocument": "pfh-j1.pdf", "Status": 0x40}], []])
    assert b.job_state(job) == "printing"
    assert b.job_state(job) == "completed"


def _fake_win32print(monkeypatch, deleted):
    class FW:
        JOB_CONTROL_DELETE = 5
        @staticmethod
        def OpenPrinter(n): return 1
        @staticmethod
        def ClosePrinter(h): pass
        @staticmethod
        def SetJob(h, jid, *a): deleted.append(jid)
    monkeypatch.setattr(w, "win32print", FW)


def test_cancel_while_running_does_not_adopt_strangers(monkeypatch):
    ours = {"JobId": 5, "pDocument": "pfh-j1.pdf", "Status": 0}
    other = {"JobId": 6, "pDocument": "Word - report.docx", "Status": 0}
    b, job = make(monkeypatch, [[ours, other]])
    job.proc = Proc(None)  # Sumatra still running
    deleted = []
    _fake_win32print(monkeypatch, deleted)
    b.cancel(job)
    assert deleted == [5]


def test_cancel_never_deletes_untagged_jobs(monkeypatch):
    # an untagged job adopted while Sumatra ran may be a stranger's print: cancel must leave it alone
    untagged = {"JobId": 7, "pDocument": "Trang in thu", "Status": 0}
    b, job = make(monkeypatch, [[untagged], [untagged]])
    job.proc = Proc(None)
    b.job_state(job)
    assert 7 in job.spool_ids
    deleted = []
    _fake_win32print(monkeypatch, deleted)
    b.cancel(job)
    assert deleted == []


def test_other_users_document_name_is_never_logged(monkeypatch, caplog):
    stranger = {"JobId": 77, "pDocument": "Bang-luong-thang-12.xlsx", "Status": 0}
    b, job = make(monkeypatch, [[stranger]])
    job.proc = Proc(0)  # exited: strangers are not adopted
    with caplog.at_level(logging.INFO):
        b.job_state(job)
        b.job_state(job)
    text = caplog.text
    assert "Bang-luong" not in text and "xlsx" not in text
    assert text.count("Spool job 77: document=<khác, 24 ký tự>") == 1  # id + length only, once
    ours = {"JobId": 5, "pDocument": "pfh-j1.pdf", "Status": 0}
    b, job = make(monkeypatch, [[ours]])
    caplog.clear()
    with caplog.at_level(logging.INFO):
        b.job_state(job)
    assert "pfh-j1.pdf" in caplog.text  # tagged jobs keep the full name
