"""ZIP / RAR / 7z upload: members are listed and streamed out by bsdtar in a sandboxed worker (app.archivework)."""
import io
import os
import shutil
import struct
import subprocess
import tarfile
import time
import unicodedata
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from .test_flow import make_pdf  # noqa: E402  (sets the test env before app.config is imported)
from .test_v4 import admin, png_bytes  # noqa: E402,F401
from app import archives, config, convert, linkimport  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
# Needs libarchive's bsdtar (Debian: libarchive-tools); CI installs it.
needs_bsdtar = pytest.mark.skipif(shutil.which("bsdtar") is None, reason="bsdtar (libarchive-tools) is not installed")
ALLOWED = [".pdf", ".png", ".txt"]


def mkzip(path: Path, members: dict) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


def extract(src: Path, tmp_path: Path, allowed=ALLOWED) -> dict:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    return archives.extract(src, out, allowed)


def names(res) -> list[str]:
    return [f["name"] for f in res["files"]]


def reasons(res) -> dict:
    return {s["name"]: s["reason"] for s in res["skipped"]}


# ---------------------------------------------------------------- worker

@needs_bsdtar
def test_zip_basic_and_skips(tmp_path):
    z = mkzip(tmp_path / "a.zip", {"a.pdf": b"%PDF-1.4 a", "sub/b.png": b"png", "c.exe": b"MZ", "empty.pdf": b""})
    res = extract(z, tmp_path)
    assert names(res) == ["a.pdf", "b.png"]
    assert reasons(res) == {"c.exe": "không in được", "empty.pdf": "file rỗng"}
    assert Path(res["files"][0]["path"]).read_bytes() == b"%PDF-1.4 a"
    assert Path(res["files"][0]["path"]).parent == tmp_path / "out"  # generated names, flat directory


@needs_bsdtar
@pytest.mark.parametrize("fixture,member,content", [("rar5-helloworld.rar", "helloworld.txt", b"hello libarchive test suite!\n"),
                                                    ("rar4-test.rar", "test.txt", None)])
def test_rar_fixtures(tmp_path, fixture, member, content):
    # Fixtures come from libarchive's own test suite (libarchive/test/test_read_format_rar5_stored.rar.uu and
    # test_read_format_rar_noeof.rar.uu, BSD-licensed), uudecoded. RAR cannot be created with free tools.
    res = extract(FIX / fixture, tmp_path)
    assert names(res) == [member]
    data = Path(res["files"][0]["path"]).read_bytes()
    assert len(data) == res["files"][0]["size"] > 0 and (content is None or data == content)


@needs_bsdtar
def test_7z(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.pdf").write_bytes(b"%PDF-1.4 seven")
    (src / "d").mkdir()
    (src / "d" / "b.png").write_bytes(b"png7")
    out = tmp_path / "x.7z"
    r = subprocess.run(["bsdtar", "--format", "7zip", "-cf", str(out), "-C", str(src), "a.pdf", "d"], capture_output=True)
    if r.returncode != 0 or not out.exists():
        pytest.skip("this bsdtar cannot write 7z: " + r.stderr.decode()[:100])
    res = extract(out, tmp_path)
    assert sorted(names(res)) == ["a.pdf", "b.png"]


@needs_bsdtar
def test_path_traversal_and_absolute_names_never_escape(tmp_path):
    z = mkzip(tmp_path / "t.zip", {"../../x.pdf": b"%PDF-1.4 1", "/etc/y.pdf": b"%PDF-1.4 2", "..\\..\\z.pdf": b"%PDF-1.4 3"})
    res = extract(z, tmp_path)
    assert sorted(names(res)) == ["x.pdf", "y.pdf", "z.pdf"]
    for f in res["files"]:
        assert Path(f["path"]).parent == tmp_path / "out"
    assert not (tmp_path.parent / "x.pdf").exists() and not (tmp_path / "x.pdf").exists()
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["f000.pdf", "f001.pdf", "f002.pdf"]


@needs_bsdtar
def test_symlink_hardlink_and_dirs_ignored(tmp_path):
    t = tmp_path / "l.tar"
    with tarfile.open(t, "w") as tf:
        def add(name, typ, data=b"", link=""):
            ti = tarfile.TarInfo(name)
            ti.type, ti.linkname, ti.size = typ, link, len(data)
            tf.addfile(ti, io.BytesIO(data) if data else None)
        add("real.pdf", tarfile.REGTYPE, b"%PDF-1.4 real")
        add("sym.pdf", tarfile.SYMTYPE, link="/etc/passwd")
        add("hard.pdf", tarfile.LNKTYPE, link="real.pdf")
        add("dir.pdf", tarfile.DIRTYPE)
        add("dev.pdf", tarfile.CHRTYPE)
    res = extract(t, tmp_path)
    assert names(res) == ["real.pdf"] and res["skipped"] == []
    zl = tmp_path / "l.zip"
    with zipfile.ZipFile(zl, "w") as z:
        zi = zipfile.ZipInfo("sym.pdf")
        zi.external_attr = 0o120777 << 16
        z.writestr(zi, "/etc/passwd")
        z.writestr("ok.pdf", b"%PDF-1.4 ok")
    assert names(extract(zl, tmp_path)) == ["ok.pdf"]


@needs_bsdtar
def test_glob_characters_are_literal_and_duplicates_skipped(tmp_path):
    z = tmp_path / "g.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a*.pdf", b"%PDF-1.4 star")
        zf.writestr("ab.pdf", b"%PDF-1.4 ab")
        zf.writestr("[x].pdf", b"%PDF-1.4 br")
        zf.writestr("dup.pdf", b"%PDF-1.4 one")
        with pytest.warns(UserWarning):
            zf.writestr("dup.pdf", b"%PDF-1.4 two")
    res = extract(z, tmp_path)
    got = {f["name"]: Path(f["path"]).read_bytes() for f in res["files"]}
    assert got == {"a*.pdf": b"%PDF-1.4 star", "ab.pdf": b"%PDF-1.4 ab", "[x].pdf": b"%PDF-1.4 br"}
    assert reasons(res) == {"dup.pdf": "trùng tên trong file nén"}


