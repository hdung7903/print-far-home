"""CONTRACT-v6 part C: agent auto-update (hub side)."""
import io
import tarfile
import time

import pytest

from .test_flow import TestClient, admin_app  # noqa: F401  (sets env first)
from .test_v3 import ADMIN_PW, lan, tail

AG, TOK = "updag", "upd-token-123"


def make_tar(version: str, layout="pyproject"):
    from app import config
    config.AGENT_DIST.mkdir(parents=True, exist_ok=True)
    for f in ("VERSION",):
        (config.AGENT_DIST / f).unlink(missing_ok=True)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        body = f'[project]\nname = "pfh-agent"\nversion = "{version}"\n'.encode()
        ti = tarfile.TarInfo("pfh-agent/pyproject.toml")
        ti.size = len(body)
        t.addfile(ti, io.BytesIO(body))
    (config.AGENT_DIST / "pfh_agent.tar.gz").write_bytes(buf.getvalue())
    for f in config.AGENT_DIST.glob("pfh_agent-*.whl*"):
        f.unlink()
    (config.AGENT_DIST / f"pfh_agent-{version}-py3-none-any.whl").write_bytes(b"wheel " + version.encode())


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    from app import agentupdate, auth, config, db, hub
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "ADMIN_NETWORKS", "tailscale")
    auth.reset_limiter()
    if db._conn is None:
        db.init()
    db.x("DELETE FROM agents WHERE id=?", (AG,))
    db.x("INSERT INTO agents(id,name,token_sha256,created_at,version) VALUES(?,?,?,?,?)",
         (AG, "Máy cũ", db.sha(TOK), time.time(), "1.0.0"))
    db.del_setting(agentupdate.SETTING)
    agentupdate._cache["key"] = None
    agentupdate._base.clear()
    agentupdate._ok_from.clear()
    make_tar("2.0.0")
    yield
    for f in ("pfh_agent.tar.gz", "VERSION"):  # other test modules expect no bundle
        (config.AGENT_DIST / f).unlink(missing_ok=True)
    for f in config.AGENT_DIST.glob("pfh_agent-*.whl*"):
        f.unlink()
    agentupdate._cache["key"] = None
    db.x("DELETE FROM agents WHERE id=?", (AG,))
    db.del_setting(agentupdate.SETTING)
    hub.conns.pop(AG, None)
    auth.reset_limiter()


def admin():
    c = tail(app=admin_app)
    assert c.post("/api/login", json={"password": ADMIN_PW}).status_code == 200
    return c


def ws_hello(c, version="1.0.0"):
    return c.websocket_connect("/api/agent/ws", headers={"Authorization": f"Bearer {TOK}"})


def hello(ws, version="1.0.0"):
    ws.send_json({"type": "hello", "hostname": "h", "os": "linux", "version": version})


def test_version_detection_and_compare():
    from app import agentupdate as au
    ver, sha = au.bundled()
    assert ver == "2.0.0" and len(sha) == 64
    from app import config
    (config.AGENT_DIST / "VERSION").write_text("2.5.1\n")
    au._cache["key"] = None
    assert au.bundled()[0] == ""  # VERSION disagrees with the package metadata: refuse to push anything
    assert au.update_message(AG) is None
    (config.AGENT_DIST / "VERSION").write_text("2.0.0\n")
    au._cache["key"] = None
    assert au.bundled()[0] == "2.0.0"
    assert au.is_newer("1.10.0", "1.9.9") and not au.is_newer("1.1.0", "1.1.0") and not au.is_newer("1.0.0", "1.1.0")
    assert not au.is_newer("2.0.0", "")  # unknown agent version: never push


def test_update_sent_on_hello_when_outdated():
    from app import agentupdate as au
    with tail(app=admin_app) as c, ws_hello(c) as ws:
        hello(ws)
        m = ws.receive_json()
        ver, sha = au.bundled()
        import hashlib
        assert m == {"type": "update", "version": "2.0.0", "url": "https://print.example.com/agent/pfh_agent.tar.gz",
                     "sha256": sha, "wheel": "pfh_agent-2.0.0-py3-none-any.whl",
                     "wheel_sha256": hashlib.sha256(b"wheel 2.0.0").hexdigest(), "signed": False}
        assert c.get("/agent/pfh_agent-2.0.0-py3-none-any.whl.sig").status_code == 404
        r = c.get("/agent/pfh_agent-2.0.0-py3-none-any.whl")
        assert r.status_code == 200 and r.content == b"wheel 2.0.0"
        assert c.get("/agent/pfh_agent-evil.whl").status_code == 404


