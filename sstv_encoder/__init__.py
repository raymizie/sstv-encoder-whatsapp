"""SSTV Encoder — Slow-Scan Television Image-to-Audio Encoder."""

__version__ = "1.0.0"

from .encoder import (
    EncodeOptions,
    EncodeResult,
    SSTVEncoder,
    encode_image_to_wav,
)
from .modes import (
    DEFAULT_MODE,
    SSTV_MODES,
    SSTVModeSpec,
    get_mode_spec,
    list_modes,
    resolve_mode_name,
)

__all__ = [
    "__version__",
    "DEFAULT_MODE",
    "SSTV_MODES",
    "SSTVModeSpec",
    "get_mode_spec",
    "list_modes",
    "resolve_mode_name",
    "EncodeOptions",
    "EncodeResult",
    "SSTVEncoder",
    "encode_image_to_wav",
]
