import json
import os
import plistlib
import stat
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from pfh_agent import pair as pairmod
from pfh_agent.__main__ import main


class FakeHub:
    """Tiny hub: POST /api/agent/pair, GET /api/agent/pair/{id} (pending N times, then outcome)."""

    def __init__(self, pending=1, outcome="approved", post_status=200, post_script=None):
        self.pending, self.outcome, self.post_status = pending, outcome, post_status
        self.post_script = list(post_script or [])  # statuses served first, then post_status
        self.posts, self.polls, self.auth, self.body = 0, 0, [], None
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, obj):
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                hub.posts += 1
                hub.body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                st = hub.post_script.pop(0) if hub.post_script else hub.post_status
                if st != 200:
                    return self._send(st, {"detail": "Admin chưa mở ghép nối" if st == 403 else "x"})
                self._send(200, {"pair_id": "pid1", "poll_secret": "sec", "code": "ABCD-EFGH",
                                 "expires_in": 600})

            def do_GET(self):
                hub.polls += 1
                hub.auth.append(self.headers.get("Authorization"))
                if self.path != "/api/agent/pair/pid1":
                    return self._send(410, {"detail": "gone"})
                if hub.polls <= hub.pending:
                    return self._send(200, {"status": "pending"})
                if hub.outcome == "approved":
                    return self._send(200, {"status": "approved", "agent_id": "a1", "token": "TOK123"})
                self._send(410, {"detail": "gone"})

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def hub():
    made = []

    def make(**kw):
        h = FakeHub(**kw)
        made.append(h)
        return h
    yield make
    for h in made:
        h.close()


@pytest.fixture(autouse=True)
def no_service(monkeypatch):
    monkeypatch.setattr(pairmod, "restart_service", lambda kind: None)


def run(argv, env=None):
    return pairmod.run_pair(argv, environ=env or {}, sleep=lambda s: None)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_approved_writes_env_file_preserving_keys(hub, tmp_path, capsys):
    h = hub(pending=2)
    f = tmp_path / "pfh-agent.env"
    f.write_text("PFH_SERVER=%s\nPFH_TOKEN=\nPFH_ONLY_BROTHER=false\nPFH_AUTO_SETUP=true\n" % h.url)
    os.chmod(f, 0o644)
    assert run(["--env-file", str(f), "--name", "Tiem"]) == 0
    assert f.read_text() == ("PFH_SERVER=%s\nPFH_TOKEN=TOK123\nPFH_ONLY_BROTHER=false\n"
                             "PFH_AUTO_SETUP=true\n" % h.url)
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    assert h.auth == ["Bearer sec"] * 3
    assert set(h.body) == {"hostname", "os", "version"}
    out = capsys.readouterr().out
    assert "ABCD-EFGH" in out and "TOK123" not in out
    assert [p for p in os.listdir(tmp_path) if p.startswith(".pfh-")] == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_env_file_created_when_missing(hub, tmp_path):
    h = hub(pending=0)
    f = tmp_path / "new.env"
    assert run(["--server", h.url + "/", "--env-file", str(f)]) == 0
    assert f.read_text() == "PFH_SERVER=%s\nPFH_TOKEN=TOK123\n" % h.url
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_json_config_preserves_keys(hub, tmp_path):
    h = hub(pending=0)
    f = tmp_path / "pfh-agent.json"
    f.write_text(json.dumps({"server": h.url, "token": "", "only_brother": True, "sumatra": "S.exe"}))
    assert run(["--config", str(f)]) == 0
    d = json.loads(f.read_text())
    assert d == {"server": h.url, "token": "TOK123", "only_brother": True, "sumatra": "S.exe"}
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600


def test_plist_target(hub, tmp_path):
    h = hub(pending=0)
    f = tmp_path / "a.plist"
    f.write_bytes(plistlib.dumps({"Label": "x", "KeepAlive": True,
                                  "EnvironmentVariables": {"PFH_SERVER": h.url, "PFH_TOKEN": "",
                                                           "PFH_AUTO_SETUP": "false"}}))
    kind, path = pairmod.resolve_target(None, None, {}, platform="darwin")
    assert kind == "plist" and path.endswith("vn.printfarhome.agent.plist")
    pairmod.write_token("plist", str(f), "T", h.url)
    d = plistlib.loads(f.read_bytes())
    assert d["KeepAlive"] is True and d["EnvironmentVariables"] == {
        "PFH_SERVER": h.url, "PFH_TOKEN": "T", "PFH_AUTO_SETUP": "false"}


def test_rejected_exit_2_and_no_write(hub, tmp_path):
    h = hub(pending=1, outcome="rejected")
    f = tmp_path / "e.env"
    f.write_text("PFH_SERVER=%s\nPFH_TOKEN=\n" % h.url)
    assert run(["--env-file", str(f)]) == 2
    assert "TOK123" not in f.read_text()


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def run_clock(argv, clk, env=None):
    return pairmod.run_pair(argv, environ=env or {}, sleep=clk.sleep, now=clk.now)


def test_rate_limited_retries_until_deadline_exit_2(hub, tmp_path, capsys):
    h = hub(post_status=429)
    clk = Clock()
    assert run_clock(["--server", h.url, "--env-file", str(tmp_path / "e.env")], clk) == 2
    assert capsys.readouterr().err.count("x") >= 1
    assert clk.sleeps[:3] == [1.0, 2.0, 4.0] and max(clk.sleeps) == pairmod.BACKOFF_MAX


