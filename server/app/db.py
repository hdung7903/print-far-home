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
"""

TERMINAL = ("completed", "failed", "canceled")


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
        _conn = sqlite3.connect(config.DATA_DIR / "pfh.db", check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(SCHEMA)
        cols = {r["name"] for r in _conn.execute("PRAGMA table_info(jobs)")}
        if "pages" not in cols:
            _conn.execute("ALTER TABLE jobs ADD COLUMN pages INTEGER NOT NULL DEFAULT 1")


def q(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    with _lock:
        return _conn.execute(sql, args).fetchall()


def q1(sql: str, args: tuple = ()):
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql: str, args: tuple = ()) -> int:
    with _lock:
        return _conn.execute(sql, args).rowcount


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
            "pages": r["pages"]}


def upload_dict(r) -> dict:
    return {"id": r["id"], "filename": r["filename"], "size": r["size"], "source_type": r["source_type"],
            "pages": r["pages"], "first_page_orientation": r["orientation"], "created_at": r["created_at"],
            "expires_at": r["expires_at"]}
