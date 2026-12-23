"""CONTRACT-v5: people + invites, print policy, pending_approval, dashboard, Telegram."""
import io
import json
import time
from datetime import datetime, timezone

import pytest

from .test_flow import TestClient, admin_app, make_pdf  # noqa: F401  (sets env first)
from .test_v3 import ADMIN_PW, SHARE_PW, lan, tail

AG = "v5ag"


def pdf_n(n: int) -> bytes:
    from PIL import Image
    ims = [Image.new("RGB", (200, 300), "white") for _ in range(n)]
    b = io.BytesIO()
    ims[0].save(b, "PDF", save_all=True, append_images=ims[1:])
    return b.getvalue()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    from app import auth, config, db, hub, monitor, notify
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "ADMIN_NETWORKS", "tailscale")
    auth.reset_limiter()
    notify.reset()
    monitor._since.clear()
    monitor._agent_notified.clear()
    monkeypatch.setattr(notify, "_submit", lambda fn, *a: fn(*a))  # run "background" delivery inline
    monkeypatch.setattr(notify, "admin_link", lambda path="": "")
    if db._conn is None:
        db.init()
    db.x("DELETE FROM jobs")
    db.x("DELETE FROM people")
    sent = []
    monkeypatch.setattr(notify, "_post", lambda token, chat, text: sent.append((token, chat, text)))
    monkeypatch.setattr(notify, "_sent", sent, raising=False)
    db.x("DELETE FROM agents WHERE id=?", (AG,))
    db.x("INSERT INTO agents(id,name,token_sha256,created_at,printers_json) VALUES(?,?,?,?,?)",
         (AG, "Nhà v5", "x" * 64, time.time(), json.dumps([{"id": "p1", "name": "HL", "state": "idle", "message": ""}])))
    yield sent
    for t in ("people", "invites", "sessions", "device_tokens", "uploads"):
        db.x(f"DELETE FROM {t}")
    db.x("DELETE FROM jobs")
    db.x("DELETE FROM agents WHERE id=?", (AG,))
    for k in ("policy", "telegram_bot_token", "telegram_chat_id", auth.SHARE_KEY):
        db.del_setting(k)
    auth.reset_limiter()
    hub.conns.pop(AG, None)


def admin():
    c = tail(app=admin_app)
    assert c.post("/api/login", json={"password": ADMIN_PW}).status_code == 200
    return c


def invite(a, name="An", **kw):
    r = a.post("/api/invites", json={"name": name, **kw})
    assert r.status_code == 200, r.text
    return r.json()


class _Redirect:
    def __init__(self, location):
        self.status_code, self.headers = 303, {"location": location}


def redeem(c, url_or_token):
    """The web flow: GET /i/<token> only validates; the invite page then POSTs /api/invites/redeem."""
    path = url_or_token.split("/i/")[-1]
    g = c.get(f"/i/{path}", follow_redirects=False)
    assert g.status_code == 303
    if not g.headers["location"].startswith("/#/invite?t="):
        return g
    r = c.post("/api/invites/redeem", json={"token": path})
    if r.status_code == 200:
        return _Redirect("/#/print?welcome=1")
    return _Redirect("/#/print?switch=blocked" if r.status_code == 409 else "/#/login?invite=invalid")


def person_client(a, name="An", **kw):
    inv = invite(a, name, **kw)
    c = lan()
    r = redeem(c, inv["url"])
    assert r.status_code == 303 and r.headers["location"] == "/#/print?welcome=1"
    return c, inv


def put_policy(a, **kw):
    r = a.put("/api/settings/policy", json=kw)
    assert r.status_code == 200, r.text
    return r.json()


def job(c, pdf=None, **opts):
    up = c.post("/api/uploads", files={"file": ("a.pdf", pdf or make_pdf(), "application/pdf")})
    assert up.status_code == 200, up.text
    return c.post("/api/jobs", json={"upload_id": up.json()["upload"]["id"], "agent_id": AG, "printer_id": "p1",
                                     "options": opts})


# ---------------------------------------------------------------- people & invites
def test_invite_lifecycle_and_fixed_owner():
    from app import db
    with admin() as a:
        c, inv = person_client(a, "Lan", max_uses=2)
        assert inv["url"].startswith("https://print.example.com/i/inv_")
        assert inv["invite"]["uses"] == 0 and inv["invite"]["max_uses"] == 2
        me = c.get("/api/me").json()
        assert me["role"] == "user" and me["person"]["name"] == "Lan" and me["limits"]["pages_today"] == 0
        pid = me["person"]["id"]
        assert "pfh_client" not in c.cookies
        row = db.q1("SELECT token_sha256 FROM invites")
        assert row["token_sha256"] != inv["url"].split("/i/")[-1]  # only the hash is stored
        j1 = job(c).json()["job"]
        assert j1["person_name"] == "Lan"
        assert db.q1("SELECT owner FROM jobs WHERE id=?", (j1["id"],))["owner"] == f"p:{pid}"
        # second use of the same link: second device, same person and owner
        c2 = lan()
        assert redeem(c2, inv["url"]).status_code == 303
        assert c2.get("/api/me").json()["person"]["id"] == pid
        assert [j["id"] for j in c2.get("/api/jobs").json()] == [j1["id"]]  # sees the same jobs
        # exhausted
        c3 = lan()
        r = redeem(c3, inv["url"])
        assert r.status_code == 303 and r.headers["location"] == "/#/login?invite=invalid"
        assert c3.get("/api/me").status_code == 401
        assert len(a.get("/api/people").json()) == 1
        # re-login via a new invite for the same person keeps the owner
        inv2 = invite(a, "x", person_id=pid)
        c4 = lan()
        redeem(c4, inv2["url"])
        assert c4.get("/api/me").json()["person"]["id"] == pid
        # bad token shapes
        for t in ("nope", "inv_" + "a" * 40, "x" * 300):
            assert redeem(lan(), t).headers["location"] == "/#/login?invite=invalid"


