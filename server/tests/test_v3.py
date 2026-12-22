import pytest

from .test_flow import TestClient, admin_app, make_pdf, public_app  # noqa: F401  (sets env first)

ADMIN_PW = "secret-pass-123"
SHARE_PW = "share-pass-9"


def tail(peer="100.100.2.2", local="100.100.1.1", app=None):
    """Client that looks like a tailnet peer reaching the hub's tailscale address."""
    return TestClient(app or public_app, base_url=f"http://{local}", client=(peer, 5000))


def lan(peer="192.168.1.50", local="192.168.1.2"):
    return TestClient(public_app, base_url=f"http://{local}", client=(peer, 5000))


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    from app import auth, config, db
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "ADMIN_NETWORKS", "tailscale")
    auth.reset_limiter()
    yield
    if db._conn is not None:
        db.del_setting(auth.SHARE_KEY)
        db.x("DELETE FROM sessions")
    auth.reset_limiter()


def scope(peer, local, headers=()):
    return {"type": "http", "client": (peer, 1), "server": (local, 80), "headers": list(headers)}


def test_classify():
    from app import channel, config
    c = channel.classify
    assert c(scope("100.100.2.2", "100.100.1.1")) == "admin"
    assert c(scope("100.100.2.2", "127.0.0.1")) == "print"      # reverse proxy / tailscale serve on same host
    assert c(scope("192.168.1.9", "100.100.1.1")) == "print"    # LAN packet to the 100.x address
    assert c(scope("::ffff:100.100.2.2", "::ffff:100.100.1.1")) == "admin"
    channel.set_known_tailnet_ips(["100.100.1.1", "fd7a:115c:a1e0::1"])
    assert c(scope("fd7a:115c:a1e0::5", "fd7a:115c:a1e0::1")) == "admin"
    assert c(scope("100.100.2.2", "fd7a:115c:a1e0::1")) == "admin"
    assert c(scope("fd7a:115c:a1e0::5", "fd7a:115c:a1e0::2")) == "print"
    assert c(scope("127.0.0.1", "127.0.0.1")) == "print"
    assert c(scope("garbage", "100.100.1.1")) == "print"
    assert c({"type": "http", "client": None, "server": None}) == "print"
    # XFF / Forwarded / Host never matter
    assert c(scope("8.8.8.8", "10.0.0.2", [(b"x-forwarded-for", b"100.100.2.2"), (b"host", b"100.100.1.1")])) == "print"
    config.ADMIN_NETWORKS = "none"
    assert c(scope("100.100.2.2", "100.100.1.1")) == "print"
    config.ADMIN_NETWORKS = "10.0.0.0/8, tailscale"
    assert c(scope("10.1.1.1", "10.2.2.2")) == "admin" and c(scope("100.64.0.1", "100.100.1.1")) == "admin"
    assert c(scope("100.64.0.1", "100.64.0.2")) == "print"  # in CGNAT but not this host's address
    config.ADMIN_NETWORKS = "bogus,192.168.1.0/24"
    assert c(scope("192.168.1.5", "192.168.1.2")) == "admin"


def test_tailnet_requires_known_local_ip(monkeypatch):
    from app import channel, config
    c = channel.classify
    assert c(scope("100.100.2.2", "100.100.1.1")) == "admin"
    assert c(scope("100.100.2.2", "100.100.7.7")) == "print"  # 100.x but not an address Tailscale reports for us
    monkeypatch.setattr(channel, "_known_tailnet", frozenset())
    assert c(scope("100.100.2.2", "100.100.1.1")) == "print"  # unknown/empty set -> print
    monkeypatch.setattr(config, "ADMIN_NETWORKS", "100.64.0.0/10")  # explicit CIDR: plain both-ends rule
    assert c(scope("100.100.2.2", "100.100.7.7")) == "admin"
    assert c(scope("192.168.1.1", "100.100.7.7")) == "print"
    monkeypatch.setattr(config, "ADMIN_NETWORKS", "10.0.0.0/8")
    assert c(scope("10.1.1.1", "10.2.2.2")) == "admin"


def test_refresh_known_tailnet(monkeypatch):
    from app import channel
    monkeypatch.undo()  # drop conftest stubs for refresh_known_tailnet
    monkeypatch.setattr(channel, "tailscale_info", lambda refresh=False: {"ips": ["100.9.9.9"], "dns_name": None})
    monkeypatch.setattr(channel, "_known_tailnet", frozenset())
    assert channel.refresh_known_tailnet() == ["100.9.9.9"]
    assert {str(a) for a in channel.known_tailnet_ips()} == {"100.9.9.9"}
    monkeypatch.setattr(channel, "tailscale_info", lambda refresh=False: {"ips": [], "dns_name": None})
    channel.refresh_known_tailnet()
    assert {str(a) for a in channel.known_tailnet_ips()} == {"100.9.9.9"}  # transient CLI failure keeps last set
    channel.set_known_tailnet_ips([])


