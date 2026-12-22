import io
import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="pfh-test-")
os.environ.update(APP_PASSWORD="secret-pass-123", PUBLIC_URL="https://print.example.com", DATA_DIR=_tmp, WEB_DIST=_tmp + "/nodist",
                  AGENT_DIST=_tmp + "/agentdist", LOCAL_AGENT_TOKEN="localtok", LOCAL_AGENT_MODE="external")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.main import admin_app, app, public_app  # noqa: E402,F401


def make_pdf() -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (200, 300), "white").save(b, "PDF")
    return b.getvalue()


def upload(c, agent_id, name="a.pdf", data=None, printer_id="p1", **opts):
    """Two-step flow helper: upload then create job. Returns the (failing) upload response or the job response."""
    r = c.post("/api/uploads", files={"file": (name, data or make_pdf(), "application/pdf")})
    if r.status_code != 200:
        return r
    opts = {"copies": 2, **{k: (int(v) if k in ("copies", "pages_per_sheet") else v) for k, v in opts.items()}}
    return c.post("/api/jobs", json={"upload_id": r.json()["upload"]["id"], "agent_id": agent_id,
                                     "printer_id": printer_id, "options": opts})


def test_flow():
    with TestClient(admin_app, base_url="https://testserver") as c:
        assert c.get("/healthz").json() == {"ok": True}
        assert c.get("/api/me").status_code == 401
        assert c.post("/api/login", json={"password": "bad"}).status_code == 401
        assert c.post("/api/login", json={"password": "secret-pass-123"}).json() == {"ok": True, "role": "admin"}
        me = c.get("/api/me").json()
        assert ".pdf" in me["extensions"] and ".png" in me["extensions"]

        assert any(a["id"] == "local" for a in c.get("/api/agents").json())
        assert c.delete("/api/agents/local").status_code == 400

        r = c.post("/api/agents", json={"name": "Nhà"}).json()
        token, aid = r["token"], r["agent"]["id"]
        assert token in r["install"]["linux"] and set(r["install"]) == {"linux", "docker", "windows"}
        assert r["install"]["linux"].startswith("curl -fsSL https://print.example.com/agent/install.sh")
        hdr = {"Authorization": f"Bearer {token}"}

        # bad token
        with c.websocket_connect("/api/agent/ws", headers={"Authorization": "Bearer nope"}) as bad:
            try:
                bad.receive_text()
                assert False
            except Exception as e:
                assert getattr(e, "code", None) == 4401

        # job queued while offline
        assert upload(c, aid, copies="99").status_code == 200
        assert upload(c, aid, copies="100").status_code == 400
        assert upload(c, aid, page_ranges="a-b").status_code == 400
        assert upload(c, aid, name="x.exe").status_code == 400
        queued = c.get("/api/jobs").json()[0]
        assert queued["status"] == "queued"

        with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
            ws.send_json({"type": "hello", "hostname": "h", "os": "linux", "version": "1.0.0"})
            f = ws.receive_json()  # queued job delivered after hello
            assert f["type"] == "job" and f["job_id"] == queued["id"]
            ws.send_json({"type": "printers", "printers": [
                {"id": "p1", "name": "HL", "model": "HL-L2", "uri": "usb://x", "state": "idle", "message": "",
                 "is_brother": True, "connection": "usb", "is_default": True}]})
            ws.send_json({"type": "job_status", "job_id": f["job_id"], "status": "canceled", "message": ""})

            pr = c.get("/api/printers").json()
            assert pr[0]["agent_id"] == aid and pr[0]["online"] is True
            assert c.get("/api/agents").json()[1]["online"] is True

            j = upload(c, aid).json()["job"]
            f = ws.receive_json()
            assert f["job_id"] == j["id"] and f["options"]["copies"] == 2 and f["download_url"]
            assert c.get("/api/agent/jobs/" + j["id"] + "/file").status_code == 401
            d = c.get(f["download_url"], headers=hdr)
            assert d.status_code == 200 and d.content.startswith(b"%PDF")
            ws.send_json({"type": "job_status", "job_id": j["id"], "status": "printing", "message": ""})
            ws.send_json({"type": "job_status", "job_id": j["id"], "status": "completed", "message": "ok"})
            jobs = {x["id"]: x for x in c.get("/api/jobs").json()}
            assert jobs[j["id"]]["status"] == "completed"
            assert c.get(f["download_url"], headers=hdr).status_code == 404  # file deleted

            # cancel flow
            j2 = upload(c, aid).json()["job"]
            assert ws.receive_json()["job_id"] == j2["id"]
            assert c.delete("/api/jobs/" + j2["id"]).json() == {"ok": True}
            assert ws.receive_json() == {"type": "cancel", "job_id": j2["id"]}
            assert {x["id"]: x for x in c.get("/api/jobs").json()}[j2["id"]]["status"] == "canceling"
            ws.send_json({"type": "job_status", "job_id": j2["id"], "status": "canceled", "message": ""})
            c.get("/api/me")  # sync point
            assert {x["id"]: x for x in c.get("/api/jobs").json()}[j2["id"]]["status"] == "canceled"

            # test page
            t = c.post("/api/printers/test", json={"agent_id": aid, "printer_id": "p1"}).json()["job"]
            fr = ws.receive_json()
            assert fr["kind"] == "test" and fr["download_url"] is None and t["kind"] == "test"

        assert c.get("/api/agents").json()[1]["online"] is False
        assert c.get("/api/printers").json()[0]["online"] is False

        # image conversion
        b = io.BytesIO()
        Image.new("RGB", (50, 80), "red").save(b, "PNG")
        assert upload(c, aid, name="i.png", data=b.getvalue()).status_code == 200

        assert c.get("/agent/install.sh").status_code == 404
        assert c.get("/agent/evil.sh").status_code == 404
        assert c.get("/api/nothing").status_code in (401, 404)
        assert "WEB_DIST" in c.get("/").text
        assert c.delete("/api/agents/" + aid).json() == {"ok": True}


