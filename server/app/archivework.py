"""Archive (ZIP / RAR / 7z) -> printable member files, via libarchive's `bsdtar`. Runs in a separate, memory-limited,
killable process: `python -m app.archivework <json args>`, launched by archives.extract. Like imagework it imports nothing
from the rest of the app. Member paths are never trusted: members are first *listed* (`bsdtar -tv`), then ALL wanted ones
are read in ONE pass (`bsdtar -cf - --format pax --include=... @archive`, a tar stream parsed in memory with `tarfile`)
and copied into file names generated here, so nothing is ever written to a path chosen by the archive and the archive
is decompressed once, not once per member. Result (last stdout line): {"ok": 1, ...} or {"err": [status, msg]}."""
import atexit
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import unicodedata
from pathlib import Path

ARCHIVE_EXT = {".zip", ".rar", ".7z"}
MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"Rar!\x1a\x07", b"7z\xbc\xaf\x27\x1c")
MSG_ENCRYPTED = "File nén có mật khẩu, hãy giải nén trên máy rồi gửi từng file"
MSG_BAD = "Không đọc được file nén (file hỏng hoặc định dạng không được hỗ trợ)"
MSG_FORMAT = "File nén không hợp lệ hoặc không hỗ trợ (chỉ ZIP, RAR, 7z)"
MSG_TOO_BIG = "File nén quá lớn để giải nén trên máy chủ"
MSG_EXEC = "File chạy được (exe, script…) không được phép in."
EXEC_EXTS = {".exe", ".scr", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".hta", ".jar", ".apk", ".msi", ".lnk",
             ".iso", ".com", ".dll"}
# MZ/PE, ELF, Mach-O (thin and fat, both byte orders; CAFEBABE is also a Java class), "#!" scripts, Windows .lnk header
EXEC_MAGICS = (b"MZ", b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
               b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf", b"\xbe\xba\xfe\xca", b"\xbf\xba\xfe\xca", b"#!",
               b"L\x00\x00\x00\x01\x14\x02\x00")
MSG_SFX = "File nén tự giải nén (.exe) không hỗ trợ, hãy nén lại bằng ZIP/RAR/7z thường"
MSG_REST_SKIPPED = "file nén quá lớn, phần còn lại bị bỏ qua"
MSG_NAME_BAD = "tên file không đọc được"
MSG_TIMEOUT = "Giải nén quá lâu (file nén quá lớn hoặc quá phức tạp)"
MSG_NO_TOOL = "Server chưa cài công cụ giải nén (bsdtar)"
MSG_TOO_MANY_OFFICE = "quá nhiều file Word/Excel trong một lần"
MAX_LINE = 8192
JUNK_DIRS = {"__macosx"}
JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}

_LINE = re.compile(rb"^(?P<mode>[-a-zA-Z?]{10})\s+\d+\s+\S+\s+\S+\s+(?P<size>\d+)\s+"
                   rb"\S+\s+\d+\s+(?:\d{1,2}:\d{2}|\d{4})\s(?P<name>.*)$")
_CRYPT = re.compile(r"passphrase|password|encrypt", re.I)
_CHILDREN: list[subprocess.Popen] = []


def is_exec_name(name: str) -> bool:
    """File name ending in an executable/script extension (so also "hoa-don.pdf.exe")."""
    return Path(name.strip().rstrip(". ")).suffix.lower() in EXEC_EXTS


def is_exec_head(head: bytes) -> bool:
    """True when the first bytes of a file say it is an executable or script, whatever its name claims."""
    return head.startswith(EXEC_MAGICS)


