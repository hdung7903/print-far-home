"""Backup / restore of configuration (docs/CONTRACT-v6.md s.B). Sessions, files and jobs are never included."""
import hashlib
import hmac
import json
import math
import re
import time

from . import config, db, devicetokens, notify

VERSION = 1
MAX_BYTES = 2 * 1024 * 1024
SETTINGS_SECRET_KEYS = (notify.TOKEN_KEY, "share_password")  # scrypt hash: offline-guessable, treat as secret
# Only settings the app really reads/writes may come back from a file. Each value is checked by a validator below.
SHORTCUT_RE = re.compile(r"^https://www\.icloud\.com/shortcuts/[A-Za-z0-9]{8,64}$")
SETTINGS_ALLOWED = ("telegram_bot_token", "telegram_chat_id", "shortcut_url", "shortcut_link_url", "setup_done", "share_password",
                    "policy", "agent_auto_update")
KEEP_ON_RESTORE = ("telegram_offset", "share_epoch")  # runtime state: neither exported nor wiped by a restore
MAX_INT = 10000
INT64 = 2 ** 63


class BackupError(ValueError):
    """Message is shown to the admin."""


class ForeignBackup(BackupError):
    """The file carries no valid signature of this hub (made elsewhere, edited, or SECRET_KEY changed)."""


def _norm(v):
    """Make the signed form survive a browser JSON.parse/stringify round trip (1.0 comes back as 1)."""
    if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53:
        return int(v)
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_norm(x) for x in v]
    return v


