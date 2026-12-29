"""Archive (ZIP / RAR / 7z) -> printable member files, via libarchive's `bsdtar`. Runs in a separate, memory-limited,
killable process: `python -m app.archivework <json args>`, launched by archives.extract. Like imagework it imports nothing
from the rest of the app. Member paths are never trusted: members are only *listed* with `bsdtar -tv` and then each wanted
one is streamed to stdout (`bsdtar -xOf archive -- pattern`) into a file name generated here, so nothing is ever written
to a path chosen by the archive. Result (last stdout line): {"ok": 1, "files": [...], "skipped": [...]} or {"err": [status, msg]}."""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path

ARCHIVE_EXT = {".zip", ".rar", ".7z"}
MSG_ENCRYPTED = "File nén có mật khẩu, hãy giải nén trên máy rồi gửi từng file"
MSG_BAD = "Không đọc được file nén (file hỏng hoặc định dạng không được hỗ trợ)"
MSG_TIMEOUT = "Giải nén quá lâu (file nén quá lớn hoặc quá phức tạp)"
MSG_NO_TOOL = "Server chưa cài công cụ giải nén (bsdtar)"
MAX_LINE = 8192
JUNK_DIRS = {"__macosx"}
JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}

_LINE = re.compile(rb"^(?P<mode>[-a-zA-Z?]{10})\s+\d+\s+\S+\s+\S+\s+(?P<size>\d+)\s+"
                   rb"\S+\s+\d+\s+(?:\d{1,2}:\d{2}|\d{4})\s(?P<name>.*)$")
_CRYPT = re.compile(r"passphrase|password|encrypt", re.I)


class Abort(Exception):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class _Err:
    """Drains bsdtar's stderr in a thread (an encrypted archive makes it print 'Enter passphrase:' forever, which would
    otherwise fill the pipe) and flags encryption as soon as it is seen."""

    def __init__(self, proc: subprocess.Popen):
        self.buf = ""
        self.crypt = threading.Event()
        self.t = threading.Thread(target=self._run, args=(proc.stderr,), daemon=True)
        self.t.start()

    def _run(self, f) -> None:
        try:
            while True:
                chunk = f.read1(4096) if hasattr(f, "read1") else f.read(4096)
                if not chunk:
                    return
                if len(self.buf) < 20000:
                    self.buf += chunk.decode("utf-8", "replace")
                if _CRYPT.search(self.buf):
                    self.crypt.set()
        except Exception:
            return


