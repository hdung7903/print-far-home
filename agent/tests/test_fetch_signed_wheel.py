import base64
import hashlib
import http.server
import importlib.util
import json
import os
import shutil
import threading

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location("fetch_signed_wheel", os.path.join(ROOT, "scripts", "fetch-signed-wheel.py"))
fsw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fsw)

VER = "1.2.5"
WHEEL = "pfh_agent-%s-py3-none-any.whl" % VER
DATA = b"signed wheel bytes"
DOMAIN = b"pfh-agent-update-v1\n"


def keypair():
    k = Ed25519PrivateKey.generate()
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return k, base64.b64encode(pub).decode()


def publish(rel, key, version=VER, name=WHEEL, data=DATA, manifest_sha=None, sign_with=None):
    d = rel / "vtest"
    d.mkdir(parents=True, exist_ok=True)
    (d / WHEEL).write_bytes(data)
    man = json.dumps({"name": name, "sha256": manifest_sha or hashlib.sha256(data).hexdigest(), "version": version},
                     sort_keys=True, separators=(",", ":")).encode()
    (d / (WHEEL + ".manifest.json")).write_bytes(man)
    (d / (WHEEL + ".sig")).write_text(base64.b64encode((sign_with or key).sign(DOMAIN + man)).decode() + "\n")


@pytest.fixture
def env(tmp_path, monkeypatch):
    rel = tmp_path / "rel"
    rel.mkdir()
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=str(rel), **kw)
    handler_cls = type("H", (http.server.SimpleHTTPRequestHandler,), {"log_message": lambda *a: None})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **kw: handler_cls(*a, directory=str(rel), **kw))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    src = tmp_path / "src"
    (src / "pfh_agent").mkdir(parents=True)
    (src / "pfh_agent" / "__init__.py").write_text('__version__ = "%s"\n' % VER)
    shutil.copy(os.path.join(ROOT, "agent", "pfh_agent", "ed25519.py"), src / "pfh_agent" / "ed25519.py")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / WHEEL).write_bytes(b"locally built unsigned wheel")
    monkeypatch.setattr(fsw, "BASE", "http://127.0.0.1:%d" % srv.server_address[1])
    monkeypatch.setenv("PFH_RELEASE_TAG", "vtest")
    monkeypatch.delenv("PFH_ALLOW_UNSIGNED_BUILD", raising=False)

    def keys(lst):
        (src / "pfh_agent" / "update_keys.py").write_text("TRUSTED_KEYS = %r\n" % (lst,))

    class E:
        pass
    e = E()
    e.rel, e.src, e.dist, e.keys = rel, str(src), dist, keys
    e.run = lambda: fsw.main(e.src, str(e.dist))
    yield e
    srv.shutdown()


def local(e):
    return (e.dist / WHEEL).read_bytes()


def test_valid_release_replaces_local_wheel(env):
    k, pub = keypair()
    env.keys([pub])
    publish(env.rel, k)
    assert env.run() == 0
    assert local(env) == DATA and (env.dist / (WHEEL + ".sig")).exists()


def test_bad_signature_fails_closed(env):
    k, pub = keypair()
    other, _ = keypair()
    env.keys([pub])
    publish(env.rel, k, sign_with=other)
    with pytest.raises(SystemExit, match="signature"):
        env.run()
    assert local(env) == b"locally built unsigned wheel"


def test_wrong_version_in_manifest_fails(env):
    k, pub = keypair()
    env.keys([pub])
    publish(env.rel, k, version="1.2.4")
    with pytest.raises(SystemExit, match="manifest"):
        env.run()


def test_sha_mismatch_fails(env):
    k, pub = keypair()
    env.keys([pub])
    publish(env.rel, k, manifest_sha="0" * 64)
    with pytest.raises(SystemExit, match="manifest"):
        env.run()


def test_missing_asset_fails(env):
    k, pub = keypair()
    env.keys([pub])
    publish(env.rel, k)
    os.unlink(env.rel / "vtest" / (WHEEL + ".sig"))
    with pytest.raises(SystemExit, match="download failed"):
        env.run()


def test_network_error_fails(env, monkeypatch):
    k, pub = keypair()
    env.keys([pub])
    monkeypatch.setattr(fsw, "BASE", "http://127.0.0.1:1")  # nothing listens
    with pytest.raises(SystemExit, match="download failed"):
        env.run()


def test_empty_keys_is_noop(env):
    env.keys([])
    assert env.run() == 0
    assert local(env) == b"locally built unsigned wheel"


def test_allow_unsigned_build_escape_hatch(env, monkeypatch):
    _, pub = keypair()
    env.keys([pub])  # no release published at all
    monkeypatch.setenv("PFH_ALLOW_UNSIGNED_BUILD", "1")
    assert env.run() == 0
    assert local(env) == b"locally built unsigned wheel"


def test_non_https_refused(env, monkeypatch):
    k, pub = keypair()
    env.keys([pub])
    monkeypatch.setattr(fsw, "BASE", "http://example.com/releases")
    with pytest.raises(SystemExit, match="non-https"):
        env.run()
    fsw.check_url("https://github.com/x")
    fsw.check_url("http://localhost:1/x")
    with pytest.raises(SystemExit):
        fsw.check_url("http://192.168.1.5/x")
