"""HEIC/HEIF (iPhone photos) accepted through /api/uploads and /api/share, same pipeline and pixel limits."""
import io

import pytest
from PIL import Image

from .test_v3 import tail  # noqa: F401
from .test_v4 import _token_for, admin, clean4, png_bytes  # noqa: F401

pillow_heif = pytest.importorskip("pillow_heif")


def heic_bytes(size=(60, 40), orientation=None) -> bytes:
    pillow_heif.register_heif_opener()
    im = Image.new("RGB", size, (200, 30, 30))
    exif = None
    if orientation:
        ex = Image.Exif()
        ex[0x0112] = orientation
        exif = ex.tobytes()
    b = io.BytesIO()
    im.save(b, "HEIF", exif=exif) if exif else im.save(b, "HEIF")
    return b.getvalue()


def test_upload_heic_by_extension_and_content():
    data = heic_bytes()
    assert data[4:8] == b"ftyp"
    with admin() as a:
        for name in ("IMG_1.heic", "IMG_2.HEIF", "photo.jpg"):  # extension is not trusted for iPhone files
            r = a.post("/api/uploads", files={"file": (name, data, "application/octet-stream")})
            assert r.status_code == 200, (name, r.text)
            up = r.json()["upload"] if "upload" in r.json() else r.json()
            assert up["pages"] == 1 and up["source_type"] == "image"
            pdf = a.get(f"/api/uploads/{up['id']}/pdf")
            assert pdf.content[:5] == b"%PDF-"


def test_heic_exif_orientation_applied():
    # stored 60x40 landscape with orientation 6 (rotate 90) -> portrait page
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("r.heic", heic_bytes((60, 40), 6), "image/heic")})
        assert r.status_code == 200, r.text
        up = r.json()["upload"] if "upload" in r.json() else r.json()
        assert up["pages"] == 1 and up["first_page_orientation"] == "portrait"


def test_share_heic_with_device_token():
    with admin() as a:
        hdr = {"Authorization": f"Bearer {_token_for(a)}"}
        with tail(app=__import__("tests.test_v3", fromlist=["x"]).admin_app) as bare:
            r = bare.post("/api/share", headers=hdr, files={"file": ("IMG_9", heic_bytes(), "image/heic")})  # no extension: sniffed
            assert r.status_code == 200, r.text
            assert r.json()["upload"]["pages"] == 1 and r.json()["upload"]["filename"].endswith(".heic") and r.json()["open_url"].count("/s/") == 1


def test_heic_over_pixel_limit_rejected(monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)  # decompression-bomb limit (x2 = hard error)
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("big.heic", heic_bytes((100, 100)), "image/heic")})
        assert r.status_code == 400 and "ảnh" in r.json()["detail"]


def test_corrupt_heic_rejected():
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("bad.heic", b"\x00\x00\x00\x1cftypheic" + b"\x00" * 40, "image/heic")})
        assert r.status_code == 400


def test_multi_image_heic_hidden_big_frame_rejected(monkeypatch):
    # tiny primary image passes Image.open's bomb check; the 2nd image must be checked before decoding
    pillow_heif.register_heif_opener()
    b = io.BytesIO()
    Image.new("RGB", (60, 40)).save(b, "HEIF", save_all=True, append_images=[Image.new("RGB", (400, 400))])
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 2400)
    with Image.open(io.BytesIO(b.getvalue())) as im:
        assert getattr(im, "n_frames", 1) == 2
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("multi.heic", b.getvalue(), "image/heic")})
        assert r.status_code == 400 and "lớn" in r.json()["detail"]


def test_eps_posing_as_jpg_is_not_decoded():
    # EPS would make Pillow run Ghostscript; only the allowlisted decoders may run on uploads
    eps = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nshowpage\n"
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("photo.jpg", eps, "image/jpeg")})
        assert r.status_code == 400


def test_project_pixel_cap(monkeypatch):
    from app import convert
    monkeypatch.setattr(convert, "PIXEL_CAP", 5000)
    with admin() as a:
        r = a.post("/api/uploads", files={"file": ("p.heic", heic_bytes((100, 100)), "image/heic")})
        assert r.status_code == 400
