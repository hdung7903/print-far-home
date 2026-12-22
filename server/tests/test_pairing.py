import threading
import time

import pytest

from .test_v3 import ADMIN_PW, TestClient, admin_app, lan, tail, clean  # noqa: F401


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from app import channel, pairing
    monkeypatch.setattr(channel, "tailscale_ips", lambda refresh=False: ["100.100.1.1"])
    pairing.reset()
    pairing.open_window()  # most tests pair from a LAN machine while the window is open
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


def approve(a, r):
    resp = a.post("/api/agents/pair/approve", json={"pair_id": r["pair_id"], "code": r["code"]})
    assert resp.status_code == 200, resp.text
    return resp.json()["agent"]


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
        st = a.get("/api/agents/pairing").json()
        assert st["open_until"] and set(st) == {"open_until", "requests"}
        lst = st["requests"]
        assert len(lst) == 1 and lst[0]["hostname"] == "PC-Kế-toán" and lst[0]["ip"] == "192.168.1.50"
        assert "code" not in lst[0] and "poll_secret" not in lst[0]
        assert a.post("/api/agents/pair/lookup", json={"code": "AAAA-AAAA"}).status_code == 404
        assert a.post("/api/agents/pair/approve", json={"pair_id": lst[0]["pair_id"], "code": "AAAA-AAAA"}).status_code == 404
        code = r["code"].lower().replace("-", " ")
        look = a.post("/api/agents/pair/lookup", json={"code": code}).json()
        assert look["pair_id"] == lst[0]["pair_id"] and look["hostname"] == "PC-Kế-toán" and look["network"] == "lan"
        assert look["ip"] == "192.168.1.50" and "code" not in look
        # both pair_id and code must match the same live request
        assert a.post("/api/agents/pair/approve", json={"pair_id": "nope", "code": code}).status_code == 404
        assert a.post("/api/agents/pair/approve", json={"code": code}).status_code == 422
        ok = a.post("/api/agents/pair/approve", json={"pair_id": look["pair_id"], "code": code, "name": "Kế toán"})
        assert ok.status_code == 200 and ok.json()["agent"]["name"] == "Kế toán"
        assert a.get("/api/agents/pairing").json()["requests"] == []
        assert a.post("/api/agents/pair/approve", json={"pair_id": look["pair_id"], "code": r["code"]}).status_code == 404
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
        ag = approve(a, r)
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
        assert a.get("/api/agents/pairing").json()["requests"] == []
        assert a.post("/api/agents/pair/approve", json={"pair_id": r["pair_id"], "code": r["code"]}).status_code == 404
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
    pairing.open_window()
    for i in range(10):
        for j in range(3):
            with lan(peer=f"10.0.{i}.1") as c:
                r = c.post("/api/agent/pair", json={"hostname": "x"})
                assert r.status_code == (200 if i * 3 + j < 30 else 429)


def test_admin_endpoints_hidden_on_print_channel():
    with lan() as c:
        for m, p in (("get", "/api/agents/pairing"), ("get", "/api/agents/pair-command"),
                     ("delete", "/api/agents/pairing/x"), ("post", "/api/agents/pairing/open"),
                     ("post", "/api/agents/pairing/close"), ("post", "/api/agents/pair/lookup")):
            assert getattr(c, m)(p).status_code == 404
        assert c.post("/api/agents/pair/approve", json={"pair_id": "x", "code": "x"}).status_code == 404
        assert c.post("/api/agent/pair", json={"hostname": "x"}).status_code == 200  # window is open
    with TestClient(admin_app, base_url="https://testserver", client=("100.100.2.2", 1)) as c:
        assert c.get("/api/agents/pairing").status_code == 401


