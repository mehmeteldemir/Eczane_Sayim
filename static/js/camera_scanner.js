/**
 * Telefon / web kamerası ile GS1 DataMatrix (karekod) ve EAN barkod okuyucu.
 * Tarayıcının yerleşik BarcodeDetector API'sini kullanır (harici CDN yok, çevrimdışı uyumlu).
 */

const PREFERRED_FORMATS = [
  "data_matrix",
  "ean_13",
  "ean_8",
  "code_128",
  "upc_a",
  "upc_e",
  "itf",
  "qr_code",
];

const SAME_CODE_COOLDOWN_MS = 1800;
const SCAN_INTERVAL_MS = 140;

export function checkCameraSupport() {
  if (!window.isSecureContext && location.hostname !== "localhost" && location.hostname !== "127.0.0.1") {
    return {
      ok: false,
      reason: "Kamera erişimi için sunucunun HTTPS modunda (https://...) açılması gerekir.",
    };
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return {
      ok: false,
      reason: "Bu tarayıcı kamera erişimini desteklemiyor.",
    };
  }
  if (typeof window.BarcodeDetector === "undefined") {
    return {
      ok: false,
      reason:
        "Bu tarayıcıda yerleşik barkod/karekod algılayıcı (BarcodeDetector) bulunmuyor. Android Chrome veya Edge kullanın.",
    };
  }
  return { ok: true, reason: "" };
}

export async function createCameraScanner({
  videoEl,
  onDetect,
  onStatus,
  onError,
  continuous = true,
}) {
  const support = checkCameraSupport();
  if (!support.ok) {
    throw new Error(support.reason);
  }

  let formats = PREFERRED_FORMATS;
  if (typeof window.BarcodeDetector.getSupportedFormats === "function") {
    const supported = await window.BarcodeDetector.getSupportedFormats();
    const filtered = PREFERRED_FORMATS.filter((f) => supported.includes(f));
    if (filtered.length) formats = filtered;
  }
  const detector = new window.BarcodeDetector({ formats });

  const stream = await navigator.mediaDevices.getUserMedia({
    video: {
      facingMode: { ideal: "environment" },
      width: { ideal: 1280 },
      height: { ideal: 720 },
    },
    audio: false,
  });

  try {
    videoEl.srcObject = stream;
    videoEl.setAttribute("playsinline", "true");
    videoEl.muted = true;
    await videoEl.play();
  } catch (err) {
    stream.getTracks().forEach((t) => t.stop());
    videoEl.srcObject = null;
    throw err;
  }

  const [track] = stream.getVideoTracks();
  const caps = typeof track?.getCapabilities === "function" ? track.getCapabilities() : {};
  const torchSupported = Boolean(caps && caps.torch);

  let running = true;
  let torchOn = false;
  let isContinuous = Boolean(continuous);
  let lastCode = "";
  let lastTs = 0;
  let timerId = null;

  const stop = () => {
    if (!running) return;
    running = false;
    if (timerId !== null) {
      clearTimeout(timerId);
      timerId = null;
    }
    stream.getTracks().forEach((t) => {
      try {
        t.stop();
      } catch {
        /* ignore */
      }
    });
    videoEl.srcObject = null;
  };

  const toggleTorch = async () => {
    if (!torchSupported || !track) return false;
    torchOn = !torchOn;
    try {
      await track.applyConstraints({ advanced: [{ torch: torchOn }] });
    } catch {
      torchOn = false;
    }
    return torchOn;
  };

  const setContinuous = (val) => {
    isContinuous = Boolean(val);
  };

  const tick = async () => {
    if (!running) return;
    if (videoEl.readyState >= 2) {
      try {
        const codes = await detector.detect(videoEl);
        if (codes && codes.length > 0) {
          const best = codes.find((c) => c.format === "data_matrix") || codes[0];
          const raw = (best.rawValue || "").trim();
          const nowMs = Date.now();
          if (raw && (raw !== lastCode || nowMs - lastTs >= SAME_CODE_COOLDOWN_MS)) {
            lastCode = raw;
            lastTs = nowMs;
            if (typeof navigator.vibrate === "function") {
              navigator.vibrate(45);
            }
            onDetect(raw, best.format || "");
            if (!isContinuous) {
              stop();
              return;
            }
          }
        }
      } catch (err) {
        if (onError) onError(err);
      }
    }
    if (running) {
      timerId = setTimeout(tick, SCAN_INTERVAL_MS);
    }
  };

  if (onStatus) onStatus("Kamera hazır — karekod veya barkodu çerçeveye tutun");
  timerId = setTimeout(tick, SCAN_INTERVAL_MS);

  return {
    stop,
    toggleTorch,
    setContinuous,
    torchSupported,
  };
}
