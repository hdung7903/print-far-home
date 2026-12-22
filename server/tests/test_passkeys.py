"""Passkeys: real WebAuthn registration/assertion built with a software ES256 authenticator ("none" attestation)."""
import base64
import hashlib
import json
import os
import struct
import time

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from .test_flow import TestClient, admin_app  # noqa: F401  (sets env first)
from .test_v3 import ADMIN_PW, SHARE_PW

ORIGIN = "https://print.example.com"
RP = "print.example.com"


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Authenticator:
    def __init__(self, uv=True):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cid = os.urandom(32)
        self.count = 0
        self.handle = b64(b"x")
        self.flags = 0x01 | (0x04 if uv else 0)  # UP | UV

    def _client(self, typ, challenge, origin=ORIGIN):
        return json.dumps({"type": typ, "challenge": challenge, "origin": origin, "crossOrigin": False}).encode()

    def create(self, options, origin=ORIGIN):
        self.handle = options["user"]["id"]
        nums = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
        auth = (hashlib.sha256(RP.encode()).digest() + bytes([self.flags | 0x40]) + struct.pack(">I", self.count)
                + b"\0" * 16 + struct.pack(">H", len(self.cid)) + self.cid + cose)
        cd = self._client("webauthn.create", options["challenge"], origin)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return {"id": b64(self.cid), "rawId": b64(self.cid), "type": "public-key",
                "response": {"clientDataJSON": b64(cd), "attestationObject": b64(att)}, "clientExtensionResults": {}}

    def get(self, options, count=None, origin=ORIGIN):
        self.count = self.count + 1 if count is None else count
        auth = hashlib.sha256(RP.encode()).digest() + bytes([self.flags]) + struct.pack(">I", self.count)
        cd = self._client("webauthn.get", options["challenge"], origin)
        sig = self.key.sign(auth + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64(self.cid), "rawId": b64(self.cid), "type": "public-key",
                "response": {"clientDataJSON": b64(cd), "authenticatorData": b64(auth), "signature": b64(sig),
                             "userHandle": self.handle}, "clientExtensionResults": {}}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    from app import auth, config, db
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "ADMIN_NETWORKS", "tailscale")
    auth.reset_limiter()
    from app import passkeys
    passkeys._opts_hits.clear()
    monkeypatch.setattr(auth, "MAX_HOLD", 0.0)
    if db._conn is None:
        db.init()
    db.x("DELETE FROM passkeys")
    db.x("DELETE FROM passkey_challenges")
    db.x("DELETE FROM people")
    auth.set_share(SHARE_PW)
    yield
    db.del_setting(auth.SHARE_KEY)
    db.x("DELETE FROM sessions")
    db.x("DELETE FROM passkeys")
    auth.reset_limiter()


def pub(ip="8.8.4.4"):
    from app.main import public_app
    return TestClient(public_app, base_url="http://192.168.1.2", client=(ip, 5), headers={"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Version/18 Safari/605.1"})


def guest():
    c = pub()
    assert c.post("/api/login", json={"password": SHARE_PW}).status_code == 200
    return c


def person_client():
    from app import people
    pid = people.create("Lan")["id"]
    _inv, tok = people.create_invite("Lan", pid, 5, 24)
    c = pub()
    assert c.post("/api/invites/redeem", json={"token": tok}).status_code == 200
    return c, pid


def register(c, a=None):
    a = a or Authenticator()
    o = c.post("/api/passkeys/register/options").json()
    r = c.post("/api/passkeys/register/verify", json={"credential": a.create(o)})
    return a, r


def passkey_login(a, ip="8.8.4.4", **kw):
    c = pub(ip)
    o = c.post("/api/passkeys/login/options").json()
    return c, c.post("/api/passkeys/login/verify", json={"credential": a.get(o, **kw)})


def test_availability_and_whoami(monkeypatch):
    from app import config, passkeys
    c = pub()
    w = c.get("/api/whoami").json()
    assert w["passkeys"] is True and w["passkey_rp_id"] == RP
    for url, ok in (("", False), ("http://print.example.com", False), ("http://localhost:8090", True),
                    ("https://1.2.3.4", False), ("https://print.example.com", True)):
        monkeypatch.setattr(config, "PUBLIC_URL", url)
        assert passkeys.available() is ok
    monkeypatch.setattr(config, "PUBLIC_URL", "")
    assert c.get("/api/whoami").json()["passkeys"] is False
    assert c.post("/api/passkeys/login/options").status_code == 404


