"""WSGI entrypoint for Render / Gunicorn deployment of SSTV Encoder WhatsApp Webhook."""

from sstv_encoder.bots.whatsapp_bot import create_whatsapp_app

app = create_whatsapp_app()