class Abort(Exception):
    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def _kill(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
    except Exception:
        pass


def _reap_all() -> None:
    for p in _CHILDREN:
        if p.poll() is None:
            _kill(p)
            try:
                p.wait(timeout=5)
            except Exception:
                pass


atexit.register(_reap_all)


def _env() -> dict:
    e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}
    if os.environ.get("LD_LIBRARY_PATH"):
        e["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
    return e


class _Proc:
    """One bsdtar child: stderr drained by a thread (a passphrase prompt loops forever and would fill the pipe; the
    thread kills the child at the first 'passphrase'), and a timer kills it at the deadline, so no read can block past it."""

    def __init__(self, argv: list, deadline: float):
        self.deadline = deadline
        self.proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_env(),
                                     stdin=subprocess.DEVNULL)
        _CHILDREN.append(self.proc)
        self.buf = ""
        self.crypt = False
        self.timer = threading.Timer(max(0.0, deadline - time.monotonic()), _kill, (self.proc,))
        self.timer.daemon = True
        self.timer.start()
        self.t = threading.Thread(target=self._drain, daemon=True)
        self.t.start()

    def _drain(self) -> None:
        f = self.proc.stderr
        try:
            while True:
                chunk = f.read1(4096)
                if not chunk:
                    return
                if len(self.buf) < 20000:
                    self.buf += chunk.decode("utf-8", "replace")
                if not self.crypt and _CRYPT.search(self.buf):
                    self.crypt = True
                    _kill(self.proc)
        except Exception:
            return

    def check(self) -> None:
        """Raise the right Abort when the child was killed by the passphrase detector or the deadline."""
        if self.crypt:
            raise Abort(MSG_ENCRYPTED)
        if time.monotonic() >= self.deadline:
            raise Abort(MSG_TIMEOUT)

    def close(self) -> None:
        self.timer.cancel()
        if self.proc.poll() is None:
            _kill(self.proc)
        try:
            self.proc.wait(timeout=10)
        except Exception:
            pass
        self.t.join(2)
        for f in (self.proc.stdout, self.proc.stderr):
            try:
                f.close()
            except Exception:
                pass


def _escape(name: bytes) -> bytes:
    """bsdtar treats member patterns as globs: neutralise the metacharacters."""
    return re.sub(rb"([\\*?\[])", rb"\\\1", name)


def _norm_key(name: bytes) -> bytes:
    """Member name as bsdtar may rewrite it in the tar stream: no leading '/' or '../' segments, no trailing '/'."""
    n = name
    while True:
        m = re.match(rb"^(?:/+|(?:\.\./)+|(?:\./)+)", n)
        if not m:
            break
        n = n[m.end():]
    return n.rstrip(b"/")


def display_name(raw: bytes) -> str:
    """Basename only (either separator), NFC, control characters dropped; '' when nothing usable is left."""
    s = unicodedata.normalize("NFC", raw.decode("utf-8", "replace")).replace("\\", "/")
    s = s.rsplit("/", 1)[-1]
    s = "".join(c for c in s if c.isprintable()).strip(" .")
    return "" if s in ("", ".", "..") else s


def _parent_name(raw: bytes) -> str:
    parts = unicodedata.normalize("NFC", raw.decode("utf-8", "replace")).replace("\\", "/").split("/")
    for p in reversed(parts[:-1]):
        p = "".join(c for c in p if c.isprintable()).strip(" .")
        if p and p != "..":
            return p
    return ""


def is_junk(raw: bytes) -> bool:
    parts = [p.lower() for p in unicodedata.normalize("NFC", raw.decode("utf-8", "replace")).replace("\\", "/").split("/")]
    base = parts[-1]
    return any(p in JUNK_DIRS for p in parts[:-1]) or base in JUNK_NAMES or base.startswith(("._", "~$"))


def natural_key(raw: bytes) -> list:
    """Natural order of the member path ("2." < "2.1." < "10."), case-insensitive, NFC."""
    s = unicodedata.normalize("NFC", raw.decode("utf-8", "replace")).lower()
    return [(1, int(t), "") if t.isdigit() else (0 if t.isspace() else 2, 0, t) for t in re.findall(r"\d+|\D", s)]  # " " < digits < letters


def _tar_checksum_ok(block: bytes) -> bool:
    if len(block) < 512:
        return False
    field = block[148:156].split(b"\0")[0].strip()
    if not field or any(c not in b"01234567" for c in field):
        return False
    chk = int(field, 8)
    unsigned = sum(block[:148]) + 8 * 32 + sum(block[156:512])
    signed = sum((c if c < 128 else c - 256) for c in block[:148]) + 8 * 32 + sum((c if c < 128 else c - 256) for c in block[156:512])
    return chk in (unsigned, signed)


def archive_problem(path: str) -> str | None:
    """Vietnamese reason when `path` is not a plain ZIP/RAR/7z, else None."""
    try:
        with open(path, "rb") as f:
            if f.read(2) == b"MZ":
                return MSG_SFX
    except OSError:
        pass
    return None if has_archive_magic(path) else MSG_FORMAT


