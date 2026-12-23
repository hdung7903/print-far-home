"""Ed25519 signature verification (RFC 8032, section 5.1.7), verify-only, pure Python.

Used so self-update needs no extra dependency (cryptography is not an agent dependency and has no wheels
everywhere). It verifies one ~200 byte manifest per update, so speed is irrelevant. There is no signing code
here and nothing secret is ever handled."""
from __future__ import annotations

import hashlib

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, -1, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _recover_x(y: int, sign: int):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, -1, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _I % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * pow(5, -1, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)  # extended coordinates (X, Y, Z, T)


def _add(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    D = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _mul(s: int, pt):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _eq(a, b) -> bool:
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _decode(s: bytes):
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def is_small_order(public_key: bytes) -> bool:
    """True for an undecodable key or one whose order divides 8 (such keys verify forged signatures)."""
    A = _decode(public_key)
    if A is None:
        return True
    X, Y, Z, _ = _mul(8, A)
    return X % _P == 0 and (Y - Z) % _P == 0


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """True only for a valid signature; never raises on malformed input."""
    try:
        if len(public_key) != 32 or len(signature) != 64:
            return False
        A = _decode(public_key)
        R = _decode(signature[:32])
        if A is None or R is None or is_small_order(public_key):
            return False
        s = int.from_bytes(signature[32:], "little")
        if s >= _L:
            return False
        k = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _L
        return _eq(_mul(s, _G), _add(R, _mul(k, A)))
    except Exception:
        return False