def test_invite_expiry_revoke_disabled_and_validation():
    from app import db
    with admin() as a:
        assert a.post("/api/invites", json={"name": "A", "max_uses": 0}).status_code == 422
        assert a.post("/api/invites", json={"name": "A", "max_uses": 51}).status_code == 422
        assert a.post("/api/invites", json={"name": "A", "expires_hours": 721}).status_code == 422
        assert a.post("/api/invites", json={"name": "A", "person_id": "ghost"}).status_code == 404
        assert a.post("/api/invites", json={"name": " "}).status_code == 400
        # expiry
        inv = invite(a, "E")
        db.x("UPDATE invites SET expires_at=? WHERE id=?", (time.time() - 1, inv["invite"]["id"]))
        assert redeem(lan(), inv["url"]).headers["location"].endswith("invite=invalid")
        # revoke
        inv = invite(a, "R")
        assert any(i["id"] == inv["invite"]["id"] for i in a.get("/api/invites").json())
        assert a.delete(f"/api/invites/{inv['invite']['id']}").json() == {"ok": True}
        assert not any(i["id"] == inv["invite"]["id"] for i in a.get("/api/invites").json())
        assert redeem(lan(), inv["url"]).headers["location"].endswith("invite=invalid")
        assert a.delete("/api/invites/ghost").status_code == 404
        # disabled person: link refused and the use is not consumed; existing session dies
        c, inv0 = person_client(a, "D")
        pid = c.get("/api/me").json()["person"]["id"]
        inv = invite(a, "D2", person_id=pid)
        assert a.patch(f"/api/people/{pid}", json={"disabled": True}).json()["disabled"] is True
        assert c.get("/api/me").status_code == 401
        assert redeem(lan(), inv["url"]).headers["location"].endswith("invite=invalid")
        assert db.q1("SELECT uses FROM invites WHERE id=?", (inv["invite"]["id"],))["uses"] == 0
        a.patch(f"/api/people/{pid}", json={"disabled": False})
        assert c.get("/api/me").status_code == 200  # session is valid again
        assert redeem(lan(), inv["url"]).status_code == 303


def test_invite_rate_limit_per_ip(monkeypatch):
    from app import auth, config
    monkeypatch.setattr(config, "LOGIN_MAX_FAILURES", 3)
    monkeypatch.setattr(auth, "MAX_HOLD", 0.0)
    from app.main import public_app
    c = TestClient(public_app, base_url="http://192.168.1.2", client=("8.8.4.4", 5))
    for _ in range(3):
        assert redeem(c, "inv_" + "z" * 32).headers["location"].endswith("invalid")
    assert auth.login_locked("8.8.4.4", "user")
    assert redeem(c, "inv_" + "z" * 32).headers["location"].endswith("invalid")  # locked, still a plain refusal


def test_invite_not_on_admin_channel():
    with admin() as a:
        inv = invite(a)
        assert a.get("/i/" + inv["url"].split("/i/")[-1], follow_redirects=False).status_code == 404


def test_people_crud_stats_and_revoke():
    from app import db
    with admin() as a:
        p = a.post("/api/people", json={"name": "Bố"}).json()
        assert p["name"] == "Bố" and p["disabled"] is False and p["daily_page_limit"] is None
        pid = p["id"]
        assert a.patch(f"/api/people/{pid}", json={"name": "Ba", "daily_page_limit": 20}).json()["daily_page_limit"] == 20
        assert a.patch(f"/api/people/{pid}", json={"daily_page_limit": None}).json()["daily_page_limit"] is None
        assert a.patch("/api/people/ghost", json={}).status_code == 404
        c, _ = person_client(a, "Mẹ")
        mid = c.get("/api/me").json()["person"]["id"]
        j = job(c).json()["job"]
        assert j["pages_estimate"] == 1 and j["person_name"] == "Mẹ"
        rows = {r["id"]: r for r in a.get("/api/people").json()}
        assert set(rows[mid]) >= {"id", "name", "disabled", "daily_page_limit", "last_seen", "pages_today", "pages_30d", "jobs_30d"}
        assert rows[mid]["pages_today"] == 1 and rows[mid]["jobs_30d"] == 1 and rows[mid]["last_seen"] is not None
        # personal token belongs to the person; revoke removes sessions + tokens
        tok = c.post("/api/me/tokens", json={"label": "ip"}).json()
        assert db.q1("SELECT owner FROM device_tokens")["owner"] == f"p:{mid}"
        assert c.get("/api/me/tokens").json()[0]["label"] == "ip"
        assert a.post(f"/api/people/{mid}/sessions/revoke").json() == {"ok": True}
        assert c.get("/api/me").status_code == 401
        assert db.q1("SELECT COUNT(*) AS n FROM device_tokens")["n"] == 0
        up = lan().post("/api/share", headers={"Authorization": f"Bearer {tok['token']}"}, data={"url": "http://x"})
        assert up.status_code == 401
        # delete keeps history under the name
        c, _ = person_client(a, "Mẹ", person_id=mid)
        assert c.get("/api/me").status_code == 200
        assert a.delete(f"/api/people/{mid}").json() == {"ok": True}
        assert c.get("/api/me").status_code == 401
        assert a.delete(f"/api/people/{mid}").status_code == 404
        hist = [x for x in a.get("/api/jobs").json() if x["id"] == j["id"]]
        assert hist and hist[0]["person_name"] == "Mẹ"
        assert a.post("/api/people/ghost/sessions/revoke").status_code == 404


def test_person_token_handoff_keeps_owner():
    with admin() as a:
        c, _ = person_client(a, "Tú")
        pid = c.get("/api/me").json()["person"]["id"]
        tok = c.post("/api/me/tokens", json={"label": "ip"}).json()["token"]
        r = lan().post("/api/share", headers={"Authorization": f"Bearer {tok}"},
                       files={"file": ("a.pdf", make_pdf(), "application/pdf")})
        assert r.status_code == 200, r.text
        phone = lan()
        h = phone.get("/s/" + r.json()["open_url"].split("/s/")[-1], follow_redirects=False)
        assert h.status_code == 303
        assert phone.get("/api/me").json()["person"]["id"] == pid


def test_guest_share_password_labelled_khach_and_survives_invites():
    from app import auth
    with admin() as a:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        pc, _ = person_client(a, "Lan")
        g = lan()
        assert g.post("/api/login", json={"password": SHARE_PW}).status_code == 200
        me = g.get("/api/me").json()
        assert me["person"] is None
        assert job(g).json()["job"]["person_name"] == "Khách"
        a.put("/api/settings/share-password", json={"password": "another-pass-1"})  # revokes guests only
        assert g.get("/api/me").status_code == 401 and pc.get("/api/me").status_code == 200
        a.delete("/api/settings/share-password")
        auth.purge_sessions()
        assert pc.get("/api/me").status_code == 200  # people do not need the share password
        assert a.post("/api/settings/revoke-users").json()["ok"] is True
        assert pc.get("/api/me").status_code == 401  # explicit revoke-all includes people