def has_archive_magic(path: str) -> bool:
    """True only for real ZIP / RAR / 7z: the magic bytes, plus (ZIP) an end-of-central-directory record, and no sign of
    a tar header or an ISO 9660 volume descriptor (polyglots that would make bsdtar read another format)."""
    try:
        with open(path, "rb") as f:
            buf = f.read(0x9006)
    except OSError:
        return False
    if not buf.startswith(MAGIC):
        return False
    if buf[257:262] == b"ustar" or _tar_checksum_ok(buf[:512]):
        return False
    if any(buf[o:o + 5] == b"CD001" for o in (0x8001, 0x8801, 0x9001)):
        return False
    if buf.startswith(b"PK"):
        import zipfile
        try:
            return zipfile.is_zipfile(path)
        except OSError:
            return False
    return True


def list_members(bsdtar: str, src: str, max_entries: int, deadline: float) -> tuple[list[tuple[bytes, int, bool]], int]:
    """([(raw_name, size, is_hardlink)] of regular files and hardlinks among the first `max_entries` entries, entries seen)."""
    p = _Proc([bsdtar, "--passphrase", "x", "-tvf", src, "--numeric-owner"], deadline)
    out: list[tuple[bytes, int, bool]] = []
    seen = 0
    truncated = False
    try:
        while True:
            line = p.proc.stdout.readline(MAX_LINE)
            if not line:
                break
            if seen >= max_entries:
                truncated = True
                break  # never read an unbounded listing
            seen += 1
            m = _LINE.match(line.rstrip(b"\r\n"))
            if m and m["name"]:
                kind = m["mode"][:1]
                if kind in (b"-", b"h"):
                    nm = m["name"].rsplit(b" link to ", 1)[0] if kind == b"h" else m["name"]
                    out.append((nm, int(m["size"]), kind == b"h"))
        if truncated:
            _kill(p.proc)
        p.proc.wait(timeout=max(1.0, deadline - time.monotonic() + 1))
        p.t.join(2)
        p.check()
    except subprocess.TimeoutExpired:
        raise Abort(MSG_TIMEOUT)
    finally:
        p.close()
    if not truncated and p.proc.returncode != 0:
        if _CRYPT.search(p.buf):
            raise Abort(MSG_ENCRYPTED)
        if not out:
            raise Abort(MSG_BAD)
    return out, seen + (1 if truncated else 0)


class Budget(Exception):
    """The stream budget (every byte read from the tar stream) is used up."""


class _CappedReader:
    """File-like over the child's stdout: counts bytes and refuses to read past `cap` (a bomb hidden in members we did
    not ask for cannot be skipped for free)."""

    def __init__(self, f, cap: int):
        self.f, self.cap, self.n = f, cap, 0

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = 1 << 20
        chunk = self.f.read(min(size, 1 << 20))
        self.n += len(chunk)
        if self.n > self.cap:
            raise Budget()
        return chunk


def _copy_member(tf: tarfile.TarFile, ti: tarfile.TarInfo, dest: Path) -> bool:
    src = tf.extractfile(ti)
    if src is None:
        return False
    n = 0
    with dest.open("wb") as f:
        while True:
            chunk = src.read(1 << 20)
            if not chunk:
                break
            n += len(chunk)
            if n > ti.size:
                break
            f.write(chunk)
    if n != ti.size:
        dest.unlink(missing_ok=True)
        return False
    return True


def _extract_many(bsdtar: str, src: str, missing: list[dict], outdir: Path, per_file: int, deadline: float,
                  budget: int, listed: list[bytes] | None = None) -> dict[int, dict]:
    """Fallback, at most ONE run: `bsdtar -xOf src -- p1 p2 ...`; stdout is split by the listed sizes in archive order.
    Counts every byte against the remaining stream `budget`; stops at the first mismatch or failure."""
    got: dict[int, dict] = {}
    # `-x a.pdf` also emits children like `a.pdf/x.bin`, whose bytes would shift into the next member: leave those out
    listed = listed or []
    missing = sorted((w for w in missing if not any(r.startswith(w["raw"] + b"/") for r in listed)), key=lambda w: w["i"])
    if not missing:
        return got
    p = _Proc([bsdtar, "--passphrase", "x", "-xOf", src, "--"] + [_escape(w["raw"]) for w in missing], deadline)
    used = 0
    try:
        for w in missing:
            if w["size"] > per_file or used + w["size"] > budget:
                break
            dest = outdir / f"f{w['i']:04d}{w['ext']}"
            n = 0
            with dest.open("wb") as f:
                while n < w["size"]:
                    chunk = p.proc.stdout.read(min(1 << 20, w["size"] - n))
                    if not chunk:
                        break
                    n += len(chunk)
                    f.write(chunk)
            used += n
            if n != w["size"]:
                dest.unlink(missing_ok=True)
                break
            got[w["i"]] = {"path": str(dest), "name": w["name"], "size": n}
        else:
            if p.proc.stdout.read(1):  # more bytes than listed: the split cannot be trusted
                raise Abort(MSG_BAD)
        p.check()
    except Abort as e:
        if e.detail == MSG_ENCRYPTED:
            raise
        if e.detail == MSG_BAD:
            for g in got.values():
                Path(g["path"]).unlink(missing_ok=True)
            got.clear()
        # sub-deadline hit: keep what was read
    finally:
        p.close()
    if p.crypt:
        raise Abort(MSG_ENCRYPTED)
    return got