def test_options_shape_and_requires_session():
    c = guest()
    o = c.post("/api/passkeys/register/options").json()
    sel = o["authenticatorSelection"]
    assert sel["residentKey"] == "required" and sel["userVerification"] == "required"
    assert o["rp"]["id"] == RP and len(unb64(o["challenge"])) == 32
    assert pub().post("/api/passkeys/register/options").status_code == 401
    lo = pub().post("/api/passkeys/login/options").json()
    assert lo["userVerification"] == "required" and not lo.get("allowCredentials")


def test_register_login_guest_and_listing():
    c = guest()
    a, r = register(c)
    assert r.status_code == 200 and r.json()["passkey"]["label"] == "iPhone · Safari"
    assert len(c.get("/api/passkeys").json()) == 1
    c2, r2 = passkey_login(a)
    assert r2.status_code == 200
    assert c2.get("/api/me").status_code == 200
    # guests keep their owner bucket and see only their own passkeys
    assert c2.get("/api/passkeys").json()[0]["id"] == r.json()["passkey"]["id"]
    other = guest()
    assert other.get("/api/passkeys").json() == []
    kid = r.json()["passkey"]["id"]
    assert other.delete(f"/api/passkeys/{kid}").status_code == 404
    assert c2.patch(f"/api/passkeys/{kid}", json={"label": "  iPhone\nmới "}).status_code == 200
    assert c2.get("/api/passkeys").json()[0]["label"] == "iPhone mới"
    assert c2.delete(f"/api/passkeys/{kid}").status_code == 200
    assert passkey_login(a)[1].status_code == 401


def test_register_person_login_as_person():
    c, pid = person_client()
    a, r = register(c)
    assert r.status_code == 200 and r.json()["passkey"]["identity"] == f"p:{pid}"
    c2, r2 = passkey_login(a)
    assert r2.status_code == 200
    assert c2.get("/api/me").json()["person"]["id"] == pid
    c3 = pub()  # another device of the same person sees the whole list
    o = c3.post("/api/passkeys/login/options").json()
    assert c3.post("/api/passkeys/login/verify", json={"credential": Authenticator().get(o)}).status_code == 401


def test_challenge_single_use_expiry_and_binding():
    from app import db
    c = guest()
    a = Authenticator()
    o = c.post("/api/passkeys/register/options").json()
    cred = a.create(o)
    assert c.post("/api/passkeys/register/verify", json={"credential": cred}).status_code == 200
    assert c.post("/api/passkeys/register/verify", json={"credential": cred}).status_code == 400  # replay
    # expired
    o = c.post("/api/passkeys/register/options").json()
    db.x("UPDATE passkey_challenges SET expires=?", (time.time() - 1,))
    assert c.post("/api/passkeys/register/verify", json={"credential": Authenticator().create(o)}).status_code == 400
    # bound to the session that asked
    o = c.post("/api/passkeys/register/options").json()
    d = guest()
    assert d.post("/api/passkeys/register/verify", json={"credential": Authenticator().create(o)}).status_code == 400
    # login challenge reuse
    lc = pub()
    lo = lc.post("/api/passkeys/login/options").json()
    ok = lc.post("/api/passkeys/login/verify", json={"credential": a.get(lo)})
    assert ok.status_code == 200
    assert lc.post("/api/passkeys/login/verify", json={"credential": a.get(lo)}).status_code == 401
    lo = lc.post("/api/passkeys/login/options").json()
    db.x("UPDATE passkey_challenges SET expires=?", (time.time() - 1,))
    assert lc.post("/api/passkeys/login/verify", json={"credential": a.get(lo)}).status_code == 401


def test_wrong_origin_and_unknown_credential_same_message():
    c = guest()
    o = c.post("/api/passkeys/register/options").json()
    assert c.post("/api/passkeys/register/verify", json={"credential": Authenticator().create(o, origin="https://evil.example")}).status_code == 400
    a, _ = register(c)
    p = pub()
    o = p.post("/api/passkeys/login/options").json()
    bad = p.post("/api/passkeys/login/verify", json={"credential": a.get(o, origin="https://evil.example")})
    o = p.post("/api/passkeys/login/options").json()
    unknown = p.post("/api/passkeys/login/verify", json={"credential": Authenticator().get(o)})
    assert bad.status_code == unknown.status_code == 401 and bad.json()["detail"] == unknown.json()["detail"]


