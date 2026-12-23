"""PR #3 review fixes: log hygiene, audit growth, backup signing/validation, Telegram idempotency and offsets."""
import json
import logging
import math

import httpx
import pytest

from .test_flow import make_pdf  # noqa: F401  (sets env first)
from .test_v3 import ADMIN_PW, SHARE_PW, lan, tail  # noqa: F401
from .test_v5 import AG, TOK, admin, clean, invite, job, person_client, put_policy, redeem  # noqa: F401
from .test_v6 import CHAT, FakeWS, TG, cb, feed, link, msg, run, tg, upload_via_bot  # noqa: F401

from app import devicetokens, notify

ORIG_POST = notify._post  # the autouse fixture of test_v5 replaces notify._post with a stub


# ---------------------------------------------------------------- F2: token never reaches the logs
def test_bot_token_never_logged(tg, caplog, monkeypatch):
    from app import db, telegram_bot
    secret = TOK.split(":")[1]
    assert logging.getLogger("httpx").level >= logging.WARNING and logging.getLogger("httpcore").level >= logging.WARNING
    real_post = httpx.post

    def mock_post(url, **kw):
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": True}))) as c:
            return c.post(url, json=kw.get("json"), timeout=kw.get("timeout"), follow_redirects=False)
    monkeypatch.setattr(httpx, "post", mock_post)
    db.set_setting("telegram_chat_id", "42")
    with admin() as a:
        link(a, tg)
    with caplog.at_level(logging.DEBUG):
        tg.updates = [{**msg("hi"), "update_id": 5}]
        run(telegram_bot.poll_once(TOK, None))
        feed(msg(document={"file_id": "F", "file_name": "a.pdf"}))  # getFile + download
        ORIG_POST(TOK, "42", "hello")
        notify.send_now("hello")
    assert tg.sent("getFile")
    assert TOK not in caplog.text and secret not in caplog.text
    monkeypatch.setattr(httpx, "post", real_post)


# ---------------------------------------------------------------- F4/F12: token churn, audit growth, callback rate
def test_token_endpoints_rate_limited_and_user_tokens_not_audited(tg):
    from app import audit, db
    devicetokens.reset_rate()
    db.x("DELETE FROM audit")
    with admin() as a:
        for _ in range(devicetokens.RATE_MAX):
            r = a.post("/api/me/tokens", json={"label": "t"})
            assert r.status_code == 200, r.text
            assert a.delete(f"/api/me/tokens/{r.json()['id']}").status_code == 200
        assert a.post("/api/me/tokens", json={"label": "t"}).status_code == 429
        assert a.delete("/api/me/tokens/nope").status_code == 429
        assert {x["action"] for x in audit.listing(500)} - {"login"} == {"token_create", "token_revoke"}  # admin churn still audited
        devicetokens.reset_rate()
        db.x("DELETE FROM audit")
        pc, _ = person_client(a, "Lan")
        t = pc.post("/api/me/tokens", json={"label": "ip"}).json()
        assert pc.delete(f"/api/me/tokens/{t['id']}").status_code == 200
        assert not [x for x in audit.listing(500) if x["action"].startswith("token_")]
    devicetokens.reset_rate()


def test_audit_purge_keeps_newest_rows(monkeypatch):
    from app import audit, db
    db.x("DELETE FROM audit")
    monkeypatch.setattr(audit, "MAX_ROWS", 5)
    for i in range(12):
        audit.log("admin", "x", str(i))
    audit.purge()
    rows = audit.listing(100)
    assert [r["target"] for r in rows] == [str(i) for i in range(11, 6, -1)]
    db.x("DELETE FROM audit")


def test_telegram_preview_callbacks_rate_limited(tg):
    from app import db
    with admin() as a:
        link(a, tg)
        uid = upload_via_bot(tg)
        devicetokens.reset_rate()
        for _ in range(devicetokens.RATE_MAX):
            feed(cb(f"n:{uid}"))
            assert "/s/" in tg.last_text()
        feed(cb(f"n:{uid}"))
        assert "quá nhanh" in tg.last_text()
        feed(cb(f"v:{uid}"))
        assert "quá nhanh" in tg.last_text()
    devicetokens.reset_rate()