def test_window_gates_untrusted_channels(monkeypatch):
    from app import pairing
    a = admin()
    pairing.close_window()
    assert a.get("/api/agents/pairing").json() == {"open_until": None, "requests": []}
    with lan() as dev, tail() as ts:
        r = dev.post("/api/agent/pair", json={"hostname": "x"})
        assert r.status_code == 403 and r.json()["detail"].startswith("Chủ máy chưa mở ghép nối")
        assert ts.post("/api/agent/pair", json={"hostname": "t"}).status_code == 200  # admin channel always accepted
        o = a.post("/api/agents/pairing/open").json()
        assert o["open_until"] > time.time() + 590
        assert a.get("/api/agents/pairing").json()["open_until"] == o["open_until"]
        assert dev.post("/api/agent/pair", json={"hostname": "x"}).status_code == 200
        assert a.post("/api/agents/pairing/close").json() == {"open_until": None}
        assert dev.post("/api/agent/pair", json={"hostname": "x"}).status_code == 403
        assert a.get("/api/agents/pair-command", params={"via": "public"}).status_code == 200  # opens it again
        assert a.get("/api/agents/pairing").json()["open_until"]
        assert dev.post("/api/agent/pair", json={"hostname": "x"}).status_code == 200
        real = time.time
        monkeypatch.setattr(pairing.time, "time", lambda: real() + 601)  # window lapses by itself
        assert a.get("/api/agents/pairing").json()["open_until"] is None
        assert dev.post("/api/agent/pair", json={"hostname": "x"}).status_code == 403
    a.__exit__(None, None, None)


def test_admin_channel_skips_global_cap_and_ipv6_grouping():
    from app import pairing
    with tail() as ts:
        for i in range(2):
            pairing.reset()
            pairing.open_window()
    pairing.reset()
    pairing.open_window()
    for i in range(10):
        for j in range(3):
            with lan(peer=f"10.0.{i}.1") as c:
                assert c.post("/api/agent/pair", json={"hostname": "x"}).status_code == 200
    with lan(peer="10.9.9.9") as c:
        assert c.post("/api/agent/pair", json={"hostname": "x"}).status_code == 429  # global cap for the print channel
    for i in range(3):
        with tail(peer=f"100.100.3.{i}") as ts:  # admin channel ignores the global cap
            assert ts.post("/api/agent/pair", json={"hostname": "t"}).status_code == 200
    pairing.reset()
    pairing.open_window()
    # IPv6 grouped by /64, IPv4-mapped normalised to IPv4
    for i in range(3):
        with lan(peer=f"2001:db8:1:2::{i + 1}") as c:
            assert c.post("/api/agent/pair", json={"hostname": "x"}).status_code == 200
    with lan(peer="2001:db8:1:2:ffff::9") as c:
        assert c.post("/api/agent/pair", json={"hostname": "x"}).status_code == 429
    with lan(peer="2001:db8:1:3::1") as c:
        assert c.post("/api/agent/pair", json={"hostname": "x"}).status_code == 200
    assert pairing.channel.ip_key("::ffff:192.168.1.5") == "192.168.1.5"
    pairing.reset()
    pairing.open_window()
    for i in range(3):
        with lan(peer="::ffff:192.168.1.50") as c:
            c.post("/api/agent/pair", json={"hostname": "x"})
    with lan(peer="192.168.1.50") as c:
        assert c.post("/api/agent/pair", json={"hostname": "x"}).status_code == 429


def test_network_labels():
    from app import channel
    n = channel.network_label
    assert n("100.100.2.2") == "tailnet" and n("fd7a:115c:a1e0::5") == "tailnet"
    assert n("127.0.0.1") == "loopback" and n("::1") == "loopback"
    assert n("192.168.1.5") == "lan" and n("10.0.0.1") == "lan" and n("169.254.1.1") == "lan" and n("fd00::1") == "lan"
    assert n("8.8.8.8") == "public" and n("2606:4700::1") == "public" and n("garbage") == "public"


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
        ag = approve(a, r)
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
    assert c["repair"]["macos"] == "~/.pfh-agent/venv/bin/pfh-agent pair"
    assert a.get("/api/agents/pair-command", params={"via": "bogus"}).status_code == 400
    monkeypatch.setattr(config, "TAILNET_URL", "http://100.100.1.1:8000", raising=False)
    t = a.get("/api/agents/pair-command", params={"via": "tailscale"})
    assert t.status_code == 200 and t.json()["open_until"]
    assert "| sudo PFH_SERVER=http://100.100.1.1:8000 " in t.json()["install"]["linux"]
    assert "PFH_ALLOW_HTTP" not in t.json()["install"]["linux"] + t.json()["install"]["windows"]
    a.__exit__(None, None, None)