def test_security_rules():
    from app import auth, config
    with TestClient(admin_app, base_url="https://testserver") as c:
        # session revoked on logout (cookie replay fails)
        assert c.post("/api/login", json={"password": "secret-pass-123"}).status_code == 200
        cookie = c.cookies.get(auth.ADMIN_COOKIE)
        c.post("/api/logout")
        c.cookies.set(auth.ADMIN_COOKIE, cookie)
        assert c.get("/api/me").status_code == 401

        # forged / garbage cookie
        c.cookies.set(auth.ADMIN_COOKIE, "9999999999.deadbeef")
        assert c.get("/api/me").status_code == 401

        # install commands refused over plain http
        c.cookies.clear()  # drop the forged cookie: some httpx versions keep sending it alongside the new one
        assert c.post("/api/login", json={"password": "secret-pass-123"}).status_code == 200
        old = config.PUBLIC_URL
        from app import channel
        real_ips = channel.tailscale_ips
        channel.tailscale_ips = lambda refresh=False: []  # no tailnet fallback on dev machines with Tailscale
        try:
            config.PUBLIC_URL = "http://print.example.com"
            assert c.post("/api/agents", json={"name": "x"}).status_code == 400
            config.PUBLIC_URL = ""
            assert c.post("/api/agents", json={"name": "x"}).status_code == 400
        finally:
            config.PUBLIC_URL = old
            channel.tailscale_ips = real_ips

        # (login lockout: see test_login_limiter_per_ip)
        auth.reset_limiter()


# ---------------------------------------------------------------- hardening tests

def _login(c):
    assert c.post("/api/login", json={"password": "secret-pass-123"}).status_code == 200


def _mk_agent(c, name="T"):
    r = c.post("/api/agents", json={"name": name}).json()
    return r["agent"]["id"], {"Authorization": f"Bearer {r['token']}"}, r


def _hello(ws):
    ws.send_json({"type": "hello", "hostname": "h", "os": "linux", "version": "1"})


def _status(c, jid):
    return {x["id"]: x for x in c.get("/api/jobs?limit=500").json()}[jid]["status"]


def test_upload_guard():
    import time
    from app import config
    with TestClient(admin_app, base_url="https://testserver") as c:
        big = b"x" * (3 * 1024 * 1024)
        old = config.MAX_UPLOAD_MB
        config.MAX_UPLOAD_MB = 1
        try:
            t = time.time()
            r = c.post("/api/uploads", files={"file": ("a.pdf", big)})
            assert r.status_code == 401 and r.json() == {"detail": "Chưa đăng nhập"} and time.time() - t < 2
            _login(c)
            r = c.post("/api/uploads", files={"file": ("a.pdf", big)})
            assert r.status_code == 413
            # chunked / no content-length is counted too
            r = c.post("/api/uploads", content=(big[i:i + 65536] for i in range(0, len(big), 65536)),
                       headers={"content-type": "multipart/form-data; boundary=x"})
            assert r.status_code == 413
        finally:
            config.MAX_UPLOAD_MB = old
        # normal upload still works
        aid, _, _ = _mk_agent(c)
        assert upload(c, aid).status_code == 200


