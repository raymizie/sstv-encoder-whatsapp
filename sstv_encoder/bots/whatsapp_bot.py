"""WhatsApp Webhook Bot (Flask) supporting Meta WhatsApp Cloud API & Twilio for SSTV Encoder."""

from __future__ import annotations

import logging
import mimetypes
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import requests
from flask import Flask, Response, jsonify, request, send_file

from .. import __version__
from ..audio_io import convert_wav_for_chat, find_ffmpeg
from ..config import WhatsAppConfig
from ..encoder import EncodeOptions, SSTVEncoder, available_engines
from .formatting import (
    TvEncodeCommand,
    format_encode_caption,
    handle_text_command,
    parse_tvencode_args,
)

logger = logging.getLogger("sstv_encoder.whatsapp")

_MIME_TO_IMG_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/gif": ".gif",
}


def _img_ext_from_mime(mime_type: str | None) -> str:
    if not mime_type:
        return ".jpg"
    clean = mime_type.split(";")[0].strip().lower()
    if clean in _MIME_TO_IMG_EXT:
        return _MIME_TO_IMG_EXT[clean]
    return mimetypes.guess_extension(clean) or ".jpg"


def _twiml_response(body: str, media_url: str | None = None) -> Response:
    media_tag = f"<Media>{xml_escape(media_url)}</Media>" if media_url else ""
    xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f"<Response><Message><Body>{xml_escape(body)}</Body>{media_tag}</Message></Response>"
    )
    return Response(xml, status=200, mimetype="application/xml")


class MetaCloudClient:
    """Thin HTTP client for Meta WhatsApp Cloud API."""

    def __init__(self, config: WhatsAppConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.session = session or requests.Session()
        self.graph_base = f"https://graph.facebook.com/{config.meta_api_version}"

    @property
    def is_configured(self) -> bool:
        return bool(self.config.meta_access_token and self.config.meta_phone_number_id)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.config.meta_access_token}"}

    def send_text(self, to: str, body: str) -> dict[str, Any]:
        if not self.is_configured:
            logger.warning("META_ACCESS_TOKEN / META_PHONE_NUMBER_ID tidak ditetapkan; mesej tidak dihantar.")
            return {"skipped": True}
        url = f"{self.graph_base}/{self.config.meta_phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": body},
        }
        resp = self.session.post(url, headers=self._headers(), json=payload, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def download_media(self, media_id: str, mime_type: str | None = None) -> Path:
        meta_url = f"{self.graph_base}/{media_id}"
        meta_resp = self.session.get(meta_url, headers=self._headers(), timeout=20)
        meta_resp.raise_for_status()
        meta_json = meta_resp.json()
        media_url = meta_json["url"]
        ext = _img_ext_from_mime(mime_type or meta_json.get("mime_type"))

        file_resp = self.session.get(media_url, headers=self._headers(), timeout=60)
        file_resp.raise_for_status()

        tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
        tmp.write(file_resp.content)
        tmp.close()
        return Path(tmp.name)

    def upload_and_send_audio(
        self,
        to: str,
        audio_path: Path,
        mimetype: str,
        caption_text: str,
    ) -> dict[str, Any]:
        if not self.is_configured:
            return {"skipped": True}

        clean_mime = mimetype.split(";")[0].strip()
        upload_url = f"{self.graph_base}/{self.config.meta_phone_number_id}/media"
        with audio_path.open("rb") as fh:
            up_resp = self.session.post(
                upload_url,
                headers=self._headers(),
                data={"messaging_product": "whatsapp", "type": clean_mime},
                files={"file": (audio_path.name, fh, clean_mime)},
                timeout=120,
            )
            up_resp.raise_for_status()
            media_id = up_resp.json()["id"]

        msg_url = f"{self.graph_base}/{self.config.meta_phone_number_id}/messages"
        audio_payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "audio",
            "audio": {"id": media_id},
        }
        resp = self.session.post(msg_url, headers=self._headers(), json=audio_payload, timeout=30)
        resp.raise_for_status()
        self.send_text(to, caption_text)
        return resp.json()


