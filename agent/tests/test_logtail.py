import asyncio
import os

import pytest

from pfh_agent import app as appmod
from pfh_agent import logtail
from test_state_client import FakeBackend, make_agent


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


def test_redaction_shapes():
    r = logtail.redact_line
    cases = {
        "PFH_TOKEN=abcd1234efgh": "abcd1234efgh", "APP_PASSWORD=hunter22": "hunter22", "SECRET_KEY=s3cr3tvalue": "s3cr3tvalue",
        "API_KEY=zzzz9999": "zzzz9999", "poll_secret=pollpoll1": "pollpoll1", "secret_key: kkkk1111": "kkkk1111",
        "app_password: pw123456": "pw123456", "authorization=Basic_abc123": "Basic_abc123",
        "{'token': 'tok12345'}": "tok12345", '{"secret": "sec12345"}': "sec12345", "PFH_TOKEN='quoted123'": "quoted123",
        'password = "pass1234"': "pass1234", "{'password': 'two words here'}": "words here",
        '{"api_key": "has spaces inside"}': "spaces inside",
        "connect ipp://user:pw0rd@10.0.0.5/ipp/print": "pw0rd", "smb://adm:s3cret@host/share": "s3cret",
        "GET https://h.example/api/x?code=ABCDEFG&sid=999 200": "sid=999", "wss://hub/api/agent/ws?t=abc123xyz": "abc123xyz",
        "Authorization: Basic dXNlcjpwYXNzd29yZA==": "dXNlcjpwYXNzd29yZA", "Authorization: Bearer abcdefghijkl123456": "abcdefghijkl123456",
        "send to bot123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw_x ok": "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw_x",
        "pair code K7QM-X3PT shown": "K7QM-X3PT",
    }
    for line, leak in cases.items():
        out = r(line)
        assert leak not in out, (line, out)
    assert "https://h.example/api/x?***" in r("GET https://h.example/api/x?code=ABCDEFG&sid=999 200")
    assert "ipp://***@10.0.0.5/ipp/print" in r("connect ipp://user:pw0rd@10.0.0.5/ipp/print")
    # ordinary lines survive; pairing regex only matches the server alphabet (no 0/1/I/L/O)
    for ok in ("job 12 done in 3 s", "2026-12-22 10:00:00 INFO pfh_agent: printed 3 pages", "model HL-L2360D", "HELLO-WORLD x", "ABCD-0123"):
        assert r(ok) == ok, ok


def test_server_copy_of_redaction_is_identical():
    import importlib.util
    here = os.path.dirname(__file__)
    spec = importlib.util.spec_from_file_location("logredact", os.path.join(here, "..", "..", "server", "app", "logredact.py"))
    if not os.path.exists(spec.origin):
        pytest.skip("server tree not present")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert [(p.pattern, r) for p, r in mod._PATTERNS] == [(p.pattern, r) for p, r in logtail._PATTERNS]


def test_pid_fallback_file_is_newest_and_console_rotation(tmp_path):
    p = str(tmp_path / "agent.log")
    _w(p, ["main %d" % i for i in range(3)])
    _w(p + ".1", ["rot 0"])
    old, new = str(tmp_path / "agent.111.log"), str(tmp_path / "agent.222.log")
    _w(old, ["pid111"])
    _w(new, ["pid222 a", "pid222 b"])
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))
    os.utime(p, (500, 500))
    ls = logtail.read_logs(p, 5)["text"].split("\n")
    assert ls == ["main 1", "main 2", "pid222 a", "pid222 b"][:0] + ["rot 0", "main 0", "main 1", "main 2", "pid222 a", "pid222 b"][-5:]
    assert "pid111" not in "\n".join(ls)
    _w(str(tmp_path / "agent-console.log.1"), ["old crash"])
    _w(str(tmp_path / "agent-console.log"), ["new crash"])
    t = logtail.read_logs(p, 5)["text"]
    assert t.endswith("old crash\nnew crash") and "(2 dòng cuối)" in t


def test_giant_single_line_in_file_over_cap(tmp_path):
    p = str(tmp_path / "agent.log")
    with open(p, "wb") as f:
        f.write(b"x" * (3 * 1024 * 1024))  # one 3 MB line, no newline
    _w(p + ".1", ["older line"])
    r = logtail.read_logs(p, 300)
    assert r["ok"] and 0 < len(r["text"]) <= logtail.MAX_LINE_CHARS  # clipped, not a crash
    assert "older line" not in r["text"]  # file over the read cap: do not fall through to older files