# ---------------------------------------------------------------- policy
def test_policy_defaults_validation_and_roundtrip():
    with admin() as a:
        d = a.get("/api/settings/policy").json()
        assert d == {"force_monochrome": False, "default_duplex": None, "max_copies": 99, "max_pages_per_job": None,
                     "approval_over_pages": None, "allowed_hours": None, "guest_daily_page_limit": None, "allow_scan": False, "guest_allow_scan": False}
        for bad in ({"max_copies": 0}, {"max_copies": 100}, {"default_duplex": "x"}, {"max_pages_per_job": 0},
                    {"allowed_hours": {"start": "7:00", "end": "22:00"}},
                    {"allowed_hours": {"start": "07:00", "end": "22:00", "tz": "Nowhere/Land"}}):
            assert a.put("/api/settings/policy", json=bad).status_code == 422, bad
        ok = put_policy(a, force_monochrome=True, max_copies=3, allowed_hours={"start": "07:00", "end": "22:00"})
        assert ok["allowed_hours"]["tz"] == "Asia/Ho_Chi_Minh"
        assert a.get("/api/settings/policy").json() == ok
        c, _ = person_client(a)
        assert c.get("/api/me").json()["policy"]["max_copies"] == 3


def test_estimate_pages_pure():
    from app import policy
    o = {"page_ranges": "", "page_set": "all", "reverse": False, "pages_per_sheet": 1, "copies": 1}
    assert policy.estimate_pages(10, o) == 10
    assert policy.estimate_pages(10, {**o, "copies": 3}) == 30
    assert policy.estimate_pages(10, {**o, "pages_per_sheet": 4}) == 3
    assert policy.estimate_pages(10, {**o, "page_ranges": "1-3,5", "copies": 2}) == 8
    assert policy.estimate_pages(10, {**o, "page_set": "odd"}) == 5
    assert policy.estimate_pages(7, {**o, "page_set": "even", "pages_per_sheet": 2}) == 2
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        policy.estimate_pages(3, {**o, "page_ranges": "1-9"})


def test_estimate_matches_built_pdf():
    with admin() as a:
        c, _ = person_client(a)
        j = job(c, pdf_n(7), copies=2, pages_per_sheet=2, page_set="odd").json()["job"]
        assert j["pages"] == 2 and j["pages_estimate"] == 4  # 4 odd pages -> 2 sheets x 2 copies


def test_hours_and_day_start_timezone():
    from app import policy
    ah = {"start": "07:00", "end": "22:00", "tz": "Asia/Ho_Chi_Minh"}
    ts = lambda h, m=0: datetime(2026, 1, 1, h, m, tzinfo=timezone.utc).timestamp()  # noqa: E731  (UTC)
    # 00:00 UTC = 07:00 VN (inside, boundary start inclusive); 15:00 UTC = 22:00 VN (end exclusive)
    assert policy.in_allowed_hours(ah, ts(0)) and policy.in_allowed_hours(ah, ts(14, 59))
    assert not policy.in_allowed_hours(ah, ts(15)) and not policy.in_allowed_hours(ah, ts(23))
    night = {"start": "22:00", "end": "06:00", "tz": "Asia/Ho_Chi_Minh"}  # wraps midnight
    assert policy.in_allowed_hours(night, ts(16)) and policy.in_allowed_hours(night, ts(20)) and not policy.in_allowed_hours(night, ts(2))
    assert policy.in_allowed_hours(None)
    # 18:00 UTC Jan 1 is already Jan 2 01:00 in Vietnam: the quota day started at 17:00 UTC Jan 1
    assert policy.day_start(ts(18)) == ts(17)
    assert policy.day_start(ts(16, 59)) == ts(17) - 86400


def test_policy_rules_for_user_and_admin_exempt():
    from app import db
    with admin() as a:
        c, _ = person_client(a)
        # force monochrome
        put_policy(a, force_monochrome=True)
        assert job(c, color="color").json()["job"]["options"]["color"] == "monochrome"
        assert job(a, color="color").json()["job"]["options"]["color"] == "color"  # admin exempt
        # default duplex only when the user did not choose
        put_policy(a, default_duplex="two-sided-long-edge")
        assert job(c).json()["job"]["options"]["duplex"] == "two-sided-long-edge"
        assert job(c, duplex="one-sided").json()["job"]["options"]["duplex"] == "one-sided"
        # copies
        put_policy(a, max_copies=2)
        r = job(c, copies=3)
        assert r.status_code == 400 and "2" in r.json()["detail"]
        assert job(c, copies=2).status_code == 200 and job(a, copies=9).status_code == 200
        # pages per job
        put_policy(a, max_pages_per_job=5)
        r = job(c, pdf_n(6), copies=1)
        assert r.status_code == 400 and "5" in r.json()["detail"]
        assert job(c, pdf_n(5), copies=1).status_code == 200
        assert job(a, pdf_n(30), copies=1).status_code == 200
        # allowed hours: a window that excludes "now"
        now = datetime.now(timezone.utc)
        h = (now.hour + 12) % 24
        put_policy(a, allowed_hours={"start": f"{h:02d}:00", "end": f"{h:02d}:01", "tz": "UTC"})
        r = job(c)
        assert r.status_code == 403 and r.json()["detail"] == f"Ngoài giờ cho phép in ({h:02d}:00–{h:02d}:01)"
        assert job(a).status_code == 200
        assert db.q1("SELECT COUNT(*) AS n FROM jobs WHERE status='pending_approval'")["n"] == 0


