"""Scanning (docs/CONTRACT-v8.md "Scanning"): agent-reported scanners, scan requests, result storage, retention."""
import json
import logging
import re
import time
import uuid
from pathlib import Path

from fastapi import HTTPException, Request

from . import audit, config, db, devicetokens, hub, policy, webpush

log = logging.getLogger("pfh.scans")

MAX_BYTES = 50 * 1024 * 1024
TIMEOUT = 180.0                       # a scan request that is not finished after 3 minutes fails
MAX_SCANNERS = 8
MAX_PER_OWNER = 30                    # stored results (24 h) per owner
RATE_PER_MIN = 6
RESOLUTIONS = (75, 100, 150, 200, 300, 400, 600, 1200)
MODES = ("Color", "Gray", "Lineart")
SOURCES = ("Flatbed", "ADF")
FORMATS = {"pdf": ("application/pdf", ".pdf", b"%PDF-"), "jpeg": ("image/jpeg", ".jpg", b"\xff\xd8\xff")}
ACTIVE = ("pending", "scanning", "uploading")
AGENT_STATES = ("scanning", "done", "failed")
BUSY = "Máy quét đang bận"
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]+")


def _text(v, n: int) -> str:
    return " ".join(_CTRL.sub(" ", str(v)).split())[:n]


# ---------------------------------------------------------------- scanners reported by agents
def clean_scanners(raw) -> list[dict]:
    """Validate the `scanners` list of an agent message: drops malformed items, caps sizes (never raises)."""
    out, seen = [], set()
    for s in raw[:MAX_SCANNERS * 2] if isinstance(raw, list) else []:
        if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not s["id"].strip():
            continue
        sid = _text(s["id"], 200)
        if not sid or sid in seen:
            continue

        def pick(key, allowed, conv=lambda x: x):
            vals = s.get(key) if isinstance(s.get(key), list) else []
            return [v for v in dict.fromkeys(conv(x) for x in vals[:20] if isinstance(x, (str, int)) and not isinstance(x, bool))
                    if v in allowed]
        sources = pick("sources", SOURCES, str) or ["Flatbed"]
        res = sorted(pick("resolutions", RESOLUTIONS, lambda x: int(x) if str(x).isdigit() else 0))
        modes = pick("modes", MODES, str)
        if not res or not modes:
            continue
        seen.add(sid)
        out.append({"id": sid, "name": _text(s.get("name") or sid, 100), "sources": sources, "resolutions": res, "modes": modes})
        if len(out) >= MAX_SCANNERS:
            break
    return out


def set_scanners(agent_id: str, raw) -> None:
    db.x("UPDATE agents SET scanners_json=? WHERE id=?", (json.dumps(clean_scanners(raw), ensure_ascii=False), agent_id))


def agent_scanners(row) -> list[dict]:
    try:
        v = json.loads(row["scanners_json"] or "[]")
    except (ValueError, KeyError, IndexError):
        return []
    return v if isinstance(v, list) else []


def allowed(p: dict) -> bool:
    """Admin always; named people by policy.allow_scan; guests by policy.guest_allow_scan."""
    if p["role"] == "admin":
        return True
    pol = policy.get()
    return bool(pol["allow_scan"] if p.get("person") else pol["guest_allow_scan"])


def listing() -> list[dict]:
    out = []
    for r in db.q("SELECT * FROM agents ORDER BY created_at"):
        online = hub.is_online(r["id"])
        for s in agent_scanners(r):
            out.append({"agent_id": r["id"], "agent_name": r["name"], "online": online, **s})
    return out


# ---------------------------------------------------------------- options
def normalize_options(raw, scanner: dict) -> dict:
    raw = dict(raw) if isinstance(raw, dict) else {}
    if isinstance(raw.get("resolution"), str) and raw["resolution"].isdigit():
        raw["resolution"] = int(raw["resolution"])

    def choose(key, allowed_vals, default, label):
        v = raw.get(key, default)
        if isinstance(v, bool) or v not in allowed_vals:
            raise HTTPException(400, f"{label} không hợp lệ cho máy quét này")
        return v
    return {"resolution": choose("resolution", scanner["resolutions"],
                                 300 if 300 in scanner["resolutions"] else scanner["resolutions"][0], "Độ phân giải"),
            "mode": choose("mode", scanner["modes"], "Color" if "Color" in scanner["modes"] else scanner["modes"][0], "Chế độ màu"),
            "source": choose("source", scanner["sources"], scanner["sources"][0], "Nguồn giấy"),
            "format": choose("format", tuple(FORMATS), "pdf", "Định dạng")}


