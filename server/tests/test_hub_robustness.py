"""Alert dedupe survives a restart (SQLite); image->PDF runs in a killable worker process."""
import io
import os
import subprocess
import sys
import time

import pytest
from PIL import Image

from .test_flow import make_pdf  # noqa: F401  (sets env first)


@pytest.fixture
def notif(monkeypatch):
    from app import config, db, notify
    if db._conn is None:
        db.init()
    notify.reset()
    sent = []
    monkeypatch.setattr(notify, "config", lambda: ("tok", "1"))
    monkeypatch.setattr(notify, "_submit", lambda fn, *a: sent.append(a))
    monkeypatch.setattr(notify.webpush, "admin_alert", lambda *a, **k: 0)
    yield notify, sent
    notify.reset()


def test_dedupe_survives_restart(notif):
    from app import db
    notify, sent = notif
    assert notify.emit("toner-low", "printer1", "low", dedupe=notify.LONG_DEDUPE) is True
    assert notify.emit("job_failed", "j1", "x") is True
    assert len(sent) == 2
    notify._reset_memory()  # simulated redeploy: memory gone, DB kept
    assert not notify._seen
    assert notify.emit("toner-low", "printer1", "low", dedupe=notify.LONG_DEDUPE) is False
    assert notify.emit("job_failed", "j1", "x") is False
    assert len(sent) == 2
    assert ("toner-low", "printer1") in notify._seen and notify._window[("toner-low", "printer1")] == notify.LONG_DEDUPE
    assert notify.emit("toner-low", "other", "low", dedupe=notify.LONG_DEDUPE) is True  # different subject still sent


def test_persisted_dedupe_expires_and_is_pruned(notif):
    from app import db
    notify, sent = notif
    notify.emit("job_failed", "old", "x")
    notify.emit("toner-low", "p", "x", dedupe=notify.LONG_DEDUPE)
    # age both rows: the 15 min one past its window, the 12 h one still inside
    db.x("UPDATE alert_dedupe SET sent_at = sent_at - 16*60 WHERE kind='job_failed'")
    db.x("UPDATE alert_dedupe SET sent_at = sent_at - 11*3600 WHERE kind='toner-low'")
    notify._reset_memory()
    assert notify.emit("job_failed", "old", "x") is True            # expired -> sent again
    assert notify.emit("toner-low", "p", "x", dedupe=notify.LONG_DEDUPE) is False  # still deduped
    db.x("UPDATE alert_dedupe SET sent_at = sent_at - 2*3600 WHERE kind='toner-low'")  # now 13 h old
    notify._reset_memory()
    notify.emit("other", "k", "x")  # a send prunes expired rows
    assert db.q1("SELECT 1 FROM alert_dedupe WHERE kind='toner-low'") is None
    assert notify.emit("toner-low", "p", "x", dedupe=notify.LONG_DEDUPE) is True


# ---------------------------------------------------------------- image worker

def _img(fmt, size=(120, 80)):
    b = io.BytesIO()
    Image.new("RGB", size, (10, 120, 200)).save(b, fmt)
    return b.getvalue()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_image_worker_converts(tmp_path, fmt):
    from app import convert
    src, out = tmp_path / "a.img", tmp_path / "a.pdf"
    src.write_bytes(_img(fmt))
    convert._image_to_pdf(src, out)
    assert out.read_bytes()[:5] == b"%PDF-"


def test_image_worker_heic(tmp_path):
    from app import convert
    from .test_heic import heic_bytes
    src, out = tmp_path / "a.heic", tmp_path / "a.pdf"
    src.write_bytes(heic_bytes())
    convert._image_to_pdf(src, out)
    assert out.read_bytes()[:5] == b"%PDF-"


def test_image_worker_bad_file_is_vietnamese_400(tmp_path):
    from fastapi import HTTPException
    from app import convert
    src = tmp_path / "bad.png"
    src.write_bytes(b"not an image")
    with pytest.raises(HTTPException) as e:
        convert._image_to_pdf(src, tmp_path / "o.pdf")
    assert e.value.status_code == 400 and "Không đọc được" in e.value.detail


def _pgrep(marker):
    r = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True)
    return [p for p in r.stdout.split() if int(p) != os.getpid()]


