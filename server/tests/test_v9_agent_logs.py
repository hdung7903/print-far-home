"""GET /api/agents/{id}/logs relay (docs/CONTRACT-v9.md, "Xem nhật ký agent")."""
import asyncio
import threading
import time

from .test_flow import _mk_agent  # noqa: F401  (sets env first)
from .test_v2 import client  # noqa: F401
from .test_v3 import lan


def _hello_v(ws, version):
    ws.send_json({"type": "hello", "hostname": "h", "os": "linux", "version": version})


def _wait_version(aid, version):
    from app import db
    for _ in range(100):
        a = db.agent_by_id(aid)
        if a and a["version"] == version:
            return
        time.sleep(0.05)
    raise AssertionError("hello not processed")


def _get(c, aid, out, qs=""):
    out.append(c.get(f"/api/agents/{aid}/logs{qs}"))


def test_logs_relay_roundtrip_clamp_and_timeout(client):
    from app import hub
    c = client
    aid, hdr, _ = _mk_agent(c)
    assert c.get(f"/api/agents/{aid}/logs").status_code == 409   # offline, like diagnose
    assert c.get("/api/agents/nope/logs").status_code == 404
    with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
        _hello_v(ws, "1.2.2")
        _wait_version(aid, "1.2.2")
        for qs, want in (("", 300), ("?lines=5", 50), ("?lines=99999", 1000), ("?lines=700", 700)):
            out = []
            t = threading.Thread(target=_get, args=(c, aid, out, qs))
            t.start()
            f = ws.receive_json()
            assert f["type"] == "logs" and f["request_id"] and f["lines"] == want
            ws.send_json({"type": "logs", "request_id": "wrong", "ok": True, "text": "x"})  # ignored
            ws.send_json({"type": "logs", "request_id": f["request_id"], "ok": True, "path": "p", "text": "a\nb", "error": ""})
            t.join(10)
            assert out[0].status_code == 200
            assert out[0].json() == {"ok": True, "path": "p", "text": "a\nb", "error": ""}
        # missing file: agent says ok false, hub relays it as 200
        out = []
        t = threading.Thread(target=_get, args=(c, aid, out))
        t.start()
        f = ws.receive_json()
        ws.send_json({"type": "logs", "request_id": f["request_id"], "ok": False, "path": "p", "text": "", "error": "Không tìm thấy"})
        t.join(10)
        assert out[0].json()["ok"] is False and out[0].json()["error"] == "Không tìm thấy"
        # timeout
        old, hub.LOGS_TIMEOUT = hub.LOGS_TIMEOUT, 0.3
        try:
            out = []
            t = threading.Thread(target=_get, args=(c, aid, out))
            t.start()
            assert ws.receive_json()["type"] == "logs"
            t.join(10)
            assert out[0].status_code == 504
        finally:
            hub.LOGS_TIMEOUT = old
        assert not hub._logs


def test_logs_old_agent_gets_clear_error_without_sending(client):
    c = client
    aid, hdr, _ = _mk_agent(c)
    with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
        _hello_v(ws, "1.2.1")
        _wait_version(aid, "1.2.1")
        r = c.get(f"/api/agents/{aid}/logs")
        assert r.status_code == 409 and "Agent cũ chưa hỗ trợ xem nhật ký" in r.json()["detail"]


def test_logs_route_hidden_on_print_channel():
    with lan() as c:
        assert c.get("/api/agents/local/logs").status_code == 404
        assert c.get("/api/agents/nope/logs?lines=300").status_code == 404


def test_logs_unknown_version_counts_as_too_old(client):
    c = client
    for ver in ("", "dev"):
        aid, hdr, _ = _mk_agent(c)
        with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
            _hello_v(ws, ver or "")
            time.sleep(0.3)
            r = c.get(f"/api/agents/{aid}/logs")
            assert r.status_code == 409 and "Agent cũ chưa hỗ trợ xem nhật ký" in r.json()["detail"]