def test_forced_admin_listener_peers(monkeypatch, tmp_path):
    from app import channel
    monkeypatch.setattr(channel, "forced_admin_ok", channel._orig_forced_admin_ok)
    route = tmp_path / "route"
    # default via 172.17.0.1 on eth0 (172.17.0.0/16) + second Coolify-style network 10.0.1.0/24 on eth1
    route.write_text("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
                     "eth0\t00000000\t010011AC\t0003\t0\t0\t0\t00000000\n"
                     "eth0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\n"
                     "eth1\t0001000A\t00000000\t0001\t0\t0\t0\t00FFFFFF\n"
                     "eth1\t0002000A\t0100010A\t0003\t0\t0\t0\t00FFFFFF\n")  # 10.0.2.0/24 via 10.1.0.1
    monkeypatch.setattr(channel, "ROUTE_FILE", str(route))
    assert channel.container_gateway() == "172.17.0.1"
    assert {str(x) for x in channel.bridge_gateways()} == {"172.17.0.1", "10.1.0.1"}  # actual gateways, not guessed .1
    ok = lambda peer: channel.forced_admin_ok({"client": (peer, 1)})  # noqa: E731
    monkeypatch.delenv("PFH_IN_CONTAINER", raising=False)
    assert ok("127.0.0.1") and ok("::1") and ok("::ffff:127.0.0.1")
    assert not ok("172.17.0.1") and not ok("8.8.8.8") and not ok("100.100.2.2")  # native: loopback only
    monkeypatch.setenv("PFH_IN_CONTAINER", "1")
    sysnet = tmp_path / "net"
    (sysnet / "eth0").mkdir(parents=True)
    monkeypatch.setattr(channel, "host_network", lambda: channel.__dict__["_hn"](str(sysnet)))
    assert ok("127.0.0.1") and ok("172.17.0.1") and ok("10.1.0.1")
    assert not ok("10.0.1.1") and not ok("172.17.0.2") and not ok("10.0.1.7") and not ok("8.8.8.8") and not ok("100.100.2.2")
    assert not ok("100.101.2.3")
    monkeypatch.setenv("ADMIN_TRUST_TAILNET", "true")  # admin port published on the Tailscale IP
    assert ok("100.101.2.3") and ok("fd7a:115c:a1e0::9") and not ok("8.8.8.8")
    monkeypatch.delenv("ADMIN_TRUST_TAILNET")
    (sysnet / "docker0").mkdir()  # network_mode: host -> never trust gateways
    assert ok("127.0.0.1") and not ok("172.17.0.1") and not ok("10.0.1.1")
    (sysnet / "docker0").rmdir()
    monkeypatch.setattr(channel, "ROUTE_FILE", str(tmp_path / "missing"))
    assert not ok("172.17.0.1")


class _NoLifespan:
    def __init__(self, app, client):
        self.c = TestClient(app, client=client)

    def __enter__(self):
        return self.c

    def __exit__(self, *a):
        self.c.close()


