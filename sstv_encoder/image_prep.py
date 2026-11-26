"""Image loading, orientation fixing, clarity enhancement, and resizing for SSTV."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageFilter, ImageOps


class ImagePrepError(RuntimeError):
    """Raised when an input image cannot be opened or prepared."""


def prepare_sstv_image(
    image_path: str | Path,
    target_width: int,
    target_height: int,
    fit_mode: str = "crop",
    enhance: bool = True,
) -> Image.Image:
    """Open an image file and resize it cleanly to (target_width, target_height) in RGB.

    fit_mode:
    - "crop": Fill 100% of the SSTV frame cleanly with zero black bars (default).
    - "pad": Preserve entire image aspect ratio with black letterboxing.
    - "stretch": Stretch directly to exact target dimensions.
    """
    path = Path(image_path)
    if not path.is_file():
        raise ImagePrepError(f"Fail gambar tidak dijumpai: {path}")

    try:
        with Image.open(path) as raw:
            if getattr(raw, "is_animated", False):
                raw.seek(0)
            img = ImageOps.exif_transpose(raw)
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
                bg.alpha_composite(rgba)
                rgb = bg.convert("RGB")
            else:
                rgb = img.convert("RGB")
    except Exception as exc:
        raise ImagePrepError(f"Gagal membaca gambar '{path.name}': {exc}") from exc

    resample = getattr(Image, "Resampling", Image).LANCZOS
    mode = (fit_mode or "crop").strip().lower()

    if mode == "pad":
        resized = ImageOps.pad(
            rgb, (target_width, target_height), method=resample, color=(0, 0, 0), centering=(0.5, 0.5)
        )
    elif mode == "stretch":
        resized = rgb.resize((target_width, target_height), resample=resample)
    else:
        # Default "crop": full-frame crisp image without wasting SSTV scanlines on black bars
        resized = ImageOps.fit(
            rgb, (target_width, target_height), method=resample, centering=(0.5, 0.5)
        )

    if enhance:
        # Gentle unsharp mask improves decoded SSTV edge clarity without inducing FM overshoot
        resized = resized.filter(ImageFilter.UnsharpMask(radius=0.8, percent=55, threshold=4))

    return resized
