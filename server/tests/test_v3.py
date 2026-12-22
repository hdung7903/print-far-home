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
    assert c(scope("fd7a:115c:a1e0::5", "fd7a:115c:a1e0::1")) == "admin"
    assert c(scope("100.100.2.2", "fd7a:115c:a1e0::1")) == "admin"
    assert c(scope("127.0.0.1", "127.0.0.1")) == "print"
    assert c(scope("garbage", "100.100.1.1")) == "print"
    assert c({"type": "http", "client": None, "server": None}) == "print"
    # XFF / Forwarded / Host never matter
    assert c(scope("8.8.8.8", "10.0.0.2", [(b"x-forwarded-for", b"100.100.2.2"), (b"host", b"100.100.1.1")])) == "print"
    config.ADMIN_NETWORKS = "none"
    assert c(scope("100.100.2.2", "100.100.1.1")) == "print"
    config.ADMIN_NETWORKS = "10.0.0.0/8, tailscale"
    assert c(scope("10.1.1.1", "10.2.2.2")) == "admin" and c(scope("100.64.0.1", "100.64.0.2")) == "admin"
    config.ADMIN_NETWORKS = "bogus,192.168.1.0/24"
    assert c(scope("192.168.1.5", "192.168.1.2")) == "admin"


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
                                               "share_enabled": False}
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
                                               "share_enabled": True}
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
        # same browser logging in again keeps the owner (pfh_client persists)
        cid = u1.cookies.get(auth.CLIENT_COOKIE)
        u1.cookies.delete(auth.USER_COOKIE)
        u1.post("/api/login", json={"password": SHARE_PW})
        assert u1.cookies.get(auth.CLIENT_COOKIE) == cid and len(u1.get("/api/jobs").json()) == 1
        # admin sees everything, "mine" only for own
        jobs = {j["id"]: j for j in a.get("/api/jobs").json()}
        assert {j1["id"], j2["id"]} <= set(jobs) and jobs[j1["id"]]["mine"] is False
        assert a.get(f"/api/uploads/{uid1}").status_code == 200
        assert a.delete(f"/api/jobs/{j2['id']}").status_code == 200
        assert u1.delete(f"/api/jobs/{j1['id']}").status_code == 200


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
    assert auth.principal(user, "print") == {"role": "user", "owner": "o1"}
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
        assert f"sudo PFH_ALLOW_HTTP=1 PFH_SERVER=http://100.101.1.1:{config.PORT} " in r["install"]["linux"]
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
