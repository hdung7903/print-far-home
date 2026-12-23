"""Agent self-update (docs/CONTRACT-v6.md part C): bundled version detection, update push, results."""
import hashlib
import logging
import re
import tarfile
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import audit, auth, config, db, hub

log = logging.getLogger("pfh.agentupdate")
router = APIRouter(dependencies=[Depends(auth.require_admin)])

SETTING = "agent_auto_update"
BACKOFF = 6 * 3600  # do not auto-push again this long after a failed update
LOCAL_ID = "local"  # built-in agent ships inside the hub image: updated with the hub, never pushed
_VER = re.compile(r"^\s*(?:Version:|version\s*=|__version__\s*=)\s*[\"']?([0-9][0-9A-Za-z.+-]*)", re.M)
_cache: dict = {"key": None, "val": ("", "")}
_base: dict[str, str] = {}  # agent_id -> http(s) base URL the agent connected through
_ok_from: dict[str, tuple[str, float]] = {}  # agent_id -> (version it ran, when) of its last "update ok" report
SAME_VERSION_WINDOW = 3600.0  # back on the old version this soon after reporting success = broken install


def auto_update_enabled() -> bool:
    return (db.get_setting(SETTING) or "true") != "false"


def parse_version(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", (v or "").split("+")[0].split("-")[0])[:4])


def is_newer(bundled: str, current: str) -> bool:
    b, c = parse_version(bundled), parse_version(current)
    return bool(b) and bool(c) and b > c


def _version_from_tar(p) -> str:
    with tarfile.open(p, "r:gz") as t:
        best = ""
        for m in t:
            n = m.name.split("/", 1)[-1]
            if n in ("PKG-INFO", "pyproject.toml", "pfh_agent/__init__.py") and m.isfile() and m.size < 200000:
                hit = _VER.search(t.extractfile(m).read().decode("utf-8", "replace"))
                if hit and (n == "PKG-INFO" or not best):
                    best = hit.group(1)
                    if n == "PKG-INFO":
                        break
        return best


def bundled() -> tuple[str, str]:
    """(version, sha256) of AGENT_DIST/pfh_agent.tar.gz; ('', '') when absent. Cached by mtime."""
    tar = config.AGENT_DIST / "pfh_agent.tar.gz"
    try:
        key = (tar.stat().st_mtime, tar.stat().st_size)
    except OSError:
        return "", ""
    if _cache["key"] == key:
        return _cache["val"]
    sha = hashlib.sha256(tar.read_bytes()).hexdigest()
    # The version inside the package itself is authoritative; VERSION (written by the build) must agree with it.
    try:
        ver = _version_from_tar(tar)
    except (tarfile.TarError, OSError, EOFError):
        ver = ""
    if ver:
        try:
            vf = (config.AGENT_DIST / "VERSION").read_text().strip()
        except OSError:
            vf = ""
        if vf and vf != ver:
            log.error("VERSION (%s) khác version trong gói agent (%s): không đẩy cập nhật", vf, ver)
            ver = ""
    _cache["key"], _cache["val"] = key, (ver, sha)
    return ver, sha


_WHEEL = re.compile(r"^pfh_agent-([0-9][0-9A-Za-z.+]*)-py3-none-any\.whl$")
_wcache: dict = {"key": None, "val": ("", "")}


def wheel() -> tuple[str, str]:
    """(filename, sha256) of the newest pfh_agent-*.whl in AGENT_DIST; ('', '') when absent. Cached by mtime."""
    best = None
    try:
        for f in config.AGENT_DIST.iterdir():
            if _WHEEL.match(f.name) and f.is_file():
                st = f.stat()
                if best is None or st.st_mtime > best[0]:
                    best = (st.st_mtime, st.st_size, f)
    except OSError:
        return "", ""
    if best is None:
        return "", ""
    key = (best[2].name, best[0], best[1])
    if _wcache["key"] != key:
        _wcache["key"], _wcache["val"] = key, (best[2].name, hashlib.sha256(best[2].read_bytes()).hexdigest())
    return _wcache["val"]


def is_wheel_name(name: str) -> bool:
    return bool(_WHEEL.match(name))


SIG_SUFFIXES = (".sig", ".manifest.json")
MAX_SIG_BYTES = 8192


def is_signature_name(name: str) -> bool:
    """<wheel>.sig / <wheel>.manifest.json, written at build time by scripts/sign-wheel.py."""
    return any(name.endswith(x) and _WHEEL.match(name[:-len(x)]) for x in SIG_SUFFIXES)


def signature(wname: str) -> tuple[str, str]:
    """(manifest, signature) texts for wheel `wname`; ('', '') unless both files exist and are small text.
    The hub never verifies them (it holds no trust anchor): agents do, against keys embedded in the agent."""
    try:
        m = (config.AGENT_DIST / (wname + ".manifest.json")).read_bytes()
        s = (config.AGENT_DIST / (wname + ".sig")).read_bytes()
        if len(m) > MAX_SIG_BYTES or len(s) > MAX_SIG_BYTES:
            return "", ""
        return m.decode("utf-8"), s.decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return "", ""


def base_url(ws) -> str:
    if config.PUBLIC_URL:
        return config.PUBLIC_URL.rstrip("/")
    h = ws.headers
    proto = (h.get("x-forwarded-proto") or ws.url.scheme or "http").split(",")[0].strip()
    proto = "https" if proto in ("wss", "https") else "http"
    host = (h.get("x-forwarded-host") or h.get("host") or "").split(",")[0].strip()
    return f"{proto}://{host}" if host else ""


def update_message(aid: str, force: bool = False) -> dict | None:
    ver, sha = bundled()
    base = _base.get(aid, "")
    if not ver or not sha or not base:
        return None
    # "url"/"sha256" (tarball) only serve old agents; new agents ignore url and derive the wheel URL from their own server
    m = {"type": "update", "version": ver, "url": base + "/agent/pfh_agent.tar.gz", "sha256": sha}
    wname, wsha = wheel()
    if wname and wname == "pfh_agent-%s-py3-none-any.whl" % ver:
        m["wheel"], m["wheel_sha256"] = wname, wsha
        man, sig = signature(wname)
        m["signed"] = bool(man and sig)
        if m["signed"]:
            m["manifest"], m["signature"] = man, sig
    if force:
        m["force"] = True
    return m


def info(row) -> dict:
    """Update fields for GET /api/agents."""
    ver, _ = bundled()
    keys = row.keys()
    return {"bundled_version": ver,
            "update_available": row["id"] != LOCAL_ID and is_newer(ver, row["version"]),
            "last_update_at": row["last_update_at"] if "last_update_at" in keys else None,
            "last_update_error": (row["last_update_error"] if "last_update_error" in keys else "") or ""}


async def on_hello(aid: str, ws, version: str) -> None:
    base = base_url(ws)
    if base:
        _base[aid] = base
    if aid == LOCAL_ID or not auto_update_enabled():
        return
    ver, _ = bundled()
    if not is_newer(ver, version):
        return
    row = db.agent_by_id(aid)
    prev = _ok_from.get(aid)
    if prev and prev[0] == version and time.time() - prev[1] < SAME_VERSION_WINDOW:
        # it said "updated" yet came back on the old version: stop pushing (would loop) until BACKOFF passes
        _ok_from.pop(aid, None)
        db.x("UPDATE agents SET last_update_at=?, last_update_error=? WHERE id=?",
             (time.time(), "Agent báo đã cập nhật nhưng vẫn chạy bản %s" % version[:30], aid))
        return
    if row and row["last_update_error"] and time.time() - (row["last_update_at"] or 0) < BACKOFF:
        return
    msg = update_message(aid)
    if msg:
        try:
            await ws.send_json(msg)
            audit.log("hub", "agent_update_push", aid, f"{version} -> {ver} (tự động)")
        except Exception:
            log.exception("update push failed")


def on_result(aid: str, msg: dict) -> None:
    if msg.get("deferred"):
        return
    ok = msg.get("ok") is True
    err = "" if ok else (str(msg.get("error", "")) or "Cập nhật lỗi")[:300]
    row = db.agent_by_id(aid)
    if ok and row:
        _ok_from[aid] = (row["version"], time.time())
    else:
        _ok_from.pop(aid, None)
    db.x("UPDATE agents SET last_update_at=?, last_update_error=? WHERE id=?", (time.time(), err, aid))
    log.info("agent %s update_result ok=%s version=%s %s", aid, ok, str(msg.get("version", ""))[:30], err)


class AutoBody(BaseModel):
    enabled: bool


@router.get("/api/settings/agent-update")
def get_agent_update():
    return {"auto_update": auto_update_enabled(), "bundled_version": bundled()[0]}


@router.put("/api/settings/agent-auto-update")
def put_auto_update(body: AutoBody):
    db.set_setting(SETTING, "true" if body.enabled else "false")
    audit.log("admin", "agent_auto_update", "", "bật" if body.enabled else "tắt")
    return {"auto_update": body.enabled}


@router.post("/api/agents/{agent_id}/update")
async def update_now(agent_id: str):
    row = db.agent_by_id(agent_id)
    if not row:
        raise HTTPException(404, "Không tìm thấy máy")
    if agent_id == LOCAL_ID:
        raise HTTPException(400, "Agent tích hợp được cập nhật cùng ứng dụng")
    ws = hub.conns.get(agent_id)
    if ws is None:
        raise HTTPException(409, "Máy đang ngoại tuyến")
    ver, _ = bundled()
    if not ver:
        raise HTTPException(400, "Máy chủ chưa có gói agent để cập nhật")
    if not is_newer(ver, row["version"]):
        raise HTTPException(409, "Agent đã là bản mới nhất")
    msg = update_message(agent_id, force=True)
    if not msg:
        raise HTTPException(409, "Chưa biết địa chỉ máy chủ; thử lại sau khi agent kết nối lại")
    try:
        await ws.send_json(msg)
    except Exception:
        raise HTTPException(409, "Máy đang ngoại tuyến")
    audit.log("admin", "agent_update_push", agent_id, f"{row['version']} -> {ver}")
    return {"ok": True, "version": ver}
