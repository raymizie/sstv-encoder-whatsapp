"""Dayton Paper SSTV mode specifications, aliases, and fallback order."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SSTVModeSpec:
    """Technical specification for a standard analog SSTV mode."""

    name: str
    vis_code: int  # 7-bit VIS code (parity bit is computed automatically)
    width: int
    height: int
    family: str  # "robot36" | "robot72" | "martin" | "scottie" | "pd" | "wraase"
    color_space: str  # "YCbCr" | "RGB"
    approx_duration_sec: float
    sync_ms: float
    porch_ms: float
    scan_ms: float  # Primary scan duration per channel (or Y scan for Robot)
    chrom_scan_ms: float = 0.0  # Chrominance scan (Robot36 / Robot72)
    sep_ms: float = 0.0  # Separator duration
    sep_porch_ms: float = 0.0  # Separator porch duration (Robot)
    pixel_ms: float = 0.0  # Exact pixel duration for PD modes
    pysstv_class: str = ""  # Class name inside pysstv.color (if supported)
    description: str = ""
    aliases: tuple[str, ...] = ()


DEFAULT_MODE = "Robot36"

# Ordered from fastest/most compatible to highest resolution
SSTV_MODES: dict[str, SSTVModeSpec] = {
    "Robot36": SSTVModeSpec(
        name="Robot36",
        vis_code=0x08,
        width=320,
        height=240,
        family="robot36",
        color_space="YCbCr",
        approx_duration_sec=36.9,
        sync_ms=9.0,
        porch_ms=3.0,
        scan_ms=88.0,
        chrom_scan_ms=44.0,
        sep_ms=4.5,
        sep_porch_ms=1.5,
        pysstv_class="Robot36",
        description="Pantas (~37s), 320x240 warna — lalai & paling serasi dengan app Robot36/QSSTV/MMSSTV",
        aliases=("r36", "robot", "robot36", "robot-36", "robot_36", "fast", "pantas", "default"),
    ),
    "MartinM2": SSTVModeSpec(
        name="MartinM2",
        vis_code=0x28,
        width=320,
        height=256,
        family="martin",
        color_space="RGB",
        approx_duration_sec=59.0,
        sync_ms=4.862,
        porch_ms=0.572,
        scan_ms=73.216,
        sep_ms=0.572,
        pysstv_class="MartinM2",
        description="Sederhana pantas (~59s), 320x256 RGB — popular di HF",
        aliases=("m2", "martin2", "martinm2", "martin-m2", "martin_m2"),
    ),
    "ScottieS2": SSTVModeSpec(
        name="ScottieS2",
        vis_code=0x38,
        width=320,
        height=256,
        family="scottie",
        color_space="RGB",
        approx_duration_sec=72.0,
        sync_ms=9.0,
        porch_ms=1.5,
        scan_ms=88.064,
        sep_ms=1.5,
        pysstv_class="ScottieS2",
        description="Sederhana (~72s), 320x256 RGB — kualiti baik & stabil",
        aliases=("s2", "scottie2", "scotties2", "scottie-s2", "scottie_s2"),
    ),
    "Robot72": SSTVModeSpec(
        name="Robot72",
        vis_code=0x0C,
        width=320,
        height=240,
        family="robot72",
        color_space="YCbCr",
        approx_duration_sec=72.9,
        sync_ms=9.0,
        porch_ms=3.0,
        scan_ms=138.0,
        chrom_scan_ms=69.0,
        sep_ms=4.5,
        sep_porch_ms=1.5,
        pysstv_class="",
        description="Warna penuh (~73s), 320x240 YCbCr 4:2:2 — lebih tajam daripada Robot36",
        aliases=("r72", "robot72", "robot-72", "robot_72"),
    ),
    "PD90": SSTVModeSpec(
        name="PD90",
        vis_code=0x63,
        width=320,
        height=256,
        family="pd",
        color_space="YCbCr",
        approx_duration_sec=90.9,
        sync_ms=20.0,
        porch_ms=2.08,
        scan_ms=170.240,
        pixel_ms=0.532,
        pysstv_class="PD90",
        description="Tahan hingar (~91s), 320x256 YCbCr dwi-baris",
        aliases=("pd90", "pd-90", "pd_90"),
    ),
    "ScottieS1": SSTVModeSpec(
        name="ScottieS1",
        vis_code=0x3C,
        width=320,
        height=256,
        family="scottie",
        color_space="RGB",
        approx_duration_sec=110.5,
        sync_ms=9.0,
        porch_ms=1.5,
        scan_ms=138.240,
        sep_ms=1.5,
        pysstv_class="ScottieS1",
        description="Klasik (~111s), 320x256 RGB — sangat popular di radio amatur",
        aliases=("s1", "scottie", "scottie1", "scotties1", "scottie-s1", "scottie_s1"),
    ),
    "MartinM1": SSTVModeSpec(
        name="MartinM1",
        vis_code=0x2C,
        width=320,
        height=256,
        family="martin",
        color_space="RGB",
        approx_duration_sec=115.2,
        sync_ms=4.862,
        porch_ms=0.572,
        scan_ms=146.432,
        sep_ms=0.572,
        pysstv_class="MartinM1",
        description="Standard antarabangsa (~115s), 320x256 RGB — kualiti tinggi",
        aliases=("m1", "martin", "martin1", "martinm1", "martin-m1", "martin_m1"),
    ),
    "PD120": SSTVModeSpec(
        name="PD120",
        vis_code=0x5F,
        width=640,
        height=496,
        family="pd",
        color_space="YCbCr",
        approx_duration_sec=127.0,
        sync_ms=20.0,
        porch_ms=2.08,
        scan_ms=121.600,
        pixel_ms=0.190,
        pysstv_class="PD120",
        description="Resolusi tinggi (~127s), 640x496 — mod rasmi SSTV ISS (HD)",
        aliases=("pd120", "pd-120", "pd_120", "iss", "hd"),
    ),
    "PD160": SSTVModeSpec(
        name="PD160",
        vis_code=0x62,
        width=512,
        height=400,
        family="pd",
        color_space="YCbCr",
        approx_duration_sec=161.8,
        sync_ms=20.0,
        porch_ms=2.08,
        scan_ms=195.584,
        pixel_ms=0.382,
        pysstv_class="PD160",
        description="Resolusi tinggi (~162s), 512x400 YCbCr",
        aliases=("pd160", "pd-160", "pd_160"),
    ),
    "WraaseSC2180": SSTVModeSpec(
        name="WraaseSC2180",
        vis_code=0x37,
        width=320,
        height=256,
        family="wraase",
        color_space="RGB",
        approx_duration_sec=183.0,
        sync_ms=5.5225,
        porch_ms=0.5,
        scan_ms=235.0,
        pysstv_class="WraaseSC2180",
        description="Kualiti sangat tinggi (~183s), 320x256 RGB",
        aliases=("sc2180", "sc2-180", "wraase", "wraasesc2180", "wraase180"),
    ),
    "PD180": SSTVModeSpec(
        name="PD180",
        vis_code=0x60,
        width=640,
        height=496,
        family="pd",
        color_space="YCbCr",
        approx_duration_sec=187.9,
        sync_ms=20.0,
        porch_ms=2.08,
        scan_ms=183.040,
        pixel_ms=0.286,
        pysstv_class="PD180",
        description="Resolusi maksimum (~188s), 640x496 — sangat tajam",
        aliases=("pd180", "pd-180", "pd_180", "uhd", "high"),
    ),
    "ScottieDX": SSTVModeSpec(
        name="ScottieDX",
        vis_code=0x4C,
        width=320,
        height=256,
        family="scottie",
        color_space="RGB",
        approx_duration_sec=270.0,
        sync_ms=9.0,
        porch_ms=1.5,
        scan_ms=345.600,
        sep_ms=1.5,
        pysstv_class="ScottieDX",
        description="Jarak jauh DX (~270s), 320x256 RGB — paling tahan hingar",
        aliases=("sdx", "scottiedx", "scottie-dx", "dx"),
    ),
}

# Automatic fallback order if a requested mode fails to encode
FALLBACK_MODE_ORDER: tuple[str, ...] = ("Robot36", "MartinM2", "MartinM1", "ScottieS1")

_ALIAS_MAP: dict[str, str] = {}
for _mode_name, _spec in SSTV_MODES.items():
    _ALIAS_MAP[_mode_name.lower()] = _mode_name
    for _alias in _spec.aliases:
        _ALIAS_MAP[_alias.lower()] = _mode_name


def resolve_mode_name(name: str | None) -> str | None:
    """Resolve user-provided mode name or alias to canonical SSTV mode name."""
    if not name:
        return None
    cleaned = name.strip().lower().replace(" ", "")
    return _ALIAS_MAP.get(cleaned)


def get_mode_spec(name: str | None) -> SSTVModeSpec:
    """Return SSTVModeSpec for a mode name or alias, raising ValueError if unknown."""
    canonical = resolve_mode_name(name)
    if not canonical:
        available = ", ".join(SSTV_MODES.keys())
        raise ValueError(f"Mod SSTV tidak dikenali: '{name}'. Mod tersedia: {available}")
    return SSTV_MODES[canonical]


def list_modes() -> list[SSTVModeSpec]:
    """Return all supported SSTV mode specs in display order."""
    return list(SSTV_MODES.values())
