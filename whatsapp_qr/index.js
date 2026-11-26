/**
 * SSTV Encoder - Bot WhatsApp Tanpa Token (Imbas Kod QR via Baileys)
 * Menyokong sehingga MAX_SESSIONS (default 10) pengguna serentak dengan auto-logout 1 jam setiap sesi.
 *
 * Cara guna:
 * - Jalankan di Render (Docker) atau secara lokal (`node whatsapp_qr/index.js`)
 * - Buka `/qr` di pelayar dan imbas kod QR guna WhatsApp -> Peranti Dipautkan (Linked Devices)
 * - Di WhatsApp (Group / DM / Self-chat): Reply mana-mana gambar dengan `/tvencode` (atau hantar gambar dengan kapsyen `/tvencode`)!
 * - Audio SSTV akan dijana; mainkan ke aplikasi SSTV Decoder (Robot36 / QSSTV / MMSSTV) untuk melihat gambar.
 */

"use strict";

const { execFile } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const http = require("http");
const os = require("os");
const path = require("path");
const { promisify } = require("util");

const {
  default: makeWASocket,
  useMultiFileAuthState,
  DisconnectReason,
  downloadMediaMessage,
  fetchLatestBaileysVersion,
  jidNormalizedUser,
  makeCacheableSignalKeyStore,
  Browsers,
} = require("@whiskeysockets/baileys");
const pino = require("pino");
const QRCode = require("qrcode");

const execFileAsync = promisify(execFile);

const PORT = Number(process.env.PORT || 10000);
const PYTHON_BIN = process.env.PYTHON_BIN || (process.platform === "win32" ? "python" : "python3");
const PROJECT_ROOT = path.resolve(__dirname, "..");
const SSTV_CLI_PATH = path.join(PROJECT_ROOT, "sstv_cli.py");
const AUTH_DIR = process.env.AUTH_DIR || path.join(__dirname, "auth_info");

const DEFAULT_SSTV_MODE_RAW = String(process.env.DEFAULT_SSTV_MODE || "MartinM1").trim();
const DEFAULT_AUDIO_FORMAT = String(process.env.SSTV_AUDIO_FORMAT || "ogg").trim().toLowerCase();
const SSTV_AUDIO_BITRATE = String(process.env.SSTV_AUDIO_BITRATE || "128k").trim();
const SSTV_SEND_WAV_DOC = String(process.env.SSTV_SEND_WAV_DOC || "true").toLowerCase() !== "false";
const ENCODE_TIMEOUT_MS = Math.max(
  30000,
  Number(process.env.ENCODE_TIMEOUT_MS || 180000) || 180000
);
const MAX_CONCURRENT_ENCODES = Math.max(
  1,
  Math.min(8, Number(process.env.MAX_CONCURRENT_ENCODES || 2) || 2)
);

const rawMaxSessions = Number(process.env.MAX_SESSIONS);
const MAX_SESSIONS = Math.max(
  1,
  Math.min(50, Number.isFinite(rawMaxSessions) && rawMaxSessions > 0 ? Math.floor(rawMaxSessions) : 10)
);
const rawSessionTtlMin = Number(process.env.SESSION_TTL_MINUTES);
const SESSION_TTL_MINUTES = Math.max(
  1,
  Math.min(1440, Number.isFinite(rawSessionTtlMin) && rawSessionTtlMin > 0 ? rawSessionTtlMin : 60)
);
const SESSION_TTL_MS = SESSION_TTL_MINUTES * 60 * 1000;
const MASK_PHONE = String(process.env.MASK_PHONE || "false").toLowerCase() === "true";

