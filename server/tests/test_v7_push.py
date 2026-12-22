"""CONTRACT-v7 Web Push. The push service is always mocked (webpush._post)."""
import json
import stat

import pytest

from .test_flow import make_pdf  # noqa: F401  (sets env first)
from .test_v3 import ADMIN_PW, SHARE_PW, lan, tail  # noqa: F401
from .test_v5 import AG, admin, clean, job, person_client, put_policy, pdf_n  # noqa: F401

APPLE = "https://web.push.apple.com/QAbc123"
FCM = "https://fcm.googleapis.com/fcm/send/abc:def"


def ua_keys():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from app import webpush
    k = ec.generate_private_key(ec.SECP256R1())
    pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return k, webpush.b64u(pub), webpush.b64u(b"A" * 16)


def sub(endpoint=APPLE):
    _, p, a = ua_keys()
    return {"subscription": {"endpoint": endpoint, "keys": {"p256dh": p, "auth": a}}}


@pytest.fixture
def pushes(monkeypatch):
    from app import webpush
    class L(list):
        pass
    log = L()
    status = {"code": 201}
    monkeypatch.setattr(webpush, "_post", lambda ep, h, b: (log.append((ep, h, b)), status["code"])[1])
    log.status = status
    return log


def test_key_persisted_0600_and_vapid_subject_has_no_email(tmp_path, monkeypatch):
    from app import config, webpush
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    webpush.reset_key()
    k1 = webpush.public_key()
    f = tmp_path / "vapid_private.pem"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    webpush.reset_key()
    assert webpush.public_key() == k1  # reloaded, not regenerated
    monkeypatch.setattr(config, "PUBLIC_URL", "")
    assert webpush.subject() == "mailto:admin@localhost"
    monkeypatch.setattr(config, "PUBLIC_URL", "https://print.example.com")
    assert webpush.subject() == "https://print.example.com"
    # env key wins and is not written to disk
    monkeypatch.setenv("VAPID_PRIVATE_KEY", webpush.b64u((12345).to_bytes(32, "big")))
    webpush.reset_key()
    assert webpush.public_key() != k1


def test_payload_decrypts_and_vapid_header(monkeypatch):
    """Round trip through our own RFC 8291 encryption with a fake browser key; JWT verifies against the public key."""
    import base64, struct
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from app import db, webpush
    k, p, a = ua_keys()
    got = []
    monkeypatch.setattr(webpush, "_post", lambda ep, h, b: (got.append((ep, h, b)), 201)[1])
    if db._conn is None:
        db.init()
    webpush.send_one({"endpoint": APPLE, "p256dh": p, "auth": a}, {"title": "T", "body": "Xin chào"})
    ep, h, body = got[0]
    salt, rs, idlen = body[:16], struct.unpack(">I", body[16:20])[0], body[20]
    as_pub, ct = body[21:21 + idlen], body[21 + idlen:]
    ua_pub = webpush.unb64u(p)
    secret = k.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = HKDF(hashes.SHA256(), 32, webpush.unb64u(a), b"WebPush: info\0" + ua_pub + as_pub).derive(secret)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\0").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\0").derive(ikm)
    plain = AESGCM(cek).decrypt(nonce, ct, None)
    assert plain.endswith(b"\x02") and json.loads(plain[:-1]) == {"title": "T", "body": "Xin chào"}
    assert h["Content-Encoding"] == "aes128gcm"
    t, kk = h["Authorization"].removeprefix("vapid ").split(",")
    assert kk == "k=" + webpush.public_key()
    head, claims, sig = t[2:].split(".")
    assert json.loads(webpush.unb64u(claims))["aud"] == "https://web.push.apple.com"

    raw = webpush.unb64u(sig)
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.unb64u(webpush.public_key()))
    pub.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
               f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


def test_endpoint_normalizes_host_and_port():
    from app import webpush
    parsed = webpush.parse_subscription(sub("https://WEB.PUSH.APPLE.COM:443/x")["subscription"])
    assert parsed[0] == "https://web.push.apple.com/x"


def test_push_non_success_403_is_kept(pushes):
    from app import webpush
    pushes.status["code"] = 403
    webpush.send_one({"endpoint": APPLE, "p256dh": ua_keys()[1], "auth": ua_keys()[2]}, {"title":"T"})
    assert pushes.status["code"] == 403


