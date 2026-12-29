"""Web Push (docs/CONTRACT-v7.md "Web Push"). VAPID (RFC 8292) + aes128gcm payload encryption (RFC 8291) on top of
`cryptography` + httpx: the code is ~100 lines, and pywebpush would add requests/py-vapid/http-ece and follows redirects by
default. Pushes only ever go to allowlisted push-service hosts, without redirects, from a small background pool."""
import base64
import json
import logging
import os
import re
import secrets
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import config, db

log = logging.getLogger("pfh.webpush")

MAX_PER_OWNER = 5
TIMEOUT = 10.0
HOST_RE = re.compile(r"^(?:[a-z0-9-]+\.push\.apple\.com|fcm\.googleapis\.com|[a-z0-9.-]+\.notify\.windows\.com|"
                     r"updates\.push\.services\.mozilla\.com)$")
_B64 = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")
# job-less admin alerts worth a push (the Telegram kinds)
ADMIN_KINDS = {"pending_approval", "printer", "printer_ok", "agent_offline", "job_failed", "pairing", "malware", "av_down"}

_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="pfh-push")
_key: ec.EllipticCurvePrivateKey | None = None
_klock = threading.Lock()


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ---- VAPID key
def _load_pem(data: bytes) -> ec.EllipticCurvePrivateKey:
    k = serialization.load_pem_private_key(data, None)
    if not isinstance(k, ec.EllipticCurvePrivateKey) or k.curve.name != "secp256r1":
        raise ValueError("VAPID key must be P-256")
    return k


def private_key() -> ec.EllipticCurvePrivateKey:
    global _key
    with _klock:
        if _key is not None:
            return _key
        env = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
        if env:
            try:
                if "BEGIN" in env:
                    _key = _load_pem(env.replace("\\n", "\n").encode())
                else:
                    _key = ec.derive_private_key(int.from_bytes(unb64u(env), "big"), ec.SECP256R1())
                return _key
            except Exception:
                log.warning("VAPID_PRIVATE_KEY is invalid; using a generated key")
        f = config.DATA_DIR / "vapid_private.pem"
        try:
            _key = _load_pem(f.read_bytes())
            return _key
        except (OSError, ValueError):
            pass
        _key = ec.generate_private_key(ec.SECP256R1())
        try:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
        except OSError:
            log.warning("cannot persist the VAPID key; subscriptions break on restart")
        return _key


def reset_key() -> None:
    global _key
    with _klock:
        _key = None


def public_key() -> str:
    """Application server key for pushManager.subscribe (base64url, uncompressed point)."""
    return b64u(private_key().public_key().public_bytes(serialization.Encoding.X962,
                                                         serialization.PublicFormat.UncompressedPoint))


def subject() -> str:
    return config.VAPID_SUBJECT or (config.PUBLIC_URL if config.PUBLIC_URL.startswith("https://") else "mailto:admin@localhost")


def _jwt(aud: str) -> str:
    seg = lambda o: b64u(json.dumps(o, separators=(",", ":")).encode())
    u = urlsplit(aud)
    port = u.port
    aud = f"{u.scheme}://{u.hostname.lower()}" + (f":{port}" if port and port != 443 else "")
    msg = f"{seg({'typ': 'JWT', 'alg': 'ES256'})}.{seg({'aud': aud, 'exp': int(time.time()) + 12 * 3600, 'sub': subject()})}"
    r, s = decode_dss_signature(private_key().sign(msg.encode(), ec.ECDSA(hashes.SHA256())))
    return f"{msg}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


# ---- validation
def endpoint_ok(endpoint: object) -> bool:
    if not isinstance(endpoint, str) or len(endpoint) > 1000:
        return False
    try:
        u = urlsplit(endpoint)
        port = u.port
    except ValueError:
        return False
    return (u.scheme == "https" and bool(u.hostname) and HOST_RE.match(u.hostname) is not None and not u.username
            and not u.password and port in (None, 443) and not u.fragment)


def parse_subscription(sub: object) -> tuple[str, str, str] | None:
    """(endpoint, p256dh, auth) or None when the PushSubscription JSON is not acceptable."""
    if not isinstance(sub, dict) or not endpoint_ok(sub.get("endpoint")):
        return None
    keys = sub.get("keys")
    if not isinstance(keys, dict):
        return None
    p, a = keys.get("p256dh"), keys.get("auth")
    if not (isinstance(p, str) and isinstance(a, str) and _B64.match(p) and _B64.match(a)):
        return None
    try:
        if len(unb64u(p)) != 65 or unb64u(p)[0] != 4 or len(unb64u(a)) != 16:
            return None
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(p))
    except Exception:
        return None
    u = urlsplit(sub["endpoint"])
    endpoint = f"https://{u.hostname.lower()}{u.path}" + (f"?{u.query}" if u.query else "")
    return endpoint, p.rstrip("="), a.rstrip("=")


# ---- storage
def subscribe(owner: str, role: str, endpoint: str, p256dh: str, auth: str) -> bool:
    """False when owner/global cap reached or endpoint keys differ during rebinding."""
    from . import auth as authmod
    with db._lock:
        have = db.q1("SELECT owner FROM push_subs WHERE endpoint=?", (endpoint,))
        existing = db.q1("SELECT owner,p256dh,auth FROM push_subs WHERE endpoint=?", (endpoint,))
        if existing and existing["owner"] != owner and (existing["p256dh"] != p256dh or existing["auth"] != auth):
            return False
        if not have and db.q1("SELECT COUNT(*) AS n FROM push_subs")["n"] >= 500:
            return False
        if not have or have["owner"] != owner:
            if db.q1("SELECT COUNT(*) AS n FROM push_subs WHERE owner=?", (owner,))["n"] >= MAX_PER_OWNER:
                return False
        db.x("INSERT INTO push_subs(endpoint,p256dh,auth,owner,role,pw_fp,created_at) VALUES(?,?,?,?,?,?,?) "
             "ON CONFLICT(endpoint) DO UPDATE SET p256dh=excluded.p256dh, auth=excluded.auth, owner=excluded.owner, "
             "role=excluded.role, pw_fp=excluded.pw_fp", (endpoint, p256dh, auth, owner, role,
                                                         authmod._pw_fp() if role == "admin" else "", time.time()))
    return True