def test_powershell_command_and_bad_printers():
    with TestClient(admin_app, base_url="https://testserver") as c:
        _login(c)
        aid, hdr, r = _mk_agent(c)
        w = r["install"]["windows"]
        assert w.startswith("$env:PFH_SERVER='https://print.example.com'; $env:PFH_TOKEN='")
        assert w.endswith("irm https://print.example.com/agent/install.ps1 | iex")
        with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
            _hello(ws)
            ws.send_json({"type": "printers", "printers": [1, "x", None, ["a"], {"id": "p1", "name": "ok"}]})
            ws.send_json({"type": "job_status", "job_id": "nope", "status": "printing"})
            assert c.get("/api/printers").status_code == 200
        from app import db
        db.x("UPDATE agents SET printers_json=? WHERE id=?", ('[1, "x", {"id": 5}]', aid))
        pr = c.get("/api/printers")
        assert pr.status_code == 200 and c.get("/api/agents").status_code == 200


def test_status_non_regression_and_dispatch_after_cancel():
    import asyncio
    from app import db, hub
    with TestClient(admin_app, base_url="https://testserver") as c:
        _login(c)
        aid, hdr, _ = _mk_agent(c)
        jid = upload(c, aid).json()["job"]["id"]  # queued (offline)
        row = db.q1("SELECT * FROM jobs WHERE id=?", (jid,))
        assert c.delete(f"/api/jobs/{jid}").status_code == 200
        assert _status(c, jid) == "canceled"
        # stale dispatch / status updates never leave terminal
        with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
            _hello(ws)
            asyncio.get_event_loop_policy()  # noqa
            assert hub.set_status(jid, "sent") is False
            assert hub.set_status(jid, "printing") is False
            assert hub.set_status(jid, "failed") is False
            assert _status(c, jid) == "canceled"
            loop = asyncio.new_event_loop()
            try:
                # dispatch of a canceled job is a no-op (nothing sent, status untouched)
                loop.run_until_complete(hub.dispatch(jid))
            finally:
                loop.close()
            assert _status(c, jid) == "canceled"

            j2 = upload(c, aid).json()["job"]["id"]
            assert ws.receive_json()["job_id"] == j2
            ws.send_json({"type": "job_status", "job_id": j2, "status": "printing"})
            ws.send_json({"type": "job_status", "job_id": j2, "status": "downloading"})
            ws.send_json({"type": "job_status", "job_id": j2, "status": "sent"})
            assert _status(c, j2) == "printing"
            ws.send_json({"type": "job_status", "job_id": j2, "status": "completed"})
            ws.send_json({"type": "job_status", "job_id": j2, "status": "failed"})
            ws.send_json({"type": "job_status", "job_id": j2, "status": "printing"})
            assert _status(c, j2) == "completed"
        assert row["status"] == "queued"


def test_canceling_flow_and_resend_on_reconnect():
    with TestClient(admin_app, base_url="https://testserver") as c:
        _login(c)
        aid, hdr, _ = _mk_agent(c)
        with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
            _hello(ws)
            j = upload(c, aid).json()["job"]["id"]
            assert ws.receive_json()["job_id"] == j
            ws.send_json({"type": "job_status", "job_id": j, "status": "printing"})
            assert _status(c, j) == "printing"
            c.delete(f"/api/jobs/{j}")
            assert ws.receive_json() == {"type": "cancel", "job_id": j}
            assert _status(c, j) == "canceling"
            # agent progress reports cannot revive it
            ws.send_json({"type": "job_status", "job_id": j, "status": "printing"})
            assert _status(c, j) == "canceling"
        # agent offline now; cancel a second sent job while offline
        from app import db
        j2 = upload(c, aid).json()["job"]["id"]
        db.x("UPDATE jobs SET status='sent' WHERE id=?", (j2,))
        c.delete(f"/api/jobs/{j2}")
        assert _status(c, j2) == "canceling" and _status(c, j) == "canceling"
        with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
            _hello(ws)
            got = {ws.receive_json()["job_id"] for _ in range(2)}
            assert got == {j, j2}  # only cancel frames, canceling jobs not re-sent as jobs
            ws.send_json({"type": "job_status", "job_id": j, "status": "canceled"})
            ws.send_json({"type": "job_status", "job_id": j2, "status": "failed"})
            ws.send_json({"type": "printers", "printers": []})
            assert c.get("/api/printers").status_code == 200
            assert _status(c, j) == "canceled" and _status(c, j2) == "failed"


