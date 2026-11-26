"""Telegram Bot (Polling) for SSTV Encoder using Telegram Bot API over requests."""

from __future__ import annotations

import logging
import tempfile
import time
from pathlib import Path
from typing import Any

import requests

from ..audio_io import convert_wav_for_chat, find_ffmpeg
from ..config import TelegramConfig
from ..encoder import EncodeOptions, SSTVEncoder, available_engines
from .formatting import (
    TvEncodeCommand,
    format_encode_caption,
    handle_text_command,
    parse_tvencode_args,
)

logger = logging.getLogger("sstv_encoder.telegram")

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}


class TelegramSSTVBot:
    """Long-polling Telegram Bot for encoding images into SSTV audio."""

    def __init__(
        self,
        config: TelegramConfig,
        encoder: SSTVEncoder | None = None,
        session: requests.Session | None = None,
    ) -> None:
        if not config.bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN tidak ditetapkan. Sila isi dalam fail .env.")
        self.config = config
        self.encoder = encoder or SSTVEncoder()
        self.session = session or requests.Session()
        self.api_base = f"https://api.telegram.org/bot{config.bot_token}"
        self.file_base = f"https://api.telegram.org/file/bot{config.bot_token}"
        self._offset: int = 0
        self._running: bool = False
        self._chat_modes: dict[int, str] = {}

    def _api_call(self, method: str, timeout: int = 30, **kwargs: Any) -> dict[str, Any]:
        url = f"{self.api_base}/{method}"
        resp = self.session.post(url, timeout=timeout, **kwargs)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram API error ({method}): {data}")
        return data

    def send_message(self, chat_id: int, text: str, reply_to_message_id: int | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "Markdown",
        }
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = reply_to_message_id
        return self._api_call("sendMessage", json=payload)

    def send_chat_action(self, chat_id: int, action: str = "upload_audio") -> None:
        try:
            self._api_call("sendChatAction", json={"chat_id": chat_id, "action": action}, timeout=10)
        except Exception:
            pass

    def send_audio_file(
        self,
        chat_id: int,
        audio_path: Path,
        mimetype: str,
        caption: str,
        title: str = "SSTV Audio",
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "chat_id": str(chat_id),
            "caption": caption,
            "parse_mode": "Markdown",
            "title": title,
        }
        if reply_to_message_id is not None:
            data["reply_to_message_id"] = str(reply_to_message_id)

        with audio_path.open("rb") as fh:
            return self._api_call(
                "sendAudio",
                data=data,
                files={"audio": (audio_path.name, fh, mimetype.split(";")[0])},
                timeout=120,
            )

    def download_telegram_file(self, file_id: str, suffix: str = ".jpg") -> Path:
        meta = self._api_call("getFile", json={"file_id": file_id}, timeout=20)
        file_path = meta["result"]["file_path"]
        ext = Path(file_path).suffix or suffix

        download_url = f"{self.file_base}/{file_path}"
        resp = self.session.get(download_url, timeout=60)
        resp.raise_for_status()

        tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
        tmp.write(resp.content)
        tmp.close()
        return Path(tmp.name)

    def _extract_image_attachment(self, message: dict[str, Any] | None) -> tuple[str, str] | None:
        if not isinstance(message, dict):
            return None
        photos = message.get("photo")
        if isinstance(photos, list) and photos:
            return photos[-1]["file_id"], ".jpg"
        doc = message.get("document")
        if isinstance(doc, dict):
            mime = (doc.get("mime_type") or "").lower()
            fname = doc.get("file_name") or ""
            ext = Path(fname).suffix.lower()
            if mime.startswith("image/") or ext in _IMAGE_EXTS:
                return doc["file_id"], (ext or ".png")
        sticker = message.get("sticker")
        if isinstance(sticker, dict) and not sticker.get("is_animated") and not sticker.get("is_video"):
            return sticker["file_id"], ".webp"
        return None

    def _encode_and_send(
        self,
        chat_id: int,
        message_id: int | None,
        file_id: str,
        suffix: str,
        cmd: TvEncodeCommand,
    ) -> None:
        self.send_chat_action(chat_id, "upload_audio")
        tmp_img: Path | None = None
        tmp_wav = Path(tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name)
        final_audio: Path | None = None
        try:
            tmp_img = self.download_telegram_file(file_id, suffix=suffix)
            opts = EncodeOptions(
                mode=cmd.mode,
                engine=cmd.engine,
                fit_mode=cmd.fit_mode,
                vox=cmd.vox,
                allow_fallback=True,
            )
            result = self.encoder.encode_image_to_wav(tmp_img, tmp_wav, options=opts)
            if cmd.audio_format == "wav":
                final_audio, mime = tmp_wav, "audio/wav"
                label = "WAV PCM 16-bit"
            else:
                final_audio, mime, _ = convert_wav_for_chat(tmp_wav, target_format=cmd.audio_format)
                label = (
                    "OGG Opus (Audio)"
                    if "ogg" in mime
                    else ("MP3 128k" if "mpeg" in mime else "WAV PCM 16-bit")
                )
            caption = format_encode_caption(result, audio_label=label)
            self.send_audio_file(
                chat_id,
                final_audio,
                mimetype=mime,
                caption=caption,
                title=f"SSTV {result.mode}",
                reply_to_message_id=message_id,
            )
        except Exception as exc:
            logger.exception("Ralat menjana audio SSTV Telegram")
            self.send_message(chat_id, f"❌ *Gagal menjana audio SSTV:* {exc}", reply_to_message_id=message_id)
        finally:
            if tmp_img is not None:
                tmp_img.unlink(missing_ok=True)
            tmp_wav.unlink(missing_ok=True)
            if final_audio is not None and final_audio != tmp_wav:
                final_audio.unlink(missing_ok=True)

    def process_update(self, update: dict[str, Any]) -> None:
        message = update.get("message") or update.get("edited_message")
        if not message:
            return

        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        message_id = message.get("message_id")
        if chat_id is None:
            return

        if self.config.allowed_chat_ids and chat_id not in self.config.allowed_chat_ids:
            return

        default_mode = self._chat_modes.get(chat_id, self.config.default_mode)

        # 1. Image with caption `/tvencode ...`
        direct_img = self._extract_image_attachment(message)
        caption = (message.get("caption") or "").strip()
        if direct_img and caption:
            first_word = caption.split()[0].lower().split("@", 1)[0]
            if first_word in ("/tvencode", "!tvencode", "/sstv", "!sstv", "/encode"):
                rest = caption[len(caption.split()[0]) :].strip()
                cmd = parse_tvencode_args(rest, default_mode=default_mode)
                self._encode_and_send(chat_id, message_id, direct_img[0], direct_img[1], cmd)
                return

        # 2. Text commands
        text = (message.get("text") or "").strip()
        if not text:
            return

        if text.lower().split()[0].split("@", 1)[0] == "/status":
            ff = "Tersedia ✅" if find_ffmpeg() else "Tiada ⚠️ (WAV sahaja)"
            self.send_message(
                chat_id,
                f"📺 *SSTV Encoder Bot Aktif*\n• Mod lalai: `{default_mode}`\n"
                f"• Enjin: `{', '.join(available_engines())}`\n• FFmpeg: {ff}",
                reply_to_message_id=message_id,
            )
            return

        action, payload = handle_text_command(text, default_mode=default_mode)
        if action == "set_mode" and isinstance(payload, str):
            self._chat_modes[chat_id] = payload
            self.send_message(
                chat_id,
                f"✅ Mod SSTV lalai untuk chat ini ditukar kepada `{payload}`.",
                reply_to_message_id=message_id,
            )
            return

        if action == "tvencode" and isinstance(payload, TvEncodeCommand):
            quoted_img = self._extract_image_attachment(message.get("reply_to_message"))
            if not quoted_img:
                self.send_message(
                    chat_id,
                    "⚠️ Sila *Reply* mesej gambar dengan `/tvencode` (atau hantar gambar dengan kapsyen `/tvencode`).",
                    reply_to_message_id=message_id,
                )
                return
            self._encode_and_send(chat_id, message_id, quoted_img[0], quoted_img[1], payload)
            return

        if action == "reply" and isinstance(payload, str):
            self.send_message(chat_id, payload, reply_to_message_id=message_id)

    def run_forever(self) -> None:
        me = self._api_call("getMe", timeout=15)["result"]
        logger.info("Telegram SSTV Encoder Bot berjalan sebagai @%s (id=%s)", me.get("username"), me.get("id"))
        self._running = True
        backoff = 1.0
        while self._running:
            try:
                data = self._api_call(
                    "getUpdates",
                    timeout=self.config.poll_timeout + 15,
                    json={
                        "offset": self._offset,
                        "timeout": self.config.poll_timeout,
                        "allowed_updates": ["message", "edited_message"],
                    },
                )
                backoff = 1.0
                for update in data.get("result", []):
                    self._offset = max(self._offset, int(update["update_id"]) + 1)
                    try:
                        self.process_update(update)
                    except Exception:
                        logger.exception("Ralat memproses update_id=%s", update.get("update_id"))
            except KeyboardInterrupt:
                logger.info("Bot Telegram dihentikan oleh pengguna.")
                self._running = False
            except Exception as exc:
                logger.error("Ralat polling Telegram: %s (cuba semula dalam %.0fs)", exc, backoff)
                time.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)


def run_telegram_bot() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = TelegramConfig.from_env()
    bot = TelegramSSTVBot(config)
    bot.run_forever()
