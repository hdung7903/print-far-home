"""Crash-safe entry point + automatic rollback of a self-update whose new version fails to start.

KEEP THIS MODULE TINY AND STABLE: standard library only, no imports from the rest of the package at import time
(the real program is imported inside main() under try/except). It is the one file that must still work when a freshly
installed version is broken. Known limitation: if bootstrap.py itself (or `pfh_agent/__init__.py`) is what is broken
in the new version, nothing can run the rollback; the service manager just keeps restarting a crashing process.

Flow (docs/CONTRACT-v6.md part C):
  selfupdate.apply  -> install new wheel, cache it in <state>/wheels, write <state>/pending.json
                       {from_version, to_version, prev_wheel, prev_sha256, attempts: 0}, exit 75
  every start       -> if the marker exists and we are to_version: attempts += 1; more than MAX_ATTEMPTS starts without
                       reaching "healthy" -> pip-reinstall prev_wheel (same --no-deps --no-index flags), write a
                       24h block for to_version (rollback.json), drop the marker, exit 75 into the old version
  healthy           -> hello sent to the hub, or 60 s alive: confirm_healthy() deletes the marker
Rollback is only possible when the previous version's wheel is in the cache (we cache the wheel of every version we
install by self-update, so the first update after a fresh install has no previous wheel: the marker records that
and a crash loop is then only logged and blocked, not reverted)."""
import hashlib
import json
import os
import subprocess
import sys
import time

try:
    from .state import default_state_path
except Exception:  # broken/old state module: fall back, do not die before the rollback check
    default_state_path = None

RESTART_EXIT_CODE = 75
MAX_ATTEMPTS = 3
HEALTHY_AFTER = 60.0
BLOCK_SECONDS = 24 * 3600
KEEP_WHEELS = 2
PIP_TIMEOUT = 900


def state_dir() -> str:
    try:
        if default_state_path is not None:
            return os.path.dirname(default_state_path())
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), ".pfh-agent")


def marker_path() -> str:
    return os.path.join(state_dir(), "pending.json")


def block_path() -> str:
    return os.path.join(state_dir(), "rollback.json")


def wheels_dir() -> str:
    return os.path.join(state_dir(), "wheels")


def _mine_private(st) -> bool:
    """Owned by the effective user and not group/other-writable (always true on Windows: per-user directory)."""
    if not hasattr(os, "geteuid"):
        return True
    return st.st_uid == os.geteuid() and not (st.st_mode & 0o022)


def _trusted(path: str) -> bool:
    """POSIX: state files steering a pip install must be owned by us and not group/world-writable, so a less
    privileged writer (e.g. the pfh-agent user's StateDirectory read by a root invocation) cannot plant them."""
    if not hasattr(os, "geteuid"):
        return True  # Windows: per-user LOCALAPPDATA, no lower-privileged writer
    try:
        st = os.lstat(path)
    except OSError:
        return False
    import stat
    return stat.S_ISREG(st.st_mode) and _mine_private(st)


def trusted_dir(path: str) -> bool:
    """A real directory (not a symlink) that only we can write to."""
    if not hasattr(os, "geteuid"):
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    import stat
    return stat.S_ISDIR(st.st_mode) and _mine_private(st)


def state_trusted() -> bool:
    """The state dir and, when it exists, wheels/ are ours and closed to others. Checked before trusting any file in them."""
    if not trusted_dir(state_dir()):
        return False
    w = wheels_dir()
    return not os.path.lexists(w) or trusted_dir(w)


def ensure_private_dir(path: str) -> None:
    """mkdir -p with mode 0700 for what we create (umask-independent); an existing directory of ours that is
    group/other-writable (e.g. created under umask 002) is tightened. Never follows or changes a foreign directory."""
    parent = os.path.dirname(path)
    if parent and parent != path and not os.path.isdir(parent):
        ensure_private_dir(parent)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    if hasattr(os, "geteuid"):
        try:
            st = os.lstat(path)
            import stat
            if stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and st.st_mode & 0o022:
                os.chmod(path, st.st_mode & ~0o022)
        except OSError:
            pass