def test_daily_quota_person_guest_and_day_boundary():
    from app import db
    with admin() as a:
        c, _ = person_client(a)
        pid = c.get("/api/me").json()["person"]["id"]
        a.patch(f"/api/people/{pid}", json={"daily_page_limit": 5})
        assert c.get("/api/me").json()["limits"] == {"daily_page_limit": 5, "pages_today": 0}
        assert job(c, pdf_n(3), copies=1).status_code == 200
        r = job(c, pdf_n(3), copies=1)
        assert r.status_code == 403 and "còn 2 trang" in r.json()["detail"]
        assert c.get("/api/me").json()["limits"]["pages_today"] == 3
        assert job(c, pdf_n(2), copies=1).status_code == 200
        assert job(a, pdf_n(9), copies=1).status_code == 200  # admin exempt
        # a job from before today's (Vietnam) midnight does not count; canceled jobs free their pages
        db.x("UPDATE jobs SET created_at=? WHERE owner=?", (time.time() - 3 * 86400, f"p:{pid}"))
        assert c.get("/api/me").json()["limits"]["pages_today"] == 0
        assert job(c, pdf_n(5), copies=1).status_code == 200
        jid = c.get("/api/jobs").json()[0]["id"]
        assert job(c, pdf_n(1), copies=1).status_code == 403
        assert c.delete(f"/api/jobs/{jid}").status_code == 200
        assert job(c, pdf_n(1), copies=1).status_code == 200
        # guests share one bucket
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        put_policy(a, guest_daily_page_limit=4)
        g1, g2 = lan(), lan()
        for g in (g1, g2):
            g.post("/api/login", json={"password": SHARE_PW})
        assert g1.get("/api/me").json()["limits"]["daily_page_limit"] == 4
        assert job(g1, pdf_n(3), copies=1).status_code == 200
        r = job(g2, pdf_n(2), copies=1)
        assert r.status_code == 403 and "còn 1 trang" in r.json()["detail"]
        assert job(g2, pdf_n(1), copies=1).status_code == 200
        assert job(c, pdf_n(1), copies=1).status_code in (200, 403)  # people are not in the guest bucket


# ---------------------------------------------------------------- pending approval
def test_pending_approval_approve_reject_cancel_sweep():
    from app import db, hub
    with admin() as a:
        c, _ = person_client(a, "Lan")
        put_policy(a, approval_over_pages=3)
        small = job(c, pdf_n(3), copies=1).json()["job"]
        assert small["status"] == "queued"
        big = job(c, pdf_n(4), copies=1).json()["job"]
        assert big["status"] == "pending_approval" and big["pages_estimate"] == 4 and big["reject_reason"] == ""
        assert job(a, pdf_n(9), copies=1).json()["job"]["status"] == "queued"  # admin exempt
        # visibility
        mine = c.get("/api/jobs?status=pending_approval").json()
        assert [j["id"] for j in mine] == [big["id"]]
        other, _ = person_client(a, "Khác")
        assert other.get("/api/jobs?status=pending_approval").json() == []
        adm = a.get("/api/jobs?status=pending_approval").json()
        assert [j["id"] for j in adm] == [big["id"]] and adm[0]["person_name"] == "Lan"
        # users cannot approve/reject; endpoints do not exist on the print channel
        for path in ("approve", "reject"):
            assert c.post(f"/api/jobs/{big['id']}/{path}").status_code == 404
        # never dispatched while pending
        assert db.q1("SELECT status FROM jobs WHERE id=?", (big["id"],))["status"] == "pending_approval"
        # agent reports cannot move a pending job
        assert hub.set_status(big["id"], "completed") is False and hub.set_status(big["id"], "printing") is False
        assert hub.set_status(big["id"], "failed") is False
        # approve
        r = a.post(f"/api/jobs/{big['id']}/approve")
        assert r.status_code == 200 and r.json()["job"]["status"] == "queued"
        assert a.post(f"/api/jobs/{big['id']}/approve").status_code == 409
        assert a.post(f"/api/jobs/{big['id']}/reject").status_code == 409  # not pending any more
        assert a.post("/api/jobs/ghost/approve").status_code == 404
        # reject with reason, file removed
        j2 = job(c, pdf_n(5), copies=1).json()["job"]
        fp = db.q1("SELECT file_path FROM jobs WHERE id=?", (j2["id"],))["file_path"]
        r = a.post(f"/api/jobs/{j2['id']}/reject", json={"reason": "Quá nhiều"})
        assert r.status_code == 200 and r.json()["job"]["status"] == "canceled" and r.json()["job"]["reject_reason"] == "Quá nhiều"
        import os
        assert not os.path.exists(fp)
        assert [x for x in c.get("/api/jobs").json() if x["id"] == j2["id"]][0]["reject_reason"] == "Quá nhiều"
        assert a.post(f"/api/jobs/{j2['id']}/approve").status_code == 409  # terminal stays terminal
        # reject without body
        j3 = job(c, pdf_n(5), copies=1).json()["job"]
        assert a.post(f"/api/jobs/{j3['id']}/reject").status_code == 200
        # user cancels own pending job; others cannot
        j4 = job(c, pdf_n(5), copies=1).json()["job"]
        assert other.delete(f"/api/jobs/{j4['id']}").status_code == 404
        assert c.delete(f"/api/jobs/{j4['id']}").status_code == 200
        assert db.q1("SELECT status FROM jobs WHERE id=?", (j4["id"],))["status"] == "canceled"
        # sweep after 24 h (even for an agent that has not reconnected since startup)
        j5 = job(c, pdf_n(5), copies=1).json()["job"]
        row = db.q1("SELECT updated_at FROM jobs WHERE id=?", (j5["id"],))
        assert hub.sweep_timeouts(row["updated_at"] + 3600) == 0
        assert db.q1("SELECT status FROM jobs WHERE id=?", (j5["id"],))["status"] == "pending_approval"
        assert hub.sweep_timeouts(row["updated_at"] + 24 * 3600 + 5) >= 1
        r5 = db.q1("SELECT status, message FROM jobs WHERE id=?", (j5["id"],))
        assert r5["status"] == "canceled" and r5["message"] == "Không được duyệt kịp"


def test_approved_job_is_dispatched_to_online_agent():
    import asyncio
    from app import hub
    sent = []

    class WS:
        async def send_json(self, f):
            sent.append(f)

    with admin() as a:
        c, _ = person_client(a)
        put_policy(a, approval_over_pages=1)
        j = job(c, pdf_n(2), copies=1).json()["job"]
        hub.conns[AG] = WS()
        assert sent == []
        assert a.post(f"/api/jobs/{j['id']}/approve").status_code == 200
        assert [f["job_id"] for f in sent] == [j["id"]]
        assert a.get("/api/jobs").json()[0]["status"] == "sent"


