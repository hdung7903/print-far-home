#!/usr/bin/env python3
"""Docker build step: replace the locally built agent wheel by the CI-signed release wheel (stdlib only).

Usage: fetch-signed-wheel.py SRC_DIR DIST_DIR
  SRC_DIR   agent source tree (pfh_agent/__init__.py, pfh_agent/update_keys.py, pfh_agent/ed25519.py)
  DIST_DIR  where the wheel lives (AGENT_DIST); it gets pfh_agent-<ver>-py3-none-any.whl{,.manifest.json,.sig}
Env (all optional):
  PFH_RELEASE_TAG       GitHub release tag holding the assets; empty = find it via the releases API
  PFH_RELEASE_BASE_URL  default https://github.com/hdung7903/print-far-home/releases/download (tests override it)
  PFH_RELEASE_API_URL   default https://api.github.com/repos/hdung7903/print-far-home/releases?per_page=100

TRUSTED_KEYS empty: does nothing (the locally built unsigned wheel stays, as before signing existed).
PFH_ALLOW_UNSIGNED_BUILD=1 (CI test builds ONLY, never Coolify/production): with keys set, skip the fetch and keep the
locally built unsigned wheel (the release assets may not exist yet).
TRUSTED_KEYS set: fails closed (exit 1) unless the assets download, the signature verifies against a trusted
key (agent's pure-Python verifier), and manifest name/version/sha256 match the version in SRC_DIR and the bytes."""
import base64
import hashlib
import importlib.util
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

REPO = "hdung7903/print-far-home"
BASE = os.environ.get("PFH_RELEASE_BASE_URL") or "https://github.com/%s/releases/download" % REPO
API = os.environ.get("PFH_RELEASE_API_URL") or "https://api.github.com/repos/%s/releases?per_page=100" % REPO
DOMAIN = b"pfh-agent-update-v1\n"
MAX = 50 * 1024 * 1024


def load(src: str, filename: str):
    spec = importlib.util.spec_from_file_location("m_" + filename[:-3], os.path.join(src, "pfh_agent", filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_url(url: str) -> None:
    """https only; plain http solely for loopback (tests)."""
    u = urllib.parse.urlsplit(url)
    if u.scheme == "https" and u.hostname:
        return
    if u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost"):
        return
    raise SystemExit("refusing non-https URL: " + url)


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def get(url: str, limit: int = MAX) -> bytes:
    check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": "pfh-build"})
    try:
        with urllib.request.build_opener(_Redirects).open(req, timeout=60) as r:
            data = r.read(limit + 1)
    except (urllib.error.URLError, OSError) as e:  # HTTPError is a URLError
        raise SystemExit("download failed: %s: %s" % (url, e))
    if len(data) > limit:
        raise SystemExit("too large: " + url)
    return data


def find_tag(wheel: str) -> str:
    tag = os.environ.get("PFH_RELEASE_TAG", "").strip()
    if tag:
        return tag
    for rel in json.loads(get(API, 5 * 1024 * 1024)):
        if rel.get("draft"):
            continue
        if any(a.get("name") == wheel for a in rel.get("assets", [])):
            return rel["tag_name"]
    raise SystemExit("no GitHub release has an asset named %s (set PFH_RELEASE_TAG)" % wheel)


def main(src: str, dist: str) -> int:
    keys_mod = load(src, "update_keys.py")
    if not keys_mod.TRUSTED_KEYS:
        print("fetch-signed-wheel: no trusted keys: keeping the locally built (unsigned) wheel")
        return 0
    if os.environ.get("PFH_ALLOW_UNSIGNED_BUILD") == "1":
        print("fetch-signed-wheel: WARNING: PFH_ALLOW_UNSIGNED_BUILD=1: keeping the unsigned local wheel (CI test build)")
        return 0
    ed = load(src, "ed25519.py")
    keys = []
    for k in keys_mod.TRUSTED_KEYS:
        raw = base64.b64decode(k.strip(), validate=True)
        if len(raw) != 32 or ed.is_small_order(raw):
            raise SystemExit("invalid trusted key in update_keys.py")
        keys.append(raw)
    init = open(os.path.join(src, "pfh_agent", "__init__.py"), encoding="utf-8").read()
    m = re.search(r'^__version__\s*=\s*"([0-9][0-9.]*)"', init, re.M)
    if not m:
        raise SystemExit("cannot read the agent version")
    version = m.group(1)
    wheel = "pfh_agent-%s-py3-none-any.whl" % version
    tag = find_tag(wheel)
    if not re.fullmatch(r"[A-Za-z0-9._-]+", tag):
        raise SystemExit("bad release tag")
    print("fetch-signed-wheel: using release %s for %s" % (tag, wheel))
    base = BASE.rstrip("/") + "/" + tag + "/"
    data = get(base + wheel)
    manifest = get(base + wheel + ".manifest.json", 8192)
    sig = base64.b64decode(get(base + wheel + ".sig", 8192).strip(), validate=True)
    if not any(ed.verify(k, DOMAIN + manifest, sig) for k in keys):
        raise SystemExit("signature does not verify against TRUSTED_KEYS")
    man = json.loads(manifest)
    sha = hashlib.sha256(data).hexdigest()
    if not (isinstance(man, dict) and man.get("name") == wheel and man.get("version") == version
            and man.get("sha256") == sha):
        raise SystemExit("manifest does not match the downloaded wheel / agent version")
    for f in os.listdir(dist):
        if f.startswith("pfh_agent-") and ".whl" in f:
            os.unlink(os.path.join(dist, f))
    for name, content in ((wheel, data), (wheel + ".manifest.json", manifest), (wheel + ".sig", base64.b64encode(sig) + b"\n")):
        with open(os.path.join(dist, name), "wb") as f:
            f.write(content)
    print("fetch-signed-wheel: signed wheel verified and installed in %s" % dist)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: fetch-signed-wheel.py SRC_DIR DIST_DIR")
    sys.exit(main(sys.argv[1], sys.argv[2]))
