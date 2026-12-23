import hashlib
import json
import sqlite3
import threading
import time

from . import config

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, token_sha256 TEXT NOT NULL UNIQUE,
  hostname TEXT NOT NULL DEFAULT '', os TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '',
  last_seen REAL, created_at REAL NOT NULL, printers_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0,
  agent_id TEXT NOT NULL, agent_name TEXT NOT NULL DEFAULT '', printer_id TEXT NOT NULL,
  options_json TEXT NOT NULL, status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, updated_at REAL NOT NULL, file_path TEXT);
CREATE INDEX IF NOT EXISTS jobs_agent ON jobs(agent_id, status);
CREATE INDEX IF NOT EXISTS jobs_created ON jobs(created_at);
CREATE TABLE IF NOT EXISTS uploads (
  id TEXT PRIMARY KEY, filename TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0, source_type TEXT NOT NULL,
  pages INTEGER NOT NULL, orientation TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL,
  file_path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  token_sha256 TEXT PRIMARY KEY, pw_fp TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS device_tokens (
  id TEXT PRIMARY KEY, token_sha256 TEXT NOT NULL UNIQUE, owner TEXT NOT NULL, role TEXT NOT NULL,
  label TEXT NOT NULL, created_at REAL NOT NULL, last_used_at REAL, created_by_owner TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS people (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at REAL NOT NULL, disabled INTEGER NOT NULL DEFAULT 0,
  daily_page_limit INTEGER, last_seen REAL);
CREATE TABLE IF NOT EXISTS invites (
  id TEXT PRIMARY KEY, token_sha256 TEXT NOT NULL UNIQUE, person_id TEXT, name TEXT NOT NULL,
  max_uses INTEGER NOT NULL DEFAULT 1, uses INTEGER NOT NULL DEFAULT 0, expires_at REAL, created_at REAL NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
CREATE TABLE IF NOT EXISTS telegram_links (
  chat_id INTEGER PRIMARY KEY, person_id TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS telegram_jobs (
  job_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS push_subs (
  endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL, auth TEXT NOT NULL, owner TEXT NOT NULL, role TEXT NOT NULL,
  pw_fp TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS push_owner ON push_subs(owner);
CREATE TABLE IF NOT EXISTS scans (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, agent_id TEXT NOT NULL, scanner TEXT NOT NULL, scanner_name TEXT NOT NULL DEFAULT '',
  options_json TEXT NOT NULL, state TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', file_path TEXT NOT NULL DEFAULT '',
  mime TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS scans_owner ON scans(owner, created_at);
CREATE TABLE IF NOT EXISTS telegram_printed (
  upload_id TEXT PRIMARY KEY, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS passkeys (
  id TEXT PRIMARY KEY, credential_id TEXT NOT NULL UNIQUE, public_key BLOB NOT NULL,
  sign_count INTEGER NOT NULL DEFAULT 0, identity TEXT NOT NULL, owner TEXT NOT NULL,
  share_epoch INTEGER NOT NULL DEFAULT 0, label TEXT NOT NULL DEFAULT '', user_handle TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, last_used_at REAL);
CREATE INDEX IF NOT EXISTS passkeys_identity ON passkeys(identity);
CREATE TABLE IF NOT EXISTS passkey_challenges (
  challenge TEXT PRIMARY KEY, kind TEXT NOT NULL, bind TEXT NOT NULL DEFAULT '', user_handle TEXT NOT NULL DEFAULT '',
  expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS printer_pause (
  agent_id TEXT NOT NULL, printer_id TEXT NOT NULL, paused_at REAL NOT NULL, PRIMARY KEY(agent_id, printer_id));
CREATE TABLE IF NOT EXISTS alert_dedupe (
  kind TEXT NOT NULL, subject TEXT NOT NULL, sent_at REAL NOT NULL, window REAL NOT NULL, PRIMARY KEY(kind, subject));
"""

TERMINAL = ("completed", "failed", "canceled")
PENDING = "pending_approval"


def sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def init() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        config.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        config.TMP_DIR.mkdir(parents=True, exist_ok=True)
        config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        config.SCANS_DIR.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(config.DATA_DIR / "pfh.db", check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(SCHEMA)
        for table, col, ddl in (("jobs", "pages", "INTEGER NOT NULL DEFAULT 1"),
                                ("jobs", "owner", "TEXT NOT NULL DEFAULT ''"),
                                ("uploads", "owner", "TEXT NOT NULL DEFAULT ''"),
                                ("uploads", "office", "TEXT NOT NULL DEFAULT ''"),
                                ("sessions", "role", "TEXT NOT NULL DEFAULT 'admin'"),
                                ("sessions", "owner", "TEXT NOT NULL DEFAULT ''"),
                                ("sessions", "person_id", "TEXT"),
                                ("jobs", "person_name", "TEXT NOT NULL DEFAULT ''"),
                                ("jobs", "pages_estimate", "INTEGER NOT NULL DEFAULT 0"),
                                ("jobs", "reject_reason", "TEXT NOT NULL DEFAULT ''"),
                                ("agents", "last_update_at", "REAL"),
                                ("agents", "last_update_error", "TEXT NOT NULL DEFAULT ''"),
                                ("agents", "printer_status_json", "TEXT NOT NULL DEFAULT '{}'"),
                                ("jobs", "queue_pos", "REAL NOT NULL DEFAULT 0"),
                                ("agents", "scanners_json", "TEXT NOT NULL DEFAULT '[]'"),
                                ("device_tokens", "pw_fp", "TEXT")):
            if col not in {r["name"] for r in _conn.execute(f"PRAGMA table_info({table})")}:
                _conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        _conn.execute("UPDATE jobs SET person_name='Quản trị' WHERE person_name='' AND owner='admin'")
        _conn.execute("UPDATE jobs SET person_name='Khách' WHERE person_name='' AND owner NOT IN ('admin','') AND owner NOT LIKE 'p:%'")
        _conn.execute("UPDATE jobs SET pages_estimate=pages WHERE pages_estimate=0")
        _conn.execute("CREATE INDEX IF NOT EXISTS jobs_owner ON jobs(owner, created_at)")


def q(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    with _lock:
        return _conn.execute(sql, args).fetchall()


def q1(sql: str, args: tuple = ()):
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql: str, args: tuple = ()) -> int:
    with _lock:
        return _conn.execute(sql, args).rowcount


# settings
def get_setting(key: str) -> str | None:
    r = q1("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else None


def set_setting(key: str, value: str) -> None:
    x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def del_setting(key: str) -> None:
    x("DELETE FROM settings WHERE key=?", (key,))


# agents
def agent_by_token(token: str):
    return q1("SELECT * FROM agents WHERE token_sha256=?", (sha(token),))


def agent_by_id(agent_id: str):
    return q1("SELECT * FROM agents WHERE id=?", (agent_id,))


def upsert_agent(agent_id: str, name: str, token: str) -> None:
    with _lock:
        if agent_by_id(agent_id):
            x("UPDATE agents SET name=?, token_sha256=? WHERE id=?", (name, sha(token), agent_id))
        else:
            x("INSERT INTO agents(id,name,token_sha256,created_at) VALUES(?,?,?,?)",
              (agent_id, name, sha(token), time.time()))


def job_dict(r) -> dict:
    return {"id": r["id"], "kind": r["kind"], "filename": r["filename"], "size": r["size"],
            "agent_id": r["agent_id"], "agent_name": r["agent_name"], "printer_id": r["printer_id"],
            "options": json.loads(r["options_json"]), "status": r["status"], "message": r["message"],
            "created_at": r["created_at"], "updated_at": r["updated_at"],
            "pages": r["pages"], "person_name": r["person_name"], "pages_estimate": r["pages_estimate"],
            "reject_reason": r["reject_reason"]}


def _office_json(r):
    try:
        return json.loads(r["office"]) if r["office"] else None
    except (KeyError, IndexError, ValueError):
        return None


def upload_dict(r) -> dict:
    return {"id": r["id"], "filename": r["filename"], "size": r["size"], "source_type": r["source_type"],
            "pages": r["pages"], "first_page_orientation": r["orientation"], "created_at": r["created_at"],
            "expires_at": r["expires_at"], "office": _office_json(r)}
