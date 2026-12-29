"""Configuration: CLI flags > environment (PFH_*) > JSON config file > defaults."""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence


class ConfigError(Exception):
    pass


@dataclass
class Config:
    server: str = ""
    token: str = ""
    only_brother: bool = True
    auto_setup: bool = True
    sumatra: str = ""
    auto_update: bool = True
    status_poll: float = 0.0              # seconds between printer status reads; 0 = default (15 on Windows, 60 elsewhere)
    pjl_status: Optional[bool] = None     # experimental PJL query over USB (Windows); None = auto (Brother on USB)


_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n"}


def parse_bool(value, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    return default


def default_config_paths(environ: Optional[Dict[str, str]] = None) -> List[str]:
    environ = os.environ if environ is None else environ
    paths = []
    if environ.get("APPDATA"):
        paths.append(os.path.join(environ["APPDATA"], "pfh-agent.json"))
    paths.append(os.path.join(os.path.expanduser("~"), ".config", "pfh-agent.json"))
    return paths


def read_config_file(paths: Sequence[str]) -> Dict[str, object]:
    for p in paths:
        if p and os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8-sig") as f:
                    data = json.load(f)
            except (OSError, ValueError) as e:
                raise ConfigError("Không đọc được %s: %s" % (p, e))
            if not isinstance(data, dict):
                raise ConfigError("%s phải là JSON object" % p)
            return data
    return {}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pfh-agent", description="Print Far Home agent")
    p.add_argument("--server", help="Hub URL, e.g. https://print.example.com (PFH_SERVER)")
    p.add_argument("--token", help="Agent token (PFH_TOKEN)")
    p.add_argument("--only-brother", nargs="?", const="true", metavar="BOOL",
                   help="Only report Brother printers (PFH_ONLY_BROTHER, default true)")
    p.add_argument("--auto-setup", nargs="?", const="true", metavar="BOOL",
                   help="Auto-create CUPS queues for USB Brother printers (PFH_AUTO_SETUP, default true)")
    p.add_argument("--sumatra", help="Windows: path to SumatraPDF.exe (PFH_SUMATRA)")
    p.add_argument("--no-auto-update", action="store_true",
                   help="Refuse hub-pushed self-updates (PFH_NO_AUTO_UPDATE=1, or auto_update=false in the config file)")
    p.add_argument("--config", help="Path to JSON config file (PFH_CONFIG)")
    return p


def load_config(argv: Optional[Sequence[str]] = None,
                environ: Optional[Dict[str, str]] = None,
                config_paths: Optional[Sequence[str]] = None) -> Config:
    environ = os.environ if environ is None else environ
    args = build_parser().parse_args(list(argv) if argv is not None else sys.argv[1:])

    cfg_path = args.config or environ.get("PFH_CONFIG")
    paths = [cfg_path] if cfg_path else (list(config_paths) if config_paths is not None
                                         else default_config_paths(environ))
    filedata = read_config_file(paths)

    def pick(name: str, cli_value, env_name: str):
        if cli_value is not None:
            return cli_value
        if environ.get(env_name) not in (None, ""):
            return environ[env_name]
        return filedata.get(name)

    cfg = Config()
    cfg.server = str(pick("server", args.server, "PFH_SERVER") or "").strip().rstrip("/")
    cfg.token = str(pick("token", args.token, "PFH_TOKEN") or "").strip()
    cfg.only_brother = parse_bool(pick("only_brother", args.only_brother, "PFH_ONLY_BROTHER"), True)
    cfg.auto_setup = parse_bool(pick("auto_setup", args.auto_setup, "PFH_AUTO_SETUP"), True)
    cfg.sumatra = str(pick("sumatra", args.sumatra, "PFH_SUMATRA") or "").strip()
    cfg.auto_update = (parse_bool(filedata.get("auto_update"), True)
                       and not args.no_auto_update
                       and not parse_bool(environ.get("PFH_NO_AUTO_UPDATE"), False))

    try:
        sp = float(pick("status_poll", None, "PFH_STATUS_POLL") or 0)
    except (TypeError, ValueError):
        sp = 0.0
    cfg.status_poll = max(5.0, min(sp, 600.0)) if sp > 0 else 0.0
    pj = pick("pjl_status", None, "PFH_PJL_STATUS")
    cfg.pjl_status = None if pj in (None, "") else parse_bool(pj, True)

    if not cfg.server:
        raise ConfigError("Thiếu --server / PFH_SERVER")
    if not cfg.server.startswith(("http://", "https://")):
        raise ConfigError("server phải bắt đầu bằng http:// hoặc https://")
    from .netutil import HTTP_REFUSED_MSG, http_allowed
    if not http_allowed(cfg.server, environ, filedata.get("allow_http")):
        raise ConfigError(HTTP_REFUSED_MSG)
    if not cfg.token:
        raise ConfigError("Thiếu --token / PFH_TOKEN")
    return cfg
