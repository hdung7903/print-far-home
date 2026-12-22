"""Backup / restore of configuration (docs/CONTRACT-v6.md s.B). Sessions, files and jobs are never included."""
import time

from . import db, devicetokens, notify

VERSION = 1
MAX_BYTES = 2 * 1024 * 1024
SETTINGS_SECRET_KEYS = (notify.TOKEN_KEY,)


class BackupError(ValueError):
    """Message is shown to the admin."""


def build(secrets: bool = True) -> dict:
    now = time.time()
    settings = {r["key"]: r["value"] for r in db.q("SELECT key, value FROM settings ORDER BY key")}
    if not secrets:
        for k in SETTINGS_SECRET_KEYS:
            settings.pop(k, None)
    return {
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


def _num(v, label: str, none_ok: bool = True):
    if v is None and none_ok:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise BackupError(f"Giá trị '{label}' không hợp lệ")
    return v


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
    people = [{"id": _s(i.get("id"), "people.id", 40), "name": _s(i.get("name"), "people.name", 100),
               "created_at": _num(i.get("created_at", time.time()), "created_at", False),
               "disabled": 1 if i.get("disabled") else 0,
               "daily_page_limit": _num(i.get("daily_page_limit"), "daily_page_limit"),
               "last_seen": _num(i.get("last_seen"), "last_seen")} for i in _list(data, "people")]
    pids = {p["id"] for p in people}
    if len(pids) != len(people):
        raise BackupError("Trùng mã người dùng")
    invites = [{"id": _s(i.get("id"), "invites.id", 40), "token_sha256": _s(i.get("token_sha256"), "invites.token", 64),
                "person_id": i.get("person_id") if i.get("person_id") in pids else None,
                "name": _s(i.get("name"), "invites.name", 100), "max_uses": int(_num(i.get("max_uses", 1), "max_uses", False)),
                "uses": int(_num(i.get("uses", 0), "uses", False)), "expires_at": _num(i.get("expires_at"), "expires_at"),
                "created_at": _num(i.get("created_at", time.time()), "created_at", False)} for i in _list(data, "invites")]
    agents = [{"id": _s(i.get("id"), "agents.id", 40), "name": _s(i.get("name"), "agents.name", 100),
               "token_sha256": _s(i.get("token_sha256"), "agents.token", 64)}
              for i in _list(data, "agents") if i.get("id") != "local"]
    links = [{"chat_id": int(_num(i.get("chat_id"), "chat_id", False)), "person_id": i.get("person_id"),
              "created_at": _num(i.get("created_at", time.time()), "created_at", False)}
             for i in _list(data, "telegram_links") if i.get("person_id") in pids]
    return {"settings": settings, "people": people, "invites": invites, "agents": agents, "links": links,
            "includes_secrets": bool(data.get("includes_secrets", True)), "policy": data.get("policy")}


def restore(data: dict) -> dict:
    """Overwrite configuration in one transaction and revoke every user session."""
    v = validate(data)
    settings = dict(v["settings"])
    if isinstance(v["policy"], dict) and "policy" not in settings:
        import json
        settings["policy"] = json.dumps(v["policy"])
    if not v["includes_secrets"]:  # backup made without secrets: keep the current ones
        for k in SETTINGS_SECRET_KEYS:
            cur = db.get_setting(k)
            if cur:
                settings[k] = cur
    old_agents = {r["id"]: r["token_sha256"] for r in db.q("SELECT id, token_sha256 FROM agents WHERE id!='local'")}
    new_agents = {a["id"]: a["token_sha256"] for a in v["agents"]}
    with db._lock:
        c = db._conn
        c.execute("BEGIN IMMEDIATE")
        try:
            for t in ("settings", "people", "invites", "telegram_links"):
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
            c.execute("COMMIT")
        except Exception as e:
            c.execute("ROLLBACK")
            if isinstance(e, BackupError):
                raise
            raise BackupError("Không khôi phục được (dữ liệu sao lưu bị lỗi hoặc trùng lặp); dữ liệu hiện tại được giữ nguyên")
    devicetokens.revoke_users(True)  # guest tokens (and any person tokens) from before the restore are void
    kick = [i for i, t in old_agents.items() if new_agents.get(i) != t]  # removed or re-keyed: drop live sockets
    return {"kick_agents": kick, "people": len(v["people"]), "invites": len(v["invites"]), "agents": len(v["agents"]),
            "telegram_links": len(v["links"])}