def test_image_worker_timeout_kills_child(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from app import convert
    marker = "pfh_slow_marker_%d" % time.time_ns()
    monkeypatch.setattr(convert, "IMAGE_TIMEOUT", 1.0)
    monkeypatch.setattr(convert, "_image_worker_cmd",
                        lambda s, o: [sys.executable, "-c", f"import time; x='{marker}'; time.sleep(60)"])
    src, out = tmp_path / "a.png", tmp_path / "a.pdf"
    src.write_bytes(_img("PNG"))
    out.write_bytes(b"partial")
    t = time.time()
    with pytest.raises(HTTPException) as e:
        convert._image_to_pdf(src, out)
    assert time.time() - t < 15
    assert e.value.status_code == 400 and "quá lâu" in e.value.detail
    assert not out.exists()
    time.sleep(0.2)
    assert _pgrep(marker) == []  # no orphan left behind


def test_image_worker_oom_message(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from app import convert
    monkeypatch.setattr(convert, "_image_worker_cmd",
                        lambda s, o: [sys.executable, "-c", "import os,signal; os.kill(os.getpid(), signal.SIGKILL)"])
    src = tmp_path / "a.png"
    src.write_bytes(_img("PNG"))
    with pytest.raises(HTTPException) as e:
        convert._image_to_pdf(src, tmp_path / "o.pdf")
    assert e.value.status_code == 400 and e.value.detail == convert.TOO_BIG


@pytest.mark.skipif(os.name != "posix", reason="RLIMIT_AS is POSIX only")
def test_image_worker_memory_cap_reaches_memory_path(tmp_path, monkeypatch):
    """A ~49 MP flat PNG (tiny file, ~150 MB decoded) under a 300 MB address-space cap -> the 'too big' message."""
    from fastapi import HTTPException
    from app import convert
    monkeypatch.setattr(convert, "IMAGE_MAX_MEM_MB", 300)
    src = tmp_path / "big.png"
    Image.new("RGB", (7000, 7000), "white").save(src, "PNG")
    assert src.stat().st_size < 5_000_000
    with pytest.raises(HTTPException) as e:
        convert._image_to_pdf(src, tmp_path / "o.pdf")
    assert e.value.status_code == 400 and e.value.detail == convert.TOO_BIG
    assert not (tmp_path / "o.pdf").exists()


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX only")
def test_timeout_kills_grandchildren_too(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from app import convert
    marker = "pfh_grand_marker_%d" % time.time_ns()
    code = (f"import subprocess, sys, time; x = '{marker}'; "
            f"subprocess.Popen([sys.executable, '-c', \"import time; y = '{marker}_child'; time.sleep(60)\"]); time.sleep(60)")
    monkeypatch.setattr(convert, "IMAGE_TIMEOUT", 1.5)
    monkeypatch.setattr(convert, "_image_worker_cmd", lambda s, o: [sys.executable, "-c", code])
    with pytest.raises(HTTPException):
        convert._image_to_pdf(tmp_path / "a.png", tmp_path / "o.pdf")
    time.sleep(0.3)
    assert _pgrep(marker) == []  # matches both the worker and its grandchild: killpg took the whole group


def test_output_removed_when_interrupted(tmp_path, monkeypatch):
    from app import convert
    out = tmp_path / "o.pdf"
    out.write_bytes(b"partial")
    monkeypatch.setattr(convert, "_image_worker_cmd", lambda s, o: [sys.executable, "-c", "import time; time.sleep(30)"])
    real = subprocess.Popen.communicate
    calls = []

    def boom(self, *a, **k):
        if not calls:
            calls.append(1)
            raise KeyboardInterrupt
        return real(self, *a, **k)
    monkeypatch.setattr(subprocess.Popen, "communicate", boom)
    with pytest.raises(KeyboardInterrupt):
        convert._image_to_pdf(tmp_path / "a.png", out)
    assert not out.exists()


def _fake_worker(monkeypatch, convert, code):
    monkeypatch.setattr(convert, "_image_worker_cmd", lambda s, o: [sys.executable, "-c", code])


def test_worker_noise_before_json_is_accepted(tmp_path, monkeypatch):
    from app import convert
    out = tmp_path / "o.pdf"
    _fake_worker(monkeypatch, convert,
                 f"print('libheif: warning noise'); open({str(out)!r},'wb').write(b'%PDF-x'); print('{{\"ok\": 1}}')")
    convert._image_to_pdf(tmp_path / "a.png", out)
    assert out.read_bytes() == b"%PDF-x"


@pytest.mark.parametrize("stdout", ["[1, 2]", "42", '"ok"', "null", "garbage", "", '{"ok": 0}', '{"err": "x"}', '{"err": [400, 5]}'])
def test_worker_odd_results_are_400_not_500(tmp_path, monkeypatch, stdout):
    from fastapi import HTTPException
    from app import convert
    _fake_worker(monkeypatch, convert, f"print({stdout!r})" if stdout else "pass")
    with pytest.raises(HTTPException) as e:
        convert._image_to_pdf(tmp_path / "a.png", tmp_path / "o.pdf")
    assert e.value.status_code == 400 and e.value.detail == "Không đọc được file ảnh"


def test_worker_ok_with_empty_or_missing_output(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from app import convert
    out = tmp_path / "o.pdf"
    for code in (f"open({str(out)!r},'wb'); print('{{\"ok\": 1}}')", "print('{\"ok\": 1}')"):
        _fake_worker(monkeypatch, convert, code)
        with pytest.raises(HTTPException) as e:
            convert._image_to_pdf(tmp_path / "a.png", out)
        assert e.value.status_code == 400 and e.value.detail == "Không đọc được file ảnh"
        assert not out.exists()


def test_forget_is_single_delete(notif, monkeypatch):
    from app import db
    notify, _ = notif
    for i in range(3):
        notify.emit("job_failed", f"s{i}", "x")
    db.x("UPDATE alert_dedupe SET sent_at = sent_at - 3600")
    calls = []
    real = db.x
    monkeypatch.setattr(db, "x", lambda sql, args=(): (calls.append(sql), real(sql, args))[1])
    for k in list(notify._seen):
        notify._seen[k] -= 3600
    notify.emit("job_failed", "new", "x")
    assert sum(1 for c in calls if c.startswith("DELETE")) <= 2  # one forget + one prune on send, never per key
    assert db.q1("SELECT 1 FROM alert_dedupe WHERE subject='s0'") is None