@needs_bsdtar
def test_zip_bomb_per_file_and_total_caps(tmp_path, monkeypatch):
    bomb = tmp_path / "bomb.zip"
    mkzip(bomb, {"big.pdf": b"\0" * (3 << 20)})  # ~3 KB compressed, 3 MB declared
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 1)
    res = extract(bomb, tmp_path)
    assert res["files"] == [] and reasons(res) == {"big.pdf": "file quá lớn"}
    assert list((tmp_path / "out").iterdir()) == []  # never extracted
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 50)
    monkeypatch.setattr(archives, "MAX_TOTAL_MB", 1)
    z = mkzip(tmp_path / "many.zip", {f"{i}.pdf": os.urandom(400 * 1024) for i in range(5)})
    res = extract(z, tmp_path)
    assert len(res["files"]) == 2 and set(reasons(res).values()) == {"vượt giới hạn dung lượng giải nén"}


@needs_bsdtar
def test_lying_declared_size_is_dropped(tmp_path):
    z = mkzip(tmp_path / "lie.zip", {"a.pdf": b"%PDF-1.4 " + b"x" * 5000})
    raw = bytearray(z.read_bytes())
    i = raw.rindex(b"PK\x01\x02")  # central directory: shrink the claimed uncompressed size (offset 24)
    raw[i + 24:i + 28] = struct.pack("<I", 10)
    z.write_bytes(bytes(raw))
    res = extract(z, tmp_path)
    assert res["files"] == [] and list((tmp_path / "out").iterdir()) == []


@needs_bsdtar
def test_too_many_entries(tmp_path):
    z = mkzip(tmp_path / "n.zip", {f"f{i:04d}.pdf": b"%PDF-1.4" for i in range(1100)})
    res = extract(z, tmp_path)
    assert len(res["files"]) == archives.MAX_FILES == 30
    assert res["entries"] > archives.MAX_ENTRIES  # listing stopped at the entry cap
    assert sum(1 for s in res["skipped"] if "vượt quá 30" in s["reason"]) == archives.MAX_ENTRIES - 30


@needs_bsdtar
def test_encrypted_zip_and_corrupt(tmp_path):
    z = mkzip(tmp_path / "e.zip", {"a.pdf": b"%PDF-1.4 secret " * 20})
    raw = bytearray(z.read_bytes())
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):  # general-purpose bit 0 = encrypted
        raw[raw.index(sig) + off] |= 1
    z.write_bytes(bytes(raw))
    with pytest.raises(HTTPException) as e:
        extract(z, tmp_path)
    assert e.value.status_code == 400 and e.value.detail == "File nén có mật khẩu, hãy giải nén trên máy rồi gửi từng file"
    bad = tmp_path / "bad.rar"
    bad.write_bytes(b"Rar!\x1a\x07\x00" + os.urandom(300))
    with pytest.raises(HTTPException) as e:
        extract(bad, tmp_path)
    assert "Không đọc được file nén" in e.value.detail


@needs_bsdtar
def test_nested_junk_and_nfd_names(tmp_path):
    nfd = unicodedata.normalize("NFD", "2027. Hồ sơ thực tập cấp Tiểu.pdf")
    assert nfd != unicodedata.normalize("NFC", nfd)
    z = mkzip(tmp_path / "j.zip", {nfd: b"%PDF-1.4 viet", "inner.zip": b"PK\x05\x06" + b"\0" * 18, "deep/x.RAR": b"Rar!",
                                   "__MACOSX/._a.pdf": b"junk", "._b.pdf": b"junk", ".DS_Store": b"x", "Thumbs.db": b"x",
                                   "dir/Thumbs.db": b"x", "~$ lock.pdf": b"x" * 162, "keep.pdf": b"%PDF-1.4 k"})
    res = extract(z, tmp_path)
    assert sorted(names(res)) == sorted([unicodedata.normalize("NFC", nfd), "keep.pdf"])
    assert reasons(res) == {"inner.zip": "file nén lồng nhau", "x.RAR": "file nén lồng nhau"}