def test_cloudflare_real_ip(monkeypatch):
    from app import main
    seen = {}

    async def probe(scope, receive, send):
        if scope["type"] != "http":
            return
        seen["client"] = scope["client"][0]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    from app import channel
    app = channel.wrap(probe, None)
    hdr = {"CF-Connecting-IP": "203.0.113.9"}
    monkeypatch.setenv("TRUST_CLOUDFLARE", "true")
    with _NoLifespan(app, client=("172.70.1.2", 1)) as c:  # direct from a Cloudflare edge
        c.get("/", headers=hdr)
        assert seen["client"] == "203.0.113.9"
    with _NoLifespan(app, client=("198.51.100.7", 1)) as c:  # not Cloudflare: header ignored
        c.get("/", headers=hdr)
        assert seen["client"] == "198.51.100.7"
    with _NoLifespan(app, client=("127.0.0.1", 1)) as c:  # trusted proxy says client is a CF edge
        c.get("/", headers={**hdr, "X-Forwarded-For": "172.70.1.2"})
        assert seen["client"] == "203.0.113.9"
    with _NoLifespan(app, client=("172.19.0.1", 1)) as c:  # edge mode: internal hop not trusted
        c.get("/", headers=hdr)
        assert seen["client"] == "172.19.0.1"
    monkeypatch.setenv("TRUST_CLOUDFLARE", "tunnel")
    with _NoLifespan(app, client=("172.19.0.1", 1)) as c:  # tunnel: cloudflared -> Traefik -> app
        c.get("/", headers=hdr)
        assert seen["client"] == "203.0.113.9"
    with _NoLifespan(app, client=("8.8.4.4", 1)) as c:  # public non-CF peer still ignored
        c.get("/", headers=hdr)
        assert seen["client"] == "8.8.4.4"
    from app import config
    monkeypatch.setattr(config, "CLOUDFLARED_IPS", "172.19.0.0/24, 10.9.9.9")
    with _NoLifespan(app, client=("172.19.0.1", 1)) as c:  # peer inside CLOUDFLARED_IPS
        c.get("/", headers=hdr)
        assert seen["client"] == "203.0.113.9"
    with _NoLifespan(app, client=("192.168.1.50", 1)) as c:  # private LAN peer outside it: header ignored
        c.get("/", headers=hdr)
        assert seen["client"] == "192.168.1.50"
    with _NoLifespan(app, client=("172.70.1.2", 1)) as c:  # Cloudflare edge range still trusted
        c.get("/", headers=hdr)
        assert seen["client"] == "203.0.113.9"
    monkeypatch.setattr(config, "CLOUDFLARED_IPS", "")
    monkeypatch.setenv("TRUST_CLOUDFLARE", "false")
    with _NoLifespan(app, client=("172.70.1.2", 1)) as c:
        c.get("/", headers=hdr)
        assert seen["client"] == "172.70.1.2"
    assert main  # imported for env side effects


def test_forced_admin_listener_end_to_end(monkeypatch):
    from app import channel
    monkeypatch.setattr(channel, "forced_admin_ok", channel._orig_forced_admin_ok)
    monkeypatch.delenv("PFH_IN_CONTAINER", raising=False)
    with TestClient(admin_app, base_url="http://x", client=("203.0.113.5", 1)) as c:
        assert c.get("/api/whoami").json()["channel"] == "print"
        assert c.get("/api/agents").status_code == 404
    with TestClient(admin_app, base_url="http://x", client=("127.0.0.1", 1)) as c:
        assert c.get("/api/whoami").json()["channel"] == "admin"


def test_admin_host_must_be_loopback(monkeypatch):
    from app import __main__ as m
    from types import SimpleNamespace as NS
    monkeypatch.delenv("PFH_IN_CONTAINER", raising=False)
    for h in ("127.0.0.1", "::1", "localhost"):
        m.check_admin_host(NS(ADMIN_PORT=8081, ADMIN_HOST=h))
    m.check_admin_host(NS(ADMIN_PORT=0, ADMIN_HOST="0.0.0.0"))
    for h in ("0.0.0.0", "192.168.1.5", "::"):
        with pytest.raises(SystemExit) as e:
            m.check_admin_host(NS(ADMIN_PORT=8081, ADMIN_HOST=h))
        assert "không an toàn" in str(e.value)
    monkeypatch.setenv("PFH_IN_CONTAINER", "1")
    m.check_admin_host(NS(ADMIN_PORT=8001, ADMIN_HOST="0.0.0.0"))


def test_xff_does_not_change_channel():
    with lan() as c:
        r = c.get("/api/whoami", headers={"X-Forwarded-For": "100.100.2.2"})
        assert r.json()["channel"] == "print"
    with tail() as c:
        assert c.get("/api/whoami", headers={"X-Forwarded-For": "8.8.8.8"}).json()["channel"] == "admin"


def test_whoami_shapes():
    from app import db
    with tail(app=admin_app) as a, lan() as p:
        a.get("/healthz")
        assert a.get("/api/whoami").json() == {"channel": "admin", "authenticated": False, "role": None,
                                               "share_enabled": False}
        assert p.get("/api/whoami").json() == {"channel": "print", "authenticated": False, "role": None,
                                               "share_enabled": False, "passkeys": True, "passkey_rp_id": "print.example.com"}
        assert a.post("/api/login", json={"password": ADMIN_PW}).json() == {"ok": True, "role": "admin"}
        w = a.get("/api/whoami").json()
        assert w["authenticated"] is True and w["role"] == "admin" and db.get_setting("share_password") is None
        assert a.get("/api/me").json()["role"] == "admin"
    # the raw app (no wrapper) is the print channel
    from app.main import app
    with TestClient(app, base_url="http://x") as c:
        assert c.get("/api/whoami").json()["channel"] == "print"