def test_no_update_when_current_or_auto_off_or_backoff():
    from app import agentupdate as au, db
    # up to date: nothing sent, next message is the normal flow (we get nothing; probe with printers)
    with tail(app=admin_app) as c, ws_hello(c) as ws:
        hello(ws, "2.0.0")
        ws.send_json({"type": "diagnostics", "request_id": "x", "report": {}})
    # toggle off
    with admin() as a:
        assert a.get("/api/settings/agent-update").json() == {"auto_update": True, "bundled_version": "2.0.0"}
        assert a.put("/api/settings/agent-auto-update", json={"enabled": False}).json() == {"auto_update": False}
        assert a.get("/api/settings/agent-update").json()["auto_update"] is False
    sent = []

    class W:
        headers, url = {"host": "h"}, type("U", (), {"scheme": "ws"})()

        async def send_json(self, m): sent.append(m)
    import asyncio
    asyncio.run(au.on_hello(AG, W(), "1.0.0"))
    assert sent == []
    db.set_setting(au.SETTING, "true")
    # recent failure -> no auto push; old failure -> push
    db.x("UPDATE agents SET last_update_at=?, last_update_error='x' WHERE id=?", (time.time(), AG))
    asyncio.run(au.on_hello(AG, W(), "1.0.0"))
    assert sent == []
    db.x("UPDATE agents SET last_update_at=? WHERE id=?", (time.time() - au.BACKOFF - 10, AG))
    asyncio.run(au.on_hello(AG, W(), "1.0.0"))
    assert len(sent) == 1


def test_manual_update_and_listing():
    with admin() as a:
        row = [x for x in a.get("/api/agents").json() if x["id"] == AG][0]
        assert row["bundled_version"] == "2.0.0" and row["update_available"] is True
        assert row["last_update_at"] is None and row["last_update_error"] == ""
        assert a.post(f"/api/agents/{AG}/update").status_code == 409  # offline
        assert a.post("/api/agents/nope/update").status_code == 404
        assert a.post("/api/agents/local/update").status_code == 400
        with ws_hello(a) as ws:
            hello(ws)
            assert ws.receive_json()["type"] == "update"  # auto push (auto-update default on)
            r = a.post(f"/api/agents/{AG}/update")
            assert r.status_code == 200 and r.json() == {"ok": True, "version": "2.0.0"}
            m = ws.receive_json()
            assert m["type"] == "update" and m["force"] is True and m["version"] == "2.0.0"
            ws.send_json({"type": "update_result", "ok": False, "version": "1.0.0", "error": "pip lỗi"})
            ws.send_json({"type": "diagnostics", "request_id": "x", "report": {}})  # barrier
            row = [x for x in a.get("/api/agents").json() if x["id"] == AG][0]
            assert row["last_update_error"] == "pip lỗi" and row["last_update_at"]
            ws.send_json({"type": "update_result", "ok": True, "version": "2.0.0", "error": ""})
            ws.send_json({"type": "diagnostics", "request_id": "y", "report": {}})
            row = [x for x in a.get("/api/agents").json() if x["id"] == AG][0]
            assert row["last_update_error"] == ""
        from app import db
        db.x("UPDATE agents SET version='2.0.0' WHERE id=?", (AG,))
        with ws_hello(a) as ws:
            hello(ws, "2.0.0")
            assert a.post(f"/api/agents/{AG}/update").status_code == 409  # already latest


def test_admin_only_on_print_channel():
    c = lan()
    assert c.post(f"/api/agents/{AG}/update").status_code == 404
    assert c.put("/api/settings/agent-auto-update", json={"enabled": False}).status_code == 404
    assert c.get("/api/settings/agent-update").status_code == 404


