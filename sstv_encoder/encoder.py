"""Multi-Engine SSTV Image-to-Audio Encoder with Automatic Fallback.

Engines supported:
1. `numpy`: Fast, low-RAM, streaming, phase-continuous, zero-drift Dayton Paper
   FM synthesizer (works with numpy + Pillow only; ~0.15s for Robot36).
2. `pysstv`: Open-source dnet/pySSTV backend (automatic fallback or explicit).

Automatic fallback ("tukar mod/enjin automatik kalau tak dapat"):
If the preferred engine or mode fails (runtime error, missing backend, oversized
output, or corrupted waveform), the encoder automatically switches engine and/or
falls back to a lighter, universally decodable SSTV mode (`Robot36` -> `MartinM2`
-> `MartinM1` -> `ScottieS1`).
"""

from __future__ import annotations

import math
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from .image_prep import prepare_sstv_image
from .modes import (
    DEFAULT_MODE,
    FALLBACK_MODE_ORDER,
    SSTVModeSpec,
    get_mode_spec,
    resolve_mode_name,
)

# Standard SSTV audio frequencies (Hz) per Dayton Paper
FREQ_SYNC = 1200.0
FREQ_BLACK = 1500.0
FREQ_VIS_START = 1900.0
FREQ_WHITE = 2300.0
FREQ_VIS_BIT1 = 1100.0
FREQ_VIS_BIT0 = 1300.0
FREQ_RANGE = FREQ_WHITE - FREQ_BLACK  # 800.0 Hz

# Calibration header & VIS durations (ms)
MSEC_LEADER = 300.0
MSEC_BREAK = 10.0
MSEC_VIS_BIT = 30.0

# Optional VOX wake-up tones
VOX_TONES: tuple[tuple[float, float], ...] = (
    (1900.0, 100.0),
    (1500.0, 100.0),
    (1900.0, 100.0),
    (1500.0, 100.0),
    (2300.0, 100.0),
    (1500.0, 100.0),
    (2300.0, 100.0),
    (1500.0, 100.0),
)


@dataclass
class EncodeOptions:
    """Configuration options for SSTV encoding."""

    mode: str = DEFAULT_MODE
    engine: str = "auto"  # "auto" | "numpy" | "pysstv"
    sample_rate: int = 44100
    fit_mode: str = "pad"  # "pad" | "crop" | "stretch"
    vox: bool = False
    amplitude: float = 0.85
    allow_fallback: bool = True


@dataclass
class EncodeResult:
    """Structured result returned after encoding an image to SSTV WAV."""

    output_path: Path
    mode: str
    requested_mode: str
    vis_code: int
    width: int
    height: int
    sample_rate: int
    duration_sec: float
    engine: str
    file_size_bytes: int
    encode_time_sec: float
    fallback_used: bool = False
    fallback_reason: str = ""
    attempts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_path": str(self.output_path),
            "mode": self.mode,
            "requested_mode": self.requested_mode,
            "vis_code": self.vis_code,
            "vis_hex": f"0x{self.vis_code:02X}",
            "width": self.width,
            "height": self.height,
            "sample_rate": self.sample_rate,
            "duration_sec": round(self.duration_sec, 2),
            "engine": self.engine,
            "file_size_bytes": self.file_size_bytes,
            "encode_time_sec": round(self.encode_time_sec, 3),
            "fallback_used": self.fallback_used,
            "fallback_reason": self.fallback_reason,
            "attempts": self.attempts,
        }


def is_pysstv_available() -> bool:
    """Return True if the optional pySSTV package is installed."""
    try:
        import pysstv.color  # type: ignore  # noqa: F401

        return True
    except Exception:
        return False


def available_engines() -> list[str]:
    """List installed SSTV encoding backends in priority order."""
    engines = ["numpy"]
    if is_pysstv_available():
        engines.append("pysstv")
    return engines