def _canon(d: dict) -> bytes:
    return json.dumps(_norm({k: v for k, v in d.items() if k != "sig"}), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def sign(d: dict) -> str:
    return hmac.new(config.SECRET_KEY.encode(), b"backup:" + _canon(d), hashlib.sha256).hexdigest()


def is_ours(d) -> bool:
    try:
        sig = d.get("sig")
        return isinstance(sig, str) and hmac.compare_digest(sig, sign(d))
    except (AttributeError, TypeError, ValueError):
        return False


def build(secrets: bool = True) -> dict:
    now = time.time()
    settings = {r["key"]: r["value"] for r in db.q("SELECT key, value FROM settings ORDER BY key")}
    if not secrets:
        for k in SETTINGS_SECRET_KEYS:
            settings.pop(k, None)
    out = {
        "app": "print-far-home", "version": VERSION, "created_at": now, "includes_secrets": bool(secrets),
        "settings": settings,
        "policy": _policy(),
        "people": [dict(r) for r in db.q("SELECT id,name,created_at,disabled,daily_page_limit,last_seen FROM people ORDER BY created_at")],
        "invites": [dict(r) for r in db.q(
            "SELECT id,token_sha256,person_id,name,max_uses,uses,expires_at,created_at FROM invites "
            "WHERE revoked=0 AND uses<max_uses AND (expires_at IS NULL OR expires_at>?) ORDER BY created_at", (now,))],
        "agents": [dict(r) for r in db.q("SELECT id,name,token_sha256 FROM agents ORDER BY created_at")],
        "telegram_links": [dict(r) for r in db.q("SELECT chat_id,person_id,created_at FROM telegram_links ORDER BY created_at")],
    }
    out["settings"] = {k: v for k, v in settings.items() if k in SETTINGS_ALLOWED}
    out["sig"] = sign(out)
    return out


def _policy_norm(raw):
    try:
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


def _policy() -> dict:
    from . import policy
    return policy.get()


def _list(d: dict, key: str) -> list:
    v = d.get(key, [])
    if not isinstance(v, list) or any(not isinstance(i, dict) for i in v):
        raise BackupError(f"Mục '{key}' trong file sao lưu không hợp lệ")
    return v


def _s(v, label: str, n: int = 200, empty_ok: bool = False) -> str:
    if not isinstance(v, str) or len(v) > n or (not v and not empty_ok):
        raise BackupError(f"Giá trị '{label}' không hợp lệ")
    return v


def _num(v, label: str, none_ok: bool = True, lo: float = 0, hi: float = 1e13):
    if v is None and none_ok:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise BackupError(f"Giá trị '{label}' không hợp lệ")
    return v


def _int(v, label: str, none_ok: bool = True, lo: int = 0, hi: int = 100000):
    n = _num(v, label, none_ok, lo, hi)
    if n is None:
        return None
    if int(n) != n:
        raise BackupError(f"Giá trị '{label}' không hợp lệ")
    return int(n)


def _setting_ok(key: str, val: str) -> bool:
    from . import policy
    if key == "telegram_bot_token":
        return bool(notify.TOKEN_RE.match(val))
    if key == "telegram_chat_id":
        return bool(notify.CHAT_RE.match(val))
    if key in ("shortcut_url", "shortcut_link_url"):
        return bool(SHORTCUT_RE.match(val))
    if key == "setup_done":
        return val == "1"
    if key == "agent_auto_update":
        return val in ("true", "false")
    if key == "share_password":
        parts = val.split("$")
        return len(parts) == 3 and parts[0] == "scrypt" and all(re.fullmatch(r"[0-9a-f]{16,256}", x) for x in parts[1:])
    if key == "policy":
        try:
            policy.Policy(**json.loads(val))
            return True
        except (ValueError, TypeError):
            return False
    return False


def _policy_json(obj) -> str:
    from . import policy
    try:
        return json.dumps(policy.Policy(**obj).model_dump())
    except (ValueError, TypeError):
        raise BackupError("Chính sách in trong file sao lưu không hợp lệ")


def validate(data) -> dict:
    """Return a normalized copy or raise BackupError."""
    if not isinstance(data, dict) or data.get("app") not in (None, "print-far-home"):
        raise BackupError("Đây không phải file sao lưu của Print Far Home")
    if data.get("version") != VERSION:
        raise BackupError(f"Phiên bản sao lưu không được hỗ trợ ({data.get('version')!r}, cần {VERSION})")
    st = data.get("settings", {})
    if not isinstance(st, dict):
        raise BackupError("Mục 'settings' không hợp lệ")
    settings = {_s(k, "settings", 100): _s(v, "settings." + k, 10000, True) for k, v in st.items()}
    ignored = sorted(k for k in settings if k not in SETTINGS_ALLOWED)
    settings = {k: v for k, v in settings.items() if k in SETTINGS_ALLOWED}
    for k, v in settings.items():
        if k == "policy":
            try:
                settings[k] = _policy_json(json.loads(v))
            except (ValueError, TypeError):
                raise BackupError("Chính sách in trong file sao lưu không hợp lệ")
        elif not _setting_ok(k, v):
            raise BackupError(f"Giá trị '{k}' trong file sao lưu không hợp lệ")
    pol = data.get("policy")
    if pol is not None:
        if not isinstance(pol, dict):
            raise BackupError("Chính sách in trong file sao lưu không hợp lệ")
        pol = _policy_json(pol)
    people = [{"id": _s(i.get("id"), "people.id", 40), "name": _s(i.get("name"), "people.name", 100),
               "created_at": _num(i.get("created_at", time.time()), "created_at", False),
               "disabled": 1 if i.get("disabled") else 0,
               "daily_page_limit": _int(i.get("daily_page_limit"), "daily_page_limit"),
               "last_seen": _num(i.get("last_seen"), "last_seen")} for i in _list(data, "people")]
    pids = {p["id"] for p in people}
    if len(pids) != len(people):
        raise BackupError("Trùng mã người dùng")
    invites = [{"id": _s(i.get("id"), "invites.id", 40), "token_sha256": _s(i.get("token_sha256"), "invites.token", 64),
                "person_id": i.get("person_id") if i.get("person_id") in pids else None,
                "name": _s(i.get("name"), "invites.name", 100), "max_uses": _int(i.get("max_uses", 1), "max_uses", False, 0, MAX_INT),
                "uses": _int(i.get("uses", 0), "uses", False, 0, MAX_INT), "expires_at": _num(i.get("expires_at"), "expires_at"),
                "created_at": _num(i.get("created_at", time.time()), "created_at", False)} for i in _list(data, "invites")]
    if any(i["uses"] > i["max_uses"] for i in invites):
        raise BackupError("Giá trị 'uses' không được lớn hơn 'max_uses'")
    agents = [{"id": _s(i.get("id"), "agents.id", 40), "name": _s(i.get("name"), "agents.name", 100),
               "token_sha256": _s(i.get("token_sha256"), "agents.token", 64)}
              for i in _list(data, "agents") if i.get("id") != "local"]
    links = [{"chat_id": _int(i.get("chat_id"), "chat_id", False, -INT64, INT64 - 1), "person_id": i.get("person_id"),
              "created_at": _num(i.get("created_at", time.time()), "created_at", False)}
             for i in _list(data, "telegram_links") if i.get("person_id") in pids]
    return {"settings": settings, "people": people, "invites": invites, "agents": agents, "links": links,
            "includes_secrets": bool(data.get("includes_secrets", True)), "policy": pol, "ignored_settings": ignored,
            "created_at": data.get("created_at") if isinstance(data.get("created_at"), (int, float)) else None}


def _summary(v: dict, settings: dict, foreign: bool) -> dict:
    cur_agents = {r["id"]: r["token_sha256"] for r in db.q("SELECT id, token_sha256 FROM agents WHERE id!='local'")}
    cur_chats = {r["chat_id"] for r in db.q("SELECT chat_id FROM telegram_links")}
    new_agents = [a["name"] for a in v["agents"] if a["id"] not in cur_agents]
    removed = [i for i in cur_agents if i not in {a["id"] for a in v["agents"]}]
    rekeyed = [a["name"] for a in v["agents"] if a["id"] in cur_agents and cur_agents[a["id"]] != a["token_sha256"]]
    notable = []
    if settings.get("share_password") != db.get_setting("share_password"):
        notable.append("Mật khẩu chia sẻ sẽ bị đổi" if "share_password" in settings else "Mật khẩu chia sẻ sẽ bị gỡ")
    if settings.get(notify.TOKEN_KEY) != db.get_setting(notify.TOKEN_KEY):
        notable.append("Bot token Telegram sẽ bị đổi" if notify.TOKEN_KEY in settings else "Bot token Telegram sẽ bị gỡ")
    if new_agents:
        notable.append("Máy in (agent) mới được thêm: " + ", ".join(new_agents[:10]))
    if rekeyed:
        notable.append("Agent đổi khóa (sẽ bị ngắt): " + ", ".join(rekeyed[:10]))
    if removed:
        notable.append(f"{len(removed)} agent hiện có sẽ bị gỡ")
    new_links = [i for i in v["links"] if i["chat_id"] not in cur_chats]
    if new_links:
        notable.append(f"{len(new_links)} liên kết Telegram mới")
    cur_inv = {r["id"] for r in db.q("SELECT id FROM invites")}
    new_inv = [i["name"] or i["id"] for i in v["invites"] if i["id"] not in cur_inv]
    if new_inv:
        notable.append("Link mời mới (ai có link đều vào được): " + ", ".join(new_inv[:10]))
    if "policy" in settings and _policy_norm(settings["policy"]) != _policy_norm(db.get_setting("policy")):
        notable.append("Chính sách in (duyệt, hạn mức, giờ cho phép…) sẽ bị thay đổi")
    created = v.get("created_at")
    if isinstance(created, (int, float)) and time.time() - created > 30 * 86400:
        notable.append(f"File sao lưu đã cũ ({int((time.time() - created) // 86400)} ngày): máy hoặc link mời đã thu hồi có thể quay lại")
    if foreign:
        notable.append("File này không phải do hub này tạo")
    return {"foreign": foreign, "notable": notable, "people": len(v["people"]), "invites": len(v["invites"]),
            "agents": len(v["agents"]), "telegram_links": len(v["links"]), "ignored_settings": v["ignored_settings"],
            "new_agents": len(new_agents), "new_telegram_links": len(new_links),
            "share_password_changes": settings.get("share_password") != db.get_setting("share_password"),
            "bot_token_changes": settings.get(notify.TOKEN_KEY) != db.get_setting(notify.TOKEN_KEY)}


def restore(data: dict, accept_foreign: bool = False, dry_run: bool = False) -> dict:
    """Overwrite configuration in one transaction and revoke every user session.
    dry_run: validate and return the summary of notable changes without touching anything."""
    v = validate(data)
    foreign = not is_ours(data)
    settings = dict(v["settings"])
    if v["policy"] is not None and "policy" not in settings:
        settings["policy"] = v["policy"]
    if not v["includes_secrets"]:  # backup made without secrets: keep the current ones
        for k in SETTINGS_SECRET_KEYS:
            cur = db.get_setting(k)
            if cur:
                settings[k] = cur
    summary = _summary(v, settings, foreign)
    if dry_run:
        return {"dry_run": True, **summary}
    if foreign and not accept_foreign:
        raise ForeignBackup("File này không phải do hub này tạo (thiếu hoặc sai chữ ký). Cần xác nhận thêm (accept_foreign) để khôi phục.")
    old_agents = {r["id"]: r["token_sha256"] for r in db.q("SELECT id, token_sha256 FROM agents WHERE id!='local'")}
    new_agents = {a["id"]: a["token_sha256"] for a in v["agents"]}
    with db._lock:
        c = db._conn
        c.execute("BEGIN IMMEDIATE")
        try:
            c.execute("DELETE FROM settings WHERE key NOT IN (%s)" % ",".join("?" * len(KEEP_ON_RESTORE)), KEEP_ON_RESTORE)
            for t in ("people", "invites", "telegram_links"):
                c.execute(f"DELETE FROM {t}")
            c.execute("DELETE FROM agents WHERE id!='local'")
            c.executemany("INSERT INTO settings(key,value) VALUES(?,?)", list(settings.items()))
            c.executemany("INSERT INTO people(id,name,created_at,disabled,daily_page_limit,last_seen) VALUES(:id,:name,:created_at,:disabled,:daily_page_limit,:last_seen)", v["people"])
            c.executemany("INSERT INTO invites(id,token_sha256,person_id,name,max_uses,uses,expires_at,created_at) "
                          "VALUES(:id,:token_sha256,:person_id,:name,:max_uses,:uses,:expires_at,:created_at)", v["invites"])
            now = time.time()
            for a in v["agents"]:
                c.execute("INSERT INTO agents(id,name,token_sha256,created_at) VALUES(?,?,?,?)",
                          (a["id"], a["name"], a["token_sha256"], now))
            c.executemany("INSERT INTO telegram_links(chat_id,person_id,created_at) VALUES(:chat_id,:person_id,:created_at)", v["links"])
            c.execute("DELETE FROM sessions WHERE role='user'")
            c.execute("DELETE FROM device_tokens WHERE role='user' AND owner LIKE 'p:%'")
            c.execute("DELETE FROM passkeys")
            c.execute("DELETE FROM passkey_challenges")
            # the epoch is kept across the restore and only ever moves forward
            cur = c.execute("SELECT value FROM settings WHERE key='share_epoch'").fetchone()
            c.execute("INSERT INTO settings(key,value) VALUES('share_epoch',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (str(int(cur[0] if cur and str(cur[0]).isdigit() else 0) + 1),))
            c.execute("COMMIT")
        except Exception as e:
            c.execute("ROLLBACK")
            if isinstance(e, BackupError):
                raise
            raise BackupError("Không khôi phục được (dữ liệu sao lưu bị lỗi hoặc trùng lặp); dữ liệu hiện tại được giữ nguyên")
    devicetokens.revoke_users(True)  # guest tokens (and any person tokens) from before the restore are void
    kick = [i for i, t in old_agents.items() if new_agents.get(i) != t]  # removed or re-keyed: drop live sockets
    return {"kick_agents": kick, **summary}