def test_print_channel_rejects_admin_password_and_disabled_share():
    with lan() as p:
        r = p.post("/api/login", json={"password": ADMIN_PW})
        assert r.status_code == 403 and "chưa bật chia sẻ" in r.json()["detail"]
    with tail() as t:  # a tailnet connection to the public listener's tailnet address is admin
        assert t.post("/api/login", json={"password": ADMIN_PW}).json()["role"] == "admin"
    with tail(local="127.0.0.1") as p:  # same peer, but via local proxy -> print
        assert p.post("/api/login", json={"password": ADMIN_PW}).status_code == 403
        _set_share_via_db()
        assert p.post("/api/login", json={"password": ADMIN_PW}).status_code == 401


def _set_share_via_db(pw=SHARE_PW):
    from app import auth
    auth.set_share(pw)


def test_admin_endpoints_404_on_print_even_with_admin_cookie():
    from app import auth
    with tail(app=admin_app) as a:
        assert a.post("/api/login", json={"password": ADMIN_PW}).status_code == 200
        tok = a.cookies.get(auth.ADMIN_COOKIE)
        aid = a.post("/api/agents", json={"name": "x"}).json()["agent"]["id"]
    _set_share_via_db()
    with lan() as p:
        p.cookies.set(auth.ADMIN_COOKIE, tok)
        p.cookies.set(auth.USER_COOKIE, tok)  # even replayed under the print cookie name
        for method, path in (("get", "/api/agents"), ("post", "/api/agents"), ("delete", f"/api/agents/{aid}"),
                             ("post", f"/api/agents/{aid}/diagnose"), ("post", "/api/printers/test"),
                             ("get", "/api/settings"), ("put", "/api/settings/share-password"),
                             ("delete", "/api/settings/share-password"), ("post", "/api/settings/revoke-users")):
            r = p.request(method.upper(), path, json={})
            assert r.status_code == 404 and r.json() == {"detail": "Không tìm thấy"}, (method, path, r.status_code)
        assert p.get("/api/me").status_code == 401
        # no body spooled for unauthenticated/forbidden requests
        assert p.post("/api/agents", content=b"x" * (200 * 1024)).status_code == 404
        assert p.post("/api/uploads", files={"file": ("a.pdf", make_pdf())}).status_code == 401


def test_admin_unauthenticated_is_401():
    with tail(app=admin_app) as a:
        for path in ("/api/agents", "/api/settings", "/api/me"):
            assert a.get(path).status_code == 401


def test_settings_and_share_flow():
    from app import auth, db
    with tail(app=admin_app) as a, lan() as u:
        a.post("/api/login", json={"password": ADMIN_PW})
        s = a.get("/api/settings").json()
        assert s["share_enabled"] is False and s["user_sessions"] == 0 and s["admin_port"] == 8081
        assert "100.64.0.0/10" in s["admin_networks"] and set(s["tailscale"]) == {"detected", "ips", "dns_name"}
        assert s["admin_urls"][0] == "http://127.0.0.1:8081" and s["public_url"] == "https://print.example.com"
        # validation
        assert a.put("/api/settings/share-password", json={"password": "short"}).status_code == 400
        assert a.put("/api/settings/share-password", json={"password": "x" * 201}).status_code == 400
        assert a.put("/api/settings/share-password", json={"password": ADMIN_PW}).status_code == 400
        assert a.put("/api/settings/share-password", json={"password": SHARE_PW}).json() == {"ok": True}
        assert db.get_setting("share_password").startswith("scrypt$") and SHARE_PW not in db.get_setting("share_password")
        assert u.get("/api/whoami").json()["share_enabled"] is True
        assert u.post("/api/login", json={"password": "wrong-pass"}).status_code == 401
        assert u.post("/api/login", json={"password": ADMIN_PW}).status_code == 401
        r = u.post("/api/login", json={"password": SHARE_PW})
        assert r.json() == {"ok": True, "role": "user"} and u.cookies.get(auth.CLIENT_COOKIE)
        assert u.get("/api/whoami").json() == {"channel": "print", "authenticated": True, "role": "user",
                                               "share_enabled": True, "passkeys": True, "passkey_rp_id": "print.example.com"}
        assert u.get("/api/me").json()["role"] == "user" and u.get("/api/printers").status_code == 200
        assert a.get("/api/settings").json()["user_sessions"] == 1
        # changing the share password revokes user sessions
        assert a.put("/api/settings/share-password", json={"password": "another-pass-1"}).status_code == 200
        assert u.get("/api/me").status_code == 401
        assert u.post("/api/login", json={"password": SHARE_PW}).status_code == 401
        assert u.post("/api/login", json={"password": "another-pass-1"}).status_code == 200
        assert a.post("/api/settings/revoke-users").json() == {"ok": True, "revoked": 1}
        assert u.get("/api/me").status_code == 401
        # disabling revokes too, and login is refused
        u.post("/api/login", json={"password": "another-pass-1"})
        assert a.delete("/api/settings/share-password").json() == {"ok": True}
        assert u.get("/api/me").status_code == 401
        assert u.post("/api/login", json={"password": "another-pass-1"}).status_code == 403
        # admin session unaffected; logout only clears this channel's cookie
        assert a.get("/api/me").status_code == 200
        assert a.post("/api/logout").json() == {"ok": True} and a.get("/api/me").status_code == 401


