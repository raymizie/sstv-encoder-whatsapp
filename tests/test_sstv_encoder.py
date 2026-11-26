"""Signal-level DSP verification & fallback tests for SSTV Encoder."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from sstv_encoder import (
    DEFAULT_MODE,
    EncodeOptions,
    SSTVEncoder,
    encode_image_to_wav,
    get_mode_spec,
    list_modes,
    resolve_mode_name,
)
from sstv_encoder import encoder as encoder_mod


def _make_solid_image(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (320, 240)) -> Path:
    img = Image.new("RGB", size, color)
    img.save(path, format="PNG")
    return path


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32767.0
    return samples, sr


def _measure_freq_hz(samples: np.ndarray, sr: int, start_ms: float, dur_ms: float) -> float:
    """Measure dominant tone frequency (Hz) inside [start_ms, start_ms + dur_ms] via zero-padded FFT."""
    # Trim 15% from each edge to avoid transition smearing
    margin = dur_ms * 0.15
    i0 = int(round((start_ms + margin) * sr / 1000.0))
    i1 = int(round((start_ms + dur_ms - margin) * sr / 1000.0))
    seg = samples[max(0, i0) : min(len(samples), i1)]
    assert seg.size >= 32, f"Segment terlalu pendek pada {start_ms}ms ({seg.size} sampel)"
    windowed = seg * np.hanning(seg.size)
    nfft = 1 << max(14, int(np.ceil(np.log2(seg.size * 8))))
    spec = np.abs(np.fft.rfft(windowed, n=nfft))
    freqs = np.fft.rfftfreq(nfft, d=1.0 / sr)
    # Focus on SSTV band (800..2600 Hz)
    mask = (freqs >= 800.0) & (freqs <= 2600.0)
    idx = np.argmax(spec[mask])
    return float(freqs[mask][idx])


def _decode_vis_from_wav(samples: np.ndarray, sr: int) -> tuple[int, bool]:
    """Decode calibration header + 7-bit VIS code + verify even parity from WAV."""
    # Leader 1 (0..300ms): 1900 Hz
    f_l1 = _measure_freq_hz(samples, sr, 0.0, 300.0)
    assert abs(f_l1 - 1900.0) < 25.0, f"Leader 1 = {f_l1} Hz"

    # Break (300..310ms): 1200 Hz
    f_brk = _measure_freq_hz(samples, sr, 300.0, 10.0)
    assert abs(f_brk - 1200.0) < 40.0, f"Break = {f_brk} Hz"

    # Leader 2 (310..610ms): 1900 Hz
    f_l2 = _measure_freq_hz(samples, sr, 310.0, 300.0)
    assert abs(f_l2 - 1900.0) < 25.0, f"Leader 2 = {f_l2} Hz"

    # VIS start bit (610..640ms): 1200 Hz
    f_start = _measure_freq_hz(samples, sr, 610.0, 30.0)
    assert abs(f_start - 1200.0) < 30.0, f"VIS start = {f_start} Hz"

    # 7 data bits LSB-first + 1 even parity bit (640..880ms)
    vis = 0
    ones = 0
    for bit_idx in range(7):
        t0 = 640.0 + bit_idx * 30.0
        f_bit = _measure_freq_hz(samples, sr, t0, 30.0)
        if abs(f_bit - 1100.0) < 45.0:
            bit = 1
        elif abs(f_bit - 1300.0) < 45.0:
            bit = 0
        else:
            raise AssertionError(f"VIS bit {bit_idx} frekuensi tidak sah: {f_bit:.1f} Hz")
        vis |= bit << bit_idx
        ones += bit

    # Even parity bit (850..880ms)
    f_par = _measure_freq_hz(samples, sr, 850.0, 30.0)
    par_bit = 1 if abs(f_par - 1100.0) < 45.0 else 0
    parity_ok = ((ones + par_bit) % 2) == 0

    # VIS stop bit (880..910ms): 1200 Hz
    f_stop = _measure_freq_hz(samples, sr, 880.0, 30.0)
    assert abs(f_stop - 1200.0) < 30.0, f"VIS stop = {f_stop} Hz"

    return vis, parity_ok


def test_mode_aliases_and_registry():
    assert resolve_mode_name("r36") == "Robot36"
    assert resolve_mode_name("martin1") == "MartinM1"
    assert resolve_mode_name("scottie1") == "ScottieS1"
    assert resolve_mode_name("iss") == "PD120"
    assert resolve_mode_name("unknown_xyz") is None
    assert len(list_modes()) >= 10


@pytest.mark.parametrize(
    "mode_name",
    ["Robot36", "MartinM2", "ScottieS2", "Robot72", "PD90", "ScottieS1", "MartinM1", "PD120"],
)
def test_vis_header_and_duration_for_standard_modes(tmp_path: Path, mode_name: str):
    img = _make_solid_image(tmp_path / "white.png", (255, 255, 255))
    out = tmp_path / f"{mode_name}.wav"
    res = encode_image_to_wav(img, out, mode=mode_name, sample_rate=22050)

    spec = get_mode_spec(mode_name)
    assert res.mode == mode_name
    assert res.vis_code == spec.vis_code
    assert abs(res.duration_sec - spec.approx_duration_sec) < 1.5

    samples, sr = _read_wav(out)
    decoded_vis, parity_ok = _decode_vis_from_wav(samples, sr)
    assert decoded_vis == spec.vis_code
    assert parity_ok is True


def test_robot36_black_white_and_zero_drift_sync(tmp_path: Path):
    # Pure white image -> Y=255 -> 2300 Hz, Cr=128 -> 1900 Hz, Cb=128 -> 1900 Hz
    white_img = _make_solid_image(tmp_path / "white.png", (255, 255, 255))
    white_wav = tmp_path / "white_r36.wav"
    encode_image_to_wav(white_img, white_wav, mode="Robot36", sample_rate=44100)
    samples, sr = _read_wav(white_wav)

    # Line 0 starts at 910.0 ms; line period = 150.0 ms
    # Check Line 0 AND Line 150 (22.5s later!) to prove zero cumulative timing drift
    for line_idx in (0, 1, 150, 151):
        base = 910.0 + line_idx * 150.0
        assert abs(_measure_freq_hz(samples, sr, base, 9.0) - 1200.0) < 40.0  # Sync
        assert abs(_measure_freq_hz(samples, sr, base + 12.0, 88.0) - 2300.0) < 20.0  # White Y
        expected_sep = 1500.0 if (line_idx % 2 == 0) else 2300.0
        assert abs(_measure_freq_hz(samples, sr, base + 100.0, 4.5) - expected_sep) < 70.0  # Even/Odd sep
        assert abs(_measure_freq_hz(samples, sr, base + 106.0, 44.0) - 1900.0) < 25.0  # Neutral chroma

    # Pure black image -> Y=0 -> 1500 Hz
    black_img = _make_solid_image(tmp_path / "black.png", (0, 0, 0))
    black_wav = tmp_path / "black_r36.wav"
    encode_image_to_wav(black_img, black_wav, mode="Robot36", sample_rate=22050)
    b_samples, b_sr = _read_wav(black_wav)
    assert abs(_measure_freq_hz(b_samples, b_sr, 910.0 + 12.0, 88.0) - 1500.0) < 20.0


def test_martin_m1_rgb_channel_order(tmp_path: Path):
    # Pure GREEN (0, 255, 0) -> Green channel = 2300 Hz, Blue = 1500 Hz, Red = 1500 Hz
    green_img = _make_solid_image(tmp_path / "green.png", (0, 255, 0), size=(320, 256))
    wav = tmp_path / "green_m1.wav"
    encode_image_to_wav(green_img, wav, mode="MartinM1", sample_rate=22050)
    samples, sr = _read_wav(wav)

    # Line 0 starts at 910 ms: Sync(4.862) + Porch(0.572) + G(146.432) + Sep(0.572) + B(146.432) + Sep(0.572) + R(146.432)
    base = 910.0
    g_start = base + 4.862 + 0.572
    b_start = g_start + 146.432 + 0.572
    r_start = b_start + 146.432 + 0.572
    assert abs(_measure_freq_hz(samples, sr, g_start, 146.432) - 2300.0) < 20.0
    assert abs(_measure_freq_hz(samples, sr, b_start, 146.432) - 1500.0) < 20.0
    assert abs(_measure_freq_hz(samples, sr, r_start, 146.432) - 1500.0) < 20.0


def test_automatic_mode_and_engine_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    img = _make_solid_image(tmp_path / "test.png", (120, 200, 80))
    out = tmp_path / "fallback.wav"

    # Simulate PD120 failing on the first attempt -> encoder must automatically fall back to Robot36!
    orig_numpy = encoder_mod._encode_with_numpy

    def flaky_numpy(img, spec, output_path, sample_rate, vox, amplitude):
        if spec.name == "PD120":
            raise MemoryError("Simulasi memori tidak mencukupi untuk PD120")
        return orig_numpy(img, spec, output_path, sample_rate, vox, amplitude)

    monkeypatch.setattr(encoder_mod, "_encode_with_numpy", flaky_numpy)
    # Also disable pysstv so fallback must switch SSTV mode
    monkeypatch.setattr(encoder_mod, "is_pysstv_available", lambda: False)

    enc = SSTVEncoder(EncodeOptions(mode="PD120", sample_rate=22050, allow_fallback=True))
    res = enc.encode_image_to_wav(img, out)

    assert res.mode == DEFAULT_MODE  # Switched automatically to Robot36!
    assert res.requested_mode == "PD120"
    assert res.fallback_used is True
    assert "PD120" in res.fallback_reason
    assert out.is_file()
    assert out.stat().st_size > 10000
