"use strict";

const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { execFileSync } = require("child_process");
const Module = require("module");

// Allow running unit tests locally even if whatsapp_qr/node_modules isn't installed yet
const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
  try {
    return origLoad.apply(this, arguments);
  } catch (err) {
    if (request === "@whiskeysockets/baileys") {
      return {
        default: () => ({}),
        useMultiFileAuthState: async () => ({ state: {}, saveCreds: () => {} }),
        DisconnectReason: { loggedOut: 401, badSession: 500, connectionReplaced: 440, restartRequired: 515, timedOut: 408 },
        downloadMediaMessage: async () => Buffer.alloc(0),
        fetchLatestBaileysVersion: async () => ({ version: [2, 3000, 0] }),
        jidNormalizedUser: (j) => String(j || "").replace(/:\d+@/, "@"),
        makeCacheableSignalKeyStore: (k) => k,
        Browsers: { ubuntu: () => ["Ubuntu", "Chrome", "1.0"] },
      };
    }
    if (request === "pino") return () => ({ info() {}, warn() {}, error() {}, debug() {} });
    if (request === "qrcode") return { toDataURL: async () => "data:image/png;base64,stub", toString: async () => "QR" };
    throw err;
  }
};

const bot = require("../whatsapp_qr/index.js");

async function runTests() {
  // 1. Mode resolution & arg parsing
  assert.strictEqual(bot.resolveModeName("robot36"), "Robot36");
  assert.strictEqual(bot.resolveModeName("m1"), "MartinM1");
  assert.strictEqual(bot.resolveModeName("iss"), "PD120");
  assert.strictEqual(bot.resolveModeName("unknown"), null);

  const parsed = bot.parseTvEncodeArgs("pd120 --wav --crop --no-vox", "MartinM1");
  assert.deepStrictEqual(parsed, {
    mode: "PD120",
    fit: "crop",
    format: "wav",
    sendWavDoc: false,
    vox: false,
    engine: "auto",
  });

  // Default /tvencode uses MartinM1 pure RGB, full uncropped image (pad), VOX enabled, and lossless WAV companion!
  const parsedDefault = bot.parseTvEncodeArgs("", "MartinM1");
  assert.strictEqual(parsedDefault.mode, "MartinM1");
  assert.strictEqual(parsedDefault.fit, "pad");
  assert.strictEqual(parsedDefault.vox, true);
  assert.strictEqual(parsedDefault.sendWavDoc, true);

  // 2. Image extraction (imageMessage, documentMessage, stickerMessage, viewOnce)
  assert.deepStrictEqual(
    bot.extractImageInfo({ imageMessage: { mimetype: "image/png" } }),
    { ext: ".png" }
  );
  assert.deepStrictEqual(
    bot.extractImageInfo({ documentMessage: { mimetype: "application/octet-stream", fileName: "foto.webp" } }),
    { ext: ".webp" }
  );
  assert.deepStrictEqual(
    bot.extractImageInfo({ stickerMessage: { isAnimated: false } }),
    { ext: ".webp" }
  );
  assert.strictEqual(
    bot.extractImageInfo({ audioMessage: { mimetype: "audio/ogg" } }),
    null
  );

  // 3. Quoted image extraction (both direct quotedMessage and delayed messageStore lookup!)
  const session = bot.createSessionContext("test_sess", {
    connectedAt: Date.now(),
    expiresAt: Date.now() + 3600000,
  });
  const groupJid = "120363000000@g.us";

  // Direct quotedMessage
  const quotedDirect = bot.extractQuotedImage(
    {
      extendedTextMessage: {
        text: "/tvencode",
        contextInfo: {
          stanzaId: "MSG_IMG_1",
          quotedMessage: {
            viewOnceMessageV2: {
              message: {
                imageMessage: { mimetype: "image/jpeg" },
              },
            },
          },
        },
      },
    },
    groupJid,
    session
  );
  assert(quotedDirect && quotedDirect.imageInfo.ext === ".jpg");

  // Delayed reply lookup via messageStore (when WhatsApp omits quotedMessage payload)
  session.messageStore.set(`${groupJid}:MSG_OLD_IMG`, {
    imageMessage: { mimetype: "image/png" },
  });
  const quotedDelayed = bot.extractQuotedImage(
    {
      extendedTextMessage: {
        text: "/tvencode",
        contextInfo: { stanzaId: "MSG_OLD_IMG" },
      },
    },
    groupJid,
    session
  );
  assert(quotedDelayed && quotedDelayed.imageInfo.ext === ".png");

  // 4. Text commands via handleIncomingMessage (/help, /tvmodes, /tvmode, /masa, /tvencode without image)
  const sentMessages = [];
  const fakeSock = {
    user: { id: "60123456789:1@s.whatsapp.net" },
    async sendMessage(jid, content, opts) {
      const rec = { jid, content, opts, key: { id: `BOT_${sentMessages.length + 1}`, remoteJid: jid } };
      sentMessages.push(rec);
      return rec;
    },
  };

  // Own user (`fromMe: true`) sends `/tvmode MartinM1` in a group
  await bot.handleIncomingMessage(
    fakeSock,
    {
      key: { remoteJid: groupJid, id: "U1", fromMe: true },
      message: { conversation: "/tvmode MartinM1" },
    },
    session
  );
  assert(sentMessages.some((m) => m.content.text && m.content.text.includes("MartinM1")));

  // `/tvmodes`
  await bot.handleIncomingMessage(
    fakeSock,
    {
      key: { remoteJid: groupJid, id: "U2", fromMe: true },
      message: { conversation: "/tvmodes" },
    },
    session
  );
  assert(sentMessages.some((m) => m.content.text && m.content.text.includes("Robot36") && m.content.text.includes("PD120")));

  // `/tvencode` without replying to an image -> helpful prompt
  await bot.handleIncomingMessage(
    fakeSock,
    {
      key: { remoteJid: groupJid, id: "U3", fromMe: true },
      message: { conversation: "/tvencode" },
    },
    session
  );
  assert(sentMessages.some((m) => m.content.text && m.content.text.includes("Reply")));

  // `/masa`
  await bot.handleIncomingMessage(
    fakeSock,
    {
      key: { remoteJid: groupJid, id: "U4", fromMe: true },
      message: { conversation: "/masa" },
    },
    session
  );
  assert(sentMessages.some((m) => m.content.text && m.content.text.includes("SSTV Encoder")));

  // 5. Real end-to-end Node -> Python sstv_cli.py encode test!
  const tmpPng = path.join(os.tmpdir(), `sstv_node_test_${Date.now()}.png`);
  execFileSync(
    process.platform === "win32" ? "python" : "python3",
    ["-c", `from PIL import Image; Image.new('RGB',(160,120),(30,180,90)).save(r'${tmpPng}')`],
    { cwd: path.resolve(__dirname, "..") }
  );
  try {
    const encoded = await bot.encodeImageToSstvAudio(tmpPng, {
      mode: "Robot36",
      fit: "pad",
      format: "wav",
      vox: false,
      engine: "auto",
    });
    assert.strictEqual(encoded.mode, "Robot36");
    assert.strictEqual(encoded.vis_hex, "0x08");
    assert(fs.existsSync(encoded.audioPath));
    assert(fs.statSync(encoded.audioPath).size > 50000);
    const caption = bot.formatEncodeCaption(encoded);
    assert(caption.includes("Robot36") && caption.includes("0x08"));
    fs.unlinkSync(encoded.audioPath);
  } finally {
    if (fs.existsSync(tmpPng)) fs.unlinkSync(tmpPng);
  }

  // 6. Web Dashboard HTML rendering check
  const html = bot.renderQrHtml();
  assert(html.includes("SSTV Encoder WhatsApp"));
  assert(html.includes("/tvencode"));

  console.log("✅ Semua ujian WhatsApp QR Bot (Node.js + Python SSTV CLI) LULUS!");
}

runTests().catch((err) => {
  console.error("❌ Ujian WhatsApp QR Bot gagal:", err);
  process.exit(1);
});