def open_trusted(path: str):
    """Open a state file with O_NOFOLLOW and vet the *descriptor* (regular file, ours, not g/o-writable). Returns the
    fd or None. Everything is then read from that fd, so the path cannot be swapped between check and use."""
    if not state_trusted():
        return None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        import stat
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _mine_private(st):
            os.close(fd)
            return None
    except OSError:
        os.close(fd)
        return None
    return fd


def _read(path: str):
    if not os.path.lexists(path):
        return None
    fd = open_trusted(path)
    if fd is None:
        sys.stderr.write("pfh-agent: ignoring untrusted state file %s\n" % path)
        return None
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def _write(path: str, obj: dict) -> None:
    try:
        ensure_private_dir(os.path.dirname(path))
        tmp = path + ".tmp"
        if os.path.lexists(tmp):
            os.unlink(tmp)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        pass


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def pip_args(path: str) -> list:
    # --no-deps/--no-index: never fetch anything from PyPI; a wheel needs no build step
    return [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", "--upgrade",
            "--no-deps", "--no-index", path]


def wheel_path(version: str) -> str:
    return os.path.join(wheels_dir(), "pfh_agent-%s-py3-none-any.whl" % version)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def prune_wheels(keep: tuple = ()) -> None:
    """Keep at most KEEP_WHEELS wheels: the named ones first, then the most recently written."""
    d = wheels_dir()
    try:
        files = [os.path.join(d, n) for n in os.listdir(d) if n.endswith(".whl")]
    except OSError:
        return
    files.sort(key=lambda p: (os.path.basename(p) in keep, os.path.getmtime(p)), reverse=True)
    for p in files[KEEP_WHEELS:]:
        _unlink(p)
        _unlink(p + ".sha256")


def write_marker(from_version: str, to_version: str, prev_wheel: str = "", prev_sha256: str = "") -> None:
    _write(marker_path(), {"from_version": from_version, "to_version": to_version,
                           "prev_wheel": prev_wheel, "prev_sha256": prev_sha256, "attempts": 0})


def confirm_healthy() -> None:
    """The new version reached the hub (or ran long enough): the update is accepted."""
    _unlink(marker_path())
    try:
        from . import selfupdate
        selfupdate.write_latch()  # record "signing required" + trusted keys now that this version proved healthy
    except Exception:
        pass


def rollback_message(bad: str, good: str) -> str:
    return "Bản %s lỗi khi khởi động, đã quay về %s" % (bad, good)


def blocked(version: str, now=None) -> str:
    """Message if `version` was rolled back less than 24h ago (agent refuses it again), else ''."""
    b = _read(block_path())
    if b and b.get("version") == version and ((now or time.time()) - float(b.get("at", 0) or 0)) < BLOCK_SECONDS:
        return str(b.get("message", "")) or rollback_message(version, "?")
    return ""


def take_report():
    """Rollback not yet reported to the hub -> its message (and mark it reported), else None."""
    b = _read(block_path())
    if not b or b.get("reported") or not b.get("message"):
        return None
    b["reported"] = True
    _write(block_path(), b)
    return str(b["message"])


def startup_check(current: str) -> bool:
    """Count this start; roll back when the pending update keeps failing. True = rolled back, caller exits 75."""
    m = _read(marker_path())
    if not m:
        return False
    to_v = str(m.get("to_version", ""))
    if to_v != current:  # stale marker (manual downgrade/upgrade, or already rolled back)
        _unlink(marker_path())
        return False
    try:
        attempts = int(m.get("attempts", 0)) + 1
    except (TypeError, ValueError):
        attempts = 1
    m["attempts"] = attempts
    if attempts <= MAX_ATTEMPTS:
        _write(marker_path(), m)
        return False
    return _rollback(m, current)


