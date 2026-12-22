"""Passkeys (WebAuthn) for the public print channel. A passkey signs in as the identity it was registered by:
a named person ("p:<id>") or a share-password guest ("share"). Admin never uses passkeys (the admin channel is a
tailnet IP where WebAuthn cannot work)."""
import ipaddress
import json
import re
import secrets
import time
import uuid
from urllib.parse import urlsplit

from webauthn import (base64url_to_bytes, generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                      UserVerificationRequirement)

from . import auth, config, db

SHARE = "share"
MAX_PER_IDENTITY = 20
CHALLENGE_TTL = 300.0
MAX_CHALLENGES = 2000
RP_NAME = "Print Far Home"
GENERIC_FAIL = "Không đăng nhập được bằng passkey"


class PasskeyError(Exception):
    """Message is safe to show to the user."""


class Busy(PasskeyError):
    """Too many pending challenges or too many option requests: HTTP 429."""


class UnknownCredential(PasskeyError):
    """Credential not on file (or its identity is no longer valid). Same generic message as any failure, but it is not a
    guess at a secret, so it must not count towards the shared per-IP login lock."""


# per-IP cap on challenge-issuing calls (login/options is unauthenticated)
OPTIONS_PER_MIN = 20
_opts_hits: dict[str, list[float]] = {}


def _hit(key: str, limit: int) -> bool:
    now = time.monotonic()
    if len(_opts_hits) > 10_000:
        for k in [k for k, v in _opts_hits.items() if not v or now - v[-1] > 60]:
            del _opts_hits[k]
    hits = [t for t in _opts_hits.get(key, []) if now - t < 60]
    if len(hits) >= limit:
        _opts_hits[key] = hits
        return False
    hits.append(now)
    _opts_hits[key] = hits
    return True


SHARED_OPTIONS_PER_MIN = 300


