from pfh_agent.backends import cups as c
from pfh_agent.backends import windows as w

LPQ = """root: active                   [job 5 localhost]
        doc.pdf [pfh:abc123]                1024 bytes
root: 1st                      [job 6 localhost]
        a.pdf, b.pdf [pfh:zzz]              2048 bytes
        other.pdf                           10 bytes
"""


def test_parse_lpq_jobs():
    j = c.parse_lpq_jobs(LPQ)
    assert set(j) == {5, 6}
    assert "[pfh:abc123]" in j[5] and "[pfh:zzz]" in j[6]
    assert c.parse_lpq_jobs("no entries\n") == {}


def _fake_run(lpq_out, completed_out=""):
    def run(args, timeout=30, check=True):
        return 0, (lpq_out if args[0] == "lpq" else completed_out), ""
    return run


def test_verify_job_tag(monkeypatch):
    monkeypatch.setattr(c, "run", _fake_run(LPQ))
    assert c.verify_job_tag("Q-5", "abc123")
    assert not c.verify_job_tag("Q-5", "other")      # tag mismatch (job id reused by someone else)
    assert not c.verify_job_tag("Q-5", "")
    assert not c.verify_job_tag("Q-9", "abc123")     # not listed, not completed
    done = "Q-9 root 1024 Mon Jan 1 00:00:00 2026\n\tStatus: job-completed-successfully\n"
    monkeypatch.setattr(c, "run", _fake_run(LPQ, done))
    assert c.verify_job_tag("Q-9", "abc123")


def test_cups_import_export(monkeypatch):
    monkeypatch.setattr(c, "run", _fake_run(LPQ))
    b = c.CupsBackend(auto_setup=False)
    assert b.import_handle("Q-5") is None            # legacy bare string never trusted
    rec = {"handle": "Q-5", "job_id": "abc123", "queue": "Q", "submitted_at": 1.0}
    assert b.import_handle(rec) == "Q-5"
    assert b.export_handle("Q-5")["job_id"] == "abc123"
    assert b.import_handle(dict(rec, job_id="nope")) is None


JOBS = [{"JobId": 7, "pDocument": "pfh-abc.pdf"}, {"JobId": 8, "pDocument": "report.docx"}]


def test_windows_import_filters_by_document(monkeypatch):
    b = w.WindowsBackend()
    monkeypatch.setattr(b, "_enum_jobs", lambda p: JOBS)
    rec = {"printer": "P", "spool_ids": [7, 8, 9], "tag": "pfh-abc", "title": "t"}
    job = b.import_handle(rec)
    assert job.spool_ids == {7}                      # 8 reused by foreign doc, 9 gone
    assert b.import_handle(dict(rec, spool_ids=[])) is None   # nothing recorded -> unknown
    assert b.import_handle(dict(rec, tag="")) is None
    assert b.import_handle({"printer": "P", "spool_ids": [7]}) is None  # legacy
    assert b.export_handle(job)["tag"] == "pfh-abc"


def test_windows_import_foreign_only_is_not_cancelled(monkeypatch):
    b = w.WindowsBackend()
    monkeypatch.setattr(b, "_enum_jobs", lambda p: [{"JobId": 8, "pDocument": "report.docx"}])
    job = b.import_handle({"printer": "P", "spool_ids": [8], "tag": "pfh-abc"})
    assert job.spool_ids == set()