def test_403_then_success(hub, tmp_path, capsys):
    h = hub(pending=0, post_script=[403, 403, 403])
    clk = Clock()
    f = tmp_path / "e.env"
    assert run_clock(["--server", h.url, "--env-file", str(f)], clk) == 0
    err = capsys.readouterr().err
    assert err.count("Admin chưa mở ghép nối") == 1 and err.count("Đang chờ chủ máy mở ghép nối") == 1
    assert clk.sleeps == [5.0, 5.0, 5.0] and h.posts == 4
    assert "PFH_TOKEN=TOK123" in f.read_text()


def test_403_until_deadline_exit_2(hub, tmp_path):
    h = hub(post_status=403)
    clk = Clock()
    assert run_clock(["--server", h.url, "--env-file", str(tmp_path / "e.env")], clk) == 2
    assert clk.t >= pairmod.TOTAL_TIMEOUT and set(clk.sleeps) == {5.0}
    assert not (tmp_path / "e.env").exists()


def test_pair_refuses_plain_http_public_host(tmp_path, capsys):
    for url in ("http://print.example.com", "http://192.168.1.5:8000", "http://100.63.0.1"):
        assert run(["--server", url, "--env-file", str(tmp_path / "e")]) == 1
        assert "https://" in capsys.readouterr().err


def test_pair_allow_http_override(tmp_path, monkeypatch):
    calls = []

    def fake(client, server, sleep=None, now=None):
        calls.append(server)
        raise pairmod.PairError("stop")
    monkeypatch.setattr(pairmod, "request_pair", fake)
    run(["--server", "http://192.168.1.5:8000", "--env-file", str(tmp_path / "e")])
    assert calls == []
    run(["--server", "http://192.168.1.5:8000", "--env-file", str(tmp_path / "e")], {"PFH_ALLOW_HTTP": "1"})
    assert calls == ["http://192.168.1.5:8000"]


def test_network_errors_retry_then_succeed(hub, tmp_path, monkeypatch):
    h = hub(pending=0)
    real = pairmod.httpx.Client
    state = {"n": 0}

    class Flaky(real):
        def post(self, *a, **k):
            state["n"] += 1
            if state["n"] <= 2:
                raise pairmod.httpx.ConnectError("boom")
            return super().post(*a, **k)

        def get(self, *a, **k):
            state["n"] += 1
            if state["n"] == 4:
                raise pairmod.httpx.ReadTimeout("slow")
            return super().get(*a, **k)

    monkeypatch.setattr(pairmod.httpx, "Client", Flaky)
    sleeps = []
    f = tmp_path / "e.env"
    rc = pairmod.run_pair(["--server", h.url, "--env-file", str(f)], environ={}, sleep=sleeps.append)
    assert rc == 0 and "PFH_TOKEN=TOK123" in f.read_text()
    assert sleeps == [1.0, 2.0, 1.0]  # post backoff doubles, poll restarts at min


def test_unreachable_hub_exit_1(tmp_path):
    sleeps = []
    rc = pairmod.run_pair(["--server", "http://127.0.0.1:9", "--env-file", str(tmp_path / "e")],
                          environ={}, sleep=sleeps.append)
    assert rc == 1 and len(sleeps) == pairmod.POST_ATTEMPTS


def test_poll_times_out_exit_2(hub, tmp_path):
    h = hub(pending=10 ** 6)
    t = {"v": 0.0}

    def now():
        t["v"] += 200.0
        return t["v"]

    import httpx
    with httpx.Client() as c:
        info = {"pair_id": "pid1", "poll_secret": "sec", "expires_in": 600}
        assert pairmod.wait_approval(c, h.url, info, lambda s: None, now) is None


def test_server_resolution(tmp_path):
    env = tmp_path / "e.env"
    env.write_text("# c\nPFH_SERVER=\"http://tail:8000/\"\nPFH_TOKEN=\n")
    assert pairmod.resolve_server("https://cli/", {"PFH_SERVER": "http://env"}, "env", str(env)) == "https://cli"
    assert pairmod.resolve_server(None, {"PFH_SERVER": "http://env/"}, "env", str(env)) == "http://env"
    assert pairmod.resolve_server(None, {}, "env", str(env)) == "http://tail:8000"
    j = tmp_path / "c.json"
    j.write_text(json.dumps({"server": "http://file"}))
    assert pairmod.resolve_server(None, {}, "json", str(j)) == "http://file"
    with pytest.raises(pairmod.PairError):
        pairmod.resolve_server(None, {"HOME": str(tmp_path), "APPDATA": str(tmp_path)}, "env", str(tmp_path / "none"))
    with pytest.raises(pairmod.PairError):
        pairmod.resolve_server("ftp://x", {}, "env", str(env))


def test_resolve_target_defaults():
    assert pairmod.resolve_target(None, None, {}, "linux") == ("env", "/etc/pfh-agent.env")
    assert pairmod.resolve_target(None, None, {"APPDATA": "C:\\A"}, "win32")[0] == "json"
    assert pairmod.resolve_target("/x.json", None, {}, "linux") == ("json", "/x.json")
    assert pairmod.resolve_target(None, None, {"PFH_ENV_FILE": "/y"}, "linux") == ("env", "/y")


def test_main_dispatches_pair(monkeypatch):
    seen = {}
    monkeypatch.setattr(pairmod, "run_pair", lambda argv: seen.setdefault("argv", argv) and 7)
    assert main(["pair", "--server", "http://x"]) == 7
    assert seen["argv"] == ["--server", "http://x"]


def test_macos_refuses_root_service_restart(monkeypatch, capsys):
    from pfh_agent import pair
    monkeypatch.setattr(pair, "resolve_target", lambda c, e, env: ("plist", "/tmp/x.plist"))
    monkeypatch.setattr(pair.os, "geteuid", lambda: 0, raising=False)
    assert pair.run_pair([], environ={}) == pair.EXIT_ERR
    assert "KHÔNG dùng sudo" in capsys.readouterr().err