def test_subscribe_caps_rebinding_and_guest_purge(clean):
    from app import auth, db, webpush
    db.x("DELETE FROM push_subs")
    k1, p1, a1 = ua_keys(); k2, p2, a2 = ua_keys()
    ep = "https://fcm.googleapis.com/fcm/send/rebind"
    assert webpush.subscribe("guest:1", "user", ep, p1, a1)
    assert not webpush.subscribe("guest:2", "user", ep, p2, a2)
    assert webpush.subscribe("guest:2", "user", ep, p1, a1)
    db.x("DELETE FROM push_subs")
    for i in range(500):
        db.x("INSERT INTO push_subs(endpoint,p256dh,auth,owner,role,pw_fp,created_at) VALUES(?,?,?,?,?,?,0)",
             (f"https://fcm.googleapis.com/fcm/send/{i}", p1, a1, f"guest:{i}", "user", ""))
    assert not webpush.subscribe("guest:new", "user", "https://fcm.googleapis.com/fcm/send/new", p1, a1)
    db.x("DELETE FROM push_subs")
    db.x("INSERT INTO push_subs(endpoint,p256dh,auth,owner,role,pw_fp,created_at) VALUES(?,?,?,?,?,?,0)",
         (ep, p1, a1, "guest:orphan", "user", ""))
    auth.purge_sessions()
    assert db.q1("SELECT 1 FROM push_subs WHERE endpoint=?", (ep,)) is None


@pytest.mark.parametrize("ep", [
    "http://web.push.apple.com/x", "https://evil.example.com/x", "https://169.254.169.254/x", "https://localhost/x",
    "https://web.push.apple.com.evil.com/x", "https://evil.com/web.push.apple.com", "https://user@web.push.apple.com/x",
    "https://web.push.apple.com:8443/x", "https://push.apple.com/x", "ftp://fcm.googleapis.com/x", "", "https://x.notify.windows.com.evil.io/"])
def test_subscribe_rejects_bad_endpoints(ep, tmp_path):
    with admin() as a:
        assert a.post("/api/push/subscribe", json=sub(ep)).status_code == 400


def test_subscribe_accepts_known_services_and_validates_keys():
    from app import db
    with admin() as a:
        for ep in (APPLE, FCM, "https://wns2-par02p.notify.windows.com/w/?token=x",
                   "https://updates.push.services.mozilla.com/wpush/v2/abc"):
            assert a.post("/api/push/subscribe", json=sub(ep)).status_code == 200, ep
        assert a.get("/api/push/key").json()["public_key"]
        bad = sub(FCM)
        bad["subscription"]["keys"]["p256dh"] = "AAAA"
        assert a.post("/api/push/subscribe", json=bad).status_code == 400
        bad = sub(FCM)
        del bad["subscription"]["keys"]
        assert a.post("/api/push/subscribe", json=bad).status_code == 400
        assert a.post("/api/push/subscribe", json={"subscription": "x"}).status_code == 422
    db.x("DELETE FROM push_subs")


def test_limit_five_per_owner_resubscribe_ok():
    from app import db
    db.x("DELETE FROM push_subs")
    with admin() as a:
        for i in range(5):
            assert a.post("/api/push/subscribe", json=sub(f"https://fcm.googleapis.com/fcm/send/{i}")).status_code == 200
        assert a.post("/api/push/subscribe", json=sub("https://fcm.googleapis.com/fcm/send/6")).status_code == 409
        assert a.post("/api/push/subscribe", json=sub("https://fcm.googleapis.com/fcm/send/0")).status_code == 200
        assert db.q1("SELECT COUNT(*) AS n FROM push_subs")["n"] == 5
    db.x("DELETE FROM push_subs")