def test_repair_replaces_existing_agent():
    from app import db
    a = admin()
    with lan() as dev:
        r1 = new_req(dev, "PC-Re")
        first = approve(a, r1)
        dev.get("/api/agent/pair/" + r1["pair_id"], headers=hdr(r1))
        db.x("UPDATE agents SET hostname=? WHERE id=?", ("PC-Re", first["id"]))
        old_row = db.agent_by_id(first["id"])
        r2 = new_req(dev, "pc-re")
        look = a.post("/api/agents/pair/lookup", json={"code": r2["code"]}).json()
        assert look["existing_agent"] == {"id": first["id"], "name": "PC-Re"}
        assert a.post("/api/agents/pair/approve", json={"pair_id": r2["pair_id"], "code": r2["code"],
                                                         "replace_agent_id": "nope"}).status_code == 404
        assert a.post("/api/agents/pair/approve", json={"pair_id": r2["pair_id"], "code": r2["code"],
                                                         "replace_agent_id": "local"}).status_code == 400
        ok = a.post("/api/agents/pair/approve", json={"pair_id": r2["pair_id"], "code": r2["code"],
                                                       "replace_agent_id": first["id"]})
        assert ok.status_code == 200 and ok.json()["agent"]["id"] == first["id"]
        got = dev.get("/api/agent/pair/" + r2["pair_id"], headers=hdr(r2)).json()
        assert got["agent_id"] == first["id"]
        assert db.agent_by_id(first["id"])["token_sha256"] == db.sha(got["token"]) != old_row["token_sha256"]
        assert db.q1("SELECT COUNT(*) n FROM agents WHERE id=?", (first["id"],))["n"] == 1
        assert len([x for x in a.get("/api/agents").json() if x["id"] == first["id"]]) == 1
        r3 = new_req(dev, "brand-new")
        assert a.post("/api/agents/pair/lookup", json={"code": r3["code"]}).json()["existing_agent"] is None
    a.delete("/api/agents/" + first["id"])
    a.__exit__(None, None, None)


def test_lookup_labels_unverified_cgnat():
    a = admin()
    # 100.x peer reaching a non-Tailscale local address -> print channel -> "cgnat", not "tailnet"
    with tail(peer="100.70.0.9", local="10.0.0.2") as c:
        r = new_req(c, host="cg")
    assert a.post("/api/agents/pair/lookup", json={"code": r["code"]}).json()["network"] == "cgnat"
    with tail() as t:  # real tailnet (local address is a known Tailscale IP) -> admin channel -> "tailnet"
        r2 = new_req(t, host="ts")
    assert a.post("/api/agents/pair/lookup", json={"code": r2["code"]}).json()["network"] == "tailnet"
    a.__exit__(None, None, None)


def test_windows_commands_carry_allow_http_for_lan(monkeypatch):
    from app import channel, config
    monkeypatch.setattr(channel, "tailscale_ips", lambda refresh=False: [])
    monkeypatch.setattr(config, "PUBLIC_URL", "http://192.168.1.2:8080")
    monkeypatch.setattr(config, "ALLOW_HTTP_INSTALL", True)
    a = admin()
    c = a.get("/api/agents/pair-command?via=public").json()
    assert c["install"]["windows"].startswith("$env:PFH_ALLOW_HTTP='1'; ") and "PFH_ALLOW_HTTP=1" in c["install"]["linux"]
    r = a.post("/api/agents", json={"name": "w", "via": "public"}).json()
    assert r["install"]["windows"].startswith("$env:PFH_ALLOW_HTTP='1'; ")
    a.delete("/api/agents/" + r["agent"]["id"])
    monkeypatch.setattr(config, "PUBLIC_URL", "https://print.example.com")
    assert "PFH_ALLOW_HTTP" not in a.get("/api/agents/pair-command?via=public").json()["install"]["windows"]
    a.__exit__(None, None, None)