# ---------------------------------------------------------------- dashboard
def test_dashboard_shape_and_alerts():
    from app import db, hub, monitor
    with admin() as a:
        c, _ = person_client(a, "Lan")
        put_policy(a, approval_over_pages=2)
        job(c, pdf_n(1), copies=1)
        job(c, pdf_n(3), copies=1)  # pending
        mine = lambda: [x for x in a.get("/api/dashboard").json()["alerts"] if "v5" in x["text"]]  # noqa: E731
        d = a.get("/api/dashboard").json()
        assert set(d) == {"printers", "today", "pending_approval", "pending_pairing", "alerts", "monthly", "top_people_30d"}
        assert d["today"]["jobs"] == 2 and d["today"]["pages"] == 4 and d["today"]["failed"] == 0
        assert d["pending_approval"] == 1 and d["pending_pairing"] == 0
        assert d["top_people_30d"] == [{"name": "Lan", "pages": 4}]
        pr = [p for p in d["printers"] if p["agent_id"] == AG][0]
        assert set(pr) == {"agent_id", "agent_name", "printer_id", "name", "state", "message", "online"} and pr["online"] is False
        assert mine() == []  # agent never connected: nothing to alert about
        # offline agent > 5 min
        now = time.time()
        db.x("UPDATE agents SET last_seen=? WHERE id=?", (now - 120, AG))
        assert mine() == []
        db.x("UPDATE agents SET last_seen=? WHERE id=?", (now - 400, AG))
        al = mine()
        assert al[0]["level"] == "error" and "Nhà v5" in al[0]["text"] and al[0]["since"] == now - 400
        # online agent with a printer out of paper; offline printer only after 5 min
        hub.conns[AG] = object()
        db.x("UPDATE agents SET printers_json=? WHERE id=?", (json.dumps([
            {"id": "p1", "name": "HL", "state": "idle", "message": "media-empty-error"},
            {"id": "p2", "name": "Cũ", "state": "offline", "message": ""}]), AG))
        al = mine()
        assert len(al) == 1 and "hết giấy" in al[0]["text"] and al[0]["level"] == "error"
        monitor._since[(AG, "p2")] = ("ngoại tuyến", time.time() - 400)
        assert len(mine()) == 2
        # failed job counted
        jid = c.get("/api/jobs").json()[-1]["id"]
        hub.set_status(jid, "failed", "hết mực")
        assert a.get("/api/dashboard").json()["today"]["failed"] == 1


# ---------------------------------------------------------------- telegram
TOK = "123456789:AAH-testtesttesttesttesttest_xyz"


def test_telegram_config_masking():
    from app import db
    with admin() as a:
        assert a.get("/api/settings/telegram").json() == {"configured": False, "chat_id": "", "bot_token_hint": ""}
        assert a.put("/api/settings/telegram", json={"bot_token": "bad/../token", "chat_id": "1"}).status_code == 400
        assert a.put("/api/settings/telegram", json={"bot_token": TOK, "chat_id": "x y"}).status_code == 400
        r = a.put("/api/settings/telegram", json={"bot_token": TOK, "chat_id": "-100123"})
        assert r.status_code == 200
        for body in (r.json(), a.get("/api/settings/telegram").json()):
            assert body == {"configured": True, "chat_id": "-100123", "bot_token_hint": "123…xyz"}
            assert TOK not in json.dumps(body)
        assert TOK not in a.get("/api/settings").text
        a.put("/api/settings/telegram", json={"chat_id": "42"})  # omitted token is kept
        assert db.get_setting("telegram_bot_token") == TOK
        a.put("/api/settings/telegram", json={"bot_token": ""})
        assert a.get("/api/settings/telegram").json()["configured"] is False
        assert a.post("/api/settings/telegram/test").status_code == 400


def test_telegram_test_endpoint():
    from app import notify
    with admin() as a:
        a.put("/api/settings/telegram", json={"bot_token": TOK, "chat_id": "42"})
        assert a.post("/api/settings/telegram/test").json() == {"ok": True}
        assert notify._sent[-1] == (TOK, "42", "Print Far Home: thử thông báo ✓")


def test_telegram_error_mapping(monkeypatch):
    import httpx
    import app.notify as n
    monkeypatch.undo()  # drop the autouse fake _post (and inline submit)

    def with_resp(status, body=None, exc=None):
        def post(url, **kw):
            assert url == f"https://api.telegram.org/bot{TOK}/sendMessage" and kw["timeout"] == 10.0
            if exc:
                raise exc
            return httpx.Response(status, json=body or {}, request=httpx.Request("POST", url))
        monkeypatch.setattr(httpx, "post", post)

    with_resp(200, {"ok": True})
    n._post(TOK, "1", "hi")
    for status, body, exc, expect in ((401, {}, None, "Bot token không đúng"),
                                      (400, {"description": "Bad Request: chat not found"}, None, "chat_id"),
                                      (500, {"description": f"boom {TOK}"}, None, "500"),
                                      (0, None, httpx.ConnectTimeout("t"), "không phản hồi"),
                                      (0, None, httpx.ConnectError(f"cannot reach {TOK}"), "ConnectError")):
        with_resp(status, body, exc)
        with pytest.raises(n.SendError) as e:
            n._post(TOK, "1", "hi")
        assert expect in str(e.value) and TOK not in str(e.value)


