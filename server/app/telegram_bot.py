"""Telegram bot that receives files / photos / links from linked chats (docs/CONTRACT-v6.md s.A).

Long polling (getUpdates) only while a bot token is configured. All HTTP goes through make_client() so tests can
replace it; error messages never contain the token."""
import asyncio
import hashlib
import logging
import re
import secrets
import time
import uuid
from pathlib import Path

import httpx
from fastapi import HTTPException

from . import audit, config, db, devicetokens, hub, notify, people

log = logging.getLogger("pfh.telegram")

API = "https://api.telegram.org"
MAX_FILE = 20 * 1024 * 1024        # Bot API getFile limit
POLL_TIMEOUT = 25
IDLE_SLEEP = 3.0
WATCH_EVERY = 3.0
MAX_BACKOFF = 60.0
MIN_ROUND = 1.0   # an empty round faster than this is not a real long poll: never spin
CODE_TTL = 600
MAX_CODES = 500
_FILE_PATH = re.compile(r"^[A-Za-z0-9_./-]{1,200}$")
_URL = re.compile(r"https?://[^\s<>\"']+", re.I)
BAD_STATES = ("offline", "no_driver", "stopped")


class TgError(Exception):
    """Safe to log (never contains the token)."""

    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


class TooBig(Exception):
    pass


def make_client(timeout: float = 15.0) -> httpx.AsyncClient:
    """The single place that creates an HTTP client for Telegram (monkeypatched in tests)."""
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False)


def token() -> str | None:
    return db.get_setting(notify.TOKEN_KEY) or None


async def call(tok: str, method: str, payload: dict | None = None, timeout: float = 15.0):
    try:
        async with make_client(timeout) as c:
            r = await c.post(f"{API}/bot{tok}/{method}", json=payload or {})
    except httpx.TimeoutException:
        raise TgError(f"{method}: timeout")
    except httpx.HTTPError as e:
        raise TgError(f"{method}: {type(e).__name__}")
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code != 200 or not isinstance(body, dict) or not body.get("ok"):
        raise TgError(f"{method}: HTTP {r.status_code}", r.status_code)
    return body.get("result")


async def download(tok: str, file_path: str, dest: Path, limit: int | None = None) -> int:
    limit = MAX_FILE if limit is None else limit
    if not _FILE_PATH.match(file_path) or ".." in file_path:
        raise TgError("getFile: bad path")
    n = 0
    try:
        async with make_client(60.0) as c:
            async with c.stream("GET", f"{API}/file/bot{tok}/{file_path}") as r:
                if r.status_code != 200:
                    raise TgError(f"download: HTTP {r.status_code}", r.status_code)
                with open(dest, "wb") as f:
                    async for chunk in r.aiter_bytes():
                        n += len(chunk)
                        if n > limit:
                            raise TooBig()
                        f.write(chunk)
    except httpx.HTTPError as e:
        raise TgError(f"download: {type(e).__name__}")
    return n


async def send(chat_id: int, text: str, markup: dict | None = None) -> None:
    tok = token()
    if not tok:
        return
    payload = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
    if markup:
        payload["reply_markup"] = markup
    try:
        await call(tok, "sendMessage", payload)
    except TgError as e:
        log.warning("telegram send failed: %s", e)


# ---------------------------------------------------------------- link codes & bot identity
_codes: dict[str, tuple[str, float]] = {}   # code -> (person_id, expires)
_me: dict[str, str] = {}                    # sha256(token) -> bot username


