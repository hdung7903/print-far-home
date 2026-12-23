import base64
import importlib.util
import os

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location("sign_wheel", os.path.join(ROOT, "scripts", "sign-wheel.py"))
sw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sw)


def key():
    k = Ed25519PrivateKey.generate()
    seed = k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(seed).decode(), base64.b64encode(pub).decode()


def wheel_dir(tmp_path):
    (tmp_path / "pfh_agent-1.0.0-py3-none-any.whl").write_bytes(b"w")
    return str(tmp_path)


def sigs(tmp_path):
    return sorted(p.name for p in tmp_path.iterdir() if p.name.endswith((".sig", ".manifest.json")))


def test_keys_set_but_no_seed_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("PFH_UPDATE_SIGNING_KEY", raising=False)
    _, pub = key()
    assert sw.main(wheel_dir(tmp_path), [pub]) == 1
    assert sigs(tmp_path) == []


def test_seed_not_in_trusted_keys_fails(tmp_path, monkeypatch):
    seed, _ = key()
    _, other = key()
    monkeypatch.setenv("PFH_UPDATE_SIGNING_KEY", seed)
    assert sw.main(wheel_dir(tmp_path), [other]) == 1
    assert sigs(tmp_path) == []


def test_empty_trusted_no_seed_skips(tmp_path, monkeypatch):
    monkeypatch.delenv("PFH_UPDATE_SIGNING_KEY", raising=False)
    assert sw.main(wheel_dir(tmp_path), []) == 0
    assert sigs(tmp_path) == []


def test_matching_key_signs(tmp_path, monkeypatch):
    seed, pub = key()
    monkeypatch.setenv("PFH_UPDATE_SIGNING_KEY", seed)
    assert sw.main(wheel_dir(tmp_path), [pub]) == 0
    assert len(sigs(tmp_path)) == 2


def test_bad_seed_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("PFH_UPDATE_SIGNING_KEY", base64.b64encode(b"short").decode())
    assert sw.main(wheel_dir(tmp_path), []) == 1
