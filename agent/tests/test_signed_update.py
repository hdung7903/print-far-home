import base64
import hashlib
import json

import os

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
    return man, base64.b64encode(k.sign(selfupdate.SIGN_DOMAIN + man.encode())).decode()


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
    assert len(run(tmp_path, monkeypatch, [], man, sig)) == 1  # signature ignored without keys (never latched)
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



# ---------------------------------------------------------------- RFC 8032 vectors and verifier edge cases
L = 2 ** 252 + 27742317777372353535851937790883648493
P = 2 ** 255 - 19
RFC = [  # (seed, public, message, signature) from RFC 8032 section 7.1
    ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
     "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
     "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
]


@pytest.mark.parametrize("seed,pub,msg,sig", RFC)
def test_rfc8032_vectors(seed, pub, msg, sig):
    k = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(seed))
    m = bytes.fromhex(msg)
    assert k.sign(m).hex() == sig  # cryptography (the CI signer) produces the exact RFC signature
    assert ed25519.verify(bytes.fromhex(pub), m, bytes.fromhex(sig))
    assert not ed25519.verify(bytes.fromhex(pub), m + b"x", bytes.fromhex(sig))


def test_verifier_rejects_malleable_and_invalid_encodings():
    seed, pub, msg, sig = RFC[0]
    pub, sig = bytes.fromhex(pub), bytes.fromhex(sig)
    s = int.from_bytes(sig[32:], "little")
    assert not ed25519.verify(pub, b"", sig[:32] + (s + L).to_bytes(32, "little"))  # S >= L
    assert not ed25519.verify(pub, b"", sig[:32] + L.to_bytes(32, "little"))
    y_ge_p = P.to_bytes(32, "little")  # y == p: non-canonical
    assert not ed25519.verify(pub, b"", y_ge_p + sig[32:])
    assert not ed25519.verify(y_ge_p, b"", sig)
    x0_sign = bytearray(32)
    x0_sign[0] = 1
    x0_sign[31] = 0x80  # y = 1 gives x = 0, so a set sign bit is invalid
    assert not ed25519.verify(pub, b"", bytes(x0_sign) + sig[32:])
    assert not ed25519.verify(bytes(x0_sign), b"", sig)


def test_small_order_public_keys_rejected():
    identity = b"\x01" + b"\x00" * 31
    order2 = (P - 1).to_bytes(32, "little")
    assert ed25519.is_small_order(identity) and ed25519.is_small_order(order2)
    assert not ed25519.is_small_order(bytes.fromhex(RFC[0][1]))
    # with A = identity and R = identity, S = 0 satisfies the equation: must still be refused
    assert not ed25519.verify(identity, b"anything", identity + b"\x00" * 32)


def test_small_order_key_ignored_by_trusted_keys(monkeypatch):
    bad = base64.b64encode(b"\x01" + b"\x00" * 31).decode()
    _, good = new_key()
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [bad, good])
    assert len(selfupdate.trusted_keys()) == 1


# ---------------------------------------------------------------- verify_signature negatives
def verify(keys, monkeypatch, man, sig, sha=SHA):
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", keys)
    selfupdate.verify_signature(VER, sha, man, sig)


def signed_raw(k, text):
    return base64.b64encode(k.sign(selfupdate.SIGN_DOMAIN + text.encode("utf-8", "surrogatepass"))).decode()


def test_malformed_signature_inputs(monkeypatch):
    k, pub = new_key()
    man, sig = sign(k)
    for bad in ("!!!not base64!!!", base64.b64encode(b"short").decode(), base64.b64encode(b"\0" * 64).decode()):
        with pytest.raises(selfupdate.UpdateError):
            verify([pub], monkeypatch, man, bad)


def test_signature_without_domain_separator_refused(monkeypatch):
    k, pub = new_key()
    man, _ = sign(k)
    raw = base64.b64encode(k.sign(man.encode())).decode()  # signed the bare manifest: not our protocol
    with pytest.raises(selfupdate.UpdateError, match="chữ ký"):
        verify([pub], monkeypatch, man, raw)


def test_non_json_manifest_refused(monkeypatch):
    k, pub = new_key()
    text = "this is not json"
    with pytest.raises(selfupdate.UpdateError, match="manifest"):
        verify([pub], monkeypatch, text, signed_raw(k, text))


def test_unencodable_manifest_is_update_error(monkeypatch):
    k, pub = new_key()
    with pytest.raises(selfupdate.UpdateError):
        verify([pub], monkeypatch, "\ud800 lone surrogate", signed_raw(k, "x"))


def test_wrong_name_right_version_refused(monkeypatch):
    k, pub = new_key()
    man, sig = sign(k, name="pfh_agent-1.0.0-py3-none-any.whl", version=VER)
    with pytest.raises(selfupdate.UpdateError, match="manifest"):
        verify([pub], monkeypatch, man, sig)


def test_uppercase_sha_refused(monkeypatch):
    k, pub = new_key()
    man, sig = sign(k, sha=SHA.upper())
    with pytest.raises(selfupdate.UpdateError, match="manifest"):
        verify([pub], monkeypatch, man, sig)