def test_user_isolation_uploads_and_jobs():
    from app import auth
    _set_share_via_db()
    with tail(app=admin_app) as a, lan() as u1, lan(peer="192.168.1.51") as u2:
        a.post("/api/login", json={"password": ADMIN_PW})
        aid = a.post("/api/agents", json={"name": "N"}).json()["agent"]["id"]
        for u in (u1, u2):
            assert u.post("/api/login", json={"password": SHARE_PW}).status_code == 200
        assert u1.cookies.get(auth.CLIENT_COOKIE) != u2.cookies.get(auth.CLIENT_COOKIE)

        def mk(c):
            up = c.post("/api/uploads", files={"file": ("a.pdf", make_pdf(), "application/pdf")})
            assert up.status_code == 200, up.text
            uid = up.json()["upload"]["id"]
            j = c.post("/api/jobs", json={"upload_id": uid, "agent_id": aid, "printer_id": "p1"})
            assert j.status_code == 200, j.text
            return uid, j.json()["job"]

        uid1, j1 = mk(u1)
        uid2, j2 = mk(u2)
        assert j1["mine"] is True
        # uploads: other owner -> 404 everywhere
        for path in (f"/api/uploads/{uid1}", f"/api/uploads/{uid1}/pdf", f"/api/uploads/{uid1}/pages/1.png"):
            assert u1.get(path).status_code == 200 and u2.get(path).status_code == 404, path
        assert u2.post("/api/jobs", json={"upload_id": uid1, "agent_id": aid, "printer_id": "p1"}).status_code == 404
        assert u2.delete(f"/api/uploads/{uid1}").status_code == 404
        # jobs: own only
        assert [j["id"] for j in u1.get("/api/jobs").json()] == [j1["id"]]
        assert [j["id"] for j in u2.get("/api/jobs").json()] == [j2["id"]]
        assert u2.delete(f"/api/jobs/{j1['id']}").status_code == 404
        # every share login rotates pfh_client: a shared browser never inherits the previous user's data
        cid = u1.cookies.get(auth.CLIENT_COOKIE)
        u1.cookies.delete(auth.USER_COOKIE)
        u1.post("/api/login", json={"password": SHARE_PW})
        assert u1.cookies.get(auth.CLIENT_COOKIE) not in (None, cid) and u1.get("/api/jobs").json() == []
        # logout also drops pfh_client
        assert u1.post("/api/logout").status_code == 200 and u1.cookies.get(auth.CLIENT_COOKIE) is None
        u1.post("/api/login", json={"password": SHARE_PW})
        assert u1.get(f"/api/uploads/{uid1}").status_code == 404
        # admin sees everything, "mine" only for own
        jobs = {j["id"]: j for j in a.get("/api/jobs").json()}
        assert {j1["id"], j2["id"]} <= set(jobs) and jobs[j1["id"]]["mine"] is False
        assert a.get(f"/api/uploads/{uid1}").status_code == 200
        assert a.delete(f"/api/jobs/{j2['id']}").status_code == 200
        assert u1.delete(f"/api/jobs/{j1['id']}").status_code == 404  # u1 rotated owner id
        assert a.delete(f"/api/jobs/{j1['id']}").status_code == 200


def test_secure_cookie_rule(monkeypatch):
    from app import auth, config
    _set_share_via_db()

    def set_cookie_hdrs(c):
        r = c.post("/api/login", json={"password": SHARE_PW})
        assert r.status_code == 200
        return [h for h in r.headers.get_list("set-cookie")]

    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    with lan() as c:
        assert not any("Secure" in h for h in set_cookie_hdrs(c))
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    with lan() as c:  # explicit COOKIE_SECURE applies on the print channel even over http
        hs = set_cookie_hdrs(c)
        assert len(hs) == 2 and all("Secure" in h for h in hs)
    with tail(app=admin_app) as a:  # admin channel over plain http: never Secure
        r = a.post("/api/login", json={"password": ADMIN_PW})
        assert "Secure" not in r.headers["set-cookie"] and auth.ADMIN_COOKIE in r.headers["set-cookie"]
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    with TestClient(admin_app, base_url="https://testserver") as a:  # https always Secure
        assert "Secure" in a.post("/api/login", json={"password": ADMIN_PW}).headers["set-cookie"]


