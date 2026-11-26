# SSTV Encoder Bot

**SSTV Encoder** ialah bot & alat baris perintah untuk menukar **gambar** kepada fail **audio SSTV (Slow-Scan Television)** (encode sahaja). Apabila audio ini dimainkan ke aplikasi **SSTV Decoder** (seperti **Robot36** di Android, **QSSTV**, **MMSSTV**, **RX-SSTV**, atau **Black Cat SSTV**), gambar asal akan terhasil semula!

Projek ini mengekalkan aliran kerja penuh bot WhatsApp tanpa token (imbas kod QR di `/qr`, multi-pengguna 10 slot, auto-logout 1 jam, Render Docker + UptimeRobot Keep-Alive Hub) dengan **3 versi** yang berkongsi satu enjin SSTV Encoder yang sama:

1. **WhatsApp QR Bot** (`whatsapp_qr/index.js`) ⭐ *Disyorkan untuk Render (Tanpa Token)* — Reply gambar dengan `/tvencode` untuk hasilkan audio SSTV terus di WhatsApp (Group, DM & Self-Chat).
2. **CLI** (`sstv_cli.py`) — Tukar gambar kepada audio SSTV `.wav` / `.ogg` / `.mp3` terus dari terminal.
3. **Telegram Bot** (`run_telegram.py`) & **WhatsApp Webhook** (`run_whatsapp.py` / `wsgi.py`) — Pilihan tambahan bagi Telegram atau Meta Cloud API / Twilio.

---

## Ciri Utama Enjin SSTV Encoder

- **12 Mod SSTV Standard (Spesifikasi Dayton Paper)**:
  - `Robot36` *(lalai, ~37s, 320×240 warna — pantas & paling serasi di WhatsApp)*
  - `MartinM2` (~59s), `ScottieS2` (~72s), `Robot72` (~73s), `PD90` (~91s)
  - `ScottieS1` (~111s), `MartinM1` (~115s — standard HF antarabangsa)
  - `PD120` (~127s, 640×496 — mod rasmi SSTV ISS / HD), `PD160` (~162s), `WraaseSC2180` (~183s), `PD180` (~188s), `ScottieDX` (~270s)
