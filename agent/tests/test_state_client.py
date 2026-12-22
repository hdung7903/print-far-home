import asyncio
import json
import os
from types import SimpleNamespace

from pfh_agent import client as cl
from pfh_agent.backends import cups as c
from pfh_agent.backends.base import Backend
from pfh_agent.state import JobStore, default_state_path


class FakeBackend(Backend):
    def __init__(self, state="printing"):
        self.state, self.canceled, self.msg = state, [], ""

    def list_printers(self): return []
    def print_pdf(self, *a, **k): return "Q-1"
    def print_test_page(self, p): return "Q-1"
    def job_state(self, h): return self.state
    def job_message(self, h): return self.msg
    def cancel(self, h): self.canceled.append(h)
    def import_handle(self, rec): return rec if isinstance(rec, str) else None


def make_agent(tmp_path, backend):
    a = cl.Agent(SimpleNamespace(server="http://x", token="t"), backend,
                 JobStore(str(tmp_path / "state.json")))
    a.sent = []

    async def send(m): a.sent.append(m)
    a._send = send
    return a


def test_store_atomic_write_and_remove(tmp_path):
    p = tmp_path / "sub" / "state.json"
    s = JobStore(str(p))
    s.put("j1", "Q-1")
    assert json.loads(p.read_text())["jobs"] == {"j1": "Q-1"}
    assert JobStore(str(p)).get("j1") == "Q-1"
    assert [f for f in os.listdir(p.parent) if f.endswith(".tmp")] == []
    s.remove("j1")
    assert JobStore(str(p)).get("j1") is None
    p.write_text("garbage")
    assert JobStore(str(p)).get("x") is None


def test_default_state_path_uses_state_directory(tmp_path):
    assert default_state_path({"STATE_DIRECTORY": str(tmp_path / "sd")}, "posix") == str(tmp_path / "sd" / "state.json")
    assert default_state_path({"LOCALAPPDATA": str(tmp_path)}, "windows") == str(tmp_path / "pfh-agent" / "state.json")


def test_cancel_unknown_without_state(tmp_path):
    a = make_agent(tmp_path, FakeBackend())
    asyncio.run(a._on_cancel("j1"))
    assert a.sent[0]["status"] == "failed" and "khởi động lại" in a.sent[0]["message"]


def test_cancel_unknown_with_active_handle(tmp_path):
    b = FakeBackend("printing")
    a = make_agent(tmp_path, b)
    a.store.put("j1", "Q-1")
    asyncio.run(a._on_cancel("j1"))
    assert b.canceled == ["Q-1"] and a.sent[0]["status"] == "canceled"
    assert a.store.get("j1") is None


def test_cancel_unknown_already_finished(tmp_path):
    b = FakeBackend("completed")
    a = make_agent(tmp_path, b)
    a.store.put("j1", "Q-1")
    asyncio.run(a._on_cancel("j1"))
    assert b.canceled == [] and a.sent[0]["status"] == "completed"


def test_resume_reattaches_and_unknown_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "JOB_POLL", 0.01)
    b = FakeBackend("completed")
    a = make_agent(tmp_path, b)
    a.store.put("j1", "Q-1")

    async def go():
        await a._on_job({"job_id": "j1", "resume": True})
        await a.jobs["j1"].task
        await a._on_job({"job_id": "j2", "resume": True})
    asyncio.run(go())
    st = [(m["job_id"], m["status"]) for m in a.sent]
    assert st == [("j1", "printing"), ("j1", "completed"), ("j2", "failed")]
    assert a.store.get("j1") is None


def test_tagged_title_and_serialless_dedup():
    t = c.tagged_title("x" * 300, "abc123")
    assert len(t) == 200 and t.endswith(" [pfh:abc123]")
    assert "-t" in c.build_lp_args("Q", "/f.pdf", t, {})
    q = {"Brother_HL": "usb://Brother/HL-L2321D%20series"}
    u1 = "usb://Brother/HL-L2321D%20series?serial=AAA"
    u2 = "usb://Brother/HL-L2321D%20series?serial=BBB"
    assert c.find_existing_queue(u1, q, 1) == "Brother_HL"
    assert c.find_existing_queue(u1, q, 2) is None
    assert c.find_existing_queue(u2, q, 2) is None
    assert c.find_existing_queue(u2, {"A": u1}, 2) is None
    assert c.find_existing_queue(u1, {"A": u1}, 2) == "A"


def test_store_prunes_old_entries_and_corrupt(tmp_path, caplog):
    import time
    p = tmp_path / "state.json"
    now = time.time()
    p.write_text(json.dumps({"jobs": {"old": "Q-1", "new": "Q-2", "legacy": "Q-3"},
                             "ts": {"old": now - 10 * 3600, "new": now - 60}}))
    os.utime(p, (now - 10 * 3600, now - 10 * 3600))
    s = JobStore(str(p))
    assert s.get("old") is None and s.get("new") == "Q-2" and s.get("legacy") is None  # legacy -> mtime
    assert "old" not in json.loads(p.read_text())["jobs"]
    p.write_text("{not json")
    with caplog.at_level("WARNING"):
        assert JobStore(str(p)).get("new") is None
    assert "state rỗng" in caplog.text


def test_printing_message_refresh_throttled_and_cleared(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "JOB_POLL", 0.01)
    clock = [1000.0]
    monkeypatch.setattr(cl.time, "time", lambda: clock[0])
    b = FakeBackend("printing")
    a = make_agent(tmp_path, b)
    run = cl.JobRun("j9")
    run.handle = "Q-1"
    a.jobs["j9"] = run
    seq = ["", "hết giấy", "hết giấy", "offline", "offline", "", "done"]
    n = {"i": 0}

    def jm(h):
        return seq[min(n["i"], len(seq) - 1)]
    b.job_message = jm

    def js(h):
        i = n["i"]
        n["i"] += 1
        clock[0] += 3.0
        if i >= len(seq) - 1:
            return "completed"
        return "printing"
    b.job_state = js
    asyncio.run(a._monitor(run))
    msgs = [m["message"] for m in a.sent if m["status"] == "printing"]
    # "hết giấy" first (t>=10 since start), "offline" refreshed only 10 s later is throttled, clearing is immediate
    assert msgs == ["hết giấy", "Đang in"]   # offline throttled (<10 s), clearing immediate
