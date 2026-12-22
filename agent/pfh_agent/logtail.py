"""Read-only tail of the agent's own log for the admin web ("logs" WS message, CONTRACT-v9)."""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, List, Optional

DEFAULT_LINES = 300
MAX_LINES = 1000
CONSOLE_LINES = 50
MAX_BYTES = 200 * 1024     # payload cap (utf-8 bytes of "text")
MAX_LINE_CHARS = 2000
_READ_BYTES = 1024 * 1024  # never read more than 1 MB of a single file (rotation size)
BACKUPS = 3

_PATTERNS = [
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***"),
    (re.compile(r"(?i)\b((?:agent[_-]?)?token|poll[_-]?secret|secret|password|passwd|authorization)(\"?\s*[:=]\s*\"?)[^\s\"',;}]{4,}"),
     r"\1\2***"),
    (re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b"), "****-****"),  # pairing code
]


def clamp_lines(v: Any) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return DEFAULT_LINES
    return max(1, min(MAX_LINES, n))


def redact_line(line: str, secrets: Iterable[str] = ()) -> str:
    for sec in secrets:
        if sec:
            line = line.replace(sec, "***")
    for rx, rep in _PATTERNS:
        line = rx.sub(rep, line)
    return line


def _tail_lines(path: str, n: int) -> Optional[List[str]]:
    """Last n lines of a file, None when it cannot be read. utf-8 with errors='replace'."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - _READ_BYTES))
            data = f.read(_READ_BYTES)
    except OSError:
        return None
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if size > _READ_BYTES and lines:
        lines = lines[1:]  # first line is probably cut in half
    return lines[-n:] if n > 0 else []


def read_logs(path: str, lines: Any = DEFAULT_LINES, secrets: Iterable[str] = ()) -> Dict[str, Any]:
    """Blocking (run in a thread). Returns the "logs" reply fields: ok, path, text, error."""
    n = clamp_lines(lines)
    secrets = [s for s in secrets if s]
    collected: List[str] = []
    found = False
    for i, p in enumerate([path] + ["%s.%d" % (path, k) for k in range(1, BACKUPS + 1)]):
        need = n - len(collected)
        if need <= 0:
            break
        got = _tail_lines(p, need)
        if got is None:
            if i == 0:
                continue  # current file missing: an older rotation may still exist
            break
        found = True
        collected = got + collected
    console_path = os.path.join(os.path.dirname(path), "agent-console.log")
    console = _tail_lines(console_path, CONSOLE_LINES) or []
    console = [l for l in console if l.strip()]
    if not found and not console:
        return {"ok": False, "path": path, "text": "", "error": "Không tìm thấy file nhật ký (%s)" % path}

    def clean(ls: List[str]) -> List[str]:
        return [redact_line(l[:MAX_LINE_CHARS], secrets) for l in ls]

    console_text = ""
    if console:
        console_text = "\n\n===== agent-console.log (%d dòng cuối) =====\n%s" % (len(console), "\n".join(clean(console)))
    console_bytes = len(console_text.encode("utf-8"))
    if console_bytes > MAX_BYTES // 4:  # console is secondary: never starve the main log
        console_text = console_text.encode("utf-8")[-(MAX_BYTES // 4):].decode("utf-8", errors="replace")
        console_bytes = len(console_text.encode("utf-8"))
    budget = MAX_BYTES - console_bytes
    kept: List[str] = []
    used = 0
    for line in reversed(clean(collected)):
        b = len(line.encode("utf-8")) + 1
        if used + b > budget:
            break
        kept.append(line)
        used += b
    kept.reverse()
    text = "\n".join(kept) + console_text
    return {"ok": True, "path": path, "text": text, "error": ""}
