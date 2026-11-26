FROM node:20-slim

# Pasang Python 3, NumPy, Pillow, Rich, FFmpeg (untuk OGG Opus mode audio), pySSTV (enjin sandaran) dan git
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-numpy \
    python3-pil \
    python3-rich \
    python3-pip \
    ffmpeg \
    git \
    ca-certificates \
    && pip3 install --no-cache-dir --break-system-packages pySSTV \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Pasang kebergantungan Node.js untuk WhatsApp QR (Baileys)
COPY whatsapp_qr/package.json ./whatsapp_qr/
RUN cd whatsapp_qr && npm install --omit=dev

# Salin keseluruhan kod SSTV Encoder
COPY . .

ENV PORT=10000
ENV PYTHON_BIN=python3
ENV AUTH_DIR=/app/whatsapp_qr/auth_info
ENV DEFAULT_SSTV_MODE=MartinM1
ENV SSTV_AUDIO_FORMAT=ogg
ENV SSTV_AUDIO_BITRATE=128k
ENV SSTV_SEND_WAV_DOC=true

EXPOSE 10000

CMD ["node", "whatsapp_qr/index.js"]