const KEEPALIVE_URLS = Array.from(
  new Set(
    String(process.env.KEEPALIVE_URLS || "")
      .split(/[\s,]+/)
      .map((u) => u.trim())
      .filter((u) => /^https?:\/\//i.test(u))
  )
);
const rawKeepAliveTimeout = Number(process.env.KEEPALIVE_TIMEOUT_MS);
const KEEPALIVE_TIMEOUT_MS = Math.max(
  2000,
  Math.min(60000, Number.isFinite(rawKeepAliveTimeout) && rawKeepAliveTimeout > 0 ? rawKeepAliveTimeout : 15000)
);
const rawKeepAliveInterval = Number(process.env.KEEPALIVE_MIN_INTERVAL_MS);
const KEEPALIVE_MIN_INTERVAL_MS = Math.max(
  5000,
  Math.min(3600000, Number.isFinite(rawKeepAliveInterval) && rawKeepAliveInterval > 0 ? rawKeepAliveInterval : 60000)
);

const STARTED_AT = new Date().toISOString();

// Canonical SSTV modes & aliases (synced with sstv_encoder/modes.py)
const SSTV_MODES_META = [
  { name: "MartinM1", vis: "0x2C", res: "320×256", sec: 117, desc: "Standard antarabangsa RGB tulen (lalai — warna penuh & serasi 100% semua decoder)", aliases: ["m1", "martin", "martin1", "martinm1", "martin-m1", "default"] },
  { name: "MartinM2", vis: "0x28", res: "320×256", sec: 60, desc: "RGB tulen pantas (~60s) — 2× lebih laju & tetap warna penuh", aliases: ["m2", "martin2", "martinm2", "martin-m2"] },
  { name: "ScottieS1", vis: "0x3C", res: "320×256", sec: 112, desc: "Klasik radio amatur RGB tulen", aliases: ["s1", "scottie", "scottie1", "scotties1", "scottie-s1"] },
  { name: "PD120", vis: "0x5F", res: "640×496", sec: 128, desc: "Resolusi tinggi HD ISS (pastikan decoder anda sokong PD120)", aliases: ["pd120", "pd-120", "iss", "hd"] },
  { name: "PD180", vis: "0x60", res: "640×496", sec: 189, desc: "Resolusi maksimum 640×496", aliases: ["pd180", "pd-180", "uhd", "high", "max"] },
  { name: "PD160", vis: "0x62", res: "512×400", sec: 163, desc: "Resolusi tinggi 512×400", aliases: ["pd160", "pd-160"] },
  { name: "PD90", vis: "0x63", res: "320×256", sec: 92, desc: "Tahan hingar, YCbCr dwi-baris", aliases: ["pd90", "pd-90"] },
  { name: "Robot72", vis: "0x0C", res: "320×240", sec: 74, desc: "YCbCr 4:2:2 warna penuh", aliases: ["r72", "robot72", "robot-72"] },
  { name: "ScottieS2", vis: "0x38", res: "320×256", sec: 73, desc: "RGB sederhana, kualiti stabil", aliases: ["s2", "scottie2", "scotties2", "scottie-s2"] },
  { name: "Robot36", vis: "0x08", res: "320×240", sec: 38, desc: "Pantas (~38s) tetapi resolusi warna lebih rendah", aliases: ["r36", "robot", "robot36", "robot-36", "fast", "pantas"] },
  { name: "WraaseSC2180", vis: "0x37", res: "320×256", sec: 184, desc: "RGB kualiti sangat tinggi", aliases: ["sc2180", "sc2-180", "wraase", "wraasesc2180", "wraase180"] },
  { name: "ScottieDX", vis: "0x4C", res: "320×256", sec: 271, desc: "DX jarak jauh, paling tahan hingar", aliases: ["sdx", "scottiedx", "scottie-dx", "dx"] },
];

const MODE_ALIAS_MAP = new Map();
for (const m of SSTV_MODES_META) {
  MODE_ALIAS_MAP.set(m.name.toLowerCase(), m.name);
  for (const a of m.aliases) {
    MODE_ALIAS_MAP.set(a.toLowerCase(), m.name);
  }
}

function resolveModeName(raw) {
  if (!raw) return null;
  const cleaned = String(raw).trim().toLowerCase().replace(/\s+/g, "");
  return MODE_ALIAS_MAP.get(cleaned) || null;
}

const DEFAULT_SSTV_MODE = resolveModeName(DEFAULT_SSTV_MODE_RAW) || "MartinM1";

const HELP_TEXT = [
  "📺 *SSTV Encoder HD — Bot WhatsApp (Tanpa Token)*",
  "Tukar gambar menjadi audio *SSTV RGB warna penuh* dengan nada VOX automatik, fail WAV lossless 44.1 kHz penuh, & Voice Note HD 128k. Apabila dimainkan atau dibuka dalam aplikasi SSTV Decoder (*Robot36*, *QSSTV*, *MMSSTV*, *RX-SSTV*), gambar asal akan terhasil dalam *warna penuh & lengkap*!",
  "",
  "*Cara Guna (Group, DM & Self-Chat):*",
  `• *Reply* mana-mana gambar dengan \`/tvencode\` → Jana audio SSTV (lalai: \`${DEFAULT_SSTV_MODE}\`, RGB tulen 320×256)`,
  "• Atau muat naik gambar dengan kapsyen `/tvencode`",
  "• Pilih mod: `/tvencode MartinM1` (RGB penuh), `/tvencode MartinM2` (RGB pantas 60s), `/tvencode ScottieS1`, `/tvencode PD120` (HD ISS), `/tvencode Robot36` (38s)",
  "• Pilihan tambahan: `--wav` (WAV lossless sahaja), `--ogg` (voice note sahaja), `--crop` (potong penuh skrin), `--no-vox`",
  "• `/tvmodes` → Lihat senarai penuh semua mod SSTV (resolusi & durasi)",
  "• `/tvmode <mod>` → Tukar mod SSTV lalai bagi chat ini",
  `• \`/masa\` → Semak baki masa sesi anda (had ${SESSION_TTL_MINUTES} minit, auto-logout selepas tamat)`,
  "• `/help` → Papar panduan ini",
  "",
  "_Tip Warna Penuh & Lengkap: Buka fail `.wav` terus dalam SSTV Decoder (paling bersih 100%). Jika main melalui speaker, buka aplikasi decoder dahulu (mod Auto atau Martin M1) sebelum tekan Play._",
].join("\n");

const BOT_REPLY_PREFIXES = ["📺", "⚠️", "❌", "✅", "⏱️", "⏳", "🔊"];

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function extractPhoneFromJid(jid) {
  if (!jid) return "";
  const userPart = String(jid).split("@")[0].split(":")[0];
  return userPart.replace(/[^0-9A-Za-z_.-]/g, "");
}

function formatPhoneDisplay(phone, mask = MASK_PHONE) {
  if (!phone) return "Tidak diketahui";
  const digits = String(phone).replace(/\D/g, "");
  if (mask && digits.length >= 7) {
    return `+${digits.slice(0, 4)}••••${digits.slice(-3)}`;
  }
  return digits.length >= 7 ? `+${digits}` : phone;
}

function formatRemainingMs(ms) {
  const clamped = Math.max(0, Math.floor(ms / 1000));
  const hrs = Math.floor(clamped / 3600);
  const mins = Math.floor((clamped % 3600) / 60);
  const secs = clamped % 60;
  if (hrs > 0) {
    return `${hrs}j ${String(mins).padStart(2, "0")}m ${String(secs).padStart(2, "0")}s`;
  }
  return `${mins}m ${String(secs).padStart(2, "0")}s`;
}

// Simple concurrency queue so Render Free Tier (512MB RAM) never OOMs during parallel encodes
let activeEncodes = 0;
const encodeWaitQueue = [];

function withEncodeSlot(fn) {
  return new Promise((resolve, reject) => {
    const run = async () => {
      activeEncodes += 1;
      try {
        resolve(await fn());
      } catch (err) {
        reject(err);
      } finally {
        activeEncodes -= 1;
        if (encodeWaitQueue.length > 0) {
          const next = encodeWaitQueue.shift();
          next();
        }
      }
    };

    if (activeEncodes < MAX_CONCURRENT_ENCODES) {
      run();
    } else {
      encodeWaitQueue.push(run);
    }
  });
}

// Simple bounded in-memory cache implementing Baileys CacheStore interface
function createSimpleCache(maxSize = 1000) {
  const map = new Map();
  return {
    get(key) {
      return map.get(key);
    },
    set(key, val) {
      map.set(key, val);
      if (map.size > maxSize) {
        const firstKey = map.keys().next().value;
        map.delete(firstKey);
      }
    },
    del(key) {
      map.delete(key);
    },
    flushAll() {
      map.clear();
    },
  };
}

function createSessionContext(id, options = {}) {
  return {
    id,
    authDir: path.join(AUTH_DIR, id),
    isPairing: Boolean(options.isPairing),
    status: "starting", // starting | waiting_qr | connected | reconnecting | logging_out
    sock: null,
    qrText: null,
    qrDataUrl: null,
    rawJid: null,
    userJid: options.userJid || null,
    phone: options.phone || null,
    name: options.name || "",
    createdAt: Date.now(),
    connectedAt: options.connectedAt || null,
    expiresAt: options.expiresAt || null,
    lastError: null,
    stats: {
      encoded: Number(options.encoded || 0),
    },
    msgRetryCounterCache: createSimpleCache(1000),
    messageStore: new Map(),
    sentByBotIds: new Set(),
    chatDefaultMode: new Map(),
    reconnectTimer: null,
    expiryTimer: null,
  };
}

const defaultSessionContext = createSessionContext("default");

function getChatMode(session, jid) {
  const ctx = session || defaultSessionContext;
  return ctx.chatDefaultMode.get(jid) || DEFAULT_SSTV_MODE;
}

function rememberMessageContent(session, msg) {
  const ctx = session || defaultSessionContext;
  const id = msg?.key?.id;
  const jid = msg?.key?.remoteJid;
  const content = msg?.message;
  if (!id || !content) return;
  if (jid) ctx.messageStore.set(`${jid}:${id}`, content);
  ctx.messageStore.set(id, content);
  // Keep up to 2500 messages so delayed ("mesej lambat") replies still find older images
  if (ctx.messageStore.size > 2500) {
    const first = ctx.messageStore.keys().next().value;
    ctx.messageStore.delete(first);
  }
}

function rememberSentId(session, msg) {
  const ctx = session || defaultSessionContext;
  rememberMessageContent(ctx, msg);
  const id = msg?.key?.id;
  if (!id) return;
  ctx.sentByBotIds.add(id);
  if (ctx.sentByBotIds.size > 500) {
    const first = ctx.sentByBotIds.values().next().value;
    ctx.sentByBotIds.delete(first);
  }
}

function makeTempPath(ext) {
  const name = `sstv_${Date.now()}_${Math.random().toString(36).slice(2, 8)}${ext}`;
  return path.join(os.tmpdir(), name);
}

function safeUnlink(filePath) {
  if (!filePath) return;
  try {
    if (fs.existsSync(filePath)) fs.unlinkSync(filePath);
  } catch (_) {}
}

async function runPythonCli(args, timeoutMs = ENCODE_TIMEOUT_MS) {
  const { stdout } = await execFileAsync(PYTHON_BIN, [SSTV_CLI_PATH, ...args], {
    cwd: PROJECT_ROOT,
    timeout: timeoutMs,
    maxBuffer: 4 * 1024 * 1024,
  });
  return stdout.trim();
}

/**
 * Encode an image to SSTV audio via sstv_cli.py.
 * Includes two-level automatic fallback ("tukar mod/enjin automatik kalau tak dapat"):
 * 1) Inside Python: engine fallback (numpy <-> pysstv), mode fallback, and format fallback (ogg -> mp3 -> wav)
 * 2) In Node.js: if the requested heavy mode fails (e.g. timeout/OOM on Render), automatically retries with Robot36.
 */
async function encodeImageToSstvAudio(imagePath, opts) {
  const format = opts.format || DEFAULT_AUDIO_FORMAT || "ogg";
  const outExt = format === "wav" ? ".wav" : format === "mp3" ? ".mp3" : ".ogg";
  const outPath = makeTempPath(outExt);
  const wantWavDoc = Boolean(opts.sendWavDoc) && format !== "wav";
  const keepWavPath = wantWavDoc ? makeTempPath(".wav") : null;

  const buildCliArgs = (modeName, targetPath, targetFmt, engineName, wavCompanionPath) => {
    const args = [
      "encode",
      imagePath,
      "-o",
      targetPath,
      "--mode",
      modeName,
      "--engine",
      engineName || "auto",
      "--fit",
      opts.fit || "pad",
      "--sample-rate",
      "44100",
      "--format",
      targetFmt,
      "--bitrate",
      SSTV_AUDIO_BITRATE,
      "--json",
    ];
    if (wavCompanionPath) {
      args.push("--keep-wav", wavCompanionPath);
    }
    if (opts.vox === false) {
      args.push("--no-vox");
    } else {
      args.push("--vox");
    }
    return args;
  };

  try {
    const raw = await runPythonCli(buildCliArgs(opts.mode, outPath, format, opts.engine, keepWavPath));
    const parsed = JSON.parse(raw);
    return {
      ...parsed,
      audioPath: parsed.output_path || outPath,
      wavPath: parsed.wav_path && fs.existsSync(parsed.wav_path) ? parsed.wav_path : null,
      mimetype: parsed.mimetype || (format === "wav" ? "audio/wav" : "audio/ogg; codecs=opus"),
      ptt: Boolean(parsed.ptt),
    };
  } catch (primaryErr) {
    safeUnlink(outPath);
    safeUnlink(keepWavPath);
    // Node-level emergency fallback to MartinM1 (pure RGB) if primary heavy mode crashed/timed out
    if (String(opts.mode || "").toLowerCase() !== "martinm1" || opts.engine !== "auto") {
      console.warn(`[SSTV Fallback] Percubaan utama (${opts.mode}) gagal (${primaryErr.message}); bertukar ke MartinM1...`);
      const fbPath = makeTempPath(".ogg");
      const fbWav = wantWavDoc ? makeTempPath(".wav") : null;
      try {
        const rawFb = await runPythonCli(buildCliArgs("MartinM1", fbPath, "ogg", "auto", fbWav));
        const parsedFb = JSON.parse(rawFb);
        return {
          ...parsedFb,
          requested_mode: opts.mode,
          fallback_used: true,
          fallback_reason: `Percubaan utama (${opts.mode}) gagal: ${primaryErr.message}`,
          audioPath: parsedFb.output_path || fbPath,
          wavPath: parsedFb.wav_path && fs.existsSync(parsedFb.wav_path) ? parsedFb.wav_path : null,
          mimetype: parsedFb.mimetype || "audio/ogg; codecs=opus",
          ptt: Boolean(parsedFb.ptt),
        };
      } catch (fbErr) {
        safeUnlink(fbPath);
        safeUnlink(fbWav);
        throw fbErr;
      }
    }
    throw primaryErr;
  }
}

function parseTvEncodeArgs(raw, defaultMode = DEFAULT_SSTV_MODE) {
  const tokens = String(raw || "").trim().split(/\s+/).filter(Boolean);
  let mode = defaultMode;
  let fit = "pad";
  let format = DEFAULT_AUDIO_FORMAT || "ogg";
  let sendWavDoc = SSTV_SEND_WAV_DOC;
  let vox = true;
  let engine = "auto";
  let explicitModeSet = false;

  for (let i = 0; i < tokens.length; i++) {
    const tok = tokens[i];
    const low = tok.toLowerCase();
    if ((low === "--mode" || low === "-m") && i + 1 < tokens.length) {
      const m = tokens[i + 1];
      mode = resolveModeName(m) || m;
      explicitModeSet = true;
      i++;
      continue;
    }
    if ((low === "--engine" || low === "-e") && i + 1 < tokens.length) {
      const eng = tokens[i + 1].toLowerCase();
      if (["auto", "numpy", "pysstv"].includes(eng)) engine = eng;
      i++;
      continue;
    }
    if (low === "--fit" && i + 1 < tokens.length) {
      const f = tokens[i + 1].toLowerCase();
      if (["pad", "crop", "stretch"].includes(f)) fit = f;
      i++;
      continue;
    }
    if (low === "--wav" || low === "wav") {
      format = "wav";
      sendWavDoc = false;
      continue;
    }
    if (low === "--mp3" || low === "mp3") {
      format = "mp3";
      sendWavDoc = false;
      continue;
    }
    if (low === "--ogg" || low === "ogg" || low === "--ptt") {
      format = "ogg";
      sendWavDoc = false;
      continue;
    }
    if (low === "--crop" || low === "crop") {
      fit = "crop";
      continue;
    }
    if (low === "--stretch" || low === "stretch") {
      fit = "stretch";
      continue;
    }
    if (low === "--pad" || low === "pad") {
      fit = "pad";
      continue;
    }
    if (low === "--vox" || low === "vox") {
      vox = true;
      continue;
    }
    if (low === "--no-vox" || low === "novox") {
      vox = false;
      continue;
    }
    const resolved = resolveModeName(tok);
    if (resolved) {
      mode = resolved;
      explicitModeSet = true;
    } else if (!tok.startsWith("-") && !explicitModeSet) {
      mode = tok;
      explicitModeSet = true;
    }
  }

  return { mode, fit, format, sendWavDoc, vox, engine };
}

function formatModesText(currentDefault = DEFAULT_SSTV_MODE) {
  const lines = [
    "📺 *Senarai Mod SSTV Disokong*",
    `_(Mod lalai semasa: \`${currentDefault}\`)_`,
    "",
  ];
  for (const m of SSTV_MODES_META) {
    const star = m.name === currentDefault ? " ⭐" : "";
    lines.push(`• \`${m.name}\`${star} — ${m.res}, ~${m.sec}s (VIS \`${m.vis}\`) — ${m.desc}`);
  }
  lines.push(
    "",
    "_Contoh: Reply gambar dengan `/tvencode MartinM1` atau `/tvencode PD120 --wav`._",
    "_Tukar mod lalai chat ini: `/tvmode PD120`_"
  );
  return lines.join("\n");
}

function formatEncodeCaption(res, sentWavCompanion = false) {
  const mime = String(res.mimetype || "");
  const audioLabel = mime.includes("ogg")
    ? `OGG Opus ${SSTV_AUDIO_BITRATE} (Audio HD)`
    : mime.includes("mpeg")
    ? "MP3 320k"
    : "WAV PCM 44.1kHz 16-bit (Lossless)";
  const lines = [
    "📺 *Audio SSTV Warna Penuh Berjaya Dijana*",
    `• *Mod:* \`${res.mode}\` (VIS \`${res.vis_hex || `0x${Number(res.vis_code || 0).toString(16).toUpperCase().padStart(2, "0")}`}\`)`,
    `• *Resolusi:* ${res.width}×${res.height} | *Durasi:* ${Number(res.duration_sec || 0).toFixed(1)}s @ ${res.sample_rate || 44100} Hz`,
    `• *Audio:* ${audioLabel}${sentWavCompanion ? " + Fail WAV Lossless Penuh" : ""}`,
    `• *Enjin:* \`${res.engine || "numpy"}\` (${Number(res.encode_time_sec || 0).toFixed(2)}s)`,
  ];
  if (res.fallback_used) {
    lines.push(`• *Auto-Tukar Mod/Enjin:* \`${res.requested_mode}\` → \`${res.mode}\``);
  }
  lines.push(
    "",
    `_Cara Decode Terbaik:_`,
    `_1. Buka terus fail .wav ke dalam app SSTV Decoder (cth: Robot36 → Import Audio) untuk warna penuh 100% bersih._`,
    `_2. Jika guna speaker/mikrofon, buka app decoder (Auto / ${res.mode}) DAHULU sebelum tekan Play pada audio._`
  );
  return lines.join("\n");
}

function imgExtFromMime(mime) {
  const clean = String(mime || "").split(";")[0].trim().toLowerCase();
  const map = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/gif": ".gif",
    "image/tiff": ".tiff",
  };
  return map[clean] || ".jpg";
}

