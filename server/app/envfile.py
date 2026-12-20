"""Tiny KEY=VALUE env-file loader (no dependencies). Must not import config."""
import os
from pathlib import Path


def parse(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        out[key] = val
    return out


def load(path: str | None) -> dict[str, str]:
    """Apply the file to os.environ without overriding variables that are already set."""
    if not path:
        return {}
    p = Path(path)
    if not p.is_file():
        raise SystemExit(f"Không tìm thấy PFH_ENV_FILE: {p}")
    vals = parse(p.read_text(encoding="utf-8"))
    for k, v in vals.items():
        os.environ.setdefault(k, v)
    return vals
