"""Command-Line Interface (CLI) for SSTV Encoder."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .audio_io import convert_wav_for_chat, find_ffmpeg
from .encoder import EncodeOptions, SSTVEncoder, available_engines
from .modes import DEFAULT_MODE, list_modes, resolve_mode_name

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    _HAS_RICH = True
except Exception:
    _HAS_RICH = False


def _get_console() -> "Console | None":
    return Console() if _HAS_RICH else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sstv-encoder",
        description="SSTV Encoder — Tukar gambar kepada audio SSTV (Slow-Scan Television).",
    )
    parser.add_argument("--version", action="version", version=f"SSTV Encoder {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # encode
    p_enc = sub.add_parser("encode", help="Jana fail audio SSTV (.wav/.ogg/.mp3) daripada gambar")
    p_enc.add_argument("image", help="Laluan ke fail gambar (JPG/PNG/WEBP/BMP/GIF)")
    p_enc.add_argument("-o", "--output", default="sstv_output.wav", help="Fail output (default: sstv_output.wav)")
    p_enc.add_argument(
        "-m",
        "--mode",
        default=DEFAULT_MODE,
        help=f"Mod SSTV (cth: Robot36, MartinM1, MartinM2, ScottieS1, PD120; default: {DEFAULT_MODE})",
    )
    p_enc.add_argument(
        "--engine",
        default="auto",
        choices=("auto", "numpy", "pysstv"),
        help="Enjin encoder SSTV (default: auto dengan fallback automatik)",
    )
    p_enc.add_argument(
        "--fit",
        default="pad",
        choices=("pad", "crop", "stretch"),
        help="Cara muatkan nisbah aspek gambar: pad (gambar lengkap tanpa potong), crop, stretch (default: pad)",
    )
    p_enc.add_argument("--sample-rate", type=int, default=44100, help="Kadar sampel Hz (default: 44100)")
    p_enc.add_argument("--vox", action="store_true", default=True, help="Sertakan nada VOX di permulaan (default: aktif)")
    p_enc.add_argument("--no-vox", action="store_false", dest="vox", help="Matikan nada VOX permulaan")
    p_enc.add_argument(
        "--format",
        default="wav",
        choices=("wav", "ogg", "mp3"),
        help="Format audio akhir: wav (lossless), ogg (Opus 128k audio), mp3 (320k) (default: wav)",
    )
    p_enc.add_argument("--bitrate", default="128k", help="Bitrate untuk ogg/mp3 (default: 128k)")
    p_enc.add_argument(
        "--keep-wav",
        default=None,
        help="Pilihan: simpan juga fail WAV lossless (tanpa mampatan) di laluan ini apabila --format ogg/mp3",
    )
    p_enc.add_argument("--no-fallback", action="store_true", help="Matikan tukar mod/enjin automatik")
    p_enc.add_argument("--json", action="store_true", dest="as_json", help="Paparkan output dalam format JSON")

    # modes
    p_modes = sub.add_parser("modes", help="Papar semua mod SSTV yang disokong")
    p_modes.add_argument("--json", action="store_true", dest="as_json", help="Paparkan output dalam format JSON")

    # doctor
    sub.add_parser("doctor", help="Semak status persekitaran (Python, NumPy, Pillow, pySSTV, FFmpeg)")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    console = _get_console()

    if args.command == "encode":
        resolved = resolve_mode_name(args.mode)
        if not resolved:
            if args.no_fallback:
                print(f"Ralat: Mod SSTV tidak dikenali '{args.mode}'.", file=sys.stderr)
                return 1
            # Auto-fallback to default mode if user passed an unrecognized mode
            requested_mode = args.mode
            effective_mode = DEFAULT_MODE
            unknown_note = f"Mod '{requested_mode}' tidak dikenali; bertukar automatik ke {DEFAULT_MODE}"
        else:
            requested_mode = resolved
            effective_mode = resolved
            unknown_note = ""

        out_path = Path(args.output)
        target_fmt = args.format.lower()
        keep_wav_path = Path(args.keep_wav) if args.keep_wav else None
        if target_fmt == "wav":
            wav_target = out_path
        elif keep_wav_path is not None:
            wav_target = keep_wav_path
        else:
            wav_target = out_path.with_suffix(".tmp.wav")

        opts = EncodeOptions(
            mode=effective_mode,
            engine=args.engine,
            sample_rate=args.sample_rate,
            fit_mode=args.fit,
            vox=bool(args.vox),
            allow_fallback=not args.no_fallback,
        )
        encoder = SSTVEncoder(options=opts)

        try:
            result = encoder.encode_image_to_wav(args.image, wav_target, options=opts)
        except Exception as exc:
            print(f"Ralat encode SSTV: {exc}", file=sys.stderr)
            return 1

        if unknown_note:
            result.requested_mode = requested_mode
            result.fallback_used = True
            result.fallback_reason = (
                f"{unknown_note}; {result.fallback_reason}" if result.fallback_reason else unknown_note
            )

        final_path = result.output_path
        final_mime = "audio/wav"
        final_ptt = False
        if target_fmt != "wav":
            converted_path, final_mime, final_ptt = convert_wav_for_chat(
                wav_target,
                target_format=target_fmt,
                output_path=out_path,
                bitrate=args.bitrate,
            )
            if converted_path != wav_target:
                if keep_wav_path is None:
                    try:
                        wav_target.unlink(missing_ok=True)
                    except OSError:
                        pass
                final_path = converted_path
            else:
                final_path = wav_target

        payload = result.to_dict()
        payload["output_path"] = str(final_path)
        payload["wav_path"] = str(wav_target) if wav_target.is_file() else None
        payload["mimetype"] = final_mime
        payload["ptt"] = final_ptt
        payload["file_size_bytes"] = final_path.stat().st_size if final_path.is_file() else result.file_size_bytes

        if args.as_json:
            print(json.dumps(payload, ensure_ascii=False))
            return 0

        msg = (
            f"Berjaya dijana : {final_path}\n"
            f"Mod SSTV       : {result.mode} (VIS 0x{result.vis_code:02X}, {result.width}x{result.height})\n"
            f"Durasi Audio   : {result.duration_sec:.1f}s @ {result.sample_rate} Hz ({final_mime})\n"
            f"Enjin          : {result.engine} ({result.encode_time_sec:.2f}s)"
        )
        if result.fallback_used:
            msg += f"\nFallback       : Ya ({result.fallback_reason})"
        if console:
            console.print(Panel(msg, title="SSTV Encoder", border_style="cyan"))
        else:
            print(msg)
        return 0

    if args.command == "modes":
        specs = list_modes()
        if args.as_json:
            data = [
                {
                    "name": s.name,
                    "vis_code": s.vis_code,
                    "vis_hex": f"0x{s.vis_code:02X}",
                    "width": s.width,
                    "height": s.height,
                    "duration_sec": s.approx_duration_sec,
                    "color_space": s.color_space,
                    "description": s.description,
                    "aliases": list(s.aliases),
                }
                for s in specs
            ]
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0

        if console:
            table = Table(title="Mod SSTV Disokong")
            table.add_column("Mod", style="bold cyan")
            table.add_column("VIS")
            table.add_column("Resolusi")
            table.add_column("Durasi")
            table.add_column("Keterangan")
            for s in specs:
                table.add_row(
                    s.name,
                    f"0x{s.vis_code:02X}",
                    f"{s.width}x{s.height}",
                    f"~{s.approx_duration_sec:.0f}s",
                    s.description,
                )
            console.print(table)
        else:
            for s in specs:
                print(
                    f"{s.name:14s} VIS=0x{s.vis_code:02X} {s.width}x{s.height} "
                    f"~{s.approx_duration_sec:5.1f}s  {s.description}"
                )
        return 0

    if args.command == "doctor":
        ffmpeg_bin = find_ffmpeg()
        engines = available_engines()
        print(f"SSTV Encoder v{__version__}")
        print(f"Python  : {sys.version.split()[0]}")
        print(f"Enjin   : {', '.join(engines)}")
        print(f"Mod     : {len(list_modes())} mod (lalai: {DEFAULT_MODE})")
        print(f"FFmpeg  : {ffmpeg_bin or 'TIADA (WAV sahaja; pasang FFmpeg untuk OGG Opus / MP3 WhatsApp)'}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