def test_telegram_notifications_and_dedupe():
    from app import db, hub, monitor, notify
    sent = notify._sent
    with admin() as a:
        c, _ = person_client(a, "Lan")
        assert job(c).status_code == 200 and sent == []  # not configured -> silent
        a.put("/api/settings/telegram", json={"bot_token": TOK, "chat_id": "42"})
        # job failed
        j = job(c).json()["job"]
        hub.set_status(j["id"], "failed", "Hết giấy")
        assert len(sent) == 1 and "a.pdf" in sent[0][2] and "Hết giấy" in sent[0][2] and TOK not in sent[0][2]
        assert sent[0][:2] == (TOK, "42")
        # the same event again within 15 minutes is merged
        assert notify.emit("job_failed", j["id"], "dup") is False
        hub.set_status(j["id"], "failed", "again")
        assert len(sent) == 1
        # ...but is sent again after 15 minutes
        for k in list(notify._seen):
            notify._seen[k] -= 16 * 60
        db.x("UPDATE alert_dedupe SET sent_at = sent_at - ?", (16 * 60,))  # the persisted rows age too
        assert notify.emit("job_failed", j["id"], "later") is True and len(sent) == 2
        sent.clear()
        # pending approval
        put_policy(a, approval_over_pages=1)
        job(c, pdf_n(2), copies=1)
        assert len(sent) == 1 and "Lan" in sent[0][2] and "a.pdf" in sent[0][2] and "2 trang" in sent[0][2]
        sent.clear()
        # new pairing request: no code in the message
        r = a.post("/api/agent/pair", json={"hostname": "may-moi", "os": "linux", "version": "1"})
        assert r.status_code == 200 and len(sent) == 1 and "may-moi" in sent[0][2] and r.json()["code"] not in sent[0][2]
        sent.clear()
        # printer state change + recovery (via the same hook the websocket uses)
        old = json.dumps([{"id": "p1", "name": "HL", "state": "idle", "message": ""}])
        monitor.on_printers(AG, "Nhà v5", old, [{"id": "p1", "name": "HL", "state": "idle", "message": "media-empty-error"}])
        assert len(sent) == 1 and "hết giấy" in sent[0][2]
        monitor.on_printers(AG, "Nhà v5", old, [{"id": "p1", "name": "HL", "state": "idle", "message": "media-empty-error"}])
        assert len(sent) == 1  # no transition (old json already... same issue appears new) -> merged by dedupe
        monitor.on_printers(AG, "Nhà v5", json.dumps([{"id": "p1", "name": "HL", "state": "idle", "message": "media-empty-error"}]),
                            [{"id": "p1", "name": "HL", "state": "idle", "message": ""}])
        assert len(sent) == 2 and "hoạt động lại" in sent[1][2]
        sent.clear()
        # agent offline > 5 min: once per outage
        now = time.time()
        db.x("UPDATE agents SET last_seen=? WHERE id=?", (now - 100, AG))
        monitor.tick(now)
        assert sent == []
        db.x("UPDATE agents SET last_seen=? WHERE id=?", (now - 400, AG))
        monitor.tick(now)
        monitor.tick(now + 60)
        assert len(sent) == 1 and "Nhà v5" in sent[0][2]


def test_telegram_failure_never_breaks_requests(monkeypatch):
    from app import hub, notify
    with admin() as a:
        a.put("/api/settings/telegram", json={"bot_token": TOK, "chat_id": "42"})

        def boom(*a):
            raise RuntimeError(f"secret {TOK}")
        monkeypatch.setattr(notify, "_post", boom)
        c, _ = person_client(a)
        j = job(c).json()["job"]
        assert hub.set_status(j["id"], "failed", "x") is True  # delivery error is only logged


# ---------------------------------------------------------------- admin-only surface
def test_new_routes_admin_only_and_404_on_print_channel():
    from app import auth
    paths = [("get", "/api/people"), ("post", "/api/people"), ("patch", "/api/people/x"), ("delete", "/api/people/x"),
             ("post", "/api/people/x/sessions/revoke"), ("get", "/api/invites"), ("post", "/api/invites"),
             ("delete", "/api/invites/x"), ("get", "/api/dashboard"), ("post", "/api/jobs/x/approve"),
             ("post", "/api/jobs/x/reject"), ("get", "/api/settings/policy"), ("put", "/api/settings/policy"),
             ("get", "/api/settings/telegram"), ("put", "/api/settings/telegram"), ("post", "/api/settings/telegram/test")]
    for _, p in paths:
        assert auth.is_admin_path(p), p
    assert not auth.is_admin_path("/api/jobs") and not auth.is_admin_path("/api/jobs/x") and not auth.is_admin_path("/api/me")
    with admin() as a:
        c, _ = person_client(a)
        for m, p in paths:
            r = c.request(m, p, json={})
            assert r.status_code == 404, (m, p, r.status_code)
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        g = lan()
        g.post("/api/login", json={"password": SHARE_PW})
        for m, p in paths:
            assert g.request(m, p, json={}).status_code == 404, (m, p)
        anon = lan()
        for m, p in paths:
            assert anon.request(m, p, json={}).status_code == 404, (m, p)  # hidden even before auth
        # /api/jobs itself stays user-accessible
        assert c.get("/api/jobs").status_code == 200


def test_route_parity_with_new_routes():
    from . import test_v3
    test_v3.test_admin_route_parity()


def test_migration_adds_columns_to_old_db(tmp_path):
    import sqlite3
    from app import config, db
    old = config.DATA_DIR
    try:
        config.DATA_DIR = tmp_path
        config.JOBS_DIR, config.TMP_DIR, config.UPLOADS_DIR = (tmp_path / "j", tmp_path / "t", tmp_path / "u")
        c = sqlite3.connect(tmp_path / "pfh.db")
        c.executescript("CREATE TABLE jobs (id TEXT PRIMARY KEY, kind TEXT, filename TEXT, size INTEGER, agent_id TEXT, "
                        "agent_name TEXT, printer_id TEXT, options_json TEXT, status TEXT, message TEXT, created_at REAL, "
                        "updated_at REAL, file_path TEXT, pages INTEGER NOT NULL DEFAULT 1, owner TEXT NOT NULL DEFAULT '');"
                        "CREATE TABLE sessions (token_sha256 TEXT PRIMARY KEY, pw_fp TEXT NOT NULL, expires REAL NOT NULL, "
                        "role TEXT NOT NULL DEFAULT 'admin', owner TEXT NOT NULL DEFAULT '');"
                        "INSERT INTO jobs VALUES('a','file','f',1,'x','x','p','{}','completed','',1,1,NULL,3,'abc');"
                        "INSERT INTO jobs VALUES('b','file','f',1,'x','x','p','{}','completed','',1,1,NULL,1,'admin');")
        c.commit()
        c.close()
        db.init()
        cols = {r["name"] for r in db.q("PRAGMA table_info(jobs)")}
        assert {"person_name", "pages_estimate", "reject_reason"} <= cols
        assert {r["id"]: (r["person_name"], r["pages_estimate"]) for r in db.q("SELECT * FROM jobs")} == {"a": ("Khách", 3), "b": ("Quản trị", 1)}
        assert "person_id" in {r["name"] for r in db.q("PRAGMA table_info(sessions)")}
        assert db.q("SELECT * FROM people") == [] and db.q("SELECT * FROM invites") == []
    finally:
        config.DATA_DIR = old
        config.JOBS_DIR, config.TMP_DIR, config.UPLOADS_DIR = (old / "jobs", old / "tmp", old / "uploads")
        db.init()


