"""Ed25519 public keys trusted to sign agent updates (see docs/signed-updates.md).

Each entry is a base64 raw 32-byte public key (printed by scripts/gen-update-key.py). A list so keys can rotate:
ship a release signed with the old key that carries both, then drop the old one.

Production key below (seed only in the GitHub environment `release`). EMPTY list = transition mode: updates are checked with sha256 only, as before signing existed. Once any key is
listed here, every update must carry a valid signature by one of them, otherwise it is refused."""
from typing import List

TRUSTED_KEYS: List[str] = ["tUa5aGGCFA9y9X+8OQd9ku+8v5olsMiGqgqLqPLHWys="]
