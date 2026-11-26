"""Tests for Telegram Bot and WhatsApp Webhook Bot (Meta Cloud API & Twilio) for SSTV Encoder."""

from __future__ import annotations

import io
from typing import Any

from PIL import Image

from sstv_encoder.bots.formatting import TvEncodeCommand, handle_text_command, parse_tvencode_args
from sstv_encoder.bots.telegram_bot import TelegramSSTVBot
from sstv_encoder.bots.whatsapp_bot import create_whatsapp_app
from sstv_encoder.config import TelegramConfig, WhatsAppConfig
from sstv_encoder.encoder import EncodeOptions, SSTVEncoder


class _FakeResponse:
    def __init__(self, json_data: Any = None, content: bytes = b"", status_code: int = 200) -> None:
        self._json = json_data
        self.content = content
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        return self._json


class _MockSession:
    """Mock requests.Session capturing outgoing API calls and serving sample PNG bytes."""

    def __init__(self, img_bytes: bytes = b"") -> None:
        self.img_bytes = img_bytes
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("GET", url, kwargs))
        if "graph.facebook.com" in url and not url.endswith("/download"):
            return _FakeResponse({"url": "https://cdn.example/download", "mime_type": "image/png"})
        return _FakeResponse(content=self.img_bytes)

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append(("POST", url, kwargs))
        if url.endswith("/getFile"):
            return _FakeResponse({"ok": True, "result": {"file_path": "photos/test.png"}})
        if url.endswith("/media"):
            return _FakeResponse({"id": "MEDIA_SSTV_1"})
        return _FakeResponse({"ok": True, "result": {"message_id": 1}})


def _make_sample_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 120), (200, 60, 90)).save(buf, format="PNG")
    return buf.getvalue()


def test_parse_tvencode_args_and_commands():
    cmd = parse_tvencode_args("martin1 --wav --crop --vox")
    assert cmd == TvEncodeCommand(
        mode="MartinM1",
        fit_mode="crop",
        audio_format="wav",
        vox=True,
        engine="auto",
        requested_raw_mode="MartinM1",
    )

    action, payload = handle_text_command("/tvencode pd120")
    assert action == "tvencode"
    assert isinstance(payload, TvEncodeCommand)
    assert payload.mode == "PD120"

    action_m, mode_m = handle_text_command("/tvmode scottie1")
    assert action_m == "set_mode"
    assert mode_m == "ScottieS1"

    action_list, text_list = handle_text_command("/tvmodes")
    assert action_list == "reply"
    assert isinstance(text_list, str)
    assert "Robot36" in text_list and "PD120" in text_list


def test_telegram_bot_reply_tvencode_and_caption():
    png_bytes = _make_sample_png_bytes()
    mock_session = _MockSession(img_bytes=png_bytes)
    fast_enc = SSTVEncoder(EncodeOptions(sample_rate=22050))
    bot = TelegramSSTVBot(TelegramConfig(bot_token="123:TEST"), encoder=fast_enc, session=mock_session)  # type: ignore[arg-type]

    # 1. Reply `/tvencode --wav` to a photo (default mode = MartinM1)
    bot.process_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 20,
                "chat": {"id": 555},
                "text": "/tvencode --wav",
                "reply_to_message": {
                    "message_id": 19,
                    "photo": [{"file_id": "PHOTO_SMALL"}, {"file_id": "PHOTO_LARGE"}],
                },
            },
        }
    )
    audio_calls = [c for c in mock_session.calls if c[1].endswith("/sendAudio")]
    assert len(audio_calls) == 1
    assert "MartinM1" in audio_calls[0][2]["data"]["caption"]

    # 2. Send photo directly with caption `/tvencode MartinM2 --wav`
    bot.process_update(
        {
            "update_id": 2,
            "message": {
                "message_id": 21,
                "chat": {"id": 555},
                "photo": [{"file_id": "PHOTO_2"}],
                "caption": "/tvencode MartinM2 --wav",
            },
        }
    )
    audio_calls = [c for c in mock_session.calls if c[1].endswith("/sendAudio")]
    assert len(audio_calls) == 2
    assert "MartinM2" in audio_calls[1][2]["data"]["caption"]


def test_whatsapp_meta_reply_tvencode():
    png_bytes = _make_sample_png_bytes()
    mock_session = _MockSession(img_bytes=png_bytes)
    cfg = WhatsAppConfig(
        meta_verify_token="secret-token",
        meta_access_token="ACCESS_123",
        meta_phone_number_id="PHONE_456",
    )
    app = create_whatsapp_app(config=cfg, encoder=SSTVEncoder(EncodeOptions(sample_rate=22050)), session=mock_session)  # type: ignore[arg-type]
    client = app.test_client()

    # Health check
    assert client.get("/health").get_json()["status"] == "ok"

    # Step 1: User uploads an image (no caption)
    img_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.IMG_1",
                                    "from": "60123456789",
                                    "type": "image",
                                    "image": {"id": "MEDIA_IMG_1", "mime_type": "image/png"},
                                }
                            ]
                        }
                    }
                ]
            }
        ],
    }
    assert client.post("/webhook/meta", json=img_payload).status_code == 200

    # Step 2: User replies `/tvencode --wav` to the uploaded image
    reply_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.REPLY_1",
                                    "from": "60123456789",
                                    "type": "text",
                                    "context": {"id": "wamid.IMG_1"},
                                    "text": {"body": "/tvencode --wav"},
                                }
                            ]
                        }
                    }
                ]
            }
        ],
    }
    assert client.post("/webhook/meta", json=reply_payload).status_code == 200

    media_uploads = [c for c in mock_session.calls if c[0] == "POST" and c[1].endswith("/media")]
    assert len(media_uploads) == 1
    sent_texts = [
        c[2]["json"]["text"]["body"]
        for c in mock_session.calls
        if c[0] == "POST" and c[1].endswith("/PHONE_456/messages") and c[2]["json"].get("type") == "text"
    ]
    assert any("MartinM1" in t for t in sent_texts)


def test_whatsapp_twilio_image_to_sstv():
    png_bytes = _make_sample_png_bytes()
    mock_session = _MockSession(img_bytes=png_bytes)
    cfg = WhatsAppConfig(
        twilio_account_sid="AC123",
        twilio_auth_token="AUTH123",
        public_base_url="https://sstv.example.com",
    )
    app = create_whatsapp_app(config=cfg, encoder=SSTVEncoder(EncodeOptions(sample_rate=22050)), session=mock_session)  # type: ignore[arg-type]
    client = app.test_client()

    resp = client.post(
        "/webhook/twilio",
        data={
            "From": "whatsapp:+60123456789",
            "NumMedia": "1",
            "MediaUrl0": "https://api.twilio.com/media/img1",
            "MediaContentType0": "image/png",
            "Body": "/tvencode Robot36",
        },
    )
    assert resp.status_code == 200
    xml_text = resp.data.decode()
    assert "<Media>https://sstv.example.com/media/" in xml_text
    assert "Robot36" in xml_text

    # Fetch generated WAV media URL
    start = xml_text.index("/media/")
    end = xml_text.index("</Media>", start)
    media_resp = client.get(xml_text[start:end])
    assert media_resp.status_code == 200
    assert media_resp.data[:4] == b"RIFF"