def run(src: str, outdir: Path, allowed: set[str], max_entries: int, max_files: int, per_file: int, total_cap: int,
        timeout: float, office_ext: set[str] | None = None, max_office: int = 20, check_magic: bool = True,
        stream_cap: int | None = None) -> dict:
    bsdtar = shutil.which("bsdtar")
    if not bsdtar:
        raise Abort(MSG_NO_TOOL)
    if check_magic:
        bad = archive_problem(src)
        if bad:
            raise Abort(bad)
    office_ext = office_ext or set()
    deadline = time.monotonic() + timeout
    members, seen = list_members(bsdtar, src, max_entries, deadline)
    keys = [_norm_key(m[0]) for m in members]
    counts: dict[bytes, int] = {}
    for k in keys:
        counts[k] = counts.get(k, 0) + 1
    order = sorted(range(len(members)), key=lambda i: natural_key(members[i][0]))
    wanted: list[dict] = []  # in natural order
    skipped = []
    total = n_office = 0
    for i in order:
        raw, size, hard = members[i]
        if is_junk(raw):
            continue
        name = display_name(raw)
        if not name:
            continue
        if is_exec_name(name):
            raise Abort(MSG_EXEC, 422)  # one runnable member blocks the whole archive
        ext = Path(name).suffix.lower()
        if hard:
            skipped.append({"name": name, "reason": "liên kết (không phải file thật)"})
        elif ext in ARCHIVE_EXT:
            skipped.append({"name": name, "reason": "file nén lồng nhau"})
        elif ext not in allowed:
            skipped.append({"name": name, "reason": "không in được"})
        elif counts[keys[i]] > 1:
            skipped.append({"name": name, "reason": "trùng tên trong file nén"})
        elif size == 0:
            skipped.append({"name": name, "reason": "file rỗng"})
        elif size > per_file:
            skipped.append({"name": name, "reason": "file quá lớn"})
        elif len(wanted) >= max_files:
            skipped.append({"name": name, "reason": f"vượt quá {max_files} file"})
        elif total + size > total_cap:
            skipped.append({"name": name, "reason": "vượt giới hạn dung lượng giải nén"})
        elif ext in office_ext and n_office >= max_office:
            skipped.append({"name": name, "reason": MSG_TOO_MANY_OFFICE})
        else:
            total += size
            n_office += ext in office_ext
            wanted.append({"i": i, "raw": raw, "key": keys[i], "name": name, "size": size, "ext": ext})
    # Two members with the same displayed name (different folders, or NFC/NFD twins): prefix the parent folder.
    seen_names: dict[str, int] = {}
    for w in wanted:
        seen_names[w["name"].casefold()] = seen_names.get(w["name"].casefold(), 0) + 1
    used: set[str] = set()
    for k, w in enumerate(wanted):
        if seen_names[w["name"].casefold()] > 1:
            par = _parent_name(w["raw"]) or str(k + 1)
            w["name"] = f"{par} - {w['name']}"
        base, n = w["name"], 2
        while w["name"].casefold() in used:
            w["name"] = f"{Path(base).stem} ({n}){Path(base).suffix}"
            n += 1
        used.add(w["name"].casefold())
    files = []
    if wanted:
        by_key = {w["key"]: w for w in wanted}
        argv = [bsdtar, "-cf", "-", "--format", "pax", "@" + src]  # every entry: --include breaks solid 7z in libarchive
        p = _Proc(argv, deadline)
        got: dict[int, dict] = {}
        over = False
        try:
            reader = _CappedReader(p.proc.stdout, stream_cap or total_cap * 4)  # budget for EVERY streamed byte, skipped members too
            try:
                with tarfile.open(fileobj=reader, mode="r|", errors="surrogateescape") as tf:
                    for ti in tf:
                        if time.monotonic() >= deadline:
                            raise Abort(MSG_TIMEOUT)
                        w = by_key.get(_norm_key(ti.name.encode("utf-8", "surrogateescape")))
                        if not ti.isreg() or w is None or w["i"] in got or ti.size != w["size"] or ti.size > per_file:
                            continue  # only wanted bytes are ever copied; the rest is skipped by the tar reader
                        dest = outdir / f"f{w['i']:04d}{w['ext']}"
                        if _copy_member(tf, ti, dest):
                            got[w["i"]] = {"path": str(dest), "name": w["name"], "size": ti.size}
                            if len(got) == len(wanted):
                                break
            except Budget:
                over = True  # keep the files already copied, stop the stream
            except (tarfile.TarError, OSError, EOFError):
                pass  # a truncated stream (bsdtar died): keep what was read
            if not p.crypt and not over and len(got) < len(wanted):
                time.sleep(0.05)  # let the stderr thread catch up before judging
            if not over:
                p.check()
            stderr_seen = bool(p.buf.strip())
            name_bad = "cannot be converted" in p.buf
            streamed = reader.n
        finally:
            p.close()
        if p.crypt or (not got and _CRYPT.search(p.buf)):
            raise Abort(MSG_ENCRYPTED)
        if over and not got:
            raise Abort(MSG_TOO_BIG)
        if not over and not name_bad and len(got) < len(wanted) and stderr_seen:
            # the whole-archive pass failed: ONE per-member run under the remaining budget and a 5 s sub-deadline
            missing = [w for w in wanted if w["i"] not in got]
            got.update(_extract_many(bsdtar, src, missing, outdir, per_file, min(deadline, time.monotonic() + 5),
                                     max(0, (stream_cap or total_cap * 4) - streamed), [m[0] for m in members]))
        for w in wanted:  # natural order
            if w["i"] in got:
                files.append(got[w["i"]])
            elif over:
                skipped.append({"name": w["name"], "reason": MSG_REST_SKIPPED})
            elif name_bad:
                skipped.append({"name": w["name"], "reason": MSG_NAME_BAD})
            else:
                skipped.append({"name": w["name"], "reason": "không đọc được"})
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


