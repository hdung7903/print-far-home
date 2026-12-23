#!/usr/bin/env python3
"""Generate an ed25519 key pair for signing agent updates. Needs `pip install cryptography`.

Prints the seed (PFH_UPDATE_SIGNING_KEY, a build secret: never commit it) and the public key (goes into
agent/pfh_agent/update_keys.py). Run it on your own machine and store the seed in a password manager."""
import base64
import sys

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    sys.exit("Cần cài: pip install cryptography")

k = Ed25519PrivateKey.generate()
raw = serialization.Encoding.Raw
seed = k.private_bytes(raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
pub = k.public_key().public_bytes(raw, serialization.PublicFormat.Raw)
print("PFH_UPDATE_SIGNING_KEY (secret, build secret only):\n  " + base64.b64encode(seed).decode())
print("Public key (put in agent/pfh_agent/update_keys.py TRUSTED_KEYS):\n  " + base64.b64encode(pub).decode())