def test_sign_count_regression_rejected():
    c = guest()
    a, _ = register(c)
    assert passkey_login(a, count=10)[1].status_code == 200
    assert passkey_login(a, count=10)[1].status_code == 401   # replayed counter
    assert passkey_login(a, count=5)[1].status_code == 401    # went backwards
    assert passkey_login(a, count=11)[1].status_code == 200


def test_requires_user_verification():
    c = guest()
    o = c.post("/api/passkeys/register/options").json()
    assert c.post("/api/passkeys/register/verify", json={"credential": Authenticator(uv=False).create(o)}).status_code == 400


def test_share_change_and_clear_kill_guest_passkeys(monkeypatch):
    from app import auth, db
    c = guest()
    a, _ = register(c)
    assert passkey_login(a)[1].status_code == 200
    # even if rows survived, a stale epoch must not log in
    ep = auth.share_epoch()
    db.set_setting(auth.EPOCH_KEY, str(ep + 1))
    assert passkey_login(a)[1].status_code == 401
    db.set_setting(auth.EPOCH_KEY, str(ep))
    assert passkey_login(a)[1].status_code == 200
    auth.set_share("another-share-pass")
    assert db.q1("SELECT COUNT(*) AS n FROM passkeys")["n"] == 0
    assert passkey_login(a)[1].status_code == 401
    c = pub()
    assert c.post("/api/login", json={"password": "another-share-pass"}).status_code == 200
    a, _ = register(c)
    auth.clear_share()
    assert passkey_login(a)[1].status_code == 401


def test_person_delete_disable_revoke_kill_passkeys():
    from app import db, people
    for how in ("delete", "disable", "revoke"):
        c, pid = person_client()
        a, r = register(c)
        assert passkey_login(a)[1].status_code == 200
        with TestClient(admin_app, base_url="https://testserver", client=("100.100.2.2", 5)) as ad:
            assert ad.post("/api/login", json={"password": ADMIN_PW}).status_code == 200
            if how == "delete":
                assert ad.delete(f"/api/people/{pid}").status_code == 200
            elif how == "disable":
                assert ad.patch(f"/api/people/{pid}", json={"disabled": True}).status_code == 200
            else:
                assert ad.post(f"/api/people/{pid}/sessions/revoke").status_code == 200
        assert db.q1("SELECT COUNT(*) AS n FROM passkeys")["n"] == 0
        assert passkey_login(a)[1].status_code == 401
        people.delete(pid)


def test_disabled_person_cannot_login_even_with_row():
    from app import db
    c, pid = person_client()
    a, _ = register(c)
    db.x("UPDATE people SET disabled=1 WHERE id=?", (pid,))
    assert passkey_login(a)[1].status_code == 401


def test_limit_per_identity(monkeypatch):
    from app import passkeys
    monkeypatch.setattr(passkeys, "REGISTER_PER_MIN", 1000)
    c, _ = person_client()
    for _ in range(passkeys.MAX_PER_IDENTITY):
        assert register(c)[1].status_code == 200
    assert c.post("/api/passkeys/register/options").status_code == 409


def test_admin_channel_has_no_passkeys_and_admin_manages():
    c, pid = person_client()
    a, r = register(c)
    g = guest()
    register(g)
    with TestClient(admin_app, base_url="https://testserver", client=("100.100.2.2", 5)) as ad:
        assert ad.post("/api/passkeys/login/options").status_code == 404
        assert "passkeys" not in ad.get("/api/whoami").json()
        assert ad.post("/api/login", json={"password": ADMIN_PW}).status_code == 200
        assert ad.post("/api/passkeys/register/options").status_code == 404
        assert ad.get("/api/passkeys").status_code == 404
        lst = ad.get(f"/api/people/{pid}/passkeys").json()
        assert len(lst) == 1 and "public_key" not in lst[0]
        gl = ad.get("/api/settings/passkeys").json()
        assert len(gl["guests"]) == 1
        assert ad.delete(f"/api/settings/passkeys/{lst[0]['id']}").status_code == 404  # wrong identity
        assert ad.delete(f"/api/settings/passkeys/{gl['guests'][0]['id']}").status_code == 200
        assert ad.delete(f"/api/people/{pid}/passkeys/{lst[0]['id']}").status_code == 200
    assert passkey_login(a)[1].status_code == 401