def scan_dict(r) -> dict:
    opts = json.loads(r["options_json"])
    return {"id": r["id"], "agent_id": r["agent_id"], "scanner": r["scanner"], "scanner_name": r["scanner_name"],
            "state": "scanning" if r["state"] == "uploading" else r["state"], "error": r["error"], "options": opts, "format": opts.get("format", "pdf"),
            "mime": r["mime"], "size": r["size"], "created_at": r["created_at"], "updated_at": r["updated_at"],
            "ready": r["state"] == "done" and bool(r["file_path"])}


# ---------------------------------------------------------------- lifecycle
def expire_stuck(now: float | None = None) -> int:
    now = now or time.time()
    return db.x("UPDATE scans SET state='failed', error=?, updated_at=? WHERE state IN ('pending','scanning','uploading') AND created_at<?",
                ("Quá thời gian quét (3 phút), hãy thử lại", now, now - TIMEOUT))


def get_for(scan_id: str, p: dict):
    """Owner-scoped row (everyone, admin included, only reaches their own scans); 404 otherwise."""
    expire_stuck()
    r = db.q1("SELECT * FROM scans WHERE id=? AND owner=?", (scan_id, p["owner"]))
    if not r or r["created_at"] < time.time() - config.SCAN_TTL:
        raise HTTPException(404, "Không tìm thấy bản quét (có thể đã hết hạn)")
    return r


def list_for(p: dict) -> list[dict]:
    expire_stuck()
    rows = db.q("SELECT * FROM scans WHERE owner=? AND created_at>=? ORDER BY created_at DESC LIMIT 50",
                (p["owner"], time.time() - config.SCAN_TTL))
    return [scan_dict(r) for r in rows]


async def create(p: dict, agent_id: str, scanner_id: str, raw_opts) -> dict:
    if not allowed(p):
        raise HTTPException(403, "Bạn không có quyền quét tài liệu")
    agent = db.agent_by_id(agent_id)
    scanner = next((s for s in agent_scanners(agent) if s["id"] == scanner_id), None) if agent else None
    if not scanner:
        raise HTTPException(404, "Không tìm thấy máy quét")
    ws = hub.conns.get(agent_id)
    if ws is None:
        raise HTTPException(409, "Máy tính đang ngoại tuyến, chưa quét được")
    opts = normalize_options(raw_opts, scanner)
    if not devicetokens.rate_ok("scan:" + _rate_key(p["owner"]), RATE_PER_MIN):
        raise HTTPException(429, "Bạn quét quá nhanh, thử lại sau ít phút")
    expire_stuck()
    if db.q1("SELECT COUNT(*) AS n FROM scans WHERE owner=? AND created_at>=?", (p["owner"], time.time() - config.SCAN_TTL))["n"] >= MAX_PER_OWNER:
        raise HTTPException(429, "Có quá nhiều bản quét đang lưu, hãy xóa bớt")
    scan_id = uuid.uuid4().hex[:24]
    now = time.time()
    # No await between the busy check and the INSERT: two requests cannot both claim the scanner.
    if db.q1("SELECT 1 FROM scans WHERE agent_id=? AND scanner=? AND state IN ('pending','scanning','uploading')", (agent_id, scanner_id)):
        raise HTTPException(409, BUSY)
    db.x("INSERT INTO scans(id,owner,agent_id,scanner,scanner_name,options_json,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
         (scan_id, p["owner"], agent_id, scanner_id, scanner["name"], json.dumps(opts), "pending", now, now))
    try:
        await ws.send_json({"type": "scan", "scan_id": scan_id, "scanner": scanner_id, "options": opts})
    except Exception:
        db.x("DELETE FROM scans WHERE id=?", (scan_id,))
        raise HTTPException(409, "Máy tính đang ngoại tuyến, chưa quét được")
    audit.log(audit.actor_of(p), "scan_start", scan_id, f"{scanner['name']} {opts['resolution']}dpi {opts['format']}")
    return scan_dict(db.q1("SELECT * FROM scans WHERE id=?", (scan_id,)))


def _rate_key(owner: str) -> str:
    return owner if owner == "admin" or owner.startswith("p:") else "guest"


def _finish(scan_id: str) -> None:
    r = db.q1("SELECT owner, scanner_name FROM scans WHERE id=?", (scan_id,))
    if r:
        webpush.to_owner(r["owner"], "Đã quét xong", f"Bản quét từ {_text(r['scanner_name'], 40)} đã sẵn sàng.",
                         "/#/scan", tag=f"scan-{scan_id}")
        audit.log(r["owner"] if r["owner"] == "admin" or r["owner"].startswith("p:") else "guest", "scan_done", scan_id)