def test_cut_boundary_keeps_complete_first_line(tmp_path):
    p = str(tmp_path / "agent.log")
    line = "y" * 127 + "\n"            # 128 bytes: the read cap (1 MiB) is exactly 8192 lines
    with open(p, "w", newline="\n") as f:
        f.write(line * 10000)
    lines, cut = logtail._tail_lines(p, 100000)
    assert cut and len(lines) == 8192 and all(len(l) == 127 for l in lines)  # byte before the cut is "\n": keep the first
    with open(p, "a", newline="\n") as f:
        f.write("w" * 50)               # now the cut lands mid-line
    lines, cut = logtail._tail_lines(p, 100000)
    assert cut and len(lines) == 8192 and lines[-1] == "w" * 50 and all(len(l) == 127 for l in lines[:-1])


def test_console_lines_truncated_before_header(tmp_path):
    p = str(tmp_path / "agent.log")
    _w(p, ["a"])
    _w(str(tmp_path / "agent-console.log"), ["z" * 1500 for _ in range(50)])  # ~75 KB > cap/4
    t = logtail.read_logs(p)["text"]
    assert "===== agent-console.log (50 dòng cuối) =====" in t and len(t.encode()) <= logtail.MAX_BYTES


def test_setup_logging_writes_rotating_file_on_linux(tmp_path, monkeypatch):
    import logging
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    root = logging.getLogger()
    before = list(root.handlers)
    lvl = root.level
    try:
        red = appmod.setup_logging()
        red.secrets.append("TOPSECRETVALUE")
        files = [h for h in root.handlers if h not in before and isinstance(h, appmod._SafeRotatingFileHandler)]
        assert files and os.path.dirname(files[0].baseFilename) == os.path.dirname(appmod.log_file_path())
        assert any(type(h) is logging.StreamHandler for h in root.handlers if h not in before)  # stderr kept (journald)
        logging.getLogger("pfh_agent.t").info("hello TOPSECRETVALUE")
        for h in files:
            h.flush()
        txt = open(files[0].baseFilename, encoding="utf-8").read()
        assert "hello ***" in txt and "TOPSECRETVALUE" not in txt
    finally:
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)
                h.close()
        root.setLevel(lvl)


def test_setup_logging_unwritable_state_dir_is_silent(monkeypatch):
    import logging
    monkeypatch.setattr(appmod, "log_file_path", lambda: "/proc/nope/x/agent.log")
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        appmod.setup_logging()
        assert not [h for h in root.handlers if h not in before and isinstance(h, appmod._SafeRotatingFileHandler)]
    finally:
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)


def test_file_log_skipped_as_root_when_dir_not_root_owned(tmp_path, monkeypatch):
    from pfh_agent import app
    monkeypatch.setattr(app.os, "geteuid", lambda: 0, raising=False)
    assert app._unsafe_for_root(str(tmp_path)) == (tmp_path.stat().st_uid != 0)
    monkeypatch.setattr(app.os, "geteuid", lambda: 1000, raising=False)
    assert app._unsafe_for_root(str(tmp_path)) is False


def test_stale_pid_log_not_shown_as_newest(tmp_path):
    import os, time as _t
    from pfh_agent import logtail
    stale = tmp_path / "agent.4242.log"
    stale.write_text("STALE old\n")
    old = _t.time() - 86400 * 30
    os.utime(stale, (old, old))
    cur = tmp_path / "agent.log"
    cur.write_text("current 1\ncurrent 2\n")
    r = logtail.read_logs(str(cur), 300)
    assert "STALE" not in r["text"] and r["text"].rstrip().endswith("current 2")


def test_redaction_regexes_linear_and_edge_shapes():
    import time as _t
    from pfh_agent import logtail
    t = _t.monotonic()
    for bad in ("a." * 1000, "http://" * 300, "token" * 400):
        logtail.redact_line(bad)
    assert _t.monotonic() - t < 1.0
    assert "ss@" not in logtail.redact_line("smb://alice:p@ss@nas/HL")
    assert "bcsecret" not in logtail.redact_line('{"password": "a\\"bcsecret", "x": 1}')
