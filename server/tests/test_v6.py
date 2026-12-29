"""CONTRACT-v6 parts A (Telegram bot) and B (audit log, backup/restore). Telegram HTTP is always mocked."""
import asyncio
import json
import time

import httpx
import pytest

from .test_flow import make_pdf  # noqa: F401  (sets env first)
from .test_v3 import ADMIN_PW, SHARE_PW, lan, tail  # noqa: F401
from .test_v5 import AG, TOK, admin, clean, invite, job, person_client, put_policy, redeem  # noqa: F401
from .test_v5 import pdf_n

CHAT = 555001


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, m):
        self.sent.append(m)

    async def close(self, code=1000):
        pass


class TG:
    """Mock of api.telegram.org: records Bot API calls, serves files, scripted getUpdates."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.files = {"docs/f.pdf": make_pdf()}
        self.updates: list[dict] = []
        self.file_path = "docs/f.pdf"
        self.get_file_status = 200

    def handler(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        assert url.startswith("https://api.telegram.org/")
        if "/file/bot" in url:
            assert f"/file/bot{TOK}/" in url
            data = self.files.get(url.split(f"/file/bot{TOK}/")[1])
            return httpx.Response(200 if data is not None else 404, content=data or b"")
        method = url.split(f"/bot{TOK}/")[1]
        body = json.loads(req.content or b"{}")
        self.calls.append((method, body))
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "pfh_bot"}})
        if method == "getFile":
            if self.get_file_status != 200:
                return httpx.Response(self.get_file_status, json={"ok": False})
            return httpx.Response(200, json={"ok": True, "result": {"file_path": self.file_path}})
        if method == "getUpdates":
            ups, self.updates = self.updates, []
            return httpx.Response(200, json={"ok": True, "result": ups})
        return httpx.Response(200, json={"ok": True, "result": True})

    def sent(self, method="sendMessage"):
        return [b for m, b in self.calls if m == method]

    def last_text(self):
        return self.sent()[-1]["text"]


@pytest.fixture
def tg(monkeypatch):
    from app import db, hub, telegram_bot
    t = TG()
    monkeypatch.setattr(telegram_bot, "make_client", lambda timeout=15.0: httpx.AsyncClient(
        transport=httpx.MockTransport(t.handler), timeout=timeout))
    db.set_setting("telegram_bot_token", TOK)
    for tb in ("telegram_links", "telegram_jobs", "audit"):
        db.x(f"DELETE FROM {tb}")
    ws = FakeWS()
    hub.conns[AG] = ws
    t.ws = ws
    yield t
    hub.conns.pop(AG, None)
    for tb in ("telegram_links", "telegram_jobs", "audit"):
        db.x(f"DELETE FROM {tb}")
    db.del_setting("telegram_bot_token")


def msg(text=None, chat=CHAT, **kw):
    m = {"message_id": 1, "chat": {"id": chat, "type": "private"}, **kw}
    if text is not None:
        m["text"] = text
    return {"update_id": 1, "message": m}


def cb(data, chat=CHAT):
    return {"update_id": 2, "callback_query": {"id": "cbq", "data": data,
                                                 "message": {"message_id": 9, "chat": {"id": chat, "type": "private"}}}}


def run(coro):
    return asyncio.run(coro)


def feed(*updates):
    from app import telegram_bot
    async def go():
        for u in updates:
            await telegram_bot.handle_update(u)
    run(go())


def link(a, tg, name="An"):
    c, _ = person_client(a, name)
    r = c.post("/api/me/telegram-link")
    assert r.status_code == 200, r.text
    code = r.json()["url"].split("start=")[1]
    feed(msg(f"/start {code}"))
    return c, code


def buttons(tg):
    kb = tg.sent()[-1].get("reply_markup", {}).get("inline_keyboard", [])
    return [b for row in kb for b in row]


# ---------------------------------------------------------------- A: linking
def test_link_code_start_unlink(tg):
    from app import db
    with admin() as a:
        c, _ = person_client(a, "An")
        r = c.post("/api/me/telegram-link")
        assert r.status_code == 200 and r.json()["expires_in"] == 600
        url = r.json()["url"]
        assert url.startswith("https://t.me/pfh_bot?start=")
        code = url.split("start=")[1]
        assert c.get("/api/me").json()["telegram_bot"] is True and c.get("/api/me").json()["telegram_linked"] is False
        feed(msg("/start wrongcode"))
        assert "không đúng" in tg.last_text() and db.q("SELECT * FROM telegram_links") == []
        feed(msg(f"/start {code}"))
        assert tg.last_text().startswith("Đã kết nối với An")
        assert [dict(x)["chat_id"] for x in db.q("SELECT chat_id FROM telegram_links")] == [CHAT]
        feed(msg(f"/start {code}", chat=777))  # single use
        assert "không đúng" in tg.last_text() and len(db.q("SELECT * FROM telegram_links")) == 1
        assert c.get("/api/me").json()["telegram_linked"] is True
        people = a.get("/api/people").json()
        assert people[0]["telegram"] is True
        # admin unlinks
        assert a.delete(f"/api/people/{people[0]['id']}/telegram").json() == {"ok": True}
        assert a.get("/api/people").json()[0]["telegram"] is False
        assert a.delete("/api/people/nope/telegram").status_code == 404
        # relink, then the user unlinks himself
        code2 = c.post("/api/me/telegram-link").json()["url"].split("start=")[1]
        feed(msg(f"/start {code2}"))
        assert c.delete("/api/me/telegram").json() == {"ok": True}
        assert db.q("SELECT * FROM telegram_links") == []
        # /stop from the bot side
        code3 = c.post("/api/me/telegram-link").json()["url"].split("start=")[1]
        feed(msg(f"/start {code3}"), msg("/stop"))
        assert db.q("SELECT * FROM telegram_links") == [] and "gỡ kết nối" in tg.last_text()


def test_link_requires_named_person_and_bot(tg):
    from app import db
    with admin() as a:
        assert a.post("/api/me/telegram-link").status_code == 403  # admin has no person
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        g = lan()
        g.post("/api/login", json={"password": SHARE_PW})
        assert g.post("/api/me/telegram-link").status_code == 403
        assert g.delete("/api/me/telegram").status_code == 403
        c, _ = person_client(a, "Bo")
        db.del_setting("telegram_bot_token")
        assert c.post("/api/me/telegram-link").status_code == 409
        assert c.get("/api/me").json()["telegram_bot"] is False


def test_deleting_person_drops_link(tg):
    from app import db
    with admin() as a:
        link(a, tg)
        pid = a.get("/api/people").json()[0]["id"]
        a.delete(f"/api/people/{pid}")
        assert db.q("SELECT * FROM telegram_links") == []


def test_unlinked_chat_gets_instructions(tg):
    feed(msg("hello"), msg(document={"file_id": "x", "file_name": "a.pdf"}), cb("p:abc"))
    texts = [b["text"] for b in tg.sent()]
    assert len(texts) == 3 and all("chưa được kết nối" in t and "link mời" in t for t in texts)
    assert not any(m == "getFile" for m, _ in tg.calls)


def test_group_chats_ignored(tg):
    feed({"update_id": 1, "message": {"chat": {"id": -5, "type": "group"}, "text": "/start abc"}})
    assert tg.calls == []


# ---------------------------------------------------------------- A: receiving files
def test_document_ingest_offers_buttons(tg):
    from app import db
    with admin() as a:
        c, _ = link(a, tg)
        tg.calls.clear()
        feed(msg(document={"file_id": "F1", "file_name": "bai.pdf", "file_size": 1000}))
        assert ("getFile", {"file_id": "F1"}) in tg.calls
        assert '"bai.pdf": 1 trang' in tg.last_text()
        b = buttons(tg)
        texts = [x["text"] for x in b]
        assert texts[:2] == ["In ngay", "Xem trước & tuỳ chọn"] and "Lấy link mới" in texts
        prev = next(x for x in b if x["text"].startswith("Xem trước"))
        assert prev["url"].startswith("https://print.example.com/s/")
        up = db.q1("SELECT * FROM uploads")
        pid = a.get("/api/people").json()[0]["id"]
        assert up["owner"] == f"p:{pid}" and b[0]["callback_data"] == f"p:{up['id']}"
        # handoff opens a session for the same person
        c2 = lan()
        r = c2.get("/s/" + prev["url"].split("/s/")[1], follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/#/print?upload={up['id']}"
        assert c2.get("/api/me").json()["person"]["id"] == pid


def test_photo_picks_largest_and_names_jpg(tg, monkeypatch):
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (80, 60), "white").save(buf, "JPEG")
    tg.files["photos/p.jpg"] = buf.getvalue()
    tg.file_path = "photos/p.jpg"
    with admin() as a:
        link(a, tg)
        tg.calls.clear()
        feed(msg(photo=[{"file_id": "small", "file_size": 10, "width": 10, "height": 10},
                        {"file_id": "big", "file_size": 5000, "width": 800, "height": 600},
                        {"file_id": "mid", "file_size": 900, "width": 200, "height": 100}]))
        assert ("getFile", {"file_id": "big"}) in tg.calls
        assert '"photo.jpg": 1 trang' in tg.last_text()


def test_too_big_and_download_errors(tg):
    from app import db
    with admin() as a:
        link(a, tg)
        feed(msg(document={"file_id": "F", "file_name": "huge.pdf", "file_size": 21 * 1024 * 1024}))
        assert "20 MB" in tg.last_text()
        assert not any(m == "getFile" for m, _ in tg.calls)
        tg.get_file_status = 400  # Bot API: file is too big
        feed(msg(document={"file_id": "F", "file_name": "x.pdf"}))
        assert "20 MB" in tg.last_text()
        tg.get_file_status = 200
        tg.file_path = "docs/missing.pdf"
        feed(msg(document={"file_id": "F", "file_name": "x.pdf"}))
        assert "không" in tg.last_text().lower() and db.q("SELECT * FROM uploads") == []
        tg.file_path, tg.files["docs/f.pdf"] = "docs/f.pdf", b"not a pdf at all"
        feed(msg(document={"file_id": "F", "file_name": "x.pdf"}))
        assert db.q("SELECT * FROM uploads") == []
        assert all(TOK not in b["text"] for b in tg.sent())


def test_streamed_download_is_capped(tg, monkeypatch):
    from app import db, telegram_bot
    monkeypatch.setattr(telegram_bot, "MAX_FILE", 100)
    with admin() as a:
        link(a, tg)
        feed(msg(document={"file_id": "F", "file_name": "x.pdf"}))  # real size 1 KB+ > 100 bytes
        assert "20 MB" in tg.last_text() and db.q("SELECT * FROM uploads") == []


def test_url_message_uses_link_import(tg, monkeypatch):
    from app import db, routes
    seen = []
    with admin() as a:
        link(a, tg)

        async def fake_import(url, owner, source="link"):
            seen.append((url, owner))
            return {"id": "up1", "filename": "web.pdf", "pages": 2}
        monkeypatch.setattr(routes, "import_from_url", fake_import)
        feed(msg("xem cái này https://example.com/a.pdf, nhé"))
        pid = a.get("/api/people").json()[0]["id"]
        assert seen == [("https://example.com/a.pdf", f"p:{pid}")]
        assert '"web.pdf": 2 trang' in tg.last_text()
        # SSRF guard is the real one: private hosts are refused with a clear message
        monkeypatch.undo()
        from app import telegram_bot
        monkeypatch.setattr(telegram_bot, "make_client", lambda timeout=15.0: httpx.AsyncClient(
            transport=httpx.MockTransport(tg.handler)))
        feed(msg("http://127.0.0.1/secret.pdf"))
        assert db.q("SELECT * FROM uploads") == [] and tg.sent()[-1]["text"]


def test_rate_limit_shared_per_owner(tg):
    from app import devicetokens
    devicetokens.reset_rate()
    with admin() as a:
        link(a, tg)
        for _ in range(12):
            feed(msg(document={"file_id": "F", "file_name": "a.pdf"}))
        assert "quá nhanh" in tg.last_text()
    devicetokens.reset_rate()


# ---------------------------------------------------------------- A: print now
def upload_via_bot(tg):
    from app import db
    feed(msg(document={"file_id": "F", "file_name": "bai.pdf"}))
    return db.q1("SELECT * FROM uploads ORDER BY created_at DESC")["id"]


def test_print_now_creates_job_and_notifies_on_completion(tg):
    from app import db, hub
    with admin() as a:
        c, _ = link(a, tg)
        uid = upload_via_bot(tg)
        feed(cb(f"p:{uid}"))
        j = db.q1("SELECT * FROM jobs")
        pid = a.get("/api/people").json()[0]["id"]
        assert j["owner"] == f"p:{pid}" and j["agent_id"] == AG and j["printer_id"] == "p1" and j["status"] == "sent"
        assert "answerCallbackQuery" in [m for m, _ in tg.calls]
        assert tg.sent("editMessageReplyMarkup")[-1]["reply_markup"] == {"inline_keyboard": []}
        assert 'Đã gửi "bai.pdf"' in tg.last_text()
        assert tg.ws.sent and tg.ws.sent[-1]["type"] == "job"
        from app import telegram_bot
        assert run(telegram_bot.check_watches()) == 0  # still running
        hub.set_status(j["id"], "completed", "")
        assert run(telegram_bot.check_watches()) == 1
        assert tg.last_text() == 'Đã in xong "bai.pdf" (1 tờ)'
        assert run(telegram_bot.check_watches()) == 0  # only once


def test_print_now_failure_message(tg):
    from app import db, hub, telegram_bot
    with admin() as a:
        link(a, tg)
        feed(cb(f"p:{upload_via_bot(tg)}"))
        j = db.q1("SELECT id FROM jobs")
        hub.set_status(j["id"], "failed", "Hết giấy")
        run(telegram_bot.check_watches())
        assert tg.last_text() == 'In lỗi "bai.pdf": Hết giấy'


def test_print_now_applies_policy(tg):
    from app import db, hub, telegram_bot
    with admin() as a:
        c, _ = link(a, tg)
        put_policy(a, max_pages_per_job=2, approval_over_pages=1, force_monochrome=True)
        feed(msg(document={"file_id": "F", "file_name": "bai.pdf"}))
        uid = db.q1("SELECT id FROM uploads")["id"]
        feed(cb(f"p:{uid}"))
        j = db.q1("SELECT * FROM jobs")
        assert j["status"] == "sent" or j["status"] == "queued"  # 1 page: not over the approval threshold
        db.x("DELETE FROM jobs")
        put_policy(a, approval_over_pages=1)
        tg.files["docs/f.pdf"] = pdf_n(2)
        feed(msg(document={"file_id": "F", "file_name": "two.pdf"}))
        uid = db.q1("SELECT id FROM uploads WHERE filename='two.pdf'")["id"]
        feed(cb(f"p:{uid}"))
        j = db.q1("SELECT * FROM jobs")
        assert j["status"] == "pending_approval" and "chờ chủ máy duyệt" in tg.last_text()
        # admin rejects -> user hears about it
        jid = j["id"]
        assert a.post(f"/api/jobs/{jid}/reject", json={"reason": "tốn giấy"}).status_code == 200
        run(telegram_bot.check_watches())
        assert "Bị từ chối" in tg.last_text()
        # over the per-job limit: the policy error is relayed
        put_policy(a, max_pages_per_job=1)
        tg.files["docs/f.pdf"] = pdf_n(3)
        feed(msg(document={"file_id": "F", "file_name": "three.pdf"}))
        feed(cb(f"p:{db.q1('SELECT id FROM uploads WHERE filename=?', ('three.pdf',))['id']}"))
        assert "vượt giới hạn" in tg.last_text() and db.q1("SELECT COUNT(*) AS n FROM jobs WHERE filename='three.pdf'")["n"] == 0


def test_print_now_needs_default_when_many_printers(tg):
    from app import db
    two = [{"id": "p1", "name": "A", "state": "idle", "message": ""}, {"id": "p2", "name": "B", "state": "idle", "message": ""}]
    with admin() as a:
        link(a, tg)
        db.x("UPDATE agents SET printers_json=? WHERE id=?", (json.dumps(two), AG))
        feed(msg(document={"file_id": "F", "file_name": "bai.pdf"}))
        assert [b["text"] for b in buttons(tg)][0] == "Xem trước & tuỳ chọn"  # no "In ngay"
        uid = db.q1("SELECT id FROM uploads")["id"]
        feed(cb(f"p:{uid}"))  # stale button: still refused
        assert db.q("SELECT * FROM jobs") == [] and "nhiều máy in" in tg.last_text()
        two[1]["is_default"] = True
        db.x("UPDATE agents SET printers_json=? WHERE id=?", (json.dumps(two), AG))
        feed(cb(f"p:{uid}"))
        assert db.q1("SELECT printer_id FROM jobs")["printer_id"] == "p2"


def test_no_online_printer_means_no_print_button(tg):
    from app import hub
    with admin() as a:
        link(a, tg)
        hub.conns.pop(AG)
        feed(msg(document={"file_id": "F", "file_name": "bai.pdf"}))
        assert [b["text"] for b in buttons(tg)][0] == "Xem trước & tuỳ chọn"


def test_preview_callback_sends_fresh_link(tg):
    from app import db
    with admin() as a:
        link(a, tg)
        uid = upload_via_bot(tg)
        feed(cb(f"n:{uid}"))
        btn = buttons(tg)[0]
        assert btn["url"].startswith("https://print.example.com/s/") and btn["url"] in tg.last_text()
        c = lan()
        assert c.get("/s/" + btn["url"].split("/s/")[1], follow_redirects=False).headers["location"].endswith(uid)
        # expired upload
        db.x("DELETE FROM uploads")
        feed(cb(f"n:{uid}"))
        assert "hết hạn" in tg.last_text()


def test_disabled_person_cannot_use_bot(tg):
    with admin() as a:
        link(a, tg)
        pid = a.get("/api/people").json()[0]["id"]
        a.patch(f"/api/people/{pid}", json={"disabled": True})
        feed(msg(document={"file_id": "F", "file_name": "a.pdf"}))
        assert "chưa được kết nối" in tg.last_text() and not any(m == "getFile" for m, _ in tg.calls)


# ---------------------------------------------------------------- A: polling
def test_poll_once_handles_updates_and_advances_offset(tg):
    from app import telegram_bot
    tg.updates = [{**msg("hi"), "update_id": 41}, {**msg("hi again"), "update_id": 42}]
    off = run(telegram_bot.poll_once(TOK, None))
    assert off == 43 and len(tg.sent()) == 2
    run(telegram_bot.poll_once(TOK, off))
    gu = tg.sent("getUpdates")
    assert gu[0]["timeout"] == 25 and "offset" not in gu[0] and gu[1]["offset"] == 43


def test_poll_survives_bad_update(tg, monkeypatch):
    from app import telegram_bot

    async def boom(u):
        raise RuntimeError(f"secret {TOK}")
    monkeypatch.setattr(telegram_bot, "handle_update", boom)
    tg.updates = [{"update_id": 7}]
    assert run(telegram_bot.poll_once(TOK, None)) == 8


def test_polling_starts_and_stops_with_token(tg, monkeypatch):
    from app import db, telegram_bot
    monkeypatch.setattr(telegram_bot, "IDLE_SLEEP", 0.01)
    monkeypatch.setattr(telegram_bot, "POLL_TIMEOUT", 0)
    monkeypatch.setattr(telegram_bot, "MIN_ROUND", 0.01)

    async def go():
        db.del_setting("telegram_bot_token")
        telegram_bot.start()
        await asyncio.sleep(0.1)
        assert tg.sent("getUpdates") == []  # no token: idle, no HTTP at all
        db.set_setting("telegram_bot_token", TOK)
        await asyncio.sleep(0.15)
        n = len(tg.sent("getUpdates"))
        assert n > 0
        db.del_setting("telegram_bot_token")
        await asyncio.sleep(0.1)
        n = len(tg.sent("getUpdates"))
        await asyncio.sleep(0.1)
        assert len(tg.sent("getUpdates")) == n  # stopped polling after the token was removed
        await telegram_bot.stop()
        assert telegram_bot._tasks == []
    run(go())


def test_polling_backoff_and_webhook_409(tg, monkeypatch):
    from app import telegram_bot

    def handler(req):
        tg.calls.append((str(req.url).rsplit("/", 1)[1], {}))
        return httpx.Response(409, json={"ok": False})
    monkeypatch.setattr(telegram_bot, "make_client", lambda timeout=15.0: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(telegram_bot.TgError):
        run(telegram_bot.poll_once(TOK, None))
    assert [m for m, _ in tg.calls] == ["getUpdates", "deleteWebhook"]


def test_lifespan_starts_and_stops_poller(tg):
    from app import telegram_bot
    from app.main import app
    from fastapi.testclient import TestClient
    with TestClient(app):
        assert len(telegram_bot._tasks) == 2
    assert telegram_bot._tasks == []


# ---------------------------------------------------------------- B: audit
def actions(a, **q):
    r = a.get("/api/audit", params=q)
    assert r.status_code == 200, r.text
    return r.json()


def test_audit_records_actions_without_secrets(tg):
    from app import db
    with admin() as a:
        db.x("DELETE FROM audit")
        admin()  # a fresh admin login
        bad = tail(app=__import__("tests.test_flow", fromlist=["admin_app"]).admin_app)
        assert bad.post("/api/login", json={"password": "x" * 14}).status_code == 401
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        a.delete("/api/settings/share-password")
        inv = invite(a, "Lan")
        a.delete(f"/api/invites/{inv['invite']['id']}")
        pid = a.post("/api/people", json={"name": "Mai"}).json()["id"]
        a.patch(f"/api/people/{pid}", json={"name": "Mai2", "daily_page_limit": 5})
        a.delete(f"/api/people/{pid}")
        put_policy(a, max_copies=3)
        a.put("/api/settings/telegram", json={"bot_token": TOK, "chat_id": "42"})
        a.post("/api/me/tokens", json={"label": "ip"})
        tid = a.get("/api/me/tokens").json()[0]["id"]
        a.delete(f"/api/me/tokens/{tid}")
        a.post("/api/agents", json={"name": "May"})
        aid = db.q1("SELECT id FROM agents WHERE name='May'")["id"]
        a.delete(f"/api/agents/{aid}")
        a.delete("/api/agents/pairing/xyz")
        pc, _ = person_client(a, "Binh")
        pc.post("/api/me/tokens", json={"label": "dt"})
        rows = actions(a, limit=200)
        names = [r["action"] for r in rows]
        for want in ("login", "login_fail", "share_password_set", "share_password_clear", "invite_create", "invite_revoke",
                     "person_create", "person_update", "person_delete", "policy_update", "telegram_update", "token_create",
                     "token_revoke", "agent_create", "agent_delete", "agent_pair_reject"):
            assert want in names, want
        assert [r["id"] for r in rows] == sorted((r["id"] for r in rows), reverse=True)  # newest first
        blob = json.dumps(rows)
        for secret in (TOK, TOK.split(":")[1], SHARE_PW, ADMIN_PW, inv["url"].split("/i/")[1], "x" * 14):
            assert secret not in blob
        assert not [r for r in rows if r["action"] == "token_create" and r["actor"].startswith("p:")]  # user token churn not audited
        up = next(r for r in rows if r["action"] == "person_update")
        assert up["target"] == pid and "name" in up["detail"]
        # filters and cursor
        assert {r["action"] for r in actions(a, action="login")} == {"login"}
        first = actions(a, limit=2)
        assert len(first) == 2
        nxt = actions(a, limit=2, before=first[-1]["id"])
        assert all(r["id"] < first[-1]["id"] for r in nxt)


def test_audit_job_approval_restore_and_telegram_unlink(tg):
    from app import db
    with admin() as a:
        db.x("DELETE FROM audit")
        put_policy(a, approval_over_pages=1)
        c, _ = person_client(a, "Cu")
        j1 = job(c, pdf=pdf_n(2)).json()["job"]
        j2 = job(c, pdf=pdf_n(2)).json()["job"]
        assert a.post(f"/api/jobs/{j1['id']}/approve").status_code == 200
        assert a.post(f"/api/jobs/{j2['id']}/reject", json={"reason": "no"}).status_code == 200
        link(a, tg, "Dd")
        pid = db.q1("SELECT person_id FROM telegram_links")["person_id"]
        a.delete(f"/api/people/{pid}/telegram")
        a.post("/api/backup/restore", json={"confirm": True, "data": a.get("/api/backup").json()})
        names = [r["action"] for r in actions(a, limit=100)]
        for want in ("job_approve", "job_reject", "telegram_link", "telegram_unlink", "backup_restore"):
            assert want in names, want


def test_audit_retention(tg):
    from app import audit, db
    db.x("DELETE FROM audit")
    db.x("INSERT INTO audit(ts,actor,action) VALUES(?,?,?)", (time.time() - 181 * 86400, "admin", "old"))
    audit.log("admin", "new")
    audit.purge()
    assert [r["action"] for r in db.q("SELECT action FROM audit")] == ["new"]


def test_audit_scrubs_token_like_values():
    from app import audit, db
    db.x("DELETE FROM audit")
    audit.log("admin", "x", "t", f"leak {TOK} and inv_abcdefghijk and pfh_abcdefghijklmnop")
    d = db.q1("SELECT detail FROM audit")["detail"]
    assert TOK not in d and "inv_abc" not in d and "pfh_abc" not in d


# ---------------------------------------------------------------- B: backup
def test_backup_round_trip(tg):
    from app import auth, db
    with admin() as a:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        a.put("/api/settings/telegram", json={"bot_token": TOK, "chat_id": "42"})
        put_policy(a, max_copies=4)
        c, inv = person_client(a, "Lan")
        pid = a.get("/api/people").json()[0]["id"]
        a.patch(f"/api/people/{pid}", json={"daily_page_limit": 9})
        live = invite(a, "Live")
        dead = invite(a, "Dead")
        a.delete(f"/api/invites/{dead['invite']['id']}")
        db.x("INSERT INTO telegram_links(chat_id,person_id,created_at) VALUES(?,?,?)", (CHAT, pid, 1.0))
        assert "telegram_bot_token" not in a.get("/api/backup").json()["settings"]  # secrets off by default
        r = a.get("/api/backup?secrets=1")
        assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
        assert r.headers["content-disposition"].count("pfh-backup-") == 1 and r.headers["content-disposition"].endswith('.json"')
        data = r.json()
        assert data["version"] == 1 and data["settings"]["telegram_bot_token"] == TOK
        assert [i["id"] for i in data["invites"]] == [live["invite"]["id"]]  # used-up and revoked links are left out
        assert dead["invite"]["id"] not in {i["id"] for i in data["invites"]}
        assert any(x["id"] == AG and x["token_sha256"] for x in data["agents"])
        assert data["telegram_links"][0]["chat_id"] == CHAT and data["policy"]["max_copies"] == 4
        blob = json.dumps(data)
        for k in ("sessions", "jobs", "uploads", "file_path"):
            assert k not in blob
        # secrets=0 drops the bot token
        assert "telegram_bot_token" not in a.get("/api/backup?secrets=0").json()["settings"]
        # damage state, then restore
        db.x("DELETE FROM people")
        db.x("DELETE FROM invites")
        db.x("DELETE FROM telegram_links")
        db.x("DELETE FROM agents WHERE id=?", (AG,))
        put_policy(a, max_copies=1)
        a.put("/api/settings/telegram", json={"bot_token": ""})
        assert c.get("/api/me").status_code in (200, 401)
        out = a.post("/api/backup/restore", json={"confirm": True, "data": data})
        assert out.status_code == 200 and out.json()["people"] == 1, out.text
        assert a.get("/api/people").json()[0]["daily_page_limit"] == 9
        assert db.get_setting("telegram_bot_token") == TOK and a.get("/api/settings/policy").json()["max_copies"] == 4
        assert db.q1("SELECT 1 FROM agents WHERE id=?", (AG,)) and len(db.q("SELECT * FROM invites")) == 1
        assert db.q1("SELECT chat_id FROM telegram_links")["chat_id"] == CHAT
        assert auth.share_enabled()
        # every user session was revoked, the admin session survives
        assert c.get("/api/me").status_code == 401
        assert a.get("/api/dashboard").status_code == 200
        # restoring a secrets-free backup keeps the current bot token
        nos = a.get("/api/backup?secrets=0").json()
        a.post("/api/backup/restore", json={"confirm": True, "data": nos})
        assert db.get_setting("telegram_bot_token") == TOK


def test_restore_needs_confirmation_and_valid_data(tg):
    from app import db
    with admin() as a:
        data = a.get("/api/backup").json()
        before = db.q1("SELECT COUNT(*) AS n FROM agents")["n"]
        assert a.post("/api/backup/restore", json={"data": data}).status_code == 400
        assert a.post("/api/backup/restore", json={"confirm": False, "data": data}).status_code == 400
        assert a.post("/api/backup/restore", json={"confirm": "true", "data": data}).status_code == 400
        assert a.post("/api/backup/restore", content=b"not json").status_code == 400
        assert a.post("/api/backup/restore", json={"confirm": True, "data": {**data, "version": 99}}).status_code == 400
        assert a.post("/api/backup/restore", json={"confirm": True, "data": {"version": 1, "people": "x"}}).status_code == 400
        assert a.post("/api/backup/restore", json={"confirm": True}).status_code == 400
        dup = {**data, "people": [{"id": "a", "name": "A"}, {"id": "a", "name": "B"}]}
        assert a.post("/api/backup/restore", json={"confirm": True, "data": dup}).status_code == 400
        assert db.q1("SELECT COUNT(*) AS n FROM agents")["n"] == before


def test_restore_is_atomic(tg, monkeypatch):
    from app import backup, db
    with admin() as a:
        a.post("/api/people", json={"name": "Keep"})
        data = a.get("/api/backup").json()
        bad = {**data, "people": [{"id": "n1", "name": "New"}],
               "invites": [{"id": "i1", "token_sha256": "t", "name": "x"}, {"id": "i2", "token_sha256": "t2", "name": "y", "max_uses": "bad"}]}
        r = a.post("/api/backup/restore", json={"confirm": True, "data": bad})
        assert r.status_code == 400
        assert [p["name"] for p in a.get("/api/people").json()] == ["Keep"]
        # a failure in the middle of the transaction rolls everything back
        orig = backup.validate

        def sneaky(d):
            v = orig(d)
            v["agents"].append({"id": "dup", "name": "a", "token_sha256": "same"})
            v["agents"].append({"id": "dup2", "name": "b", "token_sha256": "same"})  # UNIQUE token violation
            return v
        monkeypatch.setattr(backup, "validate", sneaky)
        r = a.post("/api/backup/restore", json={"confirm": True, "data": data})
        assert r.status_code == 400 and "giữ nguyên" in r.text
        assert [p["name"] for p in a.get("/api/people").json()] == ["Keep"] and db.q1("SELECT 1 FROM agents WHERE id=?", (AG,))


def test_restore_size_limit(tg):
    with admin() as a:
        big = {"confirm": True, "data": {"version": 1, "settings": {"k": "x" * (2 * 1024 * 1024 + 10)}}}
        assert a.post("/api/backup/restore", json=big).status_code == 413
        ok = {"confirm": True, "data": {"version": 1, "settings": {"k": "x" * (300 * 1024)}, "agents": []}}
        r = a.post("/api/backup/restore", json=ok)
        assert r.status_code == 400 and "không hợp lệ" in r.text  # larger than 64 KB passes the guard; value is rejected (>10 KB)


def test_restore_keeps_local_agent(tg):
    from app import db
    try:
        with admin() as a:
            db.x("INSERT OR REPLACE INTO agents(id,name,token_sha256,created_at) VALUES('local','L',?,1)", ("l" * 64,))
            data = a.get("/api/backup").json()
            a.post("/api/backup/restore", json={"confirm": True, "data": {**data, "agents": []}})
            assert db.q1("SELECT token_sha256 FROM agents WHERE id='local'")["token_sha256"] == "l" * 64
    finally:
        db.x("DELETE FROM agents WHERE id='local'")


# ---------------------------------------------------------------- admin-only surface
V6_PATHS = [("get", "/api/audit"), ("get", "/api/backup"), ("post", "/api/backup/restore"), ("delete", "/api/people/x/telegram")]


def test_v6_admin_only_404_on_print_channel(tg):
    from app import auth
    for _, p in V6_PATHS:
        assert auth.is_admin_path(p), p
    for p in ("/api/me/telegram-link", "/api/me/telegram", "/api/auditx"):
        assert not auth.is_admin_path(p), p
    with admin() as a:
        c, _ = person_client(a)
        anon = lan()
        for m, p in V6_PATHS:
            assert c.request(m, p, json={}).status_code == 404, (m, p)
            assert anon.request(m, p, json={}).status_code == 404, (m, p)
        assert anon.post("/api/me/telegram-link").status_code == 401


def test_route_parity_includes_v6_routes():
    from app import auth, routes, routes_v6
    from . import test_v3
    test_v3.test_admin_route_parity()

    def deps(dep):
        yield dep.call
        for d in dep.dependencies:
            yield from deps(d)
    seen = set()
    for router in (routes_v6.router, routes_v6.protected, routes_v6.admin_only):
        for r in router.routes:
            path = getattr(r, "path", "")
            if not path.startswith("/api/"):
                continue
            guarded = router is routes_v6.admin_only or any(c is auth.require_admin for c in deps(r.dependant))
            assert guarded == auth.is_admin_path(path.replace("{", "x").replace("}", "")), path
            seen.add(path)
    assert {"/api/audit", "/api/backup", "/api/backup/restore", "/api/me/telegram-link"} <= seen


# ---------------------------------------------------------------- v2.2 follow-ups
def test_safe_name_sanitizes():
    from app.notify import safe_name
    assert safe_name("a.pdf") == '"a.pdf"'
    assert safe_name("evil\nname\r\n\t\x00 x\u202e\u061c\u00ad.pdf") == '"evil name x .pdf"'
    assert safe_name('he said "hi"') == '"he said \'hi\'"'
    out = safe_name("x" * 200)
    assert len(out) == 62 and out.startswith('"x') and out.endswith('…"')
    assert safe_name("") == '"file"' and safe_name(None) == '"file"'


def test_notifications_use_sanitized_names(tg):
    from app import db, telegram_bot
    with admin() as a:
        link(a, tg)
        feed(msg(document={"file_id": "F", "file_name": "a.pdf"}))
        uid = db.q1("SELECT id FROM uploads")["id"]
        feed(cb(f"p:{uid}"))
        jid = db.q1("SELECT id FROM jobs")["id"]
        db.x("UPDATE jobs SET status='completed', filename=? WHERE id=?", ("a\nb\u202e" + "z" * 100 + ".pdf", jid))
        run(telegram_bot.check_watches())
        t = tg.last_text()
        assert t.startswith('Đã in xong "a b') and "\n" not in t and "\u202e" not in t and len(t) < 110


def test_unlinked_chat_never_ingests_or_prints(tg):
    from app import db
    feed(msg(document={"file_id": "F", "file_name": "a.pdf"}), msg("https://example.com/a.pdf"), msg(photo=[{"file_id": "P"}]))
    assert db.q("SELECT * FROM uploads") == [] and db.q("SELECT * FROM jobs") == []
    assert not any(m in ("getFile",) for m, _ in tg.calls)
    assert all("chưa được kết nối" in b["text"] for b in tg.sent())


def test_rate_limit_blocks_before_download(tg):
    from app import db, devicetokens
    devicetokens.reset_rate()
    with admin() as a:
        link(a, tg)
        for _ in range(10):
            feed(msg(document={"file_id": "F", "file_name": "a.pdf"}))
        assert db.q1("SELECT COUNT(*) AS n FROM uploads")["n"] == 10
        feed(msg(document={"file_id": "F", "file_name": "a.pdf"}))
        assert "quá nhanh" in tg.last_text() and db.q1("SELECT COUNT(*) AS n FROM uploads")["n"] == 10
    devicetokens.reset_rate()


def test_policy_blocks_files(tg):
    from app import db
    with admin() as a:
        link(a, tg)
        put_policy(a, allowed_hours={"start": "00:00", "end": "00:01"})
        from app import policy
        if policy.in_allowed_hours(policy.get()["allowed_hours"]):
            pytest.skip("test ran inside the one-minute window")
        feed(msg(document={"file_id": "F", "file_name": "a.pdf"}))
        assert "ngoài giờ" in tg.last_text() and db.q("SELECT * FROM uploads") == []
        feed(msg("https://example.com/a.pdf"))
        assert "ngoài giờ" in tg.last_text() and db.q("SELECT * FROM uploads") == []
        put_policy(a, allowed_hours=None)
        feed(msg(document={"file_id": "F", "file_name": "a.pdf"}))
        assert "trang" in tg.last_text() and len(db.q("SELECT * FROM uploads")) == 1


def test_restore_revokes_guest_tokens_and_kicks_removed_agents(tg):
    import asyncio
    from app import db, devicetokens, hub
    with admin() as a:
        data = a.get("/api/backup").json()
        data["agents"] = [x for x in data["agents"] if x["id"] != AG]
        devicetokens.revoke_users(True)
        before = db.q1("SELECT COUNT(*) n FROM device_tokens WHERE role='user'")["n"]

        class WS:
            closed = None

            async def close(self, code=1000): self.closed = code
        ws = WS()
        hub.conns[AG] = ws
        db.x("INSERT INTO device_tokens(id,token_sha256,role,owner,label,created_at) VALUES('gid','x','user','g:guest','t',1)")
        assert db.q1("SELECT COUNT(*) n FROM device_tokens WHERE role='user'")["n"] == before + 1
        assert a.post("/api/backup/restore", json={"confirm": True, "data": data}).status_code == 400  # edited: signature broke
        assert a.post("/api/backup/restore", json={"confirm": True, "data": data, "accept_foreign": True}).status_code == 200
        assert db.q1("SELECT COUNT(*) n FROM device_tokens WHERE role='user'")["n"] == 0
        assert ws.closed == 4401 and AG not in hub.conns


def test_revoke_access_removes_telegram_links(tg):
    from app import db, people
    with admin() as a:
        c, inv = person_client(a, "Mai")
        pid = a.get("/api/people").json()[0]["id"]
        db.x("INSERT INTO telegram_links(chat_id,person_id,created_at) VALUES(?,?,?)", (CHAT, pid, 1.0))
        people.revoke_access(pid)
        assert db.q1("SELECT 1 FROM telegram_links WHERE person_id=?", (pid,)) is None
        assert db.q1("SELECT 1 FROM people WHERE id=?", (pid,))