def test_print_channel_hides_admin_passkey_endpoints_and_csrf():
    c = guest()
    assert c.get("/api/settings/passkeys").status_code == 404
    assert c.get("/api/people/x/passkeys").status_code == 404
    r = c.post("/api/passkeys/register/options", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = pub().post("/api/passkeys/login/options", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403


def test_login_failures_rate_limited_and_audited(monkeypatch):
    from app import auth, audit, config
    monkeypatch.setattr(config, "LOGIN_MAX_FAILURES", 3)
    a, _ = register(guest())
    a.count = 5
    for _ in range(3):  # known credential, bad signature origin: counts as a failure
        c = pub()
        o = c.post("/api/passkeys/login/options").json()
        assert c.post("/api/passkeys/login/verify", json={"credential": a.get(o, origin="https://evil.example")}).status_code == 401
    assert pub().post("/api/passkeys/login/options").status_code == 429
    assert any(x["action"] == "passkey_login_fail" for x in audit.listing(20))
    auth.reset_limiter()
    assert passkey_login(a)[1].status_code == 200
    assert any(x["action"] == "passkey_login" for x in audit.listing(20))


def test_unknown_credential_does_not_count_towards_lock(monkeypatch):
    from app import auth, config
    monkeypatch.setattr(config, "LOGIN_MAX_FAILURES", 3)
    a, _ = register(guest())
    for _ in range(5):
        r = passkey_login(Authenticator())[1]
        assert r.status_code == 401 and r.json()["detail"] == "Không đăng nhập được bằng passkey"
    assert not auth.login_locked("8.8.4.4", "user")
    assert pub().post("/api/login", json={"password": SHARE_PW}).status_code == 200
    # a share password change makes every guest passkey unknown: still no lock for devices behind one NAT
    auth.set_share("another-share-pass")
    for _ in range(5):
        assert passkey_login(a)[1].status_code == 401
    assert pub().post("/api/login", json={"password": "another-share-pass"}).status_code == 200


def test_options_per_ip_cap_and_table_full_never_evicts(monkeypatch):
    from app import db, passkeys
    for _ in range(passkeys.OPTIONS_PER_MIN):
        assert pub("9.9.9.9").post("/api/passkeys/login/options").status_code == 200
    assert pub("9.9.9.9").post("/api/passkeys/login/options").status_code == 429
    assert pub("9.9.9.10").post("/api/passkeys/login/options").status_code == 200  # other IPs unaffected
    # full table of live challenges: refuse, keep the real ones
    monkeypatch.setattr(passkeys, "MAX_CHALLENGES", 3)
    db.x("DELETE FROM passkey_challenges")
    for i in range(3):
        assert pub(f"7.7.7.{i}").post("/api/passkeys/login/options").status_code == 200
    before = {r["challenge"] for r in db.q("SELECT challenge FROM passkey_challenges")}
    assert pub("7.7.7.9").post("/api/passkeys/login/options").status_code == 429
    assert {r["challenge"] for r in db.q("SELECT challenge FROM passkey_challenges")} == before
    db.x("UPDATE passkey_challenges SET expires=?", (time.time() - 1,))  # expired rows are reclaimed
    assert pub("7.7.7.9").post("/api/passkeys/login/options").status_code == 200


def test_user_handle_must_match_when_present():
    a, _ = register(guest())
    a.handle = b64(b"someone-else")
    assert passkey_login(a)[1].status_code == 401
    a.handle = None  # authenticators may omit it
    assert passkey_login(a)[1].status_code == 200


def test_origin_drops_default_ports(monkeypatch):
    from app import config, passkeys
    for url, origin in (("https://print.example.com:443", "https://print.example.com"),
                        ("https://Print.Example.com/", "https://print.example.com"),
                        ("https://print.example.com:8443", "https://print.example.com:8443"),
                        ("http://localhost:80", "http://localhost"), ("http://localhost:8090", "http://localhost:8090")):
        monkeypatch.setattr(config, "PUBLIC_URL", url)
        assert passkeys._parts()[1] == origin
    monkeypatch.setattr(config, "PUBLIC_URL", "https://print.example.com:443")
    a, r = register(guest())
    assert r.status_code == 200 and passkey_login(a)[1].status_code == 200


def test_restore_revokes_passkeys_and_bumps_epoch():
    from app import auth, backup, db, passkeys
    auth.set_share(SHARE_PW)
    data = backup.build(True)
    auth.set_share("different-share-pass")  # backup carries the older password
    g = pub()
    assert g.post("/api/login", json={"password": "different-share-pass"}).status_code == 200
    ga, _ = register(g)
    pc, pid = person_client()
    pa, _ = register(pc)
    assert passkey_login(ga)[1].status_code == 200 and passkey_login(pa)[1].status_code == 200
    db.x("INSERT INTO passkey_challenges(challenge,kind,expires) VALUES('x','login',?)", (time.time() + 99,))
    ep = auth.share_epoch()
    backup.restore(data)
    assert auth.share_epoch() == ep + 1
    assert db.q1("SELECT COUNT(*) AS n FROM passkeys")["n"] == 0
    assert db.q1("SELECT COUNT(*) AS n FROM passkey_challenges")["n"] == 0
    assert passkey_login(ga)[1].status_code == 401 and passkey_login(pa)[1].status_code == 401
    # and an old-epoch guest passkey row can never be revived
    assert not passkeys.identity_valid("share", ep)


def test_missing_epoch_is_initialised_at_startup():
    from app import auth, db
    db.del_setting(auth.EPOCH_KEY)
    auth.seed_share()
    assert db.get_setting(auth.EPOCH_KEY) == "1"
    c = guest()
    a, _ = register(c)
    assert passkey_login(a)[1].status_code == 200
    auth.set_share("x" * 12)
    assert passkey_login(a)[1].status_code == 401


def test_credential_a_id_with_credential_b_signature_fails():
    a, _ = register(guest())
    b, _ = register(guest())
    a.count = b.count = 3
    c = pub()
    o = c.post("/api/passkeys/login/options").json()
    cred = b.get(o)
    cred["id"] = cred["rawId"] = b64(a.cid)
    assert c.post("/api/passkeys/login/verify", json={"credential": cred}).status_code == 401
    assert passkey_login(a)[1].status_code == 200 and passkey_login(b)[1].status_code == 200


def test_login_verify_cross_site_blocked():
    a, _ = register(guest())
    c = pub()
    o = c.post("/api/passkeys/login/options").json()
    cred = {"credential": a.get(o)}
    assert c.post("/api/passkeys/login/verify", json=cred, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/api/passkeys/login/verify", json=cred, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/passkeys/login/verify", json=cred).status_code == 200  # the challenge was not burnt by the blocked tries


def test_cannot_touch_other_owners_passkeys():
    ga, ra = register(guest())
    g2 = guest()
    gb, rb = register(g2)
    pc, pid = person_client()
    pa, rp = register(pc)
    g1 = guest()
    for kid in (ra.json()["passkey"]["id"], rb.json()["passkey"]["id"], rp.json()["passkey"]["id"]):
        assert g1.patch(f"/api/passkeys/{kid}", json={"label": "pwned"}).status_code == 404
        assert g1.delete(f"/api/passkeys/{kid}").status_code == 404
    assert g2.patch(f"/api/passkeys/{ra.json()['passkey']['id']}", json={"label": "x"}).status_code == 404
    assert pc.patch(f"/api/passkeys/{rb.json()['passkey']['id']}", json={"label": "x"}).status_code == 404
    from app import db
    assert {r["label"] for r in db.q("SELECT label FROM passkeys")} == {"iPhone · Safari"}


def test_passkey_login_never_replaces_another_owners_session():
    from app import auth, db
    a, _ = register(guest())
    other, pid = person_client()  # a person is signed in on this browser
    tok = other.cookies.get(auth.cookie_name("print"))
    o = other.post("/api/passkeys/login/options").json()
    r = other.post("/api/passkeys/login/verify", json={"credential": a.get(o)})
    assert r.status_code == 409 and other.get("/api/me").status_code == 200
    assert db.q1("SELECT 1 FROM sessions WHERE token_sha256=?", (db.sha(tok),))
    # same owner re-signing in: the old session token is revoked, not left alive
    same = pub()
    o = same.post("/api/passkeys/login/options").json()
    assert same.post("/api/passkeys/login/verify", json={"credential": a.get(o)}).status_code == 200
    old = same.cookies.get(auth.cookie_name("print"))
    o = same.post("/api/passkeys/login/options").json()
    assert same.post("/api/passkeys/login/verify", json={"credential": a.get(o)}).status_code == 200
    assert not db.q1("SELECT 1 FROM sessions WHERE token_sha256=?", (db.sha(old),))
    assert same.get("/api/me").status_code == 200


def test_register_sends_admin_alert_without_secrets(monkeypatch):
    from app import notify
    sent = []
    monkeypatch.setattr(notify, "emit", lambda kind, subject, text, link=None, dedupe=0: sent.append((kind, text)) or True)
    register(person_client()[0])
    assert len(sent) == 1 and sent[0][0] == "passkey_register"
    t = sent[0][1]
    assert "Lan" in t and "iPhone" in t and "8.8.4.4" in t and "credential" not in t.lower()


def test_unknown_credential_marked_stale_only_when_unknown():
    a, _ = register(guest())
    r = passkey_login(Authenticator())[1]
    assert r.status_code == 401 and r.json()["stale"] is True
    c = pub()
    o = c.post("/api/passkeys/login/options").json()
    r = c.post("/api/passkeys/login/verify", json={"credential": a.get(o, origin="https://evil.example")})
    assert r.status_code == 401 and "stale" not in r.json()


def test_options_cap_skips_shared_ips():
    from app import passkeys
    for ip in ("127.0.0.1", "10.0.0.5", "192.168.1.9"):
        for _ in range(passkeys.OPTIONS_PER_MIN + 5):
            assert passkeys.options_allowed(ip)
    for _ in range(passkeys.OPTIONS_PER_MIN):
        assert passkeys.options_allowed("8.8.8.8")
    assert not passkeys.options_allowed("8.8.8.8")


def test_bad_public_url_port_disables_passkeys(monkeypatch):
    from app import config, passkeys
    for url in ("https://print.example.com:abc", "https://print.example.com:99999"):
        monkeypatch.setattr(config, "PUBLIC_URL", url)
        assert passkeys.available() is False and passkeys.rp_id() is None
        r = pub().get("/api/whoami")
        assert r.status_code == 200 and r.json()["passkeys"] is False


def test_register_alert_deduped_per_identity_and_register_capped(monkeypatch):
    from app import notify, passkeys
    subjects = []
    monkeypatch.setattr(notify, "emit", lambda kind, subject, text, link=None, dedupe=0: subjects.append(subject) or True)
    c = guest()
    register(c)
    register(c)
    assert len(subjects) == 2 and subjects[0] == subjects[1] == "share"
    for _ in range(passkeys.REGISTER_PER_MIN - 2):
        assert c.post("/api/passkeys/register/options").status_code == 200
    assert c.post("/api/passkeys/register/options").status_code == 429


def test_shared_ip_higher_cap_and_ipv6_keyed_by_64():
    from app import passkeys
    for _ in range(passkeys.SHARED_OPTIONS_PER_MIN):
        assert passkeys.options_allowed("10.0.0.7")
    assert not passkeys.options_allowed("10.0.0.7")
    for i in range(passkeys.OPTIONS_PER_MIN):
        assert passkeys.options_allowed(f"2a00:1450:1:2::{i + 1:x}")
    assert not passkeys.options_allowed("2a00:1450:1:2:ffff::1")
    assert passkeys.options_allowed("2a00:1450:1:3::1")


def test_login_flood_does_not_block_registration(monkeypatch):
    from app import passkeys
    monkeypatch.setattr(passkeys, "MAX_CHALLENGES", 3)
    c = pub()
    for _ in range(3):
        assert c.post("/api/passkeys/login/options").status_code == 200
    assert c.post("/api/passkeys/login/options").status_code == 429
    assert register(guest())[1].status_code == 200


def test_all_guests_share_one_register_cap():
    from app import passkeys
    n = 0
    while n < passkeys.GUEST_REGISTER_PER_MIN + 1:
        c = guest()
        for _ in range(passkeys.REGISTER_PER_MIN):
            r = c.post("/api/passkeys/register/options")
            n += 1
            if n > passkeys.GUEST_REGISTER_PER_MIN:
                assert r.status_code == 429
                return
            assert r.status_code == 200
