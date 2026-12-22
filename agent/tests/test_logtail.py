import asyncio
import os

from pfh_agent import app as appmod
from pfh_agent import logtail
from tests.test_state_client import FakeBackend, make_agent


def _w(p, lines, enc="utf-8"):
    with open(p, "w", encoding=enc, newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def test_tail_default_and_clamp(tmp_path):
    p = str(tmp_path / "agent.log")
    _w(p, ["line %d" % i for i in range(2000)])
    r = logtail.read_logs(p)
    assert r["ok"] and r["path"] == p and r["error"] == ""
    ls = r["text"].split("\n")
    assert len(ls) == 300 and ls[-1] == "line 1999" and ls[0] == "line 1700"
    assert len(logtail.read_logs(p, 99999)["text"].split("\n")) == 1000
    assert len(logtail.read_logs(p, "junk")["text"].split("\n")) == 300
    assert len(logtail.read_logs(p, 0)["text"].split("\n")) == 1


def test_rotation_fallback(tmp_path):
    p = str(tmp_path / "agent.log")
    _w(p, ["new %d" % i for i in range(3)])
    _w(p + ".1", ["mid %d" % i for i in range(4)])
    _w(p + ".2", ["old %d" % i for i in range(100)])
    ls = logtail.read_logs(p, 10)["text"].split("\n")
    assert ls == ["old 93", "old 94", "old 95", "old 96", "old 97", "old 98", "old 99"][-3:] + \
        ["mid 0", "mid 1", "mid 2", "mid 3", "new 0", "new 1", "new 2"]
    os.remove(p)  # current file missing but rotation exists
    r = logtail.read_logs(p, 5)
    assert r["ok"] and r["text"].split("\n") == ["old 99", "mid 0", "mid 1", "mid 2", "mid 3"]


def test_missing_file(tmp_path):
    r = logtail.read_logs(str(tmp_path / "agent.log"))
    assert r["ok"] is False and r["text"] == "" and "Không tìm thấy file nhật ký" in r["error"]


def test_console_section_and_empty_console(tmp_path):
    p = str(tmp_path / "agent.log")
    _w(p, ["a", "b"])
    (tmp_path / "agent-console.log").write_text("")
    assert "agent-console" not in logtail.read_logs(p)["text"]
    _w(str(tmp_path / "agent-console.log"), ["boom %d" % i for i in range(80)])
    t = logtail.read_logs(p)["text"]
    assert "===== agent-console.log (50 dòng cuối) =====" in t and t.endswith("boom 79") and "boom 29" not in t
    assert t.startswith("a\nb")
    # only the console exists: still ok
    os.remove(p)
    assert logtail.read_logs(p)["ok"]


def test_redaction(tmp_path):
    p = str(tmp_path / "agent.log")
    _w(p, ["connect with SECRETVALUE123 ok", "Authorization: Bearer abcdefghijkl123456",
           "poll_secret=hunter2hunter2 x", 'config {"token": "tok_abcdef"}', "pair code ABCD-2345 shown", "fine line"])
    t = logtail.read_logs(p, 100, ["SECRETVALUE123"])["text"]
    for leak in ("SECRETVALUE123", "abcdefghijkl123456", "hunter2hunter2", "tok_abcdef", "ABCD-2345"):
        assert leak not in t
    assert "fine line" in t


def test_payload_cap_and_bad_bytes(tmp_path):
    p = str(tmp_path / "agent.log")
    with open(p, "wb") as f:
        f.write(b"\xff\xfe bad bytes\n")
        for i in range(1000):
            f.write(("%04d " % i + "x" * 990 + "\n").encode())
    r = logtail.read_logs(p, 1000)
    assert len(r["text"].encode("utf-8")) <= logtail.MAX_BYTES
    assert r["text"].endswith("x" * 990) and "0999 " in r["text"] and "0000 " not in r["text"]
    _w(p, ["\xff".encode("latin-1").decode("latin-1")], enc="latin-1")
    assert logtail.read_logs(p)["ok"]  # errors="replace", no exception


def test_agent_logs_message(tmp_path, monkeypatch):
    p = str(tmp_path / "agent.log")
    _w(p, ["hello t", "WARNING x"])
    monkeypatch.setattr(appmod, "log_file_path", lambda: p)
    a = make_agent(tmp_path, FakeBackend())
    async def go():
        await a._handle({"type": "logs", "request_id": "r2", "lines": 100})
        await asyncio.gather(*list(a._bg))
    asyncio.run(go())
    m = [x for x in a.sent if x.get("type") == "logs" and x["request_id"] == "r2"][0]
    assert m["ok"] and m["path"] == p and "WARNING x" in m["text"] and "hello ***" in m["text"]
    monkeypatch.setattr(appmod, "log_file_path", lambda: str(tmp_path / "none.log"))

    async def go2():
        await a._handle({"type": "logs", "request_id": "r3"})
        await asyncio.gather(*list(a._bg))
    asyncio.run(go2())
    m = [x for x in a.sent if x.get("request_id") == "r3"][0]
    assert m["ok"] is False and m["error"]