def _rollback(m: dict, current: str) -> bool:
    from_v = str(m.get("from_version", "")) or "?"
    prev = str(m.get("prev_wheel", ""))
    _unlink(marker_path())  # whatever happens next, never loop on this marker
    ok = False
    want = str(m.get("prev_sha256", ""))
    # only our own cache entry for exactly the previous version, with a recorded hash, in a trusted state dir
    if prev and (os.path.realpath(prev) != os.path.realpath(wheel_path(from_v)) or not want or not state_trusted()):
        sys.stderr.write("pfh-agent: rollback wheel %s not accepted\n" % prev)
        prev = ""
    fd = open_trusted(prev) if prev else None
    if prev and fd is None:
        sys.stderr.write("pfh-agent: rollback wheel %s is not trusted\n" % prev)
    if fd is not None:
        import shutil
        import tempfile
        tmpd = tempfile.mkdtemp(prefix="pfh-rollback-")  # mode 0700
        try:
            copy = os.path.join(tmpd, os.path.basename(prev))
            with os.fdopen(fd, "rb") as src, open(copy, "wb") as dst:  # copy from the vetted descriptor
                shutil.copyfileobj(src, dst, 1 << 20)
            if sha256_file(copy) != want:  # hash and install the same bytes: the private copy
                sys.stderr.write("pfh-agent: cached wheel %s is corrupt, no rollback\n" % prev)
            else:
                p = subprocess.run(pip_args(copy), capture_output=True, text=True, timeout=PIP_TIMEOUT)
                ok = p.returncode == 0
                if not ok:
                    sys.stderr.write("pfh-agent: rollback pip failed: %s\n" % (p.stderr or p.stdout)[-300:])
        except (OSError, subprocess.SubprocessError) as e:
            sys.stderr.write("pfh-agent: rollback failed: %s\n" % e)
        finally:
            shutil.rmtree(tmpd, ignore_errors=True)
    elif not prev:
        sys.stderr.write("pfh-agent: version %s fails to start and no previous wheel is cached\n" % current)
    msg = rollback_message(current, from_v) if ok else \
        "Bản %s lỗi khi khởi động, không quay về được %s (không có bản cũ)" % (current, from_v)
    _write(block_path(), {"version": current, "at": time.time(), "message": msg, "reported": False,
                          "rolled_back": ok})
    return ok


LOCK_WAIT = 15.0
WORKER_LOCK_EXIT = 3  # worker.lock still held after LOCK_WAIT: the supervisor retries later (never a clean stop)
_worker_lock = None  # held for the life of the worker process
LOCK_RETRY = 0.5
LOCK_OFFSET = 1 << 20      # Windows: the locked byte lives far past the pid so other processes can still read it
_USE_MSVCRT = os.name == "nt"


def _try_lock(f) -> bool:
    """One non-blocking attempt. Raises ImportError when this platform has no usable lock primitive.
    msvcrt.locking is mandatory (a locked range cannot be read by others), hence the byte at LOCK_OFFSET
    (Windows allows locking past EOF) while the pid sits at offset 0."""
    if _USE_MSVCRT:
        import msvcrt
        try:
            f.seek(LOCK_OFFSET)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        finally:
            f.seek(0)
    else:
        import fcntl
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
    return True


