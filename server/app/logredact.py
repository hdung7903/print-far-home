"""Log-line redaction for agent logs relayed through the hub (copy of the one in agent/pfh_agent/logtail.py:
keep them identical). Defence in depth: the agent already scrubs, the hub scrubs again."""
import re
from typing import Iterable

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


MAX_LINE_CHARS = 2000  # same cap as the agent; also keeps the regexes linear on a hostile agent's reply


def redact_text(text: str) -> str:
    return "\n".join(redact_line(l[:MAX_LINE_CHARS]) for l in text.split("\n"))