- **Enjin Berbilang & Auto-Fallback (Tukar Mod/Enjin Automatik)**:
  - **Enjin Utama (`numpy`)**: Sintesis FM selanjar fasa (*phase-continuous*) tanpa hanyutan masa (*zero-drift*), penstriman rendah RAM (< 10 MB, selamat untuk Render Free Tier), siap dalam ~0.2–0.5 saat!
  - **Enjin Sandaran (`pysstv`)**: Mengintegrasikan pustaka sumber terbuka [`dnet/pySSTV`](https://github.com/dnet/pySSTV) sebagai enjin sandaran automatik jika enjin utama gagal atau dipilih melalui `--engine pysstv`.
  - **Auto-Tukar Mod & Format**: Jika mod/enjin gagal, ia bertukar automatik melalui rantai sandaran (`mod diminta` → `Robot36` → `MartinM2` → `MartinM1` → `ScottieS1`) serta format audio (`OGG Opus -application audio` → `MP3 128k` → `WAV PCM 16-bit`).
- **Audio Mesra Decoder di WhatsApp**:
  - Voice note `.ogg` dikod menggunakan FFmpeg `-c:a libopus -application audio -b:a 64k -ar 48000` (mod `audio`/CELT, bukan `voip`) supaya nada SSTV 1200–2300 Hz kekal tajam dan mudah dinyahkod.
  - Tambah `--wav` pada `/tvencode --wav` jika mahu fail `.wav` tanpa mampatan.

---

## Pemasangan Lokal

Pastikan Python 3.10+ (dan Node.js 20+ untuk WhatsApp QR) dipasang:

```bash
pip install -r requirements.txt
copy .env.example .env
```

---

## 1. Versi WhatsApp — Tanpa Token (Imbas Kod QR) ⭐ *Disyorkan untuk Render*

### Deploy ke GitHub + Render (Percuma, Tanpa Token)
Projek ini menggunakan [Dockerfile](Dockerfile) (Node.js Baileys + Python NumPy/Pillow/pySSTV + FFmpeg) dan [render.yaml](render.yaml):

1. **Tolak projek ke GitHub** dan sambungkan ke [dashboard.render.com](https://dashboard.render.com) → **New +** → **Web Service** (Runtime `Docker`).
2. **Tiada Environment Variable / Token wajib diisi!** Terus klik **Create Web Service**.
3. **Imbas Kod QR (Multi-Pengguna — Maksimum 10 Orang Serentak, 1 Jam / Sesi)**:
   - Buka `https://<nama-app-anda>.onrender.com/qr`
   - Di telefon: **WhatsApp → Peranti Dipautkan (Linked Devices) → Pautkan Peranti** → imbas QR.
4. **Cara Guna di WhatsApp (Group, DM & Self-Chat)**:
   - Apabila seseorang (atau anda sendiri) memuat naik gambar di WhatsApp, **Reply** gambar tersebut dengan:
     - `/tvencode` → hasilkan audio SSTV (lalai `Robot36`, ~37s)
     - `/tvencode MartinM1` → guna mod Martin M1 (~115s)
     - `/tvencode ScottieS1` → guna mod Scottie S1 (~111s)
     - `/tvencode PD120` → guna mod HD ISS PD120 (640×496)
     - `/tvencode Robot36 --wav` → hasilkan fail `.wav` tanpa mampatan
     - `/tvencode --crop` → potong penuh skrin tanpa palang hitam (*letterbox*)
     - `/tvencode --vox` → tambah nada VOX pada permulaan
   - Anda juga boleh muat naik gambar terus dengan kapsyen `/tvencode`.
   - Arahan lain:
     - `/tvmodes` → papar semua mod SSTV beserta resolusi & durasi
     - `/tvmode <mod>` → tukar mod SSTV lalai untuk chat/group tersebut
     - `/masa` → semak baki masa sesi 1 jam & statistik encode
     - `/help` → papar panduan

### Keep-Alive Multi-Servis dengan UptimeRobot (`/health`)
Sama seperti projek asal, tetapkan monitor UptimeRobot ke `https://<nama-app-anda>.onrender.com/health` (setiap 5 minit) dan tambah `KEEPALIVE_URLS` di Render Environment Variables jika mahu ping servis lain sekali.

---

## 2. Versi CLI (`sstv_cli.py`)

```bash
# Semak status persekitaran (enjin & FFmpeg)
python sstv_cli.py doctor

# Senarai semua mod SSTV
python sstv_cli.py modes

# Tukar gambar kepada audio SSTV WAV (Robot36 lalai)
python sstv_cli.py encode foto.jpg -o output.wav

# Pilih mod MartinM1, PD120, atau output OGG Opus untuk WhatsApp
python sstv_cli.py encode foto.jpg -o output.wav --mode MartinM1
python sstv_cli.py encode foto.jpg -o output.ogg --mode Robot36 --format ogg
python sstv_cli.py encode foto.jpg -o output.wav --mode PD120 --crop --vox --json
```

---

## 3. Versi Telegram (`run_telegram.py`) & WhatsApp Webhook (`run_whatsapp.py`)

- **Telegram**: Isi `TELEGRAM_BOT_TOKEN` dalam `.env`, jalankan `python run_telegram.py`, kemudian Reply gambar dengan `/tvencode` atau hantar gambar bersama kapsyen `/tvencode`.
- **WhatsApp Webhook (Meta Cloud API / Twilio)**: Isi `META_*` atau `TWILIO_*` dalam `.env`, jalankan `python run_whatsapp.py` (atau `gunicorn wsgi:app --bind 0.0.0.0:$PORT`).

---

## Ujian Automatik

```bash
pytest -v
```
