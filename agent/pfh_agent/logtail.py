"""Read-only tail of the agent's own log for the admin web ("logs" WS message, CONTRACT-v9).

Keep the redaction half of this file identical to server/app/logredact.py (the hub scrubs again)."""
from __future__ import annotations

import glob
import os
import re
from typing import Any, Iterable, List, Dict, Optional, Tuple

DEFAULT_LINES = 300
MAX_LINES = 1000
CONSOLE_LINES = 50
MAX_BYTES = 200 * 1024     # payload cap (utf-8 bytes of "text")
MAX_LINE_CHARS = 2000
_READ_BYTES = 1024 * 1024  # never read more than 1 MB of a single file (rotation size)
BACKUPS = 3

# ---------------------------------------------------------------- redaction
_PATTERNS = [
    (re.compile(r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]{0,31}://)[^/\s]{0,512}@"), r"\1***@"),                    # uri userinfo
    (re.compile(r"(?i)(?<![a-z0-9+.-])((?:https?|wss?)://[^\s?#\"']{0,2048})\?[^\s\"']*"), r"\1?***"),          # url query string
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***"),
    (re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]{8,}"), "Basic ***"),
    (re.compile(r"\bbot\d+:[A-Za-z0-9_-]{30,}"), "bot***"),                                # telegram bot token
    # key=value / 'key': 'value' / "key": "value"; the key may carry a prefix (PFH_TOKEN, APP_PASSWORD, poll_secret);
    # a quoted value is redacted whole even with spaces inside
    (re.compile(r"(?i)(['\"]?\b\w{0,64}(?:token|secret|password|passwd|key|authorization)\w{0,64}['\"]?\s*[:=]\s*)"
                r"(?:\"(?:\\.|[^\"\\])*\"|'[^']*'|[^\s\"',;}]+)"), r"\1***"),
    (re.compile(r"\b[2-9A-HJKMNP-Z]{4}-[2-9A-HJKMNP-Z]{4}\b"), "****-****"),               # pairing code (server ALPHABET)
]


def redact_line(line: str, secrets: Iterable[str] = ()) -> str:
    for sec in secrets:
        if sec:
            line = line.replace(sec, "***")
    for rx, rep in _PATTERNS:
        line = rx.sub(rep, line)
    return line


# ---------------------------------------------------------------- reading
def clamp_lines(v: Any) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return DEFAULT_LINES
    return max(1, min(MAX_LINES, n))


def _tail_lines(path: str, n: int) -> Optional[Tuple[List[str], bool]]:
    """(last n lines, truncated) of a file; None when unreadable. truncated = the file is bigger than the read cap."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - _READ_BYTES)
            f.seek(max(0, start - 1))
            data = f.read(_READ_BYTES + 1)
    except OSError:
        return None
    cut = start > 0
    if cut:
        starts_on_line = data[:1] == b"\n"
        data = data[1:]
    lines = data.decode("utf-8", errors="replace").splitlines()
    if cut and not starts_on_line and len(lines) > 1:
        lines = lines[1:]  # the first line is cut in half (a lone giant line is kept: better than nothing)
    return (lines[-n:] if n > 0 else []), cut


def _newest_pid_log(path: str) -> Optional[str]:
    """agent.<pid>.log: where logging goes after a failed rotation (Windows); newest by mtime."""
    d, base = os.path.split(path)
    stem = os.path.splitext(base)[0]
    best, best_m = None, -1.0
    for p in glob.glob(os.path.join(glob.escape(d), glob.escape(stem) + ".*.log")):
        try:
            m = os.path.getmtime(p)
        except OSError:
            continue
        if m > best_m:
            best, best_m = p, m
    return best


def read_logs(path: str, lines: Any = DEFAULT_LINES, secrets: Iterable[str] = ()) -> Dict[str, Any]:
    """Blocking (run in a thread). Returns the "logs" reply fields: ok, path, text, error."""
    n = clamp_lines(lines)
    secrets = [s for s in secrets if s]
    pid = _newest_pid_log(path)
    try:
        if pid and os.path.getmtime(pid) < os.path.getmtime(path):
            pid = None  # left over from an old failed rotation: not the newest lines
    except OSError:
        pass  # agent.log missing: the pid log is all there is
    chain = ([pid] if pid else []) + [path] + ["%s.%d" % (path, k) for k in range(1, BACKUPS + 1)]  # newest first
    collected: List[str] = []
    found = False
    for p in chain:
        need = n - len(collected)
        if need <= 0:
            break
        got = _tail_lines(p, need)
        if got is None:
            continue  # e.g. current file missing but an older rotation exists
        found = True
        collected = got[0] + collected
        if got[1]:
            break  # file over the read cap: older files would not be contiguous
    cdir = os.path.dirname(path)
    console: List[str] = []
    for p in (os.path.join(cdir, "agent-console.log.1"), os.path.join(cdir, "agent-console.log")):
        got = _tail_lines(p, CONSOLE_LINES)
        if got:
            console += [l for l in got[0] if l.strip()]
    console = console[-CONSOLE_LINES:]
    if not found and not console:
        return {"ok": False, "path": path, "text": "", "error": "Không tìm thấy file nhật ký (%s)" % path}

    def clean(ls: List[str]) -> List[str]:
        return [redact_line(l[:MAX_LINE_CHARS], secrets) for l in ls]

    console_text = ""
    if console:
        body = "\n".join(clean(console)).encode("utf-8")
        if len(body) > MAX_BYTES // 4:  # console is secondary: never starve the main log
            body = body[-(MAX_BYTES // 4):]
        console_text = "\n\n===== agent-console.log (%d dòng cuối) =====\n%s" % (len(console), body.decode("utf-8", errors="replace"))
    budget = MAX_BYTES - len(console_text.encode("utf-8"))
    kept: List[str] = []
    used = 0
    for line in reversed(clean(collected)):
        b = len(line.encode("utf-8")) + 1
        if used + b > budget:
            break
        kept.append(line)
        used += b
    kept.reverse()
    return {"ok": True, "path": path, "text": "\n".join(kept) + console_text, "error": ""}
