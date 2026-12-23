#!/usr/bin/env python3
"""Sign agent wheels: writes <wheel>.manifest.json and <wheel>.sig next to each wheel in a directory.

Usage: sign-wheel.py DIR
Key: env PFH_UPDATE_SIGNING_KEY (base64 raw 32-byte seed), or the file /run/secrets/PFH_UPDATE_SIGNING_KEY
(Docker BuildKit secret). No key = prints a notice, writes nothing, exits 0 (hub then advertises signed:false).
The manifest is {"name","sha256","version"} as canonical JSON (sorted keys, no spaces); the signature is
base64 ed25519 over those exact bytes."""
import base64
import hashlib
import json
import os
import re
import sys

WHEEL = re.compile(r"^pfh_agent-([0-9][0-9A-Za-z.+]*)-py3-none-any\.whl$")


def load_seed() -> str:
    v = os.environ.get("PFH_UPDATE_SIGNING_KEY", "").strip()
    if not v:
        try:
            v = open("/run/secrets/PFH_UPDATE_SIGNING_KEY").read().strip()
        except OSError:
            v = ""
    return v


def main(d: str) -> int:
    seed_b64 = load_seed()
    if not seed_b64:
        print("sign-wheel: PFH_UPDATE_SIGNING_KEY not set: wheels left unsigned", file=sys.stderr)
        return 0
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    seed = base64.b64decode(seed_b64, validate=True)
    if len(seed) != 32:
        print("sign-wheel: signing key must be a base64 raw 32-byte seed", file=sys.stderr)
        return 1
    key = Ed25519PrivateKey.from_private_bytes(seed)
    n = 0
    for name in sorted(os.listdir(d)):
        m = WHEEL.match(name)
        if not m:
            continue
        with open(os.path.join(d, name), "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        manifest = json.dumps({"name": name, "sha256": sha, "version": m.group(1)},
                              sort_keys=True, separators=(",", ":")).encode()
        with open(os.path.join(d, name + ".manifest.json"), "wb") as f:
            f.write(manifest)
        with open(os.path.join(d, name + ".sig"), "w") as f:
            f.write(base64.b64encode(key.sign(manifest)).decode() + "\n")
        n += 1
        print("sign-wheel: signed %s" % name)
    return 0 if n else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: sign-wheel.py DIR")
    sys.exit(main(sys.argv[1]))