def new_code(person_id: str) -> str:
    now = time.time()
    for k in [k for k, v in _codes.items() if v[1] <= now or v[0] == person_id]:
        del _codes[k]
    if len(_codes) >= MAX_CODES:
        for k in sorted(_codes, key=lambda k: _codes[k][1])[:MAX_CODES // 10]:
            del _codes[k]
    code = secrets.token_urlsafe(12)
    _codes[code] = (person_id, now + CODE_TTL)
    return code


def take_code(code: str) -> str | None:
    v = _codes.pop(code, None)
    return v[0] if v and v[1] > time.time() else None


async def bot_username(tok: str) -> str:
    key = hashlib.sha256(tok.encode()).hexdigest()
    if key not in _me:
        res = await call(tok, "getMe")
        name = res.get("username") if isinstance(res, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]{3,64}", name):
            raise TgError("getMe: no username")
        _me.clear()
        _me[key] = name
    return _me[key]


def linked_chat(person_id: str):
    return db.q1("SELECT * FROM telegram_links WHERE person_id=?", (person_id,))


def unlink_person(person_id: str) -> bool:
    return db.x("DELETE FROM telegram_links WHERE person_id=?", (person_id,)) > 0


# ---------------------------------------------------------------- helpers
NOT_LINKED = ("Chat này chưa được kết nối. Hãy xin link mời từ chủ máy, mở link đó trên điện thoại, "
              "rồi bấm \"Kết nối Telegram\" ở trang In.")
HELP = "Gửi cho mình file, ảnh hoặc link để in. /stop để gỡ kết nối."


def _principal(chat_id: int) -> dict | None:
    r = db.q1("SELECT l.person_id, p.name, p.disabled FROM telegram_links l JOIN people p ON p.id=l.person_id "
              "WHERE l.chat_id=?", (chat_id,))
    if not r or r["disabled"]:
        return None
    return {"role": "user", "owner": people.owner_of(r["person_id"]), "person": {"id": r["person_id"], "name": r["name"]}}


def policy_block(p: dict) -> str | None:
    """Why this person may not print right now (outside allowed hours / daily quota used up), else None."""
    from . import policy
    ah = policy.get()["allowed_hours"]
    if not policy.in_allowed_hours(ah):
        return f"Hiện ngoài giờ cho phép in ({ah['start']}–{ah['end']}), hãy gửi lại trong khung giờ này."
    limit, used = policy.quota_for(p)
    if limit is not None and used >= limit:
        return "Bạn đã dùng hết hạn mức in hôm nay, hãy thử lại vào ngày mai."
    return None


def pick_printer() -> tuple[dict, dict] | None:
    """(agent row, printer) to print on right now, or None when there is no single obvious choice."""
    from . import routes
    cands = []
    for r in db.q("SELECT * FROM agents ORDER BY created_at"):
        if hub.is_online(r["id"]):
            cands += [(r, pr) for pr in routes._printers(r, "user") if pr["state"] not in BAD_STATES and pr["id"]]
    if len(cands) == 1:
        return cands[0]
    defaults = [c for c in cands if c[1]["is_default"]]
    return defaults[0] if len(defaults) == 1 else None


def _preview_url(owner: str, upload_id: str) -> str:
    h = devicetokens.new_handoff(owner, "user", upload_id)
    base = (config.PUBLIC_URL or "").rstrip("/")
    return f"{base}/s/{h}"


async def _offer(chat_id: int, p: dict, up: dict) -> None:
    uid = up["id"]
    row = []
    if pick_printer():
        row.append({"text": "In ngay", "callback_data": f"p:{uid}"})
    if (config.PUBLIC_URL or "").startswith("https://"):
        row.append({"text": "Xem trước & tuỳ chọn", "url": _preview_url(p["owner"], uid)})
    else:
        row.append({"text": "Xem trước & tuỳ chọn", "callback_data": f"v:{uid}"})
    kb = {"inline_keyboard": [row, [{"text": "Lấy link mới", "callback_data": f"n:{uid}"}]]}
    await send(chat_id, f"{notify.safe_name(up['filename'])}: {up['pages']} trang.\nLink xem trước hết hạn sau 5 phút, "
                        "bấm \"Lấy link mới\" nếu cần.", kb)


def _err_text(e: Exception) -> str:
    if isinstance(e, HTTPException):
        return str(e.detail)
    if isinstance(e, TooBig):
        return "File quá lớn: Telegram chỉ cho bot nhận file tối đa 20 MB."
    return "Không xử lý được file này, hãy thử lại hoặc gửi PDF."


OFFER_DELAY = 1.0


async def _offer_all(chat_id: int, p: dict, up: dict) -> None:
    """A ZIP/RAR/7z becomes several uploads: say what was unpacked, then offer each one like a single file."""
    ar = up.get("archive")
    if not ar:
        return await _offer(chat_id, p, up)
    skipped = ar.get("skipped_total", len(ar.get("skipped", [])))
    await send(chat_id, f"Đã giải nén {ar['added']} file từ {notify.safe_name(ar['name'])}"
                        + (f", bỏ qua {skipped} (không in được)." if skipped else "."))
    await _offer(chat_id, p, up)
    rest = list(ar.get("uploads", []))
    if rest:  # ~1 message/second: in the background so the update poller is not blocked
        t = asyncio.create_task(_offer_rest(chat_id, p, rest))
        _bg.add(t)
        t.add_done_callback(_bg.discard)


_bg: set = set()


async def _offer_rest(chat_id: int, p: dict, ups: list) -> None:
    try:
        for u in ups:
            await asyncio.sleep(OFFER_DELAY)  # Telegram allows about 1 message per second per chat
            await _offer(chat_id, p, u)
    except Exception as e:  # noqa: BLE001
        log.warning("telegram archive offers failed: %s", type(e).__name__)


async def _ingest(chat_id: int, p: dict, name: str, save) -> None:
    from . import routes
    if not devicetokens.rate_ok(p["owner"]):
        return await send(chat_id, "Bạn gửi quá nhanh (tối đa 10 lần mỗi phút), thử lại sau ít phút.")
    try:
        up = await routes.ingest_upload(name, p["owner"], save, sniff=True, source="telegram")
    except Exception as e:
        if not isinstance(e, (HTTPException, TooBig, TgError)):
            log.warning("telegram ingest failed: %s", type(e).__name__)
        return await send(chat_id, _err_text(e))
    await _offer_all(chat_id, p, up)


async def _ingest_file(chat_id: int, p: dict, tok: str, file_id: str, name: str, size) -> None:
    if isinstance(size, int) and size > MAX_FILE:
        return await send(chat_id, _err_text(TooBig()))
    try:
        info = await call(tok, "getFile", {"file_id": file_id})
    except TgError as e:
        too_big = e.status == 400
        return await send(chat_id, _err_text(TooBig()) if too_big else "Telegram không cho tải file này, thử lại sau.")
    fp = info.get("file_path") if isinstance(info, dict) else None
    if not isinstance(fp, str):
        return await send(chat_id, "Telegram không cho tải file này, thử lại sau.")

    async def save(dest: Path) -> int:
        return await download(tok, fp, dest)
    await _ingest(chat_id, p, name, save)


async def _ingest_url(chat_id: int, p: dict, url: str) -> None:
    from . import routes
    if not devicetokens.rate_ok(p["owner"]):
        return await send(chat_id, "Bạn gửi quá nhanh (tối đa 10 lần mỗi phút), thử lại sau ít phút.")
    try:
        up = await routes.import_from_url(url, p["owner"], source="telegram")
    except Exception as e:
        if not isinstance(e, HTTPException):
            log.warning("telegram link import failed: %s", type(e).__name__)
        return await send(chat_id, _err_text(e))
    await _offer_all(chat_id, p, up)


def _largest_photo(sizes) -> dict | None:
    ok = [s for s in sizes if isinstance(s, dict) and isinstance(s.get("file_id"), str)] if isinstance(sizes, list) else []
    return max(ok, key=lambda s: (s.get("file_size") or 0, (s.get("width") or 0) * (s.get("height") or 0)), default=None)


# ---------------------------------------------------------------- update handlers
async def handle_update(u: dict) -> None:
    if not isinstance(u, dict):
        return
    if isinstance(u.get("callback_query"), dict):
        await _on_callback(u["callback_query"])
    elif isinstance(u.get("message"), dict):
        await _on_message(u["message"])


async def _on_message(m: dict) -> None:
    chat = m.get("chat") if isinstance(m.get("chat"), dict) else {}
    cid = chat.get("id")
    tok = token()
    if chat.get("type") != "private" or not isinstance(cid, int) or isinstance(cid, bool) or not tok:
        return
    text = (m.get("text") or m.get("caption") or "").strip()
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower() if cmd.startswith("/") else ""
    if cmd == "/start" and arg.strip():
        pid = take_code(arg.strip()[:64])
        who = people.get(pid) if pid else None
        if not who or who["disabled"]:
            return await send(cid, "Mã kết nối không đúng hoặc đã hết hạn. Hãy bấm lại \"Kết nối Telegram\" trên web.")
        db.x("DELETE FROM telegram_links WHERE person_id=? OR chat_id=?", (pid, cid))
        db.x("INSERT INTO telegram_links(chat_id,person_id,created_at) VALUES(?,?,?)", (cid, pid, time.time()))
        audit.log(people.owner_of(pid), "telegram_link", pid, "")
        return await send(cid, f"Đã kết nối với {who['name']}. {HELP}")
    if cmd in ("/stop", "/unlink"):
        r = db.q1("SELECT person_id FROM telegram_links WHERE chat_id=?", (cid,))
        if r:
            db.x("DELETE FROM telegram_links WHERE chat_id=?", (cid,))
            audit.log(people.owner_of(r["person_id"]), "telegram_unlink", r["person_id"], "bot")
            return await send(cid, "Đã gỡ kết nối. Bấm \"Kết nối Telegram\" trên web để kết nối lại.")
        return await send(cid, NOT_LINKED)
    p = _principal(cid)
    if p is None:
        return await send(cid, NOT_LINKED)
    people.touch(p["person"]["id"], None)
    doc, photo = m.get("document"), _largest_photo(m.get("photo"))
    link = _URL.search(text)
    if (doc or photo or link) and (why := policy_block(p)):
        return await send(cid, why)
    if isinstance(doc, dict) and isinstance(doc.get("file_id"), str):
        name = doc.get("file_name") if isinstance(doc.get("file_name"), str) else "file"
        return await _ingest_file(cid, p, tok, doc["file_id"], name, doc.get("file_size"))
    if photo:
        return await _ingest_file(cid, p, tok, photo["file_id"], "photo.jpg", photo.get("file_size"))
    if link:
        return await _ingest_url(cid, p, link.group(0).rstrip(".,;:!?)]}"))
    await send(cid, HELP)


async def _on_callback(cb: dict) -> None:
    tok = token()
    cbid = cb.get("id")
    msg = cb.get("message") if isinstance(cb.get("message"), dict) else {}
    cid = (msg.get("chat") or {}).get("id") if isinstance(msg.get("chat"), dict) else None
    if not tok or not isinstance(cid, int):
        return
    if isinstance(cbid, str):
        try:
            await call(tok, "answerCallbackQuery", {"callback_query_id": cbid})
        except TgError:
            pass
    kind, _, uid = str(cb.get("data") or "").partition(":")
    p = _principal(cid)
    if p is None:
        return await send(cid, NOT_LINKED)
    from . import routes
    try:
        up = routes._upload_row(uid, p)
    except HTTPException:
        return await send(cid, "File đã hết hạn, hãy gửi lại file.")
    if kind in ("v", "n"):
        if not devicetokens.rate_ok(p["owner"]):
            return await send(cid, "Bạn bấm quá nhanh (tối đa 10 lần mỗi phút), thử lại sau ít phút.")
        url = _preview_url(p["owner"], uid)
        https = (config.PUBLIC_URL or "").startswith("https://")
        kb = {"inline_keyboard": [[{"text": "Mở xem trước & tuỳ chọn", "url": url}]]} if https else None
        return await send(cid, f"Mở link này trong 5 phút để xem trước và chọn tuỳ chọn cho {notify.safe_name(up['filename'])}:\n{url}", kb)
    if kind != "p":
        return
    target = pick_printer()
    if not target:
        return await send(cid, "Có nhiều máy in hoặc chưa có máy in sẵn sàng, hãy dùng \"Xem trước & tuỳ chọn\" để chọn máy.")
    agent, printer = target
    # Claim the upload first: a repeated "In ngay" press (or a redelivered update) never makes a second job.
    if db.x("INSERT OR IGNORE INTO telegram_printed(upload_id,created_at) VALUES(?,?)", (uid, time.time())) == 0:
        return await send(cid, "File này đã được gửi in.")
    try:
        res = await routes.create_job(routes.JobBody(upload_id=uid, agent_id=agent["id"], printer_id=printer["id"]), p)
    except HTTPException as e:
        db.x("DELETE FROM telegram_printed WHERE upload_id=?", (uid,))
        return await send(cid, str(e.detail))
    except Exception as e:
        db.x("DELETE FROM telegram_printed WHERE upload_id=?", (uid,))
        log.warning("telegram print failed: %s", type(e).__name__)
        return await send(cid, "Không tạo được lệnh in, thử lại sau.")
    job = res["job"]
    db.x("INSERT OR REPLACE INTO telegram_jobs(job_id,chat_id,created_at) VALUES(?,?,?)", (job["id"], cid, time.time()))
    mid = msg.get("message_id")
    if isinstance(mid, int):  # one press = one job: drop the buttons
        try:
            await call(tok, "editMessageReplyMarkup", {"chat_id": cid, "message_id": mid, "reply_markup": {"inline_keyboard": []}})
        except TgError:
            pass
    if job["status"] == db.PENDING:
        return await send(cid, f"Đã gửi {notify.safe_name(job['filename'])}, đang chờ chủ máy duyệt. Mình sẽ nhắn khi có kết quả.")
    await send(cid, f"Đã gửi {notify.safe_name(job['filename'])} tới {printer['name'] or 'máy in'}. Mình sẽ nhắn khi in xong.")


async def check_watches() -> int:
    """Message the chat of every Telegram-created job that reached a final state. Returns messages sent."""
    n = 0
    db.x("DELETE FROM telegram_jobs WHERE created_at<?", (time.time() - 7 * 86400,))
    db.x("DELETE FROM telegram_printed WHERE created_at<?", (time.time() - 2 * 86400,))  # uploads live 24 h
    for w in db.q("SELECT w.job_id, w.chat_id, j.filename, j.status, j.message, j.pages_estimate, j.reject_reason "
                  "FROM telegram_jobs w LEFT JOIN jobs j ON j.id=w.job_id"):
        st = w["status"]
        if st is None:
            db.x("DELETE FROM telegram_jobs WHERE job_id=?", (w["job_id"],))
            continue
        if st not in db.TERMINAL:
            continue
        db.x("DELETE FROM telegram_jobs WHERE job_id=?", (w["job_id"],))
        if st == "completed":
            text = f"Đã in xong {notify.safe_name(w['filename'])} ({w['pages_estimate']} tờ)"
        elif st == "failed":
            text = f"In lỗi {notify.safe_name(w['filename'])}: {w['message'] or 'không rõ lý do'}"
        else:
            text = f"{notify.safe_name(w['filename'])}: {w['message'] or 'đã bị hủy'}"
        await send(w["chat_id"], text)
        n += 1
    return n


# ---------------------------------------------------------------- polling
async def poll_once(tok: str, offset: int | None) -> int | None:
    """One getUpdates round; returns the next offset."""
    payload = {"timeout": POLL_TIMEOUT, "allowed_updates": ["message", "callback_query"]}
    if offset is not None:
        payload["offset"] = offset
    try:
        updates = await call(tok, "getUpdates", payload, timeout=POLL_TIMEOUT + 10)
    except TgError as e:
        if e.status == 409:  # a webhook is set: long polling needs it removed
            try:
                await call(tok, "deleteWebhook", {})
            except TgError:
                pass
        raise
    for u in updates if isinstance(updates, list) else []:
        if isinstance(u, dict) and isinstance(u.get("update_id"), int):
            offset = max(offset or 0, u["update_id"] + 1)  # advance first: a poison update is never redelivered
            save_offset(tok, offset)  # ...and persisted before handling, so a crash or restart cannot replay it
        try:
            await handle_update(u)
        except Exception as e:
            log.warning("telegram update failed: %s", type(e).__name__)
    return offset


OFFSET_KEY = "telegram_offset"


def _tok_tag(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()[:12]


def save_offset(tok: str, offset: int) -> None:
    db.set_setting(OFFSET_KEY, f"{_tok_tag(tok)}:{offset}")


def load_offset(tok: str) -> int | None:
    """Offset persisted for this bot token (a different token means a different bot: start fresh)."""
    tag, _, val = (db.get_setting(OFFSET_KEY) or "").partition(":")
    return int(val) if tag == _tok_tag(tok) and val.isdigit() else None


async def run() -> None:
    backoff, cur, offset = 0.0, None, None
    while True:
        tok = token()
        if not tok:
            cur = offset = None
            await asyncio.sleep(IDLE_SLEEP)
            continue
        if tok != cur:
            cur, offset = tok, load_offset(tok)
        try:
            t0, before = time.monotonic(), offset
            offset = await poll_once(tok, offset)
            backoff = 0.0
            if offset == before and (spare := MIN_ROUND - (time.monotonic() - t0)) > 0:
                await asyncio.sleep(spare)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            backoff = min(MAX_BACKOFF, max(1.0, backoff * 2))
            log.warning("telegram polling: %s (retry in %ds)", e if isinstance(e, TgError) else type(e).__name__, backoff)
            await asyncio.sleep(backoff)


async def watch_loop() -> None:
    while True:
        try:
            if token():
                await check_watches()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("telegram watch: %s", type(e).__name__)
        await asyncio.sleep(WATCH_EVERY)


_tasks: list[asyncio.Task] = []


def start() -> None:
    if not _tasks:
        _tasks.extend([asyncio.create_task(run()), asyncio.create_task(watch_loop())])


async def stop() -> None:
    tasks, _tasks[:] = list(_tasks), []
    for t in tasks:
        t.cancel()
    for t in tasks:
        try:
            await t
        except BaseException:
            pass
