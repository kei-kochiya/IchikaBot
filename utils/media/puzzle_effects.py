"""Shared Pillow image effect transforms and JPEG encoding for visual guessing games."""

from io import BytesIO

from PIL import Image, ImageFilter, ImageOps


def apply_hard_effect(
    img: Image.Image,
    effect: str,
    target_size: tuple[int, int],
    *,
    pixel_grid: int,
    blur_radius: float,
    reducing_gap: float | None = None,
) -> tuple[Image.Image, str]:
    """Apply a full-frame hard-mode effect (`pixelate`, `blur`, or `negative`)."""
    tw, th = target_size
    if effect == "pixelate":
        tiny = img.resize((pixel_grid, pixel_grid), Image.NEAREST)
        try:
            return tiny.resize((tw, th), Image.NEAREST), "Pixelate"
        finally:
            tiny.close()

    if effect == "blur":
        resize_kwargs = {"reducing_gap": reducing_gap} if reducing_gap is not None else {}
        small = img.resize((max(1, tw // 4), max(1, th // 4)), Image.BILINEAR, **resize_kwargs)
        try:
            blurred = small.filter(ImageFilter.GaussianBlur(radius=blur_radius))
        finally:
            small.close()
        try:
            return blurred.resize((tw, th), Image.BILINEAR), "Blur"
        finally:
            blurred.close()

    source = img
    resized: Image.Image | None = None
    if (tw, th) != img.size:
        resize_kwargs = {"reducing_gap": reducing_gap} if reducing_gap is not None else {}
        resized = img.resize((tw, th), Image.BILINEAR, **resize_kwargs)
        source = resized
    try:
        if source.mode == "RGB":
            return ImageOps.invert(source), "Âm bản"
        rgb = source.convert("RGB")
        try:
            return ImageOps.invert(rgb), "Âm bản"
        finally:
            rgb.close()
    finally:
        if resized is not None:
            resized.close()


def encode_jpeg(img: Image.Image, quality: int = 90) -> BytesIO:
    """Encode a Pillow image into a seeked-to-0 JPEG BytesIO (converting mode if needed)."""
    buf = BytesIO()
    if img.mode in ("RGB", "L"):
        img.save(buf, format="JPEG", quality=quality)
    else:
        rgb = img.convert("RGB")
        try:
            rgb.save(buf, format="JPEG", quality=quality)
        finally:
            rgb.close()
    buf.seek(0)
    return buf