def test_downgrade_with_valid_older_signed_manifest_refused(tmp_path, monkeypatch):
    k, pub = new_key()
    name = "pfh_agent-1.0.1-py3-none-any.whl"
    man, sig = sign(k, name=name, version="1.0.1")
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [pub])
    monkeypatch.setattr(selfupdate, "download", lambda u, d: (_ for _ in ()).throw(AssertionError("downloaded")))
    with pytest.raises(selfupdate.UpdateError, match="mới hơn"):
        selfupdate.apply("https://hub.example.com", "1.0.1", SHA, "2.0.0", True, man, sig)


# ---------------------------------------------------------------- sign-wheel -> verify_signature round trip
def load_sign_script():
    import importlib.util
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    spec = importlib.util.spec_from_file_location("sign_wheel", os.path.join(root, "scripts", "sign-wheel.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_sign_wheel_roundtrip(tmp_path, monkeypatch):
    sw = load_sign_script()
    k = Ed25519PrivateKey.generate()
    seed = base64.b64encode(k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                            serialization.NoEncryption())).decode()
    pub = base64.b64encode(k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    (tmp_path / NAME).write_bytes(DATA)
    monkeypatch.setenv("PFH_UPDATE_SIGNING_KEY", seed)
    assert sw.main(str(tmp_path), [pub]) == 0
    man = (tmp_path / (NAME + ".manifest.json")).read_text()
    sig = (tmp_path / (NAME + ".sig")).read_text()
    verify([pub], monkeypatch, man, sig)  # the agent accepts exactly what CI produced
    _, other = new_key()
    with pytest.raises(selfupdate.UpdateError):
        verify([other], monkeypatch, man, sig)
    # key-membership check in the signer: a seed outside TRUSTED_KEYS is refused (and nothing is written)
    d2 = tmp_path / "d2"
    d2.mkdir()
    (d2 / NAME).write_bytes(DATA)
    assert sw.main(str(d2), [other]) == 1 and not (d2 / (NAME + ".sig")).exists()


# ---------------------------------------------------------------- one-way latch
def test_latch_written_only_on_healthy_and_blocks_unsigned(tmp_path, monkeypatch):
    from pfh_agent import bootstrap
    _, pub = new_key()
    marker = selfupdate._latch_path()
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [])
    assert selfupdate.signing_latch() is False  # never keyed: transition mode
    assert len(run(tmp_path, monkeypatch, [])) == 1
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [pub])
    assert selfupdate.signing_latch() is True and not os.path.exists(marker)  # not at startup
    bootstrap.confirm_healthy()
    assert os.path.exists(marker) and json.load(open(marker)) == {"keys": [pub]}
    # a later release ships an empty key list: latched keys keep it strict, unsigned still refused
    with pytest.raises(selfupdate.UpdateError):
        run(tmp_path, monkeypatch, [])
    assert selfupdate.signing_status()[0] == "ok"


def test_rollback_to_keyless_version_still_accepts_latched_key(tmp_path, monkeypatch):
    from pfh_agent import bootstrap
    k, pub = new_key()
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [pub])
    bootstrap.confirm_healthy()  # keyed version ran healthy
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [])  # rolled back to / updated to a keyless version
    man, sig = sign(k)
    monkeypatch.setattr(selfupdate, "download", lambda u, d: open(d, "wb").write(DATA) and hashlib.sha256(DATA).hexdigest())
    monkeypatch.setattr(selfupdate, "pip_install", lambda p: None)
    monkeypatch.setattr(selfupdate, "_remember", lambda *a, **kw: None)
    selfupdate.apply("https://hub.example.com", VER, SHA, "1.0.0", True, man, sig)  # signed by latched key: accepted
    with pytest.raises(selfupdate.UpdateError, match="không có chữ ký"):
        selfupdate.apply("https://hub.example.com", VER, SHA, "1.0.0", True)
    _, other = new_key()
    other_k, _ = new_key()
    man2, sig2 = sign(other_k)
    with pytest.raises(selfupdate.UpdateError, match="chữ ký"):
        selfupdate.apply("https://hub.example.com", VER, SHA, "1.0.0", True, man2, sig2)


def test_planted_latch_cannot_add_keys(tmp_path, monkeypatch):
    if not hasattr(os, "geteuid"):
        pytest.skip("POSIX permission model")
    _, pub = new_key()
    path = selfupdate._latch_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump({"keys": [pub]}, f)
    os.chmod(path, 0o666)  # group/world-writable: not trusted
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [])
    assert selfupdate.signing_latch() is True  # still strict
    assert selfupdate.trusted_keys() == []


def test_failed_latch_write_shown_in_diagnostics(tmp_path, monkeypatch):
    _, pub = new_key()
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [pub])

    def boom(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(selfupdate, "_write_private", boom)
    monkeypatch.setattr(selfupdate, "_latch_error", "")
    selfupdate.write_latch()
    st, detail = selfupdate.signing_status()
    assert st == "fail" and "disk full" in detail
    monkeypatch.setattr(selfupdate, "_latch_error", "")


def test_shipped_trusted_keys_are_well_formed():
    import importlib
    shipped = importlib.reload(update_keys).TRUSTED_KEYS  # the real list, not the test default
    for k in shipped:
        raw = base64.b64decode(k, validate=True)
        assert len(raw) == 32 and not ed25519.is_small_order(raw)
