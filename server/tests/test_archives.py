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
from app import archivework, archives, config, convert, devicetokens, linkimport  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
# Needs libarchive's bsdtar (Debian: libarchive-tools); CI installs it.
needs_bsdtar = pytest.mark.skipif(shutil.which("bsdtar") is None, reason="bsdtar (libarchive-tools) is not installed")
ALLOWED = [".pdf", ".png", ".txt"]


def _stray() -> list[str]:
    out = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) == os.getpid():
            continue
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            comm = (d / "comm").read_text().strip()
            state = (d / "stat").read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        if state != "Z" and ("app.archivework" in cmd or comm == "bsdtar"):
            out.append(f"{d.name}: {cmd[:100]}")
    return out


@pytest.fixture(autouse=True)
def no_orphans():
    """Every test that spawns the worker must leave no archivework / bsdtar process behind."""
    yield
    for _ in range(30):
        left = _stray()
        if not left:
            return
        time.sleep(0.1)
    pytest.fail("leftover archive processes: " + "; ".join(left))


@pytest.fixture(autouse=True)
def _fresh_rate():
    devicetokens._hits.clear()
    yield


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
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["f0000.pdf", "f0001.pdf", "f0002.pdf"]


@needs_bsdtar
def test_symlink_hardlink_and_dirs_ignored(tmp_path):
    t = tmp_path / "l.tar"  # a tar is not accepted as an upload (magic bytes); drive the worker directly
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
    out = tmp_path / "o"
    out.mkdir()
    res = archivework.run(str(t), out, {".pdf"}, 1000, 30, 50 << 20, 100 << 20, 30, check_magic=False)
    assert [f["name"] for f in res["files"]] == ["real.pdf"]
    assert res["skipped"] == [{"name": "hard.pdf", "reason": "liên kết (không phải file thật)"}]
    zl = tmp_path / "l.zip"
    with zipfile.ZipFile(zl, "w") as z:
        zi = zipfile.ZipInfo("sym.pdf")
        zi.external_attr = 0o120777 << 16
        z.writestr(zi, "/etc/passwd")
        z.writestr("ok.pdf", b"%PDF-1.4 ok")
    assert names(extract(zl, tmp_path)) == ["ok.pdf"]


@needs_bsdtar
def test_other_formats_named_zip_are_rejected_by_magic(tmp_path):
    t = tmp_path / "a.zip"
    with tarfile.open(t, "w:gz") as tf:
        ti = tarfile.TarInfo("a.pdf")
        ti.size = 4
        tf.addfile(ti, io.BytesIO(b"%PDF"))
    for data in (t.read_bytes(), b"0707070100000000" + b"0" * 100, b"\x28\xb5\x2f\xfd" + b"0" * 30, b""):
        t.write_bytes(data)
        with pytest.raises(HTTPException) as e:
            extract(t, tmp_path)
        assert e.value.detail == "File nén không hợp lệ hoặc không hỗ trợ (chỉ ZIP, RAR, 7z)"
    with pytest.raises(archivework.Abort):  # the worker checks too, not only the parent
        archivework.run(str(t), tmp_path, {".pdf"}, 10, 10, 1 << 20, 1 << 20, 5)


@needs_bsdtar
def test_archive_is_decompressed_in_a_single_extraction_pass(tmp_path, monkeypatch):
    real = shutil.which("bsdtar")
    log = tmp_path / "calls.log"
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "bsdtar").write_text(f'#!/bin/sh\necho "$@" >> {log}\nexec {real} "$@"\n')
    (fake / "bsdtar").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    z = mkzip(tmp_path / "many.zip", {f"{i:02d}.pdf": b"%PDF-1.4 " + bytes([i]) * 50 for i in range(25)})
    res = extract(z, tmp_path)
    assert len(res["files"]) == 25
    calls = log.read_text().splitlines()
    assert len([c for c in calls if " -tvf " in f" {c} "]) == 1 and len([c for c in calls if "-cf -" in c]) == 1 and len(calls) == 2
    assert all("-xOf" not in c for c in calls)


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
    (tmp_path / "x.zip").write_bytes(b"PK\x03\x04" + b"\0" * 30)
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
    z = mkzip(tmp_path / "o.zip", {f"Thư mục/{n}": b"%PDF-1.4 x" for n in ("10. j.pdf", "2.1. b.pdf", "0. a.pdf", "2. c.pdf", "1. d.pdf",
                                                                         "Mẫu bìa.pdf", "Đơn xin.pdf")})
    assert names(extract(z, tmp_path)) == ["0. a.pdf", "1. d.pdf", "2. c.pdf", "2.1. b.pdf", "10. j.pdf", "Mẫu bìa.pdf",
                                           "Đơn xin.pdf"]