def test_same_version_after_ok_update_backs_off_and_pushes_are_audited():
    import asyncio
    from app import agentupdate as au, audit, db
    db.x("DELETE FROM audit")
    sent = []

    class W:
        headers, url = {"host": "h"}, type("U", (), {"scheme": "ws"})()

        async def send_json(self, m): sent.append(m)
    asyncio.run(au.on_hello(AG, W(), "1.0.0"))
    assert len(sent) == 1 and [r["action"] for r in audit.listing(10)] == ["agent_update_push"]
    au.on_result(AG, {"ok": True, "version": "2.0.0"})  # claims success...
    asyncio.run(au.on_hello(AG, W(), "1.0.0"))          # ...but is back on the old version
    assert len(sent) == 1  # no push loop
    row = db.agent_by_id(AG)
    assert "vẫn chạy bản 1.0.0" in row["last_update_error"]
    asyncio.run(au.on_hello(AG, W(), "1.0.0"))
    assert len(sent) == 1  # still backed off (BACKOFF window)


def test_agent_dist_cache_headers():
    # mutable install files must never be served stale by a CDN; versioned wheels are immutable
    from .test_flow import public_app
    c = TestClient(public_app)
    r = c.get("/agent/pfh_agent.tar.gz")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    r = c.get("/agent/pfh_agent-2.0.0-py3-none-any.whl")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    assert c.get("/agent/pfh_agent-9.9.9-py3-none-any.whl").headers["cache-control"] == "no-store"  # 404


def _sign_wheel(version="2.0.0"):
    import base64
    import hashlib
    import json
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app import config
    name = f"pfh_agent-{version}-py3-none-any.whl"
    sha = hashlib.sha256((config.AGENT_DIST / name).read_bytes()).hexdigest()
    man = json.dumps({"name": name, "sha256": sha, "version": version}, sort_keys=True, separators=(",", ":"))
    sig = base64.b64encode(Ed25519PrivateKey.generate().sign(man.encode())).decode()
    (config.AGENT_DIST / (name + ".manifest.json")).write_text(man)
    (config.AGENT_DIST / (name + ".sig")).write_text(sig + "\n")
    return name, man, sig


def test_signed_update_advertised_and_served():
    name, man, sig = _sign_wheel()
    with tail(app=admin_app) as c, ws_hello(c) as ws:
        hello(ws)
        m = ws.receive_json()
        assert m["signed"] is True and m["manifest"] == man and m["signature"] == sig
        assert m["wheel"] == name
        r = c.get("/agent/" + name + ".sig")
        assert r.status_code == 200 and r.text.strip() == sig and r.headers["cache-control"] == "no-store"
        r = c.get("/agent/" + name + ".manifest.json")
        assert r.status_code == 200 and r.text == man
        assert c.get("/agent/pfh_agent-evil.whl.sig").status_code == 404
        assert c.get("/agent/pfh_agent.tar.gz.sig").status_code == 404


def test_half_signed_is_unsigned():
    from app import config
    name, _, _ = _sign_wheel()
    (config.AGENT_DIST / (name + ".sig")).unlink()
    from app import agentupdate as au
    au._base[AG] = "https://x"
    m = au.update_message(AG)
    assert m["signed"] is False and "signature" not in m and "manifest" not in m


def test_signature_files_no_store_and_missing_files():
    from app import agentupdate as au, config
    name, man, sig = _sign_wheel()
    with tail(app=admin_app) as c:
        for suffix in (".sig", ".manifest.json"):
            r = c.get("/agent/" + name + suffix)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
        # a miss is no-store too (a CDN must not cache a 404 from before the upload)
        (config.AGENT_DIST / (name + ".sig")).unlink()
        r = c.get("/agent/" + name + ".sig")
        assert r.status_code == 404 and r.headers["cache-control"] == "no-store"
    au._base[AG] = "https://x"
    assert au.signature(name) == ("", "")
    m = au.update_message(AG)
    assert m["signed"] is False and "manifest" not in m
    (config.AGENT_DIST / (name + ".manifest.json")).unlink()
    assert au.signature(name) == ("", "")


def test_oversized_signature_files_not_advertised():
    from app import agentupdate as au, config
    name, man, sig = _sign_wheel()
    au._base[AG] = "https://x"
    (config.AGENT_DIST / (name + ".sig")).write_text("A" * (au.MAX_SIG_BYTES + 1))
    assert au.signature(name) == ("", "")
    assert au.update_message(AG)["signed"] is False
    (config.AGENT_DIST / (name + ".sig")).write_text(sig)
    (config.AGENT_DIST / (name + ".manifest.json")).write_text("{" + " " * au.MAX_SIG_BYTES + "}")
    assert au.signature(name) == ("", "")
    (config.AGENT_DIST / (name + ".manifest.json")).write_bytes(b"\xff\xfe not utf8")
    assert au.signature(name) == ("", "")
