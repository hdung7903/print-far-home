"""Image -> A4 PDF conversion (Pillow + pillow-heif). Runs in a separate, memory-limited, killable process:
`python -m app.imagework <json args>`, launched by convert.image_to_pdf. Deliberately imports nothing from the rest
of the app (no config, no secrets). The parent passes the pixel limits as arguments; the child re-applies them, so
the caps hold even when the decoder is the thing that misbehaves. Result on stdout: {"ok": 1} or {"err": [status, detail]}."""
import json
import logging
import os
import sys
from pathlib import Path

log = logging.getLogger("pfh.imagework")

# Only these decoders ever run on uploads (never EPS -> Ghostscript, or any other plugin, whatever the extension).
# MPO has no id of its own: iPhone multi-picture JPEGs open through "JPEG".
IMAGE_FORMATS = ["PNG", "JPEG", "GIF", "BMP", "TIFF", "WEBP", "HEIF"]
# Per-frame and per-file pixel cap (a 48 MP iPhone photo is ~48M px; RGB at 60 MP is ~180 MB).
PIXEL_CAP = 60_000_000
MAX_FRAMES = 20  # each frame -> A4@200dpi RGB page (~11.6 MB in memory)
TOO_BIG = "Ảnh quá lớn"
UNREADABLE = "Không đọc được file ảnh"


class ImageError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def convert(src: Path, out: Path, pixel_cap: int = PIXEL_CAP) -> None:
    """Raises ImageError (400, Vietnamese) for unreadable/oversized images, MemoryError when memory runs out."""
    from PIL import Image, ImageOps
    import pillow_heif
    # iPhone photos (.heic/.heif) open through the same Pillow pipeline, same pixel limits. Thumbnails, depth and
    # auxiliary images are never used: do not parse them.
    pillow_heif.options.THUMBNAILS = False
    pillow_heif.options.DEPTH_IMAGES = False
    pillow_heif.options.AUX_IMAGES = False
    pillow_heif.register_heif_opener()
    Image.init()  # register every plugin id now: Image.open(formats=...) raises KeyError for ids not loaded yet

    W, H = 1654, 2339  # A4 at 200 dpi
    pages = []
    try:
        with Image.open(src, formats=IMAGE_FORMATS) as im:
            n = min(getattr(im, "n_frames", 1), MAX_FRAMES)
            # Pillow's decompression-bomb check runs once in Image.open (primary image only). Multi-image
            # HEIC / multi-page TIFF can hide a huge later frame behind a tiny first one: check every frame's
            # header size before decoding it, plus a total budget across frames.
            limit = min(pixel_cap, (Image.MAX_IMAGE_PIXELS or pixel_cap) * 2)  # Pillow's hard-error threshold or ours
            total = 0
            for i in range(n):
                im.seek(i)
                px = im.size[0] * im.size[1]
                total += px
                if limit and (px > limit or total > limit * 2):
                    raise ImageError(400, TOO_BIG)
                fr = ImageOps.exif_transpose(im.copy())
                if fr.mode in ("RGBA", "LA", "P"):
                    fr = fr.convert("RGBA")
                    bg = Image.new("RGB", fr.size, "white")
                    bg.paste(fr, mask=fr.getchannel("A"))
                    fr = bg
                else:
                    fr = fr.convert("RGB")
                pw, ph = (W, H) if fr.height >= fr.width else (H, W)
                scale = min(pw / fr.width, ph / fr.height)
                nw, nh = max(1, int(fr.width * scale)), max(1, int(fr.height * scale))
                fr = fr.resize((nw, nh), Image.LANCZOS)
                page = Image.new("RGB", (pw, ph), "white")
                page.paste(fr, ((pw - nw) // 2, (ph - nh) // 2))
                pages.append(page)
    except (ImageError, MemoryError):
        raise
    except Exception as e:  # PIL errors, decompression bombs
        log.warning("image convert failed: %s", e)
        raise ImageError(400, UNREADABLE)
    pages[0].save(out, "PDF", resolution=200.0, save_all=True, append_images=pages[1:])


def _limit_resources() -> None:
    """RLIMIT_AS / RLIMIT_FSIZE from the environment (POSIX only; macOS ignores RLIMIT_AS, Windows has none)."""
    if os.name != "posix":
        return
    try:
        import resource
        mb = int(os.environ.get("IMAGE_WORKER_MEM_MB", "0") or 0)
        fs = int(os.environ.get("IMAGE_WORKER_FSIZE_MB", "0") or 0)
        if mb > 0:
            resource.setrlimit(resource.RLIMIT_AS, (mb << 20, mb << 20))
        if fs > 0:
            resource.setrlimit(resource.RLIMIT_FSIZE, (fs << 20, fs << 20))
    except Exception as e:
        sys.stderr.write(f"imagework: could not apply resource limits: {type(e).__name__}: {e}\n")


def main(argv: list[str]) -> int:
    _limit_resources()
    try:
        src, out, pixel_cap, max_px = json.loads(argv[1])
        from PIL import Image
        Image.MAX_IMAGE_PIXELS = max_px  # the parent's value; None disables Pillow's own check
        convert(Path(src), Path(out), int(pixel_cap))
        res = {"ok": 1}
    except ImageError as e:
        res = {"err": [e.status, e.detail]}
    except MemoryError:
        res = {"err": [400, "MEMORY"]}
    except Exception as e:
        log.warning("image worker failed: %s", e)
        res = {"err": [400, UNREADABLE]}
    sys.stdout.write(json.dumps(res))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