def on_status(agent_id: str, msg: dict) -> bool:
    """WS scan_status from the agent. Returns True if the row changed."""
    sid, st = msg.get("scan_id"), msg.get("state")
    if not isinstance(sid, str) or st not in AGENT_STATES:
        return False
    r = db.q1("SELECT * FROM scans WHERE id=? AND agent_id=?", (sid, agent_id))
    if not r:
        return False
    now = time.time()
    if st == "scanning":
        return db.x("UPDATE scans SET state='scanning', updated_at=? WHERE id=? AND state='pending'", (now, sid)) > 0
    if st == "failed":
        err = _text(msg.get("error") or "Quét không thành công", 200)
        n = db.x("UPDATE scans SET state='failed', error=?, updated_at=? WHERE id=? AND state IN ('pending','scanning')", (err, now, sid))
        if n and r["file_path"]:
            Path(r["file_path"]).unlink(missing_ok=True)
        return n > 0
    # done: the file must already be uploaded (the upload endpoint finalises; this is the idempotent confirmation)
    if r["state"] == "done":
        return False
    if r["state"] in ACTIVE and not r["file_path"]:
        return db.x("UPDATE scans SET state='failed', error=?, updated_at=? WHERE id=? AND state IN ('pending','scanning')",
                    ("Không nhận được ảnh quét từ máy tính", now, sid)) > 0
    return False


async def receive(agent: dict, scan_id: str, request: Request) -> dict:
    """Agent upload of the finished scan: raw body, Content-Type must match the requested format."""
    expire_stuck()
    r = db.q1("SELECT * FROM scans WHERE id=? AND agent_id=? AND state IN ('pending','scanning')", (scan_id, agent["id"]))
    if not r:
        raise HTTPException(404, "Không có yêu cầu quét này")
    mime, ext, magic = FORMATS[json.loads(r["options_json"]).get("format", "pdf")]
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype != mime:
        raise HTTPException(415, f"Cần Content-Type {mime}")
    cl = request.headers.get("content-length", "")
    if cl.isdigit() and int(cl) > MAX_BYTES:
        raise HTTPException(413, "Ảnh quét quá lớn (tối đa 50 MB)")
    # Claim the row first: only one upload per scan proceeds, a duplicate/concurrent one gets 409 and touches no file.
    if not db.x("UPDATE scans SET state='uploading', updated_at=? WHERE id=? AND agent_id=? AND state IN ('pending','scanning')",
                (time.time(), scan_id, agent["id"])):
        raise HTTPException(409, "Bản quét này đang được tải lên hoặc đã kết thúc")
    prev_state = r["state"]
    config.SCANS_DIR.mkdir(parents=True, exist_ok=True)
    part = config.SCANS_DIR / f"{scan_id}.{uuid.uuid4().hex}.part"
    dest = config.SCANS_DIR / f"{scan_id}{ext}"
    size = 0
    created = False
    try:
        with part.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, "Ảnh quét quá lớn (tối đa 50 MB)")
                f.write(chunk)
        with part.open("rb") as f:
            head = f.read(8)
        if size == 0 or not head.startswith(magic):
            raise HTTPException(400, "Nội dung không đúng định dạng đã yêu cầu")
        part.replace(dest)
        created = True
        n = db.x("UPDATE scans SET state='done', file_path=?, mime=?, size=?, updated_at=? WHERE id=? AND state='uploading'",
                 (str(dest), mime, size, time.time(), scan_id))
        if not n:  # timed out / deleted while uploading
            raise HTTPException(409, "Yêu cầu quét đã kết thúc")
    except BaseException:
        part.unlink(missing_ok=True)
        if created:
            dest.unlink(missing_ok=True)
        db.x("UPDATE scans SET state=?, updated_at=? WHERE id=? AND state='uploading'", (prev_state, time.time(), scan_id))
        raise
    _finish(scan_id)
    return {"ok": True, "size": size}


def remove_files(scan_id: str) -> None:
    for f in config.SCANS_DIR.glob(f"{scan_id}*"):
        f.unlink(missing_ok=True)


async def delete(scan_id: str, p: dict) -> None:
    r = get_for(scan_id, p)
    db.x("DELETE FROM scans WHERE id=?", (scan_id,))
    remove_files(scan_id)
    if r["state"] in ACTIVE:  # best effort: tell the agent to stop
        ws = hub.conns.get(r["agent_id"])
        if ws is not None:
            try:
                await ws.send_json({"type": "scan_cancel", "scan_id": scan_id})
            except Exception:
                pass


def purge(now: float | None = None) -> None:
    """Retention: scans and their files live 24 h; stuck requests fail; orphan files go."""
    now = now or time.time()
    expire_stuck(now)
    cutoff = now - config.SCAN_TTL
    for r in db.q("SELECT id FROM scans WHERE created_at<?", (cutoff,)):
        remove_files(r["id"])
    db.x("DELETE FROM scans WHERE created_at<?", (cutoff,))
    try:
        for p in config.SCANS_DIR.glob("*"):
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink()
            except OSError:
                pass
    except OSError:
        pass