function extractMessageText(message) {
  if (!message) return "";
  return (
    message.conversation ||
    message.extendedTextMessage?.text ||
    message.imageMessage?.caption ||
    message.videoMessage?.caption ||
    message.documentMessage?.caption ||
    ""
  ).trim();
}

function extractImageInfo(message) {
  if (!message) return null;
  if (message.imageMessage) {
    return {
      ext: imgExtFromMime(message.imageMessage.mimetype),
    };
  }
  if (message.stickerMessage && !message.stickerMessage.isAnimated) {
    return {
      ext: ".webp",
    };
  }
  if (message.documentMessage) {
    const mime = String(message.documentMessage.mimetype || "").toLowerCase();
    const fname = String(message.documentMessage.fileName || "").toLowerCase();
    const imgExts = [".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"];
    const matchedExt = imgExts.find((e) => fname.endsWith(e));
    if (mime.startsWith("image/") || matchedExt) {
      return { ext: matchedExt || imgExtFromMime(mime) };
    }
  }
  return null;
}

function unwrapMessage(message) {
  if (!message) return null;
  let current = message;
  for (let depth = 0; depth < 6; depth++) {
    const next =
      current.ephemeralMessage?.message ||
      current.viewOnceMessage?.message ||
      current.viewOnceMessageV2?.message ||
      current.viewOnceMessageV2Extension?.message ||
      current.documentWithCaptionMessage?.message ||
      current.editedMessage?.message ||
      null;
    if (!next) break;
    current = next;
  }
  return current;
}

function getContextInfo(content) {
  return (
    content?.extendedTextMessage?.contextInfo ||
    content?.imageMessage?.contextInfo ||
    content?.videoMessage?.contextInfo ||
    content?.documentMessage?.contextInfo ||
    null
  );
}

function extractQuotedImage(content, remoteJid, session) {
  const ctx = getContextInfo(content);
  if (!ctx) return null;
  const store = (session || defaultSessionContext).messageStore;
  const rawQuoted =
    ctx.quotedMessage ||
    (ctx.stanzaId
      ? (remoteJid ? store.get(`${remoteJid}:${ctx.stanzaId}`) : undefined) || store.get(ctx.stanzaId)
      : null);
  if (!rawQuoted) return null;
  const unwrapped = unwrapMessage(rawQuoted);
  const imageInfo = extractImageInfo(unwrapped);
  if (!imageInfo) return null;
  return {
    imageInfo,
    downloadableMsg: {
      key: {
        remoteJid,
        id: ctx.stanzaId,
        participant: ctx.participant,
      },
      message: unwrapped,
    },
  };
}

function isSelfChat(remoteJid, sockUser) {
  if (!remoteJid || !sockUser) return false;
  const normRemote = jidNormalizedUser(remoteJid);
  if (sockUser.id && normRemote === jidNormalizedUser(sockUser.id)) return true;
  if (sockUser.lid && normRemote === jidNormalizedUser(sockUser.lid)) return true;
  return false;
}

async function sendText(sock, jid, text, quoted, session) {
  const sent = await sock.sendMessage(jid, { text }, quoted ? { quoted } : undefined);
  rememberSentId(session, sent);
  return sent;
}

async function sendReaction(sock, msg, emoji) {
  try {
    if (!msg?.key?.remoteJid || !msg?.key?.id) return;
    await sock.sendMessage(msg.key.remoteJid, {
      react: { text: emoji, key: msg.key },
    });
  } catch (_) {}
}

async function downloadImageWithRetry(sock, downloadableMsg, retries = 2) {
  let lastErr = null;
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      const buffer = await downloadMediaMessage(
        downloadableMsg,
        "buffer",
        {},
        { logger: pino({ level: "silent" }), reuploadRequest: sock.updateMediaMessage }
      );
      if (buffer && buffer.length > 0) return buffer;
      throw new Error("Fail gambar kosong");
    } catch (err) {
      lastErr = err;
      if (attempt < retries) await sleep(800 * (attempt + 1));
    }
  }
  throw lastErr || new Error("Gagal memuat turun gambar daripada WhatsApp");
}