@needs_bsdtar
def test_hung_bsdtar_is_killed_at_the_deadline(tmp_path, monkeypatch):
    """A bsdtar that never answers (e.g. waiting for a passphrase) cannot hold the worker past ARCHIVE_TIMEOUT."""
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "bsdtar").write_text("#!/bin/sh\nprintf 'Enter passphrase:'\nexec sleep 300\n")
    (fake / "bsdtar").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    monkeypatch.setattr(archives, "TIMEOUT", 3.0)
    z = tmp_path / "x.zip"
    z.write_bytes(b"PK\x03\x04" + b"\0" * 30)
    t0 = time.time()
    with pytest.raises(HTTPException) as e:
        extract(z, tmp_path)
    assert time.time() - t0 < 12 and e.value.detail in (archivework.MSG_ENCRYPTED, archivework.MSG_TIMEOUT)


@needs_bsdtar
def test_encrypted_member_in_the_extraction_pass(tmp_path):
    z = mkzip(tmp_path / "e2.zip", {"ok.pdf": b"%PDF-1.4 fine " * 10, "secret.pdf": b"%PDF-1.4 secret " * 20})
    raw = bytearray(z.read_bytes())
    i = raw.rindex(b"PK\x03\x04")
    raw[i + 6] |= 1
    j = raw.rindex(b"PK\x01\x02")
    raw[j + 8] |= 1
    z.write_bytes(bytes(raw))
    t0 = time.time()
    try:
        res = extract(z, tmp_path)
        assert [f["name"] for f in res["files"]] == ["ok.pdf"]
    except HTTPException as e:
        assert e.detail == archivework.MSG_ENCRYPTED
    assert time.time() - t0 < 20


@needs_bsdtar
def test_disk_free_check(tmp_path, monkeypatch):
    z = mkzip(tmp_path / "d.zip", {"a.pdf": b"%PDF-1.4 x"})
    monkeypatch.setattr(archives.shutil, "disk_usage", lambda p: type("U", (), {"free": 1 << 20})())
    with pytest.raises(HTTPException) as e:
        extract(z, tmp_path)
    assert e.value.status_code == 507 and "hết chỗ trống" in e.value.detail


def test_default_total_cap_is_twice_the_upload_cap():
    assert archives.MAX_TOTAL_MB == 2 * config.MAX_UPLOAD_MB or os.environ.get("ARCHIVE_MAX_TOTAL_MB")
    assert archives.TIMEOUT == 30.0 or os.environ.get("ARCHIVE_TIMEOUT")


@needs_bsdtar
def test_office_members_capped_per_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(archives, "MAX_OFFICE", 2)
    z = mkzip(tmp_path / "w.zip", {f"{i}. bai.docx": b"docx" for i in range(4)} | {"p.pdf": b"%PDF-1.4 p"})
    res = extract(z, tmp_path, [".pdf", ".docx"])
    assert len([f for f in res["files"] if f["name"].endswith(".docx")]) == 2 and len(res["files"]) == 3
    assert sorted(reasons(res).values()) == ["quá nhiều file Word/Excel trong một lần"] * 2


@needs_bsdtar
def test_same_basename_and_nfc_nfd_twins_are_disambiguated(tmp_path):
    nfd = unicodedata.normalize("NFD", "Hồ sơ.pdf")
    nfc = unicodedata.normalize("NFC", nfd)
    z = mkzip(tmp_path / "t.zip", {"dir1/a.pdf": b"%PDF-1.4 1", "dir2/a.pdf": b"%PDF-1.4 2", f"x/{nfd}": b"%PDF-1.4 3", f"y/{nfc}": b"%PDF-1.4 4"})
    res = extract(z, tmp_path)
    got = names(res)
    assert len(got) == 4 and len({n.casefold() for n in got}) == 4
    assert "dir1 - a.pdf" in got and "dir2 - a.pdf" in got and all(n == unicodedata.normalize("NFC", n) for n in got)
    z2 = mkzip(tmp_path / "t2.zip", {nfd: b"%PDF-1.4 3", nfc: b"%PDF-1.4 4"})  # same folder, same displayed name
    res2 = extract(z2, tmp_path)  # bsdtar may see them as one name: then they are skipped as ambiguous, never merged
    assert len(set(names(res2))) == len(names(res2)) and len(names(res2)) + len(res2["skipped"]) == 2


