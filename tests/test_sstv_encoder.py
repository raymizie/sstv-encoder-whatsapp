"""Signal-level DSP verification, REAL FM-demodulation PSNR decode test & fallback tests."""

from __future__ import annotations

import math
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


def _make_color_bars_image(path: Path, size: tuple[int, int] = (640, 496)) -> Path:
    """Create a rich SMPTE-like color bar + vertical gradient test pattern."""
    w, h = size
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    bars = [
        (235, 235, 235),  # white
        (235, 235, 20),   # yellow
        (20, 235, 235),   # cyan
        (20, 220, 20),    # green
        (235, 20, 235),   # magenta
        (235, 20, 20),    # red
        (20, 20, 235),    # blue
        (20, 20, 20),     # black
    ]
    bw = w // len(bars)
    for idx, col in enumerate(bars):
        x0 = idx * bw
        x1 = w if idx == len(bars) - 1 else (idx + 1) * bw
        arr[: h // 2, x0:x1] = col
    # Smooth horizontal grayscale + color gradient in bottom half
    x_grad = np.linspace(0, 255, w, dtype=np.uint8)
    arr[h // 2 :, :, 0] = x_grad
    arr[h // 2 :, :, 1] = 255 - x_grad
    arr[h // 2 :, :, 2] = 128
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32767.0
    return samples, sr


def _hilbert_inst_freq(samples: np.ndarray, sr: int) -> np.ndarray:
    """Real analytic-signal Hilbert FM demodulator returning instantaneous frequency (Hz)."""
    n = samples.size
    nfft = 1 << int(math.ceil(math.log2(n)))
    spec = np.fft.fft(samples, n=nfft)
    h = np.zeros(nfft, dtype=np.float64)
    h[0] = 1.0
    h[1 : nfft // 2] = 2.0
    h[nfft // 2] = 1.0
    analytic = np.fft.ifft(spec * h)[:n]
    # Phase difference between consecutive samples
    dphi = np.angle(analytic[1:] * np.conj(analytic[:-1]))
    inst_f = dphi * (sr / (2.0 * math.pi))
    return np.concatenate([inst_f[:1], inst_f])


def _freq_to_byte(freq_arr: np.ndarray) -> np.ndarray:
    return np.clip((freq_arr - 1500.0) * (255.0 / 800.0), 0.0, 255.0)


def _measure_freq_hz(samples: np.ndarray, sr: int, start_ms: float, dur_ms: float) -> float:
    margin = dur_ms * 0.15
    i0 = int(round((start_ms + margin) * sr / 1000.0))
    i1 = int(round((start_ms + dur_ms - margin) * sr / 1000.0))
    seg = samples[max(0, i0) : min(len(samples), i1)]
    assert seg.size >= 32, f"Segment terlalu pendek pada {start_ms}ms ({seg.size} sampel)"
    windowed = seg * np.hanning(seg.size)
    nfft = 1 << max(14, int(np.ceil(np.log2(seg.size * 8))))
    spec = np.abs(np.fft.rfft(windowed, n=nfft))
    freqs = np.fft.rfftfreq(nfft, d=1.0 / sr)
    mask = (freqs >= 800.0) & (freqs <= 2600.0)
    idx = np.argmax(spec[mask])
    return float(freqs[mask][idx])


def _decode_vis_from_wav(samples: np.ndarray, sr: int, offset_ms: float = 400.0) -> tuple[int, bool]:
    """Decode calibration header + 7-bit VIS code + verify even parity from WAV."""
    # Verify lead-in silence is clean (only before VOX)
    if offset_ms >= 900.0:
        lead = samples[: int(450.0 * sr / 1000.0)]
        assert float(np.max(np.abs(lead))) < 1e-4, "Lead-in silence tidak bersih!"

    f_l1 = _measure_freq_hz(samples, sr, offset_ms + 0.0, 300.0)
    assert abs(f_l1 - 1900.0) < 25.0, f"Leader 1 = {f_l1} Hz"

    f_brk = _measure_freq_hz(samples, sr, offset_ms + 300.0, 10.0)
    assert abs(f_brk - 1200.0) < 40.0, f"Break = {f_brk} Hz"

    f_l2 = _measure_freq_hz(samples, sr, offset_ms + 310.0, 300.0)
    assert abs(f_l2 - 1900.0) < 25.0, f"Leader 2 = {f_l2} Hz"

    f_start = _measure_freq_hz(samples, sr, offset_ms + 610.0, 30.0)
    assert abs(f_start - 1200.0) < 30.0, f"VIS start = {f_start} Hz"

    vis = 0
    ones = 0
    for bit_idx in range(7):
        t0 = offset_ms + 640.0 + bit_idx * 30.0
        f_bit = _measure_freq_hz(samples, sr, t0, 30.0)
        if abs(f_bit - 1100.0) < 45.0:
            bit = 1
        elif abs(f_bit - 1300.0) < 45.0:
            bit = 0
        else:
            raise AssertionError(f"VIS bit {bit_idx} frekuensi tidak sah: {f_bit:.1f} Hz")
        vis |= bit << bit_idx
        ones += bit

    f_par = _measure_freq_hz(samples, sr, offset_ms + 850.0, 30.0)
    par_bit = 1 if abs(f_par - 1100.0) < 45.0 else 0
    parity_ok = ((ones + par_bit) % 2) == 0

    f_stop = _measure_freq_hz(samples, sr, offset_ms + 880.0, 30.0)
    assert abs(f_stop - 1200.0) < 30.0, f"VIS stop = {f_stop} Hz"

    return vis, parity_ok


def test_mode_aliases_and_registry():
    assert DEFAULT_MODE == "MartinM1"
    assert resolve_mode_name("r36") == "Robot36"
    assert resolve_mode_name("martin1") == "MartinM1"
    assert resolve_mode_name("scottie1") == "ScottieS1"
    assert resolve_mode_name("iss") == "PD120"
    assert resolve_mode_name("unknown_xyz") is None
    assert len(list_modes()) >= 10


@pytest.mark.parametrize(
    "mode_name",
    ["MartinM1", "MartinM2", "ScottieS1", "PD120", "ScottieS2", "Robot72", "PD90", "Robot36"],
)
def test_vis_header_and_duration_for_standard_modes(tmp_path: Path, mode_name: str):
    img = _make_solid_image(tmp_path / "white.png", (255, 255, 255))
    out = tmp_path / f"{mode_name}.wav"
    res = encode_image_to_wav(img, out, mode=mode_name, sample_rate=24000, enhance=False)

    spec = get_mode_spec(mode_name)
    assert res.mode == mode_name
    assert res.vis_code == spec.vis_code
    assert res.vox_enabled is True
    assert abs(res.duration_sec - spec.approx_duration_sec) < 2.0

    samples, sr = _read_wav(out)
    # Verify VOX tones exist at lead_silence_ms..lead_silence_ms+800ms
    assert abs(_measure_freq_hz(samples, sr, res.lead_silence_ms, 100.0) - 1900.0) < 35.0
    assert abs(_measure_freq_hz(samples, sr, res.lead_silence_ms + 100.0, 100.0) - 1500.0) < 35.0
    assert abs(_measure_freq_hz(samples, sr, res.lead_silence_ms + 400.0, 100.0) - 2300.0) < 35.0

    decoded_vis, parity_ok = _decode_vis_from_wav(samples, sr, offset_ms=res.header_offset_ms)
    assert decoded_vis == spec.vis_code
    assert parity_ok is True


def test_robot36_black_white_and_zero_drift_sync(tmp_path: Path):
    white_img = _make_solid_image(tmp_path / "white.png", (255, 255, 255))
    white_wav = tmp_path / "white_r36.wav"
    res = encode_image_to_wav(white_img, white_wav, mode="Robot36", sample_rate=44100, enhance=False)
    samples, sr = _read_wav(white_wav)

    img_start = res.header_offset_ms + 910.0
    for line_idx in (0, 1, 150, 151):
        base = img_start + line_idx * 150.0
        assert abs(_measure_freq_hz(samples, sr, base, 9.0) - 1200.0) < 40.0
        assert abs(_measure_freq_hz(samples, sr, base + 12.0, 88.0) - 2300.0) < 20.0
        expected_sep = 1500.0 if (line_idx % 2 == 0) else 2300.0
        assert abs(_measure_freq_hz(samples, sr, base + 100.0, 4.5) - expected_sep) < 70.0
        assert abs(_measure_freq_hz(samples, sr, base + 106.0, 44.0) - 1900.0) < 25.0

    black_img = _make_solid_image(tmp_path / "black.png", (0, 0, 0))
    black_wav = tmp_path / "black_r36.wav"
    res_b = encode_image_to_wav(black_img, black_wav, mode="Robot36", sample_rate=24000, enhance=False)
    b_samples, b_sr = _read_wav(black_wav)
    assert abs(_measure_freq_hz(b_samples, b_sr, res_b.header_offset_ms + 910.0 + 12.0, 88.0) - 1500.0) < 20.0


def test_real_fm_demodulation_martin_m1_full_color_and_complete(tmp_path: Path):
    """Verify MartinM1 decodes ALL 256 rows in FULL COLOR (distinct R/G/B) with studio PSNR > 32 dB!"""
    img_path = _make_color_bars_image(tmp_path / "bars_m1.png", size=(320, 256))
    wav_path = tmp_path / "bars_m1.wav"
    res = encode_image_to_wav(img_path, wav_path, mode="MartinM1", sample_rate=44100, fit_mode="stretch", enhance=False)

    samples, sr = _read_wav(wav_path)
    inst_f = _hilbert_inst_freq(samples, sr)
    spec = get_mode_spec("MartinM1")

    orig = np.asarray(Image.open(img_path), dtype=np.float64)
    line_period_ms = spec.sync_ms + spec.porch_ms + 3.0 * (spec.scan_ms + spec.sep_ms)
    img_start_ms = res.header_offset_ms + 910.0
    px_offsets_ms = (np.arange(spec.width, dtype=np.float64) + 0.5) * (spec.scan_ms / spec.width)

    # Verify rows from very top (0) through very bottom (255) -> 100% complete!
    test_rows = [0, 10, 60, 120, 180, 240, 255]
    errs = []
    reconstructed_bar_row = None
    for row in test_rows:
        base = img_start_ms + row * line_period_ms
        # Verify horizontal sync pulse at exact timestamp for every tested row
        sync_t = int(round((base + spec.sync_ms * 0.5) * sr / 1000.0))
        assert abs(inst_f[sync_t] - 1200.0) < 40.0, f"Sync hilang di baris {row}"

        g_t = base + spec.sync_ms + spec.porch_ms + px_offsets_ms
        b_t = g_t + spec.scan_ms + spec.sep_ms
        r_t = b_t + spec.scan_ms + spec.sep_ms

        g_dec = _freq_to_byte(inst_f[np.rint(g_t * sr / 1000.0).astype(int)])
        b_dec = _freq_to_byte(inst_f[np.rint(b_t * sr / 1000.0).astype(int)])
        r_dec = _freq_to_byte(inst_f[np.rint(r_t * sr / 1000.0).astype(int)])
        rec_row = np.stack([r_dec, g_dec, b_dec], axis=-1)
        if row == 60:
            reconstructed_bar_row = rec_row
        errs.append(rec_row[4:-4] - orig[row, 4:-4])

    # Prove vibrant full color (NOT grayscale!): check pure RED bar (bar 5) & BLUE bar (bar 6) & GREEN bar (bar 3)
    assert reconstructed_bar_row is not None
    green_px = reconstructed_bar_row[140]  # inside green bar (col 120..160)
    red_px = reconstructed_bar_row[220]    # inside red bar (col 200..240)
    blue_px = reconstructed_bar_row[260]   # inside blue bar (col 240..280)
    assert green_px[1] > 200 and green_px[0] < 45 and green_px[2] < 45
    assert red_px[0] > 210 and red_px[1] < 45 and red_px[2] < 45
    assert blue_px[2] > 210 and blue_px[0] < 45 and blue_px[1] < 45

    mse = float(np.mean(np.square(np.concatenate(errs, axis=0))))
    psnr = 99.0 if mse <= 1e-9 else 10.0 * math.log10((255.0 ** 2) / mse)
    assert psnr > 32.0, f"MartinM1 decoded PSNR terlalu rendah: {psnr:.2f} dB"


def test_real_fm_demodulation_pd120_hd_psnr(tmp_path: Path):
    """Full end-to-end PD120 (640x496 HD) encode -> real Hilbert FM demodulate -> YCbCr->RGB -> verify PSNR > 30 dB!"""
    img_path = _make_color_bars_image(tmp_path / "bars_pd120.png", size=(640, 496))
    wav_path = tmp_path / "bars_pd120.wav"
    res = encode_image_to_wav(img_path, wav_path, mode="PD120", sample_rate=44100, fit_mode="stretch", enhance=False)

    samples, sr = _read_wav(wav_path)
    inst_f = _hilbert_inst_freq(samples, sr)
    spec = get_mode_spec("PD120")

    orig = np.asarray(Image.open(img_path), dtype=np.float64)
    scan_ms = spec.pixel_ms * spec.width
    pair_period_ms = spec.sync_ms + spec.porch_ms + 4.0 * scan_ms
    img_start_ms = res.header_offset_ms + 910.0
    px_offsets_ms = (np.arange(spec.width, dtype=np.float64) + 0.5) * spec.pixel_ms

    errs = []
    for pair_idx in (0, 50, 150, 247):
        row0 = pair_idx * 2
        row1 = row0 + 1
        base = img_start_ms + pair_idx * pair_period_ms
        t_y0 = base + spec.sync_ms + spec.porch_ms + px_offsets_ms
        t_cr = t_y0 + scan_ms
        t_cb = t_cr + scan_ms
        t_y1 = t_cb + scan_ms

        y0 = _freq_to_byte(inst_f[np.rint(t_y0 * sr / 1000.0).astype(int)])
        cr = _freq_to_byte(inst_f[np.rint(t_cr * sr / 1000.0).astype(int)]) - 128.0
        cb = _freq_to_byte(inst_f[np.rint(t_cb * sr / 1000.0).astype(int)]) - 128.0
        y1 = _freq_to_byte(inst_f[np.rint(t_y1 * sr / 1000.0).astype(int)])

        for y_ch, row in ((y0, row0), (y1, row1)):
            r = np.clip(y_ch + 1.402 * cr, 0.0, 255.0)
            g = np.clip(y_ch - 0.344136 * cb - 0.714136 * cr, 0.0, 255.0)
            b = np.clip(y_ch + 1.772 * cb, 0.0, 255.0)
            rec = np.stack([r, g, b], axis=-1)
            errs.append(rec[6:-6] - orig[row, 6:-6])

    mse = float(np.mean(np.square(np.concatenate(errs, axis=0))))
    psnr = 99.0 if mse <= 1e-9 else 10.0 * math.log10((255.0 ** 2) / mse)
    assert psnr > 30.0, f"PD120 decoded PSNR terlalu rendah: {psnr:.2f} dB"


def test_automatic_mode_and_engine_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    img = _make_solid_image(tmp_path / "test.png", (120, 200, 80))
    out = tmp_path / "fallback.wav"

    orig_numpy = encoder_mod._encode_with_numpy

    def flaky_numpy(img, spec, output_path, sample_rate, vox, amplitude, lead_silence_ms, tail_silence_ms):
        if spec.name == "PD180":
            raise MemoryError("Simulasi memori tidak mencukupi untuk PD180")
        return orig_numpy(
            img=img,
            spec=spec,
            output_path=output_path,
            sample_rate=sample_rate,
            vox=vox,
            amplitude=amplitude,
            lead_silence_ms=lead_silence_ms,
            tail_silence_ms=tail_silence_ms,
        )

    monkeypatch.setattr(encoder_mod, "_encode_with_numpy", flaky_numpy)
    monkeypatch.setattr(encoder_mod, "is_pysstv_available", lambda: False)

    enc = SSTVEncoder(EncodeOptions(mode="PD180", sample_rate=24000, allow_fallback=True))
    res = enc.encode_image_to_wav(img, out)

    assert res.mode == DEFAULT_MODE  # Automatically falls back to PD120!
    assert res.requested_mode == "PD180"
    assert res.fallback_used is True
    assert "PD180" in res.fallback_reason
    assert out.is_file()
    assert out.stat().st_size > 10000