def _ip_key(ip: str) -> str:
    """IPv6 clients are keyed by their /64 (one host usually owns the whole prefix)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if a.version == 6:
        if a.ipv4_mapped:
            return str(a.ipv4_mapped)
        return str(ipaddress.ip_network(f"{a}/64", strict=False))
    return str(a)


def options_allowed(ip: str) -> bool:
    if auth.is_shared_ip(ip):  # a proxy/gateway address stands for many people: a much higher cap
        return _hit("shared:" + ip, SHARED_OPTIONS_PER_MIN)
    return _hit(_ip_key(ip), OPTIONS_PER_MIN)


REGISTER_PER_MIN = 5


GUEST_REGISTER_PER_MIN = 20


def register_allowed(p: dict) -> bool:
    """Per-identity cap on registration ceremonies (a signed-in guest must not be able to fill the challenge table).
    Every share-password login gets a fresh owner bucket, so all guests together also share one cap."""
    if not p.get("person") and not _hit("reg:share", GUEST_REGISTER_PER_MIN):
        return False
    return _hit("reg:" + identity_key(p), REGISTER_PER_MIN)


def alert_subject(p: dict) -> str:
    """Notify dedupe key: per named person; one for all share-password guests (fresh owner bucket per login)."""
    return p["owner"] if p.get("person") else SHARE


def identity_key(p: dict) -> str:
    """'p:<id>' for named people, 'share:<owner bucket>' for share-password guests."""
    return p["owner"] if p.get("person") else "share:" + p.get("owner", "")


# ---- relying party
def _parts():
    try:
        return _parts_unsafe()
    except ValueError:  # bad port ("https://host:abc", 99999): passkeys off, never a 500
        return None


def _parts_unsafe():
    u = urlsplit(config.PUBLIC_URL or "")
    host = (u.hostname or "").lower()
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
        return None  # an IP address cannot be an RP ID
    except ValueError:
        pass
    if u.scheme == "https" or (u.scheme == "http" and host == "localhost"):
        port = u.port  # raises on garbage; default ports are dropped so the origin matches what browsers send
        keep = port is not None and port != (443 if u.scheme == "https" else 80)
        return host, f"{u.scheme}://{host}{f':{port}' if keep else ''}"
    return None


def available() -> bool:
    return _parts() is not None


def rp_id() -> str | None:
    p = _parts()
    return p[0] if p else None


def _rp():
    p = _parts()
    if not p:
        raise PasskeyError("Chưa đặt PUBLIC_URL dạng https nên chưa dùng được passkey")
    return p


# ---- identity
def identity_of(p: dict) -> str:
    return p["owner"] if p.get("person") else SHARE


def identity_valid(identity: str, epoch: int) -> bool:
    if identity == SHARE:
        return auth.share_enabled() and epoch == auth.share_epoch()
    if identity.startswith("p:"):
        who = db.q1("SELECT disabled FROM people WHERE id=?", (identity[2:],))
        return bool(who) and not who["disabled"]
    return False


def display_name(p: dict) -> str:
    return p["person"]["name"] if p.get("person") else "Khách in"


def label_from_ua(ua: str) -> str:
    ua = ua or ""
    dev = ("iPhone" if "iPhone" in ua else "iPad" if "iPad" in ua else "Android" if "Android" in ua
           else "Windows" if "Windows" in ua else "Mac" if "Macintosh" in ua else "Linux" if "Linux" in ua else "Thiết bị")
    br = ("Edge" if re.search(r"Edg(e|A|iOS)?/", ua) else "Firefox" if re.search(r"Firefox|FxiOS", ua)
          else "Chrome" if re.search(r"Chrome|CriOS", ua) else "Safari" if "Safari" in ua else "")
    return f"{dev} · {br}" if br else dev


def clean_label(v: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", v or "")).strip()[:60]


# ---- challenges: random, single-use, 5 minutes, registration ones bound to the session
def _store_challenge(ch: bytes, kind: str, bind: str = "", handle: str = "") -> None:
    now = time.time()
    db.x("DELETE FROM passkey_challenges WHERE expires<?", (now,))
    # Each kind has its own pool, so an anonymous login-options flood can't block signed-in registration.
    if db.q1("SELECT COUNT(*) AS n FROM passkey_challenges WHERE kind=?", (kind,))["n"] >= MAX_CHALLENGES:
        raise Busy("Máy chủ đang bận, thử lại sau ít phút")  # never evict live challenges
    db.x("INSERT INTO passkey_challenges(challenge,kind,bind,user_handle,expires) VALUES(?,?,?,?,?)",
         (bytes_to_base64url(ch), kind, bind, handle, now + CHALLENGE_TTL))


def _consume(challenge_b64: str, kind: str, bind: str = ""):
    """Atomically take the challenge (it is burnt even when verification then fails)."""
    with db._lock:
        row = db.q1("SELECT * FROM passkey_challenges WHERE challenge=? AND kind=?", (challenge_b64, kind))
        if not row:
            return None
        db.x("DELETE FROM passkey_challenges WHERE challenge=?", (challenge_b64,))
    if row["expires"] <= time.time() or row["bind"] != bind:
        return None
    return row


def _client_challenge(credential: dict) -> str | None:
    try:
        raw = base64url_to_bytes(credential["response"]["clientDataJSON"])
        c = json.loads(raw)["challenge"]
        return c if isinstance(c, str) and len(c) <= 100 else None
    except Exception:
        return None


def _cred_id(credential: dict) -> str | None:
    cid = credential.get("id") if isinstance(credential, dict) else None
    return cid if isinstance(cid, str) and 1 <= len(cid) <= 1400 and re.fullmatch(r"[A-Za-z0-9_-]+", cid) else None


# ---- registration
def count(identity: str) -> int:
    return db.q1("SELECT COUNT(*) AS n FROM passkeys WHERE identity=?", (identity,))["n"]


def registration_options(p: dict, session_token: str) -> dict:
    rid, _origin = _rp()
    ident = identity_of(p)
    if count(ident) >= MAX_PER_IDENTITY:
        raise PasskeyError(f"Mỗi tài khoản lưu tối đa {MAX_PER_IDENTITY} passkey. Hãy xóa bớt passkey cũ.")
    handle = secrets.token_bytes(16)  # fresh per registration: a repeat never overwrites an older passkey on the device
    excl = [PublicKeyCredentialDescriptor(id=base64url_to_bytes(r["credential_id"]))
            for r in db.q("SELECT credential_id FROM passkeys WHERE identity=? AND owner=?", (ident, p["owner"]))]
    opts = generate_registration_options(
        rp_id=rid, rp_name=RP_NAME, user_name=display_name(p), user_display_name=display_name(p), user_id=handle,
        challenge=secrets.token_bytes(32), timeout=300_000, exclude_credentials=excl,
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                               user_verification=UserVerificationRequirement.REQUIRED))
    _store_challenge(opts.challenge, "reg", db.sha(session_token), bytes_to_base64url(handle))
    return json.loads(options_to_json(opts))


def register(p: dict, session_token: str, credential: dict, ua: str) -> dict:
    rid, origin = _rp()
    ident = identity_of(p)
    cid = _cred_id(credential)
    ch = _client_challenge(credential) if cid else None
    row = _consume(ch, "reg", db.sha(session_token)) if ch else None
    if not row:
        raise PasskeyError("Phiên đăng ký passkey đã hết hạn, thử lại")
    if count(ident) >= MAX_PER_IDENTITY:
        raise PasskeyError(f"Mỗi tài khoản lưu tối đa {MAX_PER_IDENTITY} passkey")
    try:
        v = verify_registration_response(credential=credential, expected_challenge=base64url_to_bytes(ch), expected_rp_id=rid,
                                         expected_origin=origin, require_user_verification=True)
    except Exception:
        raise PasskeyError("Không xác minh được passkey, thử lại")
    new_id = bytes_to_base64url(v.credential_id)
    pid = uuid.uuid4().hex[:12]
    try:
        db.x("INSERT INTO passkeys(id,credential_id,public_key,sign_count,identity,owner,share_epoch,label,user_handle,created_at)"
             " VALUES(?,?,?,?,?,?,?,?,?,?)",
             (pid, new_id, v.credential_public_key, v.sign_count, ident, p["owner"], auth.share_epoch() if ident == SHARE else 0,
              label_from_ua(ua), row["user_handle"], time.time()))
    except Exception:
        raise PasskeyError("Passkey này đã được lưu rồi")
    return dict_of(db.q1("SELECT * FROM passkeys WHERE id=?", (pid,)))


# ---- login
def login_options() -> dict:
    rid, _ = _rp()
    opts = generate_authentication_options(rp_id=rid, challenge=secrets.token_bytes(32), timeout=300_000, user_verification=UserVerificationRequirement.REQUIRED)
    _store_challenge(opts.challenge, "login")
    return json.loads(options_to_json(opts))


def login_verify(credential: dict):
    """Returns (passkey row, identity owner) or raises PasskeyError(GENERIC_FAIL). One message for every failure."""
    rid, origin = _rp()
    cid = _cred_id(credential)
    ch = _client_challenge(credential) if cid else None
    if not ch or not _consume(ch, "login"):
        raise PasskeyError(GENERIC_FAIL)
    row = db.q1("SELECT * FROM passkeys WHERE credential_id=?", (cid,))
    if not row or not identity_valid(row["identity"], row["share_epoch"]):
        raise UnknownCredential(GENERIC_FAIL)
    handle = credential["response"].get("userHandle") if isinstance(credential.get("response"), dict) else None
    if handle and handle != row["user_handle"]:
        raise PasskeyError(GENERIC_FAIL)
    try:
        v = verify_authentication_response(credential=credential, expected_challenge=base64url_to_bytes(ch), expected_rp_id=rid,
                                           expected_origin=origin, credential_public_key=bytes(row["public_key"]),
                                           credential_current_sign_count=row["sign_count"], require_user_verification=True)
    except Exception:  # includes a sign counter that did not advance (cloned authenticator)
        raise PasskeyError(GENERIC_FAIL)
    if not db.x("UPDATE passkeys SET sign_count=?, last_used_at=? WHERE id=? AND sign_count=?",
                (v.new_sign_count, time.time(), row["id"], row["sign_count"])):
        raise PasskeyError(GENERIC_FAIL)  # concurrent use of the same counter value
    return row


# ---- listing / management
def dict_of(r) -> dict:
    return {"id": r["id"], "label": r["label"], "created_at": r["created_at"], "last_used_at": r["last_used_at"],
            "identity": r["identity"]}


def mine(p: dict) -> list[dict]:
    ident = identity_of(p)
    if ident == SHARE:
        rows = db.q("SELECT * FROM passkeys WHERE identity=? AND owner=? ORDER BY created_at", (ident, p["owner"]))
    else:
        rows = db.q("SELECT * FROM passkeys WHERE identity=? ORDER BY created_at", (ident,))
    return [dict_of(r) for r in rows]


def get_mine(p: dict, pid: str):
    return next((x for x in mine(p) if x["id"] == pid), None)


def for_identity(identity: str) -> list[dict]:
    return [dict_of(r) for r in db.q("SELECT * FROM passkeys WHERE identity=? ORDER BY created_at", (identity,))]