def test_owner_scoping_and_print_channel_subscribe():
    from app import db
    db.x("DELETE FROM push_subs")
    with admin() as a:
        c1, _ = person_client(a, "An")
        c2, _ = person_client(a, "Binh")
        assert c1.post("/api/push/subscribe", json=sub(APPLE)).status_code == 200  # works on the print channel
        assert db.q1("SELECT owner, role FROM push_subs")["role"] == "user"
        assert c2.request("DELETE", "/api/push/subscribe", json={"endpoint": APPLE}).status_code == 404
        assert a.request("DELETE", "/api/push/subscribe", json={"endpoint": APPLE}).status_code == 404
        assert db.q1("SELECT 1 FROM push_subs") is not None
        assert c1.request("DELETE", "/api/push/subscribe", json={"endpoint": APPLE}).status_code == 200
        assert db.q1("SELECT 1 FROM push_subs") is None
        anon = lan()
        assert anon.post("/api/push/subscribe", json=sub(APPLE)).status_code == 401
        assert anon.get("/api/push/key").status_code == 401


def test_logout_unsubscribes_only_callers_endpoint():
    from app import db
    db.x("DELETE FROM push_subs")
    with admin() as a:
        c1, _ = person_client(a, "Logout A")
        c2, _ = person_client(a, "Logout B")
        assert c1.post("/api/push/subscribe", json=sub(APPLE)).status_code == 200
        assert c2.post("/api/push/subscribe", json=sub(FCM)).status_code == 200
        assert c1.post("/api/logout", json={"endpoint": APPLE}).status_code == 200
        assert db.q1("SELECT 1 FROM push_subs WHERE endpoint=?", (APPLE,)) is None
        assert db.q1("SELECT 1 FROM push_subs WHERE endpoint=?", (FCM,)) is not None
        assert c2.post("/api/logout", json={"endpoint": APPLE}).status_code == 200
        assert db.q1("SELECT 1 FROM push_subs WHERE endpoint=?", (FCM,)) is not None