async function encodeImageAndReply(sock, remoteJid, downloadableMsg, ext, encodeOpts, quoteTarget, session) {
  const tmpImg = makeTempPath(ext);
  let outAudioPath = null;
  let outWavPath = null;

  await sendReaction(sock, quoteTarget, "⏳");
  try {
    if (typeof sock.sendPresenceUpdate === "function") {
      sock.sendPresenceUpdate("recording", remoteJid).catch(() => {});
    }
  } catch (_) {}

  // If queue is busy or encoding might take a while on Render free tier, inform user gently
  let slowTimer = null;
  if (activeEncodes >= MAX_CONCURRENT_ENCODES) {
    await sendText(
      sock,
      remoteJid,
      `⏳ *Sedang beratur untuk jana audio SSTV (${encodeOpts.mode})...* Sila tunggu sebentar.`,
      quoteTarget,
      session
    ).catch(() => {});
  } else {
    slowTimer = setTimeout(() => {
      sendText(
        sock,
        remoteJid,
        `⏳ *Sedang menjana audio SSTV HD (\`${encodeOpts.mode}\`)...* Sila tunggu sebentar.`,
        quoteTarget,
        session
      ).catch(() => {});
    }, 6000);
    if (typeof slowTimer.unref === "function") slowTimer.unref();
  }

  try {
    const buffer = await downloadImageWithRetry(sock, downloadableMsg, 2);
    fs.writeFileSync(tmpImg, buffer);

    const encoded = await withEncodeSlot(() => encodeImageToSstvAudio(tmpImg, encodeOpts));
    if (slowTimer) {
      clearTimeout(slowTimer);
      slowTimer = null;
    }

    outAudioPath = encoded.audioPath;
    outWavPath = encoded.wavPath && encoded.wavPath !== outAudioPath ? encoded.wavPath : null;

    const audioBuf = fs.readFileSync(outAudioPath);
    const isPrimaryWav = String(encoded.mimetype || "").includes("wav");

    if (isPrimaryWav) {
      // Send lossless WAV as downloadable audio document so WhatsApp never strips or fails to play it
      const wavName = `SSTV_${encoded.mode}_${Date.now()}.wav`;
      const sentDoc = await sock.sendMessage(
        remoteJid,
        {
          document: audioBuf,
          mimetype: "audio/wav",
          fileName: wavName,
          caption: formatEncodeCaption(encoded, false),
        },
        { quoted: quoteTarget }
      );
      rememberSentId(session, sentDoc);
    } else {
      // 1. Send HD Voice Note (192k CBR Opus audio mode) for instant inline playback
      const sentAudio = await sock.sendMessage(
        remoteJid,
        {
          audio: audioBuf,
          mimetype: encoded.mimetype,
          ptt: Boolean(encoded.ptt),
        },
        { quoted: quoteTarget }
      );
      rememberSentId(session, sentAudio);

      // 2. Also send FULL Lossless WAV file (48kHz 16-bit PCM) for 100% zero-noise decoding!
      let sentWavCompanion = false;
      if (outWavPath && fs.existsSync(outWavPath)) {
        try {
          const wavBuf = fs.readFileSync(outWavPath);
          const wavName = `SSTV_${encoded.mode}_Lossless.wav`;
          const sentDoc = await sock.sendMessage(
            remoteJid,
            {
              document: wavBuf,
              mimetype: "audio/wav",
              fileName: wavName,
              caption: formatEncodeCaption(encoded, true),
            },
            { quoted: quoteTarget }
          );
          rememberSentId(session, sentDoc);
          sentWavCompanion = true;
        } catch (wavErr) {
          console.warn("[SSTV WAV Companion Warning]", wavErr?.message || wavErr);
        }
      }

      if (!sentWavCompanion) {
        await sendText(sock, remoteJid, formatEncodeCaption(encoded, false), undefined, session);
      }
    }

    if (session) {
      session.stats.encoded += 1;
      if (session.connectedAt !== null) saveSessionMeta(session);
    }

    await sendReaction(sock, quoteTarget, "✅");
  } catch (err) {
    if (slowTimer) {
      clearTimeout(slowTimer);
      slowTimer = null;
    }
    console.error("[SSTV Encode Error]", err);
    await sendReaction(sock, quoteTarget, "❌");
    await sendText(
      sock,
      remoteJid,
      `❌ *Gagal menjana audio SSTV:* ${err.message || err}\n_Tip: Pastikan mesej yang di-Reply ialah gambar yang sah (JPG/PNG/WEBP) dan cuba semula._`,
      quoteTarget,
      session
    );
  } finally {
    if (slowTimer) clearTimeout(slowTimer);
    safeUnlink(tmpImg);
    safeUnlink(outAudioPath);
    safeUnlink(outWavPath);
    try {
      if (typeof sock.sendPresenceUpdate === "function") {
        sock.sendPresenceUpdate("paused", remoteJid).catch(() => {});
      }
    } catch (_) {}
  }
}

const TVENCODE_COMMANDS = new Set(["/tvencode", "!tvencode", "/sstv", "!sstv", "/encode", "!encode"]);
const EXPLICIT_COMMANDS = new Set([
  "/help",
  "!help",
  "/start",
  "!start",
  "/tvhelp",
  "!tvhelp",
  "/tvencode",
  "!tvencode",
  "/sstv",
  "!sstv",
  "/encode",
  "!encode",
  "/tvmodes",
  "!tvmodes",
  "/modes",
  "!modes",
  "/tvmode",
  "!tvmode",
  "/mode",
  "!mode",
  "/masa",
  "!masa",
  "/sesi",
  "!sesi",
]);

async function handleIncomingMessage(sock, msg, session = defaultSessionContext) {
  if (!msg || !msg.message) return;
  const remoteJid = msg.key?.remoteJid;
  if (!remoteJid || remoteJid === "status@broadcast") return;
  if (session.sentByBotIds.has(msg.key?.id)) return;

  const selfChat = isSelfChat(remoteJid, sock.user);

  // Unwrap ephemeral / viewOnce / edited wrappers if present
  const content = unwrapMessage(msg.message) || msg.message;
  const text = extractMessageText(content);
  const firstWord = text ? text.split(/\s+/)[0].toLowerCase() : "";
  const rest = text ? text.slice(firstWord.length).trim() : "";

  // Safeguard: never re-process our own formatted bot replies
  if (msg.key?.fromMe && BOT_REPLY_PREFIXES.some((p) => text.startsWith(p))) {
    return;
  }

  const isExplicitCmd = EXPLICIT_COMMANDS.has(firstWord);
  if (msg.key?.fromMe && !selfChat && !isExplicitCmd) {
    return;
  }

  if (!text) return;

  const currentDefaultMode = getChatMode(session, remoteJid);

  // 1. `/tvencode` (either as caption on an image, or as a Reply to an uploaded image)
  if (TVENCODE_COMMANDS.has(firstWord)) {
    const encodeOpts = parseTvEncodeArgs(rest, currentDefaultMode);

    // Case A: Image uploaded directly with `/tvencode` in its caption
    const directImg = extractImageInfo(content);
    if (directImg) {
      await encodeImageAndReply(sock, remoteJid, msg, directImg.ext, encodeOpts, msg, session);
      return;
    }

    // Case B: Reply `/tvencode` on an uploaded image (primary workflow!)
    const quoted = extractQuotedImage(content, remoteJid, session);
    if (!quoted) {
      await sendText(
        sock,
        remoteJid,
        [
          "⚠️ Sila *Reply* pada mesej gambar dengan `/tvencode` (atau hantar gambar bersama kapsyen `/tvencode`).",
          `Contoh: Reply gambar dengan \`/tvencode\` (lalai: \`${currentDefaultMode}\`), \`/tvencode MartinM1\`, atau \`/tvencode PD120 --wav\`.`,
        ].join("\n"),
        msg,
        session
      );
      return;
    }

    await encodeImageAndReply(
      sock,
      remoteJid,
      quoted.downloadableMsg,
      quoted.imageInfo.ext,
      encodeOpts,
      msg,
      session
    );
    return;
  }

  // 2. `/tvmodes` — list all supported SSTV modes
  if (["/tvmodes", "!tvmodes", "/modes", "!modes"].includes(firstWord)) {
    await sendText(sock, remoteJid, formatModesText(currentDefaultMode), msg, session);
    return;
  }

  // 3. `/tvmode <mod>` — set default SSTV mode for this chat
  if (["/tvmode", "!tvmode", "/mode", "!mode"].includes(firstWord)) {
    if (!rest) {
      await sendText(
        sock,
        remoteJid,
        `📺 Mod SSTV lalai bagi chat ini: \`${currentDefaultMode}\`\nTukar dengan \`/tvmode MartinM1\` atau taip \`/tvmodes\` untuk senarai penuh.`,
        msg,
        session
      );
      return;
    }
    const resolved = resolveModeName(rest);
    if (!resolved) {
      await sendText(
        sock,
        remoteJid,
        `⚠️ Mod SSTV \`${rest}\` tidak dikenali. Taip \`/tvmodes\` untuk lihat semua mod yang disokong.`,
        msg,
        session
      );
      return;
    }
    session.chatDefaultMode.set(remoteJid, resolved);
    await sendText(
      sock,
      remoteJid,
      `✅ Mod SSTV lalai bagi chat ini ditukar kepada \`${resolved}\`.\nSekarang bila anda Reply gambar dengan \`/tvencode\`, ia akan guna mod \`${resolved}\`.`,
      msg,
      session
    );
    return;
  }

  // 4. Session remaining time check (`/masa` | `/sesi`)
  if (["/masa", "!masa", "/sesi", "!sesi"].includes(firstWord)) {
    if (session.expiresAt) {
      const remaining = Math.max(0, session.expiresAt - Date.now());
      await sendText(
        sock,
        remoteJid,
        `⏱️ *Status Sesi SSTV Encoder*\n• Baki masa: *${formatRemainingMs(remaining)}*\n• Had sesi: ${SESSION_TTL_MINUTES} minit (auto-logout selepas tamat)\n• Mod lalai chat ini: \`${currentDefaultMode}\`\n• Jumlah gambar di-encode: *${session.stats.encoded}*`,
        msg,
        session
      );
    } else {
      await sendText(
        sock,
        remoteJid,
        `⏱️ Had sesi SSTV Encoder ialah *${SESSION_TTL_MINUTES} minit* setiap sambungan.`,
        msg,
        session
      );
    }
    return;
  }

  // 5. `/help`
  if (["/help", "!help", "/start", "!start", "/tvhelp", "!tvhelp"].includes(firstWord)) {
    await sendText(sock, remoteJid, HELP_TEXT, msg, session);
    return;
  }
}

// ============================================================================
// Multi-Session Manager (max MAX_SESSIONS concurrent users, 1h auto-logout)
// ============================================================================

const sessions = new Map(); // sessionId -> SessionContext
let pairingSessionId = null;
let cachedBaileysVersion = null;
let cachedBaileysVersionAt = 0;
let ensurePairingTimer = null;