def test_timeout_sweep():
    import time
    from app import db, hub
    hub.STARTED_AT = time.time() - 3 * 3600  # past the post-restart grace period
    with TestClient(admin_app, base_url="https://testserver") as c:
        _login(c)
        aid, _, _ = _mk_agent(c)
        ids = {s: upload(c, aid).json()["job"]["id"] for s in ("queued", "sent", "printing", "canceling", "fresh")}
        for s in ("sent", "printing", "canceling"):
            db.x("UPDATE jobs SET status=? WHERE id=?", (s, ids[s]))
        old = time.time() - 3 * 3600
        for s in ("sent", "printing", "canceling"):
            db.x("UPDATE jobs SET updated_at=? WHERE id=?", (old, ids[s]))
        # queued 3h old: not yet; 25h old: failed
        db.x("UPDATE jobs SET updated_at=? WHERE id=?", (old, ids["queued"]))
        hub.sweep_timeouts()
        assert _status(c, ids["queued"]) == "queued" and _status(c, ids["fresh"]) == "queued"
        assert _status(c, ids["sent"]) == "failed" and _status(c, ids["printing"]) == "failed"
        assert _status(c, ids["canceling"]) == "canceled"
        path = db.q1("SELECT file_path FROM jobs WHERE id=?", (ids["sent"],))["file_path"]
        assert Path(path).exists()  # failed jobs keep the file for admin retry (purged after 7 days)
        db.x("UPDATE jobs SET updated_at=? WHERE id=?", (time.time() - 25 * 3600, ids["queued"]))
        hub.sweep_timeouts()
        assert _status(c, ids["queued"]) == "failed"
        assert "24" in db.q1("SELECT message FROM jobs WHERE id=?", (ids["queued"],))["message"]


def test_sweep_race_and_startup_grace():
    import time
    from app import db, hub
    old_start = hub.STARTED_AT
    try:
        with TestClient(admin_app, base_url="https://testserver") as c:
            _login(c)
            aid, _, _ = _mk_agent(c)
            jid = upload(c, aid).json()["job"]["id"]
            db.x("UPDATE jobs SET status='printing' WHERE id=?", (jid,))
            old = time.time() - 3 * 3600
            db.x("UPDATE jobs SET updated_at=? WHERE id=?", (old, jid))
            # (a) expected_updated_at mismatch (job advanced meanwhile) -> untouched
            assert hub.set_status(jid, "failed", "x", expected_updated_at=old + 5) is False
            assert _status(c, jid) == "printing"
            # (b) grace: hub just started, agent has not reconnected -> not swept
            hub.STARTED_AT = time.time() - 600
            db.x("UPDATE agents SET last_seen=? WHERE id=?", (time.time() - 1000, aid))
            assert hub.sweep_timeouts() == 0 and _status(c, jid) == "printing"
            # agent reconnected since start -> swept
            db.x("UPDATE agents SET last_seen=? WHERE id=?", (time.time(), aid))
            assert hub.sweep_timeouts() == 1 and _status(c, jid) == "failed"
            # after grace window, never-reconnected agents are swept too
            j2 = upload(c, aid).json()["job"]["id"]
            db.x("UPDATE jobs SET status='sent', updated_at=? WHERE id=?", (old, j2))
            db.x("UPDATE agents SET last_seen=? WHERE id=?", (time.time() - 99999, aid))
            hub.STARTED_AT = time.time() - 3 * 3600
            assert hub.sweep_timeouts() == 1 and _status(c, j2) == "failed"
            # grace is capped at 15 min after hub start; and an agent offline > 2h before is not shielded
            j3 = upload(c, aid).json()["job"]["id"]
            db.x("UPDATE jobs SET status='sent', updated_at=? WHERE id=?", (old, j3))
            hub.STARTED_AT = time.time() - 1000  # > 15 min ago
            db.x("UPDATE agents SET last_seen=? WHERE id=?", (hub.STARTED_AT - 10, aid))
            assert hub.sweep_timeouts() == 1 and _status(c, j3) == "failed"
            j4 = upload(c, aid).json()["job"]["id"]
            db.x("UPDATE jobs SET status='sent', updated_at=? WHERE id=?", (old, j4))
            hub.STARTED_AT = time.time() - 60
            db.x("UPDATE agents SET last_seen=? WHERE id=?", (time.time() - 3 * 3600, aid))
            assert hub.sweep_timeouts() == 1 and _status(c, j4) == "failed"
    finally:
        hub.STARTED_AT = old_start