def _parent_gone(parent: int) -> bool:
    """The hub process that started us is gone. A wrapper (bwrap, prlimit's python fallback) may sit between us, so check
    the hub pid itself rather than comparing getppid()."""
    if os.getppid() == 1:
        return True
    try:
        os.kill(parent, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass  # EPERM: it exists
    return False


def _die_with_parent(orig_ppid: int) -> None:
    """Linux: SIGTERM when the parent goes away (the handler below lets `finally` kill bsdtar); then SystemExit."""
    def term(signum, frame):
        raise SystemExit(1)
    signal.signal(signal.SIGTERM, term)
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ctypes.CDLL(None, use_errno=True).prctl(1, int(signal.SIGTERM), 0, 0, 0)  # PR_SET_PDEATHSIG
            if _parent_gone(orig_ppid):  # parent died before prctl took effect
                raise SystemExit(1)
        except OSError:
            pass


def main(argv: list[str]) -> int:
    try:
        orig_ppid = int(json.loads(argv[1])[11])  # the parent's pid, as the parent saw it
    except Exception:
        orig_ppid = os.getppid()
    _limit_resources()
    _die_with_parent(orig_ppid)
    try:
        src, outdir, allowed, max_entries, max_files, per_file, total_cap, timeout, office_ext, max_office, stream_cap, _parent = json.loads(argv[1])
        res = run(src, Path(outdir), set(allowed), int(max_entries), int(max_files), int(per_file), int(total_cap),
                  float(timeout), set(office_ext), int(max_office), stream_cap=int(stream_cap))
    except Abort as e:
        res = {"err": [e.status, e.detail]}
    except MemoryError:
        res = {"err": [400, MSG_BAD]}
    except Exception as e:
        sys.stderr.write(f"archivework failed: {type(e).__name__}: {e}\n")
        res = {"err": [400, MSG_BAD]}
    finally:
        _reap_all()
    sys.stdout.write("\n" + json.dumps(res))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