async function getBaileysVersionCached() {
  const now = Date.now();
  if (cachedBaileysVersion && now - cachedBaileysVersionAt < 6 * 3600 * 1000) {
    return cachedBaileysVersion;
  }
  const { version } = await fetchLatestBaileysVersion();
  cachedBaileysVersion = version;
  cachedBaileysVersionAt = now;
  return version;
}

function generateSessionId() {
  return `session_${Date.now().toString(36)}_${crypto.randomBytes(3).toString("hex")}`;
}

function getActiveSessions() {
  return Array.from(sessions.values())
    .filter((s) => s.connectedAt !== null && s.status !== "logging_out")
    .sort((a, b) => (a.connectedAt || 0) - (b.connectedAt || 0));
}

function getPairingSession() {
  if (!pairingSessionId) return null;
  const s = sessions.get(pairingSessionId);
  if (!s || !s.isPairing || s.status === "logging_out") {
    pairingSessionId = null;
    return null;
  }
  return s;
}

function getSessionMetaPath(authDir) {
  return path.join(authDir, "session_meta.json");
}

function saveSessionMeta(session) {
  try {
    fs.mkdirSync(session.authDir, { recursive: true });
    const meta = {
      id: session.id,
      userJid: session.userJid,
      phone: session.phone,
      name: session.name,
      connectedAt: session.connectedAt,
      expiresAt: session.expiresAt,
      encoded: session.stats.encoded,
    };
    fs.writeFileSync(getSessionMetaPath(session.authDir), JSON.stringify(meta, null, 2), "utf8");
  } catch (err) {
    console.error(`[${session.id}] Gagal simpan metadata sesi:`, err.message || err);
  }
}

function loadSessionMeta(authDir) {
  try {
    const p = getSessionMetaPath(authDir);
    if (!fs.existsSync(p)) return null;
    return JSON.parse(fs.readFileSync(p, "utf8"));
  } catch (_) {
    return null;
  }
}

function clearSessionTimers(session) {
  if (session.reconnectTimer) {
    clearTimeout(session.reconnectTimer);
    session.reconnectTimer = null;
  }
  if (session.expiryTimer) {
    clearTimeout(session.expiryTimer);
    session.expiryTimer = null;
  }
}

function scheduleSessionExpiry(session) {
  if (session.expiryTimer) {
    clearTimeout(session.expiryTimer);
    session.expiryTimer = null;
  }
  if (!session.expiresAt) return;
  const remaining = session.expiresAt - Date.now();
  if (remaining <= 0) {
    logoutSession(session.id, "expired").catch((err) => {
      console.error(`[${session.id}] Ralat auto-logout:`, err);
    });
    return;
  }
  session.expiryTimer = setTimeout(() => {
    session.expiryTimer = null;
    logoutSession(session.id, "expired").catch((err) => {
      console.error(`[${session.id}] Ralat auto-logout:`, err);
    });
  }, remaining);
  if (typeof session.expiryTimer.unref === "function") {
    session.expiryTimer.unref();
  }
}

function scheduleSessionReconnect(session, delayMs = 2500) {
  if (!sessions.has(session.id) || session.status === "logging_out") return;
  if (session.reconnectTimer) return;
  session.reconnectTimer = setTimeout(() => {
    session.reconnectTimer = null;
    if (!sessions.has(session.id) || session.status === "logging_out") return;
    if (session.expiresAt && Date.now() >= session.expiresAt) {
      logoutSession(session.id, "expired").catch(() => {});
      return;
    }
    startSessionSocket(session).catch((err) => {
      session.lastError = String(err?.message || err);
      console.error(`[${session.id}] Ralat menyambung semula WhatsApp:`, err);
      scheduleSessionReconnect(session, 5000);
    });
  }, delayMs);
}

function scheduleEnsurePairing(delayMs = 1500) {
  if (ensurePairingTimer) return;
  ensurePairingTimer = setTimeout(() => {
    ensurePairingTimer = null;
    ensurePairingSession().catch((err) => {
      console.error("[Pairing] Ralat menyediakan sesi QR baharu:", err);
    });
  }, delayMs);
}

async function destroySession(sessionId, options = {}) {
  const { callLogout = false, notifyReason = null, removeAuth = true } = options;
  const session = sessions.get(sessionId);
  if (!session) return false;

  session.status = "logging_out";
  clearSessionTimers(session);

  if (pairingSessionId === sessionId) {
    pairingSessionId = null;
  }

  const sock = session.sock;
  session.sock = null;

  if (sock) {
    if (notifyReason && session.userJid) {
      try {
        await Promise.race([sock.sendMessage(session.userJid, { text: notifyReason }), sleep(3000)]);
      } catch (_) {}
    }

    if (callLogout) {
      try {
        await Promise.race([sock.logout(), sleep(4000)]);
      } catch (_) {}
    }

    try {
      sock.ev.removeAllListeners();
      sock.end(undefined);
    } catch (_) {}
  }

  session.messageStore.clear();
  session.sentByBotIds.clear();
  session.chatDefaultMode.clear();
  session.msgRetryCounterCache.flushAll();
  sessions.delete(sessionId);

  if (removeAuth) {
    try {
      fs.rmSync(session.authDir, { recursive: true, force: true });
    } catch (_) {}
  }

  return true;
}

async function logoutSession(sessionId, reason = "manual") {
  const session = sessions.get(sessionId);
  if (!session || session.status === "logging_out") return false;

  const label = session.phone ? formatPhoneDisplay(session.phone, false) : sessionId;
  let notifyText = null;
  if (reason === "expired") {
    notifyText = [
      "⏱️ *Tempoh Sesi 1 Jam Tamat*",
      `Sesi SSTV Encoder anda (${SESSION_TTL_MINUTES} minit) telah tamat dan peranti telah dilog keluar secara automatik.`,
      "Sila imbas kod QR baharu di halaman `/qr` jika ingin guna semula.",
    ].join("\n");
  } else if (reason === "full") {
    notifyText = `🚫 *Had Maksimum Pengguna (${MAX_SESSIONS}/${MAX_SESSIONS})*\nSemua slot sedang digunakan. Sila cuba semula selepas salah satu sesi tamat.`;
  }

  console.log(`🔒 [${sessionId}] Log keluar (${reason}) untuk pengguna ${label}`);
  await destroySession(sessionId, {
    callLogout: reason !== "remote_logout" && reason !== "pairing_reset",
    notifyReason: notifyText,
    removeAuth: true,
  });

  scheduleEnsurePairing(800);
  return true;
}

async function ensurePairingSession() {
  const activeCount = getActiveSessions().length;
  if (activeCount >= MAX_SESSIONS) {
    const existingPairing = getPairingSession();
    if (existingPairing) {
      await destroySession(existingPairing.id, { callLogout: false, removeAuth: true });
    }
    return null;
  }

  const existing = getPairingSession();
  if (existing) return existing;

  const id = generateSessionId();
  const session = createSessionContext(id, { isPairing: true });
  sessions.set(id, session);
  pairingSessionId = id;

  try {
    await startSessionSocket(session);
  } catch (err) {
    session.lastError = String(err?.message || err);
    console.error(`[${id}] Gagal memulakan sesi QR:`, err);
    scheduleSessionReconnect(session, 4000);
  }
  return session;
}

async function refreshPairingSession() {
  const existing = getPairingSession();
  if (existing) {
    await destroySession(existing.id, { callLogout: false, removeAuth: true });
  }
  return ensurePairingSession();
}

async function resetAllSessions() {
  const ids = Array.from(sessions.keys());
  for (const id of ids) {
    await destroySession(id, { callLogout: true, removeAuth: true });
  }
  try {
    fs.rmSync(AUTH_DIR, { recursive: true, force: true });
  } catch (_) {}
  scheduleEnsurePairing(800);
}

