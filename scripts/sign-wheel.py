#!/usr/bin/env python3
"""Sign agent wheels (run by .github/workflows/release-agent.yml; see docs/signed-updates.md).

Usage: sign-wheel.py DIR
Writes <wheel>.manifest.json and <wheel>.sig next to each pfh_agent-*.whl in DIR.
  manifest  canonical JSON {"name","sha256","version"} (sorted keys, no spaces)
  .sig      base64 ed25519 over b"pfh-agent-update-v1\\n" + manifest bytes
The seed (base64 raw 32 bytes) is read from the environment variable PFH_UPDATE_SIGNING_KEY only.

Fails closed against agent/pfh_agent/update_keys.py TRUSTED_KEYS: with keys set, a missing seed or a seed whose
public key is not listed exits 1 (agents would reject the release). Only with TRUSTED_KEYS empty may it skip
signing (exit 0). Every signature is verified again with cryptography and with the agent's own pure-Python
verifier before being written."""
import base64
import hashlib
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT_PKG = os.path.join(HERE, "..", "agent", "pfh_agent")
WHEEL = re.compile(r"^pfh_agent-([0-9][0-9A-Za-z.+]*)-py3-none-any\.whl$")
DOMAIN = b"pfh-agent-update-v1\n"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(AGENT_PKG, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def trusted_keys() -> list:
    return list(_load("pfh_update_keys", "update_keys.py").TRUSTED_KEYS)


def main(d: str, trusted=None) -> int:
    if trusted is None:
        trusted = trusted_keys()
    seed_b64 = os.environ.get("PFH_UPDATE_SIGNING_KEY", "").strip()
    if not seed_b64:
        if trusted:
            print("sign-wheel: ERROR: update_keys.py has trusted keys but PFH_UPDATE_SIGNING_KEY is not set: "
                  "refusing to produce an unsigned release", file=sys.stderr)
            return 1
        print("sign-wheel: PFH_UPDATE_SIGNING_KEY not set and no trusted keys: wheels left unsigned", file=sys.stderr)
        return 0
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    try:
        seed = base64.b64decode(seed_b64, validate=True)
    except ValueError:
        seed = b""
    if len(seed) != 32:
        print("sign-wheel: ERROR: signing key must be a base64 raw 32-byte seed", file=sys.stderr)
        return 1
    key = Ed25519PrivateKey.from_private_bytes(seed)
    pub = key.public_key()
    pub_raw = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    if trusted and base64.b64encode(pub_raw).decode() not in [t.strip() for t in trusted]:
        print("sign-wheel: ERROR: the signing key's public key is not in update_keys.py TRUSTED_KEYS: "
              "agents would reject this release", file=sys.stderr)
        return 1
    pure = _load("pfh_ed25519", "ed25519.py")
    n = 0
    for name in sorted(os.listdir(d)):
        m = WHEEL.match(name)
        if not m:
            continue
        with open(os.path.join(d, name), "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        manifest = json.dumps({"name": name, "sha256": sha, "version": m.group(1)},
                              sort_keys=True, separators=(",", ":")).encode()
        sig = key.sign(DOMAIN + manifest)
        pub.verify(sig, DOMAIN + manifest)  # raises InvalidSignature
        if not pure.verify(pub_raw, DOMAIN + manifest, sig):
            print("sign-wheel: ERROR: the agent's verifier rejects the signature just made", file=sys.stderr)
            return 1
        with open(os.path.join(d, name + ".manifest.json"), "wb") as f:
            f.write(manifest)
        with open(os.path.join(d, name + ".sig"), "w") as f:
            f.write(base64.b64encode(sig).decode() + "\n")
        n += 1
        print("sign-wheel: signed %s" % name)
    if not n:
        print("sign-wheel: ERROR: no pfh_agent wheel in %s" % d, file=sys.stderr)
    return 0 if n else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: sign-wheel.py DIR")
    sys.exit(main(sys.argv[1]))
