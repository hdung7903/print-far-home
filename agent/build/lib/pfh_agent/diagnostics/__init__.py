"""Read-only diagnostics (CONTRACT-v2 section 6). Entry point: run_diagnostics()."""
from __future__ import annotations

import logging
import platform
from typing import Any, Dict, Optional

from .common import DIAG_TIMEOUT, Deadline, build_report, chk

log = logging.getLogger("pfh_agent.diagnostics")


def _system() -> str:
    return {"windows": "windows", "darwin": "darwin"}.get(platform.system().lower(), "linux")


def base_os(system: str) -> Dict[str, Any]:
    return {"system": system, "release": platform.release(), "version": platform.version(),
            "arch": platform.machine()}


def error_report(message: str) -> Dict[str, Any]:
    system = _system()
    return build_report(base_os(system), [], [chk("os", "fail", message, title="Chẩn đoán")])


def run_diagnostics(deadline_s: float = DIAG_TIMEOUT, system: Optional[str] = None, pjl_fn=None) -> Dict[str, Any]:
    """Collect a Report. Never raises; every collector failure becomes a check."""
    system = system or _system()
    dl = Deadline(deadline_s)
    if system == "windows":
        from . import windows as mod
    elif system == "darwin":
        from . import darwin as mod
    else:
        from . import linux as mod
    try:
        os_info, devices, checks = mod.diagnose(dl, pjl_fn=pjl_fn) if system == "windows" else mod.diagnose(dl)
    except Exception as e:  # collector bug: still return something useful
        log.exception("diagnostics failed")
        return error_report("Chẩn đoán gặp lỗi: %s: %s" % (type(e).__name__, e))
    if dl.expired():
        checks.append(chk("usb_scan", "warn", "Hết thời gian chẩn đoán (%.0fs): một số kiểm tra bị bỏ qua." % deadline_s,
                          title="Thời gian chẩn đoán"))
    try:
        from .. import selfupdate
        st, detail = selfupdate.signing_status()
        checks.append(chk("update_signing", st, detail, title="Chữ ký cập nhật agent",
                          fix="Phát hành bản có khóa công khai (docs/signed-updates.md)" if st == "info" else ""))
    except Exception:
        log.exception("update_signing check failed")
    return build_report(os_info, devices, checks)