def test_seed_share_password(monkeypatch):
    from app import auth, config
    monkeypatch.setattr(config, "SHARE_PASSWORD", "seeded-pass-1")
    auth.seed_share()
    assert auth.verify_share("seeded-pass-1") and not auth.verify_share("nope")
    monkeypatch.setattr(config, "SHARE_PASSWORD", "other-pass-22")
    auth.seed_share()  # DB already has one: untouched
    assert auth.verify_share("seeded-pass-1")


def test_purge_sessions_both_fingerprints():
    from app import auth, db
    _set_share_via_db()
    user = auth.make_token("user", "o1")
    adm = auth.make_token("admin")
    assert auth.principal(user, "print") == {"role": "user", "owner": "o1", "person": None}
    assert auth.principal(user, "admin") is None and auth.principal(adm, "print") is None
    db.set_setting(auth.SHARE_KEY, "scrypt$00$00")  # fingerprint changed behind our back
    auth.purge_sessions()
    assert auth.principal(user, "print") is None and auth.principal(adm, "admin") is not None
    db.del_setting(auth.SHARE_KEY)
    user2 = auth.make_token("user", "o2")
    auth.purge_sessions()
    assert db.q1("SELECT 1 FROM sessions WHERE role='user'") is None and user2


def test_db_migration_adds_columns(tmp_path, monkeypatch):
    import sqlite3
    from app import config, db
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "j")
    monkeypatch.setattr(config, "TMP_DIR", tmp_path / "t")
    monkeypatch.setattr(config, "UPLOADS_DIR", tmp_path / "u")
    c = sqlite3.connect(tmp_path / "pfh.db")
    c.executescript("CREATE TABLE sessions (token_sha256 TEXT PRIMARY KEY, pw_fp TEXT NOT NULL, expires REAL NOT NULL);"
                    "CREATE TABLE jobs (id TEXT PRIMARY KEY, kind TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER,"
                    "agent_id TEXT NOT NULL, agent_name TEXT, printer_id TEXT NOT NULL, options_json TEXT NOT NULL,"
                    "status TEXT NOT NULL, message TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL, file_path TEXT);"
                    "CREATE TABLE uploads (id TEXT PRIMARY KEY, filename TEXT NOT NULL, size INTEGER, source_type TEXT NOT NULL,"
                    "pages INTEGER NOT NULL, orientation TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL,"
                    "file_path TEXT NOT NULL);")
    c.close()
    try:
        db.init()
        cols = lambda t: {r["name"] for r in db.q(f"PRAGMA table_info({t})")}
        assert {"role", "owner"} <= cols("sessions") and "owner" in cols("jobs") and "owner" in cols("uploads")
        db.set_setting("k", "v")
        assert db.get_setting("k") == "v"
    finally:
        monkeypatch.undo()
        db.init()  # back to the shared test database


def test_hubcheck_admin_access(monkeypatch):
    from app import channel, config, hubchecks
    monkeypatch.setattr(channel, "tailscale_info", lambda refresh=False: {"ips": ["100.1.2.3"], "dns_name": "h.ts.net"})
    chk = hubchecks._admin_access()
    assert chk["status"] == "ok" and "http://100.1.2.3:8080" in chk["detail"] and "h.ts.net" in chk["detail"]
    monkeypatch.setattr(config, "ADMIN_NETWORKS", "none")
    monkeypatch.setattr(config, "ADMIN_PORT", 0)
    assert hubchecks._admin_access()["status"] == "warn"


def test_tailscale_detection(monkeypatch):
    from app import channel
    out = {("ip", "-4"): "100.1.2.3\n", ("ip", "-6"): "fd7a:115c:a1e0::1\n",
           ("status", "--json"): '{"Self": {"DNSName": "box.tail.ts.net."}}'}
    monkeypatch.setattr(channel, "tailscale_bin", lambda: "/x/tailscale")
    monkeypatch.setattr(channel, "_run", lambda b, *a: out.get(a, ""))
    info = channel.tailscale_info(refresh=True)
    assert info == {"ips": ["100.1.2.3", "fd7a:115c:a1e0::1"], "dns_name": "box.tail.ts.net"}
    monkeypatch.setattr(channel, "_run", lambda b, *a: "")
    assert channel.tailscale_info()["ips"] == ["100.1.2.3", "fd7a:115c:a1e0::1"]  # cached
    assert channel.tailscale_info(refresh=True) == {"ips": [], "dns_name": None}
    monkeypatch.setattr(channel, "tailscale_bin", lambda: None)
    assert channel.tailscale_info(refresh=True)["ips"] == []
    channel._cache = None