# ---------------------------------------------------------------- security review fixes
def test_admin_token_dies_with_password_change(monkeypatch):
    from app import auth, config, devicetokens
    with admin() as a:
        tok = a.post("/api/me/tokens", json={"label": "adm"}).json()["token"]
        assert devicetokens.lookup(tok, "admin") is not None
        r = a.post("/api/share", headers={"Authorization": f"Bearer {tok}"}, files={"file": ("x.pdf", make_pdf(), "application/pdf")})
        assert r.status_code == 200
        h = r.json()["open_url"].rsplit("/s/", 1)[1]
        monkeypatch.setattr(config, "APP_PASSWORD", "another-password-456")
        assert devicetokens.lookup(tok, "admin") is None
        # a handoff minted before the change still cannot be used to get an admin session after it
        g = tail(app=admin_app).get(f"/s/{h}", follow_redirects=False)
        assert g.status_code == 303 and g.headers["location"] == "/#/print?share_error=expired"
        assert "set-cookie" not in g.headers
        monkeypatch.setattr(config, "APP_PASSWORD", ADMIN_PW)
        assert devicetokens.lookup(tok, "admin") is not None
        # legacy row without a fingerprint is rejected
        from app import db
        db.x("UPDATE device_tokens SET pw_fp=NULL")
        assert devicetokens.lookup(tok, "admin") is None
        assert auth  # noqa


def test_handoff_and_invite_do_not_replace_other_session():
    from app import auth
    with admin() as a:
        c1, _ = person_client(a, "An")
        inv1, inv2 = invite(a, "An2"), invite(a, "Binh")
        # invite for Binh opened in An's browser: blocked, An stays logged in
        before = c1.cookies.get(auth.USER_COOKIE)
        r = redeem(c1, inv2["url"])
        assert r.status_code == 303 and r.headers["location"] == "/#/print?switch=blocked"
        assert c1.cookies.get(auth.USER_COOKIE) == before and c1.get("/api/me").json()["person"]["name"] == "An"
        # handoff of Binh's token in An's browser: consumed, no switch
        c2, _ = person_client(a, "Chi")
        tok = c2.post("/api/me/tokens", json={"label": "ip"}).json()["token"]
        s = lan().post("/api/share", headers={"Authorization": f"Bearer {tok}"}, files={"file": ("a.pdf", make_pdf(), "application/pdf")}).json()
        h = s["open_url"].rsplit("/s/", 1)[1]
        g = c1.get(f"/s/{h}", follow_redirects=False)
        assert g.status_code == 303 and g.headers["location"] == "/#/print?switch=blocked"
        assert c1.get("/api/me").json()["person"]["name"] == "An"
        assert c1.get(f"/api/uploads/{s['upload']['id']}").status_code == 404
        # not consumed: still opens in a browser without a session (private tab / after signing out)
        assert lan().get(f"/s/{h}", follow_redirects=False).headers["location"] == f"/#/print?upload={s['upload']['id']}"
        # same owner re-using own link keeps working
        s2 = lan().post("/api/share", headers={"Authorization": f"Bearer {tok}"}, files={"file": ("a.pdf", make_pdf(), "application/pdf")}).json()
        g2 = c2.get("/s/" + s2["open_url"].rsplit("/s/", 1)[1], follow_redirects=False)
        assert g2.headers["location"] == f"/#/print?upload={s2['upload']['id']}"
        assert redeem(c2, inv1["url"]).headers["location"] == "/#/print?switch=blocked"  # An's link in Chi's browser


def test_pairing_alert_sanitizes_hostname(monkeypatch):
    from app import notify, pairing
    msgs = []
    monkeypatch.setattr(notify, "emit", lambda kind, key, text, path="": kind == "pairing" and msgs.append(text))
    monkeypatch.setattr(pairing, "create", lambda *a, **k: {"pair_id": "p1", "code": "123456"})
    with admin() as a:
        a.post("/api/agent/pair", json={"hostname": "x\"> <a href=evil>Bấm vào đây\n" + "y" * 80, "os": "linux", "version": "1"})
        a.post("/api/agent/pair", json={"hostname": "Ấ ẩ", "os": "linux", "version": "1"})
        a.post("/api/agent/pair", json={"hostname": "may-moi.local", "os": "linux", "version": "1"})
    import re
    m = re.search(r'máy "([^"]*)" \(', msgs[0])
    assert m and re.fullmatch(r"[A-Za-z0-9._-]{1,40}", m.group(1)) and m.group(1).startswith("xahrefevil")
    assert 'máy "không rõ"' in msgs[1]
    assert 'máy "may-moi.local"' in msgs[2]


def test_invite_get_is_side_effect_free_and_post_consumes():
    from app import db
    with admin() as a:
        inv = invite(a, "Lan", max_uses=2)
        tok = inv["url"].split("/i/")[-1]
        c = lan()
        for _ in range(3):  # a chat link preview must not burn the invite
            g = c.get(f"/i/{tok}", follow_redirects=False)
            assert g.status_code == 303 and g.headers["location"] == f"/#/invite?t={tok}"
            assert g.headers["cache-control"] == "no-store" and g.headers["referrer-policy"] == "no-referrer"
        assert "set-cookie" not in g.headers
        assert db.q1("SELECT uses FROM invites")["uses"] == 0
        assert c.get("/api/me").status_code == 401
        pk = c.post("/api/invites/peek", json={"token": tok})
        assert pk.status_code == 200 and pk.json() == {"name": "Lan"} and pk.headers["cache-control"] == "no-store"
        assert db.q1("SELECT uses FROM invites")["uses"] == 0
        r = c.post("/api/invites/redeem", json={"token": tok})
        assert r.status_code == 200 and r.headers["referrer-policy"] == "no-referrer"
        assert c.get("/api/me").json()["person"]["name"] == "Lan"
        assert db.q1("SELECT uses FROM invites")["uses"] == 1
        c2 = lan()
        assert c2.post("/api/invites/redeem", json={"token": tok}).status_code == 200
        c3 = lan()  # max_uses=2 reached
        assert c3.post("/api/invites/redeem", json={"token": tok}).status_code == 404
        assert c3.post("/api/invites/peek", json={"token": tok}).status_code == 404
        assert c3.get(f"/i/{tok}", follow_redirects=False).headers["location"] == "/#/login?invite=invalid"
        assert db.q1("SELECT uses FROM invites")["uses"] == 2


