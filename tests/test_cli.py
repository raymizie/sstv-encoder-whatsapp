"""Tests for SSTV Encoder CLI (`sstv_cli.py`)."""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from sstv_encoder.cli import main


def _create_test_png(path: Path) -> Path:
    img = Image.new("RGB", (200, 150), (40, 140, 220))
    img.save(path, format="PNG")
    return path


def test_cli_modes_and_doctor(capsys):
    assert main(["modes", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    names = [m["name"] for m in data]
    assert "Robot36" in names
    assert "MartinM1" in names
    assert "PD120" in names

    assert main(["doctor"]) == 0
    doc_out = capsys.readouterr().out
    assert "SSTV Encoder" in doc_out
    assert "numpy" in doc_out


def test_cli_encode_wav_and_unknown_mode_fallback(tmp_path: Path, capsys):
    img = _create_test_png(tmp_path / "photo.png")
    out_wav = tmp_path / "out.wav"

    rc = main(["encode", str(img), "-o", str(out_wav), "--mode", "Robot36", "--sample-rate", "22050", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "Robot36"
    assert payload["vis_hex"] == "0x08"
    assert payload["fallback_used"] is False
    assert out_wav.is_file()

    # Unknown mode automatically falls back to default (MartinM1)
    out_fb = tmp_path / "fb.wav"
    rc_fb = main(["encode", str(img), "-o", str(out_fb), "--mode", "NonExistentMode99", "--sample-rate", "24000", "--json"])
    assert rc_fb == 0
    fb_payload = json.loads(capsys.readouterr().out)
    assert fb_payload["mode"] == "MartinM1"
    assert fb_payload["fallback_used"] is True
    assert out_fb.is_file()
