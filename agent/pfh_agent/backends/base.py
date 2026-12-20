"""Backend interface + helpers shared by CUPS and Windows backends."""
from __future__ import annotations

import abc
import socket
import time
from typing import Any, Dict, List


class BackendError(RuntimeError):
    pass


def default_options() -> Dict[str, Any]:
    return {"copies": 1, "duplex": "one-sided", "color": "auto", "page_ranges": "",
            "media": "A4", "orientation": "auto", "fit_to_page": True, "pages_per_sheet": 1}


def normalize_options(opts: Dict[str, Any] | None) -> Dict[str, Any]:
    out = default_options()
    out.update({k: v for k, v in (opts or {}).items() if v is not None})
    try:
        out["copies"] = max(1, min(int(out["copies"]), 99))
    except (TypeError, ValueError):
        out["copies"] = 1
    try:
        out["pages_per_sheet"] = int(out["pages_per_sheet"])
    except (TypeError, ValueError):
        out["pages_per_sheet"] = 1
    if isinstance(out["fit_to_page"], str):
        out["fit_to_page"] = out["fit_to_page"].lower() == "true"
    out["page_ranges"] = str(out["page_ranges"] or "").replace(" ", "")
    return out


class Backend(abc.ABC):
    @abc.abstractmethod
    def list_printers(self) -> List[Dict[str, Any]]:
        """AgentPrinter dicts: id,name,model,uri,state,message,is_brother,connection,is_default."""

    @abc.abstractmethod
    def print_pdf(self, printer_id: str, path: str, options: Dict[str, Any], title: str, job_id: str = "") -> Any:
        """Submit a PDF; return an opaque local job handle."""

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