def _kill(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
    except Exception:
        pass


def _env() -> dict:
    e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}
    if os.environ.get("LD_LIBRARY_PATH"):
        e["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
    return e


def _escape(name: bytes) -> bytes:
    """bsdtar treats member arguments as glob patterns: neutralise the metacharacters."""
    return re.sub(rb"([\\*?\[])", rb"\\\1", name)


def display_name(raw: bytes) -> str:
    """Basename only (either separator), NFC, control characters dropped; '' when nothing usable is left."""
    s = unicodedata.normalize("NFC", raw.decode("utf-8", "replace")).replace("\\", "/")
    s = s.rsplit("/", 1)[-1]
    s = "".join(c for c in s if c.isprintable()).strip(" .")
    return "" if s in ("", ".", "..") else s


def is_junk(raw: bytes) -> bool:
    parts = [p.lower() for p in unicodedata.normalize("NFC", raw.decode("utf-8", "replace")).replace("\\", "/").split("/")]
    base = parts[-1]
    return (any(p in JUNK_DIRS for p in parts[:-1]) or base in JUNK_NAMES or base.startswith(("._", "~$")))


def natural_key(raw: bytes) -> list:
    """Natural order of the member path ("2.1." < "10."), case-insensitive, NFC."""
    s = unicodedata.normalize("NFC", raw.decode("utf-8", "replace")).lower()
    return [(1, int(t), "") if t.isdigit() else (0, 0, t) for t in re.findall(r"\d+|\D", s)]


def list_members(bsdtar: str, src: str, max_entries: int, deadline: float) -> tuple[list[tuple[bytes, int]], int]:
    """([(raw_name, size)] of regular files among the first `max_entries` entries, number of entries seen)."""
    proc = subprocess.Popen([bsdtar, "-tvf", src, "--numeric-owner"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=_env(), stdin=subprocess.DEVNULL)
    out: list[tuple[bytes, int]] = []
    seen = 0
    truncated = False
    errs = _Err(proc)
    try:
        while True:
            if time.monotonic() > deadline:
                raise Abort(MSG_TIMEOUT)
            if errs.crypt.is_set():
                raise Abort(MSG_ENCRYPTED)
            line = proc.stdout.readline(MAX_LINE)
            if not line:
                break
            if seen >= max_entries:
                truncated = True
                break  # never read an unbounded listing
            seen += 1
            m = _LINE.match(line.rstrip(b"\r\n"))
            if m and m["mode"][:1] == b"-" and m["name"]:
                out.append((m["name"], int(m["size"])))
    finally:
        if truncated or proc.poll() is None:
            _kill(proc)
        proc.wait()
        errs.t.join(2)
    err = errs.buf
    if not truncated and proc.returncode != 0:
        if _CRYPT.search(err):
            raise Abort(MSG_ENCRYPTED)
        if not out:
            raise Abort(MSG_BAD)
    return out, seen if not truncated else seen + 1


def extract_member(bsdtar: str, src: str, raw: bytes, dest: Path, declared: int, cap: int, deadline: float) -> None:
    """Stream one member to `dest`, never more than min(declared, cap) bytes; the byte count must equal the listed size."""
    limit = min(declared, cap)
    proc = subprocess.Popen([bsdtar, "-xOf", src, "--", _escape(raw)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=_env(), stdin=subprocess.DEVNULL)
    n = 0
    over = False
    errs = _Err(proc)
    try:
        with dest.open("wb") as f:
            while True:
                if time.monotonic() > deadline:
                    raise Abort(MSG_TIMEOUT)
                if errs.crypt.is_set():
                    break
                chunk = proc.stdout.read(1 << 20)
                if not chunk:
                    break
                n += len(chunk)
                if n > limit:
                    over = True
                    break
                f.write(chunk)
    finally:
        if over or errs.crypt.is_set() or proc.poll() is None:
            _kill(proc)
        proc.wait()
        errs.t.join(2)
    err = errs.buf
    if over:
        dest.unlink(missing_ok=True)
        raise ValueError("size mismatch")
    if _CRYPT.search(err):
        dest.unlink(missing_ok=True)
        raise Abort(MSG_ENCRYPTED)
    if proc.returncode != 0 or n != declared:
        dest.unlink(missing_ok=True)
        raise ValueError("unreadable")


def run(src: str, outdir: Path, allowed: set[str], max_entries: int, max_files: int, per_file: int, total_cap: int,
        timeout: float) -> dict:
    bsdtar = shutil.which("bsdtar")
    if not bsdtar:
        raise Abort(MSG_NO_TOOL)
    deadline = time.monotonic() + timeout
    members, seen = list_members(bsdtar, src, max_entries, deadline)
    names = [m[0] for m in members]
    members = sorted(members, key=lambda m: natural_key(m[0]))
    dup = {n for n in names if names.count(n) > 1} if len(names) < 5000 else set()
    files, skipped = [], []
    total = 0
    for raw, size in members:
        if is_junk(raw):
            continue
        name = display_name(raw)
        if not name:
            continue
        ext = Path(name).suffix.lower()
        if ext in ARCHIVE_EXT:
            skipped.append({"name": name, "reason": "file nén lồng nhau"})
        elif ext not in allowed:
            skipped.append({"name": name, "reason": "không in được"})
        elif raw in dup:
            skipped.append({"name": name, "reason": "trùng tên trong file nén"})
        elif size == 0:
            skipped.append({"name": name, "reason": "file rỗng"})
        elif size > per_file:
            skipped.append({"name": name, "reason": "file quá lớn"})
        elif len(files) >= max_files:
            skipped.append({"name": name, "reason": f"vượt quá {max_files} file"})
        elif total + size > total_cap:
            skipped.append({"name": name, "reason": "vượt giới hạn dung lượng giải nén"})
        else:
            dest = outdir / f"f{len(files):03d}{ext}"
            try:
                extract_member(bsdtar, src, raw, dest, size, per_file, deadline)
            except ValueError:
                skipped.append({"name": name, "reason": "không đọc được"})
                continue
            total += size
            files.append({"path": str(dest), "name": name, "size": size})
    return {"ok": 1, "files": files, "skipped": skipped, "entries": seen}


def _limit_resources() -> None:
    if os.name != "posix":
        return
    try:
        import resource
        mb = int(os.environ.get("ARCHIVE_WORKER_MEM_MB", "0") or 0)
        fs = int(os.environ.get("ARCHIVE_WORKER_FSIZE_MB", "0") or 0)
        if mb > 0:
            resource.setrlimit(resource.RLIMIT_AS, (mb << 20, mb << 20))
        if fs > 0:
            resource.setrlimit(resource.RLIMIT_FSIZE, (fs << 20, fs << 20))
    except Exception as e:
        sys.stderr.write(f"archivework: could not apply resource limits: {type(e).__name__}: {e}\n")


def main(argv: list[str]) -> int:
    _limit_resources()
    try:
        src, outdir, allowed, max_entries, max_files, per_file, total_cap, timeout = json.loads(argv[1])
        res = run(src, Path(outdir), set(allowed), int(max_entries), int(max_files), int(per_file), int(total_cap),
                  float(timeout))
    except Abort as e:
        res = {"err": [400, e.detail]}
    except MemoryError:
        res = {"err": [400, MSG_BAD]}
    except Exception as e:
        sys.stderr.write(f"archivework failed: {type(e).__name__}: {e}\n")
        res = {"err": [400, MSG_BAD]}
    sys.stdout.write("\n" + json.dumps(res))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