def test_install_targets_tailnet(monkeypatch):
    from app import channel, config
    monkeypatch.setattr(channel, "tailscale_ips", lambda refresh=False: ["100.101.1.1", "fd7a:115c:a1e0::1"])
    monkeypatch.setattr(config, "TAILNET_BIND", "auto")
    monkeypatch.setattr(config, "TAILNET_URL", "")
    with tail(app=admin_app) as a:
        assert a.post("/api/login", json={"password": ADMIN_PW}).status_code == 200
        t = a.get("/api/agents/install-targets").json()
        assert t["tailscale"] == {"available": True, "url": f"http://100.101.1.1:{config.PORT}", "reason": ""}
        assert t["public"]["available"] is True  # PUBLIC_URL is https in tests
        r = a.post("/api/agents", json={"name": "pc", "via": "tailscale"}).json()
        assert r["via"] == "tailscale" and r["server_url"] == f"http://100.101.1.1:{config.PORT}"
        assert f"| sudo PFH_SERVER=http://100.101.1.1:{config.PORT} " in r["install"]["linux"]
        assert "PFH_ALLOW_HTTP" not in r["install"]["linux"]
        r = a.post("/api/agents", json={"name": "pc2"}).json()  # auto prefers public https
        assert r["via"] == "public" and "PFH_ALLOW_HTTP" not in r["install"]["linux"]
        assert a.post("/api/agents", json={"name": "x", "via": "bogus"}).status_code == 400
        monkeypatch.setattr(config, "TAILNET_BIND", "off")
        t = a.get("/api/agents/install-targets").json()["tailscale"]
        assert t["available"] is False and "TAILNET_URL" in t["reason"]
        assert a.post("/api/agents", json={"name": "x", "via": "tailscale"}).status_code == 400
        monkeypatch.setattr(config, "TAILNET_URL", "http://100.101.1.1:8081")
        assert a.get("/api/agents/install-targets").json()["tailscale"]["url"] == "http://100.101.1.1:8081"
        monkeypatch.setattr(channel, "tailscale_ips", lambda refresh=False: [])
        monkeypatch.setattr(config, "TAILNET_URL", "")
        assert "Tailscale" in a.get("/api/agents/install-targets").json()["tailscale"]["reason"]
        for good in ("http://box.tail1234.ts.net:8080", "https://box.ts.net", "http://[fd7a:115c:a1e0::1]:8080",
                     "http://127.0.0.1:8000", "http://localhost:8000"):
            monkeypatch.setattr(config, "TAILNET_URL", good)
            assert a.get("/api/agents/install-targets").json()["tailscale"]["available"] is True, good
        for bad in ("http://evil.example.com", "http://192.168.1.5:8000", "http://8.8.8.8", "ftp://100.64.0.1",
                    "http://100.64.0.1;rm -rf /", "http://user:pw@100.64.0.1", "http://100.64.0.1:99999",
                    "http://box.ts.net.evil.com", "http://100.64.0.1/?x=1"):
            monkeypatch.setattr(config, "TAILNET_URL", bad)
            t = a.get("/api/agents/install-targets").json()["tailscale"]
            assert t["available"] is False and t["reason"], bad
            assert a.post("/api/agents", json={"name": "x", "via": "tailscale"}).status_code == 400
        # explicit LAN http on the public target is the only case that still gets PFH_ALLOW_HTTP
        monkeypatch.setattr(config, "PUBLIC_URL", "http://192.168.1.2:8080")
        monkeypatch.setattr(config, "ALLOW_HTTP_INSTALL", True)
        r = a.post("/api/agents", json={"name": "lan", "via": "public"}).json()
        assert "| sudo PFH_ALLOW_HTTP=1 PFH_SERVER=http://192.168.1.2:8080 " in r["install"]["linux"]