def test_login_limiter_per_ip():
    from app import auth, config
    auth.reset_limiter()
    orig = auth.fail_delay

    async def nodelay(extra=0.0):
        pass
    auth.fail_delay = nodelay
    try:
        with TestClient(admin_app, base_url="https://testserver", client=("1.1.1.1", 5000)) as a, \
                TestClient(admin_app, base_url="https://testserver", client=("2.2.2.2", 5000)) as b:
            _login(b)  # existing session on b
            for _ in range(config.LOGIN_MAX_FAILURES):
                assert a.post("/api/login", json={"password": "bad"}).status_code == 401
            assert a.post("/api/login", json={"password": "secret-pass-123"}).status_code == 429
            # other IP unaffected, and existing sessions keep working
            assert b.get("/api/me").status_code == 200
            _login(b)
            # flat lock, no escalation
            rec = auth._ips["1.1.1.1"]
            first = rec.locked_until
            rec.locked_until = 0
            for _ in range(config.LOGIN_MAX_FAILURES):
                a.post("/api/login", json={"password": "bad"})
            assert 250 < rec.locked_until - __import__("time").monotonic() <= auth.LOCK_SECONDS + 1
            # memory bound
            auth.MAX_TRACKED_IPS, old_max = 50, auth.MAX_TRACKED_IPS
            try:
                for i in range(500):
                    auth.record_failure(f"9.9.{i // 250}.{i % 250}")
                assert len(auth._ips) <= 50
            finally:
                auth.MAX_TRACKED_IPS = old_max
            # global backstop never hard-blocks: correct password still works
            auth.reset_limiter()
            auth._global.extend([__import__("time").monotonic()] * config.LOGIN_GLOBAL_MAX_FAILURES)
            assert b.post("/api/login", json={"password": "secret-pass-123"}).status_code == 200
    finally:
        auth.fail_delay = orig
        auth.reset_limiter()


def test_cookie_parsing_lenient():
    from app import auth
    with TestClient(admin_app, base_url="https://testserver") as c:
        _login(c)
        tok = c.cookies.get(auth.ADMIN_COOKIE)
        c.cookies.clear()
        for hdrs in ([("cookie", 'theme={"d":1}; pfh_admin=' + tok)],
                     [("cookie", "pref=a b c; pfh_admin=" + tok)],
                     [("cookie", "x=1"), ("cookie", "pfh_admin=" + tok)]):
            assert c.get("/api/me", headers=hdrs).status_code == 200, hdrs
        assert c.get("/api/me", headers=[("cookie", 'theme={"d":1}')]).status_code == 401


def test_body_guard_all_api():
    with TestClient(admin_app, base_url="https://testserver") as c:
        big = b"x" * (200 * 1024)
        # unauthenticated: 401 before body, for any /api route; login/agent routes exempt from auth
        for path in ("/api/agents", "/api/printers/test", "/api/nothing"):
            r = c.post(path, content=big)
            assert r.status_code == 401 and r.json() == {"detail": "Chưa đăng nhập"}, path
        assert c.post("/api/login", content=big).status_code == 413
        r = c.post("/api/login", content=(big[i:i + 4096] for i in range(0, len(big), 4096)))
        assert r.status_code == 413 and r.json() == {"detail": "Dữ liệu gửi lên quá lớn"}
        assert c.get("/healthz").status_code == 200
        _login(c)
        assert c.post("/api/agents", content=big).status_code == 413
        r = c.post("/api/agents", content=(big[i:i + 4096] for i in range(0, len(big), 4096)))
        assert r.status_code == 413
        assert c.post("/api/agents", json={"name": "ok"}).status_code == 200


