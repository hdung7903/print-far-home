"""Minimal allow-listed environment for child processes (never leaks APP_PASSWORD / SECRET_KEY / tokens)."""
import os

ALLOW = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR", "LANG", "LANGUAGE",
         "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
         "SOFFICE_PATH", "DISPLAY", "XDG_RUNTIME_DIR"}
ALLOW_PREFIX = ("LC_", "SAL_", "OOO_")
DENY = {"APP_PASSWORD", "SECRET_KEY", "LOCAL_AGENT_TOKEN", "PFH_TOKEN"}


def safe_env(extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in DENY and (k.upper() in ALLOW or k.upper().startswith(ALLOW_PREFIX))}
    if extra:
        env.update(extra)
    return env