def _build_header_segments(vis_code: int, vox: bool = False) -> tuple[np.ndarray, np.ndarray]:
    """Return (freqs_hz, durations_ms) for optional VOX + Calibration Header + VIS."""
    freqs: list[float] = []
    durs: list[float] = []

    if vox:
        for f, d in VOX_TONES:
            freqs.append(f)
            durs.append(d)

    # Calibration header: 300ms @ 1900Hz, 10ms @ 1200Hz, 300ms @ 1900Hz
    freqs.extend([FREQ_VIS_START, FREQ_SYNC, FREQ_VIS_START])
    durs.extend([MSEC_LEADER, MSEC_BREAK, MSEC_LEADER])

    # VIS start bit: 30ms @ 1200Hz
    freqs.append(FREQ_SYNC)
    durs.append(MSEC_VIS_BIT)

    # 7 data bits LSB-first + even parity bit
    bit_val = vis_code & 0x7F
    ones = 0
    for i in range(7):
        bit = (bit_val >> i) & 1
        ones += bit
        freqs.append(FREQ_VIS_BIT1 if bit else FREQ_VIS_BIT0)
        durs.append(MSEC_VIS_BIT)

    # Even parity: parity bit = 1 if count of ones is odd, else 0
    parity_bit = ones % 2
    freqs.append(FREQ_VIS_BIT1 if parity_bit else FREQ_VIS_BIT0)
    durs.append(MSEC_VIS_BIT)

    # VIS stop bit: 30ms @ 1200Hz
    freqs.append(FREQ_SYNC)
    durs.append(MSEC_VIS_BIT)

    return np.asarray(freqs, dtype=np.float64), np.asarray(durs, dtype=np.float64)


class _StreamingFMSynthesizer:
    """Phase-continuous, zero-drift streaming FM synthesizer writing 16-bit mono WAV."""

    def __init__(self, wf: wave.Wave_write, sample_rate: int, amplitude: float = 0.85) -> None:
        self.wf = wf
        self.sample_rate = int(sample_rate)
        self.scale = float(max(0.1, min(0.99, amplitude))) * 32767.0
        self.phase: float = 0.0
        self.total_samples: int = 0
        self.total_ms: float = 0.0
        self.two_pi_over_sr: float = (2.0 * math.pi) / float(self.sample_rate)

    def write_segments(self, freqs: np.ndarray, durs_ms: np.ndarray) -> None:
        if freqs.size == 0:
            return
        start_ms = self.total_ms
        cum_ms = start_ms + np.cumsum(durs_ms, dtype=np.float64)
        end_ms = float(cum_ms[-1])
        self.total_ms = end_ms

        target_total_samples = int(round(end_ms * self.sample_rate / 1000.0))
        n_samples = target_total_samples - self.total_samples
        if n_samples <= 0:
            return

        # Exact sample timestamps at midpoint of each sample interval
        sample_indices = np.arange(self.total_samples, target_total_samples, dtype=np.float64)
        t_ms = (sample_indices + 0.5) * (1000.0 / self.sample_rate)

        seg_idx = np.searchsorted(cum_ms, t_ms, side="right")
        np.clip(seg_idx, 0, freqs.size - 1, out=seg_idx)

        inst_freq = freqs[seg_idx]
        dphi = inst_freq * self.two_pi_over_sr
        phases = self.phase + np.cumsum(dphi, dtype=np.float64)

        pcm = np.rint(np.sin(phases) * self.scale).astype(np.int16)
        self.wf.writeframes(pcm.tobytes())

        self.phase = float(phases[-1] % (2.0 * math.pi))
        self.total_samples = target_total_samples


def _byte_array_to_freq(arr: np.ndarray) -> np.ndarray:
    """Map uint8/float [0..255] pixel array to SSTV audio frequency [1500..2300 Hz]."""
    return FREQ_BLACK + (arr.astype(np.float64) * (FREQ_RANGE / 255.0))


