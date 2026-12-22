import threading
import time

import pytest

from .test_v3 import ADMIN_PW, TestClient, admin_app, lan, tail, clean  # noqa: F401


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from app import channel, pairing
    monkeypatch.setattr(channel, "tailscale_ips", lambda refresh=False: ["100.100.1.1"])
    pairing.reset()
    yield
    pairing.reset()


def admin():
    c = TestClient(admin_app, base_url="https://testserver", client=("100.100.2.2", 1))
    c.__enter__()
    assert c.post("/api/login", json={"password": ADMIN_PW}).status_code == 200
    return c


def new_req(c, host="PC-Kế-toán"):
    r = c.post("/api/agent/pair", json={"hostname": host, "os": "windows", "version": "1.2.3"})
    assert r.status_code == 200, r.text
    return r.json()


def hdr(r):
    return {"Authorization": "Bearer " + r["poll_secret"]}


def test_full_flow():
    from app import db
    a = admin()
    with lan() as dev:
        r = new_req(dev)
        assert len(r["code"]) == 9 and r["code"][4] == "-" and r["expires_in"] == 600
        assert set(r["code"].replace("-", "")) <= set("23456789ABCDEFGHJKMNPQRSTUVWXYZ")
        assert dev.get("/api/agent/pair/" + r["pair_id"], headers=hdr(r), params={"wait": 0}).json() == {"status": "pending"}
        lst = a.get("/api/agents/pairing").json()
        assert len(lst) == 1 and lst[0]["hostname"] == "PC-Kế-toán" and lst[0]["ip"] == "192.168.1.50"
        assert "code" not in lst[0] and "poll_secret" not in lst[0]
        assert a.post("/api/agents/pair/approve", json={"code": "AAAA-AAAA"}).status_code == 404
        code = r["code"].lower().replace("-", " ")
        ok = a.post("/api/agents/pair/approve", json={"code": code, "name": "Kế toán"})
        assert ok.status_code == 200 and ok.json()["agent"]["name"] == "Kế toán"
        assert a.get("/api/agents/pairing").json() == []
        assert a.post("/api/agents/pair/approve", json={"code": r["code"]}).status_code == 404
        got = dev.get("/api/agent/pair/" + r["pair_id"], headers=hdr(r)).json()
        assert got["status"] == "approved" and got["agent_id"] == ok.json()["agent"]["id"]
        assert db.q1("SELECT token_sha256 FROM agents WHERE id=?", (got["agent_id"],))["token_sha256"] == db.sha(got["token"])
        with a.websocket_connect("/api/agent/ws", headers={"Authorization": "Bearer " + got["token"]}) as ws:
            ws.send_json({"type": "hello", "hostname": "h", "os": "linux", "version": "1"})
        assert dev.get("/api/agent/pair/" + r["pair_id"], headers=hdr(r)).status_code == 410
    a.delete("/api/agents/" + got["agent_id"])
    a.__exit__(None, None, None)


def test_default_name_wrong_secret_and_reject():
    a = admin()
    with lan() as dev:
        r = new_req(dev, "HOST1")
        for h in ({"Authorization": "Bearer nope"}, {}):
            assert dev.get("/api/agent/pair/" + r["pair_id"], headers=h, params={"wait": 0}).status_code == 410
        assert dev.get("/api/agent/pair/zzz", headers=hdr(r), params={"wait": 0}).status_code == 410
        assert a.delete("/api/agents/pairing/" + r["pair_id"]).json() == {"ok": True}
        assert dev.get("/api/agent/pair/" + r["pair_id"], headers=hdr(r), params={"wait": 0}).status_code == 410
        r = new_req(dev, "HOST2")
        ag = a.post("/api/agents/pair/approve", json={"code": r["code"]}).json()["agent"]
        assert ag["name"] == "HOST2"
        a.delete("/api/agents/" + ag["id"])
    a.__exit__(None, None, None)


def test_expiry(monkeypatch):
    from app import pairing
    a = admin()
    with lan() as dev:
        r = new_req(dev)
        real = time.time
        monkeypatch.setattr(pairing.time, "time", lambda: real() + 601)
        assert a.get("/api/agents/pairing").json() == []
        assert a.post("/api/agents/pair/approve", json={"code": r["code"]}).status_code == 404
        assert dev.get("/api/agent/pair/" + r["pair_id"], headers=hdr(r), params={"wait": 0}).status_code == 410
    a.__exit__(None, None, None)


def test_limits():
    with lan() as dev:
        for _ in range(3):
            new_req(dev)
        r = dev.post("/api/agent/pair", json={"hostname": "x"})
        assert r.status_code == 429 and "Quá nhiều" in r.json()["detail"]
    with lan(peer="192.168.1.51") as other:
        new_req(other)
    from app import pairing
    pairing.reset()
    for i in range(10):
        for j in range(3):
            with lan(peer=f"10.0.{i}.1") as c:
                r = c.post("/api/agent/pair", json={"hostname": "x"})
                assert r.status_code == (200 if i * 3 + j < 30 else 429)


def test_admin_endpoints_hidden_on_print_channel():
    with lan() as c:
        for m, p in (("get", "/api/agents/pairing"), ("get", "/api/agents/pair-command"),
                     ("delete", "/api/agents/pairing/x")):
            assert getattr(c, m)(p).status_code == 404
        assert c.post("/api/agents/pair/approve", json={"code": "x"}).status_code == 404
        assert c.post("/api/agent/pair", json={"hostname": "x"}).status_code == 200  # open to all channels
    with TestClient(admin_app, base_url="https://testserver", client=("100.100.2.2", 1)) as c:
        assert c.get("/api/agents/pairing").status_code == 401


def test_long_poll_wakes_on_approval():
    a = admin()
    with lan() as dev:
        r = new_req(dev)
        out = {}

        def poll():
            t = time.time()
            out["r"] = dev.get("/api/agent/pair/" + r["pair_id"], headers=hdr(r), params={"wait": 20})
            out["t"] = time.time() - t

        th = threading.Thread(target=poll)
        th.start()
        time.sleep(0.5)
        ag = a.post("/api/agents/pair/approve", json={"code": r["code"]}).json()["agent"]
        th.join(10)
        assert out["r"].json()["status"] == "approved" and out["t"] < 5
        a.delete("/api/agents/" + ag["id"])
    a.__exit__(None, None, None)


def test_pair_command(monkeypatch):
    from app import config
    a = admin()
    c = a.get("/api/agents/pair-command", params={"via": "public"}).json()
    assert c["via"] == "public" and "PFH_TOKEN" not in c["install"]["linux"] + c["install"]["windows"]
    assert c["install"]["linux"].startswith("curl -fsSL https://print.example.com/agent/install.sh | sudo PFH_SERVER=")
    assert c["install"]["windows"].endswith("irm https://print.example.com/agent/install.ps1 | iex")
    assert c["repair"]["linux"] == "sudo pfh-agent pair"
    assert a.get("/api/agents/pair-command", params={"via": "bogus"}).status_code == 400
    monkeypatch.setattr(config, "TAILNET_URL", "http://100.100.1.1:8000", raising=False)
    t = a.get("/api/agents/pair-command", params={"via": "tailscale"})
    if t.status_code == 200:
        assert "sudo PFH_ALLOW_HTTP=1 PFH_SERVER=http://" in t.json()["install"]["linux"]
    a.__exit__(None, None, None)
