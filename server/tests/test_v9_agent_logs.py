"""GET /api/agents/{id}/logs relay (docs/CONTRACT-v9.md, "Xem nhật ký agent")."""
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