def create_whatsapp_app(
    config: WhatsAppConfig | None = None,
    encoder: SSTVEncoder | None = None,
    session: requests.Session | None = None,
) -> Flask:
    """Create the Flask application serving Meta Cloud API & Twilio WhatsApp webhooks."""
    cfg = config or WhatsAppConfig.from_env()
    enc = encoder or SSTVEncoder()
    http_session = session or requests.Session()
    meta_client = MetaCloudClient(cfg, session=http_session)

    app = Flask("sstv_encoder_whatsapp")
    media_dir = Path(tempfile.mkdtemp(prefix="sstv_wa_media_"))
    media_registry: dict[str, tuple[Path, str, float]] = {}
    recent_images: dict[str, tuple[str, str | None]] = {}  # msg_id -> (media_id, mime)
    user_modes: dict[str, str] = {}

    def _remember_image(msg_id: str | None, media_id: str | None, mime: str | None) -> None:
        if not msg_id or not media_id:
            return
        recent_images[msg_id] = (media_id, mime)
        if len(recent_images) > 1000:
            oldest = next(iter(recent_images))
            recent_images.pop(oldest, None)

    def _cleanup_old_media(ttl_sec: float = 900.0) -> None:
        now = time.time()
        expired = [tok for tok, (_, _, ts) in media_registry.items() if now - ts > ttl_sec]
        for tok in expired:
            path, _, _ = media_registry.pop(tok)
            path.unlink(missing_ok=True)

    def _encode_image_and_register(
        img_path: Path,
        cmd: TvEncodeCommand,
        prefer_wav: bool = False,
    ) -> tuple[str, Path, str, str, Any]:
        _cleanup_old_media()
        token = uuid.uuid4().hex
        wav_path = media_dir / f"{token}.wav"
        opts = EncodeOptions(
            mode=cmd.mode,
            engine=cmd.engine,
            fit_mode=cmd.fit_mode,
            vox=cmd.vox,
            allow_fallback=True,
        )
        result = enc.encode_image_to_wav(img_path, wav_path, options=opts)
        if prefer_wav or cmd.audio_format == "wav":
            final_path, mime = wav_path, "audio/wav"
            label = "WAV PCM 16-bit"
        else:
            final_path, mime, _ = convert_wav_for_chat(wav_path, target_format=cmd.audio_format)
            if final_path != wav_path:
                wav_path.unlink(missing_ok=True)
            label = (
                "OGG Opus (Audio)"
                if "ogg" in mime
                else ("MP3 128k" if "mpeg" in mime else "WAV PCM 16-bit")
            )
        media_registry[token] = (final_path, mime, time.time())
        return token, final_path, mime, label, result

    def _handle_meta_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
        processed = 0
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value") or {}
                for msg in value.get("messages", []):
                    sender = msg.get("from")
                    msg_type = msg.get("type")
                    if not sender:
                        continue
                    processed += 1
                    default_mode = user_modes.get(sender, cfg.default_mode)

                    if msg_type == "image":
                        img_obj = msg.get("image") or {}
                        media_id = img_obj.get("id")
                        mime = img_obj.get("mime_type")
                        caption = (img_obj.get("caption") or "").strip()
                        _remember_image(msg.get("id"), media_id, mime)
                        if caption and caption.split()[0].lower() in ("/tvencode", "!tvencode", "/sstv", "/encode"):
                            rest = caption[len(caption.split()[0]) :].strip()
                            cmd = parse_tvencode_args(rest, default_mode=default_mode)
                            tmp_img: Path | None = None
                            try:
                                tmp_img = meta_client.download_media(media_id, mime_type=mime)
                                _, out_path, out_mime, label, result = _encode_image_and_register(tmp_img, cmd)
                                meta_client.upload_and_send_audio(
                                    sender,
                                    out_path,
                                    out_mime,
                                    format_encode_caption(result, audio_label=label),
                                )
                            except Exception as exc:
                                logger.exception("Ralat encode SSTV Meta")
                                meta_client.send_text(sender, f"❌ *Gagal menjana audio SSTV:* {exc}")
                            finally:
                                if tmp_img is not None:
                                    tmp_img.unlink(missing_ok=True)
                        continue

                    if msg_type == "text":
                        body = (msg.get("text") or {}).get("body", "")
                        action, cmd_payload = handle_text_command(body, default_mode=default_mode)
                        if action == "set_mode" and isinstance(cmd_payload, str):
                            user_modes[sender] = cmd_payload
                            meta_client.send_text(sender, f"✅ Mod SSTV lalai ditukar kepada `{cmd_payload}`.")
                        elif action == "reply" and isinstance(cmd_payload, str):
                            meta_client.send_text(sender, cmd_payload)
                        elif action == "tvencode" and isinstance(cmd_payload, TvEncodeCommand):
                            reply_to_id = (msg.get("context") or {}).get("id")
                            img_ref = recent_images.get(reply_to_id) if reply_to_id else None
                            if not img_ref:
                                meta_client.send_text(
                                    sender,
                                    "⚠️ Sila *Reply* mesej gambar dengan `/tvencode` (atau hantar gambar dengan kapsyen `/tvencode`).",
                                )
                                continue
                            tmp_img = None
                            try:
                                tmp_img = meta_client.download_media(img_ref[0], mime_type=img_ref[1])
                                _, out_path, out_mime, label, result = _encode_image_and_register(tmp_img, cmd_payload)
                                meta_client.upload_and_send_audio(
                                    sender,
                                    out_path,
                                    out_mime,
                                    format_encode_caption(result, audio_label=label),
                                )
                            except Exception as exc:
                                logger.exception("Ralat encode SSTV Meta reply")
                                meta_client.send_text(sender, f"❌ *Gagal menjana audio SSTV:* {exc}")
                            finally:
                                if tmp_img is not None:
                                    tmp_img.unlink(missing_ok=True)
                    else:
                        meta_client.send_text(
                            sender,
                            "📺 Hantar gambar dengan kapsyen `/tvencode` atau *Reply* gambar dengan `/tvencode`.",
                        )

        return {"status": "ok", "processed": processed}, 200

    def _handle_twilio_form() -> Response:
        num_media = int(request.form.get("NumMedia", "0") or "0")
        body = (request.form.get("Body") or "").strip()
        sender = request.form.get("From", "twilio")
        default_mode = user_modes.get(sender, cfg.default_mode)

        if num_media > 0:
            media_url = request.form.get("MediaUrl0", "").strip()
            content_type = request.form.get("MediaContentType0", "").strip()
            if not content_type.lower().startswith("image/"):
                return _twiml_response("⚠️ Sila hantar fail gambar untuk di-encode ke SSTV.")

            rest = ""
            if body:
                first = body.split()[0].lower()
                if first in ("/tvencode", "!tvencode", "/sstv", "/encode"):
                    rest = body[len(body.split()[0]) :].strip()
                else:
                    rest = body
            cmd = parse_tvencode_args(rest, default_mode=default_mode)

            tmp_img: Path | None = None
            try:
                auth = (
                    (cfg.twilio_account_sid, cfg.twilio_auth_token)
                    if cfg.twilio_account_sid and cfg.twilio_auth_token
                    else None
                )
                resp = http_session.get(media_url, auth=auth, timeout=60)
                resp.raise_for_status()
                ext = _img_ext_from_mime(content_type)
                tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
                tmp.write(resp.content)
                tmp.close()
                tmp_img = Path(tmp.name)

                token, out_path, _, label, result = _encode_image_and_register(tmp_img, cmd, prefer_wav=True)
                ext_out = out_path.suffix or ".wav"
                base_url = cfg.public_base_url or request.url_root.rstrip("/")
                out_url = f"{base_url}/media/{token}{ext_out}" if cfg.public_base_url else None
                caption = format_encode_caption(result, audio_label=label)
                if not out_url:
                    caption += "\n_(Tetapkan PUBLIC_BASE_URL dalam .env supaya Twilio dapat menghantar audio)_"
                return _twiml_response(caption, media_url=out_url)
            except Exception as exc:
                logger.exception("Ralat encode SSTV Twilio")
                return _twiml_response(f"❌ Gagal menjana audio SSTV: {exc}")
            finally:
                if tmp_img is not None:
                    tmp_img.unlink(missing_ok=True)

        action, cmd_payload = handle_text_command(body, default_mode=default_mode)
        if action == "set_mode" and isinstance(cmd_payload, str):
            user_modes[sender] = cmd_payload
            return _twiml_response(f"✅ Mod SSTV lalai ditukar kepada `{cmd_payload}`.")
        if action == "reply" and isinstance(cmd_payload, str):
            return _twiml_response(cmd_payload)
        return _twiml_response("⚠️ Sila hantar gambar bersama kapsyen `/tvencode` untuk menjana audio SSTV.")

    @app.get("/")
    def index() -> Response:
        return jsonify(
            {
                "service": "SSTV Encoder WhatsApp Webhook",
                "version": __version__,
                "status": "online",
                "default_mode": cfg.default_mode,
                "engines": available_engines(),
                "ffmpeg_available": find_ffmpeg() is not None,
                "endpoints": {
                    "health": "/health",
                    "unified_webhook": "/webhook",
                    "meta_webhook": "/webhook/meta",
                    "twilio_webhook": "/webhook/twilio",
                },
            }
        )

    @app.get("/health")
    def health() -> Response:
        return jsonify(
            {
                "status": "ok",
                "service": "SSTV Encoder WhatsApp Webhook",
                "version": __version__,
                "provider": cfg.provider,
                "default_mode": cfg.default_mode,
                "engines": available_engines(),
                "ffmpeg_available": find_ffmpeg() is not None,
            }
        )

    @app.get("/media/<token>.<ext>")
    def serve_media(token: str, ext: str) -> Response:
        _cleanup_old_media()
        entry = media_registry.get(token)
        if not entry or not entry[0].is_file():
            return Response("Media tidak dijumpai", status=404)
        return send_file(entry[0], mimetype=entry[1].split(";")[0], as_attachment=False)

    @app.route("/webhook/meta", methods=["GET", "POST"])
    def webhook_meta() -> Any:
        if request.method == "GET":
            mode = request.args.get("hub.mode")
            token = request.args.get("hub.verify_token")
            challenge = request.args.get("hub.challenge", "")
            if mode == "subscribe" and token == cfg.meta_verify_token:
                return Response(challenge, status=200, mimetype="text/plain")
            return Response("Forbidden", status=403)

        payload = request.get_json(silent=True) or {}
        data, code = _handle_meta_payload(payload)
        return jsonify(data), code

    @app.post("/webhook/twilio")
    def webhook_twilio() -> Response:
        return _handle_twilio_form()

    @app.route("/webhook", methods=["GET", "POST"])
    def webhook_unified() -> Any:
        if request.method == "GET":
            return webhook_meta()
        if request.is_json:
            payload = request.get_json(silent=True) or {}
            data, code = _handle_meta_payload(payload)
            return jsonify(data), code
        return _handle_twilio_form()

    return app


def run_whatsapp_server() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = WhatsAppConfig.from_env()
    app = create_whatsapp_app(config)
    logger.info("SSTV Encoder WhatsApp Webhook berjalan di http://%s:%s", config.host, config.port)
    app.run(host=config.host, port=config.port, debug=config.debug)
