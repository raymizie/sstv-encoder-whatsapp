"""Shared command parsing & Malay reply formatting for SSTV Encoder bots."""

from __future__ import annotations

import shlex
from dataclasses import dataclass

from .. import __version__
from ..encoder import EncodeResult
from ..modes import DEFAULT_MODE, list_modes, resolve_mode_name

HELP_TEXT = (
    f"📺 *SSTV Encoder v{__version__}*\n"
    "Tukar gambar menjadi fail audio **SSTV HD (Slow-Scan Television)** berkualiti studio. "
    "Apabila audio ini dimainkan atau dibuka dalam aplikasi SSTV Decoder (Robot36, QSSTV, MMSSTV, RX-SSTV), "
    "gambar asal akan terhasil semula dengan tajam dan jelas!\n\n"
    "*Cara Guna:*\n"
    f"• *Reply* mana-mana gambar dengan `/tvencode` → Jana audio SSTV HD (lalai: `{DEFAULT_MODE}`, 640×496)\n"
    "• Atau hantar gambar bersama kapsyen `/tvencode`\n"
    "• Pilih mod: `/tvencode PD120` (HD), `/tvencode MartinM1` (RGB tulen), `/tvencode ScottieS1`, `/tvencode Robot36` (pantas)\n"
    "• Pilihan tambahan: `--wav` (WAV lossless sahaja), `--ogg` (voice note HD sahaja), `--pad` (kekalkan bingkai penuh tanpa potong), `--vox`\n"
    "• `/tvmodes` → Senarai semua mod SSTV (resolusi & durasi)\n"
    "• `/tvmode <mod>` → Tetapkan mod SSTV lalai untuk chat ini\n"
    "• `/help` → Papar panduan ini"
)


@dataclass
class TvEncodeCommand:
    mode: str = DEFAULT_MODE
    fit_mode: str = "crop"
    audio_format: str = "wav"  # "wav" (lossless) | "ogg" (192k CBR) | "mp3"
    vox: bool = False
    engine: str = "auto"
    requested_raw_mode: str | None = None


def format_modes_list(current_default: str = DEFAULT_MODE) -> str:
    lines = [
        "📺 *Senarai Mod SSTV Disokong*",
        f"_(Mod lalai semasa: `{current_default}`)_",
        "",
    ]
    for spec in list_modes():
        tag = " ⭐" if spec.name == current_default else ""
        lines.append(
            f"• `{spec.name}`{tag} — {spec.width}×{spec.height}, ~{spec.approx_duration_sec:.0f}s "
            f"(VIS `0x{spec.vis_code:02X}`)"
        )
    lines.extend(
        [
            "",
            "_Contoh: Reply gambar dengan `/tvencode PD120` atau `/tvencode MartinM1 --wav`._",
            "_Nota: Jika mod/enjin gagal, bot akan tukar ke mod/enjin sandaran secara automatik._",
        ]
    )
    return "\n".join(lines)


def format_encode_caption(result: EncodeResult, audio_label: str = "OGG Opus") -> str:
    lines = [
        "📺 *Audio SSTV Berjaya Dijana*",
        f"• *Mod:* `{result.mode}` (VIS `0x{result.vis_code:02X}`)",
        f"• *Resolusi:* {result.width}×{result.height} | *Durasi:* {result.duration_sec:.1f}s",
        f"• *Format:* {audio_label} | *Enjin:* `{result.engine}` ({result.encode_time_sec:.2f}s)",
    ]
    if result.fallback_used:
        lines.append(
            f"• *Auto-Tukar Mod/Enjin:* `{result.requested_mode}` → `{result.mode}`"
        )
    lines.append(
        "_Mainkan audio ini ke aplikasi SSTV Decoder (cth: Robot36, QSSTV, MMSSTV) untuk melihat gambar._"
    )
    return "\n".join(lines)