def _encode_with_numpy(
    img: Image.Image,
    spec: SSTVModeSpec,
    output_path: Path,
    sample_rate: int,
    vox: bool,
    amplitude: float,
) -> float:
    """Encode a pre-sized PIL RGB Image using our chunked, zero-drift NumPy FM engine."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with wave.open(str(output_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)

        synth = _StreamingFMSynthesizer(wf, sample_rate=sample_rate, amplitude=amplitude)

        # 1. Header + VIS code
        h_freqs, h_durs = _build_header_segments(spec.vis_code, vox=vox)
        synth.write_segments(h_freqs, h_durs)

        w, h = spec.width, spec.height
        chunk_lines = 16

        if spec.family == "robot36":
            yuv = np.asarray(img.convert("YCbCr"), dtype=np.float64)  # (H, W, 3) -> Y, Cb, Cr
            y_px_ms = spec.scan_ms / w
            c_px_ms = spec.chrom_scan_ms / w
            y_durs = np.full(w, y_px_ms, dtype=np.float64)
            c_durs = np.full(w, c_px_ms, dtype=np.float64)
            # Average chroma vertically across even/odd line pairs (YUV 4:2:0)
            for start in range(0, h, chunk_lines):
                end = min(h, start + chunk_lines)
                f_parts: list[np.ndarray] = []
                d_parts: list[np.ndarray] = []
                for row in range(start, end):
                    pair_row = row if (row % 2 == 0) else (row - 1)
                    pair_next = min(h - 1, pair_row + 1)
                    y_freq = _byte_array_to_freq(yuv[row, :, 0])
                    if row % 2 == 0:
                        # Even line: 1500Hz separator, 1900Hz porch, Cr (R-Y, channel index 2)
                        sep_freq = FREQ_BLACK
                        chroma_vals = 0.5 * (yuv[pair_row, :, 2] + yuv[pair_next, :, 2])
                    else:
                        # Odd line: 2300Hz separator, 1900Hz porch, Cb (B-Y, channel index 1)
                        sep_freq = FREQ_WHITE
                        chroma_vals = 0.5 * (yuv[pair_row, :, 1] + yuv[pair_next, :, 1])
                    c_freq = _byte_array_to_freq(chroma_vals)

                    f_parts.extend(
                        [
                            np.array([FREQ_SYNC, FREQ_BLACK], dtype=np.float64),
                            y_freq,
                            np.array([sep_freq, FREQ_VIS_START], dtype=np.float64),
                            c_freq,
                        ]
                    )
                    d_parts.extend(
                        [
                            np.array([spec.sync_ms, spec.porch_ms], dtype=np.float64),
                            y_durs,
                            np.array([spec.sep_ms, spec.sep_porch_ms], dtype=np.float64),
                            c_durs,
                        ]
                    )
                synth.write_segments(np.concatenate(f_parts), np.concatenate(d_parts))

        elif spec.family == "robot72":
            yuv = np.asarray(img.convert("YCbCr"), dtype=np.float64)
            y_px_ms = spec.scan_ms / w
            c_px_ms = spec.chrom_scan_ms / w
            y_durs = np.full(w, y_px_ms, dtype=np.float64)
            c_durs = np.full(w, c_px_ms, dtype=np.float64)
            for start in range(0, h, chunk_lines):
                end = min(h, start + chunk_lines)
                f_parts = []
                d_parts = []
                for row in range(start, end):
                    y_freq = _byte_array_to_freq(yuv[row, :, 0])
                    cr_freq = _byte_array_to_freq(yuv[row, :, 2])
                    cb_freq = _byte_array_to_freq(yuv[row, :, 1])
                    f_parts.extend(
                        [
                            np.array([FREQ_SYNC, FREQ_BLACK], dtype=np.float64),
                            y_freq,
                            np.array([FREQ_BLACK, FREQ_VIS_START], dtype=np.float64),
                            cr_freq,
                            np.array([FREQ_WHITE, FREQ_VIS_START], dtype=np.float64),
                            cb_freq,
                        ]
                    )
                    d_parts.extend(
                        [
                            np.array([spec.sync_ms, spec.porch_ms], dtype=np.float64),
                            y_durs,
                            np.array([spec.sep_ms, spec.sep_porch_ms], dtype=np.float64),
                            c_durs,
                            np.array([spec.sep_ms, spec.sep_porch_ms], dtype=np.float64),
                            c_durs,
                        ]
                    )
                synth.write_segments(np.concatenate(f_parts), np.concatenate(d_parts))

        elif spec.family == "martin":
            rgb = np.asarray(img, dtype=np.float64)  # (H, W, 3) -> R, G, B
            px_ms = spec.scan_ms / w
            ch_durs = np.full(w, px_ms, dtype=np.float64)
            sep_f = np.array([FREQ_BLACK], dtype=np.float64)
            sep_d = np.array([spec.sep_ms], dtype=np.float64)
            head_f = np.array([FREQ_SYNC, FREQ_BLACK], dtype=np.float64)
            head_d = np.array([spec.sync_ms, spec.porch_ms], dtype=np.float64)

            for start in range(0, h, chunk_lines):
                end = min(h, start + chunk_lines)
                f_parts = []
                d_parts = []
                for row in range(start, end):
                    g_f = _byte_array_to_freq(rgb[row, :, 1])
                    b_f = _byte_array_to_freq(rgb[row, :, 2])
                    r_f = _byte_array_to_freq(rgb[row, :, 0])
                    f_parts.extend([head_f, g_f, sep_f, b_f, sep_f, r_f, sep_f])
                    d_parts.extend([head_d, ch_durs, sep_d, ch_durs, sep_d, ch_durs, sep_d])
                synth.write_segments(np.concatenate(f_parts), np.concatenate(d_parts))

        elif spec.family == "scottie":
            rgb = np.asarray(img, dtype=np.float64)
            px_ms = spec.scan_ms / w
            ch_durs = np.full(w, px_ms, dtype=np.float64)
            sep_f = np.array([FREQ_BLACK], dtype=np.float64)
            sep_d = np.array([spec.sep_ms], dtype=np.float64)
            sync_porch_f = np.array([FREQ_SYNC, FREQ_BLACK], dtype=np.float64)
            sync_porch_d = np.array([spec.sync_ms, spec.porch_ms], dtype=np.float64)

            # Dayton Paper: Scottie begins with a 9.0 ms starting sync pulse before line 0
            synth.write_segments(
                np.array([FREQ_SYNC], dtype=np.float64),
                np.array([spec.sync_ms], dtype=np.float64),
            )

            for start in range(0, h, chunk_lines):
                end = min(h, start + chunk_lines)
                f_parts = []
                d_parts = []
                for row in range(start, end):
                    g_f = _byte_array_to_freq(rgb[row, :, 1])
                    b_f = _byte_array_to_freq(rgb[row, :, 2])
                    r_f = _byte_array_to_freq(rgb[row, :, 0])
                    # Sep -> Green -> Sep -> Blue -> Sync -> Porch -> Red
                    f_parts.extend([sep_f, g_f, sep_f, b_f, sync_porch_f, r_f])
                    d_parts.extend([sep_d, ch_durs, sep_d, ch_durs, sync_porch_d, ch_durs])
                synth.write_segments(np.concatenate(f_parts), np.concatenate(d_parts))

        elif spec.family == "pd":
            yuv = np.asarray(img.convert("YCbCr"), dtype=np.float64)
            px_ms = spec.pixel_ms if spec.pixel_ms > 0 else (spec.scan_ms / w)
            ch_durs = np.full(w, px_ms, dtype=np.float64)
            head_f = np.array([FREQ_SYNC, FREQ_BLACK], dtype=np.float64)
            head_d = np.array([spec.sync_ms, spec.porch_ms], dtype=np.float64)

            for start in range(0, h, chunk_lines):
                end = min(h, start + chunk_lines)
                f_parts = []
                d_parts = []
                for row in range(start, end, 2):
                    next_row = min(h - 1, row + 1)
                    y0 = _byte_array_to_freq(yuv[row, :, 0])
                    cr = _byte_array_to_freq(0.5 * (yuv[row, :, 2] + yuv[next_row, :, 2]))
                    cb = _byte_array_to_freq(0.5 * (yuv[row, :, 1] + yuv[next_row, :, 1]))
                    y1 = _byte_array_to_freq(yuv[next_row, :, 0])
                    f_parts.extend([head_f, y0, cr, cb, y1])
                    d_parts.extend([head_d, ch_durs, ch_durs, ch_durs, ch_durs])
                synth.write_segments(np.concatenate(f_parts), np.concatenate(d_parts))

        elif spec.family == "wraase":
            rgb = np.asarray(img, dtype=np.float64)
            px_ms = spec.scan_ms / w
            ch_durs = np.full(w, px_ms, dtype=np.float64)
            head_f = np.array([FREQ_SYNC, FREQ_BLACK], dtype=np.float64)
            head_d = np.array([spec.sync_ms, spec.porch_ms], dtype=np.float64)

            for start in range(0, h, chunk_lines):
                end = min(h, start + chunk_lines)
                f_parts = []
                d_parts = []
                for row in range(start, end):
                    r_f = _byte_array_to_freq(rgb[row, :, 0])
                    g_f = _byte_array_to_freq(rgb[row, :, 1])
                    b_f = _byte_array_to_freq(rgb[row, :, 2])
                    f_parts.extend([head_f, r_f, g_f, b_f])
                    d_parts.extend([head_d, ch_durs, ch_durs, ch_durs])
                synth.write_segments(np.concatenate(f_parts), np.concatenate(d_parts))

        else:
            raise ValueError(f"Keluarga mod SSTV tidak disokong: {spec.family}")

    return synth.total_samples / float(sample_rate)


def _encode_with_pysstv(
    img: Image.Image,
    spec: SSTVModeSpec,
    output_path: Path,
    sample_rate: int,
    vox: bool,
) -> float:
    """Encode using the open-source dnet/pySSTV library (fallback/alternate backend)."""
    if not spec.pysstv_class:
        raise RuntimeError(f"Mod {spec.name} tidak tersedia dalam backend pySSTV.")
    import pysstv.color as pysstv_color  # type: ignore

    cls = getattr(pysstv_color, spec.pysstv_class, None)
    if cls is None:
        raise RuntimeError(f"Kelas pySSTV '{spec.pysstv_class}' tidak dijumpai.")

    # Match target width/height expected by pySSTV class (e.g. pySSTV MartinM2 uses width=160)
    target_w = getattr(cls, "WIDTH", spec.width)
    target_h = getattr(cls, "HEIGHT", spec.height)
    if img.size != (target_w, target_h):
        resample = getattr(Image, "Resampling", Image).LANCZOS
        img = img.resize((target_w, target_h), resample=resample)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sstv = cls(img, sample_rate, 16)
    sstv.vox_enabled = bool(vox)
    sstv.write_wav(str(output_path))

    with wave.open(str(output_path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def _validate_wav(wav_path: Path, expected_duration_sec: float) -> tuple[float, int]:
    """Sanity-check that the generated WAV is valid, non-empty, and matches expected duration."""
    if not wav_path.is_file():
        raise RuntimeError("Fail WAV tidak terhasil.")
    file_size = wav_path.stat().st_size
    if file_size < 4096:
        raise RuntimeError(f"Fail WAV terlalu kecil ({file_size} bait).")

    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nframes = wf.getnframes()
        if sr <= 0 or nframes <= 0:
            raise RuntimeError("Metadata WAV tidak sah.")
        duration = nframes / float(sr)
        # Check first 0.5s is not silent
        wf.rewind()
        head_bytes = wf.readframes(min(nframes, sr // 2))
        head_arr = np.frombuffer(head_bytes, dtype=np.int16)
        if head_arr.size == 0 or int(np.max(np.abs(head_arr))) < 500:
            raise RuntimeError("Isyarat audio WAV senyap / rosak.")

    if expected_duration_sec > 0 and duration < expected_duration_sec * 0.5:
        raise RuntimeError(f"Durasi WAV terlalu pendek ({duration:.1f}s vs ~{expected_duration_sec:.1f}s).")
    return duration, file_size


class SSTVEncoder:
    """High-level SSTV image-to-audio encoder with multi-engine & multi-mode fallback."""

    def __init__(self, options: EncodeOptions | None = None) -> None:
        self.options = options or EncodeOptions()

    def _build_attempt_plan(self, opts: EncodeOptions) -> list[tuple[SSTVModeSpec, str]]:
        requested_canonical = resolve_mode_name(opts.mode) or DEFAULT_MODE
        primary_spec = get_mode_spec(requested_canonical)

        req_engine = (opts.engine or "auto").strip().lower()
        if req_engine == "auto":
            engine_order = available_engines()
        elif req_engine in ("numpy", "native"):
            engine_order = ["numpy"] + (["pysstv"] if (opts.allow_fallback and is_pysstv_available()) else [])
        elif req_engine == "pysstv":
            engine_order = ["pysstv"] + (["numpy"] if opts.allow_fallback else [])
        else:
            engine_order = available_engines()

        mode_order: list[SSTVModeSpec] = [primary_spec]
        if opts.allow_fallback:
            for fb_name in FALLBACK_MODE_ORDER:
                if fb_name != primary_spec.name:
                    mode_order.append(get_mode_spec(fb_name))

        plan: list[tuple[SSTVModeSpec, str]] = []
        # First try all engines on the requested mode, then fallback modes
        for spec in mode_order:
            for eng in engine_order:
                if eng == "pysstv" and not spec.pysstv_class:
                    continue
                plan.append((spec, eng))
        return plan

    def encode_image_to_wav(
        self,
        image_path: str | Path,
        output_wav: str | Path,
        options: EncodeOptions | None = None,
    ) -> EncodeResult:
        opts = options or self.options
        requested_name = resolve_mode_name(opts.mode) or opts.mode
        out_path = Path(output_wav)
        plan = self._build_attempt_plan(opts)

        attempts: list[str] = []
        errors: list[str] = []
        started = time.perf_counter()

        for idx, (spec, eng) in enumerate(plan):
            label = f"{spec.name}@{eng}"
            attempts.append(label)
            try:
                img = prepare_sstv_image(
                    image_path,
                    target_width=spec.width,
                    target_height=spec.height,
                    fit_mode=opts.fit_mode,
                )
                if eng == "numpy":
                    _encode_with_numpy(
                        img=img,
                        spec=spec,
                        output_path=out_path,
                        sample_rate=opts.sample_rate,
                        vox=opts.vox,
                        amplitude=opts.amplitude,
                    )
                elif eng == "pysstv":
                    _encode_with_pysstv(
                        img=img,
                        spec=spec,
                        output_path=out_path,
                        sample_rate=opts.sample_rate,
                        vox=opts.vox,
                    )
                else:
                    raise RuntimeError(f"Enjin tidak dikenali: {eng}")

                duration_sec, file_size = _validate_wav(out_path, spec.approx_duration_sec)
                elapsed = time.perf_counter() - started
                fallback_used = idx > 0 or (spec.name != requested_name)
                fallback_reason = "; ".join(errors) if (fallback_used and errors) else ""

                return EncodeResult(
                    output_path=out_path,
                    mode=spec.name,
                    requested_mode=requested_name,
                    vis_code=spec.vis_code,
                    width=spec.width,
                    height=spec.height,
                    sample_rate=opts.sample_rate,
                    duration_sec=duration_sec,
                    engine=eng,
                    file_size_bytes=file_size,
                    encode_time_sec=elapsed,
                    fallback_used=fallback_used,
                    fallback_reason=fallback_reason,
                    attempts=attempts,
                )
            except Exception as exc:
                errors.append(f"{label}: {exc}")
                try:
                    out_path.unlink(missing_ok=True)
                except OSError:
                    pass
                if not opts.allow_fallback:
                    raise

        raise RuntimeError("Semua enjin & mod SSTV gagal menjana audio: " + " | ".join(errors))


def encode_image_to_wav(
    image_path: str | Path,
    output_wav: str | Path,
    mode: str = DEFAULT_MODE,
    engine: str = "auto",
    sample_rate: int = 44100,
    fit_mode: str = "pad",
    vox: bool = False,
) -> EncodeResult:
    """Convenience function to encode an image directly to an SSTV WAV file."""
    opts = EncodeOptions(
        mode=mode,
        engine=engine,
        sample_rate=sample_rate,
        fit_mode=fit_mode,
        vox=vox,
    )
    return SSTVEncoder(options=opts).encode_image_to_wav(image_path, output_wav)