# ---------------------------------------------------------------- F7: offset + idempotent print
def test_double_print_callback_makes_one_job(tg):
    from app import db
    with admin() as a:
        link(a, tg)
        uid = upload_via_bot(tg)
        feed(cb(f"p:{uid}"))
        feed(cb(f"p:{uid}"))
        assert db.q1("SELECT COUNT(*) n FROM jobs")["n"] == 1
        assert "đã được gửi in" in tg.last_text()


def test_failed_print_can_be_retried(tg):
    from app import db
    with admin() as a:
        link(a, tg)
        uid = upload_via_bot(tg)
        put_policy(a, max_pages_per_job=1)
        db.x("UPDATE uploads SET pages=5 WHERE id=?", (uid,))
        feed(cb(f"p:{uid}"))
        assert db.q1("SELECT COUNT(*) n FROM jobs")["n"] == 0
        assert db.q1("SELECT 1 FROM telegram_printed WHERE upload_id=?", (uid,)) is None  # claim released on failure


def test_offset_persisted_before_handling_and_loaded(tg, monkeypatch):
    from app import db, telegram_bot
    seen = []

    async def handle(u):
        seen.append(db.get_setting("telegram_offset"))
        raise RuntimeError("boom")
    monkeypatch.setattr(telegram_bot, "handle_update", handle)
    tg.updates = [{"update_id": 40}, {"update_id": 41}]
    assert run(telegram_bot.poll_once(TOK, None)) == 42
    assert [s.split(":")[1] for s in seen] == ["41", "42"]  # already stored when the handler ran
    assert telegram_bot.load_offset(TOK) == 42
    assert telegram_bot.load_offset("999:" + "x" * 20) is None  # another bot: start fresh
    assert TOK not in db.get_setting("telegram_offset")
    db.del_setting("telegram_offset")


def test_run_resumes_from_stored_offset(tg, monkeypatch):
    import asyncio
    from app import db, telegram_bot
    monkeypatch.setattr(telegram_bot, "POLL_TIMEOUT", 0)
    monkeypatch.setattr(telegram_bot, "MIN_ROUND", 0.01)
    telegram_bot.save_offset(TOK, 77)

    async def go():
        telegram_bot.start()
        await asyncio.sleep(0.15)
        await telegram_bot.stop()
    run(go())
    assert tg.sent("getUpdates")[0]["offset"] == 77
    db.del_setting("telegram_offset")


# ---------------------------------------------------------------- F6/F8: backup signing and validation
def _backup(a, secrets=0):
    return a.get(f"/api/backup?secrets={secrets}").json()


def test_backup_is_signed_and_foreign_needs_flag(tg):
    from app import backup
    with admin() as a:
        data = _backup(a)
        assert data["sig"] and backup.is_ours(json.loads(json.dumps(data)))
        assert a.post("/api/backup/restore", json={"confirm": True, "data": data}).status_code == 200
        for bad in ({k: v for k, v in data.items() if k != "sig"}, {**data, "sig": "0" * 64},
                    {**data, "people": [{"id": "x1", "name": "Edited"}]}):
            r = a.post("/api/backup/restore", json={"confirm": True, "data": bad})
            assert r.status_code == 400 and "không phải do hub này tạo" in r.text
            assert a.post("/api/backup/restore", json={"confirm": True, "data": bad, "accept_foreign": "yes"}).status_code == 400
            dry = a.post("/api/backup/restore", json={"confirm": True, "data": bad, "dry_run": True}).json()
            assert dry["foreign"] is True and dry["dry_run"] is True
        r = a.post("/api/backup/restore", json={"confirm": True, "data": {**data, "people": [{"id": "x1", "name": "Edited"}]},
                                                "accept_foreign": True})
        assert r.status_code == 200 and r.json()["foreign"] is True
        assert [p["name"] for p in a.get("/api/people").json()] == ["Edited"]


