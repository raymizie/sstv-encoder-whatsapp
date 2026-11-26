"""Image loading, orientation fixing, and aspect-ratio-safe resizing for SSTV."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageOps


class ImagePrepError(RuntimeError):
    """Raised when an input image cannot be opened or prepared."""


def prepare_sstv_image(
    image_path: str | Path,
    target_width: int,
    target_height: int,
    fit_mode: str = "pad",
) -> Image.Image:
    """Open an image file and resize it to (target_width, target_height) in RGB.

    fit_mode:
    - "pad": Preserve entire image aspect ratio with black letterboxing (default).
    - "crop": Fill the entire SSTV frame by center-cropping excess edges.
    - "stretch": Stretch directly to exact target dimensions.
    """
    path = Path(image_path)
    if not path.is_file():
        raise ImagePrepError(f"Fail gambar tidak dijumpai: {path}")

    try:
        with Image.open(path) as raw:
            # Handle animated GIF/WEBP cleanly by taking first frame
            if getattr(raw, "is_animated", False):
                raw.seek(0)
            img = ImageOps.exif_transpose(raw)
            # Composite transparent images (PNG/WEBP stickers) over solid black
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
    mode = (fit_mode or "pad").strip().lower()

    if mode == "crop":
        return ImageOps.fit(rgb, (target_width, target_height), method=resample, centering=(0.5, 0.5))

    if mode == "stretch":
        return rgb.resize((target_width, target_height), resample=resample)

    # Default: "pad" (letterbox with black background so nothing is cut off or distorted)
    return ImageOps.pad(rgb, (target_width, target_height), method=resample, color=(0, 0, 0), centering=(0.5, 0.5))