def _lock_holder(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return f.read(32).decode("ascii", "replace").strip() or "?"
    except OSError:
        return "?"


def acquire_lock(name: str, wait: float = 0.0):
    """Take the OS lock on <state>/<name> (released automatically when the process dies, never inherited by a
    child; the holder writes its pid at offset 0). Retries every LOCK_RETRY up to `wait` seconds. Returns the open
    file, None when it stayed locked, or False when locking is impossible (the caller then runs unguarded)."""
    path = os.path.join(state_dir(), name)
    try:
        ensure_private_dir(state_dir())
        f = open(path, "a+b")
    except OSError:
        return False
    deadline = time.time() + wait
    try:
        while not _try_lock(f):
            if time.time() >= deadline:
                f.close()
                return None
            time.sleep(LOCK_RETRY)
    except ImportError:
        f.close()
        return False
    try:
        f.seek(0)
        f.truncate()
        f.write(str(os.getpid()).encode("ascii"))
        f.flush()
    except OSError:
        pass
    return f


def _lock_supervisor():
    """Single-supervisor lock; waits up to LOCK_WAIT for an old supervisor that is still exiting."""
    return acquire_lock("supervisor.lock", LOCK_WAIT)


def _supervise(argv: list) -> int:
    """Windows: Task Scheduler is not a reliable restarter, so relaunch the real process ourselves. Relaunches on 75
    quickly and on any other failure after a delay (so a crash loop reaches startup_check's rollback); a child that
    keeps dying within 30 s gives up after 12 tries (the scheduled task's restart-on-failure takes over)."""
    lock = _lock_supervisor()
    if lock is None:  # never stack supervisors; the holder did not exit within LOCK_WAIT
        msg = ("pfh-agent: WARNING another supervisor (pid %s) still holds supervisor.lock after %.0f s, "
               "exiting; stop the old agent processes or reboot" % (_lock_holder(os.path.join(state_dir(), "supervisor.lock")), LOCK_WAIT))
        sys.stderr.write(msg + "\n")
        try:
            with open(os.path.join(state_dir(), "agent-console.log"), "ab") as lf:
                lf.write((time.strftime("%Y-%m-%d %H:%M:%S ") + "WARNING " + msg + "\n").encode("utf-8", "replace"))
        except OSError:
            pass
        return 0
    env = dict(os.environ, PFH_SUPERVISED="1")
    args = [sys.executable, "-m", "pfh_agent"] + list(argv)
    # agent.log is the child's rotating log (app.setup_logging); this file only catches what bypasses
    # logging (tracebacks of a crash before logging is up, stray prints)
    log_path = os.path.join(state_dir(), "agent-console.log")
    try:  # keep the log bounded: start fresh when it grows past 5 MB
        if os.path.getsize(log_path) > 5 * 1024 * 1024:
            os.replace(log_path, log_path + ".1")
    except OSError:
        pass
    quick_fails = 0
    while True:
        try:
            out = open(log_path, "ab")
        except OSError:
            out = None
        t0 = time.time()
        try:
            rc = subprocess.call(args, env=env, stdin=subprocess.DEVNULL,
                                 stdout=out if out else subprocess.DEVNULL,
                                 stderr=subprocess.STDOUT if out else subprocess.DEVNULL)
        finally:
            if out:
                out.close()
        if rc == 0:
            return 0
        if rc == WORKER_LOCK_EXIT:
            # Another worker (an orphan, or a dead one whose lock Windows has not released yet) holds worker.lock:
            # retry later and take over once it is gone. Not a crash, so no quick_fails / rollback counting.
            quick_fails = 0
            time.sleep(30)
            continue
        if rc == RESTART_EXIT_CODE:
            # Self-update: this same supervisor starts the next worker (never a new supervisor under the old one),
            # so after any number of updates there is one supervisor and one worker.
            quick_fails = 0
            time.sleep(2)
            continue
        quick_fails = quick_fails + 1 if time.time() - t0 < 30 else 0
        if quick_fails >= 12:
            return rc
        time.sleep(5)


def _interactive_root() -> bool:
    """Root, but not the systemd service itself (root-fallback installs run as a unit and set INVOCATION_ID)."""
    return hasattr(os, "geteuid") and os.geteuid() == 0 and not os.environ.get("INVOCATION_ID")


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "pair":
        pass
    elif sys.platform == "win32" and not os.environ.get("PFH_SUPERVISED"):
        return _supervise(args)
    elif _interactive_root():
        pass  # e.g. "sudo pfh-agent diagnose" on a root-owned tree: never run the rollback machinery as root here
    else:
        if sys.platform == "win32":
            # Supervised worker: never two workers. Taken before startup_check so a lock wait is not counted as a
            # failed start of a new version (rollback).
            global _worker_lock
            _worker_lock = acquire_lock("worker.lock", LOCK_WAIT)
            if _worker_lock is None:
                sys.stderr.write("%s WARNING pfh-agent: worker.lock held by pid %s after %.0f s, retrying later\n"
                                 % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                    _lock_holder(os.path.join(state_dir(), "worker.lock")), LOCK_WAIT))
                return WORKER_LOCK_EXIT
        try:
            from . import __version__
            if startup_check(__version__):
                return RESTART_EXIT_CODE
        except Exception as e:  # never let the safety net itself stop the agent from starting
            sys.stderr.write("pfh-agent: rollback check failed: %r\n" % (e,))
    try:
        from .app import main as real_main
    except BaseException as e:  # ImportError / SyntaxError in the new version: exit non-zero so the service manager
        if isinstance(e, KeyboardInterrupt):  # restarts us and startup_check counts the attempt
            raise
        import traceback
        traceback.print_exc()
        return 1
    return real_main(argv)
