/* 端内扫码：用户点「扫一扫」才加载 jsQR，拿相机画面在本地解码。
   画面不上传、不落盘；扫到后只把 code 交给调用方。 */

let busy = false;

function loadDecoder() {
  if (window.jsQR) return Promise.resolve(window.jsQR);
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/lib/jsqr.js";
    script.async = true;
    script.onload = () => {
      if (window.jsQR) resolve(window.jsQR);
      else reject(new Error("二维码解码器没有加载出来"));
    };
    script.onerror = () => reject(new Error("二维码解码器没有加载出来，请检查网络"));
    document.head.appendChild(script);
  });
}

function extractCode(text) {
  const raw = String(text || "").trim();
  if (!raw) return "";
  try {
    const url = new URL(raw);
    const code = url.searchParams.get("code");
    if (code) return code.trim();
  } catch (exc) { /* 不是 URL，按裸码处理 */ }
  const match = raw.match(/[?&]code=([^&#]+)/);
  if (match) {
    try { return decodeURIComponent(match[1]).trim(); } catch (exc) { return match[1].trim(); }
  }
  return raw;
}

function cameraError(exc) {
  const name = exc && exc.name ? exc.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") {
    return "没有相机权限。请在系统设置里允许「接班」使用相机，或手动输入邀请码。";
  }
  if (name === "NotFoundError" || name === "OverconstrainedError") {
    return "这台设备没有可用的相机，请手动输入邀请码。";
  }
  if (name === "NotReadableError") {
    return "相机被别的应用占用了，关掉它再试一次。";
  }
  return (exc && exc.message) ? ("相机打不开：" + exc.message) : "相机打不开，请手动输入邀请码。";
}

function overlayHtml() {
  return (
    '<div class="scan-overlay" role="dialog" aria-modal="true" aria-label="扫一扫">' +
      '<div class="scan-top">' +
        "<b>扫一扫</b>" +
        '<button type="button" class="scan-close">取消</button>' +
      "</div>" +
      '<div class="scan-stage">' +
        '<video class="scan-video" playsinline muted autoplay></video>' +
        '<div class="scan-frame"></div>' +
      "</div>" +
      '<p class="scan-status">把二维码放进框里</p>' +
      '<p class="scan-hint">只在本机识别，不会上传照片</p>' +
    "</div>"
  );
}

export async function scanQrCode() {
  if (busy) return null;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    throw new Error("当前页面不允许调用相机：请用 HTTPS 打开，或手动输入邀请码。");
  }
  busy = true;
  try {
    const jsQR = await loadDecoder();
    return await new Promise((resolve, reject) => {
      const holder = document.createElement("div");
      holder.innerHTML = overlayHtml();
      const overlay = holder.firstElementChild;
      document.body.appendChild(overlay);

      const video = overlay.querySelector(".scan-video");
      const status = overlay.querySelector(".scan-status");
      const closeBtn = overlay.querySelector(".scan-close");
      const canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      let stream = null;
      let timer = 0;
      let finished = false;

      const cleanup = () => {
        if (timer) window.clearInterval(timer);
        timer = 0;
        if (stream) {
          stream.getTracks().forEach((track) => { try { track.stop(); } catch (exc) { /* noop */ } });
          stream = null;
        }
        video.srcObject = null;
        overlay.remove();
        document.removeEventListener("keydown", onKey);
      };

      const finish = (code, error) => {
        if (finished) return;
        finished = true;
        cleanup();
        if (error) reject(error);
        else resolve(code);
      };

      const onKey = (ev) => {
        if (ev.key === "Escape") finish(null);
      };

      closeBtn.addEventListener("click", () => finish(null));
      overlay.addEventListener("click", (ev) => {
        if (ev.target === overlay) finish(null);
      });
      document.addEventListener("keydown", onKey);

      const tick = () => {
        if (finished || !video.videoWidth || !video.videoHeight) return;
        try {
          const maxSide = 640;
          const scale = Math.min(1, maxSide / Math.max(video.videoWidth, video.videoHeight));
          canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
          canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
          ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
          const image = ctx.getImageData(0, 0, canvas.width, canvas.height);
          const found = jsQR(image.data, image.width, image.height,
                             { inversionAttempts: "attemptBoth" });
          if (!found || !found.data) return;
          const code = extractCode(found.data);
          if (/^[A-Za-z0-9_-]{4,40}$/.test(code)) {
            finish(code);
          } else {
            status.textContent = "这不是家属绑定二维码，换一张试试";
          }
        } catch (exc) {
          /* 单帧解码失败不打断扫描，下一帧继续。 */
        }
      };

      (async () => {
        try {
          stream = await navigator.mediaDevices.getUserMedia({
            audio: false,
            video: { facingMode: { ideal: "environment" } },
          });
          if (finished) {
            stream.getTracks().forEach((track) => { try { track.stop(); } catch (exc) { /* noop */ } });
            return;
          }
          video.srcObject = stream;
          await video.play();
          timer = window.setInterval(tick, 180);
        } catch (exc) {
          finish(null, new Error(cameraError(exc)));
        }
      })();
    });
  } finally {
    busy = false;
  }
}
