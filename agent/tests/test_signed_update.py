import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from pfh_agent import ed25519, selfupdate, update_keys

DATA = b"wheel bytes"
SHA = hashlib.sha256(DATA).hexdigest()
VER = "9.9.9"
NAME = "pfh_agent-9.9.9-py3-none-any.whl"


def new_key():
    k = Ed25519PrivateKey.generate()
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return k, base64.b64encode(pub).decode()


def sign(k, name=NAME, version=VER, sha=SHA):
    man = json.dumps({"name": name, "sha256": sha, "version": version}, sort_keys=True, separators=(",", ":"))
    return man, base64.b64encode(k.sign(man.encode())).decode()


def run(tmp_path, monkeypatch, keys, manifest="", signature="", data=DATA, sha=SHA):
    """selfupdate.apply with a fake download; returns number of pip installs."""
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", keys)
    calls = []

    def fake_download(url, dest):
        open(dest, "wb").write(data)
        return hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(selfupdate, "download", fake_download)
    monkeypatch.setattr(selfupdate, "pip_install", lambda p: calls.append(p))
    monkeypatch.setattr(selfupdate, "_remember", lambda *a, **k: None)
    selfupdate.apply("https://hub.example.com", VER, sha, "1.0.0", True, manifest, signature)
    return calls


def test_ed25519_matches_cryptography():
    k, pub = new_key()
    pk = base64.b64decode(pub)
    for msg in (b"", b"a", b"x" * 300):
        sig = k.sign(msg)
        assert ed25519.verify(pk, msg, sig)
        assert not ed25519.verify(pk, msg + b"!", sig)
        bad = bytearray(sig)
        bad[5] ^= 1
        assert not ed25519.verify(pk, msg, bytes(bad))
    assert not ed25519.verify(pk, b"m", b"short") and not ed25519.verify(b"short", b"m", k.sign(b"m"))
    assert not ed25519.verify(b"\xff" * 32, b"m", k.sign(b"m"))


def test_valid_signature_installs(tmp_path, monkeypatch):
    k, pub = new_key()
    man, sig = sign(k)
    assert len(run(tmp_path, monkeypatch, [pub], man, sig)) == 1


def test_tampered_wheel_refused(tmp_path, monkeypatch):
    k, pub = new_key()
    man, sig = sign(k)
    evil = b"evil wheel"
    # hub also swaps the advertised sha to match the evil file: sha256 passes, the signed manifest does not
    with pytest.raises(selfupdate.UpdateError, match="manifest"):
        run(tmp_path, monkeypatch, [pub], man, sig, data=evil, sha=hashlib.sha256(evil).hexdigest())


def test_wrong_key_refused(tmp_path, monkeypatch, caplog):
    k, _ = new_key()
    _, other_pub = new_key()
    man, sig = sign(k)
    with pytest.raises(selfupdate.UpdateError, match="chữ ký không hợp lệ"):
        run(tmp_path, monkeypatch, [other_pub], man, sig)
    assert any(r.levelname == "WARNING" for r in caplog.records)


def test_key_rotation_accepts_any_listed_key(tmp_path, monkeypatch):
    k, pub = new_key()
    _, old = new_key()
    man, sig = sign(k)
    assert len(run(tmp_path, monkeypatch, [old, pub], man, sig)) == 1


def test_version_mismatch_in_manifest_refused(tmp_path, monkeypatch):
    k, pub = new_key()
    # a genuinely signed manifest of an older release replayed for a newer version
    man, sig = sign(k, name="pfh_agent-1.0.1-py3-none-any.whl", version="1.0.1")
    with pytest.raises(selfupdate.UpdateError, match="manifest"):
        run(tmp_path, monkeypatch, [pub], man, sig)


def test_missing_signature_refused_when_keys_set(tmp_path, monkeypatch, caplog):
    _, pub = new_key()
    with pytest.raises(selfupdate.UpdateError, match="không có chữ ký"):
        run(tmp_path, monkeypatch, [pub])
    assert any(r.levelname == "WARNING" for r in caplog.records)


def test_empty_key_list_is_sha_only_transition(tmp_path, monkeypatch):
    assert len(run(tmp_path, monkeypatch, [])) == 1
    k, _ = new_key()
    man, sig = sign(k)
    assert len(run(tmp_path, monkeypatch, [], man, sig)) == 1  # signature ignored without keys
    with pytest.raises(selfupdate.UpdateError, match="SHA-256"):
        run(tmp_path, monkeypatch, [], sha="0" * 64)


def test_signing_status(monkeypatch):
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [])
    assert selfupdate.signing_status()[0] == "info"
    _, pub = new_key()
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [pub])
    assert selfupdate.signing_status()[0] == "ok"
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", ["garbage"])
    assert selfupdate.signing_status()[0] == "fail"