def test_hub_redacts_logs_again():
    from app import hub
    assert hub.logredact.redact_text("ok line\nPFH_TOKEN=abcd1234efgh\nipp://u:pw@h/x\nK7QM-X3PT") == "ok line\nPFH_TOKEN=***\nipp://***@h/x\n****-****"


def test_other_agents_request_id_is_ignored(client):
    from app import hub
    c = client
    a, ha, _ = _mk_agent(c, "A")
    b, hb, _ = _mk_agent(c, "B")
    with c.websocket_connect("/api/agent/ws", headers=ha) as wa, c.websocket_connect("/api/agent/ws", headers=hb) as wb:
        _hello_v(wa, "1.2.2")
        _hello_v(wb, "1.2.2")
        _wait_version(a, "1.2.2")
        _wait_version(b, "1.2.2")
        out = []
        t = threading.Thread(target=_get, args=(c, a, out))
        t.start()
        f = wa.receive_json()
        wb.send_json({"type": "logs", "request_id": f["request_id"], "ok": True, "text": "FROM B"})  # not A's answer
        time.sleep(0.3)
        assert not out
        wa.send_json({"type": "logs", "request_id": f["request_id"], "ok": True, "path": "p", "text": "FROM A", "error": ""})
        t.join(10)
        assert out[0].json()["text"] == "FROM A"


def test_disconnect_mid_request_returns_409_fast(client):
    from app import hub
    c = client
    aid, hdr, _ = _mk_agent(c)
    out = []
    t0 = time.time()
    with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
        _hello_v(ws, "1.2.2")
        _wait_version(aid, "1.2.2")
        t = threading.Thread(target=_get, args=(c, aid, out))
        t.start()
        assert ws.receive_json()["type"] == "logs"
    t.join(10)
    assert out[0].status_code == 409 and time.time() - t0 < 10
    assert not hub._logs and not hub._logs_inflight


def test_concurrent_requests_share_one_in_flight_call(client):
    c = client
    aid, hdr, _ = _mk_agent(c)
    with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
        _hello_v(ws, "1.2.2")
        _wait_version(aid, "1.2.2")
        out = []
        ts = [threading.Thread(target=_get, args=(c, aid, out)) for _ in range(2)]
        ts[0].start()
        f = ws.receive_json()
        ts[1].start()
        time.sleep(0.4)  # second caller must not send another frame
        ws.send_json({"type": "logs", "request_id": f["request_id"], "ok": True, "path": "p", "text": "one", "error": ""})
        for t in ts:
            t.join(10)
        assert [r.json()["text"] for r in out] == ["one", "one"]
        ws.send_json({"type": "ping"})


def test_hub_redaction_linear_on_hostile_long_line():
    import time
    from app import logredact
    t = time.monotonic()
    out = logredact.redact_text("token" * 60000 + "\n" + "a." * 150000 + "\n" + "http://" * 40000)
    assert time.monotonic() - t < 1.0
    assert all(len(l) <= logredact.MAX_LINE_CHARS for l in out.split("\n"))


def test_bigger_request_does_not_share_smaller_in_flight_call(client):
    c = client
    aid, hdr, _ = _mk_agent(c)
    with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
        _hello_v(ws, "1.2.2")
        _wait_version(aid, "1.2.2")
        out = []
        t1 = threading.Thread(target=_get, args=(c, aid, out, "?lines=300"))
        t1.start()
        f1 = ws.receive_json()
        t2 = threading.Thread(target=_get, args=(c, aid, out, "?lines=1000"))
        t2.start()
        f2 = ws.receive_json()  # its own frame, asking for 1000
        assert f2["lines"] == 1000 and f2["request_id"] != f1["request_id"]
        ws.send_json({"type": "logs", "request_id": f2["request_id"], "ok": True, "path": "p", "text": "big", "error": ""})
        ws.send_json({"type": "logs", "request_id": f1["request_id"], "ok": True, "path": "p", "text": "small", "error": ""})
        t1.join(10)
        t2.join(10)
        assert sorted(r.json()["text"] for r in out) == ["big", "small"]