async function startSessionSocket(session) {
  if (!sessions.has(session.id) || session.status === "logging_out") return;

  if (session.sock) {
    try {
      session.sock.ev.removeAllListeners();
      session.sock.end(undefined);
    } catch (_) {}
    session.sock = null;
  }

  fs.mkdirSync(session.authDir, { recursive: true });
  const { state: authState, saveCreds } = await useMultiFileAuthState(session.authDir);
  const version = await getBaileysVersionCached();
  const waLogger = pino({ level: "warn" });

  const sock = makeWASocket({
    version,
    auth: {
      creds: authState.creds,
      keys: makeCacheableSignalKeyStore(authState.keys, waLogger),
    },
    logger: waLogger,
    browser: Browsers.ubuntu("Chrome"),
    printQRInTerminal: false,
    syncFullHistory: false,
    markOnlineOnConnect: false,
    keepAliveIntervalMs: 30000,
    retryRequestDelayMs: 500,
    msgRetryCounterCache: session.msgRetryCounterCache,
    getMessage: async (key) => {
      if (!key?.id) return undefined;
      return (
        (key.remoteJid ? session.messageStore.get(`${key.remoteJid}:${key.id}`) : undefined) ||
        session.messageStore.get(key.id) ||
        undefined
      );
    },
  });

  session.sock = sock;

  sock.ev.on("creds.update", saveCreds);

  sock.ev.on("connection.update", async (update) => {
    if (session.sock !== sock || session.status === "logging_out") return;
    const { connection, lastDisconnect, qr } = update;

    if (qr) {
      if (session.connectedAt !== null) {
        console.log(`⚠️ [${session.id}] Sesi aktif diminta imbas QR semula — dibersihkan.`);
        await logoutSession(session.id, "remote_logout");
        return;
      }
      session.status = "waiting_qr";
      session.qrText = qr;
      session.lastError = null;
      try {
        session.qrDataUrl = await QRCode.toDataURL(qr, { width: 320, margin: 2 });
        const asciiQr = await QRCode.toString(qr, { type: "terminal", small: true });
        console.log(`\n=== [${session.id}] IMBAS KOD QR WHATSAPP (${getActiveSessions().length}/${MAX_SESSIONS} aktif) ===\n${asciiQr}`);
      } catch (err) {
        console.error(`[${session.id}] Gagal jana imej QR:`, err);
      }
    }

    if (connection === "open") {
      const rawJid = sock.user?.id || "";
      const normJid = rawJid ? jidNormalizedUser(rawJid) : null;
      const phone = extractPhoneFromJid(rawJid);
      const displayName = sock.user?.name || session.name || "";

      if (normJid) {
        const duplicates = getActiveSessions().filter((s) => s.id !== session.id && s.userJid === normJid);
        for (const dup of duplicates) {
          console.log(`♻️ [${session.id}] Menggantikan sesi lama ${dup.id} bagi pengguna ${phone}`);
          await destroySession(dup.id, {
            callLogout: Boolean(dup.rawJid && dup.rawJid !== rawJid),
            removeAuth: true,
          });
        }
      }

      const otherActiveCount = getActiveSessions().filter((s) => s.id !== session.id).length;
      if (session.connectedAt === null && otherActiveCount >= MAX_SESSIONS) {
        session.rawJid = rawJid;
        session.userJid = normJid;
        session.phone = phone;
        await logoutSession(session.id, "full");
        return;
      }

      session.rawJid = rawJid;
      session.userJid = normJid;
      session.phone = phone;
      session.name = displayName;
      session.qrText = null;
      session.qrDataUrl = null;
      session.lastError = null;
      session.status = "connected";

      const isNewConnection = session.connectedAt === null;
      if (isNewConnection) {
        const now = Date.now();
        session.connectedAt = now;
        session.expiresAt = now + SESSION_TTL_MS;
        session.isPairing = false;
        if (pairingSessionId === session.id) {
          pairingSessionId = null;
        }
      } else if (session.expiresAt && Date.now() >= session.expiresAt) {
        await logoutSession(session.id, "expired");
        return;
      }

      saveSessionMeta(session);
      scheduleSessionExpiry(session);

      const activeTotal = getActiveSessions().length;
      console.log(
        `✅ [${session.id}] Disambung: ${displayName || "WhatsApp"} (${phone || rawJid}) | Aktif: ${activeTotal}/${MAX_SESSIONS} | Baki: ${formatRemainingMs(session.expiresAt - Date.now())}`
      );

      if (isNewConnection && activeTotal < MAX_SESSIONS) {
        scheduleEnsurePairing(800);
      }
    }

    if (connection === "close") {
      const statusCode = lastDisconnect?.error?.output?.statusCode;
      const loggedOut = statusCode === DisconnectReason.loggedOut;
      const badSession =
        statusCode === DisconnectReason.badSession ||
        statusCode === DisconnectReason.connectionReplaced;
      const restartRequired = statusCode === DisconnectReason.restartRequired;
      const timedOut = statusCode === DisconnectReason.timedOut;

      session.lastError = lastDisconnect?.error?.message || `Disconnect code ${statusCode}`;
      console.log(`⚠️ [${session.id}] Terputus (kod=${statusCode}, pairing=${session.isPairing}).`);

      if (session.connectedAt === null) {
        if (restartRequired) {
          session.status = "reconnecting";
          scheduleSessionReconnect(session, 500);
          return;
        }
        await destroySession(session.id, { callLogout: false, removeAuth: true });
        scheduleEnsurePairing(1500);
        return;
      }

      if (session.expiresAt && Date.now() >= session.expiresAt) {
        await logoutSession(session.id, "expired");
        return;
      }

      if (loggedOut || badSession) {
        await logoutSession(session.id, "remote_logout");
        return;
      }

      session.status = "reconnecting";
      scheduleSessionReconnect(session, timedOut ? 2000 : 3000);
    }
  });

  sock.ev.on("messages.upsert", async ({ messages, type }) => {
    if (type !== "notify" || session.status === "logging_out") return;
    if (session.expiresAt && Date.now() >= session.expiresAt) {
      logoutSession(session.id, "expired").catch(() => {});
      return;
    }
    for (const msg of messages) {
      rememberMessageContent(session, msg);
      try {
        await handleIncomingMessage(sock, msg, session);
      } catch (err) {
        console.error(`[${session.id}][Message Handler Error]`, err);
      }
    }
  });
}

function sweepExpiredSessions() {
  const now = Date.now();
  for (const session of getActiveSessions()) {
    if (session.expiresAt && now >= session.expiresAt) {
      logoutSession(session.id, "expired").catch((err) => {
        console.error(`[${session.id}] Ralat sweep auto-logout:`, err);
      });
    }
  }
}

async function restoreSavedSessions() {
  fs.mkdirSync(AUTH_DIR, { recursive: true });
  const entries = fs.readdirSync(AUTH_DIR, { withFileTypes: true });
  const now = Date.now();
  let restored = 0;

  for (const entry of entries) {
    const fullPath = path.join(AUTH_DIR, entry.name);
    if (!entry.isDirectory() || !entry.name.startsWith("session_")) {
      try {
        fs.rmSync(fullPath, { recursive: true, force: true });
      } catch (_) {}
      continue;
    }

    const meta = loadSessionMeta(fullPath);
    const credsPath = path.join(fullPath, "creds.json");
    if (!meta || !meta.connectedAt || !meta.expiresAt || meta.expiresAt <= now || !fs.existsSync(credsPath)) {
      try {
        fs.rmSync(fullPath, { recursive: true, force: true });
      } catch (_) {}
      continue;
    }

    if (restored >= MAX_SESSIONS) {
      try {
        fs.rmSync(fullPath, { recursive: true, force: true });
      } catch (_) {}
      continue;
    }

    const session = createSessionContext(entry.name, {
      isPairing: false,
      userJid: meta.userJid,
      phone: meta.phone,
      name: meta.name,
      connectedAt: meta.connectedAt,
      expiresAt: meta.expiresAt,
      encoded: meta.encoded,
    });
    sessions.set(session.id, session);
    scheduleSessionExpiry(session);
    restored += 1;
    startSessionSocket(session).catch((err) => {
      session.lastError = String(err?.message || err);
      scheduleSessionReconnect(session, 4000);
    });
  }

  console.log(`🔄 Memulihkan ${restored} sesi aktif daripada cakera (maksimum ${MAX_SESSIONS} pengguna).`);
  await ensurePairingSession();
}

function getPublicStatusSnapshot(includeQrData = true) {
  const now = Date.now();
  const active = getActiveSessions();
  const pairing = getPairingSession();

  const serializedSessions = active.map((s, idx) => {
    const remainingMs = s.expiresAt ? Math.max(0, s.expiresAt - now) : 0;
    return {
      slot: idx + 1,
      id: s.id,
      name: s.name || "Pengguna WhatsApp",
      phone: formatPhoneDisplay(s.phone),
      status: s.status,
      connected_at: s.connectedAt ? new Date(s.connectedAt).toISOString() : null,
      expires_at: s.expiresAt ? new Date(s.expiresAt).toISOString() : null,
      expires_at_ms: s.expiresAt || null,
      remaining_sec: Math.ceil(remainingMs / 1000),
      remaining_human: formatRemainingMs(remainingMs),
      encoded_count: s.stats.encoded,
    };
  });

  const nextFreeAtMs =
    active.length >= MAX_SESSIONS
      ? active.reduce((min, s) => (s.expiresAt && s.expiresAt < min ? s.expiresAt : min), Infinity)
      : null;

  return {
    default_mode: DEFAULT_SSTV_MODE,
    max_sessions: MAX_SESSIONS,
    session_ttl_minutes: SESSION_TTL_MINUTES,
    active_count: active.length,
    available_slots: Math.max(0, MAX_SESSIONS - active.length),
    is_full: active.length >= MAX_SESSIONS,
    next_slot_free_at_ms: Number.isFinite(nextFreeAtMs) ? nextFreeAtMs : null,
    pairing: pairing
      ? {
          id: pairing.id,
          status: pairing.status,
          has_qr: Boolean(pairing.qrDataUrl),
          qr_data_url: includeQrData ? pairing.qrDataUrl : undefined,
          last_error: pairing.lastError,
        }
      : null,
    sessions: serializedSessions,
  };
}

// ============================================================================
// Web Dashboard UI (/qr & /)
// ============================================================================