def parse_tvencode_args(raw_args: str, default_mode: str = DEFAULT_MODE) -> TvEncodeCommand:
    """Parse `/tvencode [mode] [--mode M] [--wav|--mp3|--ogg] [--crop|--stretch|--pad] [--vox]`."""
    tokens: list[str] = []
    if raw_args and raw_args.strip():
        try:
            tokens = shlex.split(raw_args)
        except ValueError:
            tokens = raw_args.split()

    mode = default_mode
    fit_mode = "crop"
    audio_format = "wav"
    vox = False
    engine = "auto"
    requested_raw_mode: str | None = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        if low in ("--mode", "-m") and i + 1 < len(tokens):
            requested_raw_mode = tokens[i + 1]
            resolved = resolve_mode_name(requested_raw_mode)
            mode = resolved or requested_raw_mode
            i += 2
            continue
        if low in ("--engine", "-e") and i + 1 < len(tokens):
            eng = tokens[i + 1].lower()
            if eng in ("auto", "numpy", "pysstv"):
                engine = eng
            i += 2
            continue
        if low in ("--fit",) and i + 1 < len(tokens):
            fval = tokens[i + 1].lower()
            if fval in ("pad", "crop", "stretch"):
                fit_mode = fval
            i += 2
            continue
        if low in ("--wav", "wav"):
            audio_format = "wav"
            i += 1
            continue
        if low in ("--mp3", "mp3"):
            audio_format = "mp3"
            i += 1
            continue
        if low in ("--ogg", "ogg", "--ptt"):
            audio_format = "ogg"
            i += 1
            continue
        if low in ("--crop", "crop"):
            fit_mode = "crop"
            i += 1
            continue
        if low in ("--stretch", "stretch"):
            fit_mode = "stretch"
            i += 1
            continue
        if low in ("--pad", "pad"):
            fit_mode = "pad"
            i += 1
            continue
        if low in ("--vox", "vox"):
            vox = True
            i += 1
            continue

        # Positional mode name / alias
        resolved = resolve_mode_name(tok)
        if resolved:
            mode = resolved
            requested_raw_mode = resolved
        elif not tok.startswith("-") and requested_raw_mode is None:
            requested_raw_mode = tok
            mode = tok
        i += 1

    return TvEncodeCommand(
        mode=mode,
        fit_mode=fit_mode,
        audio_format=audio_format,
        vox=vox,
        engine=engine,
        requested_raw_mode=requested_raw_mode,
    )


def handle_text_command(
    message_text: str,
    default_mode: str = DEFAULT_MODE,
) -> tuple[str, str | TvEncodeCommand]:
    """Classify a text command.

    Returns (action, payload):
    - ("tvencode", TvEncodeCommand)
    - ("set_mode", canonical_mode_name)
    - ("reply", text_reply)
    """
    text = (message_text or "").strip()
    if not text:
        return "reply", HELP_TEXT

    parts = text.split(None, 1)
    cmd_word = parts[0].lower()
    if "@" in cmd_word and cmd_word.startswith("/"):
        cmd_word = cmd_word.split("@", 1)[0]
    rest = parts[1].strip() if len(parts) > 1 else ""

    if cmd_word in ("/start", "/help", "/tvhelp", "!help", "help", "bantuan", "menu"):
        return "reply", HELP_TEXT

    if cmd_word in ("/tvmodes", "!tvmodes", "/modes", "!modes"):
        return "reply", format_modes_list(default_mode)

    if cmd_word in ("/tvmode", "!tvmode", "/mode", "!mode"):
        if not rest:
            return (
                "reply",
                f"📺 Mod SSTV lalai semasa: `{default_mode}`\n"
                "Contoh tukar mod: `/tvmode MartinM1` atau `/tvmode PD120`\n"
                "Taip `/tvmodes` untuk senarai penuh.",
            )
        resolved = resolve_mode_name(rest)
        if not resolved:
            return (
                "reply",
                f"⚠️ Mod SSTV `{rest}` tidak dikenali.\n"
                "Taip `/tvmodes` untuk lihat semua mod yang disokong.",
            )
        return "set_mode", resolved

    if cmd_word in ("/tvencode", "!tvencode", "/sstv", "!sstv", "/encode", "!encode"):
        return "tvencode", parse_tvencode_args(rest, default_mode=default_mode)

    return (
        "reply",
        "📺 *Reply* mana-mana gambar dengan `/tvencode` (atau hantar gambar dengan kapsyen `/tvencode`) "
        "untuk menjana audio SSTV.\nTaip `/help` untuk panduan.",
    )