@needs_bsdtar
def test_archive_members_count_against_the_upload_rate(tmp_path, monkeypatch):
    from app import routes
    monkeypatch.setattr(routes, "ARCHIVE_MEMBERS_PER_MIN", 2)
    z = mkzip(tmp_path / "r.zip", {f"{i}.pdf": make_pdf() for i in range(3)})
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("r.zip", z.read_bytes(), "application/zip")})
        assert r.status_code == 200, r.text
        ar = r.json()["upload"]["archive"]
        assert ar["added"] == 2 and [s["reason"] for s in ar["skipped"]] == ["gửi quá nhanh, thử lại sau ít phút"]


@needs_bsdtar
def test_non_http_error_in_one_member_does_not_lose_the_rest(tmp_path, monkeypatch):
    real = convert.to_pdf
    calls = []

    async def flaky(src, ext, out, spp=False):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return await real(src, ext, out, spp)
    monkeypatch.setattr(convert, "to_pdf", flaky)
    z = mkzip(tmp_path / "f.zip", {"1.pdf": make_pdf(), "2.pdf": make_pdf()})
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("f.zip", z.read_bytes(), "application/zip")})
        assert r.status_code == 200, r.text
        ar = r.json()["upload"]["archive"]
        assert ar["added"] == 1 and ar["skipped"] == [{"name": "1.pdf", "reason": "không xử lý được"}]


@needs_bsdtar
def test_second_extraction_by_the_same_owner_is_429(tmp_path):
    import asyncio
    async def go():
        archives._busy.add("o1")
        try:
            await archives.extract_async(tmp_path / "x.zip", tmp_path, [".pdf"], "o1")
        finally:
            archives._busy.discard("o1")
    with pytest.raises(HTTPException) as e:
        asyncio.run(go())
    assert e.value.status_code == 429 and "Đang giải nén" in e.value.detail


@needs_bsdtar
def test_share_archive_hands_off_every_member(tmp_path):
    from .test_v3 import tail
    from .test_v4 import _token_for
    z = mkzip(tmp_path / "x", {"a.pdf": make_pdf(), "b.pdf": make_pdf()})
    with admin() as a:
        hdr = {"Authorization": f"Bearer {_token_for(a)}"}
        with tail(app=__import__("tests.test_v3", fromlist=["x"]).admin_app) as bare:
            r = bare.post("/api/share", headers=hdr, files={"file": ("bai.zip", z.read_bytes(), "application/zip")})
            assert r.status_code == 200, r.text
            ids = [r.json()["upload"]["id"]] + [u["id"] for u in r.json()["upload"]["archive"]["uploads"]]
            assert len(ids) == 2
            loc = bare.get("/s/" + r.json()["open_url"].rsplit("/s/", 1)[1], follow_redirects=False).headers["location"]
            assert loc.endswith("upload=" + ",".join(ids))


def test_telegram_offers_every_unpacked_file(monkeypatch):
    import asyncio
    from app import telegram_bot
    sent, offered = [], []

    async def fake_send(chat, text, kb=None):
        sent.append(text)

    async def fake_offer(chat, p, up):
        offered.append(up["id"])
    monkeypatch.setattr(telegram_bot, "send", fake_send)
    monkeypatch.setattr(telegram_bot, "_offer", fake_offer)
    up = {"id": "u1", "archive": {"name": "bai.zip", "added": 2, "skipped": [], "skipped_total": 1, "uploads": [{"id": "u2"}]}}
    asyncio.run(telegram_bot._offer_all(1, {}, up))
    assert offered == ["u1", "u2"] and "bỏ qua 1" in sent[0] and "bai.zip" in sent[0]
    offered.clear()
    asyncio.run(telegram_bot._offer_all(1, {}, {"id": "solo"}))
    assert offered == ["solo"]