def test_csrf_guard_applies():
    with admin() as a:
        r = a.post("/api/push/subscribe", json=sub(APPLE), headers={"Origin": "https://evil.example.com"})
        assert r.status_code == 403
        r = a.post("/api/push/subscribe", json=sub(APPLE), headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403


def test_job_completion_failure_and_approval_push(pushes):
    from app import db, hub
    db.x("DELETE FROM push_subs")
    with admin() as a:
        c, _ = person_client(a, "An")
        put_policy(a, approval_over_pages=2)
        assert c.post("/api/push/subscribe", json=sub(APPLE)).status_code == 200
        assert a.post("/api/push/subscribe", json=sub(FCM)).status_code == 200
        j = job(c).json()["job"]
        assert j["status"] == "queued" and pushes == []
        hub.set_status(j["id"], "completed", "")
        assert len(pushes) == 1 and pushes[0][0] == APPLE  # owner only, admin not told about someone else's success
        big = job(c, pdf=pdf_n(3)).json()["job"]
        assert big["status"] == "pending_approval"
        assert any(ep == FCM for ep, _, _ in pushes)  # admin: pending approval
        pushes.clear()
        assert a.post(f"/api/jobs/{big['id']}/approve").status_code == 200
        assert [ep for ep, _, _ in pushes] == [APPLE]
        pushes.clear()
        hub.set_status(big["id"], "failed", "hết giấy")
        eps = sorted(ep for ep, _, _ in pushes)
        assert eps == sorted([APPLE, FCM])  # owner + admin failure alert
        pushes.clear()
        r = job(c, pdf=pdf_n(3)).json()["job"]
        pushes.clear()
        assert a.post(f"/api/jobs/{r['id']}/reject", json={"reason": "quá nhiều"}).status_code == 200
        assert [ep for ep, _, _ in pushes] == [APPLE]
    db.x("DELETE FROM push_subs")


def test_410_and_404_drop_subscription(pushes):
    from app import db, webpush
    db.x("DELETE FROM push_subs")
    with admin() as a:
        a.post("/api/push/subscribe", json=sub(APPLE))
        a.post("/api/push/subscribe", json=sub(FCM))
        pushes.status["code"] = 410
        assert webpush.to_admins("t", "b") == 2
        assert db.q1("SELECT COUNT(*) AS n FROM push_subs")["n"] == 0
        a.post("/api/push/subscribe", json=sub(APPLE))
        pushes.status["code"] = 404
        webpush.to_admins("t", "b")
        assert db.q1("SELECT COUNT(*) AS n FROM push_subs")["n"] == 0
        a.post("/api/push/subscribe", json=sub(APPLE))
        pushes.status["code"] = 500  # transient errors keep the subscription
        webpush.to_admins("t", "b")
        assert db.q1("SELECT COUNT(*) AS n FROM push_subs")["n"] == 1
    db.x("DELETE FROM push_subs")


def test_revoked_when_person_disabled_deleted_or_share_changes(pushes):
    from app import db
    db.x("DELETE FROM push_subs")
    with admin() as a:
        c1, i1 = person_client(a, "An")
        c2, i2 = person_client(a, "Binh")
        c1.post("/api/push/subscribe", json=sub(APPLE))
        c2.post("/api/push/subscribe", json=sub(FCM))
        pid = a.get("/api/people").json()[0]["id"]
        assert a.patch(f"/api/people/{pid}", json={"disabled": True}).status_code == 200
        assert db.q1("SELECT COUNT(*) AS n FROM push_subs WHERE owner=?", (f"p:{pid}",))["n"] == 0
        pid2 = a.get("/api/people").json()[1]["id"]
        assert a.delete(f"/api/people/{pid2}").status_code == 200
        assert db.q1("SELECT COUNT(*) AS n FROM push_subs")["n"] == 0
        # guest: share password change drops guest subs, named people's survive
        c3, _ = person_client(a, "Chi")
        c3.post("/api/push/subscribe", json=sub(APPLE))
        assert a.put("/api/settings/share-password", json={"password": SHARE_PW}).status_code == 200
        g = lan()
        assert g.post("/api/login", json={"password": SHARE_PW}).status_code == 200
        assert g.post("/api/push/subscribe", json=sub(FCM)).status_code == 200
        assert db.q1("SELECT COUNT(*) AS n FROM push_subs")["n"] == 2
        assert a.put("/api/settings/share-password", json={"password": "another-pass-1"}).status_code == 200
        rows = db.q("SELECT owner FROM push_subs")
        assert len(rows) == 1 and rows[0]["owner"].startswith("p:")
        db.del_setting("share_password")
    db.x("DELETE FROM push_subs")


def test_disabled_person_never_pushed(pushes):
    """Belt and braces: a sub that survived (e.g. disabled directly in the DB) is dropped at send time."""
    from app import db, webpush
    db.x("DELETE FROM push_subs")
    with admin() as a:
        c, _ = person_client(a, "An")
        c.post("/api/push/subscribe", json=sub(APPLE))
        pid = a.get("/api/people").json()[0]["id"]
        db.x("UPDATE people SET disabled=1 WHERE id=?", (pid,))
        assert webpush.to_owner(f"p:{pid}", "t", "b") == 1
        assert pushes == [] and db.q1("SELECT 1 FROM push_subs") is None


def test_admin_printer_alert_pushes_without_telegram(pushes):
    from app import db, notify
    db.x("DELETE FROM push_subs")
    with admin() as a:
        a.post("/api/push/subscribe", json=sub(APPLE))
        assert notify.emit("printer", "x:y:z", "Print Far Home: máy in HL hết giấy.") is True
        assert len(pushes) == 1
        assert notify.emit("printer", "x:y:z", "again") is False  # deduped
    db.x("DELETE FROM push_subs")


def test_payload_has_sanitized_filename(pushes):
    from app import db, webpush
    db.x("DELETE FROM push_subs")
    with admin() as a:
        c, _ = person_client(a, "An")
        c.post("/api/push/subscribe", json=sub(APPLE))
        j = job(c).json()["job"]
        db.x("UPDATE jobs SET filename=? WHERE id=?", ("a\nb\u202e" + "x" * 200 + ".pdf", j["id"]))
        captured = []
        orig = webpush.encrypt
        webpush.encrypt = lambda payload, p, au: (captured.append(json.loads(payload)), orig(payload, p, au))[1]
        try:
            from app import hub
            hub.set_status(j["id"], "completed", "")
        finally:
            webpush.encrypt = orig
        body = captured[0]["body"]
        assert "\n" not in body and "\u202e" not in body and len(body) < 100
        assert captured[0]["url"] == "/#/print"
    db.x("DELETE FROM push_subs")