@needs_bsdtar
def test_timeout_kills_the_process_group(tmp_path, monkeypatch):
    pidfile = tmp_path / "pid"
    sleeper = ["sh", "-c", f"sleep 300 & echo $! > {pidfile}; wait"]
    monkeypatch.setattr(archives, "_cmd", lambda *a: sleeper)
    monkeypatch.setattr(archives, "TIMEOUT", 1.0)
    monkeypatch.setattr(archives, "_GRACE", 0.5, raising=False)
    t0 = time.time()
    with pytest.raises(HTTPException) as e:
        extract(tmp_path / "x.zip", tmp_path)
    assert "quá lâu" in e.value.detail and time.time() - t0 < 30
    time.sleep(0.3)
    child = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)


def test_sniff_archives_by_magic(tmp_path):
    cases = {"a": (b"Rar!\x1a\x07\x01\x00" + b"\0" * 10, ".rar"), "b": (b"7z\xbc\xaf\x27\x1c\x00\x04" + b"\0" * 10, ".7z")}
    for n, (data, ext) in cases.items():
        (tmp_path / n).write_bytes(data)
        assert linkimport.sniff_ext(tmp_path / n) == ext
    mkzip(tmp_path / "z", {"a.pdf": b"x"})
    assert linkimport.sniff_ext(tmp_path / "z") == ".zip"
    mkzip(tmp_path / "d", {"[Content_Types].xml": b"<x wordprocessingml/>"})
    assert linkimport.sniff_ext(tmp_path / "d") == ".docx"


# ---------------------------------------------------------------- API

@needs_bsdtar
def test_allowed_extensions_include_archives():
    assert {".zip", ".rar", ".7z"} <= set(convert.allowed_extensions())


@needs_bsdtar
def test_upload_zip_adds_each_file_as_its_own_upload(tmp_path):
    z = mkzip(tmp_path / "bai.zip", {"một.pdf": make_pdf(), "dir/hai.png": png_bytes(), "ba.exe": b"MZ", "in.7z": b"7z\xbc\xaf\x27\x1c"})
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("bai.zip", z.read_bytes(), "application/zip")})
        assert r.status_code == 200, r.text
        up = r.json()["upload"]
        ar = up["archive"]
        assert ar["name"] == "bai.zip" and ar["added"] == 2 and ar["skipped_total"] == 2
        assert {s["name"]: s["reason"] for s in ar["skipped"]} == {"ba.exe": "không in được", "in.7z": "file nén lồng nhau"}
        everything = [up] + ar["uploads"]
        assert sorted(u["filename"] for u in everything) == ["hai.png", "một.pdf"]
        for u in everything:
            assert a.get(f"/api/uploads/{u['id']}/pdf").content[:5] == b"%PDF-"
            assert "archive" not in a.get(f"/api/uploads/{u['id']}").json()["upload"]


@needs_bsdtar
def test_upload_archive_without_printable_files_is_400(tmp_path):
    z = mkzip(tmp_path / "x.zip", {"a.exe": b"MZ", "b.dll": b"MZ", "c.mp4": b"x"})
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("x.zip", z.read_bytes(), "application/zip")})
        assert r.status_code == 400
        assert "không có file nào in được" in r.json()["detail"] and "a.exe" in r.json()["detail"]


@needs_bsdtar
def test_share_sniffs_archive_with_generic_name(tmp_path):
    from .test_v3 import tail
    from .test_v4 import _token_for
    z = mkzip(tmp_path / "x", {"a.pdf": make_pdf()})
    with admin() as a:
        hdr = {"Authorization": f"Bearer {_token_for(a)}"}
        with tail(app=__import__("tests.test_v3", fromlist=["x"]).admin_app) as bare:
            r = bare.post("/api/share", headers=hdr, files={"file": ("download", z.read_bytes(), "application/octet-stream")})
            assert r.status_code == 200, r.text
            assert r.json()["upload"]["filename"] == "a.pdf" and r.json()["upload"]["archive"]["added"] == 1


@needs_bsdtar
def test_non_archive_response_is_unchanged():
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("a.pdf", make_pdf(), "application/pdf")})
        assert r.status_code == 200 and "archive" not in r.json()["upload"]


@needs_bsdtar
def test_members_in_natural_path_order(tmp_path):
    z = mkzip(tmp_path / "o.zip", {f"Thư mục/{n}": b"%PDF-1.4 x" for n in ("10. j.pdf", "2.1. b.pdf", "0. a.pdf", "2. c.pdf", "1. d.pdf")})
    assert names(extract(z, tmp_path)) == ["0. a.pdf", "1. d.pdf", "2. c.pdf", "2.1. b.pdf", "10. j.pdf"]