def test_restore_dry_run_changes_nothing_and_lists_notable(tg):
    from app import db
    with admin() as a:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        a.put("/api/settings/telegram", json={"bot_token": TOK, "chat_id": "42"})
        data = _backup(a, 1)
        a.put("/api/settings/share-password", json={"password": SHARE_PW + "zz"})
        a.put("/api/settings/telegram", json={"bot_token": "987654321:BBBtesttesttesttest", "chat_id": "42"})
        data = {**data, "agents": data["agents"] + [{"id": "newag", "name": "Máy lạ", "token_sha256": "a" * 64}]}
        pid = a.post("/api/people", json={"name": "Keep"}).json()["id"]
        data["people"] = [{"id": "p9", "name": "Z"}]
        data["telegram_links"] = [{"chat_id": 99, "person_id": "p9", "created_at": 1}]
        before = (db.get_setting("share_password"), len(db.q("SELECT * FROM agents")))
        r = a.post("/api/backup/restore", json={"confirm": True, "data": data, "dry_run": True})
        assert r.status_code == 200, r.text
        j = r.json()
        text = " ".join(j["notable"])
        assert j["dry_run"] and j["foreign"] and "Mật khẩu chia sẻ" in text and "Bot token" in text
        assert "Máy lạ" in text and "liên kết Telegram mới" in text and j["new_agents"] == 1
        assert (db.get_setting("share_password"), len(db.q("SELECT * FROM agents"))) == before
        assert [p["name"] for p in a.get("/api/people").json()] == ["Keep"] and pid


def test_restore_settings_allowlist_and_values(tg):
    from app import db
    with admin() as a:
        data = _backup(a)
        ok = {**data, "settings": {"evil_key": "1", "setup_done": "1", "telegram_offset": "abc:1"}}
        r = a.post("/api/backup/restore", json={"confirm": True, "data": ok, "accept_foreign": True})
        assert r.status_code == 200 and r.json()["ignored_settings"] == ["evil_key", "telegram_offset"]
        assert db.get_setting("evil_key") is None and db.get_setting("setup_done") == "1"
        for k, v in (("shortcut_url", "http://evil.example/x"), ("shortcut_link_url", "http://evil.example/x"), ("telegram_bot_token", "nope"), ("setup_done", "2"),
                     ("share_password", "plain"), ("agent_auto_update", "maybe"), ("telegram_chat_id", "x y")):
            r = a.post("/api/backup/restore", json={"confirm": True, "data": {**data, "settings": {k: v}}, "accept_foreign": True})
            assert r.status_code == 400, k
        db.del_setting("setup_done")


def test_restore_keeps_offset_setting(tg):
    from app import db, telegram_bot
    with admin() as a:
        telegram_bot.save_offset(TOK, 12)
        assert "telegram_offset" not in _backup(a)["settings"]
        assert a.post("/api/backup/restore", json={"confirm": True, "data": _backup(a)}).status_code == 200
        assert telegram_bot.load_offset(TOK) == 12
        db.del_setting("telegram_offset")


def test_restore_policy_validated(tg):
    with admin() as a:
        data = _backup(a)
        for pol in ({"max_copies": 500}, {"max_copies": "x"}, {"allowed_hours": {"start": "99:00", "end": "10:00"}}, [1]):
            r = a.post("/api/backup/restore", json={"confirm": True, "data": {**data, "policy": pol}, "accept_foreign": True})
            assert r.status_code == 400, pol
            r = a.post("/api/backup/restore", json={"confirm": True, "data": {**data, "settings": {"policy": json.dumps(pol)}},
                                                    "accept_foreign": True})
            assert r.status_code == 400, pol
        r = a.post("/api/backup/restore", json={"confirm": True, "data": {**data, "policy": {"max_copies": 3, "junk": 1}}, "accept_foreign": True})
        assert r.status_code == 200 and a.get("/api/settings/policy").json()["max_copies"] == 3


def _post_raw(a, body: bytes):
    return a.post("/api/backup/restore", content=body, headers={"content-type": "application/json"})