def test_invite_redeem_conflict_does_not_consume_and_not_on_admin():
    from app import db
    with admin() as a:
        c1, _ = person_client(a, "An")
        inv = invite(a, "Binh")
        tok = inv["url"].split("/i/")[-1]
        r = c1.post("/api/invites/redeem", json={"token": tok})
        assert r.status_code == 409 and "riêng tư" in r.json()["detail"]
        assert db.q1("SELECT uses FROM invites WHERE id=?", (inv["invite"]["id"],))["uses"] == 0
        assert a.post("/api/invites/redeem", json={"token": tok}).status_code == 404  # admin channel
        assert admin_path_ok("/api/invites/redeem") is False and admin_path_ok("/api/invites") is True


def admin_path_ok(path):
    from app import auth
    return auth.is_admin_path(path)


def test_set_status_keeps_file_unless_transition_happened_and_pending_file_refused(tmp_path):
    from app import db, hub
    from app.main import public_app
    f = tmp_path / "j.pdf"
    f.write_bytes(b"%PDF-1.4 x")
    db.upsert_agent("v5file", "F", "tok-v5file")
    now = time.time()
    for jid, st in (("jdone", "completed"), ("jpend", "pending_approval")):
        db.x("DELETE FROM jobs WHERE id=?", (jid,))
        db.x("INSERT INTO jobs(id,kind,filename,size,agent_id,printer_id,options_json,status,created_at,updated_at,file_path) "
             "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (jid, "file", "a.pdf", 1, "v5file", "p1", "{}", st, now, now, str(f)))
    try:
        # a terminal job cannot transition again -> its file is not touched
        assert hub.set_status("jdone", "failed", "late") is False
        assert f.exists()
        # an agent must not fetch the file of a job still awaiting approval
        c = TestClient(public_app, base_url="http://192.168.1.2", client=("192.168.1.2", 5))
        h = {"Authorization": "Bearer tok-v5file"}
        assert c.get("/api/agent/jobs/jpend/file", headers=h).status_code == 404
        assert c.get("/api/agent/jobs/jdone/file", headers=h).status_code == 200
        db.x("UPDATE jobs SET status='queued' WHERE id='jpend'")
        assert c.get("/api/agent/jobs/jpend/file", headers=h).status_code == 200
        assert hub.set_status("jpend", "failed", "x") is True
        assert f.exists()  # failed keeps the file for admin retry (v8)
    finally:
        db.x("DELETE FROM jobs WHERE id IN ('jdone','jpend')")
        db.x("DELETE FROM agents WHERE id='v5file'")


def test_csrf_guard_and_frame_headers(tmp_path, monkeypatch):
    from app import config
    from app.upload_guard import csrf_blocked
    H = lambda **kw: [(k.replace("_", "-").encode(), v.encode()) for k, v in kw.items()]  # noqa: E731
    assert csrf_blocked("POST", "/api/jobs", H(sec_fetch_site="cross-site", host="a.com"))
    assert csrf_blocked("POST", "/api/jobs", H(sec_fetch_site="same-site", host="a.com"))
    assert not csrf_blocked("POST", "/api/jobs", H(sec_fetch_site="same-origin", host="a.com"))
    assert not csrf_blocked("POST", "/api/jobs", H(sec_fetch_site="none"))
    assert csrf_blocked("DELETE", "/api/jobs/x", H(origin="https://evil.com", host="a.com"))
    assert not csrf_blocked("POST", "/api/jobs", H(origin="https://a.com", host="a.com"))
    assert csrf_blocked("POST", "/api/jobs", H(origin="null", host="a.com"))
    assert not csrf_blocked("GET", "/api/jobs", H(sec_fetch_site="cross-site"))
    assert not csrf_blocked("POST", "/api/share", H(sec_fetch_site="cross-site", authorization="Bearer pfh_x"))
    assert not csrf_blocked("POST", "/api/agent/pair", H(sec_fetch_site="cross-site"))
    assert not csrf_blocked("POST", "/api/login", H())  # non-browser clients send neither header
    with admin() as a:
        r = a.post("/api/logout", headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403
        r = a.post("/api/logout", headers={"Sec-Fetch-Site": "same-origin", "Origin": str(a.base_url).rstrip("/")})
        assert r.status_code == 200
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>")
    monkeypatch.setattr(config, "WEB_DIST", dist)
    r = lan().get("/")
    assert r.headers["content-security-policy"] == "frame-ancestors 'none'" and r.headers["x-frame-options"] == "DENY"


def test_guest_own_token_handoff_in_own_browser():
    from .test_v3 import SHARE_PW
    with admin() as a, lan() as u:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        assert u.post("/api/login", json={"password": SHARE_PW}).status_code == 200
        tok = u.post("/api/me/tokens", json={"label": "ip"}).json()["token"]
        s = lan().post("/api/share", headers={"Authorization": f"Bearer {tok}"},
                       files={"file": ("a.pdf", make_pdf(), "application/pdf")}).json()
        g = u.get("/s/" + s["open_url"].rsplit("/s/", 1)[1], follow_redirects=False)
        assert g.headers["location"] == f"/#/print?upload={s['upload']['id']}"
        assert u.get(f"/api/uploads/{s['upload']['id']}").status_code == 200


def test_csrf_accepts_public_url_host(monkeypatch):
    from app import config
    from app.upload_guard import csrf_blocked
    H = lambda **kw: [(k.replace("_", "-").encode(), v.encode()) for k, v in kw.items()]  # noqa: E731
    hdr = H(origin="https://print.example.com", host="127.0.0.1:8080")
    monkeypatch.setattr(config, "PUBLIC_URL", "")
    assert csrf_blocked("POST", "/api/jobs", hdr)
    monkeypatch.setattr(config, "PUBLIC_URL", "https://print.example.com")
    assert not csrf_blocked("POST", "/api/jobs", hdr)


def test_secret_key_persisted(tmp_path, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    k1 = config._persisted_secret()
    assert len(k1) == 64 and config._persisted_secret() == k1
    assert (tmp_path / "secret_key").stat().st_mode & 0o777 == 0o600
