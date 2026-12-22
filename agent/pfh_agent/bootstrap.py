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
    return stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and not (st.st_mode & 0o022)


def _read(path: str):
    if os.path.lexists(path) and not _trusted(path):
        sys.stderr.write("pfh-agent: ignoring untrusted state file %s\n" % path)
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def _write(path: str, obj: dict) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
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
    # only our own cache entry for exactly the previous version, with a recorded hash
    if prev and (os.path.realpath(prev) != os.path.realpath(wheel_path(from_v)) or not want
                 or (os.path.lexists(prev) and not _trusted(prev))):
        sys.stderr.write("pfh-agent: rollback wheel %s not accepted\n" % prev)
        prev = ""
    if prev and os.path.isfile(prev):
        try:
            if sha256_file(prev) != want:
                sys.stderr.write("pfh-agent: cached wheel %s is corrupt, no rollback\n" % prev)
            else:
                p = subprocess.run(pip_args(prev), capture_output=True, text=True, timeout=PIP_TIMEOUT)
                ok = p.returncode == 0
                if not ok:
                    sys.stderr.write("pfh-agent: rollback pip failed: %s\n" % (p.stderr or p.stdout)[-300:])
        except (OSError, subprocess.SubprocessError) as e:
            sys.stderr.write("pfh-agent: rollback failed: %s\n" % e)
    else:
        sys.stderr.write("pfh-agent: version %s fails to start and no previous wheel is cached\n" % current)
    msg = rollback_message(current, from_v) if ok else \
        "Bản %s lỗi khi khởi động, không quay về được %s (không có bản cũ)" % (current, from_v)
    _write(block_path(), {"version": current, "at": time.time(), "message": msg, "reported": False,
                          "rolled_back": ok})
    return ok


def _supervise(argv: list) -> int:
    """Windows: Task Scheduler is not a reliable restarter, so relaunch the real process ourselves. Relaunches on 75
    quickly and on any other failure after a delay (so a crash loop reaches startup_check's rollback); a child that
    keeps dying within 30 s gives up after 12 tries (the scheduled task's restart-on-failure takes over)."""
    env = dict(os.environ, PFH_SUPERVISED="1")
    args = [sys.executable, "-m", "pfh_agent"] + list(argv)
    log_path = os.path.join(state_dir(), "agent.log")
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
        if rc == RESTART_EXIT_CODE:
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