def test_restore_rejects_non_finite_and_out_of_range(tg):
    with admin() as a:
        data = _backup(a)
        base = {"confirm": True, "accept_foreign": True}
        inv = {"id": "i1", "token_sha256": "t" * 64, "name": "x"}
        people = [{"id": "p1", "name": "A"}]
        cases = [
            {"people": [{**people[0], "last_seen": -1}]},
            {"people": [{**people[0], "daily_page_limit": 1.5}]},
            {"people": [{**people[0], "daily_page_limit": 10 ** 9}]},
            {"invites": [{**inv, "max_uses": 10001}]},
            {"invites": [{**inv, "max_uses": 2, "uses": 3}]},
            {"invites": [{**inv, "max_uses": -1}]},
            {"people": people, "telegram_links": [{"chat_id": 2 ** 63, "person_id": "p1"}]},
            {"people": people, "telegram_links": [{"chat_id": -2 ** 63 - 1, "person_id": "p1"}]},
            {"people": people, "telegram_links": [{"chat_id": 1.5, "person_id": "p1"}]},
        ]
        for c in cases:
            r = a.post("/api/backup/restore", json={**base, "data": {**data, **c}})
            assert r.status_code == 400, c
        for tok in (b"Infinity", b"-Infinity", b"NaN"):
            body = b'{"confirm": true, "accept_foreign": true, "data": {"version": 1, "people": [{"id":"p","name":"n","daily_page_limit": ' + tok + b'}]}}'
            assert _post_raw(a, body).status_code == 400
        for field in (b"daily_page_limit", b"last_seen", b"created_at"):
            body = b'{"confirm": true, "accept_foreign": true, "data": {"version": 1, "people": [{"id":"p","name":"n","' + field + b'": 1e999}]}}'
            assert _post_raw(a, body).status_code == 400, field
        ok = {**data, "people": people, "telegram_links": [{"chat_id": 2 ** 63 - 1, "person_id": "p1"}],
              "invites": [{**inv, "max_uses": 10000, "uses": 10000}]}
        assert a.post("/api/backup/restore", json={**base, "data": ok}).status_code == 200


# ---------------------------------------------------------------- F10: more audit coverage
def test_audit_backup_download_and_agent_update_actions(tg):
    from app import agentupdate, audit, db
    db.x("DELETE FROM audit")
    with admin() as a:
        a.get("/api/backup?secrets=0")
        a.get("/api/backup?secrets=1")
        a.put("/api/settings/agent-auto-update", json={"enabled": False})
        rows = audit.listing(100)
        dl = [r for r in rows if r["action"] == "backup_download"]
        assert [r["detail"] for r in dl] == ["có bí mật", "không có bí mật"]
        assert any(r["action"] == "agent_auto_update" and r["detail"] == "tắt" for r in rows)
        a.put("/api/settings/agent-auto-update", json={"enabled": True})
        a.put("/api/settings/shortcut-url", json={"url": "https://www.icloud.com/shortcuts/abcdef1234"})
        a.put("/api/settings/shortcut-url", json={"url": ""})
        a.post("/api/setup/done")
        acts = {r["action"] for r in audit.listing(100)}
        assert {"shortcut_url_set", "shortcut_url_clear", "setup_done"} <= acts
    db.del_setting("setup_done")
    db.del_setting(agentupdate.SETTING)


def test_signature_survives_browser_round_trip_and_flags_invites_policy_age(tg):
    from app import backup
    with admin() as a:
        data = _backup(a)
        data["created_at"] = 1700000000.0
        data["sig"] = backup.sign(data)
        js_like = json.loads(json.dumps(data).replace("1700000000.0", "1700000000"))  # what JSON.stringify sends
        assert backup.is_ours(js_like)
        dry = a.post("/api/backup/restore", json={"confirm": True, "data": js_like, "dry_run": True}).json()
        assert dry["foreign"] is False and any("đã cũ" in n for n in dry["notable"])
        fresh = _backup(a)
        evil = {**fresh, "invites": [{"id": "inv9", "token_sha256": "b" * 64, "name": "Lạ", "max_uses": 5, "uses": 0}],
                "policy": {**fresh["policy"], "approval_over_pages": 9999}}
        dry = a.post("/api/backup/restore", json={"confirm": True, "data": evil, "dry_run": True}).json()
        assert "notable" in dry, dry
        assert any("Link mời mới" in n for n in dry["notable"])
        assert any("Chính sách in" in n for n in dry["notable"])


def test_share_password_hash_is_a_secret(tg):
    from app import backup  # noqa: F401
    with admin() as a:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        assert "share_password" not in _backup(a, 0)["settings"]
        assert "share_password" in _backup(a, 1)["settings"]