function renderQrHtml() {
  const snap = getPublicStatusSnapshot(true);
  const nextSlotNumber = snap.active_count + 1;

  let qrCardHtml = "";
  if (snap.is_full) {
    const nextFreeMs = snap.next_slot_free_at_ms;
    const waitHtml = nextFreeMs
      ? `<p class="small">Slot terawal dijangka kosong dalam: <b class="countdown" data-expires-ms="${nextFreeMs}">${escapeHtml(formatRemainingMs(nextFreeMs - Date.now()))}</b></p>`
      : "";
    qrCardHtml = `
      <div class="badge full">🚫 SLOT PENUH (${snap.active_count} / ${snap.max_sessions})</div>
      <p>Semua <b>${snap.max_sessions} slot pengguna serentak</b> sedang digunakan.</p>
      ${waitHtml}
      <p class="small">Halaman ini akan memaparkan kod QR baharu secara automatik sebaik sahaja satu slot kosong.</p>
    `;
  } else if (snap.pairing && snap.pairing.qr_data_url) {
    qrCardHtml = `
      <div class="badge warn">📱 IMBAS KOD QR (Slot #${nextSlotNumber} / ${snap.max_sessions})</div>
      <p>Buka <b>WhatsApp</b> di telefon → <b>Peranti Dipautkan (Linked Devices)</b> → <b>Pautkan Peranti</b> → imbas QR di bawah:</p>
      <img id="qr-img" src="${snap.pairing.qr_data_url}" alt="WhatsApp QR Code" class="qr" />
      <p class="small">⏱️ Tempoh aktif setiap pengguna ialah <b>${snap.session_ttl_minutes} minit (1 jam)</b> sebelum auto-logout.</p>
      <p class="small">Selepas anda berjaya imbas, kod QR baharu akan dijana untuk pengguna seterusnya.</p>
      <form method="POST" action="/qr/refresh" style="margin-top:12px">
        <button type="submit" class="btn secondary">🔄 Jana Semula Kod QR</button>
      </form>
    `;
  } else {
    const statusText = snap.pairing ? snap.pairing.status : "preparing";
    const errText = snap.pairing?.last_error ? `<p class="small">Info: ${escapeHtml(snap.pairing.last_error)}</p>` : "";
    qrCardHtml = `
      <div class="badge info">⏳ MENYEDIAKAN KOD QR...</div>
      <p>Status semasa: <code>${escapeHtml(statusText)}</code></p>
      ${errText}
      <p class="small">Kod QR akan muncul secara automatik dalam beberapa saat.</p>
    `;
  }

  let usersRowsHtml = "";
  if (snap.sessions.length === 0) {
    usersRowsHtml = `
      <div class="empty-state">
        Tiada pengguna sedang bersambung buat masa ini.<br/>
        <span class="small">Imbas kod QR di atas untuk mula menggunakan SSTV Encoder.</span>
      </div>
    `;
  } else {
    usersRowsHtml = snap.sessions
      .map((s) => {
        const statusBadge =
          s.status === "connected"
            ? '<span class="pill ok">AKTIF</span>'
            : '<span class="pill info">SAMBUNG SEMULA</span>';
        return `
          <div class="user-item">
            <div class="user-main">
              <div class="user-title">
                <span class="slot-tag">#${s.slot}</span>
                <strong>${escapeHtml(s.name)}</strong>
                ${statusBadge}
              </div>
              <div class="user-meta">
                <span>📱 <code>${escapeHtml(s.phone)}</code></span>
                <span>🕒 Mula: <span class="local-time" data-iso="${escapeHtml(s.connected_at || "")}">${escapeHtml(s.connected_at || "-")}</span></span>
                <span>📺 SSTV Encode: <b>${s.encoded_count}</b></span>
              </div>
            </div>
            <div class="user-actions">
              <div class="timer-box">
                <span class="timer-label">Baki Masa</span>
                <span class="countdown timer-val" data-expires-ms="${s.expires_at_ms || 0}">${escapeHtml(s.remaining_human)}</span>
              </div>
              <form method="POST" action="/logout" onsubmit="return confirm('Log keluar sesi ini sekarang?');">
                <input type="hidden" name="id" value="${escapeHtml(s.id)}" />
                <button type="submit" class="btn danger-sm">Log Keluar</button>
              </form>
            </div>
          </div>
        `;
      })
      .join("");
  }

  const initialFingerprint = JSON.stringify({
    active: snap.sessions.map((s) => [s.id, s.status, s.encoded_count]),
    qr: snap.pairing?.qr_data_url ? snap.pairing.qr_data_url.slice(-32) : null,
    is_full: snap.is_full,
  });

  return `<!DOCTYPE html>
<html lang="ms">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <noscript><meta http-equiv="refresh" content="5"></noscript>
  <title>SSTV Encoder — WhatsApp QR (${snap.active_count}/${snap.max_sessions})</title>
  <style>
    * { box-sizing: border-box; }
    body {
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #0f172a;
      color: #e2e8f0;
      margin: 0;
      padding: 20px 16px 40px;
      min-height: 100vh;
    }
    .container { max-width: 960px; margin: 0 auto; }
    .header { text-align: center; margin-bottom: 20px; }
    h1 { margin: 0 0 8px; font-size: 1.6rem; color: #38bdf8; }
    .stats-bar {
      display: flex; flex-wrap: wrap; justify-content: center; gap: 10px;
      margin-top: 10px;
    }
    .stat-chip {
      background: #1e293b; border: 1px solid #334155; border-radius: 999px;
      padding: 6px 14px; font-size: 0.85rem; color: #cbd5e1;
    }
    .stat-chip b { color: #38bdf8; }
    .grid {
      display: grid;
      grid-template-columns: minmax(290px, 380px) 1fr;
      gap: 18px;
      align-items: start;
    }
    @media (max-width: 780px) {
      .grid { grid-template-columns: 1fr; }
    }
    .card {
      background: #1e293b;
      border: 1px solid #334155;
      border-radius: 16px;
      padding: 22px;
      box-shadow: 0 18px 36px rgba(0,0,0,0.35);
    }
    .card.center { text-align: center; }
    h2 { margin: 0 0 14px; font-size: 1.08rem; color: #f8fafc; display: flex; justify-content: space-between; align-items: center; }
    .badge { display: inline-block; padding: 6px 14px; border-radius: 999px; font-weight: 700; font-size: 0.82rem; margin-bottom: 12px; }
    .ok { background: #14532d; color: #86efac; }
    .warn { background: #713f12; color: #fde047; }
    .info { background: #1e3a8a; color: #93c5fd; }
    .full { background: #7f1d1d; color: #fecaca; }
    .pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.7rem; font-weight: 700; }
    .qr { background: #fff; padding: 12px; border-radius: 12px; margin: 12px auto; max-width: 260px; width: 100%; display: block; }
    code { background: #0f172a; padding: 2px 6px; border-radius: 6px; color: #38bdf8; font-size: 0.85em; }
    .small { font-size: 0.84rem; color: #94a3b8; line-height: 1.45; }
    .btn {
      border: none; padding: 8px 14px; border-radius: 8px; cursor: pointer;
      font-size: 0.84rem; font-weight: 600;
    }
    .btn.secondary { background: #334155; color: #e2e8f0; }
    .btn.secondary:hover { background: #475569; }
    .btn.danger { background: #7f1d1d; color: #fecaca; }
    .btn.danger:hover { background: #991b1b; }
    .btn.danger-sm { background: #7f1d1d; color: #fecaca; padding: 6px 10px; font-size: 0.78rem; }
    .btn.danger-sm:hover { background: #991b1b; }
    .user-list { display: flex; flex-direction: column; gap: 10px; }
    .user-item {
      background: #0f172a;
      border: 1px solid #334155;
      border-radius: 12px;
      padding: 12px 14px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    .user-title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }
    .slot-tag {
      background: #1e293b; color: #38bdf8; border: 1px solid #334155;
      border-radius: 6px; padding: 1px 7px; font-size: 0.78rem; font-weight: 700;
    }
    .user-meta { display: flex; flex-wrap: wrap; gap: 8px 14px; font-size: 0.8rem; color: #94a3b8; }
    .user-actions { display: flex; align-items: center; gap: 10px; margin-left: auto; }
    .timer-box { text-align: right; }
    .timer-label { display: block; font-size: 0.68rem; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.04em; }
    .timer-val { font-variant-numeric: tabular-nums; font-weight: 700; color: #fde047; font-size: 0.95rem; }
    .empty-state {
      text-align: center; padding: 28px 16px; color: #94a3b8;
      border: 1px dashed #334155; border-radius: 12px;
    }
    .tips {
      margin-top: 16px; padding-top: 14px; border-top: 1px solid #334155;
      font-size: 0.82rem; color: #94a3b8; line-height: 1.5;
    }
    .footer-actions { margin-top: 16px; display: flex; justify-content: flex-end; }
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <h1>📺 SSTV Encoder WhatsApp</h1>
      <div class="stats-bar">
        <span class="stat-chip">👥 Pengguna Aktif: <b>${snap.active_count} / ${snap.max_sessions}</b></span>
        <span class="stat-chip">🟢 Slot Kosong: <b>${snap.available_slots}</b></span>
        <span class="stat-chip">📺 Mod Lalai: <b>${escapeHtml(snap.default_mode)}</b></span>
        <span class="stat-chip">⏱️ Had Masa: <b>${snap.session_ttl_minutes} minit / sesi</b></span>
      </div>
    </div>

    <div class="grid">
      <div class="card center">
        <h2>Pautkan Peranti Baharu</h2>
        ${qrCardHtml}
      </div>

      <div class="card">
        <h2>
          <span>👥 Info Pengguna Aktif</span>
          <span class="small">${snap.active_count} daripada ${snap.max_sessions} slot</span>
        </h2>
        <div class="user-list">
          ${usersRowsHtml}
        </div>
        <div class="tips">
          <b>Tip guna di WhatsApp:</b> Bila ada gambar dimuat naik, cuma <b>Reply</b> gambar tersebut dengan <code>/tvencode</code> (atau <code>/tvencode MartinM1</code> / <code>/tvencode PD120</code>) untuk jana audio SSTV. Taip <code>/tvmodes</code> untuk senarai mod dan <code>/masa</code> untuk semak baki sesi.
        </div>
        ${
          snap.active_count > 0
            ? `<div class="footer-actions">
                <form method="POST" action="/reset" onsubmit="return confirm('Log keluar SEMUA pengguna aktif dan jana QR baharu?');">
                  <button type="submit" class="btn danger">Log Keluar Semua Sesi</button>
                </form>
              </div>`
            : ""
        }
      </div>
    </div>
  </div>

  <script>
    (function () {
      const initialFp = ${JSON.stringify(initialFingerprint)};

      function formatRem(ms) {
        const s = Math.max(0, Math.floor(ms / 1000));
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        const r = s % 60;
        if (h > 0) return h + "j " + String(m).padStart(2, "0") + "m " + String(r).padStart(2, "0") + "s";
        return m + "m " + String(r).padStart(2, "0") + "s";
      }

      document.querySelectorAll(".local-time").forEach((el) => {
        const iso = el.getAttribute("data-iso");
        if (!iso) return;
        const d = new Date(iso);
        if (!Number.isNaN(d.getTime())) {
          el.textContent = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
        }
      });

      let reloadScheduled = false;
      function tickCountdowns() {
        const now = Date.now();
        let anyExpired = false;
        document.querySelectorAll(".countdown").forEach((el) => {
          const exp = Number(el.getAttribute("data-expires-ms") || 0);
          if (!exp) return;
          const rem = exp - now;
          el.textContent = formatRem(rem);
          if (rem <= 0) anyExpired = true;
        });
        if (anyExpired && !reloadScheduled) {
          reloadScheduled = true;
          setTimeout(() => window.location.reload(), 1200);
        }
      }
      tickCountdowns();
      setInterval(tickCountdowns, 1000);

      async function pollStatus() {
        try {
          const resp = await fetch("/status", { cache: "no-store" });
          if (!resp.ok) return;
          const data = await resp.json();
          const fp = JSON.stringify({
            active: (data.sessions || []).map((s) => [s.id, s.status, s.encoded_count]),
            qr: data.pairing && data.pairing.qr_data_url ? data.pairing.qr_data_url.slice(-32) : null,
            is_full: data.is_full,
          });
          if (fp !== initialFp) {
            window.location.reload();
          }
        } catch (_) {}
      }
      setInterval(pollStatus, 3000);
    })();
  </script>
</body>
</html>`;
}