def unsubscribe(owner: str, endpoint: str) -> bool:
    return db.x("DELETE FROM push_subs WHERE endpoint=? AND owner=?", (endpoint, owner)) > 0


def has_subscription(owner: str) -> bool:
    return db.q1("SELECT 1 FROM push_subs WHERE owner=?", (owner,)) is not None


# ---- sending
def encrypt(payload: bytes, p256dh: str, auth: str) -> bytes:
    ua_pub = unb64u(p256dh)
    eph = ec.generate_private_key(ec.SECP256R1())
    as_pub = eph.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    secret = eph.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    ikm = HKDF(hashes.SHA256(), 32, unb64u(auth), b"WebPush: info\0" + ua_pub + as_pub).derive(secret)
    salt = secrets.token_bytes(16)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\0").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\0").derive(ikm)
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack(">IB", 4096, len(as_pub)) + as_pub + body


def _post(endpoint: str, headers: dict, body: bytes) -> int:
    """The only network call. Allowlisted host re-checked, no redirects, short timeout. Returns the HTTP status (0 = error)."""
    if not endpoint_ok(endpoint):
        return 0
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=False) as c:
            return c.post(endpoint, headers=headers, content=body).status_code
    except httpx.HTTPError as e:
        log.info("push: %s", type(e).__name__)
        return 0


def send_one(sub, payload: dict) -> None:
    u = urlsplit(sub["endpoint"])
    headers = {"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": "86400",
               "Urgency": "normal",
               "Authorization": f"vapid t={_jwt(f'{u.scheme}://{u.netloc}')},k={public_key()}"}
    status = _post(sub["endpoint"], headers, encrypt(json.dumps(payload, ensure_ascii=False).encode(),
                                                     sub["p256dh"], sub["auth"]))
    if status not in (404, 410) and not 200 <= status < 300:
        log.info("push service returned status %s from %s", status, urlsplit(sub["endpoint"]).hostname)
    if status in (404, 410):
        db.x("DELETE FROM push_subs WHERE endpoint=?", (sub["endpoint"],))


def _deliver(rows: list, payload: dict) -> None:
    for r in rows:
        try:
            if r["owner"].startswith("p:"):
                who = db.q1("SELECT disabled FROM people WHERE id=?", (r["owner"][2:],))
                if not who or who["disabled"]:
                    db.x("DELETE FROM push_subs WHERE owner=?", (r["owner"],))
                    continue
            send_one(r, payload)
        except Exception as e:
            log.warning("push failed: %s", type(e).__name__)  # never log the endpoint


def _submit(fn, *args) -> None:
    _pool.submit(fn, *args)


def _queue(rows: list, title: str, body: str, url: str, tag: str = "") -> int:
    if not rows:
        return 0
    _submit(_deliver, rows, {"title": title, "body": body[:200], "url": url, "tag": tag})
    return len(rows)


def to_owner(owner: str, title: str, body: str, url: str = "/#/print", tag: str = "") -> int:
    """Queue a push to every device of `owner`; never raises, never blocks."""
    try:
        return _queue(db.q("SELECT * FROM push_subs WHERE owner=?", (owner,)), title, body, url, tag)
    except Exception as e:
        log.warning("push queue failed: %s", type(e).__name__)
        return 0


def to_admins(title: str, body: str, url: str = "/#/jobs", tag: str = "") -> int:
    try:
        return _queue(db.q("SELECT * FROM push_subs WHERE role='admin'"), title, body, url, tag)
    except Exception as e:
        log.warning("push queue failed: %s", type(e).__name__)
        return 0


def job_event(job_id: str, kind: str, extra: str = "") -> None:
    """kind: completed | failed | approved | rejected. Notifies the job's owner (admin failures come via notify.emit)."""
    from . import notify
    try:
        r = db.q1("SELECT filename, owner, message, pages FROM jobs WHERE id=?", (job_id,))
        if not r or not r["owner"] or (kind == "failed" and r["owner"] == "admin"):
            return
        name = notify.safe_name(r["filename"], 40)
        title, body = {
            "completed": ("Đã in xong", f"{name} đã in xong."),
            "failed": ("In lỗi", f"{name} in không được."),
            "approved": ("Đã được duyệt", f"{name} được duyệt, đang in."),
            "rejected": ("Bị từ chối", f"{name} không được duyệt" + (f": {extra}" if extra else ".")),
        }[kind]
        to_owner(r["owner"], title, body, "/#/jobs" if r["owner"] == "admin" else "/#/print", tag=f"job-{job_id}")
    except Exception as e:
        log.warning("push job_event failed: %s", type(e).__name__)


def admin_alert(kind: str, text: str, link_path: str | None) -> int:
    if kind not in ADMIN_KINDS:
        return 0
    return to_admins("Print Far Home", re.sub(r"^Print Far Home:\s*", "", text), link_path or "/#/jobs", tag=kind)