def test_printers_uri_hidden_from_users():
    from app import db, config
    db.upsert_agent("uri-ag", "A", "tok-uri")
    db.x("UPDATE agents SET printers_json=? WHERE id=?",
         ('[{"id":"p1","name":"P","uri":"ipp://10.0.0.5/secret"}]', "uri-ag"))
    from app import auth
    auth.set_share(SHARE_PW)
    try:
        with tail(app=admin_app) as a, lan() as u:
            a.post("/api/login", json={"password": ADMIN_PW})
            u.post("/api/login", json={"password": SHARE_PW})
            pa = [p for p in a.get("/api/printers").json() if p["agent_id"] == "uri-ag"]
            pu = [p for p in u.get("/api/printers").json() if p["agent_id"] == "uri-ag"]
            assert pa[0]["uri"] == "ipp://10.0.0.5/secret" and pu[0]["uri"] == ""
    finally:
        db.x("DELETE FROM agents WHERE id='uri-ag'")


def test_admin_route_parity():
    """Every route guarded by require_admin must match auth.ADMIN_ONLY (and vice versa for /api/ routes)."""
    from app import auth, routes

    def deps(dep):
        yield dep.call
        for d in dep.dependencies:
            yield from deps(d)

    seen = 0
    for router in (routes.router, routes.protected, routes.admin_only):
        for r in router.routes:
            path = getattr(r, "path", "")
            if not path.startswith("/api/"):
                continue
            guarded = router is routes.admin_only or any(c is auth.require_admin for c in deps(r.dependant))
            assert guarded == auth.is_admin_path(path.replace("{", "x").replace("}", "")), path
            seen += guarded
    assert seen >= 10


def test_login_limiter_separate_per_role():
    import asyncio
    import time
    import httpx
    from app import auth, config
    from app import db
    auth.set_share(SHARE_PW)
    auth.reset_limiter()

    async def go():
        async def post(app, peer, local, pw):
            t = httpx.ASGITransport(app=app, client=(peer, 1))
            async with httpx.AsyncClient(transport=t, base_url=f"http://{local}") as c:
                s = time.monotonic()
                r = await c.post("/api/login", json={"password": pw})
                return r.status_code, time.monotonic() - s
        bad = [asyncio.create_task(post(public_app, f"192.168.1.{i}", "192.168.1.2", "wrong-pw-1234")) for i in range(6)]
        await asyncio.sleep(0.1)
        code, took = await post(admin_app, "100.100.2.2", "100.100.1.1", ADMIN_PW)
        res = await asyncio.gather(*bad)
        return code, took, res
    code, took, res = asyncio.run(go())
    assert code == 200 and took < 1.0, (code, took)
    assert all(c in (401, 429) for c, _ in res)
    assert auth._uips and not auth._ips  # share failures are tracked apart from admin ones
    auth.reset_limiter()


def test_tailnet_watcher_backoff_and_no_server_leak(monkeypatch, caplog):
    import asyncio
    import time
    from types import SimpleNamespace as NS
    from app import __main__ as m, channel
    starts = []

    class FakeServer:
        def __init__(self, config):
            self.config, self.should_exit, self.force_exit, self.started = config, False, False, False

        async def serve(self):
            starts.append(self.config.host)
            if self.config.host == "100.1.1.1":
                raise SystemExit(1)  # bind failure
            self.started = True
            while not self.should_exit:
                await asyncio.sleep(0.01)

    fake = NS(Server=FakeServer, Config=lambda app, host, port, lifespan, proxy_headers: NS(host=host, port=port))
    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setattr(m, "TAILNET_INTERVAL", 0.05)
    monkeypatch.setattr(m, "BACKOFF_MIN", 0.3)
    monkeypatch.setattr(m, "BACKOFF_MAX", 0.6)
    monkeypatch.setattr(channel, "refresh_known_tailnet", lambda: ["100.1.1.1", "100.1.1.2"])
    cfg = NS(ADMIN_PORT=0, ADMIN_HOST="127.0.0.1", TAILNET_BIND="auto")
    monkeypatch.setattr(channel, "includes_tailscale", lambda: True)

    async def go():
        t = asyncio.create_task(m._run(fake, None, None, cfg))
        await asyncio.sleep(1.0)
        import signal
        import os
        os.kill(os.getpid(), signal.SIGINT)
        return await asyncio.wait_for(t, 5)
    with caplog.at_level("INFO", logger="pfh"):
        asyncio.run(go())
    assert starts.count("100.1.1.2") == 1  # healthy listener never restarted
    assert 2 <= starts.count("100.1.1.1") <= 4  # retried only after backoff, not on every 0.05 s tick
    errs = [r for r in caplog.records if "listener tailnet 100.1.1.1" in r.getMessage() and r.levelname == "ERROR"]
    assert len(errs) == 1  # logged once