// ============================================================================
// Keep-Alive Hub for pinging other services when /health is hit
// ============================================================================

const keepAliveState = {
  inFlight: false,
  lastRunAt: null,
  lastRunMs: 0,
  results: Object.fromEntries(
    KEEPALIVE_URLS.map((targetUrl) => [
      targetUrl,
      { ok: null, status: "pending", httpStatus: null, latencyMs: null, checkedAt: null, error: null },
    ])
  ),
};

async function pingKeepAliveTarget(targetUrl) {
  const started = Date.now();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), KEEPALIVE_TIMEOUT_MS);
  try {
    const resp = await fetch(targetUrl, {
      method: "GET",
      redirect: "follow",
      signal: controller.signal,
      headers: { "User-Agent": "SSTV-Encoder-KeepAlive/1.0" },
    });
    if (resp.body && typeof resp.body.cancel === "function") {
      resp.body.cancel().catch(() => {});
    }
    const latencyMs = Date.now() - started;
    keepAliveState.results[targetUrl] = {
      ok: resp.ok,
      status: resp.ok ? "up" : "error",
      httpStatus: resp.status,
      latencyMs,
      checkedAt: new Date().toISOString(),
      error: resp.ok ? null : `HTTP ${resp.status}`,
    };
  } catch (err) {
    const latencyMs = Date.now() - started;
    const isTimeout = err && err.name === "AbortError";
    keepAliveState.results[targetUrl] = {
      ok: false,
      status: "down",
      httpStatus: null,
      latencyMs,
      checkedAt: new Date().toISOString(),
      error: isTimeout ? `Timeout (${KEEPALIVE_TIMEOUT_MS}ms)` : String(err?.message || err),
    };
  } finally {
    clearTimeout(timer);
  }
}

function triggerKeepAlivePings(force = false) {
  if (KEEPALIVE_URLS.length === 0 || keepAliveState.inFlight) return false;
  const now = Date.now();
  if (!force && keepAliveState.lastRunMs > 0 && now - keepAliveState.lastRunMs < KEEPALIVE_MIN_INTERVAL_MS) {
    return false;
  }

  keepAliveState.inFlight = true;
  keepAliveState.lastRunMs = now;

  Promise.allSettled(KEEPALIVE_URLS.map((u) => pingKeepAliveTarget(u)))
    .then(() => {
      const upCount = Object.values(keepAliveState.results).filter((r) => r.ok).length;
      console.log(`[KeepAlive] Ping selesai: ${upCount}/${KEEPALIVE_URLS.length} servis aktif.`);
    })
    .finally(() => {
      keepAliveState.inFlight = false;
      keepAliveState.lastRunAt = new Date().toISOString();
    });

  return true;
}

function readRequestBody(req, maxBytes = 16384) {
  return new Promise((resolve) => {
    const chunks = [];
    let size = 0;
    req.on("data", (chunk) => {
      size += chunk.length;
      if (size <= maxBytes) chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", () => resolve(""));
  });
}

// ============================================================================
// HTTP Server (Render health check, QR dashboard, session status & controls)
// ============================================================================

const server = http.createServer(async (req, res) => {
  let parsedUrl;
  try {
    parsedUrl = new URL(req.url || "/", "http://localhost");
  } catch (_) {
    res.writeHead(400, { "Content-Type": "text/plain" });
    res.end("Bad Request");
    return;
  }
  const url = parsedUrl.pathname;

  if (url === "/health" || url === "/health/") {
    const forcePing = ["1", "true", "yes"].includes(String(parsedUrl.searchParams.get("force") || "").toLowerCase());
    const triggered = triggerKeepAlivePings(forcePing);
    const headers = {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    };
    if (req.method === "HEAD") {
      res.writeHead(200, headers);
      res.end();
      return;
    }
    const snap = getPublicStatusSnapshot(false);
    res.writeHead(200, headers);
    res.end(
      JSON.stringify({
        status: "ok",
        service: "SSTV Encoder WhatsApp QR Bot (Multi-User)",
        default_mode: DEFAULT_SSTV_MODE,
        max_sessions: snap.max_sessions,
        session_ttl_minutes: snap.session_ttl_minutes,
        active_sessions: snap.active_count,
        available_slots: snap.available_slots,
        connected: snap.active_count > 0,
        pairing_status: snap.pairing ? snap.pairing.status : snap.is_full ? "full" : "idle",
        sessions: snap.sessions,
        started_at: STARTED_AT,
        uptime_sec: Math.floor(process.uptime()),
        keepalive: {
          configured: KEEPALIVE_URLS.length,
          triggered,
          in_flight: keepAliveState.inFlight,
          last_run_at: keepAliveState.lastRunAt,
          targets: keepAliveState.results,
        },
      })
    );
    return;
  }

  if (url === "/status" && req.method === "GET") {
    res.writeHead(200, {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    });
    res.end(JSON.stringify(getPublicStatusSnapshot(true)));
    return;
  }

  if (url === "/qr/refresh" && req.method === "POST") {
    try {
      await refreshPairingSession();
    } catch (err) {
      console.error("[/qr/refresh Error]", err);
    }
    res.writeHead(303, { Location: "/qr" });
    res.end();
    return;
  }

  if (url === "/logout" && req.method === "POST") {
    let targetId = parsedUrl.searchParams.get("id") || "";
    if (!targetId) {
      const body = await readRequestBody(req);
      const params = new URLSearchParams(body);
      targetId = params.get("id") || "";
    }
    if (targetId && sessions.has(targetId)) {
      try {
        await logoutSession(targetId, "manual");
      } catch (err) {
        console.error("[/logout Error]", err);
      }
    }
    res.writeHead(303, { Location: "/qr" });
    res.end();
    return;
  }

  if (url === "/reset" && req.method === "POST") {
    try {
      await resetAllSessions();
    } catch (err) {
      console.error("[/reset Error]", err);
    }
    res.writeHead(303, { Location: "/qr" });
    res.end();
    return;
  }

  if (url === "/" || url === "/qr") {
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
    });
    res.end(renderQrHtml());
    return;
  }

  res.writeHead(404, { "Content-Type": "text/plain" });
  res.end("Not Found");
});

if (require.main === module) {
  const sweepTimer = setInterval(sweepExpiredSessions, 30000);
  if (typeof sweepTimer.unref === "function") {
    sweepTimer.unref();
  }

  server.listen(PORT, "0.0.0.0", () => {
    console.log(`🌐 Pelayan SSTV Encoder WhatsApp QR berjalan di http://0.0.0.0:${PORT}`);
    console.log(`📱 Buka http://localhost:${PORT}/qr untuk imbas kod QR WhatsApp.`);
    console.log(`📺 Mod SSTV lalai: ${DEFAULT_SSTV_MODE} | Maksimum encode serentak: ${MAX_CONCURRENT_ENCODES}`);
    console.log(`👥 Mod Multi-Pengguna: Maksimum ${MAX_SESSIONS} pengguna serentak | Auto-logout: ${SESSION_TTL_MINUTES} minit.`);
    if (KEEPALIVE_URLS.length > 0) {
      console.log(`💓 Keep-Alive Hub aktif untuk ${KEEPALIVE_URLS.length} servis sasaran apabila /health dipanggil.`);
    }
    restoreSavedSessions().catch((err) => {
      console.error("Ralat memulakan sesi WhatsApp:", err);
      scheduleEnsurePairing(3000);
    });
  });
} else {
  module.exports = {
    DEFAULT_SSTV_MODE,
    MAX_SESSIONS,
    SESSION_TTL_MINUTES,
    SESSION_TTL_MS,
    sessions,
    resolveModeName,
    createSessionContext,
    getActiveSessions,
    getPairingSession,
    getPublicStatusSnapshot,
    renderQrHtml,
    unwrapMessage,
    extractMessageText,
    extractImageInfo,
    extractQuotedImage,
    parseTvEncodeArgs,
    formatModesText,
    formatEncodeCaption,
    encodeImageToSstvAudio,
    handleIncomingMessage,
    ensurePairingSession,
    logoutSession,
    destroySession,
    sweepExpiredSessions,
    scheduleSessionExpiry,
    extractPhoneFromJid,
    formatPhoneDisplay,
    formatRemainingMs,
    escapeHtml,
    startSessionSocket,
  };
}
