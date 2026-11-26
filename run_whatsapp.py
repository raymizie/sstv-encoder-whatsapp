#!/usr/bin/env python3
"""Entrypoint Server Webhook WhatsApp (Flask: Meta Cloud API & Twilio) untuk SSTV Encoder."""

from sstv_encoder.bots.whatsapp_bot import run_whatsapp_server

if __name__ == "__main__":
    run_whatsapp_server()