def test_real_server_chunked_unauth_upload():
    import http.client
    import socket
    import subprocess
    import time
    d = Path(tempfile.mkdtemp(prefix="pfh-real-"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    env = {**os.environ, "DATA_DIR": str(d), "WEB_DIST": str(d / "nodist"), "APP_PASSWORD": "secret-pass-123"}
    server_dir = Path(__file__).resolve().parents[1]
    try:
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:admin_app", "--host", "127.0.0.1", "--port", str(port), "--no-proxy-headers"],
                                cwd=server_dir, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        import pytest
        pytest.skip("cannot start uvicorn")
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if proc.poll() is not None:
                    break
                time.sleep(0.1)
        else:
            proc.kill()
        if proc.poll() is not None:
            import pytest
            pytest.skip("uvicorn did not start")
        h = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        h.putrequest("POST", "/api/uploads")
        h.putheader("Content-Type", "multipart/form-data; boundary=zz")
        h.putheader("Transfer-Encoding", "chunked")
        h.endheaders()
        try:
            for _ in range(3):
                h.send(b"%x\r\n" % 65536 + b"x" * 65536 + b"\r\n")
            h.send(b"0\r\n\r\n")
        except OSError:
            pass  # server may close early
        r = h.getresponse()
        assert r.status == 401
        assert not list((d / "tmp").glob("*")) and not list((d / "jobs").glob("*"))
    finally:
        proc.terminate()
        proc.wait(5)


def test_login_limiter_shared_peer_and_global_delay():
    import time
    from app import auth, config
    auth.reset_limiter()
    orig = auth.fail_delay
    delays = []

    async def rec(extra=0.0):
        delays.append(extra)
    auth.fail_delay = rec
    try:
        with TestClient(admin_app, base_url="https://testserver", client=("10.0.0.5", 5000)) as p, \
                TestClient(admin_app, base_url="https://testserver", client=("8.8.8.8", 5000)) as pub:
            n = config.LOGIN_MAX_FAILURES
            for _ in range(n + 5):  # private/proxy peer: never 429, slowed instead
                assert p.post("/api/login", json={"password": "bad"}).status_code == 401
            assert delays[n - 1] == 0 and delays[n] == auth.SHARED_DELAY and delays[n + 4] == 5 * auth.SHARED_DELAY
            assert p.post("/api/login", json={"password": "secret-pass-123"}).status_code == 200
            # global over cap: failures get +3s, correct password OK; public IP lock still applies
            auth.reset_limiter()
            delays.clear()
            auth._global.extend([time.monotonic()] * config.LOGIN_GLOBAL_MAX_FAILURES)
            assert pub.post("/api/login", json={"password": "bad"}).status_code == 401
            assert delays[-1] >= auth.GLOBAL_DELAY
            auth.reset_limiter()
            for _ in range(n):
                pub.post("/api/login", json={"password": "bad"})
            r = pub.post("/api/login", json={"password": "secret-pass-123"})
            assert r.status_code == 429 and "FORWARDED_ALLOW_IPS" in r.json()["detail"] and "5 phút" in r.json()["detail"]
            # pruning at MAX_TRACKED_IPS (private keys too)
            auth.reset_limiter()
            old, auth.MAX_TRACKED_IPS = auth.MAX_TRACKED_IPS, 40
            try:
                for i in range(300):
                    auth.record_failure(f"10.1.{i // 250}.{i % 250}")
                assert len(auth._ips) <= 40
            finally:
                auth.MAX_TRACKED_IPS = old
    finally:
        auth.fail_delay = orig
        auth.reset_limiter()


def _real_server(env_extra):
    import socket
    import subprocess
    import time
    d = Path(tempfile.mkdtemp(prefix="pfh-real-"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    env = {**os.environ, "DATA_DIR": str(d), "WEB_DIST": str(d / "nodist"), "APP_PASSWORD": "secret-pass-123", **env_extra}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:admin_app", "--host", "127.0.0.1", "--port", str(port), "--no-proxy-headers"],
                            cwd=Path(__file__).resolve().parents[1], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(150):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc, port
        except OSError:
            if proc.poll() is not None:
                break
            time.sleep(0.1)
    proc.kill()
    import pytest
    pytest.skip("uvicorn did not start")


def _xff_statuses(trusted: str, n: int) -> list[int]:
    import http.client
    proc, port = _real_server({"FORWARDED_ALLOW_IPS": trusted, "LOGIN_MAX_FAILURES": "3"})
    try:
        out = []
        for _ in range(n):
            h = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            h.request("POST", "/api/login", body='{"password":"bad"}',
                      headers={"Content-Type": "application/json", "X-Forwarded-For": "8.8.8.8"})
            out.append(h.getresponse().status)
        return out
    finally:
        proc.terminate()
        proc.wait(5)


def test_forged_xff_from_untrusted_peer_ignored():
    # Control: trusted proxy -> client is 8.8.8.8 (public) -> hard lock after 3 failures.
    assert _xff_statuses("127.0.0.1", 4) == [401, 401, 401, 429]
    # Untrusted peer: XFF ignored, key is 127.0.0.1 (shared/loopback) -> never hard-locked.
    assert _xff_statuses("192.0.2.1", 4) == [401, 401, 401, 401]


def test_failed_logins_serialized_and_correct_password_wins(monkeypatch):
    import asyncio
    import time
    import httpx
    from app import auth
    auth.reset_limiter()
    monkeypatch.setattr(auth, "SHARED_DELAY", 0.0)

    async def delay(extra=0.0):
        await asyncio.sleep(0.05)
    monkeypatch.setattr(auth, "fail_delay", delay)

    async def go():
        tr = httpx.ASGITransport(app=admin_app, client=("203.0.113.9", 1))
        async with httpx.AsyncClient(transport=tr, base_url="https://testserver") as c:
            n = 8
            t = time.monotonic()
            rs = await asyncio.gather(*[c.post("/api/login", json={"password": "bad"}) for _ in range(n)])
            el = time.monotonic() - t
            assert all(r.status_code in (401, 429) for r in rs)
            assert el >= (sum(r.status_code == 401 for r in rs) - 1) * 0.05
            auth.reset_limiter()
            tr2 = httpx.ASGITransport(app=admin_app, client=("203.0.113.10", 1))
            async with httpx.AsyncClient(transport=tr2, base_url="https://testserver") as c2:
                rs = await asyncio.gather(*([c.post("/api/login", json={"password": "bad"}) for _ in range(5)]
                                            + [c2.post("/api/login", json={"password": "secret-pass-123"})]))
            assert rs[-1].status_code == 200
            # same key: only one in-flight evaluation, the rest get an immediate 429
            auth.reset_limiter()
            rs = await asyncio.gather(*[c.post("/api/login", json={"password": "bad"}) for _ in range(6)])
            assert sorted(r.status_code for r in rs) == [401] + [429] * 5
            assert auth.BUSY_MESSAGE in [r.json()["detail"] for r in rs if r.status_code == 429]
    asyncio.run(go())
    auth.reset_limiter()


def test_private_key_failures_serialized(monkeypatch):
    import asyncio
    import time
    import httpx
    from app import auth
    auth.reset_limiter()
    monkeypatch.setattr(auth, "SHARED_DELAY", 0.0)

    async def delay(extra=0.0):
        await asyncio.sleep(0.05)
    monkeypatch.setattr(auth, "fail_delay", delay)

    async def go():
        n = 8
        cs = [httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app, client=(f"10.0.0.{7 + i}", 1)),
                                base_url="https://testserver") for i in range(n)]
        try:
            t = time.monotonic()
            rs = await asyncio.gather(*[c.post("/api/login", json={"password": "bad"}) for c in cs])
            assert all(r.status_code == 401 for r in rs)  # private key never hard-locked
            assert time.monotonic() - t >= (n - 1) * 0.05
        finally:
            for c in cs:
                await c.aclose()
    asyncio.run(go())
    auth.reset_limiter()


def test_flooding_key_does_not_starve_owner(monkeypatch):
    import asyncio
    import time
    import httpx
    from app import auth
    auth.reset_limiter()

    async def delay(extra=0.0):
        await asyncio.sleep(0.2)
    monkeypatch.setattr(auth, "fail_delay", delay)

    async def go():
        mk = lambda ip: httpx.AsyncClient(transport=httpx.ASGITransport(app=admin_app, client=(ip, 1)),
                                          base_url="https://testserver")
        async with mk("10.0.0.50") as atk, mk("10.0.0.51") as owner:
            flood = [asyncio.create_task(atk.post("/api/login", json={"password": "bad"})) for _ in range(40)]
            await asyncio.sleep(0.05)
            t = time.monotonic()
            r = await owner.post("/api/login", json={"password": "secret-pass-123"})
            assert r.status_code == 200 and time.monotonic() - t < 1.0
            rs = await asyncio.gather(*flood)
            assert sum(x.status_code == 401 for x in rs) == 1 and sum(x.status_code == 429 for x in rs) == 39
    asyncio.run(go())
    auth.reset_limiter()
