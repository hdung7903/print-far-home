"""Backend interface + helpers shared by CUPS and Windows backends."""
from __future__ import annotations

import abc
import socket
import time
from typing import Any, Dict, Iterable, List, Optional, Set


class BackendError(RuntimeError):
    pass


MEDIA_VALUES = ("A4", "A5", "A6", "B5", "Letter", "Legal", "Executive")
# Hub-side pre-processing aliases (CONTRACT-v2 section 4): what an entry of `preprocessed` covers.
_PRE_ALIASES = {
    "page_selection": ("page_ranges", "page_set", "reverse"),
    "pages": ("page_ranges", "page_set", "reverse"),
    "nup": ("pages_per_sheet",),
    "n_up": ("pages_per_sheet",),
    "scale": ("scaling", "scale_percent"),
    "scale_percent": ("scaling", "scale_percent"),
    "custom_scale": ("scaling", "scale_percent"),
    "rotate": ("orientation",),
}


def default_options() -> Dict[str, Any]:
    return {"copies": 1, "collate": True, "duplex": "one-sided", "color": "auto", "media": "A4",
            "orientation": "auto", "page_ranges": "", "page_set": "all", "reverse": False,
            "pages_per_sheet": 1, "scaling": "fit", "scale_percent": 100, "quality": "normal", "tray": ""}


def _bool(v: Any, default: bool) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes", "on")
    return default if v is None else bool(v)


def _choice(v: Any, allowed, default):
    return v if v in allowed else default


def normalize_options(opts: Dict[str, Any] | None) -> Dict[str, Any]:
    """PrintOptions v2 with defaults; v1 payloads (fit_to_page only) are mapped to `scaling`."""
    raw = {k: v for k, v in (opts or {}).items() if v is not None}
    out = default_options()
    out.update({k: v for k, v in raw.items() if k in out})
    try:
        out["copies"] = max(1, min(int(out["copies"]), 99))
    except (TypeError, ValueError):
        out["copies"] = 1
    try:
        out["pages_per_sheet"] = int(out["pages_per_sheet"])
    except (TypeError, ValueError):
        out["pages_per_sheet"] = 1
    if out["pages_per_sheet"] not in (1, 2, 4, 6, 9, 16):
        out["pages_per_sheet"] = 1
    try:
        out["scale_percent"] = max(10, min(int(out["scale_percent"]), 400))
    except (TypeError, ValueError):
        out["scale_percent"] = 100
    out["collate"] = _bool(out["collate"], True)
    out["reverse"] = _bool(out["reverse"], False)
    if "scaling" not in raw and "fit_to_page" in raw:
        out["scaling"] = "fit" if _bool(raw["fit_to_page"], True) else "actual"
    out["scaling"] = _choice(out["scaling"], ("fit", "actual", "fill", "custom"), "fit")
    out["duplex"] = _choice(out["duplex"], ("one-sided", "two-sided-long-edge", "two-sided-short-edge"), "one-sided")
    out["color"] = _choice(out["color"], ("auto", "monochrome", "color"), "auto")
    out["media"] = _choice(out["media"], MEDIA_VALUES, "A4")
    out["orientation"] = _choice(out["orientation"], ("auto", "portrait", "landscape"), "auto")
    out["page_set"] = _choice(out["page_set"], ("all", "odd", "even"), "all")
    out["quality"] = _choice(out["quality"], ("draft", "normal", "high"), "normal")
    out["page_ranges"] = str(out["page_ranges"] or "").replace(" ", "")
    out["tray"] = str(out["tray"] or "").strip()
    out["fit_to_page"] = out["scaling"] == "fit"  # legacy mirror
    return out


def preprocessed_set(preprocessed: Optional[Iterable[str]]) -> Set[str]:
    """Option names the hub already applied to the PDF (agent must not apply them again)."""
    out: Set[str] = set()
    for name in preprocessed or []:
        name = str(name)
        out.add(name)
        out.update(_PRE_ALIASES.get(name, ()))
    return out


class Backend(abc.ABC):
    @abc.abstractmethod
    def list_printers(self) -> List[Dict[str, Any]]:
        """AgentPrinter dicts: id,name,model,uri,state,message,is_brother,connection,is_default."""

    def printer_status(self, printer_id: str) -> Optional[Dict[str, Any]]:
        """Normalised supply/state (printerstatus.status_*); None when the backend cannot tell."""
        return None

    def preflight(self, printer_id: str) -> str:
        """Called (in a thread, strictly before print_pdf) to learn of a stopped printer: returns a job message or ''.
        Must be fast (capped) and never raise."""
        return ""

    @abc.abstractmethod
    def print_pdf(self, printer_id: str, path: str, options: Dict[str, Any], title: str, job_id: str = "",
                  preprocessed: Optional[List[str]] = None) -> Any:
        """Submit a PDF; return an opaque local job handle. `preprocessed` lists option names the hub
        already applied to the PDF (skipped here)."""

    @abc.abstractmethod
    def job_state(self, handle: Any) -> str:
        """'printing' | 'completed' | 'failed'"""

    def job_message(self, handle: Any) -> str:
        return ""

    @abc.abstractmethod
    def cancel(self, handle: Any) -> None:
        ...

    def export_handle(self, handle: Any) -> Any:
        """JSON-serialisable record of a job handle (persisted so it survives an agent restart)."""
        return handle

    def import_handle(self, record: Any) -> Any:
        """Rebuild a handle from export_handle() output; None if unusable."""
        return record

    @abc.abstractmethod
    def print_test_page(self, printer_id: str) -> Any:
        ...


def _pdf_escape(s: str) -> str:
    s = s.encode("ascii", "replace").decode("ascii")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_test_pdf(lines: List[str] | None = None) -> bytes:
    """Hand-written minimal one-page A4 PDF (Helvetica, ASCII only)."""
    if lines is None:
        lines = ["Print Far Home - trang in thu (test page)",
                 "Host: %s" % socket.gethostname(),
                 "Time: %s" % time.strftime("%Y-%m-%d %H:%M:%S")]
    content = ["BT", "/F1 20 Tf", "60 780 Td", "24 TL"]
    for i, ln in enumerate(lines):
        content.append("(%s) Tj" % _pdf_escape(ln))
        if i < len(lines) - 1:
            content.append("T*")
    content.append("ET")
    stream = "\n".join(content).encode("ascii")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)
