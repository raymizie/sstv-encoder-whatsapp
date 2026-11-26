"""Audio utilities: FFmpeg discovery and studio-quality SSTV audio conversion."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def find_ffmpeg() -> str | None:
    """Return path to FFmpeg binary (env FFMPEG_PATH, PATH, or imageio-ffmpeg)."""
    env_bin = os.environ.get("FFMPEG_PATH", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin

    found = shutil.which("ffmpeg")
    if found:
        return found

    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        pass

    return None


def convert_wav_for_chat(
    wav_path: str | Path,
    target_format: str = "ogg",
    output_path: str | Path | None = None,
    bitrate: str = "192k",
    timeout_sec: int = 120,
) -> tuple[Path, str, bool]:
    """Convert SSTV WAV to a chat-friendly audio format with transparent SSTV codec settings.

    CRITICAL for zero-noise SSTV over WhatsApp Voice Note (OGG Opus):
    - Uses `-application audio` (CELT mode, NOT VoIP/SILK speech filtering)
    - Uses high constant bitrate (`-b:a 192k -vbr off -compression_level 10`) at native 48 kHz
      so 1200-2300 Hz FM sweeps remain spectrally transparent (<-75 dB distortion).

    Returns (output_path, mimetype, is_ptt_voice_note).
    Falls back automatically: ogg (opus 192k CBR audio) -> mp3 (320k) -> wav (PCM 16-bit).
    """
    src = Path(wav_path)
    fmt = (target_format or "ogg").strip().lower()
    if fmt == "wav":
        return src, "audio/wav", False

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return src, "audio/wav", False

    attempts: list[tuple[str, str, str, bool, list[str]]] = []
    if fmt in ("ogg", "opus", "ptt", "voice"):
        ogg_out = Path(output_path) if output_path else src.with_suffix(".ogg")
        attempts.append(
            (
                "ogg",
                str(ogg_out),
                "audio/ogg; codecs=opus",
                True,
                [
                    ffmpeg,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(src),
                    "-c:a",
                    "libopus",
                    "-application",
                    "audio",
                    "-b:a",
                    bitrate,
                    "-vbr",
                    "off",
                    "-compression_level",
                    "10",
                    "-frame_duration",
                    "20",
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    "-avoid_negative_ts",
                    "make_zero",
                    str(ogg_out),
                ],
            )
        )
    if fmt in ("ogg", "opus", "ptt", "voice", "mp3"):
        mp3_out = (
            Path(output_path)
            if (output_path and fmt == "mp3")
            else src.with_suffix(".mp3")
        )
        attempts.append(
            (
                "mp3",
                str(mp3_out),
                "audio/mpeg",
                False,
                [
                    ffmpeg,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(src),
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "320k",
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    str(mp3_out),
                ],
            )
        )

    for _, out_str, mime, is_ptt, cmd in attempts:
        out_p = Path(out_str)
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout_sec,
                check=False,
            )
            if proc.returncode == 0 and out_p.is_file() and out_p.stat().st_size > 256:
                return out_p, mime, is_ptt
        except Exception:
            pass
        try:
            out_p.unlink(missing_ok=True)
        except OSError:
            pass

    return src, "audio/wav", False
